"""`colony measure`: the report parsers in the formats of each Colony era, the roll-up per period beside the period
before, the git dates and merges, unknown numbers kept unknown, and, when COLONY_MEASURE_CHECKOUT names a checkout
with the Puffin product's 274 batch folders, the totals the 2026-12 evaluation measured by hand."""
import argparse
import os
import subprocess
import time
from pathlib import Path

import pytest

from colony import cli, measure

REPORTS = ".colony/reports"

# One folder per era, in the shapes Colony wrote them. Early November (0.3 to 0.6): install lines, no queue line, a
# review's plain `bugs: N`, no pr.md. Early December (0.7): queue and saved lines, a fixer run again, `1. bugs: N`,
# card stats in plain minutes. From 0.11: `-back`, `guide-r1-retry`, `install web`, fix-check, `- docs: N`, card stats
# as text, tokens in M and 0 for none. Colony 0.20: the fact block, walk skip rules, an unknown step and the stamp.
ERAS = {
    "2026-11-03-early": {
        "minutes.md": "23:35 assemble 0.1\n23:35 install 0.1\n23:35 review-r1 4.5 $2.60\n23:35 walk-r1 35.9 $8.39\n"
                      "23:35 checks-r1 43.5\n00:19 fix-r1-1494 0.1 $11.17\n01:36 review-r2 2.9 $1.60\n"
                      "01:36 checks-r2 19.8\n",
        "result.md": "result: stopped: merging demo/fix-1494-r2 conflicts outside the generated paths: a.ts\n\n"
                     "- Round 1: open 1, walk fail, checks fail\n- Round 2: open 1, walk fail, checks fail\n",
        "review-1.md": "open: 2\n\nbugs: 2\nsecurity and privacy: 0\ntests: 1\nperformance: 0\naccessibility: 0\n",
        "walk-1.md": "walk: fail\n", "checks-1.md": "checks: fail\n", "checks-2.md": "checks: fail\n"},
    "b-seven": {
        "minutes.md": "10:00 assemble 0.0\n10:00 checks-queue-r1 2.0\n10:02 checks-r1 3.0\n10:02 saved walk-r1 6.0\n"
                      "10:02 review-r1 2.5 $1.50\n10:05 fix-r1-201 4.0 $0.80\n10:05 fix-r1-201-retry 1.0 $0.20\n"
                      "10:10 checks-r2 1.0\n10:10 review-r2 1.5 $0.90\n",
        "result.md": "result: done\n\n- Round 1: open 1, walk skipped, checks pass\n"
                     "- Round 2: open 0, walk skipped, checks pass\n",
        "review-1.md": "open: 1\n\n1. bugs: 1\n2. security and privacy: 0\n3. tests: 0\n4. docs: 2\n",
        "checks-1.md": "checks: pass\n", "checks-2.md": "checks: pass\n",
        "pr.md": "## Cards\n- Closes #201, from `origin/builder-1/201`\n- Closes #202, from `origin/builder-2/202`\n\n"
                 "| Card | Builder | Size | Ends by | Predicted min | Wall min | Active min | Predicted tokens | Tokens "
                 "| Lines |\n| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                 "| #201 | builder-1 | S | done line | 3 | 12.5 | 4.0 | - | 12.8M | +40 -2 |\n"
                 "| #202 | builder-2 | S | done line | 3 | 30 | - | - | - | +8 -1 |\n"
                 "| **total** |  |  |  | 6 | 42.5 | 4.0 | 0 | 12.8M |  |\n"},
    "c-eleven": {
        "minutes.md": "09:00 install web 0.4\n09:01 checks-r1 2.0\n09:01 review-r1 5.0 $2.00\n"
                      "09:06 guide-r1 2.0 $0.50\n09:08 guide-r1-retry 1.0 $0.25\n09:09 fix-r1-301 6.0 $1.00\n"
                      "09:15 fix-check-r1-301 2.0\n09:20 fix-r2-301-back 3.0 $0.50\n09:23 review-r2 1.0 $0.75\n",
        "result.md": "result: done\n\n- Round 1: open 2, walk skipped, checks pass\n"
                     "- Round 2: open 0, walk pass, checks pass\n",
        "review-1.md": "open: 2\n\n- bugs: 0\n- tests: 1\n- docs: 3\n", "walk-2.md": "walk: pass\n",
        "checks-1.md": "checks: pass\n",
        "pr.md": "## Cards\n- Closes #301, from `origin/builder-3/301`\n- Closes #302, from `origin/builder-3/301`\n\n"
                 "| Card | Builder | Size | Ends by | Predicted time | Wall time | Active time | Predicted tokens | "
                 "Tokens | Lines |\n| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
                 "| #301 | builder-3 | S | done line | 25 min | 25.7 min | 39 s | - | 0 | +100 -20 |\n"
                 "| #302 | builder-3 | M | done line | 60 min | 1.5 h | 2 min | - | 52K | +100 -20 |\n"},
    "d-twenty": {
        "minutes.md": "colony: 0.20.1 gate 1a2b3c4d\n14:00 checks-r1 1.0\n14:01 review-r1 3.0 $1.00\n"
                      "14:04 launch-r1 2.0\nnot a minutes line\n",
        "result.md": "result: done\n\n- batch: finished after round 1, with a pull request into main\n"
                     "- production: not verified by this batch\n\n- Round 1: open 0, walk skipped, checks pass; walk "
                     "skipped by rule walk-paths: this change touches none of [gate] walk_paths (web/)\n\n"
                     "colony: 0.20.1 gate 1a2b3c4d\n",
        "pr.md": "## Cards\n- Closes #401, from `origin/builder-1/401`\n"},
    "e-stopped": {
        "minutes.md": "16:00 checks-r1 1.0\n16:01 review-r1 2.0 $4.00\n16:03 fix-r1-501 1.0 $1.00\n",
        "result.md": "result: stopped: the fixer for #501 in round 1 committed nothing\n\n"
                     "- Round 1: open 3, walk skipped, checks pass\n"},
}
# When each folder reached the history: (first batch commit, reports commit, merge into main, or None: committed
# straight on main and never merged). Weeks: 2026-W45, 2026-W49 twice, 2026-W50 twice.
DATES = {"2026-11-03-early": (None, "2026-11-03T09:00:00+00:00", None),
         "b-seven": ("2026-12-01T08:00:00+00:00", "2026-12-01T10:30:00+00:00", "2026-12-01T11:00:00+00:00"),
         "c-eleven": ("2026-12-02T06:00:00+00:00", "2026-12-02T09:30:00+00:00", "2026-12-02T13:30:00+00:00"),
         "d-twenty": ("2026-12-08T12:00:00+00:00", "2026-12-08T14:30:00+00:00", "2026-12-08T15:00:00+00:00"),
         "e-stopped": (None, "2026-12-09T16:30:00+00:00", None)}


