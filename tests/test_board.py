"""Tests for `colony board`: init and set build the right gh calls, against a stand-in gh on PATH."""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import stub_path
from colony import board, cli, wait

GH_STUB = """#!{python}
import json, os, pathlib, sys, time
here = pathlib.Path(__file__).resolve().parent
args = sys.argv[1:]
# Colony may run several gh calls at once (wait.side_by_side): the log and the answers are read and written under one
# lock, since on Windows two appends at once lose or tear a line.
lock = open(here / "stub.lock", "a")
if os.name == "nt":
    import msvcrt
    while True:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            time.sleep(0.01)
else:
    import fcntl
    fcntl.flock(lock, fcntl.LOCK_EX)
with open(here / "calls.jsonl", "a") as log:
    log.write(json.dumps(args) + "\\n")
answers_path = here / "answers.json"
answers = json.loads(answers_path.read_text()) if answers_path.exists() else []
words = " ".join(args)
found = next(((i, answer) for i, answer in enumerate(answers) if answer["match"] in words), None)
if found and found[1]["once"]:
    del answers[found[0]]
    answers_path.write_text(json.dumps(answers))
if os.name == "nt":
    lock.seek(0)
    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
lock.close()
if found:
    sys.stdout.write(found[1]["out"])
    sys.exit(found[1]["code"])
"""
CONFIG = {"project": {"name": "demo", "repo": "acme/demo", "base": "dev", "checks": "make check",
                      "worktrees": "~/trees"},
          "accounts": {"main": {"config_dir": "~/.claude", "person": "ana"}},
          "roles": {role: {"model": "m", "effort": "high"} for role in cli.ROLES}}
NOW = datetime(2026, 11, 5, 14, 5, tzinfo=timezone.utc)


class Gh:
    """The stand-in gh: answer calls whose words hold a match, first match first, and read back every call made."""

    def __init__(self, bin_dir: Path):
        self.bin = bin_dir

    def answer(self, match: str, out="", code: int = 0, once: bool = False, default: bool = False) -> None:
        """Answer each later call whose words hold `match` with `out` (a dict or list is JSON) and exit `code`. A
        `default` answer stays behind every other, so a test's own answer for the same call comes first."""
        path = self.bin / "answers.json"
        answers = json.loads(path.read_text()) if path.exists() else []
        text = out if isinstance(out, str) else json.dumps(out)
        entry = {"match": match, "out": text, "code": code, "once": once, "default": default}
        at = len(answers) if default else next((i for i, a in enumerate(answers) if a.get("default")), len(answers))
        answers.insert(at, entry)
        path.write_text(json.dumps(answers))

    def edits(self) -> list[list[str]]:
        """Each board field write, as the end of a `gh project item-edit`: [field id, --text or
        --single-select-option-id, value] or [--field-id, field id, --clear], whether it went alone or with others in
        one mutation (board.edits_mutation)."""
        found = []
        for call in self.calls():
            if call[:2] == ["project", "item-edit"]:
                found.append(call[-3:])
            for query in (arg for arg in call if arg.startswith("query=mutation { f0: ")):
                for kind, field, given in re.findall(r"(update|clear)ProjectV2ItemFieldValue\(input: \{[^}]*?"
                                                     r'fieldId: "([^"]+)"(?:, value: \{(\w+: "[^"]*")\})?', query):
                    if kind == "clear":
                        found.append(["--field-id", field, "--clear"])
                        continue
                    name, value = given.split(": ", 1)
                    flag = "--single-select-option-id" if name == "singleSelectOptionId" else "--text"
                    found.append([field, flag, json.loads(value)])
        return found

    def calls(self) -> list[list[str]]:
        """Each call's arguments, in order."""
        log = self.bin / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def called(self, *words: str) -> list[list[str]]:
        """The calls that start with these words."""
        return [call for call in self.calls() if call[:len(words)] == list(words)]


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A temporary HOME, the stand-in gh first on PATH, and a fixed clock."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(GH_STUB.replace("{python}", sys.executable))
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", stub_path(bin_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(board, "utcnow", lambda: NOW)
    found = Gh(bin_dir)
    found.answer("mutation { f0: ", {"data": {}}, default=True)  # several field writes, one mutation (edits_mutation)
    found.answer("projectItems", {"data": {"repository": {"issue": {"projectItems": {"nodes": []}}}}},
                 default=True)  # a card on no board, as GitHub answers it: an empty answer is an error (wait.gh_json)
    return found


