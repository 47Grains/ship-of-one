"""Установка «как у пользователя»: команды из INSTALL.md, автозапуск (autostart), Пульт (pult), хук директора.

Настоящий Claude, launchd, SwiftBar и Планировщик не трогаются: HOME/APPDATA подменены, ORCH_SERVICE_CALLS=off
(файлы служб пишутся, системные вызовы — нет), SwiftBar — пустая папка-заглушка. Windows на Mac не запустить: для неё
проверяется, что команда собирает правильные аргументы schtasks/PowerShell (режим --dry-run и чистые функции) и что
INSTALL.md ссылается на существующие команды и флаги.
Запуск: python3 -m unittest discover -s tests
"""
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
INSTALL = ROOT / "INSTALL.md"
INSTALLS = {"ru": INSTALL, "en": ROOT / "INSTALL.en.md", "uk": ROOT / "INSTALL.uk.md"}
# Метки-подсказки в команде «agent new» на каждом языке → русский вид (для сравнения наборов команд)
LABELS = {"<name>": "<имя>", "<role>": "<роль>", "<project>": "<проект>", "<project-folder>": "<папка-проекта>",
          "<ім’я>": "<имя>", "<роль>": "<роль>", "<проєкт>": "<проект>", "<тека-проєкту>": "<папка-проекта>"}
MAC = sys.platform == "darwin"


