"""Те же сценарии демона (tests/test_daemon_flow.py), но на хранилище sqlite.

Демон выбирает хранилище при импорте, поэтому поток гоняется отдельным процессом с TEST_STORE=sqlite.
Запуск: python3 -m unittest discover -s tests
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT =Path(__file__).resolve().parent.parent


class DaemonFlowOnSqlite(unittest.TestCase):
    def test_flow_suite_passes_on_sqlite(self):
        r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_daemon_flow"], cwd=ROOT,
                           env={**os.environ, "TEST_STORE": "sqlite"}, capture_output=True, text=True,
                           encoding="utf-8", timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        self.assertIn("OK", r.stderr)


if __name__ == "__main__":
    unittest.main()
