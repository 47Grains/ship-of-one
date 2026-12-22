"""Самодиагностика (orchestrator/doctor): каждая проверка — в хорошем и плохом состоянии, на временной учебной
компании; вывод, коды выхода, --json, --fix, быстрый проход демона при старте.

Запуск: python3 -m unittest discover -s tests
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import backups  # noqa: E402
import diagnose  # noqa: E402
import taskstore  # noqa: E402
from test_backups import corrupt  # noqa: E402
from test_taskstore import make_task  # noqa: E402

DOCTOR = ORCH / "doctor"
DAEMON = ORCH / "daemon.py"


def git(*args, cwd=None):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, capture_output=True,
                          text=True, check=True, encoding="utf-8", errors="replace")


def by_id(checks, cid):
    found = [c for c in checks if c["id"] == cid]
    assert found, f"нет проверки {cid}: {[c['id'] for c in checks]}"
    return found[0]


def iso_ago(sec):
    return (datetime.now().astimezone() - timedelta(seconds=sec)).isoformat(timespec="seconds")


class Base(unittest.TestCase):
    """Учебная компания: реестр с одним агентом (git-репозиторий, ветка main), база sqlite, всё изолировано."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.co = self.t / "company"
        self.repo = self.t / "repos" / "coder"
        self.copies = self.t / "copies"
        self.saved = {k: os.environ.get(k) for k in ("ORCH_COMPANY", "ORCH_BACKUPS", "ORCH_OFFSITE", "ORCH_BUS", "ORCH_STORE")}
        for k in self.saved:
            os.environ.pop(k, None)
        os.environ["ORCH_BACKUPS"] = str(self.copies)
        (self.co / "agents").mkdir(parents=True)
        (self.co / "sho1").mkdir()
        (self.co / "sho1" / "company.json").write_text(json.dumps({"director": "coo"}), encoding="utf-8")
        (self.co / "sho1" / "denylist.txt").write_text("слово-которого-нет-" + "в-коде-" + "фреймворка\n", encoding="utf-8")
        (self.co / "CLAUDE.md").write_text("| `coder` | coder | x | y | z |\n", encoding="utf-8")
        for d in ("shared/handoff/inbox/coder", "shared/handoff/answers", "orchestrator/runs"):
            (self.co / d).mkdir(parents=True)
        self.repo.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "a.txt").write_text("x", encoding="utf-8")
        git("add", ".", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self.agent({})
        self.store = taskstore.SqliteStore(self.co / "orchestrator" / "tasks.db", self.co / "shared" / "handoff" / "inbox",
                                           self.co / "shared" / "handoff" / "log.jsonl")
        self.store.create(make_task("20261221-190090-coo-01"))

    def tearDown(self):
        self.store.close_db()
        for d in ("Dropbox", "Library", "OneDrive", "Google Drive"):      # то, что тесты кладут в подменённый HOME
            shutil.rmtree(Path.home() / d, ignore_errors=True)
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        os.environ.pop("ORCH_BACKUPS", None)
        self._tmp.cleanup()

    def agent(self, extra, name="coder", repo=None):
        e = {"name": name, "order": 1, "role": "r", "project": "p", "repo": str(repo or self.repo), "sees": [], **extra}
        (self.co / "agents" / f"{name}.json").write_text(json.dumps(e, ensure_ascii=False), encoding="utf-8")

    def ctx(self, **kw):
        return diagnose.Ctx(self.co, **kw)

    def age(self, path, seconds):
        t = time.time() - seconds
        os.utime(path, (t, t))

    def write_status(self, **fields):
        (self.co / "orchestrator" / "status.json").write_text(
            json.dumps({"updated": iso_ago(5), "machine": "mac", **fields}, ensure_ascii=False), encoding="utf-8")


class Env(Base):
    def test_good_environment(self):
        out = diagnose.check_env(self.ctx(quick=True))
        self.assertEqual(by_id(out, "env.python")["status"], "ok")
        self.assertEqual(by_id(out, "env.git")["status"], "ok")
        self.assertEqual(by_id(out, "env.sqlite")["status"], "ok")

    def test_claude_missing_is_error_with_install_hint(self):
        with mock.patch.object(diagnose.shutil, "which", return_value=None):
            c = by_id(diagnose.check_env(self.ctx(quick=True)), "env.claude")
        self.assertEqual(c["status"], "error")
        self.assertIn("claude --version", c["action"])

    def fake_claude(self, out="", err="", code=0):
        """Поддельная команда claude: на Mac/Linux — скрипт sh, на Windows — claude.cmd (sh там не запустить)."""
        if os.name == "nt":
            fake = self.t / "claude.cmd"
            lines = ["@echo off"] + ([f"echo {out}"] if out else []) + ([f"echo {err} 1>&2"] if err else []) + [f"exit /b {code}"]
            fake.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        else:
            fake = self.t / "claude"
            lines = ["#!/bin/sh"] + ([f"echo '{out}'"] if out else []) + ([f"echo {err} >&2"] if err else []) + [f"exit {code}"]
            fake.write_text("\n".join(lines) + "\n", encoding="utf-8")
            fake.chmod(0o755)
        return fake

    def test_claude_found_and_runs(self):
        fake = self.fake_claude(out="9.9.9 (Claude Code)")
        with mock.patch.object(diagnose.shutil, "which", side_effect=lambda n: str(fake) if n == "claude" else None):
            c = by_id(diagnose.check_env(self.ctx()), "env.claude")
        self.assertEqual(c["status"], "ok", c)
        self.assertIn("9.9.9", c["detail"])

    def test_claude_found_but_broken_is_error(self):
        fake = self.fake_claude(err="boom", code=3)
        with mock.patch.object(diagnose.shutil, "which", side_effect=lambda n: str(fake) if n == "claude" else None):
            c = by_id(diagnose.check_env(self.ctx()), "env.claude")
        self.assertEqual(c["status"], "error")
        self.assertIn("не отработала", c["detail"])

    def test_gitleaks_missing_is_warning(self):
        with mock.patch.object(diagnose.shutil, "which", return_value=None):
            c = by_id(diagnose.check_env(self.ctx(quick=True)), "env.gitleaks")
        self.assertEqual(c["status"], "warn")
        self.assertTrue(c["action"])

    def test_old_python_is_error(self):
        class Old(tuple):
            major, minor, micro = 3, 7, 1

        with mock.patch.object(diagnose.sys, "version_info", Old((3, 7, 1))):
            c = by_id(diagnose.check_env(self.ctx(quick=True)), "env.python")
        self.assertEqual(c["status"], "error")

    @unittest.skipUnless(sys.platform == "darwin", "песочница — только Mac")
    def test_mac_sandbox_present(self):
        self.assertEqual(by_id(diagnose.check_env(self.ctx(quick=True)), "env.sandbox")["status"], "ok")

    @unittest.skipUnless(sys.platform == "darwin", "песочница — только Mac")
    def test_mac_sandbox_missing_is_warning(self):
        real = Path.exists
        with mock.patch.object(diagnose.shutil, "which", return_value=None), \
                mock.patch.object(Path, "exists", lambda p: False if p.name == "sandbox-exec" else real(p)):
            c = by_id(diagnose.check_env(self.ctx(quick=True)), "env.sandbox")
        self.assertEqual(c["status"], "warn")


class Company(Base):
    def machine_file(self, text):
        p = Path(diagnose.company.CONFIG)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def tearDown(self):
        Path(diagnose.company.CONFIG).unlink(missing_ok=True)
        super().tearDown()

    def test_machine_file_good(self):
        self.machine_file(json.dumps({"root": str(self.co)}))
        self.assertEqual(by_id(diagnose.check_company(self.ctx(quick=True)), "company.machine")["status"], "ok")

    def test_machine_file_root_missing_is_error(self):
        self.machine_file(json.dumps({"root": str(self.t / "нет-такой")}))
        c = by_id(diagnose.check_company(self.ctx(quick=True)), "company.machine")
        self.assertEqual(c["status"], "error")
        self.assertIn("нет", c["detail"])

    def test_machine_file_broken_is_error(self):
        self.machine_file("{не json")
        self.assertEqual(by_id(diagnose.check_company(self.ctx(quick=True)), "company.machine")["status"], "error")

    def test_no_machine_file_warns_with_ready_content(self):
        c = by_id(diagnose.check_company(self.ctx(quick=True)), "company.machine")
        self.assertEqual(c["status"], "warn")
        self.assertIn(str(self.co), c["action"])

    def test_no_machine_file_but_env_is_just_info(self):
        os.environ["ORCH_COMPANY"] = str(self.co)
        self.assertEqual(by_id(diagnose.check_company(self.ctx(quick=True)), "company.machine")["status"], "info")

    def test_root_without_agents_is_error(self):
        empty = self.t / "пусто"
        empty.mkdir()
        c = by_id(diagnose.check_company(diagnose.Ctx(empty, quick=True)), "company.root")
        self.assertEqual(c["status"], "error")

    def test_root_missing_is_error(self):
        out = diagnose.check_company(diagnose.Ctx(self.t / "нет", quick=True))
        self.assertEqual(by_id(out, "company.root")["status"], "error")

    def test_settings_good_missing_and_broken(self):
        self.assertEqual(by_id(diagnose.check_company(self.ctx(quick=True)), "company.settings")["status"], "ok")
        (self.co / "sho1" / "company.json").write_text("{oops", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_company(self.ctx(quick=True)), "company.settings")["status"], "error")
        (self.co / "sho1" / "company.json").unlink()
        self.assertEqual(by_id(diagnose.check_company(self.ctx(quick=True)), "company.settings")["status"], "info")

    def test_separation_passes(self):
        c = by_id(diagnose.check_company(self.ctx()), "company.separation")
        self.assertEqual(c["status"], "ok", c)

    def test_separation_fails_when_company_word_is_in_framework(self):
        (self.co / "sho1" / "denylist.txt").write_text("Ship of One\n", encoding="utf-8")   # слово есть в README фреймворка
        c = by_id(diagnose.check_company(self.ctx()), "company.separation")
        self.assertEqual(c["status"], "error", c)

    def test_separation_without_denylist_warns(self):
        (self.co / "sho1" / "denylist.txt").unlink()
        c = by_id(diagnose.check_company(self.ctx()), "company.separation")
        self.assertEqual(c["status"], "warn")
        self.assertIn("denylist.txt", c["action"])


