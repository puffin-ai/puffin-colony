"""Leads open helpers on a `colony host` computer when it has more room than this one.

When a lead opens a session (`colony helpers --open`, `colony open`, an orchestrator's group lead), `choose` picks
the live computer with the most room: a host whose status comment (presence.hosts) shows a free slot and a load per
core under [machine] busy_load, at once while this computer is past its load limit or its helper cap, else this one or
the host with the most free helper slots as a share of its cap, the lower load per core breaking a tie, and the
session's account signed in there. `[pool] prefer_hosts`, highest first, ranks above all that: a listed computer with
room wins over an unlisted one. A wave never opens past this computer's own slots when no host takes the session
(NoRoom), and a host opens no helper past its own cap, whichever computer asked (open_here). The account is already
picked across computers under its one cap (capacity.place). For a host, `request_open` posts an open request
on the coordination issue: the session's name, its lead, the role, the card and the account, as a hidden JSON copy.

The host's loop runs `serve` each pass. It acts on a request only when it names this computer, its author is one of
the person's own logins (own_logins), it is younger than PATIENCE, no reply answers it yet, and the lead it names is live or has no
status on the issue yet: right after the coordination issue moves, a lead's request may reach the new issue before its
status does (known). A request whose lead's status is stale or cleared gets a reply that says so. With [pool]
shared_hosts, a host serves the whole team: a request or reply from any team login counts (team_logins), the host
offers every account signed in here (host_accounts), and it opens the session as the team person the request names
(asker), while its own status still counts only from its own person's logins (presence.read). It opens
the session with `colony open`'s own rules (cli.launch: the account's cap, the trust-question check and answer, the
lead's published standing orders, the launchers' permission mode and allow list), in a new window: Windows Terminal or a
console window on Windows, cmux on macOS. The window (open_window) or the cmux workspace (open_cmux) runs
`colony host-session`, which takes the launch once (claim) and says when the session has run STARTUP seconds; a
window that has not run it after RETRY_AFTER gets a second one. It answers no Claude Code prompt. It replies "opened <name> on
<computer>, account <a>" only once the session runs and, for a helper, its wait has polled here (registration), or
exactly why not, the launcher's error included, and opens nothing on an account not signed in here. Every helper that
opens on a computer, a host's or the lead's own, reads its free memory at that moment (capacity.memory_floor), since a
status comment may be 5 minutes old: below [machine] min_free_memory_gb it opens nothing and says why. A stop request
stops a session it runs the same way. One that names a lead comes from closing that lead (stop.stop_elsewhere,
led_elsewhere), and stops only a helper this host's own records give that lead. Each `report` pass also stops this
host's own helpers whose lead has shown no live status for [watch] orphan_minutes (stop_orphans). A check request runs a batch round's checks here (remote_checks).
A preview request starts the `[preview]` stack here with a done screen card's branch, and its reply, once the run ends,
carries the result (preview.py). A build request runs a whole `colony build` here (remote_build.py).

`colony open`, every wave of `colony helpers --open`, queued ones (capacity.open_later) included, and a group lead's
open post an open request when a host has more room; the fallback for a request no host answered opens on this
computer alone. `colony stop <name>` posts a stop request for a session a host runs,
which it finds by the session's newest record, its status, live or gone, or a host's "opened" reply (remote). For a session a host hasn't
opened yet, it cancels the open request instead (cancel_open), so the host skips it and the fallback never opens it.

The lead's wait reads the replies (`check_pending`): a request with no reply within REPLY_WAIT, the longest a host
that took it within PATIENCE may take to reply, falls back to this computer's wave queue (capacity.open_later), and the
lead hears it; a request a `--on <computer> --queue` run posted has no fallback, since that run asks its computer again. `colony open`, with or without --on, waits for its own reply
(await_reply) and fails unless the host opened the session, and for a helper, unless the helper's own status then
shows from that host, since a host before 0.7.7 replies "opened" before its helper registers. `colony helpers --open`
and a group lead's open return at once, saying the session is not opened yet. A "not opened" reply to a helper's request for a card goes
on that card in the helper's name (not_opened), so its start line stays with that name.
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from colony import cli, portable, wait

SERVE_EVERY = 30  # seconds between a host's passes over the requests
PATIENCE = 3 * 60  # seconds a host has to take a request; one taken later is skipped
MARK = {"open": f"{cli.NAME}-host-open", "stop": f"{cli.NAME}-host-stop", "check": f"{cli.NAME}-host-check",
        "preview": f"{cli.NAME}-host-preview", "build": f"{cli.NAME}-host-build", "reply": f"{cli.NAME}-host-reply"}
HIDDEN = re.compile(rf"<!--\s*({'|'.join(MARK.values())})\s+(\{{.*?\}})\s*-->", re.S)
PENDING = "host-requests"  # the lead's requests no reply answered yet, under ~/.colony/<project>/
planned: dict[str, list[float]] = {}  # when this process sent each computer a session, which its picks count (room)


class NoRoom(cli.ColonyError):
    """A wave's session has no slot on this computer and no live host takes it (choose)."""


# The pick


def hosts(alive: list) -> list:
    """The live hosts among the statuses, never this computer's own."""
    from colony import presence

    here = presence.computer()
    return [status for status in presence.hosts(alive) if status.computer and status.computer != here]


def presence_computer() -> str:
    from colony import presence

    return presence.computer()


def room(status) -> tuple[int, float]:
    """A host's free helper slots and its load per core, from its status comment's host part, less the sessions this
    process sent it since that status, which a long queued wave run (capacity.open_later) would otherwise count twice
    once the host's next status shows them."""
    host = getattr(status, "host", None) or {}
    sent = sum(1 for at in planned.get(status.computer, ()) if at >= float(getattr(status, "at", 0.0) or 0.0))
    free = int(host.get("open_now") or 0) - sent
    cores = max(1, int(host.get("cores") or 1))
    return free, float(host.get("load") or 0.0) / cores


def share(free: int, cap: int) -> float:
    """Free helper slots as a share of a computer's helper cap, so a small computer and a big one fill evenly."""
    return free / max(1, cap)


def host_share(status) -> float:
    """A host's free slots as a share of its cap: its max_helpers, else, from a host that never said it, the slots it
    has free and the helpers it runs."""
    host = getattr(status, "host", None) or {}
    free = room(status)[0]
    return share(free, int(host.get("max_helpers") or 0) or free + len(host.get("helpers") or []))


def calm(config: dict, status) -> bool:
    """Whether a host takes a session now: a free slot, not busy by its own reading, and its load per core under
    [machine] busy_load."""
    from colony import capacity

    host = getattr(status, "host", None) or {}
    free, load = room(status)
    return free > 0 and not host.get("busy") and load < capacity.machine_policy(config).busy_load


def rank(prefer: tuple, computer: str) -> int:
    """A computer's place in [pool] prefer_hosts, 0 first; an unlisted one comes after every listed one."""
    return prefer.index(computer) if computer in prefer else len(prefer)


def signed_in(status, account: str) -> bool:
    """Whether a host lists the account among its signed-in ones."""
    host = getattr(status, "host", None) or {}
    return account in {str(item.get("name")) for item in host.get("accounts") or [] if isinstance(item, dict)}


