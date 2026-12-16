"""orch new: start a new orchestrator in a new herdr tab on this machine.

`orch new --cwd DIR --goal TEXT --until T [--model M] [--effort E] [--account N|auto]
[--plan-first] [--rules TEXT ...] [--name NAME] [--worktree] [--worker-model M]
[--max-workers N] [--id ID] [--dry-run] [--json]`. The start is
kept in ~/.claude/orch/new/<id>/new.json; each step is `doing`, `ok` or `failed`, logged as a
`start` event {action, step, status, error} (a failure alerts):

  pane     with --worktree, `git worktree add <folder>-<name> -b orch/<name>` first; a herdr tab
           in the folder (its root pane is the orchestrator's, printed first); a new lineage for
           that pane whose decision log starts with the goal and the owner's rules as user
           entries (D1, D2, ...); the brief, ~/.claude/orch/new/<id>/brief.md
  claude   `HANDOFF_LINEAGE=<lineage> claude-acc N --session-id S [--model M] [--effort E]`
           typed into the pane, until the agent is up
  trust    only when the new agent stops at a dialog (folder trust on that account): it waits
           up to 15 minutes for an answer in the pane, as a takeover does
  run      `orch run` registered for the pane (goal, until, cwd, settings, no workers yet)
  read     with --plan-first: "Read <brief> and do it." sent; ok once the orchestrator asks
           `orch ask --kind plan`, which makes `plan` doing until the owner answers
  brief    without --plan-first: the same prompt, ok once the agent works on it

A second start with the same id starts nothing: it prints the first one's state. --dry-run
prints the steps and the brief and changes nothing.
"""
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orch
import orch_os

READY_WAIT = 90  # seconds for the new agent to come up, as a takeover's
BLOCKED_POLLS = 3  # one-second polls at a dialog before it counts as waiting there
SETTLE = 2  # seconds an idle agent gets for a late dialog to show before it is typed into
WORD = re.compile(r"[A-Za-z0-9._\[\]-]{1,64}")  # model, effort, name: nothing for a shell

PLAN_FIRST = """\
## Plan first

Before any other work, read the folder (README, CLAUDE.md or AGENTS.md, handoff docs) and plan
the run. Then:

1. Call the `report` tool (role orchestrator, state `waiting_on_owner`) with the plan as
   `roadmap` items (status `next` or `later`, with an owner where you know it) and a one-line
   summary.
2. Ask for the owner's OK: `orch ask --kind plan --option "Approve and start workers"
   --option "Cancel the run" "Plan ready: <the plan in one line>"`.
3. End your turn and wait. Start no workers and change no files until the answer arrives as a
   prompt. "Approve and start workers": carry out the plan. "Cancel the run": run
   `orch run stop` and stop. A message with changes to the plan instead is the owner's edit:
   revise the plan, report it again and ask again the same way (that replaces the open
   question).
"""


