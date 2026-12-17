"""A batch round's checks run on the `colony host` computer with the most room.

Each host's status comment says how many check runs it can start now (`tests_free`, free_slots) and its load per core.
A round's checks go where they have the most room (place), as hosting.choose places a new helper: while this computer
is past its load limit (capacity.limits) or has no free slot of a check lock, each one held or owed to a run already in
its queue, the live hosts with a free slot take them at once; otherwise a host takes them only when it has more free
slots than this computer, the lower load per core breaking a tie. `colony batch --on <computer>` names the host, and
`--here` keeps them here unless no slot is free. With no live host they run here. The batch asks the picked hosts in
turn (pick: the most free slots first, the lower load per core breaking a tie), pushes the round's commit to a branch
of its own, and posts a check request on
the coordination issue (hosting's comments): the commit, the branch, the areas and the check command. The host takes it on its next pass: it fetches the commit into a
worktree of its own and runs the command there under its own locks, with the project's install first. It replies
with pass or fail, the exit code, the duration and the first failing lines, never an environment value (scrub). The
batch takes that reply as the round's result. A host that cannot run the command replies "can't run here: <why>",
and a host that does not take the request within hosting.PATIENCE is passed over: the batch tries the next host, and
with none left it waits in this computer's queue, in arrival order and with no time-out (capacity.hold). A host is never
asked a round it can't run (unfit): one on a system the batch's uv lockfiles leave out gets none (lock_limits), one
whose status says it has no `check_env_file` gets no round of an area `check_env_areas` names, one whose install
refused the lockfile gets no later round, and one that replied "can't run here" for an area gets no round of it again
in that batch, until a --resume. When
every picked host is unfit, the batch says so at once, with each host's reason, and the round runs here. A round of
an area `[checks] probes` names goes only to a computer whose probe says it can install it (installable); with
none, the batch stops (Nowhere) and fails no round.
"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from colony import cli, portable

NOT_FOUND = (127, 9009)  # a shell's "command not found", on POSIX and on Windows
LINES = 12  # the failing lines a reply carries
HIDDEN_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASS|AUTH|CREDENTIAL|DATABASE_URL|DSN", re.I)
running: set[str] = set()  # the check requests this host runs now, so a later pass never takes one twice


def free_slots(config: dict) -> int:
    """How many batch check runs can start here now: the fewest free slots among the locks they hold (batch_locks),
    less the runs already waiting in each one's queue, which go first."""
    from colony import capacity, checks

    return min((count - len(capacity.holders(name)) - len(capacity.lock_queue(name))
                for name, count in checks.batch_locks(config)), default=0)


def room(status) -> tuple[int, float]:
    """A host's free test slots and its load per core, from its status comment's host part."""
    host = getattr(status, "host", None) or {}
    return int(host.get("tests_free") or 0), float(host.get("load") or 0.0) / max(1, int(host.get("cores") or 1))


def pick(alive: list, tried: set[str]) -> list:
    """The live hosts with a free test slot, not yet tried, the most free slots first, the lower load per core breaking
    a tie."""
    from colony import hosting

    found = [status for status in hosting.hosts(alive) if status.computer not in tried and room(status)[0] > 0]
    return sorted(found, key=lambda status: (-room(status)[0], room(status)[1]))


def local_room(config: dict) -> tuple[int, bool, float]:
    """This computer's free test slots (free_slots), whether it is past its load limit (capacity.limits) and its load
    per core."""
    from colony import capacity

    machine = capacity.machine(config)
    found = capacity.limits(config, machine)
    return free_slots(config), bool(found["busy"]), (machine.load or 0.0) / max(1, machine.cores)


