"""Regression tests for P0 lazy heavy imports and top-level stdio error normalization."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


class P0LazyAndErrorEnvelopeTests(unittest.TestCase):
    def run_main(self, payload):
        proc = subprocess.run(
            [sys.executable, "-B", str(BASE / "main.py")],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(BASE),
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
        return json.loads(proc.stdout.strip())

    def test_self_check_does_not_import_heavy_analytics_libs(self):
        probe = (
            "import json, sys; "
            "import main; "
            "res = main.self_check(); "
            "loaded = [m for m in ('akshare', 'pandas', 'numpy', 'pandas_ta') if m in sys.modules]; "
            "print(json.dumps({'verdict': res['verdict'], 'loaded': loaded}))"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(BASE),
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["verdict"], "MATCH")
        self.assertEqual(data["loaded"], [], f"Heavy libs eagerly imported: {data['loaded']}")

    def test_unknown_action_populates_error_and_result_envelope(self):
        reply = self.run_main(json.dumps({"command": "__p0_nonexistent_cmd__"}))
        self.assertEqual(reply["status"], "error")
        self.assertEqual(reply["error_code"], "unknown_action")
        self.assertIn("unknown_action", reply["error"])
        self.assertIn("self_check", reply["error"])
        self.assertIsInstance(reply.get("result"), dict)
        self.assertEqual(reply["result"]["error_code"], "unknown_action")
        self.assertEqual(reply["result"]["action"], "__p0_nonexistent_cmd__")

    def test_missing_symbol_populates_readable_error_field(self):
        reply = self.run_main(json.dumps({"command": "exemption_check"}))
        self.assertEqual(reply["status"], "error")
        self.assertIn("symbol", reply["error"])
        self.assertIsInstance(reply.get("result"), dict)
        self.assertEqual(reply["result"]["message"], reply["message"])

    def test_invalid_json_populates_readable_error_field(self):
        reply = self.run_main("{not-valid-json")
        self.assertEqual(reply["status"], "error")
        self.assertEqual(reply["error_code"], "invalid_json")
        self.assertIn("JSON", reply["error"])


if __name__ == "__main__":
    unittest.main()
