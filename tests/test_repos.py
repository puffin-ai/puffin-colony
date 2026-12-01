"""Tests for running colony from any folder: the remembered repos, the pick outside a checkout, the repo's own
launcher, and `colony repos`."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import stub_path
from colony import cli, profile, repos
from test_cli import CONFIG


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary HOME and a PATH with no real gh, claude or cmux, and a session name, so `colony whoami` runs."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", stub_path(tmp_path / "bin"))
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    return tmp_path


@pytest.fixture
def elsewhere(home, monkeypatch):
    """A folder outside any git checkout, where the test runs."""
    folder = home / "elsewhere"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder.resolve()


def make_repo(folder: Path, commit: bool = False) -> Path:
    """A git repo set up for Colony, with the demo config, optionally committed."""
    folder.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / ".colony").mkdir()
    (folder / ".colony" / "colony.toml").write_text(CONFIG)
    if commit:
        subprocess.run(["git", "-C", str(folder), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "setup"],
                       check=True)
    return folder.resolve()


def saved() -> dict:
    return json.loads(repos.path().read_text())


def test_the_repos_file_lives_in_the_personal_config_folder(home):
    assert repos.path() == profile.config_home() / "repos.json"


def test_a_command_in_a_repo_remembers_its_top_folder_and_the_time(home, monkeypatch, capsys):
    repo = make_repo(home / "demo")
    (repo / "src").mkdir()
    monkeypatch.chdir(repo / "src")
    assert cli.main(["whoami"]) == 0
    entry = saved()["repos"][str(repo)]
    assert datetime.now(timezone.utc) - datetime.fromisoformat(entry["last_used"]) < timedelta(minutes=1)


def test_a_worktree_counts_as_its_clones_main_checkout(home, monkeypatch):
    repo = make_repo(home / "demo", commit=True)
    tree = home / "tree"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(tree)], check=True)
    monkeypatch.chdir(tree)
    assert cli.main(["whoami"]) == 0
    assert list(saved()["repos"]) == [str(repo)]


def test_remembering_writes_at_most_once_a_minute(home):
    repo = make_repo(home / "demo")
    now = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
    repos.remember(repo, now)
    repos.remember(repo, now + timedelta(seconds=30))
    assert saved()["repos"][str(repo)]["last_used"] == "2026-11-30T10:00:00+00:00"
    repos.remember(repo, now + timedelta(minutes=2))
    assert saved()["repos"][str(repo)]["last_used"] == "2026-11-30T10:02:00+00:00"


def test_a_repos_file_it_cannot_write_never_breaks_the_command(home, monkeypatch):
    blocker = home / "not-a-folder"
    blocker.write_text("a file where the config folder should be")
    monkeypatch.setenv(profile.HOME_ENV, str(blocker))
    repo = make_repo(home / "demo")
    monkeypatch.chdir(repo)
    assert cli.main(["whoami"]) == 0


def test_outside_a_repo_the_only_remembered_one_runs_the_command(home, elsewhere, capsys):
    repo = make_repo(home / "demo")
    repos.remember(repo)
    assert cli.main(["whoami"]) == 0
    out, err = capsys.readouterr()
    assert f"colony: not in a repo, so running in {repo}" in err
    assert "session: builder-2" in out
    assert Path.cwd().resolve() == repo


def test_a_repo_that_lost_its_config_is_skipped(home, elsewhere, capsys):
    gone, kept = make_repo(home / "gone"), make_repo(home / "kept")
    repos.remember(gone)
    repos.remember(kept)
    (gone / ".colony" / "colony.toml").unlink()
    assert cli.main(["whoami"]) == 0
    assert f"running in {kept}" in capsys.readouterr().err


def test_several_repos_and_no_default_stop_and_list_them(home, elsewhere, capsys):
    first, second = make_repo(home / "first"), make_repo(home / "second")
    repos.remember(first)
    repos.remember(second)
    assert cli.main(["whoami"]) == 2
    err = capsys.readouterr().err
    assert "colony knows 2 repos" in err
    assert str(first) in err and str(second) in err
    assert "colony repos default <path>" in err and "$COLONY_REPO" in err
    assert Path.cwd().resolve() == elsewhere


def test_the_default_wins_and_colony_repo_wins_over_the_default(home, elsewhere, monkeypatch, capsys):
    first, second = make_repo(home / "first"), make_repo(home / "second")
    repos.remember(first)
    repos.remember(second)
    assert cli.main(["repos", "default", str(second)]) == 0
    assert cli.main(["whoami"]) == 0
    assert f"running in {second}" in capsys.readouterr().err
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv(repos.REPO_ENV, str(first))
    assert cli.main(["whoami"]) == 0
    assert f"running in {first}" in capsys.readouterr().err


def test_colony_repo_without_a_config_is_an_error(home, elsewhere, monkeypatch, capsys):
    monkeypatch.setenv(repos.REPO_ENV, str(elsewhere))
    assert cli.main(["whoami"]) == 2
    assert "$COLONY_REPO is" in capsys.readouterr().err


def test_with_no_remembered_repo_the_error_says_to_run_colony_once_inside_it(home, elsewhere, capsys):
    assert cli.main(["whoami"]) == 2
    err = capsys.readouterr().err
    assert "run colony inside a clone of your repo: this folder is not in a git checkout" in err
    assert "Run colony once inside the repo, and after that it works from any folder" in err


def test_the_repos_pinned_launcher_runs_with_the_same_arguments_and_its_exit_code(home, elsewhere, capsys):
    repo = make_repo(home / "demo")
    log = home / "launcher.log"
    launcher = repo / ".colony" / "bin" / "colony"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\npwd > "{log}"\nprintf "%s\\n" "$@" >> "{log}"\nexit 7\n')
    launcher.chmod(0o755)
    repos.remember(repo)
    assert cli.main(["whoami", "--json"]) == 7
    where, *args = log.read_text().splitlines()
    assert Path(where).resolve() == repo
    assert args == ["whoami", "--json"]
    assert "session:" not in capsys.readouterr().out  # the launcher ran it, not this process


def test_a_repo_folder_that_is_no_longer_a_checkout_never_runs_its_launcher(home, elsewhere, capsys):
    folder = home / "plain"
    (folder / ".colony" / "bin").mkdir(parents=True)
    (folder / ".colony" / "colony.toml").write_text(CONFIG)
    launcher = folder / ".colony" / "bin" / "colony"
    launcher.write_text("#!/bin/sh\nexit 7\n")
    launcher.chmod(0o755)
    repos.remember(folder)
    assert cli.main(["whoami"]) == 2
    assert "is not a git checkout any more" in capsys.readouterr().err


def test_commands_that_need_no_repo_stay_where_they_run(home, elsewhere, capsys):
    repos.remember(make_repo(home / "demo"))
    assert cli.main(["repos"]) == 0
    assert "not in a repo" not in capsys.readouterr().err
    assert Path.cwd().resolve() == elsewhere


def test_colony_repos_lists_them_and_marks_the_default_and_the_gone(home, elsewhere, capsys):
    first, second = make_repo(home / "first"), make_repo(home / "second")
    repos.remember(first)
    repos.remember(second)
    (second / ".colony" / "colony.toml").unlink()
    assert cli.main(["repos"]) == 0
    out = capsys.readouterr().out
    assert "No default. Set one with `colony repos default <path>`." in out
    assert "gone: no .colony/colony.toml" in out.split(str(second))[1].splitlines()[0]
    assert cli.main(["repos", "default", str(first)]) == 0
    capsys.readouterr()
    assert cli.main(["repos"]) == 0
    line = next(line for line in capsys.readouterr().out.splitlines() if str(first) in line)
    assert line.startswith(f"* {first}") and "default" in line


def test_colony_repos_with_none_says_how_one_is_remembered(home, elsewhere, capsys):
    assert cli.main(["repos"]) == 0
    assert "No repos yet. Run colony once inside a repo" in capsys.readouterr().out


def test_the_default_must_hold_a_config(home, elsewhere, capsys):
    assert cli.main(["repos", "default", str(elsewhere)]) == 2
    assert "has no .colony/colony.toml" in capsys.readouterr().err
    assert not repos.path().exists()


def test_forget_drops_a_repo_and_the_default_when_it_is_that_one(home, elsewhere, capsys):
    first, second = make_repo(home / "first"), make_repo(home / "second")
    repos.remember(first)
    repos.remember(second)
    assert cli.main(["repos", "default", str(first)]) == 0
    assert cli.main(["repos", "forget", str(first)]) == 0
    assert "which was the default" in capsys.readouterr().out
    data = saved()
    assert list(data["repos"]) == [str(second)] and "default" not in data
    assert cli.main(["repos", "forget", str(first)]) == 2
    assert "is not a remembered repo" in capsys.readouterr().err


def test_a_default_that_lost_its_config_says_how_to_fix_it(home, elsewhere, capsys):
    repo = make_repo(home / "demo")
    assert cli.main(["repos", "default", str(repo)]) == 0
    os.remove(repo / ".colony" / "colony.toml")
    assert cli.main(["whoami"]) == 2
    err = capsys.readouterr().err
    assert "the default repo" in err and "colony repos forget" in err
