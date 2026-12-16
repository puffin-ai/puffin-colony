"""Who is alive, across people and computers: each lead's and helper's one status comment, and `colony who`.

Each lead and each helper with a lead's name ($COLONY_LEAD) keeps one status comment on the coordination issue, or on
the board in hack mode. It holds the session's name, kind, lead, person, computer, account, its accounts' room and
its folders, as readable lines plus a hidden JSON copy that `read` parses. Its `colony wait` edits that comment in
place at most every STATUS_EVERY seconds, and never adds a second one (keep). A status older than STATUS_STALE counts
as gone. A lead from before lead names, with no status, shows through its heartbeat on this computer
(wait.heartbeat_path).

The lead registry keeps each lead's person and claimed folders: a lead claims its folders with `colony claim`, which
refuses folders a live lead already holds. One clone keeps it in one file every worktree of it shares, and each lead's
status carries its folders, whether it holds the rest of the repo, and its loans and borrows to every computer
(folders.py). One lead with no folders holds the rest of the repo.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from colony import cli
from colony.wait import LEAD_ENV

STATUS_EVERY = 5 * 60  # a status comment is edited in place this often
STATUS_STALE = 15 * 60  # three missed edits: the session counts as gone
STATUS_KEEPALIVE = 10 * 60  # a status with nothing new is still edited this often, well inside STATUS_STALE
STATUS_SPREAD = 60  # each name edits up to this many seconds after STATUS_EVERY, so sessions don't write as one
CLOCK_FIELDS = {"at", "comment", "active", "waiting_since"}  # what changes with the clock alone, not with the work
MARK = f"{cli.NAME}-status"
HIDDEN = re.compile(rf"<!--\s*{MARK}\s+(\{{.*?\}})\s*-->", re.S)
STREAM = re.compile(r"[a-z0-9][a-z0-9-]*")
COMPUTER_ENV = f"{cli.NAME.upper()}_COMPUTER"  # names this computer for a test host run beside a lead


@dataclass
class Status:
    """One session as its status, or its heartbeat, shows it."""

    name: str
    kind: str  # "lead", "helper", or "host", a computer `colony host` keeps reporting
    person: str = ""
    lead: str = ""  # a helper's lead
    computer: str = ""
    account: str = ""
    room: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    at: float = 0.0  # Unix time of the last update
    work: str = ""  # a helper's folder, from its transcript (watch.activity)
    branch: str = ""  # the branch checked out there
    waiting: str = ""  # the tool call its session waits on for an answer, such as Bash, or ""
    waiting_since: float = 0.0
    rest: bool = False  # a lead that holds the rest of the repo
    since: float = 0.0  # when the lead claimed its folders; 0 for a lead from before this field
    active: float = 0.0  # when the lead's own session last acted, which tells a silent lead (folders.silent); 0 unknown
    lent: list[dict] = field(default_factory=list)  # a lead's loans: {to, paths, cards}
    borrowed: list[dict] = field(default_factory=list)  # what a lead borrowed: {from, paths, cards}
    comment: int | None = None  # the status comment's id, when it came from one
    watch: dict = field(default_factory=dict)  # its intent, last report, activity and helper agents (watch.published)
    host: dict = field(default_factory=dict)  # a host's room: os, cores, load, memory, helper cap, helpers, accounts


def computer() -> str:
    """This computer's short name, such as anas-laptop, or $COLONY_COMPUTER's, which runs a test host beside a lead on
    one computer."""
    if given := clean_text(os.environ.get(COMPUTER_ENV), HOST):
        return given
    return platform.node().split(".")[0][:60] or "this computer"


def lead_of(name: str, person: str, stream: str) -> str:
    """A lead's name, `<person>-<stream>-lead`, such as ana-engine-lead."""
    if not STREAM.fullmatch(stream):
        raise cli.ColonyError(f"{stream!r} is not a stream name: use lowercase letters, digits and dashes")
    return f"{person.lower()}-{stream}-{cli.LEAD}"


def orchestrator_of(person: str, area: str = "") -> str:
    """An orchestrator's name, `<person>-<area>-orchestrator`, such as ana-marketing-orchestrator, or with no area the
    person's plain `<person>-orchestrator`."""
    if area and not STREAM.fullmatch(area):
        raise cli.ColonyError(f"{area!r} is not an area name: use lowercase letters, digits and dashes")
    return f"{person.lower()}-{area}-{cli.ORCHESTRATOR}" if area else f"{person.lower()}-{cli.ORCHESTRATOR}"


def held_text(status: Status) -> str:
    """What a lead holds, in words: its folders, the rest of the repo, or no folders for an orchestrator."""
    if status.folders:
        return ", ".join(status.folders)
    if cli.orchestrator_named(status.name):
        return "no folders, as an orchestrator"
    return "the rest of the repo" if status.rest or not status.since else "none"


