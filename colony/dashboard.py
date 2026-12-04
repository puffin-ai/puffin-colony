"""The dashboard: `colony dashboard` serves a local, read-only hub of what needs the person, what the plan is, who
builds what on which computer and account, and what is done and left, at http://127.0.0.1:7777 ([dashboard] port),
and opens it in the browser. It runs only while the person keeps it running, in the foreground until Ctrl+C, and
stopping it changes nothing.

The page reads at a glance, most urgent first:
1. The header: the project, its repo and branch, the Colony version, and when the page was read.
2. Counts: what needs you, the leads and helpers live, the cards in flight and left, merged today, and queued.
3. Needs you: each stuck prompt, each decision that waits on the person (a question, a walk, a merge, with its
   options and default) and each drafted group that waits for their yes, one line each with its link and the command
   that answers it: stuck prompts first, then the rest oldest first (needs).
4. Leads: a card per lead with a live helper: its plan group and goal, its cards done, in flight and left, how long
   it has run, where it runs and how to open it, and each helper with its card, a short state (working, waiting,
   stuck, done, idle or gone), how long, its computer and account, and its helper agents. One grey line per lead with
   nothing live, and every helper gone more than GONE_AFTER folded into one "Gone (n)" line (building).
5. Computers and accounts as tiles: each computer's load and helpers against its cap as bars with the sessions it
   runs, and each account's 5h and week windows as bars with their reset in the viewer's own time and zone.
6. The plan: each plan's request and its groups with their state, lead and done-whens.
7. Decisions answered in the last DECIDED_HOURS, Done today and Queued: compact lists, newest first, with links.

What Colony keeps nothing for yet shows as "not tracked yet" (NOT_TRACKED), never a guess. Colour marks only what
needs action: one accent for "needs you" and "stuck", everything else neutral. The page follows the system's light or
dark theme, fits a phone without scrolling sideways, and every REFRESH seconds its script fetches the page again and
swaps the body in place, so nothing flashes.

It reads only what Colony already writes: the state folder (~/.colony/<project>/: pulses, intents, plans, the
decisions ledger, saved usage readings) and the team's status comments, the board and the merged pull requests on
GitHub. It makes no model call and fetches no usage reading (cli.NO_REFRESH_ENV), and reads GitHub at most once per
GITHUB_EVERY: one source per read, the stalest first, so each is at most len(SOURCES) minutes old. The team comes
from watch.team_now and the status page's own text from statuspage.render, folded at the bottom. Like the status
page, it shows no path on a computer, no command output and no secret.
"""
from __future__ import annotations

import html
import json
import os
import re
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
GONE_AFTER = 30 * 60  # seconds: a helper gone longer than this leaves its lead's card for the folded Gone line
DONE_SHOWN = 8  # the newest done items shown; the rest fold under "n more"
DECIDED_HOURS = 24  # the answered decisions shown are this recent
CARD = re.compile(r"#(\d+)")
SHORT = {"working": "working", "waiting": "waiting", "holding": "waiting", "limited": "waiting", "prompt": "stuck",
         "done": "done", "idle": "idle", "gone": "gone"}  # watch.standing's word, as the page says it
FLIGHT = ("In progress", "In review")  # the board's columns of cards being built
NOT_TRACKED = "not tracked yet"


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
    one GitHub call: {number, title, base, at}."""
    since = midnight(now)
    day = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d")
    out = wait.gh("pr", "list", "--repo", config["project"]["repo"], "--state", "merged", "--search",
                  f"merged:>={day}", "--json", "number,title,baseRefName,mergedAt", "--limit", str(MERGED_MAX))
    names = [str(b) for b in (config.get("safety") or {}).get("merge_into") or [] if not re.search(r"[*?\[]", str(b))]
    found = []
    for item in json.loads(out or "[]"):
        try:
            at = datetime.fromisoformat(str(item["mergedAt"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        if at >= since and (not names or item.get("baseRefName") in names):
            found.append({"number": item.get("number"), "title": str(item.get("title") or ""),
                          "base": str(item.get("baseRefName") or ""), "at": at})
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
class Need:
    """One thing that waits on the person: what kind, its words, a link, and how to answer it."""

    tag: str  # Stuck, Question, Walk, Merge, Approve or Draft
    title: str
    detail: str = ""
    link: str = ""
    how: str = ""  # what the person does, in words
    command: str = ""  # the command that answers it, shown as code
    at: float = 0.0  # when it began to wait
    stuck: bool = False
    options: list[str] = field(default_factory=list)


@dataclass
class Bar:
    """One bar: its label, how full in percent, the words beside it, and a reset time."""

    label: str
    percent: float | None
    value: str
    full: bool = False
    reset: float | None = None


@dataclass
class Tile:
    """A computer or an account, with its bars, a flag when it is past a limit, and the sessions it runs."""

    kind: str  # computer or account
    name: str
    sub: str = ""
    bars: list[Bar] = field(default_factory=list)
    flag: str = ""  # busy, full, stale, or ""
    out: float | None = None  # when its 5h window runs out before its reset, if it does
    sessions: list[str] = field(default_factory=list)


@dataclass
class Helper:
    """One helper as a line on a lead's card or in the Gone list."""

    name: str
    lead: str
    state: str  # a SHORT word
    age: str = ""  # how long in that state, such as 12 min
    card: int | None = None
    title: str = ""
    report: str = ""
    computer: str = ""
    account: str = ""
    agents: int = 0
    predicted: float | None = None  # its card's prediction, minutes
    taken: float | None = None  # its card's minutes so far


@dataclass
class Lead:
    """One live lead's card: its group, goal, cards, where it runs, and its helpers."""

    name: str
    group: str
    state: str
    helpers: list[Helper] = field(default_factory=list)
    goal: list[str] = field(default_factory=list)
    started: float | None = None
    done: int = 0
    flight: int = 0
    todo: int = 0
    computer: str = ""
    account: str = ""
    local: bool = False  # it runs on this computer, so `colony view` opens it
    board: bool = False  # the board was read, so no card on it means none
    agents: int = 0


