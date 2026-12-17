"""Proposed acceptance tests for 6141806. No real project, network, or accounts."""
from shutil import which

import pytest

from colony import checks, journeys
from test_journeys import TEST, RUN_CONFIG, berkeley, commit, git, repo, tracked


@pytest.fixture
def example(tracked, monkeypatch):
    if not which("node"):
        pytest.skip("requires Node with node:test")
    root = tracked
    assert not git(root, "remote")
    monkeypatch.setattr(journeys, "runs_folder", lambda config: root / "colony-home")
    config = {**RUN_CONFIG, "journeys": {"dir": "journeys", "runners": {
        "web/**/*.test.cjs": "node --test --test-name-pattern={name} {path}"
    }}}
    page = "journeys/student/berkeley.md"
    path = TEST.replace("tsx", "cjs")
    code = """const test = require('node:test');
test('shows the title', () => {
  if (require('fs').readFileSync('web/sources-step.tsx', 'utf8') !== 'correct')
    throw Error('wrong title')
});"""
    commit(root, {page: (root / page).read_text().replace(TEST, path), path: code,
                  "web/sources-step.tsx": "wrong"}, "broken title on main")
    return root, config, path


def status(root, config):
    rows = journeys.rows(config, root, journeys.load(config, root))
    return next(r["colour"] for _, steps in rows for r in steps if r["id"] == "student.berkeley.sources")


def test_skipping_the_only_test_cannot_verify_the_step(example):
    root, config, path = example
    commit(root, {path: (root / path).read_text().replace("test('shows", "test.skip('shows")}, "skip")
    journeys.run_checks(config, root, [berkeley(root)])
    assert status(root, config) != "verified"


def test_unmerged_branch_pass_does_not_verify_main(example):
    root, config, _ = example
    git(root, "switch", "-c", "feature")
    commit(root, {"web/sources-step.tsx": "correct"}, "fixed on feature only")
    journeys.run_checks(config, root, [berkeley(root)])
    assert status(root, config) == "verified"
    git(root, "switch", "main")
    inherited = status(root, config)
    journeys.run_checks(config, root, [berkeley(root)])
    assert status(root, config) == "failing"
    assert inherited != "verified"


def test_a_later_failure_does_not_establish_failure_before_a_fix():
    runs = [
        dict(command="test", exit=0, tree="new", commit="first", dirty=False, at=1),
        dict(command="test", exit=1, tree="old", commit="second", dirty=False, at=2),
    ]
    assert checks.repro_verdict(runs, "new")[0] != checks.REPRODUCED
