"""Тесты хранилища задач (orchestrator/taskstore.py), команды tasks и MCP-сервера tasks.

Запуск: python3 -m unittest discover -s tests   (или python3 -m pytest tests/, если он установлен)
"""
import io
import json
import os
import re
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
import taskstore  # noqa: E402
import tasks_mcp  # noqa: E402


def make_task(tid, to="coder", frm="coo", **kw):
    t = {"id": tid, "from": frm, "to": to, "type": "update", "created_at": "2026-12-21T18:00:00+02:00",
         "status": "pending", "instruction": "сделай", "payload": {"title": "проба"}}
    t.update(kw)
    return t


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.inbox = self.dir / "inbox"
        self.inbox.mkdir()
        self.warns = []
        self.store = taskstore.FileStore(self.inbox, self.dir / "log.jsonl", warn=self.warns.append)

    def tearDown(self):
        self._tmp.cleanup()

    def files(self, agent="coder"):
        return sorted(p.name for p in (self.inbox / agent).iterdir())


class Transitions(StoreCase):
    def test_happy_path(self):
        s = self.store
        s.create(make_task("20261221-180000-coo-01"))
        self.assertEqual(self.files(), ["20261221-180000-coo-01.json"])
        self.assertTrue(s.claim("20261221-180000-coo-01"))
        self.assertEqual(self.files(), ["20261221-180000-coo-01.processing.json"])
        self.assertEqual(s.get("20261221-180000-coo-01")["status"], "processing")
        s.close("20261221-180000-coo-01", "completed", "готово")
        self.assertEqual(self.files(), ["20261221-180000-coo-01.completed.json"])
        t = s.get("20261221-180000-coo-01")
        self.assertEqual((t["status"], t["result"]), ("completed", "готово"))
        # журнал: одна строка, формат прежний
        ev = s.events("20261221-180000-coo-01")
        self.assertEqual(len(ev), 1)
        self.assertEqual({k: ev[0][k] for k in ("from", "to", "task_id", "status")},
                         {"from": "coo", "to": "coder", "task_id": "20261221-180000-coo-01", "status": "completed"})

    def test_every_forbidden_transition_is_an_error(self):
        """Каждый переход вне таблицы — исключение, а не молчаливое исправление; файл не меняется."""
        s = self.store
        n = 0
        for src in taskstore.STATUSES:
            for dst in taskstore.STATUSES:
                if dst == src or dst in taskstore.TRANSITIONS[src]:
                    continue
                n += 1
                tid = f"20261221-1800{n:02d}-coo-01"
                s.create(make_task(tid))
                self._put_in_state(tid, src)
                if dst == "pending":
                    with self.assertRaises(taskstore.BadTransition):
                        s._transition(tid, dst)
                    self.assertEqual(s.state(tid), src)
                    continue
                with self.assertRaises(taskstore.BadTransition):
                    s._transition(tid, dst, recovery=True)
                self.assertEqual(s.state(tid), src, f"{src} → {dst} не должен менять файл")

    def _put_in_state(self, tid, status):
        s = self.store
        if status == "pending":
            return
        s.claim(tid)
        if status == "processing":
            return
        if status == "manual":
            s.set_manual(tid)
        else:
            s._transition(tid, status)

    def test_public_ops_enforce_the_table(self):
        s = self.store
        s.create(make_task("20261221-180001-coo-01"))
        with self.assertRaises(taskstore.BadTransition):      # pending → completed нельзя: сначала claim
            s.close("20261221-180001-coo-01", "completed", "x")
        with self.assertRaises(taskstore.BadTransition):
            s.set_manual("20261221-180001-coo-01")
        s.claim("20261221-180001-coo-01")
        s.close("20261221-180001-coo-01", "failed", "не вышло")
        for op in (lambda: s.close("20261221-180001-coo-01", "completed", "x"),
                   lambda: s.cancel("20261221-180001-coo-01", "поздно"),
                   lambda: s.recover("20261221-180001-coo-01"),
                   lambda: s.block("20261221-180001-coo-01", "поздно")):
            with self.assertRaises(taskstore.BadTransition):
                op()
        self.assertEqual(s.state("20261221-180001-coo-01"), "failed")
        with self.assertRaises(taskstore.NotFound):
            s.close("нет-такой-01", "completed", "x")

    def test_pending_and_manual_can_be_cancelled(self):
        s = self.store
        s.create(make_task("20261221-180002-coo-01"))
        s.create(make_task("20261221-180002-coo-02"))
        s.cancel("20261221-180002-coo-01", "заменена")
        s.claim("20261221-180002-coo-02")
        s.set_manual("20261221-180002-coo-02")
        self.assertEqual(s.state("20261221-180002-coo-02"), "manual")
        s.cancel("20261221-180002-coo-02", "снята владельцем")
        ev = s.events("20261221-180002-coo-02")
        self.assertEqual((ev[0]["status"], ev[0]["note"]), ("cancelled", "снята владельцем"))

    def test_manual_closed_by_owner_result(self):
        s = self.store
        s.create(make_task("20261221-180003-coo-01"))
        s.claim("20261221-180003-coo-01")
        s.set_manual("20261221-180003-coo-01")
        s.close("20261221-180003-coo-01", "completed", "сделано владельцем")
        self.assertEqual(s.state("20261221-180003-coo-01"), "completed")

    def test_block_with_access_request(self):
        s = self.store
        s.create(make_task("20261221-180004-coo-01"))
        s.claim("20261221-180004-coo-01")
        ar = {"repo": "web", "what": "правка", "why": "нужна"}
        s.block("20261221-180004-coo-01", "нужен доступ", ar)
        t = s.get("20261221-180004-coo-01")
        self.assertEqual((t["status"], t["result"], t["access_request"]), ("blocked", "нужен доступ", ar))

    def test_refusal_by_daemon_is_not_journaled(self):
        s = self.store
        s.create(make_task("20261221-180005-coo-01"))
        s.block("20261221-180005-coo-01", "тормоз", journal=False)      # pending → blocked
        self.assertEqual(s.state("20261221-180005-coo-01"), "blocked")
        self.assertEqual(s.events("20261221-180005-coo-01"), [])

    def test_other_task_files_are_not_touched(self):
        s = self.store
        for i in (1, 2):
            s.create(make_task(f"20261221-180006-coo-0{i}"))
        s.claim("20261221-180006-coo-01")
        s.close("20261221-180006-coo-01", "completed", "ok")
        self.assertEqual(s.state("20261221-180006-coo-02"), "pending")


