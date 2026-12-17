"""Tests for `colony release`: real git repositories (a bare origin with a base and a release branch, and the lead's
clone) and a stand-in `gh` that answers from files and logs its calls, so nothing reaches GitHub."""
import json
import os
import subprocess
import sys
import time
from argparse import Namespace
from pathlib import Path

import pytest

from colony import board, checks, cli, freeze, release, tidy, transport, wait
from conftest import HOLDS_REFUSAL, refuse_holds

GH_STUB = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).resolve().parent
args = sys.argv[1:]
with open(here / "gh-calls.jsonl", "a") as log:
    log.write(json.dumps(args) + "\\n")
def answer(name):
    path = here / name
    sys.stdout.write(path.read_text() if path.exists() else "[]")
if args[:2] == ["pr", "list"]:
    answer(f"prs-{args[args.index('--state') + 1]}-{args[args.index('--base') + 1]}.json")
elif args[:2] == ["run", "list"]:
    answer("runs.json")
elif args[:2] == ["run", "view"]:
    answer("run.json")
elif args[:2] == ["run", "watch"]:
    pass
elif args[:2] == ["pr", "merge"] and (here / f"fail-merge-{args[2]}").exists():
    sys.stderr.write("could not change the pull request\\n")
    sys.exit(1)
elif args[:2] == ["pr", "create"] and (here / "fail-create").exists():
    sys.stderr.write("could not create the pull request\\n")
    sys.exit(1)
else:
    sys.stdout.write("https://github.com/acme/demo/pull/20\\n")
