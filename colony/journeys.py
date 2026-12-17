"""`colony journeys check`: read a project's journey map and check it.

The map is a folder of Markdown pages, `[journeys] dir` in .colony/colony.toml, `journeys/` by default. Each page holds
one or more fenced ```toml blocks, and every block with a `[[steps]]` table is one journey: its `journey` name, a
branch's `leaves_at` and `returns_to`, an optional `gate`, and its steps, each with its checks. docs/journeys.md states
the format, the fields and the settings.

The check fails, naming the file and the step, on a block that is no valid TOML, a field of the wrong kind, a duplicate
id, a `branches`, `uses`, `leaves_at` or `returns_to` id the map lacks, a new step reusing a retired id, a `by` path
that is no file, and a `by` whose file matches no `[journeys.runners]` glob. With `[journeys] routes` set it also fails
on route drift: a route the command prints that no step's `route` covers and no `unmapped` entry names, and a built
step's `route` the command no longer prints.

A card names the steps it changes on a `Steps:` line, or writes `Steps: none`. `colony card new` and `colony take`
refuse an id the map lacks (refuse_unknown), and `colony fast-check` notes each step a branch changes that its card's
line does not name (unnamed_lines). A step counts as changed when a changed file matches its `files` or one of its
checks' test files, or is a file its checks' runs executed (run_checks records them, attach_recorded reads them), or
when it `uses` a changed step (changed_steps). All of it needs `[journeys] dir` set and a map
in it; every other project sees no change.

`colony journeys run` runs the `by` tests of chosen steps through `[journeys.runners]` and keeps each check's last
RUNS_KEPT results beside the checks ledger (run_checks), and `colony journeys show` prints each step's state from them
(verdict, row). `colony fast-check` runs the checks of the steps its card names (card_runs), and `colony batch` those of
every step its cards name. A batch's walker walks the paths through its changed steps, each from the persona standing
at the step before (walk_text), and each step keeps its last walk and the person's last look (record_walks). Python
3.11+ standard library only.
"""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import http.client
import json
import re
import shlex
import subprocess
import tempfile
import time
import tomllib
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from colony import cli, portable

DEFAULT_DIR = "journeys"
STATUSES = ("built", "planned", "retired")
GATES = ("block", "warn")  # a journey gates a release unless it says warn
BY_WORDS = ("walk", "look")  # a persona walk, or the person's own look; anything else is a test, `path::name`
FENCE = "```"
JOURNEY_KEYS = {"journey": str, "leaves_at": str, "returns_to": str, "gate": str, "steps": list, "unmapped": list}
STEP_KEYS = {"id": str, "name": str, "status": str, "user_does": str, "screen_shows": str, "branches": list,
             "uses": list, "route": str, "start_as": str, "files": list, "shot": bool, "checks": list}
CHECK_KEYS = {"says": str, "runs_as": str, "by": str}
UNMAPPED_KEYS = {"route": str, "why": str}
ROUTES_TIMEOUT = 120  # seconds the `[journeys] routes` command may take
PROBE_TIMEOUT = 5  # seconds `journeys check` waits on the persona page


@dataclass
class Settings:
    """`[journeys]`: the map's folder, the route command, the sign-in link pattern, the app's local address, a
    runner per test path glob, and whether counted runs are shared through origin."""
    dir: str = DEFAULT_DIR
    routes: str = ""
    sign_in: str = ""
    app: str = ""
    runners: dict[str, str] = field(default_factory=dict)
    share: bool = True  # push this computer's counted runs to origin (publish); false keeps them local


@dataclass
class Check:
    """One check the user sees: what it says, the persona it runs as, and what proves it."""
    says: str
    runs_as: str = ""
    by: str = ""

    @property
    def test_path(self) -> str:
        """The file a test `by` names, `path` of `path::name`; empty for a walk, a look or no `by` yet."""
        if not self.by or self.by in BY_WORDS:
            return ""
        return self.by.split("::", 1)[0].strip()

    @property
    def test_name(self) -> str:
        """The test a test `by` names, `name` of `path::name`; empty when it names a file alone."""
        return self.by.split("::", 1)[1].strip() if self.test_path and "::" in self.by else ""


@dataclass
class Step:
    """One step of a journey, with where it was read from."""
    id: str
    journey: str
    path: str
    line: int
    name: str = ""
    status: str = "built"
    user_does: str = ""
    screen_shows: str = ""
    branches: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)
    route: str = ""
    start_as: str = ""
    files: list[str] = field(default_factory=list)
    shot: bool = False
    checks: list[Check] = field(default_factory=list)
    recorded: frozenset[str] = frozenset()  # the repo files its checks' latest counted runs executed

    @property
    def inputs(self) -> list[str]:
        """The step's declared globs: its `files` and the test file of each of its checks, since a change to a test
        expires its evidence just as a change to the screen does. The files its checks ran are `recorded`."""
        return self.files + [check.test_path for check in self.checks if check.test_path]

    @property
    def declared_only(self) -> bool:
        """Whether no run of its checks recorded what it executed, so its map is only what the page declares."""
        return not self.recorded

    def covers(self, path: str) -> bool:
        """Whether a repo path is one of the step's inputs: a declared glob matches it, or a run executed it."""
        return path in self.recorded or any(matches(path, glob) for glob in self.inputs)


@dataclass
class Journey:
    """One journey: the trunk, or a branch that leaves the map at `leaves_at` and comes back at `returns_to`."""
    name: str
    path: str
    line: int
    leaves_at: str = ""
    returns_to: str = ""
    gate: str = "block"
    steps: list[Step] = field(default_factory=list)

    @property
    def is_branch(self) -> bool:
        return bool(self.leaves_at or self.returns_to)

    def order(self) -> list[Step]:
        """The steps in the order a walk meets them, from the map's edges: each step after every step whose `branches`
        lead to it from the first step, inside this journey, and steps that come out even in the page's order. A
        fallback, such as Skip on an early step, so waits for the steps the main path takes first. An edge
        back to a step the path already passed, a loop such as Back, orders nothing. A step no branch reaches follows
        in the page's order."""
        by_id = {step.id: step for step in self.steps}
        place = {step.id: n for n, step in enumerate(self.steps)}
        edges: dict[str, list[str]] = {}
        open_: set[str] = set()

        def follow(step: Step) -> None:
            edges[step.id] = []
            open_.add(step.id)
            for to in step.branches:
                if to in by_id and to not in open_:  # an edge into a step the path is still in loops back
                    edges[step.id].append(to)
                    if to not in edges:
                        follow(by_id[to])
            open_.discard(step.id)

        if self.steps:
            follow(self.steps[0])
        into = Counter(to for outs in edges.values() for to in outs)
        ready, met = [self.steps[0].id] if self.steps else [], []
        while ready:
            ready.sort(key=place.__getitem__)
            met.append(ready.pop(0))
            for to in edges[met[-1]]:
                into[to] -= 1
                if not into[to]:
                    ready.append(to)
        return [*(by_id[i] for i in met), *(step for step in self.steps if step.id not in edges)]


@dataclass
class Unmapped:
    """A route no user path needs, from a map page's `unmapped` list, with why."""
    route: str
    why: str
    path: str
    line: int


@dataclass
class Problem:
    """One thing the check fails on: the file, its line (0 for none), the step, journey or route, and what is wrong."""
    path: str
    line: int
    where: str
    message: str

    def __str__(self) -> str:
        at = f"{self.path}:{self.line}" if self.line else self.path
        return f"{at}: {self.where}: {self.message}"


def read_settings(config: dict) -> Settings:
    """Read `[journeys]` from colony.toml."""
    table = config.get("journeys", {})
    if not isinstance(table, dict):
        raise cli.ColonyError("[journeys] must be a table")
    known = {"dir", "routes", "sign_in", "app", "runners", "share"}
    if unknown := sorted(set(table) - known):
        raise cli.ColonyError(f"[journeys] has no key {unknown[0]!r}: the keys are {', '.join(sorted(known))}")
    for key in ("dir", "routes", "sign_in", "app"):
        if not isinstance(table.get(key, ""), str):
            raise cli.ColonyError(f"[journeys] {key} must be a string")
    if not isinstance(table.get("share", True), bool):
        raise cli.ColonyError("[journeys] share must be true or false")
    runners = table.get("runners", {})
    if not isinstance(runners, dict) or not all(isinstance(v, str) for v in runners.values()):
        raise cli.ColonyError("[journeys.runners] maps a path glob to a command, such as "
                              "\"apps/web/**/*.test.tsx\" = \"npx vitest run {path} -t {name} --reporter=verbose\"")
    folder = table.get("dir", DEFAULT_DIR).strip().rstrip("/")
    if not folder:
        raise cli.ColonyError("[journeys] dir must name a folder, such as \"journeys\"")
    sign_in, app = table.get("sign_in", ""), table.get("app", "")
    if sign_in and app and (why := host_mismatch(sign_in, app, "app is at")):
        raise cli.ColonyError(f"[journeys] {why}")
    return Settings(dir=folder, routes=table.get("routes", ""), sign_in=sign_in, app=app, runners=dict(runners),
                    share=table.get("share", True))


def host_of(link: str) -> str:
    """A link's host name without its port: the part a browser keys a cookie by."""
    return (urllib.parse.urlsplit(link).hostname or "").lower()


def host_mismatch(sign_in: str, other: str, what: str) -> str:
    """Why the sign-in link `sign_in` can't sign a browser in to the app at `other`, or "" when they share a host: the
    persona page sets its session cookie on its own host, and a browser sends it to no other, so `localhost` and
    `127.0.0.1` differ."""
    ours, theirs = host_of(sign_in), host_of(other)
    if not theirs or ours == theirs:
        return ""
    return (f"sign_in opens {ours} but the {what} {theirs}, so the session cookie never reaches the app: use "
            f"{theirs} in sign_in")


def probe_sign_in(settings: Settings, journeys: list[Journey]) -> str:
    """`journeys check`'s live look at the sign-in link: open it as the map's first `start_as` persona without
    following the redirect, and say why when its persona page sends the browser to another host (host_mismatch); ""
    when it shares the host or sends it nowhere, and a note starting `skipped` when the page doesn't answer."""
    step = next((s for journey in journeys for s in journey.steps if s.start_as), None)
    if not settings.sign_in or step is None:
        return ""
    link = sign_in_link(settings, step.start_as, step.route)
    parts = urllib.parse.urlsplit(link)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    try:
        connection = kind(parts.netloc, timeout=PROBE_TIMEOUT)
        connection.request("GET", parts.path + (f"?{parts.query}" if parts.query else ""))
        location = connection.getresponse().getheader("Location") or ""
        connection.close()
    except (OSError, http.client.HTTPException) as error:
        return f"skipped: {link} did not answer ({error})"
    if not location:
        return ""
    return host_mismatch(link, urllib.parse.urljoin(link, location), "persona page sends the browser to")


def matches(path: str, glob: str) -> bool:
    """Whether a repo path matches a glob, where `**/` also matches no folder at all."""
    return fnmatch.fnmatch(path, glob) or fnmatch.fnmatch(path, glob.replace("**/", ""))