def local_room(config: dict) -> tuple[int, int, float]:
    """This computer's free helper slots, its helper cap and its load per core (capacity.limits)."""
    from colony import capacity, presence

    here = presence.computer()
    machine = capacity.machine(config)
    found = capacity.limits(config, machine, running=len(capacity.local_helpers(config, cli.running_sessions(config))))
    load = (machine.load or 0.0) / max(1, capacity.cores())
    return found["open_now"] - len(planned.get(here, ())), found["helpers"], load


def choose(config: dict, args, account: str, alive: list | None = None):
    """The computer a new session opens on: a live host, or None for this computer. Among the live hosts where the
    account is signed in and that take a session now (calm), the one first in [pool] prefer_hosts, then with the most
    free slots as a share of its cap, the lower load per core first on a tie. While this computer has no free slot,
    past its load limit or its helper cap, that host takes the session at once; otherwise only when it ranks above
    this computer by the same order, so a preferred computer takes the work while it has room, and otherwise the work
    spreads over the computers by their size. With no host, None, so everything opens here as before, except that a
    wave's session (args.here_left) with no slot left here raises NoRoom rather than open past this computer's cap.
    Only the lead's opens ask (args.hosts): `colony open`, every wave of `colony helpers --open` and an orchestrator's
    group lead, never a person's `colony join` here."""
    if not getattr(args, "hosts", False) or getattr(args, "here", False) or getattr(args, "on_host", False) \
            or getattr(args, "resume", ""):
        return None
    if alive is None:
        from colony import presence

        try:
            alive = presence.everyone(config)[0]
        except (cli.ColonyError, OSError, ValueError, KeyError):
            return None
    if named := getattr(args, "on", None):  # `colony open --on <computer>` names the host outright
        if named == presence_computer():
            return None
        if (found := next((status for status in hosts(alive) if status.computer == named), None)) is None:
            raise cli.ColonyError(f"no live host named {named}: `{cli.NAME} who` lists the live hosts")
        return found
    from colony import capacity

    prefer = capacity.policy(config).prefer_hosts
    found = [status for status in hosts(alive) if signed_in(status, account) and calm(config, status)]
    left = getattr(args, "here_left", None)  # a wave's helpers opened here count before they show
    if not found and left is None:
        return None
    here_free, here_cap, here_load = local_room(config)
    if left is not None:
        here_free = min(here_free, left)
    if not found:
        if here_free <= 0:
            raise NoRoom(f"this computer has no slot, and no live host where account {account} is signed in has "
                         "room")
        return None
    best = max(found, key=lambda status: (-rank(prefer, status.computer), host_share(status), -room(status)[1]))
    if here_free <= 0:  # this computer is busy or runs its most helpers: the host with room takes it
        return best
    ours = (-rank(prefer, presence_computer()), share(here_free, here_cap), -here_load)
    return best if (-rank(prefer, best.computer), host_share(best), -room(best)[1]) > ours else None


# The requests


def body(kind: str, data: dict) -> str:
    """A request's or reply's comment: one readable line and the hidden JSON copy."""
    if kind == "open":
        line = f"open request: {data['name']} ({data['role']} of {data['lead'] or 'the person'}) on {data['to']}, " \
               f"account {data['account']}" + (f", card #{data['card']}" if data.get("card") else "")
    elif kind == "stop":
        line = f"stop request: {data['name']} on {data['to']}" + (", with --force" if data.get("force") else "")
    elif kind == "check":
        line = f"check request: round {data['round']} of batch {data['batch']} ({data['lead']}) on {data['to']}, " \
               f"commit {data['commit'][:9]}"
    elif kind == "preview":
        cards = ", ".join("#" + str(card["card"]) for card in data["cards"])
        line = f"preview request: {cards} ({data['lead']}) on {data['to']}, with {len(data['branches'])} branches"
    elif kind == "build":
        line = f"build request: {data['name']} for {data['person']} on {data['to']}, account {data['account']}, " \
               f"into {data['base']}"
    else:
        line = data["text"]
    return f"{line}\n\n<!-- {MARK[kind]} {json.dumps(data, separators=(',', ':'))} -->"


def parse(text: str) -> tuple[str, dict] | None:
    """A comment's request or reply, as (kind, data), or None."""
    found = HIDDEN.search(text or "")
    if not found:
        return None
    try:
        data = json.loads(found[2])
    except ValueError:
        return None
    kind = next(key for key, mark in MARK.items() if mark == found[1])
    return (kind, data) if isinstance(data, dict) and isinstance(data.get("id"), str) else None


def post(config: dict, text: str) -> int | None:
    """Post one comment on the coordination issue (presence.where), and return its id, which a build's "taken" reply
    is edited by (remote_build.replies), or None when GitHub's answer names none."""
    from colony import presence

    out = wait.gh("api", f"repos/{config['project']['repo']}/issues/{presence.where(config)}/comments", "-f",
                  f"body={text}")
    try:
        found = json.loads(out or "{}")
    except ValueError:
        return None
    return found.get("id") if isinstance(found, dict) and isinstance(found.get("id"), int) else None


def pending_path(config: dict):
    return wait.state_path(config["project"]["name"], PENDING)


def request_open(config: dict, args, host, session: str, role: str, title: str, prompt: str) -> int:
    """Post an open request for `host`, remember it for the fallback, and say where the session opens."""
    lead = "" if role == "lead" else (getattr(args, "lead_name", "") or os.environ.get(wait.LEAD_ENV, ""))
    name = cli.opened_name(session, title)  # what the lead posts to, never the window title
    data = {"id": uuid.uuid4().hex[:12], "to": host.computer, "name": session, "title": title, "lead": lead.lower(),
            "role": role, "card": str(getattr(args, "card", "") or ""), "account": args.account,
            "queued": bool(getattr(args, "queue", False) and getattr(args, "on", None)),  # its queue asks again
            "person": cli.person_of(config, args), "at": time.time()}
    if role == "lead":  # a group lead's brief comes from the plan this computer holds
        data["prompt"] = prompt
    planned.setdefault(host.computer, []).append(time.time())  # a dry run's plan counts it too
    if args.dry_run:
        print(f"dry run: {name} would open on {host.computer}, account {args.account}, through an open request")
        return 0
    post(config, body("open", data))
    held = wait.read_json(pending_path(config), {})
    held[data["id"]] = data
    wait.write_json(pending_path(config), held)
    if getattr(args, "on", None) or getattr(args, "await_host", False):  # `colony open`: wait for the host's word
        print(f"{name}: an open request is posted for {host.computer}, account {args.account}; waiting up to "
              f"{REPLY_WAIT // 60} minutes for its reply.", flush=True)
        return await_reply(config, data)
    print(f"{name} is not opened yet: an open request is posted for {host.computer}, account {args.account}, and "
          f"the host replies within {REPLY_WAIT // 60} minutes, else it opens here from the wave queue.", flush=True)
    return 0


def reply_to(comments: list[dict], key: str, logins: frozenset[str]) -> str | None:
    """The text of the reply that answers request `key`, from the person's own logins, or None."""
    for comment in comments:
        if str((comment.get("user") or {}).get("login") or "").lower() not in logins:
            continue
        parsed = parse(comment.get("body", ""))
        if parsed and parsed[0] == "reply" and parsed[1]["id"] == key:
            return str(parsed[1].get("text", ""))
    return None


