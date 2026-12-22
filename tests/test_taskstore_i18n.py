"""Тексты хранилища задач и MCP-сервера tasks на двух языках: ключи store.* и mcp.*, подстановки совпадают."""
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolate  # noqa: E402,F401  подмена HOME/APPDATA/ORCH_* и защита от команд служб — первым

ORCH = Path(__file__).resolve().parent.parent / "orchestrator"
sys.path.insert(0, str(ORCH))

import i18n  # noqa: E402
import taskstore  # noqa: E402
import tasks_mcp  # noqa: E402

FIELD = re.compile(r"\{([a-z_]+)\}")


def catalog(lang):
    return json.loads((ORCH / "locales" / f"{lang}.json").read_text(encoding="utf-8"))


class Texts(unittest.TestCase):
    def setUp(self):
        i18n.set_lang(None)
        self.addCleanup(i18n.set_lang, None)

    def test_same_keys_and_fields(self):
        ru, en = catalog("ru"), catalog("en")
        keys = [k for k in ru if k.startswith(("store.", "mcp."))]
        self.assertTrue(keys)
        for k in keys:
            self.assertIn(k, en, k)
            self.assertEqual(sorted(FIELD.findall(ru[k])), sorted(FIELD.findall(en[k])), k)
            self.assertFalse(re.search("[Ѐ-ӿ]", en[k]), k)

    def test_validate_in_both_languages(self):
        i18n.set_lang("ru")
        self.assertEqual(taskstore.validate([]), ["задача — не объект JSON"])
        i18n.set_lang("en")
        self.assertEqual(taskstore.validate([]), ["task is not a JSON object"])

    def test_resolution_head_in_english(self):
        entry = {"by": "coo", "status": "cancelled", "task_id": "t1", "to": "dev", "note": "not needed"}
        i18n.set_lang("en")
        head = taskstore.resolution_lines(entry)[0]
        self.assertEqual(head, "DIRECTOR RESOLUTION: coo cancelled the blocked task t1 (dev) — not needed")

    def test_mcp_tools_in_english(self):
        i18n.set_lang("en")
        tools = {x["name"]: x for x in tasks_mcp.tool_defs(False)}
        self.assertEqual(tools["show"]["description"], "Show the whole task (fields, status, result) and its journal entries.")
        self.assertIn("{repo, what, why}", tools["block"]["description"])
        self.assertEqual(tools["show"]["inputSchema"]["properties"]["id"]["description"], "task id")
        i18n.set_lang("ru")
        tools = {x["name"]: x for x in tasks_mcp.tool_defs(False)}
        self.assertIn("{repo, what, why}", tools["block"]["description"])


if __name__ == "__main__":
    unittest.main()
