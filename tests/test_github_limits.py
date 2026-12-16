"""GitHub's limits on one computer: every gh call shares one budget, one read cache and one rate-limit wait (wait.gh)."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from colony import board, cli, wait


class Clock:
    """A fake clock: a wait moves it on at once."""

    def __init__(self, start: float = 1_000_000.0):
        self.at = start

    def now(self) -> float:
        return self.at

    def sleep(self, seconds: float) -> None:
        self.at += seconds


class GitHub:
    """A stand-in for gh: logs each call at the clock's time, and answers from `answer`, or with its command."""

    def __init__(self, clock: Clock):
        self.clock, self.calls, self.answer = clock, [], None
        self.reset_at: float | None = None  # when the login's spent limit resets, by `gh api rate_limit`

    def run(self, argv, **_):
        args = list(argv[1:])
        if args == ["api", "rate_limit"]:
            spent = {"remaining": 0, "reset": self.reset_at} if self.reset_at else {"remaining": 10, "reset": 0}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"graphql": spent}}), "")
        self.calls.append((self.clock.now(), args))
        if self.answer:
            return self.answer(args)
        return subprocess.CompletedProcess(argv, 0, " ".join(args), "")


@pytest.fixture
def shared(monkeypatch):
    """This computer's gate turned on, with a fake clock and a stand-in gh."""
    clock = Clock()
    github = GitHub(clock)
    monkeypatch.setattr(wait, "GH_SHARED", True)
    monkeypatch.setattr(wait, "GH_CLOCK", SimpleNamespace(now=clock.now, sleep=clock.sleep))
    monkeypatch.setattr(subprocess, "run", github.run)
    return github


def read_before_the_limit(shared, left: float = 4000) -> None:
    """The login's budget as this computer read it just before GitHub's limit came, with plenty left: another
    computer spent the rest within the minute, so GitHub refuses the next call."""
    wait.note_json(wait.gh_home() / "login.json", {"at": shared.clock.now(), "left": left,
                                                   "reset": shared.clock.now() + 3600})


def most_in_a_minute(times: list[float]) -> int:
    """The most calls in any 60 seconds."""
    return max(sum(1 for other in times if start <= other < start + 60) for start in times)


def test_fifteen_sessions_on_one_computer_stay_within_its_budget_of_calls_a_minute(shared):
    budget, longest = wait.GITHUB["calls_per_minute"], wait.GITHUB["max_wait"]
    assert budget == 60  # the default docs/configuration.md names
    clock, waits = shared.clock, []

    def ask(*args):
        asked = clock.now()
        wait.gh(*args)
        waits.append(clock.now() - asked)

    for tick in range(40):  # ten minutes, each session acting every 15 seconds
        for session in range(15):
            ask("api", "repos/acme/demo/issues/1/comments")  # what every session reads: the coordination issue
            ask("api", "graphql", "-f", f"query={board.ITEMS_QUERY}", "-f", "id=PVT_1")  # and the board
            if tick % 4 == session % 4:  # its own pull requests, every minute
                ask("pr", "list", "--repo", "acme/demo", "--head", f"builder-{session}/{tick}")
            if tick % 20 == session % 20:  # its status, about every five minutes
                ask("api", "-X", "PATCH", f"repos/acme/demo/issues/comments/{session}", "-f", "body=x")
        clock.sleep(15)
    times = [at for at, _ in shared.calls]
    assert most_in_a_minute(times) <= budget
    assert max(waits) <= longest  # the budget fits: no session's call waits past max_wait, so none fails
    for read in (["api", "repos/acme/demo/issues/1/comments"], ["api", "graphql", "-f", f"query={board.ITEMS_QUERY}",
                                                                 "-f", "id=PVT_1"]):
        assert len([at for at, args in shared.calls if args == read]) < 40 * 2  # 600 asks: a read per read_ttl,
        # and again after each write


def test_board_reads_are_shared_and_leave_the_other_copies_but_a_board_write_drops_them(shared):
    item = {"id": "I_1", "content": {"number": 5}, "fieldValues": {"nodes": []}}
    page = {"data": {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [item]}}}}
    shared.answer = lambda args: subprocess.CompletedProcess(args, 0, json.dumps(
        page if args[1] == "graphql" else {"data": {}}), "")
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    assert [card["number"] for card in board.items({"id": "PVT_1"})] == [5]
    assert [card["number"] for card in board.items({"id": "PVT_1"})] == [5]  # another session's read: no call
    wait.gh("issue", "view", "5", "--repo", "acme/demo")  # still shared after the board reads
    assert len(shared.calls) == 2
    board.graphql("mutation($field: ID!) { updateProjectV2Field(input: {fieldId: $field}) { clientMutationId } }",
                  field="F_1")
    board.items({"id": "PVT_1"})  # after a board write, read afresh
    assert len(shared.calls) == 4