def runner_for(settings: Settings, path: str) -> str:
    """The command `[journeys.runners]` gives the test file `path`, the first glob that matches; empty when none."""
    return next((command for glob, command in settings.runners.items() if matches(path, glob)), "")


def toml_blocks(text: str) -> list[tuple[int, str]]:
    """Each ```toml block of a page, with the line its first row stands on."""
    found, lines, start = [], text.splitlines(), None
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if start is None and stripped == FENCE + "toml":
            start = number + 1
        elif start is not None and stripped.startswith(FENCE):
            found.append((start, "\n".join(lines[start - 1:number - 1])))
            start = None
    return found


def _holds_steps(body: str) -> bool:
    return any(row.strip() == "[[steps]]" for row in body.splitlines())


def blocks(text: str) -> list[tuple[int, str]]:
    """Each ```toml block of a page that holds a `[[steps]]` table, with the line its first row stands on."""
    return [(start, body) for start, body in toml_blocks(text) if _holds_steps(body)]


def _kind_problems(table: dict, kinds: dict, path: str, line: int, where: str, what: str) -> list[Problem]:
    """A key the table's kind lacks, or a value of the wrong type; a list must hold strings, or tables for checks."""
    problems = []
    for key, value in table.items():
        if key not in kinds:
            problems.append(Problem(path, line, where, f"{what} has no field {key!r}: the fields are "
                                                       f"{', '.join(kinds)}"))
        elif not isinstance(value, kinds[key]):
            problems.append(Problem(path, line, where, f"{key} must be a {kinds[key].__name__}"))
        elif isinstance(value, list) and key not in ("checks", "steps", "unmapped") and not all(
                isinstance(v, str) for v in value):
            problems.append(Problem(path, line, where, f"{key} must list strings"))
    return problems


def read_block(path: str, start: int, body: str) -> tuple[Journey | None, list[Problem]]:
    """One journey from one ```toml block, and the problems its shape has. A step's line is its `[[steps]]` row."""
    try:
        data = tomllib.loads(body)
    except tomllib.TOMLDecodeError as e:
        at = re.search(r"at line (\d+)", str(e))  # tomllib counts the block's lines; the page's is start + it - 1
        return None, [Problem(path, start + int(at[1]) - 1 if at else start, "map", f"the toml block does not read: {e}")]
    name = data.get("journey")
    if not isinstance(name, str) or not name:
        return None, [Problem(path, start, "map", "the block names no `journey`")]
    problems = _kind_problems(data, JOURNEY_KEYS, path, start, name, "a journey")
    gate = data.get("gate", "block")
    if gate not in GATES:
        problems.append(Problem(path, start, name, f"gate must be {' or '.join(GATES)}, not {gate!r}"))
    journey = Journey(name, path, start, leaves_at=_text(data, "leaves_at"), returns_to=_text(data, "returns_to"),
                      gate=gate if gate in GATES else "block")
    rows = [start + i for i, row in enumerate(body.splitlines()) if row.strip() == "[[steps]]"]
    for raw, line in zip(data.get("steps", []) if isinstance(data.get("steps"), list) else [], rows):
        step, found = read_step(raw, name, path, line)
        problems += found
        if step:
            journey.steps.append(step)
    return journey, problems


def _text(table: dict, key: str) -> str:
    value = table.get(key, "")
    return value if isinstance(value, str) else ""


def _strings(table: dict, key: str) -> list[str]:
    value = table.get(key, [])
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def read_step(raw: dict, journey: str, path: str, line: int) -> tuple[Step | None, list[Problem]]:
    """One step from its `[[steps]]` table, and the problems its fields have."""
    step_id = raw.get("id")
    if not isinstance(step_id, str) or not step_id:
        return None, [Problem(path, line, journey, "a step has no `id`")]
    problems = _kind_problems(raw, STEP_KEYS, path, line, step_id, "a step")
    status = raw.get("status", "built")
    if status not in STATUSES:
        problems.append(Problem(path, line, step_id, f"status must be {', '.join(STATUSES)}, not {status!r}"))
    step = Step(step_id, journey, path, line, name=_text(raw, "name"), status=status if status in STATUSES else "built",
                user_does=_text(raw, "user_does"), screen_shows=_text(raw, "screen_shows"),
                branches=_strings(raw, "branches"), uses=_strings(raw, "uses"), route=_text(raw, "route"),
                start_as=_text(raw, "start_as"), files=_strings(raw, "files"), shot=raw.get("shot") is True)
    for check in raw.get("checks", []) if isinstance(raw.get("checks"), list) else []:
        if not isinstance(check, dict):
            continue  # _kind_problems named the list's wrong shape
        problems += _kind_problems(check, CHECK_KEYS, path, line, step_id, "a check")
        if not _text(check, "says"):
            problems.append(Problem(path, line, step_id, "a check has no `says`"))
        step.checks.append(Check(_text(check, "says"), runs_as=_text(check, "runs_as"), by=_text(check, "by")))
    return step, problems


def read_map(repo: Path, settings: Settings) -> tuple[list[Journey], list[Problem]]:
    """Every journey under `[journeys] dir`, page by page in path order, and the problems their shape has."""
    journeys, problems = [], []
    folder = repo / settings.dir
    for page in sorted(folder.rglob("*.md")) if folder.is_dir() else []:
        path = page.relative_to(repo).as_posix()
        for start, body in blocks(page.read_text(encoding="utf-8")):
            journey, found = read_block(path, start, body)
            problems += found
            if journey:
                journeys.append(journey)
    return journeys, problems


