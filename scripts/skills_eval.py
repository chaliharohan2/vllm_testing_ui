#!/usr/bin/env python3
"""Behaviour scenarios for skills against a running agent server and a real model.

    .venv/bin/python scripts/skills_eval.py --model <model-id> [--server s1] [--only 1,4] [--url http://127.0.0.1:8787]

Start the app first (`npm run dev`). The vLLM API key is the one the agent server already uses
(VLLM_API_KEY in .env, or --api-key). Every scenario runs in a fresh chat and prints, per message,
the tool calls in order (so you can see which skills loaded and at which step) and the answer.
The skills folder needs the example skills `csv-summary` and `pirate-voice` (see README).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import tempfile
from pathlib import Path

import aiohttp

CSV_ROWS = [("name", "age", "city"), ("Ann", "31", "Pune"), ("Bob", "", "Delhi"), ("Cy", "45", ""),
            ("Di", "28", "Pune")]

# (id, title, [step, ...]); a step is a message, or ("unpin", skill) to click the chip's x
SCENARIOS = [
    (1, "task matching one skill", ["Give me a summary of data.csv"]),
    (2, "task matching no skill", ["What is the capital of France? One word."]),
    (3, "task needing two skills", ["Summarize data.csv, and write your answer in pirate style."]),
    (4, "skill whose instructions say to run a script", ["Profile data.csv for me."]),
    (5, "skill pointing to a reference file", ["Summarize data.csv. Some columns have blanks: how should I treat them?"]),
    (6, "skill with an asset/template", ["Summarize data.csv and write it up as a report file report.md using the skill's template."]),
    (7, "follow-up matching a different skill, earlier stays pinned",
     ["Summarize data.csv", "Now tell me a joke about it in pirate style."]),
    (8, "same skill needed again later", ["Summarize data.csv", "Summarize data.csv again but only the age column."]),
    (9, "unpin, then an unrelated task",
     ["Tell me a joke in pirate style.", ("unpin", "pirate-voice"), "What is 12 times 12?"]),
    (10, "unpin, then a task matching it again",
     ["Tell me a joke in pirate style.", ("unpin", "pirate-voice"), "Another joke, pirate style please."]),
]


async def run_message(session: aiohttp.ClientSession, args, chat_id, workdir, text):
    body = {"chatId": chat_id, "message": {"content": text}, "tools": ["skills", "files", "bash"],
            "workdir": str(workdir), "maxSteps": args.max_steps,
            "settings": {"server": args.server, "model": args.model, "apiKey": args.api_key,
                         "temperature": 0.2, "maxTokens": 4096, "enableThinking": False,
                         "systemPrompt": "You are a helpful assistant."}}
    answer, step_log, chat = "", [], chat_id
    async with session.post(f"{args.url}/api/chat", json=body) as response:
        if response.status >= 400:
            raise SystemExit(f"HTTP {response.status}: {await response.text()}")
        async for raw in response.content:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            kind = event["type"]
            if kind == "start":
                chat = event["chat_id"]
            elif kind == "text":
                answer += event["text"]
            elif kind == "tool_start":
                shown = json.dumps(event["args"], ensure_ascii=False)
                step_log.append(f"{event['name']} {shown[:110]}")
            elif kind == "tool_end" and not event["ok"]:
                step_log.append(f"   ! {event['summary']}")
            elif kind == "skills" and event["pinned"]:
                step_log.append(f"   pinned: {event['pinned']}")
            elif kind == "error":
                step_log.append(f"   ERROR {event['message']}")
    return chat, step_log, answer.strip()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--server", default="", help="server id from /api/servers (s0, s1, ...)")
    parser.add_argument("--url", default="http://127.0.0.1:8787")
    parser.add_argument("--api-key", default=os.environ.get("VLLM_API_KEY", ""))
    parser.add_argument("--only", default="", help="comma-separated scenario numbers")
    parser.add_argument("--max-steps", type=int, default=20)
    args = parser.parse_args()
    wanted = {int(n) for n in args.only.split(",") if n.strip()}

    workdir = Path(tempfile.mkdtemp(prefix="skills-eval-"))
    with open(workdir / "data.csv", "w", newline="") as handle:
        csv.writer(handle).writerows(CSV_ROWS)

    timeout = aiohttp.ClientTimeout(total=900)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for number, title, steps in SCENARIOS:
            if wanted and number not in wanted:
                continue
            print(f"\n=== {number}. {title}")
            chat_id = None
            for step in steps:
                if isinstance(step, tuple):
                    async with session.delete(f"{args.url}/api/chats/{chat_id}/skills/{step[1]}") as r:
                        print(f"  [unpin {step[1]}] -> {(await r.json()).get('pinned')}")
                    continue
                chat_id, step_log, answer = await run_message(session, args, chat_id, workdir, step)
                print(f"  > {step}")
                for number_, entry in enumerate(step_log, 1):
                    print(f"    {number_:2}. {entry}")
                print(f"    answer: {' '.join(answer.split())[:300]}")
    print(f"\nworking folder: {workdir}")


if __name__ == "__main__":
    asyncio.run(main())