"""
CONFIG = """
[project]
name = "demo"
repo = "acme/demo"
base = "main"
release = "{release}"
deploy_workflow = "deploy.yml"
worktrees = "{worktrees}"
checks = "false"
[people]
logins = ["ana", "bob"]
[accounts.ana]
config_dir = "~/.claude"
person = "ana"
[roles]
lead = {{ model = "m", effort = "high" }}
builder = {{ model = "m", effort = "medium" }}
reviewer = {{ model = "m", effort = "high" }}
walker = {{ model = "m", effort = "medium" }}
fixer = {{ model = "m", effort = "medium" }}
[gate]
rubric = ["bugs"]
max_rounds = 5
walk = false
[budget]
provider_dollars = 0
"""
NO_FREEZE = "[release]\nfreeze = false\n"


def git(cwd, *args) -> str:
    """Run git in cwd and return its output."""
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, files: dict, message: str, removed=()) -> str:
    """Write the files, remove the ones named, commit, and return the commit."""
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    for name in removed:
        (repo / name).unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


class World:
    """The repositories, the stand-in gh's answers and calls, and the config for each test."""

    def __init__(self, tmp: Path, clone: Path, origin: Path, bin_dir: Path):
        self.tmp, self.clone, self.origin, self.bin = tmp, clone, origin, bin_dir
        self.cards: dict[int, str] = {}  # the board's Lead field by card
        self.said: list[tuple[str, str, int]] = []  # each line posted: to, line, pull requests opened before it
        self.ci: list[dict] = []  # the code host's checks on any commit

    def config(self, release_branch: str = "prod", extra: str = "") -> dict:
        path = self.tmp / "colony.toml"
        path.write_text(CONFIG.format(release=release_branch, worktrees=(self.tmp / "wt").as_posix()) + extra)
        return cli.load_config(path)

    def answer(self, name: str, value) -> None:
        (self.bin / name).write_text(json.dumps(value))

    def gh_calls(self) -> list[list[str]]:
        log = self.bin / "gh-calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def created(self) -> list[list[str]]:
        return [call for call in self.gh_calls() if call[:2] == ["pr", "create"]]

    def body(self) -> str:
        [create] = self.created()
        return create[create.index("--body") + 1]

    def on_main(self, sha: str) -> str:
        """The commit, pushed to origin's main as the batch merges would."""
        git(self.clone, "push", "-q", "origin", "main")
        return sha

    def holds(self) -> list[dict]:
        return freeze.read(self.clone)[1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A bare origin whose main and prod start equal, the lead's clone (the command runs in it), a temporary HOME,
    and the stand-in gh first on PATH."""
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    for key in (cli.SESSION_ENV, "COLONY_LEAD", "COLONY_PERSON"):
        monkeypatch.delenv(key, raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(GH_STUB.replace("{python}", sys.executable))
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(checks, "HOME", tmp_path / ".colony")
    origin, clone = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    commit(clone, {"a.txt": "start\n", "tests/test_a.py": "def test_a(): pass\n",
                   "tests/test_old.py": "def test_old(): pass\n"}, "base")
    git(clone, "remote", "add", "origin", str(origin))
    git(clone, "push", "-q", "origin", "main", "main:prod")
    monkeypatch.chdir(clone)
    made = World(tmp_path, clone, origin, bin_dir)
    monkeypatch.setattr(board, "find_board", lambda config: {"number": 1, "id": "B", "url": ""})
    monkeypatch.setattr(board, "items", lambda found: [{"number": n, "fields": {"lead": lead}}
                                                       for n, lead in made.cards.items()])
    monkeypatch.setattr(wait, "coordination_issue", lambda repo, name: 5)
    monkeypatch.setattr(tidy, "keep_short", lambda config, number: number)
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None:
                        made.said.append((to, line, len(made.created()))) or 5)
    monkeypatch.setattr(checks, "ci_state", lambda repo, sha: made.ci)
    return made


def run(config, after=False, dry_run=False, **flags):
    return release.run(config, Namespace(after=after, dry_run=dry_run, **flags))


def merged_pr(number: int, sha: str, head: str, cards=(), body: str = "", login: str = "ana") -> dict:
    return {"number": number, "title": f"demo: batch {number}", "url": f"https://github.com/acme/demo/pull/{number}",
            "headRefName": head, "author": {"login": login}, "mergeCommit": {"oid": sha},
            "body": "## Cards\n" + "\n".join(f"- Closes #{n}, from `x`" for n in cards) + body}


def release_pr(number: int = 19, head: str = "main") -> dict:
    return {"number": number, "url": f"https://github.com/acme/demo/pull/{number}", "headRefName": head}


# Opening the release pull request


def test_release_opens_one_pr_into_the_release_branch_listing_every_unreleased_pull_request(world, capsys):
    shipped = commit(world.clone, {"a.txt": "shipped\n"}, "batch 10")
    git(world.clone, "push", "-q", "origin", "main", "main:prod")  # batch 10 went out in the last release
    fresh = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    other = world.on_main(commit(world.clone, {"c.txt": "by hand\n"}, "a hand-made pr"))
    world.answer("prs-merged-main.json", [merged_pr(12, fresh, "demo/batch-two", cards=(41, 42)),
                                          merged_pr(11, other, "ana/hand-made"),
                                          merged_pr(10, shipped, "demo/batch-one", cards=(40,))])
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert capsys.readouterr().out.strip() == "release pull request: https://github.com/acme/demo/pull/20"
    [create] = world.created()
    assert (create[create.index("--base") + 1], create[create.index("--head") + 1]) == ("prod", "main")
    assert create[create.index("--title") + 1] == "demo: release main into prod (#11, #12)"
    body = world.body()
    assert body.startswith("Releases `main` into `prod`: 2 pull requests.")
    assert "- #11 demo: batch 11, from @ana" in body and "- #12 demo: batch 12, from @ana" in body
    assert "#10" not in body
    assert body.rstrip().endswith("Assisted-by: claude-code:m")


def test_an_open_release_pr_is_reused(world, capsys):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-open-prod.json", [release_pr(19)])
    assert run(world.config()) == 0
    assert capsys.readouterr().out.strip() == "release pull request: https://github.com/acme/demo/pull/19"
    assert world.created() == [] and world.holds() == []


def test_an_open_pr_into_the_release_branch_from_another_branch_is_not_the_release(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-open-prod.json", [release_pr(18, head="ana/hotfix")])
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert len(world.created()) == 1


def test_nothing_to_release_when_the_release_branch_holds_the_base(world, capsys):
    assert run(world.config()) == 0
    assert capsys.readouterr().out.strip() == "prod already holds main: nothing to release"
    assert world.created() == [] and world.holds() == []


def test_release_needs_a_release_branch_other_than_the_integration_branch(world):
    with pytest.raises(cli.ColonyError, match=r"set \[project\] release"):
        run(world.config(release_branch=""))
    with pytest.raises(cli.ColonyError, match="the integration branch itself"):
        run(world.config(release_branch="main"))


def test_the_release_branch_defaults_to_origins_default_branch(world, capsys):
    git(world.origin, "symbolic-ref", "HEAD", "refs/heads/prod")  # origin's default branch is prod, not main
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    assert run(world.config(release_branch="", extra=NO_FREEZE)) == 0
    [create] = world.created()
    assert (create[create.index("--base") + 1], create[create.index("--head") + 1]) == ("prod", "main")


def test_an_integration_branch_other_than_the_base_is_what_a_release_carries(world):
    git(world.clone, "checkout", "-q", "-b", "develop")
    commit(world.clone, {"b.txt": "on develop\n"}, "batch 12")
    git(world.clone, "push", "-q", "origin", "develop")
    config = world.config(extra=NO_FREEZE)
    config["project"]["integration"] = "develop"
    assert run(config) == 0
    [create] = world.created()
    assert create[create.index("--head") + 1] == "develop"
    assert world.body().startswith("Releases `develop` into `prod`")


def test_a_helper_may_not_release(world, monkeypatch):
    monkeypatch.setenv(cli.SESSION_ENV, "builder")
    with pytest.raises(cli.ColonyError, match="never a helper"):
        run(world.config())


# The description


def test_the_description_names_migrations_and_removed_or_changed_tests(world):
    twelve = world.on_main(commit(world.clone, {"db/migrations/0002_add_week.sql": "create table week();\n",
                                                "tests/test_a.py": "def test_a(): assert True\n",
                                                "tests/test_new.py": "def test_new(): pass\n"},
                                  "batch 12", removed=["tests/test_old.py"]))
    thirteen = world.on_main(commit(world.clone, {"c.txt": "plain\n"}, "batch 13"))
    world.answer("prs-merged-main.json", [
        merged_pr(13, thirteen, "demo/batch-three", body="\n\n## Removed tests\n- test_slow was flaky, so it went\n"
                                                         "\n## Migrations\nNone\n"),
        merged_pr(12, twelve, "demo/batch-two")])
    assert run(world.config(extra=NO_FREEZE)) == 0
    body = world.body()
    assert "## Migrations\n- #12: `db/migrations/0002_add_week.sql` (new)\n\n" in body
    assert ("## Tests removed or changed\n- #12: removed `tests/test_old.py`; changed `tests/test_a.py`; 1 new test "
            "file\n- #13: its description says:\n  - From its description: test_slow was flaky, so it went\n") in body


def test_the_description_says_none_when_no_migration_or_test_changed(world):
    twelve = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-merged-main.json", [merged_pr(12, twelve, "demo/batch-two")])
    assert run(world.config(extra=NO_FREEZE)) == 0
    body = world.body()
    assert "## Migrations\nNone.\n" in body and "## Tests removed or changed\nNone.\n" in body


def test_release_migrations_name_the_projects_own_migration_paths(world):
    twelve = world.on_main(commit(world.clone, {"db/changes/0002.rb": "add week\n"}, "batch 12"))
    world.answer("prs-merged-main.json", [merged_pr(12, twelve, "demo/batch-two")])
    assert run(world.config(extra='[release]\nfreeze = false\nmigrations = ["db/changes/*"]\n')) == 0
    assert "## Migrations\n- #12: `db/changes/0002.rb` (new)\n" in world.body()


def test_release_migrations_must_be_a_list_of_paths(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    with pytest.raises(cli.ColonyError, match=r"\[release\] migrations is a list"):
        run(world.config(extra='[release]\nmigrations = "db/*"\n'))


def test_the_description_lists_commits_with_no_pull_request_but_not_merges_that_only_bring_the_release_back(world):
    git(world.clone, "fetch", "-q", "origin")
    git(world.clone, "checkout", "-q", "-b", "hotfix", "origin/prod")
    commit(world.clone, {"fix.txt": "a fix made on prod\n"}, "hotfix on prod")
    git(world.clone, "push", "-q", "origin", "hotfix:prod")
    git(world.clone, "checkout", "-q", "main")
    direct = world.on_main(commit(world.clone, {"d.txt": "pushed straight to main\n",
                                                "migrations/0003.sql": "alter table week;\n"}, "a direct push"))
    git(world.clone, "merge", "-q", "--no-ff", "-m", "bring prod back", "origin/prod")
    world.on_main("")
    assert run(world.config(extra=NO_FREEZE)) == 0
    body = world.body()
    assert body.startswith("Releases `main` into `prod`: 0 pull requests and 1 other commit.")
    assert f"- `{direct[:7]}` a direct push (no pull request)" in body
    assert "bring prod back" not in body
    assert "- The commits with no pull request: `migrations/0003.sql` (new)" in body


def test_the_description_shows_the_code_hosts_checks_and_this_computers_runs_on_the_release_head(world):
    head = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.ci = [{"name": "build", "state": "fail", "url": "https://ci.example/1"},
                {"name": "lint", "state": "pass", "url": ""}]
    config = world.config(extra=NO_FREEZE)
    tree = git(world.clone, "rev-parse", f"{head}^{{tree}}")
    ledger = checks.ledger_path(checks.colony_home(config))
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"k": {"result": "pass", "kind": "full", "commit": head, "tree": tree,
                                        "command": "pytest -q", "line": "12 passed", "at": time.time()},
                                  "other": {"result": "fail", "kind": "full", "commit": "f" * 40, "tree": "other",
                                            "command": "pytest -q", "line": "1 failed", "at": time.time()}}))
    assert run(config) == 0
    body = world.body()
    assert f"## Checks on `{head[:9]}`\n- On the code host, failed: 1 of 2 checks, 1 passed.\n" in body
    assert "  - build failed: https://ci.example/1\n" in body
    assert "- On this computer, `pytest -q` passed at " in body and ": 12 passed" in body
    assert "1 failed" not in body


def test_the_description_says_how_to_run_the_checks_when_none_ran_yet(world):
    head = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert (f"- No check has run on `{head[:9]}` yet. `colony ci {head[:9]}` starts CI on it, and `colony check run "
            f"--full --ref {head[:9]}` runs the full suite on this computer.") in world.body()


def test_print_prints_the_description_and_opens_nothing(world, capsys):
    twelve = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-merged-main.json", [merged_pr(12, twelve, "demo/batch-two")])
    assert run(world.config(), print=True) == 0
    out = capsys.readouterr().out
    assert out.startswith("Releases `main` into `prod`: 1 pull request.") and "- #12 demo: batch 12" in out
    assert world.created() == [] and world.holds() == [] and world.said == []


def test_refresh_rewrites_the_open_release_prs_description_from_the_work_as_it_is_now(world, capsys):
    twelve = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-merged-main.json", [merged_pr(12, twelve, "demo/batch-two")])
    world.answer("prs-open-prod.json", [release_pr(19)])
    world.ci = [{"name": "build", "state": "pass", "url": ""}]
    assert run(world.config(), refresh=True) == 0
    assert capsys.readouterr().out.strip() == "release pull request: https://github.com/acme/demo/pull/19"
    [edit] = [call for call in world.gh_calls() if call[:2] == ["pr", "edit"]]
    assert edit[2] == "19"
    assert "- #12 demo: batch 12" in edit[edit.index("--body") + 1]
    assert "On the code host, passed: all 1 checks." in edit[edit.index("--body") + 1]
    assert world.created() == []


def test_refresh_with_no_open_release_pr_says_so(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    with pytest.raises(cli.ColonyError, match="no release pull request into prod is open"):
        run(world.config(), refresh=True)


def test_a_too_long_description_drops_the_quoted_notes_first_then_is_cut(world):
    config = world.config()
    found = release.branches.Names("main", "main", "prod", ())
    notes = {"migrations": [], "removed": [], "changed": [], "added": 0, "own_migrations": [],
             "own_tests": ["x" * 2000]}
    work = [{"number": n, "title": "t", "leads": ["@ana"], "notes": notes} for n in range(40)]
    carried = {"work": work, "left": [], "commits": [], "head": "a" * 40, "checks": ["- ok"], "partial": False,
               "commit_notes": {**notes, "own_tests": []}}
    text = release.body(config, found, carried, [])
    assert "From its description" not in text and "- #39: its description says:" in text
    many = [{**pr, "title": "y" * 2000} for pr in work]
    text = release.body(config, found, {**carried, "work": many}, [])
    assert len(text) <= release.BODY_MAX + 100 and text.rstrip().endswith("the description was too long)")


# Telling the other leads


def test_release_warns_the_other_leads_once_before_it_opens_the_pr(world):
    mine = world.on_main(commit(world.clone, {"b.txt": "mine\n"}, "batch 12"))
    sams = world.on_main(commit(world.clone, {"c.txt": "sam's\n"}, "batch 13"))
    bobs = world.on_main(commit(world.clone, {"d.txt": "bob's\n"}, "batch 14"))
    world.cards = {41: "ana-lead", 43: "sam-lead"}
    bob = merged_pr(14, bobs, "demo/batch-four", cards=(44,), login="Bob")  # no Lead on the board: by author
    world.answer("prs-merged-main.json", [bob,
                                          merged_pr(13, sams, "demo/batch-three", cards=(43,)),
                                          merged_pr(12, mine, "demo/batch-two", cards=(41,))])
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert world.said == [("@all", "@all releasing main into prod now, which carries your work #13 (sam-lead), #14 "
                                   "(@bob): tell me at once if one must wait (from ana-lead)", 0)]
    body = world.body()
    assert "## Other leads' work\n- #13, from sam-lead\n- #14, from @bob\n" in body
    assert "#12, from" not in body


def test_release_of_only_this_leads_work_posts_no_line_when_nothing_freezes(world):
    mine = world.on_main(commit(world.clone, {"b.txt": "mine\n"}, "batch 12"))
    by_hand = world.on_main(commit(world.clone, {"c.txt": "off the board\n"}, "batch 13"))
    world.cards = {41: "ana-lead"}
    world.answer("prs-merged-main.json", [merged_pr(13, by_hand, "demo/batch-three"),  # ana's login, no card
                                          merged_pr(12, mine, "demo/batch-two", cards=(41,))])
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert world.said == []
    assert "Other leads" not in world.body()


def test_a_long_warning_drops_the_lead_names_to_stay_one_line(world):
    world.cards = {n: f"lead-number-{n}-lead" for n in range(100, 112)}
    theirs = [{"number": n, "leads": [world.cards[n]]} for n in world.cards]
    line = release.warning("main", "prod", theirs, "ana-lead")
    assert len(line) < wait.MAX_LINE and "#100, #101" in line and "lead-number" not in line



def test_4261_the_warning_fits_one_line_with_any_number_of_prs_and_a_freeze(world):
    """#4261: with the leads dropped, a release carrying many pull requests, or a freeze's long auto-merge note, still
    went past the 300-character line limit, and `colony release` stopped on the refusal."""
    theirs = [{"number": n, "leads": [f"lead-number-{n}-lead"]} for n in range(1000, 1060)]
    auto = release.auto_merge_note(list(range(2000, 2040)), [f"#{n}" for n in range(3000, 3010)])
    line = release.warning("main", "prod", theirs, "ana-lead", "Tuesday 18:00", auto)
    assert len(line) < wait.MAX_LINE
    assert "#1000, #1001, #1002 and 57 more" in line and "frozen until Tuesday 18:00" in line
    assert "auto-merge" in line and "#2000" not in line
    long_names = release.warning("integration-branch", "production-branch", theirs, "ana-lead", "Tuesday 18:00", auto)
    assert len(long_names) < wait.MAX_LINE and "60 pull requests" in long_names  # the count alone, last
    for count in (1, 5, 30, 300):
        theirs = [{"number": 10000 + n, "leads": ["a-very-long-lead-name-lead"]} for n in range(count)]
        assert len(release.warning("main", "prod", theirs, "ana-lead", "Tuesday 18:00", auto)) < wait.MAX_LINE
    short = release.warning("main", "prod", theirs[:2], "ana-lead")
    assert "#10000 (a-very-long-lead-name-lead), #10001 (a-very-long-lead-name-lead)" in short  # leads while they fit

# The screens it ships


def walk_report(screens: dict[str, str], folder: str = "b1", r: int = 1) -> dict:
    """A batch's walk report for round `r`, as `commit` takes it, whose `taste:` lines score each screen at desktop
    and phone width, with `screens` giving the screenshot names' stem."""
    lines = "".join(f"taste: {screen} {width} — Plain words. — pass — fine — {stem}-{width}.png — web/page.tsx\n"
                    for screen, stem in screens.items() for width in ("desktop", "phone"))
    return {f".colony/reports/{folder}/walk-{r}.md": "walk: pass\n" + lines}


def shots(world, head: str, screens: dict[str, str], folder: str = "b1") -> str:
    """The batch branch `head`'s screenshots of `screens`, as walk_report names them, pushed to its shots branch as
    the batch does (batch.save_shots), on a side branch off main, never main itself; return its commit."""
    git(world.clone, "checkout", "-q", "-b", "shots-tmp")
    sha = commit(world.clone, {f".colony/reports/{folder}/{stem}-{width}.png": f"png {stem} {width}"
                               for stem in screens.values() for width in ("desktop", "phone")}, f"{head} shots")
    git(world.clone, "push", "-q", "origin", f"HEAD:refs/heads/shots/{head}")
    git(world.clone, "checkout", "-q", "main")
    git(world.clone, "branch", "-q", "-D", "shots-tmp")
    return sha


def test_a_release_sends_the_person_one_message_with_each_changed_screens_screenshots(world):
    """Card 3862: the person saw what shipped only when they walked production. Opening the release pull request
    sends them one message with its link and each released batch's screenshots, by screen and width; a screen two
    batches changed shows the later one's."""
    first = world.on_main(commit(world.clone, {"b.txt": "one\n", **walk_report({"/form": "form", "home": "home"})},
                                 "batch 12"))
    later = world.on_main(commit(world.clone, {"c.txt": "two\n", **walk_report({"/form": "form-2"}, "b2", 2)},
                                 "batch 13"))
    first_shots = shots(world, "demo/batch-b1", {"/form": "form", "home": "home"})
    later_shots = shots(world, "demo/batch-b2", {"/form": "form-2"}, "b2")
    world.answer("prs-merged-main.json", [merged_pr(13, later, "demo/batch-b2"), merged_pr(12, first, "demo/batch-b1")])
    assert run(world.config(extra=NO_FREEZE)) == 0
    [(to, message, opened)] = world.said
    assert (to, opened) == ("@ana", 1)  # to the person, once the pull request is open
    line, _, shown = message.partition("\n")
    assert line == ("@ana the release https://github.com/acme/demo/pull/20 ships 2 changed screens: the desktop and "
                    "phone screenshots of each are below (from ana-lead)")
    assert shown.startswith("<!-- colony-attachment -->")  # no wait reads the screenshots as lines
    blob = "https://github.com/acme/demo/blob"
    assert shown.index("### /form") < shown.index("### home")
    for sha, path in ((later_shots, "b2/form-2-desktop.png"), (later_shots, "b2/form-2-phone.png"),
                      (first_shots, "b1/home-desktop.png"), (first_shots, "b1/home-phone.png")):
        assert f"({blob}/{sha}/.colony/reports/{path}?raw=true)" in shown
    assert "b1/form-desktop.png" not in shown
    assert shown.index("desktop:") < shown.index("phone:")
    assert ".png" not in git(world.clone, "ls-tree", "-r", "--name-only", "origin/main")  # the release ships no image


def test_a_release_that_changes_no_screen_sends_no_message(world):
    """Card 3862: a release whose batches walked no screen, or scored none against the taste rubric, sends nothing,
    and nor does a screenshot its shots branch doesn't hold, or a batch with no shots branch."""
    plain = world.on_main(commit(world.clone, {"b.txt": "one\n", ".colony/reports/b1/walk-1.md": "walk: pass\n"},
                                 "batch 12"))
    lost = world.on_main(commit(world.clone, {"c.txt": "two\n", **walk_report({"/form": "form"}, "b2")}, "batch 13"))
    gone = world.on_main(commit(world.clone, {"d.txt": "three\n", **walk_report({"/list": "list"}, "b3")}, "batch 14"))
    shots(world, "demo/batch-b2", {"/other": "other"}, "b2")  # not the screenshots its report names
    world.answer("prs-merged-main.json", [merged_pr(14, gone, "demo/batch-b3"), merged_pr(13, lost, "demo/batch-b2"),
                                          merged_pr(12, plain, "demo/batch-b1")])
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert len(world.created()) == 1 and world.said == []


def test_screenshots_that_cant_be_read_leave_the_release_opened(world, monkeypatch, capsys):
    """Card 3862: the message comes after the pull request is open, so a failure in it says so and stops nothing."""
    sha = world.on_main(commit(world.clone, {"b.txt": "one\n", **walk_report({"/form": "form"})}, "batch 12"))
    shots(world, "demo/batch-b1", {"/form": "form"})
    world.answer("prs-merged-main.json", [merged_pr(12, sha, "demo/batch-b1")])

    def broken(root, work):
        raise cli.ColonyError("git show failed")
    monkeypatch.setattr(release, "screens", broken)
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert len(world.created()) == 1 and world.said == []
    assert "didn't get the release's screenshots: git show failed" in capsys.readouterr().err


# The merge freeze


def test_release_freezes_the_integration_branch_for_every_lead_and_after_lifts_it(world, monkeypatch):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    config = world.config()
    before = time.time()
    assert run(config) == 0
    [held] = world.holds()
    assert (held["branch"], held["kind"], held["by"]) == ("main", "release", "ana-lead")
    assert before + 12 * 3600 - 5 <= held["until"] <= time.time() + 12 * 3600 + 5
    [(to, line, opened)] = world.said
    assert to == "@all" and opened == 0
    assert f"main is frozen until {freeze.when(held['until'])}, so only named fixes land" in line
    with pytest.raises(cli.ColonyError, match="landing ana/fix on main is paused: main is frozen for the release"):
        freeze.guard_merge(config, world.clone, "main", ["ana/fix"])
    world.answer("prs-merged-prod.json", [release_pr(20)])
    world.answer("runs.json", [])
    world.said.clear()
    monkeypatch.setattr(release, "watch", lambda config, root, branch, sleep=None: 0)
    assert run(config, after=True) == 0
    assert world.holds() == []
    assert any("main is open again after the release" in line for _, line, _ in world.said)


def test_a_release_freeze_turns_off_auto_merge_into_the_frozen_branch_and_says_so(world):
    """Audit (seen but not reported, b): GitHub merges a pull request queued with auto-merge by itself once its checks
    pass, during a freeze too, past the merge guard, which checks a merge only when an agent asks for one. The
    release's freeze now turns auto-merge off on the open pull requests into the frozen branch, and its line says so."""
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-open-main.json", [{"number": 12, "autoMergeRequest": {"mergeMethod": "SQUASH"}},
                                        {"number": 13, "autoMergeRequest": None},
                                        {"number": 14, "autoMergeRequest": {"mergeMethod": "MERGE"}}])
    (world.bin / "fail-merge-14").write_text("")
    assert run(world.config()) == 0
    merges = [call for call in world.gh_calls() if call[:2] == ["pr", "merge"]]
    assert merges == [["pr", "merge", "12", "--repo", "acme/demo", "--disable-auto"],
                      ["pr", "merge", "14", "--repo", "acme/demo", "--disable-auto"]]
    [(to, line, _)] = world.said
    assert "so only named fixes land; auto-merge is off on #12 until you turn it back on; turn auto-merge off by hand " \
           "on #14" in line


