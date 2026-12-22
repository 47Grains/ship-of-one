"""Переводы, задача 2Б: Пульт (Mac и Windows), ctl, хуки, установщики и остальные команды на en и ru.

Запуск: python3 -m unittest tests.test_i18n_tray
"""
import json
import os
import re
import shutil
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* — до импорта фреймворка

ROOT = Path(__file__).resolve().parent.parent
ORCH = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH))
import i18n  # noqa: E402

CYR = re.compile("[Ѐ-ӿ]")


def find_bash():
    """bash для скриптов без расширения. На Windows System32\\bash.exe — это WSL, он не видит C:/…, поэтому
    нужен Git Bash; нет его — None, и тесты на bash пропускаются с причиной."""
    if os.name != "nt":
        return shutil.which("bash")
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for base in filter(None, roots):
        for sub in ("Git/usr/bin/bash.exe", "Git/bin/bash.exe", "Programs/Git/usr/bin/bash.exe", "Programs/Git/bin/bash.exe"):
            p = Path(base) / sub
            if p.is_file():
                return str(p)
    git = shutil.which("git")                          # …\Git\cmd\git.exe → …\Git\usr\bin\bash.exe
    if git:
        top = Path(git).resolve().parent.parent
        for sub in ("usr/bin/bash.exe", "bin/bash.exe"):
            if (top / sub).is_file():
                return str(top / sub)
    found = shutil.which("bash")
    if found and "system32" not in found.lower().replace("/", "\\"):
        return found
    return None


BASH = find_bash()
NEED_BASH = unittest.skipUnless(BASH, "нужен bash (на Windows — Git Bash; System32\\bash.exe это WSL и не подходит)")
MAC_ONLY_CTL = unittest.skipIf(os.name == "nt", "ctl только для Mac")


def run(script, *args, lang=None, extra=None, cwd=None, stdin=""):
    env = dict(os.environ)
    env.pop("ORCH_LANG", None)
    if lang:
        env["ORCH_LANG"] = lang
    env.update(extra or {})
    exe = ORCH / script
    cmd = [sys.executable, str(exe), *args]
    if exe.suffix != ".py":
        first = exe.read_text(encoding="utf-8").split("\n", 1)[0]
        if "python" not in first:                      # скрипт на bash: на Windows он не запускается напрямую (WinError 193)
            cmd = [BASH or "bash", exe.as_posix(), *args]
    return subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=cwd, input=stdin)


def placeholders(value):
    forms = value if isinstance(value, list) else [value]
    return {n for f in forms for _, n, _, _ in string.Formatter().parse(f) if n}


# ---------- подсказка значка Windows: зеркало Get-TipText из tray.ps1 ----------

def short(s, n=63):
    return s if len(s) <= n else s[:n - 1] + "…"


def tip_text(lang, running, busy, unread, manual, alive):
    """Те же шаги, что у Get-TipText в tray/windows/tray.ps1 (там — тот же порядок и те же ключи)."""
    t = lambda key, **kw: i18n.tl(lang, key, **kw)
    badge_n = unread + manual
    tail = t("tray.tip.windows", n=busy) if busy > 0 else ""
    badge = t("tray.tip.badge", n=badge_n, unread=unread, manual=manual) if badge_n > 0 else ""
    if not alive:
        s = t("tray.tip.stopped")
        if badge:
            s += "; " + badge
        return short(s + tail)
    head = t("tray.tip.prefix") + " " + (badge + "; " if badge else "")
    run_text = t("tray.tip.running", n=running) if running > 0 else None
    s = head + (run_text or t("tray.tip.alive")) + tail
    if len(s) > 63:
        s = head + (run_text or t("tray.tip.alive_short")) + tail
    return short(s)


