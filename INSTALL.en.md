[Русский](INSTALL.md) · English · [Українська](INSTALL.uk.md)

# INSTALL.md — installing Ship of One (instructions for Claude Code)

Pick the file in the human’s language: this one is English; in Russian: [INSTALL.md](INSTALL.md) /
in Ukrainian: [INSTALL.uk.md](INSTALL.uk.md). Commands, flags, labels and the order of steps are the same in all three versions.

This file is read by **Claude Code**, not by a human. The human gave a link to the repository and asked you to “install it”. Your job is to
install Ship of One on **one machine** and, at the end, show a self-diagnosis with no errors. Everything the installation does is
a framework command from this file; do not invent anything else.

Follow the steps **strictly in order**, for your system (the “Mac” or “Windows” section). After each step, check the result as
described; if it did not work, do what “If it fails” says rather than working around it. If you stop, tell the human in plain
words what did not work and what you need from them.

Labels used in the commands:

| Label | What to substitute |
|---|---|
| `<FW>` | the folder this repository is cloned into (it already exists: you are reading this file from it) |
| `<COMPANY>` | the company folder (the answer to question 1) |
| `<NAME>` | the company name (by default, the name of the company folder) |
| `<CLOUD>` | the cloud folder for the offsite copy of the database (the answer to question 2) |
| `<LANG>` | the company language: `ru`, `en` or `uk` (the answer to question 4; `ru` by default) |

## Rules

**Do not do without asking:** change `~/.claude` and Claude Code settings; install programs (brew, winget, SwiftBar, gitleaks…);
touch existing projects and the human’s folders; run `git push`. The director window hook (step 6) is a Claude
Code setting in the company folder, so only with consent. None of the commands below writes anything outside the company folder, the practice
repositories next to it, the framework’s machine settings file and — if the human agreed — the autostart service and the Pult.

**Not needed at all** (do not offer or set up): a bus between machines, a second machine, a task tracker, Linear, ntfy.
The company runs on one machine.

**Must already be in place:** Python 3.11+, git, Claude Code signed in (`claude` responds, the human is logged in to
their account). Nice to have: gitleaks (checks for secrets before `git push`) and, on a Mac, SwiftBar (the Pult icon).
The installation goes through without the nice-to-haves — the self-diagnosis will show a warning.

## Questions for the human (ask them all at once, ask nothing else)

1. **Company folder.** Suggest a default: Mac — `~/ShipOfOne/company`, Windows — `%USERPROFILE%\ShipOfOne\company`.
   Next to it (in `~/ShipOfOne`) three small practice repositories will appear. The folder must be new or empty.
2. **Offsite copy of the task database** — a copy outside this computer, so that losing the machine does not lose the queue. Find the cloud
   folders that already exist (Mac: `~/Library/CloudStorage/*`, `~/Library/Mobile Documents/com~apple~CloudDocs`, `~/Dropbox`;
   Windows: `%USERPROFILE%\OneDrive*`, `%USERPROFILE%\Google Drive`, `%USERPROFILE%\Dropbox`), offer them by number
   or “skip”. `<CLOUD>` is the chosen folder + `/company-backups`.
3. **Autostart and the Pult.** Ask separately: (a) start the daemon by itself at login and bring it back up if it dies
   (recommended); (b) install the Pult — an icon by the clock that shows the daemon and the tasks; (c) turn on, in the director window
   (Claude Code opened in the company folder), watching of the Pult — this adds two hooks to `<COMPANY>/.claude/settings.local.json`:
   the director window itself then shows the Pult’s messages and task closings (a machine file, it does not go into git,
   other people’s settings are not touched, a `.bak-<time>` copy is made before writing). Each question is “yes” or “no”.
4. **Language.** The language of the framework’s messages and help in this company: Russian (`ru`, the default), English
   (`en`) or Ukrainian (`uk`). The answer is `<LANG>`: it sets the language of the framework’s help and messages, the director and
   the company’s practice agents.

## Mac

### Step M1. Environment

```bash
python3 --version
git --version
claude --version
python3 <FW>/orchestrator/init --help
```

Check: `python3` is 3.11 or higher, `git` and `claude` answer with a version. The last command prints help — so the framework itself starts.
If it fails: no Python 3.11+ — offer the human `brew install python@3.13` (ask first); no git — `xcode-select --install`
(ask first); `claude` not found or not signed in — tell the human that Claude Code must be installed and signed in (`claude`), and
stop: the agents do not work without it. Do not install gitleaks or SwiftBar until the human agrees.