def test_a_release_with_no_freeze_leaves_auto_merge_be(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-open-main.json", [{"number": 12, "autoMergeRequest": {"mergeMethod": "SQUASH"}}])
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert not [call for call in world.gh_calls() if call[:2] == ["pr", "merge"]]


def test_release_freeze_hours_and_freeze_off_come_from_the_release_settings(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    assert run(world.config(extra="[release]\nfreeze_hours = 2\n")) == 0
    [held] = world.holds()
    assert abs(held["until"] - (time.time() + 2 * 3600)) < 10


def test_a_release_pr_that_fails_to_open_lifts_its_freeze(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    (world.bin / "fail-create").write_text("")
    with pytest.raises(cli.ColonyError, match="could not create the pull request"):
        run(world.config())
    assert world.holds() == []
    assert "main is open again: the release pull request was not opened" in world.said[-1][1]


def test_a_refused_holds_push_stops_the_release_before_its_pull_request_with_origins_reason(world):
    """Card puffin-calendar#3982: origin refused the push of refs/colony/holds, and the release said only git's
    `failed to push some refs`. It stops before the pull request, naming origin's reason and the fix, so it never
    goes out with the integration branch open."""
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    refuse_holds(world.origin)
    with pytest.raises(freeze.Refused, match="origin refused the push of refs/colony/holds, so nothing is held") as e:
        run(world.config())
    assert HOLDS_REFUSAL in str(e.value) and str(e.value).endswith(freeze.REFUSED_FIX)
    assert "failed to push some refs" not in str(e.value)
    assert world.created() == [] and world.holds() == []


def test_unreadable_holds_stop_the_release_with_a_plain_error(world, monkeypatch):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))

    def unreadable(root):
        raise freeze.Unreadable("origin can't be reached")
    monkeypatch.setattr(freeze, "read", unreadable)
    with pytest.raises(cli.ColonyError, match="merge freeze could not be read, so nothing was released"):
        run(world.config())
    assert world.created() == []


# A partial release


def test_only_releases_the_chosen_pull_requests_from_a_branch_of_their_own(world, capsys):
    twelve = world.on_main(commit(world.clone, {"b.txt": "twelve\n"}, "batch 12"))
    thirteen = world.on_main(commit(world.clone, {"c.txt": "thirteen\n"}, "batch 13"))
    world.answer("prs-merged-main.json", [merged_pr(13, thirteen, "demo/batch-three"),
                                          merged_pr(12, twelve, "demo/batch-two")])
    prod, main = git(world.origin, "rev-parse", "prod"), git(world.origin, "rev-parse", "main")
    assert run(world.config(), only=[13]) == 0
    branch = f"demo/release-{time.strftime('%Y-%m-%d')}"
    [create] = world.created()
    assert (create[create.index("--base") + 1], create[create.index("--head") + 1]) == ("prod", branch)
    assert create[create.index("--title") + 1] == "demo: release #13 into prod"
    assert git(world.origin, "show", f"{branch}:c.txt") == "thirteen"
    assert subprocess.run(["git", "cat-file", "-e", f"{branch}:b.txt"], cwd=world.origin).returncode != 0
    assert git(world.origin, "rev-parse", f"{branch}^") == prod
    assert (git(world.origin, "rev-parse", "prod"), git(world.origin, "rev-parse", "main")) == (prod, main)
    body = world.body()
    assert body.startswith("Releases a chosen part of `main` into `prod`: 1 pull request.")
    assert "## Left for a later release\n- #12 demo: batch 12, from @ana" in body
    assert world.holds() == []  # the integration branch isn't what goes out, so nothing is frozen


def test_a_partial_release_sends_the_chosen_works_screenshots_alone(world):
    """builder-70's review of #373, nit 3: the --only path sends the screens message after its own pull request
    opens, as the whole release does, with the chosen work's screens and none of the work left for later."""
    twelve = world.on_main(commit(world.clone, {"b.txt": "twelve\n", **walk_report({"home": "home"})}, "batch 12"))
    thirteen = world.on_main(commit(world.clone, {"c.txt": "thirteen\n", **walk_report({"/form": "form"}, "b2")},
                                    "batch 13"))
    shots(world, "demo/batch-two", {"home": "home"})
    chosen = shots(world, "demo/batch-three", {"/form": "form"}, "b2")
    world.answer("prs-merged-main.json", [merged_pr(13, thirteen, "demo/batch-three"),
                                          merged_pr(12, twelve, "demo/batch-two")])
    assert run(world.config(), only=[13]) == 0
    [(to, message, opened)] = world.said
    assert (to, opened) == ("@ana", 1)
    assert message.partition("\n")[0].startswith("@ana the release https://github.com/acme/demo/pull/")
    assert "ships 1 changed screen" in message
    assert f"/{chosen}/.colony/reports/b2/form-desktop.png?raw=true" in message
    assert "### home" not in message and "home-desktop.png" not in message


def test_a_second_partial_release_on_one_day_takes_the_next_name(world):
    twelve = world.on_main(commit(world.clone, {"b.txt": "twelve\n"}, "batch 12"))
    world.answer("prs-merged-main.json", [merged_pr(12, twelve, "demo/batch-two")])
    today = f"demo/release-{time.strftime('%Y-%m-%d')}"
    git(world.clone, "push", "-q", "origin", f"origin/prod:refs/heads/{today}")
    git(world.clone, "fetch", "-q", "origin")
    assert run(world.config(), only=[12]) == 0
    [create] = world.created()
    assert create[create.index("--head") + 1] == f"{today}-2"


def test_a_partial_release_pr_is_refreshed_from_its_own_chosen_work(world):
    twelve = world.on_main(commit(world.clone, {"b.txt": "twelve\n"}, "batch 12"))
    thirteen = world.on_main(commit(world.clone, {"c.txt": "thirteen\n"}, "batch 13"))
    world.answer("prs-merged-main.json", [merged_pr(13, thirteen, "demo/batch-three"),
                                          merged_pr(12, twelve, "demo/batch-two")])
    assert run(world.config(), only=[13]) == 0
    branch = f"demo/release-{time.strftime('%Y-%m-%d')}"
    world.answer("prs-open-prod.json", [release_pr(21, head=branch)])
    assert run(world.config(), refresh=True) == 0
    [edit] = [call for call in world.gh_calls() if call[:2] == ["pr", "edit"]]
    text = edit[edit.index("--body") + 1]
    assert "- #13 demo: batch 13" in text and "## Left for a later release\n- #12" in text


def test_lead_releases_that_leads_pull_requests(world):
    twelve = world.on_main(commit(world.clone, {"b.txt": "twelve\n"}, "batch 12"))
    thirteen = world.on_main(commit(world.clone, {"c.txt": "thirteen\n"}, "batch 13"))
    world.cards = {41: "ana-lead", 43: "sam-lead"}
    world.answer("prs-merged-main.json", [merged_pr(13, thirteen, "demo/batch-three", cards=(43,)),
                                          merged_pr(12, twelve, "demo/batch-two", cards=(41,))])
    assert run(world.config(), lead="me") == 0
    [create] = world.created()
    assert create[create.index("--title") + 1] == "demo: release #12 into prod"
    assert world.said == []  # only this lead's work goes, so no other lead hears of it


def test_only_refuses_a_pull_request_that_is_not_unreleased_work(world):
    twelve = world.on_main(commit(world.clone, {"b.txt": "twelve\n"}, "batch 12"))
    world.answer("prs-merged-main.json", [merged_pr(12, twelve, "demo/batch-two")])
    with pytest.raises(cli.ColonyError, match="#99 is not unreleased work"):
        run(world.config(), only=[99])
    with pytest.raises(cli.ColonyError, match="no unreleased pull request is sam-lead's"):
        run(world.config(), lead="sam-lead")
    assert world.created() == []


def test_a_chosen_pull_request_that_needs_earlier_work_stops_and_names_its_files(world):
    twelve = world.on_main(commit(world.clone, {"a.txt": "one\n"}, "batch 12"))
    thirteen = world.on_main(commit(world.clone, {"a.txt": "two\n"}, "batch 13"))
    world.answer("prs-merged-main.json", [merged_pr(13, thirteen, "demo/batch-three"),
                                          merged_pr(12, twelve, "demo/batch-two")])
    prod = git(world.origin, "rev-parse", "prod")
    with pytest.raises(cli.ColonyError, match=r"#13 doesn't apply on prod without the work before it: it conflicts "
                                              r"in a\.txt"):
        run(world.config(), only=[13])
    assert git(world.origin, "rev-parse", "prod") == prod
    assert git(world.origin, "branch", "--list", "demo/release-*") == ""
    assert world.created() == []


# After the release


def test_after_refuses_while_the_release_pr_is_open(world):
    world.answer("prs-open-prod.json", [release_pr(20)])
    with pytest.raises(cli.ColonyError, match="is still open: a person merges it first"):
        run(world.config(), after=True)
    assert git(world.origin, "rev-parse", "main") == git(world.origin, "rev-parse", "prod")


def test_after_refuses_when_no_release_was_ever_merged(world):
    with pytest.raises(cli.ColonyError, match="no release pull request into prod was merged"):
        run(world.config(), after=True)


def test_after_opens_a_pr_that_brings_the_release_back_and_watches_the_deploy_to_its_end(world, capsys):
    git(world.clone, "fetch", "-q", "origin")
    git(world.clone, "checkout", "-q", "-b", "hotfix", "origin/prod")
    fix = commit(world.clone, {"fix.txt": "a fix made on prod\n"}, "hotfix")
    git(world.clone, "push", "-q", "origin", "hotfix:prod")
    git(world.clone, "checkout", "-q", "main")
    main = world.on_main(commit(world.clone, {"b.txt": "after the release\n"}, "next batch"))
    world.answer("prs-merged-prod.json", [release_pr(20)])
    world.answer("runs.json", [{"databaseId": 7, "headSha": fix, "status": "in_progress", "conclusion": "",
                                "url": "https://github.com/acme/demo/actions/runs/7"}])
    world.answer("run.json", {"status": "completed", "conclusion": "success", "url": "x"})
    assert run(world.config(), after=True) == 0
    out = capsys.readouterr().out
    assert "bring prod into main: https://github.com/acme/demo/pull/20 (a person merges it)" in out
    assert out.strip().endswith("deploy.yml ended: success.")
    assert git(world.origin, "rev-parse", "main") == main  # Colony never pushes to the integration branch itself
    [create] = world.created()
    head = create[create.index("--head") + 1]
    assert create[create.index("--base") + 1] == "main" and head.startswith("demo/sync-prod-into-main-")
    git(world.origin, "merge-base", "--is-ancestor", fix, head)  # the release's fix is on the pull request's branch
    git(world.origin, "merge-base", "--is-ancestor", main, head)
    assert ["run", "watch", "7", "--repo", "acme/demo", "--exit-status"] in world.gh_calls()


def test_after_reports_a_failed_deploy(world, capsys):
    prod = git(world.origin, "rev-parse", "prod")
    world.answer("prs-merged-prod.json", [release_pr(20)])
    world.answer("runs.json", [{"databaseId": 8, "headSha": prod, "status": "completed", "conclusion": "failure"}])
    assert run(world.config(), after=True) == 1
    out = capsys.readouterr().out
    assert "main already holds prod: nothing to bring back" in out
    assert out.strip().endswith("deploy.yml ended: failure.")


def test_after_brings_the_release_into_each_long_lived_branch_that_lacks_it(world, capsys):
    git(world.clone, "push", "-q", "origin", "main:staging", "main:qa")
    git(world.clone, "fetch", "-q", "origin")
    git(world.clone, "checkout", "-q", "-b", "hotfix", "origin/prod")
    commit(world.clone, {"fix.txt": "a fix made on prod\n"}, "hotfix")
    git(world.clone, "push", "-q", "origin", "hotfix:prod", "hotfix:qa")  # qa holds the release already
    git(world.clone, "checkout", "-q", "main")
    world.answer("prs-merged-prod.json", [release_pr(20)])
    config = world.config(extra='[release]\nlong_lived = ["staging", "qa", "gone"]\n')
    config["project"]["deploy_workflow"] = ""
    assert run(config, after=True) == 0
    out = capsys.readouterr().out
    bases = [call[call.index("--base") + 1] for call in world.created()]
    assert bases == ["main", "staging"]
    assert "qa already holds prod: nothing to bring back" in out
    assert "gone is not on origin, so nothing was brought into it" in out
    assert out.strip().endswith("No [project] deploy_workflow is set, so there is no deploy to watch.")


# The plan


def test_dry_run_prints_each_plan_and_runs_nothing(world, capsys):
    config = world.config(extra='[release]\nlong_lived = ["staging"]\n')
    assert run(config, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "freeze main for every person's leads for 12 hours" in out
    assert "$ gh pr create --repo acme/demo --base prod --head main" in out
    assert "with a journey map, run the checks of the steps changed since prod" in out
    assert run(config, dry_run=True, full_tree=True) == 0
    assert "with a journey map, run every gate step's checks" in capsys.readouterr().out
    assert run(config, dry_run=True, after=True) == 0
    out = capsys.readouterr().out
    assert "lift the release's merge freeze on main" in out
    assert "open a pull request from demo/sync-prod-into-staging-<time> into staging" in out
    assert run(config, dry_run=True, only=[12]) == 0
    out = capsys.readouterr().out
    assert "cut demo/release-<date> from origin/prod, and copy #12 onto it" in out and "freeze" not in out
    assert world.gh_calls() == [] and world.holds() == []


# Only the repo's own pull requests, and no secret in the description


def test_a_forks_pull_request_named_after_the_integration_branch_is_never_the_release(world):
    world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    world.answer("prs-open-prod.json", [release_pr(18) | {"isCrossRepository": True}])
    world.answer("prs-merged-prod.json", [release_pr(17) | {"isCrossRepository": True}])
    with pytest.raises(cli.ColonyError, match="no release pull request into prod is open"):
        run(world.config(), refresh=True)
    with pytest.raises(cli.ColonyError, match="no release pull request into prod was merged"):
        run(world.config(), after=True)
    assert run(world.config(extra=NO_FREEZE)) == 0
    assert len(world.created()) == 1 and not [call for call in world.gh_calls() if call[:2] == ["pr", "edit"]]


def test_a_check_command_that_holds_a_secret_stays_out_of_the_description(world):
    head = world.on_main(commit(world.clone, {"b.txt": "fresh\n"}, "batch 12"))
    config = world.config(extra=NO_FREEZE)
    token = "ghp_" + "a" * 36
    ledger = checks.ledger_path(checks.colony_home(config))
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"k": {"result": "pass", "kind": "full", "commit": head, "tree": "",
                                        "command": f"GH_TOKEN={token} pytest -q", "line": "12 passed",
                                        "at": time.time()}}))
    assert run(config) == 0
    body = world.body()
    assert token not in body
    assert "- On this computer, a check whose command looked like it held a secret, so it stays out, passed" in body


