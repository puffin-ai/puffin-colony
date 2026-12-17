"""Preview: each done screen card goes on the person's local stack before any batch, with its changed screen open.

A project turns it on with a `[preview]` section in colony.toml: `command`, the command that starts the stack from
named branches, such as `tools/start-puffin-local/start-puffin-local --branch {branches}`, and `host`, the computer
that runs it, this computer when unset. With no `[preview]` command, nothing here runs. `{branches}` stands for each
branch the stack holds, and the flag right before it repeats once per branch, so `--branch {branches}` becomes
`--branch origin/a --branch origin/b` (command_line). The command's output ends on one `preview: {json}` line, with
`web` the stack's address, `ready` true once it answers, and `commit` the commit the stack runs, and optionally
`held`, the branches it merged, and `skipped`, each branch it left out with its reason (preview_of).

The lead's wait reads its own `done` lines (lead_check). A done line whose branch changes a file under `[gate]
walk_paths`, every file when that is empty, goes on the preview while the person's screen checks are `here` and they
count as at this computer (wanted, batch.away_reason); `later` and `away`, and a person away, keep the batch's walk
as it was. The preview holds every done screen branch not yet batched: one whose commit origin/<base> does not hold
yet (unbatched), so an earlier card's preview stays on the stack, with the cards just asked for first (ask). A branch
the stack skipped leaves the list (drop_skipped), and a card's newer branch replaces its older one. The lead's
computer keeps that list in ~/.colony/<project>/preview.json.

The request goes to the preview host: on this computer the run starts at once (take); for another computer it is a
`preview` request on the coordination issue, beside hosting.py's open, stop and check requests, which the host's
serve pass takes the same way, and answers with a reply once the run ends (replies). One stack runs at a time: a
request that comes while a run is going waits, and the run goes again with the newest request's branches, so the
new branch is on its next run. The run, `colony preview-run`, runs in the background on the host (run): the
command, then for each new card a check that the stack holds the revision its done line pushed (revision): a card
the stack skipped, does not hold, or whose commit it can't confirm is blocked, with no guide and no walk. Else a
guide agent that opens the card's changed screen in a visible browser, signed in
with a test account and never a real one, at the changed step (prompts/preview-guide.md). The card is ready only
when the guide shows the step, its address answers (route) and its test data serves the step (data_check); the
sign-in check and these go in the result and the line to the person (checks_text). Then, by the person's
walks, the walker on that card's screens (prompts/preview-walk.md): `once` walks a card the first time only, `loop`
after each of its done lines. Its result goes to ~/.colony/<project>/preview-results.json on the host.

With a journey map (`[journeys] dir`), each card starts at the Journey step its change touches (journey_step): the
step's route, its `start_as` persona, whose saved progress stands there, and the `[journeys] sign_in` link for both
go to the guide, on the stack's own address (on_stack), and the persona fills an optional `{fixture}` in the command,
which repeats like `{branches}`. A card whose step the map gives no route or persona says so, and the guide finds the
step as before. `colony preview step <id>` opens one step on the stack this computer last ran (open_step).

The person's note on a preview, `colony preview note <card> "<text>"`, is kept with the commit and the address they
were shown and goes to the card's builder as a line on the card (note). The card's next done line at a newer commit
carries the notes it answers (answering): its guide opens the same state first, and the line to the person names the
note and both commits (answers_said).

A card's result is kept as soon as its guide reports, marked partial, and again whole once its walks end. Once a
result is back, the lead's wait pings the person on their Needs issue, with an @-mention of their login, the card,
the branch and the link, and puts the same line in the lead's digest (finish); the walk's result follows as one more
line, a failed walk with its reason and a ping of its own (walk_line), and nothing is told twice. So a run that dies
in a walk still pings the person. A blocked card, or a stack that did not start, pings "Preview blocked" and why,
never a link to a screen. With `loop`, a failed walk goes back to the card's builder as a line on its card, and the
next done line walks it again.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from colony import cli, portable, wait

STATE = "preview"  # the lead's side: the branches on the preview, the lines read, the requests asked
RESULTS = "preview-results"  # the host's side: each request's result, by id
QUEUE = "preview-queue"  # the host's side: the request the next run takes, and the runner's process id
PREVIEW_LINE = re.compile(r"^\s*preview:\s*(\{.*\})\s*$", re.M)
DONE_LINE = re.compile(r"\bdone,?\s+([\w.-]+/[\w.-]+)\s+pushed\b", re.I)
CARD = re.compile(r"(?:^|\s)#(\d+)\b")
GUIDE_LINE = re.compile(r"^\s*guide:\s*(ready|sign-in|blocked)\b\s*(.*?)\s*$", re.I)
ACCOUNT_LINE = re.compile(r"^\s*account:\s*(.+?)\s*$", re.I | re.M)
DATA_LINE = re.compile(r"^\s*data:\s*(ok|missing)\b[\s:—-]*(.*?)\s*$", re.I | re.M)
CHECKS = ("revision", "sign-in", "route", "data")  # what is checked before the person is asked to look, in order
START_WAIT = 60  # seconds a runner just started has to note its process id
RUN_MINUTES = 30  # the most a run of the command may take
AGENT_MINUTES = 20  # the most the guide or the walker may take on one card
ROUTE_SECONDS = 15  # the most the run waits for the guide's address to answer
REPLY_WAIT = 60 * 60  # seconds the lead waits for a host's reply before it gives up on the request
READ_EVERY = 60  # seconds between the lead's reads of the coordination issue while a request waits
KEEP = 200  # the done lines the lead remembers reading
AWAY_WHY = "the person counts as away, since "  # how wanted starts its why when the person is away
clock = time.monotonic  # what a run's two times are measured by
END_SIGNALS = [signal.SIGTERM] + ([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])  # a run's log names them


def settings(config: dict) -> dict:
    """The `[preview]` section, or {} when it names no command, which turns the preview off."""
    found = config.get("preview") or {}
    return found if isinstance(found, dict) and str(found.get("command") or "").strip() else {}


def host_of(config: dict) -> str:
    """The computer that runs the preview: `[preview] host`, this computer when unset."""
    from colony import presence

    return str(settings(config).get("host") or "").strip() or presence.computer()


def command_line(template: str, branches: list[str], fixtures: list[str] | None = None) -> str:
    """The command with `{branches}` filled in: a word that is `{branches}` alone, with the flag right before it,
    repeats once per branch, as `--branch {branches}` becomes `--branch a --branch b`; a word that only holds
    `{branches}` repeats alone. With no branches, the word and its flag drop out. `{fixture}` repeats the same way
    once per fixture, the saved progress of each card's Journey step (journey_step), and drops out with none."""
    words, out = shlex.split(template), []
    for word in words:
        name = next((n for n in ("branches", "fixture") if "{" + n + "}" in word), "")
        if not name:
            out.append(word)
            continue
        flag = out.pop() if word == "{" + name + "}" and out and out[-1].startswith("-") else None
        for value in branches if name == "branches" else fixtures or []:
            out += ([flag] if flag else []) + [word.replace("{" + name + "}", value)]
    return shlex.join(out)


