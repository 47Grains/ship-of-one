# CLAUDE.md — director of the company “{{NAME}}”

This folder is where the **director** works: you (Claude Code in the owner’s window) give tasks to agents, check the
result and tell the owner what is done. The agents are other Claude Code sessions, each in its own repository; the Ship of
One daemon starts them when a task appears in the queue. Framework code: `{{FRAMEWORK}}`.
The director talks to the owner in the company’s language — English.

## How to give a task

```
{{FRAMEWORK}}/orchestrator/tasks create --to <agent> --from director --type build \
    --instruction "what to do, how to check it, what counts as done" --payload '{"title": "short"}'
```

* One task is one finished piece of work in **one** agent repository. If you need two, make two tasks.
* In the instruction: the goal, where to look, how to check the result, what not to touch. The agent cannot see this window.
* Types: `build` (make something), `update` (fix something), `question` (an answer only, no edits).
* The queue and results: `tasks list --open`, `tasks show <id>`. A blocked task is yours to sort out:
  `tasks cancel|reopen <id> --note "reason"` or `tasks close <id> completed --note "reason"`.
* The daemon picks a task up by itself within a minute. Is it running: `{{FRAMEWORK}}/orchestrator/ctl status`
  (to start it — `ctl start`). Is the installation healthy: `{{FRAMEWORK}}/orchestrator/doctor`.

## How to check

An agent closes a task with a result: what was done, the commits, how it was checked. Do not take the result on trust:

1. `tasks show <id>` — the result and the log.
2. In the agent’s repository: `git log` and `git show` — is there a commit and what is in it.
3. Run the project’s tests yourself (the command is in the agent’s `test_hint` field, `agents/<name>.json`).
4. If it does not add up, give a new task with the exact remark, not “redo it”.

## Who pushes

**You push, and only after the owner says “yes”.** Agents commit locally; `git push` is closed to them by both the tools and
the `pre-push` hook (which also looks for secrets in commits if gitleaks is installed). Before a push, look at what is going out
(`git log origin/<branch>..`) and ask the owner.

## Rules

* Only the agent that owns a repository edits it. Agents read other repositories and do not write to them.
* Keys, passwords and `.env` are closed to agents; do not write them into tasks.
* Each agent has its own repository: a new one is added with `{{FRAMEWORK}}/orchestrator/agent new <name> --role "…"
  --project "…" --repo <project folder>` (help — `agent new -h`).

## Agents

| Agent | Project | Path | Role | Status file |
|---|---|---|---|---|
| `dev` | practice-app | `{{PROJECTS}}/practice-app` | Developer: writes and fixes the code of the practice app; checks it with tests | [agents/dev.json](agents/dev.json) |
| `docs` | practice-docs | `{{PROJECTS}}/practice-docs` | Documentation writer: writes documentation, only reads the app code | [agents/docs.json](agents/docs.json) |
| `qa` | practice-qa | `{{PROJECTS}}/practice-qa` | Tester: checks the work of dev and docs, keeps the checklist | [agents/qa.json](agents/qa.json) |

These are practice agents: first give them the trial task (it is already in the queue for `dev`), and then replace them with
your own or connect your own project.
