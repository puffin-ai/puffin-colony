"""Capacity: the team's accounts, this computer, and the things one run at a time may use.

Seven parts, each with its own section below:

- The account pool ([pool], [accounts.<name>]): the order accounts are used in, when a session switches away from
  one, which accounts stay free, and how many helpers one account runs at once. Any provider: an account whose
  `usage_command` prints its usage is judged the same way as a Claude Code settings folder (policy, judge, busy).
- Waves: `colony helpers <n> --open` opens a wave of helpers now and the rest in later waves, each helper on an
  account under its cap, within the room this computer and the live hosts have, each on the computer with the most
  room (open_helpers, open_later, hosting.choose).
- Usage limits: a session whose turn ended on its account's usage limit is noted (note_limited), and woken once that
  limit resets, by its own wait, its lead's wait, or `colony wake --follow` (wake_due).
- Services: each service the team relies on, such as an AI provider, a cloud CLI, the code host or a registry, has a
  check, a command with a pass condition, and the lead hears when one fails (services, run_service).
- The right account: the account a session really runs on, from the folder that holds its own transcript, and a line
  when that differs from the account it was opened for (session_account, account_line).
- This computer: its cores, memory, free disk and load, read with the standard library on macOS, Linux and Windows,
  and how many helpers, test runs and builds may run at once, fewer while it is busy (machine, limits). Past its load
  limit, `[machine] busy_load` a core, no new helper or batch check starts: each waits its turn in the load queue
  until the load drops (wait_for_room).
- Locks: named locks with slots for what can't be shared, such as one test database or one port (hold, `colony lock`).
- Sleep: a gap the computer slept through, after which the waits and helpers that stopped start again (slept,
  restart).
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from colony import cli, portable, wait

SLEEP = time.sleep  # what the waves and the follower sleep on; tests pass a fake
ACCOUNT_ENV = f"{cli.NAME.upper()}_ACCOUNT"  # the account Colony opened a session on, which its checks compare with
CHECK_EVERY = 60  # seconds between a wait's capacity checks
ROOM_MARGIN = 0.1  # share of the load limit the load must drop under it before a busy computer has room again
ROOM_AFTER = 5 * 60  # seconds the load must stay that far under the limit before the lead hears it has room again
FOLLOW_EVERY = 60  # seconds between `colony wake --follow` passes
SEEN_EVERY = 5 * 60  # seconds between the lead's notes of which helpers run here, which a restart compares with
LIMIT_GRACE = 60  # seconds after a reset before a limited session is woken, so the provider has reset too
UNKNOWN_RESET_RETRY = 30 * 60  # with no known reset time, a limited session is tried again this long after its limit
LIMITED_KEPT = 8 * 24 * 3600  # a limit noted longer ago than a week and a day is dropped: every window has reset
MOVE_RETRY = 10 * 60  # a limited session whose move to another account failed is tried again this long after
WAVE_PATIENCE = 60 * 60  # the later waves give up after this long with no room to open a helper
SERVICE_TIMEOUT = 20  # seconds a service check runs by default
SERVICE_EVERY = 30  # minutes between a service's checks by default
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")  # a lock's or a service's name
LIMIT_ERROR = re.compile(r"limit", re.I)  # a StopFailure error code that means a usage limit, such as rate_limit
IDLE = ("idle", "done", "stopped", "exited", "completed")  # a session state that takes a prompt
LIMIT_PROMPT = ("Your account {account}'s usage limit has reset. Start `colony wait` in the background again, and "
                "carry on from where you stopped.")
SLEPT_PROMPT = ("This computer slept or restarted, and your wait stopped. Start `colony wait` in the background again, "
                "and carry on from where you stopped.")
MOVED_PROMPT = ("Your account {old} has no room left {when}, so Colony moved this session to account {new}, "
                "with your conversation as it was. Start `colony wait` in the background again, and carry on from where "
                "you stopped.")
RELEASED_PROMPT = (" While no account had room, Colony gave your work back: a helper's card went to its lead, so take "
                   "no card until a start line gives you one, and a lead's claim was dropped, so claim its folders again "
                   "with `colony claim`.")
STOPPED_PROMPT = "Your `colony wait` had stopped. Start it in the background again, and carry on from where you stopped."


def state(project: str, name: str) -> Path:
    """One of this module's files for the project on this computer, ~/.colony/<project>/<name>.json."""
    return wait.state_path(project, name)


def read(project: str, name: str) -> dict:
    """One of this module's files as a dict, or {} when it is missing or unreadable."""
    held = wait.read_json(state(project, name), {})
    return held if isinstance(held, dict) else {}


# The account pool: [pool] and each account's own keys


ORDERS = ("pace", "reset", "listed")
POOL_KEYS = ("order", "out_at", "near_at", "near_hours", "reserve", "max_busy", "wave", "wave_seconds", "stale_minutes",
             "share_lead_accounts", "helper_rate", "scan_folders", "warm", "prefer_hosts", "answer_trust",
             "shared_hosts")
SCAN_FOLDERS = ("~/.claude", "~/.claude-*", "~/.claude_*")  # where `colony accounts scan` looks for settings folders


@dataclass(frozen=True)
class Policy:
    """The team's rules for its pool of accounts, from [pool]."""

    order: str = "pace"  # "pace": the most weekly room an hour until its reset first (weekly_pace); "reset": the
    # soonest weekly reset first; "listed": the person's order
    out_at: float = 95.0  # a window at or past this percent has no room: the session switches account
    near_at: float = 80.0  # the 5-hour window at or past this, with its reset more than near_hours off, is skipped
    near_hours: float = 1.0
    reserve: frozenset = frozenset()  # accounts kept free: used only when named with --account
    max_busy: int = 3  # helpers one account runs at once; [accounts.<name>] max_busy sets one account's own
    wave: int = 3  # helpers `colony helpers --open` opens at once
    wave_seconds: float = 60.0  # the pause between waves
    stale_minutes: float = 15.0  # a reading older than this never places a session: its account's room is unknown
    share_lead_accounts: bool = False  # True: a live lead's own account takes helpers as any other, with no room kept
    helper_rate: float = 10.0  # the 5-hour window's percent one busy helper uses an hour, until readings show it
    scan_folders: tuple = SCAN_FOLDERS
    warm: int = 0  # helpers a lead keeps open, idle and primed, so a card starts in seconds (warm_helpers)
    prefer_hosts: tuple = ()  # computers a new session opens on first, highest first, while one has room (hosting.choose)
    answer_trust: bool = True  # false: the repo says no to Colony answering Claude Code's trust question (trust.consent)
    shared_hosts: bool = False  # True: every host serves every person on the team, not only its own (hosting.shared)


def number(table: dict, key: str, default, low: float, high: float | None = None, whole: bool = False,
           where: str = "[pool]"):
    """A number from a config table, checked: a whole number when `whole`, from `low`, up to `high`."""
    value = table.get(key, default)
    if value is None:
        return None
    good = isinstance(value, (int, float)) and not isinstance(value, bool) and value >= low and \
        (high is None or value <= high) and (not whole or float(value).is_integer())
    if not good:
        span = f"from {low:g} to {high:g}" if high is not None else f"of at least {low:g}"
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} {key} is a {'whole ' if whole else ''}number {span}, not "
                              f"{value!r}")
    return int(value) if whole else float(value)


def policy(config: dict) -> Policy:
    """[pool] as a Policy, with each key checked; a config without it gets the defaults."""
    table = config.get("pool") or {}
    if not isinstance(table, dict):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] is a table")
    unknown = sorted(set(table) - set(POOL_KEYS))
    if unknown:
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] has no key {unknown[0]!r}: its keys are {', '.join(POOL_KEYS)}")
    order = table.get("order", "pace")
    if order not in ORDERS:
        raise cli.ColonyError(f'{cli.CONFIG_NAME}: [pool] order is "pace", "reset" or "listed", not {order!r}')
    reserve = table.get("reserve", [])
    if not isinstance(reserve, list) or not all(isinstance(name, str) for name in reserve):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] reserve is a list of account names")
    missing = [name for name in reserve if name not in config.get("accounts", {})]
    if missing:
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] reserve names {missing[0]!r}, which no [accounts.<name>] "
                              "table holds")
    share = table.get("share_lead_accounts", False)
    if not isinstance(share, bool):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] share_lead_accounts is true or false, not {share!r}")
    answer_trust = table.get("answer_trust", True)
    if not isinstance(answer_trust, bool):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] answer_trust is true or false, not {answer_trust!r}")
    shared_hosts = table.get("shared_hosts", False)
    if not isinstance(shared_hosts, bool):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] shared_hosts is true or false, not {shared_hosts!r}")
    scan =table.get("scan_folders", list(SCAN_FOLDERS))
    if not isinstance(scan, list) or not all(isinstance(item, str) and item.strip() for item in scan):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [pool] scan_folders is a list of folders, such as "
                              '["~/.claude", "~/.claude-*"]')
    prefer = table.get("prefer_hosts", [])
    if not isinstance(prefer, list) or not all(isinstance(item, str) and item.strip() for item in prefer):
        raise cli.ColonyError(f'{cli.CONFIG_NAME}: [pool] prefer_hosts is a list of computer names, such as ["Zerzar"]')
    from colony import profile  # a profile's pool.max_busy binds placement too, the stricter of the two

    busy = profile.stricter(config, "pool.max_busy", number(table, "max_busy", 3, 1, whole=True))
    return Policy(order, number(table, "out_at", 95, 1, 100), number(table, "near_at", 80, 1, 100),
                  number(table, "near_hours", 1, 0), frozenset(reserve), busy,
                  number(table, "wave", 3, 1, whole=True), number(table, "wave_seconds", 60, 0),
                  # a reading is fetched again once it is cli.USAGE_STALE old, so a shorter limit would never be met
                  stale_minutes=number(table, "stale_minutes", 15, cli.USAGE_STALE / 60),
                  share_lead_accounts=share, helper_rate=number(table, "helper_rate", 10, 0, 100),
                  scan_folders=tuple(scan), warm=number(table, "warm", 0, 0, whole=True),
                  prefer_hosts=tuple(item.strip() for item in prefer), answer_trust=answer_trust,
                  shared_hosts=shared_hosts)


def cap(config: dict, name: str, pool: Policy) -> int:
    """The most helpers one account runs at once: its own max_busy, else [pool] max_busy, and never more than a
    profile's pool.max_busy."""
    from colony import profile

    own = number(config["accounts"][name], "max_busy", pool.max_busy, 1, whole=True, where=f"[accounts.{name}]")
    return profile.stricter(config, "pool.max_busy", own)


SUBSCRIPTION, API, UNKNOWN = "subscription", "API", "unknown"  # an account's billing kinds


def billing(config: dict, name: str) -> str:
    """How an account is billed, from its Claude Code state file: SUBSCRIPTION when its sign-in is a plan's seat, whose
    oauthAccount billingType names a subscription; API when it pays API prices, by any other billingType, as an SDK
    sign-in to a Console organization has, or by an API key with no sign-in; else UNKNOWN, as for another provider or
    a folder with no state file."""
    account = config["accounts"][name]
    if account.get("provider", "claude") != "claude":
        return UNKNOWN
    state = cli._state(account["config_dir"])
    login = state.get("oauthAccount")
    kind = str(login.get("billingType") or "") if isinstance(login, dict) else ""
    if kind:
        return SUBSCRIPTION if "subscription" in kind.lower() else API
    return API if not login and state.get("primaryApiKey") else UNKNOWN


def billing_refusal(config: dict, name: str) -> str:
    """Why no helper is placed on an account billed at API prices, or "" when it may take one: it is not API-billed,
    or the person said yes for it with `[accounts.<name>] api_billing = true`."""
    if config["accounts"][name].get("api_billing") is True or billing(config, name) != API:
        return ""
    return (f"account {name} is billed at API prices, not a subscription seat, so no helper opens on it until the "
            f"person says yes with [accounts.{name}] api_billing = true")


def billing_text(config: dict, name: str) -> str:
    """An account's billing kind for `colony capacity` and `colony accounts`, such as `billing: subscription`."""
    kind = billing(config, name)
    if kind != API:
        return f"billing: {kind}"
    allowed = config["accounts"][name].get("api_billing") is True
    return f"billing: API, {'allowed by api_billing' if allowed else 'refused for helpers'}"


_readings: dict[str, tuple[float, dict]] = {}  # each usage_command's last output in this process, and when
HELD_ONLY = False  # True in a process that must fetch no usage, the dashboard's: a usage_command never runs


def command_reading(command: str, folder: str, now: float | None = None) -> dict:
    """What an account's usage_command printed: Claude Code's shape, `{"five_hour": {"utilization": 40, "resets_at":
    "<ISO time>"}, "seven_day": {...}}`, run at most once per cli.USAGE_STALE seconds. It runs with the account's folder
    as $COLONY_ACCOUNT_DIR, so one command serves several accounts. A failure, or output in another shape, is no
    reading. With HELD_ONLY, as in the dashboard, it runs nothing and gives the reading it holds."""
    now = time.time() if now is None else now
    held = _readings.get(f"{command}\n{folder}")
    if held and now - held[0] < cli.USAGE_STALE or HELD_ONLY:
        return held[1] if held else {}
    args, use_shell, env = portable.shell(command, {**os.environ, f"{ACCOUNT_ENV}_DIR": folder})
    try:
        run = subprocess.run(args, shell=use_shell, env=env, capture_output=True, text=True, timeout=SERVICE_TIMEOUT)
        data = json.loads(run.stdout) if run.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    _readings[f"{command}\n{folder}"] = (now, data)
    return data


def windows(config: dict, name: str, now: datetime | None = None) -> dict[str, tuple[float, datetime | None]]:
    """An account's usage per window, as cli.usage gives it: from its usage_command when it has one, which any
    provider can have, else from its Claude Code settings folder."""
    account = config["accounts"][name]
    if account.get("usage_command"):
        return cli.read_windows(command_reading(account["usage_command"], account["config_dir"]),
                                now or datetime.now(timezone.utc))
    return cli.usage(account["config_dir"], now)


def reading_age(config: dict, name: str, now: float | None = None) -> float | None:
    """Seconds since an account's usage was read, or None when it has no reading: for a usage_command, since Colony
    last ran it; for a Claude Code folder, since Claude Code fetched it (cli.reading_age), else, for a reading saved
    with no time, since its state file last changed."""
    now = time.time() if now is None else now
    account = config["accounts"][name]
    if account.get("usage_command"):
        held = _readings.get(f"{account['usage_command']}\n{account['config_dir']}")
        return now - held[0] if held and held[1] else None
    age = cli.reading_age(account["config_dir"], now)
    if age is not None or not cli.usage(account["config_dir"]):
        return age
    try:
        return now - cli.usage_file(account["config_dir"]).stat().st_mtime
    except OSError:
        return None


def stale(config: dict, name: str, pool: Policy | None = None, now: float | None = None) -> float | None:
    """How old an account's reading is when it is past [pool] stale_minutes, too old to place a session by, else
    None."""
    age = reading_age(config, name, now)
    return age if age is not None and age > (pool or policy(config)).stale_minutes * 60 else None


def weekly_pace(left: float, reset: datetime | None, now: datetime) -> float:
    """The weekly room an account has to use each hour so none of it goes to waste at the reset: the percent left over
    the hours until the weekly window resets, at least one hour; a week with no reset yet has all 7 days ahead. A
    soft aim for ranking accounts, never a limit."""
    hours = (reset - now).total_seconds() / 3600 if reset else WEEK_HOURS
    return left / max(1.0, hours)


WEEK_HOURS = 7 * 24.0


