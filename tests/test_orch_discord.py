"""Tests for hooks/orch_discord.py: alerts and answers through Discord. Discord is a local HTTP
server and herdr a program on PATH, so nothing leaves the machine and no real pane is prompted.
The acceptance criteria (AC) are in docs/specs/2026-12-16-discord-answers.md."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

REPO = Path(__file__).resolve().parent.parent
ORCH, HOOK = REPO / "hooks" / "orch.py", REPO / "hooks" / "context-handoff.py"
BOSS, BOSS2, W1 = "w1:p0", "w2:p0", "w1:p1"
OWNER, STRANGER, BOT, CHANNEL = "1001", "2002", "3003", "4004"
TOKEN = "bot-token-that-must-not-leak"
EYES, CHECK = "\N{EYES}", "\N{WHITE HEAVY CHECK MARK}"
MINUTE = 60

# agents.json holds the fleet. A prompt is logged; to a pane in "refuse" it fails.
HERDR = """#!{python}
import json, sys
from pathlib import Path
here, args = Path({here!r}), sys.argv[1:]
cfg = json.loads((here / "agents.json").read_text())
if args[:2] == ["agent", "list"]:
    print(json.dumps({{"result": {{"agents": list(cfg["agents"].values())}}}}))
elif args[:2] == ["agent", "get"]:
    print(json.dumps({{"result": {{"agent": cfg["agents"].get(args[2], {{}})}}}}))
elif args[:2] == ["agent", "read"]:
    print(cfg["screens"].get(args[2], ""))
elif args[:2] == ["agent", "prompt"]:
    if args[2] in cfg["refuse"]:
        sys.exit(1)
    with open(here / "prompts.jsonl", "a") as f:
        f.write(json.dumps(args[2:4]) + "\\n")
"""


# By the names Discord shows them under.
PERMISSIONS = {"View Channels": 1 << 10, "Send Messages": 1 << 11, "Add Reactions": 1 << 6,
               "Read Message History": 1 << 16, "Create Public Threads": 1 << 35,
               "Send Messages in Threads": 1 << 38}


class Discord:
    """The part of Discord's REST API the bot may use, with its limits."""

    def __init__(self):
        self.now = time.time
        self.count = 0
        self.channels = {CHANNEL: {"id": CHANNEL, "type": 0, "name": "general",
                                   "guild_id": "7007"}}
        self.messages = {CHANNEL: []}
        self.reactions = set()  # (message id, emoji)
        self.requests = []  # (method, path, body)
        self.status_for = lambda method, path: None  # a failure to answer with
        self.hang = None  # an Event: requests wait for it
        self.intent, self.permissions = 1 << 19, sum(PERMISSIONS.values())
        self.lock = threading.RLock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_any(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                url = urlparse(self.path)
                if fake.hang:
                    fake.hang.wait(60)
                with fake.lock:
                    fake.requests.append((self.command, url.path, body))
                    if self.headers.get("Authorization") != f"Bot {TOKEN}":
                        code, out = 401, {"message": "401: Unauthorized"}
                    elif not (self.headers.get("User-Agent") or "").startswith("DiscordBot ("):
                        code, out = 403, {"message": "error code: 1010"}
                    else:
                        failed = fake.status_for(self.command, url.path)
                        code, out = ((failed, {"message": "broken", "retry_after": 0.01}) if failed else
                                     fake.answer(self.command, url.path, parse_qs(url.query), body))
                data = b"" if out is None else json.dumps(out).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the bot gave up waiting
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def new_id(self):
        """A snowflake: Discord's ids hold their time."""
        self.count += 1
        return str((int(self.now() * 1000) - 1420070400000 << 22) + self.count)

    def add(self, channel, author, content, **fields):
        message = {"id": self.new_id(), "channel_id": channel, "type": 0, "content": content,
                   "author": {"id": author, "bot": author == BOT}, "mentions": [],
                   "timestamp": datetime.fromtimestamp(self.now(), timezone.utc).isoformat(),
                   **fields}
        self.messages[channel].append(message)
        return message

    def new_thread(self, parent, name, thread_id):
        self.channels[thread_id] = {"id": thread_id, "type": 11, "name": name, "parent_id": parent,
                                    "thread_metadata": {"archived": False}}
        self.messages[thread_id] = []
        return self.channels[thread_id]

    def answer(self, method, path, query, body):
        parts = [unquote(p) for p in path.strip("/").split("/")]
        if (method, path) == ("GET", "/applications/@me"):
            return 200, {"id": BOT, "flags": self.intent}
        if (method, path) == ("GET", "/users/@me"):
            return 200, {"id": BOT, "bot": True}
        if (method, path) == ("GET", f"/guilds/7007/members/{BOT}"):
            return 200, {"user": {"id": BOT}, "roles": ["8008"]}
        if (method, path) == ("GET", "/users/@me/guilds"):
            return 200, [{"id": "7007", "name": "Home", "permissions": str(self.permissions)}]
        if parts[0] != "channels" or parts[1] not in self.channels:
            return 404, {"message": "Unknown Channel", "code": 10003}
        channel, rest = parts[1], parts[2:]
        if not rest and method == "GET":
            return 200, self.channels[channel]
        if not rest and method == "PATCH":
            self.channels[channel]["thread_metadata"].update(
                {k: v for k, v in body.items() if k in ("archived", "locked")})
            self.channels[channel].update({k: v for k, v in body.items() if k == "name"})
            return 200, self.channels[channel]
        if rest == ["messages"] and method == "GET":
            found = self.messages[channel]
            if "after" in query:
                found = [m for m in found if int(m["id"]) > int(query["after"][0])]
                found = found[:int(query.get("limit", ["50"])[0])]
            return 200, found[::-1][:int(query.get("limit", ["50"])[0])]
        if not rest and method == "DELETE":
            return 200, self.channels.pop(channel)
        if rest == ["messages"] and method == "POST":
            if not body.get("content") or len(body["content"]) > 2000:
                return 400, {"message": "Invalid Form Body", "code": 50035}
            if body.get("enforce_nonce"):
                for m in self.messages[channel]:
                    if m.get("nonce") == str(body["nonce"]):
                        return 200, m
            fields = {"allowed_mentions": body.get("allowed_mentions")}
            if body.get("nonce") is not None:
                fields["nonce"] = str(body["nonce"])
            if body.get("message_reference"):
                fields["message_reference"] = body["message_reference"]
            if self.channels[channel]["type"] == 11:  # writing in a thread opens it again
                self.channels[channel]["thread_metadata"]["archived"] = False
            return 200, self.add(channel, BOT, body["content"], **fields)
        if rest == ["threads"] and method == "POST":
            if not 1 <= len(body["name"]) <= 100:
                return 400, {"message": "Invalid Form Body", "code": 50035}
            notice = self.add(channel, BOT, body["name"], type=18)
            return 201, self.new_thread(channel, body["name"], notice["id"])
        if rest[0] == "messages" and rest[2:] == ["threads"] and method == "POST":
            if not 1 <= len(body["name"]) <= 100:
                return 400, {"message": "Invalid Form Body", "code": 50035}
            return 201, self.new_thread(channel, body["name"], rest[1])
        if rest[0] == "messages" and rest[2:3] == ["reactions"] and method == "PUT":
            self.reactions.add((rest[1], rest[3]))
            return 204, None
        return 404, {"message": "404: Not Found"}

    # --- what a test does and looks at

    def say(self, channel, text, user=OWNER, reply_to=None):
        fields = {"type": 19, "message_reference": {"message_id": reply_to, "channel_id": channel}
                  } if reply_to else {}
        with self.lock:
            return self.add(channel, user, text, **fields)["id"]

    def sent(self, channel=None):
        """The bot's messages, in one channel or thread or in all."""
        with self.lock:
            return [m for c, ms in self.messages.items() if channel in (None, c) for m in ms
                    if m["author"]["id"] == BOT and m["type"] != 18]

    def threads(self):
        with self.lock:
            return [c for c in self.channels.values() if c["type"] == 11]


@pytest.fixture
def discord():
    fake = Discord()
    yield fake
    if fake.hang:
        fake.hang.set()
    fake.server.shutdown()
    fake.server.server_close()


class Machine:
    """One machine: its home, its herdr and the orch module, whose clock is `t`."""

    def __init__(self, home, name, discord, monkeypatch):
        self.home, self.name, self.patch, self.t = home, name, monkeypatch, time.time()
        self.root = home / ".claude" / "handoffs"
        self.bin = home / "bin"
        self.bin.mkdir(parents=True)
        (self.bin / "herdr").write_text(HERDR.format(python=sys.executable, here=str(self.bin)))
        (self.bin / "herdr").chmod(0o755)
        self.fleet = {"agents": {}, "refuse": [], "screens": {}}
        self.env = home / ".config" / "orch" / ".env"
        self.env.parent.mkdir(parents=True)
        self.env.write_text(f"ORCH_MACHINE={name}\nORCH_DISCORD_TOKEN={TOKEN}\n"
                            f"ORCH_DISCORD_USER={OWNER}\nORCH_DISCORD_CHANNEL={CHANNEL}\n"
                            f"ORCH_DISCORD_API={discord.url}\n")
        self.agent(BOSS, "idle")
        self.spawned = []  # (command, what it printed)
        self.enter()
        self.orch = self.load("orch", ORCH)
        monkeypatch.setattr(self.orch, "now", lambda: self.t)
        self.wait_for_children(self.orch)

    def load(self, name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def wait_for_children(self, module):
        """What orch starts detached runs to its end here, so a test needs no waiting."""
        def spawn(command, **kw):
            out = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, env=kw.get("env"), timeout=60, check=False)
            self.spawned.append((command, out.stdout.decode()))
        self.patch.setattr(module.orch_os, "spawn_detached", spawn)

    def environ(self):
        return {"HOME": str(self.home), "USERPROFILE": str(self.home),
                "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}

    def enter(self):
        self.patch.setenv("HOME", str(self.home))
        self.patch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        for name in ("ORCH_NOTIFY_CMD", "HERDR_PANE_ID", "HERDR_ENV", "CLAUDE_CONFIG_DIR"):
            self.patch.delenv(name, raising=False)

    def run(self, *argv, pane=BOSS):
        self.enter()
        self.patch.setitem(sys.modules, "orch", self.orch)
        self.patch.delitem(sys.modules, "orch_discord", raising=False)  # it holds its orch
        if argv[0] == "ask":  # also one from before `orch ask` had rules: no options, or longer
            self.patch.setattr(self.orch, "check_question", lambda text, options: None, raising=False)
        return self.orch.main(["--orch", pane, *argv])

    def poll(self):
        assert self.run("discord", "poll") == 0

    def agent(self, pane, status, session=None, name=None):
        self.fleet["agents"][pane] = {
            "pane_id": pane, "agent_status": status, "completion_seq": 1, "state_change_seq": 1,
            "agent_session": {"value": session or "s-" + pane.replace(":", "-")},
            **({"name": name} if name else {})}
        self.save_fleet()

    def refuse(self, *panes):
        self.fleet["refuse"] = list(panes)
        self.save_fleet()

    def save_fleet(self):
        (self.bin / "agents.json").write_text(json.dumps(self.fleet))

    def prompts(self):
        path = self.bin / "prompts.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def start_run(self, goal="release 6", pane=BOSS, project="webshop", workers=f"{W1}=builder"):
        folder = self.home / project
        folder.mkdir(exist_ok=True)
        self.patch.chdir(folder)
        self.run("run", "start", "--until", "+8h", "--goal", goal, "--workers", workers, pane=pane)

    def turn_end(self, pane, last, session=None, report=None):
        path = self.root / "agents" / f"{pane.replace(':', '-')}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "pane": pane, "session": session or "s-" + pane.replace(":", "-"), "event": "Stop",
            "time": self.t, "last": last, "background_tasks": [],
            **({"report": report} if report else {})}))

    def transcript(self, pane, *records):
        path = self.home / ".claude" / "projects" / "p" / f"s-{pane.replace(':', '-')}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(self.t, timezone.utc).isoformat().replace("+00:00", "Z")
        with open(path, "a") as f:
            for record in records:
                f.write(json.dumps({"timestamp": stamp, **record}) + "\n")

    def events(self, kind):
        path = self.root / "events.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        return [e for e in map(json.loads, lines) if e["kind"] == kind]

    def questions(self, pane=BOSS):
        path = self.root / "runs" / f"{pane.replace(':', '-')}.json"
        return json.loads(path.read_text()).get("questions") or []


