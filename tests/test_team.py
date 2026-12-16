"""Tests for spinning up the team: builders only as helpers, the lead's own account used last, the subagent guard,
live readings before every placement, planning around resets, and finding accounts (plan tasks 80 to 85)."""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import stub_path
from colony import cli, guards

PACKAGE = Path(__file__).resolve().parent.parent / "colony"
AGENT_GUARD = PACKAGE / "hooks" / "agent_guard.py"


def agent_guard():
    """The subagent guard script as a module."""
    spec = importlib.util.spec_from_file_location("colony_agent_guard", AGENT_GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 82. The subagent guard


@pytest.fixture
def session(tmp_path, monkeypatch):
    """A repo with a Colony config, a HOME, and a Claude Code transcript whose subagents folder the test fills."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = tmp_path / "repo"
    (repo / ".colony").mkdir(parents=True)
    (repo / ".colony" / "colony.toml").write_text('[project]\nname = "demo"\n')
    transcript = tmp_path / "projects" / "demo" / "sid-1.jsonl"
    (transcript.with_suffix("") / "subagents").mkdir(parents=True)
    transcript.write_text("{}\n")
    return {"repo": repo, "transcript": transcript}


def subagent(session, agent: str, call: str, finished: bool = False, age: float = 0.0) -> None:
    """One subagent's files beside the session's transcript, as Claude Code writes them."""
    folder = session["transcript"].with_suffix("") / "subagents"
    meta = {"agentType": "general-purpose", "description": "a piece", "toolUseId": call,
            **({"finished": True} if finished else {})}
    (folder / f"agent-{agent}.meta.json").write_text(json.dumps(meta))
    log = folder / f"agent-{agent}.jsonl"
    log.write_text("{}\n")
    if age:
        os.utime(log, (time.time() - age, time.time() - age))


def call(session, tool="Agent", use="toolu_new", session_id="sid-1") -> dict:
    return {"tool_name": tool, "tool_use_id": use, "session_id": session_id, "cwd": str(session["repo"]),
            "transcript_path": str(session["transcript"]), "tool_input": {"description": "x", "prompt": "y"}}


def run_guard(payload: dict, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(AGENT_GUARD)], input=json.dumps(payload), capture_output=True,
                          text=True, env={"PATH": os.environ["PATH"], **env})


def test_the_subagent_guard_refuses_a_leads_call_past_the_cap_and_points_to_helpers(session):
    subagent(session, "a1", "toolu_1")
    subagent(session, "a2", "toolu_2")
    run = run_guard(call(session), {"HOME": str(session["repo"].parent), "COLONY_SESSION": "lead"})
    assert run.returncode == 2
    assert "already runs 2 subagents" in run.stderr and "[subagents] max_running = 2" in run.stderr
    assert "colony helpers <n> --open" in run.stderr and "colony open <name>" in run.stderr


def test_the_subagent_guard_lets_a_call_under_the_cap_run_and_ignores_other_tools(session):
    subagent(session, "a1", "toolu_1")
    env = {"HOME": str(session["repo"].parent), "COLONY_SESSION": "builder-1"}
    assert run_guard(call(session), env).returncode == 0
    subagent(session, "a2", "toolu_2")
    subagent(session, "a3", "toolu_3")
    assert run_guard(call(session, tool="Bash"), env).returncode == 0
    refused = run_guard(call(session, use="toolu_4"), env)
    assert refused.returncode == 2 and "wait for one of yours to finish" in refused.stderr
    assert "helpers <n> --open" not in refused.stderr  # a helper's refusal speaks to a helper


def test_a_session_outside_colony_is_never_capped(session):
    for n in range(4):
        subagent(session, f"a{n}", f"toolu_{n}")
    assert run_guard(call(session), {"HOME": str(session["repo"].parent)}).returncode == 0


def test_finished_and_long_quiet_subagents_no_longer_count(session, monkeypatch):
    guard = agent_guard()
    monkeypatch.setenv("COLONY_SESSION", "lead")
    subagent(session, "done", "toolu_1", finished=True)
    subagent(session, "dead", "toolu_2", age=(guard.STALE_MINUTES + 1) * 60)
    subagent(session, "live", "toolu_3")
    assert guard.decide(call(session)) == (True, "")


def test_calls_let_through_count_until_their_files_show_up(session, monkeypatch):
    """Calls made side by side start before Claude Code writes their files: the guard counts its own."""
    guard = agent_guard()
    monkeypatch.setenv("COLONY_SESSION", "lead")
    now = time.time()
    assert guard.decide(call(session, use="toolu_1"), now)[0]
    assert guard.decide(call(session, use="toolu_2"), now)[0]
    assert not guard.decide(call(session, use="toolu_3"), now)[0]
    subagent(session, "a1", "toolu_1", finished=True)  # the first one ran and finished
    assert guard.decide(call(session, use="toolu_3"), now + 1)[0]
    assert guard.decide(call(session, use="toolu_4"), now + guard.GRACE + 1)[0]  # the rest never started


def test_the_cap_comes_from_the_local_file_then_the_tracked_one(session, monkeypatch):
    guard = agent_guard()
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    repo = session["repo"]
    (repo / ".colony" / "colony.toml").write_text('[project]\nname = "demo"\n[subagents]\nmax_running = 0\n')
    allowed, refusal = guard.decide(call(session))
    assert not allowed and "max_running = 0" in refusal
    (repo / ".colony" / "colony.local.toml").write_text("[subagents]\nmax_running = 3  # mine\n")
    assert guard.cap(str(repo)) == 3


def test_the_cap_reads_without_tomllib_on_an_older_python(session, monkeypatch):
    guard = agent_guard()
    monkeypatch.setitem(sys.modules, "tomllib", None)  # `import tomllib` raises ImportError, as on Python 3.9
    text = '[project]\nname = "demo"\n\n[subagents]\n# a comment\nmax_running = 1  # one\n\n[watch]\nmax_running = 9\n'
    assert guard.cap_in(text) == 1
    assert guard.cap_in('[watch]\nmax_running = 9\n') is None


def test_a_lead_a_person_opened_is_known_by_its_saved_identity(session, monkeypatch):
    guard = agent_guard()
    sessions = session["repo"].parent / ".colony" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "sid-1.json").write_text(json.dumps({"COLONY_SESSION": "lead", "COLONY_LEAD": "ana-main-lead"}))
    subagent(session, "a1", "toolu_1")
    subagent(session, "a2", "toolu_2")
    allowed, refusal = guard.decide(call(session))
    assert not allowed and "A lead or an orchestrator never builds through subagents" in refusal


def test_colony_installs_the_subagent_guard_with_its_other_hooks(tmp_path, monkeypatch):
    entries = {(event, matcher, marker) for event, matcher, _, marker in guards.hook_entries()}
    assert ("PreToolUse", "Agent|Task", f"{cli.DIR}/hooks/agent_guard.py") in entries
    plugin = guards.plugin_hooks()["hooks"]["PreToolUse"]
    assert plugin[1]["matcher"] == "Agent|Task"
    assert '"${CLAUDE_PLUGIN_ROOT}/colony/hooks/agent_guard.py"' in plugin[1]["hooks"][0]["command"]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    assert guards.install({}, argparse.Namespace(dry_run=False)) == 0
    assert (tmp_path / cli.DIR / "hooks" / "agent_guard.py").read_text() == AGENT_GUARD.read_text()
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert any(group.get("matcher") == "Agent|Task" for group in settings["hooks"]["PreToolUse"])


# The shared world for 81 to 85: three accounts of one person, from the capacity tests

from test_capacity import CONFIG, home, host, load, running  # noqa: E402,F401  (home and host are fixtures)
from colony import accounts, capacity, forecast, presence, statuspage, watch  # noqa: E402


def reading(folder: Path, five=None, week=None, five_resets_in=timedelta(hours=3), week_resets_in=timedelta(days=3),
            read_ago: float = 0.0, signed_in: bool = True) -> None:
    """Save a usage reading in an account folder as Claude Code does, with the time it was fetched."""
    now = datetime.now(timezone.utc)
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resets_at": (now + five_resets_in).isoformat()}
    if week is not None:
        windows["seven_day"] = {"utilization": week, "resets_at": (now + week_resets_in).isoformat()}
    state = {"cachedUsageUtilization": {"utilization": windows, "fetchedAtMs": (time.time() - read_ago) * 1000}}
    if signed_in:
        state["oauthAccount"] = {"accountUuid": "x"}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".claude.json").write_text(json.dumps(state))


def history(config: dict, name: str, points: list[tuple[float, float, int]], resets_in=timedelta(hours=3)) -> None:
    """Kept readings for an account: (minutes ago, 5-hour percent used, helpers) each, in one 5-hour window."""
    resets = (datetime.now(timezone.utc) + resets_in).timestamp()
    held = forecast.history(config)
    held[name] = [{"at": time.time() - ago * 60, "five_hour": [used, resets], "helpers": helpers}
                  for ago, used, helpers in points]
    capacity.wait.write_json(capacity.state(config["project"]["name"], forecast.HISTORY), held)


def ana(account=None) -> argparse.Namespace:
    return argparse.Namespace(person="ana", account=account)


# 81. The lead's own account takes its place in the ranking, and keeps the lead room


def test_a_live_leads_own_account_takes_its_place_in_the_soonest_reset_ranking(host):
    """The person's call on review finding 7: every account is used by its limits and reset times. Three accounts at
    5% of the week, the lead's resetting tomorrow and the others in 5 and 6 days: the lead's goes first, use it or
    lose it, under its cap one lower; then the next soonest reset."""
    reading(host.parent / "main", five=5, week=5, week_resets_in=timedelta(days=1))
    reading(host.parent / "team", five=5, week=5, week_resets_in=timedelta(days=5))
    reading(host.parent / "spare", five=5, week=5, week_resets_in=timedelta(days=6))
    config = load()  # [pool] order "reset", the default
    leads = capacity.lead_accounts(config, [presence.Status("ana-main-lead", "lead", account="main")])
    assert leads == {"main": ["ana-main-lead"]}
    counts = {"main": set(), "team": set(), "spare": set()}
    name, _, why = capacity.helper_account(config, ana(), counts, leads)
    assert name == "main" and why.startswith(f"{capacity.SHARED} ana-main-lead") and "helpers 0 of 2" in why, why
    counts["main"] = {"builder-1", "builder-2"}  # the lead's account at its cap one lower: the next soonest reset
    assert capacity.helper_account(config, ana(), counts, leads)[0] == "team"
    counts["main"] = set()
    reading(host.parent / "main", five=5, week=5, week_resets_in=timedelta(days=6, hours=12))
    assert capacity.helper_account(config, ana(), counts, leads)[0] == "team"  # the lead's resets last now
    assert capacity.helper_account(config, ana("main"), counts, leads)[0] == "main"  # --account still wins


def test_when_every_account_runs_a_lead_or_the_orchestrator_a_helper_still_opens_where_there_is_room(host):
    """Regression (audit, Job B finding 4): with the orchestrator and its group leads on every account, no helper
    opened. A helper shares a lead's own account with room, and the why says whose it is."""
    reading(host.parent / "main", five=10, week=95)  # out of room for the week
    for name in ("team", "spare"):
        reading(host.parent / name, five=10, week=10)
    config = load('[pool]\norder = "listed"\n')
    kept = {"main": ["ana-orchestrator"], "team": ["ana-auth-lead"], "spare": ["ana-ui-lead"]}
    found, why = capacity.place(config, ana(), {}, kept)
    assert found is not None and found[0] in ("team", "spare"), why
    assert found[2].startswith(f"{capacity.SHARED} ana-{'auth' if found[0] == 'team' else 'ui'}-lead"), found[2]
    assert "helpers 0 of 2" in found[2]  # one fewer than the cap of 3, so the lead keeps room


def test_the_lead_that_runs_the_command_keeps_its_own_account(host, monkeypatch):
    config = load()
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host.parent / "team"))
    assert capacity.lead_accounts(config, []) == {"team": ["lead"]}
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    assert capacity.lead_accounts(config, []) == {}


