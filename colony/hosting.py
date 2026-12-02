"""Leads open helpers on a `colony host` computer when it has more room than this one.

When a lead opens a session (`colony helpers --open`, `colony open`, an orchestrator's group lead), `choose` picks
the live computer with the most room: this one, or a host whose status comment (presence.hosts) shows more free
helper slots, the lower load per core breaking a tie, and the session's account signed in there. The account is
already picked across computers under its one cap (capacity.place). For a host, `request_open` posts an open request
on the coordination issue: the session's name, its lead, the role, the card and the account, as a hidden JSON copy.

The host's loop runs `serve` each pass. It acts on a request only when it names this computer, its author is one of
the person's own logins, it is younger than PATIENCE, no reply answers it yet, and the lead it names is live. It opens
the session with `colony open`'s own rules (cli.launch: the account's cap, the trust-prompt check, the lead's
published standing orders, the launchers' permission mode and allow list), in a new window: Windows Terminal or a
console window on Windows, cmux on macOS. The window (open_window) or the cmux workspace (open_cmux) runs
`colony host-session`, which says when the session has run STARTUP seconds. It answers no Claude Code prompt. It replies "opened <name> on
<computer>, account <a>" only once the session runs, or exactly why not, the launcher's error included. A stop request
stops a session it runs the same way. A check request runs a batch round's checks here (remote_checks).

Only a live `colony open`, `colony helpers --open` or group lead's open posts an open request: a queued wave
(capacity.open_later) opens on this computer. `colony stop <name>` posts a stop request for a session a host runs,
which it finds by the session's status, else by the host's "opened" reply (remote). For a session a host hasn't
opened yet, it cancels the open request instead (cancel_open), so the host skips it and the fallback never opens it.

The lead's wait reads the replies (`check_pending`): a request no host took within PATIENCE falls back to this
computer's wave queue (capacity.open_later), and the lead hears it. `colony open --on <host>` waits for its own reply
(await_reply) and fails unless the host opened the session. A "not opened" reply to a helper's request for a card goes
on that card in the helper's name (not_opened), so its start line stays with that name.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

from colony import cli, portable, wait

SERVE_EVERY = 30  # seconds between a host's passes over the requests
PATIENCE = 3 * 60  # seconds a host has to take a request; after that the lead's own wave queue opens it
MARK = {"open": f"{cli.NAME}-host-open", "stop": f"{cli.NAME}-host-stop", "check": f"{cli.NAME}-host-check",
        "reply": f"{cli.NAME}-host-reply"}
HIDDEN = re.compile(rf"<!--\s*({'|'.join(MARK.values())})\s+(\{{.*?\}})\s*-->", re.S)
PENDING = "host-requests"  # the lead's requests no reply answered yet, under ~/.colony/<project>/
planned: dict[str, int] = {}  # sessions this process sent to each computer, which its later picks count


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
    """A host's free helper slots and its load per core, from its status comment's host part."""
    host = getattr(status, "host", None) or {}
    free = int(host.get("open_now") or 0) - planned.get(status.computer, 0)
    cores = max(1, int(host.get("cores") or 1))
    return free, float(host.get("load") or 0.0) / cores


def signed_in(status, account: str) -> bool:
    """Whether a host lists the account among its signed-in ones."""
    host = getattr(status, "host", None) or {}
    return account in {str(item.get("name")) for item in host.get("accounts") or [] if isinstance(item, dict)}


def local_room(config: dict) -> tuple[int, float]:
    """This computer's free helper slots and load per core (capacity.limits)."""
    from colony import capacity, presence

    here = presence.computer()
    machine = capacity.machine(config)
    found = capacity.limits(config, machine, running=len(capacity.local_helpers(config, cli.running_sessions(config))))
    return found["open_now"] - planned.get(here, 0), (machine.load or 0.0) / max(1, capacity.cores())


