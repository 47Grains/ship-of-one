"""Сообщения Пульта не обрезаются молча: до предела доходят целиком, дальше — отказ без файла."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

_CO = Path(tempfile.mkdtemp(prefix="sho-msglim-co-"))
os.environ["ORCH_COMPANY"] = str(_CO)
os.environ["ORCH_MACHINE"] = "mac"
os.environ["ORCH_BUS"] = str(_CO / "bus")

ORCH = Path(__file__).resolve().parent.parent / "orchestrator"
sys.path.insert(0, str(ORCH))
sys.path.insert(0, str(ORCH / "tray"))
import messages  # noqa: E402
from test_duty import Base  # noqa: E402


class SendLimit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.saved = (messages.DIR, messages.STATE)
        messages.DIR = tmp / "messages"
        messages.STATE = tmp / "messages.state.json"

    def tearDown(self):
        messages.DIR, messages.STATE = self.saved
        self.tmp.cleanup()

    def files(self):
        return sorted(messages.DIR.glob("*.json")) if messages.DIR.exists() else []

    def test_limit_is_20000(self):
        self.assertEqual(messages.MAX_TEXT, 20000)

    def test_4001_and_19999_arrive_whole(self):
        for n in (4001, 19999, 20000):
            text = "я" * n
            m = messages.send(text)
            stored = json.loads((messages.DIR / f"{m['id']}.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["text"], text)
            self.assertEqual(len(messages.find(m["id"])["text"]), n)

    def test_20001_refused_and_no_file(self):
        with self.assertRaises(ValueError) as cm:
            messages.send("x" * 20001)
        self.assertIn("20001", str(cm.exception))
        self.assertIn("20000", str(cm.exception))
        self.assertEqual(self.files(), [])

    def test_msg_send_prints_error_and_fails(self):
        env = {**os.environ, "ORCH_COMPANY": str(_CO), "ORCH_BUS": str(_CO / "bus-cli"), "ORCH_MACHINE": "mac"}
        r = subprocess.run([sys.executable, str(ORCH / "msg"), "send", "x" * 20001], env=env,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 1)
        self.assertIn("20000", r.stdout)
        self.assertFalse(list((_CO / "bus-cli").glob("messages/*.json")))
        r = subprocess.run([sys.executable, str(ORCH / "msg"), "limit"], env=env, capture_output=True, text=True,
                           encoding="utf-8")
        self.assertEqual(r.stdout.strip(), "20000")


class HookHint(Base):
    def test_shortened_text_always_says_how_to_read_it_whole(self):
        mid = self.message("а" * 4000)
        out = self.hook("win-hint", "SessionStart")
        self.assertIn(f"msg show {mid}", out)
        self.assertNotIn("а" * 1600, out)

    def test_short_text_shown_whole_without_hint(self):
        mid = self.message("б" * 1500)
        out = self.hook("win-hint2", "SessionStart")
        self.assertIn("б" * 1500, out)
        self.assertNotIn(f"msg show {mid}", out)


if __name__ == "__main__":
    unittest.main()
