"""Shared test setup: each test runs as if from a terminal, with the first-run skill install off, so no test writes
to the real Claude settings folder.

On Windows, one more fixture installs tests/winshim.py, which lets the suite's POSIX habits work unchanged; macOS
and Linux never define it."""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from colony import capacity, cli, portable, wait

REAL_FIRST_RUN = cli.first_run
REAL_READ_LOAD = capacity.read_load
REAL_CLAIM_FOLDER = wait.claim_folder
REAL_COLONY = Path.home() / ".colony"  # the real state folder, read before any test moves HOME
# The projects the tests' configs name. Their folders in the real ~/.colony are the ones a test that leaks writes,
# and no real session uses them; the rest, such as ~/.colony/gh, a live session on this computer may write meanwhile.
TEST_PROJECTS = ("demo", "x", "puffin-colony")


def colony_files() -> dict[str, int]:
    """Each file in the test projects' folders under the real ~/.colony, `<name>` or `<name>@<owner>-<repo>`, with
    the time it last changed."""
    found = {}
    tops = [entry for entry in (os.listdir(REAL_COLONY) if REAL_COLONY.is_dir() else [])
            if entry.partition("@")[0] in TEST_PROJECTS]
    for folder, _, names in (walked for top in tops for walked in os.walk(REAL_COLONY / top)):
        for name in names:
            try:
                found[os.path.join(folder, name)] = os.stat(os.path.join(folder, name)).st_mtime_ns
            except OSError:
                continue
    return found


OUTER_ENV = "PUFFIN_TESTS_OUTER_RUN"  # set by the outermost run, so a test's own pytest run leaves the check to it


def pytest_sessionstart(session):
    if not os.environ.get(OUTER_ENV):
        os.environ[OUTER_ENV] = "1"
        session.config.colony_before = colony_files()


def pytest_sessionfinish(session, exitstatus):
    """The suite fails when a test wrote a file under the real ~/.colony (colony_files), which belongs to the person's
    own sessions: in a live run the batch tests filled the real gate record. Each test keeps its state in its own
    folder."""
    before = getattr(session.config, "colony_before", None)
    if before is None:
        return
    written = sorted(path for path, changed in colony_files().items() if before.get(path) != changed)
    if written:
        print(f"\nThe tests wrote {len(written)} file(s) under the real {REAL_COLONY}, which no test may touch:",
              *(f"  {path}" for path in written[:20]), sep="\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def system_path() -> list[str]:
    """The folders of the system's own tools, with no real gh, claude or cmux: /usr/bin and /bin on POSIX. On Windows,
    git's folder, the folder of Git's coreutils that a stub script calls, and Windows' own."""
    if not portable.WINDOWS:
        return ["/usr/bin", "/bin"]
    folders = [str(Path(git).parent) for git in [shutil.which("git")] if git]
    bash = portable.git_bash()
    if bash:
        folders.append(str(Path(bash).parent.parent / "usr" / "bin"))
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return [*folders, str(Path(root) / "System32"), root]


SYSTEM_PATH = system_path()


def stub_path(*folders) -> str:
    """A PATH with the stub folders first, then the system's own tools: `<folders>:/usr/bin:/bin` on POSIX."""
    return os.pathsep.join([*map(str, folders), *SYSTEM_PATH])


COLONY_ORIGIN = "https://github.com/puffin-ai/puffin-colony.git"


def colony_checkout(folder: Path, branch: str = "main", main_py: str = "", origin: str = COLONY_ORIGIN) -> Path:
    """A stand-in for a Puffin Colony checkout on `branch` whose origin is `origin`, for `[colony] source`: its
    pyproject, its package, and an optional colony/__main__.py, committed."""
    import subprocess

    (folder / "colony").mkdir(parents=True)
    (folder / "pyproject.toml").write_text('[project]\nname = "puffin-colony"\n')
    (folder / "colony" / "__init__.py").write_text("")
    if main_py:
        (folder / "colony" / "__main__.py").write_text(main_py)
    git = ["git", "-C", str(folder)]
    subprocess.run([*git, "init", "-q", "-b", branch], check=True)
    subprocess.run([*git, "remote", "add", "origin", origin], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "colony"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)  # as a fresh clone has it
    return folder.resolve()


HOLDS_REFUSAL = "error: GH013: Repository rule violations found for refs/colony/holds."


def refuse_holds(origin: Path) -> None:
    """Make the bare repository `origin` refuse every push to refs/colony/*, as a code host's rule does: its
    pre-receive hook prints HOLDS_REFUSAL, which reaches the pusher as a `remote:` line, and declines."""
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nwhile read old new ref; do\n  case \"$ref\" in refs/colony/*)\n"
                    f"    echo '{HOLDS_REFUSAL}' >&2; exit 1;;\n  esac\ndone\n", newline="\n")
    hook.chmod(0o755)