### Step M2. Create the company

```bash
python3 <FW>/orchestrator/init <COMPANY> --name "<NAME>" --lang <LANG>
python3 <FW>/orchestrator/agent check
```

What `init` does: the company folder with the director (`CLAUDE.md`), settings, three practice agents (`dev`, `docs`,
`qa`), three practice repositories next to it, a trial task `practice-01` for `dev`, and a record of “where the company is” in the machine
settings file (`~/.config/company-daemon/company.json`). Repeating it is safe: existing files are not overwritten.
Check: `init` finished with code 0, and so did `agent check`.
If it fails: “folder is not empty” / “foreign company” — ask the human for another folder, delete nothing; “git is not
installed” — step M1; the machine settings file already names another company (init will say so) — do not change it, tell the human.

### Step M3. Offsite copy of the database (if the human chose a folder)

```bash
python3 <FW>/orchestrator/tasks config offsite "<CLOUD>"
```

Check: the command prints the folder; later, in the self-diagnosis, “Offsite copy” will become “ok” after the first copy (the daemon
makes it by itself). If the human declined — skip the step; the self-diagnosis will keep the warning “folder not set”.
If it fails: the folder does not exist or is not writable — ask for another folder or skip.

### Step M4. Daemon autostart (if the human agreed)

```bash
python3 <FW>/orchestrator/autostart
python3 <FW>/orchestrator/autostart --check
```

What it does: the service file `~/Library/LaunchAgents/com.shipofone.daemon.plist` (start at login, restart on a crash,
log `<COMPANY>/orchestrator/launchd.log`, PATH as in your window so the daemon can see `claude`) and starts the daemon right away.
Check: `--check` prints “autostart: installed … loaded in launchd”.
If it fails: `launchctl bootstrap failed` — the file is already written, run `orchestrator/ctl start` (the step below) and tell the
human that autostart will turn on after the next login. To remove: `python3 <FW>/orchestrator/autostart --remove`.

If the human declined autostart — just start the daemon for now (after a reboot it has to be started the same way):

```bash no-test
<FW>/orchestrator/ctl start
```

### Step M5. The Pult (if the human agreed)

```bash
python3 <FW>/orchestrator/pult
python3 <FW>/orchestrator/pult --check
```

If SwiftBar is missing, the command itself writes “SKIPPED” and what to do (`brew install --cask swiftbar` — offer it to the
human and install only with consent, then repeat `pult`); the exit code is 0, the installation is not interrupted. After installation
the icon appears on the right of the menu bar; for SwiftBar to start at login: its menu → Preferences → Launch at login
(tell the human). To remove: `python3 <FW>/orchestrator/pult --remove`.

### Step M6. Director window hook (only if the human agreed)

```bash
python3 <FW>/orchestrator/install-director-hook
python3 <FW>/orchestrator/install-director-hook --check
```

Check: `--check` prints a line about SessionStart and UserPromptSubmit saying each is installed (the script prints it in the company’s language; in Russian — “director: SessionStart стоит, UserPromptSubmit стоит”). To remove:
`python3 <FW>/orchestrator/install-director-hook --remove`.

### Step M7. Self-diagnosis and safe fixes

```bash
python3 <FW>/orchestrator/doctor --fix
python3 <FW>/orchestrator/doctor --json
```

`--fix` creates the missing working folders and the first copy of the database; it deletes nothing and changes no settings. Check: in
`doctor --json` the field `summary.errors` is 0. Warnings (`warnings`) are acceptable if they are about optional things
(gitleaks, offsite copy, the Pult) — list them to the human.
If `errors` is more than 0: read the `checks` with status `error`, each has an `action` field — do it if it is
safe and covered by this file; otherwise explain to the human. The daemon is not running (`daemon.running`) — step M4 or `ctl start`,
wait 10–20 seconds and repeat `doctor --json`.

### Step M8. Summary for the human

Say in plain words, without lists of commands: the company is created (where), the daemon is running (and comes up by itself / has to be started
by hand), which optional things are installed, which warnings remain and how to remove them. Then explain the two next
steps — see the section “What next” below.

## Windows

