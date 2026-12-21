"""Выбор прошедших тест профилей и установка через API 3x-ui."""

import getpass
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from .common import (
    ERRORS,
    HOSTS,
    Problem,
    domain,
    endpoint,
)
from .panel import build_payload, deploy, panel_agent, read_profile
from .profiles import label, link, recipe
from .report import stats
from .ssh import check_ssh, remote_command, ssh_args


def select(doc, ports=None, all_qualified=False):
    """Пересчитывает результаты. Сводные флаги отчёта сами по себе недостаточны."""

    def require(ok):
        if not ok:
            raise Problem("Некорректный отчёт или неподдерживаемая версия.")

    if doc.get("complete") is not True or doc.get("cleanup_confirmed") is not True:
        raise Problem("Нужен завершённый тест с подтверждённой очисткой.")
    require(doc.get("schema", 1) == 1 and doc["sites"] == HOSTS)
    a = SimpleNamespace(
        minutes=doc["minutes"], rounds=doc["rounds"], large_every=doc["large_every"]
    )
    require(
        all(
            type(v) is int
            for v in [a.minutes, a.rounds, a.large_every, doc["load_mib"]]
        )
    )
    require(
        10 <= a.minutes <= 15
        and 11 <= a.rounds <= 45
        and 1 <= a.large_every <= a.rounds // 2
        and doc["load_mib"] in (1, 2, 4, 8)
    )
    passed = []
    seen = set()
    for item in doc["results"]:
        c = item["profile"]
        if c.get("existing"):
            continue
        require(
            c["core"] == "xray"
            and c["mode"] in ("tcp", "vision", "xhttp")
            and c["fp"] in ("chrome", "firefox", "safari")
        )
        require(
            domain(c["host"])
            and type(c["port"]) is int
            and 1 <= c["port"] <= 65535
            and c["port"] not in seen
        )
        seen.add(c["port"])
        if not stats(item, a)["qualified"]:
            continue
        for n, row in enumerate(item["runs"]):
            large = n % a.large_every == 0
            require(
                row["round"] == n + 1
                and [z["site"] for z in row["checks"]] == HOSTS[: 4 if large else 3]
            )
            for i, z in enumerate(row["checks"]):
                require(
                    z["ok"] is True
                    and z["server_hit"] is True
                    and z["why"] == "ok"
                    and z["http"] == [204, 204, 200, 200][i]
                )
                require(i != 2 or z["bytes"] > 0)
                require(i != 3 or z["bytes"] == doc["load_mib"] * 1048576)
        passed.append({k: c[k] for k in ("core", "mode", "host", "port", "fp")})
    if ports:
        if set(ports) - {c["port"] for c in passed}:
            raise Problem(
                "Указанный порт не прошёл тест или принадлежит контрольному узлу."
            )
        passed = [c for c in passed if c["port"] in ports]
    elif not all_qualified:
        passed = [c for c in passed if recipe(c) == doc.get("selected")]
    if not passed:
        raise Problem(
            "Нет новых профилей для установки. Если победил контрольный узел, проверьте --all-qualified."
        )
    require(len(passed) <= 8)
    return passed


def panel_address(url):
    try:
        p = urlsplit(url)
        if (
            p.scheme == "https"
            and p.hostname
            and not (p.username is not None or p.query or p.fragment)
            and re.fullmatch(r"/?[a-zA-Z0-9._~/-]*", p.path)
            and ".." not in p.path
        ):
            path = (
                p.path.rstrip("/")
                .removesuffix("/panel/inbounds")
                .removesuffix("/panel")
            )
            if p.port != 0:
                return dict(
                    host=endpoint(p.hostname),
                    port=p.port or 443,
                    base=path + "/panel/api/",
                )
    except ValueError:
        pass
    raise Problem("Нужен HTTPS URL корня панели без логина, параметров и фрагмента.")


