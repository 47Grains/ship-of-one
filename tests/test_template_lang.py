"""Учебная компания на языке владельца: init --lang ru|en|uk.

ru — байт в байт как в шаблоне templates/company; en — без кириллицы; uk — без ы, э, ъ, ё. doctor на такой компании —
без ошибок, кроме «демон не запущен». Код учебных репозиториев (greet.py, test_greet.py) во всех языках одинаков
по строению: в нём совпадают все строки, кроме видимых человеку.
Запуск: python3 -m unittest tests.test_template_lang
"""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  защита от команд служб — первым (в отдельном процессе тоже)
import test_beta_start as bs  # noqa: E402  (подмена HOME/APPDATA/ORCH_* внутри)

ROOT = bs.ROOT
TEMPLATE = ROOT / "templates" / "company"
CYRILLIC = re.compile("[Ѐ-ӿ]")
UK_BANNED = re.compile("[ыэъёЫЭЪЁ]")
REPOS = ("practice-app", "practice-docs", "practice-qa")


def created_files(co, work):
    """{отн. путь: текст} всего, что init положил: файлы компании и три учебных репозитория (без .git и рабочих папок)."""
    out = {}
    for base, prefix in [(co, "company/")] + [(work / r, f"{r}/") for r in REPOS]:
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base)
            if p.is_file() and not any(part in (".git", "orchestrator", "shared") for part in rel.parts) \
                    and rel.as_posix() != ".gitignore":
                out[prefix + rel.as_posix()] = p.read_text(encoding="utf-8")
    return out


