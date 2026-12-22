"""Live check of the restore after a reboot, against a real herdr:

    python3 tests/live_restore.py herdr   what the design needs from herdr
    python3 tests/live_restore.py hook    the whole way, with this repo's hook and watchdog

pytest doesn't collect it: it needs herdr 0.9.2 or later on Linux. It starts and stops a herdr
session of its own, which is its own server. Nothing reaches the default session: every herdr call
names the test session and runs with its own XDG_CONFIG_HOME and HOME, without the HERDR_* variables
of the pane this runs in. A stand-in `claude` records how it was started, so no model is called.
The default session is only listed, before and after.
"""
import contextlib
import fcntl
import json
import os
import pty
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
NAME = f"orch-restore-{os.getpid()}"
HERDR = shutil.which("herdr") or str(Path.home() / ".local" / "bin" / "herdr")
SOURCE = "context-handoff"

STAND_IN = """#!/usr/bin/python3
import json, os, subprocess, sys, time
with open(os.environ["STAND_IN_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "config": os.environ.get("CLAUDE_CONFIG_DIR"),
                        "pane": os.environ.get("HERDR_PANE_ID"), "pid": os.getpid()}) + "\\n")
print("stand-in claude", sys.argv[1:], flush=True)
if os.environ.get("STAND_IN_HOOK"):  # its SessionStart hook, as Claude Code runs it
    resumed = "--resume" in sys.argv
    subprocess.run(["/usr/bin/python3", os.environ["STAND_IN_HOOK"]], text=True, input=json.dumps({
        "hook_event_name": "SessionStart", "source": "resume" if resumed else "startup",
        "session_id": sys.argv[sys.argv.index("--resume") + 1] if resumed else "one",
        "cwd": os.getcwd(), "transcript_path": "/nonexistent", "effort": {"level": "high"}}))
while True:
    time.sleep(1)
"""

failures = []


def check(what, ok, seen=""):
    print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"\n       {seen}" if seen != "" else ""), flush=True)
    if not ok:
        failures.append(what)


def note(what, seen):
    print(f"note {what}\n       {seen}", flush=True)


