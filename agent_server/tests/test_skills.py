import json
from pathlib import Path

import pytest

from agent_server.agent import run_turn
from agent_server.app import build_app
from agent_server.llm import LLMResponse
from agent_server.skills import MAX_LISTED_FILES, SkillSession, discover_skills, render_active_skills
from agent_server.tools import files

from .conftest import call
from .test_app import sse_events


def make_skill(root: Path, name: str, description: str = "Use when testing.", body: str = "# Steps\n1. Do it.",
               files: dict[str, str] | None = None) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n")
    for rel, content in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return folder


@pytest.fixture
def skills_root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "skills"
    root.mkdir()
    monkeypatch.setenv("SKILLS_DIR", str(root))
    return root


# --------------------------------------------------------------------------- discovery

def test_valid_skill_is_discovered_with_its_files(skills_root):
    make_skill(skills_root, "data-analysis", files={"scripts/clean.py": "x", "references/charts.md": "y"})
    found = discover_skills()
    skill = found.skills["data-analysis"]
    assert found.skipped == [] and skill.body.startswith("# Steps")
    assert skill.dir == (skills_root / "data-analysis").resolve()
    assert skill.files == ("references/charts.md", "scripts/clean.py")


@pytest.mark.parametrize("text, reason", [
    ("# no frontmatter\nbody", "frontmatter"),
    ("---\nname: Bad_Name\ndescription: d\n---\nbody", "invalid name"),
    ("---\nname: other\ndescription: d\n---\nbody", "does not match folder"),
    ("---\nname: case\ndescription: ''\n---\nbody", "description is empty"),
    ("---\nname: case\ndescription: d\n---\n", "no instructions"),
    ("---\n- a\n- b\n---\nbody", "mapping"),
    ("---\nname: [unclosed\n---\nbody", "while"),
])
def test_invalid_skills_are_skipped_with_a_reason(skills_root, text, reason):
    (skills_root / "case").mkdir()
    (skills_root / "case" / "SKILL.md").write_text(text)
    make_skill(skills_root, "good-one")
    found = discover_skills()
    assert list(found.skills) == ["good-one"]
    assert len(found.skipped) == 1 and reason in found.skipped[0].reason
    assert found.skipped[0].path.endswith("case/SKILL.md")


def test_overlong_name_is_skipped(skills_root):
    name = "a" * 65
    make_skill(skills_root, name)
    assert discover_skills().skills == {} and "invalid name" in discover_skills().skipped[0].reason


def test_bundled_files_skip_skill_md_hidden_and_pycache_and_are_capped(skills_root):
    folder = make_skill(skills_root, "many", files={"scripts/a.py": "1", "scripts/__pycache__/a.pyc": "2",
                                                    ".hidden": "3", "scripts/keep.py": "4"})
    (folder / ".git").mkdir()
    (folder / ".git" / "config").write_text("x")
    assert discover_skills().skills["many"].files == ("scripts/a.py", "scripts/keep.py")
    for i in range(MAX_LISTED_FILES + 5):
        (folder / f"f{i:03}.txt").write_text("x")
    rendered = render_active_skills({"many": discover_skills().skills["many"]})
    assert "...and 7 more" in rendered and rendered.count("\n- ") == MAX_LISTED_FILES + 1


def test_multiline_description_is_collapsed(skills_root):
    folder = skills_root / "wrapped"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: wrapped\ndescription: >\n  Use when the first\n  line wraps.\n---\nbody")
    assert discover_skills().skills["wrapped"].description == "Use when the first line wraps."


def test_missing_folder_gives_an_empty_result(tmp_path):
    found = discover_skills(tmp_path / "nope")
    assert found.skills == {} and not found.exists


# --------------------------------------------------------------------------- session

def test_load_repeat_unpin_reload_and_unknown(skills_root):
    make_skill(skills_root, "alpha")
    make_skill(skills_root, "beta")
    saved = []
    session = SkillSession(discover_skills(), on_change=saved.append)

    message, ok, changed = session.load("nope")
    assert not ok and not changed and "alpha, beta" in message
    message, ok, changed = session.load("alpha")
    assert ok and changed and "loaded" in message and str(session.catalog["alpha"].dir) in message
    message, ok, changed = session.load("alpha")
    assert ok and not changed and "already active" in message
    session.load("beta")
    assert saved == [["alpha"], ["alpha", "beta"]]
    assert session.unpin("alpha") and not session.unpin("alpha")
    assert saved[-1] == ["beta"]
    _, _, changed = session.load("alpha")
    assert changed and session.pinned_names() == ["beta", "alpha"]