Commands are for PowerShell, as a regular user (not an administrator). If running scripts is forbidden, run the
`python` commands as they are: PowerShell policy does not block Python scripts.

### Step W1. Environment

```powershell
python --version
git --version
claude --version
python <FW>\orchestrator\init --help
```

Check: `python` is 3.11 or higher (`python3` on Windows is a Store stub, do not use it), `git` and `claude`
answer with a version. The last command prints help — so the framework starts.
If it fails: no Python — `winget install Python.Python.3.13` (ask the human; then open a new PowerShell window);
no git — `winget install Git.Git` (ask first); `claude` not found or not signed in — tell the human to install Claude Code and
sign in, and stop. Gitleaks (`winget install Gitleaks.Gitleaks`) and the rest — only with consent.

### Step W2. Create the company

```powershell
python <FW>\orchestrator\init <COMPANY> --name "<NAME>" --lang <LANG>
python <FW>\orchestrator\agent check
```

What it does and what to check — as in step M2; the machine settings file here is `%APPDATA%\company-daemon\company.json`.
If it fails: as in step M2.

### Step W3. Offsite copy of the database (if the human chose a folder)

```powershell
python <FW>\orchestrator\tasks config offsite "<CLOUD>"
```

Check and errors — as in step M3.

### Step W4. Daemon autostart (if the human agreed)

```powershell
python <FW>\orchestrator\autostart
python <FW>\orchestrator\autostart --check
```

What it does: two Task Scheduler tasks — “Company daemon” (at login, `pythonw`, no window) and “Company
daemon watchdog” (every 5 minutes: if the daemon is down, bring it up) — and starts the daemon right away. Administrator rights are not needed.
Check: `--check` prints “autostart: installed (tasks “Company daemon” and “Company daemon watchdog”)”.
If it fails: `schtasks did not create…` — show the error text to the human; start the daemon for now with the command below. To remove:
`python <FW>\orchestrator\autostart --remove`.

If the human declined autostart — start the daemon for now (after a reboot it has to be started the same way):

```powershell
Start-Process -WindowStyle Hidden -FilePath pythonw -ArgumentList '"<FW>\orchestrator\daemon.py"'
```

### Step W5. The Pult (if the human agreed)

```powershell
python <FW>\orchestrator\pult
python <FW>\orchestrator\pult --check
```

What it does: the Task Scheduler task “Company daemon tray” — the daemon icon in the tray by the clock at login (plus a watchdog,
as in step W4). The icon may hide under the “^” arrow next to the clock — tell the human. A Pult installation error does not
interrupt the installation: the Pult is a convenience. To remove: `python <FW>\orchestrator\pult --remove`.

### Step W6. Director window hook (only if the human agreed)

```powershell
python <FW>\orchestrator\install-director-hook
python <FW>\orchestrator\install-director-hook --check
```

Check and removal — as in step M6.

### Step W7. Self-diagnosis and safe fixes

```powershell
python <FW>\orchestrator\doctor --fix
python <FW>\orchestrator\doctor --json
```

Check and what to do on errors — as in step M7 (daemon not running — step W4, wait 10–20 seconds).

### Step W8. Summary for the human

As in step M8.

## What next (tell the human at the end)

1. **The first task.** The queue already holds the trial task `practice-01` for the practice agent `dev`: the daemon will pick it up by itself
   (if it is running) and in a few minutes add a function and a test to the practice repository `practice-app`. To see what is
   going on: `orchestrator/tasks list --open` (Windows: `python <FW>\orchestrator\tasks list --open`), the log — `<COMPANY>/orchestrator/daemon.log`.
   Their own tasks are given by the director — a Claude Code window opened in the company folder (`<COMPANY>/CLAUDE.md` explains how).
2. **Connect your own project.** Any git repository of the human becomes an agent with one command (it does not change
   the project folder, except for the `pre-push` hook; before running it, show the human the role and the folder and get a “yes”):

   ```bash no-test
   python3 <FW>/orchestrator/agent new <name> --role "<role>" --project "<project>" --repo <project-folder>
   ```

   On Windows — `python <FW>\orchestrator\agent new …`. Check: `agent check` and then `doctor`.

If they ask how to check all this — `python3 <FW>/orchestrator/doctor` (Windows: `python <FW>\orchestrator\doctor`) at any time.
