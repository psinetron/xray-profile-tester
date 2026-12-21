"""Загрузка закреплённого релиза Xray-core для локального теста."""

import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .common import Problem

BIN = Path(__file__).resolve().parents[1] / "bin"
VERSION = "26.11.9"
BASE = f"https://github.com/XTLS/Xray-core/releases/download/v{VERSION}"
# Размер ZIP и SHA-256 из метаданных релиза XTLS/Xray-core.
ASSETS = {
    "windows-32": (
        16380276,
        "a5b6d456688612b678d2d528626d192972c96e645ae4e1e7fbb2566421f60bce",
    ),
    "windows-64": (
        16697596,
        "1262522266337b824f07beb8e1375786b437683b3890105469088f8e17e0a69d",
    ),
    "windows-arm64-v8a": (
        15008516,
        "9fdd48ff890e54ffdc37f92df9037c940fe4d4f914755b70cc644b97e9678a83",
    ),
    "linux-32": (
        15985369,
        "225343a01db48e23c1d3091e7fa45971b0d12c20943927846a4a87da374e384d",
    ),
    "linux-64": (
        16754078,
        "b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82",
    ),
    "linux-arm32-v5": (
        15995406,
        "b6c0ace0208f57a7dfbdd5320566ec92b84d276bdc0d911a239bbc3433e84612",
    ),
    "linux-arm32-v6": (
        15986365,
        "955be2b84854ba566b2afc6c20186967e5a0ce7b2078e0f4e9a99e3aac662f38",
    ),
    "linux-arm32-v7a": (
        15967355,
        "19c51e08a6562705fb1cb032a84fd87df21d7e27b194f035be7e754dbe3a97b3",
    ),
    "linux-arm64-v8a": (
        15231921,
        "64ed6858982a7f5eb85d88b811089063bd4f17561f4c8f44e0f1dc8e6f6430be",
    ),
    "linux-loong64": (
        15850075,
        "00b1f594b2199df13e55a4e5fda1b468353c0c2d3efbe18ea3b08de29611586b",
    ),
    "linux-mips32": (
        24865673,
        "4ceb213ad7cd8c1fc9250bb886e730665cddb9dfe891291b09231a204f8ba6ef",
    ),
    "linux-mips32le": (
        24722238,
        "793dc40029283eb9ccead188b05abf0d34b64aab16ad1f6eadd204963a54837b",
    ),
    "linux-mips64": (
        14829892,
        "5dfa670184e3174e9d1a585116c2abff9049992dec5dfd763b067a53030153ed",
    ),
    "linux-mips64le": (
        14748938,
        "bc84f436a76c429e5bab46ef0c2338ee67d049ec5f9b7676611ead2bc0276f77",
    ),
    "linux-ppc64": (
        15351423,
        "bc54aa3b0d6e6946fd64eb61cf2889d3c8854cbf125f937a4e05baef7a340fa4",
    ),
    "linux-ppc64le": (
        15330651,
        "3a4a7b48c75445eda394e31d1ce329ec88f9b157871a4fb1ea9b16443f372e20",
    ),
    "linux-riscv64": (
        15938762,
        "296884b8601ee95dba31e6664c6121d80e33697382a1f564f05b028e61601a84",
    ),
    "linux-s390x": (
        16301981,
        "5657912fbd7429d8a0202dccd8815a297fe49d009216a5359af238ebb6f0db4c",
    ),
    "macos-64": (
        16509590,
        "488963e676e06f5e48547f9dd38116aaca8de4234959b4272ae8f284e658dfd0",
    ),
    "macos-arm64-v8a": (
        15319055,
        "233f0c66681cd0726f81a6b2b6ed6a5710869e312047b522e46ed53035bebd26",
    ),
}


def windows_arch(cpu):
    return {
        "amd64": "64",
        "x86_64": "64",
        "x86": "32",
        "i386": "32",
        "i686": "32",
        "arm64": "arm64-v8a",
        "aarch64": "arm64-v8a",
    }.get(cpu.lower())


