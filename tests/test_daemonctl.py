"""daemonctl: остановка демона без bash (флаг stopped.flag + процесс по daemon.lock) и тексты своей платформы.

Запуск: python3 -m unittest discover -s tests
"""
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ORCH = Path(__file__).resolve().parent.parent / "orchestrator"
sys.path.insert(0, str(ORCH))
import daemonctl  # noqa: E402
import repohook  # noqa: E402


class FakeRun:
    """Исполнитель вместо subprocess.run: команды управления службами (schtasks, taskkill) только записывает и
    «успешно выполняет», tasklist отвечает, что процесс из tasklist_pid — python; остальное (ps) идёт как обычно."""

    def __init__(self, tasklist_pid=None):
        self.calls = []
        self.tasklist_pid = tasklist_pid
        self.real_run = subprocess.run

    def __call__(self, args, *a, **kw):
        name = _isolate.service_command(args)
        if name:
            self.calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")
        if args and args[0] == "tasklist":
            self.calls.append(list(args))
            out = f'"python.exe","{self.tasklist_pid}"\r\n'.encode() if self.tasklist_pid else b""
            return subprocess.CompletedProcess(args, 0, stdout=out, stderr=b"")
        return self.real_run(args, *a, **kw)

    def service_calls(self):
        return [c for c in self.calls if c[0] != "tasklist"]


def windows_os():
    """Копия модуля os, у которой os.name == "nt": daemonctl идёт по пути Windows (schtasks, taskkill, tasklist),
    а настоящая os, pathlib и остальное не затронуты."""
    fake = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os)})
    fake.name = "nt"
    return fake


