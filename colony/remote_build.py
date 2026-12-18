"""A whole `colony build` runs on a `colony host` computer: one build request goes there, one reply comes back, and
nothing else passes between the two computers.

`colony build` on the lead's computer picks where the build runs (place): `--on <computer>` names a live host, and
with `[build] hosts = true` the rules a lead's opens use pick it (hosting.choose: this computer's room and load,
`[pool] prefer_hosts`, the account, picked first under its one cap across computers, signed in there). With neither
the build runs here and nothing reads the coordination issue, as before. For a host, `ask` posts one build request
on the coordination issue (hosting.body): the plan's text, which holds the person's words, or the words alone for
`--request`, the name, the base branch, a `--from` branch, the reviewer placement, the account and the person. Then
it waits (wait_reply) for the host's "taken" reply, which the host edits in place as the build moves from step to
step, and for its one final reply: the status line, the pull request and where the record is. The command ends on
the same line and exit code a build here ends on. A request no host takes within TAKE_WAIT, a host whose status goes
stale, and no result within RESULT_WAIT end it blocked, saying so; a request not taken is cancelled with a reply, so
the host never starts it late. `colony build --status <name>` reads the replies again at any time (status).

The host's serve pass (hosting.serve) hands build requests to `serve`. It takes one only when it names this computer,
is younger than hosting.PATIENCE and no reply answers it, and one of the host person's own logins wrote it
(owner_logins), or, with `[pool] shared_hosts`, a teammate's login, by the same rule an open request from a teammate
counts (hosting.team_logins). The build runs for the person whose login wrote the request (login_person), never for
the person a request merely names, so a teammate can't ask a build as the host's own person. Any other login's build
request is ignored, and the host's log says so once. Before it starts anything it checks what the build needs here
(unfit): the plan, the clone and its origin, the base branch there, gh auth, the account signed in here, room, and the
name free; it replies "not started" with the reason when one lacks. Then it starts `colony build --hosted <request>`
in the background (start), which runs the same build code with this computer's clone and accounts (run_hosted): the
builder, the reviewer, the fix rounds, the checks, the gate record and the ready mark all happen here. Each pass
edits the "taken" reply when the step moves and posts the final reply once the build ends, or, when its process
ended with no result, says so with where its log and work are (replies). The build goes on whether the lead's
computer still waits or not, and its reply stays on the issue.

A teammate's build asks more of a host than a teammate's helper does: a whole plan, whose check commands code runs
here. So it gets the narrower rules (teammate_config): it runs on the account the request names, one `[pool]
shared_hosts` offers here, but never on an account of the host person's own or one that shares its settings folder,
and it sees no account but its person's own and the shared ones, so no step, a rate-limited one included, moves to
the host person's. It builds in a worktrees folder of its own, `<worktrees>/teammates/<person>`, and a plan whose
files or checks name a path outside the repo is refused (outside_paths). Its sessions still run as the host owner's
operating-system user, and can read and change what that user can: docs/safety.md says what this does and does not
cover.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

from colony import cli, portable, wait

HOSTED = "hosted-builds"  # ~/.colony/<project>/hosted-builds.json: each build request this host took or refused
KEEP = 100  # the newest requests hosted-builds.json keeps
READ_EVERY = 60  # seconds between the lead's reads of the coordination issue while it waits
RESULT_WAIT = 12 * 3600  # seconds the lead waits for a taken build's result before it stops waiting
MOST = 60_000  # characters a request may hold: GitHub takes a comment of at most 65,536
SLEEP = time.sleep  # the tests stub these
CLOCK = time.time
running: dict[str, subprocess.Popen] = {}  # the builds this host process started, by request id
ignored: set[str] = set()  # the build requests from logins this host doesn't serve, logged once


def take_wait() -> int:
    """Seconds the lead waits for a host to take its request: the host's PATIENCE and two of its passes."""
    from colony import hosting

    return hosting.PATIENCE + 2 * hosting.SERVE_EVERY


# The lead's side


