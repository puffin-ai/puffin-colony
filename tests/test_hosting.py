"""Leads open helpers on a `colony host` computer: the pick, the requests, the host's side and the fallback."""
import argparse
import json

import pytest

from colony import capacity, hosting, messages, portable, presence, stop, transport, wait

CONFIG = {"project": {"name": "demo", "repo": "ana/demo"}, "accounts": {"a": {}, "b": {}},
          "people": {"ana": {"login": "ana-gh"}}}
HERE = "this-mac"
READ_COMMENTS = presence.read_comments  # the fixture stubs it; the coordination move's tests read through it
LOCAL_ROOM = hosting.local_room  # the fixture stubs it; the #144 check reads this computer through it


def host(computer, open_now, load=0.0, cores=8, accounts=("a", "b"), max_helpers=4):
    return presence.Status(f"host-{computer}", "host", computer=computer,
                           host={"open_now": open_now, "load": load, "cores": cores, "max_helpers": max_helpers,
                                 "accounts": [{"name": name} for name in accounts]})


def args(**given):
    return argparse.Namespace(**{"hosts": True, "here": False, "dry_run": False, "account": "a", "person": "ana", **given})


@pytest.fixture(autouse=True)
def setting(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(presence, "computer", lambda: HERE)
    monkeypatch.setattr(hosting, "local_room", lambda config: (1, 4, 0.5))
    monkeypatch.setattr(hosting.cli, "gh_login", lambda: "ana-gh")
    hosting.planned.clear()
    posted = []
    monkeypatch.setattr(hosting, "post", lambda config, text: posted.append(text))
    monkeypatch.setattr(presence, "read_comments", lambda config: [])  # no test reads GitHub
    return posted


def test_the_pick_takes_the_computer_with_the_most_room_where_the_account_is_signed_in():
    alive = [host("win", 3, load=4.0), host("box", 3, load=1.0), host("small", 1)]
    assert hosting.choose(CONFIG, args(), "a", alive).computer == "box"  # most slots, the lower load breaks the tie
    assert hosting.choose(CONFIG, args(), "c", alive) is None  # the account is signed in on no host
    assert hosting.choose(CONFIG, args(), "a", [host("small", 1, load=4.0)]) is None  # this computer has as much room
    assert hosting.choose(CONFIG, args(here=True), "a", alive) is None


def zerzar(open_now=4, max_helpers=8):
    """Zerzar's host status as the Mac read it on the coordination issue in bench run 2026-12-02-6: live, Windows,
    32 cores at load 6.2, helpers 4 of 8, 4 more now, its accounts signed in."""
    now = hosting.time.time()
    status = presence.Status("host-zerzar", "host", person="ana", computer="Zerzar", at=now, host={
        "os": "windows", "cores": 32, "load": 6.2389937106918225, "free_memory_gb": 28.5, "max_helpers": max_helpers,
        "open_now": open_now, "tests_free": 1, "busy": False, "why": [],
        "helpers": ["builder-2", "builder-40", "builder-5", "builder-7"],
        "accounts": [{"name": name, "room": f"{name}: 5h 10%", "at": now} for name in ("a", "b")]})
    return presence.parse(presence.host_body(status))  # through its comment, as every computer reads it


def busy_mac(monkeypatch, alive):
    """This computer as the Mac stood in run 6: 18 cores at load 73, running its 4 helpers of 4."""
    monkeypatch.setattr(hosting, "local_room", LOCAL_ROOM)
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(18, 64.0, 20.0, 200.0, 73.0))
    monkeypatch.setattr(capacity, "cores", lambda: 18)
    running = [{"name": f"builder-{n}"} for n in range(1, 5)]
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: running)
    monkeypatch.setattr(capacity, "local_helpers", lambda config, here: [agent["name"] for agent in here])
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))


def test_144_sends_an_open_from_a_mac_past_its_load_and_helper_caps_to_the_host_that_shows_room(monkeypatch):
    """Bench run 2026-12-02-6: `colony open` on the Mac, at load 73 on 18 cores and 4 of its 4 helpers, waited 7.7
    minutes in the Mac's queue, and `colony open --account admin` said no live host had room, while Zerzar showed 4
    of 8. Its status was on a second coordination issue the Mac never read; with that status in view, #144 sends both
    opens to Zerzar at once."""
    host_status = zerzar()
    assert host_status.kind == "host" and host_status.host["open_now"] == 4
    busy_mac(monkeypatch, [host_status])
    assert hosting.local_room(CONFIG)[0] == 0  # busy and at its cap: no slot here
    for account in ("a", "b"):
        found = capacity.refuse_past_room(CONFIG, args(account=account, name="bench-copy"), "bench-copy")
        assert found is not None and found.computer == "Zerzar"
    busy_mac(monkeypatch, [])  # with no host in view, it refuses, as it did on the Mac
    with pytest.raises(capacity.cli.ColonyError, match="no live host has room"):
        capacity.refuse_past_room(CONFIG, args(name="bench-copy"), "bench-copy")


def test_open_with_no_slot_here_and_no_host_names_the_exact_queued_open(monkeypatch):
    """#268: the refusal said `colony helpers <n> --open`, a different command from the open the lead ran."""
    busy_mac(monkeypatch, [])
    with pytest.raises(capacity.cli.ColonyError, match=r"queue it with `colony open bench-copy --person ana --account a "
                                                       r"--card 12 --queue`, which opens it when a slot frees"):
        capacity.refuse_past_room(CONFIG, args(name="bench-copy", card=12), "bench-copy")


def test_the_pick_spreads_sessions_by_each_computers_share_of_free_slots(monkeypatch):
    """Serdar wants the work about even across the computers: a session goes to the computer with the larger share
    of its cap free, not the most free slots, so a small computer and a big one fill in step."""
    here = [(2, 4, 0.5)]  # 2 of 4 free, half, at 0.5 load per core
    monkeypatch.setattr(hosting, "local_room", lambda config: here[0])
    assert hosting.choose(CONFIG, args(), "a", [host("big", 3, max_helpers=8)]) is None  # 3 of 8 is less than half
    assert hosting.choose(CONFIG, args(), "a", [host("big", 6, max_helpers=8)]).computer == "big"
    assert hosting.choose(CONFIG, args(), "a", [host("big", 4, load=1.0, max_helpers=8)]).computer == "big"  # a tie:
    assert hosting.choose(CONFIG, args(), "a", [host("big", 4, load=8.0, max_helpers=8)]) is None  # lower load wins
    here[0] = (0, 4, 0.1)  # this computer at its cap or past its load limit: any host with a slot takes it
    assert hosting.choose(CONFIG, args(), "a", [host("big", 1, load=7.0, max_helpers=8)]).computer == "big"
    assert hosting.choose(CONFIG, args(), "a", [host("big", 0, max_helpers=8)]) is None  # with none, it waits here
    here[0] = (2, 4, 0.5)
    old = presence.Status("host-old", "host", computer="old", host={"open_now": 3, "helpers": ["builder-9"],
                                                                     "accounts": [{"name": "a"}]})
    assert hosting.choose(CONFIG, args(), "a", [old]).computer == "old"  # no max_helpers: 3 free of 3 + 1 running


def test_3637_prefer_hosts_ranks_first_and_a_busy_host_takes_nothing(monkeypatch):
    """Card #3637: Serdar rarely uses Zerzar, so `[pool] prefer_hosts = ["Zerzar"]` sends a session there while it
    has a free slot under busy_load, though this computer has a larger share free, and to this computer only when
    Zerzar is full, busy or down. A host at or past busy_load a core takes nothing, preferred or not."""
    preferring = {**CONFIG, "pool": {"prefer_hosts": ["Zerzar"]}}
    monkeypatch.setattr(hosting, "local_room", lambda config: (3, 3, 0.5))  # this computer: 3 of its 3 free
    zerzar, other = host("Zerzar", 14, load=6.7, cores=32, max_helpers=20), host("box", 8, max_helpers=8)
    assert hosting.choose(CONFIG, args(), "a", [zerzar]) is None  # by share alone, this computer
    assert hosting.choose(preferring, args(), "a", [zerzar]).computer == "Zerzar"
    assert hosting.choose(preferring, args(), "a", [other, zerzar]).computer == "Zerzar"  # over a freer host too
    assert hosting.choose(preferring, args(), "a", [host("Zerzar", 0, cores=32, max_helpers=20)]) is None  # full
    assert hosting.choose(preferring, args(), "a", [host("Zerzar", 14, load=32.0, cores=32, max_helpers=20)]) is None
    assert hosting.choose(preferring, args(), "a", []) is None  # down
    monkeypatch.setattr(hosting, "local_room", lambda config: (0, 3, 0.5))  # this computer full: a busy host still not
    assert hosting.choose(CONFIG, args(), "a", [host("box", 2, load=9.0, cores=8)]) is None
    with pytest.raises(hosting.NoRoom, match="this computer has no slot"):  # a wave's session never opens here past it
        hosting.choose(CONFIG, args(here_left=0), "a", [host("box", 2, load=9.0, cores=8)])


def test_3637_a_host_opens_no_helper_past_its_own_cap_whoever_asked(monkeypatch):
    """Card #3637: Macs-Laptop showed helpers 6 of 3. A host now refuses an open request past its own helper cap."""
    from colony import capacity

    monkeypatch.setattr(presence, "accounts_here", lambda config, person: [("a", "/a")])
    monkeypatch.setattr(hosting.cli, "signed_in", lambda folder: True)
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [{"name": f"builder-{n}"} for n in range(3)])
    monkeypatch.setattr(capacity, "local_helpers", lambda config, here: [agent["name"] for agent in here])
    monkeypatch.setattr(capacity, "limits", lambda config, running=0: {"running": running, "helpers": 3})
    monkeypatch.setattr(hosting.cli, "launch", lambda *a, **k: pytest.fail("opened past the host's cap"))
    data = {"name": "builder-7", "role": "builder", "lead": "ana-main-lead", "account": "a"}
    assert hosting.open_here(CONFIG, data, "ana") == f"not opened builder-7 on {HERE}: it runs its most helpers, 3 of 3"


def test_a_host_counts_the_sessions_sent_it_only_until_its_next_status_shows_them(monkeypatch):
    """A queued wave runs for up to an hour in one process: a session it sent a host counts against that host's room
    only until the host's next status, which counts it itself, so it never counts twice."""
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    before = presence.Status("host-win", "host", computer="win", at=900.0,
                             host={"open_now": 3, "max_helpers": 4, "accounts": [{"name": "a"}]})
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), before, "builder-3", "builder", "t", "p")
    assert hosting.room(before)[0] == 2  # that status predates the request
    after = presence.Status("host-win", "host", computer="win", at=1030.0,
                            host={"open_now": 2, "max_helpers": 4, "accounts": [{"name": "a"}]})
    assert hosting.room(after)[0] == 2  # the host's own count already holds builder-3


