"""Tests for `colony build --parallel`: temporary git repositories, a stub `claude` that plays each part's builder, its
reviewer, their resumed sessions and an integration reviewer by their arguments, writing the files each card owns,
and a stub `gh` that logs every call."""

import json
import os
import re
import time
from argparse import Namespace
from pathlib import Path

import pytest

from colony import batch, build, cli, parallel
from test_batch import commit, git
from test_build import GH_STUB, make_config

PARALLEL_STUB = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys, time, uuid
from pathlib import Path

argv = sys.argv[1:]
prompt = argv[argv.index("-p") + 1]
resume = argv[argv.index("--resume") + 1] if "--resume" in argv else ""
modes = dict(m.split("=", 1) for m in os.environ.get("STUB_REVIEW", "").split(",") if "=" in m)
build_mode = os.environ.get("STUB_BUILD", "").split(",")
started = time.time()
events, count = [], [0]


def turn(parts):
    count[0] += 1
    events.append({"type": "assistant", "parent_tool_use_id": None, "message": {
        "id": f"m{count[0]}-{uuid.uuid4().hex[:6]}", "content": parts,
        "usage": {"input_tokens": 3, "output_tokens": 100, "cache_read_input_tokens": 1000,
                  "cache_creation_input_tokens": 200}}})


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()


def write_commit(checkout, files, text, message):
    for path in files:
        target = Path(checkout, path.rstrip("/") + ("/mod.py" if path.endswith("/") else ""))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    git(checkout, "add", "-A")
    git(checkout, "commit", "-qm", message)


role, reply, cwd = "builder", {}, os.getcwd()
time.sleep(float(os.environ.get("STUB_SLEEP", "0")))
if prompt.startswith("Read your brief at"):
    brief = Path(prompt.split(" at ", 1)[1].split(" and follow")[0]).read_text()
    checkout = re.search(r"Work only in (\S+), on its branch", brief)[1]
    sid = "sess-build-" + Path(checkout).name
    turn([{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "brief.md"}}])
    mine = brief.split("## Your cards", 1)[-1].split("## The other cards", 1)[0]  # the normal brief: all cards
    owned = [f.strip() for line in re.findall(r"^Files it owns: (.+)$", mine, re.M) for f in line.split(",")]
    if "same-file" in build_mode:
        owned = ["shared.txt"]
    if "shared-edit" in build_mode:  # each part changes its own line of shared.txt: a clean merge of both
        n = int(Path(checkout).name.rsplit("-p", 1)[1])
        lines = Path(checkout, "shared.txt").read_text().splitlines()
        lines[(n - 1) * 3] = f"part {n} was here"
        Path(checkout, "shared.txt").write_text("\n".join(lines) + "\n")
    if "big" in build_mode:
        Path(checkout, "big.py").write_text("".join(f"x{i} = {i}\n" for i in range(210)))
    if "nothing" not in build_mode or not any(n in checkout for n in os.environ.get("STUB_NOTHING", "-").split(",")):
        write_commit(checkout, owned or ["feature.txt"], f"built {Path(checkout).name}\n", "build: the cards")
        if "late-commit" in build_mode:
            time.sleep(0.6)  # a second commit after the reviewer started on the first
            write_commit(checkout, [(owned or ["feature.txt"])[0] + ".more"], "more\n", "build: one more")
    time.sleep(float(os.environ.get("STUB_TAIL", "0")))  # the report, after the commit
    reply = {"status": "DONE", "summary": "built", "commits": [], "answers": []}
elif prompt.startswith("Read your review brief at"):
    role = "reviewer"
    path = Path(prompt.split(" at ", 1)[1].split(" and follow")[0])
    brief = path.read_text()
    base, head = re.search(r"Set `reviewed_base` to (\w+) and `reviewed_head` to (\w+), exactly", brief).groups()
    diff = re.search(r"in (\S+\.diff)", brief)[1]
    sid = resume or f"sess-review-{uuid.uuid4().hex[:8]}"
    turn([{"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": diff}}])
    text = Path(diff).read_text()
    touched = re.findall(r"^\+\+\+ b/(\S+)", text, re.M)
    earlier = re.findall(r"^- (\S+) \((?:blocking|minor)\) ([^:]*):", brief, re.M)
    findings, verdicts, wrong = [], [], False
    first = "only the fix" not in brief
    for file, mode in modes.items():
        if file in touched and first and mode in ("blocking", "stubborn"):
            findings.append({"id": "f1", "severity": "blocking", "file": file, "line": 1,
                             "what_goes_wrong": f"{file} is wrong", "smallest_fix": "fix it"})
        if file in touched and mode == "wrong-head":
            wrong = True
    for fid, file in earlier:
        verdicts.append({"id": fid, "state": "open" if modes.get(file) == "stubborn" else "resolved", "why": "read"})
    reply = {"reviewed_base": base, "reviewed_head": base if wrong else head, "findings": findings,
             "verdicts": verdicts}