def git(repo: Path, *args: str, at: str = "2026-11-01T00:00:00+00:00") -> str:
    """Run git in the fixture repo as a fixed author, with author and commit dates `at`."""
    env = {**os.environ, "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at}
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], env=env,
                          check=True, capture_output=True, text=True).stdout


def write_folder(repo: Path, name: str) -> None:
    """Write one era's report folder into the repo's report folder."""
    folder = repo / REPORTS / name
    folder.mkdir(parents=True)
    for file, text in ERAS[name].items():
        (folder / file).write_text(text, newline="\n")


@pytest.fixture
def checkout(tmp_path) -> Path:
    """A git checkout whose history holds each era's folder: merged batches by a `demo/batch-<name>` branch and its
    merge commit, the others committed on main."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("demo\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    for number, (name, (first, reports, merged)) in enumerate(DATES.items(), 1):
        if merged:
            git(repo, "checkout", "-q", "-b", f"demo/batch-{name}")
            (repo / f"{name}.txt").write_text("work\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "work", at=first)
        write_folder(repo, name)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", f"docs(colony): batch {name} reports", at=reports)
        if merged:
            git(repo, "checkout", "-q", "main")
            git(repo, "merge", "-q", "--no-ff", "-m", f"Merge pull request #{number} from org/demo/batch-{name}",
                f"demo/batch-{name}", at=merged)
    return repo


def args(**given) -> argparse.Namespace:
    """The command line's options, none given but these."""
    return argparse.Namespace(**{"card": None, "batch": None, "day": None, "week": None, "since": None,
                                 "until": None, "json": False, **given})