def place(config: dict, args, b):
    """The live host the build runs on, or None for this computer. `--on <computer>` names it, and must name a live
    host with room, else nothing starts; this computer's own name runs it here. With `[build] hosts = true` the
    computer with the most room for the build's account goes (hosting.choose). Otherwise None, with no read of
    GitHub."""
    from colony import build, hosting, presence

    on = getattr(args, "on", None)
    if not on and not build.settings(config)["hosts"]:
        return None
    if on == presence.computer():
        return None
    try:
        alive = presence.everyone(config)[0]
    except (cli.ColonyError, OSError, ValueError, KeyError) as e:
        if on:
            raise cli.ColonyError(f"colony build --on {on}: the live hosts can't be read: {e}") from None
        print(f"colony build {b.name}: the live hosts can't be read ({e}), so it runs here", flush=True)
        return None
    pick = argparse.Namespace(hosts=True, on=on, account=b.account[0])
    try:
        found = hosting.choose(config, pick, b.account[0], alive)
    except cli.ColonyError as e:
        raise cli.ColonyError(f"colony build --on {on}: {e}") from None
    if found is None:
        if hosting.hosts(alive):
            print(f"colony build {b.name}: runs here, since no live host where account {b.account[0]} is signed in "
                  "has more room than this computer", flush=True)
        return None
    if on and not hosting.calm(config, found):
        raise cli.ColonyError(f"colony build --on {on}: {on} has no room now ({presence.room_line(found.host)}), so "
                              f"nothing started: run it later, or here with --on {presence.computer()}")
    return found


def read(config: dict) -> list[dict]:
    """The coordination issue's comments, or none when GitHub can't be read this time."""
    from colony import presence

    try:
        return presence.read_comments(config)
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return []


def author(comment: dict) -> str:
    return str((comment.get("user") or {}).get("login") or "").lower()


def reply_logins(config: dict, person: str, host_person: str) -> frozenset[str]:
    """Whose replies to a build request count: the asking person's own logins (hosting.own_logins) and the host
    person's, which the host replies as. The host's own status counts only from those (presence.read)."""
    from colony import boot, hosting

    return hosting.own_logins(config, person) | boot.person_logins(config, host_person)


def replies_to(comments: list[dict], key: str, logins: frozenset[str]) -> list[dict]:
    """The replies to request `key` from `logins`, oldest first, each its hidden data."""
    from colony import hosting

    found = []
    for comment in comments:
        if author(comment) not in logins:
            continue
        parsed = hosting.parse(comment.get("body", ""))
        if parsed and parsed[0] == "reply" and parsed[1]["id"] == key:
            found.append(parsed[1])
    return found


def build_requests(comments: list[dict], logins: frozenset[str], name: str = "") -> list[dict]:
    """The build requests `logins` wrote, oldest first, those for build `name` alone when it is given."""
    from colony import hosting

    found = []
    for comment in comments:
        parsed = hosting.parse(comment.get("body", "")) if author(comment) in logins else None
        if parsed and parsed[0] == "build" and (not name or str(parsed[1].get("name", "")) == name):
            found.append(parsed[1])
    return found


def host_person(config: dict, comments: list[dict], computer: str) -> str:
    """The person whose host runs on `computer`, from its newest status, live or gone; "" when none shows."""
    from colony import presence

    try:
        statuses = presence.read(config, comments)
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return ""
    found = [s for s in statuses if s.kind == "host" and s.computer == computer]
    return max(found, key=lambda s: s.at).person if found else ""


def host_live(config: dict, comments: list[dict], computer: str, now: float) -> bool:
    """Whether `computer`'s host status, as one of its person's logins wrote it, is younger than
    presence.STATUS_STALE."""
    from colony import presence

    try:
        statuses = presence.read(config, comments)
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return True  # what can't be read says nothing about the host
    return any(s.kind == "host" and s.computer == computer and now - s.at < presence.STATUS_STALE for s in statuses)


def asked_before(config: dict, comments: list[dict], name: str, person: str) -> dict | None:
    """The newest build request of this name the person asked a host for, unless its host replied that it did not
    start it, so two builds of one name never run on two computers."""
    from colony import hosting

    logins = hosting.own_logins(config, person)
    for data in reversed(build_requests(comments, logins, name)):
        said = replies_to(comments, data["id"], logins | frozenset(author(c) for c in comments))
        if not any(r.get("started") is False or str(r.get("text", "")).startswith("cancelled ") for r in said):
            return data
    return None