def apply(a, profiles, listen):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            request = panel_address(
                getpass.getpass("HTTPS URL панели с базовым путём (скрыт): ").strip()
            )
            token = getpass.getpass("API-токен 3x-ui (скрыт): ").strip()
        except getpass.GetPassWarning:
            raise Problem("Запустите --apply в интерактивном терминале.") from None
    if not re.fullmatch("[!-~]+", token):
        raise Problem("Проверьте токен.")
    request.update(token=token, profiles=profiles, binary=a.server_xray, listen=listen)
    cmd = ssh_args(a.server, a.server_port) + [
        remote_command(panel_agent, build_payload, read_profile, deploy)
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(request),
            text=True,
            stdout=subprocess.PIPE,
            timeout=600,
        )
        if proc.returncode:
            raise Problem("SSH завершился с ошибкой. Проверьте состояние панели.")
        reply = json.loads(
            next(
                line[3:] for line in proc.stdout.splitlines() if line.startswith("PW ")
            )
        )
    except (subprocess.TimeoutExpired, StopIteration, ValueError):
        raise Problem(
            "Нет корректного ответа. Проверьте панель перед повтором."
        ) from None
    if "error" in reply:
        error = reply["error"]
        messages = dict(
            ERRORS,
            conflict="Порт или имя уже заняты другим профилем.",
            verify="Не удалось подтвердить запись.",
            rejected="Панель отклонила запрос.",
            xray="Xray отклонил параметры.",
            tls="Не удалось проверить TLS панели.",
            connection="Проверьте порт панели на 127.0.0.1 и Xray.",
            schema="Проверьте версию и формат API панели.",
        )
        msg = messages.get(error, "Ошибка API.")
        if re.fullmatch("http_[0-9]{3}", error):
            msg = "HTTP " + error[-3:] + " — проверьте путь панели и права токена."
        raise Problem(msg + " Проверьте список входящих подключений перед повтором.")
    return reply["profiles"]


def configure(p):
    p.add_argument(
        "--report", required=True, type=Path, help="Локальный JSON отчёта bench"
    )
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--port",
        type=int,
        action="append",
        help="Порт прошедшего профиля, можно указать несколько раз",
    )
    group.add_argument(
        "--all-qualified", action="store_true", help="Все новые профили без сбоев"
    )
    p.add_argument("--server", help="SSH-адрес Linux или алиас")
    p.add_argument("--server-port", type=int)
    p.add_argument("--server-xray", default="", help="Абсолютный путь к Xray на VPS")
    p.add_argument("--endpoint", help="Публичный IP или домен для клиентских ссылок")
    p.add_argument(
        "--links", type=Path, default=Path("links"), help="Приватный каталог для ссылок"
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="Записать профили в 3x-ui и сохранить ссылки",
    )
    p.set_defaults(handler=main)


def read_plan(report, ports=None, all_qualified=False):
    try:
        doc = json.loads(report.expanduser().read_text(encoding="utf-8"))
        profiles = select(doc, ports, all_qualified)
        listen = str(ipaddress.ip_address(doc.get("listen", "0.0.0.0")))
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        raise Problem("Неверный формат JSON отчёта.") from None
    return profiles, listen


def main(a, p):
    profiles, listen = read_plan(a.report, a.port, a.all_qualified)
    if a.server:
        check_ssh(a.server)
    if a.server_port is not None and not 1 <= a.server_port <= 65535:
        p.error("Неверный порт SSH")
    if a.server_xray and not os.path.isabs(a.server_xray):
        p.error("Нужен абсолютный путь к Xray")
    if a.endpoint:
        a.endpoint = endpoint(a.endpoint)
    print("План 3x-ui, адрес прослушивания", listen)
    for c in profiles:
        print(label(c))
    if not a.apply:
        print("Предпросмотр. Для установки укажите --server, --endpoint и --apply.")
        return 0
    if not a.server or not a.endpoint:
        p.error("Для --apply нужны --server и --endpoint")
    return export(a, profiles, listen)


def export(a, profiles, listen):
    directory = a.links.expanduser()
    if os.name == "nt":
        if sys.version_info < (3, 13):
            raise Problem(
                "Для приватного каталога на Windows нужен Python 3.13+. Используйте Xray-Profile-Tester.cmd."
            )
        if directory.is_symlink() or directory.is_junction():
            raise Problem("Выберите отдельный каталог для ссылок без перенаправления.")
        if directory.exists():
            if any(
                (directory / f"PassWall-{c['port']}.txt").exists() for c in profiles
            ):
                raise Problem("Файл ссылки уже существует. Выберите другой --links.")
            directory = directory / ("export-" + secrets.token_hex(4))
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    else:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or (os.name != "nt" and directory.stat().st_mode & 0o077):
        raise Problem("Для ссылок нужен приватный каталог с правами 700.")
    files = [directory / f"PassWall-{c['port']}.txt" for c in profiles]
    if any(f.exists() or f.is_symlink() for f in files):
        raise Problem("Файл ссылки уже существует. Выберите другой --links.")
    results = apply(a, profiles, listen)
    if [r["port"] for r in results] != [c["port"] for c in profiles]:
        raise Problem("Неожиданный список портов.")
    for c, r, f in zip(profiles, results, files):
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(link(c, r, a.endpoint) + "\n")
        print("Создан" if r["created"] else "Уже существовал", c["port"], "→", f)
    return 0
