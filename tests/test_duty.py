"""Пульт ведёт одно окно и уведомление о разборе заблокированной задачи.

Хук pm-inbox-hook запускается как в жизни — отдельным процессом с JSON события на стандартном вводе, на временной
компании и временной шине.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import taskstore  # noqa: E402

HOOK = ORCH / "pm-inbox-hook"
STARTED = "Слежка за Пультом"
OTHER_WINDOW = "Пульт ведёт другое окно"


def iso(minutes_ago=0):
    return (datetime.now().astimezone() - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        t = Path(self._tmp.name)
        self.co, self.bus = t / "co", t / "co-bus"
        (self.co / "agents").mkdir(parents=True)
        (self.co / "sho1").mkdir()
        (self.co / "shared" / "handoff").mkdir(parents=True)
        (self.bus / "messages").mkdir(parents=True)
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_BUS": str(self.bus), "ORCH_MACHINE": "mac",
                    "ORCH_STORE": "files"}
        self.n = 0

    def message(self, text, minutes_ago=0):
        self.n += 1
        mid = f"20261221-2300{self.n:02d}-windows-aa{self.n:02d}"
        (self.bus / "messages" / f"{mid}.json").write_text(json.dumps(
            {"id": mid, "ts": iso(minutes_ago), "from": "coder", "machine": "windows", "to": "mac", "text": text}),
            encoding="utf-8")
        return mid

    def hook(self, sid, event="UserPromptSubmit", *extra, timeout=60):
        r = subprocess.run([sys.executable, str(HOOK), *extra], input=json.dumps(
            {"session_id": sid, "hook_event_name": event}), env=self.env, capture_output=True, text=True,
            encoding="utf-8", timeout=timeout)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        return r.stdout

    def duty(self, me="coo"):
        return json.loads((self.co / "orchestrator" / "pm-inbox" / f"duty-{me}.json").read_text(encoding="utf-8"))

    def write_duty(self, d, me="coo"):
        (self.co / "orchestrator" / "pm-inbox" / f"duty-{me}.json").write_text(json.dumps(d), encoding="utf-8")


class OneWindow(Base):
    def test_first_window_takes_role_and_gets_watch_instruction(self):
        out = self.hook("win-a", "SessionStart")
        self.assertIn(STARTED, out)
        self.assertNotIn(OTHER_WINDOW, out)
        self.assertEqual(self.duty()["session"], "win-a")

    def test_other_window_gets_one_short_line_and_nothing_else(self):
        self.hook("win-a", "SessionStart")
        self.message("новое для директора")
        out = self.hook("win-b", "SessionStart")
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertIn(OTHER_WINDOW, out)
        self.assertIn("--take win-b", out)
        self.assertNotIn(STARTED, out)
        self.assertNotIn("новое для директора", out)
        self.assertEqual(self.hook("win-b"), "")                 # и дальше — молча: ни сообщений, ни слежки

    def test_role_does_not_jump_when_owner_writes_in_other_window(self):
        self.hook("win-a", "SessionStart")
        self.hook("win-b", "SessionStart")
        for _ in range(3):
            self.assertEqual(self.hook("win-b"), "")
        self.message("для директора")
        self.assertIn("для директора", self.hook("win-a"))        # дежурное окно показывает
        self.assertEqual(self.duty()["session"], "win-a")

    def test_closed_window_loses_role_to_next_window_that_writes(self):
        self.hook("win-a", "SessionStart")
        d = self.duty()
        d["alive_at"] = iso(60)                                   # окно давно молчит: закрыто
        self.write_duty(d)
        self.message("пока никто не дежурил")
        out = self.hook("win-b")
        self.assertIn("пока никто не дежурил", out)
        self.assertEqual(self.duty()["session"], "win-b")

    def test_short_pause_does_not_take_role(self):
        self.hook("win-a", "SessionStart")
        d = self.duty()
        d["alive_at"] = iso(5)                                    # перерыв короче DUTY_GRACE (10 мин)
        self.write_duty(d)
        self.assertEqual(self.hook("win-b"), "")
        self.assertEqual(self.duty()["session"], "win-a")

    def test_take_hands_over_old_window_goes_silent_and_nothing_lost_or_doubled(self):
        self.hook("win-a", "SessionStart")
        self.message("первое")
        self.assertIn("первое", self.hook("win-a"))               # показано в окне A
        out = subprocess.run([sys.executable, str(HOOK), "--take", "win-b"], env=self.env, capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("win-b", out.stdout)
        self.assertIn(STARTED, out.stdout)                        # новое окно сразу получает команду слежки
        self.assertEqual(self.duty()["session"], "win-b")
        self.message("второе")
        self.assertEqual(self.hook("win-a"), "")                  # прежнее окно умолкло
        shown = self.hook("win-b")
        self.assertIn("второе", shown)
        self.assertNotIn("первое", shown)                         # «что показано» общая у роли: дважды не показано
        self.assertEqual(self.hook("win-b"), "")

    def test_old_watch_ends_itself_without_message_after_take(self):
        self.hook("win-a", "SessionStart")
        subprocess.run([sys.executable, str(HOOK), "--take", "win-b"], env=self.env, capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
        r = subprocess.run([sys.executable, str(HOOK), "--watch", "win-a"], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)       # вернулась сама, не по таймауту
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_watch_marks_liveness_and_hook_does_not_repeat_instruction_while_it_lives(self):
        self.hook("win-a", "SessionStart")
        d = self.duty()
        d["watch_at"] = iso(0)                                    # слежка жива
        d["asked_at"] = iso(60)
        self.write_duty(d)
        self.assertNotIn(STARTED, self.hook("win-a"))

    def test_dead_watch_is_requested_again_but_not_on_every_prompt(self):
        self.hook("win-a", "SessionStart")
        d = self.duty()
        d["asked_at"] = iso(10)                                   # слежки нет, просили давно
        self.write_duty(d)
        self.assertIn(STARTED, self.hook("win-a"))                # Monitor истёк — напоминаем
        self.assertNotIn(STARTED, self.hook("win-a"))             # но не на каждое сообщение

    def test_simultaneous_windows_exactly_one_becomes_duty(self):
        outs = {}

        def run(i):
            outs[i] = self.hook(f"win-{i}", "SessionStart")

        threads = [threading.Thread(target=run, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(STARTED in o for o in outs.values()), 1, outs)
        self.assertEqual(sum(OTHER_WINDOW in o for o in outs.values()), 7)
        holder = self.duty()["session"]
        self.assertTrue(any(STARTED in o and f"--watch {holder}" in o for o in outs.values()))

    def test_roles_of_different_managers_are_independent(self):
        self.hook("win-a", "SessionStart")
        out = self.hook("win-x", "SessionStart", "--who", "dir-pm")
        self.assertIn(STARTED, out)
        self.assertEqual(self.duty("dir-pm")["session"], "win-x")
        self.assertEqual(self.duty()["session"], "win-a")

    def test_state_of_old_windows_seeds_the_shown_mark(self):
        d = self.co / "orchestrator" / "pm-inbox"
        d.mkdir(parents=True)
        (d / "old-window.json").write_text(json.dumps({"last": iso(1), "tasks_last": iso(1)}), encoding="utf-8")
        self.message("давнее", minutes_ago=30)
        self.message("свежее", minutes_ago=0)
        out = self.hook("win-a")
        self.assertIn("свежее", out)
        self.assertNotIn("давнее", out)                           # уже было показано прежней версией хука


class ResolutionNotice(Base):
    def entry(self, **kw):
        e = {"ts": iso(0), "from": "coo", "to": "coder", "task_id": "20261221-230000-coo-01", "status": "cancelled",
             "by": "coo", "from_status": "blocked", "note": "задача больше не нужна",
             "reason": "нужен доступ к репозиторию other"}
        e.update(kw)
        return e

    def write_log(self, path, *entries):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")

    def test_lines_say_who_what_why_then_old_report(self):
        lines = taskstore.resolution_lines(self.entry())
        self.assertEqual(len(lines), 2)
        for word in ("РАЗБОР директором", "coo", "отменил", "задача больше не нужна", "20261221-230000-coo-01"):
            self.assertIn(word, lines[0])
        self.assertIn("прежний отчёт агента: нужен доступ к репозиторию other", lines[1])
        self.assertIn("закрыл как выполненную", taskstore.resolution_lines(self.entry(status="completed"))[0])
        self.assertIn("вернул в работу", taskstore.resolution_lines(self.entry(status="pending", event="reopen"))[0])
        self.assertFalse(taskstore.is_resolution({"status": "cancelled", "from": "coo"}))     # обычная отмена — не разбор

    def test_director_notice_for_tasks_of_both_machines(self):
        self.hook("win-a", "SessionStart")
        self.write_log(self.co / "shared" / "handoff" / "log.jsonl",
                       self.entry(task_id="20261221-230001-coo-01"),
                       self.entry(task_id="20261221-230002-coo-02", status="completed", note="сделано руками"))
        self.write_log(self.bus / "log.jsonl",
                       self.entry(task_id="20261221-230003-coo-03", to="winagent", status="pending", event="reopen",
                                  note="доступ выдан"))
        out = self.hook("win-a")
        lines = out.splitlines()
        text = "\n".join(lines)
        self.assertIn("Задачи закрыты (3)", text)
        for tid, verb, note, where in (("230001", "отменил", "задача больше не нужна", "(Mac)"),
                                      ("230002", "закрыл как выполненную", "сделано руками", "(Mac)"),
                                      ("230003", "вернул в работу", "доступ выдан", "(Windows)")):
            head = next(i for i, ln in enumerate(lines) if tid in ln and "РАЗБОР директором" in ln)
            self.assertIn(where, lines[head])
            self.assertIn(verb, lines[head])
            self.assertIn(note, lines[head])
            self.assertIn("прежний отчёт агента:", lines[head + 1])      # старый отчёт — второй строкой, не первой
        self.assertNotIn("★ ТВОЯ ЗАДАЧА", text)                          # старый отчёт не подменяет разбор

    def test_tray_headline_starts_with_resolution(self):
        self.write_log(self.co / "shared" / "handoff" / "log.jsonl", self.entry())
        code = ("import sys, json; sys.path.insert(0, %r); import trayinfo; "
                "print(json.dumps(trayinfo.recent_tasks(), ensure_ascii=False))" % str(ORCH / "tray"))
        r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        item = json.loads(r.stdout.strip().splitlines()[-1])[0]
        self.assertEqual(item["status"], "cancelled")
        self.assertTrue(item["headline"].startswith("РАЗБОР директором: coo отменил"), item)
        self.assertIn("задача больше не нужна", item["headline"])
        self.assertLess(item["headline"].index("задача больше не нужна"), item["headline"].index("нужен доступ"))


if __name__ == "__main__":
    unittest.main()
