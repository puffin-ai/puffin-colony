"""The dashboard: `colony dashboard` serves a local hub of the team at http://127.0.0.1:7777 ([dashboard] port) and
opens it in the browser. It runs only while the person keeps it running, in the foreground until Ctrl+C.

The page shows rather than tells, top to bottom, on Puffin's glass look:
1. The header: the Puffin logo, the repo and branch, the Colony version, a live clock, a ring per account on this
   computer, filled to its weekly use, red when an account is full (rings), when GitHub was last read, and Refresh,
   which reads every GitHub source at once (Reader.refresh), at most once per REFRESH_FLOOR.
2. A banner that jumps to Needs you while anything waits on the person.
2a. What you asked for: a panel per task group of the viewer's plan not done, with its goal in plain words, its
   tasks done of all in words and an estimate from progress, and a row per card: what it does (progress.Card.plain),
   its state in words and colour (task_state), its helper's note for that card alone after "now:" (card_note), and
   its number, helper, computer and account in small grey text (asked).
2b. Journeys, with `[journeys] dir` set and a map in it: each journey as a tree, the trunk down the middle and each
   branch beside the step it leaves at (trails). Each step shows its name, its count of checks, its colour
   (journeys.rows), the date and short commit of its last check, and its last walk and look. A click on its name opens
   `[journeys] sign_in` as its `start_as` persona at its route in a new tab (step_link), and a step with no link says
   why; its second control opens its failing check's output, else the open card whose `Steps:` line names it.
3. Sessions: a panel per computer with its load and helpers against its cap, and in it a tile per lead with a ring of
   its cards done, in flight and left, said in words too, and its live helpers inside, each with what its card does,
   its note for that card, its card number and account, and a bar of its time against its card's prediction, orange
   when over (floor). A lead that is gone shows grey, never as building. A lead with nothing live shrinks to a grey
   pill, a lead gone a day or more reads stale with when it was last seen (stale_words), and every gone helper folds
   into one count pill. A card closed on GitHub counts as done (progress.survey), so it never shows in review. A
   session whose pulse here went stale counts as gone (words_of), and a lead with a fresh pulse here shows here alone
   (place_of).
   Sessions, Needs you and You decided are the viewer's own (Owners): the person who runs the dashboard, their leads
   and their helpers. Every other person's leads and helpers show under Others, on their computers, read-only, with
   no button and none of their decisions; each computer says whose it is, "pc-2 (yours)" or "macbook (Burak)". Their
   gone or never-seen lead with open cards shows there as a grey tile with a row per card (gone_theirs).
4. Accounts: one per account in the config, with its 5-hour and weekly use, when each resets, and its helpers against
   its cap (accounts_of). A click opens it to the helpers on it, its forecast, the age of its reading and its billing.
5. Needs you: a card for each thing that waits on the person (needs): a session stuck on a prompt first, then each
   pending decision and each drafted group, oldest first. Each card shows the person's default and opens to its full
   details. Its buttons act: an option answers the decision through decisions.answer, as `colony answer` does, the
   solid one being the lead's default; Approve records the yes through boot.plan_approve, as `colony plan approve`
   does; a stuck session's button brings its terminal up.
6. Work: Done (the pull requests merged today by their titles without a type prefix (plain_pr), the cards done, and
   the newest commits on the branch work merges into, from a local git log), In progress (each card a live builder
   is on, with its branch and the builder's note for it, a stuck one first) and Planned (the To do cards of live
   leads and the newest ideas in future-work), each linked (work, commits, ideas). The cards no live session holds
   fold under "Older, no one on it".
7. Today: a lane per lead from 00:00, its session or group as a bar, orange while it runs, green once its group is
   done and grey once it stopped, a white tick for each pull request of its merged today, and a line at now (lanes).
   A lane Colony can't place is left out, never guessed.
8. The plan as stacked bars of each group's cards, and the decisions of the last DECIDED_HOURS.
9. Improve, while self-improve is on and has logged something: the report `colony improve` prints
   (improve.report, improve_report), never a copy of it. The cards running or waiting past their prediction now; each
   of the last finished cards with its time against its expected and ideal, each Colony bug its overrun logged with
   its cause, its quality, and its tokens, measured or predicted, as its task's record holds them (improve.TaskRow),
   a click opening its steps as one bar; Colony's overhead; each round's top causes; and the trend by cause that
   `colony improve` prints (improve.Trend). It reads nothing on GitHub for the cards' tokens.

Every card, pull request, issue, decision, branch and commit links to GitHub and opens in a new tab. Each session's
Open button, and a click on a lead or a helper whose session saved its cmux ids (watch.cmux_of), brings its terminal
to the front with `cmux select-workspace` and `cmux focus-panel`, with no model call. A session on another computer
shows, and its button is disabled: no channel reaches its terminal yet. Ask about this, on each decision, account and
work item, copies a ready prompt with what the page knows about it (ask_prompt) for the person to paste into a Claude
session: the browser copies it, and nothing is sent anywhere.

GET only reads. A press is a POST to /act, which must carry the token minted when the server started and embedded in
the page, and come from the page itself (its Origin and Host name 127.0.0.1 or localhost on this port); anything else
is refused. The page follows the system's light or dark mode, fits a phone without scrolling sideways, and every
REFRESH seconds its script fetches the page again and swaps the body in place. Its colours and logo are Puffin's own,
copied from the Puffin glass tokens and logo, and it loads no font, script or image from anywhere: the
fonts are named, and the system's own stand in when they aren't installed.

It reads only what Colony already writes: the state folder (~/.colony/<project>/: pulses, intents, plans, the
decisions ledger, saved usage readings) and the team's status comments, the board and the merged pull requests on
GitHub. It makes no model call and fetches no usage reading (cli.NO_REFRESH_ENV), and reads GitHub at most once per
GITHUB_EVERY: one source per read, the stalest first, so each is at most len(SOURCES) minutes old. Like the status
page, it shows no path on a computer, no command output and no secret. The exceptions are GET /journeys/output,
which a step's Output control opens: the end of the log Colony kept for that step's failing check, as plain text, read
only from Colony's own runs folder (Reader.output); and GET /journeys/shot, which its Screenshot control opens: the
step's newest screenshot, read only from its shots folder there (Reader.shot).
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
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING

from colony import __version__, cli, wait

if TYPE_CHECKING:
    from colony import improve as improve_module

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
STALE_AFTER = 24 * 60 * 60  # a lead gone this long, with nothing live, reads stale: its cards are no one's live work
HELPER_BRANCH = re.compile(r"[A-Za-z0-9_.-]+/(\d+)")  # a helper's branch, <helper>/<card>
BATCH_BRANCH = re.compile(r"[A-Za-z0-9_.-]+/(?:batch|retro)-\d{4}-\d\d-\d\d-([a-z0-9-]+)")  # a lead's batch
DECISION = re.compile(r"D\d{1,6}")
BODY_MAX = 4096  # bytes of a POST's body
WORDS_MAX = 500  # characters of an answer typed on the page
STATE_ORDER = {"stuck": 0, "working": 1, "waiting": 2, "idle": 3, "done": 4}
REFRESH_FLOOR = 10  # seconds: a Refresh press reads GitHub again at most this often
DONE_SHOWN = 8  # the newest Done cards listed under Done
COMMITS_SHOWN = 8  # the newest commits on the branch work merges into
LIST_SHOWN = 10  # the cards in progress and the To do cards listed before "n more"
IDEAS_SHOWN = 8  # the newest future-work ideas
SHA = re.compile(r"[0-9a-f]{7,40}")
LEADING_CARD = re.compile(r"\s*(?:card\s+)?#?(\d+)\s*[:,;-]", re.IGNORECASE)  # a note that starts by naming its card
TYPE_PREFIX = re.compile(r"\s*[a-z]+(?:\([^)]*\))?!?:\s*")  # a commit's type, such as `feat(dashboard): `
OUTPUT_MAX = 256 * 1024  # bytes of a failing check's log the Output control shows, its end
COLOUR_WORDS = {"green": "passing", "red": "failing", "unstable": "passes and fails on one code",
                "grey": "not checked since it changed", "planned": "planned"}  # each journeys.COLOURS name, in words
TASK_ORDER = ("you", "blocked", "working", "review", "off", "todo", "done")  # a group's tasks, most urgent first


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
    details: list[tuple[str, str]] = field(default_factory=list)  # (label, words) shown when it is opened
    ask: str = ""  # the prompt "Ask about this" copies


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
    account: str = ""
    line: str = ""  # its last report, else why it does what it does
    summary: str = ""  # its card's `Summary:` line in plain words, shown beside its estimate so it can be judged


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
    owner: str = ""  # whose computer it is, as its sessions' status comments say, once the viewer is known
    yours: bool = False  # the viewer's own
    read_only: bool = False  # another person's, under Others: no button acts on it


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
    link: str = ""


@dataclass
class Account:
    """One account: its two windows as (percent used, reset time or None), its helpers against its cap, and its
    forecast, as `colony accounts` computes them from the saved readings."""

    name: str
    person: str = ""
    here: bool = True  # its settings folder is on this computer, so its readings are here
    level: str = "none"  # ok, warn, full, stale or none, as its ring
    five: tuple[float, float | None] | None = None
    week: tuple[float, float | None] | None = None
    helpers: list[str] = field(default_factory=list)
    cap: int = 0
    forecast: str = ""
    read_age: float | None = None
    reserved: bool = False
    billing: str = ""
    ask: str = ""


@dataclass
class Item:
    """A card, a pull request or a commit in Work, with its link."""

    ref: str  # #41, or a commit's short sha
    title: str
    link: str = ""
    at: float = 0.0
    who: str = ""  # the builder, or the lead
    state: str = ""  # its builder's SHORT word
    branch: str = ""
    branch_link: str = ""
    line: str = ""  # its builder's last report
    note: str = ""  # the board's column, or what kind of thing it is
    ask: str = ""


@dataclass
class Idea:
    text: str
    link: str = ""


@dataclass
class Task:
    """One card of a task group, in plain words: what it does, its state in words and colour, its helper's latest note
    for it, and who and where in small text."""

    number: int
    summary: str
    state: str  # a TASK_ORDER key: its colour
    words: str  # working, waiting on you, blocked (why), in review, done, not started, no one on it
    note: str = ""
    meta: list[str] = field(default_factory=list)  # #card, helper, computer, account
    link: str = ""
    now: bool = False  # it shows a `now:` line


@dataclass
class Ask:
    """One task group of the viewer's plan: its goal in plain words, its tasks done of all, and its estimate."""

    goal: str
    name: str
    state: str  # running, queued, planned or draft
    done: int = 0
    total: int = 0
    estimate: str = ""
    tasks: list[Task] = field(default_factory=list)


@dataclass
class Spot:
    """One step on the Journeys tree, as journeys.row gives it, with the link that opens it signed in, or why it has
    none, and its second control: its failing check's output, else its open card."""

    id: str
    name: str
    colour: str  # a journeys.COLOURS name
    checks: int
    commit: str = ""
    at: float | None = None
    walk: str = ""  # its last persona walk, as `pass on 2026-12-11` (journeys.seen_text), blank when it has none
    look: str = ""  # the person's last look (`colony walked`), the same way
    link: str = ""
    why: str = ""  # why it has no link
    more: str = ""  # Output, or the open card's #n
    more_link: str = ""
    shot: bool = False  # it has a screenshot, which its Screenshot control opens (journeys.newest_shot)


@dataclass
class Trail:
    """One journey on the tree: a trunk, with its branches beside the steps they leave at, or a branch."""

    name: str
    spots: list[Spot]
    leaves_at: str = ""
    returns_to: str = ""
    branches: dict[str, list[Trail]] = field(default_factory=dict)  # by the id of the step each leaves at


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
    accounts: list[Account] = field(default_factory=list)
    done: list[Item] = field(default_factory=list)  # Done cards, newest first
    commits: list[Item] = field(default_factory=list)
    progress: list[Item] = field(default_factory=list)
    todo: list[Item] = field(default_factory=list)
    ideas: list[Idea] = field(default_factory=list)
    ideas_link: str = ""
    github_at: float = 0.0  # when GitHub was last read well, 0 before the first reading
    others: list[tuple[str, list[Machine]]] = field(default_factory=list)  # each other person's sessions, read-only
    asked: list[Ask] = field(default_factory=list)  # What you asked for: the viewer's task groups not done
    older_progress: list[Item] = field(default_factory=list)  # cards in progress with no live helper on them
    older_todo: list[Item] = field(default_factory=list)  # To do cards of leads no longer live
    improve: improve_module.Report | None = None  # the Improve panel's report (improve.report), or None
    merge_yes: list[str] = field(default_factory=list)  # merge modes, merge yeses and their approvals (decisions)
    journeys: list[Trail] = field(default_factory=list)  # the Journeys view's trees (trails)
    journeys_note: str = ""  # why the journey map shows no tree, when it did not read


def issue_url(repo: str, number) -> str:
    return f"https://github.com/{repo}/issues/{number}" if repo and number else ""


def branch_url(repo: str, name: str) -> str:
    return f"https://github.com/{repo}/tree/{name}" if repo and name else ""


def ask_prompt(repo: str, what: str, facts: list[tuple[str, str]], question: str) -> str:
    """The prompt "Ask about this" copies: the item and its facts, then what to answer. It holds only what the page
    shows already, so no path, token or command output."""
    lines = [f"I'm looking at my Puffin Colony dashboard for {repo}, at {what}."]
    lines += [f"- {label}: {words}" for label, words in facts if words]
    return "\n".join([*lines, "", question])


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


