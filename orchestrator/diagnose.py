#!/usr/bin/env python3
"""Самодиагностика фреймворка: что работает, а что надо донастроить.

Команда `orchestrator/doctor` и быстрый проход демона при старте — одна и та же проверка. Модуль ничего не
меняет в компании (кроме apply_fixes, которую вызывает только `doctor --fix`) и не ходит в сеть.

Каждая проверка — словарь:
    section   раздел («Окружение», «Компания», …)
    id        короткий код проверки («env.claude»), по нему проверки различают тесты и Пульт
    status    ok | info | warn | error | skip
              ok — работает; info — справка, действий не требует; warn — стоит донастроить;
              error — не работает; skip — проверить здесь нельзя (причина в detail)
    title     что проверяли (человеческими словами)
    detail    что нашли
    action    что сделать, простыми словами, с готовой командой, если она есть (только для warn и error)

Готовое: run_checks(root, quick=False, self_daemon=False) → список проверок; summary(checks) → итог и код выхода.
quick — без запуска claude, без check-separation: быстрый проход демона. self_daemon — проверку делает сам
демон (его запуск не проверяется).

Все тексты для человека (разделы, title, detail, action) — в каталогах orchestrator/locales по ключам diag.*;
язык выбирает i18n. Идентификаторы проверок и статусы не переводятся.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backups  # noqa: E402
import company  # noqa: E402
import taskstore  # noqa: E402
from i18n import t, tn  # noqa: E402

FRAMEWORK = HERE.parent
SECTION_KEYS = ("diag.section.env", "diag.section.company", "diag.section.agents", "diag.section.tasks",
                "diag.section.daemon", "diag.section.backups", "diag.section.hooks", "diag.section.bus")

STATUS_FRESH = 120            # status.json демона обновляется каждый проход (10 с); старше — демон завис
BACKUP_LATEST_MAX = 3600      # свежая копия базы — не старше часа
OFFSITE_MAX = 86400           # внешняя копия — не старше суток
BUS_EXCHANGE_MAX = 1200       # обмен с шиной — не реже раза в 20 минут
LOG_WINDOW = 6 * 3600         # ошибки журнала — за последние 6 часов
TASK_TIMEOUT = 3600           # как в демоне: секунд на задачу
TASK_TIMEOUT_MAX = 4 * 3600
TASK_GRACE = 600              # запас сверх лимита, прежде чем считать задачу зависшей
HOOK_MARK = "company-security-pre-push"


def sections():
    """Названия разделов на текущем языке, в порядке таблицы."""
    return tuple(t(k) for k in SECTION_KEYS)


def __getattr__(name):
    if name == "SECTIONS":              # прежнее имя: кортеж названий разделов (язык берётся при обращении)
        return sections()
    raise AttributeError(name)


def log_error_words():
    """Слова ошибок в журнале демона — на языке журнала (регулярное выражение из каталога)."""
    return re.compile(t("diag.match.log_errors"), re.I)


def chk(section, cid, status, title, detail="", action=""):
    return {"section": section, "id": cid, "status": status, "title": title, "detail": detail,
            "action": action if status in ("warn", "error") else ""}


def now():
    return datetime.now().astimezone()


def age_seconds(iso):
    """Возраст отметки времени в секундах (None — не разобрать)."""
    try:
        stamp = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return (now() - stamp).total_seconds()


def span(sec):
    sec = int(max(sec, 0))
    if sec < 90:
        return t("diag.span.sec", n=sec)
    if sec < 5400:
        return t("diag.span.min", n=round(sec / 60))
    if sec < 2 * 86400:
        return t("diag.span.hour", n=round(sec / 3600))
    return t("diag.span.day", n=round(sec / 86400))


def mtime_age(path):
    try:
        return datetime.now().timestamp() - Path(path).stat().st_mtime
    except OSError:
        return None


def run(cmd, timeout=30, env=None, cwd=None, merge=True):
    """(код, вывод) команды; код None — не запустилась или не уложилась во время.
    merge=False — только стандартный вывод (когда его разбирают: пути, адреса); иначе к нему добавлен stderr
    без служебного шума системного git (на Mac в песочнице он жалуется на кеш xcrun)."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env, cwd=cwd)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    text = p.stdout.decode("utf-8", "replace")
    if merge:
        err = "\n".join(ln for ln in p.stderr.decode("utf-8", "replace").splitlines()
                        if not ln.startswith("git: error: couldn't create cache file"))
        text += "\n" + err
    return p.returncode, text.strip()


def expand(p):
    return Path(os.path.expanduser(str(p)))


def short(p):
    s = str(p)
    home = str(Path.home())
    return "~" + s[len(home):] if s.startswith(home) else s


