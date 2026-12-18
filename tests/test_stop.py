"""Tests for colony/stop.py: `colony stop` ends this project's sessions on this computer, never the one running it nor
one with uncommitted work unless forced, and `colony handoff @<login>` hands a person's open work to another lead."""
import subprocess
import sys
import time
from argparse import Namespace
from pathlib import Path

import pytest

from conftest import stub_path
from colony import cli, hosting, presence, stop, transport, wait, waits

REAL_CLOSE_WORKSPACE = cli.close_workspace
# cmux 0.65.2's answer to `cmux workspace close <id>` for a workspace that runs a process, as the 0.20.0 trial saw it
CMUX_065_REFUSAL = "Error: confirmation_required: Workspace has a running process; retry with --force"

CONFIG = {"project": {"name": "demo", "repo": "acme/demo", "base": "main", "mode": "hack"},
          "accounts": {"ana": {"config_dir": "~/.claude", "person": "ana"}}, "messages": {"board": 7},
          "people": {"logins": ["ana", "ben"]}}


def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def board(monkeypatch):
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append(line) or 7)
    return sent


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    """Four sessions of this project on this computer: this one, a background helper, an interactive helper, and one
    whose folder holds uncommitted work."""
    clean, dirty = tmp_path / "clean", tmp_path / "dirty"
    for folder in (clean, dirty):
        git(tmp_path, "init", "-q", str(folder))
    (dirty / "draft.txt").write_text("not committed\n")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "me-0000")
    listed = [{"kind": "interactive", "name": "demo-ana-main-lead", "pid": 11, "sessionId": "me-0000", "cwd": str(clean)},
              {"kind": "background", "name": "demo-staff", "id": "bg1", "sessionId": "s1", "cwd": str(clean),
               "config_dir": "~/.claude"},
              {"kind": "interactive", "name": "demo-board", "pid": 22, "sessionId": "s2", "cwd": str(clean)},
              {"kind": "background", "name": "demo-auth", "id": "bg3", "sessionId": "s3", "cwd": str(dirty),
               "config_dir": "~/.claude"}]
    monkeypatch.setattr(cli, "running_sessions", lambda config: listed)
    monkeypatch.setenv("HOME", str(tmp_path))  # the session ledger, where colony stop notes each stop
    stopped = []
    monkeypatch.setattr(stop, "stop_background", lambda agent: stopped.append(agent["name"]))
    monkeypatch.setattr(stop, "stop_interactive", lambda agent: stopped.append(agent["name"]))
    monkeypatch.setattr(cli, "cmux_workspaces", lambda: [])  # no cmux here unless a test gives one
    monkeypatch.setattr(cli, "close_workspace", lambda workspace: stopped.append(f"workspace {workspace}") or "")
    monkeypatch.delenv(cli.CMUX_WORKSPACE_ENV, raising=False)
    monkeypatch.setattr(hosting, "cancel_open", lambda config, names, **kwargs: {})  # no open request to cancel
    return stopped


def test_stop_ends_this_projects_sessions_here_but_this_one_and_one_with_uncommitted_work(sessions, board, capsys):
    assert stop.stop(CONFIG, Namespace(names=[], force=False)) == 1
    assert sessions == ["demo-staff", "demo-board"]
    out = capsys.readouterr().out
    assert "kept demo-auth: its folder" in out and "uncommitted" in out and "--force" in out
    assert board == ["@all demo-staff and demo-board stopped on " + presence.computer() + "; demo-auth kept, with "
                     "uncommitted work"]


def test_stop_tells_the_other_leads_in_startup_mode_and_no_one_in_solo_mode(sessions, board):
    # In startup mode several people run leads, and their leads read the coordination issue; solo has one person.
    for mode, heard in (("startup", 1), ("solo", 0)):
        board.clear()
        config = {**CONFIG, "project": {**CONFIG["project"], "mode": mode}}
        stop.stop(config, Namespace(names=["staff"], force=False))
        assert len(board) == heard
    stop.stop({**CONFIG, "project": {**CONFIG["project"], "mode": "startup"}}, Namespace(names=["staff"], force=False))
    assert board == ["@all demo-staff stopped on " + presence.computer()]


