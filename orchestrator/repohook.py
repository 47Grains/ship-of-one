"""Проверка папки проекта и хук pre-push (проверка безопасности перед пушем) — общее для `agent new` и `init`.

Хук — короткая обёртка: сама проверка живёт в hooks/pre_push.py фреймворка и правится в одном месте. Чужой хук
не перезаписывается: сообщаем, как совместить. gitleaks нет — предупреждение, не ошибка.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from i18n import t

CHECK = Path(__file__).resolve().parent / "hooks" / "pre_push.py"
MARK = "# company-security-pre-push"


def git(repo, *args):
    """git в папке repo: (код, вывод)."""
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except FileNotFoundError:
        return 127, t("repohook.git.not_found")
    except subprocess.TimeoutExpired:
        return 124, t("repohook.git.timeout")
    return r.returncode, (r.stdout if r.returncode == 0 else (r.stderr or r.stdout)).strip()


def require_git_repo(repo):
    """Корень git-репозитория проекта или текст ошибки. repo — существующая папка.
    Возвращает (None, ошибка) или (корень, None). Подпапка чужого репозитория не годится: агент работает в корне."""
    repo = Path(repo)
    code, out = git(repo, "rev-parse", "--show-toplevel")
    if code == 127:
        return None, t("repohook.err.git_missing")
    if code != 0:
        return None, t("repohook.err.not_repo", repo=repo)
    if Path(out).resolve() != repo.resolve():
        return None, t("repohook.err.subfolder", repo=repo, top=out)
    return Path(out).resolve(), None


def gitleaks_missing():
    return not (shutil.which("gitleaks") or Path("/opt/homebrew/bin/gitleaks").exists())


def _hook_python():
    """Интерпретатор для хука: на Windows — полный путь к текущему python (python3 там — заглушка Магазина)."""
    return '"' + sys.executable.replace("\\", "/") + '"' if os.name == "nt" else "/usr/bin/env python3"


def _hook_body():
    py = _hook_python()
    return f'#!/bin/sh\n{MARK}\nexec {py} "{CHECK.as_posix()}" "$@"\n'


def combine_hint(hook_file):
    return (t("repohook.hint.combine", hook_file=hook_file) + "\n"
            f'    {_hook_python() if os.name == "nt" else "python3"} "{CHECK.as_posix()}" "$@" || exit 1')


def install_pre_push(repo):
    """Ставит хук в репозиторий. Возвращает (статус, сообщение): installed | present | skipped."""
    repo = Path(repo)
    code, hooks_path = git(repo, "rev-parse", "--git-path", "hooks")
    if code != 0:
        return "skipped", t("repohook.hook.no_hooks_dir", hooks_path=hooks_path)
    hooks_dir = Path(hooks_path)
    if not hooks_dir.is_absolute():
        hooks_dir = repo / hooks_dir
    code, custom = git(repo, "config", "core.hooksPath")
    custom = custom if code == 0 else ""      # код 1 — настройки нет (шум git в stderr не значение)
    hook = hooks_dir / "pre-push"
    if custom:
        target = Path(custom).expanduser()
        target = (target if target.is_absolute() else repo / target) / "pre-push"
        return "skipped", (t("repohook.hook.custom_path", custom=custom) + "\n" + combine_hint(target))
    body = _hook_body()
    if hook.exists():
        try:
            current = hook.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return "skipped", t("repohook.hook.unreadable", hook=hook, exc=exc)
        if MARK not in current:
            return "skipped", (t("repohook.hook.foreign", hook=hook) + "\n" + combine_hint(hook))
        if current == body:
            return "present", t("repohook.hook.present", hook=hook)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook.write_text(body, encoding="utf-8", newline="\n")
    try:
        hook.chmod(0o755)
    except OSError:
        pass
    return "installed", t("repohook.hook.installed", hook=hook)