def judge(config: dict, name: str, now: datetime, pool: Policy | None = None) -> tuple[int, tuple, str]:
    """One account's standing for the pick, as (tier, rank, why): tier 0 has room, 1 has no reading, or one older than
    [pool] stale_minutes, which never places a session, 2 is out of room or near it with a reset far off, 3 has no
    folder on this computer. Within tier 0, [pool] order "pace", the default, ranks the most weekly room an hour until
    the reset first (weekly_pace), "use it or lose it", counting paces within 0.1% an hour as a tie, then the most
    5-hour room; "reset" ranks the soonest weekly reset first, counting resets in the same hour as a tie, then the
    most 5-hour room; "listed" leaves the person's order alone. A reading's age counts from now on the clock, whatever
    `now` the windows are judged at."""
    pool = pool or policy(config)
    far = datetime.max.replace(tzinfo=timezone.utc)
    if not Path(config["accounts"][name]["config_dir"]).expanduser().is_dir():
        return 3, (), f"{name}: its folder is not on this computer"
    found = windows(config, name, now)
    if not found:
        return 1, (), f"{name}: no saved reading, so its room is unknown and it takes no helper"
    if (old := stale(config, name, pool)) is not None:
        return 1, (), (f"{name}: its last reading is {cli.ago(old)} old, past [pool] stale_minutes "
                       f"({pool.stale_minutes:g}), so its room is unknown, its old numbers are not used, and it takes "
                       "no helper")
    five_used, five_reset = found.get("five_hour", (0.0, None))
    week_used, week_reset = found.get("seven_day", (0.0, None))
    five = f"5h {five_used:g}% used, resets in {cli.in_hours(five_reset, now)}"
    if five_used >= pool.out_at:
        return 2, (), f"{name}: out of 5-hour room ({five})"
    if five_used >= pool.near_at and five_reset and (five_reset - now).total_seconds() > pool.near_hours * 3600:
        return 2, (), f"{name}: near its 5-hour limit with the reset far off ({five})"
    if week_used >= pool.out_at:
        return 2, (), (f"{name}: no weekly room left (weekly {week_used:g}% used, resets in "
                       f"{cli.in_hours(week_reset, now)})")
    left = 100 - week_used
    if pool.order == "pace":
        pace = weekly_pace(left, week_reset, now)
        return 0, (-round(pace, 1), five_used), (f"{name}: weekly resets in {cli.in_hours(week_reset, now)}, {left:g}% "
                                                 f"left, {pace:.1f}% an hour to use until then; {five}")
    why = f"{name}: weekly resets in {cli.in_hours(week_reset, now)}, {left:g}% left; {five}"
    hour = int((week_reset or far).timestamp() // 3600)  # resets within the same hour tie
    return 0, ((hour, five_used) if pool.order == "reset" else ()), why


def reset_time(config: dict, name: str, now: datetime | None = None) -> float | None:
    """When an account out of room gets it back: the latest reset of its windows at or past [pool] out_at, as Unix
    time, or None when no window is out or none says when it resets."""
    pool = policy(config)
    resets = [reset.timestamp() for used, reset in windows(config, name, now).values()
              if used >= pool.out_at and reset is not None]
    return max(resets) if resets else None


# The right account


def folder_key(path: str) -> str:
    """A settings folder as one comparable string: `~` expanded, links followed, no trailing slash, and on macOS and
    Windows, whose disks ignore case, in one case."""
    found = Path(os.path.expanduser(path))
    try:
        found = found.resolve()
    except OSError:
        pass
    text = str(found).rstrip("/\\") or str(found)
    return text.casefold() if portable.WINDOWS or sys.platform == "darwin" else text


def accounts_in(config: dict, folder: str) -> list[str]:
    """The accounts whose settings folder is `folder`, in the file's order."""
    key = folder_key(folder)
    return [name for name, account in config.get("accounts", {}).items() if folder_key(account["config_dir"]) == key]


def session_folder(config: dict) -> str:
    """The settings folder this Claude Code session really runs in. Its transcript, <folder>/projects/*/<session
    id>.jsonl, lives in that folder whatever the environment says, so the account folder that holds it wins; else
    $CLAUDE_CONFIG_DIR, else the default folder, ~/.claude."""
    session = os.environ.get(cli.CLAUDE_SESSION_ENV, "")
    if cli.CLAUDE_SESSION_ID.fullmatch(session):
        for folder in dict.fromkeys(a["config_dir"] for a in config.get("accounts", {}).values()):
            projects = Path(folder).expanduser() / "projects"
            if projects.is_dir() and next(projects.glob(f"*/{session}.jsonl"), None) is not None:
                return folder
    return os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")


def session_account(config: dict) -> str:
    """The account this session runs on (session_folder). When several accounts share that folder, the one Colony
    opened it on ($COLONY_ACCOUNT) wins, then the one of this session's person, then the first. A folder no account
    names gives its own name, and the default folder "default"."""
    folder = session_folder(config)
    found = accounts_in(config, folder)
    intended = os.environ.get(ACCOUNT_ENV, "")
    if intended in found:
        return intended
    person = os.environ.get(cli.PERSON_ENV, "").lower()
    mine = [name for name in found if str(config["accounts"][name].get("person", "")).lower() == person]
    if mine or found:
        return (mine or found)[0]
    return Path(folder).name if os.environ.get("CLAUDE_CONFIG_DIR") else "default"


def account_line(config: dict, me: str) -> str:
    """A line for the lead when this session runs on another account than the one Colony opened it on, or on an
    account [pool] reserve keeps free that nobody named for it; else ""."""
    actual, intended = session_account(config), os.environ.get(ACCOUNT_ENV, "")
    if intended and intended in config.get("accounts", {}) and actual != intended:
        return (f"urgent: {me} runs on account {actual}, but was opened on {intended}: stop it and open it again on "
                f"{intended}")
    try:
        reserve = policy(config).reserve
    except cli.ColonyError:
        reserve = frozenset()
    if actual in reserve and actual != intended:
        return (f"urgent: {me} runs on account {actual}, which [pool] reserve keeps free: stop it and open it again "
                "on another account")
    return ""


@contextmanager
def opening_lock(config: dict):
    """This computer's lock on opened.json: launch holds it from a helper's count of this computer's helpers
    (full_here) to its note there (note_opened), so two opens at once never both take the last slot, and every write of
    the file holds it, so no write drops another's entry."""
    path = state(config["project"]["name"], "opened").with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle, portable.lock(handle):
        yield


def note_opened(config: dict, session: str, role: str, account: str, person: str, lead: str) -> None:
    """remember_opened's write, for a caller that holds opening_lock."""
    project = config["project"]["name"]
    opened = read(project, "opened")
    opened[session] = {"role": role, "account": account, "person": person, "lead": lead, "at": time.time()}
    wait.write_json(state(project, "opened"), opened)


def remember_opened(config: dict, session: str, role: str, account: str, person: str, lead: str) -> None:
    """Note a session Colony opened, by its name: its role, account, person and lead, so a restart after a limit or a
    sleep opens it the same way (restart)."""
    with opening_lock(config):
        note_opened(config, session, role, account, person, lead)


# Waves: helpers on accounts under their caps, within this computer's room


def short(config: dict, agent: dict) -> str:
    """A running session's Colony name, its title without `<project>-`, in lower case, such as builder-2."""
    return str(agent.get("name", "")).removeprefix(f"{config['project']['name']}-").lower()


def is_lead(name: str) -> bool:
    """Whether a session's name is a lead's: `lead`, or a named lead such as ana-engine-lead."""
    return cli.lead_named(name)


def busy(config: dict, alive: list | None = None, here: list[dict] | None = None) -> dict[str, set[str]]:
    """Each account's live helpers, by name: the helpers whose status comment names the account, on any computer, and
    this computer's other running Colony sessions that aren't leads, by the folder each runs in."""
    counts: dict[str, set[str]] = {name: set() for name in config["accounts"]}
    statuses = [status for status in alive or [] if status.kind == "helper"]
    for status in statuses:
        if status.account in counts:
            counts[status.account].add(status.name)
    seen = {status.name for status in statuses}
    for agent in cli.running_sessions(config) if here is None else here:
        name = short(config, agent)
        names = accounts_in(config, agent.get("config_dir", ""))
        if name and not is_lead(name) and name not in seen and names:
            counts[names[0]].add(name)
    return counts


def full_accounts(config: dict, counts: dict[str, set[str]], pool: Policy) -> set[str]:
    """The accounts at their cap of busy helpers."""
    return {name for name in config["accounts"] if len(counts.get(name, ())) >= cap(config, name, pool)}


AT_CAP = "every account is at its cap of busy helpers"
NO_FIT = "no account has room for one more helper before its window resets"
NO_READING = "no account under its cap has a fresh usage reading, so none has known room for a helper"
SHARED = "it shares the own account of"  # a why's start when a helper or agent shares a live lead's account


def lead_accounts(config: dict, alive: list | None = None) -> dict[str, list[str]]:
    """The accounts a live lead or orchestrator runs on, each with the leads on it: this session's own account when it
    leads, and each live lead's, from its status comment on any computer or its heartbeat on this one. With no
    `alive` given, this computer's heartbeats alone (presence.local)."""
    from colony import presence

    accounts = config.get("accounts", {})
    found: dict[str, list[str]] = {}

    def add(account: str, lead: str) -> None:
        if account in accounts and lead not in found.setdefault(account, []):
            found[account].append(lead)

    me = os.environ.get(cli.SESSION_ENV, "")
    if is_lead(me):
        add(session_account(config), wait.state_name(me))
    if alive is None:
        try:
            alive = presence.local(config)
        except (cli.ColonyError, OSError, ValueError, KeyError):
            alive = []
    for status in alive:
        if status.kind == "lead" and status.account:
            add(status.account, status.name)
    return found


def kept_for_leads(config: dict, person: str, alive: list | None = None) -> dict[str, list[str]]:
    """The live leads' own accounts where a new session keeps the lead room, by the rule place() follows: none with
    [pool] share_lead_accounts, none when the person has one account, else each live lead's (lead_accounts)."""
    order, last = cli.person_accounts(config, person)
    if policy(config).share_lead_accounts or len(dict.fromkeys(order + last)) <= 1:
        return {}
    return lead_accounts(config, alive)


def agent_account(config: dict, args) -> tuple[str, str, str]:
    """The account a headless agent Colony runs for its own work, such as a batch's reviewer, fixer or walker, runs
    on, as (name, config_dir, why): --account when given, else the person's best account with room, a live lead's
    own in its place in the ranking where the lead keeps its room (pick_keeping_lead_room, from this computer's
    heartbeats and this session's own). An agent counts toward no helper's cap. When no account has room, the first
    account no lead runs on, else the plain pick (cli.pick)."""
    if getattr(args, "account", None):
        return cli.choose_account_why(config, args)
    person = cli.person_of(config, args)
    kept = kept_for_leads(config, person)
    found = pick_keeping_lead_room(config, person, kept=kept)
    if found:
        return found
    order, last = cli.person_accounts(config, person)
    rest = [name for name in dict.fromkeys(order + last) if name not in policy(config).reserve and name not in kept]
    if rest:
        return (rest[0], config["accounts"][rest[0]]["config_dir"],
                f"every account is out of room, so {rest[0]}, the first no live lead runs on")
    return cli.pick(config, person)


def pick_keeping_lead_room(config: dict, person: str, skip=(), kept: dict[str, list[str]] | None = None
                           ) -> tuple[str, str, str] | None:
    """The person's best account with room for a headless agent, as (name, config_dir, why), or None: the ranking
    cli.pick_with_room keeps for every account, the most weekly room an hour first, with a live lead's own account
    (`kept`, kept_for_leads by default) in its place there, taken only while the lead and the agent last until each
    window resets with the lead's share of it kept (forecast.fits with lead)."""
    from colony import forecast

    kept = kept_for_leads(config, person) if kept is None else kept
    skip, pool = set(skip), policy(config)
    while (found := cli.pick_with_room(config, person, skip=skip)) is not None:
        name, folder, why = found
        if name not in kept:
            return found
        if forecast.fits(config, name, 1, pool, lead=True)[0]:
            return name, folder, f"{SHARED} {' and '.join(kept[name])}; {why}"
        skip.add(name)
    return None


def lead_cap(config: dict, name: str, pool: Policy) -> int:
    """The most helpers a lead's own account takes when they share it: one fewer than its cap, at least one, so the
    lead keeps room."""
    return max(1, cap(config, name, pool) - 1)


def shared_warning(config: dict, name: str, leads: list[str], pool: Policy) -> str:
    """The one plain line a person and a lead read when helpers open on a lead's own account."""
    from colony import forecast

    return (f"Warning: account {name} is {' and '.join(leads)}'s own, so helpers share it with the lead: at most "
            f"{lead_cap(config, name, pool)} at once, one fewer than its cap, and only while the lead keeps "
            f"{forecast.LEAD_ROOM:g}% of each window until it resets. Put this one in [pool] reserve to keep helpers "
            "off it.")


def cap_refusal(config: dict, name: str, counts: dict[str, set[str]]) -> str:
    """Why an account named with --account takes no more helpers, or "": it runs its cap of busy helpers, which holds
    with a usage reading or without one."""
    here, most = len(counts.get(name, ())), cap(config, name, policy(config))
    return (f"{name} runs {here} helpers, its cap of {most} ([accounts.{name}] max_busy, else [pool] max_busy)"
            if here >= most else "")


def refusal(config: dict, names: list[str], full: set[str], leads: dict[str, list[str]], pool: Policy,
            counts: dict[str, set[str]]) -> str:
    """Why no account takes a new helper, when each is at its cap, a lead's own account at its lower cap included,
    or the accounts are all in [pool] reserve."""
    held = [name for name in names if name in leads]
    if not held:
        return AT_CAP
    owners = "; ".join(f"{name} is {' and '.join(leads[name])}'s own and runs {len(counts.get(name, ()))} helpers, the "
                       f"most it takes while its lead shares it ({lead_cap(config, name, pool)})" for name in held)
    others = "every other account is at its cap of busy helpers, and " if len(held) < len(names) else ""
    return f"{others}{owners}: wait for a helper to finish, or add an account with `{cli.NAME} accounts scan`"


def place(config: dict, args, counts: dict[str, set[str]],
          kept: dict[str, list[str]] | None = None) -> tuple[tuple[str, str, str] | None, str]:
    """The account a new helper opens on, as ((name, folder, why), "") or (None, why not). --account wins when given.
    Otherwise the person's pick (cli.pick_with_room) among their accounts under their cap of busy helpers, leaving out
    the ones [pool] reserve keeps free, and taking the first where one more helper lasts until its windows reset
    (forecast.fits). A live lead's or orchestrator's own account (`kept`, lead_accounts by default) takes its place
    in that same ranking, the most weekly room an hour first, under a lower cap (lead_cap) and a fit check that keeps the
    lead room (forecast.fits with lead), and the why starts with SHARED. [pool] share_lead_accounts = true treats it
    as any other. When every account with room would run out before its reset, or every one is out of room, none (NO_FIT):
    the helper waits for the soonest reset, or opens on an account named with --account. An account with no usage
    reading, or one older than [pool] stale_minutes, counts as no room (NO_READING). An account named with --account
    still holds its cap (cap_refusal). An account billed at API prices takes no helper, named or not, until the person
    says yes for it (billing_refusal), and a refusal says so."""
    if getattr(args, "account", None):
        found = cli.choose_account_why(config, args)
        refused = billing_refusal(config, found[0]) or cap_refusal(config, found[0], counts)
        return (None, refused) if refused else (found, "")
    order, last = cli.person_accounts(config, cli.person_of(config, args))
    billed = {name: refused for name in dict.fromkeys(order + last) if (refused := billing_refusal(config, name))}
    found, why = rank(config, args, counts, kept, set(billed))
    return (found, why) if found or not billed else (None, "; ".join(filter(None, [why, *billed.values()])))


def rank(config: dict, args, counts: dict[str, set[str]], kept: dict[str, list[str]] | None,
         billed: set[str]) -> tuple[tuple[str, str, str] | None, str]:
    """place's pick among the person's accounts, leaving out the API-billed ones in `billed`."""
    from colony import forecast

    pool = policy(config)
    full = full_accounts(config, counts, pool)
    leads = {} if pool.share_lead_accounts else (lead_accounts(config) if kept is None else kept)
    person = cli.person_of(config, args)
    order, last = cli.person_accounts(config, person)
    alone = len(dict.fromkeys(order + last)) == 1  # the person's only account
    names = [name for name in dict.fromkeys(order + last) if name not in pool.reserve and name not in billed]
    if not names and billed:
        return None, ""
    usable = [name for name in names if name not in full and name not in leads]
    shared = [name for name in names if name in leads and len(counts.get(name, ())) < lead_cap(config, name, pool)]
    tight: list[str] = []
    skip = set(config["accounts"]) - set(usable) - set(shared)  # one ranking: a lead's own account in its place
    now = datetime.now(timezone.utc)
    while (found := cli.pick_with_room(config, person, skip=skip)) is not None:
        name, folder, why = found
        if judge(config, name, now, pool)[0] == 1:  # no reading, or a stale one: no known room
            skip.add(name)
            continue
        here, lead = len(counts.get(name, ())), name in leads
        fit, outlook = forecast.fits(config, name, here + 1, pool, lead=lead)
        if fit:
            most = lead_cap(config, name, pool) if lead else cap(config, name, pool)
            head = f"{SHARED} {' and '.join(leads[name])}; " if lead else ""
            return (name, folder, f"{head}{why}; helpers {here} of {most}" + (f"; {outlook}" if outlook else "")), ""
        tight.append(outlook)
        skip.add(name)
    if tight:
        return None, f"{NO_FIT}: {'; '.join(tight)}"
    judged = {name: judge(config, name, now, pool) for name in usable + shared}
    unread = [why for tier, _, why in judged.values() if tier == 1]
    usable = [name for name in usable if judged[name][0] != 1]  # an unread account has no known room
    out = [name for name in usable if judged[name][0] == 2]  # known to be out
    if usable and not alone and len(out) == len(usable):  # several accounts, each out: wait for the soonest reset
        listed = f"{', '.join(usable[:-1])} and {usable[-1]} are" if len(usable) > 1 else f"{usable[0]} is"
        until = "their windows reset" if len(usable) > 1 else "its window resets"
        return None, "; ".join([f"{NO_FIT}: {listed} out of room until {until}", *unread])
    # No account was picked, but not every one is known to be out of room, such as one not on this computer, or it is
    # the only account: the first is still named, as cli.pick names it, but never one with no fresh reading, nor a
    # lead's own account that is out of room, where a helper would only take the lead's window once it resets.
    fallback = usable or [name for name in shared if judged[name][0] not in (1, 2)]
    if not fallback:
        if unread:
            return None, f"{NO_READING}: {'; '.join(unread)}"
        if shared:
            others = "every other account is at its cap of busy helpers, and " if len(shared) < len(names) else ""
            return None, (f"{others}{shared[0]} is {' and '.join(leads[shared[0]])}'s own account and out of room: "
                          f"wait for its reset, or add an account with `{cli.NAME} accounts scan`")
        return None, refusal(config, names, full, leads, pool, counts)
    name = fallback[0]
    here, lead = len(counts.get(name, ())), name in leads
    head = f"{SHARED} {' and '.join(leads[name])}; " if lead else ""
    return (name, config["accounts"][name]["config_dir"], f"{head}every account under its cap is out of room, so "
            f"{name}; helpers {here} of {lead_cap(config, name, pool) if lead else cap(config, name, pool)}"), ""


def choose_helper_account(config: dict, args) -> None:
    """For `colony open` and `colony join`: put the account a new helper opens on in args.account, with why (place):
    under each account's cap of busy helpers, a live lead's own in its place in the ranking under a cap one lower,
    and where it lasts until the account's reset.
    Refuses, saying why, when no account takes it. A named --account stays as it is, unless it is billed at API
    prices with no yes from the person (billing_refusal) or runs its cap of busy helpers (cap_refusal)."""
    from colony import presence

    named = getattr(args, "account", None)
    if named and named in config["accounts"] and (refused := billing_refusal(config, named)):
        raise cli.ColonyError(refused)
    if named and named not in config["accounts"]:
        return
    try:
        alive = presence.everyone(config)[0]
    except (cli.ColonyError, OSError, ValueError, KeyError):
        alive = []
    if named:
        if refused := cap_refusal(config, named, busy(config, alive)):
            raise cli.ColonyError(f"{refused}: wait for a helper to finish, or name another account")
        return
    kept = lead_accounts(config, alive)
    found, why = place(config, args, busy(config, alive), kept)
    if found is None:
        if why == AT_CAP:
            raise cli.ColonyError(f"{AT_CAP} ([pool] max_busy, {policy(config).max_busy} by default): wait for a "
                                  "helper to finish, or name an account with --account")
        raise cli.ColonyError(f"{why}: wait, or name an account with --account")
    args.account, _, args.account_why = found
    if args.account_why.startswith(SHARED):
        print(shared_warning(config, args.account, kept[args.account], policy(config)), flush=True)


OPENING = 15 * 60  # a helper opened here counts in this computer's helpers this long before `claude agents` lists it


def local_helpers(config: dict, here: list[dict], now: float | None = None) -> list[str]:
    """This computer's running Colony sessions that aren't leads, and each helper Colony opened here in the last
    OPENING seconds that `here` doesn't list yet (remember_opened): `claude agents` lists a session only once it
    started, so in trial 2 six `colony open`s two seconds apart, their helpers each waiting on Claude Code's trust
    question, saw no helper running, and opened six on a cap of 3."""
    listed = [name for agent in here if (name := short(config, agent)) and not is_lead(name)]
    now = time.time() if now is None else now
    opening = [name for name, entry in read(config["project"]["name"], "opened").items()
               if isinstance(entry, dict) and entry.get("role") != "lead" and not is_lead(name)
               and isinstance(entry.get("at"), (int, float)) and 0 <= now - entry["at"] < OPENING
               and name not in listed]
    return listed + opening


def forget_opening(config: dict, names: list[str]) -> None:
    """Stop counting the given helpers as opening here (local_helpers), as `colony stop` does for the ones it stops,
    so their slots free at once."""
    project = config["project"]["name"]
    with opening_lock(config):
        opened = read(project, "opened")
        if any(isinstance(opened.get(name), dict) and "at" in opened[name] for name in names):
            for name in names:
                if isinstance(opened.get(name), dict):
                    opened[name].pop("at", None)
            wait.write_json(state(project, "opened"), opened)


def full_here(config: dict) -> str:
    """Why this computer opens no more helpers by their count, its helper cap (limits' helpers), or "" while it has a
    slot. launch asks it under opening_lock before every helper it opens here. The listing may be the one the caller
    just read (cli.recent_sessions): a helper Colony opened since is in opened.json, which it reads afresh."""
    room = limits(config, running=len(local_helpers(config, cli.recent_sessions(config))))
    return room_reason({**room, "why": []}) if room["running"] >= room["helpers"] else ""


def account_room(config: dict, args, counts: dict[str, set[str]], kept: dict[str, list[str]]) -> int:
    """How many more helpers the accounts a wave may use take now, by their caps alone: the account named with
    --account, else the person's accounts [pool] reserve leaves free, a live lead's own under its lower cap."""
    pool = policy(config)
    if getattr(args, "account", None):
        names = [args.account]
    else:
        order, last = cli.person_accounts(config, cli.person_of(config, args))
        names = [name for name in dict.fromkeys(order + last) if name not in pool.reserve]
    leads = {} if pool.share_lead_accounts else kept
    return sum(max(0, (lead_cap(config, name, pool) if name in leads else cap(config, name, pool))
                   - len(counts.get(name, ()))) for name in names if name in config["accounts"])


def open_wave(config: dict, args, count: int, taken: set[str]) -> tuple[int, str]:
    """Open up to `count` helpers now, each on an account under its cap, within this computer's room, under names no
    live session and nothing in `taken` holds, and no more than the wave's turn in the queue gives it (share): a
    queued run names its place with args.wave_key, and a new request stands at the back. Returns how many opened, and
    why it stopped short, or ""."""
    from colony import presence

    try:
        alive, gone = presence.everyone(config)[:2]
    except (cli.ColonyError, OSError, ValueError, KeyError):
        alive, gone = [], []
    here = cli.running_sessions(config)
    counts = busy(config, alive, here)
    room = limits(config, running=len(local_helpers(config, here)))
    from colony import hosting  # a live host's free slots count too: launch sends a session there when it has more

    asks = not getattr(args, "here_only", False)  # a host's no-reply fallback opens here alone (check_pending)
    here_left = room["open_now"]  # this computer's own slots, which each helper the wave opens here takes one of
    pinned = pinned_host(args, alive)  # `--on <computer>`: that computer's slots alone, never another's
    if pinned is not None:
        room["open_now"] = max(0, hosting.room(pinned)[0])
        if room["open_now"] <= 0:
            return 0, f"{pinned.computer} runs its most helpers"
    elif getattr(args, "on", None):  # this computer, named outright: its own slots, and no host is asked
        asks = False
    elif asks:
        room["open_now"] += sum(max(0, hosting.room(host)[0]) for host in hosting.hosts(alive))
    if room["open_now"] <= 0:
        return 0, room_reason(room)
    from colony import forecast

    forecast.record_all(config, counts)  # each fresh reading, with the helpers its account runs now
    kept = lead_accounts(config, alive)
    opened, warned = 0, set()
    lead = getattr(args, "lead_name", "") or os.environ.get(wait.LEAD_ENV, "").lower()
    free = min(room["open_now"], account_room(config, args, counts, kept))
    if free > 0:  # with none free, place says why
        allowed, ahead = share(config, getattr(args, "wave_key", None), lead, free)
        if allowed <= 0:
            return 0, (f"{TURN}: {free} free slot{'s go' if free != 1 else ' goes'} to the {ahead} "
                       f"wave{'s' if ahead != 1 else ''} ahead")
        count = min(count, allowed)
    from colony import boot  # each helper starts with its lead's standing orders, read through profile.py

    orders = boot.helper_brief(config, lead)
    from colony import cards

    held = cards.reserved_now(config, lead, alive)  # names other leads' open cards reserve
    for _ in range(min(count, room["open_now"])):
        found, refused = place(config, args, counts, kept)
        if found is None:
            return opened, refused
        account, _, why = found
        if why.startswith(SHARED) and account not in warned:
            warned.add(account)
            print(shared_warning(config, account, kept[account], policy(config)), flush=True)
        names = getattr(args, "names", None) or []  # a queued `colony open <name>` keeps its name
        name = names[0] if names else cli.free_helper(config, [*alive, *(presence.Status(t, "helper") for t in taken)],
                                                      here, gone, held)
        taken.add(name)
        counts.setdefault(account, set()).add(name)
        # every wave asks the computer with the most room (hosting.choose), but the fallback for a request no host
        # answered opens here, so it never replays as another open request
        opening = argparse.Namespace(**{**vars(args), "name": name, "here": False, "account": account,
                                        "hosts": asks, "here_left": here_left,
                                        "account_why": why})
        sent = sum(map(len, hosting.planned.values()))
        prompt = (cli.warm_prompt(name, config, orders) if getattr(args, "warm", False)
                  else cli.builder_prompt(name, config, orders, card=getattr(args, "card", None)))
        try:
            code = cli.launch(config, opening, name, "builder", prompt)
        except hosting.NoRoom as e:  # no slot here and no host takes it: never past this computer's cap
            taken.discard(name)
            counts[account].discard(name)
            return opened, str(e)
        if code and pinned is not None and getattr(args, "queue", False):  # the host said no: wait for its next slot
            return opened, f"{pinned.computer} did not open {name}"
        if code:
            raise cli.ColonyError(f"{name} did not open: claude ended with {code}")
        if lead and not args.dry_run:
            wait.expect_status(config["project"]["name"], lead, name)
        if names:
            names.pop(0)
        if sum(map(len, hosting.planned.values())) == sent:  # it opened here, before this computer's reading shows it
            here_left -= 1
        opened += 1
    return opened, "" if opened >= count else room_reason(room)


def pinned_host(args, alive: list):
    """The live host `--on <computer>` names, or None when it names none or names this computer. It raises when no
    live host has that name, as `colony open --on` does (hosting.choose)."""
    from colony import hosting

    named = getattr(args, "on", None)
    if not named or named == hosting.presence_computer():
        return None
    if (found := next((status for status in hosting.hosts(alive) if status.computer == named), None)) is None:
        raise cli.ColonyError(f"no live host named {named}: `{cli.NAME} who` lists the live hosts")
    return found


def room_now(config: dict, args) -> bool:
    """For `colony open --queue`: whether the helper can open now, on the computer `--on` names, else on this one or a
    live host with room (refuse_past_room)."""
    from colony import hosting, presence

    if getattr(args, "on", None) and args.on != hosting.presence_computer():
        try:
            alive = presence.everyone(config)[0]
        except (cli.ColonyError, OSError, ValueError, KeyError):
            alive = []
        return hosting.room(pinned_host(args, alive))[0] > 0
    try:
        refuse_past_room(config, args, args.name)
    except cli.ColonyError:
        return False
    return True


def queue_open(config: dict, args, name: str, lead: str, account: str | None) -> int:
    """`colony open <name> --queue`: leave the helper to a background run (open_later) that opens it under its name at
    the next free slot of the computer `--on` names, else of any computer with room, and never gives up while its lead
    lives."""
    where = f"{args.on}'s" if getattr(args, "on", None) else "the next"
    if args.dry_run:
        print(f"dry run: {name} would wait for {where} free slot.")
        return 0
    log = state(config["project"]["name"], "helpers-waves").with_suffix(".log")
    spawn([sys.executable, "-m", cli.NAME, "open-later", "1", "--name", name, "--lead", lead, "--queue",
           *(["--on", args.on] if getattr(args, "on", None) else []),
           *(["--person", args.person] if getattr(args, "person", None) else []),
           *(["--account", account] if account else [])], log)
    print(f"{name} waits for {where} free slot and opens there then. The queue logs to {log}.")
    return 0


def refuse_past_room(config: dict, args, name: str):
    """For `colony open`: the live host with more room that takes the helper (hosting.choose), else None for this
    computer. It refuses a helper this computer has no helper slot for (limits' helpers) when no host takes it. Only
    an open here queues by load (wait_for_room), so only the count refuses here, and a computer past its load limit
    sends the helper to a host with a free slot at once."""
    from colony import hosting

    room = limits(config, running=len(local_helpers(config, cli.running_sessions(config))))
    free_slot = room["running"] < room["helpers"]
    if free_slot and not room["busy"]:  # room here: launch still asks whether a host has more
        return None
    if (host := hosting.choose(config, args, args.account)) is not None or free_slot:
        return host
    raise cli.ColonyError(f"{name} did not open: {room_reason({**room, 'why': []})}, and no live host has room: stop a "
                          f"finished helper with `{cli.NAME} stop <name>`, or queue it with "
                          f"`{cli.open_again(args, name, queue=True)}`, which opens it when a slot frees")


def room_reason(room: dict) -> str:
    """Why this computer opens no more helpers now."""
    if room["why"]:
        return f"this computer is busy ({'; '.join(room['why'])})"
    return f"this computer runs its most helpers, {room['helpers']}"


def open_helpers(config: dict, args, lead: str) -> int:
    """`colony helpers <n> --open`: open the first wave now, [pool] wave helpers at most, and leave the rest to a
    background run that opens one wave every [pool] wave_seconds (open_later). Every helper opens on an account under
    its cap of busy helpers, where it lasts until the account's reset (place), a live lead's own in its place in the
    ranking under a cap one lower. It
    opens only while this computer has room (limits). Helpers that fit on no account before its reset, or find every
    account out of room, open right after the soonest reset. A dry run prints the plan."""
    pool = policy(config)
    taken: set[str] = set()
    if warm_state(config).get(lead) and (warm := warm_helpers(config, lead, live_statuses(config))[:args.count]):  # they take cards before a new one opens
        args.count -= len(warm)
        print(f"{names_text(warm)} {'is' if len(warm) == 1 else 'are'} warm, so {len(warm)} fewer open: hand "
              f"{'it' if len(warm) == 1 else 'them'} the next card with `{cli.NAME} card next --start`.")
        taken.update(warm)
        if args.count <= 0:
            return 0
    if not args.dry_run and (dropped := cancel_waves(config, lead)):  # this call's count replaces an older one's
        print(f"Dropped {dropped} queued helper{'s' if dropped != 1 else ''} of an earlier `{cli.NAME} helpers "
              "--open`: this call's count replaces them.")
    first = min(args.count, pool.wave)
    opened, why = open_wave(config, args, first, taken)
    rest = args.count - opened
    if rest > 0:
        waves = -(-rest // pool.wave)
        plan = (f"{rest} more helper{'s' if rest != 1 else ''} open in {waves} later wave{'s' if waves != 1 else ''}, "
                f"{pool.wave} every {pool.wave_seconds:g} s, each when an account is under its cap and this computer "
                "has room")
        if why:
            print(f"Opened {opened} now: {why}.")
        if args.dry_run:
            print(f"dry run: {plan}.")
        else:
            log = state(config["project"]["name"], "helpers-waves").with_suffix(".log")
            spawn([sys.executable, "-m", cli.NAME, "open-later", str(rest), "--taken", ",".join(sorted(taken)),
                   "--lead", lead, "--asked", str(args.count),
                   *(["--on", args.on] if getattr(args, "on", None) else []),
                   *(["--queue"] if getattr(args, "queue", False) else []),
                   *(["--person", args.person] if getattr(args, "person", None) else []),
                   *(["--account", args.account] if getattr(args, "account", None) else [])], log)
            print(f"{plan.capitalize()}. The waves log to {log}.")
    if opened and not cli.cmux_usable():
        print(f"They run in the background. To see them in cmux, paste this into any cmux terminal: {cli.NAME} view")
    return 0


# Warm helpers: a lead's helpers kept open, idle and primed, so a card starts in seconds


WARM_PRIMING = 15 * 60  # a warm helper just opened counts in its pool this long before its status shows


def names_text(names: list[str]) -> str:
    """Names as a sentence lists them: a, b and c."""
    from colony import watch

    return watch.joined(names)


def live_statuses(config: dict) -> list:
    """The live statuses (presence.everyone), [] when they can't be read."""
    from colony import presence

    try:
        return presence.everyone(config)[0]
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return []


def warm_state(config: dict) -> dict[str, dict]:
    """Each lead's warm pool on this computer, ~/.colony/<project>/warm.json: {lead: {"want": n, "names": {name: when
    it opened}}}, "want" there only once `colony helpers --warm <n>` set it for that lead's session."""
    held = read(config["project"]["name"], "warm")
    return {lead: entry for lead, entry in held.items() if isinstance(entry, dict)}


def write_warm(config: dict, held: dict[str, dict]) -> None:
    wait.write_json(state(config["project"]["name"], "warm"), {lead: entry for lead, entry in held.items() if entry})


def warm_wanted(config: dict, lead: str) -> int:
    """How many warm helpers the lead keeps: its session's `colony helpers --warm <n>`, else [pool] warm."""
    want = warm_state(config).get(lead, {}).get("want")
    return want if isinstance(want, int) and not isinstance(want, bool) and want >= 0 else policy(config).warm


def is_warm(status) -> bool:
    """Whether a status shows a helper holding on "warm": open and primed, with no card yet."""
    from colony import watch

    return status.kind == "helper" and status.watch.get("intent") == "holding" and status.watch.get("why") == watch.WARM


def warm_helpers(config: dict, lead: str, alive: list, busy=(), now: float | None = None) -> list[str]:
    """The lead's warm helpers now, oldest first: the ones its pool opened that took no card yet. One counts while its
    status holds on "warm", or shows no intent yet as it primes, and with no status for WARM_PRIMING after it opened.
    It leaves the pool once its status shows other work, such as the working `colony take` sets, once a card In
    progress names it (`busy`), or when no status shows it in time; the note forgets the ones that left."""
    now = time.time() if now is None else now
    held = warm_state(config)
    entry = held.get(lead) or {}
    names = entry.get("names") if isinstance(entry.get("names"), dict) else {}
    statuses = {status.name.lower(): status for status in alive if status.kind == "helper"}
    busy = {name.lower() for name in busy}
    kept = {}
    for name, at in names.items():
        status = statuses.get(name)
        if name in busy or (status is not None and status.watch.get("intent") and not is_warm(status)):
            continue
        if status is None and (not isinstance(at, (int, float)) or now - at > WARM_PRIMING):
            continue
        kept[name] = at
    if kept != names:
        held[lead] = {**entry, "names": kept}
        write_warm(config, held)
    return sorted(kept, key=lambda name: kept[name])


def set_warm(config: dict, lead: str, count: int) -> None:
    """`colony helpers --warm <n>`: the lead keeps `count` warm helpers for the rest of its session."""
    held = warm_state(config)
    held[lead] = {**held.get(lead, {}), "want": count}
    write_warm(config, held)


def drop_warm(config: dict, lead: str) -> list[str]:
    """Forget the lead's warm pool, as `colony stop` and `plan done` close the lead: the names it still held."""
    held = warm_state(config)
    entry = held.pop(lead, None) or {}
    write_warm(config, held)
    names = entry.get("names") if isinstance(entry.get("names"), dict) else {}
    return sorted(names)


def take_warm(config: dict, name: str) -> str:
    """A warm helper took a card: it leaves its pool. The lead whose pool held it, or "" when none did."""
    held = warm_state(config)
    for lead, entry in held.items():
        if isinstance(entry.get("names"), dict) and entry["names"].pop(name.lower(), None) is not None:
            write_warm(config, held)
            return lead
    return ""


def fill_warm(config: dict, lead: str, args=None, busy=(), alive: list | None = None,
              want: int | None = None) -> tuple[list[str], str]:
    """Open warm helpers until the lead keeps as many as it wants (warm_wanted, or `want` when given, as a dry run's
    count it never saved), as any wave opens helpers: each on an account under its cap and while this computer or a
    host has room (open_wave), so a warm helper counts against its account's cap like any other. Returns the names it
    opened, and why it opened fewer, or ""."""
    alive = live_statuses(config) if alive is None else alive
    have = warm_helpers(config, lead, alive, busy)
    missing = (warm_wanted(config, lead) if want is None else want) - len(have)
    if missing <= 0:
        return [], ""
    opening = argparse.Namespace(person=getattr(args, "person", None), account=getattr(args, "account", None),
                                 dry_run=bool(getattr(args, "dry_run", False)), lead_name=lead, warm=True)
    taken = set(have)
    opened, why = open_wave(config, opening, missing, taken)
    new = sorted(taken - set(have))[:opened] if opened else []
    if opened < missing and not why:  # the wave took fewer than asked: the accounts' caps held it to its room
        why = f"room for {opened} now, under the accounts' caps of busy helpers"
    if new and not opening.dry_run:
        held = warm_state(config)
        entry = held.get(lead, {})
        names = entry.get("names") if isinstance(entry.get("names"), dict) else {}
        held[lead] = {**entry, "names": {**names, **{name: time.time() for name in new}}}
        write_warm(config, held)
    return new, why


def took_card(config: dict, helper: str, busy=()) -> str:
    """After a card went to `helper`: when it was warm, it leaves its pool and the pool opens another in its place
    (fill_warm). One line saying what happened, or "" when the helper wasn't warm."""
    lead = take_warm(config, helper)
    if not lead:
        return ""
    try:
        new, why = fill_warm(config, lead, busy={*busy, helper.lower()})
    except (cli.ColonyError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        return f"{helper} was warm; no warm helper opened in its place: {e}"
    if new:
        return f"{helper} was warm; {names_text(new)} opened warm in its place"
    return f"{helper} was warm" + (f"; none opened in its place: {why}" if why else "")


def warm_command(config: dict, args, lead: str) -> int:
    """`colony helpers --warm [<n>]`: keep n warm helpers for this lead's session, [pool] warm when no n is given, and
    open the ones missing now. A smaller n closes the newest idle warm helpers past it. A dry run saves no count,
    closes nothing and opens nothing, and says what it would do."""
    asked = args.warm if args.warm is not None and args.warm >= 0 else None
    if asked is not None and not args.dry_run:
        set_warm(config, lead, asked)
    want, alive = warm_wanted(config, lead) if asked is None else asked, live_statuses(config)
    have = warm_helpers(config, lead, alive)
    if len(have) > want and args.dry_run:
        print(f"dry run: would close {names_text(have[want:])}, past {want}.")
        have = have[:want]
    if len(have) > want and not args.dry_run:
        from colony import stop

        extra = have[want:]
        held = warm_state(config)
        for name in extra:
            held.get(lead, {}).get("names", {}).pop(name, None)
        write_warm(config, held)
        stopped, _ = stop.close(config, extra, missing_ok=True)
        print(f"Closed {len(stopped)} warm helper{'s' if len(stopped) != 1 else ''} past {want}.")
        have = have[:want]
    new, why = fill_warm(config, lead, args, alive=alive, want=want)
    warm = have + new
    print(f"{lead} keeps {want} warm helper{'s' if want != 1 else ''}"
          + (f": {names_text(warm)}" if warm else "")
          + (f"; {'would open' if args.dry_run else 'opened'} {names_text(new)} now" if new else "")
          + (f"; {want - len(warm)} wait: {why}" if why and len(warm) < want else "") + ".")
    return 0


def spawn(argv: list[str], log: Path) -> None:
    """Start a Colony command in the background, in its own process group so it outlives this one, writing to `log`."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as out:
        portable.start_group(argv, cwd=str(cli.repo_root()), stdin=subprocess.DEVNULL, stdout=out, stderr=out)


def open_later(config: dict, args) -> int:
    """`colony open-later <n> --lead <lead>`, which `colony helpers --open` starts in the background: open the rest of
    the lead's helpers, one wave every [pool] wave_seconds, each when an account is under its cap and this computer
    has room. When the helpers left fit on no account before its reset, the next wave starts right after the soonest
    reset (forecast.next_reset). After WAVE_PATIENCE with no room, counted from that reset when it waits for one, it
    gives up, and the lead hears how many did not open. Before each wave it quits, opening nothing, when its lead's
    waves were cancelled (cancel_waves: the lead was stopped, or its plan group is done) or the lead is gone
    (wave_ended), so no helper opens for a lead that no longer needs it. Each helper goes to the live computer with
    the most room (hosting.choose), a host through an open request, so a busy computer's queue drains to a host with
    room. Run with --here-only, as the fallback for a request no host answered (hosting.check_pending), it opens on
    this computer alone and posts no request, so a fallback never loops. With --on, every wave counts that computer's
    slots alone and opens there, never on another host (pinned_host); with --name its helper keeps that name; and with
    --queue it never gives up while its lead lives (queue_open)."""
    from colony import forecast

    pool, left = policy(config), args.count
    taken = {name for name in (args.taken or "").split(",") if name}
    args.dry_run, last, pause = False, time.time(), pool.wave_seconds
    lead = (getattr(args, "lead", None) or os.environ.get(wait.LEAD_ENV, "") or cli.LEAD).lower()
    args.lead_name = lead  # each helper it opens belongs to this lead
    args.wave_key = str(os.getpid())  # its place in the queue (share)
    args.names = [args.name] if getattr(args, "name", None) else []  # `colony open <name> --queue` keeps its name
    note_wave(config, lead, left, asked=getattr(args, "asked", 0) or 0)
    try:
        while left > 0:
            SLEEP(pause)
            if ended := wave_ended(config, lead):
                print(f"{time.strftime('%H:%M:%S')} {left} queued helper{'s' if left != 1 else ''} cancelled: "
                      f"{ended}", flush=True)
                return 0
            pause = pool.wave_seconds
            opened, why = open_wave(config, args, min(left, pool.wave), taken)
            left -= opened
            note_wave(config, lead, left, served=opened > 0,  # its own accounts took none: it keeps no slots
                      stuck=not opened and bool(why) and not why.startswith((TURN, "this computer")))
            print(f"{time.strftime('%H:%M:%S')} opened {opened}, {left} left" + (f": {why}" if why and left else ""),
                  flush=True)
            if opened:
                last = time.time()
            elif why.startswith(NO_FIT) and (resets := forecast.next_reset(config, cli.person_of(config, args))):
                pause = max(pool.wave_seconds, resets + LIMIT_GRACE - time.time())  # start them right after the reset
                last = max(last, resets + LIMIT_GRACE)
                print(f"{time.strftime('%H:%M:%S')} the next wave waits for the reset at {forecast.clock(resets)}",
                      flush=True)
            elif time.time() - last > WAVE_PATIENCE and not getattr(args, "queue", False):  # --queue waits on
                from colony import guards

                guards.post(config, lead, f"urgent: {left} helper{'s' if left != 1 else ''} did not open in "
                                          f"{WAVE_PATIENCE // 60} minutes: {why}", "open-later")  # a lead skips its own
                return 1
    finally:
        drop_wave(config)
    return 0


# The queued waves, by the lead each serves, so a stopped lead or a finished group cancels its own


def waves(config: dict) -> dict[str, dict]:
    """The `colony open-later` runs on this computer, by process id: each as {lead, left, at, cancelled}."""
    held = read(config["project"]["name"], "waves")
    return {pid: entry for pid, entry in held.items() if isinstance(entry, dict)}


def note_wave(config: dict, lead: str, left: int, pid: int | None = None, served: bool = False,
              stuck: bool = False, asked: int = 0) -> None:
    """Note this open-later run: the lead it serves, the helpers it has left to open, when it joined the queue, when
    it last opened one (`served`, which sends it to the back), whether its own accounts took none last time
    (`stuck`), and how many helpers the lead asked for in all (`asked`, 0 when unknown), keeping a cancel already
    noted."""
    held, key, now = waves(config), str(os.getpid() if pid is None else pid), time.time()
    entry = held.get(key, {})
    held[key] = {**entry, "lead": lead, "left": left, "at": now, "queued": entry.get("queued", now),
                 "served": now if served else entry.get("served"), "stuck": stuck,
                 "asked": asked or entry.get("asked", 0)}
    wait.write_json(state(config["project"]["name"], "waves"), held)


TURN = "waiting its turn in the queue"  # a why's start when queued waves ahead take the free slots


def queue(config: dict) -> list[tuple[str, dict]]:
    """The queued waves still running on this computer, by process id, in the order free slots go to them: the one
    served longest ago first, else the one queued first. A wave that just opened a helper goes to the back, so the
    leads take turns. A cancelled wave, or one whose process ended, holds no place."""
    held = {key: entry for key, entry in waves(config).items() if not entry.get("cancelled")}
    running = open_later_processes() if held else {}
    rows = [(key, entry) for key, entry in held.items() if key.isdigit() and int(key) in running]

    def since(entry: dict) -> float:
        return float(entry.get("served") or entry.get("queued") or entry.get("at") or 0)

    return sorted(rows, key=lambda row: (since(row[1]), float(row[1].get("queued") or 0), int(row[0])))


def share(config: dict, key: str | None, lead: str, free: int) -> tuple[int, int]:
    """How many of `free` helper slots the wave `key` may take now, and how many waves wait ahead of it; a new
    request, with no key, stands at the back. Each wave ahead keeps its turn's slots, as many as its next wave opens,
    and while several leads wait, no wave takes more than its fair share: the free slots over the waiting leads, at
    least one. A wave whose own accounts took none last time (stuck) keeps no slots, so it never starves the rest."""
    rows = queue(config)
    place = next((i for i, (k, _) in enumerate(rows) if k == key), len(rows))
    ahead = [entry for _, entry in rows[:place] if not entry.get("stuck")]
    waiting = {str(entry.get("lead", "")).lower() for k, entry in rows if k != key and not entry.get("stuck")}
    fair = max(1, free // len(waiting | {lead.lower()}))
    size = policy(config).wave
    kept = sum(min(int(entry.get("left") or 0), size, fair) for entry in ahead)
    return max(0, min(fair, free - kept)), len(ahead)


def drop_wave(config: dict, pid: int | None = None) -> None:
    """Forget this open-later run once it ends."""
    held = waves(config)
    if held.pop(str(os.getpid() if pid is None else pid), None) is not None:
        wait.write_json(state(config["project"]["name"], "waves"), held)


def cancel_waves(config: dict, lead: str) -> int:
    """Cancel every queued wave this computer runs for `lead`: each open-later run quits before its next wave,
    opening nothing more. Returns how many queued helpers that cancels."""
    held, lead, count = waves(config), lead.lower(), 0
    for entry in held.values():
        if str(entry.get("lead", "")).lower() == lead and not entry.get("cancelled"):
            entry["cancelled"] = time.time()
            count += int(entry.get("left") or 0)
    if count:
        wait.write_json(state(config["project"]["name"], "waves"), held)
    return count


def cancel_named(config: dict, names: list[str]) -> dict[str, str]:
    """Cancel each queued `colony open <name> --queue` run on this computer (queue_open) whose helper `names` gives,
    so a stop of a helper that hasn't opened yet ends its wait for a slot and it never opens: a noted run quits before
    its next wave, and one an older Colony never noted ends by its one process id. The name comes from the run's own
    command line, `open-later 1 --name <name>`. Returns each name given that was queued, with the lead it served."""
    project, held = config["project"]["name"], waves(config)
    queued = {}
    for pid, command in open_later_processes().items():
        words = command.split()
        if "--name" in words[:-1]:
            lead = words[words.index("--lead") + 1] if "--lead" in words[:-1] else ""
            queued[words[words.index("--name") + 1].lower()] = (pid, lead)
    found, changed = {}, False
    for name in names:
        meant = cli.session_meant(project, name.strip().lower(), queued)
        if meant not in queued:
            continue
        pid, lead = queued[meant]
        if entry := held.get(str(pid)):
            entry["cancelled"], changed = entry.get("cancelled") or time.time(), True
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError as error:
                print(f"Could not end {meant}'s queued open-later run, pid {pid}: {error}", file=sys.stderr)
                continue
        found[name] = lead or str((entry or {}).get("lead") or "its lead")
    if changed:
        wait.write_json(state(project, "waves"), held)
    return found


def wave_ended(config: dict, lead: str, pid: int | None = None, now: float | None = None,
               alive: list | None = None) -> str:
    """Why an open-later run for `lead` quits before its next wave, or "" to go on: its waves were cancelled
    (cancel_waves, which a newer `colony helpers --open` of the lead also does), the lead's wait last polled longer
    ago than a status counts as alive (presence.STATUS_STALE), or the lead already has as many live helpers as it
    asked for. A lead whose wait never polled on this computer is not judged gone, since it may run elsewhere."""
    from colony import presence

    now = time.time() if now is None else now
    entry = waves(config).get(str(os.getpid() if pid is None else pid), {})
    if entry.get("cancelled"):
        return f"{lead}'s waves were cancelled: it was stopped, its task group is done, or a newer call replaced them"
    held = wait.read_json(wait.state_path(config["project"]["name"], lead), {})
    polled = held.get("polled_at") if isinstance(held, dict) else None
    if isinstance(polled, (int, float)) and now - polled >= presence.STATUS_STALE:
        return f"{lead} is gone: its wait last polled {int((now - polled) // 60)} minutes ago"
    if asked := int(entry.get("asked") or 0):
        if alive is None:
            try:
                alive = presence.everyone(config, now)[0]
            except (cli.ColonyError, OSError, ValueError, KeyError):
                alive = []
        helpers = sum(1 for status in alive if status.kind == "helper" and status.lead.lower() == lead)
        if helpers >= asked:
            return f"{lead} already has the {asked} helper{'s' if asked != 1 else ''} it asked for"
    return ""


def open_later_processes() -> dict[int, str]:
    """The `colony open-later` processes running on this computer, by process id, each with its command line."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for line in out.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit() and f"-m {cli.NAME} open-later" in command:
            found[int(pid)] = command.strip()
    return found


def queued_waves(config: dict) -> list[dict]:
    """Every queued wave on this computer, as {pid, lead, left, cancelled, noted}. A noted one comes from the waves
    file, which a run that ended without a word leaves behind, so only a running process counts. An unnoted one is an
    open-later run from an older Colony, which never noted itself: its lead comes from its environment, and only
    ending its process cancels it."""
    running, held, rows = open_later_processes(), waves(config), []
    for pid, entry in held.items():
        if pid.isdigit() and int(pid) in running:
            rows.append({"pid": int(pid), "lead": str(entry.get("lead", "")), "left": int(entry.get("left") or 0),
                         "cancelled": bool(entry.get("cancelled")), "noted": True})
    if len(rows) != len(held):  # forget the runs that ended without dropping themselves
        wait.write_json(state(config["project"]["name"], "waves"),
                        {str(row["pid"]): held[str(row["pid"])] for row in rows})
    for pid, command in running.items():
        if str(pid) not in held:
            words = command.split()
            left = words[words.index("open-later") + 1] if "open-later" in words[:-1] else ""
            rows.append({"pid": pid, "lead": cli.process_env(pid).get(wait.LEAD_ENV, ""),
                         "left": int(left) if left.isdigit() else 0, "cancelled": False, "noted": False})
    return sorted(rows, key=lambda row: row["pid"])


def waves_command(config: dict, args) -> int:
    """`colony waves [--cancel] [--all]`: list this lead's queued open-later waves, or every lead's, each with its place
    in the queue for the next free slot (queue), and with --cancel cancel them. A noted wave quits before its next wave, opening nothing more; an older one that never noted itself
    ends at once, by its one process id, so no stale wave needs a kill by hand."""
    lead = (os.environ.get(wait.LEAD_ENV, "") or cli.LEAD).lower()
    rows = [row for row in queued_waves(config) if args.all or row["lead"].lower() == lead]
    if not rows:
        print(f"No queued waves {'on this computer' if args.all else f'for {lead} on this computer'}.")
        return 0
    order = [int(key) for key, _ in queue(config)]
    for row in rows:
        place = (f", place {order.index(row['pid']) + 1} of {len(order)} for the next free slot"
                 if row["pid"] in order else "")
        state_word = "cancelled, quits before its next wave" if row["cancelled"] else (
            f"queued{place}" if row["noted"] else "queued by an older Colony: --cancel ends its process")
        print(f"pid {row['pid']} for {row['lead'] or 'an unknown lead'}: {row['left']} "
              f"helper{'s' if row['left'] != 1 else ''} left, {state_word}")
    if not args.cancel:
        return 0
    for name in sorted({row["lead"] for row in rows if row["noted"] and not row["cancelled"]}):
        print(f"Cancelled {cancel_waves(config, name)} helpers still queued for {name}.")
    for row in rows:
        if not row["noted"] and open_later_processes().get(row["pid"]):  # still that same open-later run
            try:
                os.kill(row["pid"], signal.SIGTERM)
                print(f"Ended the older open-later run, pid {row['pid']}, with {row['left']} helpers left.")
            except OSError as error:
                print(f"Could not end pid {row['pid']}: {error}", file=sys.stderr)
    return 0


# Usage limits: note a session that stopped on one, and wake it once it resets


def limited(config: dict) -> dict[str, dict]:
    """The sessions on this computer that stopped on their account's usage limit, by name, each as {session,
    account, at, resets_at}."""
    held = read(config["project"]["name"], "limited")
    return {name: record for name, record in held.items() if isinstance(record, dict)}


def write_limited(config: dict, records: dict[str, dict]) -> None:
    wait.write_json(state(config["project"]["name"], "limited"), records)


def note_limited(config: dict, me: str, error: str) -> bool:
    """The StopFailure hook's part: when this session's turn ended on a usage limit, note it with its account and
    when that account resets, so it is woken then, and inside a Claude Code session start `colony wake --follow`,
    which wakes it even when no wait on this computer runs. Returns whether it noted one; it never raises."""
    if not me or not LIMIT_ERROR.search(error or ""):
        return False
    me = wait.state_name(me)  # a named lead by its own name, which its wait and its lines go by
    try:
        account = session_account(config)
        resets = reset_time(config, account) if account in config.get("accounts", {}) else None
        records = limited(config)
        records[me] = {"session": os.environ.get(cli.CLAUDE_SESSION_ENV, ""), "account": account, "at": time.time(),
                       "resets_at": resets}
        write_limited(config, records)
        if cli.in_claude_code():
            start_follower(config)
    except (cli.ColonyError, OSError, ValueError, KeyError) as e:
        print(f"{cli.NAME}: the usage limit was not noted for a wake at its reset: {e}", file=sys.stderr)
        return False
    return True


def is_due(config: dict, record: dict, now: float) -> bool:
    """Whether a limited session's account has its room back: its reset time, plus LIMIT_GRACE, has passed and the
    account has room or no reading; with no known reset time, UNKNOWN_RESET_RETRY after the limit once it has room."""
    account = record.get("account")
    if account not in config.get("accounts", {}):
        return now - float(record.get("at") or 0) >= UNKNOWN_RESET_RETRY
    resets = record.get("resets_at")
    if isinstance(resets, (int, float)) and now < resets + LIMIT_GRACE:
        return False
    if not isinstance(resets, (int, float)) and now - float(record.get("at") or 0) < UNKNOWN_RESET_RETRY:
        return False
    return judge(config, account, datetime.fromtimestamp(now, timezone.utc))[0] in (0, 1)


def wait_running(project: str, name: str, now: float | None = None) -> bool:
    """Whether a session's `colony wait` polled within the last two minutes."""
    held = wait.read_json(wait.state_path(project, name), {})
    polled = held.get("polled_at") if isinstance(held, dict) else None
    return isinstance(polled, (int, float)) and (time.time() if now is None else now) - polled < wait.HEARTBEAT_FRESH


def lead_of(config: dict, name: str) -> str:
    """Who signs a wake line for a session: for a helper, the lead it takes lines from, the one Colony noted when it
    opened the helper, else $COLONY_LEAD, else `lead`; for a lead, which skips the lines it signed itself, Colony."""
    if is_lead(name):
        return cli.NAME
    held = read(config["project"]["name"], "opened").get(name, {})
    return (held.get("lead") if isinstance(held, dict) else "") or os.environ.get(wait.LEAD_ENV, "").lower() or cli.LEAD


def account_env(config: dict, folder: str) -> dict[str, str]:
    """This process's environment for a command on an account's folder: CLAUDE_CONFIG_DIR set to it, or left unset for
    the default folder, and no ANTHROPIC_API_KEY unless [budget] use_api_key."""
    keep = config.get("budget", {}).get("use_api_key", False)
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR" and (keep or k != "ANTHROPIC_API_KEY")}
    if folder and not cli.is_default_dir(folder):
        env["CLAUDE_CONFIG_DIR"] = folder
    return env


def ledger_entry(config: dict, name: str, agent: dict) -> dict:
    """What recover.reopen opens a stopped session from: the session ledger's entry that holds the Claude Code session
    id `claude agents` listed, else, for a session no hook of this Colony stamped, one made from that listing and what
    Colony noted when it opened the session (remember_opened)."""
    from colony import recover

    claude = str(agent.get("sessionId") or "")
    found = next((entry for entry in recover.read_ledger(config) if claude and entry.get("id") == claude), None)
    if found is not None:
        return found
    opened = read(config["project"]["name"], "opened").get(name, {})
    opened = opened if isinstance(opened, dict) else {}
    lead = cli.lead_named(name)  # a lead or an orchestrator opens again as that lead, never as its own helper
    return {"name": name, "session": cli.LEAD if lead else name, "id": claude,
            "config_dir": agent.get("config_dir") or "", "folder": agent.get("cwd") or "", "account": opened.get("account") or "",
            "person": opened.get("person") or "", "lead": opened.get("lead") or (name if lead else "")}


def reopen_session(config: dict, name: str, agent: dict, prompt: str, dry_run: bool = False) -> str:
    """Start a stopped session again under its own id, with `prompt` as its first line, through recover.reopen, the
    one way Colony reopens a session: `claude --resume` on the account that holds its conversation, with its role's
    settings, in the folder it started in, in cmux or the background. Says how, or why not."""
    from colony import recover

    if not cli.SESSION_NAME.fullmatch(name):
        return f"it was not started again: {name!r} is no session's name"
    try:
        failed = recover.reopen(config, ledger_entry(config, name, agent), prompt, dry_run)
    except cli.ColonyError as e:
        return f"it was not started again: {e}"
    if failed:
        return "it was not started again, for the reason above"
    return "would start it again under its own id" if dry_run else "started again under its own id"


def cmux_paste(title: str, prompt: str) -> bool:
    """Type a prompt into the cmux workspace named `title` and submit it. cmux refuses when a draft or a question is
    open there, and so does this. False when there is no such workspace or cmux isn't usable."""
    command = cli.cmux_command()
    if command is None:
        return False
    try:
        listed = subprocess.run([command, "workspace", "list"], capture_output=True, text=True, timeout=10)
        ref = next((m[1] for line in listed.stdout.splitlines()
                    if (m := re.match(r"^\W*(workspace:\S+)\s+(.+?)(\s+\[selected\])?$", line)) and m[2] == title),
                   None)
        return ref is not None and subprocess.run([command, "paste", "--workspace", ref, "--submit", prompt],
                                                  capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def wake(config: dict, name: str, agent: dict | None, prompt: str, dry_run: bool = False) -> str:
    """Wake one session with a prompt, the least forceful way that works, and say how: a line its running wait
    delivers; else, for an idle background helper, `claude stop` and the same conversation opened again with the
    prompt (reopen_session); else,
    for an idle session in cmux, the prompt typed into its window. A busy session and one waiting on a person are left
    alone, a lead is never stopped, and the line says so."""
    project = config["project"]["name"]
    if wait_running(project, name):
        if dry_run:
            return "would send it a line, which its wait delivers"
        from colony import guards

        guards.post(config, name, f"urgent: {prompt}", lead_of(config, name))
        return "sent it a line, which its wait delivers"
    if agent is None:
        return "it runs on no other computer Colony can reach from here"
    state_ = str(agent.get("state") or agent.get("status") or "").lower()
    if state_ not in IDLE:
        return f"it is {state_ or 'running'}, so it is left alone"
    if agent.get("kind") == "background" and agent.get("sessionId") and not is_lead(name):
        if dry_run:
            return reopen_session(config, name, agent, prompt, dry_run=True)
        if agent.get("id") and state_ == "idle":
            from colony import stop

            stop.stop_background(agent)
        return reopen_session(config, name, agent, prompt)
    title = str(agent.get("name") or f"{project}-{name}")
    if dry_run:
        return f"would type the prompt into its cmux window {title}, or ask you to"
    if cmux_paste(title, prompt):
        return "typed the prompt into its cmux window"
    return "it is idle in its own window: type 'carry on' there"


def wake_due(config: dict, now: float | None = None, dry_run: bool = False) -> list[str]:
    """Wake each session on this computer whose usage limit has reset (is_due), and drop its record. Records older
    than LIMITED_KEPT are dropped unwoken. Returns one line per session."""
    now = time.time() if now is None else now
    if not limited(config):
        return []
    path = state(config["project"]["name"], "limited").with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle, portable.lock(handle, block=False) as mine:
        if not mine:
            return []  # another wait or the follower wakes them now
        records = limited(config)
        before = json.dumps(records, sort_keys=True)
        accounts = config.get("accounts", {})
        cli.refresh_usage([accounts[r["account"]]["config_dir"] for r in records.values() if r.get("account") in accounts])
        running = cli.running_sessions(config)
        here = {short(config, agent): agent for agent in running}
        by_id = {agent.get("sessionId"): agent for agent in running if agent.get("sessionId")}
        lines, left = [], {}
        for name, record in records.items():
            if now - float(record.get("at") or 0) > LIMITED_KEPT:
                continue
            if record.get("resets_at") is None and record.get("account") in accounts:
                record["resets_at"] = reset_time(config, record["account"])  # a fresh reading may know it now
            agent = by_id.get(record.get("session")) or here.get(name)  # a lead's title differs from its name
            if not is_due(config, record, now):
                line, moved = move_or_release(config, name, record, agent, now, dry_run)
                lines += [line] if line else []
                if not moved:
                    left[name] = record
                continue
            prompt = LIMIT_PROMPT.replace("{account}", str(record.get("account")))
            how = wake(config, name, agent, prompt + (RELEASED_PROMPT if record.get("released") else ""), dry_run)
            lines.append(f"{name}: account {record.get('account')}'s usage limit reset; {how}")
        if not dry_run and json.dumps(left, sort_keys=True) != before:
            write_limited(config, left)
    return lines


def out_of_room(config: dict, account: str, now: float) -> bool:
    """Whether an account's fresh reading shows it out of room, or near it with the reset far off (judge's tier 2)."""
    return account in config.get("accounts", {}) and \
        judge(config, account, datetime.fromtimestamp(now, timezone.utc))[0] == 2


def until_reset(config: dict, account: str, now: float) -> str:
    """How long an out-of-room account stays out, in words: "for 3 h", else "until its reset"."""
    resets = reset_time(config, account)
    return "for " + cli.in_hours(datetime.fromtimestamp(resets, timezone.utc),
                                 datetime.fromtimestamp(now, timezone.utc)) if resets else "until its reset"


def room_elsewhere(config: dict, name: str, account: str, now: float) -> tuple[str, str, str] | None:
    """The account a session limited on `account` moves to, as (name, config_dir, why): the best one of its person's
    with room by the pick's ranking, a live lead's own in its place (pick_keeping_lead_room), and never one that
    shares `account`'s folder or whose room is unknown; else None."""
    accounts = config["accounts"]
    opened = read(config["project"]["name"], "opened").get(name, {})
    person = str((opened.get("person") if isinstance(opened, dict) else "") or accounts[account].get("person") or "")
    key = folder_key(accounts[account]["config_dir"])
    skip = {other for other, data in accounts.items() if folder_key(data["config_dir"]) == key}
    when = datetime.fromtimestamp(now, timezone.utc)
    while (found := pick_keeping_lead_room(config, person, skip=skip)) is not None:
        if judge(config, found[0], when)[0] == 0:
            return found
        skip.add(found[0])
    return None


def copy_conversation(source: str, target: str, session: str) -> bool:
    """Copy a Claude Code conversation, <folder>/projects/<slug>/<id>.jsonl and its <id>/ folder when it has one, from
    one account's settings folder to another's, so `claude --resume <id>` finds it there. False when `source` holds
    no such conversation."""
    found = next(Path(source).expanduser().glob(f"projects/*/{session}.jsonl"), None) if session else None
    if found is None:
        return False
    into = Path(target).expanduser() / "projects" / found.parent.name
    into.mkdir(parents=True, exist_ok=True)
    shutil.copy2(found, into / found.name)
    if (extra := found.with_suffix("")).is_dir():
        shutil.copytree(extra, into / extra.name, dirs_exist_ok=True)
    return True


def move_session(config: dict, name: str, record: dict, agent: dict | None, target: tuple[str, str, str],
                 now: float) -> str:
    """Move a session limited on its account to `target`: its conversation is copied there, opened again under its
    own id on that account (reopen_session), and the old copy stopped, keeping its name and work. Says how, or why
    not."""
    from colony import stop

    old, (new, folder, why) = str(record.get("account")), target
    session = str(record.get("session") or (agent or {}).get("sessionId") or "")
    state_ = str((agent or {}).get("state") or (agent or {}).get("status") or "idle").lower()
    if state_ not in IDLE:
        return f"it is {state_}, so it stays on {old}"
    if not copy_conversation(config["accounts"][old]["config_dir"], folder, session):
        return f"it was not moved: account {old}'s folder holds no conversation {session or 'id'} to carry"
    entry = {**ledger_entry(config, name, {**(agent or {}), "sessionId": session}), "account": new, "config_dir": folder}
    from colony import recover

    prompt = MOVED_PROMPT.format(old=old, when=until_reset(config, old, now), new=new)
    if recover.reopen(config, entry, prompt + (RELEASED_PROMPT if record.get("released") else "")):
        return f"it was not moved to account {new}, for the reason above"
    records = limited(config)  # dropped before the old copy stops, which may end the wait that runs this
    records.pop(name, None)
    write_limited(config, records)
    if agent is not None and agent.get("kind") == "background" and agent.get("id"):
        stop.stop_background(agent)
    elif agent is not None and int(agent.get("pid") or 0) > 1:
        stop.stop_interactive(agent)
    opened = read(config["project"]["name"], "opened").get(name, {})
    opened = opened if isinstance(opened, dict) else {}
    remember_opened(config, name, opened.get("role") or recover.role_of(name), new,
                    str(opened.get("person") or entry.get("person") or ""), str(opened.get("lead") or ""))
    return f"moved it to account {new}, with its conversation ({why})"


def release_work(config: dict, name: str, record: dict, now: float) -> str:
    """For a session limited on its account while no account has room: a helper's card goes back to its lead, and a
    lead's claim is dropped (folders.release), with one line to whoever opened it, so it holds no work it can't do
    until its reset wakes it. Returns that line, or "" for a helper that held no card."""
    from colony import folders, guards, watch

    project = config["project"]["name"]
    held = watch.read_intent(project, name)
    card = held.get("why", "") if held.get("intent") == "working" and re.fullmatch(r"#\d+", held.get("why", "")) else ""
    when = until_reset(config, str(record.get("account")), now)
    watch.set_intent(project, name, "holding", f"no account has room {when}")
    record["released"] = now
    if is_lead(name):
        folders.release(name)
        what = "its claim on its folders"
    elif card:
        what = f"card {card} to its lead: hand it to a helper with room"
    else:
        return ""
    opened = read(project, "opened").get(name, {})
    lead = (opened.get("lead") if isinstance(opened, dict) else "") or ("" if is_lead(name) else lead_of(config, name))
    text = f"urgent: {name} is out of room on every account {when}, so it gave back {what}"
    if lead and lead != cli.NAME:
        guards.post(config, lead, text, name)
    return text.removeprefix("urgent: ")


def move_or_release(config: dict, name: str, record: dict, agent: dict | None, now: float,
                    dry_run: bool = False) -> tuple[str, bool]:
    """wake_due's part for a limited session whose reset hasn't come: while its account is still out of room, move it
    to an account with room (move_session); with none, give back its work once (release_work). Returns a line, or "",
    and whether it moved, which drops its limit record."""
    account = str(record.get("account"))
    if not out_of_room(config, account, now):
        return "", False
    if now - float(record.get("move_tried") or 0) < MOVE_RETRY:
        return "", False
    target = room_elsewhere(config, name, account, now)
    if target is None:
        if record.get("released") or dry_run:
            return ("", False) if not dry_run else (f"{name}: no account has room; would give back its work", False)
        return (f"{name}: {line}" if (line := release_work(config, name, record, now)) else ""), False
    if dry_run:
        return f"{name}: account {account} has no room; would move it to account {target[0]}", False
    how = move_session(config, name, record, agent, target, now)
    if how.startswith("moved"):
        return f"{name}: account {account} has no room; {how}", True
    record["move_tried"] = now
    return f"{name}: account {account} has no room; {how}", False


def follower_running(config: dict) -> bool:
    """Whether a `colony wake --follow` holds this project's follower lock on this computer."""
    path = state(config["project"]["name"], "follower").with_suffix(".lock")
    if not path.exists():
        return False
    with open(path, "a") as handle, portable.lock(handle, block=False) as got:
        return not got


def start_follower(config: dict) -> bool:
    """Start `colony wake --follow` in the background when a limit is noted and none runs yet, so a session is woken
    at its reset even after every wait on this computer has ended. Returns whether it started one."""
    if not limited(config) or follower_running(config) or shutil.which("claude") is None:
        return False
    spawn([sys.executable, "-m", cli.NAME, "wake", "--follow"],
          state(config["project"]["name"], "follower").with_suffix(".log"))
    return True


# Sleep: notice it, and start again what stopped


def awake_clock() -> float:
    """Seconds this computer has been awake, a clock that stands still while it sleeps: time.monotonic on macOS and
    Linux, and on Windows, where that clock runs on through sleep, QueryUnbiasedInterruptTime."""
    if portable.WINDOWS:
        try:
            import ctypes

            value = ctypes.c_ulonglong()
            if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(value)):
                return value.value / 10_000_000
        except (AttributeError, OSError):
            pass
    return time.monotonic()


def slept(clock: dict, wall: float | None = None, awake: float | None = None, after: float = 300) -> float:
    """Seconds this computer slept since the last call that kept `clock`, at least `after` of them, else 0; -1 when
    the awake clock went back, which a restart of the computer does. It keeps the readings in `clock`."""
    wall = time.time() if wall is None else wall
    awake = awake_clock() if awake is None else awake
    last_wall, last_awake = clock.get("wall"), clock.get("awake")
    clock["wall"], clock["awake"] = wall, awake
    if not isinstance(last_wall, (int, float)) or not isinstance(last_awake, (int, float)):
        return 0.0
    if awake < last_awake:
        return -1.0
    gap = (wall - last_wall) - (awake - last_awake)
    return gap if gap >= after else 0.0


def restart(config: dict, prompt: str = STOPPED_PROMPT, reopen: bool = False, dry_run: bool = False) -> list[str]:
    """Start again the sessions on this computer that stopped: each idle helper whose wait stopped is woken (wake),
    and with `reopen`, after a sleep or a restart of the computer, each lead and background helper Colony saw running
    before (remember_seen) that no longer runs opens again under its own id, as `colony resume` opens it, and an idle
    lead whose wait stopped is woken too. A session a person stopped on purpose, by `colony stop` (forget_seen) or
    `colony intent done`, and the session that runs this are left alone, and so is a helper whose name another live
    session took while it was away (taken_line). Returns one line per session it touched, and keeps what runs now,
    this session too, for the next time."""
    from colony import watch

    project = config["project"]["name"]
    me = os.environ.get(cli.CLAUDE_SESSION_ENV, "")
    found = cli.running_sessions(config)
    here = {short(config, agent): agent for agent in found if not me or agent.get("sessionId") != me}
    seen = read(project, "seen")
    lines = []
    for name, agent in seen.items() if reopen else ():
        if name in here or not isinstance(agent, dict) or watch.read_intent(project, name).get("intent") == "done":
            continue
        if taken := taken_line(config, name):
            lines.append(taken)
            continue
        if agent.get("sessionId") and (agent.get("kind") == "background" or is_lead(name)):
            lines.append(f"{name}: no longer ran; {reopen_session(config, name, agent, prompt, dry_run)}")
        else:
            lines.append(f"{name}: its window closed; open it again with `{cli.NAME} open {name}`")
    for name, agent in here.items():
        if (is_lead(name) and not reopen) or wait_running(project, name):
            continue
        if taken := taken_line(config, name):
            lines.append(taken)
            continue
        how = wake(config, name, agent, prompt, dry_run)
        if "left alone" not in how:
            lines.append(f"{name}: its wait had stopped; {how}")
    if not dry_run:
        remember_seen(config, found)
    return lines


def taken_line(config: dict, name: str) -> str:
    """For a helper another live session took the name of while it was stopped, such as one on another computer
    (cli.holder), the restart's line that leaves it stopped; else "". A lead, a helper that never went away (cli.away)
    and a name whose holders can't be read give ""."""
    if is_lead(name) or not cli.away(config, name):
        return ""
    try:
        held = cli.holder(config, name, lead_of(config, name))
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return ""
    if held is None:
        return ""
    return (f"{name}: left stopped, since {name} is live on {held.computer or 'another computer'} for "
            f"{held.lead or 'another lead'} now")


def post_restart(config: dict, what: str, lines: list[str]) -> None:
    """Put one line on the coordination issue for the leads naming what a restart after a sleep or a restart of the
    computer started again (restart), such as `this computer slept for 31 minutes; builder-1: no longer ran; started
    again under its own id`. Nothing when it touched nothing; a post that fails waits in the outbox (guards.post)."""
    if lines:
        from colony import guards

        guards.post(config, cli.LEAD, f"this computer {what}; " + "; ".join(lines), cli.NAME)


def claude_restarted(config: dict, held: dict, found: list[dict] | None = None) -> bool:
    """True when Claude Code restarted on this computer with no sleep to show for it: every background session Colony
    saw running here (remember_seen), none of them one `colony stop` ended (forget_seen drops those), was missing from
    `claude agents`, or `found`, on two checks in a row, so one listing that failed reopens nothing. Keeps its count
    in `held`."""
    ids = {agent.get("sessionId") for agent in read(config["project"]["name"], "seen").values()
           if isinstance(agent, dict) and agent.get("kind") == "background" and agent.get("sessionId")}
    found = cli.running_sessions(config) if found is None else found
    gone = bool(ids) and not ids & {agent.get("sessionId") for agent in found}
    held["gone"] = int(held.get("gone") or 0) + 1 if gone else 0
    if held["gone"] < 2:
        return False
    held["gone"] = 0
    return True


def restart_what(gap: float) -> str:
    """What happened to this computer, for a restart's lines, from a gap slept measured."""
    # the wall clock and the awake clock tick apart by a hair, so the minutes are rounded, not cut
    return "restarted" if gap < 0 else f"slept for {round(gap / 60)} minutes"


def forget_seen(config: dict, names: list[str]) -> None:
    """Drop sessions from the note of what runs here, as `colony stop` does for the ones it stops, so a restart
    after a sleep never opens them again."""
    project = config["project"]["name"]
    seen = read(project, "seen")
    if any(name in seen for name in names):
        wait.write_json(state(project, "seen"), {k: v for k, v in seen.items() if k not in names})


def remember_seen(config: dict, here: list[dict] | None = None) -> None:
    """Note which leads and helpers run on this computer now, with their session ids, so a restart after a sleep
    knows what stopped."""
    keep = ("id", "sessionId", "kind", "config_dir", "cwd", "name")
    found = cli.running_sessions(config) if here is None else here
    wait.write_json(state(config["project"]["name"], "seen"),
                    {name: {key: agent.get(key) for key in keep} for agent in found if (name := short(config, agent))})


# Services: a check per service the team relies on


@dataclass
class Service:
    """One service's check: a command and its pass condition, or a built-in account check."""

    name: str
    command: str = ""
    expect: str = ""  # a regular expression the output must match
    at_least: float | None = None  # the output's first number must be at least this, such as requests left
    at_most: float | None = None  # or at most this, such as percent used
    exit: int = 0  # the exit code that passes
    every: float = SERVICE_EVERY  # minutes between checks in the lead's wait
    timeout: float = SERVICE_TIMEOUT
    fix: str = ""  # what the person does when it fails, such as `gh auth login`
    restart: str = ""  # a command that brings a local service back, which recover.py runs; never run here
    account: str = ""  # a built-in check of one account
    part: str = ""  # which: "sign-in", or "room", its usage limits
    in_repo: bool = False  # a team's own check: it runs in the repo's top folder, where its restart runs too
    for_checks: bool | tuple[str, ...] = False  # the checks need it: true for every area, or the [checks] areas that do


SERVICE_KEYS = ("check", "expect", "at_least", "at_most", "exit", "every_minutes", "timeout", "fix", "restart",
                "for_checks")


def services_table(config: dict) -> dict:
    table = config.get("services") or {}
    if not isinstance(table, dict):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [services] is a table")
    return table


def services(config: dict) -> list[Service]:
    """Every service check: the built-in ones unless [services] builtin = false, a check per account whose folder is
    on this computer and one for GitHub's gh, then the team's own (team_services)."""
    table = services_table(config)
    found = []
    builtin = table.get("builtin", True)
    if not isinstance(builtin, bool):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [services] builtin is true or false")
    if builtin:
        for name, account in config.get("accounts", {}).items():
            if Path(account["config_dir"]).expanduser().is_dir():
                found += [Service(f"account {name} sign-in", account=name, part="sign-in", fix=account_fix(name, account)),
                          Service(f"account {name} room", account=name, part="room",
                                  fix="nothing: it resets by itself, and new sessions open on another account meanwhile")]
        found.append(Service("github", "gh auth status", fix="gh auth login"))
    return found + team_services(config)


def team_services(config: dict) -> list[Service]:
    """The team's own checks, one per [services.<name>] table, checked. It is the one services table: `colony
    services` and the lead's wait run these checks, and `colony crash-report` and `colony resume` judge a local
    service by the same check and pass condition and run its `restart` (recover.py)."""
    found = []
    for name, item in services_table(config).items():
        if name == "builtin":
            continue
        where = f"[services.{name}]"
        if not isinstance(item, dict) or not NAME.fullmatch(name):
            raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} is a table, named in lowercase letters, digits and "
                                  "dashes")
        unknown = sorted(set(item) - set(SERVICE_KEYS))
        if unknown:
            raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} has no key {unknown[0]!r}: its keys are "
                                  f"{', '.join(SERVICE_KEYS)}")
        if not isinstance(item.get("check"), str) or not item["check"].strip():
            raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} needs 'check', the command to run")
        if not isinstance(item.get("restart", ""), str):
            raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} restart is a command")
        for_checks = item.get("for_checks", False)
        if isinstance(for_checks, list) and all(isinstance(area, str) and area for area in for_checks):
            for_checks = tuple(for_checks)
        elif not isinstance(for_checks, bool):
            raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} for_checks is true, false, or a list of [checks] areas")
        expect = item.get("expect", "")
        try:
            re.compile(expect)
        except (re.error, TypeError):
            raise cli.ColonyError(f"{cli.CONFIG_NAME}: {where} expect is a regular expression") from None
        found.append(Service(name, item["check"], expect, number(item, "at_least", None, -1e18, where=where),
                             number(item, "at_most", None, -1e18, where=where),
                             number(item, "exit", 0, 0, 255, whole=True, where=where),
                             number(item, "every_minutes", SERVICE_EVERY, 1, where=where),
                             number(item, "timeout", SERVICE_TIMEOUT, 1, 600, where=where), str(item.get("fix", "")),
                             restart=item.get("restart", ""), in_repo=True, for_checks=for_checks))
    return found


