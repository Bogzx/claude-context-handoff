"""Offline tests for hooks/context-handoff-agy.py."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_context_handoff import PANE, herdr_stub, prompts  # noqa: F401 a fixture

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "context-handoff-agy.py"


@pytest.fixture
def agy(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("context_handoff_agy", HOOK)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m.h, "ROOT", tmp_path / "handoffs")
    monkeypatch.setattr(m.h, "IN_HERDR", False)
    monkeypatch.setattr(m, "agy_pid", lambda: 42)
    m.args = ["agy"]
    monkeypatch.setattr(m.orch_os, "argv", lambda pid: m.args)
    return m


def call(m, tmp_path, event, tokens, session="c1", **extra):
    log = tmp_path / "antigravity-cli" / "transcript_full.jsonl"
    log.parent.mkdir(exist_ok=True)
    log.write_text(json.dumps({"source": "MODEL", "input_tokens": 1000, "model": "gemini-x",
                               "cache_read_tokens": tokens - 1000}) + "\n{\"source\": \"USER\"}\n")
    return m.handle(event, {"conversationId": session, "rootConversationId": session, "cwd": "/w",
                            "transcriptPath": str(log), **extra})


def test_a_session_from_the_notice_to_the_next_context(agy, tmp_path):
    assert call(agy, tmp_path, "SessionStart", 2000) == {}
    assert call(agy, tmp_path, "PreInvocation", 399_000) == {}
    step = call(agy, tmp_path, "PreInvocation", 401_000)["injectSteps"][0]
    assert "past the 400K handoff threshold" in step["systemMessage"]["systemMessage"]
    assert call(agy, tmp_path, "PreInvocation", 402_000) == {}  # once per stage
    assert call(agy, tmp_path, "Stop", 402_000, terminationReason="USER_CANCELED") == {}
    out = call(agy, tmp_path, "Stop", 402_000)
    assert out["decision"] == "continue" and "has not been written" in out["reason"]
    lineage = next((tmp_path / "handoffs" / "w").iterdir())
    (lineage / "handoff.md").write_text("the handoff text")
    with open(lineage / "decisions.md", "a") as f:
        f.write("- D1 something\n")
    with open(lineage / "in-force.md", "a") as f:
        f.write("- D1 something\n")
    assert call(agy, tmp_path, "Stop", 403_000) == {}
    # /clear: a second conversation in the same process gets the handoff
    out = call(agy, tmp_path, "SessionStart", 2000, session="c2")
    assert "the handoff text" in out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert (lineage / "gen-01.md").exists()


def test_compaction_arms_the_notice_again(agy, tmp_path):
    assert call(agy, tmp_path, "PreInvocation", 401_000)
    call(agy, tmp_path, "PreInvocation", 30_000)
    assert call(agy, tmp_path, "PreInvocation", 401_000)["injectSteps"]


def test_what_is_not_an_interactive_agy_session_is_left_alone(agy, tmp_path):
    assert call(agy, tmp_path, "PreInvocation", 500_000, rootConversationId="parent") == {}
    assert call(agy, tmp_path, "PreInvocation", 500_000,
                transcriptPath="/h/.gemini/antigravity/brain/c1/transcript.jsonl") == {}
    agy.args = ["agy", "--model", "x", "-p", "review this"]
    assert call(agy, tmp_path, "PreInvocation", 500_000) == {}


def test_the_relaunch_keeps_the_flags_and_drops_the_conversation(agy):
    argv = ["--dangerously-skip-permissions", "--add-dir", "/x", "-r", "c1", "--effort=high",
            "--model", "old", "-i", "first prompt", "--new-project", "stray"]
    assert agy.relaunch_args(argv, "gemini-x") == [
        "--dangerously-skip-permissions", "--add-dir", "/x", "--model", "gemini-x"]


@pytest.fixture
def takeover(agy, herdr_stub, monkeypatch):  # noqa: F811
    """The job agy's Stop hook starts for a written handoff, and the stub herdr around it."""
    monkeypatch.setattr(agy.h, "IN_HERDR", True)
    monkeypatch.setenv("HERDR_PANE_ID", PANE)
    monkeypatch.delenv("HERDR_BIN_PATH", raising=False)
    monkeypatch.setattr(agy.h.time, "sleep", lambda seconds: None)
    started = []
    monkeypatch.setattr(agy.orch_os, "spawn_detached", lambda command, **kw: started.append(command))
    agy.args = ["/bin/agy", "--dangerously-skip-permissions", "-r", "old"]
    lineage = agy.h.new_lineage(agy.h.ROOT / "w", "c1")
    (lineage / "handoff.md").write_text("STATE\n")
    (agy.h.ROOT / "state").mkdir()  # the stub's new agent writes there
    assert agy.start_respawn({"pid": os.getpid(), "session_id": "c1", "model": "gemini-x"}, lineage, "")
    [command] = started
    assert command[1].endswith("context-handoff.py") and command[2] == "--respawn"
    return json.loads(command[3])


