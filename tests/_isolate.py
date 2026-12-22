"""Изоляция тестов от этой машины. Импортировать ПЕРВЫМ в каждом тестовом модуле (до company, taskstore, daemon).

Тест не должен читать настоящий файл машины (~/.config/company-daemon/company.json), папки пользователя и
переменные ORCH_*: на машине с store=sqlite в файле машины результат тестов был бы другим. Поэтому при импорте:
HOME, USERPROFILE и APPDATA указывают на временную папку, переменные ORCH_* убраны. Подпроцессы тестов берут
окружение из os.environ и наследуют это.

    import _isolate  # noqa: F401  (первым)
    _isolate.write_machine_config(root=str(co), store="sqlite")   # файл машины для теста
"""
import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path

HOME = Path(tempfile.mkdtemp(prefix="sho-test-home-")).resolve()
atexit.register(shutil.rmtree, str(HOME), True)

for _k in [k for k in os.environ if k.startswith("ORCH_")]:
    del os.environ[_k]
os.environ["HOME"] = str(HOME)
os.environ["USERPROFILE"] = str(HOME)
os.environ["APPDATA"] = str(HOME / "AppData" / "Roaming")
os.environ.pop("XDG_CONFIG_HOME", None)
os.environ.pop("XDG_DATA_HOME", None)
# Windows: папки облака берутся из переменных OneDrive* — на машине с OneDrive проверка «облаков нет» иначе ложна
for _k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
    os.environ.pop(_k, None)


def machine_config_path():
    """Где фреймворк ищет файл машины при этой подмене (company.CONFIG, если модуль уже импортирован)."""
    if os.name == "nt":
        return Path(os.environ["APPDATA"]) / "company-daemon" / "company.json"
    return HOME / ".config" / "company-daemon" / "company.json"


def write_machine_config(**fields):
    p = machine_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
    return p


def clear_machine_config():
    machine_config_path().unlink(missing_ok=True)


# --- защита рабочей машины: тест не запускает настоящее управление службами ---------------------------------------
# 22.12 прогон tests/test_daemonctl.py на Windows выполнил настоящий `schtasks /End` и остановил рабочий демон.
# Поэтому при импорте этого модуля (его импортирует каждый тестовый модуль первым) subprocess.Popen — через него идут
# и run, и call, и check_output — отказывает на командах управления службами и процессами. Тесты, которым нужна такая
# команда, подменяют subprocess.run своим исполнителем (см. tests/test_daemonctl.py) и проверяют аргументы.
# Подпроцессы, запущенные тестом (python orchestrator/...), эту защиту не наследуют: там действует подмена HOME/APPDATA.
import subprocess  # noqa: E402

SERVICE_COMMANDS = {"schtasks", "taskkill", "launchctl", "systemctl", "sc", "net", "pkill", "killall", "kill"}
# Команды, у которых чтение разрешено: schtasks /Query, launchctl list|print, sc query|queryex (tasklist вне списка — всегда можно).
# Запрещено всё прочее: schtasks /End /Run /Create /Delete /Change, launchctl load|unload|bootout|bootstrap|kickstart|kill|
# stop|start, sc stop|start|config|delete, net stop|start. Для schtasks глагол ищется как ключ /Query, для остальных — первое слово.
READ_ONLY_VERBS = {"schtasks": ("/query",), "launchctl": ("list", "print"), "sc": ("query", "queryex")}
SERVICE_WORDS = ("Stop-ScheduledTask", "Start-ScheduledTask", "Unregister-ScheduledTask", "Register-ScheduledTask",
                 "Stop-Process", "Stop-Service", "Start-Service", "Restart-Service")
CTL_VERBS = ("stop", "start", "restart")


class RealServiceCommand(RuntimeError):
    pass


def service_command(args):
    """Что именно в команде управляет службой или убивает процесс; пусто — команда безопасна."""
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [args]
    args = [os.fsdecode(a) for a in args]
    if not args:
        return ""
    base = [Path(a.replace("\\", "/")).name.lower() for a in args]
    name = base[0][:-4] if base[0].endswith(".exe") else base[0]
    if name in READ_ONLY_VERBS:
        # Только чтение разрешено (doctor спрашивает состояние служб); всё остальное, в том числе неизвестный глагол, — отказ.
        verbs = [a.lower() for a in args[1:] if not a.startswith("\\\\")]
        if name == "schtasks":
            upper = [a.upper() for a in args[1:]]
            if "/QUERY" in upper and not any(v in upper for v in ("/END", "/RUN", "/CREATE", "/DELETE", "/CHANGE")):
                return ""
            return name
        first = next((a for a in verbs if not a.startswith("-")), "")
        return "" if first in READ_ONLY_VERBS[name] else f"{name} {first}".strip()
    if name in SERVICE_COMMANDS:
        return name
    if name in ("powershell", "pwsh"):
        for word in SERVICE_WORDS:
            if any(word.lower() in a.lower() for a in args[1:]):
                return word
    ctl = name in ("ctl", "daemonctl.py") or (name.startswith("python") and len(base) > 1
                                              and base[1] in ("ctl", "daemonctl.py"))
    if ctl:
        for a in args[1:]:
            if a in CTL_VERBS:
                return "ctl " + a
    return ""


_real_popen_init = subprocess.Popen.__init__


def _guarded_popen_init(self, args, *a, **kw):
    bad = service_command(args)
    if bad:
        raise RealServiceCommand(
            f"тест пытается выполнить настоящую команду управления службами/процессами ({bad}): {args!r}. "
            "Подмените subprocess.run своим исполнителем и проверьте аргументы (tests/test_daemonctl.py).")
    _real_popen_init(self, args, *a, **kw)


if subprocess.Popen.__init__ is not _guarded_popen_init:
    subprocess.Popen.__init__ = _guarded_popen_init