def ask(config: dict, args, b, host) -> int:
    """Post the one build request for `host` and wait for its result (wait_reply). Returns the build's exit code."""
    from colony import build, hosting, presence

    comments = read(config)
    if earlier := asked_before(config, comments, b.name, b.person):
        raise cli.ColonyError(f"colony build {b.name}: a build of that name was asked of {earlier.get('to')} already: "
                              f"`{cli.NAME} build --status {b.name}` reads it, or pass another --name")
    words = getattr(args, "request", None) or ""
    plan = "" if words else Path(args.plan).expanduser().read_text()
    data = {"id": uuid.uuid4().hex[:12], "to": host.computer, "name": b.name, "plan": plan, "request": words,
            "base": b.project["base"], "from_branch": getattr(args, "from_branch", None) or "",
            "review": b.placement, "account": b.account[0], "person": b.person, "lead_computer": presence.computer(),
            "at": time.time()}
    text = hosting.body("build", data)
    if len(text) > MOST:
        raise cli.ColonyError(f"colony build {b.name}: the plan is {len(plan):,} characters, too long for one build "
                              f"request on GitHub ({MOST:,} at most): shorten it, or run it here")
    hosting.post(config, text)
    print(f"colony build {b.name}: runs on {host.computer}, account {b.account[0]}: one build request is posted, and "
          f"its host replies when it takes it and when it ends. `{cli.NAME} build --status {b.name}` reads where it "
          "stands.", flush=True)
    return wait_reply(config, data, host.computer, host.person or host_person(config, comments, host.computer),
                      build.EXIT)


def wait_reply(config: dict, data: dict, computer: str, person_there: str, codes: dict) -> int:
    """Wait for the host's replies to one build request, printing each step it reaches, and end as a build here ends:
    the final reply's status line, pull request and record, and its exit code. Blocked, with what to do, when no host
    takes it within take_wait (then it is cancelled), when the host's status goes stale, or when no result comes
    within RESULT_WAIT; the build itself, once taken, goes on on the host either way."""
    from colony import hosting

    name, logins = data["name"], reply_logins(config, str(data.get("person", "")), person_there)
    asked, taken, step = CLOCK(), None, ""
    while True:
        comments = read(config)
        said = replies_to(comments, data["id"], logins)
        final = next((r for r in said if r.get("state") == "done"), None)
        if final is not None:
            return ended(final, computer, name, codes)
        progress = next((r for r in said if r.get("state") == "taken"), None)
        now = CLOCK()
        if progress is not None:
            taken = taken or now
            if progress.get("step") and progress["step"] != step:
                step = progress["step"]
                print(f"colony build {name} on {computer}: {step}", flush=True)
        elif now - asked > take_wait():
            hosting.post(config, hosting.body("reply", {"id": data["id"], "text": f"cancelled {name} on {computer}: "
                                                        "not taken in time, so it must not start"}))
            teammate = person_there and person_there != data.get("person")
            return lead_ended(name, f"{computer} did not take the build request within {take_wait() // 60} minutes, "
                                    "so nothing was built there and the request is cancelled"
                              + ("; a host takes a teammate's build only with [pool] shared_hosts = true on both "
                                 "computers" if teammate else ""),
                              f"run it again, here with --on {data.get('lead_computer') or 'this computer'}, or on "
                              "another host", codes)
        if not host_live(config, comments, computer, now):
            return lead_ended(name, f"{computer}'s host has shown no status for 15 minutes, so this computer stops "
                                    "waiting" + (f" at step {step}" if step else ""),
                              f"the build goes on there if it was taken and the host comes back, and `{cli.NAME} "
                              f"build --status {name}` reads its reply then; nothing it did is lost", codes)
        if taken is not None and now - taken > RESULT_WAIT:
            return lead_ended(name, f"{computer} took it but sent no result within {RESULT_WAIT // 3600} hours",
                              f"`{cli.NAME} build --status {name}` reads its reply when it comes", codes)
        SLEEP(READ_EVERY)


