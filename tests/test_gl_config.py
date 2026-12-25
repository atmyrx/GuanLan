"""Configuration tests: synthetic mappings only, no production secrets."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gl_config_test", BASE / "gl_config.py")
cfg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cfg)


class ConfigTests(unittest.TestCase):
    def test_fee_defaults_preserve_production(self):
        self.assertEqual(cfg.read_fee_config({}), {
            "stock_rate": 0.0002854, "etf_rate": 0.00025, "minimum": 5.0})

    def test_fee_overrides_and_zero_are_preserved(self):
        self.assertEqual(cfg.read_fee_config({
            "BROKER_COMMISSION_STOCK": "0.0003",
            "BROKER_COMMISSION_ETF": "0",
            "BROKER_MIN_COMMISSION": "0"}), {
                "stock_rate": 0.0003, "etf_rate": 0, "minimum": 0})

    def test_invalid_fee_values_rejected_without_echo(self):
        for key in ("BROKER_COMMISSION_STOCK", "BROKER_COMMISSION_ETF",
                    "BROKER_MIN_COMMISSION"):
            for value in ("", "synthetic-sensitive-value", "nan", "inf",
                          "-inf", "-1", True, "1001"):
                with self.subTest(key=key, kind=type(value).__name__):
                    with self.assertRaises(cfg.ConfigError) as caught:
                        cfg.read_fee_config({key: value})
                    self.assertIn(key, str(caught.exception))
                    self.assertNotIn("synthetic-sensitive-value",
                                     str(caught.exception))

    def test_token_missing_optional_and_required(self):
        self.assertEqual(cfg.read_tushare_token({}), "")
        with self.assertRaises(cfg.ConfigError):
            cfg.read_tushare_token({}, required=True)

    def test_synthetic_token_trimmed(self):
        self.assertEqual(cfg.read_tushare_token(
            {"TUSHARE_TOKEN": " synthetic-token "}, required=True),
            "synthetic-token")

    def test_token_type_error_does_not_echo_value(self):
        with self.assertRaises(cfg.ConfigError) as caught:
            cfg.read_tushare_token({"TUSHARE_TOKEN": ["synthetic-secret"]})
        self.assertNotIn("synthetic-secret", str(caught.exception))

    def test_diary_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "Plugin" / "GuanLan"
            result = cfg.read_diary_config(plugin, {})
            self.assertEqual(result["agent"], "观澜")
            self.assertEqual(result["model_version"], "glm-5.3")
            # GL-DIARY-DECOUPLE: no implicit fallback to external DailyNote directory
            self.assertIsNone(result["diary_dir"])

    def test_diary_absolute_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = cfg.read_diary_config(BASE, {
                "GUANLAN_AGENT_NAME": "TestAgent",
                "GUANLAN_MODEL_VERSION": "test-model",
                "GUANLAN_DIARY_DIR": tmp})
            self.assertEqual(result["diary_dir"], Path(tmp))
            self.assertEqual(result["agent"], "TestAgent")

    def test_diary_invalid_config_rejected(self):
        for env in (
            {"GUANLAN_AGENT_NAME": "../outside"},
            {"GUANLAN_AGENT_NAME": ""},
            {"GUANLAN_MODEL_VERSION": " "},
            {"GUANLAN_DIARY_DIR": "relative/path"},
        ):
            with self.subTest(keys=list(env)):
                with self.assertRaises(cfg.ConfigError):
                    cfg.read_diary_config(BASE, env)


if __name__ == "__main__":
    unittest.main()