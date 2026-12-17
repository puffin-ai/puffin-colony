"""The self-improving agent (improve.py): asked once at setup, on by default; each task predicted from similar past
tasks and recalibrated after each finished one; its steps in the history and in the report; a slow task, a
refused command, a check rerun and a stuck wait logged as Colony bugs with their slowest step; and a round that files
one issue per top cause and sends the orchestrator one line."""
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from colony import batch, cli, cycle, folders, improve, predict, profile, tidy, wait, watch

T0 = 1_800_000_000.0
CONFIG = """[project]
name = "demo"
repo = "ana/demo"
base = "main"
checks = "make check"
[accounts.main]
config_dir = "~/main"
person = "ana"
[people.ana]
accounts = ["main"]
[roles]
lead = { model = "m", effort = "high" }
builder = { model = "m", effort = "medium" }
reviewer = { model = "m", effort = "high" }
walker = { model = "m", effort = "medium" }
fixer = { model = "m", effort = "medium" }
[gate]
rubric = ["bugs"]
max_rounds = 3
walk = false
[budget]
provider_dollars = 0
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          capture_output=True, text=True, check=True).stdout


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A fresh home folder, and a working folder outside any git checkout."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "home").mkdir()
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return tmp_path / "home"


@pytest.fixture
def repo(home, tmp_path, monkeypatch) -> Path:
    """A set-up repo, `demo` on base main, with [improve] as `extra` gives it."""
    root = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", str(root))
    (root / ".colony").mkdir()
    (root / ".colony" / "colony.toml").write_text(CONFIG)
    monkeypatch.chdir(root)
    return root


def config_with(root: Path, improve_table: str = "") -> dict:
    path = root / ".colony" / "colony.toml"
    if improve_table:
        path.write_text(path.read_text() + "\n[improve]\n" + improve_table + "\n")
    return cli.load_config()


def card_text(size: str = "S", tiny: bool = False) -> str:
    return ("TINY: a typo\n" if tiny else "") + f"predicted: {size}, 2 min\nFiles: src/a.py"


def finish(config: dict, card: int, minutes: float, size: str = "S", start: float = T0, steps=()) -> dict:
    improve.task_open(config, card, card_text(size), now=start)
    for name, spent in steps:
        improve.step(config, name, spent, card, now=start + 1)
    return improve.task_done(config, card, now=start + minutes * 60)


def kinds(kind: str) -> list[dict]:
    return [r for r in improve.read() if r["kind"] == kind]


def say_yes(config: dict, words: str = "yes") -> list[str]:
    """The person's answer to the round's pending proposal, as the lead records it with `colony answer`, then the
    filing the next round or wait makes of it (improve.file_approved)."""
    from colony import decisions

    [item] = [i for i in decisions.read_ledger(config)["items"]
              if i.get(improve.PROPOSAL) and i["status"] == decisions.PENDING]
    decisions.answer(config, item["id"], words)
    return improve.file_approved(config)


# Setup asks once, on by default


def test_setup_asks_once_whether_colony_improves_itself_with_on_the_default(home, capsys):
    out = run(capsys, "profile", "setup")[1]
    assert "Self-improve Colony: on or off?" in out
    assert profile.DEFAULTS["improve.enabled"] == "on"
    assert run(capsys, "profile", "setup", "--defaults")[0] == 0
    assert profile.load().value("improve.enabled") == "on"
    assert "isn't asked again" in run(capsys, "profile", "setup")[1]
    assert run(capsys, "profile", "set", "improve.enabled", "off")[0] == 0
    assert profile.load().value("improve.enabled") == "off"


def test_with_improve_off_nothing_is_logged_or_filed(repo, capsys):
    config = config_with(repo)
    assert run(capsys, "profile", "set", "improve.enabled", "off")[0] == 0
    assert finish(config, 7, 30) is None
    assert improve.bug(config, "check rerun") is None
    assert improve.read() == [] and improve.page_lines(config, T0) == []
    assert improve.after_batch(config, "b1") == []


# Predictions from similar past tasks, recalibrated after each finished one


def test_a_task_is_predicted_from_similar_past_tasks_and_each_finished_one_recalibrates(repo, capsys):
    config = config_with(repo)
    improve.task_open(config, 1, card_text("S"), now=T0)
    assert ("Self-improve expects #1 to take 2 min from the card's own prediction, with no similar past task yet; "
            "at frontier speed 1 min.") in capsys.readouterr().out
    improve.task_done(config, 1, now=T0 + 30)
    for card, minutes in ((2, 1), (3, 1.5)):
        finish(config, card, minutes, start=T0 + card * 1000)
    capsys.readouterr()
    opened = improve.task_open(config, 4, card_text("S"))
    # 0.5, 1 and 1.5 min, the newest weighing most: the weighted median is 1 min
    assert "Self-improve expects #4 to take 1 min from 3 similar past tasks; at frontier speed 1 min." in \
        capsys.readouterr().out
    assert opened["expected"] == {"edit": 1.0} and opened["features"] == {
        "tier": "S", "area": "src", "files": 1, "lines": None, "tests": False, "screen": False}
    finish(config, 5, 6, start=T0 + 9000)  # one more finished task moves the next prediction
    assert improve.forecast_for(config, opened["features"], None, improve.read()).expected == {"edit": 1.5}


def test_the_prediction_is_per_step_from_the_nearest_recent_tasks_with_an_ideal_beside_it():
    def task(tier, area, edit, tests=0.0, waits=0.0):
        steps = {"edit": edit, "tests": tests, "lock waits": waits}
        return {"features": predict.features(tier, [f"{area}/x.py", "tests/test_x.py"]), "steps": steps}

    tasks = [task("L", "web", 20, 5, 9), task("S", "src", 2, 0.5, 1), task("S", "src", 3, 0.5, 2),
             task("S", "src", 2.5, 1, 4), task("L", "web", 30, 5, 9)]
    found = predict.forecast(tasks, predict.features("S", ["src/a.py", "tests/test_a.py"]), nearest=3)
    assert found.similar == 3 and found.expected == {"edit": 2.5, "tests": 0.5, "lock waits": 2.0}
    assert found.ideal == {"edit": 1.0, "tests": 0.5} and found.total == 5.0 and found.ideal_total == 1.5
    assert predict.forecast([], predict.features("TINY", []), fallback=None).expected == {"edit": 0.25}
    assert predict.features("M", ["web/screens/home.tsx"])["screen"] is True
    assert predict.gaps([{"expected": {"edit": 2, "lock waits": 3}, "ideal": {"edit": 1}}]) == {"lock waits": 3.0,
                                                                                                "edit": 1.0}
    assert improve.tier_of(card_text("M")) == "M" and improve.tier_of(card_text(tiny=True)) == "TINY"
    assert improve.tier_of("no prediction") == "S"


def test_colony_stats_steps_shows_expected_ideal_and_actual_per_step(repo, capsys):
    config = config_with(repo)
    finish(config, 7, 3, steps=(("tests", 1),))
    capsys.readouterr()
    code, out, _ = run(capsys, "stats", "--steps")
    assert code == 0
    assert "| #7 | edit | 2 min | 1 min | 2 min |" in out and "| #7 | tests | - | - | 1 min |" in out
    assert "| #7 | **total** | 2 min | 1 min | 3 min |" in out


def test_the_settings_come_from_colony_toml_and_are_checked(repo):
    config = config_with(repo, "bug_factor = 2\nsimilar = 10\ntop = 1\nrepo = \"ana/colony\"")
    assert improve.settings(config) == {"similar": 10, "bug_factor": 2, "every_minutes": 60, "top": 1,
                                        "restarts": 3, "repo": "ana/colony"}
    for table, said in (({"budgets": {"S": 5}}, "has no key 'budgets'"), ({"bug_factor": 1}, "bug_factor"),
                        ({"similar": 2.5}, "similar is a whole number"), ({"repo": "nope"}, "owner/name"),
                        ({"restarts": 0}, "restarts is a number above 0")):
        with pytest.raises(cli.ColonyError, match=said):
            improve.settings({**config, "improve": table})


# A finished task's steps, in the history and in the report


def test_a_finished_tasks_steps_land_in_the_history_and_in_the_report(repo):
    config = config_with(repo)
    task = finish(config, 7, 3, steps=(("startup reading", 0.5), ("lock waits", 1), ("tests", 0.75)))
    assert task["steps"] == {"startup reading": 0.5, "lock waits": 1.0, "tests": 0.75, "edit": 0.75}
    assert task["slowest"] == "lock waits" and task["minutes"] == 3.0
    assert [r["kind"] for r in improve.read()] == ["open", "step", "step", "step", "task"]
    page = "\n".join(improve.page_lines(config, T0 + 600))
    assert "## Colony's own speed" in page
    assert ("| #7 | S | 3 min | not batched yet | none recorded | 2 min | 1 min | lock waits | startup reading 30 s, "
            "edit 45 s, tests 45 s, lock waits 1 min |") in page
    assert "Colony's overhead, expected above ideal a task: edit 1 min." in page


def test_a_declared_wait_is_the_tasks_waiting_step_never_edit(repo, monkeypatch):
    """puffin-colony#278: a helper held on purpose for two hours, then worked five minutes, was logged as `slow task:
    edit`, since task_done counted every minute no step accounted for as edit. Its declared wait is now a step."""
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    config = config_with(repo)
    improve.task_open(config, 7, card_text("S"), now=T0)
    watch.set_intent("demo", "builder-1", "working", "#7", now=T0, config=config)
    watch.set_intent("demo", "builder-1", "holding", "the lead's word", now=T0 + 60, config=config)
    watch.set_intent("demo", "builder-1", "working", "#7", now=T0 + 60 + 120 * 60, config=config)
    # a wait with --for ends at its own end, whenever the next intent comes
    watch.set_intent("demo", "builder-1", "waiting", "CI", until=T0 + 125 * 60, now=T0 + 121 * 60, config=config)
    watch.set_intent("demo", "builder-1", "working", "#7", now=T0 + 200 * 60, config=config)
    task = improve.task_done(config, 7, now=T0 + 205 * 60)
    assert task["steps"] == {"waiting": 124.0, "edit": 81.0} and task["slowest"] == "waiting"
    assert [b["cause"] for b in kinds("bug")] == ["slow task: waiting"]


def test_a_new_wait_keeps_its_own_end_never_the_wait_before_it(repo, monkeypatch):
    """A lead's new `colony intent --for 40 waiting` while a wait ran kept the old wait's end, which had passed, so its
    `colony wait` woke it at once with "has been waiting ... until" an hour before."""
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    config = config_with(repo)
    watch.set_intent("demo", "builder-1", "waiting", "CI", until=T0 + 45 * 60, now=T0, config=config)
    held = watch.set_intent("demo", "builder-1", "waiting", "CI", until=T0 + 90 * 60, now=T0 + 50 * 60, config=config)
    assert held["until"] == T0 + 90 * 60 and held["since"] == T0 + 50 * 60


def test_a_fast_checks_background_run_is_its_tasks_tests_and_lock_waits_never_edit(repo, monkeypatch):
    """puffin-colony#439: a builder's fast check runs in the background (checks.runner), and its minutes, waiting for a
    slot and then running, went on no step, so task_done counted them as edit and filed `slow task: edit`."""
    from colony import checks

    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    config = config_with(repo)
    now = time.time()
    improve.task_open(config, 7, card_text("S"), now=now - 10 * 60)
    folder = checks.runs_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    for run_id, helper in (("fast-mine", "builder-1"), ("fast-other", "builder-9")):  # another's run logs nothing
        path, _, _ = checks.run_files(folder, run_id)
        path.write_text(json.dumps({
            "id": run_id, "kind": "fast", "label": "fast check", "root": str(repo), "key": run_id, "commit": "c",
            "tree": "t", "command": "sleep 1.2", "pre": "", "cap": 0, "failure_pattern": "",
            "ledger": str(checks.colony_home(config)), "failures": [], "status": "starting",
            "created": now - 3 * 60, "helper": helper}))
        assert checks.runner(str(path)) == 0
    steps = {r["step"]: r["minutes"] for r in kinds("step")}
    assert len(kinds("step")) == 2 and 2.9 < steps["lock waits"] < 3.2 and 0.02 <= steps["tests"] < 0.1
    task = improve.task_done(config, 7, now=time.time())
    assert set(task["steps"]) == {"lock waits", "tests", "edit"} and task["steps"]["edit"] < 7.1


# Tokens per card, by the one count colony stats uses


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_finished_tasks_tokens_are_measured_in_its_helpers_transcripts_as_colony_stats_counts_them(
        repo, home, monkeypatch, capsys):
    config = config_with(repo)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    start = time.time() - 600  # the transcript is written after the task opened, as a real one is
    folder = home / "main" / "projects" / cycle.project_folder(cycle.main_root())
    folder.mkdir(parents=True)
    lines = [{"type": "user", "timestamp": stamp(start), "message": {"content": "You are builder-1."}},
             {"type": "assistant", "timestamp": stamp(start + 60), "requestId": "r1",
              "message": {"id": "a", "usage": {"input_tokens": 1_200_000, "output_tokens": 300_000}}},
             {"type": "assistant", "timestamp": stamp(start + 400), "requestId": "r2",  # after its done line
              "message": {"id": "b", "usage": {"input_tokens": 5_000_000}}}]
    (folder / "s1.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    task = finish(config, 7, 3, start=start)
    assert (task["tokens"], task["tokens_how"]) == (1_500_000.0, "measured")
    assert improve.tokens_words(task) == "1.5M measured"
    assert "| #7 | S | 3 min | not batched yet | 1.5M measured |" in run(capsys, "improve")[1]


def test_a_card_with_no_transcript_on_this_computer_has_its_predicted_tokens_or_none(repo, monkeypatch):
    config = config_with(repo)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    improve.task_open(config, 7, "predicted: S, 2 min, 3M tokens\nFiles: src/a.py", now=T0)
    task = improve.task_done(config, 7, now=T0 + 180)
    assert (task["tokens"], task["tokens_how"]) == (3_000_000.0, "predicted")
    assert improve.tokens_words(task) == "3.0M predicted"
    bare = finish(config, 8, 3, start=T0 + 600)  # no tokens in its prediction line either
    assert (bare["tokens"], bare["tokens_how"]) == (None, "none")
    assert improve.tokens_words(bare) == "none recorded"


def spent(home: Path, name: str, at: float, tokens: int) -> None:
    """A helper's transcript that spent `tokens` a minute after `at`."""
    folder = home / "main" / "projects" / cycle.project_folder(cycle.main_root())
    folder.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "user", "timestamp": stamp(at), "message": {"content": f"You are {name}."}},
             {"type": "assistant", "timestamp": stamp(at + 60), "requestId": f"r-{name}",
              "message": {"id": f"m-{name}", "usage": {"input_tokens": tokens}}}]
    (folder / f"{name}.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")


def test_a_task_whose_measured_tokens_pass_its_prediction_is_a_costly_task_bug(repo, home, monkeypatch):
    config = config_with(repo)
    start = time.time() - 600
    for card, name, tokens, line in ((7, "builder-1", 4_000_000, "predicted: S, 2 min, 2M tokens"),
                                     (8, "builder-2", 2_500_000, "predicted: S, 2 min, 2M tokens"),  # under 1.5x
                                     (9, "builder-3", 9_000_000, "predicted: S, 2 min"),  # no predicted tokens
                                     (10, "builder-4", 0, "predicted: S, 2 min, 1M tokens")):  # none measured
        monkeypatch.setenv(cli.SESSION_ENV, name)
        if tokens:
            spent(home, name, start, tokens)
        improve.task_open(config, card, line + "\nFiles: src/a.py", now=start)
        improve.task_done(config, card, now=start + 90)
    costly = [b for b in kinds("bug") if b["cause"].startswith("costly task")]
    assert [(b["cause"], b["card"], b["tokens"], b["predicted_tokens"]) for b in costly] == \
        [("costly task: edit", 7, 4_000_000.0, 2_000_000.0)]
    assert "4.0M tokens against its predicted 2.0M" in costly[0]["what"]



def test_a_rounds_issue_names_the_tokens_of_each_task_its_cause_came_from(repo, github, monkeypatch):
    config = config_with(repo)
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    finish(config, 7, 30)  # past 1.5 times its expected time: a slow task bug
    improve.bug(config, "slow task: edit", "another", 8, "edit")
    assert improve.run_round(config, "now")
    assert say_yes(config)
    created = [c for c in github if c[:2] == ("issue", "create")]
    body = created[0][created[0].index("--body") + 1]
    assert "Tokens per task: none recorded." in body  # #7's task; #8 has no finished task to name
    assert "#7" not in body and "#8" not in body
    task = {"card": 7, "tokens": 1_500_000.0, "tokens_how": "measured"}
    assert "Tokens per task: 1.5M measured." in improve.issue_body("slow task: edit", [{"card": 7}], "now", {7: task})


# Quality per card: the review's open count, fix rounds, a failed walk and a reopen after merge


REOPEN = "2026-12-06T13:47:00Z"


def newest_quality(card: int) -> dict:
    """The quality of the card's newest finished task in the history."""
    records = improve.read()
    return improve.quality_of(records, [r for r in records if r["kind"] == "task" and r.get("card") == card][-1])


def test_each_quality_field_joins_the_finished_task_it_follows_and_shows_beside_its_time(repo, capsys):
    config = config_with(repo)
    finish(config, 7, 3)
    improve.quality(config, 7, review_open=2, fix_rounds=1, walk_failed=True, now=T0 + 400)
    task = improve.tasks_of(improve.read())[-1]
    assert improve.quality_of(improve.read(), task) == {"review_open": 2, "fix_rounds": 1, "walk_failed": True}
    assert improve.quality_words(newest_quality(7)) == \
        "2 open in review, 1 fix round, walk failed"
    assert improve.quality_words({"review_open": 0, "fix_rounds": 0, "walk_failed": False}) == \
        "0 open in review, no fix round"
    assert improve.quality(config, 7, speed=1) is None  # no such field: it says so on stderr, and logs nothing
    assert len(kinds("quality")) == 1
    out = run(capsys, "improve")[1]
    assert "| Card | Tier | Time | Quality | Tokens | Expected |" in out
    assert "| #7 | S | 3 min | 2 open in review, 1 fix round, walk failed |" in out


def test_a_batch_logs_repeated_fix_rounds_and_a_failed_walk_as_bugs_once_per_card(repo):
    config = config_with(repo)
    finish(config, 7, 1)
    finish(config, 8, 1, start=T0 + 100)
    rounds = [{"open": 2, "fixed": ["7", "8"]}, {"fixed": ["7"], "walk": "fail", "by_card": {"7": {"walk": 1}}}]
    b = SimpleNamespace(state={"rounds": rounds}, cards=["7", "8"], config=config, name="b1")
    batch.record_quality(b)
    batch.record_quality(b)  # a resumed batch records its quality again: no second bug
    found = sorted((r["cause"], r["card"], r["batch"]) for r in kinds("bug") if r["cause"].startswith("quality"))
    assert found == [("quality: fix rounds", 7, "b1"), ("quality: walk failed", 7, "b1")]  # 8 had one fix round
    assert improve.judge_quality(config, 7, "b2", {"fix_rounds": 1, "walk_failed": False}) == []
    assert len(improve.judge_quality(config, 7, "b2", {"fix_rounds": 3})) == 1  # the next batch counts again


def test_a_lead_whose_idle_wakes_cost_more_than_its_work_logs_an_idle_wakes_bug(repo, home, monkeypatch):
    config = config_with(repo)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    start = time.time() - 1300
    folder = home / "main" / "projects" / cycle.project_folder(cycle.main_root())
    folder.mkdir(parents=True)

    def said(at: float, n: int, tokens: int, command: str) -> dict:
        return {"type": "assistant", "timestamp": stamp(start + at), "requestId": f"r{n}",
                "message": {"id": f"m{n}", "usage": {"input_tokens": tokens},
                            "content": [{"type": "tool_use", "id": f"t{n}", "name": "Bash",
                                         "input": {"command": command}}]}}

    def woke(at: float, n: int) -> dict:
        return {"type": "user", "timestamp": stamp(start + at),
                "message": {"content": f"<task-notification>\n<tool-use-id>t{n}</tool-use-id>\n<status>completed"
                                       "</status>\n</task-notification>"}}

    lines = [{"type": "user", "timestamp": stamp(start), "message": {"content": "Run `colony` and start."}},
             said(10, 1, 10_000, "colony wait"),
             woke(600, 1), said(610, 2, 300_000, "colony wait"),  # woke, read nothing worth doing, waits again
             woke(1200, 2), said(1210, 3, 50_000, "colony post 7 builder-1 'answer: yes'"),
             said(1220, 4, 20_000, "colony wait")]
    (folder / "lead-session.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    logged = improve.idle_check(config, now=start + 1300, session_id="lead-session")
    assert (logged["cause"], logged["lead"], logged["idle"], logged["work"]) == \
        ("idle wakes: lead", "ana-lead", 300_000.0, 80_000.0)
    assert "300K tokens against 80K on its work in the last 60 min" in logged["what"]
    assert improve.idle_check(config, now=start + 1400, session_id="lead-session") is None  # checked this hour
    assert [r["kind"] for r in improve.read()] == ["idle", "bug"]
    monkeypatch.setenv(wait.LEAD_ENV, "bo-lead")  # another lead's session: no transcript of its own, no bug
    assert improve.idle_check(config, now=start + 1400, session_id="other") is None
    assert [r["lead"] for r in kinds("idle")] == ["ana-lead", "bo-lead"]


@pytest.mark.parametrize("command", [
    "colony open builder-3", "colony --here open builder-3", "colony helpers 2 --open", "colony stop builder-3",
    "colony board set 7 Last_update=now", "colony plan add x", "colony claim", "colony borrow apps/web/ --card 7",
    "colony lend apps/web/", "git commit -F msg.txt", "gh pr create --body-file pr.md"])
def test_a_wake_that_runs_a_leads_other_work_counts_as_work_not_idle(command):
    """A lead's wake that opens or stops helpers, keeps the board or the plan, lends paths, commits or opens a pull
    request did its work, so its tokens never count as idle."""
    assert improve.WORK_COMMAND.search(command)


def test_a_wake_that_only_reads_stays_idle():
    for command in ("colony wait", "colony ack", "colony who", "git log --oneline -3", "gh pr view 7", "colony report x"):
        assert not improve.WORK_COMMAND.search(command), command


def test_an_idle_check_with_no_session_id_or_outside_a_checkout_reads_nothing_and_says_nothing(
        repo, home, monkeypatch, capsys, tmp_path):
    """Regression (#560's CI): a lead's wait outside a git checkout said "self-improve logged nothing: … not in a git
    checkout" on stderr at each stale check, since the idle check looked for the repo's transcripts folder."""
    config = config_with(repo)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-lead")
    assert improve.idle_check(config, now=time.time(), session_id="") is None  # no id, no transcript of its own
    assert kinds("idle") == []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cycle, "main_root", lambda: (_ for _ in ()).throw(cli.ColonyError("not in a git checkout")))
    assert improve.idle_wakes(config, "ana-lead", datetime.now(timezone.utc), datetime.now(timezone.utc),
                              "lead-session") == (0.0, 0.0)
    assert capsys.readouterr().err == ""


def test_a_reopen_after_merge_is_added_later_to_the_same_cards_record_once(repo):
    config = config_with(repo)
    finish(config, 7, 3)
    improve.quality(config, 7, review_open=0, fix_rounds=0, walk_failed=False, now=T0 + 400)
    improve.quality(config, 7, reopened_at=REOPEN, now=T0 + 9000)
    assert improve.quality(config, 7, reopened_at=REOPEN, now=T0 + 9600) is None  # the same reopen, seen again
    assert newest_quality(7) == {"review_open": 0, "fix_rounds": 0, "walk_failed": False,
                                                       "reopened": 1}
    improve.quality(config, 7, reopened_at="2026-12-07T09:00:00Z", now=T0 + 20000)
    assert improve.quality_words(newest_quality(7)) == \
        "0 open in review, no fix round, reopened 2 times"
    finish(config, 7, 2, start=T0 + 30000)  # the card's next part: its own record starts clean
    assert newest_quality(7) == {}
    assert improve.quality_of(improve.read(), improve.tasks_of(improve.read())[0])["reopened"] == 2


def at(stamp: str) -> float:
    return cycle.moment(stamp).timestamp()


def iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_tidy_adds_a_reopen_after_merge_to_the_cards_quality_once(repo, monkeypatch):
    config = config_with(repo)
    finish(config, 30, 3, start=at("2026-12-06T13:00:00Z"))  # done before its pull request merged and the reopen
    monkeypatch.setattr(tidy, "reopened", lambda repo_name, numbers: {30: REOPEN})
    items = [{"number": 30, "title": "builder-1: card 30", "state": "OPEN", "fields": {}, "on_board": False}]
    pull = {"number": 95, "headRefName": "builder-1/30", "baseRefName": "dev", "state": "MERGED", "body": "",
            "mergedAt": "2026-12-06T13:30:00Z"}
    steps, closing = tidy.finished_steps(config, items, lambda: [pull])
    assert closing == set() and [s.says for s in steps] == [
        f"#30: reopened at {REOPEN} after #95 merged: added to its quality"]
    steps[0].do()
    assert newest_quality(30) == {"reopened": 1}
    assert tidy.finished_steps(config, items, lambda: [pull])[0] == []  # recorded already: no step again


def test_a_reopen_joins_the_task_done_before_it_not_the_next_part_done_before_tidy_ran(repo, monkeypatch):
    """Regression (builder-6's review of #3761): tidy recorded a reopen at the time it ran, so a card reopened for its
    next part, whose part 2 was done before that tidy, had the reopen counted on part 2 and none on part 1."""
    config = config_with(repo)
    now, hour = time.time(), 3600
    finish(config, 31, 3, start=now - 5 * hour)  # part 1, done 5 h ago
    finish(config, 31, 3, start=now - hour - 600)  # part 2, done before tidy runs
    monkeypatch.setattr(tidy, "reopened", lambda repo_name, numbers: {31: iso(now - 2 * hour)})
    items = [{"number": 31, "title": "builder-1: card 31", "state": "OPEN", "fields": {}, "on_board": False}]
    pull = {"number": 96, "headRefName": "builder-1/31", "baseRefName": "dev", "state": "MERGED", "body": "",
            "mergedAt": iso(now - 4 * hour)}  # part 1's pull request; part 2's hasn't merged, so the reopen holds
    steps, closing = tidy.finished_steps(config, items, lambda: [pull])
    assert closing == set() and len(steps) == 1
    steps[0].do()
    records = improve.read()
    part1, part2 = [t for t in improve.tasks_of(records) if t["card"] == 31]
    assert (improve.quality_of(records, part1).get("reopened"), improve.quality_of(records, part2).get("reopened")) \
        == (1, None)


def test_tidy_adds_a_merged_revert_of_a_cards_pull_request_to_its_quality_once(repo):
    config = config_with(repo)
    finish(config, 32, 3, start=at("2026-12-06T12:00:00Z"))
    merged = {"number": 96, "headRefName": "builder-1/32", "state": "MERGED", "body": "",
              "mergedAt": "2026-12-06T12:30:00Z"}
    revert = {"number": 97, "headRefName": "revert-96-builder-1/32", "state": "MERGED", "body": "Reverts ana/demo#96",
              "mergedAt": "2026-12-06T14:00:00Z"}
    open_revert = {"number": 98, "headRefName": "x", "state": "OPEN", "body": "Reverts ana/demo#96", "mergedAt": None}
    untracked = {"number": 99, "headRefName": "builder-1/40", "state": "MERGED", "body": "Closes #41",
                 "mergedAt": "2026-12-06T12:40:00Z"}
    reverts_untracked = {"number": 100, "headRefName": "revert-99-builder-1/40", "state": "MERGED", "body": "",
                         "mergedAt": "2026-12-06T14:10:00Z"}  # GitHub's branch names it, but no task for #40 or #41
    pulls = [merged, revert, open_revert, untracked, reverts_untracked]
    steps = tidy.revert_steps(config, pulls)
    assert [s.says for s in steps] == [
        "#32: #96 was reverted by #97, merged at 2026-12-06T14:00:00Z: added to its quality"]
    steps[0].do()
    assert newest_quality(32) == {"reverted": 1}
    assert improve.quality_words(newest_quality(32)) == "reverted"
    assert [r["at"] for r in kinds("quality")] == [at("2026-12-06T12:30:00Z")]  # at the time #96 merged
    assert tidy.revert_steps(config, pulls) == []  # recorded already: no step again
    again = dict(revert, number=101, body="", mergedAt="2026-12-06T15:00:00Z")  # GitHub's branch alone names it too
    assert [s.says for s in tidy.revert_steps(config, [merged, again])] == [
        "#32: #96 was reverted by #101, merged at 2026-12-06T15:00:00Z: added to its quality"]


def test_a_revert_joins_the_part_it_reverts_not_the_next_part_done_before_it_merged(repo):
    """Regression (builder-8's review of #299): a revert was recorded at the time it merged, so a revert of part 1
    merged after part 2 was done counted on part 2 and none on part 1."""
    config = config_with(repo)
    finish(config, 33, 3, start=at("2026-12-06T10:00:00Z"))  # part 1
    finish(config, 33, 3, start=at("2026-12-06T13:00:00Z"))  # part 2, done before part 1's revert merges
    merged = {"number": 96, "headRefName": "builder-1/33", "state": "MERGED", "body": "",
              "mergedAt": "2026-12-06T11:00:00Z"}  # part 1's pull request
    revert = {"number": 97, "headRefName": "revert-96-builder-1/33", "state": "MERGED", "body": "Reverts ana/demo#96",
              "mergedAt": "2026-12-06T14:00:00Z"}
    [step] = tidy.revert_steps(config, [merged, revert])
    step.do()
    records = improve.read()
    part1, part2 = [t for t in improve.tasks_of(records) if t["card"] == 33]
    assert (improve.quality_of(records, part1).get("reverted"), improve.quality_of(records, part2).get("reverted")) \
        == (1, None)
    assert tidy.revert_steps(config, [merged, revert]) == []  # once: reverted_at keeps the revert's own time


def round_record(r: int, open_count, walk: str = "skipped", by_card=None, fixed=None) -> dict:
    return {"round": r, "open": open_count, "walk": walk, "checks": "pass", **({"by_card": by_card} if by_card else {}),
            **({"fixed": fixed} if fixed else {})}


def test_a_batch_records_each_cards_review_open_count_fix_rounds_and_failed_walk(repo):
    config = config_with(repo)
    one = {"rounds": [round_record(1, 3, "fail", {"12": {"review": 2, "walk": 1}}, ["12"]), round_record(2, 0, "pass")]}
    assert batch.card_quality(one, ["12"]) == {"12": {"review_open": 3, "fix_rounds": 1, "walk_failed": True}}
    two = {"rounds": [round_record(1, 3, "fail", {"12": {"review": 2}, "13": {"review": 1, "walk": 1}}, ["12", "13"]),
                      round_record(2, 1, "pass", {"13": {"review": 1}}, ["13"]), round_record(3, 0, "pass")]}
    assert batch.card_quality(two, ["12", "13"]) == {
        "12": {"review_open": 2, "fix_rounds": 1, "walk_failed": False},
        "13": {"review_open": 1, "fix_rounds": 2, "walk_failed": True}}
    assert batch.card_quality({"rounds": [round_record(1, "skipped")]}, ["12"]) == \
        {"12": {"fix_rounds": 0, "walk_failed": False}}  # no reviewer ran: no open count
    finish(config, 12, 3, start=time.time() - 600)  # done before the batch, which records at the real time
    batch.record_quality(SimpleNamespace(config=config, name="b1", cards={"12": "builder-1/12", "demo": "x"}, state=one))
    # two cards in the batch: #12's open count is the review findings routed to it
    assert newest_quality(12) == {"review_open": 2, "fix_rounds": 1, "walk_failed": True}
    assert all(r.get("card") != "demo" for r in improve.read())


def test_colony_lock_times_its_wait_and_a_test_run_as_steps(repo, monkeypatch):
    config = config_with(repo)
    improve.task_open(config, 7, card_text(), now=T0)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    improve.task_open(config, 8, card_text())
    clock = [T0 + 120]
    monkeypatch.setattr(improve.time, "time", lambda: clock[0])
    with improve.timed(config, "colony-tests", T0):  # held 2 min after it was asked for
        clock[0] = T0 + 300  # and the run under it took 3 min
    steps = {r["step"]: r["minutes"] for r in kinds("step")}
    assert steps == {"lock waits": 2.0, "tests": 3.0} and {r["card"] for r in kinds("step")} == {8}


# Colony bugs, with their slowest step


def test_a_task_past_one_and_a_half_times_its_expected_time_is_a_bug_with_its_slowest_step(repo):
    config = config_with(repo)
    finish(config, 7, 2.9, steps=(("tests", 0.2),))  # under 1.5 times the card's own 2 min: no bug
    assert kinds("bug") == []
    finish(config, 8, 4.5, start=T0 + 1000, steps=(("tests", 3),))  # expected 2.9 min from #7, so past 4.35 min
    found = kinds("bug")
    assert [(b["cause"], b["slowest"], b["card"]) for b in found] == [("slow task: tests", "tests", 8)]
    assert found[0]["what"] == "a S task took 4.5 min against its expected 2.9 min, 3 min of it on tests"


@pytest.fixture
def running(repo, monkeypatch):
    """Card 3760: #7 opened at T0 by lead-a's builder-1, expected 2 min, with no lock queue, no intent, no
    orchestrator and every session alive unless a test says otherwise."""
    config = config_with(repo)
    monkeypatch.setenv(improve.wait.LEAD_ENV, "lead-a")
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    monkeypatch.setattr(improve, "lock_waiting", lambda helper: False)
    monkeypatch.setattr(watch, "read_intent", lambda project, name: {})
    improve.task_open(config, 7, card_text(), now=T0)
    return config


def everyone(*names: str) -> list:
    from types import SimpleNamespace

    return [SimpleNamespace(name=name) for name in names]


def test_a_card_running_past_one_and_a_half_times_its_prediction_is_a_bug_once_while_it_runs(running):
    alive = everyone("lead-a", "builder-1")
    assert improve.running_check(running, T0 + 2.9 * 60, alive) == []  # under 1.5 times 2 min
    assert kinds("bug") == []
    lines = improve.running_check(running, T0 + 4 * 60, alive)
    assert lines == ["#7 (builder-1) runs past 1.5 times its prediction, 4 min against 2 min: stuck on edit past "
                     "its prediction"]
    found = kinds("bug")
    assert [(b["cause"], b["card"], b["running"], b["opened"]) for b in found] == [
        ("slow task, running: edit past its prediction", 7, True, T0)]
    assert improve.running_check(running, T0 + 9 * 60, alive) == []  # once per card
    assert len(kinds("bug")) == 1


def test_a_late_task_another_process_logged_since_this_one_read_is_logged_once(running, monkeypatch):
    """puffin-colony#310: card 3981's running bug was logged twice, 0.15 s apart, by the watchdog and a lead's wait,
    each of which read the history before the other wrote. The second one now finds it under the history's lock."""
    real = improve.stuck_step

    def other_process_first(config, records, opened, now, alive=None):
        stuck = real(config, records, opened, now, alive)
        improve.append({"kind": "bug", "cause": f"slow task, running: {stuck}", "card": opened.get("card"),
                        "slowest": stuck, "running": True, "opened": opened.get("at"), "at": now - 0.15})
        return stuck

    monkeypatch.setattr(improve, "stuck_step", other_process_first)
    assert improve.running_check(running, T0 + 4 * 60, everyone("lead-a", "builder-1")) == []
    assert [(b["card"], b["at"]) for b in kinds("bug")] == [(7, T0 + 4 * 60 - 0.15)]


def test_a_done_task_whose_diff_changed_nothing_keeps_its_cards_features(repo, monkeypatch):
    """puffin-colony#310: a Colony fix card's done line, posted from a folder whose HEAD changed nothing, filed its task
    with no area and no files, so the next Colony fix card was predicted from app tasks at 13.7 min and ran past it.
    An empty diff now keeps the card's planned features."""
    config = config_with(repo)
    monkeypatch.setattr(improve, "card_branch", lambda opened: None)  # no helper: the folder's HEAD is read
    monkeypatch.setattr(predict, "changed", lambda base, cwd=None, head="HEAD": ([], 0))
    task = finish(config, 7, 3)
    assert (task["features"]["area"], task["features"]["files"]) == ("src", 1)
    monkeypatch.setattr(predict, "changed", lambda base, cwd=None, head="HEAD": (["docs/a.md", "docs/b.md"], 9))
    task = finish(config, 8, 3)
    assert (task["features"]["area"], task["features"]["files"], task["features"]["lines"]) == ("docs", 2, 9)


def test_the_running_line_goes_to_the_orchestrator_when_one_is_alive(running, monkeypatch):
    told = []
    monkeypatch.setattr(improve, "orchestrator", lambda config: "ana-orchestrator")
    monkeypatch.setattr(folders, "tell", lambda config, to, sentence, sender: told.append((to, sentence)))
    assert improve.running_check(running, T0 + 4 * 60, everyone("lead-a", "builder-1")) == []
    assert [to for to, _ in told] == ["ana-orchestrator"] and "#7 (builder-1) runs past" in told[0][1]


def test_a_running_bug_names_the_step_the_card_is_stuck_in(running, monkeypatch):
    now = T0 + 4 * 60

    def stuck(alive=everyone("lead-a", "builder-1")):
        return improve.stuck_step(running, improve.read(), improve.open_tasks(improve.read(), now)[0], now, alive)

    assert stuck(everyone("builder-1")) == "no lead alive"
    assert stuck(everyone("lead-a")) == "no helper alive"
    assert stuck() == "edit past its prediction"
    improve.step(running, "tests", 3, 7, now=T0 + 1)
    assert stuck() == "tests past its prediction"
    monkeypatch.setattr(improve.time, "time", lambda: T0 + 2)  # the refusal comes after the card opened
    improve.refused(running, "post", "a line is at most 300 characters")
    assert stuck() == "refused command: colony post: too-long"
    monkeypatch.setattr(watch, "read_intent", lambda project, name: {"intent": "waiting", "why": "batch b4 to land"})
    assert stuck() == "waiting for a batch"
    monkeypatch.setattr(watch, "read_intent", lambda project, name: {"intent": "holding", "why": "the person"})
    assert stuck() == "holding on purpose"
    monkeypatch.setattr(improve, "lock_waiting", lambda helper: helper == "builder-1")
    assert stuck() == "lock wait"
    assert stuck(None) == "lock wait"  # live sessions unread: no step is guessed from them


def test_a_running_bug_is_never_no_helper_alive_when_github_could_not_be_read(running, monkeypatch):
    """Card 3990: a helper building its card, with its wait keeping its status, was logged as `no helper alive`.
    presence.everyone falls back to this computer's leads alone when GitHub can't be read, and says so in its note;
    live_sessions took that list as everyone, so every helper looked gone. Unread now means unknown: no step is
    guessed from the live sessions, as stuck_step's `alive=None` says."""
    from colony import presence

    now = T0 + 4 * 60
    monkeypatch.setattr(presence, "local", lambda config, now=None: [presence.Status("lead-a", "lead")])
    monkeypatch.setattr(folders, "local_view", lambda alive: alive)

    def unread(config, comments=None):
        raise cli.ColonyError("GitHub answered 403: API rate limit exceeded")

    monkeypatch.setattr(presence, "read", unread)
    assert improve.live_sessions(running) is None
    assert improve.running_check(running, now) == [
        "#7 (builder-1) runs past 1.5 times its prediction, 4 min against 2 min: stuck on edit past its prediction"]
    # read, with builder-1's status gone from it, the helper is no longer alive
    monkeypatch.setattr(presence, "read", lambda config, comments=None: [])
    assert [s.name for s in improve.live_sessions(running)] == ["lead-a"]


def test_no_session_is_read_as_gone_while_this_computer_waits_out_a_rate_limit(running, monkeypatch):
    """#453: a lead alive and building was logged as `no lead alive`. Its status edits waited, so every status went
    past STATUS_STALE and presence read no one live. A rate limit this computer waits out, which holds the status
    edits too, now means unknown, as unread GitHub does."""
    from colony import presence

    monkeypatch.setattr(presence, "everyone", lambda config: ([presence.Status("lead-a", "lead")], [], ""))
    now = improve.wait.GH_CLOCK.now()
    improve.wait.write_json(improve.wait.gh_home() / "calls.json", {"until": now + 60, "written": 0.0})
    assert improve.live_sessions(running) is None
    improve.wait.write_json(improve.wait.gh_home() / "calls.json", {"until": now - 1, "written": 0.0})
    assert [s.name for s in improve.live_sessions(running)] == ["lead-a"]


def test_a_card_logged_late_while_running_is_not_counted_again_when_it_is_done(running):
    improve.running_check(running, T0 + 4 * 60, everyone("lead-a", "builder-1"))
    improve.task_done(running, 7, now=T0 + 10 * 60)
    assert [b["cause"] for b in kinds("bug")] == ["slow task, running: edit past its prediction"]
    assert improve.running_check(running, T0 + 11 * 60, everyone("lead-a", "builder-1")) == []  # done is not running


def test_a_card_running_late_shows_in_the_report_until_it_is_done(running):
    improve.running_check(running, T0 + 4 * 60, everyone("lead-a"))
    page = "\n".join(improve.page_lines(running, T0 + 5 * 60))
    assert "while it runs too." in page and "Running past it now: #7 stuck on no helper alive." in page
    improve.task_done(running, 7, now=T0 + 6 * 60)
    page = "\n".join(improve.page_lines(running, T0 + 7 * 60))
    assert "Running past it now" not in page


def test_an_old_open_task_is_history_not_a_card_running_now(running):
    later = T0 + (improve.RUNNING_HOURS + 1) * 3600
    assert improve.running_check(running, later, everyone("lead-a", "builder-1")) == []
    assert kinds("bug") == []


@pytest.fixture
def done_card(running, monkeypatch, tmp_path):
    """Card 3773: #7 done-posted at T0 + 1 min against its 2 min, still In review on the board, with batch
    worktrees under tmp_path/worktrees and none there yet."""
    running["project"]["worktrees"] = str(tmp_path / "worktrees")
    monkeypatch.setattr(improve, "in_review", lambda config, now: {7})
    improve.task_done(running, 7, now=T0 + 60)
    return running


def batch_state(config: dict, name: str, **state) -> None:
    folder = Path(config["project"]["worktrees"]) / f"demo-batch-{name}" / ".colony" / "reports" / name
    folder.mkdir(parents=True)
    (folder / "state.json").write_text(json.dumps({"batch": name, "cards": {"7": "builder-1/7"}, **state}))


def test_a_done_card_no_batch_picks_up_is_a_bug_once_named_no_batch_started(done_card):
    assert improve.running_check(done_card, T0 + 3.9 * 60, everyone("lead-a")) == []  # under 1.5 times 2 min since done
    lines = improve.running_check(done_card, T0 + 5 * 3600, everyone("lead-a"))  # the onboarding case: hours, no batch
    assert lines == ["#7 (builder-1) waits past 1.5 times its prediction since its done line, 299 min against 2 min: "
                     "stuck on no batch started"]
    found = kinds("bug")
    assert [(b["cause"], b["card"], b["done"], b.get("running")) for b in found] == [
        ("slow task, after done: no batch started", 7, T0 + 60, None)]
    assert improve.running_check(done_card, T0 + 6 * 3600, everyone("lead-a")) == []  # once per done line
    assert len(kinds("bug")) == 1


def test_a_done_card_waits_on_no_batch_while_its_lead_still_builds_another_card(done_card, monkeypatch):
    """Card 4099, puffin-colony#411: the playbook had a lead batch every 3 to 5 done cards, so its first done card
    waits for the others. That wait was logged as `no batch started` at 1.5 times the card's own build time, mostly
    while the same lead's next card was still being built. It counts only once the lead has no card running, from
    the lead's newest done line, and another lead's card holds it up no more."""
    monkeypatch.setattr(improve, "in_review", lambda config, now: {7, 8, 9})
    improve.task_open(done_card, 8, card_text(), now=T0 + 90)  # lead-a's next card, still being built
    monkeypatch.setenv(improve.wait.LEAD_ENV, "lead-b")
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    improve.task_open(done_card, 9, card_text(), now=T0 + 90)  # another lead's card holds #7 up no more
    improve.task_done(done_card, 9, now=T0 + 120)
    monkeypatch.setenv(improve.wait.LEAD_ENV, "lead-a")
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    lines = improve.running_check(done_card, T0 + 3600, everyone("lead-a", "lead-b", "builder-1", "builder-2"))
    assert not [line for line in lines if line.startswith("#7 ")]
    assert [line for line in lines if line.startswith("#9 ")]  # lead-b builds nothing else: its card counts
    assert not [b for b in kinds("bug") if b.get("card") == 7]
    improve.task_done(done_card, 8, now=T0 + 3600 + 60)  # lead-a's last card is done: the batch can start now
    assert not [line for line in improve.running_check(done_card, T0 + 3600 + 3 * 60, everyone("lead-a"))
                if line.startswith("#7 ")]  # under 1.5 times 2 min since lead-a's newest done line
    lines = [line for line in improve.running_check(done_card, T0 + 3600 + 5 * 60, everyone("lead-a"))
             if line.startswith("#7 ")]
    assert lines == ["#7 (builder-1) waits past 1.5 times its prediction since its done line, 64 min against 2 min: "
                     "stuck on no batch started"]


def test_a_done_card_with_no_branch_here_waits_on_no_batch_wherever_its_line_was_posted(running, repo, monkeypatch,
                                                                                         tmp_path):
    """Card 4002: puffin-colony#383 counted `no batch started` for cards whose work lives in Colony's own repo, such as
    a Colony fix or a review, which no batch here ever merges. #389's review: their done lines were posted from the
    main checkout, level with origin, so an empty diff there proves nothing, as for #3920, whose branch changed 2
    files and merged as #3922. The card's own branch decides: #7's is pushed and changed a file, so its wait still
    counts, posted from main; #8 has no branch on this repo's origin, so it waits on no batch."""
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "gitconfig").write_text("")
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "checkout", "-qb", "builder-1/7")
    (repo / "a.py").write_text("x = 1\n")
    git(repo, "add", "a.py")
    git(repo, "commit", "-qm", "the change")
    git(repo, "push", "-q", "origin", "builder-1/7")
    git(repo, "checkout", "-q", "-b", "builder-1/9-revert", "main")  # #389's recheck, open 2: a suffixed branch
    (repo / "b.py").write_text("y = 2\n")
    git(repo, "add", "b.py")
    git(repo, "commit", "-qm", "the revert")
    git(repo, "push", "-q", "origin", "builder-1/9-revert")
    assert improve.card_branch({"helper": "builder-1", "card": 9}) == "HEAD"  # checked out: the folder's own work
    git(repo, "checkout", "-q", "main")  # the done lines are posted from the main checkout, level with origin/main
    running["project"]["worktrees"] = str(tmp_path / "worktrees")
    monkeypatch.setattr(improve, "in_review", lambda config, now: {7, 8, 9})
    improve.task_done(running, 7, now=T0 + 60)
    improve.task_open(running, 8, card_text(), now=T0 + 120)
    improve.task_done(running, 8, now=T0 + 180)
    improve.task_open(running, 9, card_text(), now=T0 + 240)
    improve.task_done(running, 9, now=T0 + 300)
    lines = improve.running_check(running, T0 + 3600, everyone("lead-a"))
    assert [line.split(" ")[0] for line in lines] == ["#7", "#9"]
    assert all(line.endswith("stuck on no batch started") for line in lines)
    assert [(t["card"], t.get("branch"), t["features"]["files"]) for t in kinds("task")] == [
        (7, "origin/builder-1/7", 1), (8, "", 1),  # #8 keeps its planned features: there is no diff of it here
        (9, "origin/builder-1/9-revert", 1)]
    assert improve.nothing_to_merge({"features": {"files": 0, "lines": 0}}) is False  # no branch recorded: counts


def test_a_done_line_logs_nothing_with_improve_off_and_never_stops_on_a_failure(running, capsys, monkeypatch):
    """#389's recheck, open 1: task_done lost @quietly, so a card taken with self-improve on still logged its task
    after it was turned off, and a failure in it stopped the done line, whose caller (watch.note_done) never raises."""
    def unreadable(config, opened, now):
        raise RuntimeError("tokens unreadable")

    tokens = improve.task_tokens
    monkeypatch.setattr(improve, "task_tokens", unreadable)
    assert improve.task_done(running, 7, now=T0 + 60) is None
    assert "self-improve logged nothing: tokens unreadable" in capsys.readouterr().err
    monkeypatch.setattr(improve, "task_tokens", tokens)
    monkeypatch.setattr(improve, "enabled", lambda config: False)  # turned off after #7 was taken with it on
    assert improve.task_done(running, 7, now=T0 + 60) is None
    assert kinds("task") == []


def test_a_done_card_whose_batch_still_runs_is_no_bug_until_the_batch_ends(done_card):
    """#351: four done cards were logged at once as `batch running` while their batch ran its rounds, against their own
    build times of 13 to 26 min. A running batch's time says nothing of a card's, so the card waits for its end."""
    batch_state(done_card, "b4", pid=os.getpid())
    assert improve.batch_step(done_card, 7) == "batch running"
    assert improve.running_check(done_card, T0 + 3600, everyone("lead-a")) == []
    assert kinds("bug") == []
    state = Path(done_card["project"]["worktrees"]) / "demo-batch-b4" / ".colony" / "reports" / "b4" / "state.json"
    state.write_text(json.dumps({"batch": "b4", "cards": {"7": "builder-1/7"}, "pid": os.getpid(),
                                 "result": "stopped: by SIGTERM"}))
    lines = improve.running_check(done_card, T0 + 2 * 3600, everyone("lead-a"))
    assert lines[0].endswith("stuck on batch failed")
    assert [b["cause"] for b in kinds("bug")] == ["slow task, after done: batch failed"]


@pytest.mark.parametrize("state, step", [
    ({"pid": os.getpid(), "result": "stopped: by SIGTERM"}, "batch failed"),
    ({"pid": 0}, "batch failed"),  # no result, and its process ended
    ({"pid": os.getpid(), "result": "done"}, "waiting for the person's merge"),
    ({"pid": os.getpid(), "result": "3 findings open"}, "waiting for the person's merge"),
    ({"pid": os.getpid(), "result": "1 finding open"}, "waiting for the person's merge"),
    ({"pid": os.getpid(), "result": "reviewed: open 2, fast check pass"}, "batch reviewed only"),
])
def test_a_done_card_waiting_past_its_prediction_is_named_for_its_batchs_state(done_card, state, step):
    batch_state(done_card, "b4", **state)
    batch_state(done_card, "b9", cards={"8": "builder-2/8"})  # another card's batch says nothing about #7
    lines = improve.running_check(done_card, T0 + 3600, everyone("lead-a"))
    assert lines[0].endswith(f"stuck on {step}") and kinds("bug")[0]["cause"] == f"slow task, after done: {step}"


def test_a_done_card_in_several_batches_is_named_for_the_newest(done_card):
    """Regression (builder-8's review of #305): a card in a stopped batch and then in a newer running one waits on the
    running one, so the newest state.json that holds it names the step."""
    batch_state(done_card, "b4", pid=os.getpid(), result="stopped: by SIGTERM")
    batch_state(done_card, "b5", pid=os.getpid())
    reports = Path(done_card["project"]["worktrees"])
    os.utime(reports / "demo-batch-b4" / ".colony" / "reports" / "b4" / "state.json", (T0, T0))
    os.utime(reports / "demo-batch-b5" / ".colony" / "reports" / "b5" / "state.json", (T0 + 60, T0 + 60))
    assert improve.batch_step(done_card, 7) == "batch running"


def test_the_board_is_not_read_while_no_done_card_is_due(done_card, monkeypatch):
    """Regression (builder-9's review of #308): the board is read only once a done card waits past its prediction."""
    reads = []
    monkeypatch.setattr(improve, "in_review", lambda config, now: reads.append(now) or {7})
    assert improve.running_check(done_card, T0 + 3.9 * 60, everyone("lead-a")) == []  # under 1.5 times 2 min
    assert reads == []
    improve.running_check(done_card, T0 + 3600, everyone("lead-a"))
    assert reads == [T0 + 3600]


def test_a_merged_card_raises_nothing(done_card, monkeypatch):
    monkeypatch.setattr(improve, "in_review", lambda config, now: {8})  # #7 is Done on the board
    assert improve.running_check(done_card, T0 + 3600, everyone("lead-a")) == []
    monkeypatch.setattr(improve, "in_review", lambda config, now: None)  # the board can't be read: no guess
    assert improve.running_check(done_card, T0 + 3600, everyone("lead-a")) == []
    assert kinds("bug") == []


def test_a_done_card_opened_again_runs_and_is_not_waiting(done_card):
    improve.task_open(done_card, 7, card_text(), now=T0 + 120)
    lines = improve.running_check(done_card, T0 + 3600, everyone("lead-a", "builder-1"))
    assert [b["cause"] for b in kinds("bug")] == ["slow task, running: edit past its prediction"] and len(lines) == 1


def test_a_new_round_started_on_a_done_card_runs_again_and_waits_from_its_next_done_line(done_card, monkeypatch):
    """Card 4028: puffin-colony#399 counted `no batch started` for a card whose lead sent its helper review rounds
    after its done line. Only `colony take` opened a task, so the card stayed done-posted from its first done line on,
    with no batch due. The lead's start line on it now opens it again: it runs, and waits from its next done line."""
    assert improve.task_again(done_card, 8, "builder-1", now=T0 + 90) is None  # never taken: take opens it
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)  # the lead posts the next round's start line
    again = improve.task_again(done_card, 7, "Builder-1", now=T0 + 120)
    assert (again["card"], again["session"], again["helper"], again["at"]) == (7, "lead-a", "builder-1", T0 + 120)
    assert improve.task_again(done_card, 7, "builder-1", now=T0 + 180) is None  # running already
    lines = improve.running_check(done_card, T0 + 3600, everyone("lead-a", "builder-1"))
    assert [b["cause"] for b in kinds("bug")] == ["slow task, running: edit past its prediction"] and len(lines) == 1
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    improve.task_done(done_card, 7, now=T0 + 3660)
    assert improve.running_check(done_card, T0 + 3720, everyone("lead-a", "builder-1")) == []  # under 1.5 times
    lines = improve.running_check(done_card, T0 + 7260, everyone("lead-a", "builder-1"))
    assert lines == ["#7 (builder-1) waits past 1.5 times its prediction since its done line, 60 min against 2 min: "
                     "stuck on no batch started"]
    assert [b.get("done") for b in kinds("bug")] == [None, T0 + 3660]


def test_a_start_line_to_another_helper_on_a_done_card_leaves_its_wait_as_it_was(done_card, monkeypatch):
    """pr402-review.md's open, from builder-71's probe: the lead posts a reviewer's start line on the card it reviews.
    Reopening the card for the reviewer let the reviewer's done line close it with no branch of its own here, so the
    builder's pushed branch never raised its waiting line again. Only the card's own helper reopens it."""
    monkeypatch.setattr(improve, "card_branch", lambda opened: {"builder-1": "origin/builder-1/7"}.get(
        str(opened.get("helper")), ""))
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    assert improve.task_again(done_card, 7, "builder-2", now=T0 + 120) is None
    assert improve.task_again(done_card, 7, "", now=T0 + 120) is None
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    assert improve.task_done(done_card, 7, now=T0 + 3660) is None  # the reviewer's done line closes nothing
    lines = improve.running_check(done_card, T0 + 7260, everyone("lead-a", "builder-1", "builder-2"))
    assert lines == ["#7 (builder-1) waits past 1.5 times its prediction since its done line, 120 min against 2 min: "
                     "stuck on no batch started"]
    assert [r["session"] for r in kinds("open")] == ["lead-a"]


def test_the_waiting_line_goes_to_the_orchestrator_and_the_report_until_the_merge(done_card, monkeypatch):
    told = []
    monkeypatch.setattr(improve, "orchestrator", lambda config: "ana-orchestrator")
    monkeypatch.setattr(folders, "tell", lambda config, to, sentence, sender: told.append((to, sentence)))
    assert improve.running_check(done_card, T0 + 3600, everyone("lead-a")) == []
    assert told == [("ana-orchestrator", "#7 (builder-1) waits past 1.5 times its prediction since its done line, "
                                         "59 min against 2 min: stuck on no batch started")]
    page = "\n".join(improve.page_lines(done_card, T0 + 3700))
    assert "Waiting past it since done: #7 stuck on no batch started." in page
    monkeypatch.setattr(improve, "in_review", lambda config, now: set())  # merged: Done on the board
    assert "Waiting past it" not in "\n".join(improve.page_lines(done_card, T0 + 3800))


def board_items(*cards: tuple[int, str, str]) -> list[dict]:
    """Board items as board.items gives them: each (number, Status, issue state)."""
    return [{"number": n, "state": state, "fields": {"status": status}} for n, status, state in cards]


def test_the_board_is_read_at_most_every_few_minutes_from_its_items_alone(repo, monkeypatch):
    from colony import board, progress

    reads = []
    monkeypatch.setattr(improve, "_review", {"at": None, "cards": None})
    monkeypatch.setattr(board, "find_board", lambda config: {"id": "P1"})
    monkeypatch.setattr(board, "items", lambda found: reads.append(1) or board_items(
        (7, "In review", "OPEN"), (8, "Done", "OPEN"), (9, "In review", "CLOSED")))
    monkeypatch.setattr(progress, "window_of", lambda *a: pytest.fail("no card's issue is read"))
    assert improve.in_review({}, T0) == {7}  # a closed card is Done whatever its Status says
    assert improve.in_review({}, T0 + (improve.REVIEW_MINUTES * 60 - 1)) == {7} and len(reads) == 1
    assert improve.in_review({}, T0 + improve.REVIEW_MINUTES * 60) == {7} and len(reads) == 2
    monkeypatch.setattr(board, "items", lambda found: (_ for _ in ()).throw(cli.ColonyError("gh failed")))
    assert improve.in_review({}, T0 + 3 * improve.REVIEW_MINUTES * 60) is None
    assert improve.in_review({"features": {"board": False}}, T0 + 5 * improve.REVIEW_MINUTES * 60) is None


def test_the_running_check_reads_nothing_with_no_task_opened_or_done_lately(repo, monkeypatch):
    config = config_with(repo)
    for name in ("in_review", "live_sessions", "orchestrator", "enabled"):
        monkeypatch.setattr(improve, name, lambda *a, name=name: pytest.fail(f"{name} was called"))
    assert improve.running_check(config, T0) == []
    improve.append({"kind": "open", "card": 7, "tier": "S", "expected": {"edit": 2.0}, "at": T0 - 49 * 3600})
    assert improve.running_check(config, T0) == []  # history, older than RUNNING_HOURS


def test_the_factor_comes_from_colony_toml(repo):
    config = config_with(repo, "bug_factor = 2")
    finish(config, 7, 3.9)
    assert kinds("bug") == []


def test_a_refused_command_is_a_bug_named_for_the_command_with_its_tasks_slowest_step(repo, capsys, monkeypatch):
    config = config_with(repo)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    improve.task_open(config, 7, card_text())
    improve.step(config, "tests", 2)
    code, _, err = run(capsys, "improve", "step", "nope", "1")
    assert code == 2 and "'nope' is not a step" in err
    assert [(b["cause"], b["slowest"], b["card"]) for b in kinds("bug")] == [("refused: colony improve: other", "tests", 7)]
    assert [(b["command"], b["reason"], b["line"]) for b in kinds("bug")] == [
        ("colony improve", "other", "'<text>' is not a step: the steps are " + ", ".join(improve.STEPS))]
    assert [(r["command"], r["reason"], r["card"]) for r in kinds("refusal")] == [("colony improve", "other", 7)]


def test_a_rules_refusal_is_kept_and_counts_as_a_bug_only_when_a_session_meets_it_again_and_again(repo, monkeypatch):
    """390 refusals, 304 of them a line too long, were each filed as a Colony bug, though most were the rule doing
    its job: one counts once the same session meets it REPEATS times within REPEAT_MINUTES, once a window."""
    config = config_with(repo)
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    clock = iter(T0 + 60 * n for n in range(100))
    monkeypatch.setattr(improve.time, "time", lambda: next(clock))
    message = "a line holds one sentence of at most 300 characters, and this one has 301"
    assert improve.refused(config, "post", message) is None
    assert improve.refused(config, "post", "a line holds one sentence, and this one is empty") is None
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    assert improve.refused(config, "post", message) is None  # another session's refusal is its own
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    assert improve.refused(config, "post", message) is None
    logged = improve.refused(config, "post", message)
    assert (logged["cause"], logged["session"]) == ("refused: colony post: too-long", "builder-1")
    assert "3 times in 60 min" in logged["what"]
    assert improve.refused(config, "post", message) is None  # once a window
    assert [r["reason"] for r in kinds("refusal")] == ["too-long", "empty", "too-long", "too-long", "too-long",
                                                       "too-long"]
    assert len(kinds("bug")) == 1


def test_github_down_is_never_a_colony_bug_and_a_rate_limit_is_one_at_once(repo, monkeypatch):
    config = config_with(repo)
    for _ in range(improve.REPEATS):
        improve.refused(config, "board", "GitHub's rate limit is spent: rate-limited, retry after 60 s")
    assert [b["reason"] for b in kinds("bug")] == ["rate-limited"] * improve.REPEATS
    for _ in range(improve.REPEATS + 1):
        assert improve.refused(config, "board", "gh failed: HTTP 502: Bad Gateway") is None
    assert [r["reason"] for r in kinds("refusal")] == ["rate-limited"] * improve.REPEATS + ["github-down"] * 4
    assert len(kinds("bug")) == improve.REPEATS


def test_a_too_long_line_is_logged_as_too_long_and_never_with_the_sentence_it_quotes(repo):
    config = config_with(repo)
    sentence = "done: the board now reads every lead's cards from one shared copy " * 6
    with pytest.raises(cli.ColonyError) as refusal:
        improve.wait.check_sentence(sentence)
    improve.refused(config, "post", str(refusal.value), ["post", "7", "lead", sentence])
    [logged] = kinds("refusal")
    assert (logged["command"], logged["reason"]) == ("colony post", "too-long")
    assert logged["line"].startswith("a line holds one sentence of at most 300 characters, and this one has 396")
    assert logged["line"].endswith("--attach <file>; cut at 300:<text>…") and "board" not in logged["line"]


@pytest.mark.parametrize("gap", ["  ", "\t", "\n", " \r\n "])
def test_a_too_long_sentence_with_odd_whitespace_is_never_logged_in_any_shape(repo, gap):
    """Regression: the attempted text was matched with its whitespace collapsed while the line kept it, so a quoted
    sentence with a double space, a tab or a newline was logged as the agent wrote it."""
    config = config_with(repo)
    sentence = gap.join("done: the board now reads every lead's cards from one shared copy".split()) * 6
    with pytest.raises(cli.ColonyError) as refusal:
        improve.wait.check_sentence(sentence)
    improve.refused(config, "post", str(refusal.value), ["post", "7", "lead", sentence])
    [logged] = kinds("refusal")
    assert logged["reason"] == "too-long" and logged["line"].endswith("--attach <file>; cut at 300:<text>…")
    assert not any(word in logged["line"] for word in ("board", "reads", "cards", "shared"))


def test_a_quoted_text_is_taken_out_however_it_is_quoted(repo):
    config = config_with(repo)
    sentence = "progress:\tthe  board\nreads every card"
    improve.refused(config, "post", f"cannot send {sentence!r} or \"{sentence}\" now", ["post", "7", sentence])
    [logged] = kinds("refusal")
    assert logged["line"] == "cannot send '<text>' or \"<text>\" now"


def test_a_wrong_kind_line_is_its_own_kind_and_never_logs_the_word_it_quotes(repo):
    config = config_with(repo)
    sentence = "progress: the board reads"
    with pytest.raises(cli.ColonyError) as refusal:
        tidy.check_kind(False, "lead", sentence)
    improve.refused(config, "post", str(refusal.value), ["post", "7", "lead", sentence])
    [logged] = kinds("refusal")
    assert (logged["command"], logged["reason"]) == ("colony post", "wrong-kind")
    assert "and this one starts '<text>'" in logged["line"] and "progress:" not in logged["line"]
    assert "a helper's line to its lead starts with" in logged["line"]


def test_a_refusal_line_is_cut_to_200_characters_with_its_secrets_taken_out(repo):
    config = config_with(repo)
    token = "ghp_" + "a1" * 15
    improve.refused(config, "report", f"cannot read {token}, " + "x " * 200, ["report"])
    [logged] = kinds("refusal")
    assert logged["reason"] == "other" and token not in logged["line"] and len(logged["line"]) == improve.LINE_MAX
    assert logged["line"].startswith("cannot read <secret>, x x")


@pytest.mark.parametrize("message, kind", [
    ("a line holds one sentence, and this one is empty", "empty"),
    ("a line holds one sentence of at most 300 characters, and this one has 301", "too-long"),
    ("C:/Users/ana/x.md is a path on this computer, so attach it with --attach", "local-path"),
    ("a line reaches sessions on other computers, where /tmp/n.md doesn't exist: send the file's text", "local-path"),
    ("keep it to one line of at most 120 characters; this one has 140", "too-long"),
    ("a line stays under 300 characters, and this one has 301", "too-long"),
    ("say what you are waiting on, such as colony intent waiting \"#42 to land\"", "empty"),
    ("colony intent is off in hack mode", "turned-off"),
    ("a line never carries a secret, and this one holds a token", "secret"),
    ("COLONY_SESSION is not set: this is not a Colony session", "no-session"),
    ("@bob names no login colony.toml knows: add it to [people] logins (you are lead)", "unknown-name"),
    ("card #12 touches apps/web, outside sam-lead's folders (apps/api): post `question:` to sam-lead", "not-your-card"),
    ("card #12 touches apps/web, which ana-lead holds: post `question:` to sam-lead, which can borrow it",
     "not-your-card"),
    ("card #12 has no size, so nobody can judge its time: give it one", "unsized"),
    ("card #12 waits for #11, which has not landed: your lead starts it once it lands", "waiting"),
    ("a helper's line to its lead starts with `done:`, and this one starts 'progress:'", "wrong-kind"),
    # puffin-ai/puffin-colony#323: these were 15 and 6 of colony post's 22 `other` refusals
    ("gh issue comment: rate-limited, retry after 110 s", "rate-limited"),
    ("acme/demo is public, so anyone could read notes.md: add --public to share it", "attach"),
    ("<text> is not a file", "attach"),
    ("<text> is not text, so it can't be attached: share it with a link", "attach"),
    # puffin-ai/puffin-colony#546: colony image's refusals were its top `other` cause
    ("<text> is not an image file (.png, .jpg, .jpeg, .gif, .webp, .heic, .svg)", "attach"),
    ("<text> is not a file, from /home/sam/demo: give its path from there, or its full path", "attach"),
    # puffin-ai/puffin-colony#386: colony post's newest `other` refusals were check_name's
    ("no live or registered session is named <text>: did you mean puffin-builder-19 or puffin-builder-10? `colony "
     "who` lists the live ones; for a session opening right now, send again with --allow-unknown", "unknown-name"),
    ("<text> is the window title `colony open` gave builder-1's session, and no line reaches a title: send it to "
     "builder-1", "unknown-name"),
    # Puffin-Calendar/puffin-calendar#4147, puffin-ai/puffin-colony#277: colony batch's `other` refusals
    ("colony batch<text>refuses card #3872's fast check failed, as its done line says: \"done, builder-4/3872 pushed "
     "at 2135c6d7fd, fast check: failed for web ops backend, exit 1: FAST all failed in 96s. Win", "unchecked"),
    ("colony batch 4112-x refuses card #12's fast check did not run, as its done line says: \"done, b/12\". To clear "
     "it, its builder reruns `colony fast-check` on the card's branch and posts a new done line", "unchecked"),
    ("a batch into dev is paused: dev is frozen by hand (release #3968 waits for Serdar's merge), by "
     "serdar-colony-lead since 15:26 UTC, until 2026-12-08 15:26 UTC. A fix gets through once it is named: `col",
     "frozen"),
    # puffin-ai/puffin-colony#432: colony open's `other` refusals were its room and queue guards
    ("no account has room for one more helper before its window resets: 4 helpers on engineering, its lead's own "
     "account, would leave the lead less than 10% of its 5-hour window before it resets at 05:00 UTC", "no-room"),
    ("builder-5 did not open: this computer runs its most helpers, 3, and no live host has room: stop a finished "
     "helper with `colony stop <name>`, or queue it with `colony <text> --card 4465 --queue`", "no-room"),
    ("<text>did not open: task group windows of serdar-orchestrator's plan hasn't started yet: `colony plan` shows "
     "its place in the queue for room, and `colony plan start` starts it", "waiting"),
    ("no live host named Zerzar: `colony who` lists the live hosts", "unknown-name"),
    # puffin-ai/puffin-colony#272: GitHub's 504 page was filed as `usage`, by a word such as "needs" in its HTML
    ("made #4448, but the board didn't take it: gh project item-add failed: non-200 OK status code: 504 Gateway "
     "Timeout body: \"<!DOCTYPE html> ... this page needs", "github-down"),
    ("gh issue view failed: HTTP 502: Bad Gateway (https://api.github.com/graphql)", "github-down"),
    ("made #502, but the board didn't take it: the board has no field 'Size'", "other"),
    ("something else went wrong", "other"),
])
def test_each_refusal_gets_its_reason_kind(message, kind):
    assert improve.reason_kind(message) == kind


