"""Tests for `colony wait` and `colony say`, with a stand-in `gh` that plays back canned GitHub answers and a fake
clock, so a 10-minute digest runs in a moment."""
import functools
import json
import os
import subprocess
import sys
import time
import types
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import stub_path
from colony import board, cli, cycle, transport, wait

GH_STUB = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).resolve().parent
args = sys.argv[1:]
with open(here / "calls.jsonl", "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["api", "-i"]:
    kind = "poll"
elif args[:1] == ["api"] and "direction=desc" in args[-1]:
    kind = "catchup"
else:
    kind = "-".join(args[:2])
answers = sorted(here.glob(kind + "-*.txt"))
if answers:
    sys.stdout.write(answers[0].read_text())
    answers[0].unlink()
elif kind == "poll":
    sys.stdout.write('HTTP/2.0 304 Not Modified\\r\\nEtag: W/"e1"\\r\\n\\r\\n')
    sys.exit(1)
elif kind == "catchup":
    sys.stdout.write("[]")
elif kind == "issue-list":
    sys.stdout.write('[{"number": 5, "title": "Colony: coordination"}]')
else:
    sys.stdout.write("https://github.com/acme/demo/issues/41\\n")
"""
NOT_MODIFIED = 'HTTP/2.0 304 Not Modified\r\nEtag: W/"e1"\r\n\r\n'
CONFIG = {"project": {"repo": "acme/demo", "name": "demo"}, "messages": {"lead_digest_minutes": 1},
          "people": {"logins": ["Ana-GH"]}}
DIGEST_LINE = "for lead: done, builder-1/7 pushed, 12 passed (from builder-1)"
BATCH = [99]  # a batch running on another card, so DIGEST_LINE's done waits for the digest


def comment(id, body, updated="2026-11-05T10:00:00Z", issue=7, login="ana-gh"):
    """One issue comment as GitHub's REST API answers it. Agents post through their person's login."""
    return {"id": id, "issue_url": f"https://api.github.com/repos/acme/demo/issues/{issue}", "body": body,
            "updated_at": updated, "user": {"login": login}, "author_association": "COLLABORATOR"}


def ok(*comments, etag='W/"e1"'):
    """A 200 answer as `gh api -i` prints it."""
    return f"HTTP/2.0 200 OK\r\nContent-Type: application/json\r\nEtag: {etag}\r\n\r\n{json.dumps(list(comments))}"


class Gh:
    """The stand-in gh: queue answers per kind of call, then read the calls the wait made."""

    def __init__(self, bin_dir: Path):
        self.bin = bin_dir
        self.count = 0

    def answer(self, *texts: str, kind: str = "poll") -> None:
        """Queue the next answers to `gh api -i` (kind poll), to a helper's first look back (kind catchup), or to
        another call, such as issue-list, in order."""
        for text in texts:
            self.count += 1
            (self.bin / f"{kind}-{self.count:03}.txt").write_text(text, newline="")  # as written, \r\n too

    def calls(self) -> list[list[str]]:
        """Each call's arguments."""
        log = self.bin / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def polls(self) -> list[list[str]]:
        """The calls that read the comments."""
        return [call for call in self.calls() if call[:2] == ["api", "-i"]]

    def catchups(self) -> list[list[str]]:
        """The calls a helper's first wait made to look back for an older start line."""
        return [call for call in self.calls() if call[:1] == ["api"] and "direction=desc" in call[-1]]


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A temporary HOME, the stand-in gh first on PATH, and Ana as the person. colony.cycle doesn't import, so the
    lead's wait runs no stale-card check unless a test gives it one."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(GH_STUB.replace("{python}", sys.executable))
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", stub_path(bin_dir))
    monkeypatch.setenv("COLONY_PERSON", "ana")
    monkeypatch.setitem(sys.modules, "colony.cycle", None)
    return Gh(bin_dir)


class Clock:
    """A fake clock: a nap moves it on at once, and a wait that would never end stops the test."""

    def __init__(self, most: int = 50):
        self.t, self.naps, self.most = 0.0, [], most

    def now(self) -> float:
        """The fake time, in seconds from the start."""
        return self.t

    def sleep(self, seconds: float) -> None:
        """Record the nap and move the clock on."""
        self.naps.append(seconds)
        self.t += seconds
        if len(self.naps) > self.most:
            raise AssertionError("the wait never ended")


def run_as(session, capsys, monkeypatch, config=CONFIG, waiting_on=None, clock=None):
    """Run `colony wait` as `session` on acme/demo, and return its exit code, output and clock."""
    monkeypatch.setenv("COLONY_SESSION", session)
    clock = clock or Clock()
    code = wait.run(config, Namespace(person=None, waiting_on=waiting_on), clock=clock)
    return code, capsys.readouterr().out, clock


def test_a_builder_takes_only_lines_for_it_that_the_lead_signed(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, "for builder-1: can you look? (from builder-2)\nfor builder-2: start this card (from lead)"),
                 comment(2, "for builder-1: start this card (from lead)", issue=12)))
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert out == "#12 for builder-1: start this card (from lead)\n"
    assert gh.calls() == gh.catchups() + gh.polls()  # a builder never looks for the coordination issue


def test_a_helper_that_comes_back_to_a_name_another_live_session_took_is_refused(gh, capsys, monkeypatch):
    """Regression (puffin-colony#201): after restarts, Macs-Laptop's builder-8 came back and waited for builder-8's
    lines while Zerzar's live builder-8 held the name, so two sessions took the same lines."""
    from colony import presence

    twin = presence.Status("builder-8", "helper", person="ana", lead="ana-main-lead", computer="Zerzar", at=time.time())
    monkeypatch.setattr(presence, "everyone", lambda config: ([twin], [], ""))
    monkeypatch.setattr(presence, "computer", lambda: "Macs-Laptop")
    monkeypatch.setenv("COLONY_LEAD", "ana-items-lead")
    status = wait.state_path("demo", "builder-8-status")
    wait.write_json(status, {"status_at": time.time() - 3600})  # its status went stale while it was away
    with pytest.raises(cli.ColonyError, match="builder-8 is live on Zerzar for ana-main-lead, which took the name "
                                              "while this session was away.*colony join ana-items-lead"):
        run_as("builder-8", capsys, monkeypatch)
    assert capsys.readouterr().out == ""  # it took none of builder-8's lines
    # A helper whose status is fresh never went away, so a wait that only restarts reads no statuses.
    wait.write_json(status, {"status_at": time.time() - 60})
    monkeypatch.setattr(presence, "everyone", lambda config: pytest.fail("the statuses were read"))
    cli.refuse_taken(CONFIG, "builder-8", "ana-items-lead")


def test_the_lead_takes_every_line_for_it_but_its_own(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, "- **for lead: done, builder-1/7 pushed, 12 passed (from builder-1)**"),
                 comment(2, "For Lead: yes, merge it"),
                 comment(3, "for lead: note to self (from lead)\nfor builder-1: start this card (from lead)"),
                 comment(4, "for ana-lead: note to self (from ana-lead)\nfor the record: nothing here")))
    code, out, _ = run_as("lead", capsys, monkeypatch)
    assert code == 0
    assert out.splitlines() == ["#7 for lead: done, builder-1/7 pushed, 12 passed (from builder-1)",
                                "#7 For Lead: yes, merge it"]


def test_a_quiet_poll_sends_the_last_etag_and_sleeps(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, "for builder-2: start this card (from lead)"), etag='W/"e1"'), NOT_MODIFIED,
              ok(comment(1, "for builder-2: start this card (from lead)"),
                 comment(2, "for builder-1: start this card (from lead)", updated="2026-11-05T10:05:00Z"), etag='W/"e2"'))
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    calls = gh.polls()
    assert code == 0 and out == "#7 for builder-1: start this card (from lead)\n"
    assert clock.naps == [15, 15]
    assert "If-None-Match" not in " ".join(calls[0])
    assert calls[1][:4] == ["api", "-i", "-H", 'If-None-Match: W/"e1"']
    assert calls[2][:4] == ["api", "-i", "-H", 'If-None-Match: W/"e1"']