def check_folder(service: Service) -> str:
    """Where a check runs: a team's own in the repo's top folder, where its restart runs too, so both read the same
    files, such as a compose file; a built-in one, and any check outside a repo, in the temp folder."""
    if service.in_repo:
        try:
            return str(cli.repo_root())
        except cli.ColonyError:
            pass
    return tempfile.gettempdir()


def account_fix(name: str, account: dict) -> str:
    """How a person signs an account in again: Claude Code's /login on its folder, or the provider's own login."""
    if account.get("provider", "claude") != "claude":
        return f"sign in to account {name} again with its provider's own login"
    folder = account["config_dir"]
    return f"run `{'claude' if cli.is_default_dir(folder) else f'CLAUDE_CONFIG_DIR={folder} claude'}`, then /login"


def check_account(config: dict, service: Service) -> tuple[bool, str]:
    """A built-in account check. Its sign-in: by its auth_command when it has one, else for a Claude Code account by
    `claude auth status --json` on its folder. Its room: by the pick's own judge, under [pool] out_at."""
    account = config["accounts"][service.account]
    if service.part == "room":
        tier, _, why = judge(config, service.account, datetime.now(timezone.utc))
        return (False, why.split(": ", 1)[-1]) if tier == 2 else (True, "")
    command = account.get("auth_command")
    if command:
        ok, why = run_command(Service(service.name, command), account_env(config, account["config_dir"]))
        return (True, "") if ok else (False, f"not signed in: {why}")
    if account.get("provider", "claude") == "claude" and claude_signed_in(config, account["config_dir"]) is False:
        return False, "not signed in"
    return True, ""