@pytest.fixture
def box(tmp_path, monkeypatch, discord):
    machine = Machine(tmp_path / "box1", "box1", discord, monkeypatch)
    discord.now = lambda: machine.t
    return machine


@pytest.fixture
def thread(box, discord):
    """A run with its thread open and everything in it read."""
    box.start_run()
    box.poll()
    [found] = discord.threads()
    return found["id"]


def ask(box, discord, thread, *argv, text="Merge PR #4?"):
    """Ask, and return the id of the question's message in the thread."""
    box.run("ask", text, *argv)
    return discord.sent(thread)[-1]["id"]


def loose(discord):
    """The id of the thread for what belongs to no run."""
    [found] = [t["id"] for t in discord.threads() if t["name"].endswith((" / w9:p9", " / alerts"))]
    return found


DEPLOY = ("--option", "Wait", "--option", "Deploy it", "--danger", "deploy")


# --- sending ----------------------------------------------------------------------------------

def test_a_question_says_everything_needed_to_answer_it(box, discord, thread):  # AC1
    box.run("ask", "Which way? " + "x" * 900, *DEPLOY, "--default", "Wait", "--by", "+2h")

    [q] = box.questions()
    message = discord.sent(thread)[-1]
    text = message["content"]
    assert "box1" in text and BOSS in text and "Which way?" in text
    assert text.count("x") >= 500 and "x" * 600 not in text  # cut at 600 characters in all
    assert re.search(r"1\W+Wait", text) and re.search(r"2\W+Deploy it.*deploy", text)
    assert box.orch.clock(q["default_at"]) in text and "orch answer" not in text


def test_a_question_without_options_or_default_says_neither(box, discord, thread):  # AC1
    ask(box, discord, thread, text="What name?")
    text = discord.sent(thread)[-1]["content"]
    assert "What name?" in text and "None" not in text and "default" not in text.lower()


@pytest.mark.parametrize("kind, extra", [
    ("account-failed", {}), ("respawn-dialog", {}), ("orch-missing", {}), ("orch-blocked", {}),
    ("orch-stopped", {}), ("orch-not-acting", {}), ("test", {}), ("restore", {}),
    ("respawn-failed", {"final": True})])
def test_problems_are_sent(box, discord, thread, kind, extra):  # AC2
    before = len(discord.sent())
    box.orch.emit(kind, "A title", "what happened", BOSS, push=True, **extra)
    [message] = discord.sent()[before:]
    assert "A title" in message["content"] and "what happened" in message["content"]


@pytest.mark.parametrize("kind, push, extra", [
    ("run-ended", True, {}), ("spill", True, {}), ("account", False, {}), ("report", False, {}),
    ("restore", False, {}), ("respawn-failed", True, {"final": False})])
def test_the_rest_is_not_sent(box, discord, thread, kind, push, extra):  # AC2
    before = len(discord.requests)
    box.orch.emit(kind, "A title", "what happened", BOSS, push=push, **extra)
    assert len(discord.requests) == before


def test_the_agents_that_came_back_differently_are_one_message(box, discord, thread):
    """As the watchdog sends it: about several agents, so for the thread of no agent."""
    before = len(discord.sent())
    box.orch.emit("restore", "2 agent(s) came back differently on box1",
                  "they are left as they are:\n- w1:p1 had account 2\n- w1:p2 had --effort high", None,
                  push=True)
    [message] = discord.sent()[before:]
    assert "w1:p1 had account 2" in message["content"] and "w1:p2 had --effort high" in message["content"]
    assert message["channel_id"] != thread


def test_the_handoff_hooks_alerts_are_sent_too(box, discord, thread):  # AC2
    hook = box.load("context_handoff", HOOK)
    box.wait_for_children(hook)
    hook.emit("respawn-dialog", "Takeover waits at a dialog", "answer it there", BOSS, push=True)
    assert "answer it there" in discord.sent(thread)[-1]["content"]


def test_an_alert_pings_the_owner_and_nobody_else(box, discord, thread):  # AC4
    ask(box, discord, thread, text="@everyone <@2002> <@&5> ok?")
    message = discord.sent(thread)[-1]
    assert f"<@{OWNER}>" in message["content"]
    assert message["allowed_mentions"] == {"parse": [], "users": [OWNER]}


def test_no_message_can_ping_anybody_else(box, discord, thread):  # AC4
    discord.say(thread, "@everyone how is it going?")
    discord.say(CHANNEL, "@everyone hello")
    box.start_run(goal="@everyone")
    box.poll()
    assert discord.sent()
    for m in discord.sent():
        assert m["allowed_mentions"]["parse"] == []
        assert set(m["allowed_mentions"].get("users") or []) <= {OWNER}


def test_a_long_alert_still_fits(box, discord, thread):
    box.orch.emit("orch-stopped", "Stopped", "y" * 5000, BOSS, push=True)
    assert "yyy" in discord.sent(thread)[-1]["content"]


def test_a_failed_send_is_logged_without_the_token(box, discord, thread, capsys):  # AC3
    discord.status_for = lambda method, path: 500 if method == "POST" else None

    box.run("ask", "OK?")

    assert box.questions()[0]["text"] == "OK?"
    [event] = box.events("discord-failed")
    assert "500" in event["body"]
    out = capsys.readouterr()
    seen = [p.read_text() for p in box.root.rglob("*") if p.is_file()] + [out.out, out.err]
    seen += [json.dumps(s) for s in box.spawned]  # the command lines and what they printed
    assert TOKEN not in "".join(seen)


def test_an_alert_waits_for_the_rate_limit(box, discord, thread):  # AC3
    """2026-12-16: 83 of 108 alerts were lost to it."""
    left = [429, 429]
    discord.status_for = lambda method, path: left.pop() if left and method == "POST" else None
    box.run("ask", "OK?")
    assert "OK?" in discord.sent(thread)[-1]["content"] and box.events("discord-failed") == []


def test_an_alert_waits_out_a_long_rate_limit_without_holding_up_the_poll(
        box, discord, monkeypatch):  # AC3
    box.start_run()
    box.enter()
    monkeypatch.setitem(sys.modules, "orch", box.orch)
    monkeypatch.delitem(sys.modules, "orch_discord", raising=False)
    import orch_discord
    cfg = dict(orch_discord.settings(), machine="box1")
    left, slept = [64, 64], []
    real = orch_discord.call_once

    def limited(*args):
        if left:
            raise orch_discord.DiscordError("HTTP 429", 429, left.pop())
        return real(*args)

    def sleep(seconds):
        slept.append(seconds)
        with open(box.root / "discord.json.lock", "a") as f:
            assert box.orch.orch_os.try_lock(f)  # nobody waits for this
    monkeypatch.setattr(orch_discord, "call_once", limited)
    monkeypatch.setattr(orch_discord.time, "sleep", sleep)

    orch_discord.send(cfg, {"kind": "respawn-failed", "title": "Failed", "body": "for good",
                            "pane": BOSS})

    assert slept == [64, 64] and "for good" in discord.sent()[-1]["content"]


