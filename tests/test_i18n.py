"""Переводы: каталоги orchestrator/locales, функция t(), выбор языка, init и doctor на en и ru, check-strings.

Запуск: python3 -m unittest tests.test_i18n
"""
import ast
import json
import os
import re
import string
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
import company  # noqa: E402
import i18n  # noqa: E402

CYR = re.compile("[Ѐ-ӿ]")


def code_files():
    """Файлы кода фреймворка (как у check-strings): .py, .ps1, .sh и файлы без расширения со строкой запуска."""
    out = []
    for p in sorted(ORCH.rglob("*")):
        rel = p.relative_to(ORCH)
        if not p.is_file() or any(part in ("__pycache__", "locales") for part in rel.parts):
            continue
        if p.suffix in (".py", ".ps1", ".sh") or (not p.suffix and p.read_bytes()[:2] == b"#!"):
            out.append(rel.as_posix())
    return out


MIGRATED = tuple(code_files())          # все тексты фреймворка — в каталогах (задача 2: части А и Б), todo пуст
KEY_RE = re.compile(r"\b[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+\b")


def placeholders(value):
    forms = value if isinstance(value, list) else [value]
    names = set()
    for f in forms:
        names |= {name for _, name, _, _ in string.Formatter().parse(f) if name}
    return names


def is_python(path):
    return path.suffix == ".py" or (not path.suffix and "python" in path.read_text(encoding="utf-8").split("\n", 1)[0])


def used_key_literals(path):
    """Строковые литералы модуля, похожие на ключ каталога, и ключи из прямых вызовов t()/tn().
    bash и PowerShell: все слова вида «пространство.ключ» текста и ключи из вызовов `T ключ` / `T "ключ"`."""
    if not is_python(path):
        text = "\n".join(ln for ln in path.read_text(encoding="utf-8-sig").split("\n") if not ln.lstrip().startswith("#"))
        return set(KEY_RE.findall(text)), [(m.group(1), text.count("\n", 0, m.start()) + 1)
                                           for m in re.finditer(r'\bT\s+"?([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)"?', text)]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    literals, called = set(), []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            literals.add(n.value)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("t", "tn", "tl") and n.args:
            arg = n.args[1] if n.func.id == "tl" and len(n.args) > 1 else n.args[0]       # tl(язык, ключ, …)
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                called.append((arg.value, n.lineno))
    return literals, called


def run(script, *args, lang=None, extra=None):
    env = dict(os.environ)
    env.pop("ORCH_LANG", None)
    if lang:
        env["ORCH_LANG"] = lang
    env.update(extra or {})
    return subprocess.run([sys.executable, str(ORCH / script), *args], env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=300)