def holds_name(repo: Path, check: Check) -> bool:
    """Whether a test `by`'s file holds its test name as plain text. A runner given a name no test bears can still
    pass, such as `node --test` counting the file as one test, so a renamed test would keep its step green."""
    if not check.test_name:
        return True
    try:
        return check.test_name in (repo / check.test_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def check_map(journeys: list[Journey], repo: Path, settings: Settings) -> list[Problem]:
    """The problems across the whole map: a duplicate journey or step id, a retired id a new step reuses, an id the
    map lacks, and a `by` that is no file or that no runner runs."""
    problems, steps, named = [], {}, {}
    for journey in journeys:
        if journey.name in named:
            other = named[journey.name]
            problems.append(Problem(journey.path, journey.line, journey.name,
                                    f"a second journey of this name; the first is at {other.path}:{other.line}"))
        named.setdefault(journey.name, journey)
        for step in journey.steps:
            first = steps.get(step.id)
            if first is None:
                steps[step.id] = step
            elif "retired" in (first.status, step.status):
                retired, new = (first, step) if first.status == "retired" else (step, first)
                problems.append(Problem(new.path, new.line, new.id, f"reuses the retired id of the step at "
                                                                    f"{retired.path}:{retired.line}: give it a new id"))
            else:
                problems.append(Problem(step.path, step.line, step.id,
                                        f"a duplicate id; the first is at {first.path}:{first.line}"))
    for journey in journeys:
        for key in ("leaves_at", "returns_to"):
            if (target := getattr(journey, key)) and target not in steps:
                problems.append(Problem(journey.path, journey.line, journey.name,
                                        f"{key} names {target!r}, a step the map lacks"))
        for step in journey.steps:
            for key in ("branches", "uses"):
                for target in getattr(step, key):
                    if target not in steps:
                        problems.append(Problem(step.path, step.line, step.id,
                                                f"{key} names {target!r}, a step the map lacks"))
            for check in step.checks:
                if not (test := check.test_path):
                    continue
                if not (repo / test).is_file():
                    problems.append(Problem(step.path, step.line, step.id, f"a check's by names {test}, no file"))
                elif not holds_name(repo, check):
                    problems.append(Problem(step.path, step.line, step.id, f"a check's by names the test "
                                                                           f"{check.test_name!r}, which {test} does "
                                                                           "not hold"))
                elif not runner_for(settings, test):
                    problems.append(Problem(step.path, step.line, step.id, f"a check's by names {test}, which no "
                                                                           "[journeys.runners] glob matches"))
    return problems


def read_unmapped(repo: Path, settings: Settings) -> tuple[list[Unmapped], list[Problem]]:
    """Every `unmapped` entry under `[journeys] dir`, from any ```toml block of a map page, a journey's or one of its
    own, and the problems their shape has. A journey's block that does not read is named by `read_map` already."""
    entries, problems = [], []
    folder = repo / settings.dir
    for page in sorted(folder.rglob("*.md")) if folder.is_dir() else []:
        path = page.relative_to(repo).as_posix()
        for start, body in toml_blocks(page.read_text(encoding="utf-8")):
            if not any(row.strip().startswith("unmapped") for row in body.splitlines()):
                continue
            try:
                data = tomllib.loads(body)
            except tomllib.TOMLDecodeError as e:
                if not _holds_steps(body):
                    problems.append(Problem(path, start, "map", f"the toml block does not read: {e}"))
                continue
            listed = data.get("unmapped", [])
            if not isinstance(listed, list) or not all(isinstance(entry, dict) for entry in listed):
                problems.append(Problem(path, start, "unmapped", "unmapped must list tables, such as "
                                                                 "{ route = \"/dev/flags\", why = \"a developer page\" }"))
                continue
            for entry in listed:
                where = _text(entry, "route") or "unmapped"
                problems += _kind_problems(entry, UNMAPPED_KEYS, path, start, where, "an unmapped entry")
                if not _text(entry, "route") or not _text(entry, "why"):
                    problems.append(Problem(path, start, where, "an unmapped entry needs a `route` and its `why`"))
                    continue
                entries.append(Unmapped(entry["route"], entry["why"], path, start))
    return entries, problems


def _segments(route: str) -> list[str]:
    """A route's path segments, with its query and fragment left off: `/student?view=setup` is `["student"]`."""
    return [part for part in re.split(r"[?#]", route.strip(), maxsplit=1)[0].split("/") if part]


def _dynamic(segment: str) -> bool:
    return segment.startswith("[") and segment.endswith("]")


def _rest(segment: str) -> int:
    """How few segments a catch-all takes: 1 for `[...x]`, 0 for `[[...x]]`, -1 for any other segment."""
    if segment.startswith("[[...") and segment.endswith("]]"):
        return 0
    return 1 if segment.startswith("[...") and segment.endswith("]") else -1


def covers(pattern: str, route: str) -> bool:
    """Whether two routes name one screen: segment by segment, equal or either one a `[name]` pattern, and a
    catch-all, `[...name]` or `[[...name]]`, takes the rest. `/as/[name]` covers `/as/maya`, and the reverse."""
    a, b = _segments(pattern), _segments(route)
    for i in range(max(len(a), len(b))):
        for one, other in ((a, b), (b, a)):
            if i < len(one) and (least := _rest(one[i])) >= 0:
                return len(other) - i >= least
        if i >= len(a) or i >= len(b):
            return False
        if a[i] != b[i] and not (_dynamic(a[i]) or _dynamic(b[i])):
            return False
    return True


def list_routes(repo: Path, command: str) -> list[str]:
    """The routes `[journeys] routes` prints, one per line, in order, each once."""
    shell_cmd, use_shell, env = portable.shell(command, None)
    try:
        run = portable.run_within(shell_cmd, ROUTES_TIMEOUT, shell=use_shell, cwd=repo, env=env, capture_output=True,
                                  text=True)
    except subprocess.TimeoutExpired:
        raise cli.ColonyError(f"[journeys] routes ran past {ROUTES_TIMEOUT} s: `{command}`") from None
    if run.returncode:
        raise cli.ColonyError(f"[journeys] routes failed, exit {run.returncode}: "
                              f"{(run.stderr or run.stdout).strip()[-300:]}")
    return list(dict.fromkeys(line.strip() for line in run.stdout.splitlines() if line.strip()))


def check_routes(journeys: list[Journey], unmapped: list[Unmapped], routes: list[str], settings: Settings
                 ) -> list[Problem]:
    """Route drift: each printed route that no step's `route` covers and no `unmapped` entry names, and each built
    step's `route` that no printed route covers. A planned step's route may not exist yet, and a retired one's is
    gone, so neither is held to the list, though a planned step's route still covers a printed one."""
    steps = [step for journey in journeys for step in journey.steps if step.route and step.status != "retired"]
    problems = []
    for route in routes:
        if not any(covers(route, step.route) for step in steps) and not any(covers(route, u.route) for u in unmapped):
            problems.append(Problem(f"{settings.dir}/", 0, route, "the app has this route and no step's route covers "
                                                                  "it: give a step this route, or add it to an "
                                                                  "`unmapped` list with its why"))
    for step in steps:
        if step.status == "built" and not any(covers(route, step.route) for route in routes):
            problems.append(Problem(step.path, step.line, step.id, f"route {step.route} is no route "
                                                                   "[journeys] routes prints"))
    return problems


STEPS_LINE = re.compile(r"^\W*steps\W*:\s*(.+)$", re.I)  # a card's `Steps: a.b, c.d`, or `Steps: none`


def load(config: dict, repo: Path | None = None) -> list[Journey] | None:
    """The map, when `[journeys] dir` is set and names a folder, each step with the files its checks' runs recorded
    (attach_recorded); else None, and Colony checks no step."""
    if "dir" not in config.get("journeys", {}):
        return None
    settings = read_settings(config)
    repo = repo or cli.repo_root()
    if not (repo / settings.dir).is_dir():
        return None
    return attach_recorded(config, read_map(repo, settings)[0])


def steps_named(body: str) -> list[str] | None:
    """The step ids a card's `Steps:` line names, [] for `Steps: none`, and None when it has no such line."""
    for line in (body or "").splitlines():
        if found := STEPS_LINE.match(line.strip()):
            words = [w.strip("`'\". ") for w in re.split(r"[,\s]+", found[1]) if w.strip("`'\". ")]
            return [] if [w.lower() for w in words] == ["none"] else words
    return None


def unknown_steps(journeys: list[Journey], named: list[str]) -> list[str]:
    """A line for each id the map lacks, naming the closest ids it holds."""
    ids = [step.id for journey in journeys for step in journey.steps]
    lines = []
    for wrong in (i for i in named if i not in ids):
        near = difflib.get_close_matches(wrong, ids, n=3, cutoff=0.5)
        lines.append(f"{wrong!r} is no step of the map" + (f"; the closest: {', '.join(near)}" if near else ""))
    return lines


def refuse_unknown(config: dict, body: str, what: str = "the card") -> None:
    """Refuse a card whose `Steps:` line names an id the map lacks, for `colony card new` and `colony take`. A card
    for another repo (its `Repo:` line) names that repo's steps, so it goes unchecked."""
    from colony import cards

    named = steps_named(body)
    if not named or cards.elsewhere(config, body) or (journeys := load(config)) is None:
        return
    if lines := unknown_steps(journeys, named):
        raise cli.ColonyError(f"{what}'s Steps: line: " + "; ".join(lines))


def touches(glob: str, planned: str) -> bool:
    """Whether a step's `files` glob falls under a card's planned path: a file it matches, or a folder its fixed
    start sits inside."""
    if not planned.endswith("/"):
        return matches(planned, glob)
    start = re.split(r"[*?\[]", glob, maxsplit=1)[0]
    return start.startswith(planned) or (start.endswith("/") and planned.startswith(start))


def offer_line(config: dict, body: str) -> str:
    """For `colony card new`: with no `Steps:` line, the steps whose `files` match the card's `Folders:` and `Files:`
    lines, and the line to add; "" when the card has one, names no such step, or the project has no map."""
    from colony import cards

    if steps_named(body) is not None or cards.elsewhere(config, body) or (journeys := load(config)) is None:
        return ""
    planned = cards.planned_paths(body)
    ids = [step.id for journey in journeys for step in journey.steps
           if any(touches(glob, path) for glob in step.inputs for path in planned)]
    if not ids:
        return ""
    return (f"note: the card has no Steps: line, and its paths draw these steps: {', '.join(ids)}. Add "
            f"`Steps: {', '.join(ids)}` with the ones it changes, or `Steps: none`")


def changes(journeys: list[Journey], paths: list[str]) -> dict[str, str]:
    """Each step the changed `paths` change, by id, with why: a path it covers (its `files`, its checks' test files or
    a file its checks' runs executed), or a step it `uses` that changed, through any number of `uses`."""
    why = {}
    for step in (step for journey in journeys for step in journey.steps):
        if path := next((p for p in paths if step.covers(p)), ""):
            why[step.id] = f"changes {path}"
    return spread(journeys, why)


def spread(journeys: list[Journey], why: dict[str, str]) -> dict[str, str]:
    """`why` with each step that uses a step in it, through any number of `uses`, saying which."""
    steps = [step for journey in journeys for step in journey.steps]
    why = dict(why)
    grew = True
    while grew:
        grew = False
        for step in steps:
            if step.id not in why and (used := next((u for u in step.uses if u in why), "")):
                why[step.id] = f"uses {used}, which changed"
                grew = True
    return why


def changed_steps(journeys: list[Journey], paths: list[str]) -> list[Step]:
    """The steps a change to `paths` changes, in the map's order: a path its inputs match, or a changed step it
    `uses`. Cards 3, 5 and 6 of Journeys build on it."""
    why = changes(journeys, paths)
    return [step for journey in journeys for step in journey.steps if step.id in why]


# What counts as product source when Colony measures what the map covers (is_source): code a run can record.
SOURCE_SUFFIXES = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
TEST_NAMES = ("test_*.py", "*_test.py", "conftest.py", "*.test.*", "*.spec.*")  # a test file's own name
TEST_FOLDERS = {"tests", "test", "__tests__", "e2e"}


def is_source(config: dict, path: str) -> bool:
    """Whether a repo path is product source a Journey step should cover: code of a kind a run records
    (SOURCE_SUFFIXES), in one of the `[checks] areas` folders when the project names any, and none of a docs folder
    (`[cycle] docs`), a `[project] generated` glob, the map's own folder, or a test, by its name, its folder or a
    `[journeys.runners]` glob."""
    from colony import batch, cycle

    table = config.get("journeys", {})
    folders = [folder for paths in batch.check_areas(config).values() for folder in paths]
    name, parents = path.rsplit("/", 1)[-1], path.split("/")[:-1]
    return (path.endswith(SOURCE_SUFFIXES) and (not folders or cycle.in_folders(path, folders))
            and not cycle.is_docs(path, config)
            and not cycle.in_folders(path, [str(table.get("dir", DEFAULT_DIR))])
            and not any(matches(path, glob) for glob in config.get("project", {}).get("generated", []))
            and not any(fnmatch.fnmatch(name, pattern) for pattern in TEST_NAMES)
            and not TEST_FOLDERS & set(parents)
            and not any(matches(path, glob) for glob in table.get("runners", {})))


def uncovered(config: dict, journeys: list[Journey], paths: list[str]) -> list[str]:
    """The product source among `paths` (is_source) that no step but a retired one covers (Step.covers): a change
    there could break a step and leave it verified, so Colony names it instead of passing it in silence."""
    steps = [step for journey in journeys for step in journey.steps if step.status != "retired"]
    return [path for path in paths if is_source(config, path) and not any(step.covers(path) for step in steps)]


def uncovered_line(config: dict, journeys: list[Journey], paths: list[str]) -> str:
    """`no Journey step covers: <paths>` for the changed product source no step covers (uncovered), the first ten
    named; "" when every one is covered."""
    if not (found := uncovered(config, journeys, paths)):
        return ""
    more = f" and {len(found) - 10} more" if len(found) > 10 else ""
    return f"no Journey step covers: {', '.join(found[:10])}{more}"


def coverage_line(config: dict, root: Path, journeys: list[Journey]) -> str:
    """`journeys check`'s share of the product source (is_source) that some step covers; "" when git tracks none."""
    source = [path for path in git_files(root) if is_source(config, path)]
    if not source:
        return ""
    steps = [step for journey in journeys for step in journey.steps if step.status != "retired"]
    covered = sum(any(step.covers(path) for step in steps) for path in source)
    thin = sum(step.declared_only for step in steps if step.status == "built")
    return (f"journeys check: the steps cover {covered} of {len(source)} product source files "
            f"({100 * covered / len(source):.1f}%); {thin} built step(s) have declared inputs only")


def branch_card(root: Path) -> int | None:
    """The card a builder's branch is for, the number that ends `<helper>/<n>`; None on any other branch."""
    branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root, capture_output=True,
                            text=True).stdout.strip()
    found = re.search(r"/(\d+)$", branch)
    return int(found[1]) if found else None


def unnamed_lines(config: dict, root: Path) -> list[str]:
    """For `colony fast-check`'s note: the branch's changed product source no step covers (uncovered_line), then a
    line for each step the branch changes that its card's `Steps:` line does not name, with the line to add. A changed
    journey test file draws no step here, since one test may check several steps. Nothing when the project has no map
    or origin has no base to compare with; no step lines when the branch names no card or changes no step."""
    from colony import batch

    if (journeys := load(config, root)) is None:
        return []
    try:
        paths = batch.branch_changes(root, config["project"]["base"])
    except cli.ColonyError:
        return []
    lines = [line] if (line := uncovered_line(config, journeys, paths)) else []
    if (card := branch_card(root)) is None:
        return lines
    tests = {check.test_path for journey in journeys for step in journey.steps for check in step.checks}
    why = changes(journeys, [path for path in paths if path not in tests])
    if not why:
        return lines
    try:
        body = card_text(config, card)
    except cli.ColonyError as e:  # a card that does not read leaves the line unchecked, and never fails the check
        print(f"note: the branch changes steps {', '.join(why)}, and #{card} did not read, so its Steps: line goes "
              f"unchecked: {e}")
        return lines
    named = steps_named(body) or []
    missing = [i for i in why if i not in named]
    lines += [f"step {i} {why[i]}, and #{card}'s Steps: line does not name it" for i in missing]
    if missing:
        lines.append(f"add it to the card: `Steps: {', '.join([*named, *missing])}`")
    return lines