elif resume:
    sid = resume
    if "these files conflict:" in prompt:
        files = re.search(r"these files conflict: (.+?)\. Resolve", prompt)[1].split(", ")
        for f in files:
            Path(cwd, f).write_text("resolved\n")
        git(cwd, "add", "-A")
        git(cwd, "commit", "-q", "--no-edit")
        reply = {"answers": []}
    else:
        found = re.search(r"found the problems in (\S+)\. Read it", prompt)[1]
        items = re.findall(r"^## (\S+) \([^)]*\) ([^:\n]+)", Path(found).read_text(), re.M)
        extra = [f for f in os.environ.get("STUB_FIX_EXTRA", "").split(",") if f]  # a fix that adds more files
        write_commit(cwd, sorted({f for _, f in items if f != "no file"} | set(extra)) or ["feature.txt"], "fixed\n",
                     "fix: it")
        reply = {"answers": [{"id": i, "action": "fixed", "reason": "changed it"} for i, _ in items]}
else:
    role, sid = "walker", "sess-walk"
ledger = Path(os.environ["STUB_LOG"] + ".sessions.json")
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps({"role": role, "resume": resume, "prompt": prompt, "cwd": cwd, "sid": sid, "argv": argv,
                          "t0": started, "t1": time.time()}) + "\n")
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid, "model": "m-stub", "tools": []}))
# Real streams, as Claude Code 2.1.309 writes them: events whose `message` is no mapping, and a prompt as one string
print(json.dumps({"type": "system", "subtype": "permission_denied", "tool_name": "Bash", "tool_use_id": "denied-1",
                  "decision_reason_type": "subcommandResults", "session_id": sid,
                  "message": "Permission to use Bash with command python3 - <<'EOF' has been denied."}))
print(json.dumps({"type": "user", "message": {"role": "user", "content": "a prompt given as one string"},
                  "session_id": sid}))
print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}, "session_id": sid}))
for data in events:
    print(json.dumps({**data, "session_id": sid}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "num_turns": 2,
                  "duration_ms": 900, "total_cost_usd": 0.1, "result": "done", "structured_output": reply,
                  "modelUsage": {"m-stub": {"inputTokens": 5, "outputTokens": 500, "cacheReadInputTokens": 100,
                                            "cacheCreationInputTokens": 50}},
                  "usage": {"input_tokens": 5, "output_tokens": 500, "cache_read_input_tokens": 100,
                            "cache_creation_input_tokens": 50},
                  "permission_denials": [{"tool_name": "Bash", "tool_use_id": "denied-1", "tool_input": {}}],
                  "subagent_stats": {"spawned": 0, "completed": 0}, "terminal_reason": "completed",
                  "model_usage_since_last_result": {"m-stub": {"outputTokens": 500}}}))
