[Русский](README.md) · English · [Українська](README.uk.md)

# orchestrator — Ship of One framework code

| File | What it does |
|---|---|
| `daemon.py` | The daemon: watches `shared/handoff/inbox/<agent>/` of the company instance and, for every `pending` task, starts the agent (`claude -p`) in its folder with the permissions from the registry; closes tasks, keeps the log, exchanges the bus with another machine. |
| `taskstore.py` | The task store — the only place that knows where tasks live (stage A of the task protocol): `create`, `get`, `find`, `claim`, `close`, `block`, `cancel`, `set_manual`, `events`; a table of allowed transitions, an invalid one is an error. Two stores behind one interface: `sqlite` (database `<company>/orchestrator/tasks.db`, tables `tasks` and `events`, WAL) and `files` (files `inbox/<agent>/<id>[.<status>].json`); the folder `inbox/<agent>/` is the receiver of new `<id>.json` (fields are validated, a repeated id is rejected; with sqlite the accepted file moves to `.accepted/`). Database backup and migration from files are below. Tests are in `tests/`: `python3 -m unittest discover -s tests`. |
| `tasks`, `tasks_mcp.py`, `backups.py` | The command `tasks create / show / list / close / block / cancel / reopen / where / import / backup / config / restore` and the MCP server `tasks mcp [--task <id>]` (stdio) — the same operations through `taskstore`. The daemon connects the server to an agent for that agent’s single task: `show`, `close`, `block`. A blocked task is sorted out by the director: `tasks cancel \| close <id> completed \| reopen <id> --note "reason"` (the reason is required; a task of an agent on another machine — on that machine); the table of transitions is in `docs/protocol.en.md`. |
| `ctl` | Start, stop and state of the daemon: `ctl start | stop | status | logs | check`. |
| `company.py` | Where the company instance is and its settings (`<company>/sho1/company.json`). |
| `init` | Creates a practice company from `templates/company/` in the given folder: `init <folder>` (section “A new company from scratch” below). |
| `agent`, `repohook.py` | The agent registry: `agent new` (including connecting your own project), `agent check`; `repohook.py` — checking a project folder and installing the `pre-push` hook. |
| `msg` | Pult messages between machines. |
| `tray/` | The Pult: an icon by the clock (Mac — SwiftBar, Windows — tray), the “manual” task menu, agent windows. |
| `hooks/` | The `pre-push` hook: secrets (gitleaks), forbidden paths, large files, closed code in open repositories. |
| `pm-inbox-hook`, `window-busy-hook` | Claude Code session hooks: Pult messages and task closures go to **a single duty window** of the manager (`--who`; more below), the `--watch` watcher for Monitor; the “window is working” mark. |
| `install-director-hook`, `install-busy-hook` | Install these hooks into the windows of this machine according to the registry (any machine; Windows — step 8 of `install.ps1`, Mac — run from the owner’s window). |
| `ntfy.py` | Instant bus exchange and phone notifications through ntfy.sh. |
| `security-review`, `sandbox-probe`, `remote-status`, `restore`, `structure-matrix` | A security check before publication, a sandbox probe, the state of the other machine, restoring on a new computer, the “agent × repository” scheme. |
| `doctor`, `diagnose.py` | Self-diagnosis: `doctor [--json] [--fix]` — what works and what still needs setting up, and exactly how. See the section “Self-diagnosis” below. |
| `i18n.py`, `i18n.ps1`, `locales/` | Texts for people in ru, en and uk: `t(key, **substitutions)` (Python), `T "key" @{…}` (PowerShell, `i18n.ps1`), `i18n.py get key name=value` (bash) and the catalogs `locales/<language>.json`. See the section “Languages and translations” below. |
| `check-strings`, `check-strings.todo` | A check: there is no Cyrillic in the strings of the framework code (the “not yet moved” list is empty — everything has been moved). |
| `check-separation` | The “common / ours” separation check: there are no company words in the framework (the list belongs to the company, `sho1/denylist.txt`). |
| `autostart` | Autostart of the daemon at login, one machine without a bus: Mac — a launchd service (`~/Library/LaunchAgents/com.shipofone.daemon.plist`, restart on crash, log `<company>/orchestrator/launchd.log`); Windows — the Task Scheduler tasks “Company daemon” and “Company daemon watchdog”. `autostart [--check \| --remove \| --dry-run]`; repeating it is safe. |
| `pult` | The Pult for one machine: Mac — a SwiftBar plugin (`tray/mac/install.sh`; if there is no SwiftBar, it says what to do and does not fail), Windows — `tray/windows/install-tray.ps1`. `pult [--check \| --remove \| --dry-run]`. |
| `windows/` | Installing the daemon on Windows for a pair of machines with a bus (`install.ps1`) and the watchdog. A single machine without a bus does not need it — see `autostart` and `INSTALL.en.md`. |