@pytest.mark.parametrize("kind", ["ask", "orch-stopped"])
def test_a_late_alert_never_enters_the_next_runs_thread(box, discord, thread, monkeypatch,
                                                        kind):  # AC5
    waiting = []
    monkeypatch.setattr(box.orch.orch_os, "spawn_detached", lambda cmd, **kw: waiting.append(cmd))
    if kind == "ask":
        box.run("ask", "About release 6?")
    else:
        box.orch.emit(kind, "Stopped", "About release 6?", BOSS, push=True)
    box.t += MINUTE
    box.start_run(goal="release 7")
    box.poll()

    subprocess.run(waiting[0], env=dict(os.environ, **box.environ()), timeout=60, check=True)
    box.poll()

    new = next(t["id"] for t in discord.threads() if t["name"].endswith("release 7"))
    assert not [m for m in discord.sent(new) if "About release 6?" in m["content"]]
    told = [m for m in discord.sent() if "About release 6?" in m["content"]]
    assert len(told) == (0 if kind == "ask" else 1)  # nobody is left to answer
    assert len(discord.threads()) == (2 if kind == "ask" else 3)
    assert told == ([] if kind == "ask" else discord.sent(loose(discord)))


def test_a_question_that_could_not_be_sent_is_sent_later_once(box, discord, thread):  # AC3
    discord.status_for = lambda method, path: 500 if method == "POST" else None
    box.run("ask", "OK?", "--option", "Yes", "--option", "No")
    box.run("ask", "Answered at the desk?")
    box.run("answer", box.questions()[1]["id"], "yes")
    discord.status_for = lambda method, path: None
    box.poll()
    assert not [m for m in discord.sent(thread) if "OK?" in m["content"]]  # its send may still run

    box.t += 2 * MINUTE
    box.poll()
    box.poll()

    [message] = [m for m in discord.sent(thread) if "OK?" in m["content"]]
    assert f"<@{OWNER}>" in message["content"]
    assert not [m for m in discord.sent(thread) if "at the desk" in m["content"]]
    discord.say(thread, "1", reply_to=message["id"])
    box.poll()
    assert box.questions()[0]["answer"] == "Yes"


def test_an_old_question_is_not_sent_again(box, discord, thread):  # AC3
    """2026-12-16: the first look after the install sent seven that were a month old."""
    discord.status_for = lambda method, path: 500 if method == "POST" else None
    box.run("run", "set", "--until", "+72h")
    box.run("ask", "OK?")
    discord.status_for = lambda method, path: None
    box.t += 25 * 3600
    box.poll()
    assert not [m for m in discord.sent(thread) if "OK?" in m["content"]]


@pytest.mark.parametrize("seen_by", ["an alert", "a poll"])
def test_a_thread_the_owner_deleted_is_opened_again(box, discord, thread, seen_by):  # AC5
    discord.answer("DELETE", f"/channels/{thread}", {}, None)
    if seen_by == "a poll":
        box.poll()
        box.poll()
    box.run("ask", "Still there?")
    [new] = discord.threads()
    assert new["id"] != thread and "Still there?" in discord.sent(new["id"])[-1]["content"]


def test_a_deleted_thread_of_a_run_that_ended_is_forgotten(box, discord, thread):  # AC5, AC19
    discord.answer("DELETE", f"/channels/{thread}", {}, None)
    box.run("run", "stop")
    box.poll()
    box.poll()
    asked = len(discord.requests)
    box.poll()
    assert len(discord.requests) == asked


def test_without_settings_nothing_is_sent(box, discord):
    box.env.write_text(f"ORCH_MACHINE=box1\nORCH_DISCORD_API={discord.url}\n")
    box.start_run()
    box.run("ask", "OK?")
    box.poll()
    assert discord.requests == [] and box.events("discord-failed") == []


def test_the_notify_command_still_runs(box, discord, thread, monkeypatch, tmp_path):
    script = tmp_path / "notify.py"
    script.write_text(f"import sys\nopen({str(tmp_path / 'got')!r}, 'w').write(sys.argv[2])\n")
    box.enter()
    monkeypatch.setenv("ORCH_NOTIFY_CMD", f"{sys.executable} {script}")
    box.orch.emit("orch-blocked", "Blocked", "at a dialog", BOSS, push=True)
    assert (tmp_path / "got").read_text() == "at a dialog"
    assert "at a dialog" in discord.sent(thread)[-1]["content"]


# --- threads ----------------------------------------------------------------------------------

def test_a_run_gets_one_thread_at_the_first_look(box, discord):  # AC5
    box.start_run()
    box.poll()
    box.poll()
    [thread] = discord.threads()
    assert thread["name"] == "webshop / box1 / release 6" and thread["parent_id"] == CHANNEL
    box.run("ask", "OK?")
    assert len(discord.threads()) == 1 and "OK?" in discord.sent(thread["id"])[-1]["content"]


def test_an_alert_before_the_first_look_opens_the_thread(box, discord):  # AC5
    box.start_run()
    box.run("ask", "OK?")
    box.poll()
    [thread] = discord.threads()
    assert [m for m in discord.sent(thread["id"]) if "OK?" in m["content"]]


def test_a_long_goal_fits_the_threads_name(box, discord):  # AC5
    box.start_run(goal="z" * 300)
    box.poll()
    [thread] = discord.threads()
    assert thread["name"].startswith("webshop / box1 / zzz") and len(thread["name"]) <= 100


def test_a_takeover_keeps_the_thread_and_a_new_run_gets_its_own(box, discord, thread):  # AC5
    box.agent(BOSS, "idle", session="the-next-one")
    box.run("ask", "Still here?")
    assert len(discord.threads()) == 1

    box.t += MINUTE
    box.start_run(goal="release 7")
    box.run("ask", "New one?")
    box.poll()

    old, new = discord.threads()
    assert old["id"] == thread and new["name"].endswith("release 7")
    assert old["thread_metadata"]["archived"] and not new["thread_metadata"]["archived"]
    assert "New one?" in "".join(m["content"] for m in discord.sent(new["id"]))


def test_a_workers_alert_goes_to_its_runs_thread(box, discord, thread):  # AC5
    box.orch.emit("respawn-dialog", "Takeover waits", "in the worker", W1, push=True)
    assert "in the worker" in discord.sent(thread)[-1]["content"]


def test_an_agent_without_a_run_gets_its_own_thread(box, discord):  # AC26
    box.agent("w9:p9", "idle", name="docs")
    box.run("ask", "Which branch?", pane="w9:p9")
    box.run("ask", "And which tag?", pane="w9:p9")
    [thread] = discord.threads()
    assert thread["name"] == "docs / box1 / w9:p9"
    assert ["Which branch?" in m["content"] or "And which tag?" in m["content"]
            for m in discord.sent(thread["id"])] == [True, True]
    assert discord.sent(CHANNEL) == []


def test_a_run_that_starts_takes_over_the_thread_of_its_pane(box, discord):  # AC26
    """An orchestrator asked between two runs: the question stays where the run goes on."""
    box.run("ask", "Deploy #75?")
    [before] = [dict(t) for t in discord.threads()]
    box.start_run(goal="deploy #75")
    box.poll()
    [thread] = discord.threads()
    assert thread["id"] == before["id"] and thread["name"] == "webshop / box1 / deploy #75"
    discord.say(thread["id"], "yes", reply_to=discord.sent(thread["id"])[0]["id"])
    discord.say(thread["id"], "how far are you?")
    box.poll()
    first, second = [text for _, text in box.prompts()]
    assert "yes" in first and "how far are you?" in second


@pytest.mark.parametrize("more", [False, True], ids=["alone", "with the run's own"])
def test_a_bare_number_counts_the_questions_from_before_the_run(box, discord, more):  # AC7, AC26
    box.run("ask", "Deploy #75?", "--option", "Yes", "--option", "No")
    box.start_run()
    box.poll()
    [thread] = discord.threads()
    if more:
        box.run("ask", "Merge #80?", "--option", "Merge", "--option", "Wait")
    discord.say(thread["id"], "1")
    box.poll()
    if more:
        told = discord.sent(thread["id"])[-1]["content"]
        assert box.prompts() == [] and "Deploy #75?" in told and "Merge #80?" in told
    else:
        assert "Yes" in box.prompts()[0][1]


def test_a_question_sent_late_joins_the_run_that_started_since(box, discord, monkeypatch):  # AC26
    waiting = []
    with monkeypatch.context() as patch:
        patch.setattr(box.orch.orch_os, "spawn_detached", lambda cmd, **kw: waiting.append(cmd))
        box.run("ask", "Deploy #75?")
        box.start_run()
        box.poll()
    subprocess.run(waiting[0], env=dict(os.environ, **box.environ()), timeout=60, check=True)
    [thread] = discord.threads()
    assert "Deploy #75?" in discord.sent(thread["id"])[-1]["content"]


def test_a_thread_that_cannot_be_renamed_is_still_taken_over(box, discord):  # AC26
    box.run("ask", "Deploy #75?")
    discord.status_for = lambda method, path: 500 if method == "PATCH" else None
    box.start_run()
    box.poll()
    box.run("ask", "OK?")
    [thread] = discord.threads()
    assert "OK?" in discord.sent(thread["id"])[-1]["content"]


def test_a_deleted_thread_is_not_taken_over(box, discord):  # AC5, AC26
    box.run("ask", "Deploy #75?")
    del discord.channels[discord.threads()[0]["id"]]
    box.start_run()
    box.poll()
    [thread] = discord.threads()
    assert thread["name"] == "webshop / box1 / release 6"


def test_an_agent_without_a_run_can_be_written_to(box, discord):  # AC14, AC26
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    said = discord.say(loose(discord), "what is it for?")
    box.poll()
    [(pane, text)] = box.prompts()
    assert pane == "w9:p9" and "what is it for?" in text and (said, EYES) in discord.reactions


def test_a_bare_number_answers_outside_a_run_too(box, discord):  # AC7, AC26
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", "--option", "main", "--option", "dev", pane="w9:p9")
    discord.say(loose(discord), "2")
    box.poll()
    assert "dev" in box.prompts()[0][1]