def registered(config: dict, comments: list[dict], data: dict) -> bool:
    """Whether the helper an open request names has registered on the host: its own status comment, from that
    computer, updated since the request (CLOCK_SKEW allowed between the two computers' clocks)."""
    from colony import presence

    name, since = str(data.get("name", "")).lower(), float(data.get("at") or 0) - CLOCK_SKEW
    try:
        statuses = presence.read(config, comments)
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return False
    return any(status.name.lower() == name and status.computer == data.get("to") and status.at >= since
               for status in statuses)


def await_reply(config: dict, data: dict) -> int:
    """`colony open`'s wait for the host's reply: 0 on "opened", else 1 with the host's reason, or with no reply
    within REPLY_WAIT. For a helper, "opened" counts only once the helper's own status shows from that host
    (registered), within REGISTER_WAIT of the reply: a host before 0.7.7 replies once the session runs, before it
    registers, and such a helper may never run. With no reply the request stays pending, so the lead's wait still
    falls back as before (check_pending)."""
    from colony import presence

    logins = own_logins(config, str(data.get("person", "")))
    deadline, opened, settle = time.monotonic() + REPLY_WAIT, "", 0.0
    while True:
        try:
            comments = presence.read_comments(config)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            comments = []
        if opened:
            if registered(config, comments, data):
                print(opened)
                return 0
            if time.monotonic() >= settle:
                text = f"{data['to']} replied \"{opened}\", but {data['name']} has not registered there within " \
                       f"{REGISTER_WAIT} s, so it is not opened: a host before 0.7.7 replies before its helper registers"
                not_opened(config, data, text)
                print(text, file=sys.stderr)
                return 1
        elif (text := reply_to(comments, data["id"], logins)) is not None:
            held = wait.read_json(pending_path(config), {})
            if held.pop(data["id"], None) is not None:  # else the lead's wait settled it first (check_pending)
                wait.write_json(pending_path(config), held)
                not_opened(config, data, text)
            if not text.startswith("opened "):
                print(f"{data['to']} did not open {data['name']}: {text}", file=sys.stderr)
                return 1
            if data.get("role") == "lead" or registered(config, comments, data):  # a lead claims its own name later
                print(text)
                return 0
            opened, settle = text, time.monotonic() + REGISTER_WAIT
        elif time.monotonic() >= deadline:
            then = "open it again here" if data.get("role") == "lead" else \
                "the lead's wait puts one helper in this computer's wave queue instead"
            print(f"no reply from {data['to']} within {REPLY_WAIT // 60} minutes, so {data['name']} is not opened "
                  f"there: {then}", file=sys.stderr)
            return 1
        SLEEP(REPLY_EVERY)


def not_opened(config: dict, data: dict, text: str) -> None:
    """When a host did not open a helper named for a card, say so on the card in a line signed with the helper's
    name. That line counts as the helper's answer there: the lead's resends of its start line stop
    (messages.helper_posted), and a later helper that reuses the name never picks the start line up (wait.catch_up),
    so the card stays with that name until the lead gives it out again. It never raises."""
    from colony import transport

    card, name = str(data.get("card") or ""), str(data.get("name", ""))
    if text.startswith(("opened ", "cancelled ")) or data.get("role") == "lead" or not card.isdigit():
        return
    head = f"for {data.get('lead') or cli.LEAD}: blocked: {name} was not opened on {data.get('to')}, so its start " \
           f"lines here stay for {name} and no other helper takes them: "
    reason = text if len(head) + len(text) <= 300 else text[:297 - len(head)] + "..."
    try:
        transport.send(config, data.get("lead") or cli.LEAD, f"{head}{reason} (from {name})", card=int(card))
    except (cli.ColonyError, OSError, ValueError) as e:
        print(f"{cli.NAME}: card #{card} was not told that {name} was not opened: {e}", file=sys.stderr)


STOP_WAIT = PATIENCE + 2 * SERVE_EVERY  # seconds `colony open` waits for a host to stop the name it reuses


def stop_request(config: dict, comments: list[dict], name: str, computer: str, person: str = "",
                 now: float | None = None) -> dict | None:
    """The newest stop request for `name` on `computer` that the person's own logins wrote (request_stop) and whose
    host still has its PATIENCE to take it, or None."""
    now = time.time() if now is None else now
    found, _ = requests(config, comments, own_logins(config, person))
    asked = [data for kind, data in found if kind == "stop" and str(data.get("name", "")).lower() == name.lower()
             and data.get("to") == computer and now - _number(data.get("at")) <= PATIENCE]
    return asked[-1] if asked else None


def await_stop(config: dict, request: dict, held: Callable[[], bool], person: str = "") -> str:
    """`colony open`'s wait for the stop `request` asked of a host: "" once the host replied that it stopped the
    session and `held` says no live helper holds its name any more, else why not: the host's reply that it did not
    stop it, or no such reply, or the name still held, within STOP_WAIT."""
    from colony import presence

    logins = own_logins(config, person)
    deadline = time.monotonic() + STOP_WAIT
    while True:
        try:
            comments = presence.read_comments(config)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            comments = []
        text = reply_to(comments, request["id"], logins)
        if text is not None and not text.startswith("stopped "):
            return f"{request['to']} replied \"{text}\""
        if text is not None and not held():
            return ""
        if time.monotonic() >= deadline:
            return f"{request['to']} has not stopped it within {STOP_WAIT // 60} minutes" if text is None else \
                f"{request['to']} stopped it, but its status still showed it live {STOP_WAIT // 60} minutes later"
        SLEEP(REPLY_EVERY)


def request_stop(config: dict, name: str, computer: str, force: bool = False, lead: str = "") -> None:
    """Ask `computer`'s host to stop `name`; `force` reaches stop_here, so a folder with uncommitted work stops too.
    `lead` asks it to stop `name` only as that lead's helper, which the host checks against what it knows itself."""
    data = {"id": uuid.uuid4().hex[:12], "to": computer, "name": name, "at": time.time()}
    data |= ({"force": True} if force else {}) | ({"lead": lead} if lead else {})
    post(config, body("stop", data))
    print(f"asked {computer} to stop {name}; its host replies on the coordination issue")


def led_elsewhere(config: dict, lead: str, person: str = "", alive: list | None = None, gone: list | None = None,
                  comments: list[dict] | None = None) -> dict[str, str]:
    """The helpers `lead` has on a live host other than this computer, each with that host's computer (remote): the
    helpers whose status names it as their lead, and the ones a host replied it opened on its request (opened_on).
    A status anyone with access can write, so the stop request names the lead, and the host stops only a helper its
    own records give that lead (stop_here)."""
    alive, gone, comments = sightings(config, alive, gone, comments)
    lead, logins = lead.lower(), own_logins(config, person)
    names = {status.name for status in alive if status.kind == "helper" and status.lead.lower() == lead}
    found, _ = requests(config, comments, logins)
    asked = {str(data.get("name", "")).lower() for kind, data in found
             if kind == "open" and str(data.get("lead", "")).lower() == lead}
    names |= asked & set(opened_on(comments, logins))
    return remote(config, sorted(names), alive, comments, person, gone)