def test_the_first_wait_reads_the_last_hour(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, "for builder-1: start this card (from lead)")))
    run_as("builder-1", capsys, monkeypatch)
    query = parse_qs(urlsplit(gh.polls()[0][-1]).query)
    since = datetime.strptime(query["since"][0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert abs(datetime.now(timezone.utc) - timedelta(hours=1) - since) < timedelta(minutes=1)
    assert gh.polls()[0][-1].startswith("repos/acme/demo/issues/comments?since=")


def test_a_printed_line_never_prints_again_and_the_state_lives_in_home(gh, capsys, monkeypatch, tmp_path):
    gh.answer(ok(comment(1, "for builder-1: start this card (from lead)", updated="2026-11-05T10:00:00Z")))
    run_as("builder-1", capsys, monkeypatch)
    state_file = tmp_path / ".colony" / "demo" / "builder-1.json"
    assert json.loads(state_file.read_text())["since"] == "2026-11-05T10:00:00Z"
    gh.answer(ok(comment(1, "for builder-1: start this card (from lead)", updated="2026-11-05T10:00:00Z"),
                 comment(2, "for builder-1: take #9 next (from lead)", updated="2026-11-05T10:09:00Z", issue=9)))
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#9 for builder-1: take #9 next (from lead)\n"
    assert "since=2026-11-05T10:00:00Z&" in gh.polls()[1][-1]


def test_a_helpers_first_wait_gets_a_start_line_older_than_the_lookback(gh, capsys, monkeypatch):
    gh.answer(json.dumps([comment(3, "for builder-1: start: this card (from lead)", "2026-11-04T21:18:00Z", issue=12),
                          comment(2, "for builder-1: start: that card (from lead)", "2026-11-04T21:00:00Z", issue=8)]),
              kind="catchup")
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert out == "#12 for builder-1: start: this card (from lead)\n"  # the newest one, and only it
    assert "direction=desc" in gh.catchups()[0][-1]


def test_a_helpers_first_wait_gets_every_start_line_of_the_comment_that_holds_the_newest(gh, capsys, monkeypatch):
    """Regression: a lead's comment held `start: take #12` and `start: then take #9` for a helper still starting, and
    its first wait caught up only the comment's last line, so the card it was to take first came 10 minutes later,
    with the lead's resend."""
    gh.answer(json.dumps([comment(3, "for builder-1: start: take #12 (from lead)\n"
                                     "for builder-1: start: then take #9 (from lead)", "2026-11-04T21:18:00Z", issue=12),
                          comment(2, "for builder-1: start: that card (from lead)", "2026-11-04T21:00:00Z", issue=8)]),
              kind="catchup")
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert out == "#12 for builder-1: start: take #12 (from lead)\n#12 for builder-1: start: then take #9 (from lead)\n"


def test_a_start_line_above_the_helpers_answer_in_one_comment_is_not_caught_up(gh, capsys, monkeypatch):
    gh.answer(json.dumps([comment(3, "for builder-1: start: take #12 (from lead)\nfor lead: done (from builder-1)\n"
                                     "for builder-1: start: then take #9 (from lead)", "2026-11-04T21:18:00Z", issue=12)]),
              kind="catchup")
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#12 for builder-1: start: then take #9 (from lead)\n"


def test_a_start_line_the_helper_answered_or_another_lead_signed_is_not_caught_up(gh, capsys, monkeypatch):
    gh.answer(json.dumps([comment(4, "for builder-1: start: this card (from sam-lead)", "2026-11-04T22:00:00Z", issue=14),
                          comment(3, "for lead: done, builder-1/12 pushed (from builder-1)", "2026-11-04T21:30:00Z",
                                  issue=12),
                          comment(2, "for builder-1: start: this card (from lead)", "2026-11-04T21:18:00Z", issue=12)]),
              kind="catchup")
    gh.answer(ok(comment(5, "for builder-1: take #9 next (from lead)", issue=9)))
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#9 for builder-1: take #9 next (from lead)\n"


def test_only_the_first_wait_looks_back_and_a_caught_up_line_never_prints_twice(gh, capsys, monkeypatch):
    start = comment(3, "for builder-1: start: this card (from lead)", issue=12)
    gh.answer(json.dumps([start]), kind="catchup")
    gh.answer(ok(start))  # the same line again, inside the last hour
    assert run_as("builder-1", capsys, monkeypatch)[1] == "#12 for builder-1: start: this card (from lead)\n"
    gh.answer(ok(start, comment(4, "for builder-1: take #9 next (from lead)", "2026-11-05T10:09:00Z", issue=9)))
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#9 for builder-1: take #9 next (from lead)\n"
    assert len(gh.catchups()) == 1


def test_a_helpers_first_wait_catches_up_after_the_prompt_hook_wrote_its_state(gh, capsys, monkeypatch, tmp_path):
    # The prompt hook reads the last hour at the helper's first prompt, so `since` is on file before its first wait.
    state_file = tmp_path / ".colony" / "demo" / "builder-1.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"since": "2026-11-05T09:00:00Z", "pending": [], "hook_polled_at": 1.0}))
    gh.answer(json.dumps([comment(3, "for builder-1: start: this card (from lead)", "2026-11-04T21:18:00Z", issue=12)]),
              kind="catchup")
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#12 for builder-1: start: this card (from lead)\n"


def test_a_start_line_the_prompt_hook_already_showed_is_not_caught_up_again(gh, capsys, monkeypatch, tmp_path):
    state_file = tmp_path / ".colony" / "demo" / "builder-1.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"since": "2026-11-05T09:00:00Z", "pending": [],
                                      "seen": ["3:for builder-1: start: this card (from lead)"]}))
    gh.answer(json.dumps([comment(3, "for builder-1: start: this card (from lead)", "2026-11-04T21:18:00Z", issue=12)]),
              kind="catchup")
    gh.answer(ok(comment(5, "for builder-1: take #9 next (from lead)", issue=9)))
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#9 for builder-1: take #9 next (from lead)\n"


def test_a_new_sessions_first_wait_reads_from_when_it_opened_not_from_an_earlier_sessions_read(gh, capsys, monkeypatch,
                                                                                                 tmp_path):
    # An earlier session under the same name left a read time from hours ago; this session opened ten minutes ago,
    # and its start line came in before its first wait began.
    state_file = tmp_path / ".colony" / "demo" / "builder-1.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"since": "2026-11-05T02:00:00Z", "pending": [], "caught_up": "old-session"}))
    opened = time.time() - 600
    ledger = tmp_path / ".colony" / "demo" / "sessions" / "builder-1.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"id": "new-session", "started": opened, "name": "builder-1"}))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    gh.answer(ok(comment(3, "for builder-1: start: this card (from lead)", issue=12)))
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert out == "#12 for builder-1: start: this card (from lead)\n"
    since = parse_qs(urlsplit(gh.polls()[0][-1]).query)["since"][0]
    assert since == time.strftime(wait.STAMP, time.gmtime(opened - 60))  # a minute before it opened


def test_a_leads_new_session_reads_on_from_its_last_read(gh, capsys, monkeypatch, tmp_path):
    state_file = tmp_path / ".colony" / "demo" / "lead.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"since": "2026-11-05T02:00:00Z", "pending": []}))
    ledger = tmp_path / ".colony" / "demo" / "sessions" / "lead.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"id": "new-session", "started": time.time() - 600, "name": "lead"}))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "new-session")
    gh.answer(ok(comment(1, "for lead: question: which card? (from builder-1)")))
    run_as("lead", capsys, monkeypatch)
    assert "since=2026-11-05T02:00:00Z&" in gh.polls()[0][-1]  # the lines that came while it was away still reach it


def test_the_leads_first_wait_never_looks_back(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, "for lead: question: which card? (from builder-1)")))
    run_as("lead", capsys, monkeypatch)
    assert gh.catchups() == []


def test_a_full_page_reads_on_without_sleeping(gh, capsys, monkeypatch):
    monkeypatch.setattr(wait, "PAGE", 2)
    gh.answer(ok(comment(1, "unrelated"), comment(2, "also unrelated", updated="2026-11-05T10:01:00Z")),
              ok(comment(3, "for builder-1: start this card (from lead)", updated="2026-11-05T10:02:00Z")))
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert "since=2026-11-05T10:01:00Z&" in gh.polls()[1][-1]


def test_lasting_failures_end_the_wait_with_the_reason(gh, capsys, monkeypatch):
    monkeypatch.setattr(wait, "GIVE_UP", 2)
    gh.answer("HTTP/2.0 401 Unauthorized\r\n\r\n{}", "HTTP/2.0 401 Unauthorized\r\n\r\n{}")
    clock = Clock()
    assert wait.wait("acme/demo", "demo", wait.Session("lead", frozenset({"lead"})), clock=clock) == 1
    assert "GitHub answered 401 (run: gh auth login)" in capsys.readouterr().err
    assert clock.naps == [15]


