"""Tests for capacity: the account pool's policy, helpers in waves under each account's cap, waking a session when
its usage limit resets, service checks, the account a session really runs on, this computer's limits, named locks,
and starting again what stopped while the computer slept."""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import REAL_READ_LOAD, stub_path
from colony import capacity, cli, guards, hosting, portable, presence, wait

CONFIG = """
[project]
name = "demo"
repo = "acme/demo"
base = "main"
worktrees = "~/trees"
checks = "make check"
[accounts.main]
config_dir = "~/main"
person = "ana"
[accounts.team]
config_dir = "~/team"
person = "ana"
[accounts.spare]
config_dir = "~/spare"
person = "ana"
[people.ana]
accounts = ["main", "team", "spare"]
[roles]
lead = { model = "m", effort = "high" }
builder = { model = "m", effort = "medium" }
reviewer = { model = "m", effort = "high" }
walker = { model = "m", effort = "medium" }
fixer = { model = "m", effort = "medium" }
[gate]
rubric = ["bugs"]
max_rounds = 3
walk = false
[budget]
provider_dollars = 0
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary HOME with the three account folders, a PATH with a stub folder and no real claude or gh."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", stub_path(tmp_path / "bin"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    for name in ("main", "team", "spare"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def host(home, monkeypatch):
    """A git repo with this file's config, run from inside it."""
    repo = home / "host"
    (repo / ".colony").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".colony" / "colony.toml").write_text(CONFIG)
    monkeypatch.chdir(repo)
    return repo


def load(extra: str = "") -> dict:
    """The config, with `extra` TOML added at its end."""
    path = Path.cwd() / ".colony" / "colony.toml"
    path.write_text(CONFIG + extra)
    return cli.load_config(path)


def usage(folder: Path, five=None, week=None, five_resets_in=timedelta(hours=2), week_resets_in=timedelta(days=3)):
    """Save a usage reading in an account folder, as Claude Code does."""
    now = datetime.now(timezone.utc)
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resets_at": (now + five_resets_in).isoformat()}
    if week is not None:
        windows["seven_day"] = {"utilization": week, "resets_at": (now + week_resets_in).isoformat()}
    (folder / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {"utilization": windows}}))


def stub(home: Path, name: str, body: str) -> Path:
    """A fake command on PATH, a shell script; returns its log file, which `$LOG` names."""
    folder = home / "bin"
    folder.mkdir(exist_ok=True)
    log = folder / f"{name}.log"
    (folder / name).write_text(f'#!/bin/sh\nLOG="{log}"\n{body}\n')
    (folder / name).chmod(0o755)
    return log


# 5. The account pool's policy


def test_the_pool_takes_the_most_weekly_room_an_hour_by_default_and_the_other_orders_when_asked(host):
    """The person's call: rank accounts by the weekly room left over the hours until the reset, a soft pace to use
    it at, so an account with the same room resetting sooner goes first, and one with much more room left goes before
    one that resets sooner with little."""
    usage(host.parent / "main", five=10, week=10, week_resets_in=timedelta(days=6))
    usage(host.parent / "team", five=10, week=10, week_resets_in=timedelta(hours=5))
    assert cli.pick(load(), "ana")[0] == "team"  # the same room, in 5 hours: the most to use each hour
    assert cli.pick(load('[pool]\norder = "listed"\n'), "ana")[0] == "main"
    usage(host.parent / "team", five=10, week=90, week_resets_in=timedelta(days=1))  # 10% in a day: 0.4% an hour
    usage(host.parent / "main", five=10, week=10, week_resets_in=timedelta(days=2))  # 90% in 2 days: 1.9% an hour
    name, _, why = cli.pick(load(), "ana")
    assert name == "main" and "90% left, 1.9% an hour to use until then" in why, why
    assert cli.pick(load('[pool]\norder = "reset"\n'), "ana")[0] == "team"  # the soonest reset, whatever is left


def test_the_weekly_pace_is_the_room_left_over_the_hours_to_the_reset(host):
    now = datetime.now(timezone.utc)
    assert capacity.weekly_pace(96, now + timedelta(days=4), now) == pytest.approx(1.0)
    assert capacity.weekly_pace(30, now + timedelta(minutes=10), now) == 30  # at least one hour
    assert capacity.weekly_pace(100, None, now) == pytest.approx(100 / 168)  # no week running yet: all 7 days ahead


def test_the_pools_thresholds_decide_when_a_session_switches_account(host):
    usage(host.parent / "main", five=75, week=10, five_resets_in=timedelta(minutes=30))
    usage(host.parent / "team", five=10, week=10)
    assert cli.pick(load('[pool]\norder = "listed"\n'), "ana")[0] == "main"
    assert cli.pick(load('[pool]\norder = "listed"\nout_at = 70\n'), "ana")[0] == "team"


def test_a_reserved_account_is_never_picked_but_still_opens_when_named(host):
    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=0, week=0)
    usage(host.parent / "spare", five=0, week=0, week_resets_in=timedelta(hours=1))  # the soonest reset
    config = load('[pool]\nreserve = ["spare"]\n')
    assert cli.pick(config, "ana")[0] != "spare"
    assert cli.pick_with_room(config, "ana", skip={"main", "team"}) is None
    named = argparse.Namespace(account="spare", person="ana")
    assert cli.choose_account_why(config, named)[:2] == ("spare", str(host.parent / "spare"))
    with pytest.raises(cli.ColonyError, match="reserve"):
        cli.pick(load('[pool]\nreserve = ["main", "team", "spare"]\n'), "ana")


@pytest.mark.parametrize("table, message", [
    ('order = "random"', 'order is "pace", "reset" or "listed"'),
    ('reserve = ["nobody"]', "reserve names 'nobody'"),
    ("max_busy = 0", "max_busy is a whole number"),
    ("out_at = 120", "out_at is a number from 1 to 100"),
    ("drain = true", "no key 'drain'"),
])
def test_a_wrong_pool_setting_is_named_in_one_line(host, table, message):
    with pytest.raises(cli.ColonyError, match=message):
        capacity.policy(load(f"[pool]\n{table}\n"))


def test_an_account_whose_usage_command_prints_its_windows_is_judged_like_any_other(home):
    reading = {"five_hour": {"utilization": 99, "resets_at": (datetime.now(timezone.utc) + timedelta(hours=1))
                             .isoformat()}}
    script = home / "usage.py"
    script.write_text(f"import json\nprint(json.dumps({reading!r}))\n")
    config = {"accounts": {"other": {"config_dir": str(home / "team"), "person": "ana", "provider": "other",
                                     "usage_command": f"{Path(sys.executable).as_posix()} {script.as_posix()}"},
                           "main": {"config_dir": str(home / "main"), "person": "ana"}},
              "people": {"ana": {"accounts": ["other", "main"]}}}
    capacity._readings.clear()
    tier, _, why = capacity.judge(config, "other", datetime.now(timezone.utc))
    assert tier == 2 and "out of 5-hour room" in why
    assert cli.pick(config, "ana")[0] == "main"


# 6. Helpers in waves, each account under its cap


def running(name: str, folder: Path, kind="background", state="idle", session="s-1", **more) -> dict:
    """One session as `claude agents --json` lists it, with the folder cli.running_sessions adds."""
    return {"id": name[-1], "name": f"demo-{name}", "kind": kind, "state": state, "sessionId": session,
            "config_dir": str(folder), "cwd": str(folder), **more}


def personal_limits(text: str) -> None:
    """A personal profile with these settings, the one a session's commands read (profile.limit)."""
    from colony import profile

    (profile.config_home() / profile.PERSONAL_FILE).parent.mkdir(parents=True, exist_ok=True)
    (profile.config_home() / profile.PERSONAL_FILE).write_text(text)


def test_a_profiles_busy_cap_and_machine_limits_bind_colonys_own_commands_the_stricter_wins(host):
    """Regression: pool.max_busy and the machine limits in a profile only became sentences in a lead's prompt, while
    placement and the computer's limits read colony.toml alone, so `colony helpers 6 --open` placed three per account
    when the orders said two. The commands now take the stricter of the two; a key no profile sets changes nothing."""
    config = load()
    assert capacity.policy(config).max_busy == 3 and capacity.machine_policy(config).max_tests is None
    personal_limits("[pool]\nmax_busy = 2\n[machine]\nmax_helpers = 1\nmax_tests = 1\nbusy_load = 0.5\n")
    config = load()
    assert capacity.policy(config).max_busy == 2 and capacity.cap(config, "main", capacity.policy(config)) == 2
    machine = capacity.machine_policy(config)
    assert (machine.max_helpers, machine.max_tests, machine.busy_load) == (1, 1, 0.5)
    config = load("[pool]\nmax_busy = 1\n[machine]\nmax_tests = 3\n")
    assert capacity.policy(config).max_busy == 1  # colony.toml's is the stricter here
    assert capacity.machine_policy(config).max_tests == 1


def test_busy_counts_each_accounts_helpers_here_and_on_other_computers_once(home):
    config = {"project": {"name": "demo"}, "accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"},
                                                        "team": {"config_dir": str(home / "team"), "person": "ana"}}}
    alive = [presence.Status("builder-1", "helper", account="main"), presence.Status("ana-main-lead", "lead",
                                                                                    account="main")]
    here = [running("builder-1", home / "team"), running("builder-2", home / "team"), running("lead", home / "main")]
    counts = capacity.busy(config, alive, here)
    assert counts == {"main": {"builder-1"}, "team": {"builder-2"}}  # builder-1's status names its account


def test_a_helper_opens_on_an_account_under_its_cap(host, monkeypatch):
    for name in ("main", "team", "spare"):
        usage(host.parent / name, week=10)  # a fresh reading, with no 5-hour window to forecast
    config = load('[pool]\nmax_busy = 2\norder = "listed"\n[accounts.main.x]\n'.replace("[accounts.main.x]\n", ""))
    config["accounts"]["team"]["max_busy"] = 1
    args = argparse.Namespace(person="ana", account=None)
    counts = {"main": {"builder-1", "builder-2"}, "team": set(), "spare": set()}
    assert capacity.place(config, args, counts)[0][0] == "team"
    counts["team"].add("builder-3")
    name, _, why = capacity.place(config, args, counts)[0]
    assert name == "spare" and why.endswith("helpers 0 of 2")
    counts["spare"] |= {"builder-4", "builder-5"}
    assert capacity.place(config, args, counts)[0] is None


def bill(folder: Path, kind: str) -> None:
    """Sign an account folder in with a billing type, as Claude Code saves it, keeping its usage reading."""
    path = folder / ".claude.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**state, "oauthAccount": {"emailAddress": "ana@example.com", "billingType": kind}}))


def test_a_helper_opens_on_a_subscription_account_and_never_on_an_api_billed_one_without_the_persons_yes(host):
    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=10, week=10)
    bill(host.parent / "main", "stripe_subscription")
    bill(host.parent / "team", "prepaid")
    bill(host.parent / "spare", "usage_based")
    config = load('[pool]\norder = "listed"\n')
    assert capacity.billing(config, "main") == capacity.SUBSCRIPTION
    assert capacity.billing(config, "team") == capacity.API
    args = argparse.Namespace(person="ana", account=None)
    counts = {"main": set(), "team": set(), "spare": set()}
    assert capacity.place(config, args, counts)[0][0] == "main"
    counts["main"] |= {"builder-1", "builder-2", "builder-3"}  # main is at its cap: only API-billed ones are left
    found, why = capacity.place(config, args, counts)
    assert found is None and "account team is billed at API prices" in why and "api_billing = true" in why
    named = argparse.Namespace(person="ana", account="team")
    assert capacity.place(config, named, counts)[0] is None
    with pytest.raises(cli.ColonyError, match="account team is billed at API prices"):
        capacity.choose_helper_account(config, named)
    config["accounts"]["team"]["api_billing"] = True  # the person's yes for team, and only team
    assert capacity.place(config, args, counts)[0][0] == "team"
    capacity.choose_helper_account(config, named)
    assert named.account == "team"
    assert capacity.billing_text(config, "team") == "billing: API, allowed by api_billing"
    assert capacity.billing_text(config, "spare") == "billing: API, refused for helpers"


def read_ago(folder: Path, seconds: float) -> None:
    """Date an account folder's saved usage reading `seconds` back, as Claude Code's fetchedAtMs says."""
    path = folder / ".claude.json"
    state = json.loads(path.read_text())
    state["cachedUsageUtilization"]["fetchedAtMs"] = (time.time() - seconds) * 1000
    path.write_text(json.dumps(state))


def test_an_account_with_no_reading_or_a_stale_one_takes_no_helper_and_its_cap_holds_either_way(host, monkeypatch,
                                                                                                 capsys):
    """Regression: Colony had no usage reading of one account for 67 hours, still placed 5 helpers on it over its cap
    of 3, and all 5 hit the account's limit together. An account with no reading, or one past [pool] stale_minutes,
    now counts as no room, `colony capacity` says so, and a named account's cap holds with or without a reading."""
    usage(host.parent / "main", five=10, week=10)
    usage(host.parent / "spare", five=0, week=0)
    read_ago(host.parent / "spare", 67 * 3600)  # looks empty, but it is 67 hours old
    config = load('[pool]\norder = "listed"\n')
    args = argparse.Namespace(person="ana", account=None)
    counts = {"main": set(), "team": set(), "spare": set()}
    assert capacity.place(config, args, counts)[0][0] == "main"
    counts["main"] |= {"builder-1", "builder-2", "builder-3"}  # main is at its cap: team has no reading, spare a stale one
    found, why = capacity.place(config, args, counts)
    assert found is None and why.startswith(capacity.NO_READING)
    assert "team: no saved reading, so its room is unknown and it takes no helper" in why
    assert "spare: its last reading is 67 h old, past [pool] stale_minutes (15)" in why and "takes no helper" in why
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(8, 16, 12, 100, 1.0))
    assert capacity.show(config, argparse.Namespace(json=False, person="ana")) == 0
    out = capsys.readouterr().out
    assert "- team: " in out and "no saved reading, so its room is unknown and it takes no helper." in out
    # The cap holds on an account named with --account, which has no reading: a fourth and a fifth helper wait.
    opened = wave_world(monkeypatch, read=False)
    monkeypatch.setattr(cli, "running_sessions", lambda config: [running(name, host.parent / account, session=name)
                                                                 for name, account in opened])
    named = argparse.Namespace(person="ana", account="team", dry_run=False, lead_name="")
    assert capacity.open_wave(config, named, 3, set()) == (3, "")
    assert [account for _, account in opened] == ["team"] * 3
    found, why = capacity.place(config, named, capacity.busy(config, [], cli.running_sessions(config)))
    assert found is None and why == "team runs 3 helpers, its cap of 3 ([accounts.team] max_busy, else [pool] max_busy)"
    assert capacity.open_wave(config, named, 2, set())[0] == 0
    with pytest.raises(cli.ColonyError, match="team runs 3 helpers, its cap of 3 .*: wait for a helper to finish"):
        capacity.choose_helper_account(config, argparse.Namespace(person="ana", account="team"))
    assert len(opened) == 3


