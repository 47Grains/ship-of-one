"""orchestrator/security-review: пакет на корневом коммите, ветка без существующей upstream, чистка при ошибке.

Скрипт запускается подпроцессом на временной компании и временном репозитории.
Запуск: python3 -m unittest tests.test_security_review
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

SCRIPT = Path(__file__).resolve().parent.parent / "orchestrator" / "security-review"
GIT_ENV = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
           "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com"}


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                       env=dict(os.environ, **GIT_ENV))
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class SecurityReview(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sho-secrev-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.co = self.tmp / "company"
        sec_repo = self.tmp / "repo-security"
        for d in (self.co / "agents", self.co / "shared" / "handoff" / "inbox" / "security", sec_repo):
            d.mkdir(parents=True)
        (self.co / "agents" / "security.json").write_text(
            json.dumps({"name": "security", "repo": str(sec_repo), "sees": []}), encoding="utf-8")
        self.repo = self.tmp / "work"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "root")

    def run_script(self, *args):
        env = dict(os.environ, ORCH_COMPANY=str(self.co), ORCH_STORE="files", ORCH_LANG="en", PYTHONUTF8="1")
        return subprocess.run([sys.executable, "-I", str(SCRIPT), str(self.repo), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env)

    def packages(self):
        d = self.co / "shared" / "handoff" / "review"
        return sorted(d.iterdir()) if d.exists() else []

    def test_root_commit_makes_package(self):
        r = self.run_script("--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        pkg, = self.packages()
        self.assertIn("a.txt", (pkg / "changes.patch").read_text(encoding="utf-8"))
        self.assertIn("a.txt", (pkg / "files.txt").read_text(encoding="utf-8"))

    def test_root_commit_with_following_commits_keeps_whole_history(self):
        (self.repo / "b.txt").write_text("two\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "second")
        r = self.run_script("--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        pkg, = self.packages()
        patch = (pkg / "changes.patch").read_text(encoding="utf-8")
        files = (pkg / "files.txt").read_text(encoding="utf-8")
        self.assertIn("a.txt", patch)
        self.assertIn("b.txt", patch)
        self.assertIn("a.txt", files)
        self.assertIn("b.txt", files)

    def test_branch_with_missing_upstream_does_not_break(self):
        git(self.repo, "config", "branch.main.remote", "origin")
        git(self.repo, "config", "branch.main.merge", "refs/heads/main")
        r = self.run_script("--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.packages()), 1)

    def test_error_leaves_no_empty_package_folder(self):
        import importlib.machinery
        import importlib.util
        old = os.environ.get("ORCH_COMPANY")
        os.environ["ORCH_COMPANY"] = str(self.co)
        try:
            loader = importlib.machinery.SourceFileLoader("security_review_script", str(SCRIPT))
            spec = importlib.util.spec_from_loader("security_review_script", loader)
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
        finally:
            if old is None:
                os.environ.pop("ORCH_COMPANY")
            else:
                os.environ["ORCH_COMPANY"] = old

        class Broken:
            def create(self, task):
                raise mod.taskstore.TaskError("не создалась")

        self.addCleanup(setattr, mod.taskstore, "open_store", mod.taskstore.open_store)   # модуль общий для всех тестов
        mod.taskstore.open_store = lambda *a, **k: Broken()      # ошибка уже после того, как пакет записан
        argv, sys.argv = sys.argv, ["security-review", str(self.repo), "--force"]
        try:
            with self.assertRaises(SystemExit) as cm:
                mod.main()
        finally:
            sys.argv = argv
        self.assertNotEqual(cm.exception.code, 0)
        self.assertEqual(self.packages(), [])


if __name__ == "__main__":
    unittest.main()