RUNS_KEPT = 10  # the newest runs each check keeps
# A step's state, as the map, `journeys show` and a release read it (verdict). Each but planned says what its checks'
# runs prove; only a run on a committed, clean tree counts.
STATES = ("verified", "failing", "blocked", "intermittent", "stale", "unobserved", "planned")
SHOWN = {"unobserved": "never observed"}  # a state's words where a person reads them, when they are not its name
UNPROVEN = ("failing", "blocked", "stale", "unobserved")  # the states that stop a release on a gate step
PLACEHOLDER = re.compile(r"\{(path|name)\}")
# The level of proof a result is, in words (proof_kind): a test that runs code in its own process, a browser driven
# through a stack the run starts on this computer, an agent's walk, or the person's look.
PROOFS = {"unit": "unit or render test", "browser": "browser run on a local stack", "walk": "agent's walk",
          "look": "person's look"}
BROWSER_RUNNERS = ("playwright", "cypress", "selenium", "webdriver")  # words in a runner that drives a browser


def runs_folder(config: dict) -> Path:
    """Where this computer keeps the project's journey check runs, beside the checks ledger."""
    from colony import checks

    return checks.colony_home(config) / "journeys"


def read_local_runs(config: dict) -> dict[str, list[dict]]:
    """Each check's runs this computer kept, oldest first, keyed by its `by`."""
    from colony import wait

    found = wait.read_json(runs_folder(config) / "runs.json", {})
    return found if isinstance(found, dict) else {}


def read_runs(config: dict) -> dict[str, list[dict]]:
    """Each check's runs, oldest first, keyed by its `by`: this computer's, and the counted runs of every other
    computer as the last sync read them from their refs (sync_shared)."""
    from colony import wait

    found = {by: list(runs) for by, runs in read_local_runs(config).items() if isinstance(runs, list)}
    shared = wait.read_json(runs_folder(config) / "shared.json", {})
    for theirs in (shared.values() if isinstance(shared, dict) else ()):
        for by, runs in (theirs.items() if isinstance(theirs, dict) else ()):
            if isinstance(runs, list):
                merged = [*found.get(by, []), *(run for run in runs if isinstance(run, dict))]
                found[by] = sorted(merged, key=lambda run: run.get("at") or 0)
    return found


def record_runs(config: dict, results: dict[str, dict]) -> None:
    """Keep each check's new result after its earlier ones, the newest RUNS_KEPT per check."""
    from colony import checks, wait

    folder = runs_folder(config)
    with checks._locked(folder):
        found = read_local_runs(config)
        for by, entry in results.items():
            kept = found.get(by) if isinstance(found.get(by), list) else []
            found[by] = [*kept, entry][-RUNS_KEPT:]
        wait.write_json(folder / "runs.json", found)


SHARED_REFS = "refs/colony/journeys/"  # one ref per writer, each holding that writer's counted runs
PUSH_TIMEOUT = 60  # seconds a push or fetch of the shared evidence may take
WRITER = "writer.txt"  # this computer's writer id for the project, made once (writer_id)
PUSHED = "pushed.json"  # the commit this writer last pushed to its ref, the lease of its next push (publish)


def writer_id(config: dict) -> str:
    """This computer's stable, unique evidence writer id for the project, `<computer>-<12 random hex>`, made once and
    kept in the runs folder. Two computers may share a name, so the name alone could make them write one ref."""
    import uuid

    path = runs_folder(config) / WRITER
    try:
        found = path.read_text(encoding="utf-8").strip()
    except OSError:
        found = ""
    if found:
        return found
    from colony import presence

    made = f"{re.sub(r'[^A-Za-z0-9_-]+', '-', presence.computer()).strip('-') or 'computer'}-{uuid.uuid4().hex[:12]}"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as out:  # another process made it first: read theirs
            out.write(made + "\n")
    except FileExistsError:
        return path.read_text(encoding="utf-8").strip() or made
    return made


def own_ref(config: dict) -> str:
    """This computer's evidence ref, `refs/colony/journeys/<writer id>` (writer_id)."""
    return SHARED_REFS + writer_id(config)


def has_origin(root: Path) -> bool:
    """Whether the checkout has an `origin` remote to share evidence through."""
    return not subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True).returncode


