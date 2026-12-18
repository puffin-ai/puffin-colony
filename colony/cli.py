"""Puffin Colony's command line: one command for a repo's whole software life cycle.

`colony` alone runs setup the first time (the repo has no .colony/colony.toml) and opens the lead every time after.
Inside a Claude Code session ($CLAUDECODE), plain `colony` makes that session the lead instead of opening one (here):
a session a person types into is a lead, and never asks what it is.
`colony join <name>` opens a builder on another computer. The lead and the builders use `open`, `wait`, `batch`
and `status`, and the lead opens a researcher or the spec agent with `research` and `spec`. In hack mode,
`colony merge <branch>` lands a branch after the fast check (merge.py). The cycle's commands (cycle.py, board.py),
the knowledge checks (vault.py) and the guards (guards.py) add their own. The repo's `[project] mode`, hack, solo or
startup, picks the defaults in modes/<mode>.toml that colony.toml overrides. Every command finds the repo with
`git rev-parse --show-toplevel`, and outside a checkout runs in a repo it remembers (repos.py). Python 3.11+
standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from colony import __version__, portable

NAME = "colony"
DISPLAY = "Puffin Colony"
DIR = f".{NAME}"  # the folder a host repo keeps Colony's files in: the config, rules, playbook and reports
CONFIG_NAME = f"{NAME}.toml"
SESSION_ENV, PERSON_ENV = f"{NAME.upper()}_SESSION", f"{NAME.upper()}_PERSON"
BUILD_ENV = f"{NAME.upper()}_BUILD"  # set in a `colony build` session, which a Colony identity names for the guards
# The hooks a build session skips: they show a lead's or helper's lines, orders and handover, which a headless builder
# or reviewer has none of. The guards still hold it.
BUILD_QUIET = (["session-hook"], ["hooks", "unread"], ["hooks", "prompted"], ["hooks", "asking"],
               ["hooks", "stopped"], ["hooks", "ended"], ["hooks", "tasks"])
CLAUDE_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"  # Claude Code gives each command and hook its session's id
CLAUDE_SESSION_ID = re.compile(r"[A-Za-z0-9-]{1,100}")
LEAD = "lead"
ORCHESTRATOR = "orchestrator"  # an orchestrator's name is <person>-<area>-orchestrator, and it runs as a lead
LEAD_PROMPT = ("Run `colony` and do what it prints, then run `colony playbook lead`, your part of {dir}/playbook.md, "
               "and start. Reproduce a bug report yourself, under the conditions the reporter had, before you fix it "
               "or make its card.")
BUILDER_PROMPT = ("Run `colony playbook builder`, your part of {dir}/playbook.md. You are {builder}. Start the wait. "
                  "Before you change anything on a card, study its files and the pages that decide them. A bug card "
                  "starts with the diagnosing-bugs skill: reproduce the bug before you edit.")
# The playbook sections each role reads at start (`colony playbook <role>`): its own, and the shared ones it needs.
# The intro comes first; any other section prints by its name.
PLAYBOOK_ROLES = {"lead": ("Lead", "Build", "Lines", "Stop list", "Talking with the person", "The person's words", "Recovery"),
                  "builder": ("Builder", "Lines", "Stop list"),
                  "orchestrator": ("Orchestrator", "Requests", "Needs you", "Lines", "Stop list",
                                   "Talking with the person", "The person's words", "Recovery"),
                  "hack": ("Hack", "Lines", "Stop list", "Talking with the person")}
# The skills `colony playbook <name>` prints, which the prompt hook names when the person asks for one (boot.PHRASES):
# a skill only the person may invoke can't be loaded by the model, so the hook's line runs this instead.
PLAYBOOK_SKILLS = ("sharpen", "reframe", "stretch", "grill-me")
# A builder's prompt when `colony open` continues its last conversation (recover.continuable): it knows the playbook.
CONTINUE_PROMPT = ("You are {builder}, and `{name} open` continued your last conversation, which still has room. "
                   "Start the wait again and carry on from your last line.")
# A small card's first prompt (cards.starts_lean): the card, its paths and their rule lines follow it, so the builder
# starts with no reading call.
LEAN_PROMPT = ("You are {builder}, on card #{card}, a small card. Start the wait, run `{name} take {card}` and make "
               "the worktree it prints. Start from this card and the files it names, and read anywhere in the repo the "
               "change needs; skip {dir}/playbook.md, the rules and the repo map unless the card or a check sends you "
               "there. When it is done, run `{name} fast-check`, commit, push as `git push -u origin "
               "HEAD:refs/heads/{builder}/{card}`, and post `{name} post {card} lead \"done, {builder}/{card} pushed, "
               "<the fast check's last line>\"`. When a batch sends you this card's findings, fix them on this "
               "branch, push, and post the done line again naming the request id it gives.")
WARM_PROMPT = ("You open warm, with no card yet: read your role's skill and the project summary, `{name} summary`, "
               "now, then run `{name} intent holding \"warm\"` and wait for a start line. A card then starts in "
               "seconds.")
RENAME = ("Rename this session in the app's sidebar to {name}, with the app's own rename tool when you have one; "
          "when you have none, skip this quietly.")
SESSION_NAME = re.compile(r"[a-z0-9][a-z0-9.-]*")
RESEARCHER, SPEC = "researcher", "spec"  # the sessions `colony research` and `colony spec` open
ROLES = ("lead", "builder", "reviewer", "walker", "fixer")
# Roles a colony.toml may leave out: each one missing takes the builder's settings.
BUILDER_LIKE = (RESEARCHER, SPEC)
REQUIRED = {
    "project": ("name", "repo", "base", "checks"),
    "gate": ("rubric", "max_rounds", "walk"),
    "budget": ("provider_dollars",),
}
MODES = ("hack", "solo", "startup")
DEFAULT_MODE = "startup"  # the mode of a colony.toml that names none: Colony as it ran before modes
# The commands a mode can turn off, each with its [features] key: a false key refuses the command.
FEATURES = {"check-docs": "knowledge", "spec": "specs", "research": "research", "board": "board", "retro": "retro"}


class ColonyError(Exception):
    """A problem the command reports in one line, such as a missing colony.toml key."""


def package_file(*parts: str) -> str:
    """The text of one file the package ships, such as prompts/setup.md."""
    return resources.files(__package__).joinpath(*parts).read_text()


def fill_names(text: str) -> str:
    """Put Colony's names into a prompt: `{name}`, `{display}`, `{dir}` and `{package}` (the installed package's folder)."""
    names = {"name": NAME, "display": DISPLAY, "dir": DIR, "package": str(resources.files(__package__))}
    return re.sub(r"\{(name|display|dir|package)\}", lambda m: names[m[1]], text)


def _out(cmd: list[str]) -> str:
    """A read-only command's output, stripped, or an empty string when it fails or is missing."""
    try:
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip() if run.returncode == 0 else ""


def git_said(cmd: list[str]) -> tuple[str, str]:
    """A read-only git command's output, stripped, and on failure git's own last error line, such as `fatal: ...`, so
    a refusal can tell a folder outside any checkout from a broken one; ("", why) when it fails."""
    try:
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return "", str(e)
    if run.returncode == 0:
        return run.stdout.strip(), ""
    lines = [line.strip() for line in (run.stderr or "").splitlines() if line.strip()]
    return "", lines[-1] if lines else f"git ended with {run.returncode}"


def not_a_checkout(why: str) -> ColonyError:
    """The refusal for a folder git can't read as a checkout, with git's own line when it gave one."""
    return ColonyError(f"run {NAME} inside a clone of your repo: this folder is not in a git checkout"
                       + (f" (git: {why})" if why else ""))


def repo_root() -> Path:
    """The top of the git checkout this command runs in."""
    top, why = git_said(["git", "rev-parse", "--show-toplevel"])
    if not top:
        raise not_a_checkout(why)
    return Path(top)


def config_path() -> Path:
    """Where this repo keeps its colony.toml."""
    return repo_root() / DIR / CONFIG_NAME


def mode(config: dict) -> str:
    """The config's `[project] mode`: hack, solo or startup, which a config that names none runs."""
    return config.get("project", {}).get("mode") or DEFAULT_MODE


def lead_named(name: str) -> bool:
    """Whether a session's name is a lead's: `lead`, a named lead such as ana-engine-lead, or an orchestrator, such as
    ana-marketing-orchestrator, which runs as a lead."""
    return name == LEAD or name.endswith((f"-{LEAD}", f"-{ORCHESTRATOR}"))


def session_meant(project: str, given: str, names) -> str:
    """The session a name given to a command means, in lower case: the session of that very name when `names` holds
    it, such as a helper named puffin-builder-8, else the name without `<project>-`, the window title `colony open`
    gives a session, so puffin-builder-8 means builder-8 when no session has the longer name."""
    name = str(given or "").strip().lower()
    return name if name in {str(one).lower() for one in names} else name.removeprefix(f"{project.lower()}-")


def orchestrator_named(name: str) -> bool:
    """Whether a lead's name is an orchestrator's, `<person>-<area>-orchestrator`."""
    return name.endswith(f"-{ORCHESTRATOR}")


def merge_tables(defaults: dict, own: dict) -> dict:
    """`own` laid over `defaults`: a table in both merges key by key, and any other value in `own` wins whole."""
    merged = dict(defaults)
    for key, value in own.items():
        both = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = merge_tables(merged[key], value) if both else value
    return merged


def load_config(path=None) -> dict:
    """Read the repo's .colony/colony.toml (or `path`) over its mode's defaults (modes/<mode>.toml), with this
    computer's own .colony/colony.local.toml over it and old settings migrated (configs.layered), expand `~` in its
    paths, and check its keys. A relative worktrees folder starts from the clone's main checkout."""
    from colony import configs, folders

    path = Path(path) if path else config_path()
    try:
        with open(path, "rb") as f:
            own = tomllib.load(f)
    except FileNotFoundError:
        raise ColonyError(f"{path} is missing: pull the branch that has it, or run `{NAME}` to set this repo up") from None
    except tomllib.TOMLDecodeError as e:
        raise ColonyError(f"{path}: {e}") from None
    own = configs.layered(own, path)
    name = mode(own)
    if name not in MODES:
        raise ColonyError(f'{path}: [project] mode is "hack", "solo" or "startup", not {name!r}')
    config = merge_tables(tomllib.loads(package_file("modes", f"{name}.toml")), own)
    config.setdefault("project", {})["mode"] = name
    for table, keys in REQUIRED.items():
        for key in keys:
            if key not in config.get(table, {}):
                raise ColonyError(f"{path}: [{table}] needs {key!r}")
    roles = config.setdefault("roles", {})
    for role in ROLES + tuple(role for role in BUILDER_LIKE if role in roles):
        for key in ("model", "effort"):
            if key not in roles.get(role, {}):
                raise ColonyError(f"{path}: [roles] {role} needs {key!r}")
    for role in BUILDER_LIKE:
        roles.setdefault(role, dict(roles["builder"]))
    if not config.get("accounts"):
        raise ColonyError(f"{path}: needs at least one [accounts.<name>] table")
    for name, account in config["accounts"].items():
        for key in ("config_dir", "person"):
            if key not in account:
                raise ColonyError(f"{path}: [accounts.{name}] needs {key!r}")
        if not isinstance(account.get("api_billing", False), bool):
            raise ColonyError(f"{path}: [accounts.{name}] api_billing is true or false")
        account["config_dir"] = portable.native(os.path.expanduser(account["config_dir"]))
    project = config["project"]
    for person, table in config.get("people", {}).items():
        if isinstance(table, dict):
            for name in [*table.get("accounts", []), *table.get("last_resort", [])]:
                if name not in config["accounts"]:
                    raise ColonyError(f"{path}: [people.{person}] names the account {name!r}, which no "
                                      "[accounts.<name>] table holds")
            if not isinstance(table.get("quiet_lead", False), bool):
                raise ColonyError(f"{path}: [people.{person}] quiet_lead is true or false")
    from colony import accounts  # this computer's default folder counts as its own person's

    accounts.map_default_folder(config)
    project.setdefault("worktrees", folders.WORKTREES)  # inside the repo
    for key in ("worktrees", "check_env_file"):
        if project.get(key):
            project[key] = portable.native(os.path.expanduser(project[key]))
    main = folders.main_checkout(path.resolve().parent) if path.parent.name == DIR else None
    if project.get("worktrees") and not os.path.isabs(project["worktrees"]):  # such as ".worktrees", from the clone
        project["worktrees"] = portable.native(os.path.normpath((main or path.resolve().parent.parent)
                                                                / project["worktrees"]))
    folders.validate(config)
    from colony import hosting

    try:
        hosting.validate(config)
    except ColonyError as e:
        raise ColonyError(f"{path}: {e}") from None
    from colony import wait  # this repo's own state folder, never one another repo of the same name holds

    try:
        wait.github_settings(config)  # this computer's GitHub budget, read cache and wait for a rate limit
    except ColonyError as e:
        raise ColonyError(f"{path}: {e}") from None
    wait.claim_folder(project["name"], project["repo"])
    return config


def is_default_dir(config_dir: str) -> bool:
    """Whether a settings folder is Claude Code's default one, `~/.claude`."""
    return Path(config_dir).expanduser().resolve() == (Path.home() / ".claude").resolve()


def usage_file(config_dir: str) -> Path:
    """The state file Claude Code keeps for an account: `.claude.json` in the folder, or `~/.claude.json` for the default."""
    return Path.home() / ".claude.json" if is_default_dir(config_dir) else Path(config_dir) / ".claude.json"


