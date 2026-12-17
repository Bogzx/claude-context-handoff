"""orch discord: the owner's alerts in Discord, and the owner's answers from it. Standard library
only, over Discord's REST API (the Message Content intent lets the bot read the owner's text).

It is on when ORCH_DISCORD_TOKEN, ORCH_DISCORD_USER (the owner's user id) and ORCH_DISCORD_CHANNEL
are in ~/.config/orch/.env, and does nothing without them. Every run of this machine gets a thread
in the channel: its questions and problems go there, and what the owner writes there goes to that
run's orchestrator. An agent without a run has a thread of its own, and so have the alerts of no
agent: nothing is posted in the channel itself but the answers to what the owner writes there.
`status` in the channel or a thread is answered from orch's own files.

  notify(event)    called by both emit functions: starts `orch discord send` as a detached process
                   for an event that is sent, so Discord can never hold up the command that alerts.
  send(cfg, event) posts it in the thread of the run, of the agent or of the machine.
  poll(cfg)        every 30 seconds from a timer, one at a time: opens the threads, reads what the
                   owner wrote, delivers it at most once, sends the replies and closes the threads
                   of ended runs. With no active run and no open question it asks Discord nothing.
  check()          what is missing in the setup, by name.

~/.claude/handoffs/discord.json holds the threads, the messages sent for questions, what waits
for an agent and the last message read per thread. Every change to it is read, made and saved
under discord.json.lock; the lock is held across no request but the one that opens or
renames a thread.
Python 3.8 compatible.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPException
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote
from zlib import crc32

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orch
import orch_os

ROOT = orch.ROOT
STATE = ROOT / "discord.json"
API = "https://discord.com/api/v10"
TIMEOUT = 10  # seconds for one request
RATE_TRIES = 5  # for one request that Discord's rate limit holds back
RESEND_FOR = 24 * 3600  # an older one has been seen elsewhere, or no longer matters
SEND_PATIENCE = 30 * 60  # seconds an alert waits for it, in its own process
RESEND = 60  # seconds after which a question that isn't in Discord is sent again
LIMIT = 2000  # characters in a message
QUESTION_CHARS = 600
GOAL_CHARS = 50  # in a thread's name
REPLY_CHARS = 1800  # of the orchestrator's last message
CHANNEL_AGE = 10 * 60  # a message in the channel older than this when read is not answered
STILL_WORKING = 15 * 60
QUIET = 3600  # after the last message in it, the thread of an agent without a run is closed
WAIT_FOR = 24 * 3600  # how long a message for such an agent keeps its thread open
ALERTS = "@"  # the key of the thread for alerts of no agent
PROMPTABLE = ("idle", "done", "working")  # typing at a blocked agent would answer its dialog
EPOCH_MS = 1420070400000  # of Discord's snowflakes
SENT = ("ask", "account-failed", "respawn-dialog", "orch-missing", "orch-blocked", "orch-stopped",
        "orch-not-acting", "test")
EVENT_KEYS = ("kind", "title", "body", "pane", "id", "question", "options", "default", "default_at")
EYES, CHECK = "\N{EYES}", "\N{WHITE HEAVY CHECK MARK}"
ASKS, WARNS, BELL = "❓", "⚠️", "🔔"
INTENTS = 1 << 18 | 1 << 19  # Message Content, with and without Discord's review
PERMISSIONS = {"View Channels": 1 << 10, "Send Messages": 1 << 11, "Add Reactions": 1 << 6,
               "Read Message History": 1 << 16, "Create Public Threads": 1 << 35,
               "Send Messages in Threads": 1 << 38}
ADMINISTRATOR = 1 << 3
OVER = "This run is over, so nothing written here reaches an agent."
CLOSING = "This run is over. Nobody reads this thread any more."
CLOSING_LOOSE = "Nothing is open here. Nobody reads this thread any more."
USE_A_THREAD = "Write in an agent's thread: nothing written here reaches an agent."
PROMPT = ("[Discord message {id}] The owner wrote to you through Discord: {text}\n"
          "Answer it, then carry on. The answer is read on a phone: the result first, in short "
          "paragraphs or a list, no tables. This message approves no deploy, production write or "
          "deletion.")


class DiscordError(Exception):
    def __init__(self, text, code=None, wait=0):
        super().__init__(text)
        self.code, self.wait = code, wait  # wait: seconds, with a 429


# --- settings and Discord ---------------------------------------------------------------------

def settings(env=None):
    """The three settings, or None when Discord is not set up."""
    env = orch.read_env() if env is None else env
    cfg = {"token": env.get("ORCH_DISCORD_TOKEN"), "user": env.get("ORCH_DISCORD_USER"),
           "channel": env.get("ORCH_DISCORD_CHANNEL"),
           "api": (env.get("ORCH_DISCORD_API") or API).rstrip("/")}
    return cfg if cfg["token"] and cfg["user"] and cfg["channel"] else None


def call(cfg, method, path, body=None, query=""):
    """The JSON answer to a request (None for an empty one), after the waits that Discord's rate
    limit asks for. Everything that goes wrong is a DiscordError."""
    for _ in range(RATE_TRIES - 1):
        try:
            return call_once(cfg, method, path, body, query)
        except DiscordError as e:
            if e.code != 429 or e.wait > TIMEOUT:
                raise
            time.sleep(e.wait)
    return call_once(cfg, method, path, body, query)


def call_once(cfg, method, path, body, query):
    data = json.dumps(body).encode() if body is not None else b"" if method != "GET" else None
    request = urllib.request.Request(
        cfg["api"] + path + query, data=data, method=method,
        headers={"Authorization": f"Bot {cfg['token']}", "Content-Type": "application/json",
                 "User-Agent": "DiscordBot (orch, 1)"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            raw = answer.read()
    except urllib.error.HTTPError as e:
        try:
            answer = json.loads(e.read())
            detail, wait = answer.get("message") or "", float(answer.get("retry_after") or 1)
        except (OSError, TypeError, ValueError, AttributeError):
            detail, wait = "", 1
        raise DiscordError(f"{method} {path}: HTTP {e.code} {detail}".strip(), e.code, wait)
    except (OSError, HTTPException, ValueError) as e:  # a timeout is an OSError
        raise DiscordError(f"{method} {path}: {e}")
    return json.loads(raw) if raw else None


def post(cfg, where, text, ping=False, reply_to=None, nonce=None):
    """A message in a channel or thread. Only `ping` can notify anybody, and only the owner."""
    if len(text) > LIMIT:
        text = text[:LIMIT - 1] + "…"
    body = {"content": text,
            "allowed_mentions": {"parse": [], "users": [cfg["user"]] if ping else []}}
    if reply_to:
        body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
    if nonce:  # Discord drops a second message with it
        body.update(nonce=str(nonce), enforce_nonce=True)
    return call(cfg, "POST", f"/channels/{where}/messages", body)


def reply(cfg, entry, text, tag):
    """Reply to the owner's message. With the nonce a crash right after it repeats nothing; tag
    tells apart the replies that one message can get."""
    sent = post(cfg, entry["where"], text, reply_to=entry["id"], nonce=f"{entry['id']}{tag}")
    if is_loose(entry["run"] or ""):
        update(lambda s: s["threads"].get(entry["run"], {}).update(used=orch.now()))
    return sent


def react(cfg, where, mid, emoji):
    call(cfg, "PUT", f"/channels/{where}/messages/{mid}/reactions/{quote(emoji, safe='')}/@me")


def snowflake(ts):
    """The smallest message id there can be at this time."""
    return str(max(int(ts * 1000) - EPOCH_MS, 0) << 22)


def written(mid):
    """When the message with this id was written."""
    return ((int(mid) >> 22) + EPOCH_MS) / 1000


def failed(cfg, error, pane=None):
    orch.emit("discord-failed", "Discord failed", str(error).replace(cfg["token"], "***"), pane)


# --- the state --------------------------------------------------------------------------------

def read():
    state = orch.load(STATE)
    for key in ("threads", "questions", "seen"):
        state.setdefault(key, {})
    state.setdefault("inbox", [])
    return state


@contextmanager
def locked():
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(STATE.with_name("discord.json.lock"), "a") as f:
        orch_os.lock(f)
        yield


def update(change):
    """Read the state, `change` it and save it, all under the lock; returns what change returns."""
    with locked():
        state = read()
        out = change(state)
        orch.save(STATE, state)
        return out


def change_entry(uid, **fields):
    def apply(state):
        for entry in state["inbox"]:
            if entry["id"] == uid:
                entry.update(fields)
    update(apply)


def drop_entry(uid):
    update(lambda s: s.update(inbox=[e for e in s["inbox"] if e["id"] != uid]))


def run_key(run):
    return f"{run['orchestrator']}@{run['created']}"


def current(key):
    """The run with this key while it is active, else None: another can have taken its pane."""
    run = orch.load_run(key.rpartition("@")[0])
    return run if orch.active(run) and run_key(run) == key else None


def is_loose(key):
    """The thread of an agent without a run ("<pane>@"), or of the machine's alerts."""
    return key.endswith("@")


