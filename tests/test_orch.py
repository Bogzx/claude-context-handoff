"""Offline tests for hooks/orch.py: a fake clock and a fake herdr fleet, no real waiting."""
# ruff: noqa: DTZ001  (orch reads and prints the machine's local time, like its users)
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ORCH = Path(__file__).resolve().parent.parent / "hooks" / "orch.py"
BOSS, W1, W2 = "w1:p0", "w1:p1", "w1:p2"
T0 = datetime(2026, 11, 5, 10, 0).timestamp()


class World:
    """The fake herdr fleet, clock and outputs the orch module sees."""

    def __init__(self, orch, root):
        self.orch, self.root = orch, root
        self.t = T0
        self.agents = {}
        self.prompts = []
        self.herdr_calls = []
        self.at = []  # (time, callback): fleet changes while a wait sleeps

    def agent(self, pane, status, session=None, seq=1, change=1):
        self.agents[pane] = {"pane_id": pane, "agent_status": status, "completion_seq": seq,
                             "state_change_seq": change,
                             "agent_session": {"value": session or f"s-{pane}"}}

    def turn_end(self, pane, ago=0, bg=(), last="done", session=None):
        path = self.root / "agents" / f"{pane.replace(':', '-')}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "pane": pane, "session": session or f"s-{pane}", "event": "Stop",
            "time": self.t - ago, "last": last,
            "background_tasks": [{"type": "bash", "id": "b", "what": w} for w in bg]}))

    def sleep(self, seconds):
        self.t += seconds
        for when, callback in list(self.at):
            if self.t >= when:
                self.at.remove((when, callback))
                callback()

    def run(self, *argv):
        if argv[0] == "ask" and len(argv) == 2:  # one from before `orch ask` wanted options
            print(f"sent to the owner as {self.orch.ask(BOSS, argv[1])}")
            return 0
        return self.orch.main(["--orch", BOSS, *argv])

    def events(self):
        path = self.root / "events.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def world(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("orch", ORCH)
    orch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(orch)
    w = World(orch, tmp_path / "handoffs")
    monkeypatch.setattr(orch, "ROOT", w.root)
    monkeypatch.setattr(orch, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(orch, "now", lambda: w.t)
    monkeypatch.setattr(orch, "sleep", w.sleep)
    monkeypatch.setattr(orch, "agents", lambda: dict(w.agents))
    monkeypatch.setattr(orch, "prompt", lambda pane, text: w.prompts.append((pane, text)) or True)
    monkeypatch.setattr(orch, "herdr", lambda *a, **k: w.herdr_calls.append(a))
    monkeypatch.setattr(orch, "CONFIG", tmp_path / "config" / ".env")
    monkeypatch.setattr(orch, "_TAILNET_NAME", ["box1"])  # as if `tailscale status` said so
    monkeypatch.delenv("ORCH_NOTIFY_CMD", raising=False)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    w.agent(BOSS, "idle", seq=1)
    return w


def start_run(world, until="+8h"):
    world.run("run", "start", "--until", until, "--goal", "fix the board",
              "--workers", f"{W1}=builder,{W2}=tester")


def push_log(tmp_path, monkeypatch):
    pushed = tmp_path / "pushed.jsonl"
    script = tmp_path / "notify.py"
    script.write_text("import json, os, sys\n"
                      f"open({str(pushed)!r}, 'a').write(json.dumps("
                      "[os.environ.get('ORCH_EVENT_KIND')] + sys.argv[1:]) + '\\n')\n")
    monkeypatch.setenv("ORCH_NOTIFY_CMD", f"{sys.executable} {script}")
    return lambda: ([json.loads(x) for x in pushed.read_text().splitlines()]
                    if pushed.exists() else [])


# --- run registry ---------------------------------------------------------------------------

def test_run_start_set_stop(world, capsys):
    start_run(world)
    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert run["until"] == T0 + 8 * 3600 and run["goal"] == "fix the board"
    assert run["workers"] == {W1: {"label": "builder"}, W2: {"label": "tester"}}

    world.run("run", "set", "--add", "w1:p3=docs", "--remove", W2, "--until", "18:30")
    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert set(run["workers"]) == {W1, "w1:p3"}
    assert run["until"] == datetime(2026, 11, 5, 18, 30).timestamp()

    world.run("run", "stop")
    assert json.loads((world.root / "runs" / "w1-p0.json").read_text())["ended"] == T0
    assert [e["kind"] for e in world.events()] == ["run-start", "run-set", "run-stop"]


@pytest.mark.parametrize("text, expected", [
    ("09:00", datetime(2026, 11, 6, 9, 0)),  # already past today: tomorrow
    ("11:30", datetime(2026, 11, 5, 11, 30)),
    ("2026-11-07 08:00", datetime(2026, 11, 7, 8, 0)),
    ("+90m", datetime(2026, 11, 5, 11, 30)),
])
def test_parse_until(world, text, expected):
    assert world.orch.parse_until(text, T0) == expected.timestamp()


# --- wait -------------------------------------------------------------------------------------

def test_wait_returns_when_a_worker_finishes(world, capsys):
    start_run(world)
    world.agent(W1, "working")
    world.agent(W2, "working")

    def finish():
        world.agent(W1, "idle", seq=2)
        world.turn_end(W1, last="Task 4 is done: 3 commits, not pushed.")
    world.at.append((T0 + 300, finish))

    assert world.run("wait") == 0
    out = capsys.readouterr().out
    assert world.t < T0 + 400  # it returned on the event, not the heartbeat
    assert "EVENT idle w1:p1 builder: idle since 10:05" in out
    assert "Task 4 is done" in out
    assert "w1:p2" in out and "working" in out


def test_a_worker_waiting_on_its_own_job_is_not_finished(world, capsys):
    start_run(world)
    world.agent(W1, "idle")
    world.turn_end(W1, bg=["pytest under heavy.lock"])
    world.agent(W2, "working")

    world.run("wait", "--heartbeat", "3600", "--long-wait", "1800")

    out = capsys.readouterr().out
    assert world.t >= T0 + 1800
    assert "EVENT long-wait w1:p1 builder: idle 30m on its own job (pytest under heavy.lock)" in out


def test_an_idle_worker_is_reported_once_and_parked_ones_not_at_all(world, capsys):
    start_run(world)
    world.agent(W1, "idle", seq=5)
    world.turn_end(W1, ago=120)
    world.agent(W2, "idle", seq=3)
    world.turn_end(W2, ago=60)
    world.run("park", W2, "--reason", "waits for the deploy approval")
    capsys.readouterr()

    world.run("wait")
    out = capsys.readouterr().out
    assert world.t == T0 and "EVENT idle w1:p1" in out and "EVENT idle w1:p2" not in out
    assert "parked" in out and "waits for the deploy approval" in out

    world.run("wait", "--heartbeat", "600")  # nothing new: runs to the heartbeat
    out = capsys.readouterr().out
    assert world.t >= T0 + 600 and "heartbeat, nothing new" in out and "EVENT" not in out


def test_a_park_ends_with_the_workers_next_task(world, capsys):
    start_run(world)
    world.agent(W1, "working")
    world.agent(W2, "idle", seq=3)
    world.turn_end(W2)
    world.run("park", W2, "--reason", "nothing ready")
    world.agent(W2, "idle", seq=4)  # it was given a task and finished it
    world.turn_end(W2, last="second task done")
    capsys.readouterr()

    world.run("wait")
    assert "EVENT idle w1:p2 tester" in capsys.readouterr().out


def test_blocked_and_missing_workers(world, capsys):
    start_run(world)
    world.agent(W1, "blocked")
    world.run("wait")
    assert "EVENT blocked w1:p1" in capsys.readouterr().out

    world.agents.pop(W1)
    world.agent(W2, "working")
    world.run("wait", "--missing-grace", "180")
    out = capsys.readouterr().out
    assert world.t >= T0 + 180 and "EVENT missing w1:p1" in out


def test_a_status_from_an_earlier_session_is_ignored(world, capsys):
    start_run(world)
    world.agent(W1, "idle", session="new")
    world.turn_end(W1, bg=["old job"], session="old")  # before a /clear
    world.agent(W2, "working")

    world.run("wait")
    out = capsys.readouterr().out
    assert world.t == T0 and "EVENT idle w1:p1 builder: idle (since: not recorded)" in out


def test_wait_check_command(world, capsys, tmp_path):
    flag = tmp_path / "ci-done"
    world.at.append((T0 + 200, flag.touch))

    world.orch.main(["--orch", BOSS, "wait", "--check", f"test -e {flag} && echo green",
                     "--check-every", "60"])
    out = capsys.readouterr().out
    assert "EVENT check passed" in out and "green" in out and world.t <= T0 + 300


# --- watchdog -----------------------------------------------------------------------------------

def test_watchdog_nudges_an_idle_orchestrator_about_an_idle_worker(world):
    start_run(world)
    world.turn_end(BOSS, bg=["orch wait"])
    world.agent(W1, "idle")
    world.turn_end(W1, ago=11 * 60)
    world.agent(W2, "working")

    world.run("watchdog")

    [(pane, text)] = world.prompts
    assert pane == BOSS
    assert "w1:p1 builder idle 11m, not parked" in text and "orch park" in text
    assert "fix the board" in text

    world.sleep(5 * 60)
    world.run("watchdog")  # rate limited
    assert len(world.prompts) == 1


AGENTS_VIEW = "1 awaiting input · claude agents"


def real_prompt(world, monkeypatch, tmp_path):
    """orch.prompt as installed: the world fakes it, and its herdr records what is typed."""
    spec = importlib.util.spec_from_file_location("orch_real", ORCH)
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    typed = []

    def herdr(*args, **kw):
        typed.append(args)
        return SimpleNamespace(returncode=0, stdout=world.screen, stderr="")
    monkeypatch.setattr(real, "herdr", herdr)
    monkeypatch.setattr(real, "agents", lambda: dict(world.agents))
    return real, typed


def test_prompt_types_nothing_into_the_agents_view(world, monkeypatch, tmp_path):
    world.screen = ""
    real, typed = real_prompt(world, monkeypatch, tmp_path)
    world.agent(W1, "idle")
    world.agents[W1]["terminal_title"] = "✳ Fix the board"
    assert real.prompt(W1, "go on") is True
    assert ("agent", "prompt", W1, "go on") in typed

    del typed[:]
    for title in (AGENTS_VIEW, "claude agents"):
        world.agents[W1]["terminal_title"] = title
        assert real.prompt(W1, "go on") is False
    assert not [c for c in typed if c[:2] == ("agent", "prompt")]


def test_prompt_types_nothing_into_a_trust_question(world, monkeypatch, tmp_path):
    world.screen = " ❯ No, exit\n   Yes, I trust this folder\n\n Enter to confirm · Esc to cancel\n"
    real, typed = real_prompt(world, monkeypatch, tmp_path)
    world.agent(W1, "blocked")

    assert real.prompt(W1, "go on") is False

    assert not [c for c in typed if c[:2] == ("agent", "prompt")]


def test_watchdog_types_no_nudge_into_the_agents_view(world):
    start_run(world)
    world.turn_end(BOSS, bg=["orch wait"])
    world.agents[BOSS]["terminal_title"] = AGENTS_VIEW
    world.agent(W1, "idle")
    world.turn_end(W1, ago=11 * 60)
    world.agent(W2, "working")

    world.run("watchdog")

    assert world.prompts == []
    assert [e for e in world.events() if e["kind"] == "nudge"] == []


def test_watchdog_tells_the_orchestrator_not_to_type_into_a_workers_agents_view(world):
    start_run(world)
    world.turn_end(BOSS, bg=["orch wait"])
    world.agent(W1, "idle")
    world.agents[W1]["terminal_title"] = AGENTS_VIEW
    world.turn_end(W1, ago=11 * 60)
    world.agent(W2, "working")

    world.run("watchdog")

    [(pane, text)] = world.prompts
    assert pane == BOSS and "agents view" in text and "idle 11m" not in text


def test_wait_reports_a_worker_in_the_agents_view_once(world, capsys):
    start_run(world)
    world.agent(W1, "idle")
    world.agents[W1]["terminal_title"] = AGENTS_VIEW
    world.agent(W2, "working")

    assert world.run("wait") == 0

    out = capsys.readouterr().out
    assert "EVENT agents_view w1:p1 builder: its pane shows Claude's agents view" in out
    assert "EVENT idle" not in out


def test_spill_says_why_a_pane_in_the_agents_view_waits(world):
    agent = {"agent_status": "idle", "terminal_title": AGENTS_VIEW}
    acc = {"switch": {W1: {"account": "2", "reason": "spill", "time": 1.0, "handoff": 2.0}}}

    assert world.orch.spill_state(W1, agent, {}, acc)["reason"] == "the pane shows the agents view"


STOP_TEXT = "You've hit your weekly limit · resets 6am (Europe/Bucharest)"
TRUST_SCREEN = " ❯ No, exit\n   Yes, I trust this folder\n\n Enter to confirm · Esc to cancel\n"
PASS = 6 * 60  # watchdog passes in these tests are further apart than STOP_OVER


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def limit_at(t, text=STOP_TEXT):
    return {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
            "timestamp": stamp(t), "message": {"content": [{"type": "text", "text": text}]}}


def stopped_lead(world, *records, account="1", event="Stop", at=None):
    """A lead with an idle worker, so a nudge would go if nothing held it back."""
    start_run(world)
    world.turn_end(BOSS, bg=["orch wait"])
    status = world.root / "agents" / "w1-p0.json"
    st = json.loads(status.read_text())
    status.write_text(json.dumps(dict(st, account=account, event=event, time=at or T0 - 3600)))
    transcript(world, f"s-{BOSS}", *(records or [limit_at(T0 - 60)]))
    world.agent(W1, "idle")
    world.turn_end(W1, ago=11 * 60)
    world.agent(W2, "working")


def usage(world, account="1", **windows):
    world.root.mkdir(parents=True, exist_ok=True)
    (world.root / "usage.json").write_text(json.dumps({"accounts": {account: {
        "read_at": world.t, "windows": {n: {"used_percentage": 99, "resets_at": r}
                                        for n, r in windows.items()}}}}))


def set_status(world, **fields):
    path = world.root / "agents" / "w1-p0.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), **fields)))


def passes(world, n=1):
    for _ in range(n):
        world.run("watchdog")
        world.sleep(PASS)


def nudges(world):
    return [e for e in world.events() if e["kind"] == "nudge"]


def test_a_lead_at_its_limit_gets_one_alert_and_no_nudge(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    world.agents[BOSS]["name"] = "board"

    passes(world, 4)

    [alert] = pushed()
    assert alert[:2] == ["orch-stopped", "Orchestrator stopped: board on box1"]
    assert alert[2] == (f"board ({BOSS}): {STOP_TEXT}. "
                        "Move it to another account, or message it once the limit resets.")
    assert [e["state"] for e in world.events() if e["kind"] == "orch-stopped"] == ["limit"]
    assert world.prompts == [] and nudges(world) == []


@pytest.mark.parametrize("status", ["idle", "done", "working"])
def test_a_lead_in_the_agents_view_gets_one_alert_whatever_herdr_says(world, tmp_path, monkeypatch,
                                                                      status):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.agent(BOSS, status)
    world.agents[BOSS]["terminal_title"] = AGENTS_VIEW

    passes(world, 3)

    [alert] = pushed()
    assert alert[0] == "orch-stopped" and "agents view" in alert[2]
    assert "Open a session or leave the view in the pane on box1." in alert[2]
    assert world.prompts == []


def test_a_lead_at_the_trust_question_gets_one_alert_and_no_blocked_one(world, tmp_path,
                                                                        monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.agent(BOSS, "blocked")  # herdr calls the trust question blocked
    monkeypatch.setattr(world.orch, "screen_lines", lambda *a: TRUST_SCREEN.split("\n"))

    passes(world, 4)  # past BLOCKED_GRACE

    [alert] = pushed()
    assert alert[0] == "orch-stopped" and "folder-trust question" in alert[2]
    assert "Answer it in the pane on box1." in alert[2]
    assert [e for e in world.events() if e["kind"] == "orch-blocked"] == []


def test_the_view_decides_what_the_owner_can_do_for_a_limit_in_the_agents_view(world, tmp_path,
                                                                                monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    world.agents[BOSS]["terminal_title"] = AGENTS_VIEW

    passes(world)

    [alert] = pushed()
    assert STOP_TEXT in alert[2] and "leave the view in the pane" in alert[2]
    assert "Move it" not in alert[2]


def test_the_alert_says_when_a_move_is_already_queued(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    world.orch.save(world.root / "accounts.json", {"switch": {BOSS: {
        "account": "2", "when": "later", "reason": "limit"}}})

    passes(world)

    [alert] = pushed()
    assert alert[2].endswith("A move to account 2 is queued.") and "Move it" not in alert[2]


def test_a_lead_that_stops_again_later_gets_a_new_alert(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    passes(world)

    world.agent(BOSS, "working")
    transcript(world, f"s-{BOSS}", limit_at(T0 - 60), PROMPT, REPLY)  # the session went on
    passes(world, 2)
    assert len(pushed()) == 1

    world.agent(BOSS, "idle")
    transcript(world, f"s-{BOSS}", limit_at(T0 - 60), PROMPT, REPLY, limit_at(world.t))
    passes(world, 3)

    assert [p[0] for p in pushed()] == ["orch-stopped", "orch-stopped"]


def test_a_prompt_into_a_session_at_its_limit_is_the_same_stop(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    passes(world)

    transcript(world, f"s-{BOSS}", limit_at(T0 - 60), PROMPT, limit_at(world.t))  # a new `since`
    passes(world, 2)

    assert len(pushed()) == 1


def test_a_pass_that_misreads_a_stopped_lead_is_not_a_new_stop(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.agent(BOSS, "blocked")
    trust = TRUST_SCREEN.split("\n")
    screens = iter([trust, None, trust, None, trust])  # two reads timed out, far apart
    monkeypatch.setattr(world.orch, "screen_lines", lambda *a: next(screens))

    passes(world, 5)

    assert len(pushed()) == 1


def test_an_agent_herdr_drops_for_one_pass_is_not_a_new_stop(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    lead = world.agents[BOSS]
    passes(world)
    del world.agents[BOSS]
    passes(world)
    world.agents[BOSS] = lead
    passes(world)

    assert len(pushed()) == 1


def test_another_cause_is_a_new_stop_though_the_lead_never_went_on(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.agents[BOSS]["terminal_title"] = AGENTS_VIEW
    world.turn_end(BOSS)
    set_status(world, account="1")
    passes(world)

    transcript(world, f"s-{BOSS}", limit_at(world.t))
    passes(world, 2)

    assert len(pushed()) == 2 and STOP_TEXT in pushed()[1][2]


def test_the_agents_view_giving_way_to_the_trust_question_is_a_new_stop(world, tmp_path,
                                                                         monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.agents[BOSS]["terminal_title"] = AGENTS_VIEW
    passes(world)

    world.agent(BOSS, "blocked")  # no text and the same account: only the state differs
    monkeypatch.setattr(world.orch, "screen_lines", lambda *a: TRUST_SCREEN.split("\n"))
    passes(world, 2)

    assert ["agents view" in pushed()[0][2], "folder-trust" in pushed()[1][2]] == [True, True]
    assert len(pushed()) == 2


def test_the_limit_of_another_account_is_a_new_stop(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    passes(world)

    set_status(world, account="2", event="SessionStart", time=world.t)  # moved between two passes
    world.sleep(10)
    transcript(world, f"s-{BOSS}", limit_at(T0 - 60), limit_at(world.t))
    passes(world, 2)

    assert len(pushed()) == 2


def test_a_dry_run_alerts_nobody_and_uses_nothing_up(world, tmp_path, monkeypatch, capsys):
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)

    world.run("watchdog", "--dry-run")

    assert "would alert: Orchestrator stopped" in capsys.readouterr().out and pushed() == []
    world.run("watchdog")
    assert len(pushed()) == 1


def test_a_lead_gets_its_nudge_once_the_limits_window_has_reset(world, tmp_path, monkeypatch):
    """Nothing else wakes it: the record stays at the end of the transcript until a turn runs."""
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world)
    usage(world, seven_day=T0 + 3 * 3600)

    passes(world, 2)
    assert world.prompts == [] and len(pushed()) == 1

    world.t = T0 + 3 * 3600 + 1
    passes(world)

    assert [p for p, _ in world.prompts] == [BOSS] and len(pushed()) == 1


def test_a_reading_of_the_next_window_says_the_limit_is_over(world):
    stopped_lead(world)
    usage(world, seven_day=T0 + 7 * 86400 - 3600)  # the window it hit: began an hour ago
    world.run("watchdog")
    assert world.prompts == []

    world.sleep(2 * 3600)  # another agent on the account read the new window
    usage(world, seven_day=T0 + 7 * 86400)
    world.run("watchdog")
    assert [p for p, _ in world.prompts] == [BOSS]


@pytest.mark.parametrize("text, window, other", [
    ("You've hit your 5-hour limit · resets 3pm", "five_hour", "seven_day"),
    ("You've hit your session limit · resets 3pm", "five_hour", "seven_day"),
    ("You've hit your weekly limit · resets Nov 4, 9pm", "seven_day", "five_hour"),
])
def test_claudes_words_pick_the_window(world, text, window, other):
    stopped_lead(world, limit_at(T0 - 60, text))
    usage(world, **{window: T0 + 60, other: T0 + 3600})  # the other one still runs
    assert world.orch.view(BOSS, world.agents[BOSS], None, world.t)["limit"]
    world.t = T0 + 61
    assert world.orch.view(BOSS, world.agents[BOSS], None, world.t)["limit"] is None


@pytest.mark.parametrize("readings", [
    {},  # no reading of this account
    {"five_hour": T0 - 7200},  # of the other window
    {"seven_day": T0 - 120},  # a window that ended before the limit
], ids=["none", "other window", "older window"])
def test_a_limit_with_no_known_reset_holds(world, readings):
    stopped_lead(world)
    usage(world, **readings)
    world.run("watchdog")
    assert world.prompts == []


def test_a_limit_with_no_window_behind_it_holds(world):
    stopped_lead(world, limit_at(T0 - 60, "You've hit your Opus limit · resets 3pm"))
    usage(world, seven_day=T0 - 30, five_hour=T0 - 30)
    world.run("watchdog")
    assert world.prompts == []


def test_a_lead_resumed_since_its_limit_is_not_stopped_and_gets_its_nudge(world, tmp_path,
                                                                          monkeypatch):
    """A resume sends no prompt, so the nudge is what sets a moved lead going."""
    pushed = push_log(tmp_path, monkeypatch)
    stopped_lead(world, account="2", event="SessionStart", at=T0 - 10)

    world.run("watchdog")

    assert pushed() == [] and [p for p, _ in world.prompts] == [BOSS]


def test_a_later_turn_end_is_no_resume(world):
    stopped_lead(world, event="Stop", at=T0 - 10)
    assert world.orch.view(BOSS, world.agents[BOSS], None, world.t)["limit"]


def test_watchdog_leaves_a_working_orchestrator_and_parked_workers_alone(world):
    start_run(world)
    world.agent(W1, "idle")
    world.turn_end(W1, ago=3600)
    world.agent(BOSS, "working")
    world.run("watchdog")
    assert world.prompts == []

    world.agent(BOSS, "idle")
    world.turn_end(BOSS, bg=["orch wait"])
    world.run("park", W1, "--reason", "nothing ready until the release")
    world.agent(W2, "working")
    world.run("watchdog")
    assert world.prompts == []


def test_watchdog_wakes_an_orchestrator_that_nothing_would_wake(world):
    start_run(world)
    world.agent(W1, "idle")
    world.turn_end(W1, ago=60)  # idle only a minute
    world.agent(W2, "working")
    world.turn_end(BOSS, ago=6 * 60)  # its last turn ended with no background task

    world.run("watchdog")

    [(_, text)] = world.prompts
    assert "nothing would wake you" in text


def test_watchdog_tells_the_owner_when_nudges_are_ignored(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.turn_end(BOSS, bg=["orch wait"])
    world.agent(W1, "idle")
    world.turn_end(W1, ago=20 * 60)
    world.agent(W2, "working")

    for _ in range(4):
        world.run("watchdog")
        world.sleep(16 * 60)
        world.turn_end(BOSS, bg=["orch wait"])  # it answers each nudge but assigns nothing

    assert len(world.prompts) == 4
    [alert] = pushed()
    assert alert[0] == "orch-not-acting" and "after 3 nudges" in alert[2]
    [event] = [e for e in world.events() if e["kind"] == "orch-not-acting"]
    assert "nudges:\n- " in event["body"]  # a line per reason
    world.run("watchdog")  # backed off to hourly now
    assert len(world.prompts) == 4


def test_watchdog_alerts_when_the_orchestrator_is_gone(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)
    world.agents.pop(BOSS)
    world.agent(W1, "working")

    world.run("watchdog")
    world.sleep(6 * 60)
    world.run("watchdog")
    world.sleep(6 * 60)
    world.run("watchdog")

    assert [p[0] for p in pushed()] == ["orch-missing"]  # once
    assert world.prompts == []


def test_watchdog_ends_an_expired_run(world, tmp_path, monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world, until="+1h")
    world.agent(W1, "idle")
    world.turn_end(W1, ago=3600)
    world.sleep(3601)

    world.run("watchdog")
    world.run("watchdog")

    assert world.prompts == []
    assert [p[0] for p in pushed()] == ["run-ended"]
    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert run["ended"] == world.t


def test_watchdog_without_runs_does_nothing(world):
    world.agent(W1, "idle")
    assert world.run("watchdog") == 0
    assert world.prompts == [] and world.events() == []


# --- failed takeovers -------------------------------------------------------------------------

@pytest.fixture
def failed(world, monkeypatch):
    """A takeover that failed in W1; `failed.spawned` gets the retries, `failed.shell` is what
    herdr says of the pane: free, busy or gone."""
    lineage = world.root / "proj" / "w1-p1-x"
    lineage.mkdir(parents=True)
    (lineage / "handoff.md").write_text("STATE")
    spawned = []
    monkeypatch.setattr(world.orch.orch_os, "spawn_detached", lambda cmd, **kw: spawned.append(cmd))
    monkeypatch.setattr(world.orch, "is_claude", lambda pid: pid in (77, 78))
    monkeypatch.setattr(world.orch.orch_os, "environ",
                        lambda pid: {"HERDR_PANE_ID": W1 if pid == 77 else "w9:p9"})

    class Failed:
        path = world.root / "takeovers" / "w1-p1.json"
        shell = "free"

        def write(self, **fields):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(dict(
                {"pane": W1, "pid": 5, "dir": str(lineage), "session": f"s-{W1}", "saved": None,
                 "tries": 1, "failed": world.t - 60, "name": "builder"}, **fields)))

        def consumed(self, **fields):
            (lineage / "handoff.md").rename(lineage / "gen-01.md")
            self.write(saved=str(lineage / "gen-01.md"), **fields)

        def lineage_of(self, session):
            state = world.root / "state" / f"{session}.json"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"dir": str(lineage)}))
    f = Failed()
    f.spawned, f.lineage = spawned, lineage
    monkeypatch.setattr(world.orch, "shell_in", lambda pane: f.shell)
    return f


def test_the_watchdog_retries_a_failed_takeover_in_a_free_pane_once_at_a_time(world, failed):
    failed.write()

    world.run("watchdog")
    world.t += 300
    world.run("watchdog")  # the first retry is still at it

    [command] = failed.spawned
    job = json.loads(command[-1])
    assert command[-2] == "--respawn" and job["retry"] is True and job["tries"] == 1
    assert json.loads(failed.path.read_text())["trying"] == T0
    world.t += world.orch.RETRY_BUSY
    world.run("watchdog")  # it died without a word
    assert len(failed.spawned) == 2


def test_a_dry_run_only_says_it_would_retry(world, failed, capsys):
    failed.write()
    world.run("watchdog", "--dry-run")
    assert failed.spawned == [] and "would retry the takeover" in capsys.readouterr().out
    assert "trying" not in json.loads(failed.path.read_text())


def test_a_retry_waits_while_something_runs_in_the_pane(world, failed):
    failed.write()
    failed.shell = "busy"
    world.run("watchdog")
    assert failed.spawned == [] and failed.path.exists()


def test_a_new_agent_that_never_got_its_prompt_is_prompted(world, failed):
    failed.consumed()
    world.agent(W1, "idle", session="new")
    failed.lineage_of("new")
    world.run("watchdog")
    assert len(failed.spawned) == 1


def test_a_new_agent_at_a_dialog_is_waited_for(world, failed):
    failed.consumed()
    world.agent(W1, "blocked", session="new")
    world.run("watchdog")
    assert failed.spawned == [] and failed.path.exists()


@pytest.mark.parametrize("state", [True, False], ids=["hook ran", "before its hook"])
def test_a_dialog_that_herdr_calls_idle_is_waited_for_too(world, failed, monkeypatch, state):
    failed.consumed()
    world.agent(W1, "idle", session="new")
    if state:
        failed.lineage_of("new")
    screen = ["Do you trust this folder?", "Enter to confirm · Esc to cancel"]
    monkeypatch.setattr(world.orch, "screen_lines", lambda *a, **k: screen)
    world.run("watchdog")
    assert failed.spawned == [] and failed.path.exists()


def test_an_old_agent_that_would_not_exit_is_tried_again_when_idle(world, failed):
    failed.write(pid=77)
    world.agent(W1, "working")
    world.run("watchdog")
    assert failed.spawned == [] and failed.path.exists()  # its turn end may do it first

    world.agent(W1, "idle")
    world.turn_end(W1, bg=["a test run"])
    world.run("watchdog")
    assert failed.spawned == []  # /exit would kill that

    world.turn_end(W1)
    world.run("watchdog")
    assert len(failed.spawned) == 1


def test_an_old_session_opened_again_is_taken_over_after_its_turn(world, failed, monkeypatch):
    """By its new process, with the flags and on the account it has now."""
    failed.write(env={"HANDOFF_LINEAGE": "x"}, args=["--model", "old"])  # pid 5 is gone
    world.agent(W1, "idle")
    status = world.root / "agents" / "w1-p1.json"

    world.turn_end(W1, ago=120)  # the turn before the failure
    status.write_text(json.dumps(dict(json.loads(status.read_text()), pid=77)))
    world.run("watchdog")
    assert failed.spawned == [] and failed.path.exists()

    world.turn_end(W1, ago=10)
    status.write_text(json.dumps(dict(json.loads(status.read_text()), pid=77, account="2",
                                      relaunch=["--model", "new"])))
    world.run("watchdog")

    job = json.loads(failed.spawned[0][-1])
    assert job["pid"] == 77 and job["args"] == ["--model", "new"]
    assert job["env"] == {"HANDOFF_LINEAGE": "x",
                          "CLAUDE_CONFIG_DIR": str(world.orch.account_dir("2"))}


def test_a_first_attempt_that_died_is_retried(world, failed):
    failed.write(tries=0, failed=None, created=T0 - 60, trying=T0 - 60)
    world.run("watchdog")
    assert failed.spawned == []  # it may still run

    world.t += world.orch.RETRY_BUSY
    world.run("watchdog")
    assert len(failed.spawned) == 1


def test_attempts_that_die_without_a_word_count_and_end_in_an_alert(world, failed):
    failed.write(tries=0, failed=None, created=T0, trying=T0)
    for _ in range(6):
        world.t += world.orch.RETRY_BUSY + 60
        world.run("watchdog")

    assert [json.loads(c[-1])["tries"] for c in failed.spawned] == [1, 2]  # the third try is the last
    [event] = [e for e in world.events() if e["kind"] == "respawn-failed"]
    assert event["final"] is True  # orch_discord sends it
    assert "needs you" in event["body"] and json.loads(failed.path.read_text())["tries"] == 3


def test_the_watchdog_leaves_a_takeover_that_began_while_it_looked(world, failed, monkeypatch):
    failed.write()

    def shell_in(pane):
        failed.write(trying=world.t, failed=None)
        return "free"
    monkeypatch.setattr(world.orch, "shell_in", shell_in)
    world.run("watchdog")
    assert failed.spawned == [] and json.loads(failed.path.read_text())["failed"] is None


@pytest.mark.parametrize("out, state", [
    ({"result": {"process_info": {"shell_pid": 7, "foreground_process_group_id": 7}}}, "free"),
    ({"result": {"process_info": {"shell_pid": 7, "foreground_process_group_id": 9}}}, "busy"),
    ({"error": {"code": "pane_not_found"}}, "gone"),
    ({"result": {"process_info": {"shell_pid": 7}}}, None),
    ({"result": {"process_info": {"shell_pid": None, "foreground_process_group_id": None}}}, None),
    ("no JSON", None),
])
def test_what_a_panes_shell_is_doing(world, monkeypatch, out, state):
    asked = []

    def herdr(*args, **kw):
        asked.append(args)
        text = out if isinstance(out, str) else json.dumps(out)
        return subprocess.CompletedProcess(args, 0, text, "")
    monkeypatch.setattr(world.orch, "herdr", herdr)
    assert world.orch.shell_in(W1) == state
    assert asked == [("pane", "process-info", "--pane", W1)]


def test_a_spent_takeover_is_left_to_the_owner(world, failed):
    failed.write(tries=3)
    world.run("watchdog")
    assert failed.spawned == [] and failed.path.exists()


def test_no_account_switch_joins_a_retry(world, failed, monkeypatch):
    failed.write(pid=77)
    world.agent(W1, "idle")
    world.agent(W2, "idle")
    for pane in (W1, W2):
        world.turn_end(pane)
    (world.root / "accounts.json").write_text(json.dumps({"switch": {
        p: {"account": "2", "when": "idle", "reason": "limit", "time": T0} for p in (W1, W2)}}))
    switched = []
    monkeypatch.setattr(world.orch, "switch_job", lambda pane, *a: ({"pane": pane}, None))
    monkeypatch.setattr(world.orch, "apply_switch",
                        lambda job: switched.append(job["pane"]))
    world.run("watchdog")
    assert len(failed.spawned) == 1 and switched == [W2]


def drop_old(world, f):
    f.write(failed=world.t - 25 * 3600)


def drop_failing_for_a_day(world, f):  # however late the last failure was
    f.write(created=world.t - 25 * 3600, tries=2)


def drop_read(world, f):  # after /clear, which took the handoff
    f.write()
    (f.lineage / "handoff.md").unlink()


def drop_gone(world, f):
    f.write()
    f.shell = "gone"


def drop_other(world, f):  # someone else's session, before the handoff was read
    f.write(pid=77)
    world.agent(W1, "idle", session="other")


def drop_reopened(world, f):  # the old session: it has the new agent's lineage too
    f.consumed()
    world.agent(W1, "idle")
    f.lineage_of("old")
    f.write(saved=json.loads(f.path.read_text())["saved"], session="old")
    world.agent(W1, "idle", session="old")


def drop_older(world, f):  # a generation before that
    f.consumed()
    (world.root / "state").mkdir(parents=True, exist_ok=True)
    (world.root / "state" / "older.json").write_text(json.dumps(
        {"dir": str(f.lineage), "soft": 1.0, "respawned": 2.0}))
    world.agent(W1, "idle", session="older")


def drop_stranger(world, f):
    f.consumed()
    world.agent(W1, "idle", session="other")


def drop_at_work(world, f):  # someone prompted it
    f.consumed()
    world.agent(W1, "working", session="new")
    f.lineage_of("new")


def drop_worked(world, f):
    f.consumed()
    world.agent(W1, "idle", session="new")
    f.lineage_of("new")
    world.turn_end(W1, session="new")


@pytest.mark.parametrize("setup", [drop_old, drop_failing_for_a_day, drop_read, drop_gone, drop_other, drop_reopened, drop_older,
                                   drop_stranger, drop_at_work, drop_worked])
def test_a_takeover_that_needs_no_retry_is_dropped(world, failed, setup):
    setup(world, failed)
    world.run("watchdog")
    assert failed.spawned == [] and not failed.path.exists()


def test_the_lead_gets_no_nudge_while_its_takeover_is_retried(world, failed):
    start_run(world)
    failed.consumed()
    rec = dict(json.loads(failed.path.read_text()), pane=BOSS)
    failed.path.write_text(json.dumps(rec))
    failed.lineage_of("new")
    world.agent(BOSS, "idle", session="new")
    world.agent(W1, "idle")
    world.turn_end(W1, ago=3600)
    world.run("watchdog")
    assert len(failed.spawned) == 1 and world.prompts == []


def test_no_default_answer_joins_a_retry(world, failed):
    """It would start the new agent's turn before the takeover's prompt, or go to the old one."""
    q = ask_with_default(world)
    failed.consumed()
    failed.path.write_text(json.dumps(dict(json.loads(failed.path.read_text()), pane=BOSS)))
    failed.lineage_of("new")
    world.agent(BOSS, "idle", session="new")
    world.t = T0 + 1800

    world.run("watchdog")

    assert len(failed.spawned) == 1 and default_prompts(world, q) == []
    assert not question_now(world)["answered"]


def test_the_watchdogs_unit_lets_a_retry_outlive_it():
    unit = (ORCH.parent.parent / "systemd" / "orch-watchdog.service").read_text()
    assert "KillMode=process" in unit  # by default systemd ends what a oneshot unit leaves


# --- owner ------------------------------------------------------------------------------------

def test_ask_pushes_the_question_and_logs_it(world, tmp_path, monkeypatch, capsys):
    pushed = push_log(tmp_path, monkeypatch)
    start_run(world)

    world.run("ask", "OK to deploy main 0892241c to prod?", "--option", "Yes", "--option", "No")

    [alert] = pushed()
    assert alert[0] == "ask" and alert[2].startswith("OK to deploy main 0892241c to prod?")
    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert run["questions"][0]["text"] == "OK to deploy main 0892241c to prod?"
    assert "keep the rest of the fleet working" in capsys.readouterr().out


def test_status_json(world, capsys):
    start_run(world)
    world.agent(W1, "idle")
    world.turn_end(W1, last="all green")
    world.agent(W2, "working")
    capsys.readouterr()

    world.run("status", "--json")

    data = json.loads(capsys.readouterr().out)
    assert data["run"]["goal"] == "fix the board"
    assert [(v["pane"], v["state"], v["last"]) for v in data["workers"]] == [
        (W1, "idle", "all green"), (W2, "working", "")]


# --- questions with options, answers ----------------------------------------------------------

def event_log(tmp_path, monkeypatch):
    """A notify command that records ORCH_EVENT (the whole event) for each push."""
    pushed = tmp_path / "events-pushed.jsonl"
    script = tmp_path / "notify-event.py"
    script.write_text("import os\n"
                      f"open({str(pushed)!r}, 'a').write(os.environ['ORCH_EVENT'] + '\\n')\n")
    monkeypatch.setenv("ORCH_NOTIFY_CMD", f"{sys.executable} {script}")
    return lambda: ([json.loads(x) for x in pushed.read_text().splitlines()]
                    if pushed.exists() else [])


def test_ask_with_options_gives_the_push_its_buttons(world, tmp_path, monkeypatch, capsys):
    pushed = event_log(tmp_path, monkeypatch)
    start_run(world)

    world.run("ask", "Deploy 2.14 to staging?", "--option", "Deploy", "--danger", "deploy",
              "--option", "Not yet")

    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    assert q["id"].startswith("q") and q["pane"] == BOSS and q["answered"] is None
    assert q["options"] == [{"label": "Deploy", "danger": "deploy"},
                            {"label": "Not yet", "danger": "none"}]
    [event] = pushed()
    assert event["kind"] == "ask" and event["id"] == q["id"]
    assert event["options"] == q["options"] and event["question"] == "Deploy 2.14 to staging?"
    assert event["body"].endswith("Options: Deploy [deploy] / Not yet")
    assert q["id"] in capsys.readouterr().out


CHIP = {"kind": "tests", "label": "212 passed", "pane": W1, "tab": "report", "ok": True}


def test_ask_keeps_what_backs_the_question_and_the_rule_it_touches(world, tmp_path, monkeypatch):
    pushed = event_log(tmp_path, monkeypatch)
    start_run(world)

    world.run("ask", "Merge?", "--option", "Merge", "--option", "Wait", "--evidence", json.dumps(CHIP),
              "--evidence", '{"kind": "pr", "label": "#12"}', "--rule", "D27")

    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    assert q["evidence"] == [CHIP, {"kind": "pr", "label": "#12"}] and q["rule"] == "D27"
    [event] = pushed()
    assert event["evidence"] == q["evidence"] and event["rule"] == "D27"


def test_a_question_outside_a_run_keeps_them_too(world):
    qid = world.orch.ask(BOSS, "Merge?", evidence=[CHIP], rule="D27")
    run, q = world.orch.find_question(qid)
    assert run is None and q["evidence"] == [CHIP] and q["rule"] == "D27"


@pytest.mark.parametrize(("flags", "why"), [
    (["--evidence", "{not json"], "takes JSON"),
    (["--evidence", "[]"], "needs a kind"),
    (["--evidence", '{"label": "#12"}'], "needs a kind"),
    (["--evidence", '{"kind": "chart", "label": "#12"}'], "needs a kind"),
    (["--evidence", '{"kind": "pr"}'], "needs a label"),
    (["--evidence", '{"kind": "pr", "label": " "}'], "needs a label"),
    (["--evidence", '{"kind": "pr", "label": "#12", "url": "x"}'], "the fields are"),
    (["--evidence", '{"kind": "pr", "label": "#12", "tab": "log"}'], "tab is report or diff"),
    (["--evidence", '{"kind": "pr", "label": "#12", "pane": 3}'], "pane is a pane id"),
    (["--evidence", '{"kind": "pr", "label": "#12", "ok": "yes"}'], "ok is true or false"),
    (["--rule", "be careful"], "isn't a decision id"),
    (["--rule", "D27 and D28"], "isn't a decision id"),
])
def test_ask_refuses_what_the_app_could_not_show(world, capsys, flags, why):
    start_run(world)
    with pytest.raises(SystemExit):
        world.run("ask", "Merge?", "--option", "Merge", "--option", "Wait", *flags)
    assert why in capsys.readouterr().err
    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert not run.get("questions")  # nothing was asked


TWO = ("--option", "Yes", "--option", "No")


@pytest.mark.parametrize(("text", "options", "why"), [
    ("Which branch?", (), "two options"),
    ("Merge?", ("--option", "Yes"), "two options"),
    ("x" * 601, TWO, "600"),
    ("1) Deploy #75? 2) Pay for Workers?", TWO, "one decision"),
    ("Two things.\n(1) is staging right\n(2) may it go live?", TWO, "one decision"),
    ("2) Deploy #75?\n3) Pay for Workers?", TWO, "one decision"),
    ("1. Deploy #75?\n1. Pay for Workers?", TWO, "one decision"),
    ("For today:\n1. deploy\n2. announce", TWO, "one decision"),
    ("Heads-up (no answer needed): production step now", TWO, "orch notify"),
    ("Heads up: production step now", TWO, "orch notify"),
    ("Production step now. No reply needed.", TWO, "orch notify")])
def test_ask_refuses_what_the_owner_could_not_answer(world, capsys, text, options, why):  # Q1 to Q5
    start_run(world)
    with pytest.raises(SystemExit):
        world.orch.main(["--orch", BOSS, "ask", text, *options])
    assert why in capsys.readouterr().err
    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert not run.get("questions") and not [e for e in world.events() if e["kind"] == "ask"]


@pytest.mark.parametrize("text", [
    "x" * 600, "Move to Python 3.1 or 3.2 now?", "Release 2.1? It has 1) fixes only.",
    "Merge #1 (2 files)?"])
def test_ask_takes_one_decision(world, text):  # Q2, Q3
    start_run(world)
    assert world.run("ask", text, *TWO) == 0


def test_danger_needs_an_option_before_it(world):
    with pytest.raises(SystemExit):
        world.run("ask", "x?", "--danger", "prod", "--option", "Yes")


def test_answer_prompts_the_asker_once(world, capsys):
    start_run(world)
    world.run("ask", "Merge PR #4?", "--option", "Merge", "--option", "Wait")
    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    world.t += 60

    assert world.run("answer", q["id"], "Merge") == 0

    [(pane, text)] = world.prompts
    assert pane == BOSS and q["id"] in text and "Merge PR #4?" in text and text.endswith(": Merge")
    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    assert q["answer"] == "Merge" and q["answered"] == T0 + 60
    assert world.events()[-1]["kind"] == "answer" and world.events()[-1]["id"] == q["id"]
    with pytest.raises(SystemExit):  # closed: a replayed answer is refused
        world.run("answer", q["id"], "Wait")
    with pytest.raises(SystemExit):
        world.run("answer", "q00000000", "Merge")
    assert len(world.prompts) == 1


def test_the_asker_closes_a_question_answered_in_its_chat_without_prompting_itself(
        world, monkeypatch, capsys):
    start_run(world)
    world.run("ask", "Merge PR #4?")
    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    monkeypatch.setenv("HERDR_PANE_ID", BOSS)

    assert world.run("answer", q["id"], "yes, merge") == 0

    assert world.prompts == []
    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    assert q["answer"] == "yes, merge" and q["answered"] == world.t
    assert world.events()[-1]["kind"] == "answer" and "prompted" not in capsys.readouterr().out


def test_an_answer_from_another_pane_prompts_the_asker_or_records_nothing(world, monkeypatch):
    start_run(world)
    world.run("ask", "Go?")
    path = world.root / "runs" / "w1-p0.json"
    [q] = json.loads(path.read_text())["questions"]
    monkeypatch.setenv("HERDR_PANE_ID", W1)
    with monkeypatch.context() as m:
        m.setattr(world.orch, "prompt", lambda pane, text: False)
        with pytest.raises(SystemExit):
            world.run("answer", q["id"], "yes")
    assert json.loads(path.read_text())["questions"][0]["answered"] is None

    world.run("answer", q["id"], "yes")

    assert [pane for pane, _ in world.prompts] == [BOSS]


def test_status_shows_a_question_from_before_questions_had_ids(world, capsys):
    start_run(world)
    path = world.root / "runs" / "w1-p0.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()),
                                    questions=[{"time": T0, "text": "OK to deploy?"}])))

    assert world.run("status") == 0
    assert "OK to deploy?" in capsys.readouterr().out


def test_status_lists_the_open_questions_with_their_ids(world, capsys):
    start_run(world)
    world.run("ask", "First?")
    world.run("ask", "Second?")
    first, second = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    world.run("answer", first["id"], "ok")
    capsys.readouterr()

    world.run("status")

    out = capsys.readouterr().out
    assert second["id"] in out and "Second?" in out and first["id"] not in out


def ask_with_default(world, by="+30m"):
    start_run(world)
    world.agent(BOSS, "idle")
    world.run("ask", "Both defaults OK?", "--option", "Both OK", "--option", "Only the first",
              "--default", "Both OK", "--by", by)
    return json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"][0]


def question_now(world):
    return json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"][0]


def default_prompts(world, q):
    return [text for _, text in world.prompts if q["id"] in text]


def test_a_question_goes_to_its_default_at_its_time_and_the_asker_is_told(world, capsys):
    q = ask_with_default(world)
    assert q["default"] == "Both OK" and q["default_at"] == T0 + 1800
    [asked] = [e for e in world.events() if e["kind"] == "ask"]
    assert asked["default"] == "Both OK" and asked["default_at"] == T0 + 1800
    assert "Goes to 'Both OK' at" in asked["body"]

    world.t = T0 + 1799
    world.run("watchdog")
    assert default_prompts(world, q) == [] and not question_now(world)["answered"]

    world.t = T0 + 1800
    world.run("watchdog")

    [text] = default_prompts(world, q)
    by = world.orch.clock(T0 + 1800)
    assert text.endswith(f"went to its default: Both OK (default, no reply by {by})")
    assert "owner answered" not in text  # nobody did
    closed = question_now(world)
    assert closed["answer"] == "Both OK" and closed["answered"] == T0 + 1800
    assert closed["by_default"] is True
    [event] = [e for e in world.events() if e["kind"] == "answer"]
    assert event["id"] == q["id"] and event["by_default"] is True

    world.t += 600  # once only, and a late answer finds it closed
    world.run("watchdog")
    assert len(default_prompts(world, q)) == 1
    with pytest.raises(SystemExit):
        world.run("answer", q["id"], "Only the first")


def test_the_owner_can_answer_before_the_default(world, capsys):
    q = ask_with_default(world)
    world.t = T0 + 600

    world.run("answer", q["id"], "Only the first")
    world.t = T0 + 3600
    world.run("watchdog")

    closed = question_now(world)
    assert closed["answer"] == "Only the first" and closed["answered"] == T0 + 600
    assert closed["by_default"] is False and len(default_prompts(world, q)) == 1
    assert capsys.readouterr().err == ""  # a closed question isn't tried at every pass


@pytest.mark.parametrize("state", ["blocked", None], ids=["at a dialog", "gone"])
def test_a_default_waits_for_an_asker_it_can_reach(world, state):
    q = ask_with_default(world)
    if state:
        world.agent(BOSS, state)  # typing would answer the dialog
    else:
        world.agents.pop(BOSS)
    world.t = T0 + 3600

    world.run("watchdog")

    assert default_prompts(world, q) == [] and not question_now(world)["answered"]
    world.agent(BOSS, "idle")
    world.run("watchdog")
    assert len(default_prompts(world, q)) == 1 and question_now(world)["by_default"] is True


def test_a_failed_default_prompt_leaves_the_question_open_and_the_watchdog_running(
        world, monkeypatch):
    ask_with_default(world)
    world.t = T0 + 3600
    monkeypatch.setattr(world.orch, "prompt", lambda pane, text: False)

    assert world.run("watchdog") == 0

    assert not question_now(world)["answered"]
    assert [e for e in world.events() if e["kind"] == "answer"] == []


def test_a_default_is_taken_in_the_pass_that_ends_the_run_and_survives_its_save(world):
    ask_with_default(world)
    world.t = T0 + 9 * 3600  # past the default and the run's end: this pass saves the run too

    world.run("watchdog")

    run = json.loads((world.root / "runs" / "w1-p0.json").read_text())
    assert run["ended"] == world.t and run["questions"][0]["answer"] == "Both OK"


@pytest.mark.parametrize("argv, error", [
    (["--default", "Merge"], "go together"),
    (["--by", "+30m"], "go together"),
    (["--default", "Later", "--by", "+30m"], "isn't one of the question's options"),
    (["--default", "Deploy", "--by", "+30m"], "the owner has to pick it"),
    (["--default", "Merge", "--by", "soon"], "can't read the time"),
    (["--default", "Merge", "--by", "2020-01-01 10:00"], "has passed"),
], ids=["no by", "no default", "not an option", "dangerous", "bad time", "past"])
def test_a_default_silence_could_not_be_trusted_with_is_refused(world, argv, error):
    start_run(world)

    with pytest.raises(world.orch.Refused) as refused:
        world.run("ask", "Ship?", "--option", "Merge", "--option", "Deploy", "--danger", "deploy",
                  *argv)

    assert error in refused.value.text
    assert world.events() == [] or all(e["kind"] != "ask" for e in world.events())
    assert not json.loads((world.root / "runs" / "w1-p0.json").read_text()).get("questions")


def test_a_default_needs_a_run_for_the_watchdog_to_find_it_in(world):
    with pytest.raises(world.orch.Refused) as refused:
        world.orch.ask(W1, "Ship?", [{"label": "Merge"}], default="Merge", by="+30m")
    assert "outside a run" in refused.value.text


def test_a_question_asked_outside_a_run_can_be_answered(world):
    world.run("ask", "Which branch?")
    [ask] = [e for e in world.events() if e["kind"] == "ask"]

    world.run("answer", ask["id"], "main")

    text = f"The owner answered your question {ask['id']} ('Which branch?'): main"
    assert world.prompts == [(BOSS, text)]
    with pytest.raises(SystemExit):
        world.run("answer", ask["id"], "again")


def test_answer_is_not_recorded_when_the_prompt_fails(world, monkeypatch):
    start_run(world)
    world.run("ask", "Go?")
    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    monkeypatch.setattr(world.orch, "prompt", lambda pane, text: False)

    with pytest.raises(SystemExit):
        world.run("answer", q["id"], "yes")

    [q] = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"]
    assert q["answered"] is None


def test_status_json_shows_open_questions_reports_and_accounts(world, capsys):
    start_run(world)
    world.agent(W1, "idle")
    world.turn_end(W1, last="all green")
    world.agent(W2, "working")
    world.run("ask", "First?")
    world.run("ask", "Second?")
    first = json.loads((world.root / "runs" / "w1-p0.json").read_text())["questions"][0]
    world.run("answer", first["id"], "ok")
    world.orch.write_report(BOSS, {"role": "orchestrator", "summary": "3 of 5 fixes",
                                   "state": "waiting_on_workers"})
    world.orch.write_report(W1, {"role": "worker", "summary": "fixed #12", "status": "done"})
    path = world.root / "agents" / "w1-p1.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), account="2")))
    capsys.readouterr()

    world.run("status", "--json")

    data = json.loads(capsys.readouterr().out)
    answered, second = data["questions"]  # answered: shown for 10 minutes, with the answer
    assert answered["text"] == "First?" and answered["answer"] == "ok"
    assert answered["answered"] == world.t and second["answered"] is None
    assert data["report"]["state"] == "waiting_on_workers"
    w1 = data["workers"][0]
    assert w1["report"]["summary"] == "fixed #12" and w1["account"] == "2"
    assert w1["last"] == "all green"  # the report kept the Stop hook's fields
    assert [e["kind"] for e in world.events()].count("report") == 2
    world.t += 10 * 60 + 1
    world.run("status", "--json")
    assert [q["text"] for q in json.loads(capsys.readouterr().out)["questions"]] == ["Second?"]


# --- accounts -------------------------------------------------------------------------------

@pytest.fixture
def accounts(world, tmp_path, monkeypatch):
    """Accounts 1 and 2 logged in, 3 not; the switch itself is recorded instead of run."""
    def account_dir(n):
        return tmp_path / ("claude" if str(n) == "1" else f"claude-{n}")
    for n in ("1", "2", "3"):
        account_dir(n).mkdir()
    for n in ("1", "2"):
        (account_dir(n) / ".credentials.json").write_text("{}")
    monkeypatch.setattr(world.orch, "account_dir", account_dir)
    monkeypatch.setattr(world.orch, "is_claude", lambda pid: pid == 4242)
    jobs = Jobs()
    monkeypatch.setattr(world.orch, "run_switch", lambda job: jobs.append(job) or
                        type("R", (), {"returncode": 0, "stderr": ""})())

    def claudes():  # pane -> (pid, account) of its claude process, here from its status file
        out = {}
        for path in (world.root / "agents").glob("*.json"):
            st = json.loads(path.read_text())
            out[st["pane"]] = (st.get("pid"), st.get("account", "1"))
        return out
    monkeypatch.setattr(world.orch, "pane_claudes", claudes)
    monkeypatch.setattr(world.orch, "started_at", lambda pid: None)  # no real /proc
    jobs.handoffs = []

    def request_handoff(pane, session, cwd, sw):
        jobs.handoffs.append((pane, session, cwd, sw["account"], sw.get("why")))
        return f"write your handoff for account {sw['account']}"
    monkeypatch.setattr(world.orch, "request_handoff", request_handoff)
    return jobs


class Jobs(list):
    pass


def idle_with_status(world, pane, **extra):
    world.agent(pane, "idle", session="s-new")
    world.turn_end(pane, session="s-new")
    path = world.root / "agents" / f"{pane.replace(':', '-')}.json"
    st = dict(json.loads(path.read_text()), pid=4242, account="1", context_tokens=20_000,
              relaunch=["--dangerously-skip-permissions", "--model", "claude-haiku-5-5"])
    path.write_text(json.dumps(dict(st, **extra)))


def test_account_switch_at_handoff_is_queued(world, accounts, capsys):
    world.run("account", W1, "2")

    acc = json.loads((world.root / "accounts.json").read_text())
    assert acc["switch"] == {W1: {"account": "2", "time": T0, "when": "handoff"}}
    [event] = world.events()
    assert event["kind"] == "account" and event["account"] == "2" and event["when"] == "handoff"
    assert accounts == []
    with pytest.raises(SystemExit):  # not logged in
        world.run("account", W1, "3")
    with pytest.raises(SystemExit):
        world.run("account", W1, "work2")


def test_account_switch_now_resumes_an_idle_agent(world, accounts, capsys):
    idle_with_status(world, W1)

    assert world.run("account", W1, "2", "--now") == 0

    [job] = accounts
    assert job == {"pane": W1, "pid": 4242, "resume": "s-new", "account": "2",
                   "args": ["--dangerously-skip-permissions", "--model", "claude-haiku-5-5"],
                   "session": "s-new", "created": 0}
    assert "now runs on account 2" in capsys.readouterr().out


@pytest.mark.parametrize("setup, message", [
    (lambda w: w.agent(W1, "working"), "working"),
    (lambda w: idle_with_status(w, W1, background_tasks=[{"what": "pytest"}]), "background"),
    (lambda w: w.agent(W1, "idle", session="never-ended-a-turn"), "no turn end"),
    (lambda w: idle_with_status(w, W1, account="2"), "already runs on account 2"),
    (lambda w: idle_with_status(w, W1, pid=999), "no turn end"),  # resumed since: stale
])
def test_account_switch_now_refuses(world, accounts, capsys, setup, message):
    setup(world)
    with pytest.raises(SystemExit):
        world.run("account", W1, "2", "--now")
    assert message in capsys.readouterr().err
    assert accounts == []


def test_account_default_and_listing(world, accounts, capsys):
    world.run("account", "--default", "2")
    world.run("account", W2, "1")
    capsys.readouterr()

    world.run("account", "--json")

    data = json.loads(capsys.readouterr().out)
    assert data["default"] == "2" and data["switch"][W2]["account"] == "1"


def test_status_shows_the_context_size_the_hook_keeps_during_the_turn(world, capsys):
    start_run(world)
    world.agent(W1, "working")
    world.turn_end(W1)
    path = world.root / "agents" / "w1-p1.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), context_tokens=50_000)))
    live = world.root / "agents" / "context" / "w1-p1.json"
    live.parent.mkdir()
    live.write_text(json.dumps({"session": "s-old", "context_tokens": 300_000}))
    capsys.readouterr()

    world.run("status", "--json")
    assert json.loads(capsys.readouterr().out)["workers"][0]["context_tokens"] == 50_000
    live.write_text(json.dumps({"session": f"s-{W1}", "context_tokens": 80_000}))
    world.run("status", "--json")
    assert json.loads(capsys.readouterr().out)["workers"][0]["context_tokens"] == 80_000


def test_accounts_are_named_in_account_status_and_usage(world, accounts, capsys, tmp_path,
                                                        monkeypatch):
    world.run("account", "--name", "2", "spare")
    world.run("account", "--name", "1", "main")
    world.run("account", "--name", "1", "")  # back to the default
    with pytest.raises(SystemExit):
        world.run("account", "--name", "two", "x")
    capsys.readouterr()

    world.run("account", "--json")
    names = {k: a["name"] for k, a in json.loads(capsys.readouterr().out)["accounts"].items()}
    assert names == {"1": "Acct 1", "2": "spare", "3": "Acct 3"}
    world.run("status", "--json")
    assert json.loads(capsys.readouterr().out)["account_names"] == names
    monkeypatch.setenv("HOME", str(tmp_path))  # no transcripts
    world.run("usage", "--json")  # no reading for any account yet: each one is still listed
    assert json.loads(capsys.readouterr().out)["accounts"]["2"] == {
        "id": "2", "name": "spare", "login": None, "updated": None, "stale": True,
        "windows": {}}


def test_account_switch_when_idle_resumes_a_small_context(world, accounts, capsys):
    start_run(world)
    world.agent(W1, "working")
    world.run("account", W1, "2", "--when-idle")
    capsys.readouterr()
    world.run("status", "--json")
    [w1, _] = json.loads(capsys.readouterr().out)["workers"]
    assert w1["switch"] == {"account": "2", "time": T0, "when": "idle"}

    world.agent(W2, "working")
    world.run("watchdog")  # still working: nothing yet
    assert accounts == []
    idle_with_status(world, W1, background_tasks=[{"what": "pytest"}])
    world.run("watchdog")  # idle, but waiting on its own job
    assert accounts == []

    idle_with_status(world, W1)  # 20K tokens of context
    world.run("watchdog")

    [job] = accounts
    assert job["pane"] == W1 and job["account"] == "2" and job["resume"] == "s-new"
    assert job["when"] == "idle" and accounts.handoffs == []
    assert json.loads((world.root / "accounts.json").read_text())["switch"] == {}
    why = [e for e in world.events() if e["title"] == f"Account switch: resuming {W1}"]
    assert "20K tokens" in why[0]["body"]
    world.run("watchdog")
    assert len(accounts) == 1


def test_a_large_context_switches_through_a_handoff(world, accounts):
    world.run("account", W1, "2", "--when-idle")
    idle_with_status(world, W1, context_tokens=300_000, cwd="/work/proj")

    world.run("watchdog")

    assert accounts == [] and accounts.handoffs == [
        (W1, "s-new", "/work/proj", "2", None)]
    assert world.prompts == [(W1, "write your handoff for account 2")]
    sw = json.loads((world.root / "accounts.json").read_text())["switch"][W1]
    assert sw["handoff"] == T0
    asked = world.events()[-1]
    assert asked["how"] == "handoff" and "reads the handoff" in asked["body"]
    world.t += 29 * 60
    world.run("watchdog")  # the takeover follows the handoff; nothing more to do
    assert accounts == [] and len(accounts.handoffs) == 1
    world.t += 2 * 60
    world.run("watchdog")  # still idle with no handoff 31 min later: resume instead
    [job] = accounts
    assert job["resume"] == "s-new"
    assert any("no handoff 30 min after" in e["body"] for e in world.events())


def test_an_agent_at_its_usage_limit_is_resumed_whatever_its_context(world, accounts):
    idle_with_status(world, W1, context_tokens=300_000)
    acc = {"switch": {W1: {"account": "2", "time": T0, "when": "idle", "reason": "limit"}}}
    (world.root / "accounts.json").write_text(json.dumps(acc))

    world.run("watchdog")

    assert [j["pane"] for j in accounts] == [W1] and accounts.handoffs == []


def test_the_watchdog_resumes_several_agents_within_its_budget(world, accounts, monkeypatch):
    world.run("account", W1, "2", "--when-idle")
    world.run("account", W2, "2", "--when-idle")
    idle_with_status(world, W1)
    idle_with_status(world, W2)
    monkeypatch.setattr(world.orch, "SWITCH_BUDGET", -1)  # spent: the next pass does them

    world.run("watchdog")
    assert accounts == []
    monkeypatch.setattr(world.orch, "SWITCH_BUDGET", 200)
    world.run("watchdog")
    assert [j["pane"] for j in accounts] == [W1, W2]


def test_status_json_shows_the_orchestrators_pending_switch(world, accounts, capsys):
    start_run(world)
    world.agent(W1, "working")
    world.agent(W2, "working")
    world.run("account", BOSS, "2", "--at-handoff")
    capsys.readouterr()
    world.run("status", "--json")
    assert json.loads(capsys.readouterr().out)["switch"]["when"] == "handoff"


def test_a_failed_idle_switch_is_dropped(world, accounts, monkeypatch):
    world.run("account", W1, "2", "--when-idle")
    idle_with_status(world, W1)
    monkeypatch.setattr(world.orch, "run_switch", lambda job: type(
        "R", (), {"returncode": 1, "stderr": "the new agent is at a dialog"})())

    world.run("watchdog")

    assert json.loads((world.root / "accounts.json").read_text())["switch"] == {}
    dropped = world.events()[-1]
    assert dropped["kind"] == "account" and "at a dialog" in dropped["body"]


def test_an_idle_switch_to_the_current_account_is_dropped(world, accounts):
    world.run("account", W1, "2", "--when-idle")
    idle_with_status(world, W1, account="2")

    world.run("watchdog")

    assert accounts == []
    assert json.loads((world.root / "accounts.json").read_text())["switch"] == {}


def test_a_switch_now_clears_a_pending_one(world, accounts):
    world.run("account", W1, "2")  # at its handoff
    idle_with_status(world, W1)

    world.run("account", W1, "2", "--now")

    assert len(accounts) == 1
    assert json.loads((world.root / "accounts.json").read_text())["switch"] == {}


def usage_at(world, pct, window="seven_day", age=30, resets_in=86400):
    (world.root / "usage.json").write_text(json.dumps({"accounts": {"1": {
        "read_at": world.t - age, "windows": {window: {"used_percentage": pct,
                                                    "resets_at": world.t + resets_in}}}}}))


def test_a_login_hash_is_the_same_for_one_login_whatever_its_local_number(world, accounts,
                                                                           tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    first, second = tmp_path / ".claude.json", tmp_path / "claude-2" / ".claude.json"

    def login(path, **who):
        path.write_text(json.dumps({"oauthAccount": who}))

    me = {"accountUuid": "u1", "organizationUuid": "o1", "emailAddress": "me@example.com"}
    login(first, **me)
    login(second, **me, displayName="the same login, another copy of its profile")
    listed = world.orch.account_list()
    assert listed["1"]["login"] == listed["2"]["login"]
    assert len(listed["1"]["login"]) == 16 and "example" not in json.dumps(listed)

    login(second, **dict(me, accountUuid="u2"))
    assert world.orch.account_login(2) != listed["1"]["login"]
    login(second, **dict(me, organizationUuid="o2"))  # its limits are the organization's
    assert world.orch.account_login(2) != listed["1"]["login"]

    login(second, emailAddress="me@example.com")  # no ids to tell it by: never the same
    assert world.orch.account_login(2) is None
    second.unlink()
    assert world.orch.account_login(2) is None


def test_spill_moves_account_one_agents_once_it_reaches_the_threshold(world, accounts, capsys):
    world.agent(BOSS, "working")
    world.agent(W1, "working")
    idle_with_status(world, W1)
    idle_with_status(world, W2, account="2", context_tokens=300_000)
    world.agent(W1, "working")
    world.run("account", "--spill", "1:98:2")
    capsys.readouterr()
    world.run("account", "--json")
    listed = json.loads(capsys.readouterr().out)
    assert listed["spill"] == {"from": "1", "at": 98, "to": "2", "time": T0, "active": None,
                               "since": None, "moved": 0, "total": 0}
    assert listed["for_new"] == "1"

    usage_at(world, 97)
    world.run("watchdog")
    assert "switch" not in json.loads((world.root / "accounts.json").read_text()) or not json.loads(
        (world.root / "accounts.json").read_text())["switch"]
    usage_at(world, 99, age=20 * 60)  # stale: unknown, not reached
    world.run("watchdog")
    assert not json.loads((world.root / "accounts.json").read_text()).get("spill")["active"]
    usage_at(world, 98, resets_in=-60)  # that window already reset
    world.run("watchdog")
    assert not json.loads((world.root / "accounts.json").read_text()).get("spill")["active"]

    usage_at(world, 98)
    world.run("watchdog")

    acc = json.loads((world.root / "accounts.json").read_text())
    assert acc["spill"]["active"] == {"window": "seven_day", "used": 98, "since": world.t,
                                      "resets_at": world.t + 86400}
    assert set(acc["switch"]) == {W1}  # on account 1; W2 is on 2, BOSS has no claude here
    assert acc["switch"][W1]["reason"] == "spill" and acc["switch"][W1]["when"] == "idle"
    assert "98% of its seven_day window" in acc["switch"][W1]["why"]
    [spill] = [e for e in world.events() if e["kind"] == "spill" and "moving" in e["title"]]
    assert spill["title"] == "Account 1 at 98%: moving to 2" and world.herdr_calls  # pushed
    world.run("watchdog")  # once
    assert len([e for e in world.events() if e["kind"] == "spill" and "moving" in e["title"]]) == 1
    capsys.readouterr()
    world.run("status", "--json")
    assert json.loads(capsys.readouterr().out)["spill"]["active"]["used"] == 98

    usage_at(world, 3, resets_in=7 * 86400)  # the week reset
    world.run("watchdog")
    assert json.loads((world.root / "accounts.json").read_text())["spill"]["active"] is None


def active_spill(world):
    return json.loads((world.root / "accounts.json").read_text())["spill"]["active"]


def test_spill_ends_when_its_window_resets_with_no_new_reading(world, accounts, capsys):
    world.run("account", "--spill", "1:98:2")
    usage_at(world, 98)
    world.run("watchdog")
    assert active_spill(world)["resets_at"] == T0 + 86400

    world.t = T0 + 86399  # every agent left the account: this is the last reading it gets
    world.run("watchdog")
    assert active_spill(world)
    capsys.readouterr()
    world.run("account", "--for-new")
    assert capsys.readouterr().out.strip() == "2"

    world.t = T0 + 86400
    world.run("watchdog")

    assert active_spill(world) is None
    capsys.readouterr()
    world.run("account", "--for-new")
    assert capsys.readouterr().out.strip() == "1"
    ended = [e for e in world.events() if e["kind"] == "spill"][-1]
    assert ended["title"] == "Account 1's seven_day window has reset"


@pytest.mark.parametrize("entry", [{"read_at": T0}, {"time": T0}], ids=["dated", "old format"])
def test_a_spill_fired_before_it_kept_the_reset_time_ends_by_the_stored_one(world, accounts,
                                                                            entry):
    world.run("account", "--spill", "1:98:2")
    path = world.root / "accounts.json"
    acc = json.loads(path.read_text())
    acc["spill"]["active"] = {"window": "seven_day", "used": 98, "since": T0}
    path.write_text(json.dumps(acc))
    (world.root / "usage.json").write_text(json.dumps({"accounts": {"1": dict(entry, windows={
        "seven_day": {"used_percentage": 98, "resets_at": T0 + 3600}})}}))

    world.t = T0 + 3599
    world.run("watchdog")
    assert active_spill(world)

    world.t = T0 + 3600
    world.run("watchdog")
    assert active_spill(world) is None


def test_a_spill_stays_active_without_a_known_reset_time(world, accounts):
    world.run("account", "--spill", "1:98:2")
    path = world.root / "accounts.json"
    acc = json.loads(path.read_text())
    acc["spill"]["active"] = {"window": "seven_day", "used": 98, "since": T0}
    path.write_text(json.dumps(acc))

    world.t = T0 + 30 * 86400
    world.run("watchdog")

    assert active_spill(world)


def test_spill_off_drops_its_pending_switches_and_bad_rules_are_refused(world, accounts, capsys):
    world.run("account", "--spill", "1:98.5:2")
    world.run("account", W2, "2", "--when-idle")  # by hand: kept
    acc = json.loads((world.root / "accounts.json").read_text())
    assert acc["spill"]["at"] == 98.5
    acc["switch"][W1] = {"account": "2", "time": T0, "when": "idle", "reason": "spill"}
    (world.root / "accounts.json").write_text(json.dumps(acc))
    world.run("account", "--spill", "off")
    acc = json.loads((world.root / "accounts.json").read_text())
    assert "spill" not in acc and set(acc["switch"]) == {W2}
    for bad in ("1:98", "1:98:1", "2:98:3", "main:98:spare"):
        with pytest.raises(SystemExit):
            world.run("account", "--spill", bad)


def test_spill_states_per_agent_and_the_runs_progress(world, accounts, capsys, tmp_path,
                                                       monkeypatch):
    monkeypatch.setattr(world.orch, "PROJECTS", tmp_path / "projects")
    start_run(world)
    world.agent(BOSS, "working")
    idle_with_status(world, W1)  # 20K: resumed at the pass
    world.agent(W2, "working")
    world.turn_end(W2)
    path = world.root / "agents" / f"{W2.replace(':', '-')}.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), pid=4242, account="1",
                                    session="s-w1:p2", context_tokens=20_000)))
    world.run("account", "--spill", "1:98:2")
    usage_at(world, 98)

    world.run("watchdog")
    capsys.readouterr()
    world.run("account", "--for-new")
    assert capsys.readouterr().out.strip() == "2"
    world.run("status", "--json")
    status = json.loads(capsys.readouterr().out)
    w1, w2 = status["workers"]
    assert w1["spill"] == {"state": "moved_idle", "reason": "resume", "time": world.t,
                           "account": "2"}
    assert w2["spill"] == {"state": "waiting", "reason": "working", "time": world.t,
                           "account": "2"}
    assert status["spill"]["since"] == world.t
    assert (status["spill"]["moved"], status["spill"]["total"]) == (1, 2)

    world.agent(W2, "idle")  # done, but its resume fails
    monkeypatch.setattr(world.orch, "run_switch", lambda job: type(
        "R", (), {"returncode": 1, "stderr": "the new agent is at a dialog"})())
    world.run("watchdog")
    world.run("status", "--json")
    w2 = json.loads(capsys.readouterr().out)["workers"][1]
    assert w2["spill"]["state"] == "cant_move" and "at a dialog" in w2["spill"]["reason"]
    world.run("watchdog")  # not queued again
    assert W2 not in json.loads((world.root / "accounts.json").read_text())["switch"]


def test_an_agent_moved_by_hand_counts_as_moved_and_is_no_longer_cant_move(
        world, accounts, capsys, tmp_path, monkeypatch):
    # 2026-11-05: one agent's resume stopped at the trust question, which was answered in the
    # pane; another was restarted by hand. Both ran on the target and the rule didn't know.
    monkeypatch.setattr(world.orch, "PROJECTS", tmp_path / "projects")
    start_run(world)
    world.agent(BOSS, "working")
    idle_with_status(world, W1)
    world.agent(W2, "working")
    world.turn_end(W2)

    def runs_on(pane, account):
        path = world.root / "agents" / f"{pane.replace(':', '-')}.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), pid=4242, account=account,
                                        session=f"s-{pane}", context_tokens=20_000)))

    runs_on(W2, "1")
    world.run("account", "--spill", "1:98:2")
    usage_at(world, 98)
    monkeypatch.setattr(world.orch, "run_switch", lambda job: type(
        "R", (), {"returncode": 1, "stderr": "the new agent is at a dialog"})())
    world.run("watchdog")
    capsys.readouterr()
    world.run("status", "--json")
    status = json.loads(capsys.readouterr().out)
    assert [w["spill"]["state"] for w in status["workers"]] == ["cant_move", "waiting"]
    assert (status["spill"]["moved"], status["spill"]["total"]) == (0, 2)

    runs_on(W1, "2")  # someone answered it, and restarted the other one
    runs_on(W2, "2")
    world.agent(W2, "idle")
    world.t += 300
    usage_at(world, 98)
    world.run("watchdog")
    capsys.readouterr()
    world.run("status", "--json")
    status = json.loads(capsys.readouterr().out)

    assert [w["spill"] for w in status["workers"]] == [
        {"state": "moved_idle", "reason": "by hand", "time": world.t, "account": "2"}] * 2
    assert (status["spill"]["moved"], status["spill"]["total"]) == (2, 2)
    acc = json.loads((world.root / "accounts.json").read_text())
    assert acc["failed"] == {} and acc["switch"] == {}


