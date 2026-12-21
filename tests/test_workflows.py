"""Локальные тесты без SSH, панели и внешней сети."""

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from xray_profile_tester import bench, common, install, local, panel, profiles, server
from xray_profile_tester import ssh as transport_ssh
from xray_profile_tester.__main__ import main


class Clock:
    value = 0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds

    def strftime(self, *args):
        return "test"


class Device:
    def __init__(self, name, *args):
        self.info = {"xray": "test"}

    def close(self):
        return True

    def call(self, q):
        action = q.split()[0] if isinstance(q, str) else q["act"]
        if action == "init":
            return dict(pub="dummy-public-material", version="test")
        if action in ("target", "start"):
            return dict(result="ok")
        if action == "ping":
            return dict(pong=True)
        if action == "hits":
            return dict(hits=common.HOSTS, alive=True)
        if action == "test":
            size = int(q.split()[-1])
            rows = ["204 0", "204 0", "200 123"]
            if size:
                rows.append(f"200 {size}")
            return dict(
                result="ok",
                rows=[f"0 {r.split()[0]} 0.1 0.2 0.3 0.4 {r.split()[1]}" for r in rows],
            )
        raise AssertionError(action)


def profile(mode="vision", port=9443):
    return dict(core="xray", mode=mode, host="example.org", port=port, fp="chrome")


def generate(c):
    return panel.build_payload(c, "0.0.0.0", dict(private="x" * 43, public="y" * 43))[1]


class LabTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.root / "trial.json"
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        stack.enter_context(patch.object(transport_ssh, "Session", Device))
        stack.enter_context(patch.object(bench, "time", Clock()))

    def simulate(self):
        rc = main(
            [
                "bench",
                "--server",
                "vps",
                "--router",
                "router",
                "--endpoint",
                "192.0.2.1",
                "--targets",
                "example.org",
                "--ports",
                "9443,10443",
                "--rounds",
                "11",
                "--out",
                str(self.path),
            ]
        )
        self.assertEqual(rc, 0)
        return json.loads(self.path.read_text(encoding="utf-8"))

    def wizard(self, answers):
        old = Path.cwd()
        try:
            os.chdir(self.root)
            with patch("builtins.input", side_effect=answers):
                return main([])
        finally:
            os.chdir(old)

    def test_cancel_before_ssh(self):
        with patch.object(bench, "run") as action:
            answers = ["3", "192.0.2.1", "", "", "", "root@router", "", "", "", ""]
            self.assertEqual(self.wizard(answers), 0)
            action.assert_not_called()
        self.assertFalse((self.root / "reports").exists())
        self.assertIn("root@192.0.2.1", self.output.getvalue())

    def test_wizard_cancel_before_panel(self):
        self.simulate()
        path = self.root / "old report.json"
        self.path.rename(path)
        with patch.object(install, "apply") as action:
            self.assertEqual(
                self.wizard(
                    ["2", shlex.quote(str(path)), "1", "vps", "", "vpn.example.org", ""]
                ),
                0,
            )
            action.assert_not_called()
        self.assertFalse((self.root / "links").exists())

    def test_wizard_end_to_end(self):
        def fake_apply(a, profiles, listen):
            self.assertEqual(a.server, "vps")
            self.assertEqual(a.server_port, 2222)
            self.assertEqual(a.endpoint, "vpn.example.org")
            self.assertEqual([c["port"] for c in profiles], [9443, 10443])
            return [
                dict(panel.read_profile([generate(c)], c, listen), created=True)
                for c in profiles
            ]

        with patch.object(install, "apply", side_effect=fake_apply) as apply:
            answers = [
                "3",
                "vps",
                "0",
                "2222",
                "vpn.example.org",
                "router",
                "",
                "да",
                "example.org",
                "vision,xhttp",
                "10",
                "9443,9443",
                "",
                "да",
                "все",
                "да",
            ]
            self.assertEqual(self.wizard(answers), 0)
            apply.assert_called_once()
            self.assertEqual(self.wizard(["2", "1", "0"]), 0)
            apply.assert_called_once()
        self.assertEqual(len(list((self.root / "links").glob("*/*.txt"))), 2)
        self.assertEqual(len(list((self.root / "reports").glob("*.json"))), 1)

    def test_local_wizard_no_router(self):
        answers = ["", "vps", "", "vpn.example.org", "", "", "да", "0"]
        with (
            patch("xray_profile_tester.wizard.find_xray", return_value="/mock/xray"),
            patch.object(transport_ssh, "Session", side_effect=Device) as ssh,
            patch.object(bench, "LocalClient") as factory,
        ):
            device = factory.return_value
            device.version = "test"
            device.start.return_value = "ok"
            device.close.return_value = True
            device.test.side_effect = lambda slot, port, size: Device("client").call(
                f"test {slot} {port} {size}"
            )
            self.assertEqual(self.wizard(answers), 0)
            ssh.assert_called_once()
            self.assertEqual(ssh.call_args.args[1], "vps")
            self.assertEqual(device.start.call_count, 4)
            for call in device.start.call_args_list:
                cfg = call.args[2]
                self.assertNotIn("sockopt", cfg["outbounds"][0]["streamSettings"])
                self.assertEqual(cfg["inbounds"][0]["listen"], "127.0.0.1")
            device.close.assert_called_once()
        file = next((self.root / "reports").glob("*.json"))
        doc = json.loads(file.read_text(encoding="utf-8"))
        self.assertEqual(doc["source"], "local")
        self.assertEqual(len(install.select(doc, all_qualified=True)), 4)
        self.assertIn(
            "с компьютера", file.with_suffix(".md").read_text(encoding="utf-8")
        )

    def test_local_cli_conflicts(self):
        for other in (["--router", "router"], ["--router-port", "22"]):
            with self.assertRaises(SystemExit):
                main(["bench", "--plan", "--local", *other])

    def test_local_early_exit(self):
        with (
            patch("xray_profile_tester.wizard.find_xray", return_value=None),
            patch.object(transport_ssh, "Session") as ssh,
        ):
            self.assertEqual(self.wizard(["1", "0"]), 0)
            ssh.assert_not_called()

    def test_local_curl(self):
        with (
            patch("shutil.which", side_effect=["/test/xray", "/test/curl"]),
            patch("subprocess.run") as run,
        ):
            run.return_value.stdout = "Xray 1.0 https"
            source = local.LocalClient(
                "/test/xray.exe" if os.name == "nt" else "/test/xray"
            )
            run.reset_mock()
            run.return_value.stdout = "204 0 0 0 0 0"
            run.return_value.returncode = 0
            process = source.children[0] = unittest.mock.Mock()
            process.poll.return_value = None
            result = source.test(0, 32000, 1048576)
            self.assertEqual(len(result["rows"]), 4)
            for call in run.call_args_list:
                cmd = call.args[0]
                self.assertEqual(
                    cmd[cmd.index("--proxy") + 1], "socks5h://127.0.0.1:32000"
                )
                self.assertEqual(cmd[cmd.index("--noproxy") + 1], "")
                self.assertNotIn("-k", cmd)
            self.assertTrue(source.close())
            process.terminate.assert_called_once()

    def test_wizard_interrupt(self):
        with patch("builtins.input", side_effect=EOFError):
            self.assertEqual(main([]), 130)

    def test_launcher(self):
        repo = Path(__file__).resolve().parents[1]
        if os.name == "nt":
            cmd = [os.environ["COMSPEC"], "/d", "/c", "Xray-Profile-Tester.cmd"]
            cwd = repo
        else:
            cmd = [str(repo / "Xray-Profile-Tester.command")]
            cwd = self.root
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            input="0\n",
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(os.environ, XRAY_TESTER_NO_PAUSE="1"),
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Xray Profile Tester", proc.stdout)
        self.assertIn("Тест с этого компьютера", proc.stdout)

    def test_roundtrip(self):
        d = self.simulate()
        self.assertTrue(d["cleanup_confirmed"])
        for row in d["results"]:
            self.assertEqual(row["stats"]["good"], 36)
            self.assertGreaterEqual(row["stats"]["span_s"], 600)
        self.assertEqual(len(install.select(d)), 1)
        self.assertEqual(len(install.select(d, all_qualified=True)), 2)
        for file in (self.path, self.path.with_suffix(".md")):
            self.assertNotIn("dummy-public-material", file.read_text(encoding="utf-8"))
            if os.name != "nt":
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        del d["schema"], d["listen"]
        self.assertEqual(install.select(d, [9443]), [profile()])

    def test_interrupted_and_stale_stats(self):
        doc = self.simulate()
        for key in ["complete", "cleanup_confirmed"]:
            with self.assertRaises(common.Problem):
                install.select(dict(doc, **{key: False}))
        item = doc["results"][0]
        item["runs"][5]["checks"][0].update(ok=False, why="curl_28")
        with self.assertRaises(common.Problem):
            install.select(doc, [9443])
        self.assertEqual(len(install.select(doc, all_qualified=True)), 1)
        doc["results"][1]["profile"]["existing"] = True
        with self.assertRaises(common.Problem):
            install.select(doc, all_qualified=True)

    def test_missing_confirmation(self):
        doc = self.simulate()
        doc["results"][0]["runs"][0]["checks"][0]["server_hit"] = False
        with self.assertRaises(common.Problem):
            install.select(doc)

    def test_preview_offline(self):
        self.simulate()
        with patch.object(install, "apply") as action:
            self.assertEqual(main(["install", "--report", str(self.path)]), 0)
            action.assert_not_called()

    def test_export_and_no_clobber(self):
        self.simulate()
        directory = self.root / "private"
        args = [
            "install",
            "--report",
            str(self.path),
            "--apply",
            "--links",
            str(directory),
            "--endpoint",
            "192.0.2.1",
            "--server",
            "vps",
        ]
        creds = panel.read_profile([generate(profile())], profile(), "0.0.0.0")
        with patch.object(
            install, "apply", return_value=[dict(creds, created=True)]
        ) as action:
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 2)
            action.assert_called_once()
        file = directory / "PassWall-9443.txt"
        if os.name != "nt":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertIn(creds["uid"], file.read_text(encoding="utf-8"))
        self.assertNotIn(creds["uid"], self.output.getvalue())

    def test_validation(self):
        for arg in ("-oProxyCommand=bad", "a@-v", "name; touch"):
            with self.assertRaises(common.Problem):
                transport_ssh.ssh_args(arg)
        for url in (
            "http://example.org",
            "https://u:p@example.org",
            "https://example.org/?token=test",
        ):
            with self.assertRaises(common.Problem):
                install.panel_address(url)
        self.assertEqual(
            install.panel_address("https://example.org/a/panel/inbounds/")["base"],
            "/a/panel/api/",
        )
        with self.assertRaises(SystemExit):
            main(["bench", "--plan", "--ports", "9443,9443"])

    def test_failures(self):
        for line, index, size, hits, reason in [
            ("28 000 0 0 0 5 0", 0, 0, [], "curl_28"),
            ("0 204 0 0 0 1 0", 0, 0, [], "unconfirmed"),
            ("0 200 0 0 0 1 1", 3, 100, common.HOSTS, "length"),
            ("bad", 0, 0, [], "format"),
        ]:
            result = bench.measurement(line, index, size, hits)
            self.assertFalse(result["ok"])
            self.assertEqual(result["why"], reason)


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.profiles = [profile(), profile("xhttp", 10443)]

    def api(self, route, data=None):
        if route == "inbounds/list":
            return self.rows
        self.assertEqual(route, "inbounds/add")
        self.rows.append(data)

    def deploy(self):
        return panel.deploy(self.profiles, "0.0.0.0", self.api, generate)

    def test_repeat(self):
        first = self.deploy()
        second = self.deploy()
        self.assertEqual(len(self.rows), 2)
        for a, b, c in zip(first, second, self.profiles):
            self.assertTrue(a["created"])
            self.assertEqual(dict(a, created=False), b)
            url = urlsplit(profiles.link(c, b, "2001:db8::1"))
            self.assertEqual(url.hostname, "2001:db8::1")
            query = parse_qs(url.query)
            if c["mode"] == "xhttp":
                self.assertNotIn("flow", query)
                self.assertEqual(query["mode"], ["packet-up"])
                self.assertEqual(query["path"], ["/pw-test"])
            else:
                self.assertEqual(query["flow"], ["xtls-rprx-vision"])

    def test_conflict_prevents_partial_write(self):
        other = dict(generate(self.profiles[1]), remark="unrelated")
        self.rows.append(other)
        with self.assertRaisesRegex(RuntimeError, "conflict"):
            self.deploy()
        self.assertEqual(self.rows, [other])

    def test_verify(self):
        with self.assertRaisesRegex(RuntimeError, "verify"):
            panel.deploy(self.profiles, "0.0.0.0", lambda *args: [], generate)

    def test_remote_agent_sources(self):
        for command, payload, expected in [
            (
                transport_ssh.remote_command(server.server_agent),
                '{"act":"bye"}\n',
                '"done": true',
            ),
            (
                transport_ssh.remote_command(
                    panel.panel_agent,
                    panel.build_payload,
                    panel.read_profile,
                    panel.deploy,
                ),
                "{}",
                '"error": "schema"',
            ),
        ]:
            args = shlex.split(command)
            if os.name == "nt" and "server_agent()" in args[-1]:
                # SIGALRM доступен только на сервере Linux.
                compile(args[-1], "<linux-agent>", "exec")
                continue
            result = subprocess.run(
                [sys.executable, *args[1:]],
                input=payload,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn(expected, result.stdout)

    def test_key_format(self):
        for label in ("Public key", "Password (PublicKey)"):
            keys = common.parse_keys(
                "PrivateKey: " + "x" * 43 + "\n" + label + ": " + "y" * 43
            )
            self.assertEqual(set(keys), {"private", "public"})

    def test_no_token_in_argv(self):
        from types import SimpleNamespace

        a = SimpleNamespace(server="vps", server_port=None, server_xray="")
        with (
            patch(
                "getpass.getpass",
                side_effect=["https://example.org/panel-path/", "dummy-token"],
            ),
            patch("subprocess.run") as run,
            patch("shutil.which", return_value="ssh.exe"),
        ):
            run.return_value = SimpleNamespace(
                returncode=0, stdout='PW {"profiles": []}\n'
            )
            install.apply(a, self.profiles, "0.0.0.0")
            for secret in ("panel-path", "dummy-token"):
                self.assertNotIn(secret, str(run.call_args.args))
                self.assertIn(secret, run.call_args.kwargs["input"])


if __name__ == "__main__":
    unittest.main()
