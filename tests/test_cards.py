"""Tests for card housekeeping: overlapping cards, cards that wait for others, the lead's queue, a branch's changed
files, and closing the cards GitHub left open. gh is the stand-in from test_board, git is real in temporary
repositories, and nothing reaches GitHub."""
import argparse
import json
import os
import re
import subprocess
from argparse import Namespace
from datetime import datetime, timedelta, timezone

import pytest
from test_board import CONFIG, FULL, LISTED, fields_answer, gh  # noqa: F401  (gh is the stand-in gh fixture)
from test_tidy import card, changes, git, items_answer, quiet, reopens_answer, repo  # noqa: F401  (repo is a fixture)

from colony import board, cards, cli, cycle, tidy, transport, wait

NOW = datetime(2026, 11, 5, 14, 5, tzinfo=timezone.utc)


def parse(*argv):
    """Parse a `colony card ...` command line the way cli.py will, through tidy.add_commands."""
    parser = argparse.ArgumentParser()
    tidy.add_commands(parser.add_subparsers(dest="command"))
    return parser.parse_args(list(argv))


def item(number, status, title=None, lead="ana-lead", helper="", body="", state="OPEN", reason=""):
    """One board item as board.items returns it."""
    fields = {"status": status, "lead": lead, "helper": helper, "lastupdate": ""}
    return {"id": f"I{number}", "number": number, "state": state, "stateReason": reason, "url": f"u/{number}",
            "title": title or f"builder-1: card {number}", "body": body, "updatedAt": "", "closedAt": "",
            "fields": {key: value for key, value in fields.items() if value}}


# What a card plans to touch


def test_a_cards_planned_paths_are_its_folders_line_then_its_files_line():
    body = "the task\nFolders: src/auth, `tests/`\nFiles: src/auth/login.ts, ./Makefile\npredicted: S, 20 min"
    assert cards.planned_paths(body) == ["src/auth/", "tests/", "src/auth/login.ts", "Makefile"]
    assert cards.planned_paths("no lines here") == []
    assert cards.overlap("src/", "src/auth/login.ts") and cards.overlap("src/a.ts", "src/a.ts")
    assert not cards.overlap("src/a.ts", "src/b.ts") and not cards.overlap("src/auth/", "src/authz/")


def test_card_new_names_each_open_card_that_plans_to_touch_the_same_paths(gh, capsys):  # noqa: F811
    quiet(gh, issues=[{"number": 12, "title": "builder-3: the sign-up form", "body": "Folders: src/auth/"},
                      {"number": 13, "title": "builder-4: the docs", "body": "Folders: docs/"},
                      {"number": 2, "title": "Colony: coordination", "body": "Folders: src/"},
                      {"number": 9, "title": "builder-1: the login api", "body": "Files: src/auth/login.ts"}])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    body = "Files: src/auth/login.ts\nFolders: src/auth/\npredicted: S, 20 min"
    args = parse("card", "new", "builder-2: the login form", "--body", body, "--size", "S", "--waits-for", "9")
    assert args.run(CONFIG, args) == 0
    created = gh.called("issue", "create")[0]
    assert created[created.index("--body") + 1] == ("Files: src/auth/login.ts\nFolders: src/auth/\npredicted: S, 20 min"
                                                    "\nWaits for: #9")
    assert gh.called("issue", "list")[0][gh.called("issue", "list")[0].index("--json") + 1] == "number,title,body"
    out = capsys.readouterr().out
    assert "#41 waits for #9, and starts once it lands" in out
    # #9 is the card it waits for, #13 plans other paths, and #2 is the coordination issue: none is an overlap.
    assert re.findall(r"overlap: #(\d+)", out) == ["12"]
    assert "overlap: #12 builder-3: the sign-up form plans to touch src/auth/ too" in out
    assert "colony card waits 41 12" in out


def test_card_overlaps_lists_every_pair_of_open_cards_that_plan_to_touch_the_same_paths(gh, capsys):  # noqa: F811
    gh.answer("issue list", [{"number": 12, "title": "builder-3: sign-up", "body": "Folders: src/auth/"},
                             {"number": 14, "title": "builder-2: login", "body": "Files: src/auth/login.ts"},
                             {"number": 15, "title": "builder-4: docs", "body": "Folders: docs/"},
                             {"number": 16, "title": "builder-5: login copy", "body": "Folders: src/auth/\nWaits for: #14"}])
    args = parse("card", "overlaps")
    assert args.run(CONFIG, args) == 0
    out = capsys.readouterr().out
    assert "#12 builder-3: sign-up and #14 builder-2: login: src/auth/login.ts (this card: src/auth/)" in out
    assert "#12 builder-3: sign-up and #16 builder-5: login copy: src/auth/" in out
    assert "#14 builder-2: login and #16" not in out  # #16 waits for #14, so the overlap is planned for
    assert "2 overlapping pairs" in out


DOWN = ('gh project item-add failed: non-200 OK status code: 504 Gateway Timeout body: "<!DOCTYPE html>\\r\\n<!--'
        '\\r\\n\\r\\nHello future GitHubber! I bet you\'re here to rem')


def test_a_new_cards_board_step_tries_once_more_when_github_itself_fails(monkeypatch):
    """puffin-ai/puffin-colony#272: GitHub's 504 on the board step failed `colony card new` after it made the card,
    and the refusal was filed as a usage mistake. Every board write is safe to repeat, so a 5xx gets one more try,
    and one that fails again is filed as github-down."""
    from colony import improve

    monkeypatch.setattr(board, "need_board", lambda config: {"number": 3, "id": "PVT_3", "url": ""})
    monkeypatch.setattr(board, "items", lambda found: [])
    monkeypatch.setattr(wait, "gh", lambda *args, **kwargs: "https://github.com/acme/demo/issues/4448")
    tries = []

    def set_fields(*failures):
        def run(config, number, pairs, found=None, new=False):
            tries.append(number)
            if len(tries) <= len(failures):
                raise failures[len(tries) - 1]
            return pairs
        return run
    monkeypatch.setattr(board, "set_fields", set_fields(wait.GhError(DOWN)))
    assert tidy.make_card(CONFIG, "a card", "Folders: src/", "S", "ana-lead", issues=[]) == 4448
    assert tries == [4448, 4448]
    # GitHub down twice: the card is made, and the refusal says so, as github-down.
    tries.clear()
    monkeypatch.setattr(board, "set_fields", set_fields(wait.GhError(DOWN), wait.GhError(DOWN)))
    with pytest.raises(cli.ColonyError, match="made #4448, but the board didn't take it: gh project item-add") as e:
        tidy.make_card(CONFIG, "a card", "Folders: src/", "S", "ana-lead", issues=[])
    assert tries == [4448, 4448] and improve.reason_kind(str(e.value)) == "github-down"
    # Any other failure, such as a missing field, is refused at once.
    tries.clear()
    monkeypatch.setattr(board, "set_fields", set_fields(cli.ColonyError("the board has no field 'Size'")))
    with pytest.raises(cli.ColonyError, match="made #4448, but the board didn't take it: the board has no field"):
        tidy.make_card(CONFIG, "a card", "Folders: src/", "S", "ana-lead", issues=[])
    assert tries == [4448]


# What a card waits for


def test_card_waits_sets_the_waits_for_line_and_an_empty_value_clears_it(gh, capsys):  # noqa: F811
    gh.answer("issue view", {"body": "the task\nWaits for: #3\nFolders: src/\n"})
    args = parse("card", "waits", "14", "12,#13")
    assert args.run(CONFIG, args) == 0
    edit = gh.called("issue", "edit")[-1]
    assert edit[edit.index("--body") + 1] == "the task\nFolders: src/\nWaits for: #12, #13"
    args = parse("card", "waits", "14", "")
    assert args.run(CONFIG, args) == 0
    edit = gh.called("issue", "edit")[-1]
    assert edit[edit.index("--body") + 1] == "the task\nFolders: src/"
    assert capsys.readouterr().out.splitlines() == ["#14 waits for #12 and #13", "#14 waits for nothing now"]
    with pytest.raises(cli.ColonyError, match="can't wait for itself"):
        args = parse("card", "waits", "14", "14")
        args.run(CONFIG, args)


def test_take_refuses_a_card_until_what_it_waits_for_lands_on_any_branch(gh):  # noqa: F811
    body = "Folders: src/\nWaits for: #12"
    gh.answer("issue view 12", {"state": "OPEN", "stateReason": None}, once=True)
    gh.answer("pr list", [], once=True)
    with pytest.raises(cli.ColonyError, match=r"card #14 waits for #12, which has not landed: your lead starts it "
                                              r"once it lands, or clears the wait with `colony card waits 14 \"\"`"):
        cards.refuse_waiting(CONFIG, 14, body)
    with pytest.raises(cli.ColonyError, match=r"Meanwhile run `colony intent waiting \"#14 waits for #12\"` and take "
                                              r"your next start line"):
        gh.answer("issue view 12", {"state": "OPEN", "stateReason": None}, once=True)
        gh.answer("pr list", [], once=True)
        cards.refuse_waiting(CONFIG, 14, body)
    # Closed as not planned is no landing either.
    gh.answer("issue view 12", {"state": "CLOSED", "stateReason": "NOT_PLANNED"}, once=True)
    with pytest.raises(cli.ColonyError, match="waits for #12"):
        cards.refuse_waiting(CONFIG, 14, body)
    # Still open, but its batch merged into an integration branch, where GitHub closes nothing: it landed.
    gh.answer("issue view 12", {"state": "OPEN", "stateReason": None}, once=True)
    gh.answer("pr list", [{"number": 90, "body": "## Cards\n- Closes #12, from `builder-1/12`",
                           "baseRefName": "integration", "headRefName": "demo/batch-b1"}], once=True)
    cards.refuse_waiting(CONFIG, 14, body)
    gh.answer("issue view 12", {"state": "CLOSED", "stateReason": "COMPLETED"}, once=True)
    cards.refuse_waiting(CONFIG, 14, body)
    cards.refuse_waiting(CONFIG, 15, "Folders: src/")  # a card that waits for nothing never asks