def publish(config: dict, root: Path) -> None:
    """Write this computer's counted runs, those on a committed, clean tree, to its own ref (own_ref) as one commit
    of `runs.json` and the file lists its runs name under `files/`, and push that ref to origin, unless `[journeys]
    share = false` keeps the evidence on this computer. Each writer writes only its own ref, under an id no other
    computer has, so two never conflict, and a person without Colony reads them with git. The push replaces the ref
    only while origin still holds the commit this writer pushed last (a lease): a ref that holds another writer's runs,
    such as a copied Colony folder's, is never overwritten, and the run says so. A push origin refuses, or a checkout
    without origin, leaves the evidence on this computer alone, with a note for the refusal."""
    from colony import checks, freeze, wait

    if not read_settings(config).share:
        return

    def blob(text: str) -> str:
        return freeze._git(root, "hash-object", "-w", "--stdin", text=text).stdout.strip()

    counted = {by: [{k: v for k, v in run.items() if k != "log"} for run in runs if not run.get("dirty")]
               for by, runs in read_local_runs(config).items() if isinstance(runs, list)}
    counted = {by: runs for by, runs in counted.items() if runs}
    if not counted:
        return
    ref = own_ref(config)
    keys = sorted({run[key] for runs in counted.values() for run in runs for key in ("files", "inputs")
                   if run.get(key)})
    rows = [f"100644 blob {blob(chr(10).join(files_of(config, key)) + chr(10))}\t{key}.txt" for key in keys]
    rows.append(f"100644 blob {blob(json.dumps(counted, indent=1, sort_keys=True))}\truns.json")
    if keys:
        folder = freeze._git(root, "mktree", text="\n".join(rows[:-1]) + "\n").stdout.strip()
        rows[:-1] = [f"040000 tree {folder}\tfiles"]
    tree = freeze._git(root, "mktree", text="\n".join(rows) + "\n").stdout.strip()
    made = freeze._git(root, "commit-tree", tree, "-m", f"colony journeys evidence from {ref[len(SHARED_REFS):]}")
    if made.returncode or not tree:
        print(f"journeys run: the shared copy of the evidence was not made: {made.stderr.strip()[:200]}", flush=True)
        return
    sha = made.stdout.strip()
    freeze._git(root, "update-ref", ref, sha)
    if not has_origin(root):
        return
    leases = runs_folder(config) / PUSHED
    last = wait.read_json(leases, {})
    expected = last.get(ref, "") if isinstance(last, dict) else ""
    try:
        push = portable.run_within(["git", "push", "--porcelain", f"--force-with-lease={ref}:{expected}", "origin",
                                    f"{sha}:{ref}"], PUSH_TIMEOUT, cwd=root, capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        push = subprocess.CompletedProcess([], 1, "", f"git push ran past {PUSH_TIMEOUT} s")
    if not push.returncode:
        with checks._locked(runs_folder(config)):
            kept = wait.read_json(leases, {})
            wait.write_json(leases, {**(kept if isinstance(kept, dict) else {}), ref: sha})
    elif "stale info" in push.stdout + push.stderr:
        print(f"journeys run: origin's {ref} holds runs this computer did not write, so it was not overwritten and "
              f"only this computer reads these runs. Another computer writes under this writer id, as a copied "
              f"Colony folder does: delete {(runs_folder(config) / WRITER).as_posix()} here for a new one", flush=True)
    else:
        print(f"journeys run: origin refused the shared copy of the evidence, so only this computer reads these runs: "
              f"{freeze.refusal(push)}. Origin must let your login push {SHARED_REFS}*, or set [journeys] "
              f"share = false to keep the evidence on this computer", flush=True)


def sync_shared(config: dict, root: Path) -> None:
    """Fetch every writer's evidence ref from origin, when the checkout has one, and keep the other writers' counted
    runs in `shared.json` and their file lists in `files/`, for read_runs, where they pass the same evidence rule as
    this computer's own (evidence_rule). A fetch that fails keeps the copies already here, with a note; this
    computer's own ref is never read back, since its runs.json holds more."""
    from colony import checks, wait

    if has_origin(root):
        try:
            fetched = portable.run_within(["git", "fetch", "-q", "--no-tags", "origin",
                                           f"+{SHARED_REFS}*:{SHARED_REFS}*"], PUSH_TIMEOUT, cwd=root,
                                          capture_output=True, text=True)
            why = fetched.stderr.strip()[-200:] if fetched.returncode else ""
        except subprocess.TimeoutExpired:
            why = f"git fetch ran past {PUSH_TIMEOUT} s"
        if why:
            print(f"journeys: the other computers' evidence was not fetched, so the last copy stands: {why}",
                  flush=True)
    refs = subprocess.run(["git", "for-each-ref", "--format=%(refname)", SHARED_REFS], cwd=root, capture_output=True,
                          text=True).stdout.split()
    shared, folder = {}, runs_folder(config)
    for ref in (ref for ref in refs if ref != own_ref(config)):
        def show(path: str) -> str:
            return subprocess.run(["git", "show", f"{ref}:{path}"], cwd=root, capture_output=True, text=True).stdout
        try:
            runs = json.loads(show("runs.json") or "{}")
        except ValueError:
            continue
        shared[ref[len(SHARED_REFS):]] = runs if isinstance(runs, dict) else {}
        listed = subprocess.run(["git", "ls-tree", "--name-only", f"{ref}:files"], cwd=root, capture_output=True,
                                text=True).stdout.split()
        for name in (name for name in listed if not (folder / "files" / name).exists()):
            (folder / "files").mkdir(parents=True, exist_ok=True)
            (folder / "files" / name).write_text(show(f"files/{name}"), encoding="utf-8", newline="\n")
    with checks._locked(folder):
        wait.write_json(folder / "shared.json", shared)


TRACE_OUT_ENV = "COLONY_TRACE_OUT"  # where the Python tracer writes each process's files
# The Python tracer Colony puts on PYTHONPATH for a check's run alone, as sitecustomize.py: it notes the file of each
# code object that starts running, once each (sys.monitoring turns the event off for that code after it), and writes
# its list at exit and, at most once a second, as new files start, so a server the run kills still leaves most of its
# list. It starts no thread, since a thread would warn a test that forks. Before Python 3.12 it notes calls through
# sys.setprofile instead. Then it runs the sitecustomize it hides, if the environment has one.
TRACER = '''import atexit, os, sys, time

def _colony_trace():
    out, seen, last = os.environ.get("COLONY_TRACE_OUT"), set(), [0.0, 0]
    if not out:
        return

    def write():
        if len(seen) != last[1]:
            names = sorted(seen)
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, f"{os.getpid()}.txt"), "w", encoding="utf-8") as handle:
                handle.write("\\n".join(names))
            last[1] = len(names)
        last[0] = time.monotonic()

    def note(name):
        seen.add(name)
        if time.monotonic() - last[0] > 1:
            write()
    monitoring = getattr(sys, "monitoring", None)
    tool = next((t for t in (3, 4) if monitoring and monitoring.get_tool(t) is None), None)
    if tool is not None:
        def started(code, offset):
            note(code.co_filename)
            return monitoring.DISABLE
        monitoring.use_tool_id(tool, "colony")
        monitoring.register_callback(tool, monitoring.events.PY_START, started)
        monitoring.set_events(tool, monitoring.events.PY_START)
    else:
        import threading

        def profile(frame, event, arg):
            if event == "call" and frame.f_code.co_filename not in seen:
                note(frame.f_code.co_filename)
        sys.setprofile(profile)
        threading.setprofile(profile)
    last[0] = time.monotonic()
    atexit.register(write)

try:
    _colony_trace()
    import importlib.machinery, importlib.util
    _here = os.path.dirname(os.path.abspath(__file__))
    _spec = importlib.machinery.PathFinder.find_spec(
        "sitecustomize", [p for p in sys.path if os.path.abspath(p or ".") != _here])
    if _spec and _spec.loader:
        _spec.loader.exec_module(importlib.util.module_from_spec(_spec))
except Exception:
    pass
'''


def traced_env(folder: Path) -> dict[str, str]:
    """The environment a check's command runs in so it records what it executes, into `folder`: NODE_V8_COVERAGE makes
    each Node process write the scripts it ran, and the Python tracer (TRACER) each Python process's files."""
    import os

    (folder / "py").mkdir(parents=True)
    (folder / "py" / "sitecustomize.py").write_text(TRACER, encoding="utf-8", newline="\n")
    path = os.pathsep.join(p for p in (str(folder / "py"), os.environ.get("PYTHONPATH", "")) if p)
    return {**os.environ, "NODE_V8_COVERAGE": str(folder / "node"), "PYTHONPATH": path,
            TRACE_OUT_ENV: str(folder / "py-out")}


def executed_files(config: dict, root: Path, folder: Path) -> list[str]:
    """The repo files a traced run (traced_env) executed, from Node's coverage and the Python tracer's lists: only
    files git tracks in `root` count, so dependencies, build output and other ignored folders drop out, and so do the
    `[project] generated` globs."""
    import urllib.request

    seen: set[str] = set()
    for page in sorted((folder / "node").glob("*.json")):
        try:
            scripts = json.loads(page.read_text(encoding="utf-8")).get("result", [])
        except (OSError, ValueError, AttributeError):
            continue
        seen.update(urllib.request.url2pathname(urllib.parse.urlsplit(script["url"]).path) for script in scripts
                    if isinstance(script, dict) and str(script.get("url", "")).startswith("file:"))
    for page in sorted((folder / "py-out").glob("*.txt")):
        seen.update(page.read_text(encoding="utf-8", errors="replace").splitlines())
    top, tracked = root.resolve(), set(git_files(root))
    generated = config.get("project", {}).get("generated", [])
    found = set()
    for name in seen:
        try:
            path = Path(name).resolve().relative_to(top).as_posix()
        except (ValueError, OSError):
            continue
        if path in tracked and not any(matches(path, glob) for glob in generated):
            found.add(path)
    return sorted(found)


def git_files(root: Path) -> list[str]:
    """The files git tracks in `root`, from the repo's top."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True)
    return [path for path in listed.stdout.split("\0") if path]


def keep_files(config: dict, files: list[str]) -> str:
    """Keep a run's executed files once under their digest in the runs folder's files/, and return the digest a run
    names them by; "" when the run recorded none."""
    if not files:
        return ""
    text = "\n".join(files)
    key = hashlib.sha256(text.encode()).hexdigest()[:16]
    page = runs_folder(config) / "files" / f"{key}.txt"
    if not page.exists():
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(text + "\n", encoding="utf-8", newline="\n")
    return key


def files_of(config: dict, key: str) -> list[str]:
    """The executed files a run's digest names (keep_files); none for "" or a list this computer lacks."""
    if not key:
        return []
    try:
        return (runs_folder(config) / "files" / f"{key}.txt").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def attach_recorded(config: dict, journeys: list[Journey], runs: dict[str, list[dict]] | None = None
                    ) -> list[Journey]:
    """Give each step the files its checks executed: for each test check, those of its newest counted run that
    recorded any. A step none of whose runs recorded files keeps only its declared inputs (Step.declared_only). A
    config without a project keeps no runs, so its steps record none."""
    if "name" not in config.get("project", {}):
        return journeys
    runs = read_runs(config) if runs is None else runs
    for step in (step for journey in journeys for step in journey.steps):
        keys = [next((run["files"] for run in reversed(runs.get(check.by, [])) if not run.get("dirty")
                      and run.get("files")), "") for check in step.checks if check.test_path]
        step.recorded = frozenset(path for key in dict.fromkeys(keys) for path in files_of(config, key))
    return journeys


def proof_kind(path: str, runner: str = "") -> str:
    """The kind of proof a test check's run is (PROOFS): `browser` for a test in an `e2e` folder or one whose runner
    names a browser driver (BROWSER_RUNNERS), else `unit`, which covers a render test handed its data."""
    if "e2e" in path.split("/")[:-1] or any(word in runner.lower() for word in BROWSER_RUNNERS):
        return "browser"
    return "unit"


def run_kind(check: Check, runs: dict[str, list[dict]]) -> str:
    """The kind of proof of a test check's newest counted run, as it recorded it, or by its path for a run from
    before runs recorded one; "" when it has no counted run."""
    run = next((run for run in reversed(runs.get(check.by, [])) if not run.get("dirty")), None)
    return "" if run is None else run.get("kind") or proof_kind(check.test_path)


def proof_words(step: Step, runs: dict[str, list[dict]]) -> str:
    """The levels of proof behind a step's state, from its test checks' newest counted runs (run_kind), such as
    `unit or render test and browser run on a local stack`; "" when none has run."""
    kinds = {run_kind(check, runs) for check in step.checks if check.test_path} - {""}
    return " and ".join(PROOFS[kind] for kind in ("unit", "browser") if kind in kinds)


def fill(command: str, path: str, name: str) -> str:
    """A runner's command with `{path}` and `{name}` filled in, each quoted as one word for the shell that runs it."""
    from colony import portable

    words = {"path": portable.quote(path), "name": portable.quote(name)}
    return PLACEHOLDER.sub(lambda found: words[found[1]], command)


def commands(settings: Settings, steps: list[Step], skip: frozenset = frozenset()) -> dict[str, list[str]]:
    """Each command that runs the `by` tests of `steps`, with the `by`s its result stands for. A runner with `{name}`
    runs one test per command; one without runs a file once, for every check that names a test in it. A `by` no
    runner matches is left out, as `colony journeys check` names it, and so is each `by` in `skip`."""
    found: dict[str, list[str]] = {}
    for check in (check for step in steps for check in step.checks):
        if check.by in skip or not (runner := runner_for(settings, check.test_path)):
            continue
        command = fill(runner, check.test_path, check.test_name if "{name}" in runner else "")
        if check.by not in found.setdefault(command, []):
            found[command].append(check.by)
    return found


# A test's own result line in a runner's output (test_results): TAP's `ok 3 - name # SKIP`, from Node's test runner
# and others, and a mark before the name, as Node's spec reporter, Vitest's and Jest's verbose reporters, Mocha and
# Playwright's list reporter print it.
TAP_LINE = re.compile(r"^\s*(not ok|ok)\b(?:\s+\d+)?(?:\s+-)?\s*(.*?)\s*(?:(?<!\\)#\s*(SKIP|TODO)\b.*)?$", re.I)
MARK_LINE = re.compile(r"^\s*([✔✓√✖✗✘×﹣↓○])\s+(.*?)\s*(?:#\s*(SKIP|TODO)\b.*)?$", re.I)
MARKS = {**dict.fromkeys("✔✓√", "pass"), **dict.fromkeys("✖✗✘×", "fail"), **dict.fromkeys("﹣↓○", "skip")}
# A result line's trailing time, `(0.6ms)`, `2ms`, `(3 ms)` or Playwright's `(1.2m)` for a walk over a minute.
DURATION_END = re.compile(r"\s*(?:\(\s*\d+(?:\.\d+)?\s*(?:ms|s|m|h)\s*\)|\d+(?:\.\d+)?\s*m?s|\[(?:skipped|todo)\])$",
                          re.I)
WORSE = ("pass", "skip", "fail")  # several lines for one name: the worst stands
JUNIT_ENV = "PYTEST_ADDOPTS"  # pytest reads extra options here, so a pytest runner writes its JUnit file for Colony
NO_RESULT = ("the runner's output names no result for {name}, so the command's exit says nothing of that test; give "
             "[journeys.runners] a runner that prints each test's result, such as `node --test --test-reporter=tap "
             "--test-name-pattern={{name}} {{path}}`, `npx vitest run {{path}} -t {{name}} --reporter=verbose` or "
             "pytest, then `colony journeys run --steps <id>`")


def test_results(output: str, junit: str = "") -> dict[str, str]:
    """Each test the runner reported, by its title, as pass, fail or skip (todo counts as skip): from TAP and mark
    lines in its output, and from the JUnit file pytest wrote (junit). A title holds its last segment after ` > ` or
    ` › ` as well, as Vitest and Playwright prefix the file and suites, and a parametrised pytest test its name before
    the `[`. A name reported more than once keeps its worst result, so a passing line never hides a skip or a failure."""
    found: dict[str, str] = {}

    def note(title: str, result: str) -> None:
        title = DURATION_END.sub("", title.replace("\\#", "#")).strip()
        names = {title, re.split(r"\s+[›>]\s+", title)[-1].strip()}
        names |= {name.split("[", 1)[0] for name in names if "[" in name}
        for name in names - {""}:
            found[name] = max(found.get(name, result), result, key=WORSE.index)

    for line in output.splitlines():
        if tap := TAP_LINE.match(line):
            note(tap[2], "skip" if tap[3] else "pass" if tap[1].lower() == "ok" else "fail")
        elif mark := MARK_LINE.match(line):
            note(mark[2], "skip" if mark[3] else MARKS[mark[1]])
    if junit:
        import xml.etree.ElementTree as ET

        try:
            cases = ET.fromstring(junit).iter("testcase")
        except ET.ParseError:
            cases = iter(())
        for case in cases:
            kinds = {child.tag for child in case}
            result = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "pass"
            name, owner = case.get("name", ""), case.get("classname", "").rsplit(".", 1)[-1]
            note(name, result)
            if owner[:1].isupper():  # a test class, as `Class::test` names it
                note(f"{owner}::{name}", result)
    return found


def test_result(check: Check, found: dict[str, str], code: int) -> tuple[str, str]:
    """A check's result from its command's run, and why when it is not a pass: its named test's own result
    (test_results), skipped or todo recorded blocked, since the test never ran. A name the output does not report is
    blocked when the command passed, since a runner may pass with no test run, and failed when it failed. A check
    that names a file alone passes when the command passed and reported a passing test and no failing one."""
    if not check.test_name:
        if code == 0 and "pass" in found.values() and "fail" not in found.values():
            return "pass", ""
        if code:
            return "fail", ""
        return "blocked", NO_RESULT.format(name=f"any test in {check.test_path}")
    said = found.get(check.test_name)
    if said == "pass":
        return "pass", ""
    if said == "skip":
        return "blocked", f"the runner reported {check.test_name} as skipped or todo, so it never ran"
    if said == "fail" or code:
        return "fail", "" if said == "fail" else f"the command failed and its output names no result for " \
                                                   f"{check.test_name}"
    return "blocked", NO_RESULT.format(name=check.test_name)


def run_checks(config: dict, root: Path, steps: list[Step]) -> dict[str, dict]:
    """Run the `by` tests of `steps` through `[journeys.runners]` in `root`, keep each run's output in a log, record
    each result with the code's commit, tree, time, whether the code held uncommitted changes (dirty_code), its kind
    of proof (proof_kind) and the repo files the command executed (traced_env, executed_files, kept by keep_files),
    and return the results by `by`. Each check's result is its own test's, as the runner reported it (test_result),
    never the command's exit alone: one run of a command serves every check it stands for, and pytest also writes a
    JUnit file through PYTEST_ADDOPTS for its per-test results. A check whose test file is missing, or that no
    runner runs, is recorded blocked without running, naming what is missing, since a runner may ignore its `{path}`
    and pass; one whose file does not hold its test name (holds_name) is recorded failed without running, since its
    runner could pass it."""
    from colony import checks, portable

    settings, (commit, tree, _) = read_settings(config), checks.code_id(root)
    kinds = {check.by: proof_kind(check.test_path, runner_for(settings, check.test_path))
             for step in steps for check in step.checks if check.test_path}
    dirty = dirty_code(root)
    if dirty and steps:
        print("journeys run: the checkout holds uncommitted changes, so these runs count as no step's evidence",
              flush=True)
    logs = runs_folder(config) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    results = {}
    for check in (c for step in steps for c in step.checks if c.test_path and c.by not in results):
        missing = (f"the test file {check.test_path} is missing" if not (root / check.test_path).is_file() else
                   f"no [journeys.runners] glob matches {check.test_path}" if not runner_for(settings, check.test_path)
                   else "")
        if missing:
            print(f"journeys run: blocked {check.by} (not run: {missing})", flush=True)
            results[check.by] = {"result": "blocked", "commit": commit, "tree": tree, "dirty": dirty,
                                 "at": time.time(), "log": "", "why": missing, "kind": kinds[check.by]}
        elif not holds_name(root, check):
            print(f"journeys run: fail {check.by} (not run: {check.test_path} holds no test of that name)", flush=True)
            results[check.by] = {"result": "fail", "commit": commit, "tree": tree, "dirty": dirty, "at": time.time(),
                                 "log": "", "why": "its file holds no test of that name", "kind": kinds[check.by]}
    by_name = {check.by: check for step in steps for check in step.checks}
    for command, named in commands(settings, steps, frozenset(results)).items():
        log = logs / f"{hashlib.sha256(command.encode()).hexdigest()[:16]}.log"
        with tempfile.TemporaryDirectory(prefix="colony-trace-") as trace:
            junit = Path(trace) / "pytest.xml"
            traced = traced_env(Path(trace))
            traced[JUNIT_ENV] = " ".join(p for p in (traced.get(JUNIT_ENV, ""),
                                                     f"--junitxml={shlex.quote(junit.as_posix())}") if p)
            args, shell, env = portable.shell(command, traced)
            with log.open("wb") as out:
                code = subprocess.run(args, shell=shell, cwd=root, env=env, stdout=out,
                                      stderr=subprocess.STDOUT).returncode
            executed = executed_files(config, root, Path(trace))
            found = test_results(log.read_text(encoding="utf-8", errors="replace"),
                                 junit.read_text(encoding="utf-8", errors="replace") if junit.is_file() else "")
        for by in named:
            result, why = test_result(by_name[by], found, code)
            print(f"journeys run: {result} {by}" + (f" ({why})" if why else "")
                  + ("" if result == "pass" else f" (its output: {log})"), flush=True)
            results[by] = {"result": result, "commit": commit, "tree": tree, "dirty": dirty, "at": time.time(),
                           "log": str(log), "files": keep_files(config, executed), "kind": kinds[by],
                           **({"why": why} if why else {}),
                           **inputs_of(config, root, [s for s in steps if any(c.by == by for c in s.checks)], by,
                                       executed)}
    record_runs(config, results)
    publish(config, root)
    return results


def inputs_of(config: dict, root: Path, steps: list[Step], by: str, executed: list[str]) -> dict[str, str]:
    """A run's inputs as the index held them when it ran: `inputs`, the list of files (keep_files) its steps'
    `files` globs match, its test file and the files it executed, and `inputs_tree`, a digest of each one's path and
    blob. Anyone can tell nothing relevant changed since the run's commit with `git diff --quiet <commit> HEAD --`
    and that list."""
    specs = [*(f":(glob){glob}" for step in steps for glob in step.files), f":(literal){by.split('::', 1)[0].strip()}",
             *(f":(literal){path}" for path in executed)]
    staged = subprocess.run(["git", "ls-files", "-s", "--", *specs], cwd=root, capture_output=True,
                            text=True).stdout
    paths = sorted({line.split("\t", 1)[1] for line in staged.splitlines() if "\t" in line})
    return {"inputs": keep_files(config, paths), "inputs_tree": hashlib.sha256(staged.encode()).hexdigest()[:16]}


def dirty_code(root: Path) -> bool:
    """Whether the checkout holds uncommitted changes outside a batch's reports folder, which a batch writes into the
    worktree it checks: a run on such code proves nothing about any commit, so it is no step's evidence (verdict)."""
    from colony import batch

    return bool(batch._git(root, "status", "--porcelain", "--", ".", f":(exclude){batch.REPORTS}", check=False))


def used_files(journeys: list[Journey], step: Step) -> list[str]:
    """The inputs of a step and of each step it uses, through any number of `uses`, as git pathspecs: their `files`
    globs and their checks' test files, and each file their runs executed, word for word, since a Next.js folder such
    as `[id]` reads as a pattern."""
    by_id = {s.id: s for journey in journeys for s in journey.steps}
    specs, seen, queue = [], set(), [step.id]
    while queue:
        if (current := by_id.get(queue.pop(0))) is None or current.id in seen:
            continue
        seen.add(current.id)
        mine = [*(f":(glob){glob}" for glob in current.inputs),
                *(f":(literal){path}" for path in sorted(current.recorded))]
        specs += [spec for spec in mine if spec not in specs]
        queue += current.uses
    return specs


def evidence_rule(root: Path, journeys: list[Journey], step: Step, head: str = "HEAD"):
    """Whether a run's commit is evidence for the step at `head`, the commit being judged, for verdict: a run on
    `head` itself, or on an ancestor of it when no input of the step or of a step it uses (used_files) differs between
    the run's commit and `head`. A run on a later commit, another branch or a commit this clone lacks never counts,
    whatever it says: a pass on an unmerged fix verified the broken code it was never merged into. Each commit is
    asked of git once."""
    specs = used_files(journeys, step)
    target = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{head}^{{commit}}"], cwd=root,
                            capture_output=True, text=True).stdout.strip()
    seen: dict[str, bool] = {}

    def git_says(*args: str) -> bool:
        return subprocess.run(["git", *args], cwd=root, capture_output=True).returncode == 0

    def counts(run_commit: str) -> bool:
        if run_commit not in seen:
            seen[run_commit] = bool(run_commit and target) and (run_commit == target or (
                git_says("merge-base", "--is-ancestor", run_commit, target)
                and (not specs or git_says("diff", "--quiet", run_commit, target, "--", *specs))))
        return seen[run_commit]
    return counts