The task protocol (format, statuses, transitions, the `tasks` commands, the `mcp__tasks__*` tools, the receiver) is in
[docs/protocol.en.md](../docs/protocol.en.md); the daemon always gives the agent a link to it, and to the company’s `SCHEMA.md` only if such a file exists.

## Languages and translations

All texts for people (output, errors, `--help`, the `title`/`detail`/`action` of self-diagnosis) live not in the code but in the
catalogs `orchestrator/locales/ru.json`, `en.json`, `uk.json`. Russian is the source language.

* **Format.** A flat JSON object `{"namespace.key": "text"}`; the keys are the same in all languages. Namespaces — one
  per module or group: `diag.*` (self-diagnosis), `doctor.*`, `init.*`, `strings.*`; the core — `daemon.*`, `store.*`,
  `tasks.*`, `agentcli.*` and others; the Pult — `tray.*` (Mac and Windows together; `tray.win.*` — Windows only, `tray.tip.*` — the icon
  tooltip), `ctl.*`, `pult.*`, `autostart.*` (shared captions — `svc.*`), `push.*` (the pre-push hook), `hooks.*`, `hook.*` and
  `dirhook.*` (hook installers), `ntfy.*`, `rs.*` (remote-status), `restore.*`, `probe.*` (sandbox-probe), `secrev.*`,
  `matrix.*` (structure-matrix), `sep.*` (check-separation), `winst.*` (Windows installers), `watchdog.*`. Substitutions are named —
  `{name}`; a literal curly brace is written `{{` and `}}` (the text always goes through `str.format`). A list value holds
  the forms of a word for a number (`["error", "errors"]`; English has two forms, Russian and Ukrainian three). The `diag.match.*` keys are not texts but
  regular expressions for parsing the output of other commands (for now those are in Russian; the English variant is “old|new”).
* **Python.** `from i18n import t, tn`; `t("init.err.git", repo=repo, out=out)`, `tn("diag.word.errors", 3)`.
  If a key is missing in the chosen language, ru is used; if it is missing in ru too, the key itself is returned (a test catches such references).
  PowerShell and bash read the same JSON, there is no separate format: PowerShell — through `orchestrator/i18n.ps1`
  (`. (Join-Path … "i18n.ps1")`, then `T "key" @{ name = value }`, UTF-8, Windows PowerShell 5.1), bash — with a short call
  `python3 orchestrator/i18n.py get key name=value` (the `T` function in `ctl`, `tray/mac/*.sh`, `hooks/install.sh`). The Windows icon
  (`tray.ps1`) learns the language from the `lang` field of the `trayinfo.py --json` output — the order of choice is the same as everywhere.
* **Which language.** The first one found: `i18n.set_lang()` (this is how `init --lang` works) → the `ORCH_LANG` variable →
  the `language` field in the machine settings file (`~/.config/company-daemon/company.json`) → the `language` field in
  `<company>/sho1/company.json` → `ru`. No setting (our company) — everything is in Russian, as before.
  `init --lang ru|en|uk` writes `language` to the new company’s `sho1/company.json`.