class TemplateLang(bs.Base):
    def make(self, lang):
        r = self.init("--lang", lang)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_py("tasks", "list", "--to", "dev", "--status", "pending", "--json")
        task = next(x for x in json.loads(r.stdout) if x["id"] == "practice-01")
        return created_files(self.co, self.work), task

    def test_ru_is_byte_for_byte_the_template(self):
        files, task = self.make("ru")
        values = {"NAME": "Acme", "ROOT": self.co.as_posix(), "PROJECTS": self.work.as_posix(),
                  "FRAMEWORK": ROOT.as_posix(), "MACHINE": "mac", "LANG": "ru", "PYTHON": "python3"}

        def expected(src):
            text = src.read_text(encoding="utf-8")
            for k, v in values.items():
                text = text.replace("{{" + k + "}}", v)
            return text
        n = 0
        for p in sorted(TEMPLATE.rglob("*")):
            rel = p.relative_to(TEMPLATE)
            if p.is_dir() or rel.parts[0] in ("_first_task.json", "_lang"):
                continue
            if rel.parts[0] == "_projects":
                key = "/".join(rel.parts[1:])
            else:
                key = "company/" + rel.as_posix()
            self.assertEqual(files[key], expected(p), key)
            n += 1
        self.assertGreaterEqual(n, 11)
        self.assertEqual(files["company/CLAUDE.md"].count("на языке компании — по-русски"), 1)
        self.assertIn("«До свидания, <имя>!»", task["instruction"])

    def test_en_company_has_no_cyrillic(self):
        files, task = self.make("en")
        self.assertIn("Goodbye, <name>!", task["instruction"])
        for key, text in files.items():
            self.assertIsNone(CYRILLIC.search(text), f"кириллица в {key}")
        self.assertIsNone(CYRILLIC.search(json.dumps(task, ensure_ascii=False)))
        self.assertIn("the company’s language — English", files["company/CLAUDE.md"])
        self.assertEqual(json.loads(files["company/sho1/company.json"])["language"], "en")
        self.assertEqual(json.loads(files["company/agents/dev.json"])["role"], "Developer")

    def test_uk_company_is_ukrainian(self):
        files, task = self.make("uk")
        self.assertIn("До побачення", task["instruction"])
        for key, text in files.items():
            self.assertIsNone(UK_BANNED.search(text), f"ы/э/ъ/ё в {key}: {UK_BANNED.search(text)}")
        self.assertIsNone(UK_BANNED.search(json.dumps(task, ensure_ascii=False)))
        self.assertIn("мовою компанії — українською", files["company/CLAUDE.md"])
        self.assertEqual(json.loads(files["company/sho1/company.json"])["language"], "uk")
        self.assertEqual(json.loads(files["company/agents/dev.json"])["role"], "Розробник")

    def test_same_files_and_code_structure_in_every_language(self):
        keys = None
        code = {}
        for lang in ("ru", "en", "uk"):
            co = self.t / lang / "co"
            r = self.run_py("init", co, "--name", "Acme", "--lang", lang)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            files = created_files(co, co.parent)
            if keys is not None:
                self.assertEqual(set(files), keys, lang)
            keys = set(files)
            # код: без комментариев, докстрингов и строковых литералов совпадает построчно
            for name in ("practice-app/greet.py", "practice-app/test_greet.py"):
                text = re.sub(r'"""[^"]*"""', "", files[name])
                text = re.sub(r'"[^"\n]*"', '""', text)
                code.setdefault(name, []).append(text)
        for name, versions in code.items():
            self.assertEqual(versions[0], versions[1], name)
            self.assertEqual(versions[0], versions[2], name)

    def test_practice_app_tests_pass_in_every_language(self):
        for lang in ("ru", "en", "uk"):
            co = self.t / lang / "co"
            self.assertEqual(self.run_py("init", co, "--name", "Acme", "--lang", lang).returncode, 0)
            r = subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=co.parent / "practice-app",
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, lang + r.stdout + r.stderr)

    def test_doctor_has_no_errors_except_daemon(self):
        for lang in ("ru", "en", "uk"):
            co = self.t / lang / "co"
            self.assertEqual(self.run_py("init", co, "--name", "Acme", "--lang", lang).returncode, 0)
            r = self.run_py("doctor", "--json", env={"ORCH_COMPANY": str(co)})
            self.assertIn(r.returncode, (0, 1, 2), r.stdout + r.stderr)
            report = json.loads(r.stdout)
            errors = [c["id"] for c in report["checks"] if c["status"] == "error"]
            self.assertEqual([e for e in errors if e != "daemon.running"], [], f"{lang}: " + r.stdout)

    def test_python_command_is_python3_on_mac_and_python_on_windows(self):
        """{{PYTHON}} подставляет init: Mac/Linux — python3; Windows — python (python3 там заглушка Магазина, код 49)."""
        for machine, py, other in (("mac", "python3", "python "), ("windows", "python", "python3")):
            for lang in ("ru", "en", "uk"):
                co = self.t / machine / lang / "co"
                r = self.run_py("init", co, "--name", "Acme", "--lang", lang, env={"ORCH_MACHINE": machine})
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                files = created_files(co, co.parent)
                r = self.run_py("tasks", "list", "--to", "dev", "--status", "pending", "--json",
                                env={"ORCH_COMPANY": str(co), "ORCH_MACHINE": machine})
                task = next(x for x in json.loads(r.stdout) if x["id"] == "practice-01")
                self.assertIn(f"{py} -m unittest", task["instruction"], f"{machine} {lang}")
                for name in ("company/agents/dev.json", "company/agents/qa.json"):
                    data = json.loads(files[name])
                    self.assertEqual(data["build_tools"], f"Bash({py}:*)", f"{machine} {lang} {name}")
                    self.assertIn(f"{py} -m unittest", data["test_hint"])
                for key, text in files.items():
                    self.assertNotIn("{{PYTHON}}", text, key)
                    if machine == "windows":
                        self.assertNotIn("python3", text, f"{lang} {key}")
                self.assertNotIn("python3", task["instruction"]) if machine == "windows" else None

    def test_en_qa_role_is_tester(self):
        files, _ = self.make("en")
        self.assertEqual(json.loads(files["company/agents/qa.json"])["role"], "Tester")
        self.assertIn("| Tester:", files["company/CLAUDE.md"])
        self.assertNotIn("Checker", "".join(files.values()))

    def test_repeat_init_keeps_language_files(self):
        self.make("en")
        before = created_files(self.co, self.work)
        self.assertEqual(self.init("--lang", "en").returncode, 0)
        self.assertEqual(created_files(self.co, self.work), before)


if __name__ == "__main__":
    unittest.main()