def claude_signed_in(config: dict, folder: str) -> bool | None:
    """Whether Claude Code is signed in on a folder, by `claude auth status --json`; by its state file when claude
    can't say; None when neither knows."""
    if shutil.which("claude"):
        try:
            run = subprocess.run([portable.program("claude"), "auth", "status", "--json"], capture_output=True,
                                 text=True, timeout=SERVICE_TIMEOUT, env=account_env(config, folder),
                                 cwd=tempfile.gettempdir())
            data = json.loads(run.stdout)
            if isinstance(data, dict) and isinstance(data.get("loggedIn"), bool):
                return data["loggedIn"]
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return cli.signed_in(folder) if cli.usage_file(folder).exists() else None


FIRST_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def run_command(service: Service, env: dict[str, str] | None = None) -> tuple[bool, str]:
    """Run a service's command and judge it by its pass condition, as (passed, why not). The output is read, never
    printed or kept: a sign-in check can print a token."""
    args, use_shell, env = portable.shell(service.command, env)
    try:
        run = subprocess.run(args, shell=use_shell, env=env, capture_output=True, text=True, timeout=service.timeout,
                             stdin=subprocess.DEVNULL, cwd=check_folder(service))
    except subprocess.TimeoutExpired:
        return False, f"it ran past {service.timeout:g} s"
    except OSError as e:
        return False, f"it could not run ({type(e).__name__})"
    output = f"{run.stdout}\n{run.stderr}"
    if run.returncode != service.exit:
        if run.returncode == 127:  # the shell's code for a command it can't find
            return False, "its command was not found"
        return False, f"it ended with {run.returncode}"
    if service.expect and not re.search(service.expect, output, re.M):
        return False, "its output lacks what `expect` names"
    if service.at_least is not None or service.at_most is not None:
        found = FIRST_NUMBER.search(run.stdout)
        if found is None:
            return False, "its output holds no number"
        value = float(found[0])
        if service.at_least is not None and value < service.at_least:
            return False, f"{value:g} is under {service.at_least:g}"
        if service.at_most is not None and value > service.at_most:
            return False, f"{value:g} is over {service.at_most:g}"
    return True, ""