def unstable(runs: list[dict]) -> bool:
    """Whether a check passed and failed on the same code, one tree, within its kept runs."""
    seen: dict[str, set] = {}
    for run in runs:
        seen.setdefault(run.get("tree") or run.get("commit", ""), set()).add(run.get("result"))
    return any({"pass", "fail"} <= results for results in seen.values())


def verdict(step: Step, runs: dict[str, list[dict]], counts) -> tuple[str, str]:
    """A step's state (STATES) from its checks' runs, as docs/journeys.md's table says, with why it is not verified,
    naming the check; "" when it is verified or planned. Only a run on a committed, clean tree counts (run_checks
    records `dirty`): a test check with no such run leaves its step never observed (`unobserved`), and one none of
    whose counted runs applies to the commit judged, as `counts(commit)` says (evidence_rule), leaves it stale. Only
    the runs that apply are read after that: a check whose newest one could not run is blocked, one whose newest one
    failed is failing, even when it passed before on the same code (its reason then says intermittent), and one that
    passed last after failing on the same code is intermittent."""
    if step.status == "planned":
        return "planned", ""
    tests = [check.by for check in step.checks if check.test_path]
    if not tests:
        return "unobserved", "it has no test check"
    if untested := next((check for check in step.checks if not check.by), None):
        return "unobserved", f"its check \"{untested.says}\" names no test yet"
    clean = {by: [run for run in runs.get(by, []) if not run.get("dirty")] for by in tests}
    if never := next((by for by in tests if not clean[by]), None):
        return "unobserved", (f"{never} ran only on uncommitted changes" if runs.get(never) else
                              f"{never} has never run")
    fresh = {by: [run for run in clean[by] if counts(run.get("commit", ""))] for by in tests}
    if stale := next((by for by in tests if not fresh[by]), None):
        return "stale", (f"{stale} has no run on this commit, or on an earlier one with the step's inputs unchanged "
                         f"since (its runs are older, or on another branch); `{cli.NAME} journeys run --steps "
                         f"{step.id}` runs it here")
    if blocked := next((by for by in tests if fresh[by][-1].get("result") == "blocked"), None):
        return "blocked", f"{blocked} could not run: {fresh[blocked][-1].get('why') or 'no reason recorded'}"
    if failed := next((by for by in tests if fresh[by][-1].get("result") != "pass"), None):
        return "failing", f"{failed} failed" + (" in its latest run, after passing on the same code: intermittent, "
                                                "and failing until it passes" if unstable(fresh[failed]) else "")
    if shaky := next((by for by in tests if unstable(fresh[by])), None):
        return "intermittent", f"{shaky} passed and failed on the same code"
    return "verified", ""


def applying(step: Step, runs: dict[str, list[dict]], counts) -> dict[str, list[dict]]:
    """The runs of the step's checks that are evidence for it (verdict): on a clean tree, and on a commit
    `counts` takes (evidence_rule). What the map shows beside a state, its commit, proof and each check's result,
    comes from these, so it names the evidence that earned the state."""
    return {check.by: [run for run in runs.get(check.by, []) if not run.get("dirty") and counts(run.get("commit", ""))]
            for check in step.checks if check.by}


def colour(step: Step, runs: dict[str, list[dict]], counts) -> str:
    """A step's state (verdict), the colour the map draws it in."""
    return verdict(step, runs, counts)[0]


def row(step: Step, runs: dict[str, list[dict]], counts, walks: dict[str, dict] | None = None) -> dict:
    """One step as the show and the dashboard draw it: its id, name, state (as `colour`), the short commit and time
    of the newest run that is evidence for it (applying), its count of checks, the level of proof behind its state
    (proof_words), whether its inputs are declared only (Step.declared_only), why it is not verified (verdict), and
    its last walk and look (record_walks), each None when it has none, and `evidence`, those runs by check, for the
    dashboard's panel. A run elsewhere never lends its commit."""
    mine_runs = applying(step, runs, counts)
    last = max((found[-1] for found in mine_runs.values() if found), key=lambda run: run.get("at", 0), default={})
    mine = (walks or {}).get(step.id) or {}
    state, why = verdict(step, runs, counts)
    return {"id": step.id, "name": step.name, "colour": state, "why": why,
            "commit": last.get("commit", "")[:9], "at": last.get("at"), "checks": len(step.checks),
            "proof": proof_words(step, mine_runs), "declared": step.declared_only, "evidence": mine_runs,
            **{kind: mine.get(kind) for kind in WALK_KINDS}}