def test_colony_open_with_no_on_goes_to_the_computer_with_the_most_room(monkeypatch):
    """`colony open <name>` with no --on, through open_builder's own path: refuse_past_room, then the launch's pick,
    from the Mac past its caps in run 6, to Zerzar at once rather than the Mac's load queue."""
    from colony import boot, cards, cli

    busy_mac(monkeypatch, [zerzar()])
    monkeypatch.setattr(cards, "reserved_now", lambda config, lead, alive=None: set())
    monkeypatch.setattr(cli, "holder", lambda config, name, lead: None)
    monkeypatch.setattr(capacity, "choose_helper_account", lambda config, given: setattr(given, "account", "a"))
    monkeypatch.setattr(capacity, "wait_for_room", lambda *given: pytest.fail("a host with room takes it at once"))
    monkeypatch.setattr(boot, "helper_brief", lambda config, lead="": "")
    monkeypatch.setattr(hosting, "await_reply", lambda config, data: 0)
    monkeypatch.setattr(cli, "launch", lambda config, given, name, role, prompt: hosting.request_open(
        config, given, hosting.choose(config, given, given.account), name, role, name, prompt))
    opening = argparse.Namespace(name="wbench-14", dry_run=False, account=None, person="ana", here=False)
    assert cli.open_builder(CONFIG, opening) == 0
    assert opening.hosts and len(hosting.planned["Zerzar"]) == 1  # its open request went to Zerzar


def test_with_no_host_everything_opens_here_as_today():
    alive = [presence.Status("ana-main-lead", "lead", computer=HERE), presence.Status("builder-1", "helper")]
    assert hosting.choose(CONFIG, args(), "a", alive) is None


def test_an_open_request_names_the_session_lead_role_card_and_account(setting):
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead", card="12"), host("win", 3), "builder-3", "builder",
                         "demo-builder-3", "prompt")
    kind, data = hosting.parse(setting[0])
    assert kind == "open" and (data["to"], data["name"], data["lead"], data["role"], data["card"], data["account"]) \
        == ("win", "builder-3", "ana-main-lead", "builder", "12", "a")
    assert list(hosting.planned) == ["win"] and len(hosting.planned["win"]) == 1  # the next pick counts it


def comment(login, kind, **data):
    return {"user": {"login": login}, "body": hosting.body(kind, {"id": data.pop("id", "r1"), **data})}


def stale_status(name, at=0.0):
    """A lead's status comment last edited at `at`, long before the tests' requests."""
    return {"id": 60, "user": {"login": "ana-gh"}, "author_association": "OWNER",
            "body": presence.body(presence.Status(name, "lead", person="ana", computer="other-pc", at=at))}


def test_the_host_ignores_another_logins_request_and_a_dead_leads(monkeypatch, setting):
    opened = []
    monkeypatch.setattr(hosting, "open_here", lambda config, data, person: opened.append(data["name"]) or "opened")
    request = dict(to=HERE, name="builder-3", role="builder", lead="ana-main-lead", account="a", at=1000.0)
    lead = presence.Status("ana-main-lead", "lead")
    comments = [comment("mallory", "open", id="x1", **request), stale_status("ana-gone-lead"),
                comment("ana-gh", "open", id="x2", **{**request, "lead": "ana-gone-lead"}),
                comment("ana-gh", "open", id="x3", **{**request, "to": "other-pc"})]
    # the gone lead's request is answered, never dropped in silence (#4163)
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1010.0) == \
        [f"not opened builder-3 on {HERE}: its lead ana-gone-lead shows no live status here"] and opened == []
    comments.append({"user": {"login": "ana-gh"}, "body": setting[-1]})
    comments.append(comment("ana-gh", "open", id="x4", **request))
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1010.0) == ["opened"] and opened == ["builder-3"]
    assert hosting.parse(setting[-1]) == ("reply", {"id": "x4", "text": "opened"})
    comments.append({"user": {"login": "ana-gh"}, "body": setting[-1]})  # answered once only
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1010.0) == []


# Hosts the whole team shares: [pool] shared_hosts. On 2026-12-17 Serdar's cofounder Burak wanted to use Zerzar, Serdar's
# host, for his own leads' helpers, on accounts the two share; Zerzar's host took only Serdar's own login's requests.

def team(shared=True):
    """Ana's and Ben's team: one account each, with Ana's host on her computer."""
    return {**CONFIG, "accounts": {"a": {"person": "ana"}, "b": {"person": "ben"}},
            "people": {"logins": ["ana-gh", "ben-gh"], "ana": {"login": "ana-gh"}, "ben": {"login": "ben-gh"}},
            "pool": {"shared_hosts": shared}}


def test_a_shared_host_opens_a_teammates_helper_as_that_person(monkeypatch, setting):
    opened = []
    monkeypatch.setattr(hosting, "open_here",
                        lambda config, data, person: opened.append((data["name"], person)) or "opened")
    request = dict(to=HERE, role="builder", lead="ben-main-lead", account="b", person="ben", at=1000.0)
    lead = presence.Status("ben-main-lead", "lead")
    comments = [comment("ben-gh", "open", id="x1", name="builder-3", **request),
                comment("mallory", "open", id="x2", name="builder-4", **request),
                comment("ben-gh", "open", id="x3", name="builder-5", **{**request, "person": "mallory"})]
    assert hosting.serve(team(shared=False), "ana", comments, [lead], now=1010.0) == [] and opened == []
    assert hosting.serve(team(), "ana", comments, [lead], now=1010.0) == ["opened", "opened"]
    # Ben's helper opens as Ben; an outsider's request opens nothing; a person no one on the team is opens as Ana
    assert opened == [("builder-3", "ben"), ("builder-5", "ana")]
    assert [hosting.parse(text)[1]["id"] for text in setting] == ["x1", "x3"]


def test_a_teammates_lead_reads_the_reply_a_shared_host_wrote_on_its_own_login(monkeypatch):
    monkeypatch.setattr(hosting.cli, "gh_login", lambda: "ben-gh")  # Ben's computer
    replies = [comment("ana-gh", "reply", id="x1", text="opened builder-3 on Zerzar, account b"),
               comment("mallory", "reply", id="x2", text="opened builder-4 on Zerzar, account b")]
    assert hosting.reply_to(replies, "x1", hosting.own_logins(team(shared=False), "ben")) is None
    assert hosting.reply_to(replies, "x1", hosting.own_logins(team(), "ben")) == "opened builder-3 on Zerzar, account b"
    assert hosting.reply_to(replies, "x2", hosting.own_logins(team(), "ben")) is None  # never an outsider's


def test_a_shared_host_offers_every_team_account_signed_in_here(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    config = team()
    config["accounts"] = {"a": {"person": "ana", "config_dir": str(tmp_path / "a")},
                          "b": {"person": "ben", "config_dir": str(tmp_path / "b")},
                          "gone": {"person": "ben", "config_dir": str(tmp_path / "gone")}}  # not on this computer
    assert [name for name, _ in hosting.host_accounts({**config, "pool": {}}, "ana")] == ["a"]
    assert [name for name, _ in hosting.host_accounts(config, "ana")] == ["a", "b"]


def test_shared_hosts_is_true_or_false():
    assert capacity.policy(team()).shared_hosts and not capacity.policy(CONFIG).shared_hosts
    with pytest.raises(hosting.cli.ColonyError, match="shared_hosts is true or false"):
        capacity.policy({**CONFIG, "pool": {"shared_hosts": "yes"}})


def test_an_untaken_request_falls_back_to_the_wave_queue(monkeypatch, setting):
    spawned = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), host("win", 3), "builder-3", "builder", "t", "p")
    assert hosting.check_pending(CONFIG, comments=[], now=1060.0) == []  # still within the host's minutes
    assert hosting.check_pending(CONFIG, comments=[], now=1000.0 + hosting.PATIENCE + 1) == []  # it may still reply
    lines = hosting.check_pending(CONFIG, comments=[], now=1000.0 + hosting.REPLY_WAIT + 1)
    assert lines == [f"win did not reply on builder-3 within {hosting.REPLY_WAIT // 60} minutes, so one helper "
                     "waits in this computer's wave queue instead"]
    assert spawned and spawned[0][3:6] == ["open-later", "1", "--lead"] and "ana-main-lead" in spawned[0]
    assert "--here-only" in spawned[0]  # the fallback opens here alone: a queued wave would ask a host again
    assert hosting.check_pending(CONFIG, comments=[], now=5000.0) == []  # heard once


def test_a_reply_after_the_hosts_minutes_opens_no_second_helper(monkeypatch, setting):
    spawned = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), host("win", 3), "builder-3", "builder", "t", "p")
    rid = hosting.parse(setting[0])[1]["id"]
    # the host took it just inside PATIENCE, then waited for the helper to register before it replied
    late = 1000.0 + hosting.PATIENCE - hosting.SERVE_EVERY + hosting.REGISTER_WAIT
    assert late > 1000.0 + hosting.PATIENCE
    assert hosting.check_pending(CONFIG, comments=[], now=late - 1) == []
    reply = comment("ana-gh", "reply", id=rid, text="opened builder-3 on win, account a")
    assert hosting.check_pending(CONFIG, comments=[reply], now=late) == ["opened builder-3 on win, account a"]
    assert spawned == []  # the wave queue never opens it a second time
    assert hosting.check_pending(CONFIG, comments=[], now=late + hosting.REPLY_WAIT) == []


def moved_from(old, new, issues, monkeypatch):
    """A computer that just followed the coordination issue from #old to #new, whose issues hold `issues`."""
    monkeypatch.setattr(presence, "read_comments", READ_COMMENTS)
    monkeypatch.setattr(presence, "issue_comments", lambda repo, number: list(issues.get(number, [])))
    wait.remember_issue(wait.state_path("demo", "lead-coordination"), "ana/demo", old)
    wait.write_json(wait.state_path("demo", "lead-coordination-checked"), 9e9)
    wait.coordination_issue("ana/demo", "demo", moved=new)