def body(status: Status) -> str:
    """A status comment: readable lines for people, and the hidden JSON copy `read` parses. It addresses no one, so
    no wait takes a line from it."""
    if status.kind == "host":
        return host_body(status)
    when = datetime.fromtimestamp(status.at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    held = held_text(status)
    lent, borrowed = status.lent[:GRANT_MAX], status.borrowed[:GRANT_MAX]  # what every reader keeps
    lines = [f"**{status.name}** ({status.kind}" + (f" of {status.lead}" if status.lead else "") + ") status",
             f"- person {status.person}, computer {status.computer}, account {status.account}",
             f"- folders: {held}",
             *[f"- lends {', '.join(g['paths'])} to {g.get('to')} for {cards(g)}" for g in lent],
             *[f"- borrowed {', '.join(g['paths'])} from {g.get('from')} for {cards(g)}" for g in borrowed],
             f"- room: {'; '.join(status.room) or 'no reading'}",
             f"- updated {when}, edited in place every {STATUS_EVERY // 60} minutes"]
    from colony import watch

    if doing := watch.readable(status.watch, status.at):
        lines.insert(4, f"- doing: {doing}")
    data = {key: value for key, value in vars(status).items() if key != "comment"} | {"lent": lent, "borrowed": borrowed}
    return "\n".join(lines) + f"\n\n<!-- {MARK} {json.dumps(data, separators=(',', ':'))} -->"


def cards(grant: dict) -> str:
    """A grant's cards, such as #12, #14."""
    return ", ".join(f"#{card}" for card in grant.get("cards", [])) or "no card"


def host_body(status: Status) -> str:
    """A host's status comment: its computer's room and its accounts' room, readable, then the hidden JSON copy."""
    when = datetime.fromtimestamp(status.at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"**{status.name}** (host) status",
             f"- person {status.person}, computer {status.computer}, {room_line(status.host)}",
             f"- accounts: {'; '.join(status.room) or 'no reading'}",
             f"- updated {when}, edited in place every {STATUS_EVERY // 60} minutes"]
    data = {key: value for key, value in vars(status).items() if key != "comment"}
    return "\n".join(lines) + f"\n\n<!-- {MARK} {json.dumps(data, separators=(',', ':'))} -->"


def room_line(host: dict) -> str:
    """A host computer's room in words, such as `windows, 8 cores, load 1.2, 9.5 GB memory free, helpers 1 of 4
    (builder-3), 3 more now`."""
    load = "unknown" if host.get("load") is None else f"{host['load']:.1f}"
    memory = "unknown" if host.get("free_memory_gb") is None else f"{host['free_memory_gb']:.1f} GB"
    helpers = host.get("helpers", [])
    busy = f", busy: {'; '.join(host['why'])}" if host.get("busy") and host.get("why") else \
        (", busy" if host.get("busy") else "")
    return (f"{host.get('os') or 'unknown system'}, {host.get('cores', '?')} cores, load {load}, {memory} memory free, "
            f"helpers {len(helpers)} of {host.get('max_helpers', '?')}" + (f" ({', '.join(helpers)})" if helpers else "")
            + f", {host.get('open_now', 0)} more now{busy}")


OS_NAMES = ("windows", "darwin", "linux")


def clean_host(given) -> dict:
    """A host's room from a comment anyone could write: each field its type or dropped, text one short line."""
    if not isinstance(given, dict):
        return {}
    found: dict = {"os": value if (value := clean_text(given.get("os"))) in OS_NAMES else ""}
    for key in ("cores", "max_helpers", "open_now", "tests_free"):
        value = given.get(key)
        found[key] = value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10_000 else 0
    for key in ("load", "free_memory_gb"):
        value = given.get(key)
        found[key] = None if value is None else clean_number(value)
    found["busy"] = given.get("busy") is True
    found["env_file"] = given.get("env_file") if isinstance(given.get("env_file"), bool) else None
    if isinstance(given.get("areas"), dict):  # none from a host before [checks] probes: what it can install is unknown
        found["areas"] = {name: able for name, able in list(given["areas"].items())[:LIST_MAX]
                          if isinstance(able, bool) and re.fullmatch(r"[\w.-]{1,64}", str(name))}
    found["why"] = [text for item in (given.get("why") if isinstance(given.get("why"), list) else [])[:LIST_MAX]
                    if (text := clean_text(item))]
    found["helpers"] = [name for item in (given.get("helpers") if isinstance(given.get("helpers"), list) else [])
                        [:LIST_MAX] if cli.SESSION_NAME.fullmatch(name := clean_text(item).lower())]
    accounts = []
    for item in (given.get("accounts") if isinstance(given.get("accounts"), list) else [])[:LIST_MAX]:
        if isinstance(item, dict) and (name := clean_text(item.get("name"))):
            accounts.append({"name": name, "room": clean_text(item.get("room")), "at": clean_number(item.get("at"))})
    found["accounts"] = accounts
    return found


def hosts(alive: list[Status]) -> list[Status]:
    """The live hosts among the statuses: computers `colony host` keeps reporting, each with its room."""
    return [status for status in alive if status.kind == "host"]


def polling_here(project: str, now: float | None = None) -> list[str]:
    """The helpers whose wait on this computer polled within STATUS_STALE, by their wait's state file: a helper that
    runs here, whatever its status comment shows."""
    from colony import wait

    now = time.time() if now is None else now
    folder = wait.state_path(project, cli.LEAD).parent
    found = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if cli.lead_named(path.stem) or not cli.SESSION_NAME.fullmatch(path.stem):
            continue
        state = wait.read_json(path, None)
        polled = state.get("polled_at") if isinstance(state, dict) else None
        if isinstance(polled, (int, float)) and now - polled < STATUS_STALE:
            found.append(path.stem.lower())
    return found


def clashes(alive: list[Status], here: list[str] = (), computer_here: str = "") -> dict[str, list[str]]:
    """Each helper name two live helpers share, with the computers they run on: from the live helpers' statuses,
    each live host's helpers, and `here`, the helpers running on `computer_here` (polling_here). A status comment
    holds one session per name, so two same-named helpers show as one status and the other's host or wait."""
    seen: dict[str, dict[str, str]] = {}

    def add(name: str, where_: str) -> None:
        if name and where_:
            seen.setdefault(name.lower(), {}).setdefault(where_.lower(), where_)

    for status in alive:
        if status.kind == "helper":
            add(status.name, status.computer)
        elif status.kind == "host":
            for name in (status.host or {}).get("helpers") or ():
                add(str(name), status.computer)
    for name in here:
        add(name, computer_here)
    return {name: sorted(computers.values(), key=str.lower) for name, computers in sorted(seen.items())
            if len(computers) > 1}


def clashes_now(config: dict, alive: list[Status] | None = None) -> dict[str, list[str]]:
    """The helper names two live helpers share now (clashes), reading the statuses when `alive` is None, and this
    computer's polling waits. It notes what it found for known_clashes."""
    from colony import capacity, wait

    project = config["project"]["name"]
    if alive is None:
        alive = everyone(config)[0]
    found = clashes(alive, polling_here(project), computer())
    wait.write_json(capacity.state(project, "clashes"), {"at": time.time(), "found": found})
    return found


def known_clashes(config: dict, now: float | None = None) -> dict[str, list[str]]:
    """The shared helper names clashes_now found last on this computer, within STATUS_STALE: what the waits and
    `colony who` saw, read with no call to GitHub."""
    from colony import capacity

    now = time.time() if now is None else now
    held = capacity.read(config["project"]["name"], "clashes")
    at, found = held.get("at"), held.get("found")
    if not isinstance(at, (int, float)) or now - at >= STATUS_STALE or not isinstance(found, dict):
        return {}
    return {str(name): [str(c) for c in computers] for name, computers in found.items() if isinstance(computers, list)}


def clash_text(name: str, computers: list[str]) -> str:
    """Two live helpers share `name`, in words that name each computer."""
    return f"two live helpers are named {name}, on {' and '.join(computers)}"


def check_unique(config: dict, names: list[str], command: str, on: str | None, known: bool = False) -> None:
    """Refuse `command` for a helper name two live helpers share, when `on` names no computer: Colony never guesses
    which helper a line or a stop is for. With `on`, it must name one of their computers. `<name>` in `command`
    becomes the shared name. `known` takes what this computer found last (known_clashes) instead of reading the
    statuses, so a line goes out with no extra call to GitHub. Read from the statuses, a name means the session
    cli.session_meant finds among the live ones, so a window title such as puffin-builder-8 means builder-8 only when
    no live session has the longer name."""
    wanted = {name.strip().lower() for name in names}
    if all(cli.lead_named(name) for name in wanted):
        return
    try:
        if known:
            found = known_clashes(config)
        else:
            alive = everyone(config)[0]
            found = clashes_now(config, alive)
            live_names = {status.name.lower() for status in alive}
            wanted = {cli.session_meant(config["project"]["name"], name, live_names) for name in wanted}
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return  # the statuses can't be read: nothing to compare with, as before
    for name in sorted(wanted & set(found)):
        computers = found[name]
        if on is None:
            raise cli.ColonyError(f"{clash_text(name, computers)}, so {cli.NAME} won't guess which one: say which "
                                  f"computer with `{command.replace('<name>', name)} --on <computer>`, one of "
                                  f"{', '.join(computers)}")
        if on.lower() not in {c.lower() for c in computers}:
            raise cli.ColonyError(f"{clash_text(name, computers)}, and --on {on} is neither")


CLASH_EVERY = STATUS_EVERY  # a wait looks for two live helpers with one name this often


def clash_check(config: dict, me: str):
    """What a wait runs at each poll: every CLASH_EVERY after the first poll, an urgent line for each helper name two
    live helpers share, once until the computers sharing it change. A lead's wait flags every such name, a helper's
    its own. It never raises."""
    def check(waited: dict) -> list[str]:
        held = waited.setdefault("clashes", {})
        now = time.time()
        if "at" not in held:  # the first poll: the check starts one interval later, never in a short wait
            held["at"] = now
            return []
        if now - float(held["at"]) < CLASH_EVERY:
            return []
        held["at"] = now
        try:
            found = clashes_now(config)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            return []
        if not cli.lead_named(me):
            found = {name: computers for name, computers in found.items() if name == me.lower()}
        known = held.setdefault("known", {})
        lines = [f"urgent: {clash_text(name, computers)}: lines and stops for {name} need --on <computer> now; keep "
                 f"one and stop the other with `{cli.NAME} stop {name} --on <computer>`"
                 for name, computers in found.items() if known.get(name) != computers]
        held["known"] = found
        return lines
    return check


def host_name(name: str) -> str:
    """A host's status name, host-<computer> in lower case, such as host-serdar-pc."""
    return "host-" + re.sub(r"[^a-z0-9.-]+", "-", name.lower()).strip("-.")


TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,64}")  # a tool's name, such as Bash or mcp__x__y
HOST = re.compile(r"[A-Za-z0-9_.-]{1,60}")  # a computer's short name
TEXT_MAX, LIST_MAX = 200, 30
GRANT_MAX = 100  # a status's loans or borrows, newest first (folders.mine): the newest always reach every computer


