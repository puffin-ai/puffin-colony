"""`colony try`: start a project's latest work on the person's own computer, with no gate.

It checks out the code asked for, the integration branch by default, a pull request's head or a branch, in a
worktree of its own, `<worktrees>/<project>-try`, and runs `[try] start` there in a process group of its own. The pid
it started goes in the repo's state folder, `try.json`. Run again, it stops only the pids that file names, with their
groups, then starts the new code: it never stops a process by its name or a pattern, so it can't end a Claude Code
session, a terminal or another project's server.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from colony import checks, folders, portable
from colony.cli import NAME, CONFIG_NAME, DIR, ColonyError, repo_root

RECORD = "try.json"
LOG = "try.log"
WORKTREE = "try"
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


def own_group(pid: int) -> bool:
    """Whether `pid` still runs as the leader of the group try started it in. A pid reused by another program since
    is left alone; Windows has no groups, so there it only has to run."""
    if not checks.alive(pid):
        return False
    if portable.WINDOWS:
        return True
    try:
        return os.getpgid(pid) == pid
    except OSError:
        return False


def stop_recorded(record: Path) -> list[int]:
    """Stop each pid the last run recorded, with its group, and only those. Returns the pids it stopped."""
    from colony import wait

    entry = wait.read_json(record, {}) or {}
    pids = [pid for pid in entry.get("pids", []) if isinstance(pid, int)]
    stopped = [pid for pid in pids if own_group(pid)]
    for pid in stopped:
        checks.stop_pid_group(pid)
    record.unlink(missing_ok=True)
    return stopped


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


def run(config: dict, args) -> int:
    """`colony try [dev|<pr>|<branch>]`: stop what the last run started, then start the code asked for."""
    from colony import wait

    command, address = settings(config)
    root = repo_root()
    ref, label = source(config, getattr(args, "what", None))
    sha = fetch(root, ref)
    folder = wait.state_folder(config["project"]["name"])
    record = folder / RECORD
    stopped = stop_recorded(record)
    if stopped:
        print(f"{NAME}: stopped what the last try started, pid {', '.join(map(str, stopped))}")
    worktree = checkout(config, root, sha)
    pid = start(command, worktree, folder / LOG)
    wait.write_json(record, {"pids": [pid], "ref": ref, "sha": sha, "worktree": str(worktree), "at": time.time()})
    print(f"{NAME}: {label} at {sha[:9]} runs in {worktree}, pid {pid}; its output goes to {folder / LOG}")
    if address:
        print(f"{NAME}: open {address}")
    print(f"{NAME}: run `{NAME} try` again to stop it and start the newest code")
    return 0


def add_command(sub) -> None:
    p = sub.add_parser("try", help="start the latest work on this computer from [try] start, with no gate: the "
                                   "integration branch, a pull request or a branch, in its own worktree; run again, "
                                   "it stops only what it started")
    p.add_argument("what", nargs="?", metavar="dev|<pr>|<branch>",
                   help="what to start: a pull request's number or a branch, the integration branch by default")
    p.set_defaults(run=run)