def test_the_thread_of_an_agent_without_a_run_closes_after_a_quiet_hour(box, discord):  # AC26
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    thread = loose(discord)
    box.t += 3 * 3600
    box.poll()
    assert not discord.channels[thread]["thread_metadata"]["archived"]  # its question is open
    discord.say(thread, "main", reply_to=discord.sent(thread)[0]["id"])
    box.poll()
    box.t += 50 * MINUTE
    box.poll()
    assert not discord.channels[thread]["thread_metadata"]["archived"]
    box.t += 20 * MINUTE
    box.poll()
    assert discord.channels[thread]["thread_metadata"]["archived"]
    assert "Nobody reads" in discord.sent(thread)[-1]["content"]
    asked = len(discord.requests)
    box.poll()
    assert len(discord.requests) == asked  # AC19


def quiet_thread(box, discord):
    """The thread of an agent without a run, with nothing open in it."""
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    thread = loose(discord)
    discord.say(thread, "main", reply_to=discord.sent(thread)[0]["id"])
    box.poll()
    return thread


def test_a_message_at_the_end_of_the_quiet_hour_still_arrives(box, discord):  # AC26
    thread = quiet_thread(box, discord)
    box.t += 59 * MINUTE
    discord.say(thread, "check the logs too")
    box.t += 2 * MINUTE
    box.poll()
    assert "check the logs too" in box.prompts()[-1][1]
    assert not discord.channels[thread]["thread_metadata"]["archived"]


def test_a_thread_that_could_not_be_read_is_not_closed(box, discord):  # AC26
    thread = quiet_thread(box, discord)
    box.t += 59 * MINUTE
    discord.say(thread, "check the logs too")
    box.t += 2 * MINUTE
    discord.status_for = lambda method, path: 500 if method == "GET" else None
    box.poll()
    discord.status_for = lambda method, path: None
    box.poll()
    assert "check the logs too" in box.prompts()[-1][1]


def test_an_open_question_survives_its_deleted_thread(box, discord):  # AC5, AC26
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", "--option", "main", "--option", "dev", pane="w9:p9")
    del discord.channels[loose(discord)]
    box.poll()
    thread = loose(discord)
    assert "Which branch?" in discord.sent(thread)[-1]["content"]
    discord.say(thread, "2")
    box.poll()
    assert "dev" in box.prompts()[0][1]


def test_a_message_delivered_late_still_gets_its_answer(box, discord):  # AC15, AC26
    thread = quiet_thread(box, discord)
    box.agent("w9:p9", "blocked")
    discord.say(thread, "how far are you?")
    box.poll()
    box.t += 23 * 3600 + 55 * MINUTE
    box.agent("w9:p9", "idle")
    box.poll()
    box.transcript("w9:p9", {"type": "user", "message": {"content": delivered(box)}})
    box.t += 10 * MINUTE
    box.turn_end("w9:p9", "Half way.")
    box.agent("w9:p9", "working")
    box.poll()  # a day after the owner wrote it
    box.agent("w9:p9", "idle")
    box.poll()
    assert discord.sent(thread)[-1]["content"] == "Half way."


def test_a_message_that_waits_keeps_the_thread_open_for_a_day(box, discord):  # AC26
    thread = quiet_thread(box, discord)
    box.agent("w9:p9", "blocked")
    discord.say(thread, "check the logs too")
    box.poll()
    box.t += 3 * 3600
    box.poll()
    assert not discord.channels[thread]["thread_metadata"]["archived"]
    box.t += 22 * 3600
    box.poll()
    assert discord.channels[thread]["thread_metadata"]["archived"]


def test_the_quiet_hour_starts_at_the_agents_answer(box, discord):  # AC26
    thread = quiet_thread(box, discord)
    discord.say(thread, "how far are you?")
    box.poll()
    box.transcript("w9:p9", {"type": "user", "message": {"content": delivered(box)}})
    box.t += 50 * MINUTE
    box.turn_end("w9:p9", "Half way.")
    box.poll()
    assert discord.sent(thread)[-1]["content"] == "Half way."
    box.t += 30 * MINUTE
    box.poll()
    assert not discord.channels[thread]["thread_metadata"]["archived"]
    box.t += 40 * MINUTE
    box.poll()
    assert discord.channels[thread]["thread_metadata"]["archived"]


def test_a_thread_opened_during_a_look_is_not_closed_by_it(box, discord, thread,
                                                           monkeypatch):  # AC26, AC27
    agents, sent = box.orch.agents, []

    def meanwhile():  # after the look has read the threads
        if not sent:
            sent.append(True)
            box.orch.emit("test", "Disk full", "look at it", push=True)
            box.orch.ask("w9:p9", "Which branch?")
        return agents()
    monkeypatch.setattr(box.orch, "agents", meanwhile)
    box.poll()
    assert sent and len(discord.threads()) == 3
    assert not any(t["thread_metadata"]["archived"] for t in discord.threads())
    assert box.events("discord-failed") == []


def test_a_thread_that_could_not_be_closed_is_closed_later(box, discord):  # AC26
    thread = quiet_thread(box, discord)
    box.t += 2 * 3600
    discord.status_for = lambda method, path: 500 if method == "PATCH" else None
    box.poll()
    discord.status_for = lambda method, path: None
    box.poll()
    assert discord.channels[thread]["thread_metadata"]["archived"]


def test_a_reply_to_an_alert_of_no_agent_is_told_so(box, discord, thread):  # AC27
    box.orch.emit("test", "Disk full", "look at it", push=True)
    found = loose(discord)
    said = discord.say(found, "fix it", reply_to=discord.sent(found)[0]["id"])
    box.poll()
    reply = discord.sent(found)[-1]
    assert reply["message_reference"]["message_id"] == said and "reaches an agent" in reply["content"]


def test_an_alert_of_no_agent_goes_to_the_machines_thread(box, discord, thread):  # AC27
    for title in ("Backup not checked", "Disk full"):
        box.orch.emit("test", title, "look at it", push=True)
        box.t += 5 * 3600
    found = loose(discord)
    assert discord.channels[found]["name"] == "box1 / alerts"
    assert len(discord.sent(found)) == 2 and discord.sent(CHANNEL) == []
    said = discord.say(found, "fix it")
    box.start_run()
    box.poll()
    assert box.prompts() == []
    reply = discord.sent(found)[-1]
    assert reply["message_reference"]["message_id"] == said and "reaches an agent" in reply["content"]
    box.t += 5 * 3600
    box.poll()
    assert not discord.channels[found]["thread_metadata"]["archived"]


def test_the_machines_thread_alone_needs_no_look(box, discord, thread):  # AC19, AC27
    box.run("run", "stop")
    box.poll()
    box.orch.emit("test", "Disk full", "look at it", push=True)
    asked = len(discord.requests)
    box.poll()
    assert len(discord.requests) == asked


def test_a_test_alert_from_an_agents_pane_goes_to_its_thread(box, discord, thread,
                                                             monkeypatch):  # AC27
    monkeypatch.setenv("HERDR_PANE_ID", W1)
    box.enter = lambda: None  # it clears the pane
    box.run("notify", "Hello", "from the worker")
    assert "from the worker" in discord.sent(thread)[-1]["content"]


@pytest.mark.parametrize("how", ["stopped", "ran out"])
def test_the_thread_of_a_run_that_ended_says_so_and_is_archived(box, discord, thread, how):  # AC5
    if how == "stopped":
        box.run("run", "stop")
    else:
        box.t += 9 * 3600
    box.poll()
    closing = discord.sent(thread)[-1]["content"]
    assert "over" in closing and f"<@{OWNER}>" not in closing
    assert discord.channels[thread]["thread_metadata"]["archived"]
    asked = len(discord.requests)
    box.poll()
    assert len(discord.requests) == asked  # AC19: nothing is left to look at


def test_a_message_to_a_run_that_ended_reaches_no_agent(box, discord, thread):  # AC17
    said = discord.say(thread, "one more thing")
    box.run("run", "stop")
    box.poll()
    assert box.prompts() == []
    [reply] = [m for m in discord.sent(thread)
               if (m.get("message_reference") or {}).get("message_id") == said]
    assert "over" in reply["content"]
    assert discord.channels[thread]["thread_metadata"]["archived"]


# --- answering --------------------------------------------------------------------------------

def test_a_number_picks_the_option(box, discord, thread):  # AC7, AC10
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    said = discord.say(thread, "2", reply_to=asked)

    box.poll()
    box.poll()

    [q] = box.questions()
    assert q["answer"] == "Wait" and q["answered"]
    [(pane, text)] = box.prompts()
    assert pane == BOSS and q["id"] in text and "Wait" in text
    assert (said, CHECK) in discord.reactions


@pytest.mark.parametrize("said", ["9", "0"])
def test_a_number_that_is_no_option_answers_nothing(box, discord, thread, said):  # AC7
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    said = discord.say(thread, said, reply_to=asked)
    box.poll()
    assert not box.questions()[0]["answered"] and box.prompts() == []
    assert discord.sent(thread)[-1]["message_reference"]["message_id"] == said


