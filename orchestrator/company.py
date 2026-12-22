#!/usr/bin/env python3
"""Где лежит экземпляр компании.

Код фреймворка Ship of One (демон, Пульт, хуки) живёт отдельно от данных компании: реестра агентов
(agents/), входящих (shared/handoff/), отчётов. Экземпляр компании ищется так:
  1. переменная окружения ORCH_COMPANY;
  2. файл настроек машины: ~/.config/company-daemon/company.json (Windows: %APPDATA%\\company-daemon\\company.json),
     поле "root";
  3. старое расположение: код лежит внутри компании (папка над orchestrator/ содержит agents/).
Рабочие файлы демона (журнал, status.json, runs/, отметки) — в <компания>/orchestrator/.

Запуск как программы печатает путь — для shell-скриптов (ctl, Пульт).
"""
import json
import os
import re
import sys
from pathlib import Path

# Консоль Windows (cp1251/cp866) не знает части символов — печатаем в utf-8, не падаем на значках
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

FRAMEWORK = Path(__file__).resolve().parent.parent

if os.name == "nt":
    CONFIG = Path(os.environ.get("APPDATA", Path.home())) / "company-daemon" / "company.json"
else:
    CONFIG = Path.home() / ".config" / "company-daemon" / "company.json"


def company_root():
    env = os.environ.get("ORCH_COMPANY")
    if env:
        return Path(os.path.expanduser(env)).resolve()
    try:
        root = json.loads(CONFIG.read_text(encoding="utf-8-sig")).get("root")
        if root:
            return Path(os.path.expanduser(root)).resolve()
    except (OSError, ValueError, AttributeError):
        pass
    if (FRAMEWORK / "agents").is_dir():
        return FRAMEWORK
    # i18n сам импортирует company: импорт — здесь, лениво. Язык берём без обращения к настройкам компании
    # (они требуют company_root — рекурсия): ORCH_LANG, файл машины, иначе ru
    import i18n
    lang = os.environ.get("ORCH_LANG") or machine_config().get("language")
    sys.exit(i18n.tl(lang if lang in i18n.LANGS else i18n.DEFAULT, "company.err.unknown_root", config=CONFIG))


# Настройки машины, которые относятся к ОДНОЙ компании — той, что названа полем root того же файла
# (хранилище, папки копий). Для любой другой компании на этой машине они не действуют.
COMPANY_SCOPED = ("store", "offsite", "backups")


def data_dir():
    """Папка данных фреймворка на этой машине (не в git компании): копии базы и т. п.
    Mac ~/Library/Application Support/company-daemon, Windows %APPDATA%\\company-daemon,
    остальное ~/.local/share/company-daemon."""
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "company-daemon"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "company-daemon"
    return Path.home() / ".local" / "share" / "company-daemon"


def machine_config():
    """Файл настроек машины целиком (пустой словарь, если его нет или он битый)."""
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


def _same_dir(a, b):
    try:
        return Path(os.path.expanduser(str(a))).resolve() == Path(os.path.expanduser(str(b))).resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def machine_setting(key, default=None, root=None):
    """Настройка ЭТОЙ машины (файл company.json в папке настроек машины): значение, которое у Mac и Windows
    своё, например store — у каждой машины своя база задач и переводится по отдельности.

    Ключи из COMPANY_SCOPED (store, offsite, backups) действуют только для компании из поля root этого же
    файла: root — путь компании, для которой спрашивают (по умолчанию — компания этого процесса). Другая
    компания (или файл без root) их не получает — у неё своя настройка или значение по умолчанию."""
    cfg = machine_config()
    if key in COMPANY_SCOPED:
        want = root if root is not None else company_root()
        if not cfg.get("root") or not _same_dir(cfg["root"], want):
            return default
    return cfg.get(key, default)


_SETTINGS = {}


# Общие для check-separation и release исключения из проверки «слов компании».
# Юридические файлы лицензии называют правообладателя; точный путь в корне, не маска.
SEP_EXEMPT = frozenset({"LICENSE", "NOTICE"})
# Адрес публичного репозитория (https://github.com/<владелец>/ship-of-one) — это ссылка, а не «наше» слово в коде.
PUBLIC_URL = re.compile(r"https://github\.com/[\w.-]+/ship-of-one\b")


def strip_public_url(line):
    return PUBLIC_URL.sub("", line)


def company_file(name):
    """Файл настроек компании для фреймворка: <компания>/sho1/<name>."""
    return company_root() / "sho1" / name


def settings():
    """Настройки компании (<компания>/sho1/company.json): всё, что верно только для неё — имя директора,
    свои запреты чтения и пуша, добавки к текстам агентам, подписи. Нет файла — пустые настройки,
    фреймворк работает на общих значениях."""
    path = company_file("company.json")
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _SETTINGS.get("mtime") != mtime:
        try:
            _SETTINGS.update(mtime=mtime, data=json.loads(path.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError):
            _SETTINGS.update(mtime=mtime, data={})
    return _SETTINGS["data"]


def setting(path, default=None):
    """setting("push_check.forbidden_by_repo", {})"""
    cur = settings()
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


if __name__ == "__main__":
    print(company_root())
