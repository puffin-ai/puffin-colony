"""Tests for `colony journeys check`: each test writes a small journey map into a temporary repo, breaks one rule,
and reads what the run prints and returns."""
from argparse import Namespace
from pathlib import Path

import pytest

from colony import cli, journeys

TEST = "web/sources-step.test.tsx"
RUNNERS = {"web/**/*.test.tsx": "npx vitest run {path} -t {name}"}

TRUNK = """---
type: journey
---

# First day

The trunk, from the first screen to the planned week.

```toml
journey = "first-day"

[[steps]]
id = "start.enter-email"
name = "Enter email"
user_does = "Types an email"
screen_shows = "Sign in"
branches = ["onboarding.modules"]

[[steps.checks]]
says = "The field takes an email"
runs_as = "maya"
by = "walk"

[[steps]]
id = "onboarding.week"
name = "Your week"

[[steps]]
id = "onboarding.modules"
name = "Modules"
branches = ["onboarding.week"]
```
"""

BRANCH = f"""# Berkeley student

```toml
journey = "berkeley-student"
leaves_at = "onboarding.modules"
returns_to = "onboarding.week"
gate = "warn"

[[steps]]
id = "student.berkeley.sources"
name = "Sources step"
status = "built"
route = "/student"
start_as = "maya-at-sources"
files = ["web/sources-step.tsx"]
branches = ["student.berkeley.calendar"]
uses = []

[[steps.checks]]
says = "The card's title reads Bring UC Berkeley into your week"
runs_as = "maya"
by = "{TEST}::shows the title"

[[steps]]
id = "student.berkeley.calendar"
name = "Your academic calendar"
status = "planned"
```
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo whose map holds the trunk and the Berkeley branch, and the test file the branch's check names."""
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    write(tmp_path, {"journeys/first-day.md": TRUNK, "journeys/student/berkeley.md": BRANCH, TEST: "test()\n"})
    return tmp_path


def write(root: Path, files: dict) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def run(capsys, **table) -> tuple[int, str]:
    """One `colony journeys check` run under `[journeys]` = `table`, with its exit code and what it printed."""
    code = journeys.check({"journeys": {"runners": RUNNERS, **table}}, Namespace())
    return code, capsys.readouterr().out


def broken(repo: Path, page: str, old: str, new: str) -> None:
    """Change one page of the map, `old` to `new`."""
    text = (repo / page).read_text()
    assert old in text
    (repo / page).write_text(text.replace(old, new, 1))


def test_the_reader_reads_journeys_steps_branches_and_checks(repo):
    found, problems = journeys.read_map(repo, journeys.read_settings({"journeys": {"runners": RUNNERS}}))
    assert problems == []
    trunk, branch = (next(j for j in found if j.name == name) for name in ("first-day", "berkeley-student"))
    assert (trunk.is_branch, branch.is_branch) == (False, True)
    assert (branch.leaves_at, branch.returns_to, branch.gate) == ("onboarding.modules", "onboarding.week", "warn")
    assert trunk.gate == "block"
    sources = branch.steps[0]
    assert (sources.path, sources.route, sources.start_as, sources.files) == (
        "journeys/student/berkeley.md", "/student", "maya-at-sources", ["web/sources-step.tsx"])
    assert sources.checks[0].test_path == TEST and sources.checks[0].runs_as == "maya"
    assert branch.steps[1].status == "planned"
    assert TRUNK.splitlines()[trunk.steps[1].line - 1] == "[[steps]]"  # a step's line is its [[steps]] row


def test_the_order_follows_the_branches_and_keeps_unreached_steps_last(repo):
    found, _ = journeys.read_map(repo, journeys.Settings(runners=RUNNERS))
    trunk = next(j for j in found if j.name == "first-day")
    assert [s.id for s in trunk.steps] == ["start.enter-email", "onboarding.week", "onboarding.modules"]
    assert [s.id for s in trunk.order()] == ["start.enter-email", "onboarding.modules", "onboarding.week"]
    lone = journeys.Journey("lone", "x.md", 1, steps=[journeys.Step("a", "lone", "x.md", 2),
                                                      journeys.Step("b", "lone", "x.md", 3)])
    assert [s.id for s in lone.order()] == ["a", "b"]


