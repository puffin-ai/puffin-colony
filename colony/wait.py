"""colony wait and colony say: the lines a session waits for, and a lead's line for another lead.

A line is one line of an issue comment, `for <name>: <one sentence> (from <name>)`. A line is addressed to a session
when it starts with `for <name>:`, or contains `@<login>` for the session's person, or `@all` (see `taken`): a
person's line reaches their lead, and a builder takes only lines its lead signed. A builder's wait ends on the
first line for it. The lead's wait gathers its lines and ends every `lead_digest_minutes`, or at once on a line that
can't wait. The lead also takes, marked `redirected:`, each line for one of its own helpers that it didn't sign,
so a person or another agent writing to a helper directly is never lost (see `taken`). Leads talk to each other as
`<person>-lead` on one issue per repo, `Colony: coordination`. Every 15
seconds the wait asks `gh api` for the repo's issue comments changed since its last read, sending the last ETag, so
a quiet poll costs nothing against the rate limit. Its state lives in ~/.colony/<project>/<session>.json. A helper's
new session reads from when it opened, and a lead from its last read, or the last hour (read_from). A helper's first wait
also looks further back for the newest start line its lead signed for it that it hasn't answered (catch_up), so a
helper that joins late still gets its card. Lines are posted through transport.send. Every line goes out by `colony post` on a card, or `colony say` lead to lead. When colony.cycle imports and the card board is on, the lead's wait also
gathers its cycle.stale_lines.

Hack mode puts every line on one board issue, `[messages] board`, after a `[<Name>'s Claude]` prefix (transport.send).
There a person is their GitHub login, the leads are peers named `<login>-lead`, and each signs its lines with that
name, so a builder takes lines from its own person's lead alone.

The unread cache, for the prompt hook: the state file's `unread` lists, as `{card, author, body, url}`, each line
addressed to this session that the wait gathered and hasn't printed. The hook prints them and empties the list; the
wait then drops those lines (`listed` names the ones it put there), so the session never reads a line twice.
`polled_at` is the time of the wait's last poll, which tells the hook a wait is running.

Follow mode (`colony wait --follow`) keeps the wait running: it prints each line as it is due, flushed at once, and
goes on polling, so a session watches its output as a stream and never restarts the wait. A session keeps one wait:
a new wait for the same session stops the older one by its exact process id (waits.replace), and every wait on the
computer is listed in ~/.colony/<project>/waits/, which `colony waits` reads.

A start line can ask for an acknowledgement, in the sender's hidden note (transport.sender_note). Printing the line
is not taking it: a following wait prints into a stream the session may never read, and a session may end its turn
before it reads a line. So the helper's wait only notes the start as shown (acknowledge, in <session>-shown.json), and
the acknowledgement, an `eyes` reaction on the comment, which wakes no one, goes once the session acts: its `colony
ack`, or its `colony take` or `colony board set` on that card (session_acted). The lead's wait sends a start again,
with a warning, when none comes, and raises it until it does (messages.start_check). The lead's wait also raises a line signed with its own name that
another session posted (an impostor line), by the claim in the sender's note.

The lead's heartbeat: the lead's wait writes ~/.colony/<project>/lead.heartbeat at each poll, every 15 seconds, holding
its session name, account, token and time. A heartbeat under HEARTBEAT_FRESH old means a lead is alive, so a session
the person opens beside it claims another lead name (`colony`). The heartbeat is also the lock: `beat` writes it only when it is
missing, stale, or holds the writer's own token, under a file lock, so two sessions never both hold the lead. A lead's
token is $COLONY_LEAD_TOKEN, which `colony` and `colony claim` print when they claim a lead.
"""
from __future__ import annotations

import argparse
import functools
import glob
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import uuid
import hashlib
import math
import random
import signal
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from colony import cli, portable

INTERVAL = 15
SHARED_POLL = True  # every wait on a computer reads one shared copy of the board, fetched at most every INTERVAL
SHARED_KEPT = 500  # the newest comments the shared copy keeps
RATE_LIMIT_WAIT = 600  # the longest a wait sleeps for GitHub's rate limit before it reads again
LOOKBACK = timedelta(hours=1)
OPEN_MARGIN = 60  # a new session reads from this many seconds before it opened, for its clock and GitHub's
PAGE = 100
CATCH_UP_PAGES = 10  # a helper's first wait looks this many pages back, newest first, for its lead's start line
GIVE_UP = 40  # failed polls in a row, about 10 minutes, before the wait ends with the error
KEEP_SEEN = 500
DIGEST_MINUTES = 10
MAX_LINE = 300
COORDINATION = f"{cli.NAME.capitalize()}: coordination"
MARKUP = re.compile(r"^[\s>*_`-]+|[\s*_`]+$")
LINE = re.compile(r"for\s+([\w.-]+)\s*:\s*(\S.*)", re.I)
SIGNED = re.compile(r"\(from\s+([\w.-]+)\)\W*$", re.I)
CANT_WAIT = re.compile(r"(urgent|blocked|question|need)\s*:", re.I)  # need: asks another lead (share.need)
DONE = re.compile(r"done\b", re.I)
# what a helper's done line says when its card couldn't be read from GitHub, so no UI card check ran on it (post)
UI_UNCHECKED = " (the UI card check didn't run: GitHub didn't answer for the card)"
START = re.compile(r"start\b", re.I)  # a lead's line that hands a helper its card
# the line `colony plan move` sends each helper of a moved group: its new lead (follow_move_line)
MOVED = re.compile(r"(?:urgent:\s*)?moved: your lead is now ([\w.-]+)", re.I)
JOINED = re.compile(r"joined\s*:", re.I)  # a helper's first line, from `colony join`, which the lead's wait wakes on
PREFIX = re.compile(r"^\[[^\[\]\n]{1,80}'s [^\[\]\n]{1,40}\]\s*")  # a board post's `[<Name>'s <agent>]`
MENTION = re.compile(r"(?<![\w@./+-])@([A-Za-z0-9][A-Za-z0-9-]*)")  # @<login>, never the middle of an email
LEADING_MENTIONS = re.compile(r"^(?:@[A-Za-z0-9][A-Za-z0-9-]*[\s,:]*)+")
ALL = "all"  # @all reaches every lead, and every builder whose lead signed it
CARRIED = "carried: "  # before a line a board move copied into its closing note, which every wait read already
REDIRECTED = "redirected: "  # before a line for one of the lead's helpers that the lead didn't sign
WITHDRAWN = "withdrawn: "  # before a line its sender took back (withdraw), which no wait takes
AGENT = "Claude"  # the agent in the post prefix, [<Name>'s Claude]
ATTACHED = f"{cli.NAME}-attachment"  # the markers around a comment's attached file (transport.attachment)
ATTACHMENT = re.compile(rf"<!--\s*{ATTACHED}\s*-->")  # where a comment's attachment starts: no line comes after it
NOTE = f"{cli.NAME}-sent"  # the sender's hidden note after a comment's lines (transport.sender_note)
NOTE_TEXT = re.compile(rf"<!--\s*{NOTE}\s+(\{{.*?\}})\s*-->", re.S)
ORPHANED = ("{name} wait for {me} stopped: its Claude Code session, process {pid}, no longer runs, so its status "
            "is left to go stale")
REPLACED = "{name} wait: a newer {name} wait for {me} runs, so this one stopped: start no other"
KEEP_STARTED = 100  # the start lines a helper's wait remembers it printed, so a start sent again shows once
CLOCK = SimpleNamespace(now=time.monotonic, sleep=time.sleep)  # the time a wait reads and sleeps on; tests pass a fake


LEAD_ENV = f"{cli.NAME.upper()}_LEAD"  # the lead's name a lead and its helpers carry, such as ana-engine-lead
HEARTBEAT_FRESH = 120  # a lead's heartbeat under 2 minutes old is alive; older, any session may take the lead
BEAT_EVERY = HEARTBEAT_FRESH / 4  # how often a lead's wait refreshes its heartbeat on its own thread (Pacer)
CLAUDE_PID_ENV = "CLAUDE_PID"  # Claude Code gives each command its session's process id
TOKEN_ENV = f"{cli.NAME.upper()}_LEAD_TOKEN"  # which claim a lead's session holds, so its wait refreshes its own beat
SILENT_AFTER = 5 * 60  # a helper opened with open or join posts its status comment within this long
STAMP = "%Y-%m-%dT%H:%M:%SZ"  # GitHub's updated_at, which a helper's opening time is compared with


class GhError(cli.ColonyError):
    """GitHub answered with an error, or gh failed."""


@dataclass(frozen=True)
class Session:
    """Who waits: its name, the names it takes lines for and signs with, and for the lead, the people's logins, the
    cards the batch waits on, and its own person's logins, which an @<login> line names. The lead answers to `lead`
    on cards, and to `<person>-lead` on the coordination issue; in hack mode to `<person>-lead` alone. A builder takes
    lines signed by one of `leads`. The lead's `helpers` are the helpers it takes redirected lines for, and `others`
    the helpers whose status names another lead, whose `for lead:` lines it leaves to that lead."""

    name: str
    names: frozenset[str]
    people: frozenset[str] = frozenset()
    waiting: frozenset[str] = frozenset()
    logins: frozenset[str] = frozenset()
    leads: frozenset[str] = frozenset({cli.LEAD})
    helpers: frozenset[str] = frozenset()
    others: frozenset[str] = frozenset()
    done_waits: bool = False  # hack mode: a helper's done line waits for the digest, since no batch waits on it


OWNER = "repo.json"  # in each state folder: the repo that owns it, {"repo": "<owner>/<name>"}
FOLDERS: dict[str, str] = {}  # a project name -> its state folder's name on this computer, which claim_folder sets


NAMED_REPO = re.compile(r"(?:github\.com/|\brepos/)(?!(?:orgs|users|enterprises|settings|apps|repos)/)"
                        r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")  # a repo a state file names, never a board's owner


def names_other_repo(folder: Path, repo: str) -> bool:
    """Whether the state files in `folder` name another GitHub repo at least as often as `repo`, by the links and API
    paths in the lines they kept: an older folder that records no owner may hold another repo's state. A repo's own
    lines also name the repos its cards work in, so one mention of another repo alone doesn't make the folder theirs."""
    named: dict[str, int] = {}
    for path in folder.glob("*.json"):
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        for found in NAMED_REPO.findall(text):
            named[found.lower()] = named.get(found.lower(), 0) + 1
    own = named.pop(repo.lower(), 0)
    return any(count >= own for count in named.values())


def claim_folder(project: str, repo: str) -> str:
    """The name of this repo's state folder in ~/.colony, remembered for state_folder. Two repos can share a
    `[project] name`, such as two trials that took the same default or a fork and its upstream, so each folder records
    the repo that owns it in OWNER. The first repo of a name keeps the plain name. An older folder that records no
    owner is claimed only when its files name this repo more often than any other (names_other_repo), so its state keeps
    working for its own repo; otherwise, and for another repo of that name, the repo gets `<name>@<owner>-<repo>`. The
    first claim says on stderr, in one line, which folder it took and why."""
    top = Path.home() / f".{cli.NAME}"
    owner = read_json(top / project / OWNER, None)
    if isinstance(owner, dict):
        own, why = owner.get("repo") == repo, f"~/.{cli.NAME}/{project} belongs to {owner.get('repo')}"
    else:
        own = not names_other_repo(top / project, repo)
        why = f"~/.{cli.NAME}/{project} holds another repo's state" if not own else \
            "its own older state is there" if (top / project).is_dir() else f"the first repo named {project} here"
    folder = project if own else f"{project}@{re.sub(r'[^A-Za-z0-9_.-]', '-', repo)}"
    if read_json(top / folder / OWNER, None) != {"repo": repo}:
        write_json(top / folder / OWNER, {"repo": repo})
        print(f"{cli.NAME}: {repo} keeps its state in ~/.{cli.NAME}/{folder}: {why}.", file=sys.stderr)
    FOLDERS[project] = folder
    return folder


def state_folder(project: str) -> Path:
    """The project's state folder on this computer: the one claim_folder chose for this repo, else the plain name."""
    return Path.home() / f".{cli.NAME}" / FOLDERS.get(project, project)


def state_path(project: str, name: str) -> Path:
    """Where a wait keeps a file, such as a session's read time, its ETag and the lines it gathered or printed."""
    return state_folder(project) / f"{name}.json"


def read_json(path: Path, default):
    """A JSON file's value, or `default` when it is missing or unreadable. On Windows a read refused for access, as
    while write_json replaces the file, tries again for about a second: taken as `default`, a check run's state
    being replaced read as no run at all, so the same check on the same code started again instead of joining it."""
    for attempt in range(REPLACE_TRIES):
        try:
            return json.loads(Path(path).read_text())
        except PermissionError:
            if not portable.WINDOWS or attempt == REPLACE_TRIES - 1:
                return default
            time.sleep(0.01 * (attempt + 1))
        except (OSError, ValueError):
            return default


REPLACE_TRIES = 20  # Windows refuses a replace or a read while another process replaces the file (WinError 5)
LEFTOVER_AGE = 60.0  # seconds after which a temp file no write is still using is a failed write's leftover


def write_json(path: Path, value) -> None:
    """Write a value as JSON, making its folder first. The file is replaced whole, so a reader such as the prompt
    hook never sees half of it. Each write has its own temp file, so two waits that write one file at once never
    share one. On Windows a replace refused for access, as while another wait replaces the same file, tries again
    for about a second. The temp file goes on every path, and so do the ones failed writes left over a minute ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    clear_leftovers(path)
    part = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        part.write_text(json.dumps(value), newline="\n")
        for attempt in range(REPLACE_TRIES):
            try:
                os.replace(part, path)
                return
            except PermissionError:
                if attempt == REPLACE_TRIES - 1:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        part.unlink(missing_ok=True)


def remove_json(path: Path) -> bool:
    """Delete a JSON file write_json wrote, if it is there, and say whether it is gone. On Windows a delete refused
    for access, as while read_json in another thread or process has the file open (WinError 32), tries again for
    about a second, then leaves the file for a later look. Raised, a lock holder's note that a waiter was reading
    stopped a batch as it let go of its slot, as a taste test saw now and then on Windows (capacity.hold)."""
    for attempt in range(REPLACE_TRIES):
        try:
            Path(path).unlink(missing_ok=True)
            return True
        except PermissionError:
            if not portable.WINDOWS or attempt == REPLACE_TRIES - 1:
                return False
            time.sleep(0.01 * (attempt + 1))
    return False


def clear_leftovers(path: Path) -> None:
    """Remove the temp files of `path` that failed writes left, over LEFTOVER_AGE seconds old; a newer one is a write
    still under way."""
    now = time.time()
    for old in path.parent.glob(f".{glob.escape(path.name)}.*"):
        try:
            if now - old.stat().st_mtime > LEFTOVER_AGE:
                old.unlink()
        except OSError:
            pass  # another wait removed it, or still holds it: the next write tries again


NOTES_FAILING: set[str] = set()  # the notes whose last write failed, each said once until a write succeeds


def note_json(path: Path, value) -> bool:
    """Write a note a later run only reads to save a call, such as when the coordination issue was last checked: a
    failed write prints one line, once until a write of it succeeds, and the caller carries on, so it never costs a
    status. Returns whether it wrote."""
    try:
        write_json(path, value)
    except OSError as e:
        if str(path) not in NOTES_FAILING:
            print(f"{cli.NAME}: {path.name} was not written, so it is read again next time: {e}", file=sys.stderr)
        NOTES_FAILING.add(str(path))
        return False
    NOTES_FAILING.discard(str(path))
    return True


class LeadTaken(cli.ColonyError):
    """Another session holds the lead: its heartbeat is fresh and carries another token."""


def heartbeat_path(project: str, name: str = "") -> Path:
    """A lead's heartbeat on this computer: ~/.colony/<project>/<lead name>.heartbeat for a named lead
    ($COLONY_LEAD), and lead.heartbeat for a lead from before lead names."""
    return state_path(project, name or cli.LEAD).with_suffix(".heartbeat")


def read_heartbeat(project: str, name: str = "") -> dict | None:
    """A lead's heartbeat, as {session, account, token, at}, or None when it is missing or unreadable."""
    beat = read_json(heartbeat_path(project, name), None)
    if not isinstance(beat, dict) or not isinstance(beat.get("at"), (int, float)):
        return None
    return beat


def fresh(beat: dict | None, now: float | None = None) -> bool:
    """Whether a heartbeat shows a live lead: it is under HEARTBEAT_FRESH seconds old, and its session hasn't ended."""
    return beat is not None and (time.time() if now is None else now) - beat["at"] < HEARTBEAT_FRESH \
        and not ended(beat)


def session_pid() -> int | None:
    """The process id of the Claude Code session this command runs in, from $CLAUDE_PID, or None outside one."""
    value = os.environ.get(CLAUDE_PID_ENV, "")
    return int(value) if value.isdigit() and int(value) > 0 else None


def ended(beat: dict | None) -> bool:
    """Whether a heartbeat's Claude Code session has ended: the heartbeat names the session's process, and that
    process no longer runs. A heartbeat without one, such as a wait run from a plain terminal, hasn't ended."""
    pid = (beat or {}).get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    from colony import waits

    return not waits.alive(pid)


def new_token() -> str:
    """A fresh lead token, for one claim."""
    return uuid.uuid4().hex[:12]


@contextmanager
def heartbeat_lock(project: str, name: str = ""):
    """Hold the heartbeat's file lock, so a read, check and write of the heartbeat is one step."""
    path = heartbeat_path(project, name).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle, portable.lock(handle):
        yield


def beat(project: str, session: str, account: str, token: str, now: float | None = None, named: bool = False) -> dict:
    """Write a lead's heartbeat and return it: claim it when it is missing or stale, refresh it when it holds
    `token`. Raise LeadTaken when another token's heartbeat is fresh. A `named` lead ($COLONY_LEAD) keeps its own
    heartbeat, <session>.heartbeat, so several leads live side by side; a lead from before names keeps lead.heartbeat."""
    now = time.time() if now is None else now
    name = session if named else ""
    with heartbeat_lock(project, name):
        held = read_heartbeat(project, name)
        if fresh(held, now) and held.get("token", "") != token:
            raise LeadTaken(f"{held.get('session', 'a lead')} on account {held.get('account', 'unknown')} holds the "
                            f"lead: its heartbeat is {int(now - held['at'])} s old")
        since = held.get("since") if held and held.get("token", "") == token and \
            isinstance(held.get("since"), (int, float)) else now  # when this claim began, for impostor lines
        mine = {"session": session, "account": account, "token": token, "at": now, "since": since}
        if pid := session_pid():
            mine["pid"] = pid  # so a session that ends counts as gone at once (ended), not 2 minutes later
        write_json(heartbeat_path(project, name), mine)
    return mine


def claim_of(token: str) -> str:
    """A lead claim's public mark: a short hash of its token, which a line's sender note carries. The token itself
    never leaves the computer."""
    return hashlib.sha256(token.encode()).hexdigest()[:12] if token else ""


def strip_extras(body: str) -> str:
    """A comment's lines alone, without its attached file and its sender's note, which no wait reads as a line.
    Everything from the attachment's start marker on is cut, so nothing an attached file holds can end the attachment
    early and pass for a line."""
    body = body or ""
    start = ATTACHMENT.search(body)
    return NOTE_TEXT.sub("", body[:start.start()] if start else body)


def note_of(body: str) -> dict:
    """The sender's note a comment carries, as {from, session, computer, claim, ack, resent, on}, or {} when it has
    none or a broken one. The note counts only as the comment's very end, where transport.sender_note puts it, so a
    note inside an attached file or among the lines is never read. On a public repo anyone can write one, so a reader
    uses it only to warn, to acknowledge, or to skip the comment's own lines (elsewhere)."""
    body = body or ""
    found = None
    for found in NOTE_TEXT.finditer(body):
        pass
    if found is None or body[found.end():].strip():
        return {}
    try:
        data = json.loads(found[1])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def without_note(body: str) -> str:
    """A comment without its sender's note at its end: its lines and its attachment."""
    found = None
    for found in NOTE_TEXT.finditer(body or ""):
        pass
    return body[:found.start()].rstrip() if found is not None and not body[found.end():].strip() else body


def attached_hint(repo: str, comment: dict) -> str:
    """What the wait adds to a line whose comment carries an attached file: the command that reads it."""
    return f" [attached file: gh api repos/{repo}/issues/comments/{comment['id']} --jq .body]"


def keep_beat(heartbeat) -> None:
    """Run the lead's heartbeat: a LeadTaken goes up and ends the wait, and a failed write goes to stderr."""
    try:
        heartbeat()
    except (OSError, ValueError) as e:
        print(f"{cli.NAME} wait: the heartbeat was not written: {e}", file=sys.stderr)


class Pacer:
    """A lead's heartbeat that also runs every BEAT_EVERY seconds on its own thread, until `stop`. The loop beats only
    between polls, and a poll or an outbox post can wait on GitHub's budget or rate limit far past HEARTBEAT_FRESH:
    the live lead then read as gone, to `colony` and to self-improve's `no lead alive` (#552). A LeadTaken the thread
    meets ends its beats and goes up at the loop's next call, so the wait still ends on it."""

    def __init__(self, heartbeat, every: float = BEAT_EVERY):
        self.heartbeat, self.every, self.taken = heartbeat, every, None
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name="colony-heartbeat", daemon=True)
        self.thread.start()

    def __call__(self) -> None:
        if self.taken is not None:
            raise self.taken
        self.heartbeat()

    def run(self) -> None:
        while not self.stopped.wait(self.every):
            try:
                self.heartbeat()
            except LeadTaken as e:
                self.taken = e
                return
            except (OSError, ValueError) as e:
                print(f"{cli.NAME} wait: the heartbeat was not written: {e}", file=sys.stderr)

    def stop(self) -> None:
        self.stopped.set()
        self.thread.join(self.every + 5)