def test_restoring_drops_skills_that_no_longer_exist(skills_root):
    make_skill(skills_root, "alpha")
    saved = []
    session = SkillSession(discover_skills(), ["alpha", "gone", "gone"], on_change=saved.append)
    assert session.pinned_names() == ["alpha"] and session.dropped == ["gone"] and saved == [["alpha"]]


def test_prompt_sections(skills_root):
    make_skill(skills_root, "alpha", description="Use when alpha.", body="Run scripts/a.py",
               files={"scripts/a.py": "print(1)"})
    session = SkillSession(discover_skills())
    guide = session.guide({"run_bash", "read_file"})
    assert "- alpha: Use when alpha." in guide and str(skills_root.resolve()) in guide
    assert "run_bash tool" in guide and "read_file tool" in guide
    assert "turned off" in session.guide(set()) and "no tool to read" in session.guide(set())
    assert "None. No skill is loaded." in session.active_section()
    session.load("alpha")
    active = session.active_section()
    assert f'<skill name="alpha" dir="{skills_root.resolve()}/alpha">' in active
    assert "Run scripts/a.py" in active and "- scripts/a.py" in active
    assert "name: alpha" not in active  # frontmatter is not part of the instructions


def test_tool_enum_lists_only_existing_skills(skills_root):
    from agent_server.tools import TOOLS

    make_skill(skills_root, "alpha")
    make_skill(skills_root, "beta")
    spec = SkillSession(discover_skills()).tool_spec(TOOLS["load_skill"])
    assert spec.schema()["function"]["parameters"]["properties"]["name"]["enum"] == ["alpha", "beta"]
    assert "enum" not in TOOLS["load_skill"].parameters["properties"]["name"]  # the shared spec is untouched


# --------------------------------------------------------------------------- the agent loop

async def turn(env, fake_llm, replies, groups=("skills", "files", "bash"), history=None):
    fake = fake_llm(replies)
    events = []

    async def emit(event):
        events.append(event)

    env.skills = SkillSession(discover_skills(), on_change=lambda names: env.db.set_pinned_skills(env.chat_id, names))
    done = await run_turn(env, list(groups), "Be brief.", history or [], {"role": "user", "content": "go"}, emit)
    return fake, events, done


def tool_names(request):
    return {t["function"]["name"] for t in request["tools"]}


async def test_loaded_skill_reaches_the_very_next_model_call(env, fake_llm, skills_root):
    make_skill(skills_root, "alpha", body="ALPHA-INSTRUCTIONS")
    fake, events, done = await turn(env, fake_llm, [
        LLMResponse(tool_calls=[call("load_skill", name="alpha")]), LLMResponse(text="Done.")])
    assert done["status"] == "completed"
    first, second = (r["messages"][0]["content"] for r in fake.requests)
    assert "ALPHA-INSTRUCTIONS" not in first and "None. No skill is loaded." in first
    assert "- alpha: Use when testing." in first
    assert "ALPHA-INSTRUCTIONS" in second and second.rstrip().endswith("</active_skills>")
    assert second.index("<available_skills>") < second.index("<active_skills>")
    # the tool result is a short confirmation, not a second copy of the instructions
    assert "ALPHA-INSTRUCTIONS" not in fake.requests[1]["messages"][-1]["content"]
    assert {"type": "skills", "pinned": ["alpha"]} in events
    assert env.db.get_chat(env.chat_id)["pinned_skills"] == ["alpha"]
    enum = fake.requests[0]["tools"][-1]["function"]["parameters"]["properties"]["name"]["enum"]
    assert enum == ["alpha"] and "load_skill" in tool_names(fake.requests[0])


async def test_unknown_and_repeated_loads_are_answered_without_pinning_twice(env, fake_llm, skills_root):
    make_skill(skills_root, "alpha")
    fake, _, _ = await turn(env, fake_llm, [
        LLMResponse(tool_calls=[call("load_skill", "c1", name="zzz"), call("load_skill", "c2", name="alpha"),
                                call("load_skill", "c3", name="alpha")]),
        LLMResponse(text="ok")])
    results = [m["content"] for m in fake.requests[1]["messages"] if m["role"] == "tool"]
    assert "no skill named 'zzz'" in results[0] and "loaded" in results[1] and "already active" in results[2]


