"""Bounded multiprocess booking contention in temporary ledgers."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
CHILD = r"""
import io,json,sys,time
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch
from filelock import FileLock
sys.path.insert(0,sys.argv[1])
import main as gl
root=Path(sys.argv[2])
symbol,request_id=sys.argv[3:5]
gl.PLUGIN_DIR=str(root)
gl.DATA_LOCK=FileLock(str(root/"fixture.lock"),timeout=15)
for key,name in (("POSITIONS_PATH","positions.json"),("TRADES_PATH","trades.json"),
                 ("ACCOUNT_PATH","account.json"),("WATCHLIST_PATH","watchlist.json")):
    setattr(gl,key,str(root/name))
(root/("ready_"+symbol+"_"+sys.argv[5])).write_text("ready",encoding="utf-8")
deadline=time.monotonic()+15
while not (root/"start").exists():
    if time.monotonic()>deadline:
        raise RuntimeError("barrier timeout")
    time.sleep(.02)
request={"command":"position_add","symbol":symbol,"params":{
    "name":"SYNTHETIC","cost":10,"shares":100,"stop_loss":9,"target":12,
    "request_id":request_id}}
out=io.StringIO()
with patch.object(gl,"_market_factor",return_value=(1.0,"synthetic",{})), \
     patch.object(gl._req,"get",side_effect=AssertionError("network forbidden")), \
     patch.object(gl._req,"post",side_effect=AssertionError("network forbidden")), \
     patch.object(gl.sys,"stdin",io.StringIO(json.dumps(request))),redirect_stdout(out):
    gl.main()
result=json.loads(out.getvalue())
assert result.get("status")=="success",result
assert result["result"].get("status")=="added",result
print(json.dumps(result))
"""

class ConcurrentBookingAcceptance(unittest.TestCase):
    def run_pair(self, same_request):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, value in (
                ("positions.json", {"positions": []}), ("trades.json", []),
                ("account.json", {"total_capital": 100000, "available_cash": 100000})):
                (root/name).write_text(json.dumps(value), encoding="utf-8")
            symbols = ["000001", "000001" if same_request else "000002"]
            processes = []
            try:
                for i, symbol in enumerate(symbols):
                    rid = "fixture:shared" if same_request else "fixture:"+symbol
                    processes.append(subprocess.Popen(
                        [sys.executable, "-B", "-c", CHILD, str(BASE), str(root),
                         symbol, rid, str(i)],
                        cwd=root, env={**os.environ, "TUSHARE_TOKEN": ""},
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8"))
                deadline = time.monotonic()+20
                while len(list(root.glob("ready_*"))) < 2:
                    if time.monotonic() > deadline or any(
                            p.poll() is not None for p in processes):
                        self.fail("children failed before contention barrier")
                    time.sleep(.02)
                (root/"start").write_text("go", encoding="utf-8")
                for process in processes:
                    stdout, stderr = process.communicate(timeout=25)
                    self.assertEqual(process.returncode, 0, stderr[-1200:])
                    self.assertEqual(json.loads(stdout)["result"]["status"], "added")
                account = json.loads((root/"account.json").read_bytes())
                trades = json.loads((root/"trades.json").read_bytes())
                positions = json.loads((root/"positions.json").read_bytes())["positions"]
                count = 1 if same_request else 2
                self.assertEqual(len(trades), count)
                self.assertEqual(len(positions), count)
                self.assertEqual(account["available_cash"], 100000-count*1005)
                self.assertEqual(len(account["_booking_receipts_v1"]), count)
                self.assertFalse((root/".real-ledger-recovery.json").exists())
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()

    def test_distinct_concurrent_buys_do_not_lose_cash_update(self):
        self.run_pair(False)

    def test_same_request_concurrent_replay_books_once(self):
        self.run_pair(True)

if __name__ == "__main__":
    unittest.main()