def wave_world(monkeypatch, room=10, here=(), read=True):
    """Stand-ins for what a wave reads and does: a fresh usage reading of each account unless `read` is false, no live
    statuses, the running sessions `here`, a computer with `room` helpers to open, and the launches it makes."""
    if read:
        for name in ("main", "team", "spare"):
            usage(Path.cwd().parent / name, five=10, week=10)
    opened = []
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: list(here))
    monkeypatch.setattr(capacity, "limits", lambda config, running=0: {"open_now": room, "why": [], "helpers": 4})
    monkeypatch.setattr(cli, "launch", lambda config, args, name, role, prompt: opened.append((name, args.account))
                        or 0)
    monkeypatch.setattr(cli, "cmux_usable", lambda: True)
    return opened


def test_helpers_open_the_first_wave_now_and_leave_the_rest_to_a_background_run(host, monkeypatch, capsys):
    config = load("[pool]\nwave = 2\nwave_seconds = 90\n")
    opened, spawned = wave_world(monkeypatch), []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    args = argparse.Namespace(count=5, open=True, paste=False, person="ana", account=None, dry_run=False)
    assert cli.helpers(config, args) == 0
    assert [name for name, _ in opened] == ["builder-1", "builder-2"]
    # The background run names the lead it serves, so that lead's stop or finished group cancels it.
    assert spawned[0][2:] == [cli.NAME, "open-later", "3", "--taken", "builder-1,builder-2", "--lead", "ana-lead",
                              "--asked", "5", "--person", "ana"]
    assert "3 more helpers open in 2 later waves, 2 every 90 s" in capsys.readouterr().out


def test_a_dry_run_of_helpers_prints_the_wave_plan_and_starts_nothing(host, monkeypatch, capsys):
    config = load("[pool]\nwave = 2\n")
    wave_world(monkeypatch)
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: pytest.fail("a dry run starts nothing"))
    args = argparse.Namespace(count=3, open=True, paste=False, person="ana", account=None, dry_run=True)
    assert cli.helpers(config, args) == 0
    assert "dry run: 1 more helper open in 1 later wave" in capsys.readouterr().out


def test_each_helper_a_wave_opens_starts_with_its_leads_standing_orders(host, monkeypatch):
    """The profile and boot join: `colony helpers <n> --open` opens each helper with its lead's standing orders for
    helpers in its first prompt, read through profile.py (boot.helper_brief), as `colony open` and `colony join` do.
    A wave once opened helpers with the bare builder prompt."""
    from colony import profile

    config = load()
    (profile.config_home() / profile.PERSONAL_FILE).parent.mkdir(parents=True, exist_ok=True)
    (profile.config_home() / profile.PERSONAL_FILE).write_text('[tests]\nfull_suite = "batch"\n')
    for key, value in ((cli.SESSION_ENV, "lead"), (cli.PERSON_ENV, "ana"), (wait.LEAD_ENV, "ana-main-lead")):
        monkeypatch.setenv(key, value)
    wave_world(monkeypatch)
    prompts = []
    monkeypatch.setattr(cli, "launch", lambda config, args, name, role, prompt: prompts.append((name, prompt)) or 0)
    args = argparse.Namespace(person="ana", account=None, dry_run=False)
    assert capacity.open_wave(config, args, 2, set()) == (2, "")
    assert [name for name, _ in prompts] == ["builder-1", "builder-2"]
    for name, prompt in prompts:
        assert prompt.startswith(f"Run `colony playbook builder`, your part of .colony/playbook.md. You are {name}. "
                                 "Start the wait. Before you change anything on a card, study its files and the pages "
                                 "that decide them. A bug card starts with the diagnosing-bugs skill: reproduce the "
                                 "bug before you edit.\n\n")
        assert "Standing orders for ana's helper" in prompt and "the full suite once per batch" in prompt


def test_a_wave_opens_no_helper_while_the_computer_is_busy(host, monkeypatch):
    config = load()
    opened = wave_world(monkeypatch)
    monkeypatch.setattr(capacity, "limits", lambda config, running=0: {"open_now": 0, "why": ["load 9.0 on 8 cores"],
                                                                       "helpers": 4})
    args = argparse.Namespace(person="ana", account=None, dry_run=False)
    assert capacity.open_wave(config, args, 3, set()) == (0, "this computer is busy (load 9.0 on 8 cores)")
    assert opened == []


def host_world(monkeypatch, here_room, host_free, host_cap=8):
    """A wave's world with one live host, Zerzar, where every account is signed in: this computer has `here_room`
    slots of 4, the host `host_free` of `host_cap`. Each launch picks the computer as cli.launch does
    (hosting.choose), and returns where each helper went, a host's open request posted and counted (planned)."""
    from colony import hosting

    wave_world(monkeypatch, room=here_room)
    zerzar = presence.Status("host-zerzar", "host", person="ana", computer="Zerzar", at=time.time() - 60,
                             host={"open_now": host_free, "max_helpers": host_cap, "cores": 32, "load": 6.2,
                                   "accounts": [{"name": name} for name in ("main", "team", "spare")]})
    monkeypatch.setattr(presence, "everyone", lambda config: ([zerzar], [], ""))
    monkeypatch.setattr(presence, "computer", lambda: "Macs-Laptop")
    monkeypatch.setattr(hosting, "local_room", lambda config: (here_room, 4, 4.0))
    monkeypatch.setattr(hosting, "post", lambda config, text: None)
    hosting.planned.clear()
    went = []

    def launch(config, args, name, role, prompt):
        found = hosting.choose(config, args, args.account, [zerzar])
        if found is not None:
            hosting.request_open(config, args, found, name, role, name, prompt)
        went.append((name, found.computer if found is not None else "here"))
        return 0
    monkeypatch.setattr(cli, "launch", launch)
    return went


def test_every_wave_a_queued_one_too_sends_its_helpers_to_a_host_while_this_computer_is_busy(host, monkeypatch):
    """Bench run 2026-12-02-6: the Mac ran at load 73 on 18 cores, at its 4-helper cap, while Zerzar showed 4 of 8
    helpers, and the later waves of `colony helpers --open` waited in the Mac's queue, since a queued wave never
    asked a host. Every wave now sends each helper to the computer with the most room."""
    config = load()
    went = host_world(monkeypatch, here_room=0, host_free=4)
    live = argparse.Namespace(person="ana", account=None, dry_run=False)
    assert capacity.open_wave(config, live, 2, set()) == (2, "")
    queued = argparse.Namespace(person="ana", account=None, dry_run=False, wave_key="4321")  # as open_later runs
    assert capacity.open_wave(config, queued, 2, set()) == (2, "")
    assert [where for _, where in went] == ["Zerzar"] * 4
    assert capacity.open_wave(config, queued, 1, set())[0] == 0  # the 4 sent fill Zerzar until its next status


def test_a_wave_spreads_its_helpers_by_each_computers_share_of_free_slots(host, monkeypatch):
    """Two free of this computer's 4 is half free, as 4 of Zerzar's 8 is: the lower load per core takes the next
    helper. The ones a wave opens here count before this computer's reading shows them, so it never opens more here
    than its own slots, as the 2026-12-01 trace did with 8 helpers on room for 4."""
    config = load()
    went = host_world(monkeypatch, here_room=2, host_free=4)
    args = argparse.Namespace(person="ana", account=None, dry_run=False)
    assert capacity.open_wave(config, args, 6, set())[0] == 6
    assert sorted(where for _, where in went) == ["Zerzar"] * 4 + ["here"] * 2


def test_3637_helpers_open_on_the_preferred_host_and_never_past_this_computers_cap(host, monkeypatch, capsys):
    """Card #3637, 2026-12-06: `colony helpers --open` on Macs-Laptop opened its helpers there, 6 of its 3, while
    Zerzar showed 6 of 20. Serdar's `[pool] prefer_hosts = ["Zerzar"]` in colony.local.toml now sends all 3 to
    Zerzar while it has room. With Zerzar down, the Mac opens only up to its own slots and queues the rest, and with no
    slot here and no host that takes the account, the wave stops rather than open past the Mac's cap."""
    from colony import hosting

    (host / ".colony" / "colony.local.toml").write_text('[pool]\nprefer_hosts = ["Zerzar"]\n')
    config = load()
    assert capacity.policy(config).prefer_hosts == ("Zerzar",)
    spawned = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    went = host_world(monkeypatch, here_room=3, host_free=14, host_cap=20)  # without the preference the Mac wins
    asked = argparse.Namespace(count=3, open=True, paste=False, person="ana", account=None, dry_run=False)
    assert cli.helpers(config, asked) == 0
    assert [where for _, where in went] == ["Zerzar"] * 3 and spawned == []

    went = host_world(monkeypatch, here_room=2, host_free=14, host_cap=20)
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))  # Zerzar is down

    def launch(config, args, name, role, prompt):
        found = hosting.choose(config, args, args.account)
        went.append((name, found.computer if found is not None else "here"))
        return 0
    monkeypatch.setattr(cli, "launch", launch)
    assert cli.helpers(config, asked) == 0
    assert [where for _, where in went] == ["here"] * 2  # the Mac's 2 free slots, no more
    assert spawned[0][3:5] == ["open-later", "1"]  # the third waits for a slot

    went = host_world(monkeypatch, here_room=0, host_free=14, host_cap=20)
    zerzar = presence.everyone(config)[0][0]
    zerzar.host["accounts"] = [{"name": "other"}]  # live with room, but none of these accounts is signed in there
    monkeypatch.setattr(capacity, "limits", lambda config, running=0: {"open_now": 0, "why": [], "helpers": 3})
    opened, why = capacity.open_wave(config, argparse.Namespace(person="ana", account=None, dry_run=False), 3, set())
    assert opened == 0 and went == [] and why.startswith("this computer has no slot")


def test_the_fallback_for_an_unanswered_request_opens_here_alone_and_posts_no_request(host, monkeypatch):
    """A queued wave now asks a host, so the fallback for a request no host answered (hosting.check_pending) runs
    `open-later --here-only`: it counts only this computer's slots and never asks a host, so it never loops."""
    config = load()
    went = host_world(monkeypatch, here_room=0, host_free=4)
    parsed = cli.build_parser().parse_args(["open-later", "1", "--here-only"])
    assert parsed.here_only and not parsed.here
    fallback = argparse.Namespace(person="ana", account=None, dry_run=False, here_only=True, wave_key="99")
    assert capacity.open_wave(config, fallback, 1, set()) == (0, "this computer runs its most helpers, 4")
    assert went == []
    went = host_world(monkeypatch, here_room=1, host_free=4)
    from colony import hosting

    assert capacity.open_wave(config, fallback, 1, set())[0] == 1 and hosting.planned == {}  # opened here, no request
    assert went == [("builder-1", "here")]


def test_a_queued_open_for_a_full_computer_opens_there_once_a_slot_frees_and_never_on_another_host(host, monkeypatch):
    """Card #2925 needed the Mac, which sat at its 4-helper cap, and `colony helpers --open` queued it on Zerzar, the
    host with the most room. A wave pinned with `--on <computer>` counts that computer's slots alone: it waits while
    the computer is full, opens there once one of its helpers stops, and never sends the helper to another host."""
    from colony import hosting

    config = load()
    went = host_world(monkeypatch, here_room=0, host_free=4)  # the Mac is full, Zerzar has room
    monkeypatch.setattr(hosting, "await_reply", lambda config, data: 0)
    mac = argparse.Namespace(person="ana", account=None, dry_run=False, wave_key="7", on="Macs-Laptop", queue=True,
                             names=["wbench-17"])
    assert capacity.open_wave(config, mac, 1, set()) == (0, "this computer runs its most helpers, 4")
    assert went == []  # never Zerzar
    went = host_world(monkeypatch, here_room=1, host_free=4)  # one of the Mac's helpers stopped
    assert capacity.open_wave(config, mac, 1, set()) == (1, "")
    assert went == [("wbench-17", "here")] and hosting.planned == {}  # under its own name, with no host request

    went = host_world(monkeypatch, here_room=4, host_free=0)  # now pinned to Zerzar, which is full
    zerzar = presence.everyone(config)[0][0]
    monkeypatch.setattr(hosting, "await_reply", lambda config, data: 0)
    pinned = argparse.Namespace(person="ana", account=None, dry_run=False, wave_key="8", on="Zerzar", queue=True)
    assert capacity.open_wave(config, pinned, 1, set()) == (0, "Zerzar runs its most helpers")
    assert went == []  # never here, though this computer has room
    zerzar.host["open_now"] = 1  # one of Zerzar's helpers stopped
    assert capacity.open_wave(config, pinned, 1, set()) == (1, "") and went == [("builder-1", "Zerzar")]