def run_service(config: dict, service: Service) -> tuple[bool, str]:
    """One service's check, as (passed, why not)."""
    if service.account:
        return check_account(config, service)
    return run_command(service)


def run_services(config: dict, chosen: list[Service]) -> list[tuple[Service, bool, str]]:
    """Run several checks side by side, each within its own timeout."""
    if not chosen:
        return []
    cli.refresh_usage([config["accounts"][s.account]["config_dir"] for s in chosen if s.account])
    with ThreadPoolExecutor(max_workers=min(8, len(chosen))) as pool:
        results = list(pool.map(lambda service: run_service(config, service), chosen))
    return [(service, ok, why) for service, (ok, why) in zip(chosen, results)]


def service_lines(config: dict, held: dict, now: float) -> list[str]:
    """The lead's wait's part: run each service whose check is due, and say when one starts to fail, once a
    stretch, and when it passes again."""
    seen = held.setdefault("services", {})
    due = [s for s in services(config) if now - float((seen.get(s.name) or {}).get("at", 0)) >= s.every * 60]
    lines = []
    for service, ok, why in run_services(config, due):
        was = (seen.get(service.name) or {}).get("ok", True)
        seen[service.name] = {"at": now, "ok": ok}
        if not ok and was:
            fix = f" To fix it: {service.fix}." if service.fix else ""
            lines.append(f"urgent: the check of {service.name} failed: {why}.{fix}")
        elif ok and not was:
            lines.append(f"the check of {service.name} passes again")
    return lines


