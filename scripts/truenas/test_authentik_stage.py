import os
from pathlib import Path
import tempfile
import unittest

import authentik_stage as stage


class StageTests(unittest.TestCase):
    def test_raw_env_preserves_literals(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.env"
            old = os.umask(0o077)
            try:
                stage.envfile(p, {"SECRET": "a$#'=\"b"})
            finally:
                os.umask(old)
            self.assertEqual(p.read_text(), "SECRET=a$#'=\"b\n")
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                stage.envfile(p, {"SECRET": "other"})
            self.assertEqual(p.read_text(), "SECRET=a$#'=\"b\n")

    def test_reject_multiline_and_nul(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.env"
            for value in ("", "a\nb", "a\rb", "a\x00b"):
                with self.assertRaises(ValueError):
                    stage.envfile(p, {"SECRET": value})
                self.assertFalse(p.exists())

    def test_invalid_bundle_rejected(self):
        with self.assertRaises(ValueError):
            stage.stage("../unsafe")
