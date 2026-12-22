#!/usr/bin/env python3
"""ntfy.sh для демонов: мгновенный обмен шиной и уведомления на телефон.

Справка по каналам и командам — `ntfy.py help` (текст в orchestrator/locales, ключ ntfy.usage).
Два канала (sync и owner) на публичном ntfy.sh; их названия — в локальном файле настроек вне репозиториев.
"""
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from i18n import t  # noqa: E402  тексты — orchestrator/locales, ключи ntfy.*

# Консоль Windows (cp1251/cp866) не знает части символов — печатаем в utf-8, не падаем на значках
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

WINDOWS = os.name == "nt"
CONFIG = (Path(os.environ.get("APPDATA", Path.home())) if WINDOWS else Path.home() / ".config") \
    / "company-daemon" / "ntfy.json"
_CACHE = {"mtime": None, "cfg": None}


def load():
    """Настройки или None. Перечитываются, когда файл меняется."""
    try:
        mt = CONFIG.stat().st_mtime
    except OSError:
        _CACHE.update(mtime=None, cfg=None)
        return None
    if mt != _CACHE["mtime"]:
        try:
            cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
            ok = isinstance(cfg, dict) and cfg.get("sync_topic") and cfg.get("owner_topic")
            _CACHE.update(mtime=mt, cfg=cfg if ok else None)
        except (OSError, ValueError):
            _CACHE.update(mtime=mt, cfg=None)
    return _CACHE["cfg"]


def save(cfg):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, CONFIG)
    if not WINDOWS:
        os.chmod(CONFIG, 0o600)


def init():
    cfg = load()
    if cfg:
        return cfg, False
    cfg = {"server": "https://ntfy.sh", "sync_topic": "cs" + secrets.token_hex(15),
           "owner_topic": "co" + secrets.token_hex(15), "token": "", "phone": True}
    save(cfg)
    return cfg, True


def _request(cfg, url, data=None, timeout=10):
    headers = {"User-Agent": "company-daemon"}
    if cfg.get("token"):
        headers["Authorization"] = f"Bearer {cfg['token']}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=timeout)


def publish(topic_key, message, title=None, priority=None):
    """Отправить в канал sync_topic или owner_topic. Ошибку — исключением (вызывающий пишет в журнал)."""
    cfg = load()
    if not cfg:
        return False
    body = {"topic": cfg[topic_key], "message": message[:400]}
    if title:
        body["title"] = title[:120]
    if priority:
        body["priority"] = priority
    with _request(cfg, cfg.get("server", "https://ntfy.sh").rstrip("/"),
                  json.dumps(body, ensure_ascii=False).encode("utf-8")) as r:
        r.read()
    return True


def listen(on_message, stop, log=print):
    """Слушать канал sync (потоковая подписка), переподключаться с паузой. Блокирует — запускать в потоке.
    on_message(text) — на каждое сообщение. stop — threading.Event."""
    backoff, warned = 5, False
    while not stop.is_set():
        cfg = load()
        if not cfg:
            stop.wait(60)
            continue
        url = f"{cfg.get('server', 'https://ntfy.sh').rstrip('/')}/{cfg['sync_topic']}/json"
        try:
            with _request(cfg, url, timeout=90) as r:   # ntfy шлёт keepalive раз в ~45 с
                if warned:
                    log(t("ntfy.log.restored"))
                backoff, warned = 5, False
                for raw in r:
                    if stop.is_set():
                        return
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    if ev.get("event") == "message":
                        on_message(str(ev.get("message", "")))
        except (OSError, urllib.error.URLError, ValueError) as exc:
            if not warned:
                log(t("ntfy.log.dropped", exc=exc))
                warned = True
            stop.wait(backoff)
            backoff = min(backoff * 2, 300)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "show"
    if cmd == "init":
        cfg, new = init()
        print(t("ntfy.init.created" if new else "ntfy.init.exists"), CONFIG)
    elif cmd == "show":
        cfg = load()
        if not cfg:
            print(t("ntfy.show.none", config=CONFIG))
            return 1
        server = cfg.get("server", "https://ntfy.sh").rstrip("/")
        print(t("ntfy.show.text", topic=cfg["owner_topic"], server=server,
                state=t("ntfy.on") if cfg.get("phone", True) else t("ntfy.off")))
    elif cmd == "topic":   # только канал телефона — для диалога Пульта
        cfg = load()
        if not cfg:
            return 1
        print(cfg["owner_topic"])
    elif cmd == "export":
        cfg = load()
        if not cfg:
            print(t("ntfy.none"), file=sys.stderr)
            return 1
        print(json.dumps(cfg, ensure_ascii=False))
    elif cmd == "import":
        text = Path(argv[2]).read_text(encoding="utf-8-sig") if len(argv) > 2 else sys.stdin.read()
        try:
            cfg = json.loads(text.strip())
        except ValueError:
            print(t("ntfy.import.not_json"), file=sys.stderr)
            return 1
        if not (isinstance(cfg, dict) and cfg.get("sync_topic") and cfg.get("owner_topic")):
            print(t("ntfy.import.no_topics"), file=sys.stderr)
            return 1
        save(cfg)
        print(t("ntfy.import.ok"), CONFIG)
    elif cmd == "phone" and len(argv) > 2 and argv[2] in ("on", "off"):
        cfg = load()
        if not cfg:
            print(t("ntfy.none"), file=sys.stderr)
            return 1
        cfg["phone"] = argv[2] == "on"
        save(cfg)
        print(t("ntfy.phone"), t("ntfy.on") if cfg["phone"] else t("ntfy.off"))
    elif cmd == "test":
        publish("owner_topic", t("ntfy.test.message"), title=t("ntfy.test.title"))
        print(t("ntfy.test.sent"))
    else:
        print(t("ntfy.usage"))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