@dataclass
class Item:
    """One line of a compact list."""

    text: str
    link: str = ""
    at: float | None = None
    detail: str = ""


@dataclass
class PlanGroup:
    name: str
    state: str  # draft, queued, running, done or planned
    lead: str = ""
    helpers: int = 0
    goal: list[str] = field(default_factory=list)


@dataclass
class Plan:
    owner: str
    request: str
    groups: list[PlanGroup] = field(default_factory=list)


@dataclass
class View:
    """What the page shows, gathered once per build."""

    project: str
    repo: str
    now: float
    needs: list[Need] = field(default_factory=list)
    tiles: list[Tile] = field(default_factory=list)
    leads: list[Lead] = field(default_factory=list)
    quiet: list[str] = field(default_factory=list)
    gone: list[Helper] = field(default_factory=list)
    done: list[Item] = field(default_factory=list)
    queued: list[Item] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    status_page: str = ""
    decided: list[Item] = field(default_factory=list)
    plans: list[Plan] = field(default_factory=list)
    counts: list[tuple[str, str]] = field(default_factory=list)
    branch: str = ""
    version: str = __version__


def issue_url(repo: str, number) -> str:
    return f"https://github.com/{repo}/issues/{number}" if repo and number else ""


def card_of(member, cards: dict) -> tuple[int | None, str]:
    """The card a member works on, from its why or its on, with the board's title when the board holds it."""
    found = CARD.search(f"{member.why} {member.on}")
    if not found:
        return None, ""
    number = int(found[1])
    return number, cards[number].title if number in cards else ""


def since_of(member, word: str) -> float:
    """When a member's state began: its prompt, its last sign when gone, else its intent, report or start."""
    if word == "prompt":
        return member.waiting_since
    if word == "gone":
        return member.seen
    return member.since or member.reported_at or member.started


def live_agents(member, now: float) -> int:
    """The helper agents a session runs now: unfinished, and moved within watch.AGENT_FRESH."""
    from colony import watch

    return len([a for a in member.agents if isinstance(a, dict)
                and now - float(a.get("last") or a.get("started") or 0) < watch.AGENT_FRESH])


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
        where = f" on {member.computer}" if member.computer and member.computer != here else ""
        found.append(Need("Stuck", f"{member.name} waits on a {member.waiting or 'permission'} prompt",
                          f"#{number} {title}".strip() if number else "", issue_url(repo, number),
                          f"Answer it in {member.name}'s window{where}", "" if where else f"{cli.NAME} view",
                          member.waiting_since, stuck=True))
    for item in ledger(config):
        if item.get("status") != decisions.PENDING:
            continue
        question, lead = str(item.get("question") or ""), str(item.get("lead") or "your lead")
        tag = ("Approve" if item.get("kind") == "gate" else "Merge" if re.search(r"\bmerg", question, re.I)
               else "Walk" if re.search(r"\bwalk", question, re.I) else "Question")
        issue = item.get("issue") if isinstance(item.get("issue"), int) else None
        found.append(Need(tag, question, f"Default: {item.get('default') or '-'} · asked by {lead} "
                          f"{decisions.age(item)}", issue_url(repo, issue),
                          f"Tell {lead}{' or answer on the issue' if issue else ''}; it records",
                          f"{cli.NAME} answer {item.get('id')} \"<your words>\"", float(item.get("at") or 0),
                          options=[str(o) for o in item.get("options") or [] if str(o).strip()]))
    for held in held_plans:
        owner = str(held.get("lead") or "")
        for g in held["groups"]:
            if g.get("draft") and not g.get("approved") and not g.get("done_at"):
                found.append(Need("Draft", f"The draft of group {g['name']} waits for your yes",
                                  f"In {owner}'s plan" if owner else "", "", f"Say yes to {owner or 'your lead'}; "
                                  "it records", f"{cli.NAME} plan approve {g['name']} \"<your words>\"",
                                  float(g.get("created") or held.get("created") or now)))  # no time: newest
    return sorted(found, key=lambda need: (not need.stuck, need.at))


def ledger(config: dict) -> list[dict]:
    from colony import decisions

    try:
        return decisions.read_ledger(config)["items"]
    except (OSError, ValueError, KeyError):
        return []


def decided(config: dict, now: float) -> list[Item]:
    """The decisions answered, decided alone or taken on their default in the last DECIDED_HOURS, newest first."""
    from colony import decisions

    items = []
    for item in ledger(config):
        if item.get("status") not in (decisions.ANSWERED, decisions.DECIDED, decisions.TOOK_DEFAULT):
            continue
        answer = item.get("answer") if isinstance(item.get("answer"), dict) else {}
        at = float(answer.get("at") or item.get("at") or 0)
        if now - at > DECIDED_HOURS * 3600:
            continue
        words = answer.get("words") or item.get("default") or ""
        items.append(Item(f"{item.get('id')} {item.get('question') or ''}", "", at,
                          f"{item.get('status')}: {words} · {item.get('lead') or ''}".rstrip(" ·")))
    return sorted(items, key=lambda i: -(i.at or 0))


def where_of(statuses: list) -> dict[str, tuple[str, str]]:
    """Each session's computer and account, from its status comment."""
    return {s.name: (s.computer, s.account) for s in statuses if getattr(s, "kind", "") in ("lead", "helper")}


