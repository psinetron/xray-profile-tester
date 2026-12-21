"""Проверки поддержки Windows, в том числе на других платформах."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xray_profile_tester import download, wizard
from xray_profile_tester import ssh as transport_ssh


class WindowsTests(unittest.TestCase):
    def test_platforms(self):
        for cpu, wow64, suffix in [
            ("AMD64", "", "64"),
            ("x86", "", "32"),
            ("ARM64", "", "arm64-v8a"),
            ("x86", "AMD64", "64"),
            ("AMD64", "ARM64", "arm64-v8a"),
        ]:
            with (
                self.subTest(cpu=cpu, wow64=wow64),
                patch("platform.system", return_value="Windows"),
                patch("platform.machine", return_value=cpu),
                patch.dict(os.environ, PROCESSOR_ARCHITEW6432=wow64),
            ):
                target = download.detect()
                self.assertEqual(target, "windows-" + suffix)
                self.assertIn(target, download.ASSETS)
                self.assertEqual(download.destination(target).suffix, ".exe")

    def test_extract_only_exe(self):
        import hashlib
        import zipfile

        target = "windows-64"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Папка с пробелами"
            root.mkdir()
            zip_path = root / "test.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr("xray.exe", b"fixture")
                archive.writestr("xray_no_window.cmd", b"ignore")
                archive.writestr("../outside", b"ignore")
            digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            with patch.dict(
                download.ASSETS, {target: (zip_path.stat().st_size, digest)}
            ):
                binary = root / download.executable(target)
                download.unpack(target, zip_path, binary)
                self.assertEqual(binary.read_bytes(), b"fixture")
                self.assertEqual(set(root.iterdir()), {binary, zip_path})
                self.assertFalse((root.parent / "outside").exists())

    def test_path(self):
        name = r"C:\Тест сети\bin\xray.exe"
        self.assertEqual(wizard.unquote_path('"' + name + '"'), name)
        self.assertEqual(wizard.unquote_path(name), name)

    def test_ssh_uses_lf(self):
        fake = object.__new__(transport_ssh.Session)
        fake.p = subprocess.CompletedProcess([], 0)
        fake.p.stdin = io.BytesIO()
        fake.receive = lambda timeout: {}
        fake.call("bye")
        fake.call(dict(act="ping"))
        wire = fake.p.stdin.getvalue()
        self.assertNotIn(b"\r", wire)
        self.assertEqual(wire.splitlines()[0], b"bye")
        self.assertEqual(json.loads(wire.splitlines()[1]), dict(act="ping"))

    def test_launcher_encoding(self):
        cmd = (
            Path(__file__).resolve().parents[1] / "Xray-Profile-Tester.cmd"
        ).read_bytes()
        self.assertTrue(cmd.startswith(b"@echo off\r\n"))
        self.assertNotIn(b"\n", cmd.replace(b"\r\n", b""))
        script = cmd.decode("utf-8")
        self.assertIn('pushd "%~dp0"', script)
        self.assertIn("Get-FileHash", script)
        self.assertIn("chcp 65001", script)