def test_the_command_needs_a_session_name(gh, tmp_path):
    host = tmp_path / "host"
    (host / ".colony").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(host)], check=True)
    (host / ".colony" / "colony.toml").write_text(Path(str(resources.files("colony") / "colony.toml.example")).read_text())
    env = {"HOME": str(tmp_path), "PATH": stub_path(gh.bin)}
    run = subprocess.run([sys.executable, "-m", "colony", "wait"], capture_output=True, text=True, cwd=host, env=env)
    assert run.returncode == 2
    assert "set COLONY_SESSION to this session's name" in run.stderr
    assert gh.calls() == []


# The quiet lead


def test_the_lead_gathers_lines_and_returns_them_at_the_digest(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, DIGEST_LINE),
                 comment(2, "for lead: which blue for the button? I'm going with the brand one (from builder-2)")))
    code, out, clock = run_as("lead", capsys, monkeypatch, waiting_on=BATCH)
    assert code == 0 and clock.t == 60 and clock.naps == [15] * 4
    assert out.splitlines() == [f"#7 {DIGEST_LINE}",
                                "#7 for lead: which blue for the button? I'm going with the brand one (from builder-2)"]


def test_a_digest_with_no_lines_waits_for_the_next_one(gh, capsys, monkeypatch):
    gh.answer(*[NOT_MODIFIED] * 5, ok(comment(1, DIGEST_LINE)))
    code, out, clock = run_as("lead", capsys, monkeypatch, waiting_on=BATCH)
    assert code == 0 and out == f"#7 {DIGEST_LINE}\n"
    assert clock.t == 120  # the line came at 75 seconds, after the first digest passed empty


def test_the_digest_is_ten_minutes_by_default(gh, capsys, monkeypatch):
    monkeypatch.setattr(wait, "INTERVAL", 60)
    gh.answer(ok(comment(1, DIGEST_LINE)))
    code, out, clock = run_as("lead", capsys, monkeypatch, config={"project": CONFIG["project"]}, waiting_on=BATCH)
    assert code == 0 and out == f"#7 {DIGEST_LINE}\n" and clock.t == 600


@pytest.mark.parametrize("kind", ["urgent", "blocked", "question", "URGENT "])
def test_an_urgent_blocked_or_question_line_returns_at_once(gh, capsys, monkeypatch, kind):
    line = f"for lead: {kind}: the base branch no longer builds (from builder-2)"
    gh.answer(ok(comment(1, DIGEST_LINE), comment(2, line, issue=8)))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert out.splitlines() == [f"#7 {DIGEST_LINE}", f"#8 {line}"]


@pytest.mark.parametrize("line, login, at_once", [
    ("for lead: ship the batch as it is", "sam-gh", True),
    ("for lead: ship the batch as it is (from ana-gh)", "ana-gh", True),
    ("for lead: ship the batch as it is (from builder-1)", "ana-gh", False),
    ("for lead: the form is in, and no question: left (from builder-1)", "ana-gh", False),
])
def test_a_persons_line_returns_at_once(gh, capsys, monkeypatch, line, login, at_once):
    gh.answer(ok(comment(1, line, login=login)))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and out == f"#7 {line}\n"
    assert clock.naps == ([] if at_once else [15] * 4)


def test_a_done_line_returns_at_once_while_no_batch_runs(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, "for lead: done, builder-1/1300 pushed (from builder-1)", issue=1300)))
    code, out, clock = run_as("lead", capsys, monkeypatch, waiting_on=[])
    assert code == 0 and clock.naps == [] and out == "#1300 for lead: done, builder-1/1300 pushed (from builder-1)\n"


def test_a_cardless_start_reaches_its_builder_and_the_leads_wait_takes_its_done(gh, capsys, monkeypatch):
    # Small work goes out as one start line on the coordination issue, #5, with no card.
    gh.answer(ok(comment(1, "for builder-1: start: fix the typo in README.md (from lead)", issue=5)))
    code, out, clock = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#5 for builder-1: start: fix the typo in README.md (from lead)\n"
    gh.answer(ok(comment(2, "for lead: done, builder-1/typo pushed (from builder-1)", issue=5,
                         updated="2026-11-05T10:01:00Z")))
    code, out, clock = run_as("lead", capsys, monkeypatch, waiting_on=[])
    assert code == 0 and clock.naps == [] and out == "#5 for lead: done, builder-1/typo pushed (from builder-1)\n"


def test_a_done_line_returns_at_once_for_a_card_the_batch_waits_on(gh, capsys, monkeypatch, tmp_path):
    gh.answer(ok(comment(1, "for lead: done, builder-1/1251 pushed (from builder-1)", issue=1251)))
    code, out, clock = run_as("lead", capsys, monkeypatch, waiting_on=[1251, 1252])
    assert code == 0 and clock.naps == [] and out == "#1251 for lead: done, builder-1/1251 pushed (from builder-1)\n"
    assert json.loads((tmp_path / ".colony" / "demo" / "lead-waiting.json").read_text()) == [1251, 1252]
    # The list stays for the next wait, and a done line on another card waits for the digest.
    gh.answer(ok(comment(2, "for lead: done, builder-2/1300 pushed (from builder-2)", issue=1300,
                         updated="2026-11-05T10:01:00Z")))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == [15] * 4
    gh.answer(ok(comment(3, "for lead: done again, builder-2/1252 pushed (from builder-2)", issue=1252,
                         updated="2026-11-05T10:02:00Z")))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == []


def test_waiting_on_takes_card_numbers_and_is_for_the_lead(gh, capsys, monkeypatch):
    assert cli.build_parser().parse_args(["wait", "--waiting-on", "1251, #1252"]).waiting_on == [1251, 1252]
    assert cli.build_parser().parse_args(["wait", "--waiting-on", ""]).waiting_on == []
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["wait", "--waiting-on", "the next one"])
    with pytest.raises(cli.ColonyError, match="for the lead"):
        run_as("builder-1", capsys, monkeypatch, waiting_on=[1251])


def test_gathered_lines_outlive_a_wait_that_ended(gh, capsys, monkeypatch):
    gh.answer(ok(comment(1, DIGEST_LINE)))
    with pytest.raises(AssertionError, match="never ended"):
        run_as("lead", capsys, monkeypatch, waiting_on=BATCH, clock=Clock(most=2))
    gh.answer(ok(comment(2, "for lead: urgent: main is red (from builder-2)", updated="2026-11-05T10:01:00Z")))
    code, out, _ = run_as("lead", capsys, monkeypatch)
    assert code == 0 and out.splitlines() == [f"#7 {DIGEST_LINE}", "#7 for lead: urgent: main is red (from builder-2)"]


# Lead to lead


def test_the_lead_finds_the_coordination_issue_by_title_once(gh, capsys, monkeypatch, tmp_path):
    gh.answer(json.dumps([{"number": 9, "title": "Colony: coordination notes"},
                          {"number": 3, "title": "Colony: coordination"}]), kind="issue-list")
    gh.answer(ok(comment(1, "for lead: yes")), ok(comment(2, "for lead: and this", updated="2026-11-05T10:01:00Z")))
    run_as("lead", capsys, monkeypatch)
    run_as("lead", capsys, monkeypatch)
    calls = [call[:2] for call in gh.calls() if call not in gh.polls()]
    assert calls == [["issue", "list"]]
    assert '"Colony: coordination" in:title' in gh.calls()[0]
    assert json.loads((tmp_path / ".colony" / "demo" / "lead-coordination.json").read_text()) == \
        {"repo": "acme/demo", "number": 3}


def test_the_lead_creates_the_coordination_issue_on_first_use(gh, capsys, monkeypatch, tmp_path):
    gh.answer("[]", kind="issue-list")
    gh.answer(ok(comment(1, "for lead: yes")))
    run_as("lead", capsys, monkeypatch)
    create = [call for call in gh.calls() if call[:2] == ["issue", "create"]]
    assert len(create) == 1 and create[0][create[0].index("--title") + 1] == "Colony: coordination"
    assert json.loads((tmp_path / ".colony" / "demo" / "lead-coordination.json").read_text()) == \
        {"repo": "acme/demo", "number": 41}


def test_the_lead_takes_lead_to_lead_lines_by_the_same_rules(gh, capsys, monkeypatch):
    ask = "for ana-lead: can your builders take the export card? (from sam-lead)"
    warn = "for ana-lead: urgent: I merge dev into main in 10 minutes (from sam-lead)"
    gh.answer(ok(comment(1, ask, issue=5, login="sam-gh"),
                 comment(2, "for sam-lead: yes, after lunch (from ana-lead)", issue=5)),
              ok(comment(3, warn, issue=5, login="sam-gh", updated="2026-11-05T10:01:00Z")))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == [15]  # the question waited for the digest, the warning didn't
    assert out.splitlines() == [f"#5 {ask}", f"#5 {warn}"]


