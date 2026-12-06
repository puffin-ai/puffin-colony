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
with none left it waits in this computer's queue, in arrival order and with no time-out (capacity.hold).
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


def fitting_hosts(config: dict, alive: list) -> list[str]:
    """The live hosts that may run a batch whose install fails on this computer's platform (LOCK_PLATFORM), by name:
    those on another system than this one, narrowed to the systems every `[placement]` entry allows when any is left.
    A host whose status names no system is left out, since nothing says it fits."""
    from colony import host, hosting, presence

    systems = set(presence.OS_NAMES) - {host.system()}
    for allowed in hosting.placement(config).values():
        systems = (systems & set(allowed)) or systems
    return sorted({status.computer for status in hosting.hosts(alive)
                   if str((status.host or {}).get("os") or "") in systems})


def placed(b) -> tuple[list, list, str]:
    """For a batch round: the live statuses, and the hosts its checks go to with why (place), from `colony batch`'s
    --on and --here; nothing but here when the statuses can't be read or the batch's lead is not live, since a host
    runs only a live lead's checks."""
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
    return alive, *place(b.config, alive, getattr(b, "on", ""), getattr(b, "here", False))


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
    hosts = pick(alive, set()) if hosts is None else hosts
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
        [f"checks: {status}", "", f"`{cmd}` exited {reply.get('code')}: {last}", "", f"- {note}"]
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
    return reply_fields(done.returncode, output, seconds, waited)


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
