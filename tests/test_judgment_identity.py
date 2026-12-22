"""Identity regression tests; synthetic rows and temporary ledgers only."""
import unittest
from judgment_identity import select_judgments, result_index, matching_result
import test_calibration_isolation as calibration_fixture


def judgment(identity, **changes):
    row = {
        "judgment_id": identity, "symbol": "600000",
        "time_window_end": "2026-09-30", "model_version": "paper-v0",
        "timestamp": "2026-09-01T10:00:00", "agent": "test",
        "source": "test", "direction": "up", "probability": .8}
    row.update(changes)
    return row


def outcome(identity, **changes):
    row = {
        "judgment_id": identity, "symbol": "600000",
        "window_end": "2026-09-30", "model_version": "paper-v0",
        "timestamp": "2026-10-01T10:00:00", "actual_direction": "up"}
    row.update(changes)
    return row


class JudgmentIdentityTests(unittest.TestCase):
    def test_independent_same_window_samples_survive(self):
        self.assertEqual(len(select_judgments([
            judgment("one"), judgment("two")])), 2)

    def test_explicit_correction_replaces_only_its_parent(self):
        rows = [judgment("one"), judgment("two"),
                judgment("three", corrects="one",
                         timestamp="2026-09-02T10:00:00")]
        selected = select_judgments(rows)
        self.assertEqual(set(selected), {("id", "two"), ("id", "three")})

    def test_conflicting_duplicate_id_rejected(self):
        with self.assertRaises(ValueError):
            select_judgments([judgment("one"),
                              judgment("one", probability=.5)])

    def test_missing_target_and_cross_scope_rejected(self):
        for changes in ({"corrects": "missing"},
                        {"corrects": "one", "symbol": "600001"},
                        {"corrects": "one", "agent": "other"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    select_judgments([judgment("one"),
                                      judgment("two", **changes)])

    def test_branch_and_cycle_rejected(self):
        cases = [
            [judgment("one"), judgment("two", corrects="one"),
             judgment("three", corrects="one")],
            [judgment("one", corrects="two"),
             judgment("two", corrects="one")]]
        for rows in cases:
            with self.assertRaises(ValueError):
                select_judgments(rows)

    def test_explicit_id_never_uses_legacy_result(self):
        legacy = outcome("unused")
        legacy.pop("judgment_id")
        self.assertIsNone(matching_result(
            judgment("one"), result_index([legacy])))

    def test_result_scope_and_outcome_conflicts_rejected(self):
        with self.assertRaises(ValueError):
            matching_result(judgment("one"), result_index([
                outcome("one", symbol="600001")]))
        with self.assertRaises(ValueError):
            result_index([outcome("one"),
                          outcome("one", actual_direction="down")])

    def test_legacy_keeps_latest_semantics(self):
        first = judgment("unused")
        first.pop("judgment_id")
        second = dict(first, timestamp="2026-09-02T10:00:00")
        self.assertEqual(list(select_judgments([first, second]).values()),
                         [second])

    def test_calibration_scores_independent_ids_separately(self):
        report = calibration_fixture.CalibrationIsolation.report(
            self, [judgment("one"), judgment("two", probability=.6)],
            [outcome("one"), outcome("two")])
        self.assertEqual(report["matched"], 2)
        self.assertEqual(report["brier"], .1)

    def test_calibration_excludes_superseded_parent(self):
        report = calibration_fixture.CalibrationIsolation.report(
            self, [judgment("one"),
                   judgment("two", corrects="one", probability=.6,
                            timestamp="2026-09-02T10:00:00")],
            [outcome("one"), outcome("two")])
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["brier"], .16)


if __name__ == "__main__":
    unittest.main()