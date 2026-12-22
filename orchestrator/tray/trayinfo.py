#!/usr/bin/env python3
"""Состояние демонов для «Пульта» — значков у часов.

Один источник для двух значков:
  Mac     — SwiftBar запускает с --swiftbar каждые 10 с и рисует меню из вывода;
  Windows — трей (tray.ps1) запускает с --json каждые 15 с.

Своя машина: lock-файл (жив ли процесс) + orchestrator/status.json (пишет демон каждый проход).
Другая машина: status/<машина>.json в шине (пишет её демон; старше 20 минут — не отвечает).
Только чтение, кроме отметки «уведомление о сообщении показано» (messages.state.json).
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import messages as M  # noqa: E402

from company import company_root, setting  # noqa: E402  экземпляр компании и её настройки
import i18n  # noqa: E402
from i18n import t  # noqa: E402  тексты Пульта — orchestrator/locales, ключи tray.*
import taskstore  # noqa: E402  задачи — только через него
ROOT = company_root()
WINDOWS = os.name == "nt"
MACHINE = os.environ.get("ORCH_MACHINE", "windows" if WINDOWS else "mac")
OTHER = "mac" if MACHINE == "windows" else "windows"
BUS = Path(os.environ.get("ORCH_BUS", ROOT.parent / "company-bus"))
ORCH = ROOT / "orchestrator"
LOCK = ORCH / "daemon.lock"
LOCAL_STATUS = ORCH / "status.json"
RESTART_REQUEST = ORCH / "restart.request"
SYNC_REQUEST = ORCH / "sync.request"
DAEMON_LOG = ORCH / "daemon.log"
RUNS = ORCH / "runs"
if MACHINE == "mac":
    HANDOFF_LOG, ANSWERS = ROOT / "shared" / "handoff" / "log.jsonl", ROOT / "shared" / "handoff" / "answers"
    INBOX = ROOT / "shared" / "handoff" / "inbox"
else:
    HANDOFF_LOG, ANSWERS, INBOX = BUS / "log.jsonl", BUS / "answers", BUS / "inbox"
STORE = taskstore.open_store(ROOT, MACHINE, BUS, readonly=True)   # хранилище этой машины (ORCH_STORE → файл машины → настройка компании)
NAMES = {"mac": "Mac", "windows": "Windows"}
OTHER_DEAD_MIN = 20


def pid_alive(pid):
    if WINDOWS:
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, timeout=10,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            text = out.stdout.decode("cp866", errors="replace").lower()
            return f'"{pid}"' in text and "python" in text
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace").stdout
        return "daemon.py" in cmd
    except (OSError, subprocess.SubprocessError):
        return True


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def minutes_since(iso):
    try:
        return max(0, int((datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds() // 60))
    except (TypeError, ValueError):
        return None


def tail(path, n):
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def local_state():
    pid = None
    try:
        pid = int(LOCK.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    alive = bool(pid) and pid_alive(pid)
    st = read_json(LOCAL_STATUS) if alive else None
    running = []
    for r in (st or {}).get("running", []):
        running.append({**r, "minutes": minutes_since(r.get("started"))})
    return {
        "machine": MACHINE, "alive": alive, "pid": pid if alive else None,
        "status_known": st is not None,
        "running": running, "queue": (st or {}).get("queue", {}),
        "paused": (st or {}).get("paused", []),
        "backups": (st or {}).get("backups"),
        "restart_pending": bool((st or {}).get("restart_pending")) or RESTART_REQUEST.exists(),
        "stopped_by_owner": (ORCH / "stopped.flag").exists(),
        "bus_synced_sec": seconds_since((st or {}).get("bus_synced")),
        "sync_pending": SYNC_REQUEST.exists(),
        "log_tail": tail(DAEMON_LOG, 15),
        "log_path": str(DAEMON_LOG),
    }


def seconds_since(iso):
    try:
        return max(0, int((datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds()))
    except (TypeError, ValueError):
        return None


# Окна агентов, как в SlotBar: щелчок — окно VS Code с папкой агента выходит
# поверх всех. Сверху — управляющие этой машины: pm (Mac), директора и PM групп (в реестре есть
# manages) и управляющие из настройки lead_managers; ниже, вложенным меню, — остальные агенты этой машины.
LEAD_PM = set(setting("lead_managers", []))   # управляющие без поля manages (настройка компании)


def agent_windows():
    out = []
    if MACHINE == "mac":
        out.append({"agent": setting("director", "director"), "repo": str(ROOT), "manager": True, "rank": 0, "order": -1})
    for f in sorted((ROOT / "agents").glob("*.json")):
        e = read_json(f) or {}
        if e.get("machine", "mac") != MACHINE or not e.get("repo"):
            continue
        name = e.get("name") or f.stem
        repo = os.path.expanduser(e["repo"]) if not WINDOWS else e["repo"]
        manager = bool(e.get("manages")) or name in LEAD_PM
        same = next((w for w in out if w["repo"] == repo), None)
        if same:   # одна папка на нескольких агентов (company-ideas) — одно окно
            same["agent"] += f", {name}"
            same["manager"] = same["manager"] or manager
            continue
        out.append({"agent": name, "repo": repo, "order": e.get("order", 999), "manager": manager,
                    "rank": 1 if e.get("manages") else 2 if manager else 3})
    out.sort(key=lambda w: (w["rank"], w["order"], w["agent"]))
    return out


def other_state():
    st = read_json(BUS / "status" / f"{OTHER}.json")
    if not st:
        return {"machine": OTHER, "known": False}
    age = minutes_since(st.get("updated"))
    return {"machine": OTHER, "known": True, "age_min": age,
            "alive": age is not None and age < OTHER_DEAD_MIN,
            "running": st.get("running", []), "queue": st.get("queue", {}),
            "log_tail": st.get("log_tail", [])[-15:]}


def recent_tasks(n=10):
    out = []
    for line in reversed(tail(HANDOFF_LOG, 300)):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        tid = e.get("task_id")
        if not tid or (e.get("status") not in ("completed", "blocked", "failed") and not taskstore.is_resolution(e)):
            continue
        if any(t["task_id"] == tid for t in out):
            continue
        run = read_json(RUNS / f"{tid}.json") or {}
        res = run.get("result") if isinstance(run.get("result"), dict) else {}
        answer = ANSWERS / f"{tid}.md"
        open_path = answer if answer.exists() else (RUNS / f"{tid}.json")
        item = {"task_id": tid, "agent": e.get("to"), "status": e.get("status"),
                "ts": e.get("ts", ""), "cost": res.get("total_cost_usd"),
                "open": str(open_path) if open_path.exists() else None}
        if taskstore.is_resolution(e):
            # разбор директором: в строке меню сначала кто, что и почему, затем коротко прежний отчёт агента
            item["headline"] = " ".join(taskstore.resolution_lines(e, max_reason=120))
        out.append(item)
        if len(out) >= n:
            break
    return out


def manual_tasks():
    """Задачи «вручную» этой машины: агент в фоне подготовил план (answers/<id>.md), ждёт «выполняй».
    prompt — текст для новой сессии в окне агента."""
    out = []
    for ref in STORE.find(status="manual", ref=True):
        f, tid, agent = ref.path, ref.id, ref.to
        try:
            task = STORE.get(tid) or {}
        except taskstore.TaskError:
            continue
        plan = ANSWERS / f"{tid}.md"
        prompt = t("tray.manual.prompt", id=tid, task=f, plan=plan, result=i18n.result_word())
        reg = read_json(ROOT / "agents" / f"{agent}.json") or {}
        p = task.get("payload") if isinstance(task.get("payload"), dict) else {}
        title = " ".join(str(p.get("title") or "").split()) or " ".join(str(task.get("instruction", "")).split())
        title = title if len(title) <= 70 else title[:69] + "…"
        date = f"{tid[6:8]}.{tid[4:6]}" if len(tid) >= 8 and tid[:8].isdigit() else ""
        out.append({"id": tid, "agent": agent, "from": task.get("from"), "session": f"auto-{tid}",
                    "repo": reg.get("repo"), "title": title, "date": date,
                    "answer": str(plan),
                    "instruction": " ".join(str(task.get("instruction", "")).split()),
                    "plan": str(plan) if plan.exists() else None, "prompt": prompt})
    return out


# Окна, где идёт работа прямо сейчас: отметки пишет orchestrator/window-busy-hook
# из ~/.claude/settings.json. Демон о них не знает — это работа, данная владельцем в окне агента.
BUSY_DIR = (Path(os.environ.get("APPDATA", Path.home())) / "company-daemon" / "windows-busy" if WINDOWS
            else Path.home() / ".config" / "company-daemon" / "windows-busy")
BUSY_STALE_H = 12


def claude_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def busy_windows(wins):
    out = []
    for f in BUSY_DIR.glob("*.json") if BUSY_DIR.exists() else []:
        r = read_json(f) or {}
        mins = minutes_since(r.get("since"))
        dead = (r.get("pid") and not WINDOWS and not claude_alive(r["pid"])) or \
               mins is None or mins > BUSY_STALE_H * 60
        if dead:
            f.unlink(missing_ok=True)
            continue
        cwd = os.path.normcase(os.path.realpath(r.get("cwd") or ""))
        best = None
        for w in wins:   # самая длинная папка агента, внутри которой окно
            repo = os.path.normcase(os.path.realpath(w["repo"]))
            if (cwd == repo or cwd.startswith(repo + os.sep)) and (not best or len(repo) > len(best[1])):
                best = (w["agent"], repo)
        out.append({"agent": best[0] if best else Path(cwd).name, "minutes": mins})
    return sorted(out, key=lambda b: -b["minutes"])


def ntfy_state():
    """Настроен ли ntfy и включён ли телефон — для пунктов Пульта (названия каналов сюда не идут)."""
    try:
        sys.path.insert(0, str(ORCH))
        import ntfy
        cfg = ntfy.load()
    except Exception:
        cfg = None
    return {"configured": bool(cfg), "phone": bool(cfg and cfg.get("phone", True))}


def collect(notify=False):
    info = {"local": local_state(), "other": other_state(), "recent": recent_tasks(),
            "messages": M.overview(), "manual": manual_tasks(), "windows": agent_windows(),
            "ntfy": ntfy_state()}
    info["busy"] = busy_windows(info["windows"])
    if notify:
        info["messages"]["notify"] = M.take_new()
    return info


def mac_notify(new):
    """Уведомление macOS о новых сообщениях; текст — аргументами, не в коде скрипта."""
    for m in new[:3]:
        title = t("tray.notify.title", sender=m.get("from"), machine=M.TARGETS.get(m.get("machine"), m.get("machine")))
        subprocess.run(["osascript", "-e", "on run argv\ndisplay notification (item 2 of argv) "
                        "with title (item 1 of argv)\nend run", title, str(m.get("text"))[:240]],
                       capture_output=True, timeout=10, check=False)


# ---------- SwiftBar (Mac) ----------

ICON = {"completed": "✅", "blocked": "⛔️", "failed": "❌", "cancelled": "➖", "pending": "🔁"}


def clean(s):
    # «|» — разделитель параметров SwiftBar; строки с «-» в начале — вложенное меню
    return str(s).replace("|", "¦").lstrip("-") or " "


def fmt_queue(q):
    return ", ".join(f"{a} {n}" for a, n in sorted(q.items())) or t("tray.queue.empty")


def fmt_running(r):
    m = r.get("minutes")
    return f"{r.get('agent')} — {r.get('task')}" + (f", {m} {t('tray.unit.min')}" if m is not None else "")


def swiftbar(info):
    loc, oth = info["local"], info["other"]
    here = Path(__file__).resolve().parent / "mac" / "action.sh"
    act = lambda a: f"| bash={here} param1={a} terminal=false refresh=true"
    n = len(loc["running"])
    msgs = info["messages"]
    mail = f" ✉️{msgs['unread']}" if msgs["unread"] else ""
    # Цвет и число — только задачи демона; 💬N — окна, где работа идёт прямо в окне (их демон не видит)
    busy = info["busy"]
    talk = f" 💬{len(busy)}" if busy else ""
    if not loc["alive"]:
        print(f"🔴{talk}{mail}")
    elif n:
        print(f"🟡 {n}{talk}{mail}")
    else:
        print(f"🟢{talk}{mail}")
    print("---")
    name = NAMES[loc["machine"]]
    print(f"{t('tray.title', machine=name)} | color=gray size=11")
    if loc["alive"]:
        print(t("tray.daemon.running", name=name, pid=loc["pid"]))
        if not loc["status_known"]:
            print(f"{t('tray.daemon.no_status')} | color=gray")
        if n:
            print(f"⚙️ {t('tray.daemon.doing', n=n)}")
            for r in loc["running"]:
                print(f"   {clean(fmt_running(r))}")
        else:
            print(f"⚙️ {t('tray.daemon.doing_none')}")
        print(f"{t('tray.queue.line', q=clean(fmt_queue(loc['queue'])))}")
        if loc["paused"]:
            print(f"{t('tray.paused', list=clean(', '.join(loc['paused'])))} | color=gray")
        if loc["restart_pending"]:
            print(f"{t('tray.restart_pending')} | color=orange")
    else:
        print(f"{t('tray.daemon.stopped', name=name)} | color=red")
    if busy:
        print(f"💬 {t('tray.busy', n=len(busy))}")
        for b in busy:
            print(f"   {clean(b['agent'])} — {b['minutes']} {t('tray.unit.min')}")
    else:
        print(f"💬 {t('tray.busy_none')} | color=gray")
    print("---")
    if loc["alive"]:
        print(f"{t('tray.act.restart')} {act('restart')}")
        print(f"{t('tray.act.hardrestart')} {act('hardrestart')}")
        print(f"{t('tray.act.stop')} {act('stop')}")
    else:
        print(f"{t('tray.act.start')} {act('start')}")
    print(f"{t('tray.act.log')} {act('log')}")
    print("---")
    print(f"{t('tray.windows.head')} | color=gray size=11")
    wins = info["windows"]
    for w in (w for w in wins if w["manager"]):
        print(f"🪟 {w['agent']} | bash={here} param1=window param2={w['repo']} terminal=false")
    others = [w for w in wins if not w["manager"]]
    if others:
        print(t("tray.windows.others"))
        for w in others:
            print(f"--{w['agent']} | bash={here} param1=window param2={w['repo']} terminal=false")
    # Сообщения — пунктами главного меню, без вложенного: вложенное SwiftBar показывал отключённым
    print("---")
    for m in msgs["items"]:
        if m["unread"]:
            short = M.label(m)
            short = short if len(short) <= 90 else short[:89] + "…"
            print(f"✉️ {clean(short)} | bash={here} param1=show param2={m['id']} terminal=false refresh=true")
    sec = loc.get("bus_synced_sec")
    if loc.get("sync_pending"):
        print(f"{t('tray.sync.pending')} | color=orange")
    elif sec is not None:
        print(f"{t('tray.sync.ago', m=sec // 60, s=sec % 60)} | color=gray size=11")
    if loc["alive"]:
        print(f"{t('tray.act.sync')} {act('sync')}")
    print(f"{t('tray.act.write')} {act('write')}")
    nt = info["ntfy"]
    if nt["configured"]:
        print(t("tray.ntfy.menu"))
        print(f"--{t('tray.ntfy.subscribe')} {act('ntfy-show')}")
        print(f"--{t('tray.ntfy.phone_on' if nt['phone'] else 'tray.ntfy.phone_off')} "
              f"{act('ntfy-phone-off' if nt['phone'] else 'ntfy-phone-on')}")
        print(f"--{t('tray.ntfy.test')} {act('ntfy-test')}")
        print(f"--{t('tray.ntfy.export')} {act('ntfy-export')}")
    else:
        print(f"{t('tray.ntfy.setup')} {act('ntfy-init')}")
    print(f"{t('tray.act.show')} {act('show')}")
    if msgs["unread"]:
        print(f"{t('tray.act.readall')} {act('readall')}")
    print("---")
    print(t("tray.log.head"))
    for line in loc["log_tail"]:
        print(f"--{clean(line)} | font=Menlo size=11")
    print(t("tray.recent.head"))
    for task in info["recent"]:
        cost = f" ${task['cost']:.2f}" if isinstance(task.get("cost"), (int, float)) else ""
        label = f"{ICON.get(task['status'], '•')} {task['ts'][5:16].replace('T', ' ')} {task['agent']} {task['task_id']}{cost}"
        if task.get("headline"):
            label = f"{ICON.get(task['status'], '•')} {task['ts'][5:16].replace('T', ' ')} {task['headline']}"
        click = f"| bash=/usr/bin/open param1={task['open']} terminal=false" if task.get("open") else ""
        print(f"--{clean(label)} {click}")
    print("---")
    oname = NAMES[oth["machine"]]
    if not oth["known"]:
        print(f"{t('tray.other.unknown', name=oname)} | color=gray")
    else:
        mark = "🟢" if oth["alive"] else "🔴"
        state = t("tray.other.alive") if oth["alive"] else t("tray.other.dead")
        print(f"{mark} {t('tray.other.state', name=oname, state=state, age=oth['age_min'])}")
        rn = ", ".join(f"{r.get('agent')}" for r in oth["running"]) or t("tray.other.nobody")
        print(f"--{t('tray.other.running', names=clean(rn))}")
        print(f"--{t('tray.queue.line', q=clean(fmt_queue(oth['queue'])))}")
        print("--——————— | color=gray size=10")
        for line in oth["log_tail"]:
            print(f"--{clean(line)} | font=Menlo size=11")
    print("---")
    print(f"{t('tray.act.refresh')} | refresh=true")


def main():
    info = collect(notify="--running-count" not in sys.argv)
    if "--swiftbar" in sys.argv and not WINDOWS:
        mac_notify(info["messages"].get("notify", []))
    if "--json" in sys.argv:
        sys.stdout.reconfigure(encoding="utf-8")
        info["lang"] = i18n.current()        # язык компании: значок Windows берёт по нему каталог (tray.ps1)
        print(json.dumps(info, ensure_ascii=False))
    elif "--running-count" in sys.argv:
        print(len(info["local"]["running"]))
    else:
        swiftbar(info)


if __name__ == "__main__":
    main()