def test_a_wait_is_over_when_the_cards_own_branch_merged_by_its_title(gh):  # noqa: F811
    # #12 is open and named builder-1 in its title; its own branch builder-1/12 merged into an integration branch.
    gh.answer("issue view 12", {"state": "OPEN", "stateReason": None, "title": "builder-1: the base"}, once=True)
    gh.answer("pr list", [{"number": 95, "body": "", "baseRefName": "integration", "headRefName": "builder-1/12"}],
              once=True)
    cards.refuse_waiting(CONFIG, 14, "Folders: src/\nWaits for: #12")
    # Another helper's branch of the same number finishes nothing.
    gh.answer("issue view 12", {"state": "OPEN", "stateReason": None, "title": "builder-1: the base"}, once=True)
    gh.answer("pr list", [{"number": 96, "body": "", "baseRefName": "integration", "headRefName": "builder-7/12"}],
              once=True)
    with pytest.raises(cli.ColonyError, match="waits for #12"):
        cards.refuse_waiting(CONFIG, 14, "Folders: src/\nWaits for: #12")


def test_take_runs_the_waits_for_check_before_it_marks_the_card(monkeypatch):
    seen = []
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"body": "Folders: src/\nWaits for: #12"}))
    from colony import folders, presence

    # The folder check passes: the lead's folders hold src/ (folders.why_not_take, from every lead's status).
    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(folders, "why_not_take", lambda config, alive, lead, card, paths: "")
    monkeypatch.setattr(cards, "refuse_waiting", lambda config, number, body: seen.append((number, body)) or (
        _ for _ in ()).throw(cli.ColonyError("waits")))
    monkeypatch.setattr(board, "set_fields", lambda *args: pytest.fail("the card was marked"))
    with pytest.raises(cli.ColonyError, match="waits"):
        cli.take(CONFIG, Namespace(card=14))
    assert seen == [(14, "Folders: src/\nWaits for: #12")]


def test_take_checks_the_steps_line_again_before_it_marks_the_card(monkeypatch):
    seen = []
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"body": "Folders: src/\nSteps: start.enter-mail"}))
    from colony import folders, journeys, presence

    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(folders, "why_not_take", lambda config, alive, lead, card, paths: "")
    monkeypatch.setattr(cards, "refuse_waiting", lambda *args: None)
    monkeypatch.setattr(cards, "refuse_unsized", lambda *args: None)
    monkeypatch.setattr(journeys, "refuse_unknown", lambda config, body, what: seen.append((body, what)) or (
        _ for _ in ()).throw(cli.ColonyError("no step")))
    monkeypatch.setattr(board, "set_fields", lambda *args: pytest.fail("the card was marked"))
    with pytest.raises(cli.ColonyError, match="no step"):
        cli.take(CONFIG, Namespace(card=14))
    assert seen == [("Folders: src/\nSteps: start.enter-mail", "#14")]


# A card's size


def sized_board(monkeypatch, size, medians=None):
    """A board where card #14 has this Size ("" for none), `colony stats --calibrate`'s medians, and every gh call
    recorded and answered with "{}"."""
    calls = []
    fields = {"status": "To do", "lead": "ana-lead", **({"size": size} if size else {})}
    monkeypatch.setattr(board, "find_board", lambda config: {"number": 3, "id": "PVT_3", "url": ""})
    monkeypatch.setattr(board, "items", lambda found: [{**item(14, "To do"), "fields": fields}])
    monkeypatch.setattr(cycle, "calibration", lambda config: medians or {})
    monkeypatch.setattr(wait, "gh", lambda *args: calls.append(list(args)) or "{}")
    return calls


def test_a_card_with_no_size_is_never_handed_out_by_take_or_a_start_line(monkeypatch):
    calls = sized_board(monkeypatch, "")
    with pytest.raises(cli.ColonyError, match=r"card #14 has no size, so nobody can judge its time: give it one, "
                                              r"S or M or L, with `colony board set 14 Size=S`"):
        cards.refuse_unsized(CONFIG, 14, "Folders: src/")
    assert calls == []
    # `colony take` refuses it before it marks the card.
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"body": "Folders: src/"}))
    from colony import folders, presence

    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    monkeypatch.setattr(folders, "why_not_take", lambda config, alive, lead, card, paths: "")
    monkeypatch.setattr(board, "set_fields", lambda *args: pytest.fail("the card was marked"))
    with pytest.raises(cli.ColonyError, match="card #14 has no size"):
        cli.take(CONFIG, Namespace(card=14))
    # The lead's start line refuses it before anything is sent.
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    monkeypatch.setattr(transport, "send", lambda *args, **kwargs: pytest.fail("the start was sent"))
    args = Namespace(card=14, to="builder-2", sentence="start: this card", urgent=False, person=None, attach=None,
                     nudge=False, allow_unknown=False, public=False, private=False)
    with pytest.raises(cli.ColonyError, match="card #14 has no size"):
        wait.post(CONFIG, args)


def test_a_leads_start_line_on_a_card_still_waiting_is_refused_before_it_is_sent(monkeypatch):
    """#381: a start line went out on a card whose `Waits for:` card hadn't landed, and its helper's take refused it,
    so the lead hears the refusal instead, with the command that clears the wait."""
    sized_board(monkeypatch, "S")
    bodies = {"14": "Folders: src/\npredicted: S, 20 min\nWaits for: #12"}

    def gh(*args):
        if args[:2] == ("issue", "view"):
            return json.dumps(bodies.get(args[2]) and {"body": bodies[args[2]]} or {"state": "OPEN", "stateReason": None})
        return "[]"
    monkeypatch.setattr(wait, "gh", gh)
    monkeypatch.setattr(wait, "warn_take", lambda *args: None)
    monkeypatch.setattr(transport, "send", lambda *args, **kwargs: pytest.fail("the start was sent"))
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    args = Namespace(card=14, to="builder-2", sentence="start: this card", urgent=False, person=None, attach=None,
                     nudge=False, allow_unknown=False, public=False, private=False)
    with pytest.raises(cli.ColonyError, match=r"card #14 waits for #12, which has not landed, so its helper's take "
                                              r"would refuse it: start it once it lands, or clear the wait first "
                                              r"with `colony card waits 14 \"\"`"):
        wait.post(CONFIG, args)


def test_a_start_line_runs_takes_folder_check_as_a_warning(monkeypatch):
    """#276: the lead hears that its helper's take will refuse the card before the start line goes out."""
    sized_board(monkeypatch, "S")
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"body": "Folders: src/\npredicted: S, 20 min"}))
    warned = []
    monkeypatch.setattr(wait, "warn_take", lambda *args: warned.append(args[1:]))

    class Sent(Exception):
        pass

    def send(*args, **kwargs):
        raise Sent()
    monkeypatch.setattr(transport, "send", send)
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    args = Namespace(card=14, to="builder-2", sentence="start: this card", urgent=False, person=None, attach=None,
                     nudge=False, allow_unknown=False, public=False, private=False)
    with pytest.raises(Sent):
        wait.post(CONFIG, args)
    assert [call[:3] for call in warned] == [(14, "Folders: src/\npredicted: S, 20 min", "builder-2")]


def test_a_start_line_sent_on_a_card_opens_its_task_again_for_its_helper(monkeypatch):
    """Card 4028: a lead's start line on a done card, such as a review's fixes, opens its self-improve task again
    (improve.task_again), so the card no longer counts as waiting on a batch."""
    from colony import improve, messages

    sized_board(monkeypatch, "S")
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"body": "Folders: src/\npredicted: S, 20 min"}))
    monkeypatch.setattr(wait, "warn_take", lambda *args: None)
    monkeypatch.setattr(transport, "send", lambda *args, **kwargs: 14)
    monkeypatch.setattr(messages, "after_post", lambda *args, **kwargs: None)
    again = []
    monkeypatch.setattr(improve, "task_again", lambda config, card, helper: again.append((card, helper)))
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    args = Namespace(card=14, to="builder-2", sentence="start: fix the review's minors", urgent=False, person=None,
                     attach=None, nudge=False, allow_unknown=False, public=False, private=False)
    wait.post(CONFIG, args)
    args.sentence = "answer: yes."  # no start: nothing opens
    wait.post(CONFIG, args)
    assert again == [(14, "builder-2")]


