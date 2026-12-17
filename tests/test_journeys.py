"""Tests for `colony journeys check`: each test writes a small journey map into a temporary repo, breaks one rule,
and reads what the run prints and returns."""
import json
import os
from argparse import Namespace
from pathlib import Path

import pytest

from colony import checks, cli, journeys, portable
from test_batch import commit, git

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
    write(tmp_path, {"journeys/first-day.md": TRUNK, "journeys/student/berkeley.md": BRANCH, TEST: "test('shows the title')\n"})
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


def test_a_fallback_step_follows_the_main_path_that_also_leads_to_it_and_a_loop_back_orders_nothing():
    """The dashboard drew Welcome before the waiting screen, and a no-term fallback before the read it falls back
    from: a walk breadth first met each through an early edge, sign-up's or Skip's, before the steps that lead to
    it too. Each step now follows every step that leads to it, and Back, an edge to a step passed, orders nothing."""
    def journey(edges: dict[str, list[str]]) -> journeys.Journey:
        return journeys.Journey("j", "x.md", 1, steps=[journeys.Step(i, "j", "x.md", n, branches=to)
                                                       for n, (i, to) in enumerate(edges.items())])

    trunk = journey({"enter-email": ["enter-code", "sign-up"], "enter-code": ["sign-up", "welcome"],
                     "sign-up": ["enter-email", "welcome", "wait"], "wait": ["admitted"], "admitted": ["welcome"],
                     "welcome": ["connect-calendar"], "connect-calendar": []})
    assert [s.id for s in trunk.order()] == ["enter-email", "enter-code", "sign-up", "wait", "admitted", "welcome",
                                             "connect-calendar"]
    branch = journey({"school": ["sources"], "sources": ["sign-in", "calendar"], "sign-in": ["read", "sources"],
                      "read": ["calendar", "courses"], "calendar": ["courses"], "courses": []})
    assert [s.id for s in branch.order()] == ["school", "sources", "sign-in", "read", "calendar", "courses"]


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


def test_a_by_whose_file_does_not_hold_its_test_name_fails(repo, capsys):
    """A runner can pass a name no test bears, as Puffin's `node --test` counts the file as one passing test, so a
    renamed test would keep its step green."""
    broken(repo, "journeys/student/berkeley.md", "::shows the title", "::shows the titel")
    code, out = run(capsys)
    assert code == 1 and ("journeys/student/berkeley.md:9: student.berkeley.sources: a check's by names the test "
                          f"'shows the titel', which {TEST} does not hold") in out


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


ROUTES = "/student\n/as/[name]\n/dev/flags\n"


def with_routes(repo: Path, printed: str) -> str:
    """A `[journeys] routes` command that prints `printed`, one route per line."""
    write(repo, {"routes.txt": printed})
    return "cat routes.txt"


def test_without_routes_the_check_skips_route_drift_once(repo, capsys):
    code, out = run(capsys)
    assert code == 0
    assert out.count("route drift skipped: [journeys] routes is not set") == 1


@pytest.fixture
def persona_page():
    """A persona page on 127.0.0.1 that signs in and redirects to the app at 127.0.0.1, as Puffin's does; its port."""
    import http.server
    import threading

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Set-Cookie", "session=s; Path=/")
            self.send_header("Location", "http://127.0.0.1:4160/student")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


def test_a_sign_in_link_on_another_host_than_its_persona_page_sends_the_browser_to_fails(repo, capsys,
                                                                                          persona_page):
    code, out = run(capsys, sign_in=f"http://localhost:{persona_page}/as/{{persona}}?to={{route}}")
    assert code == 1
    assert ("[journeys]: sign_in opens localhost but the persona page sends the browser to 127.0.0.1, so the session "
            "cookie never reaches the app: use 127.0.0.1 in sign_in") in out
    code, out = run(capsys, sign_in=f"http://127.0.0.1:{persona_page}/as/{{persona}}?to={{route}}")
    assert (code, "sign_in" in out) == (0, False)


def test_a_sign_in_link_on_another_host_than_the_app_is_refused_and_an_unanswered_one_is_skipped(repo, capsys):
    with pytest.raises(cli.ColonyError, match="sign_in opens localhost but the app is at 127.0.0.1"):
        journeys.read_settings({"journeys": {"sign_in": SIGN_IN, "app": "http://127.0.0.1:4160"}})
    assert journeys.read_settings({"journeys": {"sign_in": SIGN_IN, "app": "http://localhost:4160"}}).app
    code, out = run(capsys, sign_in="http://127.0.0.1:1/as/{persona}?to={route}")
    assert code == 0 and "sign-in host check skipped: http://127.0.0.1:1/as/maya-at-sources?to=/student did not " \
                         "answer" in out
    # A skipped check never reads as a clean pass (the 0.20.0 trial: the local server was down, and it said clean).
    assert out.splitlines()[-1].endswith("but not clean: the sign-in host check skipped") and " clean\n" not in out


def test_a_route_no_step_covers_and_no_unmapped_entry_names_fails(repo, capsys):
    code, out = run(capsys, routes=with_routes(repo, ROUTES))
    assert code == 1
    assert "journeys/: /as/[name]: the app has this route and no step's route covers it" in out
    assert "journeys/: /dev/flags: the app has this route" in out
    assert "/student:" not in out  # the sources step's route covers it


def test_an_unmapped_entry_and_a_step_route_of_the_patterns_shape_cover_their_routes(repo, capsys):
    broken(repo, "journeys/first-day.md", 'name = "Your week"', 'name = "Your week"\nroute = "/as/maya?to=/week"')
    write(repo, {"journeys/unmapped.md": '# Unmapped\n\n```toml\n'
                                         'unmapped = [{ route = "/dev/flags", why = "a developer page" }]\n```\n'})
    code, out = run(capsys, routes=with_routes(repo, ROUTES))
    assert code == 0, out
    assert "journeys check: 2 journey(s) and 5 step(s) under journeys/ clean" in out


def test_an_unmapped_list_in_a_journeys_own_block_counts(repo, capsys):
    broken(repo, "journeys/first-day.md", 'journey = "first-day"',
           'journey = "first-day"\nunmapped = [{ route = "/as/[name]", why = "the persona page" }, '
           '{ route = "/dev/flags", why = "a developer page" }]')
    code, out = run(capsys, routes=with_routes(repo, ROUTES))
    assert code == 0, out


def test_an_unmapped_entry_without_its_why_fails(repo, capsys):
    write(repo, {"journeys/unmapped.md": '```toml\nunmapped = [{ route = "/dev/flags" }]\n```\n'})
    code, out = run(capsys, routes=with_routes(repo, ROUTES))
    assert code == 1
    assert "journeys/unmapped.md:2: /dev/flags: an unmapped entry needs a `route` and its `why`" in out


def test_a_built_step_route_the_command_no_longer_prints_fails(repo, capsys):
    code, out = run(capsys, routes=with_routes(repo, "/calendar\n"))
    assert code == 1
    assert "journeys/student/berkeley.md:" in out
    assert "student.berkeley.sources: route /student is no route [journeys] routes prints" in out


