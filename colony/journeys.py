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
refuse an id the map lacks (refuse_unknown), and `colony fast-check` fails a branch that changes a step its card's line
does not name (unnamed_lines). A step counts as changed when a changed file matches its `files`, or when it `uses` a
changed step (changed_steps). All of it needs `[journeys] dir` set and a map in it; every other project sees no change.
Python 3.11+ standard library only.
"""
from __future__ import annotations

import difflib
import fnmatch
import re
import subprocess
import tomllib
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


@dataclass
class Settings:
    """`[journeys]`: the map's folder, the route command, the sign-in link pattern, and a runner per test path glob."""
    dir: str = DEFAULT_DIR
    routes: str = ""
    sign_in: str = ""
    runners: dict[str, str] = field(default_factory=dict)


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
        """The steps in the order a walk meets them: from the first step, each step's `branches` in turn, breadth
        first and inside this journey; a step no branch reaches follows in the page's order."""
        by_id = {step.id: step for step in self.steps}
        seen: dict[str, Step] = {}
        queue = [self.steps[0]] if self.steps else []
        while queue:
            step = queue.pop(0)
            if step.id in seen:
                continue
            seen[step.id] = step
            queue.extend(by_id[i] for i in step.branches if i in by_id and i not in seen)
        return [*seen.values(), *(step for step in self.steps if step.id not in seen)]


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
    known = {"dir", "routes", "sign_in", "runners"}
    if unknown := sorted(set(table) - known):
        raise cli.ColonyError(f"[journeys] has no key {unknown[0]!r}: the keys are {', '.join(sorted(known))}")
    for key in ("dir", "routes", "sign_in"):
        if not isinstance(table.get(key, ""), str):
            raise cli.ColonyError(f"[journeys] {key} must be a string")
    runners = table.get("runners", {})
    if not isinstance(runners, dict) or not all(isinstance(v, str) for v in runners.values()):
        raise cli.ColonyError("[journeys.runners] maps a path glob to a command, such as "
                              "\"apps/web/**/*.test.tsx\" = \"npx vitest run {path} -t {name}\"")
    folder = table.get("dir", DEFAULT_DIR).strip().rstrip("/")
    if not folder:
        raise cli.ColonyError("[journeys] dir must name a folder, such as \"journeys\"")
    return Settings(dir=folder, routes=table.get("routes", ""), sign_in=table.get("sign_in", ""), runners=dict(runners))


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
        run = subprocess.run(shell_cmd, shell=use_shell, cwd=repo, env=env, capture_output=True, text=True,
                             timeout=ROUTES_TIMEOUT)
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
    """The map, when `[journeys] dir` is set and names a folder; else None, and Colony checks no step."""
    if "dir" not in config.get("journeys", {}):
        return None
    settings = read_settings(config)
    repo = repo or cli.repo_root()
    if not (repo / settings.dir).is_dir():
        return None
    return read_map(repo, settings)[0]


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
           if any(touches(glob, path) for glob in step.files for path in planned)]
    if not ids:
        return ""
    return (f"note: the card has no Steps: line, and its paths draw these steps: {', '.join(ids)}. Add "
            f"`Steps: {', '.join(ids)}` with the ones it changes, or `Steps: none`")


def changes(journeys: list[Journey], paths: list[str]) -> dict[str, str]:
    """Each step the changed `paths` change, by id, with why: a path its `files` match, or a step it `uses` that
    changed, through any number of `uses`."""
    steps = [step for journey in journeys for step in journey.steps]
    why = {}
    for step in steps:
        if path := next((p for p in paths if any(matches(p, glob) for glob in step.files)), ""):
            why[step.id] = f"changes {path}"
    grew = True
    while grew:
        grew = False
        for step in steps:
            if step.id not in why and (used := next((u for u in step.uses if u in why), "")):
                why[step.id] = f"uses {used}, which changed"
                grew = True
    return why


def changed_steps(journeys: list[Journey], paths: list[str]) -> list[Step]:
    """The steps a change to `paths` changes, in the map's order: a path its `files` match, or a changed step it
    `uses`. Cards 3, 5 and 6 of Journeys build on it."""
    why = changes(journeys, paths)
    return [step for journey in journeys for step in journey.steps if step.id in why]


def branch_card(root: Path) -> int | None:
    """The card a builder's branch is for, the number that ends `<helper>/<n>`; None on any other branch."""
    branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root, capture_output=True,
                            text=True).stdout.strip()
    found = re.search(r"/(\d+)$", branch)
    return int(found[1]) if found else None


def unnamed_lines(config: dict, root: Path) -> list[str]:
    """For `colony fast-check`: a line for each step the branch changes that its card's `Steps:` line does not name,
    with the line to add. Nothing when the project has no map, the branch names no card, or it changes no step."""
    from colony import batch, wait

    if (journeys := load(config, root)) is None or (card := branch_card(root)) is None:
        return []
    why = changes(journeys, batch.branch_changes(root, config["project"]["base"]))
    if not why:
        return []
    try:
        body = (wait.gh("issue", "view", str(card), "--repo", config["project"]["repo"], "--json", "body",
                        "--jq", ".body") or "")
    except cli.ColonyError as e:  # a card that does not read leaves the line unchecked, and never fails the check
        print(f"note: the branch changes steps {', '.join(why)}, and #{card} did not read, so its Steps: line goes "
              f"unchecked: {e}")
        return []
    named = steps_named(body) or []
    missing = [i for i in why if i not in named]
    lines = [f"step {i} {why[i]}, and #{card}'s Steps: line does not name it" for i in missing]
    if missing:
        lines.append(f"add it to the card: `Steps: {', '.join([*named, *missing])}`")
    return lines


def check(config: dict, args) -> int:
    """`colony journeys check`: print each problem as `path:line: step: what`, and fail when there is one."""
    settings = read_settings(config)
    repo = cli.repo_root()
    if not (repo / settings.dir).is_dir():
        print(f"journeys check: no map: {settings.dir}/ is no folder ([journeys] dir)")
        return 0
    journeys, problems = read_map(repo, settings)
    problems += check_map(journeys, repo, settings)
    if settings.routes:
        unmapped, found = read_unmapped(repo, settings)
        problems += found + check_routes(journeys, unmapped, list_routes(repo, settings.routes), settings)
    else:
        print("journeys check: route drift skipped: [journeys] routes is not set")
    for problem in problems:
        print(problem)
    count = sum(len(journey.steps) for journey in journeys)
    scope = f"{len(journeys)} journey(s) and {count} step(s) under {settings.dir}/"
    if problems:
        print(f"journeys check: {len(problems)} problem(s) across {scope}")
        return 1
    print(f"journeys check: {scope} clean")
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `colony journeys check`."""
    p = sub.add_parser("journeys", help="the project's journey map: `journeys check` reads it and checks its ids, "
                                        "branches and checks")
    inner = p.add_subparsers(dest="journeys_command", metavar="command", required=True)
    q = inner.add_parser("check", help="fail, naming the file and step, on a duplicate or missing id, a reused "
                                       "retired id, a check's `by` that is no file or that no runner runs, and, "
                                       "with [journeys] routes, a route no step covers or a step route gone")
    q.set_defaults(run=check)
