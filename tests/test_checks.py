"""Tests for colony fast-check, colony check and colony ci (checks.py), and the checks a batch runs: tests in proportion
to the change, time budgets and background runs, live first failures, reuse of a pass on the same code, and CI on any
commit. They use temporary git repositories, a stub `gh` and short shell commands."""

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from argparse import Namespace
from pathlib import Path

import pytest

from colony import batch, capacity, checks, cli, wait
from test_batch import batch_args, commit, config, git, repo, stubs  # noqa: F401  (fixtures)


def fast_args(**values):
    """The args the parser makes for `colony fast-check`."""
    return Namespace(**{"full": False, "again": False, "wait": None, "until_failure": False, "dry_run": False,
                        **values})


def run_args(**values):
    """The args the parser makes for `colony check run`."""
    return Namespace(**{"scope": None, "full": False, "ref": None, "again": False, "wait": None,
                        "until_failure": False, "dry_run": False, **values})


LAYOUT = {"src/board.py": "b\n", "tests/test_board.py": "t\n", "tests/test_arch.py": "g\n", "tests/conftest.py": "c\n",
          "tests/fixtures/data.json": "{}\n", "web/src/week.ts": "w\n", "web/src/week.test.ts": "t\n",
          "web/src/other/week.test.ts": "t\n", "docs/guide.md": "d\n"}


@pytest.fixture
def card(repo, config, monkeypatch, tmp_path):
    """A repo whose main holds source files, their tests and a guard test, with a builder's card branch checked out,
    and a config in the related scope: `[checks] related` echoes the tests it gets to ../ran.txt, and the fast check
    echoes its areas to ../quick.txt."""
    commit(repo, LAYOUT, "layout")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "builder-1/7", "main")
    monkeypatch.chdir(repo)
    config["checks"] = {"areas": {"web": ["web/"], "py": ["src/", "tests/"]}, "skip": ["docs/"],
                        "related": "echo ran {tests} >> ../ran.txt", "guards": ["tests/test_arch.py"]}
    config["project"]["fast_check"] = "echo quick {areas} >> ../quick.txt"
    return repo


def lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def wait_for_lines(path: Path, count: int, seconds: float = 10) -> None:
    """Wait until a background check's command has written `count` lines to `path`, so a test acts on a run that has
    really started. On a slow computer a background process can take a moment to begin."""
    deadline = time.monotonic() + seconds
    while len(lines(path)) < count and time.monotonic() < deadline:
        time.sleep(0.05)


# Task 40: test in proportion to the change


def test_a_test_belongs_to_a_file_by_its_name_in_every_common_shape():
    assert {checks.subject(p) for p in ("tests/test_board.py", "board_test.go", "web/Board.spec.ts", "src/board.py",
                                        "BoardTest.java", "board_spec.rb", "src/board.test.tsx")} == {"board"}
    assert checks.subject("src/contest.py") == "contest"  # a lowercase "test" ending is part of the name
    assert all(checks.is_test_file(p) for p in ("tests/test_a.py", "a_test.go", "a.test.ts", "a.spec.mjs", "ATest.java"))
    assert not any(checks.is_test_file(p) for p in ("tests/conftest.py", "src/contest.py", "src/latest.ts"))


def test_the_tests_for_a_change_are_its_named_tests_its_own_tests_and_a_helpers_folder(card, config):
    tests, untested = checks.related_tests(config, card, ["src/board.py"])
    assert (tests, untested) == (["tests/test_board.py"], [])
    # The test beside the file wins over one further down; a changed test is its own test.
    tests, _ = checks.related_tests(config, card, ["web/src/week.ts", "tests/test_arch.py"])
    assert tests == ["tests/test_arch.py", "web/src/week.test.ts"]
    # A test's helper or fixture runs the nearest folder that holds tests; docs count for nothing.
    assert checks.related_tests(config, card, ["tests/fixtures/data.json", "docs/guide.md"]) == (["tests"], [])
    assert checks.related_tests(config, card, ["setup.cfg"]) == ([], ["setup.cfg"])
    config["checks"]["tests"] = {"setup.cfg": ["tests/test_arch.py"]}
    assert checks.related_tests(config, card, ["setup.cfg"]) == (["tests/test_arch.py"], [])


def test_a_python_test_imports_a_module_in_each_shape_python_writes():
    assert checks.module_names("colony/batch.py") == ["colony.batch"]
    assert checks.module_names("src/puffin/store.py") == ["src.puffin.store", "puffin.store"]
    assert checks.module_names("colony/__init__.py") == ["colony"]
    for text in ("import colony.batch\n", "    from colony.batch import run\n", "from colony import batch, cli\n",
                 "from colony import cli, batch as b\n", "from colony import (\n    cli,\n    batch,\n)\n",
                 "import os, colony.batch\n", "import colony.batch.sub\n"):
        assert checks.imports(text, "colony.batch"), text
    for text in ("from colony import batches\n", "import colony.batchy\n", "# from colony import batch\n",
                 "from test_batch import commit\n", "from colony import cli  # batch\n"):
        assert not checks.imports(text, "colony.batch"), text


COLONY_LAYOUT = {"colony/__init__.py": "", "colony/batch.py": "b\n", "colony/board.py": "b\n",
                 "colony/hooks/agent_guard.py": "g\n", "pyproject.toml": "[project]\n", "docs/checks.md": "d\n",
                 "tests/conftest.py": "c\n", "tests/test_batch.py": "from colony import batch\n",
                 "tests/test_checks.py": "from colony import batch, checks\n",
                 "tests/test_merge.py": "def test_it():\n    import colony.batch\n",
                 "tests/test_board.py": "from colony import board\nfrom test_batch import commit\n"}