def test_a_planned_steps_route_the_command_does_not_print_passes(repo, capsys):
    broken(repo, "journeys/student/berkeley.md", 'status = "planned"', 'status = "planned"\nroute = "/student/term"')
    code, out = run(capsys, routes=with_routes(repo, "/student\n"))
    assert code == 0, out


@pytest.mark.parametrize("pattern,route,same", [
    ("/as/[name]", "/as/maya", True),
    ("/as/[name]", "/as", False),
    ("/student", "/student?view=setup&step=sources", True),
    ("/student", "/student/term", False),
    ("/docs/[...slug]", "/docs/a/b", True),
    ("/docs/[...slug]", "/docs", False),
    ("/docs/[[...slug]]", "/docs", True),
    ("/", "/", True),
])
def test_a_route_pattern_covers_a_route_of_its_shape(pattern, route, same):
    assert journeys.covers(pattern, route) is same
    assert journeys.covers(route, pattern) is same


def test_a_routes_command_that_fails_stops_the_check(repo, capsys):
    with pytest.raises(cli.ColonyError, match="routes failed, exit 3"):
        run(capsys, routes="exit 3")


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


# Running the checks and the steps' states

NAME = "card 3137 each card shows its setup state, \"Incomplete\" when it's half done"
# The runner reports the named test as passed in TAP, as Colony reads each test's own result (journeys.test_results).
LOGGED = {"web/**/*.test.tsx": "printf '%s\\n' {name} >> ran.txt && test ! -e {path}.fail && printf 'ok 1 - %s\\n' {name}"}
RUN_CONFIG = {"journeys": {"dir": "journeys", "runners": LOGGED}, "project": {"repo": "example/demo", "name": "demo"}}


@pytest.fixture
def tracked(repo, monkeypatch):
    """The map's repo as a git repo with one commit, whose runner logs each name it runs to ran.txt and fails a test
    file with a `.fail` file beside it."""
    for key, value in {"GIT_CONFIG_GLOBAL": str(repo / ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, {".gitignore": "ran.txt\n*.fail\n.gitconfig\ncolony-home/\n"}, "the map")
    return repo


def berkeley(repo: Path) -> journeys.Step:
    return next(s for j in journeys.load(RUN_CONFIG, repo) for s in j.steps if s.id == "student.berkeley.sources")


def test_a_runner_command_takes_a_name_with_spaces_and_quotes_as_one_word(tracked):
    import shlex

    command = journeys.fill("cd web && run {path} -t {name}", "web/a b.test.tsx", NAME)
    assert shlex.split(command)[-3:] == ["web/a b.test.tsx", "-t", NAME]
    broken(tracked, "journeys/student/berkeley.md", "::shows the title", "::" + NAME.replace('"', '\\"'))
    (tracked / TEST).write_text(f"test(`{NAME}`)\n")
    results = journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    assert (tracked / "ran.txt").read_text().splitlines() == [NAME]
    assert [entry["result"] for entry in results.values()] == ["pass"]


def test_a_name_is_quoted_for_the_shell_windows_runs_a_command_in(monkeypatch):
    from colony import portable

    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "git_bash", lambda: "C:/Program Files/Git/bin/bash.exe")
    assert portable.quote("it's here") == "'it'\"'\"'s here'"  # Git's bash reads POSIX quoting
    monkeypatch.setattr(portable, "git_bash", lambda: None)
    assert portable.quote('a "b" c') == '"a \\"b\\" c"'  # cmd.exe's


def test_a_run_records_a_test_name_its_file_lacks_as_failed_without_running_it(tracked, capsys):
    broken(tracked, "journeys/student/berkeley.md", "::shows the title", "::shows the titel")
    results = journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    assert results[f"{TEST}::shows the titel"]["result"] == "fail" and not (tracked / "ran.txt").exists()
    assert capsys.readouterr().out == ("journeys run: the checkout holds uncommitted changes, so these runs count as "
                                       "no step's evidence\n"  # the map's page was edited, not committed
                                       f"journeys run: fail {TEST}::shows the titel (not run: {TEST} holds no test "
                                       "of that name)\n")


def test_a_runner_without_a_name_runs_a_file_once_for_all_its_checks():
    one, two = "web/x.test.tsx::one", "web/x.test.tsx::two"
    step = journeys.Step("a.b", "j", "p", 1, checks=[journeys.Check("one", by=one), journeys.Check("two", by=two),
                                                     journeys.Check("walked", by="walk")])
    per_name = journeys.commands(journeys.Settings(runners={"web/**": "vitest {path} -t {name}"}), [step])
    assert per_name == {"vitest web/x.test.tsx -t one": [one], "vitest web/x.test.tsx -t two": [two]}
    per_file = journeys.commands(journeys.Settings(runners={"web/**": "vitest {path}"}), [step])
    assert per_file == {"vitest web/x.test.tsx": [one, two]}


def test_a_run_records_each_result_with_its_code_and_keeps_the_last_ten(tracked):
    step = berkeley(tracked)
    for _ in range(11):
        journeys.run_checks(RUN_CONFIG, tracked, [step])
    (tracked / f"{TEST}.fail").write_text("")
    journeys.run_checks(RUN_CONFIG, tracked, [step])
    kept = journeys.read_runs(RUN_CONFIG)[step.checks[0].by]
    assert len(kept) == journeys.RUNS_KEPT and [r["result"] for r in kept[-2:]] == ["pass", "fail"]
    assert kept[-1]["commit"] == git(tracked, "rev-parse", "HEAD") and kept[-1]["tree"]
    assert kept[-1]["at"] >= kept[0]["at"] and Path(kept[-1]["log"]).is_file()


def run_of(result: str, tree: str = "t1", commit_id: str = "c1", dirty: bool = False, **more) -> dict:
    return {"result": result, "tree": tree, "commit": commit_id, "dirty": dirty, "at": 1.0, **more}


BY = "web/x.test.tsx::one"


@pytest.mark.parametrize("runs, status, by, expected", [
    ({}, "planned", BY, "planned"),
    ({}, "built", "", "unobserved"),
    ({}, "built", BY, "unobserved"),
    ({BY: [run_of("pass", dirty=True)]}, "built", BY, "unobserved"),  # a pass on uncommitted changes proves nothing
    ({BY: [run_of("pass", commit_id="old")]}, "built", BY, "stale"),
    ({BY: [run_of("pass", commit_id="old"), run_of("pass", dirty=True)]}, "built", BY, "stale"),
    ({BY: [run_of("pass", "t0"), run_of("blocked", why="the test file web/x.test.tsx is missing")]}, "built", BY,
     "blocked"),
    ({BY: [run_of("fail"), run_of("pass")]}, "built", BY, "intermittent"),
    ({BY: [run_of("fail", "t0"), run_of("pass")]}, "built", BY, "verified"),
    ({BY: [run_of("pass", "t0"), run_of("fail")]}, "built", BY, "failing"),
    ({BY: [run_of("pass"), run_of("fail")]}, "built", BY, "failing"),  # the latest failed: intermittent is no pass
    ({BY: [run_of("pass", "t0"), run_of("fail", "t2", dirty=True)]}, "built", BY, "verified"),
    ({BY: [run_of("pass"), run_of("pass")]}, "built", BY, "verified"),  # a run on disk before `dirty` was recorded
])
def test_a_steps_state_follows_its_checks_clean_runs(runs, status, by, expected):
    step = journeys.Step("a.b", "j", "p", 1, status=status, checks=[journeys.Check("one", by=by)])
    assert journeys.colour(step, runs, lambda commit_id: commit_id != "old") == expected


