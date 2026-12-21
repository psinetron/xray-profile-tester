"""Сборка исходников и переносимого комплекта Windows из одного дерева."""

import argparse
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "xray-profile-tester"
# Явный состав архива исключает личные файлы даже внутри каталогов исходников.
FILES = (
    ".gitattributes",
    ".github/workflows/test.yml",
    ".gitignore",
    "README.md",
    "Xray-Profile-Tester.cmd",
    "Xray-Profile-Tester.command",
    "pwlab.py",
    "docs/guide.md",
    "docs/development.md",
    "tools/build.py",
    "tools/windows-python.ini",
    "xray_profile_tester/router.sh",
    *(
        "xray_profile_tester/" + module + ".py"
        for module in (
            "__init__",
            "__main__",
            "bench",
            "common",
            "download",
            "install",
            "local",
            "panel",
            "profiles",
            "report",
            "server",
            "ssh",
            "wizard",
        )
    ),
    *(
        "tests/test_" + test + ".py"
        for test in ("workflows", "download", "windows", "xray", "build")
    ),
)


def source_files(root):
    for name in sorted(FILES):
        path = root / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Файл отсутствует или является ссылкой: {name}")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        if name.endswith(".cmd"):
            data = data.replace(b"\n", b"\r\n")
        yield name, data


def runtime_files(archive, root):
    settings = dict(
        line.split("=", 1)
        for line in (root / "tools/windows-python.ini")
        .read_text(encoding="ascii")
        .splitlines()
        if line
    )
    version = settings["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Неверная версия Python.")
    if archive is None:
        curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
        if not curl:
            raise ValueError("Для загрузки Python требуется curl.")
        url = f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
        data = subprocess.check_output(
            [
                curl,
                "-q",
                "--fail",
                "--location",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-filesize",
                "20971520",
                "--max-time",
                "240",
                url,
            ],
            timeout=260,
        )
    else:
        data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != settings["amd64"]:
        raise ValueError("Не совпадает SHA-256 переносимого Python.")
    with zipfile.ZipFile(io.BytesIO(data)) as runtime:
        names = runtime.namelist()
        if not {"python.exe", "LICENSE.txt"}.issubset(names) or len(set(names)) != len(
            names
        ):
            raise ValueError("Неожиданный состав ZIP Python.")
        for name in sorted(names):
            if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name):
                raise ValueError("Недопустимое имя файла в ZIP Python.")
            yield f"bin/python-{version}-amd64/{name}", runtime.read(name)


def write_archive(destination, entries):
    destination.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        path = Path(tmp) / destination.name
        with zipfile.ZipFile(path, "w") as z:
            for name, data in entries:
                member = zipfile.ZipInfo(NAME + "/" + name)
                member.create_system = 3
                mode = 0o755 if name.endswith(".command") else 0o644
                member.external_attr = (stat.S_IFREG | mode) << 16
                z.writestr(
                    member, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
                )
        with zipfile.ZipFile(path) as z:
            if z.testzip() is not None:
                raise ValueError("Ошибка проверки ZIP.")
        os.replace(path, destination)
    print(destination, hashlib.sha256(destination.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--windows-x64",
        action="store_true",
        help="Дополнительно собрать ZIP c Python для Windows x64",
    )
    parser.add_argument(
        "--python-zip",
        type=Path,
        help="Локальный проверяемый архив Python вместо загрузки",
    )
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if args.python_zip and not args.windows_x64:
        parser.error("--python-zip требует --windows-x64")
    try:
        sources = list(source_files(ROOT))
        write_archive(args.out / (NAME + ".zip"), sources)
        if args.windows_x64:
            write_archive(
                args.out / (NAME + "-windows-x64.zip"),
                [*sources, *runtime_files(args.python_zip, ROOT)],
            )
    except (ValueError, OSError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Ошибка сборки — {exc}\n")


if __name__ == "__main__":
    main()