* **The agent’s language.** The assignment to an agent (the daemon’s prompts: an ordinary task, a question, preparing an edit, the tracker
  rules, Windows hints) is built in the agent’s language, and at the end of every assignment there is a line: write the report, the result, questions and
  tracker comments in that language. The language of the work (texts, documents, code and comments in the project) is not set by this
  setting — the line says so. The agent’s language: the `language` field in `agents/<name>.json` (`ru|en|uk`;
  `agent new --language`, `agent check` validates the value) → the company language (as above) → `ru`. Functions: `i18n.agent_language(record)`,
  `i18n.tl(language, key, …)` (a text in the needed language), `i18n.agent_lang_line(language)`. The service words are given to the agent in its language,
  and the program understands all three: the result word is the first line of `answers/<id>.md` — `RESULT:` in en (the ru and uk forms are in the catalogs, key `result.word`)
  — `i18n.split_result()`; “cannot answer” — `CANNOT ANSWER` in en (ru and uk — key `cant.word`) — `i18n.is_cant_answer()`.
  Old files with the Russian result word are read as before. The words live in the catalogs (`result.word`, `cant.word`).
* **What is not translated:** data — task statuses and results in the database, bus files, the texts of Pult messages written
  by people and agents; and also: comments and docstrings (except the module docstring that is printed as `--help`),
  check identifiers, JSON field names, the statuses `ok/warn/error`.
* **Everything is moved.** `orchestrator/check-strings` looks for Cyrillic in code strings (not in comments); the list
  `orchestrator/check-strings.todo` is empty. If a new file with Russian text in a string appears, the check fails; the way out is
  a key in the catalogs, not an entry in the list (the list is only for a deliberate temporary exception).
* **What does not change with the language.** The protocol words between programs: statuses and data fields; “yes/no” words and the failure mark in
  `sandbox-probe` are taken from the catalog on both sides (the check script and the parsing of its output). `doctor` parses the output of
  `install-director-hook --check` and `check-separation` with the regular expressions `diag.match.*` — Russian and English output are
  recognized by them. The `pre_push.py` hook — safety matters more than text: if the catalog did not load, the message shows keys and the push is still blocked.
* **Tests:** `tests/test_i18n.py` — the same substitutions in all languages, no references to missing keys and no unused
  keys (Python, bash, PowerShell), `init` and `doctor` in en and ru, `check-strings`, the list is empty; `tests/test_i18n_tray.py` —
  the Windows icon tooltip is no longer than 63 characters in ru, en and a uk stub with long words, parsing of `.ps1` and `.sh` (keys,
  substitutions, braces, BOM), the Mac Pult in en and ru, `ctl`, `pult`, `autostart`, hooks, `ntfy`, `restore`, the pre-push hook.

## A new company from scratch

```
orchestrator/init <folder> [--name "Name"] [--lang ru|en|uk] [--no-git]
```

Creates a practice company from the template `templates/company/` in `<folder>`:

* `CLAUDE.md` — the company director (how to give tasks, how to check the result, who pushes) and the table of agents;
* `sho1/company.json` — settings: the text language `language` (`--lang`), the sqlite task store; **there is no tracker and no Linear** — their
  tools are not given to agents, the prompt does not mention them, a task without a tracker number is the normal case;
* `agents/` — three practice agents: `dev` (developer), `docs` (documentation writer), `qa` (checker);
* **next to** the company folder — three small practice git repositories `practice-app`, `practice-docs`,
  `practice-qa` (one commit and a `pre-push` hook in each);
* the trial task `practice-01` in the queue for `dev` — a few turns: add a function and a test;
* the company folder becomes a git repository (if it is not inside another one; `--no-git` — do not);
* `root` — this company — is written to the machine settings file (`~/.config/company-daemon/company.json`, Windows — `%APPDATA%\company-daemon\company.json`).
  If a different `root` is already set there, the file is **not changed**, and init prints how to
  work with the new one: `ORCH_COMPANY=<folder>` for the duration of a command, or replace `root` in the file. A broken file is not touched either.
