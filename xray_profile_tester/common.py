import ipaddress
import json
import os
import re
import shutil

ERRORS = {
    "local_config": "локальный Xray отклонил конфигурацию",
    "local_start": "локальный Xray не запустил SOCKS на 127.0.0.1",
    "local_exit": "локальный Xray завершился во время проверки",
    "curl": "На OpenWrt требуется curl с HTTPS и SOCKS5.",
    "openwrt": "Не найден /proc/net/tcp на роутере.",
    "server_binary": "Не найден исполняемый Xray. Укажите --server-xray /путь/к/xray на Linux.",
    "keygen": "Не удалось получить временную пару ключей от xray x25519.",
    "busy": "порт занят или недоступен для привязки",
    "server_config": "ядро сервера отклонило конфигурацию",
    "server_start": "не удалось запустить серверное ядро",
    "router_config": "ядро роутера отклонило конфигурацию",
    "router_start": "локальный SOCKS не запустился",
    "router_exit": "ядро роутера завершилось",
    "local_busy": "локальный порт занят",
    "server_exit": "серверный процесс завершился",
    "tls13_h2": "нет TLS 1.3 или HTTP/2",
    "not_public": "цель разрешается в непубличный адрес",
    "target_tls": "ошибка DNS, подключения или проверки сертификата с VPS",
}
HOSTS = ["www.google.com", "www.gstatic.com", "example.com", "speed.cloudflare.com"]


class Problem(Exception):
    pass


def compact(obj):
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"))


def domain(h):
    return (
        len(h) <= 253
        and "." in h
        and not h.split(".")[-1].isdigit()
        and all(
            re.fullmatch("[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
            for part in h.split(".")
        )
    )


def endpoint(value):
    try:
        if "%" not in value:
            return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if not domain(value):
        raise Problem("Укажите IP или домен в --endpoint.")
    return value.lower()


# Эти функции вместе с агентом отправляются на Linux. Импорты должны быть автономными.
def locate_xray(path):
    import glob
    import re

    paths = (
        [path]
        if path
        else sorted(glob.glob("/usr/local/x-ui/bin/xray*")) + [shutil.which("xray")]
    )
    return next(
        (
            v
            for v in paths
            if v
            and os.path.isfile(v)
            and os.access(v, os.X_OK)
            and (
                path
                or re.fullmatch("xray(?:-linux[-_a-zA-Z0-9.]*)?", os.path.basename(v))
            )
        ),
        None,
    )


def parse_keys(text):
    import re

    keys = {}
    for line in text.splitlines():
        name, _, value = line.partition(":")
        name = name.strip().lower().replace(" ", "")
        if re.fullmatch(r"[a-zA-Z0-9_-]{43}", value.strip()):
            if name == "privatekey":
                keys["private"] = value.strip()
            if name == "publickey" or name.startswith("password"):
                keys["public"] = value.strip()
    return keys
