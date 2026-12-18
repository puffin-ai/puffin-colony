"""Tests for the anti-bloat limits and `colony tidy`: cards, ideas, line kinds, long issues, the board and worktrees.
gh is the stand-in from test_board, git is real, in a temporary repository, and nothing reaches GitHub."""
import argparse
import json
import os
import re
import subprocess
import time
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from test_board import CONFIG, FULL, LISTED, fields_answer, gh  # noqa: F401  (gh is the stand-in gh fixture)

from colony import cli, presence, tidy, transport, wait

REPO_INFO = {"delete_branch_on_merge": True}


def parse(*argv):
    """Parse a command line the way cli.py will, through tidy.add_commands."""
    parser = argparse.ArgumentParser()
    tidy.add_commands(parser.add_subparsers(dest="command"))
    return parser.parse_args(list(argv))


def card(number, status, last="", lead="ana-lead", helper="", state="OPEN", title=None, closed=None):
    """One board item as the items query answers it, on the five-field board."""
    values = [{"name": status, "field": {"name": "Status"}}, {"text": last, "field": {"name": "Last update"}},
              {"text": lead, "field": {"name": "Lead"}}, {"text": helper, "field": {"name": "Helper"}}]
    content = {"number": number, "url": f"u/{number}", "state": state, "title": title or f"builder-1: card {number}",
               "updatedAt": "2026-11-05T09:00:00Z", "closedAt": closed}
    return {"id": f"I{number}", "content": content, "fieldValues": {"nodes": values}}


def items_answer(*cards):
    """The board's items query answer."""
    return {"data": {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": list(cards)}}}}


def comment(body):
    """One comment as `gh issue view --json comments` answers it."""
    return {"body": body, "createdAt": "2026-11-05T10:00:00Z", "author": {"login": "ana-gh"}}


def git(cwd, *args):
    """Run git in cwd and return its output."""
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository with one commit on main, as the main checkout."""
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def reopens_answer(reopens=None):
    """The answer to tidy's read of when each card was last reopened (tidy.reopened): `reopens` maps a card to that
    ISO time, and every other card was never reopened."""
    return {"data": {"repository": {f"c{n}": {"timelineItems": {"nodes": [{"createdAt": at}]}}
                                    for n, at in (reopens or {}).items()}}}


def quiet(gh, issues=(), items=(), info=REPO_INFO, reopens=None):  # noqa: F811
    """The answers of a repo with nothing to tidy unless the test adds it: the repo's settings, its open issues,
    the board and its items, and cards never reopened unless `reopens` gives when (reopens_answer)."""
    gh.answer("REOPENED_EVENT", reopens_answer(reopens))
    gh.answer("project list", LISTED)
    gh.answer("items(first", items_answer(*items))
    gh.answer("issue list", list(issues))
    gh.answer("api repos/acme/demo", info)


def changes(gh):  # noqa: F811
    """The calls that change something on GitHub."""
    writes = (["issue", "close"], ["issue", "create"], ["issue", "comment"], ["project", "item-archive"],
              ["project", "item-add"], ["project", "item-edit"])
    return [call for call in gh.calls() if call[:2] in writes or "PATCH" in call
            or any(arg.startswith("query=mutation") for arg in call)]


# colony card new


def test_card_new_reads_the_open_issues_and_the_board_side_by_side(gh, monkeypatch):  # noqa: F811
    """Trial c-bunchb-1: each `colony card new` read the open issues, then the board's three pages of items, one
    after the other, about 6 of its 10 seconds. Each read now waits for the other to start: in a plain loop the
    barrier would break."""
    import threading

    both = threading.Barrier(2, timeout=10)
    real_issues, real_board = tidy.open_issues, tidy.board_cards

    def issues(repo, bodies=False):
        both.wait()
        return real_issues(repo, bodies)

    def board_cards(config):
        both.wait()
        return real_board(config)

    monkeypatch.setattr(tidy, "open_issues", issues)
    monkeypatch.setattr(tidy, "board_cards", board_cards)
    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    number, _ = tidy.new_card(CONFIG, "builder-2: the login form", f"{BODY}\npredicted: M, 60 min", "M", "ana-lead")
    assert number == 41 and len(gh.called("issue", "create")) == 1


def test_card_new_refuses_a_lead_at_its_open_card_limit(gh, capsys):  # noqa: F811
    full = [card(n, "In progress") for n in range(1, 11)] + [card(11, "Done"), card(12, "To do", lead="sam-lead")]
    quiet(gh, items=full)
    args = parse("card", "new", "builder-1: the export button", "--body", "Folders: src/\npredicted: S, 20 min",
                 "--size", "S")
    with pytest.raises(cli.ColonyError, match="ana-lead has 10 open cards, and \\[limits\\] open_cards_per_lead is "
                                              "10: close or finish one first"):
        args.run(CONFIG, args)
    assert changes(gh) == []
    # Another lead's cards, and Done ones, never count: sam-lead has room, and so has a higher limit. Its card names
    # builder-2, and ana-lead's next names builder-3, since ana-lead's cards and sam-lead's #12 each reserve builder-1
    # (cards.reserved).
    gh.answer("issue create", "https://github.com/acme/demo/issues/40\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_40"})
    args = parse("card", "new", "builder-2: the export button", "--body", "Folders: src/", "--size", "S", "--lead",
                 "sam-lead")
    assert args.run(CONFIG, args) == 0
    args = parse("card", "new", "builder-3: the import button", "--body", "Folders: src/", "--size", "M")
    assert args.run({**CONFIG, "limits": {"open_cards_per_lead": 11}}, args) == 0
    assert len(gh.called("issue", "create")) == 2


BODY = "done when: it signs in\nFolders: src/, tests/"


@pytest.mark.parametrize("body", ["done when: it signs in", "the folders are src/ and tests/", "Folders:"])
def test_card_new_refuses_a_body_with_no_folders_line_since_take_would_refuse_the_card(gh, body):  # noqa: F811
    args = parse("card", "new", "builder-2: the login form", "--body", body, "--size", "M")
    with pytest.raises(cli.ColonyError, match="names the folders it touches on a `Folders:` line"):
        args.run(CONFIG, args)
    assert gh.calls() == []


@pytest.mark.parametrize("title,body", [
    ("fix: the week never drafts", BODY), ("builder-2: bug: the week never drafts", BODY),
    ("builder-2: the week never drafts", f"Kind: bug\n{BODY}"), ("fix: the week", f"Reproduce:\n{BODY}"),
    ("fix: the week", f"Reproduce: TBD\n{BODY}")])
def test_card_new_refuses_a_bug_card_with_no_reproduce_line_and_says_what_to_add(gh, title, body):  # noqa: F811
    args = parse("card", "new", title, "--body", body, "--size", "S")
    with pytest.raises(cli.ColonyError) as refused:
        args.run(CONFIG, args)
    said = str(refused.value)
    assert "needs a `Reproduce:` line" in said and "under the reporter's conditions" in said
    assert "fails before the fix and passes after" in said
    assert "`Reproduce: not reproduced: <what you ran, under which conditions, and what it showed>`" in said
    assert gh.calls() == []


def test_card_new_takes_a_bug_card_the_lead_could_not_reproduce_when_it_says_what_it_tried(gh):  # noqa: F811
    args = parse("card", "new", "fix: the week", "--body", f"Reproduce: not reproduced\n{BODY}", "--size", "S")
    with pytest.raises(cli.ColonyError, match="says what you tried"):
        args.run(CONFIG, args)
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("issue list", [])  # no open issue: GitHub answers an empty list, never nothing (wait.gh_json)
    for body in ("Reproduce: not reproduced: pytest -k drafts on a fresh account passes; no existing account here",
                 "Reproduce: `pytest -k drafts` on persona full-calendar: times out after 30 s"):
        args = parse("card", "new", "fix: the week", "--body", f"{body}\n{BODY}", "--size", "S", "--lead", "ana-lead")
        assert args.run({**CONFIG, "features": {"board": False}}, args) == 0
    assert len(gh.called("issue", "create")) == 2


NO_ASKED = ("note: this card has no `Asked:` line: add `--asked \"<the person's words>\"`, so the reviewer checks the "
            "change against what they asked.")


def test_card_new_makes_the_issue_and_puts_it_on_the_board_as_to_do_with_its_lead_and_size(gh, capsys):  # noqa: F811
    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    args = parse("card", "new", "builder-2: the  login form", "--body", BODY, "--size", "M")
    assert args.run(CONFIG, args) == 0
    # BODY predicts nothing, so its prediction comes from its size: no closed card is measured, so the default.
    derived = "predicted: M, 3 min, 8.0M tokens (from its size: the M default minutes, the M default tokens)"
    assert gh.called("issue", "create") == [["issue", "create", "--repo", "acme/demo", "--title",
                                             "builder-2: the login form", "--body", f"{BODY}\n\n{derived}"]]
    assert gh.edits() == [["F2", "--single-select-option-id", "F2-0"], ["F3", "--text", "ana-lead"],
                          ["F5", "--single-select-option-id", "F5-1"], ["F6", "--text", "2026-11-05 14:05 UTC"]]
    assert capsys.readouterr().out.strip().splitlines() == [
        "#41 builder-2: the login form (Status=To do, Lead=ana-lead, Size=M)", derived, NO_ASKED]


def test_card_new_makes_a_card_in_a_handful_of_github_calls(gh, capsys):  # noqa: F811
    """Trial c-bunch-1: six `colony card new` calls took 1.9 minutes, about 15 GitHub calls each: the board found
    twice, the new issue's board item read though it can be on no board, four `item-edit` writes, and the closed
    cards' medians read again for every card. A card now finds the board once, reads no item for a new issue, writes
    its four fields in one mutation, and reads the medians once an hour. Every check stays: the open-card limit, the
    duplicate and overlap reads, the reserved names."""
    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    for n in (1, 2):
        args = parse("card", "new", f"builder-2: the login form {n}", "--body", f"{BODY}\npredicted: M, 60 min",
                     "--size", "M")
        assert args.run(CONFIG, args) == 0
        calls = [" ".join(call[:2]) for call in gh.calls()]
        gh.bin.joinpath("calls.jsonl").unlink()
        side = calls[:3]  # the open issues beside the board and its items, in either order (tidy.card_reads)
        assert sorted(side) == ["api graphql", "issue list", "project list"]
        assert side.index("project list") < side.index("api graphql")
        writes = ["issue create", "api graphql", "project item-add", "api graphql"]  # the fields, the add, the writes
        assert calls[3:] == writes + (["issue list"] if n == 1 else [])  # the medians, the first card only
    assert not gh.called("project", "item-edit")


def test_card_new_warns_the_lead_about_a_word_take_reads_as_no_path(gh, capsys, tmp_path, monkeypatch):  # noqa: F811
    """#276: prose on a Folders: line, such as `(asked`, `near`, `the`, was read as folders by take."""
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    args = parse("card", "new", "builder-2: login", "--body", "Folders: src/ (near the form)\npredicted: M, 60 min",
                 "--size", "M")
    assert args.run(CONFIG, args) == 0
    assert "warning: the Folders: line's 'near', 'the', 'form' read as no path, so `colony take` skips them" in \
        capsys.readouterr().out


def test_card_new_writes_its_plain_summary_line_first_which_progress_reads_back(gh, capsys):  # noqa: F811
    from colony import progress

    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    args = parse("card", "new", "builder-2: login", "--body", f"{BODY}\npredicted: M, 60 min", "--size", "M",
                 "--summary", "the login  form fits a phone")
    assert args.run(CONFIG, args) == 0
    body = gh.called("issue", "create")[0][-1]
    assert body == f"Summary: the login form fits a phone\n\n{BODY}\npredicted: M, 60 min"
    assert progress.summary_of(body) == "the login form fits a phone"
    assert progress.summary_of(BODY) == ""
    # with no summary line, a card reads as its title without the builder it names
    assert progress.Card(41, "builder-2: login", "To do").plain == "login"
    assert progress.Card(41, "puffin-builder-11: Canvas on", "To do").plain == "Canvas on"
    assert progress.Card(41, "lead: the plan", "To do").plain == "lead: the plan"  # no builder: kept whole
    assert progress.Card(41, "builder-2: login", "To do", summary="sign in on a phone").plain == "sign in on a phone"


def test_card_new_prints_the_median_of_the_last_cards_of_its_size_beside_the_prediction(gh, capsys):  # noqa: F811
    done = [{"number": n, "title": f"builder-1: c{n}", "body": "predicted: M, 30 min", "comments": [
        {"createdAt": "2026-01-05T10:00:00Z", "body": "for builder-1: start this card (from lead)"},
        {"createdAt": f"2026-01-05T1{h}:00:00Z", "body": "for lead: done, x pushed, 3 passed (from builder-1)"}]}
        for n, h in ((9, 1), (8, 2), (7, 3))]
    gh.answer("--state closed", done)
    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})
    args = parse("card", "new", "builder-2: the export", "--body", "Folders: src/\npredicted: M, 45 min", "--size",
                 "M")
    assert args.run(CONFIG, args) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "predicted 45 min; the last 3 M cards took a median of 120 min", NO_ASKED]


