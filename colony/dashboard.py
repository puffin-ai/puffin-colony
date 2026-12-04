"""The dashboard: `colony dashboard` serves a local hub of the team at http://127.0.0.1:7777 ([dashboard] port) and
opens it in the browser. It runs only while the person keeps it running, in the foreground until Ctrl+C.

The page shows rather than tells, top to bottom:
1. The header: the Puffin logo, the repo and branch, the Colony version, a live clock, and a ring per account on
   this computer, filled to its weekly use, red when an account is full (rings).
2. Needs you: a card for each thing that waits on the person (needs): a session stuck on a prompt first, then each
   pending decision and each drafted group, oldest first. Each card's buttons act: an option answers the decision
   through decisions.answer, as `colony answer` does, the solid one being the lead's default; Approve records the yes
   through boot.plan_approve, as `colony plan approve` does; a stuck session's button brings its terminal up.
3. Right now: a panel per computer with its load and helpers against its cap, and in it a tile per lead with a ring of
   its cards done, in flight and left, and its live helpers inside, each with a bar of its time against its card's
   prediction, orange when over (floor). A lead that is gone shows grey, never as building. A lead with nothing live
   shrinks to a grey pill, and every gone helper folds into one count pill.
4. Today: a lane per lead from 00:00, its session or group as a bar, orange while it runs, green once its group is
   done and grey once it stopped, a white tick for each pull request of its merged today, and a line at now (lanes).
   A lane Colony can't place is left out, never guessed.
5. The plan as stacked bars of each group's cards, the pull requests merged today, and the decisions of the last
   DECIDED_HOURS.

Clicking a lead or a helper whose session saved its cmux ids (watch.cmux_of) brings its terminal to the front with
`cmux select-workspace` and `cmux focus-panel`, with no model call. A session on another computer shows, and can't be
clicked: no channel reaches its terminal yet.

GET only reads. A press is a POST to /act, which must carry the token minted when the server started and embedded in
the page, and come from the page itself (its Origin and Host name 127.0.0.1 or localhost on this port); anything else
is refused. The page follows the system's light or dark mode, fits a phone without scrolling sideways, and every
REFRESH seconds its script fetches the page again and swaps the body in place. Its colours and logo are Puffin's own,
copied from the Puffin glass tokens and logo, and it loads no font, script or image from anywhere.

It reads only what Colony already writes: the state folder (~/.colony/<project>/: pulses, intents, plans, the
decisions ledger, saved usage readings) and the team's status comments, the board and the merged pull requests on
GitHub. It makes no model call and fetches no usage reading (cli.NO_REFRESH_ENV), and reads GitHub at most once per
GITHUB_EVERY: one source per read, the stalest first, so each is at most len(SOURCES) minutes old. Like the status
page, it shows no path on a computer, no command output and no secret.
"""
from __future__ import annotations

import argparse
import contextlib
import hmac
import html
import io
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from colony import __version__, cli, wait

PORT = 7777
REFRESH = 30  # seconds: the page fetches itself again this often, and is built again at most this often
GITHUB_EVERY = 60  # seconds: at most one GitHub reading this often
SOURCES = {"statuses": "status comments", "cards": "board cards", "merged": "merged pull requests"}  # what is read
# from GitHub, one per reading, the stalest first
IDLE_POLL = 5.0  # seconds the server sleeps between looks at a shutdown request: an idle server costs nothing
MERGED_MAX = 50
MERGES_SHOWN = 6  # the newest merges listed; the rest fold under "n more"
DECIDED_HOURS = 24  # the answered decisions shown are this recent
DECIDED_SHOWN = 6
LANES_MAX = 12  # the most lanes on the timeline, the ones that started first
WARN_AT = 80  # percent of a week's use at which an account's ring turns amber
CARD = re.compile(r"#(\d+)")
SHORT = {"working": "working", "waiting": "waiting", "holding": "waiting", "limited": "waiting", "prompt": "stuck",
         "done": "done", "idle": "idle", "gone": "gone"}  # watch.standing's word, as the page says it
FLIGHT = ("In progress", "In review")  # the board's columns of cards being built
HELPER_BRANCH = re.compile(r"[A-Za-z0-9_.-]+/(\d+)")  # a helper's branch, <helper>/<card>
BATCH_BRANCH = re.compile(r"[A-Za-z0-9_.-]+/(?:batch|retro)-\d{4}-\d\d-\d\d-([a-z0-9-]+)")  # a lead's batch
DECISION = re.compile(r"D\d{1,6}")
BODY_MAX = 4096  # bytes of a POST's body
WORDS_MAX = 500  # characters of an answer typed on the page
STATE_ORDER = {"stuck": 0, "working": 1, "waiting": 2, "idle": 3, "done": 4}


def port_of(config: dict, given: int | None = None) -> int:
    """The port: --port, else [dashboard] port, else PORT."""
    value = given if given is not None else (config.get("dashboard") or {}).get("port", PORT)
    if not isinstance(value, int) or isinstance(value, bool) or not 1024 <= value <= 65535:
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [dashboard] port is a whole number from 1024 to 65535, not "
                              f"{value!r}")
    return value