def test_a_blocked_or_dirty_step_says_why():
    step = journeys.Step("a.b", "j", "p", 1, checks=[journeys.Check("one", by=BY)])
    blocked = {BY: [run_of("blocked", why="no [journeys.runners] glob matches web/x.test.tsx")]}
    assert journeys.verdict(step, blocked, lambda c: True) == (
        "blocked", f"{BY} could not run: no [journeys.runners] glob matches web/x.test.tsx")
    assert journeys.verdict(step, {BY: [run_of("pass", dirty=True)]}, lambda c: True) == (
        "unobserved", f"{BY} ran only on uncommitted changes")


def test_a_step_turns_stale_once_its_files_change_after_its_checks_last_run(tracked):
    def colour() -> str:
        rows = journeys.rows(RUN_CONFIG, tracked, journeys.load(RUN_CONFIG, tracked))
        return next(r["colour"] for _, found in rows for r in found if r["id"] == "student.berkeley.sources")

    assert colour() == "unobserved"
    journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    assert colour() == "verified"
    commit(tracked, {"web/sources-step.tsx": "changed\n"}, "the step's screen")
    assert colour() == "stale"
    (tracked / "web/sources-step.tsx").write_text("changed again, uncommitted\n")
    journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    assert colour() == "stale"  # a pass on uncommitted edits verifies nothing
    commit(tracked, {}, "commit the edit")
    journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    assert colour() == "verified"


def test_only_a_run_on_the_judged_commit_or_an_unchanged_ancestor_counts_and_the_row_names_it(tracked):
    """Review of 0.20.0: a pass on a later or unmerged commit verified the code it was never merged into."""
    def shown() -> dict:
        rows = journeys.rows(RUN_CONFIG, tracked, journeys.load(RUN_CONFIG, tracked))
        return next(r for _, found in rows for r in found if r["id"] == "student.berkeley.sources")

    first = git(tracked, "rev-parse", "HEAD")
    commit(tracked, {"README.md": "unrelated\n"}, "no input of the step")
    second = git(tracked, "rev-parse", "HEAD")
    journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    assert (shown()["colour"], shown()["commit"]) == ("verified", second[:9])
    git(tracked, "checkout", "-q", first)  # the run is on a later commit now
    assert shown()["colour"] == "stale" and shown()["commit"] == ""
    assert "journeys run --steps student.berkeley.sources" in shown()["why"]
    journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])
    git(tracked, "checkout", "-q", "main")
    commit(tracked, {"docs.md": "still unrelated\n"}, "another")
    assert (shown()["colour"], shown()["commit"]) == ("verified", first[:9])  # the newest run that applies
    folder = journeys.runs_folder(RUN_CONFIG)  # another computer's pass on a commit this clone lacks counts for nothing
    by = berkeley(tracked).checks[0].by
    (folder / "runs.json").write_text("{}")
    (folder / "shared.json").write_text(json.dumps({"pc-9": {by: [
        {"result": "pass", "commit": "f" * 40, "tree": "t", "dirty": False, "at": 9e9}]}}))
    assert shown()["colour"] == "stale"


def test_a_batchs_own_reports_leave_its_worktree_clean_for_the_evidence(tracked):
    """A batch writes its round reports into the worktree whose journey checks it runs, so they must not make every
    batch run count as one on uncommitted changes."""
    assert not journeys.dirty_code(tracked)
    (tracked / ".colony" / "reports" / "b1").mkdir(parents=True)
    (tracked / ".colony" / "reports" / "b1" / "review-1.md").write_text("open: 0\n")
    assert not journeys.dirty_code(tracked)
    (tracked / "web" / "sources-step.tsx").write_text("edited\n")
    assert journeys.dirty_code(tracked)


def test_changing_the_test_itself_selects_the_step_and_expires_the_old_pass(tracked):
    found = journeys.load(RUN_CONFIG, tracked)
    step = berkeley(tracked)
    journeys.run_checks(RUN_CONFIG, tracked, [step])
    commit(tracked, {TEST: 'test("shows the title", () => checkTitle())\n'}, "check the real title")
    assert [s.id for s in journeys.changed_steps(found, [TEST])] == [step.id]
    assert journeys.colour(step, journeys.read_runs(RUN_CONFIG), journeys.evidence_rule(tracked, found, step)) == "stale"


def test_a_missing_test_file_or_runner_is_blocked_even_if_the_runner_would_pass(tracked, capsys):
    step = berkeley(tracked)
    (tracked / TEST).unlink()
    commit(tracked, {}, "lose the test")
    result = journeys.run_checks(RUN_CONFIG, tracked, [step])
    assert result[step.checks[0].by] | {"at": 0} == {
        "result": "blocked", "commit": git(tracked, "rev-parse", "HEAD"), "tree": result[step.checks[0].by]["tree"],
        "dirty": False, "at": 0, "log": "", "why": f"the test file {TEST} is missing", "kind": "unit"}
    assert not (tracked / "ran.txt").exists()
    assert capsys.readouterr().out == (f"journeys run: blocked {step.checks[0].by} (not run: the test file {TEST} is "
                                       "missing)\n")
    git(tracked, "checkout", "-q", "HEAD~1", "--", TEST)
    commit(tracked, {}, "the test is back")
    no_runner = {**RUN_CONFIG, "journeys": {**RUN_CONFIG["journeys"], "runners": {"api/**": "pytest {path}"}}}
    result = journeys.run_checks(no_runner, tracked, [step])
    assert result[step.checks[0].by]["why"] == f"no [journeys.runners] glob matches {TEST}"
    rows = journeys.rows(RUN_CONFIG, tracked, journeys.load(RUN_CONFIG, tracked))
    assert next(r["colour"] for _, found in rows for r in found if r["id"] == step.id) == "blocked"


