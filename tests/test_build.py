"""Tests for colony build, the default path: temporary git repositories, a stub `claude` that plays the builder, the
reviewer, the builder's resumed session and the walker by its arguments, and a stub `gh` that logs every call."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from colony import batch, build, checks, cli, cycle
from test_batch import RUBRIC, commit, git

CLAUDE_STUB = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys, uuid
from pathlib import Path

argv = sys.argv[1:]
prompt = argv[argv.index("-p") + 1]
flags = lambda name: os.environ.get(name, "").split(",")
build_mode, review_mode, fix_mode = flags("STUB_BUILD"), flags("STUB_REVIEW"), flags("STUB_FIX")
resume = argv[argv.index("--resume") + 1] if "--resume" in argv else ""
events, message = [], [0]


def out(data):
    events.append(data)


def turn(parts, parent=None, tokens=100):
    message[0] += 1
    out({"type": "assistant", "parent_tool_use_id": parent, "message": {
        "id": f"m{message[0]}-{uuid.uuid4().hex[:6]}", "content": parts,
        "usage": {"input_tokens": 3, "output_tokens": tokens, "cache_read_input_tokens": 1000,
                  "cache_creation_input_tokens": 200}}})


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()


def write_commit(checkout, path, text, message_text):
    target = Path(checkout, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", message_text)


def subagent_review(checkout, base, head, tool_id, findings=()):
    turn([{"type": "tool_use", "id": tool_id, "name": "Task",
           "input": {"prompt": "Read the review brief at /r/review-subagent.md and follow it."}}])
    turn([{"type": "tool_use", "id": tool_id + "-x", "name": "Bash",
           "input": {"command": f"git diff {base}..{head}"}}], parent=tool_id, tokens=40)
    reply = {"reviewed_base": base, "reviewed_head": head, "findings": list(findings), "verdicts": []}
    out({"type": "user", "parent_tool_use_id": None, "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": json.dumps(reply)}]}]}})


# Real streams hold events whose `message` is no mapping, as Claude Code 2.1.309 writes a refused call
out({"type": "system", "subtype": "permission_denied", "tool_name": "Bash", "tool_use_id": "denied-1",
     "decision_reason_type": "subcommandResults", "message": "Permission to use Bash with command cat x has been denied."})
out({"type": "user", "message": {"role": "user", "content": "a prompt given as one string"}})
role, reply = "builder", {}
if prompt.startswith("Read your brief at"):
    brief = Path(prompt.split(" at ", 1)[1].split(" and follow")[0]).read_text()
    checkout = re.search(r"Work only in (\S+), on its branch", brief)[1]
    base = re.search(r"which starts at (\w+)", brief)[1]
    sid = "sess-build"
    turn([{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "brief.md"}}])
    if "nothing" not in build_mode:
        path = os.environ.get("STUB_FILE", "feature.txt")
        write_commit(checkout, path, os.environ.get("STUB_TEXT", "built\n"), "build: the feature")
    if "you may start sub-agents with the Task tool" in brief and "fan-out" in build_mode:
        for n in (1, 2):  # two builders at once, one per card, then their results
            turn([{"type": "tool_use", "id": f"fan-{n}", "name": "Task", "input": {"prompt": f"card {n}"}}])
        for n in (1, 2):
            turn([{"type": "tool_use", "id": f"fan-{n}-x", "name": "Edit", "input": {"file_path": f"m{n}.py"}}],
                 parent=f"fan-{n}", tokens=500)
        for n in (1, 2):
            out({"type": "user", "parent_tool_use_id": None, "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"fan-{n}", "content": "card done"}]}})
    if "start exactly one sub-agent" in brief and "skip-review" not in build_mode:
        first = git(checkout, "rev-parse", "HEAD")
        subagent_review(checkout, base, first, "task-1")
        if "stale-proof" in build_mode:
            write_commit(checkout, "late.txt", "after the review\n", "build: a change after the review")
    reply = {"status": "DONE", "summary": "built the feature", "commits": [], "answers": []}
elif prompt.startswith("Read your review brief at"):
    role = "reviewer"
    path = Path(prompt.split(" at ", 1)[1].split(" and follow")[0])
    brief = path.read_text()
    rnd = int(re.search(r"review-(\d+)\.md", path.name)[1])
    base, head = re.search(r"Set `reviewed_base` to (\w+) and `reviewed_head` to (\w+), exactly", brief).groups()
    diff = re.search(r"in (\S+\.diff)", brief)[1]
    sid = resume or f"sess-review-{uuid.uuid4().hex[:8]}"
    if "no-read" not in review_mode:
        turn([{"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": diff}}])
    earlier = re.findall(r"^- (\S+) \((?:blocking|minor)\)", brief, re.M)
    finding = lambda severity: {"id": "f1", "severity": severity, "file": "feature.txt", "line": 1,
                                "what_goes_wrong": f"a {severity} defect", "smallest_fix": "change it"}
    findings = []
    if rnd == 1 and "minor" in review_mode:
        findings = [finding("minor")]
    if rnd == 1 and ("blocking" in review_mode or "stubborn" in review_mode):
        findings = [finding("blocking")]
    state = "open" if "stubborn" in review_mode else "resolved"
    reply = {"reviewed_base": base, "reviewed_head": base if "wrong-head" in review_mode else head,
             "findings": findings, "verdicts": [{"id": i, "state": state, "why": "read the fix"} for i in earlier]}
elif resume:
    sid = resume
    checkout = os.getcwd()
    if prompt.startswith("Round 2: code found no proof") or prompt.startswith("Round 2: the checks fail"):
        if "skip-review" not in build_mode and "no-second-proof" not in build_mode:
            head = git(checkout, "rev-parse", "HEAD")
            base = re.search(r"or from (\w+) when none did", prompt)[1]
            subagent_review(checkout, base, head, "task-2")
        reply = {"status": "DONE", "summary": "proved", "answers": []}
    else:
        found = re.search(r"found the problems in (\S+)\. Read it", prompt)[1]
        ids = re.findall(r"^## (\S+) \(", Path(found).read_text(), re.M)
        if "decline" in fix_mode:
            answers = [{"id": i, "action": "declined", "reason": "feature.txt is written once, so no input reaches it"}
                       for i in ids]
        else:
            write_commit(checkout, os.environ.get("STUB_FIX_FILE") or os.environ.get("STUB_FILE", "feature.txt"),
                         os.environ.get("STUB_FIXED", "fixed\n"), "fix: the findings")
            answers = [{"id": i, "action": "fixed", "reason": "changed it"} for i in ids]
        reply = {"answers": answers}
else:
    role = "walker"
    sid = "sess-walk"
    report = re.search(r"Write your report to (\S+):", prompt)[1]
    Path(report).write_text(os.environ.get("STUB_WALK", "walk: pass\n"))
# Claude Code reports a session's cost and modelUsage as its totals so far, across its resumes.
ledger = Path(os.environ["STUB_LOG"] + ".sessions.json")
spent = json.loads(ledger.read_text()) if ledger.exists() else {}
spent[sid] = spent.get(sid, 0) + 1
ledger.write_text(json.dumps(spent))
runs = spent[sid]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps({"role": role, "argv": argv, "resume": resume, "prompt": prompt,
                          "config_dir": os.environ.get("CLAUDE_CONFIG_DIR", ""),
                          "colony_session": os.environ.get("COLONY_SESSION", "")}) + "\n")
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid, "model": "m-stub", "tools": []}))
for data in events:
    print(json.dumps({**data, "session_id": sid}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "num_turns": 3,
                  "duration_ms": 1500, "total_cost_usd": 0.25 * runs, "result": "done", "structured_output": reply,
                  "permission_denials": [{"tool_name": "Bash", "tool_use_id": "denied-1", "tool_input": {}}],
                  "subagent_stats": {"spawned": 0, "completed": 0}, "terminal_reason": "completed",
                  "model_usage_since_last_result": {"m-stub": {"outputTokens": 1000}},
                  "modelUsage": {"m-stub": {"inputTokens": 10 * runs, "outputTokens": 1000 * runs,
                                            "cacheReadInputTokens": 9000 * runs,
                                            "cacheCreationInputTokens": 2000 * runs}},
                  "usage": {"input_tokens": 10, "output_tokens": 300, "cache_read_input_tokens": 9000,
                            "cache_creation_input_tokens": 2000}}))
'''

GH_STUB = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["STUB_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
state = Path(os.environ["STUB_GH_LOG"] + ".pr.json")
pr = json.loads(state.read_text()) if state.exists() else {"draft": os.environ.get("STUB_GH_READY") != "1"}
if args[:1] == ["api"] and args[1].endswith("/pulls") and "POST" in args:
    if os.environ.get("STUB_GH_POST_FAILS"):
        sys.exit("a pull request for this branch already exists")
    pr["head"] = next(a for a in args if a.startswith("head="))[5:]
    print(json.dumps({"number": 7, "html_url": "https://example.test/pull/7"}))
elif args[:2] == ["pr", "list"]:
    branch = args[args.index("--head") + 1]
    pr["head"] = branch
    print(json.dumps([{"number": 7, "isDraft": False, "url": "https://example.test/pull/7"}]))
    pr["draft"] = False
elif args[:2] == ["pr", "view"]:
    sha = subprocess.run(["git", "--git-dir", os.environ["STUB_ORIGIN"], "rev-parse", f"refs/heads/{pr.get('head')}"],
                         capture_output=True, text=True).stdout.strip()
    print(json.dumps({"headRefOid": os.environ.get("STUB_GH_HEAD") or sha, "isDraft": pr["draft"]}))
elif args[:2] == ["pr", "ready"]:
    pr["draft"] = "--undo" in args
state.write_text(json.dumps(pr))
'''

MAP = """# Week