def ended(final: dict, computer: str, name: str, codes: dict) -> int:
    """Print a host's final reply as a build here ends, and return its exit code."""
    from colony import build

    status = final.get("status") if final.get("status") in build.STATUSES else build.BLOCKED
    why, pr = str(final.get("why") or final.get("text") or "no reason given"), str(final.get("pr") or "")
    record = f"{computer}: {final['record']}" if final.get("record") else f"none: {computer} did not start it"
    print(f"colony build {name}: {status}: {why}." + (f" {pr}" if pr else "") + f" (ran on {computer})"
          f"\nNext: {build.NEXT[status]}.\nRecord: {record}", flush=True)
    return codes[status]


def lead_ended(name: str, why: str, then: str, codes: dict) -> int:
    from colony import build

    print(f"colony build {name}: {build.BLOCKED}: {why}.\nNext: {then}.\nRecord: none on this computer", flush=True)
    return codes[build.BLOCKED]


def status(config: dict, name: str) -> int | None:
    """`colony build --status <name>` for a build this person asked a host for: where it stands by the host's replies,
    with no model turn. None when no such request is on the coordination issue."""
    from colony import hosting

    comments = read(config)
    person = cli.person_of(config, argparse.Namespace(person=None))
    asked = build_requests(comments, hosting.own_logins(config, person), name)
    if not asked:
        return None
    data = asked[-1]
    computer = str(data.get("to", ""))
    said = replies_to(comments, data["id"], reply_logins(config, person, host_person(config, comments, computer)))
    final = next((r for r in said if r.get("state") == "done"), None)
    progress = next((r for r in said if r.get("state") == "taken"), None)
    if final is not None:
        print(f"build {name} on {computer}: {final.get('status')}: {final.get('why') or final.get('text')}")
        if final.get("pr"):
            print(f"pull request: {final['pr']}")
        if final.get("record"):
            print(f"record: {computer}: {final['record']}")
    elif progress is not None:
        print(f"build {name} on {computer}: running, step {progress.get('step') or 'starting'}")
        print(f"its reports there: {progress.get('reports', '')}")
    elif any(str(r.get("text", "")).startswith("cancelled ") for r in said):
        print(f"build {name} on {computer}: cancelled, since {computer} did not take it in time")
    else:
        print(f"build {name} on {computer}: asked, and not taken yet")
    return 0


# The host's side


def owner_logins(config: dict, person: str) -> frozenset[str]:
    """The host person's own logins, `[people.<person>] login` and this computer's gh login: whose build requests a
    host runs as its own person's, `[pool] shared_hosts` or not."""
    table = config.get("people", {}).get(person, {})
    given = table.get("login", "") if isinstance(table, dict) else ""
    logins = {str(item).lower() for item in (given if isinstance(given, list) else [given]) if item}
    return frozenset(logins | ({login} if (login := cli.gh_login()) else set()))


def login_person(config: dict, login: str) -> str:
    """The one team person whose `[people.<person>] login` is `login`, or "" when none is, or several are."""
    found = []
    for person, table in config.get("people", {}).items():
        given = table.get("login", "") if isinstance(table, dict) else ""
        if login in {str(item).lower() for item in (given if isinstance(given, list) else [given]) if item}:
            found.append(person.lower())
    return found[0] if len(found) == 1 else ""


def hosted_path(config: dict) -> Path:
    return wait.state_path(config["project"]["name"], HOSTED)


def hosted(config: dict) -> dict[str, dict]:
    held = wait.read_json(hosted_path(config), {})
    return held if isinstance(held, dict) else {}


def remember(config: dict, entry: dict) -> None:
    """Keep one request's entry in hosted-builds.json, the newest KEEP."""
    held = hosted(config)
    held[entry["id"]] = entry
    wait.write_json(hosted_path(config), dict(list(held.items())[-KEEP:]))


def folder(config: dict) -> Path:
    """Where the host keeps each build request it took and its log."""
    return wait.state_path(config["project"]["name"], HOSTED).parent / "hosted"


def root() -> Path:
    """This host's clone, where it runs."""
    return Path(cli.repo_root())