def tiles(config: dict, team: dict, statuses: list, s, now: float) -> list[Tile]:
    """This computer and each live host with their load and helpers against their cap and the live sessions on it,
    then each account on this computer with its windows and resets: flagged busy or full past a limit, and stale
    past [pool] stale_minutes."""
    from colony import capacity, forecast, host, presence, watch

    found = []
    here, where = presence.computer(), where_of(statuses)
    helpers = sorted(m.name for m in team.values() if m.kind == "helper" and m.pulse
                     and now - m.pulse < watch.PULSE_FRESH)
    room = capacity.limits(config, running=len(helpers))
    mine = {"os": host.system(), "cores": room["cores"], "load": room["load"], "free_memory_gb": room["free_memory_gb"],
            "max_helpers": room["helpers"], "busy": room["busy"], "helpers": helpers}
    computers = [(here, mine)] + [(st.computer, st.host) for st in presence.hosts(presence.live(statuses, now))
                                  if st.computer and st.computer != here and st.host]
    for name, held in computers:
        cores, load = int(held.get("cores") or 0), held.get("load")
        used, cap = len(held.get("helpers") or []), int(held.get("max_helpers") or 0)
        load_bar = Bar("Load", None if load is None or not cores else min(100.0, load / cores * 100),
                       "unknown" if load is None else f"{load:.1f} on {cores or '?'} cores", bool(held.get("busy")))
        helper_bar = Bar("Helpers", min(100.0, used / cap * 100) if cap else (100.0 if used else 0.0),
                         f"{used} of {cap}", used > cap)
        memory = held.get("free_memory_gb")
        sub = ", ".join(part for part in (held.get("os") or "", "" if memory is None else f"{memory:.1f} GB free")
                        if part)
        flag = "busy" if held.get("busy") else ("full" if used > cap else "")
        sessions = []
        for m in sorted(team.values(), key=lambda m: (m.kind != "lead", m.name)):
            on = m.computer or (here if m.pulse else "")
            if m.kind in ("lead", "helper") and on == name and watch.standing(m, s, now, team)[0] != "gone":
                account = where.get(m.name, ("", ""))[1]
                sessions.append(m.name + (f" · {account}" if account else ""))
        found.append(Tile("computer", name, sub, [load_bar, helper_bar], flag, sessions=sessions))
    pool = capacity.policy(config)
    users: dict[str, int] = {}
    for m in team.values():
        account = where.get(m.name, ("", ""))[1]
        if account and m.kind in ("lead", "helper") and watch.standing(m, s, now, team)[0] != "gone":
            users[account] = users.get(account, 0) + 1
    for name in forecast.on_this_computer(config):
        windows = capacity.windows(config, name)
        live = [f"{users[name]} live session{'s' if users[name] != 1 else ''}"] if users.get(name) else []
        if not windows:
            found.append(Tile("account", name, "No reading", sessions=live))
            continue
        bars = [Bar(short, windows[w][0], f"{windows[w][0]:g}%", windows[w][0] >= pool.out_at,
                    windows[w][1].timestamp() if windows[w][1] else None)
                for w, short in cli.WINDOWS.items() if w in windows]
        age = capacity.reading_age(config, name, now)
        tile = Tile("account", name, "" if age is None else f"Read {cli.ago(age)} ago", bars, sessions=live)
        if capacity.stale(config, name, pool, now) is not None:
            tile.flag = "stale"
        else:
            tile.flag = "full" if any(bar.full for bar in bars) else ""
            five = forecast.outlook(config, name, "five_hour", None, now, pool)
            if five is not None and five.short and five.known_reset and five.out:
                tile.out = five.out
        found.append(tile)
    return found


def building(team: dict, cards: dict, held_plans: list[dict], s, now: float, statuses: list = ()) -> tuple[
        list[Lead], list[str], list[Helper]]:
    """A card per lead with a live helper, one grey line per lead with none, and every helper gone longer than
    GONE_AFTER for the folded Gone line. The leads are the started plan groups' first, then each live lead outside a
    plan, then the lead of any live helper not yet named."""
    from colony import presence, watch

    here, where = presence.computer(), where_of(list(statuses))
    live: dict[str, list[Helper]] = {}
    gone: list[Helper] = []
    for m in sorted(team.values(), key=lambda m: m.name):
        if m.kind != "helper" or m.name == m.lead:
            continue
        word = watch.standing(m, s, now, team)[0]
        began = since_of(m, word)
        number, title = card_of(m, cards)
        report = f"Last report {watch.minutes(now - m.reported_at)} ago: {m.report}" if m.reported_at else ""
        card = cards.get(number) if number else None
        line = Helper(m.name, m.lead, SHORT.get(word, word), watch.minutes(now - began) if began else "", number,
                      title, report, m.computer or (here if m.pulse else ""), where.get(m.name, ("", ""))[1],
                      live_agents(m, now), card.predicted if card else None, card.taken(now) if card else None)
        if word == "gone" and now - m.seen >= GONE_AFTER:
            gone.append(line)
        else:
            live.setdefault(m.lead, []).append(line)
    order: list[tuple[str, dict]] = []
    for held in held_plans:
        for group in held["groups"]:
            if group.get("started") and not group.get("done_at"):
                order.append((str(group.get("lead") or held.get("lead") or "").lower(), group))
    named = {lead for lead, _ in order}
    order += [(m.name, {}) for m in sorted(team.values(), key=lambda m: m.name) if m.kind == "lead"
              and m.name not in named and watch.standing(m, s, now, team)[0] != "gone"]
    named |= {lead for lead, _ in order}
    order += [(lead, {}) for lead in sorted(live) if lead not in named]
    leads, quiet = [], []
    for lead, group in order:
        member = team.get(lead)
        word = watch.standing(member, s, now, team)[0] if member else ""
        state = SHORT.get(word, word) if member else "not seen"
        helpers = live.pop(lead, [])
        mine = [c for c in cards.values() if lead and c.lead == lead]
        flight = len([c for c in mine if c.status in FLIGHT])
        if helpers:
            computer = (member.computer or (here if member.pulse else "")) if member else ""
            leads.append(Lead(lead or "no lead", str(group.get("name") or ""), state, helpers,
                              [str(d) for d in group.get("done") or []], float(group.get("started") or 0) or None,
                              len([c for c in mine if c.status == "Done"]), flight,
                              len([c for c in mine if c.status == "To do"]), computer,
                              where.get(lead, ("", ""))[1], local=bool(member and member.pulse),
                              agents=live_agents(member, now) if member else 0, board=bool(cards)))
            continue
        what = "lead gone" if state == "gone" else ("not seen" if state == "not seen" else "no live helper")
        what += f", {flight} card{'s' if flight != 1 else ''} in flight" if flight else ", no card"
        quiet.append(" · ".join(part for part in (lead or "no lead", str(group.get("name") or ""), what) if part))
    return leads, quiet, sorted(gone, key=lambda h: (h.lead, h.name))