def choose(config: dict, args, account: str, alive: list | None = None):
    """The host a new session opens on, or None for this computer: the live host with the most free slots, the lower
    load per core first on a tie, where the account is signed in, and only when it has more room than this computer.
    With no host, None, so everything opens here as before. Only the lead's opens ask (args.hosts): `colony open`,
    `colony helpers --open` and an orchestrator's group lead, never a person's `colony join` here."""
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
    found = [status for status in hosts(alive) if signed_in(status, account) and room(status)[0] > 0]
    if not found:
        return None
    best = max(found, key=lambda status: (room(status)[0], -room(status)[1]))
    free, load = room(best)
    here_free, here_load = local_room(config)
    return best if (free, -load) > (here_free, -here_load) else None


# The requests


def body(kind: str, data: dict) -> str:
    """A request's or reply's comment: one readable line and the hidden JSON copy."""
    if kind == "open":
        line = f"open request: {data['name']} ({data['role']} of {data['lead'] or 'the person'}) on {data['to']}, " \
               f"account {data['account']}" + (f", card #{data['card']}" if data.get("card") else "")
    elif kind == "stop":
        line = f"stop request: {data['name']} on {data['to']}"
    elif kind == "check":
        line = f"check request: round {data['round']} of batch {data['batch']} ({data['lead']}) on {data['to']}, " \
               f"commit {data['commit'][:9]}"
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


def post(config: dict, text: str) -> None:
    """Post one comment on the coordination issue (presence.where)."""
    from colony import presence

    wait.gh("api", f"repos/{config['project']['repo']}/issues/{presence.where(config)}/comments", "-f", f"body={text}")


def pending_path(config: dict):
    return wait.state_path(config["project"]["name"], PENDING)


def request_open(config: dict, args, host, session: str, role: str, title: str, prompt: str) -> int:
    """Post an open request for `host`, remember it for the fallback, and say where the session opens."""
    lead = "" if role == "lead" else (getattr(args, "lead_name", "") or os.environ.get(wait.LEAD_ENV, ""))
    data = {"id": uuid.uuid4().hex[:12], "to": host.computer, "name": session, "title": title, "lead": lead.lower(),
            "role": role, "card": str(getattr(args, "card", "") or ""), "account": args.account,
            "person": cli.person_of(config, args), "at": time.time()}
    if role == "lead":  # a group lead's brief comes from the plan this computer holds
        data["prompt"] = prompt
    if args.dry_run:
        print(f"dry run: {title} would open on {host.computer}, account {args.account}, through an open request")
        return 0
    post(config, body("open", data))
    planned[host.computer] = planned.get(host.computer, 0) + 1
    held = wait.read_json(pending_path(config), {})
    held[data["id"]] = data
    wait.write_json(pending_path(config), held)
    if getattr(args, "on", None):  # `colony open --on <host>`: the person named the host, so wait for its word
        print(f"{title}: an open request is posted for {host.computer}, account {args.account}; waiting up to "
              f"{REPLY_WAIT // 60} minutes for its reply.", flush=True)
        return await_reply(config, data)
    print(f"{title} opens on {host.computer}, account {args.account}: an open request is posted, and the host "
          f"replies within {PATIENCE // 60} minutes, else it opens here from the wave queue.", flush=True)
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


def await_reply(config: dict, data: dict) -> int:
    """`colony open --on`'s wait for the host's reply: 0 on "opened", else 1 with the host's reason, or with no reply
    within REPLY_WAIT. With no reply the request stays pending, so the lead's wait still falls back as before
    (check_pending)."""
    from colony import presence

    logins = own_logins(config, str(data.get("person", "")))
    deadline = time.monotonic() + REPLY_WAIT
    while True:
        try:
            comments = presence.read_comments(config)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            comments = []
        if (text := reply_to(comments, data["id"], logins)) is not None:
            held = wait.read_json(pending_path(config), {})
            if held.pop(data["id"], None) is not None:  # else the lead's wait settled it first (check_pending)
                wait.write_json(pending_path(config), held)
                not_opened(config, data, text)
            if text.startswith("opened "):
                print(text)
                return 0
            print(f"{data['to']} did not open {data['name']}: {text}", file=sys.stderr)
            return 1
        if time.monotonic() >= deadline:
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


def request_stop(config: dict, name: str, computer: str) -> None:
    post(config, body("stop", {"id": uuid.uuid4().hex[:12], "to": computer, "name": name, "at": time.time()}))
    print(f"asked {computer} to stop {name}; its host replies on the coordination issue")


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
    wanted = {name.strip().lower().removeprefix(f"{project}-") for name in names if name.strip()}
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