async def test_unpin_between_calls_removes_the_skill_from_the_next_call(env, fake_llm, skills_root):
    make_skill(skills_root, "alpha", body="ALPHA-INSTRUCTIONS")
    replies = [LLMResponse(tool_calls=[call("load_skill", name="alpha")]),
               LLMResponse(tool_calls=[call("list_files")]), LLMResponse(text="Done.")]

    fake = fake_llm(replies)

    async def emit(event):
        if event["type"] == "tool_end" and event["name"] == "list_files":
            env.skills.unpin("alpha")  # the user clicks the chip while the turn is running

    env.skills = SkillSession(discover_skills())
    await run_turn(env, ["skills", "files"], "", [], {"role": "user", "content": "go"}, emit)
    systems = [r["messages"][0]["content"] for r in fake.requests]
    assert "ALPHA-INSTRUCTIONS" not in systems[0] and "ALPHA-INSTRUCTIONS" in systems[1]
    assert "ALPHA-INSTRUCTIONS" not in systems[2]


async def test_no_load_skill_tool_when_off_or_without_skills(env, fake_llm, skills_root):
    fake, _, _ = await turn(env, fake_llm, [LLMResponse(text="a")], groups=("files",))
    assert "load_skill" not in tool_names(fake.requests[0])
    assert "available_skills" not in fake.requests[0]["messages"][0]["content"]  # skills off: no guide

    fake, _, _ = await turn(env, fake_llm, [LLMResponse(text="a")], groups=("skills", "files"))  # folder is empty
    assert "load_skill" not in tool_names(fake.requests[0])
    assert "available_skills" not in fake.requests[0]["messages"][0]["content"]


async def test_tool_names_in_the_rules_follow_the_active_tools(env, fake_llm, skills_root):
    make_skill(skills_root, "alpha")
    fake, _, _ = await turn(env, fake_llm, [LLMResponse(text="a")], groups=("skills",))
    system = fake.requests[0]["messages"][0]["content"]
    assert "run_bash tool is turned off" in system and "no tool to read skill files" in system


async def test_subagents_do_not_get_skills(env, fake_llm, skills_root):
    make_skill(skills_root, "alpha")
    fake, _, done = await turn(env, fake_llm, [
        LLMResponse(tool_calls=[call("spawn_subagent", name="s", task="t", tools=["skills", "files"])]),
        LLMResponse(text="sub report"), LLMResponse(text="Done.")], groups=("skills", "files", "subagents"))
    assert done["status"] == "completed"
    sub_request = fake.requests[1]
    assert "load_skill" not in tool_names(sub_request)
    assert "available_skills" not in sub_request["messages"][0]["content"]


async def test_old_load_skill_call_is_refused_when_skills_are_off(env, fake_llm, skills_root):
    history = [{"role": "user", "content": "x"},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "c0", "type": "function", "function": {"name": "load_skill", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "c0", "content": "loaded"}, {"role": "assistant", "content": "ok"}]
    fake, _, _ = await turn(env, fake_llm, [LLMResponse(tool_calls=[call("load_skill", name="alpha")]),
                                            LLMResponse(text="fine")], groups=("files",), history=history)
    assert "Turned off now: load_skill" in fake.requests[0]["messages"][0]["content"]
    assert "turned off by the user" in fake.requests[1]["messages"][-1]["content"]


# --------------------------------------------------------------------------- file tools

async def test_files_can_read_but_not_write_the_skills_folder(ctx, skills_root, tmp_path):
    folder = make_skill(skills_root, "alpha", files={"references/doc.md": "line one\nline two"})
    work = tmp_path / "work"
    work.mkdir()
    ctx.workdir = work
    ctx.read_roots = SkillSession(discover_skills()).read_roots()
    target = str(folder / "references" / "doc.md")

    read = await files.read_file(ctx, {"path": target})
    assert "line two" in read.content and str(folder) in read.summary
    listing = await files.list_files(ctx, {"path": str(folder), "depth": 2})
    assert "references/" in listing.content
    with pytest.raises(files.ToolError, match="outside the working folder"):
        await files.write_file(ctx, {"path": target, "content": "x"})
    with pytest.raises(files.ToolError, match="outside the working folder"):
        await files.delete_file(ctx, {"path": target})
    with pytest.raises(files.ToolError, match="outside the working folder"):
        await files.read_file(ctx, {"path": str(tmp_path / "other.txt")})
    ctx.read_roots = []  # skills off: no access at all
    with pytest.raises(files.ToolError, match="outside the working folder"):
        await files.read_file(ctx, {"path": target})