def plan_view(held_plans: list[dict]) -> list[Plan]:
    """Each plan's request and its groups with their state, lead, helpers and done-whens."""
    found = []
    for held in held_plans:
        groups = []
        for g in held["groups"]:
            state = ("done" if g.get("done_at") else "running" if g.get("started") else
                     "draft" if g.get("draft") and not g.get("approved") else "queued" if g.get("queued") else "planned")
            groups.append(PlanGroup(str(g.get("name") or ""), state, str(g.get("lead") or ""),
                                    int(g.get("helpers") or 0), [str(d) for d in g.get("done") or []]))
        found.append(Plan(str(held.get("lead") or ""), str(held.get("request") or ""), groups))
    return found


def done_today(repo: str, merged: list[dict], held_plans: list[dict], now: float) -> list[Item]:
    """The pull requests merged and the plan groups done since 00:00, newest first."""
    since = midnight(now)
    items = [Item(f"#{pr['number']} {pr['title']}", f"https://github.com/{repo}/pull/{pr['number']}" if repo else "",
                  pr["at"], f"into {pr['base']}" if pr.get("base") else "") for pr in merged]
    for held in held_plans:
        items += [Item(f"Group {g['name']} done", "", float(g["done_at"]), f"{held.get('lead', '')}'s plan")
                  for g in held["groups"] if float(g.get("done_at") or 0) >= since]
    return sorted(items, key=lambda item: -(item.at or 0))


def queued(config: dict, held_plans: list[dict]) -> list[Item]:
    """The groups queued for a lead slot, newest first, each with its place and why (boot.queued_groups)."""
    from colony import boot, profile

    most = profile.load(config=config).value("team.max_leads", 3)
    items = []
    for held in held_plans:
        queue = boot.queued_groups(held)
        running = len([g for g in held["groups"] if g.get("started") and not g.get("done_at")])
        items += [Item(f"Group {g['name']}", "", float(g.get("queued") or 0) or None,
                       f"{held.get('lead', '')}'s plan, place {i} of {len(queue)}: waits for a lead slot, "
                       f"{running} of team.max_leads {most} running")
                  for i, g in enumerate(queue, 1)]
    return sorted(items, key=lambda item: -(item.at or 0))


def counts(view: View, team: dict, cards: dict, s, now: float) -> list[tuple[str, str]]:
    """The numbers at the top: what needs you, the leads and helpers live, the cards in flight and left, merged
    today, and queued."""
    from colony import watch

    alive = [m for m in team.values() if m.kind in ("lead", "helper") and watch.standing(m, s, now, team)[0] != "gone"]
    board = list(cards.values())
    return [("Needs you", str(len(view.needs))),
            ("Leads live", str(len([m for m in alive if m.kind == "lead"]))),
            ("Helpers live", str(len([m for m in alive if m.kind == "helper"]))),
            ("Cards in flight", str(len([c for c in board if c.status in FLIGHT])) if board else "-"),
            ("Cards to do", str(len([c for c in board if c.status == "To do"])) if board else "-"),
            ("Merged today", str(len([i for i in view.done if i.link]))),
            ("Queued", str(len(view.queued)))]


def clock(at: float) -> str:
    """A time of day on this computer's clock, such as 14:05."""
    return datetime.fromtimestamp(at).strftime("%H:%M")


class Reader:
    """Builds the page at most every REFRESH seconds, and only when asked, so an idle dashboard reads nothing. Each
    build reads at most one GitHub source, the stalest, and only when GITHUB_EVERY passed since the last."""

    def __init__(self, config: dict, clock=time.time) -> None:
        from colony import capacity

        os.environ[cli.NO_REFRESH_ENV] = "1"  # this process fetches no usage reading: it shows the saved ones
        capacity.HELD_ONLY = True
        self.config, self.clock = config, clock
        self.statuses: list = []
        self.cards: list = []
        self.merged: list[dict] = []
        self.read_at = {name: 0.0 for name in SOURCES}
        self.failed: dict[str, float] = {}  # the sources whose last reading failed, and when
        self.github_at = float("-inf")
        self.page, self.page_at = "", float("-inf")
        self.branch = branch()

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
        from colony import statuspage, watch

        self.github(now)
        s = watch.settings(self.config)
        team, _ = watch.team_now(self.config, now, (self.statuses, ""))
        held_plans = plans(self.config)
        cards = {card.number: card for card in self.cards}
        repo = self.config["project"]["repo"]
        notes = [f"GitHub's {SOURCES[name]} were not read at {clock(at)}, so the page shows the last good reading"
                 for name, at in sorted(self.failed.items())]
        notes += [f"GitHub's {words} are read within {len(SOURCES)} minutes" for name, words in SOURCES.items()
                  if not self.read_at[name]]
        leads, quiet, gone = building(team, cards, held_plans, s, now, self.statuses)
        view = View(self.config["project"]["name"], repo, now, needs(self.config, team, held_plans, cards, s, now),
                    tiles(self.config, team, self.statuses, s, now), leads, quiet, gone,
                    done_today(repo, self.merged, held_plans, now), queued(self.config, held_plans), notes,
                    statuspage.render(self.config, team, s, now, self.cards, None), decided(self.config, now),
                    plan_view(held_plans), branch=self.branch)
        view.counts = counts(view, team, cards, s, now)
        return view

    def html(self) -> str:
        now = self.clock()
        if now - self.page_at >= REFRESH:
            self.page, self.page_at = render(self.view(now)), now
        return self.page


