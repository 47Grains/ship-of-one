"""Демон поверх taskstore: цикл claim → агент → итог на временной компании, без запуска claude.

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

ORCH =Path(__file__).resolve().parent.parent / "orchestrator"
_TMP = tempfile.TemporaryDirectory()
CO = Path(_TMP.name) / "company"
REPO = Path(_TMP.name) / "repo-coder"
PMREPO = Path(_TMP.name) / "repo-pm"
for d in (CO / "agents", CO / "shared" / "handoff" / "inbox" / "coder", CO / "shared" / "handoff" / "inbox" / "pm-x",
          CO / "shared" / "handoff" / "answers", CO / "orchestrator" / "runs", REPO, PMREPO):
    d.mkdir(parents=True, exist_ok=True)
(CO / "agents" / "coder.json").write_text(json.dumps({"name": "coder", "repo": str(REPO), "sees": []}), encoding="utf-8")
(CO / "agents" / "pm-x.json").write_text(json.dumps(
    {"name": "pm-x", "repo": str(PMREPO), "sees": [], "manages": ["coder"], "manual": False}), encoding="utf-8")
(CO / "SCHEMA.md").write_text("# SCHEMA\n", encoding="utf-8")
os.environ["ORCH_COMPANY"] = str(CO)
os.environ["ORCH_MACHINE"] = "mac"
KIND = os.environ.get("TEST_STORE", "files")      # test_daemon_sqlite.py гоняет эти же тесты с TEST_STORE=sqlite
os.environ["ORCH_STORE"] = KIND                   # демон читает хранилище при импорте; потом переменная убирается
sys.path.insert(0, str(ORCH))
import daemon  # noqa: E402
import taskstore  # noqa: E402
del os.environ["ORCH_STORE"]

daemon.notify = lambda *a, **k: None
daemon.phone = lambda *a, **k: None
daemon.pult_message = lambda *a, **k: None
S = daemon.STORE


def task(tid, to="coder", frm="director", **kw):   # director — директор по умолчанию (без настроек компании): тормоз пары ему не мешает
    t = {"id": tid, "from": frm, "to": to, "type": "update", "created_at": "2026-12-21T18:00:00+02:00",
         "status": "pending", "instruction": "x", "payload": {}}
    t.update(kw)
    return t


def take(tid):
    daemon.reload_registry()
    t = S.get(tid)
    got = daemon.handle(t)
    assert got, f"{tid} не взята"
    return got


class DaemonFlow(unittest.TestCase):
    def setUp(self):
        self._orig = daemon.run_agent

    def tearDown(self):
        daemon.run_agent = self._orig

    def test_agent_closes_through_store_journal_once(self):
        S.create(task("20261221-190000-coo-01"))
        agent, t, claimed = take("20261221-190000-coo-01")
        self.assertEqual(S.state(t["id"]), "processing")
        if KIND == "files":
            self.assertEqual(claimed.name, "20261221-190000-coo-01.processing.json")
        else:
            self.assertEqual(json.loads(claimed.read_text(encoding="utf-8"))["id"], t["id"])   # снимок для промпта

        def fake(agent, task_, claimed_, dry_run=False):      # агент вызвал tasks close
            S.close(task_["id"], "completed", "сделано")
            return 0
        daemon.run_agent = fake
        daemon._execute(agent, t, claimed)
        self.assertEqual(S.state(t["id"]), "completed")
        self.assertEqual([e["status"] for e in S.events(t["id"])], ["completed"])

    @unittest.skipUnless(KIND == "files", "переименование файла — только у хранилища files")
    def test_agent_renames_file_old_protocol(self):
        S.create(task("20261221-190001-coo-01"))
        agent, t, claimed = take("20261221-190001-coo-01")

        def fake(agent, task_, claimed_, dry_run=False):      # старый путь: переименовал файл сам
            os.rename(claimed_, claimed_.with_name("20261221-190001-coo-01.failed.json"))
            return 0
        daemon.run_agent = fake
        daemon._execute(agent, t, claimed)
        self.assertEqual(S.state(t["id"]), "failed")
        self.assertEqual([e["status"] for e in S.events(t["id"])], ["failed"])

    def test_agent_did_not_close_daemon_fails_it(self):
        S.create(task("20261221-190002-coo-01"))
        agent, t, claimed = take("20261221-190002-coo-01")
        daemon.run_agent = lambda *a, **k: 0
        daemon._execute(agent, t, claimed)
        self.assertEqual(S.state(t["id"]), "failed")
        self.assertIn("не закрыл", S.get(t["id"])["result"])
        self.assertEqual([e["status"] for e in S.events(t["id"])], ["failed"])

    def test_pm_gets_review_when_agent_closes_pm_task(self):
        S.create(task("20261221-190003-pm-x-01", frm="pm-x"))
        agent, t, claimed = take("20261221-190003-pm-x-01")

        def fake(agent, task_, claimed_, dry_run=False):
            S.close(task_["id"], "completed", "ok")
            return 0
        daemon.run_agent = fake
        daemon._execute(agent, t, claimed)
        reviews = [x for x in S.find(to="pm-x", status="pending") if x["from"] == "daemon"]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["payload"]["reviewed_task"], "20261221-190003-pm-x-01")

    def test_supersedes_cancels_waiting_tasks(self):
        S.create(task("20261221-190004-coo-01"))
        S.create(task("20261221-190004-coo-02", payload={"supersedes": "20261221-190004-coo-01"}))
        agent, t, claimed = take("20261221-190004-coo-02")

        def fake(agent, task_, claimed_, dry_run=False):
            S.close(task_["id"], "completed", "ok")
            return 0
        daemon.run_agent = fake
        daemon._execute(agent, t, claimed)
        self.assertEqual(S.state("20261221-190004-coo-01"), "cancelled")
        self.assertTrue((daemon.ANSWERS / "20261221-190004-coo-01.md").read_text(encoding="utf-8")
                        .startswith("ИТОГ: cancelled — заменена задачей 20261221-190004-coo-02"))

    def test_question_closed_by_answer_file(self):
        S.create(task("20261221-190005-coo-01", type="question"))
        agent, t, claimed = take("20261221-190005-coo-01")

        def fake(agent, task_, claimed_, dry_run=False):
            (daemon.ANSWERS / f"{task_['id']}.md").write_text("ответ", encoding="utf-8")
            return 0
        daemon.run_agent = fake
        daemon._execute(agent, t, claimed)
        self.assertEqual(S.state(t["id"]), "completed")

    def test_recover_orphans_and_answer_wins(self):
        S.create(task("20261221-190006-coo-01"))
        S.create(task("20261221-190006-coo-02"))
        S.claim("20261221-190006-coo-01")
        S.claim("20261221-190006-coo-02")
        (daemon.ANSWERS / "20261221-190006-coo-02.md").write_text("ИТОГ: completed\nсделано вне демона", encoding="utf-8")
        daemon.reload_registry()
        daemon.recover_orphans()
        self.assertEqual(S.state("20261221-190006-coo-01"), "pending")
        self.assertEqual(S.state("20261221-190006-coo-02"), "completed")

    def test_manual_prepare_then_owner_result(self):
        S.create(task("20261221-190007-coo-01"))
        reg = CO / "agents" / "coder.json"
        orig_reg = reg.read_text(encoding="utf-8")
        reg.write_text(json.dumps({**json.loads(orig_reg), "manual": True}), encoding="utf-8")
        try:
            agent, t, claimed = take("20261221-190007-coo-01")
            self.assertTrue(t.get("_prepare"))

            def fake(agent, task_, claimed_, dry_run=False):
                (daemon.ANSWERS / f"{task_['id']}.md").write_text("# План к задаче", encoding="utf-8")
                return 0
            daemon.run_agent = fake
            daemon._execute(agent, t, claimed)
            self.assertEqual(S.state(t["id"]), "manual")
            (daemon.ANSWERS / f"{t['id']}.md").write_text("ИТОГ: completed\nготово", encoding="utf-8")
            daemon.check_manual_tasks()
            self.assertEqual(S.state(t["id"]), "completed")
        finally:
            reg.write_text(orig_reg, encoding="utf-8")
            daemon.reload_registry()

    def test_refusal_is_blocked_not_journaled(self):
        S.create(task("20261221-190008-pm-x-01", frm="pm-x", to="coder"))
        daemon.reload_registry()
        daemon.MANAGES["pm-x"] = ("nobody",)               # coder — не в группе pm-x
        try:
            self.assertIsNone(daemon.handle(S.get("20261221-190008-pm-x-01")))
        finally:
            daemon.MANAGES["pm-x"] = ("coder",)
        self.assertEqual(S.state("20261221-190008-pm-x-01"), "blocked")
        self.assertEqual(S.events("20261221-190008-pm-x-01"), [])

    def test_prompts_use_tasks_tool_not_rename(self):
        S.create(task("20261221-190009-coo-01"))
        agent, t, claimed = take("20261221-190009-coo-01")
        text = daemon.agent_prompt("coder", t, claimed)
        self.assertIn("mcp__tasks__close", text)
        self.assertIn("mcp__tasks__block", text)
        self.assertNotIn("Переименуй файл", text)
        self.assertNotIn(".completed.json", text)
        self.assertNotIn("переименуй файл", text)
        self.assertIn("mcp__tasks__close", daemon.win_close_hint(t))
        self.assertNotIn(".json", daemon.prepare_prompt("coder", t, claimed).split("Файл задачи:")[1].split("\n")[0].replace(
            str(claimed), ""))
        self.assertIn(daemon.PROTOCOL.as_posix(), text)
        asker = {**t, "type": "question", "from": "asker"}
        with self.asker_setting():
            self.assertIn("mcp__tasks__close", daemon.question_prompt("coder", asker, claimed))
            self.assertNotIn("Переименуй", daemon.question_prompt("coder", asker, claimed))

    def asker_setting(self, conf=None):
        from unittest import mock
        real = daemon.setting
        conf = {"asker": {"per_hour": 2, "context": "ctx"}} if conf is None else conf
        return mock.patch.object(daemon, "setting", lambda p, d=None: conf if p == "question_agents" else real(p, d))

    def test_question_agent_only_by_company_setting(self):
        self.assertIsNone(daemon.question_agent("asker"))              # нет настройки — особой логики нет
        self.assertIsNone(daemon.question_agent("book"))
        with self.asker_setting():
            self.assertEqual(daemon.question_agent("asker")["context"], "ctx")
            self.assertIsNone(daemon.question_agent("other"))
            self.assertEqual(daemon.question_limit("asker"), 2)
        with self.asker_setting({"asker": {}, "bad": "x"}):
            self.assertEqual(daemon.question_limit("asker"), daemon.MAX_QUESTIONS_PER_HOUR)
            self.assertEqual(daemon.question_agent("bad"), {})
        with self.asker_setting("не словарь"):
            self.assertIsNone(daemon.question_agent("asker"))

    def test_question_agent_has_own_hourly_count(self):
        from datetime import datetime
        now = datetime.now().astimezone().isoformat()
        log = [{"ts": now, "from": "asker", "to": "coder"}] * 2
        orig = daemon.read_handoff_log
        daemon.read_handoff_log = lambda: log
        try:
            with self.asker_setting():
                self.assertIn("2", daemon.rate_limited(task("20261221-190020-asker-01", frm="asker")))
                self.assertIsNone(daemon.rate_limited(task("20261221-190020-coo-01", frm="coo")))
            self.assertIsNone(daemon.rate_limited(task("20261221-190020-asker-02", frm="asker")))   # нет настройки
        finally:
            daemon.read_handoff_log = orig

    def test_tracker_token_prefix_is_optional(self):
        from unittest import mock
        tokens = Path(_TMP.name) / "tracker-tokens.json"
        tokens.write_text(json.dumps({"coder": "abc123", "pm-x": ""}), encoding="utf-8")
        real = daemon.setting
        for prefix, want in ((None, "abc123"), ("abc", "abc123"), ("tcda_", None)):
            conf = {"url": "http://x/mcp", "tokens": str(tokens), **({"token_prefix": prefix} if prefix else {})}
            with mock.patch.object(daemon, "setting", lambda p, d=None, c=conf: c if p == "tracker" else real(p, d)):
                self.assertEqual(daemon.tracker_token("coder"), want, prefix)
                self.assertIsNone(daemon.tracker_token("pm-x"))
                self.assertIsNone(daemon.tracker_token("nobody"))

    def test_tasks_server_wired_to_one_task(self):
        s = daemon.tasks_server("20261221-190010-coo-01")
        self.assertEqual(s["type"], "stdio")
        self.assertEqual(s["args"][-2:], ["--task", "20261221-190010-coo-01"])
        self.assertEqual(s["env"]["ORCH_COMPANY"], str(CO.resolve()))
        path = daemon.mcp_config("coder", "20261221-190010-coo-01")
        servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
        self.assertIn("tasks", servers)

    def test_status_queue_counts_pending(self):
        S.create(task("20261221-190011-coo-01"))
        daemon.reload_registry()
        self.assertGreaterEqual(daemon.status_body()["queue"].get("coder", 0), 1)


class DryRunBuildsCommand(unittest.TestCase):
    def test_dry_run_adds_tasks_tools(self):
        S.create(task("20261221-190020-coo-01"))
        daemon.reload_registry()
        logged = []
        orig = daemon.log
        daemon.log = logged.append
        try:
            daemon.handle(S.get("20261221-190020-coo-01"), dry_run=True)
        finally:
            daemon.log = orig
        shown = "\n".join(logged)
        self.assertIn("[dry-run] взял бы 20261221-190020-coo-01 → coder", shown)
        self.assertIn("mcp__tasks__show mcp__tasks__close mcp__tasks__block", shown)
        self.assertIn("--mcp-config", shown)
        self.assertEqual(S.state("20261221-190020-coo-01"), "pending")     # dry-run ничего не меняет


if __name__ == "__main__":
    unittest.main()
