"""Задания агентам демона после переноса текстов в каталоги: при языке ru — те же, что и раньше, ни на букву,
кроме одной добавленной строки о языке общения; язык агента берётся из реестра, затем из языка компании.

Снимки прежних текстов — tests/fixtures/prompts_ru (сняты до переноса, генератор — tests/prompt_cases.py).
Тексты строятся в подпроцессе: демон читает настройки компании при импорте, а в одном процессе тестов он уже занят другим.

Запуск: python3 -m unittest tests.test_prompts_ru
"""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "prompts_ru"
ORCH = HERE.parent / "orchestrator"
sys.path.insert(0, str(ORCH))
import i18n  # noqa: E402

CYR = re.compile("[Ѐ-ӿ]")
WITH_LANG_LINE = ("agent_", "prepare_", "question_")        # задания, у которых последняя строка — о языке общения


def norm(text):
    """Пути, зависящие от машины и запуска (папка компании во временной папке, папка фреймворка), — в метки."""
    text = text.replace("\\", "/")                          # разделители Windows — как на Mac
    text = re.sub(r"\S*/tmp\w+/company", "<CO>", text)
    return re.sub(r"\S*/docs/protocol\.md", "<FW>/docs/protocol.md", text)


def build(lang=None, agent_lang=None):
    env = dict(os.environ)
    env.pop("CASES_LANG", None)
    env.pop("CASES_AGENT_LANG", None)
    if lang:
        env["CASES_LANG"] = lang
    if agent_lang:
        env["CASES_AGENT_LANG"] = agent_lang
    code = ("import sys, json; sys.path.insert(0, %r); import prompt_cases; "
            "print(json.dumps(prompt_cases.cases(), ensure_ascii=False))" % str(HERE))
    r = subprocess.run([sys.executable, "-I", "-c", code], env=env, capture_output=True, text=True,
                       encoding="utf-8", timeout=300)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.splitlines()[-1])


class PromptsRu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        i18n.set_lang(None)
        cls.got = build()
        cls.line = i18n.tl("ru", "agent.lang_line", language=i18n.tl("ru", "lang.name.ru"))

    def test_every_fixture_has_a_case(self):
        self.assertEqual(sorted(p.stem for p in FIXTURES.glob("*.txt")), sorted(self.got))

    def test_same_as_before_except_language_line(self):
        for name, now in self.got.items():
            old = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
            if name.startswith(WITH_LANG_LINE):
                self.assertTrue(now.endswith(self.line + "\n"), f"{name}: нет строки о языке в конце")
                now = now[:-len(self.line) - 1]
            self.assertEqual(norm(now), norm(old), name)

    def test_language_line_is_the_only_addition(self):
        for name, now in self.got.items():
            if name.startswith(WITH_LANG_LINE):
                self.assertEqual(now.count(self.line), 1, name)

    def test_agent_language_from_registry_beats_company(self):
        got = build(lang="ru", agent_lang="en")
        self.assertIn("Communication language", got["agent_plain"])
        self.assertIn("in English", got["agent_plain"])
        self.assertIn("RESULT: completed", got["prepare_plain"])
        self.assertFalse(CYR.search(got["agent_plain"].replace("/x/", "").replace("\\x\\", "")), "кириллица в английском задании")

    def test_company_language_when_registry_has_none(self):
        got = build(lang="en")
        self.assertIn("in English", got["question_plain"])
        self.assertFalse(CYR.search(got["question_plain"]))

    def test_every_prompt_is_clean_english(self):
        for name, text in build(agent_lang="en").items():
            text = text.replace("тесты того, что менял (python3 -m pytest tests/…)", "")     # подсказка из реестра — данные
            found = CYR.search(text)
            self.assertIsNone(found, f"{name}: {found and found.group(0)!r} в английском задании")

    def test_ukrainian_agent_gets_ukrainian_result_word_and_language(self):
        got = build(agent_lang="uk")
        self.assertIn("ПІДСУМОК: completed", got["prepare_plain"])
        self.assertIn("українською", got["agent_plain"].splitlines()[-1])
        self.assertNotRegex(got["agent_plain"], "[ыэъё]")

    def test_work_language_is_not_set(self):
        for lang, phrase in (("ru", "по правилам проекта"), ("en", "follow the project's rules")):
            self.assertIn(phrase, build(agent_lang=lang)["agent_plain"])

    def test_language_names_come_from_catalog(self):
        for lang in i18n.LANGS:
            line = i18n.agent_lang_line(lang)
            self.assertIn(i18n.tl(lang, i18n.LANG_NAME_KEYS[lang]), line)


if __name__ == "__main__":
    unittest.main()