# The page


STYLE = """
:root{--bg:#f6f7f9;--card:#fff;--text:#16181d;--muted:#5f6b7a;--faint:#8c96a3;--line:#e5e8ec;--track:#eceff3;
--fill:#7d8794;--strong:#16181d;--accent:#c2410c;--accent-line:#f4c9b0;--accent-soft:#fff6f1;--code:#f1f3f6;
color-scheme:light dark}
@media (prefers-color-scheme:dark){:root{--bg:#0e1014;--card:#16191f;--text:#e7e9ed;--muted:#a0a9b5;--faint:#6f7884;
--line:#252a32;--track:#232831;--fill:#7d8794;--strong:#e7e9ed;--accent:#fb923c;--accent-line:#5b3419;
--accent-soft:#1f1610;--code:#20242c}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);overflow-wrap:anywhere;
font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,Roboto,"Helvetica Neue",Arial,sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 16px 56px}
header{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:4px 16px;margin-bottom:20px}
h1{font-size:20px;font-weight:650;letter-spacing:-.01em;margin:0}
.meta,.notes p,.offline,footer{color:var(--muted);font-size:13px;margin:0}
footer{margin-top:40px;color:var(--faint)}
.notes{margin-bottom:12px}
.offline{display:none;max-width:1080px;margin:0 auto;padding:8px 16px 0}
body.off .offline{display:block}
section{margin-top:32px}
h2{display:flex;align-items:center;gap:8px;margin:0 0 12px;color:var(--muted);font-size:12.5px;font-weight:600;
letter-spacing:.06em;text-transform:uppercase}
.n{background:var(--track);border-radius:999px;padding:0 8px;font-size:12px;letter-spacing:0;color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;min-width:0}
a{color:inherit;text-decoration-color:var(--faint);text-underline-offset:2px}
a:hover{text-decoration-color:currentColor}
code{font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--code);border-radius:6px;
padding:1px 6px;overflow-wrap:anywhere;user-select:all;-webkit-user-select:all}
ol,ul{list-style:none;margin:0;padding:0}
.counts{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(120px,100%),1fr));gap:8px}
.count{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.count b{display:block;font-size:22px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.2}
.count span{color:var(--muted);font-size:12px}
.count.act{border-color:var(--accent-line);background:var(--accent-soft)}
.count.act b{color:var(--accent)}
.needs.on h2,.needs.on .n{color:var(--accent)}
.needs.on .card{border-color:var(--accent-line);background:var(--accent-soft)}
.calm{color:var(--muted);margin:0}
.need{padding:12px 0;border-top:1px solid var(--line)}
.need:first-child{border-top:0;padding-top:0}
.need:last-child{padding-bottom:0}
.need-title{font-weight:600}
.tag{display:inline-block;margin-right:8px;color:var(--muted);font-size:11px;font-weight:650;letter-spacing:.06em;
text-transform:uppercase}
.tag.act{color:var(--accent)}
.detail,.how{color:var(--muted);font-size:13.5px;margin-top:2px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(170px,100%),1fr));gap:12px}
.tile{padding:14px}
.head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:2px 8px}
.name{font-weight:600}
.kind{color:var(--faint);font-size:11px;letter-spacing:.06em;text-transform:uppercase}
.sub{color:var(--muted);font-size:12.5px;margin-top:2px}
.flag{border:1px solid var(--line);border-radius:999px;padding:0 7px;font-size:11px;font-weight:600;
letter-spacing:.04em;text-transform:uppercase}
.bar{margin-top:10px}
.bar-head{display:flex;justify-content:space-between;gap:6px;color:var(--muted);font-size:12.5px}
.bar-head b{color:var(--text);font-weight:600;font-variant-numeric:tabular-nums;text-align:right}
.track{display:flex;height:6px;margin-top:4px;background:var(--track);border-radius:999px;overflow:hidden}
.track i{display:block;height:100%;background:var(--fill)}
.track i.done{background:var(--strong)}
.bar.full .track i{background:var(--strong)}
.foot{color:var(--faint);font-size:12px;margin-top:3px}
.sessions{margin-top:10px;padding-top:8px;border-top:1px solid var(--line)}
.sessions li{color:var(--muted);font-size:12.5px}
.leads{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(320px,100%),1fr));gap:12px}
.group{color:var(--muted);font-size:13px}
.goal{color:var(--muted);font-size:13px;margin-top:4px}
.goal li{padding:2px 0}
.goal li::before{content:"\\2713  ";color:var(--faint)}
.helpers{margin-top:10px}
.helper{padding:8px 0;border-top:1px solid var(--line)}
.helper:last-child{padding-bottom:0}
.row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px}
.age{margin-left:auto;color:var(--faint);font-size:12.5px;font-variant-numeric:tabular-nums}
.what{color:var(--muted);font-size:13.5px;margin-top:2px;display:-webkit-box;-webkit-line-clamp:2;
-webkit-box-orient:vertical;overflow:hidden}
.small{color:var(--faint);font-size:12.5px;margin-top:2px}
.state{display:inline-flex;align-items:center;gap:6px;color:var(--muted);font-size:12.5px}
.state::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--faint)}
.state.working::before,.state.running::before{background:var(--strong)}
.state.waiting::before,.state.queued::before,.state.draft::before{background:none;box-shadow:inset 0 0 0 1.5px var(--fill)}
.state.stuck{color:var(--accent);font-weight:600}
.state.stuck::before{background:var(--accent)}
.quiet{margin-top:12px}
.quiet li{color:var(--faint);font-size:13.5px;padding:2px 0}
summary{cursor:pointer;color:var(--muted);font-size:13.5px;list-style:none;padding:2px 0}
summary::-webkit-details-marker{display:none}
summary::before{content:"\\25B8";display:inline-block;width:1.1em}
details[open]>summary::before{content:"\\25BE"}
.fold{margin-top:12px}
.fold ul,.fold pre{margin-top:6px}
.fold li{color:var(--faint);font-size:13.5px;padding:2px 0 2px 1.1em}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:0 24px}
.list li{display:flex;gap:12px;padding:8px 0;border-top:1px solid var(--line);font-size:14px}
.list li:first-child{border-top:0;padding-top:0}
.list .body{min-width:0;flex:1}
.list .when{color:var(--faint);font-size:12.5px;white-space:nowrap;font-variant-numeric:tabular-nums}
.list .detail{font-size:12.5px;margin-top:0}
.plan + .plan{margin-top:12px}
.plan .request{font-weight:600}
.empty{color:var(--faint);font-size:14px;margin:0}
.nt{color:var(--faint);font-style:italic}
pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;color:var(--muted);
font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
"""