def transcript(world, session, *entries):
    path = world.orch.PROJECTS / "-work-proj" / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))


LIMIT = {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
         "message": {"model": "<synthetic>", "content": [
             {"type": "text", "text": "You've hit your weekly limit · resets 7am (Europe/Bucharest)"}]}}
PROMPT = {"type": "user", "message": {"content": "fix #12"}}
REPLY = {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}}


def test_limit_hit_reads_the_last_turn_of_the_transcript(world, tmp_path, monkeypatch):
    monkeypatch.setattr(world.orch, "PROJECTS", tmp_path / "projects")
    transcript(world, "s1", PROMPT, LIMIT)
    assert world.orch.limit_hit("s1").startswith("You've hit your weekly limit")
    transcript(world, "s1", PROMPT, LIMIT, PROMPT)  # a prompt sent since runs into it again
    assert world.orch.limit_hit("s1")
    transcript(world, "s1", PROMPT, LIMIT, PROMPT, REPLY)  # the limit is over
    assert world.orch.limit_hit("s1") is None
    other = dict(LIMIT, error="server_error", message={"content": "API Error: Connection lost"})
    transcript(world, "s1", PROMPT, other)
    assert world.orch.limit_hit("s1") is None
    assert world.orch.limit_hit("missing") is None and world.orch.limit_hit(None) is None