def mentions(text: str) -> set[str]:
    """The lowercased logins a text mentions as `@<login>`, `all` among them for @all."""
    return {login.lower().rstrip("-") for login in MENTION.findall(text)}


def taken(body: str, me: Session, card: str, author: str = "") -> list[tuple[str, bool]]:
    """The lines of one comment on issue `card` that `me` takes, without their markdown, each with whether it can't
    wait for the lead's digest. A board post's `[<Name>'s <agent>]` prefix stays on the line, and is skipped to read it.

    A line is addressed to `me` when it starts with `for <name>:` for one of its names, or, for the lead, contains
    `@<login>` for its person or `@all`, and for a builder `@all`. A builder takes a line addressed to it that one
    of its leads signed. The lead takes every line addressed to it that it didn't sign, and can't wait on one whose
    sentence starts `urgent:`, `blocked:`, `question:` or `joined:`, on a person's line, or on a `done` for a card
    the batch waits on, or for any card while no batch runs (`me.waiting` is empty). A person's line is unsigned, or
    signed with a login [people] logins lists: agents post through their person's own gh login, so the signature,
    not the comment's author, tells them apart.

    The lead also takes a line for one of its `helpers` that it didn't sign, as `redirected: <line>`, by the same
    rules for when it can't wait: a person or another session writing to a helper directly reaches the lead too. A
    line signed `lead`, as a lead's card lines are, counts as the lead's own.

    A helper's `for lead:` line belongs to that helper's own lead: a lead takes it when the helper is one of its
    `helpers`, even when the lead answers to its name alone, and never when the helper is one of its `others`.

    A builder also takes a line for it from its own person, whose `logins` it knows: one in a comment one of them
    wrote (`author`), unsigned or signed with one of those logins. A line for its name that another person or another
    lead wrote is never its own: another lead's goes back to that lead (strays).
    """
    lines = []
    for raw in strip_extras(body).splitlines():
        line = MARKUP.sub("", raw)
        text = MARKUP.sub("", PREFIX.sub("", line))
        if text.startswith(CARRIED):
            continue  # a copy a board move carried over: its first posting woke whoever it was for
        if text.startswith(WITHDRAWN):
            continue  # its sender took it back
        found = LINE.match(text)
        signed = SIGNED.search(text)
        sender = signed[1].lower() if signed else ""
        to = found[1].lower() if found else ""
        redirected = False
        if to == cli.LEAD and me.name == cli.LEAD and sender in me.others:
            continue  # another lead's helper: the line is for that lead
        if found and (to in me.names or (to == cli.LEAD and me.name == cli.LEAD and sender in me.helpers)):
            sentence = found[2]
        elif not found and mentions(text) & (me.logins | {ALL} if me.name == cli.LEAD else {ALL}):
            # A line `for <name>:` is that session's: a mention in it, such as "tell @ana on the board" in a builder's
            # task, is talk about a person, and wakes no lead.
            sentence = LEADING_MENTIONS.sub("", text)
        elif me.name == cli.LEAD and found and found[1].lower() in me.helpers:
            sentence, redirected = found[2], True
        else:
            continue
        if me.name != cli.LEAD:
            # The comment's author must be the person too: anyone can type a signature, and agents sign with names.
            own_person = bool(found) and author in me.logins and (not sender or sender in me.logins)
            # The lead whose plan moved a task group to another lead, often an orchestrator, tells the group's helpers
            # so (`colony plan move`): a team login's comment signed by a lead.
            moved = cli.lead_named(sender) and author in me.people and MOVED.match(sentence) is not None
            if sender in me.leads or own_person or moved:
                lines.append((line, True))
        elif sender not in me.names and not (redirected and sender == cli.LEAD):
            done = DONE.match(sentence) is not None and (card in me.waiting or not me.waiting) and not redirected \
                and not me.done_waits
            cant_wait = bool(CANT_WAIT.match(sentence) or JOINED.match(sentence)) or not sender or \
                sender in me.people or done
            lines.append((REDIRECTED + line if redirected else line, cant_wait))
    return lines


MAX_REDIRECTS = 20  # the redirects a helper's wait keeps waiting to send at once
KEEP_REDIRECTED = 200  # the redirected lines a wait remembers, so a line sent again is redirected once
# A helper's redirect_text, as the lead that sent the skipped line reads it: the helper, and the card
REDIRECT = re.compile(r"(?:urgent:\s*)?redirected:\s*([\w.-]+) is [\w.-]+'s helper, not yours, so it skipped your "
                      r"line in comment \d+ on #(\d+)", re.I)


def strays(body: str, me: Session) -> list[tuple[str, str]]:
    """The named leads other than its own that signed a line of one comment addressed to builder `me`, each with its
    line: leads whose own helper of the same name, likely on another computer, should have had it. The caller reads
    only comments the team's own logins wrote."""
    if me.name == cli.LEAD:
        return []
    found = []
    for raw in strip_extras(body).splitlines():
        text = MARKUP.sub("", PREFIX.sub("", MARKUP.sub("", raw)))
        line, signed = LINE.match(text), SIGNED.search(text)
        sender = signed[1].lower() if signed else ""
        if line and line[1].lower() in me.names and cli.lead_named(sender) and sender != cli.LEAD \
                and sender not in me.leads:
            found.append((sender, text))
    return list(dict.fromkeys(found))


def redirected_once(state: dict, key: str) -> bool:
    """Whether a redirected line is new: a line sent again in a new comment, such as an unacted start that the lead's
    wait sent again, is the same line, and is redirected only the first time (state["redirected"])."""
    done = state.setdefault("redirected", [])
    if key in done:
        return False
    done.append(key)
    del done[:-KEEP_REDIRECTED]
    return True


def redirect_text(me: str, own_lead: str, card: str, comment: int) -> str:
    """The sentence a builder sends another lead whose line for its name reached it: who it is, and which comment it
    skipped, never that comment's text, which the lead can read itself."""
    return (f"urgent: redirected: {me} is {own_lead}'s helper, not yours, so it skipped your line in comment {comment} "
            f"on #{card}; give yours another name and send it again")


def send_redirects(config: dict, me: str, own_lead: str, state: dict) -> None:
    """Send each line state["redirects"] holds back to the lead that signed it, on the card it came on, and keep the
    ones that failed for the next poll. It never raises: a failure goes to stderr."""
    from colony import transport

    kept = []
    for entry in state.get("redirects") or []:
        to, card, comment = entry
        try:
            line = compose(to, redirect_text(me, own_lead, card, comment), me)
            transport.send(config, to, line, int(card) if str(card).isdigit() else None)
        except (cli.ColonyError, OSError, ValueError, KeyError) as e:
            print(f"{cli.NAME} wait: {to}'s line for {me} was not sent back yet: {e}", file=sys.stderr)
            kept.append(entry)
    state["redirects"] = kept


def learn_helpers(state: dict, comments: list, people: frozenset[str] = frozenset()) -> None:
    """Remember, in state["helpers"], each helper's lead from the status comments among these comments: a helper
    belongs to the lead its $COLONY_LEAD names, which its status carries (presence.py). state["heard"] keeps when each
    helper's status last changed, which silent_check reads.

    A status `colony stop` cleared (presence.cleared) forgets its helper: the session ended, so a later session of
    that name, which another lead may open, belongs to whichever lead its own status names, and until it posts one,
    to no lead here. It forgets the helper only when the cleared comment is the one its lead was learned from
    (state["helper_status"]): a stopped session's status cleared late, after a live session of that name posted its
    own status in another comment, leaves the live one be."""
    from colony import presence

    known, heard = state.setdefault("helpers", {}), state.setdefault("heard", {})
    waiting, sources = state.setdefault("waiting", {}), state.setdefault("helper_status", {})
    for comment in comments:
        if not presence.by_team(comment, people):
            continue  # on a public repo anyone can comment: a status counts from the team's own logins alone
        if name := presence.cleared(comment.get("body") or ""):
            if name in sources and sources[name] == comment.get("id"):
                known.pop(name, None)
                waiting.pop(name, None)
                sources.pop(name, None)
            continue
        status = presence.parse(comment.get("body") or "")
        if status and status.kind == "helper" and status.lead:
            known[status.name.lower()] = status.lead.lower()
            sources[status.name.lower()] = comment.get("id")
            waiting[status.name.lower()] = [status.lead.lower(), status.waiting, status.waiting_since, status.computer]
            heard[status.name.lower()] = max(heard.get(status.name.lower(), ""), comment.get("updated_at") or "")
            from colony import watch

            watch.remember(state, status)  # the team watch's view of the helper: its intent, reports and agents


def with_helpers(me: Session, state: dict) -> Session:
    """The lead with its helpers: those on this computer it started with, and each helper whose status names it,
    less each helper whose status names another lead."""
    known = state.get("helpers") or {}
    mine = {name for name, lead in known.items() if lead in me.names}
    theirs = {name for name, lead in known.items() if lead not in me.names}
    return replace(me, helpers=frozenset((me.helpers - theirs) | mine), others=frozenset(theirs))


def local_helpers(project: str) -> frozenset[str]:
    """The sessions other than a lead that ran a wait on this computer, by their state files: the helpers of a lead
    from before lead names, whose helpers post no status."""
    folder = state_path(project, cli.LEAD).parent
    found = set()
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        name = path.stem
        if cli.lead_named(name) or not cli.SESSION_NAME.fullmatch(name):
            continue
        state = read_json(path, None)
        if isinstance(state, dict) and "pending" in state and "since" in state:
            found.add(name)
    return frozenset(found)


class RateLimited(GhError):
    """GitHub's rate limit: the seconds until it resets, by its own headers."""

    def __init__(self, message: str, seconds: float):
        super().__init__(message)
        self.seconds = seconds


def gh_get(path: str, etag: str | None) -> tuple[int, str | None, list]:
    """GET a REST path through `gh api -i` with the last ETag: the status, the newest ETag, and a 200's JSON."""
    headers = ["-H", f"If-None-Match: {etag}"] if etag else []
    if GH_SHARED:
        _, stamp = gh_gate(GITHUB["max_wait"])  # this computer's share of the login's budget, and a rate limit (gh)
    run = subprocess.run(["gh", "api", "-i", *headers, path], capture_output=True, text=True, timeout=60)
    head, _, body = run.stdout.replace("\r\n", "\n").partition("\n\n")
    first = head.split(maxsplit=2)
    status = int(first[1]) if len(first) > 1 and first[1].isdigit() else 0
    headers = {}
    for header in head.splitlines()[1:]:
        key, _, value = header.partition(":")
        headers[key.strip().lower()] = value.strip()
        if key.strip().lower() == "etag":
            etag = value.strip()
    if GH_SHARED:
        limited = status in (403, 429) and bool(headers.get("retry-after")
                                                or headers.get("x-ratelimit-remaining") == "0")
        log_call(("api", path), {200: "ok", 304: "304"}.get(status, "rate-limited" if limited else "failed"), stamp)
        if status == 304:
            gh_free(stamp)  # GitHub doesn't count it, so neither does this computer's share
    if status in (403, 429) and (headers.get("retry-after") or headers.get("x-ratelimit-remaining") == "0"):
        reset = headers.get("x-ratelimit-reset", "")
        seconds = float(headers["retry-after"]) if headers.get("retry-after", "").isdigit() else \
            max(1.0, float(reset) - time.time()) if reset.isdigit() else 60.0
        if GH_SHARED:
            gh_limited(seconds)
        raise RateLimited(f"GitHub's rate limit: reading again in {int(seconds)} s", seconds)
    if status not in (200, 304):
        hint = " (run: gh auth login)" if status == 401 else ""
        raise GhError(f"GitHub answered {status or 'nothing'}{hint}: {run.stderr.strip()[:200]}")
    return status, etag, json.loads(body) if status == 200 else []


# GitHub's limits: every session on one computer shares one login's budget. gh and gh_get go through one gate, which
# counts this computer's calls against [github] calls_per_minute, waits out a rate limit any session met, and keeps
# one copy of each read for [github] read_ttl seconds, so 15 sessions asking the same thing make one call. See
# docs/configuration.md#github.
GH_SHARED_ENV = f"{cli.NAME.upper()}_GH_SHARED"  # 0 turns the gate off, as the test suite does for its children
GH_SHARED = os.environ.get(GH_SHARED_ENV) != "0"  # the gate, the read cache and the rate-limit note are this computer's
GITHUB_DEFAULTS = {"calls_per_minute": 60, "read_ttl": 60, "max_wait": 60}
GITHUB = dict(GITHUB_DEFAULTS)  # this run's [github] settings (github_settings)
GH_CLOCK = SimpleNamespace(now=time.time, sleep=time.sleep)  # what the gate reads and waits on; tests pass a fake
BACKOFF = 5.0  # the first wait after a rate limit with no reset time, doubled at each limit in a row
BACKOFF_MAX = 300.0
GH_RATE = re.compile(r"rate limit|secondary rate|abuse detection|HTTP 429", re.I)  # gh's words for either limit
GH_DOWN = re.compile(r"(?:HTTP|status code:) 50[234]\b|Bad Gateway|Service Unavailable|Gateway Timeout",
                     re.I)  # GitHub's own failure, which passes: only a call that is safe to repeat retries it
GH_READS = {"issue": {"view", "list", "status"}, "pr": {"view", "list", "checks", "status", "diff"},
            "project": {"view", "list", "item-list", "field-list"}, "run": {"view", "list"},
            "repo": {"view"}, "label": {"list"}, "release": {"view", "list"}}
GH_FIELDS = {"-f", "--raw-field", "-F", "--field", "--input"}
GH_PLACEHOLDER = re.compile(r"\{(owner|repo|branch)\}")  # what gh api fills in from the folder's repo