def cancel_open(config: dict, names: list[str], alive: list | None = None, comments: list[dict] | None = None,
                person: str = "", now: float | None = None) -> dict[str, str]:
    """`colony stop`'s part for a session a host hasn't opened yet: answer each open request for one of `names` that
    no reply answers and no host's PATIENCE has passed on, with a "cancelled" reply, so the host skips it (serve), and
    drop it from this computer's pending requests, so the lead's fallback never opens it here (check_pending). It
    reads this computer's pending file, and, while a host is live, the coordination issue, the person's own logins'
    requests alone, so a stop on another computer than the lead's cancels too. Returns each cancelled name with its
    host."""
    from colony import presence

    now = time.time() if now is None else now
    project = config["project"]["name"]
    held = wait.read_json(pending_path(config), {})
    if comments is None:
        if alive is None:
            try:
                alive = presence.everyone(config)[0]
            except (cli.ColonyError, OSError, ValueError, KeyError):
                alive = []
        try:
            comments = presence.read_comments(config) if hosts(alive) else []
        except (cli.ColonyError, OSError, ValueError, KeyError):
            comments = []
    found, answered = requests(config, comments, own_logins(config, person))
    waiting = {data["id"]: data for kind, data in found if kind == "open"}
    waiting |= {key: data for key, data in held.items() if isinstance(data, dict)}
    asked = {str(data.get("name", "")).lower() for data in waiting.values()}
    wanted = {cli.session_meant(project, name, asked) for name in names if name.strip()}
    cancelled = {}
    for key, data in waiting.items():
        name = str(data.get("name", "")).lower()
        if name not in wanted or key in answered or now - float(data.get("at") or 0) > PATIENCE:
            continue
        post(config, body("reply", {"id": key, "text": f"cancelled {name} on {data.get('to')}: "
                                                         f"`{cli.NAME} stop` came before the host opened it"}))
        held.pop(key, None)
        cancelled[name] = str(data.get("to", ""))
        print(f"cancelled the open request for {name} on {data.get('to')}: neither it nor this computer opens it")
    if cancelled:
        wait.write_json(pending_path(config), held)
    return cancelled


def sightings(config: dict, alive: list | None = None, gone: list | None = None,
              comments: list[dict] | None = None) -> tuple[list, list, list[dict]]:
    """The live statuses, the gone ones and the coordination issue's comments, reading GitHub only for what wasn't
    given; the comments only while a host is live, since only a host writes an "opened" reply. What can't be read is
    empty."""
    from colony import presence

    if alive is None:
        try:
            alive, found_gone, _ = presence.everyone(config)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            alive, found_gone = [], []
        gone = found_gone if gone is None else gone
    if comments is None:
        try:
            comments = presence.read_comments(config) if hosts(alive) else []
        except (cli.ColonyError, OSError, ValueError, KeyError):
            comments = []
    return alive, gone or [], comments


def last_seen(config: dict, names: list[str], alive: list, gone: list, comments: list[dict],
              person: str = "") -> dict[str, dict]:
    """Where each named session showed last: its status comment, live or gone, or a host's "opened" reply to an open
    request for it (opened_on), dated by the request. The newest record wins, so a failed open, which a "not opened"
    reply drops, or an older open under the same name never beats the status the session posts where it runs now.
    Each name found maps to {"computer", "at", "record", "status"}: the record is "status", "gone status" or "opened
    reply", and "status" holds the session's newest Status, or None when it never posted one."""
    project = config["project"]["name"]
    opened = opened_on(comments, own_logins(config, person))
    seen = {status.name for status in [*alive, *gone]} | set(opened)
    wanted = {cli.session_meant(project, name, seen) for name in names if name.strip()}
    found: dict[str, dict] = {}
    for record, statuses in (("status", alive), ("gone status", gone)):
        for status in statuses:
            if status.kind in ("helper", "lead") and status.name in wanted and \
                    (status.name not in found or status.at > found[status.name]["at"]):
                found[status.name] = {"computer": status.computer, "at": status.at, "record": record, "status": status}
    for name, (computer, at) in opened.items():
        if name in wanted and (name not in found or at > found[name]["at"]):
            found[name] = {"computer": computer, "at": at, "record": "opened reply",
                           "status": found.get(name, {}).get("status")}
    return found


def remote(config: dict, names: list[str], alive: list | None = None, comments: list[dict] | None = None,
           person: str = "", gone: list | None = None) -> dict[str, str]:
    """The named sessions whose newest record (last_seen) puts them on a live host other than this computer, each with
    that host's computer. One whose newest record is this computer, or a computer no live host serves, is left to
    this computer's own stop."""
    alive, gone, comments = sightings(config, alive, gone, comments)
    computers = {status.computer for status in hosts(alive)}
    return {name: seen["computer"] for name, seen in last_seen(config, names, alive, gone, comments, person).items()
            if seen["computer"] in computers}


def opened_on(comments: list[dict], logins: frozenset[str]) -> dict[str, tuple[str, float]]:
    """Each session a host replied it opened, with that host's computer and the open request's time, the latest reply
    winning, and a "not opened" or "cancelled" reply dropping it; only the person's own logins' requests and replies
    count (requests)."""
    asked = {}
    opened = {}
    for comment in comments:
        if str((comment.get("user") or {}).get("login") or "").lower() not in logins:
            continue
        parsed = parse(comment.get("body", ""))
        if parsed is None:
            continue
        kind, data = parsed
        if kind == "open":
            asked[data["id"]] = data
        elif kind == "reply" and (request := asked.get(data["id"])) is not None:
            if str(data.get("text", "")).startswith("opened "):
                opened[str(request.get("name", ""))] = (str(request.get("to", "")), _number(request.get("at")))
            else:
                opened.pop(str(request.get("name", "")), None)
    return opened


def _number(value) -> float:
    """A request's time as a number, 0.0 when it holds none or a broken one: anyone with access can comment."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


# The host's side


def own_logins(config: dict, person: str) -> frozenset[str]:
    """The logins whose requests and replies count for the person: `[people.<person>] login` and this computer's gh
    login, which the host runs as. With [pool] shared_hosts, every team login too (team_logins), so a teammate's lead
    reaches this person's host, and reads the replies a host on a teammate's login writes."""
    table = config.get("people", {}).get(person, {})
    given = table.get("login", "") if isinstance(table, dict) else ""
    logins = {str(item).lower() for item in (given if isinstance(given, list) else [given]) if item}
    logins |= team_logins(config) if shared(config) else set()
    return frozenset(logins | ({login} if (login := cli.gh_login()) else set()))


def shared(config: dict) -> bool:
    """Whether every computer's `colony host` serves every person on the team, not only its own: [pool] shared_hosts."""
    from colony import capacity

    return capacity.policy(config).shared_hosts


def team_logins(config: dict) -> frozenset[str]:
    """The team's logins: `[people] logins` and each `[people.<person>] login`. Empty when colony.toml names none, so
    shared hosts never take a request from someone who merely has access to the repo."""
    people = config.get("people", {})
    found = {str(login).lower() for login in people.get("logins", []) if login}
    for table in people.values():
        if isinstance(table, dict):
            given = table.get("login", "")
            found |= {str(item).lower() for item in (given if isinstance(given, list) else [given]) if item}
    return frozenset(found)


def host_accounts(config: dict, person: str) -> list[tuple[str, str]]:
    """The accounts a host offers, each with its folder here: the person's own and the shared ones
    (presence.accounts_here), and with [pool] shared_hosts every account whose folder is here, since a teammate's lead
    may place a session on any of the team's accounts."""
    from colony import presence

    if not shared(config):
        return presence.accounts_here(config, person)
    return [(name, account["config_dir"]) for name, account in config.get("accounts", {}).items()
            if account.get("config_dir") and Path(account["config_dir"]).expanduser().is_dir()]