class Claim(StoreCase):
    def test_claim_twice_in_one_process(self):
        s = self.store
        s.create(make_task("20261221-180010-coo-01"))
        self.assertTrue(s.claim("20261221-180010-coo-01"))
        self.assertFalse(s.claim("20261221-180010-coo-01"))
        self.assertFalse(s.claim("нет-такой-01"))

    def test_claim_from_many_processes_takes_exactly_one(self):
        s = self.store
        tid = "20261221-180011-coo-01"
        s.create(make_task(tid))
        go = self.dir / "go"
        script = self.dir / "claimer.py"
        script.write_text(
            "import sys, time\n"
            f"sys.path.insert(0, {str(ORCH)!r})\n"
            "import taskstore\n"
            f"s = taskstore.FileStore({str(self.inbox)!r}, {str(self.dir / 'log.jsonl')!r})\n"
            f"while not __import__('os').path.exists({str(go)!r}):\n"
            "    time.sleep(0.001)\n"
            f"print('WON' if s.claim({tid!r}) else 'LOST')\n", encoding="utf-8")
        procs = [subprocess.Popen([sys.executable, "-I", str(script)], stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
                 for _ in range(8)]
        go.touch()
        outs = [p.communicate(timeout=60)[0].strip() for p in procs]
        self.assertEqual(outs.count("WON"), 1, outs)
        self.assertEqual(outs.count("LOST"), 7, outs)
        self.assertEqual(s.state(tid), "processing")
        self.assertEqual(self.files(), [f"{tid}.processing.json"])


class Duplicates(StoreCase):
    def test_create_duplicate_in_any_state_or_folder(self):
        s = self.store
        tid = "20261221-180020-coo-01"
        s.create(make_task(tid))
        with self.assertRaises(taskstore.Duplicate):
            s.create(make_task(tid))
        with self.assertRaises(taskstore.Duplicate):                # тот же id, другой агент
            s.create(make_task(tid, to="web"))
        s.claim(tid)
        s.close(tid, "completed", "итог")
        with self.assertRaises(taskstore.Duplicate):                # закрытая задача не затирается
            s.create(make_task(tid, instruction="другое"))
        self.assertEqual(s.get(tid)["result"], "итог")
        self.assertEqual(s.get(tid)["instruction"], "сделай")

    def test_create_validates_fields(self):
        s = self.store
        for bad in ({"id": "20261221-180021-coo-01"},
                    make_task("20261221-180021-coo-02", status="processing"),
                    make_task("20261221-180021-coo-03", to="../evil"),
                    make_task("a b"),
                    make_task("20261221-180021-coo-04", payload="не объект")):
            with self.assertRaises(taskstore.InvalidTask):
                s.create(bad)
        self.assertEqual(s.find(), [])

    def test_intake_rejects_duplicate_file_and_keeps_closed_task(self):
        s = self.store
        tid = "20261221-180022-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        s.close(tid, "completed", "первый итог")
        # человек положил новый файл с тем же id
        newcomer = self.inbox / "coder" / f"{tid}.json"
        newcomer.write_text(json.dumps(make_task(tid, instruction="чужое")), encoding="utf-8")
        probs = s.intake(dry_run=True)
        self.assertEqual([(p.id, p.action) for p in probs], [(tid, "rejected")])
        self.assertTrue(newcomer.exists(), "dry-run не трогает файлы")
        probs = s.intake()
        self.assertEqual([p.action for p in probs], ["rejected"])
        self.assertIn("повторный id", probs[0].reason)
        self.assertFalse(newcomer.exists())
        self.assertIn(f"{tid}.json.rejected", self.files())
        self.assertEqual(s.get(tid)["result"], "первый итог")        # закрытая не затёрта
        self.assertEqual(s.get(tid)["instruction"], "сделай")
        self.assertEqual(s.find(status="pending"), [])
        self.assertEqual(s.intake(), [])                              # повторный проход — тихо

    def test_intake_accepts_good_file_rejects_bad_fields_waits_on_broken_json(self):
        s = self.store
        d = self.inbox / "coder"
        d.mkdir()
        (d / "20261221-180023-coo-01.json").write_text(json.dumps(make_task("20261221-180023-coo-01")), encoding="utf-8")
        (d / "20261221-180023-coo-02.json").write_text(json.dumps({"id": "20261221-180023-coo-02", "to": "coder"}), encoding="utf-8")
        (d / "20261221-180023-coo-03.json").write_text(json.dumps(make_task("другой-id-01")), encoding="utf-8")
        (d / "20261221-180023-coo-04.json").write_text(json.dumps(make_task("20261221-180023-coo-04", to="web")), encoding="utf-8")
        (d / "20261221-180023-coo-05.json").write_text("{не json", encoding="utf-8")
        (d / "20261221-180023-coo-06.json").write_text(json.dumps(make_task("20261221-180023-coo-06", status="new")), encoding="utf-8")
        got = {p.id: p.action for p in s.intake()}
        self.assertEqual(got, {"20261221-180023-coo-02": "rejected", "20261221-180023-coo-03": "rejected",
                               "20261221-180023-coo-04": "rejected", "20261221-180023-coo-05": "waiting"})
        self.assertTrue((d / "20261221-180023-coo-05.json").exists(), "битый JSON ждём — файл мог ещё писаться")
        # «new» вместо «pending» — прежняя терпимость демона: читается как pending
        ids = [t["id"] for t in s.find(status="pending")]
        self.assertIn("20261221-180023-coo-01", ids)
        self.assertIn("20261221-180023-coo-06", ids)
        self.assertEqual(s.get("20261221-180023-coo-06")["status"], "pending")

    def test_new_id_is_unique(self):
        s = self.store
        a = s.new_id("daemon")
        s.create(make_task(a, frm="daemon"))
        b = s.new_id("daemon")
        self.assertNotEqual(a, b)
        self.assertTrue(re.match(r"^\d{8}-\d{6}-daemon-\d\d$", b))


class Recovery(StoreCase):
    def test_orphaned_processing_returns_to_pending(self):
        s = self.store
        for i in (1, 2, 3):
            s.create(make_task(f"20261221-180030-coo-0{i}"))
        s.claim("20261221-180030-coo-01")
        s.claim("20261221-180030-coo-02")
        orphans = s.find(status="processing", ref=True)
        self.assertEqual([r.id for r in orphans], ["20261221-180030-coo-01", "20261221-180030-coo-02"])
        for r in orphans:
            s.recover(r.id)
        self.assertEqual([t["id"] for t in s.find(status="pending")],
                         [f"20261221-180030-coo-0{i}" for i in (1, 2, 3)])
        self.assertEqual(s.get("20261221-180030-coo-01")["status"], "pending")
        self.assertEqual(self.files(), [f"20261221-180030-coo-0{i}.json" for i in (1, 2, 3)])
        self.assertEqual(s.events("20261221-180030-coo-01"), [])       # восстановление в журнал не пишется
        self.assertTrue(s.claim("20261221-180030-coo-01"))             # и задачу можно взять снова

    def test_recover_only_from_processing(self):
        s = self.store
        s.create(make_task("20261221-180031-coo-01"))
        with self.assertRaises(taskstore.BadTransition):
            s.recover("20261221-180031-coo-01")                       # pending → pending
        s.claim("20261221-180031-coo-01")
        s.close("20261221-180031-coo-01", "completed", "x")
        with self.assertRaises(taskstore.BadTransition):
            s.recover("20261221-180031-coo-01")


class OldProtocol(StoreCase):
    """Агент (или машина со старым кодом) закрывает задачу переименованием файла — хранилище это видит."""

    def test_agent_renames_file_itself(self):
        s = self.store
        tid = "20261221-180040-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        p = s.path(tid)
        done = p.with_name(f"{tid}.completed.json")
        os.rename(p, done)
        self.assertEqual(s.state(tid), "completed")
        self.assertEqual(s.get(tid)["status"], "completed")
        self.assertEqual(s.observe_closed(tid), ("completed", True))      # журнал дописан один раз
        self.assertEqual(s.observe_closed(tid), ("completed", False))
        self.assertEqual(len(s.events(tid)), 1)

    def test_store_close_is_not_journaled_twice_by_observer(self):
        s = self.store
        tid = "20261221-180041-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        s.close(tid, "failed", "x")
        self.assertEqual(s.observe_closed(tid), ("failed", False))
        self.assertEqual(len(s.events(tid)), 1)

    def test_stray_copies_are_dropped(self):
        s = self.store
        tid = "20261221-180042-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        stray = s.path(tid).with_name(f"{tid}.completed.json")
        stray.write_text("{}", encoding="utf-8")
        self.assertEqual(s.state(tid), "processing")                      # processing главнее копии
        s.drop_stray(tid)
        self.assertFalse(stray.exists())
        self.assertEqual(s.state(tid), "processing")

    def test_broken_closed_file_is_reported(self):
        s = self.store
        tid = "20261221-180043-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        done = s.path(tid).with_name(f"{tid}.completed.json")
        os.rename(s.path(tid), done)
        done.write_text('{"id": "x" "result": "забыли запятую"}', encoding="utf-8")
        self.assertIn("не разбирается", s.check_readable(tid))
        with self.assertRaises(taskstore.Corrupt):
            s.get(tid)


class Queries(StoreCase):
    def test_find_filters(self):
        s = self.store
        s.create(make_task("20261221-180050-coo-01", to="coder"))
        s.create(make_task("20261221-180050-coo-02", to="web", frm="pm-x"))
        s.create(make_task("20261221-180051-coo-01", to="web", created_at="2026-12-22T10:00:00+02:00"))
        s.claim("20261221-180050-coo-02")
        self.assertEqual([t["id"] for t in s.find(to="web")], ["20261221-180050-coo-02", "20261221-180051-coo-01"])
        self.assertEqual([t["id"] for t in s.find(status="pending")], ["20261221-180050-coo-01", "20261221-180051-coo-01"])
        self.assertEqual([t["id"] for t in s.find(status=["processing", "manual"])], ["20261221-180050-coo-02"])
        self.assertEqual([t["id"] for t in s.find(from_="pm-x")], ["20261221-180050-coo-02"])
        self.assertEqual([t["id"] for t in s.find(since="2026-12-21T23:00:00+02:00")], ["20261221-180051-coo-01"])
        self.assertEqual([r.path.name for r in s.find(to="web", ref=True)],
                         ["20261221-180050-coo-02.processing.json", "20261221-180051-coo-01.json"])
        self.assertIsNone(s.get("нет-такой-01"))

    def test_id_prefix_does_not_match_other_ids(self):
        s = self.store
        s.create(make_task("20261221-180052-coo-01"))
        s.create(make_task("20261221-180052-coo-011"))
        self.assertEqual(s.get("20261221-180052-coo-01")["id"], "20261221-180052-coo-01")
        s.claim("20261221-180052-coo-01")
        self.assertEqual(s.state("20261221-180052-coo-011"), "pending")


class Bus(StoreCase):
    def test_link_and_receive(self):
        s = self.store
        bus = self.dir / "bus" / "inbox"
        (self.inbox / "winagent").mkdir()
        (self.inbox / "winagent" / "20261221-180060-coo-01.json").write_text("{}", encoding="utf-8")
        self.assertTrue(s.link_remote_inbox("winagent", bus / "winagent"))
        self.assertTrue((self.inbox / "winagent").is_symlink())
        self.assertTrue((bus / "winagent" / "20261221-180060-coo-01.json").exists())
        self.assertFalse(s.link_remote_inbox("winagent", bus / "winagent"))
        # Windows-агент спрашивает Mac-агента: файл приходит в шину и переезжает в обычный inbox
        (bus / "coder").mkdir()
        (bus / "coder" / "20261221-180061-win-01.json").write_text(
            json.dumps(make_task("20261221-180061-win-01", frm="win")), encoding="utf-8")
        s.create(make_task("20261221-180062-coo-01"))
        (bus / "coder" / "20261221-180062-coo-01.json").write_text(
            json.dumps(make_task("20261221-180062-coo-01")), encoding="utf-8")          # повторный id
        moved, refused = s.receive_from_bus(bus, ["coder"])
        self.assertEqual(moved, [("20261221-180061-win-01", "coder")])
        self.assertEqual([r[0] for r in refused], ["20261221-180062-coo-01"])
        self.assertEqual(s.state("20261221-180061-win-01"), "pending")
        self.assertTrue((bus / "coder" / "20261221-180062-coo-01.json.rejected").exists())


class Mcp(StoreCase):
    def test_scoped_server_serves_only_its_task(self):
        s = self.store
        mine, other = "20261221-180070-coo-01", "20261221-180070-coo-02"
        s.create(make_task(mine))
        s.create(make_task(other))
        s.claim(mine)
        s.claim(other)
        srv = tasks_mcp.Server(s, mine)
        init = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertIsNone(srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        names = [t["name"] for t in srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
        self.assertEqual(sorted(names), ["block", "close", "show"])

        def call(name, **args):
            r = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": args}})
            return r["result"]

        shown = call("show")
        self.assertNotIn("isError", shown)
        self.assertIn(mine, shown["content"][0]["text"])
        # чужой id в аргументах игнорируется: закрывается только своя задача
        call("close", id=other, status="completed", result="итог")
        self.assertEqual(s.state(mine), "completed")
        self.assertEqual(s.state(other), "processing")
        # повторное закрытие — ошибка инструмента, не исключение сервера
        again = call("close", status="failed", result="ещё раз")
        self.assertTrue(again["isError"])
        # чужие операции недоступны в сервере на одну задачу
        self.assertTrue(call("cancel", note="x")["isError"])
        self.assertTrue(call("create", task=make_task("20261221-180070-coo-03"))["isError"])
        self.assertTrue(call("close", status="cancelled", result="x")["isError"])

    def test_block_through_server(self):
        s = self.store
        tid = "20261221-180071-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        srv = tasks_mcp.Server(s, tid)
        r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "block", "arguments": {"reason": "нужно решение", "access_request": {"repo": "web", "what": "w", "why": "y"}}}})
        self.assertNotIn("isError", r["result"])
        t = s.get(tid)
        self.assertEqual((t["status"], t["result"], t["access_request"]["repo"]), ("blocked", "нужно решение", "web"))

    def test_general_server_has_all_operations(self):
        srv = tasks_mcp.Server(self.store)
        names = [t["name"] for t in srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]]
        self.assertEqual(sorted(names), ["block", "cancel", "close", "create", "list", "show"])
        r = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "create", "arguments": {"task": make_task("20261221-180072-coo-01")}}})
        self.assertNotIn("isError", r["result"])
        r = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list", "arguments": {"to": "coder"}}})
        self.assertIn("20261221-180072-coo-01", r["result"]["content"][0]["text"])
        self.assertEqual(srv.handle({"jsonrpc": "2.0", "id": 4, "method": "nope"})["error"]["code"], -32601)

    def test_serve_over_stdio_lines(self):
        s = self.store
        tid = "20261221-180073-coo-01"
        s.create(make_task(tid))
        s.claim(tid)
        lines = [json.dumps(m) for m in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "close", "arguments": {"status": "completed", "result": "ок"}}})]
        out = io.StringIO()
        tasks_mcp.serve(s, tid, stdin=io.StringIO("\n".join(lines) + "\n"), stdout=out)
        replies = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2])
        self.assertEqual(s.state(tid), "completed")