def clean_text(value, pattern: re.Pattern | None = None) -> str:
    """A field from a comment anyone could write, as one short line, or "" when it isn't text or fails `pattern`:
    never a newline into a line a lead reads."""
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())[:TEXT_MAX]
    return value if pattern is None or pattern.fullmatch(value) else ""


def clean_number(value) -> float:
    """A time from a comment anyone could write, or 0.0 when it isn't a finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0.0
    return float(value)


def parse(text: str, comment: int | None = None) -> Status | None:
    """The status a comment holds, or None when it holds none or a broken one. On a public repo anyone can comment,
    so each field is checked: a wrong type falls back to its default, text is one short line, a tool or computer
    name keeps its pattern, and a name that isn't a session's drops the status."""
    found = HIDDEN.search(text or "")
    if not found:
        return None
    try:
        data = json.loads(found[1])
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        return None
    status = Status(clean_text(data["name"]), clean_text(data.get("kind")))
    if not cli.SESSION_NAME.fullmatch(status.name) or status.kind not in ("lead", "helper", "host"):
        return None
    for key in ("person", "lead", "account", "work", "branch"):
        setattr(status, key, clean_text(data.get(key)))
    status.computer, status.waiting = clean_text(data.get("computer"), HOST), clean_text(data.get("waiting"), TOOL)
    for key in ("room", "folders"):
        given = data.get(key)
        setattr(status, key, [text for item in (given if isinstance(given, list) else [])[:LIST_MAX]
                              if (text := clean_text(item))])
    status.at, status.waiting_since = clean_number(data.get("at")), clean_number(data.get("waiting_since"))
    status.since, status.active = clean_number(data.get("since")), clean_number(data.get("active"))
    status.rest = data.get("rest") is True
    status.lent, status.borrowed = clean_grants(data.get("lent"), "to"), clean_grants(data.get("borrowed"), "from")
    status.comment = comment
    from colony import watch

    status.watch = watch.clean(data.get("watch"))
    status.host = clean_host(data.get("host")) if status.kind == "host" else {}
    return status


def clean_grants(given, who: str) -> list[dict]:
    """A status's loans or borrows, from a comment anyone could write: each names a session, its paths as short lines,
    and its cards as whole numbers; any other entry drops. The newest GRANT_MAX count, which come first."""
    found = []
    for item in (given if isinstance(given, list) else [])[:GRANT_MAX]:
        if not isinstance(item, dict):
            continue
        name = clean_text(item.get(who)).lower()
        paths = [text for path in (item.get("paths") if isinstance(item.get("paths"), list) else [])[:LIST_MAX]
                 if (text := clean_text(path))]
        numbers = [card for card in (item.get("cards") if isinstance(item.get("cards"), list) else [])[:LIST_MAX]
                   if isinstance(card, int) and not isinstance(card, bool)]
        if cli.SESSION_NAME.fullmatch(name) and paths and numbers:
            found.append({who: name, "paths": paths, "cards": numbers})
    return found


CLEARED = re.compile(r"\A\*\*([\w.-]+)\*\* stopped: ")  # a status `colony stop` cleared (cleared_body)


def cleared_body(name: str, why: str) -> str:
    """The text a stopped session's status comment is cleared to: it says the session stopped and `why`, without the
    hidden copy, so no reader counts it as a status."""
    return (f"**{name}** stopped: {why}, so this status was cleared "
            f"on {computer()} at {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}")


def cleared(text: str) -> str:
    """The name of the session whose status a comment held before it was cleared (cleared_body), or ""."""
    found = CLEARED.match(text or "")
    return found[1].lower() if found and not HIDDEN.search(text) else ""


TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}  # GitHub's author_association for someone with access to the repo


def by_team(comment: dict, logins: frozenset[str]) -> bool:
    """Whether a comment's author is one of the team's logins; with none configured, whether GitHub says the author
    has access to the repo. Anyone else's comment never counts as a status."""
    if logins:
        return str((comment.get("user") or {}).get("login") or "").lower() in logins
    return comment.get("author_association") in TRUSTED