# The journeys gate


GATE_MAP = """# First day

```toml
journey = "first-day"

[[steps]]
id = "a.sign-up"
name = "Sign up"
files = ["web/a.tsx"]
branches = ["a.week"]

[[steps.checks]]
says = "It signs up"
by = "web/a.test.tsx::signs up"

[[steps]]
id = "a.week"
name = "Your week"
files = ["web/b.tsx"]

[[steps.checks]]
says = "The week shows"
by = "web/b.test.tsx::shows the week"

[[steps]]
id = "a.later"
name = "Later"
status = "planned"
```

```toml
journey = "minor"
leaves_at = "a.sign-up"
returns_to = "a.week"
gate = "warn"

[[steps]]
id = "w.extra"
name = "Extra"
files = ["web/w.tsx"]

[[steps.checks]]
says = "The extra shows"
by = "web/w.test.tsx::shows the extra"
```
"""
MAPPED = {"journeys/first-day.md": GATE_MAP, "web/a.tsx": "a\n", "web/b.tsx": "b\n", "web/w.tsx": "w\n",
          "web/a.test.tsx": "test('signs up')\n", "web/b.test.tsx": "test('shows the week')\n",
          "web/w.test.tsx": "test('shows the extra')\n"}
# The runner logs each test name it runs to RAN, fails a test file with a `.fail` file beside it, and reports the
# named test's pass in TAP.
GATE_CONFIG = """[journeys]
dir = "journeys"
[journeys.runners]
"web/**/*.test.tsx" = "printf '%s\\\\n' {name} >> RAN && test ! -e {path}.fail && printf 'ok 1 - %s\\\\n' {name}"
"""
WEEK = "web/b.test.tsx::shows the week"


