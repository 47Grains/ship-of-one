"""Разбор заблокированных задач директором: blocked → cancelled | completed | pending.

Один набор тестов на оба хранилища (files и sqlite): переходы, обязательная причина, журнал, закрытый путь
для агента (MCP), шина (статус меняет машина-хозяин), повтор (демон берёт задачу как новую), команды tasks,
проверка самодиагностики и хука Пульта.

Запуск: python3 -m unittest discover -s tests
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import diagnose  # noqa: E402
import taskstore  # noqa: E402
import tasks_mcp  # noqa: E402
from test_taskstore import make_task  # noqa: E402

TID = "20261221-200000-coo-01"
REASON = "нужен доступ к репозиторию coder"
AR = {"repo": "coder", "what": "правка", "why": "нужно"}


def blocked_task(store, tid=TID, to="coder"):
    store.create(make_task(tid, to=to))
    assert store.claim(tid)
    store.block(tid, REASON, AR)
    assert store.state(tid) == "blocked"


class Mixin:
    """Тесты, общие для обоих хранилищ. make_store() — в наследниках."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.inbox = self.dir / "inbox"
        self.inbox.mkdir()
        self.store = self.make_store()
        blocked_task(self.store)

    def tearDown(self):
        if hasattr(self.store, "close_db"):
            self.store.close_db()
        self._tmp.cleanup()

    # ---- переходы и причина

    def test_three_exits_with_note(self):
        for i, new in enumerate(("cancelled", "completed", "pending")):
            tid = f"20261221-2001{i:02d}-coo-01"
            blocked_task(self.store, tid)
            self.store.resolve_blocked(tid, new, "решение директора", by="coo")
            self.assertEqual(self.store.state(tid), new)

    def test_note_is_required(self):
        for new in ("cancelled", "completed", "pending"):
            for note in ("", "   ", None):
                with self.assertRaises(taskstore.BadTransition) as cm:
                    self.store.resolve_blocked(TID, new, note)
                self.assertIn("--note", str(cm.exception))
                self.assertEqual(self.store.state(TID), "blocked")

    def test_wrong_target_and_wrong_source(self):
        with self.assertRaises(taskstore.BadTransition):
            self.store.resolve_blocked(TID, "failed", "x")
        with self.assertRaises(taskstore.BadTransition):
            self.store.resolve_blocked(TID, "processing", "x")
        self.store.create(make_task("20261221-200200-coo-01"))
        with self.assertRaises(taskstore.BadTransition):           # pending — не повод для разбора
            self.store.resolve_blocked("20261221-200200-coo-01", "cancelled", "x")
        self.assertEqual(self.store.state("20261221-200200-coo-01"), "pending")
        with self.assertRaises(taskstore.NotFound):
            self.store.resolve_blocked("нет-такой", "cancelled", "x")

    def test_block_reason_kept_and_resolution_appended(self):
        self.store.resolve_blocked(TID, "cancelled", "не нужно", by="coo")
        t = self.store.get(TID)
        self.assertEqual(t["status"], "cancelled")
        self.assertTrue(t["result"].startswith(REASON))            # причина блокировки не затёрта
        self.assertIn("coo: не нужно", t["result"])                # итог дописан
        self.assertEqual(t["access_request"], AR)
        h = t["history"][-1]
        self.assertEqual((h["by"], h["from_status"], h["status"], h["note"], h["blocked_reason"]),
                         ("coo", "blocked", "cancelled", "не нужно", REASON))

    def test_event_has_who_from_to_and_reason(self):
        self.store.resolve_blocked(TID, "completed", "сделано руками", by="coo")
        ev = self.store.events(TID)[-1]
        self.assertEqual((ev["by"], ev["from_status"], ev["status"], ev["note"], ev["reason"]),
                         ("coo", "blocked", "completed", "сделано руками", REASON))
        self.assertEqual((ev["from"], ev["to"], ev["task_id"]), ("coo", "coder", TID))   # прежний формат записи цел
        self.assertEqual([e["status"] for e in self.store.events(TID)], ["blocked", "completed"])

    def test_reopen_event_marked(self):
        self.store.resolve_blocked(TID, "pending", "доступ выдан", by="coo")
        ev = self.store.events(TID)[-1]
        self.assertEqual((ev["status"], ev["event"], ev["from_status"], ev["by"]), ("pending", "reopen", "blocked", "coo"))

    # ---- закрытый путь: агент и демон этого не могут

    def test_ordinary_calls_cannot_leave_blocked(self):
        s = self.store
        for call in (lambda: s.cancel(TID, "x"), lambda: s.close(TID, "completed", "x"),
                     lambda: s.recover(TID), lambda: s._transition(TID, "pending"),
                     lambda: s._transition(TID, "completed"), lambda: s._transition(TID, "cancelled", note="x")):
            with self.assertRaises(taskstore.BadTransition):
                call()
            self.assertEqual(s.state(TID), "blocked")
        with self.assertRaises(taskstore.BadTransition):
            s.close(TID, "failed", "x")
        with self.assertRaises(taskstore.BadTransition):
            s._transition(TID, "processing")

    def test_agent_mcp_cannot_close_or_reopen_own_blocked(self):
        for scope in (TID, None):                                  # сервер на одну задачу и общий
            srv = tasks_mcp.Server(self.store, scope)
            names = {t["name"] for t in tasks_mcp.tool_defs(bool(scope))}
            self.assertFalse({"reopen", "resolve"} & names)
            for name, args in (("close", {"status": "completed", "result": "готово"}),
                               ("cancel", {"note": "x"}), ("block", {"reason": "ещё раз"})):
                if scope is None:
                    args = {"id": TID, **args}
                if scope and name == "cancel":
                    continue
                with self.assertRaises(taskstore.BadTransition):
                    srv.call(name, args)
            self.assertEqual(self.store.state(TID), "blocked")

    # ---- повтор: как новая задача

    def test_reopen_resets_task_to_fresh_pending(self):
        self.store.resolve_blocked(TID, "pending", "доступ выдан", by="coo")
        t = self.store.get(TID)
        self.assertEqual(t["status"], "pending")
        for k in ("result", "access_request", "resolution"):
            self.assertNotIn(k, t)
        self.assertEqual(t["history"][-1]["blocked_reason"], REASON)       # но прежнее — в истории
        self.assertEqual(t["history"][-1]["access_request"], AR)
        self.assertEqual([x["id"] for x in self.store.find(status="pending")], [TID])
        self.assertTrue(self.store.claim(TID))                              # claim берёт её как новую
        self.store.close(TID, "completed", "ok")
        self.assertEqual(self.store.state(TID), "completed")
        self.assertEqual(self.store.get(TID)["result"], "ok")

    def test_open_listing_after_resolution(self):
        self.assertEqual([t["id"] for t in self.store.find(status=list(taskstore.OPEN))], [TID])
        self.store.resolve_blocked(TID, "cancelled", "не нужно")
        self.assertEqual(self.store.find(status=list(taskstore.OPEN)), [])

    # ---- шина

    def test_other_machine_task_refused_with_hint(self):
        tid = "20261221-200300-coo-01"
        self.make_foreign_blocked(tid)
        for new in ("cancelled", "completed", "pending"):
            with self.assertRaises(taskstore.NotOwner) as cm:
                self.store.resolve_blocked(tid, new, "x")
            self.assertIn("другой машины", str(cm.exception))
            self.assertIn("закрывайте её там", str(cm.exception))
            self.assertEqual(self.store.state(tid), "blocked")


