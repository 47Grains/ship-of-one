#!/usr/bin/env python3
"""Резервные копии базы задач (sqlite): три поколения локально + внешняя папка.

Без облачных API и без launchd/Планировщика: копии по таймеру делает демон (раз в 15 минут), команды —
`tasks backup`, `tasks backup --status`, `tasks config …`, `tasks restore`.

Поколения в папке копий (по умолчанию <папка данных фреймворка>/tasks-backups):
    tasks-latest.db   каждый запуск (раз в 15 минут)
    tasks-hourly.db   не чаще раза в час
    tasks-daily.db    не чаще раза в сутки
Каждое заменяется только проверенной копией. Перед копией — PRAGMA integrity_check живой базы: не прошла —
ни одна копия не трогается, наружу уходит сообщение «база не прошла проверку».

Внешняя копия (offsite): папка, которую синхронизирует приложение облака (OneDrive, Google Drive, iCloud,
Dropbox). Два раза в сутки туда кладётся свежая проверенная копия: во временный файл и переименование;
хранится одна и предыдущая (tasks-offsite.db, tasks-offsite.prev.db).

Настройки машины: поля backups и offsite в файле машины (действуют только для компании из его поля root),
переменные ORCH_BACKUPS и ORCH_OFFSITE — сильнее файла.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import company  # noqa: E402
from i18n import t  # noqa: E402

GENERATIONS = {"latest": 0, "hourly": 3600, "daily": 86400}     # поколение → минимум секунд между копиями
OFFSITE_EVERY = 43200                                           # два раза в сутки
SLACK = 60          # допуск: проход демона не точно по часам, «раз в час» не должно превращаться в «раз в два»
OFFSITE_NAME = "tasks-offsite.db"
OFFSITE_PREV = "tasks-offsite.prev.db"
REQUIRED_TABLE = "tasks"


def _expand(p):
    return Path(os.path.expanduser(str(p))).absolute()


def folder_setting(key, root, env):
    """Папка из настройки: переменная окружения → файл машины (для компании из его root) → None."""
    val = os.environ.get(env) or company.machine_setting(key, root=root)
    return _expand(val) if val else None


def backups_dir(root):
    return folder_setting("backups", root, "ORCH_BACKUPS") or company.data_dir() / "tasks-backups"


def offsite_dir(root):
    return folder_setting("offsite", root, "ORCH_OFFSITE")


def check_db(path):
    """(ok, подробности): файл открывается, PRAGMA integrity_check = ok, таблица задач на месте.
    Только читает и ничего не создаёт рядом (immutable): проверяется копия, а не живая база."""
    path = Path(path)
    if not path.is_file():
        return False, t("backups.err.no_file")
    c = None
    try:
        c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5)
        rows = [r[0] for r in c.execute("PRAGMA integrity_check")]
        if rows != ["ok"]:
            return False, "; ".join(str(r) for r in rows[:3])
        c.execute(f"SELECT COUNT(*) FROM {REQUIRED_TABLE}").fetchone()
        return True, "ok"
    except sqlite3.Error as exc:
        return False, str(exc)
    finally:
        if c is not None:
            c.close()


def check_conn(conn):
    """Проверка живой базы по уже открытому соединению."""
    try:
        rows = [r[0] for r in conn.execute("PRAGMA integrity_check")]
    except sqlite3.Error as exc:
        return False, str(exc)
    return (True, "ok") if rows == ["ok"] else (False, "; ".join(str(r) for r in rows[:3]))


def _mtime(p):
    try:
        return Path(p).stat().st_mtime
    except OSError:
        return None


def _iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


def _atomic_copy(src, dst):
    """Копия src в dst через временный файл рядом и переименование: читатель видит старое или новое целиком."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)  # rename-ok: файлы копий, не задачи
    finally:
        tmp.unlink(missing_ok=True)


def status(root):
    """Состояние копий по файлам: время последней хорошей копии каждого поколения, внешняя, папки.
    Время — mtime файла копии (файл заменяется только проверенной копией)."""
    folder = backups_dir(root)
    off = offsite_dir(root)
    gens = {g: _iso(_mtime(folder / f"tasks-{g}.db")) for g in GENERATIONS}
    out = {"folder": str(folder), **gens,
           "offsite_folder": str(off) if off else None,
           "offsite": _iso(_mtime(off / OFFSITE_NAME)) if off else None}
    if not off:
        out["offsite_note"] = t("backups.note.no_offsite")
    elif out["offsite"] is None:
        out["offsite_note"] = t("backups.note.offsite_pending")
    last = [t for t in (_mtime(folder / f"tasks-{g}.db") for g in GENERATIONS) if t]
    out["last_good"] = _iso(max(last)) if last else None
    return out