def test_journeys_run_and_show_run_chosen_steps_and_print_their_states(tracked, capsys):
    parse = cli.build_parser().parse_args
    assert journeys.run(RUN_CONFIG, parse(["journeys", "run", "--steps", "student.berkeley.sources"])) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "journeys run: 1 check(s) of 1 step(s) passed"
    with pytest.raises(cli.ColonyError, match="'student.berkeley.source' is no step of the map"):
        journeys.run(RUN_CONFIG, parse(["journeys", "run", "--steps", "student.berkeley.source"]))
    assert journeys.run(RUN_CONFIG, parse(["journeys", "run", "--changed", "HEAD"])) == 0
    assert capsys.readouterr().out == "journeys run: no check to run across 0 step(s)\n"
    commit(tracked, {"web/sources-step.tsx": "changed\n"}, "the step's screen")
    (tracked / f"{TEST}.fail").write_text("")
    assert journeys.run(RUN_CONFIG, parse(["journeys", "run", "--changed", "HEAD~1"])) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "journeys run: 1 of 1 check(s) of 1 step(s) failed"
    args = parse(["journeys", "show"])
    assert args.run is journeys.show and journeys.show(RUN_CONFIG, args) == 0
    out = capsys.readouterr().out.splitlines()
    head = git(tracked, "rev-parse", "--short=9", "HEAD")
    assert out[0] == "first-day (trunk)"
    assert "  never observed start.enter-email  never run, 1 check(s), declared inputs only" in out
    assert out[4] == "berkeley-student (branch from onboarding.modules to onboarding.week)"
    assert out[5].startswith(f"  failing        student.berkeley.sources  {head} ")
    assert out[5].endswith(", 1 check(s), proof: unit or render test, declared inputs only")
    assert out[6] == "  planned        student.berkeley.calendar  never run, 0 check(s)"
    assert out[-1] == ("journeys show: 5 step(s): 0 verified, 1 failing, 0 blocked, 0 intermittent, 0 stale, "
                       "3 never observed, 1 planned")


def test_a_batch_runs_the_checks_of_every_step_its_cards_name(tracked, monkeypatch, capsys):
    from types import SimpleNamespace

    from colony import batch, wait

    bodies = {"4": "Folders: web/\nSteps: student.berkeley.sources", "5": "Repo: example/other\nSteps: elsewhere.x"}
    read = []
    monkeypatch.setattr(wait, "gh", lambda *args: read.append(args[2]) or json.dumps({"body": bodies[args[2]]}))
    b = SimpleNamespace(config=RUN_CONFIG, wt=tracked, cards={"4": "builder-1/4", "5": "builder-1/5"}, name="b1",
                        project=RUN_CONFIG["project"], state={}, save=lambda: None)
    assert batch.journey_checks(b, 1) == []
    assert b.state["steps"] == ["student.berkeley.sources"] and read == ["4", "5"]
    (tracked / f"{TEST}.fail").write_text("")
    [finding] = batch.journey_checks(b, 2)
    assert finding.path == TEST and finding.text.startswith(f"failing journey check {TEST}::shows the title; ")
    assert "round 2 runs the checks of steps student.berkeley.sources" in capsys.readouterr().out
    assert [r["result"] for r in journeys.read_runs(RUN_CONFIG)[f"{TEST}::shows the title"]] == ["pass", "fail"]
    assert read == ["4", "5"]  # the cards are read once a batch, from its state after


SIGN_IN = "http://localhost:4199/as/{persona}?to={route}"


def test_a_walk_starts_each_changed_path_at_the_persona_standing_at_the_step_before(repo):
    broken(repo, "journeys/student/berkeley.md", 'status = "planned"', 'status = "built"')
    mapped = journeys.load(RUN_CONFIG, repo)
    [(journey, start, run)] = journeys.walk_paths(mapped, ["student.berkeley.calendar"])
    assert (journey.name, start.id, [s.id for s in run]) == ("berkeley-student", "student.berkeley.sources",
                                                             ["student.berkeley.calendar"])
    config = {"journeys": {"dir": "journeys", "sign_in": SIGN_IN}}
    text = journeys.walk_text(config, mapped, ["onboarding.week", "student.berkeley.calendar"])
    assert text.splitlines() == [
        "Walk only these journey paths, the steps this batch's cards change, and leave every other step unwalked:",
        "- first-day: no persona stands at onboarding.modules, the step before onboarding.week, so walk from the "
        "journey's start, start.enter-email, through onboarding.week.",
        "- berkeley-student: open http://localhost:4199/as/maya-at-sources?to=/student, as maya-at-sources standing "
        "at student.berkeley.sources, then walk student.berkeley.calendar.",
        "After the report's first line, write one line per step walked, as `step <id>: pass` or "
        "`step <id>: fail — what happened — screenshot path — likely file`."]


def test_a_walk_takes_steps_a_walk_meets_one_after_another_as_one_path_and_a_branch_starts_from_the_trunk(repo):
    mapped = journeys.load(RUN_CONFIG, repo)
    [(_, start, run)] = journeys.walk_paths(mapped, ["start.enter-email", "onboarding.modules"])
    assert start is None and [s.id for s in run] == ["start.enter-email", "onboarding.modules"]
    assert "start.enter-email starts the journey, so walk from the journey's start, start.enter-email, through " \
           "start.enter-email, onboarding.modules." in journeys.walk_text(RUN_CONFIG, mapped, [s.id for s in run])
    text = journeys.walk_text(RUN_CONFIG, mapped, ["student.berkeley.sources"])
    assert "- berkeley-student: no persona stands at onboarding.modules, the step before student.berkeley.sources, " \
           "so walk from the journey's start, start.enter-email, through student.berkeley.sources." in text
    assert journeys.walk_text(RUN_CONFIG, mapped, ["student.berkeley.calendar"]) == ""  # planned: nothing to walk
    assert journeys.sign_in_link(journeys.Settings(), "maya", "/student") == "sign in as maya and open /student"
    # a route's own query stays inside the link's `to`, as Puffin's `/student?view=setup&step=sources` needs
    assert journeys.sign_in_link(journeys.Settings(sign_in=SIGN_IN), "maya at sources", "/student?view=setup&step=a") \
        == "http://localhost:4199/as/maya%20at%20sources?to=/student%3Fview%3Dsetup%26step%3Da"


def test_a_shot_step_asks_the_walker_for_each_size_and_theme_named_by_commit_outside_the_repo(repo):
    mapped = journeys.load(RUN_CONFIG, repo)
    assert "Screenshot" not in journeys.walk_text(RUN_CONFIG, mapped, ["student.berkeley.sources"], "0123456789ab")
    next(s for j in mapped for s in j.steps if s.id == "student.berkeley.sources").shot = True
    folder = journeys.shots_folder(RUN_CONFIG, "student.berkeley.sources")
    assert folder == checks.colony_home(RUN_CONFIG) / "journeys" / "shots" / "student.berkeley.sources"
    text = journeys.walk_text(RUN_CONFIG, mapped, ["student.berkeley.sources"], "0123456789ab")
    assert text.splitlines()[-2:] == [
        "Screenshot each of these steps once you stand on it, whether it passes or not:",
        (f"- student.berkeley.sources: screenshot it at 1280 by 800 and at 390 by 844, in light and in dark, and save "
         f"the four in {folder} as 012345678-desktop-light.png, 012345678-desktop-dark.png, 012345678-phone-light.png "
         f"and 012345678-phone-dark.png.")]
    assert "Screenshot" not in journeys.walk_text(RUN_CONFIG, mapped, ["student.berkeley.sources"])  # no commit
    with pytest.raises(cli.ColonyError, match="names a folder"):
        journeys.shots_folder(RUN_CONFIG, "..")