@pytest.mark.parametrize("alone", [False, True])
def test_helpers_share_a_leads_own_account_under_a_cap_one_lower_with_one_warning(host, monkeypatch, capsys, alone):
    """The person's call on review finding 7: every account is used by its room, the lead's own too. With several
    accounts or one, helpers share the lead's, under a cap one lower, with one warning. [pool] share_lead_accounts =
    true gives it the full cap."""
    for name in ("main", "team", "spare"):
        reading(host.parent / name, five=10, week=10)
    config = load("[pool]\nmax_busy = 2\n")
    here = [running(f"builder-{n}", host.parent / name) for n, name in enumerate(("team", "team", "spare", "spare"))]
    if alone:
        config["people"]["ana"]["accounts"] = ["main"]
    monkeypatch.setattr(presence, "everyone",
                        lambda config: ([presence.Status("ana-main-lead", "lead", account="main")], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: here)
    args = argparse.Namespace(name="builder-5", person="ana", account=None, dry_run=True, here=False)
    assert cli.open_builder(config, args) == 0 and args.account == "main"
    out = capsys.readouterr().out
    assert out.count("Warning: account main is ana-main-lead's own, so helpers share it with the lead") == 1
    assert "at most 1 at once" in out and "Put this one in [pool] reserve" in out
    here.append(running("builder-5", host.parent / "main"))  # the lead's account at its lower cap: no more there
    args.account = None
    with pytest.raises(cli.ColonyError, match="main is ana-main-lead's own and runs 1 helpers, the most it takes"):
        cli.open_builder(config, args)
    shared = load("[pool]\nmax_busy = 2\nshare_lead_accounts = true\n")
    if alone:
        shared["people"]["ana"]["accounts"] = ["main"]
    args.account = None
    assert cli.open_builder(shared, args) == 0 and args.account == "main"  # the full cap of 2
    assert "Warning" not in capsys.readouterr().out


def test_with_the_other_accounts_out_of_room_a_helper_opens_on_the_leads_own_with_room(host):
    """The person's case: two accounts at 95% of the week and the lead's at 5%. Helpers open on the lead's account,
    which has the room, rather than waiting days for the others to reset."""
    reading(host.parent / "main", five=5, week=5)
    for name in ("team", "spare"):
        reading(host.parent / name, five=10, week=95)
    config = load('[pool]\norder = "listed"\n')
    found, why = capacity.place(config, ana(), {}, {"main": ["ana-main-lead"]})
    assert found is not None and found[0] == "main", why
    assert found[2].startswith(f"{capacity.SHARED} ana-main-lead"), found[2]


def test_with_every_account_out_of_room_helpers_wait_for_the_soonest_reset(host):
    """With the other accounts out of room and the lead's own out too, a helper waits for the soonest reset, as
    open-later does for NO_FIT."""
    for name in ("main", "team", "spare"):
        reading(host.parent / name, five=97, week=10, five_resets_in=timedelta(hours=1))
    config = load('[pool]\norder = "listed"\n')
    found, why = capacity.place(config, ana(), {}, {"main": ["ana-main-lead"]})
    assert found is None and why.startswith(capacity.NO_FIT), why
    assert "team and spare are out of room until their windows reset" in why


@pytest.fixture
def lead_on_main(host, monkeypatch):
    """Three accounts with room, listed main first, and a live lead, ana-main-lead, on main."""
    for name in ("main", "team", "spare"):
        reading(host.parent / name, five=10, week=10)
    monkeypatch.setattr(presence, "everyone",
                        lambda config: ([presence.Status("ana-main-lead", "lead", account="main")], [], ""))
    monkeypatch.setattr(presence, "local", lambda config, now=None: [presence.Status("ana-main-lead", "lead",
                                                                                      account="main")])
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    return '[pool]\norder = "listed"\n'


def test_researchers_spec_agents_and_testers_keep_the_lead_its_room(lead_on_main, host, capsys):
    """Task 81's gap: a lead's researcher, spec agent or tester took the plain pick, main, the lead's own account,
    with no room kept for the lead. It now opens as any helper does (capacity.place): main's 5-hour window at 70%
    with an hour to its reset fits one more session, but not the lead's 10% too."""
    reading(host.parent / "main", five=70, week=10, five_resets_in=timedelta(hours=1))
    load(lead_on_main)
    assert cli.main(["research", "Which queue fits?", "--dry-run", "--person", "ana"]) == 0
    assert "dry run: researcher on account team" in capsys.readouterr().out
    load(lead_on_main + "share_lead_accounts = true\n")
    assert cli.main(["research", "Which queue fits?", "--dry-run", "--person", "ana"]) == 0
    assert "dry run: researcher on account main" in capsys.readouterr().out


def test_the_helpers_question_names_the_account_a_helper_would_open_on(lead_on_main, host, capsys):
    """Task 81's gap: `colony helpers <n>` without --open named the plain pick's account, the lead's own, even where
    the lead would keep no room."""
    reading(host.parent / "main", five=70, week=10, five_resets_in=timedelta(hours=1))
    config = load(lead_on_main)
    args = argparse.Namespace(count=2, open=False, paste=False, person="ana", account=None, dry_run=False)
    assert cli.helpers(config, args) == 0
    out = capsys.readouterr().out
    assert "Open them myself on team, or you paste?" in out and "on main" not in out


def test_a_batchs_agents_take_a_leads_own_account_only_while_the_lead_keeps_room(lead_on_main, host, monkeypatch):
    """Task 81's gap: a batch's reviewer, fixer and walker ran on the plain pick, and a rate-limited one moved to any
    account with room, the lead's own among them, with no room kept for the lead. Both now take a live lead's account
    in its place in the ranking only while the lead keeps its room."""
    from colony import batch

    config = load(lead_on_main)  # listed: main, the lead's own, first
    args = argparse.Namespace(person="ana", account=None)
    name, _, why = capacity.agent_account(config, args)
    assert name == "main" and why.startswith(f"{capacity.SHARED} ana-main-lead"), why
    reading(host.parent / "main", five=70, week=10, five_resets_in=timedelta(hours=1))  # the lead would keep < 10%
    assert batch._account(config, args)[0] == "team"
    assert capacity.agent_account(load(lead_on_main + "share_lead_accounts = true\n"), args)[0] == "main"
    alone = load(lead_on_main)
    alone["people"]["ana"]["accounts"] = ["main"]
    assert capacity.agent_account(alone, args)[0] == "main"  # the person's only account
    b = batch.Batch(config, "b1", {}, "main", Path.cwd(), ("team", str(Path.cwd())), person="ana")
    monkeypatch.setattr(batch.Batch, "save", lambda self: None)
    batch.switch_account(b, "team", "review")
    assert b.account[0] == "spare"  # main would leave its lead too little
    reading(host.parent / "main", five=10, week=10)
    batch.switch_account(b, "spare", "review")
    assert b.account[0] == "main"  # the lead's own has room again, rather than stopping the batch
    with pytest.raises(batch.Stop, match="no other account of ana's has room"):
        batch.switch_account(b, "main", "review")


def test_joining_in_session_on_a_leads_own_account_warns_in_one_line(lead_on_main, monkeypatch, capsys):
    """Task 81's gap: `colony join --in-session` makes the session a helper on whatever account it runs on, and a
    session can't change its account; on a live lead's own account it now says so, once, in plain words."""
    from colony import boot

    config = load(lead_on_main)
    monkeypatch.setattr(cli, "tell_lead_joined", lambda config, lead, name: None)
    monkeypatch.setattr(boot, "helper_brief", lambda config, lead="", fetch=False: "")
    monkeypatch.setattr(presence, "mine", lambda *args: (_ for _ in ()).throw(cli.ColonyError("offline")))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(Path(config["accounts"]["main"]["config_dir"]).expanduser()))
    args = argparse.Namespace(lead=None, person="ana", in_session=True, dry_run=False, account=None)
    assert cli.join(config, args) == 0
    out = capsys.readouterr().out
    assert out.count("Warning: this session runs on account main, ana-main-lead's own") == 1
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(Path(config["accounts"]["team"]["config_dir"]).expanduser()))
    assert cli.join(config, args) == 0 and "Warning" not in capsys.readouterr().out