def preview_of(output: str) -> dict | None:
    """The last `preview: {json}` line of the command's output, or None when it printed none."""
    found = None
    for match in PREVIEW_LINE.finditer(output):
        try:
            data = json.loads(match[1])
        except ValueError:
            continue
        if isinstance(data, dict):
            found = data
    return found


# The lead's side


def done_of(line: str) -> tuple[int, str, str] | None:
    """A lead's done line as (card, branch, builder), or None for any other line. The card is the line's `#<n>`, else
    the branch's last part when it is a number; the builder is the branch's first part."""
    found = DONE_LINE.search(line)
    if not found:
        return None
    branch = found[1]
    number = CARD.search(line)
    tail = branch.rsplit("/", 1)[-1]
    card = int(number[1]) if number else int(tail) if tail.isdigit() else 0
    return (card, branch, branch.split("/", 1)[0]) if card else None


def git(root, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, errors="replace")
    if check and proc.returncode:
        raise cli.ColonyError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


def changed_files(config: dict, root, branch: str) -> list[str]:
    """The files a pushed branch changes against origin/<base>, fetched first."""
    base = config["project"]["base"]
    git(root, "fetch", "-q", "origin", base, branch)
    return git(root, "diff", "--name-only", f"origin/{base}...origin/{branch}").split()


def tip(root, branch: str) -> str:
    """The commit origin/<branch> points at, just fetched (changed_files): the revision a done line asks to see, which
    the run checks the stack holds before the guide opens anything (revision)."""
    return git(root, "rev-parse", "--verify", "-q", f"origin/{branch}^{{commit}}", check=False).strip()


def unbatched(config: dict, root, branch: str) -> bool:
    """Whether a branch still waits for its batch: it is on origin, and origin/<base> does not hold its commit yet."""
    base = config["project"]["base"]
    if not git(root, "rev-parse", "--verify", "-q", f"origin/{branch}", check=False).strip():
        return False
    proc = subprocess.run(["git", "merge-base", "--is-ancestor", f"origin/{branch}", f"origin/{base}"], cwd=root,
                          capture_output=True)
    return proc.returncode != 0


def screen_files(config: dict, files: list[str]) -> list[str]:
    """The changed files under `[gate] walk_paths`, every file when that is empty."""
    from colony import batch

    paths = config.get("gate", {}).get("walk_paths") or [""]
    return [path for path in files if batch.matches(path, paths)]


def journey_step(config: dict, root, files: list[str]) -> dict:
    """The Journey step a card's change touches, for the guide to start at: the first built step in the map's order
    whose files the change matches, else the first that uses one, as {"id", "name", "route", "persona", "link"},
    with a `note` when the map names no route or no persona for it. With no step drawn, only a `note`; with no map,
    {}, and the guide finds its way as it did before maps."""
    from colony import journeys

    found = journeys.load(config, Path(root))
    if not found:
        return {}
    why = journeys.changes(found, files)
    steps = [step for journey in found for step in journey.steps if step.id in why and step.status == "built"]
    steps.sort(key=lambda step: not why[step.id].startswith("changes "))  # a step it changes before one that uses it
    if not steps:
        return {"note": "no built step of the journey map draws on its changed files"}
    return journey_step_of(config, steps[0])


def journey_step_of(config: dict, step) -> dict:
    """One step as journey_step and `colony preview step` give it: its route, its persona and the `[journeys] sign_in`
    link for both, or a `note` naming what the map lacks for it, when the link can't be made."""
    from colony import journeys

    missing = [what for what, have in (("route", step.route), ("persona (`start_as`)", step.start_as)) if not have]
    link = journeys.sign_in_link(journeys.read_settings(config), step.start_as, step.route) if not missing else ""
    return {"id": step.id, "name": step.name, "route": step.route, "persona": step.start_as,
            "link": link if link.startswith(("http://", "https://")) else "",
            **({"note": f"the journey map names no {' and no '.join(missing)} for step {step.id}"} if missing else {})}


def on_stack(link: str, web: str) -> str:
    """A `[journeys] sign_in` link moved onto the preview stack's own address, its scheme and host:port, since the
    persona page sets its session cookie on the host the link opens; the link as it is when either is no address."""
    import urllib.parse

    to, at = urllib.parse.urlsplit(link), urllib.parse.urlsplit(web)
    if not (to.scheme and to.netloc and at.scheme and at.netloc):
        return link
    return urllib.parse.urlunsplit((at.scheme, at.netloc, to.path, to.query, to.fragment))


def step_text(step: dict, web: str) -> str:
    """The guide prompt's lines on where to start: the card's Journey step, its persona and the link that signs in
    as it on the stack; else why the map gave none, so the guide finds the step from the card; "" with no map."""
    if not step:
        return ""
    if step.get("link"):
        return (f"Start at Journey step `{step['id']}`{' (' + step['name'] + ')' if step.get('name') else ''}: open "
                f"{on_stack(step['link'], web)}, which signs in as the test persona `{step['persona']}`, whose saved "
                f"progress already stands at that step, and lands on {step['route']}. Don't sign up or import again "
                "to reach it.")
    if step.get("id") and step.get("route") and not step.get("note"):
        return (f"Start at Journey step `{step['id']}`: sign in as the test persona `{step['persona']}`, whose saved "
                f"progress stands there, and open {step['route']} ([journeys] sign_in names no link to do both).")
    return f"No Journey step to start at: {step.get('note') or 'none was found'}. Find the changed step from the card."


def wanted(config: dict, person: str, root=None, now: float | None = None) -> tuple[str, str]:
    """The walks the preview runs with, `once` or `loop`, and "" when the person's screen checks are `here` and they
    count as at this computer; else "" and why no preview runs."""
    from colony import batch, profile

    who, walks = profile.screen_checks(config, person or None, root)
    if who != "here":
        return "", f"the person's screen checks are {profile.shown_checks(who, walks)}"
    away = batch.away_reason(config, person, root, now)
    return ("", f"{AWAY_WHY}{away}") if away else (walks, "")


# The steps that need the person, kept while they are away: preview.json's `owed`, by card. A done screen card the
# person was away for, and a screen that opened, or waited on their sign-in, once they had gone, waits there with its
# revision and address until their own word, `colony preview looked`, takes it off; no walk does, since an automated
# check never stands in for the person's approval. The lead's next pass once they are back asks one preview for the
# saved cards whose branches still wait for a batch (owed_back); the briefing and `colony back` list them (owed_lines).


def owe(held: dict, card: dict, why: str, now: float, asked: bool = False) -> bool:
    """Keep a card for the person's return, with why; a newer revision of it replaces the older and is asked again
    unless `asked`, for a screen already open."""
    held.setdefault("owed", {})[str(card["card"])] = dict(card, why=why, at=now, asked=asked)
    return True


