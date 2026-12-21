"""Локальный клиент Xray для Windows, macOS и Linux. Все конфигурации передаются через stdin."""

import os
import re
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import download
from .common import HOSTS, Problem, compact


def find_xray(path=None):
    explicit = path or os.environ.get("PWLAB_XRAY")
    if explicit:
        file = Path(explicit).expanduser().absolute()
        if os.name == "nt" and file.suffix.lower() != ".exe":
            return None
        return shutil.which(str(file))
    name = "xray.exe" if os.name == "nt" else "xray"
    bundled = download.BIN / name
    return shutil.which(name) or shutil.which(str(bundled)) or download.cached()


def ensure_xray(no_download=False):
    found = find_xray()
    if found:
        return found
    if os.environ.get("PWLAB_XRAY"):
        raise Problem("Проверьте путь и права на запуск файла в PWLAB_XRAY.")
    if no_download:
        raise Problem("Xray не найден. Загрузка отключена параметром --no-download.")
    return download.install(download.detect())


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


class LocalClient:
    def __init__(self, path=None):
        self.children = {}
        self.binary = find_xray(path)
        self.curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
        if not self.binary:
            raise Problem(
                "Не найден локальный Xray. Укажите --local-xray /путь/к/xray или положите исполняемый файл в bin/xray."
            )
        if not self.curl:
            raise Problem("На компьютере нужен curl с HTTPS и SOCKS5.")
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
        }

        def version(cmd):
            try:
                return subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=True,
                    env=self.env,
                ).stdout
            except (subprocess.SubprocessError, OSError) as exc:
                raise Problem(
                    "Не удалось запустить "
                    + cmd[0]
                    + ". Проверьте права и архитектуру."
                ) from exc

        v = re.match(r"(?i)xray\s+([0-9.]+)", version([self.binary, "version"]))
        if not v:
            raise Problem("Локальная программа не распознана как Xray.")
        if "https" not in version([self.curl, "-q", "-V"]).lower():
            raise Problem("На компьютере нужен curl с поддержкой HTTPS.")
        self.version = v[1]
        print("Компьютер — Xray", self.version, flush=True)

    def start(self, slot, port, config):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                return "local_busy"
        command = [self.binary, "run", "-c", "stdin:"]
        data = compact(config).encode()
        quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env)
        try:
            result = subprocess.run(
                command[:2] + ["-test"] + command[2:], input=data, timeout=10, **quiet
            )
        except subprocess.TimeoutExpired:
            return "local_config"
        if result.returncode:
            return "local_config"
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, **quiet)
        self.children[slot] = proc
        try:
            with proc.stdin:
                proc.stdin.write(data)
        except BrokenPipeError:
            return "local_start"
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3) as sock:
                    sock.sendall(b"\x05\x01\x00")
                    if sock.recv(2) == b"\x05\x00" and proc.poll() is None:
                        return "ok"
            except OSError:
                pass
            time.sleep(0.05)
        stop(proc)
        return "local_start"

    def fetch(self, port, url, connect, maximum, flags):
        cmd = [
            self.curl,
            "-q",
            "-s",
            "--noproxy",
            "",
            "--proxy",
            f"socks5h://127.0.0.1:{port}",
            "-o",
            os.devnull,
            "-w",
            "%{http_code} %{time_connect} %{time_appconnect} %{time_starttransfer} %{time_total} %{size_download}",
            "--connect-timeout",
            str(connect),
            "--max-time",
            str(maximum),
            *flags,
            url,
        ]
        try:
            r = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=self.env,
                timeout=maximum + 3,
            )
        except subprocess.TimeoutExpired:
            return f"28 000 0 0 0 {maximum} 0"
        return f"{r.returncode} {r.stdout.strip()}"

    def test(self, slot, port, size):
        proc = self.children[slot]
        if proc.poll() is not None:
            return {"result": "local_exit"}
        small = ["--max-filesize", "524288"]
        requests = [
            (f"https://{HOSTS[0]}/generate_204", 3, 5, ["-I"]),
            (f"https://{HOSTS[1]}/generate_204", 7, 12, small),
            (f"https://{HOSTS[2]}/", 7, 12, small),
        ]
        if size:
            requests.append(
                (
                    f"https://{HOSTS[3]}/__down?bytes={size}",
                    8,
                    25,
                    ["--max-filesize", str(size)],
                )
            )
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(self.fetch, port, *args) for args in requests]
            rows = [job.result() for job in jobs]
        if proc.poll() is not None:
            return {"result": "local_exit"}
        return {"result": "ok", "rows": rows}

    def ping(self):
        # Локальный процесс не требует поддержания SSH-сессии.
        pass

    def close(self):
        ok = True
        for proc in self.children.values():
            try:
                stop(proc)
            except (OSError, subprocess.TimeoutExpired):
                ok = False
        print(
            "Локальные процессы Xray остановлены."
            if ok
            else "Не удалось подтвердить остановку локального Xray."
        )
        return ok
