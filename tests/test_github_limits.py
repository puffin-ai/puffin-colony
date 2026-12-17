"""GitHub's limits on one computer: every gh call shares one read cache and one rate-limit wait (wait.gh)."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from colony import board, checks, cli, wait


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
    """This computer's read cache and rate-limit wait turned on, with a fake clock and a stand-in gh."""
    clock = Clock()
    github = GitHub(clock)
    monkeypatch.setattr(wait, "GH_SHARED", True)
    monkeypatch.setattr(wait, "GH_CLOCK", SimpleNamespace(now=clock.now, sleep=clock.sleep))
    monkeypatch.setattr(subprocess, "run", github.run)
    return github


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


def test_4287_every_call_is_logged_by_call_and_how_it_ended(shared, monkeypatch):
    head = {"304": "HTTP/2.0 304 Not Modified\nEtag: W/\"1\"\n\n", "200": "HTTP/2.0 200 OK\nEtag: W/\"2\"\n\n[]"}
    status = ["304"]
    shared.answer = lambda args: subprocess.CompletedProcess(args, 0, head[status[0]] if "-i" in args else "x", "")
    for poll in range(3):
        assert wait.gh_get("repos/acme/demo/issues/comments?since=x", 'W/"1"')[0] == 304
    status[0] = "200"
    assert wait.gh_get("repos/acme/demo/issues/comments?since=x", 'W/"1"')[0] == 200
    wait.gh("issue", "comment", "5", "--repo", "acme/demo", "--body", "x")
    counts = wait.call_counts(0, shared.clock.now() + 1)
    assert counts["total"] == 5 and counts["free"] == 3
    assert counts["by_call"] == {"api repos/acme/demo/issues/comments": {"304": 3, "ok": 1},
                                 "issue comment": {"ok": 1}}
    assert wait.call_name(("api", "-X", "PATCH", "repos/a/b/issues/comments/77", "-f", "body=x")) == \
        "api repos/a/b/issues/comments/N"


def test_4287_a_status_gh_could_not_start_is_logged_as_failed(shared, monkeypatch):
    def refuse(argv, **_):  # what Windows says to a command line over its limit, before gh starts
        raise OSError(206, "The filename or extension is too long")

    monkeypatch.setattr(subprocess, "run", refuse)
    for _ in range(3):
        with pytest.raises(wait.GhError, match="too long"):
            wait.gh("api", "-X", "PATCH", "repos/acme/demo/issues/comments/1", "-f", "body=status")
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


def test_the_github_table_sets_the_read_copies_and_the_wait_and_refuses_a_wrong_key(tmp_path):
    assert wait.github_settings({"github": {"read_ttl": 0, "max_wait": 30}}) == {"read_ttl": 0, "max_wait": 30}
    assert wait.GITHUB["max_wait"] == 30
    for table, message in (({"calls_per_minute": 60}, "has no key 'calls_per_minute'"), ({"max_wait": 0}, "at least 1"),
                           ({"read_ttl": "15"}, "whole number")):
        with pytest.raises(cli.ColonyError, match=message):
            wait.github_settings({"github": table})


def test_colony_refuses_none_of_its_own_calls_below_githubs_limits(shared, monkeypatch):
    """0.18.3 to 0.19.5 split a self-computed hourly share between computers and sessions, and that share, never
    GitHub, refused the founders' own `colony take` and board updates: 132 writes an hour for one computer, against
    GitHub's 500 and a measured peak of 242. Now only a limit GitHub gives is waited out."""
    monkeypatch.setitem(wait.GITHUB, "max_wait", 1)
    status = f"body=**builder-2** status\n\n{wait.STATUS_MARK}{{}} -->"
    for n in range(150):  # well past the old share of calls a minute and writes an hour, inside one minute
        wait.gh("api", "-X", "PATCH", f"repos/acme/demo/issues/comments/{n}", "-f", status)
        wait.gh("issue", "edit", str(n), "--repo", "acme/demo", "--add-assignee", "@me")
        wait.gh("project", "item-edit", "--project-id", "P", "--id", str(n), "--text", "now")
        wait.gh("api", f"repos/acme/demo/issues/{n}")
    assert len(shared.calls) == 600 and shared.clock.now() == 1_000_000.0  # every call went, and none waited
    assert set(wait.read_json(wait.gh_home() / "calls.json", {})) == {"until", "written"}  # no count of calls kept
    assert not (wait.gh_home() / "gate.json").exists() and not (wait.gh_home() / "login.json").exists()