# This computer: what it has, and what it may run at once


@dataclass
class Machine:
    """This computer as it stands: each reading None when it can't be read."""

    cores: int
    memory_gb: float | None = None
    free_memory_gb: float | None = None
    free_disk_gb: float | None = None
    load: float | None = None  # the 1-minute load average; on Windows, the busy share of the cores times the cores


def cores() -> int:
    """The cores this process may use."""
    if hasattr(os, "process_cpu_count"):
        return os.process_cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0)) or 1
    return os.cpu_count() or 1


def parse_meminfo(text: str) -> tuple[float | None, float | None]:
    """Linux's /proc/meminfo as (total, available) in GB."""
    found = {m[1]: int(m[2]) for m in re.finditer(r"^(\w+):\s+(\d+)\s*kB", text, re.M)}
    total, available = found.get("MemTotal"), found.get("MemAvailable", found.get("MemFree"))
    return (total / 1024 ** 2 if total else None), (available / 1024 ** 2 if available is not None else None)


def parse_vm_stat(text: str) -> float | None:
    """macOS's `vm_stat` as the memory a new program can have in GB: free, inactive and speculative pages."""
    size = re.search(r"page size of (\d+) bytes", text)
    pages = {m[1].lower(): int(m[2]) for m in re.finditer(r"^Pages ([\w ]+?):\s+(\d+)\.", text, re.M)}
    if not size or "free" not in pages:
        return None
    return sum(pages.get(kind, 0) for kind in ("free", "inactive", "speculative")) * int(size[1]) / 1024 ** 3


