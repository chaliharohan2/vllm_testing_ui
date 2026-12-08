"""load_skill: pin a skill's instructions into the system prompt for the rest of the chat."""

from __future__ import annotations

from typing import Any

from agent_server.tools.base import ToolContext, ToolError, ToolResult, ToolSpec, obj


async def load_skill(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.skills is None:
        raise ToolError("skills are not available")
    name = str(args.get("name") or "").strip()
    message, ok, changed = ctx.skills.load(name)
    if changed:
        await ctx.emit({"type": "skills", "pinned": ctx.skills.pinned_names()})
    status = "loaded" if changed else "already active" if ok else "unknown skill"
    return ToolResult(message, ok=ok, summary=f"{name}: {status}" if name else status)


TOOLS = [
    ToolSpec(
        "load_skill", "skills",
        "Load a skill's full instructions into <active_skills> in the system prompt, where they stay for the "
        "rest of the conversation. Call this before starting any task that matches a skill in "
        "<available_skills>.",
        obj({"name": {"type": "string", "description": "Exact skill name from <available_skills>."}}, ["name"]),
        load_skill, main_only=True),
]
