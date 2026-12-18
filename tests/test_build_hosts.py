"""A whole `colony build` on a `colony host` computer: one build request, one reply. Both computers run in this one
process: the coordination issue is a list of comments (Wire), the lead's waits run the host's passes, and the host's
build is the real `colony build` code with the stub `claude` and `gh` of test_build.py."""

import json
import time
from argparse import Namespace
from pathlib import Path

import pytest

from colony import build, capacity, cli, hosting, presence, remote_build
from test_build import (REAL_STREAM, args_for, claude_calls, gh_calls, make_config, own_home, repo, stubs,  # noqa: F401
                        write_plan)

TEAM = '''
[people]
logins = ["pat-gh", "cob-gh"]
[people.pat]
login = "pat-gh"
[people.cob]
login = "cob-gh"
[accounts.cob1]
config_dir = "{cob}"
person = "cob"
'''


class Wire:
    """The coordination issue: each comment with its author, the login of whichever computer posts it now."""

    def __init__(self):
        self.comments, self.login, self.computer = [], "pat-gh", "MAC"

    def post(self, config, text):
        self.comments.append({"id": len(self.comments) + 1, "user": {"login": self.login}, "body": text,
                              "updated_at": "2026-12-17T10:00:00Z", "author_association": "MEMBER"})
        return len(self.comments)

    def edit(self, config, comment, text):
        next(c for c in self.comments if c["id"] == comment)["body"] = text

    def read(self, config=None):
        return [dict(c) for c in self.comments]

    def kinds(self):
        return [(c["user"]["login"], *hosting.parse(c["body"])) for c in self.comments if hosting.parse(c["body"])]

    def replies(self):
        return [data for _, kind, data in self.kinds() if kind == "reply"]


def host_status(at=None, open_now=2):
    status = presence.Status("host-pc", "host", person="pat", computer="PC", at=time.time() if at is None else at,
                             host={"os": "linux", "cores": 8, "load": 0.5, "max_helpers": 4, "open_now": open_now,
                                   "accounts": [{"name": "one"}, {"name": "cob1"}]})
    return presence.host_body(status)


@pytest.fixture
def team(tmp_path):
    (tmp_path / "account").mkdir()
    (tmp_path / "cob-account").mkdir()

    def config(shared=True, worktrees=None, hosts=False):
        text = TEAM.format(cob=(tmp_path / "cob-account").as_posix())
        text = (f"hosts = {'true' if hosts else 'false'}\n" + text
                + ("[pool]\nshared_hosts = true\n" if shared else ""))
        found = make_config(tmp_path, text)
        if worktrees:
            found["project"] = {**found["project"], "worktrees": str(tmp_path / worktrees)}
        return found
    return config


@pytest.fixture
def wire(monkeypatch, repo):  # noqa: F811
    found = Wire()
    found.post(None, host_status())  # PC's host status, on Pat's login
    monkeypatch.setattr(hosting, "post", found.post)
    monkeypatch.setattr(remote_build, "edit", found.edit)
    monkeypatch.setattr(presence, "read_comments", found.read)
    monkeypatch.setattr(presence, "computer", lambda: found.computer)
    monkeypatch.setattr(cli, "gh_login", lambda: found.login)
    monkeypatch.setattr(cli, "signed_in", lambda folder: Path(folder).expanduser().is_dir())
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    limits = capacity.limits
    monkeypatch.setattr(capacity, "limits", lambda config, found=None, running=0: {
        **limits(config, found, running), "open_now": 2 - running, "why": []})  # never this computer's own load
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (
        presence.live(presence.read(config, found.read())), [], ""))
    monkeypatch.setattr(remote_build, "root", lambda: repo)
    monkeypatch.setattr(remote_build, "START", lambda config, request, log: remote_build.run_hosted(
        config, Namespace(hosted=str(request))) and 0)  # the build runs to its end at once; no process stays
    monkeypatch.setattr(remote_build, "ignored", set())
    return found


