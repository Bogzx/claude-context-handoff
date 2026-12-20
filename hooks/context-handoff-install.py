#!/usr/bin/env python3
"""Merge the context-handoff hooks and env into ~/.claude/settings.json (idempotent). With --remove,
take them out again. An env value that is already there is the user's, and stays. Where the
Antigravity CLI is installed, its hooks go into ~/.gemini/config/hooks.json.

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
GROUPS = {"SessionStart": "^(startup|clear|compact)$", "PostToolUse": None, "Stop": None}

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
        if any(h.get("command") == COMMAND for g in groups for h in g.get("hooks", [])):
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

# Antigravity's App and IDE read this file too: the hook itself leaves them alone.
AGY = Path.home() / ".gemini" / "config" / "hooks.json"
AGY_COMMAND = COMMAND.replace("context-handoff.py", "context-handoff-agy.py")
before = AGY.read_text(encoding="utf-8") if AGY.exists() else ""
agy = json.loads(before or "{}")
agy.pop("context-handoff", None)
if not REMOVE and (shutil.which("agy") or (Path.home() / ".gemini" / "antigravity-cli").is_dir()):
    agy["context-handoff"] = {
        event: [{"type": "command", "command": f"{AGY_COMMAND} {event}", "timeout": 20}]
        for event in ("SessionStart", "PreInvocation", "Stop")}
if agy != json.loads(before or "{}"):
    AGY.parent.mkdir(parents=True, exist_ok=True)
    if before:
        shutil.copy2(AGY, AGY.with_name(f"hooks.json.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
    if agy:
        AGY.write_text(json.dumps(agy, indent=2) + "\n", encoding="utf-8")
    else:
        AGY.unlink()
    print(f"{AGY}: updated")