def asker(config: dict, data: dict, person: str) -> str:
    """Whose session an open request opens: with [pool] shared_hosts, the team person the request names, so the
    session runs under the asking lead's person; else, and for a name no one on the team has, the host's own."""
    from colony import accounts

    named = str(data.get("person") or "").lower()
    return named if shared(config) and named in accounts.team_people(config) else person


def requests(config: dict, comments: list[dict], logins: frozenset[str]) -> tuple[list[tuple[str, dict]], set[str]]:
    """The requests the person's own logins wrote, oldest first, and the ids a reply already answers."""
    found, answered = [], set()
    for comment in comments:
        if str((comment.get("user") or {}).get("login") or "").lower() not in logins:
            continue  # never a request from another person's login
        parsed = parse(comment.get("body", ""))
        if parsed is None:
            continue
        kind, data = parsed
        if kind == "reply":
            answered.add(data["id"])
        else:
            found.append((kind, data))
    return found, answered


def serve(config: dict, person: str, comments: list[dict] | None = None, alive: list | None = None,
          now: float | None = None) -> list[str]:
    """One pass of the host: act on each open, stop, check or preview request for this computer that waits, and reply
    to it. A check request runs in the background (remote_checks.take), which replies when it ends; so does a preview
    request (preview.take_request), whose reply this pass posts once its run has ended (preview.replies). Returns the
    lines."""
    from colony import presence, preview, remote_build, remote_checks

    now = time.time() if now is None else now
    here = presence.computer()
    if comments is None:
        comments = presence.read_comments(config)
    if alive is None:
        alive = presence.everyone(config, now)[0]
    found, answered = requests(config, comments, own_logins(config, person))
    leads = {status.name for status in alive if status.kind == "lead"}
    seen = known(config, comments)  # a request's lead with no status here yet counts as live (known)
    lines = []
    for kind, data in found:
        if kind == "build":
            continue  # remote_build.serve takes build requests, by the host's own logins and accepted people alone
        if data.get("to") != here or data["id"] in answered or now - float(data.get("at") or 0) > PATIENCE:
            continue
        lead = str(data.get("lead") or "")
        if kind in ("open", "check") and lead and lead not in leads and lead in seen \
                or kind == "check" and not lead:
            why = f"its lead {lead} shows no live status here" if lead else "the request names no lead"
            text = f"not opened {data.get('name', '')} on {here}: {why}" if kind == "open" else f"can't run here: {why}"
            post(config, body("reply", {"id": data["id"], "text": text}
                              | ({} if kind == "open" else {"state": "done", "cant": why})))
            answered.add(data["id"])
            lines.append(text)
            continue
        if kind == "check":
            if taken := remote_checks.take(config, data, person):
                lines.append(taken)
            continue
        if kind == "preview":
            if taken := preview.take_request(config, data):
                lines.append(taken)
            continue
        text = open_here(config, data, asker(config, data, person)) if kind == "open" else \
            stop_here(config, data, person)
        post(config, body("reply", {"id": data["id"], "text": text}))
        answered.add(data["id"])
        lines.append(text)
    return lines + remote_build.serve(config, person, comments, now) + preview.replies(config)


def known(config: dict, comments: list[dict]) -> set[str]:
    """The sessions that have a status among `comments`, live or stale, or one `colony stop` cleared. A request's lead
    with none of these is counted live (serve): its fresh request is its newest word, and right after the
    coordination issue moves, the request may reach the new issue before the lead's status does."""
    from colony import presence

    return {status.name for status in presence.read(config, comments)} \
        | {name for comment in comments if (name := presence.cleared(comment.get("body", "")))}


def open_here(config: dict, data: dict, person: str) -> str:
    """Open a requested session on this computer with `colony open`'s rules, and say how it went."""
    from colony import boot, capacity, presence

    here, name, role = presence.computer(), str(data.get("name", "")), str(data.get("role", "builder"))
    if not cli.SESSION_NAME.fullmatch(name):
        return f"not opened {name!r} on {here}: that is not a session's name"
    account = str(data.get("account", ""))
    have = [found for found, folder in host_accounts(config, person) if cli.signed_in(folder)]
    if account and account not in have:  # never open it on another account than the lead placed it on
        return f"not opened {name} on {here}: account {account} is not signed in here; this host has " \
               f"{', '.join(have) or 'no signed-in account'}"
    if role != "lead":  # this computer's own cap holds, whichever computer asked
        room_here = capacity.limits(config, running=len(capacity.local_helpers(config, cli.running_sessions(config))))
        if room_here["running"] >= room_here["helpers"]:
            return f"not opened {name} on {here}: it runs its most helpers, {room_here['running']} of " \
                   f"{room_here['helpers']}"
    args = argparse.Namespace(name=name, person=person, account=str(data.get("account", "")), here=False,
                              dry_run=False, on_host=True, window=True, lead_name=str(data.get("lead", "")),
                              card=str(data.get("card", "")))
    try:
        if role == "lead":
            code = cli.launch(config, args, cli.LEAD, "lead", str(data.get("prompt", "")),
                              title=str(data.get("title", "")))
        else:
            capacity.choose_helper_account(config, args)  # the account's one cap across computers still holds
            orders = boot.helper_brief(config, args.lead_name, fetch=True)  # the lead's published standing orders
            code = cli.launch(config, args, name, "builder",
                              cli.builder_prompt(name, config, orders, card=getattr(args, "card", None)))
    except cli.ColonyError as e:
        return f"not opened {name} on {here}: {e}"
    if code:
        return f"not opened {name} on {here}: claude ended with {code}"
    return f"opened {name} on {here}, account {args.account}"


def open_window(config: dict, title: str, argv: list[str], env: dict[str, str], drop: list[str], root: str) -> int:
    """Open a session in a window of its own on Windows (portable.new_window) and return once it runs, else raise why
    not. The window runs no `claude` line itself: `wt` cut that line at the first `;` of the prompt and could start
    the tab without the session's environment. It runs `colony host-session <file>` (host_session), which reads
    the session's command, the environment it adds and the names it drops from a launch file, and writes how the
    start went beside it. The file holds the session's own variables and settings, never an inherited token."""
    path, status = launch_file(config, title, argv, env, drop)
    launcher = [portable.console_python(), "-X", "utf8", "-m", cli.NAME, "host-session", str(path)]
    kind, registered = portable.window_kind(), registration(config, env)  # from before the window opens
    shown = subprocess.list2cmdline(portable.window_line(launcher, title, root)[0])

    def open_one():
        try:
            return portable.new_window(launcher, title, root, {**os.environ, **env})
        except OSError as e:
            raise cli.ColonyError(f"the {kind} did not open: {e}; the host ran {shown}")
    return started(open_one(), status, kind, registered, again=open_one, shown=shown)


# What a host's cmux workspace runs: host_session from this Colony's own package, which the workspace's shell, started
# by the cmux app with none of the host's environment, would not find by `-m colony` when Colony runs from a folder.
HOST_SESSION = ("import argparse, sys; sys.path.insert(0, sys.argv[1]); from colony import hosting; "
                "sys.exit(hosting.host_session({}, argparse.Namespace(file=sys.argv[2])))")


