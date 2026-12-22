"""Обновление кода фреймворка на Windows: git pull и решение, нужен ли перезапуск демона.

Без привязки к компании — чтобы проверять во временных репозиториях.
"""
import subprocess
from pathlib import Path


def git_head(repo):
    """Полный хеш HEAD репозитория или "" (нет git, пустой репозиторий)."""
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def is_code_path(rel):
    """Файл фреймворка, который демон или его скрипты загружают в память: всё в orchestrator/ кроме *.md
    (скрипты без расширения, *.py, *.json локалей, *.ps1, *.sh). Документация и docs/ перезапуска не требуют."""
    p = Path(rel.strip())
    return bool(p.parts) and p.parts[0] == "orchestrator" and p.suffix.lower() != ".md"


def code_changed(repo, old, new):
    """Среди файлов, изменённых между коммитами old..new, есть код, требующий перезапуска демона."""
    r = subprocess.run(["git", "-C", str(repo), "diff", "--name-only", f"{old}..{new}"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", check=False)
    return r.returncode == 0 and any(is_code_path(line) for line in r.stdout.splitlines() if line.strip())


def pull_repo(repo, code=False):
    """git pull --ff-only; (старый HEAD, новый HEAD, нужен ли перезапуск). Перезапуск — только для кода
    фреймворка (code=True), если HEAD сменился и среди изменённых файлов есть код."""
    if not (Path(repo) / ".git").exists():
        return "", "", False
    old = git_head(repo)
    subprocess.run(["git", "-C", str(repo), "pull", "--ff-only", "-q"], capture_output=True, check=False)
    new = git_head(repo)
    return old, new, bool(code and old and new and old != new and code_changed(repo, old, new))