def requests_here(config: dict, person: str, comments: list[dict]) -> tuple[list[tuple[dict, str, str]], set[str]]:
    """The build requests this host may take, oldest first, each with the login that wrote it and whose build it is:
    the host person's for their own logins (owner_logins), and with `[pool] shared_hosts` a teammate's for a team
    login (hosting.team_logins), the person whose login it is (login_person); and the ids a reply from those logins
    answers, the asker's own cancel among them. Any other login's build request for this computer comes back once with
    no person, for the log."""
    from colony import hosting, presence

    own = owner_logins(config, person)
    team = hosting.team_logins(config) if hosting.shared(config) else frozenset()
    found, answered, here = [], set(), presence.computer()
    for comment in comments:
        login = author(comment)
        parsed = hosting.parse(comment.get("body", ""))
        if parsed is None:
            continue
        kind, data = parsed
        if kind == "reply" and (login in own or login in team):
            answered.add(data["id"])
        elif kind == "build" and login in own:
            found.append((data, login, person))
        elif kind == "build" and login in team:
            found.append((data, login, login_person(config, login) or "?"))
        elif kind == "build" and data.get("to") == here and data["id"] not in ignored:
            ignored.add(data["id"])
            found.append((data, login, ""))  # serve logs it and takes nothing
    return found, answered


def serve(config: dict, person: str, comments: list[dict], now: float) -> list[str]:
    """For the host's serve pass (hosting.serve): take each build request for this computer that waits (take), then
    edit each running build's "taken" reply and post each ended one's final reply (replies). Returns the lines."""
    from colony import hosting, presence

    here, lines = presence.computer(), []
    found, answered = requests_here(config, person, comments)
    held = hosted(config)
    for data, login, runs_for in found:
        if data.get("to") != here or data["id"] in answered or data["id"] in held \
                or now - hosting._number(data.get("at")) > hosting.PATIENCE:
            continue
        if not runs_for:
            lines.append(f"ignored build request {data.get('name')} from {login}: not one of {person}'s logins"
                         + (", nor a team login" if hosting.shared(config) else ", and [pool] shared_hosts is off"))
            continue
        lines.append(take(config, data, login, runs_for, person))
    return lines + replies(config)


def refuse(config: dict, data: dict, entry: dict, why: str) -> str:
    from colony import build, hosting, presence

    text = f"not started {data.get('name')} on {presence.computer()}: {why}"
    hosting.post(config, hosting.body("reply", {"id": data["id"], "state": "done", "status": build.BLOCKED,
                                                "why": f"not started: {why}", "started": False, "text": text}))
    remember(config, {**entry, "status": build.BLOCKED, "why": why, "started": False, "replied": True})
    return text


def take(config: dict, data: dict, login: str, runs_for: str, owner: str) -> str:
    """Take one build request: check what it needs here (unfit), and reply "not started" with why when one lacks;
    else start it in the background (start) and reply that it is taken, a reply each later pass edits as the build
    moves (replies). Returns the host's line."""
    from colony import build, hosting, presence, remote_checks

    here, name, teammate = presence.computer(), str(data.get("name", "")), runs_for != owner
    entry = {"id": data["id"], "name": name, "asked_by": login, "person": runs_for, "teammate": teammate,
             "lead_computer": str(data.get("lead_computer", "")), "base": str(data.get("base", "")),
             "account": "", "at": time.time()}
    held = folder(config)
    plan = held / f"{data['id']}.plan.toml"
    why, account = unfit(config, data, runs_for, owner, plan)
    if why:
        return refuse(config, data, entry, remote_checks.scrub(config, why))
    request, log = held / f"{data['id']}.json", held / f"{data['id']}.log"
    wait.write_json(request, {**data, "plan_file": str(plan) if data.get("plan") else "", "account": account,
                              "person": runs_for, "owner": owner, "teammate": teammate, "asked_by": login,
                              "computer": here})
    entry.update(account=account, request=str(request), log=str(log),
                 reports=str(build.reports_of(config_for(config, runs_for, owner), name)))
    try:
        pid = START(config, request, log)
    except (OSError, subprocess.SubprocessError) as e:
        return refuse(config, data, entry, f"the build did not start here: {e}")
    text = f"taken: build {name} runs on {here}, account {account}, for {runs_for}" + \
        (f", asked by {login}" if teammate else "") + "; step: starting"
    comment = hosting.post(config, hosting.body("reply", {"id": data["id"], "state": "taken", "step": "starting",
                                                          "text": text, "reports": entry["reports"]}))
    remember(config, {**entry, "pid": pid, "comment": comment, "step": "starting", "started": True, "replied": False})
    return f"took build {name} for {runs_for}" + (f" (asked by {login})" if teammate else "") + f", account {account}"