def test_each_stale_line_is_a_stuck_wait(repo, monkeypatch):
    config = config_with(repo)
    monkeypatch.setattr(improve, "hourly", lambda config, now=None: [])
    improve.lead_check(config, ["#7 stale: builder-1 shows no update since 10:00; check its session", "#8 starts"])
    assert [(b["cause"], b["card"]) for b in kinds("bug")] == [("stuck wait", 7)]


def test_a_stale_card_already_logged_as_a_slow_running_task_is_no_second_bug(running, monkeypatch):
    """#298: cards such as #3630 and #4012 waited on purpose, were logged as `slow task, running: waiting on purpose`,
    and then again as `stuck wait` once stale_hours passed."""
    monkeypatch.setattr(improve, "hourly", lambda config, now=None: [])
    monkeypatch.setattr(watch, "read_intent", lambda project, name: {"intent": "waiting", "why": "the review"})
    improve.running_check(running, T0 + 4 * 60, everyone("lead-a", "builder-1"))
    monkeypatch.setattr(improve, "running_check", lambda config, now=None, alive=None: [])
    improve.task_open(running, 9, card_text(), now=T0)
    stale = ["#7 stale: builder-1 shows no update since 10:00; check its session",
             "#9 stale: builder-1 shows no update since 10:00; check its session"]
    improve.lead_check(running, stale, now=T0 + 3 * 3600)
    assert [(b["cause"], b["card"]) for b in kinds("bug")] == [("slow task, running: waiting on purpose", 7),
                                                               ("stuck wait", 9)]
    improve.task_open(running, 7, card_text(), now=T0 + 4 * 3600)  # opened again: its old running bug is history
    improve.lead_check(running, stale[:1], now=T0 + 7 * 3600)
    assert [(b["cause"], b["card"]) for b in kinds("bug")][-1] == ("stuck wait", 7)