def test_right_after_the_coordination_issue_moves_a_reply_and_a_status_on_the_old_one_still_count(monkeypatch,
                                                                                                    setting):
    spawned = []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), host("win", 3), "builder-3", "builder", "t", "p")
    rid = hosting.parse(setting[0])[1]["id"]
    # The host read the request on #5 before the move and replied there; its status is still on #5 too.
    status = presence.Status("host-win", "host", person="ana", computer="win", at=1000.0, host={"open_now": 2})
    old = [comment("ana-gh", "reply", id=rid, text="opened builder-3 on win, account a"),
           {"id": 70, "user": {"login": "ana-gh"}, "author_association": "OWNER", "body": presence.body(status)}]
    moved_from(5, 31, {5: old, 31: []}, monkeypatch)
    assert hosting.check_pending(CONFIG, now=1000.0 + hosting.REPLY_WAIT + 1) == ["opened builder-3 on win, account a"]
    assert spawned == []  # its helper opens once
    assert [s.name for s in presence.read(CONFIG)] == ["host-win"]


def test_after_the_coordination_issue_rolls_over_a_leads_request_before_its_status_is_still_opened(monkeypatch,
                                                                                                   setting):
    """#4163: the issue moved from #5 to #31, and the lead's open request reached #31 before its status did. The host
    counts the fresh request's lead as live, so it opens the helper rather than drop the request in silence."""
    opened = []
    monkeypatch.setattr(hosting, "open_here", lambda config, data, person: opened.append(data["name"]) or
                        f"opened {data['name']} on {HERE}, account a")
    request = comment("ana-gh", "open", id="r9", to=HERE, name="builder-81", role="builder",
                      lead="ana-create-lead", account="a", at=1000.0)
    moved_from(5, 31, {5: [], 31: [request]}, monkeypatch)
    host_status = presence.Status("host-mac", "host", person="ana", computer=HERE, at=1000.0)
    assert hosting.serve(CONFIG, "ana", alive=[host_status], now=1010.0) == \
        [f"opened builder-81 on {HERE}, account a"] and opened == ["builder-81"]


def test_a_dead_leads_request_gets_a_reply_that_reaches_the_asking_leads_line_and_card(monkeypatch, setting):
    """#4163: a host that skips a request because its lead's status is stale replies, and the lead's wait shows that
    reply as its line, with the not-opened line on the card, where before nothing came until the fallback."""
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, card, line)))
    monkeypatch.setattr(hosting, "open_here", lambda *given: pytest.fail("a stale lead's request opens nothing"))
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    monkeypatch.setattr(presence, "computer", lambda: "win")
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead", card="12"), host("win", 3), "builder-3", "builder",
                         "t", "p")
    request = {"user": {"login": "ana-gh"}, "body": setting[0]}
    text = "not opened builder-3 on win: its lead ana-main-lead shows no live status here"
    assert hosting.serve(CONFIG, "ana", [stale_status("ana-main-lead"), request], alive=[], now=1010.0) == [text]
    reply = {"user": {"login": "ana-gh"}, "body": setting[-1]}
    assert hosting.check_pending(CONFIG, comments=[reply], now=1020.0) == [text]
    assert sent and sent[0][:2] == ("ana-main-lead", 12) and text in sent[0][2]
    assert hosting.serve(CONFIG, "ana", [stale_status("ana-main-lead"), request, reply], alive=[], now=1020.0) == []


def test_a_dead_leads_check_request_gets_a_cant_run_reply_its_batch_reads(setting):
    """#4163: a check request from a lead whose status is stale is answered "can't run here", which the batch's wait
    takes as the host's final word, so it asks the next host at once."""
    request = comment("ana-gh", "check", id="c1", to=HERE, lead="ana-main-lead", round=1, batch="b", commit="abc",
                      at=1000.0)
    assert hosting.serve(CONFIG, "ana", [stale_status("ana-main-lead"), request], alive=[], now=1010.0) == \
        ["can't run here: its lead ana-main-lead shows no live status here"]
    from colony import remote_checks

    reply = {"user": {"login": "ana-gh"}, "body": setting[-1]}
    found = remote_checks.await_reply(CONFIG, {"id": "c1"}, lambda: [reply], "ana", 60, lambda s: None, lambda: 1010.0)
    assert found["cant"] == "its lead ana-main-lead shows no live status here"


def test_a_status_goes_on_the_moved_coordination_issue_at_once(monkeypatch, setting):
    moved_from(5, 31, {5: [], 31: []}, monkeypatch)
    calls = []
    monkeypatch.setattr(wait, "gh", lambda *given: calls.append(given) or json.dumps({"id": 99}))
    state = {"status_id": 70, "status_at": 1000.0, "status_issue": 5}  # edited a minute ago, on the old issue
    status = presence.Status("host-win", "host", person="ana", computer="win", at=1060.0)
    assert presence.keep(CONFIG, status, state, now=1060.0)
    assert calls[-1][1] == "repos/ana/demo/issues/31/comments" and state["status_issue"] == 31
    assert not presence.keep(CONFIG, status, state, now=1090.0)  # then every STATUS_EVERY as before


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


def test_stop_force_on_another_host_carries_force_to_that_hosts_stop(monkeypatch, setting):
    """Regression (#446): `colony stop <name> --on Zerzar --force` reached Zerzar without force, so its host replied
    "not stopped, its folder holds uncommitted work". The request now carries force, and the host honors it."""
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-3"], force=True, on="box")) == 0
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-4"], force=False, on="box")) == 0
    sent = [hosting.parse(text)[1] for text in setting]
    assert [data.get("force") for data in sent] == [True, None] and "with --force" in setting[0]
    forced = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False: forced.append(force) or
                        ((names, []) if force else ([], names)))
    monkeypatch.setattr(stop, "tell_stopped", lambda config, stopped, kept: None)
    requests = [comment("ana-gh", "stop", id="s1", to=HERE, name="builder-3", at=1000.0, force=True),
                comment("ana-gh", "stop", id="s2", to=HERE, name="builder-4", at=1000.0)]
    assert hosting.serve(CONFIG, "ana", requests, [], now=1001.0) == [
        f"stopped builder-3 on {HERE}", f"not stopped builder-4 on {HERE}: its folder holds uncommitted work"]
    assert forced == [True, False]


def test_two_live_helpers_with_one_name_are_found_from_statuses_hosts_and_this_computers_waits(monkeypatch, setting):
    """A status comment holds one session per name, so two live builder-2s show as one status and the other's host
    status or wait. Each of those counts; one computer's own status and host listing are one helper."""
    mine = presence.Status("builder-2", "helper", computer=HERE, at=hosting.time.time())
    assert presence.clashes([zerzar(), mine]) == {"builder-2": [HERE, "Zerzar"]}
    assert presence.clashes([zerzar(), presence.Status("builder-2", "helper", computer="Zerzar")]) == {}
    assert presence.clashes([zerzar()]) == {}
    wait.write_json(wait.state_path("demo", "builder-2"), {"polled_at": hosting.time.time()})  # its wait, here
    wait.write_json(wait.state_path("demo", "builder-5"), {"polled_at": hosting.time.time() - 3600})  # long stopped
    assert presence.clashes_now(CONFIG, [zerzar()]) == {"builder-2": [HERE, "Zerzar"]}


def test_lines_and_stops_for_a_name_two_live_helpers_share_refuse_to_guess_and_ask_for_the_computer(monkeypatch,
                                                                                                   setting):
    alive = [zerzar(), presence.Status("builder-2", "helper", lead="ana-main-lead", computer=HERE,
                                       at=hosting.time.time())]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False: (closed.extend(names) or names, []))
    monkeypatch.setattr(stop, "tell_stopped", lambda config, stopped, kept: None)
    with pytest.raises(hosting.cli.ColonyError, match=r"two live helpers are named builder-2, on this-mac and Zerzar, "
                                                      r"so colony won't guess .*`colony stop builder-2 --on <computer>`"):
        stop.stop(CONFIG, argparse.Namespace(names=["builder-2"], force=False))
    with pytest.raises(hosting.cli.ColonyError, match="--on box is neither"):
        stop.stop(CONFIG, argparse.Namespace(names=["builder-2"], force=False, on="box"))
    assert setting == [] and closed == []
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-2"], force=False, on="Zerzar")) == 0
    assert hosting.parse(setting[0])[1]["to"] == "Zerzar" and closed == []
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-2"], force=False, on=HERE)) == 0
    assert closed == ["builder-2"] and len(setting) == 1  # this computer's own stop, no request to itself
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-5"], force=False)) == 0  # one live builder-5: as before

    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append(line) or 41)
    monkeypatch.setattr(messages, "check_lines", lambda config, args, me, sender, to, said, **named: said)
    monkeypatch.setenv(hosting.cli.SESSION_ENV, "lead")
    # A post reads no status: it goes by what this computer's waits, `colony who` and the stops above found last.
    assert presence.known_clashes(CONFIG) == {"builder-2": [HERE, "Zerzar"]}
    line = dict(person=None, card=41, to="builder-2", sentence="answer: keep the Mac one", urgent=False)
    with pytest.raises(hosting.cli.ColonyError, match=r'`colony post 41 builder-2 "…" --on <computer>`, one of '
                                                      r"this-mac, Zerzar"):
        wait.post(CONFIG, argparse.Namespace(**line))
    assert sent == []
    assert wait.post(CONFIG, argparse.Namespace(**line, on="Zerzar")) == 0
    assert wait.note_of(sent[0])["on"] == "Zerzar"

    def page(body):
        return [{"id": 9, "issue_url": "https://api.github.com/repos/ana/demo/issues/41", "body": body,
                 "updated_at": "2026-12-02T10:00:00Z", "user": {"login": "ana-gh"}}]
    monkeypatch.setattr(wait, "SHARED_POLL", False)
    for on, takes in (("Zerzar", False), (HERE, True)):
        monkeypatch.setattr(wait, "gh_get", lambda path, etag, on=on: (200, None, page(messages.body(
            CONFIG, argparse.Namespace(), "for builder-2: answer: keep the Mac one (from lead)", "lead", False, on=on))))
        state = {"since": "2026-12-02T09:00:00Z", "pending": []}
        wait.poll("ana/demo", state, wait.Session("builder-2", frozenset({"builder-2"})))
        assert bool(state["pending"]) is takes  # only the helper on the computer --on names takes the line


def test_the_wait_and_who_flag_two_live_helpers_with_one_name(monkeypatch, setting):
    alive = [zerzar(), presence.Status("builder-2", "helper", computer=HERE, at=hosting.time.time())]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    lead, mine, other = (presence.clash_check(CONFIG, name) for name in ("ana-main-lead", "builder-2", "builder-5"))
    states = [{}, {}, {}]
    assert [check(state) for check, state in zip((lead, mine, other), states)] == [[], [], []]  # the first poll
    for state in states:
        state["clashes"]["at"] -= presence.CLASH_EVERY
    flagged = [check(state) for check, state in zip((lead, mine, other), states)]
    assert flagged[0] == flagged[1] == ["urgent: two live helpers are named builder-2, on this-mac and Zerzar: lines and "
                                        "stops for builder-2 need --on <computer> now; keep one and stop the other "
                                        "with `colony stop builder-2 --on <computer>`"]
    assert flagged[2] == []  # a helper hears of its own name alone
    states[0]["clashes"]["at"] -= presence.CLASH_EVERY
    assert lead(states[0]) == []  # once, until the computers sharing it change