def test_an_agent_at_its_limit_is_switched_at_the_next_pass(world, accounts, tmp_path,
                                                             monkeypatch):
    monkeypatch.setattr(world.orch, "PROJECTS", tmp_path / "projects")
    world.run("account", "--spill", "1:98:2")
    usage_at(world, 90)  # not reached: the limit alone moves it
    idle_with_status(world, W1, context_tokens=300_000)
    transcript(world, "s-new", PROMPT, LIMIT)

    world.run("watchdog")

    acc = json.loads((world.root / "accounts.json").read_text())
    assert not acc["spill"]["active"]
    assert [j["pane"] for j in accounts] == [W1] and accounts.handoffs == []
    assert any("usage limit" in e["body"] for e in world.events() if e["kind"] == "account")


def pending(world):
    return json.loads((world.root / "accounts.json").read_text())["switch"]


def queue(world, active=True, **switches):
    """The rule 1:98:2, fired or not, with these pending switches (w1_p1="spill"; None is one
    queued by hand)."""
    world.root.mkdir(parents=True, exist_ok=True)
    fired = {"window": "seven_day", "used": 98, "since": T0, "resets_at": T0 + 86400}
    (world.root / "accounts.json").write_text(json.dumps({
        "spill": {"from": "1", "at": 98, "to": "2", "time": T0, "active": fired if active else None},
        "switch": {pane.replace("_", ":"): dict(
            {"account": "2", "time": T0, "when": "idle"}, **({"reason": reason} if reason else {}))
            for pane, reason in switches.items()}}))


