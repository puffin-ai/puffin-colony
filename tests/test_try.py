"""`colony try`: it starts the integration branch's code from [try] start in a worktree of its own and records the
pid; run again, it stops only that pid and starts the new code; with no [try] section it says what to fill. It says
ready only once the address answers, and blocked, with why, when the start command ends or the address never answers."""
import socket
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


PORT = 0  # the port the fixture's servers answer on, chosen free by the fixture


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def server(version: str, marker: Path) -> str:
    """A program that writes `version` and its pid to `marker`, then answers web requests on PORT for 120 s."""
    return ("import http.server, os, pathlib, threading\n"
            f"pathlib.Path({marker.as_posix()!r}).write_text({version!r} + ' ' + str(os.getpid()))\n"
            f"web = http.server.HTTPServer(('127.0.0.1', {PORT}), http.server.SimpleHTTPRequestHandler)\n"
            "threading.Timer(120, os._exit, [0]).start()\n"
            "web.serve_forever()\n")


def commit_version(clone: Path, version: str, marker: Path, hand_off: bool = False, body: str = "") -> str:
    """Commit a run.py that runs server(), or with `hand_off` starts it and ends at once, or runs `body`, and push it
    to dev."""
    body = body or server(version, marker)
    if hand_off:
        body = f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', {body!r}])\n"
    (clone / "run.py").write_text(body)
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
    global PORT
    PORT = free_port()
    origin, clone, state = tmp_path / "origin.git", tmp_path / "clone", tmp_path / "state"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    git(clone, "remote", "add", "origin", str(origin))
    monkeypatch.chdir(clone)
    monkeypatch.setattr(wait, "state_folder", lambda name: state)
    python = Path(sys.executable).as_posix()
    config = {"project": {"name": "demo", "base": "main", "integration": "dev", "worktrees": str(tmp_path / "trees")},
              "try": {"start": f'"{python}" run.py', "address": f"http://127.0.0.1:{PORT}/"}}
    yield SimpleNamespace(clone=clone, state=state, config=config, marker=tmp_path / "marker")
    trying.stop_recorded(state / trying.RECORD)


def recorded(state: Path) -> list[int]:
    return [entry["pid"] for entry in wait.read_json(state / trying.RECORD, {}).get("pids", [])]


def test_try_starts_the_integration_branch_in_its_own_worktree_and_records_its_pid(project, capsys):
    sha = commit_version(project.clone, "v1", project.marker)

    assert trying.run(project.config, SimpleNamespace(what=None)) == 0

    assert wait_for(marker_says(project.marker, "v1"))  # the start command ran the dev code in the try worktree
    pids = recorded(project.state)
    assert len(pids) == 1 and checks.alive(pids[0])
    worktree = Path(project.config["project"]["worktrees"]) / "demo-try"
    assert git(worktree, "rev-parse", "HEAD") == sha
    out = capsys.readouterr().out
    assert f"ready: open http://127.0.0.1:{PORT}/ (dev at {sha[:9]}; answered " in out
    assert f"checked: the try worktree holds {sha[:9]}; http://127.0.0.1:{PORT}/ answers 200)" in out
    assert wait.read_json(project.state / trying.RECORD, {})["ready"]["ok"] is True


def test_try_is_blocked_when_its_start_command_ends_with_nothing_running(project, capsys):
    commit_version(project.clone, "v1", project.marker, body="print('migrate failed')\nraise SystemExit(3)\n")

    assert trying.run(project.config, SimpleNamespace(what=None)) == 1

    out = capsys.readouterr().out
    assert "Try blocked: dev at " in out and "the start command ended and nothing it started still runs" in out
    assert "Its last output: migrate failed" in out and "ready: open" not in out


def test_try_is_blocked_when_its_address_never_answers(project, capsys, monkeypatch):
    monkeypatch.setattr(trying, "READY_SECONDS", 1)
    commit_version(project.clone, "v1", project.marker, body="import time\ntime.sleep(120)\n")

    assert trying.run(project.config, SimpleNamespace(what=None)) == 1

    assert f"http://127.0.0.1:{PORT}/ does not answer" in capsys.readouterr().out
    assert wait.read_json(project.state / trying.RECORD, {})["ready"]["ok"] is False


def test_try_with_no_address_says_it_cannot_tell(project, capsys):
    del project.config["try"]["address"]
    commit_version(project.clone, "v1", project.marker)

    assert trying.run(project.config, SimpleNamespace(what=None)) == 0

    assert "started, not checked: no [try] address, so whether it answers can't be checked" in \
        capsys.readouterr().out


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


def test_try_leaves_a_pid_another_program_took_since(project):
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        assert trying.started_at(stranger.pid)
        # try recorded this pid for a process that started at another time, before a restart or a crash
        wait.write_json(project.state / trying.RECORD, {"pids": [{"pid": stranger.pid, "started": "1"}]})

        assert trying.stop_recorded(project.state / trying.RECORD) == ([], [])
        time.sleep(0.5)
        assert stranger.poll() is None
    finally:
        stranger.terminate()
        stranger.wait()


def test_try_again_stops_a_server_its_start_command_handed_off(project, capsys):
    commit_version(project.clone, "v1", project.marker, hand_off=True)
    trying.run(project.config, SimpleNamespace(what=None))
    assert wait_for(marker_says(project.marker, "v1"))
    launcher, served = recorded(project.state)[0], int(project.marker.read_text().split()[1])
    try:
        assert wait_for(lambda: not checks.alive(launcher) or sys.platform != "win32")
        commit_version(project.clone, "v2", project.marker)

        trying.run(project.config, SimpleNamespace(what=None))

        if sys.platform == "win32":  # Windows can't reach it once its launcher ended, and says so
            assert f"pid {launcher} from the last try had ended" in capsys.readouterr().out
        else:  # its group outlives its first process, and try stops the group
            assert wait_for(lambda: not checks.alive(served))
        assert wait_for(marker_says(project.marker, "v2"))
    finally:
        checks.stop_pid_group(served)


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