@pytest.mark.parametrize("title", ["builder-1: Add dark-mode to settings!", "ADD DARK MODE TO SETTINGS",
                                   "builder-3: add dark mode to the settings page"])
def test_card_new_refuses_a_duplicate_of_an_open_card_by_its_number(gh, title):  # noqa: F811
    quiet(gh, issues=[{"number": 7, "title": "Colony: coordination"},
                      {"number": 12, "title": "builder-2: Add dark mode to settings"}])
    args = parse("card", "new", title, "--body", "Folders: src/", "--size", "S")
    with pytest.raises(cli.ColonyError, match="#12 is already open as 'builder-2: Add dark mode to settings'"):
        args.run(CONFIG, args)
    assert changes(gh) == []


# A UI card's Experience brief (card 3860): builders built screens blind from a functional spec


UI = {**CONFIG, "gate": {"ui_paths": ["apps/web/", "packages/glass"]}}
BRIEF = ("Experience:\n- First: the week, with today's lessons on top\n- Words: \"Your week\", and each lesson's name\n"
         "- Main action: Add a lesson\n- Hidden: past weeks, behind a menu\n- Layout: one column on a phone, the week "
         "beside the list at desktop width")


def made_body(gh) -> str:  # noqa: F811
    [call] = gh.called("issue", "create")
    return call[call.index("--body") + 1]


def ready_to_make(gh) -> None:  # noqa: F811
    quiet(gh, items=[card(1, "In progress")])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_41"})


@pytest.mark.parametrize("body, missing", [
    ("Folders: apps/web/src/week/\npredicted: M, 60 min", "the Experience: line"),
    ("Folders: src/\nFiles: packages/glass/button.tsx\npredicted: M, 60 min", "the Experience: line"),
    ("Folders: apps/web/\n" + BRIEF.replace("- Hidden: past weeks, behind a menu\n", "").replace("- Words:", "Words"),
     "the words (Words:), what is hidden (Hidden:)"),
])
def test_card_new_refuses_a_ui_card_with_no_experience_brief_and_names_what_it_lacks(gh, body, missing):  # noqa: F811
    args = parse("card", "new", "builder-2: the week", "--body", body, "--size", "M")
    with pytest.raises(cli.ColonyError, match=re.escape(f"touches [gate] ui_paths, so its body needs an Experience: "
                                                        f"brief, and it lacks {missing}")):
        args.run(UI, args)
    assert changes(gh) == []


def test_card_new_makes_a_ui_card_with_its_brief_and_leaves_a_card_outside_ui_paths_as_before(gh):  # noqa: F811
    ready_to_make(gh)
    args = parse("card", "new", "builder-2: the week", "--body", f"Folders: apps/web/\n\n{BRIEF}", "--size", "M")
    assert args.run(UI, args) == 0
    assert made_body(gh).startswith(f"Folders: apps/web/\n\n{BRIEF}") and "Directions:" not in made_body(gh)
    # a card outside ui_paths needs no brief, and with no [gate] ui_paths no card does
    for config, body in ((UI, "Folders: src/, apps/api/"), (CONFIG, "Folders: apps/web/")):
        args = parse("card", "new", "builder-3: the export", "--body", body, "--size", "S")
        assert args.run(config, args) == 0
    assert len(gh.called("issue", "create")) == 3


@pytest.mark.parametrize("config, directions", [(UI, 1), ({**UI, "gate": {**UI["gate"], "redesign_directions": 3}}, 3)])
def test_a_redesign_card_starts_from_a_blank_page_with_the_projects_number_of_directions(gh, config,  # noqa: F811
                                                                                         directions):
    ready_to_make(gh)
    body = f"Redesign: the settings screen\nFolders: src/settings/\n\n{BRIEF}"
    args = parse("card", "new", "builder-2: settings", "--body", body, "--size", "M")
    assert args.run(config, args) == 0
    made = made_body(gh)
    assert (f"Directions: {directions}. A redesign starts from a blank page, never from the old component: build "
            f"{directions} direction{'s' if directions > 1 else ''}, each against the Experience brief") in made
    # a redesign is a UI card wherever its folders are, so it needs its brief
    args = parse("card", "new", "builder-3: settings", "--body", "Redesign: settings\nFolders: src/", "--size", "M")
    with pytest.raises(cli.ColonyError, match="is a redesign, so its body needs an Experience: brief"):
        args.run(config, args)
    args = parse("card", "new", "builder-4: settings", "--body", body, "--size", "M")
    with pytest.raises(cli.ColonyError, match=r"\[gate\] redesign_directions must be a whole number of at least 1"):
        args.run({**UI, "gate": {**UI["gate"], "redesign_directions": 0}}, args)


def test_titles_that_share_a_word_or_two_are_not_duplicates():
    issues = [{"number": 12, "title": "builder-2: fix the login button"}]
    assert tidy.duplicate("builder-1: fix the logout page", issues) is None
    assert tidy.duplicate("fix login", issues) is None
    assert tidy.duplicate("builder-1: fix the login button.", issues) == issues[0]


def test_hack_mode_has_no_cards(gh):  # noqa: F811
    args = parse("card", "new", "the form", "--body", "b", "--size", "S")
    with pytest.raises(cli.ColonyError, match="hack mode has no cards"):
        args.run({**CONFIG, "project": {**CONFIG["project"], "mode": "hack"}}, args)
    assert gh.calls() == []


# colony idea


def test_idea_refuses_with_no_register_and_appends_a_dated_line_to_the_one_the_setting_names(gh, repo,  # noqa: F811
                                                                                              monkeypatch, capsys):
    monkeypatch.chdir(repo)
    args = parse("idea", "a dark mode")
    with pytest.raises(cli.ColonyError, match=r'\.colony/ holds no committed future-work register: .*\[knowledge\] '
                                              r'future_work = "\.colony/future-work\.md"'):
        args.run(CONFIG, args)
    assert not (repo / ".colony" / "future-work.md").exists()  # never a file nobody chose
    config = {**CONFIG, "knowledge": {"future_work": ".colony/future-work.md"}}
    for text in ("a dark mode for the  calendar", "export to iCal"):
        args = parse("idea", text)
        assert args.run(config, args) == 0
    page = (repo / ".colony" / "future-work.md").read_text()
    assert page.endswith("## Ideas\n\n- 2026-11-05: a dark mode for the calendar\n- 2026-11-05: export to iCal\n")
    assert gh.calls() == []  # an idea is never an issue
    assert f"{Path('.colony', 'future-work.md')}: - 2026-11-05: export to iCal" in capsys.readouterr().out


