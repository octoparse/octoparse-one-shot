from contextlib import redirect_stderr, redirect_stdout
from getpass import GetPassWarning
from io import StringIO
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from octoparse_one_shot import auth_offline as offline
from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, TransportError
from octoparse_one_shot.credentials import load_api_key, save_api_key


class IsolatedAuth(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"OCTOPARSE_API_KEY": "", "XDG_CONFIG_HOME": str(self.folder)}))
        self.enterContext(patch.object(offline, "_downloads", return_value=self.folder))
        self.check = self.enterContext(patch("octoparse_one_shot.client.OctoparseClient.check_auth"))

    def invoke(self, *args, code=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main(list(args))
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn("fake-key", out.getvalue())
        self.assertNotIn("privateKey", out.getvalue())
        self.assertEqual(actual, code, out.getvalue())
        return json.loads(out.getvalue())


class TerminalTests(IsolatedAuth):
    def test_windows_links_preserve_hidden_folder_and_encode_special_characters(self):
        path = PureWindowsPath("C:/Users/张 三/.config/one #1/setup.html")
        loc = offline._page_locations(path)
        self.assertEqual(loc["pagePath"], str(path))
        self.assertEqual(loc["pageLink"], "C:/Users/张 三/.config/one #1/setup.html")
        self.assertEqual(loc["browserUrl"], "file:///C:/Users/%E5%BC%A0%20%E4%B8%89/.config/one%20%231/setup.html")

    def test_diagnostics_never_expose_error_details(self):
        with patch.object(offline, "load_api_key", side_effect=PermissionError("fake-key")):
            self.assertEqual(self.invoke("auth-setup", code=2)["reason"], "credential_read")
        with patch.object(offline, "prepare", side_effect=PermissionError("fake-key")):
            save_api_key("old")
            self.check.side_effect = TransportError("timeout")
            data = self.invoke("auth-setup", code=2)
            self.assertEqual(data["checkStatus"], "network")
            self.assertEqual(data["reason"], "session_storage")
            self.assertEqual(load_api_key(), "old")

    def test_no_hidden_prompt_or_pipe_without_user_intent(self):
        with patch("sys.stdin", StringIO("fake-key\n")):
            self.assertEqual(self.invoke("auth-import", code=1)["status"], "error")
        with patch("sys.stdin.isatty", return_value=True), \
                patch("octoparse_one_shot.cli.getpass", side_effect=GetPassWarning) as ask:
            self.invoke("auth-import", "--language", "zh", code=1)
            self.assertIn("输入不显示", ask.call_args.args[0])
        self.check.assert_not_called()

    def test_environment_takes_precedence(self):
        save_api_key("old")
        with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "fake-key"}):
            self.assertEqual(self.invoke("auth-setup")["status"], "ready")
            self.check.side_effect = TransportError("network")
            self.assertEqual(self.invoke("auth-setup", code=2),
                             {"status": "environment", "checkStatus": "network"})
            self.assertEqual(self.invoke("auth-prepare", "--replace", code=2)["status"], "environment")
            self.invoke("auth-import", code=1)
            self.invoke("auth-clear", code=1)
        self.assertEqual(load_api_key(), "old")

    def test_no_key_ci(self):
        self.assertEqual(self.invoke("doctor", code=2)["status"], "needs_auth")
        self.check.assert_not_called()

    def test_check_only_does_not_open_setup_or_change_credentials(self):
        save_api_key("old")
        self.check.side_effect = TransportError("timeout")
        with patch.object(offline, "prepare") as prepare:
            self.assertEqual(self.invoke("doctor", code=1)["status"], "error")
        prepare.assert_not_called()
        self.check.assert_called_once()
        self.assertEqual(load_api_key(), "old")

    def test_invalid_identifier(self):
        self.assertEqual(self.invoke("auth-cancel", "--session", "../outside", code=2)["status"], "invalid_session")