@pytest.mark.parametrize("listed, paths, prose", [
    ("apps/web/, tools/", ["apps/web/", "tools/"], []),
    ("docs tests", ["docs", "tests"], []),  # bare words alone are folders
    ("apps/web/ (asked of sam-lead, near the line)", ["apps/web/"], ["asked", "of", "sam-lead", "near", "the", "line"]),
    ("colony/cli.py (take, path_words), colony/cards.py.", ["colony/cli.py", "colony/cards.py"], ["take", "path_words"]),
    ("`.colony/bin/` and (the API) apps/api/.", [".colony/bin/", "apps/api/"], ["and", "the", "API"]),
])
def test_a_folders_or_files_line_reads_its_paths_and_never_its_prose(listed, paths, prose, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    assert cli.listed_words(listed) == (paths, prose)


def test_a_bare_word_naming_a_top_level_file_or_folder_stays_a_path(tmp_path, monkeypatch):
    (tmp_path / "Makefile").write_text("")
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    assert cli.listed_words("src/ and Makefile") == (["src/", "Makefile"], ["and"])


def test_card_new_warns_about_a_word_it_cannot_read_as_a_path(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    assert cards.prose_lines("Folders: apps/web/ and infra\nFiles: apps/web/a.ts") == [
        "warning: the Folders: line's 'and', 'infra' read as no path, so `colony take` skips them: give a folder a "
        "trailing `/`, such as `infra/`, if one was meant"]
    assert cards.prose_lines("Folders: apps/web/, infra/") == []


@pytest.mark.parametrize("medians, line", [
    ({}, "predicted: M, 3 min, 8.0M tokens (from its size: the M default minutes, the M default tokens)"),
    ({"M": (52.4, 12)}, "predicted: M, 52.4 min, 8.0M tokens (from its size: minutes the median of the last 12 M "
                        "cards, the M default tokens)")], ids=["default", "calibrated"])
def test_a_sized_card_with_no_prediction_gets_one_from_its_size_naming_where_it_came_from(monkeypatch, capsys, medians,
                                                                                         line):
    calls = sized_board(monkeypatch, "M", medians)
    cards.refuse_unsized(CONFIG, 14, "Folders: src/\n")
    assert calls == [["issue", "edit", "14", "--repo", "acme/demo", "--body", f"Folders: src/\n\n{line}"]]
    assert capsys.readouterr().out.strip() == f"#14 {line}"
    # Its minutes and tokens now show wherever "-" showed: stats and progress read this line.
    guess = cycle.prediction_of(line)
    assert (guess.size, guess.minutes, guess.tokens) == ("M", 52.4 if medians else 3.0, 8_000_000)
    # A card that predicts its own time keeps its line.
    calls.clear()
    cards.refuse_unsized(CONFIG, 14, "Folders: src/\npredicted: L, 100 min")
    assert calls == []


# The lead's queue


@pytest.fixture
def lead_env(gh, monkeypatch):  # noqa: F811
    """The lead's wait as ana-lead, with builder-2 and builder-3 live, and starts recorded instead of posted."""
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    monkeypatch.setattr(cards, "live_helpers", lambda config, lead: ["builder-2", "builder-3"])
    monkeypatch.setattr(cards, "alive_helpers", lambda config: {"builder-2", "builder-3"})  # of every lead
    monkeypatch.setattr(cards, "helper_room", lambda config: 0)  # this computer's room, never the test machine's
    started = []
    monkeypatch.setattr(cards, "start_card", lambda config, number, helper, title="": started.append((number, helper)))
    return started


def queue_items(changes=None):
    """#12 landed, #14 waits for it and names builder-2, #15 waits for nothing and names builder-3, and #16 is in
    progress with builder-4."""
    found = {12: item(12, "Done", state="CLOSED", reason="COMPLETED"),
             14: item(14, "To do", "builder-2: the login form", body="Folders: src/\nWaits for: #12"),
             15: item(15, "To do", "builder-3: the export button", body="Folders: web/"),
             16: item(16, "In progress", "builder-4: the api", helper="builder-4")}
    found.update(changes or {})
    return list(found.values())


def test_the_leads_wait_starts_a_card_whose_wait_is_over_and_names_the_next_queued_one(lead_env):
    lines = cards.lead_lines(CONFIG, queue_items(), NOW)
    assert lead_env == [(14, "builder-2")]
    assert lines == ["#14 started: builder-2 has it now, since #12 landed",
                     "queued: #15 builder-3: the export button is ready while builder-3 is free: hand it out now with "
                     "`colony card next --start`"]
    # The board caught up: the same queue says nothing again, until the reminder is due.
    later = queue_items({14: item(14, "In progress", "builder-2: the login form", helper="builder-2")})
    assert cards.lead_lines(CONFIG, later, NOW + timedelta(minutes=10)) == []
    assert cards.lead_lines(CONFIG, later, NOW + timedelta(minutes=61))[0].startswith("queued: #15")
    assert lead_env == [(14, "builder-2")]


def test_a_card_starts_only_for_a_free_helper_and_auto_start_all_starts_queued_cards_too(lead_env):
    busy = queue_items({16: item(16, "In progress", "builder-2: the api", helper="builder-2")})
    lines = cards.lead_lines(CONFIG, busy, NOW)
    assert lead_env == []  # builder-2 is busy with #16, so #14 waits in the queue
    assert lines == ["queued: #14 builder-2: the login form, and 1 more of your cards, is ready while builder-3 is "
                     "free: hand it out now with `colony card next --start`"]
    cards.lead_lines({**CONFIG, "cards": {"auto_start": "all"}}, queue_items(), NOW + timedelta(hours=2))
    assert lead_env == [(14, "builder-2"), (15, "builder-3")]


def test_two_leads_asking_for_one_builder_name_the_first_cards_lead_keeps_it(monkeypatch, tmp_path):
    """Two leads' cards each named a builder-8, so lines went to the wrong helper."""
    ana = item(14, "To do", "builder-8: the login form", lead="ana-lead")
    items = [ana, item(15, "To do", "builder-9: the export", lead="bo-lead"), item(16, "To do", "the api", lead="ana-lead")]
    held = cards.reserved(items, "bo-lead")
    assert held == {"builder-8": (14, "ana-lead")}  # bo's own builder-9 and a card that names no one hold nothing
    assert cards.reserved(items, "ana-lead") == {"builder-9": (15, "bo-lead")}
    with pytest.raises(cli.ColonyError, match=r"no card made: builder-8 is reserved for ana-lead, whose card #14 names "
                                              r"it, until that card closes or its helper stops: name builder-9 instead"):
        cards.refuse_reserved("builder-8", held, "no card made")
    cards.refuse_reserved("builder-9", held, "no card made")  # a free name passes
    # The reservation ends when the card closes, or when the helper that took it stops.
    closed = item(14, "Done", "builder-8: the login form", lead="ana-lead", state="CLOSED", reason="COMPLETED")
    assert cards.reserved([closed], "bo-lead") == {}
    taken = item(14, "In progress", "builder-8: the login form", lead="ana-lead", helper="builder-8")
    assert cards.reserved([taken], "bo-lead", alive={"builder-8"}) == {"builder-8": (14, "ana-lead")}
    assert cards.reserved([taken], "bo-lead", alive={"builder-2"}) == {}


def test_a_card_nobody_updated_for_a_day_reserves_no_builder_name():
    """#318: puffin-calendar's #2453 was last updated 2026-12-01 and named builder-3 with no Helper, and #2787's
    builder-6 was still counted live five days after its last update, so `colony open` refused both names for days."""
    def updated(card, at):
        card["fields"]["lastupdate"] = at
        return card

    fresh = updated(item(14, "To do", "builder-3: the release", lead="ana-lead"), "2026-11-05 10:05 UTC")
    held = updated(item(15, "In progress", "builder-6: the lockfile", lead="ana-lead", helper="builder-6"),
                   "2026-11-04 14:04 UTC")
    old = updated(item(16, "To do", "builder-7: the export", lead="ana-lead"), "2026-11-01 03:48 UTC")
    assert cards.reserved([fresh, held, old], "bo-lead", alive={"builder-6"}, now=NOW) == {
        "builder-3": (14, "ana-lead")}
    assert cards.reserved([held], "bo-lead", alive={"builder-6"}, now=NOW - timedelta(hours=1)) == {
        "builder-6": (15, "ana-lead")}  # 23 hours old, under a day
    assert cards.reserved([item(17, "To do", "builder-8: no stamp", lead="ana-lead")], "bo-lead", now=NOW) == {
        "builder-8": (17, "ana-lead")}  # a card with no Last update keeps its name, as before


def test_a_new_helper_and_colony_open_skip_a_name_another_leads_card_reserves(monkeypatch, tmp_path):
    from colony import presence

    monkeypatch.setenv("HOME", str(tmp_path))
    config = {**CONFIG, "project": {**CONFIG["project"], "name": "demo"}}
    held = {"builder-1": (14, "ana-lead"), "builder-2": (17, "ana-lead")}
    assert cli.free_helper(config, [presence.Status("builder-3", "helper")], [], held=held) == "builder-4"
    assert cli.free_helper(config, [], []) == "builder-1"  # with no card reserving it, builder-1 is free as before
    monkeypatch.setenv(wait.LEAD_ENV, "bo-lead")
    monkeypatch.setattr(cards, "reserved_now", lambda config, lead: held if lead == "bo-lead" else {})
    with pytest.raises(cli.ColonyError, match="builder-2 did not open: builder-2 is reserved for ana-lead, whose card "
                                              "#17 names it.*name builder-3 instead"):
        cli.open_builder(config, Namespace(name="builder-2", dry_run=True, account=None))


def test_a_ready_size_s_card_that_names_no_helper_starts_for_the_first_free_one(lead_env):
    tiny = {17: item(17, "To do", "fix the typo in the footer", body="Folders: web/\npredicted: S, 10 min")}
    busy = {16: item(16, "In progress", "builder-2: the api", helper="builder-2")}
    lines = cards.lead_lines(CONFIG, queue_items({**tiny, **busy}), NOW)
    assert lead_env == [(17, "builder-3")]  # builder-2 has #16, and #15 waits for the lead's "all"
    assert lines[0] == "#17 started: builder-3 has it now, since it was next in your queue"
    # A size M card, or auto_start "off", leaves a card that names no helper to the lead.
    medium = {17: item(17, "To do", "the footer", body="Folders: web/\npredicted: M, 2 h")}
    cards.lead_lines(CONFIG, queue_items({**medium, **busy}), NOW + timedelta(hours=2))
    cards.lead_lines({**CONFIG, "cards": {"auto_start": "off"}}, queue_items({**tiny, **busy}), NOW + timedelta(hours=4))
    assert lead_env == [(17, "builder-3")]


def sent(sender, line):
    """A comment as `colony post` leaves it: its line, then its sender's note."""
    return {"body": f"{line}\n\n<!-- colony-sent {json.dumps({'from': sender})} -->"}


def test_the_queue_never_starts_a_card_another_live_helper_holds(gh, lead_env, monkeypatch):  # noqa: F811
    """Card 3710: on 2026-12-06 the queue started #3708 for builder-9 while its Helper, builder-1, was working on it,
    and #3659 for builder-9 while builder-6 had it."""
    monkeypatch.setattr(cards, "alive_helpers", lambda config: {"builder-1", "builder-2", "builder-3", "builder-6"})
    tiny = item(17, "To do", "fix the typo in the footer", helper="builder-1", body="Folders: web/\npredicted: S, 10 min")
    busy = {16: item(16, "In progress", "builder-2: the api", helper="builder-2")}
    lines = cards.lead_lines(CONFIG, queue_items({17: tiny, **busy}), NOW)
    assert lead_env == []
    assert lines[0] == "#17 is ready, but builder-1, its Helper, holds it, so the queue doesn't start it for builder-3"
    assert not any(line.startswith("#17") for line in cards.lead_lines(CONFIG, queue_items({17: tiny, **busy}),
                                                                       NOW + timedelta(minutes=10)))  # said once
    # builder-6 posted on #15 since the lead's start line for it, though the board doesn't name it.
    gh.answer("issue view 15", {"comments": [sent("ana-lead", "for builder-6: start: this card"),
                                             sent("builder-6", "question: which button? I'm going with the top one")]})
    all_cards = {**CONFIG, "cards": {"auto_start": "all"}}
    lines = cards.lead_lines(all_cards, queue_items({17: {**tiny, "fields": {**tiny["fields"], "helper": ""}}}),
                             NOW + timedelta(hours=1))
    assert (15, "builder-3") not in lead_env
    assert ("#15 is ready, but builder-6, which posted on it since its last start line, holds it, so the queue doesn't "
            "start it for builder-3") in lines


def test_a_card_whose_helper_stopped_is_handed_on_and_the_line_says_from_whom(gh, lead_env, monkeypatch):  # noqa: F811
    tiny = item(17, "To do", "fix the typo in the footer", helper="builder-6", body="Folders: web/\npredicted: S, 10 min")
    busy = {16: item(16, "In progress", "builder-2: the api", helper="builder-2")}
    gh.answer("issue view 17", {"comments": [sent("ana-lead", "for builder-6: start: this card"),
                                             sent("builder-6", "question: which footer?")]})
    lines = cards.lead_lines(CONFIG, queue_items({17: tiny, **busy}), NOW)  # builder-6 is not live
    assert lead_env == [(17, "builder-3")]
    assert lines[0] == ("#17 started: builder-3 has it now, moved from builder-6, which stopped, since it was next in "
                        "your queue")
    # A helper the lead stopped on the card holds it no more, though it stays live.
    monkeypatch.setattr(cards, "alive_helpers", lambda config: {"builder-2", "builder-3", "builder-6"})
    gh.answer("issue view 15", {"comments": [sent("ana-lead", "for builder-6: start: this card"),
                                             sent("builder-6", "question: which button?"),
                                             sent("ana-lead", "for builder-6: stop: builder-3 takes it"),
                                             sent("builder-6", "done, stopped with nothing pushed")]})
    assert cards.posted_since_start(CONFIG, 15, "ana-lead") == []


def test_a_done_lines_take_reads_the_next_card_once_for_its_holder_and_its_take(gh, monkeypatch):  # noqa: F811
    """Trial c-bunchb-1: a builder's done line read its next card three times in four seconds, for who posted on it
    (holder), for the take's own checks (cli.take) and for the claims after its `took:` line. The first two are one
    read now, the computer's copy; the claims after its own write are still read from GitHub."""
    monkeypatch.setattr(wait, "GH_SHARED", True)
    gh.answer("issue view 15", {"body": "Folders: src/", "comments": [sent("ana-lead", "for builder-6: start: this "
                                                                           "card"), sent("builder-6", "took: it")]})
    assert cards.posted_since_start(CONFIG, 15, "ana-lead") == ["builder-6"]
    taken = json.loads(wait.gh("issue", "view", "15", "--repo", "acme/demo", "--json", "body,comments"))  # cli.take
    assert taken["body"] == "Folders: src/" and len(gh.called("issue", "view")) == 1
    wait.gh_wrote()  # its `took:` line
    assert cards.claimants(CONFIG, 15, "ana-lead") == ["builder-6"] and len(gh.called("issue", "view")) == 2


def test_tiny_reasons_name_what_keeps_a_card_off_the_tiny_path(monkeypatch):
    config = {"project": {"base": "main"}}
    verdicts = {"card/tiny": cycle.Verdict(cycle.TINY, [], []),
                "card/big": cycle.Verdict(cycle.SMALL, ["12 non-test code lines, over 10"], [])}
    monkeypatch.setattr(cycle, "tier_of", lambda config, base, head, cwd=None: verdicts[head])
    assert cards.is_small("Folders: web/\npredicted: S, 20 min") and not cards.is_small("predicted: M, 2 h")
    assert not cards.is_small("")
    assert cards.tiny_reasons(config, "predicted: S, 20 min", "card/tiny") == []
    assert cards.tiny_reasons(config, "predicted: M, 2 h", "card/big") == [
        "its predicted size is not S", "its diff is SMALL: 12 non-test code lines, over 10"]


def test_auto_start_off_leaves_every_card_to_the_lead(lead_env):
    lines = cards.lead_lines({**CONFIG, "cards": {"auto_start": "off"}}, queue_items(), NOW)
    assert lead_env == []
    assert lines[0].startswith("queued: #14 builder-2: the login form, and 1 more of your cards, is ready while "
                               "builder-2, builder-3 are free")


def test_no_queued_line_while_the_lead_has_work_running_and_no_helper_is_free(lead_env, monkeypatch):
    monkeypatch.setattr(cards, "live_helpers", lambda config, lead: [])
    assert cards.lead_lines(CONFIG, queue_items(), NOW) == []
    idle = queue_items({16: item(16, "Done", "builder-4: the api", state="CLOSED", reason="COMPLETED")})
    assert cards.lead_lines(CONFIG, idle, NOW)[0].endswith(
        "is ready while none of your cards is in progress: hand it out now with `colony card next --start`")


def test_a_queue_behind_busy_helpers_asks_for_more_helpers_while_this_computer_has_room(lead_env, monkeypatch):
    """The 2026-12-01 trace: one helper ran operator's 8 cards one after another, since the lead heard nothing while
    its only helper was busy, though the computer had room for more."""
    monkeypatch.setattr(cards, "live_helpers", lambda config, lead: ["builder-4"])
    monkeypatch.setattr(cards, "helper_room", lambda config: 3)
    assert cards.lead_lines(CONFIG, queue_items(), NOW) == [
        "queued: #14 builder-2: the login form, and 1 more of your cards, is ready while every helper of yours is busy "
        "and this computer has room for 3 more: open 2 with `colony helpers 2 --open`, then hand it out now with "
        "`colony card next --start`"]


def test_the_leads_wait_names_a_live_helper_whose_card_is_done_with_no_next_card_once(lead_env):
    # builder-2's #12 landed and #14 waits for it in To do, so it has a next card; builder-3's #20 is done and it
    # has nothing open; builder-4 is still on #16.
    found = queue_items({12: item(12, "Done", "builder-2: the schema", state="CLOSED", reason="COMPLETED"),
                         20: item(20, "Done", "builder-3: the export", state="CLOSED", reason="COMPLETED")})
    found = [entry for entry in found if entry["number"] != 15]
    assert cards.done_lines(CONFIG, found, NOW) == []  # #4286: it closes only after p35's idle half hour
    assert cards.done_lines(CONFIG, found, NOW + timedelta(minutes=30)) == [
        "#20 done: builder-3 has had no card anywhere for 30 minutes, one of p35's reasons to close a helper: "
        "close it with `colony stop builder-3`, or hand it a card"]
    assert cards.done_lines(CONFIG, found, NOW + timedelta(minutes=40)) == []
    # Another lead's done card never counts as this lead's.
    other = [item(30, "Done", "builder-2: theirs", lead="ben-lead", state="CLOSED")]
    assert cards.done_lines(CONFIG, other, NOW) == []



def test_4259_a_helper_is_not_named_for_closing_while_its_lead_has_a_ready_card_it_may_take(lead_env):
    """#4259: the lead's wait named a helper that finished its card for `colony stop` while a ready card waited, so
    the lead closed it and opened another for that card. Only a ready card titled for another live helper doesn't
    count, since that card waits for its own helper."""
    found = queue_items({20: item(20, "Done", "builder-3: the export", state="CLOSED", reason="COMPLETED"),
                         15: item(15, "To do", "the import", body="Folders: web/")})
    assert cards.done_lines(CONFIG, found, NOW) == []
    named = queue_items({20: item(20, "Done", "builder-3: the export", state="CLOSED", reason="COMPLETED"),
                         15: item(15, "To do", "builder-2: the import", body="Folders: web/")})
    named = [entry for entry in named if entry["number"] != 14]
    assert cards.done_lines(CONFIG, named, NOW) == []
    assert cards.done_lines(CONFIG, named, NOW + timedelta(minutes=30)) == [
        "#20 done: builder-3 has had no card anywhere for 30 minutes, one of p35's reasons to close a helper: "
        "close it with `colony stop builder-3`, or hand it a card"]

def test_the_stale_check_carries_the_done_helper_reminder(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))  # its state file goes to a home of its own, never the real ~/.colony
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(board, "find_board", lambda config: {"id": "B"})
    monkeypatch.setattr(board, "items", lambda found: [])
    monkeypatch.setattr(cards, "lead_lines", lambda config, items, now: [])
    monkeypatch.setattr(cards, "done_lines", lambda config, items, now: ["#20 done: builder-3 …"])
    assert cycle.stale_lines(CONFIG, NOW) == ["#20 done: builder-3 …"]


def test_a_card_whose_wait_closed_without_landing_is_named_once(lead_env):
    found = queue_items({18: item(18, "To do", state="CLOSED", reason="NOT_PLANNED"),
                           19: item(19, "To do", "builder-3: the import", body="Waits for: #18, #12")})
    lines = cards.lead_lines(CONFIG, found, NOW)
    assert ("#19 waits for #18, which closed without landing: change its wait with `colony card waits 19 <cards>`, "
            "or close it") in lines
    assert not any(line.startswith("#19") for line in cards.lead_lines(CONFIG, found, NOW + timedelta(minutes=10)))


def test_another_leads_cards_and_hack_mode_give_no_queue_lines(lead_env):
    theirs = [item(15, "To do", "builder-3: x", lead="sam-lead")]
    assert cards.lead_lines(CONFIG, theirs, NOW) == []
    assert cards.lead_lines({**CONFIG, "project": {**CONFIG["project"], "mode": "hack"}}, queue_items(), NOW) == []


def node(number, status, title, body="", helper="", state="OPEN"):
    """One board item as the items query answers it, with its body."""
    values = [{"name": status, "field": {"name": "Status"}}, {"text": "ana-lead", "field": {"name": "Lead"}},
              {"text": helper, "field": {"name": "Helper"}}]
    return {"id": f"I{number}", "content": {"number": number, "url": f"u/{number}", "state": state, "title": title,
                                            "body": body}, "fieldValues": {"nodes": values}}


def test_the_stale_check_carries_the_queue_lines_after_the_stale_ones(gh, lead_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    gh.answer("project list", LISTED)
    gh.answer("items(first", items_answer(node(15, "To do", "builder-3: the export button", "Folders: web/")))
    assert cycle.stale_lines(CONFIG, NOW) == [
        "queued: #15 builder-3: the export button is ready while builder-2, builder-3 are free: hand it out now with "
        "`colony card next --start`"]
    monkeypatch.setattr(cards, "lead_lines", lambda *args: (_ for _ in ()).throw(cli.ColonyError("no presence")))
    assert cycle.stale_lines(CONFIG, NOW) == []  # a broken queue check never stops the stale lines


def test_card_next_lists_the_queue_and_start_hands_the_first_ready_card_to_a_free_helper(gh, lead_env,  # noqa: F811
                                                                                        capsys):
    gh.answer("project list", LISTED)
    gh.answer("items(first", items_answer(
        node(12, "Done", "builder-9: the base", state="CLOSED"),
        node(14, "To do", "builder-2: the login form", "Waits for: #12"),
        node(15, "To do", "builder-3: the export button", "Waits for: #17"),
        node(17, "In progress", "builder-2: the api", helper="builder-2")))
    args = parse("card", "next")
    assert args.run(CONFIG, args) == 0
    assert capsys.readouterr().out.splitlines() == [
        "ready: #14 builder-2: the login form, since #12 landed",
        "waiting: #15 builder-3: the export button: waits for #17"]
    # builder-2 is busy on #17, so the first free helper takes #14.
    args = parse("card", "next", "--start")
    assert args.run(CONFIG, args) == 0
    assert lead_env == [(14, "builder-3")]
    assert capsys.readouterr().out.strip() == "#14 started for builder-3, in place of builder-2"
    args = parse("card", "next", "--start", "--helper", "builder-7")
    assert args.run(CONFIG, args) == 0
    assert lead_env[-1] == (14, "builder-7")


def test_card_next_start_skips_a_card_another_live_helper_holds(gh, lead_env, capsys):  # noqa: F811
    gh.answer("project list", LISTED)
    gh.answer("items(first", items_answer(node(14, "To do", "the login form", helper="builder-3"),
                                          node(15, "To do", "the export button")))
    args = parse("card", "next", "--start")  # builder-2 is the first free helper, and builder-3 holds #14
    assert args.run(CONFIG, args) == 0
    assert lead_env == [(15, "builder-2")]
    assert capsys.readouterr().out.splitlines() == [
        "#14 is ready, but builder-3, its Helper, holds it, so it stays with that helper", "#15 started for builder-2"]


def test_card_next_leaves_out_a_card_a_take_owes_its_board_mark(gh, lead_env, capsys):  # noqa: F811
    gh.answer("project list", LISTED)
    gh.answer("items(first", items_answer(node(14, "To do", "the login form"), node(15, "To do", "the export button")))
    board.owe(CONFIG, 14, [("Status", "In progress"), ("Helper", "builder-2")])  # its take met GitHub's rate limit
    args = parse("card", "next")
    assert args.run(CONFIG, args) == 0
    assert capsys.readouterr().out.splitlines() == ["ready: #15 the export button"]
    args = parse("card", "next", "--start")  # before, #14 still read To do, so it went to a second helper
    assert args.run(CONFIG, args) == 0
    assert lead_env == [(15, "builder-2")]


def test_card_next_start_hands_the_card_to_a_warm_helper_still_priming_before_any_new_one_opens(  # noqa: F811
        gh, lead_env, monkeypatch, capsys):
    from colony import capacity

    gh.answer("project list", LISTED)
    gh.answer("items(first", items_answer(node(14, "To do", "the login form"),
                                          node(17, "In progress", "builder-2: the api", helper="builder-2"),
                                          node(18, "In progress", "builder-3: the docs", helper="builder-3")))
    monkeypatch.setattr(capacity, "live_statuses", lambda config: [])
    args = parse("card", "next", "--start")
    with pytest.raises(cli.ColonyError, match="no helper of yours is free"):
        args.run(CONFIG, args)
    # builder-6 opened warm a minute ago, and shows no status yet: it takes the card.
    wait.write_json(capacity.state(CONFIG["project"]["name"], "warm"),
                    {"ana-lead": {"names": {"builder-6": datetime.now(timezone.utc).timestamp() - 60}}})
    assert args.run(CONFIG, args) == 0
    assert lead_env == [(14, "builder-6")]


def test_start_card_retitles_a_card_for_another_helper_then_posts_the_start_line_and_marks_it(gh, monkeypatch):  # noqa: F811
    posted, marked = [], []
    monkeypatch.setattr(wait, "post", lambda config, args: posted.append((args.card, args.to, args.sentence)) or
                        print(f"#{args.card} for {args.to}: start: this card (from ana-lead)"))
    monkeypatch.setattr(board, "set_fields", lambda config, number, pairs: marked.append((number, pairs)))
    printed = cards.start_card(CONFIG, 14, "builder-3", "builder-2: the login form")
    assert gh.called("issue", "edit") == [["issue", "edit", "14", "--repo", "acme/demo", "--title",
                                           "builder-3: the login form"]]
    assert posted == [(14, "builder-3", "start: this card")]
    assert marked == [(14, [("Status", "In progress"), ("Helper", "builder-3")])]
    assert printed == "#14 for builder-3: start: this card (from ana-lead)"


# The files a branch changed


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A clone of a bare origin at .../acme/demo, with main pushed and a helper's branch builder-2/41 that changed
    a.txt and added src/new.py, pushed, then one more commit not pushed and one file not committed."""
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    origin = tmp_path / "acme" / "demo"
    origin.mkdir(parents=True)
    git(origin, "init", "-q", "--bare", "-b", "main")
    root = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(origin), str(root))
    (root / "a.txt").write_text("a\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    git(root, "push", "-q", "origin", "main")
    git(root, "checkout", "-qb", "builder-2/41")
    (root / "a.txt").write_text("b\n")
    (root / "src").mkdir()
    (root / "src" / "new.py").write_text("x = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "the change")
    git(root, "push", "-q", "-u", "origin", "builder-2/41")
    (root / "src" / "more.py").write_text("y = 2\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "not pushed")
    (root / "notes.txt").write_text("draft\n")
    return root


MAIN = {**CONFIG, "project": {**CONFIG["project"], "base": "main"}}


@pytest.mark.parametrize("url, same", [
    ("C:\\src\\acme\\demo", True), ("C:\\src\\Acme\\Demo.git", True), ("git@github.com:acme/demo.git", True),
    ("https://github.com/acme/demo", True), ("C:\\src\\acme\\other", False), ("https://github.com/acme/demos", False)])
def test_same_repo_reads_an_origin_by_its_address_a_windows_paths_backslashes_as_slashes(clone, url, same):
    git(clone, "remote", "set-url", "origin", url)
    assert cards.same_repo(MAIN, clone) is same


def test_a_branchs_changed_files_come_from_its_diff_with_what_is_left_out_named(clone):
    count, label, text = cards.files_report(MAIN, clone, body="Folders: src/")
    assert count == 3
    assert label == "changed files: 3, from git diff origin/main...builder-2/41"
    assert text.splitlines()[:3] == ["M a.txt", "A src/more.py", "A src/new.py"]
    assert "Not committed, so not on the branch: notes.txt" in text
    assert "Not pushed: HEAD is 1 commit ahead of origin/builder-2/41: push it" in text
    assert "Outside the card's planned paths (src/): a.txt" in text
    # The pushed branch alone, as the lead reads it from origin.
    count, label, text = cards.files_report(MAIN, clone, head="origin/builder-2/41")
    assert (count, text) == (2, "M a.txt\nA src/new.py")


def test_a_helpers_done_line_carries_its_changed_files_and_other_lines_carry_none(gh, clone, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append(body) or 41)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.chdir(clone)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    gh.answer("issue view 41", {"body": "Folders: src/"})
    wait.post(MAIN, Namespace(card=41, to="lead", sentence="done, builder-2/41 pushed, fast check: passed",
                              urgent=False))
    body = sent[0]
    assert body.startswith("for lead: done, builder-2/41 pushed, fast check: passed (from builder-2)")
    assert "attached: changed files: 3, from git diff origin/main...builder-2/41" in body
    assert "A src/new.py" in body and "Outside the card's planned paths (src/): a.txt" in body
    assert wait.strip_extras(body).strip() == "for lead: done, builder-2/41 pushed, fast check: passed (from builder-2)"
    wait.post(MAIN, Namespace(card=41, to="lead", sentence="question: keep it? I'm going with yes", urgent=False))
    assert "changed files" not in sent[1]



def test_a_bug_cards_done_line_carries_its_reproductions_verdict(gh, clone, monkeypatch):  # noqa: F811
    """A bug card's done line says whether its fix was seen failing before and passing after, from the runs `colony
    check reproduce` recorded, so the lead's digest shows it; the card is read once, for the verdict and the files."""
    from colony import checks

    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append(body) or 41)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.chdir(clone)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    bug = {"title": "builder-2: fix: the week never drafts", "body": "Folders: src/"}
    gh.answer("issue view 41", bug, once=True)
    done = "done, builder-2/41 pushed, fast check: passed"
    wait.post(MAIN, Namespace(card=41, to="lead", sentence=done, urgent=False))
    assert sent[0].startswith(f"for lead: {done} (reproduction: no reproduction recorded: no `colony check "
                              "reproduce` run) (from builder-2)")
    head, base = (git(clone, "rev-parse", ref) for ref in ("HEAD", "origin/main"))
    for commit_, exit_ in ((base, 1), (head, 0)):
        checks.record(checks.colony_home(MAIN), commit_, {
            "kind": "reproduce", "card": 41, "command": "pytest -k week", "commit": commit_, "exit": exit_,
            "tree": git(clone, "rev-parse", f"{commit_}^{{tree}}"), "dirty": False, "matches": True})
    gh.answer("issue view 41", bug, once=True)
    wait.post(MAIN, Namespace(card=41, to="lead", sentence=done, urgent=False))
    assert sent[1].startswith(f"for lead: {done} (reproduction: reproduced and fixed: failed at {base[:7]}, passes "
                              f"at {head[:7]}) (from builder-2)")
    assert "attached: changed files: 3" in sent[1]
    assert len(gh.called("issue", "view", "41")) == 2  # one read per done line
    # A card that is not a bug card carries no verdict.
    gh.answer("issue view 41", {"title": "builder-2: the export", "body": "Folders: src/"})
    wait.post(MAIN, Namespace(card=41, to="lead", sentence=done, urgent=False))
    assert "reproduction" not in sent[2]


BOARD_ON = {**MAIN, "features": {"board": True}}  # a done line takes a next card only where the config has a board


def test_4259_a_helpers_done_line_takes_its_leads_next_ready_card_with_no_start_line(gh, clone, monkeypatch,  # noqa: F811
                                                                                     capsys):
    """#4259: a helper that finished its card waited idle until its lead handed out the next one, or was closed, so a
    lead reopened helpers card after card. Its done line now takes the lead's next ready card, as `colony take` does,
    and tells the lead in one `took:` line on that card."""
    sent, taken = [], []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append((card, body)) or card)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.chdir(clone)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    gh.answer("issue view 41", {"body": "Folders: src/"})
    queue = [item(15, "To do", "builder-3: the export", body="Folders: web/"),  # builder-3's, which is live
             item(16, "To do", "the import", body="Folders: src/"),
             item(17, "To do", "the report", body="Folders: src/")]
    monkeypatch.setattr(board, "find_board", lambda config: {"id": "B"})
    monkeypatch.setattr(board, "items", lambda found: list(queue))
    monkeypatch.setattr(cards, "alive_helpers", lambda config: {"builder-2", "builder-3"})
    monkeypatch.setattr(cards, "posted_since_start", lambda config, number, lead: [])
    monkeypatch.setattr(cli, "take", lambda config, args: taken.append(args.card) or print(f"#{args.card} is yours"))
    wait.post(BOARD_ON, Namespace(card=41, to="lead", sentence="done, builder-2/41 pushed, fast check: passed",
                                  urgent=False))
    assert taken == [16]
    assert [card for card, _ in sent] == [41, 16]
    assert wait.strip_extras(sent[1][1]).strip() == \
        "for ana-lead: took: this card, my next after #41 (from builder-2)"
    assert "#16 is yours" in capsys.readouterr().out
    queue[1:] = []  # nothing of the lead's is ready for builder-2: it waits for a start line
    wait.post(BOARD_ON, Namespace(card=41, to="lead", sentence="done, builder-2/41 pushed, fast check: passed",
                                  urgent=False))
    assert taken == [16] and len(sent) == 3
    assert "Nothing of your lead's is ready: wait for its next start line." in capsys.readouterr().out


