#!/usr/bin/env python3
"""Демон автоподхвата задач между агентами.

Следит за shared/handoff/inbox/<agent>/ и на каждую задачу со статусом
pending поднимает неинтерактивную сессию Claude Code с рабочей папкой
соответствующего репозитория.

Формат задач и правила — docs/protocol.md фреймворка (и SCHEMA.md компании, если он есть).

Запуск:
    python3 orchestrator/daemon.py            # бесконечный цикл
    python3 orchestrator/daemon.py --once     # один проход и выход
    python3 orchestrator/daemon.py --dry-run  # показать, что сделал бы
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ntfy  # noqa: E402  мгновенный обмен шиной и телефон владельца
import taskstore  # noqa: E402  единственное место, которое знает, где лежат задачи
import backups  # noqa: E402  резервные копии базы задач
import codesync  # noqa: E402  git pull кода фреймворка и решение о перезапуске демона
import diagnose  # noqa: E402  самодиагностика (команда doctor)
import i18n  # noqa: E402  тексты на языке компании (t) и на языке агента (tl)
from i18n import t, tl  # noqa: E402
from company import company_root, FRAMEWORK, setting  # noqa: E402  экземпляр компании и её настройки

# Консоль Windows (cp1251/cp866) не знает части символов — печатаем в utf-8, не падаем на значках
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

ROOT = company_root()
# Машина демона: mac — основная, windows — свой
# демон для Windows-агентов. Поле реестра machine (по умолчанию mac).
WINDOWS = os.name == "nt"
MACHINE = os.environ.get("ORCH_MACHINE", "windows" if WINDOWS else "mac")
if WINDOWS:
    # Демон идёт из Планировщика через pythonw (без окна): без этого флага каждый
    # git и claude открывал бы своё окно консоли.
    class _NoWindowPopen(subprocess.Popen):
        def __init__(self, *a, **k):
            k["creationflags"] = k.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
            super().__init__(*a, **k)
    subprocess.Popen = _NoWindowPopen
# Шина задач между машинами — приватный репозиторий company-bus. На Mac папки
# Windows-агентов в inbox — ссылки в шину; на Windows inbox, answers и журнал —
# сама шина (репозиторий pm там только для чтения протокола).
# По умолчанию шина — папка company-bus рядом с экземпляром компании (ORCH_BUS — иначе).
BUS = Path(os.environ.get("ORCH_BUS", ROOT.parent / "company-bus"))
BUS_SYNC_SECONDS = 60
# Машины отправляют шину в разные полминуты: Mac — с :00 до :29,
# Windows — с :30 до :59 каждой минуты; одновременная отправка давала отказ GitHub.
BUS_SLOT = (0, 30) if MACHINE == "mac" else (30, 60)
if MACHINE == "mac":
    INBOX = ROOT / "shared" / "handoff" / "inbox"
    HANDOFF_LOG = ROOT / "shared" / "handoff" / "log.jsonl"
    ANSWERS = ROOT / "shared" / "handoff" / "answers"
else:
    INBOX = BUS / "inbox"
    HANDOFF_LOG = BUS / "log.jsonl"
    ANSWERS = BUS / "answers"
SCHEMA = ROOT / "SCHEMA.md"            # правила компании — необязательно, у новой компании его нет
PROTOCOL = FRAMEWORK / "docs" / "protocol.md"   # общая часть протокола — во фреймворке, есть всегда
DRY = "--dry-run" in sys.argv          # dry-run не пишет файлов вообще: ни журнала, ни снимков, ни настроек MCP
# Задачи и их журнал — только через STORE (taskstore.py); папки inbox демон сам не обходит.
# Хранилище выбирается ПО МАШИНЕ: ORCH_STORE → файл машины (поле store) → настройка компании store →
# по умолчанию sqlite (у компании с готовыми файлами задач и без базы — files, пока её не перевели).
STORE = taskstore.open_store(ROOT, MACHINE, BUS, warn=lambda m: log(m), readonly=DRY)
DAEMON_LOG = ROOT / "orchestrator" / "daemon.log"
LOCK = ROOT / "orchestrator" / "daemon.lock"

# Реестр агентов: настройки каждого агента — в
# agents/<имя>.json, формат — agents/README.md. Демон перечитывает реестр перед
# каждым проходом, поэтому новый агент подхватывается без перезапуска демона
#.
AGENTS_DIR = ROOT / "agents"
# Папка проектов машины (из настройки; по умолчанию — папка над экземпляром компании)
PROJECTS = Path(os.path.expanduser(os.environ.get("ORCH_PROJECTS", str(ROOT.parent)))).resolve()
REVIEW_REPO_ROOT = PROJECTS

REPOS, VISIBLE, EXTRA_READ_DIRS = {}, {}, {}
BRANCH, AGENT_DEF, AGENT_ENV, BUILD_TOOLS, TEST_HINT = {}, {}, {}, {}, {}
# Подключения (MCP) агента из реестра, поле "mcp": {имя: настройка сервера}
# (браузер исследователя). Все инструменты сервера разрешаются
# агенту; сервер запускается вне песочницы команд, поэтому сюда — только то,
# что владелец разрешил агенту (браузер с отдельным профилем, ключи «только чтение»).
AGENT_MCP = {}


def secret_env(agent):
    """Ключи из secrets/ в переменные окружения агента (реестр "env_secrets":
    {"ПЕРЕМЕННАЯ": "secrets/файл.env"}). Файлы ключей агенту
    по-прежнему не читаются (SECRETS_DENY, песочница) — он получает только
    значение своей переменной. Только ключи «на чтение», по «да» владельца."""
    out = {}
    for var, rel in (AGENT_ENTRY.get(agent, {}).get("env_secrets") or {}).items():
        try:
            for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
                k, _, v = line.partition("=")
                if k.strip() == var and v.strip():
                    out[var] = v.strip()
        except OSError as exc:
            log(t("daemon.secret_env.fail", var=var, agent=agent, exc=exc))
    return out


def tasks_server(task_id, agent=None):
    """MCP-сервер tasks на ОДНУ задачу: агент видит и закрывает только её (show, close, block).
    Тексты инструмента идут на языке агента (ORCH_LANG)."""
    py = sys.executable
    if WINDOWS and py.lower().endswith("pythonw.exe"):
        py = py[:-len("pythonw.exe")] + "python.exe"   # pythonw без консоли — с каналами stdio не дружит
    return {"type": "stdio", "command": py,
            "args": [str(FRAMEWORK / "orchestrator" / "tasks"), "mcp", "--task", task_id],
            "env": {"ORCH_COMPANY": str(ROOT), "ORCH_MACHINE": MACHINE, "ORCH_BUS": str(BUS),
                    "ORCH_LANG": i18n.agent_language(AGENT_ENTRY.get(agent))}}


def mcp_config(agent, task_id=None):
    """Файл настроек MCP для запуска агента или None."""
    servers = dict(AGENT_MCP.get(agent) or {})
    if task_id:
        servers["tasks"] = tasks_server(task_id, agent)
    token = tracker_token(agent)
    if token:
        servers["tracker"] = {"type": "http", "url": setting("tracker")["url"],
                              "headers": {"Authorization": f"Bearer {token}"}}
    if not servers:
        return None
    out = {}
    for name, conf in servers.items():
        conf = json.loads(json.dumps(conf))
        conf["args"] = [os.path.expanduser(a) if isinstance(a, str) else a
                        for a in conf.get("args", [])]
        out[name] = conf
    path = ROOT / "orchestrator" / "runs" / f"mcp-{agent}.json"
    if DRY:
        return path          # dry-run файлов не пишет
    path.parent.mkdir(parents=True, exist_ok=True)
    # В файле может лежать токен трекера: только владельцу (на Windows chmod
    # действует слабо — файл лежит в runs/ вне git, в папке пользователя).
    path.touch(mode=0o600, exist_ok=True)
    os.chmod(path, 0o600)
    path.write_text(json.dumps({"mcpServers": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
REVIEW_REPO_AGENTS = ()
AGENT_ENTRY = {}   # запись реестра целиком (для песочницы)
REMOTE = {}        # агенты другой машины: имя → machine (их задачи идут через шину)
MANAGES = {}       # PM группы → агенты, которым он ставит задачи
PAUSED = set()   # status "paused": задачи не берутся, репозиторий виден остальным
PAUSE_WARNED = set()
REGISTRY_ERRORS = set()


# Директор компании: настройка "director" (по умолчанию "director"); прежние имена — "director_aliases",
# задачи от них принимаются на переходный период.
DIRECTOR = tuple([setting("director", "director")] + list(setting("director_aliases", [])))


def from_director(task):
    return task.get("from") in DIRECTOR


def _path(raw):
    return Path(os.path.expanduser(raw))


def rule_path(p):
    """Путь для правил Claude Code (Edit(...), Read(...)): «//» + абсолютный путь.
    Mac: //Users/…; Windows: //c/<папка>/… ."""
    s = Path(p).as_posix()
    if WINDOWS and len(s) > 1 and s[1] == ":":
        return "//" + s[0].lower() + s[2:]
    return "/" + s