def test_colony_capacity_marks_the_account_kept_for_a_lead(host, monkeypatch, capsys):
    config = load()
    reading(host.parent / "main", five=10, week=10)
    monkeypatch.setattr(presence, "everyone",
                        lambda config: ([presence.Status("ana-main-lead", "lead", account="main")], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    assert capacity.show(config, argparse.Namespace(person="ana", json=False)) == 0
    out = capsys.readouterr().out
    assert "- main: 5h 10%" in out and "Shared with ana-main-lead, its own account: helpers open here in its turn, " \
        "at most 2 at once, and only while the lead keeps its room" in out


# 83. Live usage before every placement


def test_a_reading_past_its_staleness_limit_never_places_a_session(host):
    reading(host.parent / "main", five=0, week=0, read_ago=2 * 3600)  # looks empty, but it is two hours old
    reading(host.parent / "team", five=50, week=50)
    reading(host.parent / "spare", five=60, week=60)
    config = load('[pool]\norder = "listed"\n')
    tier, _, why = capacity.judge(config, "main", datetime.now(timezone.utc))
    assert tier == 1 and "its last reading is 2 h old, past [pool] stale_minutes (15)" in why
    assert cli.pick(config, "ana")[0] == "team"
    assert cli.pick(load('[pool]\norder = "listed"\nstale_minutes = 180\n'), "ana")[0] == "main"


def test_the_staleness_limit_is_never_shorter_than_a_readings_refresh(host):
    with pytest.raises(cli.ColonyError, match="stale_minutes is a number of at least 10"):
        capacity.policy(load("[pool]\nstale_minutes = 5\n"))


def test_every_room_line_says_how_old_its_reading_is(host):
    reading(host.parent / "main", five=40, week=63, read_ago=180)
    assert cli.room_text("main", str(host.parent / "main")).endswith(", read 3 min ago")


def test_the_watch_and_the_status_page_show_each_readings_age(host, monkeypatch):
    reading(host.parent / "main", five=40, week=63, read_ago=180)
    reading(host.parent / "team", five=10, week=10, read_ago=2 * 3600)
    config = load()
    lines = forecast.account_lines(config)
    assert lines[0].startswith("main: 5h 40% (resets ") and lines[0].endswith("read 3 min ago")
    assert "read 2 h ago: stale, past [pool] stale_minutes (15)" in lines[1] and lines[2] == "spare: no reading"
    page = statuspage.render(config, {}, watch.settings(config), time.time())
    assert "## Accounts" in page and "- main: 5h 40%" in page and ", read at " in page
    monkeypatch.setattr(watch, "team_now", lambda config, now: ({}, ""))
    monkeypatch.setattr("colony.progress.cards_or_note", lambda config: ([], "no board"))
    args = argparse.Namespace(json=False, page=False, folded=False)
    out = io_run(lambda: watch.watch_command(config, args))
    assert "Accounts on this computer:" in out and "- main: 5h 40%" in out and "read 3 min ago" in out


def io_run(command) -> str:
    """What a command prints."""
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        command()
    return buffer.getvalue()


# 84. Plan around resets


def test_the_burn_rate_comes_from_successive_readings_overall_and_per_helper(host):
    config = load()
    history(config, "main", [(50, 20, 2), (30, 30, 2), (0, 40, 2)])
    found = forecast.burn(forecast.history(config)["main"], "five_hour")
    assert round(found.rate) == 24 and found.helpers == 2 and round(found.per_helper) == 12
    history(config, "team", [(3, 20, 1), (0, 21, 1)])  # three minutes apart make no rate yet
    assert forecast.burn(forecast.history(config)["team"], "five_hour") is None


def test_a_helper_that_would_run_an_account_out_before_its_reset_opens_on_another(host):
    reading(host.parent / "main", five=60, week=10, five_resets_in=timedelta(hours=3))
    reading(host.parent / "team", five=10, week=10)
    config = load('[pool]\norder = "listed"\n')
    history(config, "main", [(40, 47, 2), (0, 60, 2)])  # about 20% an hour with 2 helpers
    counts = {"main": {"builder-1", "builder-2"}, "team": set(), "spare": set()}
    fit, why = forecast.fits(config, "main", 3)
    assert not fit and "3 helpers on main would run its 5-hour window out around" in why
    name, _, why = capacity.helper_account(config, ana(), counts, {})
    assert name == "team" and "it lasts to its 5-hour reset" in why


def test_helpers_that_fit_nowhere_wait_for_the_soonest_reset(host, monkeypatch):
    reading(host.parent / "main", five=70, week=10, five_resets_in=timedelta(hours=2))  # 2 helpers: 20% an hour
    config = load('[pool]\norder = "listed"\nwave = 1\nreserve = ["team", "spare"]\n')  # main alone takes helpers
    found, why = capacity.place(config, ana(), {"main": {"builder-1"}}, {})
    assert found is None and why.startswith(capacity.NO_FIT)
    resets = forecast.next_reset(config, "ana")
    slept, waves = [], [(0, why), (1, "")]
    monkeypatch.setattr(capacity, "SLEEP", slept.append)
    monkeypatch.setattr(capacity, "open_wave", lambda config, args, count, taken: waves.pop(0))
    assert capacity.open_later(config, argparse.Namespace(count=1, taken="", person="ana", account=None)) == 0
    assert slept[0] == 60  # the first wave of open-later, [pool] wave_seconds after the first one
    assert abs(slept[1] - (resets + capacity.LIMIT_GRACE - time.time())) < 5  # the next wave starts at the reset


def test_accounts_with_room_and_a_fresh_window_take_helpers_though_a_guessed_pace_runs_out_hours_ahead(host):
    """`colony helpers 3 --open` waited with NO_FIT while the accounts stood at 6%, 1% and 13%
    of their 5-hour windows. Each was a live lead's own account with no readings yet, so the fit counted the lead and
    the helper at the [pool] helper_rate guess, 20% an hour, and projected a run-out about 4 hours ahead, before the
    reset 4.5 hours ahead. A run-out that far off must not hold a helper back: later waves read the account again."""
    for name, used in (("main", 6), ("team", 1), ("spare", 13)):
        reading(host.parent / name, five=used, week=10, five_resets_in=timedelta(hours=4, minutes=30))
    config = load('[pool]\norder = "listed"\n')
    leads = {name: [f"ana-{name}-lead"] for name in ("main", "team", "spare")}
    found, why = capacity.place(config, ana(), {"main": set(), "team": set(), "spare": set()}, leads)
    assert found is not None and found[0] == "main" and why == "", why
    # A run-out within the horizon still refuses: 70% used at the same guess runs out in about 45 minutes.
    reading(host.parent / "main", five=70, week=10, five_resets_in=timedelta(hours=4, minutes=30))
    assert not forecast.fits(config, "main", 1, lead=True)[0]
    # The weekly pace never divides by an average below one helper: a lead that ran alone for most of a day at 1% of
    # the week an hour, beside one helper for a quarter of it, paced one helper at 4% an hour, and refused.
    reading(host.parent / "team", five=1, week=20, week_resets_in=timedelta(days=3))
    resets = (datetime.now(timezone.utc) + timedelta(days=3)).timestamp()
    held = forecast.history(config)
    held["team"] = [{"at": time.time() - ago * 3600, "seven_day": [20 - ago, resets], "helpers": helpers}
                    for ago, helpers in ((4, 0), (3, 0), (2, 0), (0, 1))]
    capacity.wait.write_json(capacity.state(config["project"]["name"], forecast.HISTORY), held)
    found = forecast.outlook(config, "team", "seven_day", helpers=1, held=forecast.history(config), running=0)
    assert round(found.rate) == 1, found


def test_the_leads_wait_warns_ahead_in_plain_words_and_names_where_to_move_helpers(host, monkeypatch):
    reading(host.parent / "main", five=60, week=10, five_resets_in=timedelta(hours=3))
    reading(host.parent / "team", five=5, week=10)
    config = load()
    history(config, "main", [(40, 40, 3), (0, 60, 3)])  # 30% an hour with 3 helpers: out in about 70 minutes
    here = [running(f"builder-{n}", host.parent / "main") for n in (1, 2, 3)]
    monkeypatch.setattr(cli, "running_sessions", lambda config: here)
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: None)
    held = {}
    assert forecast.lead_part(config, held) == []  # the first poll only starts the clock
    held["at"] -= forecast.OBSERVE_EVERY
    [line] = forecast.lead_part(config, held)
    assert line.startswith("account main runs out around ") and "and that window resets at " in line
    assert "(30% of its 5-hour window an hour, with 3 helpers here)" in line
    assert "move 2 helpers to team, which has room for them" in line and "--account team" in line
    held["at"] -= forecast.OBSERVE_EVERY
    assert forecast.lead_part(config, held) == []  # once a stretch


def test_helpers_move_by_the_soonest_reset_to_a_leads_own_account_too_where_the_lead_keeps_room(host, monkeypatch):
    """The person's call on review finding 7: the advice to move helpers ranks every account as the pick does, the
    soonest weekly reset first, a lead's own among them under its cap one lower and only where the lead keeps room."""
    reading(host.parent / "main", five=60, week=10, five_resets_in=timedelta(hours=3))
    reading(host.parent / "team", five=5, week=10, five_resets_in=timedelta(hours=1), week_resets_in=timedelta(days=1))
    reading(host.parent / "spare", five=5, week=10, five_resets_in=timedelta(hours=1), week_resets_in=timedelta(days=6))
    config = load()
    history(config, "main", [(40, 40, 3), (0, 60, 3)])  # 30% an hour with 3 helpers: move 2
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: None)
    counts, kept, now = {"main": {"builder-1", "builder-2", "builder-3"}}, {"team": ["ana-team-lead"]}, time.time()
    pool = capacity.policy(config)
    assert "move 2 helpers to team" in forecast.move_plan(config, "main", "five_hour", 3, counts, kept, now, pool)
    counts["team"] = {"builder-4"}  # 1 + 2 is past team's cap one lower, 2: spare, the next reset
    assert "move 2 helpers to spare" in forecast.move_plan(config, "main", "five_hour", 3, counts, kept, now, pool)
    reading(host.parent / "spare", five=97, week=10)
    assert forecast.move_plan(config, "main", "five_hour", 3, counts, kept, now, pool).startswith("no other account")