# A round: one issue per top cause, one line for the orchestrator


@pytest.fixture
def github(monkeypatch):
    """gh stubbed: `slow task: tests` has open issue #40, other causes have none, and a new issue is #41, #42…; and no
    lead is live, so a round makes no card (improve.colony_lead)."""
    from colony import presence

    monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
    calls, made = [], iter(range(41, 60))

    def gh(*args):
        calls.append(args)
        if args[:2] == ("issue", "list"):
            return json.dumps([{"number": 40, "title": "improve: slow task: tests"},
                               {"number": 39, "title": "improve: slow task: tests, older"}])
        if args[:2] == ("issue", "create"):
            return f"https://github.com/puffin-ai/puffin-colony/issues/{next(made)}\n"
        return ""
    monkeypatch.setattr(improve.wait, "gh", gh)
    return calls


def test_a_round_files_one_issue_per_top_cause_and_sends_the_orchestrator_one_line(repo, github, monkeypatch):
    config = config_with(repo, "top = 2")
    told = []
    monkeypatch.setattr(improve, "orchestrator", lambda config: "serdar-orchestrator")
    monkeypatch.setattr(folders, "tell", lambda config, to, sentence, sender: told.append((to, sentence)))
    for card in (1, 2, 3):
        improve.bug(config, "slow task: tests", "a S task took 4 min against its predicted 1 min", card, "tests")
    improve.bug(config, "refused: colony take", "`colony take` refused", 4, reason="not-your-card")
    improve.bug(config, "refused: colony take", "`colony take` refused", 5, reason="not-your-card")
    improve.bug(config, "check rerun", "a fast check ran again", 6)
    assert improve.run_round(config, "this hour") == []
    assert github == []  # proposed to the person, and nothing filed before their yes
    assert told == [("serdar-orchestrator", "6 Colony bugs this hour: top cause slow task: tests (3); then refused: "
                                            "colony take (2); D1 asks the person to file them in "
                                            "puffin-ai/puffin-colony: `colony answer D1 yes` files them, a yes that "
                                            "says card adds a Colony fix card")]
    assert improve.run_round(config, "this hour") == []  # every bug went into the last round, and no yes yet
    assert github == []
    from colony import decisions
    [item] = decisions.read_ledger(config)["items"]
    assert item["kind"] == "gate" and item["question"] == (
        "Self-improve: file 2 causes of Colony's own bugs as issues in puffin-ai/puffin-colony: slow task: tests (3), "
        "refused: colony take (2)?")
    assert improve.run_round(config, "this hour") == []
    assert decisions.answer(config, "D1", "yes")["yes"] is True
    assert improve.run_round(config, "this hour") == []  # the next round files it, and says so
    assert told[-1] == ("serdar-orchestrator", "D1, the person's yes: filed slow task: tests as #40, refused: colony "
                                               "take as #41 in puffin-ai/puffin-colony")
    commented = [c for c in github if c[:2] == ("issue", "comment")]
    created = [c for c in github if c[:2] == ("issue", "create")]
    assert [c[2] for c in commented] == ["40"]  # the open issue for the cause gets the bugs as a comment
    assert [c[c.index("--title") + 1] for c in created] == ["improve: refused: colony take"]
    assert all(c[c.index("--repo") + 1] == "puffin-ai/puffin-colony" for c in commented + created)
    body = created[0][created[0].index("--body") + 1]
    assert "2 bugs with the cause `refused: colony take` this hour" in body and "demo" not in body
    assert "Refused because: not-your-card (2)." in body
    assert improve.file_approved(config) == []  # filed once
    assert len([c for c in github if c[:2] == ("issue", "create")]) == 1