def test_a_read_is_shared_until_its_ttl_or_a_write_and_a_write_is_never_cached(shared):
    assert wait.gh("issue", "view", "5", "--repo", "acme/demo") == wait.gh("issue", "view", "5", "--repo", "acme/demo")
    assert len(shared.calls) == 1
    shared.clock.sleep(wait.GITHUB["read_ttl"])
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    assert len(shared.calls) == 2
    wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "x")
    wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "x")
    wait.gh("issue", "view", "5", "--repo", "acme/demo")  # after a write, read afresh
    assert len(shared.calls) == 5
    for write in (("api", "-X", "PATCH", "repos/a/b/issues/1"), ("api", "repos/a/b/issues/1/comments", "-f", "body=x"),
                  ("api", "graphql", "-f", "query= mutation { x }"), ("api", "--method=POST", "repos/a/b/labels"),
                  ("api", "repos/a/b/issues", "--raw-field=title=x"), ("api", "graphql", "--input", "q.json"),
                  ("pr", "merge", "5"), ("pr", "checks", "5", "--watch")):
        assert wait.read_key(write) is None, write
    for read in (("api", "repos/a/b/pulls"), ("api", "graphql", "-f", "query={ viewer { login } }"),
                 ("api", "-X", "GET", "search/issues", "-f", "q=repo:a/b")):
        assert wait.read_key(read) is not None and wait.read_key(read) == wait.read_key(read), read
    assert wait.read_key(("api", "repos/{owner}/{repo}/pulls")) != wait.read_key(("api", "repos/a/b/pulls"))


def test_a_read_lives_a_poll_and_a_status_edit_leaves_it_but_a_first_status_post_drops_it(shared):
    assert wait.GITHUB["read_ttl"] == 60 > wait.INTERVAL  # a session's own next poll finds its last read's copy
    status = f"body=**builder-2** status\n\n{wait.STATUS_MARK}{{}} -->"
    wait.gh("api", "repos/acme/demo/issues/1/comments")
    shared.clock.sleep(wait.INTERVAL)
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/9", "-f", status)
    wait.gh("api", "repos/acme/demo/issues/1/comments")  # the edit left the copy
    assert len(shared.calls) == 2
    wait.gh("api", "repos/acme/demo/issues/1/comments", "-f", status)  # a status's first post
    wait.gh("api", "repos/acme/demo/issues/1/comments")
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/9", "-f", "body=for lead: done (from builder-2)")
    wait.gh("api", "repos/acme/demo/issues/1/comments")  # any other write drops it, as before
    assert len(shared.calls) == 6


def test_a_read_kept_as_bytes_leaves_the_other_copies(shared):
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    wait.gh("api", "repos/acme/demo/contents/colony.toml", binary=True)  # a read, though not kept
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    assert len(shared.calls) == 2


def test_a_rate_limited_call_waits_for_the_reset_and_runs_again_so_it_is_not_lost(shared):
    read_before_the_limit(shared)
    limited_until = shared.clock.now() + 40
    shared.reset_at = limited_until

    def answer(args):
        if shared.clock.now() < limited_until:
            return subprocess.CompletedProcess(args, 1, "", "GraphQL: API rate limit already exceeded for user ID 1.")
        shared.reset_at = None
        return subprocess.CompletedProcess(args, 0, "posted", "")

    shared.answer = answer
    assert wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "done") == "posted"
    assert [args[:2] for _, args in shared.calls] == [["issue", "comment"]] * 2
    assert shared.calls[1][0] >= limited_until  # retried only after the reset