def test_4286_an_idle_helper_moves_to_a_lead_of_its_person_with_ready_cards_and_no_free_helper(
        gh, clone, monkeypatch, capsys, tmp_path):  # noqa: F811
    """#4286, standing order p35: a helper whose lead had nothing ready sat idle until it was closed, while another
    lead of the same person had ready cards and no free helper. It now moves there itself, keeping its session: its
    wait, status and later commands follow the move, each lead hears one line, and it takes the new lead's card."""
    from colony import presence

    sent, taken = [], []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append((to, card, body)) or card)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.chdir(clone)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    alive = [presence.Status("builder-2", "helper", person="ana", lead="ana-lead"),
             presence.Status("ana-lead", "lead", person="ana"),
             presence.Status("ana-api-lead", "lead", person="ana"),
             presence.Status("builder-5", "helper", person="ana", lead="ana-api-lead"),  # busy on #30
             presence.Status("ana-docs-lead", "lead", person="ana"),
             presence.Status("builder-6", "helper", person="ana", lead="ana-docs-lead"),  # free: #61 waits for it
             presence.Status("bob-lead", "lead", person="bob")]  # another person's lead never takes ana's helper
    queue = [item(30, "In progress", "builder-5: the api", lead="ana-api-lead", helper="builder-5"),
             item(50, "To do", "the endpoint", lead="ana-api-lead", body="Folders: api/"),
             item(40, "To do", "the bob card", lead="bob-lead"),
             item(61, "To do", "the docs", lead="ana-docs-lead")]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], []))
    monkeypatch.setattr(board, "find_board", lambda config: {"id": "B"})
    monkeypatch.setattr(board, "items", lambda found: list(queue))
    monkeypatch.setattr(cards, "posted_since_start", lambda config, number, lead: [])
    monkeypatch.setattr(cli, "take", lambda config, args: taken.append((args.card, os.environ[wait.LEAD_ENV])))
    wait.post(BOARD_ON, Namespace(card=41, to="lead", sentence="done, builder-2/41 pushed, fast check: passed",
                                  urgent=False))
    assert taken == [(50, "ana-api-lead")]  # its take checks the new lead's folders
    assert wait.moved_lead("demo", "builder-2", "ana-lead") == "ana-api-lead"
    assert [(to, card) for to, card, _ in sent] == [("ana-lead", 41), ("ana-lead", None), ("ana-api-lead", None),
                                                    ("ana-api-lead", 50)]
    assert "moved: builder-2 is yours now, from ana-lead" in sent[2][2]
    assert "Moved to ana-api-lead" in capsys.readouterr().out
    assert presence.mine(BOARD_ON, Namespace(person="ana"), "builder-2", "helper", "ana-lead").lead == "ana-api-lead"

