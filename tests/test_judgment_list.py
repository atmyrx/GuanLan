import json
import tempfile
import unittest
from pathlib import Path

from filelock import FileLock

from decision_audit import judgment_list


def _make_row(jid, ts, symbol, domain="real", record_kind="directional_forecast",
              thesis="测试逻辑", invalidation="跌破止损", **extra):
    base = {
        "judgment_id": jid,
        "timestamp": ts,
        "symbol": symbol,
        "domain": domain,
        "record_kind": record_kind,
        "direction": "up" if record_kind == "directional_forecast" else None,
        "probability": 0.6 if record_kind == "directional_forecast" else None,
        "time_window_end": "2026-12-18" if record_kind == "directional_forecast" else None,
        "planned_entry": 33.3,
        "stop_loss": 31.99,
        "target": 35.8,
        "thesis": thesis,
        "invalidation": invalidation,
        "timing_class": "contemporaneous",
        "agent": "观澜",
        "evidence_dims": {"technical": {"summary": "test"}},
        "evidence": "decision_snapshots/test",
        "evidence_sha256": "abc123",
        "model_version": "glm-5.3",
        "framework_hash": "[fv:629dd9e4]",
        "schema_version": 2,
        "source": "plugin-direct",
    }
    base.update(extra)
    return base


class TestJudgmentList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lock = FileLock(str(self.root / "data.lock"))

    def tearDown(self):
        self.tmp.cleanup()

    def _write_lines(self, lines):
        (self.root / "judgments.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_empty_or_missing_ledger_returns_ok_empty(self):
        res = judgment_list(self.root, self.lock)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["total_matched"], 0)
        self.assertEqual(res["returned"], 0)
        self.assertEqual(res["items"], [])

    def test_default_reverse_order_and_compact_vs_full_fields(self):
        rows = [
            _make_row("jdg.real.1", "2026-12-09T21:00:00+08:00", "600600"),
            _make_row("jdg.real.2", "2026-12-10T21:15:00+08:00", "002352"),
            _make_row("jdg.paper.3", "2026-12-10T21:20:00+08:00", "603871", domain="paper",
                      record_kind="action_rationale"),
        ]
        self._write_lines([json.dumps(r, ensure_ascii=False) for r in rows])

        compact = judgment_list(self.root, self.lock)
        self.assertEqual(compact["total_matched"], 3)
        self.assertEqual([x["judgment_id"] for x in compact["items"]],
                         ["jdg.paper.3", "jdg.real.2", "jdg.real.1"])
        self.assertIn("thesis", compact["items"][0])
        self.assertNotIn("evidence_dims", compact["items"][0])

        full = judgment_list(self.root, self.lock, full=True)
        self.assertIn("evidence_dims", full["items"][0])
        self.assertIn("evidence_sha256", full["items"][0])
        self.assertIn("framework_hash", full["items"][0])

    def test_filters_and_pagination(self):
        rows = [
            _make_row("jdg.real.1", "2026-12-09T21:00:00+08:00", "600600"),
            _make_row("jdg.real.2", "2026-12-10T21:10:00+08:00", "002352"),
            _make_row("jdg.real.3", "2026-12-10T21:15:00+08:00", "603871", record_kind="action_rationale"),
            _make_row("jdg.paper.4", "2026-12-10T21:20:00+08:00", "002352", domain="paper"),
        ]
        self._write_lines([json.dumps(r, ensure_ascii=False) for r in rows])

        by_date = judgment_list(self.root, self.lock, date="2026-12-10", domain="real")
        self.assertEqual(by_date["total_matched"], 2)
        self.assertEqual([x["symbol"] for x in by_date["items"]], ["603871", "002352"])

        by_kind = judgment_list(self.root, self.lock, start_date="2026-12-09", end_date="2026-12-10",
                                record_kind="action_rationale")
        self.assertEqual([x["judgment_id"] for x in by_kind["items"]], ["jdg.real.3"])

        by_sym = judgment_list(self.root, self.lock, symbol="002352", domain="real")
        self.assertEqual([x["judgment_id"] for x in by_sym["items"]], ["jdg.real.2"])

        page = judgment_list(self.root, self.lock, limit=1, offset=1)
        self.assertEqual(page["total_matched"], 4)
        self.assertEqual(page["returned"], 1)
        self.assertEqual(page["offset"], 1)
        self.assertEqual(page["items"][0]["judgment_id"], "jdg.real.3")

        oob = judgment_list(self.root, self.lock, limit=10, offset=99)
        self.assertEqual(oob["total_matched"], 4)
        self.assertEqual(oob["returned"], 0)
        self.assertEqual(oob["items"], [])

    def test_exact_judgment_id_returns_full_and_miss_returns_empty(self):
        rows = [_make_row("jdg.real.exact", "2026-12-10T21:15:00+08:00", "002352")]
        self._write_lines([json.dumps(r, ensure_ascii=False) for r in rows])

        hit = judgment_list(self.root, self.lock, judgment_id="jdg.real.exact")
        self.assertEqual(hit["total_matched"], 1)
        self.assertEqual(hit["returned"], 1)
        self.assertIn("evidence_dims", hit["items"][0])

        miss = judgment_list(self.root, self.lock, judgment_id="jdg.real.missing")
        self.assertEqual(miss["total_matched"], 0)
        self.assertEqual(miss["items"], [])

    def test_malformed_lines_are_skipped_without_failing(self):
        good = json.dumps(_make_row("jdg.real.ok", "2026-12-10T21:15:00+08:00", "002352"), ensure_ascii=False)
        self._write_lines(["{bad json", good, "123"])

        res = judgment_list(self.root, self.lock)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["skipped_malformed"], 2)
        self.assertEqual(res["total_matched"], 1)
        self.assertEqual(res["items"][0]["judgment_id"], "jdg.real.ok")


if __name__ == "__main__":
    unittest.main()