class Owners:
    """Whose each session, decision and computer is, so the page shows the viewer, the person who runs it, their own
    waits and decisions, and everyone else's sessions read-only. With no viewer known, everything is the viewer's.

    A session is the person its status comment names, else, for a helper, its lead's person, else the person its lead
    name starts with (`ana` in ana-web-lead) when that is a person the team knows. A decision is the person it was asked
    of, else its lead's. A computer is the person its host status names, else the person most of its sessions belong
    to, and this computer is the viewer's. A session no rule can place counts as the viewer's (mine), so the page
    errs toward showing: it holds the viewer to their own only while status comments carry their person."""

    def __init__(self, viewer: str, team: dict, statuses, config: dict) -> None:
        from colony import presence

        self.viewer, self.team = (viewer or "").lower(), team
        people = {str(st.person).lower() for st in statuses if getattr(st, "person", "")}
        people |= {str(held.get("person") or "").lower() for held in (config.get("accounts") or {}).values()
                   if isinstance(held, dict)}
        people |= {str(name).lower() for name in config.get("people") or {}}
        self.people = (people | {self.viewer}) - {"", "any"}
        self.said = {st.name.lower(): str(st.person).lower() for st in statuses
                     if getattr(st, "person", "") and getattr(st, "kind", "") in ("lead", "helper")}
        hosts: dict[str, str] = {}
        counts: dict[str, dict[str, int]] = {}
        for st in statuses:
            where = getattr(st, "computer", "")
            if not where:
                continue
            if getattr(st, "kind", "") == "host" and getattr(st, "person", ""):
                hosts.setdefault(where, str(st.person).lower())
            elif person := self.of(st.name):
                counts.setdefault(where, {}).setdefault(person, 0)
                counts[where][person] += 1
        self.computers = {where: max(sorted(found), key=found.get) for where, found in counts.items()} | hosts
        if self.viewer:
            self.computers[presence.computer()] = self.viewer

    def of_lead(self, lead: str) -> str:
        lead = (lead or "").lower()
        if lead in self.said:
            return self.said[lead]
        prefix = lead.split("-", 1)[0] if "-" in lead else ""
        return prefix if prefix in self.people else ""

    def of(self, name: str) -> str:
        """Whose a session is, lead or helper, by its name."""
        name = (name or "").lower()
        if name in self.said:
            return self.said[name]
        member = self.team.get(name)
        if member is not None and member.kind == "helper":
            return self.of_lead(member.lead)
        return self.of_lead(name)

    def decision(self, item: dict) -> str:
        return str(item.get("person") or "").lower() or self.of_lead(str(item.get("lead") or ""))

    def computer(self, name: str) -> str:
        return self.computers.get(name, "")

    def mine(self, person: str) -> bool:
        """Whether a person's thing is the viewer's: no viewer known, or nobody known, counts as the viewer's."""
        return not self.viewer or not person or person == self.viewer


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


def needs(config: dict, team: dict, held_plans: list[dict], cards: dict, s, now: float,
          owners: Owners | None = None) -> list[Need]:
    """What waits on the viewer: each of their sessions stuck on a prompt first, then each pending decision asked of
    them and each drafted group of their leads not approved, oldest first. Another person's never shows."""
    from colony import decisions, presence, watch

    repo, here = config["project"]["repo"], presence.computer()
    owners = owners or Owners("", team, (), config)
    found = []
    for member in team.values():
        if member.kind not in ("lead", "helper") or watch.standing(member, s, now, team)[0] != "prompt":
            continue
        if not owners.mine(owners.of(member.name)):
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
        if item.get("status") != decisions.PENDING or not owners.mine(owners.decision(item)):
            continue
        question = str(item.get("question") or "")
        kind = ("APPROVE" if item.get("kind") == "gate" else "MERGE" if re.search(r"\bmerg", question, re.I)
                else "WALK" if re.search(r"\bwalk", question, re.I) else "QUESTION")
        issue = item.get("issue") if isinstance(item.get("issue"), int) else None
        ref, at = str(item.get("id") or ""), float(item.get("at") or 0)
        options = "; ".join(" ".join(str(o).split()) for o in item.get("options") or [] if str(o).strip())
        details = [("Question", question), ("Why", " ".join(str(item.get("why") or "").split())),
                   ("Options", options), ("Your default", str(item.get("default") or "")),
                   ("Kind", str(item.get("kind") or "")), ("Asked by", str(item.get("lead") or "")),
                   ("Asked", clock(at, now) if at else ""), ("Issue", issue_url(repo, issue))]
        details = [(label, words) for label, words in details if words]
        found.append(Need(kind, ref, question, at, f"asked by {item.get('lead') or 'a lead'}", issue_url(repo, issue),
                          f"#{issue}" if issue else "", choices_of(item), details=details,
                          ask=ask_prompt(repo, f"decision {ref}, which waits on me", details,
                                         "Help me decide: explain each option's trade-offs in plain words, say what "
                                         "you would pick and why, and what the default does if I say nothing.")))
    for held in held_plans:
        owner = str(held.get("lead") or "")
        if not owners.mine(owners.of_lead(owner)):
            continue
        for g in held["groups"]:
            if g.get("draft") and not g.get("approved") and not g.get("done_at"):
                found.append(Need("DRAFT", str(g["name"]), f"The {g['name']} group's draft waits for your yes",
                                  float(g.get("created") or held.get("created") or now),  # no time: newest
                                  f"in {owner}'s plan" if owner else "",
                                  choices=[Choice("Approve", {"do": "approve", "plan": owner, "group": g["name"]},
                                                  True)]))
    return sorted(found, key=lambda need: (not need.stuck, need.at))


def decided(config: dict, now: float, owners: Owners | None = None) -> list[Decided]:
    """The viewer's decisions answered, decided alone or taken on their default in the last DECIDED_HOURS, newest
    first."""
    from colony import decisions

    items = []
    for item in ledger(config):
        if item.get("status") not in (decisions.ANSWERED, decisions.DECIDED, decisions.TOOK_DEFAULT):
            continue
        if owners and not owners.mine(owners.decision(item)):
            continue
        answer = item.get("answer") if isinstance(item.get("answer"), dict) else {}
        at = float(answer.get("at") or item.get("at") or 0)
        if now - at <= DECIDED_HOURS * 3600:
            issue = item.get("issue") if isinstance(item.get("issue"), int) else None
            items.append(Decided(str(item.get("id") or ""), str(answer.get("words") or item.get("default") or ""),
                                 str(item.get("question") or ""), at, issue_url(config["project"]["repo"], issue)))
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
        found.append(Ring(name, percent, level_of(config, name, windows, pool, now), f"{name}: {tip}"))
    return found


def level_of(config: dict, name: str, windows: dict, pool, now: float) -> str:
    """How an account's reading reads: none, stale, full past [pool] out_at, warn past WARN_AT, else ok."""
    from colony import capacity

    if not windows:
        return "none"
    if capacity.stale(config, name, pool, now) is not None:
        return "stale"
    if any(used >= pool.out_at for used, _ in windows.values()):
        return "full"
    week, five = windows.get("seven_day"), windows.get("five_hour")
    percent = (week or five)[0] if (week or five) else None
    return "warn" if percent is not None and percent >= WARN_AT else "ok"


def accounts_of(config: dict, statuses: list, now: float) -> list[Account]:
    """Every account in the pool, as `colony accounts` shows it (accounts.standing), from the saved readings alone:
    its 5-hour and weekly use with their resets, its live helpers on any computer (capacity.busy over the status
    comments, never `claude agents`) against its cap, and its forecast (forecast.summary). An account whose folder is
    on another computer shows its helpers alone."""
    from colony import accounts, capacity, forecast

    pool = capacity.policy(config)
    counts = capacity.busy(config, list(statuses), here=[])
    found = []
    for name, held in (config.get("accounts") or {}).items():
        acct = Account(name, str(held.get("person") or ""), accounts.here(config, name),
                       helpers=sorted(counts.get(name, ())), cap=capacity.cap(config, name, pool),
                       reserved=name in pool.reserve)
        if acct.here:
            windows = capacity.windows(config, name)
            acct.level = level_of(config, name, windows, pool, now)
            acct.five, acct.week = ((windows[w][0], windows[w][1].timestamp() if windows[w][1] else None)
                                    if w in windows else None for w in ("five_hour", "seven_day"))
            acct.forecast = forecast.summary(config, name, now=now)
            acct.read_age = capacity.reading_age(config, name, now)
            acct.billing = capacity.billing_text(config, name)

        def window(pair):
            return f"{pair[0]:g}% used" + (f", resets {clock(pair[1], now)}" if pair[1] else "") if pair else ""
        facts = [("Person", acct.person), ("5-hour window", window(acct.five)),
                 ("Weekly window", window(acct.week)),
                 ("Helpers", f"{len(acct.helpers)} of {acct.cap}" + (f": {', '.join(acct.helpers)}"
                                                                      if acct.helpers else "")),
                 ("Forecast", acct.forecast), ("Reserved", "yes, used only with --account" if acct.reserved else ""),
                 ("Where", "" if acct.here else "its folder is on another computer")]
        acct.ask = ask_prompt(config["project"]["repo"], f"the account {name}", facts,
                              "Tell me in plain words whether this account lasts the work planned, whether I should "
                              "move helpers to another account or wait for a reset, and when.")
        found.append(acct)
    return found


def floor(config: dict, team: dict, cards: dict, held_plans: list[dict], s, now: float, statuses: list = (),
          owners: Owners | None = None) -> tuple[list[Machine], list[tuple[str, str]], list[str],
                                                  list[tuple[str, list[Machine]]]]:
    """The viewer's computers with a tile per lead of theirs on each, the grey pills of their leads with nothing live,
    their gone helpers, and each other person's leads and helpers on their computers, read-only (Others).

    A tile sits on the computer of its lead or of its live helpers there, and holds the helpers on that computer. Its
    lead shows its own state only where it runs and is live: elsewhere it reads `away`, and gone it is grey."""
    from colony import capacity, host, presence, progress, watch

    here = presence.computer()
    owners = owners or Owners("", team, statuses, config)
    people = {str(st.person).lower() for st in statuses if getattr(st, "person", "")}
    account = {st.name: st.account for st in statuses if getattr(st, "kind", "") in ("lead", "helper")}
    word = words_of(team, s, now)
    group_of = groups_by_lead(held_plans)

    def where(m) -> str:
        return place_of(m, here, now)

    tiles: dict[tuple[str, str], list[Row]] = {}
    gone = []
    for m in sorted(team.values(), key=lambda m: m.name):
        if m.kind != "helper" or m.name == m.lead:
            continue
        if word[m.name] == "gone":
            if not owners.mine(owners.of(m.name)):
                continue  # another person's gone helper is theirs to fold
            gone.append(f"{m.name} · {m.lead or 'no lead'} · last seen {watch.minutes(now - m.seen)} ago")
            continue
        number, title = card_of(m, cards)
        card = cards.get(number) if number else None
        tiles.setdefault((where(m), m.lead), []).append(Row(
            m.name, SHORT.get(word[m.name], word[m.name]), number,
            progress.plain_title(card.title) if card and card.summary else card.plain if card else title,
            card.predicted if card else None, card.taken(now) if card else None, focusable(m, now),
            live_agents(m, now), account.get(m.name, ""), card_note(m, number, card.started if card else None),
            card.summary if card else ""))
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
        if done + flight + todo:  # what the ring shows, in words
            words.append(f"{done} of {done + flight + todo} done")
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
    machines, others = split(machines, owners)
    pills = []
    for lead, group in group_of.items():
        if lead in shown or group.get("done_at") or not group.get("started") or not owners.mine(owners.of_lead(lead)):
            continue
        left = len([c for c in cards.values() if c.lead == lead and c.status in (*FLIGHT, "To do")])
        if cards and not left:
            continue  # nothing left on the board and nobody live: nothing for the person to see
        stale = stale_words(team.get(lead), now)
        if cards:
            said = f"{left} left" + (f" · {stale}" if stale else "")
        else:
            said = stale or ("lead gone" if lead in team else "not seen")
        pills.append((f"{label_of(lead, group, people)} · {said}", lead))
    for m in sorted(team.values(), key=lambda m: m.name):
        if m.kind == "lead" and m.name not in shown and m.name not in group_of and owners.mine(owners.of(m.name)):
            left = len([c for c in cards.values() if c.lead == m.name and c.status in (*FLIGHT, "To do")])
            if left:
                stale = stale_words(m, now)
                pills.append((f"{label_of(m.name, None, people)} · {left} left" + (f" · {stale}" if stale else ""),
                              m.name))
    return machines, pills, gone, gone_theirs(others, team, cards, group_of, shown, owners, people, now)