SCRIPT = """
(function(){
function zone(at){var d=new Date(at*1000),now=new Date(),o={hour:'2-digit',minute:'2-digit',timeZoneName:'short'};
if(d.toDateString()!==now.toDateString())o.weekday='short';return d.toLocaleString([],o)}
function clock(at){var d=new Date(at*1000),o={hour:'2-digit',minute:'2-digit'};
if(d.toDateString()!==new Date().toDateString())o.weekday='short';return d.toLocaleString([],o)}
function times(){document.querySelectorAll('time[data-at]').forEach(function(t){var at=+t.getAttribute('data-at');
t.textContent=t.getAttribute('data-f')==='zone'?zone(at):clock(at)})}
function swap(text){var fresh=new DOMParser().parseFromString(text,'text/html').querySelector('main');
var old=document.querySelector('main');if(!fresh||!old)return;
var open={};document.querySelectorAll('details[id]').forEach(function(d){open[d.id]=d.open});
old.replaceWith(fresh);
document.querySelectorAll('details[id]').forEach(function(d){if(d.id in open)d.open=open[d.id]});times()}
function refresh(){if(document.hidden)return;
fetch(location.pathname,{cache:'no-store'}).then(function(r){if(!r.ok)throw r.status;return r.text()})
.then(function(t){swap(t);document.body.classList.remove('off')})
.catch(function(){document.body.classList.add('off')})}
times();setInterval(refresh,%d);
document.addEventListener('visibilitychange',function(){if(!document.hidden)refresh()});
})();
""" % (REFRESH * 1000)


def e(text) -> str:
    return html.escape(str(text))


def stamp(at: float, now: float, form: str = "clock") -> str:
    """A time the viewer's browser shows in its own clock: `zone` with its zone, and its weekday on another day. The
    text before the script runs: this computer's clock, or UTC for `zone` (forecast.clock)."""
    from colony import forecast

    iso = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    day = "" if midnight(now) <= at < midnight(now) + 86400 else datetime.fromtimestamp(at).strftime("%a ")
    text = forecast.clock(at, now) if form == "zone" else day + clock(at)
    return f'<time datetime="{iso}" data-at="{int(at)}" data-f="{form}">{e(text)}</time>'


def link(text: str, url: str) -> str:
    return f'<a href="{e(url)}" rel="noreferrer" target="_blank">{e(text)}</a>' if url else e(text)


def need_html(need: Need) -> str:
    tag = f'<span class="tag{" act" if need.stuck else ""}">{e(need.tag)}</span>'
    parts = [f'<li class="need{" stuck" if need.stuck else ""}"><div class="need-title">{tag}{link(need.title, need.link)}'
             "</div>"]
    if need.options:
        parts.append(f'<div class="detail">Options: {e(" · ".join(need.options))}</div>')
    if need.detail:
        parts.append(f'<div class="detail">{e(need.detail)}</div>')
    if need.how or need.command:
        parts.append(f'<div class="how">{e(need.how)}{" " if need.how and need.command else ""}'
                     f'{f"<code>{e(need.command)}</code>" if need.command else ""}</div>')
    return "".join(parts) + "</li>"


def bar_html(bar: Bar, now: float) -> str:
    width = 0.0 if bar.percent is None else max(0.0, min(100.0, bar.percent))
    foot = f'<div class="foot">resets {stamp(bar.reset, now, "zone")}</div>' if bar.reset else ""
    return (f'<div class="bar{" full" if bar.full else ""}"><div class="bar-head"><span>{e(bar.label)}</span>'
            f'<b>{e(bar.value)}</b></div><div class="track"><i style="width:{width:.0f}%"></i></div>{foot}</div>')


def tile_html(tile: Tile, now: float) -> str:
    flag = f'<span class="flag">{e(tile.flag)}</span>' if tile.flag else f'<span class="kind">{e(tile.kind)}</span>'
    out = f'<div class="foot">5h runs out near {stamp(tile.out, now, "zone")}</div>' if tile.out else ""
    sub = f'<div class="sub">{e(tile.sub)}</div>' if tile.sub else ""
    sessions = ""
    if tile.kind == "computer":
        sessions = ('<ul class="sessions">' + "".join(f"<li>{e(name)}</li>" for name in tile.sessions) + "</ul>"
                    if tile.sessions else '<div class="sessions small">No live session</div>')
    elif tile.sessions:
        sessions = f'<div class="small">{e(tile.sessions[0])}</div>'
    return (f'<div class="card tile {e(tile.kind)}"><div class="head"><span class="name">{e(tile.name)}</span>{flag}'
            f"</div>{sub}{''.join(bar_html(bar, now) for bar in tile.bars)}{out}{sessions}</div>")