def test_puffin_colonys_own_fast_check_runs_a_modules_tests_and_its_importers_and_a_setup_change_the_suite(
        repo, config, monkeypatch, capsys):
    """Regression (#3532): a one-minute change to Colony took about 20 minutes, since its builders ran the whole
    suite. Its own [checks] now pick the tests that cover the change, and say why."""
    import tomllib

    commit(repo, COLONY_LAYOUT, "layout")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "builder-7/3532", "main")
    monkeypatch.chdir(repo)
    own = tomllib.loads((Path(__file__).parents[1] / ".colony" / "colony.toml").read_text(encoding="utf-8"))
    config["checks"] = own["checks"]
    config["project"]["checks"] = own["project"]["checks"]
    config["project"].pop("fast_check", None)
    checks.validate(config)
    tests, untested = checks.related_tests(config, repo, ["colony/batch.py"])
    assert (tests, untested) == (["tests/test_batch.py", "tests/test_checks.py", "tests/test_merge.py"], [])
    # The setup of the tests, the package's settings and the hooks run the full suite; docs run nothing.
    for path in ("tests/conftest.py", "pyproject.toml", "colony/hooks/agent_guard.py"):
        assert checks.related_tests(config, repo, [path]) == (["tests"], []), path
    assert checks.related_tests(config, repo, ["docs/checks.md"]) == ([], [])
    # Without importers, only the named test runs, as before.
    config["checks"] = {**own["checks"], "importers": False}
    assert checks.related_tests(config, repo, ["colony/batch.py"])[0] == ["tests/test_batch.py"]
    # The fast check prints each test it picked and why.
    config["checks"] = own["checks"]
    commit(repo, {"colony/batch.py": "b2\n"}, "the card")
    assert checks.run_fast_check(config, fast_args(dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "picked tests/test_batch.py: named after colony/batch.py; imports colony/batch.py" in out
    assert "picked tests/test_merge.py: imports colony/batch.py" in out and "test_board" not in out
    assert out.splitlines()[-1].endswith("-q tests/test_batch.py tests/test_checks.py tests/test_merge.py")


def test_importers_is_true_or_false(config):
    config["checks"] = {"importers": "yes"}
    with pytest.raises(cli.ColonyError, match="importers is true or false"):
        checks.validate(config)


def test_the_related_command_gets_the_tests_and_the_guards_and_each_area_its_own_from_its_folder(card, config):
    steps, tests, untested = checks.related_steps(config, card, ["src/board.py"])
    assert steps == ["echo ran tests/test_board.py tests/test_arch.py >> ../ran.txt"] and untested == []
    config["checks"]["related"] = {"web": {"run": "npx vitest run {tests}", "in": "web"},
                                   "py": "uv run pytest {tests}"}
    config["checks"]["guards"] = {"py": ["tests/test_arch.py"]}
    steps, _, _ = checks.related_steps(config, card, ["web/src/week.ts"])
    assert steps == ["cd web && npx vitest run src/week.test.ts"]  # the py guards wait for a py change
    steps, _, _ = checks.related_steps(config, card, ["web/src/week.ts", "src/board.py"])
    assert steps == ["cd web && npx vitest run src/week.test.ts", "uv run pytest tests/test_board.py tests/test_arch.py"]
    # An area with no related command of its own runs its area's check command, as before.
    del config["checks"]["related"]["web"]
    del config["project"]["fast_check"]
    plan = checks.scoped(config, card, ["web/src/week.ts", "src/board.py"], ["web", "py"], "check {areas}", "related")
    assert plan.cmd == checks.compose(["uv run pytest tests/test_board.py tests/test_arch.py", "check web"])
    assert checks.compose(["a", "b"]) == "rc=0; ( a ) || rc=$?; ( b ) || rc=$?; exit $rc"
    assert checks.compose(["a"]) == "a"


def test_each_scope_runs_its_own_command_and_a_change_no_test_covers_falls_back_to_its_areas(card, config):
    project = config["project"]
    project["checks"] = "full {areas}"
    config["checks"]["all"] = "all"
    plan = checks.scoped(config, card, ["src/board.py"], ["py"], project["checks"], "related")
    assert plan.cmd == ("rc=0; ( echo quick py >> ../quick.txt ) || rc=$?; ( echo ran tests/test_board.py "
                        "tests/test_arch.py >> ../ran.txt ) || rc=$?; exit $rc")
    assert checks.scoped(config, card, ["src/board.py"], ["py"], project["checks"], "areas").cmd == "full py"
    assert checks.scoped(config, card, ["src/board.py"], ["py"], project["checks"], "full").cmd == "full all"
    assert checks.scoped(config, card, ["docs/guide.md"], [], project["checks"], "related").cmd is None
    # No fast check and no guard: code that no test names runs its area's checks, so it never goes unchecked.
    del project["fast_check"]
    config["checks"]["guards"] = []
    plan = checks.scoped(config, card, ["setup.cfg"], ["web", "py"], project["checks"], "related")
    assert plan.cmd == "full all" and plan.untested == ["setup.cfg"]


def test_a_builders_fast_check_runs_the_tests_for_its_change_and_the_guards_beside_the_fast_check(card, config, capsys,
                                                                                                  tmp_path):
    commit(card, {"src/board.py": "b2\n"}, "the card")
    assert checks.run_fast_check(config, fast_args()) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1].startswith("fast check: passed for py: ")
    assert lines(tmp_path / "quick.txt") == ["quick py"]
    assert lines(tmp_path / "ran.txt") == ["ran tests/test_board.py tests/test_arch.py"]
    # --full, as the person asked: the full suite for every area, and nothing else. Its budget is 0 by default,
    # so it goes on in the background at once.
    config["project"]["checks"] = "echo full {areas} >> ../full.txt"
    assert checks.run_fast_check(config, fast_args(full=True)) == checks.RUNNING_EXIT
    run = checks.all_runs(config)[0]["id"]
    assert checks.check_watch(config, Namespace(run_id=run, until_failure=False)) == 0
    assert lines(tmp_path / "full.txt") == ["full web py"] and len(lines(tmp_path / "ran.txt")) == 1


BOARD_STEP = '# Board\n\n```toml\njourney = "board"\n\n[[steps]]\nid = "board.view"\nfiles = ["src/board.py"]\n' \
             '\n[[steps]]\nid = "board.week"\nuses = ["board.view"]\n```\n'


def test_a_fast_check_notes_a_changed_step_its_cards_steps_line_does_not_name_and_goes_on(card, config, capsys,
                                                                                         tmp_path, monkeypatch):
    """Regression (gate census): an unnamed step failed the fast check, a refusal kept by hand-typed upkeep, and a
    journey test shared by several steps would have failed it until the card named them all."""
    git(card, "checkout", "-q", "main")
    shared = BOARD_STEP.replace('files = ["src/board.py"]\n', 'files = ["src/board.py"]\n\n[[steps.checks]]\n'
                                'says = "The board shows"\nby = "tests/test_board.py::the board shows"\n')
    commit(card, {"journeys/board.md": shared, "tests/test_board.py": "def test_x():  # the board shows\n"}, "the map")
    git(card, "checkout", "-q", "builder-1/7")
    git(card, "merge", "-q", "main")
    git(card, "push", "-q", "origin", "main")
    config["journeys"] = {"dir": "journeys", "runners": {"tests/**": "printf 'ok 1 - %s\\n' {name}"}}
    commit(card, {"src/board.py": "b2\n", "src/unmapped.py": "u\n"}, "the card")
    body = {"text": "Folders: src/\nSteps: board.view"}
    asked = []
    monkeypatch.setattr(wait, "gh", lambda *args: asked.append(args) or body["text"])
    assert checks.run_fast_check(config, fast_args()) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ["note: no Journey step covers: src/unmapped.py",  # a change no step covers never passes silently
                       "note: step board.week uses board.view, which changed, and #7's Steps: line does not name it",
                       "note: add it to the card: `Steps: board.view, board.week`"]
    assert out[-1].startswith("fast check: passed for py: ")
    assert asked[0][:3] == ("issue", "view", "7")
    git(card, "reset", "-q", "--hard", "HEAD~1")
    commit(card, {"tests/test_board.py": "def test_x():  # the board shows, better\n"}, "a better test")
    body["text"] = "Folders: tests/\nSteps: none"
    assert checks.run_fast_check(config, fast_args()) == 0
    assert not any("Steps: line" in line for line in capsys.readouterr().out.splitlines())  # a test file draws none


def test_a_fast_check_runs_and_records_the_checks_of_the_steps_its_card_names(card, config, capsys, tmp_path,
                                                                            monkeypatch):
    checked = BOARD_STEP.replace('files = ["src/board.py"]\n', 'files = ["src/board.py"]\n\n[[steps.checks]]\n'
                                 'says = "The board shows"\nby = "tests/test_board.py::the board shows"\n')
    git(card, "checkout", "-q", "main")
    commit(card, {"journeys/board.md": checked, "tests/test_board.py": "def test_x():  # the board shows\n"}, "the map")
    git(card, "checkout", "-q", "builder-1/7")
    git(card, "merge", "-q", "main")
    git(card, "push", "-q", "origin", "main")
    fail = tmp_path / "fail"
    config["journeys"] = {"dir": "journeys",
                          "runners": {"tests/**": f"echo {{name}} >> ../journey.txt && test ! -e '{fail}' && "
                                                       "printf 'ok 1 - %s\\n' {name}"}}
    monkeypatch.setattr(wait, "gh", lambda *args: "Folders: src/\nSteps: board.view, board.week")
    commit(card, {"src/board.py": "b2\n"}, "the card")
    fail.write_text("")
    assert checks.run_fast_check(config, fast_args()) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "fast check: failed, 1 of 1 check(s) of the card's steps failed: tests/test_board.py::the board shows")
    fail.unlink()
    assert checks.run_fast_check(config, fast_args()) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("fast check: passed for py: ")
    assert lines(tmp_path / "journey.txt") == ["the board shows", "the board shows"]
    from colony import journeys

    assert [r["result"] for r in journeys.read_runs(config)["tests/test_board.py::the board shows"]] == ["fail", "pass"]


def test_a_fast_check_first_brings_back_a_service_its_areas_need(card, config, capsys, tmp_path, monkeypatch):
    """Regression (puffin-colony#200): after a restart of the computer the test database stayed down, and the fast
    check failed until someone started it by hand."""
    monkeypatch.setattr(capacity, "locks_dir", lambda: tmp_path / "locks")
    up = tmp_path / "db-up"
    config["services"] = {"db": {"check": f"test -f '{up}'", "restart": f"touch '{up}'", "for_checks": ["py"]}}
    commit(card, {"src/board.py": "b2\n"}, "the card")
    assert checks.run_fast_check(config, fast_args()) == 0
    out = capsys.readouterr().out
    assert f"fast check: db, which the checks need, was down: `touch '{up}'` started it again" in out
    assert up.exists() and out.splitlines()[-1].startswith("fast check: passed for py: ")


def test_a_change_no_test_names_says_so_and_a_docs_only_change_runs_nothing(card, config, capsys, tmp_path):
    commit(card, {"src/setup.cfg": "x\n"}, "config")
    assert checks.run_fast_check(config, fast_args()) == 0
    out = capsys.readouterr().out
    assert "note: no test names src/setup.cfg; the guards and the fast check cover it" in out
    assert lines(tmp_path / "ran.txt") == ["ran tests/test_arch.py"]
    git(card, "checkout", "-q", "-b", "builder-1/8", "main")
    commit(card, {"docs/guide.md": "more\n"}, "docs")
    assert checks.run_fast_check(config, fast_args()) == checks.NOT_RUN_EXIT
    assert capsys.readouterr().out.splitlines() == ["fast check: not run, the change touches no check area"]


def test_a_path_no_area_names_runs_its_own_tests_or_else_every_areas_check(card, config, capsys, tmp_path):
    """Regression (bench-9): a change outside every check area ran no check at all, though `[checks] areas` says such
    a path runs every area. It runs its own tests when a test names it, and every area's check when none does."""
    commit(card, {"tools/build.py": "x\n", "tools/test_build.py": "t\n"}, "a tool and its test")
    assert checks.run_fast_check(config, fast_args()) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("fast check: passed")
    assert lines(tmp_path / "ran.txt") == ["ran tools/test_build.py"] and lines(tmp_path / "quick.txt") == []
    commit(card, {"setup.cfg": "x\n"}, "a file no test names")
    assert checks.run_fast_check(config, fast_args()) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("fast check: passed for web py: ")
    assert lines(tmp_path / "quick.txt") == ["quick web py"]  # once, though it is the fast check and the areas' check
    # With no [checks] related, no test of its own runs it, so every area's check does.
    config["checks"] = {"areas": {"web": ["web/"], "py": ["src/", "tests/"]}, "skip": ["docs/"]}
    git(card, "checkout", "-q", "-b", "builder-1/9", "main")
    commit(card, {"tools/build.py": "x\n", "tools/test_build.py": "t\n"}, "a tool and its test")
    assert checks.run_fast_check(config, fast_args()) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("fast check: passed for web py: ")
    assert lines(tmp_path / "quick.txt") == ["quick web py", "quick web py"]