def test_a_round_files_nothing_on_a_no_and_adds_its_causes_to_the_one_pending_proposal(repo, github, monkeypatch):
    config = config_with(repo)
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    improve.bug(config, "stuck wait", "no update", 6)
    [line] = improve.run_round(config, "this hour")
    assert "D1 asks the person" in line
    improve.bug(config, "stuck wait", "no update", 7)
    improve.bug(config, "check rerun", "a fast check ran again", 8)
    [line] = improve.run_round(config, "this hour")
    assert "D1 asks the person" in line  # the same proposal, not a second one
    from colony import decisions
    [item] = decisions.read_ledger(config)["items"]
    assert item["question"].endswith(": stuck wait (2), check rerun (1)?")
    assert say_yes(config, "no, not now") == []
    assert github == [] and improve.run_round(config, "this hour") == []


def test_a_round_files_refusals_by_command_and_reason_with_a_count_and_never_the_text_tried(repo, github, capsys,
                                                                                         monkeypatch):
    """Card 3728: refusals filed as one bucket per command, as #266, #269 and #274 were, said nothing a helper could
    fix. Each command and reason now gets its own issue, and no issue or history line holds what the agent sent."""
    config = config_with(repo, "top = 3")
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    sentence = "done: the calendar keeps its draft in /Users/ana/draft.md"  # a too-long report is kept cut (#332)
    for words in (["report", sentence], ["report", sentence + " too"], ["report", sentence], ["report", ""]) * 3:
        assert run(capsys, *words)[0] == 2  # met again and again, so each counts once (improve.suspected)
    assert [(b["cause"], b["reason"]) for b in kinds("bug")] == \
        [("refused: colony report: local-path", "local-path"), ("refused: colony report: empty", "empty")]
    assert "calendar keeps" not in improve.history_path().read_text(encoding="utf-8")
    improve.run_round(config, "this hour")
    say_yes(config)
    created = {c[c.index("--title") + 1]: c[c.index("--body") + 1] for c in github if c[:2] == ("issue", "create")}
    assert sorted(created) == ["improve: refused: colony report: empty", "improve: refused: colony report: local-path"]
    assert "Refused because: local-path (1)." in created["improve: refused: colony report: local-path"]
    assert "Refused because: empty (1)." in created["improve: refused: colony report: empty"]
    assert not any("calendar keeps" in body for body in created.values())


