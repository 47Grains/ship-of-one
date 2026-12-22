"""Обмен статусами между двумя машинами через шину.

Сквозной тест: две временные машины и одна шина. Задача создана на файлах → обе машины перенесены import'ом
в sqlite → статус меняется на хозяине (cancelled, completed, reopen; manual → completed) → другая машина
видит статус и причину. Отдельно — база в состоянии Windows «origin=local, файл .blocked.json в шине» и
её починка (идемпотентная).
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "orchestrator"))
import taskstore  # noqa: E402
from test_taskstore import make_task  # noqa: E402

MAC_TID = "20261221-210000-coo-01"      # Mac → агент Windows
WIN_TID = "20261221-210001-win-01"      # Windows → агент Mac


class Machines:
    """Две временные машины на файлах (до переноса) и общая шина."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.bus = self.tmp / "bus"
        (self.bus / "inbox" / "winagent").mkdir(parents=True)
        (self.bus / "inbox" / "coder").mkdir(parents=True)
        self.mac_in = self.tmp / "mac-inbox"
        (self.mac_in / "coder").mkdir(parents=True)
        (self.mac_in / "winagent").mkdir()
        self.mac_files = taskstore.FileStore(self.mac_in, self.tmp / "mac-log.jsonl")
        self.win_files = taskstore.FileStore(self.bus / "inbox", self.bus / "log.jsonl")
        self.stores = []

    def mac_create(self, task):
        """Mac → агент Windows на файлах: на живой машине папка inbox/winagent — ссылка в шину. Ссылки на Windows
        требуют прав, поэтому ссылка заменена копией файла в шину (для импорта важно лишь, что агент — чужой)."""
        self.mac_files.create(task)
        shutil.copy(self.mac_in / "winagent" / f"{task['id']}.json", self.bus / "inbox" / "winagent")

    def move_to_sqlite(self):
        self.mac = taskstore.SqliteStore(self.tmp / "mac.db", self.mac_in, self.tmp / "mac-log.jsonl",
                                         bus_inbox=self.bus / "inbox", snap_dir=self.tmp / "mac-snap",
                                         remote_agents=["winagent"])
        self.win = taskstore.SqliteStore(self.tmp / "win.db", self.bus / "inbox", self.bus / "log.jsonl",
                                         bus_inbox=self.bus / "inbox", snap_dir=self.tmp / "win-snap",
                                         remote_agents=["coder"])
        self.stores = [self.mac, self.win]
        self.mac.import_files(self.mac_files, remote_agents=["winagent"])
        self.win.import_files(self.win_files, remote_agents=["coder"])

    def sync(self):
        self.mac.receive_from_bus(self.bus / "inbox", {"coder"})
        self.win.receive_from_bus(self.bus / "inbox", {"winagent"})

    def close(self):
        for s in self.stores:
            s.close_db()


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.m = Machines(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.m.close)

    def start(self, *tids):
        """Задачи созданы на файлах (две машины), затем обе перенесены import'ом."""
        m = self.m
        for tid in tids:
            m.mac_create(make_task(f"{tid}-w", to="winagent", frm="coo"))           # Mac → Windows (через шину)
            # Windows → Mac: на файлах ложится в шину и ждёт, пока Mac её заберёт
            m.win_files.create(make_task(f"{tid}-m", to="coder", frm="winagent"))
        m.move_to_sqlite()

    def test_import_sets_origin_by_where_the_file_lies(self):
        self.start("20261221-210100-coo-01")
        tid_w, tid_m = "20261221-210100-coo-01-w", "20261221-210100-coo-01-m"
        origin = lambda s, t: s._row(t)["origin"]
        self.assertEqual(origin(self.m.mac, tid_w), "remote")
        self.assertEqual(origin(self.m.win, tid_w), "bus")       # агент Windows, файл в шине
        self.assertEqual(origin(self.m.win, tid_m), "remote")    # агент Mac, файл в шине
        self.assertEqual(origin(self.m.mac, tid_m) if self.m.mac.exists(tid_m) else None, None)

    def _block_on_windows(self, tid):
        w = self.m.win
        self.assertTrue(w.claim(tid))
        w.block(tid, "нужен доступ")
        self.m.sync()
        self.assertEqual(self.m.mac.state(tid), "blocked")      # blocked опрашивается, а не считается конечным

    def test_cancel_completed_reopen_reach_the_other_machine(self):
        self.start("20261221-210200-coo-01", "20261221-210200-coo-02", "20261221-210200-coo-03")
        for n, how in (("01", "cancelled"), ("02", "completed"), ("03", "pending")):
            tid = f"20261221-210200-coo-{n}-w"
            with self.subTest(how=how):
                self._block_on_windows(tid)
                self.m.win.resolve_blocked(tid, how, "разбор директора " + how, by="coo")
                self.assertEqual(self.m.win._row(tid)["origin"], "bus")
                self.m.sync()
                got = self.m.mac.get(tid)
                self.assertEqual(got["status"], how)
                self.assertTrue((self.m.bus / "inbox" / "winagent" / taskstore.fname(tid, how)).exists())
                if how == "pending":
                    self.assertNotIn("result", got)
                    self.assertNotIn("access_request", got)
                else:
                    self.assertEqual(got["resolution"], "разбор директора " + how)
                    self.assertIn("нужен доступ", got["result"])
                    self.assertIn("coo: разбор директора", got["result"])
                self.assertEqual(got["history"][-1]["by"], "coo")
                self.assertEqual(got["history"][-1]["note"], "разбор директора " + how)

    def test_reopen_then_runs_again_and_other_machine_follows(self):
        self.start("20261221-210300-coo-01")
        tid = "20261221-210300-coo-01-w"
        self._block_on_windows(tid)
        self.m.win.resolve_blocked(tid, "pending", "доступ выдан", by="coo")
        self.m.sync()
        self.assertEqual(self.m.mac.state(tid), "pending")
        self.assertTrue(self.m.win.claim(tid))
        self.m.win.close(tid, "completed", "готово со второго раза")
        self.m.sync()
        got = self.m.mac.get(tid)
        self.assertEqual((got["status"], got["result"]), ("completed", "готово со второго раза"))

    def test_manual_to_completed_reaches_the_other_machine(self):
        self.start("20261221-210400-coo-01")
        tid = "20261221-210400-coo-01-w"
        self.assertTrue(self.m.win.claim(tid))
        self.m.win.set_manual(tid)
        self.m.sync()
        self.assertEqual(self.m.mac.state(tid), "manual")
        self.m.win.close(tid, "completed", "сделал владелец")
        self.m.sync()
        got = self.m.mac.get(tid)
        self.assertEqual((got["status"], got["result"]), ("completed", "сделал владелец"))

    def test_task_of_mac_agent_resolved_on_mac_is_seen_on_windows(self):
        self.start("20261221-210500-coo-01")
        tid = "20261221-210500-coo-01-m"
        self.m.mac.receive_from_bus(self.m.bus / "inbox", {"coder"})     # Mac забирает задачу из шины
        self.assertEqual(self.m.mac._row(tid)["origin"], "bus")
        self.assertTrue(self.m.mac.claim(tid))
        self.m.mac.block(tid, "нужно решение")
        self.m.win.receive_from_bus(self.m.bus / "inbox", {"winagent"})
        self.assertEqual(self.m.win.state(tid), "blocked")
        self.m.mac.resolve_blocked(tid, "cancelled", "не нужна", by="coo")
        self.m.win.receive_from_bus(self.m.bus / "inbox", {"winagent"})
        got = self.m.win.get(tid)
        self.assertEqual((got["status"], got["resolution"]), ("cancelled", "не нужна"))