def test_a_step_keeps_the_screenshots_of_its_newest_5_commits_the_newest_first(repo):
    folder = journeys.shots_folder(RUN_CONFIG, "a.b")
    folder.mkdir(parents=True)
    commits, kinds = [f"{n:07x}aa" for n in range(7)], [("phone", "dark"), ("desktop", "light")]  # oldest first
    for at, commit_id in enumerate(commits):
        for size, theme in kinds:
            path = folder / journeys.shot_name(commit_id, size, theme)
            path.write_bytes(b"png")
            os.utime(path, (1000 + at, 1000 + at))
    (folder / "notes.png").write_bytes(b"other")
    assert journeys.kept_shots(RUN_CONFIG, "a.b")[0] == folder / f"{commits[-1]}-desktop-light.png"
    journeys.keep_newest_shots(RUN_CONFIG, ["a.b", "c.d"])
    assert journeys.kept_shots(RUN_CONFIG, "a.b") == [folder / f"{c}-desktop-light.png" for c in reversed(commits[2:])]
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        ["notes.png", *(journeys.shot_name(c, size, theme) for c in commits[2:] for size, theme in kinds)])
    assert journeys.kept_shots(RUN_CONFIG, "c.d") == [] and journeys.kept_shots(RUN_CONFIG, "..") == []


def test_the_dashboards_step_opens_its_kept_screenshots_and_no_other_file(tracked):
    from colony import dashboard

    config = {**RUN_CONFIG, "project": {**RUN_CONFIG["project"], "base": "main"}}
    folder = journeys.shots_folder(config, "student.berkeley.sources")
    folder.mkdir(parents=True)
    older, newer = journeys.shot_name("aaaaaaaaa", "desktop", "light"), journeys.shot_name("0123456789", "phone", "light")
    (folder / older).write_bytes(b"the older")
    os.utime(folder / older, (1000, 1000))
    (folder / newer).write_bytes(b"the newest")
    (folder.parent / "secret.png").write_bytes(b"not a kept shot")
    [trunk] = dashboard.trails(config, {})[0]
    sources = trunk.branches["onboarding.modules"][0].spots[0]
    assert sources.shots == [newer, older] and trunk.spots[0].shots == []
    assert dashboard.journeys_view.step_data(sources, {}, "")["shots"] == [
        f"/journeys/shot?step=student.berkeley.sources&name={newer}",
        f"/journeys/shot?step=student.berkeley.sources&name={older}"]
    reader = dashboard.Reader(config)
    assert reader.shot("student.berkeley.sources") == b"the newest"
    assert reader.shot("student.berkeley.sources", older) == b"the older"
    for name in ("../secret.png", "notes.png"):
        with pytest.raises(cli.ColonyError, match=f"no screenshot of student.berkeley.sources is kept as {name}"):
            reader.shot("student.berkeley.sources", name)
    with pytest.raises(cli.ColonyError, match="no step '../checks'"):
        reader.shot("../checks")
    with pytest.raises(cli.ColonyError, match="no screenshot of onboarding.week"):
        reader.shot("onboarding.week")


def test_each_steps_last_walk_and_look_is_recorded_and_show_prints_them(tracked, capsys):
    report = ("walk: fail\n\nstep student.berkeley.sources: pass\n- step onboarding.week: fail — the week is empty — "
              "week.png\nstep: none here\n")
    assert journeys.parse_step_walks(report) == {"student.berkeley.sources": "pass", "onboarding.week": "fail"}
    journeys.record_walks(RUN_CONFIG, "walk", {"student.berkeley.sources": "pass"}, "b1")
    journeys.record_walks(RUN_CONFIG, "look", {"student.berkeley.sources": "fail"}, "b2")
    journeys.record_walks(RUN_CONFIG, "walk", {"student.berkeley.sources": "fail"}, "b3")
    kept = journeys.read_walks(RUN_CONFIG)["student.berkeley.sources"]
    assert (kept["walk"]["result"], kept["walk"]["batch"], kept["look"]["result"]) == ("fail", "b3", "fail")
    assert journeys.show(RUN_CONFIG, Namespace()) == 0
    today = journeys._day(kept["walk"]["at"])
    assert (f"  never observed student.berkeley.sources  never run, 1 check(s), declared inputs only, last walk "
            f"fail on {today}, last look fail on {today}") in capsys.readouterr().out.splitlines()


# Each test's own result

NODE_SPEC = """\
✔ shows the title (0.6ms)
﹣ skipped one (0.04ms) # SKIP
✔ todo one (0.04ms) # TODO
✖ fails (0.13ms)
▶ group
  ✔ inner (0.05ms)
✔ web/sources-step.test.cjs (72ms)
ℹ tests 5
"""


def test_each_runners_own_result_lines_give_each_tests_result():
    """Review of 0.20.0: a skipped test, and a name no test bore, passed their checks on the command's exit."""
    assert journeys.test_results(NODE_SPEC) == {
        "shows the title": "pass", "skipped one": "skip", "todo one": "skip", "fails": "fail", "inner": "pass",
        "web/sources-step.test.cjs": "pass"}
    tap = "TAP version 13\nok 1 - shows the title\nok 2 - skipped one # SKIP\n    not ok 1 - inner\nok 3 - a \\# b\n"
    assert journeys.test_results(tap) == {"shows the title": "pass", "skipped one": "skip", "inner": "fail", "a # b": "pass"}
    vitest = " ✓ web/a.test.tsx > Sources > shows the title 2ms\n ↓ web/a.test.tsx > Sources > later [skipped]\n"
    assert journeys.test_results(vitest)["shows the title"] == "pass" and journeys.test_results(vitest)["later"] == "skip"
    playwright = "  ✘  2 [chromium] › e2e/week.spec.ts:9:5 › Week › opens an event (3.1s)\n"
    assert journeys.test_results(playwright)["opens an event"] == "fail"
    # Calendar's first-week walk runs past a minute, and Playwright's list reporter then prints minutes.
    walk = "  ✓  1 [chromium desktop] › first-week/first-week.spec.mts:69:1 › a new tester signs up (1.2m)\n"
    assert journeys.test_results(walk)["a new tester signs up"] == "pass"
    assert journeys.test_results("✔ shows the title (1ms)\n✖ shows the title (1ms)\n") == {"shows the title": "fail"}
    junit = ('<testsuites><testsuite><testcase classname="tests.test_week" name="test_draft"/>'
             '<testcase classname="tests.test_week.TestWeek" name="test_skip"><skipped message="x"/></testcase>'
             '<testcase classname="tests.test_week" name="test_many[1]"/>'
             '<testcase classname="tests.test_week" name="test_many[2]"><failure/></testcase></testsuite></testsuites>')
    assert journeys.test_results("", junit) == {"test_draft": "pass", "test_skip": "skip", "TestWeek::test_skip": "skip",
                                                "test_many[1]": "pass", "test_many[2]": "fail", "test_many": "fail"}