def test_colony_open_queue_leaves_a_full_computers_helper_to_a_pinned_queue_that_waits_on(host, monkeypatch, capsys):
    """`colony open <name> --on <computer> --queue` on a full computer no longer refuses: it starts a background
    open-later run that keeps the name and the computer, and that run never gives up while its lead lives."""
    config = load()
    host_world(monkeypatch, here_room=0, host_free=4)
    spawned = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    monkeypatch.setattr(capacity, "refuse_past_room", lambda *a: (_ for _ in ()).throw(cli.ColonyError("full")))
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    args = cli.build_parser().parse_args(["open", "wbench-17", "--on", "Macs-Laptop", "--queue", "--person", "ana"])
    assert cli.open_builder(config, args) == 0
    assert spawned[0][2:] == [cli.NAME, "open-later", "1", "--name", "wbench-17", "--lead", "ana-web-lead", "--queue",
                              "--on", "Macs-Laptop", "--person", "ana"]
    assert "wbench-17 waits for Macs-Laptop's free slot" in capsys.readouterr().out
    later = cli.build_parser().parse_args(spawned[0][3:])
    assert (later.name, later.on, later.queue) == ("wbench-17", "Macs-Laptop", True)
    helpers = cli.build_parser().parse_args(["helpers", "2", "--open", "--on", "Macs-Laptop", "--queue"])
    assert (helpers.on, helpers.queue) == ("Macs-Laptop", True)
    rounds, clock, posted = [0, 0, 0, 1], [1000.0], []  # full for two hours, then a slot frees
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: clock.__setitem__(0, clock[0] + capacity.WAVE_PATIENCE))
    monkeypatch.setattr(capacity.time, "time", lambda: clock[0])
    monkeypatch.setattr(capacity, "wave_ended", lambda config, lead: "")
    monkeypatch.setattr(capacity, "open_wave", lambda config, args, count, taken: (
        rounds.pop(0), "" if not rounds else "this computer runs its most helpers, 4"))
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: posted.append(sentence) or 0)
    assert capacity.open_later(config, later) == 0 and rounds == [] and posted == []


def test_the_later_waves_open_the_rest_and_give_up_with_a_line_when_no_room_comes(host, monkeypatch):
    config = load("[pool]\nwave = 2\n")
    waves, posted, clock = [2, 1], [], [1000.0]
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(capacity.time, "time", lambda: clock[0])
    monkeypatch.setattr(capacity, "open_wave", lambda config, args, count, taken: (min(count, waves.pop(0)), "")
                        if waves else (0, "every account is at its cap of busy helpers"))
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: posted.append(sentence) or 0)
    args = argparse.Namespace(count=3, taken="builder-1", person="ana", account=None)
    assert capacity.open_later(config, args) == 0 and posted == []
    waves.clear()
    assert capacity.open_later(config, argparse.Namespace(count=2, taken="", person="ana", account=None)) == 1
    assert posted == ["urgent: 2 helpers did not open in 60 minutes: every account is at its cap of busy helpers"]
    assert capacity.waves(config) == {}  # each run forgets itself when it ends


def test_freed_slots_go_to_the_queued_waves_in_turn_with_each_leads_fair_share(host, monkeypatch, capsys):
    """One lead's wave once waited 149 minutes while other leads took each freed slot: a slot went to whichever
    lead asked first. Now the waves queue in order, and one that just opened a helper goes to the back."""
    config = load("[pool]\nwave = 3\n")
    opened, clock, free = wave_world(monkeypatch), [1000.0], [1]
    monkeypatch.setattr(capacity.time, "time", lambda: clock[0])
    monkeypatch.setattr(capacity, "open_later_processes", lambda: {101: "open-later", 102: "open-later"})
    monkeypatch.setattr(capacity, "account_room", lambda config, args, counts, kept: free[0])
    capacity.note_wave(config, "ana-web-lead", 3, pid=101)
    clock[0] += 60
    capacity.note_wave(config, "ana-api-lead", 3, pid=102)

    def wave(key: str, lead: str) -> tuple[int, str]:
        args = argparse.Namespace(person="ana", account=None, dry_run=False, lead_name=lead, wave_key=key)
        return capacity.open_wave(config, args, 3, set())

    given = []
    for _ in range(4):  # one slot frees at a time, and the newcomer and the later-queued wave always ask first
        clock[0] += 60
        free[0] = 1
        for key, lead in ((None, "ana-new-lead"), ("102", "ana-api-lead"), ("101", "ana-web-lead")):
            if not free[0]:  # the slot is taken: every account is at its cap again, and place refuses
                break
            count, why = wave(key, lead)
            if count:
                given.append(lead)
                free[0] -= count
                capacity.note_wave(config, lead, 2, pid=int(key), served=True)
            else:
                assert why.startswith(f"{capacity.TURN}: 1 free slot goes to the ") and why.endswith(" ahead")
    assert given == ["ana-web-lead", "ana-api-lead", "ana-web-lead", "ana-api-lead"]  # in turn, never the newcomer
    assert len(opened) == 4

    free[0] = 4  # four slots free at once with two leads waiting: two each, though a wave opens three
    assert capacity.share(config, "101", "ana-web-lead", 4) == (2, 0)
    assert capacity.share(config, "102", "ana-api-lead", 4) == (2, 1)
    capacity.note_wave(config, "ana-web-lead", 2, pid=101, stuck=True)  # its own accounts took none: it keeps none
    assert capacity.share(config, "102", "ana-api-lead", 4) == (4, 0)

    monkeypatch.setenv(wait.LEAD_ENV, "ana-api-lead")
    assert capacity.waves_command(config, argparse.Namespace(cancel=False, all=True)) == 0
    shown = capsys.readouterr().out
    assert "pid 101 for ana-web-lead: 2 helpers left, queued, place 1 of 2 for the next free slot" in shown
    assert "pid 102 for ana-api-lead: 2 helpers left, queued, place 2 of 2 for the next free slot" in shown  # last served


def test_a_cancelled_lead_s_queued_wave_quits_before_it_opens_anything(host, monkeypatch, capsys):
    """Three helpers once opened at 09:40 for a lead whose group finished an hour before, when an account's window
    reset: the queued wave knew no lead. Now a cancel for the lead (a stop, or `plan done`) ends it first."""
    config = load("[pool]\nwave = 2\n")
    opened = []
    monkeypatch.setattr(capacity, "open_wave", lambda config, args, count, taken: opened.append(count) or (count, ""))
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: capacity.cancel_waves(config, "ana-web-lead"))
    args = argparse.Namespace(count=3, taken="", lead="ana-web-lead", person="ana", account=None)
    assert capacity.open_later(config, args) == 0
    assert opened == []
    assert "3 queued helpers cancelled: ana-web-lead's waves were cancelled" in capsys.readouterr().out
    assert capacity.waves(config) == {}


def test_helper_names_never_clash_across_leads_on_one_computer(host, monkeypatch):
    """Two leads on one computer once each opened a builder-2: the other lead's builder-2 had no status comment yet,
    and its wait had not polled within two minutes, so the name looked free, and one helper lost its lead's lines."""
    config = load()
    other_lead = [running("builder-2", host.parent / "team", kind="interactive")]  # no status, no wait yet
    assert cli.free_helper(config, [presence.Status("builder-1", "helper", lead="ana-web-lead")], other_lead) == \
        "builder-3"
    # One the other lead opened a minute ago, whose session `claude agents` doesn't list yet, is taken too.
    capacity.remember_opened(config, "builder-3", "builder", "team", "ana", "ana-api-lead")
    assert cli.free_helper(config, [presence.Status("builder-1", "helper")], other_lead) == "builder-4"
    # And so is a name whose wait polled ten minutes ago, within the time a status counts as alive.
    wait.write_json(wait.state_path("demo", "builder-4"), {"polled_at": time.time() - 600})
    assert cli.free_helper(config, [presence.Status("builder-1", "helper")], other_lead) == "builder-5"


def test_helper_names_never_clash_across_people_and_computers_while_a_stale_status_holds_the_name(host):
    """Ben's engine lead and Pat's lessons lead each ran a builder-4 on two computers: the first one's status
    comment had gone stale while it still ran, so the name looked free to the other computer, and a helper missed its
    lead's lines three times in one day. A helper's status holds its name for HELPER_NAME_HELD, live or gone."""
    config, now = load(), time.time()
    gone = [presence.Status("builder-1", "helper", "ben", "ben-engine-lead", computer="bens-mac",
                            at=now - 40 * 60),  # stale for 25 minutes, and on another computer
            presence.Status("builder-2", "helper", "ben", "ben-engine-lead", at=now - 2 * 86400),  # long gone
            presence.Status("ana-web-lead", "lead", "ana", at=now - 40 * 60)]
    assert cli.free_helper(config, [], [], gone) == "builder-2"
    alive = [presence.Status("builder-2", "helper", "pat", "pat-site-lead", computer="pats-mac", at=now)]
    assert cli.free_helper(config, alive, [], gone) == "builder-3"


def test_a_helper_name_a_live_host_on_another_computer_lists_is_never_named_again(host):
    """Puffin's bench run 6: Zerzar's builder-2 had no status this computer could read, though Zerzar's host status
    listed it running there, and a new helper here was named builder-2 too. The pick reads every live host's helpers."""
    config, now = load(), time.time()
    zerzar = presence.Status("host-zerzar", "host", "serdar", computer="Zerzar", at=now,
                             host={"helpers": ["builder-1", "builder-2"], "max_helpers": 8})
    assert cli.free_helper(config, [zerzar], []) == "builder-3"
    stale = presence.Status("host-zerzar", "host", "serdar", computer="Zerzar", at=now - 40 * 60,
                            host={"helpers": ["builder-1", "builder-2"]})
    assert cli.free_helper(config, [], [], [stale]) == "builder-1"  # a gone host's list holds no name



def test_4264_a_name_an_open_request_still_waits_on_a_host_for_is_never_named_again(host):
    """#4264: this computer's open request for builder-1 waited on Zerzar, whose helper had no status and no place in
    Zerzar's listing yet, and the next open here named builder-1 too: two live helpers held one name."""
    config = load()
    wait.write_json(hosting.pending_path(config), {"r1": {"id": "r1", "to": "Zerzar", "name": "builder-1",
                                                          "at": time.time()}})
    assert cli.free_helper(config, [], []) == "builder-2"

def test_cancel_waves_counts_only_that_leads_queued_helpers_and_a_gone_lead_ends_its_wave(host, monkeypatch):
    config = load()
    capacity.note_wave(config, "ana-web-lead", 3, pid=101)
    capacity.note_wave(config, "ana-api-lead", 2, pid=102)
    assert capacity.cancel_waves(config, "ana-web-lead") == 3
    assert capacity.cancel_waves(config, "ana-web-lead") == 0  # once
    assert capacity.wave_ended(config, "ana-web-lead", pid=101).startswith("ana-web-lead's waves were cancelled")
    assert capacity.wave_ended(config, "ana-api-lead", pid=102) == ""  # never polled here: not judged gone
    wait.write_json(wait.state_path("demo", "ana-api-lead"), {"polled_at": 1000.0})
    assert capacity.wave_ended(config, "ana-api-lead", pid=102, now=1000.0 + presence.STATUS_STALE) == (
        "ana-api-lead is gone: its wait last polled 15 minutes ago")
    assert capacity.wave_ended(config, "ana-api-lead", pid=102, now=1060.0) == ""


def test_colony_waves_lists_and_cancels_only_this_leads_waves_and_ends_an_older_unnoted_run(host, monkeypatch,
                                                                                               capsys):
    """A wave an older Colony started never noted itself, so once its lead was gone it could only be ended by hand."""
    config = load()
    capacity.note_wave(config, "ana-web-lead", 3, pid=101)
    capacity.note_wave(config, "ana-api-lead", 2, pid=102)
    capacity.note_wave(config, "ana-web-lead", 4, pid=103)  # ended without a word: no process runs for it
    running = {101: "python -m colony open-later 3 --lead ana-web-lead", 102: "python -m colony open-later 2",
               104: "python -m colony open-later 5 --taken builder-1"}
    monkeypatch.setattr(capacity, "open_later_processes", lambda: dict(running))
    monkeypatch.setattr(cli, "process_env", lambda pid: {wait.LEAD_ENV: "ana-web-lead"} if pid == 104 else {})
    ended = []
    monkeypatch.setattr(capacity.os, "kill", lambda pid, sig: ended.append((pid, sig)))
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")

    assert capacity.waves_command(config, argparse.Namespace(cancel=False, all=False)) == 0
    shown = capsys.readouterr().out
    assert "pid 101 for ana-web-lead: 3 helpers left, queued" in shown
    assert "pid 104 for ana-web-lead: 5 helpers left, queued by an older Colony: --cancel ends its process" in shown
    assert "pid 102" not in shown and "pid 103" not in shown  # another lead's, and one that ended
    assert set(capacity.waves(config)) == {"101", "102"} and not ended  # listing forgets the ended run, ends none

    assert capacity.waves_command(config, argparse.Namespace(cancel=True, all=False)) == 0
    shown = capsys.readouterr().out
    assert "Cancelled 3 helpers still queued for ana-web-lead." in shown
    assert ended == [(104, capacity.signal.SIGTERM)]  # the older run ends by its one process id
    assert capacity.wave_ended(config, "ana-web-lead", pid=101).startswith("ana-web-lead's waves were cancelled")
    assert capacity.wave_ended(config, "ana-api-lead", pid=102) == ""  # another lead's wave goes on

    assert capacity.waves_command(config, argparse.Namespace(cancel=False, all=True)) == 0
    assert "pid 102 for ana-api-lead" in capsys.readouterr().out


# 6b. Warm helpers, kept open and primed so a card starts in seconds


