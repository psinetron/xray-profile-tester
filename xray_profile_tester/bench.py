"""Длительная проверка VLESS + REALITY с компьютера или OpenWrt через временные профили Xray."""

import datetime
import ipaddress
import itertools
import json
import math
import os
import pathlib
import random
import secrets
import time
import uuid

from . import ssh
from .common import (
    ERRORS,
    HOSTS,
    Problem,
    domain,
    endpoint,
)
from .local import LocalClient, ensure_xray
from .profiles import baseline, client, label, recipe
from .report import save, write_summary
from .server import server_agent


def measurement(row, i, size, hits):
    try:
        rc, http, tcp, tls, first, elapsed, n = row.split()
        rc, http, n = int(rc), int(http), int(n)
        times = [float(v) for v in (tcp, tls, first, elapsed)]
        if any(t < 0 or not math.isfinite(t) for t in times) or n < 0:
            raise ValueError()
        tcp, tls, first, elapsed = [round(v * 1000) for v in times]
    except (AttributeError, ValueError):
        return dict(site=HOSTS[i], ok=False, why="format")
    why = "ok"
    if rc:
        why = "curl_" + str(rc)
    elif http != [204, 204, 200, 200][i]:
        why = "HTTP_" + str(http)
    elif (i == 2 and n < 1) or (i == 3 and n != size):
        why = "length"
    elif hits is not None and HOSTS[i] not in hits:
        why = "unconfirmed"
    return dict(
        site=HOSTS[i],
        ok=why == "ok",
        why=why,
        http=http,
        bytes=n,
        local_tcp_ms=tcp,
        tls_ready_ms=tls,
        first_ms=first,
        total_ms=elapsed,
        server_hit=HOSTS[i] in hits if hits is not None else None,
    )


def setup(a, server, source, c, slot, hello, target_status, base):
    if c.get("existing"):
        _, q, pub = base
    else:
        if target_status[c["host"]] != "ok":
            return target_status[c["host"]], None
        q = dict(
            c,
            act="start",
            uid=str(uuid.uuid4()),
            sid=secrets.token_hex(8),
            slot=slot,
        )
        status = server.call(q)["result"]
        if status != "ok":
            return status, None
        pub = hello["pub"]
    for _ in range(5):
        port = 35000 + secrets.randbelow(23000)
        cfg = client(a.endpoint, q, pub, c["fp"], port, passwall=not a.local)
        status = source.start(slot, port, cfg)
        if status != "local_busy":
            break
    return status, port


def measure(a, server, source, item, slot, port, rnd, origin):
    size = a.mib * 1048576 if (rnd - 1) % a.large_every == 0 else 0
    offset = round(time.monotonic() - origin, 3)
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    result = source.test(slot, port, size)
    status = result["result"]
    hits = None
    if not item["profile"].get("existing"):
        check = server.call(dict(act="hits", slot=slot))
        if not check["alive"]:
            status = "server_exit"
        hits = check["hits"]
    count = 4 if size else 3
    if status == "ok" and len(result["rows"]) == count:
        checks = [measurement(v, i, size, hits) for i, v in enumerate(result["rows"])]
    else:
        checks = [
            dict(site=h, ok=False, why=status if status != "ok" else "missing")
            for h in HOSTS[:count]
        ]
    row = dict(round=rnd, utc=stamp, offset_s=offset, checks=checks)
    item["runs"].append(row)
    result_line = " ".join(str(z["total_ms"]) if z["ok"] else z["why"] for z in checks)
    print(f"{rnd:02}/{a.rounds} {label(item['profile'])} — {result_line}", flush=True)