class Registry(Base):
    def test_failed_registry_check_is_reported_as_not_run_not_as_registry_error(self):
        """agent check упал сам (на Windows — кодировка): реестр не виноват и чинить его не советуем."""
        real = diagnose.run
        diagnose.run = lambda cmd, **kw: (1, "Traceback\nUnicodeDecodeError: 'charmap' codec can't decode") \
            if len(cmd) > 2 and str(cmd[1]).endswith("agent") else real(cmd, **kw)
        try:
            checks = diagnose.check_registry(self.ctx())
        finally:
            diagnose.run = real
        self.assertEqual(by_id(checks, "agents.registry")["status"], "ok")
        c = by_id(checks, "agents.registry.run")
        self.assertEqual(c["status"], "warn")
        self.assertIn("проверка не отработала", c["detail"])
        self.assertNotIn("поправьте поле repo", c["action"])

    def test_good(self):
        c = by_id(diagnose.check_registry(self.ctx()), "agents.registry")
        self.assertEqual(c["status"], "ok", c)

    def test_branch_from_registry_exists(self):
        self.agent({"branch": "main"})
        self.assertEqual(by_id(diagnose.check_registry(self.ctx()), "agents.registry")["status"], "ok")

    def test_missing_branch_is_error(self):
        self.agent({"branch": "feature-99"})
        c = by_id(diagnose.check_registry(self.ctx()), "agents.registry")
        self.assertEqual(c["status"], "error")
        self.assertIn("feature-99", c["detail"])

    def test_repo_is_not_git_is_error(self):
        plain = self.t / "plain"
        plain.mkdir()
        self.agent({}, repo=plain)
        c = by_id(diagnose.check_registry(self.ctx()), "agents.registry")
        self.assertEqual(c["status"], "error")
        self.assertIn("не git-репозиторий", c["detail"])

    def test_missing_folder_comes_from_agent_check(self):
        self.agent({}, repo=self.t / "нет-папки")
        c = by_id(diagnose.check_registry(self.ctx()), "agents.registry")
        self.assertEqual(c["status"], "error")
        self.assertIn("нет папки", c["detail"])

    def test_duplicate_names_are_error(self):
        self.agent({}, name="coder")
        copy = json.loads((self.co / "agents" / "coder.json").read_text(encoding="utf-8"))
        (self.co / "agents" / "coder-copy.json").write_text(json.dumps(copy), encoding="utf-8")   # то же name в двух файлах
        c = by_id(diagnose.check_registry(self.ctx()), "agents.registry")
        self.assertEqual(c["status"], "error")
        self.assertIn("повторяется", c["detail"])

    def test_broken_json_is_error(self):
        (self.co / "agents" / "bad.json").write_text("{не json", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_registry(self.ctx()), "agents.registry")["status"], "error")

    def test_agent_of_other_machine_is_not_checked_for_folder(self):
        self.agent({"machine": "windows", "order": 2}, name="winagent", repo="C:/нет/такой")
        (self.co / "CLAUDE.md").write_text("| `coder` | c | x | y | z |\n| `winagent` | c | x | y | z |\n", encoding="utf-8")
        c = by_id(diagnose.check_registry(self.ctx()), "agents.registry")
        self.assertEqual(c["status"], "ok", c)


