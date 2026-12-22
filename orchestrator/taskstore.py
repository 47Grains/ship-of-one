#!/usr/bin/env python3
"""Хранилище задач агентов — единственное место, которое знает, где лежат задачи.

Демон, Пульт, хуки и утилиты не ходят в папки inbox сами: они вызывают этот модуль.
Операции:

    create(task)                    новая задача (pending); повторный id — отказ
    get(id)                         задача целиком или None
    find(to=, status=, from_=, since=)   список задач
    claim(id) -> bool               pending → processing; True, только если задачу взяли именно мы
    close(id, status, result)       processing → completed | failed | blocked
    block(id, reason)               → blocked, причина — в result
    cancel(id, note)                pending | manual → cancelled (и processing — снятие владельцем при простое демона)
    resolve_blocked(id, new, note, by)   blocked → cancelled | completed | pending — только директор (команды
                                    orchestrator/tasks cancel | close | reopen), причина обязательна
    set_manual(id)                  processing → manual (план готов, ждёт «выполняй» владельца)
    recover(id)                     processing → pending — только при восстановлении после падения демона
    events(id)                      записи журнала по задаче

Допустимые переходы — таблица TRANSITIONS. Недопустимый переход — исключение BadTransition,
а не молчаливое исправление.

Хранилище `files` (FileStore) — нынешнее поведение: задача — JSON-файл
<inbox>/<агент>/<id>[.<статус>].json, статус — в имени файла и в поле status, итоги —
в журнале log.jsonl (append-only, пишет только это хранилище). Новый файл <id>.json,
положенный в папку человеком или PM, принимает intake(): проверка полей по SCHEMA,
повторный id — отказ, файл не затирается (его отставляют в <имя>.json.rejected).

Хранилище `sqlite` (SqliteStore, ниже) — те же операции над базой <компания>/orchestrator/tasks.db.
Какое из двух у машины — решает open_store() (store_kind): ORCH_STORE, файл машины, настройка компании.

Статус по файлам: если агент по старому протоколу переименовал файл сам — хранилище
видит новый статус по имени файла (обратная совместимость, в частности по шине).
"""
import json
import os
import re
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from collections import namedtuple
from datetime import datetime
from pathlib import Path

from i18n import t

STATUSES = ("pending", "processing", "manual", "completed", "failed", "blocked", "cancelled")
FINAL = ("completed", "failed", "blocked", "cancelled")
OPEN = ("pending", "processing", "manual", "blocked")   # то, что ещё не закрыто насовсем (blocked ждёт владельца)

# Допустимые переходы. Помимо таблицы задания (pending → processing → completed | failed | blocked | manual;
# pending | manual → cancelled; processing → pending при восстановлении) есть три, которые демон делал и раньше:
# pending → blocked (демон отказывает: тормоз, чужой адресат), manual → итог владельца по файлу итога,
# processing → cancelled (владелец снял задачу, пока демон лежал).
TRANSITIONS = {
    "pending": ("processing", "cancelled", "blocked"),
    "processing": ("completed", "failed", "blocked", "manual", "cancelled", "pending"),
    "manual": ("completed", "failed", "blocked", "cancelled"),
    "blocked": ("cancelled", "completed", "pending"),     # разбор директором, см. DIRECTOR_ONLY
    "completed": (), "failed": (), "cancelled": (),
}
RECOVERY_ONLY = {("processing", "pending")}   # без флага recovery отклоняется
# Разбор заблокированной задачи — дело директора: только через resolve_blocked (команды tasks cancel | close | reopen
# с обязательной причиной). Агент через MCP (close, block, cancel) и демон этих переходов сделать не могут.
DIRECTOR_ONLY = {("blocked", "cancelled"), ("blocked", "completed"), ("blocked", "pending")}

_PRECEDENCE = ("processing", "pending", "manual", "blocked", "failed", "completed", "cancelled")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_AGENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
REQUIRED = ("id", "from", "to", "type", "created_at", "instruction")

Ref = namedtuple("Ref", "id to status path")
Problem = namedtuple("Problem", "id to path reason action")   # action: "rejected" | "waiting"


class TaskError(Exception):
    pass


class NotFound(TaskError):
    pass


class BadTransition(TaskError):
    pass


class NotOwner(BadTransition):
    """Статус задачи меняет машина-хозяин (та, где живёт агент); эта машина — не она."""


class Duplicate(TaskError):
    pass


class InvalidTask(TaskError):
    pass


class Corrupt(TaskError):
    pass


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def fname(tid, status):
    return f"{tid}.json" if status == "pending" else f"{tid}.{status}.json"


def parse_name(name):
    """«<id>.json» → (id, pending); «<id>.<статус>.json» → (id, статус); прочее → None."""
    if not name.endswith(".json") or name.startswith("."):
        return None
    stem = name[:-5]
    if "." not in stem:
        return (stem, "pending") if _ID.match(stem) else None
    tid, st = stem.split(".", 1)
    return (tid, st) if st in STATUSES and st != "pending" and _ID.match(tid) else None


def validate(task, name_id=None, folder=None):
    """Проверка полей задачи по SCHEMA. Возвращает список проблем (пустой — всё в порядке)."""
    if not isinstance(task, dict):
        return [t("store.validate.not_object")]
    bad = []
    for k in REQUIRED:
        v = task.get(k)
        if not isinstance(v, str) or not v.strip():
            bad.append(t("store.validate.missing", field=k))
    if isinstance(task.get("id"), str) and not _ID.match(task["id"]):
        bad.append(t("store.validate.bad_id"))
    if isinstance(task.get("to"), str) and not _AGENT.match(task["to"]):
        bad.append(t("store.validate.bad_to"))
    if name_id and task.get("id") and task["id"] != name_id:
        bad.append(t("store.validate.id_mismatch", id=repr(task["id"]), name=repr(name_id)))
    if folder and task.get("to") and task["to"] != folder:
        bad.append(t("store.validate.to_mismatch", to=repr(task["to"]), folder=repr(folder)))
    if not isinstance(task.get("payload"), dict):
        bad.append(t("store.validate.payload"))
    return bad


RESOLVE_TO = ("cancelled", "completed", "pending")


def _need_note(tid, note):
    note = (note or "").strip()
    if not note:
        raise BadTransition(t("store.need_note", tid=tid))
    return note


def _not_owner(tid, agent):
    return NotOwner(t("store.not_owner", tid=tid, agent=agent))


def _resolve_fields(body, new, note, by, ts):
    """Поля задачи после разбора директором. Причина блокировки (result) сохраняется: при cancelled/completed к ней
    дописывается строка директора, при pending — уходит в history вместе с access_request, чтобы демон взял
    задачу как новую (без итога и просьбы доступа). Все разборы копятся в history."""
    body = {k: v for k, v in body.items() if k != "status"}
    reason = body.get("result")
    h = {"ts": ts, "by": by, "from_status": "blocked", "status": new, "note": note}
    if reason:
        h["blocked_reason"] = reason
    if body.get("access_request"):
        h["access_request"] = body["access_request"]
    body["history"] = list(body.get("history") or []) + [h]
    if new == "pending":
        for k in ("result", "access_request", "resolution"):
            body.pop(k, None)
    else:
        line = f"[{ts}] {by}: {note}"
        body["result"] = f"{reason}\n\n{line}" if reason else line
        body["resolution"] = note
    return body, reason


def _resolve_entry(before, to, tid, new, note, by, ts, reason):
    entry = {"ts": ts, "from": before.get("from"), "to": before.get("to") or to, "task_id": tid, "status": new,
             "by": by, "from_status": "blocked", "note": note}
    if reason:
        entry["reason"] = reason
    if new == "pending":
        entry["event"] = "reopen"
    return entry