def test_a_secondary_limit_backs_off_with_jitter_and_every_session_here_waits_it_out(shared, monkeypatch):
    monkeypatch.setattr(wait.random, "uniform", lambda low, high: high)
    tries = []

    def answer(args):
        tries.append(shared.clock.now())
        if len(tries) < 3:
            return subprocess.CompletedProcess(args, 1, "", "HTTP 403: You have exceeded a secondary rate limit")
        return subprocess.CompletedProcess(args, 0, "ok", "")

    shared.answer = answer
    assert wait.gh("pr", "view", "5", "--repo", "acme/demo") == "ok"
    assert [round(later - earlier, 1) for earlier, later in zip(tries, tries[1:])] == \
        [wait.BACKOFF * 1.5, wait.BACKOFF * 2 * 1.5]


def test_a_limit_past_max_wait_says_rate_limited_retry_after_n_s_and_the_next_call_here_waits_without_calling(shared):
    read_before_the_limit(shared)
    shared.reset_at = shared.clock.now() + 600
    shared.answer = lambda args: subprocess.CompletedProcess(args, 1, "", "API rate limit exceeded for user ID 1.")
    with pytest.raises(wait.RateLimited, match=r"rate-limited, retry after 600 s") as raised:
        wait.gh("api", "repos/acme/demo/issues/1")
    assert raised.value.seconds == 600
    before = len(shared.calls)
    with pytest.raises(wait.RateLimited, match=r"^rate-limited, retry after 600 s"):
        wait.gh("issue", "list", "--repo", "acme/demo")  # another session: GitHub isn't asked
    assert len(shared.calls) == before
    shared.clock.sleep(600)
    shared.answer = None
    assert wait.gh("issue", "list", "--repo", "acme/demo")


class Login:
    """One GitHub login two computers share: GitHub counts every call either makes, and `gh api rate_limit` says what
    is left of the hour's 5,000, as it does for the real login."""

    def __init__(self, github: GitHub, start: float, limit: int = 5000):
        self.github, self.reset, self.limit = github, start + 3600, limit

    def run(self, argv, **kwargs):
        if list(argv[1:]) == ["api", "rate_limit"]:
            used = sum(1 for at, _ in self.github.calls if at < self.reset)
            core = {"remaining": max(0, self.limit - used), "reset": self.reset}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": core, "graphql": core}}), "")
        return self.github.run(argv, **kwargs)


def on(computer, monkeypatch) -> None:
    """Make the calls that follow this computer's: its own GitHub folder, as a second computer has its own disk."""
    monkeypatch.setenv(wait.GH_HOME_ENV, str(computer))


def test_4287_two_computers_on_one_login_hold_under_its_hourly_budget_together(shared, monkeypatch, tmp_path):
    login = Login(shared, shared.clock.now(), limit=1000)  # a smaller hour than GitHub's 5,000, so the test is quick
    monkeypatch.setattr(subprocess, "run", login.run)
    zerzar, mac = tmp_path / "zerzar-gh", tmp_path / "mac-gh"
    for computer in (zerzar, mac):
        on(computer, monkeypatch)
        wait.note_computers(2)  # each read the statuses: two computers live on the login
    made, tick, asks = {zerzar: 0, mac: 0}, 0, 0
    while shared.clock.now() < login.reset:  # each computer's sessions ask 20 new reads every 15 seconds
        for computer in (zerzar, mac):
            on(computer, monkeypatch)
            for ask in range(20):
                if shared.clock.now() >= login.reset:
                    break
                wait.gh("api", f"repos/acme/demo/issues/{tick * 100 + ask}")
                made[computer] += 1
                asks += 1
        shared.clock.sleep(15)
        tick += 1
    total = sum(1 for at, _ in shared.calls if at < login.reset)
    assert tick < 240  # they waited their turn: the hour passed in fewer rounds of asking than 15-second ticks give
    assert total <= 1000  # 60 a minute each would be 7,200 an hour: together they hold under the login's budget
    assert total > 800 and min(made.values()) > 350  # each had about half, and little of the hour went unused


def test_4287_urgent_lines_take_the_budget_before_status_edits(shared, monkeypatch):
    read_before_the_limit(shared, left=600)  # 10 calls a minute for this computer till the reset an hour away
    monkeypatch.setitem(wait.GITHUB, "max_wait", 10)  # a call that would wait longer says so at once
    asked = shared.clock.now()
    for status in range(8):
        wait.gh("api", "-X", "PATCH", f"repos/acme/demo/issues/comments/{status}", "-f", "body=x")
    with pytest.raises(wait.RateLimited, match=r"share of the login's GitHub budget, 8 calls a minute, is spent"):
        wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/9", "-f", "body=x")  # the edits leave 2 of 10
    for line in range(2):  # a reply and a start line go at once, from what the edits left
        wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "done")
    assert shared.clock.now() == asked and [args[:2] for _, args in shared.calls[-2:]] == [["issue", "comment"]] * 2
    with pytest.raises(wait.RateLimited, match=r"10 calls a minute, is spent"):
        wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "done")  # the whole share is spent now


