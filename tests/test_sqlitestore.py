"""Тесты хранилища sqlite (SqliteStore) и обмена между хранилищами files и sqlite.

Один набор контрактных тестов гоняется на обоих хранилищах (ContractMixin); отдельно — то, что есть только у
sqlite: приёмник с архивом, WAL и гонка claim, резервная копия, импорт из файлов, шина между машинами.

Запуск: python3 -m unittest discover -s tests
"""
import json
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT =Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import taskstore  # noqa: E402
from test_taskstore import make_task  # noqa: E402


def _claim_worker(args):
    db, inbox, log, tid = args
    s = taskstore.SqliteStore(db, inbox, log)
    try:
        return s.claim(tid)
    finally:
        s.close_db()


class ContractMixin:
    """Поведение, одинаковое у files и sqlite. Подкласс задаёт make_store()."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.store = self.make_store()

    def tearDown(self):
        if hasattr(self.store, "close_all"):          # sqlite: на Windows открытую базу не удалить вместе с папкой
            self.store.close_all()
        self._tmp.cleanup()

    def test_happy_path_and_journal(self):
        s, t = self.store, "20261221-200000-coo-01"
        s.create(make_task(t))
        self.assertEqual(s.state(t), "pending")
        self.assertTrue(s.claim(t))
        self.assertFalse(s.claim(t))
        s.close(t, "completed", "готово")
        got = s.get(t)
        self.assertEqual((got["status"], got["result"], got["payload"]), ("completed", "готово", {"title": "проба"}))
        ev = s.events(t)
        self.assertEqual([(e["task_id"], e["status"], e["from"], e["to"]) for e in ev],
                         [(t, "completed", "coo", "coder")])
        self.assertEqual(s.read_log(), ev)

    def test_forbidden_transitions(self):
        s, t = self.store, "20261221-200001-coo-01"
        s.create(make_task(t))
        with self.assertRaises(taskstore.BadTransition):
            s.close(t, "completed", "рано")                     # pending → completed нельзя
        s.claim(t)
        s.close(t, "failed", "x")
        for call in (lambda: s.close(t, "completed", "x"), lambda: s.cancel(t), lambda: s.recover(t),
                     lambda: s.block(t, "x")):
            with self.assertRaises(taskstore.BadTransition):
                call()
        with self.assertRaises(taskstore.NotFound):
            s.close("нет-такой", "completed", "x")

    def test_duplicates_and_validation(self):
        s, t = self.store, "20261221-200002-coo-01"
        s.create(make_task(t))
        with self.assertRaises(taskstore.Duplicate):
            s.create(make_task(t))
        s.claim(t)
        s.close(t, "completed", "x")
        with self.assertRaises(taskstore.Duplicate):             # закрытая задача не затирается
            s.create(make_task(t, to="other"))
        with self.assertRaises(taskstore.InvalidTask):
            s.create(make_task("20261221-200002-coo-02", instruction=""))
        with self.assertRaises(taskstore.InvalidTask):
            s.create(make_task("20261221-200002-coo-03", status="processing"))

    def test_recover_cancel_manual_block(self):
        s = self.store
        a, b, c, d = (f"20261221-200003-coo-0{i}" for i in range(1, 5))
        for t in (a, b, c, d):
            s.create(make_task(t))
        s.claim(a)
        s.recover(a)
        self.assertEqual(s.state(a), "pending")
        self.assertEqual(s.events(a), [])                        # восстановление в журнал не пишется
        s.cancel(b, "не нужна")
        self.assertEqual((s.state(b), s.get(b)["result"]), ("cancelled", "не нужна"))
        s.claim(c)
        s.set_manual(c)
        s.close(c, "completed", "владелец")
        s.claim(d)
        s.block(d, "нужно решение", access_request={"repo": "x", "what": "y", "why": "z"})
        self.assertEqual(s.get(d)["access_request"]["repo"], "x")
        with self.assertRaises(taskstore.BadTransition):
            s.recover(b)

    def test_find_filters(self):
        s = self.store
        s.create(make_task("20261221-200004-coo-01", to="coder"))
        s.create(make_task("20261221-200004-coo-02", to="coder", frm="pm-x", created_at="2026-12-20T10:00:00+02:00"))
        s.create(make_task("20261221-200004-coo-03", to="tester"))
        s.claim("20261221-200004-coo-03")
        self.assertEqual([x["id"] for x in s.find(to="coder")], ["20261221-200004-coo-01", "20261221-200004-coo-02"])
        self.assertEqual([x["id"] for x in s.find(status="processing")], ["20261221-200004-coo-03"])
        self.assertEqual([x["id"] for x in s.find(from_="pm-x")], ["20261221-200004-coo-02"])
        self.assertEqual([x["id"] for x in s.find(since="2026-12-21T00:00:00+02:00")],
                         ["20261221-200004-coo-01", "20261221-200004-coo-03"])
        refs = s.find(to="coder", status=["pending"], ref=True)
        self.assertEqual([(r.id, r.to, r.status) for r in refs],
                         [("20261221-200004-coo-01", "coder", "pending"), ("20261221-200004-coo-02", "coder", "pending")])
        self.assertIsNone(s.get("20261221-200004-coo-01", to="tester"))

    def test_new_id_is_unique_and_path_readable(self):
        s = self.store
        ids = set()
        for _ in range(5):
            i = s.new_id("coo")
            self.assertNotIn(i, ids)
            ids.add(i)
            s.create(make_task(i))
        p = s.path(next(iter(ids)))
        self.assertEqual(json.loads(Path(p).read_text(encoding="utf-8"))["from"], "coo")

    def test_intake_accepts_rejects_and_waits(self):
        s = self.store
        d = self.inbox / "coder"
        d.mkdir(parents=True, exist_ok=True)
        good = make_task("20261221-200005-coo-01")
        (d / "20261221-200005-coo-01.json").write_text(json.dumps(good), encoding="utf-8")
        (d / "20261221-200005-coo-02.json").write_text(json.dumps(make_task("20261221-200005-coo-02", instruction="")),
                                                       encoding="utf-8")
        (d / "20261221-200005-coo-03.json").write_text("{не json", encoding="utf-8")
        problems = {p.id: p.action for p in s.intake()}
        self.assertEqual(problems, {"20261221-200005-coo-02": "rejected", "20261221-200005-coo-03": "waiting"})
        self.assertEqual(s.state("20261221-200005-coo-01"), "pending")
        self.assertTrue((d / "20261221-200005-coo-02.json.rejected").exists())
        # повторный id закрытой задачи: файл отставлен, задача цела
        s.claim("20261221-200005-coo-01")
        s.close("20261221-200005-coo-01", "completed", "итог")
        (d / "20261221-200005-coo-01.json").write_text(json.dumps({**good, "instruction": "другая задача"}),
                                                       encoding="utf-8")
        again = s.intake()
        self.assertIn(("20261221-200005-coo-01", "rejected"), [(p.id, p.action) for p in again])
        self.assertEqual(s.get("20261221-200005-coo-01")["result"], "итог")


class FilesContract(ContractMixin, unittest.TestCase):
    def make_store(self):
        self.inbox = self.dir / "inbox"
        self.inbox.mkdir()
        return taskstore.FileStore(self.inbox, self.dir / "log.jsonl")


class SqliteContract(ContractMixin, unittest.TestCase):
    def make_store(self):
        self.inbox = self.dir / "inbox"
        self.inbox.mkdir()
        return taskstore.SqliteStore(self.dir / "orchestrator" / "tasks.db", self.inbox, self.dir / "log.jsonl")

    def test_intake_skips_file_that_is_the_same_task_already_imported(self):
        """Файл, перенесённый командой tasks import (остаётся для отката), — не отказ и не двойник."""
        s = self.store
        d = self.inbox / "coder"
        d.mkdir()
        task = make_task("20261221-200007-coo-01")
        s.create(task)
        (d / "20261221-200007-coo-01.json").write_text(json.dumps(task), encoding="utf-8")
        self.assertEqual(s.intake(), [])
        self.assertTrue((d / "20261221-200007-coo-01.json").exists())     # файл не тронут
        self.assertEqual(len(s.find()), 1)

    def test_intake_archives_accepted_file(self):
        s = self.store
        d = self.inbox / "coder"
        d.mkdir()
        (d / "20261221-200006-coo-01.json").write_text(json.dumps(make_task("20261221-200006-coo-01")), encoding="utf-8")
        s.intake()
        self.assertFalse((d / "20261221-200006-coo-01.json").exists())
        self.assertTrue((d / ".accepted" / "20261221-200006-coo-01.json").exists())
        s.intake()                                              # повторно не берётся и не отказывается
        self.assertEqual(len(s.find()), 1)


class SqliteOnly(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        (self.dir / "inbox").mkdir()
        self.db = self.dir / "orchestrator" / "tasks.db"
        self.s = taskstore.SqliteStore(self.db, self.dir / "inbox", self.dir / "log.jsonl")

    def tearDown(self):
        self.s.close_db()
        self._tmp.cleanup()

    def test_pragmas_tables_index(self):
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual({r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")} & {"tasks", "events"},
                         {"tasks", "events"})
        idx = [r for r in c.execute("PRAGMA index_info(idx_tasks_to_status)")]
        self.assertEqual([r[2] for r in idx], ["to_agent", "status"])
        self.assertEqual(self.s._conn().execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        c.close()

    def test_claim_race_exactly_one_winner(self):
        self.s.create(make_task("20261221-200010-coo-01"))
        args = (str(self.db), str(self.dir / "inbox"), str(self.dir / "log.jsonl"), "20261221-200010-coo-01")
        with multiprocessing.get_context("spawn").Pool(6) as pool:
            wins = pool.map(_claim_worker, [args] * 12)
        self.assertEqual(sum(wins), 1)
        self.assertEqual(self.s.state("20261221-200010-coo-01"), "processing")

    def test_journal_is_exported_to_log_jsonl(self):
        self.s.create(make_task("20261221-200011-coo-01"))
        self.s.claim("20261221-200011-coo-01")
        self.s.close("20261221-200011-coo-01", "completed", "ok")
        lines = (self.dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        e = json.loads(lines[0])
        self.assertEqual((e["task_id"], e["status"], e["from"], e["to"]), ("20261221-200011-coo-01", "completed", "coo", "coder"))
        self.assertEqual(self.s.observe_closed("20261221-200011-coo-01"), ("completed", False))

    def test_backup_is_consistent_and_keeps_last_n(self):
        for i in range(3):
            self.s.create(make_task(f"20261221-200012-coo-0{i}"))
        out = self.dir / "copies"
        names = []
        for _ in range(4):
            target, _ = self.s.backup(out, keep=2)
            names.append(target.name)
        self.assertEqual(len(list(out.glob("tasks-*.db"))), 2)
        c = sqlite3.connect(sorted(out.glob("tasks-*.db"))[-1])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 3)
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()

    def test_readonly_dry_run_writes_nothing_and_sees_unaccepted_files(self):
        d = self.dir / "inbox" / "coder"
        d.mkdir()
        (d / "20261221-200013-coo-01.json").write_text(json.dumps(make_task("20261221-200013-coo-01")), encoding="utf-8")
        keep = lambda ps: sorted(p.name for p in ps if "-wal" not in p.name and "-shm" not in p.name)
        before = keep(self.dir.rglob("*"))
        ro = taskstore.SqliteStore(self.db, self.dir / "inbox", self.dir / "log.jsonl", readonly=True)
        self.assertEqual([t["id"] for t in ro.find(to="coder", status="pending")], ["20261221-200013-coo-01"])
        ro.intake(dry_run=True)
        with self.assertRaises(taskstore.TaskError):
            ro.create(make_task("20261221-200013-coo-02"))
        self.assertEqual(keep(self.dir.rglob("*")), before)
        ro.close_db()

    def test_readonly_without_database_creates_no_file(self):
        other = self.dir / "fresh"
        ro = taskstore.SqliteStore(other / "orchestrator" / "tasks.db", other / "inbox", other / "log.jsonl", readonly=True)
        self.assertEqual(ro.find(), [])
        self.assertFalse(other.exists())


class _Closing:
    """Закрывает хранилища ДО удаления временной папки (with-блок с ним стоит после TemporaryDirectory):
    на Windows открытый файл базы папку удалить не даёт."""

    def __init__(self):
        self.stores = []

    def add(self, *stores):
        self.stores += stores

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for st in self.stores:
            if hasattr(st, "close_all"):
                st.close_all()
        return False


def two_machines(tmp, mac_kind, win_kind):
    """Mac и Windows на разных хранилищах; шина — общая папка. Возвращает (mac, win, bus)."""
    bus = tmp / "bus"
    (bus / "inbox").mkdir(parents=True)
    mac_in = tmp / "mac-inbox"
    mac_in.mkdir()
    if mac_kind == "files":
        mac = taskstore.FileStore(mac_in, tmp / "mac-log.jsonl")
    else:
        mac = taskstore.SqliteStore(tmp / "mac.db", mac_in, tmp / "mac-log.jsonl", bus_inbox=bus / "inbox",
                                    snap_dir=tmp / "mac-snap")
    if win_kind == "files":
        win = taskstore.FileStore(bus / "inbox", bus / "log.jsonl")
    else:
        win = taskstore.SqliteStore(tmp / "win.db", bus / "inbox", bus / "log.jsonl", bus_inbox=bus / "inbox",
                                    snap_dir=tmp / "win-snap")
    return mac, win, bus


class BusBetweenMachines(unittest.TestCase):
    """Задача агенту другой машины идёт через шину файлом; итог возвращается так же; без потерь на любой паре."""

    PAIRS = [("files", "files"), ("files", "sqlite"), ("sqlite", "files"), ("sqlite", "sqlite")]

    def test_task_to_windows_agent_and_result_back(self):
        for mk, wk in self.PAIRS:
            with self.subTest(mac=mk, win=wk), tempfile.TemporaryDirectory() as t, _Closing() as cl:
                mac, win, bus = two_machines(Path(t), mk, wk)
                cl.add(mac, win)
                tid = "20261221-200020-coo-01"
                mac.link_remote_inbox("winagent", bus / "inbox" / "winagent")     # агент живёт на Windows
                mac.register_agents({"coder"}, {"winagent"})
                mac.create(make_task(tid, to="winagent", payload={"title": "из шины", "n": 1}))
                self.assertEqual(mac.state(tid), "pending")
                self.assertTrue((bus / "inbox" / "winagent" / f"{tid}.json").exists())
                # Windows принимает свою задачу, берёт её и закрывает
                win.intake(agents={"winagent"})
                self.assertEqual(win.get(tid)["payload"], {"title": "из шины", "n": 1})
                self.assertTrue(win.claim(tid))
                win.close(tid, "completed", "сделано на Windows")
                # Mac подтягивает итог из шины
                mac.receive_from_bus(bus / "inbox", {"coder"})
                got = mac.get(tid)
                self.assertEqual((got["status"], got.get("result")), ("completed", "сделано на Windows"))
                self.assertEqual(got["payload"], {"title": "из шины", "n": 1})
                # Windows-журнал — у Windows; единственная запись о закрытии
                self.assertEqual([e["status"] for e in win.events(tid)], ["completed"])

    def test_task_to_mac_agent_and_result_back(self):
        for mk, wk in self.PAIRS:
            with self.subTest(mac=mk, win=wk), tempfile.TemporaryDirectory() as t, _Closing() as cl:
                mac, win, bus = two_machines(Path(t), mk, wk)
                cl.add(mac, win)
                tid = "20261221-200021-win-01"
                win.register_agents({"winagent"}, {"coder"})
                win.create(make_task(tid, to="coder", frm="winagent"))          # Windows ставит задачу Mac-агенту
                self.assertTrue((bus / "inbox" / "coder" / f"{tid}.json").exists())
                moved, _ = mac.receive_from_bus(bus / "inbox", {"coder"})
                self.assertEqual(moved, [(tid, "coder")])
                self.assertTrue(mac.claim(tid))
                mac.close(tid, "failed", "не вышло")
                self.assertEqual(mac.get(tid)["result"], "не вышло")
                if mk == "sqlite":
                    # итог возвращается файлом в шине; у принявшей files файл уходит в её inbox, как и раньше
                    win.receive_from_bus(bus / "inbox", {"winagent"})
                    self.assertEqual((win.get(tid)["status"], win.get(tid)["result"]), ("failed", "не вышло"))

    def test_receive_refuses_duplicate_of_other_task(self):
        with tempfile.TemporaryDirectory() as t, _Closing() as cl:
            mac, win, bus = two_machines(Path(t), "sqlite", "files")
            cl.add(mac, win)
            tid = "20261221-200022-win-01"
            mac.create(make_task(tid, to="coder"))
            (bus / "inbox" / "coder").mkdir(parents=True)
            (bus / "inbox" / "coder" / f"{tid}.json").write_text(json.dumps(make_task(tid, to="coder")), encoding="utf-8")
            moved, refused = mac.receive_from_bus(bus / "inbox", {"coder"})
            self.assertEqual((moved, [r[0] for r in refused]), ([], [tid]))
            self.assertEqual(mac.state(tid), "pending")


class Selection(unittest.TestCase):
    """Какое хранилище у машины: ORCH_STORE → файл машины → настройка компании → умолчание."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.co = Path(self._tmp.name)
        self._env = {k: os.environ.get(k) for k in ("ORCH_STORE",)}
        os.environ.pop("ORCH_STORE", None)
        import company
        self.company = company
        self._cfg = company.CONFIG
        company.CONFIG = self.co / "machine.json"

    def tearDown(self):
        self.company.CONFIG = self._cfg
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def kind(self):
        st = taskstore.open_store(root=self.co, machine="mac")
        try:
            return st.kind
        finally:
            if hasattr(st, "close_all"):
                st.close_all()

    def test_new_company_defaults_to_sqlite(self):
        self.assertEqual(self.kind(), "sqlite")

    def test_company_with_task_files_stays_on_files_until_switched(self):
        d = self.co / "shared" / "handoff" / "inbox" / "coder"
        d.mkdir(parents=True)
        (d / "20261221-200030-coo-01.completed.json").write_text(json.dumps(make_task("20261221-200030-coo-01")),
                                                                 encoding="utf-8")
        self.assertEqual(self.kind(), "files")

    def test_company_setting_machine_file_and_env_override_in_that_order(self):
        (self.co / "sho1").mkdir()
        (self.co / "sho1" / "company.json").write_text(json.dumps({"store": "files"}), encoding="utf-8")
        self.assertEqual(self.kind(), "files")
        (self.co / "machine.json").write_text(json.dumps({"root": str(self.co), "store": "sqlite"}), encoding="utf-8")
        self.assertEqual(self.kind(), "sqlite")
        os.environ["ORCH_STORE"] = "files"
        self.assertEqual(self.kind(), "files")
        os.environ["ORCH_STORE"] = "postgres"
        with self.assertRaises(taskstore.TaskError):
            self.kind()


    def test_machine_store_applies_only_to_company_from_its_root(self):
        """store в файле машины — для компании из поля root; для другой компании (и для файла без root) не действует."""
        (self.co / "sho1").mkdir()
        (self.co / "sho1" / "company.json").write_text(json.dumps({"store": "files"}), encoding="utf-8")
        other = self.co / "other-company"
        other.mkdir()
        cfg = self.co / "machine.json"
        cfg.write_text(json.dumps({"root": str(other), "store": "sqlite"}), encoding="utf-8")
        self.assertEqual(self.kind(), "files")                        # root — другая компания: берётся настройка компании
        cfg.write_text(json.dumps({"store": "sqlite"}), encoding="utf-8")
        self.assertEqual(self.kind(), "files")                        # файл без root — тоже никому не принадлежит
        cfg.write_text(json.dumps({"root": str(self.co), "store": "sqlite"}), encoding="utf-8")
        self.assertEqual(self.kind(), "sqlite")
        self.assertEqual(self.company.machine_setting("store", root=other), None)
        self.assertEqual(self.company.machine_setting("other_key", "x", root=other), "x")   # не из списка — для всех

    def test_company_without_setting_gets_default_not_machine_store(self):
        cfg = self.co / "machine.json"
        cfg.write_text(json.dumps({"root": str(self.co / "elsewhere"), "store": "files"}), encoding="utf-8")
        self.assertEqual(self.kind(), "sqlite")


class ImportFromFiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.inbox = self.dir / "inbox"
        for a in ("coder", "tester"):
            (self.inbox / a).mkdir(parents=True)
        self.files = taskstore.FileStore(self.inbox, self.dir / "log.jsonl")
        self.sql = taskstore.SqliteStore(self.dir / "o" / "tasks.db", self.inbox, self.dir / "log.jsonl")

    def tearDown(self):
        self.sql.close_db()
        self._tmp.cleanup()

    def fill(self):
        f = self.files
        for i, to in enumerate(("coder", "coder", "tester", "coder", "tester"), 1):
            f.create(make_task(f"20261221-200040-coo-0{i}", to=to))
        f.claim("20261221-200040-coo-01")
        f.close("20261221-200040-coo-01", "completed", "итог 1")
        f.claim("20261221-200040-coo-02")
        f.block("20261221-200040-coo-02", "решение")
        f.cancel("20261221-200040-coo-03", "снята")
        f.claim("20261221-200040-coo-04")

    def counts(self, store):
        out = {}
        for t in store.find():
            out[t["status"]] = out.get(t["status"], 0) + 1
        return out

    def test_import_counts_match_and_repeat_adds_nothing(self):
        self.fill()
        rep = self.sql.import_files(self.files)
        self.assertEqual((len(rep["imported"]), rep["errors"], rep["conflicts"]), (5, [], []))
        self.assertEqual(self.counts(self.sql), self.counts(self.files))
        self.assertEqual(self.sql.get("20261221-200040-coo-01")["result"], "итог 1")
        self.assertEqual(self.sql.read_log(), self.files.read_log())
        again = self.sql.import_files(self.files)
        self.assertEqual((again["imported"], again["events_added"]), ([], 0))
        self.assertEqual(len(again["existing"]), 5)
        self.assertEqual(len(self.sql.find()), 5)
        self.assertEqual(len(self.sql.read_log()), len(self.files.read_log()))

    def test_status_duplicates_and_broken_files_are_reported_not_guessed(self):
        self.fill()
        # одна задача лежит в двух статусах (агент по старому протоколу оставил копию)
        src = self.inbox / "coder" / "20261221-200040-coo-01.completed.json"
        (self.inbox / "coder" / "20261221-200040-coo-01.failed.json").write_text(src.read_text(encoding="utf-8"),
                                                                                  encoding="utf-8")
        (self.inbox / "tester" / "20261221-200040-coo-09.json").write_text("{битый", encoding="utf-8")
        rep = self.sql.import_files(self.files)
        self.assertEqual([c["id"] for c in rep["conflicts"]], ["20261221-200040-coo-01"])
        self.assertEqual([e["id"] for e in rep["errors"]], ["20261221-200040-coo-09"])
        self.assertIsNone(self.sql.get("20261221-200040-coo-01"))       # не угадываем: ни одну из копий не берём
        self.assertEqual(len(self.sql.find()), 4)

    def test_dry_run_changes_nothing(self):
        self.fill()
        ro = taskstore.SqliteStore(self.dir / "o" / "tasks.db", self.inbox, self.dir / "log.jsonl", readonly=True)
        rep = ro.import_files(self.files, dry_run=True)
        self.assertEqual(len(rep["imported"]), 5)
        self.assertFalse((self.dir / "o" / "tasks.db").parent.exists() and self.sql.find())
        ro.close_db()


if __name__ == "__main__":
    unittest.main()