def gated(world, freeze_on: bool = False) -> dict:
    return world.config(extra=("" if freeze_on else NO_FREEZE) +
                        GATE_CONFIG.replace("RAN", (world.tmp / "ran.txt").as_posix()))


def mapped(world) -> str:
    """The map and its steps' files, released already: on origin's main and prod alike."""
    sha = commit(world.clone, MAPPED, "the map")
    git(world.clone, "push", "-q", "origin", "main", "main:prod")
    return sha


def ran(world) -> list[str]:
    path = world.tmp / "ran.txt"
    return path.read_text().splitlines() if path.exists() else []


def test_an_unproven_gate_step_stops_the_release_naming_its_check_before_any_freeze(world):
    from colony import journeys

    mapped(world)
    world.on_main(commit(world.clone, {"web/a.tsx": "changed\n", "web/a.test.tsx.fail": ""}, "batch 12"))
    with pytest.raises(cli.ColonyError) as stopped:
        run(gated(world, freeze_on=True))
    said = str(stopped.value)
    assert "a.sign-up is failing: web/a.test.tsx::signs up failed" in said
    assert f"a.week is unobserved: {WEEK} has never run" in said
    assert "w.extra" not in said and "a.later" not in said and "colony release --full-tree" in said
    assert ran(world) == ["signs up"]  # the changed step's check alone
    assert world.created() == [] and world.holds() == []
    assert [r["result"] for r in journeys.read_runs(gated(world))["web/a.test.tsx::signs up"]] == ["fail"]