def test_the_own_command_runs_each_test_of_a_path_no_area_names_without_the_related_scope(card, config, capsys,
                                                                                          tmp_path):
    """Card 2895: a change to a check's own code, such as tools/docs_checks.py, runs that checker's tests through
    `[checks] own`, once per test file with {test}, while the areas keep the areas scope."""
    config["checks"] = {"areas": {"web": ["web/"], "py": ["src/", "tests/"]}, "skip": ["docs/"],
                        "own": "echo own {test} >> ../own.txt"}
    checks.validate(config)
    commit(card, {"tools/docs_checks.py": "x\n", "tools/test_docs_checks.py": "t\n", "tools/lint.py": "l\n",
                  "tools/test_lint.py": "t\n"}, "two checkers and their tests")
    assert checks.run_fast_check(config, fast_args()) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("fast check: passed")
    assert sorted(lines(tmp_path / "own.txt")) == ["own tools/test_docs_checks.py", "own tools/test_lint.py"]
    assert lines(tmp_path / "quick.txt") == []  # no area's check runs for them
    config["checks"]["own"] = "python3 -I tools/x.py"
    with pytest.raises(cli.ColonyError, match=r"\[checks\] own is a command with \{test\}"):
        checks.validate(config)


def test_a_batch_in_the_related_scope_checks_the_tests_for_its_cards_and_then_the_tests_that_failed(repo, config,
                                                                                                  stubs, tmp_path,
                                                                                                  capsys):
    commit(repo, {"tests/test_a.py": "t\n", "tests/test_guard.py": "g\n"}, "tests")
    git(repo, "push", "-q", "origin", "main")
    config["gate"].update(review=False, walk=False)
    config["project"]["checks"] = "echo full >> ../full.txt"
    config["checks"] = {"related": "echo related {tests} >> ../related.txt; if grep -qx a1 a.txt && ! grep -q fixed "
                                   "b.txt; then echo 'FAILED tests/test_a.py::test_x'; exit 1; fi",
                        "guards": ["tests/test_guard.py"]}
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1
    assert "goes back to its builder" in capsys.readouterr().out  # round 1 runs no fixer on the cards' own failure
    git(repo, "checkout", "-q", "card/a")  # the card's builder fixes it on its branch
    commit(repo, {"b.txt": "fixed\n"}, "fix the card")
    git(repo, "checkout", "-q", "main")
    assert batch.run_batch(config, Namespace(**{**vars(batch_args(repo, "11=card/a")), "resume": True})) == 0
    wt = Path(config["project"]["worktrees"])
    ran = lines(wt / "related.txt")
    # Round 1: card/a's a.txt and gen/api.json; round 2: the builder's b.txt, and the test that failed. The start
    # commit ran the round 1 command once, to see the failure isn't there already.
    assert ran == ["related tests/test_a.py tests/test_guard.py"] * 2 + \
        ["related tests/test_a.py::test_x tests/test_guard.py"]
    assert not (wt / "full.txt").exists()
    state = json.loads((wt / "demo-batch-b1" / ".colony" / "reports" / "b1" / "state.json").read_text())
    assert state["rounds"][0]["failed_tests"] == ["tests/test_a.py::test_x"]
    assert state["first_failures"]["1"]["line"] == "FAILED tests/test_a.py::test_x"
    assert "- no test names `gen/api.json`" in (wt / "demo-batch-b1" / ".colony" / "reports" / "b1" /
                                                "checks-1.md").read_text()
    # --full, as the person asked: the full suite every round, and no related tests.
    args = batch_args(repo, "11=card/a")
    args.name, args.full = "b2", True
    assert batch.run_batch(config, args) == 0
    assert lines(wt / "full.txt") == ["full"] and len(lines(wt / "related.txt")) == 3


# Task 41: every check fast or in the background, with a budget and a cap


def test_a_check_past_its_budget_goes_on_in_the_background_and_its_state_is_readable_at_any_time(card, config, capsys,
                                                                                              tmp_path):
    del config["checks"]
    config["project"]["fast_check"] = "echo started; sleep 2; echo finished >> ../done.txt"
    began = time.monotonic()
    assert checks.run_fast_check(config, fast_args(wait=0.5)) == checks.RUNNING_EXIT
    assert time.monotonic() - began < 2
    line = capsys.readouterr().out.splitlines()[-1]
    assert line.startswith("fast check: running in the background past its 0 s budget, so work goes on: "
                           "`colony check watch fast-")
    run = checks.running(config)[0]["id"]
    assert checks.check_status(config, Namespace(run_id=None, limit=8)) == 0
    assert f"{run}: fast check running after" in capsys.readouterr().out
    assert checks.check_watch(config, Namespace(run_id=run, until_failure=False)) == 0
    out = capsys.readouterr().out
    assert "finished" not in out and out.splitlines()[-1] == "fast check: passed: started"
    assert lines(tmp_path / "done.txt") == ["finished"]


def test_a_budget_of_zero_leaves_the_run_in_the_background_at_once_and_a_cap_stops_it(card, config, capsys):
    del config["checks"]
    config["project"]["fast_check"] = "sleep 20"
    config["checks"] = {"budgets": {"fast": 0}, "caps": {"fast": 1}}
    began = time.monotonic()
    assert checks.run_fast_check(config, fast_args()) == checks.RUNNING_EXIT
    assert time.monotonic() - began < 1.5
    run = checks.running(config)[0]["id"]
    assert checks.check_watch(config, Namespace(run_id=run, until_failure=False)) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "fast check: failed, stopped past its cap of 1 s: no output"
    assert time.monotonic() - began < 10


def test_a_batch_round_past_its_cap_is_stopped_and_stops_the_batch(repo, config, stubs, capsys):
    config["gate"].update(check="full", review=False, walk=False)  # the whole suites, under the `checks` cap
    config["project"]["checks"] = "sleep 20"
    config["checks"] = {"caps": {"checks": 1}}
    began = time.monotonic()
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1
    assert "round 1's checks ran past their cap of 1 s and were stopped" in capsys.readouterr().out
    assert time.monotonic() - began < 15


# Task 42: watch runs live, and learn of the first failure at once


def test_a_line_that_shows_a_failure_is_known_as_it_streams():
    for line in ("FAILED tests/test_a.py::test_b - AssertionError", "tests/test_a.py::test_b FAILED [ 50%]",
                 "tests/test_a.py ..F..                                          [ 40%]", " × src/a.test.ts > reads",
                 "FAIL src/a.test.ts", "--- FAIL: TestReads (0.00s)", "test reads ... FAILED", "not ok 3 reads",
                 "make: *** [lint] Error 1", "npm ERR! Test failed.", "FAIL pytest (9s), exit 1"):
        assert checks.failure_sign(line), line
    for line in ("PASSED tests/test_a.py::test_b", "tests/test_a.py .....  [100%]", "=== 1 failed, 3 passed ===",
                 "Tests  0 failed | 12 passed", "ok 3 reads", "no failures here"):
        assert not checks.failure_sign(line), line
    assert checks.failure_sign("BROKE: the build", r"^BROKE:")


def test_the_first_failure_shows_at_once_and_until_failure_returns_while_the_rest_runs(card, config, capsys):
    del config["checks"]
    config["project"]["fast_check"] = "echo 'FAILED tests/test_board.py::test_moves'; sleep 4; exit 1"
    began = time.monotonic()
    assert checks.run_fast_check(config, fast_args(until_failure=True)) == 1
    assert time.monotonic() - began < 3
    out = capsys.readouterr().out
    assert "colony: first failure, " in out and " in: FAILED tests/test_board.py::test_moves" in out
    assert out.splitlines()[-1].startswith("fast check: failing, first failure: FAILED tests/test_board.py::test_moves;"
                                           " the rest runs on in the background")
    state = checks.running(config)[0]
    assert state["first_failure"] == "FAILED tests/test_board.py::test_moves"
    assert checks.check_cancel(config, Namespace(run_id=None, all=True)) == 0
    assert checks.load(checks.run_files(checks.runs_dir(config), state["id"])[0])["status"] == "cancelled"


SLOW_RUNNER = """
import json, pathlib, sys, time
path, mark = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
while not mark.exists():
    time.sleep(0.05)
time.sleep(1)  # a runner still draining its check's output and reading its log when the cancel lands
path.write_text(json.dumps({**json.loads(path.read_text()), "status": "cancelled", "why": mark.read_text().strip()}))
"""