def field(id, name, data_type="TEXT", options=None):
    """One board field as the fields query answers it."""
    node = {"id": id, "name": name, "dataType": data_type}
    if options is not None:
        node["options"] = [{"id": f"{id}-{i}", "name": opt, "color": "GRAY", "description": ""}
                           for i, opt in enumerate(options)]
    return node


def fields_answer(*nodes):
    """The fields query's answer."""
    return {"data": {"node": {"fields": {"nodes": list(nodes)}}}}


FULL = [field("F1", "Title"), field("F2", "Status", "SINGLE_SELECT", board.STATUS), field("F3", "Lead"),
        field("F4", "Helper"), field("F5", "Size", "SINGLE_SELECT", board.SIZES), field("F6", "Last update")]
LISTED = {"projects": [{"number": 3, "id": "PVT_3", "title": "Colony: demo", "closed": False,
                        "url": "https://github.com/orgs/acme/projects/3"}]}


def parse(*argv):
    """Parse a `colony board ...` command line the way cli.py will, through board.add_commands."""
    parser = argparse.ArgumentParser()
    board.add_commands(parser.add_subparsers(dest="command"))
    return parser.parse_args(list(argv))


def test_init_makes_the_board_links_it_and_adds_its_five_fields_with_their_options(gh, capsys):
    gh.answer("project list", {"projects": []})
    gh.answer("project create", {"number": 7, "id": "PVT_7", "url": "https://github.com/orgs/acme/projects/7"})
    gh.answer("fields(first", fields_answer(field("F1", "Title"),
                                            field("F2", "Status", "SINGLE_SELECT", ("Todo", "In Progress", "Done"))))
    gh.answer("updateProjectV2Field", {"data": {"updateProjectV2Field": {"projectV2Field": {"id": "F2"}}}})
    args = parse("board", "init")
    assert args.run(CONFIG, args) == 0

    assert gh.called("project", "create") == [["project", "create", "--owner", "acme", "--title", "Colony: demo",
                                               "--format", "json"]]
    assert gh.called("project", "link") == [["project", "link", "7", "--owner", "acme", "--repo", "demo"]]
    created = gh.called("project", "field-create")
    assert [call[call.index("--name") + 1] for call in created] == ["Lead", "Helper", "Size", "Last update"]
    size = next(call for call in created if "Size" in call)
    assert size[-4:] == ["--data-type", "SINGLE_SELECT", "--single-select-options", "S,M,L"]
    assert next(call for call in created if "Helper" in call)[-2:] == ["--data-type", "TEXT"]
    assert list(board.FIELDS) == ["Status", "Lead", "Helper", "Size", "Last update"]
    # Status keeps its options' ids, so no card loses its value, takes the playbook's spelling, and gains In review.
    mutation = next(call for call in gh.called("api", "graphql") if "updateProjectV2Field" in " ".join(call))
    query = mutation[mutation.index("-f") + 1]
    assert 'id: "F2-0", name: "To do"' in query and 'id: "F2-1", name: "In progress"' in query
    assert 'name: "In review", color: YELLOW' in query and 'id: "F2-2", name: "Done"' in query
    assert "field=F2" in mutation
    out = capsys.readouterr().out
    assert "made the board Colony: demo: https://github.com/orgs/acme/projects/7" in out


def test_init_on_a_board_that_has_every_field_changes_nothing(gh, capsys):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    args = parse("board", "init")
    assert args.run(CONFIG, args) == 0
    assert not gh.called("project", "create") and not gh.called("project", "field-create")
    assert not [call for call in gh.calls() if "updateProjectV2Field" in " ".join(call)]
    assert "found the board" in capsys.readouterr().out


