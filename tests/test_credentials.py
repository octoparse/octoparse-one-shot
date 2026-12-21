import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from octoparse_one_shot.credentials import CredentialError, load_api_key, save_api_key


class CredentialTests(unittest.TestCase):
    def test_import_keeps_key_out_of_repository_and_env_has_precedence(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": folder}, clear=True):
                path = save_api_key("sample-secret")
                self.assertEqual(path, Path(folder) / "octoparse-one-shot" / "credentials.json")
                self.assertEqual(load_api_key(), "sample-secret")
                self.assertEqual(json.loads(path.read_text())["apiKey"], "sample-secret")
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "environment-secret"}):
                    self.assertEqual(load_api_key(), "environment-secret")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions only")
    def test_rejects_world_readable_credential_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": folder}, clear=True):
                path = save_api_key("sample-secret")
                path.chmod(0o644)
                with self.assertRaises(CredentialError):
                    load_api_key()


if __name__ == "__main__":
    unittest.main()