def test_check_cancel_returns_only_once_the_runner_has_recorded_the_cancel(card, config, capsys):
    folder = checks.runs_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    path, _, mark = checks.run_files(folder, "fast-slow")
    runner = subprocess.Popen([sys.executable, "-c", SLOW_RUNNER, str(path), str(mark)])
    try:
        path.write_text(json.dumps({"id": "fast-slow", "status": "running", "pid": runner.pid, "created": time.time()}))
        assert checks.check_cancel(config, Namespace(run_id="fast-slow", all=False)) == 0
        assert checks.load(path)["status"] == "cancelled"
        assert capsys.readouterr().out.splitlines()[-1] == "cancelled fast-slow"
    finally:
        runner.wait(timeout=10)


def test_a_runner_records_its_result_while_windows_refuses_a_replace_of_the_runs_state(config, tmp_path,
                                                                                     monkeypatch):
    """Card 3708: on Windows a replace of a file another process has open fails with Access is denied, and a fast
    check's follow reads the run's state five times a second. The runner's own write of that state then raised, so
    a check that said NOT RUN ended "stopped" or "failed", as a batch test saw on 2026-12-06 under a full run."""
    folder = checks.runs_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    path, _, _ = checks.run_files(folder, "fast-refused")
    path.write_text(json.dumps({
        "id": "fast-refused", "kind": "fast", "label": "fast check", "root": str(tmp_path), "key": "k",
        "commit": "c", "tree": "t", "command": "echo checked", "pre": "", "cap": 0, "failure_pattern": "",
        "ledger": str(checks.colony_home(config)), "failures": [], "status": "starting", "created": time.time()}))
    replace, tries = os.replace, []

    def refused_every_other_time(src, dst):  # as while a reader holds dst open
        tries.append(dst)
        if len(tries) % 2:
            raise PermissionError(13, "Access is denied")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", refused_every_other_time)
    assert checks.runner(str(path)) == 0
    monkeypatch.setattr(os, "replace", replace)
    assert checks.load(path)["status"] == "pass"
    assert checks.lookup(checks.colony_home(config), "k")["result"] == "pass"
    assert not [p.name for p in folder.iterdir() if p.name.startswith(".")]  # no temp file left behind



@pytest.mark.parametrize("windows", [True, False])
def test_a_run_whose_state_windows_refuses_to_read_for_a_moment_still_counts_as_running(config, monkeypatch, windows):
    """Card 3721: on Windows a read of a file another process is replacing fails with Access is denied, as a
    runner's write of its state does many times a run. Taken as no file, the run vanished from `running`, so the
    same check on the same code started again instead of joining it: about 1 in 30 runs of the join test under
    load. A read refused a few times now tries again; off Windows a refused read is a real one, answered at once."""
    monkeypatch.setattr(wait.portable, "WINDOWS", windows)
    monkeypatch.setattr(checks, "alive", lambda pid: True)  # its Windows path calls ctypes.windll, which Linux lacks
    folder = checks.runs_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    path, _, _ = checks.run_files(folder, "fast-busy")
    wait.write_json(path, {"id": "fast-busy", "key": "k", "status": "running", "pid": os.getpid(),
                           "created": time.time()})
    read_text, refused = Path.read_text, []

    def refused_twice(self, *args, **kwargs):  # as while the runner replaces its state
        if self == path and len(refused) < 2:
            refused.append(self)
            raise PermissionError(13, "Access is denied")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refused_twice)
    assert [run["id"] for run in checks.running(config)] == (["fast-busy"] if windows else [])
    assert len(refused) == (2 if windows else 1)

def test_colony_status_shows_a_batch_rounds_first_failure_and_the_running_checks(repo, config, stubs, capsys):
    config["gate"].update(review=False, walk=False, max_rounds=1)
    config["project"]["checks"] = "echo 'FAILED tests/test_db.py::test_x'; grep -qx a1 a.txt && exit 1; exit 0"
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1
    assert "round 1's checks: first failure at" in capsys.readouterr().out
    assert batch.batch_status(config, Namespace(name="b1", repo=str(repo))) == 0
    assert "checks, round 1: first failure at " in capsys.readouterr().out


# Checks and capacity: a background run takes a tests slot, and the locks [checks] names


def test_a_background_run_holds_a_tests_slot_and_each_checks_lock_and_its_command_sees_them(card, config, capsys):
    del config["checks"]
    config["checks"] = {"locks": ["test-db"]}
    config["locks"] = {"test-db": {"slots": 2}}
    config["project"]["fast_check"] = 'echo "slots $COLONY_LOCK_SLOT_TESTS $COLONY_LOCK_SLOT_TEST_DB"'
    assert checks.run_fast_check(config, fast_args()) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "fast check: passed: slots 0 0"
    run = checks.all_runs(config)[0]
    assert run["locks"] == [["test-db", 2], ["tests", capacity.slots(config, "tests")]]
    assert run["slots"] == {"test-db": 0, "tests": 0} and "waiting" not in run
    assert capacity.holders("tests") == [] and capacity.holders("test-db") == []  # freed when the run ended


def test_a_run_with_no_free_tests_slot_waits_in_the_background_then_runs_when_one_frees(card, config, capsys):
    del config["checks"]
    config["locks"] = {"tests": {"slots": 1}}
    config["project"]["fast_check"] = "echo ran"
    with capacity.hold("tests", 1, 0, {"session": "builder-2", "command": "pytest"}):
        assert checks.run_fast_check(config, fast_args(wait=0.5)) == checks.RUNNING_EXIT
        assert "waiting for a free slot of tests" in capsys.readouterr().out.splitlines()[-1]
        assert checks.check_status(config, Namespace(run_id=None, limit=8)) == 0
        assert "waiting for a free slot of tests" in capsys.readouterr().out
        run = checks.running(config)[0]["id"]
    assert checks.check_watch(config, Namespace(run_id=run, until_failure=False)) == 0
    out = capsys.readouterr().out
    assert "colony: waited " in out and " for a free slot of tests" in out
    assert out.splitlines()[-1] == "fast check: passed: ran"


def test_a_run_cancelled_while_it_waits_for_a_slot_ends_cancelled_and_never_runs(card, config, capsys, tmp_path):
    del config["checks"]
    config["locks"] = {"tests": {"slots": 1}}
    config["project"]["fast_check"] = "echo ran >> ../ran.txt"
    with capacity.hold("tests", 1, 0, {"session": "builder-2", "command": "pytest"}):
        assert checks.run_fast_check(config, fast_args(wait=0.3)) == checks.RUNNING_EXIT
        run = checks.running(config)[0]["id"]
        assert checks.check_cancel(config, Namespace(run_id=run, all=False)) == 0
        assert checks.check_watch(config, Namespace(run_id=run, until_failure=False)) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "fast check: cancelled: cancelled by hand"
    assert lines(tmp_path / "ran.txt") == []


def test_a_batch_rounds_checks_hold_a_tests_slot_and_a_round_with_none_free_waits_in_line_past_the_time_out(
        repo, config, stubs, tmp_path, monkeypatch):
    config["gate"].update(review=False, walk=False)
    config["project"]["checks"] = f'echo "slot $COLONY_LOCK_SLOT_TESTS" >> {(tmp_path / "slot.txt").as_posix()}'
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    assert lines(tmp_path / "slot.txt") == ["slot 0"]
    assert capacity.holders("tests") == []
    config["locks"] = {"tests": {"slots": 1}}
    monkeypatch.setattr(capacity, "LOCK_WAIT_MINUTES", 0)  # a batch in the queue waits past it all the same
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: time.sleep(0.01))
    monkeypatch.setattr(batch.remote_checks, "free_slots", lambda config: 1)  # no host: it waits here
    holder = contextlib.ExitStack()
    holder.enter_context(capacity.hold("tests", 1, 0, {"session": "builder-2", "command": "pytest"}))
    freed = threading.Thread(target=lambda: (time.sleep(1), holder.close()))
    freed.start()
    assert batch.run_batch(config, Namespace(**{**vars(batch_args(repo, "12=card/b")), "name": "b2"})) == 0
    freed.join()
    assert lines(tmp_path / "slot.txt") == ["slot 0", "slot 0"]


def test_one_batchs_checks_run_at_a_time_however_many_test_slots_are_free(repo, config, stubs, tmp_path, monkeypatch):
    """The 2026-12-01 trace: closing checks of several batches shared an overloaded computer with free test slots, and
    pytest failed after 26 minutes. A batch's checks now hold the one `batch-checks` slot too."""
    config["gate"].update(review=False, walk=False)
    config["project"]["checks"] = f"echo check >> {(tmp_path / 'order.txt').as_posix()}"
    config["locks"] = {"tests": {"slots": 4}}
    monkeypatch.setattr(capacity, "SLEEP", lambda seconds: time.sleep(0.01))
    other = contextlib.ExitStack()  # another batch's checks run now
    other.enter_context(capacity.hold(checks.BATCH_LOCK, 1, 0, {"session": "lead-b", "command": "batch b1: checks"}))
    assert batch.remote_checks.free_slots(config) == 0  # so a host with a free slot would take the round instead
    monkeypatch.setattr(batch.remote_checks, "free_slots", lambda config: 1)  # no host: it waits here

    def finish() -> None:
        time.sleep(1)
        with open(tmp_path / "order.txt", "a") as out:
            out.write("other batch done\n")
        other.close()

    freed = threading.Thread(target=finish)
    freed.start()
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    freed.join()
    assert lines(tmp_path / "order.txt") == ["other batch done", "check"]
    assert capacity.holders(checks.BATCH_LOCK) == []