def warm_world(monkeypatch, alive: list):
    """A wave's world (wave_world) where the live statuses are `alive`, which a test changes, and every helper a wave
    opened runs here on its account, so it counts against that account's cap. Returns the launches and their
    prompts."""
    opened, prompts = wave_world(monkeypatch), {}
    monkeypatch.setattr(presence, "everyone", lambda config: (list(alive), [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [
        running(name, Path.cwd().parent / account, session=name) for name, account in opened])
    monkeypatch.setattr(cli, "launch", lambda config, args, name, role, prompt: opened.append((name, args.account))
                        or prompts.__setitem__(name, prompt) or 0)
    return opened, prompts


def warm(name: str, intent: str = "holding", why: str = "warm", account: str = "") -> presence.Status:
    """A live helper of ana-web-lead whose status shows this intent, on this account."""
    return presence.Status(name, "helper", lead="ana-web-lead", account=account, watch={"intent": intent, "why": why})


def test_warm_helpers_open_up_to_n_primed_and_each_counts_against_its_accounts_cap(host, monkeypatch):
    config = load("[pool]\nwarm = 2\nmax_busy = 1\n")
    alive = []
    opened, prompts = warm_world(monkeypatch, alive)
    assert capacity.fill_warm(config, "ana-web-lead") == (["builder-1", "builder-2"], "")
    assert prompts["builder-1"].startswith("Run `colony playbook builder`, your part of .colony/playbook.md. You are "
                                           "builder-1.")
    assert 'then run `colony intent holding "warm"` and wait for a start line' in prompts["builder-1"]
    # Still priming, with no status yet, they fill the pool: a second fill opens none.
    assert capacity.fill_warm(config, "ana-web-lead") == ([], "")
    alive += [warm(name, account=account) for name, account in opened]
    assert capacity.warm_helpers(config, "ana-web-lead", alive) == ["builder-1", "builder-2"]
    # Five for this session, but each account takes one helper and two hold warm ones: only the third account opens.
    capacity.set_warm(config, "ana-web-lead", 5)
    new, why = capacity.fill_warm(config, "ana-web-lead")
    assert new == ["builder-3"] and why == "room for 1 now, under the accounts' caps of busy helpers"
    assert sorted(account for _, account in opened) == ["main", "spare", "team"]


def test_a_warm_helper_takes_the_next_helper_before_a_new_one_opens(host, monkeypatch, capsys):
    config = load("[pool]\nwarm = 1\n")
    alive = []
    opened, _ = warm_world(monkeypatch, alive)
    capacity.fill_warm(config, "ana-web-lead")
    alive.append(warm("builder-1"))
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: pytest.fail("nothing is left for a later wave"))
    args = argparse.Namespace(count=2, open=True, paste=False, person="ana", account=None, dry_run=False)
    assert capacity.open_helpers(config, args, "ana-web-lead") == 0
    assert [name for name, _ in opened] == ["builder-1", "builder-2"]  # one new, not two
    assert "builder-1 is warm, so 1 fewer open" in capsys.readouterr().out


def test_a_warm_helper_that_takes_a_card_is_replaced_and_one_that_starts_other_work_is_too(host, monkeypatch):
    from colony import cards

    config = load("[pool]\nwarm = 1\n")
    alive = []
    opened, _ = warm_world(monkeypatch, alive)
    capacity.fill_warm(config, "ana-web-lead")
    alive.append(warm("builder-1"))
    assert capacity.took_card(config, "builder-2") == ""  # never warm: nothing changes
    alive[0] = warm("builder-1", "working", "#14")
    assert capacity.took_card(config, "builder-1") == "builder-1 was warm; builder-2 opened warm in its place"
    assert capacity.warm_helpers(config, "ana-web-lead", alive) == ["builder-2"]
    # A start line posted by hand: the helper's status shows its work, and the lead's wait opens one in its place.
    alive.append(warm("builder-2", "working", "#15"))
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    assert cards.warm_lines(config, [], datetime.now(timezone.utc)) == [
        "warm: builder-3 opened warm, so 1 wait for your next card: `colony card next --start` hands it out"]
    assert [name for name, _ in opened] == ["builder-1", "builder-2", "builder-3"]


def test_helpers_warm_sets_the_sessions_count_and_a_smaller_one_closes_the_newest(host, monkeypatch, capsys):
    from colony import stop

    config = load()
    alive = []
    opened, _ = warm_world(monkeypatch, alive)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    assert cli.helpers(config, argparse.Namespace(count=None, warm=2, open=False, paste=False, person="ana",
                                                  account=None, dry_run=False)) == 0
    assert "ana-web-lead keeps 2 warm helpers: builder-1 and builder-2; opened builder-1 and builder-2 now." in \
        capsys.readouterr().out
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False, missing_ok=False: closed.append(names) or
                        (names, []))
    cli.helpers(config, argparse.Namespace(count=None, warm=1, open=False, paste=False, person="ana", account=None,
                                           dry_run=False))
    assert closed == [["builder-2"]] and capacity.warm_helpers(config, "ana-web-lead", alive) == ["builder-1"]
    with pytest.raises(cli.ColonyError, match="needs a count"):
        cli.helpers(config, argparse.Namespace(count=None, warm=None, open=True, paste=False, person="ana"))


# 7. A usage limit that resets wakes the session


def test_a_limit_is_noted_with_its_accounts_reset_and_other_errors_are_not(host, monkeypatch):
    config = load()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host.parent / "team"))
    usage(host.parent / "team", five=100, week=40, five_resets_in=timedelta(hours=2))
    assert not capacity.note_limited(config, "builder-2", "server_error")
    assert capacity.note_limited(config, "builder-2", "rate_limit")
    record = capacity.limited(config)["builder-2"]
    assert record["account"] == "team"
    assert abs(record["resets_at"] - (time.time() + 7200)) < 60


def test_the_stop_failure_hook_notes_a_limit(host, monkeypatch):
    config = load()
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    monkeypatch.setattr(wait, "coordination_issue", lambda repo, project: 7)
    monkeypatch.setattr(wait, "gh", lambda *args: "")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"error": "rate_limit"})))
    assert guards.stopped(config, argparse.Namespace()) == 0
    assert "builder-2" in capacity.limited(config)


def test_a_limited_session_is_due_only_once_its_account_reset(home):
    config = {"project": {"name": "demo"}, "accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    usage(home / "main", five=100, five_resets_in=timedelta(hours=1))
    now = time.time()
    record = {"account": "main", "at": now, "resets_at": now + 3600}
    assert not capacity.is_due(config, record, now)
    assert capacity.is_due(config, record, now + 3600 + capacity.LIMIT_GRACE)
    unknown = {"account": "main", "at": now, "resets_at": None}
    assert not capacity.is_due(config, unknown, now + 60)  # with no known reset, wait before trying again


def test_a_helpers_own_wait_wakes_it_once_its_limit_reset(home, monkeypatch):
    config = {"project": {"name": "demo"}, "accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    monkeypatch.setattr(capacity, "start_follower", lambda config: False)
    past = time.time() - 600
    capacity.write_limited(config, {"builder-2": {"account": "main", "at": past - 3600, "resets_at": past}})
    check = capacity.helper_check(config, "builder-2", "ana-main-lead")
    lines = check({})
    assert lines == ["Your account main's usage limit has reset. Start `colony wait` in the background again, and "
                     "carry on from where you stopped."]
    assert capacity.limited(config) == {}


def test_a_session_whose_wait_runs_is_woken_with_a_line_from_its_lead(home, monkeypatch):
    config = {"project": {"name": "demo"}, "accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    capacity.remember_opened(config, "builder-2", "builder", "main", "ana", "ana-main-lead")
    wait.write_json(wait.state_path("demo", "builder-2"), {"polled_at": time.time()})
    posted = []
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: posted.append((to, sentence, sender)))
    how = capacity.wake(config, "builder-2", None, "carry on")
    assert how == "sent it a line, which its wait delivers"
    assert posted == [("builder-2", "urgent: carry on", "ana-main-lead")]


def test_an_idle_background_session_is_stopped_and_continued_under_its_own_id(host, monkeypatch):
    config = load()
    log = stub(host.parent, "claude", 'echo "${CLAUDE_CONFIG_DIR:-default}|$*" >> "$LOG"')
    capacity.remember_opened(config, "builder-2", "builder", "team", "ana", "ana-main-lead")
    agent = running("builder-2", host.parent / "team", session="abc-123", cwd=str(host))
    how = capacity.wake(config, "builder-2", agent, "carry on")
    assert how == "started again under its own id"
    stop, resume = log.read_text().splitlines()
    assert stop == f"{host.parent / 'team'}|stop 2"
    # It opens again the way `colony resume` opens a session (recover.reopen), on the account that holds it.
    assert resume.startswith(f"{host.parent / 'team'}|--bg --name demo-builder-2 --resume abc-123 ")
    assert " --model m --effort medium --settings " in resume
    assert '"COLONY_ACCOUNT": "team"' in resume and '"COLONY_LEAD": "ana-main-lead"' in resume
    assert "--permission-mode auto carry on " in resume
    from colony import recover

    assert wait.read_json(recover.ledger_path("demo", "builder-2"), {})["resumed"] > 0  # resume won't open it twice


def test_a_wake_reopens_a_helper_through_recover_from_its_ledger_entry(host, monkeypatch):
    """The capacity and safety join: a wake or a restart after a sleep opens a stopped helper the one way Colony
    reopens a session, recover.reopen, from the session ledger's entry for its Claude Code id; for a session no hook
    stamped, from what `claude agents` listed and what Colony noted when it opened it."""
    from colony import recover

    config = load()
    reopened, failing = [], []
    monkeypatch.setattr(recover, "reopen", lambda config, entry, note, dry_run=False:
                        reopened.append((entry, note, dry_run)) or int(bool(failing)))
    wait.write_json(recover.ledger_path("demo", "builder-2"), {"name": "builder-2", "session": "builder-2",
                                                               "id": "abc-123", "account": "spare",
                                                               "folder": str(host), "lead": "ana-main-lead"})
    agent = running("builder-2", host.parent / "team", session="abc-123", cwd=str(host))
    assert capacity.reopen_session(config, "builder-2", agent, "carry on") == "started again under its own id"
    entry, note, dry_run = reopened.pop()
    assert (entry["account"], entry["folder"], note, dry_run) == ("spare", str(host), "carry on", False)
    assert capacity.reopen_session(config, "builder-2", agent, "x", dry_run=True) == "would start it again under its own id"
    assert reopened.pop()[2] is True
    capacity.remember_opened(config, "builder-3", "builder", "team", "ana", "ana-main-lead")
    wait.write_json(recover.ledger_path("demo", "builder-3"), {"name": "builder-3", "id": "an-older-one"})
    agent = running("builder-3", host.parent / "team", session="sid-3", cwd=str(host / "sub"))
    capacity.reopen_session(config, "builder-3", agent, "carry on")
    assert reopened.pop()[0] == {"name": "builder-3", "session": "builder-3", "id": "sid-3",
                                 "config_dir": str(host.parent / "team"), "folder": str(host / "sub"),
                                 "account": "team", "person": "ana", "lead": "ana-main-lead"}
    failing.append(True)
    assert capacity.reopen_session(config, "builder-3", agent, "x") == "it was not started again, for the reason above"
    assert capacity.reopen_session(config, "../x", agent, "x") == "it was not started again: '../x' is no session's name"
    assert len(reopened) == 1  # a name that is no session's never reaches the ledger


def test_a_lead_or_an_orchestrator_reopens_as_that_lead_never_as_its_own_helper(host, monkeypatch):
    """#580: an orchestrator whose ledger entry, or `claude agents` listing, gave its own name as its session reopened
    with COLONY_SESSION=<its name> and the builder role, so it ran as its own helper. It opens as the lead it is."""
    from colony import recover

    config = load()
    reopened, launched = [], []
    real = recover.reopen
    monkeypatch.setattr(recover, "reopen", lambda config, entry, note, dry_run=False: reopened.append(entry) or 0)
    agent = running("ana-orchestrator", host.parent / "team", session="sid-o", cwd=str(host))
    capacity.reopen_session(config, "ana-orchestrator", agent, "carry on")
    assert (reopened[0]["session"], reopened[0]["lead"]) == ("lead", "ana-orchestrator")
    capacity.reopen_session(config, "builder-3", running("builder-3", host.parent / "team", session="s3"), "x")
    assert (reopened[1]["session"], reopened[1]["lead"]) == ("builder-3", "")
    monkeypatch.setattr(cli, "launch", lambda config, args, session, role, note:
                        launched.append((session, role, args.lead_name, args.name)) or 0)
    for entry in ({"name": "ana-orchestrator", "session": "ana-orchestrator", "lead": "ana-orchestrator"},
                  {"name": "ana-web-lead", "session": "ana-web-lead"},
                  {"name": "builder-2", "session": "builder-2", "lead": "ana-web-lead"}):
        assert real(config, {**entry, "id": "sid", "account": "team", "folder": str(host)}, "carry on") == 0
    assert launched == [("lead", "lead", "ana-orchestrator", "lead"), ("lead", "lead", "ana-web-lead", "lead"),
                        ("builder-2", "builder", "ana-web-lead", "builder-2")]


def test_a_busy_session_and_one_at_a_prompt_are_left_alone(home):
    config = {"project": {"name": "demo"}, "accounts": {}}
    assert capacity.wake(config, "builder-2", running("builder-2", home, state="working"), "x").endswith("left alone")
    assert capacity.wake(config, "builder-2", running("builder-2", home, state="blocked"), "x").endswith("left alone")


# 9. Service checks


def test_services_hold_the_built_in_checks_and_the_teams_own(home):
    config = {"accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"},
                           "gone": {"config_dir": str(home / "gone"), "person": "ana"}},
              "services": {"aws": {"check": "aws sts get-caller-identity", "fix": "aws sso login",
                                      "restart": ""}}}
    names = [s.name for s in capacity.services(config)]
    assert names == ["account main sign-in", "account main room", "github", "aws"]  # gone's folder isn't here
    config["services"]["builtin"] = False
    assert [s.name for s in capacity.services(config)] == ["aws"]


@pytest.mark.parametrize("table, message", [
    ({"fix": "x"}, "needs 'check'"),
    ({"check": "x", "expect": "("}, "expect is a regular expression"),
    ({"check": "x", "every": 5}, "no key 'every'"),
    ({"check": "x", "timeout": 0}, "timeout is a number"),
    ({"check": "x", "restart": 1}, "restart is a command"),
])
def test_a_wrong_service_table_is_named_in_one_line(table, message):
    with pytest.raises(cli.ColonyError, match=message):
        capacity.services({"accounts": {}, "services": {"builtin": False, "npm": table}})


def test_a_service_passes_by_its_exit_code_its_output_and_its_number_and_never_shows_the_output(home):
    py = Path(sys.executable).as_posix()  # shell text: bash drops a Windows path's backslashes
    check = capacity.run_command
    assert check(capacity.Service("a", f"{py} -c 'print(\"Logged in\")'", expect="Logged in")) == (True, "")
    assert check(capacity.Service("a", f"{py} -c 'print(\"token sk-secret\")'", expect="Logged in")) == \
        (False, "its output lacks what `expect` names")
    assert check(capacity.Service("a", f"{py} -c 'import sys; sys.exit(3)'")) == (False, "it ended with 3")
    assert check(capacity.Service("a", f"{py} -c 'print(120)'", at_least=500)) == (False, "120 is under 500")
    assert check(capacity.Service("a", f"{py} -c 'print(4999)'", at_least=500)) == (True, "")
    assert check(capacity.Service("a", "no-such-command-here")) == (False, "its command was not found")
    assert check(capacity.Service("a", f"{py} -c 'import time; time.sleep(5)'", timeout=0.5)) == \
        (False, "it ran past 0.5 s")