def open_cmux(config: dict, title: str, argv: list[str], env: dict[str, str], drop: list[str], root: str) -> int:
    """Open a session in a cmux workspace of its own on a macOS host, and return once it runs, else raise why not.
    `cmux new-workspace` ends 0 as soon as the workspace opens, before the session in it starts, so the workspace runs
    the same launcher as a Windows window (open_window, host_session), and the host waits for its word (started)."""
    path, status = launch_file(config, title, argv, env, drop)
    package = str(Path(__file__).resolve().parent.parent)
    launcher = [portable.console_python(), "-X", "utf8", "-c", HOST_SESSION, package, str(path)]
    cmd = [cli.cmux_command() or "cmux", "new-workspace", "--name", title, "--cwd", root,
           "--command", shlex.join(launcher)]
    cmd += [part for key, value in env.items() for part in ("--env", f"{key}={value}")]
    registered = registration(config, env)  # from before the workspace opens
    try:
        code = subprocess.run(cmd).returncode
    except OSError as e:
        raise cli.ColonyError(f"the cmux workspace did not open: {e}")
    if code:
        raise cli.ColonyError(f"cmux ended with {code} before the session started")
    shown = shlex.join(cmd[:cmd.index("--env")] if "--env" in cmd else cmd)  # never the session's env
    return started(None, status, "cmux workspace", registered, shown=shown)


def launch_file(config: dict, title: str, argv: list[str], env: dict[str, str], drop: list[str]) -> tuple[Path, Path]:
    """Write a host-opened session's launch file for host_session, and clear its status file; return both paths."""
    path = cli.launch_path(config, title, ".json")
    status = path.with_suffix(".status.json")
    status.unlink(missing_ok=True)
    claim_path(status).unlink(missing_ok=True)
    path.write_text(json.dumps({"argv": argv, "env": env, "drop": drop, "status": str(status)}), newline="\n")
    return path, status


def claim_path(status: Path) -> Path:
    return status.with_suffix(".claim")