class Store(Base):
    def test_good(self):
        out = diagnose.check_store(self.ctx())
        for cid in ("store.dirs", "store.kind", "store.db", "store.stuck", "store.inbox"):
            self.assertEqual(by_id(out, cid)["status"], "ok", by_id(out, cid))
        self.assertIn("sqlite", by_id(out, "store.kind")["detail"])

    def test_kind_source_is_named(self):
        os.environ["ORCH_STORE"] = "files"
        c = by_id(diagnose.check_store(self.ctx()), "store.kind")
        self.assertIn("ORCH_STORE", c["detail"])
        self.assertIn("files", c["detail"])

    def test_kind_from_machine_file(self):
        _isolate.write_machine_config(root=str(self.co), store="sqlite")
        try:
            c = by_id(diagnose.check_store(self.ctx()), "store.kind")
        finally:
            _isolate.clear_machine_config()
        self.assertIn("файл настроек машины", c["detail"])

    def test_missing_work_dirs_warn(self):
        (self.co / "shared" / "handoff" / "answers").rmdir()
        c = by_id(diagnose.check_store(self.ctx()), "store.dirs")
        self.assertEqual(c["status"], "warn")
        self.assertIn("doctor --fix", c["action"])

    def test_corrupt_database_is_error(self):
        self.store.close_db()
        for i in range(200):
            self.store.create(make_task(f"20261221-1900{i:02d}-coo-{i:02d}", instruction="х" * 800)) if False else None
        db = self.co / "orchestrator" / "tasks.db"
        c = sqlite3.connect(db)
        c.execute("PRAGMA journal_mode=DELETE")
        for i in range(300):
            c.execute("INSERT INTO tasks (id, to_agent, from_agent, type, status, created_at, updated_at, origin, body) "
                      "VALUES (?, 'coder', 'coo', 'u', 'completed', ?, ?, 'local', ?)",
                      (f"20261221-{i:06d}-coo-01", iso_ago(5), iso_ago(5), json.dumps({"x": "я" * 600})))
        c.commit()
        c.close()
        corrupt(db)
        c = by_id(diagnose.check_store(self.ctx()), "store.db")
        self.assertEqual(c["status"], "error")
        self.assertIn("tasks restore", c["action"])

    def test_stuck_processing_task_warns_fresh_does_not(self):
        self.assertTrue(self.store.claim("20261221-190090-coo-01"))
        self.assertEqual(by_id(diagnose.check_store(self.ctx()), "store.stuck")["status"], "ok")
        conn = sqlite3.connect(self.co / "orchestrator" / "tasks.db")
        conn.execute("UPDATE tasks SET updated_at=?", (iso_ago(3 * 3600),))
        conn.commit()
        conn.close()
        c = by_id(diagnose.check_store(self.ctx()), "store.stuck")
        self.assertEqual(c["status"], "warn")
        self.assertIn("20261221-190090-coo-01", c["detail"])

    def test_long_task_timeout_from_payload_is_respected(self):
        self.store.close_db()
        conn = sqlite3.connect(self.co / "orchestrator" / "tasks.db")
        body = json.loads(conn.execute("SELECT body FROM tasks").fetchone()[0])
        body["payload"]["timeout_s"] = 4 * 3600
        conn.execute("UPDATE tasks SET status='processing', updated_at=?, body=?", (iso_ago(3 * 3600), json.dumps(body)))
        conn.commit()
        conn.close()
        self.assertEqual(by_id(diagnose.check_store(self.ctx()), "store.stuck")["status"], "ok")

    def test_rejected_and_broken_inbox_files_warn(self):
        d = self.co / "shared" / "handoff" / "inbox" / "coder"
        (d / "20261221-190099-coo-01.json.rejected").write_text("{}", encoding="utf-8")
        (d / "20261221-190098-coo-01.json").write_text("{не json", encoding="utf-8")
        c = by_id(diagnose.check_store(self.ctx()), "store.inbox")
        self.assertEqual(c["status"], "warn")
        self.assertIn("20261221-190099-coo-01.json.rejected", c["detail"])
        self.assertIn("20261221-190098-coo-01.json", c["detail"])

    def test_good_pending_file_is_not_garbage(self):
        d = self.co / "shared" / "handoff" / "inbox" / "coder"
        (d / "20261221-190097-coo-01.json").write_text(json.dumps(make_task("20261221-190097-coo-01")), encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_store(self.ctx()), "store.inbox")["status"], "ok")

    def test_files_store_stuck_processing(self):
        os.environ["ORCH_STORE"] = "files"
        d = self.co / "shared" / "handoff" / "inbox" / "coder"
        p = d / "20261221-190096-coo-01.processing.json"
        p.write_text(json.dumps(make_task("20261221-190096-coo-01", status="processing")), encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_store(self.ctx()), "store.stuck")["status"], "ok")
        self.age(p, 3 * 3600)
        self.assertEqual(by_id(diagnose.check_store(self.ctx()), "store.stuck")["status"], "warn")