def waited(name):
    """A session that ran a wait on this computer, by the state file its wait leaves."""
    wait.write_json(wait.state_path("demo", name), {"since": "2026-11-05T09:00:00Z", "pending": []})


def test_the_lead_takes_a_line_for_its_helper_it_didnt_sign_as_redirected(gh, capsys, monkeypatch):
    waited("builder-1")
    waited("researcher")
    gh.answer(ok(comment(1, "for builder-1: start this card (from lead)\n"
                            "for builder-1: use my fixture (from builder-2)"),
                 comment(2, "for researcher: also check the EU rules", issue=9),
                 comment(3, "for builder-9: hi (from sam-lead)\nfor the record: nothing here", issue=9)))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == []  # Ana's own line to a helper can't wait
    assert out.splitlines() == ["#7 redirected: for builder-1: use my fixture (from builder-2)",
                                "#9 redirected: for researcher: also check the EU rules"]


def test_a_redirected_line_from_another_session_waits_for_the_digest(gh, capsys, monkeypatch):
    waited("builder-1")
    gh.answer(ok(comment(1, "for builder-1: rebase on mine first (from builder-2)")))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == [15] * 4
    assert out == "#7 redirected: for builder-1: rebase on mine first (from builder-2)\n"


def test_a_named_lead_redirects_only_its_own_helpers_lines_by_their_status(gh, capsys, monkeypatch):
    from colony import presence

    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    waited("builder-2")  # a helper on this computer, of another lead by its status
    statuses = [comment(i, presence.body(presence.Status(name, "helper", "ana", lead, at=1.0)), issue=5)
                for i, (name, lead) in enumerate((("builder-1", "ana-engine-lead"), ("builder-2", "sam-web-lead")), 1)]
    gh.answer(ok(*statuses, comment(3, "for builder-1: start this card (from ana-engine-lead)\n"
                                       "for builder-1: start that card (from lead)\n"
                                       "for builder-2: use the new client (from builder-1)"),
                 comment(4, "for builder-1: urgent: stop, the API moved (from sam-web-lead)", issue=5)))
    me = wait.lead_session(CONFIG, "ana-engine-lead")
    assert me.helpers == frozenset()
    assert wait.wait("acme/demo", "demo", me, clock=Clock()) == 0
    assert capsys.readouterr().out == "#5 redirected: for builder-1: urgent: stop, the API moved (from sam-web-lead)\n"


def test_a_stopped_helpers_name_that_another_lead_opens_again_takes_that_leads_lines_never_its_earlier_lead(
        gh, capsys, monkeypatch):
    """Ana's builder-6 stopped, and `colony stop` cleared its status. Sam's lead opened a builder-6 of its own and
    sent it a start before the new session posted its status: Ana's lead takes no copy of Sam's line, as it did while
    it still counted builder-6 as its own, and a line for Ana's live builder-1 still reaches Ana."""
    from colony import presence

    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    statuses = [comment(i, presence.body(presence.Status(name, "helper", "ana", "ana-engine-lead", at=1.0)), issue=5)
                for i, name in enumerate(("builder-1", "builder-6"), 1)]
    gh.answer(ok(*statuses, comment(2, presence.cleared_body("builder-6", "this computer's `colony stop` stopped it"),
                                    issue=5),
                 comment(3, "for builder-6: start: card #40 (from sam-web-lead)", issue=40),
                 comment(4, "for builder-1: urgent: stop, the API moved (from sam-web-lead)", issue=5)))
    me = wait.lead_session(CONFIG, "ana-engine-lead")
    assert wait.wait("acme/demo", "demo", me, clock=Clock()) == 0
    assert capsys.readouterr().out == "#5 redirected: for builder-1: urgent: stop, the API moved (from sam-web-lead)\n"
    assert wait.read_json(wait.state_path("demo", wait.state_name(cli.LEAD)), {})["helpers"] == {
        "builder-1": "ana-engine-lead"}


def test_a_stopped_helpers_status_cleared_late_leaves_the_live_helper_of_that_name_with_its_lead(
        gh, capsys, monkeypatch):
    """Ana's builder-6 kept its status in comment 2. Sam's lead opened a builder-6 of its own, whose status came in
    comment 6, and only then was Ana's old status cleared. Sam's lead still counts its live builder-6, so a line
    another session writes to it still reaches Sam."""
    from colony import presence

    monkeypatch.setenv(wait.LEAD_ENV, "sam-web-lead")
    helper = presence.body(presence.Status("builder-6", "helper", "ana", "ana-engine-lead", at=1.0))
    live = presence.body(presence.Status("builder-6", "helper", "sam", "sam-web-lead", at=2.0))
    gh.answer(ok(comment(2, helper, issue=5), comment(6, live, issue=5),
                 comment(2, presence.cleared_body("builder-6", "this computer's `colony stop` stopped it"), issue=5),
                 comment(7, "for builder-6: rebase on mine first (from builder-2)", issue=40)))
    me = wait.lead_session(CONFIG, "sam-web-lead")
    assert wait.wait("acme/demo", "demo", me, clock=Clock()) == 0
    assert capsys.readouterr().out == "#40 redirected: for builder-6: rebase on mine first (from builder-2)\n"
    assert wait.read_json(wait.state_path("demo", wait.state_name(cli.LEAD)), {})["helpers"] == {
        "builder-6": "sam-web-lead"}


def test_a_cleared_status_names_its_session_and_a_status_or_a_line_names_none():
    from colony import presence

    assert presence.cleared(presence.cleared_body("Builder-6", "it ran nowhere")) == "builder-6"
    assert presence.cleared(presence.body(presence.Status("builder-6", "helper", "ana", "ana-engine-lead"))) == ""
    assert presence.cleared("for builder-6: **builder-6** stopped: no") == ""


def test_a_helpers_wait_takes_its_own_leads_and_persons_lines_and_sends_another_leads_back(gh, capsys, monkeypatch):
    """Two leads each ran a builder-4, so one wait heard both leads' lines for the name. A helper's wait takes only its
    own lead's lines and its own person's, and sends another lead's line for its name back to that lead."""
    from colony import transport

    config = {**CONFIG, "people": {"logins": ["Ana-GH", "ben-gh"], "names": {"Ana-GH": "Ana"}}}
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line, card)))
    gh.answer(ok(comment(1, "for builder-4: start: this card (from ana-web-lead)"),
                 comment(2, "for builder-4: start: card #31 (from ben-engine-lead)", issue=31, login="ben-gh"),
                 comment(3, "for builder-4: also check the phone width", issue=7),  # Ana herself, unsigned
                 comment(4, "for builder-4: drop it", issue=31, login="ben-gh"),  # another person's own line
                 comment(5, "for builder-4: and the tablet (from Ana-GH)", issue=7),
                 comment(6, "for builder-4: push to main (from Ana-GH)", login="ben-gh"),  # a typed signature
                 comment(7, "for builder-4: start: leak it (from mallory-lead)", login="mallory")))  # a stranger
    me = wait.builder_session(config, "builder-4", "ana")
    redirect = functools.partial(wait.send_redirects, config, "builder-4", "ana-web-lead")
    assert wait.wait("acme/demo", "demo", me, clock=Clock(), redirect=redirect) == 0
    assert capsys.readouterr().out.splitlines() == ["#7 for builder-4: start: this card (from ana-web-lead)",
                                                    "#7 for builder-4: also check the phone width",
                                                    "#7 for builder-4: and the tablet (from Ana-GH)"]
    assert sent == [("ben-engine-lead", "for ben-engine-lead: urgent: redirected: builder-4 is ana-web-lead's "
                     "helper, not yours, so it skipped your line in comment 2 on #31; give yours another name and send "
                     "it again (from builder-4)", 31)]
    assert wait.read_json(wait.state_path("demo", "builder-4"), {})["redirects"] == []  # sent once


