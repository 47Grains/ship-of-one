#!/usr/bin/env python3
"""Тексты для человека на нескольких языках: каталоги orchestrator/locales/<язык>.json и функция t().

    from i18n import t, tn
    t("doctor.render.todo", action="…")      # текст по ключу, подстановки — именованные
    tn("diag.word.errors", 3)                # слово во множественном числе: «ошибки» / "errors"

Каталог — плоский JSON-объект {"пространство.ключ": "текст"}; во всех языках ключи и подстановки одни и те же.
Текст — строка формата Python: подстановка {имя}, настоящая фигурная скобка — {{ или }}. Значение-список — формы
слова для tn(): русский и украинский — три формы (1 ошибка, 2 ошибки, 5 ошибок), английский — две.

Язык (первое найденное): явный i18n.set_lang(), переменная ORCH_LANG, поле language в файле настроек машины,
поле language в настройках компании (sho1/company.json), иначе ru. Нет ключа в выбранном языке — берётся ru; нет и
в ru — возвращается сам ключ (тест находит такие ссылки).

Читается без зависимостей: тот же JSON разбирают PowerShell (ConvertFrom-Json) и bash (python3 -c / jq).
"""
import json
import os
import sys
from pathlib import Path

import company

# Консоль Windows (cp1251/cp866) не знает части символов — печатаем в utf-8, не падаем на значках
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

LANGS = ("ru", "en", "uk")
DEFAULT = "ru"
LOCALES = Path(__file__).resolve().parent / "locales"

_forced = None
_catalogs = {}


def catalog(lang):
    """Каталог языка (словарь); нет файла или он битый — пустой."""
    if lang not in _catalogs:
        try:
            data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        _catalogs[lang] = data if isinstance(data, dict) else {}
    return _catalogs[lang]


def reload():
    """Забыть прочитанные каталоги (после правки файлов)."""
    _catalogs.clear()


def set_lang(lang):
    """Закрепить язык на время процесса (None — снять). Неизвестный язык игнорируется."""
    global _forced
    _forced = lang if lang in LANGS else None


def _valid(value):
    value = str(value or "").strip().lower()
    return value if value in LANGS else None


def current(root=None):
    """Язык вывода. root — папка компании, чья настройка language учитывается вместо компании этого процесса
    (init так выбирает язык ещё не созданной компании)."""
    if _forced:
        return _forced
    lang = _valid(os.environ.get("ORCH_LANG")) or _valid(company.machine_config().get("language"))
    if lang:
        return lang
    try:
        if root is not None:
            data = json.loads((Path(root) / "sho1" / "company.json").read_text(encoding="utf-8-sig"))
            lang = _valid(data.get("language")) if isinstance(data, dict) else None
        else:
            lang = _valid(company.setting("language"))
    except (OSError, ValueError, SystemExit):      # SystemExit — company_root не знает, где компания
        lang = None
    return lang or DEFAULT


def _find(key, lang=None):
    """(язык, значение) первого каталога, где есть ключ; нет нигде — (None, None). lang — язык вместо текущего."""
    for lang in dict.fromkeys((lang or current(), DEFAULT)):
        value = catalog(lang).get(key)
        if value is not None:
            return lang, value
    return None, None


def t(key, **kw):
    """Текст по ключу с подстановками. Нет ключа — сам ключ."""
    return tl(None, key, **kw)


def tl(lang, key, **kw):
    """То же, что t(), но на языке lang (задания агентам идут на языке агента, а не компании). None — как t()."""
    _, text = _find(key, _valid(lang))
    if text is None:
        return key
    if isinstance(text, list):
        text = text[0] if text else key
    return text.format(**kw)


def agent_language(entry=None):
    """Язык общения агента: поле language записи реестра (agents/<имя>.json) → язык компании → ru."""
    lang = _valid(entry.get("language")) if isinstance(entry, dict) else None
    return lang or current()


def variants(key):
    """Значения ключа во всех языках (без повторов и пустых): слова, которые программа узнаёт на любом языке —
    отправитель-владелец в данных шины, адресация «→ владелец». Нет ключа в языке — берётся русский."""
    out = []
    for lang in LANGS:
        v = catalog(lang).get(key) or catalog(DEFAULT).get(key)
        if isinstance(v, str) and v and v not in out:
            out.append(v)
    return tuple(out)


LANG_NAME_KEYS ={"ru": "lang.name.ru", "en": "lang.name.en", "uk": "lang.name.uk"}


def agent_lang_line(lang=None):
    """Строка задания агенту о языке общения (последняя строка каждого задания): на каком языке писать отчёт, итог,
    вопросы и комментарии в трекере; язык самой работы она не задаёт. Язык — язык агента (agent_language)."""
    lang = _valid(lang) or current()
    return tl(lang, "agent.lang_line", language=tl(lang, LANG_NAME_KEYS[lang]))


# Служебные слова первой строки answers/<id>.md (ключи result.word и cant.word каталогов). Программа понимает слова
# всех трёх языков всегда: файл «ИТОГ: …», написанный раньше, читается как прежде; агенту в задании называют слово его языка.
def _words(key):
    return {lang: catalog(lang).get(key) or catalog(DEFAULT).get(key, "") for lang in LANGS}


def result_word(lang=None):
    return t_word("result.word", lang)


def cant_word(lang=None):
    return t_word("cant.word", lang)


def t_word(key, lang=None):
    return _words(key)[_valid(lang) or current()]


def _split_marker(text, words):
    head = str(text or "").lstrip()
    for word in words:
        if word and head[:len(word)].upper() == word.upper() and head[len(word):len(word) + 1] == ":":
            return head[len(word) + 1:]
    return None


def split_result(text):
    """Строка «ИТОГ: …» / «RESULT: …» / «ПІДСУМОК: …» (регистр букв не важен): остаток после двоеточия, иначе None."""
    return _split_marker(text, _words("result.word").values())


def is_cant_answer(text):
    """Первая строка ответа — «НЕ МОГУ ОТВЕТИТЬ» (или её перевод), с двоеточием или без."""
    head = str(text or "").lstrip().upper()
    return any(w and head.startswith(w.upper()) for w in _words("cant.word").values())


def form_index(lang, n):
    """Номер формы слова для числа n."""
    if lang in ("ru", "uk"):
        n10, n100 = n % 10, n % 100
        if n10 == 1 and n100 != 11:
            return 0
        if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
            return 1
        return 2
    return 0 if n == 1 else 1


def tn(key, n, **kw):
    """Форма слова по числу: значение ключа — список форм. Нет ключа — сам ключ."""
    lang, forms = _find(key)
    if forms is None:
        return key
    if not isinstance(forms, list):
        return forms.format(n=n, **kw)
    # в языке меньше форм, чем нужно (частичный перевод): берём последнюю
    idx = min(form_index(lang, n), len(forms) - 1)
    return forms[idx].format(n=n, **kw)


def _cli(args):
    """i18n.py                         — вывести язык (ru|en|uk)
    i18n.py get КЛЮЧ [имя=значение …]  — текст по ключу (для bash: T() { python3 i18n.py get "$@"; }; нет ключа — сам ключ)."""
    if args[:1] == ["get"] and len(args) >= 2:
        kw = dict(a.split("=", 1) for a in args[2:] if "=" in a)
        try:
            print(t(args[1], **kw))
        except (KeyError, IndexError, ValueError):
            print(args[1])            # подстановки не сошлись — ключ виден и в тесте, и в выводе, команда не падает
    else:
        print(current())


if __name__ == "__main__":
    _cli(sys.argv[1:])
