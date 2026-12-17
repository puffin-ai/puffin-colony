"""Tests that a --dry-run runs nothing: `colony --dry-run open` opened a real session in the 0.20.0 trial, since the
command's own --dry-run, not given, set back the one given before the command. Each command that takes --dry-run
starts no process and writes no state on every path, and one that has no dry run refuses the flag."""
from argparse import Namespace

import pytest

from test_cli import config, home, host, make_stub  # noqa: F401  (fixtures)
from colony import boot, capacity, cli, guards, host as hosting_host, journeys, watchdog


def nothing_opened(home) -> bool:
    """Whether no session was opened: no launch file and no opened.json under the state folder."""
    state = home / ".colony"
    return not list(state.rglob("launch")) and not list(state.rglob("*opened.json"))


def test_a_dry_run_open_in_cmux_given_before_the_command_starts_nothing_and_writes_nothing(home, config, capsys):
    """Regression (the 0.20.0 trial): `colony --dry-run open bench-probe` opened a real cmux workspace running Claude
    Code, wrote its launch script and an opened.json entry."""
    cmux_log = make_stub(home / "bin", "cmux")
    claude_log = make_stub(home / "bin", "claude")
    assert cli.main(["--dry-run", "open", "builder-1", "--person", "ana"]) == 0
    out = capsys.readouterr().out
    assert "dry run: builder-1 on account first, in a new cmux workspace" in out
    assert "new-workspace" not in cmux_log.read_text() and not claude_log.exists()
    assert nothing_opened(home)


def test_a_dry_run_open_in_the_background_given_before_the_command_starts_nothing(home, config, capsys, monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)  # no terminal and no cmux
    claude_log = make_stub(home / "bin", "claude")
    for words in (["--dry-run", "open", "builder-1"], ["--dry-run", "--here", "open", "builder-1"]):
        assert cli.main([*words, "--person", "ana"]) == 0
        assert "dry run: builder-1 on account first, in a background session" in capsys.readouterr().out
    assert not claude_log.exists() and nothing_opened(home)


def test_a_command_with_no_dry_run_refuses_the_flag_given_before_it_and_runs_nothing(home, config, capsys):
    """`colony --dry-run stop builder-1` was accepted and stopped the session for real."""
    claude_log = make_stub(home / "bin", "claude")
    for words in (["stop", "builder-1"], ["plan", "done", "web"]):
        assert cli.main(["--dry-run", *words]) == 2
        assert f"`colony {' '.join(words[:2 if words[0] == 'plan' else 1])}` has no dry run, and would run for " \
               "real: nothing ran" in capsys.readouterr().err
    assert not claude_log.exists()
    with pytest.raises(cli.ColonyError, match="claim --add and --release have no dry run"):
        cli.claim(config, Namespace(add=True, release=False, dry_run=True, stream="src/", folders=[]))


def test_a_dry_run_join_inside_a_session_claims_no_name(config, monkeypatch, capsys):
    from colony import cards, presence

    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(cli, "pick_lead", lambda config, args, alive: "ana-main-lead")
    monkeypatch.setattr(cli, "free_helper", lambda *args, **kwargs: "builder-1")
    monkeypatch.setattr(cards, "reserved_now", lambda *args, **kwargs: {})
    monkeypatch.setattr(cli, "current_account", lambda config: "first")
    monkeypatch.setattr(cli, "claim_name", lambda *args: pytest.fail("a dry run claimed the name"))
    monkeypatch.setattr(cli, "tell_lead_joined", lambda *args: pytest.fail("a dry run told the lead"))
    assert cli.join(config, Namespace(in_session=True, dry_run=True, person="ana")) == 0
    assert "dry run: this session would become builder-1, a helper of ana-main-lead, on account first" in \
        capsys.readouterr().out


