from .common import locate_xray, parse_keys
from .profiles import transport


# Эту функцию исполняет только сервер по SSH. Закрытый ключ остаётся на нём.
def server_agent():
    import ipaddress
    import json
    import os
    import signal
    import socket
    import ssl
    import subprocess
    import sys
    import tempfile
    import time

    os.umask(0o077)

    def send(**kw):
        print("PW " + json.dumps(kw), flush=True)

    def abort(*_):
        raise SystemExit(2)

    for sig in (signal.SIGALRM, signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, abort)
    live = {}

    def stop():
        for child, _, _ in live.values():
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        live.clear()

    def run(*args):
        p = subprocess.run(
            [binary, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            encoding="utf-8",
            errors="replace",
        )
        return p.returncode, p.stdout

    def check_target(host):
        try:
            ctx = ssl.create_default_context()
            ctx.set_alpn_protocols(["h2"])
            with socket.create_connection((host, 443), timeout=5) as sock:
                if not ipaddress.ip_address(sock.getpeername()[0]).is_global:
                    return "not_public"
                with ctx.wrap_socket(sock, server_hostname=host) as tls:
                    if (
                        tls.version() != "TLSv1.3"
                        or tls.selected_alpn_protocol() != "h2"
                    ):
                        return "tls13_h2"
            return "ok"
        except (OSError, ValueError):
            return "target_tls"

    def config(q):
        spec = transport(q["mode"])
        user = {"id": q["uid"]}
        if spec["flow"]:
            user["flow"] = spec["flow"]
        stream = {
            "network": spec["network"],
            "security": "reality",
            "realitySettings": {
                "show": False,
                "dest": q["host"] + ":443",
                "serverNames": [q["host"]],
                "privateKey": private,
                "shortIds": [q["sid"]],
            },
        }
        if spec["server"]:
            stream["xhttpSettings"] = spec["server"]
        return {
            "log": {"loglevel": "warning", "access": access},
            "inbounds": [
                {
                    "listen": listen,
                    "port": q["port"],
                    "protocol": "vless",
                    "settings": {"clients": [user], "decryption": "none"},
                    "streamSettings": stream,
                }
            ],
            "outbounds": [
                {"tag": "deny", "protocol": "blackhole"},
                {"tag": "test", "protocol": "freedom"},
            ],
            "routing": {
                "domainStrategy": "AsIs",
                "rules": [
                    {
                        "type": "field",
                        "network": "tcp",
                        "port": "443",
                        "domain": [
                            "full:www.google.com",
                            "full:example.com",
                            "full:www.gstatic.com",
                            "full:speed.cloudflare.com",
                        ],
                        "outboundTag": "test",
                    }
                ],
            },
        }

    with tempfile.TemporaryDirectory(prefix="pw-long-") as directory:
        try:
            send(ready=True)
            while True:
                signal.alarm(150)
                line = sys.stdin.readline()
                if not line:
                    break
                q = json.loads(line)
                act = q["act"]
                if act == "bye":
                    break
                if act == "init":
                    listen = str(ipaddress.ip_address(q["listen"]))
                    binary = locate_xray(q["binary"])
                    if not binary:
                        send(error="server_binary")
                        continue
                    code, text = run("version")
                    if code or not text.lower().startswith("xray"):
                        send(error="server_binary")
                        continue
                    version = text.splitlines()[0][:80]
                    code, text = run("x25519")
                    keys = parse_keys(text)
                    if code or set(keys) != {"private", "public"}:
                        send(error="keygen")
                        continue
                    private = keys.pop("private")
                    send(version=version, pub=keys["public"], clock=int(time.time()))
                elif act == "ping":
                    send(pong=True)
                elif act == "target":
                    send(result=check_target(q["host"]))

                elif act == "start":
                    slot = int(q["slot"])
                    if slot in live or len(live) >= 8:
                        send(error="operation")
                        continue
                    cfg = os.path.join(directory, "s%d.json" % slot)
                    access = os.path.join(directory, "s%d.log" % slot)
                    with socket.socket(
                        socket.AF_INET6 if ":" in listen else socket.AF_INET
                    ) as sock:
                        try:
                            sock.bind((listen, q["port"]))
                        except OSError:
                            send(result="busy")
                            continue
                    with open(cfg, "w") as f:
                        json.dump(config(q), f)
                    open(access, "w").close()
                    code, _ = run("run", "-test", "-c", cfg)
                    if code:
                        send(result="server_config")
                        continue
                    child = subprocess.Popen(
                        [binary, "run", "-c", cfg],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    live[slot] = [child, access, 0]
                    time.sleep(0.45)
                    send(result="ok" if child.poll() is None else "server_start")
                elif act == "hits":
                    slot = int(q["slot"])
                    child, access, pos = live[slot]
                    with open(access, "rb") as f:
                        f.seek(pos)
                        data = f.read(262144).lower()
                        live[slot][2] = f.tell()
                    hits = [
                        h
                        for h in (
                            "www.google.com",
                            "www.gstatic.com",
                            "example.com",
                            "speed.cloudflare.com",
                        )
                        if any(
                            b"accepted" in line and (h + ":443").encode() in line
                            for line in data.splitlines()
                        )
                    ]
                    send(alive=child.poll() is None, hits=hits)
                else:
                    send(error="operation")
        finally:
            signal.alarm(0)
            stop()
    send(done=True)