def place(config: dict, alive: list, on: str = "", here: bool = False,
          local: tuple[int, bool, float] | None = None) -> tuple[list, str]:
    """Where a batch round's checks run: the live hosts to ask, in turn, and why; ([], "") runs them here. `on` names
    a host outright (`colony batch --on`), and this computer's own name keeps them here. `here` (`--here`) sends them
    to a host only when no test slot is free here. Otherwise, while this computer has no free slot or is past its load
    limit, every live host with a free slot is asked, the roomiest first; else only those with more room than this
    computer: more free slots, the lower load per core breaking a tie. `local` is this computer's (local_room)."""
    from colony import hosting

    if on:
        if on == presence_computer():
            return [], ""
        found = [status for status in hosting.hosts(alive) if status.computer == on]
        return found, f"--on names {on}" if found else ""
    found = pick(alive, set())
    if not found:
        return [], ""
    free, busy, load = local or local_room(config)
    if free <= 0:
        return found, "no free test slot here"
    if here:
        return [], ""
    if busy:
        return found, "this computer is past its load limit"
    roomier = [status for status in found if (room(status)[0], -room(status)[1]) > (free, -load)]
    return roomier, "it has more room than this computer" if roomier else ""


# The batch's side

# What uv, pip and npm say when a lockfile or a package leaves this computer's platform out, so its install can never
# pass here: batch.Batch.install then moves the batch to a live host that fits (fitting_hosts), or names them.
LOCK_PLATFORM = re.compile(r"platform is not compatible with the lockfile|lockfile's supported environments"
                           r"|doesn't support the current platform|unsupported platform|EBADPLATFORM", re.IGNORECASE)


def fitting_hosts(config: dict, alive: list, root: Path | None = None) -> list[str]:
    """The live hosts that may run a batch whose install fails on this computer's platform (LOCK_PLATFORM), by name:
    those on another system than this one that every lockfile in `root` installs on (lock_systems), narrowed to the
    systems every `[placement]` entry allows when any is left. A host whose status names no system is left out, since
    nothing says it fits."""
    from colony import host, hosting, presence

    systems = (set(presence.OS_NAMES) - {host.system()}) & lock_systems(root)
    for allowed in hosting.placement(config).values():
        systems = (systems & set(allowed)) or systems
    return sorted({status.computer for status in hosting.hosts(alive)
                   if str((status.host or {}).get("os") or "") in systems})


