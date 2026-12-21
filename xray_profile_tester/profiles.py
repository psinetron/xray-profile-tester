"""Общие настройки профилей для теста, 3x-ui, отчёта и ссылки VLESS."""

import pathlib
import re
import urllib.parse
import uuid
from urllib.parse import urlencode

from .common import Problem


def transport(mode):
    """Функция также исполняется на VPS, поэтому не зависит от импортов проекта."""
    if mode == "xhttp":
        path = "/pw-test"
        return {
            "network": "xhttp",
            "flow": "",
            "server": {"path": path, "mode": "auto"},
            "client": {"path": path, "mode": "packet-up"},
        }
    if mode not in ("vision", "tcp"):
        raise ValueError("Неизвестный режим Xray")
    return {
        "network": "tcp",
        "flow": "xtls-rprx-vision" if mode == "vision" else "",
        "server": {},
        "client": {},
    }


def profile_name(mode, port):
    """Стабильная метка позволяет повторно экспортировать ранее установленные профили."""
    return f"PWLab-{mode}-{port}"


def client(endpoint, q, key, fp, local, *, passwall=True):
    spec = transport(q["mode"])
    user = {"id": q["uid"], "encryption": "none"}
    if spec["flow"]:
        user["flow"] = spec["flow"]
    stream = {
        "network": spec["network"],
        "security": "reality",
        **({"sockopt": {"mark": 255}} if passwall else {}),
        "realitySettings": {
            "serverName": q["host"],
            "publicKey": key,
            "shortId": q["sid"],
            "fingerprint": fp,
            "spiderX": "/",
        },
    }
    if spec["client"]:
        stream["xhttpSettings"] = spec["client"]
    o = {
        "protocol": "vless",
        "settings": {
            "vnext": [{"address": endpoint, "port": q["port"], "users": [user]}]
        },
        "streamSettings": stream,
    }
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "listen": "127.0.0.1",
                "port": local,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": False},
            }
        ],
        "outbounds": [o],
    }


def baseline(path, endpoint):
    try:
        raw = pathlib.Path(path).expanduser().read_text(encoding="utf-8").strip()
        p = urllib.parse.urlsplit(raw)
        v = dict(urllib.parse.parse_qsl(p.query))
        if (
            p.scheme != "vless"
            or p.hostname != endpoint.lower()
            or not p.port
            or v.get("security") != "reality"
            or v.get("type") not in ("tcp", "raw")
            or v.get("flow") != transport("vision")["flow"]
            or v.get("fp") not in ("chrome", "firefox", "safari")
            or not re.fullmatch(r"[a-zA-Z0-9._-]+", v["sni"])
            or not re.fullmatch("[a-zA-Z0-9_-]{43}", v["pbk"])
            or not re.fullmatch("(?:[0-9a-fA-F]{2}){1,8}", v["sid"])
        ):
            raise ValueError()
        c = dict(
            core="xray",
            mode="vision",
            host=v["sni"],
            port=p.port,
            fp=v["fp"],
            existing=True,
        )
        return c, dict(c, uid=str(uuid.UUID(p.username)), sid=v["sid"]), v["pbk"]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Problem(
            "Контрольная ссылка должна быть VLESS TCP Vision REALITY того же VPS."
        ) from None


def recipe(c):
    spec = transport(c["mode"])
    stream = "XHTTP" if spec["network"] == "xhttp" else "TCP (RAW)"
    return {
        "server": {
            "protocol": "VLESS",
            "port": c["port"],
            "transport": stream,
            "security": "REALITY",
            "target": c["host"] + ":443",
            "serverNames": [c["host"]],
            "flow": spec["flow"],
            **spec["server"],
        },
        "passwall": {
            "core": c["core"],
            "fingerprint": c["fp"],
            "mux": False,
            "SNI": c["host"],
            **spec["client"],
        },
    }


def label(c):
    return (
        "контроль " if c.get("existing") else ""
    ) + "{mode} :{port} {host} {fp}".format(**c)


def link(c, credentials, address):
    spec = transport(c["mode"])
    host = f"[{address}]" if ":" in address else address
    args = dict(
        type=spec["network"],
        security="reality",
        encryption="none",
        sni=c["host"],
        fp=c["fp"],
        pbk=credentials["pbk"],
        sid=credentials["sid"],
        spx="/",
    )
    if spec["flow"]:
        args["flow"] = spec["flow"]
    args.update(spec["client"])
    return f"vless://{credentials['uid']}@{host}:{c['port']}?{urlencode(args)}#{profile_name(c['mode'], c['port'])}"
