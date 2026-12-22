"""orchestrator/release: выпуск публичной версии — один коммит-снимок, отказ при находках, --dry-run ничего не меняет.

Источник и «публичный» репозиторий — временные git-репозитории; настоящий репозиторий и сеть не трогаются.
Опасные строки (имя пользователя, почта, номер трекера) собираются из частей, чтобы тест сам не попадал под проверки.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  защита от настоящих команд служб — первым

SCRIPT = Path(__file__).resolve().parent.parent / "orchestrator" / "release"
GIT_ENV = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
           "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com"}
SECRET_WORD = "Zebrafish" + "Corp"
NUM = "NUM" + "-1"
EMAIL = "real.person" + "@" + "gmail.com"
HOME_PATH = "/Users/" + "realname" + "/project"
AUTHOR = "Pub Author <pub@example.invalid>"


def load():
    loader = importlib.machinery.SourceFileLoader("release_script", str(SCRIPT))
    spec = importlib.util.spec_from_loader("release_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def git(cwd, *args):
    env = dict(os.environ, **GIT_ENV)
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class Release(unittest.TestCase):
    def setUp(self):
        self.rel = load()
        self.tmp = Path(tempfile.mkdtemp(prefix="sho-rel-test-"))
        self.addCleanup(__import__("shutil").rmtree, str(self.tmp), True)
        self.src = self.tmp / "src"
        self.pub = self.tmp / "pub"
        for d in (self.src, self.pub):
            d.mkdir()
            git(d, "init", "-q", "-b", "main")
        self.commit_src({"README.md": "hello\n", "code/a.py": "print('a')\n"})
        self.deny = self.tmp / "deny.txt"
        self.deny.write_text(f"# слова\n{SECRET_WORD}\n", encoding="utf-8")

    def commit_src(self, files, remove=()):
        for name, text in files.items():
            p = self.src / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        for name in remove:
            (self.src / name).unlink()
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "internal history " + NUM)

    def run_release(self, *extra, version="0.1.0-beta", message="first", deny=True):
        argv = ["--source", str(self.src), "--to", str(self.pub), "--version", version, "--message", message,
                "--author", AUTHOR]
        if deny:
            argv += ["--denylist", str(self.deny)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.rel.main(argv + list(extra))
        return code, out.getvalue(), err.getvalue()

    def pub_commits(self):
        r = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=str(self.pub), capture_output=True, text=True, encoding="utf-8")
        return int(r.stdout.strip()) if r.returncode == 0 else 0

    def assert_refused(self, needle):
        code, out, err = self.run_release()
        self.assertEqual(code, 1, out + err)
        self.assertIn(needle, err)
        self.assertEqual(self.pub_commits(), 0)
        self.assertEqual([p.name for p in self.pub.iterdir()], [".git"])

    def test_release_makes_one_commit_with_author_and_tag(self):
        code, out, err = self.run_release()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.pub_commits(), 1)
        self.assertEqual(git(self.pub, "log", "-1", "--format=%an <%ae>|%cn|%s"),
                         "Pub Author <pub@example.invalid>|Pub Author|Ship of One 0.1.0-beta: first")
        self.assertEqual(git(self.pub, "tag", "-l"), "v0.1.0-beta")
        self.assertEqual((self.pub / "code" / "a.py").read_text(encoding="utf-8"), "print('a')\n")
        self.assertEqual(git(self.pub, "fsck"), "")                      # .git цел
        self.assertIn("git -C", out)
        self.assertIn("push origin main v0.1.0-beta", out)               # печатает команду, сам не пушит
        self.assertEqual(git(self.pub, "remote"), "")

    def test_history_of_source_does_not_leak(self):
        self.run_release()
        self.assertNotIn(NUM, git(self.pub, "log", "--format=%B"))

    def test_second_release_without_changes_is_nothing(self):
        self.run_release()
        code, out, err = self.run_release(version="0.1.1")
        self.assertEqual(code, 0)
        self.assertIn(self.rel.t("rel.nothing"), out)
        self.assertEqual(self.pub_commits(), 1)
        self.assertEqual(git(self.pub, "tag", "-l"), "v0.1.0-beta")

    def test_release_with_changes_is_second_commit_and_removes_deleted_files(self):
        self.run_release()
        self.commit_src({"new.txt": "x\n"}, remove=["code/a.py"])
        code, out, err = self.run_release(version="0.2.0")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.pub_commits(), 2)
        self.assertTrue((self.pub / "new.txt").exists())
        self.assertFalse((self.pub / "code" / "a.py").exists())

    def test_existing_tag_is_refused(self):
        self.run_release()
        self.commit_src({"new.txt": "x\n"})
        code, out, err = self.run_release()
        self.assertEqual(code, 1)
        self.assertEqual(self.pub_commits(), 1)

    def test_dry_run_changes_nothing(self):
        code, out, err = self.run_release("--dry-run")
        self.assertEqual(code, 0, out + err)
        self.assertIn("--dry-run", out)
        self.assertEqual(self.pub_commits(), 0)
        self.assertEqual(git(self.pub, "tag", "-l"), "")
        self.assertEqual([p.name for p in self.pub.iterdir()], [".git"])
        self.assertEqual(git(self.pub, "status", "--porcelain"), "")

    def test_denylist_word_in_content_case_insensitive(self):
        self.commit_src({"docs.md": f"about {SECRET_WORD.upper()} here\n"})
        self.assert_refused("docs.md:1")

    def test_denylist_word_in_file_name(self):
        self.commit_src({f"{SECRET_WORD}.txt": "x\n"})
        self.assert_refused(SECRET_WORD)

    def test_user_path_refused_but_example_allowed(self):
        self.commit_src({"ok.md": "see /Users/you/project and C:\\Users\\<name>\\x\n"})
        code, out, err = self.run_release("--dry-run")
        self.assertEqual(code, 0, err)
        self.commit_src({"bad.md": f"path {HOME_PATH}\n"})
        self.assert_refused("bad.md:1")

    def test_windows_user_path_refused(self):
        self.commit_src({"bad.md": "path C:\\Users\\" + "realname" + "\\x\n"})
        self.assert_refused("bad.md:1")

    def test_email_refused_but_noreply_and_example_allowed(self):
        self.commit_src({"ok.md": "a@example.com, noreply@anything.org, x@y.invalid\n"})
        self.assertEqual(self.run_release("--dry-run")[0], 0)
        self.commit_src({"bad.md": f"write {EMAIL}\n"})
        self.assert_refused("bad.md:1")

    def test_tracker_number_refused(self):
        self.commit_src({"code/b.py": f"# fixed ({NUM}8)\n"})
        self.assert_refused("code/b.py:1")

    def test_task_id_refused_outside_tests_fake_allowed_in_tests(self):
        self.rel.real_task_ids = lambda: {"20260101-000000-pm-01"}
        self.commit_src({"tests/t.py": 'X = "20261222-120000-coo-01"\n'})
        self.assertEqual(self.run_release("--dry-run")[0], 0)
        self.commit_src({"code/c.py": "# 20261222-120000-coo-01\n"})
        self.assert_refused("code/c.py:1")

    def test_real_task_id_refused_even_in_tests(self):
        self.rel.real_task_ids = lambda: {"20260101-000000-pm-01"}
        self.commit_src({"tests/t.py": 'X = "20260101-000000-pm-01"\n'})
        self.assert_refused("tests/t.py:1")

    def test_no_denylist_is_refused_for_real_release_but_warns_in_dry_run(self):
        missing = str(self.tmp / "none.txt")
        code, out, err = self.run_release("--denylist", missing, deny=False)
        self.assertEqual(code, 1)
        self.assertEqual(self.pub_commits(), 0)
        code, out, err = self.run_release("--denylist", missing, "--dry-run", deny=False)
        self.assertEqual(code, 0, err)
        self.assertIn(self.rel.t("rel.warning", text=self.rel.t("rel.warn_no_denylist", path=missing)), err)

    def test_framework_checks_failure_refuses(self):
        (self.src / "orchestrator").mkdir()
        script = self.src / "orchestrator" / "check-separation"
        script.write_text("import sys\nprint('bad')\nsys.exit(1)\n", encoding="utf-8")
        self.assert_refused("check-separation")

    def test_release_exclude(self):
        self.commit_src({"orchestrator/release-exclude": "internal/\n*.secret\n",
                         "internal/x.txt": "x\n", "k.secret": "s\n"})
        code, out, err = self.run_release()
        self.assertEqual(code, 0, out + err)
        self.assertFalse((self.pub / "internal").exists())
        self.assertFalse((self.pub / "k.secret").exists())
        self.assertTrue((self.pub / "README.md").exists())

    def test_dirty_clone_and_same_repo_are_refused(self):
        (self.pub / "stray.txt").write_text("x", encoding="utf-8")
        code, out, err = self.run_release()
        self.assertEqual(code, 1)
        self.assertTrue((self.pub / "stray.txt").exists())
        (self.pub / "stray.txt").unlink()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.rel.main(["--source", str(self.src), "--to", str(self.src), "--version", "1.0.0",
                                  "--message", "m", "--denylist", str(self.deny)])
        self.assertEqual(code, 1)

    def test_bad_version(self):
        code, out, err = self.run_release(version="v1")
        self.assertEqual(code, 1)


class Scan(unittest.TestCase):
    def test_public_url_is_not_a_company_word(self):
        rel = load()
        rx = rel.read_denylist(_write_tmp("47 ?Grains\n"))
        tmp = Path(tempfile.mkdtemp(prefix="sho-scan-"))
        self.addCleanup(__import__("shutil").rmtree, str(tmp), True)
        word = "47" + "Grains"
        (tmp / "README.md").write_text(f"https://github.com/{word}/ship-of-one\n", encoding="utf-8")
        (tmp / "x.md").write_text(f"{word} owns it\n", encoding="utf-8")
        hits = rel.scan(tmp, ["README.md", "x.md"], rx)
        self.assertEqual(len(hits), 1)
        self.assertIn("x.md", hits[0])


def _write_tmp(text):
    fd, name = tempfile.mkstemp(prefix="sho-deny-", suffix=".txt")
    os.close(fd)
    p = Path(name)
    p.write_text(text, encoding="utf-8")
    return p


if __name__ == "__main__":
    unittest.main()