def test_colony_capacity_shows_each_accounts_forecast_beside_its_resets(host, monkeypatch, capsys):
    reading(host.parent / "main", five=60, week=10, five_resets_in=timedelta(hours=3))
    config = load()
    history(config, "main", [(40, 40, 2), (0, 60, 2)])
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    assert capacity.show(config, argparse.Namespace(person="ana", json=False)) == 0
    out = capsys.readouterr().out
    assert "Forecast: 5-hour: runs out around " in out and "before it resets at " in out
    assert "15.0% an hour per busy helper, over 2.0 helpers" in out
    assert "Forecast: no forecast: no reading" in out  # team has none


# 85. Finding accounts


def settings_folder(home: Path, name: str, signed_in: bool = True) -> Path:
    folder = home / name
    reading(folder, five=5, week=5, signed_in=signed_in)
    return folder


def test_scan_offers_each_new_signed_in_folder_and_add_writes_only_the_local_layer(host, capsys):
    settings_folder(host.parent, ".claude-work")
    settings_folder(host.parent, ".claude-old", signed_in=False)
    config = load()
    tracked = (host / ".colony" / "colony.toml").read_text()
    assert cli.main(["accounts", "scan"]) == 0
    out = capsys.readouterr().out
    assert "~/.claude-work, signed in, in no [accounts.<name>] table" in out and ".claude-old" not in out
    assert "colony accounts add work --dir ~/.claude-work --person ana" in out
    assert cli.main(["accounts", "scan", "--add"]) == 0
    assert "Wrote the new account work, ~/.claude-work" in capsys.readouterr().out
    assert (host / ".colony" / "colony.toml").read_text() == tracked
    local = (host / ".colony" / "colony.local.toml").read_text()
    assert '[accounts.work]\nconfig_dir = "~/.claude-work"\nperson = "ana"' in local
    assert cli.load_config()["accounts"]["work"]["person"] == "ana"
    assert "[people.ana] accounts lists that person's accounts by name" in accounts.write_account(
        cli.load_config(), "work", "~/.claude-work")
    assert accounts.new_folders(cli.load_config()) == []


