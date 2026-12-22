"""Release-detail contracts; synthetic upstream only."""
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import numpy as np
import pandas as pd
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class UnlockSourceTests(unittest.TestCase):
    def fixture(self, frame=None, error=None):
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 10, 19, 22, 0, tzinfo=tz)
        fetch = Mock(return_value=frame, side_effect=error)
        wrong = Mock(side_effect=AssertionError("wrong endpoint"))
        ns = {
            "datetime": FixedDatetime, "timedelta": timedelta,
            "pd": pd, "np": np,
            "ak": SimpleNamespace(
                stock_restricted_release_detail_em=fetch,
                stock_rank_cxsl_ths=wrong),
            "safe_request": lambda fn, **kw: fn(**kw)}
        functions_from(BASE / "gl_datahub.py", ["_ak_share_unlock"], ns)
        return ns["_ak_share_unlock"], fetch, wrong

    def row(self, **changes):
        row = {"股票代码": "300124", "解禁时间": "2026-09-21",
               "解禁数量": 305000.0, "限售股类型": "股权激励限售股份",
               "解禁后20日涨跌幅": -3.16}
        row.update(changes)
        return row

    def test_correct_endpoint_window_and_no_post_event_return(self):
        query, fetch, wrong = self.fixture(pd.DataFrame([self.row()]))
        rows = query()
        fetch.assert_called_once_with(start_date="20260919", end_date="20261019")
        wrong.assert_not_called()
        self.assertEqual(rows[0]["股票代码"], "300124")
        self.assertEqual(rows[0]["解禁数量"], 305000.0)
        self.assertNotIn("解禁后20日涨跌幅", rows[0])
        self.assertNotIn("停牌标记", rows[0])

    def test_wrong_table_and_unavailable_source_are_not_empty_success(self):
        cases = (
            (pd.DataFrame([{"股票代码": "300124", "缩量天数": 8}]), None),
            (None, None),
            (None, RuntimeError("PRIVATE_MARKER")))
        for frame, error in cases:
            query, _, _ = self.fixture(frame, error)
            with self.assertRaises(ValueError) as caught:
                query()
            self.assertNotIn("PRIVATE_MARKER", str(caught.exception))

    def test_invalid_identity_date_and_nonfinite_number_rejected(self):
        for changes in (
            {"股票代码": "invalid"}, {"解禁时间": "2026-10-20"},
            {"解禁时间": "2026-09-18"}, {"解禁时间": "invalid"},
            {"解禁数量": float("inf")}):
            with self.subTest(changes=changes):
                query, _, _ = self.fixture(pd.DataFrame([self.row(**changes)]))
                with self.assertRaises(ValueError):
                    query()

    def test_empty_table_with_schema_is_valid_empty(self):
        query, _, _ = self.fixture(pd.DataFrame(columns=[
            "股票代码", "解禁时间", "解禁数量", "限售股类型"]))
        self.assertEqual(query(), [])


if __name__ == "__main__":
    unittest.main()