def test_a_gate_check_whose_latest_run_fails_stops_the_release_though_it_passed_before_on_the_same_tree(world):
    """Review of 0.20.0: a pass then a failure on one tree read intermittent, and intermittent stopped nothing."""
    from colony import journeys

    mapped(world)
    head = world.on_main(commit(world.clone, {"web/a.tsx": "changed\n", "web/a.test.tsx.fail": ""}, "batch 12"))
    config = gated(world, freeze_on=True)
    journeys.record_runs(config, {"web/a.test.tsx::signs up": {"result": "pass", "commit": head, "at": 1.0,
                                                               "tree": git(world.clone, "rev-parse", "HEAD^{tree}")}})
    with pytest.raises(cli.ColonyError) as stopped:
        run(config)
    assert ("a.sign-up is failing: web/a.test.tsx::signs up failed in its latest run, after passing on the same "
            "code: intermittent, and failing until it passes") in str(stopped.value)
    assert world.created() == [] and world.holds() == []


def test_the_full_tree_counts_only_clean_runs_on_the_head():
    from colony import journeys

    step = journeys.Step("a.b", "j", "p", 1, checks=[journeys.Check("one", by="web/a.test.tsx::one")])
    dirty = {"web/a.test.tsx::one": [{"result": "pass", "commit": "h", "dirty": True, "at": 2.0}]}
    assert release.full_tree(dirty, [step], "h") is None  # uncommitted changes count for nothing, totals included
    clean = {"web/a.test.tsx::one": [{"result": "fail", "commit": "h", "at": 1.0}, *dirty["web/a.test.tsx::one"]]}
    assert release.full_tree(clean, [step], "h") == {"passed": 0, "of": 1, "at": 1.0}
    assert release.full_tree(clean, [step], "other") is None