@pytest.mark.parametrize("by, found, code, expected", [
    (f"{TEST}::shows the title", {"shows the title": "pass"}, 0, "pass"),
    (f"{TEST}::shows the title", {"shows the title": "pass"}, 1, "pass"),  # another test of the shared file failed
    (f"{TEST}::shows the title", {"shows the title": "skip"}, 0, "blocked"),
    (f"{TEST}::shows the title", {"web/sources-step.test.tsx": "pass"}, 0, "blocked"),  # zero named tests ran
    (f"{TEST}::shows the title", {}, 0, "blocked"),
    (f"{TEST}::shows the title", {}, 1, "fail"),
    (f"{TEST}::shows the title", {"shows the title": "fail"}, 0, "fail"),
    (TEST, {"a": "pass", "b": "skip"}, 0, "pass"),  # a check that names its file alone
    (TEST, {}, 0, "blocked"),
    (TEST, {"a": "pass", "b": "fail"}, 1, "fail"),
])
def test_a_check_is_verified_only_by_its_own_tests_reported_pass(by, found, code, expected):
    result, why = journeys.test_result(journeys.Check("one", by=by), found, code)
    assert result == expected and bool(why) == (expected == "blocked" or (expected == "fail" and not found))


def test_a_skipped_pytest_test_is_read_from_the_junit_file_and_blocks_its_step(tracked):
    import sys

    config = {**RUN_CONFIG, "journeys": {"dir": "journeys", "runners": {
        "tests/*.py": f"{portable.quote(sys.executable)} -m pytest -q -p no:cacheprovider {{path}}"}}}
    page = TRACED_PAGE.replace("the week shows the draft", "test_week")
    test = "import pytest\n\n@pytest.mark.skip('later')\ndef test_week():\n    assert False\n\ndef test_other():\n    pass\n"
    commit(tracked, {"journeys/traced.md": page, "tests/test_week.py": test}, "a skipped pytest test")
    step = next(s for j in journeys.load(config, tracked) for s in j.steps if s.id == "traced.week")
    [entry] = journeys.run_checks(config, tracked, [step]).values()
    assert entry["result"] == "blocked" and entry["why"] == "the runner reported test_week as skipped or todo, so it never ran"
    commit(tracked, {"tests/test_week.py": test.replace("@pytest.mark.skip('later')\n", "").replace("False", "True")},
           "run it")
    [entry] = journeys.run_checks(config, tracked, [step]).values()
    assert entry["result"] == "pass"


# Inputs recorded from what a check ran

TRACED_PAGE = """```toml
journey = "traced"

[[steps]]
id = "traced.week"
name = "Your week"
files = ["app/week.py"]

[[steps.checks]]
says = "The week shows the draft"
by = "tests/test_week.py::the week shows the draft"
```
"""
TRACED_TEST = """import os, sys
sys.path.insert(0, os.getcwd())
from app import draft, scratch
assert draft.read() == "draft"  # the week shows the draft
print("ok 1 - the week shows the draft")
"""
TRACED_CONFIG = {"journeys": {"dir": "journeys", "runners": {"tests/*.py": "python3 {path}"}},
                 "project": {"repo": "example/demo", "name": "demo", "generated": ["app/gen_*.py"]}}


@pytest.fixture
def traced(tracked):
    """A repo whose step declares app/week.py and whose Python check really runs app/draft.py, and imports an
    ignored app/scratch.py, which counts for nothing."""
    commit(tracked, {"journeys/traced.md": TRACED_PAGE, "tests/test_week.py": TRACED_TEST, "app/__init__.py": "",
                     "app/week.py": "", "app/draft.py": "from app import gen_api\ndef read():\n    return 'draft'\n",
                     "app/gen_api.py": "", "app/unused.py": "",
                     ".gitignore": "ran.txt\n*.fail\n.gitconfig\ncolony-home/\nscratch.py\n"},
           "a traced step")
    (tracked / "app" / "scratch.py").write_text("")
    return tracked


def traced_step(root: Path) -> journeys.Step:
    return next(s for j in journeys.load(TRACED_CONFIG, root) for s in j.steps if s.id == "traced.week")


def test_a_python_check_records_the_repo_files_it_executed_and_they_become_the_steps_inputs(traced):
    assert traced_step(traced).declared_only and journeys.changed_steps(journeys.load(TRACED_CONFIG, traced),
                                                                        ["app/draft.py"]) == []
    [entry] = journeys.run_checks(TRACED_CONFIG, traced, [traced_step(traced)]).values()
    assert entry["result"] == "pass"
    # tracked files only: the ignored scratch.py, the generated gen_api.py and Python's own files drop out
    assert journeys.files_of(TRACED_CONFIG, entry["files"]) == ["app/__init__.py", "app/draft.py", "tests/test_week.py"]
    step = traced_step(traced)
    assert not step.declared_only and "app/draft.py" in step.recorded
    assert [s.id for s in journeys.changed_steps(journeys.load(TRACED_CONFIG, traced), ["app/draft.py"])] == [step.id]
    found = journeys.load(TRACED_CONFIG, traced)
    assert journeys.colour(step, journeys.read_runs(TRACED_CONFIG),
                           journeys.evidence_rule(traced, found, step)) == "verified"
    commit(traced, {"app/draft.py": "from app import gen_api\ndef read():\n    return 'draft'  # edited\n"}, "draft")
    assert journeys.colour(step, journeys.read_runs(TRACED_CONFIG),
                           journeys.evidence_rule(traced, found, step)) == "stale"


def test_a_check_that_records_nothing_keeps_its_declared_inputs_and_says_so(tracked, capsys):
    journeys.run_checks(RUN_CONFIG, tracked, [berkeley(tracked)])  # the shell runner starts no Node or Python
    assert berkeley(tracked).declared_only and not berkeley(tracked).recorded
    capsys.readouterr()
    journeys.show(RUN_CONFIG, Namespace())
    assert any(line.startswith("  verified       student.berkeley.sources ") and
               line.endswith(", 1 check(s), proof: unit or render test, declared inputs only")
               for line in capsys.readouterr().out.splitlines())


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="Node is not installed")
def test_a_node_check_records_the_modules_it_loaded_through_node_v8_coverage(tracked):
    commit(tracked, {"journeys/node.md": TRACED_PAGE.replace("tests/test_week.py", "web/week.test.mjs"),
                     "web/week.test.mjs": "import { read } from './draft.mjs'\n"
                                          "if (read() !== 'draft') process.exit(1)  // the week shows the draft\n",
                     "web/draft.mjs": "export function read() { return 'draft' }\n", "web/unused.mjs": ""}, "node")
    config = {**TRACED_CONFIG, "journeys": {"dir": "journeys", "runners": {"web/*.mjs": "node {path}"}}}
    step = next(s for j in journeys.load(config, tracked) for s in j.steps if s.id == "traced.week")
    [entry] = journeys.run_checks(config, tracked, [step]).values()
    assert journeys.files_of(config, entry["files"]) == ["web/draft.mjs", "web/week.test.mjs"]


