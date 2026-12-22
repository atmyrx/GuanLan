import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from kline_archive import ARCHIVE, archive_pair, days, plan, read
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class ArchiveContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ns = {"DATA_DIR": self.root, "json": json, "date": date,
                   "MA_FAST": 20, "MA_SLOW": 60}
        for file, functions in (("tech_check.py", ["load_matrix", "judge_stock"]),
                                ("settle_results.py", ["local_close", "scan_stop_hit"]),
                                ("kline_snapshot.py", ["snapshot_kline"])):
            functions_from(BASE / file, functions, self.ns)

    def write_pair(self, d, price):
        for kind, fields, values in (
                ("daily", ["ts_code", "close", "vol", "low", "high"],
                 ["600000.SH", price, 100, price-1, price+1]),
                ("adj", ["ts_code", "adj_factor"], ["600000.SH", 1])):
            (self.root / f"kline_{kind}_{d}.json").write_text(json.dumps({
                "_meta": {"trade_date": d}, "fields": fields, "items": [values]}),
                encoding="utf-8")

    def test_all_three_consumers_preserve_observations(self):
        start = date(2026, 1, 1)
        dates = [(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(62)]
        for i, d in enumerate(dates):
            self.write_pair(d, 10+i)
        self.assertEqual(plan(self.root, 60)["candidate_days"], dates[:2])
        self.assertFalse((self.root / ARCHIVE).exists())
        def observations():
            matrix = self.ns["load_matrix"](dates[-1])
            return (matrix, self.ns["judge_stock"](matrix[1]["600000.SH"]),
                    self.ns["local_close"](dates[0]),
                    self.ns["scan_stop_hit"]("600000", "2025-12-31", "2026-01-02", 9.5, "up"))
        original = observations()
        self.assertEqual(original[-1], ("2026-01-01", 9.5, 1))
        for d in dates[:2]:
            self.assertEqual(archive_pair(self.root, d), "archived_verified")
            self.assertEqual(archive_pair(self.root, d), "already_verified")
            for kind in ("daily","adj"):
                (self.root / f"kline_{kind}_{d}.json").unlink()
        self.assertEqual(observations(), original)
        api = Mock(side_effect=AssertionError("no refetch"))
        self.assertEqual(self.ns["snapshot_kline"](dates[0], api)["status"], "skip")
        api.assert_not_called()

    def test_conflict_and_damage_do_not_create_false_stop_result(self):
        d = "20260101"
        self.write_pair(d, 10)
        archive_pair(self.root, d)
        self.write_pair(d, 11)
        with self.assertRaises(ValueError):
            archive_pair(self.root, d)
        (self.root / f"kline_adj_{d}.json").unlink()
        with self.assertRaises(ValueError):
            read(self.root, d, "adj")
        (self.root / f"kline_daily_{d}.json").unlink()
        (self.root / ARCHIVE / (d + ".zip")).write_bytes(b"bad archive")
        self.assertEqual(self.ns["scan_stop_hit"]("600000", "2025-12-31",
                         "2026-01-01", 9.5, "up"), (None,None,None))
        self.assertEqual(self.ns["snapshot_kline"](d, Mock())["status"], "fail")

    def test_compact_copy_preserves_source_and_matrix(self):
        from kline_archive import compact_copy
        source = self.root / "market_data"
        source.mkdir()
        self.root = source
        self.ns["DATA_DIR"] = source
        start = date(2026, 1, 1)
        for i in range(61):
            self.write_pair((start + timedelta(days=i)).strftime("%Y%m%d"), 10+i)
        (source / "extra.json").write_bytes(b"preserve")
        before = {p.name:p.read_bytes() for p in source.iterdir()}
        original = self.ns["load_matrix"]("20260302")
        dest = source.parent / "compact"
        report = compact_copy(source, dest, 60)
        self.assertFalse(report["source_deletion"])
        self.assertEqual(report["archived_dates"], ["20260101"])
        self.assertEqual({p.name:p.read_bytes() for p in source.iterdir()}, before)
        self.assertFalse((dest/"kline_daily_20260101.json").exists())
        self.assertEqual((dest/"extra.json").read_bytes(), b"preserve")
        self.ns["DATA_DIR"] = dest
        self.assertEqual(self.ns["load_matrix"]("20260302"), original)
        with self.assertRaises(FileExistsError):
            compact_copy(source, dest, 60)
        with self.assertRaises(ValueError):
            compact_copy(source, source/"nested", 60)
    def test_snapshot_second_write_failure_recovers_pair(self):
        from unittest.mock import patch
        from ledger_io import atomic_write_json

        day = "20260105"
        daily = {"fields": ["ts_code", "close", "vol"], "items": [["600000.SH", 10, 100]]}
        adj = {"fields": ["ts_code", "adj_factor"], "items": [["600000.SH", 2]]}
        api = Mock(side_effect=[daily, adj])
        self.ns.update(datetime=datetime,
                       pull_one=lambda fn, *args: fn(*args),
                       time=Mock(), PACING=0, FIELDS_DAILY="", FIELDS_ADJ="")

        def fail_second(path, value):
            if Path(path).name == "kline_adj_20260105.json":
                raise OSError("simulated second write failure")
            return atomic_write_json(path, value)

        snapshot = self.ns["snapshot_kline"]
        with patch("ledger_io.atomic_write_json", side_effect=fail_second):
            self.assertEqual(snapshot(day, api)["status"], "fail")
        self.assertEqual(api.call_count, 2)
        self.assertTrue((self.root / "kline_daily_20260105.json").exists())
        self.assertIsNone(read(self.root, day, "daily"))
        self.assertIsNone(read(self.root, day, "adj"))
        self.assertNotIn(day, days(self.root))

        no_network = Mock(side_effect=AssertionError("must recover staged pair"))
        self.assertEqual(snapshot(day, no_network)["status"], "ok")
        no_network.assert_not_called()
        self.assertEqual(read(self.root, day, "daily")["items"], daily["items"])
        self.assertEqual(read(self.root, day, "adj")["items"], adj["items"])
        self.assertEqual(snapshot(day, no_network)["status"], "skip")

    def test_missing_pair_never_archived(self):
        self.write_pair("20260101", 10)
        (self.root / "kline_adj_20260101.json").unlink()
        with self.assertRaises(FileNotFoundError):
            archive_pair(self.root, "20260101")
        self.assertTrue((self.root / "kline_daily_20260101.json").is_file())
        self.assertFalse((self.root / ARCHIVE / "20260101.zip").exists())