class FilesResolve(Mixin, unittest.TestCase):
    def make_store(self):
        return taskstore.FileStore(self.inbox, self.dir / "log.jsonl")

    def make_foreign_blocked(self, tid):
        bus = self.dir / "bus" / "inbox" / "winagent"
        (self.inbox / "winagent").mkdir()
        self.store.link_remote_inbox("winagent", bus)         # папка агента другой машины — ссылка в шину
        t = make_task(tid, to="winagent")
        t["status"] = "blocked"
        (bus / f"{tid}.blocked.json").write_text(json.dumps(t), encoding="utf-8")

    def test_files_follow_status_names(self):
        self.store.resolve_blocked(TID, "pending", "доступ выдан")
        self.assertEqual(sorted(p.name for p in (self.inbox / "coder").iterdir()), [f"{TID}.json"])


class SqliteResolve(Mixin, unittest.TestCase):
    def make_store(self):
        return taskstore.SqliteStore(self.dir / "tasks.db", self.inbox, self.dir / "log.jsonl",
                                     bus_inbox=self.dir / "bus" / "inbox", remote_agents=("winagent",))

    def make_foreign_blocked(self, tid):
        self.store.create(make_task(tid, to="winagent"))          # origin=remote: задача агента другой машины
        self.store._conn().execute("UPDATE tasks SET status='blocked' WHERE id=?", (tid,))   # итог пришёл из шины

    def test_bus_origin_task_is_ours_and_mirrored(self):
        tid = "20261221-200400-win-01"
        bus = self.dir / "bus" / "inbox"
        (bus / "coder").mkdir(parents=True)
        (bus / "coder" / f"{tid}.json").write_text(json.dumps(make_task(tid, frm="win")), encoding="utf-8")
        moved, _ = self.store.receive_from_bus(bus, ["coder"])
        self.assertEqual(moved, [(tid, "coder")])
        self.assertTrue(self.store.claim(tid))
        self.store.block(tid, "нужен доступ")
        self.store.resolve_blocked(tid, "pending", "доступ выдан", by="coo")
        self.assertEqual(self.store.state(tid), "pending")
        self.assertTrue((bus / "coder" / f"{tid}.json").exists())             # файл в шине повторяет статус
        self.assertFalse((bus / "coder" / f"{tid}.blocked.json").exists())