def claim(status: Path, who: str) -> bool:
    """Take a launch once, for the first window whose host_session gets to it or for the host that gave up on it, so
    a second window, or a late one, starts no second session. True for the one that took it."""
    try:
        fd = os.open(claim_path(status), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        f.write(who)
    return True


STARTUP = 20  # seconds a host-opened session runs before its launcher says it started
# Seconds a host waits for a window to run `colony host-session`, which says so at once ("launched"), and after which
# a second window opens, whichever of the two runs it first starting the session. On 2026-12-02 a Windows Terminal tab
# on a loaded Zerzar took about 75 s to run it, past the 60 s the host then waited for the session itself.
OPEN_WAIT = 90
RETRY_AFTER = 45
# seconds a host waits for a helper it opened to register (its wait polls), counted from the open: a helper may need
# well over OPEN_WAIT to start its wait, and taken within SERVE_EVERY of the request, the host still replies before
# the requester's PATIENCE runs out and its fallback opens the helper elsewhere
REGISTER_WAIT = PATIENCE - SERVE_EVERY - 10
SLEEP = time.sleep  # the tests stub it
REPLY_WAIT = PATIENCE + REGISTER_WAIT + SERVE_EVERY  # `open --on` waits: the host may take it late, then wait
REPLY_EVERY = 10  # seconds between that wait's reads of the coordination issue
CLOCK_SKEW = 60  # seconds a host's clock may run behind this one's when its helper's status counts as fresh


def registration(config: dict, env: dict[str, str]):
    """For a helper a host opens: a check that says whether its `colony wait` has polled on this computer since now,
    which is how a session registers with Colony here (its wait's state file, as cli.free_helper reads it). None for
    a lead, which registers under the name it claims."""
    name = str(env.get(cli.SESSION_ENV, "")).lower()
    if not name or name == cli.LEAD:
        return None
    path, since = wait.state_path(config["project"]["name"], name), time.time()

    def registered() -> bool:
        polled = wait.read_json(path, {}).get("polled_at")
        return isinstance(polled, (int, float)) and polled >= since
    return registered


def started(window, status, kind: str, registered=None, again=None, shown: str = "") -> int:
    """Wait until the launcher's status says the session runs and, for a helper (`registered`, registration), until
    its wait has polled here (0), or raise why not: the launcher's error, a window's process or the session ending
    first, with its exit code, no window running the launcher within OPEN_WAIT, or no poll within REGISTER_WAIT. When
    no window has run the launcher after RETRY_AFTER, `again` opens a second one. On giving up the host takes the
    launch (claim), so a window that runs the launcher later starts nothing, and the reply names the command it ran
    (`shown`). A cmux workspace has no process of its own to watch (window None) and opens once."""
    begun, windows = time.monotonic(), [window]
    while True:
        found = wait.read_json(status, {})
        if found.get("state") == "running" and (registered is None or registered()):
            return 0
        if found.get("state") == "failed":
            raise cli.ColonyError(str(found.get("error") or "its launcher failed"))
        if found.get("state") == "ended":
            raise cli.ColonyError(f"the session ended with {found.get('code')} before it registered with "
                                  f"{cli.NAME}: its wait never polled")
        # `wt` ends 0 once the tab opens; a console window's process is the launcher
        for one in windows:
            if one is not None and (code := one.poll()):
                raise cli.ColonyError(f"the {kind} ended with {code} before the session started")
        waited = time.monotonic() - begun
        if found.get("state") in ("launched", "running"):
            if waited >= REGISTER_WAIT:
                raise cli.ColonyError(f"the session runs (process {found.get('pid')}) but did not register with "
                                      f"{cli.NAME} within {REGISTER_WAIT} s: its `{cli.NAME} wait` never polled")
        elif waited >= OPEN_WAIT and claim(status, "host"):
            tries = f"either of two {kind}s, the second opened after {RETRY_AFTER} s," if len(windows) > 1 else \
                f"the {kind}"
            raise cli.ColonyError(f"no session started within {OPEN_WAIT} s: {tries} never ran "
                                  f"`{cli.NAME} host-session`" + (f"; the host ran {shown}" if shown else ""))
        elif again is not None and len(windows) == 1 and waited >= RETRY_AFTER:
            windows.append(again())
        SLEEP(1)


def host_session(config: dict, args) -> int:
    """`colony host-session <file>`, what a host's window runs (open_window): take the launch (claim), else end at
    once, since another window started its session or the host gave up on it; write "launched", start the session's
    command with its environment, write "running" to the status file once it has run STARTUP seconds, else "failed"
    with why, and return the session's exit code."""
    data = json.loads(Path(args.file).read_text())
    status, argv = Path(data["status"]), [str(part) for part in data["argv"]]
    if not claim(status, f"launcher {os.getpid()}"):
        print(f"{cli.NAME}: this launch was already taken, by another window or by the host that gave up on it")
        return 0
    wait.write_json(status, {"state": "launched", "pid": os.getpid()})
    env = {**{key: value for key, value in os.environ.items() if key not in data.get("drop", [])}, **data["env"]}
    try:
        session = subprocess.Popen([portable.program(argv[0]), *argv[1:]], env=env)
    except OSError as e:
        wait.write_json(status, {"state": "failed", "error": f"{argv[0]} did not run: {e}"})
        return 1
    try:
        code = session.wait(timeout=STARTUP)
    except subprocess.TimeoutExpired:
        wait.write_json(status, {"state": "running", "pid": session.pid})
        code = session.wait()
        wait.write_json(status, {"state": "ended", "code": code, "pid": session.pid})  # the host may still wait on it
        return code
    wait.write_json(status, {"state": "failed", "error": f"{argv[0]} ended with {code} within {STARTUP} s"})
    return code


def stop_here(config: dict, data: dict, person: str) -> str:
    """Stop a requested session on this computer. A request that names a lead, from closing that lead (stop.close),
    stops only a helper this computer's own records give that lead (boot.group_helpers), and a helper kept for its
    uncommitted work is told to the lead."""
    from colony import boot, folders, presence, stop

    here, name = presence.computer(), str(data.get("name", ""))
    lead = str(data.get("lead") or "").lower()
    if lead and name.lower() not in boot.group_helpers(config, lead):
        return f"not stopped {name} on {here}: this computer holds no record of {lead} as its lead"
    try:
        stopped, kept = stop.close(config, [name], force=data.get("force") is True)
    except stop.Missing as e:
        return f"not stopped {name} on {here}: {e}; " + "; ".join(stop.leftovers(config, e.names, person=person))
    except cli.ColonyError as e:
        return f"not stopped {name} on {here}: {e}"
    if kept:
        if lead:
            folders.tell(config, lead, f"kept {name} on {here} when you closed: its folder holds uncommitted work; "
                                       f"commit it, or run `{cli.NAME} stop {name} --on {here} --force`",
                         presence.host_name(here))
        return f"not stopped {name} on {here}: its folder holds uncommitted work"
    stop.tell_stopped(config, stopped, kept)
    return f"stopped {name} on {here}"


ORPHANS = "orphans"  # the orphaned helpers a host kept for their uncommitted work and said so once, under ~/.colony/<project>/


def lead_gone_since(config: dict, alive: list, gone: list, comments: list[dict]) -> dict[str, float]:
    """Each lead that shows no live status, with when it went: its newest status's time plus presence.STATUS_STALE,
    or the time `colony stop` cleared its status (presence.cleared), the later of the two. A team login's comment
    alone counts (presence.by_team)."""
    from colony import presence

    live = {status.name.lower() for status in alive if status.kind == "lead"}
    since: dict[str, float] = {}
    for status in gone:
        if status.kind == "lead" and status.name.lower() not in live:
            since[status.name.lower()] = max(since.get(status.name.lower(), 0.0), status.at + presence.STATUS_STALE)
    logins = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    for comment in comments:
        name = presence.cleared(comment.get("body", ""))
        if not name or name in live or not presence.by_team(comment, logins):
            continue
        try:
            at = float(calendar.timegm(time.strptime(comment.get("updated_at") or "", wait.STAMP)))
        except ValueError:
            continue
        since[name] = max(since.get(name, 0.0), at)
    return since


def stop_orphans(config: dict, alive: list | None = None, gone: list | None = None,
                 comments: list[dict] | None = None, now: float | None = None) -> list[str]:
    """The host's pass over its own helpers: stop each one whose lead has shown no live status for [watch]
    orphan_minutes (lead_gone_since), so a lead that died without a stop leaves no helper behind. A helper's lead is
    the one its own session's environment names, else the one Colony noted opening it for (capacity.remember_opened);
    a lead never seen in a status counts as live. Each stop says so in one line on the coordination issue, and a helper
    kept for its uncommitted work says so once. Returns the lines."""
    from colony import capacity, presence, stop, watch

    now = time.time() if now is None else now
    if alive is None or gone is None:
        alive, gone = presence.everyone(config, now)[:2]
    if comments is None:
        comments = presence.read_comments(config)
    since = lead_gone_since(config, alive, gone, comments)
    limit = watch.settings(config).orphan_minutes * 60
    project, here = config["project"]["name"], presence.computer()
    opened = capacity.read(project, "opened")
    told = wait.read_json(wait.state_path(project, ORPHANS), {})
    told = told if isinstance(told, dict) else {}
    lines, seen = [], set()
    for agent in cli.running_sessions(config):
        name = capacity.short(config, agent)
        if not name or capacity.is_lead(name):
            continue
        seen.add(name)
        entry = opened.get(name) if isinstance(opened.get(name), dict) else {}
        lead = str((agent.get("env") or {}).get(wait.LEAD_ENV) or entry.get("lead") or "").lower()
        lead = wait.moved_lead(project, name, lead) if lead else lead  # a helper that moved serves its new lead
        if not lead or lead not in since or now - since[lead] < limit:
            continue
        minutes = int((now - since[lead]) // 60)
        try:
            stopped, kept = stop.close(config, [name], missing_ok=True)
        except (cli.ColonyError, OSError, ValueError) as e:
            lines.append(f"{name}'s lead {lead} is gone, but {name} didn't stop: {e}")
            continue
        if stopped:
            text = f"{presence.host_name(here)} stopped {name} on {here}: its lead {lead} has shown no live status " \
                   f"for {minutes} minutes"
        elif kept and told.get(name) != lead:
            told[name] = lead
            text = f"{presence.host_name(here)} kept {name} on {here}, whose lead {lead} has shown no live status for " \
                   f"{minutes} minutes: its folder holds uncommitted work; commit it, or run " \
                   f"`{cli.NAME} stop {name} --on {here} --force`"
        else:
            continue
        post(config, text)
        lines.append(text)
    wait.write_json(wait.state_path(project, ORPHANS), {name: lead for name, lead in told.items() if name in seen})
    return lines


def stop_for_memory(config: dict, items: list[dict] | None = None, now: float | None = None) -> list[str]:
    """The host's pass under standing order p35, which closes a helper when its computer is short of memory, longest
    idle first: while this computer's free memory is under [machine] min_free_memory_gb (capacity.memory_floor), stop
    one of its own helpers that holds no open card on the board, the one idle longest: since its last card closed,
    else since Colony opened it (capacity.remember_opened). One a pass, so the next pass reads the memory again; a
    helper kept for its uncommitted work makes way for the next. The stop says why in one line on the coordination
    issue. Returns the lines."""
    from colony import board, capacity, cards, presence, stop

    why = capacity.memory_floor(config)
    if not why:
        return []
    now = time.time() if now is None else now
    if items is None:
        found = board.find_board(config) if cards.takes_next(config) else None
        items = board.items(found) if found is not None else []
    held = {cards.card_helper(item) for item in items if board.is_open_card(item)}
    project, here = config["project"]["name"], presence.computer()
    opened = capacity.read(project, "opened")
    idle = []
    for agent in cli.running_sessions(config):
        name = capacity.short(config, agent)
        if not name or capacity.is_lead(name) or name in held:
            continue
        closed = [datetime.fromisoformat(item["closedAt"].replace("Z", "+00:00")).timestamp() for item in items
                  if item.get("closedAt") and cards.card_helper(item) == name]
        entry = opened.get(name) if isinstance(opened.get(name), dict) else {}
        idle.append((max(closed) if closed else float(entry.get("at") or now), name))
    for since, name in sorted(idle):
        try:
            stopped, _ = stop.close(config, [name], missing_ok=True)
        except (cli.ColonyError, OSError, ValueError):
            continue
        if stopped:
            text = f"{presence.host_name(here)} stopped {name} on {here}: {why}, and {name} has had no card for " \
                   f"{int((now - since) // 60)} minutes, the longest of its helpers here (p35)"
            post(config, text)
            return [text]
    return []


# The lead's side


def check_pending(config: dict, comments: list[dict] | None = None, now: float | None = None) -> list[str]:
    """For the lead's wait: each request a host answered is dropped, with its reply as a line, and each one with no
    reply within REPLY_WAIT falls back to this computer's wave queue, and the lead hears it. A host takes a request
    within PATIENCE and may then wait REGISTER_WAIT for the helper, so a fallback at PATIENCE opened a helper whose
    host's "opened" came a little later a second time."""
    from colony import capacity, presence

    held = wait.read_json(pending_path(config), {})
    if not held:
        return []
    now = time.time() if now is None else now
    if comments is None:
        comments = presence.read_comments(config)
    logins = frozenset().union(*(own_logins(config, str(data.get("person", ""))) for data in held.values()))
    parsed = [parse(comment.get("body", "")) for comment in comments
              if str((comment.get("user") or {}).get("login") or "").lower() in logins]
    replies = {found[1]["id"]: str(found[1].get("text", "")) for found in parsed if found and found[0] == "reply"}
    lines = []
    for key, data in list(held.items()):
        if key in replies:
            lines.append(replies[key])
            del held[key]
            not_opened(config, data, replies[key])
        elif now - float(data.get("at") or 0) > REPLY_WAIT:
            del held[key]
            if data.get("role") == "lead":
                lines.append(f"{data['to']} did not reply on {data['name']} within {REPLY_WAIT // 60} minutes: open "
                             "it again here")
                continue
            if data.get("queued"):  # `--on <computer> --queue`: its own queue asks that computer again, never here
                lines.append(f"{data['to']} did not reply on {data['name']} within {REPLY_WAIT // 60} minutes, so its "
                             f"queue asks {data['to']} again at its next free slot")
                continue
            log = capacity.state(config["project"]["name"], "helpers-waves").with_suffix(".log")
            capacity.spawn([sys.executable, "-m", cli.NAME, "open-later", "1", "--lead", data.get("lead") or "",
                            "--taken", data["name"], "--here-only",  # opens here, never as another request
                            *(["--person", data["person"]] if data.get("person") else [])], log)
            lines.append(f"{data['to']} did not reply on {data['name']} within {REPLY_WAIT // 60} minutes, so one "
                         "helper waits in this computer's wave queue instead")
    wait.write_json(pending_path(config), held)
    return lines


# Placement: a project keeps an area's cards on the systems [placement] names, such as its backend off Windows


SYSTEM_NAMES = {"windows": "Windows", "darwin": "macOS", "linux": "Linux"}


def placement(config: dict) -> dict[str, list[str]]:
    """`[placement]`: each `[checks] areas` name whose cards run only on the systems it lists; empty when unset."""
    return {name: list(systems) for name, systems in (config.get("placement") or {}).items()}


def validate(config: dict) -> None:
    """Refuse a `[placement]` that names an area `[checks] areas` doesn't hold or a system other than windows, darwin
    and linux, so a typo never leaves an area's cards free to go anywhere."""
    from colony import batch, presence

    areas = batch.check_areas(config)
    for name, systems in (config.get("placement") or {}).items():
        if name not in areas:
            raise cli.ColonyError(f"[placement] names {name!r}, which [checks] areas doesn't hold")
        if not isinstance(systems, list) or not systems or any(system not in presence.OS_NAMES for system in systems):
            raise cli.ColonyError(f"[placement] {name} lists systems from {', '.join(presence.OS_NAMES)}, such as "
                                  '["darwin", "linux"]')


def kept_to(config: dict, paths: list[str]) -> tuple[list[str], list[str]]:
    """The placed areas a card's planned paths touch, and the systems all of them allow; ([], []) when it touches
    none. A path touches an area that holds it, and a folder an area inside it too, as `apps/` touches `apps/api/`."""
    from colony import batch

    areas, kept = batch.check_areas(config), placement(config)
    touched = list(dict.fromkeys(
        name for name in kept for path in paths
        if batch.matches(path, areas[name]) or path.endswith("/") and any(p.startswith(path) for p in areas[name])))
    if not touched:
        return [], []
    return touched, [system for system in kept[touched[0]] if all(system in kept[name] for name in touched)]


def system_of(alive: list, computer: str) -> str:
    """A computer's system: this one's own, else the one its host status names; "" when unknown."""
    from colony import host, presence

    if computer == presence_computer():
        return host.system()
    return next((str(s.host.get("os") or "") for s in presence.hosts(alive) if s.computer == computer), "")


def misplaced(config: dict, alive: list, card: int, paths: list[str], helper: str, computer: str, lead: str) -> str:
    """Why `helper`, on `computer`, may not work card `card`, whose planned paths are `paths`, or "" when it may: the
    card touches an area [placement] keeps off that computer's system. A computer whose system is unknown passes. The
    refusal ends with the lead's next step as one command (fitting)."""
    areas, systems = kept_to(config, paths)
    found = system_of(alive, computer) if areas and computer else ""
    if not found or found in systems:
        return ""
    kept = " or ".join(SYSTEM_NAMES[system] for system in systems) if systems else "no one system"
    return (f"card #{card} touches {', '.join(areas)}, which [placement] keeps on {kept}, and {helper} runs on "
            f"{SYSTEM_NAMES[found]} ({computer}): {fitting(config, alive, card, helper, systems, lead)}")


def fitting(config: dict, alive: list, card: int, helper: str, systems: list[str], lead: str) -> str:
    """The lead's next step for a card a helper's system can't take, as one command: start a live helper of its own
    on a fitting system, else open one on this computer or on a live host that fits."""
    from colony import presence

    for status in sorted(alive, key=lambda s: s.name):
        if status.kind == "helper" and status.name != helper and status.lead.lower() == lead.lower() \
                and system_of(alive, status.computer) in systems:
            return f'hand it to {status.name}, on {status.computer}: `{cli.NAME} post {card} {status.name} "start: …"`'
    name = cli.free_helper(config, alive)
    if system_of(alive, presence_computer()) in systems:
        return f"open a helper here: `{cli.NAME} open {name}`"
    for status in sorted(hosts(alive), key=lambda s: s.computer):
        if str(status.host.get("os") or "") in systems:
            return f"open a helper on {status.computer}: `{cli.NAME} open {name} --on {status.computer}`"
    kept = " or ".join(SYSTEM_NAMES[system] for system in systems) or "one system"
    return f"no live helper or host runs {kept}: run `{cli.NAME} host` on such a computer, then open one there"


def check_start(config: dict, card: int, helper: str, lead: str) -> None:
    """Refuse a lead's start line that hands card `card` to a live helper on a system [placement] keeps the card's
    area off (misplaced). Nothing is read without a [placement] table, and a helper with no live status passes."""
    if not placement(config):
        return
    from colony import cards, presence

    found = json.loads(wait.gh("issue", "view", str(card), "--repo", config["project"]["repo"], "--json", "body"))
    alive = presence.everyone(config)[0]
    status = next((s for s in alive if s.kind == "helper" and s.name == helper), None)
    if status is None:
        return
    why = misplaced(config, alive, card, cards.planned_paths(found.get("body") or ""), helper, status.computer, lead)
    if why:
        raise cli.ColonyError(f"{helper} can't start #{card}: {why}")
