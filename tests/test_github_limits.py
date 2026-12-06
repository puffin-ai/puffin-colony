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


def test_a_read_kept_as_bytes_leaves_the_other_copies(shared):
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    wait.gh("api", "repos/acme/demo/contents/colony.toml", binary=True)  # a read, though not kept
    wait.gh("issue", "view", "5", "--repo", "acme/demo")
    assert len(shared.calls) == 2


def test_a_rate_limited_call_waits_for_the_reset_and_runs_again_so_it_is_not_lost(shared):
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


def test_the_github_table_sets_the_budget_and_refuses_a_wrong_key(tmp_path):
    assert wait.github_settings({"github": {"calls_per_minute": 30, "read_ttl": 0}}) == \
        {"calls_per_minute": 30, "read_ttl": 0, "max_wait": 60}
    assert wait.GITHUB["calls_per_minute"] == 30
    for table, message in (({"calls": 3}, "has no key 'calls'"), ({"max_wait": 0}, "at least 1"),
                           ({"read_ttl": "15"}, "whole number")):
        with pytest.raises(cli.ColonyError, match=message):
            wait.github_settings({"github": table})