def test_505_the_call_log_says_who_made_each_write(shared, monkeypatch, capsys):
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
    # A thin wrapper, such as board._gh, names the function that called it, never itself.
    board.archive({"project": {"repo": "acme/demo"}}, {"number": 3}, "I40")
    checks._gh_json("api", "repos/acme/demo/commits/abc/check-runs")
    logged = [json.loads(line) for line in (wait.gh_home() / "calls.jsonl").read_text().splitlines()]
    here = f"{__name__}.test_the_call_log_names_the_function_that_asked_for_each_call"
    assert [call["from"] for call in logged] == ["presence.issue_comments", "wait.shared_comments", here,
                                                 "board.archive", here]


def test_calls_made_side_by_side_are_logged_as_the_function_that_asked_and_come_back_in_order(shared):
    def read_cards():
        return wait.side_by_side(lambda n: (wait.gh("issue", "view", str(n), "--repo", "acme/demo"), n)[1], [1, 2, 3])

    assert read_cards() == [1, 2, 3]
    logged = [json.loads(line) for line in (wait.gh_home() / "calls.jsonl").read_text().splitlines()]
    assert len(logged) == 3 and {call["from"] for call in logged} == {f"{__name__}.read_cards"}
    with pytest.raises(cli.ColonyError, match="boom"):  # an error comes back as from the plain loop
        wait.side_by_side(lambda n: (_ for _ in ()).throw(cli.ColonyError("boom")) if n == 2 else n, [1, 2, 3])


def test_an_empty_answer_where_json_is_due_is_asked_again_once_then_an_error_and_never_kept(shared):
    """Windows CI at af99198: reads made side by side were checked against answers that came back empty. Whatever the
    cause, an empty answer is no answer: `json.loads(out or "[]")` read it as no open issues, which passes a
    duplicate by, and a card's board item read as none, which adds it again."""
    answers = iter(["", '[{"number": 7}]'])
    shared.answer = lambda args: subprocess.CompletedProcess(args, 0, next(answers), "")
    assert wait.gh_json("issue", "list", "--repo", "acme/demo") == [{"number": 7}]  # the second ask answered
    assert len(shared.calls) == 2  # the empty answer was not kept as the computer's copy
    shared.answer = lambda args: subprocess.CompletedProcess(args, 0, " \n", "")
    with pytest.raises(wait.GhError, match="answered nothing, twice, where JSON was expected"):
        wait.gh_json("issue", "list", "--repo", "acme/demo", "--state", "open")
    assert len(shared.calls) == 4
    shared.answer = lambda args: subprocess.CompletedProcess(args, 0, "not json", "")
    with pytest.raises(wait.GhError, match="answered no JSON"):
        wait.gh_json("issue", "view", "9", "--repo", "acme/demo")


def test_the_call_log_keeps_every_line_when_calls_end_at_once(shared, monkeypatch):
    """Windows CI at af99198: three reads made side by side left two lines in the call log, since an append there is
    a seek and a write. Every append now holds the log's lock."""
    import threading

    held = []

    class Recording:
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()
            held.append(1)

        def __exit__(self, *exc):
            self.lock.release()

    monkeypatch.setattr(wait, "LOG_LOCK", Recording())
    wait.side_by_side(lambda n: wait.gh("issue", "view", str(n), "--repo", "acme/demo"), range(12))
    logged = (wait.gh_home() / "calls.jsonl").read_text().splitlines()
    assert len(logged) == 12 == len(held) and all(json.loads(line)["call"] == "issue view" for line in logged)


@pytest.mark.parametrize("error, hint", [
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
