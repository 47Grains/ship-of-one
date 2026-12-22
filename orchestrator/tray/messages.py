"""Сообщения между машинами для «Пульта».

Сообщение — файл JSON в шине: <шина>/messages/<время>-<машина>-<код>.json
  {"id", "ts", "from", "machine", "to", "text"}; to — "all", "mac" или "windows".
Доставляет шина: демон отправляет её раз в минуту, другая машина подтягивает — 1–2 минуты.
Что прочитано и о чём уже было уведомление — локально, orchestrator/messages.state.json (не в git).
Секреты, пароли и ключи сообщениями не отправлять: шина — репозиторий на GitHub.
"""
import json
import os
import secrets
from datetime import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from company import company_root  # noqa: E402  экземпляр компании
import i18n  # noqa: E402
from i18n import t  # noqa: E402
ROOT = company_root()
WINDOWS = os.name == "nt"
MACHINE = os.environ.get("ORCH_MACHINE", "windows" if WINDOWS else "mac")
BUS = Path(os.environ.get("ORCH_BUS", ROOT.parent / "company-bus"))
DIR = BUS / "messages"
STATE = ROOT / "orchestrator" / "messages.state.json"


class _Targets(dict):
    """Адресаты шины: ключи — коды, значения — подписи (подпись «всем» берётся из каталога языка)."""

    def __getitem__(self, key):
        value = super().__getitem__(key)
        return t("trmsg.to_all") if key == "all" else value

    def get(self, key, default=None):
        return self[key] if key in self else default


TARGETS = _Targets({"all": "", "mac": "Mac", "windows": "Windows"})
# Предел длины сообщения, знаков. Больше — отказ с понятной ошибкой, молчаливого среза нет.
# Обычное сообщение — 500–800 знаков, максимум около 6 КБ; длинное кладут файлом и присылают ссылку.
MAX_TEXT = 20000
# Отправитель-владелец в данных шины (поле from): слово на любом из трёх языков; прежние сообщения — «владелец».
OWNER_SENDERS = i18n.variants("daemon.sender.owner")


def send(text, to="all", sender="coo"):
    text = (text or "").strip()
    if not text:
        raise ValueError(t("trmsg.empty"))
    if len(text) > MAX_TEXT:
        raise ValueError(t("trmsg.too_long", n=len(text), max=MAX_TEXT))
    if to not in TARGETS:
        raise ValueError(t("trmsg.target", targets=", ".join(TARGETS)))
    now = datetime.now().astimezone()
    mid = f"{now:%Y%m%d-%H%M%S}-{MACHINE}-{secrets.token_hex(2)}"
    DIR.mkdir(parents=True, exist_ok=True)
    msg = {"id": mid, "ts": now.isoformat(timespec="seconds"), "from": sender,
           "machine": MACHINE, "to": to, "text": text}
    tmp = DIR / f".{mid}.tmp"
    tmp.write_text(json.dumps(msg, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, DIR / f"{mid}.json")
    _remember(seen=[mid], notified=[mid])
    try:   # демон отправит шину сразу, не дожидаясь своей полуминуты
        (ROOT / "orchestrator" / "sync.request").touch()
    except OSError:
        pass
    return msg


def all_messages(limit=200):
    out = []
    for f in sorted(DIR.glob("*.json"))[-limit:]:
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(m, dict) and m.get("id") and m.get("text"):
            out.append(m)
    return out


def mine(m):
    """Видно на этой машине: адресовано ей или всем, либо отправлено отсюда."""
    return m.get("to") in ("all", MACHINE) or m.get("machine") == MACHINE


def incoming(m):
    """Входящее: адресовано этой машине или всем и написано не владельцем и не pm отсюда же
    (сообщение демона или директора филиала своей машине — тоже входящее)."""
    if m.get("to") not in ("all", MACHINE):
        return False
    return m.get("machine") != MACHINE or m.get("from") not in OWNER_SENDERS + ("coo", "pm")


def _state():
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
        return {"seen": set(st.get("seen", [])), "notified": set(st.get("notified", []))}
    except (OSError, ValueError):
        return {"seen": set(), "notified": set()}


def _save(st):
    known = {m["id"] for m in all_messages()}
    data = {k: sorted(v & known) for k, v in st.items()}
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE)


def _remember(seen=(), notified=()):
    st = _state()
    st["seen"].update(seen)
    st["notified"].update(notified)
    DIR.mkdir(parents=True, exist_ok=True)
    _save(st)


def mark_seen(ids=None):
    """ids=None — все входящие."""
    if ids is None:
        ids = [m["id"] for m in all_messages() if incoming(m)]
    _remember(seen=ids, notified=ids)


def overview(n=10):
    """Последние n сообщений этой машины (новые сверху) и число непрочитанных."""
    st = _state()
    items = []
    for m in reversed(all_messages()):
        if not mine(m):
            continue
        items.append({**m, "unread": incoming(m) and m["id"] not in st["seen"],
                      "outgoing": m.get("machine") == MACHINE and not incoming(m)})
    unread = sum(1 for m in items if m["unread"])
    shown = items[:n]
    # непрочитанные, не попавшие в items (старше последних n): в меню их не видно
    older = unread - sum(1 for m in shown if m["unread"])
    return {"unread": unread, "items": shown, "unread_older": older}


def take_new():
    """Непрочитанные входящие, о которых ещё не было уведомления; отмечает их уведомлёнными."""
    st = _state()
    new = [m for m in all_messages() if incoming(m) and m["id"] not in st["seen"]
           and m["id"] not in st["notified"]]
    if new:
        _remember(notified=[m["id"] for m in new])
    return new


def label(m):
    when = m.get("ts", "")[5:16].replace("T", " ")
    if m.get("machine") == MACHINE and not incoming(m):
        who = f"{m.get('from')} → {TARGETS.get(m.get('to'), m.get('to'))}"
    else:
        who = f"{m.get('from')} ({TARGETS.get(m.get('machine'), m.get('machine'))})"
    return f"{when} {who}: {' '.join(str(m.get('text')).split())}"


VIEW = ROOT / "orchestrator" / "messages-view.txt"


def export(mid=None, n=50):
    """Текст для редактора (копировать оттуда): одно сообщение или последние n. Отмечает прочитанными."""
    if mid:
        m = find(mid)
        items = [m] if m else []
    else:
        items = [m for m in reversed(all_messages()) if mine(m)][:n]
    parts = []
    for m in items:
        head = label({**m, "text": ""}).rstrip(": ").rstrip()
        parts.append(f"{head}\n{m['text']}\n")
    VIEW.write_text(("\n" + "-" * 40 + "\n").join(parts) or t("trmsg.none"), encoding="utf-8-sig" if WINDOWS else "utf-8")
    mark_seen([m["id"] for m in items if incoming(m)])
    return VIEW


def find(mid):
    for m in all_messages():
        if m["id"] == mid:
            return m
    return None