def owed_back(config: dict, person: str, root, held: dict, new: list[dict], now: float) -> list[str]:
    """Once the person counts as here again, put each saved card not asked yet on this pass's request, `new`, when
    its branch still waits for a batch; a card whose batch took it waits for their look on the integration branch.
    Either way it stays saved until their own word. Returns the digest line."""
    waiting = [entry for entry in (held.get("owed") or {}).values() if not entry.get("asked")]
    if not waiting or not wanted(config, person, root, now)[0]:
        return []
    back = []
    for entry in waiting:
        entry["asked"] = True
        if not unbatched(config, root, entry["branch"]):
            entry["landed"] = True
            continue
        entry["sha"] = tip(root, entry["branch"]) or entry.get("sha", "")
        held.setdefault("branches", {})[entry["branch"]] = {"card": entry["card"], "builder": entry["builder"],
                                                            "at": now}
        if all(card["card"] != entry["card"] for card in new):
            new.append({key: entry.get(key) for key in ("card", "branch", "sha", "builder", "files", "step")}
                       | {"walk": ""})
        back.append(f"#{entry['card']}")
    return [f"preview: the person is back: {', '.join(back)}, saved while they were away, go on the local stack "
            "again"] if back else []


def answering(held: dict, card: dict) -> dict:
    """The person's notes a card's newer revision answers, as {"answers": [...]}: each note on the card kept at
    another commit and not answered yet, now marked answered by this one; its step is the step the note was made at,
    so the guide opens the same state. {} when none waits."""
    notes = [note for note in (held.get("notes") or {}).get(str(card["card"]), [])
             if not note.get("answered_by") and note.get("sha") != card.get("sha")]
    for note in notes:
        note["answered_by"] = card.get("sha") or "?"
    if notes and notes[-1].get("step") and not (card.get("step") or {}).get("link"):
        card["step"] = notes[-1]["step"]  # the step the person looked at, when the change itself draws no better one
    return {"answers": [{key: note.get(key) for key in ("text", "sha", "url")} for note in notes]} if notes else {}


def remember(config: dict, person: str, held: dict, host: str, result: dict, now: float) -> list[str]:
    """Note what each card of a result showed the person, by card, `shown`: its revision, address and step, for
    `colony preview looked` and notes; and keep a screen that opened, or waits on a sign-in, for the person's return
    when they count as away by now. Returns a digest line for each card kept."""
    from colony import batch

    lines, away = [], None
    for card in result.get("cards") or []:
        if card.get("state") not in ("ready", "sign-in"):
            continue
        url = card.get("url") or (result.get("preview") or {}).get("web", "")
        seen = {"card": card["card"], "branch": card["branch"], "builder": card.get("builder", ""),
                "sha": card.get("sha") or "", "url": url, "host": host, "step": card.get("step") or {}, "at": now}
        held.setdefault("shown", {})[str(card["card"])] = seen
        owed = (held.get("owed") or {}).get(str(card["card"]))
        if owed:
            owed.update(url=url, sha=seen["sha"] or owed.get("sha", ""), host=host)
            continue
        away = batch.away_reason(config, person) if away is None else away
        if away:
            owe(held, dict(seen, files=[]), f"{AWAY_WHY}{away}", now, asked=True)
            lines.append(f"preview: #{card['card']}'s screen at {url} is saved for the person's return: {away}")
    return lines


def owed_lines(config: dict) -> list[str]:
    """The cards saved for the person's look while they were away, as lines for the briefing and `colony back`, each
    with its revision and the address to open, or how to see it; [] when none waits."""
    held = wait.read_json(state_file(config), {})
    owed = [entry for entry in (held.get("owed") or {}).values() if isinstance(entry, dict)]
    if not owed:
        return []
    lines = [f"Saved for your look while you were away ({len(owed)}); a walk never counts as your look:"]
    for entry in owed:
        n, sha = entry["card"], str(entry.get("sha") or "")[:10]
        step = (entry.get("step") or {}).get("id")
        where = (f"open {entry['url']}" if entry.get("url") else
                 f"its batch took it, so look on the integration branch (`{cli.NAME} try`)" if entry.get("landed") else
                 "it goes on the local stack at the lead's next pass")
        lines.append(f"- #{n} ({entry['branch']}{' at ' + sha if sha else ''}{', Journey step ' + step if step else ''})"
                     f": {where}; then `{cli.NAME} preview looked {n} pass` or `fail`")
    return lines


def state_file(config: dict) -> Path:
    return wait.state_path(config["project"]["name"], STATE)


