[Русский](protocol.md) · English · [Українська](protocol.uk.md)

# Agent task protocol (common part)

This is the part of the handoff protocol that is the same for every company: the task format, statuses and transitions,
the `tasks` commands, the `mcp__tasks__*` tools, and the `inbox/` receiver. The rules of a particular company — who may
give tasks to whom, repository permissions, the tracker, questions between agents — belong to that company: `SCHEMA.md` in
the company root (if there is one). If a company rule differs from this file, the company rule wins.

Any agent that reads this file follows it without asking the owner additional questions.

Agents are entries in the company registry `agents/<name>.json`. An agent’s name = the `to` addressee = the receiver folder `inbox/<name>`.

## Task format

```json
{
  "id": "YYYYMMDD-HHMMSS-<from>-NN",
  "from": "<agent name from the registry | director>",
  "to": "<agent name from the registry>",
  "type": "short task type, for example update-copy, deploy-request, build-fix, question",
  "created_at": "2026-01-31T12:00:00+02:00",
  "status": "pending",
  "instruction": "human-readable description: what to do and what counts as the result",
  "payload": {
    "arbitrary fields specific to the task type": "..."
  }
}
```

| Field | Required | Description |
|---|---|---|
| `id` | yes | Unique identifier: date, time, sender, sequence number `NN` (starting at `01` within one second). Unique across **all** tasks, not only in the recipient’s folder: if a sender creates several tasks in the same second, they get different `NN`. Allowed characters: Latin letters, digits, `_`, `-`. Taken from the CURRENT time, not copied from another task or from an example. |
| `from` | yes | Who created the task. |
| `to` | yes | Who it is addressed to. Determines the receiver `inbox/<to>/`. |
| `type` | yes | A short machine-readable type. |
| `created_at` | yes | Creation time, ISO 8601 with a time zone. |
| `status` | yes | A new task is always `pending`. After that only the task store changes the status (see “Transitions”). |
| `instruction` | yes | What to do and what counts as the result. |
| `payload` | yes | An object with fields for the specific `type`; may be `{}`. |
| `result` | no | The result: written on closing (`close`, `block`, `cancel`). |
| `access_request` | no | A request for access when `blocked`: `{repo, what, why}`. |

Service fields of `payload` that the daemon understands:

| Field | Meaning |
|---|---|
| `payload.title` | A short title (up to ~70 characters): shown in lists and notifications. |
| `payload.model` | The agent’s model for this task (for example, `claude-sonnet-5-5`). |
| `payload.max_turns` | Limit on the agent’s steps for this task. |
| `payload.timeout_s` | Time limit for the task, in seconds (for tasks from the director; no more than 4 hours). |
| `payload.supersedes` | The number (or list of numbers) of tasks that this one replaces: when it is closed `completed`, those of them that are waiting (`pending`, `manual`) are withdrawn (`cancelled`). |
| `payload.grant_edit` | A list of agents whose repositories may be edited in this task (issued by the director only). |
| `payload.task` | The number of the task in an external tracker that the work relates to (if the company has a tracker set up). |

## Statuses

| Status | Meaning |
|---|---|
| `pending` | New, waiting to be taken. |
| `processing` | Taken by the daemon (or by an agent in manual mode), work in progress. |
| `manual` | The plan is prepared, waiting for the owner’s “go”. |
| `completed` | Done. |
| `failed` | Did not work out. |
| `blocked` | The owner’s decision is needed, or the daemon refused; the reason is in `result`. Waits for the director to sort it out (see “Resolving a blocked task”). |
| `cancelled` | Withdrawn: replaced by another task or withdrawn by the owner. |

`completed`, `failed` and `cancelled` are final: there are no transitions out of them. `blocked` is closed to the agent and the daemon, but the director can resolve it (see below); a blocked task stays in `tasks list --open` until it is resolved.

## Transitions

The daemon takes a task **before** it starts the agent (`claim`, atomically: of two claimants only one takes it).

| From | To |
|---|---|
| `pending` | `processing`, `cancelled`, `blocked` (daemon refusal: brake, foreign addressee, agent on questions only) |
| `processing` | `completed`, `failed`, `blocked`, `manual`, `cancelled`; `pending` — only recovery after a daemon crash |
| `manual` | `completed`, `failed`, `blocked`, `cancelled` |
| `blocked` | `cancelled`, `completed`, `pending` — **the director only**, with the commands `tasks cancel`, `tasks close <id> completed`, `tasks reopen` and a mandatory reason `--note` |

Who makes which transitions:

| Transition | Who |
|---|---|
| `pending → processing` | the daemon (`claim`) |
| `processing → completed \| failed \| blocked \| manual` | the agent (`mcp__tasks__close`, `mcp__tasks__block`), or the daemon if the agent did not close it |
| `pending → blocked` | the daemon (refusal) |
| `pending \| manual \| processing → cancelled` | the owner, `tasks cancel` |
| `processing → pending` | the daemon, on recovery after a crash |
| `blocked → cancelled \| completed \| pending` | the **director**, a `tasks` command (`cancel`, `close … completed`, `reopen`) with `--note`; not available to the agent tools (`mcp__tasks__*`): an agent neither closes nor reopens its own blocked task |

### Resolving a blocked task

* A reason is mandatory: without `--note` the command refuses.
* The reason for the block (`result`, `access_request`) is kept. On `cancelled` and `completed` the director’s line is
  appended to `result`; on `pending` (a retry) `result` and `access_request` are cleared so that the daemon takes the task as new,
  and the previous values stay in `history`. All resolutions accumulate in the task’s `history` field.
* A log entry is written: `by` (who resolved it), `from_status` (`blocked`), `status` (the new one), `note` (the reason), `reason`
  (the reason for the block); for a retry — `event: "reopen"`. The fields `from`, `to`, `task_id` stay as they were (sender and addressee).
* Only the machine that owns the task (where the agent lives) changes the status. A task of an agent on another machine is not
  resolved on this machine: the command refuses and says where to close it (`tasks cancel|close|reopen` on that machine).
* The same in both stores, `files` and `sqlite`.
* The notification about a resolution (the director’s Pult and the tray): the **first line** says who did what and why
  (“RESOLVED by director: coo cancelled the blocked task … — reason”), followed by a short version of the agent’s earlier report
  (`reason`). The same for tasks of another machine: the resolution is visible in that machine’s log (`log.jsonl` of the bus).

An invalid transition is an error, not a silent correction. A task abandoned in `processing` (the daemon crashed)
is returned to `pending` when the daemon starts, **except** when `answers/<id>.md` already begins with
`RESULT: completed | failed | blocked | cancelled` (the result word is in the agent’s language — English `RESULT:` or its Russian and Ukrainian
equivalents; the program understands all three): then it is closed with that result and not restarted.

## Store and log

Only the `taskstore` module knows where tasks are kept. The daemon, hooks, Pult and utilities do not go into the folders themselves.
The store is chosen **per machine**:

| Store | Where the tasks are |
|---|---|
| `sqlite` (the default for a new company) | the database `<company>/orchestrator/tasks.db` (outside git), tables `tasks` and `events` |
| `files` | files `shared/handoff/inbox/<to>/<id>[.<status>].json` |

The closing log consists of entries like `{"ts", "from", "to", "task_id", "status"}`, one per closing, with the exact
time. Only the store writes it: agents and people do not write to the log. With `sqlite` the log is the `events` table,
and the file `shared/handoff/log.jsonl` remains as an export for compatibility.

## The `tasks` commands

`orchestrator/tasks` is a command line on top of the store (the company instance is `ORCH_COMPANY` or
`~/.config/company-daemon/company.json`):

| Command | What it does |
|---|---|
| `tasks create --to A --from B --type T --instruction "…" [--payload '{…}']` | Create a task; `id` and `created_at` are filled in from the current clock. Or `--file task.json` (`-` — standard input). |
| `tasks show <id>` | The whole task and its log entries. |
| `tasks list [--to A] [--status S] [--from B] [--since ISO] [--open] [--json]` | A list of tasks. `--open` — not closed for good. |
| `tasks close <id> completed\|failed --result "result"` | Close a task. |
| `tasks block <id> --reason "…" [--access-repo A --access-what … --access-why …]` | Close as `blocked`: the owner’s decision is needed. |
| `tasks cancel <id> [--note "why"]` | Withdraw a waiting task. A blocked one — only with `--note` (resolution by the director). |
| `tasks close <id> completed --note "why"` | For `blocked`: close a blocked task as done (director). |
| `tasks reopen <id> --note "why"` | Only `blocked → pending`: a retry after access was granted or the registry was fixed; the daemon takes the task again. |
| `tasks where` | Which store this machine has and where it is. |
| `tasks import [--dry-run]` | Move task files and `log.jsonl` into the `sqlite` database (a repeat duplicates nothing). |
| `tasks backup <folder> [--keep N]` | A backup of the database; the last `N` are kept (14). |
| `tasks mcp [--task <id>]` | The `tasks` MCP server (stdio). |

## The agent tools `mcp__tasks__*`

The daemon connects the `tasks` server to an agent **for its one task**: an id is not accepted in the arguments, other
people’s tasks are not reachable.

| Tool | What it does |
|---|---|
| `mcp__tasks__show` | Show the task and its log. |
| `mcp__tasks__close` | `status` — `completed` or `failed`, `result` — the result in a few lines: what was done, the commits, what was checked and how, what is left. |
| `mcp__tasks__block` | `reason` — what is required of the owner; if an edit in someone else’s repository is needed — `access_request` `{repo, what, why}`. |