def test_the_lead_hears_once_when_a_service_fails_and_once_when_it_passes_again(home, monkeypatch):
    config = {"accounts": {}, "services": {"builtin": False, "npm": {"check": "npm whoami", "fix": "npm login",
                                                                     "every_minutes": 1}}}
    results = iter([(False, "it ended with 1"), (False, "it ended with 1"), (True, "")])
    monkeypatch.setattr(capacity, "run_service", lambda config, service: next(results))
    held, now = {}, time.time()
    assert capacity.service_lines(config, held, now) == ["urgent: the check of npm failed: it ended with 1. To fix "
                                                         "it: npm login."]
    assert capacity.service_lines(config, held, now + 30) == []  # not due yet
    assert capacity.service_lines(config, held, now + 61) == []  # failing still: said once
    assert capacity.service_lines(config, held, now + 122) == ["the check of npm passes again"]


def test_an_account_signed_out_or_out_of_room_fails_its_own_check(home):
    stub(home, "claude", 'echo \'{"loggedIn": false}\'')
    config = {"accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    sign_in, room = capacity.services(config)[:2]
    assert capacity.run_service(config, sign_in) == (False, "not signed in")
    assert "/login" in sign_in.fix
    stub(home, "claude", 'echo \'{"loggedIn": true}\'')
    usage(home / "main", five=99)
    assert capacity.run_service(config, sign_in) == (True, "")
    ok, why = capacity.run_service(config, room)
    assert not ok and why.startswith("out of 5-hour room") and room.fix.startswith("nothing: it resets by itself")


def test_colony_services_prints_each_result_and_fails_when_one_fails(host, monkeypatch, capsys):
    load('[services]\nbuiltin = false\n[services.ok]\ncheck = "true"\n[services.bad]\ncheck = "false"\n'
         'fix = "sign in again"\nrestart = "start-it"\n')
    assert cli.main(["services"]) == 1
    assert capsys.readouterr().out.splitlines() == ["pass: ok", "fail: bad: it ended with 1. To fix it: sign in again."]


def test_one_services_table_is_judged_alike_by_colony_services_the_crash_report_and_resume(host, monkeypatch,
                                                                                          capsys):
    """The capacity and safety join: [services.<name>] is one table. A check passes by the same condition for
    `colony services`, the crash report and `colony resume`, and runs in the repo's top folder from anywhere in the
    repo, where its restart runs too. Recovery once took any exit 0 as a pass, and ran from another folder."""
    from colony import recover

    monkeypatch.setattr(recover, "boot_time", lambda: None)
    load('[services]\nbuiltin = false\n[services.api]\ncheck = "cat room"\nat_least = 500\n'
         'restart = "echo 900 > room"\n')
    (host / "room").write_text("120\n")  # requests left: under at_least, though `cat` ends with 0
    (host / "sub").mkdir()
    monkeypatch.chdir(host / "sub")
    config = cli.load_config(host / ".colony" / "colony.toml")
    [api] = recover.services(config)
    assert api is not None and capacity.run_command(api) == (False, "120 is under 500")
    assert cli.main(["services"]) == 1
    assert capsys.readouterr().out.splitlines() == ["fail: api: 120 is under 500."]
    recover.crash_report(config, argparse.Namespace(within=None, json=False))
    assert "- api: `cat room` failed; `colony resume` runs `echo 900 > room`" in capsys.readouterr().out
    assert recover.resume(config, argparse.Namespace(names=[], dry_run=False, within=None, command="resume")) == 0
    assert "api: started again with `echo 900 > room`, and its check passes" in capsys.readouterr().out
    assert (host / "room").read_text().strip() == "900" and not (host / "sub" / "room").exists()
    assert cli.main(["services"]) == 0


# 10. The account a session really runs on


def test_the_account_is_the_folder_that_holds_the_sessions_transcript_whatever_the_env_says(home, monkeypatch):
    """Regression: a session's account label followed $CLAUDE_CONFIG_DIR, which a background session can carry from
    another session, so `colony who` named the wrong account."""
    config = {"accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"},
                           "team": {"config_dir": str(home / "team"), "person": "ana"}}}
    (home / "team" / "projects" / "-repo").mkdir(parents=True)
    (home / "team" / "projects" / "-repo" / "0f1e2d3c.jsonl").write_text("{}\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "main"))
    assert cli.current_account(config) == "main"
    monkeypatch.setenv(cli.CLAUDE_SESSION_ENV, "0f1e2d3c")
    assert cli.current_account(config) == "team"


def test_a_folder_written_with_a_trailing_slash_or_through_a_link_is_the_same_account(home, monkeypatch):
    config = {"accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "main") + "/")
    assert cli.current_account(config) == "main"
    (home / "link").symlink_to(home / "main")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "link"))
    assert cli.current_account(config) == "main"


def test_a_session_on_another_account_than_it_was_opened_on_or_on_a_reserved_one_is_named(home, monkeypatch):
    config = {"accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"},
                           "spare": {"config_dir": str(home / "spare"), "person": "ana"}},
              "pool": {"reserve": ["spare"]}}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "main"))
    assert capacity.account_line(config, "builder-2") == ""
    monkeypatch.setenv(capacity.ACCOUNT_ENV, "spare")
    assert capacity.account_line(config, "builder-2") == ("urgent: builder-2 runs on account main, but was opened on "
                                                          "spare: stop it and open it again on spare")
    monkeypatch.delenv(capacity.ACCOUNT_ENV)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "spare"))
    assert "which [pool] reserve keeps free" in capacity.account_line(config, "builder-2")


def test_a_session_opens_with_the_account_it_was_opened_on_and_colony_notes_it(host, monkeypatch, capsys):
    config = load()
    stub(host.parent, "claude", "exit 0")
    args = argparse.Namespace(person="ana", account="team", here=False, dry_run=False, name="builder-2")
    monkeypatch.setattr(cli, "where_to_open", lambda args: "background")
    assert cli.launch(config, args, "builder-2", "builder", "go") == 0
    assert capacity.read("demo", "opened")["builder-2"]["account"] == "team"
    assert cli.session_env("ana", "builder-2", str(host.parent / "team"), account="team")[capacity.ACCOUNT_ENV] == "team"


# 11. This computer


