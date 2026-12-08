"""SKILL.md skills: discovery, the system-prompt sections and the pinned-skill state of one turn.

All skills live in one global folder (``SKILLS_DIR``, default ``~/.vllm_ui/skills``). The model sees
a catalog of every skill (name and description), calls ``load_skill`` when a task matches, and the
skill's full instructions are then pinned at the end of the system prompt until the user unpins
them in the UI. Pinned names are stored with the chat; skills are discovered again at the start of
every message, so edits take effect on the next message.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml

from agent_server.tools.base import ToolSpec

log = logging.getLogger("agent.skills")

DEFAULT_SKILLS_DIR = "~/.vllm_ui/skills"
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n(.*))?\Z", re.S)
MAX_LISTED_FILES = 50
IGNORED_PARTS = {"__pycache__", "node_modules"}


def skills_dir() -> Path:
    """The one global skills folder, absolute (``SKILLS_DIR`` in .env, read on every call)."""
    return Path(os.environ.get("SKILLS_DIR", "").strip() or DEFAULT_SKILLS_DIR).expanduser().resolve()


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    dir: Path                 # absolute path to the skill folder
    body: str                 # SKILL.md with the frontmatter removed
    files: tuple[str, ...]    # bundled files, relative to dir (SKILL.md excluded)

    @property
    def tokens(self) -> int:
        """Rough size of the instructions in tokens (about four characters each)."""
        return len(self.body) // 4


@dataclass(frozen=True)
class Skipped:
    path: str
    reason: str


@dataclass
class Discovery:
    root: Path
    skills: dict[str, Skill] = field(default_factory=dict)
    skipped: list[Skipped] = field(default_factory=list)

    @property
    def exists(self) -> bool:
        return self.root.is_dir()


def split_frontmatter(text: str) -> tuple[dict, str]:
    m = FRONTMATTER_RE.match(text.lstrip("\ufeff"))
    if not m:
        raise ValueError("SKILL.md must start with YAML frontmatter between '---' lines")
    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter is not a key: value mapping")
    return meta, (m.group(2) or "").strip()


def list_bundled_files(skill_dir: Path) -> tuple[str, ...]:
    files = []
    for p in sorted(skill_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(skill_dir)
        if rel.as_posix() == "SKILL.md":
            continue
        if any(part.startswith(".") or part in IGNORED_PARTS for part in rel.parts):
            continue
        files.append(rel.as_posix())
    return tuple(files)


def discover_skills(root: Path | None = None) -> Discovery:
    """Scan root/<skill-name>/SKILL.md. A skill that breaks a rule is skipped and recorded, never half-loaded."""
    found = Discovery(root=(root or skills_dir()).resolve())
    if not found.root.is_dir():
        log.warning("Skills folder %s does not exist", found.root)
        return found
    for skill_md in sorted(found.root.glob("*/SKILL.md")):
        if skill_md.parent.name.startswith("."):
            continue
        skill_dir = skill_md.parent.resolve()
        try:
            meta, body = split_frontmatter(skill_md.read_text(encoding="utf-8"))
            name = str(meta.get("name") or "").strip()
            description = " ".join(str(meta.get("description") or "").split())
            if len(name) > 64 or not NAME_RE.fullmatch(name):
                raise ValueError(f"invalid name {name!r} (lowercase letters, digits, hyphens; max 64)")
            if name != skill_md.parent.name:
                raise ValueError(f"name {name!r} does not match folder name {skill_md.parent.name!r}")
            if not description:
                raise ValueError("description is empty")
            if not body:
                raise ValueError("SKILL.md has no instructions after the frontmatter")
        except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
            reason = " ".join(str(exc).split())
            log.warning("Skipping skill %s: %s", skill_md, reason)
            found.skipped.append(Skipped(str(skill_md), reason))
            continue
        found.skills[name] = Skill(name, description, skill_dir, body, list_bundled_files(skill_dir))
    return found


# --------------------------------------------------------------------------- system prompt

SKILLS_GUIDE = """\
# Skills

Skills are folders of instructions for specific kinds of work. They describe how the user wants that work \
done. When a skill applies, follow its instructions over your own habits and defaults. The user's explicit \
requests in this conversation still come first.

## How a skill is organized

All skills are in one folder: {skills_dir}
Each skill is a subfolder with this layout:

{skills_dir}/<skill-name>/
├── SKILL.md      The main instructions. Starts with a frontmatter block (name, description) followed by the instructions.
├── scripts/      Optional. Code you RUN. You do not need to read a script before running it.
├── references/   Optional. Extra documentation. Read a file only when the instructions point to it or the task needs it.
└── assets/       Optional. Templates, fonts, images and other files used in the output. Copy them; never edit them in place.

A skill may contain other files or folders too. The full list of bundled files is shown with each active skill.

## Available skills

Only each skill's name and description are listed here. You have NOT seen their instructions yet.

<available_skills>
{catalog}
</available_skills>

## Rules for using skills