def test_the_minutes_parser_reads_every_line_kind_and_reports_what_it_cannot():
    found = measure.parse_minutes(ERAS["c-eleven"]["minutes.md"] + ERAS["d-twenty"]["minutes.md"]
                                  + ERAS["b-seven"]["minutes.md"])
    # `-back`, `-retry`, `install web` and `guide-r1-retry`, which the tracer's parser dropped, all count
    assert found["minutes"]["rework"] == 3 + 6 + 4 + 1
    assert found["minutes"]["guide"] == 3 and found["minutes"]["rework_checks"] == 2
    assert found["minutes"]["upkeep"] == pytest.approx(0.4) and found["minutes"]["checks_queue"] == 2
    assert found["minutes"]["walk"] == 0  # a saved run took no time
    assert found["minutes"]["other:launch"] == 2  # an unknown step is reported, not dropped
    assert found["unparsed"] == ["not a minutes line"]  # and so is a line no rule reads; the stamp is not one
    assert found["dollars"] == pytest.approx({"review": 6.15, "guide": 0.75, "rework": 2.5})  # the tracer dropped $
    assert found["fixed"] == {201, 301} and found["card_minutes"] == {301: 11.0, 201: 5.0}


def test_the_card_stats_read_numbers_and_text_and_a_zero_token_count_is_unknown():
    stats = measure.parse_pr(ERAS["c-eleven"]["pr.md"])["stats"] + measure.parse_pr(ERAS["b-seven"]["pr.md"])["stats"]
    assert [s["wall"] for s in stats] == [25.7, 90.0, 12.5, 30.0]
    assert stats[0]["active"] == pytest.approx(0.65) and stats[0]["tokens"] is None and stats[1]["tokens"] == 52_000
    assert stats[2]["tokens"] == 12_800_000 and stats[3]["tokens"] is None and stats[0]["lines"] == 120


def test_the_review_parser_reads_its_three_category_formats():
    kinds = [measure.parse_review(ERAS[name]["review-1.md"])["kinds"] for name in ("2026-11-03-early", "b-seven",
                                                                                  "c-eleven")]
    assert [k.get("bugs") for k in kinds] == [2, 1, 0] and [k.get("docs") for k in kinds] == [None, 2, 3]


def test_the_rollup_reproduces_the_hand_counts_of_the_fixture(checkout):
    rows = measure.read_batches(checkout)
    assert [r["date_from"] for r in rows] == ["git: the folder's first commit"] * 5
    total = measure.rollup(rows)
    assert sum(total["step_minutes"]["value"].values()) == pytest.approx(106.9 + 15.0 + 22.4 + 6.0 + 4.0)
    assert total["dollars"]["value"] == pytest.approx(23.76 + 3.40 + 5.00 + 1.00 + 5.00)
    assert total["dollars_per_batch"]["value"]["median"] == 5.0 and total["dollars_per_batch"]["n"] == 5
    assert total["fixed_after_done"]["value"] == 2 and total["right_first_time"]["value"] == 0.6  # 201, 301 of 5
    assert total["rounds_total"]["value"] == 8 and total["rounds"]["value"] == 1.6
    assert total["ended"]["value"] == {"stopped": 2, "done": 3}
    assert total["stopped_why"]["value"] == {"merge conflict": 1, "fixer committed nothing": 1}
    assert total["walks_skipped"]["value"] == {"unrecorded": 4, "walk-paths": 1}
    assert total["walks_failed"]["value"] == 0.5 and total["checks_failed"]["value"] == 0.4
    assert total["findings"]["value"] == {"bugs": 3, "tests": 2, "docs": 5, "security and privacy": 0,
                                          "performance": 0, "accessibility": 0}
    assert total["versions"]["value"] == {"unrecorded": 4, "0.20.1 gate 1a2b3c4d": 1}
    # lead time from the first batch commit, the person's wait from the last one, both to the merge, from git
    assert sorted(r.get("lead_hours") for r in rows if r["merged"]) == [3.0, 3.0, 7.5]
    assert sorted(r.get("wait_hours") for r in rows if r["merged"]) == [0.5, 0.5, 4.0]
    # every batch's spend, the stopped ones' too, over the three merged
    assert total["cost_per_merged"]["value"] == pytest.approx(38.16 / 3, abs=0.01)
    assert total["reopened"]["value"] is None and "unknown" in total["reopened"]
    assert total["lead_tokens"]["value"] is None and total["unparsed"]["value"] == 1


