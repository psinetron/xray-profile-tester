"""Дополнительная локальная проверка установленным ядром без открытия портов."""

import json
import os
import subprocess
import unittest

from xray_profile_tester.common import parse_keys
from xray_profile_tester.panel import build_payload, read_profile
from xray_profile_tester.profiles import client

XRAY = os.environ.get("PWLAB_XRAY")


@unittest.skipUnless(XRAY, "Для проверки ядром задайте PWLAB_XRAY")
class XrayTest(unittest.TestCase):
    def test_config_pairs(self):
        for mode in ("vision", "tcp", "xhttp"):
            with self.subTest(mode=mode):
                output = subprocess.run(
                    [XRAY, "x25519"], capture_output=True, check=True, timeout=10
                )
                keys = parse_keys(output.stdout.decode())
                c = dict(
                    mode=mode, host="example.org", core="xray", port=9443, fp="chrome"
                )
                inbound, payload = build_payload(c, "0.0.0.0", keys)
                credentials = read_profile([payload], c, "0.0.0.0")
                q = dict(
                    c, uid=credentials["uid"], sid=credentials["sid"], path="/pw-test"
                )
                outbound = client("192.0.2.1", q, keys["public"], "chrome", 31000)
                for cfg in ({"inbounds": [inbound]}, outbound):
                    r = subprocess.run(
                        [XRAY, "run", "-test", "-c", "stdin:"],
                        input=json.dumps(cfg).encode(),
                        capture_output=True,
                        timeout=15,
                    )
                    self.assertEqual(r.returncode, 0)