class Stop(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRun()
        patcher = mock.patch.object(subprocess, "run", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_stop_sets_flag_kills_python_from_lock_and_removes_lock(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "orchestrator").mkdir()
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            try:
                self.fake.tasklist_pid = proc.pid    # на Windows stop спрашивает tasklist, что за процесс в lock
                p = daemonctl.paths(root)
                p["lock"].write_text(str(proc.pid), encoding="utf-8")
                self.assertEqual(daemonctl.stop(root), proc.pid)
                self.assertTrue(p["flag"].exists())
                self.assertFalse(p["lock"].exists())
                for _ in range(50):
                    if proc.poll() is not None:
                        break
                    time.sleep(0.1)
                if os.name == "nt":      # на Windows процесс убивает taskkill — он подменён, проверяем только вызов
                    self.assertEqual(self.fake.service_calls()[-1], ["taskkill", "/F", "/PID", str(proc.pid)])
                else:
                    self.assertIsNotNone(proc.poll(), "процесс из daemon.lock не остановлен")
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    def test_stop_without_lock_still_sets_flag(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(daemonctl.stop(d))
            self.assertTrue((Path(d) / "orchestrator" / "stopped.flag").exists())

    def test_stop_leaves_foreign_process_alone(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "orchestrator").mkdir()
            (Path(d) / "orchestrator" / "daemon.lock").write_text("999999999", encoding="utf-8")
            self.assertIsNone(daemonctl.stop(d))

    def test_stop_on_windows_calls_schtasks_end_and_taskkill_but_runs_nothing_real(self):
        self.fake.tasklist_pid = 4242
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "orchestrator").mkdir()
            (Path(d) / "orchestrator" / "daemon.lock").write_text("4242", encoding="utf-8")
            with mock.patch.object(daemonctl, "os", windows_os()):
                self.assertEqual(daemonctl.stop(d), 4242)
            self.assertEqual(self.fake.service_calls(), [["schtasks", "/End", "/TN", "Company daemon"],
                                                         ["taskkill", "/F", "/PID", "4242"]])
            self.assertTrue((Path(d) / "orchestrator" / "stopped.flag").exists())
            self.assertFalse((Path(d) / "orchestrator" / "daemon.lock").exists())

    def test_start_on_windows_removes_flag_and_calls_schtasks_run(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "orchestrator").mkdir()
            flag = Path(d) / "orchestrator" / "stopped.flag"
            flag.write_text("", encoding="utf-8")
            with mock.patch.object(daemonctl, "os", windows_os()):
                self.assertEqual(daemonctl.start(d), 0)
            self.assertFalse(flag.exists())
            self.assertEqual(self.fake.service_calls(), [["schtasks", "/Run", "/TN", "Company daemon"]])

    def test_start_off_windows_runs_no_command(self):
        with tempfile.TemporaryDirectory() as d:
            if os.name != "nt":
                self.assertEqual(daemonctl.start(d), 1)
                self.assertEqual(self.fake.calls, [])


class Guard(unittest.TestCase):
    """Защита tests/_isolate.py: настоящая команда управления службами в тесте — понятная ошибка, а не остановка демона."""

    def test_service_commands_are_recognised(self):
        for argv in (["schtasks", "/End", "/TN", "Company daemon"], ["C:\\Windows\\System32\\schtasks.exe", "/Run"],
                     ["taskkill", "/F", "/PID", "1"], ["launchctl", "unload", "x"], ["systemctl", "stop", "x"],
                     ["powershell", "-Command", "Stop-ScheduledTask -TaskName x"], ["orchestrator/ctl", "stop"], [sys.executable, "orchestrator/daemonctl.py", "stop"]):
            self.assertTrue(_isolate.service_command(argv), argv)

    def test_harmless_commands_pass(self):
        for argv in (["git", "status"], [sys.executable, "-c", "pass"], ["tasklist"], ["ps", "-p", "1"],
                     ["orchestrator/ctl", "status"], [sys.executable, "orchestrator/daemonctl.py", "logs"]):
            self.assertEqual(_isolate.service_command(argv), "", argv)

    def test_read_only_queries_pass(self):
        for argv in (["schtasks", "/Query", "/TN", "Company daemon"], ["schtasks.exe", "/query", "/FO", "LIST"],
                     ["launchctl", "list"], ["launchctl", "print", "gui/501/x"], ["sc", "query", "x"],
                     ["sc", "queryex", "x"], ["tasklist", "/FI", "PID eq 1"]):
            self.assertEqual(_isolate.service_command(argv), "", argv)

    def test_mutating_forms_are_refused(self):
        for argv in (["schtasks", "/End", "/TN", "x"], ["schtasks", "/Run", "/TN", "x"], ["schtasks", "/Create", "/TN", "x"],
                     ["schtasks", "/Delete", "/TN", "x"], ["schtasks", "/Change", "/TN", "x"], ["schtasks"],
                     ["schtasks", "/Query", "/End"],
                     ["launchctl", "load", "x"], ["launchctl", "unload", "x"], ["launchctl", "bootout", "x"],
                     ["launchctl", "bootstrap", "x"], ["launchctl", "kickstart", "x"], ["launchctl", "kill", "9", "x"],
                     ["launchctl", "stop", "x"], ["launchctl", "start", "x"],
                     ["sc", "stop", "x"], ["sc", "start", "x"], ["sc", "config", "x"], ["sc", "delete", "x"],
                     ["net", "stop", "x"], ["net", "start", "x"]):
            self.assertTrue(_isolate.service_command(argv), argv)

    def test_every_test_module_imports_isolate(self):
        """Тесты на Windows идут по модулям в отдельных процессах: защита должна подключаться в каждом модуле."""
        for p in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
            text = p.read_text(encoding="utf-8")
            self.assertRegex(text, r"(?m)^import _isolate\b", f"{p.name}: нет `import _isolate` (первым)")

    def test_diagnose_does_not_swallow_refusal(self):
        """diagnose.run ловит только OSError/SubprocessError: отказ защиты виден тесту, а не превращается в «служба не найдена»."""
        import diagnose
        with self.assertRaises(_isolate.RealServiceCommand):
            diagnose.run(["schtasks", "/End", "/TN", "Company daemon"], timeout=5)
        self.assertFalse(issubclass(_isolate.RealServiceCommand, (OSError, subprocess.SubprocessError)))

    def test_real_schtasks_is_refused_with_clear_error(self):
        with self.assertRaises(_isolate.RealServiceCommand) as cm:
            subprocess.run(["schtasks", "/End", "/TN", "Company daemon"], capture_output=True)
        self.assertIn("настоящую команду управления службами", str(cm.exception))

    def test_unpatched_stop_on_windows_path_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(daemonctl, "os", windows_os()):
                with self.assertRaises(_isolate.RealServiceCommand):
                    daemonctl.start(d)


class Texts(unittest.TestCase):
    def test_command_names_this_module(self):
        self.assertIn("daemonctl.py", daemonctl.command())

    def test_platform_text_has_no_ctl_on_windows(self):
        for key in ("backups.err.daemon_running", "restore.next", "init.next"):
            text = daemonctl.tt(key, key + "_win", target="x", fw="/fw")
            self.assertNotIn(key, text)
            if os.name == "nt":
                self.assertNotIn("orchestrator/ctl", text)
                self.assertIn("daemonctl.py", text)

    def test_combine_hint_uses_hook_interpreter(self):
        hint = repohook.combine_hint("x/pre-push")
        if os.name == "nt":
            self.assertIn(sys.executable.replace("\\", "/"), hint)
            self.assertNotIn("python3", hint)
        else:
            self.assertIn("python3", hint)


if __name__ == "__main__":
    unittest.main()
