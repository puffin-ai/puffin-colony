"""The dashboard: `colony dashboard` serves a local, read-only page of what is done, what is being built, and on which
account and computer, at http://127.0.0.1:7777 ([dashboard] port), and opens it in the browser. It runs only while
the person keeps it running, in the foreground until Ctrl+C, and stopping it changes nothing.

The page shows five sections, and reloads itself every REFRESH seconds:
1. Power: each account on this computer with its saved reading, how old it is and its forecast, and each computer
   with its load, cores, free memory and helpers against its cap, with a mark on anything past its limit.
2. Building now: each started plan group with its lead and helpers, each helper's card and last report, and the
   leads outside a plan with theirs.
3. Waits on you: the decisions that wait on the person and the drafted groups that wait for their yes.
4. Done today: pull requests merged into a `[safety] merge_into` branch, and plan groups marked done, since 00:00 here.
5. Queued: plan groups queued for a lead slot, and why.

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
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from colony import cli, wait

PORT = 7777
REFRESH = 30  # seconds: the page reloads itself this often, and is built again at most this often
GITHUB_EVERY = 60  # seconds: at most one GitHub reading this often
SOURCES = {"statuses": "status comments", "cards": "board cards", "merged": "merged pull requests"}  # what is read
# from GitHub, one per reading, the stalest first
IDLE_POLL = 5.0  # seconds the server sleeps between looks at a shutdown request: an idle server costs nothing
MERGED_MAX = 50
CARD = re.compile(r"#(\d+)")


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


@dataclass
class Row:
    """One line on the page, marked when something in it is past its limit."""

    text: str
    over: bool = False


@dataclass
class View:
    """What the page shows, gathered once per build."""

    project: str
    now: float
    power: list[Row] = field(default_factory=list)
    building: list[tuple[str, list[Row]]] = field(default_factory=list)
    waits: list[Row] = field(default_factory=list)
    done: list[Row] = field(default_factory=list)
    queued: list[Row] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    status_page: str = ""


def power(config: dict, team: dict, statuses: list, now: float) -> list[Row]:
    """Each account on this computer with its saved reading (forecast.account_lines), then this computer and each live
    host with their room (presence.room_line), marked past its limit: an account at [pool] out_at or with a stale
    reading, a computer busy or running more helpers than its cap."""
    from colony import capacity, forecast, host, presence, watch

    pool, rows = capacity.policy(config), []
    for name, line in zip(forecast.on_this_computer(config), forecast.account_lines(config, now)):
        found = capacity.windows(config, name)
        over = any(percent >= pool.out_at for percent, _ in found.values()) or \
            capacity.stale(config, name, pool, now) is not None
        rows.append(Row(f"Account {line}", over))
    here = presence.computer()
    helpers = sorted(m.name for m in team.values() if m.kind == "helper" and m.pulse
                     and now - m.pulse < watch.PULSE_FRESH)
    room = capacity.limits(config, running=len(helpers))
    mine = {"os": host.system(), "cores": room["cores"], "load": room["load"], "free_memory_gb": room["free_memory_gb"],
            "max_helpers": room["helpers"], "open_now": room["open_now"], "busy": room["busy"], "why": room["why"],
            "helpers": helpers}
    computers = [(here, mine)] + [(s.computer, s.host) for s in presence.hosts(presence.live(statuses, now))
                                  if s.computer and s.computer != here and s.host]
    for name, held in computers:
        over = bool(held.get("busy")) or len(held.get("helpers") or []) > int(held.get("max_helpers") or 0)
        rows.append(Row(f"Computer {name}: {presence.room_line(held)}", over))
    return rows


def helper_row(member, cards: dict, s, now: float, team: dict) -> Row:
    """A helper under its lead: what it does, its card with the card's title, and its last report."""
    from colony import watch

    word, detail = watch.standing(member, s, now, team)
    text = f"{member.name}: {word}"
    if (found := CARD.search(f"{member.why} {member.on}")) and int(found[1]) in cards:
        text += f" on #{found[1]} {cards[int(found[1])].title}"
    elif detail and detail != word:
        text += f", {detail}"
    if member.reported_at:
        text += f". Last report {watch.minutes(now - member.reported_at)} ago: {member.report}"
    return Row(text, word in ("gone", "prompt", "idle", "limited"))


def building(config: dict, team: dict, cards: dict, held_plans: list[dict], s, now: float) -> list[tuple[str, list[Row]]]:
    """Each started plan group not done with its lead and that lead's helpers, then each lead outside a plan."""
    from colony import watch

    found, shown = [], set()

    def helpers_of(lead: str) -> list[Row]:
        return [helper_row(m, cards, s, now, team) for m in sorted(team.values(), key=lambda m: m.name)
                if m.kind == "helper" and m.lead == lead and m.name != lead] or [Row("no helper seen")]

    for held in held_plans:
        for group in held["groups"]:
            if not group.get("started") or group.get("done_at"):
                continue
            lead = str(group.get("lead") or held.get("lead") or "").lower()
            shown.add(lead)
            found.append((f"{group['name']}, lead {lead or 'not named'}", helpers_of(lead)))
    for member in sorted(team.values(), key=lambda m: m.name):
        if member.kind == "lead" and member.name not in shown and watch.standing(member, s, now, team)[0] != "gone":
            found.append((f"{member.name}, outside a plan", helpers_of(member.name)))
    return found


def waits_on_you(config: dict, held_plans: list[dict]) -> list[Row]:
    """The decisions that wait on the person (decisions.pending_lines), and the drafted groups not yet approved."""
    from colony import decisions

    rows = [Row(line) for line in decisions.pending_lines(config)]
    for held in held_plans:
        rows += [Row(f"The draft of group {g['name']} in {held.get('lead', '')}'s plan waits for your yes")
                 for g in held["groups"] if g.get("draft") and not g.get("approved") and not g.get("done_at")]
    return rows