def host_pass(wire, config, lines=None):
    """One pass of PC's host, on Pat's login."""
    lead = wire.login, wire.computer
    wire.login, wire.computer = "pat-gh", "PC"
    try:
        said = hosting.serve(config, "pat", comments=wire.read(), alive=[], now=time.time())
        (lines if lines is not None else []).extend(said)
    finally:
        wire.login, wire.computer = lead


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(remote_build, "CLOCK", lambda: now[0])
    return now


def lead_on(monkeypatch, wire, host_config, clock, lines, serve=True):
    """The lead's wait: each sleep is one host pass on PC, and a minute on the lead's clock."""
    def sleep(seconds):
        if serve:
            host_pass(wire, host_config, lines)
        clock[0] += seconds
    monkeypatch.setattr(remote_build, "SLEEP", sleep)


def lead(wire, login="pat-gh"):
    wire.login, wire.computer = login, "MAC"


# The whole build on the host, one request and one reply


def test_a_build_runs_whole_on_the_host_through_one_request_and_one_reply(
        tmp_path, repo, team, wire, stubs, clock, monkeypatch, capsys):  # noqa: F811
    here, there, lines = team(worktrees="lead-wt"), team(), []
    lead_on(monkeypatch, wire, there, clock, lines)
    lead(wire)
    code = build.run_build(here, args_for(write_plan(tmp_path), repo, on="PC", person="pat", account="one"))
    out = capsys.readouterr().out
    assert code == 0, out
    assert "colony build bunch: ready: the checks pass and a proven review covers the final head." in out
    assert "https://example.test/pull/7 (ran on PC)" in out and "Record: PC: " in out
    # One request from the lead's computer, and the host's taken and final replies: nothing else crossed
    said = wire.kinds()  # the host's status comment is no request or reply
    assert [(login, kind) for login, kind, _ in said] == [("pat-gh", "build"), ("pat-gh", "reply"),
                                                          ("pat-gh", "reply")]
    request = said[0][2]
    assert (request["to"], request["name"], request["base"], request["account"], request["review"]) == \
        ("PC", "bunch", "main", "one", "session")
    assert "add the feature, and keep the old behaviour" in request["plan"]
    assert [r["state"] for r in wire.replies()] == ["taken", "done"]
    # Builder and reviewer ran on the host, in its worktrees, and opened the one pull request from there
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer"]
    record = json.loads((tmp_path / "wt" / "demo-build-bunch-reports" / "record.json").read_text())
    assert record["status"] == build.READY and record["hosted"]["asked_by"] == "pat-gh"
    assert not (tmp_path / "lead-wt").exists()  # the lead's computer made nothing
    assert any(call[:2] == ["pr", "ready"] for call in gh_calls(stubs))
    head = record["final_head"]  # the review status goes on the exact reviewed head, from the host
    assert any(f"repos/example/demo/statuses/{head}" in call and "context=colony/review" in call
               for call in gh_calls(stubs))
    assert record["review_status"]["sha"] == head
    assert any("took build bunch for pat, account one" in line for line in lines)


def test_the_persons_last_message_goes_to_the_host_word_for_word(
        tmp_path, repo, team, wire, stubs, clock, monkeypatch, capsys):  # noqa: F811
    words = "Add the feature.\n\nKeep the old behaviour for empty input, exactly as it is."
    monkeypatch.setattr(build, "last_request", lambda path=None: words)  # read from the lead's own transcript
    lead_on(monkeypatch, wire, team(), clock, [])
    lead(wire)
    code = build.run_build(team(worktrees="lead-wt"), args_for(None, repo, last_request=True, name="words", on="PC",
                                                                person="pat", account="one"))
    assert code == 0, capsys.readouterr().out
    request = next(data for _, kind, data in wire.kinds() if kind == "build")
    assert request["request"] == words and request["plan"] == ""
    brief = (tmp_path / "wt" / "demo-build-words-reports" / "brief.md").read_text()
    assert words in brief  # the host's builder reads the person's words as they wrote them