def rows(config: dict, root: Path, journeys: list[Journey]) -> list[tuple[Journey, list[dict]]]:
    """Each journey with the row of each of its steps but the retired ones, in the order a walk meets them, judged
    at the checkout's HEAD (evidence_rule)."""
    runs, walks = read_runs(config), read_walks(config)
    attach_recorded(config, journeys, runs)
    return [(journey, [row(step, runs, evidence_rule(root, journeys, step), walks)
                       for step in journey.order() if step.status != "retired"]) for journey in journeys]


def gate_rows(config: dict, root: Path, journeys: list[Journey]) -> list[dict]:
    """Each built step as a release's gate reads it, in the order a walk meets them: its row, its journey's `gate`,
    and why it is not verified (verdict)."""
    runs, found = read_runs(config), []
    attach_recorded(config, journeys, runs)
    for journey in journeys:
        for step in (step for step in journey.order() if step.status == "built"):
            shown = row(step, runs, evidence_rule(root, journeys, step))
            found.append({**{k: v for k, v in shown.items() if k != "evidence"}, "gate": journey.gate})
    return found


def _day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


def seen_text(entry: dict | None) -> str:
    """A row's last walk or look as `pass on 2026-12-11`, or "" when it has none."""
    return f"{entry['result']} on {_day(entry['at'])}" if entry else ""


def failing_run(step: Step, runs: dict[str, list[dict]]) -> dict:
    """The newest failed run among the newest run of each of a step's checks, with its `by`; {} when none failed."""
    failed = [{**found[-1], "by": check.by} for check in step.checks
              if (found := runs.get(check.by, [])) and found[-1].get("result") == "fail"]
    return max(failed, key=lambda run: run.get("at", 0), default={})


def row_line(found: dict) -> str:
    """One step's row as a line of text: its level of proof and whether its inputs are declared only after its
    checks, then its last walk and look when it has them."""
    when = _day(found["at"]) if found["at"] else "never run"
    commit = f"{found['commit']} " if found["commit"] else ""
    seen = "".join(f", last {kind} {seen_text(found[kind])}" for kind in WALK_KINDS if found.get(kind))
    state = SHOWN.get(found["colour"], found["colour"])
    proof = f", proof: {found['proof']}" if found.get("proof") else ""
    thin = ", declared inputs only" if found.get("declared") and found["colour"] != "planned" else ""
    return f"  {state:<14} {found['id']}  {commit}{when}, {found['checks']} check(s){proof}{thin}{seen}"


def steps_by_id(journeys: list[Journey], ids: list[str]) -> list[Step]:
    """The built steps `ids` names, in the map's order; a planned or retired step has no checks to run yet."""
    return [step for journey in journeys for step in journey.steps if step.id in ids and step.status == "built"]


def changed_paths(repo: Path, ref: str) -> list[str]:
    """The files changed since `ref`: its commits since the fork, the uncommitted files and the new ones."""
    from colony import batch

    fork = batch._git(repo, "merge-base", ref, "HEAD")
    paths = batch._git(repo, "diff", "--name-only", fork).splitlines()
    paths += batch._git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    return list(dict.fromkeys(p for p in paths if p))


def changed_since(journeys: list[Journey], repo: Path, ref: str) -> list[Step]:
    """The built steps changed since `ref`, by its commits and the uncommitted files (changed_paths), and each step
    that uses one."""
    return [step for step in changed_steps(journeys, changed_paths(repo, ref)) if step.status == "built"]


def card_text(config: dict, card: int) -> str:
    """A card's body, read from GitHub."""
    from colony import wait

    return wait.gh("issue", "view", str(card), "--repo", config["project"]["repo"], "--json", "body", "--jq",
                   ".body") or ""


def card_runs(config: dict, root: Path, dry_run: bool = False) -> dict[str, dict]:
    """For `colony fast-check`: run and record the checks of the steps the branch's card names on its `Steps:` line.
    Nothing when the project has no map, the branch names no card, or its card names no step or does not read. A dry
    run names the steps whose checks would run, and runs and records nothing."""
    if (journeys := load(config, root)) is None or (card := branch_card(root)) is None:
        return {}
    try:
        ids = steps_named(card_text(config, card)) or []
    except cli.ColonyError as e:  # a card that does not read runs no journey check, and never fails the check
        print(f"note: #{card} did not read, so the checks of its steps did not run: {e}")
        return {}
    steps = steps_by_id(journeys, ids)
    if steps and dry_run:
        print(f"dry run: would run the checks of #{card}'s steps {', '.join(step.id for step in steps)}")
        return {}
    return run_checks(config, root, steps) if steps else {}


WALK_KINDS = ("walk", "look")  # the walker's walk of a step, and the person's own look (`colony walked`)
STEP_WALK = re.compile(r"^\W*step\s+([\w.-]+?)\W*\s+(pass|fail)\b", re.I)  # a walk report's `step a.b: pass`


def before(journeys: list[Journey], journey: Journey, step: Step) -> Step | None:
    """The step a walk meets just before `step`: one of its journey that branches to it, or for a branch's first
    step the step the branch leaves at; None at a journey's start."""
    order = journey.order()
    if journey.leaves_at and order and order[0].id == step.id:
        return next((s for j in journeys for s in j.steps if s.id == journey.leaves_at), None)
    return next((s for s in order if step.id in s.branches), None)


def walk_paths(journeys: list[Journey], ids: list[str]) -> list[tuple[Journey, Step | None, list[Step]]]:
    """Each run of built steps `ids` names that a walk meets one after another along a journey, with the step
    before its first (before), for the batch's walker to start at."""
    paths = []
    for journey in journeys:
        run: list[Step] = []
        for step in [*journey.order(), None]:
            if step is not None and step.id in ids and step.status == "built":
                run.append(step)
            elif run:
                paths.append((journey, before(journeys, journey, run[0]), run))
                run = []
    return paths


def journey_start(journeys: list[Journey], journey: Journey) -> str:
    """Where a walk of `journey` starts: its first step, or for a branch the start of the journey holding the step
    it leaves at, through any number of branches."""
    seen = set()
    while journey.leaves_at and journey.name not in seen:
        seen.add(journey.name)
        journey = next((j for j in journeys if any(s.id == journey.leaves_at for s in j.steps)), journey)
    order = journey.order()
    return order[0].id if order else ""


def sign_in_link(settings: Settings, persona: str, route: str) -> str:
    """`[journeys] sign_in` with the persona and route filled in, each encoded as one part of a link, so a route's own
    query, such as `/student?view=setup&step=sources`, stays inside the link's `to`; or the words to do it by hand
    when it is not set."""
    if not settings.sign_in:
        return f"sign in as {persona} and open {route or '/'}"
    return settings.sign_in.replace("{persona}", urllib.parse.quote(persona, safe="")).replace(
        "{route}", urllib.parse.quote(route or "/", safe="/"))


def walk_text(config: dict, journeys: list[Journey], ids: list[str], head: str = "") -> str:
    """The walker prompt's lines on the journey paths through the steps `ids` names (walk_paths): each starts from
    the sign-in link of the persona standing at the step before it, or from its journey's start when that step has
    no `start_as`; then the screenshots of the walked `shot = true` steps at commit `head` (shot_text). Empty when
    no built step lies on a path, so the walk goes by its screens as before."""
    if not (paths := walk_paths(journeys, ids)):
        return ""
    settings = read_settings(config)
    lines = ["Walk only these journey paths, the steps this batch's cards change, and leave every other step unwalked:"]
    for journey, start, run in paths:
        walked = ", ".join(step.id for step in run)
        if start and start.start_as:
            lines.append(f"- {journey.name}: open {sign_in_link(settings, start.start_as, start.route)}, as "
                         f"{start.start_as} standing at {start.id}, then walk {walked}.")
        else:
            why = f"no persona stands at {start.id}, the step before {run[0].id}" if start else \
                f"{run[0].id} starts the journey"
            lines.append(f"- {journey.name}: {why}, so walk from the journey's start, {journey_start(journeys, journey)}, "
                         f"through {walked}.")
    lines.append("After the report's first line, write one line per step walked, as `step <id>: pass` or "
                 "`step <id>: fail — what happened — screenshot path — likely file`.")
    if head and (shots := shot_text(config, [step for _, _, run in paths for step in run], head)):
        lines.append(shots)
    return "\n".join(lines)


def parse_step_walks(text: str) -> dict[str, str]:
    """Each `step <id>: pass|fail` line of a walk report after its first line, as {id: result}."""
    return {found[1]: found[2].lower() for line in text.splitlines()[1:] if (found := STEP_WALK.match(line))}


def read_walks(config: dict) -> dict[str, dict]:
    """Each step's last walk and look, keyed by its id, then by `walk` or `look`."""
    from colony import wait

    found = wait.read_json(runs_folder(config) / "walks.json", {})
    return found if isinstance(found, dict) else {}


def record_walks(config: dict, kind: str, results: dict[str, str], batch: str) -> None:
    """Keep each step's newest `kind` of WALK_KINDS, pass or fail, with its time and the batch it came from."""
    from colony import checks, wait

    folder = runs_folder(config)
    with checks._locked(folder):
        found = read_walks(config)
        for step, result in results.items():
            mine = found.get(step) if isinstance(found.get(step), dict) else {}
            found[step] = {**mine, kind: {"result": result, "at": time.time(), "batch": batch}}
        wait.write_json(folder / "walks.json", found)


SHOT_SIZES = (("desktop", "1280 by 800"), ("phone", "390 by 844"))  # a `shot = true` step's sizes, then themes
SHOT_THEMES = ("light", "dark")
SHOTS_KEPT = 5  # the newest commits whose screenshots a step keeps, Serdar's choice of 2026-12-11
SHOT_NAME = re.compile(r"^([0-9a-f]{7,40})-(desktop|phone)-(light|dark)\.png$")  # shot_name's shape


def shots_folder(config: dict, step_id: str) -> Path:
    """Where this computer keeps a step's screenshots, beside the check runs and never in the repo."""
    if Path(step_id).name != step_id or step_id in ("", ".", ".."):
        raise cli.ColonyError(f"no step id names a folder as {step_id!r} does")
    return runs_folder(config) / "shots" / step_id


def shot_name(commit: str, size: str, theme: str) -> str:
    """A screenshot's file name: the short commit it shows, its size of SHOT_SIZES and its theme."""
    return f"{commit[:9]}-{size}-{theme}.png"


def shot_text(config: dict, steps: list[Step], head: str) -> str:
    """The walker prompt's line on each walked `shot = true` step: a screenshot at each size and theme, saved in the
    step's shots folder named by the commit walked (shot_name). Empty when no walked step asks for one."""
    lines = []
    for step in (step for step in steps if step.shot):
        names = [shot_name(head, size, theme) for size, _ in SHOT_SIZES for theme in SHOT_THEMES]
        lines.append(f"- {step.id}: screenshot it at {' and at '.join(px for _, px in SHOT_SIZES)}, in light and in "
                     f"dark, and save the four in {shots_folder(config, step.id)} as {', '.join(names[:-1])} and "
                     f"{names[-1]}.")
    return "\n".join(["Screenshot each of these steps once you stand on it, whether it passes or not:", *lines]) \
        if lines else ""