# Task 43: no repeated runs


def test_a_pass_on_the_same_code_is_reused_and_new_code_or_a_new_env_runs_again(card, config, capsys, tmp_path):
    del config["checks"]
    config["project"]["fast_check"] = "echo run >> ../count.txt"
    env = tmp_path / "check.env"
    env.write_text("A=1\n")
    config["project"]["check_env_file"] = str(env)
    assert checks.run_fast_check(config, fast_args()) == 0
    assert checks.run_fast_check(config, fast_args()) == 0
    assert "(reused: it passed on this same code at " in capsys.readouterr().out.splitlines()[-1]
    assert lines(tmp_path / "count.txt") == ["run"]
    assert checks.run_fast_check(config, fast_args(again=True)) == 0
    env.write_text("A=2\n")
    assert checks.run_fast_check(config, fast_args()) == 0
    (card / "src" / "board.py").write_text("an edit not yet committed\n")
    assert checks.run_fast_check(config, fast_args()) == 0
    assert lines(tmp_path / "count.txt") == ["run"] * 4
    git(card, "commit", "-qam", "the edit")  # the same code, now committed: its pass holds
    assert checks.run_fast_check(config, fast_args()) == 0
    assert lines(tmp_path / "count.txt") == ["run"] * 4


def test_a_reused_pass_names_the_log_of_the_run_it_reuses(card, config, capsys):
    """Issue 349: a builder ran a fast check again with --again on code it had passed on, because the reused line
    did not show what the pass had run. The line now names the pass's log, which holds that run's output."""
    del config["checks"]
    config["project"]["fast_check"] = "echo ran the new card test"
    assert checks.run_fast_check(config, fast_args()) == 0
    capsys.readouterr()
    assert checks.run_fast_check(config, fast_args()) == 0
    line = capsys.readouterr().out.splitlines()[-1]
    log = re.search(r"its log, (\S+), shows each test it ran", line)
    assert log, line
    assert "ran the new card test" in Path(log.group(1)).read_text()

def test_a_check_run_again_on_code_it_passed_on_is_a_colony_bug_with_its_tasks_slowest_step(card, config,
                                                                                             monkeypatch):
    from colony import improve

    del config["checks"]
    config["project"]["fast_check"] = "true"
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    improve.task_open(config, 7, "predicted: S, 2 min")
    improve.step(config, "lock waits", 3)
    assert checks.run_fast_check(config, fast_args()) == 0
    assert checks.run_fast_check(config, fast_args()) == 0  # reused: no rerun
    assert [r for r in improve.read() if r["kind"] == "bug"] == []
    assert checks.run_fast_check(config, fast_args(again=True)) == 0
    found = [r for r in improve.read() if r["kind"] == "bug"]
    assert [(b["cause"], b["slowest"], b["card"]) for b in found] == [("check rerun", "lock waits", 7)]


def test_the_same_check_on_the_same_code_is_joined_and_newer_code_cancels_the_older_run(card, config, capsys,
                                                                                         tmp_path):
    del config["checks"]
    config["project"]["fast_check"] = "echo run >> ../count.txt; sleep 2"
    assert checks.run_fast_check(config, fast_args(wait=0)) == checks.RUNNING_EXIT
    first = checks.running(config)[0]["id"]
    assert checks.run_fast_check(config, fast_args(wait=0)) == checks.RUNNING_EXIT
    assert f"joining {first}, which already runs this check on this same code" in capsys.readouterr().out
    wait_for_lines(tmp_path / "count.txt", 1)  # the older run has started its command before newer code comes
    (card / "new.txt").write_text("newer code\n")
    assert checks.run_fast_check(config, fast_args()) == 0
    out = capsys.readouterr().out
    assert f"cancelled {first}: newer code in the same checkout made it pointless" in out
    older = checks.load(checks.run_files(checks.runs_dir(config), first)[0])
    assert older["status"] == "cancelled" and older["why"].startswith("newer code, ")
    assert lines(tmp_path / "count.txt") == ["run", "run"]


def test_a_later_batch_on_the_same_code_reuses_the_checks_and_the_start_commits_result(repo, config, stubs, tmp_path):
    config["gate"].update(review=False, walk=False)
    config["project"]["checks"] = ("echo run >> ../count.txt; grep -qx a1 a.txt || exit 0; echo 'FAILED "
                                   "tests/test_db.py::test_x'; exit 1")
    config["gate"]["max_rounds"] = 1
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1  # fails, and the start commit runs once
    wt = Path(config["project"]["worktrees"])
    assert lines(wt / "count.txt") == ["run", "run"]
    args = batch_args(repo, "11=card/a")
    args.name = "b2"
    assert batch.run_batch(config, args) == 1
    # The failing round runs again, since only a pass is reused; the start commit's answer is reused.
    assert lines(wt / "count.txt") == ["run"] * 3
    config["project"]["checks"] = "echo run >> ../count.txt"
    for name in ("b3", "b4"):
        args.name = name
        assert batch.run_batch(config, args) == 0
    assert lines(wt / "count.txt") == ["run"] * 4  # b4 reused b3's pass on the same code
    body = (wt / "demo-batch-b4" / ".colony" / "reports" / "b4" / "pr.md").read_text()
    assert "- Round 1: `echo run >> ../count.txt` pass: reused: passed on this same code at " in body


def test_check_run_checks_a_commit_in_its_own_worktree_that_goes_away_after(card, config, capsys, tmp_path):
    config["checks"]["all"] = "all"
    config["project"]["checks"] = f"echo full {{areas}} >> {(tmp_path / 'full.txt').as_posix()}"
    assert checks.check_run(config, run_args(full=True, ref="origin/main")) == checks.RUNNING_EXIT
    run = checks.all_runs(config)[0]
    assert checks.check_watch(config, Namespace(run_id=run["id"], until_failure=False)) == 0
    assert lines(tmp_path / "full.txt") == ["full all"]
    assert not Path(run["root"]).exists()


# Task 44: CI on any commit, from any CI vendor, posted where the team sees it


GH_STUB = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
entry = {"args": args}
if "--body-file" in args:
    entry["stdin"] = sys.stdin.read()
with open(os.environ["GH_LOG"], "a") as log:
    log.write(json.dumps(entry) + "\n")
plan = json.load(open(os.environ["GH_PLAN"]))
counts_path = os.environ["GH_PLAN"] + ".counts"
counts = json.load(open(counts_path)) if os.path.exists(counts_path) else {}
line = " ".join(args)
for pattern, answers in plan.items():
    if pattern in line:
        n = counts.get(pattern, 0)
        counts[pattern] = n + 1
        json.dump(counts, open(counts_path, "w"))
        answer = answers[min(n, len(answers) - 1)]
        print(answer if isinstance(answer, str) else json.dumps(answer))
        sys.exit(0)