* the texts of the template — the director’s `CLAUDE.md`, the agents’ roles, the practice repositories and the trial task — come in the company’s language
  (`--lang`; for ru, as they were); the code of the practice repositories is the same in all languages.

Repeating the run is safe: existing files, repositories, the task and settings are not overwritten, only what is missing is
added. If the folder is not empty and init did not create it, or it already holds someone else’s agent registry, or the name of a practice repository next to it
is taken — a refusal before the first write. The daemon creates its working folders itself (`orchestrator/`,
`shared/handoff/…`), `daemon.py --dry-run` writes nothing. Next: `orchestrator/doctor`, `orchestrator/ctl start`,
and in the company folder — `claude` (the director’s window). Daemon autostart, the Pult and the Windows installation are separate steps.

### Connecting your own project

```
orchestrator/agent new <name> --role "Developer" --project "My project" --repo <project folder> \
    [--build-tools "Bash(npm test:*)"] [--test-hint "how to check in 10 minutes"] [--sees other-agent] [--branch main]
```

Works on a fresh company: if `CLAUDE.md` or the agent table is missing, it creates them. The project is **not reworked**; only
`.git/hooks/pre-push` changes in it (a check for secrets and forbidden files before a push).

* The folder must be the **root of a git repository**. If not — a clear error with the `git init` hint, nothing is created.
* The project’s own `pre-push` or `core.hooksPath` is not overwritten: the command says so and prints a line you
  can add to your hook (`python3 <framework>/orchestrator/hooks/pre_push.py "$@" || exit 1`).
* `gitleaks` not installed — a warning, not an error (without it the hook does not look for secrets; Mac: `brew install gitleaks`).
* The daemon picks up a new agent without a restart; a task — `orchestrator/tasks create --to <name> …`.

**Working with the project outside the framework.** The agent works in an ordinary project folder, and you can open your own
Claude Code in it at any moment: the project stays an ordinary git repository, the framework requires nothing in it.
The daemon **does not know** that your window is open in the folder, so while you edit the project yourself, pause the agent:
`orchestrator/agent pause <name>` (its tasks wait, the others go on), and when you are done — `orchestrator/agent resume <name>`.
The “window is working” mark (`install-busy-hook`) is needed only by the Pult — to show your windows without the daemon; it does not
stop the daemon. The agent’s commits are ordinary commits on the working branch (the `branch` field of the registry); you push yourself:
`git push` is closed to agents.

## The task store: choice, migration, rollback, backups

**The choice is per machine.** The company settings (`sho1/company.json`) are shared by Mac and Windows, but each machine has its own database and
is migrated separately. The order: the `ORCH_STORE` variable → the `store` field in the machine file
(`~/.config/company-daemon/company.json`, Windows `%APPDATA%\company-daemon\company.json`) → the `store` field in the company
settings → the default. The values are `sqlite` and `files`. The default: for a new company — `sqlite`; if `inbox/` already
holds task files (or the log is not empty) and there is no database — `files`, until the machine is deliberately migrated. Which store a
machine has now: `orchestrator/tasks where`.

**Migrating to sqlite** (one machine at a time; stop the daemon, the files stay in place):

1. `orchestrator/tasks import --dry-run` — a report without changes: how many tasks will be migrated, errors (broken files),
   duplicate statuses (one task in two files — not migrated, a person decides).
2. `orchestrator/tasks import` — tasks and `log.jsonl` into `orchestrator/tasks.db`; repeating it duplicates nothing. At the end — the
   number of tasks by status in the database: compare with the files.
3. `"store": "sqlite"` in the machine file (or `ORCH_STORE=sqlite` for the daemon), start the daemon. Compare `daemon.py --dry-run`
   before and after: the “what it would take” list must match.

**Rollback:** `"store": "files"` (or `ORCH_STORE=files`) and a daemon restart. Task files are not deleted during migration; tasks
created already on sqlite do not go back to files — you can bring them back with `tasks list --json` and `tasks create --file`.