RESOLVE_VERB = {"cancelled": "store.verb.cancelled", "completed": "store.verb.completed",
                "pending": "store.verb.pending"}


def is_resolution(entry):
    """Запись журнала — разбор заблокированной задачи директором (cancel | close | reopen)."""
    return isinstance(entry, dict) and entry.get("from_status") == "blocked" and bool(entry.get("by")) \
        and entry.get("status") in RESOLVE_TO


def resolution_lines(entry, max_reason=300):
    """Текст уведомления о разборе: первая строка — кто, что сделал и почему, затем коротко прежний отчёт агента
    (причина блокировки). Для Пульта директора и трея; одинаково для задач любой машины."""
    note = " ".join(str(entry.get("note") or "").split()) or t("store.resolution.no_note")
    verb_key = RESOLVE_VERB.get(entry.get("status"))
    verb = t(verb_key) if verb_key else entry.get("status")
    head = t("store.resolution.head", by=entry.get("by"), verb=verb, task=entry.get("task_id"), to=entry.get("to"),
             note=note)
    out = [head]
    reason = " ".join(str(entry.get("reason") or "").split())
    if reason:
        out.append(t("store.resolution.prev_report",
                     reason=reason if len(reason) <= max_reason else reason[:max_reason] + "…"))
    return out


def _status_of(task):
    s = task.get("status")
    return "pending" if s in ("new", "", None) else s