def _shots_by_commit(config: dict, step_id: str) -> list[list[Path]]:
    """A step's screenshots named as shot_name names them, one list per commit, the newest commit first, by the
    newest file of each; none for an id that names no folder."""
    try:
        folder, found = shots_folder(config, step_id), {}
    except cli.ColonyError:
        return []
    for path in folder.iterdir() if folder.is_dir() else ():
        if (named := SHOT_NAME.match(path.name)) and path.is_file():
            found.setdefault(named[1], []).append(path)
    return sorted(found.values(), key=lambda paths: max(p.stat().st_mtime for p in paths), reverse=True)


def keep_newest_shots(config: dict, ids: list[str]) -> None:
    """Delete each step's screenshots but those of its SHOTS_KEPT newest commits. Files of another name stay."""
    for step_id in ids:
        for path in (p for paths in _shots_by_commit(config, step_id)[SHOTS_KEPT:] for p in paths):
            path.unlink(missing_ok=True)


def kept_shots(config: dict, step_id: str) -> list[Path]:
    """One screenshot per kept commit of a step, the newest commit first, each its desktop and light one first."""
    order = [f"-{size}-{theme}.png" for size, _ in SHOT_SIZES for theme in SHOT_THEMES]
    return [min(paths, key=lambda p: order.index(p.name[p.name.index("-"):]))
            for paths in _shots_by_commit(config, step_id)]


def check_rows(step: Step, runs: dict[str, list[dict]], walks: dict[str, dict]) -> list[dict]:
    """Each of a step's checks as its panel shows it: what it says, how it is proven (a test, a walk, a look, or
    nothing yet), its level of proof in words (PROOFS, run_kind), and its newest result, pass or fail, with when; a
    walk or a look reads the step's last one."""
    found = []
    for check in step.checks:
        how = "test" if check.test_path else (check.by or "none")
        last = (runs.get(check.by) or [{}])[-1] if how == "test" else ((walks.get(step.id) or {}).get(how) or {})
        kind = (run_kind(check, runs) or proof_kind(check.test_path)) if how == "test" else how
        found.append({"says": check.says, "how": how, "proof": PROOFS.get(kind, ""), "result": last.get("result") or "",
                      "at": last.get("at")})
    return found


def map_or_refuse(config: dict, repo: Path) -> list[Journey]:
    """The map, or a refusal naming the setting when the project has none."""
    settings = read_settings(config)
    if not (repo / settings.dir).is_dir():
        raise cli.ColonyError(f"no map: {settings.dir}/ is no folder ([journeys] dir)")
    return attach_recorded(config, read_map(repo, settings)[0])


def run(config: dict, args) -> int:
    """`colony journeys run`: run and record the checks of the steps --steps names, the steps changed since
    --changed's ref, naming the changed product source no step covers (uncovered_line), or --all built steps, there
    measuring what a changed-files selection would have run (measure_selection), and fail when a check fails."""
    repo = cli.repo_root()
    sync_shared(config, repo)
    journeys, picked = map_or_refuse(config, repo), None
    if args.steps:
        ids = [i for i in re.split(r"[,\s]+", args.steps) if i]
        if wrong := unknown_steps(journeys, ids):
            raise cli.ColonyError("; ".join(wrong))
        steps = steps_by_id(journeys, ids)
    elif args.changed:
        steps = changed_since(journeys, repo, args.changed)
        if line := uncovered_line(config, journeys, changed_paths(repo, args.changed)):
            print(f"journeys run: {line}")
    else:
        steps = [step for journey in journeys for step in journey.steps if step.status == "built"]
        picked = selection_since(config, repo, journeys)
    results = run_checks(config, repo, steps)
    if args.all:
        measure_selection(config, repo, picked, results)
    failed = [by for by, entry in results.items() if entry["result"] != "pass"]
    scope = f"{len(results)} check(s) of {len(steps)} step(s)"
    if failed:
        print(f"journeys run: {len(failed)} of {scope} failed")
        return 1
    print(f"journeys run: {scope} passed" if results else f"journeys run: no check to run across {len(steps)} step(s)")
    return 0


SELECTIONS_KEPT = 20  # the newest full runs whose measure of the selection `journeys check` sums


def selection_since(config: dict, repo: Path, journeys: list[Journey]) -> dict | None:
    """What `journeys run --changed` would have run since the last clean full run (measure_selection keeps its
    commit): the ref, how many files changed, and the test checks of the built steps those changes select; None
    before the first full run, or when its commit is gone."""
    from colony import wait

    last = wait.read_json(runs_folder(config) / "selection.json", {}).get("last_full") or {}
    try:
        paths = changed_paths(repo, last["commit"]) if last.get("commit") else None
    except cli.ColonyError:
        paths = None
    if paths is None:
        return None
    steps = [step for step in changed_steps(journeys, paths) if step.status == "built"]
    return {"since": last["commit"], "changed": len(paths),
            "checks": sorted({check.by for step in steps for check in step.checks if check.test_path})}


def measure_selection(config: dict, repo: Path, picked: dict | None, results: dict[str, dict]) -> None:
    """After `journeys run --all`: record, against what selection_since would have run, each failing check the
    selection missed and each check it would have run that passed, then keep this run's commit as the last full run
    when the checkout was clean. Recording only: it changes no result."""
    from colony import checks, wait

    folder = runs_folder(config)
    with checks._locked(folder):
        found = wait.read_json(folder / "selection.json", {})
        found = found if isinstance(found, dict) else {}
        if picked is not None:
            failed = sorted(by for by, entry in results.items() if entry["result"] != "pass")
            found["measures"] = [*found.get("measures", []), {
                "at": time.time(), "since": picked["since"], "commit": checks.code_id(repo)[0],
                "changed": picked["changed"], "ran": len(results), "selected": len(picked["checks"]),
                "failed": failed, "missed": [by for by in failed if by not in picked["checks"]],
                "needless": sorted(by for by in picked["checks"] if results.get(by, {}).get("result") == "pass")}
            ][-SELECTIONS_KEPT:]
        if not dirty_code(repo):
            found["last_full"] = {"commit": checks.code_id(repo)[0], "at": time.time()}
        wait.write_json(folder / "selection.json", found)


def selection_line(config: dict) -> str:
    """`journeys check`'s measure of selection by changed files, summed over the kept full runs (measure_selection):
    the failures it missed, naming the newest run's, and the checks it ran needlessly; "" before two full runs."""
    from colony import wait

    measures = wait.read_json(runs_folder(config) / "selection.json", {}).get("measures") or []
    if not measures:
        return ""
    failed, missed = sum(len(m["failed"]) for m in measures), sum(len(m["missed"]) for m in measures)
    needless = sum(len(m["needless"]) for m in measures)
    named = f" (last: {', '.join(measures[-1]['missed'])})" if measures[-1]["missed"] else ""
    return (f"journeys check: across {len(measures)} full run(s), selecting checks by changed files missed {missed} "
            f"of {failed} failing check(s){named} and would have run {needless} check(s) needlessly")


def show(config: dict, args) -> int:
    """`colony journeys show`: each journey's steps with their state, last run and count of checks, after reading
    the other computers' evidence (sync_shared)."""
    repo = cli.repo_root()
    sync_shared(config, repo)
    journeys = map_or_refuse(config, repo)
    counted = {name: 0 for name in STATES}
    for journey, found in rows(config, repo, journeys):
        where = f"branch from {journey.leaves_at} to {journey.returns_to}" if journey.is_branch else "trunk"
        print(f"{journey.name} ({where})")
        for step in found:
            counted[step["colour"]] += 1
            print(row_line(step))
    print(f"journeys show: {sum(counted.values())} step(s): "
          + ", ".join(f"{n} {SHOWN.get(name, name)}" for name, n in counted.items()))
    return 0


def check(config: dict, args) -> int:
    """`colony journeys check`: print each problem as `path:line: step: what`, and fail when there is one. It also
    prints the share of the product source the steps cover (coverage_line) and how selection by changed files did
    against the full runs (selection_line), neither of which fails it. A sign-in host check skipped because the
    sign-in page did not answer fails nothing either, but the last line says it was skipped, never clean."""
    settings = read_settings(config)
    repo = cli.repo_root()
    if not (repo / settings.dir).is_dir():
        print(f"journeys check: no map: {settings.dir}/ is no folder ([journeys] dir)")
        return 0
    journeys, problems = read_map(repo, settings)
    problems += check_map(journeys, repo, settings)
    skipped = []
    if (probed := probe_sign_in(settings, journeys)).startswith("skipped"):
        print(f"journeys check: sign-in host check {probed}")
        skipped.append("the sign-in host check")
    elif probed:
        problems.append(Problem(".colony/colony.toml", 0, "[journeys]", probed))
    if settings.routes:
        unmapped, found = read_unmapped(repo, settings)
        problems += found + check_routes(journeys, unmapped, list_routes(repo, settings.routes), settings)
    else:
        print("journeys check: route drift skipped: [journeys] routes is not set")
    if covered := coverage_line(config, repo, attach_recorded(config, journeys)):
        print(covered)
    if "name" in config.get("project", {}) and (measured := selection_line(config)):
        print(measured)
    for problem in problems:
        print(problem)
    count = sum(len(journey.steps) for journey in journeys)
    scope = f"{len(journeys)} journey(s) and {count} step(s) under {settings.dir}/"
    if problems:
        print(f"journeys check: {len(problems)} problem(s) across {scope}"
              + (f"; {' and '.join(skipped)} skipped" if skipped else ""))
        return 1
    if skipped:
        print(f"journeys check: no problem found across {scope}, but not clean: {' and '.join(skipped)} skipped")
        return 0
    print(f"journeys check: {scope} clean")
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `colony journeys check`, `run` and `show`."""
    p = sub.add_parser("journeys", help="the project's journey map: `journeys check` reads it and checks its ids, "
                                        "branches and checks, `run` runs its steps' checks, and `show` prints their "
                                        "states")
    inner = p.add_subparsers(dest="journeys_command", metavar="command", required=True)
    q = inner.add_parser("check", help="fail, naming the file and step, on a duplicate or missing id, a reused "
                                       "retired id, a check's `by` that is no file or that no runner runs, and, "
                                       "with [journeys] routes, a route no step covers or a step route gone")
    q.set_defaults(run=check)
    q = inner.add_parser("run", help="run the checks of steps through [journeys.runners] and record each result")
    which = q.add_mutually_exclusive_group(required=True)
    which.add_argument("--steps", help="the step ids to run, such as \"a.b, c.d\"")
    which.add_argument("--changed", metavar="REF", help="the steps changed since REF, the steps that use them too")
    which.add_argument("--all", action="store_true", help="every built step")
    q.set_defaults(run=run)
    q = inner.add_parser("show", help="each journey's steps with their state, last run and count of checks")
    q.set_defaults(run=show)
