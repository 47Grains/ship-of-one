"""orchestrator/agent: check --json, поле language (agent new и agent check), тексты на ru и en, doctor не путает язык.

Всё во временных папках; HOME, APPDATA и настройки машины подменены (tests/_isolate.py).
Запуск: python3 -m unittest tests.test_agent_cli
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

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid"]


def make_git_project(path):
    path.mkdir(parents=True, exist_ok=True)
    (path / "app.py").write_text("print(1)\n", encoding="utf-8")
    subprocess.run([*GIT, "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run([*GIT, "add", "-A"], cwd=path, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "init"], cwd=path, check=True)


class AgentCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.co = self.t / "work" / "acme"
        _isolate.clear_machine_config()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ORCH_")}
        r = self.run_py("init", self.co, "--name", "Acme")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        _isolate.clear_machine_config()
        self.env["ORCH_COMPANY"] = str(self.co)

    def tearDown(self):
        _isolate.clear_machine_config()
        self._tmp.cleanup()

    def run_py(self, script, *args, lang=None):
        env = dict(self.env)
        if lang:
            env["ORCH_LANG"] = lang
        return subprocess.run([sys.executable, str(ORCH / script), *map(str, args)], env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=300)

    def check_json(self, lang=None):
        r = self.run_py("agent", "check", "--json", lang=lang)
        data = json.loads(r.stdout)
        return r.returncode, data

    def set_language(self, value, name="dev"):
        f = self.co / "agents" / f"{name}.json"
        e = json.loads(f.read_text(encoding="utf-8"))
        e["language"] = value
        f.write_text(json.dumps(e, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # --- check --json

    def test_check_json_clean_registry(self):
        code, data = self.check_json()
        self.assertEqual((code, data), (0, {"ok": True, "problems": []}))

    def test_check_json_same_exit_code_and_problems_as_plain_mode(self):
        self.set_language("de")
        code, data = self.check_json()
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        plain = self.run_py("agent", "check")
        self.assertEqual(plain.returncode, 1)
        self.assertEqual([ln[2:] for ln in plain.stdout.splitlines() if ln.startswith("✗")], data["problems"])

    # --- language

    def test_bad_language_in_registry_is_a_problem(self):
        self.set_language("de")
        _, data = self.check_json()
        self.assertEqual(len(data["problems"]), 1, data)
        self.assertTrue(data["problems"][0].startswith("dev: language 'de'"), data)
        self.assertIn("ru, en или uk", data["problems"][0])

    def test_good_languages_pass(self):
        for value in ("ru", "en", "uk"):
            self.set_language(value)
            self.assertEqual(self.check_json()[0], 0, value)

    def test_english_process_gives_english_texts(self):
        self.set_language("de")
        _, data = self.check_json(lang="en")
        self.assertIn("must be ru, en or uk", data["problems"][0])
        ok = self.run_py("agent", "check", lang="en")     # не тот агент: сначала починим
        self.assertEqual(ok.returncode, 1)
        self.assertRegex(ok.stdout, r"problems: 1")
        self.set_language("en")
        ok = self.run_py("agent", "check", lang="en")
        self.assertEqual(ok.returncode, 0)
        self.assertIn("registry is fine", ok.stdout)

    def test_new_writes_language_and_validates_it(self):
        proj = self.t / "work" / "proj"
        make_git_project(proj)
        base = ["agent", "new", "proj", "--role", "dev", "--project", "p", "--repo", proj]
        bad = self.run_py(*base, "--language", "de")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("ru, en или uk", bad.stderr)
        self.assertFalse((self.co / "agents" / "proj.json").exists())      # ничего не создано
        bad_en = self.run_py(*base, "--language", "de", lang="en")
        self.assertIn("must be ru, en or uk", bad_en.stderr)
        r = self.run_py(*base, "--language", "uk")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        entry = json.loads((self.co / "agents" / "proj.json").read_text(encoding="utf-8"))
        self.assertEqual(entry["language"], "uk")
        self.assertEqual(self.check_json()[0], 0)

    def test_new_without_language_has_no_field(self):
        proj = self.t / "work" / "proj2"
        make_git_project(proj)
        r = self.run_py("agent", "new", "proj2", "--role", "dev", "--project", "p", "--repo", proj)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        entry = json.loads((self.co / "agents" / "proj2.json").read_text(encoding="utf-8"))
        self.assertNotIn("language", entry)

    def test_new_help_describes_language(self):
        for lang, word in (("ru", "язык общения агента"), ("en", "the agent's language")):
            r = self.run_py("agent", "new", "--help", lang=lang)
            self.assertIn("--language", r.stdout)
            self.assertIn(word, r.stdout)

    # --- doctor

    def registry_check(self, lang):
        r = self.run_py("doctor", "--json", "--quick", lang=lang)
        checks = json.loads(r.stdout)
        checks = checks["checks"] if isinstance(checks, dict) else checks
        return {c["id"]: c for c in checks}

    def test_doctor_in_english_reads_agent_check_without_confusion(self):
        by_id = self.registry_check("en")
        self.assertEqual(by_id["agents.registry"]["status"], "ok", by_id["agents.registry"])
        self.assertNotIn("agents.registry.run", by_id)
        self.set_language("de")
        by_id = self.registry_check("en")
        reg = by_id["agents.registry"]
        self.assertEqual(reg["status"], "error", reg)
        self.assertIn("must be ru, en or uk", reg["detail"])
        self.assertNotIn("agents.registry.run", by_id)


if __name__ == "__main__":
    unittest.main()