class FileStore:
    kind = "files"

    def __init__(self, inbox, handoff_log, warn=None):
        self.inbox = Path(inbox)
        self.log_path = Path(handoff_log)
        self.warn = warn or (lambda msg: None)
        self._lock = threading.RLock()

    # ---------- чтение ----------

    def _dirs(self, to=None):
        if to is not None:
            d = self.inbox / to
            return [d] if d.is_dir() else []
        try:
            return [p for p in sorted(self.inbox.iterdir()) if p.is_dir()]
        except OSError:
            return []

    def _entries(self, d):
        """Файлы задач одной папки: Ref без чтения содержимого."""
        out = []
        try:
            names = sorted(e.name for e in os.scandir(d))
        except OSError:
            return out
        for name in names:
            p = parse_name(name)
            if p:
                out.append(Ref(p[0], d.name, p[1], d / name))
        return out

    def _locate(self, tid, to=None):
        best = None
        for d in self._dirs(to):
            for st in _PRECEDENCE:
                p = d / fname(tid, st)
                if p.exists():
                    if best is None or _PRECEDENCE.index(st) < _PRECEDENCE.index(best.status):
                        best = Ref(tid, d.name, st, p)
                    break
        return best

    @staticmethod
    def _load(path):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raise NotFound(t("store.file_missing", name=path.name))
        except (OSError, ValueError) as exc:
            raise Corrupt(t("store.not_json", name=path.name, exc=exc))

    def path(self, tid):
        """Файл, в котором сейчас лежит задача (для промптов и Пульта), или None."""
        ref = self._locate(tid)
        return ref.path if ref else None

    def state(self, tid):
        """Статус по имени файла без чтения содержимого, или None, если задачи нет."""
        ref = self._locate(tid)
        return ref.status if ref else None

    def exists(self, tid):
        return self._locate(tid) is not None

    def get(self, tid, to=None):
        """Задача целиком (словарь из файла; status — по имени файла) или None. Битый файл — Corrupt.
        to — искать только в папке этого агента."""
        ref = self._locate(tid, to)
        if ref is None:
            return None
        task = self._load(ref.path)
        task["status"] = _status_of(task) if ref.status == "pending" else ref.status
        return task

    def find(self, to=None, status=None, from_=None, since=None, ref=False):
        """Список задач по порядку id. status — строка или список; since — datetime или ISO-строка
        (по created_at). ref=True — только Ref (id, to, status, path), файлы не читаются."""
        want = {status} if isinstance(status, str) else set(status) if status else None
        edge = since
        if isinstance(edge, str):
            edge = datetime.fromisoformat(edge)
        out = []
        for d in self._dirs(to):
            for r in self._entries(d):
                if want and r.status not in want:
                    continue
                if ref and from_ is None and edge is None:
                    out.append(r)
                    continue
                try:
                    task = self._load(r.path)
                except TaskError:
                    continue
                if from_ is not None and task.get("from") != from_:
                    continue
                if edge is not None:
                    try:
                        if datetime.fromisoformat(task["created_at"]) < edge:
                            continue
                    except (KeyError, ValueError, TypeError):
                        continue
                if ref:
                    out.append(r)
                    continue
                task["status"] = _status_of(task) if r.status == "pending" else r.status
                out.append(task)
        key = (lambda x: x.id) if ref else (lambda x: str(x.get("id")))
        return sorted(out, key=key)

    def _index(self):
        """id → список (агент, статус, файл) по всем папкам: один проход."""
        idx = {}
        for d in self._dirs():
            for r in self._entries(d):
                idx.setdefault(r.id, []).append(r)
        return idx

    def new_id(self, sender):
        """Свободный id вида ГГГГММДД-ЧЧММСС-<sender>-NN по текущим часам."""
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        idx = self._index()
        n = 1
        while f"{stamp}-{sender}-{n:02d}" in idx:
            n += 1
        return f"{stamp}-{sender}-{n:02d}"

    # ---------- запись ----------

    def _write(self, path, task):
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def _rewrite(self, path, **fields):
        try:
            task = self._load(path)
            task.update(fields)
            self._write(path, task)
            return True
        except TaskError as exc:
            self.warn(t("store.update_failed", name=path.name, exc=exc))
            return False
        except OSError as exc:
            self.warn(t("store.update_failed", name=path.name, exc=exc))
            return False

    def create(self, task):
        """Новая задача: проверка полей, уникальность id во всех папках и статусах, запись <to>/<id>.json."""
        task = dict(task)
        if task.get("status") in (None, ""):
            task["status"] = "pending"
        bad = validate(task)
        if task.get("status") != "pending":
            bad.append(t("store.new_must_pending", status=repr(task.get("status"))))
        if bad:
            raise InvalidTask("; ".join(bad))
        tid = task["id"]
        with self._lock:
            if self.exists(tid):
                raise Duplicate(t("store.duplicate", tid=tid))
            d = self.inbox / task["to"]
            d.mkdir(parents=True, exist_ok=True)
            final = d / fname(tid, "pending")
            tmp = d / (final.name + f".new{os.getpid()}")
            tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            try:
                os.link(tmp, final)             # создать, только если такого имени нет
            except FileExistsError:
                raise Duplicate(t("store.duplicate", tid=tid))
            except OSError:                      # файловая система без жёстких ссылок
                if final.exists():
                    raise Duplicate(t("store.duplicate", tid=tid))
                os.rename(tmp, final)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return task

    def claim(self, tid):
        """pending → processing. True — задачу взяли мы; False — её уже взял другой процесс или она не pending.
        Атомарность — в os.rename: второй претендент получит FileNotFoundError."""
        ref = self._locate(tid)
        if ref is None or ref.status != "pending":
            return False
        target = ref.path.with_name(fname(tid, "processing"))
        try:
            os.rename(ref.path, target)
        except (FileNotFoundError, FileExistsError):
            return False
        self._rewrite(target, status="processing")
        return True

    def _transition(self, tid, new, result=None, note="", extra=None, journal=True, recovery=False,
                    director=False, by=None):
        with self._lock:
            ref = self._locate(tid)
            if ref is None:
                raise NotFound(t("store.no_task", tid=tid))
            if new not in TRANSITIONS.get(ref.status, ()):
                raise BadTransition(t("store.bad_transition", tid=tid, old=ref.status, new=new))
            if (ref.status, new) in RECOVERY_ONLY and not recovery:
                raise BadTransition(t("store.recovery_only", tid=tid, old=ref.status, new=new))
            if (ref.status, new) in DIRECTOR_ONLY and not director:
                raise BadTransition(f"{tid}: {ref.status} → {new} — {t('store.director_hint')}")
            if director and ref.path.parent.is_symlink():        # папка агента другой машины — ссылка в шину
                raise _not_owner(tid, ref.to)
            try:
                before = self._load(ref.path)
            except Corrupt:
                if director:
                    raise
                before = {}
            target = ref.path.with_name(fname(tid, new))
            try:
                os.replace(ref.path, target)
            except FileNotFoundError:
                raise BadTransition(t("store.file_changed", tid=tid, old=ref.status, new=new))
            if director:
                ts = now_iso()
                body, reason = _resolve_fields(before, new, note, by, ts)
                body["status"] = new
                self._write(target, body)
                self.append_log(_resolve_entry(before, ref.to, tid, new, note, by, ts, reason))
                return before
            fields = {"status": new}
            if result is not None:
                fields["result"] = result
            fields.update(extra or {})
            self._rewrite(target, **fields)
            if journal and new in FINAL:
                entry = {"ts": now_iso(), "from": before.get("from"), "to": before.get("to") or ref.to,
                         "task_id": tid, "status": new}
                if note:
                    entry["note"] = note
                self.append_log(entry)
            return before

    def close(self, tid, status, result=None, journal=True):
        """processing (или manual) → completed | failed | blocked, итог — в поле result."""
        if status not in ("completed", "failed", "blocked"):
            raise BadTransition(t("store.close_accepts", tid=tid, status=repr(status)))
        return self._transition(tid, status, result=result, journal=journal)

    def block(self, tid, reason, access_request=None, journal=True):
        extra = {"access_request": access_request} if access_request else None
        return self._transition(tid, "blocked", result=reason, extra=extra, journal=journal)

    def cancel(self, tid, note=""):
        return self._transition(tid, "cancelled", result=note or None, note=note)

    def set_manual(self, tid):
        return self._transition(tid, "manual")

    def recover(self, tid):
        """processing → pending: демон упал или остановлен, итога нет."""
        return self._transition(tid, "pending", recovery=True, journal=False)

    def resolve_blocked(self, tid, new, note, by=None):
        """Разбор заблокированной задачи директором: blocked → cancelled | completed | pending (повтор).
        Только из команд orchestrator/tasks (cancel, close, reopen); у MCP-инструментов агента этого хода нет.
        note обязательна. Задача агента другой машины — отказ NotOwner: её закрывает машина-хозяин."""
        if new not in RESOLVE_TO:
            raise BadTransition(t("store.resolve_to", tid=tid, allowed=", ".join(RESOLVE_TO), new=repr(new)))
        note = _need_note(tid, note)
        st = self.state(tid)
        if st is not None and st != "blocked":
            raise BadTransition(t("store.not_blocked", tid=tid, state=st))
        return self._transition(tid, new, note=note, director=True, by=by or "director")

    def drop_stray(self, tid):
        """Пока задача processing, агент мог записать рядом копии с итоговым статусом — убрать их."""
        ref = self._locate(tid)
        if ref is None or ref.status != "processing":
            return
        for st in ("completed", "failed", "blocked", "cancelled", "manual"):
            ref.path.with_name(fname(tid, st)).unlink(missing_ok=True)

    # ---------- журнал ----------

    def append_log(self, entry):
        """Одна строка в log.jsonl. Строка короткая, дописывание атомарно."""
        with self._lock, self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def read_log(self):
        """Все записи журнала (битые строки пропускаются, о них — warn)."""
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                self.warn(t("store.log_corrupt", line=line[:80]))
        return out

    def events(self, tid):
        return [e for e in self.read_log() if e.get("task_id") == tid]

    def journaled(self, tid, status):
        return any(e.get("status") == status for e in self.events(tid))

    def observe_closed(self, tid):
        """Агент закрыл задачу по старому протоколу (переименовал файл сам): внести закрытие в журнал.
        Если запись по этому статусу уже есть (закрывали через хранилище) — повтора не будет.
        Возвращает (статус, записали_ли_мы) или (None, False)."""
        ref = self._locate(tid)
        if ref is None or ref.status not in FINAL:
            return None, False
        if self.journaled(tid, ref.status):
            return ref.status, False
        try:
            t = self._load(ref.path)
        except TaskError:
            t = {}
        self.append_log({"ts": now_iso(), "from": t.get("from"), "to": t.get("to") or ref.to,
                         "task_id": tid, "status": ref.status})
        return ref.status, True

    def check_readable(self, tid):
        """None, если файл задачи разбирается; иначе текст ошибки (агенты ломали JSON дописыванием result)."""
        ref = self._locate(tid)
        if ref is None:
            return t("store.check.no_file")
        try:
            self._load(ref.path)
        except TaskError as exc:
            return str(exc)
        return None

    # ---------- приёмник inbox/<агент>/ ----------

    def intake(self, dry_run=False, agents=None):
        """Новые <id>.json, положенные в папки людьми, PM, хуками и скриптами. Проверка полей по SCHEMA;
        повторный id или неверные поля — отказ: файл не берётся и не затирает закрытую задачу, его отставляют
        в <имя>.json.rejected. Битый JSON — ждём (возможно, файл ещё пишется). agents — только эти папки
        (машина принимает задачи своих агентов; папки агентов другой машины — ссылки в шину, их принимает она).
        Возвращает список Problem."""
        idx = self._index()
        problems = []
        for d in self._dirs():
            if agents is not None and d.name not in agents:
                continue
            for r in self._entries(d):
                if r.status != "pending":
                    continue
                try:
                    task = self._load(r.path)
                except Corrupt as exc:
                    problems.append(Problem(r.id, r.to, r.path, str(exc), "waiting"))
                    continue
                except NotFound:
                    continue
                issues = validate(task, r.id, r.to)
                clash = [o for o in idx.get(r.id, ()) if o.path != r.path and (o.status != "pending" or o.path < r.path)]
                if clash:
                    issues.append(t("store.dup_exists", files=", ".join(f"{o.to}/{o.path.name}" for o in clash)))
                if not issues:
                    continue
                reason = "; ".join(issues)
                if not dry_run:
                    self._reject(r.path)
                problems.append(Problem(r.id, r.to, r.path, reason, "rejected"))
        return problems

    @staticmethod
    def _reject(path):
        n = 0
        while True:
            target = path.with_name(path.name + ".rejected" + (str(n) if n else ""))
            if not target.exists():
                break
            n += 1
        try:
            os.rename(path, target)
        except OSError:
            pass

    # ---------- шина между машинами ----------

    def link_remote_inbox(self, agent, target):
        """Папка inbox агента другой машины — ссылка в шину (target). True, если ссылку поставили сейчас."""
        target = Path(target)
        target.mkdir(parents=True, exist_ok=True)
        (target / ".keep").touch()
        link = self.inbox / agent
        if link.is_symlink():
            return False
        if link.exists():
            for f in link.iterdir():               # папка уже была: её задачи — в шину
                os.replace(f, target / f.name)
            link.rmdir()
        link.symlink_to(target)
        return True

    def receive_from_bus(self, bus_inbox, agents):
        """Новые задачи агентам этой машины, пришедшие через шину, — в обычный inbox.
        Возвращает (перенесённые [(id, агент)], отказанные [(id, агент, причина)])."""
        moved, refused = [], []
        for agent in agents:
            src = Path(bus_inbox) / agent
            if not src.is_dir() or src.is_symlink():
                continue
            for f in sorted(src.glob("*.json")):
                p = parse_name(f.name)
                if not p or p[1] != "pending":
                    continue
                if self.exists(p[0]):
                    refused.append((p[0], agent, t("store.dup_inbox")))
                    self._reject(f)
                    continue
                (self.inbox / agent).mkdir(parents=True, exist_ok=True)
                os.replace(f, self.inbox / agent / f.name)
                moved.append((p[0], agent))
        return moved, refused

    # ---------- папки агентов (реестр) ----------

    def has_agent(self, name):
        return (self.inbox / name).is_dir()

    def ensure_agent(self, name):
        (self.inbox / name).mkdir(parents=True, exist_ok=True)
        (self.inbox / name / ".gitkeep").touch()

    def register_agents(self, local, remote):
        """Реестр агентов машины: файловому хранилищу не нужен (папки и ссылки в шину хранят всё)."""

    def sync_remote(self):
        return 0