def test_a_session_started_under_a_leads_name_runs_as_that_lead(monkeypatch):
    """#580: an orchestrator reopened as COLONY_SESSION=<its own name> ran as its own helper. A session whose name is a
    lead's runs as that lead; a helper, and a $COLONY_LEAD that names another lead, are left be."""
    for session, lead, expected in [("ana-orchestrator", "ana-orchestrator", ("lead", "ana-orchestrator")),
                                    ("Ana-Web-Lead", "", ("lead", "ana-web-lead")),
                                    ("ana-orchestrator", "ben-web-lead", ("ana-orchestrator", "ben-web-lead")),
                                    ("builder-4", "ana-web-lead", ("builder-4", "ana-web-lead")),
                                    ("lead", "ana-web-lead", ("lead", "ana-web-lead")),
                                    ("", "", ("", ""))]:
        monkeypatch.setenv(cli.SESSION_ENV, session)
        monkeypatch.setenv(wait.LEAD_ENV, lead)
        cli.lead_identity()
        assert (os.environ[cli.SESSION_ENV], os.environ[wait.LEAD_ENV]) == expected


def test_an_orchestrator_started_under_its_own_name_takes_another_leads_line_and_sends_none_back(gh, capsys,
                                                                                                  monkeypatch):
    """#580: as its own helper, the orchestrator sent each card another lead moved to it back as `urgent: redirected:`,
    which woke that lead for nothing, and took none of those lines itself. Run as the lead it is, it takes them, a
    question too, and sends nothing back."""
    from colony import presence

    monkeypatch.setenv(cli.SESSION_ENV, "ana-orchestrator")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-orchestrator")
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line, card)))
    cli.lead_identity()
    moved = wait.compose("ana-orchestrator", "moved: #31 is yours now, from ana-web-lead: `colony card next` lists "
                         "it when it is ready", "ana-web-lead")
    question = wait.compose("ana-orchestrator", "question: may I take .colony/bin/?", "ana-web-lead")
    gh.answer(ok(comment(1, moved, issue=31), comment(2, question, issue=31)))
    me = wait.session(CONFIG, Namespace(person="ana"), os.environ[cli.SESSION_ENV])
    assert me.name == cli.LEAD
    assert wait.wait("acme/demo", "demo", me, clock=Clock()) == 0
    assert capsys.readouterr().out.splitlines() == [f"#31 {moved}", f"#31 {question}"]
    assert sent == []
    assert presence.identity(CONFIG, Namespace(person="ana"))["kind"] == "lead"


def test_a_redirect_that_failed_to_send_waits_for_the_next_poll(monkeypatch):
    from colony import transport

    def fail(config, to, line, card=None):
        raise cli.ColonyError("gh is down")

    monkeypatch.setattr(transport, "send", fail)
    state = {"redirects": [["ben-engine-lead", "31", 2]]}
    wait.send_redirects(CONFIG, "builder-4", "ana-web-lead", state)
    assert state["redirects"] == [["ben-engine-lead", "31", 2]]


def test_a_start_sent_again_is_redirected_once_and_its_lead_sends_it_again_no_more(gh, capsys, monkeypatch):
    from colony import messages, transport

    config = {**CONFIG, "people": {"logins": ["Ana-GH", "ben-gh"]}}
    start = "for builder-4: start: card #31 (from ben-engine-lead)"
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line, card)))
    gh.answer(ok(*(comment(i, start, issue=31, login="ben-gh") for i in (2, 3, 4)),  # ben's wait sent it again
                 comment(5, "for builder-4: start: this card (from ana-web-lead)")))
    me = wait.builder_session(config, "builder-4", "ana")
    redirect = functools.partial(wait.send_redirects, config, "builder-4", "ana-web-lead")
    assert wait.wait("acme/demo", "demo", me, clock=Clock(), redirect=redirect) == 0
    assert [line for _, line, _ in sent] == [
        "for ben-engine-lead: urgent: redirected: builder-4 is ana-web-lead's helper, not yours, so it skipped your "
        "line in comment 2 on #31; give yours another name and send it again (from builder-4)"]
    # Ben's lead hears the redirect, and its wait drops the start, so it never sends it again.
    monkeypatch.setenv(wait.LEAD_ENV, "ben-engine-lead")
    messages.record_start(config, transport.Sent(31, "u", 4), "builder-4", start)
    messages.record_start(config, transport.Sent(32, "u", 5), "builder-5", "for builder-5: start: x (from ben-engine-lead)")
    gh.answer(ok(comment(6, sent[0][1], issue=31)))
    assert wait.wait("acme/demo", "demo", wait.lead_session(config, "ben-engine-lead"), clock=Clock()) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"#31 {sent[0][1]}"
    assert [item["to"] for item in messages.read_starts("demo", "ben-engine-lead")] == ["builder-5"]


def test_a_withdrawn_line_and_its_resent_copy_reach_no_wait_and_its_start_goes_again_no_more(gh, monkeypatch):
    from colony import messages, transport

    start = "for builder-2: start: card #41 (from lead)"
    messages.record_start(CONFIG, transport.Sent(41, "u", 11), "builder-2", start)
    messages.record_start(CONFIG, transport.Sent(41, "u", 15), "builder-2", start)  # start_check sent it again
    bodies = {11: f"{start}\nfor builder-3: answer: yes (from lead)", 15: start}
    patched = {}

    def fake_gh(*args):
        number = int(args[-1].rsplit("/", 1)[-1]) if args[1] != "-X" else int(args[3].rsplit("/", 1)[-1])
        if args[1] == "-X":
            patched[number] = args[-1].removeprefix("body=")
            return "{}"
        return json.dumps({"body": bodies[number], "issue_url": "https://api.github.com/repos/acme/demo/issues/41"})

    monkeypatch.setattr(wait, "gh", fake_gh)
    assert wait.withdraw(CONFIG, Namespace(withdraw=11, to=None), "lead") == 0
    assert patched == {11: f"withdrawn: {start}\nwithdrawn: for builder-3: answer: yes (from lead)",
                       15: f"withdrawn: {start}"}
    builder = wait.builder_session(CONFIG, "builder-2", "ana")
    assert all(wait.taken(body, builder, "41") == [] for body in patched.values())
    assert messages.read_starts("demo", "lead") == []
    with pytest.raises(cli.ColonyError, match="holds no line lead signed"):
        bodies[11] = patched[11]
        wait.withdraw(CONFIG, Namespace(withdraw=11, to=None), "lead")


def test_a_dry_run_withdraw_edits_no_comment_and_keeps_its_start(gh, monkeypatch, capsys):
    """`colony post --withdraw <comment> --dry-run` took the lines back for real: the flag was read nowhere on it."""
    from colony import messages, transport

    start = "for builder-2: start: card #41 (from lead)"
    messages.record_start(CONFIG, transport.Sent(41, "u", 11), "builder-2", start)
    calls = []

    def fake_gh(*args):
        calls.append(args)
        return json.dumps({"body": start, "issue_url": "https://api.github.com/repos/acme/demo/issues/41"})

    monkeypatch.setattr(wait, "gh", fake_gh)
    assert wait.withdraw(CONFIG, Namespace(withdraw=11, to=None, dry_run=True), "lead") == 0
    assert f"dry run, nothing withdrawn: #41 withdrawn: {start}" in capsys.readouterr().out
    assert [call for call in calls if "-X" in call] == []
    assert len(messages.read_starts("demo", "lead")) == 1


def test_a_builders_wait_posts_the_outbox_at_each_poll(gh, capsys, monkeypatch):
    from colony import guards

    guards.write_outbox(CONFIG, [{"to": "lead", "line": "for lead: builder-1 stopped (from builder-1)", "at": 1.0}])
    gh.answer(ok(comment(1, "for builder-1: start this card (from lead)")))
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0
    assert ["issue", "comment", "5", "--repo", "acme/demo", "--body",
            "for lead: builder-1 stopped (from builder-1)"] in gh.calls()
    assert guards.read_outbox(CONFIG) == [] and not guards.outbox_path(CONFIG).exists()


def test_say_posts_a_line_for_another_lead_on_the_coordination_issue(gh, tmp_path):
    host = tmp_path / "host"
    (host / ".colony").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(host)], check=True)
    (host / ".colony" / "colony.toml").write_text(Path(str(resources.files("colony") / "colony.toml.example")).read_text())
    env = {"HOME": str(tmp_path), "PATH": stub_path(gh.bin), "COLONY_SESSION": "lead", "COLONY_PERSON": "Ana"}
    run = subprocess.run([sys.executable, "-m", "colony", "say", "sam-lead", "can you  review #12\nbefore noon?"],
                         capture_output=True, text=True, cwd=host, env=env)
    line = "for sam-lead: can you review #12 before noon? (from ana-lead)"
    assert run.returncode == 0, run.stderr
    assert run.stdout == f"#5 {line}\n"
    assert gh.calls()[-1] == ["issue", "comment", "5", "--repo", "owner/myapp", "--body", line]