def test_set_adds_the_card_and_sets_each_field_and_stamps_last_update(gh, capsys):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_12"})
    args = parse("board", "set", "#12", "status=in progress", "Helper=builder-2", "size=m")
    assert args.run(CONFIG, args) == 0

    assert gh.called("project", "item-add") == [["project", "item-add", "3", "--owner", "acme", "--url",
                                                 "https://github.com/acme/demo/issues/12", "--format", "json"]]
    assert gh.edits() == [["F2", "--single-select-option-id", "F2-1"], ["F4", "--text", "builder-2"],
                          ["F5", "--single-select-option-id", "F5-1"], ["F6", "--text", "2026-11-05 14:05 UTC"]]
    [mutation] = [call for call in gh.calls() if call[:2] == ["api", "graphql"] and "mutation" in " ".join(call)]
    assert 'projectId: "PVT_3", itemId: "PVTI_12"' in " ".join(mutation)  # four writes, one request
    assert not gh.called("project", "item-edit")
    assert capsys.readouterr().out.strip() == ("#12 Status=in progress, Helper=builder-2, Size=m, "
                                               "Last update=2026-11-05 14:05 UTC")


def card_item_answer(*items):
    """The card item query's answer: each item as (id, project id, archived, {field id: text or option id})."""
    nodes = [{"id": id, "isArchived": archived, "project": {"id": project},
              "fieldValues": {"nodes": [{"text" if not value.startswith("F") else "optionId": value,
                                         "field": {"id": field}} for field, value in values.items()]}}
             for id, project, archived, values in items]
    return {"data": {"repository": {"issue": {"projectItems": {"nodes": nodes}}}}}


def test_set_on_a_card_already_on_the_board_adds_nothing_and_writes_only_the_fields_that_change(gh, capsys):
    # Each board write added the card first and wrote every field again, writes that changed nothing, until the
    # login's writes were spent and `colony card` and `colony take` were refused (puffin-colony #272).
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("projectItems", card_item_answer(("PVTI_OLD", "PVT_9", False, {}),
                                               ("PVTI_12", "PVT_3", False, {"F2": "F2-1", "F4": "builder-2"})))
    args = parse("board", "set", "12", "Status=In progress", "Helper=builder-2", "Size=M", "Lead=")
    assert args.run(CONFIG, args) == 0
    assert not gh.called("project", "item-add")
    assert gh.edits() == [["F5", "--single-select-option-id", "F5-1"], ["F6", "--text", "2026-11-05 14:05 UTC"]]
    assert "Status=In progress, Helper=builder-2, Size=M, Lead=(cleared)" in capsys.readouterr().out


def test_set_adds_a_card_that_is_only_in_the_boards_archive(gh):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("projectItems", card_item_answer(("PVTI_12", "PVT_3", True, {"F4": "builder-2"})))
    gh.answer("project item-add", {"id": "PVTI_12"})
    args = parse("board", "set", "12", "Helper=builder-2")
    assert args.run(CONFIG, args) == 0
    assert len(gh.called("project", "item-add")) == 1
    assert gh.edits() == [["F4", "--text", "builder-2"], ["F6", "--text", "2026-11-05 14:05 UTC"]]


def test_set_clears_a_field_given_no_value_and_stamps_last_update_on_now(gh):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_4"})
    args = parse("board", "set", "4", "Helper=", "last_update=now")
    args.run(CONFIG, args)
    assert gh.edits() == [["--field-id", "F4", "--clear"], ["F6", "--text", "2026-11-05 14:05 UTC"]]


@pytest.mark.parametrize("pair, message", [("Colour=red", "no field 'Colour'"),
                                           ("Size=XL", "Size has no option 'XL': choose from S, M, L")])
def test_set_checks_every_name_and_value_before_it_writes_anything(gh, pair, message):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    args = parse("board", "set", "12", "Helper=builder-2", pair)
    with pytest.raises(cli.ColonyError, match=message):
        args.run(CONFIG, args)
    assert not gh.called("project", "item-add") and not gh.called("project", "item-edit")


