"""Tests for the registry of the test accounts and fixtures a person prepared."""
import tomllib
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from colony import board, cli, cycle, testers, wait

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 11, 5, 14, 0, tzinfo=timezone.utc)
CONFIG = {"project": {"name": "demo", "repo": "acme/demo", "base": "dev"}, "people": {"logins": ["ana", "sam"]}}


# The registry of test accounts and fixtures


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A repo top whose .colony/ folder holds the registry."""
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(board, "utcnow", lambda: NOW)
    return tmp_path


def add(kind, name, what, **given):
    """`colony fixtures add <kind> <name> --what <what> …` as parsed arguments."""
    values = {key: None for key in ("where", "login", "secret_at", "how", "note")}
    return Namespace(kind=kind, name=name, what=what, person="ana", **{**values, **given})


def test_fixtures_add_records_references_and_list_prints_them(root, capsys):
    assert testers.fixtures_add(CONFIG, add("account", "staging-admin", "an admin on staging", where="staging",
                                            login="qa-admin@example.test", secret_at="the team vault, QA admin")) == 0
    assert testers.fixtures_add(CONFIG, add("fixture", "seeded-shop", "a shop with 40 orders",
                                            how="make seed-shop")) == 0
    out = capsys.readouterr().out
    assert "recorded account staging-admin: an admin on staging; where: staging; login: qa-admin@example.test; " \
           "secret kept in: the team vault, QA admin" in out
    assert "Commit .colony/fixtures.toml with your next change, so every computer reads it." in out
    data = tomllib.loads((root / ".colony" / "fixtures.toml").read_text())
    assert data["accounts"]["staging-admin"] == {"what": "an admin on staging", "where": "staging",
                                                 "login": "qa-admin@example.test",
                                                 "secret_at": "the team vault, QA admin", "by": "ana",
                                                 "added": "2026-11-05"}
    assert data["fixtures"]["seeded-shop"]["how"] == "make seed-shop"
    assert testers.fixtures_list(CONFIG, Namespace(json=False)) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Test accounts (1):",
        "- staging-admin: an admin on staging; where: staging; login: qa-admin@example.test; secret kept in: the "
        "team vault, QA admin",
        "Fixtures (1):",
        "- seeded-shop: a shop with 40 orders; how: make seed-shop"]
    # Adding the same name again replaces it, and it is never both an account and a fixture.
    testers.fixtures_add(CONFIG, add("account", "staging-admin", "an admin on staging, reset nightly"))
    assert "updated account staging-admin" in capsys.readouterr().out
    with pytest.raises(cli.ColonyError, match="one of the accounts already"):
        testers.fixtures_add(CONFIG, add("fixture", "staging-admin", "x"))


def test_the_registry_never_holds_a_secret(root):
    with pytest.raises(cli.ColonyError, match=r"--note holds what looks like a key or a token, and the registry "
                                              r"never holds a secret: name where the secret is kept with --secret-at"):
        testers.fixtures_add(CONFIG, add("account", "qa", "a tester", note="password: hunter2hunter2"))
    with pytest.raises(cli.ColonyError, match="--login holds what looks like"):
        testers.fixtures_add(CONFIG, add("account", "qa", "a tester", login="eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeK"))
    with pytest.raises(cli.ColonyError, match="is not a name"):
        testers.fixtures_add(CONFIG, add("account", "qa admin", "a tester"))
    assert not (root / ".colony" / "fixtures.toml").exists()


def test_fixtures_remove_drops_one_and_names_what_the_registry_holds(root, capsys):
    testers.fixtures_add(CONFIG, add("account", "qa", "a tester"))
    with pytest.raises(cli.ColonyError, match="the registry has no other: it holds qa"):
        testers.fixtures_remove(CONFIG, Namespace(name="other"))
    assert testers.fixtures_remove(CONFIG, Namespace(name="qa")) == 0
    assert testers.read_registry() == {"accounts": {}, "fixtures": {}}
    testers.fixtures_list(CONFIG, Namespace(json=False))
    assert "No test account or fixture is recorded yet" in capsys.readouterr().out.splitlines()[-1]


def test_a_question_for_test_accounts_is_refused_while_the_registry_holds_some(root):
    testers.check_question("Which test account should the tester use?")  # an empty registry: ask away
    testers.fixtures_add(CONFIG, add("account", "staging-admin", "an admin on staging"))
    for question in ("Which test account should the tester use?", "Can you seed data for the shop?",
                     "May I make a new fixture?", "Do we have test users on staging?"):
        with pytest.raises(cli.ColonyError, match=r"the person prepared test accounts and fixtures already: "
                                                  r"staging-admin\. Read them with `colony fixtures`"):
            testers.check_question(question)
    testers.check_question("Ship the dark mode switch today?")  # any other question goes through


def test_needs_checks_the_registry_unless_new_fixture(monkeypatch):
    seen = []
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setattr(testers, "check_question", lambda question: seen.append(question) or (_ for _ in ()).throw(
        cli.ColonyError("prepared already")))
    args = Namespace(question="Which test account?", default="qa", needs_person=None, person="ana", new_fixture=False)
    with pytest.raises(cli.ColonyError, match="prepared already"):
        cycle.needs(CONFIG, args)
    assert seen == ["Which test account?"]
    # With --new-fixture the check is skipped, and needs goes on to post, which this test stops at the lead's name.
    monkeypatch.setattr(wait, "lead_name", lambda config, args: (_ for _ in ()).throw(cli.ColonyError("posting")))
    with pytest.raises(cli.ColonyError, match="posting"):
        cycle.needs(CONFIG, Namespace(**{**vars(args), "new_fixture": True}))
    assert seen == ["Which test account?"]
    parsed = cli.build_parser().parse_args(["needs", "Which test account?", "--default", "qa", "--new-fixture"])
    assert parsed.new_fixture is True


# Docs


def test_the_docs_name_the_registry_commands():
    commands = (ROOT / "docs" / "commands.md").read_text()
    for command in ("fixtures", "fixtures add", "fixtures remove"):
        assert f"`colony {command}" in commands, command
    assert "--new-fixture" in commands