PATH_WORD = re.compile(r"(?:^|\s)(~|/|\.\.(?:/|\s|$)|[A-Za-z]:[\\/])")  # a word that names a path outside the repo


def outside_paths(plan) -> str:
    """Why a teammate's plan names a path outside the repo, or "": a card's files that are absolute, start
    with ~ or climb out with .., and check commands with such a word."""
    for card in plan.cards:
        for path in card.files:
            if path.startswith(("/", "~", "\\")) or re.match(r"[A-Za-z]:[\\/]", path) or ".." in Path(path).parts:
                return f"card {card.title!r} names {path}, a path outside the repo"
        for cmd in card.checks:
            if PATH_WORD.search(cmd):
                return f"card {card.title!r}'s check `{cmd}` names a path outside the repo"
    return ""


def unfit(config: dict, data: dict, runs_for: str, owner: str, plan_path: Path) -> tuple[str, str]:
    """Why this host can't run the build request now, "" when it can, and the account it runs on: a build's name and a
    plan that reads (for a teammate, one that names no path outside the repo, and a request that names the person whose
    login wrote it), the headless pilot on here,
    the account signed in here (account_for), a clone with an origin, the base branch and any `--from` branch there,
    gh signed in, the name free here, and room."""
    from colony import build, capacity

    name, teammate = str(data.get("name", "")), runs_for != owner
    if not re.fullmatch(r"[\w.-]+", name):
        return f"{name!r} is not a build's name", ""
    if teammate and (runs_for == "?" or str(data.get("person", "")).lower() != runs_for):
        return (f"the request names the person {data.get('person')!r}, and the login that wrote it is "
                + (f"{runs_for}'s" if runs_for != "?" else "no one team person's alone")
                + ": a build runs only for the person whose login asks"), ""
    try:
        if not build.headless_on(config):
            return ("this host's colony.toml keeps pane builders ([build] builders = \"panes\"), so `colony build` "
                    "does not run here"), ""
    except cli.ColonyError as e:
        return str(e), ""
    if data.get("plan"):
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(str(data["plan"]), newline="\n")
        try:
            plan = build.read_plan(plan_path)
        except cli.ColonyError as e:
            return str(e), ""
    elif str(data.get("request") or "").strip():
        plan = build.request_plan(str(data["request"]))
    else:
        return "the request holds no plan and no words", ""
    if teammate and (why := outside_paths(plan)):
        return why, ""
    account, why = account_for(config, data, runs_for, owner)
    if why:
        return why, ""
    try:
        clone = root()
    except cli.ColonyError as e:
        return f"this computer has no clone of the repo here: {e}", ""

    def git(*args: str) -> subprocess.CompletedProcess:
        try:
            return portable.run_within(["git", "-C", str(clone), *args], 60, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError) as e:
            return subprocess.CompletedProcess(args, 1, "", str(e))

    if git("remote", "get-url", "origin").returncode:
        return f"the clone at {clone} has no origin", ""
    for what, branch in (("base", str(data.get("base") or "")), ("--from", str(data.get("from_branch") or ""))):
        if branch and not git("ls-remote", "--heads", "origin", branch).stdout.strip():
            return f"the {what} branch {branch} is not on origin as this host's clone reaches it", ""
    if not cli.gh_login():
        return f"gh is not signed in here: run `gh auth login` on {presence_computer()}", ""
    if any(e.get("name") == name and e.get("started") and not e.get("replied") for e in hosted(config).values()):
        return f"build {name} runs here already", ""
    there = build.reports_of(config_for(config, runs_for, owner), name)
    if there.exists() or git("branch", "--list", f"{config['project']['name']}/build-{name}").stdout.strip():
        return f"a build named {name} ran here before: ask again with another --name", ""
    room = capacity.limits(config, running=len(capacity.local_helpers(config, cli.running_sessions(config)))
                           + running_here(config))
    if room.get("open_now", 1) <= 0:
        return f"it has no room now: {'; '.join(room.get('why') or []) or 'it runs its most sessions'}", ""
    return "", account


