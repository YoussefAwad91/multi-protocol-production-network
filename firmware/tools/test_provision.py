"""Tests for provision.py. Run: python -m unittest discover -s firmware/tools -p 'test_*.py'"""
import os
import re
import stat
import tempfile
import unittest
from pathlib import Path

import provision


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.secrets = self.root / "secrets"

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *argv):
        provision.main(["--secrets-dir", str(self.secrets), *argv])

    def test_identity_rules(self):
        provision.check_identity("B-01")
        for bad in ["", "has space", "semi;colon", "x" * 33]:
            with self.assertRaises(SystemExit):
                provision.check_identity(bad)

    def test_make_psk_writes_64_hex_digits_and_refuses_overwrite(self):
        self.run_cli("make-psk", "--identity", "B-01")
        entries = provision.read_psk_file(self.secrets / provision.PSK_FILE)
        self.assertEqual(list(entries), ["B-01"])
        self.assertRegex(entries["B-01"], r"^[0-9a-f]{64}$")
        with self.assertRaises(SystemExit):
            self.run_cli("make-psk", "--identity", "B-01")

    def test_rotate_replaces_key_only(self):
        self.run_cli("make-psk", "--identity", "B-01")
        self.run_cli("make-psk", "--identity", "A-01")
        before = provision.read_psk_file(self.secrets / provision.PSK_FILE)
        self.run_cli("make-psk", "--identity", "B-01", "--rotate")
        after = provision.read_psk_file(self.secrets / provision.PSK_FILE)
        self.assertNotEqual(before["B-01"], after["B-01"])
        self.assertEqual(before["A-01"], after["A-01"])

    @unittest.skipIf(os.name == "nt", "POSIX file modes only")
    def test_psk_file_is_owner_only(self):
        self.run_cli("make-psk", "--identity", "B-01")
        mode = stat.S_IMODE((self.secrets / provision.PSK_FILE).stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_nvs_csv_has_role_identity_and_key(self):
        self.run_cli("make-psk", "--identity", "B-01")
        out = self.root / "nvs_B.csv"
        self.run_cli("nvs-csv", "--role", "B", "--transport", "tcp", "--identity", "B-01", "--out", str(out))
        text = out.read_text()
        key = provision.read_psk_file(self.secrets / provision.PSK_FILE)["B-01"]
        self.assertIn("key,type,encoding,value", text)
        self.assertIn("station,namespace,,", text)
        self.assertIn("role,data,string,B", text)
        self.assertIn("transport,data,string,tcp", text)
        self.assertIn("psk_id,data,string,B-01", text)
        self.assertIn(f"psk_key,data,string,{key}", text)

    def test_nvs_csv_rejects_unknown_role_and_missing_identity(self):
        self.run_cli("make-psk", "--identity", "B-01")
        with self.assertRaises(SystemExit):
            self.run_cli("nvs-csv", "--role", "C", "--identity", "B-01", "--out", str(self.root / "x.csv"))
        with self.assertRaises(SystemExit):
            self.run_cli("nvs-csv", "--role", "B", "--identity", "Z-99", "--out", str(self.root / "x.csv"))

    def test_board_b_needs_a_valid_transport(self):
        self.run_cli("make-psk", "--identity", "B-01")
        out = self.root / "b.csv"
        for argv in (["--role", "B"], ["--role", "B", "--transport", "udp"]):
            with self.assertRaises(SystemExit):
                self.run_cli("nvs-csv", *argv, "--identity", "B-01", "--out", str(out))

    def test_board_a_takes_no_transport(self):
        self.run_cli("make-psk", "--identity", "A-01")
        out = self.root / "a.csv"
        with self.assertRaises(SystemExit):
            self.run_cli("nvs-csv", "--role", "A", "--transport", "tcp", "--identity", "A-01", "--out", str(out))
        self.run_cli("nvs-csv", "--role", "A", "--identity", "A-01", "--out", str(out))
        text = out.read_text()
        self.assertIn("role,data,string,A", text)
        self.assertNotIn("transport,", text)

    def test_each_board_b_transport_is_written(self):
        self.run_cli("make-psk", "--identity", "B-01")
        for transport in ("tcp", "mqtt", "modbus"):
            out = self.root / f"b_{transport}.csv"
            self.run_cli("nvs-csv", "--role", "B", "--transport", transport, "--identity", "B-01", "--out", str(out))
            self.assertIn(f"transport,data,string,{transport}", out.read_text())

    def test_mode_option_is_gone(self):
        self.run_cli("make-psk", "--identity", "B-01")
        with self.assertRaises(SystemExit):
            self.run_cli("nvs-csv", "--role", "B", "--transport", "tcp", "--mode", "bench",
                         "--identity", "B-01", "--out", str(self.root / "x.csv"))

    def test_mosquitto_conf_is_psk_only_on_8883_and_loopback_on_1883(self):
        self.run_cli("make-psk", "--identity", "B-01")
        out = self.root / "mosquitto.conf"
        self.run_cli("mosquitto-conf", "--out", str(out))
        text = out.read_text()
        self.assertRegex(text, r"listener 8883 0\.0\.0\.0")
        self.assertRegex(text, r"listener 1883 127\.0\.0\.1")
        self.assertIn("tls_version tlsv1.2", text)
        self.assertIn("use_identity_as_username true", text)
        self.assertIn(f"psk_file {(self.secrets / provision.PSK_FILE).resolve()}", text)
        self.assertNotRegex(text, re.compile(r"certfile|keyfile|cafile", re.I))
        self.assertNotRegex(text, r"[0-9a-f]{64}")  # the key itself must not be in the config

    def test_mosquitto_conf_needs_psk_file(self):
        with self.assertRaises(SystemExit):
            self.run_cli("mosquitto-conf", "--out", str(self.root / "m.conf"))

    def test_nvs_bin_needs_idf(self):
        old = os.environ.pop("IDF_PATH", None)
        try:
            with self.assertRaises(SystemExit):
                self.run_cli("nvs-bin", "--csv", "x.csv", "--out", str(self.root / "x.bin"))
        finally:
            if old is not None:
                os.environ["IDF_PATH"] = old


if __name__ == "__main__":
    unittest.main()