def said(sender, line):
    """One card comment as GitHub returns it: the line, then its sender's note."""
    return {"body": f"{line}\n\n{transport.sender_note({'from': sender})}"}


def test_two_helpers_finishing_together_on_one_computer_never_take_the_same_next_card(gh, monkeypatch):  # noqa: F811
    """Trial c-bunch-1: three builders finished within seconds and each took #4639, then #4640, then #4641, and built
    each. On one computer the board read and the take now run under one lock, so the second helper reads the board
    after the first one's mark and claim: each card ends with exactly one builder, and nobody loses a claim."""
    import copy
    import threading
    import time

    state = {16: item(16, "To do", "the import", body="Folders: src/"),
             17: item(17, "To do", "the report", body="Folders: src/")}
    claims = {16: [], 17: []}

    def items(found):
        seen = copy.deepcopy(list(state.values()))
        time.sleep(0.05)  # GitHub's answer takes a while: without the lock both helpers read the same board
        return seen

    def take(config, args):
        time.sleep(0.05)
        state[args.card]["fields"].update(status="In progress", helper=threading.current_thread().name)
        print(f"#{args.card} is yours")

    monkeypatch.setattr(board, "find_board", lambda config: {"id": "B"})
    monkeypatch.setattr(board, "items", items)
    monkeypatch.setattr(cards, "alive_helpers", lambda config: {"builder-2", "builder-3"})
    monkeypatch.setattr(cards, "posted_since_start", lambda config, number, lead: list(claims[number]))
    monkeypatch.setattr(cards, "claimants", lambda config, number, lead, comments=None: list(claims[number]))
    monkeypatch.setattr(cli, "take", take)
    monkeypatch.setattr(wait, "post", lambda config, args: claims[args.card].append(threading.current_thread().name))
    said_back = {}
    runs = [threading.Thread(name=me, target=lambda me=me: said_back.update(
        {me: cards.take_next(BOARD_ON, me, "ana-lead", 41)})) for me in ("builder-2", "builder-3")]
    for run in runs:
        run.start()
    for run in runs:
        run.join()
    assert sorted(len(names) for names in claims.values()) == [1, 1]  # one claim on each card
    assert {state[16]["fields"]["helper"], state[17]["fields"]["helper"]} == {"builder-2", "builder-3"}
    assert not any("not mine" in text for text in said_back.values())


