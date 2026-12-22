"""Explicit exit-plan confirmation; sell_check never uses this write path."""
import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path

from filelock import Timeout

from sell_checker import (
    _CHINA, _PLAN_FILES, _number, _read_evidence_rows, _time,
    read_position_snapshot, select_exit_plan,
)


_REQUIRED = frozenset({
    "position_id", "expected_version", "thesis", "invalidation",
    "hard_stop", "confirmation",
})
_OPTIONAL = frozenset({
    "structure_review", "structure_price", "catalyst_review_date",
    "target", "target_action", "target_shares",
})
_ACTIONS = ("review", "reduce", "exit", "review_protection")


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 2000


def _validated(params):
    if not isinstance(params, dict) or not _REQUIRED <= params.keys():
        return None
    if params.keys() - (_REQUIRED | _OPTIONAL):
        return None
    row = dict(params)
    if (not all(_text(row[key]) for key in ("position_id", "thesis", "invalidation"))
            or type(row["expected_version"]) is not int or row["expected_version"] < 0
            or not _number(row["hard_stop"], positive=True)
            or row["confirmation"] not in ("intraday", "close")):
        return None
    if "structure_review" in row and not _text(row["structure_review"]):
        return None
    if "structure_price" in row and (
        not _number(row["structure_price"], positive=True)
        or row["structure_price"] <= row["hard_stop"]
        or not _text(row.get("structure_review"))
    ):
        return None
    if "catalyst_review_date" in row:
        value = row["catalyst_review_date"]
        if not isinstance(value, str):
            return None
        try:
            if date.fromisoformat(value).isoformat() != value:
                return None
        except ValueError:
            return None
    if ("target" in row) != ("target_action" in row):
        return None
    if "target" in row and (not _number(row["target"], positive=True)
                            or row["target"] <= row["hard_stop"]
                            or row["target_action"] not in _ACTIONS):
        return None
    if row.get("target_action") == "reduce":
        if type(row.get("target_shares")) is not int or row["target_shares"] <= 0:
            return None
    elif "target_shares" in row:
        return None
    return row


def _replace_history(path, rows):
    text = "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                   for row in rows)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".exit-plan-", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass


def confirm_exit_plan(root, lock, *, domain, symbol, params,
                      now=lambda: datetime.now(_CHINA), approval_ref=None):
    """Called only by a separately authorized confirmation command."""
    row = _validated(params)
    if domain not in ("real", "paper") or row is None:
        return {"status": "error", "reason": "invalid_exit_plan_parameters"}
    if approval_ref is not None:
        import re
        if (not isinstance(approval_ref, str)
                or re.fullmatch(r"followup\.[0-9a-f]{64}", approval_ref) is None):
            return {"status": "error", "reason": "invalid_plan_approval_reference"}
    expected = row.pop("expected_version")
    root = Path(root)
    try:
        with lock.acquire(timeout=2):
            snapshot = read_position_snapshot(root, lock, domain=domain, symbol=symbol)
            if snapshot["status"] != "ok":
                return snapshot
            position = snapshot["position"]
            if not snapshot["identity_known"] or position.get("position_id") != row["position_id"]:
                return {"status": "blocked", "reason": "position_identity_changed_or_unknown"}
            if row.get("target_action") == "reduce" and row["target_shares"] >= position["shares"]:
                return {"status": "error", "reason": "reduction_must_be_partial"}

            path = root / _PLAN_FILES[domain]
            source = _read_evidence_rows(path, jsonl=True)
            if source["status"] == "unavailable":
                return {"status": "blocked", "reason": "exit_plan_history_unreadable"}
            history = source["rows"] or []
            if approval_ref is not None:
                previous = [item for item in history if item.get("approval_ref") == approval_ref]
                if previous:
                    if (len(previous) != 1 or previous[0].get("domain") != domain
                            or previous[0].get("symbol") != symbol
                            or previous[0].get("state") != "confirmed"
                            or previous[0].get("version") != expected + 1
                            or any(previous[0].get(k) != v for k, v in row.items())):
                        return {"status": "conflict", "reason": "plan_approval_reference_conflict"}
                    return {"status": "confirmed", "plan": previous[0], "replayed": True,
                            "scope": "original_plan_receipt_not_current_monitoring_state"}
            stamp = now()
            review_day = row.get("catalyst_review_date")
            if review_day and date.fromisoformat(review_day) < stamp.astimezone(_CHINA).date():
                return {"status": "error", "reason": "catalyst_review_date_in_past"}
            selected = select_exit_plan(history, position, as_of=stamp)
            if selected["status"] == "unavailable":
                return {"status": "blocked", "reason": selected["reason"]}
            revisions = [
                item for item in history
                if item.get("domain") == domain
                and item.get("position_id") == row["position_id"]
                and item.get("state") == "confirmed"
            ]
            if any(_time(item["effective_at"]) > stamp for item in revisions):
                return {"status": "blocked", "reason": "future_revision_or_clock_regression"}
            current = max((item["version"] for item in revisions), default=0)
            if current != expected:
                return {"status": "conflict", "reason": "exit_plan_revision_changed",
                        "current_version": current}
            recorded = dict(row, domain=domain, symbol=symbol, state="confirmed",
                            version=current + 1, confirmed_at=stamp.isoformat(),
                            effective_at=stamp.isoformat())
            if approval_ref is not None:
                recorded["approval_ref"] = approval_ref
            _replace_history(path, history + [recorded])
            return {"status": "confirmed", "plan": recorded,
                    "scope": "exit_plan_only_no_position_or_ledger_changes"}
    except Timeout:
        return {"status": "blocked", "reason": "ledger_busy"}
    except (OSError, ValueError, OverflowError):
        return {"status": "unavailable", "reason": "exit_plan_not_confirmed"}