class Cli(unittest.TestCase):
    """Команда orchestrator/tasks и MCP-сервер как процессы — на временной компании."""

    KIND = "sqlite"      # хранилище, на котором идёт проверка (CliOnFiles — files)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.co = Path(self._tmp.name)
        (self.co / "shared" / "handoff" / "inbox").mkdir(parents=True)
        self._old_store = os.environ.get("ORCH_STORE")
        os.environ["ORCH_STORE"] = self.KIND          # и для самого теста (open_store), и для процессов ниже
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac"}

    def tearDown(self):
        if self._old_store is None:
            os.environ.pop("ORCH_STORE", None)
        else:
            os.environ["ORCH_STORE"] = self._old_store
        self._tmp.cleanup()

    def run_tasks(self, *args, stdin=None, ok=True):
        r = subprocess.run([sys.executable, "-I", str(ORCH / "tasks"), *args], env=self.env, input=stdin,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_create_show_list_close_cancel(self):
        r = self.run_tasks("create", "--to", "coder", "--from", "coo", "--type", "update", "--instruction", "сделай",
                           "--payload", '{"title": "т"}')
        tid = r.stdout.split()[1]
        self.assertTrue(re.match(r"^\d{8}-\d{6}-coo-\d\d$", tid), r.stdout)
        out = self.run_tasks("list", "--open").stdout
        self.assertIn(tid, out)
        shown = json.loads(self.run_tasks("show", tid).stdout)
        self.assertEqual(shown["task"]["status"], "pending")
        # claim делает демон; здесь — через хранилище в этом же процессе
        st = taskstore.open_store(root=self.co, machine="mac")
        self.assertTrue(st.claim(tid))
        self.run_tasks("close", tid, "completed", "--result", "готово")
        self.assertEqual(st.get(tid)["result"], "готово")
        self.assertNotIn(tid, self.run_tasks("list", "--open").stdout)
        bad = self.run_tasks("close", tid, "failed", "--result", "ещё", ok=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("не допускается", bad.stderr)
        # создание из JSON со стандартного ввода; повторный id — отказ
        task = make_task("20261221-180080-coo-01")
        self.run_tasks("create", "--file", "-", stdin=json.dumps(task))
        dup = self.run_tasks("create", "--file", "-", stdin=json.dumps(task), ok=False)
        self.assertNotEqual(dup.returncode, 0)
        self.assertIn("такой id уже есть", dup.stderr)
        self.run_tasks("cancel", "20261221-180080-coo-01", "--note", "не нужна")
        self.assertEqual(st.state("20261221-180080-coo-01"), "cancelled")

    def test_mcp_process_handshake_and_close(self):
        st = taskstore.open_store(root=self.co, machine="mac")
        tid = "20261221-180081-coo-01"
        st.create(make_task(tid))
        st.claim(tid)
        msgs = "\n".join(json.dumps(m) for m in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "close", "arguments": {"status": "completed", "result": "из MCP"}}})) + "\n"
        r = self.run_tasks("mcp", "--task", tid, stdin=msgs)
        replies = [json.loads(x) for x in r.stdout.splitlines()]
        self.assertEqual([x["id"] for x in replies], [1, 2, 3])
        self.assertEqual(st.get(tid)["result"], "из MCP")
        self.assertEqual(len(st.events(tid)), 1)       # журнал пишет сервер, демон повторно не пишет
        self.assertEqual(st.observe_closed(tid), ("completed", False))


