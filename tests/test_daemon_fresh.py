"""Демон на свежей учебной компании: рабочие папки создаёт сам, dry-run не пишет файлов, трекер/Linear — только
если настроены, промпт ссылается на docs/protocol.md и на SCHEMA.md компании — только если он есть.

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

ROOT =Path(__file__).resolve().parent.parent
DAEMON = ROOT / "orchestrator" / "daemon.py"
TASKS = ROOT / "orchestrator" / "tasks"


def snapshot(base):
    return sorted((str(p.relative_to(base)), p.stat().st_size if p.is_file() else 0,
                   p.stat().st_mtime_ns if p.is_file() else 0)
                  for p in Path(base).rglob("*") if p.is_file() or p.is_dir())


class FreshCompany(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name)
        self.co, self.repo, self.bus, self.proj = t / "co", t / "repo-coder", t / "bus", t / "projects"
        (self.co / "agents").mkdir(parents=True)
        self.repo.mkdir()
        self.proj.mkdir()
        (self.co / "agents" / "coder.json").write_text(json.dumps({"name": "coder", "repo": str(self.repo), "sees": []}),
                                                       encoding="utf-8")
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac", "ORCH_BUS": str(self.bus),
                    "ORCH_PROJECTS": str(self.proj)}
        self.env.pop("ORCH_STORE", None)

    def tearDown(self):
        self._tmp.cleanup()

    def run_py(self, *args):
        return subprocess.run([sys.executable, *map(str, args)], env=self.env, capture_output=True, text=True,
                              encoding="utf-8", timeout=120)

    def test_once_on_empty_company_creates_work_dirs_itself(self):
        self.assertFalse((self.co / "orchestrator").exists())
        r = self.run_py(DAEMON, "--once")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        for d in ("orchestrator", "orchestrator/runs", "shared/handoff/inbox", "shared/handoff/answers"):
            self.assertTrue((self.co / d).is_dir(), d)
        self.assertTrue((self.co / "orchestrator" / "daemon.log").exists())

    def test_new_company_is_sqlite_and_dry_run_writes_no_files_at_all(self):
        self.assertIn("sqlite", self.run_py(TASKS, "where").stdout)
        self.run_py(TASKS, "create", "--to", "coder", "--from", "coo", "--type", "update", "--instruction", "проба")
        (self.co / "shared" / "handoff" / "inbox" / "coder").mkdir(parents=True)
        (self.co / "shared" / "handoff" / "inbox" / "coder" / "20261221-220000-coo-01.json").write_text(json.dumps(
            {"id": "20261221-220000-coo-01", "from": "coo", "to": "coder", "type": "update",
             "created_at": "2026-12-21T22:00:00+02:00", "status": "pending", "instruction": "файлом", "payload": {}}),
            encoding="utf-8")
        before = snapshot(self.co)
        db_before = (self.co / "orchestrator" / "tasks.db").stat().st_size
        r = self.run_py(DAEMON, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(r.stdout.count("[dry-run] взял бы"), 2, r.stdout)
        self.assertEqual(snapshot(self.co), before)           # ни файла, ни -wal/-shm, ни изменённого времени
        self.assertEqual((self.co / "orchestrator" / "tasks.db").stat().st_size, db_before)
        self.assertFalse((self.co / "orchestrator" / "daemon.log").exists())

    def test_dry_run_on_company_that_never_ran_creates_nothing(self):
        before = snapshot(self.co)
        r = self.run_py(DAEMON, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(snapshot(self.co), before)
        self.assertFalse(self.bus.exists())


class PromptGating(unittest.TestCase):
    """Промпт и инструменты: трекер и Linear — только если настроены; ссылка на протокол — всегда."""

    def run_probe(self, settings, schema):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            co, repo = t / "co", t / "repo"
            (co / "agents").mkdir(parents=True)
            (co / "sho1").mkdir()
            repo.mkdir()
            (co / "agents" / "coder.json").write_text(json.dumps({"name": "coder", "repo": str(repo), "sees": []}),
                                                      encoding="utf-8")
            (co / "sho1" / "company.json").write_text(json.dumps(settings), encoding="utf-8")
            if schema:
                (co / "SCHEMA.md").write_text("# правила\n", encoding="utf-8")
            code = (
                "import sys, json\n"
                f"sys.path.insert(0, {str(ROOT / 'orchestrator')!r})\n"
                "import daemon\n"
                "daemon.reload_registry()\n"
                "task = {'id': '20261221-220100-coo-01', 'from': 'coo', 'to': 'coder', 'type': 'update',\n"
                "        'created_at': 'x', 'status': 'pending', 'instruction': 'x', 'payload': {}}\n"
                "logged = []\n"
                "daemon.log = logged.append\n"
                "daemon.run_agent('coder', task, daemon.Path('/x/task.json'), dry_run=True)\n"
                "print(json.dumps({'prompt': daemon.agent_prompt('coder', task, daemon.Path('/x/task.json')),\n"
                "                  'cmd': '\\n'.join(logged)}))\n")
            env = {**os.environ, "ORCH_COMPANY": str(co), "ORCH_MACHINE": "mac", "ORCH_BUS": str(t / "bus"),
                   "ORCH_PROJECTS": str(t / "p"), "ORCH_STORE": "sqlite"}
            r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, encoding="utf-8",
                               timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            return json.loads(r.stdout.strip().splitlines()[-1])

    def test_no_tracker_and_no_linear_by_default(self):
        out = self.run_probe({}, schema=False)
        self.assertNotIn("Linear", out["prompt"])
        self.assertNotIn("mcp__tracker", out["prompt"])
        self.assertNotIn("mcp__linear__", out["cmd"])
        self.assertNotIn("mcp__tracker__", out["cmd"])
        self.assertIn("docs/protocol.md", out["prompt"])
        self.assertNotIn("SCHEMA.md", out["prompt"])

    def test_linear_only_when_company_configured_it(self):
        out = self.run_probe({"linear": True}, schema=True)
        self.assertIn("Linear", out["prompt"])
        self.assertIn("mcp__linear__save_comment", out["cmd"])
        self.assertIn("docs/protocol.md", out["prompt"])
        self.assertIn("SCHEMA.md", out["prompt"])


if __name__ == "__main__":
    unittest.main()