def record_pin(cache_home: Path, commit: str | Path, pin: str = "9.9.9") -> None:
    """The record uv writes when the launcher installs Colony `pin` from GitHub, under the cache folder
    $XDG_CACHE_HOME: its direct_url.json, naming `commit`, or a checkout's HEAD when given a folder."""
    import json
    import subprocess

    if isinstance(commit, Path):
        commit = subprocess.run(["git", "-C", str(commit), "rev-parse", "HEAD"], check=True, capture_output=True,
                                text=True).stdout.strip()
    info = cache_home / "puffin-colony" / f"v{pin}" / "Lib" / "site-packages" / f"puffin_colony-{pin}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "direct_url.json").write_text(json.dumps({
        "url": "https://github.com/puffin-ai/puffin-colony",
        "vcs_info": {"vcs": "git", "commit_id": commit, "requested_revision": f"v{pin}"}}))


def set_source(repo: Path, source: Path | str) -> None:
    """This computer's `[colony] source` in the repo's .colony/colony.local.toml."""
    local = repo / ".colony" / "colony.local.toml"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(f'[colony]\nsource = "{Path(source).as_posix() if isinstance(source, Path) else source}"\n')


@pytest.fixture(autouse=True)
def idle_load(monkeypatch):
    """The machine running the suite may be busy, and a busy computer opens no helper and runs one test at a time, so
    every test reads an idle load and the same roomy memory, which a test's own runs would otherwise move between two
    readings. A test of the reader itself puts back REAL_READ_LOAD."""
    monkeypatch.setattr(capacity, "read_load", lambda count: 0.0)
    monkeypatch.setattr(capacity, "read_memory", lambda: (64.0, 48.0))


SIZED_CARD = "Folders: src/\npredicted: S, 20 min"


@pytest.fixture
def sized_card(monkeypatch):
    """A lead's start line reads its card first, and refuses one with no size (cards.refuse_unsized): every card
    `gh issue view` reads is SIZED_CARD, and each other gh call goes on as before."""
    from colony import wait

    real = wait.gh

    def gh(*args, **kwargs):
        return json.dumps({"body": SIZED_CARD}) if args[:2] == ("issue", "view") else real(*args, **kwargs)
    monkeypatch.setattr(wait, "gh", gh)


@pytest.fixture(autouse=True)
def no_first_run(monkeypatch):
    monkeypatch.setattr(cli, "first_run", lambda: None)


@pytest.fixture(autouse=True)
def plain_state_folder(monkeypatch):
    """Each test's state folder is its project's plain name, and loading a config claims none, so no test writes an
    owner file into the real ~/.colony. A test of the claim itself puts back REAL_CLAIM_FOLDER."""
    monkeypatch.setattr(wait, "FOLDERS", {})
    monkeypatch.setattr(wait, "claim_folder", lambda project, repo: project)


@pytest.fixture(autouse=True)
def no_cmux_app(monkeypatch, tmp_path):
    """The machine running the suite may have the cmux app, and may run it inside a cmux workspace, so cmux is found,
    and a workspace named, only where a test puts them: no test renames the workspace the suite runs in."""
    monkeypatch.setattr(cli, "CMUX_APP", tmp_path / "no-cmux-app" / "cmux")
    monkeypatch.delenv(cli.CMUX_WORKSPACE_ENV, raising=False)


@pytest.fixture(autouse=True)
def outside_claude_code(monkeypatch):
    """The suite may run inside a Claude Code session, whose $CLAUDECODE would make plain `colony` take the
    in-session path, whose $CLAUDE_CODE_SESSION_ID would save and load a session's identity, and whose $CLAUDE_PID
    would tie each heartbeat to that session's process. A test that wants that path sets them."""
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_PID", raising=False)


@pytest.fixture(autouse=True)
def outside_a_colony_session(monkeypatch):
    """The suite may run from a lead's or a builder's terminal, whose $COLONY_SESSION, $COLONY_LEAD and the rest would
    make a command act as that agent. A test that wants one sets it. On Windows the shim's own mark of the suite's
    real home stays, so a child that follows a test's HOME, such as a race test's worker, keeps out of the real home."""
    keep = {__import__("winshim").SESSION_HOME_ENV} if portable.WINDOWS else set()
    for name in [name for name in os.environ if name.startswith("COLONY_") and name not in keep]:
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def runs_its_own_code(outside_a_colony_session, monkeypatch):
    """The suite runs an editable install, which would hand a command in a repo with a launcher to the pinned release,
    and the update notice would ask GitHub. A test of either turns it back on."""
    from colony import repos
    monkeypatch.setenv(repos.NO_HANDOFF_ENV, "1")
    monkeypatch.setattr(repos, "NOTICE", False)


@pytest.fixture(autouse=True)
def one_session_one_read(monkeypatch):
    """Each wait reads GitHub itself, as one session alone does, so a test's queued answers go to its own polls; a test
    of the computer's shared read turns it on."""
    from colony import wait
    monkeypatch.setattr(wait, "SHARED_POLL", False, raising=False)