def github_settings(config: dict) -> dict:
    """The [github] table over its defaults, each a whole number above 0, except read_ttl, which 0 turns off. Sets
    this run's GITHUB."""
    table = config.get("github", {})
    if not isinstance(table, dict):
        raise cli.ColonyError("[github] is a table, such as calls_per_minute = 60")
    found = dict(GITHUB_DEFAULTS)
    for key, value in table.items():
        if key not in GITHUB_DEFAULTS:
            raise cli.ColonyError(f"[github] has no key {key!r}; it takes {', '.join(GITHUB_DEFAULTS)}")
        low = 0 if key == "read_ttl" else 1
        if not isinstance(value, int) or isinstance(value, bool) or value < low:
            raise cli.ColonyError(f"[github] {key} is a whole number of at least {low}")
        found[key] = value
    GITHUB.clear()
    GITHUB.update(found)
    return found


GH_HOME_ENV = f"{cli.NAME.upper()}_GH_HOME"  # another folder for gh_home, as each test has its own


def gh_home() -> Path:
    """This computer's GitHub folder: calls.json and the reads/ copies. The guard hook reads its calls.json too."""
    return Path(os.environ.get(GH_HOME_ENV) or Path.home() / f".{cli.NAME}" / "gh")


@contextmanager
def gh_lock():
    """Hold this computer's GitHub lock, and give the path of calls.json."""
    folder = gh_home()
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "calls.lock", "a") as handle, portable.lock(handle):
        yield folder / "calls.json"


def gh_calls(path: Path, now: float | None = None) -> dict:
    """calls.json and gate.json beside it as {calls: the times of this computer's calls in the minute before `now`,
    oldest first, older: those an older colony on this computer noted, writes: the times of its writes in the hour
    before it, until: when a rate limit ends, written: when this computer last wrote to GitHub}. An older colony
    rewrites calls.json in its own shape, {calls, until, written}, so this computer's own calls and writes are kept in
    gate.json too, and a call in calls.json but not in gate.json is an older colony's (keep_calls)."""
    now = GH_CLOCK.now() if now is None else now

    def times(held: dict, key: str, span: float) -> list[float]:
        return sorted(at for at in held.get(key, []) if isinstance(at, (int, float)) and now - at < span)

    held, mine = (read_json(name, {}) for name in (path, path.with_name("gate.json")))
    held, mine = (part if isinstance(part, dict) else {} for part in (held, mine))
    calls = times(mine, "calls", 60)
    older = sorted((Counter(times(held, "calls", 60)) - Counter(calls)).elements())
    return {"calls": calls, "older": older, "writes": times(mine, "writes", 3600),
            **{key: float(held[key]) if isinstance(held.get(key), (int, float)) else 0.0
               for key in ("until", "written")}}


def keep_calls(path: Path, held: dict) -> None:
    """Write gh_calls' `held` back: calls.json in the shape an older colony reads, with every call this computer made
    so an older colony counts them too, and this computer's own calls and writes in gate.json."""
    write_json(path, {"calls": sorted(held["calls"] + held["older"]), "until": held["until"],
                      "written": held["written"]})
    write_json(path.with_name("gate.json"), {"calls": held["calls"], "writes": held["writes"]})


# One budget per GitHub login across every computer on it. The computers share no file, so each reads the login's
# own count, `gh api rate_limit`, which GitHub doesn't count and which already sums every computer, at most once a
# minute (login_budget), and takes its share of what is left until the reset: what is left, over the computers live
# on the login (login_computers), over the minutes to the reset. Comment writes, which rate_limit doesn't show, are
# held at WRITES_PER_HOUR an hour, split the same way. URGENT_SHARE of each is kept for the lines sessions post to
# each other (urgent), so a status edit waits first. See docs/configuration.md#github.
LOGIN_EVERY = 60  # the seconds between two reads of the login's rate_limit on one computer
WRITES_PER_HOUR = 500  # GitHub's limit on one login's content writes an hour, every computer together
URGENT_SHARE = 0.2  # the part of a share only urgent calls may spend
STATUS_YIELD = 0.5  # the part of the write share a status edit leaves for every other write (status_write)
LOGIN_QUIET = 5  # below this many calls in the last minute a computer doesn't read the login's count (gh_shares)
STATUS_MARK = f"<!-- {cli.NAME}-status "  # what presence.body puts in every status comment


def urgent(args: tuple[str, ...]) -> bool:
    """Whether a gh call posts a line to a card or the coordination issue, `gh issue comment` or `gh pr comment`:
    replies, start and stop lines, and open and stop requests all go that way (transport.post). Card writes, `gh
    issue create` and `gh issue edit`, and the board's, `gh project` and GraphQL's ProjectV2 mutations, count too:
    `colony board set` and `colony card new` were refused while status edits spent the computer's writes (#505).
    They go before status edits and reads when the budget runs short."""
    if len(args) > 1 and args[0] in ("issue", "pr") and args[1] == "comment":
        return True
    if len(args) > 1 and (args[0] == "issue" and args[1] in ("create", "edit") or args[0] == "project"):
        return True
    return args[:2] == ("api", "graphql") and any(
        arg.startswith("query=") and "mutation" in arg and "ProjectV2" in arg for arg in args)


def status_write(args: tuple[str, ...]) -> bool:
    """Whether a gh call posts or edits a session's status comment, whose body holds STATUS_MARK. A status is only
    kept fresh, so it spends at most 1 - STATUS_YIELD of the computer's write share, and the rest stays for lines,
    cards and the board: a wait's edits every 15 s once spent all of it (#505)."""
    return any(arg.startswith("body=") and STATUS_MARK in arg for arg in args)


def status_edit(args: tuple[str, ...]) -> bool:
    """Whether a gh call edits a session's status comment in place (status_write, by PATCH). Every reader of the
    statuses takes them up to [github] read_ttl old, as it does from another computer, so an edit leaves this
    computer's read copies: the edits alone dropped every copy here every few seconds. A status's first post still
    drops them, so the name it takes reads as taken here at once (cli.claim_name)."""
    return status_write(args) and ("PATCH" in args or "--method=PATCH" in args)


def login_budget(now: float) -> dict:
    """The login's calls left, {left, reset}, the least of its REST and GraphQL budgets, read at most once a
    LOGIN_EVERY on this computer and kept in login.json; {} when it can't be read or its reset has passed."""
    path = gh_home() / "login.json"
    held = read_json(path, {})
    held = held if isinstance(held, dict) else {}
    if not isinstance(held.get("at"), (int, float)) or now - held["at"] >= LOGIN_EVERY:
        held = {"at": now}
        try:
            run = subprocess.run(["gh", "api", "rate_limit"], capture_output=True, text=True, timeout=30)
            resources = json.loads(run.stdout).get("resources", {}) if run.returncode == 0 else {}
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            resources = {}
        spans = [(float(limit["remaining"]), float(limit["reset"])) for name, limit in resources.items()
                 if name in ("core", "graphql") and isinstance(limit, dict)
                 and isinstance(limit.get("remaining"), (int, float)) and isinstance(limit.get("reset"), (int, float))]
        if spans:
            held["left"], held["reset"] = min(spans)
        note_json(path, held)
    if not isinstance(held.get("left"), (int, float)) or not isinstance(held.get("reset"), (int, float)):
        return {}
    return {"left": held["left"], "reset": held["reset"]} if held["reset"] > now else {}


def login_computers(now: float) -> int:
    """The computers live on this computer's GitHub login, by the statuses presence read last (note_computers), and
    at least 1."""
    from colony import presence

    held = read_json(gh_home() / "computers.json", {})
    fresh = isinstance(held, dict) and isinstance(held.get("at"), (int, float)) and \
        now - held["at"] < presence.STATUS_STALE and isinstance(held.get("computers"), int)
    return max(1, held["computers"]) if fresh else 1


def note_computers(count: int) -> None:
    """Note how many computers are live on this computer's login, for login_computers."""
    note_json(gh_home() / "computers.json", {"at": GH_CLOCK.now(), "computers": max(1, count)})


def gh_shares(now: float, computers: int, made: int = LOGIN_QUIET) -> tuple[int, int]:
    """This computer's share of the login's calls in any minute, under [github] calls_per_minute, and of its writes in
    any hour. A computer that made fewer than LOGIN_QUIET calls in the last minute takes its calls without reading the
    login's count: so few can't spend it, and a refusal still waits it out (gh)."""
    cap, budget = GITHUB["calls_per_minute"], login_budget(now) if made >= LOGIN_QUIET else {}
    if budget:
        minutes = max(1.0, (budget["reset"] - now) / 60)
        cap = min(cap, math.floor(budget["left"] / computers / minutes))
    return max(0, cap), WRITES_PER_HOUR // computers


def gh_gate(left: float, args: tuple[str, ...] = (), write: bool = False) -> tuple[float, float]:
    """Wait for this computer's share of the login's GitHub budget (gh_shares), and for a rate limit any session met to
    end, then count one call. A call that isn't urgent leaves URGENT_SHARE of each share for the urgent ones, and a
    status write leaves STATUS_YIELD of the write share for every other write. Returns
    the seconds it waited and the call's stamp, for gh_free; raises RateLimited when the wait would pass `left`. The
    calls an older colony on this computer made count as another computer's, so they never spend this one's share."""
    waited, first = 0.0, urgent(args)
    computers = login_computers(GH_CLOCK.now())
    while True:
        with gh_lock() as path:
            now = GH_CLOCK.now()  # one reading for the window and the pause, so a pause is never below 0
            held = gh_calls(path, now)
            calls, writes = gh_shares(now, computers + bool(held["older"]), len(held["calls"]))
            if not first:
                calls, writes = calls - math.ceil(calls * URGENT_SHARE), writes - math.ceil(
                    writes * (STATUS_YIELD if status_write(args) else URGENT_SHARE))
            if held["until"] > now:
                pause, what = held["until"] - now, "rate-limited,"
            elif len(held["calls"]) >= calls:
                pause = held["calls"][-calls] + 60 - now if calls > 0 else \
                    max(1.0, (login_budget(now).get("reset", now + 60)) - now)
                what = f"this computer's share of the login's GitHub budget, {max(0, calls)} calls a minute, is spent:"
            elif write and len(held["writes"]) >= writes:
                pause = held["writes"][-writes] + 3600 - now if writes > 0 else 3600.0
                what = f"this computer's share of the login's comment writes, {max(0, writes)} an hour, is spent:"
            else:
                held["calls"].append(now)
                if write:
                    held["writes"].append(now)
                keep_calls(path, held)
                return waited, now
        pause = max(0.0, pause)  # a stamp right at its window's edge, in float sums
        if waited + pause > left:
            raise RateLimited(f"{what} retry after {math.ceil(pause)} s", pause)
        GH_CLOCK.sleep(pause)
        waited += pause


def status_writes_spent(now: float | None = None) -> bool:
    """Whether a status edit would wait now, on a rate limit or on this computer's write share (gh_gate): then every
    status here goes past STATUS_STALE while its session lives, so none reads as gone from it (#453)."""
    now = GH_CLOCK.now() if now is None else now
    with gh_lock() as path:
        held = gh_calls(path, now)
    writes = WRITES_PER_HOUR // (login_computers(now) + bool(held["older"]))
    return held["until"] > now or len(held["writes"]) >= writes - math.ceil(writes * STATUS_YIELD)


def gh_free(stamp: float) -> None:
    """Take a call, and its write, back out of this computer's count: GitHub counts no 304, a conditional read that
    found nothing new, against the login's budget, and a call whose gh never started never reached it (gh)."""
    with gh_lock() as path:
        held = gh_calls(path)
        if stamp in held["calls"] or stamp in held["writes"]:
            for key in ("calls", "writes"):
                if stamp in held[key]:
                    held[key].remove(stamp)
            keep_calls(path, held)


GH_LOG_MAX = 5_000_000  # bytes of calls.jsonl before it moves to calls.1.jsonl
GH_NUMBER = re.compile(r"/\d+(?=/|$)")


def call_name(args: tuple[str, ...]) -> str:
    """A gh call's kind for the call log: `issue comment`, or `api` with its path's numbers and query left out, such
    as `api repos/a/b/issues/N/comments`."""
    if args and args[0] == "api":
        path = next((arg for i, arg in enumerate(args[1:], 1) if not arg.startswith("-")
                     and args[i - 1] not in ("-X", "--method", "-H", "--header", "--jq", "-q", *GH_FIELDS)), "")
        return f"api {GH_NUMBER.sub('/N', path.split('?')[0])}".strip()
    return " ".join(args[:2])


def caller(args: tuple[str, ...] = ()) -> str:
    """Who made a gh call, for the call log: the colony command and the session it runs for, such as `wait
    builder-94`, with `(status)` for a status write."""
    command = next((arg for arg in sys.argv[1:] if not arg.startswith("-")), "") if sys.argv else ""
    who = " ".join(part for part in (command, os.environ.get(cli.SESSION_ENV, "")) if part) or "?"
    return f"{who} (status)" if status_write(args) else who


GH_MACHINERY = frozenset({"gh", "gh_get", "log_call", "called_from"})  # wait.py's own steps of one gh call


def called_from() -> str:
    """The colony function that asked for a gh call, as module.function, such as `presence.issue_comments`: the
    first frame outside the call's own steps (GH_MACHINERY), so a day of the call log says which code spends the
    login's calls."""
    frame = sys._getframe(1)
    while frame is not None:
        module, name = frame.f_globals.get("__name__", "?"), frame.f_code.co_name
        if not (module == __name__ and name in GH_MACHINERY):
            return f"{module.removeprefix(cli.NAME + '.')}.{name}"
        frame = frame.f_back
    return "?"


def log_call(args: tuple[str, ...], status: str, stamp: float) -> None:
    """Add one GitHub call to this computer's call log, calls.jsonl: when, which computer, which call, the function
    that asked for it (called_from), and how it ended: ok, 304, failed or rate-limited. `colony gh-calls` counts
    it."""
    from colony import presence

    path = gh_home() / "calls.jsonl"
    line = json.dumps({"at": round(stamp, 3), "computer": presence.computer(), "call": call_name(args),
                       "status": status, "urgent": urgent(args), "write": writes(args), "by": caller(args),
                       "from": called_from()})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > GH_LOG_MAX:
            os.replace(path, path.with_name("calls.1.jsonl"))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass  # the log only counts; a call never fails for it


def call_counts(since: float, until: float, folder: Path | None = None) -> dict:
    """The calls logged in calls.1.jsonl and calls.jsonl from `since` to `until`: {total, free, by_call: {call:
    {status: n}}, by_computer: {computer: n}, writes_by: {who made them: n}}, where free counts the 304s."""
    folder = folder or gh_home()
    found = {"total": 0, "free": 0, "by_call": {}, "by_computer": {}, "writes_by": {}}
    for name in ("calls.1.jsonl", "calls.jsonl"):
        try:
            lines = (folder / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                call = json.loads(line)
            except ValueError:
                continue
            if not isinstance(call, dict) or not isinstance(call.get("at"), (int, float)) or \
                    not since <= call["at"] < until:
                continue
            found["total"] += 1
            found["free"] += call.get("status") == "304"
            kinds = found["by_call"].setdefault(str(call.get("call")), {})
            kinds[str(call.get("status"))] = kinds.get(str(call.get("status")), 0) + 1
            computer = str(call.get("computer"))
            found["by_computer"][computer] = found["by_computer"].get(computer, 0) + 1
            if call.get("write") and call.get("status") != "304":
                by = str(call.get("by") or "?")
                found["writes_by"][by] = found["writes_by"].get(by, 0) + 1
    return found


def gh_calls_cmd(args) -> int:
    """`colony gh-calls`: this computer's GitHub calls over the last --minutes, by call and how each ended."""
    now = time.time()
    counts = call_counts(now - args.minutes * 60, now)
    print(f"{counts['total']} GitHub calls in the last {args.minutes} min on "
          f"{', '.join(f'{name} ({n})' for name, n in counts['by_computer'].items()) or 'this computer'}; "
          f"{counts['free']} were 304s, which GitHub doesn't count")
    for call, kinds in sorted(counts["by_call"].items(), key=lambda item: -sum(item[1].values()))[:args.top]:
        print(f"{sum(kinds.values()):6d}  {call}  ({', '.join(f'{k} {n}' for k, n in sorted(kinds.items()))})")
    if counts["writes_by"]:
        print(f"{sum(counts['writes_by'].values())} writes, by who made them:")
        for by, n in sorted(counts["writes_by"].items(), key=lambda item: -item[1])[:args.top]:
            print(f"{n:6d}  {by}")
    return 0


def add_gh_calls(sub) -> None:
    """`colony gh-calls`, which add_commands adds."""
    p = sub.add_parser("gh-calls", help="count this computer's GitHub calls by call and how each ended, from its call "
                                        "log, such as how many were 304s")
    p.add_argument("--minutes", type=int, default=60, help="how far back to count, 60 by default")
    p.add_argument("--top", type=int, default=25, help="how many kinds of call to list, 25 by default")
    p.set_defaults(run=gh_calls_cmd)


def gh_limited(seconds: float) -> None:
    """Note that GitHub refused a call for its rate limit, so every session on this computer waits `seconds`."""
    with gh_lock() as path:
        held = gh_calls(path)
        held["until"] = max(held["until"], GH_CLOCK.now() + seconds)
        keep_calls(path, held)


def gh_wrote() -> None:
    """Note a write to GitHub, so no read copied before it is used again."""
    with gh_lock() as path:
        held = gh_calls(path)
        held["written"] = max(GH_CLOCK.now(), held["written"] + 0.001)  # a new stamp, even within one tick
        keep_calls(path, held)


def limit_reset() -> float | None:
    """The seconds until the login's spent primary limit resets, by `gh api rate_limit`, which GitHub doesn't count,
    or None when no limit is spent or it can't be read: then the limit was a secondary one."""
    try:
        run = subprocess.run(["gh", "api", "rate_limit"], capture_output=True, text=True, timeout=30)
        resources = json.loads(run.stdout).get("resources", {}) if run.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None
    resets = [float(limit["reset"]) for limit in resources.values() if isinstance(limit, dict)
              and limit.get("remaining") == 0 and isinstance(limit.get("reset"), (int, float))]
    return max(1.0, min(resets) - GH_CLOCK.now()) if resets else None


def backoff(attempt: int) -> float:
    """The wait after the `attempt`th rate limit in a row, from 0: until the login's reset when a primary limit is
    spent, else BACKOFF doubled each time up to BACKOFF_MAX, with up to half again as jitter, so the sessions that
    met one limit don't all retry at one moment."""
    reset = limit_reset()
    return reset if reset is not None else min(BACKOFF_MAX, BACKOFF * 2 ** attempt) * random.uniform(1.0, 1.5)


def writes(args: tuple[str, ...]) -> bool:
    """Whether a gh call writes, so it counts against the login's comment writes: what read_key doesn't take for a
    read, besides a read it keeps no copy of, `--watch` or `gh api -i`."""
    return read_key(tuple(arg for arg in args if arg not in ("--watch", "-i", "--include"))) is None


def read_key(args: tuple[str, ...]) -> str | None:
    """The cache key of a gh command that only reads, else None, for a write. A `gh api` call reads when its method
    is GET: named with -X, or by default when it sends no fields. A GraphQL call reads when its query isn't a
    mutation. A read that names no repo, or an api call with an {owner}, {repo} or {branch} for gh to fill in, reads
    the one of the folder it runs in, which its key then holds."""
    if not args:
        return None
    if args[0] == "api":
        args = tuple(part for arg in args for part in (arg.split("=", 1) if arg[:2] == "--" and "=" in arg else [arg]))
        if "-i" in args or "--include" in args or "--input" in args:
            return None
        fields = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg in GH_FIELDS]
        if len(args) > 1 and args[1] == "graphql":
            query = next((field.split("=", 1)[1] for field in fields if field.startswith("query=")), "")
            if not query.strip() or query.lstrip().startswith("mutation"):
                return None
        else:
            method = next((args[i + 1] for i, arg in enumerate(args[:-1]) if arg in ("-X", "--method")), None)
            if (method or ("POST" if fields else "GET")).upper() != "GET":
                return None
        here = [os.getcwd()] if any(GH_PLACEHOLDER.search(arg) for arg in args) else []
    elif len(args) < 2 or args[1] not in GH_READS.get(args[0], ()) or "--watch" in args:
        return None
    else:
        here = [os.getcwd()]
    return hashlib.sha1(json.dumps([*here, *args]).encode()).hexdigest()


