"""Автообновление демона на Windows: перезапуск при смене кода фреймворка после git pull.

Код (orchestrator/*, кроме *.md) → перезапуск; только документация → нет; pull без новых коммитов → нет.
Запуск: python3 -m unittest tests.test_code_update  (без python3 в PATH — sys.executable, пути через pathlib)
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "orchestrator"))
import codesync as daemon  # noqa: E402  (pull_repo не зависит от компании)


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class CodeUpdate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name)
        self.up, self.clone = t / "up", t / "clone"
        self.up.mkdir()
        git(self.up, "init", "-q", "-b", "main")
        self.commit({"orchestrator/daemon.py": "a\n", "docs/protocol.md": "p\n"})
        subprocess.run(["git", "clone", "-q", str(self.up), str(self.clone)], check=True, capture_output=True)

    def tearDown(self):
        self._tmp.cleanup()

    def commit(self, files):
        for rel, text in files.items():
            f = self.up / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        git(self.up, "add", "-A")
        git(self.up, "commit", "-q", "-m", "c")

    def test_py_change_restarts(self):
        self.commit({"orchestrator/i18n.py": "x\n", "docs/protocol.md": "q\n"})
        old, new, restart = daemon.pull_repo(self.clone, code=True)
        self.assertTrue(restart)
        self.assertNotEqual(old, new)

    def test_locale_and_script_restart(self):
        self.commit({"orchestrator/locales/ru.json": "{}\n"})
        self.assertTrue(daemon.pull_repo(self.clone, code=True)[2])
        self.commit({"orchestrator/msg": "#!/bin/sh\n"})
        self.assertTrue(daemon.pull_repo(self.clone, code=True)[2])

    def test_docs_only_no_restart(self):
        self.commit({"docs/protocol.md": "q\n", "orchestrator/README.md": "r\n", "README.md": "s\n"})
        old, new, restart = daemon.pull_repo(self.clone, code=True)
        self.assertNotEqual(old, new)
        self.assertFalse(restart)

    def test_no_new_commits_no_restart(self):
        old, new, restart = daemon.pull_repo(self.clone, code=True)
        self.assertEqual(old, new)
        self.assertFalse(restart)

    def test_registry_repo_never_restarts(self):
        self.commit({"orchestrator/daemon.py": "b\n"})
        self.assertFalse(daemon.pull_repo(self.clone, code=False)[2])

    def test_not_a_repo(self):
        self.assertEqual(daemon.pull_repo(Path(self._tmp.name) / "nope", code=True), ("", "", False))


if __name__ == "__main__":
    unittest.main()