def by_person(config: dict, comment: dict, person: str) -> bool:
    """Whether a comment's author is one of `person`'s own logins, `[people.<person>] login` and `[people] logins`;
    never when colony.toml names none of theirs."""
    from colony import boot

    author = str((comment.get("user") or {}).get("login") or "").lower()
    return bool(author) and author in boot.person_logins(config, person.lower())


def where(config: dict, within: float = 600) -> int:
    """The issue the statuses live on: the board in hack mode, else the coordination issue, checked again when its
    last check is over `within` seconds old (wait.coordination_issue)."""
    from colony import tidy, wait

    if wait.hack(config):
        return tidy.board_now(config)  # the board's fresh issue, once it moved
    return wait.coordination_issue(config["project"]["repo"], config["project"]["name"], within=within)


def issue_comments(repo: str, number: int) -> list[dict]:
    """Every comment on one issue, oldest first. With no call when it can: this computer's last whole read of the
    issue, with what changed on it since from the waits' shared copy of the repo's comments (wait.copy_since), which
    says so only when it holds every change since that read. Else the issue is read whole, and kept for the next
    reader as of a time early enough for its read copy and the two clocks (wait.OPEN_MARGIN). The statuses, the
    hosts' requests and replies, and the moved notes are read this way, every minute or so from several checks of
    each session, which made the paginated read of the coordination issue one of the commonest calls. gh prints one
    comment per line (`--jq '.[]'`), each a whole JSON object, so no text inside a comment, such as a board post's
    "[Ana's Claude] [merged]", can cut the reading."""
    from colony import wait

    path = wait.copy_path(repo, f"-issue-{number}")
    kept = wait.read_json(path, None) if wait.SHARED_POLL else None
    if isinstance(kept, dict) and isinstance(kept.get("since"), str) and isinstance(kept.get("comments"), list):
        changed = wait.copy_since(repo, kept["since"])
        if changed is not None:
            by_id = {comment["id"]: comment for comment in kept["comments"]
                     if isinstance(comment, dict) and "id" in comment}
            for comment in changed:
                if str(comment.get("issue_url", "")).endswith(f"/issues/{number}") and "id" in comment and \
                        str(comment.get("updated_at", "")) >= str(by_id.get(comment["id"], {}).get("updated_at", "")):
                    by_id[comment["id"]] = comment
            return [by_id[key] for key in sorted(by_id)]
    since = time.strftime(wait.STAMP, time.gmtime(time.time() - wait.GITHUB["read_ttl"] - wait.OPEN_MARGIN))
    out = wait.gh("api", "--paginate", f"repos/{repo}/issues/{number}/comments?per_page=100", "--jq", ".[]")
    comments = [json.loads(line) for line in out.splitlines() if line.strip()]
    if wait.SHARED_POLL:
        wait.note_json(path, {"since": since, "comments": [wait.slim(comment) for comment in comments]})
    return comments