def presence_computer() -> str:
    from colony import presence

    return presence.computer()


def same_folder(one: str, other: str) -> bool:
    try:
        return Path(one).expanduser().resolve() == Path(other).expanduser().resolve()
    except (OSError, RuntimeError):
        return one == other


def teammate_accounts(config: dict, person: str, owner: str) -> list[tuple[str, str]]:
    """The accounts a teammate's build may run on here, each with its folder: one `[pool] shared_hosts` offers here
    (hosting.host_accounts) whose person is the teammate or `any`, never the host person's own, and in a settings
    folder no account of the host person's uses: this computer's default folder holds the host person's login when
    one of their accounts names it."""
    from colony import hosting

    accounts = config.get("accounts", {})
    owners = [a.get("config_dir", "") for a in accounts.values() if a.get("person") == owner and a.get("config_dir")]
    return [(name, path) for name, path in hosting.host_accounts(config, owner)
            if accounts.get(name, {}).get("person") in (person, "any")
            and not any(same_folder(path, other) for other in owners)]


def account_for(config: dict, data: dict, runs_for: str, owner: str) -> tuple[str, str]:
    """The account the request's build runs on here, and "", or "" and why none: the one it names, when it is signed
    in here and offered to that person (hosting.host_accounts for the host's own, teammate_accounts for a teammate)."""
    from colony import hosting

    here, teammate = presence_computer(), runs_for != owner
    have = teammate_accounts(config, runs_for, owner) if teammate else hosting.host_accounts(config, runs_for)
    signed = [name for name, path in have if cli.signed_in(path)]
    wanted = str(data.get("account") or "")
    if wanted in signed:
        return wanted, ""
    if teammate and not signed:
        return "", (f"{runs_for} has no Claude account signed in on {here} that a build for them may use: their own or "
                    f"a shared one, never {owner}'s; sign one in here, in a settings folder of its own that an "
                    f"[accounts.<name>] table with person = \"{runs_for}\" names, then ask again")
    return "", (f"account {wanted} is not signed in here" + (f" as one {runs_for}'s build may use" if teammate else "")
                + f"; {here} has {', '.join(signed) or 'none'} for {runs_for}: ask again with --account <one of them>")


def config_for(config: dict, person: str, owner: str) -> dict:
    """The config a build for `person` runs under here: the host person's own as it is; a teammate's with only the
    accounts their build may use (teammate_accounts), so no pick or rate-limit move reaches the host person's, and
    worktrees of their own, `<worktrees>/teammates/<person>`."""
    if person == owner:
        return config
    project = config["project"]
    kept = dict(teammate_accounts(config, person, owner))
    return {**config, "accounts": {name: a for name, a in config["accounts"].items() if name in kept},
            "project": {**project, "worktrees": str(Path(project["worktrees"]).expanduser() / "teammates" / person)}}


def start(config: dict, request: Path, log: Path) -> int:
    """Start `colony build --hosted <request>` in the background, in its own process group so it outlives this
    host's pass, and return its process id."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as out:
        proc = portable.start_group([sys.executable, "-X", "utf8", "-m", cli.NAME, "build", "--hosted", str(request)],
                                    cwd=str(root()), stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    running[request.stem] = proc
    return proc.pid


START = start  # the tests stub it


def alive(entry: dict) -> bool:
    """Whether a hosted build's process still runs: the Popen this process holds, else its process id."""
    proc = running.get(entry["id"])
    if proc is not None:
        return proc.poll() is None
    from colony import waits

    return bool(entry.get("pid")) and waits.alive(int(entry["pid"]))


def running_here(config: dict) -> int:
    """How many hosted builds run on this computer now, which count against its room."""
    return sum(1 for e in hosted(config).values() if e.get("started") and not e.get("replied") and alive(e))


def result_path(entry: dict) -> Path:
    return Path(entry["request"]).with_suffix(".result.json")


def edit(config: dict, comment: int, text: str) -> None:
    """Edit one of this host's comments in place."""
    wait.gh("api", "-X", "PATCH", f"repos/{config['project']['repo']}/issues/comments/{comment}", "-f", f"body={text}")