class CliOnFiles(Cli):
    KIND = "files"


class CliImportBackup(unittest.TestCase):
    """tasks where / import / backup — процессами, на временной компании с файлами задач."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.co = Path(self._tmp.name)
        inbox = self.co / "shared" / "handoff" / "inbox"
        (inbox / "coder").mkdir(parents=True)
        self.files = taskstore.FileStore(inbox, self.co / "shared" / "handoff" / "log.jsonl")
        for i in (1, 2, 3):
            self.files.create(make_task(f"20261221-180090-coo-0{i}"))
        self.files.claim("20261221-180090-coo-01")
        self.files.close("20261221-180090-coo-01", "completed", "готово")
        self.env = {**os.environ, "ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "mac"}
        self.env.pop("ORCH_STORE", None)

    def tearDown(self):
        self._tmp.cleanup()

    def run_tasks(self, *args, ok=True):
        r = subprocess.run([sys.executable, "-I", str(ORCH / "tasks"), *args], env=self.env, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_existing_company_stays_on_files_until_imported_and_switched(self):
        self.assertTrue(self.run_tasks("where").stdout.startswith("files:"))
        dry = self.run_tasks("import", "--dry-run").stdout
        self.assertIn("перенёс бы задач: 3", dry)
        self.assertFalse((self.co / "orchestrator" / "tasks.db").exists())      # dry-run базы не создаёт
        out = self.run_tasks("import").stdout
        self.assertIn("перенесено задач: 3", out)
        self.assertIn("completed 1", out)
        self.assertIn("pending 2", out)
        self.assertIn("перенесено задач: 0", self.run_tasks("import").stdout)    # повтор ничего не дублирует
        self.assertTrue(self.run_tasks("where").stdout.startswith("sqlite:"))    # есть база — машина на sqlite
        self.assertTrue(list((self.co / "shared" / "handoff" / "inbox" / "coder").glob("*.completed.json")))  # файлы целы
        shown = json.loads(self.run_tasks("show", "20261221-180090-coo-01").stdout)
        self.assertEqual(shown["task"]["result"], "готово")
        self.assertEqual(len(shown["events"]), 1)

    def test_backup_keeps_last_n(self):
        self.run_tasks("import")
        out = self.co / "copies"
        for _ in range(3):
            self.run_tasks("backup", str(out), "--keep", "2")
        self.assertEqual(len(list(out.glob("tasks-*.db"))), 2)

    def test_backup_on_files_machine_is_an_error(self):
        r = self.run_tasks("backup", str(self.co / "copies"), ok=False)
        self.assertNotEqual(r.returncode, 0)


class NoDirectTaskFileAccess(unittest.TestCase):
    """Вне taskstore.py не должно остаться glob/rename файлов задач: хранилище — единственное место,
    которое знает, где они лежат."""

    SUFFIX = re.compile(r"\.(processing|completed|failed|blocked|cancelled|manual)\.json")
    INBOX_WALK = re.compile(r"(INBOX|inbox)\w*\s*(/\s*[^)]*?)?\)?\.(glob|rglob|iterdir|scandir|listdir)\(|"
                            r"glob\([^)]*inbox|shared/handoff/inbox|\"inbox\"")
    RENAME = re.compile(r"\bos\.(rename|replace)\(|\.rename\(|shutil\.move\(")
    # допустимые исключения: атомарная запись служебных файлов, не задач (локальная сводка демона,
    # настройки ntfy, сообщения Пульта и их отметка, отметки занятых окон)
    ALLOWED_RENAME = ("LOCAL_STATUS", "os.replace(tmp, CONFIG)", "os.replace(tmp, DIR / f\"{mid}.json\")",
                      "os.replace(tmp, STATE)", "os.replace(tmp, path)",
                      "rename-ok:")      # backups.py: файлы копий базы и файл машины, не задачи

    def sources(self):
        for p in sorted(ORCH.rglob("*")):
            if (p.is_file() and p.name != "taskstore.py" and "__pycache__" not in p.parts
                    and p.suffix not in (".pyc", ".md", ".ps1", ".swift", ".png", ".icns")):
                try:
                    yield p, p.read_text(encoding="utf-8").splitlines()
                except (UnicodeDecodeError, OSError):
                    continue

    def test_no_task_file_names_outside_taskstore(self):
        bad = [f"{p.relative_to(ROOT)}:{i}: {l.strip()}" for p, lines in self.sources()
               for i, l in enumerate(lines, 1) if self.SUFFIX.search(l)]
        self.assertEqual(bad, [], "имена файлов задач знает только taskstore.py")

    def test_no_inbox_walking_outside_taskstore(self):
        bad = []
        for p, lines in self.sources():
            for i, l in enumerate(lines, 1):
                if l.lstrip().startswith("#"):
                    continue
                if re.search(r"(INBOX|inbox)[^\n]*\.(glob|rglob|iterdir|scandir)\(", l) or \
                        re.search(r"\.glob\([^)]*(tid|sid|\{id\})", l):
                    bad.append(f"{p.relative_to(ROOT)}:{i}: {l.strip()}")
        self.assertEqual(bad, [])

    def test_no_rename_of_task_files_outside_taskstore(self):
        bad = []
        for p, lines in self.sources():
            for i, l in enumerate(lines, 1):
                if self.RENAME.search(l) and not any(a in l for a in self.ALLOWED_RENAME):
                    bad.append(f"{p.relative_to(ROOT)}:{i}: {l.strip()}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