def test_stop_stops_this_clones_sessions_never_another_clones_of_the_same_names(sessions, board, tmp_path,
                                                                                monkeypatch, capsys):
    """Trial 2: `colony stop builder-1` in a fresh clone found the old builder-1 of another checkout of the same
    project, kept it for that checkout's uncommitted work, and left the trial's own builder-1 running."""
    ours, theirs = tmp_path / "trial", tmp_path / "calendar"
    for folder in (ours, theirs):
        git(tmp_path, "init", "-q", str(folder))
        git(folder, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "start")
    tree = tmp_path / "trees" / "builder-2"
    git(ours, "worktree", "add", "-q", "-b", "builder-2/7", str(tree))
    (theirs / "draft.txt").write_text("not committed\n")
    listed = [{"kind": "background", "name": "demo-builder-1", "id": "old1", "sessionId": "o1", "cwd": str(theirs),
               "config_dir": "~/.claude"},
              {"kind": "background", "name": "demo-builder-1", "id": "new1", "sessionId": "n1", "cwd": str(ours),
               "config_dir": "~/.claude"},
              {"kind": "background", "name": "demo-builder-2", "id": "new2", "sessionId": "n2", "cwd": str(tree),
               "config_dir": "~/.claude"},
              {"kind": "background", "name": "demo-builder-3", "id": "old3", "sessionId": "o3",
               "cwd": str(theirs / "gone"), "config_dir": "~/.claude"}]
    monkeypatch.setattr(cli, "running_sessions", lambda config: listed)
    ended = []
    monkeypatch.setattr(stop, "stop_background", lambda agent: ended.append(agent["id"]))
    monkeypatch.chdir(ours)
    assert stop.stop(CONFIG, Namespace(names=["builder-1"], force=False)) == 0
    assert ended == ["new1"] and "uncommitted" not in capsys.readouterr().out
    with pytest.raises(cli.ColonyError, match="no session named builder-3"):
        stop.stop(CONFIG, Namespace(names=["builder-3"], force=False))
    assert stop.stop(CONFIG, Namespace(names=[], force=False)) == 0
    assert ended == ["new1", "new1", "new2"]  # every other session of this clone, a worktree's too, and none of theirs


def test_stop_names_sessions_and_force_takes_one_with_uncommitted_work(sessions, board):
    assert stop.stop(CONFIG, Namespace(names=["auth"], force=True)) == 0
    assert sessions == ["demo-auth"]
    with pytest.raises(cli.ColonyError, match="no session named nobody"):
        stop.stop(CONFIG, Namespace(names=["nobody"], force=False))


def test_stop_of_a_session_the_ledger_shows_ended_here_finds_nothing_to_stop(sessions, board, capsys):
    """Regression, issue #417: `colony stop builder-8`, a helper another lead had stopped three days before, was
    refused as an unknown name, and the improve round's top cause one hour was three such stops. A name this computer's
    ledger shows ended since its last start stops nothing, says so, and notes it stopped, so `colony resume` leaves it
    be; a name the ledger never held, or one whose session started again, still refuses."""
    from colony import recover

    project, earlier = CONFIG["project"]["name"], time.time() - 3 * 86400
    recover.update(project, "builder-8", lambda entry: entry.update(name="builder-8", id="s-8", seen=earlier,
                                                                    stopped=earlier, stopped_by="ana-legal-lead"))
    recover.update(project, "builder-61", lambda entry: entry.update(name="builder-61", id="s-61", seen=earlier,
                                                                     ended=earlier, reason="other"))
    recover.update(project, "builder-70", lambda entry: entry.update(name="builder-70", id="s-70", seen=earlier))
    from colony import capacity

    capacity.remember_opened(CONFIG, "builder-8", "builder", "ana", "ana", "")  # it never showed in `claude agents`
    assert capacity.local_helpers(CONFIG, []) == ["builder-8"]
    assert stop.stop(CONFIG, Namespace(names=["builder-8", "demo-builder-61"], force=False)) == 0
    assert capacity.local_helpers(CONFIG, []) == []  # a stop of a session already ended frees its slot too
    out = capsys.readouterr().out
    assert "builder-8 already ended on this computer, stopped by ana-legal-lead 72 h ago: nothing to stop" in out
    assert "demo-builder-61 already ended on this computer, ended 72 h ago: nothing to stop" in out
    assert "No other" not in out and sessions == [] and board == []
    ledger = {entry["name"]: entry for entry in recover.read_ledger(CONFIG)}
    assert ledger["builder-61"]["stopped_by"] == "a person" and ledger["builder-8"]["stopped_by"] == "ana-legal-lead"
    for name in ("builder-70", "builder-9"):  # a session with no end since its start, and a name never seen here
        with pytest.raises(cli.ColonyError, match=f"no session named {name} runs on this computer"):
            stop.stop(CONFIG, Namespace(names=[name], force=False))