def test_the_windows_open_line_uses_wt_and_falls_back_to_a_console_window(monkeypatch):
    monkeypatch.setattr(portable.shutil, "which", lambda name, *_, **__: "C:/wt.exe" if name == "wt" else None)
    line, flags = portable.window_line(["claude", "--permission-mode", "x"], "demo-builder-3", "C:/repo")
    assert line[:6] == ["C:/wt.exe", "-w", "colony-host", "new-tab", "--title", "demo-builder-3"] and flags == 0
    assert "0" not in line  # never the most recent window, which may be the person's own
    assert line[-2:] == ["--permission-mode", "x"]
    line, _ = portable.window_line(["claude", "one; two"], "t", "C:/repo")
    assert line[-1] == "one\\; two"  # wt reads a bare ; as its next command
    monkeypatch.setattr(portable.shutil, "which", lambda name, *_, **__: None)
    line, flags = portable.window_line(["claude", "-p"], "t", "C:/repo")
    assert line == ["claude", "-p"] and flags == portable.CREATE_NEW_CONSOLE
    assert not any("cmux" in part for part in line)


def test_a_windows_process_with_no_console_starts_its_programs_with_no_window(monkeypatch):
    seen = []
    monkeypatch.setattr(portable.subprocess.Popen, "__init__", lambda self, *args, creationflags=0, **kw:
                        seen.append(creationflags))
    monkeypatch.setattr(portable, "has_console", lambda: False)
    monkeypatch.setattr(portable, "WINDOWS", False)
    assert not portable.hide_child_windows()  # macOS and Linux start programs as they always did
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "has_console", lambda: True)
    assert not portable.hide_child_windows()  # a terminal's programs share its console, and its window
    monkeypatch.setattr(portable, "has_console", lambda: False)  # pythonw.exe, as the host's logon task runs
    assert portable.hide_child_windows() and portable.hide_child_windows()  # it wraps Popen once, however often called
    group = 0x00000200  # CREATE_NEW_PROCESS_GROUP, as start_group asks
    for flags in (0, group, portable.CREATE_NEW_CONSOLE, portable.DETACHED_PROCESS):
        portable.subprocess.Popen(["gh"], creationflags=flags)
    portable.subprocess.Popen(["git", "status"])
    no_window = portable.CREATE_NO_WINDOW
    assert seen == [no_window, group | no_window, portable.CREATE_NEW_CONSOLE, portable.DETACHED_PROCESS, no_window]


def test_windows_paths_tried_on_macos_or_linux_keep_their_console(monkeypatch):
    import ctypes

    monkeypatch.setattr(portable, "WINDOWS", True)  # as tests that take Windows' paths on Linux set it
    monkeypatch.delattr(ctypes, "windll", raising=False)  # Python on macOS and Linux has no Windows calls
    assert portable.has_console() and not portable.hide_child_windows()


def test_open_on_names_a_live_host_or_this_computer():
    alive = [host("win", 0), host("box", 3)]
    assert hosting.choose(CONFIG, args(on="win"), "a", alive).computer == "win"
    assert hosting.choose(CONFIG, args(on=HERE), "a", alive) is None
    with pytest.raises(hosting.cli.ColonyError, match="no live host named gone-pc"):
        hosting.choose(CONFIG, args(on="gone-pc"), "a", alive)


def test_stop_reaches_a_host_opened_session_that_never_posted_a_status(monkeypatch, setting):
    """On 2026-12-02 `colony stop builder-11` on the Mac answered "no session named builder-11 runs on this
    computer": Zerzar's host had opened it, but it never posted a status. The host's "opened" reply names the
    computer, so the stop request goes there; a "not opened" reply, or another login's, sends none."""
    alive = [host("win", 2)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    request = dict(to="win", name="builder-11", role="builder", lead="ana-main-lead", account="a", at=1000.0)
    comments = [comment("ana-gh", "open", id="o1", **request),
                comment("ana-gh", "reply", id="o1", text="opened builder-11 on win, account a"),
                comment("ana-gh", "open", id="o2", **{**request, "name": "builder-12"}),
                comment("ana-gh", "reply", id="o2", text="not opened builder-12 on win: no session started"),
                comment("mallory", "open", id="o3", **{**request, "name": "builder-13"}),
                comment("mallory", "reply", id="o3", text="opened builder-13 on win, account a")]
    monkeypatch.setattr(presence, "read_comments", lambda config: comments)
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-11"], force=False, person="ana")) == 0
    assert [hosting.parse(text)[1]["to"] for text in setting] == ["win"]
    assert hosting.remote(CONFIG, ["builder-12", "builder-13"], alive, comments, "ana") == {}


def helper(name, computer, at, comment=None):
    return presence.Status(name, "helper", person="ana", computer=computer, at=at, comment=comment)


def test_stop_goes_by_the_newest_record_so_an_older_failed_host_open_never_wins(monkeypatch, setting):
    """Regression: on 2026-12-02 the bench lead's `colony stop wbench-12` asked Zerzar, though the helper ran on the
    lead's own Mac: it had opened there after Zerzar's host replied "opened" and it never registered. The helper's
    live status on this computer is newer than that open, so the stop runs here and asks no host."""
    alive = [host("win", 2), helper("wbench-12", HERE, at=2000.0)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    request = dict(to="win", name="wbench-12", role="builder", lead="ana-bench-lead", account="a", at=1000.0)
    comments = [comment("ana-gh", "open", id="o1", **request),
                comment("ana-gh", "reply", id="o1", text="opened wbench-12 on win, account a")]
    monkeypatch.setattr(presence, "read_comments", lambda config: comments)
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False: closed.append(names) or (names, []))
    monkeypatch.setattr(stop, "tell_stopped", lambda config, stopped, kept: None)
    monkeypatch.setattr(__import__("colony.batch").batch, "clear_stale_running", lambda config: [])
    assert stop.stop(CONFIG, argparse.Namespace(names=["wbench-12"], force=False, person="ana")) == 0
    assert closed == [["wbench-12"]] and setting == []  # stopped here; no stop request to win
    newer = [*comments, comment("ana-gh", "open", id="o2", **{**request, "to": "box", "at": 3000.0}),
             comment("ana-gh", "reply", id="o2", text="opened wbench-12 on box, account a")]
    assert hosting.remote(CONFIG, ["wbench-12"], [*alive, host("box", 1)], newer, "ana") == {"wbench-12": "box"}


def test_a_stop_asks_the_host_of_the_helper_named_with_the_prefix_and_else_of_the_title_s_helper():
    # Puffin-Calendar/puffin-calendar#4159: a helper's own name may start with the project's, as demo-builder-8 does.
    alive = [host("mac", 1), host("box", 1), helper("demo-builder-8", "mac", at=1000.0),
             helper("builder-8", "box", at=1000.0), helper("builder-3", "box", at=1000.0)]
    assert hosting.remote(CONFIG, ["demo-builder-8"], alive, [], "ana") == {"demo-builder-8": "mac"}
    assert hosting.remote(CONFIG, ["builder-8"], alive, [], "ana") == {"builder-8": "box"}
    assert hosting.remote(CONFIG, ["demo-builder-3"], alive, [], "ana") == {"builder-3": "box"}  # a window title


def test_stop_asks_the_host_a_quiet_helpers_last_status_names(monkeypatch, setting):
    """Regression: on 2026-12-02 `colony stop builder-24` on the Mac answered "no session named builder-24 runs on this
    computer" for a helper on Zerzar, whose host was live: the helper's status had gone quiet, and a host never opened
    it, so the stop found no live record and never asked Zerzar. Its last status names the host, so the stop asks it."""
    gone = [helper("builder-24", "win", at=500.0)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: ([host("win", 2)], gone, ""))
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-24"], force=False, person="ana")) == 0
    assert [(hosting.parse(text)[0], hosting.parse(text)[1]["to"]) for text in setting] == [("stop", "win")]


def test_stop_that_finds_a_helper_nowhere_names_the_records_and_clears_a_leftover_status(monkeypatch, setting):
    """When no computer runs the helper, the stop says which records it checked, and clears a status that shows this
    computer or went quiet where no host serves, so `colony who` drops it; a live status on a computer without a host
    stays, with where to stop it."""
    gone = [helper("builder-24", HERE, at=500.0, comment=77), helper("builder-25", "old-pc", at=400.0, comment=78)]
    alive = [host("win", 2), helper("builder-26", "pc-2", at=900.0, comment=79)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, gone, ""))
    monkeypatch.setattr(stop.cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(stop.cli, "cmux_workspaces", lambda: [])
    patched = []
    monkeypatch.setattr(stop.wait, "gh", lambda *argv: patched.append(argv) or "{}")
    names = ["builder-24", "builder-25", "builder-26"]
    with pytest.raises(hosting.cli.ColonyError) as raised:
        stop.stop(CONFIG, argparse.Namespace(names=names, force=False, person="ana"))
    text = str(raised.value)
    assert "no session named builder-24, builder-25, builder-26 runs on this computer" in text
    assert f"builder-24: checked this computer's sessions on every account and its cmux workspaces; its status: "            f"{HERE}, gone" in text and "a host's opened reply: none; live hosts: win" in text
    assert "Cleared its leftover status on old-pc" in text and "run `colony stop builder-26` there" in text
    assert [argv[3] for argv in patched] == ["repos/ana/demo/issues/comments/77", "repos/ana/demo/issues/comments/78"]
    assert all(presence.parse(argv[-1].removeprefix("body=")) is None for argv in patched)  # no reader counts them
    assert setting == []  # no host was asked: none has them
    assert "Cleared its leftover status on this-mac" in hosting.stop_here(CONFIG, {"name": "builder-24"}, "ana")


def test_stop_cancels_an_open_request_the_host_has_not_served(monkeypatch, setting):
    """Regression: on 2026-12-02 a `colony stop` sent while a host's open request was still pending stopped nothing,
    so the host opened the helper anyway, and two copies ran. Now the stop answers the request: the host skips it, and
    the lead's fallback never opens it here."""
    spawned, opened = [], []
    monkeypatch.setattr(capacity, "spawn", lambda argv, log: spawned.append(argv))
    monkeypatch.setattr(hosting, "open_here", lambda config, data, person: opened.append(data["name"]) or "opened")
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: ([host("win", 2)], [], ""))
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), host("win", 3), "builder-3", "builder", "t", "p")
    comments = [{"user": {"login": "ana-gh"}, "body": setting[0]}]
    monkeypatch.setattr(presence, "read_comments", lambda config: comments)
    monkeypatch.setattr(hosting.time, "time", lambda: 1010.0)
    assert stop.stop(CONFIG, argparse.Namespace(names=["builder-3"], force=False, person="ana")) == 0
    assert len(setting) == 2 and hosting.parse(setting[1])[0] == "reply"  # no stop request: nothing runs yet
    assert hosting.parse(setting[1])[1]["text"].startswith("cancelled builder-3 on win")
    comments.append({"user": {"login": "ana-gh"}, "body": setting[1]})
    lead = presence.Status("ana-main-lead", "lead")
    assert hosting.serve(CONFIG, "ana", comments, [lead], now=1020.0) == [] and opened == []  # the host skips it
    assert hosting.check_pending(CONFIG, comments=[], now=1000.0 + hosting.PATIENCE + 1) == [] and spawned == []