def test_a_lost_claim_is_given_up_by_the_same_rule_on_both_sides_and_the_loser_takes_the_next_card(
        gh, monkeypatch):  # noqa: F811
    """Across computers no lock is shared, so the `took:` line is a claim read back after it is posted: builder-3, on
    another computer, claimed #16 between builder-2's board read and builder-2's own claim. The earliest claim wins:
    builder-2 gives #16 up, puts its Helper field back to builder-3, says so in one line and takes #17; builder-3,
    reading the same comments, keeps #16."""
    queue = [item(16, "To do", "the import", body="Folders: src/"),
             item(17, "To do", "the report", body="Folders: src/")]
    took, marks, taken = "for ana-lead: took: this card, my next after #{} (from {})", [], []
    monkeypatch.setattr(board, "find_board", lambda config: {"id": "B"})
    monkeypatch.setattr(board, "items", lambda found: list(queue))
    monkeypatch.setattr(board, "set_fields", lambda config, number, pairs: marks.append((number, pairs)))
    monkeypatch.setattr(cards, "alive_helpers", lambda config: {"builder-2", "builder-3"})
    monkeypatch.setattr(cli, "take", lambda config, args: taken.append(args.card) or print(f"#{args.card} is yours"))
    monkeypatch.setattr(wait, "post", lambda config, args: None)
    gh.answer("issue view 16", {"comments": []}, once=True)  # its holder check, before builder-3's claim landed
    gh.answer("issue view 16", {"comments": [said("ana-lead", "for builder-1: start: this card (from ana-lead)"),
                                             said("ana-lead", "for builder-1: stop: it moves on (from ana-lead)"),
                                             said("builder-3", took.format(40, "builder-3")),
                                             said("builder-2", took.format(41, "builder-2"))]})
    out = cards.take_next(BOARD_ON, "builder-2", "ana-lead", 41)
    assert taken == [16, 17]
    assert marks == [(16, [("Helper", "builder-3")])]
    assert out.splitlines()[0] == "#16 is builder-3's, not mine: its claim came first, so I don't build it."
    assert "#17 is yours" in out
    assert cards.claim_holder(BOARD_ON, 16, "ana-lead", "builder-3", {"builder-2", "builder-3"}) == "builder-3"
    # A claim of a helper that stopped running counts for nothing, and the lead's start line hands the card afresh.
    assert cards.claim_holder(BOARD_ON, 16, "ana-lead", "builder-2", {"builder-2"}) == "builder-2"
    restart = [said("builder-3", took.format(40, "builder-3")),
               said("ana-lead", "for builder-2: start: this card (from ana-lead)")]
    assert cards.claimants(BOARD_ON, 16, "ana-lead", restart) == ["builder-2"]


def test_take_refuses_a_card_another_live_helper_claimed_first(monkeypatch):
    """`colony take`, which the lean start runs too, reads the card's claims with its body and refuses a card another
    live helper claimed first, so a helper never builds a card it does not hold."""
    from colony import folders, hosting, presence

    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    found = {"body": "Folders: src/", "comments": [said("builder-3", "for ana-lead: took: this card (from builder-3)")]}
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps(found))
    monkeypatch.setattr(presence, "everyone", lambda config: ([presence.Status("builder-3", "helper")], [], ""))
    monkeypatch.setattr(folders, "take_refusal", lambda *args: "")
    monkeypatch.setattr(hosting, "misplaced", lambda *args: "")
    monkeypatch.setattr(cards, "refuse_waiting", lambda *args: None)
    monkeypatch.setattr(cards, "refuse_unsized", lambda *args: None)
    monkeypatch.setattr(board, "set_fields", lambda *args: pytest.fail("a refused take marks nothing"))
    with pytest.raises(cli.ColonyError, match=r"^#16 is builder-3's: its claim, a start line or a `took:` line, came "
                                              r"first, so don't build it; wait for your next card$"):
        cli.take(BOARD_ON, Namespace(card=16))


UI_CARD = ("Folders: src/\n\nExperience:\n- First: the new list\n- Words: \"Your files\"\n- Main action: Add a file\n"
           "- Hidden: old files\n- Layout: one column")


def shots(folder, *names):
    """Screenshot files in `folder`, as a builder saves them, and their paths."""
    folder.mkdir(exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"\x89PNG " + name.encode())
    return [str(folder / name) for name in names]


