"""Leads open helpers on a `colony host` computer: the pick, the requests, the host's side and the fallback."""
import argparse

import pytest

from colony import capacity, hosting, portable, presence, stop

CONFIG = {"project": {"name": "demo", "repo": "ana/demo"}, "accounts": {"a": {}, "b": {}},
          "people": {"ana": {"login": "ana-gh"}}}
HERE = "this-mac"


def host(computer, open_now, load=0.0, cores=8, accounts=("a", "b")):
    return presence.Status(f"host-{computer}", "host", computer=computer,
                           host={"open_now": open_now, "load": load, "cores": cores,
                                 "accounts": [{"name": name} for name in accounts]})


def args(**given):
    return argparse.Namespace(**{"hosts": True, "here": False, "dry_run": False, "account": "a", "person": "ana", **given})


@pytest.fixture(autouse=True)
def setting(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(presence, "computer", lambda: HERE)
    monkeypatch.setattr(hosting, "local_room", lambda config: (1, 0.5))
    monkeypatch.setattr(hosting.cli, "gh_login", lambda: "ana-gh")
    hosting.planned.clear()
    posted = []
    monkeypatch.setattr(hosting, "post", lambda config, text: posted.append(text))
    return posted


def test_the_pick_takes_the_computer_with_the_most_room_where_the_account_is_signed_in():
    alive = [host("win", 3, load=4.0), host("box", 3, load=1.0), host("small", 1)]
    assert hosting.choose(CONFIG, args(), "a", alive).computer == "box"  # most slots, the lower load breaks the tie
    assert hosting.choose(CONFIG, args(), "c", alive) is None  # the account is signed in on no host
    assert hosting.choose(CONFIG, args(), "a", [host("small", 1, load=4.0)]) is None  # this computer has as much room
    assert hosting.choose(CONFIG, args(here=True), "a", alive) is None


def test_with_no_host_everything_opens_here_as_today():
    alive = [presence.Status("ana-main-lead", "lead", computer=HERE), presence.Status("builder-1", "helper")]
    assert hosting.choose(CONFIG, args(), "a", alive) is None


def test_an_open_request_names_the_session_lead_role_card_and_account(setting):
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead", card="12"), host("win", 3), "builder-3", "builder",
                         "demo-builder-3", "prompt")
    kind, data = hosting.parse(setting[0])
    assert kind == "open" and (data["to"], data["name"], data["lead"], data["role"], data["card"], data["account"]) \
        == ("win", "builder-3", "ana-main-lead", "builder", "12", "a")
    assert hosting.planned == {"win": 1}  # the next pick counts it


def comment(login, kind, **data):
    return {"user": {"login": login}, "body": hosting.body(kind, {"id": data.pop("id", "r1"), **data})}


def test_the_host_ignores_another_logins_request_and_a_dead_leads(monkeypatch, setting):
    opened = []
    monkeypatch.setattr(hosting, "open_here", lambda config, data, person: opened.append(data["name"]) or "opened")
    request = dict(to=HERE, name="builder-3", role="builder", lead="ana-main-lead", account="a", at=1000.0)
    lead = presence.Status("ana-main-lead", "lead")
    comments = [comment("mallory", "open", id="x1", **request),
                comment("ana-gh", "open", id="x2", **{**request, "lead": "ana-gone-lead"}),
                comment("ana-gh", "open", id="x3", **{**request, "to": "other-pc"})]
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1010.0) == [] and opened == []
    comments.append(comment("ana-gh", "open", id="x4", **request))
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1010.0) == ["opened"] and opened == ["builder-3"]
    assert hosting.parse(setting[-1]) == ("reply", {"id": "x4", "text": "opened"})
    comments.append({"user": {"login": "ana-gh"}, "body": setting[-1]})  # answered once only
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1010.0) == []


def test_an_untaken_request_falls_back_to_the_wave_queue(monkeypatch, setting):
    spawned = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), host("win", 3), "builder-3", "builder", "t", "p")
    assert hosting.check_pending(CONFIG, comments=[], now=1060.0) == []  # still within the host's minutes
    lines = hosting.check_pending(CONFIG, comments=[], now=1000.0 + hosting.PATIENCE + 1)
    assert lines == [f"win did not take builder-3 within {hosting.PATIENCE // 60} minutes, so one helper waits in "
                     "this computer's wave queue instead"]
    assert spawned and spawned[0][3:6] == ["open-later", "1", "--lead"] and "ana-main-lead" in spawned[0]
    assert hosting.check_pending(CONFIG, comments=[], now=5000.0) == []  # heard once


def test_a_reply_reaches_the_lead_and_ends_the_wait(monkeypatch, setting):
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    hosting.request_open(CONFIG, args(), host("win", 3), "builder-3", "builder", "t", "p")
    rid = hosting.parse(setting[0])[1]["id"]
    reply = {"user": {"login": "ana-gh"}, "body": hosting.body("reply", {"id": rid, "text": "opened builder-3 on win, "
                                                                                       "account a"})}
    assert hosting.check_pending(CONFIG, comments=[reply], now=1010.0) == ["opened builder-3 on win, account a"]
    assert hosting.check_pending(CONFIG, comments=[], now=9999.0) == []


def test_stop_reaches_a_session_a_host_runs(monkeypatch, setting):
    alive = [host("win", 2), presence.Status("builder-3", "helper", computer="win"),
             presence.Status("builder-1", "helper", computer=HERE)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-3"], force=False)) == 0
    kind, data = hosting.parse(setting[0])
    assert (kind, data["to"], data["name"]) == ("stop", "win", "builder-3")
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-8"], force=False, on="box")) == 0  # named outright
    assert hosting.parse(setting[1])[1]["to"] == "box"
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False: (closed.extend(names) or names, []))
    monkeypatch.setattr(stop, "tell_stopped", lambda config, stopped, kept: None)
    request = comment("ana-gh", "stop", id="s1", to=HERE, name="builder-3", at=1000.0)
    assert hosting.serve(CONFIG, "ana", [request], [], now=1001.0) == [f"stopped builder-3 on {HERE}"]
    assert closed == ["builder-3"]


def test_the_windows_open_line_uses_wt_and_falls_back_to_a_console_window(monkeypatch):
    monkeypatch.setattr(portable.shutil, "which", lambda name: "C:/wt.exe" if name == "wt" else None)
    line, flags = portable.window_line(["claude", "--permission-mode", "x"], "demo-builder-3", "C:/repo")
    assert line[:6] == ["C:/wt.exe", "-w", "0", "new-tab", "--title", "demo-builder-3"] and flags == 0
    assert line[-2:] == ["--permission-mode", "x"]
    monkeypatch.setattr(portable.shutil, "which", lambda name: None)
    line, flags = portable.window_line(["claude", "-p"], "t", "C:/repo")
    assert line == ["claude", "-p"] and flags == portable.CREATE_NEW_CONSOLE
    assert not any("cmux" in part for part in line)


def test_open_on_names_a_live_host_or_this_computer():
    alive = [host("win", 0), host("box", 3)]
    assert hosting.choose(CONFIG, args(on="win"), "a", alive).computer == "win"
    assert hosting.choose(CONFIG, args(on=HERE), "a", alive) is None
    with pytest.raises(hosting.cli.ColonyError, match="no live host named gone-pc"):
        hosting.choose(CONFIG, args(on="gone-pc"), "a", alive)
