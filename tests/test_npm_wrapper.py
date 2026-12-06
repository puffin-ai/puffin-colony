"""Tests for the npm wrapper, npm/bin/colony.js: it passes the arguments on, tries uvx first and python3 second, and
says how to install uv when neither works. Each stand-in records its arguments, and PATH holds the stand-ins alone.

On macOS and Linux a stand-in is an sh script. On Windows node starts only a real program it finds on PATH, never a
.cmd or a .bat, so there a stand-in is a copy of Python's own venv launcher named uvx.exe or python3.exe: it starts
Python, whose site packages hold a .pth file that records the call and exits as the stand-in should, before Python
runs anything else. A .pth and not a sitecustomize, which the suite's own on PYTHONPATH (winsite) would hide. The
wrapper puts every argument it passes on after `puffin-colony` or `-m colony`, so Python never parses one itself, and
the tests pass ones it would, such as --version and -c."""
import json
import os
import shutil
import subprocess
import venv
from pathlib import Path

import pytest

WRAPPER = Path(__file__).resolve().parent.parent / "npm" / "bin" / "colony.js"
NODE = shutil.which("node")
WINDOWS = os.name == "nt"
STUB = """#!/bin/sh
printf '%s|' {name} "$@" >> "{log}"
printf '\\n' >> "{log}"
case "$1" in {cases}esac
exit {code}
"""
# The Windows stand-ins' module, which a .pth line imports. The launcher's folder's parent holds pyvenv.cfg, so it is
# sys.prefix, and its stubs.json gives each stand-in's exit code, overall and by its first argument.
STAND_IN = """import json, os, sys
name = os.path.splitext(os.path.basename(sys.executable))[0]
with open(os.path.join(sys.prefix, "calls.log"), "a") as log:
    log.write("|".join([name, *sys.orig_argv[1:]]) + "|\\n")
with open(os.path.join(sys.prefix, "stubs.json")) as f:
    stub = json.load(f)[name]
os._exit(stub["by_first"].get((sys.orig_argv[1:] or [""])[0], stub["code"]))
"""

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def stub(bin_dir: Path, name: str, code: int = 0, by_first: dict[str, int] | None = None) -> None:
    """A stand-in `name` on PATH that records its arguments and exits with `code`, or with by_first's code for its
    first argument."""
    by_first = by_first or {}
    root = bin_dir.parent
    if not WINDOWS:
        cases = "".join(f"{first}) exit {exit_code};; " for first, exit_code in by_first.items())
        path = bin_dir / name
        path.write_text(STUB.format(name=name, log=root / "calls.log", cases=cases, code=code))
        path.chmod(0o755)
        return
    launcher = root / "py" / "Scripts" / "python.exe"
    if not launcher.exists():
        venv.EnvBuilder(with_pip=False).create(root / "py")
        shutil.copy(root / "py" / "pyvenv.cfg", root / "pyvenv.cfg")
        (root / "Lib" / "site-packages").mkdir(parents=True)
        (root / "Lib" / "site-packages" / "colony_stand_in.py").write_text(STAND_IN)
        (root / "Lib" / "site-packages" / "colony_stand_in.pth").write_text("import colony_stand_in\n")
    shutil.copy(launcher, bin_dir / f"{name}.exe")
    stubs = root / "stubs.json"
    table = json.loads(stubs.read_text()) if stubs.exists() else {}
    stubs.write_text(json.dumps({**table, name: {"code": code, "by_first": by_first}}))


def calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    return [line.split("|")[:-1] for line in log.read_text().splitlines()] if log.exists() else []


def wrapper(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, str(WRAPPER), *args], capture_output=True, text=True,
                          env={"PATH": str(tmp_path / "bin"), "HOME": str(tmp_path)})


@pytest.fixture
def bin_dir(tmp_path):
    (tmp_path / "bin").mkdir()
    return tmp_path / "bin"


def test_uvx_runs_first_with_every_argument_as_given(tmp_path, bin_dir):
    stub(bin_dir, "uvx", 3)
    stub(bin_dir, "python3")
    run = wrapper(tmp_path, "open", "builder-2", "a task with  spaces", "--version", "-c", "--dry-run")
    assert run.returncode == 3  # uvx's exit code is the wrapper's
    assert calls(tmp_path) == [["uvx", "puffin-colony", "open", "builder-2", "a task with  spaces", "--version", "-c",
                                "--dry-run"]]


def test_python3_runs_when_uvx_is_missing_and_colony_is_installed(tmp_path, bin_dir):
    stub(bin_dir, "python3")
    run = wrapper(tmp_path, "hi", "--person", "ana", "--version", "-S")
    assert run.returncode == 0, run.stderr
    assert calls(tmp_path) == [["python3", "-c", "import colony.cli"],
                               ["python3", "-m", "colony", "hi", "--person", "ana", "--version", "-S"]]


def test_neither_way_prints_one_line_on_installing_uv(tmp_path, bin_dir):
    stub(bin_dir, "python3", by_first={"-c": 1})  # python3 without the colony package
    run = wrapper(tmp_path, "hi")
    assert run.returncode == 127
    assert run.stdout == ""
    assert run.stderr.count("\n") == 1 and "install it with `curl -LsSf https://astral.sh/uv/install.sh | sh`" in run.stderr
    assert calls(tmp_path) == [["python3", "-c", "import colony.cli"]]


def test_the_package_has_both_commands_and_no_dependencies():
    package = json.loads((WRAPPER.parent.parent / "package.json").read_text())
    assert package["name"] == "puffin-colony" and package["license"] == "MIT"
    assert package["bin"] == {"colony": "bin/colony.js", "puffin-colony": "bin/colony.js"}
    assert "dependencies" not in package


def test_the_npm_version_is_the_python_version():
    from colony import __version__
    assert json.loads((WRAPPER.parent.parent / "package.json").read_text())["version"] == __version__