def test_stop_on_another_computer_cancels_only_the_persons_own_pending_request(monkeypatch, setting):
    request = dict(to="win", name="builder-3", role="builder", lead="ana-main-lead", account="a", at=1000.0)
    comments = [comment("mallory", "open", id="m1", **request),
                comment("ana-gh", "open", id="o1", **{**request, "name": "builder-4"}),
                comment("ana-gh", "reply", id="o1", text="opened builder-4 on win, account a"),
                comment("ana-gh", "open", id="o2", **{**request, "name": "builder-5", "at": 1.0}),
                comment("ana-gh", "open", id="o3", **request)]
    names = ["builder-3", "builder-4", "builder-5"]
    assert hosting.cancel_open(CONFIG, names, comments=comments, person="ana", now=1010.0) == {"builder-3": "win"}
    assert [hosting.parse(text)[1]["id"] for text in setting] == ["o3"]  # answered, too old or another login's: kept


class Window:
    """A stand-in for the process portable.new_window starts: `wt`, which ends 0 once its tab opens."""

    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


def test_a_host_opened_window_runs_the_launcher_and_says_opened_only_once_the_session_runs(monkeypatch, tmp_path):
    """At 03:05 on 2026-12-02 Zerzar's host replied "opened builder-10", yet builder-10 never started: the host ran
    `wt new-tab ... claude <prompt>`, and `wt` cut that line at the prompt's first `;`. The window now runs `colony
    host-session <file>`, whose command line holds no prompt, and the host replies "opened" only once that launcher
    says the session runs, else with the launcher's error."""
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: None)
    monkeypatch.setattr(portable, "window_kind", lambda: "Windows Terminal tab")
    lines, outcome = [], {"state": "running"}

    def opens(argv, title, cwd, env):
        lines.append(argv)
        launch = json.loads(open(argv[-1]).read())
        hosting.wait.write_json(hosting.Path(launch["status"]), outcome)
        polled(CONFIG, "builder-10")  # the session's wait registers it (#2695)
        return Window()

    monkeypatch.setattr(portable, "new_window", opens)
    argv = ["claude", "--permission-mode", "x", "Rename this one; when you have none, skip."]
    env = {"COLONY_SESSION": "builder-10"}
    assert hosting.open_window(CONFIG, "demo-builder-10", argv, env, ["ANTHROPIC_API_KEY"], str(tmp_path)) == 0
    assert lines[0][-2:-1] == ["host-session"] and not any(";" in part for part in lines[0])
    assert json.loads(open(lines[0][-1]).read())["argv"] == argv  # the prompt travels in the file, whole
    outcome.update(state="failed", error="claude ended with 1 within 20 s")
    with pytest.raises(hosting.cli.ColonyError, match="claude ended with 1 within 20 s"):
        hosting.open_window(CONFIG, "demo-builder-10", argv, env, [], str(tmp_path))
    monkeypatch.setattr(portable, "new_window", lambda argv, title, cwd, env: Window())  # the launcher never ran
    monkeypatch.setattr(hosting, "OPEN_WAIT", 0)
    with pytest.raises(hosting.cli.ColonyError, match="never ran `colony host-session`"):
        hosting.open_window(CONFIG, "demo-builder-10", argv, env, [], str(tmp_path))
    monkeypatch.setattr(portable, "new_window", lambda argv, title, cwd, env: Window(code=2))
    with pytest.raises(hosting.cli.ColonyError, match="ended with 2 before the session started"):
        hosting.open_window(CONFIG, "demo-builder-10", argv, env, [], str(tmp_path))


def test_the_host_session_starts_claude_with_its_env_and_says_how_the_start_went(monkeypatch, tmp_path):
    started_with = []

    class Session:
        pid = 4321

        def __init__(self, argv, env):
            started_with.append((argv, env))

        def wait(self, timeout=None):
            if timeout is not None and self.runs:
                raise hosting.subprocess.TimeoutExpired("claude", timeout)
            return 0 if self.runs else 1

    monkeypatch.setenv("ANTHROPIC_API_KEY", "set")
    path, status = tmp_path / "launch.json", tmp_path / "launch.status.json"
    path.write_text(json.dumps({"argv": ["claude", "a; b"], "env": {"COLONY_SESSION": "builder-10"},
                                "drop": ["ANTHROPIC_API_KEY"], "status": str(status)}))
    for runs, state in ((True, "ended"), (False, "failed")):  # a session that ran says "ended" once it ends
        Session.runs = runs
        monkeypatch.setattr(hosting.subprocess, "Popen", Session)
        hosting.claim_path(status).unlink(missing_ok=True)  # a fresh launch, as launch_file writes one
        hosting.host_session(CONFIG, argparse.Namespace(file=str(path)))
        assert json.loads(status.read_text())["state"] == state
    argv, env = started_with[0]
    assert argv[1:] == ["a; b"] and env["COLONY_SESSION"] == "builder-10" and "ANTHROPIC_API_KEY" not in env
    assert "within 20 s" in json.loads(status.read_text())["error"]
    assert hosting.host_session(CONFIG, argparse.Namespace(file=str(path))) == 0  # a second window for that launch
    assert len(started_with) == 2  # starts no second session


def test_a_window_slow_to_run_the_launcher_gets_a_second_one_and_a_late_one_starts_nothing(monkeypatch, tmp_path):
    """Regression: on 2026-12-02 Zerzar replied "not opened builder-12 on Zerzar: no session started within 60 s: the
    Windows Terminal tab never ran `colony host-session`" at 23:19:24 UTC, 63 s after it wrote the launch file, with free
    slots, and builder-13 the same at 23:05. Each tab did run the launcher, late on a loaded computer: builder-12's
    session started at 23:19:38 and ran with no host waiting for it, while the lead opened the card elsewhere. The host
    now waits OPEN_WAIT for a window to run the launcher, opens a second one after RETRY_AFTER, starts the session in
    whichever runs it first, and on giving up takes the launch, so a window that runs the launcher later starts
    nothing, and its reply names the command it ran."""
    clock, opened, events = [0.0], [], {}
    monkeypatch.setattr(hosting.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(portable, "window_kind", lambda: "Windows Terminal tab")
    monkeypatch.setattr(portable, "new_window", lambda argv, title, cwd, env: opened.append(argv) or Window())

    def tick(seconds):
        clock[0] += seconds
        if action := events.get(clock[0]):
            action()
    monkeypatch.setattr(hosting, "SLEEP", tick)
    sessions = []
    monkeypatch.setattr(hosting.subprocess, "Popen", lambda argv, env: sessions.append(argv))
    argv, env = ["claude", "go"], {"COLONY_SESSION": "builder-12"}
    status = hosting.launch_file(CONFIG, "demo-builder-12", argv, env, [])[1]

    def launcher_runs():  # what host_session does first in the window that gets there
        assert hosting.claim(status, "launcher 1")
        hosting.wait.write_json(status, {"state": "launched", "pid": 1})
    events.update({75.0: launcher_runs, 95.0: lambda: hosting.wait.write_json(status, {"state": "running", "pid": 2})
                   or polled(CONFIG, "builder-12")})
    assert hosting.open_window(CONFIG, "demo-builder-12", argv, env, [], str(tmp_path)) == 0
    assert len(opened) == 2 and opened[0] == opened[1]  # the second window, opened at RETRY_AFTER, runs the same
    launch = opened[0][-1]
    assert hosting.host_session(CONFIG, argparse.Namespace(file=launch)) == 0 and sessions == []  # the other window

    clock[0], events = 0.0, {}  # no window ever runs the launcher
    opened.clear()
    with pytest.raises(hosting.cli.ColonyError) as raised:
        hosting.open_window(CONFIG, "demo-builder-12", argv, env, [], str(tmp_path))
    assert str(raised.value).startswith("no session started within 90 s: either of two Windows Terminal tabs, the "
                                        "second opened after 45 s, never ran `colony host-session`; the host ran ")
    assert "host-session" in str(raised.value).split("; the host ran ")[1] and len(opened) == 2
    assert hosting.host_session(CONFIG, argparse.Namespace(file=launch)) == 0 and sessions == []  # a late window


def reply(rid, text):
    return {"user": {"login": "ana-gh"}, "body": hosting.body("reply", {"id": rid, "text": text})}


def helper_status(name, computer, at=None):
    """A helper's status comment, as its wait posts it once it registers on `computer`."""
    status = presence.Status(name, "helper", person="ana", computer=computer,
                             at=hosting.time.time() if at is None else at)
    return {"user": {"login": "ana-gh"}, "author_association": "MEMBER", "body": presence.body(status)}


@pytest.fixture
def card_lines(monkeypatch):
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line, card)))
    return sent


def test_open_on_waits_for_the_hosts_reply_and_fails_on_not_opened(monkeypatch, setting, card_lines, capsys):
    """Bench run 2026-12-02-3: `colony open --on Zerzar` returned 0 once the request was posted, the host then
    refused ("not opened ... this folder is not in a git checkout"), and the helper's start line had already gone.
    `open --on` now waits for the reply: 0 only on "opened", else 1 with the host's reason."""
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: None)

    def answered(text):  # with the helper's status from win, as a helper the host opened posts once it registers
        monkeypatch.setattr(presence, "read_comments",
                            lambda config: [reply(hosting.parse(setting[-1])[1]["id"], text),
                                            helper_status("builder-3", "win")])

    on = args(on="win", lead_name="ana-main-lead", card="12")
    answered("opened builder-3 on win, account a")
    assert hosting.request_open(CONFIG, on, host("win", 3), "builder-3", "builder", "t", "p") == 0
    assert "opened builder-3 on win, account a" in capsys.readouterr().out and card_lines == []
    answered("not opened builder-3 on win: run colony inside a clone of your repo: this folder is not in a git "
             "checkout (git: fatal: not a git repository)")
    assert hosting.request_open(CONFIG, on, host("win", 3), "builder-3", "builder", "t", "p") == 1
    assert "win did not open builder-3: not opened builder-3 on win" in capsys.readouterr().err
    assert hosting.wait.read_json(hosting.pending_path(CONFIG), {}) == {}  # settled, so no fallback opens it here
    (to, line, card), = card_lines
    assert (to, card) == ("ana-main-lead", 12)
    assert line.startswith("for ana-main-lead: blocked: builder-3 was not opened on win") \
        and line.endswith("(from builder-3)")


