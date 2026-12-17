"""Tests for running colony from any folder: the remembered repos, the pick outside a checkout, the repo's own
launcher, and `colony repos`."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import conftest
from conftest import stub_path
from colony import cli, profile, repos
from test_cli import CONFIG

# A launcher stub's folder as Python reads it: Git's bash on Windows prints C:/... with -W, and /tmp/... without it
PWD = "pwd -W" if os.name == "nt" else "pwd"

@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary HOME and cache folder, a PATH with no real gh, claude or cmux, and a session name, so `colony
    whoami` runs."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", stub_path(tmp_path / "bin"))
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setattr(repos, "TEMP_FOLDERS", ())  # these tests' repos live in the temp folder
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


def test_a_repo_in_the_temp_folder_is_never_remembered(home, monkeypatch):
    repo = make_repo(home / "demo")
    monkeypatch.setattr(repos, "TEMP_FOLDERS", (str(home),))
    repos.remember(repo)
    assert not repos.path().exists()


def test_reading_the_list_drops_repos_whose_folder_is_gone(home):
    kept = make_repo(home / "kept")
    repos.remember(kept)
    data = saved()
    data["repos"][str(home / "deleted")] = {"last_used": "2026-12-01T10:00:00+00:00"}
    repos.path().write_text(json.dumps(data))
    assert list(repos.read()["repos"]) == [str(kept)]
    repos.remember(make_repo(home / "other"))
    assert sorted(saved()["repos"]) == sorted([str(kept), str(home / "other")])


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
    launcher.write_text(f'#!/bin/sh\n{PWD} > "{log}"\nprintf "%s\\n" "$@" >> "{log}"\nexit 7\n')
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


# Following the repo's pin


def add_launcher(repo: Path, pin: str, log: Path) -> None:
    """A stand-in for the repo's launcher, pinned to `pin`, that logs its folder and arguments and exits 7."""
    launcher = repo / ".colony" / "bin" / "colony"
    launcher.parent.mkdir(exist_ok=True)
    launcher.write_text(f'#!/bin/sh\npin={pin}\n{PWD} > "{log}"\nprintf "%s\\n" "$@" >> "{log}"\nexit 7\n')
    launcher.chmod(0o755)


@pytest.fixture
def follows(home, monkeypatch):
    """Hand-off on, as outside the suite, with this colony installed through uv tool."""
    monkeypatch.delenv(repos.NO_HANDOFF_ENV)
    monkeypatch.setattr(repos, "installed", lambda: ("uv", "uv tool upgrade puffin-colony"))


def test_inside_a_checkout_another_pin_hands_off_before_parsing(home, follows, monkeypatch):
    repo = make_repo(home / "demo")
    log = home / "launcher.log"
    add_launcher(repo, "9.9.9", log)
    (repo / "src").mkdir()
    monkeypatch.chdir(repo / "src")
    assert cli.main(["a-command-only-9.9.9-knows", "--flag"]) == 7  # this version's parser never saw it
    where, *args = log.read_text().splitlines()
    assert Path(where).resolve() == repo / "src"
    assert args == ["a-command-only-9.9.9-knows", "--flag"]


@pytest.mark.parametrize("kind, pin, colony_clone, off, hands_off", [
    ("uv", "9.9.9", False, "", True),
    ("uv", repos.__version__, False, "", False),  # a matching version runs here
    ("launcher", "9.9.9", False, "", False),  # the launcher's own install never hands off
    ("editable", repos.__version__, False, "", True),  # a clone's code is no release, so it matches no pin
    ("editable", "9.9.9", True, "", False),  # Colony's own development runs the clone
    ("uv", "9.9.9", False, "1", False),  # $COLONY_NO_HANDOFF=1 turns it off
])
def test_who_hands_off_inside_a_checkout(home, monkeypatch, kind, pin, colony_clone, off, hands_off):
    repo = make_repo(home / "demo")
    add_launcher(repo, pin, home / "launcher.log")
    if colony_clone:
        (repo / "colony").mkdir()
        (repo / "colony" / "__init__.py").write_text("")
        (repo / "pyproject.toml").write_text('[project]\nname = "puffin-colony"\n')
    monkeypatch.chdir(repo)
    monkeypatch.setenv(repos.NO_HANDOFF_ENV, off)
    monkeypatch.setattr(repos, "installed", lambda: (kind, ""))
    assert repos.hand_off(["whoami"]) == (7 if hands_off else None)


LOGGING_MAIN = 'import pathlib, sys\npathlib.Path(r"{log}").write_text("\\n".join(sys.argv[1:]))\nsys.exit(5)\n'


