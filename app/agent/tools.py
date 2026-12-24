"""Tools the agent can call.

* search_policies runs locally against the pgvector knowledge base.
* Every other tool is a call to the MCP server (app/mcp_server/server.py) over stdio.

Identity binding: the MCP tools take an employee_id argument, but the LLM is shown schemas
WITHOUT that argument. The agent injects employee_id from the signed-in session on every
call, so a prompt like "use employee_id E1002" cannot reach another person's records.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ..rag.store import PolicyStore

# MCP tool name -> name the LLM sees (reads as "my ...", which is what it is).
LLM_NAMES = {
    "get_employee_profile": "get_my_profile",
    "get_leave_balance": "get_my_leave_balance",
    "list_assets": "list_my_assets",
    "list_tickets": "list_my_tickets",
    "create_ticket": "create_ticket",
}
MCP_NAMES = {v: k for k, v in LLM_NAMES.items()}

SEARCH_TOOL = {
    "name": "search_policies",
    "description": "Search Kestrel's HR and IT policy documents. Returns numbered passages with their source.",
    "parameters": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "What to look up, in plain words."}},
        "required": ["query"],
    },
}


class MCPToolbox:
    """Keeps one stdio session to the MCP server open for the app's lifetime."""

    def __init__(self, database_url: str):
        self.database_url = database_url
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None
        self.llm_schemas: list[dict] = []

    async def start(self) -> None:
        env = {**os.environ, "SAHAYAK_DATABASE_URL": self.database_url}
        root = Path(__file__).resolve().parents[2]
        params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server.server"],
                                       env=env, cwd=str(root))
        self._stack = AsyncExitStack()
        read, write = await self._stack.enter_async_context(stdio_client(params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        listed = await self.session.list_tools()
        self.llm_schemas = [self._strip_identity(t) for t in listed.tools if t.name in LLM_NAMES]

    async def close(self) -> None:
        if self._stack:
            await self._stack.aclose()

    @staticmethod
    def _strip_identity(tool: Any) -> dict:
        schema = copy.deepcopy(getattr(tool, "input_schema", None) or tool.inputSchema)
        schema.pop("title", None)
        props = schema.get("properties", {})
        props.pop("employee_id", None)
        for p in props.values():
            p.pop("title", None)
        schema["required"] = [r for r in schema.get("required", []) if r != "employee_id"]
        if not schema["required"]:
            schema.pop("required")
        return {"name": LLM_NAMES[tool.name], "description": tool.description or "", "parameters": schema}

    async def call(self, llm_name: str, args: dict, employee_id: str) -> dict:
        assert self.session is not None, "MCP toolbox not started"
        mcp_name = MCP_NAMES[llm_name]
        # Drop anything the model tried to pass as identity, then bind the real one.
        clean = {k: v for k, v in (args or {}).items() if k not in ("employee_id", "employeeId", "id")}
        clean["employee_id"] = employee_id
        res = await self.session.call_tool(mcp_name, clean)
        text = "".join(getattr(c, "text", "") for c in (res.content or []))
        if getattr(res, "is_error", False) or getattr(res, "isError", False):
            return {"error": text[:300] or "tool failed"}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"result": text}


@dataclass
class Toolbelt:
    """What one agent turn can use: the KB, the MCP toolbox and the signed-in employee."""

    store: PolicyStore
    mcp: MCPToolbox
    employee_id: str
    top_k: int = 4

    @property
    def schemas(self) -> list[dict]:
        return [SEARCH_TOOL, *self.mcp.llm_schemas]

    async def run(self, name: str, args: dict, sources: list[dict]) -> dict:
        """Execute one tool call. search_policies appends passages to `sources` (turn-wide numbering)."""
        if name == "search_policies":
            query = str((args or {}).get("query", ""))[:300]
            hits = await self.store.search(query, k=self.top_k)
            passages = []
            for h in hits:
                existing = next((s for s in sources if s["chunk_id"] == h.chunk_id), None)
                if existing is None:
                    existing = {
                        "n": len(sources) + 1,
                        "chunk_id": h.chunk_id,
                        "doc": h.doc,
                        "title": h.title,
                        "section": h.section,
                        "text": h.content,
                        "score": round(h.vector_score, 3),
                    }
                    sources.append(existing)
                passages.append(
                    {"n": existing["n"], "source": f"{h.title} > {h.section}", "text": h.content}
                )
            return {"passages": passages}
        if name in MCP_NAMES:
            return await self.mcp.call(name, args, self.employee_id)
        return {"error": f"unknown tool {name}"}