def read_comments(config: dict) -> list[dict]:
    """Every comment on the statuses' issue, oldest first. Outside hack mode, the team's moved note there moves this
    computer to the coordination issue's successor at once, which is read too (wait.follow_move), and the issue it
    followed until a move under wait.PREVIOUS_READ ago is read first, since another computer may post there a little
    longer, such as a host's reply to a request it read before the move."""
    from colony import wait

    repo, number = config["project"]["repo"], where(config)
    comments = issue_comments(repo, number)
    if wait.hack(config):
        return comments
    logins = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    if (moved := wait.follow_move(repo, config["project"]["name"],
                                  [comment for comment in comments if by_team(comment, logins)])) is not None:
        comments += issue_comments(repo, moved)
    if (old := wait.previous_coordination(config["project"]["name"])) not in (None, number, moved):
        comments = issue_comments(repo, old) + comments
    return comments


def read(config: dict, comments: list[dict] | None = None) -> list[Status]:
    """Every status comment on the statuses' issue (read_comments), or among `comments`, that one of the team's logins
    wrote, newest copy per name."""
    logins = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    comments = [comment for comment in (read_comments(config) if comments is None else comments)
                if by_team(comment, logins)]
    found: dict[str, Status] = {}
    author: dict[str, str] = {}
    for comment in comments:
        status = parse(comment.get("body", ""), comment.get("id"))
        if status and status.kind == "host" and not by_person(config, comment, status.person):
            continue  # a host's room places helpers: only its own person's logins may write it
        if status and (status.name not in found or status.at >= found[status.name].at):
            found[status.name] = status
            author[status.name] = str((comment.get("user") or {}).get("login") or "").lower()
    note_login_computers(list(found.values()), author)
    return list(found.values())


def note_login_computers(statuses: list[Status], author: dict[str, str], now: float | None = None) -> int:
    """Note how many computers are live on this computer's GitHub login, so each takes its share of the login's
    budget (wait.gh_shares). This computer's login is whichever wrote a live status from here, so it costs no call."""
    from colony import wait

    alive, here = live(statuses, now), computer()
    mine = {author.get(status.name, "") for status in alive if status.computer == here} - {""}
    count = len({status.computer for status in alive if author.get(status.name, "") in mine} | {here})
    wait.note_computers(count)
    return count


def local(config: dict, now: float | None = None) -> list[Status]:
    """The leads alive on this computer by their heartbeat alone, including a lead from before lead names."""
    from colony import folders, wait

    folder = wait.state_path(config["project"]["name"], cli.LEAD).parent
    found = []
    for path in sorted(folder.glob("*.heartbeat")) if folder.is_dir() else []:
        beat = wait.read_json(path, None)
        if isinstance(beat, dict) and wait.fresh(beat if isinstance(beat.get("at"), (int, float)) else None, now):
            name = beat.get("session") or path.stem
            try:
                held = folders.mine(name)
            except cli.ColonyError:
                held = {"folders": [], "rest": False, "since": 0.0, "lent": [], "borrowed": []}
            found.append(Status(name, "lead", person=name.split("-", 1)[0], account=beat.get("account", ""),
                                computer=computer(), at=beat["at"], folders=held["folders"], rest=held["rest"],
                                since=held["since"], lent=held["lent"], borrowed=held["borrowed"]))
    return found


def live(statuses: list[Status], now: float | None = None) -> list[Status]:
    """The statuses updated within STATUS_STALE: a staler one counts as gone."""
    now = time.time() if now is None else now
    return [status for status in statuses if now - status.at < STATUS_STALE]


def everyone(config: dict, now: float | None = None) -> tuple[list[Status], list[Status], str]:
    """The live sessions and the gone ones, merging status comments with this computer's heartbeats, and a note when
    GitHub couldn't be read (then only this computer's leads show)."""
    note = ""
    try:
        statuses = read(config)
    except (cli.ColonyError, OSError, ValueError) as e:
        statuses, note = [], f"GitHub was not read, so only this computer's leads show: {e}"
    from colony import wait

    here, project = computer(), config["project"]["name"]
    alive = [status for status in live(statuses, now)  # a lead here whose session ended is gone, however fresh its comment
             if not (status.kind == "lead" and status.computer == here and wait.ended(wait.read_heartbeat(project, status.name)))]
    names = {status.name for status in alive}
    alive += [status for status in local(config, now) if status.name not in names]
    gone = [status for status in statuses if status.name not in {s.name for s in alive}]
    from colony import folders

    return folders.local_view(alive), gone, note


# The lead registry, which every worktree of the clone shares (folders.py)