def test_the_source_setting_runs_the_checkouts_code_in_place_of_the_pin(home, follows, monkeypatch, capsys):
    repo = make_repo(home / "demo")
    add_launcher(repo, "9.9.9", home / "launcher.log")
    log = home / "source.log"
    checkout = conftest.colony_checkout(home / "puffin-colony", main_py=LOGGING_MAIN.format(log=log))
    conftest.record_pin(home / "cache", checkout)
    conftest.set_source(repo, checkout)
    monkeypatch.chdir(repo)
    assert cli.main(["a-command-only-main-knows", "--flag"]) == 5
    assert log.read_text().splitlines() == ["a-command-only-main-knows", "--flag"]
    assert not (home / "launcher.log").exists()  # the pin never ran
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("where, why", [
    ("missing", "is no Puffin Colony checkout"),
    ("off main", "is on feature, not main"),
    ("another origin", "is no clone of https://github.com/puffin-ai/puffin-colony"),  # card #3668
    ("fake clone", "is not built on the pinned release's commit"),  # card #3678: origin set by hand
    ("local commit", "is not at origin/main"),  # card #3678: an agent's commit on the real checkout's main
])
def test_a_source_that_is_missing_or_off_main_falls_back_to_the_pin_in_one_line(home, follows, monkeypatch, capsys,
                                                                                where, why):
    repo = make_repo(home / "demo")
    add_launcher(repo, "9.9.9", home / "launcher.log")
    checkout = home / "puffin-colony"
    if where == "off main":
        conftest.colony_checkout(checkout, branch="feature", main_py="raise SystemExit(5)\n")
    elif where == "another origin":
        conftest.colony_checkout(checkout, main_py="raise SystemExit(5)\n", origin="https://example.com/x/colony.git")
    elif where in ("fake clone", "local commit"):
        conftest.colony_checkout(checkout, main_py="raise SystemExit(5)\n")
        conftest.record_pin(home / "cache", "b" * 40 if where == "fake clone" else checkout)
        if where == "local commit":
            subprocess.run(["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                            "--allow-empty", "-m", "an agent's own code"], check=True)
    conftest.set_source(repo, checkout)
    monkeypatch.chdir(repo)
    assert repos.hand_off(["whoami"]) == 7  # the pinned launcher ran it, and says why itself
    monkeypatch.setattr(repos, "installed", lambda: ("uv", ""))
    monkeypatch.setattr(repos, "__version__", "9.9.9")
    assert repos.hand_off(["whoami"]) is None  # a matching pin runs here, and this process says why
    err = capsys.readouterr().err
    assert err == f"colony: [colony] source {checkout.as_posix()} {why}, so this runs the pinned v9.9.9\n"


def test_colony_config_names_the_code_in_force(home, monkeypatch, capsys):
    repo = make_repo(home / "demo", commit=True)
    add_launcher(repo, "9.9.9", home / "launcher.log")
    monkeypatch.chdir(repo)
    assert cli.main(["config"]) == 0
    assert "Code: the pinned v9.9.9.\n" in capsys.readouterr().out
    checkout = conftest.colony_checkout(home / "puffin-colony")
    conftest.record_pin(home / "cache", checkout)
    conftest.set_source(repo, checkout)
    assert cli.main(["config"]) == 0
    out = capsys.readouterr().out
    assert f"Code: {checkout.as_posix()} on main at " in out
    assert "from [colony] source in .colony/colony.local.toml; other computers run the pinned v9.9.9." in out


def test_a_worktrees_own_local_file_never_names_the_source(home):
    """Card #3668: an agent works in a worktree, so only the main checkout's colony.local.toml names the code that runs,
    from that checkout and from every worktree of it."""
    repo = make_repo(home / "demo")
    add_launcher(repo, "9.9.9", home / "launcher.log")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "setup"],
                   check=True)
    worktree = home / "agent"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "agent", str(worktree)], check=True)
    checkout = conftest.colony_checkout(home / "puffin-colony")
    conftest.record_pin(home / "cache", checkout)
    conftest.set_source(worktree, checkout)
    assert repos.source_setting(worktree) == "" and repos.source(worktree) == (None, "")
    conftest.set_source(repo, checkout)
    assert repos.source(worktree) == (checkout, "") and repos.source(repo) == (checkout, "")


def test_a_repo_without_a_launcher_runs_here(home, follows, monkeypatch, capsys):
    monkeypatch.chdir(make_repo(home / "demo"))
    assert cli.main(["whoami"]) == 0
    assert "session: builder-2" in capsys.readouterr().out