def test_a_good_map_passes(repo, capsys):
    code, out = run(capsys)
    assert code == 0
    assert "journeys check: 2 journey(s) and 5 step(s) under journeys/ clean" in out


def test_a_duplicate_id_fails_naming_both_places(repo, capsys):
    broken(repo, "journeys/student/berkeley.md", 'id = "student.berkeley.calendar"', 'id = "onboarding.week"')
    code, out = run(capsys)
    assert code == 1
    assert "journeys/student/berkeley.md:" in out and ": onboarding.week: a duplicate id; the first is at " \
                                                     "journeys/first-day.md:" in out


@pytest.mark.parametrize("old,new,named", [
    ('branches = ["student.berkeley.calendar"]', 'branches = ["student.berkeley.calnet"]',
     "student.berkeley.sources: branches names 'student.berkeley.calnet', a step the map lacks"),
    ("uses = []", 'uses = ["settings.appearance"]',
     "student.berkeley.sources: uses names 'settings.appearance', a step the map lacks"),
    ('leaves_at = "onboarding.modules"', 'leaves_at = "onboarding.mods"',
     "berkeley-student: leaves_at names 'onboarding.mods', a step the map lacks"),
    ('returns_to = "onboarding.week"', 'returns_to = "calendar.week"',
     "berkeley-student: returns_to names 'calendar.week', a step the map lacks"),
])
def test_an_id_the_map_lacks_fails(repo, capsys, old, new, named):
    broken(repo, "journeys/student/berkeley.md", old, new)
    code, out = run(capsys)
    assert code == 1
    assert "journeys/student/berkeley.md:" in out and named in out


def test_a_new_step_reusing_a_retired_id_fails(repo, capsys):
    broken(repo, "journeys/first-day.md", 'name = "Your week"', 'name = "Your week"\nstatus = "retired"')
    broken(repo, "journeys/student/berkeley.md", 'id = "student.berkeley.calendar"', 'id = "onboarding.week"')
    code, out = run(capsys)
    assert code == 1
    assert "journeys/student/berkeley.md:" in out
    assert "onboarding.week: reuses the retired id of the step at journeys/first-day.md:" in out


def test_a_by_that_is_no_file_fails(repo, capsys):
    (repo / TEST).unlink()
    code, out = run(capsys)
    assert code == 1
    assert f"student.berkeley.sources: a check's by names {TEST}, no file" in out


def test_a_by_no_runner_matches_fails(repo, capsys):
    code, out = run(capsys, runners={"api/**/*.py": "pytest {path}"})
    assert code == 1
    assert f"student.berkeley.sources: a check's by names {TEST}, which no [journeys.runners] glob matches" in out


def test_a_block_that_does_not_read_or_a_bad_field_fails(repo, capsys):
    broken(repo, "journeys/first-day.md", 'name = "Modules"', 'name = "Modules\nstatus = "done"\nshot = "yes"')
    code, out = run(capsys)
    assert code == 1 and "journeys/first-day.md:30: map: the toml block does not read" in out
    broken(repo, "journeys/first-day.md", 'name = "Modules\nstatus = "done"', 'name = "Modules"\nstatus = "done"')
    code, out = run(capsys)
    assert "onboarding.modules: status must be built, planned, retired, not 'done'" in out
    assert "onboarding.modules: shot must be a bool" in out


def test_the_settings_refuse_an_unknown_key():
    with pytest.raises(cli.ColonyError, match="no key 'folder'"):
        journeys.read_settings({"journeys": {"folder": "maps"}})
    assert journeys.read_settings({}).dir == "journeys"


