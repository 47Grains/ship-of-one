[Русский](README.md) · English · [Українська](README.uk.md)

# Ship of One

> **Русский:** дайте Claude Code ссылку на этот репозиторий и попросите установить — подробнее в [README.md](README.md).
> **English:** give Claude Code the link to this repository and ask it to install it — details below.
> **Українська:** дайте Claude Code посилання на цей репозиторій і попросіть встановити — докладніше в [README.uk.md](README.uk.md).

## Installation (for a human)

**What it is.** A virtual company of Claude Code agents on your computer: you give tasks, the agents pick them up on their own
and work in your projects, and a daemon watches the queue and comes back up when you log in.

**What you need first.** A Mac or Windows PC; Python 3.11+; git; Claude Code, signed in. Nice to have: gitleaks
(checks for secrets before code is pushed) and, on a Mac, SwiftBar (the icon by the clock).

**How to install.** Open Claude Code and write: “Here is the Ship of One repository: `https://github.com/47Grains/ship-of-one`.
Clone it and install it following INSTALL.en.md.” Claude Code will ask a few questions (where to keep the company, where to put the
offsite copy of the database, whether to turn on autostart and the Pult) and at the end will show the self-diagnosis. It will not
change Claude Code settings, install programs or touch your projects without your consent.

Manual installation — the same steps in [INSTALL.en.md](INSTALL.en.md). Instructions in Russian: [INSTALL.md](INSTALL.md) /
in Ukrainian: [INSTALL.uk.md](INSTALL.uk.md) — Claude Code will pick the file in your language.

---

A framework for a virtual company of Claude Code agents: a daemon that picks up tasks automatically, the Pult (an icon by the clock on Mac
and Windows), session hooks, a bus between machines, notifications to your phone.

**Separation.** This repository holds only what is true for any company. A company’s data and settings — the agent registry
(`agents/*.json`), the inbox (`shared/handoff/`), reports, its own denylist and signatures (`sho1/`) — live in a separate
repository, the **company instance**. The framework finds it like this (`orchestrator/company.py`):

1. the `ORCH_COMPANY` variable;
2. the machine file `~/.config/company-daemon/company.json` (Windows: `%APPDATA%\company-daemon\company.json`):
   `{"root": "<path to the company instance>"}`;
3. code inside the company folder (the old layout).

The daemon’s working files (log, `status.json`, `runs/`) are written to `<company>/orchestrator/`.
The machine’s projects folder is `ORCH_PROJECTS` (by default, the folder above the company instance).
Company settings — `<company>/sho1/company.json`; the check that nothing “ours” has leaked into the framework is
`orchestrator/check-separation` (installed as a pre-commit hook).

A new company from scratch — `orchestrator/init <folder>` (a practice company from `templates/company/`: three agents, three
small repositories, a trial task); your own project is connected with `orchestrator/agent new … --repo <folder>`. In detail —
[orchestrator/README.en.md](orchestrator/README.en.md), the section “A new company from scratch”.

What is in the box — [orchestrator/README.en.md](orchestrator/README.en.md).
## License

Apache License 2.0; the copyright holder is named in [NOTICE](NOTICE). The full text is in [LICENSE](LICENSE), the notice is in [NOTICE](NOTICE).
When you redistribute or modify, keep LICENSE and NOTICE, and mark changed files as changed.