MEMINFO = "MemTotal:       16384000 kB\nMemFree:          512000 kB\nMemAvailable:    8192000 kB\n"
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               65536.
Pages active:                            500000.
Pages inactive:                          131072.
Pages speculative:                         65536.
Pages wired down:                        200000.
"""


def test_memory_is_read_from_linux_meminfo_and_macos_vm_stat():
    total, available = capacity.parse_meminfo(MEMINFO)
    assert round(total, 1) == 15.6 and round(available, 1) == 7.8
    assert capacity.parse_vm_stat(VM_STAT) == 4.0
    assert capacity.parse_vm_stat("nothing") is None


def test_the_machine_is_read_with_the_standard_library_on_this_computer(home, monkeypatch):
    monkeypatch.setattr(capacity, "read_load", REAL_READ_LOAD)  # only this test reads the real load, at any load
    found = capacity.machine({"project": {"worktrees": str(home / "trees")}})
    assert found.cores >= 1 and found.free_disk_gb is not None and found.free_disk_gb > 0
    if sys.platform in ("darwin", "linux"):
        assert found.memory_gb and found.free_memory_gb is not None and found.load is not None


def test_an_idle_computer_runs_up_to_its_caps_and_a_busy_one_scales_down():
    config = {"project": {"max_builders": 4}}
    idle = capacity.Machine(cores=8, memory_gb=16, free_memory_gb=12, free_disk_gb=100, load=1.0)
    room = capacity.limits(config, idle, running=1)
    assert (room["helpers"], room["open_now"], room["tests"], room["builds"], room["busy"]) == (4, 3, 3, 3, False)
    busy = capacity.Machine(cores=8, memory_gb=16, free_memory_gb=2.5, free_disk_gb=5, load=11.0)
    room = capacity.limits(config, busy, running=1)
    assert (room["open_now"], room["tests"], room["builds"], room["busy"]) == (0, 1, 1, True)
    assert room["why"] == ["load 11.0 on 8 cores", "2.5 GB memory free", "5.0 GB disk free"]
    small = capacity.limits({"project": {}, "machine": {"helper_gb": 3}}, capacity.Machine(4, 8, 7, 50, 0.0))
    assert small["helpers"] == 2  # (8 GB - 2 kept free) / 3 GB a helper


def test_a_wrong_machine_setting_is_named_in_one_line():
    with pytest.raises(cli.ColonyError, match="no key 'cpus'"):
        capacity.machine_policy({"machine": {"cpus": 4}})
    with pytest.raises(cli.ColonyError, match="max_tests is a whole number"):
        capacity.machine_policy({"machine": {"max_tests": 1.5}})


def test_the_lead_hears_when_the_computer_turns_busy_and_when_it_calms(monkeypatch):
    rooms = iter([{"busy": True, "why": ["load 9.0 on 8 cores"]}, {"busy": True, "why": []},
                  {"busy": False, "why": [], "open_now": 2, "tests": 3}])
    monkeypatch.setattr(capacity, "limits", lambda config: next(rooms))
    held = {}
    assert capacity.machine_line({}, held, now=0)[0].startswith("urgent: this computer is busy (load 9.0 on 8 cores)")
    assert capacity.machine_line({}, held, now=60) == []
    assert capacity.machine_line({}, held, now=120) == []  # calm, but not for ROOM_AFTER yet
    monkeypatch.setattr(capacity, "limits", lambda config: {"busy": False, "why": [], "open_now": 2, "tests": 3})
    assert capacity.machine_line({}, held, now=120 + capacity.ROOM_AFTER) == [
        "this computer has room again: 2 more helpers, 3 test runs at once"]


def test_a_load_that_hovers_at_the_limit_gives_one_busy_line_and_one_room_line(monkeypatch):
    """Regression: on 18 cores the load moved between 18.1 and 21 around its limit of 18, and the lead's wait said
    busy, then room again, every few minutes. Busy now holds until the load stays ROOM_MARGIN under the limit for
    ROOM_AFTER: a hovering load gives one busy line, and one room line once it has truly calmed."""
    readings = [18.1, 17.5, 21.0, 17.9, 18.4, 16.8, 18.0, 17.2] * 3 + [15.0] * 7
    loads = iter(readings)

    def limits(config):
        load = next(loads)
        return {"busy": load >= 18, "why": [f"load {load:.1f} on 18 cores"] if load >= 18 else [], "load": load,
                "cores": 18, "open_now": 2, "tests": 4}

    monkeypatch.setattr(capacity, "limits", limits)
    held, lines = {}, []
    for minute in range(len(readings)):
        lines += capacity.machine_line({}, held, now=minute * 60.0)
    assert [line.split(" (")[0].split(":")[0] for line in lines] == ["urgent", "this computer has room again"]
    assert lines[0].startswith("urgent: this computer is busy (load 18.1 on 18 cores)")
    # No hovering reading dipped under 16.2, the limit less ROOM_MARGIN; the room line came five minutes into the 15.0s.
    assert held == {"busy": False}


def test_the_busy_and_room_lines_go_only_to_a_lead_with_work_on_this_computer(host, monkeypatch):
    """Regression: the busy and room lines woke every lead on the computer, leads with no helpers there among them.
    They now go to a lead with a helper whose wait runs here, or with a start waiting in the load queue."""
    config = load()
    project = config["project"]["name"]
    rooms = iter([{"busy": True, "why": ["load 9.0 on 8 cores"]}] * 3)
    monkeypatch.setattr(capacity, "limits", lambda config: next(rooms))
    assert not capacity.listens(config, "ana-main-lead")
    assert capacity.machine_line(config, {}, "ana-main-lead") == []
    capacity.remember_opened(config, "builder-2", "builder", "main", "ana", "ana-main-lead")
    assert not capacity.listens(config, "ana-main-lead")  # opened, but its wait doesn't run here
    wait.write_json(wait.state_path(project, "builder-2"), {"polled_at": time.time()})
    assert capacity.listens(config, "ana-main-lead") and not capacity.listens(config, "ben-lead")
    assert capacity.machine_line(config, {}, "ana-main-lead")[0].startswith("urgent: this computer is busy")
    with queued("builder-7", time.time()):
        folder = capacity.queue_dir()
        ticket = next(folder.glob("*.json"))
        wait.write_json(ticket, {**wait.read_json(ticket, {}), "lead": "ben-lead"})
        assert capacity.listens(config, "ben-lead")
        assert capacity.machine_line(config, {}, "ben-lead")[0].startswith("urgent: this computer is busy")


def test_colony_capacity_shows_the_computer_the_accounts_and_their_helpers(host, monkeypatch, capsys):
    load('[pool]\nreserve = ["spare"]\n')
    usage(host.parent / "main", five=40, week=63)
    bill(host.parent / "main", "stripe_subscription")
    monkeypatch.setattr(presence, "everyone", lambda config: ([presence.Status("builder-1", "helper",
                                                                                account="main")], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(8, 16, 12, 100, 1.0))
    assert cli.main(["capacity", "--person", "ana"]) == 0
    out = capsys.readouterr().out
    assert "This computer: 8 cores, load 1.0; memory 16.0 GB, 12.0 GB free; disk 100.0 GB free." in out
    assert "At once: 4 helpers (0 running, 4 more now), 3 test runs, 3 builds." in out
    assert "Load limit: 8.0, [machine] busy_load 1 a core on 8 cores: past it, no new helper or batch check starts." \
        in out and "Waiting for room: nothing." in out
    assert "- main: 5h 40% (resets " in out and "billing: subscription; helpers 1 of 3 (builder-1)" in out
    assert "- spare: reserved, used only with --account." in out
    assert cli.main(["capacity", "--json", "--person", "ana"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["machine"]["tests"] == 3 and data["policy"]["reserve"] == ["spare"]
    assert [account["billing"] for account in data["accounts"]] == ["subscription", "unknown", "unknown"]


# 11b. The load queue


@contextlib.contextmanager
def queued(session: str, since: float):
    """A start waiting in the load queue, holding its ticket the way wait_for_room does, until the block ends."""
    folder = capacity.queue_dir()
    folder.mkdir(parents=True, exist_ok=True)
    ticket = f"{since:017.6f}-1"
    with open(folder / f"{ticket}.lock", "a") as handle, portable.lock(handle, block=False):
        wait.write_json(folder / f"{ticket}.json", {"session": session, "command": "pytest", "since": since})
        yield


def test_a_start_past_the_load_limit_waits_and_goes_once_the_load_drops(host, monkeypatch, capsys):
    config = load("[machine]\nbusy_load = 1.5\n")
    monkeypatch.setattr(capacity, "cores", lambda: 4)
    assert capacity.load_limit(config) == 6.0
    loads = iter([9.0, 9.0, 9.0, 2.0])
    monkeypatch.setattr(capacity, "read_load", lambda count: next(loads))
    monkeypatch.setattr(capacity, "LOAD_GAP", 0)
    seen = []
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: seen.append([e["session"] for e in capacity.load_queue()]))
    capacity.wait_for_room(6.0, {"session": "builder-2", "command": "pytest"})
    assert seen == [["builder-2"], ["builder-2"]]  # held twice at load 9, let through at 2
    assert capacity.load_queue() == []
    assert "load is 9.0, its limit 6.0: waiting for room, 0 ahead" in capsys.readouterr().err
    monkeypatch.setattr(capacity, "read_load", lambda count: 2.0)
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: pytest.fail("the load is under the limit"))
    assert capacity.wait_for_room(6.0, {"session": "builder-3"}) == 0.0


def test_a_start_waits_behind_the_one_ahead_even_at_a_low_load_and_capacity_names_the_line(host, monkeypatch, capsys):
    load()
    monkeypatch.setattr(capacity, "LOAD_GAP", 0)
    ahead = contextlib.ExitStack()
    ahead.enter_context(queued("builder-1", time.time() - 60))
    assert capacity.must_wait(6.0, load=0.0)  # the load is low, but one waits already
    seen = []

    def sleep(seconds):
        seen.append([e["session"] for e in capacity.load_queue()])
        ahead.close()  # the one ahead goes, and its ticket's lock is free

    monkeypatch.setattr(capacity, "SLEEP", sleep)
    capacity.wait_for_room(6.0, {"session": "builder-2", "command": "pytest"})
    assert seen == [["builder-1", "builder-2"]]
    assert "waiting for room, 1 ahead" in capsys.readouterr().err
    with queued("builder-4", time.time()):
        assert capacity.describe_holders(capacity.load_queue()).startswith("builder-4 (pytest) for ")


def test_a_start_that_died_frees_its_place_in_the_load_queue(host):
    folder = capacity.queue_dir()
    folder.mkdir(parents=True)
    wait.write_json(folder / "0000000001.000000-9.json", {"session": "gone", "since": 1})
    (folder / "0000000001.000000-9.lock").write_text("")
    assert capacity.load_queue() == [] and not capacity.must_wait(6.0, load=0.0)


def test_a_dead_starts_ticket_goes_on_windows_where_an_open_file_cannot_be_deleted(host, monkeypatch):
    """Windows deletes no open file, and load_queue once deleted a stale ticket's lock file while it still held it
    open, so the delete failed there and the ticket stayed. Here a delete fails as on Windows while the file is open:
    the stale ticket goes once its lock file is closed, and while another reader still holds it open the ticket
    leaves the queue all the same and its lock file waits for a later look."""
    folder = capacity.queue_dir()
    folder.mkdir(parents=True)
    held, others, real_open, real_unlink = set(), set(), open, Path.unlink

    class Tracked:
        def __init__(self, path, *args, **kwargs):
            self.name, self.file = str(path), real_open(path, *args, **kwargs)
            held.add(self.name)

        def __getattr__(self, attr):
            return getattr(self.file, attr)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            held.discard(self.name)
            self.file.close()

    def unlink(path, missing_ok=False):
        if str(path) in held | others:
            raise PermissionError(f"the file is open: {path}")
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(capacity, "open", Tracked, raising=False)
    monkeypatch.setattr(Path, "unlink", unlink)
    gone, kept = folder / "0000000001.000000-9", folder / "0000000002.000000-9"
    for ticket in (gone, kept):
        wait.write_json(ticket.with_suffix(".json"), {"session": "gone", "since": 1})
        ticket.with_suffix(".lock").write_text("")
    others.add(str(kept.with_suffix(".lock")))  # another reader has this one open
    assert capacity.load_queue() == []
    assert not gone.with_suffix(".json").exists() and not gone.with_suffix(".lock").exists()
    assert not kept.with_suffix(".json").exists() and kept.with_suffix(".lock").exists()


# 12. Locks


def test_a_lock_runs_its_command_with_its_slot_and_returns_its_exit_code(host, capfd):
    load()
    code = cli.main(["lock", "test-db", "--", sys.executable, "-c",
                     "import os, sys; print('slot', os.environ['COLONY_LOCK_SLOT']); sys.exit(3)"])
    assert code == 3 and capfd.readouterr().out.splitlines() == ["slot 0"]  # a child's \n is \r\n on Windows


def test_on_windows_a_lock_runs_python3_with_only_the_stores_alias_on_path(host, monkeypatch, capfd, tmp_path):
    load()
    store = tmp_path / "WindowsApps"  # the App execution alias, which only opens the Store, exits 9009
    store.mkdir()
    for name in ("python3", "python"):
        (store / name).write_text("#!/bin/sh\nexit 9009\n")
        (store / name).chmod(0o755)
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "git_bash", lambda: None)
    monkeypatch.setattr(portable, "needs_utf8", lambda: False)  # run here, not in a UTF-8 child that isn't stubbed
    monkeypatch.setattr(portable, "lock", lambda handle, block=True: contextlib.nullcontext(True))  # no msvcrt here
    git = Path(shutil.which("git"))
    if os.name == "nt":  # git.exe loads the DLLs beside it, so a link to it in another folder can't start (0xC0000135)
        tools = git.parent
    else:
        tools = tmp_path / "git-only"  # git alone, since the system's folders may hold a real python3
        tools.mkdir()
        (tools / "git").symlink_to(git)
    monkeypatch.setenv("PATH", os.pathsep.join([str(store), str(tools)]))
    assert cli.main(["lock", "colony-tests", "--", "python3", "-c", "print('checks ran')"]) == 0
    assert cli.main(["lock", "colony-tests", "--", "python3 -c \"print('line ran')\" && python -c \"print(2)\""]) == 0
    assert capfd.readouterr().out.splitlines() == ["checks ran", "line ran", "2"]
    assert sys.executable in (tmp_path / ".colony" / "python" / "python3.cmd").read_text()


def test_a_held_lock_makes_the_next_run_wait_then_names_its_holder(host, monkeypatch):
    config = load()
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: None)
    with capacity.hold("test-db", 1, 1, {"pid": 1, "session": "builder-1", "command": "pytest"}):
        args = argparse.Namespace(name="test-db", slots=None, wait=0, list=False, argv=["--", "true"])
        with pytest.raises(cli.ColonyError, match=r"stayed held for 0 minutes, by builder-1 \(pytest\)"):
            capacity.lock_command(config, args)
        assert [h["session"] for h in capacity.holders("test-db")] == ["builder-1"]
    assert capacity.holders("test-db") == []
    assert capacity.lock_command(config, argparse.Namespace(name="test-db", slots=None, wait=0, list=False,
                                                            argv=["--", "true"])) == 0


def test_a_holder_lets_go_of_its_slot_while_a_waiter_reads_its_note(host, monkeypatch, tmp_path):
    """Card 3862: on Windows a delete of a file another thread has open fails with WinError 32, so a holder that let
    go while a waiter read its note (holders) raised, and its batch stopped: a taste test failed now and then under
    the release, transport and batch tests together. A refused delete now tries again on Windows; elsewhere, where
    it is a real refusal, it raises nothing and leaves the note, which the next look clears as stale. The lock
    itself is the platform's own (portable.lock), so the test runs as its platform is."""
    windows, folder, unlink, refused = portable.WINDOWS, tmp_path / "locks", Path.unlink, []

    def refused_twice(self, *args, **kwargs):  # as while a waiter's read_json has the note open
        if self.name == "batch-checks.0.json" and len(refused) < 2:
            refused.append(self)
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused_twice)
    with capacity.hold("batch-checks", 1, None, {"session": "lead", "command": "round 1's checks"}, folder) as slot:
        assert slot == 0 and (folder / "batch-checks.0.json").is_file()
    assert len(refused) == (2 if windows else 1)
    assert (folder / "batch-checks.0.json").exists() is not windows
    monkeypatch.setattr(Path, "unlink", unlink)
    assert capacity.holders("batch-checks", folder) == [] and not (folder / "batch-checks.0.json").exists()


@pytest.mark.parametrize("queue", ["load", "lock"])
def test_a_ticket_whose_note_could_not_be_deleted_keeps_its_lock_file_so_the_next_look_clears_it(host, monkeypatch,
                                                                                                   tmp_path, queue):
    """builder-70's review of #373: when a waiter's ticket note stayed, its delete refused for good (wait.remove_json
    false), the waiter still deleted the ticket's lock file. A note with no lock file reads as a live ticket
    (tickets), so it stayed first in line and held back every later waiter. Its lock file now stays, free, and the
    next look clears the note as stale."""
    load()
    monkeypatch.setattr(capacity, "LOAD_GAP", 0)
    folder = tmp_path / "locks"
    where = capacity.queue_dir() if queue == "load" else capacity.lock_queue_dir("test-db", folder)
    remove, refused = wait.remove_json, []

    def refuse_mine(path):  # the waiter's own ticket note, as while another reader holds it open
        if Path(path).parent == where and f"-{os.getpid()}" in Path(path).stem:  # the one ahead's ticket is pid 1
            refused.append(Path(path).name)
            return False
        return remove(path)

    ahead = contextlib.ExitStack()
    if queue == "load":
        ahead.enter_context(queued("builder-1", time.time() - 60))
    else:
        ahead.enter_context(capacity.hold("test-db", 1, None, {"session": "builder-1"}, folder))
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: ahead.close())  # the one ahead goes
    monkeypatch.setattr(wait, "remove_json", refuse_mine)
    if queue == "load":
        capacity.wait_for_room(6.0, {"session": "builder-2", "command": "pytest"})
    else:
        with capacity.hold("test-db", 1, None, {"session": "builder-2"}, folder):
            pass
    monkeypatch.setattr(wait, "remove_json", remove)
    [note] = refused
    assert (where / note).exists() and (where / note).with_suffix(".lock").exists()
    left = capacity.load_queue() if queue == "load" else capacity.lock_queue("test-db", folder)
    assert left == [] and not (where / note).exists()


@pytest.mark.parametrize("queue", ["load", "lock"])
def test_a_stale_ticket_whose_note_could_not_be_deleted_keeps_its_lock_file_for_the_next_look(host, tmp_path,
                                                                                               monkeypatch, queue):
    """builder-70's re-check of #373: tickets() itself deleted a stale ticket's lock file when the delete of its note
    was refused, so the next look read the note as a live ticket, first in line for good. The lock file now stays,
    and the next look clears both."""
    where = capacity.queue_dir() if queue == "load" else capacity.lock_queue_dir("test-db", tmp_path / "locks")
    where.mkdir(parents=True)
    wait.write_json(where / "0000000001.000000-9.json", {"session": "gone", "since": 1})
    (where / "0000000001.000000-9.lock").write_text("")  # free: its waiter died
    look = (lambda: capacity.load_queue()) if queue == "load" else (lambda: capacity.lock_queue("test-db",
                                                                                                tmp_path / "locks"))
    remove = wait.remove_json
    monkeypatch.setattr(wait, "remove_json", lambda path: False)  # refused, as while another reader has it open
    assert look() == []
    assert (where / "0000000001.000000-9.json").exists() and (where / "0000000001.000000-9.lock").exists()
    assert look() == []  # still stale, never a live ticket
    monkeypatch.setattr(wait, "remove_json", remove)
    assert look() == [] and list(where.iterdir()) == []


def test_a_lock_that_times_out_exits_non_zero_with_one_line_and_never_runs_its_command(host, monkeypatch, capfd):
    load()
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: None)
    with capacity.hold("test-db", 1, 1, {"pid": 1, "session": "builder-1", "command": "pytest"}):
        code = cli.main(["lock", "--wait", "0", "test-db", "--", sys.executable, "-c", "print('ran')"])
    out, err = capfd.readouterr()
    assert code == 2 and out == ""
    assert err.splitlines() == ["colony: the lock test-db stayed held for 0 minutes, by builder-1 (pytest) for "
                                + err.split(" for ")[-1].strip()]


def test_a_lock_takes_its_flags_after_its_name_and_refuses_one_it_does_not_know(host, monkeypatch, capfd):
    load()
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: None)
    run = ["--", sys.executable, "-c", "print('ran')"]
    for words in (["--wiat", "5", *run], ["--wait", "soon", *run], ["--wait", "5", sys.executable, "-c", "1"]):
        assert cli.main(["lock", "test-db", *words]) == 2
        out, err = capfd.readouterr()
        assert out == "" and len(err.splitlines()) == 1 and err.startswith("colony: ")
    assert cli.main(["lock", "test-db", "--slots", "2", "--wait", "1", *run]) == 0
    assert capfd.readouterr().out.splitlines() == ["ran"]
    with capacity.hold("test-db", 1, 1, {"pid": 1, "session": "builder-1", "command": "pytest"}):
        assert cli.main(["lock", "test-db", "--wait", "0", *run]) == 2
    out, err = capfd.readouterr()
    assert out == "" and len(err.splitlines()) == 1 and "stayed held for 0 minutes" in err


def test_a_lock_whose_program_is_missing_exits_non_zero_with_one_line(host, capfd):
    load()
    assert cli.main(["lock", "test-db", "--", "no-such-program-here", "-x"]) == 2
    out, err = capfd.readouterr()
    assert out == "" and err.splitlines() == ["colony: no-such-program-here is not a program on PATH, so the lock "
                                              "ran nothing"]


def test_a_lock_with_two_slots_lets_two_runs_hold_it_at_once(host, monkeypatch):
    config = load("[locks.port]\nslots = 2\n")
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: None)
    assert capacity.slots(config, "port") == 2 and capacity.slots(config, "other") == 1
    with capacity.hold("port", 2, 0, {"session": "builder-1"}) as first, \
            capacity.hold("port", 2, 0, {"session": "builder-2"}) as second:
        assert (first, second) == (0, 1)
        with pytest.raises(cli.ColonyError, match="stayed held"):
            with capacity.hold("port", 2, 0, {"session": "builder-3"}):
                pass