def ensure_clone(e):
    """Папки агента на этой машине нет — демон создаёт её сам, владельцу ничего
    вводить не нужно. Поле реестра clone — адрес репозитория для git clone; init_from — папка
    в репозитории pm, которую копируем и делаем репозиторием (директор филиала: его роль
    живёт в pm и приходит с обновлением клона). Ошибка — в журнал один раз."""
    url, seed = e.get("clone"), e.get("init_from")
    target = _path(e["repo"])
    if seed and target.exists():
        # Роль агента (CLAUDE.md) живёт в pm: изменилась там — обновить копию в папке агента.
        src, dst = ROOT / seed / "CLAUDE.md", target / "CLAUDE.md"
        try:
            if not DRY and src.exists() and (not dst.exists() or src.read_bytes() != dst.read_bytes()):
                shutil.copyfile(src, dst)
                for c in (["add", "CLAUDE.md"], ["commit", "-q", "-m", t("daemon.registry.role_commit")]):
                    subprocess.run(["git", "-C", str(target), *c], capture_output=True, check=False)
                log(t("daemon.registry.role_updated", name=e["name"], seed=seed))
        except OSError as exc:
            log(t("daemon.registry.role_failed", name=e["name"], exc=exc))
        return
    if not (url or seed) or target.exists() or DRY:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if url:
        r = subprocess.run(["git", "clone", "-q", url, str(target)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        ok, what, err = r.returncode == 0, t("daemon.registry.what_cloned", url=url), r.stderr
    else:
        try:
            shutil.copytree(ROOT / seed, target)
            for c in (["init", "-q"], ["add", "-A"],
                      ["commit", "-q", "-m", t("daemon.registry.seed_commit", name=e["name"], seed=seed)]):
                r = subprocess.run(["git", "-C", str(target), *c], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace")
            ok, what, err = True, t("daemon.registry.what_seeded", seed=seed), ""
        except OSError as exc:
            ok, what, err = False, t("daemon.registry.what_seed", seed=seed), str(exc)
    msg = (t("daemon.registry.folder_ok", name=e["name"], target=target, what=what) if ok else
           t("daemon.registry.folder_fail", name=e["name"], target=target, what=what, err=err.strip()[-200:]))
    if r.returncode == 0 or msg not in REGISTRY_ERRORS:
        REGISTRY_ERRORS.add(msg)
        log(msg)


def reload_registry():
    """Перечитать agents/*.json. Сломанный файл не роняет демон: агент пропускается,
    предупреждение — один раз на текст ошибки."""
    global REPOS, VISIBLE, EXTRA_READ_DIRS, BRANCH, AGENT_DEF
    global AGENT_ENV, BUILD_TOOLS, TEST_HINT, REVIEW_REPO_AGENTS, QUESTION_DISALLOWED, PAUSED, AGENT_ENTRY, MANAGES
    global REMOTE
    entries = []
    remote = {}
    for f in sorted(AGENTS_DIR.glob("*.json")):
        try:
            e = json.loads(f.read_text(encoding="utf-8"))
            if e.get("name") != f.stem or not e.get("repo"):
                raise ValueError(t("daemon.registry.bad_entry"))
        except (json.JSONDecodeError, ValueError) as exc:
            msg = t("daemon.registry.skipped", file=f.name, exc=exc)
            if msg not in REGISTRY_ERRORS:
                REGISTRY_ERRORS.add(msg)
                log(msg)
            continue
        if e.get("status", "active") not in ("active", "paused"):
            continue
        if e.get("machine", "mac") != MACHINE:
            remote[e["name"]] = e.get("machine", "mac")
            continue
        ensure_clone(e)
        entries.append(e)
    REMOTE = remote
    entries.sort(key=lambda e: (e.get("order", 10**6), e["name"]))
    names = [e["name"] for e in entries]
    PAUSED = {e["name"] for e in entries if e.get("status") == "paused"}
    AGENT_ENTRY = {e["name"]: e for e in entries}
    MANAGES = {e["name"]: tuple(e["manages"]) for e in entries if e.get("manages")}
    REPOS = {e["name"]: _path(e["repo"]) for e in entries}
    VISIBLE = {e["name"]: tuple(names if e.get("sees") == "*" else
                                [a for a in e.get("sees", []) if a in REPOS])
               for e in entries}
    EXTRA_READ_DIRS = {e["name"]: tuple(_path(x) for x in e["extra_read_dirs"])
                       for e in entries if e.get("extra_read_dirs")}
    BRANCH = {e["name"]: e["branch"] for e in entries if e.get("branch")}
    AGENT_DEF = {e["name"]: e["agent_def"] for e in entries if e.get("agent_def")}
    AGENT_ENV = {e["name"]: e["env"] for e in entries if e.get("env")}
    AGENT_MCP.clear()
    AGENT_MCP.update({e["name"]: e["mcp"] for e in entries if isinstance(e.get("mcp"), dict) and e["mcp"]})
    BUILD_TOOLS = {e["name"]: e["build_tools"] for e in entries if e.get("build_tools")}
    TEST_HINT = {e["name"]: e["test_hint"] for e in entries if e.get("test_hint")}
    REVIEW_REPO_AGENTS = tuple(e["name"] for e in entries if e.get("review_repo_from_task"))
    QUESTION_DISALLOWED = (DISALLOWED_TOOLS + " " + SECRETS_DENY
                           + " Bash(git add:*) Bash(git commit:*) "
                           + " ".join(f"Edit({rule_path(p)}/**)" for p in REPOS.values()))
    STORE.register_agents(set(REPOS), set(REMOTE))   # хранилище sqlite: какие агенты на этой машине, какие в шине


def manual_mode(agent):
    """Поле реестра "manual": true: задачу на правку агент в фоне только готовит —
    план в answers/<id>.md, ничего не правит; задача ждёт «вручную» (статус manual), Пульт зовёт
    владельца; тот открывает сессию агента (/resume auto-<id>) и говорит «выполняй»."""
    return bool(AGENT_ENTRY.get(agent, {}).get("manual"))


def pult_message(text, to=None):
    """Сообщение «Пульта» от демона (формат — orchestrator/tray/messages.py). Ошибка не роняет демон."""
    try:
        now = datetime.now().astimezone()
        mid = f"{now:%Y%m%d-%H%M%S}-{MACHINE}-d{os.urandom(2).hex()}"
        d = BUS / "messages"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{mid}.json").write_text(json.dumps(
            {"id": mid, "ts": now.isoformat(timespec="seconds"), "from": t("daemon.sender.daemon"), "machine": MACHINE,
             "to": to or MACHINE, "text": text}, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        log(t("daemon.pult.not_written", exc=exc))


# Телефон владельца через ntfy: только то, где нужен владелец, и только суть —
# агент, номер задачи, payload.title. Текст инструкции не отправляем: ntfy.sh хранит его незашифрованным.
PHONE_SENT = {}
NTFY_WARNED = {"at": 0.0}


def task_title(task):
    p = task.get("payload") if isinstance(task.get("payload"), dict) else {}
    t = " ".join(str(p.get("title") or "").split())
    return t if len(t) <= 100 else t[:99] + "…"


def _ntfy_send(topic, message, title=None, priority=None):
    try:
        ntfy.publish(topic, message, title=title, priority=priority)
    except Exception as exc:   # сеть, ntfy недоступен — не чаще раза в час в журнал
        if time.time() - NTFY_WARNED["at"] > 3600:
            NTFY_WARNED["at"] = time.time()
            log(t("daemon.ntfy.not_sent", exc=exc))


def phone(title, text="", high=False):
    """Уведомление на телефон владельца, в фоне. Повтор того же за 10 минут — пропуск."""
    cfg = ntfy.load()
    if not cfg or not cfg.get("phone", True):
        return
    now = time.time()
    with STATE_LOCK:
        key = f"{title}\n{text}"
        if now - PHONE_SENT.get(key, 0) < 600:
            return
        PHONE_SENT[key] = now
    threading.Thread(target=_ntfy_send, args=("owner_topic", text or title, title, 4 if high else None),
                     daemon=True).start()


def sync_ping():
    """Шина отправлена — другой машине «sync <машина>» (только это слово), она подтянет сразу."""
    if ntfy.load():
        threading.Thread(target=_ntfy_send, args=("sync_topic", f"sync {MACHINE}"), daemon=True).start()


def sync_listener(stop):
    def on_message(text):
        if text.startswith("sync ") and text != f"sync {MACHINE}":
            try:
                SYNC_REQUEST.touch()   # обмен на следующем проходе (до 10 с); несколько сигналов — один обмен
            except OSError:
                pass
    ntfy.listen(on_message, stop, log=log)


# Готовые планы «вручную» — одним сообщением Пульта: с номером задачи и сутью;
# планы, готовые подряд, собираются, пока новых нет PLANS_QUIET секунд (но не дольше PLANS_MAX).
PLANS_READY = []
PLANS_QUIET, PLANS_MAX = 120, 600


def plan_ready(agent, task):
    p = task.get("payload") if isinstance(task.get("payload"), dict) else {}
    gist = " ".join(str(p.get("title") or task.get("instruction") or "").split())
    gist = gist if len(gist) <= 80 else gist[:79] + "…"
    with STATE_LOCK:
        PLANS_READY.append({"at": time.time(), "agent": agent, "id": task["id"],
                            "from": task.get("from"), "gist": gist, "title": task_title(task)})


def flush_plans(force=False):
    with STATE_LOCK:
        if not PLANS_READY:
            return
        now = time.time()
        if not force and now - PLANS_READY[-1]["at"] < PLANS_QUIET and now - PLANS_READY[0]["at"] < PLANS_MAX:
            return
        items = PLANS_READY[:]
        PLANS_READY.clear()
    how = t("daemon.plans.how")
    if len(items) == 1:
        i = items[0]
        text = t("daemon.plans.one", agent=i["agent"], id=i["id"], sender=i["from"], gist=i["gist"], how=how)
    else:
        lines = [t("daemon.plans.bullet", agent=i["agent"], id=i["id"], sender=i["from"], gist=i["gist"])
                 for i in items]
        text = t("daemon.plans.many", n=len(items), lines="\n".join(lines), how=how)
    pult_message(text)
    if len(items) == 1:
        i = items[0]
        phone(t("daemon.plans.phone_one", agent=i["agent"]),
              f"{i['id']}" + (f" — {i['title']}" if i.get("title") else "")
              + "\n" + t("daemon.plans.phone_one_tail"), high=True)
    else:
        phone(t("daemon.plans.phone_many", n=len(items)), "\n".join(
            f"{i['agent']} {i['id']}" + (f" — {i['title']}" if i.get("title") else "") for i in items)
              + "\n" + t("daemon.plans.phone_many_tail"), high=True)


FINAL = ("completed", "failed", "blocked", "cancelled")


def answer_final(tid):
    """Итог из первой строки answers/<id>.md («ИТОГ: completed …», «ИТОГ: cancelled — …»; слово итога — на любом
    из языков: ИТОГ / RESULT / ПІДСУМОК) или ""."""
    res = ANSWERS / f"{tid}.md"
    try:
        head = res.read_text(encoding="utf-8", errors="replace").lstrip().split("\n", 1)[0].strip("`*# ")
    except OSError:
        return ""
    rest = i18n.split_result(head)
    if rest is None:
        return ""
    words = rest.strip().lower().split()
    word = words[0].strip(".,;:—-") if words else ""
    return word if word in FINAL else ""


def close_by_answer(tid, final, how):
    """Закрыть задачу (manual/processing) статусом из файла итога."""
    try:
        task = STORE.get(tid)
    except taskstore.TaskError:
        return
    if task is None:
        return
    with STATE_LOCK:
        try:
            if final == "cancelled":
                STORE.cancel(tid)
            else:
                STORE.close(tid, final)
        except taskstore.TaskError as exc:
            log(t("daemon.close.by_answer_fail", tid=tid, exc=exc))
            return
    log(f"{tid}: {final} ({how})")
    if final != "cancelled" and task.get("from") in MANAGES:
        queue_review(task, STORE.path(tid), final)
    if final == "completed":
        cancel_superseded(task)
    elif final in ("failed", "blocked"):
        phone(f"{task.get('to')}: {final} — {tid}", task_title(task), high=True)


def check_manual_tasks():
    """Задачи «вручную»: итог в answers/<id>.md (первая строка «ИТОГ: …») — закрыть и отдать на проверку.
    «ИТОГ: cancelled» пишет пункт Пульта «Снять»."""
    for ref in STORE.find(status="manual", ref=True):
        final = answer_final(ref.id)
        if final:
            close_by_answer(ref.id, final, t("daemon.close.how_manual"))


def cancel_task(tid, note):
    """Снять ждущую задачу (pending или manual): статус cancelled, журнал, строка итога в ответе."""
    with STATE_LOCK:
        try:
            STORE.cancel(tid, note)
        except taskstore.TaskError as exc:
            log(t("daemon.cancel.fail", tid=tid, exc=exc))
            return
        res = ANSWERS / f"{tid}.md"
        try:
            old = res.read_text(encoding="utf-8") if res.exists() else ""
            rest = i18n.split_result(old)
            if rest is None or not rest.startswith(" cancelled"):
                res.parent.mkdir(parents=True, exist_ok=True)
                res.write_text(f"{i18n.result_word()}: cancelled — {note}\n\n{old}", encoding="utf-8")
        except OSError as exc:
            log(t("daemon.cancel.line_fail", tid=tid, exc=exc))
    log(f"{tid}: cancelled ({note})")


def cancel_superseded(task):
    """Задача закрыта completed, в payload.supersedes — id (или список) задач, которые она заменила:
    ждущие из них снять (заменённые висели в Пульте и могли уйти агенту снова)."""
    p = task.get("payload") if isinstance(task.get("payload"), dict) else {}
    sup = p.get("supersedes")
    ids = [sup] if isinstance(sup, str) else [x for x in sup if isinstance(x, str)] if isinstance(sup, list) else []
    for sid in ids:
        if STORE.state(sid) in ("pending", "manual"):
            cancel_task(sid, t("daemon.cancel.superseded", id=task.get("id")))


SUPERSEDE_SEEN = set()


def check_superseded():
    """Агенты закрывают задачи сами (старый путь — переименованием) — демон этого не видит. Раз в проход: новые
    completed с payload.supersedes снимают заменённые. Первый проход читает все — один раз."""
    for ref in STORE.find(status="completed", ref=True):
        if ref.id in SUPERSEDE_SEEN:
            continue
        SUPERSEDE_SEEN.add(ref.id)
        try:
            task = STORE.get(ref.id)
        except taskstore.TaskError:
            continue
        if task is None:
            continue
        if isinstance(task.get("payload"), dict) and task["payload"].get("supersedes"):
            cancel_superseded(task)


def questions_only(agent):
    """Поле реестра "tasks": "questions" — агент берёт только вопросы (type question):
    читает и отвечает, ничего не правит. Первый этап Windows-агентов."""
    return AGENT_ENTRY.get(agent, {}).get("tasks") == "questions"


def granted_edit(agent, task):
    """Временное право правки чужих репозиториев на одну задачу.

    payload.grant_edit — список имён агентов, чьи репозитории можно править в
    этой задаче. Действует только в задаче от pm: агент просит права задачей
    blocked, PM доводит просьбу до владельца, после «да» pm перевыпускает
    задачу с grant_edit (docs/protocol.md). Реестр не меняется.
    """
    if not from_director(task) or task.get("type") == "question":
        return ()
    if agent in REVIEW_REPO_AGENTS:
        return ()                   # безопасник не правит ничего, даже временно
    raw = (task.get("payload") or {}).get("grant_edit") or []
    return tuple(a for a in raw if isinstance(a, str) and a in REPOS and a != agent)


CURSOR = PROJECTS
HOME_SECRETS = [os.path.expanduser(p) for p in ("~/.ssh", "~/.aws", "~/.config/gcloud", "~/.kube")]


def _children_except(folder, keep):
    """Все вложенные пути folder, кроме keep: песочница не умеет «запретить папку,
    но разрешить подпапку» — запрет записи сильнее разрешения."""
    return [str(p) for p in sorted(folder.iterdir()) if p.name not in keep]


# Что в папке компании агентам не читать (настройка private_in_company; по умолчанию — secrets)
PM_PRIVATE = tuple(setting("private_in_company", ["secrets"]))


def pm_readable():
    """Папка pm для чтения — без PM_PRIVATE: внутри разрешённой папки закрыть
    подпапку нельзя (разрешение чтения сильнее запрета), поэтому перечисляем."""
    import fnmatch
    return [str(p) for p in sorted(ROOT.iterdir())
            if not any(fnmatch.fnmatch(p.name, pat) for pat in PM_PRIVATE)]


def sandbox_settings(agent, task):
    """Песочница: запрет на уровне системы для команд в терминале.

    Правила Claude Code держат только встроенные инструменты; скрипт обходит их. Здесь те же три уровня, но запертой дверью:
    пишет — свой репозиторий, inbox и answers, writes_outside; читает — видимые
    репозитории; остальная папка проектов и ключи в ~ — закрыты. Чтение: разрешение
    сильнее запрета, запись: запрет сильнее разрешения.
    Включается полем "sandbox": true в реестре.
    """
    e = AGENT_ENTRY.get(agent, {})
    if not e.get("sandbox") or WINDOWS:     # песочницы Claude Code на Windows нет
        return None
    own = REPOS[agent]
    grant = [REPOS[a] for a in granted_edit(agent, task)]
    review = review_repo(agent, task)
    outside = [str(_path(p)) for p in e.get("writes_outside", [])]
    read_dirs = ([str(own)] + pm_readable() + ([str(FRAMEWORK)] if FRAMEWORK != ROOT else [])
                 + [str(p) for p in peer_repos(agent)]
                 + [str(p) for p in EXTRA_READ_DIRS.get(agent, ())] + outside
                 + [str(p) for p in grant] + ([str(review)] if review else []))
    pm_closed = (_children_except(ROOT, {"shared"})
                 + _children_except(ROOT / "shared", {"handoff"})
                 + _children_except(ROOT / "shared" / "handoff", {"inbox", "answers"}))
    deny_write = ([str(p) for p in readonly_peers(agent, task)]
                  + [str(p) for p in EXTRA_READ_DIRS.get(agent, ())]
                  + ([str(review)] if review else []) + pm_closed)
    fs = {
        "allowWrite": [str(own), str(INBOX), str(ANSWERS)] + outside + [str(p) for p in grant],
        "denyWrite": deny_write,
        "denyRead": [str(CURSOR)] + HOME_SECRETS,
        "allowRead": read_dirs,
    }
    sb = {"enabled": True, "allowUnsandboxedCommands": False,
          "failIfUnavailable": True, "filesystem": fs}
    if e.get("network") is not None:
        sb["network"] = {"allowedDomains": list(e["network"])}
    # pip, gh и другие программы на macOS проверяют сертификаты через системную
    # службу trustd — в строгой песочнице она закрыта (pip: OSStatus -26276).
    if e.get("sandbox_system_tls"):
        sb["enableWeakerNetworkIsolation"] = True
    # Базы и серверы разработки на 127.0.0.1 (открывает все порты localhost).
    if e.get("sandbox_localhost"):
        sb.setdefault("network", {})["allowLocalBinding"] = True
    return json.dumps({"sandbox": sb}, ensure_ascii=False)


def readonly_peers(agent, task):
    """Все видимые чужие репозитории — только на чтение, кроме выданных на задачу.

    Правило: агент правит только свой репозиторий.
    Запрет Edit(...) держит встроенные инструменты и распознаваемые команды
    (cat, sed, tee); скрипт в терминале он не остановит — это закроет
    песочница.
    """
    own = REPOS[agent]
    grant = granted_edit(agent, task)
    return [REPOS[a] for a in VISIBLE[agent] if REPOS[a] != own and a not in grant]


def review_repo(agent, task):
    """Путь проверяемого репозитория из задачи или None (только внутри папки проектов)."""
    if agent not in REVIEW_REPO_AGENTS:
        return None
    raw = (task.get("payload") or {}).get("repo")
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw).expanduser().resolve()
    if REVIEW_REPO_ROOT not in p.parents or not (p / ".git").exists():
        return None
    return p


def peer_repos(agent):
    return [REPOS[a] for a in VISIBLE[agent]]

POLL_SECONDS = 10
TASK_TIMEOUT = 3600        # секунд на задачу, дальше — failed
MAX_TASKS_PER_HOUR = None  # общий тормоз выключен (число — включить)
MAX_PAIR_PER_HOUR = 3      # защита от пинг-понга между парой агентов (задачи pm не считаются)
MAX_QUESTIONS_PER_HOUR = 6 # вопросы агентов-спрашивающих — свой счёт, в общий не входят (по умолчанию на агента)
# Лимит шагов агента: 400 ловит зацикливание раньше часового таймаута;
# большой задаче директор задаёт payload.max_turns.
MAX_TURNS = 400
# Команды файловой системы, которые acceptEdits разрешал сам; в dontAsk —
# явно. Пути ограничивает песочница.
FS_COMMANDS = ("Bash(mkdir:*) Bash(touch:*) Bash(mv:*) Bash(cp:*) Bash(rm:*) "
               "Bash(rmdir:*) Bash(sed:*) Bash(ln:*) Bash(chmod:*)")
RUNS = ROOT / "orchestrator" / "runs"   # результат каждого запуска, не в git

# Текущий запущенный агент: нужен, чтобы остановка демона не оставляла
# осиротевший claude -p, работающий над задачей без присмотра.
# Параллельная работа: до MAX_PARALLEL агентов сразу,
# но не больше одного на репозиторий — два агента в одной папке мешали бы
# друг другу (git, файлы). RUNNING: id задачи → {proc, task, path, repo}.
MAX_PARALLEL = int(os.environ.get("ORCH_MAX_PARALLEL", "3"))
RUNNING = {}
STATE_LOCK = threading.RLock()   # RUNNING, журналы, создание задач
THREADS = []
# Файлы задач с неверным status или типом, о которых уже предупредили (см. handle).
WARNED_STATUS = set()

def _find_claude():
    """Команда claude: Windows — из PATH; Mac — ~/.local/bin/claude (родное место установки), иначе из PATH."""
    if os.name == "nt":
        return shutil.which("claude") or "claude"
    native = os.path.expanduser("~/.local/bin/claude")
    return native if os.path.exists(native) else (shutil.which("claude") or native)


CLAUDE = _find_claude()
# git push запрещён на уровне инструментов: агент физически не может
# отправить работу на GitHub без владельца.
DISALLOWED_TOOLS = "Bash(git push:*) PowerShell(git push:*)"
# Ключи и пароли — никому из агентов. Форма
# «//**/…» действует во всех папках сессии и на cat/head/sed; проверено
# пробными запусками (форма «**/…» ловила только рабочую папку). Сборщики
# (xcodebuild, gradle) читают свои ключи сами — их запрет не касается.
SECRETS_DENY = " ".join(f"Read(//**/{p})" for p in (
    ".env", ".env.local", ".env.production", "cert/**", "*.pem", "*.p8",
    "*.p12", "*.key", "id_rsa*", "id_ed25519*", "id_ecdsa*")) + \
    f" Read({rule_path(Path.home() / '.ssh')}/**)" + \
    " Read(//**/secrets/**)" + \
    "".join(f" Read(//**/{p})" for p in setting("deny_read_everywhere", []))   # свои запреты компании

# Linear (docs/protocol.md): читать можно всё, писать — комментарий и статус
# своей задачи. Статус меняется только через save_issue, а он технически
# открывает все поля задачи; ограничение держится на инструкции агенту.
LINEAR_READ = (
    "get_agent_skill get_attachment get_diff get_diff_threads get_document get_issue "
    "get_issue_status get_milestone get_notifications get_project get_release "
    "get_release_note get_status_updates get_team get_template get_user get_workspace "
    "list_agent_skills list_comments list_cycles list_diffs list_documents "
    "list_issue_labels list_issue_statuses list_issues list_milestones "
    "list_project_labels list_projects list_release_notes list_release_pipelines "
    "list_releases list_teams list_templates list_users search_documentation"
).split()
LINEAR_TOOLS = " ".join(f"mcp__linear__{t}" for t in LINEAR_READ + ["save_comment", "save_issue"])

# Свой трекер задач вместо Linear (настройка "tracker": {"url": "<адрес /mcp>",
# "tokens": "<файл токенов>", "token_prefix": "<необязательный префикс токена>"}). Токен у каждого агента свой (выпускает сервер
# трекера, файл вне git, права 0600), права держит сервер: исполнитель
# комментирует и двигает свою задачу, создаёт и правит только ведущий.
# Нет настройки или токена агента — трекера у агента нет. Linear выдаётся только если компания включила его
# настройкой "linear" (см. linear_on).
TRACKER_READ = ["whoami", "issues", "issue", "labels", "projects"]
TRACKER_ALL = TRACKER_READ + ["comment", "set_state", "create_issue", "update_issue"]


def tracker_token(agent):
    """Токен трекера для агента или None (настройки нет, файла нет, агента в нём нет)."""
    conf = setting("tracker") or {}
    if not isinstance(conf, dict) or not conf.get("url"):
        return None
    path = _path(conf.get("tokens", "~/.config/company-daemon/tracker-tokens.json"))
    try:
        tok = json.loads(path.read_text(encoding="utf-8")).get(agent)
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(tok, str) or not tok:
        return None
    prefix = conf.get("token_prefix")
    return tok if not prefix or (isinstance(prefix, str) and tok.startswith(prefix)) else None


def tracker_tools(question):
    return " ".join(f"mcp__tracker__{t}" for t in (TRACKER_READ if question else TRACKER_ALL))

# Агент-спрашивающий — настройка компании "question_agents": {"<имя агента>": {"per_hour": <лимит вопросов в час>,
# "context": "<пояснение отвечающему>"}}. Его задачи — только вопросы (type question), у него свой счёт
# в час. Нет настройки — особой логики нет.
def question_agent(name):
    """Настройка агента-спрашивающего (словарь) или None, если такого агента компания не задала."""
    conf = setting("question_agents")
    if not isinstance(conf, dict) or not isinstance(name, str) or name not in conf:
        return None
    cur = conf[name]
    return cur if isinstance(cur, dict) else {}


def question_limit(name):
    n = (question_agent(name) or {}).get("per_hour")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else MAX_QUESTIONS_PER_HOUR


# Вопрос агента-спрашивающего (docs/protocol.md): отвечающий только читает и пишет
# файл ответа. Правка репозиториев агентов и коммиты запрещены инструментами,
# а не только инструкцией: вопрос не должен менять продукт.
_GIT_READ = ("log", "show", "diff", "blame", "status", "rev-parse", "merge-base", "rev-list", "ls-files")
QUESTION_ALLOWED = (" ".join(f"{t}(git {c}:*)" for t in ("Bash", "PowerShell") for c in _GIT_READ) + " "
                    + " ".join(f"mcp__linear__{t}" for t in LINEAR_READ))
QUESTION_DISALLOWED = DISALLOWED_TOOLS  # дополняется в reload_registry()


def git_c_dirs(dirs):
    """Написания пути для git -C: с / и с \\ (на Windows агент пишет и так, и так)."""
    out = []
    for d in dirs:
        for v in (str(d).replace("\\", "/"), str(d).replace("/", "\\")):
            if v not in out:
                out.append(v)
    return out


def git_c_rules(dirs):
    """git -C только по папкам, которые агенту и так видны.

    Например, ведущий PM нескольких проектов читает их историю. Путь — точный, в кавычках:
    звёздочка перед подкомандой («git -C *x* log *») пропустила бы вставку «-c …», через
    которую git выполняет любую команду, а «git -C * log:*» Claude Code не принимает вовсе
    (проверка на Mac, Claude Code 2.1.332). Правило без кавычек к команде с кавычками не подходит.
    """
    return " ".join(f'{t}(git -C "{v}" {c} *)' for v in git_c_dirs(dirs)
                    for t in ("Bash", "PowerShell") for c in _GIT_READ)


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    with STATE_LOCK:
        _log(msg)


LOG_REPEAT = {"msg": None, "n": 0}   # одинаковые строки подряд — первая и «повтор N раз»


def _log(msg):
    if msg == LOG_REPEAT["msg"]:
        LOG_REPEAT["n"] += 1
        return
    if LOG_REPEAT["n"]:
        n = LOG_REPEAT["n"]
        LOG_REPEAT["n"] = 0
        _write_log(now_iso() + "  " + t("daemon.log.repeat", n=n))
    LOG_REPEAT["msg"] = msg
    _write_log(f"{now_iso()}  {msg}")


def _write_log(line):
    # В фоне stdout перенаправлен в тот же файл — печатаем только в терминале,
    # иначе каждая строка попадает в журнал дважды.
    if sys.stdout is not None and (DRY or sys.stdout.isatty()):   # pythonw: stdout нет
        print(line, flush=True)
    if DRY:
        return                      # dry-run файлов не пишет
    DAEMON_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DAEMON_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def notify(title, text):
    """Системное уведомление macOS. Молча пропускаем, если не сработало."""
    if WINDOWS:
        return
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification {json.dumps(text)} with title {json.dumps(title)}'],
            check=False, capture_output=True, timeout=10,
        )
    except Exception:
        pass


def read_handoff_log():
    return STORE.read_log()


def recent(entries, hours=1):
    edge = datetime.now().astimezone() - timedelta(hours=hours)
    out = []
    for e in entries:
        try:
            if datetime.fromisoformat(e["ts"]) >= edge:
                out.append(e)
        except (KeyError, ValueError):
            continue
    return out


def rate_limited(task):
    """Тормоза: общий поток и пинг-понг между парой агентов."""
    rec = recent(read_handoff_log())
    # Вопросы агентов-спрашивающих считаются отдельно: серия вопросов не должна тормозить
    # рабочие задачи, а рабочие — вопросы.
    if question_agent(task["from"]) is not None:
        asked = sum(1 for e in rec if e.get("from") == task["from"])
        if asked >= question_limit(task["from"]):
            return t("daemon.limit.question_agent", name=task["from"], n=question_limit(task["from"]))
        return None
    rec = [e for e in rec if question_agent(e.get("from")) is None]
    # Общий тормоз выключен (MAX_TASKS_PER_HOUR = None):
    # останавливал законные серии задач pm. От петель между агентами — тормоз пары ниже.
    if MAX_TASKS_PER_HOUR and len(rec) >= MAX_TASKS_PER_HOUR:
        return t("daemon.limit.total", n=MAX_TASKS_PER_HOUR)
    # Пинг-понг бывает только между агентами. pm ставит задачи по решениям
    # владельца — его цепочка не петля; для него остаётся общий тормоз.
    if task["from"] in DIRECTOR + ("daemon",):
        return None
    pair = sum(1 for e in rec
               if e.get("from") == task["from"] and e.get("to") == task["to"])
    # PM группы и его агенты законно обмениваются задачами чаще (задача → проверка → правка).
    limit = MAX_PAIR_PER_HOUR * 2 if (task["from"] in MANAGES or task["to"] in MANAGES) else MAX_PAIR_PER_HOUR
    if pair >= limit:
        return t("daemon.limit.pair", sender=task["from"], to=task["to"], n=pair)
    return None


def finalize(task, status, note=""):
    """Довести задачу до конечного статуса, если агент этого не сделал."""
    try:
        STORE.close(task["id"], status, note or None)
    except taskstore.TaskError as exc:
        log(t("daemon.finalize.fail", tid=task["id"], status=status, exc=exc))
        return
    closed = STORE.path(task["id"])
    log(t("daemon.finalize.closed", tid=task["id"], status=status, note=", " + note if note else ""))
    # Задачу PM группы или директора филиала закрыл демон (вопрос — по файлу ответа, Windows —
    # по файлу итога) — PM всё равно должен получить «проверь».
    if task.get("from") in MANAGES and status in ("completed", "failed", "blocked"):
        queue_review(task, closed, status)
    if status == "completed":
        cancel_superseded(task)
    elif status in ("failed", "blocked"):
        phone(f"{task.get('to')}: {status} — {task['id']}", task_title(task), high=True)


def linear_on():
    """Linear — только если компания явно его настроила (настройка linear: true или объект)."""
    return bool(setting("linear"))


def agent_lang(agent):
    """Язык заданий агенту: поле language его записи в реестре → язык компании → ru."""
    return i18n.agent_language(AGENT_ENTRY.get(agent))


def tracker_rule(agent):
    """Правило про трекер/Linear для промпта: нет трекера и Linear не настроен — пусто. На языке агента."""
    lang = agent_lang(agent)
    if tracker_token(agent):
        rule = tl(lang, "daemon.rule.tracker")
        return rule + "\n" + tl(lang, "daemon.rule.tracker_linear_tail") if linear_on() else rule
    return tl(lang, "daemon.rule.linear") if linear_on() else ""


def question_sources(agent=None):
    return tl(agent_lang(agent), "daemon.prompt.sources_linear") if linear_on() else ""


def no_linear_write(agent=None):
    return tl(agent_lang(agent), "daemon.prompt.no_linear_write") if linear_on() else ""


def protocol_ref(agent=None):
    """Где читать протокол: общая часть — во фреймворке (всегда); правила компании — только если файл есть."""
    return PROTOCOL.as_posix() + (tl(agent_lang(agent), "daemon.prompt.schema_note", schema=SCHEMA.as_posix())
                                  if SCHEMA.exists() else "")


def strip_linear(allowed):
    return " ".join(t for t in allowed.split() if not t.startswith("mcp__linear__"))


def agent_prompt(agent, task, claimed):
    lang = agent_lang(agent)
    hint = TEST_HINT.get(agent)
    tests = tl(lang, "daemon.prompt.tests", hint=hint) if hint else ""
    branch = BRANCH.get(agent)
    branch_rule = tl(lang, "daemon.prompt.branch", branch=branch) if branch else ""
    return tl(lang, "daemon.prompt.agent", claimed=claimed, protocol=protocol_ref(agent), branch_rule=branch_rule,
              tests=tests, handoff_log=HANDOFF_LOG, tracker=tracker_rule(agent)) + i18n.agent_lang_line(lang) + "\n"


# Claude Code 2.1.300 на Windows: разрешения PowerShell по шаблону (PowerShell(git log:*)) не действуют,
# Bash по шаблону — действуют.
# Windows, агент с правкой: переименовать файл задачи в dontAsk без песочницы нельзя —
# итог агент пишет файлом, задачу закрывает демон.
def win_close_hint(task, agent=None):
    lang = agent_lang(agent)
    return tl(lang, "daemon.prompt.win_close", answer=ANSWERS / (task['id'] + '.md'), result=tl(lang, "result.word"))


def win_auto_hint(agent=None):
    extra = setting("agent_hints.windows_auto_extra")
    return tl(agent_lang(agent), "daemon.prompt.win_auto") + ((" " + extra) if extra else "")


def win_shell_hint(agent=None):
    return tl(agent_lang(agent), "daemon.prompt.win_shell") if WINDOWS else ""


def git_c_hint(agent, dirs=None):
    dirs = dirs or EXTRA_READ_DIRS.get(agent)
    if not dirs:
        return ""
    paths = ", ".join(str(d) for d in dirs)
    return tl(agent_lang(agent), "daemon.prompt.git_c", paths=paths, first=dirs[0])


def prepare_prompt(agent, task, claimed):
    lang = agent_lang(agent)
    answer = ANSWERS / f"{task['id']}.md"
    return tl(lang, "daemon.prompt.prepare", sender=task.get("from"), claimed=claimed, answer=answer,
              git_c=git_c_hint(agent), shell=win_shell_hint(agent), cant=tl(lang, "cant.word"),
              result=tl(lang, "result.word"),
              plan_heading=tl(lang, "daemon.prompt.plan_heading", id=task["id"])) + i18n.agent_lang_line(lang) + "\n"


def question_prompt(agent, task, claimed):
    lang = agent_lang(agent)
    answer = ANSWERS / f"{task['id']}.md"
    if question_agent(task.get("from")) is None:
        return tl(lang, "daemon.prompt.question", sender=task.get("from"), claimed=claimed,
                  protocol=protocol_ref(agent), git_c=git_c_hint(agent), shell=win_shell_hint(agent), answer=answer,
                  cant=tl(lang, "cant.word")) + i18n.agent_lang_line(lang) + "\n"
    context = question_agent(task["from"]).get("context")
    return tl(lang, "daemon.prompt.question_agent", claimed=claimed, protocol=protocol_ref(agent),
              context=context if isinstance(context, str) and context else "", sources=question_sources(agent), answer=answer,
              no_linear=no_linear_write(agent), handoff_log=HANDOFF_LOG) + i18n.agent_lang_line(lang) + "\n"


def kill_group(proc, sig):
    """Сигнал всей группе агента: caffeinate и claude -p под ним.

    Агент запущен в своей сессии (start_new_session), поэтому pgid == pid.
    Сигнал одному caffeinate оставил бы claude работать без присмотра.
    """
    try:
        if WINDOWS:
            # На Windows групп процессов POSIX нет: снимаем дерево целиком.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, check=False)
        else:
            os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def save_run(task, agent, proc):
    """Сохранить вывод запуска: итог агента, session_id для --resume, хвост stderr.

    Раньше в журнал попадали только стоимость и число ходов; разобрать упавший
    запуск было не по чему. Папка runs/ — в .gitignore.
    """
    try:
        RUNS.mkdir(parents=True, exist_ok=True)
        try:
            result = json.loads(proc.stdout)
        except (json.JSONDecodeError, TypeError):
            result = {"raw_stdout": (proc.stdout or "")[-20000:]}
        (RUNS / f"{task['id']}.json").write_text(json.dumps({
            "task_id": task["id"], "agent": agent, "finished": now_iso(),
            "returncode": proc.returncode, "result": result,
            "stderr_tail": (proc.stderr or "")[-4000:],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log(t("daemon.run.save_failed", tid=task["id"], exc=exc))


def queue_review(task, closed, final):
    """Агент закрыл задачу от PM группы — PM получает задачу «проверь результат».

    Иначе PM не узнает, что работа сделана.
    """
    with STATE_LOCK:
        _queue_review(task, closed, final)


def _queue_review(task, closed, final):
    pm = task["from"]
    stamp = datetime.now().astimezone()
    tid = STORE.new_id("daemon")
    # Постановщик берёт в фоне только вопросы (tasks: questions, manual): проверка — вопросом,
    # иначе она ждала бы владельца в Пульте («вручную»). Ответ — «принято / нет, что не так»;
    # новую задачу исполнителю агент может положить в inbox и в режиме вопроса.
    as_question = questions_only(pm) or manual_mode(pm)
    review = {
        "id": tid, "from": "daemon", "to": pm, "type": "question" if as_question else "review",
        "created_at": stamp.isoformat(timespec="seconds"), "status": "pending",
        "instruction": tl(agent_lang(pm), "daemon.review.instruction", agent=task["to"], tid=task["id"],
                          final=final, closed=closed),
        "payload": {"reviewed_task": task["id"], "agent": task["to"], "result": final,
                    "closed_file": str(closed)},
    }
    try:
        STORE.create(review)
    except taskstore.TaskError as exc:
        log(t("daemon.review.not_created", tid=task["id"], pm=pm, exc=exc))
        return
    if as_question:
        review["instruction"] += " " + tl(agent_lang(pm), "daemon.review.question_tail")
    log(t("daemon.review.queued", tid=task["id"], pm=pm, rid=tid))


def check_closed_file(task):
    """Закрытая агентом задача должна читаться хранилищем.

    Агенты по старому пути дописывали result после status и забывали запятую: файл
    ломался, и никто этого не видел.
    """
    err = STORE.check_readable(task["id"])
    if err:
        log(t("daemon.closed_file.warn", tid=task["id"], err=err))
        notify(t("daemon.closed_file.notify_title"), t("daemon.closed_file.notify_text", tid=task["id"]))


def run_agent(agent, task, claimed, dry_run=False):
    cwd = REPOS[agent]
    question = task.get("type") == "question" or bool(task.get("_prepare"))
    if question:
        prompt = (prepare_prompt if task.get("_prepare") else question_prompt)(agent, task, claimed)
        allowed, disallowed = QUESTION_ALLOWED, QUESTION_DISALLOWED
        if EXTRA_READ_DIRS.get(agent):
            allowed += " " + git_c_rules(EXTRA_READ_DIRS[agent])
    else:
        prompt = agent_prompt(agent, task, claimed) + (win_close_hint(task, agent) if WINDOWS else "")
        # Режим acceptEdits разрешает правку файлов, но не git: без этого списка
        # агент не может закоммитить и закрывает задачу как blocked. Коммиты
        # разрешены по решению владельца («правки и коммиты, без пуша»),
        # git push по-прежнему запрещён в DISALLOWED_TOOLS.
        allowed = ("Bash(git add:*) Bash(git commit:*) Bash(git mv:*) Bash(git rm:*) "
                   + BUILD_TOOLS.get(agent, "") + " " + LINEAR_TOOLS)
        disallowed = DISALLOWED_TOOLS + " " + SECRETS_DENY + "".join(
            # Edit(path) закрывает все инструменты правки файлов, Write(path)
            # Claude Code не принимает как правило пути. p абсолютный, поэтому
            # правило выходит «Edit(//Users/…)» — так и нужно.
            f" Edit({rule_path(p)}/**)" for p in
            readonly_peers(agent, task) + list(EXTRA_READ_DIRS.get(agent, ()))
            + ([review_repo(agent, task)] if review_repo(agent, task) else []))
        grant = granted_edit(agent, task)
        if grant:
            log(t("daemon.run.grant", tid=task["id"], repos=", ".join(grant)))
        # Директор филиала и PM группы читают историю git своих агентов:
        # точные пути в кавычках, только чтение (git_c_rules); подсказка — в промпте.
        managed = [REPOS[a] for a in MANAGES.get(agent, ()) if a in REPOS]
        if managed:
            allowed += " " + git_c_rules(managed)
            prompt += git_c_hint(agent, managed) + win_shell_hint(agent)
    # Запреты одного агента (поля реестра): deny_dirs — ни читать, ни править эти папки (Read действует и на
    # cat, head, sed); no_linear — без инструментов Linear (сторонний канал наружу). Нужны там, где песочницы
    # нет, а рядом чужой код (например, независимый тестировщик рядом с кодом заказчика).
    entry = AGENT_ENTRY.get(agent, {})
    for d in entry.get("deny_dirs", []):
        rp = rule_path(_path(d))
        disallowed += f" Read({rp}/**) Edit({rp}/**)"
    if entry.get("no_linear") or not linear_on():
        allowed = strip_linear(allowed)
        disallowed += " mcp__linear"
    # Трекер вместо Linear: у агента есть токен — Linear закрыт (только чтение
    # остаётся у координационной сессии), открыты инструменты трекера.
    tracker = tracker_token(agent) and not entry.get("no_linear")
    if tracker:
        allowed = " ".join(t for t in allowed.split() if not t.startswith("mcp__linear__"))
        allowed += " " + tracker_tools(question)
        disallowed += " mcp__linear"
    extra = AGENT_ENTRY.get(agent, {}).get("prompt_extra")
    if extra:
        prompt += "\n\n" + str(extra)
    # Режим dontAsk (рекомендация Anthropic для запусков без человека,
    # 29.11): всё, что не разрешено явно, отклоняется молча. Правку файлов он,
    # в отличие от acceptEdits, сам не разрешает — разрешаем явно только то, что
    # агент и так может писать по песочнице. Только для агентов с песочницей:
    # у остальных команды файловой системы без песочницы ничем не ограничены.
    mode = "acceptEdits"
    # Windows: песочницы нет, поэтому вопрос и агент в режиме «только
    # вопросы» идут в dontAsk — правка только inbox и answers, остальное отклоняется
    # молча; acceptEdits сам разрешил бы mkdir, mv, rm в рабочей папке.
    # Агент с правкой на Windows — тоже dontAsk: пишет только
    # свой репозиторий, inbox и answers шины; команд файловой системы не получает (их пути на
    # Windows ничем не ограничены).
    win_readonly = WINDOWS and (question or questions_only(agent))
    # Фоновый режим auto на Windows: агент
    # работает сам, без окна владельца; действия проверяет классификатор Claude Code.
    # Поле реестра "permission_mode": "auto" — включает владелец для отдельных агентов, после вердикта
    # безопасника. bypassPermissions не используем.
    win_auto = (WINDOWS and not question
                and AGENT_ENTRY.get(agent, {}).get("permission_mode") == "auto")
    if win_auto:
        prompt += win_auto_hint(agent)
    if (AGENT_ENTRY.get(agent, {}).get("sandbox") and not WINDOWS) or WINDOWS:
        mode = "dontAsk"
        writable = ([REPOS[agent], INBOX, ANSWERS]
                    # директор филиала пишет сообщения «Пульта»
                    + ([BUS / "messages"] if WINDOWS and agent in MANAGES else [])
                    + [_path(x) for x in AGENT_ENTRY[agent].get("writes_outside", [])]
                    + [REPOS[a] for a in ([] if question else granted_edit(agent, task))])
        if question:
            # Директор филиала и в ответе на вопрос пишет сообщения «Пульта» (держит директора компании в курсе);
            # управляющие в режиме «только вопросы» — нет.
            writable = [INBOX, ANSWERS] + ([BUS / "messages"] if WINDOWS and agent in MANAGES
                                           and not questions_only(agent) else [])
        allowed += " " + " ".join(f"Edit({rule_path(p)}/**)" for p in writable)
        if not question and not WINDOWS:
            allowed += " " + FS_COMMANDS
    if win_auto:
        mode = "auto"
    cmd = [
        # caffeinate -i: пока идёт агент, Mac не уходит в сон. Без этого
        # машина засыпала — сборка зависала, агент шёл часами,
        # а TASK_TIMEOUT не срабатывал (его часы во сне стоят).
        *([] if WINDOWS else ["/usr/bin/caffeinate", "-i"]),
        CLAUDE, "-p", prompt,
        "--permission-mode", mode,
        "--disallowedTools", disallowed,
        "--allowedTools", allowed,
        # Без --max-budget-usd: работа идёт по подписке, а флаг обрывает агента
        # по расчётной стоимости, которая при подписке не списывается.
        # Доступ к inbox и SCHEMA, а также к репозиториям агентов своей группы
        # (GROUPS): задачи ссылаются на их файлы (спецификации маркетолога,
        # разметку сайта, конфигурации проектов платформы).
        # Править чужие файлы запрещает протокол (docs/protocol.md), не техника.
        "--add-dir", str(ROOT), *([str(FRAMEWORK)] if FRAMEWORK != ROOT else []),
        *[str(p) for p in peer_repos(agent)],
        *[str(REPOS[a]) for a in granted_edit(agent, task) if a not in VISIBLE[agent]],
        *[str(p) for p in EXTRA_READ_DIRS.get(agent, ())],
        *([str(review_repo(agent, task))] if review_repo(agent, task) else []),
        "--output-format", "json",
        "-n", f"auto-{task['id']}",
        *(["--agent", AGENT_DEF[agent]] if agent in AGENT_DEF else []),
    ]
    # Модель задачи: payload.model (например "claude-fable-5-2"), по решению
    # владельца. Без поля — модель по умолчанию claude.
    model = (task.get("payload") or {}).get("model") or AGENT_ENTRY.get(agent, {}).get("model")
    if isinstance(model, str) and model.strip():
        cmd += ["--model", model.strip()]
    sandbox = sandbox_settings(agent, task)
    if sandbox:
        cmd += ["--settings", sandbox]
    # payload.deny_read: файлы своего репозитория, которые агенту в
    # этой задаче читать нельзя — слепота критика к выводам исследователя.
    # Пути относительно репозитория, можно с * и **. Держит встроенные
    # инструменты и распознаваемые команды (cat, head, grep); песочница своё
    # чтение не запрещает (разрешение чтения сильнее запрета) — поэтому каждое
    # нарушение слепоты критик обязан записать сам (critic-procedure, раздел 1).
    blind = (task.get("payload") or {}).get("deny_read") if from_director(task) else None
    if isinstance(blind, list) and blind:
        i = cmd.index("--disallowedTools") + 1
        cmd[i] += "".join(f" Read({rule_path(cwd)}/{p.lstrip('/')})" for p in blind if isinstance(p, str))
        log(t("daemon.run.blind", tid=task["id"], files=", ".join(blind)))
    # MCP-сервер tasks — на одну эту задачу. Закрывают её (close, block) агент с правкой и ответ агенту-спрашивающему
    # (отвечает сам); на подготовке плана и в обычном вопросе задачу закрывает демон — там только show.
    closes = not task.get("_prepare") and (not question or question_agent(task.get("from")) is not None)
    tools = ["show"] + (["close", "block"] if closes else [])
    mcp = mcp_config(agent, task["id"])
    cmd += ["--mcp-config", str(mcp)]
    i = cmd.index("--allowedTools") + 1
    cmd[i] += " " + " ".join(f"mcp__tasks__{t}" for t in tools)
    if AGENT_MCP.get(agent) and not question:
        cmd[i] += " " + " ".join(f"mcp__{n}" for n in AGENT_MCP[agent])
    turns = (task.get("payload") or {}).get("max_turns")
    cmd += ["--max-turns", str(turns if isinstance(turns, int) and turns > 0 else MAX_TURNS)]
    if dry_run:
        shown = [("<prompt>" if a == cmd[cmd.index("-p") + 1] else a) for a in cmd]
        log(t("daemon.run.dry", cwd=cwd, cmd=" ".join(shown)))
        return 0

    log(t("daemon.run.start", tid=task["id"], agent=agent, cwd=cwd))
    # start_new_session: агент в своей группе процессов, чтобы Ctrl+C по
    # демону не убивал его на полуслове — останавливаем осознанно.
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace",
                            # Сборки (Next, Xcode) идут дольше 2 минут — стандартного
                            # лимита команды; без этого агент уводит сборку в фон и не ждёт.
                            # Без CLAUDE_CODE_CHILD_SESSION: с ней дочерняя сессия не пишет журнал
                            # — демон, запущенный из окна Claude Code, её наследует.
                            env={**{k: v for k, v in os.environ.items()
                                    if k != "CLAUDE_CODE_CHILD_SESSION"},
                                 "ORCH_TASK": task["id"],   # window-busy-hook: это задача демона, не окно
                                 "BASH_DEFAULT_TIMEOUT_MS": "600000",
                                 "BASH_MAX_TIMEOUT_MS": "1200000", **AGENT_ENV.get(agent, {}),
                                 **({} if question else secret_env(agent))},
                            **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
                               if WINDOWS else {"start_new_session": True}))
    with STATE_LOCK:
        RUNNING[task["id"]]["proc"] = proc
    try:
        # payload.timeout_s — длинная задача от директора, не больше 4 часов.
        limit = (task.get("payload") or {}).get("timeout_s") if from_director(task) else None
        limit = min(int(limit), 4 * 3600) if isinstance(limit, int) and limit > 0 else TASK_TIMEOUT
        out, err = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        log(t("daemon.run.timeout", tid=task["id"], limit=limit))
        kill_group(proc, signal.SIGKILL)
        proc.communicate()
        return -1
    proc = type("R", (), {"stdout": out, "stderr": err,
                          "returncode": proc.returncode})
    save_run(task, agent, proc)

    # В JSON-выводе приходит стоимость и признак ошибки — без них автономная
    # работа идёт вслепую.
    try:
        res = json.loads(proc.stdout)
        log(t("daemon.run.cost", tid=task["id"], cost=res.get("total_cost_usd", 0),
              turns=res.get("num_turns", "?"), secs=res.get("duration_ms", 0) / 1000,
              state=t("daemon.run.state_error" if res.get("is_error") else "daemon.run.state_ok")))
        if res.get("subtype") == "error_max_turns":
            log(t("daemon.run.max_turns", tid=task["id"], sid=res.get("session_id")))
        if res.get("is_error"):
            return 1
    except (json.JSONDecodeError, TypeError):
        log(t("daemon.run.bad_json", tid=task["id"]))

    if proc.returncode != 0:
        log(t("daemon.run.exit_code", tid=task["id"], code=proc.returncode, err=proc.stderr[-400:]))
    return proc.returncode


def refuse(task, reason):
    """Демон не берёт задачу: pending → blocked с причиной (в журнал log.jsonl такой отказ не пишется)."""
    try:
        STORE.block(task["id"], reason, journal=False)
    except taskstore.TaskError as exc:
        log(t("daemon.refuse.fail", tid=task["id"], exc=exc))


def handle(task, dry_run=False):
    """Проверки и заявка (в главном потоке). task — ждущая задача из STORE.find.
    Возвращает (agent, task, claimed) или None."""
    name = f"{task['id']}.json"
    if task.get("status") != "pending":
        # Файл без суффикса статуса — это новая задача; иной status внутри значит,
        # что автор ошибся (например, агент записал "new", и задача простояла
        # молча; «new», пустой и отсутствующий статус хранилище читает как pending).
        # Пишем один раз на файл, чтобы не засорять журнал каждые 10 с.
        if name not in WARNED_STATUS:
            WARNED_STATUS.add(name)
            status = repr(task.get("status"))
            log(t("daemon.handle.bad_status", name=name, status=status))
            notify(t("daemon.handle.not_taken"), t("daemon.handle.not_taken_text", name=name, status=status))
        return
    if question_agent(task.get("from")) is not None and task.get("type") != "question":
        # Агент-спрашивающий только спрашивает (docs/protocol.md): работу в
        # проектах ему не выдать, даже по ошибке.
        if name not in WARNED_STATUS:
            WARNED_STATUS.add(name)
            log(t("daemon.handle.asker_type", name=name, sender=task.get("from"), type=repr(task.get("type"))))
            notify(t("daemon.handle.not_taken"), t("daemon.handle.asker_only_questions", name=name, sender=task.get("from")))
        return
    agent = task.get("to")
    if agent not in REPOS:
        log(t("daemon.handle.skip_unknown", name=name, agent=repr(agent)))
        return
    if questions_only(agent) and not manual_mode(agent) and task.get("type") != "question":
        log(t("daemon.handle.questions_only", tid=task.get("id"), agent=agent, type=repr(task.get("type"))))
        if not dry_run:
            refuse(task, t("daemon.handle.questions_only_reason", agent=agent, type=repr(task.get("type"))))
        return
    sender = task.get("from")
    if sender in MANAGES and agent not in MANAGES[sender]:
        # PM группы ставит задачи только агентам своей группы (шаблон pm-group).
        log(t("daemon.handle.out_of_group", tid=task.get("id"), sender=sender, agent=agent))
        notify(t("daemon.handle.out_of_group_title"), f"{name}: {sender} → {agent}")
        if not dry_run:
            refuse(task, t("daemon.handle.out_of_group_reason", sender=sender, agent=agent))
        return

    if manual_mode(agent) and task.get("type") != "question":
        # Режим «вручную»: в фоне агент только готовит план; выполняет владелец
        # в своём окне — /resume сессии auto-<id> и «выполняй».
        task["_prepare"] = True
    stop = rate_limited(task)
    if stop:
        log(t("daemon.handle.throttle", tid=task["id"], stop=stop))
        notify(t("daemon.handle.throttle_title"), f"{task['id']}: {stop}")
        if not dry_run:
            refuse(task, t("daemon.limit.reason", stop=stop))
        return

    if dry_run:
        log(t("daemon.handle.dry_take", tid=task["id"], agent=agent))
        run_agent(agent, task, STORE.path(task["id"]), dry_run=True)
        return

    if not STORE.claim(task["id"]):
        return                      # задачу уже забрал кто-то другой
    return agent, task, STORE.path(task["id"])


def execute(agent, task, claimed):
    """Запуск агента и разбор итога — в своём потоке."""
    try:
        _execute(agent, task, claimed)
    except Exception as exc:          # поток не должен молча умереть
        log(t("daemon.execute.error", tid=task["id"], exc=repr(exc)))
        notify(t("daemon.execute.error_title"), f"{task['id']}: {exc!r}"[:200])
    finally:
        with STATE_LOCK:
            RUNNING.pop(task["id"], None)


def _execute(agent, task, claimed):
    tid = task["id"]
    code = run_agent(agent, task, claimed)

    # Подготовка задачи «вручную»: план есть — задача ждёт владельца.
    if task.get("_prepare") and STORE.state(tid) == "processing":
        STORE.drop_stray(tid)   # агент мог записать копию с итогом
        plan = ANSWERS / f"{tid}.md"
        text = plan.read_text(encoding="utf-8", errors="replace").lstrip() if plan.exists() else ""
        if text and not i18n.is_cant_answer(text):
            STORE.set_manual(tid)
            log(t("daemon.execute.plan_ready", tid=tid, agent=agent))
            plan_ready(agent, task)
            notify(t("daemon.execute.plan_ready_title"), f"{agent}: {tid}")
        else:
            finalize(task, "blocked" if text else "failed",
                     note=t("daemon.execute.note_agent_cant" if text else "daemon.execute.note_no_plan"))
        return

    # Вопрос не от агента-спрашивающего: задачу закрывает демон по файлу ответа —
    # агенту в dontAsk без песочницы закрывать её нечем (Windows).
    if task.get("type") == "question" and question_agent(task.get("from")) is None and STORE.state(tid) == "processing":
        STORE.drop_stray(tid)   # агент мог записать копию
        ans = ANSWERS / f"{tid}.md"
        if ans.exists():
            cant = i18n.is_cant_answer(ans.read_text(encoding="utf-8", errors="replace"))
            finalize(task, "blocked" if cant else "completed",
                     note=t("daemon.execute.note_question"))
            return

    # Windows, агент с правкой: запасной путь — итог файлом ANSWERS/<id>.md с первой строкой «ИТОГ: …»
    # (win_close_hint); машина со старым кодом закрывает только так.
    if WINDOWS and task.get("type") != "question" and STORE.state(tid) == "processing":
        res = ANSWERS / f"{tid}.md"
        head = res.read_text(encoding="utf-8", errors="replace").lstrip().split("\n", 1)[0].strip("`*# ") if res.exists() else ""
        rest = i18n.split_result(head)
        final = rest.strip().strip("`").lower() if rest is not None else ""
        if final in ("completed", "failed", "blocked"):
            finalize(task, final, note=t("daemon.execute.note_result_file"))
            if final == "blocked":
                notify(t("daemon.execute.need_owner"), f"{tid} ({agent})")
            return

    # Агент должен был закрыть задачу сам (tasks close / block; по старому пути — переименованием файла).
    # Если не сделал — закрываем мы.
    cur = STORE.state(tid)
    if cur == "processing":
        # Агент не закрыл задачу — значит, не дошёл до конца (например, ушёл,
        # не дождавшись фоновой сборки). Код выхода 0 здесь ничего не значит:
        # ставим failed и зовём pm разобрать, а не делаем вид, что всё готово.
        finalize(task, "failed",
                 note=t("daemon.execute.not_closed_note", code=code))
        notify(t("daemon.execute.not_closed_title"), t("daemon.execute.not_closed_text", tid=tid, agent=agent))
    else:
        # Запись в log.jsonl делает хранилище: tasks close — в момент закрытия, закрытие переименованием
        # файла (старый путь) — здесь. Агент в первом автономном прогоне проставил выдуманное время 00:00:00.
        if cur in ("completed", "failed", "blocked"):
            final, _ = STORE.observe_closed(tid)
        else:
            final = "unknown"
            STORE.append_log({"ts": now_iso(), "from": task["from"], "to": task["to"],
                              "task_id": tid, "status": final})
        log(t("daemon.execute.self_closed", tid=tid, final=final))
        if final != "unknown":
            check_closed_file(task)
            if task.get("from") in MANAGES and final in ("completed", "failed", "blocked"):
                queue_review(task, STORE.path(tid), final)
            if final == "completed":
                cancel_superseded(task)
            elif final in ("failed", "blocked"):
                phone(f"{task.get('to')}: {final} — {tid}", task_title(task), high=True)
        if task.get("type") == "question" and not (ANSWERS / f"{tid}.md").exists():
            log(t("daemon.execute.no_answer", tid=tid))
            notify(t("daemon.execute.no_answer_title"), f"{tid} ({agent})")

    # Заблокированные задачи требуют владельца — зовём.
    if STORE.state(tid) == "blocked":
        notify(t("daemon.execute.need_owner"), f"{tid} ({agent})")
        log(t("daemon.execute.blocked", tid=tid))


def git_bus(*args):
    return subprocess.run(["git", "-C", str(BUS), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


LAST_BUS_SYNC = [0.0]
DAEMON_FILE = Path(__file__).resolve()
RESTART_PENDING = [False]   # Windows: новый код пришёл с git pull — перезапуститься


def restart_if_pending():
    """Перезапуск на новом коде, когда агентов нет (Windows: код приходит git pull)."""
    if not RESTART_PENDING[0]:
        return
    with STATE_LOCK:
        if RUNNING:
            return
    log(t("daemon.restart.log"))
    LOCK.unlink(missing_ok=True)
    os.execv(sys.executable, [sys.executable, str(DAEMON_FILE)])
# Сводка состояния машины в шине (pm видит агентов Windows):
# status/<machine>.json — при каждом изменении и не реже раза в 15 минут.
# Устарела больше чем на 20 минут — демон или машина не работают.
STATUS_EVERY = 900
LAST_STATUS = {"body": None, "at": 0.0}


# Резервные копии базы задач (sqlite): демон сам, раз в 15 минут; расписания ОС не нужны.
# Состояние — в status.json (индикатор, Пульт): последняя хорошая копия по поколениям, внешняя.
BACKUP_EVERY = 900
BACKUP = {"at": 0.0, "alerted": False, "check": None}


def backup_status():
    if STORE.kind != "sqlite":
        return {"enabled": False, "store": STORE.kind}
    try:
        st = backups.status(ROOT)
    except OSError as exc:
        return {"enabled": True, "error": str(exc)}
    return {"enabled": True, **st, "check": BACKUP["check"]}


def do_backups(force=False):
    """Копии базы по таймеру. Проверка живой базы — до любой копии; не прошла — копии не трогаются,
    строка в журнал и сообщение в Пульт (один раз за непрерывную неисправность)."""
    if DRY or STORE.kind != "sqlite":
        return
    if not force and time.time() - BACKUP["at"] < BACKUP_EVERY:
        return
    BACKUP["at"] = time.time()
    try:
        rep = backups.run(STORE, ROOT, log=log)
    except Exception as exc:   # диск, права: демон из-за копий не падает
        rep = {"ok": False, "error": t("daemon.backup.failed", exc=exc), "last_good": backup_status().get("last_good")}
        log(t("daemon.backup.log_error", error=rep["error"]))
    if rep["ok"]:
        BACKUP["check"] = {"ok": True, "at": now_iso()}
        if BACKUP["alerted"]:
            BACKUP["alerted"] = False
            pult_message(t("daemon.backup.restored"))
        if rep["made"] != ["latest"] or rep["offsite"]:
            log(t("daemon.backup.made",
                  list=", ".join(rep["made"] + ([t("daemon.backup.offsite")] if rep["offsite"] else []))))
        return
    BACKUP["check"] = {"ok": False, "at": now_iso(), "error": rep["error"]}
    if not BACKUP["alerted"]:
        BACKUP["alerted"] = True
        lg = rep.get("last_good") or t("daemon.backup.none")
        text = (t("daemon.backup.integrity", good=lg)
                if rep.get("integrity") else t("daemon.backup.not_made", error=rep["error"], good=lg))
        pult_message(text)
        phone(t("daemon.backup.phone_title"), text, high=True)


# Самодиагностика при старте: быстрый проход (без сети, без запуска claude), итог — в журнал одной строкой и
# в status.json (поле doctor: время, ошибки, предупреждения). Ничего не чинит и ничего не меняет.
DOCTOR = {"result": None}


def run_doctor():
    try:
        checks = diagnose.run_checks(ROOT, quick=True, self_daemon=True)
    except Exception as exc:    # диагностика демон не роняет
        log(t("daemon.doctor.fail", exc=exc))
        return
    DOCTOR["result"] = diagnose.doctor_status(checks)
    s = diagnose.summary(checks)
    errs = [c["title"] for c in checks if c["status"] == "error"]
    log(t("daemon.doctor.line", summary=diagnose.summary_line(s)) + (f" — {'; '.join(errs)}" if errs else "")
        + (t("daemon.doctor.more") if s["errors"] or s["warnings"] else ""))


def repair_bus_origin():
    """Разово при старте: задачи, перенесённые импортом с origin='local', хотя их файл лежит в шине, получают
    origin='bus', файл в шине приводится к статусу базы (см. SqliteStore.repair_bus_origin). Идемпотентно."""
    if DRY or STORE.kind != "sqlite":
        return
    try:
        rep = STORE.repair_bus_origin(agents=set(REPOS), backup_folder=backups.backups_dir(ROOT))
    except Exception as exc:   # починка демон не роняет
        log(t("daemon.repair.fail", exc=exc))
        return
    if rep["error"]:
        log(t("daemon.repair.error", error=rep["error"]))
    for tid, was, now in rep["fixed"]:
        log(t("daemon.repair.fixed", tid=tid, was=was, now=now))
    for tid, why in rep["skipped"]:
        log(t("daemon.repair.skipped", tid=tid, why=why))
    if rep["backup"]:
        log(t("daemon.repair.backup", path=rep["backup"]))


def status_body():
    with STATE_LOCK:
        running = [{"task": tid, "agent": r["task"].get("to"), "type": r["task"].get("type"),
                    "started": r.get("started")} for tid, r in RUNNING.items()]
    queue = {}
    for agent in REPOS:
        n = len(STORE.find(to=agent, status="pending", ref=True))
        if n:
            queue[agent] = n
    try:
        tail = DAEMON_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
    except OSError:
        tail = []
    return {"machine": MACHINE, "pid": os.getpid(), "agents": sorted(REPOS),
            "paused": sorted(PAUSED), "running": running, "queue": queue, "log_tail": tail,
            "backups": backup_status(), "doctor": DOCTOR["result"]}


# Значки у часов: своя машина — локальная сводка
# каждый проход; перезапуск по просьбе — файл restart.request, демон ждёт, пока агенты закончат.
LOCAL_STATUS = ROOT / "orchestrator" / "status.json"
RESTART_REQUEST = ROOT / "orchestrator" / "restart.request"
SYNC_REQUEST = ROOT / "orchestrator" / "sync.request"


def write_local_status():
    try:
        tmp = LOCAL_STATUS.with_suffix(".tmp")
        tmp.write_text(json.dumps({"updated": now_iso(), **status_body(),
                                   "restart_pending": RESTART_PENDING[0],
                                   "bus_synced": datetime.fromtimestamp(LAST_BUS_SYNC[0]).astimezone()
                                   .isoformat(timespec="seconds") if LAST_BUS_SYNC[0] else None},
                                  ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, LOCAL_STATUS)
    except OSError:
        pass


def check_restart_request():
    if RESTART_REQUEST.exists():
        RESTART_REQUEST.unlink(missing_ok=True)
        if not RESTART_PENDING[0]:
            RESTART_PENDING[0] = True
            log(t("daemon.restart.requested"))


def write_status():
    body = status_body()
    if body == LAST_STATUS["body"] and time.time() - LAST_STATUS["at"] < STATUS_EVERY:
        return
    LAST_STATUS.update(body=body, at=time.time())
    out = BUS / "status" / f"{MACHINE}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"updated": now_iso(), **body}, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")


BUS_FAIL = {"since": None, "alerted": False}
MSG_KNOWN = set()
MSG_PRIMED = [False]


def bus_trouble(failed):
    """Шина не обменивается дольше 15 минут — один раз на телефон; снова — только после восстановления."""
    if not failed:
        if BUS_FAIL["alerted"]:
            phone(t("daemon.bus.back", machine=MACHINE))
        BUS_FAIL.update(since=None, alerted=False)
        return
    BUS_FAIL["since"] = BUS_FAIL["since"] or time.time()
    if not BUS_FAIL["alerted"] and time.time() - BUS_FAIL["since"] > 900:
        BUS_FAIL["alerted"] = True
        phone(t("daemon.bus.down_title", machine=MACHINE), t("daemon.bus.down_text"), high=True)


def new_messages_to_phone():
    """Новые сообщения Пульта с другой машины (не от владельца) — на телефон: от кого и кому, без текста."""
    d = BUS / "messages"
    names = {f.name for f in d.glob("*.json")} if d.is_dir() else set()
    fresh = names - MSG_KNOWN
    MSG_KNOWN.update(names)
    if not MSG_PRIMED[0]:   # первый обмен после старта — только запомнить
        MSG_PRIMED[0] = True
        return
    for name in sorted(fresh):
        try:
            m = json.loads((d / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        owners = set(i18n.variants("daemon.sender.owner"))
        if m.get("machine") == MACHINE or m.get("from") in owners or m.get("to") not in (MACHINE, "all"):
            continue
        hm = re.match(r"\s*([\w-]+ → [\w-]+)[.:]", str(m.get("text", "")))   # «агент → директор.» — кому
        head = hm.group(1) if hm else ""
        phone(t("daemon.bus.msg_title", sender=m.get("from")),
              (head or t("daemon.bus.msg_new")) + t("daemon.bus.msg_open"), high=True)


def bus_sync(force=False):
    """Шина задач: подтянуть, перенести «свои» задачи, отправить.

    Демоны отправляют шину сами (с разрешения владельца); хук pre-push
    проверяет каждую отправку. Шины нет — тихо пропускаем (машина без Windows).
    """
    if not (BUS / ".git").exists():
        return
    if not force:
        if time.time() - LAST_BUS_SYNC[0] < BUS_SYNC_SECONDS - BUS_SLOT[1] + BUS_SLOT[0]:
            return
        if not BUS_SLOT[0] <= datetime.now().second < BUS_SLOT[1]:
            return
    LAST_BUS_SYNC[0] = time.time()
    if MACHINE != "mac" and (ROOT / ".git").exists():
        # Протокол и реестр на Windows — клон репозитория pm, только чтение.
        for repo in dict.fromkeys((ROOT, FRAMEWORK)):   # код — фреймворк, реестр — компания
            old_head, new_head, restart = codesync.pull_repo(repo, code=(repo == FRAMEWORK))
            if restart:
                RESTART_PENDING[0] = True
                log(t("daemon.bus.code_updated", old=old_head[:7], new=new_head[:7]))
    with STATE_LOCK:
        r = git_bus("pull", "--rebase", "--autostash", "-q")
        if r.returncode != 0:
            log(t("daemon.bus.pull_failed", err=r.stderr.strip()[-300:]))
            git_bus("rebase", "--abort")
            bus_trouble(True)
            return
        bus_trouble(False)
        new_messages_to_phone()
        # Задачи агентам этой машины, пришедшие с другой (например Windows-агент
        # спрашивает Mac-агента), переносим в обычный inbox.
        if MACHINE == "mac":
            moved, refused = STORE.receive_from_bus(BUS / "inbox", REPOS)
            for tid, agent in moved:
                log(t("daemon.bus.arrived", tid=tid, agent=agent))
            for tid, agent, why in refused:
                log(t("daemon.bus.refused", tid=tid, agent=agent, why=why))
                pult_message(t("daemon.bus.refused_msg", tid=tid, agent=agent, why=why))
        write_status()
        git_bus("add", "-A")
        if git_bus("diff", "--cached", "--quiet").returncode != 0:
            git_bus("commit", "-q", "-m", t("daemon.bus.commit", machine=MACHINE, ts=now_iso()))
        # Отправлять и чужие локальные коммиты (pm закоммитил задачу в шину сам):
        # раньше они ждали следующей сводки, до 15 минут.
        ahead = git_bus("rev-list", "--count", "@{u}..HEAD")
        if ahead.returncode != 0 or ahead.stdout.strip() in ("", "0"):
            return
        r = git_bus("push", "-q")
        if r.returncode != 0:
            # Другая машина успела раньше — подтянуть её коммиты и отправить ещё раз.
            if git_bus("pull", "--rebase", "--autostash", "-q").returncode == 0:
                r = git_bus("push", "-q")
            else:
                git_bus("rebase", "--abort")
        if r.returncode != 0:
            log(t("daemon.bus.push_failed", err=r.stderr.strip()[-300:]))
            bus_trouble(True)
            return
        sync_ping()


def link_remote_inboxes():
    """На Mac папка inbox Windows-агента — ссылка в шину: pm кладёт задачу как обычно."""
    if MACHINE != "mac" or not (BUS / ".git").exists():
        return
    for agent in REMOTE:
        if STORE.link_remote_inbox(agent, BUS / "inbox" / agent):
            log(t("daemon.bus.linked", agent=agent, machine=REMOTE[agent]))


def busy_repos():
    with STATE_LOCK:
        return {r["repo"] for r in RUNNING.values()}


def intake_new(dry_run=False):
    """Приёмник inbox/<агент>/: проверить новые <id>.json (STORE.intake). Отказ — сообщением в Пульт,
    файл не затирает существующую задачу. Возвращает id, которые в этот проход брать нельзя."""
    skip = set()
    for p in STORE.intake(dry_run=dry_run, agents=set(REPOS)):
        skip.add(p.id)
        if p.action == "waiting":
            log(t("daemon.intake.skip", name=p.path.name, reason=p.reason))
            continue
        log(t("daemon.intake.refusal", tid=p.id, reason=p.reason) + (t("daemon.intake.dry_note") if dry_run else ""))
        if not dry_run:
            pult_message(t("daemon.intake.refusal_msg", tid=p.id, to=p.to, reason=p.reason, name=p.path.name))
            notify(t("daemon.intake.refusal_title"), f"{p.id}: {p.reason}"[:200])
    return skip


def scan(dry_run=False):
    reload_registry()
    if not dry_run:
        link_remote_inboxes()
        # «Синхронизировать сейчас» в Пульте и каждое отправленное сообщение — файл sync.request:
        # обмен с шиной вне своей полуминуты, не позже следующего прохода
        forced = SYNC_REQUEST.exists()
        if forced:
            SYNC_REQUEST.unlink(missing_ok=True)
        bus_sync(force=forced)
    if not dry_run:
        check_manual_tasks()
        check_superseded()
        flush_plans()
    # Приёмник: новые <id>.json в папках (от человека, PM, хука, скрипта) проверяются по SCHEMA.
    skip = intake_new(dry_run)
    for agent in REPOS:
        if not STORE.has_agent(agent):
            continue
        if agent in PAUSED:
            # Пауза проекта (поле реестра paused): задачи ждут в
            # очереди; предупреждаем один раз на задачу.
            for r in STORE.find(to=agent, status="pending", ref=True):
                if r.id not in PAUSE_WARNED:
                    PAUSE_WARNED.add(r.id)
                    log(t("daemon.scan.paused", tid=r.id, agent=agent))
            continue
        # только ждущие задачи (pending): остальные статусы — не наши
        for task in STORE.find(to=agent, status="pending"):
            if task["id"] in skip:
                continue
            if dry_run:
                handle(task, dry_run=True)
                continue
            with STATE_LOCK:
                full = len(RUNNING) >= MAX_PARALLEL
            if full:
                return
            if REPOS[agent] in busy_repos():
                break               # в этом репозитории уже работает агент — ждём
            got = handle(task)
            if not got:
                continue
            a, task, claimed = got
            with STATE_LOCK:
                RUNNING[task["id"]] = {"proc": None, "task": task, "path": claimed,
                                       "repo": REPOS[a], "started": now_iso()}
            th = threading.Thread(target=execute, args=(a, task, claimed),
                                  name=task["id"], daemon=True)
            th.start()
            THREADS.append(th)
            break                   # одна задача на агента за проход


def shutdown(signum=None, frame=None):
    """Остановка: снять работающих агентов и вернуть их задачи в очередь.

    Без этого kill демона оставляет claude -p работать без присмотра, а
    задача навсегда виснет в processing.
    """
    with STATE_LOCK:
        items = list(RUNNING.values())
    for item in items:
        proc, task = item["proc"], item["task"]
        if proc is not None and proc.poll() is None:
            log(t("daemon.shutdown.stopping", tid=task["id"], pid=proc.pid))
            # Сначала SIGINT, как Ctrl+C в терминале: claude успевает записать
            # сессию (её потом можно продолжить --resume). Потом SIGTERM, SIGKILL.
            kill_group(proc, signal.SIGINT)
    for item in items:
        proc = item["proc"]
        if proc is None:
            continue
        for sig, wait in ((None, 15), (signal.SIGTERM, 10)):
            if sig:
                kill_group(proc, sig)
            try:
                proc.wait(timeout=wait)
                break
            except subprocess.TimeoutExpired:
                continue
        else:
            kill_group(proc, signal.SIGKILL)
    for item in items:
        task = item["task"]
        if STORE.state(task["id"]) == "processing":
            try:
                STORE.recover(task["id"])
                log(t("daemon.shutdown.requeued", tid=task["id"]))
            except taskstore.TaskError as exc:
                log(t("daemon.shutdown.not_requeued", tid=task["id"], exc=exc))
    LOCK.unlink(missing_ok=True)
    log(t("daemon.shutdown.stopped"))
    os._exit(0)


def recover_orphans():
    """Вернуть в pending задачи, брошенные в processing упавшим демоном.

    Демон единственный на машине (см. acquire_lock), поэтому на старте
    никто не может держать задачу в работе: всё, что лежит в
    статусе processing, осиротело при прошлом падении. Но если итог уже записан
    (answers/<id>.md начинается с «ИТОГ: …», например задачу выполнили вне демона), —
    закрыть с этим итогом, а не запускать снова.
    """
    for ref in STORE.find(status="processing", ref=True):
        if ref.to not in REPOS:
            continue
        final = answer_final(ref.id)
        if final:
            close_by_answer(ref.id, final, t("daemon.close.how_orphan"))
            continue
        try:
            STORE.recover(ref.id)
        except taskstore.TaskError as exc:
            log(t("daemon.shutdown.not_requeued", tid=ref.id, exc=exc))
            continue
        log(t("daemon.orphan.requeued", tid=ref.id))


def acquire_lock():
    """Один демон на машину: второй запуск должен упасть, а не дублировать работу."""
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            pid = int(LOCK.read_text(encoding="utf-8").strip())
            if WINDOWS:
                # os.kill на Windows не проверяет, а завершает процесс. Номера процессов
                # Windows раздаёт повторно: живым считаем, только если это python.
                out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                     capture_output=True).stdout.decode("cp866", "replace").lower()
                if f'"{pid}"' not in out or "python" not in out:
                    raise ProcessLookupError
            else:
                os.kill(pid, 0)                 # процесс жив
        except (ValueError, ProcessLookupError, PermissionError, OSError):
            log(t("daemon.lock.orphan"))
            LOCK.unlink(missing_ok=True)
            return acquire_lock()
        log(t("daemon.lock.running_log", pid=pid))
        print(t("daemon.lock.running", pid=pid), file=sys.stderr)
        sys.exit(1)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)


def ensure_work_dirs():
    """Рабочие папки демона создаёт он сам: у свежей компании их нет (раньше падало на runs/)."""
    for d in (ROOT / "orchestrator", RUNS, ANSWERS, INBOX):
        d.mkdir(parents=True, exist_ok=True)


def main():
    ap = argparse.ArgumentParser(description=t("daemon.main.description"))
    ap.add_argument("--once", action="store_true", help=t("daemon.main.help_once"))
    ap.add_argument("--dry-run", action="store_true", help=t("daemon.main.help_dry"))
    args = ap.parse_args()

    if args.dry_run:
        log(t("daemon.main.dry_banner"))
        scan(dry_run=True)
        return

    ensure_work_dirs()
    acquire_lock()
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        log(t("daemon.main.started", pid=os.getpid(), poll=POLL_SECONDS, n=MAX_PARALLEL))
        reload_registry()
        log(t("daemon.main.registry", n=len(REPOS)))
        recover_orphans()
        repair_bus_origin()
        doctor_th = threading.Thread(target=run_doctor, name="doctor", daemon=True)
        doctor_th.start()
        THREADS.append(doctor_th)
        listener_stop = threading.Event()
        threading.Thread(target=sync_listener, args=(listener_stop,), name="ntfy-sync", daemon=True).start()
        while True:
            scan()
            do_backups()
            check_restart_request()
            write_local_status()
            restart_if_pending()
            if args.once:
                for th in THREADS:
                    th.join()
                break
            time.sleep(POLL_SECONDS)
    finally:
        flush_plans(force=True)
        LOCK.unlink(missing_ok=True)
        LOCAL_STATUS.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