# One open issue per cause (card 3930): #269, #332 and #346 were one cause, `colony report` refused, filed three times


@pytest.mark.parametrize("cause, key", [
    ("refused: colony report", "refused: colony report"),
    ("refused: colony report: too-long", "refused: colony report: too-long"),
    ("slow task, running: refused command: colony report: too-long", "refused: colony report: too-long"),
    ("slow task: refused command: colony intent: too-long", "refused: colony intent: too-long"),
    ("slow task, running:  edit past its prediction", "slow task, running: edit past its prediction"),
    ("", "unknown"),
])
def test_each_form_of_a_cause_has_one_key(cause, key):
    assert improve.cause_key(cause) == key


def open_issues_gh(monkeypatch, titles: dict[int, str]):
    """gh stubbed: Colony's repo has `titles` open, by number, a new issue is #400, and every call is kept."""
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("issue", "list"):
            return json.dumps([{"number": n, "title": t} for n, t in titles.items()])
        if args[:2] == ("issue", "create"):
            return "https://github.com/puffin-ai/puffin-colony/issues/400\n"
        return ""
    monkeypatch.setattr(improve.wait, "gh", gh)
    return calls


def test_a_cause_reuses_its_open_issue_whatever_form_it_comes_in_and_finds_it_by_listing(repo, monkeypatch):
    config = config_with(repo)
    calls = open_issues_gh(monkeypatch, {332: "improve: refused: colony report: too-long", 7: "improve: stuck wait"})
    stuck = "slow task, running: refused command: colony report: too-long"
    assert improve.file_issue(config, stuck, [{"cause": stuck}], "this hour") == 332
    assert improve.file_issue(config, "refused: colony report: too-long", [], "this hour") == 332
    assert improve.file_issue(config, "refused: colony report: empty", [], "this hour") == 400  # another reason
    listed = [c for c in calls if c[:2] == ("issue", "list")]
    assert listed and not any("--search" in c for c in listed)  # the search index lags a just-made issue
    assert [c[2] for c in calls if c[:2] == ("issue", "comment")] == ["332", "332"]
    created = [c for c in calls if c[:2] == ("issue", "create")]
    assert [c[c.index("--title") + 1] for c in created] == ["improve: refused: colony report: empty"]