def thread_name(cfg, key, run):
    if key == ALERTS:
        return f"{cfg['machine']} / alerts"
    if not run:
        pane = key[:-1]
        who = orch.lead_name(pane, None, (orch.agents() or {}).get(pane))
        return " / ".join(([who] if who != pane else []) + [cfg["machine"], pane])[:100]
    project = os.path.basename((run.get("cwd") or "").rstrip("/")) or run["orchestrator"]
    goal = " ".join((run.get("goal") or "").split())
    goal = re.split(r"[,;(\[]|\.(?:\s|$)", goal)[0].strip() or goal
    if len(goal) > GOAL_CHARS:
        goal = (goal[:GOAL_CHARS].rpartition(" ")[0] or goal[:GOAL_CHARS - 1]) + "…"
    name = " / ".join([project, cfg["machine"]] + ([goal] if goal else []))
    return name if len(name) <= 100 else name[:99] + "…"


def thread_of(cfg, key, run=None):
    """The id of a run's thread, or of a loose one. A thread that doesn't exist yet is opened with
    the lock held, so two alerts at once open one. A run takes over its pane's loose thread."""
    name = thread_name(cfg, key, run)
    with locked():
        state = read()
        loose = f"{run['orchestrator']}@" if run else None
        if key not in state["threads"] and loose in state["threads"]:
            take_over(cfg, state, loose, key, name)
        if key not in state["threads"]:
            made = call(cfg, "POST", f"/channels/{cfg['channel']}/threads",
                        {"name": name, "type": 11, "auto_archive_duration": 10080})
            state["threads"][key] = {"id": made["id"], "pane": key.rpartition("@")[0]}
            state["seen"][made["id"]] = made["id"]
        state["threads"][key]["used"] = orch.now()
        orch.save(STATE, state)
        return state["threads"][key]["id"]