def test_a_week_is_shown_beside_the_week_before_and_numbers_no_record_holds_stay_unknown(checkout):
    out = measure.report(checkout, args(week="2026-W50"))
    assert out.startswith("Colony measure: week 2026-W50 (2026-12-07 to 2026-12-13), beside week 2026-W49")
    line = next(x for x in out.splitlines() if x.strip().startswith("Right first time"))
    assert line.split()[4:10] == ["100%", "of", "1", "50%", "of", "4"]  # #401 now; 2 of 4 the week before
    line = next(x for x in out.splitlines() if x.strip().startswith("Escaped: cards reopened"))
    assert line.split()[3:5] == ["unknown", "unknown"] and "GitHub timeline" in line
    assert "    other:launch" in out
    early = measure.report(checkout, args(week="2026-W45"))
    line = next(x for x in early.splitlines() if x.strip().startswith("Cost per merged batch"))
    assert line.split()[6:8] == ["unknown", "unknown"]  # nothing merged that week: unknown, never $0


def test_a_day_a_range_a_batch_and_a_card_each_pick_their_batches(checkout):
    import json

    day = json.loads(measure.report(checkout, args(day="2026-12-09", json=True)))
    assert (day["current"]["batches"]["value"], day["before"]["batches"]["value"]) == (1, 1)
    assert day["current"]["dollars"]["from"] == "minutes.md $ per run"
    span = json.loads(measure.report(checkout, args(since="2026-12-01", until="2026-12-09", json=True)))
    assert (span["current"]["batches"]["value"], span["before"]["batches"]["value"]) == (4, 0)
    one = json.loads(measure.report(checkout, args(batch="c-eleven", json=True)))
    assert one["previous"] == "batch b-seven" and one["current"]["step_minutes"]["value"]["guide"] == 3
    card = json.loads(measure.report(checkout, args(card=301, json=True)))
    assert card["card"]["fix_minutes"]["value"] == 11 and card["card"]["fixed_after_done"]["value"] is True
    assert card["card"]["builder"]["value"]["wall"] == 25.7
    with pytest.raises(cli.ColonyError, match="names card #999"):
        measure.report(checkout, args(card=999))


def test_a_folder_git_has_not_seen_is_dated_by_its_name(checkout):
    measure_folder = checkout / REPORTS / "2026-12-10-local"
    measure_folder.mkdir()
    (measure_folder / "minutes.md").write_text("10:00 checks-r1 1.0\n", newline="\n")
    row = next(r for r in measure.read_batches(checkout) if r["name"] == "2026-12-10-local")
    assert str(row["date"]) == "2026-12-10" and row["date_from"] == "the folder's name" and not row["merged"]


def test_the_command_is_on_the_command_line_and_prints_the_screen(checkout, monkeypatch, capsys):
    monkeypatch.setattr(cli, "repo_root", lambda: checkout)
    parsed = cli.build_parser().parse_args(["measure", "--week", "2026-W49"])
    assert parsed.run(None, parsed) == 0
    assert "beside week 2026-W48" in capsys.readouterr().out


REAL = os.environ.get("COLONY_MEASURE_CHECKOUT")


@pytest.mark.skipif(not REAL, reason="COLONY_MEASURE_CHECKOUT names no checkout with the product's batch reports")
def test_the_totals_over_the_products_274_batch_folders_equal_the_evaluations():
    started = time.monotonic()
    rows = measure.read_batches(Path(REAL))
    total = measure.rollup(rows)
    assert len(rows) == 274 and time.monotonic() - started < 2
    assert sum(total["step_minutes"]["value"].values()) == pytest.approx(12_374, abs=0.5)
    assert total["unparsed"]["value"] == 0 and total["unparsed"]["n"] == 3_612
    assert round(total["dollars"]["value"]) == 2_258 and total["dollars"]["n"] == 234
    assert total["dollars_per_batch"]["value"]["median"] == 5.31
    assert (total["fixed_after_done"]["value"], total["fixed_after_done"]["n"]) == (202, 474)
    assert round(total["rounds_total"]["value"] / total["rounds_total"]["n"], 2) == 2.29
    assert total["ended"]["value"] == {"done": 235, "stopped": 36, "no result.md": 3}
    week = measure.rollup([r for r in rows if measure.week_name(r["date"]) == "2026-W50"])
    assert (week["batches"]["value"], week["rounds"]["value"], week["fixed_after_done"]["value"]) == (56, 2.6, 53)
    assert round(week["dollars"]["value"]) == 569 and week["dollars_per_batch"]["value"]["median"] == 7.4