@pytest.mark.parametrize("how", ["reset", "reading", "ended before"])
def test_the_rules_pending_switches_go_when_it_stops_being_active(world, accounts, how):
    queue(world, active=how != "ended before", w1_p1="spill", w1_p2=None)
    for pane in (W1, W2):
        world.agent(pane, "working")
        world.turn_end(pane)
    if how == "reset":
        world.t = T0 + 86400
    elif how == "reading":
        usage_at(world, 3)

    world.run("watchdog")

    assert active_spill(world) is None
    assert set(pending(world)) == {W2}  # by hand: kept


def test_a_limit_switch_outlives_the_rule_only_while_its_agent_is_at_the_limit(world, accounts):
    queue(world, active=False, w1_p1="limit", w1_p2="limit")
    for pane in (W1, W2):
        world.agent(pane, "working")
        world.turn_end(pane)
    transcript(world, f"s-{W1}", PROMPT, LIMIT, PROMPT)
    transcript(world, f"s-{W2}", PROMPT, LIMIT, PROMPT, REPLY)

    world.run("watchdog")

    assert set(pending(world)) == {W1}


FIVE_HOUR = "You've hit your 5-hour limit · resets 3pm (Europe/Bucharest)"
WEEKLY = "You've hit your weekly limit · resets 7am (Europe/Bucharest)"