def test_4287_comment_writes_hold_at_500_an_hour_split_by_the_live_computers(shared, monkeypatch):
    read_before_the_limit(shared, left=1_000_000)
    wait.note_computers(2)
    monkeypatch.setitem(wait.GITHUB, "calls_per_minute", 10_000)
    for line in range(250):
        wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "x")
    with pytest.raises(wait.RateLimited, match=r"share of the login's comment writes, 250 an hour, is spent"):
        wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "x")
    with pytest.raises(wait.RateLimited, match=r"comment writes, 200 an hour"):
        wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", "body=x")  # a status edit: 200
    wait.gh("issue", "view", "5", "--repo", "acme/demo")  # a read isn't a write
    wait.gh("pr", "checks", "5", "--repo", "acme/demo", "--watch")  # nor one it keeps no copy of
    wait.gh("api", "-i", "repos/acme/demo/pulls")
    assert not wait.writes(("pr", "checks", "5", "--watch")) and wait.writes(("pr", "merge", "5"))


def test_4287_a_304_costs_no_share_and_every_call_is_logged_by_call_and_how_it_ended(shared, monkeypatch):
    read_before_the_limit(shared)
    head = {"304": "HTTP/2.0 304 Not Modified\nEtag: W/\"1\"\n\n", "200": "HTTP/2.0 200 OK\nEtag: W/\"2\"\n\n[]"}
    status = ["304"]
    shared.answer = lambda args: subprocess.CompletedProcess(args, 0, head[status[0]] if "-i" in args else "x", "")
    for poll in range(3):
        assert wait.gh_get("repos/acme/demo/issues/comments?since=x", 'W/"1"')[0] == 304
    status[0] = "200"
    assert wait.gh_get("repos/acme/demo/issues/comments?since=x", 'W/"1"')[0] == 200
    wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "x")
    assert len(wait.gh_calls(wait.gh_home() / "calls.json")["calls"]) == 2  # the three 304s cost nothing
    counts = wait.call_counts(0, shared.clock.now() + 1)
    assert counts["total"] == 5 and counts["free"] == 3
    assert counts["by_call"] == {"api repos/acme/demo/issues/comments": {"304": 3, "ok": 1},
                                 "issue comment": {"ok": 1}}
    assert wait.call_name(("api", "-X", "PATCH", "repos/a/b/issues/comments/77", "-f", "body=x")) == \
        "api repos/a/b/issues/comments/N"


def test_4287_the_computers_on_this_login_are_counted_from_the_statuses_it_wrote(monkeypatch):
    from colony import presence

    monkeypatch.setenv(presence.COMPUTER_ENV, "zerzar")
    now = 1_000_000.0
    statuses = [presence.Status("serdar-web-lead", "lead", computer="zerzar", at=now - 60),
                presence.Status("builder-1", "helper", computer="macbook", at=now - 60),
                presence.Status("builder-2", "helper", computer="macbook", at=now - 60),
                presence.Status("builder-3", "helper", computer="pc-7", at=now - 60),  # another login's
                presence.Status("builder-4", "helper", computer="old-pc", at=now - presence.STATUS_STALE - 1)]
    author = {"serdar-web-lead": "serdar", "builder-1": "serdar", "builder-2": "serdar", "builder-3": "burak",
              "builder-4": "serdar"}
    assert presence.note_login_computers(statuses, author, now) == 2
    assert wait.login_computers(wait.GH_CLOCK.now()) == 2
    assert presence.note_login_computers([], {}, now) == 1  # no status yet: this computer alone


