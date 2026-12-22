#!/usr/bin/env python3
"""Merge the context-handoff hooks and env into ~/.claude/settings.json (idempotent). With --remove,
take them out again. An env value that is already there is the user's, and stays.

Deploy or update another machine from this one:
  scp ~/.claude/hooks/context-handoff*.py HOST:.claude/hooks/ &&
    ssh HOST python3 .claude/hooks/context-handoff-install.py
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

WINDOWS = os.name == "nt"
HOOK = f"{Path.home().as_posix()}/.claude/hooks/context-handoff.py"
# Windows: no python3 to count on, and UTF-8 only if asked for. Each profile has its own settings
# there, where Linux links them to ~/.claude.
COMMAND = f'"{Path(sys.executable).as_posix()}" -X utf8 "{HOOK}"' if WINDOWS else f"python3 {HOOK}"
PROFILES = [Path.home() / ".claude"] + (
    sorted((Path.home() / ".claude-accounts").glob("acc*")) if WINDOWS else [])
# A 633K window compacts at ~600K (Claude Code keeps ~33K in reserve).
ENV = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "633000", "CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS": "400000"}
GROUPS = {"SessionStart": "^(startup|resume|clear|compact|fork)$", "PostToolUse": None, "Stop": None}
OLD_MATCHER = "^(startup|clear|compact)$"  # until 2026-12-22; an install that has it is updated

REMOVE = "--remove" in sys.argv[1:]

for profile in PROFILES:
    SETTINGS = profile / "settings.json"
    before = SETTINGS.read_text() if SETTINGS.exists() else "{}"
    settings = json.loads(before)
    env, hooks = settings.setdefault("env", {}), settings.setdefault("hooks", {})
    if REMOVE:
        for name, value in ENV.items():
            if env.get(name) == value:
                del env[name]
        for event in GROUPS:
            for group in hooks.get(event, []):
                group["hooks"] = [h for h in group.get("hooks", []) if h.get("command") != COMMAND]
            hooks[event] = [g for g in hooks.get(event, []) if g["hooks"]]
            if not hooks[event]:
                del hooks[event]
    for name, value in {} if REMOVE else ENV.items():
        env.setdefault(name, value)
    for event, matcher in () if REMOVE else GROUPS.items():
        groups = hooks.setdefault(event, [])
        ours = [g for g in groups if any(h.get("command") == COMMAND for h in g.get("hooks", []))]
        for group in ours:
            if group.get("matcher") == OLD_MATCHER:
                group["matcher"] = matcher
        if ours:
            continue
        group = {"hooks": [{"type": "command", "command": COMMAND, "timeout": 10}]}
        groups.append({"matcher": matcher, **group} if matcher else group)
    after = json.dumps(settings, indent=2) + "\n"
    if json.loads(after) == json.loads(before):
        print(f"{SETTINGS}: already up to date")
    else:
        if SETTINGS.exists():
            shutil.copy2(SETTINGS, SETTINGS.with_name(
                f"settings.json.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
        SETTINGS.write_text(after)
        print(f"{SETTINGS}: updated")