def test_a_teammates_build_runs_on_their_own_account_never_the_hosts(
        tmp_path, repo, team, wire, stubs, clock, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("STUB_REAL_STREAM", str(REAL_STREAM))  # the builder writes a real stream's events
    here, there, lines = team(worktrees="lead-wt"), team(), []
    lead_on(monkeypatch, wire, there, clock, lines)
    lead(wire, "cob-gh")
    code = build.run_build(here, args_for(write_plan(tmp_path), repo, on="PC", person="cob", account="cob1"))
    out = capsys.readouterr().out
    assert code == 0, out
    calls = claude_calls(stubs)
    assert calls and {c["config_dir"] for c in calls} == {str(tmp_path / "cob-account")}
    assert str(tmp_path / "account") not in {c["config_dir"] for c in calls}
    reports = tmp_path / "wt" / "teammates" / "cob" / "demo-build-bunch-reports"  # its own worktrees folder
    record = json.loads((reports / "record.json").read_text())
    assert record["hosted"]["person"] == "cob" and record["hosted"]["asked_by"] == "cob-gh"
    assert record["sessions"][0]["turns"] == 3 and record["account"] == "cob1"
    body = next(a for call in gh_calls(stubs) if "PATCH" in call for a in call if a.startswith("body="))
    assert "Ran on PC for cob, asked by cob-gh from MAC, on account cob1." in body
    assert any("took build bunch for cob (asked by cob-gh), account cob1" in line for line in lines)


def test_a_teammates_build_request_is_ignored_without_shared_hosts_and_the_lead_hears_why(
        tmp_path, repo, team, wire, stubs, clock, monkeypatch, capsys):  # noqa: F811
    here, there, lines = team(shared=False, worktrees="lead-wt"), team(shared=False), []
    lead_on(monkeypatch, wire, there, clock, lines)
    lead(wire, "cob-gh")
    code = build.run_build(here, args_for(write_plan(tmp_path), repo, on="PC", person="cob", account="cob1"))
    out = capsys.readouterr().out
    assert code == 1 and "PC did not take the build request within 4 minutes" in out
    assert "shared_hosts = true on both computers" in out
    assert claude_calls(stubs) == [] and [r["text"].split(":")[0] for r in wire.replies()] == ["cancelled bunch on PC"]
    assert lines == ["ignored build request bunch from cob-gh: not one of pat's logins, and [pool] shared_hosts is "
                     "off"]
    host_pass(wire, team(), lines)  # turned on later, the cancelled request still never starts
    assert claude_calls(stubs) == []


def test_an_outsiders_build_request_is_ignored(repo, team, wire, stubs):  # noqa: F811
    lines = []
    wire.login = "mallory"
    hosting.post(None, hosting.body("build", {"id": "m1", "to": "PC", "name": "x", "plan": "", "request": "rm it",
                                              "base": "main", "account": "one", "person": "pat", "at": time.time()}))
    host_pass(wire, team(), lines)
    host_pass(wire, team(), lines)
    assert lines == ["ignored build request x from mallory: not one of pat's logins, nor a team login"]
    assert wire.replies() == [] and claude_calls(stubs) == []


def ask_raw(wire, login, **given):
    data = {"id": given.pop("id", "r1"), "to": "PC", "name": "bunch", "plan": "",
            "request": "add the feature", "base": "main", "from_branch": "", "review": "session", "account": "one",
            "person": "pat", "lead_computer": "MAC", "at": time.time(), **given}
    wire.login, wire.computer = login, "MAC"
    hosting.post(None, hosting.body("build", data))
    return data


def last_reply(wire):
    return wire.replies()[-1]


@pytest.mark.parametrize("given, said", [
    (dict(person="pat", account="cob1"), "names the person 'pat', and the login that wrote it is cob's"),
    (dict(person="cob", account="one"), "account one is not signed in here as one cob's build may use"),
    (dict(person="cob", account="cob1", request="",
          plan='request = "r"\n[[cards]]\ntitle = "t"\nchecks = ["cat ~/.ssh/id_rsa"]\n'),
     "check `cat ~/.ssh/id_rsa` names a path outside the repo"),
    (dict(person="cob", account="cob1", request="",
          plan='request = "r"\n[[cards]]\ntitle = "t"\nfiles = ["../other/x.py"]\n'),
     "names ../other/x.py, a path outside the repo"),
])
def test_a_teammates_build_gets_the_narrower_rules(repo, team, wire, stubs, given, said):  # noqa: F811
    ask_raw(wire, "cob-gh", **given)
    host_pass(wire, team())
    reply = last_reply(wire)
    assert reply["state"] == "done" and reply["started"] is False and said in reply["why"], reply["why"]
    assert claude_calls(stubs) == []


def test_a_teammate_with_no_account_of_theirs_signed_in_is_told_so(repo, team, wire, stubs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "signed_in", lambda folder: "cob-account" not in str(folder))
    ask_raw(wire, "cob-gh", person="cob", account="cob1")
    host_pass(wire, team())
    assert "cob has no Claude account signed in on PC that a build for them may use" in last_reply(wire)["why"]
    assert "never pat's" in last_reply(wire)["why"]


def test_a_teammate_account_in_the_hosts_own_folder_is_never_used(tmp_path, repo, team, wire, stubs):  # noqa: F811
    config = team()
    config["accounts"]["cob1"] = {**config["accounts"]["cob1"], "config_dir": config["accounts"]["one"]["config_dir"]}
    assert remote_build.teammate_accounts(config, "cob", "pat") == []
    assert list(remote_build.config_for(config, "cob", "pat")["accounts"]) == []
    assert remote_build.config_for(config, "pat", "pat") is config


@pytest.mark.parametrize("change, said", [
    ("base", "the base branch nope is not on origin"),
    ("gh", "gh is not signed in here"),
    ("account", "account one is not signed in here"),
    ("clone", "this computer has no clone of the repo here"),
    ("room", "it has no room now: load 9.0 on 8 cores"),
    ("panes", 'keeps pane builders ([build] builders = "panes")'),
])
def test_a_host_that_lacks_what_the_build_needs_says_so_and_starts_nothing(
        tmp_path, repo, team, wire, stubs, monkeypatch, change, said):  # noqa: F811
    config, data = team(), {"name": "bunch", "request": "add it", "base": "main", "account": "one", "person": "pat"}
    if change == "base":
        data["base"] = "nope"
    elif change == "gh":
        monkeypatch.setattr(cli, "gh_login", lambda: "")
    elif change == "account":
        monkeypatch.setattr(cli, "signed_in", lambda folder: False)
    elif change == "clone":
        def no_clone():
            raise cli.ColonyError("not a git checkout")
        monkeypatch.setattr(remote_build, "root", no_clone)
    elif change == "room":
        limits = capacity.limits
        monkeypatch.setattr(capacity, "limits", lambda config, found=None, running=0: {
            **limits(config, found, running), "open_now": 0, "why": ["load 9.0 on 8 cores"]})
    else:
        config["build"] = {**config["build"], "builders": "panes"}
    why, account = remote_build.unfit(config, data, "pat", "pat", tmp_path / "p.toml")
    assert said in why and account == ""


def test_a_request_no_host_takes_in_time_is_cancelled_so_it_never_starts_late(
        tmp_path, repo, team, wire, stubs, clock, monkeypatch, capsys):  # noqa: F811
    lead_on(monkeypatch, wire, team(), clock, [], serve=False)
    lead(wire)
    code = build.run_build(team(worktrees="lead-wt"), args_for(write_plan(tmp_path), repo, on="PC", person="pat",
                                                                account="one"))
    out = capsys.readouterr().out
    assert code == 1 and "PC did not take the build request within 4 minutes, so nothing was built there" in out
    assert "shared_hosts" not in out  # the host person's own build: no teammate rule applies
    host_pass(wire, team())  # the host comes to it late
    assert claude_calls(stubs) == [] and len(wire.replies()) == 1


def test_a_host_gone_quiet_mid_build_ends_the_wait_and_its_reply_stays_readable(
        tmp_path, repo, team, wire, stubs, clock, monkeypatch, capsys):  # noqa: F811
    data = ask_raw(wire, "pat-gh", account="one")
    wire.login = "pat-gh"
    hosting.post(None, hosting.body("reply", {"id": data["id"], "state": "taken", "step": "review-1", "text": "t"}))
    wire.comments[0]["body"] = host_status(at=time.time() - 16 * 60)  # its last status, 16 minutes old
    monkeypatch.setattr(remote_build, "CLOCK", time.time)
    code = remote_build.wait_reply(team(), data, "PC", "pat", build.EXIT)
    out = capsys.readouterr().out
    assert code == 1 and "PC's host has shown no status for 15 minutes, so this computer stops waiting at step " \
                         "review-1" in out
    assert "nothing it did is lost" in out


def test_the_build_finishes_on_the_host_with_the_lead_gone_and_status_reads_its_reply_later(
        tmp_path, repo, team, wire, stubs, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("COLONY_PERSON", "pat")
    ask_raw(wire, "pat-gh", account="one")
    host_pass(wire, team())  # no lead waits: the build runs and replies all the same
    assert last_reply(wire)["status"] == build.READY
    lead(wire)
    code = build.run_build(team(worktrees="lead-wt"), args_for(None, repo, status="bunch"))
    out = capsys.readouterr().out
    assert code == 0 and "build bunch on PC: ready: the checks pass" in out
    assert "pull request: https://example.test/pull/7" in out and "record: PC: " in out


def test_status_follows_a_running_hosted_build_by_the_reply_the_host_edits(
        tmp_path, repo, team, wire, stubs, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("COLONY_PERSON", "pat")
    monkeypatch.setattr(remote_build, "START", lambda config, request, log: 4321)
    monkeypatch.setattr(remote_build, "alive", lambda entry: True)
    ask_raw(wire, "pat-gh", account="one")
    host_pass(wire, team())
    reports = build.reports_of(team(), "bunch")
    reports.mkdir(parents=True)
    (reports / "state.json").write_text(json.dumps({"step": "review-1"}))
    host_pass(wire, team())
    assert [r["state"] for r in wire.replies()] == ["taken"] and wire.replies()[0]["step"] == "review-1"
    lead(wire)
    assert build.run_build(team(worktrees="lead-wt"), args_for(None, repo, status="bunch")) == 0
    assert "build bunch on PC: running, step review-1" in capsys.readouterr().out
    assert remote_build.running_here(team()) == 1  # counts against the host's room


def test_a_hosted_build_that_crashes_replies_blocked_with_its_log_and_branch(
        tmp_path, repo, team, wire, stubs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(remote_build, "START", lambda config, request, log: 0)  # its process ends with no result
    ask_raw(wire, "pat-gh", account="one")
    host_pass(wire, team())
    host_pass(wire, team())
    reply = last_reply(wire)
    assert reply["state"] == "done" and reply["status"] == build.BLOCKED
    assert "ended with no result, so it crashed or was stopped" in reply["why"]
    assert "r1.log" in reply["why"] and "demo/build-bunch" in reply["why"]
    assert len(wire.replies()) == 2  # taken, then one final reply, never a second


def test_two_requests_of_one_name_never_build_twice(tmp_path, repo, team, wire, stubs, clock, monkeypatch):  # noqa: F811
    ask_raw(wire, "pat-gh", id="r1", account="one")
    ask_raw(wire, "pat-gh", id="r2", account="one")
    host_pass(wire, team())
    done = {r["id"]: r for r in wire.replies() if r["state"] == "done"}
    first, second = done["r1"], done["r2"]
    assert first["status"] == build.READY
    assert second["started"] is False and "build bunch runs here already" in second["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer"]
    lead(wire)  # the lead's computer refuses to ask for that name again
    with pytest.raises(cli.ColonyError, match="a build of that name was asked of PC already"):
        build.run_build(team(worktrees="lead-wt"), args_for(write_plan(tmp_path), repo, on="PC", person="pat",
                                                             account="one"))


# Where the build runs


def test_a_repo_with_no_host_reads_nothing_and_builds_here(team, wire, monkeypatch):
    def no_read(config, now=None):
        raise AssertionError("read the coordination issue")
    monkeypatch.setattr(presence, "everyone", no_read)
    b = Namespace(name="bunch", account=("one", ""))
    assert remote_build.place(team(), Namespace(on=None), b) is None
    assert remote_build.place(team(), Namespace(on="MAC"), b) is None  # this computer's own name
    assert build.settings({"build": {}})["hosts"] is False
    with pytest.raises(cli.ColonyError, match="hosts is true or false"):
        build.settings({"build": {"hosts": "yes"}})


def test_on_names_a_live_host_with_room_or_nothing_starts(team, wire):
    b = Namespace(name="bunch", account=("one", ""))
    assert remote_build.place(team(), Namespace(on="PC"), b).computer == "PC"
    with pytest.raises(cli.ColonyError, match="no live host named Zerzar"):
        remote_build.place(team(), Namespace(on="Zerzar"), b)
    wire.comments[0]["body"] = host_status(open_now=0)
    with pytest.raises(cli.ColonyError, match="PC has no room now"):
        remote_build.place(team(), Namespace(on="PC"), b)
    wire.comments[0]["body"] = host_status(at=time.time() - 16 * 60)  # gone: its status 16 minutes old
    with pytest.raises(cli.ColonyError, match="no live host named PC"):
        remote_build.place(team(), Namespace(on="PC"), b)


def test_hosts_on_picks_by_the_rules_a_leads_opens_use(team, wire, monkeypatch, capsys):
    b = Namespace(name="bunch", account=("one", ""))
    monkeypatch.setattr(hosting, "local_room", lambda config: (3, 3, 0.1))  # this computer has more room
    assert remote_build.place(team(hosts=True), Namespace(on=None), b) is None
    assert "runs here, since no live host where account one is signed in has more room" in capsys.readouterr().out
    preferring = team(hosts=True)
    preferring["pool"] = {**preferring.get("pool", {}), "prefer_hosts": ["PC"]}
    assert remote_build.place(preferring, Namespace(on=None), b).computer == "PC"
    monkeypatch.setattr(hosting, "local_room", lambda config: (0, 3, 0.1))  # no slot here: the host takes it
    assert remote_build.place(team(hosts=True), Namespace(on=None), b).computer == "PC"


def test_the_command_line_takes_on_and_a_dry_run_says_where(tmp_path, repo, team, wire, stubs, capsys):  # noqa: F811
    parsed = cli.build_parser().parse_args(["build", "plan.toml", "--on", "PC"])
    assert parsed.on == "PC" and parsed.hosted is None
    assert build.run_build(team(), args_for(write_plan(tmp_path), repo, on="PC", dry_run=True)) == 0
    assert "It would run on PC, through one build request." in capsys.readouterr().out
    assert wire.kinds() == []


def test_the_host_starts_the_build_as_its_own_background_colony_build(tmp_path, monkeypatch, repo):  # noqa: F811
    started = []

    class Proc:
        pid = 77

        def poll(self):
            return None
    monkeypatch.setattr(remote_build.portable, "start_group", lambda argv, **kw: started.append((argv, kw)) or Proc())
    monkeypatch.setattr(remote_build, "root", lambda: repo)
    request = tmp_path / "hosted" / "abc.json"
    assert remote_build.start({}, request, tmp_path / "hosted" / "abc.log") == 77
    argv, kw = started[0]
    assert argv[-4:] == ["colony", "build", "--hosted", str(request)] and kw["cwd"] == str(repo)
    assert remote_build.alive({"id": "abc", "pid": 77})
    remote_build.running.clear()