'''


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone of a bare origin on main, with three modules and a shared file."""
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    origin, clone = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    commit(clone, {"m1.py": "x = 1\n", "m2.py": "x = 2\n", "m3.py": "x = 3\n",
                   "shared.txt": "".join(f"line {i}\n" for i in range(9)),
                   "docs/guide.md": "# Guide\n"}, "base")
    git(clone, "remote", "add", "origin", str(origin))
    git(clone, "push", "-q", "origin", "main")
    git(clone, "fetch", "-q", "origin")
    return clone


@pytest.fixture(autouse=True)
def helpers_here(monkeypatch):
    """This computer's helper cap, fixed for the tests: the real one follows the cores and memory of the machine."""
    from colony import capacity

    real = capacity.limits
    monkeypatch.setattr(capacity, "limits", lambda config, *a, **k: {**real(config, *a, **k), "helpers": 6})


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("claude", PARALLEL_STUB), ("gh", GH_STUB)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    logs = {"claude": tmp_path / "claude.log", "gh": tmp_path / "gh.log"}
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(logs["claude"]))
    monkeypatch.setenv("STUB_GH_LOG", str(logs["gh"]))
    monkeypatch.setenv("STUB_ORIGIN", str(tmp_path / "origin.git"))  # GitHub's head of the pull request, for real
    return logs


THREE = '''request = """make m1, m2 and m3 right, and keep the old behaviour for empty input"""
constraints = ["no new dependency"]
''' + "".join(f'''
[[cards]]
title = "Module {n}"
task = "Fix m{n}.py."
files = ["m{n}.py"]
checks = ["test -f m{n}.py"]
''' for n in (1, 2, 3))


def write(tmp_path, text=THREE, name="bunch.toml") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def args_for(repo: Path, plan: Path | None = None, **more) -> Namespace:
    values = {"plan": str(plan) if plan else None, "request": None, "base": None, "parallel": True, "name": None,
              "review": None, "last_request": False,
              "from_branch": None, "person": None, "account": None, "status": None, "follow": None, "pause": None,
              "go_on": None, "stop": None, "dry_run": False, "repo": str(repo)}
    return Namespace(**{**values, **more})


def run(config, tmp_path, repo, plan=None, **more) -> tuple[int, dict]:
    code = build.run_build(config, args_for(repo, plan or write(tmp_path), **more))
    name = more.get("name") or "bunch"
    return code, json.loads((tmp_path / "wt" / f"demo-build-{name}-reports" / "record.json").read_text())


def calls(stubs) -> list[dict]:
    return [json.loads(line) for line in stubs["claude"].read_text().splitlines()] if stubs["claude"].exists() else []


def gh_calls(stubs) -> list[list[str]]:
    return [json.loads(line) for line in stubs["gh"].read_text().splitlines()] if stubs["gh"].exists() else []


# The switch, the plan and the parts


def test_parallel_is_opt_in_by_flag_or_setting_and_its_parts_are_checked(tmp_path):
    config = make_config(tmp_path)
    assert build.settings(config)["mode"] == "normal"
    assert build.settings(config)["parallel"] == {"parts": 3, "size": "part"}
    two = make_config(tmp_path, 'mode = "parallel"\nparallel = { parts = 2 }')
    assert build.settings(two)["parallel"]["parts"] == 2
    for bad in ('mode = "turbo"', "parallel = { parts = 7 }", "parallel = { parts = 0 }",
                'parallel = { size = "whole" }'):
        with pytest.raises(cli.ColonyError, match="mode is|parallel is|parallel.size is"):
            build.settings(make_config(tmp_path, bad))
    parsed = cli.build_parser().parse_args(["build", "--parallel", "--request", "words.md"])
    assert (parsed.parallel, parsed.request, parsed.plan) == (True, "words.md", None)


def test_cards_group_by_the_files_they_own_into_at_most_the_parts_allowed(tmp_path):
    plan = build.read_plan(write(tmp_path))
    assert parallel.parts_of(plan, 3) == [[0], [1], [2]]
    assert parallel.parts_of(plan, 1) == [[0, 1, 2]]
    assert sorted(map(len, parallel.parts_of(plan, 2))) == [1, 2]
    plan.cards[2].files = ["m1.py"]  # overlaps card 1: always together
    assert parallel.parts_of(plan, 3) == [[0, 2], [1]]
    plan.cards[0].files = ["pkg/"]
    plan.cards[1].files = ["pkg/a.py"]
    plan.cards[2].files = []
    assert parallel.parts_of(plan, 3) == [[0, 1], [2]]


def test_code_splits_the_persons_words_into_cards_word_for_word(tmp_path, repo):
    words = ("Please fix these, and keep old behaviour.\n\n## Task one\nFix `m1.py` so it works.\n"
             "Check: `test -f m1.py`\n\n```\n## not a heading\n```\n\n## Task two\nAdd `pkg/new.py` and touch "
             "`m2.py`; the word `e.g.` is no path.\nRun: `python3 -c 'print(1)'`\n")
    (tmp_path / "words.md").write_text(words)
    plan = build.request_plan(tmp_path / "words.md", repo, "HEAD")
    assert plan.request == words.strip()
    assert [c.title for c in plan.cards] == ["Task one", "Task two"]
    one, two = plan.cards
    assert one.task.startswith("## Task one") and "## not a heading" in one.task  # verbatim, fences kept
    assert (one.files, one.checks) == (["m1.py"], ["test -f m1.py"])
    assert two.files == ["m2.py"] and two.checks == ["python3 -c 'print(1)'"]  # pkg/ is not a folder at the base
    (tmp_path / "numbered.md").write_text("Do these:\n1. fix `m1.py`\n2) fix `m3.py`\n")
    assert [c.files for c in build.request_plan(tmp_path / "numbered.md", repo, "HEAD").cards] == [["m1.py"], ["m3.py"]]
    (tmp_path / "one.md").write_text("just make it faster\n")
    (card,) = build.request_plan(tmp_path / "one.md", repo, "HEAD").cards
    assert card.task == "just make it faster"
    assert build.read_plan(write(tmp_path, build.plan_toml(plan), "back.toml")).cards[1].files == ["m2.py"]


def test_numbered_sections_are_the_cards_and_a_passing_command_is_a_check(tmp_path, repo):
    words = ("Six tasks.\n\n## 1. read events\nDone when:\n1. `python3 -m pkg.check_a` passes.\n\n"
             "## 2. free time\nDone when:\n1. `python3 -m pkg.check_b` passes without a change to it.\n\n"
             "## When all six are done\nOpen one draft with `gh pr create --draft`.\n")
    (tmp_path / "six.md").write_text(words)
    plan = build.request_plan(tmp_path / "six.md", repo, "HEAD")
    assert [c.title for c in plan.cards] == ["1. read events", "2. free time"]  # the closing note is no card
    assert [c.checks for c in plan.cards] == [["python3 -m pkg.check_a"], ["python3 -m pkg.check_b"]]
    assert "When all six are done" in plan.request  # it still reaches every role


# The parallel path, end to end


def test_three_parts_build_and_review_at_once_and_the_merged_head_is_ready(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_SLEEP", "0.4")
    config = make_config(tmp_path)
    code, record = run(config, tmp_path, repo)
    assert (code, record["status"]) == (0, build.READY), record["why"]
    seen = calls(stubs)
    builders = [c for c in seen if c["role"] == "builder"]
    reviewers = [c for c in seen if c["role"] == "reviewer"]
    assert len(builders) == 3 and len(reviewers) == 3
    # The three builders ran at the same time, each in its own worktree, each told only its own card.
    assert max(c["t0"] for c in builders) < min(c["t1"] for c in builders)
    assert len({c["cwd"] for c in builders}) == 3
    for c in builders:
        brief = Path(c["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
        assert "make m1, m2 and m3 right, and keep the old behaviour for empty input" in brief
        assert brief.count("Files it owns:") == 1 and "Start no agent of any kind" in brief
        assert "Change files only with the Edit and Write tools" in brief  # the guard refuses shell writes
        argv = c["argv"]
        assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write"
    # Each reviewer read its own part's range, the whole request in its brief.
    for c in reviewers:
        rbrief = Path(c["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
        assert "make m1, m2 and m3 right" in rbrief and rbrief.count("Files it owns:") == 1
    assert sorted(x["part"] for x in record["reviews"]) == [1, 2, 3]
    # The final head merges the three parts, is pushed, and the checks ran on it.
    final = git(tmp_path / "wt" / "demo-build-bunch", "rev-parse", "HEAD")
    assert git(repo, "ls-remote", "origin", "demo/build-bunch").split()[0] == final
    assert record["checks"][-1]["head"] == final and record["checks"][-1]["result"] == "pass"
    assert parallel.uncovered(Namespace(base_sha=record["base"], wt=tmp_path / "wt" / "demo-build-bunch",
                                    git=lambda *a, check=True: git(tmp_path / "wt" / "demo-build-bunch", *a),
                                    project={}),
                          record["reviews"], final) == []
    # GitHub: the draft, a read of its head (it must be the final head), the evidence record, the review status on
    # the merged head and the ready mark, nothing else; only the build's branch is pushed, never a part's.
    gh = gh_calls(stubs)
    assert [c[:3] for c in gh] == [["api", "repos/example/demo/pulls", "-X"], ["pr", "view", "7"],
                                   ["api", "-X", "PATCH"], ["api", "-X", "POST"], ["pr", "ready", "7"]]
    assert record["final_head"] == final and gh[3][3] == f"repos/example/demo/statuses/{final}"
    assert f"context={build.REVIEW_CONTEXT}" in gh[3] and record["review_status"]["sha"] == final
    # The gate record the ready guard reads names the merged head, and no part's head.
    gates = json.loads(batch.gates_path("demo").read_text())
    assert final in gates and gates[final]["branch"] == "demo/build-bunch"
    parts = [git(tmp_path / "wt" / f"demo-build-bunch-p{k}", "rev-parse", "HEAD") for k in (1, 2, 3)]
    assert not set(parts) & set(gates)
    assert not git(repo, "ls-remote", "origin", "demo/build-bunch-p1").strip()
    assert [p["status"] for p in record["parts"]] == ["reviewed"] * 3
    # Tokens and dollars per role, each session once.
    roles = record["totals_by_role"]
    assert roles["builder"]["sessions"] == 3 and roles["reviewer"]["sessions"] == 3
    assert record["totals"]["tokens"]["output"] == 6 * 500


def test_the_clock_and_each_stage_are_recorded_from_the_request(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_TAIL", "0.8")  # the builders' reports take a while after their commits
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    steps = {s["step"]: s for s in record["steps"]}
    for name in ("worktree", "install", "p1-build", "p1-review-1", "p1-checks-1", "merge", "checks-1", "evidence"):
        assert name in steps and steps[name]["at"] >= 0 and steps[name]["seconds"] >= 0, name
    assert record["requested"] and 0 < record["draft_seconds"] <= record["ready_seconds"] <= record["seconds"]
    # Each review started at its part's commit, before its builder's session ended.
    commits = {e["what"].split(":")[0]: e["at"] for e in record["events"]}
    for k in (1, 2, 3):
        assert commits[f"part {k}"] <= steps[f"p{k}-review-1"]["at"] + 0.5  # the review follows the commit
    # By the stub's own clock, with no margin to tune: each reviewer started while its builder was still running.
    seen = calls(stubs)
    for c in seen:
        if c["role"] == "reviewer":
            (builder,) = [x for x in seen if x["role"] == "builder" and x["cwd"] == c["cwd"] and not x["resume"]]
            assert c["t0"] < builder["t1"], Path(c["cwd"]).name
    assert steps["merge"]["at"] >= max(steps[f"p{k}-review-1"]["at"] for k in (1, 2, 3))


def test_two_parallel_reviewers_findings_each_reach_their_own_builder(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "m1.py=blocking,m2.py=blocking")
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    fixes = [c for c in calls(stubs) if c["role"] == "builder" and c["resume"]]
    assert len(fixes) == 2
    for c in fixes:
        part = Path(c["cwd"]).name.rsplit("-", 1)[1]  # p1 or p2
        assert c["resume"] == f"sess-build-demo-build-bunch-{part}"  # the same part's builder, resumed
        findings = Path(re.search(r"problems in (\S+)\. Read", c["prompt"])[1]).read_text()
        assert f"m{part[1]}.py" in findings and f"m{3 - int(part[1])}.py" not in findings
    # Each fix was read by the same part's reviewer session, resumed, and only the fix.
    rereads = [c for c in calls(stubs) if c["role"] == "reviewer" and c["resume"]]
    firsts = {c["cwd"]: c["sid"] for c in calls(stubs) if c["role"] == "reviewer" and not c["resume"]}
    assert len(rereads) == 2 and all(c["resume"] == firsts[c["cwd"]] for c in rereads)
    assert {a["id"] for a in record["answers"]} == {"p1-1-f1", "p2-1-f1"}


def test_a_part_whose_review_fails_leaves_the_change_not_ready_though_the_others_passed(
        tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "m2.py=stubborn")
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert (code, record["status"]) == (3, build.PERSON)
    assert "blocking finding" in record["why"] and record["ready_seconds"] is None
    status = {p["part"]: p["status"] for p in record["parts"]}
    assert status == {1: "reviewed", 2: build.PERSON, 3: "reviewed"}
    assert ["pr", "ready", "7"] not in [c[:3] for c in gh_calls(stubs)]


def test_a_review_that_does_not_cover_the_final_head_leaves_it_blocked_in_parallel_mode_too(
        tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "m3.py=wrong-head")
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert record["status"] == build.BLOCKED and "not the range it was given" in record["why"]
    assert record["ready_seconds"] is None and ["pr", "ready", "7"] not in [c[:3] for c in gh_calls(stubs)]
    # The rule itself: content no proven review read, as the final head holds it, is uncovered.
    wt = tmp_path / "wt" / "demo-build-bunch"
    b = Namespace(base_sha=record["base"], wt=wt, git=lambda *a, check=True: git(wt, *a), project={})
    head = git(wt, "rev-parse", "HEAD")
    proven = [x for x in record["reviews"] if not x["why"]]
    commit(wt, {"m1.py": "changed after the review\n"}, "late")
    assert "m1.py" in parallel.uncovered(b, proven, git(wt, "rev-parse", "HEAD"))
    assert "m1.py" not in parallel.uncovered(b, proven, head)
    assert parallel.uncovered(b, [{**x, "why": "no read"} for x in proven], head)  # an unproven review covers nothing


def test_a_commit_after_the_review_started_is_read_in_a_round_of_its_own(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "late-commit")
    plan = write(tmp_path, THREE.split("\n[[cards]]")[0] + "\n[[cards]]" + THREE.split("\n[[cards]]")[1], "one.toml")
    code, record = run(make_config(tmp_path), tmp_path, repo, plan=plan, name="one")
    assert record["status"] == build.READY, record["why"]
    first, second = record["reviews"]
    assert first["head"] == second["base"] != second["head"] and first["base"] == record["base"]
    seen = calls(stubs)
    assert sorted(c["role"] for c in seen) == ["builder", "reviewer", "reviewer"]
    (builder,) = [c for c in seen if c["role"] == "builder"]
    assert min(c["t0"] for c in seen if c["role"] == "reviewer") < builder["t1"]  # read while the builder ran


def test_a_conflict_goes_to_the_parts_builder_and_its_resolution_gets_a_review_of_its_own(
        tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "same-file")  # both parts write shared.txt, which their cards never named
    plan = write(tmp_path, THREE.rsplit("\n[[cards]]", 1)[0], "two.toml")
    code, record = run(make_config(tmp_path), tmp_path, repo, plan=plan, name="two")
    assert record["status"] == build.READY, record["why"]
    assert any("merge conflict" in e["what"] for e in record["events"])
    (integration,) = [x for x in record["reviews"] if x["part"] == 0]
    assert integration["paths"] == ["shared.txt"] and integration["why"] == ""
    wt = tmp_path / "wt" / "demo-build-two"
    assert (wt / "shared.txt").read_text() == "resolved\n"


def test_a_part_whose_builder_commits_nothing_blocks_the_whole_change(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "nothing")
    monkeypatch.setenv("STUB_NOTHING", "-p2")
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert (code, record["status"]) == (1, build.BLOCKED) and "committed nothing" in record["why"]
    assert record["ready_seconds"] is None


def test_one_card_in_parallel_mode_is_one_builder_and_one_reviewer(tmp_path, repo, stubs):
    plan = write(tmp_path, THREE.split("\n[[cards]]")[0] + "\n[[cards]]" + THREE.split("\n[[cards]]")[1], "one.toml")
    code, record = run(make_config(tmp_path), tmp_path, repo, plan=plan, name="one")
    assert record["status"] == build.READY, record["why"]
    assert [c["role"] for c in calls(stubs)] == ["builder", "reviewer"]
    part_head = git(tmp_path / "wt" / "demo-build-one-p1", "rev-parse", "HEAD")
    assert git(tmp_path / "wt" / "demo-build-one", "rev-parse", "HEAD") == part_head  # no merge commit needed


def test_the_persons_words_alone_run_parallel_and_reach_every_role(tmp_path, repo, stubs):
    words = "Fix three modules, word for word.\n\n## One\nFix `m1.py`.\n\n## Two\nFix `m2.py`.\n"
    (tmp_path / "words.md").write_text(words)
    code = build.run_build(make_config(tmp_path), args_for(repo, None, request=str(tmp_path / "words.md"),
                                                           name="words"))
    record = json.loads((tmp_path / "wt" / "demo-build-words-reports" / "record.json").read_text())
    assert (code, record["status"]) == (0, build.READY), record["why"]
    assert record["from_request"] and len(record["parts"]) == 2
    for c in calls(stubs):
        text = Path(c["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
        assert words.strip() in text
    assert "Fix `m2.py`" in (tmp_path / "wt" / "demo-build-words-reports" / "plan.toml").read_text()


def test_a_parallel_dry_run_prints_the_parts_and_makes_nothing(tmp_path, repo, stubs, capsys):
    assert build.run_build(make_config(tmp_path), args_for(repo, write(tmp_path), dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "--parallel: dry run, nothing runs" in out and "part 3" in out and "files m2.py" in out
    assert not (tmp_path / "wt").exists() and calls(stubs) == [] and gh_calls(stubs) == []


def test_the_normal_default_is_unchanged_when_parallel_is_off(tmp_path, repo, stubs):
    code, record = run(make_config(tmp_path), tmp_path, repo, parallel=False, name="serial")
    assert record["status"] == build.READY and "mode" not in record and "parts" not in record
    assert [c["role"] for c in calls(stubs)] == ["builder", "reviewer"]


# Defects the preview's review found, as they bear on the parallel mode


def test_parallel_refuses_a_from_branch_whose_commits_no_review_would_read(tmp_path, repo, stubs):
    with pytest.raises(cli.ColonyError, match="drop --from"):
        build.run_build(make_config(tmp_path), args_for(repo, write(tmp_path), from_branch="origin/main"))
    assert calls(stubs) == [] and gh_calls(stubs) == []


def test_a_parallel_build_with_no_check_at_all_is_not_ready(tmp_path, repo, stubs, monkeypatch):
    config = make_config(tmp_path)
    config["project"]["checks"] = ""
    plan = write(tmp_path, re.sub(r'checks = \["[^"]*"\]\n', "", THREE), "nochecks.toml")
    code, record = run(config, tmp_path, repo, plan=plan, name="nochecks")
    assert (code, record["status"]) == (1, build.BLOCKED) and "no check ran" in record["why"]
    assert record["ready_seconds"] is None and ["pr", "ready", "7"] not in [c[:3] for c in gh_calls(stubs)]


def test_risk_a_fix_brings_in_is_read_again_and_waits_for_the_person(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "m1.py=blocking")
    monkeypatch.setenv("STUB_FIX_EXTRA", "db/migrations/0002_add.sql")
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert (code, record["status"]) == (3, build.PERSON) and "risk-flagged" in record["why"]
    assert any(f.startswith("migrations:") for f in record["risk"])
    first, second = [x for x in record["reviews"] if x["part"] == 1]
    assert (first["seats"], second["seats"]) == (1, 2)  # the fix's read had two reviewers
    assert record["ready_seconds"] is None


def test_a_file_two_parts_change_cleanly_gets_a_review_of_its_merged_content(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "shared-edit")
    plan = write(tmp_path, THREE.rsplit("\n[[cards]]", 1)[0], "two.toml")
    code, record = run(make_config(tmp_path), tmp_path, repo, plan=plan, name="two")
    assert record["status"] == build.READY, record["why"]
    assert not any("merge conflict" in e["what"] for e in record.get("events", []))
    wt = tmp_path / "wt" / "demo-build-two"
    final = git(wt, "rev-parse", "HEAD")
    merged = (wt / "shared.txt").read_text()
    assert "part 1 was here" in merged and "part 2 was here" in merged  # neither part's reviewer saw this content
    (integration,) = [x for x in record["reviews"] if x["part"] == 0]
    assert (integration["base"], integration["head"], integration["paths"]) == (record["base"], final, ["shared.txt"])
    diff = (tmp_path / "wt" / "demo-build-two-reports" / "integration-review-1.diff").read_text()
    assert "+part 1 was here" in diff and "+part 2 was here" in diff  # the merged content, both parts' lines
    assert record["checks"][-1]["head"] == final and record["final_head"] == final


def test_every_resumed_reviewers_reply_is_recorded_with_the_exact_range_it_covered(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_REVIEW", "m1.py=blocking")
    code, record = run(make_config(tmp_path), tmp_path, repo)
    assert record["status"] == build.READY, record["why"]
    first, second = [x for x in record["reviews"] if x["part"] == 1]
    assert first["resumed"] == [False] and second["resumed"] == [True]
    assert second["sessions"] == first["sessions"]  # the same reviewer session, resumed
    assert second["base"] == first["head"] != second["head"] and second["paths"] == ["m1.py"]
    part = tmp_path / "wt" / "demo-build-bunch-p1"
    assert second["head"] == git(part, "rev-parse", "HEAD") and first["base"] == record["base"]
    reread = [c for c in calls(stubs) if c["role"] == "reviewer" and c["resume"]]
    brief = Path(reread[0]["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
    assert f"Set `reviewed_base` to {first['head']} and `reviewed_head` to {second['head']}, exactly" in brief


def test_the_size_rule_gives_a_big_part_two_reviewers_and_never_asks_the_person(tmp_path, repo, stubs, monkeypatch):
    monkeypatch.setenv("STUB_BUILD", "big")
    plan = write(tmp_path, THREE.split("\n[[cards]]")[0] + "\n[[cards]]" + THREE.split("\n[[cards]]")[1], "one.toml")
    code, record = run(make_config(tmp_path), tmp_path, repo, plan=plan, name="big")
    assert record["status"] == build.READY, record["why"]
    assert record["reviews"][0]["seats"] == 2 and record["size_rule"] == "[build] parallel.size = 'part'"
    code, record = run(make_config(tmp_path, 'parallel = { size = "none" }'), tmp_path, repo, plan=plan, name="big2")
    assert record["status"] == build.READY and record["reviews"][0]["seats"] == 1


def test_a_name_taken_by_an_earlier_parallel_build_names_every_worktree_and_branch_to_remove(tmp_path, repo, stubs):
    run(make_config(tmp_path), tmp_path, repo)
    with pytest.raises(cli.ColonyError) as said:
        build.run_build(make_config(tmp_path), args_for(repo, write(tmp_path)))
    text = str(said.value)
    for k in (1, 2, 3):
        assert f"demo-build-bunch-p{k}" in text and f"git branch -D demo/build-bunch-p{k}" in text
    assert "git branch -D demo/build-bunch;" in text or text.endswith("git branch -D demo/build-bunch")


# The one live run's false `blocked`


ORIGIN_DEV_CHECK = ("git rev-parse -q --verify origin/dev >/dev/null || "
                    "{ echo 'the base origin/dev names no commit here'; exit 2; }")


def test_the_projects_check_finds_the_repos_own_base_when_the_pull_request_goes_elsewhere(tmp_path, repo, stubs):
    """Live run m-fast, when this mode was called fast: the project's check compared with origin/dev, the repo's
    own base, which the build's clone, made from one branch, lacked. It exited 2, the task checks after it printed
    OK, and the build ended `blocked: the checks fail on the final head: OK`. Parallel mode fetches the repo's own
    base beside the pull request's, as normal mode does."""
    git(tmp_path, "--git-dir", str(tmp_path / "origin.git"), "branch", "dev", "main")  # never fetched by the clone
    assert not git(repo, "branch", "-r", "--list", "origin/dev").strip()
    config = make_config(tmp_path)
    config["project"].update(base="dev", checks=ORIGIN_DEV_CHECK)  # the repo's own base; this pull request: main
    code, record = run(config, tmp_path, repo, base="main")
    assert (code, record["status"]) == (0, build.READY), record["why"]
    assert record["checks"][-1]["result"] == "pass"
    assert set(record["coverage"]) == {"m1.py", "m2.py", "m3.py"}
    assert all(v.startswith(f"p{k}-1 ") for k, v in zip((1, 2, 3), (record["coverage"][f"m{n}.py"]
                                                                   for n in (1, 2, 3))))


def test_a_failing_final_check_is_named_by_its_own_step_never_by_a_later_steps_ok(tmp_path, repo, stubs):
    config = make_config(tmp_path)
    config["project"]["checks"] = "echo 'starting'; echo 'boom: the real failure'; exit 3"
    plan = write(tmp_path, THREE.replace('checks = ["test -f m3.py"]', 'checks = ["echo OK"]'), "named.toml")
    code, record = run(config, tmp_path, repo, plan=plan, name="named")
    assert (code, record["status"]) == (1, build.BLOCKED)
    assert "exited 3" in record["why"] and "boom: the real failure" in record["why"]
    assert not record["why"].endswith(": OK")


# How many parts


def test_parts_past_the_accounts_cap_are_refused_never_quietly_fewer(tmp_path, repo, stubs):
    config = make_config(tmp_path)
    config["accounts"]["one"]["max_busy"] = 2
    with pytest.raises(cli.ColonyError, match=r"would run 3 parts at once.*at most 2 helpers.*parts = 2"):
        build.run_build(config, args_for(repo, write(tmp_path)))
    assert calls(stubs) == [] and not (tmp_path / "wt").exists()
    code, record = run(make_config(tmp_path, "parallel = { parts = 2 }"), tmp_path, repo, name="two")
    assert record["status"] == build.READY and len(record["parts"]) == 2
    assert (record["parts_asked"], record["parts_cap"], record["independent_groups"]) == (2, 3, 3)


def test_parts_past_this_computers_cap_are_refused(tmp_path, repo, stubs, monkeypatch):
    from colony import capacity

    real = capacity.limits
    monkeypatch.setattr(capacity, "limits", lambda config, *a, **k: {**real(config, *a, **k), "helpers": 1})
    with pytest.raises(cli.ColonyError, match="this computer runs at most 1 helpers"):
        build.run_build(make_config(tmp_path), args_for(repo, write(tmp_path)))


def test_a_plan_with_fewer_independent_groups_runs_that_many_parts(tmp_path, repo, stubs, capsys):
    plan = write(tmp_path, THREE.replace('files = ["m3.py"]', 'files = ["m1.py"]'), "shared.toml")
    assert build.run_build(make_config(tmp_path), args_for(repo, plan, dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "2 at once: [build] parallel.parts asks 3, the plan has 2 independent group(s)" in out


def test_the_persons_last_message_starts_a_parallel_build_word_for_word(tmp_path, repo, stubs, monkeypatch):
    from colony import watch

    words = "Two modules, word for word.\n\n## One\nFix `m1.py`.\n\n## Two\nFix `m2.py`.\n"
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": "hi"}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": words}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}}]) + "\n")
    monkeypatch.setattr(watch, "transcript", lambda *a, **k: transcript)
    code = build.run_build(make_config(tmp_path), args_for(repo, None, last_request=True, name="last"))
    record = json.loads((tmp_path / "wt" / "demo-build-last-reports" / "record.json").read_text())
    assert (code, record["status"]) == (0, build.READY), record["why"]
    assert record["from_request"] and [p["cards"] for p in record["parts"]] == [["One"], ["Two"]]
    for c in calls(stubs):
        assert words.strip() in Path(c["prompt"].split(" at ", 1)[1].split(" and follow")[0]).read_text()