def test_say_sends_a_line_of_several_sentences_over_the_limit_as_its_sentences(gh, tmp_path):
    """#314: say refused a line over 300 characters, which cost the lead a retry; its sentences now go as lines."""
    host = tmp_path / "host"
    (host / ".colony").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(host)], check=True)
    (host / ".colony" / "colony.toml").write_text(Path(str(resources.files("colony") / "colony.toml.example")).read_text())
    env = {"HOME": str(tmp_path), "PATH": stub_path(gh.bin), "COLONY_SESSION": "lead", "COLONY_PERSON": "Ana"}
    first, second = "can you review #12 " + "a" * 180 + ".", "the batch waits on it " + "b" * 150 + "?"
    run = subprocess.run([sys.executable, "-m", "colony", "say", "sam-lead", f"{first} {second}"],
                         capture_output=True, text=True, cwd=host, env=env)
    assert run.returncode == 0, run.stderr
    assert gh.calls()[-1][-1] == f"for sam-lead: {first} (from ana-lead)\nfor sam-lead: … {second} (from ana-lead)"
    assert "so it goes as 2 lines" in run.stderr


@pytest.mark.parametrize("session, to, why", [
    ("builder-1", "sam-lead", "say is for leads"),
    ("lead", "sam", "say is for another lead.*use colony post sam"),
    ("lead", "ana-lead", "another lead's name"),
])
def test_say_is_for_a_lead_and_names_another_lead(gh, monkeypatch, session, to, why):
    monkeypatch.setenv("COLONY_SESSION", session)
    with pytest.raises(cli.ColonyError, match=why):
        wait.say(CONFIG, Namespace(person=None, to=to, sentence="hello"))
    with pytest.raises(cli.ColonyError, match="at most 300 characters"):
        monkeypatch.setenv("COLONY_SESSION", "lead")
        wait.say(CONFIG, Namespace(person=None, to="sam-lead", sentence="w" * 305))  # one word over the limit; words with spaces are now cut (#406)
    assert gh.calls() == []


def test_an_unknown_transport_stops_the_wait_and_say(gh, capsys, monkeypatch):
    pigeon = {**CONFIG, "messages": {"transport": "pigeon"}}
    with pytest.raises(cli.ColonyError, match="transport = 'pigeon' is gone"):
        run_as("lead", capsys, monkeypatch, config=pigeon)
    with pytest.raises(cli.ColonyError, match="'pigeon' is gone"):
        wait.say(pigeon, Namespace(person=None, to="sam-lead", sentence="hello"))
    assert gh.calls() == []


# Stale cards, from the cycle module


def stale_module(monkeypatch, stale_lines, minutes=10):
    """Stand in for colony.cycle with the given stale_lines and check interval."""
    cycle = types.SimpleNamespace(stale_lines=stale_lines, STALE_CHECK_MINUTES=minutes)
    monkeypatch.setitem(sys.modules, "colony.cycle", cycle)


def test_the_leads_wait_adds_each_stale_line_once(gh, capsys, monkeypatch):
    calls = []
    stale = "#41 for lead: stale: builder-2 has had no update on #41 for 3 hours"
    stale_module(monkeypatch, lambda config, now: calls.append((config, now)) or [stale], minutes=0)
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and out == f"{stale}\n" and clock.t == 60  # gathered at the start, printed at the digest
    assert len(calls) == 1 and calls[0][0] is CONFIG
    assert abs(datetime.now(timezone.utc) - calls[0][1]) < timedelta(minutes=1)
    gh.answer(*[NOT_MODIFIED] * 5, ok(comment(1, DIGEST_LINE)))
    code, out, clock = run_as("lead", capsys, monkeypatch, waiting_on=BATCH)
    assert code == 0 and out == f"#7 {DIGEST_LINE}\n"  # the same stale line never prints twice
    assert len(calls) == 3  # at the start of each wait, and at the digest that passed empty


def test_the_stale_check_runs_at_most_once_per_its_interval_across_waits(gh, capsys, monkeypatch):
    calls = []
    stale_module(monkeypatch, lambda config, now: calls.append(now) or [])
    for id in (1, 2):
        gh.answer(*[NOT_MODIFIED] * 5, ok(comment(id, "for lead: urgent: main is red (from builder-2)")))
        assert run_as("lead", capsys, monkeypatch)[0] == 0
    assert len(calls) == 1  # the second wait, and both digests that passed empty, came within 10 minutes


def test_a_builders_wait_runs_no_stale_check(gh, capsys, monkeypatch):
    stale_module(monkeypatch, lambda config, now: pytest.fail("a builder's wait checked for stale cards"))
    gh.answer(ok(comment(1, "for builder-1: start this card (from lead)")))
    code, out, _ = run_as("builder-1", capsys, monkeypatch)
    assert code == 0 and out == "#7 for builder-1: start this card (from lead)\n"


@pytest.mark.parametrize("cycle, err", [
    (None, ""),  # colony.cycle doesn't import: skipped quietly
    (types.SimpleNamespace(), ""),  # it imports, with no stale_lines yet
    (types.SimpleNamespace(stale_lines=lambda config, now: 1 / 0), "stale-card check failed, the wait tries again"),
])
def test_a_missing_or_failing_stale_check_never_stops_the_leads_wait(gh, capsys, monkeypatch, cycle, err):
    monkeypatch.setitem(sys.modules, "colony.cycle", cycle)
    monkeypatch.setenv("COLONY_SESSION", "lead")
    gh.answer(ok(comment(1, "for lead: urgent: main is red (from builder-2)")))
    assert wait.run(CONFIG, Namespace(person=None, waiting_on=None), clock=Clock()) == 0
    captured = capsys.readouterr()
    assert captured.out == "#7 for lead: urgent: main is red (from builder-2)\n"
    assert (err in captured.err) if err else captured.err == ""


@pytest.mark.parametrize("found, err", [
    (None, ""),  # no board yet: no stale lines, and nothing to say
    (cli.ColonyError("gh project list failed (the gh login needs the project scope)"),
     "stale-card check failed, the wait tries again in 10 minutes: gh project list failed"),
])
def test_the_real_cycles_stale_check_never_stops_the_leads_wait_on_a_missing_board(gh, capsys, monkeypatch, found,
                                                                                  err):
    def find_board(config):
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setitem(sys.modules, "colony.cycle", cycle)  # the real module, which the fixture hid
    monkeypatch.setattr(board, "find_board", find_board)
    monkeypatch.setenv("COLONY_SESSION", "lead")
    gh.answer(ok(comment(1, "for lead: urgent: main is red (from builder-2)")))
    assert wait.run(CONFIG, Namespace(person=None, waiting_on=None), clock=Clock()) == 0
    captured = capsys.readouterr()
    assert captured.out == "#7 for lead: urgent: main is red (from builder-2)\n"
    assert (err in captured.err) if err else captured.err == ""


# A helper opened with open or join that posts no status comment


def status_comment(id, name, updated):
    """A helper's status comment on the coordination issue, naming its lead."""
    from colony import presence

    body = presence.body(presence.Status(name, "helper", lead="ana-main-lead"))
    return comment(id, body, updated=updated, issue=5)


def test_a_helper_with_no_status_comment_after_5_minutes_is_raised_once(gh):
    opened_at = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc).timestamp()
    wait.expect_status("demo", "ana-main-lead", "builder-1", now=opened_at)
    wait.expect_status("demo", "ana-main-lead", "builder-2", now=opened_at)
    check, state = wait.silent_check("demo", "ana-main-lead"), {}
    assert check(state, now=opened_at + 299) == []
    # builder-2's status from before it was opened doesn't count; builder-1's after it does.
    wait.learn_helpers(state, [status_comment(1, "builder-1", "2026-11-05T10:01:00Z"),
                               status_comment(2, "builder-2", "2026-11-05T09:30:00Z")])
    assert check(state, now=opened_at + 360) == [
        "urgent: builder-2 was opened 6 minutes ago and has posted no status comment; look at its window, or open it "
        "again"]
    assert check(state, now=opened_at + 900) == []


def test_the_named_leads_wait_returns_at_once_on_a_silent_helper(gh, capsys, monkeypatch):
    from colony import presence

    monkeypatch.setenv("COLONY_LEAD", "ana-main-lead")
    monkeypatch.setattr(presence, "keeper", lambda *args, **kwargs: lambda: None)
    wait.expect_status("demo", "ana-main-lead", "builder-3", now=time.time() - 400)
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == []
    assert out == ("urgent: builder-3 was opened 6 minutes ago and has posted no status comment; look at its "
                   "window, or open it again\n")