def stale_words(member, now: float) -> str:
    """How a lead with nothing live reads once it is gone STALE_AFTER or more: `stale · lead last seen 3 days ago`,
    so its tile or pill never reads as live work. "" for a lead gone less long, or never seen."""
    if member is None or not member.seen or now - member.seen < STALE_AFTER:
        return ""
    days = int((now - member.seen) // (24 * 60 * 60))
    return f"stale · lead last seen {days} day{'s' if days != 1 else ''} ago"


def gone_theirs(others: list[tuple[str, list[Machine]]], team: dict, cards: dict, group_of: dict, shown: set,
                owners: Owners, people: set, now: float) -> list[tuple[str, list[Machine]]]:
    """Others with each other person's lead that has nothing live but cards left: a grey tile, `lead gone` or `lead
    not seen`, or stale with when its lead was last seen once it is gone a day (stale_words), with a row per open
    card, on the computer its last status named, read-only. The viewer's own such lead is a grey pill under Sessions
    instead."""
    leads = {lead for lead, group in group_of.items() if not group.get("done_at")}
    leads |= {m.name for m in team.values() if m.kind == "lead"} | {c.lead for c in cards.values() if c.lead}
    found: dict[str, list[Machine]] = {person: list(machines) for person, machines in others}
    for lead in sorted(leads - shown):
        person = owners.of_lead(lead)
        if owners.mine(person):
            continue
        open_cards = sorted((c for c in cards.values() if c.lead == lead and c.status in (*FLIGHT, "To do")),
                            key=lambda c: c.number)
        if not open_cards:
            continue
        member = team.get(lead)
        mine = [c for c in cards.values() if c.lead == lead]
        done, flight = len([c for c in mine if c.status == "Done"]), len([c for c in mine if c.status in FLIGHT])
        todo = len(open_cards) - flight
        state = "gone" if member else "unseen"
        words = [stale_words(member, now) or {"gone": "lead gone", "unseen": "lead not seen"}[state],
                 f"{done} of {done + flight + todo} done", f"{flight + todo} left"]
        rows = [Row(c.helper or "no one", "off", c.number, c.plain, line=f"{c.status}, no one on it")
                for c in open_cards]
        tile = Tile(lead, label_of(lead, group_of.get(lead), people), state, " · ".join(words), done, flight, todo,
                    rows)
        computer = (member.computer if member else "") or "computer unknown"
        machines = found.setdefault(person, [])
        machine = next((m for m in machines if m.name == computer), None)
        if machine is None:
            machines.append(Machine(computer, tiles=[tile], owner=person, read_only=True))
        else:
            machine.tiles.append(tile)
    return sorted(found.items())


def split(machines: list[Machine], owners: Owners) -> tuple[list[Machine], list[tuple[str, list[Machine]]]]:
    """The viewer's computers with their own leads' tiles, and each other person's leads' tiles on the computers they
    run on, read-only with no button, by person. Each computer is labeled with its owner. A computer of another
    person's with nothing on it shows under its owner; one nobody is known to own stays with the viewer's."""
    from dataclasses import replace

    yours: list[Machine] = []
    theirs: dict[str, dict[str, list[Tile]]] = {}
    by_name = {}
    for machine in machines:
        machine.owner = owners.computer(machine.name) if owners.viewer else ""
        machine.yours = bool(owners.viewer) and machine.owner == owners.viewer
        by_name[machine.name] = machine
        kept = []
        for tile in machine.tiles:
            person = owners.of_lead(tile.lead)
            if owners.mine(person):
                kept.append(tile)
                continue
            read_only = replace(tile, focus=False, rows=[replace(row, focus=False) for row in tile.rows])
            theirs.setdefault(person, {}).setdefault(machine.name, []).append(read_only)
        if kept or machine.yours or (not machine.tiles and owners.mine(machine.owner)):
            machine.tiles = kept
            yours.append(machine)
        elif not machine.tiles:
            theirs.setdefault(machine.owner, {}).setdefault(machine.name, [])
    others = [(person, [replace(by_name[name], tiles=tiles, read_only=True) for name, tiles in found.items()])
              for person, found in sorted(theirs.items())]
    return yours, others


def last_line(member) -> str:
    """A session's last line: its last report, else why it does what it does when that says more than a card's
    number."""
    if member is None:
        return ""
    if member.report:
        return member.report
    return member.why if member.why and not re.fullmatch(r"#?\d+", member.why.strip()) else ""


def words_of(team: dict, s, now: float) -> dict[str, str]:
    """Each session's watch.standing word, `gone` too for one stopped here: its pulse on this computer went stale
    (watch.PULSE_FRESH), so its wait stopped, whatever its status comment, read up to minutes ago, still says."""
    from colony import watch

    found = {}
    for name, m in team.items():
        word = watch.standing(m, s, now, team)[0]
        found[name] = "gone" if m.pulse and now - m.pulse >= watch.PULSE_FRESH else word
    return found


def place_of(member, here: str, now: float) -> str:
    """Where a session runs now: this computer while its pulse here is fresh, else the computer its status names, else
    this one. A lead that moved computer shows once, at its live place."""
    from colony import watch

    if member.pulse and now - member.pulse < watch.PULSE_FRESH:
        return here
    return member.computer or here


def card_note(member, number: int | None, started: float | None = None) -> str:
    """A helper's latest note for this card alone (last_line): "" when the note names another card first, such as
    "#2603: PR #111 CI failed" on #3620, or was reported before this card started."""
    text = last_line(member)
    if not text or number is None:
        return text
    named = LEADING_CARD.match(text)
    if named and int(named[1]) != number:
        return ""
    if text == member.report and started and member.reported_at and member.reported_at < started:
        return ""
    return text


def plain_pr(title: str) -> str:
    """A pull request's title in plain words: without its type prefix, such as `feat(dashboard): `, or the helper it
    names, and with a capital first letter."""
    from colony import progress

    text = progress.plain_title(TYPE_PREFIX.sub("", title or "", count=1))
    return text[:1].upper() + text[1:]


def on_card(card, branches: dict) -> tuple[str, bool]:
    """A card's branch, and whether its builder is on it: its builder's branch, <helper>/<card>, names another card
    once it moved on."""
    said = HELPER_BRANCH.fullmatch(branches.get(card.helper.lower(), "") if card.helper else "")
    on_it = not said or said[1] == str(card.number)
    name = said[0] if said and on_it else f"{card.helper.lower()}/{card.number}" if card.helper else ""
    return name, on_it


def task_state(card, member, word: str, on_it: bool, asked_you: bool) -> tuple[str, str]:
    """A card's state as a colour and its words: done, in review, not started, waiting on you (a prompt, or a
    decision asked on the card), blocked (why), working, or no one on it."""
    if card.status == "Done":
        return "done", "done"
    if card.status == "In review":
        return "review", "in review"
    if card.status == "To do":
        return "todo", "not started"
    if member is None or word == "gone" or not on_it:
        return "off", "no one on it"
    if word == "prompt" or asked_you:
        return "you", "waiting on you"
    if word in ("holding", "waiting", "limited"):
        why = "its account's usage limit" if word == "limited" else " ".join((member.why or "").split())
        return "blocked", f"blocked ({why})" if why and not re.fullmatch(r"#?\d+", why) else "blocked"
    return "working", "working"


def group_goal(group: dict) -> str:
    """A task group's goal in plain words: its `goal`, else its first done-when result, else its name."""
    done = [str(d) for d in group.get("done") or [] if str(d).strip()]
    text = str(group.get("goal") or "").strip() or (done[0] if done else "") or \
        str(group.get("name") or "").replace("-", " ")
    text = " ".join(text.split())
    return text[:1].upper() + text[1:]


def asked(config: dict, held_plans: list[dict], cards: dict, team: dict, statuses: list, words: dict, now: float,
          owners: Owners) -> list[Ask]:
    """What you asked for: a panel per task group of the viewer's plans, not done, with its goal, its tasks done of
    all, an estimate from progress, and a row per card. A plan of a lead that is itself a group's lead is a part of that
    group, so its groups show no panel of their own."""
    from colony import decisions, presence, progress

    repo, here = config["project"]["repo"], presence.computer()
    account = {st.name: st.account for st in statuses if getattr(st, "kind", "") in ("lead", "helper")}
    branches = {st.name.lower(): st.branch for st in statuses if getattr(st, "branch", "")}
    asked_on = {int(i["issue"]) for i in ledger(config) if i.get("status") == decisions.PENDING
                and isinstance(i.get("issue"), int) and owners.mine(owners.decision(i))}
    group_leads = {str(g.get("lead") or "").lower() for held in held_plans for g in held["groups"]} - {""}
    found = []
    for held in held_plans:
        plan_lead = str(held.get("lead") or "").lower()
        if plan_lead in group_leads or not owners.mine(str(held.get("person") or "").lower()
                                                       or owners.of_lead(plan_lead)):
            continue
        for g in held["groups"]:
            if g.get("done_at"):
                continue
            lead = str(g.get("lead") or "").lower()
            mine = [c for c in cards.values() if c.lead == lead] if lead else \
                [c for c in cards.values() if c.lead == plan_lead and c.plain.lower() == str(g.get("name"))]
            tasks = []
            for card in mine:
                member = team.get(card.helper.lower()) if card.helper else None
                _, on_it = on_card(card, branches)
                key, said = task_state(card, member, words.get(member.name, "") if member else "", on_it,
                                       card.number in asked_on)
                note = card_note(member, card.number, card.started) if member and on_it and key not in (
                    "done", "todo", "off") else ""
                where = place_of(member, here, now) if member and key not in ("done", "todo") else ""
                meta = [f"#{card.number}", card.helper, where, account.get(member.name, "") if member else ""]
                tasks.append(Task(card.number, card.plain, key, said, note, [m for m in meta if m],
                                  issue_url(repo, card.number), key in ("working", "you", "blocked", "review")))
            tasks.sort(key=lambda t: (TASK_ORDER.index(t.state), t.number))
            done = len([c for c in mine if c.status == "Done"])
            est = progress.estimate(mine, progress.helpers_on(mine), now) if mine else None
            if not mine:
                estimate = "no task on the board yet"
            elif done == len(mine):
                estimate = "all done"
            elif est and est["ends"]:
                estimate = f"about {watch_minutes(est['left'] * 60)} left, done near {clock(est['ends'], now)}"
            else:
                estimate = "no estimate yet: its tasks carry no prediction"
            state = "draft" if g.get("draft") and not g.get("approved") else \
                "running" if g.get("started") else "queued" if g.get("queued") else "planned"
            found.append(Ask(group_goal(g), str(g.get("name") or ""), state, done, len(mine), estimate, tasks))
    return found


def watch_minutes(seconds: float) -> str:
    from colony import watch

    return watch.minutes(seconds)


def work(config: dict, cards: dict, team: dict, statuses: list, s, now: float) -> tuple[
        list[Item], list[Item], list[Item], list[Item], list[Item]]:
    """The board as Work: the Done cards, newest first; the cards in progress or in review whose builder is live and
    on them, each with its builder, its builder's state, its branch and its note for that card; the To do cards of
    live leads; and the rest of each, which no live session holds, for "Older, no one on it". Each links to its issue,
    and each card in progress to its branch. Each reads in plain words (progress.Card.plain)."""
    repo = config["project"]["repo"]
    branches = {st.name.lower(): st.branch for st in statuses if getattr(st, "branch", "")}
    words = words_of(team, s, now)
    done, flight, todo, old_flight, old_todo = [], [], [], [], []
    for card in cards.values():
        member = team.get(card.helper.lower()) if card.helper else None
        item = Item(f"#{card.number}", card.plain, issue_url(repo, card.number), card.ended or card.started or 0.0,
                    card.helper or card.lead, note=card.status)
        facts = [("Card", f"#{card.number} {card.title}"), ("Column", card.status), ("Lead", card.lead),
                 ("Builder", card.helper), ("Issue", item.link)]
        if card.status == "Done":
            done.append(item)
        elif card.status in FLIGHT:
            name, on_it = on_card(card, branches)  # its builder's branch names another card: it moved on
            item.branch, item.branch_link = name, branch_url(repo, name)  # a builder's branch is <helper>/<card>
            if on_it:
                item.state = SHORT.get(words[member.name], "") if member else "gone"
                item.line = card_note(member, card.number, card.started) if member else ""
            taken = card.taken(now)
            facts += [("Branch", name), ("Builder's state", item.state), ("Builder's last line", item.line),
                      ("Time", f"{taken:.0f} min" + (f" of {card.predicted:g} predicted" if card.predicted else "")
                       if taken is not None else "")]
            live = member is not None and on_it and words[member.name] != "gone"
            (flight if live else old_flight).append(item)
        elif card.status == "To do":
            lead = team.get(card.lead.lower()) if card.lead else None
            (todo if lead is not None and words[lead.name] != "gone" else old_todo).append(item)
        else:
            continue
        item.ask = ask_prompt(repo, f"card #{card.number}", facts, "Tell me in plain words where this card stands, "
                                                                     "what is left, and whether anything blocks it.")
    done.sort(key=lambda i: -i.at)
    flight.sort(key=lambda i: (STATE_ORDER.get(i.state, 9), i.ref))
    todo.sort(key=lambda i: int(i.ref[1:]))
    old_flight.sort(key=lambda i: int(i.ref[1:]))
    old_todo.sort(key=lambda i: int(i.ref[1:]))
    return done[:DONE_SHOWN], flight, todo, old_flight, old_todo


def commits(config: dict) -> list[Item]:
    """The newest commits on the branch work merges into (the first `[safety] merge_into` name), from the local
    clone's remote-tracking branch, else the local one, else HEAD: a local git read, no GitHub call."""
    repo = config["project"]["repo"]
    names = [str(b) for b in (config.get("safety") or {}).get("merge_into") or [] if not re.search(r"[*?\[]", str(b))]
    refs = [f"origin/{names[0]}", names[0]] if names else []
    for ref in [*refs, "HEAD"]:
        try:
            out = subprocess.run(["git", "log", "-n", str(COMMITS_SHOWN), "--format=%H%x1f%ct%x1f%s", ref, "--"],
                                 capture_output=True, text=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return []
        if out.returncode == 0:
            break
    else:
        return []
    found = []
    for line in out.stdout.splitlines():
        sha, _, rest = line.partition("\x1f")
        at, _, subject = rest.partition("\x1f")
        if SHA.fullmatch(sha) and at.isdigit():
            found.append(Item(sha[:7], subject, f"https://github.com/{repo}/commit/{sha}" if repo else "", float(at),
                              note=ref))
    return found


def ideas(config: dict) -> tuple[list[Idea], str]:
    """The newest future-work ideas, newest first, from the register `colony idea` writes (tidy.future_work_path),
    and a link to the register on GitHub; nothing when the repo has none."""
    from colony import tidy

    try:
        root = cli.repo_root()
        path = tidy.future_work_path(config, root)
        text = path.read_text()
    except (cli.ColonyError, OSError, ValueError):
        return [], ""
    repo = config["project"]["repo"]
    try:
        where = path.relative_to(root).as_posix()
    except ValueError:
        where = ""
    link = f"https://github.com/{repo}/blob/HEAD/{where}" if repo and where else ""
    text = f"\n{text}"  # so a register that starts with its Ideas heading finds it too
    start = text.find(f"\n{tidy.IDEAS}\n")
    section = text[start:] if start != -1 else ""
    end = section.find("\n## ", 1)
    section = section[:end] if end != -1 else section
    found: list[str] = []
    for line in section.splitlines():
        line = line.strip()
        if line.startswith("- "):
            found.append(line[2:])
        elif re.fullmatch(r"\|[|\s:-]*-[|\s:-]*", line):
            if found:
                found.pop()  # the row above a table's rule is its head, no idea
        elif line.startswith("|"):
            found.append(line.strip("|").split("|")[0])
    shown = [Idea(watch_text(" ".join(w.split())), link) for w in found if w.strip()]
    return shown[::-1][:IDEAS_SHOWN], link


def improve_report(config: dict, now: float):
    """The Improve panel's report, the one `colony improve` prints (improve.report), or None with self-improve off,
    nothing logged, or a history that can't be read, which says so on stderr."""
    from colony import improve

    try:
        return improve.report(config, now)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the dashboard shows no Improve panel: {e}", file=sys.stderr)
        return None


def watch_text(words: str) -> str:
    from colony import watch

    return watch.short_text(words, 200)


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


def step_link(settings, step) -> tuple[str, str]:
    """A step's sign-in link as its `start_as` persona at its route (journeys.sign_in_link), and "" for why; or "" and
    why it has none. A check's `runs_as` never stands in for `start_as`: it can name no persona whose saved progress
    stands at the step, as Puffin's `a fresh address` does."""
    from colony import journeys

    missing = [why for why, gap in (("[journeys] sign_in is not set", not settings.sign_in),
                                    ("no persona stands at this step", not step.start_as),
                                    ("the step has no route", not step.route)) if gap]
    return ("", "; ".join(missing)) if missing else (journeys.sign_in_link(settings, step.start_as, step.route), "")


def trails(config: dict, cards: dict) -> tuple[list[Trail], str]:
    """The Journeys view: each trunk in the order a walk meets its steps, each branch beside the trunk step it leaves
    at, and a branch whose step is on no trunk after them. Each step's link opens `[journeys] sign_in` as its persona
    at its route (step_link), and its second control opens its failing check's output, else the open card
    whose `Steps:` line names it. ([], "") when the project has no map, and ([], why) when the map does not read."""
    from colony import journeys

    if "dir" not in config.get("journeys", {}):
        return [], ""
    try:
        root = cli.repo_root()
        found = journeys.load(config, root)
        if found is None:
            return [], ""
        settings, runs = journeys.read_settings(config), journeys.read_runs(config)
        shown = journeys.rows(config, root, found)
    except (cli.ColonyError, OSError, ValueError):
        return [], "The journey map was not read: run colony journeys check"  # its error text can hold output
    by_id = {step.id: step for journey in found for step in journey.steps}
    open_cards: dict[str, int] = {}
    for card in sorted(cards.values(), key=lambda card: card.number):
        for step_id in card.steps if card.status != "Done" else ():
            open_cards.setdefault(step_id, card.number)
    repo = config["project"].get("repo", "")

    def spot(found_row: dict) -> Spot:
        step = by_id[found_row["id"]]
        link, why = step_link(settings, step)
        more = more_link = ""
        if journeys.failing_run(step, runs):
            more, more_link = "Output", "/journeys/output?" + urllib.parse.urlencode({"step": step.id})
        elif number := open_cards.get(step.id):
            more, more_link = f"#{number}", issue_url(repo, number)
        return Spot(step.id, found_row["name"], found_row["colour"], found_row["checks"], found_row["commit"],
                    found_row["at"], journeys.seen_text(found_row.get("walk")), journeys.seen_text(found_row.get("look")),
                    link=link, why=why, more=more, more_link=more_link,
                    shot=journeys.newest_shot(config, step.id) is not None)

    made = [(journey, Trail(journey.name, [spot(r) for r in found_rows], journey.leaves_at, journey.returns_to))
            for journey, found_rows in shown]
    trunks = [trail for journey, trail in made if not journey.is_branch]
    placed = {s.id: trail for trail in trunks for s in trail.spots}
    loose = []
    for journey, trail in made:
        if not journey.is_branch:
            continue
        if home := placed.get(trail.leaves_at):
            home.branches.setdefault(trail.leaves_at, []).append(trail)
        else:
            loose.append(trail)
    return [*trunks, *loose], ""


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

    def __init__(self, config: dict, clock=time.time, viewer: str = "") -> None:
        from colony import capacity

        os.environ[cli.NO_REFRESH_ENV] = "1"  # this process fetches no usage reading: it shows the saved ones
        capacity.HELD_ONLY = True
        self.config, self.clock = config, clock
        self.viewer = (viewer or "").lower()  # the person the page is for: "" shows everything as theirs
        self.owners = Owners(self.viewer, {}, (), config)
        self.statuses: list = []
        self.cards: list = []
        self.merged: list[dict] = []
        self.team: dict = {}
        self.read_at = {name: 0.0 for name in SOURCES}
        self.failed: dict[str, float] = {}  # the sources whose last reading failed, and when
        self.github_at = self.forced_at = float("-inf")
        self.good_at = 0.0  # when a GitHub source was last read well
        self.page, self.page_at = "", float("-inf")
        self.branch = branch()
        self.token = secrets.token_urlsafe(32)
    def github(self, now: float) -> None:
        """At most one GitHub reading per GITHUB_EVERY, of the stalest source; a page load between reads none."""
        if now - self.github_at < GITHUB_EVERY:
            return
        self.github_at = now
        self.read(min(SOURCES, key=lambda name: self.read_at[name]), now)

    def refresh(self, now: float) -> str:
        """A Refresh press: read every GitHub source now, unless a press read them less than REFRESH_FLOOR ago, and
        build the page again at the next look. The minute's own reading starts over from now."""
        last = max(self.read_at.values())
        if now - self.forced_at < REFRESH_FLOOR:
            return f"GitHub was read {now - last:.0f} s ago, so the page shows that reading"
        self.forced_at = self.github_at = now
        for source in SOURCES:
            self.read(source, now)
        self.page_at = float("-inf")
        failed = [SOURCES[name] for name in SOURCES if self.failed.get(name) == now]
        return "Read GitHub again" + (f", but its {' and '.join(failed)} were not read" if failed else "")

    def read(self, source: str, now: float) -> None:
        from colony import progress, watch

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
            self.good_at = now
        except (cli.ColonyError, OSError, ValueError, KeyError):
            self.failed[source] = now  # why stays off the page: an error's text can hold a command's output

    def view(self, now: float) -> View:
        from colony import decisions, watch

        self.github(now)
        s = watch.settings(self.config)
        team, _ = watch.team_now(self.config, now, (self.statuses, ""))
        self.team = team
        owners = self.owners = Owners(self.viewer, team, self.statuses, self.config)
        held_plans = plans(self.config)
        cards = {card.number: card for card in self.cards}
        repo = self.config["project"]["repo"]
        notes = [f"GitHub's {SOURCES[name]} were not read at {clock(at)}, so the page shows the last good reading"
                 for name, at in sorted(self.failed.items())]
        notes += [f"GitHub's {words} are read within {len(SOURCES)} minutes" for name, words in SOURCES.items()
                  if not self.read_at[name]]
        people = {str(st.person).lower() for st in self.statuses if getattr(st, "person", "")}
        machines, pills, gone, others = floor(self.config, team, cards, held_plans, s, now, self.statuses, owners)
        done, progress, todo, old_progress, old_todo = work(self.config, cards, team, self.statuses, s, now)
        found_ideas, ideas_link = ideas(self.config)
        shown_improve = improve_report(self.config, now)
        return View(self.config["project"]["name"], repo, now, self.branch, __version__, rings(self.config, now),
                    needs(self.config, team, held_plans, cards, s, now, owners), machines, pills, gone,
                    lanes(team, cards, held_plans, self.merged, s, now, people), plan_groups(held_plans, cards),
                    [Merge(int(pr["number"]), plain_pr(pr["title"]), pr["at"],
                           f"https://github.com/{repo}/pull/{pr['number']}" if repo else "")
                     for pr in self.merged if isinstance(pr.get("number"), int)],
                    decided(self.config, now, owners), notes, self.token, accounts_of(self.config, self.statuses, now),
                    done, commits(self.config), progress, todo, found_ideas, ideas_link, self.good_at, others,
                    asked(self.config, held_plans, cards, team, self.statuses, words_of(team, s, now), now, owners),
                    old_progress, old_todo, shown_improve,
                    [*decisions.merge_mode_lines(self.config), *decisions.merge_yes_lines(self.config, now),
                     *decisions.approved_lines(self.config, now)],
                    *trails(self.config, cards))

    def output(self, step_id: str) -> str:
        """The failing check's output of step `step_id`, for its Output control: the check, its commit and time, then
        the end of the log Colony kept for it, at most OUTPUT_MAX bytes. Only a log in Colony's own runs folder
        reads, so no address opens any other file."""
        from colony import journeys

        found = journeys.load(self.config) or []
        step = next((s for journey in found for s in journey.steps if s.id == step_id), None)
        if step is None:
            raise cli.ColonyError(f"the journey map has no step {step_id!r}")
        run = journeys.failing_run(step, journeys.read_runs(self.config))
        if not run:
            raise cli.ColonyError(f"no check of {step_id} failed on its newest run")
        head = f"{run['by']} failed at {clock(run.get('at') or 0)} on {str(run.get('commit') or '')[:9]}\n\n"
        log, logs = Path(str(run.get("log") or "")), journeys.runs_folder(self.config) / "logs"
        if not run.get("log") or log.resolve().parent != logs.resolve() or not log.is_file():
            return head + str(run.get("why") or "Colony kept no output for this run")
        return head + log.read_bytes()[-OUTPUT_MAX:].decode("utf-8", "replace")

    def shot(self, step_id: str) -> bytes:
        """The newest screenshot of step `step_id`, for its Screenshot control. Only a step of the map names a folder,
        and only a file in its shots folder named as journeys.shot_name names it reads."""
        from colony import journeys

        found = journeys.load(self.config) or []
        if not any(s.id == step_id for journey in found for s in journey.steps):
            raise cli.ColonyError(f"the journey map has no step {step_id!r}")
        if (path := journeys.newest_shot(self.config, step_id)) is None:
            raise cli.ColonyError(f"no screenshot of {step_id} is kept")
        return path.read_bytes()

    def html(self) -> str:
        now = self.clock()
        if now - self.page_at >= REFRESH:
            self.page, self.page_at = render(self.view(now)), now
        return self.page

    def act(self, data: dict) -> str:
        """Do what a button asks: answer a decision (decisions.answer, as `colony answer` does), approve a draft
        (boot.plan_approve, as `colony plan approve` does), bring a terminal up (focus), or read GitHub again
        (refresh). It returns what it did, in words, and raises cli.ColonyError when it can't."""
        from colony import boot, decisions

        do = data.get("do")
        if do == "answer":
            ref, words = str(data.get("id") or "").upper(), " ".join(str(data.get("words") or "").split())
            if not DECISION.fullmatch(ref) or not words or len(words) > WORDS_MAX:
                raise cli.ColonyError(f"an answer names a decision and up to {WORDS_MAX} characters of words")
            held = next((i for i in ledger(self.config) if str(i.get("id") or "").upper() == ref), None)
            if held is not None and not self.owners.mine(whose := self.owners.decision(held)):
                raise cli.ColonyError(f"{ref} waits on {whose}, not on you")
            item = decisions.answer(self.config, ref, words=words, how="on the dashboard")
            said = f"{item['id']} answered: {words}"
        elif do == "approve":
            owner, group = str(data.get("plan") or "").lower(), str(data.get("group") or "").lower()
            if not cli.SESSION_NAME.fullmatch(owner) or not cli.SESSION_NAME.fullmatch(group):
                raise cli.ColonyError("an approval names a plan's lead and its group")
            if not self.owners.mine(whose := self.owners.of_lead(owner)):
                raise cli.ColonyError(f"{owner}'s plan is {whose}'s to approve, not yours")
            if boot.read_plan(self.config, owner) is None:
                raise cli.ColonyError(f"{owner} has no plan on this computer")
            with contextlib.redirect_stdout(io.StringIO()):
                boot.plan_approve(self.config, argparse.Namespace(name=group, words="yes"), owner)
            said = f"{group}'s draft approved"
        elif do == "focus":
            name = str(data.get("name") or "").lower()
            member = self.team.get(name)
            if not self.owners.mine(whose := self.owners.of(name)):
                raise cli.ColonyError(f"{name} is {whose}'s session, which the page shows read-only")
            if not focusable(member, self.clock()):
                raise cli.ColonyError(f"no cmux window is known for {name} on this computer")
            focus(member.cmux)
            said = f"{name}'s window is in front"
        elif do == "refresh":
            return self.refresh(self.clock())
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


# The light theme's tokens: the system default under a light OS, and the choice the header's theme switch
# writes as data-theme, which wins over the OS either way.
LIGHT = """color-scheme:light;
--material-light:oklch(0.99 0.005 60);--material-dark:oklch(0.06 0.005 60);
--page:oklch(0.96 0.01 60);--surface:oklch(0.98 0.005 60);--surface-muted:oklch(0.93 0.01 60);
--surface-raised:oklch(0.99 0.005 60);--ink:oklch(0.15 0.02 45);--ink-muted:oklch(0.45 0.02 45);
--ink-faint:oklch(0.58 0.02 45);--line:oklch(0.9 0.01 60);--line-subtle:oklch(0.15 0.02 45/0.1);
--success:oklch(0.48 0.13 150);--warning:oklch(0.5 0.11 70);--danger:oklch(0.5 0.19 27);
--info:oklch(0.5 0.13 250);--waiting:oklch(0.43 0.081 80);--waiting-wash:oklch(0.93 0.035 80);
--work:oklch(0.6 0.18 45);--grey:oklch(0.8 0.01 60);--tick:oklch(0.15 0.02 45);--logo-outline:1;
--surface-content:color-mix(in oklch,var(--surface) 90%,transparent);
--glass-fill-share:54%;--glass-tint-share:9%;--glass-rim-share:90%;--glass-rim-dim-share:30%;
--page-light-primary-share:24%;--page-light-secondary-share:18%;--page-light-tertiary-share:16%;
--glass-edge:color-mix(in oklch,var(--ink) 9%,transparent);
--elev-1:0 1px 2px color-mix(in oklch,var(--black) 5%,transparent),
0 8px 24px -12px color-mix(in oklch,var(--black) 12%,transparent);
--elev-2:0 2px 6px color-mix(in oklch,var(--black) 8%,transparent),
0 22px 56px color-mix(in oklch,var(--black) 16%,transparent);
--hover-overlay:color-mix(in oklch,var(--ink) 6%,transparent);
--success-soft:color-mix(in oklab,var(--success) 12%,var(--surface));
--danger-soft:color-mix(in oklab,var(--danger) 10%,var(--surface));
--mesh:radial-gradient(ellipse 70% 60% at 12% 28%,rgba(245,195,175,.35) 0%,transparent 70%),
radial-gradient(ellipse 55% 50% at 82% 12%,rgba(240,200,190,.25) 0%,transparent 65%),
radial-gradient(ellipse 60% 50% at 88% 72%,rgba(235,180,170,.22) 0%,transparent 65%)"""


STYLE = """
:root{color-scheme:dark;
--material-light:oklch(0.99 0.00523 50);--material-dark:oklch(0.06 0.015 50);
--white:var(--material-light);--black:var(--material-dark);
--page:oklch(0.16 0.015 50);--surface:oklch(0.2 0.015 50);--surface-muted:oklch(0.24 0.015 50);
--surface-raised:oklch(0.225 0.015 50);--ink:oklch(0.94 0.008 60);--ink-muted:oklch(0.68 0.015 60);
--ink-faint:oklch(0.55 0.015 60);--line:oklch(0.3 0.015 50);--line-subtle:oklch(0.94 0.008 60/0.1);
--primary:oklch(0.5 0.2 25);--secondary:oklch(0.65 0.18 45);--tertiary:oklch(0.8 0.15 75);
--success:oklch(0.78 0.14 150);--warning:oklch(0.83 0.12 80);--danger:oklch(0.72 0.17 25);
--info:oklch(0.76 0.11 245);--waiting:oklch(0.83 0.1 80);--waiting-wash:oklch(0.3 0.035 80);
--work:var(--secondary);--grey:oklch(0.42 0.015 50);--tick:oklch(0.97 0.005 60);--logo-outline:5;
--surface-content:color-mix(in oklch,var(--surface) 84%,transparent);
--glass-fill-share:48%;--glass-tint-share:14%;--glass-rim-share:24%;--glass-rim-dim-share:5%;
--page-light-primary-share:16%;--page-light-secondary-share:11%;--page-light-tertiary-share:8%;
--glass-edge:color-mix(in oklch,var(--white) 9%,transparent);
--elev-1:0 1px 2px color-mix(in oklch,var(--black) 24%,transparent),
0 8px 24px -12px color-mix(in oklch,var(--black) 40%,transparent);
--elev-2:0 2px 8px color-mix(in oklch,var(--black) 34%,transparent),
0 24px 60px color-mix(in oklch,var(--black) 52%,transparent);
--hover-overlay:color-mix(in oklch,var(--ink) 8%,transparent);
--success-soft:color-mix(in oklab,var(--success) 16%,var(--surface));
--danger-soft:color-mix(in oklab,var(--danger) 16%,var(--surface));
--mesh:radial-gradient(ellipse 60% 50% at 8% 18%,rgba(180,90,60,.08) 0%,transparent 70%),
radial-gradient(ellipse 55% 45% at 92% 88%,rgba(150,70,50,.06) 0%,transparent 70%)}
@media (prefers-color-scheme:light){:root:not([data-theme="dark"]){@LIGHT@}}
:root[data-theme="light"]{@LIGHT@}
:root{--glass-fill:color-mix(in oklch,var(--surface) var(--glass-fill-share),transparent);
--glass-fill-raised:color-mix(in oklch,var(--surface-raised) calc(var(--glass-fill-share) + 14%),transparent);
--glass-tint:color-mix(in oklch,var(--primary) var(--glass-tint-share),transparent);
--glass-rim:color-mix(in oklch,var(--white) var(--glass-rim-share),transparent);
--glass-rim-dim:color-mix(in oklch,var(--white) var(--glass-rim-dim-share),transparent);
--page-light:radial-gradient(70% 60% at 0% 0%,color-mix(in oklch,var(--primary) var(--page-light-primary-share),
transparent),transparent 70%),radial-gradient(60% 55% at 100% 30%,color-mix(in oklch,var(--secondary)
var(--page-light-secondary-share),transparent),transparent 70%),radial-gradient(60% 50% at 40% 100%,
color-mix(in oklch,var(--tertiary) var(--page-light-tertiary-share),transparent),transparent 70%);
--glass-blur:22px;--glass-saturate:175%;--radius-xs:4px;--radius-sm:8px;--radius-md:12px;--radius-lg:16px;
--radius-xl:20px;--radius-full:999px;--ease-out:cubic-bezier(0.22,1,0.36,1);--duration-sm:160ms;
--font-body:"Inter Variable",Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;
--font-display:"Fraunces Variable",Fraunces,Georgia,serif}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;scroll-behavior:smooth;scroll-padding-top:80px}
body{margin:0;background:var(--mesh),var(--page-light),var(--page);background-attachment:fixed;color:var(--ink);
font:14px/1.45 var(--font-body)}
a{color:inherit;text-decoration:none}
a:hover{text-decoration:underline;text-underline-offset:2px}
a[target="_blank"]:hover::after{content:" \\2197";font-size:.85em;color:var(--ink-faint)}
:focus-visible{outline:2px solid var(--ink);outline-offset:2px;border-radius:var(--radius-xs)}
main{max-width:1360px;margin:0 auto;padding:0 24px 28px}
.glass,.box,.machine,.acct,.need,.calm,.lead{position:relative;isolation:isolate;
background:linear-gradient(140deg,var(--glass-tint),transparent 58%),var(--glass-fill);
-webkit-backdrop-filter:blur(var(--glass-blur)) saturate(var(--glass-saturate));
backdrop-filter:blur(var(--glass-blur)) saturate(var(--glass-saturate));
box-shadow:inset 0 0 0 1px var(--glass-edge),var(--elev-1)}
.glass::before,.box::before,.machine::before,.acct::before,.need::before,.calm::before,.lead::before{content:"";position:absolute;inset:0;z-index:-1;padding:1px;border-radius:inherit;pointer-events:none;
background:linear-gradient(150deg,var(--glass-rim),var(--glass-rim-dim) 30%,transparent 55%,var(--glass-rim-dim));
-webkit-mask:linear-gradient(#000 0 0) content-box exclude,linear-gradient(#000 0 0);
mask:linear-gradient(#000 0 0) content-box exclude,linear-gradient(#000 0 0)}
header{position:sticky;top:10px;z-index:3;display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;
margin:10px 0 18px;padding:9px 14px;border-radius:var(--radius-xl)}
.logo{display:flex;align-items:center;gap:9px;font:600 20px/1 var(--font-display)}
.logo svg{width:32px;height:auto}
.logo .head{stroke:#eadad3;stroke-width:var(--logo-outline)}
.chip{font-size:12px;color:var(--ink-muted);background:var(--surface-content);
box-shadow:inset 0 0 0 1px var(--glass-edge);padding:3px 9px;border-radius:var(--radius-full);white-space:nowrap}
.live b{font-weight:500;color:var(--success)}
.off .live b{color:var(--danger)}
.off .live b::after{content:" offline, last read"}
.spacer{flex:1}
.theme{display:inline-flex;gap:2px;padding:2px;border-radius:var(--radius-full);background:var(--surface-content);
box-shadow:inset 0 0 0 1px var(--glass-edge)}
.theme button{font:inherit;font-size:12px;line-height:1;border:0;background:none;color:var(--ink-muted);
padding:5px 9px;border-radius:var(--radius-full);cursor:pointer;display:inline-flex;align-items:center;gap:5px;
transition:background var(--duration-sm) var(--ease-out),color var(--duration-sm) var(--ease-out)}
.theme button:hover{color:var(--ink);background:var(--hover-overlay)}
.theme button[aria-pressed="true"]{color:var(--ink);background:var(--surface-raised);
box-shadow:inset 0 0 0 1px var(--glass-edge),var(--elev-1)}
.theme svg{width:13px;height:13px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round}
.gauges{display:flex;gap:8px 14px;flex-wrap:wrap}
.gauge{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--ink-muted)}
.gauge b{color:var(--ink);font-weight:600}
.ring{--p:0;--c:var(--success);width:22px;height:22px;border-radius:50%;flex:none;display:grid;place-items:center;
background:conic-gradient(var(--c) calc(var(--p)*1%),var(--line) 0)}
.ring::after{content:"";width:14px;height:14px;border-radius:50%;background:var(--surface)}
.ring.warn{--c:var(--waiting)}.ring.full{--c:var(--danger)}.ring.stale,.ring.none{--c:var(--grey)}
.notes{color:var(--ink-faint);font-size:12px;margin:-8px 0 14px}
.notes.yes{color:var(--ink-muted)}
.banner{display:flex;align-items:center;gap:8px;margin:0 0 16px;padding:10px 14px;border-radius:var(--radius-lg);
background:var(--waiting-wash);box-shadow:inset 0 0 0 1px color-mix(in oklch,var(--waiting) 40%,transparent);
font-weight:600}
.banner.stuck{background:var(--danger-soft);box-shadow:inset 0 0 0 1px color-mix(in oklch,var(--danger) 45%,
transparent)}
h2{font-size:12px;letter-spacing:.08em;color:var(--ink-muted);font-weight:700;margin:0 0 10px;
text-transform:uppercase;display:flex;align-items:baseline;gap:6px}
h2 .n{color:var(--ink-faint);font-weight:600}
h3.sub{font-size:11px;letter-spacing:.06em;color:var(--ink-faint);font-weight:700;text-transform:uppercase;
margin:12px 0 4px}
section{margin-bottom:24px}
.box,.machine,.acct,.need,.calm{border-radius:var(--radius-lg);min-width:0}
.box{padding:14px 16px}
.needs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(420px,100%),1fr));gap:12px;align-items:start}
.need{padding:14px 16px;
background:linear-gradient(140deg,color-mix(in oklch,var(--waiting) 22%,transparent),transparent 62%),
color-mix(in oklch,var(--waiting-wash) 62%,transparent);
box-shadow:inset 0 0 0 1px color-mix(in oklch,var(--waiting) 35%,transparent),var(--elev-1)}
.need.stuck{background:linear-gradient(140deg,color-mix(in oklch,var(--danger) 20%,transparent),transparent 62%),
color-mix(in oklch,var(--danger-soft) 62%,transparent);
box-shadow:inset 0 0 0 1px color-mix(in oklch,var(--danger) 40%,transparent),var(--elev-1)}
.need .k{font-size:11px;letter-spacing:.08em;color:var(--waiting);font-weight:700;text-transform:uppercase}
.need .k::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:currentColor;
margin-right:6px;vertical-align:1px}
.need.stuck .k{color:var(--danger)}
.need h3{margin:4px 0 4px;font-size:15px;font-weight:600;line-height:1.35}
.need .who{font-size:12px;color:var(--ink-muted);margin-bottom:10px}
.need .who a{text-decoration:underline;text-decoration-color:var(--line);text-underline-offset:2px}
.need .def-line{font-size:12px;color:var(--ink-muted);margin:-4px 0 10px}
.need .def-line b{color:var(--ink);font-weight:600}
.calm{padding:12px 16px;color:var(--ink-muted)}
.opts{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.opt,.mini{font:inherit;font-size:13px;border:0;background:var(--surface-raised);color:var(--ink);
box-shadow:inset 0 0 0 1px var(--glass-edge),var(--elev-1);border-radius:var(--radius-full);padding:7px 13px;
cursor:pointer;max-width:100%;text-align:left;transition:filter var(--duration-sm) var(--ease-out)}
.mini{font-size:12px;padding:3px 10px;box-shadow:inset 0 0 0 1px var(--glass-edge);white-space:nowrap;
color:var(--ink-muted)}
.mini:hover:not(:disabled){color:var(--ink);background:var(--surface-muted)}
.mini:disabled{opacity:.4;cursor:default}
.opt.def{background:var(--ink);color:var(--surface);font-weight:600}
.opt.ghost{background:none;color:var(--ink-muted)}
.opt:hover:not(:disabled){filter:brightness(1.1)}
.opt:disabled{opacity:.45;cursor:default}
.opt.busy{opacity:.7}
.opt.sent{opacity:1;background:var(--success);color:var(--surface);font-weight:600}
details.more>summary,details.facts>summary{cursor:pointer;color:var(--ink-faint);font-size:12px;padding:6px 0;
list-style:none}
details.more>summary::-webkit-details-marker,details.facts>summary::-webkit-details-marker,
details.acct>summary::-webkit-details-marker{display:none}
details.facts>summary::before,details.acct>summary .chev::before{content:"\\25B8";display:inline-block;
margin-right:5px;transition:transform var(--duration-sm) var(--ease-out)}
details.facts[open]>summary::before,details.acct[open]>summary .chev::before{transform:rotate(90deg)}
dl.kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 12px;margin:4px 0 10px;font-size:13px}
dl.kv dt{color:var(--ink-faint)}
dl.kv dd{margin:0;overflow-wrap:anywhere}
dl.kv dd a{text-decoration:underline;text-decoration-color:var(--line);text-underline-offset:2px}
.floor{display:flex;flex-wrap:wrap;gap:14px;margin-bottom:12px}
.machine{flex:var(--n,1) 1 calc(var(--n,1)*270px);min-width:min(100%,300px);padding:14px}
.mhead{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap;margin-bottom:12px}
.mhead .name{font-weight:700;font-size:15px}
.mhead .os{font-size:12px;color:var(--ink-faint)}
.mstat{font-size:12px;color:var(--ink-muted);display:flex;align-items:center;gap:6px}
.bar{height:6px;background:var(--line);border-radius:var(--radius-full);overflow:hidden;width:80px;display:block}
.bar>i{display:block;height:100%;background:var(--work)}
.bar.ok>i{background:var(--success)}.bar.warn>i{background:var(--waiting)}
.bar.over>i,.bar.full>i{background:var(--danger)}.bar.stale>i,.bar.none>i{background:var(--grey)}
.empty{font-size:13px;color:var(--ink-faint)}
.leads{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(300px,100%),1fr));gap:10px}
.lead{border-radius:var(--radius-md);padding:12px;min-width:0;
background:linear-gradient(140deg,var(--glass-tint),transparent 58%),var(--glass-fill-raised);
transition:box-shadow var(--duration-sm),transform var(--duration-sm)}
.lead.gone{background:none;box-shadow:inset 0 0 0 1px var(--line);border:1px dashed var(--line);
-webkit-backdrop-filter:none;backdrop-filter:none}
.lead.gone::before{display:none}
[data-focus]:not([data-focus=""]){cursor:pointer}
.lead[data-focus]:not([data-focus=""]):hover{box-shadow:inset 0 0 0 1px var(--work);transform:translateY(-1px)}
.lead .top{display:flex;gap:12px;align-items:center}
.big{width:48px;height:48px;border-radius:50%;flex:none;display:grid;place-items:center;
background:conic-gradient(var(--success) calc(var(--p)*1%),var(--work) 0 calc(var(--q)*1%),var(--line) 0)}
.big span{width:36px;height:36px;border-radius:50%;background:var(--surface-raised);display:grid;place-items:center;
font-size:12px;font-weight:700;font-variant-numeric:tabular-nums}
.lead.gone .big span{background:var(--page)}
.lead .t{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lead .s{font-size:12px;color:var(--ink-muted)}
.lead .who{min-width:0;flex:1}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px;flex:none;
background:var(--grey)}
.dot.working{background:var(--work);animation:pulse 2s infinite}
.dot.waiting{background:var(--waiting)}.dot.stuck{background:var(--danger)}.dot.done{background:var(--success)}
.dot.ok{background:var(--success)}.dot.warn{background:var(--waiting)}.dot.full{background:var(--danger)}
@keyframes pulse{0%{box-shadow:0 0 0 0 color-mix(in oklch,var(--work) 60%,transparent)}
70%{box-shadow:0 0 0 7px transparent}100%{box-shadow:0 0 0 0 transparent}}
@media (prefers-reduced-motion:reduce){.dot.working{animation:none}html{scroll-behavior:auto}}
.helpers{margin-top:10px;display:flex;flex-direction:column;gap:6px}
.h{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;gap:8px;align-items:center;font-size:12px;
background:var(--surface-content);box-shadow:inset 0 0 0 1px var(--line-subtle);border-radius:var(--radius-sm);
padding:6px 8px}
.h[data-focus]:not([data-focus=""]):hover{box-shadow:inset 0 0 0 1px var(--work)}
.h .card{color:var(--ink-muted);min-width:0}
.h .card>span{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.h .card b{color:var(--ink);font-weight:600}
.h .line,.line{color:var(--ink-faint);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.h .plain{display:block;color:var(--ink-faint);font-size:12px;white-space:nowrap;overflow:hidden;
text-overflow:ellipsis}
.h .acc,.acc{color:var(--ink-faint);font-size:11px;margin-left:4px}
.h .m{color:var(--ink-faint);font-variant-numeric:tabular-nums;white-space:nowrap}
.tbar{width:54px;height:5px;background:var(--line);border-radius:var(--radius-full);overflow:hidden;display:block}
.tbar>i{display:block;height:100%;background:var(--success)}
.tbar.over>i{background:var(--work)}
.pills{display:flex;flex-wrap:wrap;gap:6px}
.pill{font-size:12px;color:var(--ink-faint);border:1px dashed var(--line);border-radius:var(--radius-full);
padding:3px 9px}
details.pill>summary{cursor:pointer;list-style:none}
details.pill>summary::-webkit-details-marker{display:none}
details.pill[open]{border-radius:var(--radius-md);flex-basis:100%}
details.pill ul{margin:6px 0 2px;padding:0;list-style:none;columns:2 260px}
details.pill li{padding:1px 0}
.accts{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(330px,100%),1fr));gap:10px;align-items:start}
.acct{padding:0}
.acct>summary{list-style:none;cursor:pointer;padding:12px 14px;display:grid;
grid-template-columns:minmax(0,1fr) auto;gap:6px 10px;align-items:center;border-radius:var(--radius-lg)}
.acct>summary:hover{background:var(--hover-overlay)}
.acct .nm{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acct .nm small{color:var(--ink-faint);font-weight:400;font-size:12px;margin-left:4px}
.acct .hc{font-size:12px;color:var(--ink-muted);white-space:nowrap}
.win{grid-column:1/-1;display:grid;grid-template-columns:42px minmax(0,1fr) 44px auto;gap:8px;align-items:center;
font-size:12px;color:var(--ink-muted)}
.win .bar{width:auto}
.win .pc{text-align:right;color:var(--ink);font-variant-numeric:tabular-nums;font-weight:600}
.win time,.win .rs{color:var(--ink-faint);white-space:nowrap;font-size:11px}
.acct .body{padding:0 14px 12px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:14px;align-items:start}
.grp{display:grid;grid-template-columns:minmax(0,120px) minmax(0,1fr) 54px;gap:10px;align-items:center;font-size:13px;
margin:7px 0}
.grp>span:first-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.grp.done>span:first-child{color:var(--ink-muted)}
.stack{display:flex;height:8px;border-radius:var(--radius-full);overflow:hidden;background:var(--line)}
.stack i{display:block;height:100%}
.stack .d{background:var(--success)}.stack .f{background:var(--work)}
.grp .n{font-size:12px;color:var(--ink-muted);text-align:right;font-variant-numeric:tabular-nums}
.row{display:flex;gap:10px;align-items:baseline;font-size:13px;padding:6px 0;border-bottom:1px solid var(--line-subtle);
min-width:0}
.row:last-child{border-bottom:0}
.row time,.row .tag{font-size:11px;color:var(--ink-faint);flex:none;min-width:40px;font-variant-numeric:tabular-nums}
.row .x{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.row b{color:var(--success);font-weight:600;margin-right:4px}
.row code{font:11px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--ink-faint)}
.row .mini{flex:none;align-self:center}
.asks{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(380px,100%),1fr));gap:12px;align-items:start}
.ahead{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.ahead h3{margin:0;font-size:16px;font-weight:600;line-height:1.35}
.gst{font-size:11px;color:var(--ink-faint);text-transform:uppercase;letter-spacing:.06em}
.acount{font-size:13px;color:var(--ink-muted);margin:4px 0 8px}
.acount b{color:var(--ink);font-weight:600}
.tasks{list-style:none;margin:0;padding:0}
.task{padding:8px 0;border-top:1px solid var(--line-subtle);font-size:13px;min-width:0}
.tsum{line-height:1.4;overflow-wrap:break-word}
.tsum a{font-weight:600}
.st{display:inline-block;font-size:11px;font-weight:600;border-radius:var(--radius-full);padding:1px 8px;
margin-right:8px;vertical-align:1px;background:var(--surface-muted);color:var(--ink-muted);white-space:nowrap}
.st.working{background:color-mix(in oklch,var(--work) 22%,transparent);color:var(--ink)}
.st.you{background:var(--danger-soft);color:var(--danger)}
.st.blocked{background:var(--waiting-wash);color:var(--waiting)}
.st.review{background:color-mix(in oklch,oklch(0.62 0.13 250) 24%,transparent);color:var(--ink)}
.st.done{background:color-mix(in oklch,var(--success) 20%,transparent);color:var(--success)}
.tnow{color:var(--ink-muted);font-size:12px;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tmeta{color:var(--ink-faint);font-size:11px;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.h .card .sum{white-space:normal;overflow-wrap:break-word}
.wi{padding:8px 0;border-bottom:1px solid var(--line-subtle);font-size:13px;display:grid;
grid-template-columns:minmax(0,1fr) auto;gap:2px 10px;align-items:center}
.wi:last-child{border-bottom:0}
.wi .x{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.wi .x b{font-weight:600}
.wi .meta{grid-column:1/2;font-size:12px;color:var(--ink-muted);display:flex;gap:4px 10px;flex-wrap:wrap;min-width:0}
.wi .meta code{font:11px ui-monospace,SFMono-Regular,Menlo,monospace}
.wi .line{grid-column:1/2}
.wi .mini{grid-row:1;grid-column:2}
.tl .lane{display:grid;grid-template-columns:150px minmax(0,1fr);align-items:center;height:26px}
.lane .ln{font-size:12px;color:var(--ink-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
padding-right:8px}
.track{position:relative;height:10px;background:var(--surface-muted);border-radius:var(--radius-full)}
.seg{position:absolute;top:0;height:100%;border-radius:var(--radius-full);min-width:4px;background:var(--work)}
.seg.done{background:var(--success)}.seg.stop{background:var(--grey)}
.tick{position:absolute;top:-3px;width:3px;height:16px;margin-left:-1px;border-radius:2px;background:var(--tick)}
.now{position:absolute;top:-6px;bottom:-6px;width:2px;background:var(--waiting)}
.hours{display:grid;grid-template-columns:150px minmax(0,1fr);font-size:11px;color:var(--ink-faint);margin-top:6px}
.hours .axis{position:relative;height:14px}
.hours .axis span{position:absolute;transform:translateX(-50%);white-space:nowrap}
.hours .axis span.first{transform:none}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:11px;color:var(--ink-faint);margin-top:10px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:4px;vertical-align:-1px}
details.case{border-bottom:1px solid var(--line-subtle);padding:6px 0}
details.case:last-of-type{border-bottom:0}
details.case>summary{cursor:pointer;list-style:none;display:flex;font-size:13px;min-width:0}
details.case>summary::-webkit-details-marker{display:none}
details.case>summary::before{content:"\\25B8";display:inline-block;margin-right:6px;color:var(--ink-faint);
transition:transform var(--duration-sm) var(--ease-out)}
details.case[open]>summary::before{transform:rotate(90deg)}
details.case>summary .x{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
details.case .stack{margin-top:8px}
.legend.steps{margin-top:6px}
.s0{background:var(--work)}.s1{background:var(--success)}.s2{background:var(--waiting)}.s3{background:var(--info)}
.s4{background:var(--grey)}
.row.failed b{color:var(--danger)}
#improve .cost,#improve .quality,#improve .bug{flex:none;margin-left:10px;font-size:12px;color:var(--ink-muted);
white-space:nowrap;font-variant-numeric:tabular-nums}
#improve .bug{color:var(--warning)}
#improve .row.over .x,#improve details.case.over>summary .x{color:var(--warning)}
#improve table.trend{width:100%;border-collapse:collapse;font-size:12px;font-variant-numeric:tabular-nums}
#improve table.trend th,#improve table.trend td{text-align:left;padding:4px 8px 4px 0;
border-bottom:1px solid var(--line-subtle)}
#improve table.trend th{color:var(--ink-faint);font-weight:600}
footer{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin-top:28px;font-size:12px;
color:var(--ink-faint)}
footer .mark{display:inline-flex;align-items:center;gap:6px;color:var(--ink-muted);font-weight:600}
footer .mark svg{width:16px;height:auto;fill:currentColor}
.toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);max-width:calc(100% - 32px);
padding:9px 14px;border-radius:var(--radius-md);font-size:13px;display:none;z-index:4;box-shadow:var(--elev-2)}
.toast.show{display:block}.toast.bad{color:var(--danger)}
.c-green{--c:var(--success)}.c-red{--c:var(--danger)}.c-unstable{--c:var(--warning)}.c-grey{--c:var(--grey)}
.c-planned{--c:var(--ink-faint)}.j-legend i{background:var(--c)}
.j-tree,.j-branch ol{list-style:none;margin:0;padding:0}
.j-tree{position:relative;margin:6px 0 14px}
.j-tree::before{content:"";position:absolute;left:50%;top:8px;bottom:8px;width:2px;margin-left:-1px;
background:var(--line)}
.j-row{position:relative;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,21rem) minmax(0,1fr);gap:16px;
align-items:start;margin:8px 0}
.j-row>.j-spot{grid-column:2;grid-row:1}.j-side{grid-row:1}.j-side.right{grid-column:3}.j-side.left{grid-column:1}
.j-spot{position:relative;display:flex;flex-direction:column;gap:2px;min-width:0;padding:8px 10px;border-radius:12px;
background:var(--surface-raised);border:1px solid var(--line);border-left:4px solid var(--c);box-shadow:var(--elev-1)}
.j-spot.c-planned{border-style:dashed;border-left-style:dashed;box-shadow:none}
.j-go{color:var(--ink);text-decoration:none;font-size:14px;overflow-wrap:anywhere}
a.j-go:hover b,a.j-go:focus-visible b{text-decoration:underline}
.j-dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--c);margin-right:6px}
.j-meta{font-size:12px;color:var(--ink-muted);overflow-wrap:anywhere}
.j-why{font-size:12px;color:var(--ink-faint)}
.j-more{align-self:flex-start;font-size:12px;margin-top:2px}
.j-branch{padding:8px;border:1px dashed var(--line);border-radius:14px}
.j-branch ol{display:flex;flex-direction:column;gap:6px}
.j-head{margin:0 0 6px;font-size:12px;color:var(--ink-muted)}
@media (max-width:700px){main{padding:0 16px 20px}header{top:6px}.tl .lane,.hours{grid-template-columns:92px
minmax(0,1fr)}.grp{grid-template-columns:minmax(0,96px) minmax(0,1fr) 46px}.bar{width:56px}
.hours .axis span.alt{display:none}.h{grid-template-columns:auto minmax(0,1fr) auto}.h .m{display:none}
.j-tree::before{left:7px}.j-row{grid-template-columns:minmax(0,1fr);gap:6px;padding-left:20px}
.j-row>.j-spot,.j-side.right,.j-side.left{grid-column:1;grid-row:auto}.j-side{padding-left:14px}}
""".replace("@LIGHT@", LIGHT)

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
document.querySelectorAll('details[id]').forEach(function(d){if(d.id in open)d.open=open[d.id]});times();shown()}
function shown(){var t=document.documentElement.getAttribute('data-theme')||'system';
document.querySelectorAll('button[data-theme-pick]').forEach(function(b){
b.setAttribute('aria-pressed',String(b.getAttribute('data-theme-pick')===t))})}
function pick(t){var root=document.documentElement;
if(t==='light'||t==='dark')root.setAttribute('data-theme',t);else root.removeAttribute('data-theme');
try{if(t==='light'||t==='dark')localStorage.setItem('colony-theme',t);else localStorage.removeItem('colony-theme')}
catch(e){}shown()}
function refresh(){if(document.hidden)return;
fetch(location.pathname,{cache:'no-store'}).then(function(r){if(!r.ok)throw r.status;return r.text()})
.then(function(t){swap(t);document.body.classList.remove('off')})
.catch(function(){document.body.classList.add('off')})}
function toast(text,bad){var t=document.getElementById('toast');t.textContent=text;
t.className='toast glass show'+(bad?' bad':'');clearTimeout(toast.t);
toast.t=setTimeout(function(){t.className='toast glass'},3600)}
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
function focusOn(name){if(!name)return;
post({do:'focus',name:name}).then(function(j){toast(j.said)}).catch(function(e){toast(e.message,true)})}
function bring(el){focusOn(el.getAttribute('data-focus'))}
function copy(text){if(navigator.clipboard&&window.isSecureContext)return navigator.clipboard.writeText(text);
return new Promise(function(ok,no){var t=document.createElement('textarea');t.value=text;t.style.position='fixed';
t.style.opacity='0';document.body.appendChild(t);t.select();var done=document.execCommand('copy');t.remove();
done?ok():no(new Error('the browser would not copy'))})}
function again(b){b.disabled=true;post({do:'refresh'}).then(function(j){toast(j.said);refresh()})
.catch(function(e){toast(e.message,true)}).then(function(){b.disabled=false})}
document.addEventListener('click',function(ev){var b=ev.target.closest('button[data-act]');
if(b){ev.preventDefault();press(b);return}
var a=ev.target.closest('button[data-ask]');if(a){ev.preventDefault();ev.stopPropagation();
copy(a.getAttribute('data-ask')).then(function(){toast('Copied a prompt about '+a.getAttribute('data-what')+
': paste it into a Claude session')}).catch(function(e){toast(e.message,true)});return}
var o=ev.target.closest('button[data-open]');if(o){ev.preventDefault();focusOn(o.getAttribute('data-open'));return}
var m=ev.target.closest('button[data-theme-pick]');if(m){ev.preventDefault();pick(m.getAttribute('data-theme-pick'));
return}
var r=ev.target.closest('button#again');if(r){ev.preventDefault();again(r);return}
if(ev.target.closest('a,summary,button'))return;var f=ev.target.closest('[data-focus]');if(f)bring(f)});
document.addEventListener('keydown',function(ev){if(ev.key!=='Enter'&&ev.key!==' ')return;
var f=ev.target.closest&&ev.target.closest('[data-focus]');if(f&&f===ev.target){ev.preventDefault();bring(f)}});
times();shown();setInterval(refresh,%d);
document.addEventListener('visibilitychange',function(){if(!document.hidden)refresh()});
})();
""" % (REFRESH * 1000)

# Runs in the head before the style, so a remembered theme is on <html> before the first paint and nothing flashes.
THEME_FIRST = ("try{var t=localStorage.getItem('colony-theme');"
               "if(t==='light'||t==='dark')document.documentElement.setAttribute('data-theme',t)}catch(e){}")

_SUN = ('<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 '
        '1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>')
_MOON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z"/></svg>'
_SCREEN = ('<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2"/>'
           '<path d="M8 20h8M12 16v4"/></svg>')
# The header's theme switch. The server can't see the choice, so every button starts unpressed and the script presses
# the one that matches <html> on load and after each refresh swaps the page in.
THEME_SWITCH = ('<div class="theme" role="group" aria-label="Colour theme">'
                + "".join(f'<button type="button" data-theme-pick="{key}" aria-pressed="false" title="{tip}">{icon}'
                          f'<span>{word}</span></button>'
                          for key, word, tip, icon in (("system", "System", "Follow the system setting", _SCREEN),
                                                       ("light", "Light", "Always light", _SUN),
                                                       ("dark", "Dark", "Always dark", _MOON)))
                + "</div>")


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


def ask_button(prompt: str, what: str) -> str:
    """The "Ask about this" button: it copies a ready prompt on this item to the clipboard, in the browser alone."""
    if not prompt:
        return ""
    return (f'<button class="mini" type="button" data-ask="{e(prompt)}" data-what="{e(what)}" title="Copy a prompt '
            f'about {e(what)} to paste into a Claude session">Ask about this</button>')


def open_button(name: str, focus: bool) -> str:
    """A session's Open button: it brings its cmux workspace to the front (POST /act, do focus), or shows why not."""
    if focus:
        return (f'<button class="mini" type="button" data-open="{e(name)}" title="Focus {e(name)}\'s cmux workspace">'
                "Open</button>")
    return ('<button class="mini" type="button" disabled title="No cmux workspace is known for it on this computer">'
            "Open</button>")


