"""Служебное слово итога в первой строке answers/<id>.md: ИТОГ / RESULT / ПІДСУМОК и «НЕ МОГУ ОТВЕТИТЬ» на трёх языках.

Прежние файлы с «ИТОГ: completed» читаются как раньше; демон закрывает задачу по файлу на любом из языков и пишет
«<слово>: cancelled — …» словом языка компании.

Запуск: python3 -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ORCH = Path(__file__).resolve().parent.parent / "orchestrator"
_TMP = tempfile.TemporaryDirectory()
CO = Path(_TMP.name) / "company"
REPO = Path(_TMP.name) / "repo-coder"
for d in (CO / "agents", CO / "shared" / "handoff" / "inbox" / "coder", CO / "shared" / "handoff" / "answers",
          CO / "orchestrator" / "runs", REPO):
    d.mkdir(parents=True, exist_ok=True)
(CO / "agents" / "coder.json").write_text(json.dumps({"name": "coder", "repo": str(REPO), "sees": []}), encoding="utf-8")
(CO / "SCHEMA.md").write_text("# SCHEMA\n", encoding="utf-8")
os.environ["ORCH_COMPANY"] = str(CO)
os.environ["ORCH_MACHINE"] = "mac"
os.environ["ORCH_STORE"] = "files"
sys.path.insert(0, str(ORCH))
import daemon  # noqa: E402
import i18n  # noqa: E402
del os.environ["ORCH_STORE"]

daemon.notify = lambda *a, **k: None
daemon.phone = lambda *a, **k: None
daemon.pult_message = lambda *a, **k: None
S = daemon.STORE


def task(tid, **kw):
    t = {"id": tid, "from": "director", "to": "coder", "type": "update", "created_at": "2026-12-21T18:00:00+02:00",
         "status": "pending", "instruction": "x", "payload": {}}
    t.update(kw)
    return t


class ParseWords(unittest.TestCase):
    def test_split_result_all_languages_and_case(self):
        for head in ("ИТОГ: completed", "RESULT: completed", "ПІДСУМОК: completed", "итог: completed",
                     "result: completed", "Підсумок: completed", "  ИТОГ: completed"):
            self.assertEqual(i18n.split_result(head).strip(), "completed", head)
        for head in ("", "ИТОГ completed", "ничего", "# План к задаче"):
            self.assertIsNone(i18n.split_result(head), head)

    def test_cant_answer_all_languages(self):
        for head in ("НЕ МОГУ ОТВЕТИТЬ: нет данных", "не могу ответить", i18n.tl("en", "cant.word") + ": no data",
                     i18n.tl("uk", "cant.word") + ": немає даних"):
            self.assertTrue(i18n.is_cant_answer(head), head)
        self.assertFalse(i18n.is_cant_answer("Ответ: да"))

    def test_old_result_is_read_as_before(self):
        daemon.reload_registry()
        for n, (text, want) in enumerate([("ИТОГ: completed\nсделано", "completed"),
                                          ("ИТОГ: failed — не вышло", "failed"),
                                          ("**ИТОГ: blocked**", "blocked"),
                                          ("ИТОГ: что-то иное", ""), ("без итога", "")]):
            (daemon.ANSWERS / f"20261222-100000-old-{n:02d}.md").write_text(text, encoding="utf-8")
            self.assertEqual(daemon.answer_final(f"20261222-100000-old-{n:02d}"), want, text)


class CloseByFile(unittest.TestCase):
    def _close(self, tid, head, final):
        S.create(task(tid))
        S.claim(tid)
        S.set_manual(tid)
        (daemon.ANSWERS / f"{tid}.md").write_text(head + "\nготово", encoding="utf-8")
        daemon.reload_registry()
        daemon.check_manual_tasks()
        self.assertEqual(S.state(tid), final)

    def test_english_result_closes_task(self):
        self._close("20261222-110000-coo-01", "RESULT: completed", "completed")

    def test_ukrainian_result_closes_task(self):
        self._close("20261222-110000-coo-02", "ПІДСУМОК: failed", "failed")

    def test_russian_result_closes_task(self):
        self._close("20261222-110000-coo-03", "ИТОГ: completed", "completed")

    def test_cancel_writes_company_language_word(self):
        S.create(task("20261222-110000-coo-04"))
        i18n.set_lang("en")
        try:
            daemon.cancel_task("20261222-110000-coo-04", "note")
        finally:
            i18n.set_lang(None)
        text = (daemon.ANSWERS / "20261222-110000-coo-04.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("RESULT: cancelled — note"), text)
        self.assertEqual(daemon.answer_final("20261222-110000-coo-04"), "cancelled")

    def test_cancel_keeps_existing_line_in_other_language(self):
        S.create(task("20261222-110000-coo-05"))
        (daemon.ANSWERS / "20261222-110000-coo-05.md").write_text("ПІДСУМОК: cancelled — вже\n", encoding="utf-8")
        daemon.cancel_task("20261222-110000-coo-05", "note")
        text = (daemon.ANSWERS / "20261222-110000-coo-05.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("cancelled"), 1, text)

    def test_windows_fallback_reads_any_word(self):
        tid = "20261222-110000-coo-06"
        S.create(task(tid))
        agent, t = "coder", S.get(tid)
        S.claim(tid)
        (daemon.ANSWERS / f"{tid}.md").write_text("RESULT: completed\ndone", encoding="utf-8")
        daemon.reload_registry()
        old = daemon.run_agent, daemon.WINDOWS
        daemon.run_agent = lambda *a, **k: 0
        daemon.WINDOWS = True
        try:
            daemon._execute(agent, t, S.path(tid))
        finally:
            daemon.run_agent, daemon.WINDOWS = old
        self.assertEqual(S.state(tid), "completed")


if __name__ == "__main__":
    unittest.main()