def test_stop_of_a_helper_still_queued_for_a_slot_cancels_its_open(sessions, board, monkeypatch, capsys):
    """Regression, issue #417: the orchestrator's `colony stop builder-161`, a helper `colony open builder-161 --queue`
    had left waiting for a free slot, was refused as an unknown name: it ran nowhere and had registered nowhere, and
    its queued run went on to open it. The stop cancels that run, noted or from an older Colony, and says so."""
    from colony import capacity

    capacity.note_wave(CONFIG, "ana-web-lead", 1, pid=301)
    running = {301: "python -m colony open-later 1 --name builder-161 --lead ana-web-lead --queue",
               302: "python -m colony open-later 1 --name builder-162 --lead ana-api-lead --queue",  # never noted
               303: "python -m colony open-later 3 --lead ana-web-lead"}  # a lead's unnamed wave
    monkeypatch.setattr(capacity, "open_later_processes", lambda: dict(running))
    ended = []
    monkeypatch.setattr(capacity.os, "kill", lambda pid, sig: ended.append(pid))
    assert stop.stop(CONFIG, Namespace(names=["builder-161", "demo-builder-162"], force=False)) == 0
    out = capsys.readouterr().out
    assert "builder-161 had not opened yet, queued for a free slot for ana-web-lead: cancelled, so it never opens" in out
    assert "demo-builder-162 had not opened yet, queued for a free slot for ana-api-lead" in out
    assert capacity.wave_ended(CONFIG, "ana-web-lead", pid=301).startswith("ana-web-lead's waves were cancelled")
    assert ended == [302] and sessions == [] and board == []
    with pytest.raises(cli.ColonyError, match="no session named builder-163 runs on this computer"):
        stop.stop(CONFIG, Namespace(names=["builder-163"], force=False))  # queued nowhere: refused as before


def test_stop_finds_a_helper_whose_own_name_starts_with_the_project_prefix(sessions, board, capsys):
    # Puffin-Calendar/puffin-calendar#4159: `colony stop puffin-builder-8` dropped the prefix and looked for builder-8,
    # so the helper named puffin-builder-8, listed under its window title puffin-puffin-builder-8, ran on.
    listed = cli.running_sessions(CONFIG)
    listed += [{"kind": "background", "name": "demo-demo-builder-8", "id": "bg8", "sessionId": "s8",
                "cwd": listed[1]["cwd"], "config_dir": "~/.claude"},
               {"kind": "background", "name": "demo-builder-9", "id": "bg9", "sessionId": "s9",
                "cwd": listed[1]["cwd"], "config_dir": "~/.claude"}]
    assert stop.stop(CONFIG, Namespace(names=["demo-builder-8"], force=False)) == 0
    assert sessions == ["demo-demo-builder-8"]
    assert stop.stop(CONFIG, Namespace(names=["builder-9"], force=False)) == 0  # a plain name, as before
    assert stop.stop(CONFIG, Namespace(names=["demo-staff"], force=False)) == 0  # a window title, as before
    assert sessions == ["demo-demo-builder-8", "demo-builder-9", "demo-staff"]
    with pytest.raises(cli.ColonyError, match="no session named demo-builder-7 runs on this computer"):
        stop.stop(CONFIG, Namespace(names=["demo-builder-7"], force=False))  # the name given, never builder-7


def test_a_title_means_the_session_of_the_longer_name_only_when_one_has_it():
    assert cli.session_meant("demo", "Demo-Builder-8", ["demo-builder-8", "builder-8"]) == "demo-builder-8"
    assert cli.session_meant("demo", "demo-builder-8", ["builder-8"]) == "builder-8"
    assert cli.session_meant("demo", " builder-8 ", []) == "builder-8"


def test_stop_closes_an_interactive_sessions_cmux_workspace_and_a_stopped_leads_queued_waves(sessions, board,
                                                                                            monkeypatch, capsys):
    from colony import capacity

    listed = cli.running_sessions(CONFIG)
    listed.append({"kind": "interactive", "name": "demo-ana-web-lead", "pid": 33, "sessionId": "s4",
                   "cwd": listed[1]["cwd"], "cmux_workspace": "W-LEAD"})
    listed[2]["cmux_workspace"] = "W-BOARD"
    cancelled = []
    monkeypatch.setattr(capacity, "cancel_waves", lambda config, lead: cancelled.append(lead) or 2)
    assert stop.stop(CONFIG, Namespace(names=["board", "ana-web-lead"], force=False)) == 0
    assert sessions == ["demo-board", "workspace W-BOARD", "demo-ana-web-lead", "workspace W-LEAD"]
    assert cancelled == ["ana-web-lead"]  # a helper's stop cancels nothing; a lead's cancels its waves
    out = capsys.readouterr().out
    assert "stopped demo-board, and closed its cmux workspace" in out
    assert "cancelled 2 helpers still queued for ana-web-lead" in out


