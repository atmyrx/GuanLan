"""Atomic single-file persistence tests; temporary directories only."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "ledger_io_under_test", BASE / "ledger_io.py")
io = importlib.util.module_from_spec(spec)
spec.loader.exec_module(io)


class LedgerIOTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.target = self.root / "synthetic.json"
        self.original = b'{"cash": 1000}'
        self.target.write_bytes(self.original)

    def assert_unchanged_and_clean(self):
        self.assertEqual(self.target.read_bytes(), self.original)
        self.assertEqual(set(self.root.iterdir()), {self.target})

    def test_successful_json_replacement(self):
        value = {"cash": 995, "name": "合成账户"}
        io.atomic_write_json(self.target, value)
        self.assertEqual(
            json.loads(self.target.read_text(encoding="utf-8")), value)
        self.assertEqual(set(self.root.iterdir()), {self.target})

    def test_nonfinite_numbers_rejected_before_disk_changes(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=str(value)):
                with self.assertRaises(ValueError):
                    io.atomic_write_json(self.target, {"cash": value})
                self.assert_unchanged_and_clean()

    def test_fsync_failure_preserves_old_file(self):
        with patch.object(io.os, "fsync",
                          side_effect=OSError("synthetic sync failure")):
            with self.assertRaises(OSError):
                io.atomic_write_bytes(self.target, b'{"cash": 995}')
        self.assert_unchanged_and_clean()

    def test_replace_failure_preserves_old_file(self):
        with patch.object(io.os, "replace",
                          side_effect=OSError("synthetic replace failure")):
            with self.assertRaises(OSError):
                io.atomic_write_bytes(self.target, b'{"cash": 995}')
        self.assert_unchanged_and_clean()

    def test_missing_directory_does_not_redirect_or_create(self):
        missing = self.root / "missing" / "account.json"
        with self.assertRaises(FileNotFoundError):
            io.atomic_write_json(missing, {"cash": 1})
        self.assertFalse(missing.parent.exists())
        self.assert_unchanged_and_clean()

    def test_non_bytes_payload_rejected(self):
        with self.assertRaises(TypeError):
            io.atomic_write_bytes(self.target, "not bytes")
        self.assert_unchanged_and_clean()


if __name__ == "__main__":
    unittest.main()