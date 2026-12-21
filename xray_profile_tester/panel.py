"""Автономные функции для запуска через SSH на сервере 3x-ui."""

from .common import locate_xray, parse_keys
from .profiles import profile_name, transport


def build_payload(profile, listen, keys):
    import json
    import secrets
    import uuid

    port = profile["port"]
    host = profile["host"]
    mode = profile["mode"]
    spec = transport(mode)
    flow = spec["flow"]
    network = spec["network"]
    user = dict(
        id=str(uuid.uuid4()),
        email=f"pwlab-{port}-" + secrets.token_hex(5),
        flow=flow,
        limitIp=0,
        totalGB=0,
        expiryTime=0,
        enable=True,
        subId=secrets.token_hex(8),
        reset=0,
    )
    reality = dict(
        show=False,
        xver=0,
        target=host + ":443",
        serverNames=[host],
        privateKey=keys["private"],
        maxTimediff=0,
        shortIds=[secrets.token_hex(8)],
        settings=dict(
            publicKey=keys["public"],
            fingerprint=profile["fp"],
            serverName=host,
            spiderX="/",
        ),
    )
    stream = dict(network=network, security="reality", realitySettings=reality)
    if network == "xhttp":
        stream["xhttpSettings"] = spec["server"]
    else:
        stream["tcpSettings"] = dict(
            acceptProxyProtocol=False, header=dict(type="none")
        )
    config = dict(
        port=port,
        listen=listen,
        protocol="vless",
        settings=dict(clients=[user], decryption="none"),
        streamSettings=stream,
    )
    payload = dict(
        config,
        remark=profile_name(mode, port),
        enable=True,
        up=0,
        down=0,
        total=0,
        expiryTime=0,
        trafficReset="never",
        disableFlow=False,
        settings=json.dumps(config["settings"]),
        streamSettings=json.dumps(stream),
        sniffing=json.dumps(dict(enabled=False, destOverride=["http", "tls", "quic"])),
        allocate=json.dumps(dict(strategy="always", refresh=5, concurrency=3)),
    )
    return config, payload


def read_profile(rows, profile, listen):
    """Проверяет метки владения и параметры перед повторным экспортом."""
    import json
    import re
    import uuid

    port, mode, host = profile["port"], profile["mode"], profile["host"]
    name = profile_name(mode, port)
    matches = [r for r in rows if r.get("port") == port or r.get("remark") == name]
    if not matches:
        return None

    def check(ok):
        if not ok:
            raise RuntimeError("conflict")

    def unpack(v):
        return json.loads(v) if isinstance(v, str) else v

    check(len(matches) == 1)
    row = matches[0]
    check(
        row.get("enable")
        and row["remark"] == name
        and row["port"] == port
        and row["protocol"] == "vless"
        and row.get("listen") == listen
    )
    st = unpack(row["settings"])
    check(st.get("decryption") == "none" and len(st["clients"]) == 1)
    client = st["clients"][0]
    spec = transport(mode)
    flow = spec["flow"]
    check(
        client.get("enable")
        and client.get("flow", "") == flow
        and re.fullmatch(f"pwlab-{port}-[a-f0-9]{{10}}", client["email"])
    )
    stream = unpack(row["streamSettings"])
    if mode == "xhttp":
        x = stream["xhttpSettings"]
        check(
            stream["network"] == "xhttp"
            and x["path"] == spec["server"]["path"]
            and x["mode"] == spec["server"]["mode"]
        )
    else:
        tcp = stream.get("tcpSettings") or stream.get("rawSettings") or {}
        check(
            stream["network"] in ("tcp", "raw")
            and not tcp.get("acceptProxyProtocol")
            and tcp.get("header", {}).get("type", "none") == "none"
        )
    r = stream["realitySettings"]
    check(
        stream["security"] == "reality"
        and (r.get("target") or r.get("dest")) == host + ":443"
        and r["serverNames"] == [host]
    )
    check(r["settings"]["fingerprint"] == profile["fp"] and len(r["shortIds"]) == 1)
    key = r["settings"]["publicKey"]
    sid = r["shortIds"][0]
    check(re.fullmatch("[a-zA-Z0-9_-]{43}", key) and re.fullmatch("[a-f0-9]{16}", sid))
    return dict(port=port, uid=str(uuid.UUID(client["id"])), pbk=key, sid=sid)


def deploy(profiles, listen, api, generate):
    """Проверяет всю группу до записи. При частичном сбое повторный запуск продолжает работу."""
    rows = api("inbounds/list")
    todo = {}
    for profile in profiles:
        if not read_profile(rows, profile, listen):
            todo[profile["port"]] = generate(profile)
    result = []
    for profile in profiles:
        port = profile["port"]
        if port in todo:
            if read_profile(api("inbounds/list"), profile, listen):
                raise RuntimeError("conflict")
            api("inbounds/add", todo[port])
        saved = read_profile(api("inbounds/list"), profile, listen)
        if not saved or (
            port in todo and saved != read_profile([todo[port]], profile, listen)
        ):
            raise RuntimeError("verify")
        result.append(dict(saved, created=port in todo))
    return result


def panel_agent():
    import http.client
    import json
    import os
    import socket
    import ssl
    import subprocess
    import sys

    os.umask(0o077)

    def api(route, data=None):
        # TLS проверяет имя из URL. TCP всегда замыкается на локальную панель VPS.
        con = http.client.HTTPSConnection(
            req["host"], req["port"], timeout=15, context=ssl.create_default_context()
        )
        con._create_connection = (
            lambda addr, timeout, *args, **kw: socket.create_connection(
                ("127.0.0.1", req["port"]), timeout
            )
        )
        try:
            headers = {
                "Authorization": "Bearer " + req["token"],
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            }
            con.request(
                "GET" if data is None else "POST",
                req["base"] + route,
                None if data is None else json.dumps(data).encode(),
                headers,
            )
            response = con.getresponse()
            if response.status != 200:
                raise RuntimeError("http_" + str(response.status))
            obj = json.loads(response.read())
            if obj.get("success") is not True:
                raise RuntimeError("rejected")
            return obj.get("obj")
        finally:
            con.close()

    def xray(args, body=b""):
        if not binary:
            raise RuntimeError("server_binary")
        proc = subprocess.run(
            [binary] + args, input=body, capture_output=True, timeout=15
        )
        if proc.returncode:
            raise RuntimeError("xray")
        return proc.stdout.decode()

    def generate(profile):
        with socket.socket(
            socket.AF_INET6 if ":" in listen else socket.AF_INET
        ) as sock:
            try:
                sock.bind((listen, profile["port"]))
            except OSError:
                raise RuntimeError("busy")
        keys = parse_keys(xray(["x25519"]))
        if set(keys) != {"private", "public"}:
            raise RuntimeError("keygen")
        config, payload = build_payload(profile, listen, keys)
        xray(
            ["run", "-test", "-c", "stdin:"],
            json.dumps({"inbounds": [config]}).encode(),
        )
        return payload

    try:
        req = json.load(sys.stdin)
        listen = req["listen"]
        binary = locate_xray(req["binary"])
        reply = {"profiles": deploy(req["profiles"], listen, api, generate)}
    except RuntimeError as err:
        reply = {"error": str(err)}
    except ssl.SSLError:
        reply = {"error": "tls"}
    except (OSError, subprocess.TimeoutExpired):
        reply = {"error": "connection"}
    except Exception:
        reply = {"error": "schema"}
    print("PW " + json.dumps(reply), flush=True)