def _state(config_dir: str) -> dict:
    """The account's Claude Code state file as a dict, or an empty one when it is missing or unreadable."""
    try:
        data = json.loads(usage_file(config_dir).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


MCP_ANSWERS = ("enabledMcpjsonServers", "disabledMcpjsonServers")  # where Claude Code keeps each .mcp.json answer


def mcp_servers(root: Path) -> list[str]:
    """The server names in the repo's .mcp.json, or none when it is missing or unreadable."""
    try:
        data = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return list(servers) if isinstance(servers, dict) else []


def unanswered_mcp(config_dir: str, root: str, windows: bool = portable.WINDOWS) -> list[str]:
    """The repo's .mcp.json servers Claude Code would still ask about in a session on this account in `root`, a
    question a background session waits on where nobody sees it. A server is answered when one of these says so: the
    repo's project entry in the account's state file, the repo's .claude/settings.local.json (written when the person
    answers once) or .claude/settings.json, or the account's settings.json, with enableAllProjectMcpServers, or the
    server's name in enabledMcpjsonServers or disabledMcpjsonServers. Nothing here changes a setting."""
    servers = mcp_servers(Path(root))
    if not servers:
        return []
    projects = _state(config_dir).get("projects")
    sources = [entry for key, entry in projects.items() if portable.same_path(key, root, windows)] \
        if isinstance(projects, dict) else []
    for path in (Path(root, ".claude", "settings.local.json"), Path(root, ".claude", "settings.json"),
                 Path(config_dir).expanduser() / "settings.json"):
        try:
            sources.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    answered: set[str] = set()
    for source in sources:
        if not isinstance(source, dict):
            continue
        if source.get("enableAllProjectMcpServers") is True:
            return []
        for key in MCP_ANSWERS:
            names = source.get(key)
            if isinstance(names, list):
                answered.update(name for name in names if isinstance(name, str))
    return [name for name in servers if name not in answered]


def mcp_step(unanswered: list[str], root: str, account: str, config_dir: str) -> str:
    """The one-time step that answers Claude Code's .mcp.json question for an account, which the person takes."""
    claude = "claude" if is_default_dir(config_dir) else f"CLAUDE_CONFIG_DIR={config_dir} claude"
    return (f"a background session would wait unseen on Claude Code's one-time question about this repo's .mcp.json "
            f"servers ({', '.join(unanswered)}). Answer it once: run `{claude}` in {root} for account {account}, "
            f"pick an answer, close it, then run this again. Colony changes no setting for you")


def trusted(config_dir: str, root: str, windows: bool = portable.WINDOWS) -> bool:
    """Whether the account has trusted `root`, a folder above it, or the main checkout of its clone, which Claude Code
    trusts a worktree by, so a session there opens without Claude Code's one-time trust question:
    hasTrustDialogAccepted in the folder's project entry in the account's state file. The closest folder with an
    answer decides: a trusted / does not count for a folder under a /Users/ana marked not trusted, where Claude Code
    still asks. Nothing here changes a setting; trust.answer does, for the person's own repository."""
    from colony.folders import main_checkout

    projects = _state(config_dir).get("projects")
    if not isinstance(projects, dict):
        return False

    def answer(folder: Path) -> bool | None:  # the folder's own answer, or None when its entries give none
        found = [entry.get("hasTrustDialogAccepted") for key, entry in projects.items()
                 if isinstance(entry, dict) and portable.same_path(key, str(folder), windows)]
        return True if any(one is True for one in found) else False if any(one is False for one in found) else None

    main = main_checkout(Path(root)) if Path(root).is_dir() else None
    chains = [[Path(root), *Path(root).parents], *([[main, *main.parents]] if main else [])]
    return any(next((found for found in map(answer, chain) if found is not None), False) for chain in chains)


def trust_step(title: str, where: str, account: str, why: str) -> str:
    """The one line that tells the lead which session waits on Claude Code's trust question, what to answer, and why
    Colony did not answer it (trust.answer)."""
    return (f"{title} waits on Claude Code's trust question in {where}, as account {account} has not trusted this "
            f"folder yet: the person answers \"Yes, I trust this folder\" there once. Colony did not answer it, as "
            f"{why}")


def signed_in(config_dir: str) -> bool:
    """Whether the account's state file records a claude login."""
    return bool(_state(config_dir).get("oauthAccount"))


WINDOWS = {"five_hour": "5h", "seven_day": "week"}  # the usage windows Claude Code saves, and their short names
USAGE_STALE = 600  # seconds: a saved reading older than this is fetched again (refresh_usage)
USAGE_TIMEOUT = 60  # seconds every fetch of one refresh_usage gets, together
NO_REFRESH_ENV = "COLONY_NO_USAGE_REFRESH"  # set, refresh_usage fetches nothing
_fetched: dict[str, float] = {}  # each folder's last fetch in this process, so a plan that saves no windows is not
# fetched on every call


def reading_age(config_dir: str, now: float | None = None) -> float | None:
    """Seconds since Claude Code saved the account's usage reading, or None when it saved none."""
    try:
        fetched = float(_state(config_dir)["cachedUsageUtilization"]["fetchedAtMs"]) / 1000
    except (KeyError, TypeError, ValueError):
        return None
    return (time.time() if now is None else now) - fetched


def refresh_usage(folders: list[str]) -> None:
    """Fetch a live usage reading for each signed-in account folder whose saved one is missing or older than
    USAGE_STALE, so usage reads today's numbers and not the copy from the account's last session.

    Runs `claude -p /usage` with each folder as its settings folder, side by side, in the temp folder so no project
    hooks run. /usage makes no model call: Claude Code fetches the windows and saves them in the folder's state
    file. A fetch that fails or passes USAGE_TIMEOUT leaves the saved reading as it was. NO_REFRESH_ENV turns it off.
    """
    if os.environ.get(NO_REFRESH_ENV) or not shutil.which("claude"):
        return
    now = time.time()
    running = []
    for folder in dict.fromkeys(str(Path(f).expanduser()) for f in folders):
        if not Path(folder).is_dir() or not signed_in(folder) or now - _fetched.get(folder, 0.0) < USAGE_STALE:
            continue
        age = reading_age(folder, now)
        if age is not None and age < USAGE_STALE:
            continue
        env = dict(os.environ)
        env.pop("CLAUDECODE", None)
        if is_default_dir(folder):
            env.pop("CLAUDE_CONFIG_DIR", None)
        else:
            env["CLAUDE_CONFIG_DIR"] = folder
        _fetched[folder] = now
        try:
            running.append(subprocess.Popen(["claude", "-p", "/usage"], env=env, cwd=tempfile.gettempdir(),
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL))
        except OSError:
            continue
    deadline = time.monotonic() + USAGE_TIMEOUT
    for process in running:
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()


def usage(config_dir: str, now: datetime | None = None) -> dict[str, tuple[float, datetime | None]]:
    """The account's saved usage per window, `five_hour` and `seven_day`, as (percent used, reset time), with a
    window whose reset time has passed counted as 0. A window with no saved reading is left out.

    Claude Code saves them as `cachedUsageUtilization.utilization.<window>`, each holding `utilization` (percent
    used) and `resets_at` (an ISO time).
    """
    try:
        saved = _state(config_dir)["cachedUsageUtilization"]["utilization"]
    except (KeyError, TypeError):
        return {}
    return read_windows(saved, now or datetime.now(timezone.utc))


def read_windows(saved, now: datetime) -> dict[str, tuple[float, datetime | None]]:
    """Usage windows in Claude Code's shape, `{"five_hour": {"utilization": 40, "resets_at": "<ISO time>"}, ...}`, as
    (percent used, reset time) each, a window whose reset has passed counting as 0. A window it can't read is left
    out. An account's usage_command prints the same shape (capacity.windows)."""
    if not isinstance(saved, dict):
        return {}
    found = {}
    for window in WINDOWS:
        try:
            used = float(saved[window]["utilization"])
            resets = datetime.fromisoformat(saved[window]["resets_at"]) if saved[window].get("resets_at") else None
        except (KeyError, TypeError, ValueError):
            continue
        found[window] = (0.0, None) if resets is not None and resets <= now else (used, resets)
    return found


def room_text(name: str, config_dir: str) -> str:
    """One account's room for a status, such as `admin: 5h 40% (resets 23:50 UTC), week 63% (resets Sat 10:00 UTC),
    read 3 min ago`, or `admin: no reading`. The reading's age shows whenever Claude Code saved its time, so an old
    number is never quoted as today's."""
    windows = usage(config_dir)
    if not windows:
        return f"{name}: no reading"
    parts = []
    for window, short in WINDOWS.items():
        if window in windows:
            used, resets = windows[window]
            when = f" (resets {resets.astimezone(timezone.utc):%a %H:%M} UTC)" if resets else ""
            parts.append(f"{short} {used:g}%{when}")
    age = reading_age(config_dir)
    return f"{name}: {', '.join(parts)}" + ("" if age is None else f", read {ago(max(0.0, age))} ago")


def person_accounts(config: dict, person: str) -> tuple[list[str], list[str]]:
    """The person's accounts in their order, and their last-resort accounts: `[people.<person>] accounts` and
    `last_resort`, else every account whose person is theirs or `any`, in the file's order."""
    table = config.get("people", {}).get(person)
    if isinstance(table, dict) and table.get("accounts"):
        return list(table["accounts"]), list(table.get("last_resort", []))
    return [name for name, a in config["accounts"].items() if a["person"] in (person, "any")], []


def quiet_lead(config: dict, person: str) -> bool:
    """Whether the person wants a quiet lead, `[people.<person>] quiet_lead = true`; false by default."""
    table = config.get("people", {}).get(person)
    return isinstance(table, dict) and table.get("quiet_lead", False)


def in_hours(when: datetime | None, now: datetime) -> str:
    """How far off a reset is, such as `20 h` or `35 min`."""
    if when is None:
        return "an unknown time"
    seconds = max(0.0, (when - now).total_seconds())
    return f"{int(seconds // 3600)} h" if seconds >= 3600 else f"{int(seconds // 60)} min"


def pick(config: dict, person: str, now: datetime | None = None) -> tuple[str, str, str]:
    """The person's account for a new session, as (name, config_dir, why).

    The person's accounts, in their order (person_accounts), are judged on this computer by the team's [pool] policy
    (capacity.judge). An account with room wins: by default the most weekly room an hour first
    (capacity.weekly_pace), then the most 5-hour room, then the person's order. Next comes an account with no reading, in order. A last-resort account counts only
    when none of those has room, and an account [pool] reserve keeps free never counts. When every account is out of
    room, the first in order is named, and why says so. Stale readings are fetched first (refresh_usage).
    """
    from colony import capacity

    now = now or datetime.now(timezone.utc)
    pool = capacity.policy(config)
    order, last = ([name for name in names if name not in pool.reserve] for names in person_accounts(config, person))
    if not order and not last:
        kept = " (every one of theirs is in [pool] reserve: name one with --account)" if pool.reserve else ""
        raise ColonyError(f"{CONFIG_NAME} has no account for {person!r}{kept}")
    found = pick_with_room(config, person, now)
    if found:
        return found
    name = (order or last)[0]
    whys = "; ".join(capacity.judge(config, n, now, pool)[2] for n in order + last)
    return name, config["accounts"][name]["config_dir"], f"every account is out of room, so {name}, the first: {whys}"


def pick_with_room(config: dict, person: str, now: datetime | None = None, skip=()) -> tuple[str, str, str] | None:
    """The person's best account with room or no reading, leaving out the names in `skip` and the accounts [pool]
    reserve keeps free, as (name, config_dir, why), or None when none of the rest has room. pick ranks them; a batch
    whose account hits its rate limit, and a helper whose accounts are at their cap, ask here for the next one."""
    from colony import capacity

    now = now or datetime.now(timezone.utc)
    pool = capacity.policy(config)
    order, last = (([name for name in names if name not in skip and name not in pool.reserve])
                   for names in person_accounts(config, person))
    refresh_usage([config["accounts"][name]["config_dir"] for name in order + last])
    for names in (order, last):
        judged = [(capacity.judge(config, name, now, pool), i, name) for i, name in enumerate(names)]
        for tier in (0, 1):
            ranked = sorted((rank, i, name, why) for (t, rank, why), i, name in judged if t == tier)
            if ranked:
                _, _, name, why = ranked[0]
                return name, config["accounts"][name]["config_dir"], why + (" (last resort)" if names is last else "")
    return None


def choose_account(config: dict, args) -> tuple[str, str]:
    """The account a session or batch runs on, as (name, config_dir): --account when given, else the pick for the
    session's person (pick)."""
    return choose_account_why(config, args)[:2]


def choose_account_why(config: dict, args) -> tuple[str, str, str]:
    """choose_account with why it was chosen, which a session prints as it opens."""
    name = getattr(args, "account", None)
    if name:
        if name not in config["accounts"]:
            raise ColonyError(f"--account {name!r} is not in {CONFIG_NAME}: choose from {', '.join(config['accounts'])}")
        why = getattr(args, "account_why", "") or f"{name}: named with --account"  # the helpers' own pick says why
        return name, config["accounts"][name]["config_dir"], why
    return pick(config, person_of(config, args))


def git_user() -> set[str]:
    """The git user's first name and email name in this checkout, lowercased, to tell whose computer this is."""
    found = set()
    for key in ("user.name", "user.email"):
        value = _out(["git", "config", key]).lower().split("@")[0].split()
        if value:
            found.add(value[0])
    return found


def gh_login() -> str:
    """The signed-in gh user's login, lowercased, or an empty string when gh can't say."""
    from colony import wait

    try:
        return wait.gh("api", "user", "--jq", ".login").strip().lower()
    except ColonyError:
        return ""


def default_person(config: dict) -> str:
    """The one person colony.toml names, else the one the git user matches, else the one the gh login maps to through
    `[people.<person>] login`, else an error asking for --person."""
    people = sorted({a["person"] for a in config["accounts"].values()} - {"any"})
    if len(people) == 1:
        return people[0]
    matches = [p for p in people if p.lower() in git_user()]
    if len(matches) == 1:
        return matches[0]
    login = gh_login()
    tables = {person: table for person, table in config.get("people", {}).items() if isinstance(table, dict)}
    mapped = [p for p in people if login and login in (str(tables.get(p, {}).get("login", "")).lower(), p.lower())]
    if len(mapped) == 1:
        return mapped[0]
    raise ColonyError(f"say whose session this is: --person {' or '.join(people)}")


def person_of(config: dict, args) -> str:
    """Whose session this is: --person, else $COLONY_PERSON, else default_person."""
    return getattr(args, "person", None) or os.environ.get(PERSON_ENV) or default_person(config)


def session_env(person: str, session: str, config_dir: str, lead: str = "", account: str = "") -> dict[str, str]:
    """The environment variables a lead or builder starts with, with $COLONY_LEAD for a helper of a named lead, and
    $COLONY_ACCOUNT, the account Colony opened it on, which its checks compare with the one it runs on.

    Claude Code ties a login to the CLAUDE_CONFIG_DIR value, so the default folder leaves it
    unset; naming `~/.claude` there would open a session that is not signed in.
    """
    from colony.wait import LEAD_ENV

    env = {SESSION_ENV: session, PERSON_ENV: person, **({LEAD_ENV: lead} if lead else {}),
           **({f"{NAME.upper()}_ACCOUNT": account} if account else {})}
    if not is_default_dir(config_dir):
        env["CLAUDE_CONFIG_DIR"] = config_dir
    env["CLAUDE_CODE_RETRY_WATCHDOG"] = "1"
    env["CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS"] = "21600000"
    env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "250000"
    return env


# Routine commands a session runs all day, allowed so the permission mode never stops a session to ask about them,
# and the pushes no session makes, denied. A deny rule wins over an allow rule.
ROUTINE = ("Bash(git:*)", "Bash(gh:*)", "Bash(colony:*)", "Bash(tools/board:*)")
NEVER = ("Bash(git push --force:*)", "Bash(git push -f:*)", "Bash(git push --force-with-lease:*)")


def session_settings(config: dict, env: dict[str, str], masked: bool = False) -> str:
    """The --settings JSON every session opens with: its env, and the permissions for routine commands.

    The env goes in the settings too, because `claude --bg` hands a new session to a spare process of a daemon an
    earlier session started, which carries that session's environment: without this, a researcher, spec or builder
    opened in the background ran as the lead (COLONY_SESSION=lead), and its hooks and lines spoke for the lead.
    CLAUDE_CONFIG_DIR stays out: it picks the account, so it must be in the process's own environment. `masked`
    shows the env's names alone, for a dry run."""
    base = config["project"]["base"]
    worktrees = Path(config["project"].get("worktrees", "")).expanduser() if config["project"].get("worktrees") else None
    # Only the worktrees folder, where the playbook puts every worktree: never the folder the clone sits in, which
    # can hold the person's private folders, such as their Desktop.
    folders = [str(worktrees)] if worktrees else []
    settings = {
        "env": {key: "…" if masked else value for key, value in env.items() if key != "CLAUDE_CONFIG_DIR"},
        "permissions": {"allow": list(ROUTINE),
                        "deny": [*NEVER, f"Bash(git push origin {base}:*)", f"Bash(git push origin HEAD:{base}:*)"],
                        "additionalDirectories": folders},
    }
    return json.dumps(settings, ensure_ascii=False)


PERMISSION_MODES = ("default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions")  # Claude Code's own


def own_modes(config: dict) -> dict[str, str]:
    """The permission mode each role sets on this computer, in colony.toml or this computer's colony.local.toml. A
    lead publishes them with its orders (boot.publish_orders), so its sessions open alike on every computer."""
    return {role: str(table["permission_mode"]) for role, table in config.get("roles", {}).items()
            if isinstance(table, dict) and table.get("permission_mode")}


def permission_mode(config: dict, role: str, lead: str = "") -> str:
    """The permission mode a role's session opens in: the role's own on this computer, else the one its lead
    published for that role (boot.published), so a helper on another computer, such as a Windows host, opens as the
    lead's computer opens its helpers, else auto."""
    if mode := own_modes(config).get(role):
        return mode
    if lead and config.get("project", {}).get("repo"):
        from colony import boot, wait

        held = wait.read_json(boot.orders_path(config, lead), None)
        modes = held.get("modes") if isinstance(held, dict) and isinstance(held.get("modes"), dict) else None
        if modes is None:
            try:
                modes = boot.published(config, lead)["modes"]
            except (ColonyError, OSError, ValueError, wait.GhError):
                modes = {}
        if (mode := modes.get(role)) in PERMISSION_MODES:
            return mode
    return "auto"


def claude_argv(config: dict, role: str, title: str, config_dir: str, prompt: str, settings: str = "",
                mode: str = "") -> list[str]:
    """A session's command line: Remote Control under its title, the role's model and effort, its settings
    (session_settings), its permission mode (permission_mode), and the first prompt."""
    role_settings = config["roles"][role]
    argv = ["claude", "--remote-control", title, "--model", role_settings["model"], "--effort", role_settings["effort"],
            *(["--settings", settings] if settings else []),
            "--permission-mode", mode or permission_mode(config, role), prompt]
    # The default folder also drops a CLAUDE_CONFIG_DIR inherited from the caller's shell.
    if portable.WINDOWS:  # no `env` there: launch's portable.process_env drops it
        return argv
    return ["env", "-u", "CLAUDE_CONFIG_DIR", *argv] if is_default_dir(config_dir) else argv


# Where the cmux app keeps its command when the app's installer left it off PATH, as on some Macs.
CMUX_APP = Path("/Applications/cmux.app/Contents/Resources/bin/cmux")


def cmux_command() -> str | None:
    """The cmux command: the one on PATH, else the one inside the cmux app, else None."""
    if shutil.which("cmux") is not None:
        return "cmux"
    return str(CMUX_APP) if os.access(CMUX_APP, os.X_OK) else None


def cmux_usable() -> bool:
    """Whether cmux is found and takes commands from this process, which it does only inside cmux."""
    cmux = cmux_command()
    if cmux is None:
        return False
    try:
        return subprocess.run([cmux, "workspace", "list"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def where_to_open(args) -> str:
    """cmux when it takes us, this terminal for --here or a person at a terminal, else a background session. A
    command that opens several sessions at once, such as `colony resume`, sets `background`, which never takes this
    terminal."""
    if getattr(args, "background", False):
        return "cmux" if cmux_usable() else "background"
    if getattr(args, "window", False):  # a host opens each session in a window of its own: cmux on macOS
        return "window" if portable.WINDOWS else ("cmux" if cmux_usable() else "background")
    if getattr(args, "here", False):
        return "terminal"
    if cmux_usable():
        return "cmux"
    return "terminal" if portable.is_terminal(sys.stdin) else "background"


def cmux_launcher(config: dict, title: str, command: list[str]) -> Path:
    """Write a session's launch command to ~/.colony/<project>/launch/<title>.sh, which a cmux workspace runs with a
    short `sh <file>` line.

    cmux types its --command into the new workspace's shell. A typed line stops at 1,024 bytes, macOS's limit on one
    line of terminal input, and loses its Enter with the rest: a lead's prompt makes its launch command longer than
    that, so the workspace was left holding a cut-off line and the session never started. The file holds the whole
    command, prompt and settings included, and the line cmux types stays far below the limit whatever the prompt holds.
    """
    path = launch_path(config, title, ".sh")
    path.write_text("#!/bin/sh\nexec " + shlex.join(command) + "\n", newline="\n")
    return path


def launch_path(config: dict, title: str, suffix: str) -> Path:
    """A session's launch file, ~/.colony/<project>/launch/<title><suffix>, with its folder made."""
    from colony import wait

    path = wait.state_path(config["project"]["name"], "launch").parent / "launch" / \
        f"{re.sub(r'[^A-Za-z0-9._-]+', '-', title)}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def launch(config: dict, args, session: str, role: str, prompt: str, title: str = "") -> int:
    """Open one session on --account, else the person's account (pick): in cmux, in this terminal, or in the
    background.

    A background session runs under Remote Control, so the person follows it in the Claude app, or with
    `claude attach`. A background session stops before it opens when Claude Code would first ask the account about
    the repo's .mcp.json servers, since nobody would see that question (unanswered_mcp). A dry run prints the command,
    the env names (never their values) and where it would open, and runs nothing. A lead's session claims its own name by running `colony` inside itself, or `colony claim`. Every other
    session is a helper of one lead: the lead `colony join` picked, else the lead that runs the command ($COLONY_LEAD).
    `title` names the session instead of `<project>-<session>`, such as a task group's lead (boot.plan_start).
    """
    from colony.wait import LEAD_ENV

    if session != LEAD:  # a lead learns its name when it claims it, and renames itself then
        prompt = f"{prompt} {rename_line(session)}"
    person = person_of(config, args)
    account, config_dir, why = choose_account_why(config, args)
    title = title or f"{config['project']['name']}-{session}"
    lead = "" if session == LEAD else (getattr(args, "lead_name", "") or os.environ.get(LEAD_ENV, ""))
    from colony import hosting  # a host with more room than this computer opens it instead

    if session != LEAD or title:  # a group lead or a helper, never the person's own lead
        args.account = account
        if (host := hosting.choose(config, args, account)) is not None:
            return hosting.request_open(config, args, host, session, role, title, prompt)
    if role != "lead" and not args.dry_run:  # every helper opened here, by a wave, a queue or a host's request
        from colony import capacity

        if low := capacity.memory_floor(config):
            raise hosting.NoRoom(low)
        with capacity.opening_lock(config):  # the count and this helper's note, one open at a time
            full = "" if getattr(args, "resume", "") else capacity.full_here(config)  # a resume had its slot
            if full:  # whoever asks
                raise hosting.NoRoom(f"{opened_name(session, title)} did not open: {full}")
            capacity.note_opened(config, session, role, account, person, lead)  # it holds its slot from now
    env = session_env(person, session, config_dir, lead, account)
    if computer := os.environ.get(f"{NAME.upper()}_COMPUTER"):  # a test host's sessions keep its name
        env[f"{NAME.upper()}_COMPUTER"] = computer
    argv = claude_argv(config, role, title, config_dir, prompt, session_settings(config, env, masked=args.dry_run),
                       permission_mode(config, role, lead))
    if resumed := getattr(args, "resume", ""):  # `colony resume`: the session's own conversation, by its id
        at = argv.index("claude") + 1
        argv[at:at] = ["--resume", resumed]
    root = str(repo_root())
    mode = where_to_open(args)
    where = {"cmux": f"a new cmux workspace at {root}", "terminal": f"this terminal at {root}",
             "window": f"a new {portable.window_kind()} at {root}",
             "background": f"a background session at {root}; follow it in the Claude app or with `claude attach`"}[mode]
    unanswered = unanswered_mcp(config_dir, root) if mode == "background" else []
    untrusted = mode != "terminal" and not trusted(config_dir, root)  # in this terminal the person sees the question
    from colony import capacity, trust

    refused = trust.consent(config, person, root) if untrusted else ""  # only the person's own yes, never the repo's
    answerable = trust.own_folder(root) if untrusted and not refused else None
    refused = refused or "the folder is not this repository's own checkout, worktree or clone"
    if answerable and (said_no := trust.declined(config_dir, [root, answerable[0]])):  # an explicit no stays no
        answerable, refused = None, trust.declined_line(said_no)
    if args.dry_run:
        print("command:", shlex.join(argv))
        print("env:", " ".join(env))
        print(f"dry run: {opened_name(session, title)} on account {account}, in {where}")
        print(f"why: {why}")
        if unanswered:
            print(f"would stop: {mcp_step(unanswered, root, account, config_dir)}")
        if untrusted and answerable:
            print(f"would answer: {trust.answered_line(answerable[0], account, answerable[1])}")
        elif untrusted:
            print(f"would wait: {trust_step(title, where, account, refused)}")
        return 0
    if unanswered or shutil.which("claude") is None:
        capacity.forget_opening(config, [session])  # it never opened, so its slot frees
    if unanswered:
        raise ColonyError(f"{opened_name(session, title)} not opened: {mcp_step(unanswered, root, account, config_dir)}")
    if shutil.which("claude") is None:
        raise ColonyError("claude is not on PATH")
    print(f"Opening {opened_name(session, title)} on account {account}, in {where}. Why: {why}.", flush=True)
    if untrusted and answerable and trust.answer(config_dir, answerable[0]):
        print(f"{trust.answered_line(answerable[0], account, answerable[1])}.", flush=True)
    elif untrusted:
        why_not = refused if not answerable else "the account's Claude Code state file could not be changed safely"
        print(f"Tell the lead: {trust_step(title, where, account, why_not)}.", flush=True)
    capacity.remember_opened(config, session, role, account, person, lead)
    # A set ANTHROPIC_API_KEY makes Claude Code bill that key instead of the account's
    # subscription, so a session drops it unless colony.toml says to use it.
    keep_key = config.get("budget", {}).get("use_api_key", False)
    inherited = {k: v for k, v in os.environ.items() if keep_key or k != "ANTHROPIC_API_KEY"}
    drop = [*([] if keep_key else ["ANTHROPIC_API_KEY"]),
            *(["CLAUDE_CONFIG_DIR"] if is_default_dir(config_dir) and "CLAUDE_CONFIG_DIR" not in env else [])]
    if mode == "cmux" and getattr(args, "on_host", False):  # a host's open: it returns once the session runs
        return hosting.open_cmux(config, title, argv, env, drop, root)
    if mode == "cmux":
        command = argv if keep_key else ["env", "-u", "ANTHROPIC_API_KEY", *argv]
        script = cmux_launcher(config, title, command)
        cmd = [cmux_command() or "cmux", "new-workspace", "--name", title, "--cwd", root,
               "--command", shlex.join(["sh", str(script)])]
        cmd += [part for key, value in env.items() for part in ("--env", f"{key}={value}")]
        return subprocess.run(cmd).returncode
    if mode == "window":  # a host's open, which returns once the session runs, else raises why it did not start
        return hosting.open_window(config, title, argv, env, drop, root)
    if mode == "background":
        at = argv.index("claude") + 1
        background = [*argv[:at], "--bg", "--name", title, *argv[at:]]
        background[0] = portable.program(background[0])
        return subprocess.run(background, cwd=root,
                              env=portable.process_env(inherited, env, is_default_dir(config_dir))).returncode
    os.chdir(root)
    return portable.hand_over(argv, portable.process_env(inherited, env, is_default_dir(config_dir)))


# The placeholders the puffin preset's files hold, which the setup session fills with this repo's values:
# the web app's folder, the Python service's folder, and the fast and full checks.
PRESET_PLACEHOLDERS = ("web_app", "service", "fast_check", "checks")

# The MCP servers setup can add to the repo's .mcp.json, under these names.
MCP_SERVERS = {
    "playwright": {"command": "npx", "args": ["-y", "@playwright/mcp@latest"]},
    "context7": {"type": "http", "url": "https://mcp.context7.com/mcp"},
}
ROLE_SKILLS = ("colony-lead", "colony-builder", "colony-reviewer", "colony-walker")  # shipped in skills/
SETUP_SKILL = "colony-setup"  # the skill `colony skill-install` copies into a settings folder, for repos not set up yet
# Outside skills, each pinned to a commit: (repo, commit, folder in that repo, the skill's folder name here).
OUTSIDE_SKILLS = {
    "ui-design": ("anthropics/skills", "ca45fc496a3436251f191354091d557da31c15b5", "skills/frontend-design",
                  "frontend-design"),
    "test-first": ("obra/superpowers", "22f0b463e7a5e579904dd6211a520321035526f7", "skills/test-driven-development",
                   "test-driven-development"),
}
# The tools `colony tools` writes, in the order setup's one yes-or-no list shows them (see offered).
TOOLS = ("playwright", "context7", "role-skills", "starter-skills", "ui-design", "test-first")


def offered() -> dict[str, tuple[str, str]]:
    """Each tool with its default (yes, no, or ask for no default) and what it is."""
    from colony import guards

    return {
        "playwright": ("yes", "Playwright MCP, the walker's browser. It installs a package: npx downloads "
                              "@playwright/mcp on first use."),
        "context7": ("yes", "Context7 MCP, current docs for every library. A hosted server: nothing is installed."),
        "role-skills": ("yes", f"{DISPLAY}'s role skills, {', '.join(ROLE_SKILLS)}: the playbook split per role, "
                               "copied from the package."),
        "starter-skills": ("yes", f"{DISPLAY}'s starter skills, {', '.join(guards.STARTER_SKILLS)}, copied from the "
                                  "package. A skill the repo already has is kept."),
        "ui-design": ("ask", "A UI design skill, Anthropic's frontend-design. Its files download from "
                             "github.com/anthropics/skills."),
        "test-first": ("no", "A test-first skill, superpowers' test-driven-development. Its files download from "
                             "github.com/obra/superpowers."),
    }


def setup(args) -> int:
    """First run: an interactive claude session in this terminal whose first message is the setup prompt. With
    --print, the prompt alone, for a session already open to follow (the colony-setup skill)."""
    root = repo_root()
    prompt = fill_names(package_file("prompts", "setup.md"))
    if getattr(args, "print", False):
        print(prompt)
        return 0
    if args.dry_run:
        print(f"setup plan: {DIR}/{CONFIG_NAME} is missing, so {NAME} sets up {root} in this terminal.")
        print(f"  command: claude <the setup prompt from {NAME} {__version__}, {len(prompt)} characters>")
        print("  it reads the repo, asks at most 5 questions and one yes-or-no list of tools, and writes:")
        print(f"    {DIR}/{CONFIG_NAME}, {DIR}/rules/, {DIR}/playbook.md, {DIR}/core.md and {DIR}/prompts/, "
              "and an AGENTS.md per app")
        print("    the knowledge vault, and for the items accepted: .mcp.json, .claude/skills/, the hooks in "
              ".claude/settings.json,")
        print("    the board, and two lines in CLAUDE.md that load the core and point to the playbook")
        print("  then opens one pull request with them. Nothing ran.")
        return 0
    if shutil.which("claude") is None:
        raise ColonyError(f"claude is not on PATH: install Claude Code, then run {NAME} again")
    print(f"No {DIR}/{CONFIG_NAME} yet, so {DISPLAY} starts setup.", flush=True)
    os.chdir(root)
    return portable.hand_over(["claude", prompt])


def ago(seconds: float) -> str:
    """A time span in the largest whole unit, such as `40 s`, `12 min` or `3 h`."""
    if seconds < 60:
        return f"{int(seconds)} s"
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    return f"{int(seconds // 3600)} h"


def current_account(config: dict) -> str:
    """The account this session runs on, from the settings folder that holds its own transcript, else
    $CLAUDE_CONFIG_DIR (capacity.session_account)."""
    from colony import capacity

    return capacity.session_account(config)


def lead_line(config: dict) -> str:
    """This computer's leads, one line each with name, account and heartbeat age, or that none is running."""
    from colony import wait

    folder = wait.state_path(config["project"]["name"], LEAD).parent
    lines = []
    for path in sorted(folder.glob("*.heartbeat")) if folder.is_dir() else []:
        held = wait.read_json(path, None)
        if not isinstance(held, dict) or not isinstance(held.get("at"), (int, float)):
            continue
        age, name = ago(time.time() - held["at"]), held.get("session", path.stem)
        lines.append(f"lead: {name} on account {held.get('account', 'unknown')}, heartbeat {age} ago" if wait.fresh(held)
                     else f"lead: none running as {name} on this computer (its heartbeat is {age} old)")
    return "\n".join(lines) or "lead: none running on this computer (no heartbeat)"


def identity_path(session: str) -> Path:
    """Where a Claude Code session's Colony identity is kept: ~/.colony/sessions/<its id>.json."""
    return Path.home() / f".{NAME}" / "sessions" / f"{session}.json"


def remember_identity(*pairs: tuple[str, str]) -> bool:
    """Keep this session's identity, its $COLONY_SESSION, $COLONY_LEAD, $COLONY_PERSON and token, in a file only its
    owner reads, named after the Claude Code session ($CLAUDE_CODE_SESSION_ID), so its later commands and hooks
    load it (load_identity) and no command carries the token. False outside a Claude Code session that names
    itself, where the env line stays the way."""
    session = os.environ.get(CLAUDE_SESSION_ENV, "")
    if not CLAUDE_SESSION_ID.fullmatch(session):
        return False
    write_identity(identity_path(session), {key: value for key, value in pairs if value})
    return True


def write_identity(path: Path, identity: dict) -> None:
    """Write a saved identity whole, readable by its owner alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as held:
        json.dump(identity, held)
    os.replace(part, path)


def load_identity() -> None:
    """Put this Claude Code session's saved identity (remember_identity) into the environment, under any value the
    environment already holds, which wins."""
    session = os.environ.get(CLAUDE_SESSION_ENV, "")
    if not CLAUDE_SESSION_ID.fullmatch(session):
        return
    try:
        held = json.loads(identity_path(session).read_text())
    except (OSError, ValueError):
        return
    for key, value in held.items() if isinstance(held, dict) else ():
        if key.startswith(f"{NAME.upper()}_") and isinstance(value, str):
            os.environ.setdefault(key, value)


def lead_identity() -> None:
    """A session whose $COLONY_SESSION is a lead's name, such as ana-orchestrator, runs as that lead: `lead`, with
    $COLONY_LEAD its name. An orchestrator a reopen started under its own name ran as its own helper, so it posted a
    helper's status, no round line reached it, and its wait sent every line another lead wrote it back as `urgent:
    redirected:`, which woke that lead for nothing (#580). A $COLONY_LEAD that names another lead leaves it be."""
    from colony.wait import LEAD_ENV

    me, lead = os.environ.get(SESSION_ENV, "").strip().lower(), os.environ.get(LEAD_ENV, "").strip().lower()
    if me != LEAD and lead_named(me) and lead in ("", me):
        os.environ[SESSION_ENV], os.environ[LEAD_ENV] = LEAD, me


def identity_note(*pairs: tuple[str, str]) -> str:
    """How this session runs its commands as itself: kept for its Claude Code session, or the env line to put first."""
    if remember_identity(*pairs):
        return f"this Claude Code session keeps who it is, so run {NAME} commands as they are, with no env before them"
    return f"start every {NAME} command with `{env_line(*pairs)}`"


def env_line(*pairs: tuple[str, str]) -> str:
    """The env a session puts before every colony command, such as `COLONY_SESSION=lead COLONY_LEAD=…`."""
    return " ".join(f"{key}={value}" for key, value in pairs if value)


def claim_lead(config: dict, args, stream: str, folders: list[str], orchestrator: bool = False) -> tuple[str, str]:
    """Claim the lead `<person>-<stream>-lead` for this session: refuse a folder another live lead holds, and a name a
    live session already leads; write its heartbeat, its folders in .colony/leads.toml and its status comment.
    `orchestrator` claims `<person>-<stream>-orchestrator` instead, over no folders, so no claim clashes with it.
    Returns (the lead's name, its token). A dry run checks the same refusals, writes nothing, and returns no token."""
    from colony import folders as registry, presence, wait

    person = person_of(config, args)
    name = presence.orchestrator_of(person, stream) if orchestrator else presence.lead_of("", person, stream)
    folders = [] if orchestrator else [presence.folder(f) for f in folders]
    alive, _, note = presence.everyone(config)
    if note:
        print(note, file=sys.stderr)
    alive = [status for status in alive if status.name != name or status.computer != presence.computer()]
    other = "pick another area name" if orchestrator else "pick another stream name"
    if any(status.name == name for status in alive if status.kind == "lead" and status.computer != presence.computer()):
        raise ColonyError(f"{name} is alive on another computer: {other}")
    # One owner of the rest; a silent lead's folders. An orchestrator holds nothing, so it clashes with no one.
    taken = [] if orchestrator else registry.claim_check(config, alive, name, folders)
    if getattr(args, "dry_run", False):
        return name, ""
    token, account = wait.new_token(), current_account(config)
    try:
        wait.beat(config["project"]["name"], name, account, token, named=True)
    except wait.LeadTaken as e:
        raise ColonyError(f"{e}: {other}") from None
    dropped = registry.record_claim(config, alive, name, person, folders)
    if dropped:
        print(f"Dropped from the registry, gone for {int(registry.settings(config)['drop_after_hours'])} hours or "
              f"more: {', '.join(dropped)}.")
    registry.tell_taken(config, name, taken)
    state_path = wait.state_path(config["project"]["name"], f"{name}-status")
    state: dict = {}
    try:
        presence.keep(config, presence.mine(config, args, name, "lead"), state)
        wait.write_json(state_path, state)
    except (ColonyError, OSError, ValueError, KeyError) as e:
        print(f"{NAME}: the status comment waits for the first `{NAME} wait`: {e}", file=sys.stderr)
    return name, token


def opened_name(session: str, title: str) -> str:
    """The name an opened session answers to, which `colony post` addresses and an open names: a helper's own
    session name, such as builder-6, and a group lead's title, its lead name. Never the window title
    `<project>-<session>`, which no line reaches."""
    return title if session == LEAD else session


def rename_line(name: str) -> str:
    """The line that tells a session to take its role name in the app's sidebar, such as builder-7."""
    return RENAME.replace("{name}", name)


def take_name(name: str) -> str:
    """Give this session its new name where it shows: inside a cmux workspace Colony opened, rename it, and say so;
    elsewhere, or when cmux refuses, the line that tells the session to rename itself (rename_line). Colony gives
    each session it opens $COLONY_ACCOUNT (session_env), which no saved identity holds. A workspace the person or
    another tool opened keeps its name: on 2026-12-17 a trial agent's `colony claim` renamed its own workspace to
    the lead's name, which a later `colony stop` of that lead could match."""
    if os.environ.get(f"{NAME.upper()}_ACCOUNT") and rename_workspace(os.environ.get(CMUX_WORKSPACE_ENV, ""), name):
        return f"Renamed this cmux workspace to {name}."
    return rename_line(name)


def lead_pairs(config: dict, args, name: str, token: str) -> list[tuple[str, str]]:
    """A claimed lead's identity: its session, name, person and token."""
    from colony import wait

    return [(SESSION_ENV, LEAD), (wait.LEAD_ENV, name), (PERSON_ENV, person_of(config, args)), (wait.TOKEN_ENV, token)]


def claim(config: dict, args) -> int:
    """`colony claim <stream> [folder ...]`: this session becomes the lead `<person>-<stream>-lead` over the folders,
    which no other live lead holds. No folders: the rest of the repo."""
    from colony import presence

    if (getattr(args, "add", False) or getattr(args, "release", False)) and getattr(args, "dry_run", False):
        raise ColonyError("claim --add and --release have no dry run, and would change the claim for real: nothing ran")
    if getattr(args, "add", False) or getattr(args, "release", False):
        return change_claim(config, args, [args.stream, *args.folders])
    name, token = claim_lead(config, args, args.stream, args.folders)
    if not token:
        over = ", ".join(map(presence.folder, args.folders)) or "the rest of the repo"
        print(f"This session would lead {name}, over {over}. Nothing ran.")
        return 0
    print(f"This session leads {name}, over {', '.join(presence.claimed(name)) or 'the rest of the repo'}.")
    print(take_name(name))
    note = identity_note(*lead_pairs(config, args, name, token))  # its env line stays as a shell needs it
    print(f"{note[:1].upper()}{note[1:]}, and start `{NAME} wait` in the "
          "background within 2 minutes: it keeps the heartbeat and the status comment that hold the lead. The claim "
          "needs no commit: every worktree of this clone reads it, and every computer reads the status comment.")
    from colony import boot  # the startup routine, without being asked

    boot.after_claim(config, args)
    return 0


def change_claim(config: dict, args, paths: list[str]) -> int:
    """`colony claim --add|--release <path> ...`: the lead this session holds takes more paths, which no other live
    lead holds, or gives some back, and its status comment and the other leads hear it at once: on the board in hack
    mode, on the coordination issue in startup mode; solo mode has one person. A lead keeps at least one path, since
    none would mean the rest of the repo."""
    from colony import folders as registry, presence, transport, wait

    name = os.environ.get(wait.LEAD_ENV, "").lower()
    if not name:
        raise ColonyError(f"claim --add and --release change the lead this session holds: first claim one, `{NAME} "
                          "claim <stream> <path> ...`")
    if orchestrator_named(name):
        raise ColonyError(f"{name} is an orchestrator, which holds no folders: its group leads claim them")
    paths = list(dict.fromkeys(presence.folder(path) for path in paths))
    leads = presence.registry()
    held = [str(path) for path in leads.get(name, {}).get("folders", [])]
    taken: list[tuple[str, str]] = []
    if args.add:
        alive, _, note = presence.everyone(config)
        if note:
            print(note, file=sys.stderr)
        try:
            taken = registry.claim_check(config, alive, name, paths)  # a silent lead's paths are free to take
        except ColonyError as e:
            raise ColonyError(str(e).replace("Pick other folders", "Ask its owner on the board")) from None
        held, line = list(dict.fromkeys([*held, *paths])), f"taking {', '.join(paths)}: ask {name} before you edit them"
    else:
        kept = [path for path in held if path not in paths]
        if not kept:
            raise ColonyError(f"a lead holds at least one path, and {name} would hold none: release fewer")
        held, line = kept, f"{', '.join(path for path in paths if path not in kept)} released"
    leads[name] = {"person": leads.get(name, {}).get("person") or person_of(config, args), "folders": held}
    presence.write_registry(leads)
    with registry.changing() as data:  # a lead with paths no longer holds the rest of the repo
        data["rest"] = [lead for lead in data["rest"] if lead != name]
    print(f"{name} holds {', '.join(held)}.")
    registry.tell_taken(config, name, taken)
    path = wait.state_path(config["project"]["name"], f"{name}-status")
    state = wait.read_json(path, {})
    state = state if isinstance(state, dict) else {}
    state.pop("status_at", None)  # other leads see the change now, not at the next 5-minute edit
    try:
        presence.keep(config, presence.mine(config, args, name, "lead"), state)
        wait.write_json(path, state)
    except (ColonyError, OSError, ValueError, KeyError) as e:
        print(f"{NAME}: the status comment shows it at the next `{NAME} wait`: {e}", file=sys.stderr)
    if mode(config) != "solo":  # other people's leads hear it: on the board, or the coordination issue
        try:
            transport.send(config, f"@{wait.ALL}", f"@{wait.ALL} {line}")
        except ColonyError as e:
            print(f"{NAME}: the other leads didn't hear it: {e}", file=sys.stderr)
    return 0


def in_claude_code() -> bool:
    """Whether this process runs inside a Claude Code session, which sets $CLAUDECODE for its commands."""
    return bool(os.environ.get("CLAUDECODE"))


def here(args) -> int:
    """Plain `colony` inside a Claude Code session: that session becomes the lead, with no new session. It never asks
    what it is.

    No .colony/colony.toml: it prints the setup prompt for this session to follow. A helper Colony opened
    ($COLONY_SESSION set to a builder's name) stays a helper. Otherwise `colony who` shows the live leads: with none,
    this session claims `<person>-main-lead` over the whole repo; with some, it names them and their folders, and asks
    the person only what's theirs, then claims those folders with `colony claim`. A first message of "join" or
    "join <lead>" makes it a helper instead, through `colony join`."""
    from colony import presence, wait

    if not config_path().exists():
        print(f"{DISPLAY}: not set up in this repo, since {DIR}/{CONFIG_NAME} is missing. Set it up in this session: "
              "follow the setup prompt below, asking the person its questions here.\n")
        print(fill_names(package_file("prompts", "setup.md")))
        return 0
    config = load_config()
    print(f"{DISPLAY}: set up here, project {config['project']['name']}, {mode(config)} mode.")
    from colony import configs

    # Old settings and stray worktrees, once a day; a dry run prints them and keeps no record.
    configs.say(config, configs.briefing(config)[len(configs.LAST):], always=bool(getattr(args, "dry_run", False)),
                out=sys.stdout)
    me = os.environ.get(SESSION_ENV, "").lower()
    if me and not (me == LEAD and not wait.named()):
        role = section(config, "Lead" if me == LEAD else "Builder")
        kind = "a lead" if me == LEAD else "a helper, for good: it never asks the person anything"
        print(f"This session is {me}, which {NAME} opened, and is {kind}. Run `{NAME} playbook {role.lower()}` and "
              "follow what it prints.")
        return 0
    try:
        person = person_of(config, args)
    except ColonyError:
        people = sorted({a["person"] for a in config["accounts"].values()} - {"any"})
        print(f"Next: ask the person which of {', '.join(people)} they are, then run `{NAME} --person <them>`.")
        return 0
    from colony import profile

    orchestrating = profile.load(person=person, config=config).value("team.shape", LEAD) == ORCHESTRATOR
    print(f"A session a person types into is {'an orchestrator' if orchestrating else 'a lead'}. (When their first "
          f"message was \"join\" or \"join <lead>\", run `{NAME} join [<lead>]` instead, and be that lead's helper; "
          f"when it was \"{ORCHESTRATOR}\" or \"{ORCHESTRATOR} <area>\", run `{NAME} {ORCHESTRATOR} [<area>]`, and be "
          f"that orchestrator; \"o\" is short for \"{ORCHESTRATOR}\", and runs `{NAME} o`.)")
    if quiet_lead(config, person):
        print(f"{person} wants a quiet lead ([people.{person}] quiet_lead = true): act on notifications silently, "
              "write to them only to converse or when they must act, and put your own status lines on the board, "
              "never in chat.")
    alive, _, note = presence.everyone(config)
    if note:
        print(note)
    if orchestrating:
        return orchestrator_next(config, args, person, alive)
    leads = [status for status in alive if status.kind == "lead"]
    if not leads:
        name, token = claim_lead(config, args, "main", [])
        if not token:
            print(f"No other lead is alive, so this session would lead {name}, over the whole repo. Nothing ran.")
            return 0
        print(f"No other lead is alive, so this session leads {name}, over the whole repo.")
        print(take_name(name))
        print(f"Next: {identity_note(*lead_pairs(config, args, name, token))}; start `{NAME} wait` in "
              "the background within 2 minutes, load the colony-lead skill, and follow the briefing's next step.")
        from colony import boot  # the startup routine, without being asked

        boot.after_claim(config, args)
        return 0
    held = sorted({folder for status in leads for folder in status.folders})
    print(f"Live leads ({len(leads)}), whose folders this lead avoids:")
    for status in sorted(leads, key=lambda s: s.name):
        print(f"- {status.name} ({status.person or 'unknown person'}, {status.computer or 'unknown computer'}): "
              f"{presence.held_text(status)}")
    print(f"Next: say who is leading what, in one line, and ask the person only \"What's mine?\". Then run "
          f"`{NAME} claim <a short stream name> <folder> ...` for their answer"
          + (f", avoiding {', '.join(held)}" if held else "")
          + f". It names this lead {person.lower()}-<stream>-lead and prints the env line every command starts with.")
    return 0


def orchestrators_of(person: str, alive: list) -> tuple[list[str], list[str]]:
    """A person's orchestrators: the live ones, and the stopped ones this clone's registry still holds, each by name."""
    from colony import folders as registry

    prefix = f"{person.lower()}-"
    live = sorted(s.name for s in alive if s.kind == "lead" and orchestrator_named(s.name) and s.name.startswith(prefix))
    stopped = sorted(name for name in registry.leads() if orchestrator_named(name) and name.startswith(prefix)
                     and name not in live)
    return live, stopped


def orchestrator_next(config: dict, args, person: str, alive: list) -> int:
    """Plain `colony` in orchestrator mode: this session claims no folders. With no orchestrator of the person's alive,
    it takes their plain name, `<person>-orchestrator`, or resumes it. With one alive, it asks nothing but which area
    this one runs, naming the person's orchestrators already running and the stopped ones it can resume."""
    from colony import presence

    live, stopped = orchestrators_of(person, alive)
    if not live:
        if others := [name for name in stopped if name != presence.orchestrator_of(person)]:
            print(f"Stopped, and resumed by naming its area: {', '.join(others)}.")
        return become_orchestrator(config, args, person, "")
    print(f"{person}'s live orchestrators: {', '.join(live)}.")
    if stopped:
        print(f"Stopped, and resumed by naming its area: {', '.join(stopped)}.")
    print(f"Orchestrator mode (team.shape = {ORCHESTRATOR}): this session holds no folders, since its group leads "
          f"claim them. Next: ask the person only which area this orchestrator runs, such as engine or marketing. "
          f"Then run `{NAME} {ORCHESTRATOR} <area>` for their answer. It names this session "
          f"{person.lower()}-<area>-{ORCHESTRATOR} and prints the env line every command starts with.")
    return 0


def orchestrate(config: dict, args) -> int:
    """`colony orchestrator [<area>]`: this session becomes the orchestrator `<person>-<area>-orchestrator`, or with no
    area the person's plain `<person>-orchestrator`, for this session only, whatever team.shape says, the way
    `colony join` makes a helper. It holds no folders, so no lead's claim clashes with it, and one person runs one per
    area. A stopped one resumes by its name. `--rename <new>` moves an orchestrator to a new name instead
    (rename_orchestrator), and `--retire` deletes a stopped one (retire_orchestrator). `colony o` runs it with no
    area."""
    me = os.environ.get(SESSION_ENV, "").lower()
    if me and me != LEAD:
        raise ColonyError(f"this session is {me}, a helper for good: only a session a person types into orchestrates")
    if getattr(args, "retire", False):
        if getattr(args, "rename", None):
            raise ColonyError("--retire and --rename don't go together: retire one, or rename it")
        return retire_orchestrator(config, args)
    if getattr(args, "rename", None):
        return rename_orchestrator(config, args)
    return become_orchestrator(config, args, person_of(config, args), (args.area or "").lower())


def become_orchestrator(config: dict, args, person: str, area: str) -> int:
    """Claim the orchestrator of `area`, or the person's plain one with none, resuming it when this clone knows it."""
    from colony import folders as registry, presence

    known = presence.orchestrator_of(person, area) in registry.leads()
    name, token = claim_lead(config, args, area, [], orchestrator=True)
    if not token:
        print(f"This session would {'resume' if known else 'be'} the orchestrator {name}, over no folders. Nothing "
              "ran.")
        return 0
    print(f"This session {'resumes' if known else 'is'} the orchestrator {name}, over no folders: its group leads "
          "claim them.")
    print(take_name(name))
    print(f"Next: {identity_note(*lead_pairs(config, args, name, token))}; start `{NAME} wait` in the background "
          f"within 2 minutes, load the colony-lead skill, and follow what `{NAME} playbook orchestrator` prints.")
    from colony import boot  # the startup routine, without being asked

    boot.after_claim(config, args)
    return 0


def orchestrator_called(person: str, given: str) -> str:
    """An orchestrator's name from what a command was given: a full name ending in -orchestrator, or an area."""
    from colony import presence

    given = given.lower()
    if orchestrator_named(given) and SESSION_NAME.fullmatch(given):
        return given
    return presence.orchestrator_of(person, given)


def own_files(folder: Path, name: str) -> list[Path]:
    """A session's state files in `folder`: `<name>.json`, its heartbeat and every `<name>-<part>.json`, but never a
    lock, which a running command may hold, nor another session's, such as `<name>-web-lead.json`."""
    found = []
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if path.suffix == ".lock" or not path.name.startswith((f"{name}.", f"{name}-")):
            continue
        part = path.name[len(name) + 1:].split(".")[0]
        if path.name[len(name)] == "-" and re.search(rf"(^|-)({LEAD}|{ORCHESTRATOR})(-|$)", part):
            continue
        found.append(path)
    return found


def rename_orchestrator(config: dict, args) -> int:
    """`colony orchestrator [<old>] --rename <new>`: move an orchestrator, live or stopped, to a new name. `<old>` is
    an area or a full name, and with none this session's own orchestrator; `<new>` is an area or a full name, such as
    ana-orchestrator. Its state files move, its handover and status among them, its plan names it, the registry and
    every saved identity of its session carry the new name, and each of its group leads still at work hears one line.
    A live one keeps its token, so its session goes on as the new name once its wait starts again."""
    from colony import boot, folders as registry, presence, wait

    person = person_of(config, args)
    mine = os.environ.get(wait.LEAD_ENV, "").lower()
    if not args.area and not orchestrator_named(mine):
        raise ColonyError(f"name the orchestrator to rename: `{NAME} {ORCHESTRATOR} <its area or name> --rename "
                          "<new>`, inside it or on its computer")
    old, new = orchestrator_called(person, args.area or mine), orchestrator_called(person, args.rename)
    if new == old:
        raise ColonyError(f"{old} has that name already")
    project = config["project"]["name"]
    leads = registry.leads()

    def held(name: str) -> bool:
        return name in leads or wait.heartbeat_path(project, name).exists() or boot.plan_path(config, name).exists()

    alive, _, note = presence.everyone(config)
    if note:
        print(note, file=sys.stderr)
    if not held(old):
        raise ColonyError(f"this computer holds no orchestrator {old}: `{NAME} who` shows the live ones")
    if held(new) or any(status.name == new for status in alive):
        raise ColonyError(f"{new} is taken: pick another name")
    if elsewhere := next((s.computer for s in alive if s.name == old and s.computer != presence.computer()), ""):
        raise ColonyError(f"{old} is alive on {elsewhere}: rename it there")
    plan_file = boot.plan_path(config, old)
    files = own_files(wait.state_path(project, LEAD).parent, old) + ([plan_file] if plan_file.exists() else [])
    plan = boot.read_plan(config, old) or {}
    groups = [g for g in plan.get("groups", []) if g.get("started") and not g.get("done_at") and g.get("lead")]
    if getattr(args, "dry_run", False):
        print(f"This would rename {old} to {new}: {len(files)} state files, with its plan, and its registry entry, "
              f"and tell {len(groups)} group lead{'s' if len(groups) != 1 else ''}. Nothing ran.")
        return 0
    for path in files:
        path.replace(path.with_name(path.name.replace(old, new, 1)))
    beat = wait.read_json(wait.heartbeat_path(project, new), None)
    if isinstance(beat, dict):
        wait.write_json(wait.heartbeat_path(project, new), {**beat, "session": new})
    if plan:
        boot.write_plan(config, new, {**plan, "lead": new})
    with registry.changing() as data:
        for key in ("leads", "seen", "since"):
            if old in data[key]:
                data[key][new] = data[key].pop(old)
        data["rest"] = [new if name == old else name for name in data["rest"]]
    for path in sorted(identity_path("any").parent.glob("*.json")):
        saved = wait.read_json(path, None)
        if isinstance(saved, dict) and str(saved.get(wait.LEAD_ENV, "")).lower() == old:
            write_identity(path, {**saved, wait.LEAD_ENV: new})
    for group in groups:
        registry.tell(config, group["lead"], f"your orchestrator {old} is now {new}: report with `{NAME} say {new} "
                      f"\"{group['name']}: <what>\"`, and `{NAME} plan show --of {new} --group {group['name']}` "
                      "shows your group", new)
    told = f", and told {', '.join(g['lead'] for g in groups)}" if groups else ""
    print(f"Renamed {old} to {new}: moved {len(files)} state files, with its plan, handover and status{told}.")
    if mine == old:
        token = os.environ.get(wait.TOKEN_ENV, "")
        print(f"Next: {identity_note(*lead_pairs(config, args, new, token))}; stop your `{NAME} wait` and start it "
              f"again in the background, so it reads the lines for {new}. {take_name(new)}")
    elif any(status.name == old for status in alive):
        registry.tell(config, old, f"urgent: you are now {new}: stop your `{NAME} wait` and start it again in the "
                      f"background, so it reads the lines for {new}", new)
        print(f"{old} is alive here, and heard to start its wait again as {new}.")
    return 0


def retire_orchestrator(config: dict, args) -> int:
    """`colony orchestrator <area or name> --retire`: delete a stopped orchestrator for good: its plan and every copy
    of it, such as `plan-<name>.json.bak`, its state files, its handover and status among them, its registry entry, and
    every loan, borrow or ask this clone's registry holds to it, so `colony leads` stops listing them. A copy of its
    plan alone is enough to retire it. It refuses one alive here or on another computer, one this computer doesn't
    hold, and runs nothing when GitHub can't say whether it is alive elsewhere. `--dry-run` lists what it would
    delete."""
    from colony import boot, folders as registry, presence, wait

    if not args.area:
        raise ColonyError(f"name the orchestrator to retire: `{NAME} {ORCHESTRATOR} <its area or name> --retire`")
    name = orchestrator_called(person_of(config, args), args.area)
    project = config["project"]["name"]
    plan_file = boot.plan_path(config, name)
    plans = ([plan_file] if plan_file.exists() else []) + sorted(plan_file.parent.glob(f"{plan_file.name}.*"))
    if not (name in registry.leads() or wait.heartbeat_path(project, name).exists() or plans):
        raise ColonyError(f"this computer holds no orchestrator {name}: `{NAME} leads` lists the ones it holds")
    alive, _, note = presence.everyone(config)
    if note:
        raise ColonyError(f"{note}; so {name} may be alive on another computer, and nothing was deleted: try again "
                          "once GitHub reads")
    if live := next((s for s in alive if s.name == name), None):
        where = "here" if live.computer == presence.computer() else f"on {live.computer or 'another computer'}"
        raise ColonyError(f"{name} is alive {where}: only a stopped orchestrator retires, so stop it first")
    files = own_files(wait.state_path(project, LEAD).parent, name) + plans
    data = registry.load()

    def to_it(grant: dict) -> bool:
        return grant.get("to") == name or (grant.get("from") == name and "by" in grant)

    grants = [g for key in registry.GRANTS for g in data[key] if to_it(g)]
    loans = "; ".join(f"{g.get('from') if 'to' in g else g.get('by')}'s {registry.paths_text(g['paths'])}"
                      for g in grants)
    what = (f"{len(files)} file{'s' if len(files) != 1 else ''}" + (f" ({', '.join(p.name for p in files)})" if files
                                                                     else "")
            + (", its registry entry" if name in data["leads"] else "")
            + (f", and {len(grants)} loan{'s' if len(grants) != 1 else ''} other leads made to it ({loans})" if grants
               else ", and no loan other leads made to it"))
    if getattr(args, "dry_run", False):
        print(f"This would retire {name}, deleting {what}. Nothing ran.")
        return 0
    for path in files:
        path.unlink(missing_ok=True)
    with registry.changing() as held:
        held["leads"].pop(name, None)
        for key in registry.GRANTS:
            held[key] = [g for g in held[key] if not to_it(g)]
    print(f"Retired {name}: deleted {what}.")
    return 0


def fix_links(args) -> int:
    """`colony fix-links`: on Windows, turn on git's core.symlinks and turn every symbolic link git wrote as a plain
    text file back into a link, in the repo and all its worktrees, then print the counts. It replaces only an untouched
    stub, whose text is exactly its target, and keeps and names an edited one. On macOS and Linux it does nothing."""
    if not portable.WINDOWS:
        print(f"{NAME} fix-links: nothing to do, since git makes real links on this system.")
        return 0
    root = repo_root()
    if not portable.can_symlink():
        raise ColonyError(f"this computer can't make symbolic links: {portable.DEVELOPER_MODE}, then run "
                          f"`{portable.FIX_LINKS}` again. Nothing changed.")
    if args.dry_run:
        print(f"Would turn on core.symlinks in {root} and restore the plain-file links in its "
              f"{len(portable.checkouts(root))} checkouts. Nothing ran.")
        return 0
    report = portable.repair_links(root)
    print(f"core.symlinks is on. Restored {report['restored']} links in {report['checkouts']} checkouts; "
          f"{report['already']} were links already, {report['missing']} missing.")
    if report["edited"]:
        print(f"Kept {len(report['edited'])} edited, since their text is no longer the link's target:")
        for path in report["edited"]:
            print(f"- {path}")
    return 0


def warn_links() -> None:
    """Say in one line when this repo's symbolic links are plain text files on Windows, and how to fix it. Quiet
    outside a git checkout, and on macOS and Linux."""
    top = _out(["git", "rev-parse", "--show-toplevel"])
    note = portable.links_note(Path(top)) if top else ""
    if note:
        print(note, file=sys.stderr)


def skill_install(args) -> int:
    """`colony skill-install`: copy the colony-setup skill into a Claude settings folder's skills/, so a session in
    any repo, before setup, knows how to set Colony up."""
    folder = Path(args.config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    target = folder / "skills" / SETUP_SKILL
    if args.dry_run:
        print(f"would write {target}/. Nothing ran.")
        return 0
    if not folder.is_dir():
        raise ColonyError(f"{folder} is not a Claude settings folder: pass --config-dir")
    _copy_tree(resources.files(__package__).joinpath("skills", SETUP_SKILL), target)
    print(f"wrote {target}/")
    return 0


FIRST_RUN = ".colony-first-run"  # the marker, in the settings folder, that says the first run installed the skill


EPHEMERAL = re.compile(r"[\\/](?:archive|builds)-v\d+[\\/]")  # uv's cache folders, where a uvx run lives


def install_permanently() -> None:
    """In a uvx or npx run, which lives in uv's cache and is gone afterwards, install Colony for good with
    `uv tool install puffin-colony`, once, so the sessions it opens find `colony` on PATH later."""
    if not EPHEMERAL.search(sys.prefix) or shutil.which("uv") is None:
        return
    listed = _out(["uv", "tool", "list"])
    if re.search(r"^puffin-colony\b", listed, re.M):
        return
    print(f"{NAME}: installing {DISPLAY} for good with `uv tool install puffin-colony`, so later sessions find "
          f"`{NAME}` on PATH", file=sys.stderr)
    try:
        run = subprocess.run(["uv", "tool", "install", "puffin-colony"], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"{NAME}: the install did not run, and this run goes on: {e}", file=sys.stderr)
        return
    if run.returncode:
        print(f"{NAME}: the install failed, and this run goes on: {(run.stderr or run.stdout).strip()[:300]}",
              file=sys.stderr)
        return
    subprocess.run(["uv", "tool", "update-shell"], capture_output=True)


def first_run() -> None:
    """Install Colony for good when this is a uvx or npx run (install_permanently). The first time `colony` runs on
    a computer, install the colony-setup skill as `colony skill-install` does, so a
    plain hi works in a repo that has never used Colony. The marker makes it happen once: a skill the person removes
    stays removed. A computer without Claude's settings folder yet is skipped, and tried again on the next run."""
    install_permanently()
    folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    marker = folder / FIRST_RUN
    if not folder.is_dir() or marker.exists():
        return
    target = folder / "skills" / SETUP_SKILL
    try:
        if not target.exists():
            _copy_tree(resources.files(__package__).joinpath("skills", SETUP_SKILL), target)
            print(f"{NAME}: installed the {SETUP_SKILL} skill in {target}/, so a hi in any repo can set {DISPLAY} up",
                  file=sys.stderr)
        marker.write_text(f"{__version__}\n", newline="\n")
    except OSError:
        pass  # a settings folder we cannot write to never stops the command the person ran


def tools_list() -> str:
    """The one yes-or-no list of tools setup shows the person, with each tool's default and what it installs."""
    lines = ["Tools for this repo, one yes or no each, with the default in brackets:"]
    width = max(map(len, TOOLS))
    lines += [f"  {name:<{width}} [{default}] {text}" for name, (default, text) in offered().items()]
    return "\n".join(lines)


def merge_mcp(path: Path, names: list[str]) -> list[str]:
    """Add the named servers to a .mcp.json, keeping every entry already there, and return the names it added.

    A server the file already names keeps its own entry. A file that is not a JSON object with an
    `mcpServers` object is left as it is, with an error that says so.
    """
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except ValueError as e:
            raise ColonyError(f"{path} is not valid JSON ({e}): fix it, then run this again") from None
    if not isinstance(data, dict) or not isinstance(data.setdefault("mcpServers", {}), dict):
        raise ColonyError(f"{path} must hold a JSON object with an mcpServers object: fix it, then run this again")
    added = [name for name in names if name not in data["mcpServers"]]
    for name in added:
        data["mcpServers"][name] = json.loads(json.dumps(MCP_SERVERS[name]))
    if added:
        path.write_text(json.dumps(data, indent=2) + "\n", newline="\n")
    return added


def _copy_tree(source, target: Path) -> None:
    """Copy a package folder, with its subfolders, into `target`."""
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.is_dir():
            _copy_tree(item, target / item.name)
        else:
            (target / item.name).write_bytes(item.read_bytes())


def copy_skills(root: Path, names, keep: bool = False) -> tuple[list[str], list[str]]:
    """Copy the package's named skills into the repo's .claude/skills/, and return the folders written and kept.
    With `keep`, a skill folder the repo already has stays as it is."""
    written, kept = [], []
    for name in names:
        target = root / ".claude" / "skills" / name
        if keep and target.exists():
            kept.append(f".claude/skills/{name}/")
            continue
        _copy_tree(resources.files(__package__).joinpath("skills", name), target)
        written.append(f".claude/skills/{name}/")
    return written, kept


def _gh_api(path: str, raw: bool = False) -> bytes:
    """One read-only `gh api` call's output, through this computer's GitHub gate (wait.gh), or an error naming the
    call and gh's message."""
    from colony import wait

    return wait.gh("api", path, *(["-H", "Accept: application/vnd.github.raw+json"] if raw else []), binary=True)


def _download(repo: str, commit: str, folder: str, target: Path) -> None:
    """Write every file of a repo's folder at a commit into `target`, keeping its subfolders."""
    for entry in json.loads(_gh_api(f"repos/{repo}/contents/{folder}?ref={commit}")):
        name = entry["name"]
        if name in ("", ".", "..") or "/" in name or "\\" in name:
            raise ColonyError(f"{repo} lists a file named {name!r}: nothing more was downloaded")
        if entry["type"] == "dir":
            _download(repo, commit, entry["path"], target / name)
        elif entry["type"] == "file":
            target.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(_gh_api(f"repos/{repo}/contents/{entry['path']}?ref={commit}", raw=True))


def fetch_skill(root: Path, tool: str) -> str:
    """Download an outside skill at its pinned commit into the repo's .claude/skills/, and return its folder."""
    repo, commit, folder, name = OUTSIDE_SKILLS[tool]
    _download(repo, commit, folder, root / ".claude" / "skills" / name)
    return f".claude/skills/{name}/"


def tools(args) -> int:
    """`colony tools`: print the list setup offers, or write the named tools into this repo after the person's yes.

    The MCP servers merge into .mcp.json, the role and starter skills copy from the package, and an outside skill
    downloads at its pinned commit through gh. It ends by printing the [tools] table for colony.toml.
    """
    from colony import guards

    if not args.names:
        print(tools_list())
        return 0
    unknown = [name for name in args.names if name not in TOOLS]
    if unknown:
        raise ColonyError(f"{unknown[0]!r} is not a tool: choose from {', '.join(TOOLS)}")
    chosen = [name for name in TOOLS if name in args.names]
    mcps = [name for name in chosen if name in MCP_SERVERS]
    skills = [*(ROLE_SKILLS if "role-skills" in chosen else ()),
              *(guards.STARTER_SKILLS if "starter-skills" in chosen else ())]
    skills += [OUTSIDE_SKILLS[name][3] for name in chosen if name in OUTSIDE_SKILLS]
    root = repo_root()
    if args.dry_run:
        print(f"tools plan for {root}: {', '.join(chosen)}")
        if mcps:
            print(f"  .mcp.json: add {', '.join(mcps)}, keeping every entry already there")
        for skill in skills:
            print(f"  .claude/skills/{skill}/")
        print("Nothing ran.")
        return 0
    if mcps:
        added = merge_mcp(root / ".mcp.json", mcps)
        kept = [name for name in mcps if name not in added]
        print(f"wrote .mcp.json: added {', '.join(added) or 'nothing'}"
              + (f", kept the entries already there for {', '.join(kept)}" if kept else ""))
    if "role-skills" in chosen:
        print("wrote", ", ".join(copy_skills(root, ROLE_SKILLS)[0]))
    if "starter-skills" in chosen:
        written, kept = copy_skills(root, guards.STARTER_SKILLS, keep=True)
        also = f", and kept {', '.join(kept)}, which the repo already has" if kept else ""
        print(f"wrote {', '.join(written) or 'no starter skill'}{also}")
    for name in chosen:
        if name in OUTSIDE_SKILLS:
            print("wrote", fetch_skill(root, name))
    print(f"\nAdd this table to {DIR}/{CONFIG_NAME}:\n[tools]\nmcp = {json.dumps(mcps)}\nskills = {json.dumps(skills)}")
    return 0


def section(config: dict, role: str) -> str:
    """The playbook section a lead or builder follows: its role's, `Lead` or `Builder`, or `Hack` in hack mode."""
    return "Hack" if mode(config) == "hack" else role


def playbook_parts(text: str) -> tuple[str, dict[str, str]]:
    """A playbook's intro, and each `##` or `###` section by its lowercased name, a `##` one with its subsections. A
    name both levels use, such as The board, is the `##` section's, which comes first."""
    heads = list(re.finditer(r"^(#{2,3}) +(.+?)\s*$", text, re.M))
    parts: dict[str, str] = {}
    for i, head in enumerate(heads):
        end = next((after.start() for after in heads[i + 1:] if len(after[1]) <= len(head[1])), len(text))
        parts.setdefault(head[2].lower(), text[head.start():end].strip())
    return (text[:heads[0].start()] if heads else text).strip(), parts


def playbook(config: dict, args) -> int:
    """`colony playbook <role or section> ...`: print only the named parts of this repo's installed playbook, so a
    session reads its own part and not the whole file. A role, lead, builder, orchestrator or hack, prints the intro,
    its own section and the shared ones it needs (PLAYBOOK_ROLES), and in hack mode lead and builder mean hack. Any
    other word names one section, such as tiers or capacity, and a skill the prompt hook names (PLAYBOOK_SKILLS), such
    as sharpen, prints the package's copy of that skill. With no playbook installed it reads the package's."""
    path = repo_root() / DIR / "playbook.md"
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    else:
        print(f"{NAME}: {DIR}/playbook.md is not installed here, so this is the package's copy", file=sys.stderr)
        text = package_file("playbook.md")
    intro, parts = playbook_parts(text)
    _, packaged = playbook_parts(package_file("playbook.md"))
    added: list[str] = []  # a role's section an older copy lacks, such as Build, printed from the package
    from colony import build

    out: list[str] = [line] if (line := build.entry_line(config)) and any(
        word.lower() in ("lead", "build", "orchestrator") for word in args.names) else []
    for word in args.names:
        word = " ".join(word.replace("-", " ").replace("_", " ").split()).lower()
        if word in ("lead", "builder"):
            word = section(config, word.title()).lower()
        names = [name.lower() for name in PLAYBOOK_ROLES.get(word, (word,))]
        if word.replace(" ", "-") in PLAYBOOK_SKILLS and word not in parts:  # a skill the prompt hook names
            out.append(re.sub(r"\A---\n.*?\n---\n", "", package_file("skills", word.replace(" ", "-"), "SKILL.md"),
                              flags=re.S).strip())
            continue
        if names[0] not in parts:  # an older copy may lack a shared section, which a role then goes without
            known = ", ".join(dict.fromkeys([*PLAYBOOK_ROLES, *parts]))
            raise ColonyError(f"{path} has no {names[0]} section; name a role or a section: {known}")
        if word in PLAYBOOK_ROLES:
            for name in names:
                if name not in parts and name in packaged:
                    parts[name] = packaged[name]
                    added.append(name)
        if word in ("lead", "orchestrator") and not line:  # pane builders: the old route is the route
            names.append("fallback")  # only a copy that has it: an older one keeps those steps in its Lead
        names = [name for name in names if name in parts]
        if word in PLAYBOOK_ROLES and intro not in out:
            out.append(intro)
        out += [parts[name] for name in names if parts[name] not in out]
    print("\n\n".join(out))
    if used := [name for name in added if packaged[name] in out]:
        print(f"\n({', '.join(used)}: from the installed package, since {path.name} here has no such section)")
    rest = [name for name in parts if name not in added and parts[name] not in out and not any(parts[name] in part for part in out)]
    if rest:
        print(f"\nOther sections, each with `{NAME} playbook <section>` when a step points there: {', '.join(rest)}.")
    return 0


def lead(config: dict, args) -> int:
    """Open the person's lead."""
    return launch(config, args, LEAD, "lead", LEAD_PROMPT.replace("{dir}", DIR))


def with_orders(prompt: str, orders: str) -> str:
    """A helper's first prompt with the standing orders its lead passes it (boot.helper_brief) after it."""
    return f"{prompt}\n\n{orders}" if orders else prompt


def builder_prompt(name: str, config: dict, orders: str = "", card=None) -> str:
    """A builder's first prompt, with the standing orders its lead passes it (boot.helper_brief) after it. Opened for
    a small card (`colony open <name> --card <n>`, cards.starts_lean), it is the lean prompt instead: the card's body,
    its paths and the rule lines that bind them (cards.lean_brief), with no playbook to read first. A card that can't
    be read, isn't small, or is a bug card, gets the usual prompt."""
    if card not in (None, "") and mode(config) != "hack":
        from colony import cards, wait

        try:
            found = json.loads(wait.gh("issue", "view", str(card), "--repo", config["project"]["repo"], "--json",
                                       "title,body") or "{}")
        except (ColonyError, OSError, ValueError, KeyError) as e:
            print(f"{NAME}: card #{card} could not be read, so {name} starts with the usual prompt: {e}",
                  file=sys.stderr)
            found = {}
        body = found.get("body") or ""
        if found and cards.starts_lean(body, title=found.get("title") or ""):
            prompt = LEAN_PROMPT.format(builder=name, card=card, name=NAME, dir=DIR)
            brief = cards.lean_brief(repo_root(), int(card), found.get("title") or "", body)
            return with_orders(f"{prompt}\n\n{brief}", orders)
    prompt = BUILDER_PROMPT.replace("{dir}", DIR).replace("{builder}", name)
    return with_orders(prompt, orders)


def warm_prompt(name: str, config: dict, orders: str = "") -> str:
    """A warm builder's first prompt: the builder's, and the steps that prime it and hold it on "warm" until a card
    comes (capacity.fill_warm)."""
    prompt = builder_prompt(name, config) + " " + WARM_PROMPT.replace("{name}", NAME)
    return with_orders(prompt, orders)


def open_builder(config: dict, args) -> int:
    """Open a builder on this computer in a new cmux workspace (the lead runs this). A named lead's wait then expects
    its status comment (wait.expect_status). A task group's lead name opens that group's lead instead, or refuses
    (boot.open_plan_lead). A builder whose last session for this lead stopped with its context under half full
    continues that conversation on its account instead of starting afresh (recover.continuable)."""
    from colony import wait

    from colony import recover

    from colony import capacity

    from colony import cards

    from colony import boot

    if getattr(args, "here", False):  # this computer, never a host, and a session that outlives this command:
        args.background = True  # a lead's Bash task ran `colony --here open` in this terminal, and the helper ended
    if (group := boot.plan_group_of(config, args.name)) is not None:  # a task group's lead's name, never a helper
        return boot.open_plan_lead(config, args, group)
    lead = os.environ.get(wait.LEAD_ENV, "").lower()
    reserved = cards.reserved_now(config, lead)
    cards.refuse_reserved(args.name, reserved, f"{args.name} did not open")
    if (held := holder(config, args.name, lead)) is not None:
        free_of_held(config, args, held, lead, reserved)
    named_account = getattr(args, "account", None)  # a queued open picks its account once its slot frees
    card = getattr(args, "card", None)  # an open for a card starts on it afresh, with its lean prompt
    last = recover.continuable(config, args.name, lead) if card in (None, "") else None
    if last is not None:  # its conversation lives on its own account, and stays on this computer (hosting.choose)
        args.resume, args.account = last["id"], recover.account_of(config, last)
    capacity.choose_helper_account(config, args)  # an account under its cap of busy helpers, unless --account
    args.hosts = True  # a host with more room may open it (hosting.choose)
    args.await_host = True  # and then it returns only on the host's word that the helper registered (await_reply)
    if getattr(args, "queue", False) and not capacity.room_now(config, args):  # wait for that computer's next slot
        return capacity.queue_open(config, args, args.name, lead, named_account)
    # never past this computer's slots unless a host takes it; an open here, never a host's, waits past the load limit
    if not args.dry_run and capacity.refuse_past_room(config, args, args.name) is None:
        capacity.wait_for_room(capacity.load_limit(config), {"pid": os.getpid(), "session": args.name, "lead": lead,
                                                             "command": f"{NAME} open {args.name}"})
    if lead and not args.dry_run:
        wait.expect_status(config["project"]["name"], lead, args.name)
    if last is not None:
        return launch(config, args, args.name, "builder", CONTINUE_PROMPT.format(builder=args.name, name=NAME))
    return launch(config, args, args.name, "builder", builder_prompt(args.name, config, boot.helper_brief(config),
                                                                     card=getattr(args, "card", None)))


def open_again(args, name: str, queue: bool = False) -> str:
    """The `colony open` command that opens `name` with the options this one was given, --queue added with `queue`:
    the exact next command a refusal names."""
    options = [f"--{flag} {value}" for flag in ("person", "account", "on", "card")
               if (value := getattr(args, flag, None)) not in (None, "")]
    return " ".join([NAME, "open", name, *options, *(["--queue"] if queue or getattr(args, "queue", False) else [])])


def free_of_held(config: dict, args, held, lead: str, reserved: dict) -> None:
    """`colony open`'s check of a name a live helper holds on another computer or for another lead (holder): one name
    is one session. When it is this lead's own helper on a host, and a stop `colony stop` asked of that host for it
    waits there (hosting.stop_request), open waits for that stop to land (hosting.await_stop) and returns once the
    name is free, since a lead that stops a helper and opens it again, such as on another computer, means that. Else
    it refuses, naming the exact next command: the open of the next free name (free_helper), and for this lead's own
    helper the stop that frees its name."""
    from colony import hosting, presence

    name, where, owner = args.name, held.computer or "another computer", held.lead or "another lead"
    ours = not (lead and held.lead and held.lead != lead)
    why = ""
    if ours and held.computer and held.computer != presence.computer():
        try:
            comments = presence.read_comments(config)
        except (ColonyError, OSError, ValueError, KeyError):
            comments = []
        person = person_of(config, args)
        if (request := hosting.stop_request(config, comments, name, held.computer, person)) is not None:
            print(f"{name} is live on {where} until the stop `{NAME} stop {name}` asked of it lands there: waiting up "
                  f"to {hosting.STOP_WAIT // 60} minutes for it", flush=True)
            why = hosting.await_stop(config, request, lambda: holder(config, name, lead) is not None, person)
            if not why:
                return
    try:
        alive, gone, _ = presence.everyone(config)
        free = free_helper(config, alive, gone=gone, held=reserved)
    except (ColonyError, OSError, ValueError, KeyError):
        free = ""
    first = f"`{open_again(args, free)}` opens a free name now" if free else \
        f"`{NAME} helpers 1 --open` opens a free name now"
    if why:
        raise ColonyError(f"{name} did not open: it is still live on {where} for {owner}, since {why}: {first}")
    if ours:
        raise ColonyError(f"{name} did not open: it is live on {where} for {owner}: {first}, or `{NAME} stop {name}` "
                          f"stops it, and then `{open_again(args, name)}` waits for that stop and opens it")
    raise ColonyError(f"{name} did not open: it is live on {where} for {owner}, whose name it is: {first}")


LOCAL = "local.toml"  # this computer's own answers, such as the last helpers answer; git-ignored
OPEN, PASTE = "open", "paste"


def local_path() -> Path:
    return repo_root() / DIR / LOCAL


def read_local() -> dict:
    """.colony/local.toml, or {} when there is none."""
    try:
        return tomllib.loads(local_path().read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def write_local(values: dict) -> None:
    """Write .colony/local.toml, and make sure git ignores it."""
    path = local_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{key} = {json.dumps(value)}\n" for key, value in sorted(values.items())), newline="\n")
    ignore = path.parent / ".gitignore"
    lines = ignore.read_text().splitlines() if ignore.exists() else []
    if LOCAL not in lines:
        ignore.write_text("\n".join([*lines, LOCAL]) + "\n", newline="\n")


def helpers(config: dict, args) -> int:
    """`colony helpers <n>`: the lead needs n helpers. With no answer, it prints the one question the lead asks the
    person every time, with the last answer as the default: open them myself, or you paste? `--open` opens them on
    this computer: cmux windows when the lead runs in a terminal or cmux, else background sessions, with `colony view`
    to see them in cmux. `--paste` prints one `colony join <lead>` per helper, for any computer. Either answer becomes
    the next default, in .colony/local.toml. `--open` opens them in waves, each on an account under its cap of busy
    helpers, while this computer has room (capacity.open_helpers). The question names the account the first would
    open on now (capacity.place), never a live lead's own unless the rule for it allows."""
    from colony import wait

    lead = wait.lead_name(config, args)
    if getattr(args, "warm", None) is not None:
        if args.warm < -1:
            raise ColonyError(f"--warm takes a count of 0 or more, not {args.warm}")
        from colony import capacity

        capacity.warm_command(config, args, lead)
        if args.count is None:
            return 0
    if args.count is None:
        raise ColonyError(f"`{NAME} helpers` needs a count, such as `{NAME} helpers 2`, or --warm")
    last = read_local().get("helpers_answer", OPEN)
    answer = OPEN if args.open else PASTE if args.paste else None
    if answer is None:
        from colony import capacity, presence  # the account a helper would open on now, as `--open` places it

        if getattr(args, "account", None):
            account, _, why = choose_account_why(config, args)
        else:
            try:
                alive = presence.everyone(config)[0]
            except (ColonyError, OSError, ValueError, KeyError):
                alive = []
            found, refused = capacity.place(config, args, capacity.busy(config, alive),
                                            capacity.lead_accounts(config, alive))
            account, why = (found[0], found[2]) if found else ("no account now", refused)
        first, second = ("Open them", "I'll paste") if last == OPEN else ("I'll paste", "Open them")
        print(f"Ask the person, with [{first}] as the default: \"I need {args.count} helper"
              f"{'s' if args.count != 1 else ''}. Open them myself on {account}, or you paste?\" "
              f"[{first}] [{second}]. Then run `{NAME} helpers {args.count} --{'open' if first == 'Open them' else 'paste'}`"
              f", or the other answer. ({why})")
        return 0
    if not args.dry_run:  # a dry run keeps the last answer as the default
        write_local({**read_local(), "helpers_answer": answer})
    if answer == PASTE:
        print(f"Paste this on any computer, in a cmux terminal or typed into an app session there; each connects to "
              f"{lead} by itself:")
        for _ in range(args.count):
            print(f"  {NAME} join {lead}")
        return 0
    from colony import capacity

    return capacity.open_helpers(config, args, lead)  # in waves, each on an account under its cap


ENV_WORD = re.compile(r"([A-Z_][A-Z0-9_]*)=(\S*)")  # one NAME=value word of `ps eww`, whose values hold no spaces here
CMUX_WORKSPACE_ENV = "CMUX_WORKSPACE_ID"  # the cmux workspace a process runs in, which cmux sets


def process_env(pid) -> dict[str, str]:
    """The environment one of this user's own processes started with, read for the few names Colony needs, whose
    values hold no spaces: /proc/<pid>/environ on Linux, `ps eww` elsewhere, {} when it can't be read, as on Windows
    or for another user's process."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {}
    if pid <= 1 or portable.WINDOWS:
        return {}
    proc = Path(f"/proc/{pid}/environ")
    try:
        if proc.exists():
            return dict(part.split("=", 1) for part in proc.read_text(errors="replace").split("\0") if "=" in part)
        run = subprocess.run(["ps", "eww", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                             timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    return dict(ENV_WORD.findall(run.stdout)) if run.returncode == 0 else {}


def session_folders(config: dict) -> list[str]:
    """Every Claude Code settings folder on this computer a Colony session may run on: each account's in colony.toml,
    then each other one `colony accounts scan` would find, such as ~/.claude-work, so a session on an account this
    computer's config leaves out is found too."""
    from colony import capacity

    named = [a["config_dir"] for a in config["accounts"].values()]
    scanned = sorted(str(path) for pattern in capacity.SCAN_FOLDERS for path in Path.home().glob(
        pattern.removeprefix("~/")) if path.is_dir())
    seen, found = set(), []
    for folder in [*named, *scanned]:
        key = str(Path(folder).expanduser().resolve())
        if key not in seen and Path(folder).expanduser().is_dir():
            seen.add(key)
            found.append(folder)
    return found


def pulse_names(project: str) -> dict[str, str]:
    """Each Claude Code session id on this computer whose `colony wait` wrote a pulse, with the Colony name that wait
    runs under, such as builder-2 or ana-web-lead."""
    from colony import wait

    folder = wait.state_path(project, LEAD).parent
    found = {}
    for path in sorted(folder.glob("*-pulse.json")) if folder.is_dir() else []:
        pulse = wait.read_json(path, {})
        if isinstance(pulse, dict) and pulse.get("session") and pulse.get("name"):
            found[str(pulse["session"])] = str(pulse["name"]).lower()
    return found


def colony_name(config: dict, agent: dict, pulses: dict[str, str], root) -> str:
    """A listed session's Colony name, without `<project>-`, or "" when it is no Colony session of this project. A
    background session carries its title, `<project>-<name>`. An interactive one, such as a helper in a cmux
    workspace, carries a name Claude Code made up, so its name comes from its wait's pulse, else from the
    $COLONY_SESSION it started with when it runs inside this clone. `root` is a function that returns this clone's main
    folder (main_root), called only for such a session, so a listing of background sessions runs no git."""
    prefix = f"{config['project']['name']}-"
    listed = str(agent.get("name", ""))
    if agent.get("kind") != "interactive" and listed.startswith(prefix):
        return listed.removeprefix(prefix).lower()
    if (by_pulse := pulses.get(str(agent.get("sessionId") or ""))):
        return by_pulse
    env = agent.get("env") or {}
    name = env.get(SESSION_ENV, "").lower()
    if not name:
        return listed.removeprefix(prefix).lower() if listed.startswith(prefix) and agent.get("id") else ""
    if name == LEAD and env.get(f"{NAME.upper()}_LEAD"):  # a named lead's own name
        name = env[f"{NAME.upper()}_LEAD"].lower()
    cwd, main = Path(agent.get("cwd") or "/").resolve(), root()
    return name if main is not None and (cwd == main or main in cwd.parents) else ""


def main_root() -> Path | None:
    """This clone's main folder, which every worktree of it shares, or None outside a clone."""
    common = _out(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"])
    return Path(common).resolve().parent if common else None


RECENT = 10  # seconds a listing of this computer's sessions stays recent enough for a helper's count (recent_sessions)
_listed: dict[str, tuple[float, list[dict]]] = {}  # each project's last listing in this process, with when


def recent_sessions(config: dict) -> list[dict]:
    """running_sessions, or this process's own listing of them from the last RECENT seconds, so the count launch makes
    right after its caller's costs no second `claude agents` per account."""
    held = _listed.get(config["project"]["name"])
    return held[1] if held and time.monotonic() - held[0] < RECENT else running_sessions(config)


def running_sessions(config: dict) -> list[dict]:
    """Every running Colony session of this project on this computer, as `claude agents --json` lists it per
    settings folder (session_folders), background and interactive, a session in a cmux workspace included. Each comes
    with its account's folder, `name` set to `<project>-<its Colony name>` (colony_name), the name Claude Code listed
    under `listed`, and for an interactive one the cmux workspace it runs in, when it runs in one."""
    project = config["project"]["name"]
    pulses, found, known = pulse_names(project), [], {}

    def root() -> Path | None:  # main_root, run once and only when an interactive session needs it
        if "root" not in known:
            known["root"] = main_root()
        return known["root"]

    for folder in session_folders(config):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
        if not is_default_dir(folder):
            env["CLAUDE_CONFIG_DIR"] = str(Path(folder).expanduser())
        try:
            run = subprocess.run(["claude", "agents", "--json"], capture_output=True, text=True, env=env, timeout=30)
            listed = json.loads(run.stdout) if run.returncode == 0 else []
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        for agent in listed if isinstance(listed, list) else []:
            if not isinstance(agent, dict) or not (agent.get("id") or agent.get("pid")):
                continue
            extra = {}
            if agent.get("kind") == "interactive" and agent.get("pid"):
                started = process_env(agent["pid"])
                extra = {"env": {k: v for k, v in started.items() if k.startswith(f"{NAME.upper()}_")}}
                if started.get(CMUX_WORKSPACE_ENV):
                    extra["cmux_workspace"] = started[CMUX_WORKSPACE_ENV]
            name = colony_name(config, {**agent, **extra}, pulses, root)
            if name:
                found.append({**agent, **extra, "listed": agent.get("name", ""), "name": f"{project}-{name}",
                              "config_dir": folder})
    _listed[project] = (time.monotonic(), found)
    return found


def cmux_workspaces() -> list[dict]:
    """The cmux workspaces of this window, each as {id, title, cwd}, or [] when cmux doesn't take commands from
    here."""
    cmux = cmux_command()
    if cmux is None:
        return []
    try:
        run = subprocess.run([cmux, "workspace", "list", "--json"], capture_output=True, text=True, timeout=10)
        listed = json.loads(run.stdout).get("workspaces", []) if run.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return []
    return [{"id": str(space["id"]), "title": str(space.get("custom_title") or space.get("title") or ""),
             "cwd": str(space.get("current_directory") or "")}
            for space in listed if isinstance(space, dict) and space.get("id")]


def rename_workspace(workspace: str, name: str) -> bool:
    """Rename one cmux workspace by its id, as its sidebar shows it; whether cmux renamed it."""
    cmux = cmux_command()
    if cmux is None or not workspace:
        return False
    try:
        return subprocess.run([cmux, "rename-workspace", "--workspace", workspace, "--", name], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


CMUX_WANTS_FORCE = "retry with --force"  # cmux 0.65's answer to closing a workspace that runs a process


def close_workspace(workspace: str) -> str:
    """Close one cmux workspace by its id, which ends the session in it: "" when cmux closed it, else why not, in
    cmux's own words. cmux 0.65 refuses to close a workspace that runs a process, which every session's does, with
    `confirmation_required: Workspace has a running process; retry with --force`: on that answer alone the close is
    tried once more with --force. An older cmux, which has no --force, closes such a workspace at the first try and
    never sees it. Only the workspace of the id given is closed, never one found by its name."""
    cmux = cmux_command()
    if cmux is None or not workspace:
        return "cmux is not found here" if workspace else "no workspace id"
    why = ""
    for force in ([], ["--force"]):
        try:
            run = subprocess.run([cmux, "workspace", "close", *force, workspace], capture_output=True, text=True,
                                 timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            return f"cmux didn't close workspace {workspace}: {e}"
        if run.returncode == 0:
            return ""
        why = (run.stderr or run.stdout or "").strip() or f"cmux ended with {run.returncode}"
        if force or CMUX_WANTS_FORCE not in why:
            break
    return f"cmux didn't close workspace {workspace}: {why}"


def blocked_sessions(config: dict) -> dict[str, dict]:
    """Each running Colony session `claude agents` lists as blocked, which waits on a prompt nobody sees, by its
    session name without the `<project>-`, in lower case, such as builder-1."""
    prefix = f"{config['project']['name']}-"
    return {agent["name"][len(prefix):].lower(): agent for agent in running_sessions(config)
            if agent.get("state") == "blocked"}


def attach_text(agent: dict) -> str:
    """The command that attaches to a running session on its own account."""
    if is_default_dir(agent["config_dir"]):
        return f"claude attach {agent['id']}"
    return f"CLAUDE_CONFIG_DIR={agent['config_dir']} claude attach {agent['id']}"


def view_commands(config: dict) -> list[list[str]]:
    """One cmux command per running Colony session: a workspace that attaches to it on its own account."""
    commands = []
    for agent in running_sessions(config):
        if not agent.get("id"):  # an interactive session already has its own window, and nothing to attach to
            continue
        attach = ["claude", "attach", agent["id"]]
        if not is_default_dir(agent["config_dir"]):
            attach = ["env", f"CLAUDE_CONFIG_DIR={agent['config_dir']}", *attach]
        commands.append([cmux_command() or "cmux", "new-workspace", "--name", agent["name"], "--cwd", agent.get("cwd") or str(repo_root()),
                         "--command", shlex.join(attach)])
    return commands


def view(config: dict, args) -> int:
    """`colony view`: open a cmux workspace for every running Colony session on this computer, attached to it, so
    background sessions show in cmux. Outside cmux it prints the commands instead."""
    commands = view_commands(config)
    if not commands:
        print(f"No {DISPLAY} session runs on this computer.")
        return 0
    if args.dry_run or not cmux_usable():
        if not args.dry_run:
            print("cmux doesn't take commands from here: run `colony view` in a cmux terminal, or these:")
        for command in commands:
            print(shlex.join(command))
        return 0
    for command in commands:
        subprocess.run(command)
    print(f"Opened {len(commands)} workspace{'s' if len(commands) != 1 else ''} in cmux.")
    return 0


def brief(name: str) -> tuple[str, str]:
    """A role's brief and where it came from: the repo's own {dir}/prompts/<name>.md, which setup copies with the
    project's values in, else the package's prompts/<name>.md."""
    own = repo_root() / DIR / "prompts" / f"{name}.md"
    if own.is_file():
        return own.read_text(), f"{DIR}/prompts/{name}.md"
    return package_file("prompts", f"{name}.md"), f"the package's prompts/{name}.md"


def open_brief(config: dict, args, role: str, **values: str) -> int:
    """Open a researcher or the spec agent on this computer, whose first prompt is its brief filled in:
    `{project}`, `{knowledge}` (the vault folder, `[knowledge] vault`) and the request (`{question}`, `{feature}` or
    `{release}`)."""
    from colony import batch, vault

    for key, value in values.items():
        values[key] = " ".join(value.split())
        if not values[key]:
            raise ColonyError(f"{NAME} {args.command} needs the {key}, in quotes")
    text, source = brief(role)
    try:
        prompt = batch.fill(text, project=config["project"]["name"], knowledge=vault.read_settings(config).vault,
                            **values)
    except KeyError as e:
        raise ColonyError(f"{source}: {e.args[0]}") from None
    from colony import boot, capacity  # a lead's researcher or spec agent is its helper: placed as one,

    capacity.choose_helper_account(config, args)  # off a live lead's own account, and started with its orders
    return launch(config, args, role, role, with_orders(prompt, boot.helper_brief(config)))


def research(config: dict, args) -> int:
    """`colony research "<question>"`: open a researcher, which answers one question with cited sources."""
    return open_brief(config, args, RESEARCHER, question=args.question)


def spec(config: dict, args) -> int:
    """`colony spec "<feature>"`: open the spec agent, which writes a FEATURE's requirements, design and tasks."""
    return open_brief(config, args, SPEC, feature=args.feature)


def origin_url() -> str:
    """The URL of this checkout's origin remote, or an empty string when it has none."""
    return _out(["git", "remote", "get-url", "origin"])


def join_missing(config: dict, args) -> list[str]:
    """What this computer lacks to run a builder: a clone of the repo, claude and its login, or gh auth."""
    repo, missing = config["project"]["repo"], []
    if repo.lower() not in origin_url().lower():
        missing.append(f"a clone of {repo}: run `gh repo clone {repo}`, then `{NAME} join` inside it")
    if shutil.which("claude") is None:
        missing.append("claude: install Claude Code, then sign in with /login")
    else:
        account, folder = choose_account(config, args)
        if not signed_in(folder):
            missing.append(f"the claude login for account {account}: open claude on that account and run /login")
    if shutil.which("gh") is None or subprocess.run(["gh", "auth", "status"], capture_output=True).returncode:
        missing.append("gh auth: run `gh auth login`")
    return missing


def pick_lead(config: dict, args, alive: list) -> str:
    """The lead a joining helper belongs to: `<lead>` when given, by its name or its stream, else the person's one live
    lead, else, with several, the person's answer to one question naming each lead and its folders."""
    person = person_of(config, args).lower()
    mine = [s for s in alive if s.kind == "lead" and (s.person.lower() == person or s.name.startswith(f"{person}-"))]
    wanted = (getattr(args, "lead", None) or "").lower()
    if wanted:
        for status in mine:
            if status.name in (wanted, f"{person}-{wanted}-{LEAD}"):
                return status.name
        raise ColonyError(f"no live lead of yours is {wanted!r}: yours are {', '.join(s.name for s in mine) or 'none'}")
    if not mine:
        raise ColonyError(f"no live lead of {person}'s: open a session in the repo and say hi first, which makes a lead")
    if len(mine) == 1:
        return mine[0].name
    choices = "\n".join(f"  {i}. {s.name}: {', '.join(s.folders) or 'the rest of the repo'}"
                        for i, s in enumerate(mine, 1))
    if not portable.is_terminal(sys.stdin):
        raise ColonyError(f"you have {len(mine)} live leads, so name one: `{NAME} join <lead>`\n{choices}")
    answer = input(f"Which lead does this computer help?\n{choices}\nNumber or name: ").strip().lower()
    for i, status in enumerate(mine, 1):
        if answer in (str(i), status.name, status.name.removeprefix(f"{person}-").removesuffix(f"-{LEAD}")):
            return status.name
    raise ColonyError(f"{answer!r} is none of those leads")


HELPER_NAME_HELD = 24 * 3600  # a helper's status comment keeps its name from any new helper this long after its edit


def free_helper(config: dict, alive: list, here: list[dict] | None = None, gone: list = (), held=()) -> str:
    """The next builder name no session uses, whichever lead, person or computer it serves: builder-1 up. A name is
    taken by a helper's status comment anywhere edited within HELPER_NAME_HELD, live or gone (`gone`, the statuses
    presence.everyone counts as gone), since a helper whose wait stopped, or whose computer slept, still runs under
    its name though its status went stale, and two people's leads each ran a builder-4 on two computers so. It
    is taken too by a Colony session running on this computer on any account (running_sessions, or
    `here` when the caller has it), a session Colony opened here within the time a status takes to count as alive
    (capacity.remember_opened), whose wait and status may not have started yet, and a wait on this computer that
    polled within that time. Two leads on one computer once each opened a builder-2, and since one wait per name runs
    on a computer, one of them lost every line its lead sent. `held` names the builders other leads' open cards
    reserve (cards.reserved_now), which are taken too: two leads' cards each once named a builder-8. And it is taken
    by a helper any live host's status lists as running on its computer, though that helper's own status isn't in
    view: a live builder-2 on another computer is never named again here. And by an open request this computer posted
    to a host that has not settled yet (hosting.pending_path), whose helper has neither a status nor a host's listing
    yet: a lead once opened builder-4 here while its open request for builder-4 waited on Zerzar."""
    from colony import capacity, hosting, presence, wait

    project, now = config["project"]["name"], time.time()
    used = {s.name.lower() for s in alive if s.kind == "helper"} | {name.lower() for name in held}
    used |= {str(name).lower() for s in alive if s.kind == "host" for name in (s.host or {}).get("helpers") or ()}
    used |= {s.name.lower() for s in gone if s.kind == "helper" and now - float(s.at or 0) < HELPER_NAME_HELD}
    try:
        listed = running_sessions(config) if here is None else here
    except (ColonyError, OSError, ValueError, KeyError):
        listed = []
    used |= {str(agent.get("name", "")).removeprefix(f"{project}-").lower() for agent in listed}
    opened = capacity.read(project, "opened")
    used |= {name.lower() for name, entry in opened.items() if isinstance(entry, dict)
             and isinstance(entry.get("at"), (int, float)) and now - entry["at"] < presence.STATUS_STALE}
    pending = wait.read_json(hosting.pending_path(config), {})
    used |= {str(data.get("name", "")).lower() for data in (pending.values() if isinstance(pending, dict) else ())
             if isinstance(data, dict)}
    n = 1
    while True:
        name = f"builder-{n}"
        state = wait.read_json(wait.state_path(project, name), {})
        polled = state.get("polled_at") if isinstance(state, dict) else None
        busy = isinstance(polled, (int, float)) and now - polled < presence.STATUS_STALE
        if name not in used and not busy:
            return name
        n += 1


def claim_name(config: dict, args, name: str) -> None:
    """Post the helper's status comment under `name` at once, before its session or its wait starts, so a join or an
    open on any computer counts the name taken (free_helper), and its wait edits this same comment later. Without it,
    a second computer's join in the minute before the first wait started took the same name, and lines meant for one
    lead's helper reached another lead's."""
    from colony import presence, wait

    state: dict = {}
    try:
        status = presence.mine(config, args, name, "helper", args.lead_name)
        status.account = getattr(args, "account", None) or status.account
        presence.keep(config, status, state)
        wait.write_json(wait.state_path(config["project"]["name"], f"{name}-status"), state)
    except (ColonyError, OSError, ValueError, KeyError) as e:
        print(f"{NAME}: the status comment waits for the first `{NAME} wait`: {e}", file=sys.stderr)


def holder(config: dict, name: str, lead: str):
    """The live helper status holding `name` on another computer or for another lead, else None: one name is one
    session across every computer, since each wait reads the lines sent to its name. A live host on another computer
    that lists `name` among its running helpers holds it too, as a helper status on that computer with no lead known,
    though the helper's own status isn't in view: Zerzar's builder-4 once ran so while a lead opened builder-4 here."""
    from colony import presence

    alive, _, _ = presence.everyone(config)
    here = presence.computer()
    found = next((s for s in alive if s.kind == "helper" and s.name.lower() == name.lower()
                  and (s.computer not in (here, "") or (lead and s.lead and s.lead != lead))), None)
    if found is not None:
        return found
    return next((presence.Status(name, "helper", s.person, computer=s.computer, at=s.at) for s in alive
                 if s.kind == "host" and s.computer not in (here, "")
                 and name.lower() in {str(listed).lower() for listed in (s.host or {}).get("helpers") or ()}), None)


def away(config: dict, name: str) -> bool:
    """Whether the helper `name` on this computer comes back after being away long enough that every computer counted
    it gone: its status comment, edited while its wait runs, is stale. Only then could another session have taken
    its name (free_helper), so only then is it worth reading every status to see (holder). A helper with no status
    yet is new, and `colony open` and `colony join` already gave it a free name."""
    from colony import presence, wait

    state = wait.read_json(wait.state_path(config["project"]["name"], f"{name}-status"), {})
    at = state.get("status_at") if isinstance(state, dict) else None
    return isinstance(at, (int, float)) and time.time() - at >= presence.STATUS_STALE


def refuse_taken(config: dict, name: str, lead: str) -> None:
    """Refuse a helper's wait under `name` when another live session took the name while this one was away, such as
    across a restart of the computer (holder): one name is one session, so the session that comes back gives it up and
    keeps its own lead, never the other's lines. A helper that never went away (away) is not looked up, so a wait
    that only restarts reads no extra statuses."""
    if not away(config, name):
        return
    try:
        held = holder(config, name, lead)
    except (ColonyError, OSError, ValueError, KeyError):
        return  # the statuses can't be read: the wait's clash check (presence.clash_check) flags a twin later
    if held is not None:
        raise ColonyError(f"{name} is live on {held.computer or 'another computer'} for {held.lead or 'another lead'}, "
                          f"which took the name while this session was away, so this session is no longer {name}: "
                          f"commit and push what it has, then run `{NAME} join {lead or '<lead>'}` for a free name")


def tell_lead_joined(config: dict, lead: str, name: str) -> None:
    """Post `for <lead>: joined: <name> (from <name>)` on the coordination issue, so the lead's wait wakes on it. The
    helper has joined either way, so a post that fails says so on stderr alone."""
    from colony import transport, wait

    try:
        transport.send(config, lead, wait.compose(lead, f"joined: {name}", name))
    except (ColonyError, OSError, ValueError, KeyError) as e:
        print(f"{NAME} join: {lead} hears of {name} from its status comment instead: {e}", file=sys.stderr)


def join(config: dict, args) -> int:
    """`colony join [<lead>]`: lend this computer to one of the person's leads, as a helper under the next free
    builder name, after saying what this computer still lacks. Inside a Claude Code session ($CLAUDECODE), or with
    --in-session, the session that ran it becomes the helper on its own account, instead of a new session opening:
    it claims the name with its status comment at once, so the lead sees it and gives it a card."""
    from colony import presence, wait

    alive, gone, note = presence.everyone(config)
    if note:
        print(note, file=sys.stderr)
    args.lead_name = pick_lead(config, args, alive)
    from colony import cards

    name = free_helper(config, alive, gone=gone, held=cards.reserved_now(config, args.lead_name, alive))
    if (getattr(args, "in_session", False) or in_claude_code()) and args.dry_run:
        print(f"dry run: this session would become {name}, a helper of {args.lead_name}, on account "
              f"{current_account(config)}, and claim the name with its status comment")
        return 0
    if getattr(args, "in_session", False) or in_claude_code():
        claim_name(config, args, name)
        how = identity_note((SESSION_ENV, name), (wait.LEAD_ENV, args.lead_name), (PERSON_ENV, person_of(config, args)))
        tell_lead_joined(config, args.lead_name, name)
        account = current_account(config)
        print(f"This session is {name}, a helper of {args.lead_name}, on account {account}.")
        from colony import capacity  # a session can't change its account: say so on a live lead's own

        kept = capacity.kept_for_leads(config, person_of(config, args), alive)
        if account in kept:
            print(f"Warning: this session runs on account {account}, {' and '.join(kept[account])}'s own, and a "
                  f"session can't change its account, so it takes from the lead's room. To place a helper on another "
                  f"account, open one with `{NAME} open <name>` instead.")
        print(rename_line(name))
        print(f"Next: {how}; start `{NAME} wait` in the background now, which tells "
              f"{args.lead_name} you are here, load the colony-builder skill, and run `{NAME} playbook builder`. "
              "Never ask the person anything: your lead gives you cards.")
        from colony import boot  # the standing orders its lead passes its helpers

        if orders := boot.helper_brief(config, args.lead_name, fetch=True):
            print(orders)
        return 0
    from colony import capacity

    capacity.choose_helper_account(config, args)  # an account under its cap of busy helpers, unless --account
    missing = join_missing(config, args)
    for item in missing:
        print("missing:", item)
    if missing and not args.dry_run:
        return 1
    print(f"Joining {args.lead_name} as {name}.")
    if not args.dry_run:
        claim_name(config, args, name)
        wait.expect_status(config["project"]["name"], args.lead_name, name)
        tell_lead_joined(config, args.lead_name, name)
    from colony import boot

    orders = boot.helper_brief(config, args.lead_name, fetch=not args.dry_run)
    return launch(config, args, name, "builder", builder_prompt(name, config, orders))


def listed_words(listed: str) -> tuple[list[str], list[str]]:
    """A card's `Folders:` or `Files:` line read as (paths, prose): the paths it lists, and the words beside them
    that are no path, which take once read as folders `the/` and `and/` and refused (#276). Each word loses the
    brackets, quotes and stops around it, as in `(asked of sam-lead).`. A word with a `/` or a `.` in it is a path,
    inside brackets too, so no path a card names escapes take's check. A bare word, such as `and` or `Makefile`, is a
    path only when it names a file or folder at the repo's top, or when the line holds nothing but bare words, as in
    `Folders: docs tests`; otherwise it is prose, and `colony card new` warns about it. After builder-2's first cut
    (8f974b2)."""
    words = []
    for part in re.split(r"[,\s]+", listed.replace("`", " ")):
        word = part.strip("'\"[]{};()")
        word = word if word.endswith("/") else word.rstrip(".,:;")
        if word.strip(" ./"):
            words.append(word)
    shaped = [word for word in words if "/" in word or "." in word.strip(".")]
    if not shaped or len(shaped) == len(words):
        return words, []
    try:
        top = repo_root()
    except ColonyError:
        top = Path.cwd()
    paths = [word for word in words if word in shaped or (top / word).exists()]
    return paths, [word for word in words if word not in paths]


def path_words(listed: str) -> list[str]:
    """The paths a card's `Folders:` or `Files:` line lists, without the prose beside them (listed_words)."""
    return listed_words(listed)[0]


def card_folders(text: str) -> list[str]:
    """The folders a card's body names on its `Folders:` line, such as `Folders: apps/web/, tools/` (path_words)."""
    from colony import presence

    for line in text.splitlines():
        found = re.match(r"^\W*folders?\W*:\s*(.+)$", line.strip(), re.I)
        if found:
            return [presence.folder(part) for part in path_words(found[1])]
    return []


IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".svg")
IMAGE_LIMIT = 10_000_000  # bytes


def card_branch(card: int) -> str:
    """The card's own branch, which holds what the lead adds for it, such as a pasted image: card/<n>."""
    return f"card/{card}"


def save_files(config: dict, root: Path, branch: str, files: dict[str, bytes], message: str, slug: str) -> str:
    """Commit `files` (a repo path -> its bytes) on `branch` and push it, on top of origin/<branch>, or the base
    branch while there is none, and return the branch's commit. It works in a throwaway worktree, `slug` naming it,
    so the checkout at `root` is untouched; when the files are already there, it commits and pushes nothing. Images
    go on such a side branch, never into the base's history: a card's images (save_images), a batch's taste
    screenshots (batch.save_shots)."""
    from colony import folders

    def git(*parts: str, cwd: Path = root) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *parts], cwd=cwd, capture_output=True, text=True)

    git("fetch", "origin")
    start = f"origin/{branch}" if git("rev-parse", "--verify", "--quiet", f"origin/{branch}").returncode == 0 \
        else f"origin/{config['project']['base']}"
    folders.ready(config, root)
    folder = folders.worktree_path(config, slug)
    made = git("worktree", "add", "--detach", str(folder), start)
    if made.returncode:
        raise ColonyError(f"git worktree add failed: {made.stderr.strip()[:300]}")
    try:
        for target, data in files.items():
            (folder / target).parent.mkdir(parents=True, exist_ok=True)
            (folder / target).write_bytes(data)
        for step in (("add", "--", *files), ("commit", "-m", message), ("push", "origin", f"HEAD:refs/heads/{branch}")):
            if step[0] == "commit" and git("diff", "--cached", "--quiet", cwd=folder).returncode == 0:
                break  # the branch already holds them
            done = git(*step, cwd=folder)
            if done.returncode:
                raise ColonyError(f"git {step[0]} failed: {(done.stderr or done.stdout).strip()[:300]}")
        return git("rev-parse", "HEAD", cwd=folder).stdout.strip()
    finally:
        git("worktree", "remove", "--force", str(folder))


def image_targets(card: int, files: list[str]) -> dict[str, Path]:
    """Where save_images saves each image file for a card, .colony/images/<card>/<name>, mapped to the file, after
    checking every one: refuse a file that is no image or is too large, and two whose saved names would be the same,
    as the second would replace the first, on any system: their names are compared without case."""
    targets: dict[str, Path] = {}
    given: dict[str, str] = {}  # each target's name, without case, -> the file the caller gave for it
    for file in files:
        source = Path(file).expanduser()
        if not source.is_file():  # a path that names nothing from here, told apart from a file of another kind (#546)
            raise ColonyError(f"{file} is not a file, from {Path.cwd()}: give its path from there, or its full path")
        if source.suffix.lower() not in IMAGE_TYPES:
            raise ColonyError(f"{file} is not an image file ({', '.join(IMAGE_TYPES)})")
        if source.stat().st_size > IMAGE_LIMIT:
            raise ColonyError(f"{file} is over {IMAGE_LIMIT // 1_000_000} MB: save a smaller copy")
        target = (Path(DIR) / "images" / str(card) / re.sub(r"[^\w.-]", "-", source.name)).as_posix()
        if target.lower() in given:
            raise ColonyError(f"{given[target.lower()]} and {file} would both be saved as {target}: rename one")
        given[target.lower()], targets[target] = file, source
    return targets


def save_images(config: dict, card: int, files: list[str]) -> list[str]:
    """Save image files under .colony/images/<card>/ on the card's branch, card/<n>, in one commit, and push it
    (save_files), so anyone on any computer sees them; returns their paths there. Every file is checked first
    (image_targets), so a bad one saves none."""
    targets = image_targets(card, files)
    names = ", ".join(Path(target).name for target in targets)
    save_files(config, repo_root(), card_branch(card), {target: source.read_bytes() for target, source in
                                                         targets.items()}, f"card #{card}: add {names}", f"image-{card}")
    return list(targets)


def image(config: dict, args) -> int:
    """`colony image <n> <file>`: the lead saves an image the person pasted for card n under .colony/images/<n>/ on
    the card's branch, card/<n>, and pushes it, so a helper on any computer sees it (save_images), and comments on
    the card where the image is."""
    from colony import wait

    target = save_images(config, args.card, [args.file])[0]
    branch = card_branch(args.card)
    wait.gh("issue", "comment", str(args.card), "--repo", config["project"]["repo"], "--body",
            f"Image for this card: `{target}` on the branch `{branch}`. Start the card's branch from origin/{branch}.")
    print(f"Saved {target} on {branch}, and said so on #{args.card}.")
    return 0


def take(config: dict, args) -> int:
    """`colony take <n>`: a helper takes card n, which must sit in its lead's folders, and marks it In progress with
    itself as Helper. A lead with no folders holds the rest of the repo, so its card must avoid other live leads'. A
    card with a `Files:` line is checked by those files, so a broad `Folders:` line that names a parent of another
    lead's path doesn't refuse it; without one, a refusal names the narrower `Folders:` line that would pass
    (folders.narrower). A card whose `Waits for:` cards haven't landed is refused (cards.refuse_waiting), and so is
    one another live helper claimed first (cards.claim_holder). In a mode with the board off, such as solo, it takes
    the card without touching a board."""
    from colony import board, presence, wait

    me = os.environ.get(SESSION_ENV, "").lower()
    lead = os.environ.get(wait.LEAD_ENV, "").lower()
    if me == LEAD:
        raise ColonyError(f"take is for a helper, and this session is the lead: hand the card out with "
                          f"`{NAME} post {args.card} <helper> \"start: …\"`, and its helper runs `{NAME} take "
                          f"{args.card}`")
    if not me or not lead:
        raise ColonyError(f"take is for a helper, with {SESSION_ENV} and {wait.LEAD_ENV} set: start one with "
                          f"`{NAME} join <lead>`, or run `{NAME} take {args.card}` in the helper's own session")
    card = json.loads(wait.gh("issue", "view", str(args.card), "--repo", config["project"]["repo"], "--json",
                              "body,comments"))
    from colony import cards, folders as registry

    if not card_folders(card.get("body") or ""):
        raise ColonyError(registry.take_refusal(config, [], lead, args.card, card.get("body") or "", me))
    alive, _, note = presence.everyone(config)  # the lead's folders, and its loans and borrows, on any computer
    if note:
        print(note, file=sys.stderr)
    if why := registry.take_refusal(config, alive, lead, args.card, card.get("body") or "", me):
        raise ColonyError(why)
    from colony import hosting  # a card [placement] keeps off this computer's system goes to another helper

    if why := hosting.misplaced(config, alive, args.card, cards.planned_paths(card.get("body") or ""), me,
                                presence.computer(), lead):
        raise ColonyError(why)
    cards.refuse_waiting(config, args.card, card.get("body") or "")  # a card whose `Waits for:` cards haven't landed waits
    cards.refuse_unsized(config, args.card, card.get("body") or "")
    helpers = {status.name.lower() for status in alive if status.kind == "helper"}
    held = cards.claim_holder(config, args.card, lead, me, helpers, card.get("comments") or [])
    if held and held != me:
        raise ColonyError(f"#{args.card} is {held}'s: its claim, a start line or a `took:` line, came first, so don't "
                          f"build it; wait for your next card")
    from colony import journeys  # the map can change between the card's writing and its take

    journeys.refuse_unknown(config, card.get("body") or "", f"#{args.card}")
    if config.get("features", {}).get("board", True):
        mark = [("Status", "In progress"), ("Helper", me)]
        try:
            board.set_fields(config, args.card, mark)
            print(f"#{args.card} is yours, {me}: In progress.")
        except wait.RateLimited as e:  # its checks passed: only the rate limit holds the mark back (board.owe)
            board.owe(config, args.card, mark)
            print(f"#{args.card} is yours, {me}: In progress once your wait sends its board mark, as {e}.")
    else:  # a mode with the board off, such as solo, has no board to mark: the claim is the start line's ack
        print(f"#{args.card} is yours, {me}.")
    wait.session_acted(config, args.card)  # the start line for this card is taken: acknowledge it
    from colony import watch

    watch.note_take(config, args.card)  # its intent: working on the card
    from colony import improve

    improve.task_open(config, args.card, card.get("body") or "")  # the self-improving agent times the task from here
    if other := cards.elsewhere(config, card.get("body") or ""):  # a Colony fix's work lives in its own repo
        print(other_worktree(config, me, args.card, other))
        return 0
    start = f"origin/{config['project']['base']}"
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"origin/{card_branch(args.card)}"],
                      capture_output=True).returncode == 0:
        start = f"origin/{card_branch(args.card)}"
        print(f"Its images are on {start}, so your branch starts there, not from the base.")
    print("Make its worktree with:\n  " + worktree_command(config, me, args.card, start))
    return 0


def other_worktree(config: dict, me: str, card: int, repo: str) -> str:
    """Where a card whose `Repo:` line names another repo gets its worktree: in that repo's own clone on this
    computer (repos.clone_of), in the clone's worktrees folder, from its origin's default branch, so its own
    `colony tidy` and git see it; or, with no clone known here, the words that say to make it in that clone."""
    from colony import repos

    name = f"{config['project']['name']}-{me}-{card}"
    clone = repos.clone_of(repo, repo_root())
    if clone is None:
        return (f"Its work lives in {repo}, and no clone of it is known on this computer: make its worktree in your "
                f"own clone of {repo}, in that clone's worktrees folder, such as `git worktree add .worktrees/{name} "
                f"-b {me}/{card} origin/HEAD` run inside it, never in this repo's worktrees folder.")
    git = f"git -C {shlex.quote(clone.as_posix())}"
    start = _out(["git", "-C", str(clone), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"]) or "origin/HEAD"
    folder = repos.worktrees_of(clone) / name
    return (f"Its work lives in {repo}, so its worktree goes in that repo's clone, {clone.as_posix()}. Make it with:\n"
            f"  {git} fetch origin && {git} worktree add {shlex.quote(folder.as_posix())} -b {me}/{card} {start}")


def worktree_command(config: dict, me: str, card: int, start: str) -> str:
    """The command that makes a builder's worktree for a card, `<worktrees>/<project>-<me>-<n>` on the branch
    `<me>/<n>`, with forward slashes, which git takes on every system and Bash keeps as they are."""
    from colony import folders

    try:
        folders.ready(config)  # made, and kept out of `git status` when it sits inside the repo
    except (ColonyError, OSError):
        pass
    folder = Path(config["project"]["worktrees"]).expanduser() / f"{config['project']['name']}-{me}-{card}"
    return f"git fetch origin && git worktree add {shlex.quote(folder.as_posix())} -b {me}/{card} {start}"


def batch(config: dict, args) -> int:
    """Take a batch of cards through the loop to a pull request (batch.run_batch)."""
    from colony import batch as runner, configs

    configs.say(config)  # an old setting the load skipped or moved, once a day, never a stop
    return runner.run_batch(config, args)


def walked(config: dict, args) -> int:
    """Give a batch round waiting on it the person's walk of its screens (batch.walked)."""
    from colony import batch as runner

    return runner.walked(config, args)


def status(config: dict, args) -> int:
    """Print this computer's lead (lead_line), its running checks (checks.status_lines), then where a batch stands
    (batch.batch_status)."""
    from colony import batch as runner, checks, demo, live

    if line := demo.countdown(config):
        print(line)
    if line := live.summary(config, repo_root()):
        print(line)
    print(lead_line(config))
    for line in checks.status_lines(config, running_only=True):
        print(f"check {line}")
    return runner.batch_status(config, args)


def share_file(config: dict, args) -> int:
    """Share a file on the colony-shared branch (share.share)."""
    from colony import share

    return share.share(config, args)


def need(config: dict, args) -> int:
    """Ask another lead for something and track it (share.need)."""
    from colony import share

    return share.need(config, args)


def stop_sessions(config: dict, args) -> int:
    """Stop this project's Colony sessions on this computer (stop.stop)."""
    from colony import stop

    return stop.stop(config, args)


def handoff(config: dict, args) -> int:
    """Hand this person's open work to another person's lead (stop.handoff)."""
    from colony import stop

    return stop.handoff(config, args)


def live(config: dict, args) -> int:
    """Post which commit is live, for a deploy GitHub doesn't record (live.post)."""
    from colony import live as deploys

    return deploys.post(config, args)


def gate(config: dict, args) -> int:
    """Switch the fast check off or on for colony merge on this computer (merge.gate)."""
    from colony import merge as merger

    return merger.gate(config, args)


def wait(config: dict, args) -> int:
    """Wait for the lines addressed to this session (wait.run)."""
    from colony import wait as watcher

    return watcher.run(config, args)


def merge(config: dict, args) -> int:
    """Land a branch on the base after a passing fast check, or open its pull request (merge.run)."""
    from colony import merge as lander

    return lander.run(config, args)


def land(config: dict, args) -> int:
    """Land a green TINY or SMALL branch straight on a branch [safety] land_direct names (merge.land_direct)."""
    from colony import merge as lander

    return lander.land_direct(config, args)


def sync(config: dict, args) -> int:
    """Merge origin/<base> into a branch, rebuilding a conflict only in generated files (merge.sync)."""
    from colony import merge as lander

    return lander.sync(config, args)


def card(value: str) -> str:
    """Check that a --card value has the shape N=BRANCH, or BRANCH alone, `<builder>/<slug>`, for cardless work handed
    out as one start line, and return it unchanged."""
    number, sep, branch = value.partition("=")
    if not sep and "/" in value and not value.isdigit():
        return value
    if not number.isdigit() or not branch:
        raise argparse.ArgumentTypeError(f"{value!r} is not N=BRANCH, or a cardless BRANCH such as builder-2/typo")
    return value


def builder_name(value: str) -> str:
    """Check a builder's name: lowercase letters, digits, dots and dashes, and not the lead's."""
    if not SESSION_NAME.fullmatch(value) or value == LEAD:
        raise argparse.ArgumentTypeError(f"{value!r} is not a builder name, such as builder-2")
    return value


ACCOUNT_HELP = ("the account to open on, instead of the pick: [people.<person>] accounts with room, the soonest weekly "
                "reset first, then last_resort")
QUEUE_HELP = ("when the computer has no free slot, wait in the background for its next one, however long, while the lead "
              "lives; with --on, only that computer's")


def build_parser() -> argparse.ArgumentParser:
    """The command line: no command for setup or the lead, then the sessions (join, open, research, spec), the lines
    (wait, say, post), the gate (batch, status, merge), the cycle's, the board, check-docs, the guards', and tools."""
    from colony import board, boot, build, cycle, guards, presence, release, tidy, vault
    parser = argparse.ArgumentParser(prog=NAME, description=f"{DISPLAY}: run with no command to open your lead "
                                     f"(or to set up the repo, the first time).")
    parser.add_argument("--version", action="version", version=f"{DISPLAY} {__version__}")
    parser.add_argument("--person", help=f"whose accounts to use (needed when {CONFIG_NAME} names several people)")
    parser.add_argument("--account", metavar="NAME", help=ACCOUNT_HELP)
    parser.add_argument("--here", action="store_true", help="open in this terminal even when cmux is on PATH; for "
                        "`open`, on this computer, never a host, in cmux or the background")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and the env names, and run nothing")
    parser.set_defaults(run=lead)
    sub = parser.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser("join", help="lend this computer to one of your leads, as a helper under the next free name")
    p.add_argument("lead", nargs="?", help="the lead, by name or stream, such as engine; asked once when you have several")
    p.add_argument("--in-session", action="store_true",
                   help="make the session that runs this the helper, on its own account, instead of opening one")
    p.add_argument("--person", help="whose accounts to use")
    p.add_argument("--account", metavar="NAME", help=ACCOUNT_HELP)
    p.add_argument("--here", action="store_true", help="open in this terminal even when cmux is on PATH")
    p.add_argument("--dry-run", action="store_true", help="print the command and the env names, and run nothing")
    p.set_defaults(run=join)
    p = sub.add_parser("open", help="open a helper for the lead that runs it: in cmux, else in the background")
    p.add_argument("name", type=builder_name, help="the builder's name, such as builder-2, or a started task "
                                                   "group's lead name, which opens that group's lead")
    p.add_argument("--person", help="whose accounts to use")
    p.add_argument("--account", metavar="NAME", help=ACCOUNT_HELP)
    p.add_argument("--on", metavar="COMPUTER", help="open it on this live host, or on this computer by its name")
    p.add_argument("--queue", action="store_true", help=QUEUE_HELP)
    p.add_argument("--card", type=int, metavar="N",
                   help="the card it opens for: a small card's builder starts lean, its first prompt carrying the "
                        "card, its paths and their rule lines")
    p.add_argument("--fallback", action="store_true", help="where this repo builds with `colony build`, take the old route anyway, for work that must run on another computer; each use is recorded")
    p.add_argument("--dry-run", action="store_true", help="print the command and the env names, and run nothing")
    p.set_defaults(run=build.gated(open_builder, f"`{NAME} open` for a helper",
                                   lambda config, args: boot.plan_group_of(config, args.name) is None))
    p = sub.add_parser("helpers", help="the lead needs n helpers: ask open-or-paste with the last answer as the "
                                       "default, then --open them here or --paste join lines")
    p.add_argument("count", type=int, nargs="?", help="how many helpers")
    p.add_argument("--warm", type=int, nargs="?", const=-1, metavar="N",
                   help="keep N helpers open, idle and primed for this lead's session, and open the missing ones now; "
                        "with no N, [pool] warm's or the last --warm's count")
    answer = p.add_mutually_exclusive_group()
    answer.add_argument("--open", action="store_true", help="open them on this computer")
    answer.add_argument("--paste", action="store_true", help="print one `colony join <lead>` per helper to paste")
    p.add_argument("--person", help="whose accounts to use")
    p.add_argument("--account", metavar="NAME", help=ACCOUNT_HELP)
    p.add_argument("--on", metavar="COMPUTER", help="open every wave on this live host, or on this computer by its "
                                                    "name, never on another")
    p.add_argument("--queue", action="store_true", help=QUEUE_HELP)
    p.add_argument("--fallback", action="store_true", help="where this repo builds with `colony build`, take the old route anyway, for work that must run on another computer; each use is recorded")
    p.add_argument("--dry-run", action="store_true", help="print the commands and the env names, and run nothing")
    p.set_defaults(run=build.gated(helpers, f"`{NAME} helpers`"))
    p = sub.add_parser("view", help="open a cmux workspace for every running Colony session on this computer")
    p.add_argument("--dry-run", action="store_true", help="print the cmux commands, and run nothing")
    p.set_defaults(run=view)
    p = sub.add_parser("claim", help="this session becomes the lead <person>-<stream>-lead over folders no live lead "
                                     "holds")
    p.add_argument("stream", help="a short name for this lead's stream of work, such as engine; with --add or "
                                  "--release, the first path")
    p.add_argument("folders", nargs="*", metavar="path", help="the folders, with a trailing slash, and files it holds, "
                                                              "such as web/ or src/app.ts; none for the rest of the repo")
    p.add_argument("--add", action="store_true", help="the lead this session holds takes these paths too")
    p.add_argument("--release", action="store_true", help="the lead this session holds gives these paths back")
    p.add_argument("--person", help="whose session this is")
    p.set_defaults(run=claim)
    p = sub.add_parser(ORCHESTRATOR, help="this session becomes the orchestrator <person>-<area>-orchestrator, or "
                                          "<person>-orchestrator with no area, over no folders, for this session "
                                          "only; a stopped one resumes by its name")
    p.add_argument("area", nargs="?", help="the area of work it runs, such as engine or marketing; none for your plain "
                                           "orchestrator; with --rename, the orchestrator to rename, by area or name")
    p.add_argument("--rename", metavar="new", help="move a live or stopped orchestrator, this session's own when no "
                                                   "area is given, to a new area or name, and tell its group leads")
    p.add_argument("--retire", action="store_true", help="delete a stopped orchestrator, named by area or name: its "
                                                         "plan, handover, state files, registry entry and the loans "
                                                         "to it")
    p.add_argument("--person", help="whose session this is")
    p.add_argument("--dry-run", action="store_true", help="check the claim, or list what --retire deletes, and run "
                                                          "nothing")
    p.set_defaults(run=orchestrate)
    p = sub.add_parser("o", help=f"short for `{NAME} {ORCHESTRATOR}` with no area: open or resume your plain "
                                 "orchestrator <person>-orchestrator")
    p.add_argument("--person", help="whose session this is")
    p.add_argument("--dry-run", action="store_true", help="check the claim, and run nothing")
    p.set_defaults(run=orchestrate, area=None)
    p = sub.add_parser("image", help="the lead: save a pasted image for a card on its branch card/<n>, for every "
                                     "helper to see")
    p.add_argument("card", type=int, help="the card's issue number")
    p.add_argument("file", help="the image file")
    p.set_defaults(run=image)
    p = sub.add_parser("take", help="a helper: take a card inside its lead's folders, and mark it In progress")
    p.add_argument("card", type=int, help="the card's issue number")
    p.set_defaults(run=take)

    for command, run, field, text in (
            ("research", research, "question", "open a researcher on one question, answered with cited sources"),
            ("spec", spec, "feature", "open the spec agent on a FEATURE: requirements, design and tasks")):
        p = sub.add_parser(command, help=text)
        p.add_argument(field, help=f"the {field}, in quotes")
        p.add_argument("--person", help="whose accounts to use")
        p.add_argument("--account", metavar="NAME", help=ACCOUNT_HELP)
        p.add_argument("--here", action="store_true", help="open in this terminal even when cmux is on PATH")
        p.add_argument("--dry-run", action="store_true", help="print the command and the env names, and run nothing")
        p.set_defaults(run=run)

    p = sub.add_parser("wait", help=f"wait for the lines addressed to ${SESSION_ENV}, then print them")
    p.set_defaults(run=wait)
    from colony import wait as watcher  # wait's --waiting-on, and `say`, live in wait.py
    watcher.add_commands(sub, p)

    p = sub.add_parser("batch", help="take finished cards through review, checks and a walk to a pull request")
    p.add_argument("--name", required=True, help="the batch name")
    p.add_argument("--card", action="append", required=True, type=card, metavar="N=BRANCH",
                   help="a card's issue number and branch; repeat for each card")
    p.add_argument("--from", dest="from_branch", metavar="BRANCH", help="build on this branch instead of origin/<base>")
    p.add_argument("--keep-open", action="append", metavar="N",
                   help="a card the merge must not close, such as one whose done-when only a run after the merge can "
                        "show: the pull request names it as Refs #N, not Closes #N; repeat for each card")
    p.add_argument("--person", help="whose accounts the agents use")
    p.add_argument("--account", metavar="NAME", help="the account the agents run on, instead of the pick "
                                                     "([people.<person>] accounts by room, the most weekly room an hour first)")
    p.add_argument("--review", action="store_true",
                   help="add a fresh reviewer to a gate whose [gate] review is false, as in hack mode")
    p.add_argument("--fast", action="store_true",
                   help="run the fast check once, for the areas the cards touch, with no reviewer, walk or fixers, "
                        "and open the PR when it passes")
    p.add_argument("--full", action="store_true",
                   help="run the full suite every round, [project] checks for every area, whatever [checks] scope says")
    p.add_argument("--tiny", action="store_true",
                   help="one TINY card, size S with a TINY diff: the fast check and one cheap reviewer, no walk or "
                        "fixers, to its own PR; any other card takes the ordinary batch")
    p.add_argument("--resume", action="store_true",
                   help="go on with the stopped batch of this name in its own worktree: keep its rounds, merge what "
                        "the cards' branches gained since, and run the next round on that and on what failed")
    place = p.add_mutually_exclusive_group()
    place.add_argument("--on", metavar="COMPUTER",
                       help="run each round's checks on this live host; by default they run on the live host with "
                            "the most room, this computer included")
    place.add_argument("--here", action="store_true",
                       help="run each round's checks on this computer, on a host only when no test slot is free here")
    p.add_argument("--dry-run", action="store_true", help="print the plan and run nothing")
    p.set_defaults(run=batch)

    p = sub.add_parser("walked", help="give a batch round waiting on it the person's walk of its changed screens, which "
                                      "stands in for the walker's ([gate] walk_after_minutes); a pass or a fail also "
                                      "takes the batch's screens off the later list, even after the batch ended")
    p.add_argument("name", help="the batch name")
    p.add_argument("result", choices=("pass", "fail", "walker"),
                   help="whether the screens worked, or `walker` to stop waiting for the person and send the walker now")
    p.add_argument("what", nargs="*", help="on a fail, what failed, in the person's words")
    p.set_defaults(run=walked)

    p = sub.add_parser("status", help="show the lead's name, account and heartbeat, then a batch's round, open "
                                      "problems, walk, running steps and minutes")
    p.add_argument("--name", help="the batch name")
    p.set_defaults(run=status)

    from colony import build  # the default path, one headless builder for a plan to one pull request: build.py
    build.register(sub)
    from colony import checks  # fast-check, check and ci live in checks.py
    checks.register(sub)

    p = sub.add_parser("merge", help="hack mode: merge a branch into the base after a passing fast check, "
                                     "else open its pull request")
    p.add_argument("branch", nargs="+", help="the branch to land, such as ana/login-form, or several, which land "
                                             "together with one check")
    p.add_argument("--dry-run", action="store_true", help="print the plan and run nothing")
    p.set_defaults(run=merge)
    p = sub.add_parser("land", help="a lead lands a green TINY or SMALL branch straight on a branch [safety] "
                                    "land_direct names, with no pull request")
    p.add_argument("branch", help="the branch to land, such as builder-3/212")
    p.add_argument("--into", default="", help="the branch to land it on, which land_direct must name; the base "
                                              "by default")
    p.add_argument("--dry-run", action="store_true", help="check the yes and the tier, print the plan, run nothing")
    p.set_defaults(run=land)
    p = sub.add_parser("share", help="put a file on the colony-shared branch, which no one merges, and post its link")
    p.add_argument("file", help="the file to share, such as docs/spec.md")
    p.add_argument("--to", default="", help="who it is for, such as @ben; @all by default")
    p.add_argument("--public", action="store_true", help="share it though the repo is public, so anyone can read it")
    p.set_defaults(run=share_file)
    p = sub.add_parser("need", help="a lead: ask another lead for something and track it, list the open ones, or "
                                    "close one")
    p.add_argument("to", nargs="?", help="the other lead, such as ben-main-lead, or @ben")
    p.add_argument("what", nargs="*", help="what you need, in one sentence")
    p.add_argument("--done", metavar="N<n>", help="close an open need, such as N3, and thank the other lead")
    p.set_defaults(run=need)
    p = sub.add_parser("stop", help="stop this project's Colony sessions on this computer, never this one, and tell "
                                    "the board")
    p.add_argument("names", nargs="*", metavar="name", help="the sessions to stop, such as staff; none for all of them")
    p.add_argument("--force", action="store_true", help="stop one whose folder holds uncommitted work too")
    p.add_argument("--on", metavar="COMPUTER", help="ask this host to stop the named sessions, or with this "
                                                     "computer's name stop them here alone; it names which one when "
                                                     "two live helpers share a name")
    p.set_defaults(run=stop_sessions)
    p = sub.add_parser("handoff", help="hack mode: hand this person's open work and claimed paths to another person's "
                                       "lead")
    p.add_argument("to", metavar="@login", help="the other person's login, such as @ben")
    p.set_defaults(run=handoff)
    p = sub.add_parser("live", help="whoever deploys by hand tells every lead which commit is live")
    p.add_argument("sha", help="the commit you deployed, such as 1a2b3c4")
    p.add_argument("--url", default="", help="where it is live, such as https://myapp.com")
    p.set_defaults(run=live)
    p = sub.add_parser("gate", help="hack mode: the person switches the fast check off or on for colony merge on this "
                                    "computer, and the board hears it")
    p.add_argument("state", choices=("off", "on", "status"), help="off (the person, at their own terminal), on, or "
                                                                  "status to see which")
    p.set_defaults(run=gate)

    p = sub.add_parser("sync", help="merge origin/<base> into a branch; a conflict only in generated files is rebuilt "
                                    "with regen, any other stops it")
    p.add_argument("branch", help="the branch to bring up to the base, such as lead/integration")
    p.set_defaults(run=sync)
    from colony import trying  # `colony try`: the latest work on this computer, from [try] start
    trying.add_command(sub)

    for module in (cycle, board, vault, guards, presence, tidy, release):
        module.add_commands(sub)
    from colony import profile  # standing orders: `colony profile` and `colony prefer`
    profile.register(sub)
    from colony import capacity
    capacity.register(sub)
    from colony import accounts  # the team workstream: `colony accounts`, `accounts scan` and `accounts add`
    accounts.register(sub)
    from colony import recover
    recover.register(sub)  # crash-report and resume
    from colony import boot, decisions  # the startup routine, modes, intake, and the person's decisions
    boot.register(sub)
    decisions.register(sub)
    from colony import watch  # the watch workstream: intent, report, watch, progress and watchdog
    watch.register(sub)
    from colony import folders  # the lead registry's leads, lend and borrow, and worktree
    folders.register(sub)
    from colony import host  # a second computer that keeps itself running and reports its room
    host.add_commands(sub)
    from colony import configs  # config layers and migrations: `colony config`
    configs.register(sub)
    from colony import journeys  # the project's journey map: `colony journeys check`
    journeys.register(sub)

    p = sub.add_parser("setup", help="set this repo up in a new claude session in this terminal, or --print the "
                                     "setup prompt for a session already open")
    p.add_argument("--print", action="store_true", help="print the setup prompt, and run nothing")
    p.add_argument("--dry-run", action="store_true", help="print the plan and run nothing")
    p.set_defaults(run=setup)

    p = sub.add_parser("fix-links", help="Windows: turn on git's core.symlinks and turn the links git wrote as text "
                                         "files back into links, in the repo and every worktree")
    p.add_argument("--dry-run", action="store_true", help="print the plan and run nothing")
    p.set_defaults(run=fix_links)

    p = sub.add_parser("skill-install", help=f"copy the {SETUP_SKILL} skill into a Claude settings folder, so a "
                                             "session in any repo can set Colony up")
    p.add_argument("--config-dir", metavar="DIR", help="the settings folder, $CLAUDE_CONFIG_DIR or ~/.claude by default")
    p.add_argument("--dry-run", action="store_true", help="print what it would write, and run nothing")
    p.set_defaults(run=skill_install)

    p = sub.add_parser("tools", help="list the MCPs and skills setup offers, or write the named ones "
                                     "(setup runs it)")
    p.add_argument("names", nargs="*", metavar="tool", help=f"the tools to write: {', '.join(TOOLS)}")
    p.add_argument("--dry-run", action="store_true", help="print what it would write, and run nothing")
    p.set_defaults(run=tools)

    p = sub.add_parser("playbook", help=f"print only your part of {DIR}/playbook.md: a role's sections, or named ones")
    p.add_argument("names", nargs="+", metavar="role-or-section",
                   help=f"{', '.join(PLAYBOOK_ROLES)}, or a section's name, such as tiers")
    p.set_defaults(run=playbook)

    from colony import messages  # the messages workstream: ack, redeliver, waits and nudge
    messages.register(sub)
    from colony import testers  # the test accounts and fixtures registry
    testers.register(sub)
    from colony import repos  # the remembered repos: `colony repos`
    repos.register(sub)
    from colony import improve  # the self-improving agent: `colony improve`
    improve.register(sub)
    from colony import preview  # a done screen card on the person's local stack: `colony preview-run`
    preview.register(sub)
    from colony import measure  # the time, cost and outcomes from the batch reports: `colony measure`
    measure.register(sub)
    mark_no_dry_run(parser)
    return parser


# The commands without a --dry-run of their own that still honour `colony --dry-run <command>`.
GLOBAL_DRY_RUN = ("claim",)


def mark_no_dry_run(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> None:
    """Mark each command that has no dry run, its words under `no_dry_run`, so main refuses `colony --dry-run
    <command>` for it instead of running it for real: the top's --dry-run is accepted before every command, and
    `colony --dry-run stop` stopped sessions."""
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, child in action.choices.items():
            words = (*path, name)
            if any(isinstance(one, argparse._SubParsersAction) for one in child._actions):
                mark_no_dry_run(child, words)
            elif " ".join(words) not in GLOBAL_DRY_RUN and \
                    not any("--dry-run" in one.option_strings for one in child._actions):
                child.set_defaults(no_dry_run=" ".join(words))


# The top's options a command repeats with the same meaning; any other name a command's own argument shares with the
# top, such as `command`, overwrites what the top parsed (tests/test_cli.py checks every parser for one).
REPEATED_OPTIONS = ("dry_run", "person", "account", "here")


class Options(argparse.Namespace):
    """The parsed command line. argparse copies each default of a command's own parser over the top's options, so a
    command's own --dry-run, not given, set back to False the `colony --dry-run <command>` given before it, and
    `colony --dry-run open` opened a real session; `colony --person ana join` lost ana the same way. Once the top or
    a command sets one of REPEATED_OPTIONS, a command's unset default leaves it as it is."""

    def __setattr__(self, key: str, value) -> None:
        if key in REPEATED_OPTIONS and not value and getattr(self, key, None):
            return
        super().__setattr__(key, value)


def main(argv=None) -> int:
    """Parse the command line and run one command: setup when the repo has no .colony/colony.toml, else the one asked."""
    portable.hide_child_windows()  # a Windows host's git and gh calls open no window
    if portable.needs_utf8():
        return portable.relaunch_in_utf8(sys.argv[1:] if argv is None else list(argv))
    from colony import repos  # the repo's pin decides the version, before parsing, and an old install says so
    words = sys.argv[1:] if argv is None else list(argv)
    if os.environ.get(BUILD_ENV) and any(words[:len(quiet)] == quiet for quiet in BUILD_QUIET):
        return 0
    if words[:1] not in (["session-hook"], ["hooks"]) and (note := repos.update_notice()):  # a hook keeps its budget
        print(note, file=sys.stderr)
    handed = repos.hand_off(words)
    if handed is not None:
        return handed
    if words[:1] == ["help"]:  # `colony help [command]` reads as `colony [command] --help`
        argv = [*words[1:2], "--help"]
    args = build_parser().parse_args(argv, namespace=Options())
    if args.dry_run and (command := getattr(args, "no_dry_run", "")):
        print(f"{NAME}: `{NAME} {command}` has no dry run, and would run for real: nothing ran", file=sys.stderr)
        return 2
    load_identity()
    lead_identity()
    if not getattr(args, "dry_run", False):
        first_run()
    config = None
    try:
        if args.command not in repos.ANYWHERE:  # outside a repo, run in a remembered one (repos.py)
            moved = repos.run_there(sys.argv[1:] if argv is None else list(argv))
            if moved is not None:
                return moved
        if args.command in (None, "join"):
            warn_links()
        if args.command is None and in_claude_code():
            return here(args)
        if args.command is None and not config_path().exists():
            return setup(args)
        if args.command in ("tools", "setup", "skill-install", "fix-links"):  # each runs before colony.toml exists
            return args.run(args)
        if args.command in ("profile", "prefer", "checks", "small", "trust", "repos", "gh-calls"):  # these work in any folder (profile.py, repos.py, wait.gh_calls_cmd)
            return args.run(args)
        config = load_config()
        repos.remember()
        from colony import wait
        wait.follow_moved_lead(config)  # a helper whose group moved posts to its new lead (`colony plan move`)
        feature = FEATURES.get(args.command)
        if feature and not config["features"][feature]:
            raise ColonyError(f"`{NAME} {args.command}` is off in {mode(config)} mode: set {feature} = true under "
                              f"[features] in {DIR}/{CONFIG_NAME} to turn it on")
        from colony import recover
        with recover.tracked(config, args):  # a long command, such as wait, leaves a mark if something kills it
            return args.run(config, args) or 0
    except ColonyError as e:
        print(f"{NAME}: {e}", file=sys.stderr)
        if config:  # kept for the self-improving agent, a Colony bug only when it counts (improve.suspected)
            from colony import improve
            improve.refused(config, args.command, str(e), sys.argv[1:] if argv is None else list(argv))
        return 2