def test_the_tests_and_builds_locks_take_this_computers_runs_at_once(host, monkeypatch):
    config = load()
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(8, 16, 12, 100, 1.0))
    assert capacity.slots(config, "tests") == 3 and capacity.slots(config, "builds") == 3


def test_lock_list_names_each_held_lock_and_drops_a_dead_holders_note(host, capsys):
    load()
    folder = capacity.locks_dir()
    folder.mkdir(parents=True)
    wait.write_json(folder / "old.0.json", {"session": "gone", "command": "x", "since": time.time()})
    (folder / "old.0.lock").write_text("")
    with capacity.hold("test-db", 1, 0, {"session": "builder-1", "command": "pytest"}):
        assert cli.main(["lock", "--list"]) == 0
    assert capsys.readouterr().out.startswith("test-db: builder-1 (pytest) for ")
    assert not (folder / "old.0.json").exists()


def wait_until(test, seconds: float = 10) -> None:
    """Wait until `test()` is true, failing after `seconds`."""
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_a_lock_serves_its_waiters_in_arrival_order_so_a_later_short_run_never_takes_a_waiting_batchs_slot(
        host, monkeypatch):
    load()
    got: list[str] = []
    # the batch looks for a free slot seldom and the short run often, so with no queue the short run would win
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: time.sleep(
        0.3 if threading.current_thread().name == "batch" else 0.01))

    def run(name: str, minutes: float | None) -> None:
        with capacity.hold("tests", 1, minutes, {"session": name, "command": name}):
            got.append(name)

    batch = threading.Thread(target=run, args=("batch", None), name="batch")
    short = threading.Thread(target=run, args=("fast", 5), name="fast")
    with capacity.hold("tests", 1, 0, {"session": "builder-1", "command": "pytest"}):
        batch.start()
        wait_until(lambda: len(capacity.lock_queue("tests")) == 1)
        short.start()
        wait_until(lambda: len(capacity.lock_queue("tests")) == 2)
        assert [entry["session"] for entry in capacity.lock_queue("tests")] == ["batch", "fast"]
    batch.join(10)
    short.join(10)
    assert got == ["batch", "fast"]
    assert capacity.lock_queue("tests") == [] and capacity.holders("tests") == []


def test_lock_list_shows_each_locks_queue_in_order_under_its_holder(host, monkeypatch, capsys):
    load()
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: time.sleep(0.01))
    done = threading.Event()

    def queue(name: str) -> None:
        with pytest.raises(cli.ColonyError, match="asked to stop"):
            with capacity.hold("tests", 1, None, {"session": name, "command": f"{name} checks"}, stop=done.is_set):
                pass

    waiters = [threading.Thread(target=queue, args=(name,)) for name in ("b1", "b2")]
    with capacity.hold("tests", 1, 0, {"session": "builder-1", "command": "pytest"}):
        for count, waiter in enumerate(waiters, 1):
            waiter.start()
            wait_until(lambda: len(capacity.lock_queue("tests")) == count)
        assert cli.main(["lock", "--list"]) == 0
        out = capsys.readouterr().out.splitlines()
        done.set()
        for waiter in waiters:
            waiter.join(10)
    assert out[0].startswith("tests: builder-1 (pytest) for ")
    assert out[1].startswith("  1. waiting: b1 (b1 checks) for ") and out[2].startswith("  2. waiting: b2 (b2 checks)")


# 13. Sleep and wake


def test_a_sleep_is_the_wall_clock_running_ahead_of_the_awake_clock_and_a_restart_is_the_awake_clock_going_back():
    clock = {}
    assert capacity.slept(clock, wall=1000, awake=50) == 0
    assert capacity.slept(clock, wall=1060, awake=110) == 0
    assert capacity.slept(clock, wall=4660, awake=120) == 3590  # an hour asleep
    assert capacity.slept(clock, wall=4700, awake=5) == -1


def test_after_a_sleep_the_leads_and_helpers_that_stopped_start_again(host, monkeypatch):
    """Regression: a restart after a sleep left every lead alone and remember_seen never noted one, so a lead the
    sleep stopped stayed down until a person came back: everything stopped from 07:57 to 08:28. A lead now opens
    again under its own id, as `colony resume` opens it, in its window or not, and the note keeps it."""
    config = load()
    log = stub(host.parent, "claude", 'echo "$*" >> "$LOG"')
    team = host.parent / "team"
    capacity.remember_seen(config, [running("builder-1", team, session="sid-1", cwd=str(host)),
                                    running("builder-2", team, kind="interactive", session="sid-2"),
                                    running("builder-3", team, session="sid-3", cwd=str(host)),
                                    running("lead", team, kind="interactive", session="sid-4", cwd=str(host))])
    assert set(capacity.read("demo", "seen")) == {"builder-1", "builder-2", "builder-3", "lead"}
    wait.write_json(wait.state_path("demo", "builder-3"), {"polled_at": time.time() - 3600})
    monkeypatch.setattr(cli, "running_sessions", lambda config: [running("builder-3", team, session="sid-3",
                                                                         cwd=str(host))])
    lines = capacity.restart(config, capacity.SLEPT_PROMPT, reopen=True)
    assert lines[0] == "builder-1: no longer ran; started again under its own id"
    assert lines[1] == "builder-2: its window closed; open it again with `colony open builder-2`"
    assert lines[2] == "lead: no longer ran; started again under its own id"
    assert lines[3] == "builder-3: its wait had stopped; started again under its own id"
    calls = log.read_text().splitlines()
    assert calls[0].startswith("--bg --name demo-builder-1 --resume sid-1 ")
    assert "--resume sid-4" in calls[1] and calls[2] == "stop 3"
    assert "--resume sid-3" in calls[3]
    assert set(capacity.read("demo", "seen")) == {"builder-3"}


def test_after_a_restart_a_helper_whose_name_another_computer_took_stays_stopped(host, monkeypatch):
    """Regression (puffin-colony#201): after restarts, Macs-Laptop's builder-8, a helper of a lead that had stopped,
    came back while Zerzar's live builder-8 held the name, so two sessions took builder-8's lines."""
    config = load()
    log = stub(host.parent, "claude", 'echo "$*" >> "$LOG"')
    team = host.parent / "team"
    capacity.remember_seen(config, [running("builder-8", team, session="sid-8", cwd=str(host)),
                                    running("builder-9", team, session="sid-9", cwd=str(host)),
                                    running("builder-7", team, session="sid-7", cwd=str(host))])
    for name in ("builder-8", "builder-9", "builder-7"):  # each posted its status before the restart, an hour ago
        wait.write_json(wait.state_path("demo", f"{name}-status"), {"status_at": time.time() - 3600})
    twins = [presence.Status(name, "helper", person="ana", lead="ana-main-lead", computer="Zerzar", at=time.time())
             for name in ("builder-8", "builder-7")]
    monkeypatch.setattr(presence, "everyone", lambda config: (twins, [], ""))
    monkeypatch.setattr(presence, "computer", lambda: "Macs-Laptop")
    monkeypatch.setattr(cli, "running_sessions", lambda config: [running("builder-7", team, session="sid-7",
                                                                         cwd=str(host))])
    lines = capacity.restart(config, capacity.SLEPT_PROMPT, reopen=True)
    assert lines == ["builder-8: left stopped, since builder-8 is live on Zerzar for ana-main-lead now",
                     "builder-9: no longer ran; started again under its own id",
                     "builder-7: left stopped, since builder-7 is live on Zerzar for ana-main-lead now"]
    calls = log.read_text()
    assert "--resume sid-9" in calls and "sid-8" not in calls and "sid-7" not in calls and "stop 7" not in calls


def test_after_a_sleep_a_session_that_said_it_is_done_stays_closed(host, monkeypatch):
    """A person who ends a session with `colony intent done` stopped it on purpose, as `colony stop` does, so a
    restart after a sleep never opens it again."""
    from colony import watch

    config = load()
    capacity.remember_seen(config, [running("builder-1", host.parent / "team", session="sid-1"),
                                    running("lead", host.parent / "team", session="sid-2")])
    watch.set_intent("demo", "builder-1", "done", "card 12 landed")
    watch.set_intent("demo", "lead", "done", "the person ended the day")
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    assert capacity.restart(config, capacity.SLEPT_PROMPT, reopen=True) == []


def test_claude_code_restarting_reads_as_every_background_session_gone_two_checks_in_a_row(home, monkeypatch):
    """A restart of Claude Code with no sleep shows in no clock: every background session Colony saw is gone at once.
    One listing that failed reads the same, so it takes two checks in a row, and one a person ended with `colony stop`
    never counts."""
    config = {"project": {"name": "demo"}, "accounts": {}}
    team = home / "team"
    capacity.remember_seen(config, [running("builder-1", team, session="sid-1"),
                                    running("builder-2", team, kind="interactive", session="sid-2")])
    held: dict = {}
    assert not capacity.claude_restarted(config, held, [running("builder-1", team, session="sid-1")])
    assert not capacity.claude_restarted(config, held, [])  # one check that found none
    assert not capacity.claude_restarted(config, held, [running("builder-1", team, session="sid-1")])
    assert not capacity.claude_restarted(config, held, [])
    assert capacity.claude_restarted(config, held, [])  # the second in a row
    assert not capacity.claude_restarted(config, held, [])  # and once, not at every check after
    capacity.forget_seen(config, ["builder-1"])  # colony stop
    assert not capacity.claude_restarted(config, {}, []) and not capacity.claude_restarted(config, {"gone": 1}, [])


def test_the_leads_wait_names_what_it_started_again_on_the_coordination_issue(home, monkeypatch):
    """The card's line: after a sleep, or once Claude Code restarted, the lead's wait names what it started again in
    one line on the coordination issue, not only in its own window."""
    from colony import guards

    config = {"project": {"name": "demo"}, "accounts": {}}
    posts = []
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: posts.append((to, sentence, sender)))
    monkeypatch.setattr(capacity, "restart", lambda config, prompt, reopen=False: ["lead-2: no longer ran; x"])
    monkeypatch.setattr(capacity, "slept", lambda clock: 1860.0)
    assert capacity.lead_check(config, "ana-main-lead")({}) == [
        "urgent: this computer slept for 31 minutes; lead-2: no longer ran; x"]
    assert posts == [("lead", "this computer slept for 31 minutes; lead-2: no longer ran; x", "colony")]
    posts.clear()
    monkeypatch.setattr(capacity, "slept", lambda clock: 0.0)
    monkeypatch.setattr(capacity, "claude_restarted", lambda config, held, found=None: True)
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    waited = {"capacity": {"at": 0, "seen_at": 0, "account_for": "once"}}
    monkeypatch.setattr(capacity, "account_line", lambda config, name: "")
    monkeypatch.setattr(capacity, "service_lines", lambda config, held, now: [])
    monkeypatch.setattr(capacity, "machine_line", lambda config, held, lead="", now=None: [])
    from colony import accounts, forecast, hosting

    monkeypatch.setattr(hosting, "check_pending", lambda config, now=None: [])
    monkeypatch.setattr(forecast, "lead_part", lambda config, held, now: [])
    monkeypatch.setattr(accounts, "wait_lines", lambda config, held, now: [])
    assert "urgent: this computer saw Claude Code restart; lead-2: no longer ran; x" in \
        capacity.lead_check(config, "ana-main-lead")(waited)
    assert posts == [("lead", "this computer saw Claude Code restart; lead-2: no longer ran; x", "colony")]


def test_a_plain_wake_never_reopens_a_helper_that_was_stopped_on_purpose(host, monkeypatch):
    config = load()
    capacity.remember_seen(config, [running("builder-1", host.parent / "team", session="sid-1")])
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    assert capacity.restart(config) == []
    capacity.remember_seen(config, [running("builder-1", host.parent / "team", session="sid-1")])
    capacity.forget_seen(config, ["builder-1"])
    assert capacity.restart(config, reopen=True) == []


def test_the_leads_wait_names_a_sleep_and_what_it_started_again(home, monkeypatch):
    config = {"project": {"name": "demo"}, "accounts": {}}
    monkeypatch.setattr(capacity, "restart", lambda config, prompt, reopen=False: ["builder-1: no longer ran; x"])
    check, waited = capacity.lead_check(config, "ana-main-lead"), {}
    assert check(waited) == []
    waited["capacity"]["clock"]["wall"] -= 3600  # the wall clock ran an hour ahead of the awake clock
    assert check(waited) == ["urgent: this computer slept for 60 minutes; builder-1: no longer ran; x"]



def test_a_sleep_a_hair_under_an_hour_reads_as_60_minutes(home, monkeypatch):
    """Regression: time.time and time.monotonic tick apart by microseconds between two polls, so an hour's sleep
    measured 3599.99 seconds and read as 59 minutes."""
    config = {"project": {"name": "demo"}, "accounts": {}}
    monkeypatch.setattr(capacity, "restart", lambda config, prompt, reopen=False: [])
    monkeypatch.setattr(capacity, "slept", lambda clock: 3599.99)
    check = capacity.lead_check(config, "ana-main-lead")
    assert check({}) == ["urgent: this computer slept for 60 minutes; every helper here still runs its wait"]

def test_wake_follow_runs_one_at_a_time_and_ends_when_no_limit_waits(host, monkeypatch, capsys):
    config = load()
    capacity.write_limited(config, {"builder-2": {"account": "main", "at": time.time() - 7200,
                                                  "resets_at": time.time() - 600}})
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: pytest.fail("nothing is left to wait for"))
    assert cli.main(["wake", "--follow"]) == 0
    assert "builder-2: account main's usage limit reset" in capsys.readouterr().out
    assert capacity.limited(config) == {}


def test_open_refuses_a_helper_when_every_account_is_at_its_cap(host, monkeypatch):
    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=10, week=10)
    config = load("[pool]\nmax_busy = 1\n")
    team = host.parent / "team"
    here = [running("builder-1", host.parent / "main"), running("builder-2", team), running("builder-3",
                                                                                            host.parent / "spare")]
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: here)
    args = argparse.Namespace(name="builder-4", person="ana", account=None, dry_run=True, here=False)
    with pytest.raises(cli.ColonyError, match="every account is at its cap of busy helpers"):
        cli.open_builder(config, args)
    here.pop()  # builder-3 finished: spare has room under its cap
    assert cli.open_builder(config, args) == 0
    assert args.account == "spare"