def test_an_issue_from_before_refusals_had_a_reason_holds_every_reason_of_its_command(repo, monkeypatch):
    config = config_with(repo)
    open_issues_gh(monkeypatch, {269: "improve: refused: colony report", 332: "improve: refused: colony report: too-long"})
    assert improve.file_issue(config, "refused: colony report: too-long", [], "this hour") == 269  # the oldest
    assert improve.file_issue(config, "refused: colony report: empty", [], "this hour") == 269


def test_a_reasonless_issue_holds_its_command_even_when_an_issue_by_one_reason_is_older(repo, monkeypatch):
    config = config_with(repo)  # builder-4's review of #348: empty landed on too-long's #200, and dedupe closed #300
    calls = open_issues_gh(monkeypatch, {200: "improve: refused: colony x: too-long", 300: "improve: refused: colony x"})
    assert improve.file_issue(config, "refused: colony x: empty", [], "this hour") == 300
    assert improve.file_issue(config, "refused: colony x: too-long", [], "this hour") == 300
    assert improve.dedupe(config, dry_run=True) == ["Would close #200 (refused: colony x: too-long) as a duplicate of #300."]
    assert not [c for c in calls if c[:2] in (("issue", "create"), ("issue", "close"))]


def test_a_reason_outside_the_known_kinds_counts_as_other_and_never_as_a_command(repo, monkeypatch):
    assert improve.refusal_parts("refused: colony post: weird") == ("colony post", "other")
    assert improve.refusal_parts("refused: colony post") == ("colony post", "")
    config = config_with(repo)
    calls = open_issues_gh(monkeypatch, {300: "improve: refused: colony post: weird"})
    assert improve.file_issue(config, "refused: colony post: other", [], "this hour") == 300
    assert improve.file_issue(config, "refused: colony post: too-long", [], "this hour") == 400  # no command holds all
    created = [c for c in calls if c[:2] == ("issue", "create")]
    assert [c[c.index("--title") + 1] for c in created] == ["improve: refused: colony post: too-long"]