@unittest.skipIf(os.name == "nt" and sys.version_info < (3, 13), "Windows needs private mkdir support")
class ReceiptTests(IsolatedAuth):
    def setUp(self):
        super().setUp()
        if not shutil.which("node"):
            self.skipTest("Node.js required for receipt tests")

    def prepare(self):
        data = self.invoke("auth-prepare", "--language", "zh-CN", "--replace")
        self.assertEqual(data["status"], "waiting_for_receipt")
        self.sid = data["session"]
        self.page = Path(data["pagePath"])
        self.assertEqual(data["pageLink"], self.page.as_posix())
        self.assertEqual(data["browserUrl"], self.page.as_uri())
        self.receipt = Path(data["receiptPath"])
        html = self.page.read_text(encoding="utf-8")
        self.assertNotIn("{{", html)
        self.assertNotIn("fetch(", html)
        self.assertNotIn("privateKey", re.search(r"const setup = (.+);", html)[1])
        self.assertNotIn("fake-key", html)
        self.assertIn("connect-src 'none'", html)
        self.assertIn('language.value = "zh"', html)
        self.data = json.loads(re.search(r"const setup = (.+);", html)[1])
        self.assertNotIn("d", self.data["publicKey"])

    def encrypt(self):
        script = Path(offline.__file__).with_name("auth_encrypt.js")
        code = script.read_text(encoding="utf-8") + """
const fixture = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
encryptReceipt(fixture.publicKey, fixture.kid, 'fake-key').then(x => process.stdout.write(x));
"""
        # Keep the bundle out of Windows' command-line length limit.
        fixture = self.folder / "encrypt.cjs"
        fixture.write_text(code, encoding="utf-8")
        blob = subprocess.check_output(["node", str(fixture)], input=json.dumps(self.data).encode())
        self.assertNotIn(b"fake-key", blob)
        self.receipt.write_bytes(blob)

    def finish(self, status, *args):
        result = self.invoke("auth-finish", "--session", self.sid, *args, code=0 if status == "ready" else 2)
        self.assertEqual(result["status"], status)

    def test_success_missing_and_replay(self):
        self.prepare()
        self.finish("missing_receipt")
        self.encrypt()
        self.finish("ready")
        self.assertFalse(self.page.exists())
        self.assertFalse(self.receipt.exists())
        self.assertEqual(load_api_key(), "fake-key")
        self.finish("expired")
        self.check.assert_called_once()

    def test_invalid_and_renamed_receipt(self):
        self.prepare()
        self.receipt.write_bytes(b"x"*20000)
        self.finish("invalid_receipt")
        self.encrypt()
        renamed = self.receipt.rename(self.folder / "alternate.octoauth")
        self.finish("ready", "--receipt", str(renamed))
        self.assertTrue(renamed.exists())

    def test_cancellation_and_expiry(self):
        self.prepare()
        self.invoke("auth-cancel", "--session", self.sid)
        self.assertFalse(self.page.exists())
        self.finish("expired")
        self.prepare()
        with patch("time.time", return_value=self.data["expires"] + 1):
            self.finish("expired")
        self.assertFalse(self.page.exists())
        self.check.assert_not_called()

    def test_unsafe_files_and_paths_are_rejected(self):
        self.prepare()
        self.finish("invalid_receipt", "--receipt", "relative.octoauth")
        self.finish("invalid_receipt", "--receipt", str(self.page))
        self.receipt.mkdir()
        self.finish("invalid_receipt")
        self.check.assert_not_called()

    def test_expiry_during_verification_keeps_previous_key(self):
        save_api_key("old")
        self.prepare()
        self.encrypt()
        with patch("time.time", return_value=self.data["expires"] - 5) as clock:
            self.check.side_effect = lambda: setattr(clock, "return_value", self.data["expires"] + 1)
            self.finish("expired")
        self.assertEqual(load_api_key(), "old")

    def test_busy_and_completed_sessions_cannot_overwrite(self):
        self.prepare()
        self.encrypt()
        self.check.side_effect = lambda: self.assertEqual(
            offline.finish(self.sid, None, False)["status"], "busy")
        self.finish("ready")
        self.check.assert_called_once()
        self.prepare()
        save_api_key("another-key")
        self.finish("changed")
        self.assertEqual(load_api_key(), "another-key")

    def test_cancel_and_replace_during_verification(self):
        save_api_key("old")
        self.prepare()
        self.encrypt()
        self.check.side_effect = lambda: offline.finish(self.sid, None, True)
        self.finish("cancelled")
        self.assertEqual(load_api_key(), "old")
        self.prepare()
        self.encrypt()
        self.check.side_effect = lambda: save_api_key("newer")
        self.finish("changed")
        self.assertEqual(load_api_key(), "newer")

    def test_cross_session_receipt_and_invalid_key(self):
        save_api_key("old")
        self.assertEqual(self.invoke("auth-prepare", code=2)["status"], "configured")
        self.prepare()
        self.encrypt()
        original, original_id = self.receipt, self.sid
        self.prepare()
        self.finish("invalid_receipt", "--receipt", str(original))
        self.check.assert_not_called()
        self.sid = original_id
        self.check.side_effect = ApiError(401, "InvalidApiKey", "fake-key")
        self.finish("invalid")
        self.assertEqual(load_api_key(), "old")

    def test_network_failure_does_not_overwrite(self):
        save_api_key("old")
        self.prepare()
        self.encrypt()
        self.check.side_effect = TransportError("fake-key")
        self.finish("network")
        self.assertEqual(load_api_key(), "old")
        self.assertTrue(self.receipt.exists())
        self.check.assert_called_once()
        self.check.side_effect = None
        self.finish("ready")
        self.assertFalse(self.receipt.exists())
        self.finish("expired")
        self.assertEqual(load_api_key(), "fake-key")

    def test_explicit_setup_is_always_offline_including_legacy_flag(self):
        save_api_key("old")
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS not allowed")), \
                patch("http.client.HTTPSConnection.request", side_effect=AssertionError("No HTTP")):
            for extra in ([], ["--check-network"]):
                data = self.invoke("auth-prepare", "--language", "zh", "--replace", *extra)
                self.assertEqual(data["status"], "waiting_for_receipt")
                self.assertTrue(Path(data["pagePath"]).exists())
                self.invoke("auth-cancel", "--session", data["session"])
        self.check.assert_not_called()
        self.assertEqual(load_api_key(), "old")

    def test_combined_setup_skips_network_when_no_key_and_reuses_valid_key(self):
        data = self.invoke("auth-setup", "--language", "zh")
        self.assertEqual(data["checkStatus"], "needs_auth")
        self.assertEqual(data["status"], "waiting_for_receipt")
        self.check.assert_not_called()
        self.invoke("auth-cancel", "--session", data["session"])
        save_api_key("old")
        with patch.object(offline, "prepare") as prepare:
            self.assertEqual(self.invoke("auth-setup")["status"], "ready")
            prepare.assert_not_called()
        self.check.assert_called_once()

    def test_failure_offers_real_offline_page_without_rechecking(self):
        save_api_key("old")
        for failure, expected in [(TransportError("timeout"), "network"),
                                  (ApiError(503, "Unavailable", "unavailable"), "service"),
                                  (ApiError(401, "InvalidApiKey", "invalid"), "invalid")]:
            with self.subTest(expected=expected):
                self.check.reset_mock()
                self.check.side_effect = failure
                result = self.invoke("auth-setup", "--language", "zh")
                self.check.assert_called_once()
                self.assertEqual(result["checkStatus"], expected)
                self.assertEqual(result["status"], "waiting_for_receipt")
                self.assertTrue(Path(result["pagePath"]).is_file())
                self.assertEqual(load_api_key(), "old")
                self.invoke("auth-cancel", "--session", result["session"])

    def test_quota_does_not_prompt_for_a_new_key(self):
        save_api_key("old")
        self.check.side_effect = ApiError(429, "Quota", "quota")
        with patch.object(offline, "prepare") as prepare:
            self.assertEqual(self.invoke("auth-setup", code=1)["errorCode"], "Quota")
            prepare.assert_not_called()

    def test_unavailable_runtime(self):
        with patch.object(shutil, "which", return_value=None):
            data = self.invoke("auth-prepare", code=2)
            self.assertEqual(data["status"], "unavailable")
            self.assertEqual(data["reason"], "crypto_runtime")
        self.check.assert_not_called()