class RepairBusOrigin(unittest.TestCase):
    """База в нынешнем состоянии Windows: origin='local' и файл .blocked.json в шине."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.bus = self.tmp / "bus" / "inbox"
        (self.bus / "winagent").mkdir(parents=True)
        (self.bus / "coder").mkdir(parents=True)
        self.win = taskstore.SqliteStore(self.tmp / "win.db", self.bus, self.tmp / "bus" / "log.jsonl",
                                         bus_inbox=self.bus, snap_dir=self.tmp / "snap", remote_agents=["coder"])
        self.addCleanup(self.win.close_db)

    def old_state(self, tid, file_status="blocked", db_status="cancelled", **file_over):
        """Хозяин отменил задачу в своей базе, а файл в шине остался .blocked.json."""
        task = make_task(tid, to="winagent", frm="coo")
        self.win.create(task, origin="local")
        self.win.claim(tid)
        self.win.block(tid, "нужен доступ")
        if db_status != "blocked":
            self.win.resolve_blocked(tid, db_status, "отменил владелец", by="coo")
        stale = dict(self.win.get(tid), status=file_status, result="нужен доступ", **file_over)
        stale.pop("history", None)
        stale.pop("resolution", None)
        for p in (self.bus / "winagent").glob(f"{tid}*"):
            p.unlink()
        (self.bus / "winagent" / taskstore.fname(tid, file_status)).write_text(
            json.dumps(stale, ensure_ascii=False), encoding="utf-8")

    def files(self, agent="winagent"):
        return sorted(p.name for p in (self.bus / agent).iterdir())

    def test_repair_sets_bus_and_brings_file_to_db_status(self):
        tid = "20261221-210600-coo-01"
        self.old_state(tid)
        # до починки: origin local, а новая запись статуса в файл шины не попадает
        self.win._row(tid)
        self.win._conn().execute("UPDATE tasks SET origin='local' WHERE id=?", (tid,))
        self.assertEqual(self.files(), [f"{tid}.blocked.json"])
        rep = self.win.repair_bus_origin(agents={"winagent"}, backup_folder=self.tmp / "backups")
        self.assertEqual(rep["fixed"], [(tid, "blocked", "cancelled")])
        self.assertEqual(self.win._row(tid)["origin"], "bus")
        self.assertEqual(self.files(), [f"{tid}.cancelled.json"])
        got = json.loads((self.bus / "winagent" / f"{tid}.cancelled.json").read_text(encoding="utf-8"))
        self.assertEqual((got["status"], got["resolution"]), ("cancelled", "отменил владелец"))
        self.assertTrue(Path(rep["backup"]).exists())
        # копия — рабочая база с той же задачей
        c = sqlite3.connect(rep["backup"])
        try:
            self.assertEqual(c.execute("SELECT origin FROM tasks WHERE id=?", (tid,)).fetchone()[0], "local")
        finally:
            c.close()

    def test_repair_is_idempotent(self):
        tid = "20261221-210601-coo-01"
        self.old_state(tid)
        self.win._conn().execute("UPDATE tasks SET origin='local' WHERE id=?", (tid,))
        self.win.repair_bus_origin(agents={"winagent"}, backup_folder=self.tmp / "backups")
        snap = (self.files(), self.win._row(tid)["body"], self.win._row(tid)["origin"],
                sorted(os.listdir(self.tmp / "backups")))
        rep = self.win.repair_bus_origin(agents={"winagent"}, backup_folder=self.tmp / "backups")
        self.assertEqual((rep["fixed"], rep["skipped"], rep["backup"]), ([], [], None))
        self.assertEqual(snap, (self.files(), self.win._row(tid)["body"], self.win._row(tid)["origin"],
                                sorted(os.listdir(self.tmp / "backups"))))

    def test_foreign_unclear_and_mismatching_are_not_touched(self):
        a, b, c, d = (f"20261221-21070{i}-coo-01" for i in range(4))
        self.old_state(a, created_at="2026-01-01T00:00:00+02:00")          # другая задача с тем же id
        self.old_state(b)
        (self.bus / "winagent" / f"{b}.json").write_text("{}", encoding="utf-8")   # два файла — не угадываем
        self.win.create(make_task(c, to="coder"), origin="local")           # агент другой машины
        (self.bus / "coder" / f"{c}.json").write_text(
            json.dumps(make_task(c, to="coder")), encoding="utf-8")
        self.old_state(d)                                                    # эту — чиним
        for t in (a, b, d):
            self.win._conn().execute("UPDATE tasks SET origin='local' WHERE id=?", (t,))
        before = {t: (self.win._row(t)["origin"], self.win._row(t)["body"]) for t in (a, b, c)}
        files_before = {x: self.files(x) for x in ("winagent", "coder")}
        rep = self.win.repair_bus_origin(agents={"winagent"}, backup_folder=self.tmp / "backups")
        self.assertEqual([f[0] for f in rep["fixed"]], [d])
        self.assertEqual(sorted(s[0] for s in rep["skipped"]), sorted([a, b]))
        for t in (a, b, c):
            self.assertEqual((self.win._row(t)["origin"], self.win._row(t)["body"]), before[t])
        self.assertEqual(self.files("coder"), files_before["coder"])
        self.assertIn(f"{a}.blocked.json", self.files())

    def test_pending_file_of_local_row_is_not_rejected_as_duplicate_and_repair_then_works(self):
        tid = "20261221-210800-coo-01"
        task = make_task(tid, to="winagent", frm="coo")
        self.win.create(task, origin="local")
        (self.bus / "winagent" / f"{tid}.json").write_text(json.dumps(task), encoding="utf-8")
        refused = self.win.intake(agents={"winagent"})        # Windows: приёмник — сама шина
        self.assertEqual(refused, [])
        self.assertEqual(self.files(), [f"{tid}.json"])      # не .rejected
        rep = self.win.repair_bus_origin(agents={"winagent"}, backup_folder=self.tmp / "backups")
        self.assertEqual([f[0] for f in rep["fixed"]], [tid])
        self.assertEqual(self.win.intake(agents={"winagent"}), [])

    def test_other_task_with_same_id_is_still_refused(self):
        tid = "20261221-210801-coo-01"
        self.win.create(make_task(tid, to="winagent"), origin="local")
        other = make_task(tid, to="winagent", instruction="совсем другое")
        (self.bus / "winagent" / f"{tid}.json").write_text(json.dumps(other), encoding="utf-8")
        refused = self.win.intake(agents={"winagent"})
        self.assertEqual([r.id for r in refused], [tid])

    def test_mac_without_files_in_bus_changes_nothing(self):
        mac_in = self.tmp / "mac-inbox"
        (mac_in / "coder").mkdir(parents=True)
        mac = taskstore.SqliteStore(self.tmp / "mac.db", mac_in, self.tmp / "mac-log.jsonl", bus_inbox=self.bus,
                                    snap_dir=self.tmp / "mac-snap", remote_agents=["winagent"])
        self.addCleanup(mac.close_db)
        mac.create(make_task("20261221-210900-coo-01", to="coder"))
        before = mac._row("20261221-210900-coo-01")["origin"], mac._row("20261221-210900-coo-01")["body"]
        rep = mac.repair_bus_origin(agents={"coder"}, backup_folder=self.tmp / "mb")
        self.assertEqual((rep["fixed"], rep["skipped"], rep["backup"]), ([], [], None))
        self.assertFalse((self.tmp / "mb").exists())          # нечего чинить — и копии не делаем
        self.assertEqual(before, (mac._row("20261221-210900-coo-01")["origin"],
                                  mac._row("20261221-210900-coo-01")["body"]))


if __name__ == "__main__":
    unittest.main()
