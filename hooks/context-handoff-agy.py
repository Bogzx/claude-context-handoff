#!/usr/bin/env python3
"""Context handoff for the Antigravity CLI (agy): SessionStart, PreInvocation and Stop hooks.

The thresholds, notices, lineage folders, decision log and takeover are context-handoff.py's,
imported from the same folder. This file translates agy's hook JSON and transcript. Not here: orch
reports, agent status for `orch`, account switching, /goal.

context-handoff-install.py registers it in ~/.gemini/config/hooks.json. Antigravity's App and IDE
read that file too, so every call that does not come from an interactive agy session does nothing.
"""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "context_handoff", Path(__file__).resolve().with_name("context-handoff.py"))
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)
orch_os = h.orch_os

h.POLICY = "Context handoff policy (configured by the user in ~/.gemini/config/hooks.json)"
h.COMPACT = 1_000_000  # agy compacts near the model's limit: 1M for its Gemini and Claude models
# agy's flags (Go style: -flag or --flag) that take a value, and those a fresh agent doesn't get:
# the old conversation, its first prompt, and the model/effort, which come from the live session.
VALUE = {"add-dir", "agent", "conversation", "r", "resume", "effort", "model", "i",
         "prompt-interactive", "hub-port", "input-format", "json-schema", "log-file", "mode",
         "output-format", "print-timeout", "project", "settings"}
DROP = {"conversation", "r", "resume", "c", "continue", "i", "prompt-interactive", "model",
        "effort", "new-project"}
HEADLESS = {"p", "print", "prompt", "hub"}


def flag(arg):
    return arg.lstrip("-").split("=", 1)[0] if arg.startswith("-") else None


def last_call(transcript):
    """(input-side tokens, model) of the latest model call in agy's transcript."""
    try:
        lines = Path(transcript).read_bytes().splitlines()
    except OSError:
        return 0, ""
    for line in reversed(lines):
        if b'"input_tokens"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("source") == "MODEL" and "input_tokens" in entry:
            return ((entry.get("input_tokens") or 0) + (entry.get("cache_read_tokens") or 0),
                    entry.get("model") or "")
    return 0, ""


def agy_pid():
    """The agy process that runs this hook."""
    pid, seen = os.getppid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        if orch_os.comm(pid) == "agy":
            return pid
        pid = orch_os.parent(pid)
    return None


def relaunch_args(argv, model):
    out, i = [], 0
    while i < len(argv):
        name = flag(argv[i])
        n = 2 if name in VALUE and "=" not in argv[i] else 1
        if name and name not in DROP:
            out += argv[i:i + n]
        i += n
    return out + (["--model", model] if model else [])


def start_respawn(data, lineage, model):
    pid = data["pid"]
    argv = orch_os.argv(pid)
    if os.environ.get("HERDR_BIN_PATH"):  # for the takeover: herdr may not be on this PATH
        os.environ["PATH"] = os.pathsep.join(
            [os.path.dirname(os.environ["HERDR_BIN_PATH"]), os.environ.get("PATH", "")])
    return h.launch({
        "agent": "agy", "pane": os.environ["HERDR_PANE_ID"], "pid": pid, "dir": str(lineage),
        "command": [argv[0], *relaunch_args(argv[1:], data.get("model") or model)],
        "env": {"HANDOFF_LINEAGE": str(lineage)}, "session": data["session_id"],
        "created": time.time()})


h.last_call, h.start_respawn = last_call, start_respawn


def session_source(pid, session):
    """agy's SessionStart doesn't say why it fired: the first conversation of an agy process is a
    startup, a later one is /clear.
    shortcut: a reused pid within 7 days reads as /clear, store the process start time if it bites"""
    seen = h.ROOT / "state" / f"agy-{pid}.json"
    first = h.load(seen).get("session")
    if first is None or first == session:
        seen.parent.mkdir(parents=True, exist_ok=True)
        seen.write_text(json.dumps({"session": session}))
        return "startup"
    return "clear"


def handle(event, raw):
    """agy's answer to one hook call."""
    session = raw.get("conversationId")
    if (not session or raw.get("rootConversationId", session) != session  # a subagent
            or "antigravity-cli" not in (raw.get("transcriptPath") or "")):  # the App or the IDE
        return {}
    pid = agy_pid()
    if not pid or HEADLESS & {flag(a) for a in orch_os.argv(pid)[1:]}:  # agy -p has no next turn
        return {}
    if event == "Stop" and raw.get("terminationReason") in ("USER_CANCELED", "ERROR"):
        return {}
    data = {"session_id": session, "transcript_path": raw["transcriptPath"], "pid": pid,
            "model": raw.get("modelName"), "stop_hook_active": raw.get("continuationActive"),
            # agy says only that something still runs, not what
            "background_tasks": [] if raw.get("fullyIdle", True) else [
                {"type": "background task", "id": "", "command": "see manage_task list"}]}
    base = h.ROOT / orch_os.project_slug(raw.get("cwd") or os.getcwd())
    state_path = h.ROOT / "state" / f"{session}.json"
    if event == "SessionStart":
        out = h.session_start(session_source(pid, session), base, state_path)
    else:
        tokens, state = last_call(raw["transcriptPath"])[0], h.load(state_path)
        if event == "PreInvocation" and "soft" in state and 0 < tokens < h.SOFT // 2:
            out = h.session_start("compact", base, state_path)  # agy compacted: re-arm
        else:
            out = h.threshold(event, data, base, state_path)
    if not out:
        return {}
    if out.get("decision") == "block":
        return {"decision": "continue", "reason": out["reason"]}
    text = (out.get("hookSpecificOutput") or {}).get("additionalContext")
    if not text:
        return {}
    text = text.replace("the Read tool", "the read_file tool")
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def main():
    out = {}
    try:
        out = handle(sys.argv[1], json.load(sys.stdin))
    except Exception as e:  # noqa: BLE001 agy ignores a failed hook silently: leave a trace
        h.ROOT.mkdir(parents=True, exist_ok=True)
        with open(h.ROOT / "respawn.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} agy {sys.argv[1]} hook FAILED: {e!r}\n")
    print(json.dumps(out))


if __name__ == "__main__":
    sys.exit(main())
