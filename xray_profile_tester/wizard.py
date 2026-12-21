"""Пошаговая настройка без аргументов командной строки."""

import ipaddress
import secrets
import shlex
import time
from pathlib import Path

from . import bench, download, install
from .common import Problem, domain, endpoint
from .local import find_xray
from .profiles import label
from .ssh import check_ssh


def ask(prompt, default="", validate=None):
    while True:
        hint = f" [{default}]" if default else ""
        value = input(prompt + hint + " > ").strip() or default
        if not value:
            print("Введите значение.")
            continue
        try:
            if validate:
                validate(value)
            return value
        except Problem as exc:
            print(exc)


def yes(prompt):
    while True:
        value = input(prompt + " [д/Н] > ").strip().lower()
        if value in ("да", "д", "yes", "y"):
            return True
        if value in ("", "нет", "н", "n", "no"):
            return False
        print("Введите «да» или «нет».")


def ssh_host(device):
    while True:
        host = ask(f"{device} — IP, логин@хост или SSH-алиас", validate=check_ssh)
        try:
            ipaddress.ip_address(host.split("@")[-1])
        except ValueError:
            if ":" in host:
                print("Введите хост без порта. Порт указывается отдельно.")
                continue
        else:
            if "@" not in host:
                host = (
                    ask(f"Логин SSH ({device})", "root", validate=check_user)
                    + "@"
                    + host
                )
        break
    while True:
        raw = input(
            f"Порт SSH ({device}), Enter — из настроек SSH, обычно 22 > "
        ).strip()
        if not raw:
            return host, None
        if raw.isascii() and raw.isdigit() and len(raw) <= 5 and 1 <= int(raw) <= 65535:
            return host, int(raw)
        print("Порт должен быть числом от 1 до 65535.")


def check_user(value):
    check_ssh(value + "@host")


def server(a):
    a.server, a.server_port = ssh_host("Сервер")
    try:
        suggested = endpoint(a.server.split("@")[-1])
    except Problem:
        suggested = ""
    a.endpoint = ask("Внешний IP или домен сервера для Xray", suggested, endpoint)


def options(a):
    print(f"Стандартный тест — {a.minutes} мин, {a.targets}, режимы {a.modes}.")
    if yes("Изменить цели, режимы или длительность?"):
        while True:
            targets = (
                ask("Домены REALITY через запятую", a.targets)
                .lower()
                .replace(" ", "")
                .split(",")
            )
            if (
                all(domain(h) for h in targets)
                and len(targets) == len(set(targets)) <= 8
            ):
                break
            print("Введите от 1 до 8 разных доменов без https:// и порта.")
        while True:
            modes = (
                ask("Режимы через запятую (vision, tcp, xhttp)", a.modes)
                .lower()
                .replace(" ", "")
                .split(",")
            )
            if (
                set(modes) <= {"vision", "tcp", "xhttp"}
                and len(modes) == len(set(modes))
                and len(modes) * len(targets) <= 8
            ):
                break
            print("Нужны разные режимы, максимум 8 сочетаний с выбранными доменами.")
        a.targets = ",".join(targets)
        a.modes = ",".join(modes)
        while True:
            minutes = ask("Длительность в минутах (10–15)", str(a.minutes))
            if minutes in ("10", "11", "12", "13", "14", "15"):
                a.minutes = int(minutes)
                break
            print("Введите число от 10 до 15.")
    count = len(a.targets.split(",")) * len(a.modes.split(","))
    default = a.ports.split(",")
    while len(default) < count:
        default.append(str(int(default[-1]) + 1000))
    while True:
        ports = ask(
            f"Свободные TCP-порты на сервере через запятую, нужно {count}",
            ",".join(default[:count]),
        )
        values = [x.strip() for x in ports.split(",")]
        if (
            len(values) == count
            and all(
                x.isascii() and x.isdigit() and len(x) <= 5 and 1 <= int(x) <= 65535
                for x in values
            )
            and len(set(map(int, values))) == count
        ):
            a.ports = ",".join(values)
            return
        print(f"Укажите {count} разных портов от 1 до 65535.")


def unquote_path(value):
    # Перетаскивание в cmd.exe оборачивает путь в кавычки. Сохраняем обратные слеши.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def report_path():
    root = Path("reports")
    recent = sorted(root.glob("pw-long-*.json"), reverse=True)[:5]
    for i, path in enumerate(recent, 1):
        print(f"  {i}. {path}")
    while True:
        raw = ask(
            "Номер или путь к JSON"
            if recent
            else "Путь к JSON-отчёту (можно перетащить файл в окно)"
        )
        if raw == "0":
            return None
        if raw in {str(n) for n in range(1, len(recent) + 1)}:
            return recent[int(raw) - 1]
        try:
            path = Path(unquote_path(raw)).expanduser()
            if not path.is_file():
                parts = shlex.split(raw)
                if len(parts) == 1:
                    path = Path(parts[0]).expanduser()
            if path.is_file():
                return path
        except (ValueError, RuntimeError, OSError):
            pass
        print("Файл не найден. Повторите ввод или введите 0 для выхода.")