class Daemon(Base):
    def test_not_running_is_error_with_command(self):
        c = by_id(diagnose.check_daemon(self.ctx()), "daemon.running")
        self.assertEqual(c["status"], "error")
        # на Windows подсказка — daemonctl.py start (без ctl), на остальных — ctl start (см. check_daemon)
        self.assertIn("daemonctl.py\" start" if self.ctx().windows else "ctl start", c["action"])

    def test_orphan_lock_is_error(self):
        (self.co / "orchestrator" / "daemon.lock").write_text("99999999", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.running")["status"], "error")

    def test_running_with_fresh_status_ok(self):
        (self.co / "orchestrator" / "daemon.lock").write_text(str(os.getpid()), encoding="utf-8")
        self.write_status()
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.running")["status"], "ok")

    def test_running_with_stale_status_warns(self):
        (self.co / "orchestrator" / "daemon.lock").write_text(str(os.getpid()), encoding="utf-8")
        self.write_status(updated=iso_ago(900))
        c = by_id(diagnose.check_daemon(self.ctx()), "daemon.running")
        self.assertEqual(c["status"], "warn")
        # совет своей платформы: на Windows — daemonctl.py stop (не Stop-ScheduledTask и не ctl), на остальных — ctl stop
        self.assertIn("daemonctl.py", c["action"]) if os.name == "nt" else self.assertIn("ctl stop", c["action"])
        if os.name == "nt":
            self.assertNotIn("Stop-ScheduledTask", c["action"])
            self.assertNotIn("orchestrator/ctl", c["action"])
            self.assertIn(str(self.co / "orchestrator" / "daemon.log"), c["action"])

    def test_running_without_status_file_warns(self):
        (self.co / "orchestrator" / "daemon.lock").write_text(str(os.getpid()), encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.running")["status"], "warn")

    def test_self_check_does_not_need_lock(self):
        c = by_id(diagnose.check_daemon(self.ctx(self_daemon=True)), "daemon.running")
        self.assertEqual(c["status"], "ok")

    def test_log_errors(self):
        log = self.co / "orchestrator" / "daemon.log"
        log.write_text(f"{iso_ago(60)}  демон запущен\n{iso_ago(30)}  t-1: ошибка записи\n", encoding="utf-8")
        c = by_id(diagnose.check_daemon(self.ctx()), "daemon.log")
        self.assertEqual(c["status"], "warn")
        self.assertIn("ошибка записи", c["detail"])

    def test_old_log_errors_and_clean_log_are_ok(self):
        log = self.co / "orchestrator" / "daemon.log"
        log.write_text(f"{iso_ago(30 * 3600)}  t-1: ошибка записи\n{iso_ago(30)}  всё хорошо\n", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.log")["status"], "ok")

    def test_no_log_is_info(self):
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.log")["status"], "info")

    @unittest.skipUnless(sys.platform == "darwin", "launchd — только Mac")
    def test_mac_autostart(self):
        c = by_id(diagnose.check_daemon(self.ctx()), "daemon.autostart")
        self.assertEqual(c["status"], "warn")
        folder = Path.home() / "Library" / "LaunchAgents"
        folder.mkdir(parents=True)
        (folder / "x.plist").write_text("<string>/x/orchestrator/daemon.py</string>", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.autostart")["status"], "ok")
        (folder / "x.plist").write_text("<string>other</string>", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_daemon(self.ctx()), "daemon.autostart")["status"], "warn")
        (folder / "x.plist").unlink()
        folder.rmdir()

    @unittest.skipUnless(os.name == "nt", "Планировщик — только Windows")
    def test_windows_autostart(self):
        self.assertIn(by_id(diagnose.check_daemon(self.ctx()), "daemon.autostart")["status"], ("ok", "warn", "skip"))


class Backups(Base):
    def make_copies(self):
        rep = backups.run(self.store, self.co)
        self.assertTrue(rep["ok"], rep)

    def test_no_copies_warns_with_ready_command(self):
        c = by_id(diagnose.check_backups(self.ctx()), "backups.latest")
        self.assertEqual(c["status"], "warn")
        self.assertIn("tasks backup", c["action"])

    def test_fresh_copies_ok(self):
        self.make_copies()
        c = by_id(diagnose.check_backups(self.ctx()), "backups.latest")
        self.assertEqual(c["status"], "ok", c)
        for g in ("latest", "hourly", "daily"):
            self.assertIn(g, c["detail"])

    def test_old_latest_copy_warns(self):
        self.make_copies()
        self.age(self.copies / "tasks-latest.db", 2 * 3600)
        c = by_id(diagnose.check_backups(self.ctx()), "backups.latest")
        self.assertEqual(c["status"], "warn")
        self.assertIn("2 ч", c["detail"])

    def test_live_check_failure_from_status_is_error(self):
        self.make_copies()
        self.write_status(backups={"enabled": True, "check": {"ok": False, "at": iso_ago(5), "error": "битая страница"}})
        c = by_id(diagnose.check_backups(self.ctx()), "backups.latest")
        self.assertEqual(c["status"], "error")
        self.assertIn("битая страница", c["detail"])

    def test_offsite_not_set_warns_and_names_clouds(self):
        self.make_copies()
        (Path.home() / "Dropbox").mkdir(exist_ok=True)
        c = by_id(diagnose.check_backups(self.ctx()), "backups.offsite")
        self.assertEqual(c["status"], "warn")
        self.assertIn("tasks config offsite", c["action"])
        self.assertIn("Dropbox", c["action"])
        self.assertIn("Dropbox", by_id(diagnose.check_backups(self.ctx()), "backups.cloud")["detail"])

    def test_offsite_not_set_and_no_clouds_gives_generic_advice(self):
        self.make_copies()
        c = by_id(diagnose.check_backups(self.ctx()), "backups.offsite")
        self.assertEqual(c["status"], "warn")
        self.assertIn("tasks config offsite <папка>", c["action"])

    def test_offsite_fresh_ok_and_old_warns(self):
        off = self.t / "cloud"
        os.environ["ORCH_OFFSITE"] = str(off)
        self.make_copies()
        self.assertEqual(by_id(diagnose.check_backups(self.ctx()), "backups.offsite")["status"], "ok")
        self.age(off / backups.OFFSITE_NAME, 30 * 3600)
        self.assertEqual(by_id(diagnose.check_backups(self.ctx()), "backups.offsite")["status"], "warn")

    def test_offsite_folder_missing_and_not_yet_made_warn(self):
        os.environ["ORCH_OFFSITE"] = str(self.t / "нет-диска")
        self.assertEqual(by_id(diagnose.check_backups(self.ctx()), "backups.offsite")["status"], "warn")
        (self.t / "нет-диска").mkdir()
        c = by_id(diagnose.check_backups(self.ctx()), "backups.offsite")
        self.assertEqual(c["status"], "warn")
        self.assertIn("ещё не попала", c["detail"])

    def test_files_store_skips_backups(self):
        os.environ["ORCH_STORE"] = "files"
        self.assertEqual(by_id(diagnose.check_backups(self.ctx()), "backups.latest")["status"], "skip")

    def test_cloud_folders_found_and_missing(self):
        self.assertEqual(diagnose.cloud_folders(), [])
        (Path.home() / "Dropbox").mkdir()
        if sys.platform == "darwin":
            (Path.home() / "Library" / "CloudStorage" / "OneDrive-Личный").mkdir(parents=True)
            (Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs").mkdir(parents=True)
        names = [p.name for p in diagnose.cloud_folders()]
        self.assertIn("Dropbox", names)
        if sys.platform == "darwin":
            self.assertIn("OneDrive-Личный", names)
            self.assertIn("com~apple~CloudDocs", names)


class Hooks(Base):
    def test_director_hook_missing_then_installed(self):
        c = by_id(diagnose.check_hooks(self.ctx()), "hooks.pm_inbox")
        self.assertEqual(c["status"], "warn", c)
        self.assertIn("install-director-hook", c["action"])
        r = subprocess.run([sys.executable, str(ORCH / "install-director-hook")], env=self.ctx().env(),
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(by_id(diagnose.check_hooks(self.ctx()), "hooks.pm_inbox")["status"], "ok")

    def set_remote(self, push=None):
        git("remote", "add", "origin", "/srv/remote/coder.git", cwd=self.repo)
        if push:
            git("config", "remote.origin.pushurl", push, cwd=self.repo)

    def test_pre_push_missing_warns_and_marker_makes_it_ok(self):
        self.set_remote()
        c = by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")
        self.assertEqual(c["status"], "warn", c)
        self.assertIn("coder", c["detail"])
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\n# company-security-pre-push\n", encoding="utf-8")
        c = by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")
        self.assertEqual(c["status"], "ok", c)

    def test_foreign_pre_push_does_not_count(self):
        self.set_remote()
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.assertEqual(by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")["status"], "warn")

    def test_no_remote_disabled_push_or_push_false_are_not_checked(self):
        self.assertEqual(by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")["status"], "info")
        self.set_remote(push="no-push-agent-clone")
        self.assertEqual(by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")["status"], "info")
        git("config", "remote.origin.pushurl", "/srv/remote/coder.git", cwd=self.repo)
        self.assertEqual(by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")["status"], "warn")
        self.agent({"push": False})
        self.assertEqual(by_id(diagnose.check_hooks(self.ctx()), "hooks.pre_push")["status"], "info")


class Bus(Base):
    def test_no_bus_is_skipped(self):
        self.assertEqual(by_id(diagnose.check_bus(self.ctx()), "bus.repo")["status"], "skip")

    def test_bus_dir_missing_not_git_and_no_remote_are_errors(self):
        bus = self.t / "bus"
        os.environ["ORCH_BUS"] = str(bus)
        self.assertEqual(by_id(diagnose.check_bus(self.ctx()), "bus.repo")["status"], "error")
        bus.mkdir()
        c = by_id(diagnose.check_bus(self.ctx()), "bus.repo")
        self.assertEqual(c["status"], "error")
        self.assertIn("не git", c["detail"])
        git("init", "-q", "-b", "main", cwd=bus)
        c = by_id(diagnose.check_bus(self.ctx()), "bus.repo")
        self.assertEqual(c["status"], "error")
        self.assertIn("remote", c["detail"])

    def test_bus_with_remote_and_exchange_age(self):
        bus = self.t / "bus"
        bus.mkdir()
        git("init", "-q", "-b", "main", cwd=bus)
        git("remote", "add", "origin", "/srv/bus.git", cwd=bus)
        os.environ["ORCH_BUS"] = str(bus)
        out = diagnose.check_bus(self.ctx())
        self.assertEqual(by_id(out, "bus.repo")["status"], "ok")
        self.assertEqual(by_id(out, "bus.exchange")["status"], "warn")          # обмена ещё не было
        self.write_status(bus_synced=iso_ago(60))
        self.assertEqual(by_id(diagnose.check_bus(self.ctx()), "bus.exchange")["status"], "ok")
        self.write_status(bus_synced=iso_ago(3 * 3600))
        c = by_id(diagnose.check_bus(self.ctx()), "bus.exchange")
        self.assertEqual(c["status"], "warn")
        self.assertIn("3 ч", c["detail"])

    def test_bus_found_next_to_company_without_env(self):
        bus = self.t / "company-bus"
        bus.mkdir()
        git("init", "-q", "-b", "main", cwd=bus)
        self.assertEqual(by_id(diagnose.check_bus(self.ctx()), "bus.repo")["status"], "error")     # remote нет


class Summary(unittest.TestCase):
    def test_exit_codes_and_wording(self):
        ok, warn, err = (diagnose.chk("S", "a", s, "t") for s in ("ok", "warn", "error"))
        self.assertEqual(diagnose.summary([ok])["exit"], 0)
        self.assertEqual(diagnose.summary([ok, warn])["exit"], 1)
        self.assertEqual(diagnose.summary([ok, warn, err])["exit"], 2)
        self.assertEqual(diagnose.summary_line({"errors": 1, "warnings": 2}), "1 ошибка, 2 предупреждения")
        self.assertEqual(diagnose.summary_line({"errors": 5, "warnings": 11}), "5 ошибок, 11 предупреждений")

    def test_action_only_for_problems(self):
        self.assertEqual(diagnose.chk("S", "a", "ok", "t", action="x")["action"], "")
        self.assertEqual(diagnose.chk("S", "a", "warn", "t", action="x")["action"], "x")

    def test_failure_of_one_section_does_not_stop_others(self):
        def check_env(ctx):
            raise RuntimeError("сбой")

        check_env.section = "Окружение"
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(diagnose, "SECTION_FUNCS", (check_env,) + diagnose.SECTION_FUNCS[1:]):
                out = diagnose.run_checks(d, quick=True)
        bad = [c for c in out if c["id"].endswith(".internal")]
        self.assertEqual([c["section"] for c in bad], ["Окружение"])
        self.assertTrue(any(c["id"] == "company.root" for c in out))


class Cli(Base):
    def run_doctor(self, *args):
        env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac"}
        return subprocess.run([sys.executable, str(DOCTOR), *args], env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=300)

    def test_table_and_exit_code(self):
        r = self.run_doctor("--quick")
        self.assertIn(r.returncode, (1, 2), r.stdout)       # демон не запущен — ошибка
        for section in diagnose.SECTIONS[:6]:
            self.assertIn(section, r.stdout)
        self.assertIn("что сделать:", r.stdout)
        last = r.stdout.strip().splitlines()[-1]
        self.assertTrue(last.startswith("Итог:") and "ошиб" in last and "предупрежд" in last, last)

    def test_json(self):
        r = self.run_doctor("--json", "--quick")
        data = json.loads(r.stdout)
        self.assertEqual(data["summary"]["exit"], r.returncode)
        self.assertEqual(data["company"], str(self.co))
        self.assertTrue(all({"section", "id", "status", "title", "detail", "action"} <= set(c) for c in data["checks"]))
        self.assertEqual(data["summary"]["errors"], sum(c["status"] == "error" for c in data["checks"]))

    def test_exit_zero_when_nothing_to_fix(self):
        # всё хорошее состояние: демон «запущен» (наш pid), свежие копии и внешняя, хуки, шины нет
        (self.co / "orchestrator" / "daemon.lock").write_text(str(os.getpid()), encoding="utf-8")
        self.write_status()
        os.environ["ORCH_OFFSITE"] = str(self.t / "cloud")
        backups.run(self.store, self.co)
        subprocess.run([sys.executable, str(ORCH / "install-director-hook")], env={**os.environ, "ORCH_COMPANY": str(self.co)},
                       capture_output=True)
        Path(diagnose.company.CONFIG).parent.mkdir(parents=True, exist_ok=True)
        Path(diagnose.company.CONFIG).write_text(json.dumps({"root": str(self.co)}), encoding="utf-8")
        try:
            r = self.run_doctor("--json", "--quick")
        finally:
            Path(diagnose.company.CONFIG).unlink(missing_ok=True)
        data = json.loads(r.stdout)
        bad = [(c["id"], c["status"], c["detail"]) for c in data["checks"] if c["status"] in ("warn", "error")]
        # без launchd/gitleaks на этой машине честно получаются предупреждения среды — остальное чисто
        allowed = {"env.gitleaks", "daemon.autostart", "daemon.log"}
        self.assertEqual([b for b in bad if b[0] not in allowed], [], bad)

    def test_machine_not_found_is_reported(self):
        env = {k: v for k, v in os.environ.items() if k != "ORCH_COMPANY"}
        with mock.patch.dict(os.environ, {}, clear=False):
            r = subprocess.run([sys.executable, str(DOCTOR), "--json"], env={**env, "ORCH_MACHINE": "mac"},
                               capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=self.t)
        # у клона фреймворка нет папки agents/ — компания «не найдена»: ошибка, а не трассировка
        self.assertIn(r.returncode, (2,), r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_fix_creates_work_dirs_and_first_backup_but_nothing_else(self):
        (self.co / "shared" / "handoff" / "answers").rmdir()
        (self.co / "orchestrator" / "runs").rmdir()
        self.assertFalse(self.copies.exists())
        before_agents = (self.co / "agents" / "coder.json").read_text(encoding="utf-8")
        before_settings = (self.co / "sho1" / "company.json").read_text(encoding="utf-8")
        r = self.run_doctor("--fix", "--json", "--quick")
        data = json.loads(r.stdout)
        self.assertTrue(any("создана папка" in f for f in data["fixed"]), data["fixed"])
        self.assertTrue(any("копия базы" in f for f in data["fixed"]), data["fixed"])
        self.assertTrue((self.co / "shared" / "handoff" / "answers").is_dir())
        self.assertTrue((self.co / "orchestrator" / "runs").is_dir())
        self.assertTrue((self.copies / "tasks-latest.db").is_file())
        self.assertEqual(by_id(data["checks"], "store.dirs")["status"], "ok")
        self.assertEqual((self.co / "agents" / "coder.json").read_text(encoding="utf-8"), before_agents)
        self.assertEqual((self.co / "sho1" / "company.json").read_text(encoding="utf-8"), before_settings)
        self.assertFalse((self.co / "orchestrator" / "daemon.lock").exists())

    def test_fix_does_not_touch_existing_backup(self):
        backups.run(self.store, self.co)
        before = (self.copies / "tasks-latest.db").stat().st_mtime_ns
        self.assertEqual(diagnose.apply_fixes(self.co), [])
        self.assertEqual((self.copies / "tasks-latest.db").stat().st_mtime_ns, before)

    def test_without_fix_nothing_is_written(self):
        (self.co / "shared" / "handoff" / "answers").rmdir()
        self.run_doctor("--quick")
        self.assertFalse((self.co / "shared" / "handoff" / "answers").exists())
        self.assertFalse(self.copies.exists())


class DaemonStart(unittest.TestCase):
    def test_daemon_writes_doctor_line_to_log_at_start(self):
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            co, repo = t / "co", t / "repo"
            (co / "agents").mkdir(parents=True)
            repo.mkdir()
            (co / "agents" / "coder.json").write_text(json.dumps({"name": "coder", "repo": str(repo), "sees": []}), encoding="utf-8")
            env = {**os.environ, "ORCH_COMPANY": str(co), "ORCH_MACHINE": "mac", "ORCH_BUS": str(t / "bus"),
                   "ORCH_PROJECTS": str(t), "ORCH_BACKUPS": str(t / "copies")}
            r = subprocess.run([sys.executable, str(DAEMON), "--once"], env=env, capture_output=True, text=True,
                               encoding="utf-8", timeout=180)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            log = (co / "orchestrator" / "daemon.log").read_text(encoding="utf-8")
            line = [ln for ln in log.splitlines() if "самодиагностика:" in ln]
            self.assertEqual(len(line), 1, log)
            self.assertIn("ошиб", line[0])

    def test_status_field_has_time_errors_and_warnings(self):
        checks = [diagnose.chk("S", "a", "error", "t"), diagnose.chk("S", "b", "warn", "t"), diagnose.chk("S", "c", "ok", "t")]
        st = diagnose.doctor_status(checks)
        self.assertEqual((st["errors"], st["warnings"]), (1, 1))
        self.assertTrue(datetime.fromisoformat(st["at"]))

    def test_status_json_gets_doctor_field(self):
        # status_body берёт итог проверки из DOCTOR; сам демон при старте его заполняет (см. тест выше)
        src = (ORCH / "daemon.py").read_text(encoding="utf-8")
        self.assertIn('"doctor": DOCTOR["result"]', src)


if __name__ == "__main__":
    unittest.main()
