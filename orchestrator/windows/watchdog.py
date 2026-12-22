"""Сторож демона на Windows.

Планировщик («Company daemon watchdog») запускает его раз в 5 минут через pythonw — без окна.
  1. Владелец остановил демон кнопкой в Пульте (файл orchestrator/stopped.flag) — ничего не делает.
  2. Демон жив (pid из daemon.lock — процесс python) — ничего не делает.
  3. Иначе подтягивает свежий код pm (git pull --ff-only: если демон упал из-за ошибки в новом коде,
     исправление уже может лежать на GitHub) и запускает задачу Планировщика «Company daemon».
Журнал — orchestrator/watchdog.log (последние 200 строк).
"""
import subprocess
from datetime import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from company import company_root  # noqa: E402  экземпляр компании
from i18n import t  # noqa: E402  тексты — orchestrator/locales, ключи watchdog.*
ROOT = company_root()
ORCH = ROOT / "orchestrator"
LOCK = ORCH / "daemon.lock"
FLAG = ORCH / "stopped.flag"
LOG = ORCH / "watchdog.log"
TASK = "Company daemon"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, timeout=120, creationflags=NOWIN)


def log(text):
    line = f"{datetime.now().astimezone().isoformat(timespec='seconds')}  {text}"
    try:
        old = LOG.read_text(encoding="utf-8").splitlines()[-199:] if LOG.exists() else []
        LOG.write_text("\n".join(old + [line]) + "\n", encoding="utf-8")
    except OSError:
        pass


def daemon_alive():
    try:
        pid = int(LOCK.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    try:
        out = run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]).stdout
    except (OSError, subprocess.SubprocessError):
        return True   # не смогли проверить — не трогаем
    text = out.decode("cp866", errors="replace").lower()
    return f'"{pid}"' in text and "python" in text


def main():
    if FLAG.exists() or daemon_alive():
        return
    pull = run(["git", "-C", str(ROOT), "pull", "--ff-only", "-q"])
    note = "" if pull.returncode == 0 else t("watchdog.pull_failed", err=pull.stderr.decode("utf-8", "replace").strip()[-160:])
    start = run(["schtasks", "/Run", "/TN", TASK])
    ok = t("watchdog.started") if start.returncode == 0 else t("watchdog.not_started", out=start.stdout.decode("cp866", "replace").strip()[-160:])
    log(t("watchdog.line", status=ok, note=note))


if __name__ == "__main__":
    main()