# --------------------------------------------------------------------------- HTTP

async def test_skills_endpoint_lists_loaded_and_skipped(aiohttp_client, db, skills_root):
    make_skill(skills_root, "alpha", body="x" * 400)
    (skills_root / "broken").mkdir()
    (skills_root / "broken" / "SKILL.md").write_text("no frontmatter")
    client = await aiohttp_client(build_app(db))
    info = await (await client.get("/api/skills")).json()
    assert info["exists"] and info["dir"] == str(skills_root.resolve())
    assert info["skills"] == [{"name": "alpha", "description": "Use when testing.", "tokens": 100, "files": 0}]
    assert len(info["skipped"]) == 1 and "frontmatter" in info["skipped"][0]["reason"]


async def test_pins_persist_with_the_chat_and_can_be_unpinned(aiohttp_client, db, fake_llm, skills_root, tmp_path):
    make_skill(skills_root, "alpha", body="ALPHA-INSTRUCTIONS")
    make_skill(skills_root, "beta", body="BETA-INSTRUCTIONS")
    fake = fake_llm([LLMResponse(tool_calls=[call("load_skill", "c1", name="alpha"),
                                             call("load_skill", "c2", name="beta")]),
                     LLMResponse(text="Loaded."), LLMResponse(text="Again."), LLMResponse(text="Third.")])
    client = await aiohttp_client(build_app(db))
    body = {"message": {"content": "go"}, "tools": ["skills"], "workdir": str(tmp_path), "settings": {"model": "m"}}
    events = sse_events(await (await client.post("/api/chat", json=body)).text())
    chat_id = events[0]["chat_id"]
    assert {"type": "skills", "pinned": [], "dropped": []} in events
    assert {"type": "skills", "pinned": ["alpha", "beta"]} in events
    loaded = await (await client.get(f"/api/chats/{chat_id}")).json()
    assert loaded["chat"]["pinned_skills"] == ["alpha", "beta"]

    # a follow-up keeps both pinned without another load_skill call
    body.update(chatId=chat_id, message={"content": "more"})
    await (await client.post("/api/chat", json=body)).text()
    assert "ALPHA-INSTRUCTIONS" in fake.requests[2]["messages"][0]["content"]

    unpinned = await (await client.delete(f"/api/chats/{chat_id}/skills/alpha")).json()
    assert unpinned == {"ok": True, "pinned": ["beta"]}
    body.update(message={"content": "again"})
    await (await client.post("/api/chat", json=body)).text()
    system = fake.requests[3]["messages"][0]["content"]
    assert "ALPHA-INSTRUCTIONS" not in system and "BETA-INSTRUCTIONS" in system
    assert (await client.delete("/api/chats/nope/skills/alpha")).status == 404


async def test_pinned_skill_that_was_deleted_is_dropped_and_reported(aiohttp_client, db, fake_llm, skills_root,
                                                                    tmp_path):
    make_skill(skills_root, "alpha")
    chat = db.create_chat("t", {})
    db.set_pinned_skills(chat["id"], ["alpha", "gone"])
    fake_llm([LLMResponse(text="ok")])
    client = await aiohttp_client(build_app(db))
    events = sse_events(await (await client.post("/api/chat", json={
        "chatId": chat["id"], "message": {"content": "hi"}, "tools": ["skills"], "workdir": str(tmp_path),
        "settings": {"model": "m"}})).text())
    assert {"type": "skills", "pinned": ["alpha"], "dropped": ["gone"]} in events
    assert db.get_chat(chat["id"])["pinned_skills"] == ["alpha"]


def test_old_databases_get_the_pinned_skills_column(tmp_path):
    import sqlite3
    from agent_server.db import Database

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, settings TEXT NOT NULL DEFAULT '{}', "
                 "created_at REAL NOT NULL, updated_at REAL NOT NULL)")
    conn.execute("INSERT INTO chats VALUES ('c1', 't', '{}', 1, 1)")
    conn.commit()
    conn.close()
    assert Database(path).get_chat("c1")["pinned_skills"] == []