The file `tasks.db` (and `tasks.db-wal`, `tasks.db-shm`) stays out of git: add `orchestrator/tasks.db*` to the company’s `.gitignore`.

**Backups** (`backups.py`) are made by the daemon itself, every 15 minutes, without launchd or the Task Scheduler: if the daemon is not running,
there are no backups — and that is visible (in the machine’s `status.json`, which the daemon removes on exit, and in `tasks backup --status`).

* Before a backup — `PRAGMA integrity_check` of the live database. If it fails: earlier backups are not touched, a line goes to the daemon log
  (“the database failed the check, backups kept, the last good one is …”) and a message to the Pult (once per fault).
* Three generations in the backup folder: `tasks-latest.db` (every 15 minutes), `tasks-hourly.db` (at most once an hour),
  `tasks-daily.db` (at most once a day). Each is replaced only by a verified copy (a temporary file and a rename).
  The folder is the machine setting `backups`; by default `<data folder>/tasks-backups`: Mac
  `~/Library/Application Support/company-daemon`, Windows `%APPDATA%\company-daemon`.
* The offsite copy is the machine setting `offsite`: a folder that a cloud app synchronizes (OneDrive, Google Drive,
  iCloud, Dropbox); the framework does not work with cloud APIs. Twice a day a fresh verified copy is put there (into a
  temporary file and renamed); `tasks-offsite.db` and the previous `tasks-offsite.prev.db` are kept. If the folder is not set,
  work goes on, and the backup state says “no offsite copy”.
* The state (`status.json`, the `backups` field): the time of the last good backup by generation, of the offsite one, and the result of the last check.

Commands: `tasks backup` — a backup now (check, all generations, offsite); `tasks backup --status [--json]`;
`tasks config offsite <folder>` / `tasks config backups <folder>` (`--unset` — remove; with no arguments — show) write
to the machine file; `tasks restore <backup file>` — only with the daemon stopped: the backup is checked, the current database (with `-wal`,
`-shm`) is moved aside as `tasks.db.before-restore-<time>`, not deleted. A one-off copy into a folder without generations —
`tasks backup <folder> [--keep N]`.

**Machine settings apply to one company.** `store`, `offsite`, `backups` in the machine file apply only to the
company from the `root` field of the same file; for another company (and if there is no `root`) they are ignored — it has its own company
setting or the default. `ORCH_STORE`, `ORCH_BACKUPS`, `ORCH_OFFSITE` take precedence over the file.

**Two machines.** The databases are not synchronized. A task for an agent on the other machine goes onto the bus as a file of the same format, the receiving
machine puts it into its own database, the result comes back as a file; the status is changed only by the owning machine. A machine on `files` and a machine
on `sqlite` exchange without loss (checked by tests).

## The Pult in the director’s window: one duty window

The `pm-inbox-hook` hook shows Pult messages and task closures to **one window per manager** (`--who`, by default the
company director) and machine; the other windows of this folder stay silent and do not start the watcher.

* The role stays with a window while it is alive, and does not jump because the owner wrote in another window. Liveness is judged by a
  timestamp from the watcher (every 30 s) and from messages in the window; a window is alive while the timestamp is not older than 10 minutes (company setting
  `director_duty.grace`, seconds): the watcher lives for 30 minutes and restarts, a short break does not take the role away. If the window is closed, the
  role goes to the next one in which something was written.
* A non-duty window gets one short line at start: the Pult is handled by another window, and the command to take the role.
* Explicit handover: `pm-inbox-hook --take <session_id> [--who <name>]` (the director runs it when the owner says
  “be on duty here”). The previous window goes silent, its watcher ends by itself, without a message; the new window gets the watch command.
* “What has been shown” (`last`, `tasks_last`) belongs to the role, not the window: nothing is lost or shown
  twice on handover. The state is `orchestrator/pm-inbox/duty-<who>.json` (not in git); changes are made under a lock file (`O_EXCL`), two windows
  never become the duty window at once.