# A uv lockfile's `supported-markers`, which `[tool.uv] environments` writes: the platforms its install runs on. Each
# marker's system comes from sys_platform, platform_system or os_name, as Python names them on each system.
SUPPORTED = re.compile(r"^supported-markers\s*=\s*\[(.*?)\]", re.MULTILINE | re.DOTALL)
MARKER_VALUES = {"windows": {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt"},
                 "darwin": {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix"},
                 "linux": {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix"}}
MARKER_TOKEN = re.compile(r"\s*(?:(?P<paren>[()])|(?P<join>and|or)\b|(?P<left>[A-Za-z_][\w.]*|'[^']*'|\"[^\"]*\")\s*"
                          r"(?P<op>===|==|!=|<=|>=|~=|<|>|not\s+in\b|in\b)\s*(?P<right>[A-Za-z_][\w.]*|'[^']*'|\"[^\"]*\"))")


def lock_systems(root: Path | None) -> set[str]:
    """The systems every lockfile in `root` installs on: each limiting one's systems (lock_limits) in common, every
    system when none limits or `root` is None."""
    from colony import presence

    systems = set(presence.OS_NAMES)
    for found in lock_limits(root).values():
        systems &= found
    return systems


def lock_limits(root: Path | None) -> dict[str, set[str]]:
    """Each uv lockfile git tracks in `root` whose `supported-markers` leave a system out, by its path, with the
    systems it installs on. A lockfile that can't be read, or a marker that can't be parsed, leaves nothing out, so a
    host is never kept off a round on a guess."""
    if root is None or not Path(root).is_dir():
        return {}
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--", "uv.lock", "*/uv.lock"], cwd=root,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found = {}
    for name in (listed.stdout.split("\0") if listed.returncode == 0 else []):
        try:
            text = (Path(root) / name).read_text(encoding="utf-8").split("[[package]]", 1)[0] if name else ""
        except OSError:
            continue
        if text and (supported := SUPPORTED.search(text)):
            markers = re.findall(r"\"((?:[^\"\\]|\\.)*)\"", supported.group(1))
            systems = {system for marker in markers for system in marker_systems(marker)}
            if markers and systems != set(MARKER_VALUES):
                found[name] = systems
    return found


def marker_systems(marker: str) -> set[str]:
    """The systems a PEP 508 marker allows. A comparison of anything but sys_platform, platform_system or os_name, such
    as platform_machine, counts as true on every system, and a marker this can't parse allows every system."""
    tokens, at = [], 0
    while at < len(marker.rstrip()):
        token = MARKER_TOKEN.match(marker, at)
        if not token:
            return set(MARKER_VALUES)
        tokens.append(token)
        at = token.end()
    try:
        return {system for system, values in MARKER_VALUES.items() if marker_true(tokens, values)}
    except (IndexError, ValueError):
        return set(MARKER_VALUES)


def marker_true(tokens: list, values: dict[str, str]) -> bool:
    """Whether the marker `tokens` (MARKER_TOKEN) holds on a system whose marker variables are `values`: `or` of
    `and`s of comparisons and parenthesized markers. Raises ValueError on a marker it can't read."""
    at = 0

    def compare(token) -> bool:
        left, op, right = token["left"], re.sub(r"\s+", " ", token["op"]), token["right"]
        name, value = (left, right) if left[0] not in "'\"" else (right, left)
        if name[0] in "'\"" or value[0] not in "'\"":
            raise ValueError(token.group(0))
        if name not in values:
            return True
        given, wanted = values[name], value[1:-1]
        if op in ("==", "==="):
            return given == wanted
        if op == "!=":
            return given != wanted
        if op in ("in", "not in"):
            inside = (given in wanted) if name == left else (wanted in given)
            return inside if op == "in" else not inside
        return True

    def atom() -> bool:
        nonlocal at
        token, at = tokens[at], at + 1
        if token["paren"] == "(":
            held = either()
            if tokens[at]["paren"] != ")":
                raise ValueError("unclosed (")
            at += 1
            return held
        if token["op"] is None:
            raise ValueError(token.group(0))
        return compare(token)

    def both() -> bool:
        nonlocal at
        held = atom()
        while at < len(tokens) and tokens[at]["join"] == "and":
            at += 1
            held = atom() and held
        return held

    def either() -> bool:
        nonlocal at
        held = both()
        while at < len(tokens) and tokens[at]["join"] == "or":
            at += 1
            held = both() or held
        return held

    result = either()
    if at != len(tokens):
        raise ValueError("trailing tokens")
    return result


def env_file_here(config: dict) -> bool:
    """Whether this computer can run a check that needs [project] check_env_file: none is set, or the file is here
    (batch.env_file, strict, as run_here asks). A host's status says it (host.status), so a batch never asks it a round
    it would decline for want of the file (unfit)."""
    from colony import batch

    try:
        batch.env_file(config, Path(cli.repo_root()), strict=True)
    except (cli.ColonyError, OSError):
        return False
    return True


# Which areas a computer can install: each `[checks] probes` command, run on that computer, passes only where its area's
# checks can install, such as `python3 tools/agent_checks.py backend --can-run`. A host states each probed area's newest result in
# its status (host.status), from its probe or its newest passing check of that area (note_check), and a batch places a
# round only where every probed area of it can install (placed). An area with no probe places as before.
PROBE_EVERY = 3600  # how long a probe's result stands before this computer runs it again
PROBE_LIMIT = 600  # the seconds a probe may run before it counts as failed
ABLE = "able"  # ~/.colony/<project>/able.json: each probed area's newest result on this computer


class Nowhere(Exception):
    """No computer can install a round's areas: neither this one nor any live host, by its probe or its status."""


def probes(config: dict) -> dict[str, str]:
    """`[checks] probes`: each check area's probe, the command that passes only where that area's checks install."""
    return {str(area): str(cmd) for area, cmd in (config.get("checks", {}).get("probes") or {}).items() if cmd}


def able_here(config: dict, root: Path | None = None, now: float | None = None) -> dict[str, bool]:
    """Whether this computer can install each probed area (probes): its newest result, a probe's or a passing check's
    (note_check), run again past PROBE_EVERY or once the probe's command changed. Empty when no area has a probe."""
    from colony import capacity, wait

    found = probes(config)
    if not found:
        return {}
    now = time.time() if now is None else now
    path = capacity.state(config["project"]["name"], ABLE)
    held = wait.read_json(path, {})
    held = {area: record for area, record in (held if isinstance(held, dict) else {}).items()
            if area in found and isinstance(record, dict)}
    for area, probe in found.items():
        record = held.get(area) or {}
        if record.get("probe") != probe or now - float(record.get("at") or 0) >= PROBE_EVERY:
            held[area] = {"ok": probe_passes(config, probe, root), "at": now, "probe": probe, "how": "probe"}
    wait.write_json(path, held)
    return {area: bool(held[area]["ok"]) for area in found}


def probe_passes(config: dict, probe: str, root: Path | None = None) -> bool:
    """Whether a probe passes here, in the repo's main checkout, within PROBE_LIMIT seconds."""
    from colony import batch

    root = root or Path(cli.repo_root())
    try:
        command, shell, env = portable.shell(probe, batch.checks_env(config, root))
        return subprocess.run(command, shell=shell, cwd=root, env=env, capture_output=True,
                              timeout=PROBE_LIMIT).returncode == 0
    except (cli.ColonyError, OSError, subprocess.SubprocessError):
        return False


def note_check(config: dict, areas, now: float | None = None) -> None:
    """A check that passed here installed its areas: note each probed one as able, so a host whose probe failed
    once says it can again from its newest passing check. `areas` empty means every area."""
    from colony import batch, capacity, wait

    found = probes(config)
    passed = [area for area in (areas or batch.check_areas(config)) if area in found]
    if not passed:
        return
    path = capacity.state(config["project"]["name"], ABLE)
    held = wait.read_json(path, {})
    held = held if isinstance(held, dict) else {}
    for area in passed:
        held[area] = {"ok": True, "at": time.time() if now is None else now, "probe": found[area], "how": "check"}
    wait.write_json(path, held)


def probed(config: dict, areas) -> list[str]:
    """The areas of a round of `areas` (none: every area) that have a probe, and so place only where they install."""
    from colony import batch

    found = probes(config)
    return [area for area in (areas or batch.check_areas(config)) if area in found]


def installs(status, areas: list[str]) -> tuple[bool | None, str]:
    """Whether a host can install each of the probed `areas`, by its status: False with the first area it says it
    can't, None with the first area it says nothing of, as a host from before this release states no areas, else
    True."""
    stated = (status.host or {}).get("areas")
    stated = stated if isinstance(stated, dict) else {}
    if no := next((area for area in areas if area in stated and not stated[area]), ""):
        return False, no
    if unsaid := next((area for area in areas if area not in stated), ""):
        return None, unsaid
    return True, ""


INSTALL = "(install)"  # a refusal that keeps a host off every round: its install refused the lockfile (LOCK_PLATFORM)


def refusals(b) -> dict:
    """The batch's "can't run here" replies so far, kept in its state until a `--resume` (batch.resume) clears them:
    computer -> {area, "*" for a round of every area, or INSTALL for every round: the host's reason}."""
    state = getattr(b, "state", None)
    if state is None:
        b.state = state = {}
    return state.setdefault("cant_run", {})


def refused(b, computer: str, areas, why: str) -> None:
    """Note a host's "can't run here" for `areas`, so no later round of them in this batch asks it again. One whose
    install refused the lockfile's platforms (LOCK_PLATFORM) can run no round of any area, so it is noted as INSTALL,
    and no later round asks it."""
    with getattr(b, "lock", None) or contextlib.nullcontext():
        found = refusals(b).setdefault(computer, {})
        for area in ([INSTALL] if LOCK_PLATFORM.search(why) else list(areas) if areas else ["*"]):
            found[area] = why
        if callable(save := getattr(b, "save", None)):
            save()


def unfit(b, status, areas) -> str:
    """Why `status`'s host can't run a round of `areas` (none: every area), or "" when nothing says so: its status says
    it has no check_env_file and the round needs it (batch.env_needed_by), or it replied "can't run here" earlier in
    this batch for one of the areas, or for any area when the round checks them all. A refused round of every area
    keeps the host off later rounds of every area only: which area it failed on is unknown, so a narrower round asks
    it again, and its reply, when it can't, is noted for those areas. A host whose status doesn't say whether it has
    the file, from before that field, gets the round, as before. A host on a system the batch worktree's lockfiles
    leave out (lock_limits) gets no round at all, as one whose install refused the lockfile earlier (INSTALL); a host
    whose status names no system gets it."""
    from colony import batch

    system = str((status.host or {}).get("os") or "")
    if system and (limits := {name: found for name, found in lock_limits(getattr(b, "wt", None)).items()
                              if system not in found}):
        name, found = next(iter(sorted(limits.items())))
        return f"its system, {system}, is one {name} leaves out: it installs on {', '.join(sorted(found))}"
    if (status.host or {}).get("env_file") is False and (needs := batch.env_needed_by(b.config, areas)):
        return f"it has no check_env_file, which {needs} needs"
    able, area = installs(status, probed(b.config, areas))
    if able is False:
        return f"it can't install the {area} area: its probe failed there ([checks] probes)"
    earlier = refusals(b).get(status.computer) or {}
    hit = next((area for area in [INSTALL, *(areas or list(earlier))] if area in earlier), None)
    if hit is not None:
        return f"it replied can't run here earlier in this batch: {earlier[hit]}"
    return ""


def fit(b, hosts: list, areas) -> tuple[list, str]:
    """The hosts that may run a round of `areas`, in order, and, when every one was left out, each one's reason."""
    kept, why = [], []
    for status in hosts:
        if reason := unfit(b, status, areas):
            why.append(f"{status.computer}: {reason}")
        else:
            kept.append(status)
    return kept, "" if kept or not why else "no host can run them (" + "; ".join(why) + ")"


def placed(b, areas=None, r: int | None = None) -> tuple[list, list, str]:
    """For batch round `r` of `areas` (none: every area): the live statuses, and the hosts its checks go to with why
    (place), from `colony batch`'s --on and --here, less the hosts that can't run it (fit). When none of them can, the
    batch says so at once and why names each host's reason. Nothing but here when the statuses can't be read or the
    batch's lead is not live, since a host runs only a live lead's checks."""
    from colony import presence

    lead = (b.lead or "").lower()
    if not lead:
        return [], [], ""
    try:
        alive = presence.everyone(b.config)[0]
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return [], [], ""
    if lead not in {status.name for status in alive if status.kind == "lead"}:
        return alive, [], ""
    hosts, why = place(b.config, alive, getattr(b, "on", ""), getattr(b, "here", False))
    which = f"round {r}'s" if r is not None else "a round's"  # a fixer's check names no round
    if (gated := probed(b.config, areas)) and not getattr(b, "on", "") and not getattr(b, "away", ""):
        return alive, *installable(b, alive, hosts, why, gated, areas, which)
    kept, none = fit(b, hosts, areas)
    if none and not getattr(b, "away", ""):  # a batch that runs only away stops, naming why
        print(f"colony batch {b.name}: {which} checks: {none}, so they run here", flush=True)
    return alive, kept, none or why


def installable(b, alive: list, hosts: list, why: str, gated: list[str], areas, which: str) -> tuple[list, str]:
    """placed for a round whose `gated` areas have a probe: only a computer that can install them all runs it. With
    this computer able, the hosts place picked that state they can (`hosts`, `why`), else here. With it unable, every
    live host that states it can, the roomiest first, though none has a free slot now. A host that states nothing of an
    area, from before this release, is asked only when no computer states it can, and the batch says so. With none
    able or unknown, Nowhere."""
    from colony import hosting

    here = able_here(b.config)
    cant = next((area for area in gated if not here.get(area)), "")
    if not cant:
        kept = [status for status in fit(b, hosts, areas)[0] if installs(status, gated)[0]]
        return kept, why if kept else ""
    every = sorted(hosting.hosts(alive), key=lambda status: (-room(status)[0], room(status)[1]))
    left, reasons = fit(b, every, areas)
    able = [status for status in left if installs(status, gated)[0]]
    if able:
        return able, f"this computer can't install the {cant} area ([checks] probes)"
    if left:
        names = ", ".join(status.computer for status in left)
        print(f"colony batch {b.name}: {which} checks: no computer states it can install the {cant} area, this one's "
              f"probe failed, so {names}, which state no areas, are asked", flush=True)
        return left, f"no computer states it can install the {cant} area"
    raise Nowhere(f"no computer can install the {cant} area: this one's probe failed ([checks] probes)"
                  + (f", and {reasons.removeprefix('no host can run them ')}" if reasons else ", and no host is live"))


def run_round(b, r: int, cmd: str, areas, head: str, *, alive: list | None = None, comments=None,
              sleep=time.sleep, now=time.time, hosts: list | None = None, why: str = "no free test slot here",
              ref: str = "HEAD") -> dict | None:
    """Run round r's checks on a host: each of `hosts` in turn (place), or each picked host when none are given, until
    one replies with a result. Returns the reply, with the host's computer, or None when no host took it, so the round
    runs here. `why` says why the hosts are asked. `ref` is what the batch worktree pushes for the host to fetch, which
    is `head`: its HEAD, or another commit, such as the start commit or a fixer's (batch.start_failures, check_fix)."""
    from colony import presence

    if alive is None:
        try:
            alive = presence.everyone(b.config)[0]
        except (cli.ColonyError, OSError, ValueError, KeyError):
            return None
    lead = (b.lead or "").lower()
    if not lead or lead not in {status.name for status in alive if status.kind == "lead"}:
        return None  # only a live lead's batch asks a host
    read = comments or (lambda: presence.read_comments(b.config))
    branch, sent = f"{b.tag}/check-{b.name}-r{r}-{head[:9]}", []
    hosts, none = fit(b, pick(alive, set()) if hosts is None else hosts, areas)
    if none:
        print(f"colony batch {b.name}: round {r}'s checks: {none}, so they run here", flush=True)
    try:
        return ask_hosts(b, r, cmd, areas, head, hosts, read, branch, lead, sent, sleep, now, why, ref)
    finally:
        if sent:
            drop_branch(b, branch, head)


def drop_branch(b, branch: str, head: str) -> None:
    """Delete the round's check branch once its checks end, only while it still holds the round's commit."""
    from colony import checks

    checks.delete_ci_branch(b.root, branch, head)


def ask_hosts(b, r, cmd, areas, head, hosts, read, branch, lead, sent, sleep, now, why, ref="HEAD") -> dict | None:
    """Ask each host in turn, sending the round's commit, `ref`, to `branch` once, before the first request, and noting
    it in `sent`."""
    from colony import hosting

    config, pushed = b.config, False
    for host in hosts:
        if why_not := unfit(b, host, areas):  # it replied can't run here to another round since the batch picked it
            print(f"colony batch {b.name}: round {r}'s checks skip {host.computer}: {why_not}", flush=True)
            continue
        if not pushed:
            b.git("push", "-u", "origin", f"{ref}:refs/heads/{branch}")
            pushed = True
            sent.append(branch)
        data = {"id": uuid.uuid4().hex[:12], "to": host.computer, "lead": lead, "batch": b.name, "round": r,
                "branch": branch, "commit": head, "areas": list(areas or []), "cmd": cmd,
                "person": b.person, "at": now()}
        hosting.post(config, hosting.body("check", data))
        print(f"colony batch {b.name}: round {r}'s checks: {why}, so {host.computer} is asked to run them", flush=True)
        reply = await_reply(config, data, read, b.person, round_limit(b), sleep, now)
        if reply is None:
            print(f"colony batch {b.name}: {host.computer} did not take round {r}'s checks within "
                  f"{hosting.PATIENCE // 60} minutes", flush=True)
            continue
        if reply.get("cant"):
            print(f"colony batch {b.name}: {host.computer} can't run round {r}'s checks: {reply['cant']}", flush=True)
            refused(b, host.computer, areas, str(reply["cant"]))
            continue
        return {**reply, "computer": host.computer}
    return None


def round_limit(b) -> float:
    """How long a taken request may run before the batch stops waiting: the round's cap, else six hours."""
    from colony import batch

    return batch.round_cap(b) or 6 * 3600


def await_reply(config: dict, data: dict, read, person: str, limit: float, sleep, now) -> dict | None:
    """Wait for a host's replies to one check request: None when it is not taken within hosting.PATIENCE, or its
    final reply. A reply counts only from one of the person's own logins."""
    from colony import hosting

    logins = hosting.own_logins(config, person)
    asked, taken = now(), None
    while True:
        for comment in read():
            if str((comment.get("user") or {}).get("login") or "").lower() not in logins:
                continue
            parsed = hosting.parse(comment.get("body", ""))
            if parsed and parsed[0] == "reply" and parsed[1]["id"] == data["id"]:
                if parsed[1].get("state") == "taken":
                    taken = taken or now()
                else:
                    return parsed[1]
        if taken is None and now() - asked > hosting.PATIENCE:
            return None
        if taken is not None and now() - taken > limit:
            return {"id": data["id"], "cant": f"no result after {int(limit // 60)} minutes"}
        sleep(hosting.SERVE_EVERY)


def result(b, r: int, cmd: str, reply: dict):
    """A host's reply as the round's result, (passed, line, failures, minutes), with checks-<r>.md written the way a
    run here writes it, plus one line that names the computer."""
    from colony import batch

    passed, computer = bool(reply.get("passed")), reply["computer"]
    lines = [str(line) for line in reply.get("lines") or []]
    last = str(reply.get("last") or "no output")
    failures = [] if passed else batch.parse_check_failures("\n".join(lines)) \
        or [batch.Finding("", 0, "checks failed: " + "; ".join(lines[:5] or [last]))]
    minutes = float(reply.get("seconds") or 0) / 60
    status = ("not run" if last.startswith(batch.ONLY_NOT_RUN) else "pass") if passed else "fail"
    note = f"ran on {computer}, in {minutes:.1f} minutes"
    (b.reports / f"checks-{r}.md").write_text("\n".join(
        [f"checks: {status}", "", f"`{cmd}` exited {reply.get('code')}: {last}", "",
         *batch.checks_facts(b, computer, minutes, "\n".join(lines), last)]
        + [f"- {f.text}" for f in failures]) + "\n", newline="\n")
    print(f"colony batch {b.name}: round {r}'s checks {note}: {status}", flush=True)
    return passed, f"{last} ({note})", failures, minutes


# The host's side


def take(config: dict, data: dict, person: str) -> str | None:
    """Start one check request in the background, once: reply that it is taken, run it (run_here), and reply with the
    result. Returns the taken line, or None when it already runs."""
    from colony import hosting

    if data["id"] in running:
        return None
    running.add(data["id"])
    hosting.post(config, hosting.body("reply", {"id": data["id"], "state": "taken",
                                                "text": f"taken: round {data.get('round')}'s checks of batch "
                                                        f"{data.get('batch')} run on {presence_computer()}"}))

    def work() -> None:
        try:
            reply = run_here(config, data)
        except (cli.ColonyError, OSError, ValueError, subprocess.SubprocessError) as e:
            reply = {"cant": scrub(config, str(e))[:300]}
        if reply.get("cant"):
            reply["text"] = f"can't run here: {reply['cant']}"
        for key in ("text", "last", "cant"):  # the reply goes on an issue, so no environment value rides along
            if isinstance(reply.get(key), str):
                reply[key] = scrub(config, reply[key])
        reply["lines"] = [scrub(config, str(line)) for line in reply.get("lines") or []]
        try:
            hosting.post(config, hosting.body("reply", {"id": data["id"], "state": "done", **reply}))
        finally:
            running.discard(data["id"])

    threading.Thread(target=work, name=f"check-{data['id']}", daemon=True).start()
    return f"took round {data.get('round')}'s checks of batch {data.get('batch')}"


def presence_computer() -> str:
    from colony import presence

    return presence.computer()


def run_here(config: dict, data: dict, root: Path | None = None) -> dict:
    """Fetch the request's commit into a worktree of this host's own, install, and run its check command there under
    this computer's own locks. Returns the reply's fields."""
    from colony import batch, capacity, checks, folders

    commit, branch, cmd = str(data.get("commit", "")), str(data.get("branch", "")), str(data.get("cmd", ""))
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit) or not cmd or not re.fullmatch(r"[\w./-]+", branch):
        return {"cant": "the request names no commit, branch or command"}
    root = root or Path(cli.repo_root())
    areas = [str(area) for area in data.get("areas") or []] if isinstance(data.get("areas"), list) else []
    if needs := batch.env_needed_by(config, areas):  # a check that needs the env file never runs here without it
        try:
            batch.env_file(config, root, strict=True)
        except cli.ColonyError as e:
            raise cli.ColonyError(f"{needs} needs the env file: {e}") from None

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)

    fetched = git("fetch", "origin", f"refs/heads/{branch}")
    if fetched.returncode:
        return {"cant": f"git fetch {branch} failed: {scrub(config, fetched.stderr.strip())[-300:]}"}
    wt = folders.worktree_path(config, f"check-{data['id']}")
    added = git("worktree", "add", "--detach", str(wt), commit)
    if added.returncode:
        return {"cant": f"git worktree add failed: {scrub(config, added.stderr.strip())[-300:]}"}
    try:
        env = batch.checks_env(config, root)
        if install := config["project"].get("install"):
            command, shell, run_env = portable.shell(install, env)
            done = subprocess.run(command, shell=shell, cwd=wt, env=run_env, capture_output=True, text=True)
            if done.returncode:
                return {"cant": f"the install exited {done.returncode}: "
                                f"{scrub(config, (done.stderr or done.stdout).strip(), env)[-300:]}"}
        note = {"pid": os.getpid(), "session": "", "command": f"{cli.NAME} host: batch {data.get('batch')}'s checks"}
        started = time.time()
        with capacity.hold_all(checks.batch_locks(config), None, note) as held:  # a batch's checks wait in line for good
            waited, started = time.time() - started, time.time()
            command, shell, run_env = portable.shell(cmd, {**env, **capacity.slot_env(held)})
            done = subprocess.run(command, shell=shell, cwd=wt, env=run_env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, errors="replace")
        seconds = time.time() - started
        output = scrub(config, done.stdout or "", env)
    finally:
        git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(wt, ignore_errors=True)
    fields = reply_fields(done.returncode, output, seconds, waited)
    if fields.get("passed"):
        note_check(config, areas)  # its install passed here, whatever its probe said
    return fields


def reply_fields(code: int, output: str, seconds: float, waited: float = 0.0) -> dict:
    """A finished run's reply: pass or fail, the code, the duration, the seconds it waited for a slot before it
    (`queued`), its last line and its first failing lines; a command this computer has not got is "can't run
    here"."""
    from colony import batch

    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    last = lines[-1].strip() if lines else "no output"
    if code in NOT_FOUND:
        return {"cant": f"the check command is not found here (exit {code}): {last[:200]}"}
    passed = code == 0
    if passed and batch.ran_nothing(output):
        last = f"{batch.ONLY_NOT_RUN}{last}"
    failing = [] if passed else [f.text for f in batch.parse_check_failures(output)][:LINES] or lines[-LINES:]
    return {"passed": passed, "code": code, "seconds": round(seconds, 1), "queued": round(waited, 1), "last": last[:300],
            "lines": [line[:300] for line in failing],
            "text": f"checks {'pass' if passed else 'fail'} on {presence_computer()} in {seconds / 60:.1f} minutes: "
                    f"{last[:200]}"}


def scrub(config: dict, text: str, env: dict | None = None) -> str:
    """Text with every secret-looking environment value hidden: the check env file's values, and each variable whose
    name says key, token, secret or password."""
    from colony import batch

    values = {value for name, value in (env or os.environ).items() if HIDDEN_NAME.search(name)}
    with contextlib.suppress(cli.ColonyError, OSError, KeyError):
        if (found := batch.env_file(config, Path(cli.repo_root()))) is not None:
            for line in found.read_text().splitlines():
                key, sep, value = line.strip().removeprefix("export ").partition("=")
                if sep and key and not key.startswith("#"):
                    values.add(value.strip().strip("'\""))
    for value in sorted((value for value in values if len(value) >= 6), key=len, reverse=True):
        text = text.replace(value, "[hidden]")
    return text