def detect():
    system = platform.system()
    cpu = platform.machine().lower()
    if system == "Windows":
        native = os.environ.get("PROCESSOR_ARCHITEW6432") or cpu
        arch = windows_arch(native)
        if not arch:
            raise Problem(f"Автозагрузка для Windows ({native}) не поддерживается.")
        return "windows-" + arch
    if system == "Darwin" and cpu == "x86_64":
        # На Apple Silicon Python может выполняться через Rosetta.
        try:
            translated = (
                subprocess.run(
                    ["/usr/sbin/sysctl", "-n", "sysctl.proc_translated"],
                    capture_output=True,
                    timeout=3,
                ).stdout.strip()
                == b"1"
            )
        except (OSError, subprocess.TimeoutExpired):
            translated = False
        if translated:
            cpu = "arm64"
    os_name = {"Darwin": "macos", "Linux": "linux"}.get(system)
    arch = {
        "x86_64": "64",
        "amd64": "64",
        "i386": "32",
        "i486": "32",
        "i586": "32",
        "i686": "32",
        "arm64": "arm64-v8a",
        "aarch64": "arm64-v8a",
        "armv7l": "arm32-v7a",
        "armv6l": "arm32-v6",
        "armv5tel": "arm32-v5",
        "loongarch64": "loong64",
        "ppc64": "ppc64",
        "ppc64le": "ppc64le",
        "riscv64": "riscv64",
        "s390x": "s390x",
    }.get(cpu)
    target = f"{os_name}-{arch}"
    if target not in ASSETS:
        raise Problem(f"Автозагрузка для {system} ({cpu}) не поддерживается.")
    return target


def executable(target):
    return "xray.exe" if target.startswith("windows-") else "xray"


def destination(target):
    return BIN / f"xray-{VERSION}-{target}{Path(executable(target)).suffix}"


def cached():
    try:
        path = destination(detect())
    except Problem:
        return None
    if not path.is_symlink() and path.is_file() and os.access(path, os.X_OK):
        return str(path)
    return None


def fetch(target, archive):
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if not curl:
        raise Problem("Для загрузки и теста требуется curl.")
    size, _ = ASSETS[target]
    url = f"{BASE}/Xray-{target}.zip"
    print(
        f"Скачиваю Xray {VERSION} ({target}, {size / 1048576:.1f} МиБ) с GitHub…",
        flush=True,
    )
    try:
        response = subprocess.run(
            [
                curl,
                "-q",
                "--fail",
                "--progress-bar",
                "--location",
                "--max-redirs",
                "5",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--connect-timeout",
                "15",
                "--max-time",
                "150",
                "--retry",
                "1",
                "--max-filesize",
                str(size),
                "--output",
                str(archive),
                url,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=None if sys.stderr.isatty() else subprocess.DEVNULL,
            timeout=320,
        )
    except subprocess.TimeoutExpired:
        raise Problem("Истекло время загрузки Xray с GitHub.") from None
    if response.returncode:
        raise Problem(
            f"Не удалось загрузить Xray с GitHub (curl {response.returncode}). Проверьте сеть или укажите локальный файл."
        )


def unpack(target, archive, binary):
    size, expected = ASSETS[target]
    if (
        archive.stat().st_size != size
        or hashlib.sha256(archive.read_bytes()).hexdigest() != expected
    ):
        raise Problem("Размер или SHA-256 архива Xray не совпадает. Запуск отменён.")
    try:
        with zipfile.ZipFile(archive) as z:
            files = [
                f for f in z.infolist() if f.filename.lower() == executable(target)
            ]
            if (
                len(files) != 1
                or not 0 < files[0].file_size <= 128 * 1024 * 1024
                or stat.S_ISLNK(files[0].external_attr >> 16)
            ):
                raise Problem("В архиве отсутствует корректный файл xray.")
            with z.open(files[0]) as src, binary.open("xb") as out:
                shutil.copyfileobj(src, out)
    except (zipfile.BadZipFile, RuntimeError) as exc:
        raise Problem("Не удалось распаковать Xray.") from exc
    if os.name != "nt":
        binary.chmod(0o700)


def install(target):
    if target not in ASSETS:
        raise Problem("Для платформы нет проверенной сборки.")
    if BIN.is_symlink():
        raise Problem("Каталог bin не должен быть символической ссылкой.")
    BIN.mkdir(mode=0o700, exist_ok=True)
    dest = destination(target)
    if dest.exists() or dest.is_symlink():
        if not dest.is_symlink() and dest.is_file() and os.access(dest, os.X_OK):
            return str(dest)
        raise Problem(f"Путь уже занят. Проверьте {dest}.")
    with tempfile.TemporaryDirectory(dir=BIN, prefix=".download-") as tmp:
        archive = Path(tmp) / "xray.zip"
        binary = Path(tmp) / executable(target)
        fetch(target, archive)
        unpack(target, archive, binary)
        try:
            res = subprocess.run(
                [str(binary), "version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Problem(
                "Не удалось запустить загруженное ядро на этой системе."
            ) from exc
        if res.returncode or res.stdout.split()[:2] != [b"Xray", VERSION.encode()]:
            raise Problem("Версия загруженного ядра Xray не совпадает с ожидаемой.")
        # Создаём конечный файл атомарно, без замены чужой установки.
        if os.name == "nt":
            os.rename(binary, dest)
        else:
            os.link(binary, dest)
    print("SHA-256 и версия Xray проверены. Установлено в", dest)
    return str(dest)