def hook():
    """The context-handoff hook as a module, for its lineage layout and dialog wait."""
    spec = importlib.util.spec_from_file_location("context_handoff", orch.HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def one_line(text):
    return " ".join(text.split())


def tilde(path):
    home = str(Path.home())
    if path == home or path.startswith(home + os.sep):
        return "~" + path[len(home):].replace(os.sep, "/")
    return path


def check(opts):
    """A start record (not saved yet) from the request's fields, or orch.Refused saying why."""
    at = orch.now()
    folder = Path(os.path.expanduser(str(opts.get("folder") or ""))).resolve()
    if not opts.get("folder") or not folder.is_dir():
        orch.die(f"{opts.get('folder') or 'the folder'} is not a folder on {orch.machine_name()}")
    goal = str(opts.get("goal") or "").strip()
    if not goal:
        orch.die("the goal is empty: what the run is for, in the owner's words")
    until = orch.parse_until(str(opts.get("until") or ""), at)
    if until <= at:
        orch.die("the end time has passed")
    for key in ("model", "effort", "worker_model", "name"):
        if opts.get(key) is not None and not WORD.fullmatch(str(opts[key])):
            orch.die(f"{key} {opts[key]!r}: letters, digits and . _ - [ ] only")
    workers = opts.get("max_workers")
    if workers is not None and (isinstance(workers, bool) or not isinstance(workers, int)
                                or not 0 <= workers <= 16):
        orch.die(f"max_workers {workers!r}: a number from 0 to 16")
    rules = opts.get("rules") or []
    if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
        orch.die("rules is a list of texts")
    account = str(opts.get("account") or "auto")
    if account == "auto":
        account = orch.account_for_new(orch.load(orch.ROOT / "accounts.json"))
    orch.check_account(account)
    sid = str(opts.get("id") or uuid.uuid4().hex[:12])
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid):
        orch.die(f"id {sid!r}: letters, digits, - and _ only")
    name = opts.get("name") or None
    cwd = folder
    if opts.get("worktree"):
        if not (folder / ".git").exists():
            orch.die(f"{tilde(str(folder))} is not a git checkout: no worktree")
        name = name or free_name(folder, slug(goal) or folder.name)
        cwd = folder.parent / f"{folder.name}-{name}"
        if cwd.exists():
            orch.die(f"{tilde(str(cwd))} exists already: pick another name for the worktree")
        if has_branch(folder, f"orch/{name}"):
            orch.die(f"{tilde(str(folder))} has a branch orch/{name} already: pick another name "
                     "for the worktree")
    return {"id": sid, "time": at, "folder": str(folder),
            "worktree": bool(opts.get("worktree")), "name": name, "cwd": str(cwd), "goal": goal,
            "until": until, "account": account, "model": opts.get("model"),
            "effort": opts.get("effort"), "worker_model": opts.get("worker_model"),
            "max_workers": workers, "plan_first": bool(opts.get("plan_first")),
            "rules": [r.strip() for r in rules if r.strip()], "session": str(uuid.uuid4()),
            "tab": None, "pane": None, "lineage": None,
            "brief": str(orch.STARTS / sid / "brief.md"), "step": None, "status": "accepted",
            "steps": [], "error": None}


def slug(goal):
    """The goal's first three words, lowercase, letters and digits joined by "-", at most 24
    characters: a worktree's name when none is given."""
    words = re.sub(r"[^a-z0-9]+", " ", goal.lower()).split()
    return "-".join(words[:3])[:24].rstrip("-")


def has_branch(repo, branch):
    return subprocess.run(["git", "-C", str(repo), "show-ref", "--verify", "--quiet",
                           f"refs/heads/{branch}"], check=False, timeout=30).returncode == 0


def free_name(repo, base):
    """base, else base-2, base-3, ...: the first name with no worktree folder next to the repo
    and no orch/<name> branch in it, so a second start in a repo doesn't fail on the first's."""
    n = 1
    while True:
        name = base if n == 1 else f"{base}-{n}"
        if not ((repo.parent / f"{repo.name}-{name}").exists()
                or has_branch(repo, f"orch/{name}")):
            return name
        n += 1


def accept(rec):
    """Save a new start; False when its id exists (a retried request), which starts nothing."""
    try:
        (orch.STARTS / rec["id"]).mkdir(parents=True)
    except FileExistsError:
        return False
    orch.save(orch.STARTS / rec["id"] / "new.json", rec)
    return True


def log_entries(goal, rules, at):
    """The new decision log's first entries: the goal, then each owner rule."""
    when = orch.clock(at, True)
    out = [f'- **D1** {when}, user (orch new, the goal of this run): "{one_line(goal)}"']
    out += [f'- **D{n}** {when}, user (orch new, owner rule): "{one_line(rule)}"'
            for n, rule in enumerate(rules, 2)]
    return "\n".join(out) + "\n"


def brief_text(rec):
    rules = "".join(f"- {r}\n" for r in rec["rules"]) or "- none given\n"
    workers = ""
    if rec.get("max_workers") is not None or rec.get("worker_model"):
        workers = ("\n## Workers\n\n"
                   + (f"At most {rec['max_workers']} at a time. " if rec.get("max_workers")
                      is not None else "")
                   + (f"Start them on model {rec['worker_model']}." if rec.get("worker_model")
                      else "") + "\n")
    where = rec["cwd"] + (f" (a new worktree of {rec['folder']}, branch orch/{rec['name']})"
                          if rec.get("worktree") else "")
    return (
        f"# Orchestrator brief (orch new {rec['id']}, {orch.clock(rec['time'], True)})\n\n"
        f"You are the orchestrator of a new orch run on {orch.machine_name()}, in herdr pane "
        f"{rec['pane']}, folder {where}, started by the owner with "
        "`orch new`.\n\n"
        f"## Goal (the owner's words)\n\n{rec['goal']}\n\n"
        f"## Owner rules\n\n{rules}\n"
        f"They are also D1 (the goal) to D{len(rec['rules']) + 1} in your decision log "
        f"{rec['lineage']}/decisions.md, which you keep (append-only, rules at its top).\n\n"
        f"## Run\n\nRegistered with `orch run` for this pane until "
        f"{orch.clock(rec['until'], True)}, with no workers yet: add them with "
        "`orch run set --add PANE=label` as you start them. `orch status` shows the run.\n"
        + workers + "\n"
        + (PLAN_FIRST if rec["plan_first"] else "## Start\n\nStart on the goal.\n"))


