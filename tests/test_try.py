"""`colony try`: the project's latest work, started from [try] start in a worktree of its own, with no gate; a rerun
stops only the process the last run recorded, by its pid and start time, and starts the new code (card 4034)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from colony import checks, cli, portable, wait

CONFIG = """
[project]
name = "demo"
repo = "acme/demo"
base = "main"
integration = "dev"
worktrees = "{trees}"
checks = "true"
[accounts.first]
config_dir = "~/first"
person = "ana"
[roles]
lead = {{ model = "m", effort = "high" }}
builder = {{ model = "m", effort = "medium" }}
reviewer = {{ model = "m", effort = "high" }}
walker = {{ model = "m", effort = "medium" }}
fixer = {{ model = "m", effort = "medium" }}
[gate]
rubric = ["bugs"]
max_rounds = 3
walk = false
[budget]
provider_dollars = 0
"""
TRY = """[try]
start = "python3 app.py"
address = "http://localhost:4160"
"""
# The app writes which version it is to $TRY_MARK, then runs until it is stopped.
APP = """import os, pathlib, time
pathlib.Path(os.environ["TRY_MARK"]).write_text(pathlib.Path("version.txt").read_text().strip())
time.sleep(300)
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def push_version(clone: Path, version: str) -> str:
    """Commit version.txt as `version` on dev and push it; the commit."""
    (clone / "version.txt").write_text(version + "\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", f"version {version}")
    git(clone, "push", "-q", "origin", "HEAD:refs/heads/dev")
    return git(clone, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A clone on dev of a bare origin, with the app and a colony.toml, `with_try` adding the [try] section, run from
    the clone with a home folder of its own."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    for name in ("COLONY_SESSION", "COLONY_PERSON", "COLONY_LEAD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRY_MARK", str(tmp_path / "mark.txt"))
    origin, clone = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "dev", str(clone))
    git(clone, "remote", "add", "origin", str(origin))
    (clone / "app.py").write_text(APP)
    (clone / ".colony").mkdir()

    def with_try(section: str = TRY) -> Path:
        (clone / ".colony" / "colony.toml").write_text(
            CONFIG.format(trees=(tmp_path / "trees").as_posix()) + section)
        return clone

    monkeypatch.chdir(clone)
    with_try()
    push_version(clone, "one")
    yield with_try
    cli.main(["try", "--stop"])  # never leave an app running past its test


def mark(tmp_path: Path, version: str) -> None:
    """Wait for the app to say it runs `version`."""
    path, deadline = tmp_path / "mark.txt", time.monotonic() + 60
    while time.monotonic() < deadline:
        if path.is_file() and path.read_text().strip() == version:
            return
        time.sleep(0.2)
    raise AssertionError(f"the app never said {version}: {path.read_text() if path.is_file() else 'nothing'}")


def gone(pid: int) -> bool:
    """Whether pid has exited within 20 seconds. In a test, what `colony try` started is this process's child, so on
    POSIX an exited one stays a zombie, which os.kill still finds, until it is reaped here; a real `colony try` exits
    and leaves it to init."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and checks.alive(pid):
        if not portable.WINDOWS:
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:  # not this process's child, or reaped already
                pass
        time.sleep(0.2)
    return not checks.alive(pid)


def recorded() -> dict:
    return wait.read_json(wait.state_path("demo", "try"), {})


def test_try_with_no_try_section_says_what_to_fill(project, capsys):
    project("")
    assert cli.main(["try"]) == 2
    err = capsys.readouterr().err
    assert "[try] start" in err and "[try] address" in err and "fill it" in err
    assert recorded() == {}


def test_try_starts_the_integration_branch_in_its_own_worktree_and_records_the_pid(project, tmp_path, capsys):
    assert cli.main(["try"]) == 0
    mark(tmp_path, "one")
    state = recorded()
    pid = state["processes"][0]["pid"]
    assert checks.alive(pid) and state["processes"][0]["started"] == cli.started_at(pid)
    tree = tmp_path / "trees" / "demo-try"
    assert state["source"] == "branch dev" and Path(state["worktree"]) == tree
    assert git(tree, "rev-parse", "HEAD") == git(project(), "rev-parse", "HEAD")
    out = capsys.readouterr().out
    assert f"started branch dev at {state['commit'][:7]}" in out and "Open http://localhost:4160" in out


def test_a_rerun_stops_only_what_the_last_run_started_and_starts_the_new_code(project, tmp_path, capsys):
    assert cli.main(["try"]) == 0
    mark(tmp_path, "one")
    first = recorded()["processes"][0]["pid"]
    # A process the record names with another start time, as when its pid went to another process: left alone.
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    try:
        path = wait.state_path("demo", "try")
        state = recorded()
        state["processes"].append({"pid": bystander.pid, "started": "not when it started"})
        path.write_text(json.dumps(state))
        commit = push_version(project(), "two")
        assert cli.main(["try"]) == 0
        mark(tmp_path, "two")
        assert gone(first)
        assert checks.alive(bystander.pid)
        state = recorded()
        second = state["processes"][0]["pid"]
        assert second != first and checks.alive(second) and state["commit"] == commit
        assert len(state["processes"]) == 1
        assert f"stopped {first}, what the last run started" in capsys.readouterr().out
        assert cli.main(["try", "--stop"]) == 0
        assert gone(second) and recorded() == {}
    finally:
        bystander.kill()
        bystander.wait()


@pytest.mark.parametrize("what, ref", [
    ("", "refs/heads/dev"),
    ("feature/x", "refs/heads/feature/x"),
    ("42", "refs/pull/42/head"),
    ("#42", "refs/pull/42/head"),
    ("https://github.com/acme/demo/pull/42", "refs/pull/42/head"),
])
def test_try_fetches_the_integration_branch_a_branch_or_a_pull_request(what, ref):
    config = {"project": {"base": "main", "integration": "dev"}}
    assert cli.try_source(config, what)[0] == ref


@pytest.mark.parametrize("what", ["--upload-pack=evil", "a..b"])
def test_try_refuses_what_is_no_branch_name(what):
    with pytest.raises(cli.ColonyError, match="no branch name"):
        cli.try_source({"project": {"base": "main"}}, what)