@pytest.mark.parametrize("pending_one", [False, True], ids=["none pending", "one pending"])
@pytest.mark.parametrize("text, window, length", [
    (WEEKLY, "seven_day", 7 * 86400), (FIVE_HOUR, "five_hour", 5 * 3600)], ids=["week", "5 hours"])
@pytest.mark.parametrize("when, moves", [
    ("before the reset", True), ("after it", False), ("after it, with a new reading", False),
    ("reset time unknown", True), ("other window reset", True)])
def test_a_limit_moves_its_agent_only_until_its_window_resets(world, accounts, text, window,
                                                              length, when, moves, pending_one):
    queue(world, active=False, **({"w1_p1": "limit"} if pending_one else {}))
    idle_with_status(world, W1, context_tokens=300_000)  # only a limit resumes one this large
    transcript(world, "s-new", PROMPT, limit_at(T0 - 60, text))
    other = "five_hour" if window == "seven_day" else "seven_day"
    world.t = T0 + 3601
    if when == "before the reset":
        world.t = T0
        usage_at(world, 90, window=window, resets_in=3600)
    elif when == "after it":  # the last reading there was
        usage_at(world, 90, window=window, resets_in=-1)
    elif when == "after it, with a new reading":
        usage_at(world, 3, window=window, resets_in=length - 1)
    elif when == "other window reset":
        usage_at(world, 90, window=other, resets_in=-1)

    world.run("watchdog")

    assert [j["pane"] for j in accounts] == ([W1] if moves else [])
    assert accounts.handoffs == [] and (moves or pending(world) == {})
    dropped = [e["body"] for e in world.events() if "switch dropped" in e["title"]]
    assert dropped == (["it is no longer at its usage limit"] if pending_one and not moves else [])