'''


@pytest.fixture
def gh(tmp_path, monkeypatch, repo):
    """A stub gh that answers from a plan, {pattern in its args: [answers, one per call, the last repeating]}, and
    logs each call; returns a function that sets the plan and one that reads the calls."""
    folder = tmp_path / "gh-bin"
    folder.mkdir()
    (folder / "gh").write_text(GH_STUB)
    (folder / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(tmp_path / "gh.log"))
    monkeypatch.setenv("GH_PLAN", str(tmp_path / "gh-plan.json"))
    monkeypatch.setattr(checks, "SLEEP", lambda seconds: None)
    monkeypatch.chdir(repo)

    def plan(answers: dict) -> None:
        (tmp_path / "gh-plan.json").write_text(json.dumps(answers))
        (tmp_path / "gh-plan.json.counts").unlink(missing_ok=True)

    def calls() -> list[dict]:
        log = tmp_path / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return plan, calls


def ci_args(**values):
    """The args the parser makes for `colony ci`."""
    return Namespace(**{"ref": None, "again": False, "no_start": False, "no_watch": False, "until_failure": False,
                        "no_post": False, "issue": None, "dry_run": False, **values})


def check(name, status="completed", conclusion="success", url=""):
    return {"name": name, "status": status, "conclusion": conclusion if status == "completed" else None,
            "html_url": url or f"https://ci.example/{name}"}


def test_ci_starts_on_a_commit_no_branch_holds_watches_it_live_and_posts_on_its_pull_request(repo, config, gh, capsys):
    plan, calls = gh
    commit(repo, {"a.txt": "local\n"}, "not pushed yet")
    sha = git(repo, "rev-parse", "HEAD")
    plan({"check-runs": [{"check_runs": []}, {"check_runs": [check("lint"), check("tests", "in_progress")]},
                         {"check_runs": [check("lint"), check("tests", conclusion="failure")]}],
          "/status": [{"statuses": []}], "/pulls": [[{"number": 7, "state": "open"}]], "run list": [[]],
          "pr comment": [""]})
    assert checks.run_ci(config, ci_args()) == 1
    out = capsys.readouterr().out
    assert f"ci: pushed {sha[:9]} to colony-ci/{sha[:9]} on origin, which starts CI that runs on a push" in out
    assert out.index(f"ci {sha[:9]}: lint pass") < out.index(f"ci {sha[:9]}: first failure: tests "
                                                             "https://ci.example/tests")
    assert "ci: posted on pull request #7" in out and out.splitlines()[-1] == "ci: failed, 1 of 2 checks"
    posted = next(c for c in calls() if c["args"][:2] == ["pr", "comment"])
    assert posted["args"][2] == "7" and posted["stdin"].startswith(f"CI on `{sha[:9]}`: **failed**, 1 of 2 checks")
    assert "| tests | [fail](https://ci.example/tests) |" in posted["stdin"]
    # The branch it pushed is gone once CI ended, and the ledger keeps the result.
    assert git(repo.parent / "origin.git", "branch", "--list", "colony-ci/*") == ""
    assert checks.lookup(checks.colony_home(config), checks.ci_key(sha))["result"] == "fail"


def test_ci_already_on_a_commit_is_watched_not_started_and_a_pass_is_never_watched_twice(repo, config, gh, capsys):
    plan, calls = gh
    sha = git(repo, "rev-parse", "HEAD")
    plan({"check-runs": [{"check_runs": [check("build")]}],
          "/status": [{"statuses": [{"context": "ci/other-vendor", "state": "success", "target_url": "u"}]}],
          "/pulls": [[]], "run list": [[]], "/comments": [""]})
    assert checks.run_ci(config, ci_args()) == 0
    out = capsys.readouterr().out
    assert f"ci: 2 checks already run on {sha[:9]}, so none starts again; watching them" in out
    assert "ci: posted on commit" in out and out.splitlines()[-1] == "ci: passed, 2 checks"
    assert any(c["args"][:3] == ["api", "-X", "POST"] for c in calls())
    assert git(repo.parent / "origin.git", "branch", "--list", "colony-ci/*") == ""  # nothing pushed
    before = len(calls())
    assert checks.run_ci(config, ci_args()) == 0
    assert f"ci: passed on {sha[:9]} already, at " in capsys.readouterr().out
    assert len(calls()) == before


def test_ci_cancels_the_runs_on_older_commits_of_the_branch_and_leaves_the_rest(repo, config, gh):
    plan, calls = gh
    older = git(repo, "rev-parse", "HEAD")
    commit(repo, {"a.txt": "newer\n"}, "newer")
    newer = git(repo, "rev-parse", "HEAD")
    plan({"run list": [[{"databaseId": 1, "headSha": older, "status": "in_progress", "url": "u1"},
                        {"databaseId": 2, "headSha": "f" * 40, "status": "in_progress", "url": "u2"},
                        {"databaseId": 3, "headSha": older, "status": "completed", "url": "u3"},
                        {"databaseId": 4, "headSha": newer, "status": "queued", "url": "u4"}]],
          "run cancel": [""]})
    assert checks.cancel_superseded(config, repo, "main", newer) == [f"{older[:9]} (u1)"]
    assert [c["args"][:3] for c in calls() if c["args"][:2] == ["run", "cancel"]] == [["run", "cancel", "1"]]
    config["ci"] = {"cancel_superseded": False}
    assert checks.cancel_superseded(config, repo, "main", newer) == []


def test_ci_starts_with_the_projects_own_command_and_until_failure_returns_at_the_first_failing_check(
        repo, config, gh, capsys, tmp_path):
    plan, calls = gh
    sha = git(repo, "rev-parse", "HEAD")
    config["ci"] = {"start": f"echo {{sha}} {{branch}} > {(tmp_path / 'started.txt').as_posix()}"}
    plan({"check-runs": [{"check_runs": []},
                         {"check_runs": [check("tests", conclusion="failure"), check("e2e", "in_progress")]}],
          "/status": [{"statuses": []}], "/pulls": [[{"number": 9, "state": "open"}]], "run list": [[]],
          "pr comment": [""]})
    assert checks.run_ci(config, ci_args(until_failure=True)) == 1
    assert (tmp_path / "started.txt").read_text() == f"{sha} main\n"
    out = capsys.readouterr().out
    assert f"ci {sha[:9]}: first failure: tests" in out
    posted = next(c for c in calls() if c["args"][:2] == ["pr", "comment"])["stdin"]
    assert "The other checks were still running when this was posted." in posted
    assert checks.lookup(checks.colony_home(config), checks.ci_key(sha)) is None  # not over, so nothing kept


def test_ci_says_how_to_start_it_when_no_check_ever_shows(repo, config, gh, capsys):
    plan, _ = gh
    commit(repo, {"a.txt": "local\n"}, "not pushed yet")
    config["ci"] = {"start_minutes": 0.0001}
    plan({"check-runs": [{"check_runs": []}], "/status": [{"statuses": []}], "run list": [[]]})
    assert checks.run_ci(config, ci_args(no_post=True)) == 1
    assert "set [ci] start to the command that starts your CI" in capsys.readouterr().out
    assert git(repo.parent / "origin.git", "branch", "--list", "colony-ci/*") == ""


@pytest.mark.parametrize("pattern, message", [
    ("ci", "needs {short} or {sha}"), ("staging", "needs {short} or {sha}"),
    ("ci/{branch}-{short}", "takes {short} and {sha} alone, not {branch}"),
    ("ci/{short!r}", "takes {short} and {sha} alone"), ("ci/{short:>12}", "takes {short} and {sha} alone"),
    ("ci/{short", "braces"), ("-ci/{short}", "no plain branch name"), ("ci..{short}", "no plain branch name"),
])
def test_a_ci_branch_that_names_no_commit_or_is_no_plain_branch_is_refused(config, pattern, message):
    """Regression: `colony ci` pushed to, then deleted, whatever [ci] branch named, unchecked, so `branch = "staging"`
    moved staging to a helper's commit and then deleted it; and a pattern with {branch} crashed with a KeyError."""
    config["ci"] = {"branch": pattern}
    with pytest.raises(cli.ColonyError, match=re.escape(message)):
        checks.validate(config)


def test_a_ci_branch_that_a_protected_pattern_or_long_lived_branch_covers_is_refused(config):
    config["ci"] = {"branch": "ci/{short}"}
    checks.validate(config)
    config["safety"] = {"protect": ["ci/*"]}
    with pytest.raises(cli.ColonyError, match="a protected branch"):
        checks.validate(config)
    config["safety"] = {}
    config["ci"] = {"branch": "{short}"}
    config["release"] = {"long_lived": ["0000000*"]}
    with pytest.raises(cli.ColonyError, match="a protected branch"):
        checks.ci_branch(config, "0" * 40)


def test_ci_deletes_its_branch_only_while_origin_still_holds_the_commit_it_pushed(repo, config, gh, monkeypatch):
    """Regression: `colony ci` deleted its branch on origin with a plain --delete, whatever it held by then. It now
    deletes with a lease on the commit it pushed, so a branch someone moved since is left alone."""
    plan, _ = gh
    plan({"check-runs": [{"check_runs": []}], "/status": [{"statuses": []}], "run list": [[]]})
    commit(repo, {"a.txt": "local\n"}, "not pushed yet")
    sha = git(repo, "rev-parse", "HEAD")
    made, origin = f"colony-ci/{sha[:9]}", repo.parent / "origin.git"

    def moved(config, sha, until_failure=False):
        commit(repo, {"a.txt": "moved\n"}, "someone else's commit")
        git(repo, "push", "-q", "--force", "origin", f"HEAD:refs/heads/{made}")
        return "none", [], None
    monkeypatch.setattr(checks, "watch_ci", moved)
    assert checks.run_ci(config, ci_args(no_post=True, ref=sha)) == 1
    assert git(origin, "rev-parse", f"refs/heads/{made}") == git(repo, "rev-parse", "HEAD")  # left alone
    # A branch still at the commit it pushed is deleted: test_ci_says_how_to_start_it_when_no_check_ever_shows.


def test_a_profiles_time_cap_shortens_a_checks_budget_the_stricter_wins(config):
    """Regression: tests.time_cap_minutes in a profile only became a sentence in the prompts, while a check's budget,
    how long it blocks before it goes on in the background, came from [checks] budgets alone."""
    from colony import profile

    config["checks"] = {"budgets": {"full": 600, "fast": 30}}
    assert (checks.check_budget(config, "full"), checks.check_budget(config, "fast")) == (600, 30)
    (profile.config_home() / profile.PERSONAL_FILE).parent.mkdir(parents=True, exist_ok=True)
    (profile.config_home() / profile.PERSONAL_FILE).write_text("[tests]\ntime_cap_minutes = 2\n")
    assert (checks.check_budget(config, "full"), checks.check_budget(config, "fast")) == (120, 30)
    config["checks"] = {"budgets": {"full": 0}}
    assert checks.check_budget(config, "full") == 0  # never blocking is already stricter than any cap


# Settings and the command line


@pytest.mark.parametrize("table, message", [
    ({"checks": {"scope": "some"}}, "[checks] scope is 'related', 'areas', 'full', not 'some'"),
    ({"checks": {"scope": "related"}}, "needs [checks] related"),
    ({"checks": {"related": "pytest"}}, "[checks] related needs {tests} or {files}"),
    ({"checks": {"related": {"nope": "pytest {tests}"}}}, "[checks] areas names no area 'nope'"),
    ({"checks": {"budgets": {"slow": 3}}}, "[checks] budgets names 'slow'"),
    ({"checks": {"caps": {"full": -1}}}, "[checks] caps.full is a number of seconds"),
    ({"checks": {"failure": "("}}, "[checks] failure is not a regular expression"),
    ({"checks": {"locks": ["Test DB"]}}, "[checks] locks is a list of lock names"),
    ({"ci": {"poll_seconds": 0}}, "[ci] poll_seconds is a number above 0"),
])
def test_the_settings_refuse_what_this_version_cant_run(config, table, message):
    with pytest.raises(cli.ColonyError, match=__import__("re").escape(message)):
        checks.validate({**config, **table})
    checks.validate(config)  # the defaults pass: no [checks] or [ci] table at all


def test_the_command_line_routes_check_and_ci_and_the_old_settings_keep_their_meaning(config):
    parser = cli.build_parser()
    watch = parser.parse_args(["check", "watch", "fast-1", "--until-failure"])
    assert watch.run is checks.check_watch and watch.run_id == "fast-1"
    assert parser.parse_args(["check", "status"]).run is checks.check_status
    assert parser.parse_args(["ci", "origin/main", "--no-post"]).run is checks.run_ci
    assert parser.parse_args(["fast-check", "--full"]).run is checks.run_fast_check
    assert parser.parse_args(["batch", "--name", "x", "--card", "1=a", "--full"]).full is True
    # A config with no [checks] related keeps the areas scope, the way Colony always checked.
    assert checks.settings(config)["scope"] == "areas"
    assert checks.settings({**config, "checks": {"related": "pytest {tests}"}})["scope"] == "related"


@pytest.mark.parametrize("folder", ["inside", ".worktrees"])
def test_a_commits_check_worktree_inside_the_repo_stays_out_of_git_status(repo, config, folder, monkeypatch):
    """Regression (audit, Job B finding 3): `colony check run --ref` made its worktree with plain git, so a worktrees
    folder inside the repo showed in the main checkout's `git status`, and a check on the same commit was no longer
    reused there. It goes through folders.worktree_arguments, which keeps the folder out, given in full or relative
    to the repo."""
    monkeypatch.chdir(repo)
    config["project"]["worktrees"] = str(repo / folder) if folder == "inside" else folder
    path = checks.ref_worktree(config, repo, git(repo, "rev-parse", "HEAD"))
    assert (repo / path).is_dir() and (repo / path).parent.resolve() == (repo / folder).resolve()
    assert git(repo, "status", "--porcelain") == ""


# A bug card's reproduction: the builder's own command, recorded by the code it ran on


def repro_args(command=None, **values):
    """The args the parser makes for `colony check reproduce`."""
    return Namespace(**{"reproduce_command": command, "at": None, "card": None, **values})


@pytest.fixture
def bug_card(card, monkeypatch):
    """The card fixture's branch builder-1/7 for a bug card whose `Reproduce:` line names `test -f src/fixed.txt`, a
    command that fails until the fix adds that file. Each `gh issue view` reads the card."""
    monkeypatch.setattr(wait, "gh", lambda *args, **kwargs: json.dumps(
        {"title": "builder-1: fix: the week never drafts",
         "body": "Report: \"it never finishes\"\nReproduce: `test -f src/fixed.txt`, exit 1"}))
    return card


def test_a_reproduction_is_recorded_with_the_code_it_ran_on_and_its_last_lines(bug_card, config, capsys):
    head = git(bug_card, "rev-parse", "HEAD")
    assert checks.check_reproduce(config, repro_args("echo drafting; echo stuck; test -f src/fixed.txt")) == 0
    out = capsys.readouterr().out
    assert "drafting\nstuck\n" in out  # its output shows as it comes
    assert "reproduction: exit 1 on " + head[:7] + ", recorded for #7" in out
    # The typed command differs from the card's line, which is said and never refused.
    assert "#7's Reproduce: line is \"`test -f src/fixed.txt`, exit 1\", and you ran" in out
    [run] = checks.reproductions(config, 7)
    assert (run["command"], run["commit"], run["dirty"], run["exit"], run["result"], run["matches"]) == \
        ("echo drafting; echo stuck; test -f src/fixed.txt", head, False, 1, "fail", False)
    assert run["tree"] == git(bug_card, "rev-parse", "HEAD^{tree}") and run["tail"] == "drafting\nstuck"
    assert run["at"] > 0 and "seconds" in run
    # It is kept in the checks ledger, so `colony check status` shows it beside the checks of this code.
    checks.check_status(config, Namespace(run_id=None, limit=8))
    assert "reproduction failed at" in capsys.readouterr().out


def test_a_reproduction_on_uncommitted_changes_is_recorded_as_dirty(bug_card, config):
    (bug_card / "src" / "fixed.txt").write_text("x\n")
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt"))
    [run] = checks.reproductions(config, 7)
    assert (run["exit"], run["dirty"], run["matches"]) == (0, True, True)


def test_a_reproduction_that_leaves_a_process_holding_its_output_ends_with_the_command(bug_card, config, capsys):
    started = time.monotonic()
    checks.check_reproduce(config, repro_args("sleep 20 & echo started; test -f src/fixed.txt"))
    assert time.monotonic() - started < checks.LEFT_BEHIND + 8  # never the 20 s of the process it left behind
    [run] = checks.reproductions(config, 7)
    assert (run["exit"], run["tail"]) == (1, "started") and "started\n" in capsys.readouterr().out


def test_a_reproduction_on_another_commit_runs_in_a_worktree_that_goes_away(bug_card, config, capsys):
    """The pre-fix run never touches the builder's checkout: it runs in a detached worktree of the commit, after the
    project's install, and the worktree goes away after."""
    commit(bug_card, {"src/fixed.txt": "x\n"}, "the fix")
    base = git(bug_card, "rev-parse", "main")
    config["project"]["install"] = "echo installed > installed.txt"
    checks.check_reproduce(config, repro_args("test -f installed.txt && test -f src/fixed.txt", at="main"))
    out = capsys.readouterr().out
    assert f"reproducing on main at {base[:7]}" in out and "$ echo installed" in out
    [run] = checks.reproductions(config, 7)
    assert (run["commit"], run["exit"], run["dirty"]) == (base, 1, False)  # read before the install wrote a file
    assert git(bug_card, "status", "--porcelain") == "" and git(bug_card, "rev-parse", "--abbrev-ref", "HEAD") == \
        "builder-1/7"
    assert len(git(bug_card, "worktree", "list").splitlines()) == 1


def test_colony_never_runs_the_cards_own_reproduce_line(card, config, monkeypatch, tmp_path):
    """A card's body is anyone's to edit on GitHub: Colony runs only the command the builder typed."""
    planted = tmp_path / "planted.txt"
    monkeypatch.setattr(wait, "gh", lambda *a, **k: json.dumps(
        {"title": "fix: x", "body": f"Reproduce: `touch {planted}`"}))
    checks.check_reproduce(config, repro_args("true"))
    checks.check_reproduce(config, repro_args())
    assert not planted.exists()


def test_a_card_that_cant_be_read_still_records_the_run(card, config, monkeypatch, capsys):
    def gh(*args, **kwargs):
        raise wait.GhError("HTTP 502")
    monkeypatch.setattr(wait, "gh", gh)
    checks.check_reproduce(config, repro_args("true"))
    assert "#7 could not be read, so the command is not compared" in capsys.readouterr().out
    assert checks.reproductions(config, 7)[0]["matches"] is None


def test_a_reproduction_needs_a_card(repo, config, monkeypatch):
    monkeypatch.chdir(repo)
    with pytest.raises(cli.ColonyError, match="name the card"):
        checks.check_reproduce(config, repro_args("true"))
    parser = cli.build_parser()
    parsed = parser.parse_args(["check", "reproduce", "pytest -k week", "--at", "origin/main", "--card", "9"])
    assert parsed.run is checks.check_reproduce
    assert (parsed.command, parsed.reproduce_command, parsed.at, parsed.card) == \
        ("check", "pytest -k week", "origin/main", 9)


def test_the_verdict_with_no_command_prints_inside_claude_code_not_the_briefing(bug_card, config, capsys,
                                                                                  monkeypatch):
    """Trial 2026-12-17: a reviewer inside Claude Code ran `colony check reproduce --card 7 --at <head>`; the left-out
    command set the subcommand's name to None, so cli.main read a bare `colony` and printed the briefing, and the
    reviewer reported no verdict. Claude Code sets $CLAUDECODE and its session id for each command it runs."""
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv(cli.CLAUDE_SESSION_ENV, "0d6c-review")
    monkeypatch.setattr(cli, "load_config", lambda path=None: config)
    monkeypatch.setattr(cli, "here", lambda args: pytest.fail("the briefing ran instead of the check"))
    assert cli.main(["check", "reproduce", "--card", "7", "--at", "HEAD"]) == 0
    assert "#7 at HEAD: no reproduction recorded" in capsys.readouterr().out


def test_an_owner_reproduces_a_bug_with_no_card_on_its_own_branch_and_the_pull_request_lists_it(card, config,
                                                                                                capsys, monkeypatch):
    """The session that owns a bug needs no card to start, and still reproduces it first: the runs are kept under its
    branch, and a batch of that cardless branch lists the verdict as it lists a bug card's."""
    monkeypatch.setattr(wait, "gh", lambda *args, **kwargs: pytest.fail("no card to read"))
    git(card, "checkout", "-q", "-b", "ana-main-lead/week", "main")
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt"))
    assert "recorded for `ana-main-lead/week`; at this head: still failing" in capsys.readouterr().out
    commit(card, {"src/fixed.txt": "x\n"}, "the fix")
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt"))
    assert [run["exit"] for run in checks.reproductions(config, "ana-main-lead/week")] == [1, 0]
    [line] = checks.reproduction_lines(config, card, {"ana-main-lead/week": "ana-main-lead/week"})
    assert line.startswith("- `ana-main-lead/week`: reproduced and fixed: failed at ")
    assert checks.reproduction_lines(config, card, {"builder-1/typo": "builder-1/typo"}) == []  # no runs, no line
    # The verdict rules hold for cardless work too: a failure on a commit the fix no longer descends from proves nothing.
    git(card, "checkout", "-q", "-b", "ana-main-lead/other", "main")
    commit(card, {"src/other.txt": "x\n"}, "a first try, dropped later")
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt"))
    git(card, "reset", "-q", "--hard", "main")
    commit(card, {"src/fixed.txt": "x\n"}, "the fix, on a fresh start")
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt"))
    [line] = checks.reproduction_lines(config, card, {"ana-main-lead/other": "ana-main-lead/other"})
    assert line.startswith("- `ana-main-lead/other`: not reproduced: passes, never seen failing")
    git(card, "checkout", "-q", "main")
    with pytest.raises(cli.ColonyError, match="or on your own branch, never main"):
        checks.check_reproduce(config, repro_args("true"))


def repro_run(tree, exit, command="pytest -k week", dirty=False, commit="", matches=True, at=None):
    """One reproduction record, as the ledger keeps it; `at` counts up from the order the records are made."""
    repro_run.at = at if at is not None else getattr(repro_run, "at", 0) + 1
    return {"kind": "reproduce", "card": 7, "command": command, "tree": tree, "commit": commit or tree * 7,
            "dirty": dirty, "exit": exit, "matches": matches, "at": repro_run.at}


def test_the_verdict_counts_a_pass_at_the_head_only_after_a_recorded_failure():
    before = lambda commit: commit == "bbbbbbb"  # noqa: E731 - b is an ancestor of the head h, o is not
    verdict = lambda runs: checks.repro_verdict(runs, "h", before)[0]  # noqa: E731
    assert verdict([repro_run("b", 1), repro_run("h", 0)]) == checks.REPRODUCED == "reproduced and fixed"
    # A pass with no recorded fail before it is not reproduced, never fixed.
    assert verdict([repro_run("h", 0)]) == checks.NEVER_FAILED
    assert checks.NEVER_FAILED.startswith("not reproduced")
    assert verdict([repro_run("b", 1), repro_run("h", 1)]) == checks.STILL_FAILING
    assert verdict([]) == checks.UNRECORDED == "no reproduction recorded"
    # Dirty runs never count, either way.
    assert verdict([repro_run("b", 1, dirty=True), repro_run("h", 0)]) == checks.NEVER_FAILED
    assert checks.repro_verdict([repro_run("h", 0, dirty=True)], "h", before)[:2] == \
        (checks.UNRECORDED, "it ran only on uncommitted changes, which never count")
    # The failure is of the same command; a run on older code says what the head lacks.
    assert verdict([repro_run("b", 1, command="false"), repro_run("h", 0)]) == checks.NEVER_FAILED
    assert checks.repro_verdict([repro_run("b", 1)], "h", before)[:2] == \
        (checks.UNRECORDED, "its last run was on bbbbbbb, not the head's code")
    # The newest run on the head's code decides.
    assert verdict([repro_run("b", 1), repro_run("h", 0), repro_run("h", 1)]) == checks.STILL_FAILING
    # Review of 0.20.0: a failure after the pass, on another branch, or with no ancestry to place it, proves nothing.
    assert verdict([repro_run("h", 0), repro_run("b", 1)]) == checks.NEVER_FAILED
    assert verdict([repro_run("o", 1), repro_run("h", 0)]) == checks.NEVER_FAILED
    assert checks.repro_verdict([repro_run("b", 1), repro_run("h", 0)], "h")[0] == checks.NEVER_FAILED
    # A command that is not the card's Reproduce: line earns at most evidence incomplete, never the headline.
    verdict_, why, command = checks.repro_verdict([repro_run("b", 1), repro_run("h", 0, matches=False)], "h", before)
    assert (verdict_, command) == (checks.INCOMPLETE, "pytest -k week") and not verdict_.startswith(checks.REPRODUCED)
    assert why.startswith("failed at bbbbbbb, passes at hhhhhhh, but `pytest -k week` is not the card's Reproduce:")


def test_a_fail_before_the_fix_and_a_pass_after_read_as_reproduced_and_fixed(bug_card, config, capsys):
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt", at="main"))
    assert "at this head: still failing" in capsys.readouterr().out  # main and the branch hold the same code yet
    commit(bug_card, {"src/fixed.txt": "x\n"}, "the fix")
    checks.check_reproduce(config, repro_args())
    assert "#7 at HEAD: no reproduction recorded: its last run was on" in capsys.readouterr().out
    checks.check_reproduce(config, repro_args("test -f src/fixed.txt"))
    head, base = git(bug_card, "rev-parse", "--short=7", "HEAD"), git(bug_card, "rev-parse", "--short=7", "main")
    assert f"at this head: reproduced and fixed: failed at {base}, passes at {head}" in capsys.readouterr().out
    # Judged at another head, such as the base, the same runs say it still fails there.
    checks.check_reproduce(config, repro_args(at="main"))
    assert "#7 at main: still failing" in capsys.readouterr().out


def test_the_pull_request_lists_each_bug_card_with_its_verdict(repo, config, monkeypatch):
    """The person reads in the pull request which fixes were seen failing before and passing after; a card that is
    not a bug card, and cardless work, get no line, and a batch with no bug card gets no section."""
    issues = {"11": {"title": "builder-1: fix: the week never drafts"}, "12": {"title": "bug: the export"},
              "13": {"title": "builder-1: the menu"}, "14": {"title": "builder-2: x", "body": "Kind: bug"}}
    monkeypatch.setattr(wait, "gh", lambda *args, **kwargs: json.dumps(issues[args[2]]))
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "12=card/b", "13=card/c", "14=card/a",
                                                 "builder-1/typo"))
    b.state["rounds"] = []
    monkeypatch.setattr(batch, "removed_tests", lambda b: [])
    monkeypatch.setattr(batch, "card_stats", lambda b: "")
    tree = lambda ref: git(repo, "rev-parse", f"{ref}^{{tree}}")  # noqa: E731
    short = lambda ref: git(repo, "rev-parse", "--short=7", ref)  # noqa: E731
    for card_, ref, exit_ in (("11", "main", 1), ("11", "card/a", 0), ("12", "card/b", 0)):
        checks.record(checks.colony_home(config), f"{card_}-{ref}", {
            "kind": "reproduce", "card": int(card_), "command": "pytest -k week", "commit": git(repo, "rev-parse", ref),
            "tree": tree(ref), "dirty": False, "exit": exit_, "matches": True})
    body = batch.pr_body(b)
    assert body.split("## Bug cards\n", 1)[1].split("\n\n")[0].splitlines()[1:] == [
        f"- #11, from `card/a`: reproduced and fixed: failed at {short('main')}, passes at {short('card/a')}, "
        "`pytest -k week`",
        f"- #12, from `card/b`: not reproduced: passes, never seen failing: passes at {short('card/b')} with no "
        "recorded failure before the fix, `pytest -k week`",
        "- #14, from `card/a`: no reproduction recorded: no `colony check reproduce` run"]
    b = batch.Batch.from_args(config, batch_args(repo, "13=card/c"))
    b.state["rounds"] = []
    assert "## Bug cards" not in batch.pr_body(b)


def test_the_pull_requests_reproduction_lines_read_each_card_side_by_side_and_keep_their_order(monkeypatch, tmp_path):
    """Trial c-bunchb-1: each round read its six cards' issues one after the other, about 2.5 s a round; they go side
    by side now, and the lines keep the cards' order. In a plain loop the barrier would break."""
    both = threading.Barrier(2, timeout=10)

    def verdict(config, root, n, ref):
        both.wait()
        return f"verdict of {n}"

    monkeypatch.setattr(checks, "card_reproduction", verdict)
    assert checks.reproduction_lines({}, tmp_path, {"12": "b/12", "13": "b/13"}) == [
        "- #12, from `b/12`: verdict of 12", "- #13, from `b/13`: verdict of 13"]
