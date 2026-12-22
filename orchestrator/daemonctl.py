#!/usr/bin/env python3
"""Остановка и запуск демона без bash — для Windows (там нет orchestrator/ctl); на Mac и Linux тоже работает.

    python orchestrator/daemonctl.py stop     флаг stopped.flag + остановка процесса по daemon.lock (та же логика, что у кнопки Пульта)
    python orchestrator/daemonctl.py start    снять флаг и запустить задачу Планировщика «Company daemon» (Windows)
    python orchestrator/daemonctl.py logs [N] последние N строк журнала демона (по умолчанию 50)

Одного Stop-ScheduledTask мало: демон сам перезапускается и после этого с задачей Планировщика не связан,
а сторож раз в 5 минут поднимает его снова — поэтому сначала флаг, потом процесс.
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from company import company_root  # noqa: E402

# Консоль Windows (cp1251/cp866) не знает части символов — печатаем в utf-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

TASK = "Company daemon"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def command():
    """Команда для советов: как запустить этот модуль (на Windows — `python`, а не заглушка python3)."""
    py = "python" if os.name == "nt" else "python3"
    return f'{py} "{Path(__file__).resolve()}"'


def tt(key, key_win, **kw):
    """Текст каталога для своей платформы: на Windows — key_win ({ctl} — команда этого модуля, {fw} — папка
    фреймворка с обратными косыми); на остальных — key (без orchestrator/ctl на Windows)."""
    from i18n import t
    if os.name != "nt":
        return t(key, **kw)
    fw = str(Path(__file__).resolve().parents[1]).replace("/", "\\")
    kw.setdefault("fw", fw)
    return t(key_win, ctl=command(), **kw)


def paths(root=None):
    orch = Path(root or company_root()) / "orchestrator"
    return {"orch": orch, "lock": orch / "daemon.lock", "flag": orch / "stopped.flag", "log": orch / "daemon.log"}


def lock_pid(lock):
    try:
        return int(Path(lock).read_text(encoding="utf-8").strip().splitlines()[0])
    except (OSError, ValueError, IndexError):
        return None


def is_python_process(pid):
    """Процесс pid жив и это python (чужой процесс с тем же номером не трогаем)."""
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                 timeout=60, creationflags=NOWIN).stdout.decode("cp866", errors="replace").lower()
        except (OSError, subprocess.SubprocessError):
            return False
        return f'"{pid}"' in out and "python" in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return True       # ps недоступен — процесс жив, а проверить имя нечем
    return "python" in out.lower()


def kill(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=60, creationflags=NOWIN)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def stop(root=None):
    """Ставит stopped.flag, снимает задачу Планировщика, убивает процесс из daemon.lock. Возвращает pid или None."""
    p = paths(root)
    p["orch"].mkdir(parents=True, exist_ok=True)
    p["flag"].write_text("", encoding="utf-8")
    if os.name == "nt":
        try:
            subprocess.run(["schtasks", "/End", "/TN", TASK], capture_output=True, timeout=60, creationflags=NOWIN)
        except (OSError, subprocess.SubprocessError):
            pass
    pid = lock_pid(p["lock"])
    killed = None
    if pid and is_python_process(pid):
        kill(pid)
        killed = pid
    try:
        p["lock"].unlink()
    except OSError:
        pass
    return killed


def start(root=None):
    p = paths(root)
    try:
        p["flag"].unlink()
    except OSError:
        pass
    if os.name != "nt":
        return 1
    r = subprocess.run(["schtasks", "/Run", "/TN", TASK], capture_output=True, timeout=60, creationflags=NOWIN)
    return r.returncode


def logs(n=50, root=None):
    try:
        return "\n".join(paths(root)["log"].read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def main(argv):
    cmd = argv[0] if argv else ""
    if cmd == "stop":
        pid = stop()
        print(f"stopped (pid {pid})" if pid else "stopped (no running process)")
        return 0
    if cmd == "start":
        code = start()
        print("started" if code == 0 else "flag removed; start the daemon by hand (python orchestrator/daemon.py)")
        return 0
    if cmd == "logs":
        n = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 50
        print(logs(n))
        return 0
    print("usage: daemonctl.py {stop|start|logs [N]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
