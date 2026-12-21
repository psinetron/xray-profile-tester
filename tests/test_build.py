"""Проверка состава и самостоятельности двух сборок."""

import contextlib
import hashlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from tools import build
from xray_profile_tester import panel, profiles, server, ssh


class BuildTests(unittest.TestCase):
    def test_source_bundle(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            root = Path(folder).resolve()
            self.assertEqual(len(build.FILES), len(set(build.FILES)))
            for name in build.FILES:
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes((build.ROOT / name).read_bytes())
            for name in (
                "links/access.txt",
                "reports/home.json",
                "bin/xray",
                "private/settings.ini",
                ".env",
                "xray_profile_tester/my_config.py",
                "tests/test_private.py",
            ):
                extra = root / name
                extra.parent.mkdir(exist_ok=True)
                extra.write_text("private", encoding="utf-8")
            one = root / "one.zip"
            two = root / "two.zip"
            build.write_archive(one, build.source_files(root))
            build.write_archive(two, build.source_files(root))
            self.assertEqual(one.read_bytes(), two.read_bytes())
            with zipfile.ZipFile(one) as archive:
                self.assertEqual(
                    set(archive.namelist()), {f"{build.NAME}/{p}" for p in build.FILES}
                )
                self.assertTrue(
                    archive.getinfo(
                        f"{build.NAME}/Xray-Profile-Tester.command"
                    ).external_attr
                    >> 16
                    & 0o111
                )
                archive.extractall(root)
            for module in ("xray_profile_tester", "pwlab"):
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", module, "bench", "--local", "--plan"],
                    cwd=root / build.NAME,
                    capture_output=True,
                    env=dict(os.environ, PYTHONPATH="", PYTHONUTF8="1"),
                    timeout=20,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(b"vision", proc.stdout)

    def test_runtime_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "tools").mkdir()
            archive = root / "python.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("python.exe", b"fixture")
                z.writestr("LICENSE.txt", b"license")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            (root / "tools/windows-python.ini").write_text(
                f"version=3.14.11\namd64={digest}\n", encoding="ascii"
            )
            with patch("subprocess.check_output") as fetch:
                files = dict(build.runtime_files(archive, root))
                self.assertEqual(
                    files["bin/python-3.14.11-amd64/LICENSE.txt"], b"license"
                )
                archive.write_bytes(b"invalid")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    list(build.runtime_files(archive, root))
                fetch.assert_not_called()

    def test_transport_agreement(self):
        for mode in ("tcp", "vision", "xhttp"):
            with self.subTest(mode=mode):
                c = dict(
                    core="xray", mode=mode, port=9443, host="example.org", fp="chrome"
                )
                inbound, payload = panel.build_payload(
                    c, "0.0.0.0", dict(private="x" * 43, public="y" * 43)
                )
                credentials = panel.read_profile([payload], c, "0.0.0.0")
                outbound = profiles.client(
                    "192.0.2.1",
                    dict(c, uid=credentials["uid"], sid=credentials["sid"]),
                    credentials["pbk"],
                    c["fp"],
                    31000,
                )["outbounds"][0]
                uri = urlsplit(profiles.link(c, credentials, "192.0.2.1"))
                query = dict(parse_qsl(uri.query))
                report = profiles.recipe(c)
                self.assertEqual(payload["remark"], uri.fragment)
                self.assertEqual(uri.fragment, f"PWLab-{mode}-9443")
                self.assertEqual(query["type"], inbound["streamSettings"]["network"])
                self.assertEqual(query["type"], outbound["streamSettings"]["network"])
                self.assertEqual(
                    query.get("flow", ""), inbound["settings"]["clients"][0]["flow"]
                )
                self.assertEqual(report["server"]["flow"], query.get("flow", ""))
                if mode == "xhttp":
                    for k in ("path", "mode"):
                        self.assertEqual(
                            report["server"][k],
                            inbound["streamSettings"]["xhttpSettings"][k],
                        )
                        self.assertEqual(
                            query[k], outbound["streamSettings"]["xhttpSettings"][k]
                        )

    def test_remote_helpers(self):
        import shlex

        for cmd in (
            ssh.remote_command(server.server_agent),
            ssh.remote_command(
                panel.panel_agent, panel.build_payload, panel.read_profile, panel.deploy
            ),
        ):
            source = shlex.split(cmd)[-1].rsplit("\n", 1)[0]
            namespace = {}
            exec(compile(source, "<remote>", "exec"), namespace)
            self.assertEqual(
                namespace["transport"]("xhttp"), profiles.transport("xhttp")
            )
            if "build_payload" in namespace:
                c = dict(
                    core="xray",
                    mode="vision",
                    port=9443,
                    host="example.org",
                    fp="chrome",
                )
                _, payload = namespace["build_payload"](
                    c, "0.0.0.0", dict(private="x" * 43, public="y" * 43)
                )
                self.assertEqual(
                    namespace["read_profile"]([payload], c, "0.0.0.0")["port"], 9443
                )