def test_a_limit_hit_again_after_the_reset_moves_its_agent(world, accounts):
    queue(world, active=False)
    idle_with_status(world, W1, context_tokens=300_000)
    world.t = T0 + 7200
    usage_at(world, 90, resets_in=7 * 86400 - 3600)  # the week began an hour ago
    transcript(world, "s-new", PROMPT, limit_at(T0 - 60), PROMPT, limit_at(T0 + 7100))

    world.run("watchdog")

    assert [j["pane"] for j in accounts] == [W1]


def runs_on_1_since(world, monkeypatch, started, before):
    """W1's process, on account 1 now. Its status is from the turn ends before that: a resume
    writes none."""
    idle_with_status(world, W1, account=before, context_tokens=300_000)
    monkeypatch.setattr(world.orch, "pane_claudes", lambda: {W1: (4242, "1")})
    monkeypatch.setattr(world.orch, "started_at", lambda pid: started if pid == 4242 else None)


@pytest.mark.parametrize("pending_one", [False, True], ids=["none pending", "one pending"])
@pytest.mark.parametrize("started, before, moves", [
    (T0 - 30, "2", False), (T0 - 90, "2", True), (None, "2", True), (T0 - 30, "1", True)],
    ids=["resumed on account 1 since", "started before the limit", "start unknown",
         "started again on the account of the limit"])
