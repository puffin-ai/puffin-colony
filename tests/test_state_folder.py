"""Tests for each repo's own state folder: two repos that share a `[project] name` never share their state, and Colony
never edits an issue by a number saved for another repo (wait.claim_folder, wait.remembered_issue)."""
import json

import pytest

from colony import statuspage, wait

from conftest import REAL_CLAIM_FOLDER


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(wait, "claim_folder", REAL_CLAIM_FOLDER)
    return tmp_path / ".colony"


def test_two_repos_that_share_a_project_name_keep_their_state_apart(home, capsys):
    assert wait.claim_folder("todo", "ana/todo") == "todo"
    assert "ana/todo keeps its state in ~/.colony/todo: the first repo named todo here." in capsys.readouterr().err
    wait.write_json(wait.state_path("todo", "builder-1-status"), {"card": 3})

    assert wait.claim_folder("todo", "ana/todo-2") == "todo@ana-todo-2"
    assert "~/.colony/todo belongs to ana/todo" in capsys.readouterr().err
    assert wait.read_json(wait.state_path("todo", "builder-1-status"), None) is None  # the first repo's isn't read
    wait.write_json(wait.state_path("todo", "builder-1-status"), {"card": 7})

    assert wait.claim_folder("todo", "ana/todo") == "todo"
    assert wait.read_json(wait.state_path("todo", "builder-1-status"), None) == {"card": 3}
    assert capsys.readouterr().err == ""  # said once, at the first claim
    assert json.loads((home / "todo@ana-todo-2" / wait.OWNER).read_text()) == {"repo": "ana/todo-2"}


def test_an_older_folder_with_no_owner_stays_with_the_repo_its_files_name_most(home):
    old = home / "puffin"
    old.mkdir(parents=True)
    (old / "lead-delivered.json").write_text(json.dumps([
        "https://github.com/acme/puffin/issues/4", "repos/acme/puffin/issues/comments/9",
        "for builder-2: take puffin-ai/colony#2 (https://github.com/puffin-ai/colony/pull/2)",
        "https://github.com/users/ana/projects/1"]))  # a board's owner is no repo
    assert wait.claim_folder("puffin", "acme/puffin") == "puffin"  # its own state keeps working, with no step
    assert json.loads((old / wait.OWNER).read_text()) == {"repo": "acme/puffin"}


def test_an_older_folder_that_names_another_repo_as_often_is_claimed_by_neither(home, capsys):
    old = home / "todo"
    old.mkdir(parents=True)
    (old / "lead-delivered.json").write_text('["gh api repos/ana/trial/issues/1", "gh api repos/ana/trial-2/issues/3"]')
    assert wait.claim_folder("todo", "ana/trial-2") == "todo@ana-trial-2"
    assert "~/.colony/todo holds another repo's state" in capsys.readouterr().err
    assert wait.claim_folder("todo", "ana/trial") == "todo@ana-trial"
    assert not (old / wait.OWNER).exists()


def test_a_coordination_number_saved_for_another_repo_or_with_none_is_never_used(home, monkeypatch):
    calls = []

    def gh(*args):
        calls.append(args[:2])
        return json.dumps([{"number": 12, "title": wait.COORDINATION}])
    monkeypatch.setattr(wait, "gh", gh)
    path = wait.state_path("todo", "lead-coordination")
    for saved in (3, {"repo": "ana/trial", "number": 3}):
        wait.write_json(path, saved)
        wait.write_json(path.with_name("lead-coordination-checked.json"), 9e9)
        assert wait.coordination_issue("ana/trial-2", "todo") == 12  # found by its title in this repo, not #3
    assert calls == [("issue", "list")] * 2
    assert wait.read_json(path, None) == {"repo": "ana/trial-2", "number": 12}


def test_the_status_page_never_writes_over_an_issue_saved_for_another_repo(home, monkeypatch):
    patched = []

    def gh(*args):
        if args[0] == "api":
            patched.append(args[3])
            return "{}"
        return json.dumps([{"number": 8, "title": statuspage.TITLE}]) if args[:2] == ("issue", "list") else ""
    monkeypatch.setattr(wait, "gh", gh)
    config = {"project": {"name": "todo", "repo": "ana/trial-2"}}
    wait.write_json(statuspage.state_path(config), {"number": 3, "digest": "x", "at": 0})  # run 1's, with no repo
    assert statuspage.publish(config, "# page\n") == "https://github.com/ana/trial-2/issues/8"
    wait.write_json(statuspage.state_path(config), {"repo": "ana/trial", "number": 3, "digest": "x", "at": 0})
    statuspage.publish(config, "# page\n", force=True)
    assert patched == ["repos/ana/trial-2/issues/8"] * 2
    assert wait.read_json(statuspage.state_path(config), {})["repo"] == "ana/trial-2"