def test_the_python_tracer_runs_the_sitecustomize_it_hides(tmp_path, monkeypatch):
    import subprocess
    import sys

    (tmp_path / "theirs").mkdir()
    (tmp_path / "theirs" / "sitecustomize.py").write_text("import builtins\nbuiltins.THEIRS = 1\n")
    # The project's own PYTHONPATH is set before Colony puts the tracer in front of it. On Windows it already holds
    # the suite's tests/winsite, whose sitecustomize the tracer would otherwise find first, and run in place of theirs.
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(tmp_path / "theirs"),
                                                                   os.environ.get("PYTHONPATH")])))
    env = journeys.traced_env(tmp_path / "trace")
    assert env["PYTHONPATH"].split(os.pathsep)[:2] == [str(tmp_path / "trace" / "py"), str(tmp_path / "theirs")]
    ran = subprocess.run([sys.executable, "-c", "print(THEIRS)"], env=env, capture_output=True, text=True)
    assert ran.stdout.strip() == "1" and list((tmp_path / "trace" / "py-out").glob("*.txt"))


# Changes no step covers

def test_product_source_is_code_in_the_check_areas_and_never_a_doc_a_test_generated_or_the_map():
    config = {"checks": {"areas": {"web": ["web/"], "api": ["api/"]}}, "cycle": {"docs": ["web/docs/"]},
              "project": {"generated": ["web/gen/*"]}, "journeys": {"dir": "web/journeys", "runners": RUNNERS}}
    yes = ["web/draft.ts", "api/commands/onboarding_draft.py", "web/week-item-details.tsx"]
    no = ["tools/x.py", "web/logo.png", "web/docs/a.ts", "web/gen/api.ts", "web/journeys/a.py", "web/a.test.ts",
          "api/tests/helpers.py", "api/test_a.py", "web/e2e/support/sign-up.mts", "web/x.test.tsx"]
    assert [p for p in yes + no if journeys.is_source(config, p)] == yes
    assert journeys.is_source({}, "tools/x.py")  # with no [checks] areas, code anywhere counts


def test_a_changed_file_no_step_covers_is_named_by_journeys_run_changed_and_check_counts_the_share(tracked, capsys):
    commit(tracked, {"web/sources-step.tsx": "a\n", "web/draft.ts": "a\n"}, "two screens")
    assert journeys.uncovered(RUN_CONFIG, journeys.load(RUN_CONFIG, tracked), ["web/sources-step.tsx", TEST,
                                                                                "web/draft.ts"]) == ["web/draft.ts"]
    commit(tracked, {"web/draft.ts": "b\n"}, "the draft")
    parse = cli.build_parser().parse_args
    assert journeys.run(RUN_CONFIG, parse(["journeys", "run", "--changed", "HEAD~1"])) == 0  # a note, never a fail
    assert "journeys run: no Journey step covers: web/draft.ts" in capsys.readouterr().out.splitlines()
    assert journeys.check(RUN_CONFIG, Namespace()) == 0
    assert ("journeys check: the steps cover 1 of 2 product source files (50.0%); 4 built step(s) have declared "
            "inputs only") in capsys.readouterr().out.splitlines()


def test_a_batch_names_the_changed_files_no_step_covers(tracked, monkeypatch, capsys):
    from types import SimpleNamespace

    from colony import batch

    monkeypatch.setattr(batch, "branch_changes", lambda root, base: ["web/draft.ts", "web/sources-step.tsx"])
    config = {**RUN_CONFIG, "project": {**RUN_CONFIG["project"], "base": "main"}}
    b = SimpleNamespace(config=config, wt=tracked, cards={}, name="b1", project=config["project"], state={},
                        save=lambda: None)
    assert batch.journey_checks(b, 1) == []
    assert capsys.readouterr().out == "colony batch b1: no Journey step covers: web/draft.ts\n"


# The level of proof beside every result

def test_a_result_says_what_kind_of_proof_it_is():
    assert journeys.proof_kind("apps/web/e2e/first-week/first-week.spec.mts") == "browser"
    assert journeys.proof_kind("web/flow.test.ts", "npx playwright test {path}") == "browser"
    assert journeys.proof_kind("apps/web/tests/first-run/onboarding-drafted-real-week.test.ts",
                               "node --test {path}") == "unit"  # a render test handed a finished draft
    render, browser = "web/x.test.tsx::one", "web/e2e/x.spec.ts::two"
    step = journeys.Step("a.b", "j", "p", 1, checks=[journeys.Check("one", by=render),
                                                     journeys.Check("two", by=browser),
                                                     journeys.Check("walked", by="walk")])
    assert journeys.proof_words(step, {}) == ""
    runs = {render: [run_of("pass", kind="unit")], browser: [run_of("pass")]}  # an older run recorded no kind
    assert journeys.proof_words(step, runs) == "unit or render test and browser run on a local stack"
    assert [row["proof"] for row in journeys.check_rows(step, runs, {})] == [
        "unit or render test", "browser run on a local stack", "agent's walk"]
    assert journeys.verdict(step, runs, lambda c: True)[0] == "verified"  # the walk still verifies nothing alone


def test_a_run_records_its_kind_and_show_prints_it_beside_the_state(tracked, capsys):
    browser = {**RUN_CONFIG, "journeys": {**RUN_CONFIG["journeys"],
                                          "runners": {"web/**": "echo playwright {path} && printf 'ok 1 - %s\\n' {name}"}}}
    [entry] = journeys.run_checks(browser, tracked, [berkeley(tracked)]).values()
    assert entry["kind"] == "browser"
    capsys.readouterr()
    journeys.show(RUN_CONFIG, Namespace())
    assert any(line.startswith("  verified       student.berkeley.sources ") and
               ", proof: browser run on a local stack" in line for line in capsys.readouterr().out.splitlines())


# Evidence every computer can read

def as_computer(monkeypatch, tmp: Path, name: str) -> None:
    """Act as the computer `name`: its own Colony home, beside `tmp`, outside the repo, and its own name."""
    monkeypatch.setattr(checks, "HOME", tmp.parent / f"{tmp.name}-home-{name}")
    monkeypatch.setenv("COLONY_COMPUTER", name)


@pytest.fixture
def two(tracked, tmp_path_factory):
    """The map's repo as computer A's clone of a bare origin, and computer B's own clone of it, both outside it."""
    outside = tmp_path_factory.mktemp("elsewhere")
    origin, other = outside / "origin.git", outside / "b"
    git(outside, "clone", "-q", "--bare", str(tracked), str(origin))
    git(tracked, "remote", "add", "origin", str(origin))
    git(outside, "clone", "-q", str(origin), str(other))
    return tracked, other, origin