* If the watcher has gone out (Monitor expired), the duty window gets a reminder on the next message to restart it (no
  more than once in 5 minutes).
* The director’s resolution of a blocked task (`cancel`, `close`, `reopen`) arrives as the first line of the notification and in the tray
  menu: who, what they did, why; then, briefly, the agent’s earlier report. The same for tasks of the other machine.

## How to make a public release

The working repository's history is not published (it may hold project names, paths and email). The public version is a
separate repository; each release is **one snapshot commit** of the HEAD files with a neutral description and a tag.

    orchestrator/release --to <clone of the public repository> --version 0.1.0-beta --message "description" [--denylist <file>] [--author "Name <email>"] [--dry-run]

What it does: takes the tracked files of HEAD (minus those listed in `orchestrator/release-exclude`; by default none),
wipes the clone's working tree (except `.git`), puts the snapshot in, commits “Ship of One <version>: <description>” as a
neutral author (`--author` or the company setting `release.author`) and tags `v<version>`. It does not push; releasing
again without changes prints “Nothing to release”. `--dry-run` only checks and shows the changes.

Checks before the commit; any failure is a refusal and the clone stays untouched: company words from the denylist
(`--denylist`, default `sho1/denylist.txt`; required for a real release), absolute user paths (`/Users/<name>/`,
`/home/<name>/`, `C:\Users\<name>\`; examples like `/Users/you` are fine), email addresses (except noreply and example.com),
internal tracker numbers like `NUM-<number>`, `gitleaks dir` (if installed), `check-separation` and `check-strings`.

What the human does next: reviews the snapshot (`git show --stat HEAD` in the clone), runs the security review
(`orchestrator/security-review`), then runs the printed `git push origin <branch> v<version>` themselves.

## Encoding and Windows

All text is read and written with `encoding="utf-8"` (on Windows the default is cp1251); subprocess output is `utf-8`; console
and hook streams are switched to utf-8. The test `tests/test_encoding.py` catches `read_text`/`write_text`/`open`/`subprocess`
in text mode without `encoding` and scripts that print without switching the stream. The sqlite store is closed explicitly
(`close_db`, `close_all`, `with store:`): on Windows an open database cannot be deleted or replaced.

## Self-diagnosis

One command shows whether everything is set up and what to do about what is not:

    orchestrator/doctor              a table by section and a summary
    orchestrator/doctor --json       the same in machine form (for the indicator and the Pult)
    orchestrator/doctor --fix        first repair what is safe, then check
    orchestrator/doctor --quick      without starting claude and without the “common / ours” separation check (this is how the daemon checks)

The company is taken as the daemon takes it: the `ORCH_COMPANY` variable or the machine settings file. The check changes nothing and does not
go to the network; it does not work with cloud APIs. The only exception: for a brand-new company the registry check
(`agent check`, like any `agent` command) opens the store and creates an empty task database.

`doctor`, run inside an agent’s sandbox, may not see the repositories of other agents, the bus remote and the company dictionary — run it from an ordinary shell.

**Statuses.** `✓ ok` — works. `· info` — just information, no action needed. `! warning` — works, but should be
set up further (under the line — “what to do”, with a ready command if there is one). `✗ ERROR` — does not work: tasks or
agents will not run because of it. `– skipped` — cannot be checked here (the reason is in the line), for example “the bus is not used”.

**Exit code:** 0 — all is well; 1 — there are warnings; 2 — there are errors. At the end — a summary “N errors, M warnings”.

**What is checked.**

| Section | Checks |
|---|---|
| Environment | the Python version (3.9+ is needed); the `claude` command is found and answers `claude --version`; git; sqlite3 in Python; gitleaks (secret check before a push); on Mac — the sandbox (`sandbox-exec`), on Windows — `pythonw` and PowerShell, which the installer needs |
| Company | the machine settings file is readable and `root` points to an existing folder; the folder has an `agents/` registry; `sho1/company.json` is readable; the “common / ours” separation (`check-separation`) passes |
| Agents | the registry passes `agent check` (folders, links, inbox); each agent of this machine has a git repository, and the registry’s working branch exists in it; no duplicate names |
| Tasks | which store is chosen and from where (variable, machine file, company settings, default); the database opens and passes `PRAGMA integrity_check`; no tasks hang “running” beyond their time limit; blocked tasks — how many and the date of the oldest (warning, advice: `tasks show <id>`, `tasks cancel\|close\|reopen <id> --note …`); the `inbox` receiver has no unaccepted (`.rejected`) files or broken JSON; the daemon’s working folders are in place |
| Daemon | whether it is running (the process number from `daemon.lock`) and whether it updated its status in the last 2 minutes; errors in the log over 6 hours; whether autostart is set up (Mac — a launchd service whose plist contains `daemon.py`; Windows — the Task Scheduler tasks “Company daemon” and the watchdog) |
| Backups | the time of the last good backup (`latest` — not older than an hour), of the offsite one (not older than a day); if the daemon reported that the database failed the check before a backup — an error; the offsite folder is not set — a warning with the advice `tasks config offsite <folder>` and a list of the cloud folders found |
| Hooks | the director’s window and the windows marked `pult_window: true` in the registry have the Pult hook (`install-director-hook`); the daemon’s manager agents (`manages` without that mark) are not checked; the repositories of agents that can push (there is a push address, no `push: false` in the registry) have `pre-push` |
| Bus | if there is one (the `ORCH_BUS` folder or `company-bus` next to the company): the repository, the `remote` address, the last exchange not older than 20 minutes. No bus — “skipped” |

Cloud folders are looked for only among those that already exist: Mac — `~/Library/CloudStorage/*`, iCloud Drive, `~/Dropbox`;
Windows — `OneDrive*`, `Google Drive`, `Dropbox` in the user profile.

**Daemon autostart.** `orchestrator/autostart` installs what `doctor` looks for: on Mac — the launchd service
`com.shipofone.daemon` (start at login, restart on crash, PATH as in the window the command was run from — so that
the daemon sees `claude`); on Windows — the Task Scheduler tasks “Company daemon” and “Company daemon watchdog”. Without it, the
warning “there is no launchd service for the daemon” is normal for a machine where the daemon is started by hand (`orchestrator/ctl start`).
With the service installed, `ctl stop` first unloads it (otherwise launchd would bring the stopped daemon back), and `ctl start`
loads it again. To check: `autostart --check`; to remove: `autostart --remove` (a running daemon is not touched).

**`--fix`** does only what is safe and reversible: creates missing working folders and, if there are no database backups at all yet,
makes the first one. It deletes nothing, does not restart the daemon, does not change the registry or settings; everything else stays
in the advice.

**When it runs by itself.** At start the daemon makes a quick pass (no network, no `claude` launch): the result goes as one
line to the log (“self-diagnosis: …”) and to `status.json`, the `doctor` field (`at` — time, `errors`, `warnings`), so that the
indicator and the Pult can show it. The Windows installer calls `doctor` at the end.

Installing on a new machine in full — [INSTALL.en.md](../INSTALL.en.md): Claude Code reads it and carries it out step by step (`init`, `autostart`,
`pult`, `install-director-hook`, `doctor`). The test `tests/test_install.py` parses the commands from it and checks that they exist.

## Company settings that the daemon reads

* `tracker` — your own task tracker (`{"url": …, "tokens": …}`): an agent with a token gets the `mcp__tracker__*` tools and
  the tracker rule. No setting — no tracker either in the prompt or in the tools.
* `linear` — `true` if the company works with Linear: then agents get the `mcp__linear__*` tools and the rule about
  Linear. Without an explicit setting Linear is not given to the agent at all.
* `store` — the default task store for the company’s machines (overridden by the machine file and `ORCH_STORE`).

Everything that is true for one company only belongs in its settings, not here.