class TrayTip(unittest.TestCase):
    CASES = [(r, b, u, m, a) for r in (0, 3, 99) for b in (0, 9) for u in (0, 7, 60) for m in (0, 39) for a in (True, False)]

    def setUp(self):
        i18n.reload()

    def tearDown(self):
        i18n.reload()

    def check_lang(self, lang):
        for r, b, u, m, alive in self.CASES:
            tip = tip_text(lang, r, b, u, m, alive)
            self.assertLessEqual(len(tip), 63, f"{lang}: {tip!r}")
            if not alive:
                stopped = i18n.tl(lang, "tray.tip.stopped")
                self.assertTrue(tip.startswith(stopped[:62]), f"{lang}: остановленный демон первым: {tip!r}")

    def test_tip_fits_in_63_signs_ru_en_uk(self):
        self.check_lang("ru")
        self.check_lang("en")
        self.check_lang("uk")
        self.assertEqual(tip_text("uk", 3, 0, 0, 0, True), "Пульт: виконується 3")
        self.assertEqual(tip_text("uk", 0, 0, 0, 0, False), "демон ЗУПИНЕНО")

    def test_tip_fits_with_very_long_words(self):
        """Длинные слова в подсказке (немецкая или украинская длина): итог всё равно не длиннее 63 знаков."""
        word = "дуже-довге-слово-"
        i18n.catalog("uk")
        i18n._catalogs["uk"] = dict(i18n._catalogs["uk"], **{
            "tray.tip.prefix": word + "Пульт:", "tray.tip.stopped": word + "зупинено",
            "tray.tip.badge": word + "{n} = {unread} + {manual}", "tray.tip.windows": "; " + word + "{n}",
            "tray.tip.running": word + "{n}", "tray.tip.alive": word + "працює", "tray.tip.alive_short": word + "ok"})
        self.check_lang("uk")
        self.assertTrue(tip_text("uk", 99, 9, 60, 39, True).endswith("…"))      # обрезано, а не переполнено

    def test_short_tip_is_not_cut(self):
        self.assertEqual(tip_text("ru", 3, 0, 0, 0, True), "Пульт: выполняет 3")
        self.assertEqual(tip_text("en", 0, 0, 0, 0, True), "Pult: daemon up")
        self.assertEqual(tip_text("ru", 0, 0, 0, 0, False), "демон ОСТАНОВЛЕН")

    def test_ps1_uses_the_same_tip_keys(self):
        src = (ORCH / "tray" / "windows" / "tray.ps1").read_text(encoding="utf-8-sig")
        body = src[src.index("function Get-TipText"):src.index("function Update-Icon")]
        for key in ("tray.tip.windows", "tray.tip.badge", "tray.tip.stopped", "tray.tip.prefix", "tray.tip.running",
                    "tray.tip.alive", "tray.tip.alive_short"):
            self.assertIn(f'"{key}"', body)
        self.assertIn("Short $t 63", body)


# ---------- PowerShell разбором: ключи, подстановки, баланс скобок ----------