def test_add_sets_this_computers_folder_for_an_account_the_team_names(host):
    folder = settings_folder(host.parent, "elsewhere")
    config = load()
    message = accounts.write_account(config, "spare", str(folder))
    assert message.startswith("Wrote this computer's folder for spare, ~/elsewhere")
    assert cli.load_config()["accounts"]["spare"]["config_dir"] == str(folder)
    with pytest.raises(cli.ColonyError, match="is not a folder on this computer"):
        accounts.write_account(config, "x", "~/nowhere")


LOGIN_STUB = """#!/bin/sh
echo "$CLAUDE_CONFIG_DIR $*" >> "$HOME/claude.log"
case "$1 $2" in
  "auth login") printf '{"oauthAccount": {"accountUuid": "x"}}' > "$CLAUDE_CONFIG_DIR/.claude.json" ;;
  "auth status") if [ -f "$CLAUDE_CONFIG_DIR/.claude.json" ]; then echo '{"loggedIn": true}'; else echo '{"loggedIn": false}'; fi ;;
esac
"""


@pytest.fixture
def login_stub(host):
    """A stub claude whose subscription login signs its folder in, and a stdin a person types into."""
    (host.parent / "bin").mkdir(exist_ok=True)
    (host.parent / "bin" / "claude").write_text(LOGIN_STUB)
    (host.parent / "bin" / "claude").chmod(0o755)
    return host.parent / "claude.log"