def test_colony_open_returns_only_after_the_hosts_reply(monkeypatch, setting, capsys):
    """Bench run 2026-12-02-4: `colony open bench-fix-2026-12-02-4`, with no --on, returned 0 as soon as its open
    request for Zerzar was posted, so the bench posted the helper's start line 2 s later, before Zerzar's "opened"
    came 27 s after the request. `colony open` now waits for the reply as `--on` does, and says so when none comes."""
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: None)
    seen = []
    monkeypatch.setattr(presence, "read_comments", lambda config: seen.append(1) or [])
    monkeypatch.setattr(hosting, "REPLY_WAIT", 0)
    assert hosting.request_open(CONFIG, args(await_host=True, lead_name="ana-main-lead"), host("win", 3),
                                "builder-3", "builder", "t", "p") == 1
    assert seen and "no reply from win within 0 minutes, so builder-3 is not opened there" in capsys.readouterr().err
    # a wave of `colony helpers --open` still goes on at once, and says plainly the helper is not opened yet
    assert hosting.request_open(CONFIG, args(lead_name="ana-main-lead"), host("win", 3), "builder-4", "builder",
                                "demo-builder-4", "p") == 0
    assert "builder-4 is not opened yet: an open request is posted for win" in capsys.readouterr().out


def test_an_opened_reply_counts_only_once_the_helper_registered_there(monkeypatch, setting, card_lines, capsys):
    """Bench run 2026-12-02-4: Zerzar's 0.7.4 host replied "opened wbench-11 on Zerzar, account engineering" 34 s
    after the request, while the session it started never registered, and the lead took the reply as opened. A host
    before 0.7.7 replies once the session runs, so the requester now waits for the helper's own status from that
    host, and says plainly when it doesn't come."""
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: None)
    monkeypatch.setattr(hosting, "REGISTER_WAIT", 0)
    comments = []
    monkeypatch.setattr(presence, "read_comments", lambda config: comments)

    def host_answers(name, *statuses):  # the host replies "opened" to the request as it is posted
        def post(config, text):
            comments[:] = [reply(hosting.parse(text)[1]["id"], f"opened {name} on win, account a"), *statuses]
        monkeypatch.setattr(hosting, "post", post)

    def open_one(name, **more):
        return hosting.request_open(CONFIG, args(await_host=True, lead_name="ana-main-lead", **more), host("win", 3),
                                    name, "builder", "t", "p")

    host_answers("wbench-11")
    assert open_one("wbench-11", card="12") == 1
    assert "but wbench-11 has not registered there" in capsys.readouterr().err
    (to, line, card), = card_lines
    assert card == 12 and line.startswith("for ana-main-lead: blocked: wbench-11 was not opened on win")
    host_answers("wbench-11", helper_status("wbench-11", "elsewhere"),  # another computer's status doesn't count,
                 helper_status("wbench-11", "win", at=hosting.time.time() - 3600))  # nor one from before the request
    assert open_one("wbench-11") == 1
    host_answers("wbench-12", helper_status("wbench-12", "win"))
    assert open_one("wbench-12") == 0
    assert "opened wbench-12 on win, account a" in capsys.readouterr().out


def test_open_on_with_no_reply_says_so_and_fails_and_keeps_the_fallback(monkeypatch, setting, capsys):
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: None)
    monkeypatch.setattr(hosting, "REPLY_WAIT", 0)
    assert hosting.request_open(CONFIG, args(on="win", lead_name="ana-main-lead"), host("win", 3), "builder-3",
                                "builder", "t", "p") == 1
    assert "no reply from win within 0 minutes, so builder-3 is not opened there" in capsys.readouterr().err
    assert len(hosting.wait.read_json(hosting.pending_path(CONFIG), {})) == 1  # the lead's wait still falls back


def test_a_helper_the_host_did_not_open_keeps_its_cards_start_line(monkeypatch, setting, card_lines):
    """The "not opened" note on the card is signed with the helper's name, so the lead's start resends stop
    (messages.helper_posted), and a later helper that reuses the name never catches the start line up as its own."""
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    hosting.request_open(CONFIG, args(lead_name="ana-main-lead", card="12"), host("win", 3), "builder-3", "builder",
                         "t", "p")
    rid = hosting.parse(setting[0])[1]["id"]
    lines = hosting.check_pending(CONFIG, comments=[reply(rid, "not opened builder-3 on win: claude ended with 1")],
                                  now=1010.0)
    assert lines == ["not opened builder-3 on win: claude ended with 1"]
    (to, line, card), = card_lines
    assert card == 12 and wait.SIGNED.search(line)[1] == "builder-3"
    comments = [{"created_at": "2026-12-02T10:00:00Z", "user": {"login": "ana-gh"}, "body": line}]
    monkeypatch.setattr(wait, "gh", lambda *argv: json.dumps(comments))
    assert messages.helper_posted("ana/demo", "demo", {"card": 12, "to": "builder-3", "first": 0.0},
                                  lambda login: True)


def test_an_opened_or_cancelled_reply_and_a_lead_put_nothing_on_the_card(setting, card_lines):
    data = {"name": "builder-3", "to": "win", "lead": "ana-main-lead", "card": "12", "role": "builder"}
    hosting.not_opened(CONFIG, data, "opened builder-3 on win, account a")
    hosting.not_opened(CONFIG, data, "cancelled builder-3 on win: `colony stop` came before the host opened it")
    hosting.not_opened(CONFIG, {**data, "role": "lead"}, "not opened x on win: no")
    hosting.not_opened(CONFIG, {**data, "card": ""}, "not opened builder-3 on win: no")
    assert card_lines == []
    hosting.not_opened(CONFIG, data, "not opened builder-3 on win: " + "x" * 400)
    assert len(card_lines[0][1]) <= 300 + len(" (from builder-3)")