def facts_html(facts: list[tuple[str, str]]) -> str:
    rows = "".join(f"<dt>{e(label)}</dt><dd>{link(words, words) if words.startswith('https://') else e(words)}</dd>"
                   for label, words in facts if words)
    return f'<dl class="kv">{rows}</dl>' if rows else ""


def need_html(need: Need, now: float) -> str:
    waited = f" · {ago(need.at, now)} waiting" if need.at and need.at < now - 59 else ""
    ref = link(need.ref, need.link) if need.link else e(need.ref)
    head = f'<div class="k">{e(need.kind)} · {ref}{e(waited)}</div><h3>{e(need.title)}</h3>'
    who = " · ".join(part for part in (e(need.who), link(need.link_text, need.link) if need.link else
                                       e(need.link_text)) if part)
    if need.note:
        who = " · ".join(part for part in (who, e(need.note)) if part)
    default = dict(need.details).get("Your default", "")
    body = (f'<div class="def-line">Your default: <b>{e(default)}</b></div>' if default else "")
    body += (f'<div class="opts">{"".join(button(c) for c in need.choices)}'
             f'{ask_button(need.ask, need.ref)}</div>') if need.choices or need.ask else ""
    if need.details:
        body += (f'<details class="facts" id="need-{e(need.ref)}"><summary>Details</summary>'
                 f"{facts_html(need.details)}</details>")
    return (f'<div class="need{" stuck" if need.stuck else ""}">{head}'
            + (f'<div class="who">{who}</div>' if who else "") + f"{body}</div>")