def done_today(merged: list[dict], held_plans: list[dict], now: float) -> list[Row]:
    since = midnight(now)
    rows = [Row(f"#{pr['number']} {pr['title']}, into {pr['base']} at {clock(pr['at'])}") for pr in merged]
    for held in held_plans:
        rows += [Row(f"Group {g['name']} of {held.get('lead', '')}'s plan, done at {clock(float(g['done_at']))}")
                 for g in held["groups"] if float(g.get("done_at") or 0) >= since]
    return rows


def queued(config: dict, held_plans: list[dict]) -> list[Row]:
    """The groups queued for a lead slot, each with its place and why (boot.queued_groups)."""
    from colony import boot, profile

    most = profile.load(config=config).value("team.max_leads", 3)
    rows = []
    for held in held_plans:
        queue = boot.queued_groups(held)
        running = len([g for g in held["groups"] if g.get("started") and not g.get("done_at")])
        rows += [Row(f"Group {g['name']} of {held.get('lead', '')}'s plan, place {i} of {len(queue)}: it waits for a "
                     f"lead slot, with {running} of team.max_leads {most} running")
                 for i, g in enumerate(queue, 1)]
    return rows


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
        notes = [f"GitHub's {SOURCES[name]} were not read at {clock(at)}, so the page shows the last good reading"
                 for name, at in sorted(self.failed.items())]
        notes += [f"GitHub's {words} are read within {len(SOURCES)} minutes" for name, words in SOURCES.items()
                  if not self.read_at[name]]
        return View(self.config["project"]["name"], now, power(self.config, team, self.statuses, now),
                    building(self.config, team, cards, held_plans, s, now), waits_on_you(self.config, held_plans),
                    done_today(self.merged, held_plans, now), queued(self.config, held_plans), notes,
                    statuspage.render(self.config, team, s, now, self.cards, None))

    def html(self) -> str:
        now = self.clock()
        if now - self.page_at >= REFRESH:
            self.page, self.page_at = render(self.view(now)), now
        return self.page


STYLE = """body{font:15px/1.45 system-ui,sans-serif;margin:0 auto;max-width:960px;padding:16px;color:#1d1d1f;
background:#fff}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:24px 0 8px}h3{font-size:15px;margin:12px 0
4px}ul{margin:0;padding-left:20px}li{margin:2px 0}.over{color:#b00020;font-weight:600}.over::before{content:"\\26A0  "}
.quiet,.note{color:#6e6e73}pre{white-space:pre-wrap;font-size:13px}@media (prefers-color-scheme:dark){body{color:#f5f5f7;
background:#1c1c1e}.over{color:#ff6b6b}.quiet,.note{color:#a1a1a6}}"""


def rows_html(rows: list[Row], empty: str) -> str:
    if not rows:
        return f'<p class="quiet">{html.escape(empty)}</p>'
    items = "".join(f'<li{" class=over" if row.over else ""}>{html.escape(row.text)}</li>' for row in rows)
    return f"<ul>{items}</ul>"


def render(view: View) -> str:
    """The page's HTML, every text escaped."""
    stamp = datetime.fromtimestamp(view.now).strftime("%Y-%m-%d %H:%M")
    parts = [f"<h1>{html.escape(view.project)}: dashboard</h1>",
             f'<p class="quiet">Read at {stamp}; it reloads every {REFRESH} seconds. Read-only: stop it with Ctrl+C '
             "where it runs.</p>"]
    parts += [f'<p class="note">{html.escape(note)}.</p>' for note in view.notes]
    parts += ["<h2>Power</h2>", rows_html(view.power, "No account or computer read.")]
    parts.append("<h2>Building now</h2>")
    if not view.building:
        parts.append('<p class="quiet">Nothing: no plan group runs and no lead is seen.</p>')
    for title, rows in view.building:
        parts += [f"<h3>{html.escape(title)}</h3>", rows_html(rows, "")]
    parts += ["<h2>Waits on you</h2>", rows_html(view.waits, "Nothing waits on you."),
              "<h2>Done today</h2>", rows_html(view.done, "Nothing landed since 00:00."),
              "<h2>Queued</h2>", rows_html(view.queued, "No group is queued.")]
    if view.status_page:
        parts.append(f"<details><summary>The status page</summary><pre>{html.escape(view.status_page)}</pre>"
                     "</details>")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="{REFRESH}">'
            f"<title>{html.escape(view.project)} dashboard</title><style>{STYLE}</style></head><body>"
            + "".join(parts) + "</body></html>")


def server(reader: Reader, port: int) -> HTTPServer:
    """An HTTP server on 127.0.0.1 alone that answers GET / with the page, and refuses any other host name, so a web
    page elsewhere can't read it through a name that points here."""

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
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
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
    p = sub.add_parser("dashboard", help="serve a local read-only page of what is done, building and on which account "
                                         "at http://127.0.0.1:7777; Ctrl+C stops it",
                       description="Serve a local, read-only page at http://127.0.0.1:7777 ([dashboard] port) with "
                                   "Power, Building now, Waits on you, Done today and Queued, reloading every 30 "
                                   "seconds, and open it in the browser. It runs in the foreground: stop it with "
                                   "Ctrl+C. It makes no model call, fetches no usage reading, and reads GitHub at "
                                   "most once a minute.")
    p.add_argument("--port", type=int, help="the port on 127.0.0.1, instead of [dashboard] port (7777)")
    p.add_argument("--no-open", action="store_true", help="serve it without opening the browser")
    p.set_defaults(run=command)