class Catalogs(unittest.TestCase):
    def setUp(self):
        i18n.reload()
        self.cats = {lang: json.loads((ORCH / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
                     for lang in i18n.LANGS}

    def test_same_placeholders_in_every_language(self):
        ru = self.cats["ru"]
        for lang in ("en", "uk"):
            for key, value in self.cats[lang].items():
                self.assertIn(key, ru, f"{lang}: ключа {key} нет в ru")
                self.assertEqual(placeholders(value), placeholders(ru[key]), f"{lang}: подстановки {key}")
                self.assertEqual(isinstance(value, list), isinstance(ru[key], list), f"{lang}: форма {key}")

    def test_english_covers_every_russian_key(self):
        self.assertEqual(set(self.cats["ru"]) - set(self.cats["en"]), set())

    def test_ukrainian_covers_every_russian_key(self):
        self.assertEqual(sorted(set(self.cats["ru"]) - set(self.cats["uk"])), [])
        self.assertEqual(sorted(set(self.cats["uk"]) - set(self.cats["ru"])), [])

    def test_ukrainian_plural_forms_are_three(self):
        for key, value in self.cats["ru"].items():
            if isinstance(value, list):
                self.assertEqual(len(self.cats["uk"][key]), 3, f"uk: {key} — у украинского три формы (1, 2–4, 5+)")
        os.environ["ORCH_LANG"] = "uk"
        try:
            self.assertEqual([i18n.tn("diag.word.errors", n) for n in (1, 2, 5, 11, 21, 22)],
                             ["помилка", "помилки", "помилок", "помилок", "помилка", "помилки"])
        finally:
            os.environ.pop("ORCH_LANG", None)

    def test_ukrainian_has_no_russian_letters(self):
        """Букв ы, э, ъ, ё в украинском нет; сопоставители (diag.match.*) держат и русские слова — они исключение."""
        for key, value in self.cats["uk"].items():
            if key.startswith("diag.match."):
                continue
            for v in (value if isinstance(value, list) else [value]):
                self.assertNotRegex(v, "[ыэъёЫЭЪЁ]", f"{key}: {v[:60]}")

    def test_ukrainian_pult_term_matches_russian(self):
        """«Пульт» — один термин в ru и uk; en называет его Pult."""
        for key, value in self.cats["ru"].items():
            if isinstance(value, str) and "Пульт" in value and "Пульт" in value.split("(")[0]:
                self.assertIn("Пульт", self.cats["uk"][key], f"uk: {key}")

    def test_ukrainian_menu_strings_are_not_much_longer(self):
        for key, value in self.cats["ru"].items():
            if key.startswith("tray.") and isinstance(value, str) and len(value) >= 12:
                self.assertLessEqual(len(self.cats["uk"][key]), len(value) * 1.2 + 2, f"uk: {key}")

    def test_english_has_no_russian_text_except_matchers(self):
        for key, value in self.cats["en"].items():
            if key.startswith("diag.match."):
                continue                       # сопоставление с выводом команд, которые ещё по-русски
            for v in (value if isinstance(value, list) else [value]):
                self.assertFalse(CYR.search(v), f"{key}: {v[:60]}")

    def test_code_and_catalog_agree(self):
        ru = self.cats["ru"]
        used = set()
        for name in MIGRATED:
            literals, called = used_key_literals(ORCH / name)
            for key, line in called:
                self.assertIn(key, ru, f"{name}:{line}: нет ключа {key}")
            used |= literals
        self.assertEqual(sorted(k for k in ru if k not in used), [], "ключи, на которые не ссылается код")

    def test_no_literal_key_left_unresolved(self):
        """Любой литерал вида diag.* / doctor.* / init.* / strings.* в коде — настоящий ключ."""
        ru = self.cats["ru"]
        pat = re.compile(r"^(diag|doctor|init|strings|tray|ctl|pult|autostart|svc|push|hook|dirhook|rs|probe"
                         r"|secrev|matrix|sep|winst|watchdog)\.(?!(py|json|sh|ps1|log|lock|flag|request)$)[a-z_0-9.]+$")
        for name in MIGRATED:
            if not is_python(ORCH / name):
                continue          # в bash и PowerShell ключи проверяет вызов T (test_code_and_catalog_agree)
            literals, _ = used_key_literals(ORCH / name)
            for lit in literals:
                if pat.match(lit):
                    self.assertIn(lit, ru, f"{name}: {lit}")

    def test_russian_has_no_plain_template_errors(self):
        for lang, cat in self.cats.items():
            for key, value in cat.items():
                for f in value if isinstance(value, list) else [value]:
                    list(string.Formatter().parse(f))       # скобки сбалансированы, {{ }} экранированы


class Translate(unittest.TestCase):
    def setUp(self):
        i18n.reload()
        i18n.set_lang(None)
        self.saved = os.environ.get("ORCH_LANG")
        os.environ.pop("ORCH_LANG", None)

    def tearDown(self):
        i18n.set_lang(None)
        os.environ.pop("ORCH_LANG", None)
        if self.saved:
            os.environ["ORCH_LANG"] = self.saved
        try:
            company.CONFIG.unlink()
        except OSError:
            pass

    def test_default_is_russian(self):
        self.assertEqual(i18n.t("diag.span.min", n=5), "5 мин")

    def test_env_picks_language(self):
        os.environ["ORCH_LANG"] = "en"
        self.assertEqual(i18n.t("diag.span.min", n=5), "5 min")

    def test_machine_file_then_env_overrides(self):
        _isolate.write_machine_config(language="en")
        self.assertEqual(i18n.current(), "en")
        os.environ["ORCH_LANG"] = "ru"
        self.assertEqual(i18n.current(), "ru")

    def test_company_setting_is_last(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "sho1").mkdir()
            (Path(d) / "sho1" / "company.json").write_text(json.dumps({"language": "en"}), encoding="utf-8")
            self.assertEqual(i18n.current(root=d), "en")
            os.environ["ORCH_LANG"] = "ru"
            self.assertEqual(i18n.current(root=d), "ru")
        self.assertEqual(i18n.current(root=d), "ru")        # папки нет — по умолчанию

    def test_unknown_language_ignored(self):
        os.environ["ORCH_LANG"] = "de"
        self.assertEqual(i18n.current(), "ru")

    def test_missing_in_language_falls_back_to_ru_then_key(self):
        os.environ["ORCH_LANG"] = "uk"
        self.assertEqual(i18n.t("diag.span.min", n=5), "5 хв")
        i18n.catalog("uk")
        i18n._catalogs["uk"] = {k: v for k, v in i18n._catalogs["uk"].items() if k != "diag.span.min"}
        self.assertEqual(i18n.t("diag.span.min", n=5), "5 мин")       # ключа нет в uk — берётся русский
        self.assertEqual(i18n.t("no.such.key"), "no.such.key")
        i18n.reload()

    def test_plural_forms(self):
        self.assertEqual([i18n.tn("diag.word.errors", n) for n in (1, 2, 5, 11, 21, 22)],
                         ["ошибка", "ошибки", "ошибок", "ошибок", "ошибка", "ошибки"])
        os.environ["ORCH_LANG"] = "en"
        self.assertEqual([i18n.tn("diag.word.errors", n) for n in (0, 1, 2)], ["errors", "error", "errors"])

    def test_braces_are_escaped_in_catalog(self):
        self.assertIn('{"root": "<папка компании>"}', i18n.t("diag.company.machine.bad_action"))


class Cli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.co = self.t / "company"

    def tearDown(self):
        try:
            company.CONFIG.unlink()
        except OSError:
            pass
        self._tmp.cleanup()

    def test_init_and_doctor_in_english(self):
        r = run("init", str(self.co), "--name", "Acme", "--no-git", lang="en")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Company “Acme”", r.stdout)
        self.assertIn("Next:", r.stdout)
        self.assertNotIn("Дальше", r.stdout)
        d = run("doctor", "--quick", lang="en", extra={"ORCH_COMPANY": str(self.co)})
        self.assertIn("Environment", d.stdout)
        self.assertIn("Summary:", d.stdout)
        self.assertNotIn("Итог", d.stdout)
        j = json.loads(run("doctor", "--quick", "--json", lang="en", extra={"ORCH_COMPANY": str(self.co)}).stdout)
        self.assertIn("Environment", {c["section"] for c in j["checks"]})

    def test_init_without_setting_is_russian_and_writes_language(self):
        r = run("init", str(self.co), "--name", "Acme", "--no-git")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Компания «Acme»", r.stdout)
        self.assertIn("Дальше:", r.stdout)
        self.assertEqual(json.loads((self.co / "sho1" / "company.json").read_text(encoding="utf-8"))["language"], "ru")
        d = run("doctor", "--quick", extra={"ORCH_COMPANY": str(self.co)})
        self.assertIn("Окружение", d.stdout)
        self.assertIn("Итог:", d.stdout)

    def test_init_lang_option_writes_language(self):
        r = run("init", str(self.co), "--lang", "en", "--no-git")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.co / "sho1" / "company.json").read_text(encoding="utf-8"))["language"], "en")
        self.assertIn("Next:", r.stdout)

    def test_company_language_setting_drives_doctor(self):
        run("init", str(self.co), "--lang", "en", "--no-git")
        d = run("doctor", "--quick", extra={"ORCH_COMPANY": str(self.co)})       # ORCH_LANG нет
        self.assertIn("Summary:", d.stdout)

    def test_init_and_doctor_in_ukrainian_without_russian_words(self):
        r = run("init", str(self.co), "--name", "Acme", "--no-git", lang="uk")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Компанія «Acme»", r.stdout)
        self.assertIn("Далі:", r.stdout)
        d = run("doctor", "--quick", lang="uk", extra={"ORCH_COMPANY": str(self.co)})
        self.assertIn("Середовище", d.stdout)
        self.assertIn("Підсумок:", d.stdout)
        for out in (r.stdout, d.stdout, run("init", "--help", lang="uk").stdout, run("doctor", "--help", lang="uk").stdout):
            self.assertNotRegex(out, "[ыэъёЫЭЪЁ]")
        j = json.loads(run("doctor", "--quick", "--json", lang="uk", extra={"ORCH_COMPANY": str(self.co)}).stdout)
        self.assertIn("Середовище", {c["section"] for c in j["checks"]})

    def test_help_in_english(self):
        self.assertIn("Create a training company", run("init", "--help", lang="en").stdout)
        self.assertIn("Создать учебную компанию", run("init", "--help").stdout)
        self.assertIn("Ship of One self-diagnosis", run("doctor", "--help", lang="en").stdout)


class CheckStrings(unittest.TestCase):
    def test_check_strings_passes(self):
        r = run("check-strings")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_migrated_files_are_not_in_todo(self):
        todo = (ORCH / "check-strings.todo").read_text(encoding="utf-8")
        for name in MIGRATED:
            self.assertNotRegex(todo, rf"(?m)^{re.escape(name)}\s*$")

    def test_todo_is_empty(self):
        """Часть Б закрыла список: все файлы фреймворка перенесены."""
        entries = [ln.split("#", 1)[0].strip() for ln in (ORCH / "check-strings.todo").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e for e in entries if e], [])


if __name__ == "__main__":
    unittest.main()
