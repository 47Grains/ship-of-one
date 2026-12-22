"""Резервные копии базы задач: поколения, проверка перед копией, внешняя папка, настройки машины, восстановление,
команды tasks backup/config/restore, прогон демона --once.

Запуск: python3 -m unittest discover -s tests
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import backups  # noqa: E402
import company  # noqa: E402
import taskstore  # noqa: E402
from test_taskstore import make_task  # noqa: E402


def corrupt(path):
    """Мусор в середину файла базы: заголовок цел (открывается), страницы битые (integrity_check не проходит)."""
    data = bytearray(Path(path).read_bytes())
    for i in range(4096, min(len(data), 4096 * 3)):
        data[i] = (data[i] ^ 0x5A) & 0xFF
    Path(path).write_bytes(bytes(data))


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.co = self.t / "company"
        (self.co / "shared" / "handoff" / "inbox" / "coder").mkdir(parents=True)
        self.folder = self.t / "copies"
        self.off = self.t / "cloud"
        os.environ["ORCH_BACKUPS"] = str(self.folder)
        os.environ.pop("ORCH_OFFSITE", None)
        self.store = taskstore.SqliteStore(self.co / "orchestrator" / "tasks.db", self.co / "shared" / "handoff" / "inbox",
                                           self.co / "shared" / "handoff" / "log.jsonl")
        for i in (1, 2, 3):
            self.store.create(make_task(f"20261221-190090-coo-0{i}"))

    def tearDown(self):
        self.store.close_db()
        os.environ.pop("ORCH_BACKUPS", None)
        os.environ.pop("ORCH_OFFSITE", None)
        self._tmp.cleanup()

    def age(self, path, seconds):
        t = time.time() - seconds
        os.utime(path, (t, t))

    def count(self, path):
        import sqlite3
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        finally:
            c.close()


class Generations(Base):
    def test_first_run_makes_all_three_and_they_are_valid(self):
        rep = backups.run(self.store, self.co)
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(sorted(rep["made"]), ["daily", "hourly", "latest"])
        for g in ("latest", "hourly", "daily"):
            self.assertEqual(self.count(self.folder / f"tasks-{g}.db"), 3)

    def test_hourly_and_daily_not_more_often_than_their_period(self):
        backups.run(self.store, self.co)
        self.store.create(make_task("20261221-190091-coo-01"))
        self.assertEqual(backups.run(self.store, self.co)["made"], ["latest"])
        self.assertEqual(self.count(self.folder / "tasks-latest.db"), 4)
        self.assertEqual(self.count(self.folder / "tasks-hourly.db"), 3)       # час не прошёл
        self.age(self.folder / "tasks-hourly.db", 3700)
        self.assertEqual(backups.run(self.store, self.co)["made"], ["latest", "hourly"])
        self.assertEqual(self.count(self.folder / "tasks-hourly.db"), 4)
        self.assertEqual(self.count(self.folder / "tasks-daily.db"), 3)        # сутки не прошли
        self.age(self.folder / "tasks-daily.db", 86400 + 100)
        self.assertIn("daily", backups.run(self.store, self.co)["made"])
        self.assertEqual(self.count(self.folder / "tasks-daily.db"), 4)

    def test_broken_live_db_does_not_touch_any_copy(self):
        backups.run(self.store, self.co)
        before = {g: (self.folder / f"tasks-{g}.db").read_bytes() for g in ("latest", "hourly", "daily")}
        self.store.close_db()
        for i in range(60):    # чтобы база была больше трёх страниц
            self.store.create(make_task(f"20261221-190100-coo-{i:02d}"))
        self.store.close_db()
        import sqlite3
        c = sqlite3.connect(str(self.store.db_path))
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.close()
        corrupt(self.store.db_path)
        for g in before:
            self.age(self.folder / f"tasks-{g}.db", 90000)           # всё «пора», но проверка не прошла
        store2 = taskstore.SqliteStore(self.store.db_path, self.store.inbox, self.store.log_path)
        lines = []
        try:
            rep = backups.run(store2, self.co, log=lines.append)
        finally:
            store2.close_db()
        self.assertFalse(rep["ok"])
        self.assertTrue(rep.get("integrity"))
        self.assertTrue(rep["last_good"])
        self.assertTrue(any("не прошла проверку" in l and "последняя хорошая" in l for l in lines), lines)
        for g, data in before.items():
            self.assertEqual((self.folder / f"tasks-{g}.db").read_bytes(), data, g)

    def test_unopenable_live_db_is_reported_not_raised(self):
        backups.run(self.store, self.co)
        self.store.close_db()
        self.store.db_path.write_bytes(b"garbage" * 1000)
        for s in ("-wal", "-shm"):
            Path(str(self.store.db_path) + s).unlink(missing_ok=True)
        broken = taskstore.SqliteStore.__new__(taskstore.SqliteStore)
        broken.__dict__.update(self.store.__dict__)
        import threading
        broken._tl = threading.local()
        rep = backups.run(broken, self.co)
        self.assertFalse(rep["ok"])
        self.assertEqual(self.count(self.folder / "tasks-latest.db"), 3)

    def test_status_reports_generations_and_missing_offsite(self):
        st = backups.status(self.co)
        self.assertIsNone(st["latest"])
        self.assertIn("внешней копии нет", st["offsite_note"])
        backups.run(self.store, self.co)
        st = backups.status(self.co)
        self.assertTrue(st["latest"] and st["hourly"] and st["daily"])
        self.assertEqual(st["folder"], str(self.folder))
        self.assertEqual(st["last_good"] is not None, True)


class Offsite(Base):
    def setUp(self):
        super().setUp()
        os.environ["ORCH_OFFSITE"] = str(self.off)

    def test_offsite_twice_a_day_keeps_current_and_previous(self):
        rep = backups.run(self.store, self.co)
        self.assertTrue(rep["offsite"])
        self.assertEqual(self.count(self.off / backups.OFFSITE_NAME), 3)
        self.assertFalse((self.off / backups.OFFSITE_PREV).exists())
        self.store.create(make_task("20261221-190091-coo-01"))
        self.assertFalse(backups.run(self.store, self.co)["offsite"])          # 12 часов не прошло
        self.age(self.off / backups.OFFSITE_NAME, 43200 + 100)
        self.assertTrue(backups.run(self.store, self.co)["offsite"])
        self.assertEqual(self.count(self.off / backups.OFFSITE_NAME), 4)
        self.assertEqual(self.count(self.off / backups.OFFSITE_PREV), 3)
        self.age(self.off / backups.OFFSITE_NAME, 43200 + 100)
        self.store.create(make_task("20261221-190092-coo-01"))
        backups.run(self.store, self.co)
        self.assertEqual(self.count(self.off / backups.OFFSITE_PREV), 4)
        self.assertEqual(sorted(p.name for p in self.off.iterdir()), sorted([backups.OFFSITE_PREV, backups.OFFSITE_NAME]))

    def test_unavailable_offsite_does_not_break_local_copies(self):
        blocker = self.t / "file-not-folder"
        blocker.write_text("x", encoding="utf-8")
        os.environ["ORCH_OFFSITE"] = str(blocker / "sub")
        rep = backups.run(self.store, self.co)
        self.assertTrue(rep["ok"])
        self.assertFalse(rep["offsite"])
        self.assertIn("offsite_error", rep)
        self.assertEqual(self.count(self.folder / "tasks-latest.db"), 3)


class MachineSettings(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("ORCH_BACKUPS", None)
        self._cfg = company.CONFIG
        company.CONFIG = self.t / "machine.json"

    def tearDown(self):
        company.CONFIG = self._cfg
        super().tearDown()

    def test_folders_from_machine_file_only_for_its_root(self):
        company.CONFIG.write_text(json.dumps({"root": str(self.co), "offsite": str(self.off),
                                              "backups": str(self.folder)}), encoding="utf-8")
        self.assertEqual(backups.backups_dir(self.co), self.folder)
        self.assertEqual(backups.offsite_dir(self.co), self.off)
        other = self.t / "other"
        other.mkdir()
        self.assertIsNone(backups.offsite_dir(other))
        self.assertEqual(backups.backups_dir(other), company.data_dir() / "tasks-backups")   # по умолчанию, не чужая папка

    def test_set_machine_setting_writes_root_and_refuses_foreign_company(self):
        backups.set_machine_setting("offsite", self.off, self.co)
        cfg = json.loads(company.CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(cfg, {"root": str(self.co), "offsite": str(self.off)})
        backups.set_machine_setting("offsite", None, self.co)
        self.assertNotIn("offsite", json.loads(company.CONFIG.read_text(encoding="utf-8")))
        with self.assertRaises(ValueError):
            backups.set_machine_setting("offsite", self.off, self.t / "other")

    def test_default_folder_is_under_data_dir_of_isolated_home(self):
        d = company.data_dir()
        self.assertTrue(str(d).startswith(str(_isolate.HOME)), d)


class Restore(Base):
    def test_restore_puts_copy_in_place_and_keeps_old_db_aside(self):
        backups.run(self.store, self.co)
        self.store.create(make_task("20261221-190091-coo-01"))
        self.store.close_db()
        (self.co / "orchestrator").mkdir(exist_ok=True)
        aside = backups.restore(self.folder / "tasks-latest.db", self.store.db_path, self.co)
        self.assertIsNotNone(aside)
        self.assertTrue(aside.exists())
        self.assertEqual(self.count(aside), 4)                    # прежняя база цела, в стороне
        self.assertEqual(self.count(self.store.db_path), 3)
        self.assertFalse(Path(str(self.store.db_path) + "-wal").exists())

    def test_restore_refuses_bad_copy_and_running_daemon(self):
        backups.run(self.store, self.co)
        bad = self.t / "bad.db"
        bad.write_bytes(b"not a database" * 100)
        self.store.close_db()
        with self.assertRaises(RuntimeError):
            backups.restore(bad, self.store.db_path, self.co)
        self.assertEqual(self.count(self.store.db_path), 3)       # база не тронута
        lock = self.co / "orchestrator" / "daemon.lock"
        lock.write_text(str(os.getpid()), encoding="utf-8")                         # «демон жив»
        with self.assertRaises(RuntimeError):
            backups.restore(self.folder / "tasks-latest.db", self.store.db_path, self.co)


class Cli(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("ORCH_BACKUPS", None)
        self.cfg = _isolate.machine_config_path()
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac", "ORCH_STORE": "sqlite"}

    def tearDown(self):
        _isolate.clear_machine_config()
        super().tearDown()

    def run_tasks(self, *args, ok=True):
        r = subprocess.run([sys.executable, "-I", str(ORCH / "tasks"), *args], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_config_backup_status_restore(self):
        self.run_tasks("config", "backups", str(self.folder))
        self.run_tasks("config", "offsite", str(self.off))
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual((cfg["root"], cfg["backups"], cfg["offsite"]), (str(self.co), str(self.folder), str(self.off)))
        st0 = json.loads(self.run_tasks("backup", "--status", "--json").stdout)
        self.assertIsNone(st0["latest"])
        out = self.run_tasks("backup").stdout
        self.assertIn("копия сделана и проверена", out)
        st = json.loads(self.run_tasks("backup", "--status", "--json").stdout)
        self.assertTrue(st["latest"] and st["hourly"] and st["daily"] and st["offsite"])
        self.assertEqual(st["offsite_folder"], str(self.off))
        # порча живой базы: копия не делается, прежние целы
        before = (self.folder / "tasks-latest.db").read_bytes()
        for i in range(60):
            self.store.create(make_task(f"20261221-190200-coo-{i:02d}"))
        self.store.close_db()
        import sqlite3
        c = sqlite3.connect(str(self.store.db_path))
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.close()
        corrupt(self.store.db_path)
        r = self.run_tasks("backup", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("последняя хорошая", r.stderr)
        self.assertEqual((self.folder / "tasks-latest.db").read_bytes(), before)
        # восстановление
        r = self.run_tasks("restore", str(self.folder / "tasks-latest.db"))
        self.assertIn("база восстановлена", r.stdout)
        self.assertTrue(list(self.store.db_path.parent.glob("tasks.db.before-restore-*")))
        self.assertEqual(self.count(self.store.db_path), 3)

    def test_config_for_other_company_is_refused_and_unset_works(self):
        other = self.t / "other"
        other.mkdir()
        self.cfg.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text(json.dumps({"root": str(other), "store": "sqlite"}), encoding="utf-8")
        r = self.run_tasks("config", "offsite", str(self.off), ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("другой компании", r.stderr)
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8")), {"root": str(other), "store": "sqlite"})

    def test_status_on_files_machine(self):
        self.env["ORCH_STORE"] = "files"
        out = self.run_tasks("backup", "--status").stdout
        self.assertIn("files", out)


class DaemonOnce(unittest.TestCase):
    """Демон --once на временной учебной компании: копии появились; порча базы копию не перетирает."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.co = self.t / "company"
        (self.co / "agents").mkdir(parents=True)
        (self.co / "agents" / "coder.json").write_text(json.dumps(
            {"name": "coder", "repo": str(self.t / "repo-coder"), "sees": []}), encoding="utf-8")
        (self.t / "repo-coder").mkdir()
        self.folder = self.t / "copies"
        self.off = self.t / "cloud"
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac", "ORCH_STORE": "sqlite",
                    "ORCH_BUS": str(self.t / "bus"), "ORCH_PROJECTS": str(self.t),
                    "ORCH_BACKUPS": str(self.folder), "ORCH_OFFSITE": str(self.off)}

    def tearDown(self):
        self._tmp.cleanup()

    def test_once_makes_generations_and_reports_in_status(self):
        r = subprocess.run([sys.executable, str(ORCH / "daemon.py"), "--once"], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        for g in ("latest", "hourly", "daily"):
            self.assertTrue((self.folder / f"tasks-{g}.db").is_file(), g)
        self.assertTrue((self.off / backups.OFFSITE_NAME).is_file())
        # status.json демон убирает при выходе — смотрим то, что он клал: через status_body
        probe = ("import sys, json; sys.path.insert(0, %r); import daemon; "
                 "print(json.dumps(daemon.backup_status(), ensure_ascii=False))" % str(ORCH))
        out = subprocess.run([sys.executable, "-c", probe], env=self.env, capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
        st = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertTrue(st["enabled"] and st["latest"] and st["hourly"] and st["daily"] and st["offsite"], st)


if __name__ == "__main__":
    unittest.main()
