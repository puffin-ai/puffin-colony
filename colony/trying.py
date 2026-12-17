"""`colony try`: start a project's latest work on the person's own computer, with no gate.

It checks out the code asked for, the integration branch by default, a pull request's head or a branch, in a
worktree of its own, `<worktrees>/<project>-try`, and runs `[try] start` there in a process group of its own. The pid
it started goes in the repo's state folder, `try.json`, with the time that process started. Run again, it stops only
the processes that file names, with their groups, then starts the new code: it never stops a process by its name or a
pattern, so it can't end a Claude Code session, a terminal or another project's server. A pid whose process started
at another time than the one recorded belongs to another program now, after a restart or a crash, and is left alone.

Then it says whether what it started is ready, with the checks a preview makes before the person is asked to look
(preview.revision, preview.route): the try worktree holds the commit fetched, and `[try] address` answers within
READY_SECONDS. It says "Try blocked" and why, and exits 1, when the start command ended with nothing left running or
the address never answered; with no address, that it can't tell. The time until the address answered is printed apart
from the start.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from colony import checks, folders, portable
from colony.cli import NAME, CONFIG_NAME, DIR, ColonyError, repo_root

RECORD = "try.json"
LOG = "try.log"
LOCK = "try.lock"
WORKTREE = "try"
READY_SECONDS = 60  # how long try waits for `[try] address` to answer before it says it is blocked
READY_EVERY = 0.5  # seconds between its asks of the address
MISSING = (f"`{NAME} try` needs a [try] section in {DIR}/{CONFIG_NAME}, such as\n"
           "  [try]\n"
           '  start = "npm run dev"               # the command that starts the project, run in the try worktree\n'
           '  address = "http://localhost:3000"   # optional: where to open it once it runs')


def settings(config: dict) -> tuple[str, str]:
    """`[try] start` and `[try] address`, refusing with what to fill when start is missing."""
    table = config.get("try") or {}
    start = table.get("start") or ""
    address = table.get("address") or ""
    if not isinstance(start, str) or not isinstance(address, str):
        raise ColonyError(f"[try] start and address are strings\n{MISSING}")
    if not start.strip():
        raise ColonyError(MISSING)
    return start.strip(), address.strip()


def git(root: Path, *arguments: str) -> str:
    """Run git in `root` and return its output, refusing with git's own words when it fails."""
    run = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True)
    if run.returncode != 0:
        raise ColonyError(f"git {' '.join(arguments)}: {(run.stderr or run.stdout).strip()}")
    return run.stdout.strip()


def source(config: dict, what: str | None) -> tuple[str, str]:
    """What to fetch for `what`, and how to name it: the integration branch when it is None, a pull request's head
    for a number such as 412 or #412, else the branch of that name."""
    from colony import branches

    if not what:
        integration = branches.names(config).integration
        return integration, integration
    number = what.removeprefix("#")
    if number.isdigit():
        return f"pull/{number}/head", f"pull request #{number}"
    return what, what


def fetch(root: Path, ref: str) -> str:
    """Fetch `ref` from origin and return its commit."""
    git(root, "fetch", "--quiet", "origin", ref)
    return git(root, "rev-parse", "FETCH_HEAD^{commit}")


def started_at(pid: int) -> str | None:
    """When the process `pid` started, as this system counts it, or None when none runs: Windows' creation time
    (GetProcessTimes), Linux's start time in clock ticks (/proc/<pid>/stat, field 22), else `ps -o lstart=`. Only a
    match matters: the same pid with another start time is another process."""
    if not checks.alive(pid):
        return None
    if portable.WINDOWS:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]  # creation, exit, kernel and user time
            if not kernel32.GetProcessTimes(wintypes.HANDLE(handle), *(ctypes.byref(t) for t in times)):
                return None
            return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        pass
    run = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
    return run.stdout.strip() or None


def group_runs(pid: int) -> bool:
    """On macOS and Linux, whether a process group with the id `pid` still has a process of this user's in it."""
    if portable.WINDOWS:
        return False
    try:
        os.killpg(pid, 0)
    except OSError:
        return False
    return True


def ours(entry: dict) -> bool:
    """Whether a recorded process, or what it started, is still try's to stop. Its pid must run with the start time
    recorded for it. On macOS and Linux, a group whose first process ended, as a start command that hands its server
    off does, is try's too while it has a process left: no new process takes a pid while a group of that id lives.
    Only a program that took the pid after try's whole group ended, and whose own first process ended too while its
    group runs on, would look the same."""
    pid, started = entry.get("pid"), entry.get("started")
    if not isinstance(pid, int) or not started:
        return False
    if not portable.WINDOWS:
        # A start command that ended while this run still holds it is a zombie, which Linux reads as running with its
        # old start time. Collecting it here leaves only its group to ask about.
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return group_runs(pid)
        except OSError:
            pass  # not this process's child, as in a later run
    now = started_at(pid)
    if now is not None:
        return now == started
    return group_runs(pid)


def stop_recorded(record: Path) -> tuple[list[int], list[int]]:
    """Stop each process the last run recorded, with its group, and only those. Returns the pids it stopped, and the
    ones that had ended, whose group it can't reach on Windows."""
    from colony import wait

    entry = wait.read_json(record, {}) or {}
    entries = [e for e in entry.get("pids", []) if isinstance(e, dict)]
    stopped = [e["pid"] for e in entries if ours(e)]
    for pid in stopped:
        checks.stop_pid_group(pid)
    ended = [e["pid"] for e in entries if isinstance(e.get("pid"), int) and e["pid"] not in stopped
             and started_at(e["pid"]) is None]
    record.unlink(missing_ok=True)
    return stopped, ended