def main(args):
    rec = check({"folder": args.cwd, "goal": args.goal, "until": args.until,
                 "account": args.account, "model": args.model, "effort": args.effort,
                 "worker_model": args.worker_model, "max_workers": args.max_workers,
                 "rules": args.rules or [], "plan_first": args.plan_first, "name": args.name,
                 "worktree": args.worktree, "id": args.id})
    if args.dry_run:
        return start(rec, dry=True)
    if not accept(rec):
        old = orch.load(orch.STARTS / rec["id"] / "new.json")
        print(json.dumps(old, indent=1) if args.json else
              f"{rec['id']} exists: pane {old.get('pane')}, {old.get('step')} {old.get('status')}"
              + (f" ({old['error']})" if old.get("error") else ""))
        return 1 if old.get("status") == "failed" else 0
    code = start(rec)
    if args.json:
        print(json.dumps(orch.load(orch.STARTS / rec["id"] / "new.json"), indent=1))
    return code


def claude_acc():
    return shutil.which("claude-acc") or str(Path.home() / ".local" / "bin" / "claude-acc")


def start(rec, dry=False):
    """Carry out a start; 0 when the orchestrator got its brief, 1 when a step failed."""
    def step(name, status, text=""):
        if dry:
            print(f"would {name} {status}: {text}")
            return
        print(f"{name} {status}: {text}", flush=True)
        orch.start_step(rec, name, status, text,
                        **({"folder": rec["folder"], "goal": rec["goal"]}
                           if name == "pane" else {}))

    current = "pane"
    try:
        if rec["worktree"] and not Path(rec["cwd"]).exists():
            command = ["git", "-C", rec["folder"], "worktree", "add", rec["cwd"], "-b",
                       f"orch/{rec['name']}"]
            if dry:
                print("would run: " + " ".join(shlex.quote(a) for a in command))
            else:
                out = subprocess.run(command, capture_output=True, text=True, timeout=120,
                                     check=False)
                if out.returncode != 0:
                    step("pane", "failed", "git worktree add failed: "
                         + one_line(out.stderr or out.stdout)[:300])
                    return 1
        if dry:
            pane = rec["pane"] = "<pane>"
        else:
            out = orch.herdr("tab", "create", "--cwd", rec["cwd"], "--label",
                             rec.get("name") or Path(rec["cwd"]).name, "--no-focus")
            result = json.loads(out.stdout or "{}").get("result") or {}
            pane = (result.get("root_pane") or {}).get("pane_id")
            if out.returncode != 0 or not pane:
                step("pane", "failed", "herdr couldn't open a tab: "
                     + one_line(out.stderr or out.stdout or "no answer")[:300])
                return 1
            rec.update(tab=(result.get("tab") or {}).get("tab_id"), pane=pane)
        h = hook()
        base = orch.ROOT / orch_os.project_slug(rec["cwd"])
        if dry:
            rec["lineage"] = str(base / f"{pane}-<time>-{rec['session'][:8]}")
            print(brief_text(rec))
        else:
            lineage = h.new_lineage(base, rec["session"], pane)
            for name in ("decisions.md", h.IN_FORCE):  # the owner's goal and rules bind
                with open(lineage / name, "a") as f:
                    f.write(log_entries(rec["goal"], rec["rules"], rec["time"]))
            h.seal(lineage)
            rec["lineage"] = str(lineage)
            Path(rec["brief"]).write_text(brief_text(rec))
        step("pane", "ok", f"{pane} in a new tab in {rec['cwd']}; decision log "
                           f"{rec['lineage']}/decisions.md; brief {rec['brief']}")

        current = "claude"
        args = ["--session-id", rec["session"]]
        args += ["--model", rec["model"]] if rec["model"] else []
        args += ["--effort", rec["effort"]] if rec["effort"] else []
        env, argv = orch_os.account_command(rec["account"], args)
        command = orch_os.pane_line(pane, {"HANDOFF_LINEAGE": rec["lineage"], **env}, argv)
        if not dry:
            orch.herdr("pane", "run", pane, command)
        step("claude", "doing", command)
        if not dry:
            how = ready(rec, pane, h.DIALOG_WAIT, step)
            if how != "ready":
                current = how
                step(how, "failed", f"no ready agent in {pane} after running {command}"
                     + (" (nobody answered the dialog)" if how == "trust" else ""))
                return 1
            if rec.get("name"):
                orch.herdr("agent", "rename", pane, rec["name"])
        step("claude", "ok", f"Claude is up in {pane} on account {rec['account']}")

        current = "run"
        settings = {k: rec[k] for k in ("folder", "worktree", "model", "effort", "worker_model",
                                        "max_workers", "plan_first", "account")}
        run = orch.new_run(pane, rec["until"], rec["goal"], {}, rec["cwd"], orch.now())
        run["settings"] = settings
        if not dry:
            orch.save_run(pane, run, "start")
        step("run", "ok", f"run {pane} until {orch.clock(rec['until'], True)}")

        current = "read" if rec["plan_first"] else "brief"
        text = f"Read {rec['brief']} and do it."
        problem = "" if dry else deliver(pane, text)
        if problem:
            step(current, "failed", problem)
            return 1
        step(current, "doing" if rec["plan_first"] else "ok",
             "reading the folder and writing the plan" if rec["plan_first"]
             else f"{pane} is working on the brief")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        step(current, "failed", repr(e))
        return 1