```toml
journey = "week"

[[steps]]
id = "week.import"
name = "Import a calendar"
files = ["services/calendar.py"]

[[steps.checks]]
says = "An imported event opens"
by = "walk"
```
"""


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """Each test's home folder is its own, so the gate record a ready build writes (batch.record_gate) never reaches
    the real ~/.colony."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for key, value in {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)  # git's own identity, which a home of its own lacks
    return home


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone of a bare origin on main, with a doc, a service and a Python module."""
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    origin, clone = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    commit(clone, {"docs/guide.md": "# Guide\n", "services/calendar.py": "def events():\n    return []\n",
                   "app.py": "import os\n\n\ndef total(xs):\n    \"\"\"Add them up.\"\"\"\n    return sum(xs)  # all\n",
                   "journeys/week.md": MAP}, "base")
    git(clone, "remote", "add", "origin", str(origin))
    git(clone, "push", "-q", "origin", "main")
    git(clone, "fetch", "-q", "origin")
    return clone


def make_config(tmp_path, extra: str = "") -> dict:
    """A colony.toml with the headless pilot on, loaded as the command line loads it."""
    roles = "\n".join(f'{role} = {{ model = "m-{role}", effort = "low" }}' for role in cli.ROLES)
    (tmp_path / "colony.toml").write_text(f'''
[project]
name = "demo"
repo = "example/demo"
base = "main"
worktrees = "{(tmp_path / 'wt').as_posix()}"
checks = "true"
[accounts.one]
config_dir = "{(tmp_path / 'account').as_posix()}"
person = "pat"
[roles]
{roles}
[gate]
rubric = {RUBRIC!r}
max_rounds = 3
walk = true
[budget]
provider_dollars = 0
[build]
builders = "headless"
{extra}
''')
    return cli.load_config(tmp_path / "colony.toml")


@pytest.fixture
def config(tmp_path):
    return make_config(tmp_path)


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    """The stub claude and gh first on PATH; returns the files they log to."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("claude", CLAUDE_STUB), ("gh", GH_STUB)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    logs = {"claude": tmp_path / "claude.log", "gh": tmp_path / "gh.log"}
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(logs["claude"]))
    monkeypatch.setenv("STUB_GH_LOG", str(logs["gh"]))
    monkeypatch.setenv("STUB_ORIGIN", str(tmp_path / "origin.git"))
    return logs


PLAN = '''request = """add the feature, and keep the old behaviour for empty input"""
constraints = ["no new dependency"]

[[cards]]
title = "The feature"
task = "Write feature.txt."
done_when = ["feature.txt exists"]
checks = ["{check}"]
'''


def write_plan(tmp_path, check: str = "test -f feature.txt", extra: str = "") -> Path:
    path = tmp_path / "bunch.toml"
    path.write_text(PLAN.replace("{check}", check) + extra)
    return path


def args_for(plan: Path, repo: Path, **more) -> Namespace:
    values = {"plan": str(plan) if plan else None, "request": None, "base": None, "name": None, "review": None, "from_branch": None, "person": None, "account": None,
              "status": None, "follow": None, "pause": None, "go_on": None, "stop": None, "dry_run": False,
              "repo": str(repo)}
    return Namespace(**{**values, **more})


def run(config, tmp_path, repo, **more) -> tuple[int, dict]:
    code = build.run_build(config, args_for(more.pop("plan", None) or write_plan(tmp_path), repo, **more))
    record = json.loads((tmp_path / "wt" / f"demo-build-{more.get('name') or 'bunch'}-reports" /
                         "record.json").read_text())
    return code, record


def claude_calls(stubs) -> list[dict]:
    return [json.loads(line) for line in stubs["claude"].read_text().splitlines()] if stubs["claude"].exists() else []


def gh_calls(stubs) -> list[list[str]]:
    return [json.loads(line) for line in stubs["gh"].read_text().splitlines()] if stubs["gh"].exists() else []


def no_issue_comments(stubs) -> bool:
    """No gh call this path made writes a comment on an issue or pull request."""
    return not any(call[:2] in (["issue", "comment"], ["pr", "comment"]) or
                   any(re.search(r"issues/\d+/comments", arg) for arg in call) for call in gh_calls(stubs))


# The plan and the switch


def test_a_plan_reads_its_words_cards_and_checks_and_refuses_what_it_lacks(tmp_path):
    plan = build.read_plan(write_plan(tmp_path, extra="issue = 41\nsteps = [\"week.import\"]\n"))
    assert plan.request == "add the feature, and keep the old behaviour for empty input"
    assert plan.constraints == ["no new dependency"]
    card = plan.cards[0]
    assert (card.title, card.checks, card.issue, card.steps) == ("The feature", ["test -f feature.txt"], 41,
                                                                 ["week.import"])
    for text, said in (('[[cards]]\ntitle = "x"\n', "no `request`"), ('request = "r"\n', "no `[[cards]]`"),
                       ('request = "r"\n[[cards]]\ntask = "x"\n', "card 1 needs a `title`"),
                       ('request = "r"\n[[cards]]\ntitle = "x"\nissue = "41"\n', "issue number")):
        (tmp_path / "bad.toml").write_text(text)
        with pytest.raises(cli.ColonyError, match=re.escape(said)):
            build.read_plan(tmp_path / "bad.toml")


def test_build_runs_only_with_the_headless_pilot_on_and_pane_builders_stay_the_default(tmp_path, repo):
    config = make_config(tmp_path, 'review = "session"').copy()
    config["build"] = {}
    assert build.settings(config)["builders"] == "panes"
    with pytest.raises(cli.ColonyError, match='builders = "headless"'):
        build.run_build(config, args_for(write_plan(tmp_path), repo))
    with pytest.raises(cli.ColonyError, match="review is"):
        build.settings({"build": {"review": "lead"}})
    with pytest.raises(cli.ColonyError, match="risk is"):
        build.settings({"build": {"risk": {"lines": "many"}}})


def test_the_command_line_takes_build_with_its_plan_and_its_controls():
    run = cli.build_parser().parse_args(["build", "plan.toml", "--review", "subagent", "--name", "b2"])
    assert (run.plan, run.review, run.name, run.run) == ("plan.toml", "subagent", "b2", build.run_build)
    assert cli.build_parser().parse_args(["build", "--stop", "b2"]).stop == "b2"
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["build", "--stop", "b2", "--pause", "b2"])


# The default path, end to end