def load_script(name):
    """Подключить скрипт без расширения как модуль (чистые функции autostart и pult)."""
    path = str(ORCH / name)
    loader = importlib.machinery.SourceFileLoader(f"sho_{name}", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- Разбор INSTALL.md

FENCE = re.compile(r"^```(bash|powershell)([^\n]*)\n(.*?)^```", re.S | re.M)
PLACEHOLDER = re.compile(r"<[^<>\s][^<>]*>")


def blocks(section, path=INSTALL):
    """[(язык, метки, [команды])] блоков кода раздела «## Mac» или «## Windows» INSTALL.md (или его перевода)."""
    text = path.read_text(encoding="utf-8")
    m = re.search(rf"^## {section}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert m, f"в INSTALL.md нет раздела «{section}»"
    out = []
    for b in FENCE.finditer(m.group(1)):
        cmds = [ln.strip() for ln in b.group(3).splitlines() if ln.strip() and not ln.strip().startswith("#")]
        out.append((b.group(1), b.group(2).split(), cmds))
    return out


def all_blocks(path=INSTALL):
    text = path.read_text(encoding="utf-8")
    return [(b.group(1), b.group(2).split(), [ln.strip() for ln in b.group(3).splitlines()
                                              if ln.strip() and not ln.strip().startswith("#")])
            for b in FENCE.finditer(text)]


def script_refs(cmd):
    """(имя скрипта, [слова после него]) из команды с orchestrator/<имя> или orchestrator\\<имя>."""
    m = re.search(r"orchestrator[/\\]([\w.-]+)(.*)$", cmd)
    if not m:
        return None, []
    return m.group(1), m.group(2).split()


class InstallMdRefs(unittest.TestCase):
    """INSTALL.md (и его переводы) не должен ссылаться на несуществующую команду, подкоманду или флаг."""

    def test_has_both_sections_and_blocks(self):
        for lang, path in INSTALLS.items():
            for sec in ("Mac", "Windows"):
                self.assertGreaterEqual(len(blocks(sec, path)), 6, f"{lang}: {sec}")

    def test_every_command_and_flag_exists(self):
        for lang, path in INSTALLS.items():
            seen = 0
            for _, tags, cmds in all_blocks(path):
                for cmd in cmds:
                    name, words = script_refs(cmd)
                    if name is None:
                        continue
                    seen += 1
                    p = ORCH / name
                    self.assertTrue(p.is_file(), f"{path.name}: нет команды orchestrator/{name} ({cmd})")
                    src = p.read_text(encoding="utf-8-sig")
                    for w in words:
                        w = w.strip("\"'")
                        if w == "--help" or w.startswith("<") or not w or not re.fullmatch(r"-{0,2}[A-Za-z][\w-]*", w):
                            continue                       # метка, значение, путь
                        self.assertIn(w, src, f"{path.name}: «{w}» нет в orchestrator/{name} ({cmd})")
            self.assertGreater(seen, 20, lang)

    def test_platform_interpreters_and_placeholders(self):
        known = {"<FW>", "<COMPANY>", "<NAME>", "<CLOUD>", "<LANG>", *LABELS, *LABELS.values()}
        for lang, path in INSTALLS.items():
            for l, tags, cmds in all_blocks(path):
                for cmd in cmds:
                    if l == "bash" and cmd.startswith("python"):
                        self.assertTrue(cmd.startswith("python3 "), cmd)
                    if l == "powershell" and cmd.startswith("python"):
                        self.assertTrue(cmd.startswith("python "), cmd)
                        if "<FW>" in cmd:
                            self.assertIn("<FW>\\orchestrator\\", cmd)
                    for ph in PLACEHOLDER.findall(cmd):
                        self.assertIn(ph, known, f"{path.name}: неизвестная метка {ph} в: {cmd}")

    def test_service_commands_in_both_systems(self):
        for lang, path in INSTALLS.items():
            for sec, py in (("Mac", "python3"), ("Windows", "python")):
                text = " ".join(c for _, _, cmds in blocks(sec, path) for c in cmds)
                for need in ("orchestrator/init", "orchestrator/agent check", "orchestrator/autostart",
                             "orchestrator/pult", "orchestrator/install-director-hook", "orchestrator/doctor --fix",
                             "orchestrator/doctor --json", "orchestrator/tasks config offsite"):
                    self.assertIn(need, text.replace("\\", "/"), f"{path.name} {sec}: нет {need}")

    def test_translations_have_the_same_commands_as_the_russian_one(self):
        """Команды, флаги, метки, метки блоков и порядок шагов во всех трёх версиях совпадают."""
        def norm(cmd):
            for k, v in LABELS.items():
                cmd = cmd.replace(k, v)
            return cmd

        def commands(path):
            return {sec: [(l, tuple(tags), tuple(norm(c) for c in cmds)) for l, tags, cmds in blocks(sec, path)]
                    for sec in ("Mac", "Windows")}

        def steps(path):
            text = path.read_text(encoding="utf-8")
            return [re.match(r"### \S+ ([MW]\d)", ln).group(1) for ln in text.splitlines()
                    if re.match(r"### \S+ [MW]\d", ln)]

        ru = commands(INSTALL)
        for lang in ("en", "uk"):
            other = commands(INSTALLS[lang])
            for sec in ("Mac", "Windows"):
                self.assertEqual(other[sec], ru[sec], f"INSTALL.{lang}.md: команды раздела «{sec}» расходятся с INSTALL.md")
            self.assertEqual(steps(INSTALLS[lang]), steps(INSTALL), lang)
        self.assertEqual(steps(INSTALL), [f"{p}{n}" for p in "M" for n in range(1, 9)] + [f"W{n}" for n in range(1, 9)])
        # метки подстановки во всех версиях объяснены в одной и той же таблице
        for lang, path in INSTALLS.items():
            text = path.read_text(encoding="utf-8")
            for ph in ("<FW>", "<COMPANY>", "<NAME>", "<CLOUD>", "<LANG>"):
                self.assertIn(f"| `{ph}` |", text, f"{path.name}: нет метки {ph} в таблице")

    def test_language_switch_line_and_cross_links(self):
        for lang, path in INSTALLS.items():
            first = path.read_text(encoding="utf-8").splitlines()[0]
            for other, p in INSTALLS.items():
                if other != lang:
                    self.assertIn(f"({p.name})", first, f"{path.name}: в строке выбора языка нет {p.name}")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("INSTALL.en.md", readme)
        self.assertIn("INSTALL.uk.md", readme)

    def test_scripts_without_extension_are_executable_on_unix(self):
        for name in ("autostart", "pult", "init", "doctor", "install-director-hook"):
            self.assertTrue(os.access(ORCH / name, os.X_OK), name)


# ---------------------------------------------------------------- autostart / pult: чистая логика

class AutostartLogic(unittest.TestCase):
    def setUp(self):
        self.mod = load_script("autostart")

    def test_mac_plist_fields(self):
        d = self.mod.mac_plist("/co/acme", python="/usr/bin/python3", path_env="/x:/y")
        self.assertEqual(d["Label"], "com.shipofone.daemon")
        self.assertEqual([Path(x).as_posix() for x in d["ProgramArguments"]],
                         ["/usr/bin/python3", (ORCH / "daemon.py").as_posix()])
        self.assertTrue(d["RunAtLoad"])
        self.assertEqual(d["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(d["EnvironmentVariables"]["PATH"], "/x:/y")
        self.assertEqual(d["WorkingDirectory"], "/co/acme")
        self.assertEqual(Path(d["StandardOutPath"]).as_posix(), "/co/acme/orchestrator/launchd.log")
        self.assertIn("daemon.py", plistlib.dumps(d).decode("utf-8"))      # так doctor узнаёт службу

    def test_windows_schtasks_arguments(self):
        cmds = dict(self.mod.win_commands("C:/co", pythonw="C:\\Py\\pythonw.exe"))
        daemon, watch = cmds["Company daemon"], cmds["Company daemon watchdog"]
        self.assertEqual(daemon[:2], ["schtasks", "/Create"])
        self.assertIn("/F", daemon)
        self.assertEqual(daemon[daemon.index("/SC") + 1], "ONLOGON")
        self.assertEqual(daemon[daemon.index("/TN") + 1], "Company daemon")
        self.assertEqual(daemon[daemon.index("/TR") + 1], f'"C:\\Py\\pythonw.exe" "{ORCH / "daemon.py"}"')
        self.assertEqual(watch[watch.index("/SC") + 1], "MINUTE")
        self.assertEqual(watch[watch.index("/MO") + 1], "5")
        self.assertEqual(watch[watch.index("/TR") + 1], f'"C:\\Py\\pythonw.exe" "{ORCH / "windows" / "watchdog.py"}"')
        self.assertNotIn("/RU", daemon)                                      # от своего пользователя, без пароля
        self.assertTrue(all("ORCH_BUS" not in " ".join(c) for c in cmds.values()))
        # имена задач — те же, что ищет doctor
        diag = (ORCH / "diagnose.py").read_text(encoding="utf-8")
        self.assertIn('"Company daemon"', diag)
        self.assertIn('"Company daemon watchdog"', diag)


# ---------------------------------------------------------------- Сквозной прогон «как у пользователя»

FAKE_CLAUDE = "#!/bin/sh\necho '9.9.9 (Claude Code)'\n"


class UserBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.home = self.t / "home"
        self.home.mkdir()
        self.work = self.t / "ShipOfOne"
        self.co = self.work / "company"
        self.cloud = self.t / "cloud"
        self.cloud.mkdir()
        self.bin = self.t / "bin"
        self.bin.mkdir()
        claude = self.bin / "claude"
        claude.write_text(FAKE_CLAUDE, encoding="utf-8")
        claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
        self.swiftbar = self.t / "SwiftBar.app"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ORCH_")}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), APPDATA=str(self.home / "AppData" / "Roaming"),
                        PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}", ORCH_SERVICE_CALLS="off",
                        ORCH_SWIFTBAR_APP=str(self.swiftbar))
        self.env.pop("XDG_CONFIG_HOME", None)

    def tearDown(self):
        self._tmp.cleanup()

    def run_py(self, script, *args, env=None):
        return subprocess.run([sys.executable, str(ORCH / script), *map(str, args)], env={**self.env, **(env or {})},
                              capture_output=True, text=True, encoding="utf-8", timeout=300)

    def subst(self, text):
        for k, v in {"<FW>": str(ROOT), "<COMPANY>": str(self.co), "<NAME>": "Acme", "<LANG>": "ru", "<CLOUD>": str(self.cloud / "company-backups")}.items():
            text = text.replace(k, v)
        return text

    @property
    def plist(self):
        return self.home / "Library" / "LaunchAgents" / "com.shipofone.daemon.plist"


@unittest.skipUnless(MAC, "сквозной прогон Mac — только на Mac")
class MacAsUser(UserBase):
    def test_install_md_commands_in_order(self):
        """Все команды Mac из INSTALL.md по порядку (кроме помеченных no-test), каждая — как написана."""
        self.swiftbar.mkdir()
        ran = []
        report = None
        for lang, tags, cmds in blocks("Mac"):
            if lang != "bash" or "no-test" in tags:
                continue
            for cmd in cmds:
                name, _ = script_refs(cmd)
                if name is None or not cmd.startswith("python3 "):
                    continue                           # python3 --version, git, claude: окружение этой машины
                argv = [sys.executable] + shlex.split(self.subst(cmd))[1:]
                r = subprocess.run(argv, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=300)
                ran.append(cmd)
                if name == "doctor":
                    self.assertIn(r.returncode, (0, 1, 2), cmd + r.stdout + r.stderr)
                    if "--json" in argv:
                        report = json.loads(r.stdout)
                else:
                    self.assertEqual(r.returncode, 0, f"{cmd}\n{r.stdout}\n{r.stderr}")
        self.assertGreaterEqual(len(ran), 10, ran)
        # служба и Пульт записаны там, где их ищет самодиагностика
        self.assertTrue(self.plist.is_file())
        self.assertTrue((self.home / ".company-tray" / "plugins" / "company-daemon.10s.sh").is_file())
        hook = json.loads((self.co / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        self.assertIn("SessionStart", hook["hooks"])
        offsite = json.loads((self.home / ".config" / "company-daemon" / "company.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(offsite["root"]), self.co)
        # итог: без ошибок, кроме «демон не запущен» (launchd в тесте не вызывается), автозапуск найден
        checks = {c["id"]: c for c in report["checks"]}
        errors = [c["id"] for c in report["checks"] if c["status"] == "error"]
        self.assertEqual([e for e in errors if e != "daemon.running"], [], json.dumps(report["checks"], ensure_ascii=False))
        self.assertEqual(checks["daemon.autostart"]["status"], "ok", checks["daemon.autostart"])
        self.assertEqual(checks["hooks.pm_inbox"]["status"], "ok", checks["hooks.pm_inbox"])


class WindowsDryRun(UserBase):
    """Показ команд для Windows (--platform windows --dry-run) — на любой системе, ничего не ставит."""
    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_py("init", self.co, "--name", "Acme").returncode, 0)

    def test_autostart_windows_dry_run_prints_schtasks(self):
        r = self.run_py("autostart", "--platform", "windows", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        for need in ("Company daemon", "Company daemon watchdog", "ONLOGON", "MINUTE", "daemon.py", "watchdog.py"):
            self.assertIn(need, r.stdout)
        r = self.run_py("autostart", "--platform", "windows", "--remove", "--dry-run")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Company daemon watchdog", r.stdout)
        self.assertFalse(self.plist.exists())

    def test_pult_windows_dry_run_names_the_installer(self):
        r = self.run_py("pult", "--platform", "windows", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("install-tray.ps1", r.stdout)
        self.assertIn("-ExecutionPolicy", r.stdout)
        r = self.run_py("pult", "--platform", "windows", "--remove", "--dry-run")
        self.assertIn("Company daemon tray", r.stdout)
        self.assertTrue((ORCH / "tray" / "windows" / "install-tray.ps1").is_file())


@unittest.skipUnless(MAC, "launchd и SwiftBar — только Mac")
class MacServices(UserBase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_py("init", self.co, "--name", "Acme").returncode, 0)

    def test_autostart_cycle(self):
        r = self.run_py("autostart", "--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("не стоит", r.stdout)
        r = self.run_py("autostart", "--dry-run")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(self.plist.exists())
        self.assertIn("com.shipofone.daemon.plist", r.stdout)
        r = self.run_py("autostart")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        first = self.plist.read_bytes()
        data = plistlib.loads(first)
        self.assertEqual(data["ProgramArguments"][1], str(ORCH / "daemon.py"))
        self.assertEqual(data["WorkingDirectory"], str(self.co))
        self.assertEqual(data["EnvironmentVariables"]["PATH"], self.env["PATH"])       # claude виден службе
        self.assertTrue((self.co / "orchestrator").is_dir())
        # повтор ничего не меняет
        self.assertEqual(self.run_py("autostart").returncode, 0)
        self.assertEqual(self.plist.read_bytes(), first)
        self.assertEqual(self.run_py("autostart", "--check").returncode, 0)
        # файл правили руками — --check говорит, что он не такой
        data["KeepAlive"] = False
        self.plist.write_bytes(plistlib.dumps(data))
        r = self.run_py("autostart", "--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("не такой", r.stdout)
        # --remove: dry-run не трогает, затем снимает; повтор не падает
        self.assertEqual(self.run_py("autostart", "--remove", "--dry-run").returncode, 0)
        self.assertTrue(self.plist.exists())
        self.assertEqual(self.run_py("autostart", "--remove").returncode, 0)
        self.assertFalse(self.plist.exists())
        self.assertEqual(self.run_py("autostart", "--remove").returncode, 0)

    def test_doctor_finds_what_autostart_installs(self):
        def autostart_status():
            r = self.run_py("doctor", "--quick", "--json")
            return {c["id"]: c for c in json.loads(r.stdout)["checks"]}["daemon.autostart"]["status"]
        self.assertEqual(autostart_status(), "warn")
        self.assertEqual(self.run_py("autostart").returncode, 0)
        self.assertEqual(autostart_status(), "ok")
        self.assertEqual(self.run_py("autostart", "--remove").returncode, 0)
        self.assertEqual(autostart_status(), "warn")

    def test_pult_without_swiftbar_explains_and_does_not_fail(self):
        for args in ((), ("--dry-run",)):
            r = self.run_py("pult", *args)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("brew install --cask swiftbar", r.stdout)
            self.assertIn("ПРОПУЩЕНО", r.stdout)
        self.assertFalse((self.home / ".company-tray").exists())
        self.assertEqual(self.run_py("pult", "--check").returncode, 1)
        self.assertEqual(self.run_py("pult", "--remove").returncode, 0)

    def test_pult_with_swiftbar_writes_working_plugin_and_removes_it(self):
        self.swiftbar.mkdir()
        self.assertEqual(self.run_py("pult", "--dry-run").returncode, 0)
        self.assertFalse((self.home / ".company-tray").exists())
        r = self.run_py("pult")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        plugin = self.home / ".company-tray" / "plugins" / "company-daemon.10s.sh"
        self.assertTrue(plugin.is_file())
        self.assertIn("trayinfo.py", plugin.read_text(encoding="utf-8"))
        self.assertEqual(self.run_py("pult", "--check").returncode, 0)
        before = plugin.read_text(encoding="utf-8")
        self.assertEqual(self.run_py("pult").returncode, 0)
        self.assertEqual(plugin.read_text(encoding="utf-8"), before)
        # плагин на новой компании (без шины) отвечает: SwiftBar берёт его вывод
        p = subprocess.run(["bash", str(plugin)], env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(p.stdout.strip(), "плагин ничего не вывел")
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        j = self.run_py("tray/trayinfo.py", "--json")
        self.assertEqual(j.returncode, 0, j.stderr)
        self.assertIn("local", json.loads(j.stdout))
        self.assertEqual(self.run_py("pult", "--remove").returncode, 0)
        self.assertFalse(plugin.exists())
        self.assertEqual(self.run_py("pult", "--check").returncode, 1)
        self.assertEqual(self.run_py("pult", "--remove").returncode, 0)

    def test_director_hook_goes_into_company_folder_and_comes_out(self):
        settings = self.co / ".claude" / "settings.local.json"
        self.assertEqual(self.run_py("install-director-hook", "--check").stdout.count("нет"), 2)
        r = self.run_py("install-director-hook")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("поставлен", r.stdout)
        data = json.loads(settings.read_text(encoding="utf-8"))
        for ev in ("SessionStart", "UserPromptSubmit"):
            self.assertIn("pm-inbox-hook", json.dumps(data["hooks"][ev]))
        self.assertFalse((self.home / ".claude").exists())                    # ~/.claude не тронут
        self.assertIn("уже стоит", self.run_py("install-director-hook").stdout)
        self.assertIn("стоит", self.run_py("install-director-hook", "--check").stdout)
        # файл машины не попадает в git компании
        ign = subprocess.run(["git", "check-ignore", ".claude/settings.local.json"], cwd=self.co, capture_output=True)
        self.assertEqual(ign.returncode, 0)
        self.assertIn("убран", self.run_py("install-director-hook", "--remove").stdout)
        self.assertNotIn("pm-inbox-hook", settings.read_text(encoding="utf-8"))

    def test_ctl_without_service_behaves_as_before(self):
        src = (ORCH / "ctl").read_text(encoding="utf-8")
        self.assertIn("com.shipofone.daemon", src)
        self.assertIn('[ -f "$PLIST" ]', src)                                  # без файла службы launchd не трогается


if __name__ == "__main__":
    unittest.main()