def row_html(row: Row, repo: str, read_only: bool = False) -> str:
    """A helper inside its lead's tile: what its card does in plain words, its note for that card after `now:`, and
    its card number and account in small grey text, in full on hover."""
    if row.card:
        first = f'<b>{link(row.title or f"card #{row.card}", issue_url(repo, row.card))}</b>'
        if row.summary and row.predicted:  # the card's plain summary beside its estimate, so the estimate can be judged
            first += f'<span class="plain" title="{e(row.summary)}">{e(row.summary)}</span>'
        now = f"now: {row.line or 'starting'}"
    else:
        first = "no card" if row.state != "stuck" else "stuck on a prompt"
        now = row.line
    meta = " · ".join(part for part in (f"#{row.card}" if row.card else "", row.account) if part)
    under = f'<span class="line" title="{e(now)}">{e(now)}</span>' if now else ""
    small = f'<span class="tmeta" title="{e(meta)}">{e(meta)}</span>' if meta else ""
    card = f'<span class="card"><span class="sum">{first}</span>{under}{small}</span>'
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
            f'{e(row.state)}"></span>{e(row.name)}</span>{card}{meter}'
            f'{"" if read_only else open_button(row.name, row.focus)}</div>')


def tile_html(tile: Tile, repo: str, read_only: bool = False) -> str:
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
    rows = (f'<div class="helpers">{"".join(row_html(r, repo, read_only) for r in tile.rows)}</div>' if tile.rows
            else "")
    action = open_button(tile.lead, tile.focus) if tile.state != "unseen" and not read_only else ""
    return (f'<div class="lead{" gone" if gone else ""}" data-focus="{e(tile.lead) if tile.focus else ""}"{hint}>'
            f'<div class="top"><div class="big" style="--p:{p:.0f};--q:{q:.0f}" title="{e(tip)}"><span>{center}'
            f'</span></div><div class="who"><div class="t"><span class="dot {e(dot)}"></span>{e(tile.label)}</div>'
            f'<div class="s">{e(tile.words)}</div></div>{action}</div>{rows}</div>')