def test_full_tree_runs_every_gate_step_and_an_intermittent_or_warn_step_is_named_without_stopping(world):
    from colony import journeys

    mapped(world)
    head = world.on_main(commit(world.clone, {"web/w.tsx": "changed\n", "web/w.test.tsx.fail": ""}, "batch 12"))
    config = gated(world)
    # The week's check failed once before on this same code, so its pass makes it intermittent.
    journeys.record_runs(config, {WEEK: {"result": "fail", "commit": head, "at": 1.0,
                                         "tree": git(world.clone, "rev-parse", "HEAD^{tree}")}})
    assert run(config, full_tree=True) == 0
    assert sorted(ran(world)) == ["shows the extra", "shows the week", "signs up"]
    body = world.body()
    assert f"- The full tree ran on `{head[:9]}` at " in body and ": all 2 checks passed." in body
    assert "- Intermittent, which does not stop the release, and its card must be open: a.week." in body
    assert "- Not verified on a `warn` journey, which does not stop the release: w.extra." in body
    assert f"- verified `a.sign-up` Sign up, last checked on `{head[:7]}`\n" in body
    assert (f"- failing `w.extra` Extra, last checked on `{head[:7]}` (warn): web/w.test.tsx::shows the extra failed"
            in body)
    assert "a.later" not in body  # a planned step never gates