def where_text(computer: str, account: str) -> str:
    return " · ".join(part for part in (computer, account) if part)


def helper_html(helper: Helper, repo: str) -> str:
    title = f' title="{e(helper.report)}"' if helper.report else ""
    what = ""
    if helper.card:
        what = f'<div class="what">{link(f"#{helper.card} {helper.title}".strip(), issue_url(repo, helper.card))}</div>'
    age = f'<span class="age">{e(helper.age)}</span>' if helper.age else ""
    small = [where_text(helper.computer, helper.account)]
    if helper.agents:
        small.append(f"{helper.agents} agent{'s' if helper.agents != 1 else ''}")
    if helper.taken is not None:
        small.append(f"{helper.taken:.0f} of {helper.predicted:g} min predicted" if helper.predicted
                     else f"{helper.taken:.0f} min on its card")
    small_text = " · ".join(part for part in small if part)
    return (f'<li class="helper"{title}><div class="row"><span class="name">{e(helper.name)}</span>'
            f'<span class="state {e(helper.state)}">{e(helper.state)}</span>{age}</div>{what}'
            + (f'<div class="small">{e(small_text)}</div>' if small_text else "") + "</li>")


def lead_html(lead: Lead, repo: str, now: float) -> str:
    from colony import watch

    group = f'<div class="group">{e(lead.group)}</div>' if lead.group else ""
    goal = (f'<details class="fold" id="goal-{e(lead.name)}"><summary>Done when ({len(lead.goal)})</summary>'
            '<ul class="goal">' + "".join(f"<li>{e(d)}</li>" for d in lead.goal) + "</ul></details>") if lead.goal else ""
    total = lead.done + lead.flight + lead.todo
    if total:
        cards = (f'<div class="bar"><div class="bar-head"><span>Cards</span><b>{lead.done} done · {lead.flight} in '
                 f'flight · {lead.todo} left</b></div><div class="track"><i class="done" style="width:'
                 f'{lead.done / total * 100:.0f}%"></i><i style="width:{lead.flight / total * 100:.0f}%"></i></div></div>')
    else:
        cards = '<div class="small">Cards: none on the board for this lead</div>' if lead.board else ""
    count = len(lead.helpers)
    facts = [f"{count} helper{'s' if count != 1 else ''}"]
    if lead.agents:
        facts.append(f"{lead.agents} agent{'s' if lead.agents != 1 else ''}")
    if lead.started:
        facts.append(f"started {stamp(lead.started, now)}, {e(watch.minutes(now - lead.started))} ago")
    if where := where_text(lead.computer, lead.account):
        facts.append(e(where))
    opener = (f'<div class="small">Open its window: <code>{e(cli.NAME)} view</code></div>' if lead.local else
              f'<div class="small">Open its window on {e(lead.computer)}: <span class="nt">no link, {NOT_TRACKED}'
              "</span></div>" if lead.computer else "")
    return (f'<div class="card lead"><div class="head"><span class="name">{e(lead.name)}</span>'
            f'<span class="state {e(lead.state)}">{e(lead.state)}</span></div>{group}'
            f'<div class="small">{" · ".join(facts)}</div>{goal}{cards}{opener}<ul class="helpers">'
            + "".join(helper_html(h, repo) for h in lead.helpers) + "</ul></div>")


def item_html(item: Item, now: float) -> str:
    when = f'<span class="when">{stamp(item.at, now)}</span>' if item.at else ""
    detail = f'<div class="detail">{e(item.detail)}</div>' if item.detail else ""
    return f'<li><div class="body">{link(item.text, item.link)}{detail}</div>{when}</li>'


REQUEST_SHOWN = 160  # characters of a plan's request shown before it folds


def plan_html(plan: Plan, index: int) -> str:
    """A plan's request, folded past REQUEST_SHOWN, and its groups: open ones listed, done ones folded. A group's
    done-whens are on its lead's card, so here it says only its lead and helpers."""
    def row(g: PlanGroup) -> str:
        detail = " · ".join(part for part in (f"lead {g.lead}" if g.lead else "",
                                              f"{g.helpers} helper{'s' if g.helpers != 1 else ''}" if g.helpers
                                              else "") if part)
        return (f'<li><div class="body"><span class="name">{e(g.name)}</span>'
                + (f'<div class="detail">{e(detail)}</div>' if detail else "")
                + f'</div><span class="state {e(g.state)}">{e(g.state)}</span></li>')

    words = plan.request or "A plan with no request saved"
    request = (f'<details class="fold" id="request-{index}"><summary>{e(words[:REQUEST_SHOWN].rstrip())}…</summary>'
               f"<p class=\"detail\">{e(words)}</p></details>" if len(words) > REQUEST_SHOWN
               else f'<div class="request">{e(words)}</div>')
    open_groups = [g for g in plan.groups if g.state != "done"]
    done = [g for g in plan.groups if g.state == "done"]
    body = f'<ul class="list">{"".join(row(g) for g in open_groups)}</ul>' if open_groups else ""
    if done:
        body += (f'<details class="fold" id="plan-done-{index}"><summary>Done ({len(done)})</summary>'
                 f'<ul class="list">{"".join(row(g) for g in done)}</ul></details>')
    return (f'<div class="card plan"><div class="small">{e(plan.owner)}</div>{request}'
            f'<div style="margin-top:10px">{body}</div></div>')


def section(ident: str, title: str, body: str, count: int | None = None) -> str:
    n = f' <span class="n">{count}</span>' if count else ""
    return f'<section id="{ident}"><h2>{e(title)}{n}</h2>{body}</section>'