def test_an_agent_resumed_on_another_account_is_not_at_its_limit_there(
        world, accounts, monkeypatch, started, before, moves, pending_one):
    queue(world, active=False, **({"w1_p1": "limit"} if pending_one else {}))
    runs_on_1_since(world, monkeypatch, started, before)
    transcript(world, "s-new", PROMPT, limit_at(T0 - 60))

    world.orch.spill_pass(world.agents, world.orch.pane_claudes(), False)

    assert set(pending(world)) == ({W1} if moves else set())


def test_a_limit_hit_after_the_resume_counts(world, accounts, monkeypatch):
    queue(world, active=False)
    runs_on_1_since(world, monkeypatch, T0 - 30, "2")
    transcript(world, "s-new", PROMPT, limit_at(T0 - 60), PROMPT, limit_at(T0 - 10))

    world.orch.spill_pass(world.agents, world.orch.pane_claudes(), False)

    assert set(pending(world)) == {W1}


def test_a_process_start_is_read_from_proc(world, tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "7").mkdir(parents=True)
    (proc / "stat").write_text("cpu 1 2\nbtime 1000\nprocesses 5\n")
    ticks = 5 * os.sysconf("SC_CLK_TCK")
    (proc / "7" / "stat").write_text(f"7 (a) b) S {'0 ' * 18}{ticks} 0 0\n")
    monkeypatch.setattr(world.orch, "PROC", proc)

    assert world.orch.started_at(7) == 1005
    assert world.orch.started_at(8) is None and world.orch.started_at(None) is None


def test_a_dropped_switch_is_logged_with_the_reason_it_was_dropped_for(world, accounts):
    queue(world, active=False, w1_p1="spill")
    world.agents.clear()  # an empty list says nothing about the agent

    world.run("watchdog")

    [event] = [e for e in world.events() if "switch dropped" in e["title"]]
    assert event["body"] == "the spill rule is no longer active" and pending(world) == {}


def test_the_rules_switches_go_with_their_agent(world, accounts):
    queue(world, w1_p1="spill", w1_p2="limit", w1_p3=None, w1_p4="spill")
    world.agent("w1:p4", "working")

    world.run("watchdog")

    assert set(pending(world)) == {"w1:p3", "w1:p4"}  # by hand, and one with its agent


@pytest.mark.parametrize("ags", [{}, None], ids=["empty", "failed"])
def test_no_agent_list_drops_no_switch(world, accounts, monkeypatch, ags):
    queue(world, w1_p1="spill", w1_p2="limit")
    monkeypatch.setattr(world.orch, "agents", lambda: ags)

    world.run("watchdog")

    assert set(pending(world)) == {W1, W2}


def test_a_pane_whose_claude_still_runs_keeps_its_switch(world, accounts):
    queue(world, w1_p1="spill")  # herdr lists other agents, not this one
    world.turn_end(W1)

    world.run("watchdog")

    assert set(pending(world)) == {W1}


@pytest.mark.parametrize("fields", [{"trying": T0 - 60, "failed": None}, {}],
                         ids=["running", "waiting for its retry"])
def test_a_pane_in_a_takeover_keeps_its_switch(world, accounts, failed, fields):
    queue(world, w1_p1="spill", w1_p2="spill")  # W1: the old agent is out, the new one not in yet
    failed.write(**fields)
    failed.shell = "busy"

    world.run("watchdog")

    assert set(pending(world)) == {W1}


@pytest.mark.parametrize("state", ["ends", "fires", "there already", "run over", "lead missing"])
def test_a_dry_run_changes_nothing_on_disk(world, accounts, tmp_path, monkeypatch, state):
    pushed = push_log(tmp_path, monkeypatch)
    queue(world, active=state != "fires", w1_p1="spill", w1_p3="limit")
    idle_with_status(world, W1, account="2" if state == "there already" else "1")
    if state in ("run over", "lead missing"):
        start_run(world)
    if state == "ends":
        world.t = T0 + 86400
    elif state == "fires":
        usage_at(world, 99)
    elif state == "run over":
        world.t = T0 + 9 * 3600
    elif state == "lead missing":
        world.agents.pop(BOSS)
        (world.root / "watchdog.json").write_text(json.dumps({BOSS: {"missing": T0 - 3600}}))

    def files():
        return {p: p.read_bytes() for p in world.root.rglob("*") if p.is_file()}
    before, sent = files(), pushed()

    world.run("watchdog", "--dry-run")

    assert files() == before and pushed() == sent and accounts == []


# --- after a reboot -------------------------------------------------------------------------------