def test_a_clean_build_is_ready_with_a_draft_first_one_evidence_record_and_no_issue_comment(
        tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("COLONY_SESSION", "pat-main-lead")  # the lead's session runs the command
    code, record = run(config, tmp_path, repo)
    assert (code, record["status"]) == (0, build.READY), record["why"]
    calls = claude_calls(stubs)
    assert [c["role"] for c in calls] == ["builder", "reviewer"]
    builder, reviewer = calls
    # The builder: headless, on the picked account, a short prompt pointing at its brief, with its context cut.
    assert builder["prompt"].startswith("Read your brief at ") and len(builder["prompt"]) < 300
    assert builder["config_dir"] == config["accounts"]["one"]["config_dir"]
    assert builder["colony_session"] == "build-bunch"  # a Colony identity of its own, never the lead's
    argv = builder["argv"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write"
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--json-schema", "--disallowedTools"):
        assert flag in argv
    assert "Task" in argv[argv.index("--disallowedTools"):]
    brief = Path(builder["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
    assert "add the feature, and keep the old behaviour for empty input" in brief
    assert "`test -f feature.txt`" in brief and "no new dependency" in brief
    # The reviewer: a fresh session, read tools only, its findings in the schema.
    rargv = reviewer["argv"]
    assert rargv[rargv.index("--tools") + 1] == "Read,Bash" and "--json-schema" in rargv and not reviewer["resume"]
    rbrief = Path(reviewer["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
    assert "add the feature, and keep the old behaviour for empty input" in rbrief and "no new dependency" in rbrief
    # GitHub: one draft, one evidence record as the body, the ready mark, and nothing else.
    gh = gh_calls(stubs)
    assert [call[:3] for call in gh] == [["api", "repos/example/demo/pulls", "-X"], ["pr", "view", "7"],
                                         ["api", "-X", "PATCH"], ["api", "-X", "POST"], ["pr", "ready", "7"]]
    assert "draft=true" in gh[0]
    # The review status, on the exact commit reviewed: a later push leaves the new head without it.
    assert gh[3][3] == f"repos/example/demo/statuses/{record['final_head']}"
    assert "state=success" in gh[3] and f"context={build.REVIEW_CONTEXT}" in gh[3]
    assert record["review_status"]["sha"] == record["final_head"]
    body = next(arg for arg in gh[2] if arg.startswith("body="))
    assert body.startswith("body=status: ready: ") and "| review 1 (1 reviewer(s)) |" in body
    assert no_issue_comments(stubs)
    # The pushed branch holds the builder's commit, and the record times draft and ready apart.
    assert git(repo, "ls-remote", "origin", "demo/build-bunch").strip()
    assert 0 < record["draft_seconds"] <= record["ready_seconds"]
    assert [s["role"] for s in record["sessions"]] == ["builder", "reviewer"]
    assert record["sessions"][0]["tokens"] == {"input": 10, "output": 300, "cache_read": 9000, "cache_write": 2000}
    assert record["sessions"][0]["dollars"] == 0.25 and record["pushes"] == 1 and record["retries"] == 0
    assert sum(c["write"] for c in record["github"]) == 4 and len(record["github"]) == 5
    assert {s["step"] for s in record["steps"]} >= {"worktree", "build", "checks-1", "draft", "review-1", "evidence"}
    assert record["checks"][0]["result"] == "pass" and "test -f feature.txt" in record["checks"][0]["cmd"]


def test_a_blocking_finding_goes_back_to_the_same_session_and_its_fix_alone_is_read_again(
        tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "blocking")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    calls = claude_calls(stubs)
    assert [c["role"] for c in calls] == ["builder", "reviewer", "builder", "reviewer"]
    assert calls[2]["resume"] == "sess-build"  # the same builder session, resumed
    first, second = record["reviews"]
    assert first["base"] == record["base"] and second["base"] == first["head"] != second["head"]
    assert second["verdicts"] == [{"id": "1-f1", "state": "resolved", "why": "read the fix"}]
    assert [c["run"] for c in record["checks"]] == [1, 2] and record["pushes"] == 2
    assert [s["kind"] for s in record["sessions"]] == ["new", "new", "resume", "resume"]  # both reviewer and builder
    assert no_issue_comments(stubs)


def test_a_finding_declined_with_a_reason_is_recorded(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "minor")
    monkeypatch.setenv("STUB_FIX", "decline")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    assert record["answers"] == [{"round": 1, "id": "1-f1", "action": "declined",
                                  "reason": "feature.txt is written once, so no input reaches it"}]
    body = next(arg for call in gh_calls(stubs) for arg in call if arg.startswith("body=status"))
    assert "builder: declined: feature.txt is written once, so no input reaches it — closed" in body
    assert len(record["reviews"]) == 1  # a minor finding declined with nothing changed needs no second read


def test_a_third_round_becomes_needs_the_person(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "stubborn")
    code, record = run(config, tmp_path, repo)
    assert (code, record["status"]) == (3, build.PERSON)
    assert "a third round is the person's call" in record["why"]
    assert len(record["reviews"]) == build.MAX_ROUNDS
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer", "builder", "reviewer"]
    assert record["ready_seconds"] is None
    assert ["pr", "ready", "7"] not in [call[:3] for call in gh_calls(stubs)]


def test_failing_checks_go_back_to_the_builder_and_its_fix_is_reviewed(tmp_path, repo, config, stubs, monkeypatch):
    plan = write_plan(tmp_path, check="grep -q fixed feature.txt")
    code, record = run(config, tmp_path, repo, plan=plan)
    assert record["status"] == build.READY, record["why"]
    assert [c["result"] for c in record["checks"]] == ["fail", "pass"]
    assert record["answers"][0]["id"].startswith("c")
    assert len(record["reviews"]) == 2  # the fix of a failing check is read too


def test_a_builder_that_commits_nothing_is_blocked_with_no_pull_request(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "nothing")
    code, record = run(config, tmp_path, repo)
    assert (code, record["status"]) == (1, build.BLOCKED)
    assert "committed nothing" in record["why"] and gh_calls(stubs) == []


# Proof of review


def test_a_review_the_session_skipped_is_never_recorded_as_ready(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path, 'review = "subagent"')
    monkeypatch.setenv("STUB_BUILD", "skip-review")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and record["ready_seconds"] is None
    assert "started no reviewer sub-agent" in record["why"] and record["reviews"] == []
    assert ["pr", "ready", "7"] not in [call[:3] for call in gh_calls(stubs)]
    # Code asked once for the proof, in the same session, then stopped asking.
    assert [(c["role"], c["resume"]) for c in claude_calls(stubs)] == [("builder", ""), ("builder", "sess-build")]


def test_a_subagent_review_proven_from_the_sessions_own_stream_makes_it_ready(tmp_path, repo, stubs):
    config = make_config(tmp_path, 'review = "subagent"')
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    argv = claude_calls(stubs)[0]["argv"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write,Task"
    assert "Task" not in argv[argv.index("--disallowedTools"):]
    (review,) = record["reviews"]
    assert (review["placement"], review["base"], review["why"]) == ("subagent", record["base"], "")
    assert record["sessions"][0]["subagents"]["task-1"]["tool_calls"] == 1
    assert record["sessions"][0]["subagents"]["task-1"]["tokens"]["output"] == 40


def test_proof_of_review_that_does_not_cover_the_final_head_is_rejected(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path, 'review = "subagent"')
    # The sub-agent read the first commit, a second commit came after it, and asked again the builder proves nothing.
    monkeypatch.setenv("STUB_BUILD", "stale-proof,no-second-proof")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and "no proven review reaches the final head" in record["why"]
    first = record["reviews"][0]
    assert first["why"] == "" and first["head"] != git(tmp_path / "wt" / "demo-build-bunch", "rev-parse", "HEAD")
    assert ["pr", "ready", "7"] not in [call[:3] for call in gh_calls(stubs)]
    # Given the review of the rest, the same build is ready: the second proof chains from the base to the new head.
    monkeypatch.setenv("STUB_BUILD", "stale-proof")
    code, record = run(config, tmp_path, repo, name="b2")
    assert record["status"] == build.READY, record["why"]
    assert [r["base"] for r in record["reviews"]] == [record["base"], record["base"]]
    # Without that second review, a proof of an older head counts for nothing.
    b = Namespace(base_sha="base0")
    reviews = [{"round": 1, "base": "base0", "head": "head1", "why": ""}]
    assert build.covered(b, reviews, "head1") == ""
    assert "no proven review reaches the final head" in build.covered(b, reviews, "head2")
    assert "not proven" in build.covered(b, [{**reviews[0], "why": "no read"}], "head1")
    assert "reaches" in build.covered(b, [{"round": 1, "base": "other", "head": "head1", "why": ""}], "head1")


def test_a_reviewer_reply_naming_another_head_is_no_proof(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "wrong-head")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and "not the range it was given" in record["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer", "reviewer"]  # one more try, then stop
    assert record["ready_seconds"] is None


def test_a_reviewer_whose_stream_shows_no_read_of_the_diff_is_no_proof(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "no-read")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and "no read of the diff" in record["why"]


def test_valid_review_checks_every_field_itself():
    good = {"reviewed_base": "a" * 40, "reviewed_head": "b" * 40, "findings": [], "verdicts": []}
    assert build.valid_review(good, "a" * 40, "b" * 40) == ""
    assert build.valid_review({**good, "reviewed_head": "bbbbbbb"}, "a" * 40, "b" * 40) == ""
    assert "not the range" in build.valid_review({**good, "reviewed_head": "bbb"}, "a" * 40, "b" * 40)
    assert "schema" in build.valid_review({**good, "findings": [{"id": "f1", "severity": "huge", "file": "x",
                                                                 "what_goes_wrong": "y"}]}, "a" * 40, "b" * 40)
    assert "no structured reply" in build.valid_review(None, "a", "b")


# The rules in code


def change_and_exempt(repo, config, files: dict, delete: str = "") -> str:
    base = git(repo, "rev-parse", "HEAD")
    if delete:
        git(repo, "rm", "-q", delete)
    for name, text in files.items():
        Path(repo, name).parent.mkdir(parents=True, exist_ok=True)
        Path(repo, name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change")
    try:
        return build.exemption(config, repo, base, "HEAD")
    finally:
        git(repo, "reset", "-q", "--hard", base)


APP_TEXT = "import os\n\n\ndef total(xs):\n    \"\"\"Add them up.\"\"\"\n    return sum(xs)  # all\n"


def test_only_docs_and_python_comments_are_exempt_from_review(repo, config):
    assert "documentation" in change_and_exempt(repo, config, {"docs/guide.md": "# Guide\n\nMore words.\n"})
    assert "comments" in change_and_exempt(repo, config, {"app.py": APP_TEXT.replace("# all", "# every one")
                                                          + "# a closing note\n"})


@pytest.mark.parametrize("files, delete", [
    ({"app.py": APP_TEXT.replace("sum(xs)", "sum(xs) + 1")}, ""),  # one token of code
    ({"app.py": APP_TEXT.replace("Add them up.", "Add them all up.")}, ""),  # a docstring is code
    ({"app.py": APP_TEXT.replace("import os", "import sys")}, ""),
    ({"app.py": "#!/usr/bin/env python3\n" + APP_TEXT}, ""),  # a #! line changes how it runs
    ({"app.py": "# -*- coding: latin-1 -*-\n" + APP_TEXT}, ""),  # an encoding line changes how it reads
    ({"app.py": APP_TEXT + "x = 1  # noqa\n"}, ""),
    ({"web/app.js": "// a comment\n"}, ""),  # a language with no reader here is code
    ({"new.py": "# only a comment\n"}, ""),  # an added file
    ({}, "app.py"),  # a deleted one
    ({"docs/guide.md": "# Guide\nchanged\n", "services/calendar.py": "def events():\n    return [1]\n"}, ""),
    ({"docs/auth-flow.md": "# x\n", ".github/workflows/ci.yml": "on: push\n"}, ""),  # a risk path
    ({"app.py": APP_TEXT.replace("    return", "\treturn")}, ""),  # indentation is code in Python
])
def test_the_exemption_cannot_be_reached_by_a_code_change(repo, config, files, delete):
    assert change_and_exempt(repo, config, files, delete) == ""


def test_no_single_character_change_to_python_code_is_exempt(repo, config):
    """Every one-character change outside the comment, one by one: none is exempt."""
    code = APP_TEXT.split("#")[0]
    tried = 0
    for i, char in enumerate(code):
        if char in " \n":
            continue
        mutated = code[:i] + ("x" if char != "x" else "y") + code[i + 1:] + "#" + APP_TEXT.split("#", 1)[1]
        assert change_and_exempt(repo, config, {"app.py": mutated}) == "", (i, char)
        tried += 1
    assert tried > 30


def test_a_docs_only_build_runs_no_reviewer_by_the_rule(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_FILE", "docs/new-page.md")
    plan = write_plan(tmp_path, check="test -f docs/new-page.md")
    code, record = run(config, tmp_path, repo, plan=plan)
    assert record["status"] == build.READY, record["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder"]
    (review,) = record["reviews"]
    assert review["placement"] == "rule" and "documentation" in review["exempt"]


def test_risk_flags_are_data(repo, config, tmp_path):
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, {"db/migrations/0002_add.sql": "alter table events add column x int;\n"}, "migration")
    assert any(flag.startswith("migrations:") for flag in build.risk_flags(config, repo, base, "HEAD"))
    git(repo, "reset", "-q", "--hard", base)
    commit(repo, {"services/calendar.py": "".join(f"x{n} = {n}\n" for n in range(210))}, "big")
    assert build.risk_flags(config, repo, base, "HEAD") == ["212 changed code lines, at or past 200"]
    higher = make_config(tmp_path, "risk = { lines = 500 }")
    assert build.risk_flags(higher, repo, base, "HEAD") == []
    git(repo, "reset", "-q", "--hard", base)


def test_risk_flagged_work_gets_two_reviewers_at_once_and_waits_for_the_persons_yes(
        tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_FILE", "db/migrations/0002_add.sql")
    monkeypatch.setenv("STUB_TEXT", "alter table events add column x int;\n")
    plan = write_plan(tmp_path, check="test -f db/migrations/0002_add.sql")
    code, record = run(config, tmp_path, repo, plan=plan)
    assert (code, record["status"]) == (3, build.PERSON)
    assert "risk-flagged" in record["why"] and "the person's yes" in record["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer", "reviewer"]
    assert record["reviews"][0]["seats"] == 2 and record["ready_seconds"] is None
    assert sorted(s["label"] for s in record["sessions"] if s["role"] == "reviewer") == ["review-1a", "review-1b"]


# The walk


def test_a_service_change_that_feeds_a_journey_walks_it(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path, '[journeys]\ndir = "journeys"')
    monkeypatch.setenv("STUB_FILE", "services/calendar.py")
    monkeypatch.setenv("STUB_TEXT", "def events():\n    return ['standup']\n")
    plan = write_plan(tmp_path, check="grep -q standup services/calendar.py")
    code, record = run(config, tmp_path, repo, plan=plan)
    assert record["status"] == build.READY, record["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer", "walker"]
    (walked,) = record["walks"]
    assert (walked["steps"], walked["result"]) == (["week.import"], "pass")
    walker = claude_calls(stubs)[2]
    assert "week.import" in walker["prompt"]


def test_a_change_that_feeds_no_journey_walks_nothing_and_a_failed_walk_blocks(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path, '[journeys]\ndir = "journeys"')
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.READY and record["walks"] == []
    assert "walker" not in [c["role"] for c in claude_calls(stubs)]
    monkeypatch.setenv("STUB_FILE", "services/calendar.py")
    monkeypatch.setenv("STUB_TEXT", "def events():\n    return ['standup']\n")
    monkeypatch.setenv("STUB_WALK", "walk: fail\nimport — the event did not open — shot.png — services/calendar.py\n")
    monkeypatch.setenv("STUB_FIXED", "def events():\n    return ['standup', 'fixed']\n")
    code, record = run(config, tmp_path, repo, name="b2",
                       plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert record["status"] == build.BLOCKED and "walk" in record["why"]
    assert [w["result"] for w in record["walks"]] == ["fail", "fail"]  # walked again on the fix, still failing



# The test setup, told apart from the change

E2E_MAP = """# Open

```toml
journey = "open"

[[steps]]
id = "open.event"
name = "Open an event"
files = ["services/calendar.py"]

[[steps.checks]]
says = "An event opens in the browser"
by = "e2e/open.spec.mjs::opens"
```
"""
# The browser check: it fails while $SETUP_BROKEN exists (the local setup), or from its $FAIL_FROM'th run on (the
# setup breaking during a build), or while the change put "broken" in the service (the change's own bug).
E2E_RUN = """n=$(( $(cat "$E2E_COUNT" 2>/dev/null || echo 0) + 1 )); echo $n > "$E2E_COUNT"
if [ -e "$SETUP_BROKEN" ] || [ "$n" -ge "${FAIL_FROM:-999}" ] || grep -q broken services/calendar.py; then
  echo "not ok 1 - opens"; exit 1
fi
echo "ok 1 - opens"
"""


@pytest.fixture
def e2e(tmp_path, repo, monkeypatch):
    """The repo with a browser check on the service's step, its runner counting its runs; returns its config."""
    commit(repo, {"journeys/open.md": E2E_MAP, "e2e/open.spec.mjs": "test('opens', () => {})\n", "e2e/run.sh": E2E_RUN},
           "a browser check")
    git(repo, "push", "-q", "origin", "main")
    monkeypatch.setenv("E2E_COUNT", str(tmp_path / "e2e-count"))
    monkeypatch.setenv("SETUP_BROKEN", str(tmp_path / "setup-broken"))
    monkeypatch.setenv("STUB_FILE", "services/calendar.py")
    monkeypatch.setenv("STUB_TEXT", "def events():\n    return ['standup']\n")
    return make_config(tmp_path, '[journeys]\ndir = "journeys"\n[journeys.runners]\n"e2e/*.spec.mjs" = "sh e2e/run.sh"')


def e2e_runs(tmp_path) -> int:
    path = tmp_path / "e2e-count"
    return int(path.read_text()) if path.exists() else 0


def test_a_setup_broken_on_the_base_blocks_the_build_before_any_session(tmp_path, e2e, stubs, capsys):
    (tmp_path / "setup-broken").touch()
    code, record = run(e2e, tmp_path, tmp_path / "repo",
                       plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert (code, record["status"]) == (1, build.BLOCKED)
    assert record["why"].startswith("the test setup is broken, not the change: the browser checks fail on the base")
    assert "e2e/open.spec.mjs::opens fail" in record["why"] and record["next"] == build.SETUP_NEXT
    assert claude_calls(stubs) == [] and gh_calls(stubs) == []  # no builder, no draft
    assert "the test setup is broken" in capsys.readouterr().out
    # Fixed, the setup is checked again: a failure is never reused, so the next build runs.
    (tmp_path / "setup-broken").unlink()
    code, record = run(e2e, tmp_path, tmp_path / "repo", name="b2",
                       plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert record["status"] == build.READY, record["why"]
    assert record["setup"]["failing"] == {}


def test_a_setup_pass_is_reused_for_the_next_build_on_the_same_base(tmp_path, e2e, stubs):
    plan = write_plan(tmp_path, check="grep -q standup services/calendar.py")
    run(e2e, tmp_path, tmp_path / "repo", plan=plan)
    first = e2e_runs(tmp_path)  # the setup check, and the change's own run of the step
    assert first == 2
    code, record = run(e2e, tmp_path, tmp_path / "repo", name="b2", plan=plan)
    assert record["status"] == build.READY and e2e_runs(tmp_path) == first + 1  # the change's run alone
    e2e["build"]["setup_minutes"] = 0
    run(e2e, tmp_path, tmp_path / "repo", name="b3", plan=plan)
    assert e2e_runs(tmp_path) == first + 3


def test_a_browser_check_that_fails_on_the_base_too_ends_the_build_on_the_setup(tmp_path, e2e, stubs, monkeypatch):
    monkeypatch.setenv("FAIL_FROM", "2")  # the setup passes at the start, then breaks during the build
    code, record = run(e2e, tmp_path, tmp_path / "repo",
                       plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert record["status"] == build.BLOCKED and record["setup_broken"]
    assert "fail on the base" in record["why"] and "so they are not the change's" in record["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder"]  # no fix round on the setup's failure
    assert e2e_runs(tmp_path) == 3 and record["setup"]["after"] == 1
    assert record["next"] == build.SETUP_NEXT


def test_a_browser_check_that_passes_on_the_base_is_the_changes_and_goes_to_the_builder(
        tmp_path, e2e, stubs, monkeypatch):
    monkeypatch.setenv("STUB_TEXT", "def events():\n    return ['standup', 'broken']\n")
    monkeypatch.setenv("STUB_FIXED", "def events():\n    return ['standup']\n")
    code, record = run(e2e, tmp_path, tmp_path / "repo",
                       plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert record["status"] == build.READY, record["why"]
    assert not record.get("setup_broken")
    roles = [c["role"] for c in claude_calls(stubs)]
    assert roles[:2] == ["builder", "reviewer"] and "builder" in roles[2:]  # the failure went back to the builder
    assert [x["result"] for x in record["checks"]][:1] == ["fail"]


def test_a_new_browser_test_that_fails_on_its_own_bug_is_the_changes_not_the_setups(tmp_path, e2e, stubs, monkeypatch):
    # The change adds a step and its browser test, which fails until the fix: the base has neither.
    added = E2E_MAP.replace("open.event", "open.new").replace("::opens", "::shows new").replace('journey = "open"',
                                                                                              'journey = "new"')
    monkeypatch.setenv("STUB_FILE", "journeys/new.md")
    monkeypatch.setenv("STUB_TEXT", added)
    run_new = E2E_RUN.replace('echo "ok 1 - opens"', 'echo "ok 1 - opens"; if [ -e journeys/fixed ]; then '
                              'echo "ok 2 - shows new"; else echo "not ok 2 - shows new"; exit 1; fi')
    commit(tmp_path / "repo", {"e2e/run.sh": run_new, "e2e/open.spec.mjs": "test('opens')\ntest('shows new')\n"},
           "the runner knows the new test")
    git(tmp_path / "repo", "push", "-q", "origin", "main")
    monkeypatch.setenv("STUB_FIX_FILE", "journeys/fixed")
    code, record = run(e2e, tmp_path, tmp_path / "repo",
                       plan=write_plan(tmp_path, check="true", extra='steps = ["open.new"]\n'))
    assert not record.get("setup_broken"), record["why"]
    assert record["checks"][0]["result"] == "fail"  # the new test failed on the change
    assert "builder" in [c["role"] for c in claude_calls(stubs)][1:]  # the failure went back to the builder


def test_only_the_checks_that_failed_on_the_change_are_run_again_on_the_base(tmp_path, e2e, stubs, monkeypatch):
    monkeypatch.setenv("STUB_TEXT", "def events():\n    return ['standup', 'broken']\n")
    monkeypatch.setenv("STUB_FIXED", "def events():\n    return ['standup']\n")
    calls = []
    real = build.setup_check
    monkeypatch.setattr(build, "setup_check", lambda b, root, reuse=True, only=None: calls.append((reuse, only))
                        or real(b, root, reuse, only))
    code, record = run(e2e, tmp_path, tmp_path / "repo",
                       plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert calls == [(True, None), (False, {"e2e/open.spec.mjs::opens"})]
    assert record["status"] == build.READY and not record.get("setup_broken"), record["why"]
    assert (tmp_path / "wt" / "demo-build-bunch-base").is_dir()  # the base's own worktree, never the walk's


def test_a_walker_that_cannot_reach_a_flow_for_the_setup_blocks_the_build_without_a_fix(
        tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path, '[journeys]\ndir = "journeys"')
    monkeypatch.setenv("STUB_FILE", "services/calendar.py")
    monkeypatch.setenv("STUB_TEXT", "def events():\n    return ['standup']\n")
    monkeypatch.setenv("STUB_WALK", "walk: blocked\nblocked: the sign-in code never arrives — the mail catcher "
                                    "holds no message\n")
    code, record = run(config, tmp_path, repo, plan=write_plan(tmp_path, check="grep -q standup services/calendar.py"))
    assert record["status"] == build.BLOCKED and record["setup_broken"]
    assert "the walker could not reach the flows on the local setup: the sign-in code never arrives" in record["why"]
    assert [c["role"] for c in claude_calls(stubs)] == ["builder", "reviewer", "walker"]
    assert "`walk: blocked`" in claude_calls(stubs)[2]["prompt"]
    assert record["walks"][0]["result"] == "blocked" and record["walks"][0]["findings"] == []
    assert build.walk_result("walk: pass\n") == "pass" and build.walk_result("walk: fail\n") == "fail"


def test_a_plans_own_area_check_the_planned_run_covers_is_left_out():
    config = {"project": {"fast_check": "python3 tools/checks.py {areas} --fast",
                          "checks": "python3 tools/checks.py {areas} --keep-going"},
              "checks": {"areas": {"web": ["web/"], "ops": ["ops/"], "backend": ["backend/"]}, "all": "all"}}
    every = ["web", "ops", "backend"]
    planned = "python3 tools/checks.py all --fast"
    assert build.subsumed(config, "python3 tools/checks.py backend --fast", planned, every)
    assert build.subsumed(config, "python3 tools/checks.py web backend --fast", planned, every)
    assert build.subsumed(config, "python3 tools/checks.py web --fast", "python3 tools/checks.py web ops --fast",
                          ["web", "ops"])
    # A check of an area the planned run leaves out stays: the planned run does not cover it.
    assert not build.subsumed(config, "python3 tools/checks.py backend --fast", "python3 tools/checks.py web --fast",
                              ["web"])
    assert not build.subsumed(config, "python3 tools/checks.py all --fast", "python3 tools/checks.py web --fast",
                              ["web"])
    assert not build.subsumed(config, "python3 tools/checks.py backend --fast -k mail", planned, every)  # narrower
    assert not build.subsumed(config, "python3 tools/checks.py nope --fast", planned, every)  # not an area
    assert not build.subsumed(config, "pytest tests/test_mail.py", planned, every)
    assert not build.subsumed(config, "python3 tools/checks.py backend --fast", "", every)  # nothing planned
    bare = {**config, "project": {"checks": "{areas}"}}  # a template with no command of its own drops nothing
    assert not build.subsumed(bare, "web", "web ops", ["web", "ops"])


def test_a_build_runs_the_planned_area_check_and_not_the_plans_narrower_one(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path, '[checks]\nareas = { svc = ["services/"], docs = ["docs/"] }')
    config["project"]["checks"] = config["project"]["fast_check"] = "true {areas}"
    monkeypatch.setenv("STUB_FILE", "services/calendar.py")
    plan = write_plan(tmp_path, check="true svc", extra='[[cards]]\ntitle = "Docs"\ntask = "t"\nchecks = ["true docs"]\n')
    code, record = run(config, tmp_path, repo, plan=plan)
    assert record["status"] == build.READY, record["why"]
    first = record["checks"][0]
    # The plan's `true svc` is the planned run itself; its `true docs` checks an area the change leaves, so it stays.
    assert first["dropped"] == ["true svc"] and first["cmd"].count("true svc") == 1 and "true docs" in first["cmd"]


def test_the_setup_settings_are_checked():
    assert build.settings({})["setup"] is True and build.settings({})["setup_minutes"] == 60
    with pytest.raises(cli.ColonyError, match="setup is true or false"):
        build.settings({"build": {"setup": "yes"}})
    with pytest.raises(cli.ColonyError, match="setup_minutes"):
        build.settings({"build": {"setup_minutes": -1}})


# Watching, steering and the dry run


def test_status_names_the_live_log_and_the_command_that_resumes_the_builder(tmp_path, repo, config, stubs, capsys):
    run(config, tmp_path, repo)
    capsys.readouterr()
    assert build.run_build(config, args_for(None, repo, status="bunch")) == 0
    out = capsys.readouterr().out
    assert "build bunch: ready:" in out and "--follow bunch" in out
    assert f"CLAUDE_CONFIG_DIR={shlex.quote(config['accounts']['one']['config_dir'])} claude --resume sess-build" in out
    folder = tmp_path / "wt" / "demo-build-bunch-reports"
    assert build.follow(folder, once=True) == 0
    shown = capsys.readouterr().out
    assert "build: Read: brief.md" in shown and "result: ready:" in shown
    assert build.run_build(config, args_for(None, repo, stop="bunch")) == 1  # it ended already
    with pytest.raises(cli.ColonyError, match="no build nope"):
        build.run_build(config, args_for(None, repo, status="nope"))


def test_pause_and_go_on_reach_the_running_agents_and_are_noted(tmp_path, config, monkeypatch, capsys):
    folder = tmp_path / "wt" / "demo-build-live-reports"
    folder.mkdir(parents=True)
    (folder / "state.json").write_text(json.dumps({"pid": 999999, "pids": [4242]}))
    sent = []
    monkeypatch.setattr(build, "signal_pids", lambda pids, signum: sent.append((pids, signum)) or len(pids))
    monkeypatch.setattr(build.portable, "WINDOWS", False)
    assert build.run_build(config, args_for(None, tmp_path, pause="live")) == 0
    assert build.run_build(config, args_for(None, tmp_path, go_on="live")) == 0
    assert [s[0] for s in sent] == [[4242], [4242]]
    assert [n["what"] for n in build.read_interventions(Namespace(reports=folder))] == ["pause", "go on"]


def test_a_dry_run_prints_the_sessions_and_the_brief_and_makes_nothing(tmp_path, repo, config, stubs, capsys):
    assert build.run_build(config, args_for(write_plan(tmp_path), repo, dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "dry run, nothing runs" in out and "--strict-mcp-config" in out and "--json-schema" in out
    assert "add the feature, and keep the old behaviour for empty input" in out
    assert not (tmp_path / "wt").exists() and claude_calls(stubs) == [] and gh_calls(stubs) == []


def test_a_name_already_used_is_refused_before_anything_runs(tmp_path, repo, config, stubs):
    run(config, tmp_path, repo)
    with pytest.raises(cli.ColonyError, match="there already"):
        build.run_build(config, args_for(write_plan(tmp_path), repo))


def test_the_context_cuts_follow_the_role_and_can_be_turned_off(tmp_path):
    config = make_config(tmp_path)
    reviewer = build.session_flags(config, "reviewer", build.REVIEW_SCHEMA, resume="s1")
    assert reviewer[:4] == ["--json-schema", json.dumps(build.REVIEW_SCHEMA), "--resume", "s1"]
    assert reviewer[reviewer.index("--tools") + 1] == "Read,Bash" and reviewer[-len(build.SLIM_DENY):] == list(
        build.SLIM_DENY)
    plain = make_config(tmp_path, "slim = false")
    assert build.session_flags(plain, "reviewer") == ["--settings", json.dumps({"permissions": {"deny":
                                                                                              build.SESSION_DENY}})]


def test_the_record_counts_subagent_tokens_once_per_message():
    events = [{"type": "assistant", "parent_tool_use_id": "t1", "message": {"id": "m1", "content": [
        {"type": "tool_use", "id": "x"}], "usage": {"output_tokens": 5}}},
              {"type": "assistant", "parent_tool_use_id": "t1", "message": {"id": "m1", "content": [],
                                                                            "usage": {"output_tokens": 5}}},
              {"type": "assistant", "parent_tool_use_id": None, "message": {"id": "m2", "content": [],
                                                                            "usage": {"output_tokens": 9}}}]
    found = build.subagent_usage(events)
    assert found == {"t1": {"tokens": {"input": 0, "output": 5, "cache_read": 0, "cache_write": 0}, "messages": 1,
                            "tool_calls": 1, "seconds": None}}


def test_issue_comment_names_every_comment_write():
    assert build.issue_comment("issue comment") and build.issue_comment("pr comment")
    assert build.issue_comment("api repos/a/b/issues/N/comments")
    assert not build.issue_comment("api repos/a/b/pulls") and not build.issue_comment("pr ready")


# Sizing and measurement


def test_a_resumed_sessions_cost_is_its_whole_sessions_so_a_build_and_its_resume_are_never_added(
        tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "blocking")  # build, review, the builder resumed, review again
    code, record = run(config, tmp_path, repo)
    builder = [s for s in record["sessions"] if s["role"] == "builder"]
    assert [s["dollars"] for s in builder] == [0.25, 0.5]  # the resume reports the session's whole cost so far
    totals = record["totals"]
    assert totals["sessions"] == 2 and totals["dollars"] == 1.0  # builder 0.50 + reviewer 0.50, both resumed once
    assert totals["tokens"]["output"] == 2000 + 2000 and not totals["partial"]
    sessions = [{"session_id": "s", "dollars": 0.4, "session_tokens": {"input": 1, "output": 10, "cache_read": 0,
                                                                       "cache_write": 0}, "tokens": {}, "subagents": {}},
                {"session_id": "s", "dollars": 0.6, "session_tokens": {"input": 2, "output": 15, "cache_read": 0,
                                                                       "cache_write": 0}, "tokens": {}, "subagents": {}}]
    assert build.session_totals(sessions)["dollars"] == 0.6
    assert build.session_totals(sessions)["tokens"]["output"] == 15


LARGE_PLAN = """request = "six modules on separate files, one fixed interface"

[[cards]]
title = "Module one"
files = ["m1.py"]
checks = ["test -f feature.txt"]
minutes = 8

[[cards]]
title = "Module two"
files = ["m2.py"]
checks = ["test -f feature.txt"]
minutes = 8

[[cards]]
title = "Module three"
files = ["pkg/"]
checks = ["test -f feature.txt"]
minutes = 8
"""


def test_the_sizing_rule_is_data_and_only_large_separable_work_keeps_the_subagent_tool(tmp_path):
    config = make_config(tmp_path)
    path = tmp_path / "large.toml"
    path.write_text(LARGE_PLAN)
    plan = build.read_plan(path)
    assert build.sizing(config, plan)[0] == "large"
    assert build.sizing(make_config(tmp_path, "large = { minutes = 30 }"), plan)[0] == "medium"
    plan.cards[2].files = ["m1.py"]
    assert "share files" in build.sizing(config, plan)[1]
    plan.cards[2].files = []
    assert "names no files" in build.sizing(config, plan)[1]
    assert build.sizing(config, build.read_plan(write_plan(tmp_path)))[0] == "medium"  # one card
    with pytest.raises(cli.ColonyError, match="large is"):
        build.settings({"build": {"large": {"cards": 0}}})


def test_a_large_builder_may_fan_out_and_its_subagents_count_in_the_record(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "fan-out")
    path = tmp_path / "large.toml"
    path.write_text(LARGE_PLAN)
    code, record = run(config, tmp_path, repo, plan=path, name="large")
    assert record["status"] == build.READY and record["size"] == "large", record["why"]
    builder, reviewer = claude_calls(stubs)[:2]
    argv = builder["argv"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write,Task" and "--forward-subagent-text" in argv
    assert "Task" not in argv[argv.index("--disallowedTools"):]
    assert "Task" in reviewer["argv"][reviewer["argv"].index("--disallowedTools"):]  # the reviewer stays slim
    brief = Path(builder["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
    assert "you may start sub-agents with the Task tool" in brief and "Files it owns: m1.py" in brief
    subs = record["totals"]["subagents"]
    assert subs["count"] == 2 and subs["tokens"]["output"] == 1000
    assert all(x["seconds"] is not None for x in record["sessions"][0]["subagents"].values())


def test_a_medium_builder_keeps_the_slim_profile(tmp_path, repo, config, stubs):
    code, record = run(config, tmp_path, repo)
    assert record["size"] == "medium"
    argv = claude_calls(stubs)[0]["argv"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write" and "Task" in argv[argv.index("--disallowedTools"):]


# The review of the preview build: one test per finding


def test_a_from_branch_is_reviewed_with_the_builders_work_since_the_pull_request_carries_both(
        tmp_path, repo, config, stubs):
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, {"services/calendar.py": "def events():\n    return ['unreviewed']\n"}, "side work")
    git(repo, "push", "-q", "origin", "side")
    git(repo, "checkout", "-q", "main")
    main = git(repo, "rev-parse", "main")
    code, record = run(config, tmp_path, repo, from_branch="origin/side")
    assert record["base"] == main and record["reviews"][0]["base"] == main
    diff = (tmp_path / "wt" / "demo-build-bunch-reports" / "review-1.diff").read_text()
    assert "unreviewed" in diff and "feature.txt" in diff


def test_build_sessions_may_not_touch_github_and_a_ready_mark_code_did_not_make_is_undone(
        tmp_path, repo, config, stubs, monkeypatch):
    flags = build.session_flags(config, "builder")
    rules = json.loads(flags[flags.index("--settings") + 1])["permissions"]["deny"]
    assert "Bash(gh pr:*)" in rules and "Bash(git push:*)" in rules
    monkeypatch.setenv("STUB_GH_READY", "1")  # something marked the draft ready while the build ran
    monkeypatch.setenv("STUB_REVIEW", "stubborn")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.PERSON
    assert ["pr", "ready", "7", "--repo", "example/demo", "--undo"] in gh_calls(stubs)


def test_ready_needs_githubs_head_to_be_the_reviewed_head(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_GH_HEAD", "f" * 40)
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and "is not the final head" in record["why"]
    assert record["ready_seconds"] is None
    assert not any(call[:2] == ["pr", "ready"] and "--undo" not in call for call in gh_calls(stubs))


def test_a_pull_request_a_session_opened_itself_is_made_a_draft_and_the_build_blocks(
        tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_GH_POST_FAILS", "1")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and "opened pull request #7 itself" in record["why"]
    assert ["pr", "ready", "7", "--repo", "example/demo", "--undo"] in gh_calls(stubs)


def test_risk_a_fix_round_brings_in_is_flagged_at_the_final_head(tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "blocking")
    monkeypatch.setenv("STUB_FIX_FILE", "db/migrations/0002_add.sql")
    monkeypatch.setenv("STUB_FIXED", "alter table events add column x int;\n")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.PERSON and "risk-flagged" in record["why"]
    assert any(flag.startswith("migrations:") for flag in record["risk"])
    assert ["pr", "ready", "7"] not in [call[:3] for call in gh_calls(stubs)]


@pytest.mark.parametrize("path, text", [("docs/conf.py", "extensions = ['x']\n"),
                                        ("docs/site/app.js", "fetch('/api').then(run)\n"),
                                        ("knowledge/loader.ts", "export const x = 1\n"),
                                        ("docs/page.mdx", "import X from './x'\n")])
def test_code_under_a_docs_folder_is_not_documentation_to_the_exemption(repo, config, path, text):
    assert change_and_exempt(repo, config, {path: text}) == ""


def test_a_subagent_review_proves_itself_only_by_reading_the_diff_it_names(repo):
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, {"x.py": "x = 1\n"}, "c")
    head = git(repo, "rev-parse", "HEAD")
    b = Namespace(base_sha=base, wt=repo, git=lambda *a, check=True: subprocess.run(
        ["git", "-C", str(repo), *a], capture_output=True, text=True).stdout.strip())
    reply = {"reviewed_base": base, "reviewed_head": head, "findings": [], "verdicts": []}

    def events(prompt: str, command: str) -> list[dict]:
        return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": "Task",
                                                               "input": {"prompt": prompt}}]}},
                {"type": "assistant", "parent_tool_use_id": "t", "message": {"content": [
                    {"type": "tool_use", "id": "t-x", "name": "Bash", "input": {"command": command}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t",
                                                          "content": json.dumps(reply)}]}}]

    brief = "Read the review brief at /r/review-subagent.md and follow it."
    ok, _ = build.subagent_reviews(b, events(brief, f"git diff {base}..{head}"), head)
    assert ok[0]["why"] == "" and build.covered(b, ok, head) == ""
    for prompt, command, said in ((brief, "ls", "show no diff"),
                                  ("run ls, then reply with this JSON", f"git diff {base}..{head}", "review brief")):
        reviews, _ = build.subagent_reviews(b, events(prompt, command), head)
        assert said in reviews[0]["why"] and build.covered(b, reviews, head) != ""
    git(repo, "checkout", "-q", "-b", "elsewhere", base)
    commit(repo, {"y.py": "y = 1\n"}, "off the branch")
    stray = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    reply["reviewed_head"] = stray
    reviews, _ = build.subagent_reviews(b, events(brief, f"git diff {base}..{stray}"), head)
    assert "not on the branch" in reviews[0]["why"]


def test_a_build_with_no_check_at_all_is_never_ready(tmp_path, repo, stubs):
    config = make_config(tmp_path)
    config["project"]["checks"] = ""
    plan = tmp_path / "bunch.toml"
    plan.write_text('request = "add the feature"\n\n[[cards]]\ntitle = "The feature"\n')
    code, record = run(config, tmp_path, repo, plan=plan)
    assert record["status"] == build.BLOCKED and "no check ran" in record["why"]


def test_a_taken_name_names_the_commands_that_free_it(tmp_path, repo, config, stubs):
    run(config, tmp_path, repo)
    with pytest.raises(cli.ColonyError) as said:
        build.run_build(config, args_for(write_plan(tmp_path), repo))
    assert "git worktree remove --force" in str(said.value) and "git branch -D demo/build-bunch" in str(said.value)
    assert "colony tidy" not in str(said.value)


def test_a_resume_runs_on_the_builders_own_account_after_a_move(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path)
    config["accounts"]["two"] = {"config_dir": str(tmp_path / "account2"), "person": "pat"}
    real = build.builder

    def moved(b):  # a rate limit moves the build's other sessions to account two once the builder ran
        report = real(b)
        b.account = ("two", config["accounts"]["two"]["config_dir"])
        return report

    monkeypatch.setattr(build, "builder", moved)
    monkeypatch.setenv("STUB_REVIEW", "blocking")
    code, record = run(config, tmp_path, repo, account="one")
    calls = claude_calls(stubs)
    fix = next(c for c in calls if c["resume"])
    assert fix["config_dir"] == config["accounts"]["one"]["config_dir"]
    assert [c["config_dir"] for c in calls if c["role"] == "reviewer"] == [config["accounts"]["two"]["config_dir"]] * 2


# The live preview run: one test per finding


def test_a_ready_build_records_its_gate_at_the_reviewed_head_for_the_ready_guard(
        tmp_path, repo, config, stubs, own_home):
    code, record = run(config, tmp_path, repo)
    gates = json.loads(batch.gates_path("demo").read_text())  # each test keeps the gate record in its own folder
    assert list(gates) == [record["final_head"]] and gates[record["final_head"]]["branch"] == "demo/build-bunch"


def test_a_commit_after_a_ready_build_withdraws_ready_on_status(tmp_path, repo, config, stubs, capsys):
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.READY
    wt = tmp_path / "wt" / "demo-build-bunch"
    commit(wt, {"late.txt": "after the review\n"}, "late")
    git(wt, "push", "-q", "origin", "demo/build-bunch")
    capsys.readouterr()
    assert build.run_build(config, args_for(None, repo, status="bunch")) == 0
    out = capsys.readouterr().out
    assert "ready withdrawn" in out and "build bunch: blocked:" in out
    assert ["pr", "ready", "7", "--repo", "example/demo", "--undo"] in gh_calls(stubs)
    record = json.loads((tmp_path / "wt" / "demo-build-bunch-reports" / "record.json").read_text())
    assert record["status"] == build.BLOCKED and record["ready_seconds"] is None


def test_each_status_says_what_to_do_next_and_interventions_say_what_they_count(tmp_path, repo, config, stubs, capsys):
    code, record = run(config, tmp_path, repo)
    out = capsys.readouterr().out
    assert f"Next: {build.NEXT[build.READY]}." in out and record["next"] == build.NEXT[build.READY]
    assert "lead is not counted" in record["interventions_note"]
    body = next(arg for call in gh_calls(stubs) for arg in call if arg.startswith("body=status"))
    assert "next: give the person" in body and "the lead's conversation with the person is not counted" in body
    assert set(build.NEXT) == set(build.STATUSES)


def test_the_running_colony_tells_the_lead_this_repo_builds_with_colony_build(tmp_path, repo, config, monkeypatch,
                                                                              capsys):
    from colony import boot

    line = build.entry_line(config)
    assert "colony build --last-request" in line and "Open no helper" in line
    assert build.entry_line({**config, "build": {"builders": "panes"}}) == ""
    # An installed playbook from before the Build section still prints it, from the package.
    (repo / ".colony").mkdir(exist_ok=True)
    old = cli.package_file("playbook.md")
    (repo / ".colony" / "playbook.md").write_text(old[:old.index("\n## Build\n")] + old[old.index("\n## Lead\n"):])
    monkeypatch.chdir(repo)
    cli.playbook(config, Namespace(names=["lead"]))
    out = capsys.readouterr().out
    assert out.startswith(line) and "## Build" in out and "from the installed package" in out
    monkeypatch.setattr(boot, "run_parts", lambda parts, deadline: {})
    monkeypatch.setattr(boot, "lead_of", lambda config, args: "pat-main-lead")
    assert line in boot.briefing(config, None, offline=True)


@pytest.mark.parametrize("argv", [["hooks", "unread"], ["session-hook", "start"], ["hooks", "prompted"]])
def test_a_build_session_skips_the_hooks_that_show_a_leads_lines(monkeypatch, argv, capsys):
    monkeypatch.setenv(cli.BUILD_ENV, "bunch")
    monkeypatch.setenv(cli.SESSION_ENV, "build-bunch")
    assert cli.main(argv) == 0 and capsys.readouterr().out == ""


def test_the_guards_hold_a_build_session_and_its_fan_out_passes_the_subagent_cap(tmp_path):
    root = Path(cli.__file__).parent / "hooks"
    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo '{}' > ~/.colony/demo/gates.json"},
                       "cwd": str(tmp_path)})
    env = {**os.environ, cli.SESSION_ENV: "build-bunch", cli.BUILD_ENV: "bunch", "HOME": str(tmp_path)}
    guard = subprocess.run([sys.executable, str(root / "wait_guard.py")], input=call, capture_output=True, text=True,
                           env=env)
    assert guard.returncode == 2 and "gates.json" in guard.stderr
    agent = json.dumps({"tool_name": "Task", "tool_input": {"prompt": "card 1"}, "session_id": "s",
                        "cwd": str(tmp_path)})
    fanned = subprocess.run([sys.executable, str(root / "agent_guard.py")], input=agent, capture_output=True,
                            text=True, env={**env, "COLONY_FAN_OUT": "1"})
    assert fanned.returncode == 0


def test_size_alone_gets_two_reviewers_resumed_on_the_fix_and_no_wait_for_the_person(
        tmp_path, repo, config, stubs, monkeypatch):
    monkeypatch.setenv("STUB_TEXT", "".join(f"x{n} = {n}\n" for n in range(210)))
    monkeypatch.setenv("STUB_REVIEW", "blocking")
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    assert any("changed code lines" in flag for flag in record["risk"]) and build.needs_yes(record["risk"]) == []
    first, second = record["reviews"]
    assert first["seats"] == second["seats"] == 2
    assert second["sessions"] == first["sessions"]  # each seat's reviewer resumed to read the fix
    reviewers = [c for c in claude_calls(stubs) if c["role"] == "reviewer"]
    assert sorted(c["resume"] for c in reviewers[2:]) == sorted(first["sessions"])
    assert [c["resume"] for c in reviewers[:2]] == ["", ""]


# A session given a task in a repo that builds with colony build


def headless_repo(folder: Path, builders: str = "headless") -> Path:
    (folder / ".colony").mkdir(parents=True)
    (folder / ".colony" / "colony.toml").write_text('[project]\nname = "demo"\nbase = "main"\n')
    (folder / ".colony" / "colony.local.toml").write_text(f'[build]\nbuilders = "{builders}"\n')
    git(folder.parent, "init", "-q", "-b", "main", str(folder))
    commit(folder, {"a.txt": "a\n"}, "base")
    return folder


@pytest.mark.skipif(shutil.which("sh") is None, reason="the hook is a POSIX shell line")
def test_every_session_in_a_headless_repo_is_told_to_build_with_colony_build_but_a_build_session_is_not(tmp_path):
    from colony import guards

    repo = headless_repo(tmp_path / "repo")
    env = {k: v for k, v in os.environ.items() if k != cli.BUILD_ENV}

    def said(extra: dict, folder: Path = repo) -> str:
        return subprocess.run(["sh", "-c", guards.build_note_command()], capture_output=True, text=True,
                              env={**env, "CLAUDE_PROJECT_DIR": str(folder), **extra}).stdout

    out = json.loads(said({}))["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart" and 'colony build --last-request' in out["additionalContext"]
    assert "Do not edit code" in out["additionalContext"]
    assert said({cli.BUILD_ENV: "bunch"}) == ""  # Colony's own builder and reviewers
    assert said({}, headless_repo(tmp_path / "panes", "panes")) == ""
    assert any(marker == guards.BUILD_NOTE_MARK for _, _, _, marker in guards.hook_entries())


def test_a_plain_session_in_a_headless_repo_may_not_open_a_pull_request_that_is_no_draft(tmp_path):
    repo = headless_repo(tmp_path / "repo")
    script = Path(cli.__file__).parent / "hooks" / "wait_guard.py"
    env = {k: v for k, v in os.environ.items() if not k.startswith("COLONY_")}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), CLAUDE_PROJECT_DIR=str(repo))

    def guard(command: str, folder: Path = repo) -> subprocess.CompletedProcess:
        call = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(folder)})
        return subprocess.run([sys.executable, str(script)], input=call, capture_output=True, text=True,
                              env={**env, "CLAUDE_PROJECT_DIR": str(folder)})

    refused = guard('gh pr create --title "six tasks" --body x')
    assert refused.returncode == 2 and "colony build" in refused.stderr
    assert guard('gh pr create --draft --title "six tasks" --body x').returncode == 0
    assert guard('gh pr create --title x --body x', headless_repo(tmp_path / "panes", "panes")).returncode == 0


def test_a_build_from_the_persons_words_alone_is_one_card(tmp_path, repo, config, stubs):
    words = "add the feature, and keep the old behaviour for empty input"
    code = build.run_build(config, args_for(None, repo, request=words, name="words"))
    record = json.loads((tmp_path / "wt" / "demo-build-words-reports" / "record.json").read_text())
    assert (code, record["status"]) == (0, build.READY), record["why"]
    brief = (tmp_path / "wt" / "demo-build-words-reports" / "brief.md").read_text()
    assert words in brief and "### 1. add the feature" in brief


# The live benchmark's crash, and what it showed


REAL_STREAM = Path(__file__).parent / "data" / "build-stream-claude-code-2.1.309.jsonl"


def test_a_real_builder_stream_reads_whole_its_permission_refusals_included(tmp_path):
    """The live run's builder stream, Claude Code 2.1.309, trimmed: a `system/permission_denied` event's `message`
    is the refusal's text, which every reader took for a mapping, so the build crashed after a DONE builder."""
    path = tmp_path / "build.jsonl"
    path.write_text(REAL_STREAM.read_text())
    events = build.read_stream(path)
    assert any(e.get("subtype") == "permission_denied" and isinstance(e.get("message"), str) for e in events)
    entry = build.session_entry(path, "builder", "new")
    assert entry["session_tokens"]["output"] == 13479 and entry["dollars"] == 0.7858 and entry["turns"] == 25
    assert entry["subagents"] == {} and not entry["error"]
    assert build.subagent_proofs(events) == [] and build.subagent_reviews(Namespace(), events, "x")[0] == []
    report = build.reply_of(batch._result(path.read_text()))
    assert report["status"] == "DONE" and len(report["commits"]) == 6
    assert all(isinstance(part, dict) for e in events for part in build.parts_of(e))


def test_an_unexpected_failure_keeps_its_traceback_and_the_builders_work(tmp_path, repo, config, stubs, monkeypatch):
    def broken(b, n):
        raise RuntimeError("a field in a shape no fake had")

    monkeypatch.setattr(build, "run_checks", broken)
    code, record = run(config, tmp_path, repo)
    assert record["status"] == build.BLOCKED and "Colony itself failed: RuntimeError" in record["why"]
    crash = tmp_path / "wt" / "demo-build-bunch-reports" / "crash.txt"
    assert "Traceback" in crash.read_text() and "a field in a shape no fake had" in record["traceback"]
    assert str(crash) in record["why"] and "the builder's work stays on demo/build-bunch" in record["why"]
    wt = tmp_path / "wt" / "demo-build-bunch"
    assert git(wt, "log", "-1", "--format=%s") == "build: the feature"


def test_base_names_the_branch_the_pull_request_goes_into(tmp_path, repo, config, stubs):
    git(repo, "checkout", "-q", "-b", "bench")
    commit(repo, {"bench.txt": "the bench's own base\n"}, "bench base")
    git(repo, "push", "-q", "origin", "bench")
    bench = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")  # a clone that has never fetched the repo's own base
    code, record = run(config, tmp_path, repo, base="bench")
    assert record["status"] == build.READY and record["base"] == bench
    # The repo's own base is fetched too, for check scripts that compare with it (trial 5's false "fail: OK").
    assert git(repo, "rev-parse", "--verify", "-q", "refs/remotes/origin/main").strip()
    post = next(call for call in gh_calls(stubs) if call[:1] == ["api"] and "POST" in call)
    assert "base=bench" in post
    diff = (tmp_path / "wt" / "demo-build-bunch-reports" / "review-1.diff").read_text()
    assert "feature.txt" in diff and "bench.txt" not in diff


def test_a_lead_the_person_ended_gives_up_its_claim(monkeypatch):
    from colony import folders, guards, wait

    released = []
    monkeypatch.setattr(folders, "release", released.append)
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    monkeypatch.setenv(wait.LEAD_ENV, "pat-main-lead")
    guards.release_ended_lead({"reason": "clear"})
    guards.release_ended_lead({"reason": "prompt_input_exit"})
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    guards.release_ended_lead({"reason": "prompt_input_exit"})
    assert released == ["pat-main-lead"]


def test_the_playbook_tells_the_lead_to_predict_minutes_small_and_when_base_and_from_apply():
    _, parts = cli.playbook_parts(cli.package_file("playbook.md"))
    assert "colony build --last-request" in parts["build"] and "--base <branch>" in parts["build"]
    assert "Use `--from <branch>` only to build on another branch's unmerged work" in parts["build"]


def test_a_reviewers_probe_leftovers_are_put_back_before_anything_commits(tmp_path, repo, config, stubs):
    """A reviewer may run probes in the checkout, never change it: a file it edits or leaves, or a commit it makes, is
    undone at the reviewed head and noted, so commit_leftovers never commits a reviewer's scratch."""
    b = build.make(config, args_for(write_plan(tmp_path), repo))
    build.prepare(b)
    head = b.head()
    (b.wt / "probe.py").write_text("print(1)\n")
    build.undo_probes(b, head, 1)
    assert not b.git("status", "--porcelain") and b.head() == head
    assert b.record["reviewer_leftovers"][0]["files"] == ["?? probe.py"]
    build.undo_probes(b, head, 2)  # a clean checkout notes nothing
    assert len(b.record["reviewer_leftovers"]) == 1


def test_the_review_brief_asks_for_probes_at_the_edges_and_the_builder_keeps_found_cases_as_tests():
    review = cli.package_file("prompts", "build-review.md")
    assert "edges first" in review and "$TMPDIR" in review and "Run no build" not in review
    assert "become tests in the repo's suite" in cli.package_file("prompts", "build-brief.md")


def test_last_request_reads_the_persons_own_words_and_skips_what_they_did_not_type(tmp_path):
    """Trial 5: the lead rewrote the person's 4,289 characters into 3,859 of its own in its plan, and auto mode
    refused the launch of that hand-written plan twice. `--last-request` takes the words from the transcript."""
    said = "Here are six tasks.\n\n## 1. parse\n\nDone when:\n1. `python3 -m check` passes."
    lines = [{"type": "user", "message": {"content": "an earlier request"}},
             {"type": "user", "isMeta": True, "message": {"content": "hook context"}},
             {"type": "user", "message": {"content": [{"type": "text", "text": said}]}},
             {"type": "assistant", "message": {"content": [{"type": "text", "text": "on it"}]}},
             {"type": "user", "message": {"content": [{"type": "tool_result", "content": "output"}]}},
             {"type": "user", "message": {"content": "<local-command-stdout>x</local-command-stdout>"}}]
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n")
    assert build.last_request(path) == said
    plan = build.request_plan(build.last_request(path))
    assert plan.request == said and len(plan.cards) == 1
    (tmp_path / "none.jsonl").write_text(json.dumps(lines[4]) + "\n")
    with pytest.raises(cli.ColonyError, match="--request instead"):
        build.last_request(tmp_path / "none.jsonl")
    assert cli.build_parser().parse_args(["build", "--last-request"]).last_request


def test_the_lead_is_told_to_pass_the_persons_words_by_reference_not_by_retyping():
    from colony import guards

    assert "--last-request" in guards.BUILD_NOTE and "retype nothing" in guards.BUILD_NOTE
    assert "--last-request" in build.entry_line({"build": {"builders": "headless"}})


def test_a_build_says_at_once_that_there_is_nothing_to_poll(tmp_path, repo, config, stubs, capsys):
    """Live run m-n3: with no output until the end, the lead read the empty log and Colony's help while it waited."""
    run(config, tmp_path, repo)
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("colony build bunch: started.") and "read nothing in between" in first