def test_a_ui_cards_done_line_is_refused_without_a_screenshot_at_each_width_and_theme(gh, clone, monkeypatch,  # noqa: F811
                                                                                      tmp_path):
    """Card 3860: a builder handed over screens it never looked at. On a card that touches [gate] ui_paths, the done
    line carries a desktop and a phone screenshot in light and dark, each named by its width and theme, saved on the
    card's branch as `colony image` saves one, with the card's Experience brief quoted under it."""
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append(body) or 41)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.chdir(clone)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    gh.answer("issue view 41", {"body": UI_CARD})
    config = {**MAIN, "project": {**MAIN["project"], "worktrees": str(tmp_path / "trees")},
              "gate": {"ui_paths": ["src/"]}}
    done = "done, builder-2/41 pushed, fast check: passed"
    with pytest.raises(cli.ColonyError, match=re.escape(
            "#41 touches [gate] ui_paths, so its done line carries --shots, a screenshot of each changed screen at "
            "each width and theme, named by them, such as list-desktop-light.png: none for desktop light, desktop "
            "dark, phone light, phone dark")):
        wait.post(config, Namespace(card=41, to="lead", sentence=done, urgent=False))
    partial = shots(tmp_path / "shots", "list-desktop-light.png", "list-phone-light.png")
    with pytest.raises(cli.ColonyError, match="none for desktop dark, phone dark$"):
        wait.post(config, Namespace(card=41, to="lead", sentence=done, urgent=False, shots=partial))
    assert sent == []
    full = partial + shots(tmp_path / "shots", "list-desktop-dark.png", "list-phone-dark.png")
    wait.post(config, Namespace(card=41, to="lead", sentence=done, urgent=False, shots=full))
    body = sent[0]
    assert wait.strip_extras(body).strip() == f"for lead: {done} (from builder-2)"
    assert "screenshots on card/41: .colony/images/41/list-desktop-light.png" in body
    assert "Experience:\n- First: the new list" in body  # the brief, quoted under the line
    origin = tmp_path / "acme" / "demo"
    saved = subprocess.run(["git", "show", "card/41:.colony/images/41/list-phone-dark.png"], cwd=origin,
                           capture_output=True, check=True).stdout
    assert saved == b"\x89PNG list-phone-dark.png"
    # a question needs no screenshots, and a card outside ui_paths takes a done line as before
    wait.post(config, Namespace(card=41, to="lead", sentence="question: keep it? I'm going with yes", urgent=False))
    gh.answer("issue view 42", {"body": "Folders: docs/"})
    wait.post(config, Namespace(card=42, to="lead", sentence="done, builder-2/42 pushed, fast check: passed",
                                urgent=False))
    assert len(sent) == 3 and "screenshots" not in sent[2]


@pytest.fixture
def ui_post(gh, clone, monkeypatch, tmp_path):  # noqa: F811
    """A helper, builder-2, posting on card 41, a UI card under `[gate] ui_paths`: the config, and the bodies sent."""
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append(body) or 41)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.chdir(clone)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    gh.answer("issue view 41", {"body": UI_CARD})
    config = {**MAIN, "project": {**MAIN["project"], "worktrees": str(tmp_path / "trees")},
              "gate": {"ui_paths": ["src/"]}}
    return config, sent


DONE_41 = "done, builder-2/41 pushed, fast check: passed"
FOUR = ("list-desktop-light.png", "list-desktop-dark.png", "list-phone-light.png", "list-phone-dark.png")


def card_commits(tmp_path) -> list[str]:
    """The commits on origin's card/41 that main lacks, newest first; none while there is no card/41."""
    log = subprocess.run(["git", "log", "--format=%s", "main..card/41", "--"], cwd=tmp_path / "acme" / "demo",
                         capture_output=True, text=True)
    return log.stdout.split("\n")[:-1] if log.returncode == 0 else []


def test_a_done_line_with_no_ui_paths_and_no_shots_never_reads_its_card_from_github(gh, clone, monkeypatch):  # noqa: F811
    """#343's review, finding 1: a done line read its card from GitHub for its UI checks on every project, so a
    GitHub hiccup refused a done line that sent fine before. It reads the card only when [gate] ui_paths is set or
    --shots is given."""
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append(body) or 41)
    monkeypatch.setattr(wait, "in_review", lambda config, card: None)
    monkeypatch.setattr(cards, "done_files", lambda config, card, text, cwd=None, body=None: text)  # its own read, which copes
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")

    def down(*args, **kwargs):
        raise wait.GhError("gh issue view failed: GitHub is down")

    monkeypatch.setattr(wait, "gh", down)
    wait.post(MAIN, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False))
    assert sent == [f"for lead: {DONE_41} (from builder-2)"]


def test_a_done_line_whose_card_github_does_not_return_goes_with_a_note_unless_it_carries_shots(ui_post, monkeypatch,
                                                                                                 tmp_path, capsys):
    """#376's review, open 2: with [gate] ui_paths set, a GitHub failure reading the card refused every helper's done
    line, on a card with no screens too. With no --shots it now goes, saying the UI card check didn't run; screenshots
    are checked against the card, so a line with --shots still waits for it."""
    config, sent = ui_post
    monkeypatch.setattr(cards, "done_files", lambda config, card, text, cwd=None, body=None: text)

    def down(*args, **kwargs):
        raise wait.GhError("gh issue view failed: GitHub is down")

    monkeypatch.setattr(wait, "gh", down)
    with pytest.raises(wait.GhError, match="GitHub is down"):
        wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False,
                                    shots=shots(tmp_path / "shots", *FOUR)))
    assert sent == [] and card_commits(tmp_path) == []
    wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False))
    assert sent == [f"for lead: {DONE_41}{wait.UI_UNCHECKED} (from builder-2)"]
    assert "could not read #41 from GitHub, so its done line goes without the UI card check: gh issue view failed: " \
           "GitHub is down" in capsys.readouterr().err
    # only a done line gets the note
    wait.post(config, Namespace(card=41, to="lead", sentence="question: keep it? I'm going with yes", urgent=False))
    assert sent[1] == "for lead: question: keep it? I'm going with yes (from builder-2)"


def test_a_done_line_whose_send_fails_keeps_its_screenshots_and_its_retry_pushes_nothing_new(ui_post, monkeypatch,
                                                                                            tmp_path):
    """#343's review, finding 2: the screenshots are pushed before the line goes, so the line never names a file its
    branch lacks. A send that fails leaves them on card/41, and the retry, the same command again, goes through
    without a second commit."""
    config, sent = ui_post
    files = shots(tmp_path / "shots", *FOUR)
    real = transport.send

    def fails(config, to, body, card=None):
        raise cli.ColonyError("gh issue comment failed: timeout")

    monkeypatch.setattr(transport, "send", fails)
    with pytest.raises(cli.ColonyError, match="timeout"):
        wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False, shots=files))
    monkeypatch.setattr(transport, "send", real)
    assert card_commits(tmp_path) == ["card #41: add " + ", ".join(FOUR)]
    wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False, shots=files))
    assert len(sent) == 1 and "screenshots on card/41" in sent[0]
    assert card_commits(tmp_path) == ["card #41: add " + ", ".join(FOUR)]


def test_shots_on_a_card_that_is_no_ui_card_are_refused_and_nothing_is_saved(ui_post, gh, tmp_path):  # noqa: F811
    """#343's review, finding 3: --shots on a card outside ui_paths with no Redesign: line saved the files with no
    check."""
    config, sent = ui_post
    gh.answer("issue view 42", {"body": "Folders: docs/"})
    with pytest.raises(cli.ColonyError, match=re.escape(
            "#42 is no UI card: it neither touches [gate] ui_paths nor has a Redesign: line, so its done line "
            "carries no --shots")):
        wait.post(config, Namespace(card=42, to="lead", sentence="done, builder-2/42 pushed", urgent=False,
                                    shots=shots(tmp_path / "shots", *FOUR)))
    assert sent == []
    missing = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "card/42"], cwd=tmp_path / "acme" / "demo")
    assert missing.returncode != 0


def test_a_dry_run_done_line_checks_its_screenshot_files_as_the_real_one_does(ui_post, tmp_path):
    """#343's review, finding 4: a dry run checked the widths and themes but not the files, so it passed a line the
    real run refuses. It saves nothing either way."""
    config, sent = ui_post
    files = shots(tmp_path / "shots", *FOUR[:3]) + [str(tmp_path / "shots" / "list-phone-dark.txt")]
    (tmp_path / "shots" / "list-phone-dark.txt").write_text("not an image")
    with pytest.raises(cli.ColonyError, match=r"list-phone-dark\.txt is not an image file"):
        wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False, shots=files, dry_run=True))
    good = shots(tmp_path / "shots", *FOUR)
    wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False, shots=good, dry_run=True))
    assert sent == [] and card_commits(tmp_path) == []


def test_two_screenshots_saved_under_one_name_are_refused_before_anything_is_saved(ui_post, tmp_path):
    """#343's review, finding 5: two files with one name, from two folders, overwrote each other on card/41. Names
    that differ only in case are the same file on Windows and macOS, so they collide too."""
    config, sent = ui_post
    a = shots(tmp_path / "a", *FOUR)
    b = shots(tmp_path / "b", "List-Desktop-Light.png")
    with pytest.raises(cli.ColonyError, match=re.escape(
            f"{a[0]} and {b[0]} would both be saved as .colony/images/41/List-Desktop-Light.png: rename one")):
        wait.post(config, Namespace(card=41, to="lead", sentence=DONE_41, urgent=False, shots=a + b))
    assert sent == [] and card_commits(tmp_path) == []


@pytest.mark.parametrize("after", ["Done when:\n- the list shows", "\nDone when:\n- the list shows",
                                   "- Done when: the list shows"])
def test_a_brief_ends_at_the_next_label_with_or_without_a_blank_line(after):
    """#343's review, finding 7: with no blank line between the brief and `Done when:`, the brief quoted under the
    done line took in the whole done-when list."""
    brief = UI_CARD.split("\n\n", 1)[1]
    assert cards.brief_of(f"{UI_CARD}\n{after}") == brief
    assert cards.brief_of(f"{UI_CARD}\n  and two columns at desktop width\n{after}") == \
        f"{brief}\n  and two columns at desktop width"  # a line indented under a part stays in it


@pytest.mark.parametrize("line", ["https://example.com/week-sketch.png", "Note the week: it starts on Monday",
                                  "the week beside the list: two columns"])
def test_a_brief_keeps_a_link_or_a_sentence_with_a_colon_and_still_ends_at_a_label(line):
    """#376's review, nit 4: a URL or a sentence with a colon after its first words, unindented under a part, read as
    a label of another kind and ended the brief early. A label is one or two words and a colon."""
    brief = UI_CARD.split("\n\n", 1)[1]
    assert cards.brief_of(f"{UI_CARD}\n{line}\nDone when:\n- the list shows") == f"{brief}\n{line}"
    assert cards.brief_of(f"{UI_CARD}\n{line}\nWaits for: #12") == f"{brief}\n{line}"