@pytest.fixture
def boot(world, accounts, monkeypatch):
    """A fleet that herdr restored: boot(pane, ...) puts an agent back, idle, in a new process
    (pid 5000 and up) while its status file is still from before. `boot.argv` is what each runs."""
    old = world.orch.pane_claudes
    new, argv, called = {}, {}, []

    def herdr(*args, **kw):
        called.append(args)
        return SimpleNamespace(returncode=boot.refuse, stdout="",
                               stderr='{"error": {"code": "agent_name_taken"}}' if boot.refuse else "")

    def boot(pane, account="1", args=(), name=None, **record):
        idle_with_status(world, pane, **{"pid": 777, "account": "2", **record})
        back(pane, account, args, name)

    def back(pane, account="1", args=(), name=None, session="s-new"):
        world.agent(pane, "idle", session=session)
        if name:
            world.agents[pane]["name"] = name
        pid = 5000 + len(argv)
        new[pane] = (pid, account)
        argv[pid] = ["claude", *args]
    monkeypatch.setattr(world.orch, "herdr", herdr)
    monkeypatch.setattr(world.orch, "pane_claudes", lambda: {**old(), **new})
    monkeypatch.setattr(world.orch, "is_claude", lambda pid: pid == 4242 or pid in argv)
    monkeypatch.setattr(world.orch.orch_os, "argv", lambda pid: argv[pid])

    def environ(pid):
        pane, account = next(((p, a) for p, (n, a) in new.items() if n == pid), (W1, "1"))
        return {"HERDR_PANE_ID": pane, **({} if account == "1" else {
            "CLAUDE_CONFIG_DIR": str(world.orch.account_dir(account))})}
    monkeypatch.setattr(world.orch.orch_os, "environ", environ)
    monkeypatch.setattr(world.orch.orch_os, "parent", lambda pid: 0)  # not this machine's processes
    boot.back, boot.new, boot.refuse = back, new, 0
    boot.renames = lambda: [c[2:] for c in called if c[:2] == ("agent", "rename")]
    return boot


HERDRS = ("--resume", "s-new")  # herdr's own command: no account, no flags


def fire(world):
    world.run("account", "--spill", "1:98:2")
    usage_at(world, 98)


def test_a_boot_starts_no_wave_of_handoffs(world, accounts, boot):
    panes = [f"w1:p{n}" for n in range(10, 20)]
    for n, pane in enumerate(panes):
        boot(pane, args=HERDRS, context_tokens=300_000 if n % 2 else 20_000)
    fire(world)

    for _ in range(3):
        world.run("watchdog")
        world.t += 300
        usage_at(world, 98)

    assert accounts.handoffs == [] and accounts == [] and world.prompts == []
    queued = pending(world)
    assert set(queued) == set(panes) and {s["reason"] for s in queued.values()} == {"spill"}


@pytest.mark.parametrize("by", ["the rule", "hand"])
def test_a_switch_waits_for_the_first_turn_of_an_agent_that_came_back(world, accounts, boot, by):
    boot(W1, args=HERDRS, context_tokens=300_000)
    if by == "hand":
        world.run("account", W1, "2", "--when-idle")
    else:
        fire(world)
    world.run("watchdog")
    assert accounts.handoffs == [] and W1 in pending(world)

    idle_with_status(world, W1, pid=boot.new[W1][0], context_tokens=300_000)  # it was used
    world.run("watchdog")

    assert [h[0] for h in accounts.handoffs] == [W1]


@pytest.mark.parametrize("why", ["its process runs", "no record of its session"])
def test_an_agent_that_did_not_come_back_is_switched_as_before(world, accounts, boot, why):
    boot(W1, args=HERDRS, context_tokens=300_000, pid=4242 if why == "its process runs" else 777)
    if why != "its process runs":  # another session than the record's
        boot.back(W1, session="s-other")
    fire(world)

    world.run("watchdog")

    assert [h[0] for h in accounts.handoffs] == [W1]


def test_a_name_comes_back_with_its_session(world, accounts, boot):
    idle_with_status(world, W1, account="2")
    world.agents[W1]["name"] = "spare"
    world.agent(W2, "idle")
    world.run("watchdog")
    del world.agents[W1]  # herdr is back, but restores agents only once a client is attached
    world.run("watchdog")

    boot.back(W1, "2")
    world.run("watchdog")
    assert boot.renames() == [(W1, "spare")]

    world.agents[W1]["name"] = "spare"
    world.run("watchdog")
    assert len(boot.renames()) == 1
    boot.back(W1, "2", session="s-other")  # someone else's session in that pane
    world.run("watchdog")
    assert len(boot.renames()) == 1


@pytest.mark.parametrize("now, expected", [(None, []), ("lead", [(W1, "lead")])],
                         ids=["removed", "changed"])
def test_a_name_somebody_changed_is_not_put_back(world, accounts, boot, now, expected):
    idle_with_status(world, W1, account="2")
    world.agents[W1]["name"] = "spare"
    world.run("watchdog")
    world.agents[W1]["name"] = now
    world.run("watchdog")

    boot.back(W1, "2")
    world.run("watchdog")

    # The control: a name that was there last does come back.
    idle_with_status(world, W2, account="2")
    world.agents[W2]["name"] = "tester"
    world.run("watchdog")
    boot.back(W2, "2")
    world.run("watchdog")
    assert [r for r in boot.renames() if r[0] == W1][:1] == expected
    assert (W2, "tester") in boot.renames()


def test_a_name_herdr_refuses_is_logged_once(world, accounts, boot):
    idle_with_status(world, W1, account="2")
    world.agents[W1]["name"] = "spare"
    world.run("watchdog")
    boot.back(W1, "2")
    boot.refuse = 1

    world.run("watchdog")
    world.run("watchdog")

    assert boot.renames() == [(W1, "spare")]
    [event] = [e for e in world.events() if "spare" in e["body"]]
    assert event["kind"] == "restore" and event["pane"] == W1


def test_agents_that_came_back_differently_are_reported_once(world, accounts, boot, tmp_path,
                                                             monkeypatch):
    pushed = push_log(tmp_path, monkeypatch)
    boot(W1, args=HERDRS)
    boot(W2, args=HERDRS, account="1", relaunch=["--effort", "high"])  # the right account, no flags

    world.run("watchdog")
    world.run("watchdog")

    [event] = [e for e in world.events() if e["kind"] == "restore"]
    for part in (W1, W2, "account 2", "--dangerously-skip-permissions", "--effort high"):
        assert part in event["body"]
    assert len(pushed()) == 1
    assert accounts == [] and accounts.handoffs == [] and world.prompts == []  # left as they are

    boot.back(W1, args=HERDRS)  # the next boot: another process
    world.run("watchdog")
    [_, event] = [e for e in world.events() if e["kind"] == "restore"]
    assert W1 in event["body"] and W2 not in event["body"]


def test_an_agent_that_came_back_as_it_was_is_not_reported(world, accounts, boot):
    flags = ["--dangerously-skip-permissions", "--model", "claude-haiku-5-5"]
    boot(W1, account="2", args=[*HERDRS, *flags])  # with the command we reported
    boot("w1:p3", args=["--resume", "s-new", "--verbose"])  # by hand, on another account
    boot(W2, args=HERDRS)  # the control

    world.run("watchdog")

    [event] = [e for e in world.events() if e["kind"] == "restore"]
    assert W2 in event["body"] and W1 not in event["body"] and "w1:p3" not in event["body"]


def test_an_agent_without_flags_that_came_back_on_its_account_is_not_reported(world, accounts, boot):
    boot(W1, account="2", args=HERDRS, relaunch=[])  # the command line is herdr's, the account isn't
    boot(W2, args=HERDRS, relaunch=[])  # the control: it came back on account 1

    world.run("watchdog")

    [event] = [e for e in world.events() if e["kind"] == "restore"]
    assert W2 in event["body"] and W1 not in event["body"]


def test_a_dry_run_restores_and_reports_nothing(world, accounts, boot, capsys):
    idle_with_status(world, W1, account="2")
    world.agents[W1]["name"] = "spare"
    world.run("watchdog")
    boot.back(W1, args=HERDRS)
    boot(W2, args=HERDRS)

    def files():
        return {p: p.read_bytes() for p in world.root.rglob("*") if p.is_file()}
    before = files()
    capsys.readouterr()

    world.run("watchdog", "--dry-run")

    out = capsys.readouterr().out
    assert files() == before and boot.renames() == []
    assert f"would name {W1} spare" in out and f"would report {W2}" in out


def test_a_claude_inside_the_agents_turn_is_not_a_new_process(world, accounts, boot, monkeypatch):
    """pane_claudes can find the `claude -p` of a turn instead of the agent."""
    boot.back(W1, "2", name="spare")
    main = boot.new[W1][0]
    world.run("watchdog")
    boot.back(W1, "2", args=["-p", "look"])  # and somebody removed the name meanwhile
    inner = boot.new[W1][0]
    monkeypatch.setattr(world.orch.orch_os, "parent", lambda pid: main if pid == inner else 1)
    world.run("watchdog")

    assert boot.renames() == []
    assert json.loads((world.root / "names.json").read_text())[W1] == {
        "session": "s-new", "pid": main, "name": None}


def test_a_name_is_tried_again_when_herdr_does_not_answer(world, accounts, boot, monkeypatch):
    idle_with_status(world, W1, account="2")
    world.agents[W1]["name"] = "spare"
    world.run("watchdog")
    boot.back(W1, "2")
    answering = world.orch.herdr

    def hangs(*args, **kw):
        raise subprocess.TimeoutExpired("herdr", 60)
    monkeypatch.setattr(world.orch, "herdr", hangs)
    world.run("watchdog")
    monkeypatch.setattr(world.orch, "herdr", answering)
    world.run("watchdog")

    assert boot.renames() == [(W1, "spare")]


def test_an_agent_that_had_no_account_and_no_flags_came_back_as_it_was(world, accounts, boot):
    boot(W1, args=HERDRS, relaunch=[])
    status = world.root / "agents" / "w1-p1.json"
    status.write_text(json.dumps(dict(json.loads(status.read_text()), account="1")))

    world.run("watchdog")

    assert [e for e in world.events() if e["kind"] == "restore"] == []


def test_is_claude(world):
    assert world.orch.is_claude(os.getpid()) is False  # pytest
    assert world.orch.is_claude(None) is False and world.orch.is_claude(2 ** 30) is False


def test_the_tailnet_name_is_tailscales_self_hostname_asked_once(world, monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(stdout=json.dumps({"Self": {"HostName": "box3",
                                                           "DNSName": "box3.tail.ts.net."}}))
    monkeypatch.setattr(world.orch, "_TAILNET_NAME", [])
    monkeypatch.setattr(world.orch.subprocess, "run", run)
    assert world.orch.machine_name() == "box3" and world.orch.machine_name() == "box3"
    assert calls == [["tailscale", "status", "--json"]]
    world.orch.CONFIG.parent.mkdir(parents=True)
    world.orch.CONFIG.write_text("ORCH_TOKEN=x\nORCH_MACHINE=build-box\n")
    assert world.orch.machine_name() == "build-box"
    monkeypatch.setattr(world.orch, "_TAILNET_NAME", [])
    monkeypatch.setattr(world.orch.subprocess, "run", lambda cmd, **kw: SimpleNamespace(stdout=""))
    assert world.orch.tailnet_name() is None


TRUST_2_1_353 = ("Accessing workspace:\n /home/nao/Desktop/Projects/x\n\n Quick safety check: Is this a\n"
                 " project you created or one you trust?\n\n Trust this folder?\n ❯ 1. Yes, I trust this folder\n"
                 "   2. No, exit\n\n enter to confirm · esc to\n cancel\n")
TRUST_2_1_318 = " ❯ No, exit\n   Yes, I trust this folder\n\n Enter to confirm · Esc to cancel\n"
RC_PANEL = " Remote Control\n ❯ 1. Disconnect this session\n   2. Show QR code\n\n esc to\n close\n"
SHELL_AFTER_TRUST = TRUST_2_1_353 + "\nnao@spade:~/x$ ls\nREADME.md hooks tests\nnao@spade:~/x$ git status\nOn branch main\nnao@spade:~/x$ \n"


@pytest.mark.parametrize("screen, expected", [
    (TRUST_2_1_353, True), (TRUST_2_1_318, True), (SHELL_AFTER_TRUST, False), (RC_PANEL, False)])
def test_trust_question_is_recognised_in_any_case(world, screen, expected):
    assert world.orch.at_trust_question(screen.splitlines()) is expected


@pytest.mark.parametrize("screen, expected", [
    (TRUST_2_1_353, True), (TRUST_2_1_318, True), (RC_PANEL, True),
    (SHELL_AFTER_TRUST, False), ("just a chat\n> \n", False)])
def test_at_dialog_is_recognised_in_any_case(world, monkeypatch, screen, expected):
    monkeypatch.setattr(world.orch, "screen_lines", lambda *a, **k: screen.splitlines())
    assert world.orch.at_dialog(W1) is expected