def window_html(label: str, pair: tuple[float, float | None] | None, level: str, now: float) -> str:
    """One usage window as a bar with its percent and its reset."""
    if pair is None:
        return f'<div class="win"><span>{e(label)}</span><span class="bar none"></span><span class="pc">–</span></div>'
    used, resets = pair
    tone = level if level in ("stale", "none") else ("full" if used >= 100 else "warn" if used >= WARN_AT else "ok")
    return (f'<div class="win"><span>{e(label)}</span><span class="bar {tone}"><i style="width:'
            f'{min(100.0, used):.0f}%"></i></span><span class="pc">{used:g}%</span>'
            + (f'<span class="rs">resets {stamp(resets, now)}</span>' if resets else '<span class="rs"></span>')
            + "</div>")


def accounts_html(accounts: list, now: float) -> str:
    """A card per account: its windows and helpers at a glance, its forecast and the rest when it is opened."""
    from colony import watch

    cards = []
    for a in accounts:
        if a.here:
            windows = window_html("5 h", a.five, a.level, now) + window_html("week", a.week, a.level, now)
        else:
            windows = ('<div class="win"><span class="rs" style="grid-column:1/-1">its folder is on another computer'
                       "</span></div>")
        facts = [("Person", a.person), ("Helpers on it", ", ".join(a.helpers) or "none"),
                 ("Cap", f"{a.cap} busy helpers" if a.cap else ""), ("Forecast", a.forecast),
                 ("Reading", "" if a.read_age is None else f"read {watch.minutes(a.read_age)} ago"),
                 ("Billing", a.billing.removeprefix("billing: ")),
                 ("Reserved", "yes, used only with --account" if a.reserved else "")]
        level = {"ok": "ok", "warn": "warn", "full": "full"}.get(a.level, "off")
        cards.append(
            f'<details class="acct" id="acct-{e(a.name)}"><summary><span class="nm"><span class="dot {level}"></span>'
            f'{e(a.name)}' + (f"<small>{e(a.person)}</small>" if a.person else "")
            + f'</span><span class="hc">helpers {len(a.helpers)}/{a.cap} <span class="chev"></span></span>{windows}'
            f'</summary><div class="body">{facts_html(facts)}{ask_button(a.ask, a.name)}</div></details>')
    body = "".join(cards) or '<div class="empty">No account in the pool.</div>'
    return (f'<section id="accounts"><h2>Accounts <span class="n">· {len(accounts)}</span></h2>'
            f'<div class="accts">{body}</div></section>')