def test_a_dry_run_of_helpers_keeps_the_last_answer_and_the_warm_count(config, monkeypatch, capsys):
    from colony import wait

    monkeypatch.setattr(wait, "lead_name", lambda config, args=None: "ana-main-lead")
    monkeypatch.setattr(capacity, "open_helpers", lambda config, args, lead: 0)
    asked = Namespace(warm=None, count=2, open=False, paste=True, dry_run=True)
    assert cli.helpers(config, asked) == 0
    assert cli.read_local() == {}
    monkeypatch.setattr(capacity, "live_statuses", lambda config: [])
    opened = []
    monkeypatch.setattr(capacity, "open_wave", lambda config, args, count, taken: opened.append(count) or (0, "full"))
    capacity.warm_command(config, Namespace(warm=3, dry_run=True), "ana-main-lead")
    assert capacity.warm_state(config) == {} and opened == [3]  # the count asked, never saved


def test_a_dry_run_fast_check_runs_no_check_of_its_cards_steps(home, monkeypatch, capsys):
    monkeypatch.setattr(journeys, "load", lambda config, root=None: [])
    monkeypatch.setattr(journeys, "branch_card", lambda root: 7)
    monkeypatch.setattr(journeys, "card_text", lambda config, card: "Steps: a.b")
    monkeypatch.setattr(journeys, "steps_by_id", lambda found, ids: [journeys.Step("a.b", "j", "map.md", 1)])
    monkeypatch.setattr(journeys, "run_checks", lambda *args: pytest.fail("a dry run ran a step's check"))
    assert journeys.card_runs({}, home, dry_run=True) == {}
    assert "dry run: would run the checks of #7's steps a.b" in capsys.readouterr().out


def test_a_dry_run_upgrade_refresh_writes_nothing(host, config, capsys):
    assert guards.upgrade(config, Namespace(refresh=True, dry_run=True, to=None)) == 0
    assert "hooks plan for" in capsys.readouterr().out
    assert not (host / ".claude").exists() and not (host / ".colony" / "bin").exists()


def test_a_dry_run_wake_with_follow_is_one_dry_pass(config, monkeypatch, capsys):
    passes = []
    monkeypatch.setattr(capacity, "wake_due", lambda config, now=None, dry_run=False: passes.append(dry_run) or [])
    monkeypatch.setattr(capacity, "restart", lambda config, prompt, reopen=False, dry_run=False:
                        passes.append(dry_run) or [])
    assert capacity.wake_command(config, Namespace(follow=True, dry_run=True, after_sleep=False)) == 0
    assert passes == [True, True]
    assert not capacity.state(config["project"]["name"], "follower").with_suffix(".lock").exists()


def test_the_watchdog_and_the_host_refuse_a_dry_run_they_would_not_honour(config):
    for action in ("start", "stop", "run"):
        with pytest.raises(cli.ColonyError, match=f"`colony watchdog {action}` has no dry run"):
            watchdog.watchdog_command(config, Namespace(action=action, dry_run=True, stay=False))
    for flags, shown in (({"keep_running": True, "stop": False}, "--run"), ({"keep_running": False, "stop": True},
                                                                           "--stop")):
        with pytest.raises(cli.ColonyError, match=f"`colony host {shown}` has no dry run"):
            hosting_host.host_command(config, Namespace(status=False, dry_run=True, **flags))


def test_a_dry_run_plan_start_with_the_persons_yes_records_no_decision(config, monkeypatch, capsys):
    from colony import decisions

    held = {"groups": [{"name": "web", "done": ["it works"], "folders": ["web/"], "helpers": 1}], "shape": "lead",
            "request": "a login", "show_first": "the plan"}
    monkeypatch.setattr(boot, "read_plan", lambda config, lead: held)
    monkeypatch.setattr(decisions, "record", lambda *args, **kwargs: pytest.fail("a dry run recorded the yes"))
    monkeypatch.setattr(boot, "write_plan", lambda *args: pytest.fail("a dry run wrote the plan"))
    assert boot.plan_start(config, Namespace(approved="yes, start", dry_run=True), "ana-main-lead") == 0
    assert "colony card new 'builder-1: web'" in capsys.readouterr().out