def test_4287_sixty_calls_an_older_colony_noted_this_minute_never_starve_this_computers_share(shared):
    read_before_the_limit(shared, left=8000)  # room for 60 a minute on each of two computers
    now = shared.clock.now()
    old = {"calls": [now - 59 + i * 0.5 for i in range(60)], "until": 0.0, "written": 0.0}  # 0.18.1's whole minute
    wait.write_json(wait.gh_home() / "calls.json", old)
    asked = shared.clock.now()
    wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "for lead: done")  # a post goes out at once
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", "body=status")  # and a status edit
    assert shared.clock.now() == asked and [args[:2] for _, args in shared.calls] == [["issue", "comment"],
                                                                                         ["api", "-X"]]
    kept = wait.read_json(wait.gh_home() / "calls.json", {})
    assert set(kept) == {"calls", "until", "written"} and len(kept["calls"]) == 62  # the older one's shape, and it
    assert set(old["calls"]) <= set(kept["calls"])  # counts this computer's two calls beside its own
    for edit in range(46):  # the status edits fill their 48, and the lines still have their own 12
        wait.gh("api", "-X", "PATCH", f"repos/acme/demo/issues/comments/{edit + 2}", "-f", "body=status")
    wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "for lead: question: x")
    assert shared.clock.now() == asked


def test_4287_a_status_gh_could_not_start_costs_no_write_and_is_logged(shared, monkeypatch):
    def refuse(argv, **_):  # what Windows says to a command line over its limit, before gh starts
        raise OSError(206, "The filename or extension is too long")

    monkeypatch.setattr(subprocess, "run", refuse)
    for _ in range(3):
        with pytest.raises(wait.GhError, match="too long"):
            wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", "body=status")
    held = wait.gh_calls(wait.gh_home() / "calls.json")
    assert held["calls"] == [] and held["writes"] == []  # nothing reached GitHub, so nothing is spent
    logged = wait.call_counts(0, shared.clock.now() + 1)
    assert logged["total"] == 3 and logged["by_call"] == {"api repos/acme/demo/issues/comments/N": {"failed": 3}}


def test_4287_a_field_too_long_for_the_command_line_goes_on_stdin(shared, monkeypatch):
    seen = []

    def run(argv, **kwargs):
        seen.append((list(argv), kwargs.get("input")))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", run)
    status = "a line of the lead's status\n" * 2000  # 56,000 characters: Windows takes at most 32,767
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", f"body={status}")
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/2", "-f", "body=short")
    [(long_argv, long_input), (short_argv, short_input)] = [call for call in seen if call[0][1:3] != ["api", "rate_limit"]]
    assert long_argv == ["gh", "api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-F", "body=@-"]
    assert long_input == status and sum(len(arg) + 1 for arg in long_argv) < 32_767
    assert short_argv[-2:] == ["-f", "body=short"] and short_input is None  # a short one stays as it was


def test_4354_a_spent_share_waits_out_a_stamp_at_its_windows_edge_and_never_sleeps_below_zero(shared, monkeypatch):
    """#4354: under 0.18.4 `colony board set`, `colony card new` and a helper's wait crashed on "sleep length must be
    non-negative". With the share spent, the gate sleeps until the stamp that blocks it leaves the minute, so its next
    look lands on that minute's edge. gh_calls read the clock once to keep the stamps inside the minute, and the gate
    read it again to work out the pause: a stamp kept by the first reading was past the minute by the second, so its
    pause came out below 0. Here the clock moves on 10 ms at each reading, as a busy computer's does."""
    clock = shared.clock

    def ticking() -> float:
        at = clock.at
        clock.at += 0.01
        return at

    def sleep(seconds: float) -> None:
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")  # what time.sleep raises
        clock.at += seconds

    monkeypatch.setattr(wait, "GH_CLOCK", SimpleNamespace(now=ticking, sleep=sleep))
    start = clock.at  # login_computers reads `start`, the gate's next reading is `start + 0.01`, then `start + 0.02`
    share = wait.GITHUB["calls_per_minute"] - int(wait.GITHUB["calls_per_minute"] * wait.URGENT_SHARE)
    edge = start + 0.015 - 60  # inside the minute at `start + 0.01`, past it at `start + 0.02`
    wait.write_json(wait.gh_home() / "gate.json", {"calls": [edge] * share, "writes": []})
    waited, stamp = wait.gh_gate(60, ("api", "repos/acme/demo/issues/1"))
    assert 0 <= waited < 1 and stamp > start


def test_the_github_table_sets_the_budget_and_refuses_a_wrong_key(tmp_path):
    assert wait.github_settings({"github": {"calls_per_minute": 30, "read_ttl": 0}}) == \
        {"calls_per_minute": 30, "read_ttl": 0, "max_wait": 60}
    assert wait.GITHUB["calls_per_minute"] == 30
    for table, message in (({"calls": 3}, "has no key 'calls'"), ({"max_wait": 0}, "at least 1"),
                           ({"read_ttl": "15"}, "whole number")):
        with pytest.raises(cli.ColonyError, match=message):
            wait.github_settings({"github": table})


