"""messages.overview: число непрочитанных сходится с тем, что видно в items."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

_CO = Path(tempfile.mkdtemp(prefix="sho-msg-co-"))
os.environ["ORCH_COMPANY"] = str(_CO)
os.environ["ORCH_MACHINE"] = "mac"
os.environ["ORCH_BUS"] = str(_CO / "bus")

ORCH = Path(__file__).resolve().parent.parent / "orchestrator"
sys.path.insert(0, str(ORCH))
sys.path.insert(0, str(ORCH / "tray"))
import messages  # noqa: E402


class OverviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.saved = (messages.DIR, messages.STATE)
        messages.DIR = tmp / "messages"
        messages.STATE = tmp / "messages.state.json"
        messages.DIR.mkdir()

    def tearDown(self):
        messages.DIR, messages.STATE = self.saved
        self.tmp.cleanup()

    def put(self, i):
        mid = f"20261222-{i:06d}-other-aaaa"
        (messages.DIR / f"{mid}.json").write_text(json.dumps({
            "id": mid, "ts": f"2026-12-22T00:00:{i:02d}+02:00", "from": "daemon",
            "machine": "other", "to": "all", "text": f"m{i}"}), encoding="utf-8")
        return mid

    def test_older_unread_not_in_items(self):
        # 12 входящих; два последних прочитаны, 10 старых — нет
        ids = [self.put(i) for i in range(12)]
        messages.mark_seen(ids[-2:])
        o = messages.overview(10)
        visible = sum(1 for m in o["items"] if m["unread"])
        self.assertEqual(o["unread"], 10)
        self.assertEqual(len(o["items"]), 10)
        self.assertEqual(visible, 8)
        self.assertEqual(o["unread_older"], 2)
        self.assertEqual(o["unread"], visible + o["unread_older"])

    def test_all_visible(self):
        for i in range(3):
            self.put(i)
        o = messages.overview(10)
        self.assertEqual((o["unread"], o["unread_older"]), (3, 0))


if __name__ == "__main__":
    unittest.main()
