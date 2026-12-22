"""Типичные задания агентам демона — для снимков (tests/fixtures/prompts_ru) и их сравнения.

cases() возвращает {имя: текст}: что демон говорит агенту в типичных случаях (обычная задача, с веткой и подсказкой тестов,
с трекером, с Linear, вопрос, вопрос агента-спрашивающего, подготовка правки, Windows-подсказки). Снимки сняты ДО переноса текстов в
каталоги переводов; тест test_prompts_ru сравнивает с ними сегодняшний вывод при языке ru — расходиться может только
строка о языке общения агента (её последняя строка текста задания).
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401

ORCH = Path(__file__).resolve().parent.parent / "orchestrator"
_TMP = tempfile.TemporaryDirectory()
CO = Path(_TMP.name) / "company"
REPO = Path(_TMP.name) / "repo-coder"
for _d in (CO / "agents", CO / "shared" / "handoff" / "inbox" / "coder", CO / "shared" / "handoff" / "answers",
           CO / "orchestrator" / "runs", CO / "sho1", REPO):
    _d.mkdir(parents=True, exist_ok=True)
_ENTRY = {"name": "coder", "repo": str(REPO), "sees": []}
if os.environ.get("CASES_AGENT_LANG"):                 # язык агента в реестре (иначе — язык компании)
    _ENTRY["language"] = os.environ["CASES_AGENT_LANG"]
_SETTINGS = {"question_agents": {"asker": {"per_hour": 6, "context": "Question context."}}}
if os.environ.get("CASES_LANG"):                       # язык компании (sho1/company.json)
    _SETTINGS["language"] = os.environ["CASES_LANG"]
(CO / "sho1" / "company.json").write_text(json.dumps(_SETTINGS, ensure_ascii=False), encoding="utf-8")
(CO / "agents" / "coder.json").write_text(json.dumps(_ENTRY), encoding="utf-8")
(CO / "SCHEMA.md").write_text("# SCHEMA\n", encoding="utf-8")
os.environ["ORCH_COMPANY"] = str(CO)
os.environ["ORCH_MACHINE"] = "mac"
os.environ["ORCH_STORE"] = "files"
sys.path.insert(0, str(ORCH))
import daemon  # noqa: E402

del os.environ["ORCH_STORE"]
daemon.WINDOWS = False        # платформа зафиксирована (Mac, как у снимков): тексты не зависят от машины, где идёт тест

TASK = {"id": "20261222-120000-coo-01", "from": "coo", "to": "coder", "type": "build", "status": "processing",
        "instruction": "x", "payload": {}}
ASKER = dict(TASK, id="20261222-120001-asker-01", type="question", **{"from": "asker"})
QUESTION = dict(TASK, id="20261222-120002-coo-02", type="question")
CLAIMED = Path("/x/runs/tasks/20261222-120000-coo-01.json")


def _with(**attrs):
    """Подменить атрибуты daemon; вернуть прежние."""
    old = {k: getattr(daemon, k) for k in attrs}
    for k, v in attrs.items():
        setattr(daemon, k, v)
    return old


def _restore(old):
    for k, v in old.items():
        setattr(daemon, k, v)


def win_shell():
    f = getattr(daemon, "win_shell_hint", None)
    old = _with(WINDOWS=True)
    try:
        return f("coder") if f else "\n   Команды git запускай инструментом Bash, не PowerShell: PowerShell здесь не разрешён,\n" \
                                    "   его вызов откажут."
    finally:
        _restore(old)


def win_auto():
    f = getattr(daemon, "win_auto_hint", None)
    return f("coder") if f else daemon.WIN_AUTO_HINT


def cases():
    out = {}
    daemon.reload_registry()
    out["agent_plain"] = daemon.agent_prompt("coder", TASK, CLAIMED)
    old = _with(BRANCH={"coder": "feat-x"}, TEST_HINT={"coder": "тесты того, что менял (python3 -m pytest tests/…)"})
    try:
        out["agent_branch_tests"] = daemon.agent_prompt("coder", TASK, CLAIMED)
    finally:
        _restore(old)
    old = _with(tracker_token=lambda a: "tok", linear_on=lambda: True)
    try:
        out["agent_tracker_linear"] = daemon.agent_prompt("coder", TASK, CLAIMED)
    finally:
        _restore(old)
    old = _with(tracker_token=lambda a: "tok", linear_on=lambda: False)
    try:
        out["agent_tracker"] = daemon.agent_prompt("coder", TASK, CLAIMED)
    finally:
        _restore(old)
    old = _with(tracker_token=lambda a: None, linear_on=lambda: True)
    try:
        out["agent_linear"] = daemon.agent_prompt("coder", TASK, CLAIMED)
    finally:
        _restore(old)
    old = _with(WINDOWS=True)
    try:
        out["win_close_hint"] = daemon.win_close_hint(TASK) if "agent" not in daemon.win_close_hint.__code__.co_varnames \
            else daemon.win_close_hint(TASK, "coder")
    finally:
        _restore(old)
    out["win_shell_hint"] = win_shell()
    out["win_auto_hint"] = win_auto()
    out["git_c_hint"] = daemon.git_c_hint("coder", [Path("/p/a"), Path("/p/b")])
    out["prepare_plain"] = daemon.prepare_prompt("coder", TASK, CLAIMED)
    old = _with(EXTRA_READ_DIRS={"coder": [Path("/p/a")]})
    try:
        out["prepare_git_c"] = daemon.prepare_prompt("coder", TASK, CLAIMED)
        out["question_git_c"] = daemon.question_prompt("coder", QUESTION, CLAIMED)
    finally:
        _restore(old)
    out["question_plain"] = daemon.question_prompt("coder", QUESTION, CLAIMED)
    old = _with(linear_on=lambda: True)
    try:
        out["question_asker_linear"] = daemon.question_prompt("coder", ASKER, CLAIMED)
    finally:
        _restore(old)
    out["question_asker"] = daemon.question_prompt("coder", ASKER, CLAIMED)
    return out