def midnight(now: float) -> float:
    """00:00 today on this computer's clock."""
    return datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def merged_today(config: dict, now: float) -> list[dict]:
    """The pull requests merged since 00:00 here into a branch `[safety] merge_into` names, else into any branch, in
    one GitHub call: {number, title, base, head, at}."""
    since = midnight(now)
    day = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d")
    out = wait.gh("pr", "list", "--repo", config["project"]["repo"], "--state", "merged", "--search",
                  f"merged:>={day}", "--json", "number,title,baseRefName,headRefName,mergedAt", "--limit",
                  str(MERGED_MAX))
    names = [str(b) for b in (config.get("safety") or {}).get("merge_into") or [] if not re.search(r"[*?\[]", str(b))]
    found = []
    for item in json.loads(out or "[]"):
        try:
            at = datetime.fromisoformat(str(item["mergedAt"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        if at >= since and (not names or item.get("baseRefName") in names):
            found.append({"number": item.get("number"), "title": str(item.get("title") or ""),
                          "base": str(item.get("baseRefName") or ""), "head": str(item.get("headRefName") or ""),
                          "at": at})
    return sorted(found, key=lambda pr: -pr["at"])


def plans(config: dict) -> list[dict]:
    """Every plan on this computer (boot.plan_path), the orchestrator's and each lead's."""
    from colony import boot

    found = []
    for path in sorted(boot.plan_path(config, "x").parent.glob("plan-*.json")):
        held = wait.read_json(path, None)
        if isinstance(held, dict) and isinstance(held.get("groups"), list):
            found.append(held)
    return found


def branch() -> str:
    """The branch checked out where the dashboard runs, or "" outside a repo."""
    try:
        out = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


# What the page shows


@dataclass
class Choice:
    """One button: its words, what pressing it posts to /act, and whether it is the default."""

    label: str
    act: dict
    default: bool = False


@dataclass
class Need:
    """One thing that waits on the person, as a card with its buttons."""

    kind: str  # STUCK, QUESTION, MERGE, WALK, APPROVE or DRAFT
    ref: str  # a decision's id, a group's name, or a session's name
    title: str
    at: float = 0.0  # when it began to wait
    who: str = ""
    link: str = ""
    link_text: str = ""
    choices: list[Choice] = field(default_factory=list)
    note: str = ""  # what to do where no button can act
    stuck: bool = False


@dataclass
class Ring:
    """An account's ring: its week's use, how it reads (ok, warn, full, stale or none), and its windows in words."""

    name: str
    percent: float | None
    level: str
    tip: str = ""


@dataclass
class Row:
    """One live helper inside its lead's tile."""

    name: str
    state: str  # a SHORT word
    card: int | None = None
    title: str = ""
    predicted: float | None = None  # its card's prediction, minutes
    taken: float | None = None  # its card's minutes so far
    focus: bool = False  # its terminal can be brought up from here
    agents: int = 0


@dataclass
class Tile:
    """A lead on one computer: its state, its cards, and its live helpers there."""

    lead: str
    label: str
    state: str  # a SHORT word, or away (the lead runs on another computer), or unseen
    words: str = ""
    done: int = 0
    flight: int = 0
    todo: int = 0
    rows: list[Row] = field(default_factory=list)
    focus: bool = False


@dataclass
class Machine:
    """A computer: its room, and the leads and helpers on it."""

    name: str
    sub: str = ""
    load: float | None = None  # percent of its cores
    busy: bool = False
    used: int = 0
    cap: int = 0
    tiles: list[Tile] = field(default_factory=list)


@dataclass
class Lane:
    """One lead's row on today's timeline: bars as (start, end, kind), kind work, done or stop, and merge ticks."""

    lead: str
    label: str
    bars: list[tuple[float, float, str]] = field(default_factory=list)
    ticks: list[tuple[float, str]] = field(default_factory=list)


@dataclass
class Group:
    """A plan group as a stacked bar."""

    name: str
    state: str  # running, draft, queued, planned or done
    done: int = 0
    flight: int = 0
    todo: int = 0


@dataclass
class Merge:
    number: int
    title: str
    at: float
    link: str = ""


@dataclass
class Decided:
    ref: str
    words: str
    question: str
    at: float


@dataclass
class View:
    """What the page shows, gathered once per build."""

    project: str
    repo: str
    now: float
    branch: str = ""
    version: str = __version__
    rings: list[Ring] = field(default_factory=list)
    needs: list[Need] = field(default_factory=list)
    machines: list[Machine] = field(default_factory=list)
    pills: list[tuple[str, str]] = field(default_factory=list)  # (words, the lead's full name)
    gone: list[str] = field(default_factory=list)
    lanes: list[Lane] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    merges: list[Merge] = field(default_factory=list)
    decided: list[Decided] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    token: str = ""


def issue_url(repo: str, number) -> str:
    return f"https://github.com/{repo}/issues/{number}" if repo and number else ""


def card_of(member, cards: dict) -> tuple[int | None, str]:
    """The card a member works on, from its why or its on, with the board's title when the board holds it."""
    found = CARD.search(f"{member.why} {member.on}")
    if not found:
        return None, ""
    number = int(found[1])
    return number, cards[number].title if number in cards else ""


def live_agents(member, now: float) -> int:
    """The helper agents a session runs now: unfinished, and moved within watch.AGENT_FRESH."""
    from colony import watch

    return len([a for a in member.agents if isinstance(a, dict)
                and now - float(a.get("last") or a.get("started") or 0) < watch.AGENT_FRESH])


def focusable(member, now: float) -> bool:
    """Whether a session's terminal can be brought up from here: its fresh pulse on this computer saved its cmux
    ids."""
    from colony import watch

    return bool(member and member.cmux and member.pulse and now - member.pulse < watch.PULSE_FRESH)


def label_of(lead: str, group: dict | None, people: set[str]) -> str:
    """A lead's short name: its plan group's, else its name without its person and without -lead."""
    if group and group.get("name"):
        return str(group["name"])
    name = lead.removesuffix("-lead")
    person, _, rest = name.partition("-")
    return rest if rest and person in people else name


def ledger(config: dict) -> list[dict]:
    from colony import decisions

    try:
        return decisions.read_ledger(config)["items"]
    except (OSError, ValueError, KeyError):
        return []


def choices_of(item: dict) -> list[Choice]:
    """A pending decision's buttons: its options with the default solid, else yes and the default for a question
    that needs a yes, else the default alone; and "Other…" for the person's own words."""
    from colony import decisions

    default = " ".join(str(item.get("default") or "").split())
    options = [" ".join(str(o).split()) for o in item.get("options") or [] if str(o).strip()]
    if not options:
        needs_yes = item.get("kind") in ("stop", "gate") and not decisions.reads_yes(default)
        options = (["yes"] if needs_yes else []) + ([default] if default else [])
    elif default and default.lower() not in (o.lower() for o in options):
        options = [default, *options]
    ref = str(item.get("id") or "")
    found = [Choice(o, {"do": "answer", "id": ref, "words": o}, o.lower() == default.lower()) for o in options[:6]]
    return found + [Choice("Other…", {"do": "answer", "id": ref, "words": ""})]


def needs(config: dict, team: dict, held_plans: list[dict], cards: dict, s, now: float) -> list[Need]:
    """What waits on the person: each session stuck on a prompt first, then each pending decision and each drafted
    group not approved, oldest first."""
    from colony import decisions, presence, watch

    repo, here = config["project"]["repo"], presence.computer()
    found = []
    for member in team.values():
        if member.kind not in ("lead", "helper") or watch.standing(member, s, now, team)[0] != "prompt":
            continue
        number, title = card_of(member, cards)
        where = member.computer if member.computer and member.computer != here else ""
        need = Need("STUCK", member.name, f"{member.name} waits on a {member.waiting or 'permission'} prompt",
                    member.waiting_since, f"for {member.lead}" if member.lead else "", issue_url(repo, number),
                    f"#{number} {title}".strip() if number else "", stuck=True)
        if focusable(member, now):
            need.choices = [Choice("Bring up its window", {"do": "focus", "name": member.name}, True)]
        else:
            need.note = f"Answer it in its window on {where or here}"
        found.append(need)
    for item in ledger(config):
        if item.get("status") != decisions.PENDING:
            continue
        question = str(item.get("question") or "")
        kind = ("APPROVE" if item.get("kind") == "gate" else "MERGE" if re.search(r"\bmerg", question, re.I)
                else "WALK" if re.search(r"\bwalk", question, re.I) else "QUESTION")
        issue = item.get("issue") if isinstance(item.get("issue"), int) else None
        found.append(Need(kind, str(item.get("id") or ""), question, float(item.get("at") or 0),
                          f"asked by {item.get('lead') or 'a lead'}", issue_url(repo, issue),
                          f"#{issue}" if issue else "", choices_of(item)))
    for held in held_plans:
        owner = str(held.get("lead") or "")
        for g in held["groups"]:
            if g.get("draft") and not g.get("approved") and not g.get("done_at"):
                found.append(Need("DRAFT", str(g["name"]), f"The {g['name']} group's draft waits for your yes",
                                  float(g.get("created") or held.get("created") or now),  # no time: newest
                                  f"in {owner}'s plan" if owner else "",
                                  choices=[Choice("Approve", {"do": "approve", "plan": owner, "group": g["name"]},
                                                  True)]))
    return sorted(found, key=lambda need: (not need.stuck, need.at))


def decided(config: dict, now: float) -> list[Decided]:
    """The decisions answered, decided alone or taken on their default in the last DECIDED_HOURS, newest first."""
    from colony import decisions

    items = []
    for item in ledger(config):
        if item.get("status") not in (decisions.ANSWERED, decisions.DECIDED, decisions.TOOK_DEFAULT):
            continue
        answer = item.get("answer") if isinstance(item.get("answer"), dict) else {}
        at = float(answer.get("at") or item.get("at") or 0)
        if now - at <= DECIDED_HOURS * 3600:
            items.append(Decided(str(item.get("id") or ""), str(answer.get("words") or item.get("default") or ""),
                                 str(item.get("question") or ""), at))
    return sorted(items, key=lambda d: -d.at)


def rings(config: dict, now: float) -> list[Ring]:
    """A ring per account on this computer: its week's use (its 5h when it has no week), red when a window is past
    [pool] out_at, amber past WARN_AT, grey when its reading is stale or missing."""
    from colony import capacity, forecast

    pool, found = capacity.policy(config), []
    for name in forecast.on_this_computer(config):
        windows = capacity.windows(config, name)
        if not windows:
            found.append(Ring(name, None, "none", f"{name}: no usage reading"))
            continue
        week, five = windows.get("seven_day"), windows.get("five_hour")
        percent = (week or five)[0] if (week or five) else None
        tip = "; ".join(f"{short} {windows[w][0]:g}%" + (f", resets {clock(windows[w][1].timestamp(), now)}"
                                                         if windows[w][1] else "")
                        for w, short in cli.WINDOWS.items() if w in windows)
        if capacity.stale(config, name, pool, now) is not None:
            level = "stale"
        elif any(used >= pool.out_at for used, _ in windows.values()):
            level = "full"
        else:
            level = "warn" if percent is not None and percent >= WARN_AT else "ok"
        found.append(Ring(name, percent, level, f"{name}: {tip}"))
    return found


def floor(config: dict, team: dict, cards: dict, held_plans: list[dict], s, now: float, statuses: list = ()) -> tuple[
        list[Machine], list[tuple[str, str]], list[str]]:
    """The computers with a tile per lead on each, the grey pills of leads with nothing live, and the gone helpers.

    A tile sits on the computer of its lead or of its live helpers there, and holds the helpers on that computer. Its
    lead shows its own state only where it runs and is live: elsewhere it reads `away`, and gone it is grey."""
    from colony import capacity, host, presence, watch

    here = presence.computer()
    people = {str(st.person).lower() for st in statuses if getattr(st, "person", "")}
    account = {st.name: st.account for st in statuses if getattr(st, "kind", "") in ("lead", "helper")}
    word = {name: watch.standing(m, s, now, team)[0] for name, m in team.items()}
    group_of = groups_by_lead(held_plans)

    def where(m) -> str:
        return m.computer or (here if m.pulse else "") or here

    tiles: dict[tuple[str, str], list[Row]] = {}
    gone = []
    for m in sorted(team.values(), key=lambda m: m.name):
        if m.kind != "helper" or m.name == m.lead:
            continue
        if word[m.name] == "gone":
            gone.append(f"{m.name} · {m.lead or 'no lead'} · last seen {watch.minutes(now - m.seen)} ago")
            continue
        number, title = card_of(m, cards)
        card = cards.get(number) if number else None
        tiles.setdefault((where(m), m.lead), []).append(Row(
            m.name, SHORT.get(word[m.name], word[m.name]), number, title, card.predicted if card else None,
            card.taken(now) if card else None, focusable(m, now), live_agents(m, now)))
    for m in team.values():
        if m.kind == "lead" and word[m.name] != "gone":
            tiles.setdefault((where(m), m.name), [])
    by_computer: dict[str, list[Tile]] = {}
    for (computer, lead), rows in sorted(tiles.items()):
        member = team.get(lead)
        live = bool(member) and word.get(lead) != "gone"
        if live and where(member) == computer:
            state = SHORT.get(word[lead], word[lead])
        else:
            state = "away" if live else ("gone" if member else "unseen")
        mine = [c for c in cards.values() if lead and c.lead == lead]
        done, flight = len([c for c in mine if c.status == "Done"]), len([c for c in mine if c.status in FLIGHT])
        todo = len([c for c in mine if c.status == "To do"])
        group = group_of.get(lead)
        words = [account.get(lead, "") if state not in ("away", "gone", "unseen") else ""]
        words.append({"stuck": "stuck on a prompt", "away": f"lead on {where(member) if member else ''}",
                      "gone": "lead gone", "unseen": "lead not seen"}.get(state, state))
        if state == "waiting" and member and member.why and len(member.why) <= 32:
            words[-1] = f"waiting on {member.why}"
        if group and group.get("done_at"):
            words.append("group done")
        elif flight + todo:
            words.append(f"{flight + todo} left")
        began = float((group or {}).get("started") or 0) or (member.started if member else 0)
        if began and state not in ("away", "gone", "unseen"):
            words.append(watch.minutes(now - began))
        if member and state not in ("away", "gone", "unseen") and (agents := live_agents(member, now)):
            words.append(f"{agents} agent{'s' if agents != 1 else ''}")
        rows.sort(key=lambda r: (STATE_ORDER.get(r.state, 9), r.name))
        by_computer.setdefault(computer, []).append(Tile(
            lead or "no lead", label_of(lead, group, people) if lead else "no lead", state,
            " · ".join(w for w in words if w), done, flight, todo, rows,
            focusable(member, now) and state not in ("away", "gone", "unseen")))
    machines = []
    helpers = sorted(m.name for m in team.values() if m.kind == "helper" and m.pulse
                     and now - m.pulse < watch.PULSE_FRESH)
    room = capacity.limits(config, running=len(helpers))
    mine_room = {"os": host.system(), "cores": room["cores"], "load": room["load"],
                 "free_memory_gb": room["free_memory_gb"], "max_helpers": room["helpers"], "busy": room["busy"],
                 "helpers": helpers}
    rooms = [(here, mine_room)] + [(st.computer, st.host) for st in presence.hosts(presence.live(list(statuses), now))
                                   if st.computer and st.computer != here and st.host]
    named = set()
    for name, held in rooms:
        if name in named:
            continue
        named.add(name)
        cores, load = int(held.get("cores") or 0), held.get("load")
        memory = held.get("free_memory_gb")
        sub = " · ".join(part for part in (held.get("os") or "", "" if memory is None else f"{memory:.0f} GB free")
                         if part)
        machines.append(Machine(name, sub, None if load is None or not cores else min(100.0, load / cores * 100),
                                bool(held.get("busy")), len(held.get("helpers") or []),
                                int(held.get("max_helpers") or 0), by_computer.pop(name, [])))
    machines += [Machine(name, tiles=found) for name, found in sorted(by_computer.items())]
    shown = {tile.lead for machine in machines for tile in machine.tiles}
    pills = []
    for lead, group in group_of.items():
        if lead in shown or group.get("done_at") or not group.get("started"):
            continue
        left = len([c for c in cards.values() if c.lead == lead and c.status in (*FLIGHT, "To do")])
        if cards and not left:
            continue  # nothing left on the board and nobody live: nothing for the person to see
        pills.append((f"{label_of(lead, group, people)} · {left} left" if cards else
                      f"{label_of(lead, group, people)} · {'lead gone' if lead in team else 'not seen'}", lead))
    for m in sorted(team.values(), key=lambda m: m.name):
        if m.kind == "lead" and m.name not in shown and m.name not in group_of:
            left = len([c for c in cards.values() if c.lead == m.name and c.status in (*FLIGHT, "To do")])
            if left:
                pills.append((f"{label_of(m.name, None, people)} · {left} left", m.name))
    return machines, pills, gone


def groups_by_lead(held_plans: list[dict]) -> dict[str, dict]:
    """Each plan group by its lead, the orchestrator's groups first, so a lead's own plan names its group last."""
    found: dict[str, dict] = {}
    for held in held_plans:
        for g in held["groups"]:
            lead = str(g.get("lead") or "").lower()
            if lead and (lead not in found or g.get("started") and not g.get("done_at")):
                found[lead] = g
    return found


def merge_lead(head: str, cards: dict, held_plans: list[dict]) -> str:
    """Whose merge a pull request is, from its branch: a helper's <helper>/<card> by its card's lead on the board, a
    batch or retro branch by the plan group it names; "" when the branch says neither."""
    if (found := HELPER_BRANCH.fullmatch(head)) and int(found[1]) in cards:
        return cards[int(found[1])].lead
    if found := BATCH_BRANCH.fullmatch(head):
        named = found[1]
        best = ""
        for held in held_plans:
            for g in held["groups"]:
                name = str(g.get("name") or "")
                if name and (named == name or named.startswith(f"{name}-")) and len(name) > len(best):
                    best, lead = name, str(g.get("lead") or held.get("lead") or "").lower()
        return lead if best else ""
    return ""


def lanes(team: dict, cards: dict, held_plans: list[dict], merged: list[dict], s, now: float,
          people: set[str] = frozenset()) -> list[Lane]:
    """Today's lanes: a lead's bar from its group's or its session's start, clipped to 00:00, to now while it is
    live, else to its group's end or its last sign; and a tick for each of its merges today. A lead with neither a
    bar nor a tick today has no lane."""
    from colony import watch

    start_of_day = midnight(now)
    group_of = groups_by_lead(held_plans)
    ticks: dict[str, list[tuple[float, str]]] = {}
    for pr in merged:
        lead = merge_lead(str(pr.get("head") or ""), cards, held_plans)
        if lead and pr["at"] >= start_of_day:
            ticks.setdefault(lead, []).append((pr["at"], f"#{pr['number']} {pr['title']}"))
    leads = set(group_of) | set(ticks) | {name for name, m in team.items() if m.kind == "lead"}
    found = []
    for lead in leads:
        member, group = team.get(lead), group_of.get(lead)
        starts = [t for t in (float((group or {}).get("started") or 0), member.started if member else 0) if t]
        start = min(starts) if starts else 0
        live = member is not None and watch.standing(member, s, now, team)[0] != "gone"
        if live:
            end, kind = now, "work"
        elif group and group.get("done_at"):
            end, kind = float(group["done_at"]), "done"
        else:
            end, kind = (member.seen if member else 0), "stop"
        bars = [(max(start, start_of_day), min(end, now), kind)] if start and end > start_of_day else []
        if bars or ticks.get(lead):
            found.append(Lane(lead, label_of(lead, group, people), bars, sorted(ticks.get(lead, []))))
    found.sort(key=lambda lane: (lane.bars[0][0] if lane.bars else lane.ticks[0][0], lane.label))
    return found[:LANES_MAX]


def plan_groups(held_plans: list[dict], cards: dict) -> list[Group]:
    """Every plan group as a stacked bar of its lead's cards: running first, then drafts, queued, planned, and done
    last. A closed group shows done, whatever the board still holds."""
    found = []
    for held in held_plans:
        for g in held["groups"]:
            state = ("done" if g.get("done_at") else "running" if g.get("started") else
                     "draft" if g.get("draft") and not g.get("approved") else "queued" if g.get("queued")
                     else "planned")
            lead = str(g.get("lead") or "").lower()
            mine = [c for c in cards.values() if lead and c.lead == lead]
            found.append(Group(str(g.get("name") or ""), state, len([c for c in mine if c.status == "Done"]),
                               len([c for c in mine if c.status in FLIGHT]),
                               len([c for c in mine if c.status == "To do"])))
    order = ("running", "draft", "queued", "planned", "done")
    return sorted(found, key=lambda g: order.index(g.state))


def clock(at: float, now: float | None = None) -> str:
    """A time of day on this computer's clock, such as 14:05, with its weekday on another day than `now`."""
    day = "" if now is None or midnight(now) <= at < midnight(now) + 86400 else \
        datetime.fromtimestamp(at).strftime("%a ")
    return day + datetime.fromtimestamp(at).strftime("%H:%M")


# Acting from the page


def focus_commands(ids: dict) -> list[list[str]]:
    """The cmux commands that bring a session's terminal to the front: its workspace, then its panel."""
    cmux = cli.cmux_command() or "cmux"
    return [[cmux, "select-workspace", "--workspace", ids["workspace"]],
            [cmux, "focus-panel", "--panel", ids["surface"], "--workspace", ids["workspace"]]]


def focus(ids: dict) -> None:
    """Bring a session's terminal to the front (focus_commands), and on macOS the cmux app with it."""
    if cli.cmux_command() is None:
        raise cli.ColonyError("cmux is not on this computer, so its window can't be brought up from here")
    for argv in focus_commands(ids):
        try:
            run = subprocess.run(argv, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            raise cli.ColonyError(f"cmux did not answer {argv[1]}") from None
        if run.returncode != 0:
            raise cli.ColonyError(f"cmux could not bring it up: {argv[1]} ended with {run.returncode}; start the "
                                  f"dashboard from a cmux terminal")
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["open", "-a", "cmux"], capture_output=True, timeout=10)


class Reader:
    """Builds the page at most every REFRESH seconds, and only when asked, so an idle dashboard reads nothing. Each
    build reads at most one GitHub source, the stalest, and only when GITHUB_EVERY passed since the last. It keeps the
    token a POST must carry, minted when it starts."""

    def __init__(self, config: dict, clock=time.time) -> None:
        from colony import capacity

        os.environ[cli.NO_REFRESH_ENV] = "1"  # this process fetches no usage reading: it shows the saved ones
        capacity.HELD_ONLY = True
        self.config, self.clock = config, clock
        self.statuses: list = []
        self.cards: list = []
        self.merged: list[dict] = []
        self.team: dict = {}
        self.read_at = {name: 0.0 for name in SOURCES}
        self.failed: dict[str, float] = {}  # the sources whose last reading failed, and when
        self.github_at = float("-inf")
        self.page, self.page_at = "", float("-inf")
        self.branch = branch()
        self.token = secrets.token_urlsafe(32)

    def github(self, now: float) -> None:
        if now - self.github_at < GITHUB_EVERY:
            return
        from colony import progress, watch

        self.github_at = now
        source = min(SOURCES, key=lambda name: self.read_at[name])
        self.read_at[source] = now
        try:
            if source == "statuses":
                statuses, note = watch.statuses_now(self.config, now)
                if note:
                    raise cli.ColonyError(note)
                self.statuses = statuses
            elif source == "cards":
                cards, note = progress.cards_or_note(self.config)
                if note:
                    raise cli.ColonyError(note)
                self.cards = cards
            else:
                self.merged = merged_today(self.config, now)
            self.failed.pop(source, None)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            self.failed[source] = now  # why stays off the page: an error's text can hold a command's output

    def view(self, now: float) -> View:
        from colony import watch

        self.github(now)
        s = watch.settings(self.config)
        team, _ = watch.team_now(self.config, now, (self.statuses, ""))
        self.team = team
        held_plans = plans(self.config)
        cards = {card.number: card for card in self.cards}
        repo = self.config["project"]["repo"]
        notes = [f"GitHub's {SOURCES[name]} were not read at {clock(at)}, so the page shows the last good reading"
                 for name, at in sorted(self.failed.items())]
        notes += [f"GitHub's {words} are read within {len(SOURCES)} minutes" for name, words in SOURCES.items()
                  if not self.read_at[name]]
        people = {str(st.person).lower() for st in self.statuses if getattr(st, "person", "")}
        machines, pills, gone = floor(self.config, team, cards, held_plans, s, now, self.statuses)
        return View(self.config["project"]["name"], repo, now, self.branch, __version__, rings(self.config, now),
                    needs(self.config, team, held_plans, cards, s, now), machines, pills, gone,
                    lanes(team, cards, held_plans, self.merged, s, now, people), plan_groups(held_plans, cards),
                    [Merge(int(pr["number"]), pr["title"], pr["at"],
                           f"https://github.com/{repo}/pull/{pr['number']}" if repo else "")
                     for pr in self.merged if isinstance(pr.get("number"), int)],
                    decided(self.config, now), notes, self.token)

    def html(self) -> str:
        now = self.clock()
        if now - self.page_at >= REFRESH:
            self.page, self.page_at = render(self.view(now)), now
        return self.page

    def act(self, data: dict) -> str:
        """Do what a button asks: answer a decision (decisions.answer, as `colony answer` does), approve a draft
        (boot.plan_approve, as `colony plan approve` does), or bring a terminal up (focus). It returns what it did, in
        words, and raises cli.ColonyError when it can't."""
        from colony import boot, decisions

        do = data.get("do")
        if do == "answer":
            ref, words = str(data.get("id") or "").upper(), " ".join(str(data.get("words") or "").split())
            if not DECISION.fullmatch(ref) or not words or len(words) > WORDS_MAX:
                raise cli.ColonyError(f"an answer names a decision and up to {WORDS_MAX} characters of words")
            item = decisions.answer(self.config, ref, words=words, how="on the dashboard")
            said = f"{item['id']} answered: {words}"
        elif do == "approve":
            owner, group = str(data.get("plan") or "").lower(), str(data.get("group") or "").lower()
            if not cli.SESSION_NAME.fullmatch(owner) or not cli.SESSION_NAME.fullmatch(group):
                raise cli.ColonyError("an approval names a plan's lead and its group")
            if boot.read_plan(self.config, owner) is None:
                raise cli.ColonyError(f"{owner} has no plan on this computer")
            with contextlib.redirect_stdout(io.StringIO()):
                boot.plan_approve(self.config, argparse.Namespace(name=group, words="yes"), owner)
            said = f"{group}'s draft approved"
        elif do == "focus":
            name = str(data.get("name") or "").lower()
            member = self.team.get(name)
            if not focusable(member, self.clock()):
                raise cli.ColonyError(f"no cmux window is known for {name} on this computer")
            focus(member.cmux)
            said = f"{name}'s window is in front"
        else:
            raise cli.ColonyError("the dashboard does nothing of that kind")
        self.page_at = float("-inf")  # the next look builds the page again
        return said


# The page


LOGO_SHAPES = [  # Puffin's logo, from puffin-calendar's packages/glass/src/brand/puffin-logo.ts: (colour, path or circle)
    ("#070201", "M151.93 26.07L224.36 98.5A5 5 0 0 1 224.36 105.57L196.43 133.5A62.93 62.93 0 0 1 151.93 151.93A89 89 0 "
                "1 1 151.93 26.07Z"),
    ("#eadad3", "M144 89V42.04A13 13 0 0 0 139.67 32.35A76 76 0 0 0 13 89A76 55 0 0 0 103.51 142.99Z"),
    ("#070201", "M13 60H89v8H13Z"),
    ("#ff8300", "M144.23 102.03H160V45.45L152 37.45V91.67Z"),
    ("#bb061e", "M138.23 110.03H152V143.93A54.93 54.93 0 0 1 151.93 143.93H144L124.03 128.96Z"),
    ("#dd4115", "M160 102.03H216.58L160 45.45ZM152 110.03H208.59L190.78 127.84A54.93 54.93 0 0 1 152 143.93ZM47 60L70.26 "
                "44.63A34 34 0 0 1 89 39A21 21 0 1 1 68 60Z"),
    ("#070201", (89, 60, 13)),
    ("#eadad3", (86, 56, 5)),
]
MONO_LOGO = ("M151.93 26.07L224.36 98.5A5 5 0 0 1 224.36 105.57L196.43 133.5A62.93 62.93 0 0 1 151.93 151.93A89 89 0 1 1 "
             "151.93 26.07ZM144 89V42.04A13 13 0 0 0 139.67 32.35A76 76 0 0 0 13 89A76 55 0 0 0 103.51 142.99ZM144.23 "
             "102.03H216.58L152 37.45V91.67ZM138.23 110.03H208.59L190.78 127.84A54.93 54.93 0 0 1 151.93 143.93H144L124."
             "03 128.96ZM47 60L70.26 44.63A34 34 0 0 1 89 39A21 21 0 1 1 68 60ZM76 60A13 13 0 1 0 102 60A13 13 0 1 0 76 "
             "60Z")


def logo() -> str:
    shapes = []
    for i, (fill, shape) in enumerate(LOGO_SHAPES):
        if isinstance(shape, tuple):
            shapes.append(f'<circle fill="{fill}" cx="{shape[0]}" cy="{shape[1]}" r="{shape[2]}"/>')
        else:
            head = ' class="head"' if i == 0 else ""
            shapes.append(f'<path{head} fill="{fill}" d="{shape}"/>')
    return f'<svg viewBox="-3 -3 232 184" aria-hidden="true">{"".join(shapes)}</svg>'


STYLE = """
:root{color-scheme:dark;
--bg:oklch(0.16 0.015 50);--panel:oklch(0.2 0.015 50);--panel2:oklch(0.225 0.015 50);--sunk:oklch(0.18 0.015 50);
--line:oklch(0.3 0.015 50);--text:oklch(0.94 0.008 60);--dim:oklch(0.68 0.015 60);--faint:oklch(0.55 0.015 60);
--done:oklch(0.78 0.14 150);--work:oklch(0.65 0.18 45);--wait:oklch(0.83 0.1 80);--danger:oklch(0.72 0.17 25);
--grey:oklch(0.42 0.015 50);--wash:oklch(0.3 0.035 80);--wash-line:oklch(0.45 0.06 80);--tick:oklch(0.97 0.005 60);
--outline:5;--mesh:radial-gradient(ellipse 60% 50% at 8% 18%,rgba(180,90,60,.08) 0%,transparent 70%),
radial-gradient(ellipse 55% 45% at 92% 88%,rgba(150,70,50,.06) 0%,transparent 70%)}
@media (prefers-color-scheme:light){:root{color-scheme:light;
--bg:oklch(0.96 0.01 60);--panel:oklch(0.98 0.005 60);--panel2:oklch(0.99 0.005 60);--sunk:oklch(0.93 0.01 60);
--line:oklch(0.9 0.01 60);--text:oklch(0.15 0.02 45);--dim:oklch(0.45 0.02 45);--faint:oklch(0.58 0.02 45);
--done:oklch(0.48 0.13 150);--work:oklch(0.6 0.18 45);--wait:oklch(0.43 0.081 80);--danger:oklch(0.5 0.19 27);
--grey:oklch(0.8 0.01 60);--wash:oklch(0.93 0.035 80);--wash-line:oklch(0.8 0.06 80);--tick:oklch(0.15 0.02 45);
--outline:1;--mesh:radial-gradient(ellipse 70% 60% at 12% 28%,rgba(245,195,175,.35) 0%,transparent 70%),
radial-gradient(ellipse 60% 50% at 88% 72%,rgba(235,180,170,.22) 0%,transparent 65%)}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--mesh),var(--bg);background-attachment:fixed;color:var(--text);
font:14px/1.4 "Inter Variable",Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:inherit;text-decoration:none}
a:hover{text-decoration:underline;text-underline-offset:2px}
main{max-width:1360px;margin:0 auto;padding:20px 24px 28px}
header{display:flex;align-items:center;gap:10px 14px;flex-wrap:wrap;margin-bottom:18px}
.logo{display:flex;align-items:center;gap:9px;font:600 20px/1 "Fraunces Variable",Fraunces,Georgia,serif}
.logo svg{width:34px;height:auto}
.logo .head{stroke:#eadad3;stroke-width:var(--outline)}
.chip{font-size:12px;color:var(--dim);background:var(--panel);border:1px solid var(--line);padding:3px 9px;
border-radius:99px;white-space:nowrap}
.live b{font-weight:500;color:var(--done)}
.off .live b{color:var(--danger)}
.off .live b::after{content:" offline, last read"}
.spacer{flex:1}
.gauges{display:flex;gap:8px 14px;flex-wrap:wrap}
.gauge{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--dim)}
.gauge b{color:var(--text);font-weight:600}
.ring{--p:0;--c:var(--done);width:24px;height:24px;border-radius:50%;flex:none;display:grid;place-items:center;
background:conic-gradient(var(--c) calc(var(--p)*1%),var(--line) 0)}
.ring::after{content:"";width:16px;height:16px;border-radius:50%;background:var(--bg)}
.ring.warn{--c:var(--wait)}.ring.full{--c:var(--danger)}.ring.stale,.ring.none{--c:var(--grey)}
.notes{color:var(--faint);font-size:12px;margin:-8px 0 14px}
h2{font-size:12px;letter-spacing:.08em;color:var(--dim);font-weight:700;margin:0 0 10px;text-transform:uppercase}
h2 .n{color:var(--faint);font-weight:600}
.needs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(420px,100%),1fr));gap:12px;margin-bottom:24px;align-items:start}
.need{background:var(--wash);border:1px solid var(--wash-line);border-radius:14px;padding:14px 16px;min-width:0}
.need .k{font-size:11px;letter-spacing:.08em;color:var(--wait);font-weight:700;text-transform:uppercase}
.need .k::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:currentColor;
margin-right:6px;vertical-align:1px}
.need.stuck .k{color:var(--danger)}
.need h3{margin:4px 0 4px;font-size:15px;font-weight:600;line-height:1.35}
.need .who{font-size:12px;color:var(--dim);margin-bottom:10px}
.need .who a{text-decoration:underline;text-decoration-color:var(--wash-line);text-underline-offset:2px}
.calm{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 16px;color:var(--dim);
margin-bottom:24px}
.opts{display:flex;gap:8px;flex-wrap:wrap}
.opt{font:inherit;font-size:13px;border:1px solid var(--wash-line);background:var(--panel);color:var(--text);
border-radius:99px;padding:7px 13px;cursor:pointer;max-width:100%;text-align:left}
.opt.def{background:var(--text);color:var(--bg);border-color:var(--text);font-weight:600}
.opt.ghost{background:none;color:var(--dim)}
.opt:hover:not(:disabled){filter:brightness(1.12)}
.opt:disabled{opacity:.45;cursor:default}
.opt.busy{opacity:.7}
.opt.sent{opacity:1;background:var(--done);border-color:var(--done);color:var(--bg);font-weight:600}
.floor{display:flex;flex-wrap:wrap;gap:14px;margin-bottom:12px}
.machine{flex:var(--n,1) 1 calc(var(--n,1)*270px);min-width:min(100%,300px);background:var(--panel);
border:1px solid var(--line);border-radius:16px;padding:14px}
.mhead{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap;margin-bottom:12px}
.mhead .name{font-weight:700;font-size:15px}
.mhead .os{font-size:12px;color:var(--faint)}
.mstat{font-size:12px;color:var(--dim);display:flex;align-items:center;gap:6px}
.bar{height:6px;background:var(--line);border-radius:99px;overflow:hidden;width:80px}
.bar>i{display:block;height:100%;background:var(--work)}
.bar.over>i{background:var(--danger)}
.empty{font-size:13px;color:var(--faint)}
.leads{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(250px,100%),1fr));gap:10px}
.lead{background:var(--panel2);border:1px solid var(--line);border-radius:12px;padding:12px;min-width:0;
position:relative;transition:border-color .15s,transform .15s}
.lead.gone{background:none;border-style:dashed}
[data-focus]:not([data-focus=""]){cursor:pointer}
.lead[data-focus]:not([data-focus=""]):hover{border-color:var(--work);transform:translateY(-1px)}
.lead .top{display:flex;gap:12px;align-items:center}
.big{width:50px;height:50px;border-radius:50%;flex:none;display:grid;place-items:center;
background:conic-gradient(var(--done) calc(var(--p)*1%),var(--work) 0 calc(var(--q)*1%),var(--line) 0)}
.big span{width:38px;height:38px;border-radius:50%;background:var(--panel2);display:grid;place-items:center;
font-size:12px;font-weight:700;font-variant-numeric:tabular-nums}
.lead.gone .big span{background:var(--bg)}
.lead .t{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lead .s{font-size:12px;color:var(--dim)}
.lead .who{min-width:0}
.open{position:absolute;top:9px;right:10px;font-size:11px;color:var(--work);opacity:0;transition:opacity .15s}
.lead:hover>.open{opacity:1}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px;flex:none;
background:var(--grey)}
.dot.working{background:var(--work);animation:pulse 2s infinite}
.dot.waiting{background:var(--wait)}.dot.stuck{background:var(--danger)}.dot.done{background:var(--done)}
@keyframes pulse{0%{box-shadow:0 0 0 0 color-mix(in oklch,var(--work) 60%,transparent)}
70%{box-shadow:0 0 0 7px transparent}100%{box-shadow:0 0 0 0 transparent}}
@media (prefers-reduced-motion:reduce){.dot.working{animation:none}}
.helpers{margin-top:10px;display:flex;flex-direction:column;gap:6px}
.h{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:8px;align-items:center;font-size:12px;
background:var(--bg);border-radius:8px;padding:6px 8px}
.h[data-focus]:not([data-focus=""]):hover{outline:1px solid var(--work)}
.h .card{color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.h .card b{color:var(--text);font-weight:600}
.h .m{color:var(--faint);font-variant-numeric:tabular-nums;white-space:nowrap}
.tbar{width:54px;height:5px;background:var(--line);border-radius:99px;overflow:hidden}
.tbar>i{display:block;height:100%;background:var(--done)}
.tbar.over>i{background:var(--work)}
.pills{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 24px}
.pill{font-size:12px;color:var(--faint);border:1px dashed var(--line);border-radius:99px;padding:3px 9px}
details.pill>summary{cursor:pointer;list-style:none}
details.pill>summary::-webkit-details-marker{display:none}
details.pill[open]{border-radius:12px;flex-basis:100%}
details.pill ul{margin:6px 0 2px;padding:0;list-style:none;columns:2 260px}
details.pill li{padding:1px 0}
.box{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:14px 16px;min-width:0}
.tl{margin-bottom:24px}
.lane{display:grid;grid-template-columns:150px minmax(0,1fr);align-items:center;height:26px}
.lane .ln{font-size:12px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding-right:8px}
.track{position:relative;height:10px;background:var(--sunk);border-radius:99px}
.seg{position:absolute;top:0;height:100%;border-radius:99px;min-width:4px;background:var(--work)}
.seg.done{background:var(--done)}.seg.stop{background:var(--grey)}
.tick{position:absolute;top:-3px;width:3px;height:16px;margin-left:-1px;border-radius:2px;background:var(--tick)}
.now{position:absolute;top:-6px;bottom:-6px;width:2px;background:var(--wait)}
.hours{display:grid;grid-template-columns:150px minmax(0,1fr);font-size:11px;color:var(--faint);margin-top:6px}
.hours .axis{position:relative;height:14px}
.hours .axis span{position:absolute;transform:translateX(-50%);white-space:nowrap}
.hours .axis span.first{transform:none}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:11px;color:var(--faint);margin-top:10px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:4px;vertical-align:-1px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:14px}
.grp{display:grid;grid-template-columns:minmax(0,120px) minmax(0,1fr) 54px;gap:10px;align-items:center;font-size:13px;
margin:7px 0}
.grp>span:first-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.grp.done>span:first-child{color:var(--dim)}
.stack{display:flex;height:8px;border-radius:99px;overflow:hidden;background:var(--line)}
.stack i{display:block;height:100%}
.stack .d{background:var(--done)}.stack .f{background:var(--work)}
.grp .n{font-size:12px;color:var(--dim);text-align:right;font-variant-numeric:tabular-nums}
.row{display:flex;gap:10px;align-items:baseline;font-size:13px;padding:6px 0;border-bottom:1px solid var(--line);
min-width:0}
.row:last-child{border-bottom:0}
.row time{font-size:11px;color:var(--faint);flex:none;min-width:40px;font-variant-numeric:tabular-nums}
.row .x{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row b{color:var(--done);font-weight:600;margin-right:4px}
details.more>summary{cursor:pointer;color:var(--faint);font-size:12px;padding:6px 0;list-style:none}
details.more>summary::-webkit-details-marker{display:none}
footer{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin-top:28px;font-size:12px;color:var(--faint)}
footer .mark{display:inline-flex;align-items:center;gap:6px;color:var(--dim);font-weight:600}
footer .mark svg{width:16px;height:auto;fill:currentColor}
.toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);max-width:calc(100% - 32px);
background:var(--panel2);border:1px solid var(--work);padding:9px 14px;border-radius:10px;font-size:13px;
display:none;z-index:2}
.toast.show{display:block}.toast.bad{border-color:var(--danger)}
@media (max-width:700px){main{padding:16px}.lane,.hours{grid-template-columns:92px minmax(0,1fr)}
.grp{grid-template-columns:minmax(0,96px) minmax(0,1fr) 46px}.bar{width:56px}.hours .axis span.alt{display:none}}
"""

SCRIPT = """
(function(){
var token=document.querySelector('meta[name="colony-token"]').content;
function fmt(at,form){var d=new Date(at*1000),o={hour:'2-digit',minute:'2-digit'};
if(form==='zone')o.timeZoneName='short';
if(form!=='hour'&&d.toDateString()!==new Date().toDateString())o.weekday='short';return d.toLocaleString([],o)}
function times(){document.querySelectorAll('time[data-at]').forEach(function(t){
t.textContent=fmt(+t.getAttribute('data-at'),t.getAttribute('data-f'))})}
function swap(text){var fresh=new DOMParser().parseFromString(text,'text/html').querySelector('main');
var old=document.querySelector('main');if(!fresh||!old)return;
var open={};document.querySelectorAll('details[id]').forEach(function(d){open[d.id]=d.open});
old.replaceWith(fresh);
document.querySelectorAll('details[id]').forEach(function(d){if(d.id in open)d.open=open[d.id]});times()}
function refresh(){if(document.hidden)return;
fetch(location.pathname,{cache:'no-store'}).then(function(r){if(!r.ok)throw r.status;return r.text()})
.then(function(t){swap(t);document.body.classList.remove('off')})
.catch(function(){document.body.classList.add('off')})}
function toast(text,bad){var t=document.getElementById('toast');t.textContent=text;
t.className='toast show'+(bad?' bad':'');clearTimeout(toast.t);toast.t=setTimeout(function(){t.className='toast'},3200)}
function post(act){return fetch('/act',{method:'POST',cache:'no-store',
headers:{'Content-Type':'application/json','X-Colony-Token':token},body:JSON.stringify(act)})
.then(function(r){return r.json().catch(function(){return {}}).then(function(j){
if(!r.ok)throw new Error(j.error||('refused, '+r.status));return j})})}
function press(b){var act=JSON.parse(b.getAttribute('data-act'));
if(act.do==='answer'&&!act.words){var w=window.prompt('Your answer to '+act.id+', word for word:');
if(!w||!w.trim())return;act.words=w.trim()}
var box=b.closest('.opts'),all=box?box.querySelectorAll('button'):[b];
all.forEach(function(x){x.disabled=true});b.classList.add('busy');
post(act).then(function(j){b.classList.remove('busy');b.classList.add('sent');b.disabled=true;
b.textContent='\\u2713 '+(b.getAttribute('data-done')||'Done');if(j.said)toast(j.said);setTimeout(refresh,1500)})
.catch(function(e){b.classList.remove('busy');all.forEach(function(x){x.disabled=false});toast(e.message,true)})}
function bring(el){var name=el.getAttribute('data-focus');if(!name)return;
post({do:'focus',name:name}).then(function(j){toast(j.said)}).catch(function(e){toast(e.message,true)})}
document.addEventListener('click',function(ev){var b=ev.target.closest('button[data-act]');
if(b){ev.preventDefault();press(b);return}
if(ev.target.closest('a,summary'))return;var f=ev.target.closest('[data-focus]');if(f)bring(f)});
document.addEventListener('keydown',function(ev){if(ev.key!=='Enter'&&ev.key!==' ')return;
var f=ev.target.closest&&ev.target.closest('[data-focus]');if(f&&f===ev.target){ev.preventDefault();bring(f)}});
times();setInterval(refresh,%d);
document.addEventListener('visibilitychange',function(){if(!document.hidden)refresh()});
})();
""" % (REFRESH * 1000)


def e(text) -> str:
    return html.escape(str(text))


def stamp(at: float, now: float, form: str = "clock") -> str:
    """A time the viewer's browser shows in its own clock: `zone` with its zone, `hour` alone, else with its weekday
    on another day. The text before the script runs: this computer's clock."""
    iso = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = clock(at) if form == "hour" else clock(at, now)
    return f'<time datetime="{iso}" data-at="{int(at)}" data-f="{form}">{e(text)}</time>'


def link(text: str, url: str) -> str:
    return f'<a href="{e(url)}" rel="noreferrer" target="_blank">{e(text)}</a>' if url else e(text)


def ago(at: float, now: float) -> str:
    from colony import watch

    return watch.minutes(now - at) if at else ""


def button(choice: Choice) -> str:
    done = {"answer": "Recorded", "approve": "Approved", "focus": "In front"}.get(choice.act.get("do"), "Done")
    kind = " def" if choice.default else (" ghost" if choice.act.get("do") == "answer" and not choice.act.get("words")
                                          else "")
    return (f'<button class="opt{kind}" type="button" data-act="{e(json.dumps(choice.act))}" data-done="{done}">'
            f"{e(choice.label)}</button>")


def need_html(need: Need, now: float) -> str:
    waited = f" · {ago(need.at, now)} waiting" if need.at and need.at < now - 59 else ""
    head = f'<div class="k">{e(need.kind)} · {e(need.ref)}{e(waited)}</div><h3>{e(need.title)}</h3>'
    who = " · ".join(part for part in (e(need.who), link(need.link_text, need.link) if need.link else
                                       e(need.link_text)) if part)
    body = f'<div class="opts">{"".join(button(c) for c in need.choices)}</div>' if need.choices else ""
    if need.note:
        who = " · ".join(part for part in (who, e(need.note)) if part)
    return (f'<div class="need{" stuck" if need.stuck else ""}">{head}'
            + (f'<div class="who">{who}</div>' if who else "") + f"{body}</div>")


def row_html(row: Row, repo: str) -> str:
    card = (f'<span class="card"><b>{link(f"#{row.card}", issue_url(repo, row.card))}</b> {e(row.title)}</span>'
            if row.card else f'<span class="card">{"no card" if row.state != "stuck" else "stuck on a prompt"}</span>')
    if row.predicted and row.taken is not None:
        over = row.taken > row.predicted
        width = min(100.0, row.taken / row.predicted * 100)
        meter = (f'<span class="tbar{" over" if over else ""}" title="{row.taken:.0f} of {row.predicted:g} min '
                 f'predicted"><i style="width:{width:.0f}%"></i></span>')
    elif row.taken is not None:
        meter = f'<span class="m">{row.taken:.0f} min</span>'
    else:
        meter = f'<span class="m">{row.agents} agent{"s" if row.agents != 1 else ""}</span>' if row.agents else \
            '<span class="m"></span>'
    hint = f' tabindex="0" role="button" title="Bring up {e(row.name)}"' if row.focus else ""
    return (f'<div class="h" data-focus="{e(row.name) if row.focus else ""}"{hint}><span><span class="dot '
            f'{e(row.state)}"></span>{e(row.name)}</span>{card}{meter}</div>')


def tile_html(tile: Tile, repo: str) -> str:
    total = tile.done + tile.flight + tile.todo
    if total:
        p, q = tile.done / total * 100, (tile.done + tile.flight) / total * 100
        center = "&#10003;" if tile.done == total else f"{tile.done}/{total}"
        tip = f"{tile.done} done, {tile.flight} in flight, {tile.todo} left"
    else:
        p = q = 0
        center, tip = "&ndash;", "no cards on the board"
    gone = tile.state in ("gone", "unseen", "away")
    dot = "off" if gone else tile.state
    hint = (f' tabindex="0" role="button" title="Bring up {e(tile.lead)}"' if tile.focus else
            f' title="{e(tile.lead)}"')
    rows = (f'<div class="helpers">{"".join(row_html(r, repo) for r in tile.rows)}</div>' if tile.rows else "")
    return (f'<div class="lead{" gone" if gone else ""}" data-focus="{e(tile.lead) if tile.focus else ""}"{hint}>'
            + ('<span class="open">bring up &#8599;</span>' if tile.focus else "")
            + f'<div class="top"><div class="big" style="--p:{p:.0f};--q:{q:.0f}" title="{e(tip)}"><span>{center}'
            f'</span></div><div class="who"><div class="t"><span class="dot {e(dot)}"></span>{e(tile.label)}</div>'
            f'<div class="s">{e(tile.words)}</div></div></div>{rows}</div>')


def machine_html(machine: Machine, repo: str) -> str:
    stats = []
    if machine.load is not None:
        stats.append(f'<span class="mstat">load <span class="bar{" over" if machine.busy else ""}"><i style="width:'
                     f'{machine.load:.0f}%"></i></span></span>')
    if machine.cap:
        stats.append(f'<span class="mstat">helpers {machine.used}/{machine.cap} <span class="bar'
                     f'{" over" if machine.used > machine.cap else ""}"><i style="width:'
                     f'{min(100.0, machine.used / machine.cap * 100):.0f}%"></i></span></span>')
    body = (f'<div class="leads">{"".join(tile_html(t, repo) for t in machine.tiles)}</div>' if machine.tiles
            else '<div class="empty">Nothing runs here now.</div>')
    return (f'<div class="machine" style="--n:{max(1, min(4, len(machine.tiles)))}"><div class="mhead">'
            f'<span class="name">{e(machine.name)}</span>'
            + (f'<span class="os">{e(machine.sub)}</span>' if machine.sub else "")
            + f'<span class="spacer"></span>{"".join(stats)}</div>{body}</div>')


def timeline_html(view: View) -> str:
    now = view.now
    start = midnight(now)
    end = min(start + 86400, now + max(3600, (now - start) * 0.25))
    span = end - start

    def at(t: float) -> float:
        return max(0.0, min(100.0, (t - start) / span * 100))
    hours = (now - start) / 3600 + 1
    step = next((h for h in (1, 2, 3, 4, 6) if hours / h <= 6), 6)
    labels, mark = [], at(now)
    for h in range(0, 25, step):
        t = start + h * 3600
        if t > end or abs(at(t) - mark) < 7:
            continue
        alt = " alt" if (h // step) % 2 else ""  # hidden on a phone, so the hours don't run together
        labels.append(f'<span class="{"first" if h == 0 else ""}{alt}" style="left:{at(t):.1f}%">{stamp(t, now, "hour")}'
                      "</span>")
    labels.append(f'<span style="left:{mark:.1f}%">now</span>')
    rows = []
    for lane in view.lanes:
        bars = "".join(f'<div class="seg {kind}" style="left:{at(a):.2f}%;width:{max(0.0, at(b) - at(a)):.2f}%" '
                       f'title="{e(lane.label)}: {e(clock(a))} to {"now" if kind == "work" else e(clock(b))}"></div>'
                       for a, b, kind in lane.bars)
        ticks = "".join(f'<div class="tick" style="left:{at(t):.2f}%" title="{e(clock(t))} merged {e(what)}"></div>'
                        for t, what in lane.ticks)
        rows.append(f'<div class="lane"><span class="ln" title="{e(lane.lead)}">{e(lane.label)}</span>'
                    f'<div class="track">{bars}{ticks}<div class="now" style="left:{mark:.2f}%"></div></div></div>')
    if not rows:
        rows.append('<div class="empty">No lead has run or merged anything since 00:00.</div>')
    return (f'<section class="box tl" id="today"><h2>Today</h2>{"".join(rows)}'
            f'<div class="hours"><div></div><div class="axis">{"".join(labels)}</div></div>'
            '<div class="legend"><span><i style="background:var(--work)"></i>running</span><span><i style="background:'
            'var(--done)"></i>group done</span><span><i style="background:var(--grey)"></i>stopped</span><span><i '
            'style="background:var(--tick)"></i>merged</span></div></section>')


def plan_html(groups: list[Group]) -> str:
    def row(g: Group) -> str:
        total = g.done + g.flight + g.todo
        if g.state == "done":
            bar, n = '<i class="d" style="width:100%"></i>', "done"
        elif total:
            bar = (f'<i class="d" style="width:{g.done / total * 100:.1f}%"></i>'
                   f'<i class="f" style="width:{g.flight / total * 100:.1f}%"></i>')
            n = f"{g.done}/{total}"
        else:
            bar, n = "", g.state if g.state != "running" else "no cards"
        return (f'<div class="grp {e(g.state)}"><span title="{e(g.name)}">{e(g.name)}</span><div class="stack">{bar}'
                f'</div><span class="n">{e(n)}</span></div>')
    live = [g for g in groups if g.state != "done"]
    done = [g for g in groups if g.state == "done"]
    body = "".join(row(g) for g in live)
    if done:
        body += (f'<details class="more" id="plan-done"><summary>{len(done)} group{"s" if len(done) != 1 else ""} '
                 f'done</summary>{"".join(row(g) for g in done)}</details>')
    if not groups:
        body = '<div class="empty">No plan on this computer.</div>'
    return (f'<section class="box" id="plan"><h2>The plan</h2>{body}<div class="legend"><span><i style="background:'
            'var(--done)"></i>done</span><span><i style="background:var(--work)"></i>in flight</span><span><i '
            'style="background:var(--line)"></i>left</span></div></section>')


def merged_html(merges: list[Merge], now: float) -> str:
    def row(m: Merge) -> str:
        return f'<div class="row">{stamp(m.at, now)}<span class="x">{link(f"#{m.number} {m.title}", m.link)}</span></div>'
    body = "".join(row(m) for m in merges[:MERGES_SHOWN])
    if len(merges) > MERGES_SHOWN:
        body += (f'<details class="more" id="merged-more"><summary>+{len(merges) - MERGES_SHOWN} more</summary>'
                 f'{"".join(row(m) for m in merges[MERGES_SHOWN:])}</details>')
    return (f'<section class="box" id="merged"><h2>Merged today <span class="n">· {len(merges)}</span></h2>'
            f'{body or "<div class=empty>Nothing merged since 00:00.</div>"}</section>')


def decided_html(items: list[Decided], now: float) -> str:
    rows = "".join(f'<div class="row">{stamp(d.at, now)}<span class="x" title="{e(d.question)}"><b>{e(d.ref)}</b>'
                   f"{e(d.words)}</span></div>" for d in items[:DECIDED_SHOWN])
    return (f'<section class="box" id="decided"><h2>You decided <span class="n">· {DECIDED_HOURS} h</span></h2>'
            f'{rows or "<div class=empty>Nothing in the last day.</div>"}</section>')


def ring_words(ring: Ring) -> str:
    """What an account's ring says beside it: full, stale, no reading, or its week's percent."""
    if ring.level in ("full", "none") or ring.percent is None:
        return {"full": "full", "stale": "stale"}.get(ring.level, "no reading")
    return "stale" if ring.level == "stale" else f"{ring.percent:g}%"


def render(view: View) -> str:
    """The page's HTML, every text escaped."""
    now, repo = view.now, view.repo
    where = " · ".join(part for part in (repo.rsplit("/", 1)[-1], view.branch) if part)
    gauges = "".join(
        f'<div class="gauge" title="{e(r.tip)}"><div class="ring {e(r.level)}" style="--p:'
        f'{0 if r.percent is None else min(100.0, r.percent):.0f}"></div><b>{e(r.name)}</b> '
        f'{e(ring_words(r))}</div>'
        for r in view.rings)
    parts = [f'<header><div class="logo">{logo()}Colony</div>'
             + (f'<span class="chip" title="{e(repo)}">{e(where)}</span>' if where else "")
             + f'<span class="chip">v{e(view.version)}</span><span class="chip live"><b>live</b> · '
             f'{stamp(now, now)}</span><span class="spacer"></span>'
             + (f'<div class="gauges" title="Each account\'s use this week">{gauges}</div>' if gauges else "")
             + "</header>"]
    if view.notes:
        parts.append(f'<div class="notes">{e(". ".join(view.notes))}.</div>')
    if view.needs:
        parts.append(f'<section class="needs" id="needs">{"".join(need_html(n, now) for n in view.needs)}</section>')
    else:
        parts.append('<section class="calm" id="needs">Nothing waits on you.</section>')
    floor_html = "".join(machine_html(m, repo) for m in view.machines)
    parts.append(f'<section id="now"><h2>Right now</h2><div class="floor">{floor_html}</div>')
    pills = [f'<span class="pill" title="{e(lead)}">{e(words)}</span>' for words, lead in view.pills]
    if view.gone:
        pills.append(f'<details class="pill" id="gone"><summary>+{len(view.gone)} gone helper'
                     f'{"s" if len(view.gone) != 1 else ""}</summary><ul>'
                     + "".join(f"<li>{e(line)}</li>" for line in view.gone) + "</ul></details>")
    parts.append(f'<div class="pills">{"".join(pills)}</div></section>')
    parts.append(timeline_html(view))
    parts.append(f'<div class="cols">{plan_html(view.groups)}{merged_html(view.merges, now)}'
                 f'{decided_html(view.decided, now)}</div>')
    mark = f'<svg viewBox="-1 -1 228 180" aria-hidden="true"><path fill-rule="evenodd" d="{MONO_LOGO}"/></svg>'
    parts.append(f'<footer><a class="mark" href="https://puffincalendar.com" rel="noreferrer" target="_blank">{mark}'
                 f'Puffin Colony</a><a href="https://puffincalendar.com" rel="noreferrer" target="_blank">'
                 f"puffincalendar.com</a><span>· local on 127.0.0.1 · refreshes every {REFRESH} s</span></footer>")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light">'
            f'<meta name="colony-token" content="{e(view.token)}">'
            f"<title>{e(view.project)} · Colony</title><style>{STYLE}</style></head><body><main>"
            + "".join(parts) + f'</main><div class="toast" id="toast" role="status"></div><script>{SCRIPT}</script>'
            "</body></html>")


def server(reader: Reader, port: int) -> HTTPServer:
    """An HTTP server on 127.0.0.1 alone that answers GET / with the page and POST /act with what a button asks. It
    refuses any other host name, so a web page elsewhere can't read it through a name that points here, and a POST
    without the page's token or from another origin."""

    class Handler(BaseHTTPRequestHandler):
        def hosts(self) -> tuple[str, str]:
            port = self.server.server_port
            return f"127.0.0.1:{port}", f"localhost:{port}"

        def answer(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                             "script-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; base-uri 'none'; "
                             "form-action 'none'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def json(self, code: int, data: dict) -> None:
            self.answer(code, json.dumps(data).encode(), "application/json")

        def do_GET(self) -> None:
            if self.headers.get("Host", "") not in self.hosts():
                self.send_error(421, "Misdirected request")
                return
            if self.path not in ("/", "/index.html"):
                self.send_error(404)
                return
            self.answer(200, reader.html().encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            hosts = self.hosts()
            if self.headers.get("Host", "") not in hosts:
                self.json(421, {"error": "misdirected request"})
                return
            if self.headers.get("Origin", "") not in tuple(f"http://{h}" for h in hosts):
                self.json(403, {"error": "only the dashboard's own page may act"})
                return
            if self.path != "/act":
                self.json(404, {"error": "no such action"})
                return
            given = self.headers.get("X-Colony-Token", "").encode("utf-8", "replace")
            if not hmac.compare_digest(given, reader.token.encode()):
                self.json(403, {"error": "the page's token is missing or old: reload the page"})
                return
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                self.json(415, {"error": "an action is JSON"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if not 0 < length <= BODY_MAX:
                self.json(413, {"error": "an action is a short JSON object"})
                return
            try:
                data = json.loads(self.rfile.read(length))
            except ValueError:
                data = None
            if not isinstance(data, dict):
                self.json(400, {"error": "an action is a JSON object"})
                return
            try:
                self.json(200, {"ok": True, "said": reader.act(data)})
            except cli.ColonyError as e:
                self.json(409, {"error": str(e)})

        def log_message(self, *args) -> None:
            pass  # one line per reload would fill the terminal

    return HTTPServer(("127.0.0.1", port), Handler)


def command(config: dict, args) -> int:
    """`colony dashboard [--port <n>] [--no-open]`: serve the page until Ctrl+C."""
    port = port_of(config, args.port)
    try:
        httpd = server(Reader(config), port)
    except OSError as e:
        raise cli.ColonyError(f"port {port} is taken ({e.strerror}): a dashboard may run already, so open "
                              f"http://127.0.0.1:{port}, or start this one with --port <n>") from None
    url = f"http://127.0.0.1:{port}"
    print(f"The dashboard runs at {url}. Stop it with Ctrl+C.")
    if not args.no_open:
        import webbrowser

        webbrowser.open(url)
    try:
        httpd.serve_forever(poll_interval=IDLE_POLL)
    except KeyboardInterrupt:
        print("The dashboard stopped.", file=sys.stderr)
    finally:
        httpd.server_close()
    return 0


def register(sub) -> None:
    p = sub.add_parser("dashboard", help="serve a local hub of what needs you, who builds what where, today's work "
                                         "and the plan, at http://127.0.0.1:7777; Ctrl+C stops it",
                       description="Serve a local page at http://127.0.0.1:7777 ([dashboard] port) and open it in the "
                                   "browser: what needs you, with buttons that answer it, each computer with its leads "
                                   "and helpers (click one to bring its cmux terminal up), today's timeline, the plan, "
                                   "today's merges and recent decisions, refreshing every 30 seconds. It runs in the "
                                   "foreground: stop it with Ctrl+C. It makes no model call, fetches no usage reading, "
                                   "and reads GitHub at most once a minute.")
    p.add_argument("--port", type=int, help="the port on 127.0.0.1, instead of [dashboard] port (7777)")
    p.add_argument("--no-open", action="store_true", help="serve it without opening the browser")
    p.set_defaults(run=command)
