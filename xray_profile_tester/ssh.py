"""Транспорт OpenSSH и обмен сообщениями с удалёнными агентами."""

import contextlib
import inspect
import json
import os
import pathlib
import queue
import re
import shlex
import shutil
import subprocess
import threading

from .common import ERRORS, Problem, compact, locate_xray, parse_keys
from .profiles import profile_name, transport


def check_ssh(name):
    if not re.fullmatch(
        r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_:][A-Za-z0-9._:-]*", name
    ):
        raise Problem("Проверьте SSH-адрес.")


def ssh_args(host, port=None, control=None):
    check_ssh(host)
    binary = "ssh"
    if os.name == "nt":
        binary = shutil.which("ssh.exe")
        if not binary:
            raise Problem(
                "Не найден ssh.exe. Включите компонент «Клиент OpenSSH» в дополнительных компонентах Windows."
            )
    args = [
        binary,
        "-T",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ForwardX11=no",
        "-o",
        "ConnectTimeout=12",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=3",
    ]
    if control:
        args += ["-S", control, "-o", "ProxyCommand=false", "-o", "BatchMode=yes"]
    if port:
        args += ["-p", str(port)]
    return args + [host]


def remote_command(agent, *helpers):
    source = "\n".join(
        inspect.getsource(f)
        for f in (locate_xray, parse_keys, transport, profile_name, *helpers, agent)
    )
    return "python3 -I -u -c " + shlex.quote(source + "\n" + agent.__name__ + "()")


class Session:
    """Один SSH-процесс на хост. Пароль и проверку host key обрабатывает OpenSSH."""

    def __init__(self, name, host, port, cmd, control=None):
        self.name = name
        self.closed = False
        self.pending = False
        args = ssh_args(host, port, control)
        print("SSH — " + name, flush=True)
        self.p = subprocess.Popen(
            args + [cmd],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # Двоичный режим сохраняет LF для команд BusyBox даже в Windows.
            bufsize=-1,
        )
        self.q = queue.Queue()

        def reader():
            try:
                for line in self.p.stdout:
                    if line.startswith(b"PW "):
                        self.q.put(line[3:].decode("utf-8", errors="replace"))
            finally:
                self.q.put(None)

        threading.Thread(target=reader, daemon=True).start()
        try:
            self.info = self.receive(110)
        except BaseException:
            self.terminate()
            raise

    def receive(self, timeout):
        try:
            raw = self.q.get(timeout=timeout)
        except queue.Empty:
            raise Problem(self.name + ": истекло время ожидания SSH.")
        if raw is None:
            raise Problem(self.name + ": SSH закрыт. Проверьте доступ и зависимости.")
        self.pending = False
        try:
            msg = json.loads(raw)
        except ValueError:
            raise Problem(self.name + ": неожиданный ответ.")
        if "error" in msg:
            raise Problem(ERRORS.get(msg["error"], "Ошибка удалённой проверки."))
        return msg

    def call(self, request, timeout=60):
        self.pending = True
        line = request if isinstance(request, str) else compact(request)
        try:
            self.p.stdin.write((line + "\n").encode("utf-8"))
            self.p.stdin.flush()
        except OSError:
            raise Problem(self.name + ": соединение потеряно.")
        return self.receive(timeout)

    def terminate(self):
        with contextlib.suppress(OSError):
            self.p.stdin.close()
        try:
            self.p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            try:
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.p.stdout.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        confirmed = False
        try:
            if self.pending:
                self.receive(45)
            confirmed = self.call(self.finish, 10).get("done", False)
        except (OSError, Problem):
            pass
        finally:
            self.terminate()
        print(
            self.name
            + (
                " — временные процессы и файлы удалены."
                if confirmed
                else " — очистка не подтверждена. Проверьте временные процессы с файлами pw-long* на этом хосте."
            ),
            flush=True,
        )
        return confirmed


class RouterClient:
    def __init__(self, a):
        self.link = Session(
            "Роутер",
            a.router,
            a.router_port,
            "sh -c "
            + shlex.quote(
                pathlib.Path(__file__)
                .with_name("router.sh")
                .read_text(encoding="utf-8")
            ),
            a.router_control,
        )
        self.link.finish = "bye"
        self.version = self.link.info.get("xray")

    def start(self, slot, port, config):
        return self.link.call(f"start {slot} {port} " + compact(config))["result"]

    def test(self, slot, port, size):
        return self.link.call(f"test {slot} {port} {size}")

    def ping(self):
        self.link.call("ping")

    def close(self):
        return self.link.close()