def lead_check(config: dict, lead: str, person: str, root=None):
    """The lead's wait hook: called with the wait's state each poll, it puts its lines in the lead's digest, the
    pending lines that can wait, and returns none of its own. Without `[preview]` it reads nothing."""
    if not settings(config):
        return lambda state: []
    root = root or cli.repo_root()
    said = {"error": ""}

    def check(state: dict) -> list[str]:
        pending = state.setdefault("pending", [])
        try:
            lines = step(config, lead, person, root, [str(item[0]) for item in pending])
            said["error"] = ""
        except (cli.ColonyError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            error = f"preview: skipped this pass, and tries again: {e}"
            lines, said["error"] = ([] if error == said["error"] else [error]), error  # the same error once
        pending += [[line, False] for line in lines]
        return []

    return check


def step(config: dict, lead: str, person: str, root, pending: list[str], now: float | None = None) -> list[str]:
    """One pass of the lead's side: put each new done screen branch on the preview and ask its host, then read what
    the host sent back (collect). It holds the state file's lock, so two leads' waits on this computer never write
    over each other's pass."""
    lock = state_file(config).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as handle, portable.lock(handle):
        return step_held(config, lead, person, root, pending, now)


def step_held(config: dict, lead: str, person: str, root, pending: list[str], now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    held = wait.read_json(state_file(config), {})
    seen = held.setdefault("seen", [])
    branches = held.setdefault("branches", {})
    lines, new = [], []
    for line in pending:
        done = done_of(line)
        key = done and f"{done[1]} {line}"
        if not done or key in seen:
            continue
        seen.append(key)
        card, branch, builder = done
        changed = changed_files(config, root, branch)
        files = screen_files(config, changed)
        if not files:
            continue  # no screen changed: nothing to look at
        walks, why = wanted(config, person, root, now)
        if not walks:
            kept = why.startswith(AWAY_WHY) and owe(held, {"card": card, "branch": branch, "sha": tip(root, branch),
                                                           "builder": builder, "files": files, "url": "",
                                                           "step": journey_step(config, root, changed)}, why, now)
            lines.append(f"preview: #{card} stays off the local stack: {why}" + ("; saved for their return" * kept))
            continue
        walked = set(held.setdefault("walked", []))
        walk = "loop" if walks == "loop" else "" if card in walked else "once"
        if walk:
            held["walked"] = sorted(walked | {card})
        for older in [b for b, data in branches.items() if data.get("card") == card and b != branch]:
            del branches[older]  # a newer branch for the card, such as a rebased one, replaces it
        branches[branch] = {"card": card, "builder": builder, "at": now}
        new.append({"card": card, "branch": branch, "sha": tip(root, branch), "builder": builder, "files": files,
                    "walk": walk, "step": journey_step(config, root, changed)})
        new[-1].update(answering(held, new[-1]))
    del seen[:-KEEP]
    lines += owed_back(config, person, root, held, new, now)
    for branch in [b for b in branches if not unbatched(config, root, b)]:
        del branches[branch]  # its batch took it: the next run leaves it out
    if new:
        lines += ask(config, held, lead, person, new, now)
    wait.write_json(state_file(config), held)
    return lines + collect(config, lead, person, now)


def ask(config: dict, held: dict, lead: str, person: str, new: list[dict], now: float) -> list[str]:
    """Send the preview host a request for the new cards, holding every branch on the preview: here, the run takes it
    at once (take); another computer gets a preview request on the coordination issue (hosting). The new cards'
    branches go first: the command merges in the order given and skips a branch that conflicts with what it holds,
    so a conflict leaves out an older card's branch, not the one just asked for."""
    from colony import hosting, presence

    to = host_of(config)
    asked = list(dict.fromkeys(card["branch"] for card in new))
    order = asked + [branch for branch in held["branches"] if branch not in asked]
    data = {"id": uuid.uuid4().hex[:12], "to": to, "lead": lead.lower(), "person": person,
            "branches": [f"origin/{branch}" for branch in order], "cards": new, "at": now}
    held.setdefault("asked", {})[data["id"]] = {"to": to, "lead": lead.lower(), "cards": [c["card"] for c in new],
                                                "at": now}
    cards = ", ".join(f"#{c['card']}" for c in new)
    if to == presence.computer():
        take(config, data)
        return [f"preview: {cards} go on the local stack here, with {len(data['branches'])} branches"]
    hosting.post(config, hosting.body("preview", data))
    return [f"preview: {cards} go on the local stack on {to}, through a preview request"]


def collect(config: dict, lead: str, person: str, now: float) -> list[str]:
    """The results back for the lead's requests: this computer's own run's, and a host's replies on the coordination
    issue, read at most every READ_EVERY seconds while one waits. A request with no result in REPLY_WAIT is dropped,
    and the lead hears it. Every lead's wait on this computer shares the state file, so each takes only the requests
    it asked: two leads once pinged the person twice for one card."""
    from colony import hosting, presence

    held = wait.read_json(state_file(config), {})
    every = held.get("asked") or {}
    asked = {key: data for key, data in every.items() if data.get("lead", lead.lower()) == lead.lower()}
    if not asked:
        return []
    here = presence.computer()
    results = wait.read_json(wait.state_path(config["project"]["name"], RESULTS), {})
    found = {key: results[key] for key, data in asked.items() if data.get("to") == here and key in results}
    if any(data.get("to") != here for data in asked.values()) and now - held.get("read_at", 0) >= READ_EVERY:
        held["read_at"] = now
        logins = hosting.own_logins(config, person)
        for comment in presence.read_comments(config):
            if str((comment.get("user") or {}).get("login") or "").lower() not in logins:
                continue
            parsed = hosting.parse(comment.get("body", ""))
            if parsed and parsed[0] == "reply" and parsed[1]["id"] in asked and isinstance(parsed[1].get("result"), dict):
                found[parsed[1]["id"]] = parsed[1]["result"]
    lines = []
    for key, data in list(asked.items()):
        if key in found:
            lines += drop_skipped(held, found[key])
            lines += finish(config, lead, person, data["to"], found[key], data.setdefault("told", []))
            lines += remember(config, person, held, data["to"], found[key], now)
            if not found[key].get("partial"):  # a partial result waits on for its walks
                del every[key]
        elif now - float(data.get("at") or 0) > REPLY_WAIT:
            del every[key]
            lines.append(f"preview: {data['to']} sent no result for #{', #'.join(map(str, data['cards']))} within "
                         f"{REPLY_WAIT // 60} minutes")
    held["asked"] = every
    wait.write_json(state_file(config), held)
    return lines


def drop_skipped(held: dict, result: dict) -> list[str]:
    """Take each branch the stack skipped off the preview, so the next run doesn't ask for it again: one branch
    replaced by a rebased one was asked for, and skipped, in 15 later runs. Its card's next done line puts it back.
    Returns a digest line for each branch taken off."""
    branches, lines = held.setdefault("branches", {}), []
    for skipped in (result.get("preview") or {}).get("skipped") or []:
        branch = str(skipped.get("branch") or "").removeprefix("origin/") if isinstance(skipped, dict) else ""
        if branches.pop(branch, None) is not None:
            lines.append(f"preview: {branch} leaves the local stack, which skipped it: "
                         f"{skipped.get('reason') or 'no reason given'}")
    return lines


def finish(config: dict, lead: str, person: str, host: str, result: dict, told: list | None = None) -> list[str]:
    """Tell what a run brought: put a line in the lead's digest for each card and ping the person on their Needs
    issue, with the screen's link when it is open or waits on their sign-in, else with "Preview blocked" and why, and
    send a failed `loop` walk back to the card's builder. A stack that did not start is blocked for every card asked.
    A run's result can come in parts, a partial one as each card's guide reports and the whole once its walks end, so
    `told` keeps the pings and walks told already, by the card's place in the request, such as "0: #10 guide", and
    none is told twice."""
    told = [] if told is None else told
    shown = result.get("preview") or {}
    if not shown.get("ready"):
        if "stack" in told:
            return []
        told.append("stack")
        asked = ", ".join(f"#{n}" for n in result.get("asked") or [])
        why = str(result.get("error") or "its preview line says not ready")[:400]
        sentence = f"Preview blocked{' for ' + asked if asked else ''}: the stack on {host} did not start: {why}"
        return [f"preview: {sentence}" + (ping(config, lead, person, sentence) if asked else "")]
    lines = []
    for at, card in enumerate(result.get("cards") or []):  # a part holds the cards before it, in the same order
        n, url, state = card["card"], card.get("url") or shown.get("web", ""), card.get("state")
        checked = f" (checked: {checks_text(card)})" if checks_text(card) else ""
        checked += step_said(card.get("step") or {}) + answers_said(card)
        if state == "ready":
            sentence = f"#{n} ({card['branch']}) is open at its changed screen on {host}: {url}{checked}" + \
                times_text(result, card)
        elif state == "sign-in":
            sentence = f"#{n} ({card['branch']}) waits on a sign-in for you on {host}: {url}{checked}"
        else:
            sentence = f"Preview blocked: #{n} ({card['branch']}) on {host}: {card.get('reason') or 'no reason given'}"
        if f"{at}: #{n} guide" not in told:
            told.append(f"{at}: #{n} guide")
            lines.append(f"preview: {sentence}" + ping(config, lead, person, sentence))
        if not card.get("walk") or f"{at}: #{n} walk" in told:
            continue
        told.append(f"{at}: #{n} walk")
        lines.append(walk_line(config, lead, person, host, card))
        if card.get("walk") == "fail" and card.get("mode") == "loop":
            lines.append(send_back(config, lead, card))
    return lines


def walk_line(config: dict, lead: str, person: str, host: str, card: dict) -> str:
    """The digest line for a card's walk. A failed walk is told to the person too, on its own, with its reason: 12
    of 14 walks failed, and each was one bare `fail` in the lead's digest, after a line that said the screen was
    open."""
    n, walk = card["card"], card["walk"]
    if walk != "fail":
        return f"preview: #{n}'s walk on {host}: " + ("left no report" if walk == "no report" else walk)
    found = "; ".join(card.get("findings") or [])[:400] or f"walk-{n}.md on {host} names no failure"
    sentence = f"the walk of #{n} ({card['branch']}) on {host} failed: {found}"
    return f"preview: {sentence}" + ping(config, lead, person, sentence)


def ping(config: dict, lead: str, person: str, sentence: str) -> str:
    """Mention the person on their Needs issue with the sentence, signed by the lead so no wait takes it as a line;
    returns how it went, for the digest line."""
    from colony import decisions

    login = login_of(config, person)
    if not login:
        return f"; no ping: [people.{person}] names no login"
    try:
        number = decisions.needs_issue(config, person)
        decisions.comment(config, number, f"@{login} preview: {sentence} (from {lead})")
    except (cli.ColonyError, wait.GhError, OSError, ValueError) as e:
        return f"; the ping was not posted: {e}"
    return f"; pinged @{login} on #{number}"


def login_of(config: dict, person: str) -> str:
    table = config.get("people", {}).get(person, {})
    given = table.get("login", "") if isinstance(table, dict) else ""
    return str((given[0] if given else "") if isinstance(given, list) else given)


def send_back(config: dict, lead: str, card: dict) -> str:
    """Post a failed `loop` walk's findings for the card's builder on its card; its next done line walks it again."""
    from colony import transport

    found = "; ".join(card.get("findings") or [])[:300] or "see the walk report on the preview host"
    sentence = f"the preview walk of #{card['card']} failed: {found}. Fix it and post done again"
    try:
        transport.send(config, card["builder"], wait.compose(card["builder"], sentence, lead), card=card["card"])
    except (cli.ColonyError, OSError) as e:
        return f"preview: #{card['card']}'s walk findings did not reach {card['builder']}: {e}"
    return f"preview: #{card['card']}'s walk findings went to {card['builder']}"


# The host's side: one runner at a time takes the newest request


def take(config: dict, data: dict) -> str:
    """Queue a request for this computer's runner, and start the runner unless one runs. A queued request not run yet
    is merged into the new one: the newest branches, and every card still to open. A request taken before is
    skipped. Returns a line, or "" when it was taken before."""
    from colony import waits

    project = config["project"]["name"]
    path = wait.state_path(project, QUEUE)
    held = wait.read_json(path, {})
    taken = held.setdefault("taken", [])
    if data["id"] in taken:
        return ""
    taken.append(data["id"])
    del taken[:-KEEP]
    queued = held.get("next")
    if queued:
        data = dict(data, cards=queued["cards"] + data["cards"], ids=queued.get("ids", [queued["id"]]) + [data["id"]])
    held["next"] = data
    pid = int(held.get("pid") or 0)
    running = pid and waits.alive(pid) or time.time() - float(held.get("starting") or 0) < START_WAIT
    if not running:
        held["starting"] = time.time()  # a second request before the runner notes its pid starts no second one
    wait.write_json(path, held)
    if running:
        return f"preview request {data['id']} waits for the run going now"
    take_again(config)
    return f"preview request {data['id']} runs now"


def take_again(config: dict) -> None:
    """Start the runner in the background, `colony preview-run`, logging to ~/.colony/<project>/preview-run.log."""
    from colony import capacity

    log = wait.state_path(config["project"]["name"], "preview-run").with_suffix(".log")
    capacity.spawn([sys.executable, "-m", cli.NAME, "preview-run"], log)


def run(config: dict, args=None) -> int:
    """`colony preview-run`: take the queued requests one at a time until none waits, each a run of the command,
    then the guide and the walker for its cards, and keep each result by its request's ids. A card's result is kept
    as soon as its guide reports, marked partial, so the person's ping goes out before the walk, and a run that dies
    in the walk still sends it. Its progress, and an exception or the signal that ends it, go to preview-run.log."""
    project = config["project"]["name"]
    path = wait.state_path(project, QUEUE)
    ending = {signum: signal.signal(signum, ended) for signum in END_SIGNALS}
    try:
        while True:
            held = wait.read_json(path, {})
            data = held.pop("next", None)
            held["pid"] = os.getpid()
            held.pop("starting", None)
            wait.write_json(path, held)
            if not data:
                return 0
            say(f"request {data['id']}: {', '.join(data['branches'])}, for "
                f"#{', #'.join(str(card['card']) for card in data['cards'])}")
            result = run_once(config, data, keep=lambda partial: keep_result(project, data, partial))
            keep_result(project, data, result)
            say(f"request {data['id']} done: {result.get('error') or 'kept its result'}")
    except Exception:
        say(f"failed:\n{traceback.format_exc()}")
        return 1
    finally:
        held = wait.read_json(path, {})
        if held.get("pid") == os.getpid():
            held.pop("pid")
        wait.write_json(path, held)
        if held.get("next") and not held.get("pid"):  # a request that came as this run ended starts the next one
            take_again(config)
        for signum, old in ending.items():
            signal.signal(signum, old)


def ended(signum, frame) -> None:
    """A terminate or hang-up signal ends the run through its finally, saying so in the log, rather than at once
    with no word: Python's own default for them."""
    say(f"ended by {signal.Signals(signum).name}")
    raise SystemExit(128 + signum)


def say(text: str) -> None:
    """A line in preview-run.log, the runner's output, written at once."""
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} preview-run {os.getpid()}: {text}", flush=True)


def keep_result(project: str, data: dict, result: dict) -> None:
    """Keep a request's result under each of its ids, the newest KEEP; a partial one is replaced as cards go on."""
    path = wait.state_path(project, RESULTS)
    results = wait.read_json(path, {})
    for key in data.get("ids") or [data["id"]]:
        results[key] = result
    for key in list(results)[:-KEEP]:
        del results[key]
    wait.write_json(path, results)


def run_once(config: dict, data: dict, root=None, keep=None) -> dict:
    """Run the command for the request's branches, then the guide and the walker for each of its cards. `keep` gets
    the result so far, marked partial, each time a card's guide reports, before its walk. Two times are kept apart:
    `startup_seconds`, the command's own run until the stack answers, and each ready card's `ready_seconds`, from
    the run's start until its changed screen passed its checks; the records showed 37 s of the first and 157 s of
    the second, as medians, and only the first was ever told."""
    root = root or cli.repo_root()
    began = clock()
    asked = [card["card"] for card in data["cards"]]
    personas = dict.fromkeys((card.get("step") or {}).get("persona") for card in data["cards"])
    line = command_line(settings(config)["command"], data["branches"], [p for p in personas if p])
    command, shell, env = portable.shell(line, dict(os.environ))
    try:
        proc = portable.run_within(command, RUN_MINUTES * 60, shell=shell, cwd=root, env=env, capture_output=True,
                                   text=True, errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return {"preview": None, "error": f"{line}: {e}", "cards": [], "asked": asked}
    shown, startup = preview_of(proc.stdout), round(clock() - began)
    if not shown or not shown.get("ready"):
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
        return {"preview": shown, "error": f"{line} exited {proc.returncode}: {' / '.join(tail)}", "cards": [],
                "asked": asked, "startup_seconds": startup}
    folder = wait.state_path(config["project"]["name"], "preview-reports").with_suffix("") / data["id"]
    folder.mkdir(parents=True, exist_ok=True)
    say(f"the stack answers on {shown.get('web', '')}, {startup} s after the run began")
    cards = []

    def guided(got: dict) -> None:
        if got.get("state") == "ready":
            got["ready_seconds"] = round(clock() - began)
        say(f"#{got['card']}'s guide: {got.get('guide') or 'no report'} {got.get('url', '')}".rstrip()
            + (f"; blocked: {got.get('reason')}" if got.get("state") == "blocked" else "")
            + (f"; ready {got['ready_seconds']} s after the run began" if "ready_seconds" in got else ""))
        if keep:
            keep({"preview": shown, "error": "", "cards": cards + [dict(got)], "partial": True,
                  "startup_seconds": startup})

    for card in data["cards"]:
        cards.append(open_card(config, root, folder, shown, card, guided))
    return {"preview": shown, "error": "", "cards": cards, "startup_seconds": startup}


def open_card(config: dict, root, folder: Path, shown: dict, card: dict, guided=None) -> dict:
    """Check the stack holds the card's revision, then open its changed screen with the guide, tell `guided` what it
    found, and walk it when its walk says so. A card the stack lacks is blocked: no guide opens the old screen and no
    walk runs on it, as three walks did in the records."""
    from colony import batch

    n = card["card"]
    got = {"card": n, "branch": card["branch"], "builder": card["builder"], "mode": card.get("walk") or "",
           "checks": {"revision": revision(root, shown, card)}}
    if card.get("sha"):
        got["sha"] = card["sha"]  # the revision the person is shown, for their look and their notes
    if card.get("step"):
        got["step"] = card["step"]
    if card.get("answers"):
        got["answers"] = card["answers"]
    sha = str(card.get("sha") or "")[:10]
    if not got["checks"]["revision"]["ok"]:
        got["state"], got["reason"] = "blocked", got["checks"]["revision"]["detail"]
        if guided:
            guided(got)
        return got
    report = folder / f"guide-{n}.md"
    prompt = batch.fill(cli.package_file("prompts", "preview-guide.md"), web=shown.get("web", ""), card=n,
                        branch=card["branch"], sha=sha, screens=batch.screens_text(config, card["files"]),
                        browser=batch.guide_browser_text(config, f"preview-{n}"), report=report,
                        journey=step_text(card.get("step") or {}, shown.get("web", ""))
                        + feedback_text(card.get("answers") or [], shown.get("web", "")))
    found = agent(config, "guide", prompt, root, report, guide_of)
    if found:
        got["guide"], got["url"] = found["guide"], found["url"]
        got["checks"].update({"sign-in": sign_in_check(found), "route": route(found["url"]), "data": data_check(found)})
    got["state"], got["reason"] = verdict(n, found, got["checks"])
    if guided:
        guided(got)
    if card.get("walk") and got["state"] != "blocked":
        report = folder / f"walk-{n}.md"
        prompt = batch.fill(cli.package_file("prompts", "preview-walk.md"), web=shown.get("web", ""), card=n,
                            branch=card["branch"], sha=sha, screens=batch.screens_text(config, card["files"]),
                            browser=batch.browser_text(config, folder, f"preview-{n}"), report=report)
        walked = agent(config, "walker", prompt, root, report, batch.parse_walk)
        got["walk"] = walked or "no report"
        say(f"#{n}'s walk: {got['walk']}")
        if walked == "fail":
            got["findings"] = walk_failures(report.read_text())
    return got


def guide_of(text: str) -> dict | None:
    """A preview guide's report: its first line, `guide: ready <url>`, `guide: sign-in <url>` or `guide: blocked
    <reason>`, and its `account:` and `data:` lines; None when the first line is none of those."""
    lines = text.strip().splitlines()
    first = GUIDE_LINE.match(lines[0]) if lines else None
    if not first:
        return None
    guide, rest = first[1].lower(), first[2]
    account, data = ACCOUNT_LINE.search(text), DATA_LINE.search(text)
    return {"guide": guide, "url": "" if guide == "blocked" else (rest.split() or [""])[0],
            "why": rest if guide == "blocked" else "", "account": account[1] if account else "",
            "data": data[1].lower() if data else "", "missing": data[2] if data else ""}


def sign_in_check(found: dict) -> dict:
    """The sign-in check, from the guide's report: a test account signed in, none needed, or a sign-in page left for
    the person. Two of the records' walks failed on sign-in alone."""
    account = found["account"]
    if found["guide"] == "sign-in":
        return {"ok": False, "detail": "no test account got in, so the guide left the sign-in page for you"}
    if not account:
        return {"ok": None, "detail": "the guide named no account"}
    if account.lower() == "none":
        return {"ok": True, "detail": "the screen needs no sign-in"}
    return {"ok": True, "detail": f"signed in as {account}"}


def data_check(found: dict) -> dict:
    """The test data check, from the guide's report: whether the test account holds what the changed step needs to
    show the change. Missing data failed two walks in the records, and was behind two more."""
    if found["data"] == "missing":
        return {"ok": False, "detail": f"the test data lacks {found['missing'] or 'what the step needs'}"}
    if found["data"] == "ok":
        return {"ok": True, "detail": "the test data serves the step"}
    return {"ok": None, "detail": "the guide did not say whether the test data serves the step"}


def route(url: str) -> dict:
    """The route check: the run asks the guide's address itself. A page that answers, even 401 or 403 to a request
    with no session, passes; Page not found, a server error or no answer fails, as dev-only routes answered 404 on
    the stack's production build in two walks."""
    if not url.startswith(("http://", "https://")):
        return {"ok": None, "detail": "the guide gave no address to check"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the stack is local: no proxy
    try:
        with opener.open(url, timeout=ROUTE_SECONDS) as reply:
            return {"ok": True, "detail": f"{url} answers {reply.status}"}
    except urllib.error.HTTPError as e:
        return {"ok": e.code in (401, 403), "detail": f"{url} answers {e.code}"}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "detail": f"{url} does not answer: {getattr(e, 'reason', e)}"}


def verdict(n: int, found: dict | None, checks: dict) -> tuple[str, str]:
    """The card's state and why: `ready` only when the guide shows the changed step and no check failed, `sign-in`
    when it waits on the person's sign-in, else `blocked` with the first reason. A check it could not make is no
    failure, and the line to the person names it."""
    if not found:
        return "blocked", f"the guide set up no screen; guide-{n}.md on the preview host says why"
    if found["guide"] == "blocked":
        return "blocked", found["why"] or "the guide could not open the changed step"
    failed = [checks[name]["detail"] for name in ("route", "data") if checks.get(name, {}).get("ok") is False]
    if failed:
        return "blocked", failed[0]
    return found["guide"], ""


def feedback_text(answers: list[dict], web: str) -> str:
    """The guide prompt's lines on the person's notes this revision answers: each note, the commit and the address
    they were shown, and to open that same state first, on this stack's address; "" with none."""
    if not answers:
        return ""
    lines = ["", "This revision answers the person's notes on an earlier one. Open the same state they looked at "
                 "first, so they can compare:"]
    lines += [f'- on {str(note.get("sha") or "?")[:10]}, at {on_stack(note.get("url") or "", web) or "no address"}: '
              f'"{note.get("text", "")}"' for note in answers]
    return "\n".join(lines)


def answers_said(card: dict) -> str:
    """The notes a card's screen answers, with both commits, for the line to the person; "" with none."""
    answers, now = card.get("answers") or [], str(card.get("sha") or "")[:10]
    return "".join(f'; answers your note on {str(note.get("sha") or "?")[:10]}: "{str(note.get("text", ""))[:120]}" '
                   f"(was {str(note.get('sha') or '?')[:10]}, now {now or 'a commit not named'})" for note in answers)


def step_said(step: dict) -> str:
    """The Journey step a card opened at, or why the map gave none, for the line to the person; "" with no map."""
    if step.get("note"):
        return f"; journey: {step['note']}, so the guide found the step from the card"
    return f"; at Journey step {step['id']}" + (f" as {step['persona']}" if step.get("persona") else "") \
        if step.get("id") else ""


def times_text(result: dict, card: dict) -> str:
    """The run's two times, kept apart, for the line to the person: when the stack answered, and when the card's
    screen was ready to use; "" when neither was measured."""
    said = [f"stack up in {duration(result['startup_seconds'])}" if "startup_seconds" in result else "",
            f"screen ready {duration(card['ready_seconds'])} after the run began" if "ready_seconds" in card else ""]
    return "; " + ", ".join(part for part in said if part) if any(said) else ""


def duration(seconds) -> str:
    """Seconds as `37 s` or `2 min 37 s`."""
    seconds = int(seconds)
    return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"


def checks_text(card: dict) -> str:
    """The checks made before the person was asked to look, in one line, or "" when none was made."""
    checks = card.get("checks") or {}
    return "; ".join(checks[name]["detail"] for name in CHECKS if name in checks)


def walk_failures(text: str) -> list[str]:
    """A failed walk's reasons, at most five: its `flow — what happened — screenshot — file` lines, else the flow
    lines that say fail, since a walk blocked before the screen often takes no screenshot to name."""
    from colony import batch

    found = [f"{f.path}: {f.text}" if f.path else f.text for f in batch.parse_walk_failures(text)]
    found = found or [line.strip(" -*") for line in text.splitlines()[1:] if re.search(r"\bfail", line, re.I)]
    return [line[:300] for line in found if line][:5]


def revision(root, shown: dict, card: dict) -> dict:
    """Whether the stack holds the revision the card's done line asked to see, as {"ok", "detail"}: the stack's
    preview line must not list the branch as skipped, must list it among `held` when it gives that list, and its
    `commit` must hold the branch's commit (holds). Anything it can't confirm fails: in the records one stack lacked
    the branch asked for and its guide still said ready."""
    branch, sha, commit = f"origin/{card['branch']}", str(card.get("sha") or ""), str(shown.get("commit") or "")
    for skipped in shown.get("skipped") or []:
        if isinstance(skipped, dict) and skipped.get("branch") == branch:
            return {"ok": False, "detail": f"the stack skipped {branch}: {skipped.get('reason') or 'no reason given'}"}
    if isinstance(shown.get("held"), list) and branch not in shown["held"]:
        return {"ok": False, "detail": f"the stack does not hold {branch}"}
    if not commit:
        return {"ok": False, "detail": "the stack's preview line names no commit, so its revision can't be confirmed"}
    if not sha:
        return {"ok": False, "detail": f"no revision of {branch} was kept from its done line, so none can be confirmed"}
    code, said = holds(root, commit, sha, card["branch"])
    if code == 0:
        return {"ok": True, "detail": f"the stack at {commit[:10]} holds {branch} at {sha[:10]}"}
    if code == 1:
        return {"ok": False, "detail": f"the stack at {commit[:10]} does not hold {branch} at {sha[:10]}, the revision "
                                       "its done line asked for"}
    return {"ok": False, "detail": f"can't confirm the stack at {commit[:10]} holds {sha[:10]}: {said}"}


def holds(root, commit: str, sha: str, branch: str) -> tuple[int, str]:
    """`git merge-base --is-ancestor sha commit`: 0 when the stack's commit holds the revision, 1 when it does not,
    else git's error, after one fetch of the branch in case this checkout lacks the commit."""
    ask = ["git", "merge-base", "--is-ancestor", sha, commit]
    proc = subprocess.run(ask, cwd=root, capture_output=True, text=True, errors="replace")
    if proc.returncode not in (0, 1):
        subprocess.run(["git", "fetch", "-q", "origin", branch], cwd=root, capture_output=True)
        proc = subprocess.run(ask, cwd=root, capture_output=True, text=True, errors="replace")
    return proc.returncode, proc.stderr.strip()


def agent(config: dict, role: str, prompt: str, root, report: Path, parse):
    """Run one headless claude session for the guide or the walker, and read its report; None when it left none."""
    from colony import batch

    cmd = batch.claude_cmd(config, role, prompt, add_dirs=[report.parent])
    try:
        portable.run_within(cmd, AGENT_MINUTES * 60, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return parse(report.read_text()) if report.exists() else None


def replies(config: dict) -> list[str]:
    """For the host's serve pass: post a reply with its result for each preview request a host took for another
    computer and has run, once."""
    from colony import hosting

    project = config["project"]["name"]
    path = wait.state_path(project, RESULTS)
    results = wait.read_json(path, {})
    queue = wait.read_json(wait.state_path(project, QUEUE), {})
    lines = []
    for key, result in results.items():
        if result.get("replied") or key not in queue.get("from_hosting", []):
            continue
        shown = result.get("preview") or {}
        text = f"preview ran on {shown.get('web') or 'no address'}: " + (
            ", ".join(f"#{c['card']} {c.get('state') or 'not opened'}"
                      + (f", walk {c['walk']}" if c.get("walk") else "") for c in result.get("cards") or [])
            or result.get("error") or "no cards")
        hosting.post(config, hosting.body("reply", {"id": key, "text": text, "result": result}))
        result["replied"] = True
        lines.append(text)
    wait.write_json(path, results)
    return lines


def take_request(config: dict, data: dict) -> str:
    """A host's serve pass takes a preview request: it is queued like this computer's own, and its result goes back
    as a reply (replies)."""
    project = config["project"]["name"]
    path = wait.state_path(project, QUEUE)
    held = wait.read_json(path, {})
    hosted = held.setdefault("from_hosting", [])
    if data["id"] not in hosted:
        hosted.append(data["id"])
        del hosted[:-KEEP]
        wait.write_json(path, held)
    return take(config, data)


# The person's side: `colony preview`


def last_stack(config: dict) -> dict:
    """The preview line of the newest run on this computer whose stack started, {} when none has."""
    results = wait.read_json(wait.state_path(config["project"]["name"], RESULTS), {})
    return next((r["preview"] for r in reversed(list(results.values())) if isinstance(r, dict)
                 and isinstance(r.get("preview"), dict) and r["preview"].get("ready")), {})


def open_step(config: dict, args) -> int:
    """`colony preview step <id>`: one Journey step on the stack this computer last ran, its route signed in as the
    persona whose saved progress stands there, with the revision the stack runs and whether its route answers; on
    the app's own address when no stack has run here. `--open` opens it in the browser."""
    from colony import journeys

    found = journeys.map_or_refuse(config, cli.repo_root())
    if wrong := journeys.unknown_steps(found, [args.id]):
        raise cli.ColonyError("; ".join(wrong))
    step = journey_step_of(config, journeys.steps_by_id(found, [args.id])[0])
    shown = last_stack(config)
    web = str(shown.get("web") or "")
    print(f"Journey step {args.id}{' (' + step['name'] + ')' if step['name'] else ''}: route "
          f"{step['route'] or 'none'}, persona {step['persona'] or 'none'}.")
    if step.get("note"):
        print(f"{step['note'][0].upper()}{step['note'][1:]}, so open {web or 'the app'} and go to the step from there.")
    if not web:
        link = step["link"] or ""
        print("No preview stack has run on this computer" + (f"; on the app's own address: {link}" if link else "."))
        return opened(link, args)
    held = ", ".join(shown.get("held") or []) or "the branches its preview line does not list"
    print(f"The preview stack at {web} runs {str(shown.get('commit') or 'a commit it does not name')[:10]}, "
          f"holding {held}.")
    import urllib.parse

    answer = route(urllib.parse.urljoin(web, step["route"] or "/"))
    if answer["ok"] is False:
        print(f"Preview blocked: {answer['detail']}; the stack may have stopped since its last run.")
        return 1
    link = on_stack(step["link"], web) if step["link"] else ""
    print((f"Open {link}" if link else f"Open {web}") + f" ({answer['detail']}).")
    return opened(link or web, args)


def looked(config: dict, args) -> int:
    """`colony preview looked <card> pass|fail`: the person's own word on the card's preview, the one look that takes
    it off the saved list, kept with the revision and address they were shown, and as their look at its Journey
    step (journeys.record_walks), as `colony walked` keeps theirs on a batch."""
    from colony import journeys

    n = str(args.card).lstrip("#")
    lock = state_file(config).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as handle, portable.lock(handle):
        held = wait.read_json(state_file(config), {})
        was = (held.get("owed") or {}).pop(n, None)
        entry = was or (held.get("shown") or {}).get(n)
        if not entry:
            raise cli.ColonyError(f"#{n} has no preview this computer's lead showed you or saved for you")
        sha = str(entry.get("sha") or "")
        held.setdefault("looked", {})[n] = {"result": args.result, "sha": sha, "url": entry.get("url", ""),
                                            "at": time.time()}
        wait.write_json(state_file(config), held)
    step = (entry.get("step") or {}).get("id")
    if step:
        journeys.record_walks(config, "look", {step: args.result}, f"preview #{n}")
    print(f"Your look at #{n} ({entry['branch']}{' at ' + sha[:10] if sha else ''}): {args.result}, kept"
          + ("; off the saved list" if was else "") + (f"; Journey step {step}'s look is {args.result}" if step else ""))
    return 0


def note(config: dict, args) -> int:
    """`colony preview note <card> "<text>"`: the person's feedback on the preview they were shown, kept with its
    commit, address and step, so the card's next revision answers it at the same state (answering), and sent to the
    card's builder as a line on the card."""
    from colony import transport

    n, text = str(args.card).lstrip("#"), " ".join(args.text.split())
    if not text:
        raise cli.ColonyError("a note needs its text, such as \"the save button is hidden on a phone\"")
    lock = state_file(config).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as handle, portable.lock(handle):
        held = wait.read_json(state_file(config), {})
        entry = (held.get("shown") or {}).get(n) or (held.get("owed") or {}).get(n)
        if not entry:
            raise cli.ColonyError(f"#{n} has no preview this computer's lead showed you, so a note can't name the "
                                  "revision it is about")
        sha, url = str(entry.get("sha") or ""), entry.get("url") or ""
        held.setdefault("notes", {}).setdefault(n, []).append(
            {"text": text, "sha": sha, "url": url, "step": entry.get("step") or {}, "at": time.time()})
        wait.write_json(state_file(config), held)
    builder = entry.get("builder") or str(entry.get("branch", "")).split("/", 1)[0]
    sentence = (f"the person's note on #{n}'s preview at {sha[:10] or 'a commit not named'}"
                f"{', ' + url if url else ''}: {text}. Revise it and post done again; the next preview opens there")
    where = f"kept with {sha[:10]}" if sha else "kept"
    try:
        transport.send(config, builder, wait.compose(builder, sentence, cli.person_of(config, args) or "the person"),
                       card=int(n))
    except (cli.ColonyError, OSError, ValueError) as e:
        print(f"Your note on #{n}: {where}, and it did not reach {builder}: {e}")
        return 1
    print(f"Your note on #{n}: {where}{' at ' + url if url else ''}, and sent to {builder} on the card")
    return 0


def opened(link: str, args) -> int:
    """Open `link` in the browser when `--open` asks and there is one; 0 either way."""
    if getattr(args, "open", False) and link.startswith(("http://", "https://")):
        import webbrowser

        webbrowser.open(link)
    return 0


def register(sub) -> None:
    p = sub.add_parser("preview", help="the person's side of Colony Local: `preview step <id>` opens a Journey step "
                                       "on the preview stack, signed in as its persona, `preview looked` gives a "
                                       "card your own look, and `preview note` your feedback")
    inner = p.add_subparsers(dest="preview_command", metavar="command", required=True)
    q = inner.add_parser("step", help="open one Journey step on the stack this computer last ran: its route, as the "
                                      "persona whose saved progress stands there, with the revision the stack runs")
    q.add_argument("id", help="the step's id in the journey map, such as student.berkeley.sources")
    q.add_argument("--open", action="store_true", help="open it in the browser too")
    q.set_defaults(run=open_step)
    q = inner.add_parser("looked", help="your own look at a card's preview, pass or fail: it takes the card off the "
                                        "list saved while you were away, which no walk does")
    q.add_argument("card", help="the card's number, such as 4416")
    q.add_argument("result", choices=("pass", "fail"))
    q.set_defaults(run=looked)
    q = inner.add_parser("note", help="your feedback on a card's preview, kept with the commit and address you were "
                                      "shown and sent to its builder; its next revision opens at the same state")
    q.add_argument("card", help="the card's number, such as 4416")
    q.add_argument("text", help="what you saw, in quotes")
    q.add_argument("--person", help="who writes it, your default person when unset")
    q.set_defaults(run=note)
    p = sub.add_parser("preview-run", help="what a preview host runs in the background: start the stack for the "
                                           "queued preview request, open each card's screen, and keep the result")
    p.set_defaults(run=run)