def cached_read(key: str) -> str | None:
    """A read's output a session on this computer got under [github] read_ttl ago, and since its last write: the copy
    holds the stamp of the last write before it asked GitHub (last_write)."""
    if not GITHUB["read_ttl"]:
        return None
    entry = read_json(gh_home() / "reads" / f"{key}.json", None)
    if not isinstance(entry, dict) or not isinstance(entry.get("at"), (int, float)) or \
            not isinstance(entry.get("out"), str):
        return None
    fresh = GH_CLOCK.now() - entry["at"] < GITHUB["read_ttl"]
    return entry["out"] if fresh and entry.get("written") == last_write() else None


def last_write() -> float:
    """The stamp of this computer's last write to GitHub (gh_wrote)."""
    return gh_calls(gh_home() / "calls.json")["written"]


def keep_read(key: str, out: str, at: float, written: float) -> None:
    """Keep a read's output for the other sessions, and now and then drop copies over an hour old."""
    if not GITHUB["read_ttl"]:
        return
    folder = gh_home() / "reads"
    note_json(folder / f"{key}.json", {"at": at, "written": written, "out": out})
    if random.random() < 0.02:
        for old in folder.glob("*.json"):
            try:
                if time.time() - old.stat().st_mtime > 3600:
                    old.unlink()
            except OSError:
                pass


GH_ARGS_MAX = 30_000  # characters of a gh command line: Windows refuses one over 32,767 (WinError 206)


def on_stdin(args: tuple[str, ...], input_text: str | None) -> tuple[tuple[str, ...], str | None]:
    """The gh command line and stdin to run `args` with: a `gh api` call too long for the command line sends its
    longest `-f name=value` on stdin instead, as `-F name=@-`, which gh reads as the same text. A call that has its
    own stdin, or no such field, stays as it is."""
    if input_text is not None or args[:1] != ("api",) or sum(len(arg) + 3 for arg in args) < GH_ARGS_MAX:
        return args, input_text
    fields = [i for i in range(1, len(args)) if args[i - 1] in ("-f", "--raw-field") and "=" in args[i]]
    if not fields:
        return args, input_text
    longest = max(fields, key=lambda i: len(args[i]))
    name, value = args[longest].split("=", 1)
    return (*args[:longest - 1], "-F", f"{name}=@-", *args[longest + 1:]), value


def gh(*args: str, input_text: str | None = None, binary: bool = False, timeout: float = 60):
    """Run one gh command and return what it printed, as bytes when `binary`, with `input_text` on its stdin; raise
    GhError when it fails. Every gh call Colony makes goes through here. With GH_SHARED, a read comes from another
    session's copy under [github] read_ttl old, each call waits its turn in this computer's budget, and a call GitHub
    refuses for a rate limit waits it out and runs again, within [github] max_wait, else raises RateLimited:
    `rate-limited, retry after N s`."""
    reads = read_key(args) if GH_SHARED else None
    key = reads if input_text is None and not binary else None  # a read kept for the others; bytes aren't kept
    if key and (out := cached_read(key)) is not None:
        return out
    waited, attempt = 0.0, 0
    while True:
        stamp = GH_CLOCK.now()
        if GH_SHARED:
            spent, stamp = gh_gate(GITHUB["max_wait"] - waited, args, write=writes(args))
            waited += spent
        started, written = GH_CLOCK.now(), last_write() if key else 0.0
        argv, stdin = on_stdin(args, input_text)
        try:
            run = subprocess.run(["gh", *argv], capture_output=True, text=not binary, timeout=timeout,
                                 input=stdin.encode() if binary and stdin is not None else stdin)
        except (OSError, subprocess.SubprocessError) as e:
            if GH_SHARED:
                log_call(args, "failed", stamp)
                if not isinstance(e, subprocess.TimeoutExpired):
                    gh_free(stamp)  # gh never started, so GitHub never saw the call: it spends no share
            raise GhError(f"gh {' '.join(args[:2])}: {e}") from None
        said = "" if not run.returncode else run.stderr.decode(errors="replace") if binary else run.stderr
        limited = bool(run.returncode) and GH_SHARED and bool(GH_RATE.search(said))
        if GH_SHARED:
            log_call(args, "ok" if not run.returncode else "rate-limited" if limited else "failed", stamp)
        if not run.returncode:
            break
        if not limited:
            raise GhError(f"gh {' '.join(args[:2])} failed: {said.strip()[:200]}")
        pause = backoff(attempt)
        gh_limited(pause)  # every session here waits it out, rather than spend calls GitHub refuses
        if waited + pause > GITHUB["max_wait"]:
            raise RateLimited(f"gh {' '.join(args[:2])}: rate-limited, retry after {math.ceil(pause)} s", pause)
        attempt += 1
    if key:
        keep_read(key, run.stdout, started, written)
    elif GH_SHARED and not reads and not status_edit(args):
        gh_wrote()  # only a write drops the copies: a read that isn't kept, or a status edit, leaves them
    return run.stdout


def remembered_issue(path: Path, repo: str) -> int | None:
    """An issue number saved at `path` for `repo`, else None. A number is saved with its repo (remember_issue), and one
    saved for another repo, or with no repo, is never used, so Colony never edits another repo's issue by it."""
    held = read_json(path, None)
    number = held.get("number") if isinstance(held, dict) and held.get("repo") == repo else None
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def remember_issue(path: Path, repo: str, number: int) -> None:
    note_json(path, {"repo": repo, "number": number})  # found again by title when it was not written


def coordination_issue(repo: str, project: str, moved: int | None = None, within: float = 600) -> int:
    """The number of the repo's open `Colony: coordination` issue: remembered, else found by title (the newest), else
    created. The issue rotates at its comment limit (tidy.rotate), so a number checked over `within` seconds ago (10
    minutes, or 0 for a status about to be written) is checked again. A closed one is left for the issue its last
    moved note points to (moved_to), else for the one found by title. `moved` remembers the issue a rotation just
    opened, and a wait or a host that reads its moved note follows it at once (follow_move). The old number stays
    readable for PREVIOUS_READ seconds (previous_coordination)."""
    path = state_path(project, f"{cli.LEAD}-coordination")
    checked = path.with_name(f"{cli.LEAD}-coordination-checked.json")
    known = remembered_issue(path, repo)
    if moved is not None:
        if known is not None and known != moved:
            note_json(previous_path(project), {"number": known, "at": time.time()})
        remember_issue(path, repo, moved)
        note_json(checked, time.time())
        return moved
    if known is not None:
        at = read_json(checked, None)
        if not isinstance(at, (int, float)):  # remembered before rotations: start its 10 minutes now
            note_json(checked, time.time())
            return known
        if time.time() - at < within:
            return known
        try:
            state = gh("api", f"repos/{repo}/issues/{known}", "--jq", ".state").strip()
        except GhError:
            return known  # GitHub can't say now: keep the number, and ask again next time
        if state != "closed":
            note_json(checked, time.time())
            return known
        try:
            target = moved_to(repo, known)
        except (GhError, ValueError):
            target = None  # its notes can't be read now: the title search below finds the open one
        if target is not None:
            return coordination_issue(repo, project, moved=target)
    listed = json.loads(gh("issue", "list", "--repo", repo, "--state", "open", "--search", f'"{COORDINATION}" in:title',
                           "--json", "number,title", "--limit", "50") or "[]")
    numbers = sorted(issue["number"] for issue in listed if issue.get("title") == COORDINATION)
    if not numbers:
        body = f'Leads post lines for each other here: `{cli.NAME} say <lead-name> "<sentence>"`.'
        url = gh("issue", "create", "--repo", repo, "--title", COORDINATION, "--body", body)
        numbers = [int(url.strip().rstrip("/").rsplit("/", 1)[-1])]
    if known is not None and known != numbers[-1]:
        note_json(previous_path(project), {"number": known, "at": time.time()})
    remember_issue(path, repo, numbers[-1])
    note_json(checked, time.time())
    return numbers[-1]


def moved_to(repo: str, number: int) -> int | None:
    """The issue the closed coordination issue `number` went on in, from its moved notes, else None. A full issue can
    carry two notes when two computers rotated it at once, and the lowest is the one tidy.settle kept; a twin that
    settle closed points to it, lower than itself."""
    from colony import tidy

    count = int(gh("api", f"repos/{repo}/issues/{number}", "--jq", ".comments").strip() or 0)
    pointed = tidy.notes(repo, number, count, later=False)
    return pointed[0] if pointed else None


PREVIOUS_READ = 10 * 60  # seconds a moved coordination issue's old one is still read (previous_coordination)


def previous_path(project: str) -> Path:
    return state_path(project, f"{cli.LEAD}-coordination-previous")


def previous_coordination(project: str, now: float | None = None) -> int | None:
    """The coordination issue this computer followed until a move under PREVIOUS_READ seconds ago, else None. Another
    computer may still post there for a short while, such as a host's reply to a request it read before the move, so
    a reader reads both until then."""
    held = read_json(previous_path(project), None)
    now = time.time() if now is None else now
    if isinstance(held, dict) and isinstance(held.get("number"), int) and not isinstance(held["number"], bool) \
            and isinstance(held.get("at"), (int, float)) and now - held["at"] < PREVIOUS_READ:
        return held["number"]
    return None


def follow_move(repo: str, project: str, comments: list[dict]) -> int | None:
    """Follow the coordination issue's move at once: when one of `comments`, which the caller has already limited to
    the team's own, is the moved note on the issue this computer remembers ("Closed at N comments; this thread goes
    on in #M", tidy.rotate), remember #M (coordination_issue). Returns the new number, or None. Without it, a computer
    that didn't rotate the issue kept posting on the closed one until its 10-minute check, so its status and its
    replies reached no other computer. A note may point lower: a twin that two racing rotations opened is closed
    toward the one kept (tidy.settle)."""
    from colony import tidy

    known = remembered_issue(state_path(project, f"{cli.LEAD}-coordination"), repo)
    if known is None:
        return None
    for comment in comments:
        note = tidy.MOVED.match(comment.get("body") or "")
        if note and int(note[1]) != known and str(comment.get("issue_url", "")).rsplit("/", 1)[-1] == str(known):
            return coordination_issue(repo, project, moved=int(note[1]))
    return None


def unread_entry(repo: str, comment: dict, card: str, line: str) -> dict:
    """One line of the unread cache: its issue, the comment's author, the line, and the comment's address."""
    url = comment.get("html_url") or f"https://github.com/{repo}/issues/{card}#issuecomment-{comment['id']}"
    return {"card": int(card) if card.isdigit() else card, "author": (comment.get("user") or {}).get("login", ""),
            "body": line, "url": url}


def unread_text(entry: dict) -> str:
    """An unread entry as the wait prints it, `#<card> <line>`, which is also its gathered line's text."""
    return f"#{entry.get('card')} {entry.get('body')}"


def elsewhere(note: dict, me: Session) -> bool:
    """Whether a comment's note sends its lines to a helper on another computer (post --on), which `me`, a helper on
    this one, never takes: two live helpers share a name there (presence.clashes). A lead's wait reads every line."""
    from colony import presence

    on = note.get("on")
    return me.name != cli.LEAD and isinstance(on, str) and bool(on) and on.lower() != presence.computer().lower()


def poll(repo: str, state: dict, me: Session, project: str = "") -> bool:
    """Read the comments changed since state["since"] once, add the new lines `me` takes to state["pending"] and to
    the unread cache (state["unread"], with their texts in state["listed"]), and say whether a full page came. The
    read time moves to the newest comment, so the next poll asks only after it. A start sent again also goes in
    state["resent"], for settle_resent.

    A line is redirected once (redirected_once): a helper sends another lead's line back once, and the lead takes a
    line for its helper as `redirected:` once, however often it is sent again. A helper's redirect back to the lead
    puts its helper and card in state["unsent"], so the lead's wait stops sending that start (messages.unsend). With
    `project`, the team's moved note on the coordination issue moves this computer to its successor (follow_move)."""
    if SHARED_POLL:
        comments, full = shared_comments(repo, state["since"])
    else:
        path = f"repos/{repo}/issues/comments?since={state['since']}&sort=updated&direction=asc&per_page={PAGE}"
        _, state["etag"], comments = gh_get(path, state.get("etag"))
        full = len(comments) >= PAGE
    if project:
        follow_move(repo, project, [comment for comment in comments
                                    if str((comment.get("user") or {}).get("login") or "").lower() in me.people])
    if me.name == cli.LEAD:
        learn_helpers(state, comments, me.people)
        me = with_helpers(me, state)
    seen = state.setdefault("seen", [])
    for comment in comments:
        card, body = str(comment.get("issue_url", "")).rsplit("/", 1)[-1], comment.get("body") or ""
        note = note_of(body)
        hint = attached_hint(repo, comment) if ATTACHMENT.search(body) else ""
        author = str((comment.get("user") or {}).get("login") or "").lower()
        if elsewhere(note, me):
            continue  # `post --on` another computer: that computer's helper of this name takes it, never this one
        # A stranger on a public repo could sign a line as any lead: only the team's own comments are sent back.
        for sender, line in strays(body, me) if author in me.people else []:
            redirects = state.setdefault("redirects", [])
            if len(redirects) < MAX_REDIRECTS and redirected_once(state, f"{card}:{line}"):
                redirects.append([sender, card, comment["id"]])
        for line, cant_wait in taken(body, me, card, author):
            key = f"{comment['id']}:{line}"
            if key not in seen:
                seen.append(key)
                if line.startswith(REDIRECTED) and not redirected_once(state, f"{card}:{line}"):
                    continue  # the same line sent again: the lead heard it the first time
                if me.name == cli.LEAD and author in me.people and (found := REDIRECT.match(sentence_of(line))):
                    # A helper of another lead skipped this lead's line for it: its start goes again no more.
                    state.setdefault("unsent", []).append([found[1].lower(), found[2]])
                if me.name != cli.LEAD and project and (found := MOVED.match(sentence_of(line))):
                    follow_move_line(project, me, found[1].lower())
                entry = unread_entry(repo, comment, card, line + hint)
                text = unread_text(entry)
                if me.name != cli.LEAD and note.get("ack") is True and START.match(sentence_of(line)):
                    if note.get("resent"):
                        state.setdefault("resent", {})[text] = comment["id"]
                    state.setdefault("ack_due", {})[text] = comment["id"]
                state["pending"].append([text, cant_wait])
                state.setdefault("unread", []).append(entry)
                state.setdefault("listed", []).append(text)
        if me.name == cli.LEAD:
            impostor(state, me, comment, card, note)
    if comments:
        state["since"] = comments[-1]["updated_at"]
        from colony import messages

        learned = messages.learn_names(comments, me.people)
        if learned:
            state["learned"] = {**(state.get("learned") or {}), **learned}
    del seen[:-KEEP_SEEN]
    return full