def take_over(cfg, state, loose, key, name):
    tid = state["threads"][loose]["id"]
    try:
        call_once(cfg, "PATCH", f"/channels/{tid}", {"name": name}, "")
    except DiscordError as e:
        if e.code == 404:  # the owner deleted it
            return drop_thread(state, loose, tid)
        # Any other failure, such as Discord's limit on renames, only leaves the old name.
    state["threads"][key] = state["threads"].pop(loose)
    for entry in state["inbox"]:
        if entry.get("run") == loose:
            entry["run"] = key


def drop_thread(state, key, tid):
    state["threads"].pop(key, None)
    state["seen"].pop(tid, None)
    state["questions"] = {q: e for q, e in state["questions"].items() if e["channel"] != tid}
    state["inbox"] = [e for e in state["inbox"] if e["where"] != tid]


def forget(key, tid):
    """The thread is closed, or the owner deleted it."""
    update(lambda s: drop_thread(s, key, tid))


# --- the look of a message --------------------------------------------------------------------

def plain(text):
    """Text that Discord shows as it is written, on one line."""
    return re.sub(r"([\\*_~`|<\[\]])", r"\\\1", " ".join(text.split()))


def fit(text, size):
    """Cut to size. A code block left open is closed, or it would swallow what follows."""
    fence = "\n```"
    if len(text) + (len(fence) if text.count("```") % 2 else 0) > size:
        text = text[:size - len(fence) - 1].rstrip() + "…"
    return text + (fence if text.count("```") % 2 else "")


def brief(text, width=100):
    """Its first line, without code fences: one line of a list."""
    return orch.first_line(text.replace("```", ""), width)


def cells(line):
    return [c.strip() for c in re.split(r"(?<!\\)\|", re.sub(r"^\||(?<!\\)\|$", "", line.strip()))]


def untabled(text):
    """Markdown tables as lists: Discord shows a table as its raw lines."""
    out, head, start, code, lines = [], None, 0, False, text.split("\n")
    for n, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            code = not code
        if code or "|" not in line:
            head = None
        elif head:
            if n == start + 1:
                continue  # the line of dashes
            first, *rest = cells(line)
            parts = [first if "*" in first else f"**{first}**"] if first else []
            parts += [f"{h}: {c}" if h else c for h, c in zip_longest(head[1:], rest, fillvalue="")
                      if c]
            line = "- " + " · ".join(parts)
        elif re.fullmatch(r"\s*\|?(\s*:?-+:?\s*\|)+(\s*:?-+:?)?\s*", "".join(lines[n + 1:n + 2])) \
                and "|" in "".join(lines[n + 2:n + 3]):
            head, start = cells(line), n
            continue
        out.append(line)
    return "\n".join(out)


def laid_out(cfg, icon, title, parts, pane, how=""):
    """An alert: what it is in bold, its parts, and a small last line with where it comes from, how
    to answer and the ping. That line is never cut."""
    head = f"**{icon} {fit(plain(title), 200)}**\n"
    where = " on ".join(filter(None, [pane, cfg["machine"]]))
    foot = "\n\n-# " + " · ".join(filter(None, [where, how, f"<@{cfg['user']}>"]))
    body = "\n\n".join(p for p in parts if p)
    return head + fit(body, LIMIT - len(head) - len(foot)) + foot


# --- sending ----------------------------------------------------------------------------------