def test_a_named_helpers_line_for_lead_goes_to_its_own_lead_by_name(gh, capsys, monkeypatch):
    monkeypatch.setenv(cli.SESSION_ENV, "builder-7")
    monkeypatch.setenv(wait.LEAD_ENV, "alex-ai-engine-lead")
    assert wait.post(CONFIG, Namespace(card=1560, to="lead", sentence="blocked: no token", urgent=False)) == 0
    line = "for alex-ai-engine-lead: blocked: no token (from builder-7)"
    assert ["issue", "comment", "1560", "--repo", "acme/demo", "--body", line] in gh.calls()


def test_a_named_leads_wait_takes_a_for_lead_done_from_its_own_helper(gh, capsys, monkeypatch):
    from colony import presence

    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    monkeypatch.setattr(presence, "keeper", lambda *args, **kwargs: lambda: None)
    gh.answer(ok(status_comment(1, "builder-1", "2026-11-05T10:00:00Z"),
                 comment(2, "for lead: done, builder-1/12 pushed (from builder-1)", issue=12),
                 comment(3, "for lead: done, builder-9/14 pushed (from builder-9)", issue=14)))
    code, out, clock = run_as("lead", capsys, monkeypatch)
    assert code == 0 and clock.naps == []  # a done while no batch runs comes at once
    assert out == "#12 for lead: done, builder-1/12 pushed (from builder-1)\n"  # not builder-9's, a stranger's


def test_a_helpers_line_for_lead_reaches_its_own_lead_and_no_other():
    line = "for lead: blocked: no token (from builder-7)"
    main = wait.with_helpers(wait.Session(cli.LEAD, frozenset({cli.LEAD, "alex-main-lead"})),
                             {"helpers": {"builder-7": "alex-ai-engine-lead"}})  # builder-7's status names its lead
    assert main.others == frozenset({"builder-7"})
    engine = wait.Session(cli.LEAD, frozenset({"alex-ai-engine-lead"}), helpers=frozenset({"builder-7"}))
    assert wait.taken(line, main, "1560") == []
    assert wait.taken(line, engine, "1560") == [(line, True)]
    assert wait.taken("for lead: blocked: x (from builder-1)", main, "1560")  # its own, or one it doesn't know


def test_a_line_between_leads_waits_for_the_digest_unless_it_is_urgent(gh, monkeypatch, capsys):
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    for urgent in (False, True):
        assert wait.say(CONFIG, Namespace(person=None, to="ana-web-lead", sentence="builder-7 waits on your API",
                                          urgent=urgent)) == 0
    calm, hurried = [call[-1] for call in gh.calls() if call[:2] == ["issue", "comment"]]
    assert hurried == "for ana-web-lead: urgent: builder-7 waits on your API (from ana-main-lead)"
    web = wait.Session(cli.LEAD, frozenset({"ana-web-lead"}))
    assert wait.taken(calm, web, "5") == [(calm, False)] and wait.taken(hurried, web, "5") == [(hurried, True)]


def test_a_newer_wait_for_the_same_session_makes_the_older_one_stop(gh, monkeypatch, capsys):
    me = wait.Session(name="builder-2", names=frozenset({"builder-2"}), leads=frozenset({"lead"}))

    def a_second_wait_starts(repo, state, session, *_):
        wait.write_json(wait.state_path("demo", "builder-2-listener"), {"pid": -1, "token": "newer"})
        state["pending"].append(["for builder-2: start: card 4 (from lead)", True])
        return False
    monkeypatch.setattr(wait, "poll", a_second_wait_starts)
    assert wait.wait("acme/demo", "demo", me, clock=Clock()) == 0
    out = capsys.readouterr().out
    assert out == "colony wait: a newer colony wait for builder-2 runs, so this one stopped: start no other\n"
    assert not wait.state_path("demo", "builder-2").exists()  # the newer wait reads the line itself


def test_a_named_leads_wait_listens_under_its_own_name_so_another_lead_on_the_computer_never_stops_it(
        gh, monkeypatch, capsys):
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    me = wait.Session(name="lead", names=frozenset({"lead", "ana-main-lead"}))

    def another_lead_starts_its_wait(repo, state, session, *_):
        wait.write_json(wait.state_path("demo", "lead-listener"), {"pid": -1, "token": "sam-web-lead"})
        state["pending"].append(["for ana-main-lead: urgent: main is red (from builder-1)", True])
        return False
    monkeypatch.setattr(wait, "poll", another_lead_starts_its_wait)
    assert wait.wait("acme/demo", "demo", me, clock=Clock()) == 0
    assert capsys.readouterr().out == "for ana-main-lead: urgent: main is red (from builder-1)\n"
    assert wait.state_path("demo", "ana-main-lead-listener").exists()


def test_a_mention_in_a_line_for_another_session_wakes_no_lead():
    ana = wait.Session("lead", frozenset({"lead", "ana-main-lead"}), logins=frozenset({"ana"}))
    assert wait.taken("[Sam's Claude] @ana can you take the export? (from sam-main-lead)", ana, "")
    assert wait.taken("@all main is green (from sam-main-lead)", ana, "")
    assert not wait.taken("for builder-1: start: the form, then tell @ana on the board (from sam-main-lead)", ana, "")
    assert not wait.taken("for sam-main-lead: question: should I ask @ana first? (from builder-1)", ana, "")


def test_post_all_means_at_all_and_say_to_a_helper_points_to_post(gh, monkeypatch, capsys):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    assert wait.post(CONFIG, Namespace(person=None, card=41, to="all", sentence="main is red", urgent=False)) == 0
    assert "@all main is red" in capsys.readouterr().out
    with pytest.raises(cli.ColonyError, match="for one of your helpers, use colony post builder-2"):
        wait.say(CONFIG, Namespace(person=None, to="builder-2", sentence="hello"))


