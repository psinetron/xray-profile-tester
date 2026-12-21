"""Проверки загрузчика с фиктивными файлами и без доступа к сети."""

import hashlib
import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from xray_profile_tester import download, local, wizard
from xray_profile_tester.__main__ import main
from xray_profile_tester.common import Problem


class DownloadTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(download, "BIN", self.root / "bin"))
        stack.enter_context(patch.dict(os.environ, {"PWLAB_XRAY": ""}))
        self.target = "macos-arm64-v8a"
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("xray", b"fake binary")
            archive.writestr("../outside", b"ignore")
        self.payload = data.getvalue()
        stack.enter_context(
            patch.dict(
                download.ASSETS,
                {
                    self.target: (
                        len(self.payload),
                        hashlib.sha256(self.payload).hexdigest(),
                    )
                },
            )
        )

    def test_platforms(self):
        for system, machine, translated, expected in [
            ("Darwin", "arm64", False, "macos-arm64-v8a"),
            ("Darwin", "x86_64", False, "macos-64"),
            ("Darwin", "x86_64", True, "macos-arm64-v8a"),
            ("Linux", "AMD64", False, "linux-64"),
            ("Linux", "aarch64", False, "linux-arm64-v8a"),
            ("Linux", "armv7l", False, "linux-arm32-v7a"),
            ("Linux", "i686", False, "linux-32"),
            ("Linux", "riscv64", False, "linux-riscv64"),
        ]:
            with (
                self.subTest(system=system, machine=machine, translated=translated),
                patch("platform.system", return_value=system),
                patch("platform.machine", return_value=machine),
                patch("subprocess.run") as run,
            ):
                run.return_value.stdout = b"1\n" if translated else b"0\n"
                self.assertEqual(download.detect(), expected)
        with (
            patch("platform.system", return_value="Unknown"),
            self.assertRaises(Problem),
        ):
            download.detect()

    def test_download_reuse(self):
        def fake(target, path):
            self.assertEqual(target, self.target)
            path.write_bytes(self.payload)

        with (
            patch.object(download, "fetch", side_effect=fake) as fetch,
            patch.object(download, "detect", return_value=self.target),
            patch("shutil.which", return_value=None),
            patch("subprocess.run") as run,
        ):
            run.return_value = subprocess.CompletedProcess(
                [], 0, f"Xray {download.VERSION} test".encode()
            )
            dest = Path(local.ensure_xray())
            self.assertEqual(local.ensure_xray(), str(dest))
            self.assertEqual(local.ensure_xray(no_download=True), str(dest))
            self.assertEqual(dest.read_bytes(), b"fake binary")
            if os.name != "nt":
                self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(download.BIN.iterdir()), [dest])
            fetch.assert_called_once()
            run.assert_called_once()

    def test_bad_digest_never_runs(self):
        def corrupt(target, path):
            path.write_bytes(b"X" + self.payload[1:])

        with (
            patch.object(download, "fetch", side_effect=corrupt),
            patch("subprocess.run") as run,
        ):
            with self.assertRaisesRegex(Problem, "SHA-256"):
                download.install(self.target)
            run.assert_not_called()
            self.assertEqual(list(download.BIN.iterdir()), [])

    def test_wrong_version_removed(self):
        with (
            patch.object(
                download, "fetch", side_effect=lambda t, p: p.write_bytes(self.payload)
            ),
            patch("subprocess.run") as run,
        ):
            run.return_value = subprocess.CompletedProcess([], 0, b"Xray 0.1")
            with self.assertRaisesRegex(Problem, "Версия"):
                download.install(self.target)
            self.assertEqual(list(download.BIN.iterdir()), [])

    def test_no_network_when_present_or_disabled(self):
        with patch.object(download, "fetch") as fetch:
            with patch("shutil.which", return_value="/existing"):
                self.assertEqual(local.ensure_xray(), "/existing")
            with patch.object(local, "find_xray", return_value=None):
                with self.assertRaises(Problem):
                    local.ensure_xray(no_download=True)
            self.assertEqual(main(["bench", "--local", "--plan"]), 0)
            fetch.assert_not_called()

    def test_wizard_default_and_manual(self):
        with (
            patch.object(download, "detect", return_value=self.target),
            patch.object(download, "install", return_value="/installed") as install,
        ):
            with (
                patch.object(wizard, "find_xray", return_value=None),
                patch("builtins.input", return_value=""),
            ):
                self.assertEqual(wizard.local_binary(), "/installed")
            with (
                patch.object(wizard, "find_xray", side_effect=[None, "/manual"]),
                patch("builtins.input", side_effect=["2", "/manual"]),
            ):
                self.assertEqual(wizard.local_binary(), "/manual")
            install.assert_called_once_with(self.target)

    def test_https_release(self):
        with (
            patch("shutil.which", return_value="/test/curl"),
            patch("subprocess.run") as run,
        ):
            run.return_value.returncode = 0
            download.fetch(self.target, self.root / "download.zip")
            argv = run.call_args.args[0]
            self.assertEqual(
                argv[-1],
                f"https://github.com/XTLS/Xray-core/releases/download/v{download.VERSION}/Xray-{self.target}.zip",
            )
            for flag in ("--proto", "--proto-redir"):
                self.assertEqual(argv[argv.index(flag) + 1], "=https")
            self.assertNotIn("-k", argv)