def test_other_text_is_the_answer_as_written(box, discord, thread):  # AC7
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    discord.say(thread, "merge, but squash it first", reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "merge, but squash it first"
    assert "merge, but squash it first" in box.prompts()[0][1]


def test_a_number_is_the_answer_itself_without_options(box, discord, thread):  # AC7
    asked = ask(box, discord, thread, text="How many workers?")
    discord.say(thread, "3", reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "3"


def test_a_bare_number_answers_the_only_open_question(box, discord, thread):  # AC7
    ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    discord.say(thread, " 1 ")
    box.poll()
    assert box.questions()[0]["answer"] == "Merge"


def test_a_bare_number_with_two_open_questions_answers_neither(box, discord, thread):  # AC7
    ask(box, discord, thread, "--option", "Merge", "--option", "Wait", text="First thing?")
    ask(box, discord, thread, "--option", "Yes", "--option", "No", text="Second thing?")
    discord.say(thread, "1")
    box.poll()
    assert not any(q["answered"] for q in box.questions()) and box.prompts() == []
    reply = discord.sent(thread)[-1]["content"]
    assert "First thing?" in reply and "Second thing?" in reply


def test_a_reply_answers_the_question_it_replies_to(box, discord, thread):  # AC7
    first = ask(box, discord, thread, "--option", "Merge", "--option", "Wait", text="First?")
    ask(box, discord, thread, "--option", "Yes", "--option", "No", text="Second?")
    discord.say(thread, "1", reply_to=first)
    box.poll()
    assert [q["answer"] for q in box.questions()] == ["Merge", None]


def test_a_question_from_outside_a_run_is_answered_in_its_thread(box, discord):  # AC7, AC19
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", "--option", "main", "--option", "dev", pane="w9:p9")
    [message] = discord.sent(loose(discord))
    discord.say(loose(discord), "2", reply_to=message["id"])
    box.poll()
    [(pane, text)] = box.prompts()
    assert pane == "w9:p9" and "dev" in text


@pytest.mark.parametrize("seen", [True, False])
def test_a_question_sent_to_the_channel_before_an_update_is_answered_there(box, discord,
                                                                            seen):  # AC7
    """However old the answer is: only an old status or stray text in the channel is skipped."""
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    path = box.root / "discord.json"
    state = json.loads(path.read_text())
    [entry] = state["questions"].values()
    entry.update(channel=CHANNEL, message=discord.add(CHANNEL, BOT, "Which branch?")["id"])
    path.write_text(json.dumps(dict(state, threads={})))
    if seen:
        box.poll()
    discord.say(CHANNEL, "main", reply_to=entry["message"])
    box.t += 20 * MINUTE
    box.poll()
    assert "main" in box.prompts()[0][1]


@pytest.mark.parametrize("reply", [True, False])
def test_an_old_answer_still_counts_after_an_outage(box, discord, reply):  # AC7
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    asked = discord.sent(loose(discord))[-1]["id"]
    if reply:
        box.poll()
    discord.say(loose(discord), "main", reply_to=asked)
    box.t += 20 * MINUTE
    box.poll()
    assert len(box.prompts()) == 1 and "main" in box.prompts()[0][1]


@pytest.mark.parametrize("wait", [10, 120], ids=["at once", "later"])
def test_a_question_whose_message_is_unknown_is_still_answered(box, discord, thread, wait):  # AC7
    """Discord took it, but its reply to the bot got lost."""
    ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    path = box.root / "discord.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), questions={})))
    discord.say(thread, "2")
    box.t += wait
    box.poll()
    assert box.questions()[0]["answer"] == "Wait" and len(box.prompts()) == 1
    assert len([m for m in discord.sent(thread) if "Merge PR #4?" in m["content"]]) == 1


@pytest.mark.parametrize("where", ["a thread", "outside a run"])
def test_status_can_be_the_answer_to_a_question(box, discord, thread, where):  # AC7
    if where == "a thread":
        discord.say(thread, "status", reply_to=ask(box, discord, thread, text="Which command?"))
    else:
        box.agent("w9:p9", "idle")
        box.run("ask", "Which command?", pane="w9:p9")
        discord.say(loose(discord), "status", reply_to=discord.sent(loose(discord))[-1]["id"])
    box.poll()
    assert len(box.prompts()) == 1 and box.prompts()[0][1].endswith(": status")


@pytest.mark.parametrize("reply", [True, False])
def test_a_dangerous_options_number_is_refused(box, discord, thread, reply):  # AC8
    asked = ask(box, discord, thread, *DEPLOY)
    discord.say(thread, "2", reply_to=asked if reply else None)
    box.poll()
    assert not box.questions()[0]["answered"] and box.prompts() == []
    assert "type Deploy it in full" in discord.sent(thread)[-1]["content"]


@pytest.mark.parametrize("said", ["Deploy it", "  deploy IT "])
def test_a_dangerous_options_full_name_picks_it(box, discord, thread, said):  # AC8
    asked = ask(box, discord, thread, *DEPLOY)
    discord.say(thread, said, reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "Deploy it"
    assert "no approval" not in box.prompts()[0][1].lower()


@pytest.mark.parametrize("said", ["deploy", "yes", "Deploy it, but tomorrow", "don't deploy it"])
def test_free_text_approves_no_dangerous_option(box, discord, thread, said):  # AC9
    asked = ask(box, discord, thread, *DEPLOY)
    discord.say(thread, said, reply_to=asked)
    box.poll()
    [(_, text)] = box.prompts()
    assert said in text and "no approval of" in text and "Deploy it" in text
    assert box.questions()[0]["answer"] != "Deploy it"


def test_a_question_closed_meanwhile_says_so(box, discord, thread):  # AC10
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    box.run("answer", box.questions()[0]["id"], "Merge")
    before = len(box.prompts())
    said = discord.say(thread, "2", reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "Merge" and len(box.prompts()) == before
    reply = discord.sent(thread)[-1]
    assert reply["message_reference"]["message_id"] == said and "Merge" in reply["content"]
    assert (said, CHECK) not in discord.reactions


@pytest.mark.parametrize("user", [STRANGER, BOT])
def test_only_the_owner_counts(box, discord, thread, user):  # AC6
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    before = len(discord.sent())
    said = [discord.say(thread, "1", user, reply_to=asked), discord.say(thread, "stop", user),
            discord.say(thread, "status", user), discord.say(CHANNEL, "status", user)]
    box.poll()
    assert not box.questions()[0]["answered"] and box.prompts() == []
    assert len([m for m in discord.sent() if m["id"] not in said]) == before
    assert not discord.reactions


# --- delivery ---------------------------------------------------------------------------------

@pytest.mark.parametrize("stuck", ["refused", "blocked", "gone", "at a dialog herdr calls idle"])
@pytest.mark.parametrize("what", ["an answer", "a message"])
def test_a_message_waits_for_an_agent_it_cannot_reach(box, discord, thread, stuck, what):  # AC11
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    if stuck == "refused":
        box.refuse(BOSS)
    elif stuck == "blocked":  # typing would answer its dialog
        box.agent(BOSS, "blocked")
    elif stuck == "gone":
        box.fleet["agents"].pop(BOSS)
        box.save_fleet()
    else:
        box.fleet["screens"][BOSS] = "Proceed?\n Yes\n No\n Esc to cancel"
        box.save_fleet()
    before = len(discord.sent(thread))
    said = (discord.say(thread, "1", reply_to=asked) if what == "an answer"
            else discord.say(thread, "how far are you?"))

    for _ in range(3):
        box.poll()

    assert box.prompts() == [] and not box.questions()[0]["answered"]
    [told] = discord.sent(thread)[before:]  # once
    assert "wait" in told["content"].lower()

    box.refuse()
    box.fleet["screens"] = {}
    box.agent(BOSS, "idle")
    box.poll()
    box.poll()

    assert len(box.prompts()) == 1
    assert (said, CHECK if what == "an answer" else EYES) in discord.reactions


@pytest.mark.parametrize("what", ["a message", "an answer"])
@pytest.mark.parametrize("then", ["stopped", "replaced"])
def test_a_run_that_ends_during_the_look_gets_nothing(box, discord, thread, then, what):  # AC17
    asked = ask(box, discord, thread)
    discord.say(thread, "one more thing", reply_to=asked if what == "an answer" else None)

    def status_for(method, path):  # the run ends just after its thread was read
        if method == "GET" and path == f"/channels/{CHANNEL}/messages" and not ended:
            ended.append(1)
            run = box.root / "runs" / "w1-p0.json"
            data = json.loads(run.read_text())
            data.update({"ended": box.t} if then == "stopped" else {"created": box.t + 1})
            run.write_text(json.dumps(data))
    ended = []
    discord.status_for = status_for
    box.poll()
    box.poll()
    assert ended and box.prompts() == []


def test_the_mark_of_the_last_answer_is_made_up_for(box, discord):  # AC10, AC19
    """Nothing else is open by then."""
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    said = discord.say(loose(discord), "main", reply_to=discord.sent(loose(discord))[-1]["id"])
    discord.status_for = lambda method, path: 500 if method == "PUT" else None
    box.poll()
    discord.status_for = lambda method, path: None
    box.poll()
    assert (said, CHECK) in discord.reactions and len(box.prompts()) == 1
    box.t += 2 * 3600
    box.poll()  # closes the thread
    asked = len(discord.requests)
    box.poll()
    assert len(discord.requests) == asked


def test_a_message_deleted_before_its_mark_is_let_go(box, discord):  # AC19
    box.agent("w9:p9", "idle")
    box.run("ask", "Which branch?", pane="w9:p9")
    discord.say(loose(discord), "main", reply_to=discord.sent(loose(discord))[-1]["id"])
    discord.status_for = lambda method, path: 404 if method == "PUT" else None
    box.poll()
    box.t += 2 * 3600
    box.poll()  # closes the thread
    asked = len(discord.requests)
    box.poll()
    assert len(discord.requests) == asked


def test_a_failed_mark_delivers_nothing_twice(box, discord, thread):  # AC12
    discord.say(thread, "how far are you?")
    discord.status_for = lambda method, path: 500 if method == "PUT" else None
    box.poll()
    discord.status_for = lambda method, path: None
    box.poll()
    assert len(box.prompts()) == 1


@pytest.mark.parametrize("what", ["an answer", "a message"])
def test_a_crash_while_delivering_delivers_nothing_twice(box, discord, thread, monkeypatch,
                                                         what):  # AC12
    asked = ask(box, discord, thread, "--option", "Merge", "--option", "Wait")
    if what == "an answer":
        discord.say(thread, "1", reply_to=asked)
    else:
        discord.say(thread, "how far are you?")
    before = len(discord.sent(thread))
    delivered = []

    def dies(pane, text):
        delivered.append(text)
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(box.orch, "prompt", dies)
        with pytest.raises(KeyboardInterrupt):
            box.run("discord", "poll")
    box.poll()
    box.poll()

    assert len(delivered) == 1 and box.prompts() == []
    [told] = discord.sent(thread)[before:]
    assert "check" in told["content"].lower()


@pytest.mark.parametrize("what", ["status", "7"])
def test_a_crash_after_a_reply_repeats_no_reply(box, discord, thread, monkeypatch, what):  # AC12
    discord.say(thread, what)
    before = len(discord.sent(thread))
    save = box.orch.save

    def dies(path, data):
        if path.name == "discord.json" and len(discord.sent(thread)) > before:
            raise KeyboardInterrupt
        save(path, data)
    with monkeypatch.context() as m:
        m.setattr(box.orch, "save", dies)
        with pytest.raises(KeyboardInterrupt):
            box.run("discord", "poll")
    box.poll()
    box.poll()
    assert len(discord.sent(thread)) == before + 1


def test_messages_arrive_in_order_however_many(box, discord, thread):
    for n in range(120):  # more than one page
        discord.say(thread, f"note {n}.")
    for _ in range(3):
        box.poll()
    got = [re.search(r"note (\d+)\.", text).group(1) for _, text in box.prompts()]
    assert got == [str(n) for n in range(120)]


def test_an_outage_is_logged_once(box, discord, thread):  # AC3
    discord.status_for = lambda method, path: 503
    for _ in range(4):
        box.run("discord", "poll")
    assert len(box.events("discord-failed")) == 1
    discord.status_for = lambda method, path: None
    said = discord.say(thread, "back?")
    box.poll()
    assert (said, EYES) in discord.reactions
    discord.status_for = lambda method, path: 503
    box.run("discord", "poll")
    assert len(box.events("discord-failed")) == 2


# --- asking about the orchestrators -----------------------------------------------------------

def busy_run(box):
    box.agent(W1, "working")
    box.turn_end(BOSS, "x", report={"role": "orchestrator", "summary": "3 of 5 fixes are in",
                                    "state": "waiting_on_workers", "time": box.t})
    box.run("ask", "Merge PR #4?")


@pytest.mark.parametrize("said", ["status", " Status "])
def test_status_in_the_channel_shows_every_run(box, discord, thread, said):  # AC13
    busy_run(box)
    box.agent(BOSS2, "working", name="crawler-lead")
    box.start_run(goal="scrapers", pane=BOSS2, project="crawler", workers="w2:p1=dm")
    box.poll()
    before, prompts = len(discord.sent(CHANNEL)), len(box.prompts())
    discord.say(CHANNEL, said)

    box.poll()

    text = "\n".join(m["content"] for m in discord.sent(CHANNEL)[before:])
    assert "box1" in text and "webshop" in text and "crawler-lead" in text
    assert "3 of 5 fixes are in" in text and "Merge PR #4?" in text
    assert "working" in text and re.search(r"\b(8h00|7h59)\b", text)  # the time left
    assert len(box.prompts()) == prompts  # nobody was interrupted


def test_status_in_a_thread_shows_that_run_with_its_workers(box, discord, thread):  # AC13
    busy_run(box)
    box.start_run(goal="scrapers", pane=BOSS2, project="crawler", workers="w2:p1=dm")
    discord.say(thread, "status")
    box.poll()
    text = discord.sent(thread)[-1]["content"]
    assert re.search(rf"^.*{W1}.*$", text, re.M) and "builder" in text and "working" in text
    assert "3 of 5 fixes are in" in text and "crawler" not in text and box.prompts() == []


def test_a_status_of_many_workers_fits(box, discord):  # AC13
    box.start_run(workers=",".join(f"w1:p{n}=worker-with-a-long-name-{n}" for n in range(1, 90)))
    box.poll()
    [thread] = discord.threads()
    discord.say(thread["id"], "status")
    box.poll()
    assert "worker-with-a-long-name-1" in "".join(m["content"] for m in discord.sent(thread["id"]))
    assert box.events("discord-failed") == []


def test_an_old_status_is_not_answered(box, discord):  # AC13
    discord.say(CHANNEL, "status")  # while nothing runs, so nothing reads the channel
    box.t += 5 * 3600
    box.start_run()
    box.poll()
    assert discord.sent(CHANNEL) == [] or all("box1" not in m["content"] or m["id"] in discord.channels
                                              for m in discord.sent(CHANNEL))


def test_a_message_goes_to_that_threads_orchestrator_only(box, discord, thread):  # AC14
    box.agent(BOSS2, "idle")
    box.start_run(goal="scrapers", pane=BOSS2, project="crawler", workers="w2:p1=dm")
    box.poll()
    other = next(t["id"] for t in discord.threads() if t["id"] != thread)
    said = discord.say(other, "which sites are left?")

    box.poll()

    [(pane, text)] = box.prompts()
    assert pane == BOSS2 and "which sites are left?" in text and "Discord" in text
    assert re.search(r"approves no deploy, production write or deletion", text)
    assert (said, EYES) in discord.reactions


def test_text_in_the_channel_reaches_no_agent(box, discord, thread):  # AC16
    said = discord.say(CHANNEL, "deploy everything")
    box.poll()
    box.poll()
    assert box.prompts() == []
    [reply] = [m for m in discord.sent(CHANNEL) if m.get("message_reference")]
    assert reply["message_reference"]["message_id"] == said and "thread" in reply["content"]


def delivered(box):
    """The text the orchestrator got, as its transcript holds it."""
    return box.prompts()[-1][1]


def test_the_orchestrators_answer_comes_back(box, discord, thread):  # AC15
    box.turn_end(BOSS, "from before the question")
    box.t += MINUTE
    said = discord.say(thread, "how far are you?")
    box.poll()
    before = len(discord.sent(thread))
    box.poll()
    assert len(discord.sent(thread)) == before  # its turn runs

    box.t += MINUTE
    box.transcript(BOSS, {"type": "user", "message": {"content": delivered(box)}})
    box.t += MINUTE
    box.turn_end(BOSS, "Three of five are done. " + "w" * 4000)
    box.poll()
    box.poll()

    [reply] = discord.sent(thread)[before:]
    assert "Three of five are done." in reply["content"] and len(reply["content"]) <= 1800
    assert reply["message_reference"]["message_id"] == said


def test_the_end_of_the_turn_before_is_not_the_answer(box, discord, thread):  # AC15
    """The orchestrator worked when the message came, so it was queued."""
    box.agent(BOSS, "working")
    discord.say(thread, "how far are you?")
    box.poll()
    before = len(discord.sent(thread))
    box.transcript(BOSS, {"type": "queue-operation", "operation": "enqueue",
                          "content": delivered(box)})
    box.t += MINUTE
    box.turn_end(BOSS, "Reviewed PR 12.")
    box.poll()
    assert len(discord.sent(thread)) == before

    box.transcript(BOSS, {"type": "attachment", "attachment": {
        "type": "queued_command", "prompt": delivered(box)}})
    box.t += MINUTE
    box.turn_end(BOSS, "Three of five.")
    box.agent(BOSS, "idle")
    box.poll()
    assert "Three of five." in discord.sent(thread)[-1]["content"]


def says(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def asked_and_read(box, discord, thread):
    discord.say(thread, "how far are you?")
    box.poll()
    box.transcript(BOSS, {"type": "user", "message": {"content": "an older turn"}})
    box.transcript(BOSS, {"type": "user", "message": {"content": delivered(box)}})
    return len(discord.sent(thread))


def test_the_answer_is_that_turns_even_if_another_one_ended_since(box, discord, thread):  # AC15
    before = asked_and_read(box, discord, thread)
    box.transcript(BOSS, says("Three of five."), {"type": "user", "isMeta": True, "message": {
        "content": "Stop hook feedback"}}, says("Three of five, reported."),
        {"type": "user", "message": {"content": "<task-notification>done"}}, says("Merged PR 12."))
    box.t += MINUTE
    box.turn_end(BOSS, "Merged PR 12.")
    box.poll()
    [reply] = discord.sent(thread)[before:]
    assert reply["content"] == "Three of five, reported."


def test_a_stop_that_a_hook_blocked_is_not_the_end(box, discord, thread):  # AC15
    """The status is written before the hooks can send the agent on."""
    before = asked_and_read(box, discord, thread)
    box.transcript(BOSS, says("Done, I think."))
    box.t += MINUTE
    box.turn_end(BOSS, "Done, I think.")
    box.agent(BOSS, "working")
    box.poll()
    assert len(discord.sent(thread)) == before

    box.transcript(BOSS, {"type": "user", "isMeta": True, "message": {"content": "no report"}},
                   says("Three of five, reported."))
    box.agent(BOSS, "idle")
    box.poll()
    assert [m["content"] for m in discord.sent(thread)[before:]] == ["Three of five, reported."]


def test_the_next_sessions_turn_is_not_the_answer(box, discord, thread):  # AC15
    """A takeover came right after the turn."""
    before = asked_and_read(box, discord, thread)
    box.transcript(BOSS, says("Three of five."))
    box.t += MINUTE
    box.turn_end(BOSS, "I read the handoff.", session="the-next-one")
    box.poll()
    [reply] = discord.sent(thread)[before:]
    assert reply["content"] == "Three of five."


def test_the_answer_of_a_turn_with_a_lot_of_output_comes_back(box, discord, thread):  # AC15
    before = asked_and_read(box, discord, thread)
    for _ in range(3):
        box.transcript(BOSS, {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": "x" * (1 << 20)}]}})
    box.transcript(BOSS, says("Three of five."))
    box.t += MINUTE
    box.turn_end(BOSS, "Three of five.")
    box.poll()
    assert [m["content"] for m in discord.sent(thread)[before:]] == ["Three of five."]


def test_the_transcript_of_another_accounts_folder_is_found(box, discord, thread,
                                                            monkeypatch):  # AC15
    """On Windows each account has its own projects folder."""
    monkeypatch.setattr(box.orch.orch_os, "account_dir", lambda account: box.home / f".claude-{account}")
    box.turn_end(BOSS, "before")
    status = box.root / "agents" / "w1-p0.json"
    status.write_text(json.dumps(dict(json.loads(status.read_text()), account="2")))
    before = asked_and_read(box, discord, thread)
    own = box.home / ".claude-2" / "projects"
    own.parent.mkdir()
    (box.home / ".claude" / "projects").rename(own)
    with open(next(own.glob("*/*.jsonl")), "a") as f:
        f.write(json.dumps(says("Three of five.")) + "\n")
    box.t += MINUTE
    box.turn_end(BOSS, "I read the handoff.", session="the-next-one")  # on account 3 by now
    status.write_text(json.dumps(dict(json.loads(status.read_text()), account="3")))
    box.poll()
    assert [m["content"] for m in discord.sent(thread)[before:]] == ["Three of five."]


def test_a_long_turn_is_said_once_and_still_answered(box, discord, thread):  # AC15
    discord.say(thread, "how far are you?")
    box.poll()
    box.transcript(BOSS, {"type": "user", "message": {"content": delivered(box)}})
    before = len(discord.sent(thread))
    box.t += 14 * MINUTE
    box.poll()
    assert len(discord.sent(thread)) == before
    for _ in range(3):
        box.t += 2 * MINUTE
        box.poll()
    [still] = discord.sent(thread)[before:]
    assert "still working" in still["content"]
    box.turn_end(BOSS, "Done now.")
    box.poll()
    assert "Done now." in discord.sent(thread)[-1]["content"]


# --- reading it on a phone --------------------------------------------------------------------

def test_a_question_is_laid_out_in_parts(box, discord, thread):  # AC21, AC22
    ask(box, discord, thread, *DEPLOY, "--default", "Wait", "--by", "+2h")
    [q] = box.questions()
    assert discord.sent(thread)[-1]["content"] == (
        "**❓ Question**\nMerge PR #4?\n\n"
        "**1.** Wait\n**2.** Deploy it ⚠️ deploy: type the full name\n\n"
        f"Goes to **Wait** at {box.orch.clock(q['default_at'])} unless you answer.\n\n"
        f"-# {BOSS} on box1 · reply with a number or your own words · <@{OWNER}>")


def test_a_question_without_options_offers_no_number(box, discord, thread):  # AC21
    ask(box, discord, thread, text="What name?")
    text = discord.sent(thread)[-1]["content"]
    assert text.endswith(f"\n\n-# {BOSS} on box1 · reply to answer · <@{OWNER}>")


def test_an_alert_is_laid_out_in_parts(box, discord, thread):  # AC21
    box.orch.emit("respawn-dialog", "Takeover waits at a dialog", f"{W1}: trust this folder?", W1,
                  push=True)
    assert discord.sent(thread)[-1]["content"] == (
        "**⚠️ Takeover waits at a dialog**\ntrust this folder?\n\n"
        f"-# {W1} on box1 · <@{OWNER}>")


@pytest.mark.parametrize("kind", ["orch-stopped", "ask"])
def test_however_long_the_text_the_end_is_there(box, discord, thread, kind):  # AC21, AC24
    if kind == "ask":
        options = [x for n in range(40) for x in ("--option", f"{n} " + "y" * 80)]
        ask(box, discord, thread, *options, text="```\n" + "z" * 900)
    else:
        box.orch.emit(kind, "Stopped", "```\n" + "y" * 5000, BOSS, push=True)
    text = discord.sent(thread)[-1]["content"]
    assert len(text) <= 2000 and text.endswith(f" · <@{OWNER}>") and "…" in text
    assert text.count("```") == 2  # closed, so the rest isn't code


def test_an_options_name_is_shown_as_it_has_to_be_typed(box, discord, thread):  # AC22
    asked = ask(box, discord, thread, "--option", "Wait", "--option", "Drop *_old", "--danger",
                "destructive")
    assert "**2.** Drop \\*\\_old ⚠️ destructive" in discord.sent(thread)[-1]["content"]
    discord.say(thread, "Drop *_old", reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "Drop *_old"


def test_a_link_in_an_options_name_is_shown_in_full(box, discord, thread):  # AC22
    ask(box, discord, thread, "--option", "[Deploy](https://example.com)", "--option", "<#42>")
    text = discord.sent(thread)[-1]["content"]
    assert "**1.** \\[Deploy\\](https://example.com)" in text and "**2.** \\<#42>" in text


def test_an_options_spaces_do_not_matter(box, discord, thread):  # AC8, AC22
    asked = ask(box, discord, thread, "--option", "Wait", "--option", "Deploy  it", "--danger",
                "deploy")
    assert "**2.** Deploy it ⚠️" in discord.sent(thread)[-1]["content"]
    discord.say(thread, "Deploy it", reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "Deploy  it"


def test_status_is_laid_out_in_parts(box, discord, thread):  # AC23
    busy_run(box)
    [q] = box.questions()
    discord.say(thread, "status")
    box.poll()
    head, workers, opened, report = discord.sent(thread)[-1]["content"].split("\n\n")
    assert re.fullmatch(r"\*\*webshop\*\* on box1: \*\*idle\*\*, (8h00|7h59) left\n> release 6", head)
    assert workers == f"**Workers**\n- `{W1}` builder: working"
    assert opened == f"**Open questions**\n- Merge PR #4? (`{q['id']}`)"
    assert report == "**Last report**\n3 of 5 fixes are in"


def test_code_in_a_question_swallows_nothing_of_the_status(box, discord, thread):  # AC23, AC24
    ask(box, discord, thread, text="```\nTraceback\n```\nRevert?")
    discord.say(thread, "status")
    box.poll()
    text = discord.sent(thread)[-1]["content"]
    assert "- Traceback (`q" in text and "```" not in text


def test_an_alert_without_a_pane_keeps_its_text(box, discord, thread):  # AC21
    box.orch.emit("test", "Check", "None: no workers left", push=True)
    assert "None: no workers left" in discord.sent(loose(discord))[-1]["content"]


def answer_of(box, discord, thread, last):
    """What the thread shows when the orchestrator's turn ends with the text `last`."""
    discord.say(thread, "how far are you?")
    box.poll()
    box.t += MINUTE
    box.transcript(BOSS, {"type": "user", "message": {"content": delivered(box)}})
    box.t += MINUTE
    box.turn_end(BOSS, last)
    box.poll()
    return discord.sent(thread)[-1]["content"]


def test_a_table_becomes_a_list(box, discord, thread):  # AC24
    assert answer_of(box, discord, thread, (
        "Two left:\n\n| PR | State |\n| --- | :---: |\n| #4 | green |\n| #5 | |\n\nDone.\n"
        "```\n| a | b |\n| - | - |\n| c | d |\n```")) == (
        "Two left:\n\n- **#4** · State: green\n- **#5**\n\nDone.\n"
        "```\n| a | b |\n| - | - |\n| c | d |\n```")


def test_a_table_without_rows_is_left_as_it_is(box, discord, thread):  # AC24
    table = "| PR | State |\n| --- | --- |"
    assert answer_of(box, discord, thread, table) == table


def test_an_empty_first_cell_shifts_nothing(box, discord, thread):  # AC24
    assert answer_of(box, discord, thread, (
        "| PR | State | Notes |\n| --- | --- | --- |\n|| red | failing |")) == (
        "- State: red · Notes: failing")


def test_a_tables_own_asterisks_stay(box, discord, thread):  # AC24
    assert answer_of(box, discord, thread, (
        "| Pattern | Action |\n| --- | --- |\n| *.csv | keep |\n| * | drop |\n| **a** | keep |")) == (
        "- *.csv · Action: keep\n- * · Action: drop\n- **a** · Action: keep")


def test_a_cut_answer_says_so_and_closes_its_code(box, discord, thread):  # AC24
    text = answer_of(box, discord, thread, "Log:\n```\n" + "w" * 4000)
    assert len(text) <= 1800 and text.endswith("…\n```")


def test_the_orchestrator_is_asked_for_an_answer_for_a_phone(box, discord, thread):  # AC24
    discord.say(thread, "how far are you?")
    box.poll()
    assert "phone" in delivered(box) and "no tables" in delivered(box)


@pytest.mark.parametrize("goal, shown", [
    ("merge both PRs once the checks pass, 2 yes, 3 yes", "merge both PRs once the checks pass"),
    ("release v0.13 (Linux + Windows)", "release v0.13"), ("release 6 [Linux]", "release 6"),
    ("make the import of old orders from the shop twice as fast as today",
     "make the import of old orders from the shop twice…")])
def test_the_threads_name_is_short(box, discord, goal, shown):  # AC25
    box.start_run(goal=goal)
    box.poll()
    [thread] = discord.threads()
    assert thread["name"] == f"webshop / box1 / {shown}"


@pytest.mark.parametrize("when", ["before the look", "during the look"])
def test_own_words_on_a_closed_question_reach_the_orchestrator(box, discord, thread, when):  # AC10
    asked = ask(box, discord, thread, *DEPLOY)
    if when == "before the look":
        box.run("answer", box.questions()[0]["id"], "Wait")
    else:
        discord.say(thread, "1", reply_to=asked)
    said = discord.say(thread, "then fix the login first", reply_to=asked)
    box.poll()
    assert box.questions()[0]["answer"] == "Wait"
    pane, text = box.prompts()[-1]
    assert pane == BOSS and f"[Discord message {said}]" in text
    assert "then fix the login first" in text and "Merge PR #4?" in text and "'Wait'" in text
    assert "approves no deploy" in text and "no approval of" not in text
    assert (said, EYES) in discord.reactions and (said, CHECK) not in discord.reactions


def test_own_words_that_wait_are_said_to_wait_once(box, discord, thread):  # AC10, AC11
    asked = ask(box, discord, thread)
    box.agent(BOSS, "blocked")
    discord.say(thread, "fix the login first", reply_to=asked)
    box.poll()
    path = box.root / "runs" / f"{BOSS.replace(':', '-')}.json"
    run = json.loads(path.read_text())
    run["questions"][0].update(answer="no", answered=box.t)  # at the desk
    path.write_text(json.dumps(run))
    with discord.lock:
        for m in discord.messages[thread]:
            m.pop("nonce", None)  # minutes later Discord has forgotten it
    before = len(discord.sent(thread))
    box.poll()
    assert len(discord.sent(thread)) == before
    box.agent(BOSS, "idle")
    box.poll()
    assert "fix the login first" in box.prompts()[-1][1] and "'no'" in box.prompts()[-1][1]


def test_an_answer_saved_before_an_update_is_let_go_once_closed(box, discord, thread):  # AC10
    asked = ask(box, discord, thread)
    box.refuse(BOSS)
    discord.say(thread, "yes", reply_to=asked)
    box.poll()
    path = box.root / "discord.json"
    state = json.loads(path.read_text())
    del state["inbox"][0]["said"]  # the version before did not save it
    path.write_text(json.dumps(state))
    box.refuse()
    box.run("answer", box.questions()[0]["id"], "no")
    box.poll()
    assert "already closed" in discord.sent(thread)[-1]["content"]
    assert json.loads(path.read_text())["inbox"] == []


@pytest.mark.parametrize("said", ["2", "deploy IT"])
def test_a_pick_on_a_closed_question_reaches_nobody(box, discord, thread, said):  # AC10
    asked = ask(box, discord, thread, *DEPLOY)
    box.run("answer", box.questions()[0]["id"], "Wait")
    before = len(box.prompts())
    discord.say(thread, said, reply_to=asked)
    box.poll()
    assert len(box.prompts()) == before and "Wait" in discord.sent(thread)[-1]["content"]


# --- machines ---------------------------------------------------------------------------------

@pytest.fixture
def two(tmp_path, monkeypatch, discord, box):
    """A second machine with the same pane ids, each with a run."""
    other = Machine(tmp_path / "box2", "box2", discord, monkeypatch)
    other.t = box.t
    box.start_run(goal="one")
    other.start_run(goal="two")
    for machine in (box, other):
        machine.poll()
    return box, other, {t["name"].split(" / ")[1]: t["id"] for t in discord.threads()}


def test_two_machines_handle_each_message_once(two, discord):  # AC16, AC18
    box, other, threads = two
    discord.say(threads["box2"], "only for two")
    discord.say(CHANNEL, "hello?")
    for machine in (box, other, box, other):
        machine.poll()
    assert box.prompts() == [] and len(other.prompts()) == 1
    assert len([m for m in discord.sent(CHANNEL) if m.get("message_reference")]) == 1


def test_each_machine_answers_status_for_its_own_runs(two, discord):  # AC13, AC18
    box, other, _ = two
    before = len(discord.sent(CHANNEL))
    discord.say(CHANNEL, "status")
    for machine in (box, other, box, other):
        machine.poll()
    first, second = [m["content"] for m in discord.sent(CHANNEL)[before:]]
    assert "box1" in first and "box2" not in first and "box2" in second and "box1" not in second


def test_a_reply_to_the_other_machines_question_is_left_to_it(two, discord):  # AC18
    box, other, _ = two
    other.agent("w9:p9", "idle")
    other.run("ask", "Which branch?", "--option", "main", "--option", "dev", pane="w9:p9")
    where = loose(discord)
    question = discord.sent(where)[-1]["id"]
    before = len(discord.sent())
    discord.say(where, "1", reply_to=question)
    box.poll()
    assert box.prompts() == [] and len(discord.sent()) == before
    other.poll()
    assert "main" in other.prompts()[0][1]


def test_nothing_is_asked_of_discord_while_nothing_runs(box, discord):  # AC19
    box.poll()
    assert discord.requests == []


def test_a_reader_that_still_works_is_not_joined_by_another(box, discord, thread):  # AC19
    """The timer starts one every 30 seconds, whatever the last one does."""
    discord.say(thread, "how far are you?")
    discord.hang = threading.Event()
    command = [sys.executable, str(ORCH), "discord", "poll"]
    env = dict(os.environ, **box.environ())
    first = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        wait_until(lambda: (box.root / "discord.lock").exists())
        second = subprocess.run(command, env=env, capture_output=True, timeout=60, check=False)
        assert second.returncode == 0
    finally:
        discord.hang.set()
        first.communicate(timeout=60)
    box.poll()
    assert len(box.prompts()) == 1


@pytest.mark.skipif(os.name == "nt", reason="systemd")
def test_the_timer_looks_every_30_seconds():  # AC19
    timer = (REPO / "systemd" / "orch-discord.timer").read_text()
    service = (REPO / "systemd" / "orch-discord.service").read_text()
    assert re.search(r"^OnUnitActiveSec=30s?$", timer, re.M)
    accuracy = re.search(r"^AccuracySec=(\d+)s$", timer, re.M)  # a minute by default
    assert accuracy and int(accuracy.group(1)) <= 5
    assert "orch.py discord poll" in service and "Type=oneshot" in service
    install = (REPO / "install.sh").read_text()
    for needed in ("hooks/orch_discord.py", "systemd/orch-discord.service",
                   "systemd/orch-discord.timer", "enable --now orch-discord.timer"):
        assert needed in install
    assert "discord poll" in (REPO / "install.ps1").read_text()


# --- setting it up ----------------------------------------------------------------------------

def test_the_check_says_that_all_is_well(box, discord, capsys):  # AC20
    assert box.run("discord", "check") == 0
    assert "general" in capsys.readouterr().out and discord.sent() == []


def denied_in_the_channel(box, discord):
    discord.channels[CHANNEL]["permission_overwrites"] = [
        {"id": "7007", "type": 0, "allow": "0", "deny": str(PERMISSIONS["Add Reactions"])},
        {"id": "8008", "type": 0, "allow": str(PERMISSIONS["Add Reactions"]), "deny": "0"},
        {"id": "9", "type": 0, "allow": "0", "deny": str(PERMISSIONS["Send Messages"])},
        {"id": BOT, "type": 1, "allow": "0", "deny": str(PERMISSIONS["Create Public Threads"])}]
    return "permissions: Create Public Threads\n"  # that one only: a role gives reactions back


def wrong_token(box, discord):
    box.env.write_text(box.env.read_text().replace(TOKEN, "wrong"))
    return "ORCH_DISCORD_TOKEN"


def wrong_channel(box, discord):
    box.env.write_text(box.env.read_text().replace(CHANNEL, "5"))
    return "ORCH_DISCORD_CHANNEL"


def no_user(box, discord):
    box.env.write_text(box.env.read_text().replace(f"ORCH_DISCORD_USER={OWNER}\n", ""))
    return "ORCH_DISCORD_USER"


def no_intent(box, discord):
    discord.intent = 0
    return "Message Content"


def no_threads(box, discord):
    discord.permissions -= PERMISSIONS["Create Public Threads"]
    return "Create Public Threads"


@pytest.mark.parametrize("broken", [wrong_token, wrong_channel, no_user, no_intent, no_threads,
                                    denied_in_the_channel])
def test_the_check_names_what_is_missing(box, discord, capsys, broken):  # AC20
    name = broken(box, discord)
    assert box.run("discord", "check") == 1
    out = capsys.readouterr()
    assert name in out.out + out.err and TOKEN not in out.out + out.err


def test_no_test_can_read_the_real_settings():
    """A test that forgets to set its own home gets an empty one."""
    import conftest
    assert str(Path.home()) != conftest.REAL_HOME
    assert not (Path.home() / ".config" / "orch" / ".env").exists()


# --- end to end: real processes ---------------------------------------------------------------

def wait_until(true, seconds=30):
    deadline = time.time() + seconds
    while not true():
        assert time.time() < deadline, "it never happened"
        time.sleep(0.05)


def orch(box, *argv, pane=None):
    env = dict(os.environ, **box.environ(), **({"HERDR_PANE_ID": pane} if pane else {}))
    out = subprocess.run([sys.executable, str(ORCH), *argv], env=env, capture_output=True,
                         text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_asking_returns_while_discord_hangs(box, discord):  # AC3
    discord.hang = threading.Event()  # set only after the command is back
    assert "sent to the owner" in orch(box, "ask", "OK?", "--option", "Yes", "--option", "No",
                                       pane=BOSS)
    assert discord.sent() == []


def test_a_question_is_asked_and_answered(box, discord):  # AC1, AC5, AC7, AC10
    box.start_run()
    orch(box, "ask", "Merge PR #4?", "--option", "Merge", "--option", "Wait", pane=BOSS)
    asked = []
    wait_until(lambda: asked or asked.extend(
        m for t in discord.threads() for m in discord.sent(t["id"]) if "Merge PR #4?" in m["content"]))
    said = discord.say(asked[0]["channel_id"], "1", reply_to=asked[0]["id"])

    orch(box, "discord", "poll")

    [(pane, text)] = box.prompts()
    assert pane == BOSS and text.endswith("Merge") and (said, CHECK) in discord.reactions
    assert box.questions()[0]["answer"] == "Merge"


def test_two_alerts_at_once_open_one_thread(box, discord):  # AC5
    box.start_run()
    for text in ("First?", "Second?"):
        orch(box, "ask", text, "--option", "Yes", "--option", "No", pane=BOSS)
    wait_until(lambda: {"First?", "Second?"} <= {
        q for q in ("First?", "Second?") for m in discord.sent() if q in m["content"]})
    assert len(discord.threads()) == 1


def test_a_run_is_asked_and_answers_in_its_thread(box, discord):  # AC13, AC14, AC15
    box.agent(BOSS2, "idle")
    box.start_run()
    box.start_run(goal="scrapers", pane=BOSS2, project="crawler", workers="w2:p1=dm")
    orch(box, "discord", "poll")
    thread = next(t["id"] for t in discord.threads() if t["name"].startswith("crawler"))
    discord.say(thread, "status")
    discord.say(thread, "which sites are left?")

    orch(box, "discord", "poll")

    assert [m for m in discord.sent(thread) if "scrapers" in m["content"]]
    [(pane, text)] = box.prompts()
    assert pane == BOSS2
    box.t = time.time()
    box.transcript(BOSS2, {"type": "user", "message": {"content": text}})
    box.t = time.time() + 1
    box.turn_end(BOSS2, "Two: books and music.")
    orch(box, "discord", "poll")
    assert "Two: books and music." in discord.sent(thread)[-1]["content"]
    assert not [m for t in discord.threads() if t["id"] != thread for m in discord.sent(t["id"])
                if "books" in m["content"]]
