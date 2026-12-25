"""Tests for provision.py. Run: python -m unittest discover -s firmware/tools -p 'test_*.py'"""
import os
import re
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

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
        for argv in (["--role", "B"], ["--role", "B", "--transport", "invalid"]):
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
        for transport in ("tcp", "udp", "mqtt", "modbus"):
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
        operator_password = self.root / "operator.passwd"
        operator_password.write_text("mct431-gateway:$7$hash\noperator-1:$7$hash\n")
        out = self.root / "mosquitto.conf"
        log_file = self.root / "mosquitto.log"
        self.run_cli(
            "mosquitto-conf", "--out", str(out),
            "--operator-password-file", str(operator_password),
            "--log-file", str(log_file),
        )
        text = out.read_text()
        self.assertRegex(text, r"listener 8883 0\.0\.0\.0")
        self.assertRegex(text, r"listener 1883 127\.0\.0\.1")
        self.assertIn("allow_anonymous false", text)
        self.assertIn(f"password_file {operator_password.resolve()}", text)
        self.assertIn(f"acl_file {(self.root / 'mqtt_operator.acl').resolve()}", text)
        self.assertIn("tls_version tlsv1.2", text)
        self.assertIn("use_identity_as_username true", text)
        self.assertIn(f"psk_file {(self.secrets / provision.PSK_FILE).resolve()}", text)
        self.assertNotRegex(text, re.compile(r"certfile|keyfile|cafile", re.I))
        self.assertNotRegex(text, r"[0-9a-f]{64}")  # the key itself must not be in the config
        acl = (self.root / "mqtt_operator.acl").read_text()
        self.assertIn("user mct431-gateway", acl)
        self.assertIn("user operator-1", acl)
        self.assertIn("topic read mct431/op/cmd/#", acl)
        self.assertIn("topic write mct431/op/status", acl)
        self.assertIn(str(log_file.resolve()), text)

    def test_mosquitto_conf_needs_psk_file(self):
        with self.assertRaises(SystemExit):
            self.run_cli("mosquitto-conf", "--out", str(self.root / "m.conf"))

    def test_mosquitto_conf_uses_secrets_dir_for_operator_password_file(self):
        self.run_cli("make-psk", "--identity", "B-01")
        operator_password = self.secrets / provision.OPERATOR_PASSWORD_FILE
        operator_password.write_text("mct431-gateway:$7$hash\n")
        out = self.root / "mosquitto.conf"

        self.run_cli("mosquitto-conf", "--out", str(out))

        self.assertIn(f"password_file {operator_password.resolve()}", out.read_text())

    def test_operator_only_mosquitto_conf_uses_alternate_port_without_psk_listener(self):
        self.secrets.mkdir(parents=True)
        operator_password = self.secrets / provision.OPERATOR_PASSWORD_FILE
        operator_password.write_text("mct431-gateway:$7$hash\noperator-1:$7$hash\n")
        out = self.root / "mosquitto_operator.conf"

        self.run_cli(
            "mosquitto-conf",
            "--out", str(out),
            "--operator-port", "1884",
            "--operator-only",
        )

        text = out.read_text()
        self.assertIn("listener 1884 127.0.0.1", text)
        self.assertNotIn("listener 8883", text)
        self.assertIn(f"password_file {operator_password.resolve()}", text)

    def test_operator_auth_generates_hashed_users_without_printing_passwords(self):
        executable = self.root / "mosquitto_passwd.exe"
        executable.touch()
        password_file = self.secrets / provision.OPERATOR_PASSWORD_FILE
        env_file = self.secrets / provision.OPERATOR_ENV_FILE
        client_file = self.secrets / provision.OPERATOR_CREDENTIALS_FILE

        def fake_passwd(command, input, **_kwargs):
            path = Path(command[-2])
            username = command[-1]
            if "-c" in command:
                path.write_text(f"{username}:$7$bridgehash\n")
            else:
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(f"{username}:$7$operatorhash\n")
            self.assertEqual(input.count("\n"), 2)
            return provision.subprocess.CompletedProcess(command, 0, "", "")

        output = StringIO()
        with patch("provision.subprocess.run", side_effect=fake_passwd), redirect_stdout(output):
            self.run_cli(
                "operator-auth",
                "--mosquitto-passwd", str(executable),
            )

        self.assertEqual(
            [line.split(":", 1)[0] for line in password_file.read_text().splitlines()],
            ["mct431-gateway", "operator-1"],
        )
        self.assertRegex(
            env_file.read_text(),
            r"^MCT431_OPERATOR_MQTT_PASSWORD=[A-Za-z0-9_-]+$",
        )
        self.assertRegex(
            client_file.read_text(),
            r"^username=operator-1\npassword=[A-Za-z0-9_-]+$",
        )
        self.assertNotIn("password=", output.getvalue())

    def test_operator_auth_refuses_overwrite_without_rotate(self):
        self.secrets.mkdir(parents=True)
        (self.secrets / provision.OPERATOR_PASSWORD_FILE).touch()
        with self.assertRaises(SystemExit):
            self.run_cli("operator-auth", "--mosquitto-passwd", "missing.exe")

    def test_operator_auth_rejects_explicit_missing_passwd_tool(self):
        with self.assertRaisesRegex(SystemExit, "not found: missing.exe"):
            self.run_cli("operator-auth", "--mosquitto-passwd", "missing.exe")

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