@pytest.mark.parametrize("word, option, why", [("Ready", "F2-0", False), ("Blocked", "F2-1", True),
                                               ("waiting", "F2-1", True), ("review", "F2-2", False),
                                               ("Merged", "F2-3", False)])
def test_set_takes_a_status_word_the_board_names_otherwise_and_says_which_option_it_set(gh, capsys, word, option,
                                                                                        why):
    # Leads set Status=Ready on a card they hand out and Status=Blocked on one that stalls, and both were refused as
    # no option, the top refusal self-improve logged for `colony board` (#384).
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_12"})
    args = parse("board", "set", "12", f"Status={word}")
    assert args.run(CONFIG, args) == 0
    assert gh.edits()[0] == ["F2", "--single-select-option-id", option]
    out, err = capsys.readouterr()
    assert f"Status={board.STATUS[int(option[-1])]}" in out
    assert f"the board has no Status '{word}', so it sets {board.STATUS[int(option[-1])]}" in err
    assert ("colony intent holding" in err) is why


def test_set_still_refuses_a_status_word_it_doesnt_know(gh):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    args = parse("board", "set", "12", "Status=Sleeping")
    with pytest.raises(cli.ColonyError, match="Status has no option 'Sleeping': choose from To do, In progress"):
        args.run(CONFIG, args)
    assert not gh.called("project", "item-add") and not gh.called("project", "item-edit")


def test_set_puts_a_to_do_word_in_progress_when_the_same_call_gives_the_card_a_helper(gh, capsys):
    # A lead hands out a card with `Status=Ready Helper=builder-2`: the card is being built, so To do would be wrong.
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_12"})
    args = parse("board", "set", "12", "Status=Ready", "Helper=builder-2")
    assert args.run(CONFIG, args) == 0
    assert gh.edits()[0] == ["F2", "--single-select-option-id", "F2-1"]
    out, err = capsys.readouterr()
    assert "Status=In progress" in out
    assert "the board has no Status 'Ready', so it sets In progress, since the same call gives the card a helper" in err


def test_set_prints_the_status_note_only_once_the_writes_went_through(gh, capsys):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_12"})
    gh.answer("mutation { f0: ", "", code=1)
    args = parse("board", "set", "12", "Status=Blocked")
    with pytest.raises(cli.ColonyError):
        args.run(CONFIG, args)
    assert "the board has no Status" not in capsys.readouterr().err


@pytest.mark.parametrize("old", ["State=working", "Builder=builder-2", "Tier=SMALL", "Account=main", "Branch=b/12"])
def test_set_refuses_a_field_the_five_field_board_dropped_even_on_an_old_board_that_has_it(gh, old):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL, field("F9", old.split("=")[0])))
    args = parse("board", "set", "12", old)
    with pytest.raises(cli.ColonyError, match="choose from Status, Lead, Helper, Size, Last update"):
        args.run(CONFIG, args)
    assert gh.calls() == []


def test_set_without_a_board_says_to_make_it(gh):
    gh.answer("project list", {"projects": [{"number": 1, "id": "P", "title": "Other", "closed": False}]})
    args = parse("board", "set", "12", "Status=Done")
    with pytest.raises(cli.ColonyError, match="run `colony board init`"):
        args.run(CONFIG, args)


def test_a_failing_board_call_names_the_project_scope(gh):
    gh.answer("project list", "", code=1)
    with pytest.raises(cli.ColonyError, match="gh auth refresh -s project"):
        board.find_board(CONFIG)


def test_board_number_in_the_config_names_the_project(gh):
    gh.answer("project view 9", {"number": 9, "id": "PVT_9", "url": "u"})
    assert board.find_board({**CONFIG, "board": {"number": 9}}) == {"number": 9, "id": "PVT_9", "url": "u"}
    assert not gh.called("project", "list")


def test_set_takes_field_value_pairs_and_refuses_a_bare_word():
    assert board.parse_pairs(["Status=In  progress", "Helper="]) == [("Status", "In progress"), ("Helper", "")]
    with pytest.raises(cli.ColonyError, match="not field=value"):
        board.parse_pairs(["working"])
    with pytest.raises(SystemExit):
        parse("board", "set", "twelve", "Status=Done")