def impostor(state: dict, me: Session, comment: dict, card: str, note: dict) -> None:
    """Gather an urgent line when a comment from the team's own logins, signed with the lead's own name, carries
    another claim than this session's, posted since this claim began (state["claimed_since"]): only one session acts
    as a lead. A stranger's comment on a public repo never raises one."""
    from colony import presence

    mine = claim_of(os.environ.get(TOKEN_ENV, ""))
    sender, claim = str(note.get("from", "")).lower(), str(note.get("claim", ""))
    if not mine or not claim or claim == mine or sender not in me.names - {cli.LEAD}:
        return
    if not presence.by_team(comment, me.people):
        return
    if (comment.get("created_at") or comment.get("updated_at") or "") < state.get("claimed_since", ""):
        return  # before this claim: the lead's own earlier session
    key = f"impostor:{comment['id']}"
    if key in state.setdefault("seen", []):
        return
    state["seen"].append(key)
    where = str(note.get("computer") or "an unknown computer")[:60]
    state["pending"].append([f"urgent: a line signed {sender} on #{card} came from another session, on {where}, "
                             f"not this one: only one session acts as {sender}; find it with {cli.NAME} who and "
                             f"{cli.NAME} waits, and stop it", True])


CARD = re.compile(r"#(\d+)\b")


def shown_path(path: Path) -> Path:
    """Where a helper keeps the start lines its session was shown and has not yet acted on, beside the wait's state
    file `path`: <session>-shown.json. The commands a session runs when it acts write to it too, so it is a file of
    its own under its own lock, never the state file a wait replaces whole at each poll."""
    return path.with_name(f"{path.stem}-shown.json")


@contextmanager
def shown_lock(path: Path):
    """Hold the shown starts' file lock, so a wait adding one and a command marking one acted never lose either."""
    lock = shown_path(path).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as handle, portable.lock(handle):
        yield


def read_shown(path: Path) -> dict:
    """The shown starts, as {starts: [{text, comment, card, at, acted?}], acted: [text]}: each start line shown and
    waiting for its acknowledgement, and the texts of the starts the session acted on, newest last."""
    held = read_json(shown_path(path), {})
    held = held if isinstance(held, dict) else {}
    starts = held.get("starts") if isinstance(held.get("starts"), list) else []
    done = held.get("acted") if isinstance(held.get("acted"), list) else []
    return {"starts": [item for item in starts if isinstance(item, dict) and isinstance(item.get("comment"), int)],
            "acted": [text for text in done if isinstance(text, str)]}


def shown_start(text: str, comment: int, now: float, acted: bool = False) -> dict:
    """One shown start: its printed text, its comment, its card, read from the text's `#<card>`, and when it showed."""
    card = CARD.match(text)
    return {"text": text, "comment": comment, "card": int(card[1]) if card else None, "at": now,
            **({"acted": True} if acted else {})}


def add_shown(path: Path, items: list[dict]) -> None:
    """Add shown starts to the file, under its lock."""
    with shown_lock(path):
        held = read_shown(path)
        held["starts"] += items
        write_json(shown_path(path), held)


def acknowledge(path: Path, state: dict, texts, now: float | None = None) -> None:
    """Note each start line among `texts` that asked for an acknowledgement as shown, now that the wait printed it or
    the prompt hook showed it. Shown is not taken: a following wait prints into a stream the session may never read,
    and a session may end its turn without reading a line. The acknowledgement waits for the session to act (acted)."""
    due = state.get("ack_due") or {}
    found = [(text, due.pop(text)) for text in texts if text in due]
    if found:
        now = time.time() if now is None else now
        add_shown(path, [shown_start(text, comment, now) for text, comment in found])


def settle_resent(path: Path, state: dict) -> None:
    """Each start the lead sent again that the poll just gathered (state["resent"]): one the session already acted on
    is acknowledged alone and never shows twice; one it was shown and never acted on shows again, as a reminder."""
    resent = state.pop("resent", None) or {}
    done = set(read_shown(path)["acted"]) & set(resent) if resent else set()
    if not done:
        return
    add_shown(path, [shown_start(text, resent[text], time.time(), acted=True) for text in done])
    for text in done:
        (state.get("ack_due") or {}).pop(text, None)
    state["pending"] = [item for item in state["pending"] if item[0] not in done]
    state["unread"] = [entry for entry in state.get("unread", []) if unread_text(entry) not in done]
    state["listed"] = [text for text in state.get("listed", []) if text not in done]


def acted(path: Path, card: int | None = None) -> int:
    """Mark the session's shown starts as acted on, every one, or only those on `card`, and return how many. Each
    one's text is remembered, so the same start sent again is acknowledged without showing twice."""
    with shown_lock(path):
        held, count = read_shown(path), 0
        for item in held["starts"]:
            if not item.get("acted") and (card is None or item.get("card") == card):
                item["acted"], count = True, count + 1
                held["acted"].append(item["text"])
        if count:
            held["acted"] = list(dict.fromkeys(held["acted"]))[-KEEP_STARTED:]
            write_json(shown_path(path), held)
    return count


def send_acks(repo: str, path: Path) -> None:
    """Acknowledge each start line the session acted on with an `eyes` reaction on its comment, which wakes no one,
    and forget it. One that fails stays for the next try, and says why on stderr once. A start shown and not acted on
    gets none, so the lead's start check goes on raising it (messages.start_check)."""
    with shown_lock(path):
        due = [item["comment"] for item in read_shown(path)["starts"] if item.get("acted")]
    sent, failed = set(), False
    for comment in due:
        try:
            gh("api", "-X", "POST", f"repos/{repo}/issues/comments/{comment}/reactions", "-f", "content=eyes")
            sent.add(comment)
        except GhError as e:
            if not failed:
                print(f"{cli.NAME} wait: a start line's acknowledgement waits for the next try: {e}", file=sys.stderr)
            failed = True
    if sent:
        with shown_lock(path):
            held = read_shown(path)
            held["starts"] = [item for item in held["starts"] if item["comment"] not in sent]
            write_json(shown_path(path), held)


def session_acted(config: dict, card: int | None = None) -> None:
    """A helper's session acted: on every line shown to it (`colony ack`), or on card `card` (`colony take`, `colony
    board set`). Its shown starts, those on that card or all of them, count as taken, and their acknowledgements go
    at once. A lead's session, or one with no name, changes nothing, and a failure goes to stderr, never up."""
    me = os.environ.get(cli.SESSION_ENV, "").lower()
    if not me or me == cli.LEAD:
        return
    path = state_path(config["project"]["name"], state_name(me))
    try:
        if acted(path, card):
            send_acks(config["project"]["repo"], path)
    except (OSError, ValueError, KeyError) as e:
        print(f"{cli.NAME}: the start line's acknowledgement was not sent: {e}", file=sys.stderr)


def slim(comment: dict) -> dict:
    """The parts of a comment a wait reads, so the shared copy stays small."""
    return {key: comment[key] for key in ("id", "issue_url", "body", "created_at", "updated_at", "author_association")
            if key in comment} | ({"user": {"login": (comment.get("user") or {}).get("login")}}
                                  if comment.get("user") else {})


def copy_path(repo: str, name: str = "") -> Path:
    """The shared copy of the repo's comment feed (shared_comments), or with `name` a file kept beside it, such as
    one issue's last whole read (presence.issue_comments)."""
    return Path.home() / f".{cli.NAME}" / "polls" / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', repo)}{name}.json"


COPY_FRESH = 60  # seconds the shared copy serves a reader that isn't a wait (copy_since)


def copy_since(repo: str, since: str) -> list | None:
    """The comments changed at or after `since`, a GitHub time (STAMP), from the shared copy alone, with no call; or
    None when the copy can't say all of them. Each fetch of the copy asks GitHub for what changed after the last one
    it got, so it holds every comment changed from its `from` to its last fetch, each as last changed. It can say all
    of them when its `from` is at or before `since`, its last fetch came under COPY_FRESH ago, as while a wait here
    reads it, and that fetch came short of a full page, so none waits on a further page."""
    if not SHARED_POLL:
        return None
    copy = read_json(copy_path(repo), None)
    if not isinstance(copy, dict) or not isinstance(copy.get("comments"), list) or copy.get("full") is not False \
            or not isinstance(copy.get("fetched"), (int, float)) or time.time() - copy["fetched"] >= COPY_FRESH \
            or not isinstance(copy.get("from"), str) or copy["from"] > since:
        return None
    return [comment for comment in copy["comments"]
            if isinstance(comment, dict) and str(comment.get("updated_at", "")) >= since]


def shared_comments(repo: str, since: str) -> tuple[list, bool]:
    """The comments changed since `since`, from one copy every wait on this computer shares: the first wait to read
    past INTERVAL fetches what changed, under a lock, and the others read the copy. Sessions that each read GitHub
    every 15 seconds on one account would soon reach its rate limit. A wait that reads further back than the copy
    holds reads its own gap (gap_comments) and leaves the copy as it is. Returns the comments and whether a full page
    came."""
    path = copy_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as held, portable.lock(held):
        copy = read_json(path, {})
        copy = copy if isinstance(copy, dict) and isinstance(copy.get("comments"), list) else {}
        behind = bool(copy) and since < str(copy.get("from", ""))
        if not copy:
            copy = {"from": since, "since": since, "comments": [], "fetched": 0.0}
        if not behind and (time.time() - float(copy.get("fetched", 0)) >= INTERVAL - 1 or copy.get("full")):
            url = f"repos/{repo}/issues/comments?since={copy['since']}&sort=updated&direction=asc&per_page={PAGE}"
            _, copy["etag"], fetched = gh_get(url, copy.get("etag"))
            if fetched:
                by_id = {comment["id"]: comment for comment in copy["comments"]}
                by_id.update({comment["id"]: slim(comment) for comment in fetched})
                copy["comments"] = sorted(by_id.values(), key=lambda comment: comment.get("updated_at", ""))
                copy["since"] = fetched[-1]["updated_at"]
            if len(copy["comments"]) > SHARED_KEPT:
                copy["comments"] = copy["comments"][-SHARED_KEPT:]
                copy["from"] = copy["comments"][0].get("updated_at", copy["from"])
            copy["full"], copy["fetched"] = len(fetched) >= PAGE, time.time()
            write_json(path, copy)
        if not behind:
            return [comment for comment in copy["comments"] if comment.get("updated_at", "") >= since], \
                bool(copy["full"])
    return gap_comments(repo, since, copy["comments"])


def gap_comments(repo: str, since: str, copied: list) -> tuple[list, bool]:
    """A wait behind the shared copy reads the gap from `since` itself, one page at a time, outside the copy's lock.
    It never starts the copy afresh from there: that would hold back every other wait on this computer until the copy
    read forward again, page by page, which on a busy repo took about ten minutes. A short page closes the gap, so it
    comes with the copy's comments after it, and each comment comes once."""
    url = f"repos/{repo}/issues/comments?since={since}&sort=updated&direction=asc&per_page={PAGE}"
    _, _, fetched = gh_get(url, None)
    if len(fetched) >= PAGE:
        return [slim(comment) for comment in fetched], True
    by_id = {comment["id"]: slim(comment) for comment in fetched}
    by_id.update({comment["id"]: comment for comment in copied if comment.get("updated_at", "") >= since})
    return sorted(by_id.values(), key=lambda comment: comment.get("updated_at", "")), False


def opened_at(project: str, name: str, session_id: str) -> float | None:
    """When Claude Code session `session_id` opened under the name `name`, by its session file, which the SessionStart
    hook writes (recover.note_session), or None when that file names another session or no time."""
    from colony import recover

    entry = read_json(recover.ledger_path(project, name), {})
    started = entry.get("started") if isinstance(entry, dict) and entry.get("id") == session_id else None
    return float(started) if isinstance(started, (int, float)) and not isinstance(started, bool) else None


def read_from(project: str, name: str, state: dict, helper: bool, now: float | None = None) -> None:
    """Set where a session's reads start, state["since"]. A helper's new Claude Code session reads from when it
    opened, OPEN_MARGIN before, so its first wait or prompt hook gets every line posted for it since, however the
    lines and its first wait fall, and none an earlier helper under the same name left unread: the read time that
    session left in the file gives way. When the session file can't say, it reads the last hour, LOOKBACK, as a
    session does with no read time on file. A lead keeps the read time it left, so it hears what came while it was
    away. Lines already seen stay seen, so none prints twice."""
    now = time.time() if now is None else now
    hour_ago = time.strftime(STAMP, time.gmtime(now - LOOKBACK.total_seconds()))
    session_id = os.environ.get(cli.CLAUDE_SESSION_ENV, "")
    if helper and session_id and state.get("read_for") != session_id:
        opened = opened_at(project, name, session_id)
        state["since"] = hour_ago if opened is None else \
            time.strftime(STAMP, time.gmtime(min(opened, now) - OPEN_MARGIN))
        state["read_for"] = session_id
    state.setdefault("since", hour_ago)


def catch_up(repo: str, state: dict, me: Session) -> None:
    """A helper's first wait: add to state["pending"] the newest `start` line its lead signed for it that no later
    line it signed on the same issue answered, however old, so a helper that joins after LOOKBACK still gets its card.
    The comment that holds it may hold more start lines for the helper, such as `start: take #41` and `start: then
    take #42`, and each one above it that no line the helper signed answered comes too, in the comment's order. It
    reads the repo's comments newest first, at most CATCH_UP_PAGES pages, and marks each line seen, so the polls that
    follow never print it again."""
    answered: set[str] = set()
    for page in range(1, CATCH_UP_PAGES + 1):
        path = f"repos/{repo}/issues/comments?sort=created&direction=desc&per_page={PAGE}&page={page}"
        comments = json.loads(gh("api", path) or "[]")
        for comment in comments:
            card, body = str(comment.get("issue_url", "")).rsplit("/", 1)[-1], comment.get("body") or ""
            author = str((comment.get("user") or {}).get("login") or "").lower()
            starts = {line for line, _ in taken(body, me, card, author) if START.match(sentence_of(line))}
            found, shown = [], False
            for raw in reversed(strip_extras(body).splitlines()):  # a comment's later line is the newer one
                line = MARKUP.sub("", raw)
                signed = SIGNED.search(MARKUP.sub("", PREFIX.sub("", line)))
                if signed and signed[1].lower() in me.names:
                    answered.add(card)
                    if found:
                        break  # the helper answered the start lines above this one
                elif line in starts and card not in answered:
                    if f"{comment['id']}:{line}" in state.setdefault("seen", []):
                        shown = True  # the prompt hook or an earlier wait already showed it, and those above it
                        break
                    found.append(line)
            for line in reversed(found):
                entry = unread_entry(repo, comment, card, line)
                state["seen"].append(f"{comment['id']}:{line}")
                state["pending"].append([unread_text(entry), True])
                state["unread"].append(entry)
                state["listed"].append(unread_text(entry))
            if found or shown:
                return
        if len(comments) < PAGE:
            return


def sentence_of(line: str) -> str:
    """The sentence of a taken line, after its `for <name>:`, or the whole line when it has none."""
    text = MARKUP.sub("", PREFIX.sub("", line))
    found = LINE.match(text)
    return found[2] if found else text


def note_hook_starts(state: dict, shown: set[str], me: str) -> None:
    """The prompt hook showed `shown` to helper `me` while no wait ran: note each start line among them that asks
    for an acknowledgement (state["ack_due"]), with this Claude Code session's id, when that session's first wait
    hasn't run yet (state["caught_up"]). A line the hook shows beside a fresh session's first prompt is easily
    missed, so that first wait prints it again (reshow_hook_starts), not the lead's resend 10 minutes later."""
    session_id = os.environ.get(cli.CLAUDE_SESSION_ENV, "")
    due = state.get("ack_due") or {}
    starts = sorted(text for text in shown if text in due)
    if me == cli.LEAD or not session_id or not starts or state.get("caught_up") == session_id:
        return
    held = state.get("hook_starts")
    texts = held.get("texts", []) if isinstance(held, dict) and held.get("session") == session_id else []
    state["hook_starts"] = {"session": session_id, "texts": list(dict.fromkeys([*texts, *starts]))}


def reshow_hook_starts(path: Path, state: dict, session_id: str) -> None:
    """A helper's first wait in a session: gather again each start line the prompt hook showed this same session
    before the wait ran (note_hook_starts) that the session hasn't acted on, by `colony take`, `colony board set`
    or `colony ack` (acted), so the wait prints it once. The note goes with this first wait, so no later wait prints
    the start again, and a note from another session is dropped."""
    held = state.pop("hook_starts", None)
    if not isinstance(held, dict) or held.get("session") != session_id:
        return
    shown = read_shown(path)
    waiting = {item["text"] for item in shown["starts"] if not item.get("acted")} - set(shown["acted"])
    gathered = {item[0] for item in state["pending"] if item}
    for text in held.get("texts") or []:
        if text in waiting and text not in gathered:
            state["pending"].append([text, True])


def drop_shown(path: Path, state: dict, listed: set[str]) -> None:
    """Drop each gathered line the prompt hook already showed: one of `listed`, the lines this wait put in the
    state file's unread cache, that the file's cache no longer holds. A file with no cache to read drops nothing."""
    on_file = read_json(path, {})
    cache = on_file.get("unread") if isinstance(on_file, dict) else None
    if not isinstance(cache, list):
        return
    shown = listed - {unread_text(entry) for entry in cache if isinstance(entry, dict)}
    if shown:
        acknowledge(path, state, shown)
        state["pending"] = [item for item in state["pending"] if item[0] not in shown]
        state["unread"] = [entry for entry in state.get("unread", []) if unread_text(entry) not in shown]
        state["listed"] = [text for text in state.get("listed", []) if text not in shown]


def stale_check(config: dict):
    """The lead's stale-card check, cycle.stale_lines(config, now), with the seconds between checks (the cycle's
    STALE_CHECK_MINUTES), or None when colony.cycle doesn't import cleanly or has no stale_lines: the cycle is
    another module's, and its absence never stops a wait."""
    try:
        cycle = importlib.import_module(f"{__package__}.cycle")
        stale_lines = cycle.stale_lines
        every = float(getattr(cycle, "STALE_CHECK_MINUTES", DIGEST_MINUTES)) * 60
    except Exception:
        return None

    def check() -> list[str]:
        from colony import improve  # the self-improving agent logs each stuck wait, and runs its hourly round

        lines = stale_lines(config, datetime.now(timezone.utc))
        return lines + improve.lead_check(config, lines)
    return check, every