def run(a, profiles):
    path = pathlib.Path(a.out).expanduser().absolute()
    if path.suffix != ".json":
        raise Problem("Для --out нужен файл .json")
    if not path.parent.is_dir():
        raise Problem("Каталог отчёта не существует.")
    md = path.with_suffix(".md")
    if md.exists():
        raise Problem("Сводка уже существует, измените --out")
    base = baseline(a.baseline, a.endpoint) if a.baseline else None
    if base:
        if base[0]["port"] in a.ports:
            raise Problem("Исключите порт контрольной ссылки из тестовых.")
        profiles.append(base[0])
    if a.local and not a.local_xray:
        a.local_xray = ensure_xray(a.no_download)
    items = [dict(profile=c, runs=[], state="pending") for c in profiles]
    a.versions = {}
    fd = os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    save(path, items, a)
    print("Отчёт", path, flush=True)
    links = []
    clean = []
    complete = False
    try:
        source = LocalClient(a.local_xray) if a.local else ssh.RouterClient(a)
        links.append(source)
        if not source.version:
            raise Problem("Нет Xray на роутере.")
        server = ssh.Session(
            "Сервер", a.server, a.server_port, ssh.remote_command(server_agent)
        )
        server.finish = {"act": "bye"}
        links.append(server)
        hello = server.call(dict(act="init", listen=a.listen, binary=a.server_xray))
        a.versions = {"xray": source.version, "server": hello["version"]}
        targets = {}
        for h in a.targets:
            targets[h] = server.call(dict(act="target", host=h))["result"]
            print(h, targets[h], flush=True)
        ready = {}
        for i, g in enumerate(items):
            st, p = setup(a, server, source, g["profile"], i, hello, targets, base)
            g["state"] = st
            if st == "ok":
                ready[i] = p
            print(label(g["profile"]), ERRORS.get(st, st), flush=True)
            save(path, items, a)
        if not ready:
            raise Problem("Нет доступных вариантов.")
        start = time.monotonic()
        for rnd in range(1, a.rounds + 1):
            order = list(ready)
            random.SystemRandom().shuffle(order)
            due = start + a.minutes * 60 * (rnd - 1) / (a.rounds - 1)
            if rnd == a.rounds:
                due = (
                    start
                    + a.minutes * 60
                    + max(items[i]["runs"][0]["offset_s"] for i in order)
                    + 0.05
                )
            while due > time.monotonic():
                time.sleep(min(35, max(0, due - time.monotonic())))
                source.ping()
                server.call(dict(act="ping"))
            for i in order:
                measure(a, server, source, items[i], i, ready[i], rnd, start)
                save(path, items, a)
            if rnd == 2 and all(
                all(not z["ok"] for r in items[i]["runs"] for z in r["checks"])
                for i in ready
            ):
                raise Problem(
                    "Все первые проверки провалились. Проверьте доступность портов и ядра."
                )
        complete = True
    finally:
        for link in links:
            clean.append(link.close())
        ordered, best = save(path, items, a, complete, len(clean) == 2 and all(clean))
        write_summary(md, ordered, a, complete, len(clean) == 2 and all(clean), best)
    for g in ordered:
        s = g["stats"]
        print(
            label(g["profile"]),
            g["state"],
            f"{s['good']}/{s['requests']}, p95={s['p95_ms']} мс, сбои в раундах {s['bad_rounds']}",
        )
    if not all(clean):
        raise Problem(
            "Проверьте очистку процессов с файлами pw-long* на обоих устройствах."
        )
    if best:
        print("Выбран профиль", label(best["profile"]))
        print(json.dumps(recipe(best["profile"]), ensure_ascii=False, indent=2))
    else:
        print("Ни один профиль не прошёл весь тест без ошибок. Победитель не выбран.")
    return 0 if best else 1


def configure(p):
    p.add_argument("--server", help="SSH-адрес Linux или алиас")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--router", help="SSH-адрес OpenWrt или алиас")
    group.add_argument(
        "--local", action="store_true", help="Запуск Xray и curl на этом компьютере"
    )
    p.add_argument("--local-xray", help="Путь к локальному Xray для --local")
    p.add_argument(
        "--no-download",
        action="store_true",
        help="Не скачивать отсутствующий Xray для --local",
    )
    p.add_argument("--endpoint", help="Внешний адрес Xray, нужен при SSH-алиасе")
    p.add_argument("--server-port", type=int)
    p.add_argument("--router-port", type=int)
    p.add_argument("--router-control", help="Существующий сокет OpenSSH ControlMaster")
    p.add_argument("--listen", default="0.0.0.0")
    p.add_argument("--server-xray", default="")
    p.add_argument(
        "--ports", default="9443,10443,11443,12443", help="По одному порту на сочетание"
    )
    p.add_argument("--targets", default="www.microsoft.com,www.apple.com")
    p.add_argument("--modes", default="vision,xhttp")
    p.add_argument(
        "--fingerprint", default="chrome", choices=["chrome", "firefox", "safari"]
    )
    p.add_argument(
        "--baseline", help="Файл с действующей ссылкой VLESS Vision для сравнения"
    )
    p.add_argument("--minutes", default=10, type=int, choices=range(10, 16))
    p.add_argument("--rounds", default=21, type=int, help="Число серий, 11–45")
    p.add_argument(
        "--large-every", type=int, default=4, help="Интервал загрузок в сериях"
    )
    p.add_argument("--mib", type=int, default=2, choices=[1, 2, 4, 8])
    p.add_argument("--plan", action="store_true", help="Проверить план без SSH")
    p.add_argument(
        "--out",
        default="pw-long-"
        + time.strftime("%Y%m%d-%H%M%S")
        + "-"
        + secrets.token_hex(2)
        + ".json",
    )
    p.set_defaults(handler=main)