def notify(event):
    """Called when an alert is pushed: for one that goes to Discord, start its send as a process
    of its own and go on."""
    if not (event["kind"] in SENT or event["kind"] == "respawn-failed" and event.get("final")):
        return
    if not settings():
        return
    slim = {k: event.get(k) for k in EVENT_KEYS}
    slim["body"] = (slim["body"] or "")[:LIMIT]  # more never fits
    slim["question"] = (slim["question"] or "")[:LIMIT]
    run = orch.run_of(event["pane"])[0] if event.get("pane") else None
    slim["run"] = run_key(run) if run else None  # now: the send can come after the run's end
    command = [sys.executable, str(Path(__file__).resolve().parent / "orch.py"), "discord", "send",
               json.dumps(slim)]
    try:
        orch_os.spawn_detached(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    except OSError:
        pass


def question_text(cfg, event):
    options = []
    for number, option in enumerate(event.get("options") or [], 1):
        danger = option.get("danger") or "none"
        options.append(f"**{number}.** {plain(option['label'])}" + (
            f" {WARNS} {danger}: type the full name" if danger != "none" else ""))
    default = event.get("default") and (f"Goes to **{plain(event['default'])}** at "
                                        f"{orch.clock(event['default_at'])} unless you answer.")
    how = "reply with a number or your own words" if options else "reply to answer"
    return laid_out(cfg, ASKS, "Question", [
        fit(untabled(event.get("question") or event["body"]), QUESTION_CHARS), "\n".join(options),
        default], event.get("pane"), how)


def alert_text(cfg, event):
    body, pane = event["body"], f"{event['pane']}: " if event.get("pane") else ""
    body = body[len(pane):] if body.startswith(pane) else body  # the end says it
    return laid_out(cfg, BELL if event["kind"] == "test" else WARNS, event["title"],
                    [untabled(body)], event.get("pane"))


def send(cfg, event):
    """send_once, after the long waits that Discord's rate limit asks for."""
    waited = 0
    while True:
        try:
            return send_once(cfg, event)
        except DiscordError as e:
            waited += e.wait
            if e.code != 429 or waited > SEND_PATIENCE:
                raise
            time.sleep(e.wait)


def send_once(cfg, event):
    """Post an alert, in its run's thread. A question's message is kept to match the replies."""
    run = current(event["run"]) if event.get("run") else None
    if event["kind"] == "ask" and event.get("run") and not run:
        return  # nobody is left to answer
    if not event.get("run") and event.get("pane"):  # a run can have started since
        run = orch.run_of(event["pane"])[0]
    # One of a run that has ended belongs in no thread that the pane's next run could take over.
    key = run_key(run) if run else ALERTS if event.get("run") else f"{event.get('pane') or ''}@"
    where = thread_of(cfg, key, run)
    text = (question_text if event["kind"] == "ask" else alert_text)(cfg, event)
    nonce = event.get("id")  # a question comes once
    try:
        sent = post(cfg, where, text, ping=True, nonce=nonce)
    except DiscordError as e:
        if e.code != 404:
            raise
        forget(key, where)  # the owner deleted the thread: open another
        where = thread_of(cfg, key, run)
        sent = post(cfg, where, text, ping=True, nonce=nonce)
    if event["kind"] == "ask":
        update(lambda s: s["questions"].update({event["id"]: {"channel": where,
                                                              "message": sent["id"]}}))


def resend(cfg, run):
    """Send the run's open questions that never got to Discord."""
    known = read()["questions"]
    for q in run.get("questions") or []:
        if (q.get("id") and q["id"] not in known and not q.get("answered")
                and RESEND < orch.now() - q["time"] < RESEND_FOR):
            send_question(cfg, q, q.get("pane") or run["orchestrator"], run_key(run))


def send_question(cfg, q, pane, key=None):
    """One that orch has kept. key: its run's."""
    send_once(cfg, dict(q, kind="ask", pane=pane, run=key, body=q["text"], question=q["text"],
                        title=f"Question from {pane} on {cfg['machine']}"))


# --- what the owner wrote ---------------------------------------------------------------------

def answered(qid):
    _, q = orch.find_question(qid)
    return not q or bool(q.get("answered"))


def open_questions(key, tid, state):
    """In the thread: the run's, also those whose message the state doesn't know, and those asked
    there before the run."""
    of_run = [q["id"] for q in (current(key) or {}).get("questions") or []
              if q.get("id") and not q.get("answered")]
    return of_run + [q for q, e in state["questions"].items()
                     if e["channel"] == tid and q not in of_run and not answered(q)]


def reply_entry(base, text, **extra):
    return dict(base, kind="reply", text=text, **extra)


def closed_text(q):
    if not q:
        return "That question no longer exists."
    answer = plain(orch.first_line(q["answer"] or "", 200))
    return f"This question is already closed. The answer was **{answer}**."


def same(text, label):
    """Case and spaces don't matter: Discord shows several spaces as one."""
    return text.lower().split() == label.lower().split()


def is_pick(q, text):
    """A number or an option's name: it means nothing once the question is closed."""
    return bool(re.fullmatch(r"\d+", text)) or any(
        same(text, o["label"]) for o in q.get("options") or [])


def message_entry(base, text, closed=None):
    """The owner's text for the run's orchestrator. closed: the answered question it replies to."""
    if closed:
        text += (f"\n(It replies to the question {orch.first_line(closed['text'], 200)!r}, which "
                 f"was already answered: {closed['answer']!r}.)")
    return dict(base, kind="message", pane=base["run"].rpartition("@")[0], state="waiting",
                text=PROMPT.format(id=base["id"], text=text))


def answer_entry(base, qid, text):
    """What becomes of the owner's text on question qid: a reply that refuses it, or the answer
    to deliver."""
    run, q = orch.find_question(qid)
    if q and q.get("answered") and base["run"] and not is_pick(q, text):
        return message_entry(base, text, q)
    if not q or q.get("answered"):
        return reply_entry(base, closed_text(q))
    options, said = q.get("options") or [], text
    labels = [o["label"] for o in options]
    if options and re.fullmatch(r"\d+", text):
        number = int(text)
        if not 1 <= number <= len(options):
            return reply_entry(base, f"There is no option {number}.\n\n" + "\n".join(
                f"**{n}.** {plain(label)}" for n, label in enumerate(labels, 1)))
        picked = options[number - 1]
        if picked["danger"] != "none":
            return reply_entry(base, f"{WARNS} A number isn't enough for this one "
                                     f"({picked['danger']}).\n\nTo pick it, **type "
                                     f"{plain(picked['label'])} in full**.")
        text = picked["label"]
    elif options and not any(same(text, label) for label in labels):
        risky = [o["label"] for o in options if o["danger"] != "none"]
        text += f" (no approval of {', '.join(risky)})" if risky else ""
    else:
        text = next((label for label in labels if same(text, label)), text)
    return dict(base, kind="answer", qid=qid, text=text, said=said, state="waiting",
                pane=q.get("pane") or (run or {}).get("orchestrator"))


def entries_for(cfg, m, tid, key, channel, state):
    """What to do about a message found in a thread (of run `key`, or None: it ended) or in the
    channel."""
    text = (m.get("content") or "").strip()
    if m["author"]["id"] != cfg["user"] or m.get("type") not in (0, 19) or not text:
        return []
    base = {"id": m["id"], "where": tid, "run": key}
    ref = (m.get("message_reference") or {}).get("message_id")
    qid = next((q for q, e in state["questions"].items()
                if ref and e["message"] == ref and e["channel"] == tid), None)
    if channel and not qid:
        # Old text was written while nothing read the channel. A reply to another machine's
        # question is its to answer.
        if int(m["id"]) < int(snowflake(orch.now() - CHANNEL_AGE)) or (
                ref and key != ALERTS):
            return []
        return [reply_entry(base, "", status="*") if text.lower() == "status"
                else reply_entry(base, USE_A_THREAD)]
    if not channel and key is None:
        return [reply_entry(base, OVER)]
    if qid:
        return [answer_entry(base, qid, text)]
    if text.lower() == "status":
        return [reply_entry(base, "", status="*" if is_loose(key) else key)]
    if re.fullmatch(r"\d+", text):
        opened = open_questions(key, tid, state)
        if len(opened) == 1:
            return [answer_entry(base, opened[0], text)]
        return [reply_entry(base, "**Reply to the question you mean**\n\n" + "\n".join(
            f"- {brief(orch.find_question(q)[1]['text'])}" for q in opened)
            if opened else "No question is open here.")]
    return [message_entry(base, text)]


def read_source(cfg, tid, key, channel, ended=False):
    """Take in what the owner wrote since the last look: the cursor moves in the same save that
    adds what there is to do, so a message is taken in once."""
    state = read()
    after = state["seen"].get(tid) or tid
    if channel and tid not in state["seen"]:  # the first look: from the oldest question, if any
        after = min([snowflake(orch.now() - CHANNEL_AGE)] + [
            e["message"] for e in state["questions"].values() if e["channel"] == tid], key=int)
    while True:
        try:
            page = call(cfg, "GET", f"/channels/{tid}/messages", query=f"?after={after}&limit=100")
        except DiscordError as e:
            if tid == cfg["channel"] or e.code != 404:
                raise
            # Deleted: the next alert or look opens another, and a run's open questions are sent
            # there (resend). Those from outside a run are sent again here.
            lost = [orch.find_question(q) for q in open_questions(key, tid, read())]
            forget(key, tid)
            for q in (q for run, q in lost if not run):
                send_question(cfg, q, q["pane"])
            return
        page = sorted(page or [], key=lambda m: int(m["id"]))
        if not page:
            return
        state = read()
        found = [e for m in page for e in entries_for(cfg, m, tid, None if ended else key, channel,
                                                      state)]

        def take(s, found=found, last=page[-1]["id"]):
            s["inbox"].extend(found)
            s["seen"][tid] = last
            if found and key in s["threads"]:
                s["threads"][key]["used"] = orch.now()
        update(take)
        after = page[-1]["id"]
        if len(page) < 100:
            return


# --- what the orchestrators are doing ---------------------------------------------------------

def chunks(text, size=1900):
    out, cur = [], ""
    for line in text.split("\n"):
        line = line[:size]
        if cur and len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    return out + [cur] if cur else out


def status_text(cfg, run, ags, detail):
    """One run from orch's files and herdr's list: nothing is asked of any agent."""
    at, pane = orch.now(), run["orchestrator"]
    agent = ags.get(pane)
    views = [orch.view(p, ags.get(p), run, at) for p in run.get("workers") or {}]
    states = [orch.stopped_state(v) or v["state"] for v in views]
    state = (agent or {}).get("agent_status", "missing")
    parts = [f"**{plain(orch.lead_name(pane, run, agent))}** on {cfg['machine']}: **{state}**, "
             f"{orch.ago(run['until'] - at)} left"]
    if run.get("goal"):
        parts[0] += "\n> " + plain(orch.first_line(run["goal"], 100))
    if detail and views:
        parts.append("**Workers**\n" + "\n".join(
            f"- `{v['pane']}` {plain(v['label'])}: {state}" for v, state in zip(views, states)))
    else:
        counts = {s: states.count(s) for s in sorted(set(states))}
        parts.append("**Workers:** " + (", ".join(f"{n} {s}" for s, n in counts.items()) or "none"))
    opened = [f"- {brief(q['text'])} (`{q['id']}`)"
              for q in run.get("questions") or [] if not q.get("answered")]
    if opened:
        parts.append("\n".join(["**Open questions**"] + opened))
    summary = (orch.status_of(pane).get("report") or {}).get("summary")
    if summary:
        parts.append("**Last report**\n" + brief(summary, 160))
    return "\n\n".join(parts)


def status_for(cfg, key):
    """The status the owner asked for: a run's, or (key "*") every active run of this machine."""
    ags = orch.agents() or {}
    runs = [r for r in orch.all_runs() if orch.active(r) and key in ("*", run_key(r))]
    if not runs:
        return f"{cfg['machine']}: no active run."
    return "\n\n".join(status_text(cfg, r, ags, key != "*") for r in runs)


# --- delivering -------------------------------------------------------------------------------

def put_mark(cfg, entry):
    try:
        react(cfg, entry["where"], entry["id"], entry["mark"])
    except DiscordError as e:
        if e.code != 404:  # 404: the owner deleted the message
            raise
    change_entry(entry["id"], mark=None)


def wait(cfg, entry, blocked):
    """The agent can't be prompted now: the message is tried again at the next look. The owner is
    told once."""
    blocked.add(entry["pane"])
    if not entry.get("told"):
        reply(cfg, entry, f"{entry['pane']} can't be prompted now (it may be at a dialog or gone). "
              "Your message waits and is tried again at the next look.", "w")
        change_entry(entry["id"], told=True)


def deliver(cfg, entry, ags, blocked):
    """Prompt the agent. `delivering` is saved before, so a crash in between is never repeated."""
    if entry["kind"] == "answer" and entry["run"] and answered(entry["qid"]):
        _, q = orch.find_question(entry["qid"])  # it was still open when the owner's text was read
        if q and entry.get("said") and not is_pick(q, entry["said"]):
            entry = message_entry(entry, entry["said"], q)
            change_entry(entry["id"], **entry)
    uid, pane = entry["id"], entry["pane"]
    if pane in blocked:
        return
    if entry.get("run"):  # looked up now: the run can have ended since this poll began
        if not is_loose(entry["run"]) and not current(entry["run"]):
            reply(cfg, entry, OVER, "o")
            return drop_entry(uid)
    if entry["kind"] == "answer" and answered(entry["qid"]):
        reply(cfg, entry, closed_text(orch.find_question(entry["qid"])[1]), "c")
        return drop_entry(uid)
    if (ags.get(pane) or {}).get("agent_status") not in PROMPTABLE or orch.at_dialog(pane):
        return wait(cfg, entry, blocked)
    session = ((ags.get(pane) or {}).get("agent_session") or {}).get("value")
    account = orch.status_of(pane).get("account")
    path = transcript(session, account)
    offset = path.stat().st_size if path else 0  # the turn comes after this
    change_entry(uid, state="delivering")
    if entry["kind"] == "answer":
        try:
            orch.answer(entry["qid"], entry["text"])
            sent = True
        except orch.Refused:  # the prompt failed: nothing was recorded
            sent = False
    else:
        sent = orch.prompt(pane, entry["text"])
    if not sent:
        change_entry(uid, state="waiting")
        return wait(cfg, entry, blocked)
    mark = dict(entry, mark=CHECK if entry["kind"] == "answer" else EYES)
    change_entry(uid, state="done" if entry["kind"] == "answer" else "sent", mark=mark["mark"],
                 at=orch.now(), session=session, account=account, offset=offset)
    put_mark(cfg, mark)


def transcript(session, account):
    """The session's transcript, or None. On Windows each account has its own projects folder."""
    if not session:
        return None
    return orch.transcript_path(session) or next(
        (orch_os.account_dir(account or "1") / "projects").glob(f"*/{session}.jsonl"), None)


def starts_turn(record):
    """A prompt: no tool result, no hook's feedback and nothing of a subagent."""
    if record.get("type") != "user" or record.get("isMeta") or record.get("isSidechain"):
        return False
    content = (record.get("message") or {}).get("content")
    return isinstance(content, str) or not any(
        isinstance(c, dict) and c.get("type") == "tool_result" for c in content or [])


def turn_of(entry):
    """(when it began, its last text, whether another one followed) for the turn that took the
    message in, or None. A queue-operation record only means that the message waits."""
    path, began, text = transcript(entry.get("session"), entry.get("account")), None, ""
    if not path:
        return None
    with open(path, "rb") as f:
        f.seek(entry.get("offset") or 0)
        for line in f:
            try:
                record = json.loads(line)
            except ValueError:
                continue  # it is being written
            if not isinstance(record, dict):
                continue
            queued = (record.get("attachment") or {}).get("type") == "queued_command"
            if began is None:
                if (starts_turn(record) or queued) and f"[Discord message {entry['id']}]" in (
                        json.dumps(record)):
                    began = datetime.fromisoformat(
                        record["timestamp"].replace("Z", "+00:00")).timestamp()
            elif starts_turn(record):
                return began, text, True
            elif record.get("type") == "assistant" and not record.get("isSidechain"):
                said = [c.get("text") or "" for c in (record.get("message") or {}).get("content")
                        or [] if isinstance(c, dict) and c.get("type") == "text"]
                text = next((s.strip() for s in reversed(said) if s.strip()), text)
    return (began, text, False) if began is not None else None


def track(cfg, entry, ags):
    """The orchestrator's last message of the turn that handled the message comes back."""
    turn, status = turn_of(entry), orch.status_of(entry["pane"])
    if turn:
        began, text, followed = turn
        same = status.get("session") in (None, entry.get("session"))
        # The status is written before a Stop hook can send the agent on: then it still works.
        still = (ags.get(entry["pane"]) or {}).get("agent_status") in ("working", "blocked")
        # Another session in the pane means that this one ended, and its last turn with it.
        ended = followed or not same or (status.get("event") == "Stop" and not still
                                         and (status.get("time") or 0) > began)
        if ended:
            text = text or (status.get("last") if same and not followed else "") or "(no message)"
            reply(cfg, entry, fit(untabled(text), REPLY_CHARS), "a")
            return change_entry(entry["id"], state="done")
    if not entry.get("long") and orch.now() - entry["at"] >= STILL_WORKING:
        reply(cfg, entry, f"{entry['pane']} is still working on it.", "s")
        change_entry(entry["id"], long=True)
    return None


def handle(cfg, entry, ags, blocked):
    uid = entry["id"]
    if entry["kind"] == "reply":
        text = status_for(cfg, entry["status"]) if "status" in entry else entry["text"]
        # Every machine answers a status, and only one of them stray text in the channel.
        machine = f"{crc32(cfg['machine'].encode()) & 0xffff:04x}" if "status" in entry else ""
        for n, part in enumerate(chunks(text)):
            reply(cfg, entry, part, f"{machine}{n}")
        return drop_entry(uid)
    if entry.get("mark"):
        put_mark(cfg, entry)
    if entry["state"] == "delivering":  # a crash left it open whether the agent got it
        reply(cfg, entry, f"I can't tell whether this reached {entry['pane']}. It will not be sent "
              "again: check the pane.", "u")
        change_entry(uid, state="done")
    elif entry["state"] == "waiting":
        deliver(cfg, entry, ags, blocked)
    elif entry["state"] == "sent":
        track(cfg, entry, ags)


# --- the poll ---------------------------------------------------------------------------------

def attempt(errors, function, *args):
    try:
        return function(*args)
    except DiscordError as e:
        errors.append(e)
    return None


def settle(cfg, over, errors):
    """Do what the messages call for, in their order. over: the keys of the runs that ended."""
    state = read()
    ended = {e["id"] for key, e in state["threads"].items() if key in over}
    ags, blocked = orch.agents() or {}, set()
    for entry in state["inbox"]:
        if entry["kind"] != "reply" and entry["where"] in ended:
            drop_entry(entry["id"])  # nobody reads an ended run's thread
        else:
            attempt(errors, handle, cfg, entry, ags, blocked)
    update(lambda s: s.update(inbox=[e for e in s["inbox"]
                                     if e["kind"] == "reply" or e["state"] != "done"
                                     or e.get("mark")]))


def close(cfg, key, tid):
    post(cfg, tid, CLOSING_LOOSE if is_loose(key) else CLOSING, nonce=tid)
    call(cfg, "PATCH", f"/channels/{tid}", {"archived": True})


def close_over(cfg, key, tid):
    close(cfg, key, tid)
    forget(key, tid)


def close_loose(cfg, key):
    """Close a loose thread that is out of use. It leaves the state first, so an alert that comes
    meanwhile opens another, and comes back if Discord fails."""
    def take(s):
        thread = s["threads"].get(key)
        if not thread or in_use(s, key, thread):
            return None
        seen = s["seen"].get(thread["id"])
        drop_thread(s, key, thread["id"])
        return thread, seen
    taken = update(take)
    if not taken:
        return
    thread, seen = taken
    try:
        close(cfg, key, thread["id"])
    except DiscordError as e:
        if e.code == 404:
            return  # the owner deleted it

        def put_back(s):
            if key not in s["threads"]:
                s["threads"][key], s["seen"][thread["id"]] = thread, seen
        update(put_back)
        raise


def in_use(state, key, thread):
    """Whether a loose thread is still read. The machine's alerts stay, and are never closed."""
    since = orch.now() - WAIT_FOR
    return (key == ALERTS or orch.now() - thread.get("used", 0) < QUIET
            or any(e["where"] == thread["id"] and max(e.get("at") or 0, written(e["id"])) > since
                   for e in state["inbox"])
            or bool(open_questions(key, thread["id"], state)))


def report(cfg, errors):
    """One discord-failed event for a failure that goes on, until it works again."""
    was = read().get("failing")
    if bool(errors) != bool(was):
        update(lambda s: s.update(failing=bool(errors)))
    if errors and not was:
        failed(cfg, errors[0])


def poll(cfg):
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(ROOT / "discord.lock", "a") as lock:
        if not orch_os.try_lock(lock):
            return 0  # the one before is still looking
        runs = {run_key(r): r for r in orch.all_runs() if orch.active(r)}
        state = read()
        outside = [q for q, e in state["questions"].items()
                   if e["channel"] == cfg["channel"] and not answered(q)]
        if not (runs or set(state["threads"]) - {ALERTS} or outside or state["inbox"]):
            return 0
        errors = []
        for key, run in runs.items():
            if key not in state["threads"]:
                attempt(errors, thread_of, cfg, key, run)
        state = read()
        over = {key for key in state["threads"] if key not in runs and not is_loose(key)}
        sources = [(e["id"], key, key == ALERTS) for key, e in state["threads"].items()]
        if runs or outside:
            sources.append((cfg["channel"], None, True))
        for run in runs.values():  # first: what is read next can be their answer
            attempt(errors, resend, cfg, run)
        unread = set()
        for tid, key, channel in sources:
            before = len(errors)
            attempt(errors, read_source, cfg, tid, key, channel, key in over)
            if len(errors) > before:
                unread.add(tid)
        settle(cfg, over, errors)
        state = read()
        for key, e in state["threads"].items():
            if e["id"] in unread:
                continue  # something of the owner's can be in it
            if is_loose(key):
                attempt(errors, close_loose, cfg, key)
            elif key in over and not any(x["where"] == e["id"] for x in state["inbox"]):
                attempt(errors, close_over, cfg, key, e["id"])
        report(cfg, errors)
    return 0


# --- the setup --------------------------------------------------------------------------------

def check(env=None):
    """Print what works and what is missing, by name; 0 when all is well."""
    env = orch.read_env() if env is None else env
    names = ("ORCH_DISCORD_TOKEN", "ORCH_DISCORD_USER", "ORCH_DISCORD_CHANNEL")
    missing = [n for n in names if not env.get(n)]
    if missing:
        print("missing in ~/.config/orch/.env: " + ", ".join(missing), file=sys.stderr)
        return 1
    cfg, problems = settings(env), []
    try:
        app = call(cfg, "GET", "/applications/@me")
    except DiscordError as e:
        print(("ORCH_DISCORD_TOKEN is not accepted by Discord: " if e.code == 401 else "")
              + str(e), file=sys.stderr)
        return 1
    if not (app.get("flags") or 0) & INTENTS:
        problems.append("the Message Content intent is off: turn it on in the Developer Portal "
                        "(Bot, Privileged Gateway Intents)")
    try:
        channel = call(cfg, "GET", f"/channels/{cfg['channel']}")
        if channel.get("type") not in (0, 5):
            problems.append("ORCH_DISCORD_CHANNEL is not a text channel")
        else:
            print(f"channel #{channel.get('name')} found")
            problems += lacking(cfg, channel)
    except DiscordError as e:
        problems.append(f"ORCH_DISCORD_CHANNEL: the bot can't open that channel ({e})")
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def lacking(cfg, channel):
    """The permissions that the bot misses in the channel."""
    guilds = call(cfg, "GET", "/users/@me/guilds") or []
    guild = next((g for g in guilds if g["id"] == channel.get("guild_id")), None)
    if not guild:
        return ["the bot is not a member of the channel's server: add it with the invite link"]
    have = int(guild.get("permissions") or 0)
    if have & ADMINISTRATOR:
        return []
    # The channel's own settings win: those for everyone, then for the bot's roles, then for it.
    me = call(cfg, "GET", "/users/@me")["id"]
    roles = call(cfg, "GET", f"/guilds/{guild['id']}/members/{me}").get("roles") or []
    rules = channel.get("permission_overwrites") or []
    for who in ([guild["id"]], roles, [me]):
        mine = [rule for rule in rules if rule["id"] in who]
        for rule in mine:
            have &= ~int(rule.get("deny") or 0)
        for rule in mine:
            have |= int(rule.get("allow") or 0)
    missing = [name for name, bit in PERMISSIONS.items() if not have & bit]
    return ["the bot lacks the permissions: " + ", ".join(missing)] if missing else []


def main(args):
    if args.action == "check":
        return check()
    cfg = settings()
    if not cfg:
        return 0
    cfg["machine"] = orch.machine_name()  # not in notify: that may ask Tailscale
    if args.action == "poll":
        try:
            return poll(cfg)
        except DiscordError as e:
            failed(cfg, e)
            return 0
    event = json.loads(args.event)
    try:
        send(cfg, event)
    except DiscordError as e:
        failed(cfg, e, event.get("pane"))
    return 0