def replies(config: dict) -> list[str]:
    """For each build this host runs: post its final reply once it ended, from its result, or, when its process
    ended with no result, with what its state says and where its log and work are; else edit its "taken" reply when
    its step moved. Returns the lines."""
    from colony import build, hosting, presence, remote_checks

    here, lines = presence.computer(), []
    for key, entry in hosted(config).items():
        if entry.get("replied") or not entry.get("started"):
            continue
        result = wait.read_json(result_path(entry), None)
        state = build.state_of(Path(entry["reports"]))
        if not isinstance(result, dict) and not alive(entry):
            said = str(state.get("result") or "")
            status, _, why = said.partition(": ")
            result = {"status": status, "why": why} if status in build.STATUSES else {
                "status": build.BLOCKED, "why": f"the build on {here} ended with no result, so it crashed or was "
                                                f"stopped; its log is {entry['log']}, and its work stays on "
                                                f"{config['project']['name']}/build-{entry['name']} there"}
        if isinstance(result, dict):
            status = result.get("status") if result.get("status") in build.STATUSES else build.BLOCKED
            why = remote_checks.scrub(config, str(result.get("why") or ""))
            pr, record = str(result.get("pr") or ""), str(result.get("record") or "")
            text = f"colony build {entry['name']} on {here}: {status}: {why}." + (f" {pr}" if pr else "")
            hosting.post(config, hosting.body("reply", {"id": key, "state": "done", "status": status, "why": why,
                                                        "pr": pr, "record": record, "text": text}))
            remember(config, {**entry, "status": status, "why": why, "pr": pr, "replied": True, "ended": time.time()})
            lines.append(text)
            continue
        step = str(state.get("step") or "")
        if step and step != entry.get("step") and entry.get("comment"):
            text = f"taken: build {entry['name']} runs on {here}, account {entry['account']}, for {entry['person']}" \
                   + (f", asked by {entry['asked_by']}" if entry.get("teammate") else "") + f"; step: {step}"
            try:
                edit(config, entry["comment"], hosting.body("reply", {"id": key, "state": "taken", "step": step,
                                                                      "text": text, "reports": entry["reports"]}))
            except cli.ColonyError:
                continue  # the next pass tries again
            remember(config, {**entry, "step": step})
    return lines


def run_hosted(config: dict, args) -> int:
    """`colony build --hosted <request>`, what a host starts for a build request it took: run the build with this
    computer's clone and accounts, a teammate's on the accounts and worktrees their build may use (config_for), and
    write its result beside the request for the host's next pass (replies). Its exit code is the build's."""
    from colony import build

    path = Path(args.hosted)
    data = json.loads(path.read_text())
    out = path.with_suffix(".result.json")
    config = config_for(config, str(data["person"]), str(data.get("owner") or data["person"]))
    ns = argparse.Namespace(plan=data.get("plan_file") or None, request=data.get("request") or None,
                            name=data["name"], review=data.get("review") or None, base=data.get("base") or None,
                            from_branch=data.get("from_branch") or None, person=data["person"],
                            account=data["account"], repo=str(root()), dry_run=False, on=None, hosted=None)
    try:
        b = build.make(config, ns)
    except (cli.ColonyError, KeyError) as e:
        wait.write_json(out, {"status": build.BLOCKED, "why": f"not started: {e}"})
        return build.EXIT[build.BLOCKED]
    b.record["hosted"] = {"id": data["id"], "computer": data.get("computer", ""), "person": data["person"],
                          "asked_by": data.get("asked_by", ""), "teammate": bool(data.get("teammate")),
                          "lead_computer": data.get("lead_computer", "")}
    if why := build.taken(b):
        wait.write_json(out, {"status": build.BLOCKED, "why": f"not started: {why}"})
        return build.EXIT[build.BLOCKED]
    try:
        status = build.run_local(b)
    finally:
        held = b.record
        wait.write_json(out, {"status": held.get("status") or build.BLOCKED, "why": held.get("why", ""),
                              "pr": (held.get("pr") or {}).get("url", ""), "account": b.account[0],
                              "record": str(b.reports / "record.json")})
    print(f"colony build {b.name}: {status}: {b.record['why']}", flush=True)
    return build.EXIT[status]