# ====================================================================================================
# Хранилище sqlite: те же операции, что у FileStore, но задачи — строки базы <компания>/orchestrator/tasks.db.
# ====================================================================================================

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    id         TEXT PRIMARY KEY,
    to_agent   TEXT NOT NULL,
    from_agent TEXT,
    type       TEXT,
    status     TEXT NOT NULL,
    created_at TEXT,
    updated_at TEXT,
    origin     TEXT NOT NULL DEFAULT 'local',   -- local | remote (agent on another machine) | bus (came via the bus)
    body       TEXT NOT NULL                    -- whole task (JSON) without status: the column holds it
);
CREATE INDEX IF NOT EXISTS idx_tasks_to_status ON tasks (to_agent, status);
CREATE TABLE IF NOT EXISTS events (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT,
    task_id TEXT,
    entry   TEXT NOT NULL                       -- journal entry in the log.jsonl format
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events (task_id);
"""


class SqliteStore:
    """Задачи в SQLite. Файл базы — вне git; WAL, busy_timeout 5 с, запись — в транзакции BEGIN IMMEDIATE,
    claim — одной командой UPDATE … WHERE status='pending'.

    Папка inbox/<агент>/ остаётся приёмником: новый <id>.json заносится в базу (intake()), файл уходит в
    inbox/<агент>/.accepted/, чтобы не браться повторно. Журнал log.jsonl остаётся выгрузкой для
    совместимости — пишет только это хранилище.

    Шина (две машины): базы не синхронизируются. Задача агенту другой машины — строка origin='remote'
    плюс файл <id>.json в шине (нынешний формат); принимающая машина заносит её в свою базу (origin='bus'),
    файл в шине оставляет и переименовывает по статусам (<id>.processing.json, <id>.completed.json …), как
    делает FileStore. Статус меняет только машина-хозяин; машина-отправитель подтягивает его из шины.
    """
    kind = "sqlite"

    def __init__(self, db_path, inbox, handoff_log, bus_inbox=None, snap_dir=None, warn=None,
                 readonly=False, remote_agents=()):
        self.db_path = Path(db_path)
        self.inbox = Path(inbox)
        self.log_path = Path(handoff_log)
        self.bus_inbox = Path(bus_inbox) if bus_inbox else None
        self.snap_dir = Path(snap_dir) if snap_dir else self.db_path.parent / "runs" / "tasks"
        self.warn = warn or (lambda msg: None)
        self.readonly = readonly
        self.remote = {a: None for a in remote_agents}      # агент другой машины → папка в шине
        self._tl = threading.local()
        self._all = []                      # все открытые соединения (по одному на поток): закрываются close()
        self._all_lock = threading.Lock()
        self._ready = False
        # Windows: inbox и есть шина — файлы в нём пришли с другой машины и остаются на месте
        self.shared_bus = bool(self.bus_inbox) and self.inbox.resolve() == self.bus_inbox.resolve()
        if not readonly:
            self._conn()

    # ---------- соединение ----------

    def _conn(self):
        c = getattr(self._tl, "c", None)
        if c is not None:
            return c
        if self.readonly and not self.db_path.exists():
            c = sqlite3.connect(":memory:", isolation_level=None)
            c.executescript(_SCHEMA_SQL)
        else:
            if not self.readonly:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            # Только чтение. Нет файла -wal — база не открыта никем на запись: immutable=1, чтобы sqlite не создал
            # рядом служебные -shm/-wal (dry-run не пишет файлов вообще). Есть -wal — кто-то пишет (живой демон):
            # mode=ro, чтобы увидеть и его записи.
            wal = self.db_path.with_name(self.db_path.name + "-wal")
            flag = "mode=ro" if wal.exists() else "mode=ro&immutable=1"
            uri = f"file:{self.db_path.as_posix()}?{flag}" if self.readonly else None
            c = sqlite3.connect(uri or str(self.db_path), uri=bool(uri), timeout=5, isolation_level=None)
            c.execute("PRAGMA busy_timeout=5000")
            if not self.readonly:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.executescript(_SCHEMA_SQL)
        c.row_factory = sqlite3.Row
        self._tl.c = c
        with self._all_lock:
            self._all.append(c)
        return c

    @contextmanager
    def _tx(self):
        c = self._conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        else:
            c.execute("COMMIT")

    def close_db(self):
        """Закрыть соединение этого потока."""
        c = getattr(self._tl, "c", None)
        if c is not None:
            with self._all_lock:
                if c in self._all:
                    self._all.remove(c)
            try:
                c.close()
            except sqlite3.Error:
                pass
            self._tl.c = None

    def close_all(self):
        """Закрыть все соединения хранилища (всех потоков). На Windows открытый файл базы нельзя ни удалить, ни
        переместить (восстановление из копии, уборка временной папки), поэтому хранилище закрывается явно:
        `with open_store(...) as store:` или store.close_all()."""
        with self._all_lock:
            conns, self._all = self._all, []
        for c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass
        self._tl = threading.local()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close_all()
        return False

    def __del__(self):
        try:
            self.close_all()
        except Exception:
            pass

    def _need_write(self):
        if self.readonly:
            raise TaskError(t("store.readonly"))

    # ---------- разбор строк ----------

    @staticmethod
    def _task(row):
        task = json.loads(row["body"])
        task["status"] = row["status"]
        return task

    def _row(self, tid, to=None, c=None):
        c = c or self._conn()
        if to is None:
            return c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return c.execute("SELECT * FROM tasks WHERE id=? AND to_agent=?", (tid, to)).fetchone()

    # ---------- чтение ----------

    def _snap(self, tid):
        return self.snap_dir / f"{tid}.json"

    def path(self, tid):
        """Файл со снимком задачи для промпта агента и Пульта (читать, не править: состояние — в базе)."""
        task = self.get(tid)
        if task is None:
            return None
        p = self._snap(tid)
        if not self.readonly:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp, p)
            except OSError as exc:
                self.warn(t("store.snap_failed", tid=tid, exc=exc))
        return p

    def state(self, tid):
        r = self._conn().execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
        return r["status"] if r else None

    def exists(self, tid):
        return self.state(tid) is not None

    def get(self, tid, to=None):
        r = self._row(tid, to)
        if r is not None:
            return self._task(r)
        if self.readonly:                                   # dry-run: ещё не принятый файл приёмника
            for t in self._overlay():
                if t["id"] == tid and (to is None or t["to"] == to):
                    return t
        return None

    def find(self, to=None, status=None, from_=None, since=None, ref=False):
        want = [status] if isinstance(status, str) else list(status) if status else None
        edge = since
        if isinstance(edge, str):
            edge = datetime.fromisoformat(edge)
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if to is not None:
            sql += " AND to_agent=?"
            args.append(to)
        if want:
            sql += " AND status IN (%s)" % ",".join("?" * len(want))
            args += want
        if from_ is not None:
            sql += " AND from_agent=?"
            args.append(from_)
        sql += " ORDER BY id"
        out = []
        for r in self._conn().execute(sql, args):
            if edge is not None:
                try:
                    if datetime.fromisoformat(r["created_at"]) < edge:
                        continue
                except (TypeError, ValueError):
                    continue
            out.append(Ref(r["id"], r["to_agent"], r["status"], self._snap(r["id"])) if ref else self._task(r))
        if self.readonly:
            for t in self._overlay():
                if to is not None and t["to"] != to:
                    continue
                if want and "pending" not in want:
                    continue
                if from_ is not None and t.get("from") != from_:
                    continue
                if edge is not None:
                    try:
                        if datetime.fromisoformat(t["created_at"]) < edge:
                            continue
                    except (KeyError, ValueError, TypeError):
                        continue
                out.append(Ref(t["id"], t["to"], "pending", self._snap(t["id"])) if ref else t)
            out.sort(key=lambda x: x.id if ref else str(x.get("id")))
        return out

    def new_id(self, sender):
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        n = 1
        while self.exists(f"{stamp}-{sender}-{n:02d}"):
            n += 1
        return f"{stamp}-{sender}-{n:02d}"

    # ---------- запись ----------

    def _is_remote(self, agent):
        return agent in self.remote

    def create(self, task, origin=None, keep_status=False):
        """Новая задача: проверка полей, уникальность id; агенту другой машины — ещё и файл в шину."""
        self._need_write()
        task = dict(task)
        if task.get("status") in (None, ""):
            task["status"] = "pending"
        bad = validate(task)
        if task.get("status") != "pending" and not keep_status:
            bad.append(t("store.new_must_pending", status=repr(task.get("status"))))
        if bad:
            raise InvalidTask("; ".join(bad))
        origin = origin or ("remote" if self._is_remote(task["to"]) else "local")
        status = task["status"]
        body = {k: v for k, v in task.items() if k != "status"}
        try:
            with self._tx() as c:
                c.execute("INSERT INTO tasks (id,to_agent,from_agent,type,status,created_at,updated_at,origin,body) "
                          "VALUES (?,?,?,?,?,?,?,?,?)",
                          (task["id"], task["to"], task.get("from"), task.get("type"), status,
                           task.get("created_at"), now_iso(), origin, json.dumps(body, ensure_ascii=False)))
                if origin == "remote":
                    self._mirror_write(task["id"], task["to"], dict(body, status=status), status)
        except sqlite3.IntegrityError:
            raise Duplicate(t("store.duplicate", tid=task["id"]))
        return task

    def claim(self, tid):
        """pending → processing одной командой UPDATE … WHERE status='pending'. True — задачу взяли мы."""
        self._need_write()
        c = self._conn()
        cur = c.execute("UPDATE tasks SET status='processing', updated_at=? "
                        "WHERE id=? AND status='pending' AND origin!='remote'", (now_iso(), tid))
        if cur.rowcount != 1:
            return False
        self._mirror(tid)
        return True

    def _transition(self, tid, new, result=None, note="", extra=None, journal=True, recovery=False,
                    director=False, by=None):
        self._need_write()
        entry = None
        with self._tx() as c:
            r = self._row(tid, c=c)
            if r is None:
                raise NotFound(t("store.no_task", tid=tid))
            if r["origin"] == "remote" and (new != "cancelled" or director):
                if director:
                    raise _not_owner(tid, r["to_agent"])
                raise BadTransition(t("store.other_machine", tid=tid))
            if new not in TRANSITIONS.get(r["status"], ()):
                raise BadTransition(t("store.bad_transition", tid=tid, old=r["status"], new=new))
            if (r["status"], new) in RECOVERY_ONLY and not recovery:
                raise BadTransition(t("store.recovery_only", tid=tid, old=r["status"], new=new))
            if (r["status"], new) in DIRECTOR_ONLY and not director:
                raise BadTransition(f"{tid}: {r['status']} → {new} — {t('store.director_hint')}")
            before = self._task(r)
            body = json.loads(r["body"])
            if director:
                ts = now_iso()
                body, reason = _resolve_fields(body, new, note, by, ts)
                entry = _resolve_entry(before, r["to_agent"], tid, new, note, by, ts, reason)
            else:
                if result is not None:
                    body["result"] = result
                body.update(extra or {})
            cur = c.execute("UPDATE tasks SET status=?, updated_at=?, body=? WHERE id=? AND status=?",
                            (new, now_iso(), json.dumps(body, ensure_ascii=False), tid, r["status"]))
            if cur.rowcount != 1:
                raise BadTransition(t("store.row_changed", tid=tid, old=r["status"], new=new))
            if not director and journal and new in FINAL:
                entry = {"ts": now_iso(), "from": before.get("from"), "to": before.get("to") or r["to_agent"],
                         "task_id": tid, "status": new}
                if note:
                    entry["note"] = note
            if entry:
                c.execute("INSERT INTO events (ts, task_id, entry) VALUES (?,?,?)",
                          (entry["ts"], tid, json.dumps(entry, ensure_ascii=False)))
        if entry:
            self._export_log(entry)
        self._mirror(tid)
        return before

    def close(self, tid, status, result=None, journal=True):
        if status not in ("completed", "failed", "blocked"):
            raise BadTransition(t("store.close_accepts", tid=tid, status=repr(status)))
        return self._transition(tid, status, result=result, journal=journal)

    def block(self, tid, reason, access_request=None, journal=True):
        extra = {"access_request": access_request} if access_request else None
        return self._transition(tid, "blocked", result=reason, extra=extra, journal=journal)

    def cancel(self, tid, note=""):
        return self._transition(tid, "cancelled", result=note or None, note=note)

    def set_manual(self, tid):
        return self._transition(tid, "manual")

    def recover(self, tid):
        return self._transition(tid, "pending", recovery=True, journal=False)

    def resolve_blocked(self, tid, new, note, by=None):
        """Как у FileStore: разбор заблокированной задачи директором (только команды orchestrator/tasks)."""
        if new not in RESOLVE_TO:
            raise BadTransition(t("store.resolve_to", tid=tid, allowed=", ".join(RESOLVE_TO), new=repr(new)))
        note = _need_note(tid, note)
        st = self.state(tid)
        if st is not None and st != "blocked":
            raise BadTransition(t("store.not_blocked", tid=tid, state=st))
        return self._transition(tid, new, note=note, director=True, by=by or "director")

    def drop_stray(self, tid):
        """У файлового хранилища агент мог оставить рядом копии с итогом; в базе их нет."""
        return None

    # ---------- журнал ----------

    def _export_log(self, entry):
        """log.jsonl — выгрузка для совместимости (шина Windows, старые читатели); пишет только хранилище."""
        try:
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.warn(t("store.log_not_written", exc=exc))

    def append_log(self, entry):
        self._need_write()
        self._conn().execute("INSERT INTO events (ts, task_id, entry) VALUES (?,?,?)",
                             (entry.get("ts"), entry.get("task_id"), json.dumps(entry, ensure_ascii=False)))
        self._export_log(entry)

    def read_log(self):
        return [json.loads(r["entry"]) for r in self._conn().execute("SELECT entry FROM events ORDER BY seq")]

    def events(self, tid):
        return [json.loads(r["entry"]) for r in
                self._conn().execute("SELECT entry FROM events WHERE task_id=? ORDER BY seq", (tid,))]

    def journaled(self, tid, status):
        return any(e.get("status") == status for e in self.events(tid))

    def observe_closed(self, tid):
        """В базе агент сам закрыть не может — только через хранилище; запись в журнале уже есть.
        Если задача закрыта без записи (импорт, ручная правка базы) — внести её."""
        st = self.state(tid)
        if st not in FINAL:
            return None, False
        if self.journaled(tid, st):
            return st, False
        t = self.get(tid) or {}
        self.append_log({"ts": now_iso(), "from": t.get("from"), "to": t.get("to"), "task_id": tid, "status": st})
        return st, True

    def check_readable(self, tid):
        return None if self.exists(tid) else t("store.check.no_task")

    # ---------- приёмник inbox/<агент>/ ----------

    def _dirs(self):
        try:
            return [p for p in sorted(self.inbox.iterdir())
                    if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")]
        except OSError:
            return []

    def _entries(self, d):
        out = []
        try:
            names = sorted(e.name for e in os.scandir(d))
        except OSError:
            return out
        for name in names:
            p = parse_name(name)
            if p and p[1] == "pending":
                out.append(Ref(p[0], d.name, "pending", d / name))
        return out

    def _overlay(self):
        """dry-run: новые валидные <id>.json приёмника, которые боевой проход принял бы."""
        out = []
        known = {r["id"] for r in self._conn().execute("SELECT id FROM tasks")}
        for d in self._dirs():
            for r in self._entries(d):
                try:
                    task = FileStore._load(r.path)
                except TaskError:
                    continue
                if r.id in known or validate(task, r.id, r.to):
                    continue
                task["status"] = "pending"
                out.append(task)
                known.add(r.id)
        return out

    def intake(self, dry_run=False, agents=None):
        """Новые <id>.json приёмника — в базу. Повторный id или неверные поля — отказ (<имя>.json.rejected);
        битый JSON — ждём. Принятый файл уходит в inbox/<агент>/.accepted/. agents — папки этой машины
        (и агентов другой машины: их задачи уходят в шину)."""
        if self.shared_bus:
            return self._intake_shared_bus(dry_run, agents)
        problems = []
        for d in self._dirs():
            if agents is not None and d.name not in agents and d.name not in self.remote:
                continue
            for r in self._entries(d):
                try:
                    task = FileStore._load(r.path)
                except Corrupt as exc:
                    problems.append(Problem(r.id, r.to, r.path, str(exc), "waiting"))
                    continue
                except NotFound:
                    continue
                issues = validate(task, r.id, r.to)
                if not issues and self.exists(r.id):
                    if self._same_task(r.id, task):
                        continue        # файл, перенесённый командой tasks import (файлы остаются для отката)
                    issues.append(t("store.dup_db"))
                if issues:
                    if not dry_run:
                        FileStore._reject(r.path)
                    problems.append(Problem(r.id, r.to, r.path, "; ".join(issues), "rejected"))
                    continue
                if dry_run:
                    continue
                try:
                    self.create(task)
                except Duplicate as exc:
                    FileStore._reject(r.path)
                    problems.append(Problem(r.id, r.to, r.path, str(exc), "rejected"))
                    continue
                except InvalidTask as exc:
                    FileStore._reject(r.path)
                    problems.append(Problem(r.id, r.to, r.path, str(exc), "rejected"))
                    continue
                self._archive(r.path)
        return problems

    _IDENTITY = ("id", "from", "to", "type", "created_at", "instruction", "payload")

    def _same_task(self, tid, task):
        """Файл — та же задача, что уже в базе (поля постановки совпадают), а не чужая с повторным id."""
        have = self.get(tid)
        return have is not None and all(have.get(k) == task.get(k) for k in self._IDENTITY)

    @staticmethod
    def _archive(path):
        arch = path.parent / ".accepted"
        try:
            arch.mkdir(exist_ok=True)
            target = arch / path.name
            n = 0
            while target.exists():
                n += 1
                target = arch / f"{path.name}.{n}"
            os.replace(path, target)
        except OSError:
            pass

    def _intake_shared_bus(self, dry_run, agents):
        """Windows: inbox — сама шина. Задачи своих агентов заносятся в базу, файлы остаются на месте."""
        problems = []
        moved, refused = self._ingest_bus(self.inbox, agents if agents is not None else
                                          [d.name for d in self._dirs()], dry_run)
        for tid, agent, why in refused:
            problems.append(Problem(tid, agent, self.inbox / agent / f"{tid}.json", why, "rejected"))
        return problems

    # ---------- шина между машинами ----------

    def link_remote_inbox(self, agent, target):
        """Агент другой машины: его задачи уходят в шину (target). True, если зарегистрировали сейчас."""
        target = Path(target)
        target.mkdir(parents=True, exist_ok=True)
        (target / ".keep").touch()
        new = self.remote.get(agent) is None
        self.remote[agent] = target
        link = self.inbox / agent
        if link.is_dir() and not link.is_symlink():          # осталась папка файлового хранилища: задачи — в приёмник
            pass
        return new

    def register_agents(self, local, remote):
        """Реестр: какие агенты на этой машине, какие — на другой."""
        for a in remote:
            self.remote.setdefault(a, None)
        for a in local:
            self.remote.pop(a, None)

    def _bus_dir(self, agent):
        target = self.remote.get(agent)
        if target:
            return Path(target)
        return (self.bus_inbox / agent) if self.bus_inbox else None

    def _mirror_write(self, tid, agent, task, status):
        """Файл задачи в шине под именем по статусу; прежние имена этой задачи убираются."""
        d = self._bus_dir(agent)
        if d is None:
            return
        d.mkdir(parents=True, exist_ok=True)
        final = d / fname(tid, status)
        tmp = d / (final.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, final)
        for st in STATUSES:
            if st != status:
                (d / fname(tid, st)).unlink(missing_ok=True)

    def _mirror(self, tid):
        """После смены статуса: задача пришла через шину или ушла в шину — файл в шине повторяет статус."""
        r = self._row(tid)
        if r is None or r["origin"] not in ("bus", "remote"):
            return
        try:
            self._mirror_write(tid, r["to_agent"], self._task(r), r["status"])
        except OSError as exc:
            self.warn(t("store.bus_not_updated", tid=tid, exc=exc))

    def _ingest_bus(self, bus_inbox, agents, dry_run=False):
        moved, refused = [], []
        for agent in agents:
            src = Path(bus_inbox) / agent
            if not src.is_dir() or src.is_symlink():
                continue
            for r in self._entries(src):
                try:
                    task = FileStore._load(r.path)
                except TaskError:
                    continue
                st = self.state(r.id)
                if st is not None:
                    row = self._row(r.id)
                    if row["origin"] == "bus":
                        continue                              # уже принята; файл в шине — отражение её статуса
                    if self.shared_bus and row["origin"] == "local" and self._same_task(r.id, task) \
                            and row["to_agent"] == agent:
                        continue                              # перенесена импортом с origin=local: починит repair_bus_origin
                    refused.append((r.id, agent, t("store.dup_db")))
                    if not dry_run:
                        FileStore._reject(r.path)
                    continue
                issues = validate(task, r.id, agent)
                if issues:
                    refused.append((r.id, agent, "; ".join(issues)))
                    if not dry_run:
                        FileStore._reject(r.path)
                    continue
                if dry_run:
                    continue
                try:
                    self.create(task, origin="bus")
                except TaskError as exc:
                    refused.append((r.id, agent, str(exc)))
                    continue
                moved.append((r.id, agent))
        return moved, refused

    def receive_from_bus(self, bus_inbox, agents):
        """Новые задачи агентам этой машины из шины — в базу; итоги задач агентов другой машины — из шины.
        Возвращает (принятые [(id, агент)], отказанные [(id, агент, причина)])."""
        self._need_write()
        if self.shared_bus:
            moved, refused = [], []
        else:
            moved, refused = self._ingest_bus(bus_inbox, agents)
        self.sync_remote()
        return moved, refused

    def sync_remote(self):
        """Задачи агентам другой машины: статус и итог подтягиваются из файла в шине (там их меняет хозяин)."""
        c = self._conn()
        # blocked не конечный: хозяин может разобрать задачу (cancelled | completed | pending), это надо увидеть
        rows = c.execute("SELECT * FROM tasks WHERE origin='remote' AND status NOT IN ('completed','failed',"
                         "'cancelled')").fetchall()
        n = 0
        for r in rows:
            d = self._bus_dir(r["to_agent"])
            if d is None or not d.is_dir():
                continue
            for st in _PRECEDENCE:
                p = d / fname(r["id"], st)
                if not p.exists():
                    continue
                if st != r["status"]:       # хозяин задачи — другая машина: её статус верен, промежуточные могли пройти
                    self._apply_remote(r, st, p)
                    n += 1
                break
        return n

    def _apply_remote(self, row, st, path):
        try:
            remote = FileStore._load(path)
        except TaskError as exc:
            self.warn(t("store.bus_not_parsed", id=row["id"], exc=exc))
            return
        body = json.loads(row["body"])
        # Состояние ведёт хозяин: итог, просьба доступа, причина разбора и история — как в его файле
        # (при reopen хозяин их убирает — убираем и у себя).
        for k in ("result", "access_request", "resolution", "history"):
            if k in remote:
                body[k] = remote[k]
            else:
                body.pop(k, None)
        with self._tx() as c:
            c.execute("UPDATE tasks SET status=?, updated_at=?, body=? WHERE id=? AND status=?",
                      (st, now_iso(), json.dumps(body, ensure_ascii=False), row["id"], row["status"]))

    # ---------- папки агентов ----------

    def has_agent(self, name):
        return True

    def ensure_agent(self, name):
        (self.inbox / name).mkdir(parents=True, exist_ok=True)
        (self.inbox / name / ".gitkeep").touch()

    # ---------- резервная копия ----------

    def backup(self, folder, keep=14):
        """Копия базы через sqlite3 backup API (согласованная, даже если демон пишет). Хранится keep последних."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        target = folder / f"tasks-{stamp}.db"
        n = 0
        while target.exists():
            n += 1
            target = folder / f"tasks-{stamp}-{n}.db"
        dst = sqlite3.connect(str(target))
        try:
            self._conn().backup(dst)
        finally:
            dst.close()
        old = sorted(folder.glob("tasks-*.db"), key=lambda p: (p.stat().st_mtime, p.name))
        removed = []
        for p in old[:-keep] if keep > 0 else []:
            p.unlink(missing_ok=True)
            removed.append(p.name)
        return target, removed

    # ---------- перенос из файлов ----------

    def import_files(self, files, dry_run=False, remote_agents=()):
        """Все файлы задач и log.jsonl хранилища files — в базу. Повтор ничего не дублирует.
        Отчёт: словарь imported / existing / errors / conflicts / events / event_errors. Задача, у которой
        несколько файлов (разные статусы или папки), НЕ переносится — попадает в conflicts списком."""
        report = {"imported": [], "existing": [], "errors": [], "conflicts": [], "events_added": 0,
                  "events_total": 0, "event_errors": []}
        idx = files._index()
        for tid in sorted(idx):
            refs = idx[tid]
            if len(refs) > 1:
                report["conflicts"].append({"id": tid, "files": [f"{r.to}/{r.path.name}" for r in refs]})
                continue
            r = refs[0]
            try:
                task = FileStore._load(r.path)
            except TaskError as exc:
                report["errors"].append({"id": tid, "file": f"{r.to}/{r.path.name}", "why": str(exc)})
                continue
            problems = validate(task, tid, r.to)
            if problems:
                report["errors"].append({"id": tid, "file": f"{r.to}/{r.path.name}", "why": "; ".join(problems)})
                continue
            if self.exists(tid):
                report["existing"].append(tid)
                continue
            task["status"] = _status_of(task) if r.status == "pending" else r.status
            if r.to in remote_agents or r.path.parent.is_symlink():
                origin = "remote"
            elif self._in_bus(r.path):
                origin = "bus"          # файл лежит в шине, агент живёт здесь: статус должен попадать в файл (_mirror)
            else:
                origin = "local"
            if not dry_run:
                self._import_one(task, origin, r.path)
            report["imported"].append(tid)
        # журнал: построчно, по числу вхождений каждой строки — повтор импорта ничего не добавляет
        try:
            lines = [l.strip() for l in files.log_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            lines = []
        wanted = {}
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                report["event_errors"].append(line[:100])
                continue
            report["events_total"] += 1
            wanted.setdefault(json.dumps(e, ensure_ascii=False), e)
        counts = {}
        for line in lines:
            try:
                key = json.dumps(json.loads(line), ensure_ascii=False)
            except ValueError:
                continue
            counts[key] = counts.get(key, 0) + 1
        have = {}
        for r in self._conn().execute("SELECT entry, COUNT(*) AS n FROM events GROUP BY entry"):
            have[r["entry"]] = r["n"]
        for key, n in counts.items():
            add = n - have.get(key, 0)
            if add <= 0:
                continue
            e = wanted[key]
            report["events_added"] += add
            if not dry_run:
                for _ in range(add):
                    self._conn().execute("INSERT INTO events (ts, task_id, entry) VALUES (?,?,?)",
                                         (e.get("ts"), e.get("task_id"), key))
        return report

    def repair_bus_origin(self, agents=None, backup_folder=None, dry_run=False):
        """Разовая и идемпотентная починка задач, перенесённых импортом с origin='local', хотя их файл лежит в шине
        (из-за этого статус не попадал в файл, и другая машина его не видела). Строка local, агент этой машины
        (agents; None — любой, кроме агентов другой машины), в шине ровно один файл с тем же id и это та же задача
        (to, from, created_at) → origin='bus' (только когда inbox машины — сама шина, то есть Windows), затем файл в шине приводится к статусу и содержимому базы: база
        хозяина главнее файла. Чужие, непонятные и не совпавшие — не трогаются, причина — в skipped.
        Перед первой правкой — резервная копия базы в backup_folder (не удалась — ничего не меняем).
        Отчёт: {"fixed": [(id, статус файла был, статус базы)], "skipped": [(id, почему)], "backup": путь|None,
        "error": текст|None}. Повтор ничего не меняет."""
        rep = {"fixed": [], "skipped": [], "backup": None, "error": None}
        if not self.shared_bus:         # только машина, у которой inbox и есть шина (Windows); Mac местные задачи не трогает
            return rep
        cands = []
        for r in self._conn().execute("SELECT * FROM tasks WHERE origin='local'").fetchall():
            agent = r["to_agent"]
            if agent in self.remote or (agents is not None and agent not in agents):
                continue
            d = self.bus_inbox / agent
            if not d.is_dir() or d.is_symlink():
                continue
            files = []
            try:
                for name in os.listdir(d):
                    p = parse_name(name)
                    if p and p[0] == r["id"]:
                        files.append((p[1], d / name))
            except OSError:
                continue
            if not files:
                continue
            if len(files) > 1:
                rep["skipped"].append((r["id"], t("store.bus_many", files=", ".join(f.name for _, f in files))))
                continue
            st_file, path = files[0]
            try:
                task = FileStore._load(path)
            except TaskError as exc:
                rep["skipped"].append((r["id"], t("store.bus_unreadable", exc=exc)))
                continue
            mine = json.loads(r["body"])
            if any(task.get(k) != (mine.get(k) if k != "to" else r["to_agent"]) for k in ("to", "from", "created_at")) \
                    or task.get("id") != r["id"]:
                rep["skipped"].append((r["id"], t("store.bus_other_task")))
                continue
            cands.append((r, st_file))
        if not cands or dry_run:
            rep["fixed"] = [(r["id"], sf, r["status"]) for r, sf in cands] if dry_run else []
            return rep
        self._need_write()
        if backup_folder:
            try:
                folder = Path(backup_folder)
                folder.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
                target = folder / f"before-bus-repair-{stamp}.db"
                n = 0
                while target.exists():
                    n += 1
                    target = folder / f"before-bus-repair-{stamp}-{n}.db"
                dst = sqlite3.connect(str(target))
                try:
                    self._conn().backup(dst)
                finally:
                    dst.close()
                rep["backup"] = str(target)
            except (OSError, sqlite3.Error) as exc:
                rep["error"] = t("store.backup_failed", exc=exc)
                return rep
        for r, st_file in cands:
            with self._tx() as c:
                cur = c.execute("UPDATE tasks SET origin='bus' WHERE id=? AND origin='local'", (r["id"],))
            if cur.rowcount != 1:
                continue
            self._mirror(r["id"])
            rep["fixed"].append((r["id"], st_file, r["status"]))
        return rep

    def _in_bus(self, path):
        """Файл лежит внутри папки inbox шины (Windows: весь inbox — шина)."""
        if not self.bus_inbox:
            return False
        try:
            Path(path).resolve().relative_to(self.bus_inbox.resolve())
            return True
        except (ValueError, OSError):
            return False

    def _import_one(self, task, origin, path):
        body = {k: v for k, v in task.items() if k != "status"}
        try:
            upd = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        except OSError:
            upd = now_iso()
        with self._tx() as c:
            c.execute("INSERT OR IGNORE INTO tasks (id,to_agent,from_agent,type,status,created_at,updated_at,origin,body)"
                      " VALUES (?,?,?,?,?,?,?,?,?)",
                      (task["id"], task["to"], task.get("from"), task.get("type"), task["status"],
                       task.get("created_at"), upd, origin, json.dumps(body, ensure_ascii=False)))

    def counts(self):
        """Число задач по статусам."""
        return {r["status"]: r["n"] for r in
                self._conn().execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}



def machine_name():
    return os.environ.get("ORCH_MACHINE", "windows" if os.name == "nt" else "mac")


def stores_for(root, machine=None, bus=None):
    """(inbox, журнал, ответы) машины: на Mac — в компании, на Windows — сама шина."""
    root = Path(root)
    machine = machine or machine_name()
    if machine == "mac":
        h = root / "shared" / "handoff"
        return h / "inbox", h / "log.jsonl", h / "answers"
    bus = Path(bus or os.environ.get("ORCH_BUS", root.parent / "company-bus"))
    return bus / "inbox", bus / "log.jsonl", bus / "answers"


def scan_inbox(inbox):
    """Мусор в приёмнике (только чтение, для самодиагностики): (непринятые, битые). Непринятые — файлы
    <имя>.json.rejected (демон отказал: повторный id, неверные поля); битые — ожидающие <id>.json, которые не
    читаются как JSON. Имена — «агент/файл»."""
    rejected, broken = [], []
    try:
        dirs = [p for p in sorted(Path(inbox).iterdir()) if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")]
    except OSError:
        return rejected, broken
    for d in dirs:
        try:
            names = sorted(e.name for e in os.scandir(d))
        except OSError:
            continue
        for name in names:
            if name.endswith(".rejected"):
                rejected.append(f"{d.name}/{name}")
                continue
            p = parse_name(name)
            if p and p[1] == "pending":
                try:
                    FileStore._load(d / name)
                except Corrupt:
                    broken.append(f"{d.name}/{name}")
                except TaskError:
                    pass
    return rejected, broken


KINDS = ("files", "sqlite")


def db_path(root):
    return Path(root) / "orchestrator" / "tasks.db"


def _has_legacy_tasks(inbox, log):
    """В папке inbox уже есть файлы задач (или журнал) — компания жила на files."""
    try:
        if Path(log).stat().st_size > 0:
            return True
    except OSError:
        pass
    try:
        for d in Path(inbox).iterdir():
            if d.is_dir() and any(parse_name(n) for n in os.listdir(d)):
                return True
    except OSError:
        pass
    return False


def store_kind(root, inbox=None, log=None):
    """Какое хранилище у ЭТОЙ машины. Порядок: ORCH_STORE → файл машины (поле store) → настройка компании
    store → по умолчанию: sqlite для новой компании; у компании с файлами задач и без базы — files
    (перевод — осознанный, командой tasks import и настройкой store)."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from company import machine_setting
    try:
        company_kind = json.loads((Path(root) / "sho1" / "company.json").read_text(encoding="utf-8-sig")).get("store")
    except (OSError, ValueError, AttributeError):
        company_kind = None
    kind = os.environ.get("ORCH_STORE") or machine_setting("store", root=root) or company_kind
    if kind:
        if kind not in KINDS:
            raise TaskError(t("store.kind_unsupported", kind=repr(kind)))
        return kind
    if db_path(root).exists():
        return "sqlite"
    if inbox is not None and _has_legacy_tasks(inbox, log):
        return "files"
    return "sqlite"


def registry_remote(root, machine):
    """Агенты реестра, живущие на другой машине (поле machine, по умолчанию mac)."""
    out = []
    for f in sorted((Path(root) / "agents").glob("*.json")):
        try:
            e = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(e, dict) and e.get("name") == f.stem and e.get("status", "active") in ("active", "paused") \
                and e.get("machine", "mac") != machine:
            out.append(f.stem)
    return out


def open_store(root=None, machine=None, bus=None, warn=None, readonly=False, kind=None):
    """Хранилище задач этой машины (files или sqlite — выбор по машине, см. store_kind)."""
    if root is None:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from company import company_root
        root = company_root()
    machine = machine or machine_name()
    inbox, log, _ = stores_for(root, machine, bus)
    kind = kind or store_kind(root, inbox, log)
    if kind == "files":
        return FileStore(inbox, log, warn=warn)
    busdir = Path(bus or os.environ.get("ORCH_BUS", Path(root).parent / "company-bus"))
    if machine != "mac":
        inbox_bus = inbox
    else:
        inbox_bus = busdir / "inbox"
    return SqliteStore(db_path(root), inbox, log, bus_inbox=inbox_bus,
                       snap_dir=Path(root) / "orchestrator" / "runs" / "tasks", warn=warn, readonly=readonly,
                       remote_agents=registry_remote(root, machine))


def bus_store(root=None, bus=None, warn=None):
    """Задачи в шине (company-bus): файлы Windows-агентов, журнал Windows."""
    if root is None:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from company import company_root
        root = company_root()
    bus = Path(bus or os.environ.get("ORCH_BUS", Path(root).parent / "company-bus"))
    return FileStore(bus / "inbox", bus / "log.jsonl", warn=warn)