def prepare(a, p):
    try:
        a.ports = [int(v.strip()) for v in a.ports.split(",")]
        a.listen = str(ipaddress.ip_address(a.listen))
    except ValueError:
        p.error("Неверный IP или порт")
    if len(set(a.ports)) != len(a.ports) or any(
        x is not None and not 1 <= x <= 65535
        for x in a.ports + [a.server_port, a.router_port]
    ):
        p.error("Проверьте порты")
    a.targets = list(dict.fromkeys(x.strip().lower() for x in a.targets.split(",")))
    a.modes = list(dict.fromkeys(x.strip().lower() for x in a.modes.split(",")))
    if any(not domain(x) for x in a.targets) or set(a.modes) - {
        "vision",
        "tcp",
        "xhttp",
    }:
        p.error("Проверьте цели и режимы")
    if not 11 <= a.rounds <= 45 or not 1 <= a.large_every <= a.rounds // 2:
        p.error("Проверьте число серий и интервал загрузок")
    if len(a.targets) * len(a.modes) > 8:
        p.error("Допускается до 8 пар цель/режим.")
    pairs = list(itertools.product(a.targets, a.modes))
    if len(pairs) != len(a.ports) or len(pairs) > 8:
        p.error("Укажите отдельный порт для каждой пары цель/режим, до 8 портов.")
    profiles = [
        dict(core="xray", mode=m, host=t, port=n, fp=a.fingerprint)
        for (t, m), n in zip(pairs, a.ports)
    ]
    for c in profiles:
        print(label(c))
    volume = (
        (len(profiles) + bool(a.baseline)) * math.ceil(a.rounds / a.large_every) * a.mib
    )
    print(
        f"Контрольный узел — {'да' if a.baseline else 'нет'}. Серий {a.rounds}, минимум {a.minutes} мин, файлы {volume} МиБ."
    )
    if a.server:
        ssh.check_ssh(a.server)
    if a.router:
        ssh.check_ssh(a.router)
    if a.endpoint:
        endpoint(a.endpoint)
    if a.server_xray and not os.path.isabs(a.server_xray):
        p.error("Нужен абсолютный путь к Xray")
    if os.name == "nt" and a.router_control:
        p.error("--router-control требует Unix. На Windows используйте обычный SSH.")
    if a.local and (a.router_port or a.router_control):
        p.error("В режиме --local параметры SSH роутера не используются")
    if a.no_download and not a.local:
        p.error("Для --no-download выберите --local")
    if a.local_xray and not a.local:
        p.error("Для --local-xray выберите --local")
    print(
        "Тест с компьютера. Активный VPN или маршрутизация PassWall могут повлиять на результат."
        if a.local
        else "Тест с роутера OpenWrt."
    )
    if a.plan and not a.baseline:
        return profiles
    if not a.plan and not (a.server and (a.router or a.local)):
        p.error("Укажите --server и выберите --local или --router")
    a.endpoint = endpoint(a.endpoint or (a.server or "").split("@")[-1])
    if a.plan:
        if baseline(a.baseline, a.endpoint)[0]["port"] in a.ports:
            p.error("Исключите порт контрольной ссылки из тестовых.")
    return profiles


def main(a, p):
    profiles = prepare(a, p)
    return 0 if a.plan else run(a, profiles)