def test_a_done_line_posted_from_another_folder_reads_the_pushed_card_branch(gh, clone, monkeypatch):  # noqa: F811
    # The helper posts from the main checkout, whose HEAD is main: the list comes from origin/builder-2/41.
    git(clone, "checkout", "-q", "main")
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    gh.answer("issue view 41", {"body": "Folders: src/"})
    body = cards.done_files(MAIN, 41, "for lead: done (from builder-2)", cwd=clone)
    assert "attached: changed files: 2, from git diff origin/main...builder-2/41" in body
    assert "A src/new.py" in body and "src/more.py" not in body  # the commit not pushed is not on origin
    # With no such branch on origin, the folder's own HEAD is read, as before.
    assert cards.card_head(clone, "builder-2", 99) == "HEAD"
    assert cards.card_head(clone, "", 41) == "HEAD"


def test_a_done_line_outside_a_clone_of_the_repo_goes_as_it_is(clone, capsys):
    other = {**MAIN, "project": {**MAIN["project"], "repo": "acme/other"}}
    assert cards.done_files(other, 41, "for lead: done (from builder-2)", cwd=clone) == "for lead: done (from builder-2)"
    no_base = {**MAIN, "project": {**MAIN["project"], "base": "nowhere"}}
    assert cards.done_files(no_base, 41, "for lead: done", cwd=clone) == "for lead: done"
    assert "the done line goes without its changed files" in capsys.readouterr().err


# Closing the cards GitHub left open


def test_tidy_closes_cards_whose_pull_request_merged_into_any_branch_and_cards_marked_done(gh, repo, capsys):  # noqa: F811
    quiet(gh, items=[card(30, "In review", "2026-11-04 10:00 UTC"),
                     card(31, "Done", "2026-11-04 10:00 UTC"),
                     card(32, "In progress", "2026-11-04 10:00 UTC"),
                     card(33, "In review", "2026-11-04 10:00 UTC", helper="builder-1"),
                     card(34, "Done", "2026-11-04 10:00 UTC", state="CLOSED", closed="2026-11-04T00:00:00Z")])
    gh.answer("pr list", [
        {"number": 90, "headRefName": "demo/batch-b1", "baseRefName": "integration", "state": "MERGED",
         "body": "## Cards\n- Closes #30, from `builder-1/30`"},
        {"number": 91, "headRefName": "demo/batch-b2", "baseRefName": "integration", "state": "OPEN",
         "body": "- Closes #32"},
        {"number": 92, "headRefName": "builder-1/33", "baseRefName": "integration", "state": "MERGED", "body": ""}])
    assert tidy.run_tidy(CONFIG, repo) == 0
    closed = gh.called("issue", "close")
    assert closed == [
        ["issue", "close", "30", "--repo", "acme/demo", "--reason", "completed", "--comment",
         "tidy: closed: #90 merged into integration, which finishes it; GitHub closes a card by itself only when a "
         "pull request merges into the default branch"],
        ["issue", "close", "31", "--repo", "acme/demo", "--reason", "completed", "--comment",
         "tidy: closed: its Status on the board is Done"],
        ["issue", "close", "33", "--repo", "acme/demo", "--reason", "completed", "--comment",
         "tidy: closed: #92 merged into integration, which finishes it; GitHub closes a card by itself only when a "
         "pull request merges into the default branch"]]
    listed = gh.called("pr", "list")
    assert len(listed) == 1 and listed[0][listed[0].index("--json") + 1] == \
        "headRefName,state,number,baseRefName,body,mergedAt"
    out = capsys.readouterr().out
    assert "finished cards closed: 3" in out
    assert "open cards per lead: ana-lead 3 → 1" in out


def test_tidy_closes_a_card_a_merged_pull_request_lists_though_the_board_read_lacks_it(gh, repo, capsys):  # noqa: F811
    # On 2026-12-02 tidy's board read lacked open card #2763, so the batch's tidy left it open though the batch pull
    # request that merged into dev said "- Closes #2763, from `builder-6/2763`".
    quiet(gh, items=[card(30, "In review", "2026-11-04 10:00 UTC")],
          issues=[{"number": 30, "title": "builder-1: card 30"}, {"number": 35, "title": "builder-6: move ids"},
                  {"number": 36, "title": "a bug a user reported"}, {"number": 37, "title": "Needs Ana"}])
    gh.answer("pr list", [{"number": 95, "headRefName": "demo/batch-b3", "baseRefName": "dev", "state": "MERGED",
                           "body": "## Cards\n- Closes #35, from `builder-6/35`\n- Closes #36\n- Closes #37"}])
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert gh.called("issue", "close") == [
        ["issue", "close", "35", "--repo", "acme/demo", "--reason", "completed", "--comment",
         "tidy: closed: #95 merged into dev, which finishes it; GitHub closes a card by itself only when a "
         "pull request merges into the default branch"]]  # a user's bug and a Needs issue stay open
    out = capsys.readouterr().out
    assert "finished cards closed: 1" in out and "open cards per lead: ana-lead 1 → 1" in out


def test_tidy_without_a_board_closes_the_open_cards_merged_pull_requests_finished(gh, repo, capsys):  # noqa: F811
    config = {**CONFIG, "features": {"board": False}}
    gh.answer("REOPENED_EVENT", reopens_answer())
    gh.answer("api repos/acme/demo", {"delete_branch_on_merge": True})
    gh.answer("issue list", [{"number": 40, "title": "builder-1: the form"}, {"number": 41, "title": "Needs Ana"},
                             {"number": 42, "title": "a bug a user reported"}])
    gh.answer("pr list", [{"number": 93, "headRefName": "builder-1/40", "baseRefName": "integration",
                           "state": "MERGED", "body": ""},
                          {"number": 94, "headRefName": "demo/batch-x", "baseRefName": "integration",
                           "state": "MERGED", "body": "Closes #41 and closes #42"}])
    assert tidy.run_tidy(config, repo, dry=True) == 0
    assert changes(gh) == []
    assert "#40: closed: #93 merged into integration" in capsys.readouterr().out
    assert tidy.run_tidy(config, repo) == 0
    assert [call[2] for call in gh.called("issue", "close")] == ["40"]  # a Needs issue and a user's bug stay open


def test_a_card_reopened_after_its_pull_request_merged_stays_open_until_a_newer_part_merges(gh, repo, capsys):  # noqa: F811
    """Regression (puffin-calendar #3701): tidy closed card #3631 at 13:32 for part 1's merged pull request, its lead
    reopened it at 13:47 since parts 2 and 3 were still to come, and tidy closed it again at 13:51 for the same
    pull request."""
    part_1 = {"number": 95, "headRefName": "builder-1/30", "baseRefName": "dev", "state": "MERGED", "body": "",
              "mergedAt": "2026-12-06T13:30:00Z"}
    quiet(gh, items=[card(30, "In review", "2026-11-04 10:00 UTC"), card(31, "Done", "2026-11-04 10:00 UTC")],
          reopens={30: "2026-12-06T13:47:00Z", 31: "2026-12-06T13:47:00Z"})
    gh.answer("pr list", [part_1, {**part_1, "number": 96, "headRefName": "builder-1/31"}], once=True)
    assert tidy.run_tidy(CONFIG, repo) == 0
    # the reopen holds against the pull request it came after; a Done Status still closes its card
    assert [call[2] for call in gh.called("issue", "close")] == ["31"]
    assert ("#30: left open: it was reopened at 2026-12-06T13:47:00Z after #95 merged, and a reopen holds until a "
            "newer pull request for it merges or its Status is Done") in capsys.readouterr().out
    # part 2 merges after the reopen, and its pull request says it closes the card
    part_2 = {"number": 97, "headRefName": "builder-1/30-b", "baseRefName": "dev", "state": "MERGED",
              "body": "Closes #30", "mergedAt": "2026-12-06T14:10:00Z"}
    gh.answer("pr list", [part_2, part_1])
    assert tidy.run_tidy(CONFIG, repo) == 0
    closed = {call[2]: call[-1] for call in gh.called("issue", "close")[1:]}  # the stand-in board keeps #31 open
    assert closed["30"].startswith("tidy: closed: #97 merged into dev, which finishes it")


def test_a_cards_latest_merged_pull_request_finishes_it_when_the_older_part_is_listed_first(gh, repo, capsys):  # noqa: F811
    part_1 = {"number": 95, "headRefName": "builder-1/30", "baseRefName": "dev", "state": "MERGED", "body": "",
              "mergedAt": "2026-12-06T13:30:00Z"}
    part_2 = {"number": 97, "headRefName": "builder-1/30-b", "baseRefName": "dev", "state": "MERGED",
              "body": "Closes #30", "mergedAt": "2026-12-06T14:10:00.250Z"}
    assert cards.finishing([part_1, part_2], {30: "builder-1"})[30]["number"] == 97
    quiet(gh, items=[card(30, "In review", "2026-11-04 10:00 UTC")], reopens={30: "2026-12-06T13:47:00Z"})
    gh.answer("pr list", [part_1, part_2])
    assert tidy.run_tidy(CONFIG, repo) == 0
    [close] = gh.called("issue", "close")
    assert close[2] == "30" and close[-1].startswith("tidy: closed: #97 merged into dev, which finishes it")


def test_tidy_closes_no_card_by_a_pull_request_when_github_cant_say_whether_it_was_reopened(gh, repo, capsys):  # noqa: F811
    gh.answer("REOPENED_EVENT", "", code=1)
    quiet(gh, items=[card(30, "In review", "2026-11-04 10:00 UTC")])
    gh.answer("pr list", [{"number": 95, "headRefName": "builder-1/30", "baseRefName": "dev", "state": "MERGED",
                           "body": "", "mergedAt": "2026-12-06T13:30:00Z"}])
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert gh.called("issue", "close") == []
    assert "#30: left open: #95 merged, but GitHub couldn't say whether the card was reopened since" in \
        capsys.readouterr().out


# Docs


def test_the_docs_name_every_card_command_and_every_cards_key():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    commands = (root / "docs" / "commands.md").read_text()
    for command in ("card overlaps", "card waits", "card next", "card files"):
        assert f"`colony {command}" in commands, command
    assert "--waits-for N,N" in commands
    settings = (root / "docs" / "configuration.md").read_text()
    assert "## `[cards]`" in settings
    for key in cards.settings({}):
        assert f"`{key}`" in settings, key
    example = (root / "colony" / "colony.toml.example").read_text()
    assert "# [cards]" in example
