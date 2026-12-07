"""`colony try`: it starts the integration branch's code from [try] start in a worktree of its own and records the
pid; run again, it stops only that pid and starts the new code; with no [try] section it says what to fill."""
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from colony import checks, cli, trying, wait


def git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *arguments], check=True, capture_output=True,
                          text=True).stdout.strip()


def commit_version(clone: Path, version: str, marker: Path) -> str:
    """Commit a run.py that writes `version` and its pid to `marker`, then keeps running, and push it to dev."""
    (clone / "run.py").write_text("import os, pathlib, time\n"
                                  f"pathlib.Path({marker.as_posix()!r}).write_text({version!r} + ' ' + str(os.getpid()))\n"
                                  "time.sleep(120)\n")
    git(clone, "add", "run.py")
    git(clone, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", version)
    git(clone, "push", "-q", "origin", "HEAD:dev")
    return git(clone, "rev-parse", "HEAD")


def wait_for(check, seconds: float = 30.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.1)
    return check()


def marker_says(marker: Path, version: str):
    return lambda: marker.exists() and marker.read_text().startswith(version + " ") and marker.read_text()


@pytest.fixture
def project(tmp_path, monkeypatch):
    origin, clone, state = tmp_path / "origin.git", tmp_path / "clone", tmp_path / "state"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    git(clone, "remote", "add", "origin", str(origin))
    monkeypatch.chdir(clone)
    monkeypatch.setattr(wait, "state_folder", lambda name: state)
    python = Path(sys.executable).as_posix()
    config = {"project": {"name": "demo", "base": "main", "integration": "dev", "worktrees": str(tmp_path / "trees")},
              "try": {"start": f'"{python}" run.py', "address": "http://localhost:3000"}}
    yield SimpleNamespace(clone=clone, state=state, config=config, marker=tmp_path / "marker")
    trying.stop_recorded(state / trying.RECORD)


def recorded(state: Path) -> list[int]:
    return wait.read_json(state / trying.RECORD, {}).get("pids", [])


def test_try_starts_the_integration_branch_in_its_own_worktree_and_records_its_pid(project, capsys):
    sha = commit_version(project.clone, "v1", project.marker)

    assert trying.run(project.config, SimpleNamespace(what=None)) == 0

    assert wait_for(marker_says(project.marker, "v1"))  # the start command ran the dev code in the try worktree
    pids = recorded(project.state)
    assert len(pids) == 1 and checks.alive(pids[0])
    worktree = Path(project.config["project"]["worktrees"]) / "demo-try"
    assert git(worktree, "rev-parse", "HEAD") == sha
    out = capsys.readouterr().out
    assert "open http://localhost:3000" in out and sha[:9] in out


def test_try_again_stops_only_its_own_pids_and_starts_the_new_code(project):
    commit_version(project.clone, "v1", project.marker)
    trying.run(project.config, SimpleNamespace(what=None))
    assert wait_for(marker_says(project.marker, "v1"))
    first = recorded(project.state)[0]
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        sha = commit_version(project.clone, "v2", project.marker)

        trying.run(project.config, SimpleNamespace(what="dev"))

        assert wait_for(lambda: not checks.alive(first))
        assert wait_for(marker_says(project.marker, "v2"))
        assert recorded(project.state) != [first] and checks.alive(recorded(project.state)[0])
        assert bystander.poll() is None  # another program, started outside try, still runs
        worktree = Path(project.config["project"]["worktrees"]) / "demo-try"
        assert git(worktree, "rev-parse", "HEAD") == sha
    finally:
        bystander.terminate()
        bystander.wait()


def test_try_leaves_a_pid_another_program_took_since(project, monkeypatch):
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        wait.write_json(project.state / trying.RECORD, {"pids": [stranger.pid]})
        monkeypatch.setattr(trying, "own_group", lambda pid: False)  # its pid was reused by a program try never started

        assert trying.stop_recorded(project.state / trying.RECORD) == []
        assert stranger.poll() is None
    finally:
        stranger.terminate()
        stranger.wait()


def test_try_with_no_section_says_what_to_fill(project):
    del project.config["try"]

    with pytest.raises(cli.ColonyError, match=r"(?s)needs a \[try\] section .*start = "):
        trying.run(project.config, SimpleNamespace(what=None))
    assert not (project.state / trying.RECORD).exists()


def test_try_names_a_pull_request_or_a_branch(project):
    assert trying.source(project.config, None) == ("dev", "dev")
    assert trying.source(project.config, "412") == ("pull/412/head", "pull request #412")
    assert trying.source(project.config, "#412") == ("pull/412/head", "pull request #412")
    assert trying.source(project.config, "feature/x") == ("feature/x", "feature/x")


def test_colony_try_is_a_command():
    args = cli.build_parser().parse_args(["try", "412"])
    assert args.what == "412" and args.run is trying.run