def test_stopping_a_lead_stops_its_warm_helpers_too(sessions, board, monkeypatch):
    from colony import capacity

    listed = cli.running_sessions(CONFIG)
    listed += [{"kind": "background", "name": "demo-ana-web-lead", "id": "bg4", "sessionId": "s4",
                "cwd": listed[1]["cwd"], "config_dir": "~/.claude"},
               {"kind": "background", "name": "demo-builder-5", "id": "bg5", "sessionId": "s5",
                "cwd": listed[1]["cwd"], "config_dir": "~/.claude"}]
    wait.write_json(capacity.state("demo", "warm"), {"ana-web-lead": {"want": 1, "names": {"builder-5": time.time()}}})
    assert stop.stop(CONFIG, Namespace(names=["ana-web-lead"], force=False)) == 0
    assert sessions == ["demo-ana-web-lead", "demo-builder-5"]
    assert capacity.warm_state(CONFIG) == {}  # its session's count goes with it


def test_stop_falls_back_to_the_cmux_workspace_colony_opened_a_session_in(sessions, board, monkeypatch, tmp_path):
    # `claude agents` lists builder-1 on no account, but its cmux workspace is open, titled as Colony opened it; the
    # workspace this stop runs in is never closed, even under that title.
    monkeypatch.setenv(cli.CMUX_WORKSPACE_ENV, "W-ME")
    monkeypatch.setattr(cli, "cmux_workspaces", lambda: [
        {"id": "W-ME", "title": "demo-builder-1", "cwd": ""},
        {"id": "W-1", "title": "demo-builder-1", "cwd": str(tmp_path / "clean")},
        {"id": "W-2", "title": "Orchestrator", "cwd": ""}])
    assert stop.stop(CONFIG, Namespace(names=["builder-1"], force=False)) == 0
    assert sessions == ["workspace W-1"]
    # Its folder's uncommitted work keeps it, as for any session.
    monkeypatch.setattr(cli, "cmux_workspaces", lambda: [{"id": "W-3", "title": "demo-builder-3",
                                                          "cwd": str(tmp_path / "dirty")}])
    assert stop.stop(CONFIG, Namespace(names=["builder-3"], force=False)) == 1
    assert sessions == ["workspace W-1"]


def test_a_helpers_stop_checks_its_own_worktrees_and_never_the_shared_main_checkout(sessions, board, monkeypatch,
                                                                                    tmp_path, capsys):
    """Regression: a fresh helper runs in the main checkout every session shares, and `colony stop` refused it over
    someone else's untracked file there, so freeing its slot needed --force."""
    main = tmp_path / "repo"
    git(tmp_path, "init", "-q", str(main))
    git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "start")
    (main / "someone-elses.txt").write_text("not this helper's\n")
    monkeypatch.chdir(main)  # the lead runs colony stop in the main checkout
    listed = cli.running_sessions(CONFIG)
    listed += [{"kind": "background", "name": f"demo-{name}", "id": name, "sessionId": name, "cwd": str(main),
                "config_dir": "~/.claude"} for name in ("builder-1", "builder-2")]
    for name, card in (("builder-1", 12), ("builder-10", 3)):
        git(main, "worktree", "add", "-q", "-b", f"{name}/{card}", str(tmp_path / "trees" / f"demo-{name}-{card}"))
    (tmp_path / "trees" / "demo-builder-10-3" / "draft.txt").write_text("builder-10's, not builder-1's\n")
    assert stop.stop(CONFIG, Namespace(names=["builder-1"], force=False)) == 0
    assert sessions == ["demo-builder-1"]
    (tmp_path / "trees" / "demo-builder-1-12" / "draft.txt").write_text("builder-1's own unsaved work\n")
    assert stop.stop(CONFIG, Namespace(names=["builder-1"], force=False)) == 1
    assert sessions == ["demo-builder-1"]
    assert f"kept demo-builder-1: its folder {(tmp_path / 'trees' / 'demo-builder-1-12').as_posix()} holds uncommitted work" in \
        capsys.readouterr().out
    assert stop.stop(CONFIG, Namespace(names=["builder-2"], force=False)) == 0  # builder-2 has no worktree of its own


