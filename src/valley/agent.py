"""A headless network-ops agent: Claude drives the Valley MCP server over a real MCP session.

The server runs in this process (MCP in-memory transport), so the agent sees exactly
the tools a Claude Code or Claude Desktop user would see over HTTP. Its memory is the
graph: `recall` at the start, `remember_incident` at the end.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

import anthropic
from mcp.client.client import Client

from valley.mcp_server import INSTRUCTIONS, build_server
from valley.service import Valley

MODEL = os.environ.get("VALLEY_MODEL", "claude-opus-5-5")
MAX_TURNS = 24


def _text(result: Any) -> str:
    parts = [getattr(c, "text", "") for c in result.content]
    out = "\n".join(p for p in parts if p)
    if not out and getattr(result, "structured_content", None) is not None:
        out = json.dumps(result.structured_content, default=str)
    return out[:60_000]


async def ask(valley: Valley, question: str, log: Callable[[str], None] = print) -> str:
    server = build_server(valley)
    client = anthropic.AsyncAnthropic()
    async with Client(server) as mcp:
        listed = await mcp.list_tools()
        tools = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
            for t in listed.tools
        ]
        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        for _ in range(MAX_TURNS):
            resp = await client.beta.messages.create(
                model=MODEL,
                max_tokens=16_000,
                system=INSTRUCTIONS,
                tools=tools,
                messages=messages,
                output_config={"effort": "high"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "refusal":
                return "The model declined this request."
            if resp.stop_reason == "pause_turn":
                continue
            calls = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not calls:
                return "\n".join(b.text for b in resp.content if b.type == "text")
            results = []
            for call in calls:
                log(f"  -> {call.name}({json.dumps(call.input, default=str)[:160]})")
                r = await mcp.call_tool(call.name, call.input)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": _text(r),
                        "is_error": bool(r.is_error),
                    }
                )
            messages.append({"role": "user", "content": results})
    return "(stopped after the turn limit)"