@pytest.fixture(autouse=True)
def own_github_calls(outside_a_colony_session, monkeypatch, tmp_path):
    """Each gh call runs at once, as its own, so a test's stub answers every call it makes and no test writes the
    real ~/.colony/gh; a test of the computer's GitHub budget, read cache or rate-limit wait turns GH_SHARED on."""
    from colony import wait
    monkeypatch.setattr(wait, "GH_SHARED", False)
    monkeypatch.setenv(wait.GH_SHARED_ENV, "0")  # and so does each colony a test runs
    monkeypatch.setattr(wait, "GITHUB", dict(wait.GITHUB_DEFAULTS))
    monkeypatch.setenv(wait.GH_HOME_ENV, str(tmp_path / "colony-gh"))  # and the guard hook's reading of it


@pytest.fixture(autouse=True)
def with_the_retry_watchdog(monkeypatch):
    """Every Colony session runs with CLAUDE_CODE_RETRY_WATCHDOG=1, so the prompt hook's once-a-day note stays out of
    a test that doesn't ask for it, wherever the suite runs."""
    monkeypatch.setenv("CLAUDE_CODE_RETRY_WATCHDOG", "1")


@pytest.fixture(autouse=True)
def own_check_ledger(monkeypatch, tmp_path):
    """Each test keeps its check runs and its ledger of results in its own folder, so a pass one test records is
    never reused by another, and no test writes to the real ~/.colony."""
    from colony import checks
    monkeypatch.setattr(checks, "HOME", tmp_path / "colony-home")


@pytest.fixture(autouse=True)
def own_later_list(monkeypatch, tmp_path):
    """Each test keeps the later list of screens waiting for the person in its own folder, so no test reads another's
    entries or writes the real ~/.colony/<project>/later.json, which a test whose fixtures keep the real home would."""
    from colony import batch
    monkeypatch.setattr(batch, "later_path", lambda config: tmp_path / "colony-later" / f"{batch.LATER}.json")


@pytest.fixture(autouse=True)
def own_gate_record(monkeypatch, tmp_path):
    """Each test keeps the gate record, the head commits its batches gated, in its own folder, so no test writes the
    real ~/.colony/<project>/gates.json, which the ready guard reads."""
    from colony import batch
    monkeypatch.setattr(batch, "gates_path", lambda project: tmp_path / "colony-gates" / f"{batch.GATES}.json")


@pytest.fixture(autouse=True)
def own_tidy_log(monkeypatch, tmp_path):
    """Each test keeps the log of the tidy a batch ends with in its own folder, never the real
    ~/.colony/<project>/tidy-<batch>.log."""
    from colony import batch
    monkeypatch.setattr(batch, "tidy_log", lambda b: tmp_path / "colony-tidy" / f"tidy-{b.name}.log")


@pytest.fixture(autouse=True)
def own_locks(monkeypatch, tmp_path):
    """Each test keeps the computer's named locks, which every check run takes a slot of, in its own folder, so no
    test waits on another's slot or writes to the real ~/.colony/locks."""
    from colony import capacity
    monkeypatch.setattr(capacity, "locks_dir", lambda: tmp_path / "colony-locks")


@pytest.fixture(autouse=True)
def own_improve_history(monkeypatch, tmp_path):
    """Each test keeps the self-improving agent's history in its own file, so no test writes to the clone's real
    .colony/improve. It returns the real history_path, for the test of it."""
    from colony import improve
    real = improve.history_path
    monkeypatch.setattr(improve, "history_path", lambda: tmp_path / "improve" / "history.jsonl")
    return real


@pytest.fixture(autouse=True)
def away_from_the_real_clone(monkeypatch, tmp_path):
    """Each test runs from its own folder, never the clone the suite started in, whose worktrees may be this computer's
    real helpers' with their uncommitted work: `colony stop builder-1` would find them through the clone's main
    checkout and keep a test's stand-in builder-1. A test that wants a clone makes one and changes into it."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def no_usage_refresh(monkeypatch, outside_a_colony_session):  # after the clearing, which would drop it
    """No test runs the real `claude -p /usage`. A test of refresh_usage clears this and puts a stub on PATH."""
    monkeypatch.setenv(cli.NO_REFRESH_ENV, "1")


@pytest.fixture(autouse=True)
def no_real_profile(monkeypatch, tmp_path, outside_a_colony_session):  # after the clearing, which would drop it
    """No test reads or writes the real personal profile: its folder, $COLONY_CONFIG_HOME, is a fresh one per test."""
    monkeypatch.setenv("COLONY_CONFIG_HOME", str(tmp_path / "colony-config"))


if portable.WINDOWS:
    if not sys.flags.utf8_mode:
        pytest.exit("On Windows, run the suite in Python's UTF-8 mode, the mode Colony relaunches itself in there: "
                    "uv run --with pytest python -X utf8 -m pytest tests", returncode=4)
    import winshim

    winshim.prepare_session()

    @pytest.fixture(autouse=True)
    def windows_runs_posix_stubs(monkeypatch):
        winshim.install(monkeypatch.setattr)