def test_the_stop_tests_pass_when_the_suite_starts_in_a_clone_whose_builder_1_holds_uncommitted_work(tmp_path):
    """Regression: the suite ran from the computer's real clone, where builder-1's own worktree held uncommitted work,
    and the tests that stop a stand-in builder-1 found that worktree through the clone and kept it."""
    clone = tmp_path / "clone"
    git(tmp_path, "init", "-q", str(clone))
    git(clone, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "start")
    tree = tmp_path / "trees" / "puffin-colony-builder-1-3707"
    git(clone, "worktree", "add", "-q", "-b", "builder-1/3707", str(tree))
    (tree / "draft.txt").write_text("builder-1's real unsaved work\n")
    names = ("test_stop_falls_back_to_the_cmux_workspace_colony_opened_a_session_in or "
             "test_a_stopped_helper_stops_counting_as_its_leads_at_once_so_the_queued_wave_opens")
    run = subprocess.run([sys.executable, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp",
                          str(tmp_path / "inner"), str(Path(__file__)), "-k", names], cwd=clone, capture_output=True,
                         text=True, timeout=300)
    assert run.returncode == 0 and "2 passed" in run.stdout, run.stdout[-3000:]


def test_close_with_missing_ok_skips_a_session_that_already_ended(sessions):
    assert stop.close(CONFIG, ["staff", "gone-builder"], missing_ok=True) == (["demo-staff"], [])


def test_a_stopped_helper_stops_counting_as_its_leads_at_once_so_the_queued_wave_opens(sessions, board, monkeypatch,
                                                                                      tmp_path, capsys):
    """Regression: on 2026-12-02 `colony stop builder-6` and `builder-8` ended both helpers, but their status comments
    still counted them as their lead's live helpers until they went stale, so `colony helpers --open`'s queued wave
    quit with "already has the 1 helper it asked for". The stop clears the stopped helper's status comment here, and
    leaves a helper running on another computer counted."""
    from colony import capacity, cards

    def status(name: str, computer: str) -> presence.Status:
        return presence.Status(name, "helper", person="ana", lead="ana-web-lead", account="ana", computer=computer,
                               at=time.time())

    comments = [{"id": 501, "user": {"login": "ana"}, "body": presence.body(status("builder-1", presence.computer()))},
                {"id": 502, "user": {"login": "ana"}, "body": presence.body(status("builder-2", "other-mac"))}]
    edits = []

    def gh(*args):
        if args[:3] == ("api", "-X", "PATCH"):
            number = int(args[3].rsplit("/", 1)[1])
            edits.append(number)
            next(comment for comment in comments if comment["id"] == number)["body"] = args[5].removeprefix("body=")
            return "{}"
        raise cli.ColonyError(f"no gh here: {args}")

    monkeypatch.setattr(wait, "gh", gh)
    monkeypatch.setattr(presence, "read_comments", lambda config: [dict(comment) for comment in comments])
    cli.running_sessions(CONFIG).append({"kind": "background", "name": "demo-builder-1", "id": "b1", "sessionId": "b1",
                                         "cwd": str(tmp_path / "clean"), "config_dir": "~/.claude"})
    capacity.note_wave(CONFIG, "ana-web-lead", 1, pid=101, asked=2)  # the lead asked for 2 helpers, one still queued
    assert capacity.wave_ended(CONFIG, "ana-web-lead", pid=101) == "ana-web-lead already has the 2 helpers it asked for"

    assert stop.stop(CONFIG, Namespace(names=["builder-1"], force=False)) == 0
    assert sessions == ["demo-builder-1"] and edits == [501]  # builder-2's status, on another computer, stays
    assert "stopped demo-builder-1, and cleared its status" in capsys.readouterr().out
    assert capacity.wave_ended(CONFIG, "ana-web-lead", pid=101) == ""  # the queued wave goes on and opens a helper
    assert cards.live_helpers(CONFIG, "ana-web-lead") == ["builder-2"]
    alive = presence.everyone(CONFIG)[0]
    assert capacity.busy(CONFIG, alive, here=[])["ana"] == {"builder-2"}


# A stopped session's wait, with real processes, on Windows as on macOS and Linux

SESSION = "import time\ntime.sleep(120)\n"
OLD_WAIT = ("import sys, time\nwhile True:\n    open(sys.argv[2], 'w').write(repr(time.time()))\n    time.sleep(0.1)\n")


