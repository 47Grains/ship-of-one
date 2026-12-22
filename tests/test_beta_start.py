"""Запуск с нуля: init → agent new на своём git-проекте → задача → один проход демона с подменой claude → doctor.

Всё во временных папках; HOME, APPDATA и настройки машины подменены (tests/_isolate.py), живая компания не затронута.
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
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid"]

FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, subprocess, sys
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)")
    sys.exit(0)
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"cwd": os.getcwd(), "args": sys.argv[1:]}, ensure_ascii=False) + "\\n")
tid = os.environ.get("ORCH_TASK")
if tid:
    subprocess.run([sys.executable, %(tasks)r, "close", tid, "completed", "--result", "готово (подмена claude)"],
                   check=True)
print(json.dumps({"result": "ok"}))
"""


def make_git_project(path, files=None):
    path.mkdir(parents=True, exist_ok=True)
    for name, text in (files or {"app.py": "print(1)\n"}).items():
        (path / name).write_text(text, encoding="utf-8")
    subprocess.run([*GIT, "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run([*GIT, "add", "-A"], cwd=path, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "init"], cwd=path, check=True)


def snapshot(base, skip=()):
    out = []
    for p in sorted(Path(base).rglob("*")):
        rel = p.relative_to(base).as_posix()
        if any(rel == s or rel.startswith(s + "/") for s in skip):
            continue
        out.append((rel, p.stat().st_size if p.is_file() else 0, p.stat().st_mtime_ns if p.is_file() else 0))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.work = self.t / "work"
        self.co = self.work / "acme"
        _isolate.clear_machine_config()
        self.env = {**os.environ}
        for k in [k for k in self.env if k.startswith("ORCH_")]:
            del self.env[k]
        # сценарий Mac: на Windows без этого машина — windows, и задачи/шина уходят в company-bus рядом с компанией
        self.env["ORCH_MACHINE"] = "mac"

    def tearDown(self):
        _isolate.clear_machine_config()
        self._tmp.cleanup()

    def run_py(self, script, *args, env=None, cwd=None):
        return subprocess.run([sys.executable, str(ORCH / script), *map(str, args)], env={**self.env, **(env or {})},
                              capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=cwd)

    def init(self, *extra, folder=None):
        return self.run_py("init", folder or self.co, "--name", "Acme", *extra)


class Init(Base):
    def test_creates_company_repos_task_and_machine_setting(self):
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for rel in ("CLAUDE.md", "sho1/company.json", "agents/dev.json", "agents/docs.json", "agents/qa.json"):
            self.assertTrue((self.co / rel).is_file(), rel)
        self.assertIn("Acme", (self.co / "CLAUDE.md").read_text(encoding="utf-8"))
        settings = json.loads((self.co / "sho1" / "company.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["name"], "Acme")
        self.assertNotIn("linear", settings)
        self.assertNotIn("tracker", settings)
        # учебные репозитории рядом: git, один коммит, хук
        for name in ("practice-app", "practice-docs", "practice-qa"):
            repo = self.work / name
            log = subprocess.run(["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True,
                                 encoding="utf-8").stdout
            self.assertEqual(len(log.strip().splitlines()), 1, name)
            self.assertIn("company-security-pre-push", (repo / ".git" / "hooks" / "pre-push").read_text(encoding="utf-8"))
        # в реестре — пути на эти репозитории; в CLAUDE.md — таблица агентов с ними же
        dev = json.loads((self.co / "agents" / "dev.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(dev["repo"]), self.work / "practice-app")
        self.assertIn(f"`dev` | practice-app | `{(self.work / 'practice-app').as_posix()}`",
                      (self.co / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertNotIn("{{", (self.co / "CLAUDE.md").read_text(encoding="utf-8"))
        # настройки машины: root прописан
        cfg = json.loads(_isolate.machine_config_path().read_text(encoding="utf-8"))
        self.assertEqual(Path(cfg["root"]), self.co)
        # пробная задача — в очереди dev; шины рядом не появилось
        r = self.run_py("tasks", "list", "--to", "dev", "--status", "pending", "--json")
        self.assertEqual([x["id"] for x in json.loads(r.stdout)], ["practice-01"], r.stdout + r.stderr)
        self.assertFalse((self.work / "company-bus").exists())
        # реестр в порядке
        r = self.run_py("agent", "check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_second_run_changes_nothing(self):
        self.assertEqual(self.init().returncode, 0)
        skip = (".git", "orchestrator", "shared")
        before = snapshot(self.work, skip=tuple(f"acme/{s}" for s in skip) + tuple(
            f"{p}/.git" for p in ("practice-app", "practice-docs", "practice-qa")))
        cfg_before = _isolate.machine_config_path().read_text(encoding="utf-8")
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(snapshot(self.work, skip=tuple(f"acme/{s}" for s in skip) + tuple(
            f"{p}/.git" for p in ("practice-app", "practice-docs", "practice-qa"))), before)
        self.assertEqual(_isolate.machine_config_path().read_text(encoding="utf-8"), cfg_before)
        self.assertIn("уже есть", r.stdout)
        tasks = json.loads(self.run_py("tasks", "list", "--to", "dev", "--json").stdout)
        self.assertEqual(len(tasks), 1)

    def test_existing_edits_are_never_overwritten(self):
        self.assertEqual(self.init().returncode, 0)
        (self.co / "CLAUDE.md").write_text("моё\n", encoding="utf-8")
        (self.work / "practice-app" / "greet.py").write_text("# изменено\n", encoding="utf-8")
        self.assertEqual(self.init().returncode, 0)
        self.assertEqual((self.co / "CLAUDE.md").read_text(encoding="utf-8"), "моё\n")
        self.assertEqual((self.work / "practice-app" / "greet.py").read_text(encoding="utf-8"), "# изменено\n")

    def test_refuses_foreign_or_nonempty_folder_and_creates_nothing(self):
        (self.co / "agents").mkdir(parents=True)
        (self.co / "agents" / "x.json").write_text("{}", encoding="utf-8")
        before = snapshot(self.t)
        r = self.init()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("чужая компания", r.stderr)
        self.assertEqual(snapshot(self.t), before)
        other = self.work / "stuff"
        other.mkdir()
        (other / "a.txt").write_text("a", encoding="utf-8")
        r = self.init(folder=other)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не пуста", r.stderr)
        self.assertFalse(_isolate.machine_config_path().exists())

    def test_refuses_when_practice_folder_taken_by_non_repo(self):
        (self.work / "practice-app").mkdir(parents=True)
        (self.work / "practice-app" / "mine.txt").write_text("x", encoding="utf-8")
        r = self.init()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не git-репозиторий", r.stderr)
        self.assertFalse(self.co.exists())

    def test_other_company_in_machine_settings_is_kept(self):
        _isolate.write_machine_config(root=str(self.t / "other"), store="sqlite")
        before = _isolate.machine_config_path().read_text(encoding="utf-8")
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(_isolate.machine_config_path().read_text(encoding="utf-8"), before)
        self.assertIn("уже другая компания", r.stdout)
        self.assertIn("ORCH_COMPANY=", r.stdout)

    def test_machine_settings_other_keys_kept_and_root_added(self):
        _isolate.write_machine_config(offsite="/x")
        self.assertEqual(self.init().returncode, 0)
        cfg = json.loads(_isolate.machine_config_path().read_text(encoding="utf-8"))
        self.assertEqual(cfg["offsite"], "/x")
        self.assertEqual(Path(cfg["root"]), self.co)

    def test_broken_machine_file_is_not_overwritten(self):
        p = _isolate.machine_config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{сломан", encoding="utf-8")
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.read_text(encoding="utf-8"), "{сломан")
        self.assertIn("не читается", r.stdout)


class ConnectProject(Base):
    def new_agent(self, repo, name="myproj", env=None, *extra):
        return self.run_py("agent", "new", name, "--role", "Разработчик", "--project", "Мой проект", "--repo", repo,
                           "--build-tools", "Bash(python3:*)", *extra, env=env)

    def test_works_on_bare_company_without_claude_md_and_table(self):
        proj = self.t / "myproj"
        make_git_project(proj)
        env = {"ORCH_COMPANY": str(self.co)}
        self.co.mkdir(parents=True)
        r = self.new_agent(str(proj), env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = (self.co / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("| Агент | Проект |", text)
        self.assertIn("| `myproj` |", text)
        # второй агент — строка в ту же таблицу
        proj2 = self.t / "second"
        make_git_project(proj2)
        r = self.new_agent(str(proj2), "second", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = (self.co / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("| Агент | Проект |"), 1)
        self.assertIn("| `second` |", text)
        self.assertEqual(self.run_py("agent", "check", env=env).returncode, 0)
        # проект не переделан: в нём только хук
        status = subprocess.run(["git", "status", "--porcelain"], cwd=proj, capture_output=True, text=True,
                                    encoding="utf-8").stdout
        self.assertEqual(status.strip(), "")
        self.assertTrue((proj / ".git" / "hooks" / "pre-push").exists())

    def test_not_a_git_repo_is_clear_error_and_nothing_created(self):
        plain = self.t / "plain"
        plain.mkdir()
        (plain / "a.txt").write_text("a", encoding="utf-8")
        self.co.mkdir(parents=True)
        env = {"ORCH_COMPANY": str(self.co)}
        before = snapshot(self.co)
        r = self.new_agent(str(plain), env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("не git-репозиторий", r.stderr)
        self.assertIn("git init", r.stderr)
        self.assertEqual(snapshot(self.co), before)
        self.assertEqual(sorted(p.name for p in plain.iterdir()), ["a.txt"])

    def test_subfolder_of_repo_is_refused(self):
        make_git_project(self.t / "big")
        (self.t / "big" / "sub").mkdir()
        self.co.mkdir(parents=True)
        r = self.new_agent(str(self.t / "big" / "sub"), env={"ORCH_COMPANY": str(self.co)})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("подпапка репозитория", r.stderr)
        self.assertFalse((self.co / "agents").exists())

    def test_own_pre_push_hook_is_kept_and_combine_hint_shown(self):
        proj = self.t / "myproj"
        make_git_project(proj)
        hook = proj / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho мой хук\n", encoding="utf-8")
        self.co.mkdir(parents=True)
        r = self.new_agent(str(proj), env={"ORCH_COMPANY": str(self.co)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(hook.read_text(encoding="utf-8"), "#!/bin/sh\necho мой хук\n")
        self.assertIn("уже есть свой", r.stdout)
        self.assertIn("pre_push.py", r.stdout)
        self.assertTrue((self.co / "agents" / "myproj.json").exists())     # агент заведён и без нашего хука

    def test_own_hooks_path_is_kept(self):
        proj = self.t / "myproj"
        make_git_project(proj)
        subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=proj, check=True)
        self.co.mkdir(parents=True)
        r = self.new_agent(str(proj), env={"ORCH_COMPANY": str(self.co)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("core.hooksPath", r.stdout)
        self.assertFalse((proj / ".git" / "hooks" / "pre-push").exists())

    def test_rerun_hook_install_is_idempotent_and_gitleaks_only_warns(self):
        proj = self.t / "myproj"
        make_git_project(proj)
        self.co.mkdir(parents=True)
        r = self.new_agent(str(proj), env={"ORCH_COMPANY": str(self.co)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sys.path.insert(0, str(ORCH))
        import repohook
        self.assertEqual(repohook.install_pre_push(proj)[0], "present")
        if repohook.gitleaks_missing():
            self.assertIn("gitleaks не установлен", r.stdout)

    def test_windows_machine_takes_machine_like_daemon(self):
        proj = self.t / "myproj"
        make_git_project(proj)
        self.co.mkdir(parents=True)
        r = self.new_agent(str(proj), env={"ORCH_COMPANY": str(self.co), "ORCH_MACHINE": "windows"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        entry = json.loads((self.co / "agents" / "myproj.json").read_text(encoding="utf-8"))
        self.assertEqual(entry.get("machine"), "windows")
        self.assertNotIn("напоминание", r.stdout)       # агент этой же машины, не «чужой»
        self.assertEqual(self.run_py("agent", "check", env={"ORCH_COMPANY": str(self.co),
                                                            "ORCH_MACHINE": "windows"}).returncode, 0)


@unittest.skipIf(os.name == "nt" or not os.path.exists("/usr/bin/caffeinate"),
                 "подмена claude: путь ~/.local/bin/claude и caffeinate — только Mac")
class EndToEnd(Base):
    def test_init_connect_task_daemon_pass_doctor(self):
        # подмена claude на месте, где демон Mac его ищет (HOME подменён)
        bindir = Path(os.environ["HOME"]) / ".local" / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        fake = bindir / "claude"
        fake.write_text(FAKE_CLAUDE % {"tasks": str(ORCH / "tasks")}, encoding="utf-8")
        fake.chmod(0o755)
        calls = self.t / "claude-calls.jsonl"
        self.env["FAKE_CLAUDE_LOG"] = str(calls)
        self.env["PATH"] = f"{bindir}{os.pathsep}{self.env['PATH']}"

        # 1. init
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # 2. свой проект
        proj = self.t / "mine"
        make_git_project(proj)
        r = self.run_py("agent", "new", "mine", "--role", "Разработчик", "--project", "Мой проект", "--repo", proj,
                        "--build-tools", "Bash(python3:*)")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # 3. задача своему агенту
        r = self.run_py("tasks", "create", "--to", "mine", "--from", "director", "--type", "build",
                        "--instruction", "сделай что-нибудь маленькое", "--id", "20261222-120000-director-01")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # 4. dry-run ничего не пишет
        before = snapshot(self.co)
        r = self.run_py("daemon.py", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("[dry-run] взял бы"), 2, r.stdout)
        self.assertEqual(snapshot(self.co), before)
        self.assertFalse(calls.exists())
        # 5. демон работает: первый же проход берёт обе задачи (пробную у dev и свою), подмена claude их закрывает
        daemon = subprocess.Popen([sys.executable, str(ORCH / "daemon.py")], env=self.env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        try:
            done = False
            for _ in range(240):
                shown = [self.run_py("tasks", "show", tid).stdout for tid in ("practice-01", "20261222-120000-director-01")]
                if all("completed" in x for x in shown):
                    done = True
                    break
                if daemon.poll() is not None:
                    break
                time.sleep(0.5)
            self.assertTrue(done, "задачи не закрыты: " + "\n".join(shown) + (self.co / "orchestrator" / "daemon.log")
                            .read_text(encoding="utf-8", errors="replace")[-3000:])
            for x in shown:
                self.assertIn("готово (подмена claude)", x)
            # 6. doctor при работающем демоне: ошибок нет; предупреждения — у машины без автозапуска и копий
            r = self.run_py("doctor", "--json")
            data = json.loads(r.stdout)
        finally:
            daemon.terminate()
            try:
                daemon.wait(timeout=30)
            except subprocess.TimeoutExpired:
                daemon.kill()
            daemon.stdout.close()
        runs = [json.loads(x) for x in calls.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sorted(Path(x["cwd"]).name for x in runs), ["mine", "practice-app"])
        for x in runs:      # нет трекера и Linear: ни инструментов, ни слова в промпте
            joined = "\n".join(x["args"])
            self.assertNotIn("mcp__linear__", joined)
            self.assertNotIn("mcp__tracker__", joined)
            self.assertNotIn("Linear", joined)
            self.assertIn("docs/protocol.md", joined)
            self.assertNotIn("SCHEMA.md", joined)
        errors = [c for c in data["checks"] if c["status"] == "error"]
        self.assertEqual(errors, [], json.dumps(errors, ensure_ascii=False, indent=1))
        self.assertEqual(data["summary"]["errors"], 0)
        warns = sorted(c["id"] for c in data["checks"] if c["status"] == "warn")
        print("\ndoctor, предупреждения:", warns)
        # ожидаемые у новой машины: автозапуск, внешняя копия, хук окна директора (части 2–3 беты)
        self.assertEqual(sorted(set(warns) - {"backups.offsite", "daemon.autostart", "hooks.pm_inbox"}), [], warns)


if __name__ == "__main__":
    unittest.main()