def remote(config: dict, names: list[str], alive: list | None = None, comments: list[dict] | None = None,
           person: str = "") -> dict[str, str]:
    """The named sessions that run on a live host, each with that host's computer: by the session's status, else, for
    one that never posted a status, by the host's last "opened" reply to an open request for it (opened_on)."""
    from colony import presence

    if alive is None:
        try:
            alive = presence.everyone(config)[0]
        except (cli.ColonyError, OSError, ValueError, KeyError):
            return {}
    computers = {status.computer for status in hosts(alive)}
    project = config["project"]["name"]
    wanted = {name.strip().lower().removeprefix(f"{project}-") for name in names}
    found = {status.name: status.computer for status in alive
             if status.kind in ("helper", "lead") and status.name in wanted and status.computer in computers}
    if wanted - set(found) and computers:
        if comments is None:
            try:
                comments = presence.read_comments(config)
            except (cli.ColonyError, OSError, ValueError, KeyError):
                comments = []
        opened = opened_on(comments, own_logins(config, person))
        found |= {name: opened[name] for name in wanted - set(found) if opened.get(name) in computers}
    return found


def opened_on(comments: list[dict], logins: frozenset[str]) -> dict[str, str]:
    """Each session a host replied it opened, with that host's computer, the latest reply winning; only the person's
    own logins' requests and replies count (requests)."""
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
                opened[str(request.get("name", ""))] = str(request.get("to", ""))
            else:
                opened.pop(str(request.get("name", "")), None)
    return opened


# The host's side


def own_logins(config: dict, person: str) -> frozenset[str]:
    """The person's own logins: `[people.<person>] login` and this computer's gh login, which the host runs as."""
    table = config.get("people", {}).get(person, {})
    given = table.get("login", "") if isinstance(table, dict) else ""
    logins = {str(item).lower() for item in (given if isinstance(given, list) else [given]) if item}
    return frozenset(logins | ({login} if (login := cli.gh_login()) else set()))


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
    """One pass of the host: act on each open, stop or check request for this computer that waits, and reply to it. A
    check request runs in the background (remote_checks.take), which replies when it ends. Returns the lines."""
    from colony import presence, remote_checks

    now = time.time() if now is None else now
    here = presence.computer()
    if comments is None:
        comments = presence.read_comments(config)
    if alive is None:
        alive = presence.everyone(config, now)[0]
    found, answered = requests(config, comments, own_logins(config, person))
    leads = {status.name for status in alive if status.kind == "lead"}
    lines = []
    for kind, data in found:
        if data.get("to") != here or data["id"] in answered or now - float(data.get("at") or 0) > PATIENCE:
            continue
        lead = str(data.get("lead") or "")
        if kind in ("open", "check") and lead and lead not in leads or kind == "check" and not lead:
            continue  # a dead lead's request is ignored, and the lead's fallback takes it if it comes back
        if kind == "check":
            if taken := remote_checks.take(config, data, person):
                lines.append(taken)
            continue
        text = (open_here if kind == "open" else stop_here)(config, data, person)
        post(config, body("reply", {"id": data["id"], "text": text}))
        answered.add(data["id"])
        lines.append(text)
    return lines


def open_here(config: dict, data: dict, person: str) -> str:
    """Open a requested session on this computer with `colony open`'s rules, and say how it went."""
    from colony import boot, capacity, presence

    here, name, role = presence.computer(), str(data.get("name", "")), str(data.get("role", "builder"))
    if not cli.SESSION_NAME.fullmatch(name):
        return f"not opened {name!r} on {here}: that is not a session's name"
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
            code = cli.launch(config, args, name, "builder", cli.builder_prompt(name, config, orders))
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
    kind = portable.window_kind()
    try:
        window = portable.new_window(launcher, title, root, {**os.environ, **env})
    except OSError as e:
        raise cli.ColonyError(f"the {kind} did not open: {e}")
    return started(window, status, kind)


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
    try:
        code = subprocess.run(cmd).returncode
    except OSError as e:
        raise cli.ColonyError(f"the cmux workspace did not open: {e}")
    if code:
        raise cli.ColonyError(f"cmux ended with {code} before the session started")
    return started(None, status, "cmux workspace")


