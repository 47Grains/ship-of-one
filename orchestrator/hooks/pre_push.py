#!/usr/bin/env python3
"""Проверка перед пушем для всех репозиториев компании.

Git вызывает хук .git/hooks/pre-push, тот передаёт управление сюда.
На вход (stdin) — строки «<local ref> <local sha> <remote ref> <remote sha>».
Проверяются только коммиты, которых ещё нет на удалённом репозитории.

Пуш блокируется, если в этих коммитах есть:
  1. секреты — gitleaks (ключи, токены, пароли; сотни шаблонов);
  2. запрещённые пути — cert, .env, ключи и сертификаты; свои пути компании (push_check);
  3. файлы больше MAX_FILE_MB;
  4. закрытый код компании в открытом репозитории GitHub (push_check.private_code).

Ложные срабатывания gitleaks — в файл исключений компании <компания>/sho1/gitleaksignore
(по одному отпечатку на строку; отпечаток печатается в отчёте).
Обойти проверку можно только `git push --no-verify` и только с «да» владельца.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Консоль Windows (cp1251/cp866) не знает части символов — печатаем в utf-8, не падаем на значках
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

HERE = Path(__file__).resolve().parent
IGNORE_FILE = HERE / "gitleaksignore"   # общий (обычно пустой); у компании — свой, sho1/gitleaksignore


def _company():
    """Настройки и файл исключений компании; компании нет — только общие правила."""
    sys.path.insert(0, str(HERE.parent))
    try:
        import company
        return company.settings(), company.company_file("gitleaksignore")
    except (SystemExit, Exception):
        return {}, None


def _t(key, **kw):
    """Текст сообщения из каталога (orchestrator/locales, ключи push.*). Хук — безопасность: сбой загрузки каталога
    или самого модуля i18n текста не меняет ничего, кроме вида сообщения (ключ и подстановки), проверка и блокировка
    пуша идут как обычно."""
    try:
        sys.path.insert(0, str(HERE.parent))
        from i18n import t
        return t(key, **kw)
    except (Exception, SystemExit):
        return key + "".join(f" {k}={v}" for k, v in kw.items())


SETTINGS, COMPANY_IGNORE = _company()
CHECK = SETTINGS.get("push_check") or {}
MAX_FILE_MB = 10
ZERO = "0" * 40

# Пути, которым не место ни в одном репозитории.
# Вторым членом у встроенных правил — ключ каталога (push.why.*); у правил компании — готовый текст «почему».
_BUILTIN = [
    (r"(^|/)cert/", "push.why.cert"),
    (r"(^|/)\.env$|(^|/)\.env\.(?!example$|sample$|template$)[^/]+$", "push.why.env"),
    (r"\.(pem|p8|p12|pfx|key|keystore|jks|mobileprovision|ovpn)$", "push.why.key"),
    (r"(^|/)id_(rsa|ed25519|ecdsa)(\.pub)?$", "push.why.ssh"),
    (r"(^|/)credentials(\.json)?$|(^|/)service[-_]account.*\.json$", "push.why.credentials"),
]
FORBIDDEN = _BUILTIN + [tuple(x) for x in CHECK.get("forbidden_paths", [])]
BUILTIN_WHY = {why for _, why in _BUILTIN}
# Пути, запрещённые в конкретном репозитории (по имени папки репозитория).
# (настройка компании push_check.forbidden_by_repo: {"<папка>": [["<regex>", "<почему>"], …]})
FORBIDDEN_BY_REPO = {k: [tuple(x) for x in v] for k, v in (CHECK.get("forbidden_by_repo") or {}).items()}
# Код, которому не место в открытом репозитории (настройка push_check.private_code: pattern, why)
_PRIVATE = CHECK.get("private_code") or {}
PRIVATE_CODE = re.compile(_PRIVATE["pattern"], re.I) if _PRIVATE.get("pattern") else None
PRIVATE_WHY = _PRIVATE.get("why")          # нет — слово из каталога (push.why.private) при выводе


def git(*args, check=True):
    r = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def ranges(stdin_lines):
    """Для каждой обновляемой ветки — аргументы rev-list для новых коммитов."""
    out = []
    for line in stdin_lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts
        if local_sha == ZERO:  # удаление ветки — проверять нечего
            continue
        known = subprocess.run(["git", "cat-file", "-e", f"{remote_sha}^{{commit}}"],
                               capture_output=True).returncode == 0
        if remote_sha == ZERO or not known:
            # новая ветка — или удалённая ушла вперёд после нашего fetch и её коммита у нас нет
            # (rev-list падал, отправка шины отклонялась):
            # всё, чего нет ни в одной удалённой
            out.append((local_sha, [local_sha, "--not", "--remotes"]))
        else:
            out.append((local_sha, [f"{remote_sha}..{local_sha}"]))
    return out


def commits_of(rev_args):
    return [c for c in git("rev-list", *rev_args).split() if c]


def changed_files(commits):
    """Файлы, добавленные или изменённые в этих коммитах (без удалённых)."""
    files = set()
    for c in commits:
        out = git("diff-tree", "--no-commit-id", "-r", "--root", "--diff-filter=AMCR",
                  "--name-only", "-z", c)
        files.update(f for f in out.split("\0") if f)
    return files


def blob_sizes(commits):
    """Размер каждого добавленного файла: (путь, коммит) → байты."""
    big = []
    for c in commits:
        out = git("diff-tree", "--no-commit-id", "-r", "--root", "--diff-filter=AMCR", c)
        for line in out.splitlines():
            meta, path = line.split("\t", 1)
            sha = meta.split()[3]
            size = int(git("cat-file", "-s", sha).strip() or 0)
            if size > MAX_FILE_MB * 1024 * 1024:
                big.append((path, c[:8], size))
    return big


def run_gitleaks(rev_args):
    exe = shutil.which("gitleaks") or "/opt/homebrew/bin/gitleaks"
    if not os.path.exists(exe):
        return [_t("push.gitleaks_missing")]
    log_opts = " ".join(rev_args)
    cmd = [exe, "git", ".", "--no-banner", "--redact", "--exit-code", "1",
           f"--log-opts={log_opts}"]
    ignore = _merged_ignore()
    if ignore:
        cmd.append(f"--gitleaks-ignore-path={ignore}")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode == 0:
        return []
    report = (r.stdout + r.stderr).strip()
    return [_t("push.gitleaks_found", report=report)]


def _merged_ignore():
    """Общий и компанейский файлы исключений — одним временным файлом (gitleaks берёт один)."""
    parts = [f for f in (IGNORE_FILE, COMPANY_IGNORE) if f and Path(f).exists()]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    import tempfile
    tmp = tempfile.NamedTemporaryFile("w", suffix=".gitleaksignore", delete=False, encoding="utf-8")
    for f in parts:
        tmp.write(Path(f).read_text(encoding="utf-8") + "\n")
    tmp.close()
    return tmp.name


def repo_is_public():
    """True — открытый репозиторий GitHub; None — не GitHub или узнать не удалось."""
    url = git("remote", "get-url", "origin", check=False).strip()
    # Bitbucket: закрытые репозитории; открытость не проверяется.
    if "bitbucket.org" in url:
        return False
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", url)
    if not m or not shutil.which("gh"):
        return None
    r = subprocess.run(["gh", "repo", "view", m.group(1), "--json", "visibility",
                        "--jq", ".visibility"], capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return None
    return r.stdout.strip() == "PUBLIC"


def main():
    repo_root = Path(git("rev-parse", "--show-toplevel").strip())
    repo_name = repo_root.name
    problems = []
    lines = sys.stdin.read().splitlines()
    for local_sha, rev_args in ranges(lines):
        commits = commits_of(rev_args)
        if not commits:
            continue
        files = changed_files(commits)

        rules = FORBIDDEN + FORBIDDEN_BY_REPO.get(repo_name, [])
        for f in sorted(files):
            for pattern, why in rules:
                if re.search(pattern, f):
                    problems.append(_t("push.err.forbidden", path=f, why=_t(why) if why in BUILTIN_WHY else why))
                    break

        for path, c, size in blob_sizes(commits):
            problems.append(_t("push.err.big", path=path, mb=f"{size / 1024 / 1024:.1f}", commit=c, limit=MAX_FILE_MB))

        private = sorted(f for f in files if PRIVATE_CODE and PRIVATE_CODE.search(f))
        if private:
            public = repo_is_public()
            why = PRIVATE_WHY or _t("push.why.private")
            if public:
                problems.append(_t("push.err.private_public", why=why,
                                   files=", ".join(private[:5]) + (" …" if len(private) > 5 else "")))
            elif public is None:
                problems.append(_t("push.err.private_unknown", why=why, files=", ".join(private[:5])))

        problems += run_gitleaks(rev_args)

    if problems:
        print(f"\n✋ {_t('push.stopped', repo=repo_name)}\n", file=sys.stderr)
        for p in problems:
            print(f"  • {p}", file=sys.stderr)
        print("\n" + _t("push.hint", ignore=COMPANY_IGNORE or IGNORE_FILE) + "\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # сломанная проверка не должна молча пропускать пуш
        print(f"\n✋ {_t('push.crashed', err=e)}\n", file=sys.stderr)
        sys.exit(1)