def add_stale(state: dict, stale) -> None:
    """Gather each line the stale-card check returns, such as a `stale:` line for a card with no update, once. The
    check runs at most once per its interval, across waits; a failing check says so on stderr and gathers nothing."""
    if stale is None:
        return
    check, every = stale
    now = time.time()
    if now - float(state.get("stale_at", 0)) < every:
        return
    state["stale_at"] = now
    try:
        lines = [str(line) for line in check()]
    except Exception as e:
        print(f"{cli.NAME} wait: the stale-card check failed, the wait tries again in {every / 60:g} minutes: {e}",
              file=sys.stderr)
        return
    seen = state.setdefault("seen", [])
    for line in lines:
        if f"stale:{line}" not in seen:
            seen.append(f"stale:{line}")
            state["pending"].append([line, False])


def opened_path(project: str, lead: str) -> Path:
    """Where a lead's helpers opened with `colony open` or `colony join` wait for their first status comment."""
    return state_path(project, f"{lead}-opened")


def expect_status(project: str, lead: str, helper: str, now: float | None = None) -> None:
    """Note that `helper` of `lead` was just opened, so the lead's wait raises it when no status comment follows
    within SILENT_AFTER (silent_check)."""
    path = opened_path(project, lead)
    opened = read_json(path, {})
    opened = opened if isinstance(opened, dict) else {}
    write_json(path, {**opened, helper.lower(): time.time() if now is None else now})


def silent_check(project: str, lead: str):
    """The lead's check for silent helpers: given the wait's state, it returns an `urgent:` line for each helper
    opened over SILENT_AFTER ago whose status comment hasn't changed since (state["heard"]), and forgets that helper,
    so each is raised once. A helper whose status came is forgotten too."""
    path = opened_path(project, lead)

    def check(state: dict, now: float | None = None) -> list[str]:
        now = time.time() if now is None else now
        opened = read_json(path, {})
        opened = opened if isinstance(opened, dict) else {}
        heard, lines, left = state.get("heard") or {}, [], {}
        for name, at in opened.items():
            if not isinstance(at, (int, float)) or heard.get(name, "") >= time.strftime(STAMP, time.gmtime(at)):
                continue
            if now - at >= SILENT_AFTER:
                lines.append(f"urgent: {name} was opened {int((now - at) // 60)} minutes ago and has posted no status "
                             f"comment; look at its window, or open it again")
            else:
                left[name] = at
        if left != opened:
            write_json(path, left)
        return lines
    return check


class Stopped(Exception):
    """A terminate signal reached the wait: a newer wait for the same session, `colony waits --stop`, or the system."""


def _stopped(signum, frame):
    raise Stopped()


@contextmanager
def stop_on_terminate():
    """While it holds, a terminate signal ends the wait cleanly instead of killing it mid-write. Outside the main
    thread, or where the system has no such signal, it changes nothing."""
    try:
        old = signal.signal(signal.SIGTERM, _stopped)
    except (ValueError, OSError, AttributeError):
        old = None
    try:
        yield
    finally:
        if old is not None:
            signal.signal(signal.SIGTERM, old)


def wait(repo: str, project: str, me: Session, digest: float = DIGEST_MINUTES * 60, clock=None,
         stale=None, heartbeat=None, status=None, outbox=None, silent=None, freeze=None, follow: bool = False,
         starts=None, redirect=None) -> int:
    """Poll until `me` has lines due, print them and return 0; return 1 after GIVE_UP failed polls in a row. A builder's
    lines are due at once. The lead's are due at the end of the first `digest` seconds that gathered one, or at once
    when one can't wait. Gathered lines stay in the state file until they print. `stale`, the lead's stale-card check
    (stale_check), runs at the start and at each digest, within its interval.
    A gathered line the prompt hook showed from the unread cache meanwhile never prints (drop_shown). `heartbeat`, the
    lead's, runs at each poll (beat) and every BEAT_EVERY seconds between (Pacer); a LeadTaken from it ends the wait,
    and any other failure goes to stderr.
    `outbox` posts the hooks' lines that failed to post (guards.flush_outbox) at each poll, and never raises. `silent`,
    the lead's silent_check and every session's standing-orders check (profile.watcher), gathers lines that can't
    wait at each poll, and so does `starts`, the lead's check of its unacknowledged start lines (messages.start_check).
    `redirect`, a named lead's helper's, sends another lead's lines for its name back to that lead (send_redirects).

    With `follow`, the wait never ends on its lines: it prints each batch as it is due, flushed, and goes on, and past
    GIVE_UP failed polls it says so once and keeps trying. Either way it ends when a newer wait for the same session
    takes over, which stops this one by its process id or at its next poll, or on a terminate signal."""
    from colony import waits

    clock = clock or CLOCK
    name = state_name(me.name)
    listener = claim_listener(project, name, follow)  # first, so an older wait for this session stops before the read
    pacer = Pacer(heartbeat, BEAT_EVERY) if heartbeat is not None else None
    try:
        with stop_on_terminate():
            return _wait(repo, project, me, digest, clock, stale, pacer, status, outbox, silent, freeze, follow,
                         starts, listener, redirect)
    except Stopped:
        if still_listening(project, name, listener):
            print(f"{cli.NAME} wait for {me.name} stopped on a terminate signal", flush=True)
        else:
            print(REPLACED.format(name=cli.NAME, me=me.name), flush=True)
        return 0
    finally:
        if pacer is not None:
            pacer.stop()
        waits.forget(project)