The shared server (without `--task`) gives those in charge also `create`, `list`, `cancel`.

**Finishing an agent’s work:** commit the changes of its own repository in a separate commit, close the task with
`mcp__tasks__close` (or `mcp__tasks__block`). Do not rename or edit the task file (if it exists as a snapshot):
the state is kept by the store. The agent does not run `git push`.

## The `inbox/<agent>/` receiver

A new task can be created with the `tasks create` command, or a file `<id>.json` can be put into the folder
`inbox/<to>/` — the folder works as a **receiver**: the daemon checks the fields against this description and enters the task into the
store.

* A repeated `id`, an `id` that does not equal the file name, a `to` that does not equal the folder name, a missing required field — refusal:
  the file is set aside as `<name>.json.rejected`, and the owner gets a message; a closed task with the same `id`
  is not overwritten.
* Broken JSON — the receiver waits (the file may still be being written), and a “skipped” line goes into the daemon log.
* With the `sqlite` store an accepted file moves to `inbox/<agent>/.accepted/` so that it is not taken again; with
  `files` the file itself is the task.
* The status of a new task is exactly `"pending"`: with any other value the daemon will not take it.

## Several machines (the bus)

Each machine has its own store, and each is switched over separately. A task for an agent on another machine goes onto the
**bus** (a shared folder-repository) as a file of the same format; the receiving machine enters it into its own
store; the result comes back the same way — as a file on the bus. **Only the owning machine changes the status** (where the
executing agent lives); the sender just pulls it in. A machine on `files` and a machine on `sqlite` exchange tasks
without loss.

How a status reaches the other machine (sqlite):

* The task file on the bus repeats the status of the owning machine’s database (the name follows the status: `<id>.json`, `<id>.blocked.json` …) and the fields
  `result`, `access_request`, `resolution`, `history`. This works for tasks with `origin` `bus` and `remote`.
* `tasks import` sets `origin='bus'` for a task whose file lies on the bus while the agent lives on this machine (on Windows this is
  the whole `inbox`); `origin='remote'` — for an agent on another machine; `local` — only for tasks that are not on the bus.
* The sender polls the bus for all tasks of the other machine’s agents except the final ones (`completed`, `failed`, `cancelled`).
  `blocked` is not final: the director’s resolution (`cancelled`, `completed`, `reopen` → `pending`) is visible to the sender together with
  the reason (`resolution`, `history`); on `reopen` the sender clears the earlier `result` and `access_request`.
* **Repair of tasks that were already moved** (once, at every daemon start, idempotent; only on the machine whose `inbox` is
  the bus, that is Windows): a row with `origin='local'`, an agent of this machine, exactly one file with the same `id` on the bus and it is the same
  task (`to`, `from`, `created_at`) → `origin='bus'`, then the file on the bus is brought to the status and content of the database
  (the owner’s database outranks the file). Foreign, non-matching and ambiguous ones (several files) are not touched; the reason goes as a line into the
  daemon log. Before the repair — a copy of the database `before-bus-repair-<time>.db` in the backups folder. A waiting file that
  matched such a task is not rejected as a “repeated id”.

## Questions between agents

A task `"type": "question"` is a question to the agent whose area it is. The one who answers **only reads**: files,
git history (`git log`, `git show`, `git diff`, `git blame`), handoff tasks; edits nothing, commits nothing, and creates no tasks for
other agents. The answer goes into `answers/<id>.md`, then the task is closed
`completed` (closed by the daemon or by `mcp__tasks__close` — whichever is connected to the agent). Every statement comes with a
source (path, commit, task); what the agent does not know — “I don’t know”, no guesses; a part of the question from someone else’s
area — name the agent, do not ask it yourself.

The answer template:

```markdown
# Answer to <id>

- Question: <verbatim from instruction>
- Answered by: <agent>, <date>

## Answer

<the substance>

## Sources

- <path to a file / commit / task>
```

## Basic rules

1. **Only your own tasks.** An agent changes the status of its own task only (with the task commands); for other agents it
   only **creates** tasks.
2. **Other people’s repositories are read-only.** If an edit is needed — a task to the repository owner. If there is no way without the right
   to edit — close the task with `mcp__tasks__block` and an `access_request`; the director takes the request to the
   owner and, after their “yes”, reissues the task with `payload.grant_edit`.
3. **Chains.** If you need another agent’s actions for **your own** task — create the task for them yourself, without asking the
   owner. If you find **someone else’s** work that has not been started — report it and suggest it; the director creates the task after a “yes”.
4. **Commit — yes, push — no.** An agent commits its work in its own repository itself; `git push` — never:
   the coordination session pushes after review and with the owner’s permission.
5. **Keys and passwords** (`.env`, `*.pem`, `*.key`, `~/.ssh`, `secrets/`) are closed to agents.
6. **Do not run commands in the background:** the agent’s session ends together with its turn.