def test_a_round_lists_the_open_issues_once_whatever_its_number_of_causes(repo, monkeypatch):
    config = config_with(repo, "top = 3")
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    calls = open_issues_gh(monkeypatch, {7: "improve: stuck wait"})
    for cause in ["stuck wait", "stuck wait", "refused: colony post: too-long", "slow task: edit"]:
        improve.bug(config, cause, "seen", 4)
    improve.run_round(config, "this hour")
    say_yes(config)
    ours = [c for c in calls if "--repo" in c and c[c.index("--repo") + 1] == "puffin-ai/puffin-colony"]
    assert len([c for c in ours if c[:2] == ("issue", "list")]) == 1
    assert [c[2] for c in ours if c[:2] == ("issue", "comment")] == ["7"]
    assert len([c for c in ours if c[:2] == ("issue", "create")]) == 2


def test_a_round_groups_a_slow_task_stuck_on_a_refusal_with_that_refusal(repo, monkeypatch):
    config = config_with(repo, "top = 1")
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    calls = open_issues_gh(monkeypatch, {})
    improve.bug(config, "refused: colony report: too-long", "refused", 4, reason="too-long")
    improve.bug(config, "slow task, running: refused command: colony report: too-long", "stuck", 5)
    improve.bug(config, "stuck wait", "no update", 6)
    [line] = improve.run_round(config, "this hour")
    assert line.startswith("3 Colony bugs this hour: top cause refused: colony report: too-long (2); D1 asks")
    say_yes(config)
    created = [c for c in calls if c[:2] == ("issue", "create") and c[c.index("--repo") + 1] == "puffin-ai/puffin-colony"]
    assert [c[c.index("--title") + 1] for c in created] == ["improve: refused: colony report: too-long"]
    [shown] = improve.rounds_of(improve.read(), 1, time.time())  # the page shows the round as the round grouped it
    assert shown.causes == [("refused: colony report: too-long", 2)]


def test_dedupe_closes_each_duplicate_as_a_duplicate_of_the_oldest_open_issue_of_its_cause(repo, monkeypatch):
    config = config_with(repo)
    calls = open_issues_gh(monkeypatch, {
        346: "improve: slow task, running: refused command: colony report: too-long",
        332: "improve: refused: colony report: too-long", 269: "improve: refused: colony report",
        344: "improve: refused: colony intent: too-long", 274: "improve: refused: colony intent",
        313: "improve: refused: colony post: too-long", 323: "improve: refused: colony post: other",
        341: "improve: slow task, running: refused command: colony open: other",
        318: "improve: refused: colony open: other", 278: "improve: slow task: edit", 99: "Colony fix: stuck wait"})
    assert improve.dedupe(config, dry_run=True) == [
        "Would close #332 (refused: colony report: too-long) as a duplicate of #269.",
        "Would close #341 (refused: colony open: other) as a duplicate of #318.",
        "Would close #344 (refused: colony intent: too-long) as a duplicate of #274.",
        "Would close #346 (refused: colony report: too-long) as a duplicate of #269."]
    assert not [c for c in calls if c[:2] == ("issue", "close")]
    assert len(improve.dedupe(config)) == 4
    closed = [c for c in calls if c[:2] == ("issue", "close")]
    assert [c[2] for c in closed] == ["332", "341", "344", "346"]
    assert all(c[c.index("--repo") + 1] == "puffin-ai/puffin-colony" and
               c[c.index("--reason") + 1] == "not planned" for c in closed)
    assert closed[0][closed[0].index("--comment") + 1].startswith("Duplicate of #269: ")
    assert not [c for c in calls if c[:2] in (("issue", "comment"), ("issue", "create"))]  # no comment copied


def test_with_no_orchestrator_alive_the_round_line_comes_back(repo, github, monkeypatch):
    config = config_with(repo)
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    improve.bug(config, "check rerun", "a fast check ran again", 6)
    assert improve.run_round(config, "in batch b1") == [
        "1 Colony bug in batch b1: top cause check rerun (1); D1 asks the person to file them in "
        "puffin-ai/puffin-colony: `colony answer D1 yes` files them, a yes that says card adds a Colony fix card"]
    from colony import decisions
    decisions.answer(config, "D1", "yes, with a card")
    assert improve.run_round(config, "in batch b1") == [
        "D1, the person's yes: filed check rerun as #41 in puffin-ai/puffin-colony; no card: no lead to make it for"]


def test_the_hourly_round_waits_an_hour_from_the_first_bug(repo, github, monkeypatch):
    config = config_with(repo)
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    assert improve.hourly(config, T0) == []
    improve.bug(config, "stuck wait", "", 7, now=T0)
    assert improve.hourly(config, T0 + 59 * 60) == []
    assert improve.hourly(config, T0 + 61 * 60)[0].startswith("1 Colony bug this hour: top cause stuck wait (1)")
    improve.bug(config, "stuck wait", "", 8, now=T0 + 62 * 60)
    assert improve.hourly(config, T0 + 100 * 60) == []  # an hour from the last round
    assert improve.run_round(config, "now", dry_run=True) == [
        "This would propose filing 1 cause in puffin-ai/puffin-colony to the person, for stuck wait (1). Nothing ran."]