def leads_path() -> Path:
    """The clone's lead registry, <git common dir>/colony/leads.json, which every worktree of it shares."""
    from colony import folders

    return folders.store_path()


def registry() -> dict[str, dict]:
    """Each lead in the clone's registry with its person and folders, or {} when there is none or no clone."""
    from colony import folders

    try:
        return folders.leads()
    except cli.ColonyError:
        return {}


def claimed(name: str) -> list[str]:
    """The folders a lead claimed in the registry, [] for the rest of the repo or an unknown lead."""
    return list(registry().get(name, {}).get("folders", []))


def write_registry(leads: dict[str, dict]) -> None:
    """Replace the registry's leads, keeping each kept lead's rest, loans and borrows (folders.write_leads)."""
    from colony import folders

    folders.write_leads(leads)


def folder(path: str) -> str:
    """A claimed path as the registry keeps it, relative: a folder with one trailing slash, given with one or found
    on disk, and a file as it is, such as src/app.ts, so a lead can hold one file of a folder another lead shares."""
    given = path.strip()
    clean = given.removeprefix("./").strip("/")
    if not clean or clean.startswith("..") or os.path.isabs(given):
        raise cli.ColonyError(f"{path!r} is not a path in this repo")
    try:
        here = cli.repo_root() / clean
    except cli.ColonyError:
        here = Path(clean)
    if given.endswith("/") or here.is_dir():
        return clean + "/"
    if here.is_file() or "." in clean.rsplit("/", 1)[-1]:
        return clean  # a file, or one not made yet whose name has a dot, such as app.ts or package.json
    return clean + "/"


def overlaps(a: str, b: str) -> bool:
    """Whether two claimed paths overlap: the same path, or a folder (with its slash) that holds the other."""
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def inside(path: str, folders: list[str]) -> bool:
    """Whether a path sits in one of the claimed paths: in a folder, or the very file."""
    path = path.strip().removeprefix("./")
    return any(path == f.rstrip("/") or (f.endswith("/") and path.startswith(f)) for f in folders)


def held_by_others(alive: list[Status], me: str, config: dict | None = None) -> dict[str, list[str]]:
    """Each other live lead's claimed folders. With `config`, the lead of a task group a plan on this computer marked
    done holds none (boot.done_leads), though its status comment may still list them until its next edit."""
    done = frozenset()
    if config is not None:
        from colony import boot

        done = boot.done_leads(config)
    return {status.name: status.folders for status in alive
            if status.kind == "lead" and status.name != me and status.name not in done}


# Keeping a session's status comment


def accounts_here(config: dict, person: str) -> list[tuple[str, str]]:
    """The person's accounts whose settings folder is on this computer, each with its folder."""
    return [(account, a["config_dir"]) for account, a in config.get("accounts", {}).items()
            if a.get("person") in (person, "any") and Path(a["config_dir"]).expanduser().is_dir()]


def mine(config: dict, args, name: str, kind: str, lead: str = "") -> Status:
    """This session's status now: its person, this computer, its account, its accounts' room, and its folders, a
    helper's being its lead's: the lead it moved to since it opened, when it moved (wait.moved_lead). Stale readings
    are fetched first (cli.refresh_usage)."""
    if kind == "helper" and lead:
        from colony import wait

        lead = wait.moved_lead(config["project"]["name"], name, lead.lower())
    person = cli.person_of(config, args)
    accounts = accounts_here(config, person)
    cli.refresh_usage([folder for _, folder in accounts])
    rooms = [cli.room_text(account, folder) for account, folder in accounts]
    status = Status(name, kind, person=person, lead=lead, computer=computer(), account=cli.current_account(config),
                    room=rooms, folders=claimed(lead or name), at=time.time())
    if kind == "lead":
        from colony import folders, watch

        try:
            held = folders.mine(name)
        except cli.ColonyError:
            held = {"rest": False, "since": 0.0, "lent": [], "borrowed": []}
        status.rest, status.since = held["rest"], held["since"]
        status.lent, status.borrowed = held["lent"], held["borrowed"]
        status.active = float(watch.activity().get("active") or 0.0)
    if kind == "helper":
        from colony import watch

        doing = watch.activity()
        status.work, status.waiting = doing.get("work", ""), doing.get("waiting", "")
        status.waiting_since, status.branch = doing.get("waiting_since", 0.0), watch.branch(status.work)
    from colony import watch

    status.watch = watch.published(config["project"]["name"], name)
    return status


def moved(config: dict, state: dict) -> bool:
    """Whether the statuses' issue moved since this session's status comment went on it, as `state` remembers it."""
    return state.get("status_issue", where(config)) != where(config)