class PowerShellStatic(unittest.TestCase):
    FILES = ("tray/windows/tray.ps1", "tray/windows/install-tray.ps1", "windows/install.ps1", "i18n.ps1")

    def setUp(self):
        self.ru = json.loads((ORCH / "locales" / "ru.json").read_text(encoding="utf-8"))

    def test_t_calls_have_real_keys_and_matching_substitutions(self):
        for f in self.FILES:
            code = re.sub(r"(?m)^\s*#.*$", "", (ORCH / f).read_text(encoding="utf-8-sig"))
            for m in re.finditer(r'\bT\s+"([a-z0-9_.]+)"(\s+@\{([^}]*)\})?', code):
                key, args = m.group(1), m.group(3) or ""
                self.assertIn(key, self.ru, f"{f}: нет ключа {key}")
                self.assertEqual(set(re.findall(r"(\w+)\s*=", args)), placeholders(self.ru[key]), f"{f}: {key}")

    def test_no_cyrillic_in_ps1_code(self):
        for f in self.FILES:
            for n, line in enumerate((ORCH / f).read_text(encoding="utf-8-sig").splitlines(), 1):
                code = re.sub(r"(^|\s)#.*$", "", line)
                self.assertFalse(CYR.search(code), f"{f}:{n}: {line.strip()[:80]}")

    def test_brackets_are_balanced(self):
        for f in self.FILES:
            code = re.sub(r"(?m)^\s*#.*$", "", (ORCH / f).read_text(encoding="utf-8-sig"))
            code = re.sub(r'"(?:[^"`]|`.)*"|\'[^\']*\'', '""', code, flags=re.S)
            for o, c in ("()", "{}", "[]"):
                self.assertEqual(code.count(o), code.count(c), f"{f}: {o}{c}")

    def test_ps1_files_keep_their_bom(self):
        """Windows PowerShell 5.1 читает файл без BOM как ANSI: файлы со значками (эмодзи) должны быть с BOM."""
        for f in self.FILES:
            self.assertTrue((ORCH / f).read_bytes().startswith(b"\xef\xbb\xbf"), f)

    def test_tray_reads_language_from_trayinfo(self):
        src = (ORCH / "tray" / "windows" / "tray.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("Set-Lang ([string]$s.lang)", src)
        self.assertIn('i18n.ps1', src)


# ---------- bash: ключи и синтаксис ----------

class ShellStatic(unittest.TestCase):
    FILES = ("ctl", "hooks/install.sh", "tray/mac/action.sh", "tray/mac/install.sh")

    @NEED_BASH
    def test_syntax(self):
        for f in self.FILES:
            r = subprocess.run([BASH, "-n", (ORCH / f).as_posix()], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, f"{f}: {r.stderr}")

    def test_t_calls_have_real_keys(self):
        ru = json.loads((ORCH / "locales" / "ru.json").read_text(encoding="utf-8"))
        for f in self.FILES:
            text = (ORCH / f).read_text(encoding="utf-8")
            for m in re.finditer(r"\bT ([a-z0-9_]+(?:\.[a-z0-9_]+)+)((?: [a-z]+=\"?\$[^ )]*\"?)*)", text):
                key = m.group(1)
                self.assertIn(key, ru, f"{f}: нет ключа {key}")
                given = set(re.findall(r"([a-z]+)=", m.group(2)))
                self.assertEqual(given, placeholders(ru[key]), f"{f}: {key}")


# ---------- i18n.py get: короткий вызов для bash ----------

class GetCommand(unittest.TestCase):
    def test_get_returns_text_with_substitutions(self):
        self.assertEqual(run("i18n.py", "get", "tray.confirm.text", "n=3").stdout.strip(),
                         "Сейчас работают агенты: 3. Их работа оборвётся.")
        self.assertEqual(run("i18n.py", "get", "tray.confirm.text", "n=3", lang="en").stdout.strip(),
                         "Agents are running right now: 3. Their work will be interrupted.")

    def test_get_braces_and_unknown_key(self):
        self.assertIn("{start|stop|status|logs [N]|check|?}", run("i18n.py", "get", "ctl.usage").stdout)
        self.assertEqual(run("i18n.py", "get", "no.such.key").stdout.strip(), "no.such.key")

    def test_without_arguments_prints_the_language(self):
        self.assertEqual(run("i18n.py", lang="en").stdout.strip(), "en")
        self.assertEqual(run("i18n.py").stdout.strip(), "ru")


# ---------- команды на en и ru ----------

class Commands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.t = Path(cls._tmp.name).resolve()
        cls.co = cls.t / "company"
        r = run("init", str(cls.co), "--no-git", "--lang", "en")
        assert r.returncode == 0, r.stdout + r.stderr
        cls.env = {"ORCH_COMPANY": str(cls.co), "ORCH_BUS": str(cls.t / "bus"), "ORCH_MACHINE": "mac",
                   "ORCH_SERVICE_CALLS": "off"}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        try:
            from company import CONFIG
            CONFIG.unlink()
        except OSError:
            pass

    def r(self, script, *args, lang=None, **kw):
        return run(script, *args, lang=lang, extra=self.env, **kw)

    @MAC_ONLY_CTL
    def test_ctl_help_both_languages(self):
        en = self.r("ctl", "help", lang="en").stdout
        ru = self.r("ctl", "help", lang="ru").stdout
        self.assertIn("Command          What it does", en)
        self.assertIn("/daemon start    start in the background", en)
        self.assertEqual(ru.splitlines()[0], "Команда          Что делает")
        self.assertIn("/daemon check    холостой проход, ничего не трогая", ru)
        self.assertFalse(CYR.search(en))

    @MAC_ONLY_CTL
    def test_ctl_usage(self):
        r = self.r("ctl", "bogus", lang="en")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Usage: orchestrator/ctl {start|stop|status|logs [N]|check|?}", r.stderr)
        self.assertIn("Использование: orchestrator/ctl", self.r("ctl", "bogus", lang="ru").stderr)

    @MAC_ONLY_CTL
    def test_ctl_logs_without_log(self):
        self.assertIn("There is no log.", self.r("ctl", "logs", lang="en").stdout)
        self.assertIn("Журнала нет.", self.r("ctl", "logs", lang="ru").stdout)

    def test_pult_and_autostart_dry_run(self):
        for lang, word in (("ru", "было бы"), ("en", "would")):
            p = self.r("pult", "--platform", "windows", "--dry-run", lang=lang).stdout
            self.assertIn(word, p)
            a = self.r("autostart", "--platform", "windows", "--dry-run", lang=lang).stdout
            self.assertIn("[--dry-run]", a)
        self.assertEqual(CYR.search(self.r("autostart", "--platform", "mac", "--dry-run", lang="en").stdout), None)
        self.assertIn("launchd service:", self.r("autostart", "--platform", "mac", "--dry-run", lang="en").stdout)
        self.assertIn("служба launchd:", self.r("autostart", "--platform", "mac", "--dry-run", lang="ru").stdout)

    def test_pult_without_swiftbar(self):
        e = dict(self.env, ORCH_SWIFTBAR_APP=str(self.t / "none"))
        en = run("pult", "--platform", "mac", lang="en", extra=e).stdout
        ru = run("pult", "--platform", "mac", lang="ru", extra=e).stdout
        self.assertIn("SKIPPED: the Pult is not installed", en)
        self.assertIn("ПРОПУЩЕНО: Пульт не поставлен", ru)

    def test_pult_and_autostart_in_ukrainian_without_russian_letters(self):
        e = dict(self.env, ORCH_SWIFTBAR_APP=str(self.t / "none"))
        out = [run("pult", "--platform", "mac", lang="uk", extra=e).stdout,
               self.r("pult", "-h", lang="uk").stdout,
               self.r("pult", "--platform", "windows", "--dry-run", lang="uk").stdout,
               self.r("autostart", "--platform", "mac", "--dry-run", lang="uk").stdout,
               self.r("autostart", "--platform", "windows", "--dry-run", lang="uk").stdout]
        self.assertIn("ПРОПУЩЕНО: Пульт не встановлено", out[0])
        self.assertIn("зняти Пульт", out[1])
        self.assertIn("служба launchd:", out[3])
        for text in out:
            self.assertNotRegex(text, "[ыэъёЫЭЪЁ]")

    def test_pult_help_translated(self):
        self.assertIn("remove the Pult", self.r("pult", "-h", lang="en").stdout)
        self.assertIn("снять Пульт", self.r("pult", "-h", lang="ru").stdout)

    def test_hook_installers_match_the_diagnostics_patterns(self):
        """doctor разбирает вывод install-director-hook --check регулярными выражениями diag.match.* — на любом языке."""
        for lang in ("ru", "en", "uk"):
            i18n.set_lang(lang)
            i18n.reload()
            out = self.r("install-director-hook", "--check", lang=lang).stdout.strip()
            i18n.set_lang(None)
            line = out.splitlines()[0]
            self.assertRegex(line, i18n.tl(lang, "diag.match.hook_state"))
            self.assertRegex(line, i18n.tl(lang, "diag.match.hook_lacking"))
            self.assertNotRegex(line, i18n.tl(lang, "diag.match.hook_skip"))

    def test_busy_hook_check(self):
        self.assertIn("UserPromptSubmit: missing", self.r("install-busy-hook", "--check", lang="en").stdout)
        self.assertIn("UserPromptSubmit: нет", self.r("install-busy-hook", "--check", lang="ru").stdout)

    def test_ntfy_usage_and_texts(self):
        en = self.r("ntfy.py", "help", lang="en")
        ru = self.r("ntfy.py", "help", lang="ru")
        self.assertEqual(en.returncode, 2)
        self.assertIn("instant bus exchange", en.stdout)
        self.assertIn("мгновенный обмен шиной", ru.stdout)
        self.assertIn("no settings", self.r("ntfy.py", "export", lang="en").stderr)
        self.assertIn("настроек нет", self.r("ntfy.py", "export", lang="ru").stderr)

    def test_restore_usage(self):
        self.assertIn("Restoring the company", self.r("restore", lang="en").stderr)
        self.assertIn("Восстановление компании", self.r("restore", lang="ru").stderr)

    def test_security_review_usage_and_errors(self):
        self.assertIn("A task for the security agent", self.r("security-review", lang="en").stderr)
        self.assertIn("Задача агенту-безопаснику", self.r("security-review", lang="ru").stderr)
        self.assertIn("not a git repository", self.r("security-review", str(self.t), lang="en").stderr)
        self.assertIn("не git-репозиторий", self.r("security-review", str(self.t), lang="ru").stderr)

    def test_check_separation_messages(self):
        (self.co / "sho1" / "denylist.txt").unlink(missing_ok=True)
        en = self.r("check-separation", lang="en")
        ru = self.r("check-separation", lang="ru")
        self.assertEqual((en.returncode, ru.returncode), (1, 1))
        # у учебной компании списка слов нет: сообщение содержит фразу, по которой doctor узнаёт этот случай
        self.assertRegex(en.stderr, i18n.tl("en", "diag.match.no_wordlist"))
        self.assertRegex(ru.stderr, i18n.tl("ru", "diag.match.no_wordlist"))

    def test_sandbox_probe_unknown_agent(self):
        self.assertIn("no agent nosuch", self.r("sandbox-probe", "nosuch", lang="en").stderr)
        self.assertIn("нет агента nosuch", self.r("sandbox-probe", "nosuch", lang="ru").stderr)

    @NEED_BASH
    def test_hooks_install_sh_skips_non_git(self):
        plain = self.t / "plain"
        plain.mkdir(exist_ok=True)
        self.assertIn(f"skipped (not git): {plain}", self.r("hooks/install.sh", str(plain), lang="en").stdout)
        self.assertIn(f"пропуск (не git): {plain}", self.r("hooks/install.sh", str(plain), lang="ru").stdout)

    def test_structure_matrix_page_in_english(self):
        page = self.co / "company" / "structure.html"
        page.parent.mkdir(exist_ok=True)
        page.write_text("<!--zones-->x<!--/zones--><h2>Rights: agent × repository</h2><table>x</table>", encoding="utf-8")
        r = self.r("structure-matrix", lang="en")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("matrix: 3 agents × 3 repositories", r.stdout)
        html = page.read_text(encoding="utf-8")
        self.assertIn("edits its own repository", html)
        self.assertIn("<th>Area of responsibility</th>", html)

    def test_trayinfo_swiftbar_in_english_has_no_russian(self):
        out = self.r("tray/trayinfo.py", "--swiftbar", lang="en").stdout
        self.assertIn("Pult — Mac", out)
        self.assertIn("Daemon Mac: STOPPED", out)
        self.assertIn("Start ", out)
        self.assertIn("Write a message…", out)
        self.assertIn("Recent tasks", out)
        self.assertFalse(CYR.search(out), CYR.search(out) and out)

    def test_trayinfo_swiftbar_in_russian_keeps_old_text(self):
        out = self.r("tray/trayinfo.py", "--swiftbar", lang="ru").stdout
        for line in ("Пульт — Mac | color=gray size=11", "Демон Mac: ОСТАНОВЛЕН | color=red", "💬 В окнах, без демона: никто | color=gray",
                     "Окна — щелчок выводит окно VS Code поверх всех: | color=gray size=11", "Другие агенты",
                     "Журнал (последние строки)", "Последние задачи", "Обновить | refresh=true"):
            self.assertIn(line, out.splitlines())

    def test_trayinfo_json_carries_the_language(self):
        for lang in ("ru", "en"):
            data = json.loads(self.r("tray/trayinfo.py", "--json", lang=lang).stdout)
            self.assertEqual(data["lang"], lang)
        data = json.loads(run("tray/trayinfo.py", "--json", extra=self.env).stdout)         # ORCH_LANG нет — язык компании
        self.assertEqual(data["lang"], "en")


# ---------- хук pre-push: безопасность важнее текста ----------

class PrePushHook(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = Path(self._tmp.name).resolve()
        self.repo = self.t / "repo"
        self.repo.mkdir()
        g = lambda *a: subprocess.run(["git", *a], cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
        g("init", "-q")
        g("config", "user.email", "a@b.c")
        g("config", "user.name", "n")
        (self.repo / ".env").write_text("X=1\n", encoding="utf-8")
        g("add", "-A")
        g("commit", "-qm", "c")
        self.stdin = f"refs/heads/main {g('rev-parse', 'HEAD')} refs/heads/main {'0' * 40}\n"

    def tearDown(self):
        self._tmp.cleanup()

    def hook(self, script, lang=None):
        env = dict(os.environ)
        env.pop("ORCH_LANG", None)
        if lang:
            env["ORCH_LANG"] = lang
        env["ORCH_COMPANY"] = str(self.t / "none")
        return subprocess.run([sys.executable, str(script)], cwd=self.repo, env=env, input=self.stdin,
                              capture_output=True, text=True, encoding="utf-8")

    def test_messages_in_both_languages(self):
        ru = self.hook(ORCH / "hooks" / "pre_push.py")
        en = self.hook(ORCH / "hooks" / "pre_push.py", "en")
        self.assertEqual((ru.returncode, en.returncode), (1, 1))
        self.assertIn("запрещённый путь: .env — файл окружения .env", ru.stderr)
        self.assertIn("Пуш остановлен проверкой безопасности (repo):", ru.stderr)
        self.assertIn("forbidden path: .env — environment file .env", en.stderr)
        self.assertIn("The push was stopped by the security check (repo):", en.stderr)
        self.assertNotRegex(en.stderr, CYR)

    def test_blocks_even_when_the_catalog_cannot_be_loaded(self):
        """Копия хука без i18n.py и каталогов рядом: текст — ключи, но пуш блокируется."""
        lone = self.t / "lone" / "hooks"
        lone.mkdir(parents=True)
        (lone / "pre_push.py").write_text((ORCH / "hooks" / "pre_push.py").read_text(encoding="utf-8"), encoding="utf-8")
        r = self.hook(lone / "pre_push.py")
        self.assertEqual(r.returncode, 1)
        self.assertIn("push.err.forbidden", r.stderr)
        self.assertIn(".env", r.stderr)

    def test_blocks_when_the_catalog_is_broken(self):
        broken = self.t / "broken"
        (broken / "hooks").mkdir(parents=True)
        (broken / "locales").mkdir()
        for name in ("pre_push.py",):
            (broken / "hooks" / name).write_text((ORCH / "hooks" / name).read_text(encoding="utf-8"), encoding="utf-8")
        for name in ("i18n.py", "company.py"):
            (broken / name).write_text((ORCH / name).read_text(encoding="utf-8"), encoding="utf-8")
        for lang in ("ru", "en", "uk"):
            (broken / "locales" / f"{lang}.json").write_text("{not json", encoding="utf-8")
        r = self.hook(broken / "hooks" / "pre_push.py")
        self.assertEqual(r.returncode, 1)
        self.assertIn("push.err.forbidden", r.stderr)


class DoctorWindowsHints(unittest.TestCase):
    """На Windows doctor не советует orchestrator/ctl (он только для Mac); на Mac тексты прежние."""
    KEYS = ("diag.store.db.corrupt_action", "diag.store.stuck.action", "diag.daemon.running.no_status_action",
            "diag.daemon.running.stale_action", "diag.daemon.log.errors_action", "diag.bus.exchange.old_action")

    def test_win_variants_exist_without_ctl(self):
        for lang in ("ru", "en"):
            for key in self.KEYS:
                win = i18n.tl(lang, key + "_win", ctl="CTL", log="LOG")
                self.assertNotIn("orchestrator/ctl", win, f"{lang} {key}_win")
                self.assertNotIn("Stop-ScheduledTask", win, f"{lang} {key}_win")
                self.assertNotIn("orchestrator\\daemon.log", win, f"{lang} {key}_win")    # путь к журналу — полный
                self.assertIn("orchestrator/ctl", i18n.tl(lang, key), f"{lang} {key}")
        for lang in ("ru", "en"):
            for key in ("backups.err.daemon_running", "init.next", "restore.next"):
                win = i18n.tl(lang, key + "_win", ctl="CTL", fw="FW", target="T")
                self.assertNotIn("orchestrator/ctl", win, f"{lang} {key}_win")
                self.assertIn("CTL", win) if key != "restore.next" else self.assertIn("CTL start", win)

    def test_act_picks_by_platform(self):
        import diagnose
        from pathlib import Path
        class Ctx:
            windows = True
            root = Path("co")
        k, kw = "diag.daemon.log.errors_action", "diag.daemon.log.errors_action_win"
        import daemonctl
        self.assertEqual(diagnose.act(Ctx, k, kw),
                         i18n.t(kw, ctl=daemonctl.command(), log=str(Ctx.root / "orchestrator" / "daemon.log")))
        Ctx.windows = False
        self.assertEqual(diagnose.act(Ctx, k, kw), i18n.t(k))


if __name__ == "__main__":
    unittest.main()
