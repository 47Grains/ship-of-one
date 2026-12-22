#!/usr/bin/env python3
"""MCP-сервер `tasks` (stdio, JSON-RPC построчно): задачи агентов через taskstore.

Два режима:
  • на одну задачу (--task <id>) — его демон подключает агенту: инструменты show, close, block
    только по этой задаче, id в аргументах не принимается;
  • общий (без --task) — для управляющих: create, show, list, close, block, cancel по любой задаче.

Без внешних пакетов: протокол MCP — initialize, tools/list, tools/call, ping.
"""
import json
import sys

import taskstore
from i18n import t

PROTOCOL = "2024-11-05"

_STR = {"type": "string"}
_OBJ = {"type": "object"}


def _tool(name, desc, props, required=()):
    return {"name": name, "description": desc,
            "inputSchema": {"type": "object", "properties": props, "required": list(required)}}


def tool_defs(scoped):
    tid = {} if scoped else {"id": {**_STR, "description": t("mcp.arg.id")}}
    need = [] if scoped else ["id"]
    tools = [
        _tool("show", t("mcp.tool.show"), tid, need),
        _tool("close", t("mcp.tool.close"),
              {**tid, "status": {"type": "string", "enum": ["completed", "failed"]}, "result": _STR},
              need + ["status", "result"]),
        _tool("block", t("mcp.tool.block"),
              {**tid, "reason": _STR, "access_request": {**_OBJ, "properties": {
                  "repo": _STR, "what": _STR, "why": _STR}}}, need + ["reason"]),
    ]
    if not scoped:
        tools += [
            _tool("create", t("mcp.tool.create"), {"task": _OBJ}, ["task"]),
            _tool("list", t("mcp.tool.list"),
                  {"to": _STR, "status": _STR, "from": _STR, "since": _STR}),
            _tool("cancel", t("mcp.tool.cancel"), {**tid, "note": _STR}, need),
        ]
    return tools


class Server:
    def __init__(self, store, task_id=None):
        self.store, self.task_id = store, task_id

    def _id(self, args):
        if self.task_id:
            return self.task_id          # агент работает только со своей задачей
        if not args.get("id"):
            raise taskstore.TaskError(t("mcp.need_id"))
        return args["id"]

    def call(self, name, args):
        s = self.store
        if name == "show":
            tid = self._id(args)
            task = s.get(tid)
            if task is None:
                raise taskstore.NotFound(t("mcp.no_task", tid=tid))
            return {"task": task, "events": s.events(tid)}
        if name == "close":
            tid = self._id(args)
            s.close(tid, args.get("status"), args.get("result") or "")
            return {"ok": True, "id": tid, "status": args.get("status")}
        if name == "block":
            tid = self._id(args)
            ar = args.get("access_request")
            s.block(tid, args.get("reason") or "", ar if isinstance(ar, dict) and ar else None)
            return {"ok": True, "id": tid, "status": "blocked"}
        if self.task_id:
            raise taskstore.TaskError(t("mcp.unavailable", name=name))
        if name == "create":
            return {"ok": True, "task": s.create(args.get("task") or {})}
        if name == "list":
            rows = s.find(to=args.get("to"), status=args.get("status"), from_=args.get("from"),
                          since=args.get("since"))
            return [{"id": r["id"], "to": r.get("to"), "from": r.get("from"), "status": r.get("status"),
                     "type": r.get("type")} for r in rows]
        if name == "cancel":
            tid = self._id(args)
            s.cancel(tid, args.get("note") or "")
            return {"ok": True, "id": tid, "status": "cancelled"}
        raise taskstore.TaskError(t("mcp.unknown_tool", name=name))

    def handle(self, msg):
        """Ответ на одно сообщение JSON-RPC или None (уведомление)."""
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            return None
        if method == "initialize":
            ver = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
            res = {"protocolVersion": ver, "capabilities": {"tools": {}},
                   "serverInfo": {"name": "tasks", "version": "1"}}
        elif method == "ping":
            res = {}
        elif method == "tools/list":
            res = {"tools": tool_defs(bool(self.task_id))}
        elif method == "tools/call":
            p = msg.get("params") or {}
            try:
                out = self.call(p.get("name"), p.get("arguments") or {})
                res = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=1)}]}
            except (taskstore.TaskError, ValueError, TypeError) as exc:
                res = {"content": [{"type": "text", "text": t("mcp.error", exc=exc)}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": t("mcp.bad_method", method=method)}}
        return {"jsonrpc": "2.0", "id": mid, "result": res}


def serve(store, task_id=None, stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    srv = Server(store, task_id)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        out = srv.handle(msg)
        if out is not None:
            stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            stdout.flush()