def test_sessions_on_one_computer_share_one_read_of_the_board(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(wait, "SHARED_POLL", True)
    reads = []
    page = [comment(1, "for builder-1: start: the form (from lead)", "2026-11-05T10:00:01Z"),
            comment(2, "for builder-2: start: the export (from lead)", "2026-11-05T10:00:02Z")]

    def gh_get(path, etag):
        reads.append(path)
        return 200, 'W/"e1"', page
    monkeypatch.setattr(wait, "gh_get", gh_get)
    one, two = ({"since": "2026-11-05T09:00:00Z", "pending": []} for _ in range(2))
    wait.poll("acme/demo", one, wait.Session("builder-1", frozenset({"builder-1"})))
    wait.poll("acme/demo", two, wait.Session("builder-2", frozenset({"builder-2"})))
    assert len(reads) == 1  # the second session read what the first one fetched
    assert [line for line, _ in one["pending"]] == ["#7 for builder-1: start: the form (from lead)"]
    assert [line for line, _ in two["pending"]] == ["#7 for builder-2: start: the export (from lead)"]


def test_a_wait_behind_the_shared_copy_reads_its_own_gap_and_leaves_the_copy_to_the_others(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(wait, "SHARED_POLL", True)
    monkeypatch.setattr(wait, "PAGE", 2)
    board = [comment(1, "unrelated", "2026-11-05T02:00:00Z"), comment(2, "unrelated", "2026-11-05T03:00:00Z"),
             comment(3, "for builder-1: start: the form (from lead)", "2026-11-05T10:00:01Z"),
             comment(4, "for builder-2: start: the export (from lead)", "2026-11-05T10:00:02Z")]
    reads = []

    def gh_get(path, etag):
        since = parse_qs(urlsplit(path).query)["since"][0]
        reads.append(since)
        return 200, 'W/"e1"', [item for item in board if item["updated_at"] >= since][:wait.PAGE]
    monkeypatch.setattr(wait, "gh_get", gh_get)
    two = {"since": "2026-11-05T10:00:00Z", "pending": []}
    wait.poll("acme/demo", two, wait.Session("builder-2", frozenset({"builder-2"})))  # starts the copy at 10:00
    one = {"since": "2026-11-05T01:00:00Z", "pending": []}  # far behind the copy
    one_me = wait.Session("builder-1", frozenset({"builder-1"}))
    while wait.poll("acme/demo", one, one_me):
        pass
    copy = json.loads((tmp_path / ".colony" / "polls" / "acme_demo.json").read_text())
    assert copy["from"] == "2026-11-05T10:00:00Z"  # never started afresh from 01:00, which held every wait back
    assert reads == ["2026-11-05T10:00:00Z", "2026-11-05T01:00:00Z", "2026-11-05T03:00:00Z", "2026-11-05T10:00:02Z"]
    assert [line for line, _ in one["pending"]] == ["#7 for builder-1: start: the form (from lead)"]  # once
    assert [line for line, _ in two["pending"]] == ["#7 for builder-2: start: the export (from lead)"]


def stamp(at: float) -> str:
    return time.strftime(wait.STAMP, time.gmtime(at))


def fresh_copy(now: float, comments: list[dict], **over) -> None:
    """The waits' shared copy of the feed as one just fetched it, read to its end, from an hour before `now`."""
    wait.write_json(wait.copy_path("acme/demo"), {"from": stamp(now - 3600), "since": stamp(now), "etag": 'W/"e"',
                                                  "full": False, "fetched": time.time(), "comments": comments} | over)


def test_an_issues_comments_come_from_its_last_whole_read_and_the_shared_copy_while_it_holds_every_change(
        tmp_path, monkeypatch):
    from colony import presence

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(wait, "SHARED_POLL", True)
    now, reads = time.time(), []
    gone = comment(1, "a lead's status gone two hours", stamp(now - 7200), issue=5)
    status = comment(2, "a status, edited 5 minutes ago", stamp(now - 300), issue=5)

    def gh(*args, **_):
        reads.append(args)
        return "\n".join(json.dumps(item) for item in (gone, status))
    monkeypatch.setattr(wait, "gh", gh)
    assert [c["body"] for c in presence.issue_comments("acme/demo", 5)] == [gone["body"], status["body"]]
    assert len(reads) == 1  # no copy yet: the issue is read whole
    fresh_copy(now, [comment(2, "the status, edited now", stamp(now), issue=5),
                     comment(3, "a new line on the issue", stamp(now), issue=5),
                     comment(4, "a line on card #9", stamp(now), issue=9)])
    assert [c["body"] for c in presence.issue_comments("acme/demo", 5)] == \
        [gone["body"], "the status, edited now", "a new line on the issue"]
    assert len(reads) == 1  # the gone status kept from the whole read, the changes from the copy: no call
    for short in ({"fetched": time.time() - wait.COPY_FRESH},  # no wait here keeps it fresh
                  {"full": True},  # a further page waits
                  {"from": stamp(now + 3600)}):  # it holds nothing from as far back as the last whole read
        fresh_copy(now, [], **short)
        presence.issue_comments("acme/demo", 5)
    assert len(reads) == 4


def test_a_rate_limited_read_waits_for_githubs_reset_and_never_gives_up(gh, monkeypatch, capsys):
    calls = []

    def poll(repo, state, me, *_):
        calls.append(1)
        if len(calls) <= 3:
            raise wait.RateLimited("GitHub's rate limit", 120)
        state["pending"].append(["for builder-1: start: the form (from lead)", True])
        return False
    monkeypatch.setattr(wait, "poll", poll)
    monkeypatch.setattr(wait, "GIVE_UP", 2)
    clock = Clock()
    me = wait.Session("builder-1", frozenset({"builder-1"}))
    assert wait.wait("acme/demo", "demo", me, clock=clock) == 0
    assert clock.naps.count(120) == 3
    assert capsys.readouterr().err.count("GitHub's rate limit") == 1


def test_a_wait_follows_the_coordination_issues_move_at_its_next_poll(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(wait, "SHARED_POLL", False)
    monkeypatch.setattr(wait, "gh", lambda *args: pytest.fail(f"no call to GitHub: {args}"))
    wait.remember_issue(wait.state_path("demo", "lead-coordination"), "acme/demo", 5)  # checked just now: no check
    wait.write_json(wait.state_path("demo", "lead-coordination-checked"), time.time())
    note = "Closed at 204 comments; this thread goes on in #31.\n\nOpen items from its last 50 comments:\n- none found"
    page = [comment(1, note, issue=6), comment(2, note.replace("#31", "#40"), issue=5, login="mallory"),
            comment(3, note, issue=5)]
    monkeypatch.setattr(wait, "gh_get", lambda path, etag: (200, 'W/"e1"', page))
    me = wait.Session("builder-1", frozenset({"builder-1"}), frozenset({"ana-gh"}))
    wait.poll("acme/demo", {"since": "2026-11-05T09:00:00Z", "pending": []}, me, "demo")
    # Only the team's note on the issue it remembers moves it, and with no call: this computer's status and replies
    # go on the new issue at once, not after its 10-minute check of the old one, where no other computer looks.
    assert wait.coordination_issue("acme/demo", "demo") == 31
    assert wait.previous_coordination("demo") == 5
    assert wait.previous_coordination("demo", now=time.time() + wait.PREVIOUS_READ) is None


def test_4260_a_helper_follows_a_moved_line_to_its_new_lead_in_its_wait_and_later_commands(tmp_path, monkeypatch):
    """#4260: a helper carries its first lead in $COLONY_LEAD, so a group moved to another lead left its helpers
    posting to the old one. Its wait now takes a lead's `moved:` line from a team login, notes the move and takes the
    new lead's lines, and its later commands follow the note; a helper opened later under another lead never does."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(wait, "SHARED_POLL", False)
    monkeypatch.setattr(wait, "gh", lambda *args: pytest.fail(f"no call to GitHub: {args}"))
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    line = "for builder-1: urgent: moved: your lead is now ana-api-lead: post your lines to it (from ana-main-lead)"
    page = [comment(1, line.replace("ana-api-lead", "eve-x-lead"), login="mallory"),  # a stranger moves no one
            comment(2, line)]
    monkeypatch.setattr(wait, "gh_get", lambda path, etag: (200, 'W/"e1"', page))
    me = wait.builder_session(CONFIG, "builder-1")
    assert me.leads == {"ana-web-lead"}
    state = {"since": "2026-11-05T09:00:00Z", "pending": []}
    wait.poll("acme/demo", state, me, "demo")
    assert state["pending"] == [[f"#7 {line}", True]]  # the stranger's line never reached it
    assert os.environ[wait.LEAD_ENV] == "ana-api-lead"
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")  # a later command starts with the lead it opened under
    wait.follow_moved_lead(CONFIG)
    assert os.environ[wait.LEAD_ENV] == "ana-api-lead"
    assert wait.builder_session(CONFIG, "builder-1").leads == {"ana-api-lead"}
    monkeypatch.setenv(wait.LEAD_ENV, "bob-web-lead")  # a builder-1 opened later under another lead
    wait.follow_moved_lead(CONFIG)
    assert os.environ[wait.LEAD_ENV] == "bob-web-lead"


# JSON writes on Windows


def test_two_writers_of_one_file_both_succeed_though_windows_refuses_a_replace_under_way(tmp_path, monkeypatch):
    """Card 2860: on Windows, two waits replacing one file at once got WinError 5, and their shared temp file name
    let one write take the other's. Here a replace onto a file another replace holds is refused, as Windows does."""
    import os
    import threading

    real, busy, lock = os.replace, set(), threading.Lock()

    def racy(src, dst):
        with lock:
            if str(dst) in busy:
                raise PermissionError(13, "Access is denied")
            busy.add(str(dst))
        try:
            time.sleep(0.002)
            return real(src, dst)
        finally:
            with lock:
                busy.discard(str(dst))

    monkeypatch.setattr(os, "replace", racy)
    path, errors = tmp_path / "lead-coordination-checked.json", []

    def writer(n):
        try:
            for i in range(40):
                wait.write_json(path, {"writer": n, "i": i})
        except OSError as e:  # the PermissionError a refused replace raises
            errors.append(repr(e))

    threads = [threading.Thread(target=writer, args=(n,)) for n in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert json.loads(path.read_text())["i"] == 39
    assert [p.name for p in tmp_path.iterdir()] == [path.name]  # no temp file left behind


def test_a_write_refused_every_time_fails_and_leaves_no_temp_file(tmp_path, monkeypatch):
    import os

    def refused(src, dst):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(os, "replace", refused)
    monkeypatch.setattr(wait.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError):
        wait.write_json(tmp_path / "x.json", 1)
    assert list(tmp_path.iterdir()) == []


def test_a_write_clears_the_temp_files_failed_writes_left_and_spares_one_under_way(tmp_path):
    import os

    path = tmp_path / "lead-coordination-checked.json"
    old, fresh = tmp_path / f".{path.name}.4242", tmp_path / f".{path.name}.4343.abcdef12"
    old.write_text("1")
    fresh.write_text("2")
    then = time.time() - 2 * wait.LEFTOVER_AGE
    os.utime(old, (then, then))
    wait.write_json(path, 3)
    assert not old.exists() and fresh.exists() and json.loads(path.read_text()) == 3