def heartbeat(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def heartbeat_moves(path: Path, within: float = 30.0) -> bool:
    """Whether a wait's heartbeat file, which it rewrites every 0.1 seconds while it runs, changes, read until it does
    or `within` seconds pass: a fixed second flaked on a slow CI runner still starting the process (#4011)."""
    before, deadline = heartbeat(path), time.monotonic() + within
    while time.monotonic() < deadline:
        if heartbeat(path) != before:
            return True
        time.sleep(0.05)
    return False


def heartbeat_stays(path: Path, seconds: float = 1.0) -> bool:
    """Whether the heartbeat file is unchanged over `seconds`, ten of its beats: called only once its wait's process
    has ended, so no late write can land after the window and no slow runner can make it fail."""
    before = heartbeat(path)
    time.sleep(seconds)
    return heartbeat(path) == before


def finish(*processes: subprocess.Popen) -> None:
    for process in processes:
        if process.poll() is None:
            process.kill()
            process.wait(10)


def test_stop_ends_a_helpers_wait_that_never_checks_its_session_and_its_heartbeat_stops(tmp_path, monkeypatch,
                                                                                      capsys):
    """#2805: on Zerzar `colony stop` ended builder-4's session and left its wait, started under Colony 0.7.7, which
    never checks its session, heartbeating and holding a helper slot. The stop ends the session's listed waits."""
    monkeypatch.setenv("HOME", str(tmp_path))
    git(tmp_path, "init", "-q", str(tmp_path / "clean"))
    program, beat = tmp_path / "colony", tmp_path / "builder-4-beat"
    program.write_text(OLD_WAIT)  # a command line that reads as a colony wait, which no session ending stops
    session = subprocess.Popen([sys.executable, "-c", SESSION])
    old = subprocess.Popen([sys.executable, str(program), "wait", str(beat)])
    other = subprocess.Popen([sys.executable, str(program), "wait", str(tmp_path / "builder-5-beat")])
    try:
        for process, name in ((old, "builder-4"), (other, "builder-5")):
            wait.write_json(waits.folder("demo") / f"{process.pid}.json",
                            {"pid": process.pid, "session": name, "token": name, "started": time.time()})
        monkeypatch.setattr(cli, "running_sessions", lambda config: [
            {"kind": "interactive", "name": "demo-builder-4", "pid": session.pid, "sessionId": "s4",
             "cwd": str(tmp_path / "clean")}])
        assert heartbeat_moves(beat)  # the wait runs and heartbeats

        assert stop.close(CONFIG, ["builder-4"]) == (["demo-builder-4"], [])
        assert session.wait(10) is not None
        assert old.wait(10) is not None  # no wait process remains
        assert heartbeat_stays(beat)  # and no new heartbeat
        assert other.poll() is None  # another helper's wait runs on
        assert f"stopped demo-builder-4, and its wait, process {old.pid}" in capsys.readouterr().out
    finally:
        finish(session, old, other)


ORPHAN = """
import sys, time
sys.path.insert(0, sys.argv[1])
from colony import wait
wait.INTERVAL = 0.2
wait.poll = lambda repo, state, me, project: False
wait.catch_up = wait.send_acks = lambda *args: None
sys.exit(wait.wait("acme/demo", "demo", wait.Session("builder-4", frozenset({"builder-4"})), follow=True))
"""


def test_a_real_wait_ends_by_itself_once_its_session_process_ends_without_a_stop(tmp_path, monkeypatch):
    """#2805: a wait whose session is gone, with no `colony stop`, ends at its next poll, as a real process on Windows
    too, where its session's end is read from Windows (recover.alive), so a missed stop holds no slot."""
    monkeypatch.setenv("HOME", str(tmp_path))
    session = subprocess.Popen([sys.executable, "-c", SESSION])
    monkeypatch.setenv(wait.CLAUDE_PID_ENV, str(session.pid))
    root = Path(stop.__file__).resolve().parent.parent
    orphan = subprocess.Popen([sys.executable, "-c", ORPHAN, str(root)], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
    state = wait.state_path("demo", "builder-4")
    try:
        deadline = time.monotonic() + 30
        while not state.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert orphan.poll() is None and heartbeat_moves(state)  # the wait runs and heartbeats

        session.kill()  # the session ends without a stop, as a crash or a closed window ends it
        session.wait(10)
        out, _ = orphan.communicate(timeout=30)
        assert orphan.returncode == 0
        assert f"its Claude Code session, process {session.pid}, no longer runs" in out
        assert heartbeat_stays(state)
    finally:
        finish(session, orphan)


# Finding sessions on every account, interactive ones in cmux included


def agents_world(tmp_path, monkeypatch, listed_by_folder: dict, envs: dict):
    """Stand-ins for `claude agents --json` per settings folder, and for each process's environment."""
    def run(cmd, **kwargs):
        folder = kwargs.get("env", {}).get("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
        return subprocess.CompletedProcess(cmd, 0, stdout=__import__("json").dumps(listed_by_folder.get(folder, [])))

    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli, "process_env", lambda pid: envs.get(pid, {}))
    monkeypatch.setattr(cli, "main_root", lambda: tmp_path / "repo")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: tmp_path))