def item_row(item: Item, now: float) -> str:
    """A Done card or a commit as one line, linked."""
    when = stamp(item.at, now) if item.at else '<span class="tag"></span>'
    text = link(f"{item.ref} {item.title}", item.link) if not SHA.fullmatch(item.ref) else \
        f'<code>{link(item.ref, item.link)}</code> {e(item.title)}'
    return f'<div class="row">{when}<span class="x" title="{e(item.title)}">{text}</span></div>'


def work_item(item: Item) -> str:
    """A card in progress or to do: its link and title, its builder, branch and last line, and Ask about this."""
    dot = f'<span class="dot {e(item.state)}"></span>' if item.state else ""
    meta = []
    if item.who:
        meta.append(e(item.who))
    if item.branch:
        meta.append(f"<code>{link(item.branch, item.branch_link)}</code>")
    if item.note and item.note not in ("To do", "In progress"):
        meta.append(e(item.note))
    return (f'<div class="wi"><span class="x" title="{e(item.title)}">{dot}{link(item.ref, item.link)} '
            f"<b>{e(item.title)}</b></span>{ask_button(item.ask, item.ref)}"
            + (f'<span class="meta">{" · ".join(meta)}</span>' if meta else "")
            + (f'<span class="line" title="{e(item.line)}">{e(item.line)}</span>' if item.line else "") + "</div>")


def folded(items: list[str], ident: str, shown: int = LIST_SHOWN) -> str:
    """The first `shown` lines, and the rest under "+n more"."""
    body = "".join(items[:shown])
    if len(items) > shown:
        body += (f'<details class="more" id="{ident}"><summary>+{len(items) - shown} more</summary>'
                 f'{"".join(items[shown:])}</details>')
    return body


def older(items: list[Item], ident: str) -> str:
    """The cards no live session holds, folded under "Older, no one on it (N)"."""
    if not items:
        return ""
    return (f'<details class="more" id="{ident}"><summary>Older, no one on it ({len(items)})</summary>'
            f'{"".join(work_item(i) for i in items)}</details>')


def asked_html(asks: list[Ask]) -> str:
    """What you asked for: a panel per task group of the viewer's plan, its goal, its tasks done in words, its
    estimate, and a row per task: its summary, its state in words and colour, its `now:` note, and its card number,
    helper, computer and account in small grey text, in full on hover."""
    if not asks:
        return ""

    def task(t: Task) -> str:
        meta = " · ".join(t.meta)
        note = (f'<div class="tnow" title="{e(t.note)}">now: {e(t.note or "starting")}</div>'
                if t.now and (t.note or t.state != "review") else "")
        return (f'<li class="task {e(t.state)}"><div class="tsum"><span class="st {e(t.state)}">{e(t.words)}</span>'
                f'{link(t.summary, t.link)}</div>{note}'
                + (f'<div class="tmeta" title="{e(meta)}">{e(meta)}</div>' if meta else "") + "</li>")

    panels = []
    for a in asks:
        count = (f"{a.done} of {a.total} task{'s' if a.total != 1 else ''} done" if a.total else "no tasks yet")
        state = "" if a.state == "running" else f'<span class="gst">{e(a.state)}</span>'
        tasks = "".join(task(t) for t in a.tasks)
        panels.append(f'<div class="ask box" title="{e(a.name)}"><div class="ahead"><h3>{e(a.goal)}</h3>{state}</div>'
                      f'<div class="acount"><b>{e(count)}</b> · {e(a.estimate)}</div>'
                      + (f'<ul class="tasks">{tasks}</ul>' if tasks else "") + "</div>")
    return (f'<section id="asked"><h2>What you asked for <span class="n">· {len(asks)} task group'
            f'{"s" if len(asks) != 1 else ""}</span></h2><div class="asks">{"".join(panels)}</div></section>')


def work_html(view: View) -> str:
    """Work: what is done (today's merges, the newest Done cards, the newest commits), what is in progress, and what
    is planned (the To do cards and the future-work ideas), each linked to GitHub."""
    now = view.now
    done = f'<section class="box" id="merged"><h2>Done</h2>{merged_html(view.merges, now)}'
    if view.done:
        done += f'<h3 class="sub">Cards done</h3>{"".join(item_row(i, now) for i in view.done)}'
    if view.commits:
        done += (f'<details class="more" id="commits"><summary>{len(view.commits)} newest commits on '
                 f'{e(view.commits[0].note.removeprefix("origin/"))}</summary>'
                 f'{"".join(item_row(i, now) for i in view.commits)}</details>')
    progress = folded([work_item(i) for i in view.progress], "progress-more") or \
        '<div class="empty">No live helper is on a card.</div>'
    progress += older(view.older_progress, "progress-older")
    planned = folded([work_item(i) for i in view.todo], "todo-more") or \
        '<div class="empty">No To do card of a live lead.</div>'
    planned += older(view.older_todo, "todo-older")
    if view.ideas:
        rows = [f'<div class="row"><span class="x" title="{e(i.text)}">{link(i.text, i.link)}</span></div>'
                for i in view.ideas]
        planned += (f'<h3 class="sub">{link("Future-work ideas", view.ideas_link)}</h3>'
                    f'{folded(rows, "ideas-more", 4)}')
    return (f'<section id="work"><h2>Work</h2><div class="cols">{done}</section>'
            f'<section class="box" id="progress"><h2>In progress <span class="n">· {len(view.progress)}</span></h2>'
            f'{progress}</section><section class="box" id="planned"><h2>Planned <span class="n">· {len(view.todo)}'
            f'</span></h2>{planned}</section></div></section>')


def machine_name(machine: Machine) -> str:
    """A computer's name with whose it is, once the viewer is known: "Zerzar (yours)", "Buraks-MacBook-Pro (Burak)"."""
    from colony import cycle

    if machine.yours:
        return f"{machine.name} (yours)"
    return f"{machine.name} ({cycle.person_title(machine.owner)})" if machine.owner else machine.name


def others_html(others: list[tuple[str, list[Machine]]], repo: str) -> str:
    """Others: each other person's leads and helpers, what they work on, on their computers, read-only: no button
    answers, approves or brings anything up, and none of their decisions shows."""
    from colony import cycle

    if not others:
        return ""
    people = "".join(f'<h3 class="sub">{e(cycle.person_title(person) if person else "Someone else")}</h3>'
                     f'<div class="floor">{"".join(machine_html(m, repo) for m in machines)}</div>'
                     for person, machines in others)
    return (f'<section id="others"><h2>Others <span class="n">· read-only</span></h2>{people}</section>')