def choose(profiles):
    print("\nПрофили без сбоев в порядке рейтинга")
    for i, c in enumerate(profiles, 1):
        print(f"  {i}. {label(c)}")
    while True:
        raw = ask("Номера через запятую, «все» или 0 для выхода", "0").lower()
        if raw == "0":
            return []
        if raw in ("все", "всё", "all"):
            return profiles
        numbers = {v.strip() for v in raw.split(",")}
        if numbers <= {str(i) for i in range(1, len(profiles) + 1)}:
            return [c for i, c in enumerate(profiles, 1) if str(i) in numbers]
        print("Укажите номера из списка.")


def local_binary():
    current = find_xray()
    if current:
        return current
    try:
        target = download.detect()
        size = download.ASSETS[target][0] / 1048576
        print(
            f"Xray не найден. Для {target} доступен Xray {download.VERSION} ({size:.1f} МиБ)."
        )
        print("  1. Скачать с GitHub в bin и проверить SHA-256")
        print("  2. Указать файл вручную")
        print("  0. Выход")
        while True:
            choice = ask("Ваш выбор", "1")
            if choice == "0":
                return None
            if choice == "1":
                return download.install(target)
            if choice == "2":
                break
            print("Введите 1, 2 или 0.")
    except (Problem, OSError) as exc:
        print(exc)
    while True:
        value = ask("Перетащите исполняемый файл Xray в окно или введите 0 для выхода")
        if value == "0":
            return None
        try:
            path = find_xray(unquote_path(value))
            if path:
                return path
            parts = shlex.split(value)
            if len(parts) == 1:
                path = find_xray(parts[0])
                if path:
                    return path
        except (ValueError, RuntimeError, OSError):
            pass
        print("Файл не найден или нет прав на запуск.")


def run(parser):
    print(
        "\nXray Profile Tester\n  1. Тест с этого компьютера (без доступа к роутеру)\n  2. Открыть отчёт и выбрать профили для 3x-ui\n  3. Тест с роутера OpenWrt\n  0. Выход"
    )
    print("Enter принимает значение в скобках. Ctrl+C прерывает работу.")
    while True:
        mode = ask("Ваш выбор", "1")
        if mode in ("0", "1", "2", "3"):
            break
        print("Введите 1, 2, 3 или 0.")
    if mode == "0":
        return 0
    if mode in ("1", "3"):
        a = parser.parse_args(["bench"])
        a.local = mode == "1"
        if a.local:
            a.local_xray = local_binary()
            if not a.local_xray:
                return 0
            print("Локальное ядро", a.local_xray)
        server(a)
        if not a.local:
            a.router, a.router_port = ssh_host("Роутер")
        options(a)
        report = Path("reports") / a.out
        a.out = str(report)
        print(f"\nСервер {a.server}, адрес Xray {a.endpoint}")
        if a.router:
            print("Роутер", a.router)
        profiles = bench.prepare(a, parser)
        print(
            "Временные подключения на всех IPv4-интерфейсах VPS. Маршрут PassWall сохранится."
        )
        print("Отчёт", report.absolute())
        if not yes(
            "Запустить тест с компьютера и подключиться к VPS по SSH?"
            if a.local
            else "Запустить тест по SSH?"
        ):
            return 0
        report.parent.mkdir(mode=0o700, exist_ok=True)
        status = bench.run(a, profiles)
        if status:
            return status
        profiles, listen = install.read_plan(report, all_qualified=True)
    else:
        while True:
            report = report_path()
            if report is None:
                return 0
            try:
                profiles, listen = install.read_plan(report, all_qualified=True)
                break
            except (OSError, Problem) as exc:
                print(exc)
                print("Выберите другой отчёт или введите 0 для выхода.")
    selected = choose(profiles)
    if not selected:
        return 0
    job = parser.parse_args(["install", "--report", str(report.absolute())])
    if mode in ("1", "3"):
        job.server, job.server_port, job.endpoint = a.server, a.server_port, a.endpoint
    else:
        server(job)
    job.links = Path("links") / (
        time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    )
    print(
        f"\n3x-ui на {job.server}, адрес прослушивания {listen}, адрес для ссылок {job.endpoint}"
    )
    for c in selected:
        print("  " + label(c))
    print("Ссылки для ручного импорта в PassWall", job.links.absolute())
    print("Новые клиенты без лимита и срока действия. Панель может перезапустить Xray.")
    if not yes("Применить выбранные профили в 3x-ui?"):
        return 0
    return install.export(job, selected, listen)