def checkout(config: dict, root: Path, sha: str) -> Path:
    """Put the try worktree on `sha`, making it when it is missing, and discarding what changed in it."""
    folders.ready(config, root)
    path = folders.worktree_path(config, WORKTREE)
    if not (path / ".git").exists():
        git(root, *folders.worktree_arguments(root, path, "--detach", start=sha))
    else:
        git(path, "checkout", "--quiet", "--detach", "--force", sha)
        git(path, "clean", "--quiet", "-fd")
    return path


def start(command: str, worktree: Path, log: Path) -> int:
    """Run `command` in `worktree`, in a process group of its own that outlives this one, its output in `log`."""
    args, use_shell, env = portable.shell(command, None)
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out:
        proc = portable.start_group(args, shell=use_shell, env=env, cwd=str(worktree), stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT)
    return proc.pid


def ready(worktree: Path, sha: str, address: str, entry: dict, began: float) -> dict:
    """Whether what try started is ready, as {"ok", "detail", "checks", "seconds"}: the revision check, the try
    worktree's HEAD is the commit fetched, then the route check, `address` answering, asked every READY_EVERY seconds
    for READY_SECONDS. `ok` is False when a check fails or the start command ended with nothing of its left running,
    and None with no address to ask."""
    from colony import preview

    head = git(worktree, "rev-parse", "HEAD")
    checks_made = {"revision": {"ok": head == sha, "detail": f"the try worktree holds {sha[:9]}" if head == sha else
                                f"the try worktree is at {head[:9]}, not {sha[:9]}, the commit fetched"}}
    if head != sha:
        return {"ok": False, "detail": checks_made["revision"]["detail"], "checks": checks_made}
    if not address.startswith(("http://", "https://")):
        return {"ok": None, "checks": checks_made, "detail": f"[try] address {address!r} is no http:// address, so "
                "whether it answers can't be checked" if address else "no [try] address, so whether it answers "
                "can't be checked"}
    while True:
        answer = preview.route(address)
        if answer["ok"]:
            checks_made["route"] = answer
            return {"ok": True, "detail": answer["detail"], "checks": checks_made,
                    "seconds": round(time.monotonic() - began)}
        if not ours(entry):
            checks_made["route"] = answer
            return {"ok": False, "detail": f"the start command ended and nothing it started still runs; "
                                           f"{answer['detail']}", "checks": checks_made}
        if time.monotonic() - began >= READY_SECONDS:
            checks_made["route"] = answer
            return {"ok": False, "detail": f"{answer['detail']} within {READY_SECONDS} s of the start",
                    "checks": checks_made}
        time.sleep(READY_EVERY)


def last_lines(log: Path, count: int = 3) -> str:
    """The start command's last lines of output, joined, for a blocked try's reason; "" with none."""
    try:
        lines = log.read_text(errors="replace").strip().splitlines()
    except OSError:
        return ""
    return " / ".join(line.strip() for line in lines[-count:])[:400]


def run(config: dict, args) -> int:
    """`colony try [dev|<pr>|<branch>]`: stop what the last run started, start the code asked for, and say whether
    it is ready (ready): 0 when it is or can't be told, 1 when it is blocked."""
    from colony import wait

    command, address = settings(config)
    root = repo_root()
    ref, label = source(config, getattr(args, "what", None))
    sha = fetch(root, ref)
    folder = wait.state_folder(config["project"]["name"])
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / LOCK, "a") as handle, portable.lock(handle):  # a second try waits for this one
        record = folder / RECORD
        stopped, ended = stop_recorded(record)
        if stopped:
            print(f"{NAME}: stopped what the last try started, pid {', '.join(map(str, stopped))}")
        if ended and portable.WINDOWS:
            print(f"{NAME}: pid {', '.join(map(str, ended))} from the last try had ended, so a server it left running "
                  "still runs: [try] start must keep running while the project runs")
        worktree = checkout(config, root, sha)
        began = time.monotonic()
        pid = start(command, worktree, folder / LOG)
        entry = {"pid": pid, "started": started_at(pid)}
        held = {"pids": [entry], "ref": ref, "sha": sha, "worktree": str(worktree), "at": time.time()}
        wait.write_json(record, held)
    print(f"{NAME}: {label} at {sha[:9]} started in {worktree}, pid {pid}; its output goes to {folder / LOG}")
    sys.stdout.flush()
    found = ready(worktree, sha, address, entry, began)
    wait.write_json(record, dict(held, ready=found))
    checked = "; ".join(check["detail"] for check in found["checks"].values())
    if found["ok"] is False:
        said = last_lines(folder / LOG)
        print(f"{NAME}: Try blocked: {label} at {sha[:9]}: {found['detail']}"
              + (f". Its last output: {said}" if said else ""))
    elif found["ok"]:
        print(f"{NAME}: ready: open {address} ({label} at {sha[:9]}; answered {found['seconds']} s after the start; "
              f"checked: {checked})")
    else:
        print(f"{NAME}: started, not checked: {found['detail']} (checked: {checked})")
    print(f"{NAME}: run `{NAME} try` again to stop it and start the newest code")
    return 1 if found["ok"] is False else 0


def add_command(sub) -> None:
    p = sub.add_parser("try", help="start the latest work on this computer from [try] start, with no gate: the "
                                   "integration branch, a pull request or a branch, in its own worktree; run again, "
                                   "it stops only what it started")
    p.add_argument("what", nargs="?", metavar="dev|<pr>|<branch>",
                   help="what to start: a pull request's number or a branch, the integration branch by default")
    p.set_defaults(run=run)