def machine_html(machine: Machine, repo: str) -> str:
    stats = []
    if machine.load is not None:
        stats.append(f'<span class="mstat">load <span class="bar{" over" if machine.busy else ""}"><i style="width:'
                     f'{machine.load:.0f}%"></i></span></span>')
    if machine.cap:
        stats.append(f'<span class="mstat">helpers {machine.used}/{machine.cap} <span class="bar'
                     f'{" over" if machine.used > machine.cap else ""}"><i style="width:'
                     f'{min(100.0, machine.used / machine.cap * 100):.0f}%"></i></span></span>')
    body = (f'<div class="leads">{"".join(tile_html(t, repo, machine.read_only) for t in machine.tiles)}</div>'
            if machine.tiles else '<div class="empty">Nothing runs here now.</div>')
    return (f'<div class="machine" style="--n:{max(1, min(4, len(machine.tiles)))}"><div class="mhead">'
            f'<span class="name">{e(machine_name(machine))}</span>'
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
    return (f'<h3 class="sub">Merged today · {len(merges)}</h3>'
            f'{body or "<div class=empty>Nothing merged since 00:00.</div>"}')


def decided_html(items: list[Decided], now: float) -> str:
    rows = "".join(f'<div class="row">{stamp(d.at, now)}<span class="x" title="{e(d.question)}"><b>'
                   f"{link(d.ref, d.link)}</b>{e(d.words)}</span></div>" for d in items[:DECIDED_SHOWN])
    return (f'<section class="box" id="decided"><h2>You decided <span class="n">· {DECIDED_HOURS} h</span></h2>'
            f'{rows or "<div class=empty>Nothing in the last day.</div>"}</section>')


def improve_html(shown, repo: str, now: float) -> str:
    """Improve: what `colony improve` prints (improve.report). The cards running or waiting past their prediction
    now; each finished card's time against its expected, any Colony bug its overrun logged, its quality and its
    tokens, a click opening its steps as one bar; Colony's overhead; each round's top causes; and the trend by cause,
    the one table `colony improve` prints (improve.Trend)."""
    from colony import cycle, improve

    took = cycle.duration_text

    def task_html(task) -> str:
        named = f"#{task.card} " if task.card is not None else ""  # a task logged with no card links nowhere
        words = (f"{named}{task.tier}: {took(task.minutes)}, expected {took(task.expected)}"
                 f", ideal {took(task.ideal)}")
        title = link(words, issue_url(repo, task.card))
        extra = "".join(f'<span class="bug">Colony bug: {e(cause)}</span>' for cause in task.bugs)
        extra += f'<span class="quality">{e(improve.quality_words(task.quality))}</span>'
        extra += f'<span class="cost">tokens {e(task.tokens)}</span>'
        over = " over" if task.bugs else ""
        steps = [(name, task.steps[name]) for name in improve.STEPS if task.steps.get(name)]
        total = sum(m for _, m in steps)
        if not total:
            return f'<div class="row{over}"><span class="x">{title}</span>{extra}</div>'
        bar = "".join(f'<i class="s{i % 5}" style="width:{m / total * 100:.1f}%" title="{e(w)}: {e(took(m))}"></i>'
                      for i, (w, m) in enumerate(steps))
        key = "".join(f'<span><i class="s{i % 5}"></i>{e(w)} {e(took(m))}</span>' for i, (w, m) in enumerate(steps))
        return (f'<details class="case{over}"><summary><span class="x">{title}</span>{extra}</summary>'
                f'<div class="stack">{bar}</div><div class="legend steps">{key}</div></details>')

    def stuck(label: str, bugs: list[dict]) -> str:
        said = "; ".join(improve.stuck_words(b) for b in bugs)
        return f'<div class="row failed"><span class="x"><b>{e(label)}</b> {e(said)}</span></div>'

    def round_html(r) -> str:
        when = "now" if r.open else clock(r.at, now)
        name = "since the last round" if r.open else (r.label or "a round")
        count = f"{r.bugs} bug{'s' if r.bugs != 1 else ''}"
        return (f'<div class="row"><span class="tag">{e(when)}</span><span class="x"><b>{e(name)}</b> · {count}: '
                f'{e(improve.round_words(r))}</span></div>')

    body = ""
    if shown.late:
        body += stuck("Running past it now:", shown.late)
    if shown.waiting:
        body += stuck("Waiting past it since done:", shown.waiting)
    if shown.tasks:
        body += f'<h3 class="sub">Cards · the last {len(shown.tasks)}</h3>' + "".join(task_html(t) for t in shown.tasks)
        body += (f'<div class="legend">Past {shown.factor:g} times its expected time a card is a Colony bug, while it '
                 "runs too. Quality: the review's open count, the fix rounds, a failed walk and a reopen or revert "
                 "after merge. Tokens: as the card's task recorded them at its done line, measured in its helper's "
                 "Claude Code transcripts on this computer as colony stats counts them, else its prediction line's. Colony has no real per-token price, so it shows no cost.</div>")
    if shown.overhead:
        said = ", ".join(f"{step} {took(m)}" for step, m in shown.overhead.items())
        body += f'<div class="legend">Colony\'s overhead, expected above ideal a task: {e(said)}.</div>'
    if shown.rounds:
        body += ('<h3 class="sub">Rounds · top causes</h3>' + "".join(round_html(r) for r in shown.rounds))
    if shown.trend is not None:
        head = "".join(f"<th>{e(cell)}</th>" for cell in shown.trend.head)
        rows = "".join("<tr>" + "".join(f"<td>{e(cell)}</td>" for cell in row) + "</tr>" for row in shown.trend.rows)
        body += (f'<h3 class="sub">Trend by cause</h3><div class="legend">{e(shown.trend.intro())}</div>'
                 f'<table class="trend"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>')
    return f'<section class="box" id="improve"><h2>Improve</h2>{body}</section>'


def spot_html(spot: Spot) -> str:
    """One step: a click on its name opens it signed in, in a new tab, and a line says its colour, the date and
    commit of its last check, and its last walk and look; a step with no link says why instead."""
    checks = f"{spot.checks} check{'s' if spot.checks != 1 else ''}"
    title = f'<i class="j-dot"></i><b>{e(spot.name or spot.id)}</b>, {checks}'
    if spot.link:
        head = (f'<a class="j-go" href="{e(spot.link)}" rel="noreferrer" target="_blank" '
                f'title="Open {e(spot.id)} signed in">{title}</a>')
    else:
        head = f'<span class="j-go" title="{e(spot.id)}">{title}</span>'
    when = time.strftime("%Y-%m-%d", time.localtime(spot.at)) if spot.at else "never checked"
    colour = "" if spot.colour == "grey" and not spot.at else COLOUR_WORDS.get(spot.colour, spot.colour)
    meta = " · ".join(part for part in (colour, when, spot.commit,
                                        f"walk {spot.walk or '–'}", f"look {spot.look or '–'}") if part)
    body = f'{head}<span class="j-meta">{e(meta)}</span>'
    if spot.why:
        body += f'<span class="j-why">No link: {e(spot.why)}</span>'
    if spot.more:
        body += f'<a class="j-more" href="{e(spot.more_link)}" rel="noreferrer" target="_blank">{e(spot.more)}</a>'
    if spot.shot:
        shot = "/journeys/shot?" + urllib.parse.urlencode({"step": spot.id})
        body += f'<a class="j-more" href="{e(shot)}" rel="noreferrer" target="_blank">Screenshot</a>'
    return f'<div class="j-spot c-{e(spot.colour)}" id="step-{e(spot.id)}">{body}</div>'


def trail_html(trail: Trail, names: dict[str, str]) -> str:
    """A journey as a tree: its steps down the middle, each branch beside the step it leaves at, on the right and the
    left in turn, saying the step it returns to. A phone stacks each branch under its step."""
    rows, side = [], 0
    for spot in trail.spots:
        beside = ""
        for branch in trail.branches.get(spot.id, []):
            back = f" · back at {names.get(branch.returns_to, branch.returns_to)}" if branch.returns_to else ""
            steps = "".join(f"<li>{spot_html(s)}</li>" for s in branch.spots)
            beside += (f'<div class="j-side {"left" if side % 2 else "right"}"><div class="j-branch"><p class="j-head">'
                       f'<b>{e(branch.name)}</b>{e(back)}</p><ol>{steps}</ol></div></div>')
            side += 1
        rows.append(f'<li class="j-row">{spot_html(spot)}{beside}</li>')
    return f'<ol class="j-tree">{"".join(rows)}</ol>'


def journeys_html(trees: list[Trail], note: str) -> str:
    """The Journeys view: each journey's tree, its count of steps by colour, and what each colour means."""
    if note:
        return f'<section class="box" id="journeys"><h2>Journeys</h2><div class="empty">{e(note)}.</div></section>'
    spots = [s for trail in trees for s in [*trail.spots, *(s for branches in trail.branches.values()
                                                             for branch in branches for s in branch.spots)]]
    names = {s.id: s.name or s.id for s in spots}
    counted = {colour: sum(s.colour == colour for s in spots) for colour in COLOUR_WORDS}
    count = " · ".join(f"{n} {colour}" for colour, n in counted.items() if n)
    body = ""
    for trail in trees:
        where = (f" · leaves at {names.get(trail.leaves_at, trail.leaves_at)}" if trail.leaves_at else "")
        body += f'<h3 class="sub">{e(trail.name)}{e(where)}</h3>{trail_html(trail, names)}'
    legend = "".join(f'<span><i class="c-{colour}"></i>{e(words)}</span>' for colour, words in COLOUR_WORDS.items())
    return (f'<section class="box" id="journeys"><h2>Journeys <span class="n">· {len(spots)} steps · {e(count)}'
            f'</span></h2>{body}<div class="legend j-legend">{legend}<span>A click on a step opens it signed in'
            "</span></div></section>")


def ring_words(ring: Ring) -> str:
    """What an account's ring says beside it: full, stale, no reading, or its week's percent."""
    if ring.level in ("full", "none") or ring.percent is None:
        return {"full": "full", "stale": "stale"}.get(ring.level, "no reading")
    return "stale" if ring.level == "stale" else f"{ring.percent:g}%"


def render(view: View) -> str:
    """The page's HTML, every text escaped: the header, a line to Needs you when something waits, the sessions per
    computer, the accounts, Needs you, Work, today's lanes, then the plan and the decisions of the last day."""
    now, repo = view.now, view.repo
    where = " · ".join(part for part in (repo.rsplit("/", 1)[-1], view.branch) if part)
    gauges = "".join(
        f'<div class="gauge" title="{e(r.tip)}"><div class="ring {e(r.level)}" style="--p:'
        f'{0 if r.percent is None else min(100.0, r.percent):.0f}"></div><b>{e(r.name)}</b> '
        f'{e(ring_words(r))}</div>'
        for r in view.rings)
    read = (f'<span class="chip" title="GitHub is read at most once a minute, or on Refresh">GitHub '
            f'{stamp(view.github_at, now)}</span>' if view.github_at else "")
    parts = [f'<header class="glass"><div class="logo">{logo()}Colony</div>'
             + (f'<span class="chip" title="{e(repo)}">{e(where)}</span>' if where else "")
             + f'<span class="chip">v{e(view.version)}</span><span class="chip live"><b>live</b> · '
             f'{stamp(now, now)}</span>{read}<span class="spacer"></span>'
             + (f'<div class="gauges" title="Each account\'s use this week">{gauges}</div>' if gauges else "")
             + THEME_SWITCH
             + '<button class="mini" id="again" type="button" title="Read GitHub now">Refresh</button></header>']
    if view.notes:
        parts.append(f'<div class="notes">{e(". ".join(view.notes))}.</div>')
    if view.merge_yes:
        parts.append(f'<div class="notes yes" title="Set with colony merges, or given with colony approve merge, which '
                     f'colony approve --revoke ends">'
                     f'{e(". ".join(view.merge_yes))}.</div>')
    if view.needs:
        stuck = len([n for n in view.needs if n.stuck])
        count = len(view.needs)
        words = f"{count} thing{'s' if count != 1 else ''} wait{'' if count != 1 else 's'} on you" + (
            f", {stuck} session{'s' if stuck != 1 else ''} stuck on a prompt" if stuck else "")
        parts.append(f'<a class="banner{" stuck" if stuck else ""}" href="#needs">{e(words)} &#8595;</a>')
    parts.append(asked_html(view.asked))
    if view.journeys or view.journeys_note:
        parts.append(journeys_html(view.journeys, view.journeys_note))
    floor_html = "".join(machine_html(m, repo) for m in view.machines)
    parts.append(f'<section id="now"><h2>Sessions</h2><div class="floor">{floor_html}</div>')
    pills = [f'<span class="pill" title="{e(lead)}">{e(words)}</span>' for words, lead in view.pills]
    if view.gone:
        pills.append(f'<details class="pill" id="gone"><summary>+{len(view.gone)} gone helper'
                     f'{"s" if len(view.gone) != 1 else ""}</summary><ul>'
                     + "".join(f"<li>{e(line)}</li>" for line in view.gone) + "</ul></details>")
    parts.append(f'<div class="pills">{"".join(pills)}</div></section>')
    parts.append(others_html(view.others, repo))
    parts.append(accounts_html(view.accounts, now))
    if view.needs:
        parts.append(f'<section id="needs"><h2>Needs you <span class="n">· {len(view.needs)}</span></h2>'
                     f'<div class="needs">{"".join(need_html(n, now) for n in view.needs)}</div></section>')
    else:
        parts.append('<section class="calm" id="needs">Nothing waits on you.</section>')
    parts.append(work_html(view))
    parts.append(timeline_html(view))
    parts.append(f'<div class="cols">{plan_html(view.groups)}{decided_html(view.decided, now)}</div>')
    if view.improve:
        parts.append(improve_html(view.improve, repo, now))
    mark = f'<svg viewBox="-1 -1 228 180" aria-hidden="true"><path fill-rule="evenodd" d="{MONO_LOGO}"/></svg>'
    parts.append(f'<footer><a class="mark" href="https://puffincalendar.com" rel="noreferrer" target="_blank">{mark}'
                 f'Puffin Colony</a><a href="https://puffincalendar.com" rel="noreferrer" target="_blank">'
                 f"puffincalendar.com</a><span>· local on 127.0.0.1 · refreshes every {REFRESH} s · reads GitHub at "
                 f"most once a minute · no model calls</span></footer>")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light">'
            f'<meta name="colony-token" content="{e(view.token)}">'
            f"<title>{e(view.project)} · Colony</title><script>{THEME_FIRST}</script><style>{STYLE}</style></head>"
            "<body><main>"
            + "".join(parts) + '</main><div class="toast glass" id="toast" role="status"></div>'
            + f"<script>{SCRIPT}</script>"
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
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/journeys/output":
                step = urllib.parse.parse_qs(url.query).get("step", [""])[0]
                try:
                    self.answer(200, reader.output(step).encode(), "text/plain; charset=utf-8")
                except cli.ColonyError as e:
                    self.answer(404, str(e).encode(), "text/plain; charset=utf-8")
                return
            if url.path == "/journeys/shot":
                step = urllib.parse.parse_qs(url.query).get("step", [""])[0]
                try:
                    self.answer(200, reader.shot(step), "image/png")
                except cli.ColonyError as e:
                    self.answer(404, str(e).encode(), "text/plain; charset=utf-8")
                return
            if self.path not in ("/", "/index.html"):
                self.send_error(404)
                return
            self.answer(200, reader.html().encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            # Read a short body before any answer: a refusal that leaves it unread makes Windows reset the connection,
            # and the page would see an aborted request instead of the refusal. A body too long to read closes the
            # connection after the answer, so its unread bytes never reach the next request.
            body = self.rfile.read(length) if 0 < length <= BODY_MAX else b""
            if not 0 < length <= BODY_MAX:
                self.close_connection = True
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
            if not 0 < length <= BODY_MAX:
                self.json(413, {"error": "an action is a short JSON object"})
                return
            try:
                data = json.loads(body)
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
    """`colony dashboard [--port <n>] [--no-open] [--person <p>]`: serve the page, for --person else $COLONY_PERSON
    else the config's one person, until Ctrl+C."""
    from colony import decisions

    port = port_of(config, args.port)
    try:
        httpd = server(Reader(config, viewer=decisions.person_of(config, args)), port)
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
    p = sub.add_parser("dashboard", help="serve a local hub of the sessions, the accounts, what needs you, the work "
                                         "done, in progress and planned, at http://127.0.0.1:7777; Ctrl+C stops it",
                       description="Serve a local page at http://127.0.0.1:7777 ([dashboard] port) and open it in the "
                                   "browser: each computer with its leads and helpers (Open brings a session's cmux "
                                   "terminal up), each account's 5-hour and weekly use with its resets and forecast, "
                                   "what needs you with its details and buttons that answer it, the journey map as a "
                                   "tree whose steps open signed in, the work done, in "
                                   "progress and planned, today's timeline, the plan and recent decisions, every item "
                                   "linked to GitHub, refreshing every 30 seconds. Ask about this copies a ready "
                                   "prompt to paste into a Claude session. It runs in the foreground: stop it with "
                                   "Ctrl+C. It "
                                   "makes no model call, fetches no usage reading, and reads GitHub at most once a "
                                   "minute, or when you press Refresh.")
    p.add_argument("--port", type=int, help="the port on 127.0.0.1, instead of [dashboard] port (7777)")
    p.add_argument("--no-open", action="store_true", help="serve it without opening the browser")
    p.add_argument("--person", help="whose page it is: their sessions, waits and decisions, everyone else's read-only; "
                                    "else $COLONY_PERSON, else the one person the config names")
    p.set_defaults(run=command)