def test_505_status_edits_leave_half_the_write_share_for_board_and_card_writes(shared, monkeypatch):
    read_before_the_limit(shared, left=1_000_000)
    wait.note_computers(2)  # 250 writes an hour for this computer
    monkeypatch.setitem(wait.GITHUB, "calls_per_minute", 10_000)
    monkeypatch.setitem(wait.GITHUB, "max_wait", 10)
    status = f"body=**builder-2** status\n\n{wait.STATUS_MARK}{{}} -->"
    for edit in range(125):
        wait.gh("api", "-X", "PATCH", f"repos/acme/demo/issues/comments/{edit}", "-f", status)
    with pytest.raises(wait.RateLimited, match=r"comment writes, 125 an hour, is spent"):
        wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", status)
    for write in range(62):  # `colony board set` and `colony card new` go on, up to the whole share
        wait.gh("project", "item-edit", "--project-id", "P", "--id", str(write), "--text", "now")
        wait.gh("issue", "edit", "5", "--repo", "acme/demo", "--body", "x")
    wait.gh("api", "graphql", "-f", "query=mutation { updateProjectV2ItemFieldValue(input: {}) { clientMutationId } }")
    with pytest.raises(wait.RateLimited, match=r"comment writes, 250 an hour, is spent"):
        wait.gh("project", "item-edit", "--project-id", "P", "--id", "x", "--text", "now")


def test_505_the_call_log_says_who_made_each_write(shared, monkeypatch, capsys):
    read_before_the_limit(shared)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setattr(wait.sys, "argv", ["colony", "wait", "--follow"])
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", f"body={wait.STATUS_MARK}{{}} -->")
    wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", f"body={wait.STATUS_MARK}{{}} -->")
    monkeypatch.setattr(wait.sys, "argv", ["colony", "board", "set", "5", "Last_update=now"])
    wait.gh("project", "item-edit", "--project-id", "P", "--id", "1", "--text", "now")
    wait.gh("issue", "view", "5", "--repo", "acme/demo")  # a read isn't counted as a write
    counts = wait.call_counts(0, shared.clock.now() + 1)
    assert counts["writes_by"] == {"wait builder-2 (status)": 2, "board builder-2": 1}
    assert wait.gh_calls_cmd(SimpleNamespace(minutes=60 * 24 * 365 * 100, top=10)) == 0
    assert "3 writes, by who made them:\n     2  wait builder-2 (status)\n     1  board builder-2" in capsys.readouterr().out


def test_the_call_log_names_the_function_that_asked_for_each_call(shared, monkeypatch, tmp_path):
    from colony import presence

    monkeypatch.setattr(wait.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(wait, "SHARED_POLL", True)
    shared.answer = lambda args: subprocess.CompletedProcess(
        args, 0, "HTTP/2.0 200 OK\nEtag: W/\"1\"\n\n[]" if "-i" in args else "", "")
    presence.issue_comments("acme/demo", 7)
    wait.shared_comments("acme/demo", "2026-01-01T00:00:00Z")
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    logged = [json.loads(line) for line in (wait.gh_home() / "calls.jsonl").read_text().splitlines()]
    assert [call["from"] for call in logged] == ["presence.issue_comments", "wait.shared_comments",
                                                 f"{__name__}.test_the_call_log_names_the_function_that_asked_for_each_call"]


@pytest.mark.parametrize("error, hint", [
    (wait.RateLimited("this computer's share of the login's comment writes, 2 an hour, is spent: retry after 9 s", 9),
     False),
    (wait.RateLimited("rate-limited, retry after 40 s", 40), False),
    (wait.GhError("gh project list: your token has not been granted the required scopes: read:project"), True),
])
def test_505_the_board_names_the_project_scope_on_a_failure_but_not_on_a_rate_limit(monkeypatch, error, hint):
    def refused(*args, **kwargs):
        raise error

    monkeypatch.setattr(wait, "gh", refused)
    with pytest.raises(cli.ColonyError) as raised:
        board._gh("project", "list", "--owner", "acme")
    assert ("gh auth refresh -s project" in str(raised.value)) is hint