def render(view: View) -> str:
    """The page's HTML, every text escaped."""
    now, repo = view.now, view.repo
    where = " · ".join(part for part in (repo, view.branch) if part)
    parts = [f'<header><h1>{e(view.project)}</h1><p class="meta">{e(where)}{" · " if where else ""}Colony '
             f"{e(view.version)} · updated {stamp(now, now)}</p></header>"]
    if view.notes:
        parts.append('<div class="notes">' + "".join(f"<p>{e(note)}.</p>" for note in view.notes) + "</div>")
    if view.counts:
        parts.append('<div class="counts">' + "".join(
            f'<div class="count{" act" if label == "Needs you" and value not in ("0", "-") else ""}"><b>{e(value)}</b>'
            f"<span>{e(label)}</span></div>" for label, value in view.counts) + "</div>")
    count = f'<span class="n">{len(view.needs)}</span>' if view.needs else ""
    body = (f'<ol>{"".join(need_html(need) for need in view.needs)}</ol>' if view.needs
            else '<p class="calm">Nothing waits on you.</p>')
    parts.append(f'<section class="needs{" on" if view.needs else ""}" id="needs"><h2>Needs you {count}</h2>'
                 f'<div class="card">{body}</div></section>')
    building_parts = []
    if view.leads:
        building_parts.append('<div class="leads">' + "".join(lead_html(lead, repo, now) for lead in view.leads)
                              + "</div>")
    elif not view.quiet:
        building_parts.append('<p class="empty">Nothing: no plan group runs and no lead is seen.</p>')
    if view.quiet:
        building_parts.append('<ul class="quiet">' + "".join(f"<li>{e(line)}</li>" for line in view.quiet) + "</ul>")
    if view.gone:
        lines = "".join(f"<li>{e(h.name)} · {e(h.lead or 'no lead')}"
                        + (f" · {link(f'#{h.card}', issue_url(repo, h.card))}" if h.card else "")
                        + (f" · no sign for {e(h.age)}" if h.age else "") + "</li>" for h in view.gone)
        building_parts.append(f'<details class="fold" id="gone"><summary>Gone ({len(view.gone)})</summary>'
                              f"<ul>{lines}</ul></details>")
    parts.append(section("building", "Leads building now", "".join(building_parts), len(view.leads)))
    if view.tiles:
        parts.append(section("power", "Computers and accounts", '<div class="tiles">'
                             + "".join(tile_html(tile, now) for tile in view.tiles) + "</div>"))
    if view.plans:
        parts.append(section("plan", "The plan", "".join(plan_html(plan, i) for i, plan in enumerate(view.plans))))
    done = "".join(item_html(item, now) for item in view.done[:DONE_SHOWN])
    if len(view.done) > DONE_SHOWN:
        done_more = "".join(item_html(item, now) for item in view.done[DONE_SHOWN:])
        done += (f'<li><details class="fold" id="done-more"><summary>{len(view.done) - DONE_SHOWN} more</summary>'
                 f'<ul class="list">{done_more}</ul></details></li>')
    decided_body = (f'<ul class="list">{"".join(item_html(i, now) for i in view.decided)}</ul>' if view.decided
                    else f'<p class="empty">None in the last {DECIDED_HOURS} h.</p>')
    parts.append('<div class="cols">'
                 + section("done", "Done today", f'<ul class="list">{done}</ul>' if view.done
                           else '<p class="empty">Nothing landed since 00:00.</p>', len(view.done))
                 + section("queued", "Queued", f'<ul class="list">{"".join(item_html(i, now) for i in view.queued)}'
                           "</ul>" if view.queued else '<p class="empty">No group is queued.</p>', len(view.queued))
                 + section("decided", "Decided", decided_body, len(view.decided)) + "</div>")
    if view.status_page:
        parts.append(f'<details class="fold" id="status-text"><summary>The status page</summary>'
                     f"<pre>{e(view.status_page)}</pre></details>")
    parts.append(f"<footer>Read-only and local: it changes nothing, and Ctrl+C where it runs stops it. It fetches "
                 f"itself every {REFRESH} s.</footer>")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">'
            f"<title>{e(view.project)} dashboard</title><style>{STYLE}</style></head><body>"
            '<p class="offline">The dashboard did not answer, so this is its last reading.</p><main>'
            + "".join(parts) + f"</main><script>{SCRIPT}</script></body></html>")


def server(reader: Reader, port: int) -> HTTPServer:
    """An HTTP server on 127.0.0.1 alone that answers GET / with the page, and refuses any other host name, so a web
    page elsewhere can't read it through a name that points here. The page's own script may fetch only this server."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            port = self.server.server_port
            if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.send_error(421, "Misdirected request")
                return
            if self.path not in ("/", "/index.html"):
                self.send_error(404)
                return
            body = reader.html().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                             "script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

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
    print(f"The dashboard runs at {url}, read-only. Stop it with Ctrl+C.")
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
    p = sub.add_parser("dashboard", help="serve a local read-only hub of what needs you, the plan, who builds what "
                                         "where, and what is done, at http://127.0.0.1:7777; Ctrl+C stops it",
                       description="Serve a local, read-only page at http://127.0.0.1:7777 ([dashboard] port): "
                                   "counts, Needs you first, a card per live lead with its plan group, cards and "
                                   "helpers, gone helpers folded, the computers and accounts as tiles, the plan, "
                                   "Done today, Queued and recent decisions, refreshing every 30 seconds, and open it "
                                   "in the browser. It runs in the foreground: stop it with Ctrl+C. It makes no model "
                                   "call, fetches no usage reading, and reads GitHub at most once a minute.")
    p.add_argument("--port", type=int, help="the port on 127.0.0.1, instead of [dashboard] port (7777)")
    p.add_argument("--no-open", action="store_true", help="serve it without opening the browser")
    p.set_defaults(run=command)