def test_open_refuses_a_helper_past_this_computers_slots_unless_a_host_takes_it(host, monkeypatch):
    """`colony open` once checked the accounts and the load, but never the computer's helper slots, so a lead opened a
    5th helper on room for 4."""
    from colony import hosting

    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=10, week=10)
    config = load()
    here = [running(f"builder-{n}", host.parent / ("main", "team")[n % 2]) for n in range(1, 5)]
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: here)
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(4, 16, 12, 100, 0.5))
    monkeypatch.setattr(capacity, "wait_for_room", lambda limit, note: None)
    launched = []
    monkeypatch.setattr(cli, "launch", lambda config, args, name, role, prompt: launched.append(name) or 0)
    args = argparse.Namespace(name="builder-5", person="ana", account=None, dry_run=False, here=False)
    with pytest.raises(cli.ColonyError, match="builder-5 did not open: this computer runs its most helpers, 4, and "
                                              "no live host has room"):
        cli.open_builder(config, args)
    assert launched == []
    monkeypatch.setattr(hosting, "choose", lambda config, args, account: "laptop-2")  # a host with room takes it
    assert cli.open_builder(config, args) == 0 and launched == ["builder-5"]


def test_a_helper_opened_here_holds_its_slot_before_claude_code_lists_it_whoever_opens_it(host, monkeypatch):
    """Trial 2: six `colony open`s two seconds apart opened six helpers on a cap of 3. Each helper waited on Claude
    Code's trust question, so `claude agents` listed none of them, and every open counted no helper running."""
    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=10, week=10)
    config = load("[machine]\nmax_helpers = 3\n")
    stub(host.parent, "claude", "exit 0")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)  # a background session
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])  # Claude Code lists none of them yet
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(8, 32, 24, 100, 0.5))
    monkeypatch.setattr(capacity, "wait_for_room", lambda limit, note: 0.0)

    def opens(name: str, args=None) -> None:
        cli.open_builder(config, args or argparse.Namespace(name=name, person="ana", account=None, dry_run=False,
                                                            here=False))

    for n in (1, 2, 3):
        opens(f"builder-{n}")
    assert capacity.local_helpers(config, []) == ["builder-1", "builder-2", "builder-3"]
    with pytest.raises(cli.ColonyError, match="builder-4 did not open: this computer runs its most helpers, 3"):
        opens("builder-4")
    joining = argparse.Namespace(name="builder-4", person="ana", account="team", dry_run=False, here=False)
    with pytest.raises(hosting.NoRoom, match="builder-4 did not open: this computer runs its most helpers, 3"):
        cli.launch(config, joining, "builder-4", "builder", "go")  # `colony join` and every other caller too
    capacity.forget_opening(config, ["builder-1"])  # `colony stop builder-1` frees its slot at once
    opens("builder-4")
    later = time.time() + capacity.OPENING
    assert capacity.local_helpers(config, [], now=later) == []  # one that never started stops counting


def test_two_helpers_opened_at_once_never_both_take_the_last_slot(host, monkeypatch):
    """Review of #595: the count and the helper's note were two steps with no lock, so two opens at once could both
    count 2 helpers on a cap of 3 and both open. launch now counts and notes under one lock."""
    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=10, week=10)
    config = load("[machine]\nmax_helpers = 3\n")
    stub(host.parent, "claude", "exit 0")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)  # a background session
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(8, 32, 24, 100, 0.5))
    for n in (1, 2):
        capacity.remember_opened(config, f"builder-{n}", "builder", "main", "ana", "")

    def slow_listing(config):  # each count takes a while, so the two opens overlap
        time.sleep(0.5)
        return []
    monkeypatch.setattr(cli, "recent_sessions", slow_listing)
    results = {}

    def opens(name: str) -> None:
        args = argparse.Namespace(name=name, person="ana", account="team", dry_run=False, here=False)
        try:
            results[name] = cli.launch(config, args, name, "builder", "go")
        except hosting.NoRoom as e:
            results[name] = str(e)
    threads = [threading.Thread(target=opens, args=(f"builder-{n}",)) for n in (3, 4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(map(str, results.values())) == ["0", f"builder-{4 if results['builder-3'] == 0 else 3} did not "
                                                       "open: this computer runs its most helpers, 3"]
    assert len(capacity.local_helpers(config, [])) == 3


def test_open_past_the_load_limit_goes_at_once_to_a_live_host_with_a_free_slot(host, monkeypatch):
    """Bench run 2026-12-02-4: `colony open` on a Mac at load 86 on 18 cores waited about 12 minutes in the load queue
    while a host reported 2 free slots, and reached the host only once the load dropped: it waited for this
    computer's load before it asked whether a host takes the session."""
    from colony import hosting

    for name in ("main", "team", "spare"):
        usage(host.parent / name, five=10, week=10)
    config = load()
    zerzar = presence.Status("host-zerzar", "host", computer="zerzar",
                             host={"open_now": 2, "load": 5.6, "cores": 32,
                                   "accounts": [{"name": name} for name in ("main", "team", "spare")]})
    monkeypatch.setattr(presence, "everyone", lambda config: ([zerzar], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(4, 16, 12, 100, 8.0))  # past its limit
    monkeypatch.setattr(capacity, "cores", lambda: 4)
    monkeypatch.setattr(capacity, "wait_for_room",
                        lambda limit, note: pytest.fail("waited for this computer's load though a host has room"))
    sent = []
    monkeypatch.setattr(hosting, "request_open",
                        lambda config, args, chosen, session, role, title, prompt: sent.append(chosen.computer) or 0)
    args = argparse.Namespace(name="builder-5", person="ana", account=None, dry_run=False, here=False)
    assert cli.open_builder(config, args) == 0
    assert sent == ["zerzar"]


def test_a_limit_noted_before_its_reading_was_fresh_learns_its_reset_from_the_next_reading(home, monkeypatch):
    config = {"project": {"name": "demo"}, "accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    capacity.write_limited(config, {"builder-2": {"account": "main", "at": time.time() - 3600, "resets_at": None}})
    usage(home / "main", five=100, five_resets_in=timedelta(hours=2))
    assert capacity.wake_due(config) == []
    assert abs(capacity.limited(config)["builder-2"]["resets_at"] - (time.time() + 7200)) < 60


def test_a_helper_colony_stop_ended_is_never_opened_again_after_a_sleep(host, monkeypatch):
    from colony import stop, transport

    config = load()
    agent = running("builder-1", host.parent / "team", session="sid-1")
    capacity.remember_seen(config, [agent])
    monkeypatch.setattr(cli, "running_sessions", lambda config: [agent])
    monkeypatch.setattr(stop, "stop_background", lambda agent: None)
    monkeypatch.setattr(stop, "uncommitted", lambda config, agent: "")
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: 7)
    assert stop.stop(config, argparse.Namespace(names=["builder-1"], force=False)) == 0
    assert capacity.read("demo", "seen") == {}


def test_a_named_leads_limit_wakes_it_with_a_line_it_takes_from_colony(home, monkeypatch):
    config = {"project": {"name": "demo"}, "accounts": {"main": {"config_dir": str(home / "main"), "person": "ana"}}}
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    assert capacity.note_limited(config, cli.LEAD, "rate_limit")
    record = capacity.limited(config)["ana-main-lead"]
    record["at"], record["resets_at"] = time.time() - 7200, time.time() - 600
    capacity.write_limited(config, {"ana-main-lead": record})
    wait.write_json(wait.state_path("demo", "ana-main-lead"), {"polled_at": time.time()})
    posted = []
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: posted.append((to, sender)))
    assert capacity.wake_due(config)[0].endswith("sent it a line, which its wait delivers")
    assert posted == [("ana-main-lead", "colony")]  # a lead skips the lines it signed itself
    lead = wait.Session("lead", frozenset({"ana-main-lead"}))
    assert wait.taken("for ana-main-lead: urgent: carry on (from colony)", lead, "5") == \
        [("for ana-main-lead: urgent: carry on (from colony)", True)]


def test_a_limit_inside_claude_code_starts_one_follower_to_wake_it_at_the_reset(host, monkeypatch):
    config = load()
    stub(host.parent, "claude", "exit 0")
    started = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: started.append(argv[2:]))
    assert capacity.note_limited(config, "builder-2", "rate_limit") and started == []  # outside Claude Code
    monkeypatch.setenv("CLAUDECODE", "1")
    assert capacity.note_limited(config, "builder-2", "rate_limit")
    assert started == [[cli.NAME, "wake", "--follow"]]


def test_a_queued_wave_ends_once_replaced_or_met_and_its_fallback_never_asks_a_host(host, monkeypatch, capsys):
    """At 02:56 on 2026-12-02 a wave queued by an earlier `colony helpers 2 --open` replayed as two host open requests,
    builder-9 and builder-11, which no lead asked for. A newer `colony helpers --open` of its lead replaces it, and it
    ends once the lead has the helpers it asked for. A queued wave asks the computer with the most room since bench
    run 2026-12-02-6, where the busy Mac's queue never reached Zerzar; only the fallback for a request no host
    answered, --here-only, never asks a host."""
    config = load("[pool]\nwave = 2\n")
    asked_hosts = []
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: None)
    wave_world(monkeypatch)
    monkeypatch.setattr(cli, "launch", lambda config, args, name, role, prompt: asked_hosts.append(args.hosts) or 0)
    args = argparse.Namespace(count=1, taken="", lead="ana-web-lead", person="ana", account=None, asked=0)
    assert capacity.open_later(config, args) == 0
    fallback = argparse.Namespace(count=1, taken="", lead="ana-web-lead", person="ana", account=None, asked=0,
                                  here_only=True)
    assert capacity.open_later(config, fallback) == 0
    assert asked_hosts == [True, False]  # the queued wave may ask a host; the fallback opened here, with no request
    capacity.note_wave(config, "ana-web-lead", 2, pid=101, asked=3)
    mine = [presence.Status(f"builder-{n}", "helper", lead="ana-web-lead") for n in (1, 2)]
    assert capacity.wave_ended(config, "ana-web-lead", pid=101, alive=mine) == ""
    assert capacity.wave_ended(config, "ana-web-lead", pid=101, alive=[*mine, mine[0]]) == (
        "ana-web-lead already has the 3 helpers it asked for")
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: None)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    newer = argparse.Namespace(count=1, open=True, paste=False, person="ana", account=None, dry_run=False)
    assert cli.helpers(config, newer) == 0
    assert capacity.waves(config)["101"].get("cancelled")
    assert "Dropped 2 queued helpers of an earlier" in capsys.readouterr().out


def limited_world(host, monkeypatch, team_week=10, spare_week=10):
    """builder-2 stopped on main's weekly limit three days before its reset, holding card #42, with its conversation
    in main's folder; team and spare have `team_week` and `spare_week` percent of their weekly room used."""
    config = load()
    usage(host.parent / "main", five=20, week=100)
    usage(host.parent / "team", five=10, week=team_week)
    usage(host.parent / "spare", five=10, week=spare_week)
    talk = host.parent / "main" / "projects" / "-x-demo"
    (talk / "sid-2").mkdir(parents=True)
    (talk / "sid-2.jsonl").write_text('{"turn": 1}\n')
    (talk / "sid-2" / "tool.txt").write_text("output")
    capacity.write_limited(config, {"builder-2": {"session": "sid-2", "account": "main", "at": time.time() - 600,
                                                  "resets_at": time.time() + 3 * 24 * 3600}})
    capacity.remember_opened(config, "builder-2", "builder", "main", "ana", "ana-web-lead")
    from colony import watch

    watch.set_intent("demo", "builder-2", "working", "#42")
    agent = running("builder-2", host.parent / "main", session="sid-2")
    monkeypatch.setattr(cli, "running_sessions", lambda config: [agent])
    monkeypatch.setattr(presence, "local", lambda config: [])
    return config, agent


def test_a_session_out_of_room_moves_itself_to_an_account_with_room_keeping_its_name_and_conversation(host,
                                                                                                    monkeypatch):
    """Card #4255: a lead or helper whose account had no weekly room left kept running there, holding its card,
    though it could not work. Its limit's wake moves it to the account with room, with its conversation."""
    from colony import recover, stop

    config, agent = limited_world(host, monkeypatch, team_week=10, spare_week=90)
    reopened, stopped = [], []
    monkeypatch.setattr(recover, "reopen", lambda config, entry, note, dry_run=False: reopened.append((entry, note)) or 0)
    monkeypatch.setattr(stop, "stop_background", lambda agent: stopped.append(agent["sessionId"]))
    [line] = capacity.wake_due(config)
    assert line.startswith("builder-2: account main has no room; moved it to account team, with its conversation")
    [(entry, note)] = reopened
    assert (entry["name"], entry["id"], entry["account"], entry["config_dir"]) == \
        ("builder-2", "sid-2", "team", config["accounts"]["team"]["config_dir"])
    assert "moved this session to account team" in note
    moved = host.parent / "team" / "projects" / "-x-demo"
    assert (moved / "sid-2.jsonl").read_text() == '{"turn": 1}\n' and (moved / "sid-2" / "tool.txt").exists()
    assert stopped == ["sid-2"]  # the copy on main stops once the one on team runs
    assert capacity.limited(config) == {}
    assert capacity.read("demo", "opened")["builder-2"]["account"] == "team"  # a later restart opens it there


def test_a_session_out_of_room_with_no_account_with_room_gives_back_its_card_once(host, monkeypatch):
    """Card #4255: with no account with room, the session holds no card it can't work: its card goes back to its
    lead in one line, once, and its limit still wakes it at the reset."""
    from colony import recover, watch

    config, agent = limited_world(host, monkeypatch, team_week=100, spare_week=100)
    monkeypatch.setattr(recover, "reopen", lambda *args, **kwargs: pytest.fail("no account has room to move to"))
    posted = []
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: posted.append((to, sentence, sender)))
    [line] = capacity.wake_due(config)
    assert line.startswith("builder-2: builder-2 is out of room on every account for ")
    assert line.endswith("so it gave back card #42 to its lead: hand it to a helper with room")
    assert [(to, sender) for to, _, sender in posted] == [("ana-web-lead", "builder-2")]
    assert posted[0][1].startswith("urgent: builder-2 is out of room on every account")
    assert watch.read_intent("demo", "builder-2")["intent"] == "holding"
    assert capacity.wake_due(config) == [] and len(posted) == 1  # one line, not one each pass
    assert "builder-2" in capacity.limited(config)  # still woken at its reset
