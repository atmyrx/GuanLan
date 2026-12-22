"""Production booking dispatcher contracts; mock booking, no filesystem IO."""
import ast
import unittest
from pathlib import Path
from unittest.mock import Mock
from request_receipts import ReceiptError
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

def entry_for(action, booking):
    tree = ast.parse((BASE / "main.py").read_text(encoding="utf-8-sig"))
    main = next(n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == "main")
    branches = [
        n for n in ast.walk(main)
        if isinstance(n, ast.If)
        and isinstance(n.test, ast.Compare)
        and isinstance(n.test.left, ast.Name)
        and n.test.left.id == "action"
        and any(isinstance(c, ast.Constant) and c.value == action
                for c in n.test.comparators)
    ]
    if len(branches) != 1:
        raise AssertionError("Expected exactly one booking branch")
    fn = ast.parse("def entry(params, cmd, symbol):\n    pass\n").body[0]
    fn.body = branches[0].body + ast.parse("return out").body
    ns = {action: booking}
    functions_from(BASE / "main.py", ["_booking_request_id"], ns)
    module = ast.fix_missing_locations(
        ast.Module(body=[fn], type_ignores=[]))
    exec(compile(module, str(BASE / "main.py"), "exec"), ns)
    return ns["entry"]

class BookingRequestDispatchTests(unittest.TestCase):
    def arguments(self, action):
        if action == "position_add":
            return {"cost": 10, "shares": 100,
                    "stop_loss": 9, "target": 12}
        return {"sell_price": 11, "shares": 100}

    def test_ids_forwarded_from_either_location_and_missing_is_compatible(self):
        for action in ("position_add", "position_close"):
            for location in ("params", "top", "both", "missing"):
                with self.subTest(action=action, location=location):
                    booking = Mock(return_value={"status": "synthetic"})
                    params, cmd = self.arguments(action), {}
                    if location in ("params", "both"):
                        params["request_id"] = "fixture:booking:1"
                    if location in ("top", "both"):
                        cmd["request_id"] = "fixture:booking:1"
                    result = entry_for(action, booking)(
                        params, cmd, "600000")
                    self.assertEqual(result["result"]["status"], "synthetic")
                    booking.assert_called_once()
                    expected = None if location == "missing" else "fixture:booking:1"
                    self.assertEqual(
                        booking.call_args.kwargs["request_id"], expected)

    def test_disagreeing_ids_rejected_before_booking(self):
        for action in ("position_add", "position_close"):
            with self.subTest(action=action):
                booking = Mock()
                params = self.arguments(action)
                params["request_id"] = "fixture:left"
                with self.assertRaises(ReceiptError):
                    entry_for(action, booking)(
                        params, {"request_id": "fixture:right"}, "600000")
                booking.assert_not_called()

    def test_invalid_id_rejected_before_booking(self):
        for action in ("position_add", "position_close"):
            with self.subTest(action=action):
                booking = Mock()
                params = self.arguments(action)
                params["request_id"] = "../invalid"
                with self.assertRaises(ReceiptError):
                    entry_for(action, booking)(params, {}, "600000")
                booking.assert_not_called()

if __name__ == "__main__":
    unittest.main()