def test_an_idea_goes_into_the_vaults_one_committed_register_inside_its_ideas_section(repo):
    config = {**CONFIG, "features": {"knowledge": True}, "knowledge": {"vault": "docs/kb/"}}
    path = repo / "docs" / "kb" / "future-work.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Future work\n\n## Ideas\n\n- 2026-11-01: one\n\n## Items\n\n| Item |\n")
    with pytest.raises(cli.ColonyError, match="docs/kb/ holds no committed future-work register"):
        tidy.future_work_path(config, repo)  # an uncommitted file is no register yet
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "register")
    assert tidy.future_work_path(config, repo) == path
    tidy.add_idea(path, "two", "2026-11-05")
    assert path.read_text() == "# Future work\n\n## Ideas\n\n- 2026-11-01: one\n- 2026-11-05: two\n\n## Items\n\n| Item |\n"
    long = tidy.add_idea(path, "word " * 70, "2026-11-05")  # kept cut to fit, never refused
    assert len(long) == 299 and long.startswith("- 2026-11-05: word word") and long.endswith("…")
    with pytest.raises(cli.ColonyError, match="this one is empty"):
        tidy.add_idea(path, "  ", "2026-11-05")



def test_an_idea_goes_to_the_register_future_work_names_as_a_row_of_its_ideas_table(tmp_path):
    config = {**CONFIG, "features": {"knowledge": True}, "knowledge": {"future_work": "kb/future/register.md"}}
    path = tidy.future_work_path(config, tmp_path)
    assert path == tmp_path / "kb" / "future" / "register.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Register\n\n## Ideas\n\n| Item | Stage | Why |\n| --- | --- | --- |\n| one | Idea | x |\n\n"
                    "Notes under the table.\n\n## Product work\n\n| Item |\n")
    line = tidy.add_idea(path, "two", "2026-11-07")
    assert line == "| 2026-11-07: two | | |"
    assert path.read_text() == ("# Register\n\n## Ideas\n\n| Item | Stage | Why |\n| --- | --- | --- |\n| one | Idea | x |\n"
                                "| 2026-11-07: two | | |\n\nNotes under the table.\n\n## Product work\n\n| Item |\n")

# Line kinds


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """transport.send, recorded instead of posted, in a temporary HOME, since a helper's done line notes its intent
    there (watch.note_done)."""
    lines = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: lines.append(line) or 41)
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    monkeypatch.setenv("HOME", str(tmp_path))
    return lines


def post_as(monkeypatch, session, to, sentence):
    """`colony post 41 <to> "<sentence>"` from `session`."""
    monkeypatch.setenv(cli.SESSION_ENV, session)
    return wait.post(CONFIG, Namespace(card=41, to=to, sentence=sentence, urgent=False))


@pytest.mark.parametrize("sentence", ["done, builder-2/41 pushed, 12 passed", "question: keep 30 s? I'm going with yes",
                                      "blocked: the test database won't start", "urgent: main is red"])
def test_post_lets_a_helper_send_its_lead_each_permitted_kind(sent, monkeypatch, sentence):
    assert post_as(monkeypatch, "builder-2", "lead", sentence) == 0
    assert sent == [f"for lead: {sentence} (from builder-2)"]


@pytest.mark.parametrize("sentence", ["working on the form, half done", "pushed a first commit", "progress: 50%",
                                      "start: this card"])
def test_post_refuses_a_helpers_progress_line_and_says_where_progress_goes(sent, monkeypatch, sentence):
    with pytest.raises(cli.ColonyError, match="a helper's line to its lead starts with `done:`, `took:`, "
                                              "`question:`, `blocked:`, `urgent:`.*progress goes on the board"):
        post_as(monkeypatch, "builder-2", "lead", sentence)
    assert sent == []


@pytest.mark.parametrize("sentence", ["start: this card", "answer: yes, keep 30 s", "stop: drop this card", "urgent: stop this card"])
def test_post_lets_a_lead_hand_out_and_answer_work(sent, sized_card, monkeypatch, sentence):
    assert post_as(monkeypatch, "lead", "builder-2", sentence) == 0
    assert sent == [f"for builder-2: {sentence} (from lead)"]


def test_post_refuses_a_leads_chatter_to_a_helper_and_lets_lead_to_lead_talk_run_free(sent, monkeypatch):
    with pytest.raises(cli.ColonyError, match="a lead's line to its helper starts with `start:`, `answer:`, `stop:`, `urgent:`"):
        post_as(monkeypatch, "lead", "builder-2", "nice work on the form")
    assert post_as(monkeypatch, "lead", "sam-lead", "can your builders take the export card?") == 0
    assert post_as(monkeypatch, "lead", "@all", "I merge dev into main in 10 minutes") == 0
    assert len(sent) == 2


# Long issues


def coordination_answers(gh, count):  # noqa: F811
    """The answers of a repo whose coordination issue, #5, holds `count` comments, and whose Needs Ana, #6,
    holds 3."""
    gh.answer("api repos/acme/demo/issues/5", {"state": "open", "title": wait.COORDINATION, "comments": count,
                                               "body": "Leads post lines for each other here."})
    gh.answer("api repos/acme/demo/issues/6", {"state": "open", "title": "Needs Ana", "comments": 3, "body": "b"})
    quiet(gh, issues=[{"number": 5, "title": wait.COORDINATION}, {"number": 6, "title": "Needs Ana"}])


def test_tidy_rotates_the_coordination_issue_at_200_comments_and_the_watcher_follows_it(gh, repo, tmp_path,  # noqa: F811
                                                                                     capsys):
    coordination_answers(gh, 200)
    chatter = [comment(f"for sam-lead: note {n} (from ana-lead)") for n in range(60)]
    early = comment("for ana-lead: question: an old question, past the last 50? (from sam-lead)")
    gh.answer("issue view 5", {"comments": [early, *chatter[:-3],
                                            comment("for ana-lead: question: can you take #12? (from sam-lead)"),
                                            comment("[Bo's Claude] for sam-lead: blocked: main is red (from bo-lead)"),
                                            comment("for sam-lead: urgent: I merge in 5 minutes (from ana-lead)")]})
    gh.answer("issue create", "https://github.com/acme/demo/issues/31\n")
    assert tidy.run_tidy(CONFIG, repo) == 0

    create = gh.called("issue", "create")[0]
    assert create[create.index("--title") + 1] == "Colony: coordination"
    assert create[create.index("--body") + 1].endswith("Continues #5, closed at 200 comments.")
    closing = gh.called("issue", "comment", "5")[0][-1]
    assert closing.startswith("Closed at 200 comments; this thread goes on in #31.")
    assert ("- carried: for ana-lead: question: can you take #12? (from sam-lead)\n"
            "- carried: for sam-lead: blocked: main is red (from bo-lead)\n"
            "- carried: for sam-lead: urgent: I merge in 5 minutes (from ana-lead)") in closing
    # A copied line wakes no one a second time: every wait read it on the old issue already.
    ana = wait.lead_session({"project": {"name": "demo"}}, "ana-lead")
    assert wait.taken(closing, ana, "5") == []
    assert "note 1 " not in closing and "an old question" not in closing
    assert gh.called("issue", "close") == [["issue", "close", "5", "--repo", "acme/demo"]]
    assert not gh.called("issue", "create", "--repo", "acme/demo", "--title", "Needs Ana")
    out = capsys.readouterr().out
    assert "#5 Colony: coordination 200 → 0" in out and "#6 Needs Ana 3 → 3" in out and "rotations: 1" in out
    # This computer's watcher follows the new issue at once, with no call to GitHub.
    calls = len(gh.calls())
    assert wait.coordination_issue("acme/demo", "demo") == 31
    assert len(gh.calls()) == calls


def test_another_computers_watcher_drops_the_closed_coordination_issue_and_finds_the_new_one(gh, tmp_path):  # noqa: F811
    state = tmp_path / "home" / ".colony" / "demo"
    state.mkdir(parents=True)
    (state / "lead-coordination.json").write_text('{"repo": "acme/demo", "number": 5}')
    (state / "lead-coordination-checked.json").write_text(str(time.time() - 3600))
    gh.answer("issues/5 --jq .state", "closed\n")
    gh.answer("issue list", [{"number": 31, "title": wait.COORDINATION}])
    assert wait.coordination_issue("acme/demo", "demo") == 31
    assert json.loads((state / "lead-coordination.json").read_text()) == {"repo": "acme/demo", "number": 31}
    assert wait.coordination_issue("acme/demo", "demo") == 31  # checked just now: no call for the next 10 minutes
    # One state check, then the closed issue's moved notes (none here), before the title search finds the new one.
    assert len(gh.called("issue", "list")) == 1 and len(gh.called("api")) == 3