def test_counted_runs_reach_every_computer_through_their_own_refs_and_a_person_reads_them_with_git(two, tmp_path,
                                                                                                    monkeypatch):
    a, b, origin = two
    as_computer(monkeypatch, tmp_path, "ana-laptop")
    [entry] = journeys.run_checks(RUN_CONFIG, a, [berkeley(a)]).values()
    as_computer(monkeypatch, tmp_path, "bo-desk")
    assert journeys.read_runs(RUN_CONFIG) == {}  # a fresh computer sees nothing until it syncs
    journeys.sync_shared(RUN_CONFIG, b)
    [theirs] = journeys.read_runs(RUN_CONFIG)[f"{TEST}::shows the title"]
    assert (theirs["result"], theirs["commit"]) == ("pass", entry["commit"])
    assert theirs["inputs_tree"] == entry["inputs_tree"]
    rows = journeys.rows(RUN_CONFIG, b, journeys.load(RUN_CONFIG, b))
    assert next(r["colour"] for _, found in rows for r in found if r["id"] == "student.berkeley.sources") == "verified"
    journeys.run_checks(RUN_CONFIG, b, [berkeley(b)])  # both write at once, each its own ref, so neither conflicts
    bo = journeys.own_ref(RUN_CONFIG)
    as_computer(monkeypatch, tmp_path, "ana-laptop")
    ana = journeys.own_ref(RUN_CONFIG)
    refs = git(origin, "for-each-ref", "--format=%(refname)", "refs/colony/journeys/").split()
    assert sorted(refs) == sorted([ana, bo]) and ana.startswith("refs/colony/journeys/ana-laptop-")
    # A person without Colony: the runs, the commit and the files each was proven on, with git alone.
    shown = json.loads(git(origin, "show", f"{ana}:runs.json"))
    [run] = shown[f"{TEST}::shows the title"]
    assert "log" not in run and run["kind"] == "unit"
    listed = git(origin, "show", f"{ana}:files/{run['inputs']}.txt").split("\n")
    assert listed == [TEST]
    commit(a, {"notes.txt": "unrelated\n"}, "an unrelated change")
    assert git(a, "diff", "--quiet", run["commit"], "HEAD", "--", *listed) == ""  # nothing relevant changed
    commit(a, {TEST: "test('shows the title') // edited\n"}, "the test changed")
    with pytest.raises(Exception):
        git(a, "diff", "--quiet", run["commit"], "HEAD", "--", *listed)


def test_a_refused_push_keeps_the_evidence_on_this_computer_and_old_runs_stay_readable(two, tmp_path, monkeypatch,
                                                                                       capsys):
    from conftest import HOLDS_REFUSAL, refuse_holds

    a, _, origin = two
    as_computer(monkeypatch, tmp_path, "ana-laptop")
    old = {"result": "pass", "commit": "c0", "tree": "t0", "at": 1.0, "log": ""}  # a run from before 0.20
    journeys.record_runs(RUN_CONFIG, {f"{TEST}::shows the title": old})
    refuse_holds(origin)
    journeys.run_checks(RUN_CONFIG, a, [berkeley(a)])
    out = capsys.readouterr().out
    assert "origin refused the shared copy of the evidence, so only this computer reads these runs" in out
    assert HOLDS_REFUSAL.split(": ", 1)[1] in out
    kept = journeys.read_runs(RUN_CONFIG)[f"{TEST}::shows the title"]
    assert [run["commit"] for run in kept] == ["c0", git(a, "rev-parse", "HEAD")]
    assert git(origin, "for-each-ref", "refs/colony/journeys/") == ""
    assert git(a, "for-each-ref", "--format=%(refname)", "refs/colony/journeys/") == journeys.own_ref(RUN_CONFIG)
    assert "or set [journeys] share = false to keep the evidence on this computer" in out


def test_two_computers_of_one_name_write_two_refs_and_a_ref_of_another_writer_is_never_overwritten(two, tmp_path,
                                                                                                    monkeypatch, capsys):
    """Review of 0.20.0: the ref was named by the computer, which two machines can share, and force-pushed."""
    a, b, origin = two
    as_computer(monkeypatch, tmp_path, "desk")
    journeys.run_checks(RUN_CONFIG, a, [berkeley(a)])
    first, writer = journeys.own_ref(RUN_CONFIG), journeys.runs_folder(RUN_CONFIG) / journeys.WRITER
    pushed = git(origin, "rev-parse", first)
    journeys.run_checks(RUN_CONFIG, a, [berkeley(a)])  # its own next push replaces its own ref
    assert git(origin, "rev-parse", first) != pushed
    pushed = git(origin, "rev-parse", first)
    monkeypatch.setattr(checks, "HOME", tmp_path.parent / f"{tmp_path.name}-home-desk-2")  # another "desk"
    journeys.run_checks(RUN_CONFIG, b, [berkeley(b)])
    assert journeys.own_ref(RUN_CONFIG) != first
    assert len(git(origin, "for-each-ref", "--format=%(refname)", "refs/colony/journeys/").split()) == 2
    copied = journeys.runs_folder(RUN_CONFIG) / journeys.WRITER  # a copied Colony folder: the same writer id
    copied.write_text(writer.read_text())
    capsys.readouterr()
    journeys.run_checks(RUN_CONFIG, b, [berkeley(b)])
    assert git(origin, "rev-parse", first) == pushed  # not overwritten
    out = capsys.readouterr().out
    assert f"origin's {first} holds runs this computer did not write, so it was not overwritten" in out


def test_share_false_keeps_the_evidence_on_this_computer(two, tmp_path, monkeypatch):
    a, _, origin = two
    as_computer(monkeypatch, tmp_path, "ana-laptop")
    local = {**RUN_CONFIG, "journeys": {**RUN_CONFIG["journeys"], "share": False}}
    journeys.run_checks(local, a, [berkeley(a)])
    assert git(origin, "for-each-ref", "refs/colony/journeys/") == ""
    assert [run["result"] for run in journeys.read_runs(local)[f"{TEST}::shows the title"]] == ["pass"]
    with pytest.raises(cli.ColonyError, match="share must be true or false"):
        journeys.read_settings({"journeys": {"share": "no"}})


# Measuring the selection

def test_a_full_run_records_what_a_changed_files_selection_would_have_missed_and_run_needlessly(tracked, capsys):
    parse = cli.build_parser().parse_args
    every = parse(["journeys", "run", "--all"])
    assert journeys.run(RUN_CONFIG, every) == 0  # the first full run has nothing to compare with
    assert journeys.selection_line(RUN_CONFIG) == ""
    commit(tracked, {"web/draft.ts": "a change no step covers\n"}, "the draft")
    (tracked / f"{TEST}.fail").write_text("")  # and the step breaks anyway
    assert journeys.run(RUN_CONFIG, every) == 1
    assert journeys.selection_line(RUN_CONFIG) == (
        f"journeys check: across 1 full run(s), selecting checks by changed files missed 1 of 1 failing check(s) "
        f"(last: {TEST}::shows the title) and would have run 0 check(s) needlessly")
    (tracked / f"{TEST}.fail").unlink()
    commit(tracked, {"web/sources-step.tsx": "the step's screen\n"}, "the screen")
    assert journeys.run(RUN_CONFIG, every) == 0  # selected, and it passes: run needlessly
    capsys.readouterr()
    assert journeys.check(RUN_CONFIG, Namespace()) == 0
    assert ("journeys check: across 2 full run(s), selecting checks by changed files missed 1 of 1 failing check(s) "
            "and would have run 1 check(s) needlessly") in capsys.readouterr().out.splitlines()