def test_a_folder_git_cannot_read_says_gits_own_line(tmp_path, monkeypatch):
    """At 09:57 on 2026-12-02 a stray core.worktree in a shared clone's .git/config made a host refuse with "this
    folder is not in a git checkout" alone, which read like a missing checkout. The refusal now carries git's line."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(hosting.cli.ColonyError, match=r"not in a git checkout \(git: fatal: "):
        hosting.cli.repo_root()

def polled(config, name):
    """What a session's `colony wait` leaves when it polls: its state file's polled_at."""
    hosting.wait.write_json(hosting.wait.state_path(config["project"]["name"], name), {"polled_at": hosting.time.time()})


def test_a_windows_host_says_opened_only_once_the_session_registers(monkeypatch):
    """Bench run 2026-12-02-3: at 10:15 Zerzar's Windows host replied "opened bench-fix-2026-12-02-3", yet no session
    of that name ever registered, so `colony post` found none. The host now waits until the session's wait has polled
    here, and otherwise replies why not."""
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: None)
    monkeypatch.setattr(portable, "window_kind", lambda: "Windows Terminal tab")
    env, argv = {"COLONY_SESSION": "builder-11"}, ["claude", "p"]
    outcome, registers = {"state": "running", "pid": 77}, [True]

    def opens(argv, title, cwd, env):
        hosting.wait.write_json(hosting.Path(json.loads(open(argv[-1]).read())["status"]), outcome)
        if registers[0]:
            polled(CONFIG, "builder-11")
        return Window()

    monkeypatch.setattr(portable, "new_window", opens)
    assert hosting.open_window(CONFIG, "demo-builder-11", argv, env, [], ".") == 0
    hosting.wait.state_path("demo", "builder-11").unlink()
    registers[0] = False
    assert hosting.OPEN_WAIT < hosting.REGISTER_WAIT < hosting.PATIENCE - hosting.SERVE_EVERY  # the requester hears first
    monkeypatch.setattr(hosting, "REGISTER_WAIT", 0)
    with pytest.raises(hosting.cli.ColonyError, match=r"runs \(process 77\) but did not register with colony"):
        hosting.open_window(CONFIG, "demo-builder-11", argv, env, [], ".")
    outcome.clear()
    outcome.update(state="ended", code=3)
    with pytest.raises(hosting.cli.ColonyError, match="the session ended with 3 before it registered"):
        hosting.open_window(CONFIG, "demo-builder-11", argv, env, [], ".")


def test_a_wait_that_polled_before_the_open_does_not_count_as_registered(monkeypatch):
    monkeypatch.setattr(hosting.time, "time", lambda: 1000.0)
    polled(CONFIG, "builder-12")  # an earlier session's wait under the same name
    monkeypatch.setattr(hosting.time, "time", lambda: 2000.0)
    registered = hosting.registration(CONFIG, {"COLONY_SESSION": "builder-12"})
    assert not registered()
    polled(CONFIG, "builder-12")
    assert registered()
    assert hosting.registration(CONFIG, {"COLONY_SESSION": "lead"}) is None


def test_the_host_session_says_when_the_session_ended(monkeypatch, tmp_path):
    class Session:
        pid = 5

        def wait(self, timeout=None):
            if timeout is not None:
                raise hosting.subprocess.TimeoutExpired("claude", timeout)
            return 4

    monkeypatch.setattr(hosting.subprocess, "Popen", lambda argv, env: Session())
    path, status = tmp_path / "launch.json", tmp_path / "launch.status.json"
    path.write_text(json.dumps({"argv": ["claude"], "env": {}, "drop": [], "status": str(status)}))
    assert hosting.host_session(CONFIG, argparse.Namespace(file=str(path))) == 4
    assert json.loads(status.read_text()) == {"state": "ended", "code": 4, "pid": 5}


def test_a_host_opens_nothing_on_an_account_it_does_not_have(monkeypatch):
    monkeypatch.setattr(presence, "accounts_here", lambda config, person: [("a", "/a"), ("b", "/b"), ("old", "/o")])
    monkeypatch.setattr(hosting.cli, "signed_in", lambda folder: folder != "/o")
    monkeypatch.setattr(hosting.cli, "launch", lambda *a, **k: pytest.fail("opened on an unknown account"))
    data = {"name": "builder-3", "role": "builder", "lead": "ana-main-lead", "account": "engineering"}
    assert hosting.open_here(CONFIG, data, "ana") == \
        f"not opened builder-3 on {HERE}: account engineering is not signed in here; this host has a, b"


# `colony open` of a name a live helper holds (#268)


def live_name_open(monkeypatch, lead="ana-main-lead", holder_lead="ana-main-lead"):
    """open_builder up to its launch, with this lead's builder-3 live on win and builder-4 the next free name: returns
    the launches, and the statuses' and comments' lists, which a test changes as the host acts."""
    from colony import boot, cards, cli

    monkeypatch.setenv(wait.LEAD_ENV, lead)
    alive = [host("win", 2), presence.Status("builder-3", "helper", lead=holder_lead, computer="win",
                                             at=hosting.time.time())]
    comments = []
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (list(alive), [], ""))
    monkeypatch.setattr(presence, "read_comments", lambda config: list(comments))
    monkeypatch.setattr(cards, "reserved_now", lambda config, lead, alive=None: {})
    monkeypatch.setattr(cli, "free_helper", lambda config, alive, here=None, gone=(), held=(): "builder-4")
    monkeypatch.setattr(capacity, "choose_helper_account", lambda config, given: None)
    monkeypatch.setattr(capacity, "refuse_past_room", lambda config, given, name: object())  # a host takes it
    monkeypatch.setattr(wait, "expect_status", lambda project, lead, name: None)
    monkeypatch.setattr(boot, "helper_brief", lambda config, lead="": "")
    launched = []
    monkeypatch.setattr(cli, "launch", lambda config, given, name, role, prompt: launched.append(name) or 0)
    return launched, alive, comments


def opening(**given):
    return argparse.Namespace(**{"name": "builder-3", "dry_run": False, "account": "a", "person": "ana", "here": False,
                                 "on": HERE, **given})



def test_4264_open_of_a_name_a_live_host_lists_on_another_computer_is_refused(monkeypatch):
    """#4264: Zerzar's builder-4 ran there, listed in Zerzar's host status, while its own status wasn't in view, and
    a lead opened a second builder-4 here, so `colony post builder-4` then refused to guess which one was meant."""
    from colony import cli

    launched, alive, comments = live_name_open(monkeypatch)
    listing = host("win", 2)
    listing.host["helpers"] = ["builder-5"]
    alive[:] = [listing]
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: pytest.fail("no stop was asked: nothing to wait for"))
    with pytest.raises(cli.ColonyError, match="builder-5 did not open: it is live on win for another lead: "
                                              "`colony open builder-4 "):
        cli.open_builder(CONFIG, opening(name="builder-5", on=None))
    assert launched == []
    assert cli.holder(CONFIG, "builder-6", "ana-main-lead") is None  # a name the host doesn't list is free


def test_4264_here_opens_a_helper_that_outlives_the_command_never_in_its_process(monkeypatch):
    """#4264: `colony --here open` handed the lead's Bash task's process to the helper, which ended with that task.
    --here keeps the helper on this computer, in cmux or as a background session, never in the caller's process."""
    from colony import cli

    launched, alive, comments = live_name_open(monkeypatch)
    alive[:] = []
    where = []
    monkeypatch.setattr(cli, "launch", lambda config, given, name, role, prompt:
                        where.append(cli.where_to_open(given)) or 0)
    monkeypatch.setattr(cli, "cmux_usable", lambda: False)
    monkeypatch.setattr(portable, "is_terminal", lambda stream: True)  # even from a person's terminal
    assert cli.open_builder(CONFIG, opening(name="builder-5", on=None, here=True)) == 0
    monkeypatch.setattr(cli, "cmux_usable", lambda: True)
    assert cli.open_builder(CONFIG, opening(name="builder-5", on=None, here=True)) == 0
    assert where == ["background", "cmux"]
    assert hosting.choose(CONFIG, args(here=True, background=True), "a", [host("win", 3)]) is None  # never a host

def test_open_right_after_a_stop_of_its_name_on_a_host_waits_for_that_stop_and_then_opens(monkeypatch, capsys):
    """Regression (#268, 7 of open's 13 refusals in the leads' transcripts): `colony stop builder-1` for a helper on
    the Mac only asks the Mac's host to stop it, so the lead's `colony open builder-1 --on Zerzar` right after was
    refused, "builder-1 is live on Macs-Laptop", while that stop waited on the host."""
    from colony import cli

    launched, alive, comments = live_name_open(monkeypatch)
    comments.append(comment("ana-gh", "stop", id="s1", to="win", name="builder-3", at=hosting.time.time()))
    reads = []

    def host_acts(seconds):  # the host takes the stop on its next pass: it replies and the helper's status goes
        reads.append(seconds)
        comments.append(reply("s1", "stopped builder-3 on win"))
        alive[:] = [host("win", 3)]

    monkeypatch.setattr(hosting, "SLEEP", host_acts)
    assert cli.open_builder(CONFIG, opening()) == 0
    assert launched == ["builder-3"] and len(reads) == 1
    assert "builder-3 is live on win until the stop `colony stop builder-3` asked of it lands there: waiting up to 4 " \
           "minutes" in capsys.readouterr().out


def test_open_after_a_stop_the_host_refused_or_never_took_names_the_free_names_open(monkeypatch):
    from colony import cli

    launched, alive, comments = live_name_open(monkeypatch)
    comments += [comment("ana-gh", "stop", id="s1", to="win", name="builder-3", at=hosting.time.time()),
                 reply("s1", "not stopped builder-3 on win: its folder holds uncommitted work")]
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: pytest.fail("the host's reply ends the wait"))
    with pytest.raises(cli.ColonyError) as refused:
        cli.open_builder(CONFIG, opening())
    assert str(refused.value) == (
        'builder-3 did not open: it is still live on win for ana-main-lead, since win replied "not stopped builder-3 '
        f'on win: its folder holds uncommitted work": `colony open builder-4 --person ana --account a --on {HERE}` '
        "opens a free name now")
    comments[1:] = []  # no reply: the wait ends at STOP_WAIT
    clock = [0.0]
    monkeypatch.setattr(hosting.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    with pytest.raises(cli.ColonyError, match="since win has not stopped it within 4 minutes: `colony open builder-4"):
        cli.open_builder(CONFIG, opening())
    old = comment("ana-gh", "stop", id="s0", to="win", name="builder-3", at=hosting.time.time() - hosting.PATIENCE - 1)
    comments[:] = [old]  # a stop older than the host's patience waits for nothing
    with pytest.raises(cli.ColonyError, match="it is live on win for ana-main-lead: "):
        cli.open_builder(CONFIG, opening())
    assert launched == []


def test_open_of_a_live_name_names_the_exact_next_commands(monkeypatch):
    """#268: the refusal said "name a free one, or let `colony helpers <n> --open` pick it", so the lead guessed a
    name, or ran another command, and was refused again."""
    from colony import cli

    launched, alive, comments = live_name_open(monkeypatch)
    monkeypatch.setattr(hosting, "SLEEP", lambda seconds: pytest.fail("no stop was asked: nothing to wait for"))
    with pytest.raises(cli.ColonyError) as refused:
        cli.open_builder(CONFIG, opening(on=None, card=12))
    assert str(refused.value) == (
        "builder-3 did not open: it is live on win for ana-main-lead: `colony open builder-4 --person ana --account a "
        "--card 12` opens a free name now, or `colony stop builder-3` stops it, and then `colony open builder-3 "
        "--person ana --account a --card 12` waits for that stop and opens it")
    launched, alive, comments = live_name_open(monkeypatch, holder_lead="burak-main-lead")  # another lead's name
    comments.append(comment("ana-gh", "stop", id="s1", to="win", name="builder-3", at=hosting.time.time()))
    with pytest.raises(cli.ColonyError) as refused:  # and never waits on a stop for another lead's helper
        cli.open_builder(CONFIG, opening(on=None))
    assert str(refused.value) == ("builder-3 did not open: it is live on win for burak-main-lead, whose name it is: "
                                  "`colony open builder-4 --person ana --account a` opens a free name now")
    assert launched == []


# Card #4281: no helper opens on a full computer or outlives its lead


def test_4281_a_host_refuses_an_open_below_its_memory_floor_while_its_stale_status_still_shows_room(monkeypatch,
                                                                                                    setting):
    """On 2026-12-08 Zerzar ran short of memory while helpers kept opening: the lead placed them by Zerzar's status
    comment, up to 5 minutes old, and Zerzar checked only its helper cap. Zerzar now reads its free memory as it
    opens, and refuses below [machine] min_free_memory_gb with exactly why."""
    status = zerzar()  # its comment still shows 28.5 GB free and 4 more helpers now
    monkeypatch.setattr(hosting, "local_room", lambda config: (0, 4, 0.5))  # this computer is full
    assert hosting.choose(CONFIG, args(), "a", [status]).computer == "Zerzar"  # so the lead asks Zerzar
    monkeypatch.setattr(presence, "computer", lambda: "Zerzar")  # Zerzar's host takes the request
    monkeypatch.setattr(capacity, "read_memory", lambda: (32.0, 1.5))  # what Zerzar has free now
    monkeypatch.setattr(presence, "accounts_here", lambda config, person: [("a", "/a")])
    monkeypatch.setattr(hosting.cli, "signed_in", lambda folder: True)
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [])
    monkeypatch.setattr(hosting.cli, "choose_account_why", lambda config, given: ("a", "/a", "its room"))
    monkeypatch.setattr(capacity, "choose_helper_account", lambda config, given: None)
    from colony import boot

    monkeypatch.setattr(boot, "helper_brief", lambda config, lead="", fetch=False: "")
    monkeypatch.setattr(hosting.cli, "builder_prompt", lambda name, config, orders="", card=None: "Build.")
    monkeypatch.setattr(hosting.cli, "claude_argv", lambda *given: pytest.fail("a helper opened below the floor"))
    data = {"name": "builder-7", "role": "builder", "lead": "ana-main-lead", "account": "a"}
    assert hosting.open_here(CONFIG, data, "ana") == ("not opened builder-7 on Zerzar: Zerzar has 1.5 GB memory free "
                                                      "now, under its floor of 3 GB ([machine] min_free_memory_gb)")
    assert capacity.memory_floor({**CONFIG, "machine": {"min_free_memory_gb": 1}}) == ""  # a lower floor opens it
    with pytest.raises(hosting.NoRoom, match="Zerzar has 1.5 GB memory free now"):  # a wave's open on it waits
        hosting.cli.launch(CONFIG, args(hosts=False), "builder-8", "builder", "Build.")


