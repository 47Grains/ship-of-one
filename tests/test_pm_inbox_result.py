"""Итог закрытой задачи в pm-inbox-hook берётся из хранилища машины (sqlite или files), шина — файлы.

Хук грузится отдельным процессом: компания и машина выбираются через окружение, как у демона.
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
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import taskstore  # noqa: E402

PROBE = """
import sys, json
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
spec = importlib.util.spec_from_loader("pmhook", SourceFileLoader("pmhook", sys.argv[1]))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
root, bus = Path(sys.argv[2]), Path(sys.argv[3])
print(json.dumps(m.task_result(root, bus, {"task_id": sys.argv[4], "to": "coder"})))
"""


class TaskResult(unittest.TestCase):
    def run_kind(self, kind, on_bus=False):
        with tempfile.TemporaryDirectory() as d:
            root, bus = Path(d) / "co", Path(d) / "co-bus"
            (root / "agents").mkdir(parents=True)
            (root / "sho1").mkdir()
            (root / "shared" / "handoff" / "inbox" / "coder").mkdir(parents=True)
            (bus / "inbox" / "coder").mkdir(parents=True)
            env = {**os.environ, "ORCH_COMPANY": str(root), "ORCH_BUS": str(bus), "ORCH_STORE": kind,
                   "ORCH_MACHINE": "mac"}
            task = {"id": "20261221-100000-coo-01", "from": "coo", "to": "coder", "type": "update",
                    "created_at": "2026-12-21T10:00:00+02:00", "status": "pending", "instruction": "x", "payload": {}}
            st = taskstore.bus_store(root, bus) if on_bus else taskstore.open_store(root, "mac", bus, kind=kind)
            try:
                st.create(task)
                self.assertTrue(st.claim(task["id"]))
                st.close(task["id"], "completed", result="итог-6")
            finally:
                if hasattr(st, "close_db"):
                    st.close_db()          # Windows: открытую базу не удалить вместе с временной папкой
            r = subprocess.run([sys.executable, "-c", PROBE, str(ORCH / "pm-inbox-hook"), str(root), str(bus),
                                task["id"]], env=env, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            return json.loads(r.stdout.strip().splitlines()[-1])

    def test_sqlite(self):
        self.assertEqual(self.run_kind("sqlite"), "итог-6")

    def test_files(self):
        self.assertEqual(self.run_kind("files"), "итог-6")

    def test_bus_files_on_sqlite_machine(self):
        self.assertEqual(self.run_kind("sqlite", on_bus=True), "итог-6")


if __name__ == "__main__":
    unittest.main()