def test_running_sessions_finds_interactive_helpers_on_every_account_by_their_colony_name(tmp_path, monkeypatch):
    """The cause of "no session named builder-1 runs on this computer" all day: `claude agents --json` lists an
    interactive session, such as a helper in a cmux workspace, with no `id` and under a name Claude Code made up, such
    as shop-e2, and running_sessions kept only sessions with an id and a `<project>-` name. Its listing
    went through only colony.toml's account folders too, so an account the config leaves out was never read."""
    (tmp_path / "repo" / ".worktrees" / "b1").mkdir(parents=True)
    for folder in (".claude", ".claude-work"):
        (tmp_path / folder).mkdir()
    config = {"project": {"name": "demo"}, "accounts": {"ana": {"config_dir": str(tmp_path / ".claude")}}}
    admin = str(tmp_path / ".claude-work")
    listed = {admin: [
        {"kind": "interactive", "name": "demo-calendar-e2", "pid": 501, "sessionId": "s-b1",
         "cwd": str(tmp_path / "repo" / ".worktrees" / "b1")},
        {"kind": "interactive", "name": "other-e3", "pid": 502, "sessionId": "s-x", "cwd": str(tmp_path)},
        {"kind": "background", "name": "demo-builder-2", "id": "bg2", "sessionId": "s-b2", "cwd": str(tmp_path)}]}
    envs = {501: {"COLONY_SESSION": "builder-1", "COLONY_LEAD": "ana-web-lead"},
            502: {"COLONY_SESSION": "builder-9"}}  # a Colony session of a project outside this clone
    agents_world(tmp_path, monkeypatch, listed, envs)
    monkeypatch.setattr(cli, "process_env", lambda pid: {**envs.get(pid, {}), "CMUX_WORKSPACE_ID": "W-501"}
                        if pid == 501 else envs.get(pid, {}))
    found = {agent["name"]: agent for agent in cli.running_sessions(config)}
    assert sorted(found) == ["demo-builder-1", "demo-builder-2"]
    helper = found["demo-builder-1"]
    assert (helper["config_dir"], helper["listed"], helper["cmux_workspace"]) == (admin, "demo-calendar-e2", "W-501")


def test_running_sessions_names_an_interactive_lead_by_its_waits_pulse(tmp_path, monkeypatch):
    from colony import wait

    (tmp_path / ".claude").mkdir()
    config = {"project": {"name": "demo"}, "accounts": {"ana": {"config_dir": str(tmp_path / ".claude")}}}
    listed = {str(tmp_path / ".claude"): [{"kind": "interactive", "name": "orchestrator", "pid": 601,
                                           "sessionId": "s-lead", "cwd": str(tmp_path / "repo")}]}
    agents_world(tmp_path, monkeypatch, listed, {601: {"COLONY_SESSION": "lead"}})
    wait.write_json(wait.state_path("demo", "ana-web-lead-pulse"), {"name": "ana-web-lead", "session": "s-lead"})
    assert [agent["name"] for agent in cli.running_sessions(config)] == ["demo-ana-web-lead"]


def test_handoff_names_the_open_work_releases_the_claims_and_tells_the_other_lead(tmp_path, monkeypatch, board,
                                                                                  capsys):
    monkeypatch.setattr(stop, "open_work", lambda root, config, login: [
        "ana/ops (3 commits, at 1a2b3c4)", "ana/pdf (1 commit, at 5d6e7f8, never pushed: push it first)"])
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    monkeypatch.setenv("COLONY_PERSON", "ana")
    monkeypatch.setenv("COLONY_LEAD", "ana-main-lead")
    monkeypatch.setattr(presence, "registry", lambda: {"ana-main-lead": {"person": "ana", "folders": ["src/ops/"]},
                                                       "ben-main-lead": {"person": "ben", "folders": ["server/"]}})
    written = []
    monkeypatch.setattr(presence, "write_registry", lambda leads: written.append(leads))
    assert stop.handoff(CONFIG, Namespace(to="@ben")) == 0
    assert written == [{"ben-main-lead": {"person": "ben", "folders": ["server/"]}}]
    assert board == ["@ben handoff: ana-main-lead stops, and its work is yours: ana/ops (3 commits, at 1a2b3c4); "
                     "ana/pdf (1 commit, at 5d6e7f8, never pushed: push it first). Its paths are free: src/ops/. Ask "
                     "@ben, not ana-main-lead, from now on"]
    assert "never pushed" in capsys.readouterr().out
    with pytest.raises(cli.ColonyError, match="hand work to another person's lead"):
        stop.handoff(CONFIG, Namespace(to="@ana"))