1. Whenever the user gives you a new task, including a new task later in the conversation, compare it with the descriptions in <available_skills>.
2. If one or more skills match, call load_skill for each of them BEFORE doing anything else: before other tool calls and before answering.
3. load_skill puts the skill's full instructions into <active_skills> at the end of this prompt. They stay there until the user removes them. Do not load a skill that is already in <active_skills>.
4. Follow the instructions in <active_skills> step by step. If several skills are active, follow each one for the part of the task it covers.
5. Paths inside a skill's instructions are relative to that skill's folder (the dir shown for it in <active_skills>). Convert them to absolute paths before use. Example: scripts/clean.py in a skill named <skill-name> becomes {skills_dir}/<skill-name>/scripts/clean.py
6. {run_rule}
7. {read_rule}
8. If no skill matches the task, work normally. Do not load skills that do not fit the task.
9. Never guess what a skill says. If a skill is not in <active_skills>, you do not know its instructions.
10. Only the skills in <active_skills> are active. Earlier load_skill results in this conversation may refer to skills the user has since removed. If a later task matches a removed skill, you may load it again.
"""

RUN_RULE = ("Run a skill's scripts with the run_bash tool, using their absolute paths (for example "
            "`python3 {skills_dir}/<skill-name>/scripts/clean.py input.csv`). Write your outputs to the "
            "working directory, never inside the skills folder.")
RUN_RULE_OFF = ("The run_bash tool is turned off, so you cannot run scripts. If a skill needs a script, tell the "
                "user to turn on the Terminal tool. Write your outputs to the working directory, never inside "
                "the skills folder.")
READ_RULE = ("Read files from references/ and other bundled files with the read_file tool (list_files shows a "
             "folder), using absolute paths, only when you need them. To use an asset, copy it into the working "
             "directory first (cp with run_bash, or write_file) and edit the copy.")
READ_RULE_BASH = ("Read files from references/ and other bundled files with run_bash (for example cat), using "
                  "absolute paths, only when you need them. To use an asset, copy it into the working directory "
                  "first and edit the copy.")
READ_RULE_OFF = ("You have no tool to read skill files right now. If you need a bundled file, tell the user to "
                 "turn on the Files or Terminal tool.")


def render_catalog(catalog: dict[str, Skill]) -> str:
    return "\n".join(f"- {s.name}: {s.description}" for s in catalog.values())


def render_active_skills(pinned: dict[str, Skill]) -> str:
    if not pinned:
        return "<active_skills>\nNone. No skill is loaded.\n</active_skills>"
    blocks = []
    for s in pinned.values():
        listed = [f"- {f}" for f in s.files[:MAX_LISTED_FILES]] or ["- (none)"]
        if len(s.files) > MAX_LISTED_FILES:
            listed.append(f"- ...and {len(s.files) - MAX_LISTED_FILES} more (list {s.dir} to see them)")
        blocks.append(
            f'<skill name="{s.name}" dir="{s.dir}">\n'
            f"{s.body}\n\n"
            f"Bundled files (relative to {s.dir}):\n" + "\n".join(listed) + "\n</skill>"
        )
    return "<active_skills>\n" + "\n\n".join(blocks) + "\n</active_skills>"


# --------------------------------------------------------------------------- state of one turn

class SkillSession:
    """The catalog found at the start of a message and the skills pinned in this chat.

    ``on_change`` is called with the pinned names after every change so they can be stored with the chat.
    """

    def __init__(self, discovery: Discovery, pinned_names: Iterable[str] = (),
                 on_change: Callable[[list[str]], None] | None = None):
        self.discovery = discovery
        self.catalog = discovery.skills
        self._on_change = on_change
        self.pinned: dict[str, Skill] = {}
        self.dropped: list[str] = []
        for name in pinned_names:
            if name in self.catalog:
                self.pinned[name] = self.catalog[name]
            elif name not in self.dropped:
                self.dropped.append(name)
                log.warning("Pinned skill %r no longer exists; dropped", name)
        if self.dropped:
            self._changed()

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change(self.pinned_names())

    def pinned_names(self) -> list[str]:
        return list(self.pinned)

    def load(self, name: Any) -> tuple[str, bool, bool]:
        """Pin a skill. Returns (tool result, ok, changed)."""
        name = str(name or "").strip()
        skill = self.catalog.get(name)
        if skill is None:
            available = ", ".join(sorted(self.catalog)) or "none"
            return f"Error: there is no skill named {name!r}. Available skills: {available}.", False, False
        if name in self.pinned:
            return (f"Skill '{name}' is already active. Its instructions are in <active_skills> in the system "
                    "prompt."), True, False
        self.pinned[name] = skill
        self._changed()
        return (f"Skill '{name}' loaded. Its full instructions are now in <active_skills> at the end of the "
                f"system prompt and stay there for the rest of the conversation. Skill folder: {skill.dir}. "
                "Read the instructions now and follow them."), True, True

    def unpin(self, name: str) -> bool:
        if self.pinned.pop(name, None) is None:
            return False
        self._changed()
        return True

    def read_roots(self) -> list[Path]:
        """Folders the file-read tools may read besides the working folder."""
        return [self.discovery.root, *(s.dir for s in self.catalog.values())]

    def guide(self, tools: set[str]) -> str:
        root = str(self.discovery.root)
        run_rule = RUN_RULE if "run_bash" in tools else RUN_RULE_OFF
        read_rule = (READ_RULE if "read_file" in tools else READ_RULE_BASH if "run_bash" in tools
                     else READ_RULE_OFF)
        return SKILLS_GUIDE.format(skills_dir=root, catalog=render_catalog(self.catalog),
                                   run_rule=run_rule.format(skills_dir=root), read_rule=read_rule)

    def active_section(self) -> str:
        return f"## Active skills\n\n{render_active_skills(self.pinned)}"

    def tool_spec(self, base: ToolSpec) -> ToolSpec:
        """load_skill with its choice of names limited to the skills that exist."""
        parameters = {**base.parameters, "additionalProperties": False,
                      "properties": {"name": {**base.parameters["properties"]["name"],
                                              "enum": sorted(self.catalog)}}}
        return dataclasses.replace(base, parameters=parameters)