# ------------------------------------------------------------------------------------------ команды и демон

class CompanyCase(unittest.TestCase):
    KIND = "sqlite"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name).resolve()
        self.co, self.repo = t / "co", t / "repo-coder"
        (self.co / "agents").mkdir(parents=True)
        (self.co / "sho1").mkdir()
        (self.co / "sho1" / "company.json").write_text(json.dumps({"director": "coo"}), encoding="utf-8")
        (self.co / "shared" / "handoff" / "inbox" / "coder").mkdir(parents=True)
        self.repo.mkdir()
        (self.co / "agents" / "coder.json").write_text(json.dumps({"name": "coder", "repo": str(self.repo), "sees": []}),
                                                       encoding="utf-8")
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac", "ORCH_BUS": str(t / "bus"),
                    "ORCH_PROJECTS": str(t / "projects"), "ORCH_STORE": self.KIND}
        self.saved = os.environ.get("ORCH_STORE")
        os.environ["ORCH_STORE"] = self.KIND
        self.store = taskstore.open_store(self.co, "mac", bus=t / "bus")
        blocked_task(self.store)

    def tearDown(self):
        if hasattr(self.store, "close_db"):
            self.store.close_db()
        if self.saved is None:
            os.environ.pop("ORCH_STORE", None)
        else:
            os.environ["ORCH_STORE"] = self.saved
        self._tmp.cleanup()

    def tasks(self, *args, ok=True):
        r = subprocess.run([sys.executable, "-I", str(ORCH / "tasks"), *args], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def state(self):
        s = taskstore.open_store(self.co, "mac")
        try:
            return s.state(TID)
        finally:
            if hasattr(s, "close_db"):
                s.close_db()

    def test_cancel_close_reopen_need_note(self):
        for args in (("cancel", TID), ("close", TID, "completed"), ("reopen", TID)):
            r = self.tasks(*args, ok=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("--note", r.stderr)
            self.assertEqual(self.state(), "blocked")

    def test_close_failed_not_allowed_from_blocked(self):
        r = self.tasks("close", TID, "failed", "--note", "x", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state(), "blocked")

    def test_cancel_with_note(self):
        self.assertIn("blocked", self.tasks("list", "--open").stdout)
        self.tasks("cancel", TID, "--note", "не нужно")
        self.assertEqual(self.state(), "cancelled")
        self.assertNotIn(TID, self.tasks("list", "--open").stdout)
        shown = json.loads(self.tasks("show", TID).stdout)
        self.assertEqual(shown["events"][-1]["by"], "coo")                 # директор — из настроек компании
        self.assertIn(REASON, shown["task"]["result"])

    def test_close_completed_with_note(self):
        self.tasks("close", TID, "completed", "--note", "сделал сам")
        self.assertEqual(self.state(), "completed")

    def test_reopen_and_daemon_takes_it_as_new(self):
        r = self.tasks("reopen", TID, "--note", "доступ выдан", "--by", "coo")
        self.assertIn("pending", r.stdout)
        self.assertEqual(self.state(), "pending")
        d = subprocess.run([sys.executable, str(ORCH / "daemon.py"), "--dry-run"], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", timeout=120)
        self.assertEqual(d.returncode, 0, d.stderr[-2000:])
        self.assertIn(f"[dry-run] взял бы {TID}", d.stdout)

    def test_reopen_refused_for_not_blocked(self):
        self.store.create(make_task("20261221-200500-coo-01"))
        r = self.tasks("reopen", "20261221-200500-coo-01", "--note", "x", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не blocked", r.stderr)

    def test_other_machine_task_refused_by_command(self):
        (self.co / "agents" / "winagent.json").write_text(
            json.dumps({"name": "winagent", "repo": str(self.repo), "sees": [], "machine": "windows"}), encoding="utf-8")
        tid = "20261221-200600-coo-01"
        if self.KIND == "files":
            bus = self.co.parent / "bus" / "inbox" / "winagent"
            self.store.link_remote_inbox("winagent", bus)
            t = make_task(tid, to="winagent")
            t["status"] = "blocked"
            (bus / f"{tid}.blocked.json").write_text(json.dumps(t), encoding="utf-8")
        else:
            self.store.close_db()
            self.store = taskstore.open_store(self.co, "mac", bus=self.co.parent / "bus")
            self.store.create(make_task(tid, to="winagent"))
            self.store._conn().execute("UPDATE tasks SET status='blocked' WHERE id=?", (tid,))
        for args in (("cancel", tid, "--note", "x"), ("close", tid, "completed", "--note", "x"),
                     ("reopen", tid, "--note", "x")):
            r = self.tasks(*args, ok=False)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn("другой машины", r.stderr)
            self.assertIn("windows", r.stderr)


class CompanyCaseFiles(CompanyCase):
    KIND = "files"


# ------------------------------------------------------------------------------------------ самодиагностика

class Diagnose(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.co = self.t / "co"
        self.saved = os.environ.get("ORCH_STORE")
        for d in ("agents", "sho1", "shared/handoff/inbox/coder", "shared/handoff/answers", "orchestrator/runs"):
            (self.co / d).mkdir(parents=True)
        os.environ["ORCH_STORE"] = "sqlite"
        self.store = taskstore.open_store(self.co, "mac")

    def tearDown(self):
        self.store.close_db()
        if self.saved is None:
            os.environ.pop("ORCH_STORE", None)
        else:
            os.environ["ORCH_STORE"] = self.saved
        self._tmp.cleanup()

    def check(self):
        return {c["id"]: c for c in diagnose.check_store(diagnose.Ctx(self.co))}["store.blocked"]

    def test_none(self):
        self.assertEqual(self.check()["status"], "ok")

    def test_blocked_count_and_oldest(self):
        for tid, created in (("20261201-100000-coo-01", "2026-12-01T10:00:00+02:00"),
                             ("20261215-100000-coo-01", "2026-12-15T10:00:00+02:00")):
            self.store.create(make_task(tid, created_at=created))
            self.store.claim(tid)
            self.store.block(tid, "ждёт")
        c = self.check()
        self.assertEqual(c["status"], "warn")
        self.assertIn("2, старейшая от 2026-12-01", c["detail"])
        self.assertNotIn("Заблокированные задачи", c["detail"])      # название уже в заголовке
        self.assertIn("tasks show <id>", c["action"])
        self.assertIn("cancel|close|reopen <id> --note", c["action"])

    def test_files_store_counted_too(self):
        os.environ["ORCH_STORE"] = "files"
        fs = taskstore.FileStore(self.co / "shared" / "handoff" / "inbox", self.co / "shared" / "handoff" / "log.jsonl")
        blocked_task(fs)
        c = self.check()
        self.assertEqual(c["status"], "warn")
        self.assertTrue(c["detail"].startswith("1,"), c["detail"])


class PultHook(unittest.TestCase):
    """Хук Пульта нужен окну директора и тем, кто помечен в реестре pult_window; агенты демона (manages) — нет."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name).resolve()
        self.co = t / "co"
        (self.co / "agents").mkdir(parents=True)
        (self.co / "sho1").mkdir()
        (self.co / "sho1" / "company.json").write_text(json.dumps({"director": "coo"}), encoding="utf-8")
        self.pm = t / "repo-pm"
        self.pm.mkdir()
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac"}

    def tearDown(self):
        self._tmp.cleanup()

    def pm_entry(self, **extra):
        (self.co / "agents" / "pm-x.json").write_text(json.dumps(
            {"name": "pm-x", "repo": str(self.pm), "sees": [], "manages": ["coder"], **extra}), encoding="utf-8")

    def hook(self, *args):
        r = subprocess.run([sys.executable, str(ORCH / "install-director-hook"), *args], env=self.env,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_daemon_agent_window_is_not_checked(self):
        self.pm_entry()
        out = self.hook("--check")
        self.assertNotIn("pm-x", out)
        self.assertIn("coo", out)
        self.hook()
        self.assertFalse((self.pm / ".claude").exists())            # и ставить ему ничего не надо

    def test_marked_window_is_checked(self):
        self.pm_entry(pult_window=True)
        out = self.hook("--check")
        self.assertIn("pm-x: SessionStart нет", out)
        self.hook()
        self.assertIn("pm-x: SessionStart стоит", self.hook("--check"))

    def test_doctor_does_not_complain_about_daemon_agents(self):
        self.pm_entry()
        self.hook()                                                  # директору хук поставлен
        c = {x["id"]: x for x in diagnose.check_hooks(diagnose.Ctx(self.co))}["hooks.pm_inbox"]
        self.assertEqual(c["status"], "ok", c)
        self.assertNotIn("pm-x", c["detail"])


if __name__ == "__main__":
    unittest.main()