def test_refresh_runs_the_full_tree_once_at_the_open_releases_head_and_says_when(world):
    from colony import journeys

    base = mapped(world)
    config = gated(world)
    journeys.record_runs(config, {WEEK: {"result": "pass", "commit": base, "tree": "t0", "at": 1.0}})
    head = world.on_main(commit(world.clone, {"web/a.tsx": "changed\n"}, "batch 12"))
    assert run(config) == 0
    assert ran(world) == ["signs up"]  # the week kept the state of its last run
    body = world.body()
    assert f"- The full tree has not run on `{head[:9]}` yet: `colony release --refresh` runs it" in body
    assert f"- verified `a.week` Your week, last checked on `{base[:7]}`" in body
    world.answer("prs-open-prod.json", [release_pr(19)])
    assert run(config, refresh=True) == 0
    assert sorted(ran(world)) == ["shows the week", "signs up", "signs up"]
    [edit] = [call for call in world.gh_calls() if call[:2] == ["pr", "edit"]]
    refreshed = edit[edit.index("--body") + 1]
    assert f"- The full tree ran on `{head[:9]}` at " in refreshed and ": all 2 checks passed." in refreshed
    assert f"- verified `a.week` Your week, last checked on `{head[:7]}`" in refreshed
    assert run(config, refresh=True) == 0
    assert len(ran(world)) == 3  # the full tree runs once at a head