def test_a_takeover_starts_agy_again_in_the_pane(agy, takeover, herdr_stub):  # noqa: F811
    calls, _ = herdr_stub
    assert agy.h.respawn(takeover) is True
    [line] = [c[3] for c in calls() if c[:2] == ["pane", "run"]]
    assert "HANDOFF_LINEAGE" in line and "claude" not in line.replace(takeover["dir"], "").lower()
    for part in ("/bin/agy", "--dangerously-skip-permissions", "--model", "gemini-x"):
        assert part in line
    assert "old" not in line.split("agy", 1)[1].split()
    [prompt] = prompts(calls)
    assert "read_file tool" in prompt and "gen-01.md" in prompt


def test_a_takeover_types_nothing_at_an_agy_dialog(agy, takeover, herdr_stub, monkeypatch):  # noqa: F811
    calls, configure = herdr_stub
    configure(new="idle", screen="> Yes, I trust this folder\n  ↑/↓ Navigate · enter Confirm\nmy status")
    clock = iter(range(0, 10 ** 6, 10))
    monkeypatch.setattr(agy.h.time, "time", lambda: float(next(clock)))
    assert agy.h.respawn(takeover) is False
    assert prompts(calls) == []
    events = [json.loads(x) for x in (agy.h.ROOT / "events.jsonl").read_text().splitlines()]
    assert [e["kind"] for e in events] == ["respawn-dialog", "respawn-failed"]


@pytest.mark.parametrize("ours", [True, False])
def test_a_retry_prompts_only_the_agy_its_takeover_started(agy, takeover, herdr_stub,  # noqa: F811
                                                           monkeypatch, ours):
    calls, configure = herdr_stub
    configure(prompt_starts=False, no_session=True)
    assert agy.h.respawn(takeover) is False
    configure(no_session=True)
    record = json.loads(agy.h.takeover_path(PANE).read_text())
    assert record["agent"] == "agy" and record["tries"] == 1
    monkeypatch.setattr(agy.orch_os, "started_for",
                        lambda *a: ours and a == ("agy", PANE, takeover["dir"]))
    before = len(prompts(calls))
    assert agy.h.respawn(dict(record, retry=True)) is ours
    assert len(prompts(calls)) - before == ours


def test_installing_keeps_other_hooks_and_removing_leaves_them(tmp_path):
    config = tmp_path / ".gemini" / "config"
    config.mkdir(parents=True)
    (tmp_path / ".gemini" / "antigravity-cli").mkdir()
    (tmp_path / ".claude").mkdir()
    own = {"mine": {"Stop": [{"command": "x"}]}}
    (config / "hooks.json").write_text(json.dumps(own))

    def install(*args):
        subprocess.run([sys.executable, str(HOOK.with_name("context-handoff-install.py")), *args],
                       check=True, capture_output=True,
                       env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
        return json.loads((config / "hooks.json").read_text())
    install()
    now = install()  # again: nothing is doubled
    assert now["mine"] == own["mine"] and set(now) == {"mine", "context-handoff"}
    assert set(now["context-handoff"]) == {"SessionStart", "PreInvocation", "Stop"}
    assert "context-handoff-agy.py" in now["context-handoff"]["Stop"][0]["command"]
    assert install("--remove") == own