def _wait(repo, project, me, digest, clock, stale, heartbeat, status, outbox, silent, freeze, follow, starts,
          listener, redirect=None) -> int:
    """The body of wait, once this wait listens for its session. It ends once the Claude Code session it runs in,
    $CLAUDE_PID, no longer runs, so an orphaned wait never keeps a stopped session's status alive."""
    from colony import messages, waits

    owner = session_pid()

    name = state_name(me.name)
    path = state_path(project, name)
    state = read_json(path, {})
    # The prompt hook writes `since` when a helper gets its first prompt, before its first wait, so the wait marks
    # its own catch-up, per Claude Code session: a session that takes over a builder's name catches up too.
    session_id = os.environ.get(cli.CLAUDE_SESSION_ENV) or "once"
    first = state.get("caught_up") != session_id
    read_from(project, name, state, me.name != cli.LEAD)
    state.setdefault("pending", [])
    state.setdefault("unread", [])
    state.setdefault("listed", [])
    if first and me.name != cli.LEAD:
        try:
            catch_up(repo, state, me)
            state["caught_up"] = session_id
        except (GhError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            print(f"{cli.NAME} wait: could not look back for an older start line, reading the last hour only: {e}",
                  file=sys.stderr)
        reshow_hook_starts(path, state, session_id)
    if me.name == cli.LEAD:
        held = read_heartbeat(project, name if named() else "") or {}
        since = held.get("since") if isinstance(held.get("since"), (int, float)) else time.time()
        state["claimed_since"] = time.strftime(STAMP, time.gmtime(since))
    failures, digest_at = 0, clock.now() + digest
    limited = lost = False
    last_wall, last_mono = time.time(), time.monotonic()
    add_stale(state, stale)
    while True:
        listed = set(state["listed"])  # what the file's cache holds since the last write, unless the hook took it
        try:
            more = poll(repo, state, me, project)
            if me.name != cli.LEAD and named():  # its own done line may have moved it to a lead with work
                os.environ[LEAD_ENV] = moved_lead(project, me.name, os.environ[LEAD_ENV].lower())
            if me.name != cli.LEAD and named() and os.environ[LEAD_ENV].lower() not in me.leads:
                me = replace(me, leads=frozenset({os.environ[LEAD_ENV].lower()}))  # it read a `moved:` line
            settle_resent(path, state)
            failures = 0
            if lost:
                print(f"{cli.NAME} wait: GitHub reads again", flush=True)
                lost = False
        except RateLimited as e:
            if not limited:
                print(f"{cli.NAME} wait: {e}", file=sys.stderr)
            limited = True
            clock.sleep(min(e.seconds, RATE_LIMIT_WAIT))  # GitHub's limit is no failure: read again once it resets
            continue
        except (GhError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            failures, more = failures + 1, False
            if failures >= GIVE_UP and not follow:
                print(f"{cli.NAME} wait: {e}", file=sys.stderr)
                return 1
            if failures >= GIVE_UP and not lost:  # a following wait says so once, in its stream, and keeps trying
                print(f"{cli.NAME} wait: {e}; it keeps trying every {INTERVAL} seconds", flush=True)
                lost = True
        messages.remember_names(project, state)
        if state.get("unsent"):
            messages.unsend(project, name, state.pop("unsent"))  # a redirected start goes again no more
        if me.name == cli.LEAD:
            from colony import watch

            wall, mono = time.time(), time.monotonic()
            if gap := watch.slept(last_wall, last_mono, wall, mono):
                state["pending"].append([gap, True])
            last_wall, last_mono = wall, mono
        if not still_listening(project, name, listener):
            # Another wait for this session started since: it reads every line itself, so this one stops without
            # writing the state they share, and says so, so its session starts no third one.
            print(REPLACED.format(name=cli.NAME, me=me.name), flush=True)
            return 0
        if owner is not None and not waits.alive(owner):
            # Its Claude Code session ended, such as by `colony stop`, and left this wait running: it stops before it
            # edits the status comment again, so the session counts as gone and a cleared status stays cleared.
            print(ORPHANED.format(name=cli.NAME, me=me.name, pid=owner), flush=True)
            return 0
        state["polled_at"] = time.time()
        if heartbeat is not None:
            keep_beat(heartbeat)
        if status is not None:
            status()  # edits the session's status comment, at most every 5 minutes, and never raises
        if outbox is not None:
            outbox()
        if redirect is not None and state.get("redirects"):
            redirect(state)  # another lead's lines for this name go back to it (send_redirects), and never raise
        if freeze is not None:
            freeze()  # the team lead's: posts the freeze once its time comes (demo.freeze_check), and never raises
        if silent is not None:
            state["pending"] += [[line, True] for line in silent(state)]
        if starts is not None:  # a start sent again is a warning for the digest; one never acted on can't wait
            state["pending"] += [[line, line.startswith("urgent:")] for line in starts()]
        drop_shown(path, state, listed)
        if me.name == cli.LEAD:
            from colony import chatter  # a helper's chatter waits for the digest, and prints folded

            state["pending"] = chatter.calm(state["pending"], me.people)
        pending = state["pending"]
        if pending and (me.name != cli.LEAD or any(cant_wait for _, cant_wait in pending) or clock.now() >= digest_at):
            lines = [line for line, _ in pending]
            if me.name == cli.LEAD:
                lines = chatter.fold(project, name, lines, me.people)
            print("\n".join(lines), flush=True)
            acknowledge(path, state, lines)  # shown, not yet taken: the session's next act acknowledges it
            messages.record_delivered(project, name, lines)
            state["pending"], state["unread"], state["listed"] = [], [], []
            if not follow:
                if me.name != cli.LEAD:
                    send_acks(repo, path)
                state.pop("polled_at", None)  # this wait has ended, so the prompt hook reads GitHub until the next one
                write_json(path, state)
                return 0
            digest_at = clock.now() + digest
        if me.name != cli.LEAD:
            send_acks(repo, path)
        if clock.now() >= digest_at:
            digest_at = clock.now() + digest
            add_stale(state, stale)
        write_json(path, state)
        if not more:
            clock.sleep(INTERVAL)


def claim_listener(project: str, name: str, follow: bool = False) -> str:
    """Make this wait the one that listens for session `name`, and return its token: a session keeps one wait, and
    a second one, such as an orphan left from before, would deliver each line twice. The older wait stops at once,
    by its exact process id once it is checked to be a colony wait (waits.replace), or else at its next poll, and
    this wait goes on the computer's list of waits (waits.register)."""
    from colony import waits

    path = state_path(project, f"{name}-listener")
    held = read_json(path, None)
    token = uuid.uuid4().hex
    write_json(path, {"pid": os.getpid(), "token": token, "started": time.time(), "follow": follow})
    if isinstance(held, dict) and held.get("token") != token:
        waits.replace(project, held.get("pid"), name)
    waits.register(project, name, token, follow)
    return token


def moved_path(project: str, name: str) -> Path:
    """Where a helper keeps the leads it moved from and to, {<old lead>: <new lead>}, which its wait writes when it
    reads a `moved:` line (follow_move_line): <name>-moved.json."""
    return state_path(project, f"{name}-moved")


def moved_lead(project: str, name: str, lead: str) -> str:
    """The lead helper `name` belongs to now: `lead`, the one it opened under, followed through each move it read, or
    `lead` itself when it never moved. A helper later opened under another lead never follows these moves."""
    moves, seen = read_json(moved_path(project, name), {}), {lead}
    while isinstance(moves, dict) and isinstance(moves.get(lead), str) and moves[lead] not in seen:
        lead = moves[lead]
        seen.add(lead)
    return lead


def follow_move_line(project: str, me: Session, new: str) -> None:
    """A helper's wait read a `moved:` line: note the move from each of its leads to `new`, and take `new`'s lines,
    and post to it, from this process on. Its later commands follow the note (follow_moved_lead)."""
    path = moved_path(project, me.name)
    moves = read_json(path, {})
    moves = moves if isinstance(moves, dict) else {}
    write_json(path, {**moves, **{lead: new for lead in me.leads if lead != new}})
    if named():
        os.environ[LEAD_ENV] = new


def follow_moved_lead(config: dict) -> None:
    """A helper that moved to another lead (follow_move_line) carries its first lead in $COLONY_LEAD: put the lead it
    belongs to now there, so each command posts to that lead and takes that lead's lines."""
    me = os.environ.get(cli.SESSION_ENV, "").lower()
    if me and me != cli.LEAD and named():
        os.environ[LEAD_ENV] = moved_lead(config["project"]["name"], me, os.environ[LEAD_ENV].lower())


def still_listening(project: str, name: str, token: str) -> bool:
    """Whether this wait is still the one that listens for `name`: false once a newer wait claimed it."""
    held = read_json(state_path(project, f"{name}-listener"), None)
    return not isinstance(held, dict) or held.get("token") in (token, None)


def lead_name(config: dict, args) -> str:
    """The lead's name: $COLONY_LEAD, such as ana-engine-lead, which `colony claim` gives a lead and its helpers
    carry. A lead from before lead names is `<person>-lead`, such as ana-lead; in hack mode a person is their
    GitHub login, so it is `<login>-lead`."""
    return os.environ.get(LEAD_ENV, "").lower() or f"{cli.person_of(config, args).lower()}-{cli.LEAD}"


def state_name(me: str) -> str:
    """The name a session's state files go under: a named lead's own name, so leads on one computer keep apart, and
    otherwise the session's name ($COLONY_SESSION)."""
    return os.environ[LEAD_ENV].lower() if me == cli.LEAD and named() else me


def named() -> bool:
    """Whether this session carries a lead's name ($COLONY_LEAD): a lead from `colony claim`, or one of its helpers."""
    return bool(os.environ.get(LEAD_ENV))


def hack(config: dict) -> bool:
    """Whether the config runs hack mode, where every line goes to the board issue."""
    return cli.mode(config) == "hack"


def people_names(config: dict) -> dict[str, str]:
    """[people] names: each GitHub login's name for the post prefix, keyed by the lowercased login."""
    names = config.get("people", {}).get("names") or {}
    return {str(login).lower(): str(name) for login, name in names.items()} if isinstance(names, dict) else {}


def known_logins(config: dict) -> set[str]:
    """Every GitHub login colony.toml names, lowercased: [people] logins and names, and in hack mode, where a person
    is their login, each account's person."""
    found = {str(login).lower() for login in config.get("people", {}).get("logins", [])} | set(people_names(config))
    if hack(config):
        found |= {str(account.get("person", "")).lower() for account in config.get("accounts", {}).values()}
    return found - {"any", ""}


def person_logins(config: dict, person: str) -> frozenset[str]:
    """A person's GitHub logins, which an @<login> line names: each known login that is the person or whose
    [people] name is the person's. In hack mode the person is a login."""
    person, names = person.lower(), people_names(config)
    found = {login for login in known_logins(config) if person in (login, names.get(login, "").lower())}
    return frozenset(found | ({person} if hack(config) and person else set()))


def display_name(config: dict, person: str) -> str:
    """The person's name in a post's prefix: their [people] name, else the person as colony.toml writes it."""
    return people_names(config).get(person.lower()) or person


def digest_seconds(config: dict) -> float:
    """How long the lead's wait gathers lines before it prints them: [messages] lead_digest_minutes, in seconds."""
    return float(config.get("messages", {}).get("lead_digest_minutes", DIGEST_MINUTES)) * 60


def lead_session(config: dict, name: str) -> Session:
    """The lead as its wait sees it: answering to `lead` and to `name`, its `<person>-lead` (in hack mode to `name`
    alone, since every person's lead reads the one board), with the people's logins, the cards the batch waits on,
    and its person's logins for @<login> lines."""
    people = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    cards = read_json(state_path(config["project"]["name"], f"{state_name(cli.LEAD)}-waiting"), [])
    person = name.removesuffix(f"-{cli.LEAD}") if name.endswith(f"-{cli.LEAD}") else ""
    if named():  # ana-engine-lead: the person is the first part, and its helpers address it by name alone
        person = name.split("-", 1)[0]
    names = {name} if hack(config) or named() else {cli.LEAD, name}
    logins = person_logins(config, person) if person else frozenset()
    # A lead from before lead names has the helpers on this computer; a named lead learns its own from their statuses.
    project = config["project"].get("name", "")
    helpers = local_helpers(project) if project and not (hack(config) or named()) else frozenset()
    return Session(cli.LEAD, frozenset(names), people, frozenset(str(card) for card in cards), logins,
                   helpers=helpers, done_waits=hack(config))


def builder_session(config: dict, name: str, person: str = "") -> Session:
    """A builder as its wait sees it: answering to its name, and taking the lines its lead signed, `lead`, or in hack
    mode, where every person's builders read the one board, its person's `<person>-lead`, and its person's own lines,
    by their `logins`."""
    if named():
        leads = {os.environ[LEAD_ENV].lower()}  # a helper belongs to one lead, and takes that lead's lines alone
    else:
        leads = {f"{person.lower()}-{cli.LEAD}"} if hack(config) and person else {cli.LEAD}
    logins = person_logins(config, person) if person else frozenset()  # its person's own lines reach it too
    people = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    return Session(name, frozenset({name}), people, logins=logins, leads=frozenset(leads))


def session(config: dict, args, me: str) -> Session:
    """The session named `me` ($COLONY_SESSION) as its wait sees it: the lead (lead_session), else a builder
    (builder_session), whose person is needed only in hack mode. The wait and the prompt hook both read lines so."""
    if me == cli.LEAD:
        return lead_session(config, lead_name(config, args))
    if hack(config):
        return builder_session(config, me, cli.person_of(config, args))
    try:
        person = cli.person_of(config, args)  # for its person's logins alone, so an unknown person takes no line
    except (cli.ColonyError, OSError, KeyError):
        person = ""
    return builder_session(config, me, person)


def run(config: dict, args, clock=None) -> int:
    """`colony wait`: wait as $COLONY_SESSION on the repo colony.toml names. The lead's --waiting-on lists the cards
    the batch waits on, and outside hack mode the lead's wait makes sure the coordination issue exists for other
    leads to post on. --follow keeps it running, printing each line as it comes."""
    from colony import messages, transport

    me = os.environ.get(cli.SESSION_ENV, "").lower()
    if not me:
        raise cli.ColonyError(f"set {cli.SESSION_ENV} to this session's name, such as lead")
    transport.check_transport(config)
    if shutil.which("gh") is None:
        raise cli.ColonyError("gh is not on PATH")
    repo, project, cards = config["project"]["repo"], config["project"]["name"], getattr(args, "waiting_on", None)
    follow = bool(getattr(args, "follow", False))
    from colony import board, guards, presence, profile

    def outbox() -> None:  # the hooks' lines that failed to post, and the board marks a take owes (board.owe)
        guards.flush_outbox(config)
        board.send_owed(config)

    orders = profile.watcher(config, me)  # a change to the standing orders ends the wait at once (profile.py)
    from colony import capacity  # a usage limit that reset, the account it runs on, sleep, services, the computer

    if me != cli.LEAD:
        if cards is not None:
            raise cli.ColonyError("--waiting-on is for the lead's wait")
        cli.refuse_taken(config, me, lead_name(config, args) if named() else "")  # a twin took the name meanwhile
        status = presence.keeper(config, args, me, "helper", lead_name(config, args)) if named() else None
        lookout = capacity.helper_check(config, me, lead_name(config, args) if named() else cli.LEAD)
        from colony import watch  # its pulse, its reporting rhythm and its helper agents' time limit

        rhythm = watch.helper_watch(config, me, lead_name(config, args) if named() else cli.LEAD)
        redirect = functools.partial(send_redirects, config, me, lead_name(config, args)) if named() else None
        twin = presence.clash_check(config, me)  # another live helper with this one's name
        return wait(repo, project, session(config, args, me), clock=clock, status=status, outbox=outbox,
                    silent=lambda state: orders(state) + lookout(state) + rhythm(state) + twin(state), follow=follow,
                    redirect=redirect)
    waiting_path = state_path(project, f"{state_name(me)}-waiting")
    if cards is not None:
        write_json(waiting_path, cards)
    if not hack(config):
        try:
            coordination_issue(repo, project)
        except (GhError, ValueError, KeyError) as e:
            print(f"{cli.NAME} wait: no coordination issue yet, the next wait tries again: {e}", file=sys.stderr)
    stale = stale_check(config) if config.get("features", {}).get("board", True) else None
    name, account, token = lead_name(config, args), cli.current_account(config), os.environ.get(TOKEN_ENV, "")
    heartbeat = functools.partial(beat, project, name, account, token, named=named())
    keep_beat(heartbeat)  # before any poll, so a second session never holds the same lead
    status = presence.keeper(config, args, name, "lead") if named() else None
    lookout = capacity.lead_check(config, name)
    from colony import watch  # the team watch: helpers idle without a reason, missed reports, late cards

    team = watch.lead_watch(config, name)
    twins = presence.clash_check(config, cli.LEAD)  # two live helpers with one name, on any computer
    from colony import preview  # a done screen card goes on the person's local stack, and its lines in the digest

    try:
        person = cli.person_of(config, args)
    except (cli.ColonyError, OSError, KeyError):
        person = ""
    shown = preview.lead_check(config, name, person)
    silent = lambda state: shown(state) + lookout(state) + orders(state) + team(state) + twins(state)  # noqa: E731
    if named():  # only a named lead's helpers post a status
        quiet, stuck = silent_check(project, name), watch.stuck_check(name)
        silent = lambda state: shown(state) + quiet(state) + stuck(state, time.time()) + lookout(state) + \
            orders(state) + team(state) + twins(state)  # noqa: E731
        watch.keep_awake(project, os.environ.get("CLAUDE_PID", ""))
    freeze = None
    if hack(config):
        from colony import demo

        freeze = demo.freeze_check(config, cli.person_of(config, args))
    starts = messages.start_check(config, project, state_name(me))
    return wait(repo, project, session(config, args, me), digest_seconds(config), clock, stale, heartbeat, status,
                outbox=outbox, silent=silent, freeze=freeze, follow=follow, starts=starts)


def check_mention(config: dict, to: str, own: frozenset[str], me: str) -> None:
    """Refuse a recipient `@<login>` that names no login colony.toml knows, or the sender's own person; `@all` is
    always a recipient."""
    login = to[1:]
    if not MENTION.fullmatch(to):
        raise cli.ColonyError(f"{to} is not @<login> or @all (you are {me})")
    if login != ALL and login not in known_logins(config):
        raise cli.ColonyError(f"{to} names no login {cli.CONFIG_NAME} knows: add it to [people] logins (you are {me})")
    if login in own:
        raise cli.ColonyError(f"{to} is your own person, whose lead you are (you are {me})")


def compose(to: str, sentence: str, sender: str) -> str:
    """A line: `for <to>: <sentence> (from <sender>)`, or for `@<login>` or `@all`, `<to> <sentence> (from
    <sender>)`, which is also a GitHub mention of the person."""
    return f"{to} {sentence} (from {sender})" if to.startswith("@") else f"for {to}: {sentence} (from {sender})"


def given_sentences(args) -> list[str]:
    """The sentences the command was given, one or several, each with its spaces squeezed."""
    given = [args.sentence] if isinstance(args.sentence, str) else list(args.sentence)
    return [" ".join(sentence.split()) for sentence in given]


def sentences(args, limit: int = MAX_LINE) -> list[str]:
    """The command's sentences, one or several (`post` and `say` take each as its own line), with their spaces
    squeezed, and each over `limit` split at its sentence ends into lines (split_lines). A sentence is checked as the
    sender wrote it: the `for <to>: … (from <sender>)` around it, an `urgent:` that --urgent adds and a `(#<card>)`
    don't count. `limit` is [messages] max_line (messages.max_line)."""
    return split_lines(given_sentences(args), limit)


SENTENCE_END = re.compile(r"(?<=[.?!;])\s+")  # where split_lines may cut a long sentence: after . ? ! or ;
# Where else, when that leaves a piece too long: after , or :, or before a dash between spaces.
SOFT_END = re.compile(r"(?<=[,:])\s+|\s+(?=[—–-]\s)")
# What opens every line split_lines cuts after a sentence's first: each comment line is read on its own (taken), so a
# piece with no kind word says it carries on the line above it.
CONTINUED = "… "


def split_lines(given: list[str], limit: int = MAX_LINE) -> list[str]:
    """Each sentence as one line, and one over `limit` cut at its sentence ends, else at its commas, colons and
    dashes too, else between its words (split_long), into several, each packed up to `limit`, which go out together in
    the one comment, saying so on stderr: the refusal it replaced cost an agent a retry each time (#266, #267, #313,
    #314, #365, #406). Every piece after the first opens with CONTINUED. Only a single word over `limit` is refused,
    and the refusal quotes the single sentence over it alone (check_sentence)."""
    found = []
    for sentence in given:
        check_sentence(sentence, limit, whole=False)  # an empty one is refused before any cut
        pieces = split_long(sentence, limit) if len(sentence) > limit else []
        if pieces:
            print(f"{cli.NAME}: a sentence of {len(sentence)} characters is over {limit}, so it goes as {len(pieces)} "
                  "lines, cut at its sentence ends, commas or spaces, in one comment", file=sys.stderr)
        for piece in pieces or [sentence]:
            check_sentence(piece, limit)
        found += pieces or [sentence]
    return found


def split_long(sentence: str, limit: int) -> list[str]:
    """A sentence cut after its `.`, `?`, `!` and `;` into pieces of at most `limit`, packed greedily, each after the
    first opening with CONTINUED, or [] when no cut is needed. When a piece between two of those is still over
    `limit`, the sentence is cut at its commas, colons and dashes too (SOFT_END): a sentence a few characters over with
    none of them was refused, a retry each time (#365). When a piece is over `limit` still, it is cut between its
    words. Only when no cut fits, for a single word over `limit`, is it refused, by the first refusal, as it would go
    out (check_sentence)."""
    try:
        return pack(SENTENCE_END.split(sentence), limit)
    except cli.ColonyError as refused:
        soft = [piece for part in SENTENCE_END.split(sentence) for piece in SOFT_END.split(part)]
        if len(soft) > 1 and " " not in soft[0]:  # never cut off the line's kind word alone, as "start:" or "done,"
            soft[:2] = [f"{soft[0]} {soft[1]}"]
        try:
            return pack(soft, limit)
        except cli.ColonyError:
            pass
        # Last, a stretch still over the limit is cut between its words: one with no punctuation at all was refused,
        # a retry each time (#406). Only a single word over the limit, such as a long link, is refused still.
        width = limit - len(CONTINUED)
        words = [chunk for piece in soft
                 for chunk in (textwrap.wrap(piece, width, break_long_words=False, break_on_hyphens=False)
                               if len(CONTINUED + piece) > limit else [piece])]
        if len(words) > 1 and " " not in words[0]:  # the kind word stays with what follows it, as above
            words[:2] = [f"{words[0]} {words[1]}"]
        try:
            return pack(words, limit)
        except cli.ColonyError:
            raise refused from None


def pack(parts: list[str], limit: int) -> list[str]:
    """`parts` joined by spaces into pieces of at most `limit`, packed greedily, each after the first opening with
    CONTINUED, or [] when they fit in one; a part alone over `limit` is refused (check_sentence)."""
    pieces, current = [], ""
    for part in parts:
        joined = f"{current} {part}" if current else part
        if len(joined) <= limit:
            current = joined
            continue
        if not current or len(CONTINUED + part) > limit:
            check_sentence(CONTINUED + part if current else part, limit)
        pieces.append(current)
        current = CONTINUED + part
    pieces.append(current)
    return pieces if len(pieces) > 1 else []


def check_sentence(sentence: str, limit: int = MAX_LINE, whole: bool = True) -> None:
    """Refuse an empty sentence, or, when `whole`, one over `limit` characters, naming the limit and showing the
    sentence cut at it, so the sender sees what fits; a longer note travels as an attached file. post and say only
    get here for a single sentence, since they cut several at their ends first (split_lines)."""
    if not sentence:
        raise cli.ColonyError("a line holds one sentence, and this one is empty")
    if whole and len(sentence) > limit:
        raise cli.ColonyError(f"a line holds one sentence of at most {limit} characters, and this one has "
                              f"{len(sentence)}, so cut {len(sentence) - limit} or end a sentence (. ? ! ;) within "
                              f"each {limit}, or send the rest with --attach <file>; cut at {limit}: "
                              f"{sentence[:limit]}…")  # within improve.LINE_MAX before the quote, logged as <text>


def cut_line(text: str, limit: int, what: str) -> str:
    """A one-line field kept, not refused, when it is over `limit` characters: cut at the limit, ending in …, with
    a note on stderr saying so (#332, #334, #344, #346). A refusal there cost the session a retry each time."""
    if len(text) <= limit:
        return text
    print(f"{cli.NAME}: {what} has {len(text)} characters, over its {limit}, so it is kept cut at {limit}",
          file=sys.stderr)
    return text[:limit - 1].rstrip() + "…"


def checked(line: str, sentence: str) -> str:
    """The line, once its sentence passes check_sentence; what Colony wraps around the sentence doesn't count."""
    check_sentence(sentence)
    return line


def person_warning(config: dict, to: str, said: list[str], code: int = 0) -> int:
    """After a line went out, the plain-words check (plain.warn) on the sentences of one for a person, `@login` or
    `@all`, printed as a warning beside it and never a stop; then `code`, the post's own exit code."""
    if to.startswith("@"):
        from colony import plain

        plain.warn(config, " ".join(said))
    return code


def keep_for_later(config: dict, to: str, body: str, card: int | None, lines: list[str], error: RateLimited) -> bool:
    """A comment GitHub's rate limit held up, kept in the outbox for issue `card`, or the coordination issue or board
    when None (guards.keep_in_outbox), instead of refused: the next wait poll or hook run on this computer posts it,
    so the sender has nothing to send again (#323). A kept stop still ends the starts it stops. Returns True."""
    from colony import guards, messages

    guards.keep_in_outbox(config, to, body, card)
    if re.match(r"\s*(for \S+: )?stop:", without_note(body), re.IGNORECASE):
        messages.forget_starts(config, to)
    for line in lines:
        print(f"kept {line}")
    print(f"{cli.NAME}: {error}, so the comment waits in the outbox, and the next wait poll or hook run on this "
          f"computer posts it; send nothing again", file=sys.stderr)
    return True


def say(config: dict, args) -> int:
    """`colony say <lead-name|@login|@all> "<sentence>"`: post a line for another lead, or for a person's lead, on the
    coordination issue, or on the board in hack mode (transport.send). Lead-to-lead talk is free text under MAX_LINE
    characters, and waits for the other lead's digest unless --urgent starts it with `urgent:`. Before it posts on
    the coordination issue, the issue rotates when it is full (tidy.keep_short)."""
    from colony import tidy, transport

    from colony import messages

    if os.environ.get(cli.SESSION_ENV, "").lower() != cli.LEAD:
        raise cli.ColonyError("say is for leads: a builder posts its line on its card, for its lead")
    transport.check_transport(config)
    me, to, said = lead_name(config, args), args.to.lower(), sentences(args, messages.max_line(config))
    if getattr(args, "urgent", False):
        said = [sentence if CANT_WAIT.match(sentence) else f"urgent: {sentence}" for sentence in said]
    if to.startswith("@"):
        check_mention(config, to, person_logins(config, cli.person_of(config, args)), me)
    elif not cli.lead_named(to) and cli.SESSION_NAME.fullmatch(to) and to != ALL \
            and not messages.known_lead(config, to):
        raise cli.ColonyError(f"say is for another lead, such as sam-lead, or @login; for one of your helpers, use "
                              f"{cli.NAME} post {to} (you are {me})")
    elif to == ALL:
        to = f"@{ALL}"
    elif to == me or not cli.SESSION_NAME.fullmatch(to):
        raise cli.ColonyError(f"say needs another lead's name, such as sam-lead, or @login (you are {me})")
    said = messages.check_lines(config, args, cli.LEAD, me, to, said)
    lines = [compose(to, sentence, me) for sentence in said]
    if getattr(args, "dry_run", False):
        code = dry_post(lines, f"#{board_number(config)}" if hack(config) else "the coordination issue")
        return person_warning(config, to, said, code)
    if getattr(args, "private", False):
        from colony import private

        code = private.send(config, to, lines, me, attached=messages.attached(config, args))
        return person_warning(config, to, said, code)
    body = messages.body(config, args, "\n".join(lines), me, starts=False)
    try:
        if not hack(config):
            tidy.keep_short(config, coordination_issue(config["project"]["repo"], config["project"]["name"]))
        number = transport.send(config, to, body)  # one comment: every line goes out, or none does
    except RateLimited as e:
        keep_for_later(config, to, body, None, lines, e)
        return person_warning(config, to, said)
    for line in lines:
        print(f"#{number} {line}")
    messages.after_post(config, args, number, to, "the board" if hack(config) else "the coordination issue")
    return person_warning(config, to, said)


def post(config: dict, args) -> int:
    """`colony post [<card>] <to> "<sentence>" [--urgent]`: post `for <to>: <sentence> (from $COLONY_SESSION)` on the
    card through transport.send, with `urgent:` first for --urgent. Builders and the lead post every card line so.
    `<to>` may be `@<login>`, for that person's lead, or `@all`, which needs a card outside hack mode.

    With no card, the line is cardless: a lead hands small work to a helper as one start line, and the helper answers
    it, done included, on the coordination issue, which every wait reads. Its done names the branch, which `colony
    batch --card <branch>` and `colony stats --card <branch>` take with no card number (cards.cardless_card).

    In hack mode the line goes to the board, so the card is optional and named after the sentence as `(#<card>)`, the
    lead signs as `<person>-lead`, and a builder's `lead` means its own person's lead.

    A line has a kind (tidy.check_kind): a helper sends done, took:, question:, blocked: or urgent:, and the lead
    sends its helpers start:, answer: or urgent:. The lead's line for another lead or a person is free text. A helper's `done`
    also moves its card to In review on the board (in_review), and carries the branch's changed files, from its diff
    against the base (cards.done_files), and then the helper takes its lead's next ready card itself and posts one
    `took:` line on it (cards.take_next). `--withdraw <comment>` takes a line back instead (withdraw)."""
    from colony import tidy, transport

    me = os.environ.get(cli.SESSION_ENV, "").lower()
    if not me:
        raise cli.ColonyError(f"set {cli.SESSION_ENV} to this session's name, such as lead")
    transport.check_transport(config)
    if getattr(args, "withdraw", None) is not None:
        return withdraw(config, args, me)
    if getattr(args, "to", None) is None:
        raise cli.ColonyError(f'post needs who the line is for and a sentence: {cli.NAME} post [<card>] <name> '
                              '"<sentence>", or --withdraw <comment>')
    from colony import messages

    on_board, card = hack(config), getattr(args, "card", None)
    # a named lead signs with its name, which its helpers take lines from; so does every lead on the hack board
    sender = lead_name(config, args) if me == cli.LEAD and (on_board or named()) else me
    to, said = args.to.lower(), given_sentences(args)
    to = f"@{ALL}" if to == ALL else to  # `all` is everyone, as @all is
    own_lead = to == cli.LEAD  # `lead` is always the sender's own lead, whatever name it goes by
    if to.startswith("@"):
        own = person_logins(config, cli.person_of(config, args)) if me == cli.LEAD else frozenset()
        check_mention(config, to, own, me)
    else:
        if own_lead and (on_board or (me != cli.LEAD and named())):
            to = lead_name(config, args)  # a helper's `lead` is its own lead, by name, so no other lead takes it
        if not cli.SESSION_NAME.fullmatch(to) or to in (me, sender) or to.isdigit():
            raise cli.ColonyError(f"post needs another session's name, such as lead or builder-2, or @login "
                                  f"(you are {me})")
    cardless = card is None and not on_board
    if cardless and to.startswith("@"):
        raise cli.ColonyError(f'post needs the card first for @login or @all: {cli.NAME} post <card> {to} '
                              f'"<sentence>", or a lead\'s {cli.NAME} say {to} "<sentence>"')
    if args.urgent:
        said = [sentence if CANT_WAIT.match(sentence) else f"urgent: {sentence}" for sentence in said]
    said = [tidy.with_kind(me == cli.LEAD, to, sentence) for sentence in said]
    lines = split_lines(said, messages.max_line(config))  # an empty or too long sentence is refused first
    for sentence in said:  # each line of a comment is read on its own, so each sentence names its kind
        tidy.check_kind(me == cli.LEAD, to, sentence)
    said = lines
    said = messages.check_lines(config, args, me, sender, to, said, own_lead=own_lead)
    on = getattr(args, "on", None)
    if not to.startswith("@"):  # two live helpers with one name: never guess which one the line is for
        from colony import presence

        presence.check_unique(config, [to], f'{cli.NAME} post {"" if card is None else f"{card} "}<name> "…"', on,
                              known=True)
    about = f" (#{card})" if on_board and card is not None else ""
    from colony import cards

    shown, shots, unchecked = "", getattr(args, "shots", None) or [], ""
    helper_done = me != cli.LEAD and card is not None and not on_board and any(DONE.match(s) for s in said)
    if helper_done and (shots or cards.ui_paths(config)):
        # A UI card's done line carries its screenshots, checked before anything is sent. The card is read from
        # GitHub only here, so a project with no [gate] ui_paths sends a done line with no --shots as before.
        try:
            found = gh("issue", "view", str(card), "--repo", config["project"]["repo"], "--json", "body")
        except GhError as e:
            if shots:  # screenshots are checked against the card's body, so they wait until it can be read
                raise
            # With no --shots, a GitHub hiccup never stops a done line: it goes with a note that the check didn't run
            print(f"warning: could not read #{card} from GitHub, so its done line goes without the UI card check: "
                  f"{e}", file=sys.stderr)
            found, unchecked = None, UI_UNCHECKED
        if found is not None:
            shown = cards.ui_done(config, int(card), json.loads(found or "{}").get("body") or "", shots,
                                  save=not getattr(args, "dry_run", False))
    elif shots:
        raise cli.ColonyError("--shots goes on a helper's done line on its card")
    lines = [compose(to, sentence + about + (unchecked if DONE.match(sentence) else ""), sender) for sentence in said]
    if getattr(args, "dry_run", False):
        where = f"#{board_number(config)}" if on_board else "the coordination issue" if cardless else f"#{card}"
        return person_warning(config, to, said, dry_post(lines, where))
    starts = me == cli.LEAD and not to.startswith("@") and any(START.match(sentence) for sentence in said)
    if starts and card is not None and not on_board:
        # a start hands the card out: one with no size, or one still waiting, is refused, before anything is sent
        found = gh("issue", "view", str(card), "--repo", config["project"]["repo"], "--json", "body")
        cards.refuse_unsized(config, int(card), json.loads(found or "{}").get("body") or "")
        cards.refuse_waiting(config, int(card), json.loads(found or "{}").get("body") or "", lead=True)
        warn_take(config, int(card), json.loads(found or "{}").get("body") or "", to, args)
    from colony import hosting  # a card [placement] keeps off the helper's system goes to another helper

    if starts and card is not None and not on_board and hosting.placement(config):
        hosting.check_start(config, int(card), to, lead_name(config, args))
    text = "\n".join(lines)
    if me != cli.LEAD and not on_board and any(DONE.match(sentence) for sentence in said):
        # a helper's done line carries its branch's changed files, read from its diff
        text = cards.done_files(config, card, text)
    body = messages.body(config, args, text, sender, starts=starts, on=on, shown=shown)
    # One comment: every line goes out, or none does. A cardless line goes on the coordination issue (transport.send).
    try:
        number, kept = transport.send(config, to, body, card=None if on_board else card), False
    except RateLimited as e:
        if starts:  # a start's acknowledgement is tracked by its comment, which a kept start has none of yet
            raise
        number, kept = None, keep_for_later(config, to, body, None if on_board else card, lines, e)
    if not kept:
        for line in lines:
            print(f"#{number} {line}")
        where = "the board" if on_board else "the coordination issue" if cardless else f"card #{number}"
        messages.after_post(config, args, number, to, where, body=body, cardless=cardless)
    if starts and card is not None and not on_board and not kept:
        from colony import improve

        improve.task_again(config, int(card), to)  # a new round on a done card runs again, and waits on no batch
    if me != cli.LEAD and (card is not None or (cardless and not kept)):
        # a helper that posts on its card acted on that card's start line, and one that answers a cardless start on
        # the coordination issue acted on the starts shown to it from there
        session_acted(config, int(number if cardless else card))
    if me != cli.LEAD and card is not None and not kept and any(DONE.match(sentence) for sentence in said):
        in_review(config, card)  # a kept done skips it: the board would meet the same rate limit
    if me != cli.LEAD and any(DONE.match(sentence) for sentence in said):
        from colony import watch

        watch.note_done(config, card, to)  # it now waits for its next card, on purpose
        if card is not None and not kept and own_lead and cards.takes_next(config):  # it takes its lead's next card
            try:
                took = cards.take_next(config, me, lead_name(config, args).lower(), int(card))
                if took == "":  # p35: with nothing ready here, it moves to a lead with work, keeping its session
                    took = cards.move_to_work(config, me, lead_name(config, args).lower(), int(card))
            except (cli.ColonyError, GhError, OSError, ValueError, KeyError) as e:
                took = None
                print(f"no next card taken: {e}; your lead hands you one", file=sys.stderr)
            if took is not None:
                print(took or "Nothing of your lead's is ready: wait for its next start line.")
    return person_warning(config, to, said)


def withdrawn(body: str, sender: str) -> tuple[str, list[str]]:
    """A comment's body with `withdrawn: ` before each line `sender` signed, after a board post's prefix, and those
    lines. Its attached file and its sender's note stay as they are."""
    cut = ATTACHMENT.search(body)
    end = cut.start() if cut else len(without_note(body))
    lines, taken_back = [], []
    for raw in body[:end].splitlines(keepends=True):
        text = MARKUP.sub("", PREFIX.sub("", MARKUP.sub("", raw)))
        signed = SIGNED.search(text)
        if signed and signed[1].lower() == sender and not text.startswith(WITHDRAWN):
            head = PREFIX.match(raw)
            at = head.end() if head else len(raw) - len(raw.lstrip())
            raw = raw[:at] + WITHDRAWN + raw[at:]
            taken_back.append(text)
        lines.append(raw)
    return "".join(lines) + body[end:], taken_back


def withdraw(config: dict, args, me: str) -> int:
    """`colony post --withdraw <comment>`: take back the lines of an issue comment that this session signed. Each
    gets `withdrawn: ` before it, so no wait takes it from then on, and a start among them goes again no more: the
    lead's wait stops sending it, and a copy it already sent again is taken back too. A wait that printed a line
    before showed it already: send a line that corrects it."""
    from colony import messages

    sender = lead_name(config, args) if me == cli.LEAD and (hack(config) or named()) else me
    if getattr(args, "to", None) is not None:
        raise cli.ColonyError(f"--withdraw takes the comment's number alone: {cli.NAME} post --withdraw <comment>")
    repo, project, number = config["project"]["repo"], config["project"]["name"], int(args.withdraw)
    found = json.loads(gh("api", f"repos/{repo}/issues/comments/{number}") or "{}")
    card = str(found.get("issue_url", "")).rsplit("/", 1)[-1]
    body, lines = withdrawn(found.get("body") or "", sender)
    if not lines:
        raise cli.ColonyError(f"comment {number} holds no line {sender} signed that isn't withdrawn already")
    name = state_name(me)
    starts = messages.read_starts(project, name)
    texts = {item.get("text") for item in starts if item["comment"] == number}
    copies = [item["comment"] for item in starts
              if item["comment"] != number and str(item.get("card")) == card and item.get("text") in texts]
    gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{number}", "-f", f"body={body}")
    for line in lines:
        print(f"#{card} {WITHDRAWN}{line}")
    for copy in copies:  # the same start the lead's wait sent again, in a comment of its own
        again = json.loads(gh("api", f"repos/{repo}/issues/comments/{copy}") or "{}")
        body, lines = withdrawn(again.get("body") or "", sender)
        if lines:
            gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{copy}", "-f", f"body={body}")
            print(f"#{card} {WITHDRAWN}{lines[0]} (sent again in comment {copy})")
    messages.drop_starts(project, name, lambda item: item["comment"] == number or item["comment"] in copies)
    return 0


def read_private(config: dict, args) -> int:
    """`colony private`: the private lines for this session (private.read)."""
    from colony import private

    return private.read(config, args)


def board_number(config: dict) -> str:
    """The hack board's issue number from colony.toml, for a dry run, which reads nothing from GitHub."""
    return str(config.get("messages", {}).get("board", "?"))


def dry_post(lines: list[str], where: str) -> int:
    """A dry run's output: the lines a post or say would send, and where, with nothing posted."""
    for line in lines:
        print(f"dry run, nothing posted: {where} {line}")
    return 0


def warn_take(config: dict, card: int, body: str, helper: str, args=None, lead: str = "") -> None:
    """Before a lead's `start:` line goes out, warn the lead on stderr when its helper's `colony take` would refuse
    the card by its folders (folders.take_refusal), with the command that clears it, so the lead runs that first
    instead of waiting on the helper's question. The lead is `lead`, else this session's (lead_name).

    It makes no call to GitHub, since every start line would pay for one: it reads this computer's leads and the
    clone's registry (presence.local), which hold the lead's own folders and borrows. So it warns only a lead with
    folders of its own; the rest of the repo's holder needs every lead's statuses, and gets no warning. A path another
    computer's lead holds reads as free there, so the command it names may be `claim --add` where take's names
    `borrow`. It never stops the line."""
    from colony import folders, presence

    try:
        lead = lead or lead_name(config, args)
        alive = folders.local_view(presence.local(config))
        me = folders.view_of(alive, lead)
        if me is None or not me.folders:
            return
        why = folders.take_refusal(config, alive, lead, card, body, helper)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError):
        return
    if why:
        print(f"warning: {helper}'s `{cli.NAME} take {card}` will refuse it: {why}", file=sys.stderr)


def in_review(config: dict, card: int) -> None:
    """Move a card a helper just posted `done` on to In review, which stamps its Last update, so the lead's stale
    check never raises a finished card. The line is already out, so a board that fails says so on stderr alone."""
    if not config.get("features", {}).get("board", True):
        return
    from colony import board

    try:
        board.set_fields(config, card, [("Status", "In review")])
    except (cli.ColonyError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"{cli.NAME} post: the line went out, and #{card} stays as it was on the board: {e}", file=sys.stderr)


class PostWords(argparse.Action):
    """post's words: a card number first when the first word is one, such as 41 or #41, then who the line is for,
    then one or more sentences. Read here rather than as an optional positional, which took a name such as
    sam-main-lead for a card and failed."""

    def __call__(self, parser, namespace, values, option_string=None):
        words = list(values)
        if not words:  # --withdraw takes no words; post refuses none without it
            namespace.card = namespace.to = namespace.sentence = None
            return
        card = int(words.pop(0).lstrip("#")) if words and re.fullmatch(r"#?\d+", words[0]) else None
        if len(words) < 2:
            parser.error(f'post needs who the line is for and a sentence: {cli.NAME} post [<card>] <name> '
                         '"<sentence>" ["<sentence>" ...]')
        namespace.card, namespace.to = card, words[0]
        namespace.sentence = words[1] if len(words) == 2 else words[1:]


def card_number(value: str) -> int:
    """Check a card value, such as 41 or #41, and return its number."""
    if not value.lstrip("#").isdigit():
        raise argparse.ArgumentTypeError(f"{value!r} is not a card number, such as 41")
    return int(value.lstrip("#"))


def card_numbers(value: str) -> list[int]:
    """Check a --waiting-on value, card numbers such as 1251,1252, and return them; "" clears the list."""
    parts = [part.strip().lstrip("#") for part in value.split(",") if part.strip()]
    if not all(part.isdigit() for part in parts):
        raise argparse.ArgumentTypeError(f"{value!r} is not card numbers, such as 1251,1252")
    return [int(part) for part in parts]


def add_commands(sub, wait_parser) -> None:
    """cli.py's route to this module: wait's --waiting-on, the `say` and `post` commands, and `gh-calls`."""
    add_gh_calls(sub)
    wait_parser.add_argument("--waiting-on", type=card_numbers, metavar="N,N",
                             help="the lead: the cards the batch waits on, whose done lines come at once; with none, every done comes at once")
    wait_parser.add_argument("--follow", action="store_true",
                             help="keep running: print each line as it comes, flushed, instead of exiting after the "
                                  "first; run it where your agent tool streams a command's output")
    p = sub.add_parser("say", help="a lead: post a line for another lead on the coordination issue (the board in "
                                   "hack mode)")
    p.add_argument("to", metavar="lead-name", help="the other lead, such as sam-lead, or @login for that person's "
                                                   "lead, or @all")
    p.add_argument("sentence", nargs="+", help=f"one sentence of at most {MAX_LINE} characters, or several, each "
                                               "its own line, which go out together in one comment")
    p.add_argument("--urgent", action="store_true",
                   help="start the sentence with urgent:, so the other lead gets it at once instead of in its digest")
    p.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS,
                   help="print the lines it would post, and post nothing")
    p.add_argument("--private", action="store_true",
                   help="on a public repo, post on the private board in [messages] private_repo, with a pointer alone "
                        "on the public board: for a security finding, a key's whereabouts, or anything not for strangers")
    line_options(p)
    p.set_defaults(run=say)
    p = sub.add_parser("private", help="a lead: print the private lines for this session that colony hasn't shown yet")
    p.set_defaults(run=read_private)
    p = sub.add_parser("post", help="post a line for another session on a card (the board in hack mode), through "
                                    "the transport")
    p.add_argument("words", nargs="*", action=PostWords, metavar="[card] name sentence",
                   help="the card's number, such as 41, or none for small work handed out with no card, whose lines "
                        "go on the coordination issue; who the line is for, such as "
                        "lead or builder-2, or @login for that person's lead, or @all; then one sentence of at most "
                        f"{MAX_LINE} characters, or several, each its own line, which go out together in one comment")
    p.add_argument("--urgent", action="store_true", help="start the sentence with urgent:, so it can't wait")
    p.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS,
                   help="print the lines it would post, and post nothing")
    p.add_argument("--withdraw", type=int, metavar="COMMENT",
                   help="take back the lines you signed in this comment, by its number, so no wait takes them and a "
                        "start in it goes again no more")
    p.add_argument("--on", metavar="COMPUTER",
                   help="the computer of the helper the line is for, when two live helpers share its name: only that "
                        "one's wait takes it")
    p.add_argument("--shots", nargs="+", metavar="FILE",
                   help="a UI card's screenshots on its done line, each named by its width and theme, such as "
                        "list-desktop-light.png: one at desktop and phone, in light and dark, saved on card/<n>")
    line_options(p)
    p.set_defaults(run=post)


def line_options(p) -> None:
    """The options `post` and `say` share: an attached file, a nudge, and a name no session has yet."""
    p.add_argument("--attach", metavar="FILE",
                   help="attach a file's text under the line, folded, so a long note travels on GitHub to every "
                        "computer; - reads it from stdin")
    p.add_argument("--nudge", action="store_true",
                   help="also type a short pointer into the recipient's cmux workspace on this computer, and check it "
                        "was submitted ([messages] nudge sets when it happens by itself)")
    p.add_argument("--allow-unknown", action="store_true",
                   help="send to a name no live or registered session has, such as a helper opening right now")
    p.add_argument("--public", action="store_true",
                   help="attach the file though the repo is public, so anyone can read it: only when your person "
                        "says it may be public")