def until(condition, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    return condition()


def default_server():
    """The pid of the default session's server, or None. Connects to its socket, sends nothing."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(str(Path.home() / ".config" / "herdr" / "herdr.sock"))
        return struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
    return None


def taken_over(since):
    """Panes whose agent the hooks themselves replaced since then: a takeover or account switch."""
    path = Path.home() / ".claude" / "handoffs" / "events.jsonl"
    events = [json.loads(x) for x in path.read_text().splitlines()[-500:]] if path.exists() else []
    return {e.get("pane") for e in events
            if e.get("time", 0) >= since and e.get("kind") in ("respawn", "account")}


def default_session():
    """Pane, session and claude pids of every agent in the default session. Read only."""
    out = subprocess.run([HERDR, "agent", "list"], capture_output=True, text=True, timeout=20,
                         check=False).stdout
    try:
        agents = json.loads(out)["result"]["agents"]
    except (ValueError, KeyError):
        return None  # no default session runs here
    pids = {}
    for proc in Path("/proc").iterdir():
        with contextlib.suppress(OSError, ValueError):
            if proc.name.isdigit() and (proc / "comm").read_text().strip() == "claude":
                env = (proc / "environ").read_bytes().split(b"\0")
                if not any(e.startswith(b"STAND_IN_LOG=") for e in env):
                    pane = next((e[14:].decode() for e in env if e.startswith(b"HERDR_PANE_ID=")), None)
                    pids.setdefault(pane, []).append(int(proc.name))
    return {a["pane_id"]: ((a.get("agent_session") or {}).get("value"),
                           sorted(pids.get(a["pane_id"], []))) for a in agents}


class Session:
    """The test's own herdr session, with a client attached to it on a pseudo-terminal."""

    def __init__(self, base, hook=False):
        self.base, self.log = base, base / "claude.jsonl"
        for folder in ("bin", "config/herdr", "home", "state", "work"):
            (base / folder).mkdir(parents=True)
        stand_in = base / "bin" / "claude"
        stand_in.write_text(STAND_IN)
        stand_in.chmod(0o755)
        (base / "config" / "herdr" / "config.toml").write_text(
            'onboarding = false\n[terminal]\ndefault_shell = "/bin/bash"\nshell_mode = "non_login"\n'
            "[update]\nversion_check = false\nmanifest_check = false\n")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("HERDR_", "CLAUDE", "XDG_", "HANDOFF_", "ORCH_"))}
        self.env.update(HOME=str(base / "home"), XDG_CONFIG_HOME=str(base / "config"),
                        XDG_STATE_HOME=str(base / "state"), STAND_IN_LOG=str(self.log),
                        PATH=f"{base / 'bin'}:/usr/local/bin:/usr/bin:/bin", SHELL="/bin/bash",
                        TERM="xterm-256color")
        (base / "bin" / "herdr").symlink_to(HERDR)  # for the hook and the watchdog
        if hook:
            self.env["STAND_IN_HOOK"] = str(HOOKS / "context-handoff.py")
        self.client = None

    def watchdog(self):
        """One pass of our watchdog that sees this session only, through its socket."""
        sock = self.base / "config" / "herdr" / "sessions" / NAME / "herdr.sock"
        out = subprocess.run(["/usr/bin/python3", str(HOOKS / "orch.py"), "watchdog"],
                             env={**self.env, "HERDR_SOCKET_PATH": str(sock)}, cwd=self.base,
                             capture_output=True, text=True, timeout=60, check=False)
        return out.returncode, (out.stdout + out.stderr)[-500:]

    def herdr(self, *args):
        out = subprocess.run([HERDR, "--session", NAME, *args], env=self.env, cwd=self.base,
                             capture_output=True, text=True, timeout=30, check=False)
        text = out.stdout.strip() or out.stderr.strip()
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text, "code": out.returncode}

    def attach(self):
        """Start the session (its server starts with the first client) and keep a client on it."""
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.base / "work")
            os.execve(HERDR, [HERDR, "--session", NAME], self.env)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))

        def drain():
            with contextlib.suppress(OSError):
                while os.read(fd, 65536):
                    pass
        threading.Thread(target=drain, daemon=True).start()
        self.client = (pid, fd)
        if not until(self.panes):
            raise RuntimeError("the test session did not start")

    def stop(self):
        """Stop the test session's server, by name, and collect its client."""
        out = subprocess.run([HERDR, "session", "stop", NAME], env=self.env, capture_output=True,
                             text=True, timeout=30, check=False)
        if self.client:
            pid, fd = self.client
            self.client = None
            if not until(lambda: os.waitpid(pid, os.WNOHANG)[0], 5):
                os.kill(pid, signal.SIGTERM)  # the client this script started
                os.waitpid(pid, 0)
            os.close(fd)
        return (out.stdout + out.stderr).strip()

    def panes(self):
        return [p["pane_id"] for p in
                (self.herdr("pane", "list").get("result") or {}).get("panes") or []]

    def agents(self):
        agents = (self.herdr("agent", "list").get("result") or {}).get("agents") or []
        return {a["pane_id"]: a for a in agents}

    def starts(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def saved(self):
        """What herdr saved per pane: its session, resume command and name."""
        path = self.base / "config" / "herdr" / "sessions" / NAME / "session.json"
        found = {}
        for workspace in json.loads(path.read_text())["workspaces"] if path.exists() else []:
            for tab in workspace["tabs"]:
                for number, pane in tab["panes"].items():
                    found[number] = {k: pane[k] for k in ("agent_session", "agent_resume", "agent_name",
                                                          "managed_agent_kind") if pane.get(k)}
        return found

    def start_claude(self, pane, *args):
        """Type a claude command into the pane's shell; returns its start record once herdr sees it."""
        before = len(self.starts())
        self.herdr("pane", "run", pane, " ".join(["claude", *args]))
        until(lambda: len(self.starts()) > before)
        until(lambda: pane in self.agents())
        return self.starts()[-1]

    def report(self, pane, command, seq=None):
        return self.herdr("pane", "report-agent-session", pane, "--source", SOURCE, "--agent",
                          "claude", "--seq", str(seq or time.time_ns()), "--", *command)

    def native(self, pane, session, source="startup"):
        """What herdr's own integration reports at a session start."""
        return self.herdr("pane", "report-agent-session", pane, "--source", "herdr:claude", "--agent",
                          "claude", "--seq", str(time.time_ns()), "--agent-session-id", session,
                          "--session-start-source", source)

    def restart(self):
        """Stop and start the session; returns what the stand-in was started with after that."""
        before = len(self.starts())
        self.stop()
        self.attach()
        until(lambda: len(self.starts()) > before, 10)
        time.sleep(1)  # a second pane, or a second start of the same one
        return self.starts()[before:]


def command(account_dir, session, *flags):
    prefix = [f"CLAUDE_CONFIG_DIR={account_dir}"] if account_dir else ["-u", "CLAUDE_CONFIG_DIR"]
    return ["env", *prefix, "claude", "--resume", session, *flags]


def error(answer):
    return (answer.get("error") or {}).get("code") or answer.get("text") or "accepted"


def probe(s):
    flags = ["--dangerously-skip-permissions", "--model", "m-1", "--effort", "high"]
    account = str(s.base / "home" / ".claude-2")
    s.attach()
    [pane] = s.panes()

    s.herdr("pane", "run", pane, "command -v claude > found.txt")
    found = s.base / "work" / "found.txt"
    until(lambda: found.exists() and found.read_text().strip())
    if found.read_text().strip() != str(s.base / "bin" / "claude"):
        raise RuntimeError(f"the pane would run {found.read_text()!r}, not the stand-in")

    check("a report before claude runs is refused",
          error(s.report(pane, command(account, "one"))) == "resume_not_accepted")
    s.herdr("pane", "run", pane, "claude")
    until(s.starts)
    began, answers = time.monotonic(), []
    while time.monotonic() < began + 15 and "accepted" not in answers:
        answers.append(error(s.report(pane, command(account, "early"))))
    note("a report sent as soon as claude starts", f"{answers[0]}; accepted after "
         f"{time.monotonic() - began:.1f} s")
    until(lambda: pane in s.agents())
    s.native(pane, "one")
    answer = s.report(pane, command(account, "one", *flags))
    check("a report from our own source is accepted while claude runs", error(answer) == "accepted",
          error(answer))
    check("an argument with an apostrophe is refused",
          error(s.report(pane, command(account, "it's"))) == "invalid_resume_argv")
    s.report(pane, command(account, "late"), seq=1)
    s.herdr("agent", "rename", pane, "spare")
    until(lambda: any("agent_name" in p for p in s.saved().values()))
    note("saved while claude runs", s.saved())

    started = s.restart()
    check("a restart with claude running types the reported command, once",
          [(x["argv"], x["config"]) for x in started] == [(["--resume", "one", *flags], account)],
          started)
    until(lambda: pane in s.agents())
    note("name after the restart (was 'spare')", s.agents().get(pane, {}).get("name"))
    s.native(pane, "one")

    started = s.restart()
    check("a second restart, with no new report between, does the same",
          [(x["argv"], x["config"]) for x in started] == [(["--resume", "one", *flags], account)],
          started)

    until(lambda: pane in s.agents())
    s.native(pane, "two", "clear")
    until(lambda: any((p.get("agent_session") or {}).get("value") == "two"
                      for p in s.saved().values()))
    [saved] = s.saved().values()
    check("herdr saves the new session after a /clear", saved["agent_session"]["value"] == "two", saved)
    check("the command of the session before stays until a new report: /clear has to be reported",
          "one" in (saved.get("agent_resume") or {}).get("argv", []))
    s.report(pane, command(None, "two", "--model", "m-2"))
    started = s.restart()
    check("account 1: env -u, and a new report replaces the old one",
          [(x["argv"], x["config"]) for x in started] == [(["--resume", "two", "--model", "m-2"], None)],
          started)

    for wait in (0, 0.5, 2):  # a shutdown ends claude and herdr at about the same time
        until(lambda: pane in s.agents())
        s.native(pane, "two")
        s.report(pane, command(account, "two", *flags))
        time.sleep(1)
        os.kill(s.starts()[-1]["pid"], signal.SIGTERM)  # the stand-in
        time.sleep(wait)
        before = len(s.starts())
        s.stop()
        saved = s.saved()
        s.attach()
        until(lambda before=before: len(s.starts()) > before, 5)
        note(f"claude ended {wait} s before the server stopped: restored as",
             [(x["argv"], x["config"]) for x in s.starts()[before:]] or f"not restored; saved: {saved}")
        if len(s.starts()) == before:
            s.start_claude(pane)


def whole_way(s):
    """An agent on account 2 with flags and a name, through a restart, with our own code."""
    flags = ["--dangerously-skip-permissions", "--model", "m-1", "--effort", "high"]
    account = str(s.base / "home" / ".claude-2")
    s.attach()
    [pane] = s.panes()
    s.herdr("pane", "run", pane, f"CLAUDE_CONFIG_DIR={account} claude " + " ".join(flags))
    until(lambda: pane in s.agents())
    s.native(pane, "one")
    until(lambda: any(p.get("agent_resume") for p in s.saved().values()), 8)
    s.herdr("agent", "rename", pane, "spare")
    note("saved", s.saved())
    note("the watchdog before the restart", s.watchdog())

    started = s.restart()
    check("the agent comes back on its account with its flags",
          [(x["argv"], x["config"]) for x in started] == [(["--resume", "one", *flags], account)],
          started)
    until(lambda: pane in s.agents())
    s.native(pane, "one", "resume")
    note("the watchdog after it", s.watchdog())
    name = s.agents().get(pane, {}).get("name")
    check("its name is back after a watchdog pass", name == "spare", name)
    log = s.base / "home" / ".claude" / "handoffs" / "respawn.log"
    note("respawn.log", log.read_text() if log.exists() else "empty")


def main():
    parts = {"herdr": probe, "hook": whole_way}
    if sys.argv[1:] not in [[p] for p in parts]:
        sys.exit(__doc__)
    if not os.access(HERDR, os.X_OK):
        sys.exit("herdr is not installed")
    before, server, began = default_session(), default_server(), time.time()
    base = Path(tempfile.mkdtemp(prefix="orl-", dir="/tmp"))  # short: socket paths have a limit
    s = Session(base, hook=sys.argv[1] == "hook")
    try:
        parts[sys.argv[1]](s)
    finally:
        print("stop:", s.stop())
        out = subprocess.run([HERDR, "session", "delete", NAME], env=s.env, capture_output=True,
                             text=True, timeout=30, check=False)
        print("delete:", (out.stdout + out.stderr).strip())
        for start in s.starts():  # a stand-in that outlived its pane
            with contextlib.suppress(OSError):
                if f"STAND_IN_LOG={s.log}" in Path(f"/proc/{start['pid']}/environ").read_text():
                    os.kill(start["pid"], signal.SIGTERM)
        shutil.rmtree(base)
        after = default_session()
        check("the default session's server is the same process", server == default_server(), server)
        changed = {p: (before.get(p), after.get(p)) for p in {**(before or {}), **(after or {})}
                   if before.get(p) != after.get(p)} if before and after else before != after
        # Its agent can have been between two processes in the first list, never gone in the second.
        excused = {p for p in taken_over(began) if (after or {}).get(p) and p in (changed or ())}
        check("the default session has the same panes, sessions and processes, takeovers aside",
              set(changed or ()) == excused, f"changed: {changed or 'nothing'}")
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
