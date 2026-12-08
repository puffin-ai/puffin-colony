"""Tests for the watchdog, which watches the team when every session has stopped, and for the status page it keeps."""
import os
import plistlib
import subprocess
import sys
import time
import types
from argparse import Namespace
from pathlib import Path

import pytest

from colony import capacity, cli, guards, portable, presence, progress, recover, statuspage, wait, watch, watchdog

CONFIG = {"project": {"name": "demo", "repo": "acme/demo"}, "accounts": {}, "people": {"logins": ["ana"]}}
S = watch.Settings(page=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def pulse(name, ago, kind="helper", lead="ana-main-lead", session="", active_ago=None, **intent):
    """A session's pulse on this computer, written `ago` seconds ago, and its intent."""
    now = time.time()
    wait.write_json(watch.pulse_path("demo", name), {"name": name, "kind": kind, "lead": lead, "at": now - ago,
                                                     "session": session or f"id-{name}", "started": now - 3600,
                                                     "active": now - (active_ago if active_ago is not None else ago)})
    if intent:
        watch.set_intent("demo", name, intent.pop("intent"), intent.pop("why", ""), now=now - ago)


@pytest.fixture
def woken(home, monkeypatch):
    """The sessions running here, idle, and each wake the watchdog sends, which reaches them."""
    calls = []
    agents = [{"name": f"demo-{name}", "sessionId": f"id-{name}", "state": "idle", "kind": "background",
               "config_dir": str(home)} for name in ("builder-2", "builder-3", "builder-4", "ana-main-lead")]
    monkeypatch.setattr(cli, "running_sessions", lambda config: agents)

    def wake(config, name, agent, prompt, dry_run=False):
        calls.append((name, prompt))
        return "started again in the background, under its own id"
    monkeypatch.setattr(capacity, "wake", wake)
    return calls


@pytest.fixture
def posted(monkeypatch):
    lines = []
    monkeypatch.setattr(guards, "post", lambda config, to, sentence, sender: lines.append((to, sentence, sender)) or 0)
    return lines


def test_a_stopped_wait_is_started_again_once_unless_its_session_said_it_is_done(woken, posted):
    pulse("builder-2", ago=10 * 60)
    pulse("builder-3", ago=10 * 60, intent="done")
    pulse("builder-4", ago=30)
    held: dict = {}
    lines = watchdog.tick(CONFIG, S, held)
    assert woken == [("builder-2", capacity.STOPPED_PROMPT)]
    assert lines == ["builder-2: its wait had stopped; started again in the background, under its own id"]
    assert watchdog.tick(CONFIG, S, held) == [] and len(woken) == 1  # once per stretch


def dead_pid() -> int:
    """The id of a process that has ended."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def task_file(pid: int, command: str, session: str, label: str) -> Path:
    """A background task's file as recover.tracked writes it while a colony command runs."""
    path = recover.folder("demo", recover.TASKS) / f"{pid}.json"
    wait.write_json(path, {"pid": pid, "command": command, "label": label, "session": session,
                           "claude": f"id-{session}", "started": time.time() - 600})
    return path


def test_a_background_task_stopped_from_outside_is_named_to_its_session(woken, posted):
    """The safety and watch join: the watchdog reads the task files recover keeps (recover.stopped_tasks), tells the
    idle session the line its own Stop hook would give it (recover.restart_line), and drops the file (recover.forget),
    so that hook doesn't tell it again."""
    batch = task_file(dead_pid(), "batch", "builder-3", "colony batch --name b1")
    stopped_wait = task_file(dead_pid(), "wait", "builder-4", "colony wait")
    running = task_file(os.getpid(), "fast-check", "builder-2", "colony fast-check")
    lines = watchdog.tick(CONFIG, S, {})
    [(name, prompt)] = woken  # a stopped wait is the pulse's to find, and a running task is no one's
    assert name == "builder-3" and prompt.startswith("Your background `colony batch --name b1`, started ")
    assert prompt.endswith("Run `colony status --name b1` to see where it stopped, then start it again.")
    assert lines[0].startswith("builder-3: its background colony batch --name b1 had stopped; started again")
    assert not batch.exists() and stopped_wait.exists() and running.exists()


def test_a_failure_reading_the_stopped_tasks_never_stops_the_watchdog(woken, posted, monkeypatch, capsys):
    def unreadable(config):
        raise OSError("the tasks folder can't be read")

    monkeypatch.setattr(recover, "stopped_tasks", unreadable)
    assert watchdog.stopped_tasks(CONFIG) == []
    assert watchdog.tick(CONFIG, S, {}) == [] and woken == []
    assert "watchdog: the stopped tasks were not read: the tasks folder can't be read" in capsys.readouterr().err


@pytest.fixture
def here(monkeypatch):
    """This computer's name, zerzar."""
    monkeypatch.setenv(presence.COMPUTER_ENV, "zerzar")


def active_of(name: str) -> float:
    return wait.read_json(watch.pulse_path("demo", name), {})["active"]


def test_a_lead_idle_too_long_has_its_person_mentioned_once(woken, posted, here):
    pulse("ana-main-lead", ago=30, kind="lead", lead="", active_ago=(20 + 60 + 5) * 60)
    since = watch.clock(active_of("ana-main-lead"))
    held: dict = {}
    lines = watchdog.tick(CONFIG, S, held)
    what = f"has done nothing since {since}, 1 h 25 min, with no helper busy, and it gave no reason"
    assert posted == [("ana-main-lead", f"urgent: ana-main-lead {what}; @ana, please look at its window on zerzar",
                       "colony")]
    assert lines == [f"ana-main-lead: {what}; its person was told on GitHub"]
    watchdog.tick(CONFIG, S, held)
    assert len(posted) == 1


def waits_past_due(name: str, by_minutes: float, why: str = "the person's yes on the plan") -> tuple[float, float]:
    """A lead's pulse whose transcript moved a minute ago, and its wait, stated three hours ago, due `by_minutes`
    ago; returns when it began and when it was due."""
    now = time.time()
    pulse(name, ago=30, kind="lead", lead="", active_ago=60)
    since, until = now - 3 * 3600, now - by_minutes * 60
    watch.set_intent("demo", name, "waiting", why, until=until, now=since)
    return since, until


def test_a_lead_whose_wait_is_past_due_reaches_its_person_even_while_its_transcript_moves(woken, posted, here):
    waits_past_due("ana-main-lead", by_minutes=50)
    watchdog.tick(CONFIG, S, {})
    assert posted == []  # past due, but not yet by escalate_minutes: its own wait's urgent line is for that
    since, until = waits_past_due("ana-main-lead", by_minutes=70)
    lines = watchdog.tick(CONFIG, S, {})
    what = (f"has been waiting on \"the person's yes on the plan\" since {watch.clock(since)}, due "
            f"{watch.clock(until)}, now 1 h 10 min past it")
    assert posted == [("ana-main-lead", f"urgent: ana-main-lead {what}; @ana, please look at its window on zerzar",
                       "colony")]
    assert lines == [f"ana-main-lead: {what}; its person was told on GitHub"]


def test_an_orchestrator_past_due_reaches_its_own_person(woken, posted, here):
    config = {**CONFIG, "people": {"logins": ["ana", "bo"]}}  # two people: only the name says whose it is
    waits_past_due("bo-web-orchestrator", by_minutes=90, why="the web group's leads")
    watchdog.tick(config, S, {})
    [(to, sentence, _)] = posted
    assert to == "bo-web-orchestrator"
    assert sentence.startswith("urgent: bo-web-orchestrator has been waiting on \"the web group's leads\" since ")
    assert sentence.endswith("now 1 h 30 min past it; @bo, please look at its window on zerzar")
    assert watchdog.person_logins(config, "bo-orchestrator") == ["bo"]
    assert watchdog.person_logins(config, "ana-main-lead") == ["ana"]


def test_a_silent_leads_line_shows_once_stays_on_the_page_and_leaves_when_it_moves(woken, posted, here):
    waits_past_due("ana-main-lead", by_minutes=70)
    held: dict = {}
    watchdog.tick(CONFIG, S, held)
    watchdog.tick(CONFIG, S, held)
    assert len(posted) == 1  # one mention for the stretch
    [line] = statuspage.urgent_lines(CONFIG)
    assert line.startswith("urgent: ana-main-lead on zerzar has been waiting on \"the person's yes on the plan\" "
                           "since ")
    watch.set_intent("demo", "ana-main-lead", "waiting", "the person's yes on the second plan", until=time.time() + 600)
    watchdog.tick(CONFIG, S, held)
    assert statuspage.urgent_lines(CONFIG) == [] and len(posted) == 1
    waits_past_due("ana-main-lead", by_minutes=80)  # a new stretch: its new wait ran past due too
    watchdog.tick(CONFIG, S, held)
    assert len(posted) == 2 and len(statuspage.urgent_lines(CONFIG)) == 1


def test_a_restarted_watchdog_mentions_no_one_twice_in_one_stretch(woken, posted, here, monkeypatch):
    """Regression (#3772): the watchdog kept what it raised in memory alone, so each restart inside one stretch, after
    a reboot, a login or a quit_hours exit, mentioned the person again. Its marks now outlive it, and old ones still
    go."""
    monkeypatch.setattr(statuspage, "keep", lambda config, s, now, soon=False: "")
    waits_past_due("ana-main-lead", by_minutes=70)
    wait.write_json(watchdog.path("demo", "watchdog-raised"), {"escalate:old-lead:1": time.time() - 3 * 24 * 3600})
    assert watchdog.run(CONFIG, Namespace(stay=False, once=True)) == 0
    assert watchdog.run(CONFIG, Namespace(stay=False, once=True)) == 0  # the same stretch, after a restart
    assert [to for to, _, _ in posted] == ["ana-main-lead"]
    [kept] = watchdog.kept_raised("demo")  # the old mark is forgotten, as watch.once forgets it
    assert kept.startswith("escalate:ana-main-lead:waiting:")


def test_a_lead_whose_helper_works_is_not_idle(woken, posted):
    pulse("ana-main-lead", ago=30, kind="lead", lead="", active_ago=3 * 3600)
    pulse("builder-2", ago=30, active_ago=60, intent="working", why="#41")
    watchdog.tick(CONFIG, S, {})
    assert posted == []


def test_the_leads_wait_part_runs_only_while_no_leads_wait_runs_here(home, monkeypatch):
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(capacity, "limited", lambda config: {"builder-2": {"account": "main"}})
    monkeypatch.setattr(capacity, "wake_due", lambda config, now: ["builder-2: account main's usage limit reset"])
    assert watchdog.tick(CONFIG, S, {}) == ["builder-2: account main's usage limit reset"]
    monkeypatch.setattr(presence, "local", lambda config, now=None: [presence.Status("ana-main-lead", "lead")])
    assert watchdog.tick(CONFIG, S, {}) == []


def test_a_watchdog_the_computer_starts_after_a_restart_starts_every_lead_and_helper_again_and_says_so(
        home, monkeypatch, posted):
    """Regression: the watchdog kept its sleep clock in memory alone, so one the computer started after a restart
    saw no restart and opened nothing again. Its clock now outlives it, and what it starts again goes in one line on
    the coordination issue."""
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(statuspage, "keep", lambda config, s, now: "")
    restarts = []
    monkeypatch.setattr(capacity, "restart", lambda config, prompt, reopen=False: restarts.append(reopen) or
                        ["ana-main-lead: no longer ran; started again under its own id"])
    wait.write_json(watchdog.path("demo", "watchdog-clock"),
                    {"wall": time.time() - 120, "awake": capacity.awake_clock() + 10 ** 9})  # before the restart
    assert watchdog.run(CONFIG, Namespace(stay=False, once=True)) == 0
    assert restarts == [True]
    assert posted == [("lead", "this computer restarted; ana-main-lead: no longer ran; started again under its own id",
                       "colony")]
    assert wait.read_json(watchdog.path("demo", "watchdog-clock"), {})["awake"] <= capacity.awake_clock()
    wait.write_json(watchdog.path("demo", "watchdog-clock"), {"wall": time.time() - 25 * 3600, "awake": 10 ** 12})
    assert watchdog.kept_clock("demo", S.quit_hours) == {}  # a day old: what ran then has long ended


def test_the_watchdog_starts_everything_again_once_claude_code_restarted(home, monkeypatch, posted):
    agents = [{"name": "demo-builder-2", "sessionId": "id-2", "kind": "background", "config_dir": str(home)}]
    monkeypatch.setattr(cli, "running_sessions", lambda config: agents)
    monkeypatch.setattr(capacity, "restart", lambda config, prompt, reopen=False: ["builder-2: no longer ran; x"])
    held: dict = {}
    assert watchdog.tick(CONFIG, S, held) == []
    assert set(capacity.read("demo", "seen")) == {"builder-2"}  # each pass notes what runs here
    agents.clear()
    assert watchdog.tick(CONFIG, S, held) == [] and posted == []  # one listing with none could have failed
    assert watchdog.tick(CONFIG, S, held) == ["this computer saw Claude Code restart; builder-2: no longer ran; x"]
    assert posted == [("lead", "this computer saw Claude Code restart; builder-2: no longer ran; x", "colony")]


def test_one_watchdog_runs_per_project_and_its_heartbeat_goes_with_it(home, monkeypatch, capsys):
    monkeypatch.setattr(watchdog, "tick", lambda config, s, held, now=None: ["did one pass"])
    args = Namespace(stay=False, once=True)
    assert watchdog.run(CONFIG, args) == 0
    assert "did one pass" in capsys.readouterr().out
    assert not watchdog.path("demo").exists()  # the heartbeat goes when it ends
    watchdog.lock_path("demo").parent.mkdir(parents=True, exist_ok=True)
    with open(watchdog.lock_path("demo"), "a") as handle, portable.lock(handle, block=False):
        wait.write_json(watchdog.path("demo"), {"pid": 4242, "at": time.time()})
        assert watchdog.running(CONFIG)["pid"] == 4242
        assert watchdog.run(CONFIG, args) == 0
        assert capsys.readouterr().out == "A colony watchdog already runs for demo on this computer.\n"
    assert watchdog.running(CONFIG) is None


def test_the_leads_wait_starts_a_watchdog_only_inside_claude_code_and_not_too_often(home, monkeypatch):
    started = []
    monkeypatch.setattr(watchdog, "start", lambda config, stay=False: started.append(config) or True)
    watchdog.ensure(CONFIG, watch.Settings())
    assert started == []  # outside Claude Code
    monkeypatch.setattr(cli, "in_claude_code", lambda: True)
    watchdog.ensure(CONFIG, watch.Settings(watchdog=False))
    watchdog.ensure(CONFIG, watch.Settings())
    watchdog.ensure(CONFIG, watch.Settings())
    assert len(started) == 1


def test_stop_ends_the_watchdog_by_its_exact_process_id(home, monkeypatch, capsys):
    killed = []
    monkeypatch.setattr(watchdog, "running", lambda config: {"pid": 4242})
    monkeypatch.setattr(watchdog.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(cli, "repo_root", lambda: home)
    assert watchdog.stop(CONFIG) == 0
    assert killed == [(4242, watchdog.signal.SIGTERM)]
    assert capsys.readouterr().out.startswith("Stopped the watchdog, process 4242.")


@pytest.mark.parametrize("system", ["darwin", "linux"])
def test_install_has_the_computer_keep_it_running_and_uninstall_undoes_it(home, monkeypatch, capsys, system):
    ran = []
    monkeypatch.setattr(watchdog, "RUN", lambda argv, **kw: ran.append(argv) or types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(cli, "repo_root", lambda: home)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert watchdog.install(CONFIG, Namespace(dry_run=True), system=system) == 0
    file = watchdog.service_files(CONFIG, system)[0]
    assert not file.exists() and ran == []
    assert watchdog.install(CONFIG, Namespace(dry_run=False), system=system) == 0
    text = file.read_text()
    if system == "darwin":
        plist = plistlib.loads(text.encode())
        assert plist["KeepAlive"] is True and plist["ProgramArguments"][-3:] == ["watchdog", "run", "--stay"]
        assert ran == [["launchctl", "load", "-w", str(file)]]
    else:
        assert "Restart=always" in text and "watchdog run --stay" in text
        assert ran[-1] == ["systemctl", "--user", "enable", "--now", "com.colony.watchdog.demo.service"]
    assert "PATH" in text and "TOKEN" not in text
    assert watchdog.uninstall(CONFIG, Namespace(dry_run=False), system=system) == 0
    assert not file.exists() and ran[-1] == watchdog.service_files(CONFIG, system)[3][-1]


def test_install_says_what_to_do_on_a_system_it_does_not_know(home, monkeypatch):
    monkeypatch.setattr(cli, "repo_root", lambda: home)
    with pytest.raises(cli.ColonyError, match="knows macOS and Linux"):
        watchdog.install(CONFIG, Namespace(dry_run=False), system="win32")


# The status page


def team_and_cards():
    now = time.time()
    team = {"builder-2": watch.Member("builder-2", "helper", "ana-main-lead", seen=now, active=now - 25 * 60),
            "builder-3": watch.Member("builder-3", "helper", "ana-main-lead", seen=now, intent="working", why="#41",
                                      since=now - 600, report="tests | pass", reported_at=now - 120, active=now),
            "ana-main-lead": watch.Member("ana-main-lead", "lead", seen=now, intent="holding",
                                          why="merges until the release checks pass", since=now - 60)}
    cards = [progress.Card(41, "dark mode switch", "In progress", "builder-3", "ana-main-lead", "S", 20.0,
                           now - 30 * 60)]
    return team, cards, now


def test_the_status_page_shows_what_needs_a_look_the_cards_and_each_session():
    team, cards, now = team_and_cards()
    text = statuspage.render(CONFIG, team, S, now, cards)
    assert text.startswith("# demo: team status\n")
    assert "- idle: builder-2 (25 min) has done nothing" in text
    assert "| #41 | builder-3 | In progress | 20 min | 30 min, past its prediction | dark mode switch |" in text
    assert "| builder-3 | ana-main-lead | working | #41 | 2 min ago: tests \\| pass | - |" in text
    assert "| ana-main-lead | - | holding | merges until the release checks pass |" in text
    assert statuspage.digest(text) == statuspage.digest(statuspage.render(CONFIG, team, S, now + 30, cards))


def test_the_status_page_is_made_once_pinned_and_written_only_when_it_changed(home, monkeypatch):
    calls = []

    def gh(*args):
        calls.append(args[:2] if args[0] != "api" else ("api", args[2]))
        if args[:2] == ("issue", "list"):
            return "[]"
        if args[:2] == ("issue", "create"):
            return "https://github.com/acme/demo/issues/9\n"
        return "{}"
    monkeypatch.setattr(wait, "gh", gh)
    now = time.time()
    assert statuspage.publish(CONFIG, "# page\nUpdated 10:00\nA\n", now=now) == "https://github.com/acme/demo/issues/9"
    assert calls == [("issue", "list"), ("issue", "create"), ("issue", "pin"), ("api", "PATCH")]
    statuspage.publish(CONFIG, "# page\nUpdated 10:05\nA\n", now=now + 60)
    assert len(calls) == 4  # only the stamp changed
    statuspage.publish(CONFIG, "# page\nUpdated 10:06\nB\n", now=now + 120)
    statuspage.publish(CONFIG, "# page\nUpdated 10:40\nB\n", now=now + 120 + statuspage.REFRESH)
    statuspage.publish(CONFIG, "# page\nUpdated 10:40\nB\n", now=now + 121 + statuspage.REFRESH, force=True)
    assert calls[4:] == [("api", "PATCH")] * 3


def test_the_watchdog_keeps_the_page_only_when_asked_and_not_too_often(home, monkeypatch):
    written = []
    monkeypatch.setattr(statuspage, "publish", lambda config, text, force=False, now=None: written.append(text) or "u")
    monkeypatch.setattr(watch, "team_now", lambda config, now: ({}, ""))
    monkeypatch.setattr(progress, "cards_or_note", lambda config: ([], "Progress: no board."))
    now = time.time()
    assert statuspage.keep(CONFIG, watch.Settings(page=False), now) == "" and written == []
    statuspage.keep(CONFIG, watch.Settings(), now)
    statuspage.keep(CONFIG, watch.Settings(), now + 60)
    assert len(written) == 1 and "Progress: no board." in written[0]
    statuspage.keep(CONFIG, watch.Settings(), now + 6 * 60)
    assert len(written) == 2
    assert statuspage.set_urgent(CONFIG, ["urgent: ana-main-lead on zerzar has done nothing since 10:00 UTC"])
    assert not statuspage.set_urgent(CONFIG, ["urgent: ana-main-lead on zerzar has done nothing since 10:00 UTC"])
    statuspage.keep(CONFIG, watch.Settings(), now + 7 * 60, soon=True)  # an urgent line changed: at once
    assert len(written) == 3
    assert "## Urgent\n\n- urgent: ana-main-lead on zerzar has done nothing since 10:00 UTC\n\n## Worth a look" in \
        written[2]


def test_the_status_page_opens_with_its_urgent_lines_only_while_there_are_any():
    team, cards, now = team_and_cards()
    text = statuspage.render(CONFIG, team, S, now, cards, urgent=["urgent: bo-web-orchestrator on zerzar has | been"])
    assert text.index("## Urgent") < text.index("## Worth a look")
    assert "- urgent: bo-web-orchestrator on zerzar has \\| been\n" in text
    assert "## Urgent" not in statuspage.render(CONFIG, team, S, now, cards)


def test_a_lead_whose_own_wait_saw_a_busy_helper_on_another_computer_is_not_idle(woken, posted):
    pulse("ana-main-lead", ago=30, kind="lead", lead="", active_ago=3 * 3600)
    held = wait.read_json(watch.pulse_path("demo", "ana-main-lead"), {})
    wait.write_json(watch.pulse_path("demo", "ana-main-lead"), {**held, "busy": ["builder-9"]})
    watchdog.tick(CONFIG, S, {})
    assert posted == []


def test_a_pass_with_no_session_alive_logs_a_card_running_late_as_a_bug(home, posted, monkeypatch):
    """Card 3760: a card still open past 1.5 times its prediction is a Colony bug even when every session stopped,
    since the watchdog's pass runs the check (improve.running_check), not only the lead's wait."""
    from colony import improve

    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    improve.append({"kind": "open", "card": 7, "tier": "S", "expected": {"edit": 2.0}, "session": "ana-main-lead",
                    "helper": "builder-2", "at": time.time() - 10 * 60})
    lines = watchdog.tick(CONFIG, S, {})
    bugs = [r for r in improve.read() if r["kind"] == "bug"]
    assert [(b["cause"], b["card"], b["running"]) for b in bugs] == [("slow task, running: no lead alive", 7, True)]
    assert any(line.startswith("#7 (builder-2) runs past 1.5 times its prediction") for line in lines)


def test_a_pass_with_no_session_alive_logs_a_done_card_no_batch_picked_up_as_a_bug(home, posted, monkeypatch):
    """Card 3773: a card done-posted hours ago, still In review with no batch, is a Colony bug from the watchdog's
    pass with every session stopped."""
    from colony import improve

    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(improve, "_review", {"at": None, "cards": None})
    monkeypatch.setattr(progress, "cards_or_note", lambda config: ([progress.Card(7, "t", "In review")], None))
    improve.append({"kind": "open", "card": 7, "tier": "S", "expected": {"edit": 2.0}, "session": "ana-main-lead",
                    "helper": "builder-2", "at": time.time() - 4 * 3600})
    improve.append({"kind": "task", "card": 7, "tier": "S", "expected": {"edit": 2.0}, "minutes": 2.0,
                    "at": time.time() - 3 * 3600})
    lines = watchdog.tick(CONFIG, S, {})
    bugs = [r for r in improve.read() if r["kind"] == "bug"]
    assert [(b["cause"], b["card"]) for b in bugs] == [("slow task, after done: no batch started", 7)]
    assert any(line.startswith("#7 (builder-2) waits past 1.5 times its prediction since its done line")
               for line in lines)


def test_the_watchdog_belongs_to_no_session(monkeypatch):
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "COLONY_SESSION", "COLONY_LEAD",
                 "COLONY_LEAD_TOKEN"):
        monkeypatch.setenv(name, "x")
    env = watchdog.own_env()
    assert not [name for name in env if name.startswith("COLONY_") or name.startswith("CLAUDECODE")]
    assert "CLAUDE_CODE_SESSION_ID" not in env and "CLAUDE_PID" not in env and env["PATH"]


def test_colony_watch_shows_each_session_and_what_is_worth_a_look(home, monkeypatch, capsys):
    team, cards, now = team_and_cards()
    monkeypatch.setattr(watch, "team_now", lambda config, now: (team, ""))
    monkeypatch.setattr(progress, "cards_or_note", lambda config: (cards, None))
    assert watch.watch_command(CONFIG, Namespace(json=False, page=False, folded=False)) == 0
    out = capsys.readouterr().out
    assert "- ana-main-lead: holding, merges until the release checks pass." in out
    assert "- builder-3 (helper of ana-main-lead): working, #41. Last report 2 min ago: tests | pass." in out
    assert "- idle: builder-2 (25 min) has done nothing" in out
    assert "Progress: 0 done, 0 in review, 1 in progress, 0 to do." in out


def started_group(monkeypatch, **group) -> float:
    """ana-orchestrator's plan on this computer with the group web, started three hours ago under ana-web-lead, whose
    pulse is fresh; the team is this computer's pulses, as GitHub would show it. Returns now."""
    from colony import boot

    now = time.time()
    boot.write_plan(CONFIG, "ana-orchestrator", {"groups": [{"name": "web", "folders": ["web/"], "done": ["it works"],
                                                             "lead": "ana-web-lead", "started": now - 3 * 3600,
                                                             **group}]})
    pulse("ana-web-lead", ago=30, kind="lead", lead="", active_ago=60)
    pulse("builder-2", ago=30, lead="ana-web-lead", active_ago=60)
    monkeypatch.setattr(watch, "team_now", lambda config, now: (watch.local_members(config), ""))
    return now


def test_a_started_group_with_no_progress_for_an_hour_raises_one_urgent_line_naming_it_and_its_lead(
        woken, posted, here, monkeypatch):
    """Card #4258: an orchestrator's started group sat for hours with no card moving and no done line, and nobody was
    woken. The watchdog tells its orchestrator once, and the status page shows it until the group moves."""
    now = started_group(monkeypatch)
    watch.set_intent("demo", "ana-web-lead", "working", "the web group", now=now - 90 * 60)
    watch.set_intent("demo", "builder-2", "working", "#41", now=now - 100 * 60)
    held: dict = {}
    lines = watchdog.tick(CONFIG, S, held)
    what = (f"plan group web of ana-orchestrator, lead ana-web-lead, has shown no progress for 1 h 30 min: its last "
            f"was ana-web-lead's intent working at {watch.clock(now - 90 * 60)}")
    assert posted == [("ana-orchestrator", f"urgent: {what}: look at its lead's window, or stop the group", "colony")]
    assert lines == [f"ana-orchestrator: {what}; told"]
    assert statuspage.urgent_lines(CONFIG) == [f"urgent: {what}"]
    watchdog.tick(CONFIG, S, held)
    assert len(posted) == 1  # one line for the stretch
    watch.set_intent("demo", "builder-2", "waiting", "its next card, after #41")  # a done line: the group moved
    watchdog.tick(CONFIG, S, held)
    assert statuspage.urgent_lines(CONFIG) == [] and len(posted) == 1


def test_a_group_with_progress_a_declared_wait_or_done_raises_nothing(woken, posted, here, monkeypatch):
    now = started_group(monkeypatch)
    watch.set_intent("demo", "builder-2", "working", "#41", now=now - 100 * 60)
    path = watch.intent_path("demo", "builder-2")
    wait.write_json(path, {**wait.read_json(path, {}), "report": "tests pass", "reported_at": now - 10 * 60})
    assert watchdog.tick(CONFIG, S, {}) == [] and posted == []  # its helper reported ten minutes ago
    wait.write_json(path, {})  # from here on, no progress since the group started
    watch.set_intent("demo", "ana-web-lead", "waiting", "the person's yes on the design", until=now + 3600,
                     now=now - 2 * 3600)
    assert watchdog.tick(CONFIG, S, {}) == [] and posted == []  # its lead declared a wait
    started_group(monkeypatch, done_at=now - 60)  # done, with the same silence
    watch.set_intent("demo", "ana-web-lead", "working", "the web group", now=now - 2 * 3600)
    assert watchdog.tick(CONFIG, S, {}) == [] and posted == []  # done
    assert watch.settings({"watch": {"group_stall_minutes": 30}}).group_stall_minutes == 30