def test_last_update_reads_back_what_set_writes():
    assert board.read_stamp(board.stamp(NOW)) == NOW
    assert board.read_stamp("") is None and board.read_stamp("soon") is None


def test_the_board_title_comes_from_the_config_else_the_project_name():
    from colony import board
    assert board.title({"project": {"name": "demo"}}) == "Colony: demo"
    assert board.title({"project": {"name": "demo"}, "board": {"title": "Demo Colony"}}) == "Demo Colony"


def test_board_commands_on_one_computer_read_which_board_it_is_and_its_fields_once(gh, monkeypatch):
    # The trial of 2026-12-17: every `colony post`, `take`, `card new` and `board set` read the project and its fields
    # again, 73 of a batch's 614 calls, since each card write drops the computer's read copies (wait.cached_read).
    monkeypatch.setattr(wait, "GH_SHARED", True)
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("projectItems", card_item_answer(("PVTI_12", "PVT_3", False, {})))
    for card, helper in ((12, "builder-1"), (12, "builder-2"), (12, "builder-3")):
        board.set_fields(CONFIG, card, [("Helper", helper)])
    assert len(gh.called("project", "list")) == 1
    assert len([call for call in gh.calls() if any("fields(first" in arg for arg in call)]) == 1
    assert len([call for call in gh.calls() if any("projectItems" in arg for arg in call)]) == 3  # read every time
    assert [edit[:3] for edit in gh.edits() if edit[0] == "F4"] == [["F4", "--text", "builder-1"],
                                                                     ["F4", "--text", "builder-2"],
                                                                     ["F4", "--text", "builder-3"]]


def test_a_kept_field_list_without_an_option_is_read_again_and_init_and_a_failed_write_drop_it(gh, monkeypatch):
    monkeypatch.setattr(wait, "GH_SHARED", True)
    old = [field("F1", "Title"), field("F2", "Status", "SINGLE_SELECT", ("To do",)), *FULL[2:]]
    board.keep("fields PVT_3", {board.squash(node["name"]): node for node in old})
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("projectItems", card_item_answer(("PVTI_12", "PVT_3", False, {})))
    board.set_fields(CONFIG, 12, [("Status", "Done")])  # the kept copy has no Done: GitHub's list has
    assert gh.edits()[0] == ["F2", "--single-select-option-id", "F2-3"]
    assert board.kept("fields PVT_3")["status"]["options"][3]["name"] == "Done"
    gh.answer("mutation { f0: ", "", code=1)
    with pytest.raises(cli.ColonyError):
        board.set_fields(CONFIG, 12, [("Status", "In review")])
    assert board.kept("fields PVT_3") is None and board.kept(board.board_key(CONFIG)) is None
    board.keep("fields PVT_3", {"stale": {}})
    board.init(CONFIG, parse("board", "init"))
    assert board.kept("fields PVT_3") is None


def test_without_the_computers_shared_reads_nothing_is_kept(gh):
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("project item-add", {"id": "PVTI_12"})
    board.set_fields(CONFIG, 12, [("Helper", "builder-1")])
    board.set_fields(CONFIG, 12, [("Helper", "builder-2")])
    assert len(gh.called("project", "list")) == 2 and board.kept(board.board_key(CONFIG)) is None


def test_an_empty_answer_for_a_cards_board_item_is_an_error_never_a_card_on_no_board(gh):
    """An empty answer read as `{}` made the card look off the board, and set_fields added it again: a write on no
    evidence. It is asked once more, then refused, and nothing is written."""
    gh.answer("project list", LISTED)
    gh.answer("fields(first", fields_answer(*FULL))
    gh.answer("projectItems", "")
    with pytest.raises(cli.ColonyError, match="answered nothing, twice"):
        board.set_fields(CONFIG, 12, [("Helper", "builder-1")])
    assert len([call for call in gh.calls() if any("projectItems" in arg for arg in call)]) == 2
    assert not gh.called("project", "item-add") and gh.edits() == []