def launch_file(config: dict, title: str, argv: list[str], env: dict[str, str], drop: list[str]) -> tuple[Path, Path]:
    """Write a host-opened session's launch file for host_session, and clear its status file; return both paths."""
    path = cli.launch_path(config, title, ".json")
    status = path.with_suffix(".status.json")
    status.unlink(missing_ok=True)
    path.write_text(json.dumps({"argv": argv, "env": env, "drop": drop, "status": str(status)}))
    return path, status


STARTUP = 20  # seconds a host-opened session runs before its launcher says it started
OPEN_WAIT = STARTUP + 40  # seconds the host waits for that word before it replies that the session did not start
SLEEP = time.sleep  # the tests stub it
REPLY_WAIT = PATIENCE + OPEN_WAIT + SERVE_EVERY  # `open --on` waits for the reply: the host may take it late, then wait
REPLY_EVERY = 10  # seconds between that wait's reads of the coordination issue


def started(window, status, kind: str) -> int:
    """Wait until the launcher's status says the session runs (0), or raise why it did not start: the launcher's
    error, the window's process ending with an error, or no word within OPEN_WAIT. A cmux workspace has no process of
    its own to watch (window None)."""
    deadline = time.monotonic() + OPEN_WAIT
    while True:
        found = wait.read_json(status, {})
        if found.get("state") == "running":
            return 0
        if found.get("state") == "failed":
            raise cli.ColonyError(str(found.get("error") or "its launcher failed"))
        # `wt` ends 0 once the tab opens; a console window's process is the launcher
        if window is not None and (code := window.poll()):
            raise cli.ColonyError(f"the {kind} ended with {code} before the session started")
        if time.monotonic() >= deadline:
            raise cli.ColonyError(f"no session started within {OPEN_WAIT} s: the {kind} never ran "
                                  f"`{cli.NAME} host-session`")
        SLEEP(1)


def host_session(config: dict, args) -> int:
    """`colony host-session <file>`, what a host's window runs (open_window): start the session's command with its
    environment, write "running" to the status file once it has run STARTUP seconds, else "failed" with why, and
    return the session's exit code."""
    data = json.loads(Path(args.file).read_text())
    status, argv = Path(data["status"]), [str(part) for part in data["argv"]]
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
        return session.wait()
    wait.write_json(status, {"state": "failed", "error": f"{argv[0]} ended with {code} within {STARTUP} s"})
    return code


def stop_here(config: dict, data: dict, person: str) -> str:
    from colony import presence, stop

    here, name = presence.computer(), str(data.get("name", ""))
    try:
        stopped, kept = stop.close(config, [name])
    except cli.ColonyError as e:
        return f"not stopped {name} on {here}: {e}"
    if kept:
        return f"not stopped {name} on {here}: its folder holds uncommitted work"
    stop.tell_stopped(config, stopped, kept)
    return f"stopped {name} on {here}"


# The lead's side


def check_pending(config: dict, comments: list[dict] | None = None, now: float | None = None) -> list[str]:
    """For the lead's wait: each request a host answered is dropped, with its reply as a line, and each one no host
    took within PATIENCE falls back to this computer's wave queue, and the lead hears it."""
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
        elif now - float(data.get("at") or 0) > PATIENCE:
            del held[key]
            if data.get("role") == "lead":
                lines.append(f"{data['to']} did not take {data['name']} within {PATIENCE // 60} minutes: open it "
                             "again here")
                continue
            log = capacity.state(config["project"]["name"], "helpers-waves").with_suffix(".log")
            capacity.spawn([sys.executable, "-m", cli.NAME, "open-later", "1", "--lead", data.get("lead") or "",
                            "--taken", data["name"], *(["--person", data["person"]] if data.get("person") else [])],
                           log)
            lines.append(f"{data['to']} did not take {data['name']} within {PATIENCE // 60} minutes, so one helper "
                         "waits in this computer's wave queue instead")
    wait.write_json(pending_path(config), held)
    return lines