def two_computer_lead(monkeypatch):
    """ana-web-lead runs on this computer with builder-1 here, builder-3 on win and builder-4 on box, both live hosts;
    builder-9 on win is ben-site-lead's. Returns the sessions stopped here."""
    lead, session = wait.LEAD_ENV, hosting.cli.SESSION_ENV
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [
        {"kind": "background", "name": "demo-ana-web-lead", "id": "l", "env": {session: "lead"}},
        {"kind": "background", "name": "demo-builder-1", "id": "b1",
         "env": {lead: "ana-web-lead", session: "builder-1"}}])
    ended = []
    monkeypatch.setattr(stop, "end", lambda agent: ended.append(agent["name"]) or "")
    monkeypatch.setattr(stop, "uncommitted", lambda config, agent: "")
    monkeypatch.setattr(stop, "stop_waits", lambda project, name: [])
    monkeypatch.setattr(stop, "clear_stopped_status", lambda config, name, statuses: "")
    monkeypatch.setattr(stop, "tell_stopped", lambda config, stopped, kept: None)
    now = hosting.time.time()
    alive = [host("win", 2), host("box", 2),
             presence.Status("builder-3", "helper", lead="ana-web-lead", computer="win", at=now),
             presence.Status("builder-4", "helper", lead="ana-web-lead", computer="box", at=now),
             presence.Status("builder-9", "helper", lead="ben-site-lead", computer="win", at=now)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    monkeypatch.setattr(presence, "read", lambda config, comments=None: [])
    return ended


def test_4281_plan_done_of_a_lead_with_helpers_on_two_computers_stops_both(monkeypatch, setting):
    """On 2026-12-08 builder-5, builder-81 and builder-84 kept running on Zerzar after their leads were gone: `plan
    done` stopped sessions on its own computer alone. Closing a lead now asks each host that runs one of its helpers
    to stop it, as that lead's, and the host stops only a helper its own records give that lead."""
    from colony import boot

    ended = two_computer_lead(monkeypatch)
    boot.close_group(CONFIG, "ana-web-lead")
    assert ended == ["demo-ana-web-lead", "demo-builder-1"]  # the lead and its helper here
    asked = [hosting.parse(text)[1] for text in setting]
    assert [(data["to"], data["name"], data["lead"]) for data in asked] == [
        ("win", "builder-3", "ana-web-lead"), ("box", "builder-4", "ana-web-lead")]  # never ben's builder-9
    monkeypatch.setattr(presence, "computer", lambda: "win")  # win's host serves the request
    capacity.remember_opened(CONFIG, "builder-3", "builder", "a", "ana", "ana-web-lead")
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False: (closed.extend(names) or names, []))
    forged = comment("ana-gh", "stop", id="s9", to="win", name="builder-9", lead="ana-web-lead", at=asked[0]["at"])
    requests = [comment("ana-gh", "stop", **{**asked[0], "id": "s3"}), forged]
    assert hosting.serve(CONFIG, "ana", requests, [], now=asked[0]["at"] + 1) == [
        "stopped builder-3 on win",
        "not stopped builder-9 on win: this computer holds no record of ana-web-lead as its lead"]
    assert closed == ["builder-3"]


def test_4281_a_host_keeps_a_closed_leads_helper_with_uncommitted_work_and_tells_the_lead(monkeypatch, setting):
    told = []
    from colony import folders

    monkeypatch.setattr(folders, "tell", lambda config, to, sentence, sender, card=None: told.append((to, sentence)))
    monkeypatch.setattr(stop, "close", lambda config, names, force=False: ([], names))
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [])
    capacity.remember_opened(CONFIG, "builder-3", "builder", "a", "ana", "ana-web-lead")
    reply = hosting.stop_here(CONFIG, {"name": "builder-3", "lead": "ana-web-lead"}, "ana")
    assert reply == f"not stopped builder-3 on {HERE}: its folder holds uncommitted work"
    assert told == [("ana-web-lead", f"kept builder-3 on {HERE} when you closed: its folder holds uncommitted work; "
                                     f"commit it, or run `colony stop builder-3 --on {HERE} --force`")]


def test_4281_colony_stop_of_a_lead_on_this_computer_stops_its_helpers_on_every_host(monkeypatch, setting):
    ended = two_computer_lead(monkeypatch)
    monkeypatch.setattr(hosting, "cancel_open", lambda config, names, **kwargs: {})
    assert stop.stop(CONFIG, argparse.Namespace(names=["ana-web-lead"], force=False)) == 0
    assert ended == ["demo-ana-web-lead", "demo-builder-1"]
    assert [(data["to"], data["name"]) for data in map(lambda text: hosting.parse(text)[1], setting)] == [
        ("win", "builder-3"), ("box", "builder-4")]


def test_4281_a_hosts_loop_stops_its_own_helper_whose_lead_is_gone(monkeypatch, setting):
    """A lead that died without a stop left its helpers running. The host's loop now stops each of its own helpers
    whose lead has shown no live status for [watch] orphan_minutes, and says so on the coordination issue."""
    now = 1_000_000.0
    lead, gone_at = wait.LEAD_ENV, hosting.time.strftime(wait.STAMP, hosting.time.gmtime(now - 2 * 3600))
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [
        {"name": "demo-builder-3", "env": {lead: "ana-old-lead"}},  # its lead's status went stale 2 hours ago
        {"name": "demo-builder-4", "env": {lead: "ana-live-lead"}},  # its lead is live
        {"name": "demo-builder-5", "env": {lead: "ana-new-lead"}},  # its lead went 10 minutes ago
        {"name": "demo-builder-6", "env": {lead: "ana-unseen-lead"}},  # a lead never seen counts as live
        {"name": "demo-builder-7"},  # opened for a lead whose status `colony stop` cleared 2 hours ago
        {"name": "demo-ana-live-lead"}])
    capacity.remember_opened(CONFIG, "builder-7", "builder", "a", "ana", "ana-cleared-lead")
    alive = [presence.Status("ana-live-lead", "lead", at=now)]
    gone = [presence.Status("ana-old-lead", "lead", at=now - 2 * 3600 - presence.STATUS_STALE),
            presence.Status("ana-new-lead", "lead", at=now - 10 * 60 - presence.STATUS_STALE)]
    cleared = {"user": {"login": "ana-gh"}, "author_association": "OWNER", "updated_at": gone_at,
               "body": presence.cleared_body("ana-cleared-lead", "`colony stop` ended it")}
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False, missing_ok=False: closed.extend(names) or (
        ([], names) if names == ["builder-7"] else (names, [])))  # builder-7's folder holds uncommitted work
    lines = hosting.stop_orphans(CONFIG, alive, gone, [cleared], now=now)
    assert closed == ["builder-3", "builder-7"]
    assert lines == setting == [
        f"host-{HERE} stopped builder-3 on {HERE}: its lead ana-old-lead has shown no live status for 120 minutes",
        f"host-{HERE} kept builder-7 on {HERE}, whose lead ana-cleared-lead has shown no live status for 120 minutes:"
        f" its folder holds uncommitted work; commit it, or run `colony stop builder-7 --on {HERE} --force`"]
    assert hosting.stop_orphans(CONFIG, alive, gone, [cleared], now=now + 60) == [
        f"host-{HERE} stopped builder-3 on {HERE}: its lead ana-old-lead has shown no live status for 121 minutes"]
    assert hosting.stop_orphans({**CONFIG, "watch": {"orphan_minutes": 180}}, alive, gone, [cleared], now=now) == []


def test_4286_a_helper_that_moved_to_a_live_lead_is_no_orphan_of_the_lead_it_left(monkeypatch, setting):
    """#4286: a helper that moved to a lead with work (cards.move_to_work) still carries its first lead in its
    environment; the host reads its lead through the move, so the first lead's going stops it no more."""
    now = 1_000_000.0
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [
        {"name": "demo-builder-8", "env": {wait.LEAD_ENV: "ana-old-lead"}}])
    wait.write_json(wait.moved_path("demo", "builder-8"), {"ana-old-lead": "ana-live-lead"})
    alive = [presence.Status("ana-live-lead", "lead", at=now)]
    gone = [presence.Status("ana-old-lead", "lead", at=now - 2 * 3600 - presence.STATUS_STALE)]
    monkeypatch.setattr(stop, "close", lambda config, names, force=False, missing_ok=False: (names, []))
    assert hosting.stop_orphans(CONFIG, alive, gone, [], now=now) == []


def test_4286_a_host_short_of_memory_stops_its_longest_idle_helper_with_no_card_one_a_pass(monkeypatch, setting):
    """#4286, standing order p35: a helper is closed when its computer is short of memory, longest idle first. The
    host's pass stops one of its own helpers with no open card, the one whose last card closed longest ago, and says
    why; a helper on a card, or a lead, stays."""
    now = hosting.datetime.fromisoformat("2026-12-09T12:00:00+00:00").timestamp()
    monkeypatch.setattr(hosting.cli, "running_sessions", lambda config: [
        {"name": "demo-builder-1"}, {"name": "demo-builder-2"}, {"name": "demo-builder-3"},
        {"name": "demo-ana-web-lead"}])
    items = [{"number": 10, "state": "OPEN", "fields": {"status": "In progress", "helper": "builder-1"}},
             {"number": 11, "state": "CLOSED", "closedAt": "2026-12-09T11:40:00Z", "fields": {"helper": "builder-2"}},
             {"number": 12, "state": "CLOSED", "closedAt": "2026-12-09T10:00:00Z", "fields": {"helper": "builder-3"}},
             {"number": 13, "state": "CLOSED", "closedAt": "2026-12-09T11:50:00Z", "fields": {"helper": "builder-3"}}]
    closed = []
    monkeypatch.setattr(stop, "close", lambda config, names, force=False, missing_ok=False: closed.extend(names) or (
        names, []))
    assert hosting.stop_for_memory(CONFIG, items, now=now) == []  # 48 GB free: nothing stops
    monkeypatch.setattr(capacity, "read_memory", lambda: (32.0, 1.5))
    lines = hosting.stop_for_memory(CONFIG, items, now=now)
    assert closed == ["builder-2"]  # builder-3's last card closed 10 minutes ago, builder-2's 20
    assert lines == setting == [
        f"host-{HERE} stopped builder-2 on {HERE}: {HERE} has 1.5 GB memory free now, under its floor of 3 GB "
        f"([machine] min_free_memory_gb), and builder-2 has had no card for 20 minutes, the longest of its helpers "
        f"here (p35)"]