class Issues:
    """A stand-in GitHub that keeps the repo's issues and comments, for rotations that race. `hidden` issues are
    missing from the title search, as a brand-new issue can be; `on_create` runs once, inside the next issue create,
    after the issue exists, as a second computer that moves at that moment."""

    def __init__(self, full: int, count: int):
        self.issues = {full: {"title": wait.COORDINATION, "state": "open", "body": "Leads post lines here.",
                              "comments": [{"id": n, "body": f"for sam-lead: note {n} (from ana-lead)"}
                                           for n in range(count)]}}
        self.hidden: set[int] = set()
        self.on_create = None

    def info(self, number: int) -> dict:
        issue = self.issues[number]
        return {"number": number, "title": issue["title"], "state": issue["state"], "body": issue["body"],
                "comments": len(issue["comments"])}

    def add_comment(self, number: int, body: str) -> dict:
        made = {"id": 1000 + sum(len(i["comments"]) for i in self.issues.values()), "body": body,
                "user": {"login": "ana-gh"}, "issue_url": f"https://api.github.com/repos/acme/demo/issues/{number}"}
        self.issues[number]["comments"].append(made)
        return made

    def open_ones(self) -> list[int]:
        return sorted(n for n, issue in self.issues.items() if issue["state"] == "open")

    def __call__(self, *args: str) -> str:
        words = list(args)
        if words[:2] == ["issue", "create"]:
            number = max(self.issues) + 1
            self.issues[number] = {"title": words[words.index("--title") + 1], "state": "open",
                                   "body": words[words.index("--body") + 1], "comments": []}
            hook, self.on_create = self.on_create, None
            if hook:
                hook()
            return f"https://github.com/acme/demo/issues/{number}\n"
        if words[:2] == ["issue", "view"]:
            return json.dumps({"comments": self.issues[int(words[2])]["comments"]})
        if words[:2] == ["issue", "comment"]:
            self.add_comment(int(words[2]), words[words.index("--body") + 1])
            return ""
        if words[:2] == ["issue", "close"]:
            self.issues[int(words[2])]["state"] = "closed"
            return ""
        if words[:2] == ["issue", "list"]:
            return json.dumps([{"number": n, "title": self.issues[n]["title"]} for n in self.open_ones()
                               if n not in self.hidden])
        if words[0] == "api":
            path = next(word for word in words[1:] if word.startswith("repos/"))
            number = int(re.match(r"repos/acme/demo/issues/(\d+)", path)[1])
            if path.endswith(f"/{number}"):
                if "--jq" in words:
                    return f"{self.info(number)[words[words.index('--jq') + 1].lstrip('.')]}\n"
                return json.dumps(self.info(number))
            if "-f" in words:
                return json.dumps(self.add_comment(number, words[words.index("-f") + 1].removeprefix("body=")))
            listed = self.issues[number]["comments"]
            if "--paginate" in words:
                return "\n".join(json.dumps(c) for c in listed)
            page = int(re.search(r"[?&]page=(\d+)", path)[1])  # page=, never the per_page= before it
            return json.dumps(listed[(page - 1) * 100:page * 100])
        raise AssertionError(f"unexpected gh call: {args}")


def computer(tmp_path, monkeypatch, name):
    """Make the computer `name` the one running: its own home, so its own remembered coordination issue."""
    home = tmp_path / name
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


CONFIG_DEMO = {"project": {"name": "demo", "repo": "acme/demo"}, "limits": {"issue_comments": 200}}


def test_two_computers_that_roll_the_coordination_issue_over_at_once_end_on_one_issue(tmp_path, monkeypatch):
    github = Issues(full=5, count=200)
    monkeypatch.setattr(wait, "gh", github)
    computer(tmp_path, monkeypatch, "mac")
    full = tidy.issue_info("acme/demo", 5)
    computer(tmp_path, monkeypatch, "win")
    assert tidy.keep_short(CONFIG_DEMO, 5) == 6  # win rotates first, and finds no twin yet
    computer(tmp_path, monkeypatch, "mac")
    # mac read the full count before win closed it, so it rotates too, three seconds later, and opens #7.
    assert tidy.rotate(CONFIG_DEMO, 5, full) == 6
    assert github.open_ones() == [6]
    assert github.issues[7]["comments"][-1]["body"].startswith("Closed at 0 comments; this thread goes on in #6.")
    for name in ("mac", "win"):
        computer(tmp_path, monkeypatch, name)
        assert wait.coordination_issue("acme/demo", "demo") == 6, name


def test_a_computer_whose_new_issue_a_racing_rotation_closed_moves_to_the_open_one_at_its_next_status(tmp_path,
                                                                                                     monkeypatch):
    github = Issues(full=5, count=200)
    monkeypatch.setattr(wait, "gh", github)
    computer(tmp_path, monkeypatch, "mac")
    full = tidy.issue_info("acme/demo", 5)

    def win_moves_now():  # win rotates inside mac's create, while the search can't see mac's #6 yet
        computer(tmp_path, monkeypatch, "win")
        github.hidden = {6}
        assert tidy.rotate(CONFIG_DEMO, 5, full) == 7  # no note for #6 on #5 yet, and no #6 in the search
        github.hidden = set()
        computer(tmp_path, monkeypatch, "mac")

    github.on_create = win_moves_now
    assert tidy.rotate(CONFIG_DEMO, 5, full) == 6  # mac reads win's note after its own, and closes #7 toward #6
    assert github.open_ones() == [6]
    computer(tmp_path, monkeypatch, "win")
    assert wait.coordination_issue("acme/demo", "demo") == 7  # remembered, and checked a moment ago
    # win's next look at its checked issue, due after 10 minutes, finds #7 closed, follows #7's note to #6, and win's
    # host posts its status there.
    wait.write_json(wait.state_path("demo", "lead-coordination-checked"), time.time() - 601)
    state = {"status_id": None, "status_at": 0.0, "status_issue": 7}
    status = presence.Status("host-win", "host", person="ana", computer="win", at=time.time())
    assert presence.keep(CONFIG_DEMO, status, state)
    assert state["status_issue"] == 6 and wait.coordination_issue("acme/demo", "demo") == 6
    assert [c["body"] for c in github.issues[6]["comments"]] == [presence.body(status)]


def closed_with_notes(github: Issues, moves: tuple[tuple[int, int], ...]) -> None:
    """Give each issue a moved note to the issue it names, and close it, making both issues first."""
    for old, new in moves:
        for number in (old, new):
            github.issues.setdefault(number, {"title": wait.COORDINATION, "state": "open", "body": "", "comments": []})
        github.add_comment(old, f"Closed at 0 comments; this thread goes on in #{new}.")
        github.issues[old]["state"] = "closed"


def remembers(tmp_path, monkeypatch, number: int) -> None:
    """Make `win` the computer running, remembering coordination issue `number`, last checked over 10 minutes ago."""
    computer(tmp_path, monkeypatch, "win")
    wait.remember_issue(wait.state_path("demo", "lead-coordination"), "acme/demo", number)
    wait.write_json(wait.state_path("demo", "lead-coordination-checked"), time.time() - 601)


def test_moved_notes_that_point_round_in_a_circle_leave_a_computer_on_the_open_issue_found_by_title(tmp_path,
                                                                                                    monkeypatch):
    # A twin whose close failed stays open with its note, and a later rotation keeps it as the lowest open issue, so the
    # notes point round: #5 to #7, #7 to the twin #6, and #6 back to #5. The thread itself goes on in #8. Followed one
    # note every 10 minutes, the circle held a computer on closed issues for good, where no other computer read its
    # statuses or its host's replies.
    github = Issues(full=5, count=0)
    closed_with_notes(github, ((5, 7), (7, 6), (6, 5)))
    github.issues[8] = {"title": wait.COORDINATION, "state": "open", "body": "", "comments": []}
    monkeypatch.setattr(wait, "gh", github)
    remembers(tmp_path, monkeypatch, 6)
    assert wait.coordination_issue("acme/demo", "demo") == 8
    assert wait.coordination_issue("acme/demo", "demo") == 8  # remembered and checked: no move in 10 minutes


def test_a_moved_note_to_a_closed_issue_is_followed_on_to_the_open_one_in_one_check(tmp_path, monkeypatch):
    github = Issues(full=5, count=0)
    closed_with_notes(github, ((5, 6), (6, 7)))
    monkeypatch.setattr(wait, "gh", github)
    remembers(tmp_path, monkeypatch, 5)
    assert wait.coordination_issue("acme/demo", "demo") == 7  # not #6, closed, for the next 10 minutes


def test_a_status_edit_makes_no_read_and_follows_a_moved_note_its_wait_read(tmp_path, monkeypatch):
    github = Issues(full=5, count=0)
    calls = []

    def gh(*args: str) -> str:
        calls.append(args)
        return "{}" if "PATCH" in args else github(*args)

    monkeypatch.setattr(wait, "gh", gh)
    computer(tmp_path, monkeypatch, "win")
    assert wait.coordination_issue("acme/demo", "demo") == 5
    state = {}
    status = presence.Status("host-win", "host", person="ana", computer="win", at=time.time())
    assert presence.keep(CONFIG_DEMO, status, state)
    calls.clear()
    state.pop("status_at")
    assert presence.keep(CONFIG_DEMO, status, state)
    assert [args[:3] for args in calls] == [("api", "-X", "PATCH")]  # the edit alone: no check of the issue first
    github.issues[6] = {"title": wait.COORDINATION, "state": "open", "body": "", "comments": []}
    github.issues[5]["state"] = "closed"
    note = github.add_comment(5, "Closed at 200 comments; this thread goes on in #6.")
    assert wait.follow_move("acme/demo", "demo", [note]) == 6  # what the wait's next poll of the shared feed does
    calls.clear()
    assert presence.keep(CONFIG_DEMO, status, state)  # the issue moved: at once, though the last edit is new
    assert state["status_issue"] == 6 and [c["body"] for c in github.issues[6]["comments"]] == [presence.body(status)]
    assert not any(args[1:2] == ("repos/acme/demo/issues/5",) for args in calls)


def test_a_post_on_a_full_needs_issue_rotates_it_first_and_names_the_unanswered_decisions(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/6", {"state": "open", "title": "Needs Ana", "comments": 200,
                                               "body": "The decisions only Ana makes.\n\nContinues #2."})
    gh.answer("issue view 6", {"comments": [
        comment("for ana-lead: Ana decides: keep 30 s? Default: yes (from ana-lead)"),
        comment("for ana-lead: no, 60 s"),
        comment("for ana-lead: Ana decides: ship on Friday? Default: yes (from ana-lead)")]})
    gh.answer("issue create", "https://github.com/acme/demo/issues/44\n")
    assert tidy.keep_short(CONFIG, 6) == 44
    create = gh.called("issue", "create")[0]
    assert create[create.index("--body") + 1] == ("The decisions only Ana makes.\n\nContinues #6, closed at 200 "
                                                  "comments.")
    closing = gh.called("issue", "comment", "6")[0][-1]
    assert "unanswered: for ana-lead: Ana decides: ship on Friday? Default: yes" in closing
    assert "keep 30 s" not in closing