def at_dialog(pane):
    """Whether the screen ends with one of Claude Code's dialogs ("Enter to confirm · Esc to
    cancel", "Esc to cancel · Tab to amend"). herdr can call a new agent idle while it shows
    the folder-trust question, and typing there answers it."""
    words = " ".join(orch.screen_lines(pane, 40, "visible") or []).split()
    return "Esc to cancel" in " ".join(words[-8:])  # words: a narrow pane wraps the line


def ready(rec, pane, dialog_wait, step):
    """Wait for the new agent: "ready", or "claude"/"trust" for the step that timed out. Up to
    READY_WAIT seconds, or dialog_wait once it sits at a dialog (the `trust` step)."""
    def status():
        now = ((orch.agents() or {}).get(pane) or {}).get("agent_status")
        return "blocked" if now in ("idle", "done") and at_dialog(pane) else now

    blocked, trust = 0, False
    deadline = orch.now() + READY_WAIT
    while orch.now() < deadline:
        state = status()
        if state in ("idle", "done"):
            orch.sleep(SETTLE)
            state = status()
            if state in ("idle", "done"):
                if trust:
                    step("trust", "ok", "answered")
                return "ready"
        blocked = blocked + 1 if state == "blocked" else 0
        if blocked == BLOCKED_POLLS and not trust:
            trust = True
            text = (f"{pane}: the new orchestrator for {tilde(rec['cwd'])} is at a dialog "
                    f"(folder trust on account {rec['account']}?); answer it in the pane, then it "
                    f"gets its brief (waiting up to {dialog_wait // 60} min)")
            step("trust", "doing", text)
            orch.emit("respawn-dialog", "New orchestrator waits at a dialog", text, pane,
                      push=True, action=rec["id"])
            deadline = orch.now() + dialog_wait
        orch.sleep(1)
    return "trust" if trust else "claude"


def deliver(pane, text):
    """Prompt the agent and check that it started: Enter if the text sits in the input box,
    then the prompt once more. "" once it started, else what went wrong. Nothing is typed while
    a dialog shows: Enter would answer it."""
    def started():
        return orch.herdr("agent", "wait", pane, "--until", "working", "--timeout", "30000",
                          timeout=60).returncode == 0

    for send in (lambda: orch.prompt(pane, text),
                 lambda: orch.herdr("agent", "send-keys", pane, "enter"),
                 lambda: orch.prompt(pane, text)):
        if at_dialog(pane):
            return f"the agent in {pane} is at a dialog: answer it there"
        send()
        if started():
            return ""
    return f"the agent in {pane} did not start on {text!r} (sent twice)"