def test_how_colony_was_installed_names_its_update_command(home, monkeypatch):
    source = Path(repos.__file__).resolve().parent.parent
    assert repos.installed() == ("editable", f"git -C {source} pull")  # the suite runs the clone
    monkeypatch.setattr(repos, "__file__", str(home / "site-packages" / "colony" / "repos.py"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / "cache"))
    cases = {home / "cache" / "puffin-colony" / "v0.7.1": ("launcher", ""),
             home / ".local" / "share" / "uv" / "tools" / "puffin-colony": ("uv", "uv tool upgrade puffin-colony"),
             home / ".local" / "pipx" / "venvs" / "puffin-colony": ("pipx", "pipx upgrade puffin-colony"),
             home / "somewhere" / "venv": ("", "")}
    for prefix, expected in cases.items():
        monkeypatch.setattr(repos.sys, "prefix", str(prefix))
        assert repos.installed() == expected
    wrapper = home / "lib" / "node_modules" / "puffin-colony" / "bin" / "colony.js"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("")
    wrapper.chmod(0o755)
    if os.name != "nt":  # npm links bin/colony to its wrapper on macOS and Linux
        (home / "bin").mkdir(exist_ok=True)
        (home / "bin" / "colony").symlink_to(wrapper)
        assert repos.installed() == ("npm", "npm install -g puffin-colony@latest")
    # On Windows npm writes colony.cmd beside node_modules, where Windows finds it by its extension.
    shim = home / "lib" / "colony.cmd"
    shim.write_text('@"%~dp0\\node_modules\\puffin-colony\\bin\\colony.js" %*\r\n')
    monkeypatch.setattr(repos.shutil, "which", lambda name: str(shim) if name == "colony" else None)
    assert repos.installed() == ("npm", "npm install -g puffin-colony@latest")
    monkeypatch.setattr(repos.shutil, "which", lambda name: str(home / "elsewhere" / "colony.cmd"))
    assert repos.installed() == ("", "")


@pytest.fixture
def notice(home, monkeypatch):
    """The update notice on, for this colony installed through uv tool, outside any helper session."""
    monkeypatch.setattr(repos, "NOTICE", True)
    monkeypatch.delenv(cli.SESSION_ENV)
    monkeypatch.setattr(repos, "installed", lambda: ("uv", "uv tool upgrade puffin-colony"))


def test_an_old_install_says_so_once_a_day_with_its_update_command(home, elsewhere, notice):
    now = 1_000_000.0
    line = repos.update_notice(now, latest=lambda: "v9.9.9")
    assert line == (f"colony: your Puffin Colony v{repos.__version__} is older than v9.9.9, the newest release: "
                    "update it with `uv tool upgrade puffin-colony`")
    assert repos.update_notice(now + 3600, latest=lambda: "v9.9.9") == ""
    assert repos.update_notice(now + repos.NOTICE_EVERY, latest=lambda: "v9.9.9") == line


def test_a_repo_pin_newer_than_the_newest_tag_is_named(home, notice, monkeypatch):
    repo = make_repo(home / "demo")
    add_launcher(repo, "9.9.10", home / "launcher.log")
    monkeypatch.chdir(repo)
    assert "is older than v9.9.10, this repo's pin" in repos.update_notice(latest=lambda: "v9.9.9")


def test_an_up_to_date_install_says_nothing(home, elsewhere, notice):
    assert repos.update_notice(latest=lambda: f"v{repos.__version__}") == ""


def test_no_hook_command_waits_on_the_update_notice(home, monkeypatch):
    """The update notice can ask GitHub for up to 5 seconds once a day, and cli.main asked it before every command,
    the hooks too, which keep a time budget. A hook command now never asks it; every other command still does."""
    asked = []
    monkeypatch.setattr(repos, "update_notice", lambda: asked.append(True) or "")
    monkeypatch.setattr(repos, "hand_off", lambda words: 0)  # stop right after the notice
    for words in (["session-hook", "start"], ["hooks", "prompted"], ["hooks", "unread"]):
        assert cli.main(words) == 0
    assert asked == []
    assert cli.main(["status"]) == 0 and asked == [True]


def test_the_update_notice_is_silent_offline_in_a_helper_and_for_the_launcher(home, elsewhere, notice, monkeypatch):
    assert repos.update_notice(latest=lambda: None) == ""  # offline: git can't reach GitHub
    monkeypatch.setattr(repos, "NOTICE_EVERY", 0)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    assert repos.update_notice(latest=lambda: "v9.9.9") == ""
    monkeypatch.setenv(cli.SESSION_ENV, "ana-main-lead")
    assert repos.update_notice(latest=lambda: "v9.9.9") != ""
    monkeypatch.setattr(repos, "installed", lambda: ("launcher", ""))
    assert repos.update_notice(latest=lambda: "v9.9.9") == ""


def test_the_cli_prints_the_notice_on_stderr(home, notice, monkeypatch, capsys):
    from colony import guards
    monkeypatch.setattr(guards, "latest_release", lambda: "v9.9.9")
    monkeypatch.chdir(make_repo(home / "demo"))
    assert cli.main(["repos"]) == 0
    err = capsys.readouterr().err
    assert err.count("is older than v9.9.9") == 1 and "uv tool upgrade puffin-colony" in err