def test_a_post_on_an_issue_under_its_limit_costs_one_read(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/6", {"state": "open", "title": "Needs Ana", "comments": 199})
    assert tidy.keep_short(CONFIG, 6) == 6
    assert gh.calls() == [["api", "repos/acme/demo/issues/6"]]


# The hack board

HACK_BOARD = {**CONFIG, "project": {**CONFIG["project"], "mode": "hack"}, "messages": {"board": 7},
              "people": {"logins": ["ana"], "names": {"ana": "Ana"}}}


def test_a_post_on_a_board_with_300_comments_moves_it_to_a_fresh_pinned_issue_that_every_later_post_uses(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/7", {"state": "open", "title": "Board: demo", "comments": 300,
                                               "body": "The board for demo."})
    gh.answer("issue view 7", {"comments": [comment("[Ana's Claude] @all blocked: main is red")]})
    gh.answer("issue create", "https://github.com/acme/demo/issues/40\n")
    assert transport.send(HACK_BOARD, "@all", "@all hello (from ana-lead)") == 40
    create = gh.called("issue", "create")[0]
    assert create[create.index("--title") + 1] == "Board: demo"
    assert create[create.index("--body") + 1].endswith("Continues #7, closed at 300 comments.")
    closing = gh.called("issue", "comment", "7")[0][-1]
    assert closing.startswith("Closed at 300 comments; this thread goes on in #40.")
    assert gh.called("issue", "unpin") == [["issue", "unpin", "7", "--repo", "acme/demo"]]
    assert gh.called("issue", "pin") == [["issue", "pin", "40", "--repo", "acme/demo"]]
    assert gh.called("issue", "comment", "40")[0][-1] == "[Ana's Claude] @all hello (from ana-lead)"
    # Every later read and post on this computer, and the status comments, use the fresh board.
    assert tidy.board_now(HACK_BOARD) == 40
    from colony import presence
    assert presence.where(HACK_BOARD) == 40