def test_open_work_lists_a_persons_unmerged_branches_and_the_unpushed_ones(tmp_path):
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    for key, value in (("user.name", "T"), ("user.email", "t@example.test")):
        git(clone, "config", key, value)
    (clone / "a.txt").write_text("a\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "base")
    git(clone, "remote", "add", "origin", str(origin))
    git(clone, "push", "-q", "origin", "main")
    for branch, push in (("ana/ops", True), ("ana/pdf", False), ("ben/api", True), ("ana/done", True)):
        git(clone, "checkout", "-q", "-b", branch, "main")
        if branch != "ana/done":
            (clone / f"{branch.replace('/', '-')}.txt").write_text("x\n")
            git(clone, "add", "-A")
            git(clone, "commit", "-qm", branch)
        if push:
            git(clone, "push", "-q", "origin", branch)
    git(clone, "checkout", "-q", "main")
    git(clone, "fetch", "-q", "origin")
    found = stop.open_work(clone, CONFIG, "ana")
    assert [line.split(" (", 1)[0] for line in found] == ["ana/ops", "ana/pdf"]
    assert "never pushed" in found[1] and "never pushed" not in found[0]


def fake_cmux(tmp_path, monkeypatch, body: str) -> Path:
    """A stand-in cmux on PATH, a shell script running `body`, that logs each call's arguments as one line."""
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    log = folder / "cmux.log"
    (folder / "cmux").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n{body}\n')
    (folder / "cmux").chmod(0o755)
    monkeypatch.setenv("PATH", stub_path(folder))
    return log


def test_a_workspace_cmux_065_refuses_for_its_running_process_closes_with_force(tmp_path, monkeypatch):
    """Regression (the 0.20.0 trial): cmux 0.65.2 refuses to close a workspace that runs a process, which every
    helper's does, so `colony stop` stopped no helper. On that answer alone, the close goes again with --force, by
    the same id."""
    log = fake_cmux(tmp_path, monkeypatch, f'[ "$3" = "--force" ] && exit 0\necho "{CMUX_065_REFUSAL}" >&2\nexit 1')
    assert cli.close_workspace("W-1") == ""
    assert log.read_text().splitlines() == ["workspace close W-1", "workspace close --force W-1"]


def test_an_older_cmux_with_no_force_closes_at_the_first_try_and_never_sees_the_flag(tmp_path, monkeypatch):
    log = fake_cmux(tmp_path, monkeypatch, 'case "$*" in *--force*) echo "unknown flag: --force" >&2; exit 2;; '
                                           'esac\n[ "$3" = "W-9" ] && { echo "Error: not_found" >&2; exit 1; }\nexit 0')
    assert cli.close_workspace("W-1") == ""
    assert log.read_text().splitlines() == ["workspace close W-1"]
    # Any other refusal is no ask for --force: it is said in cmux's words, with no second try.
    assert cli.close_workspace("W-9") == "cmux didn't close workspace W-9: Error: not_found"
    assert log.read_text().splitlines() == ["workspace close W-1", "workspace close W-9"]


def test_a_workspace_that_does_not_close_even_with_force_keeps_its_session_and_names_it(sessions, board, tmp_path,
                                                                                        monkeypatch, capsys):
    """A session cmux alone shows, whose workspace will not close, is kept: its line names it and cmux's words, and
    the stop ends with 1. An interactive one was asked to end already, so it counts as stopped, and its line says
    its workspace stayed open."""
    monkeypatch.setattr(cli, "close_workspace", REAL_CLOSE_WORKSPACE)
    log = fake_cmux(tmp_path, monkeypatch, f'[ "$3" = "--force" ] && {{ echo "Error: internal: busy" >&2; exit 1; }}'
                                           f'\necho "{CMUX_065_REFUSAL}" >&2\nexit 1')
    monkeypatch.setattr(cli, "cmux_workspaces", lambda: [{"id": "W-1", "title": "demo-builder-1",
                                                          "cwd": str(tmp_path / "clean")}])
    assert stop.stop(CONFIG, Namespace(names=["builder-1"], force=False)) == 1
    out = capsys.readouterr()
    assert "kept demo-builder-1: it didn't stop: cmux didn't close workspace W-1: Error: internal: busy" in out.err
    assert "stopped demo-builder-1" not in out.out
    assert log.read_text().splitlines() == ["workspace close W-1", "workspace close --force W-1"]
    listed = [{"kind": "interactive", "name": "demo-board", "pid": 22, "sessionId": "s2", "cwd": str(tmp_path / "clean"),
               "cmux_workspace": "W-2"}]
    monkeypatch.setattr(cli, "running_sessions", lambda config: listed)
    assert stop.stop(CONFIG, Namespace(names=["board"], force=False)) == 0
    assert "stopped demo-board, but its cmux workspace stayed open: cmux didn't close workspace W-2: Error: " \
           "internal: busy" in capsys.readouterr().out