def read_memory() -> tuple[float | None, float | None]:
    """This computer's memory as (total, available) in GB, or None for what can't be read."""
    if sys.platform.startswith("linux"):
        try:
            return parse_meminfo(Path("/proc/meminfo").read_text())
        except OSError:
            return None, None
    if sys.platform == "darwin":
        total = cli._out([shutil.which("sysctl") or "/usr/sbin/sysctl", "-n", "hw.memsize"])  # often off PATH
        pages = cli._out([shutil.which("vm_stat") or "/usr/bin/vm_stat"])
        return (int(total) / 1024 ** 3 if total.isdigit() else None), parse_vm_stat(pages)
    if portable.WINDOWS:
        try:
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = Status()
            status.dwLength = ctypes.sizeof(Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.ullTotalPhys / 1024 ** 3, status.ullAvailPhys / 1024 ** 3
        except (AttributeError, OSError):
            pass
    return None, None


def read_load(count: int) -> float | None:
    """The 1-minute load average on macOS and Linux. On Windows, which has none, the share of the cores busy over a
    quarter second, times the cores."""
    if hasattr(os, "getloadavg"):
        try:
            return os.getloadavg()[0]
        except OSError:
            return None
    if portable.WINDOWS:
        try:
            import ctypes

            def times() -> tuple[int, int]:
                idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
                ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
                return idle.value, kernel.value + user.value  # kernel time includes idle time
            idle1, total1 = times()
            time.sleep(0.25)
            idle2, total2 = times()
            spent = total2 - total1
            return (1 - (idle2 - idle1) / spent) * count if spent > 0 else None
        except (AttributeError, OSError):
            return None
    return None


def read_disk(folder: Path) -> float | None:
    """The free disk in GB where `folder` lives, or under the nearest folder above it that exists."""
    for path in (folder, *folder.parents):
        if path.exists():
            try:
                return shutil.disk_usage(path).free / 1024 ** 3
            except OSError:
                return None
    return None


def machine(config: dict) -> Machine:
    """This computer now: its cores, memory, the free disk where worktrees go, and its load."""
    count = cores()
    total, available = read_memory()
    folder = Path(config.get("project", {}).get("worktrees") or Path.home()).expanduser()
    return Machine(count, total, available, read_disk(folder), read_load(count))


MACHINE_KEYS = ("helper_gb", "test_gb", "build_gb", "test_cores", "build_cores", "keep_free_gb", "keep_free_disk_gb",
                "busy_load", "max_helpers", "max_tests", "max_builds", "min_free_memory_gb")


@dataclass(frozen=True)
class MachinePolicy:
    """[machine]: what one helper, test run and build needs, what is kept free for the person, and the caps."""

    helper_gb: float = 1.0
    test_gb: float = 2.0
    build_gb: float = 2.0
    test_cores: float = 2.0
    build_cores: float = 2.0
    keep_free_gb: float = 2.0
    keep_free_disk_gb: float = 10.0
    busy_load: float = 1.0  # a load per core at or past this is a busy computer
    max_helpers: int = 4  # [project] max_builders when [machine] doesn't say
    max_tests: int | None = None
    max_builds: int | None = None
    min_free_memory_gb: float = 3.0  # below this much memory free at the moment a helper opens, none opens here


def machine_policy(config: dict) -> MachinePolicy:
    """[machine] as a MachinePolicy, each key checked."""
    table = config.get("machine") or {}
    if not isinstance(table, dict):
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [machine] is a table")
    unknown = sorted(set(table) - set(MACHINE_KEYS))
    if unknown:
        raise cli.ColonyError(f"{cli.CONFIG_NAME}: [machine] has no key {unknown[0]!r}: its keys are "
                              f"{', '.join(MACHINE_KEYS)}")
    w = "[machine]"
    default = MachinePolicy()
    helpers = config.get("project", {}).get("max_builders", default.max_helpers)
    from colony import profile  # a profile's machine limits bind too, the stricter of the two

    def limit(key: str, value):
        return profile.stricter(config, f"machine.{key}", value)
    return MachinePolicy(*(number(table, key, getattr(default, key), 0.1, where=w) for key in MACHINE_KEYS[:5]),
                         number(table, "keep_free_gb", default.keep_free_gb, 0, where=w),
                         number(table, "keep_free_disk_gb", default.keep_free_disk_gb, 0, where=w),
                         limit("busy_load", number(table, "busy_load", default.busy_load, 0.1, where=w)),
                         limit("max_helpers", number(table, "max_helpers", helpers, 0, whole=True, where=w)),
                         limit("max_tests", number(table, "max_tests", None, 1, whole=True, where=w)),
                         number(table, "max_builds", None, 1, whole=True, where=w),
                         number(table, "min_free_memory_gb", default.min_free_memory_gb, 0, where=w))


def limits(config: dict, found: Machine | None = None, running: int = 0) -> dict:
    """How much this computer runs at once, from what it has and how busy it is now:

    - helpers: the most helper sessions at once, by total memory past keep_free_gb and the cores, at most max_helpers;
    - open_now: how many more may open now, past the `running` ones: none while the computer is busy;
    - tests, builds: runs at once, by the cores not busy now and the memory free now, at least 1, at most their caps.

    It is busy while its load per core is at or past busy_load, its free memory past keep_free_gb is under one
    helper's, or its free disk is under keep_free_disk_gb; `why` says which. A reading that can't be read limits
    nothing."""
    m = found or machine(config)
    p = machine_policy(config)
    load = m.load if m.load is not None else 0.0
    free_cores = max(0.0, m.cores - load)
    room = None if m.free_memory_gb is None else m.free_memory_gb - p.keep_free_gb
    helpers = p.max_helpers
    if m.memory_gb is not None:
        helpers = min(helpers, max(1, int((m.memory_gb - p.keep_free_gb) // p.helper_gb)))
    helpers = min(helpers, max(1, m.cores))

    def runs(per_core: float, per_gb: float, most: int | None) -> int:
        count = int(free_cores // per_core)
        if room is not None:
            count = min(count, int(room // per_gb))
        return max(1, min(count, most) if most else count)

    why = []
    if m.load is not None and load / m.cores >= p.busy_load:
        why.append(f"load {load:.1f} on {m.cores} cores")
    if room is not None and room < p.helper_gb:
        why.append(f"{m.free_memory_gb:.1f} GB memory free")
    if m.free_disk_gb is not None and m.free_disk_gb < p.keep_free_disk_gb:
        why.append(f"{m.free_disk_gb:.1f} GB disk free")
    open_now = 0 if why else max(0, helpers - running)
    if room is not None and not why:
        open_now = min(open_now, int(room // p.helper_gb))
    return {**asdict(m), "helpers": helpers, "open_now": open_now, "running": running,
            "tests": runs(p.test_cores, p.test_gb, p.max_tests), "builds": runs(p.build_cores, p.build_gb, p.max_builds),
            "busy": bool(why), "why": why}


def memory_floor(config: dict) -> str:
    """Why no helper opens on this computer now: its free memory, read at this moment, is under [machine]
    min_free_memory_gb. A host's status comment, which places helpers, may be 5 minutes old, so every open reads
    its own; "" when the memory is above the floor or can't be read."""
    floor = machine_policy(config).min_free_memory_gb
    free = read_memory()[1]
    if free is None or free >= floor:
        return ""
    from colony import presence

    return (f"{presence.computer()} has {free:.1f} GB memory free now, under its floor of {floor:g} GB "
            "([machine] min_free_memory_gb)")


def calm(config: dict, room: dict) -> bool:
    """Whether a reading from limits shows room with a margin: not busy, and the load per core under busy_load by
    ROOM_MARGIN of it, so a load that hovers at the limit doesn't count as room each time it dips under."""
    if room["busy"]:
        return False
    load, count = room.get("load"), room.get("cores")
    return load is None or not count or load / count < machine_policy(config).busy_load * (1 - ROOM_MARGIN)


def listens(config: dict, lead: str) -> bool:
    """Whether the lead `lead` has work on this computer that the busy and room lines concern: a helper it opened
    whose wait runs here (remember_opened, wait_running), or a start of its own, or for a helper of its, waiting in
    the load queue (wait_for_room)."""
    project, lead = config["project"]["name"], lead.lower()
    for name, entry in read(project, "opened").items():
        if isinstance(entry, dict) and str(entry.get("lead", "")).lower() == lead and name.lower() != lead \
                and wait_running(project, name):
            return True
    return any(lead in (str(ticket.get("lead", "")).lower(), str(ticket.get("session", "")).lower())
               for ticket in load_queue())


def machine_line(config: dict, held: dict, lead: str = "", now: float | None = None) -> list[str]:
    """The lead's wait's part: one line when this computer turns busy, so the lead opens no more helpers and runs
    fewer tests, and one when it has room again. A load that hovers at the limit gives one of each, not a flip on
    every reading: busy holds until the readings stay calm (calm) for ROOM_AFTER. The lines go only to a lead with
    work here (listens), or to every lead when `lead` is empty."""
    room, now = limits(config), time.time() if now is None else now
    if room["busy"]:
        held.pop("calm_since", None)
        if held.get("busy"):
            return []
        held["busy"] = True
        if lead and not listens(config, lead):
            return []
        return [f"urgent: this computer is busy ({'; '.join(room['why'])}): open no more helpers here, and run one "
                "test or build at a time until it calms down"]
    if not held.get("busy"):
        return []
    if not calm(config, room):
        held.pop("calm_since", None)
        return []
    if now - float(held.setdefault("calm_since", now)) < ROOM_AFTER:
        return []
    held["busy"] = False
    held.pop("calm_since")
    if lead and not listens(config, lead):
        return []
    return [f"this computer has room again: {room['open_now']} more helpers, {room['tests']} test runs at once"]


# The load queue: no new helper or batch check starts past the load limit


LOAD_POLL = 5.0  # seconds between a waiting start's looks at the load
LOAD_GAP = 20.0  # seconds between two starts let through from the queue, so the 1-minute load catches up with each
LOAD_WAIT_MINUTES = 30  # a start that waited this long goes anyway, so no work waits forever


def load_limit(config: dict, count: int | None = None) -> float:
    """This computer's load limit: `[machine] busy_load` a core, the stricter of the project's and a profile's, times
    its cores. Past it the computer is busy, and no new helper or batch check starts."""
    return machine_policy(config).busy_load * (count or cores())


def queue_dir(folder: Path | None = None) -> Path:
    """Where the starts that wait for room hold their tickets: ~/.colony/locks/load-queue, one queue for the computer,
    whichever project waits."""
    return (folder or locks_dir()) / "load-queue"


def load_queue(folder: Path | None = None) -> list[dict]:
    """The starts waiting for room, first in line first, each with its ticket's path (tickets)."""
    return tickets(queue_dir(folder))


def tickets(where: Path) -> list[dict]:
    """The tickets waiting in the queue folder `where`, first in line first, each with its name as "ticket". A ticket
    whose waiter died, its file lock free, is stale, and goes. Its lock file goes only once closed, since Windows
    deletes no open file, and stays for a later look while another reader still has it open. It goes only once the
    note has: a note whose delete was refused keeps its lock file, so the next look finds it stale again, where a
    note with no lock file would read as a live ticket, first in line for good."""
    found = []
    for note in sorted(where.glob("*.json")) if where.is_dir() else []:
        path = note.with_suffix(".lock")
        if path.exists():
            with open(path, "a") as handle, portable.lock(handle, block=False) as free:
                stale = bool(free)
            if stale:
                if wait.remove_json(note):
                    with suppress(OSError):
                        path.unlink(missing_ok=True)
                continue
        held = wait.read_json(note, {})
        if isinstance(held, dict):
            found.append({**held, "ticket": note.stem})
    return found


def must_wait(limit: float, folder: Path | None = None, load: float | None = None) -> bool:
    """Whether a new start waits: the load is at or past the limit, or other starts already wait their turn."""
    load = read_load(cores()) if load is None else load
    return (load is not None and load >= limit) or bool(load_queue(folder))


def wait_for_room(limit: float, note: dict, minutes: float = LOAD_WAIT_MINUTES, folder: Path | None = None,
                  stop=None) -> float:
    """Wait in order until this computer's load is under `limit`, and return the seconds waited. A start with no one
    ahead and the load under the limit goes at once. Otherwise it takes a ticket at the back of the load queue, a
    file it holds locked so a start that dies frees its place, and goes when it is first in line, the load is under
    the limit, and LOAD_GAP has passed since the queue last let one through. After `minutes` it goes anyway. `stop`,
    when given, is asked between looks, and a true answer ends the wait with a ColonyError."""
    if not must_wait(limit, folder):
        return 0.0
    where = queue_dir(folder)
    where.mkdir(parents=True, exist_ok=True)
    began = time.time()
    ticket = f"{began:017.6f}-{os.getpid()}"
    last = where / "let-through"
    with open(where / f"{ticket}.lock", "a") as handle, portable.lock(handle, block=False):
        wait.write_json(where / f"{ticket}.json", {**note, "since": began, "limit": limit})
        said = False
        try:
            while True:
                waiting = [entry["ticket"] for entry in load_queue(folder)]
                load = read_load(cores())
                gap = time.time() - float(wait.read_json(last, {}).get("at") or 0)
                if waiting[:1] == [ticket] and (load is None or load < limit) and gap >= LOAD_GAP:
                    break
                if time.time() - began >= minutes * 60:
                    print(f"{cli.NAME}: waited {minutes:g} minutes for the load to drop under {limit:.1f}, so "
                          f"{note.get('command') or 'this start'} goes anyway", file=sys.stderr, flush=True)
                    break
                if stop is not None and stop():
                    raise cli.ColonyError(f"asked to stop while it waited for the load to drop under {limit:.1f}")
                if not said:
                    ahead = max(0, waiting.index(ticket) if ticket in waiting else len(waiting))
                    print(f"{cli.NAME}: this computer's load is {'unknown' if load is None else f'{load:.1f}'}, its "
                          f"limit {limit:.1f}: waiting for room, {ahead} ahead", file=sys.stderr, flush=True)
                    said = True
                SLEEP(LOAD_POLL)
            wait.write_json(last, {"at": time.time()})
        finally:
            gone = wait.remove_json(where / f"{ticket}.json")
    if gone:  # a note left behind keeps its lock file, now free, so the next look clears it as stale (tickets)
        (where / f"{ticket}.lock").unlink(missing_ok=True)
    return time.time() - began


# Locks: what one run at a time may use


LOCK_POLL = 1.0  # seconds between tries for a held lock
LOCK_WAIT_MINUTES = 30  # how long `colony lock` waits for a slot by default; a batch's checks wait in line for good
TICKETS = itertools.count()  # tells apart two tickets one process takes in the same microsecond
SLOT_ENV = f"{cli.NAME.upper()}_LOCK_SLOT"  # the slot a locked command holds, 0 up, such as for one database each


def locks_dir() -> Path:
    """Where this computer's named locks live, for every project: ~/.colony/locks. A database or a port is the
    computer's, whichever repo uses it."""
    return Path.home() / f".{cli.NAME}" / "locks"


def slots(config: dict, name: str, given: int | None = None) -> int:
    """How many runs may hold a lock at once: --slots, else [locks.<name>] slots, else this computer's test or build
    runs for a lock named `tests` or `builds` (limits), else 1."""
    if given:
        return given
    table = (config.get("locks") or {}).get(name)
    if isinstance(table, dict) and "slots" in table:
        return number(table, "slots", 1, 1, whole=True, where=f"[locks.{name}]")
    if name in ("tests", "builds"):
        return limits(config)[name]
    return 1


def holders(name: str, folder: Path | None = None) -> list[dict]:
    """Who holds a lock now, one entry per held slot, from each holder's note: a note whose lock nobody holds is
    stale, and goes. `folder` is the locks' folder, locks_dir() by default."""
    found = []
    for note in sorted((folder or locks_dir()).glob(f"{name}.*.json")):
        path = note.with_suffix(".lock")
        if path.exists():
            with open(path, "a") as handle, portable.lock(handle, block=False) as free:
                if free:
                    wait.remove_json(note)
                    continue
        held = wait.read_json(note, {})
        if isinstance(held, dict):
            found.append(held)
    return found


def lock_queue_dir(name: str, folder: Path | None = None) -> Path:
    """Where the runs waiting for a lock hold their tickets: <name>.queue beside its slots, one line for the
    computer, whichever session or project waits."""
    return (folder or locks_dir()) / f"{name}.queue"


def lock_queue(name: str, folder: Path | None = None) -> list[dict]:
    """The runs waiting for a lock, first in line first (tickets)."""
    return tickets(lock_queue_dir(name, folder))


def lock_names(folder: Path | None = None) -> list[str]:
    """Each lock with a holder's note or a queue on this computer."""
    folder = folder or locks_dir()
    if not folder.is_dir():
        return []
    return sorted({path.name.split(".")[0] for path in [*folder.glob("*.json"), *folder.glob("*.queue")]})


@contextmanager
def hold(name: str, count: int, minutes: float | None, note: dict, folder: Path | None = None, stop=None):
    """Hold one of a named lock's `count` slots and yield its number. A lock is a file per slot under locks_dir(),
    or `folder`, locked with portable.lock, so a holder that dies frees its slot at once. A run that finds no slot
    free for it takes a ticket at the back of the lock's queue (lock_queue), a file it holds locked so a waiter that
    dies frees its place, and the slots go to the queue in arrival order: a run takes a free slot only while fewer
    runs wait ahead of it than slots are free, so a short run that came later never takes the slot ahead of one that
    waits. It waits up to `minutes`, or for good when `minutes` is None, as a batch's checks do, keeping its place.
    `stop`, when given, is asked between tries, and a true answer ends the wait with a ColonyError."""
    folder = folder or locks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    deadline = None if minutes is None else time.monotonic() + minutes * 60

    def take():
        for slot in range(count):
            stack = ExitStack()
            handle = stack.enter_context(open(folder / f"{name}.{slot}.lock", "a"))
            if stack.enter_context(portable.lock(handle, block=False)):
                return slot, stack
            stack.close()
        return None, None

    def wait_in_line(ticket: str):
        said = False
        while True:
            waiting = [entry["ticket"] for entry in lock_queue(name, folder)]
            held = holders(name, folder)
            ahead = waiting.index(ticket) if ticket in waiting else len(waiting)
            if ahead < count - len(held):
                slot, stack = take()
                if stack is not None:
                    return slot, stack
            if stop is not None and stop():
                raise cli.ColonyError(f"asked to stop while it waited for the lock {name}")
            if deadline is not None and time.monotonic() >= deadline:
                raise cli.ColonyError(f"the lock {name} stayed held for {minutes:g} minutes, by "
                                      f"{describe_holders(held) or 'a run that left no note'}")
            if not said:
                print(f"{cli.NAME} lock: waiting for {name}, held by {describe_holders(held) or 'another run'}, "
                      f"{ahead} ahead in line", file=sys.stderr, flush=True)
                said = True
            SLEEP(LOCK_POLL)

    slot, stack = (None, None) if lock_queue(name, folder) else take()
    if stack is None:
        where = lock_queue_dir(name, folder)
        where.mkdir(parents=True, exist_ok=True)
        ticket, gone = f"{time.time():017.6f}-{os.getpid()}-{next(TICKETS)}", True
        try:
            with open(where / f"{ticket}.lock", "a") as handle, portable.lock(handle, block=False):
                wait.write_json(where / f"{ticket}.json", {**note, "since": time.time()})
                try:
                    slot, stack = wait_in_line(ticket)
                finally:
                    gone = wait.remove_json(where / f"{ticket}.json")
        finally:
            # A note left behind keeps its lock file, now free, so the next look clears it as stale (tickets): with
            # none, it would read as a live ticket, first in line for good.
            with suppress(OSError):  # Windows deletes no file another reader still has open; a later look does
                if gone:
                    (where / f"{ticket}.lock").unlink(missing_ok=True)
    with stack:
        wait.write_json(folder / f"{name}.{slot}.json", {**note, "slot": slot, "since": time.time()})
        try:
            yield slot
        finally:
            wait.remove_json(folder / f"{name}.{slot}.json")  # a waiter may be reading it (holders)


@contextmanager
def hold_all(locks, minutes: float | None, note: dict, folder: Path | None = None, stop=None):
    """Hold one slot of each lock in `locks`, pairs of a name and its slots, and yield {name: slot}. They are taken
    in the order of their names, the same order for every run, so two runs that need the same locks never hold one
    each while they wait for the other. Each waits up to `minutes`, or in line for good when None, as hold does."""
    with ExitStack() as stack:
        held = {}
        for name, count in sorted((str(name), int(count)) for name, count in locks):
            held[name] = stack.enter_context(hold(name, count, minutes, note, folder, stop))
        yield held


def slot_env(held: dict) -> dict:
    """The environment that names the slot of each lock a run holds: $COLONY_LOCK_SLOT_<NAME>, its name in capitals
    with every other character an underscore, such as COLONY_LOCK_SLOT_TEST_DB=1 for test-db."""
    return {f"{SLOT_ENV}_{re.sub(r'[^A-Z0-9]', '_', name.upper())}": str(slot) for name, slot in held.items()}


def describe_holders(held: list[dict], now: float | None = None) -> str:
    """Each holder of a lock as `<session> (<command>) for <age>`."""
    now = time.time() if now is None else now
    return "; ".join(f"{h.get('session') or 'pid ' + str(h.get('pid'))} ({h.get('command', '')[:60]}) for "
                     f"{cli.ago(max(0.0, now - float(h.get('since') or now)))}" for h in held)


def lock_command(config: dict, args) -> int:
    """`colony lock <name> [--slots N] [--wait MINUTES] -- <command>`: run the command while holding the named lock,
    with its slot in $COLONY_LOCK_SLOT; `colony lock --list` names every held lock, who holds it, and its queue."""
    if args.list:
        lines, now = [], time.time()
        for name in lock_names():
            found, queue = holders(name), lock_queue(name)
            if found or queue:
                lines.append(f"{name}: {describe_holders(found, now) or 'free'}")
                lines += [f"  {place}. waiting: {describe_holders([entry], now)}"
                          for place, entry in enumerate(queue, 1)]
        print("\n".join(lines) or "No lock is held on this computer.")
        return 0
    if not args.name or not NAME.fullmatch(args.name):
        raise cli.ColonyError("name the lock in lowercase letters, digits, dots and dashes, such as test-db: "
                              f"`{cli.NAME} lock test-db -- <command>`")
    command = list(args.argv or [])
    if command[:1] and command[0] != "--" and command[0].startswith("-"):  # flags after the name, which argv kept
        command = late_flags(args, command)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise cli.ColonyError(f"give the command to run under the lock, after --: `{cli.NAME} lock {args.name} -- "
                              "<command>`")
    count = slots(config, args.name, args.slots)
    minutes = LOCK_WAIT_MINUTES if args.wait is None else args.wait
    text = command[0] if len(command) == 1 else shlex.join(command)
    note = {"pid": os.getpid(), "session": os.environ.get(cli.SESSION_ENV, ""), "command": text}
    from colony import improve  # the self-improving agent times the wait, and a test run, as steps of the task

    asked = time.time()
    with hold(args.name, count, minutes, note) as slot, improve.timed(config, args.name, asked):
        env = {**os.environ, SLOT_ENV: str(slot)}
        if len(command) == 1:  # one string: a shell line, such as "pytest -q && npm test"
            run_args, use_shell, env = portable.shell(command[0], env)
            return subprocess.run(run_args, shell=use_shell, env=env).returncode
        env = portable.with_python(env)  # Windows: `python3 tools/check.py` runs, with no python3 on PATH
        try:
            return subprocess.run([portable.program(command[0], env.get("PATH")), *command[1:]], env=env).returncode
        except FileNotFoundError:
            raise cli.ColonyError(f"{command[0]} is not a program on PATH, so the lock ran nothing") from None


def lock_flags(p: argparse.ArgumentParser) -> None:
    """The flags `colony lock` takes before or after the lock's name: its parser's, and again for late_flags."""
    p.add_argument("--slots", type=int, help="how many runs may hold it at once; default [locks.<name>] slots, or 1")
    p.add_argument("--wait", type=float, metavar="MINUTES", help=f"how long to wait for a slot (default "
                                                                 f"{LOCK_WAIT_MINUTES})")


def late_flags(args, command: list[str]) -> list[str]:
    """Read the flags written after the lock's name, as in `colony lock tests --wait 60 -- pytest`, into `args`, and
    return the rest from its --. The command's argv keeps every word after the name, so without this the first flag
    ran as the command; a word that is not one of lock_flags, or no --, is a ColonyError, so nothing runs."""
    if "--" not in command:
        raise cli.ColonyError(f"give the command after --: `{cli.NAME} lock {args.name} {' '.join(command[:2])} -- "
                              "<command>`")
    cut = command.index("--")
    parser = argparse.ArgumentParser(prog=f"{cli.NAME} lock", add_help=False, exit_on_error=False)
    lock_flags(parser)
    try:
        found, unknown = parser.parse_known_args(command[:cut])
    except argparse.ArgumentError as e:
        raise cli.ColonyError(f"{cli.NAME} lock: {e}") from None
    if unknown:
        raise cli.ColonyError(f"`{cli.NAME} lock` takes --slots and --wait before --, not {shlex.join(unknown)}")
    args.slots = args.slots if found.slots is None else found.slots
    args.wait = args.wait if found.wait is None else found.wait
    return command[cut:]


# The waits' parts: one callable each, which a wait runs at every poll


def helper_check(config: dict, me: str, lead: str):
    """What a helper's wait runs at each poll: once, a line for its lead when it runs on the wrong account
    (account_line); then every CHECK_EVERY, its own wake line once its usage limit has reset, which ends the wait so
    the session carries on. It starts `colony wake --follow` when a limit is noted, and never raises."""
    def check(waited: dict) -> list[str]:
        try:
            now, held = time.time(), waited.setdefault("capacity", {})
            if held.get("account_for") != os.environ.get(cli.CLAUDE_SESSION_ENV, "once"):
                held["account_for"] = os.environ.get(cli.CLAUDE_SESSION_ENV, "once")
                if line := account_line(config, me):
                    from colony import guards

                    guards.post(config, lead or cli.LEAD, line, me)
            if now - float(held.get("at") or 0) < CHECK_EVERY:
                return []
            held["at"] = now
            records = limited(config)
            record = records.get(me)
            if record is None:
                return []
            start_follower(config)
            if not is_due(config, record, now):
                return []
            records.pop(me, None)
            write_limited(config, records)
            return [LIMIT_PROMPT.replace("{account}", str(record.get("account")))]
        except Exception as e:  # a capacity check never stops a wait
            print(f"{cli.NAME} wait: the capacity check failed: {e}", file=sys.stderr)
            return []
    return check


def lead_check(config: dict, name: str):
    """What the lead's wait runs at each poll. After the computer slept or restarted, it starts again the leads,
    helpers and waits that stopped (restart), and names them on the coordination issue (post_restart). Every
    CHECK_EVERY, after the first: a line when the lead itself runs on the wrong account, wakes for the sessions whose
    usage limit reset (wake_due), the service checks that are due (service_lines), a line when this computer turns
    busy and one when it has room again, for a lead with work here (machine_line), every few minutes a live reading
    of each account with a warning ahead of a reset its helpers would reach first (forecast.lead_part), and, for the
    digest, an account gone from this computer or a new one found (accounts.wait_lines). Every SEEN_EVERY it notes what runs here (remember_seen), or, once Claude Code
    restarted (claude_restarted), starts it again the same way. It never raises."""
    def restarted(what: str) -> str:
        done = restart(config, SLEPT_PROMPT, reopen=True)
        post_restart(config, what, done)
        return f"urgent: this computer {what}; " + ("; ".join(done) if done else
                                                    "every helper here still runs its wait")

    def check(waited: dict) -> list[str]:
        lines: list[str] = []
        try:
            now, held = time.time(), waited.setdefault("capacity", {})
            if gap := slept(held.setdefault("clock", {})):
                lines.append(restarted(restart_what(gap)))
            if "at" not in held:  # the first poll: the checks start one interval later, never in a short wait
                held["at"], held["seen_at"] = now, now - SEEN_EVERY + CHECK_EVERY
                return lines
            if now - float(held["at"]) < CHECK_EVERY:
                return lines
            held["at"] = now
            if held.get("account_for") != os.environ.get(cli.CLAUDE_SESSION_ENV, "once"):
                held["account_for"] = os.environ.get(cli.CLAUDE_SESSION_ENV, "once")
                if line := account_line(config, name):
                    lines.append(line)
            if limited(config):
                start_follower(config)
                lines += [f"urgent: {line}" for line in wake_due(config, now)]
            from colony import hosting  # replies to open requests, and the ones no host took fall back here

            lines += hosting.check_pending(config, now=now)
            lines += service_lines(config, held, now)
            lines += machine_line(config, held, name, now)
            from colony import accounts, forecast  # warnings ahead of a reset; accounts gone, signed out or new

            lines += forecast.lead_part(config, held.setdefault("forecast", {}), now)
            for line in accounts.wait_lines(config, held.setdefault("accounts", {}), now):
                waited.setdefault("pending", []).append([line, False])  # it can wait for the digest
            if now - float(held.get("seen_at") or 0) >= SEEN_EVERY:
                held["seen_at"] = now
                found = cli.running_sessions(config)
                if claude_restarted(config, held, found):
                    lines.append(restarted("saw Claude Code restart"))
                elif not held.get("gone"):  # a listing that lost every session keeps the note until it is sure
                    remember_seen(config, found)
        except Exception as e:  # a capacity check never stops a wait
            print(f"{cli.NAME} wait: the capacity check failed: {e}", file=sys.stderr)
        return lines
    return check


# The commands


def gb(value: float | None) -> str:
    """A size in GB for a line, or "unknown"."""
    return "unknown" if value is None else f"{value:.1f} GB"


def show(config: dict, args) -> int:
    """`colony capacity [--json]`: this computer's readings and what it runs at once, each account's room, with how
    old its reading is, its helpers and its forecast (forecast.summary), the accounts kept for a live lead, the
    sessions waiting for a limit to reset, and the locks held. It takes a live reading first, and keeps it."""
    from colony import presence

    try:
        alive, _, note = presence.everyone(config)
    except (cli.ColonyError, OSError, ValueError, KeyError) as e:
        alive, note = [], f"GitHub was not read, so only this computer's helpers count: {e}"
    here = cli.running_sessions(config)
    room = limits(config, running=len(local_helpers(config, here)))
    pool = policy(config)
    counts = busy(config, alive, here)
    try:
        order, last = cli.person_accounts(config, cli.person_of(config, args))
        names = list(dict.fromkeys([*order, *last]))
    except cli.ColonyError:
        names = list(config["accounts"])
    now = datetime.now(timezone.utc)
    cli.refresh_usage([config["accounts"][name]["config_dir"] for name in names])
    from colony import forecast

    forecast.record_all(config, counts, names)
    kept = {} if pool.share_lead_accounts else lead_accounts(config, alive)
    accounts = [{"name": name, "room": cli.room_text(name, config["accounts"][name]["config_dir"]).split(": ", 1)[1],
                 "standing": judge(config, name, now, pool)[2].split(": ", 1)[1], "helpers": sorted(counts[name]),
                 "max_busy": cap(config, name, pool), "reserved": name in pool.reserve,
                 "kept_for": kept.get(name, []), "read_seconds_ago": reading_age(config, name),
                 "billing": billing(config, name), "billing_text": billing_text(config, name),
                 "forecast": forecast.summary(config, name)} for name in names]
    waiting = limited(config)
    held = {name: found for name in lock_names() if (found := holders(name))}
    limit, queued = load_limit(config, room["cores"]), load_queue()
    hosts = [h for h in presence.hosts(alive) if h.computer != presence.computer()]  # this one shows above
    if args.json:
        print(json.dumps({"machine": room, "accounts": accounts, "limited": waiting, "locks": held,
                          "load_limit": limit, "load_queue": queued,
                          "hosts": [{"computer": h.computer, "person": h.person, "at": h.at, **h.host} for h in hosts],
                          "policy": {**asdict(pool), "reserve": sorted(pool.reserve)}}, default=str))
        return 0
    if note:
        print(note, file=sys.stderr)
    load = "unknown" if room["load"] is None else f"{room['load']:.1f}"
    print(f"This computer: {room['cores']} cores, load {load}; memory {gb(room['memory_gb'])}, "
          f"{gb(room['free_memory_gb'])} free; disk {gb(room['free_disk_gb'])} free.")
    print(f"At once: {room['helpers']} helpers ({room['running']} running, {room['open_now']} more now), "
          f"{room['tests']} test runs, {room['builds']} builds.")
    print(f"Busy: {'; '.join(room['why'])}." if room["busy"] else "Busy: no.")
    print(f"Load limit: {limit:.1f}, [machine] busy_load {machine_policy(config).busy_load:g} a core on "
          f"{room['cores']} cores: past it, no new helper or batch check starts.")
    print(f"Waiting for room, first in line first: {describe_holders(queued)}." if queued
          else "Waiting for room: nothing.")
    if hosts:
        print("Hosts, other computers `colony host` keeps reporting; an account's helpers count on every computer:")
        for host in sorted(hosts, key=lambda h: h.name):
            print(presence.describe_host(host, time.time()))
    order = {"pace": "of the most weekly room an hour until each reset", "reset": "of the soonest weekly reset"}
    print(f"Accounts, in the order {order.get(pool.order, 'listed')}:")
    for account in accounts:
        if account["reserved"]:
            print(f"- {account['name']}: reserved, used only with --account. {account['room']}; "
                  f"{account['billing_text']}.")
            continue
        kept_for = (f" Shared with {' and '.join(account['kept_for'])}, its own account: helpers open here in its turn, "
                    f"at most {lead_cap(config, account['name'], pool)} at once, and only while the lead keeps its room."
                    if account["kept_for"] else "")
        print(f"- {account['name']}: {account['room']}; {account['billing_text']}; helpers "
              f"{len(account['helpers'])} of {account['max_busy']}"
              + (f" ({', '.join(account['helpers'])})" if account["helpers"] else "") + f". {account['standing']}."
              + kept_for + f" Forecast: {account['forecast']}.")
    for name, record in waiting.items():
        when = record.get("resets_at")
        at = datetime.fromtimestamp(when, timezone.utc).strftime("%a %H:%M UTC") if isinstance(when, (int, float)) \
            else "an unknown time"
        print(f"Waits for a reset: {name} on {record.get('account')}, at {at}.")
    for name, found in held.items():
        print(f"Lock {name}: {describe_holders(found)}.")
    return 0


def check_services(config: dict, args) -> int:
    """`colony services [--json]`: run every service check now, and print each pass or fail with how to fix it.
    Returns 1 when one fails. It prints no command's output, which could hold a token."""
    results = run_services(config, services(config))
    if args.json:
        print(json.dumps([{"name": s.name, "ok": ok, "why": why, "fix": s.fix} for s, ok, why in results]))
    else:
        for service, ok, why in results:
            print(f"pass: {service.name}" if ok else
                  f"fail: {service.name}: {why}." + (f" To fix it: {service.fix}." if service.fix else ""))
    return 1 if any(not ok for _, ok, _ in results) else 0


def wake_command(config: dict, args) -> int:
    """`colony wake [--after-sleep] [--follow] [--dry-run]`: wake the sessions on this computer whose usage limit reset,
    and the idle helpers whose wait stopped; --after-sleep also opens again the leads and background helpers that
    stopped running. --follow keeps doing it every FOLLOW_EVERY seconds, and after a sleep, until no session waits for
    a reset; one runs per project on this computer. A dry run, --follow or not, prints one pass and changes nothing."""
    if not args.follow or args.dry_run:
        prompt = SLEPT_PROMPT if args.after_sleep else STOPPED_PROMPT
        lines = wake_due(config, dry_run=args.dry_run) + restart(config, prompt, args.after_sleep, args.dry_run)
        print("\n".join(lines) or "Nothing to wake: every helper here runs its wait, and no limit waits to reset.")
        return 0
    path = state(config["project"]["name"], "follower").with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle, portable.lock(handle, block=False) as got:
        if not got:
            print(f"Another `{cli.NAME} wake --follow` runs for {config['project']['name']} on this computer.")
            return 0
        clock: dict = {}
        slept(clock)
        while limited(config):
            lines = wake_due(config)
            if slept(clock):
                lines += restart(config, SLEPT_PROMPT, reopen=True)
            for line in lines:
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}", flush=True)
            if limited(config):
                SLEEP(FOLLOW_EVERY)
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `capacity`, `services`, `lock`, `wake`, and the helpers' later waves."""
    p = sub.add_parser("capacity", help="this computer's room for helpers, test runs and builds, each account's room "
                                        "and helpers, limits waiting to reset, and locks held")
    p.add_argument("--person", help="whose accounts to list")
    p.add_argument("--json", action="store_true", help="print one JSON object")
    p.set_defaults(run=show)
    p = sub.add_parser("services", help="check the sign-in and limits of every service the team relies on")
    p.add_argument("--json", action="store_true", help="print one JSON list")
    p.set_defaults(run=check_services)
    p = sub.add_parser("lock", help="run a command while holding a named lock on this computer, such as one test "
                                    "database or one port")
    p.add_argument("name", nargs="?", help="the lock's name, such as test-db; tests and builds take this computer's "
                                           "runs at once as their slots")
    lock_flags(p)
    p.add_argument("--list", action="store_true", help="name every held lock and who holds it")
    p.add_argument("argv", nargs=argparse.REMAINDER, metavar="command", help="the command, after --")
    p.set_defaults(run=lock_command)
    p = sub.add_parser("wake", help="wake the sessions whose usage limit reset, and start again the helpers whose wait "
                                    "or session stopped")
    p.add_argument("--follow", action="store_true", help="keep doing it, and after a sleep, until no limit waits")
    p.add_argument("--after-sleep", action="store_true", help="also open again the background helpers that ran here "
                                                              "before the computer slept and no longer run")
    p.add_argument("--dry-run", action="store_true", help="say what it would do, and do nothing")
    p.set_defaults(run=wake_command)
    p = sub.add_parser("open-later", help="the later waves of `colony helpers <n> --open`, which it starts in the "
                                          "background")
    p.add_argument("count", type=int)
    p.add_argument("--taken", default="")
    p.add_argument("--lead", help="the lead these helpers belong to, whose stop or finished group cancels the waves")
    p.add_argument("--asked", type=int, default=0, help="how many helpers the lead asked for in all: once it has "
                                                        "that many live, the waves end")
    p.add_argument("--person")
    p.add_argument("--account")
    p.add_argument("--here-only", action="store_true", help="open on this computer alone, never through a host's "
                                                            "open request: the fallback for a request no host answered")
    p.add_argument("--on", metavar="COMPUTER", help="open on this computer alone, by its name, at its next free slot")
    p.add_argument("--name", help="the helper's name, which `colony open <name> --queue` keeps")
    p.add_argument("--queue", action="store_true", help="wait for a free slot however long, while the lead lives")
    p.set_defaults(run=open_later, dry_run=False, here=False)
    p = sub.add_parser("waves", help="list this lead's queued `colony helpers --open` waves on this computer, and "
                                     "cancel them with --cancel")
    p.add_argument("--cancel", action="store_true", help="cancel them: each quits before its next wave, and one an "
                                                         "older Colony started ends at once")
    p.add_argument("--all", action="store_true", help="every lead's waves, not only this lead's")
    p.set_defaults(run=waves_command)