def test_the_lead_s_wait_files_a_yes_with_no_new_bug_and_reads_nothing_on_github_without_one(repo, github, monkeypatch):
    config = config_with(repo)
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    improve.bug(config, "stuck wait", "", 7, now=T0)
    assert improve.hourly(config, T0 + 61 * 60)[0].startswith("1 Colony bug this hour")
    assert improve.hourly(config, T0 + 62 * 60) == [] and github == []
    from colony import decisions
    decisions.answer(config, "D1", "yes")
    assert improve.hourly(config, T0 + 63 * 60) == [
        "D1, the person's yes: filed stuck wait as #41 in puffin-ai/puffin-colony"]


def test_the_history_stays_out_of_commits(repo, own_improve_history):
    path = own_improve_history()  # the real history_path, in this test's repo
    assert path == repo / ".colony" / "improve" / "history.jsonl"
    assert "/.colony/improve/" in (repo / ".git" / "info" / "exclude").read_text()


# Each round's top cause becomes a card, and each cause's trend across rounds and releases (card 3763)


def project_gh(monkeypatch, issues=()):
    """gh stubbed for a round with a card: Colony's repo has no open issue, so each cause's is new, #41, #42…; the
    project's repo, ana/demo, has `issues` open, and a new card there is #80, #81…"""
    calls, made, cards = [], iter(range(41, 60)), iter(range(80, 99))

    def gh(*args):
        calls.append(args)
        repo = args[args.index("--repo") + 1] if "--repo" in args else ""
        if args[:2] == ("issue", "list"):
            return json.dumps(list(issues) if repo == "ana/demo" else [])
        if args[:2] == ("issue", "create"):
            return f"https://github.com/{repo}/issues/{next(cards) if repo == 'ana/demo' else next(made)}\n"
        return ""
    monkeypatch.setattr(improve.wait, "gh", gh)
    return calls


def card_round(repo, monkeypatch, issues=(), limit: int = 10):
    """A round of 3 `stuck wait` bugs and 1 `check rerun`, with no card board, ana-colony-lead holding Colony's folder
    and ana-web-lead apps/, and no orchestrator: its line comes back."""
    (repo / ".colony" / "colony.toml").write_text(CONFIG + f"[features]\nboard = false\n[limits]\n"
                                                           f"open_cards_per_lead = {limit}\n")
    config = config_with(repo)
    from colony import presence

    leads = [presence.Status("ana-web-lead", "lead", folders=["apps/"]),
             presence.Status("ana-colony-lead", "lead", folders=[".colony/bin/"])]
    monkeypatch.setattr(presence, "everyone", lambda config: (leads, [], ""))
    monkeypatch.setattr(improve, "orchestrator", lambda config: "")
    calls = project_gh(monkeypatch, issues)
    for card in (1, 2, 3):
        improve.bug(config, "stuck wait", "a card in progress showed no update", card)
    improve.bug(config, "check rerun", "a fast check ran again", 4)
    improve.run_round(config, "this hour")
    assert calls == []  # nothing on GitHub before the person's yes
    return say_yes(config, "yes, and the card"), calls


def made_in(calls, repo: str) -> list[tuple]:
    return [c for c in calls if c[:2] == ("issue", "create") and c[c.index("--repo") + 1] == repo]


def test_a_round_makes_a_card_for_its_top_cause_for_the_colony_lead_by_card_news_path(repo, monkeypatch):
    another = {"number": 70, "title": "Colony fix: check rerun", "body": "Folders: .colony/bin/"}  # another cause's
    [line], calls = card_round(repo, monkeypatch, [another])
    [card] = made_in(calls, "ana/demo")
    assert card[card.index("--title") + 1] == "Colony fix: stuck wait"
    body = card[card.index("--body") + 1]
    assert body.startswith("Summary: Fix Colony's top cause this round: stuck wait\n\nFolders: .colony/bin/\n")
    assert "found `stuck wait` 3 times, its top cause" in body
    assert "Issue: https://github.com/puffin-ai/puffin-colony/issues/41" in body
    assert "\npredicted: S, " in body  # card new's prediction from its size
    assert line == ("D1, the person's yes: filed stuck wait as #41, check rerun as #42 in puffin-ai/puffin-colony; "
                    "card #80 for ana-colony-lead")
    [record] = kinds("round")
    from colony import __version__
    assert record["version"] == __version__
    assert record["causes"] == {"stuck wait": {"count": 3, "minutes": None, "tokens": None},
                                "check rerun": {"count": 1, "minutes": None, "tokens": None}}


def test_a_round_adds_to_the_open_card_for_its_cause_and_never_makes_a_second(repo, monkeypatch):
    open_card = {"number": 72, "title": "Colony fix: stuck wait", "body": "Folders: .colony/bin/"}
    [line], calls = card_round(repo, monkeypatch, [open_card])
    assert made_in(calls, "ana/demo") == []
    [added] = [c for c in calls if c[:2] == ("issue", "comment") and c[c.index("--repo") + 1] == "ana/demo"]
    assert added[2] == "72" and "found `stuck wait` 3 times" in added[added.index("--body") + 1]
    assert line.endswith("; added to card #72")


def test_a_round_makes_no_card_past_the_leads_open_card_limit_and_says_so(repo, monkeypatch):
    full = [{"number": n, "title": f"builder-1: card {n}", "body": "Folders: src/"} for n in (60, 61)]
    [line], calls = card_round(repo, monkeypatch, full, limit=2)
    assert made_in(calls, "ana/demo") == []
    assert "; no card: ana-colony-lead has 2 open cards, and [limits] open_cards_per_lead" in line
    assert made_in(calls, "puffin-ai/puffin-colony")  # the issues are still filed


def test_another_causes_open_card_counts_against_the_limit_but_is_no_duplicate(repo, monkeypatch):
    """Regression (builder-6's review of #329): the round left every other cause's `Colony fix:` card out of the
    issues it handed card new, so they weren't taken for duplicates. With no board, the open-card limit counts those
    same issues, so the lead's other `Colony fix:` cards didn't count, and a round made a card past the limit."""
    full = [{"number": 60, "title": "builder-1: card 60", "body": "Folders: src/"},
            {"number": 70, "title": "Colony fix: stuck wait: on the board", "body": "Folders: .colony/bin/"}]
    [line], calls = card_round(repo, monkeypatch, full, limit=2)
    assert made_in(calls, "ana/demo") == []
    assert "no card: ana-colony-lead has 2 open cards" in line
    # under the limit, the same near title of another cause is no duplicate, so the card is made
    [line], calls = card_round(repo, monkeypatch, full, limit=3)
    [card] = made_in(calls, "ana/demo")
    assert card[card.index("--title") + 1] == "Colony fix: stuck wait" and "card #80 for ana-colony-lead" in line


def rounds(*found: tuple[str, dict]) -> None:
    """Round records with their version and each cause's count, minutes and tokens a task."""
    for n, (version, causes) in enumerate(found):
        improve.append({"kind": "round", "label": "this hour", "bugs": 1, "version": version, "at": T0 + n * 3600,
                        "causes": {cause: {"count": c, "minutes": m, "tokens": t} for cause, (c, m, t) in
                                   causes.items()}})


def test_colony_improve_shows_each_causes_trend_against_the_round_before_and_the_release_before(repo, capsys):
    config_with(repo)
    rounds(("0.9.0", {"stuck wait": (4, 30.0, 2_000_000), "lock waits": (1, None, None)}),
           ("0.9.0", {"stuck wait": (2, 10.0, 1_000_000)}),
           ("0.10.0", {"stuck wait": (5, 40.0, 3_000_000), "lock waits": (2, None, None)}),
           ("0.10.0", {"stuck wait": (1, 5.0, 500_000), "check rerun": (2, None, None)}))
    out = run(capsys, "improve")[1]
    assert "the last round against the round before and against Colony 0.9.0, the release before 0.10.0" in out
    assert "| Cause | Last round | Round before | Colony 0.9.0, a round |" in out
    # 0.9.0's mean a round: stuck wait 3 bugs at 20 min and 1.5M tokens a task, lock waits 0.5 bugs.
    assert ("| stuck wait | 1 bug, 5 min and 500K tokens a task | better: 5 bugs, 40 min and 3.0M tokens a task | "
            "better: 3 bugs, 20 min and 1.5M tokens a task |") in out
    assert "| check rerun | 2 bugs | new | new |" in out
    assert "| lock waits | none | better: 2 bugs | better: 0.5 bugs |" in out
    assert improve.verdict({"count": 1, "minutes": 50.0}, {"count": 3, "minutes": 20.0}) == "mixed"
    assert improve.verdict({"count": 3}, {"count": 3}) == "same"
    assert improve.verdict({"count": 4}, {"count": 3}) == "worse"


def git_repo(tmp_path: Path) -> Path:
    """A git repo holding app.py on main."""
    root = tmp_path / "fixes"
    root.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    commit(root, "app.py", "def run():\n    return 1\n", "start")
    return root


def commit(root: Path, path: str, text: str, message: str) -> str:
    (root / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", path], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True,
                          text=True).stdout.strip()


def publish(root: Path) -> None:
    """Point origin/main at the repo's head."""
    subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=root, check=True)


def bug_of(at: float) -> dict:
    return {"kind": "bug", "cause": "check failed", "check": "pytest", "message": "run() fails", "at": at}


def test_4307_a_new_bug_that_matches_no_fix_is_no_repeat(repo):
    config = config_with(repo)
    improve.fixed(config, "check failed", 41, "abc", check="pytest", message="another failure", now=T0)
    assert improve.repeat_of(improve.read(), bug_of(T0 + 60)) is None


def test_4307_a_repeat_whose_fix_never_landed_says_so(repo, tmp_path):
    config = config_with(repo)
    root = git_repo(tmp_path)
    publish(root)
    fix = commit(root, "app.py", "def run():\n    return 2  # the fix\n", "fix run")
    improve.fixed(config, "check failed", 41, fix, check="pytest", message="run()  fails", now=T0)
    found = improve.repeat_of(improve.read(), bug_of(T0 + 60))
    assert found["card"] == 41
    assert improve.why_back(root, "main", found, "app.py") == [
        f"Repeat: this bug came back after card #41's fix {fix[:10]}.",
        f"Did the fix land: no, origin/main doesn't hold {fix[:10]}, so the bug was never fixed there."]


def test_4307_a_logged_bug_that_an_earlier_card_fixed_carries_its_repeat_block_to_the_round_card(repo, tmp_path,
                                                                                                monkeypatch):
    config = {**config_with(repo)}
    config["project"] = {**config.get("project", {}), "base": "main"}
    root = git_repo(tmp_path)
    publish(root)
    fix = commit(root, "app.py", "def run():\n    return 2  # the fix\n", "fix run")
    monkeypatch.setattr(folders, "main_checkout", lambda: str(root))
    improve.fixed(config, "check failed", 41, fix, check="pytest", message="run() fails", now=T0)
    logged = improve.bug(config, "check failed", check="pytest", message="run() fails", file="app.py", now=T0 + 60)
    assert logged["repeat_of"] == 41 and logged["fix"] == fix
    assert logged["repeat"][1].startswith("Did the fix land: no")
    body = improve.card_body(config, "check failed", {"count": 1}, 7, "this hour", [logged["repeat"]])
    assert f"Repeat: this bug came back after card #41's fix {fix[:10]}." in body
    assert "Repeats: 1 came back after an earlier fix" in improve.issue_body("check failed", [logged], "this hour")


def test_4307_a_repeat_whose_fix_landed_and_a_later_commit_undid_it_names_that_commit(tmp_path):
    root = git_repo(tmp_path)
    fix = commit(root, "app.py", "def run():\n    return 2  # the fix\n", "fix run")
    later = commit(root, "app.py", "def run():\n    return 1\n", "tidy run")
    publish(root)
    block = improve.why_back(root, "main", {"card": 41, "commit": fix}, "app.py")
    assert block[1] == "Did the fix land: yes, on origin/main."
    assert block[2] == (f"Why it came back: broken by a later change: {later[:7]} tidy run took "
                        "`return 2  # the fix` out of app.py.")


def test_4307_a_repeat_whose_fix_holds_is_a_wrong_root_cause_in_its_file_and_too_small_elsewhere(tmp_path):
    root = git_repo(tmp_path)
    fix = commit(root, "app.py", "def run():\n    return 2  # the fix\n", "fix run")
    publish(root)
    same = improve.why_back(root, "main", {"card": 41, "commit": fix}, "app.py")
    other = improve.why_back(root, "main", {"card": 41, "commit": fix}, "job.py")
    assert same[2] == ("Why it came back: wrong root cause: every line of the fix is still on origin/main, and the "
                       "same failure came back in app.py, which the fix changed.")
    assert other[2] == ("Why it came back: too small: every line of the fix is still on origin/main, but it changed "
                        "only app.py, and the failure came back in job.py.")