def read_json(path):
    """(данные, ошибка): файл читается и это объект JSON."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return None, t("diag.json.unreadable", err=exc.strerror or exc)
    except ValueError as exc:
        return None, t("diag.json.invalid", err=exc)
    if not isinstance(data, dict):
        return None, t("diag.json.not_object")
    return data, None


class Ctx:
    def __init__(self, root, quick=False, self_daemon=False):
        self.root = Path(root)
        self.quick = quick
        self.self_daemon = self_daemon
        self.machine = taskstore.machine_name()
        self.windows = os.name == "nt"
        self.inbox, self.log, self.answers = taskstore.stores_for(self.root, self.machine)
        self.status_file = self.root / "orchestrator" / "status.json"
        self._status = None
        self._registry = None

    def env(self):
        """Окружение для сценариев фреймворка, которые мы зовём подпроцессом: та же компания и машина."""
        e = dict(os.environ)
        e["ORCH_COMPANY"] = str(self.root)
        e["ORCH_MACHINE"] = self.machine
        return e

    def status(self):
        """status.json демона (словарь) или None."""
        if self._status is None:
            data, _ = read_json(self.status_file)
            self._status = data or {}
        return self._status or None

    def registry(self):
        """Реестр агентов: (список (имя файла, запись), проблемы чтения)."""
        if self._registry is None:
            rows, bad = [], []
            for f in sorted((self.root / "agents").glob("*.json")):
                data, err = read_json(f)
                if err:
                    bad.append(f"{f.name}: {err}")
                else:
                    rows.append((f.stem, data))
            self._registry = (rows, bad)
        return self._registry

    def local_agents(self):
        """Живые агенты этой машины: (имя, запись, папка)."""
        out = []
        for stem, e in self.registry()[0]:
            if e.get("status", "active") not in ("active", "paused"):
                continue
            if e.get("machine", "mac") != self.machine or not e.get("repo"):
                continue
            out.append((stem, e, expand(e["repo"])))
        return out


def act(ctx, key, key_win):
    """Совет «что сделать»: на Windows нет orchestrator/ctl (он только для Mac) — там отдельный текст (ключ *_win)."""
    return win_t(ctx, key_win) if ctx.windows else t(key)


def win_t(ctx, key):
    """Текст для Windows: {ctl} — команда остановки/запуска демона (daemonctl.py), {log} — полный путь к журналу демона."""
    import daemonctl
    return t(key, ctl=daemonctl.command(), log=str(ctx.root / "orchestrator" / "daemon.log"))


def store_kind_source(ctx):
    """(вид хранилища, откуда выбрано)."""
    kind = taskstore.store_kind(ctx.root, ctx.inbox, ctx.log)
    if os.environ.get("ORCH_STORE"):
        return kind, t("diag.store.src.env")
    if company.machine_setting("store", root=ctx.root):
        return kind, t("diag.store.src.machine", path=short(company.CONFIG))
    data, _ = read_json(ctx.root / "sho1" / "company.json")
    if data and data.get("store"):
        return kind, t("diag.store.src.company")
    if taskstore.db_path(ctx.root).exists():
        return kind, t("diag.store.src.default_db")
    if kind == "files":
        return kind, t("diag.store.src.default_files")
    return kind, t("diag.store.src.default_new")


# ---------------------------------------------------------------- Окружение

def check_env(ctx):
    S = t("diag.section.env")
    out = []
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if v < (3, 9):
        out.append(chk(S, "env.python", "error", t("diag.env.python.title"), t("diag.env.python.old", ver=ver),
                       t("diag.env.python.old_action")))
    else:
        out.append(chk(S, "env.python", "ok", t("diag.env.python.title"), t("diag.env.python.ok", ver=ver)))

    claude = shutil.which("claude")
    claude_title = t("diag.env.claude.title")
    if not claude:
        out.append(chk(S, "env.claude", "error", claude_title, t("diag.env.claude.missing"),
                       t("diag.env.claude.missing_action")))
    elif ctx.quick:
        out.append(chk(S, "env.claude", "ok", claude_title, t("diag.env.claude.quick", path=short(claude))))
    else:
        code, text = run([claude, "--version"], timeout=30)
        if code == 0:
            out.append(chk(S, "env.claude", "ok", claude_title,
                           f"{text.splitlines()[0] if text else t('diag.env.claude.runs')}"))
        else:
            out.append(chk(S, "env.claude", "error", claude_title,
                           t("diag.env.claude.broken_why", path=short(claude), last=text.splitlines()[-1])
                           if text else t("diag.env.claude.broken", path=short(claude)),
                           t("diag.env.claude.broken_action")))

    git = shutil.which("git")
    if not git:
        out.append(chk(S, "env.git", "error", t("diag.env.git.title"), t("diag.env.git.missing"),
                       t("diag.env.git.missing_action")))
    else:
        code, text = run([git, "--version"], timeout=15)
        out.append(chk(S, "env.git", "ok" if code == 0 else "error", t("diag.env.git.title"),
                       text.splitlines()[0] if text else t("diag.word.found"),
                       "" if code == 0 else t("diag.env.git.broken_action")))

    try:
        out.append(chk(S, "env.sqlite", "ok", t("diag.env.sqlite.title"), t("diag.env.sqlite.ok", ver=sqlite3.sqlite_version)))
    except Exception as exc:    # pragma: no cover — без sqlite3 сюда не дойдём
        out.append(chk(S, "env.sqlite", "error", t("diag.env.sqlite.title"), str(exc), t("diag.env.sqlite.action")))

    if shutil.which("gitleaks"):
        out.append(chk(S, "env.gitleaks", "ok", t("diag.env.gitleaks.title"), t("diag.word.found")))
    else:
        out.append(chk(S, "env.gitleaks", "warn", t("diag.env.gitleaks.title"), t("diag.word.not_found"),
                       t("diag.env.gitleaks.action")))

    if sys.platform == "darwin":
        if shutil.which("sandbox-exec") or Path("/usr/bin/sandbox-exec").exists():
            out.append(chk(S, "env.sandbox", "ok", t("diag.env.sandbox.title"), t("diag.word.present")))
        else:
            out.append(chk(S, "env.sandbox", "warn", t("diag.env.sandbox.title"), t("diag.word.not_found"),
                           t("diag.env.sandbox.action")))
    elif ctx.windows:
        pyw = Path(sys.executable).with_name("pythonw.exe")
        if pyw.exists():
            out.append(chk(S, "env.pythonw", "ok", t("diag.env.pythonw.title"), short(pyw)))
        else:
            out.append(chk(S, "env.pythonw", "warn", t("diag.env.pythonw.title"), t("diag.env.pythonw.missing"),
                           t("diag.env.pythonw.action")))
        if shutil.which("powershell") or shutil.which("pwsh"):
            out.append(chk(S, "env.powershell", "ok", t("diag.env.powershell.title"), t("diag.word.present")))
        else:
            out.append(chk(S, "env.powershell", "warn", t("diag.env.powershell.title"), t("diag.word.not_found"),
                           t("diag.env.powershell.action")))
    else:
        out.append(chk(S, "env.sandbox", "skip", t("diag.env.sandbox_other.title"),
                       t("diag.env.sandbox_other.skip", platform=sys.platform)))
    return out


# ---------------------------------------------------------------- Компания

def check_company(ctx):
    S = t("diag.section.company")
    out = []
    cfg = company.CONFIG
    mtitle = t("diag.company.machine.title")
    if cfg.exists():
        data, err = read_json(cfg)
        if err:
            out.append(chk(S, "company.machine", "error", mtitle, f"{short(cfg)}: {err}",
                           t("diag.company.machine.bad_action")))
        else:
            root = data.get("root")
            if not root:
                out.append(chk(S, "company.machine", "warn", mtitle, t("diag.company.machine.no_root", cfg=short(cfg)),
                               t("diag.company.machine.no_root_action")))
            elif not expand(root).is_dir():
                out.append(chk(S, "company.machine", "error", mtitle,
                               t("diag.company.machine.root_gone", root=root),
                               t("diag.company.machine.root_gone_action", cfg=short(cfg))))
            else:
                out.append(chk(S, "company.machine", "ok", mtitle, t("diag.company.machine.ok", cfg=short(cfg), root=root)))
    elif os.environ.get("ORCH_COMPANY"):
        out.append(chk(S, "company.machine", "info", mtitle, t("diag.company.machine.env_only")))
    else:
        out.append(chk(S, "company.machine", "warn", mtitle, t("diag.company.machine.absent", cfg=short(cfg)),
                       t("diag.company.machine.absent_action", cfg=short(cfg), root=ctx.root)))

    rtitle = t("diag.company.root.title")
    if not ctx.root.is_dir():
        out.append(chk(S, "company.root", "error", rtitle, t("diag.company.root.missing", root=ctx.root),
                       t("diag.company.root.missing_action")))
        return out
    if not (ctx.root / "agents").is_dir():
        out.append(chk(S, "company.root", "error", rtitle, t("diag.company.root.no_agents", root=short(ctx.root)),
                       t("diag.company.root.no_agents_action")))
    else:
        out.append(chk(S, "company.root", "ok", rtitle, short(ctx.root)))

    path = ctx.root / "sho1" / "company.json"
    stitle = t("diag.company.settings.title")
    if not path.exists():
        out.append(chk(S, "company.settings", "info", stitle, t("diag.company.settings.absent")))
    else:
        _, err = read_json(path)
        if err:
            out.append(chk(S, "company.settings", "error", stitle, err,
                           t("diag.company.settings.bad_action", path=short(path))))
        else:
            out.append(chk(S, "company.settings", "ok", stitle, t("diag.company.settings.ok")))

    sep = HERE / "check-separation"
    ptitle = t("diag.company.separation.title")
    if ctx.quick:
        pass
    elif not (FRAMEWORK / ".git").exists() or not sep.exists():
        out.append(chk(S, "company.separation", "skip", ptitle, t("diag.company.separation.no_git")))
    else:
        code, text = run([sys.executable, str(sep)], timeout=120, env=ctx.env())
        if code == 0:
            out.append(chk(S, "company.separation", "ok", ptitle, t("diag.company.separation.ok")))
        elif code is not None and re.search(t("diag.match.no_wordlist"), text):
            out.append(chk(S, "company.separation", "warn", ptitle, t("diag.company.separation.no_list"),
                           t("diag.company.separation.no_list_action")))
        else:
            first = "; ".join(text.splitlines()[:3]) if text else t("diag.company.separation.not_started")
            out.append(chk(S, "company.separation", "error", ptitle, t("diag.company.separation.found", first=first),
                           t("diag.company.separation.found_action")))
    return out


# ---------------------------------------------------------------- Агенты

def check_registry(ctx):
    S = t("diag.section.agents")
    out = []
    agents_dir = ctx.root / "agents"
    rtitle = t("diag.agents.registry.title")
    if not agents_dir.is_dir():
        return [chk(S, "agents.registry", "skip", rtitle, t("diag.agents.registry.no_dir"))]
    rows, bad = ctx.registry()
    problems = list(bad)

    # повторы имён: файл Coder.json и coder.json, или одно поле name в двух файлах
    seen = {}
    for stem, e in rows:
        for nm in {stem.lower(), str(e.get("name", stem)).lower()}:
            seen.setdefault(nm, set()).add(stem)
    for nm, files in sorted(seen.items()):
        if len(files) > 1:
            problems.append(t("diag.agents.registry.dup", name=nm, files=", ".join(sorted(files))))

    # проверка реестра самим реестром: не дублируем её, а вызываем (папки, ссылки, inbox)
    agent = HERE / "agent"
    code, text = run([sys.executable, str(agent), "check", "--json"], timeout=90, env=ctx.env())
    reported = None
    if code in (0, 1):
        for line in text.splitlines():      # к выводу дописан stderr: объект — первая строка с «{»
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                except ValueError:
                    break
                if isinstance(data, dict) and isinstance(data.get("problems"), list):
                    reported = [str(p) for p in data["problems"]]
                break
    if reported is not None:
        problems += reported
    else:
        # Сама проверка упала (например, кодировка консоли): это не ошибка реестра, чинить реестр не нужно
        last = text.splitlines()[-1] if text else t("diag.agents.run.not_started")
        out.append(chk(S, "agents.registry.run", "warn", t("diag.agents.run.title"),
                       t("diag.agents.run.failed", last=last),
                       t("diag.agents.run.action")))

    # то, чего agent check не смотрит: репозиторий агента — это git, и рабочая ветка из реестра в нём есть
    git_bad = []
    for name, e, repo in ctx.local_agents():
        if not repo.is_dir():
            continue                                    # «нет папки» уже сказал agent check
        if not (repo / ".git").exists():
            git_bad.append(t("diag.agents.registry.not_git", name=name, repo=short(repo)))
            continue
        branch = e.get("branch")
        if branch:
            code, _ = run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                          timeout=15)
            if code != 0:
                git_bad.append(t("diag.agents.registry.no_branch", name=name, repo=short(repo), branch=branch))
    problems += git_bad
    n = len(ctx.local_agents())
    if not problems:
        out.append(chk(S, "agents.registry", "ok", rtitle, t("diag.agents.registry.ok", rows=len(rows), n=n)))
    else:
        shown = "\n".join(f"  · {p}" for p in problems[:10]) + (
            "\n" + t("diag.agents.registry.more", n=len(problems) - 10) if len(problems) > 10 else "")
        out.append(chk(S, "agents.registry", "error", rtitle, t("diag.agents.registry.problems", n=len(problems), shown=shown),
                       t("diag.agents.registry.action")))
    return out


# ---------------------------------------------------------------- Задачи

def _open_ro(path):
    """Соединение только для чтения. Рядом с живой базой нет -wal — immutable (ничего не создаём); есть — mode=ro."""
    path = Path(path)
    wal = path.with_name(path.name + "-wal")
    flag = "mode=ro" if wal.exists() else "mode=ro&immutable=1"
    c = sqlite3.connect(f"file:{path.as_posix()}?{flag}", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


def work_dirs(ctx):
    """Рабочие папки демона — те же, что создаёт ensure_work_dirs при его запуске."""
    return [ctx.root / "orchestrator", ctx.root / "orchestrator" / "runs", ctx.answers, ctx.inbox]


def _task_limit(task):
    lim = (task.get("payload") or {}).get("timeout_s")
    return min(int(lim), TASK_TIMEOUT_MAX) if isinstance(lim, int) and lim > 0 else TASK_TIMEOUT


def _stuck(items):
    """items — (id, агент, с какого времени в работе, лимит секунд) → строки о зависших."""
    out = []
    for tid, to, since, limit in items:
        age = age_seconds(since)
        if age is not None and age > limit + TASK_GRACE:
            out.append(t("diag.store.stuck.item", tid=tid, to=to, age=span(age), limit=span(limit)))
    return out


def check_store(ctx):
    S = t("diag.section.tasks")
    out = []
    missing = [d for d in work_dirs(ctx) if not d.is_dir()]
    if missing:
        out.append(chk(S, "store.dirs", "warn", t("diag.store.dirs.title"),
                       t("diag.store.dirs.missing", list=", ".join(short(d) for d in missing)),
                       t("diag.store.dirs.action")))
    else:
        out.append(chk(S, "store.dirs", "ok", t("diag.store.dirs.title"), t("diag.store.dirs.ok")))

    try:
        kind, source = store_kind_source(ctx)
    except taskstore.TaskError as exc:
        return out + [chk(S, "store.kind", "error", t("diag.store.kind.title"), str(exc),
                          t("diag.store.kind.action"))]
    out.append(chk(S, "store.kind", "ok", t("diag.store.kind.title"), t("diag.store.kind.ok", kind=kind, source=source)))

    stuck = []
    blocked = []                    # (id, когда создана)
    dbtitle = t("diag.store.db.title")
    if kind == "sqlite":
        db = taskstore.db_path(ctx.root)
        if not db.exists():
            out.append(chk(S, "store.db", "info", dbtitle, t("diag.store.db.absent", db=short(db))))
        else:
            conn = None
            try:
                conn = _open_ro(db)
                rows = [r[0] for r in conn.execute("PRAGMA integrity_check")]
                if rows != ["ok"]:
                    out.append(chk(S, "store.db", "error", dbtitle,
                                   t("diag.store.db.corrupt", rows="; ".join(map(str, rows[:3]))),
                                   act(ctx, "diag.store.db.corrupt_action", "diag.store.db.corrupt_action_win")))
                else:
                    counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
                    total = sum(counts.values())
                    if counts.get("processing"):
                        detail = t("diag.store.db.ok_busy", db=short(db), total=total, proc=counts["processing"],
                                   pend=counts.get("pending", 0))
                    else:
                        detail = t("diag.store.db.ok", db=short(db), total=total)
                    out.append(chk(S, "store.db", "ok", dbtitle, detail))
                items = []
                for r in conn.execute("SELECT id, to_agent, updated_at, body FROM tasks WHERE status='processing'"):
                    try:
                        body = json.loads(r["body"])
                    except ValueError:
                        body = {}
                    items.append((r["id"], r["to_agent"], r["updated_at"], _task_limit(body)))
                stuck = _stuck(items)
                blocked = [(r["id"], r["created_at"]) for r in
                           conn.execute("SELECT id, created_at FROM tasks WHERE status='blocked'")]
            except sqlite3.Error as exc:
                out.append(chk(S, "store.db", "error", dbtitle, t("diag.store.db.open_error", err=exc),
                               t("diag.store.db.open_error_action")))
            finally:
                if conn is not None:
                    conn.close()
    else:
        ftitle = t("diag.store.files.title")
        try:
            st = taskstore.FileStore(ctx.inbox, ctx.log)
            items = []
            for ref in st.find(status="processing", ref=True):
                age = mtime_age(ref.path)
                if age is not None:
                    since = datetime.fromtimestamp(datetime.now().timestamp() - age).astimezone().isoformat()
                    try:
                        limit = _task_limit(taskstore.FileStore._load(ref.path))
                    except taskstore.TaskError:
                        limit = TASK_TIMEOUT
                    items.append((ref.id, ref.to, since, limit))
            stuck = _stuck(items)
            blocked = [(t_.get("id"), t_.get("created_at")) for t_ in st.find(status="blocked")]
            out.append(chk(S, "store.db", "ok", ftitle, t("diag.store.files.ok", path=short(ctx.inbox))))
        except (OSError, taskstore.TaskError) as exc:
            out.append(chk(S, "store.db", "error", ftitle, t("diag.store.files.error", err=exc),
                           t("diag.store.files.error_action")))
    if stuck:
        out.append(chk(S, "store.stuck", "warn", t("diag.store.stuck.title"), "\n".join(f"  · {s}" for s in stuck[:8]),
                       act(ctx, "diag.store.stuck.action", "diag.store.stuck.action_win")))
    else:
        out.append(chk(S, "store.stuck", "ok", t("diag.store.stuck.title"), t("diag.word.none")))

    if blocked:
        blocked.sort(key=lambda b: (str(b[1] or "~"), str(b[0])))
        oldest = blocked[0]
        since = str(oldest[1] or "")[:10] or t("diag.word.unknown_when")
        out.append(chk(S, "store.blocked", "warn", t("diag.store.blocked.title"),
                       t("diag.store.blocked.detail", n=len(blocked), since=since, id=oldest[0]),
                       t("diag.store.blocked.action")))
    else:
        out.append(chk(S, "store.blocked", "ok", t("diag.store.blocked.title"), t("diag.word.none")))

    rejected, broken = taskstore.scan_inbox(ctx.inbox)      # приёмник обходит только taskstore
    if rejected or broken:
        lines = ([t("diag.store.inbox.rejected", name=n) for n in rejected[:6]]
                 + [t("diag.store.inbox.broken", name=n) for n in broken[:6]])
        out.append(chk(S, "store.inbox", "warn", t("diag.store.inbox.title"),
                       t("diag.store.inbox.junk", rejected=len(rejected), broken=len(broken), lines="\n".join(lines)),
                       t("diag.store.inbox.action")))
    else:
        out.append(chk(S, "store.inbox", "ok", t("diag.store.inbox.title"), t("diag.store.inbox.ok")))
    return out


# ---------------------------------------------------------------- Демон

def _autostart(ctx):
    S = t("diag.section.daemon")
    title = t("diag.daemon.autostart.title")
    if ctx.windows:
        code, _ = run(["schtasks", "/Query", "/TN", "Company daemon"], timeout=20)
        if code is None:
            return chk(S, "daemon.autostart", "skip", title, t("diag.daemon.autostart.win_no_answer"))
        wd, _ = run(["schtasks", "/Query", "/TN", "Company daemon watchdog"], timeout=20)
        if code == 0 and wd == 0:
            return chk(S, "daemon.autostart", "ok", title, t("diag.daemon.autostart.win_ok"))
        if code == 0:
            return chk(S, "daemon.autostart", "warn", title, t("diag.daemon.autostart.win_no_watchdog"),
                       t("diag.daemon.autostart.win_no_watchdog_action"))
        return chk(S, "daemon.autostart", "warn", title, t("diag.daemon.autostart.win_none"),
                   t("diag.daemon.autostart.win_none_action"))
    if sys.platform == "darwin":
        folder = Path.home() / "Library" / "LaunchAgents"
        if not folder.is_dir():
            return chk(S, "daemon.autostart", "warn", title, t("diag.daemon.autostart.mac_none"),
                       t("diag.daemon.autostart.mac_none_action"))
        try:
            found = [p.name for p in sorted(folder.glob("*.plist"))
                     if "daemon.py" in p.read_text(encoding="utf-8", errors="replace")]
        except OSError as exc:
            return chk(S, "daemon.autostart", "skip", title,
                       t("diag.daemon.autostart.mac_unreadable", folder=short(folder), err=exc.strerror or exc))
        if found:
            return chk(S, "daemon.autostart", "ok", title, t("diag.daemon.autostart.mac_ok", names=", ".join(found)))
        return chk(S, "daemon.autostart", "warn", title, t("diag.daemon.autostart.mac_none"),
                   t("diag.daemon.autostart.mac_none_action"))
    return chk(S, "daemon.autostart", "skip", title, t("diag.daemon.autostart.other", platform=sys.platform))


def check_daemon(ctx):
    S = t("diag.section.daemon")
    out = []
    rtitle = t("diag.daemon.running.title")
    start_hint = win_t(ctx, "diag.daemon.running.hint_win") if ctx.windows else t("diag.daemon.running.hint_unix")
    if ctx.self_daemon:
        out.append(chk(S, "daemon.running", "ok", rtitle, t("diag.daemon.running.self")))
    else:
        lock = ctx.root / "orchestrator" / "daemon.lock"
        try:
            pid = int(lock.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            pid = None
        if pid is None or not backups.pid_alive(pid):
            out.append(chk(S, "daemon.running", "error", rtitle,
                           t("diag.daemon.running.down_lock", pid=pid) if pid else t("diag.daemon.running.down"),
                           t("diag.daemon.running.down_action", hint=start_hint)))
        else:
            st = ctx.status()
            upd = age_seconds(st.get("updated")) if st else None
            if st is None:
                out.append(chk(S, "daemon.running", "warn", rtitle, t("diag.daemon.running.no_status", pid=pid),
                               act(ctx, "diag.daemon.running.no_status_action", "diag.daemon.running.no_status_action_win")))
            elif upd is None or upd > STATUS_FRESH:
                out.append(chk(S, "daemon.running", "warn", rtitle,
                               t("diag.daemon.running.stale", pid=pid,
                                 age=span(upd) if upd is not None else t("diag.word.unknown_when")),
                               act(ctx, "diag.daemon.running.stale_action", "diag.daemon.running.stale_action_win")))
            else:
                out.append(chk(S, "daemon.running", "ok", rtitle, t("diag.daemon.running.ok", pid=pid, age=span(upd))))

    log = ctx.root / "orchestrator" / "daemon.log"
    try:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
    except OSError:
        tail = None
    if tail is None:
        out.append(chk(S, "daemon.log", "info", t("diag.daemon.log.title"), t("diag.daemon.log.absent")))
    else:
        errs = []
        words = log_error_words()
        for line in tail:
            age = age_seconds(line[:25])
            if age is not None and age <= LOG_WINDOW and words.search(line[26:]):
                errs.append(line)
        if errs:
            last = "\n".join("  · " + e[:200] for e in errs[-3:])
            out.append(chk(S, "daemon.log", "warn", t("diag.daemon.log.errors_title"),
                           t("diag.daemon.log.errors", window=span(LOG_WINDOW), n=len(errs), last=last),
                           act(ctx, "diag.daemon.log.errors_action", "diag.daemon.log.errors_action_win")))
        else:
            out.append(chk(S, "daemon.log", "ok", t("diag.daemon.log.errors_title"),
                           t("diag.daemon.log.ok", window=span(LOG_WINDOW))))
    out.append(_autostart(ctx))
    return out


# ---------------------------------------------------------------- Резервные копии

def cloud_folders():
    """Папки облаков, которые уже есть на этой машине (только существующие; с API облаков не работаем)."""
    home = Path.home()
    cand = []
    if sys.platform == "darwin":
        cs = home / "Library" / "CloudStorage"
        try:
            cand += sorted(p for p in cs.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            pass
        cand += [home / "Library" / "Mobile Documents" / "com~apple~CloudDocs", home / "Dropbox"]
    elif os.name == "nt":
        for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            if os.environ.get(var):
                cand.append(Path(os.environ[var]))
        try:
            cand += sorted(p for p in home.iterdir() if p.is_dir() and re.match(r"(OneDrive|Dropbox|Google Drive)", p.name))
        except OSError:
            pass
        cand += [home / "Google Drive", home / "Dropbox"]
    else:
        cand += [home / "Dropbox", home / "Google Drive", home / "OneDrive"]
    out, seen = [], set()
    for p in cand:
        try:
            ok = p.is_dir()
        except OSError:
            ok = False
        if ok and str(p) not in seen:
            seen.add(str(p))
            out.append(p)
    return out


def check_backups(ctx):
    S = t("diag.section.backups")
    try:
        kind, _ = store_kind_source(ctx)
    except taskstore.TaskError:
        return [chk(S, "backups.latest", "skip", t("diag.backups.skip_title"), t("diag.backups.skip_unknown"))]
    if kind != "sqlite":
        return [chk(S, "backups.latest", "skip", t("diag.backups.skip_title"), t("diag.backups.skip_files"))]
    out = []
    st = backups.status(ctx.root)
    daemon_st = ctx.status() or {}
    check = (daemon_st.get("backups") or {}).get("check")
    db_exists = taskstore.db_path(ctx.root).exists()

    ages = {g: age_seconds(st.get(g)) for g in backups.GENERATIONS}
    detail_gen = ", ".join(f"{g}: {st[g][:16].replace('T', ' ') if st.get(g) else t('diag.word.none')}" for g in backups.GENERATIONS)
    ltitle = t("diag.backups.latest.title")
    if check and check.get("ok") is False:
        out.append(chk(S, "backups.latest", "error", ltitle,
                       t("diag.backups.latest.check_failed", err=check.get("error", ""), gen=detail_gen),
                       t("diag.backups.latest.check_failed_action")))
    elif ages["latest"] is None:
        out.append(chk(S, "backups.latest", "warn" if db_exists else "info", ltitle,
                       t("diag.backups.latest.none_folder", folder=short(st["folder"])) if db_exists
                       else t("diag.backups.latest.none_nodb"),
                       t("diag.backups.latest.none_action")))
    elif ages["latest"] > BACKUP_LATEST_MAX:
        out.append(chk(S, "backups.latest", "warn", ltitle,
                       t("diag.backups.latest.old", age=span(ages["latest"]), gen=detail_gen),
                       t("diag.backups.latest.old_action")))
    else:
        out.append(chk(S, "backups.latest", "ok", ltitle, t("diag.backups.latest.ok", age=span(ages["latest"]), gen=detail_gen)))

    clouds = cloud_folders()
    cloud_hint = (t("diag.backups.cloud_hint_found", list=", ".join(short(c) for c in clouds))
                  if clouds else t("diag.backups.cloud_hint_none"))
    otitle = t("diag.backups.offsite.title")
    off = st.get("offsite_folder")
    if not off:
        out.append(chk(S, "backups.offsite", "warn", otitle, t("diag.backups.offsite.unset"),
                       t("diag.backups.offsite.unset_action", hint=cloud_hint,
                         target=f"\"{clouds[0] / 'company-backups'}\"" if clouds else t("diag.backups.offsite.placeholder"))))
    else:
        folder = Path(off)
        oage = age_seconds(st.get("offsite"))
        if not folder.exists():
            out.append(chk(S, "backups.offsite", "warn", otitle, t("diag.backups.offsite.gone", folder=short(folder)),
                           t("diag.backups.offsite.gone_action")))
        elif oage is None:
            out.append(chk(S, "backups.offsite", "warn", otitle, t("diag.backups.offsite.no_copy", folder=short(folder)),
                           t("diag.backups.offsite.no_copy_action")))
        elif oage > OFFSITE_MAX:
            out.append(chk(S, "backups.offsite", "warn", otitle,
                           t("diag.backups.offsite.old", age=span(oage), folder=short(folder)),
                           t("diag.backups.offsite.old_action")))
        else:
            out.append(chk(S, "backups.offsite", "ok", otitle,
                           t("diag.backups.offsite.ok", age=span(oage), folder=short(folder))))

    ctitle = t("diag.backups.cloud.title")
    if off:
        out.append(chk(S, "backups.cloud", "info", ctitle,
                       ", ".join(short(c) for c in clouds) if clouds else t("diag.backups.cloud.none")))
    elif clouds:
        out.append(chk(S, "backups.cloud", "info", ctitle,
                       t("diag.backups.cloud.usable", list=", ".join(short(c) for c in clouds))))
    else:
        out.append(chk(S, "backups.cloud", "info", ctitle, t("diag.backups.cloud.none")))
    return out


# ---------------------------------------------------------------- Хуки

def check_hooks(ctx):
    S = t("diag.section.hooks")
    out = []
    hook = HERE / "install-director-hook"
    htitle = t("diag.hooks.pm_inbox.title")
    if not hook.exists():
        out.append(chk(S, "hooks.pm_inbox", "skip", htitle, t("diag.hooks.pm_inbox.no_installer")))
    elif not (ctx.root / "agents").is_dir():
        out.append(chk(S, "hooks.pm_inbox", "skip", htitle, t("diag.hooks.pm_inbox.no_registry")))
    else:
        code, text = run([sys.executable, str(hook), "--check"], timeout=30, env=ctx.env())
        lines = [ln for ln in text.splitlines()
                 if ": " in ln and re.search(t("diag.match.hook_state"), ln) and not re.search(t("diag.match.hook_skip"), ln)]
        if code != 0 or (not lines and text and "Traceback" in text):
            out.append(chk(S, "hooks.pm_inbox", "warn", htitle,
                           t("diag.hooks.pm_inbox.failed", last=text.splitlines()[-1] if text else ""),
                           t("diag.hooks.pm_inbox.failed_action")))
        elif not lines:
            out.append(chk(S, "hooks.pm_inbox", "skip", htitle, t("diag.hooks.pm_inbox.no_windows")))
        else:
            lacking = [ln.split(":", 1)[0] for ln in lines if re.search(t("diag.match.hook_lacking"), ln)]
            if lacking:
                out.append(chk(S, "hooks.pm_inbox", "warn", htitle,
                               t("diag.hooks.pm_inbox.lacking", list=", ".join(lacking)),
                               t("diag.hooks.pm_inbox.lacking_action")))
            else:
                out.append(chk(S, "hooks.pm_inbox", "ok", htitle,
                               t("diag.hooks.pm_inbox.ok", list=", ".join(ln.split(":", 1)[0] for ln in lines))))

    # pre-push — в репозиториях, откуда агент может пушить: есть remote origin и в реестре нет push: false
    pushers, lacking = [], []
    for name, e, repo in ctx.local_agents():
        if not (repo / ".git").exists() or e.get("push") is False:
            continue
        # адрес — как записан в настройках (get-url дописал бы к «no-push-agent-clone» путь папки)
        code, remote = run(["git", "-C", str(repo), "config", "--get", "remote.origin.pushurl"], timeout=15, merge=False)
        if code != 0:
            code, remote = run(["git", "-C", str(repo), "config", "--get", "remote.origin.url"], timeout=15, merge=False)
        if code != 0 or not re.search(r"[/\\:]", remote.strip()):
            continue            # нет remote или пуш выключен нарочно (pushurl вроде «no-push-agent-clone»)
        pushers.append(name)
        hooks_path = ""
        code, hp = run(["git", "-C", str(repo), "config", "core.hooksPath"], timeout=15, merge=False)
        if code == 0:
            hooks_path = hp.strip()
        if hooks_path:
            target = (Path(hooks_path) if Path(hooks_path).is_absolute() else repo / hooks_path) / "pre-push"
        else:
            code, gp = run(["git", "-C", str(repo), "rev-parse", "--git-path", "hooks/pre-push"], timeout=15, merge=False)
            target = Path(gp.strip()) if code == 0 and gp.strip() else repo / ".git" / "hooks" / "pre-push"
            if not target.is_absolute():
                target = repo / target
        try:
            installed = HOOK_MARK in target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            installed = False
        if not installed:
            lacking.append((name, repo))
    ptitle = t("diag.hooks.pre_push.title")
    if not pushers:
        out.append(chk(S, "hooks.pre_push", "info", ptitle, t("diag.hooks.pre_push.none")))
    elif lacking:
        out.append(chk(S, "hooks.pre_push", "warn", ptitle,
                       t("diag.hooks.pre_push.lacking", list=", ".join(f"{n} ({short(r)})" for n, r in lacking[:8])),
                       t("diag.hooks.pre_push.lacking_action_unix") if not ctx.windows
                       else t("diag.hooks.pre_push.lacking_action_win")))
    else:
        out.append(chk(S, "hooks.pre_push", "ok", ptitle, t("diag.hooks.pre_push.ok", n=len(pushers))))
    return out


# ---------------------------------------------------------------- Шина

def check_bus(ctx):
    S = t("diag.section.bus")
    title = t("diag.bus.repo.title")
    env_bus = os.environ.get("ORCH_BUS")
    bus = Path(os.path.expanduser(env_bus)) if env_bus else ctx.root.parent / "company-bus"
    if not env_bus and not (bus / ".git").exists():
        return [chk(S, "bus.repo", "skip", title, t("diag.bus.repo.unused"))]
    if not bus.is_dir():
        return [chk(S, "bus.repo", "error", title, t("diag.bus.repo.no_dir", bus=bus),
                    t("diag.bus.repo.no_dir_action"))]
    if not (bus / ".git").exists():
        return [chk(S, "bus.repo", "error", title, t("diag.bus.repo.not_git", bus=short(bus)),
                    t("diag.bus.repo.not_git_action"))]
    out = []
    code, remote = run(["git", "-C", str(bus), "remote", "get-url", "origin"], timeout=15)
    if code != 0:
        out.append(chk(S, "bus.repo", "error", title, t("diag.bus.repo.no_remote", bus=short(bus)),
                       t("diag.bus.repo.no_remote_action")))
        return out
    out.append(chk(S, "bus.repo", "ok", title, t("diag.bus.repo.ok", bus=short(bus))))
    st = ctx.status() or {}
    age = age_seconds(st.get("bus_synced"))
    src = t("diag.bus.exchange.src_daemon")
    if age is None:
        age = mtime_age(bus / ".git" / "FETCH_HEAD")
        src = t("diag.bus.exchange.src_fetch")
    etitle = t("diag.bus.exchange.title")
    if age is None:
        out.append(chk(S, "bus.exchange", "warn", etitle, t("diag.bus.exchange.never"),
                       t("diag.bus.exchange.never_action")))
    elif age > BUS_EXCHANGE_MAX:
        out.append(chk(S, "bus.exchange", "warn", etitle, t("diag.bus.exchange.old", src=src, age=span(age)),
                       act(ctx, "diag.bus.exchange.old_action", "diag.bus.exchange.old_action_win")))
    else:
        out.append(chk(S, "bus.exchange", "ok", etitle, t("diag.bus.exchange.ok", age=span(age))))
    return out


# ---------------------------------------------------------------- Запуск

SECTION_OF = {"check_env": "diag.section.env", "check_company": "diag.section.company",
              "check_registry": "diag.section.agents", "check_store": "diag.section.tasks",
              "check_daemon": "diag.section.daemon", "check_backups": "diag.section.backups",
              "check_hooks": "diag.section.hooks", "check_bus": "diag.section.bus"}

# Порядок запуска: задачи раньше агентов — проверка реестра (agent check) открывает базу и у совсем новой компании
# создаёт пустую; так «базы ещё нет» успевает попасть в отчёт. В таблице разделы идут по SECTIONS.
SECTION_FUNCS = (check_env, check_company, check_store, check_registry, check_daemon, check_backups, check_hooks,
                 check_bus)


def run_checks(root=None, quick=False, self_daemon=False):
    ctx = Ctx(root or company.company_root(), quick=quick, self_daemon=self_daemon)
    out = []
    for fn in SECTION_FUNCS:
        try:
            out += fn(ctx)
        except Exception as exc:        # сбой одной проверки не должен ронять остальные
            title = t(SECTION_OF[fn.__name__]) if fn.__name__ in SECTION_OF else getattr(fn, "section", fn.__name__)
            out.append(chk(title, fn.__name__.replace("check_", "") + ".internal", "warn",
                           t("diag.internal.title", section=title),
                           t("diag.internal.detail", exc=f"{type(exc).__name__}: {exc}"), t("diag.internal.action")))
    return out


def summary(checks):
    errors = sum(1 for c in checks if c["status"] == "error")
    warns = sum(1 for c in checks if c["status"] == "warn")
    oks = sum(1 for c in checks if c["status"] == "ok")
    return {"errors": errors, "warnings": warns, "ok": oks, "exit": 2 if errors else 1 if warns else 0}


def summary_line(s):
    return (f"{s['errors']} {tn('diag.word.errors', s['errors'])}, "
            f"{s['warnings']} {tn('diag.word.warnings', s['warnings'])}")


def apply_fixes(root):
    """Только безопасное и обратимое: недостающие рабочие папки и первая копия базы. Возвращает список
    строк о том, что сделано. Ничего не удаляет, демон не трогает, реестр и настройки не меняет."""
    ctx = Ctx(root)
    done = []
    if not ctx.root.is_dir():
        return done
    for d in work_dirs(ctx):
        if not d.is_dir():
            d.mkdir(parents=True, exist_ok=True)
            done.append(t("diag.fix.created_dir", path=short(d)))
    try:
        kind, _ = store_kind_source(ctx)
    except taskstore.TaskError:
        return done
    if kind == "sqlite" and taskstore.db_path(ctx.root).exists() and backups.status(ctx.root)["latest"] is None:
        store = taskstore.open_store(ctx.root, ctx.machine)
        try:
            rep = backups.run(store, ctx.root)
        finally:
            store.close_db()
        if rep["ok"]:
            done.append(t("diag.fix.first_copy", made=", ".join(rep["made"] + ([t("diag.fix.offsite")] if rep["offsite"] else []))))
        else:
            done.append(t("diag.fix.copy_failed", err=rep["error"]))
    return done


def doctor_status(checks):
    """Итог для status.json демона."""
    s = summary(checks)
    return {"at": now().isoformat(timespec="seconds"), "errors": s["errors"], "warnings": s["warnings"]}