def run(store, root, now=None, force=False, log=None):
    """Один проход копирования. store — SqliteStore. Возвращает отчёт:
        {"ok": bool, "made": [поколения], "offsite": bool, "error": текст или None, "last_good": iso или None}
    now — время проверки «пора ли» (секунды, для тестов); force — все поколения и внешняя сейчас."""
    log = log or (lambda m: None)
    now = time_now() if now is None else now
    folder = backups_dir(root)
    off = offsite_dir(root)
    rep = {"ok": False, "made": [], "offsite": False, "error": None, "folder": str(folder)}

    def last_good():
        t = [x for x in (_mtime(folder / f"tasks-{g}.db") for g in GENERATIONS) if x]
        return _iso(max(t)) if t else None

    # 1. живая база — до любой копии
    try:
        ok, why = check_conn(store._conn())
    except sqlite3.Error as exc:     # файл настолько испорчен, что не открывается
        ok, why = False, str(exc)
    if not ok:
        rep.update(error=t("backups.err.integrity", why=why), last_good=last_good(), integrity=True)
        log(t("backups.log.integrity", last_good=rep['last_good'] or t("backups.word.none"), why=why))
        return rep
    folder.mkdir(parents=True, exist_ok=True)
    # 2. свежая копия во временный файл и её проверка
    tmp = folder / f".new-{os.getpid()}.tmp.db"
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            store._conn().backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")    # копия — один самодостаточный файл, без -wal/-shm
        finally:
            dst.close()
        ok, why = check_db(tmp)
        if not ok:
            rep.update(error=t("backups.err.fresh", why=why), last_good=last_good())
            log(t("backups.log.fresh", why=why))
            return rep
        # 3. поколения: заменяются только проверенной копией, не чаще своего срока
        for gen, every in GENERATIONS.items():
            target = folder / f"tasks-{gen}.db"
            m = _mtime(target)
            if force or gen == "latest" or m is None or now - m >= every - SLACK:
                _atomic_copy(tmp, target)
                rep["made"].append(gen)
        # 4. внешняя копия
        if off:
            try:
                target = off / OFFSITE_NAME
                m = _mtime(target)
                if force or m is None or now - m >= OFFSITE_EVERY - SLACK:
                    off.mkdir(parents=True, exist_ok=True)
                    fresh = off / f".{OFFSITE_NAME}.{os.getpid()}.new"
                    try:
                        shutil.copyfile(tmp, fresh)
                        ok, why = check_db(fresh)
                        if not ok:
                            raise OSError(t("backups.err.offsite_check", why=why))
                        if target.exists():
                            os.replace(target, off / OFFSITE_PREV)  # rename-ok: файлы копий, не задачи
                        os.replace(fresh, target)  # rename-ok: файлы копий, не задачи
                    finally:
                        fresh.unlink(missing_ok=True)
                    rep["offsite"] = True
            except OSError as exc:
                log(t("backups.log.offsite_unavailable", off=off, exc=exc))
                rep["offsite_error"] = str(exc)
        rep.update(ok=True, last_good=last_good())
        return rep
    finally:
        tmp.unlink(missing_ok=True)


def time_now():
    return datetime.now().timestamp()


# ---------- настройка машины ----------

def set_machine_setting(key, value, root):
    """Записать поле в файл машины (или убрать при value=None). Файл относится к одной компании (поле root):
    у чужой — отказ; у файла без root поле root ставится на эту компанию. Запись — через временный файл."""
    cfg = company.machine_config()
    if cfg.get("root") and not company._same_dir(cfg["root"], root):
        raise ValueError(t("backups.err.other_company", config=company.CONFIG, other=cfg['root'], root=root))
    cfg.setdefault("root", str(Path(root)))
    if value is None:
        cfg.pop(key, None)
    else:
        cfg[key] = str(value)
    company.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = company.CONFIG.with_name(company.CONFIG.name + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, company.CONFIG)  # rename-ok: файлы копий, не задачи
    return cfg


# ---------- восстановление ----------

def pid_alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                             capture_output=True).stdout.decode("cp866", "replace").lower()
        return f'"{pid}"' in out and "python" in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def daemon_running(root):
    lock = Path(root) / "orchestrator" / "daemon.lock"
    try:
        return pid_alive(int(lock.read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return False


def restore(backup_file, db_path, root=None):
    """Подставить копию вместо базы. Демон должен быть остановлен. Копия проверяется; текущая база (и её
    -wal/-shm) уходит в сторону с меткой времени, не удаляется. Возвращает (куда ушла старая или None)."""
    backup_file, db_path = Path(backup_file), Path(db_path)
    if root is not None and daemon_running(root):
        import daemonctl
        raise RuntimeError(daemonctl.tt("backups.err.daemon_running", "backups.err.daemon_running_win"))
    ok, why = check_db(backup_file)
    if not ok:
        raise RuntimeError(t("backups.err.restore_check", file=backup_file, why=why))
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    aside = None
    if any(db_path.with_name(db_path.name + s).exists() for s in ("", "-wal", "-shm")):
        aside = db_path.with_name(f"{db_path.name}.before-restore-{stamp}")
        n = 0
        while aside.exists():
            n += 1
            aside = db_path.with_name(f"{db_path.name}.before-restore-{stamp}-{n}")
        # служебные файлы WAL уходят вместе со старой базой: к восстановленной они не относятся
        for suffix in ("", "-wal", "-shm"):
            cur = db_path.with_name(db_path.name + suffix)
            if cur.exists():
                os.replace(cur, aside.with_name(aside.name + suffix))  # rename-ok: файлы копий, не задачи
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_copy(backup_file, db_path)
    ok, why = check_db(db_path)
    if not ok:
        raise RuntimeError(t("backups.err.restore_after", why=why))
    return aside