def keep(config: dict, status: Status, state: dict, now: float | None = None) -> bool:
    """Edit this session's status comment in place, or post it the first time, at most every STATUS_EVERY seconds and
    its name's spread, and at once on the fresh issue when the statuses' issue moved (moved). A status that says
    nothing new besides the time (fingerprint) waits for STATUS_KEEPALIVE, which still keeps it live. `state`
    remembers the comment's id, the last edit and what it said. Returns whether it wrote. A write makes no read of its
    own: the coordination issue's move reaches it through the moved note a wait or a host reads (wait.follow_move),
    or the 10-minute check of the issue (wait.coordination_issue), which leaves a closed one for the issue its moved
    note names, so a session whose issue a racing rotation closed moves by itself at its next status after that."""
    from colony import wait

    now = time.time() if now is None else now
    since, same = now - float(state.get("status_at", 0)), state.get("status_print") == fingerprint(status)
    if since < STATUS_EVERY + spread(status) or (same and since < STATUS_KEEPALIVE):
        if not moved(config, state):
            return False
    repo, text = config["project"]["repo"], body(status)
    comment = state.get("status_id")
    if moved(config, state):
        comment = None  # the board moved: post the status on the fresh one, where `read` looks
    if comment is None:  # find the comment a past session of this name left there, before ever adding one
        try:
            comment = next((s.comment for s in read(config, issue_comments(repo, where(config)))
                            if s.name == status.name and s.comment), None)
        except (cli.ColonyError, ValueError):
            comment = None  # the old comments can't be read now: a fresh one beats no status at all
    if comment is not None:
        try:
            wait.gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{comment}", "-f", f"body={text}")
        except wait.GhError:
            comment = None  # deleted, or on a rotated issue: post a fresh one
    if comment is None:
        made = json.loads(wait.gh("api", f"repos/{repo}/issues/{where(config)}/comments", "-f", f"body={text}"))
        comment = made["id"]
    state["status_id"], state["status_at"], state["status_issue"] = comment, now, where(config)
    state["status_print"] = fingerprint(status)
    return True


def fingerprint(status: Status) -> str:
    """What a status says besides the time (CLOCK_FIELDS), so keep can skip an edit that would change only that."""
    data = {key: value for key, value in vars(status).items() if key not in CLOCK_FIELDS}
    data["watch"] = {key: value for key, value in status.watch.items() if key not in CLOCK_FIELDS}
    return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def spread(status: Status) -> int:
    """This session's own seconds past STATUS_EVERY, by its name, the same at each edit, up to STATUS_SPREAD. A host,
    one to a computer, whose pass comes every STATUS_EVERY (host.RUN_EVERY), keeps none, so no pass is skipped."""
    return 0 if status.kind == "host" else int(hashlib.sha1(status.name.encode()).hexdigest()[:8], 16) % STATUS_SPREAD


def keeper(config: dict, args, name: str, kind: str, lead: str = ""):
    """The callable a wait runs at each poll to keep this session's status (keep), failing quietly to stderr."""
    from colony import wait

    path = wait.state_path(config["project"]["name"], f"{name}-status")
    last = {"error": ""}  # the error printed last: the same one again stays quiet, since the wait polls every 15 s

    def run() -> None:
        from colony import folders

        state = wait.read_json(path, {})
        state = state if isinstance(state, dict) else {}
        try:
            if kind == "lead" and time.time() - float(state.get("status_at", 0)) >= STATUS_EVERY:
                folders.settle_quietly(config, name)  # an ask whose holder lent, or went silent
            if keep(config, mine(config, args, name, kind, lead), state):
                wait.write_json(path, state)
                if kind == "lead":
                    folders.seen(name)
            last["error"] = ""
        except (cli.ColonyError, OSError, ValueError, KeyError) as e:
            if str(e) != last["error"]:
                print(f"{cli.NAME} wait: the status comment was not kept: {e}", file=sys.stderr)
            last["error"] = str(e)
    return run


# colony who


def ago(at: float, now: float) -> str:
    return f"{cli.ago(max(0.0, now - at))} ago"


def describe(status: Status, now: float, config: dict | None = None) -> str:
    """One session's line in `colony who`."""
    from colony import folders as registry_

    where_ = status.computer or "unknown computer"
    held = held_text(status)
    grants = [f"lends {', '.join(g['paths'])} to {g.get('to')} for {cards(g)}" for g in status.lent]
    grants += [f"borrowed {', '.join(g['paths'])} from {g.get('from')} for {cards(g)}" for g in status.borrowed]
    if grants:
        held += f"; {'; '.join(grants)}"
    if config is not None and registry_.silent(config, status, now):
        held += f". Silent for {int(registry_.silent_for(status, now) // 60)} minutes, so its folders can be borrowed"
    who = f"{status.name}" + (f" (helper of {status.lead})" if status.kind == "helper" else "")
    room = f" Room: {'; '.join(status.room)}." if status.room else ""
    folders = f" Folders: {held}." if status.kind == "lead" else ""
    work = f" Works in {status.work}" + (f" on {status.branch}" if status.branch else "") + "." if status.work else ""
    waiting = (f" Its {status.waiting} call has waited {int((now - status.waiting_since) // 60)} minutes for an "
               "answer." if status.waiting and status.waiting_since and now - status.waiting_since >= 120 else "")
    return f"- {who}: {status.person or 'unknown person'} on {where_}, account {status.account or 'unknown'}, " \
           f"{ago(status.at, now)}.{folders}{work}{waiting}{room}"


def describe_host(status: Status, now: float) -> str:
    """One host's line in `colony who`, `colony capacity` and `colony accounts`: its computer's room and its
    accounts' room, each reading with its age."""
    accounts = "; ".join(f"{a['room'] or a['name'] + ': no reading'}" for a in status.host.get("accounts", [])) \
        or "no account signed in"
    return (f"- {status.computer or status.name} ({status.person or 'unknown person'}), {ago(status.at, now)}: "
            f"{room_line(status.host)}. Accounts: {accounts}.")