def test_the_command_is_wired():
    args = cli.build_parser().parse_args(["journeys", "check"])
    assert args.run is journeys.check


# A card's Steps: line

MAPPED = {"journeys": {"dir": "journeys", "runners": RUNNERS}, "project": {"repo": "example/demo"}}


def test_a_steps_line_names_ids_or_none():
    assert journeys.steps_named("Folders: web/\nSteps: student.berkeley.sources, `onboarding.week`\n") == [
        "student.berkeley.sources", "onboarding.week"]
    assert journeys.steps_named("Steps: none") == []
    assert journeys.steps_named("Folders: web/") is None


def test_a_step_changes_through_its_files_or_a_step_it_uses(repo):
    broken(repo, "journeys/first-day.md", 'name = "Modules"', 'name = "Modules"\nuses = ["student.berkeley.sources"]')
    broken(repo, "journeys/first-day.md", 'name = "Your week"', 'name = "Your week"\nuses = ["onboarding.modules"]')
    found = journeys.load(MAPPED)
    assert [s.id for s in journeys.changed_steps(found, ["web/sources-step.tsx"])] == [
        "onboarding.week", "onboarding.modules", "student.berkeley.sources"]
    assert journeys.changes(found, ["web/sources-step.tsx"])["onboarding.week"] == "uses onboarding.modules, which changed"
    assert journeys.changed_steps(found, ["docs/guide.md"]) == []


def test_card_new_and_take_refuse_an_id_the_map_lacks_naming_the_closest(repo):
    with pytest.raises(cli.ColonyError, match=r"#9's Steps: line: 'student.berkeley.source' is no step of the map; "
                                              r"the closest: student.berkeley.sources"):
        journeys.refuse_unknown(MAPPED, "Folders: web/\nSteps: student.berkeley.source", "#9")
    journeys.refuse_unknown(MAPPED, "Folders: web/\nSteps: student.berkeley.sources")
    journeys.refuse_unknown(MAPPED, "Folders: web/\nSteps: none")
    # A project with no [journeys] dir, and a card for another repo, go unchecked.
    journeys.refuse_unknown({"project": {"repo": "example/demo"}}, "Folders: web/\nSteps: nothing.here")
    journeys.refuse_unknown(MAPPED, "Repo: example/other\nFolders: web/\nSteps: nothing.here")


def test_card_new_offers_the_steps_its_paths_draw_when_it_names_none(repo):
    assert journeys.offer_line(MAPPED, "Folders: web/") == (
        "note: the card has no Steps: line, and its paths draw these steps: student.berkeley.sources. Add "
        "`Steps: student.berkeley.sources` with the ones it changes, or `Steps: none`")
    assert journeys.offer_line(MAPPED, "Folders: .colony/\nFiles: web/sources-step.tsx").startswith("note: ")
    assert journeys.offer_line(MAPPED, "Folders: web/\nSteps: none") == ""
    assert journeys.offer_line(MAPPED, "Folders: api/") == ""


def test_card_new_runs_the_steps_checks(repo, monkeypatch):
    from colony import cycle, tidy

    monkeypatch.setattr(tidy, "make_card", lambda *args, **kwargs: 21)
    monkeypatch.setattr(cycle, "derived_prediction", lambda config, size: "")
    monkeypatch.setattr(cycle, "calibration_line", lambda *args: "")
    config = {**MAPPED, "features": {}, "project": {"repo": "example/demo", "mode": "startup"}}
    with pytest.raises(cli.ColonyError, match="'onboarding.wek' is no step"):
        tidy.new_card(config, "a card", "Folders: web/\nSteps: onboarding.wek", "S", "ana-lead", issues=[])
    number, lines = tidy.new_card(config, "a card", "Folders: web/", "S", "ana-lead", issues=[])
    assert number == 21 and any("its paths draw these steps: student.berkeley.sources" in line for line in lines)