def test_login_names_a_new_accounts_folder_after_it_writes_it_and_walks_the_subscription_login(host, login_stub,
                                                                                               monkeypatch, capsys):
    load()
    tracked = (host / ".colony" / "colony.toml").read_text()
    assert cli.main(["accounts", "login", "work", "--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "- make ~/.claude-work", "- write account work, ~/.claude-work, into .colony/colony.local.toml",
        "- run `CLAUDE_CONFIG_DIR=~/.claude-work claude auth login --claudeai`, where you sign in with your subscription"]
    assert not (host.parent / ".claude-work").exists()
    monkeypatch.setattr(accounts.portable, "is_terminal", lambda stream: True)
    assert cli.main(["accounts", "login", "work"]) == 0
    out = capsys.readouterr().out
    assert "Wrote the new account work, ~/.claude-work" in out
    assert "Account work is signed in on ~/.claude-work." in out
    assert login_stub.read_text().splitlines()[0] == f"{host.parent / '.claude-work'} auth login --claudeai"
    assert '[accounts.work]\nconfig_dir = "~/.claude-work"\nperson = "ana"' in (
        host / ".colony" / "colony.local.toml").read_text()
    assert (host / ".colony" / "colony.toml").read_text() == tracked
    assert accounts.suggest(host.parent / ".claude-work", set()) == "work"  # a scan reads the same name back


def test_login_signs_in_an_account_on_its_own_folder_and_leaves_the_sign_in_to_the_person_outside_a_terminal(
        host, login_stub, monkeypatch, capsys):
    load()
    assert cli.main(["accounts", "login", "spare"]) == 1  # no terminal: the person signs in themselves
    assert "Signing in is yours to do, in a terminal: run `colony accounts login spare` there, or " \
           "`CLAUDE_CONFIG_DIR=~/spare claude auth login --claudeai`." in capsys.readouterr().out
    assert not login_stub.exists() and not (host / ".colony" / "colony.local.toml").exists()
    monkeypatch.setattr(accounts.portable, "is_terminal", lambda stream: True)
    assert cli.main(["accounts", "login", "spare"]) == 0
    assert "Account spare is signed in on ~/spare." in capsys.readouterr().out
    assert login_stub.read_text().splitlines()[0] == f"{host.parent / 'spare'} auth login --claudeai"
    (host.parent / "bin" / "claude").write_text("#!/bin/sh\necho '{\"loggedIn\": false}'\n")  # the login was left
    assert cli.main(["accounts", "login", "team"]) == 1
    assert "Account team is not signed in yet: run `colony accounts login team` again." in capsys.readouterr().out
    with pytest.raises(cli.ColonyError, match="an account's name is lowercase letters"):
        accounts.login(load(), argparse.Namespace(name="Work Account", dry_run=True))


def test_the_briefing_flags_accounts_missing_signed_out_and_new(host):
    (host.parent / "spare").rmdir()
    reading(host.parent / "team", five=5, week=5, signed_in=False)
    settings_folder(host.parent, ".claude-work")
    [line] = accounts.briefing_lines(load())
    assert "signed out here: team" in line and "missing on this computer: spare" in line
    assert "new and signed in, not in the pool: ~/.claude-work" in line


def test_the_briefing_warns_when_the_default_folder_is_named_for_another_person(tmp_path, monkeypatch):
    """On 2026-11-28 the committed `[accounts.ana] config_dir = "~/.claude"` made Ben's own account count as
    Ana's on Ben's Mac, so it never ran their helpers, and nothing said so."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude").mkdir()

    def signed_in(name: str) -> None:
        (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "x", "displayName": name,
                                                                            "emailAddress": "team@example.com"}}))

    config = {"accounts": {"ana": {"config_dir": "~/.claude", "person": "ana"},
                           "spare": {"config_dir": str(tmp_path / "spare"), "person": "ana"}},
              "people": {"ana": {"login": "ak-dev"}}}
    signed_in("Ben Lee")
    [line] = accounts.other_person_lines(config, "ben")
    assert line.startswith("Warning: account ana is ana's, but it names this computer's default settings "
                           "folder, ~/.claude, whose sign-in shows no sign of being theirs, and you run here as ben.")
    assert "`colony accounts add <your account> --dir ~/.claude --person ben`" in line
    assert ".colony/colony.local.toml, which git never tracks" in line and "team@example.com" not in line
    assert accounts.other_person_lines(config, "ana") == []  # on Ana's own computer, it is theirs
    for theirs in ("Ana K", "ak-dev"):  # the sign-in shows the person, or one of their logins
        signed_in(theirs)
        assert accounts.other_person_lines(config, "ben") == []
    (tmp_path / ".claude.json").write_text(json.dumps({}))  # signed out: the briefing's other line covers it
    assert accounts.other_person_lines(config, "ben") == []


def test_each_computer_gives_its_default_folder_to_the_person_its_sign_in_shows_with_no_hand_edit(host):
    """The committed `[accounts.ben] config_dir = "~/.claude"` made Pat's own pat@
    account count as Ben's on Pat's Mac, and only a hand edit of colony.local.toml fixed it. Now each computer
    maps its default folder to the team person its sign-in shows, as the config loads, with no file changed."""
    (host.parent / ".claude").mkdir()
    team = '[accounts.ben]\nconfig_dir = "~/.claude"\nperson = "ben"\n[people.ben]\nlogin = "ben-gh"\n' \
           'accounts = ["ben"]\n[people.pat]\nlogin = "pat-gh"\naccounts = ["main"]\n'

    def signed_in(name: str, email: str) -> None:
        (host.parent / ".claude.json").write_text(json.dumps({"oauthAccount": {
            "accountUuid": "x", "displayName": name, "emailAddress": email}}))

    signed_in("Pat Lee", "pat@example.com")  # Pat's Mac
    config = load(team)
    assert config["accounts"]["pat"] == {"config_dir": str(host.parent / ".claude"), "person": "pat"}
    assert config["accounts"]["ben"]["config_dir"] == accounts.not_here("ben")
    assert config["people"]["pat"]["accounts"] == ["main", "pat"]
    assert capacity.accounts_in(config, str(host.parent / ".claude")) == ["pat"]
    assert accounts.other_person_lines(config, "pat") == []  # mapped, so no warning
    [note] = accounts.mapped_lines(config)
    assert note.startswith("Note: account ben is ben's and names the default settings folder, ~/.claude, but "
                           "that folder here is signed in as pat") and "pat@example.com" not in note
    assert not (host / ".colony" / "colony.local.toml").exists()  # no hand edit, and no file written
    signed_in("Ben K", "ben@example.com")  # Ben's laptop: the team's mapping stands
    config = load(team)
    assert config["accounts"]["ben"]["config_dir"] == str(host.parent / ".claude") and "pat" not in config["accounts"]
    signed_in("Cy Doe", "cy@example.com")  # a sign-in that shows no team person stays unmapped, and warned
    config = load(team)
    assert config["accounts"]["ben"]["config_dir"] == str(host.parent / ".claude")
    assert accounts.other_person_lines(config, "pat") and accounts.mapped_lines(config) == []


def test_the_leads_wait_flags_an_account_that_left_and_a_new_folder_once(host):
    config = load()
    held = {}
    assert accounts.wait_lines(config, held) == []  # the first look notes, since the briefing named it all
    (host.parent / "spare").rmdir()
    settings_folder(host.parent, ".claude-work")
    held["at"] -= accounts.WAIT_EVERY
    lines = accounts.wait_lines(config, held)
    assert any(line.startswith("account spare's folder is no longer on this computer") for line in lines)
    assert any("a new signed-in settings folder is on this computer, ~/.claude-work" in line for line in lines)
    held["at"] -= accounts.WAIT_EVERY
    assert accounts.wait_lines(config, held) == []


def test_colony_accounts_lists_each_account_here_and_elsewhere(host, monkeypatch, capsys):
    reading(host.parent / "main", five=40, week=63, read_ago=60)
    (host.parent / "spare").rmdir()
    settings_folder(host.parent, ".claude-work")
    load()
    other = presence.Status("builder-9", "helper", computer="other-pc", at=time.time() - 120,
                            room=["team: 5h 10%, read 1 min ago"])
    monkeypatch.setattr(presence, "everyone", lambda config: ([other], [], ""))
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    assert cli.main(["accounts"]) == 0
    out = capsys.readouterr().out
    assert "- main (ana), ~/main: signed in. 5h 40%" in out and "read 1 min ago" in out and "Forecast:" in out
    assert "read 1 min ago; billing: unknown. Helpers 0 of 3." in out
    assert "- spare (ana): not on this computer" in out and "accounts add spare --dir <folder>" in out
    assert "- other-pc, 2 min ago: team: 5h 10%, read 1 min ago." in out
    assert "New here, signed in, in no [accounts.<name>] table: ~/.claude-work" in out


def test_the_startup_briefing_flags_accounts_and_forecasts(host, monkeypatch):
    from colony import boot

    reading(host.parent / "main", five=60, week=10, five_resets_in=timedelta(hours=3))
    (host.parent / "spare").rmdir()
    config = load()
    history(config, "main", [(40, 40, 3), (0, 60, 3)])
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    lines = boot.capacity_part(config, "ana")
    assert any(line.startswith("Accounts: main: 5h 60%") and "read " in line for line in lines)
    assert any("missing on this computer: spare" in line for line in lines)
    assert any(line.startswith("Forecast: main runs out around ") and "before its 5-hour window resets" in line
               for line in lines)


# 80. Builders run only as helpers


def section(text: str, heading: str) -> str:
    start = text.index(f"\n{heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else None]


def test_the_playbook_and_the_skills_say_builders_run_only_as_helpers():
    import tomllib

    playbook = (PACKAGE / "playbook.md").read_text()
    rules = section(playbook, "## Subagents")
    assert "Builders run only as helpers, never as subagents." in rules
    assert "`colony helpers <n> --open` or `colony open <name>`" in rules and "[subagents] max_running" in rules
    assert "**Speed.**" not in rules  # the old "subagents for speed" invitation is gone
    assert "only for two things:** a quick search" in rules
    assert "never to subagents of yours or theirs" in section(playbook, "## Orchestrator")
    assert "at least every 30 minutes" in section(playbook, "### Capacity")
    lead = (PACKAGE / "skills" / "colony-lead" / "SKILL.md").read_text()
    assert "Never start a subagent to build" in lead  # Capacity's every 30 minutes is in `colony playbook lead`
    builder = (PACKAGE / "skills" / "colony-builder" / "SKILL.md").read_text()
    assert "only for a quick search or a browser check" in builder and "for speed" not in builder
    orchestrator = tomllib.loads((PACKAGE / "modes" / "work" / "orchestrator.toml").read_text())
    assert any("Never start a subagent to build" in rule["text"] for rule in orchestrator["rules"])


def test_a_short_span_of_the_weekly_window_makes_no_rate_and_an_unstarted_window_raises_no_warning(host, monkeypatch):
    """Regression: usage comes in whole percents, so ten minutes of the weekly window read one step as 6% an hour;
    and a window not started has no reset time, whose guess moved on every look and repeated the warning."""
    config = load()
    week = (datetime.now(timezone.utc) + timedelta(days=3)).timestamp()
    held = {"main": [{"at": time.time() - 600, "seven_day": [40, week], "helpers": 1},
                     {"at": time.time(), "seven_day": [41, week], "helpers": 1}]}
    assert forecast.burn(held["main"], "seven_day") is None
    reading(host.parent / "main", five=0, week=10)
    path = host.parent / "main" / ".claude.json"
    state = json.loads(path.read_text())
    state["cachedUsageUtilization"]["utilization"]["five_hour"]["resets_at"] = None  # no window running yet
    path.write_text(json.dumps(state))
    history(config, "main", [(40, 0, 3), (0, 0, 3)])
    here = [running(f"builder-{n}", host.parent / "main") for n in (1, 2, 3)]
    monkeypatch.setattr(cli, "running_sessions", lambda config: here)
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: None)
    found = forecast.outlook(config, "main", "five_hour", 3, running=0)
    assert found is not None and not found.known_reset
    looks = {"at": time.time() - forecast.OBSERVE_EVERY}
    assert forecast.lead_part(config, looks) == []
    assert forecast.risk_lines(config) == []


def test_with_one_account_its_helpers_share_it_under_a_cap_one_lower(host):
    """Most people have one AI account: its lead shares it with up to max_busy minus one helpers."""
    reading(host.parent / "main", five=10, week=10)
    config = load("[pool]\nmax_busy = 3\n")
    config["people"]["ana"]["accounts"] = ["main"]  # main is the only account of ana's
    leads = {"main": ["ana-main-lead"]}
    name, _, why = capacity.place(config, ana(), {"main": {"builder-1"}}, leads)[0]
    assert name == "main" and why.startswith(capacity.SHARED) and "helpers 1 of 2" in why
    found, why = capacity.place(config, ana(), {"main": {"builder-1", "builder-2"}}, leads)
    assert found is None and why.startswith("main is ana-main-lead's own and runs 2 helpers")
    shared = load('[pool]\nshare_lead_accounts = true\n')
    shared["people"]["ana"]["accounts"] = ["main"]
    assert capacity.place(shared, ana(), {"main": {"builder-1", "builder-2"}}, leads)[0][0] == "main"  # the full cap


def test_a_shared_lead_account_takes_a_helper_only_while_the_lead_keeps_room(host):
    config = load()
    config["people"]["ana"]["accounts"] = ["main"]
    leads = {"main": ["ana-main-lead"]}
    reading(host.parent / "main", five=75, week=10, five_resets_in=timedelta(hours=1))
    # one helper and the lead at the 10% guess each: 20% an hour, from 75% to the lead's 85% in half an hour
    found, why = capacity.place(config, ana(), {}, leads)
    assert found is None and why.startswith(capacity.NO_FIT)
    assert "would leave the lead less than 10% of its 5-hour window before it resets" in why
    reading(host.parent / "main", five=40, week=10, five_resets_in=timedelta(hours=1))
    assert capacity.place(config, ana(), {}, leads)[0][0] == "main"


def test_the_pools_reserve_stays_strict_even_for_the_only_account(host):
    config = load('[pool]\nreserve = ["main"]\n')
    config["people"]["ana"]["accounts"] = ["main"]
    found, why = capacity.place(config, ana(), {}, {"main": ["ana-main-lead"]})
    assert found is None and why == capacity.AT_CAP


def test_a_leads_own_account_out_of_room_takes_no_helper(host):
    config = load()
    config["people"]["ana"]["accounts"] = ["main"]
    reading(host.parent / "main", five=97, week=10)
    found, why = capacity.place(config, ana(), {}, {"main": ["ana-main-lead"]})
    assert found is None and why.startswith("main is ana-main-lead's own account and out of room: wait for its reset")