def strays(config: dict, alive: list[Status], now: float) -> list[str]:
    """`colony who`'s line for each live helper that holds a slot for no one: its lead shows no live status, since it
    was stopped or its group is done, and the helper has had no card, waiting, holding or with no intent set, for
    `[watch] stray_minutes` or longer by its intent's time, or else by when its session started. Each line gives the
    stop that frees its slot, with --on for a helper on another computer."""
    from colony import watch

    limit = watch.settings(config).stray_minutes * 60
    leads = {status.name.lower() for status in alive if status.kind == "lead"}
    here, lines = computer(), []
    for status in sorted(alive, key=lambda s: s.name):
        held = status.watch
        since = held.get("since") if held.get("intent") else held.get("started")
        if status.kind != "helper" or not status.lead or status.lead.lower() in leads or \
                held.get("intent") == "working" or not isinstance(since, (int, float)) or now - since < limit:
            continue
        on = f" --on {status.computer}" if status.computer and status.computer.lower() != here.lower() else ""
        lines.append(f"- {status.name} on {status.computer or 'an unknown computer'} has held a helper slot with no "
                     f"card for {watch.minutes(now - since)}, and its lead {status.lead} is gone: "
                     f"`{cli.NAME} stop {status.name}{on}` frees it")
    return lines


def who(config: dict, args) -> int:
    """`colony who`: every live lead and helper, across people and computers, with their folders and their
    accounts' room, a warning for each helper name two live helpers share (clashes), and the gone ones."""
    from colony import demo, live

    now = time.time()
    try:
        if line := demo.countdown(config):
            print(line)
    except cli.ColonyError as e:
        print(f"{cli.NAME}: {e}", file=sys.stderr)
    from colony import share

    if line := live.summary(config, cli.repo_root()):
        print(line)
    if needs := share.open_needs(config):
        print(needs)
    alive, gone, note = everyone(config, now)
    if note:
        print(note, file=sys.stderr)
    leads = [s for s in alive if s.kind == "lead"]
    helpers = [s for s in alive if s.kind == "helper"]
    if found := hosts(alive):
        print(f"Hosts ({len(found)}):")
        for status in sorted(found, key=lambda s: s.name):
            print(describe_host(status, now))
    if note:  # only this computer's heartbeats were read: say what is unknown, never "none alive"
        print(f"Leads on this computer ({len(leads)}), the rest unknown, because GitHub was not read:" if leads
              else "Leads: unknown, because GitHub was not read.")
        for status in sorted(leads, key=lambda s: s.name):
            print(describe(status, now))
        print("Helpers: unknown, because GitHub was not read.")
        return 0
    print(f"Leads ({len(leads)}):" if leads else "Leads: none alive.")
    for status in sorted(leads, key=lambda s: s.name):
        print(describe(status, now, config))
    print(f"Helpers ({len(helpers)}):" if helpers else "Helpers: none alive.")
    for status in sorted(helpers, key=lambda s: (s.lead, s.name)):
        print(describe(status, now, config))
    if lines := strays(config, alive, now):
        print(f"To stop, holding a slot for a lead that is gone ({len(lines)}):")
        print("\n".join(lines))
    for name, computers in clashes_now(config, alive).items():
        print(f"Warning: {clash_text(name, computers)}. Lines and stops for {name} need --on <computer>; keep one "
              f"and stop the other with `{cli.NAME} stop {name} --on <computer>`.")
    from colony import folders

    gone, left_out = folders.long_gone(config, gone, now)
    if gone:
        print("Gone, no status in 15 minutes: " + ", ".join(f"{s.name} ({ago(s.at, now)})" for s in gone))
    if left_out:
        print(f"And {left_out} gone for {int(folders.settings(config)['drop_after_hours'])} hours or more, no longer "
              "listed.")
    return 0


def identity(config: dict, args) -> dict[str, str]:
    """This session as its environment names it: its name ($COLONY_SESSION), kind (lead or helper), lead, person, and
    stream, the middle of a lead name such as ana-engine-lead, empty for a lead from before lead names. A repo's own
    tools read it, such as a check that compares with the stream's branch. No session gives empty values."""
    from colony import wait

    me = os.environ.get(cli.SESSION_ENV, "").lower()
    if not me:
        return {"session": "", "kind": "", "lead": "", "person": "", "stream": ""}
    lead = wait.lead_name(config, args) if me == cli.LEAD else (os.environ.get(LEAD_ENV, "").lower() or cli.LEAD)
    try:
        person = cli.person_of(config, args).lower()
    except cli.ColonyError:
        person = lead.split("-", 1)[0] if lead.endswith(f"-{cli.LEAD}") else ""
    middle = lead.removesuffix(f"-{cli.LEAD}")
    stream = middle.split("-", 1)[1] if lead.endswith(f"-{cli.LEAD}") and "-" in middle else ""
    return {"session": me, "kind": "lead" if me == cli.LEAD else "helper", "lead": lead, "person": person,
            "stream": stream}


def whoami(config: dict, args) -> int:
    """`colony whoami [--json]`: this session's name, kind, lead, person and stream, one `key: value` line each, or
    one JSON object."""
    found = identity(config, args)
    if not found["session"]:
        raise cli.ColonyError(f"{cli.SESSION_ENV} is not set: this is not a {cli.DISPLAY} session")
    print(json.dumps(found) if args.json else "\n".join(f"{key}: {value or '-'}" for key, value in found.items()))
    return 0


def add_commands(sub) -> None:
    """cli.py's route to this module: `who` and `whoami`."""
    p = sub.add_parser("who", help="every live lead and helper, across people and computers, with folders and room")
    p.add_argument("--person", help="whose session this is")
    p.set_defaults(run=who)
    p = sub.add_parser("whoami", help="this session's name, kind, lead, person and stream, for a repo's own tools")
    p.add_argument("--person", help="whose session this is, when $COLONY_PERSON is not set")
    p.add_argument("--json", action="store_true", help="print one JSON object")
    p.set_defaults(run=whoami)