def test_the_board_moves_at_the_limit_the_config_sets_and_not_before(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/7", {"state": "open", "title": "Board: demo", "comments": 299})
    assert tidy.keep_board(HACK_BOARD) == 7
    assert gh.calls() == [["api", "repos/acme/demo/issues/7"]]
    assert tidy.limits({"limits": {"board_comments": 120}})["board_comments"] == 120


def test_a_post_from_another_computer_follows_the_closed_board_to_the_fresh_one(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/7", {"state": "closed", "title": "Board: demo", "comments": 301})
    gh.answer("issue list", [{"number": 5, "title": "Board: demo"}, {"number": 40, "title": "Board: demo"},
                             {"number": 41, "title": "Board: demo, old notes"}])
    gh.answer("api repos/acme/demo/issues/40", {"state": "open", "title": "Board: demo", "comments": 3})
    assert tidy.keep_board(HACK_BOARD) == 40
    assert not gh.called("issue", "create")
    assert tidy.board_now(HACK_BOARD) == 40


BOARD_7 = {"state": "open", "title": "Board: demo", "comments": 300, "body": "The board for demo."}


def moved_note(new: int) -> dict:
    """The note a move leaves on the old board, as the comments API answers it."""
    return {"body": f"Closed at 300 comments; this thread goes on in #{new}.\n\nOpen items: none"}


def test_a_full_board_that_another_post_moved_already_is_followed_there_without_a_second_fresh_board(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/7", BOARD_7)
    gh.answer("issue list", [{"number": 40, "title": "Board: demo"}])
    assert tidy.keep_board(HACK_BOARD) == 40
    assert not gh.called("issue", "create")
    assert gh.called("issue", "comment", "7")[0][-1].startswith("Closed at 300 comments; this thread goes on in #40.")
    assert gh.called("issue", "close") == [["issue", "close", "7", "--repo", "acme/demo"]]
    assert gh.called("issue", "pin") == [["issue", "pin", "40", "--repo", "acme/demo"]]


def test_two_posts_that_move_the_board_at_once_keep_the_lowest_fresh_board_and_close_the_other(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/41", {"state": "open", "title": "Board: demo", "comments": 0})
    gh.answer("api repos/acme/demo/issues/7", BOARD_7)
    gh.answer("issue list", [], once=True)  # the other post's fresh board, #40, is not found before this one opens
    gh.answer("issue list", [{"number": 40, "title": "Board: demo"}, {"number": 41, "title": "Board: demo"}])
    gh.answer("issue create", "https://github.com/acme/demo/issues/41\n")
    assert tidy.keep_board(HACK_BOARD) == 40
    assert len(gh.called("issue", "create")) == 1
    assert gh.called("issue", "comment", "41")[0][-1].startswith("Closed at 0 comments; this thread goes on in #40.")
    assert ["issue", "close", "41", "--repo", "acme/demo"] in gh.called("issue", "close")
    assert gh.called("issue", "pin") == [["issue", "pin", "40", "--repo", "acme/demo"]]
    assert tidy.board_now(HACK_BOARD) == 40


def test_a_post_after_a_move_that_stopped_half_way_finishes_it_on_the_board_it_made(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/7", BOARD_7)
    gh.answer("issue create", "https://github.com/acme/demo/issues/40\n")
    gh.answer("issue comment 7", "", code=1, once=True)  # GitHub refuses the closing note once
    assert tidy.keep_board(HACK_BOARD) == 7
    # The search does not list #40 yet, and the old board is still open and full: the next post finishes the move.
    assert tidy.keep_board(HACK_BOARD) == 40
    assert len(gh.called("issue", "create")) == 1
    assert gh.called("issue", "close") == [["issue", "close", "7", "--repo", "acme/demo"]]
    assert tidy.board_now(HACK_BOARD) == 40


def test_right_after_a_move_the_closed_board_is_followed_by_its_note_before_the_search_finds_the_fresh_one(gh):  # noqa: F811
    gh.answer("api repos/acme/demo/issues/7/comments", [{"body": "kickoff"}, moved_note(41), moved_note(40)])
    gh.answer("api repos/acme/demo/issues/7", {**BOARD_7, "state": "closed", "comments": 302})
    gh.answer("api repos/acme/demo/issues/40", {"state": "open", "title": "Board: demo", "comments": 1})
    assert tidy.keep_board(HACK_BOARD) == 40
    assert not gh.called("issue", "list")
    assert tidy.board_now(HACK_BOARD) == 40


def test_the_shell_script_reads_the_note_rotate_leaves_on_the_old_board():
    pattern = re.search(r"^MOVED='([^']+)'", (Path(tidy.__file__).parent / "scripts" / "board").read_text(), re.M)[1]
    note = "Closed at 300 comments; this thread goes on in #40.\n\nOpen items from its last 50 comments:\n- none"
    assert re.match(pattern.replace("[0-9]+", r"\d+"), note)
    assert "this thread goes on in #{new}" in Path(tidy.__file__).read_text()


# The board


def test_tidy_closes_a_started_stale_card_and_moves_a_never_started_one_to_future_work(gh, repo, capsys):  # noqa: F811
    quiet(gh, items=[card(20, "In progress", "2026-10-20 10:00 UTC", helper="builder-1"),
                     card(21, "To do", "2026-10-25 10:00 UTC", title="builder-2: the login form"),
                     card(22, "In review", "2026-11-04 10:00 UTC"),
                     card(23, "To do", "2026-11-01 10:00 UTC", lead="sam-lead")])
    assert tidy.run_tidy({**CONFIG, "knowledge": {"future_work": ".colony/future-work.md"}}, repo) == 0
    closed = gh.called("issue", "close")
    assert closed == [["issue", "close", "20", "--repo", "acme/demo", "--reason", "not planned", "--comment",
                       "tidy: closed: it shows no update since 2026-10-20; reopen it when its work starts again"],
                      ["issue", "close", "21", "--repo", "acme/demo", "--reason", "not planned", "--comment",
                       "tidy: moved to future-work: its work never started, and it shows no update since 2026-10-25"]]
    assert (repo / ".colony" / "future-work.md").read_text().endswith("- 2026-11-05: the login form (was #21)\n")
    out = capsys.readouterr().out
    assert "open cards per lead: ana-lead 3 → 1, sam-lead 1 → 1" in out
    assert "stale cards: 1 closed, 1 moved to future-work" in out


def test_tidy_archives_done_items_after_7_days(gh, repo, capsys):  # noqa: F811
    quiet(gh, items=[card(40, "Done", "2026-10-28 14:00 UTC"),
                     card(41, "In review", "2026-10-01 10:00 UTC", state="CLOSED", closed="2026-11-01T00:00:00Z"),
                     card(42, "Done", "2026-10-01 10:00 UTC", state="CLOSED", closed="2026-11-04T00:00:00Z"),
                     card(43, "Done", "2026-10-29 15:00 UTC")])
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert gh.called("project", "item-archive") == [["project", "item-archive", "3", "--owner", "acme", "--id", "I40"]]
    assert "board items archived: 1" in capsys.readouterr().out


def test_one_run_makes_at_most_tidy_writes_github_changes_the_finished_cards_and_the_oldest_first(gh, repo,  # noqa: F811
                                                                                                capsys):
    """On 2026-12-17 one trial batch's tidy archived 230 board items in five minutes. A run makes at most [limits]
    tidy_writes GitHub changes: a finished card's close before any archive, the item done longest first, and it says
    what waits for a later run."""
    done = [card(n, "Done", "2026-10-01 10:00 UTC", state="CLOSED", closed=f"2026-10-{day:02d}T00:00:00Z")
            for n, day in ((50, 9), (51, 3), (52, 7), (53, 1), (54, 5))]
    quiet(gh, items=[*done, card(55, "Done", "2026-11-04 10:00 UTC")])
    assert tidy.run_tidy({**CONFIG, "limits": {"tidy_writes": 3}}, repo) == 0
    assert [call[:3] for call in changes(gh)] == [["issue", "close", "55"]] + [["project", "item-archive", "3"]] * 2
    assert [call[-1] for call in gh.called("project", "item-archive")] == ["I53", "I51"]
    out = capsys.readouterr().out
    assert "board items archived: 2" in out
    assert "left for later runs, past this run's [limits] tidy_writes: 3 board items to archive" in out


def test_tidy_writes_0_makes_no_github_change_at_all(gh, repo, capsys):  # noqa: F811
    """Trial 2: the end-of-batch tidy could not be turned down to no writes, since [limits] tidy_writes had to be at
    least 1. With 0 a run changes nothing on GitHub, a rotation included, and says what waits."""
    gh.answer("api repos/acme/demo/issues/5", {"state": "open", "title": wait.COORDINATION, "comments": 250})
    quiet(gh, issues=[{"number": 5, "title": wait.COORDINATION}],
          items=[card(20, "In progress", "2026-10-20 10:00 UTC"), card(40, "Done", "2026-10-01 10:00 UTC"),
                 card(55, "Done", "2026-11-04 10:00 UTC")])
    assert tidy.run_tidy({**CONFIG, "limits": {"tidy_writes": 0}}, repo) == 0
    assert changes(gh) == []
    out = capsys.readouterr().out
    assert "left for later runs, past this run's [limits] tidy_writes: " in out and "1 issues to rotate" in out
    with pytest.raises(cli.ColonyError, match="tidy_writes must be a whole number of at least 0, not -1"):
        tidy.limits({"limits": {"tidy_writes": -1}})
    with pytest.raises(cli.ColonyError, match="stale_days must be a whole number of at least 1, not 0"):
        tidy.limits({"limits": {"stale_days": 0}})


def test_a_card_whose_close_waits_for_a_later_run_keeps_its_worktree_and_branch(gh, repo, monkeypatch):  # noqa: F811
    quiet(gh, items=[card(60, "Done", "2026-11-04 10:00 UTC"), card(61, "Done", "2026-11-04 10:00 UTC")])
    seen = {}
    monkeypatch.setattr(tidy, "worktree_steps", lambda *args: seen.setdefault("worktrees", set(args[3])) and [])
    monkeypatch.setattr(tidy, "branch_steps", lambda *args: seen.setdefault("branches", set(args[3])) and [])
    tidy.plan({**CONFIG, "limits": {"tidy_writes": 1}}, repo, tidy.board.utcnow())
    assert seen == {"worktrees": {60}, "branches": {60}}


def test_tidy_leaves_delete_branch_on_merge_off_and_says_so(gh, repo, capsys):  # noqa: F811
    quiet(gh, info={"delete_branch_on_merge": False})
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert gh.called("api", "-X") == []
    assert "delete_branch_on_merge: off, left as it is" in capsys.readouterr().out


# Worktrees


def worktree(repo, branch, dirty=False):
    """A worktree beside the repo on a new branch, with an untracked file when dirty."""
    path = repo.parent / branch.replace("/", "-")
    git(repo, "worktree", "add", "-q", "-b", branch, str(path))
    if dirty:
        (path / "notes.txt").write_text("not committed\n")
    return path


def test_tidy_removes_a_closed_cards_clean_worktree_and_keeps_a_dirty_one_and_the_main_checkout(gh, repo,  # noqa: F811
                                                                                             capsys):
    clean, dirty = worktree(repo, "builder-1/12"), worktree(repo, "builder-2/13", dirty=True)
    still_open, batch = worktree(repo, "builder-3/14"), worktree(repo, "demo/batch-b1")
    git(repo, "checkout", "-q", "-b", "builder-9/15")  # the main checkout, on a closed card's branch
    quiet(gh, issues=[{"number": 14, "title": "builder-3: card 14"}])
    gh.answer("issue view", {"state": "CLOSED"})
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert not clean.exists() and dirty.exists() and still_open.exists() and batch.exists() and repo.exists()
    assert not gh.called("issue", "view", "14")
    assert "builder-1/12" in git(repo, "branch", "--list", "builder-1/12")  # the branch stays: only the folder goes
    out = capsys.readouterr().out
    assert re.search(r"worktrees: 1 removed, \d+ bytes freed, 1 kept: " +
                     re.escape(f"{dirty} (uncommitted or untracked changes)"), out)


def detached(repo, name):
    """A detached worktree beside the repo, as Colony makes for a walk, a merge or an image."""
    path = repo.parent / name
    git(repo, "worktree", "add", "-q", "--detach", str(path))
    return path


def test_tidy_removes_the_worktrees_of_merged_cards_and_ended_batches_merges_and_retros_and_prints_the_space_freed(
        gh, repo, capsys):  # noqa: F811
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    merged = worktree(repo, "builder-1/12")
    batch, fix, retro = worktree(repo, "demo/batch-b1"), worktree(repo, "demo/fix-b1-12-r1"), worktree(repo, "demo/retro-b1")
    walk, merge, image = detached(repo, "demo-batch-b1-walk"), detached(repo, "demo-merge"), detached(repo, "demo-image-7")
    running, fresh = worktree(repo, "demo/batch-b2"), worktree(repo, "demo/batch-b3")
    reports = batch / ".colony" / "reports" / "b1"
    reports.mkdir(parents=True)
    # A batch's own untracked state never keeps its worktree once its retro has run (card 2884: until then it does).
    (reports / "state.json").write_text(json.dumps({tidy.RETRO: "ran"}))
    quiet(gh, issues=[{"number": 12, "title": "builder-1: card 12"}])
    gh.answer("pr list", [{"number": 80, "headRefName": "builder-1/12", "baseRefName": "dev", "state": "MERGED"},
                          {"headRefName": "demo/batch-b1", "state": "MERGED"},
                          {"headRefName": "demo/fix-b1-12-r1", "state": "MERGED"},
                          {"headRefName": "demo/retro-b1", "state": "CLOSED"},
                          {"headRefName": "demo/batch-b2", "state": "CLOSED"},
                          {"headRefName": "demo/batch-b2", "state": "OPEN"}])
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert not any(path.exists() for path in (merged, batch, fix, retro, walk, merge, image))
    assert running.exists() and fresh.exists() and repo.exists()  # an open pull request, and none yet
    assert len([call for call in gh.calls() if call[:2] == ["pr", "list"]]) == 1
    out = capsys.readouterr().out
    # Card #12 is off the board, and its merged pull request finishes it, so tidy closes it before its worktree goes.
    assert "#12: closed: #80 merged into dev" in out and "card #12 is closed" in out
    assert "demo/retro-b1's pull request closed" in out
    assert re.search(r"worktrees: 7 removed, [\d.]+ (bytes|KB|MB) freed, 0 kept", out)


def ended_batch(gh, repo, state):
    """An ended batch's worktree, demo/batch-b1 with its pull request merged, whose reports hold `state`."""
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    batch = worktree(repo, "demo/batch-b1")
    reports = batch / ".colony" / "reports" / "b1"
    reports.mkdir(parents=True)
    (reports / "review-1.md").write_text("open: 0\n")
    (reports / "state.json").write_text(json.dumps(state))
    quiet(gh)
    gh.answer("pr list", [{"headRefName": "demo/batch-b1", "state": "MERGED"}])
    return batch, reports


def test_tidy_keeps_an_ended_batchs_reports_until_its_retro_has_run_or_it_needs_none(gh, repo, capsys):
    """Card 2884: on 2026-12-02 tidy removed the fitness-cards-fix batch's reports before its retro ran, so the
    retro had nothing to read."""
    batch, reports = ended_batch(gh, repo, {"result": "done"})
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert (reports / "review-1.md").exists()
    assert tidy.mark_retro(reports, "none")
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert not batch.exists()


def test_tidy_names_a_batch_whose_reports_it_keeps_for_its_retro(gh, repo, capsys):
    ended_batch(gh, repo, {"result": "done"})
    assert tidy.run_tidy(CONFIG, repo) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if "b1" in line]
    assert lines == ["  batch b1: its reports stay until its retro runs, `colony retro --name b1`, or "
                     "`colony retro --name b1 --skip` marks it as needing none"]


def test_tidy_keeps_a_merge_worktree_whose_head_is_not_in_the_base(gh, repo, capsys):  # noqa: F811
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    merge = detached(repo, "demo-merge")
    (merge / "b.txt").write_text("b\n")
    git(merge, "add", "-A")
    git(merge, "commit", "-qm", "not merged yet")
    quiet(gh)
    assert tidy.run_tidy(CONFIG, repo) == 0
    assert merge.exists()


def test_tidy_dry_run_lists_the_worktrees_it_leaves_with_their_size_and_last_commit_date(gh, repo, capsys):  # noqa: F811
    working, dirty = worktree(repo, "builder-3/14"), worktree(repo, "builder-2/13", dirty=True)
    (working / "big.bin").write_bytes(b"x" * 5000)
    quiet(gh, issues=[{"number": 14, "title": "builder-3: card 14"}])
    gh.answer("issue view", {"state": "CLOSED"})
    assert tidy.run_tidy(CONFIG, repo, dry=True) == 0
    assert working.exists() and (working / "big.bin").exists() and dirty.exists()
    out = capsys.readouterr().out
    today = git(repo, "log", "-1", "--format=%cs")
    assert "The other worktrees, which tidy leaves:" in out
    assert re.search(rf"{re.escape(str(working))}: 5\.\d KB, last commit {today}", out)
    assert re.search(rf"{re.escape(str(dirty))}: \d+ bytes, last commit {today}", out)
    assert str(repo) + ":" not in out  # the main checkout is never listed


@pytest.fixture
def other_clone(repo):
    """Another clone, as Colony's own beside a product repo, with main on origin, and a config for `repo` whose
    worktrees folder is repo/.worktrees."""
    other = repo.parent / "colony-clone"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    (other / "c.txt").write_text("c\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "colony base")
    git(other, "remote", "add", "origin", str(repo.parent / "colony-origin.git"))  # never fetched
    git(other, "update-ref", "refs/remotes/origin/main", "HEAD")
    folder = repo / ".worktrees"
    folder.mkdir()
    return other, {**CONFIG, "project": {**CONFIG["project"], "worktrees": str(folder)}}


def foreign(other, folder, branch, merged=False, dirty=False, commit=True):
    """A worktree of `other` in `folder` on `branch`, as `colony take`'s command makes it from the other clone, with a
    commit of its own unless `commit` is false, merged into the other clone's origin/main when `merged`."""
    path = folder / f"puffin-{branch.replace('/', '-')}"
    git(other, "worktree", "add", "-q", "-b", branch, str(path), "origin/main")
    if commit:
        (path / f"{branch.replace('/', '-')}.txt").write_text("fix\n")
        git(path, "add", "-A")
        git(path, "commit", "-qm", f"fix on {branch}")
    if merged:
        git(other, "update-ref", "refs/remotes/origin/main", git(path, "rev-parse", "HEAD"))
    if dirty:
        (path / "notes.txt").write_text("not committed\n")
    return path


def test_tidy_removes_another_clones_merged_worktree_in_its_folder_and_leaves_dirty_unmerged_and_open_ones(
        gh, repo, other_clone, capsys):  # noqa: F811
    """99 worktrees of the Colony clone sat in the Calendar repo's .worktrees: Colony fix cards' builders made them
    there, and each repo's tidy listed only its own clone's."""
    other, config = other_clone
    folder = repo / ".worktrees"
    merged = foreign(other, folder, "builder-1/12", merged=True)
    unmerged = foreign(other, folder, "builder-2/13")
    dirty = foreign(other, folder, "builder-3/14", merged=True, dirty=True)
    still_open = foreign(other, folder, "builder-4/15", merged=True)
    fresh = foreign(other, folder, "cfix-16", commit=False)
    gone = foreign(other, folder, "builder-5/17")
    git(gone, "config", "branch.builder-5/17.remote", "origin")
    git(gone, "config", "branch.builder-5/17.merge", "refs/heads/builder-5/17")  # pushed, then deleted on merge
    git(other, "update-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    later = git(other, "commit-tree", "origin/main^{tree}", "-p", "origin/main", "-m", "main moves on")
    git(other, "update-ref", "refs/remotes/origin/main", later)
    quiet(gh, issues=[{"number": 15, "title": "builder-4: card 15"}])
    gh.answer("issue view", {"state": "CLOSED"})
    assert tidy.run_tidy(config, repo, dry=True) == 0
    out = capsys.readouterr().out
    assert merged.exists() and f"remove the worktree {merged} of {other}" in out
    assert "The other worktrees, which tidy leaves:" in out and f"{unmerged}:" in out and f"{dirty}:" in out
    assert tidy.run_tidy(config, repo) == 0
    assert not merged.exists() and not gone.exists()
    assert unmerged.exists() and dirty.exists() and still_open.exists() and fresh.exists()
    out = capsys.readouterr().out
    assert "its branch builder-5/17 is gone from origin" in out
    assert f"{dirty} (uncommitted or untracked changes, a worktree of {other})" in out
    assert str(merged) not in git(other, "worktree", "list")


# colony tidy


def test_tidy_dry_run_prints_the_plan_and_changes_nothing(gh, repo, tmp_path, capsys, monkeypatch):  # noqa: F811
    clean = worktree(repo, "builder-1/12")
    gh.answer("api repos/acme/demo/issues/5", {"state": "open", "title": wait.COORDINATION, "comments": 250})
    quiet(gh, issues=[{"number": 5, "title": wait.COORDINATION}],
          items=[card(20, "In progress", "2026-10-20 10:00 UTC"), card(21, "To do", "2026-10-20 10:00 UTC"),
                 card(40, "Done", "2026-10-01 10:00 UTC")],
          info={"delete_branch_on_merge": False})
    gh.answer("issue view", {"state": "CLOSED"})
    args = parse("tidy", "--dry-run")
    monkeypatch.chdir(repo)
    assert args.run(CONFIG, args) == 0
    assert changes(gh) == []
    assert clean.exists() and not (repo / ".colony").exists()
    assert not (tmp_path / "home" / ".colony" / "demo" / "lead-coordination.json").exists()
    out = capsys.readouterr().out
    for planned in ("dry run, nothing changes", "#20: closed:", "#21: moved to future-work",
                    "rotate #5 Colony: coordination: 250 comments", "archive #40",
                    f"remove the worktree {clean}", "ana-lead 2 → 0 (planned)"):
        assert planned in out, planned
    assert "turn on delete_branch_on_merge" not in out and "delete_branch_on_merge: off, left as it is" in out


def test_a_failing_step_says_so_and_the_others_go_on(gh, repo, capsys):  # noqa: F811
    quiet(gh, items=[card(20, "In progress", "2026-10-20 10:00 UTC"), card(40, "Done", "2026-10-01 10:00 UTC")])
    gh.answer("issue close", "", code=1)
    assert tidy.run_tidy(CONFIG, repo) == 1
    assert gh.called("project", "item-archive")
    out = capsys.readouterr().out
    assert "failed: #20: closed" in out and "stale cards: 0 closed" in out and "board items archived: 1" in out


def test_tidy_skips_the_card_board_in_hack_mode(gh, repo, capsys):  # noqa: F811
    hack = {**CONFIG, "project": {**CONFIG["project"], "mode": "hack"}, "features": {"board": False}}
    gh.answer("issue list", [{"number": 5, "title": wait.COORDINATION}])
    gh.answer("api repos/acme/demo", REPO_INFO)
    assert tidy.run_tidy(hack, repo) == 0
    assert not gh.called("project") and not gh.called("api", "repos/acme/demo/issues/5")
    assert "open cards per lead: none" in capsys.readouterr().out


def test_tidy_and_card_are_commands_on_the_command_line():
    args = cli.build_parser().parse_args(["tidy", "--dry-run"])
    assert args.run is tidy.tidy and args.dry_run
    args = cli.build_parser().parse_args(["card", "new", "t", "--body", "b", "--size", "L", "--lead", "ana-lead"])
    assert (args.run, args.size, args.lead) == (tidy.card_new, "L", "ana-lead")
    assert cli.build_parser().parse_args(["idea", "dark mode"]).run is tidy.idea
    assert cli.build_parser().parse_args(["batch", "--name", "demo", "--review"]).card is None


def test_limits_come_from_the_config_and_must_be_whole_numbers():
    assert tidy.limits({"limits": {"issue_comments": 50}})["issue_comments"] == 50
    assert tidy.limits({})["open_cards_per_lead"] == 10
    with pytest.raises(cli.ColonyError, match="\\[limits\\] stale_days must be a whole number"):
        tidy.limits({"limits": {"stale_days": "a week"}})


def test_an_old_coordination_number_starts_its_check_clock_without_a_call(gh, tmp_path):  # noqa: F811
    state = tmp_path / "home" / ".colony" / "demo"
    state.mkdir(parents=True)
    (state / "lead-coordination.json").write_text('{"repo": "acme/demo", "number": 5}')
    assert wait.coordination_issue("acme/demo", "demo") == 5
    assert gh.calls() == [] and (state / "lead-coordination-checked.json").exists()


def test_the_future_work_path_finds_a_folders_readme_refuses_two_registers_and_follows_the_setting(repo):
    vault = {"features": {"knowledge": True}}
    for page in ("knowledge/future-work/README.md", "knowledge/future-work/assistant/README.md", ".colony/future-work.md"):
        (repo / page).parent.mkdir(parents=True, exist_ok=True)
        (repo / page).write_text("# Future work\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "registers")
    assert tidy.future_work_path(vault, repo) == repo / "knowledge/future-work/README.md"
    assert tidy.future_work_path({"features": {"knowledge": False}}, repo) == repo / ".colony/future-work.md"
    (repo / "knowledge/future-work.md").write_text("# Future work\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a second register")
    with pytest.raises(cli.ColonyError, match=r"knowledge/ holds 2 future-work registers, knowledge/future-work\.md, "
                                              r"knowledge/future-work/README\.md: .*\[knowledge\] future_work"):
        tidy.future_work_path(vault, repo)
    named = {**vault, "knowledge": {"future_work": "plans/ideas.md"}}
    assert tidy.future_work_path(named, repo) == repo / "plans/ideas.md"


def test_open_items_read_past_a_board_posts_prefix_and_markup():
    found = tidy.open_items([comment("**[Ana's Claude] for bo-lead: question: is /api up? (from ana-lead)**")], False)
    assert found == ["for bo-lead: question: is /api up? (from ana-lead)"]


POSTED = re.compile(r'colony post (?:<n> |#?\d+ )?(\S+) "([^"]+)"( --urgent)?')


def test_every_line_the_playbook_skills_and_docs_tell_agents_to_post_is_a_permitted_kind():
    root = Path(__file__).resolve().parent.parent
    pages = [root / "colony" / "playbook.md", *sorted((root / "colony" / "skills").glob("*/SKILL.md")),
             *sorted((root / "docs").glob("*.md"))]
    found = 0
    for page in pages:
        for to, sentence, urgent in POSTED.findall(page.read_text()):
            if re.fullmatch(r"<[^>]+>", sentence):  # the command's syntax, not a line to post
                continue
            found += 1
            sentence = f"urgent: {sentence}" if urgent else sentence  # --urgent starts it so
            tidy.check_kind(to != "lead", to, sentence)  # a line for `lead` is a builder's; any other, the lead's
    assert found >= 15


def commit(repo, branch, name, start="main"):
    """A commit that adds the file `name`, on `branch` made from `start`; the main checkout goes back to main. Its
    sha."""
    git(repo, "checkout", "-q", "-B", branch, start)
    (repo / name).write_text(f"{name}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"add {name}")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return sha


def on_origin(repo, branch, sha):
    """Origin's copy of a branch, as a fetch leaves it."""
    git(repo, "update-ref", f"refs/remotes/origin/{branch}", sha)


def deleted(gh):  # noqa: F811
    """The branches tidy deleted on origin, in order."""
    return [call[3].removeprefix("repos/acme/demo/git/refs/heads/") for call in gh.calls()
            if call[:3] == ["api", "-X", "DELETE"]]


@pytest.fixture
def branched(repo):
    """A repo whose origin/dev holds card 12's work and a squashed copy of card 15's, beside branches tidy must keep."""
    w12 = commit(repo, "builder-1/12", "w12.txt")
    w15 = commit(repo, "builder-5/15", "w15.txt")
    git(repo, "checkout", "-q", "-b", "dev-line", w12)
    git(repo, "cherry-pick", w15)  # card 15 landed by patch, as a squash merge leaves it
    (repo / "after.txt").write_text("after\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "after")
    dev = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "dev-line")
    on_origin(repo, "dev", dev)
    on_origin(repo, "builder-1/12", w12)
    on_origin(repo, "builder-5/15", w15)
    on_origin(repo, "demo/batch-b1", w12)
    on_origin(repo, "builder-3/14", w12)  # merged, but card 14 is still open
    on_origin(repo, "feat/open", w12)  # merged, but its pull request is open
    on_origin(repo, "release/1", w12)  # protected by [safety] protect
    on_origin(repo, "colony-shared", w12)
    on_origin(repo, "fresh", dev)  # just made from dev, with no work of its own yet
    on_origin(repo, "builder-2/13", commit(repo, "builder-2/13", "w13.txt"))  # work dev doesn't have
    git(repo, "branch", "-q", "-D", "builder-2/13")
    return repo


def config(**tidy_table):
    """The test config, with [safety] protect and, when given, a [tidy] table."""
    return {**CONFIG, "safety": {"protect": ["release/*"]}, **({"tidy": tidy_table} if tidy_table else {})}


def test_tidy_deletes_branches_whose_work_is_on_dev_by_commit_or_by_patch_and_keeps_the_rest(gh, branched,  # noqa: F811
                                                                                            capsys):
    quiet(gh, issues=[{"number": 14, "title": "builder-3: card 14"}])
    gh.answer("pr list", [{"headRefName": "feat/open", "state": "OPEN"}])
    assert tidy.run_tidy(config(), branched) == 0
    assert deleted(gh) == ["builder-1/12", "builder-5/15", "demo/batch-b1"]
    assert git(branched, "branch", "--list", "builder-1/12", "builder-5/15") == ""
    left = git(branched, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/")
    assert set(left.split()) == {"origin/dev", "origin/builder-3/14", "origin/feat/open", "origin/release/1",
                                 "origin/colony-shared", "origin/fresh", "origin/builder-2/13"}
    out = capsys.readouterr().out
    assert "delete the branch builder-1/12 (origin and here): merged into origin/dev" in out
    assert "delete the branch builder-5/15 (origin and here): landed on origin/dev by patch" in out
    assert "branches: 3 deleted, 1 kept with work on no target" in out


def test_tidy_dry_run_plans_the_branch_deletions_and_deletes_nothing(gh, branched, capsys):  # noqa: F811
    quiet(gh)
    assert tidy.run_tidy(config(), branched, dry=True) == 0
    assert deleted(gh) == [] and "builder-1/12" in git(branched, "branch", "--list", "builder-1/12")
    out = capsys.readouterr().out
    assert "  - delete the branch demo/batch-b1 (origin): merged into origin/dev" in out
    assert "branches: 5 deleted, 1 kept with work on no target (planned)" in out


def test_tidy_leaves_branches_alone_when_delete_branches_is_off(gh, branched, capsys):  # noqa: F811
    quiet(gh)
    assert tidy.run_tidy(config(delete_branches=False), branched) == 0
    assert deleted(gh) == []
    assert "branches: off ([tidy] delete_branches)" in capsys.readouterr().out
    with pytest.raises(cli.ColonyError, match="must be true or false"):
        tidy.deletes_branches(config(delete_branches="no"))


def test_tidy_deletes_the_branch_of_a_worktree_it_removes_in_the_same_run_and_keeps_one_still_checked_out(
        gh, branched, capsys):  # noqa: F811
    done = branched.parent / "builder-1-12"
    git(branched, "worktree", "add", "-q", str(done), "builder-1/12")  # card 12 is closed: its worktree goes
    working = branched.parent / "builder-5-15"
    git(branched, "worktree", "add", "-q", str(working), "builder-5/15")
    quiet(gh, issues=[{"number": 15, "title": "builder-5: card 15"}])
    gh.answer("issue view", {"state": "CLOSED"})
    assert tidy.run_tidy(config(), branched) == 0
    assert not done.exists() and working.exists()
    assert "builder-1/12" in deleted(gh) and "builder-5/15" not in deleted(gh)
    assert git(branched, "branch", "--list", "builder-1/12") == ""


def test_tidy_drops_a_removed_batchs_fix_branches_and_worktrees_and_keeps_a_running_batchs(gh, branched,  # noqa: F811
                                                                                           capsys):
    """Regression (#2702): a removed batch's local fix branches stayed, and a rerun of it stopped at round 1's fixer;
    a running batch, whose worktree is there, keeps its own."""
    running = branched.parent / "demo-batch-b1"
    git(branched, "worktree", "add", "-q", "-b", "demo/batch-b1", str(running), "main")
    commit(branched, "demo/fix-b1-12-r1", "f1.txt")
    commit(branched, "demo/fix-b0-11-r1", "f0.txt")
    commit(branched, "demo/fix-b0-11-r2", "f2.txt")
    fixing = branched.parent / "demo-fix-b0-11-r2"
    git(branched, "worktree", "add", "-q", str(fixing), "demo/fix-b0-11-r2")
    (fixing / ".colony").mkdir()
    (fixing / ".colony" / "notes.md").write_text("a fixer's own untracked file\n")
    quiet(gh)
    assert tidy.run_tidy(config(), branched) == 0
    assert git(branched, "branch", "--list", "demo/fix-*").split() == ["demo/fix-b1-12-r1"]
    assert running.exists() and not fixing.exists()
    assert not [name for name in deleted(gh) if "fix-" in name]
    out = capsys.readouterr().out
    assert "delete the fix branch demo/fix-b0-11-r1 (here): batch b0 has been removed" in out
    assert "delete the fix branch demo/fix-b0-11-r2 (here) and its worktree: batch b0 has been removed" in out
    assert "branches: 6 deleted, 2 kept with work on no target" in out  # the running batch's fix branch is one


def aged(path: Path, days: float, text: str = "{}") -> Path:
    """Write a file whose last change was `days` days ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    then = time.time() - days * 86400
    os.utime(path, (then, then))
    return path


def test_tidy_removes_the_state_of_helpers_long_gone_and_old_reports_never_a_live_ones_or_a_leads(
        gh, repo, capsys):  # noqa: F811
    folder = wait.state_folder(CONFIG["project"]["name"])
    gone = [aged(folder / f"builder-4{part}", 20) for part in (
        ".json", ".heartbeat", "-status.json", "-handover.json", "-listener.json", "-pulse.json", "-intent.json",
        "-orders.json", "-delivered.json", "-acked.json", "-shown.json", "-shown.lock", "-starts.lock", "-queue.json",
        "-waiting.json", "-folded.json", "-asking.json", "-opened.json", ".profile.toml")]
    live = [aged(folder / "builder-5-handover.json", 20), aged(folder / "builder-5-status.json", 0)]
    lead = [aged(folder / "ana-web-lead.heartbeat", 30), aged(folder / "ana-web-lead-handover.json", 30),
            aged(folder / "builder-4-web-lead-status.json", 1)]
    shared = [aged(folder / "decisions.json", 30), aged(folder / "lead-coordination.json", 30),
              aged(folder / "lead.heartbeat", 30)]
    old_report, new_report = aged(folder / "preview-reports" / "r1" / "report.md", 20), \
        aged(folder / "launch" / "builder-5.sh", 0)
    os.utime(old_report.parent, (time.time() - 20 * 86400,) * 2)
    old_launch = aged(folder / "launch" / "builder-4.sh", 20)
    quiet(gh)
    now = datetime.now(timezone.utc)  # the files' times are real, and the stand-in's clock is fixed
    assert tidy.run_tidy(CONFIG, repo, dry=True, now=now) == 0
    out = capsys.readouterr().out
    assert f"remove {len(gone)} state files of builder-4: none changed in 7 days" in out
    assert "remove 2 preview reports and launch files older than 7 days" in out
    assert "builder-5" not in out and "ana-web-lead" not in out and "of lead" not in out
    assert all(path.exists() for path in gone + [old_launch, old_report])
    assert tidy.run_tidy(CONFIG, repo, now=now) == 0
    assert not any(path.exists() for path in gone + [old_launch, old_report.parent])
    assert all(path.exists() for path in live + lead + shared + [new_report])
    assert f"old state files removed: {len(gone) + 2}" in capsys.readouterr().out
