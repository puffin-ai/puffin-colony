"""Tests for colony batch and colony status, using temporary git repositories and stub `claude` and `gh` commands."""

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from argparse import Namespace
from concurrent import futures
from datetime import datetime
from pathlib import Path

import pytest

from colony import batch, cards, checks, cli, configs, improve, portable, transport, wait, watch
from colony.batch import Finding

RUBRIC = ["bugs", "security and privacy", "data loading", "contract and write path",
          "design system and structure", "accessibility", "tests", "library use"]

CLAUDE_STUB = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys
from pathlib import Path
prompt = sys.argv[sys.argv.index("-p") + 1]
with open(os.environ["COLONY_STUB_LOG"], "a") as log:
    log.write(prompt.splitlines()[0][:50] + "\n")
report = re.search(r"Write your report to (\S+):", prompt)
if "fresh batch reviewer" in prompt:
    later = re.search(r"review-(\d+)\.md", report[1])[1] != "1" and os.environ.get("COLONY_STUB_MODE") != "stubborn"
    later = later or os.environ.get("COLONY_STUB_MODE") == "clean"
    if os.environ.get("COLONY_STUB_ORDER"):  # how long the review takes, and when it ended
        import time
        time.sleep(float(os.environ.get("COLONY_STUB_REVIEW_SECONDS", "0")))
        with open(os.environ["COLONY_STUB_ORDER"], "a") as order:
            order.write("review\n")
    Path(report[1]).write_text("open: 0\n- tests: 0\nb.txt:1 — the line is wrong — tests — fixed\n" if later else
        "open: 3\n- tests: 3\n" + "".join(f"b.txt:{n} — line {n} is wrong — tests — change it\n" for n in (1, 2, 3)))
elif "fast builder" in prompt and os.environ.get("COLONY_STUB_MODE") == "hush":
    import time
    time.sleep(60)  # no output and no commit, until the batch stops it
elif "fast builder" in prompt and os.environ.get("COLONY_STUB_MODE") == "edit-hush":
    checkout = re.search(r"Work only in (\S+), on its branch", prompt)[1]
    with open(Path(checkout, "b.txt"), "a") as fixed:
        fixed.write("fixed\n")
    import time
    time.sleep(60)  # edited, then waits silently with nothing committed, until the batch stops it
elif "fast builder" in prompt and os.environ.get("COLONY_STUB_MODE") == "hush-once" and \
        not Path(os.environ["COLONY_STUB_LOG"] + ".hushed").exists():
    Path(os.environ["COLONY_STUB_LOG"] + ".hushed").write_text("")
    import time
    time.sleep(60)  # silent on its first run only; its restart commits the fix
elif "fast builder" in prompt and os.environ.get("COLONY_STUB_MODE") != "lazy":
    checkout = re.search(r"Work only in (\S+), on its branch", prompt)[1]
    with open(Path(checkout, "b.txt"), "a") as fixed:
        fixed.write("fixed\n")
    subprocess.run(["git", "-C", checkout, "commit", "-qam", "fix b"], check=True)
    if os.environ.get("COLONY_STUB_MODE") == "commit-hush":
        import time
        time.sleep(60)  # committed, then waits silently, as on a background check, until the batch stops it
print(json.dumps({"type": "result", "total_cost_usd": 0.25, "duration_ms": 90000, "is_error": False}))
'''

GH_STUB = r'''#!/bin/sh
call=$(mktemp)
printf '%s\n' "$@" > "$call"
cat "$call" >> "$COLONY_GH_LOG"
rm -f "$call"
case "$1 $2" in
  "issue view") printf '%s' '{"title": "builder-1: the card", "body": "predicted: S, 20 min", "comments": []}' ;;
  *) echo https://example.test/pull/1 ;;
esac
'''


def git(cwd, *args, date=None):
    """Run git in cwd, with a fixed commit date when one is given, and return its output."""
    env = {**os.environ, **({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else {})}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files, message, date=None):
    """Write the files and commit them."""
    for name, text in files.items():
        path = Path(repo, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message, date=date)


@pytest.fixture(autouse=True)
def plain_cards(monkeypatch):
    """Every card the batch reads for its bug-card marks and its pull request's bug section (checks.card_issue) is
    the plain card the gh stub answers, so a test that runs no gh stub never reaches the real gh."""
    monkeypatch.setattr(checks, "card_issue", lambda config, card: {"title": "builder-1: the card",
                                                                    "body": "predicted: S, 20 min"})


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone of a bare origin with main and the card branches card/a, card/b and card/c."""
    (tmp_path / "gitconfig").write_text("")
    for key, value in {"GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test",
                       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("COLONY_PERSON", raising=False)
    origin, clone = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(clone))
    commit(clone, {"a.txt": "a\n", "b.txt": "b\n", "shared.txt": "s\n", "gen/api.json": "{}\n"}, "base",
           date="2026-01-01T00:00:00")
    git(clone, "remote", "add", "origin", str(origin))
    git(clone, "push", "-q", "origin", "main")
    for branch, files, date in [("card/a", {"a.txt": "a1\n", "gen/api.json": '{"a": 1}\n'}, "2026-01-02T00:00:00"),
                                ("card/b", {"b.txt": "b1\n", "gen/api.json": '{"b": 1}\n'}, "2026-01-03T00:00:00"),
                                ("card/c", {"a.txt": "c1\n"}, "2026-01-04T00:00:00")]:
        git(clone, "checkout", "-q", "-b", branch, "main")
        commit(clone, files, branch, date=date)
    git(clone, "checkout", "-q", "main")
    return clone


@pytest.fixture
def config(tmp_path):
    """A colony.toml for a demo project, loaded the way the command line loads it."""
    roles = "\n".join(f'{role} = {{ model = "m-{role}", effort = "low" }}'
                      for role in cli.ROLES)
    (tmp_path / "colony.toml").write_text(f'''
[project]
name = "demo"
repo = "example/demo"
base = "main"
worktrees = "{(tmp_path / 'wt').as_posix()}"
checks = "true"
backend_paths = ["api/"]
generated = ["gen/*"]
regen = "true"
[accounts.one]
config_dir = "{(tmp_path / 'account').as_posix()}"
person = "pat"
[roles]
{roles}
[gate]
rubric = {RUBRIC!r}
rules = ["rules/*.md"]
max_rounds = 3
walk = true
walk_paths = ["web/"]
[budget]
provider_dollars = 0
''')
    return cli.load_config(tmp_path / "colony.toml")


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    """Put stub claude and gh commands first on PATH; return the files they log their calls to. The tidy every batch
    ends with (batch.tidy_at_end) only logs the batch's name here, so the gh log holds the batch's own calls; tidy has
    its own tests in test_tidy.py. No host is live, so each round's checks run here without reading the statuses
    (remote_checks.placed, tested in test_remote_checks.py)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("claude", CLAUDE_STUB), ("gh", GH_STUB)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    logs = {"claude": tmp_path / "claude.log", "gh": tmp_path / "gh.log", "tidy": tmp_path / "tidy.log"}
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("COLONY_STUB_LOG", str(logs["claude"]))
    monkeypatch.setenv("COLONY_GH_LOG", str(logs["gh"]))
    monkeypatch.setattr(batch, "tidy_at_end", lambda b: logs["tidy"].open("a").write(f"{b.name}\n"))
    monkeypatch.setattr(batch.remote_checks, "placed", lambda b, areas=None, r=None: ([], [], ""))
    monkeypatch.setattr(batch, "owner_alive", lambda b, name: False)  # no card's builder is live: fixers fix
    return logs


def gh_beyond_done_lines(stubs) -> str:
    """The gh stub's log without the batch's read of each card's done lines (batch.refuse_unchecked_cards), so a test
    that wants no other gh call, such as no pull request, sees it as empty."""
    log = stubs["gh"].read_text() if stubs["gh"].exists() else ""
    return re.sub(r"issue\nview\n\d+\n--repo\nexample/demo\n--json\ncomments\n", "", log)


def card_comments(monkeypatch, lines: dict[str, list[str]]) -> None:
    """Serve each card's comments, one per line in `lines`, to the batch's read of its done lines; every other gh
    call goes on to the stub."""
    real = wait.gh

    def gh(*args):
        if args[:2] == ("issue", "view") and args[-2:] == ("--json", "comments"):
            return json.dumps({"comments": [{"createdAt": f"2026-12-02T10:0{i}:00Z", "body": body}
                                            for i, body in enumerate(lines.get(args[2], []))]})
        return real(*args)

    monkeypatch.setattr(wait, "gh", gh)


def batch_args(repo, *cards, dry_run=False):
    """The args the parser makes for `colony batch`."""
    return Namespace(name="b1", card=list(cards), from_branch=None, dry_run=dry_run, repo=str(repo))


def test_batch_and_stats_take_cardless_work_by_its_branch(repo, config, monkeypatch):
    from colony import cards, cycle, wait

    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "builder-1/typo"))
    assert b.cards == {"11": "card/a", "builder-1/typo": "builder-1/typo"}
    assert b.fix_names("builder-1/typo", 1)[0].endswith("/fix-b1-builder-1-typo-r1")
    b.state["rounds"] = []
    monkeypatch.setattr(batch, "removed_tests", lambda b: [])
    monkeypatch.setattr(batch, "card_stats", lambda b: "")
    body = batch.pr_body(b)
    assert "- Closes #11, from `card/a`" in body and "- cardless, from `builder-1/typo`" in body
    assert "Closes #builder" not in body
    # Its lines are on the coordination issue: the start for its builder, then the done that names its branch.
    said = [("2026-11-05T10:00:00Z", "for builder-1: start: fix the typo, predicted: S, 5 min (from lead)"),
            ("2026-11-05T10:01:00Z", "for builder-2: start: the export (from lead)"),
            ("2026-11-05T10:04:00Z", "for lead: done, builder-1/typo pushed, fast check: passed (from builder-1)")]
    comments = {"comments": [{"createdAt": at, "body": text} for at, text in said]}
    monkeypatch.setattr(wait, "coordination_issue", lambda repo, project: 5)
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps(comments) if args[:3] == ("issue", "view", "5") else "")
    window = cycle.card_window(cards.cardless_card(config, "builder-1/typo"))
    assert (window.builder, window.ends_by, window.prediction.size) == ("builder-1", "done line", "S")
    assert (window.end - window.start).total_seconds() == 240
    assert cycle.stats_card("builder-1/typo") == ("builder-1/typo", "builder-1/typo")


def test_fill_replaces_every_placeholder_and_refuses_a_missing_one():
    assert batch.fill("{a} and {b}", a=1, b="two") == "1 and two"
    with pytest.raises(KeyError, match="b"):
        batch.fill("{a} and {b}", a=1)


def test_conflict_is_generated_only_when_every_path_is_generated():
    globs = ["*/generated/*", "contracts/generated/manifest.json"]
    assert batch.classify_conflict(["apps/web/generated/api.ts", "contracts/generated/manifest.json"], globs) == "generated"
    assert batch.classify_conflict(["apps/web/generated/api.ts", "apps/web/src/page.tsx"], globs) == "other"
    assert batch.classify_conflict([], globs) == "other"


def test_open_count_and_walk_parse_from_the_first_line():
    assert batch.parse_open("open: 3\n- bugs: 1\n") == 3
    assert batch.parse_open("\n**open: 0**\n") == 0
    assert batch.parse_open("Two problems stay open\nopen: 2") is None
    assert batch.parse_open("score: 8/8") is None
    assert batch.parse_walk("walk: fail\nlogin: fail") == "fail"
    assert batch.parse_walk("walk: pass") == "pass"
    assert batch.parse_walk("walked fine") is None


def test_findings_parse_from_file_line_lines_and_skip_fixed_ones():
    report = """open: 2
- bugs: 0
- tests: 1
apps/web/src/a.tsx:12 — the old finding — bugs — fixed
- apps/web/src/b.tsx:30-34 — reads the list twice — data loading — read it once
`apps/backend/x.py:7` — no test for the empty case — tests — add one
apps/web/src/b.tsx:30 — the same finding again — data loading — read it once
"""
    assert batch.parse_findings(report) == [
        Finding("apps/web/src/b.tsx", 30, "reads the list twice — data loading — read it once"),
        Finding("apps/backend/x.py", 7, "no test for the empty case — tests — add one"),
    ]


# Real finding lines from review reports, each with the state it states: tonight's round 2 (c-bunchb-1) and the
# product's batches, one of each form reviewers used before the prompt asked for a leading `open:` or `fixed:`.
TONIGHT_ICS = ("tools/bench/bunch_b/ics_events/ics.py:49 — the parser lets a component nested inside a VEVENT overwrite "
               "the event's own properties, so a VEVENT holding `SUMMARY:Standup` and then an email VALARM with "
               "`SUMMARY:Alarm notification` comes out as Event(\"Alarm notification\", …) — bugs — count nesting depth "
               "in parse_events and store a property only at depth 0, with a check case for an email VALARM that "
               "carries a SUMMARY — fixed. 8c06eedbdc adds `depth` to parse_events (ics.py:42-56): once a VEVENT is "
               "open, every BEGIN raises the depth, an END at depth > 0 lowers it, END:VEVENT closes the event only at "
               "depth 0, and a property is stored only at depth 0. The new case "
               "`test_nested_alarm_keeps_the_events_own_properties` (check_ics.py:77-81) puts the VALARM's SUMMARY "
               "after the event's, so it fails on the old code and passes on the new. Lines outside a VEVENT are still "
               "ignored, and the existing cases are unchanged.")
TONIGHT_4651 = ("#4651 (bunch3-12171022/4651, bug card) — its reproduction verdict is \"no reproduction recorded: no "
                "`colony check reproduce` run\", so nobody recorded that check_planner fails before the fix and passes "
                "after it — tests: a bug fix carries a verified regression test under the software-development-life-"
                "cycle rule — run `colony check reproduce --card 4651` at the fix's parent and at its commit, so the "
                "verdict reads \"reproduced and fixed\" — open. This round did not touch #4651, and its verdict is "
                "unchanged. The code fix still looks right: Gap.length answers minutes through units.minutes_between.")
REAL_STATES = [
    (TONIGHT_ICS, "fixed"),  # `— fixed.` mid-line, then the evidence
    (TONIGHT_4651, "open"),  # `— open.` mid-line, on a card with no file
    (".github/workflows/images.yml:3 — the header left out the sign-in browser's image — docs — fixed: line 4 names "
     "it.", "fixed"),  # `— fixed:`
    ("apps/web/src/features/onboarding/_styles/finish.css:31 — the comment named \"Plan my week\" — fixed.", "fixed"),
    ("knowledge/wiki/product/onboarding/onboarding-requirements.md:177 — ONB-102 named \"Plan my week\" — fixed (it "
     "now says \"Go to my week\").", "fixed"),  # `— fixed (…)`
    ("tools/jev-trial/README.md:62 — the H2O download has no `--revision` — security and privacy, card #3112 "
     "done-when 1 — add `--revision <the commit downloaded>`. fixed", "fixed"),  # alone after the last sentence
    ("knowledge/specs/plans/evidence-card-page/evidence-card-page-spec.md:41 — \"The build writes them to a file "
     "packaged beside the cards\" is still untrue. A person runs `python -m puffin.learning.evidence_cards.sources` by "
     "hand — the docs item — reword it to say so. — open", "open"),  # `— open` at the end
    ("apps/backend/src/puffin/domain/connection_surface.py:219 — The Microsoft \"uses\" consent line is not the card's "
     "text from done-when 3 of #2437, and nobody recorded the person's approval of the new wording. — AGENTS.md \"The "
     "person decides and approves\". — open. Lines 219 to 224 still hold \"Puffin proposes a task when the flag has a "
     "due date and a to-do when it has none\". No comment on #2437 records an approval or a chosen wording. The "
     "builder's handover still asks the question.", "open"),  # `— open.` then the evidence
    ("knowledge/research/open-jev-alternatives-research-2026-12.md:22 — \"Six of the Haiku calls write free text and "
     "stay on an LLM\" is false: the call-site table (lines 181-192) lists nine Haiku calls, and seven of them (small "
     "turn, proposal inference, study material, user summary, chat summary, memory reading, onboarding sort) are "
     "marked \"stays on an LLM\" whole — docs, core.md honesty — change \"Six\" to \"Seven\". open", "open"),
    ("- apps/web/src/features/workspace/_components/account-provider.tsx:49 — card 1516's Entries→Calendar"
     ' move still paints after the 150 ms budget — performance.md:37, card #1516 done-when 2 — withdrawn '
     "as this batch's finding, not fixed in the app. The round-3 commit measures a 273 ms phone median (it"
     " was 577 ms before the batch). It shows that stubbing Base UI's style reads does not help, because "
     "the cost is the grid's style and layout: 78 ms style and 109 ms layout on 1,172 grid elements. "
     "Rounds 2 and 3 missed something on the card itself. builder-3 asked whether the Calendar's first-"
     'frame forced layout should be its own card, and the lead answered "yes, its own card; I\'m cutting it'
     ' now". That card is #1530 ("the calendar\'s first frame after a move takes no forced layout", 100 ms '
     'target, builder-5, open), and #1538 (the route chunk, closed) carries the work further. Done-when 2 '
     'of #1516 asks that a move read nothing on the server and draw from what the account holds. The walk '
     'and commits show the reads come after paint. So the leftover time belongs to #1530, not to this '
     "batch's diff. The batch's docs commit must say so in #1516's done line and in the calendar wiki's "
     'performance line, with the measured 273 ms and a pointer to #1530. Counted as closed for this batch:'
     ' fixed', "fixed"),  # alone after a colon
    ("- apps/web/src/b.tsx:30-34 — reads the list twice — data loading — read it once", None),  # a new finding
    ("open: apps/web/src/b.tsx:30 — reads the list twice — data loading — read it once", "open"),  # the prompt's form
    ("fixed: #4651 — no reproduction recorded — tests — run `colony check reproduce --card 4651`", "fixed"),
]


@pytest.mark.parametrize("line, state", REAL_STATES)
def test_a_findings_state_is_read_from_its_marked_token_and_the_forms_reviewers_wrote(line, state):
    """c-bunchb-1, round 2: `FIXED` read "fixed" only at a line's very start or end, so the reviewer's `— fixed.
    8c06eedbdc adds …` read as open and went back to a builder with nothing to do. The prompt now asks for a leading
    `open:` or `fixed:`, and the reader still takes every form these real reports used."""
    assert batch.finding_state(line) == state


def test_tonights_round_two_review_asks_the_bug_cards_builder_and_not_the_fixed_cards(repo, config, monkeypatch,
                                                                                     capsys):
    """c-bunchb-1, replayed: round 2 counted 1 open. The batch read the closed #4646 finding as open and asked its
    builder, which found nothing to do and asked its lead, and dropped the open #4651 finding, which names a card and
    no file, so its builder was never asked and the batch sat 45 minutes. Now #4651's builder is asked, #4646's is
    not, and a done line saying there is nothing to fix ends the wait at once."""
    for card, src in (("bunch1-12171022/4646", "card/a"), ("bunch3-12171022/4651", "card/b")):
        git(repo, "branch", card, src)
        git(repo, "push", "-q", "origin", card)
    b = batch.Batch.from_args(config, batch_args(repo, "4646=bunch1-12171022/4646", "4651=bunch3-12171022/4651"))
    batch.assemble(b)
    ics = "review:tools/bench/bunch_b/ics_events/ics.py"
    b.state["rounds"] = [{"round": 1, "tries": {"4646": {"keys": [ics]}}}, {"round": 2}]
    report = b.reports / "review-2.md"
    text = ("open: 1\n1. bugs: 0\n2. security and privacy: 0\n3. tests: 1\n4. performance: 0\n5. accessibility: 0\n\n"
            f"{TONIGHT_ICS}\n{TONIGHT_4651}\n")
    findings = batch.review_findings(b, 2, text, 1, report)
    assert [(f.card, f.path) for f in findings] == [("4651", "")]
    assert "review_count" not in b.state["rounds"][-1]  # the count agrees: nothing lost
    sent = owned(monkeypatch, lambda name: True)
    b.lead = "pat-lead"
    monkeypatch.setattr(batch, "owner_done", lambda b, card, since: "done fix-…, nothing to fix: already fixed at abc")
    started = time.time()
    batch.fix_round(b, 2, findings)
    assert time.time() - started < 30  # no 45-minute wait
    assert [(to, card) for to, _, card in sent] == [("bunch3-12171022", 4651)]
    assert "no reproduction recorded" in sent[0][1]
    assert "answered fix-b1-r2-4651-bunch3-12171022-" in capsys.readouterr().out
    request = next(iter(b.state["owner_requests"].values()))
    assert request["status"] == "answered" and request["said"] == "nothing to fix"


def test_a_reviewer_count_the_batch_cannot_place_goes_to_the_lead_and_is_recorded(repo, config, monkeypatch, capsys):
    """Nothing the reviewer counts is lost: findings that fall short of `open: N` keep every other line, placed by the
    card it names or sent to the lead, and the mismatch is printed and recorded. Under `open: 0`, a note with no
    state drives nothing, while a line marked open still counts."""
    from colony import transport

    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, body, card=None: sent.append((to, body)) or 1)
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "12=card/b"))
    b.lead = "pat-lead"
    b.state["rounds"] = [{"round": 1}]
    text = ("open: 3\nbugs: 2\n\nopen: a.txt:1 — wrong — bugs — fix it\nThe export drops the last row on card/b too.\n"
            "The header overlaps the menu on phones.\n")
    findings = batch.review_findings(b, 1, text, 3, b.reports / "review-1.md")
    assert [(f.path, f.card) for f in findings] == [("a.txt", ""), ("", "12"), ("", batch.UNPLACED)]
    assert b.state["rounds"][-1]["review_count"] == {"reviewer": 3, "read": 1}
    assert "round 1's review counts 3 open, and the batch read 1 findings in it; it acts on 3" in \
        capsys.readouterr().out
    batch.tell_unplaced(b, 1, [f for f in findings if f.card == batch.UNPLACED])
    assert b.state["rounds"][-1]["unplaced"] == ["The header overlaps the menu on phones."]
    [(to, body)] = sent
    assert to == "pat-lead" and "could not place 1 findings on a card" in body and "overlaps the menu" in body
    monkeypatch.setattr(batch, "_resolve", lambda b, path: path)
    monkeypatch.setattr(batch, "owner_of", lambda path, cards, wt, start: "11")
    groups = batch.route(b, findings)
    assert sorted(groups) == ["11", "12"]  # the unplaced one goes to no card
    quiet = "open: 0\nbugs: 0\n\na.txt:1 — a note on naming — style — rename it\nopen: b.txt:2 — still wrong — bugs\n"
    assert [f.path for f in batch.review_findings(b, 1, quiet, 0, b.reports / "review-1.md")] == ["b.txt"]


def test_a_carried_finding_goes_back_to_the_card_asked_about_it(repo, config, monkeypatch):
    """A finding carried from an earlier round goes back to the card that round sent it to, never to another card's
    builder, even when another card's branch touched its file last."""
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "12=card/c"))  # card/c changes a.txt last
    monkeypatch.setattr(batch, "_resolve", lambda b, path: path)
    assert batch.owner_of("a.txt", b.cards, repo) == "12"
    b.state["rounds"] = [{"round": 1, "tries": {"11": {"keys": ["review:a.txt"]}}}, {"round": 2}]
    groups = batch.route(b, [Finding("a.txt", 1, "still wrong", "review")])
    assert list(groups) == ["11"]


def test_a_walk_line_in_another_form_is_kept_whole(repo, config):
    """A walk failure written without a screenshot was dropped. It is kept whole, placed by the card it names, or
    left for the lead."""
    walk = "walk: fail\nlogin — the button does nothing, see #12\nsettings — the page is blank\n"
    found = batch.parse_walk_failures(walk)
    assert [f.text for f in found] == walk.splitlines()[1:] and {f.card for f in found} == {batch.UNPLACED}
    cards = {"11": "card/a", "12": "card/b"}
    assert [batch.card_named(f.text, cards) for f in found] == ["12", ""]


def test_a_new_finding_at_the_place_of_a_carried_fixed_one_is_its_own_finding():
    """Replay of 585 real reviews: in 7, a new finding sat on the same file and line as a carried finding the reviewer
    marked fixed, and the reader merged them by place, so the new finding read as fixed and no one got it. These are
    the shapes of the real lines of batch 2026-12-03-data-sources, round 2, with the product's words replaced by
    neutral ones. Two lines at one place are two findings unless their words match or neither is marked fixed."""
    report = """open: 1
bugs: 0
docs: 1

## Round 1 findings

knowledge/wiki/sources/page.md:33 — The mail row said "proposals from received mail", which says the app does not \
read sent mail, but it does. — docs — Make the row match the other one. — fixed (the row now reads "received and sent \
mail")
knowledge/wiki/sources/page.md:10 — The convention line said every source carries its status, and the rows did not \
follow it. — docs, guide/page-types/singleton.md — Reword the line. — fixed (reworded, but the new wording raises the \
new finding below)

## New findings

knowledge/wiki/sources/page.md:10 — The reworded convention says a source carries "its state where it has one", but \
two rows with a state name none, so the page does not follow the convention it names. — docs — Drop the clause from \
line 10, or add the state to both rows.
""".replace("\\\n", "")
    assert batch.parse_findings(report) == [Finding("knowledge/wiki/sources/page.md", 10, (
        "The reworded convention says a source carries \"its state where it has one\", but two rows with a state name "
        "none, so the page does not follow the convention it names. — docs — Drop the clause from line 10, or add the "
        "state to both rows."))]
    # The same words read twice are one finding, and a repeat with no mark still merges with an open one.
    again = "open: 1\na.py:3 — wrong — bugs — fix it\na.py:3 — wrong — bugs — fix it — fixed\n"
    assert batch.parse_findings(again) == []


def test_walk_failures_and_check_failures_become_findings():
    walk = "walk: fail\nlogin: fail, 900ms\nlogin — the button does nothing — shots/login.png — apps/web/src/login.tsx:40\n"
    assert batch.parse_walk_failures(walk) == [Finding("apps/web/src/login.tsx", 40, walk.splitlines()[2])]
    output = "FAIL backend (12s), exit 1\nFAILED tests/test_x.py::test_empty - AssertionError\n"
    assert batch.parse_check_failures(output) == [Finding("tests/test_x.py", 0, "failing test tests/test_x.py::test_empty")]
    assert batch.parse_check_failures("FAIL web lint (3s), exit 1\n")[0].path == ""


def test_a_finding_reaches_the_card_that_last_touched_its_file(repo):
    git(repo, "checkout", "-q", "card/a")
    commit(repo, {"shared.txt": "from a\n"}, "a shares", date="2026-01-05T00:00:00")
    git(repo, "checkout", "-q", "card/b")
    commit(repo, {"shared.txt": "from b\n"}, "b shares", date="2026-01-06T00:00:00")
    cards = {"11": "card/a", "12": "card/b"}
    for base in (None, "main"):
        assert batch.owner_of("a.txt", cards, repo, base) == "11"
        assert batch.owner_of("b.txt", cards, repo, base) == "12"
        assert batch.owner_of("shared.txt", cards, repo, base) == "12"
        assert batch.owner_of("nobody.txt", cards, repo, base) == "11"
        assert batch.owner_of("", cards, repo, base) == "11"


def test_minutes_table_sums_each_kind_of_step():
    table = batch.minutes_table(["10:00 assemble 0.5", "10:01 review-r1 3.0 $0.50", "10:01 checks-r1 4.0",
                                 "10:09 review-r2 2.0 $0.25", "not a minutes line"])
    assert "| assemble | 1 | 0.5 | $0.00 |" in table
    assert "| review | 2 | 5.0 | $0.75 |" in table
    assert "| **total** | 4 | 9.5 | $0.75 |" in table
    table = batch.minutes_table(["10:00 checks-queue-r1 2.5", "10:03 checks-r1 4.0", "10:07 start-checks-r1 3.0"])
    assert "| checks-queue | 1 | 2.5 | $0.00 |" in table and "| checks | 1 | 4.0 | $0.00 |" in table
    assert "| start-checks | 1 | 3.0 | $0.00 |" in table


def test_agents_run_on_the_picked_account_without_an_api_key(repo, config, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-used")
    env = batch.Batch.from_args(config, batch_args(repo, "11=card/a")).agent_env()
    assert "ANTHROPIC_API_KEY" not in env
    assert env["CLAUDE_CONFIG_DIR"] == config["accounts"]["one"]["config_dir"]


def test_a_batch_given_two_builders_branches_for_one_card_counts_the_claim_holders_and_names_the_other(
        repo, config, monkeypatch, capsys):
    """Trial c-bunch-1: three builders each built #4639. A batch given two builders' branches for one card counts one:
    the branch of the builder that holds the card by its claims, and names the one it leaves out; with no claim to
    choose by, it refuses rather than pick."""
    from colony import cards

    monkeypatch.setattr(cards, "claimants", lambda config, number, lead, comments=None: ["builder-3", "builder-2"])
    b = batch.Batch.from_args(config, batch_args(repo, "12=builder-2/12", "11=card/a", "12=builder-3/12"))
    assert b.cards == {"12": "builder-3/12", "11": "card/a"}
    assert "#12 counts builder-3/12, the branch of builder-3, which holds the card; it leaves out builder-2/12" in \
        capsys.readouterr().err
    monkeypatch.setattr(cards, "claimants", lambda config, number, lead, comments=None: [])
    with pytest.raises(SystemExit, match=r"#12 was given 2 builders' branches, builder-2/12, builder-3/12, and no "
                                         r"claim on the card says whose it is: give it one --card"):
        batch.Batch.from_args(config, batch_args(repo, "12=builder-2/12", "12=builder-3/12"))


def test_the_session_person_comes_from_colony_person(repo, config, monkeypatch):
    monkeypatch.setenv("COLONY_PERSON", "nobody")
    with pytest.raises(Exception, match="nobody"):
        batch.Batch.from_args(config, batch_args(repo, "11=card/a"))


def test_dry_run_prints_the_plan_and_runs_no_claude(repo, config, stubs, capsys):
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b", dry_run=True)) == 0
    out = capsys.readouterr().out
    assert not stubs["claude"].exists()
    assert not Path(config["project"]["worktrees"]).exists()
    for expected in ("demo/batch-b1 from origin/main", "git merge --no-ff --no-edit card/b", "--model m-reviewer",
                     "open: N", "8. library use", "done at the fast check passes, open: 0", "origin/main...HEAD", "--- walker", "--- fixer, for card #11",
                     "refs/heads/demo/batch-b1:refs/heads/demo/batch-b1", "gh pr create --repo example/demo --base main"):
        assert expected in out
    assert re.search(r"\{\w+\}", out) is None


def test_a_batch_loops_a_fix_to_its_card_and_opens_the_pr(repo, config, stubs, capsys):
    main_before = git(repo, "rev-parse", "origin/main")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert "done in round 2. https://example.test/pull/1" in capsys.readouterr().out
    origin = repo.parent / "origin.git"
    assert git(origin, "rev-parse", "main") == main_before
    assert git(origin, "branch", "--list", "demo/fix-*") == ""
    log = git(origin, "log", "--format=%s", "demo/batch-b1")
    assert "fix b" in log and "docs(colony): batch b1 reports" in log
    assert git(origin, "show", "demo/batch-b1:gen/api.json") == '{"b": 1}'
    assert "demo/fix-b1-12-r1" in git(repo, "branch", "--list", "demo/fix-*")
    from colony import wait  # the ready guard lets a session mark a pull request ready at the head the batch gated

    gates = wait.read_json(batch.gates_path("demo"), {})
    assert gates[git(origin, "rev-parse", "demo/batch-b1")]["batch"] == "b1"
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    body = (reports / "pr.md").read_text()
    result = (reports / "result.md").read_text()
    head = json.loads((reports / "state.json").read_text())["rounds"][-1]["head"]
    assert result.startswith("result: done\n\n" + "".join(f"- {line}\n" for line in [
        "batch: finished after round 2, with a pull request into main",
        f"checks: passed in round 2, `true`, on commit {head[:12]} (checks-2.md)",
        "review: ran in 2 rounds; round 2 counted 0 open",
        "walk: skipped in round 2 by rule walk-paths: this change touches none of [gate] walk_paths (web/); no round "
        "walked", "open: none", "production: not verified by this batch"]) + "\n- Round 1: open 3, walk skipped, ")
    assert body.startswith(result.split("\n\n- Round 1")[0] + "\n\n## Cards\n")  # the same block tops the PR
    stamp = re.search(r"\n\n(colony: (\S+) gate [0-9a-f]{8})\n$", result)  # what ran, last, and once in minutes.md
    assert stamp and stamp[2] == cli.__version__ and (reports / "minutes.md").read_text().count(stamp[1]) == 1
    assert "## Open problems by round\n3 → 0\n" in body
    assert "| 1 | 3 | skipped (walk-paths) | pass |" in body and "| 2 | 0 | skipped (walk-paths) | pass |" in body
    assert "| review | 2 | 3.0 | $0.50 |" in body and "None." in body
    gh = stubs["gh"].read_text().splitlines()
    create = gh.index("create") - 1  # after the card stats read each card with `gh issue view`
    assert gh[create:create + 3] == ["pr", "create", "--repo"] and "demo/batch-b1" in gh and "main" in gh
    assert gh[:2] == ["issue", "view"] and gh[2] in ("11", "12")  # the cards' reads go side by side
    # No start line, so the window opens at card/a's first commit, and no done line leaves it open.
    assert "## Card stats\n" in body and "| #11 | builder-1 | S | open | 20 min |" in body
    assert stubs["claude"].read_text().count("You are a fast builder") == 1
    assert batch.batch_status(config, Namespace(name="b1", repo=str(repo))) == 0
    status = capsys.readouterr().out
    assert "round 2, open 0 (round 2), walk none yet" in status and "running: nothing" in status


def guard_says(monkeypatch, *reasons):
    """Make the merge guard's check of `gh pr merge` give `reasons`, and the coordination issue #7; return the lines
    the guard was asked about."""
    from colony import recover, wait

    asked = []
    monkeypatch.setattr(recover, "guard", lambda: Namespace(gh_merges=lambda line, cwd: asked.append(line) or
                                                                                         list(reasons)))
    monkeypatch.setattr(wait, "coordination_issue", lambda repo, project, moved=None: 7)
    return asked


def test_a_green_batch_lands_its_pull_request_with_no_go_line_when_merge_into_allows_it(repo, config, stubs, capsys,
                                                                                       monkeypatch):
    """Regression (bench, 2026-12-01 notes trace): voice's batch went green at 00:04 and landed at 05:57, waiting on a
    lead's go line, though [safety] merge_into let agents merge into its base."""
    config["safety"] = {"merge_into": ["main"]}
    asked = guard_says(monkeypatch)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert "done in round 2. https://example.test/pull/1 It landed on main." in capsys.readouterr().out
    assert asked == ["gh pr merge https://example.test/pull/1 --repo example/demo --merge"]
    gh = stubs["gh"].read_text().splitlines()
    merge = gh.index("merge")
    assert gh[merge - 1:merge + 5] == ["pr", "merge", "https://example.test/pull/1", "--repo", "example/demo", "--merge"]
    comment = gh.index("comment")
    assert gh[comment - 1:comment + 4] == ["issue", "comment", "7", "--repo", "example/demo"]
    assert "batch b1 (https://example.test/pull/1) is green: it landed on main." in gh


def test_a_batch_the_merge_guard_refuses_stays_open_and_says_why_on_the_coordination_issue(repo, config, stubs,
                                                                                          capsys, monkeypatch):
    config["safety"] = {"merge_into": ["main"]}
    guard_says(monkeypatch, "a merge freeze holds main")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    said = "It did not land: the merge guard refused it: a merge freeze holds main. It waits for a person to merge it."
    assert said in capsys.readouterr().out
    gh = stubs["gh"].read_text().splitlines()
    assert "merge" not in gh and f"batch b1 (https://example.test/pull/1) {said[0].lower()}{said[1:]}" in gh


def test_a_batch_with_findings_left_open_or_no_merge_into_never_lands(repo, config, stubs, capsys, monkeypatch):
    asked = guard_says(monkeypatch)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert "landed" not in capsys.readouterr().out and "merge" not in stubs["gh"].read_text().splitlines()
    b = batch.Batch(dict(config, safety={"merge_into": ["main"]}), "b2", {}, "main", repo, ("one", ""))
    said = batch.land(b, "https://example.test/pull/2", "round 3 left 2 findings open, now cards")
    assert said == "It did not land: round 3 left 2 findings open, now cards. It waits for a person to merge it."
    assert asked == [] and "merge" not in stubs["gh"].read_text().splitlines()


def test_a_batch_with_its_worktrees_inside_the_repo_leaves_git_status_clean(repo, config, stubs, capsys):
    """Regression (audit, Job B finding 3): a batch made its worktrees with plain git, so in a clone where nothing
    else had kept the worktrees folder out of `git status`, the batch, walk and fix worktrees showed there as an
    untracked folder that a `git add -A` would add."""
    config["project"]["worktrees"] = str(repo / ".worktrees")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert (repo / ".worktrees" / "demo-batch-b1").is_dir()
    assert git(repo, "status", "--porcelain") == ""


def test_a_fixer_that_commits_nothing_stops_the_batch(repo, config, stubs, capsys, monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "lazy")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    assert "the fixer for #12 in round 1 committed nothing" in capsys.readouterr().out
    assert git(repo.parent / "origin.git", "branch", "--list", "demo/*") == ""
    assert gh_beyond_done_lines(stubs) == ""


def test_a_rerun_of_a_removed_batch_drops_its_old_fix_branches_and_gets_past_round_1s_fixer(repo, config, stubs,
                                                                                            capsys, monkeypatch):
    """Regression (#2702): a rerun of a removed batch stopped at round 1's fixer, because the previous run's local
    fix branch was still there and git refused to cut it again."""
    monkeypatch.setenv("COLONY_STUB_MODE", "lazy")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    wt = Path(config["project"]["worktrees"])
    assert git(repo, "branch", "--list", "demo/fix-b1-*")  # the stopped run left its fix branch
    git(repo, "worktree", "remove", "--force", str(wt / "demo-batch-b1"))  # the batch is removed
    git(repo, "branch", "-D", "demo/batch-b1")
    capsys.readouterr()
    monkeypatch.delenv("COLONY_STUB_MODE")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "colony batch b1: deleted the fix branches a removed run of this batch left, with their worktrees: " \
           "demo/fix-b1-12-r1" in out
    assert "done in round 2" in out


def test_a_silent_fixer_is_stopped_and_its_round_goes_on_with_its_findings_open(repo, config, stubs, capsys,
                                                                                monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "hush")
    monkeypatch.setattr(batch, "FIXER_SILENT_SECONDS", 1)
    started = time.monotonic()
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert time.monotonic() - started < 40
    out = capsys.readouterr().out
    assert "the fixer for #12 in round 1 was stopped: fix-r1-12 was silent " in out and "with no output and no " \
           "new commit" in out
    assert "The round goes on, and its 3 findings stay open." in out and "done in round 2" in out
    assert stubs["claude"].read_text().count("You are the fresh batch reviewer") == 2  # round 2 reviewed again
    wt = Path(config["project"]["worktrees"])
    assert not (wt / "demo-fix-b1-12-r1").exists()
    reports = wt / "demo-batch-b1" / ".colony" / "reports" / "b1"
    for text in ((reports / "pr.md").read_text(), (reports / "result.md").read_text()):
        assert "- Round 1, the fixer for #12: fix-r1-12 was silent" in text
        assert "  - left open: line 2 is wrong" in text
    assert "## Fixers stopped as silent" in (reports / "pr.md").read_text()


def test_a_fixer_stopped_as_silent_after_it_committed_has_its_commits_merged_before_the_next_review(repo, config, stubs,
                                                                                                    capsys,
                                                                                                    monkeypatch):
    """Regression (bench-9): a fixer that committed and then waited on a background check was stopped as silent, and
    its commit was never merged, so the next rounds reviewed an unchanged head."""
    monkeypatch.setenv("COLONY_STUB_MODE", "commit-hush")
    monkeypatch.setattr(batch, "FIXER_SILENT_SECONDS", 1)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "the fixer for #12 in round 1 was stopped: fix-r1-12 was silent " in out
    assert "Its 1 commit(s) merge into the batch, and the next round reviews them." in out and "done in round 2" in out
    wt = Path(config["project"]["worktrees"])
    assert (wt / "demo-batch-b1" / "b.txt").read_text().endswith("fixed\n")
    assert "fix b" in git(wt / "demo-batch-b1", "log", "--format=%s").splitlines()
    assert not (wt / "demo-fix-b1-12-r1").exists()
    body = (wt / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert "its 1 commit(s) were merged, and the next round reviewed them" in body and "left open" not in body


def test_a_fixer_silent_before_its_first_commit_starts_again_at_once_and_its_fix_lands(repo, config, stubs, capsys,
                                                                                       monkeypatch):
    """Regression (bench trace, rank 1): a fixer that stalled with no commit left its findings open for the next
    round, which often stopped the batch, instead of starting again at once.

    The first run is silent from the moment the stub says it hushed, its .hushed marker, with no wall clock in the
    test: under a full suite's load the restart, given 1 second too, took longer than that to start and commit, was
    stopped as silent as well, and its findings stayed open (card 3770). The restart runs under the real
    FIXER_SILENT_SECONDS."""
    monkeypatch.setenv("COLONY_STUB_MODE", "hush-once")
    hushed, watch = Path(f"{stubs['claude']}.hushed"), batch.watch_agent

    def silent_once_hushed(proc, log, stall=None, moved=None):
        if log.name == "fix-r1-12.jsonl":  # each poll with no line asks moved(); it says no once the stub hushed
            return watch(proc, log, 0, lambda: not hushed.exists())
        return watch(proc, log, stall, moved)

    monkeypatch.setattr(batch, "watch_agent", silent_once_hushed)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "the fixer for #12 in round 1 was stopped: fix-r1-12 was silent " in out and "It starts again now." in out
    assert "findings stay open" not in out and "done in round 2" in out
    wt = Path(config["project"]["worktrees"])
    assert (wt / "demo-batch-b1" / "b.txt").read_text().endswith("fixed\n")
    reports = wt / "demo-batch-b1" / ".colony" / "reports" / "b1"
    state = json.loads((reports / "state.json").read_text())
    assert state["rounds"][0]["restarted_fixers"] == ["12"] and "stopped_fixers" not in state["rounds"][0]
    assert (reports / "fix-r1-12.jsonl").exists() and (reports / "fix-r1-12-restart.jsonl").exists()


def test_a_silent_fixers_uncommitted_edits_are_committed_and_merged_never_dropped(repo, config, stubs, capsys,
                                                                                 monkeypatch):
    """Regression (bench, batch ops-passkeys): a fixer that edited, then waited on its check with nothing committed,
    was stopped as silent, and its worktree was removed with its edits, twice."""
    monkeypatch.setenv("COLONY_STUB_MODE", "edit-hush")
    monkeypatch.setattr(batch, "FIXER_SILENT_SECONDS", 1)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "It starts again now." in out and "Its 1 commit(s) merge into the batch" in out
    assert "findings stay open" not in out and "done in round 2" in out
    wt = Path(config["project"]["worktrees"])
    assert (wt / "demo-batch-b1" / "b.txt").read_text().endswith("fixed\n")
    log = git(wt / "demo-batch-b1", "log", "--format=%B")
    assert "the stopped fixer's uncommitted edits for #12, round 1" in log and batch.trailer(config) in log
    assert not (wt / "demo-fix-b1-12-r1").exists()


def with_stop_cases(repo, config, case: str) -> None:
    """Make b.txt a check whose stop case, tests/test_stop_b.py on main, fails when b.txt holds `case`, and name it in
    `[gate] stop_cases`, with `[checks] related` running the case with this Python."""
    commit(repo, {"tests/test_stop_b.py": f"import sys\nsys.exit({case!r} in open('b.txt').read())\n"}, "stop case")
    git(repo, "push", "-q", "origin", "main")
    config["gate"]["stop_cases"] = {"b.txt": ["tests/test_stop_b.py"]}
    config["checks"] = {**config.get("checks", {}), "scope": "areas",
                        "related": f"{shlex.quote(Path(sys.executable).as_posix())} {{tests}}"}
    batch.check_settings(config)


# Card 2883: on 2026-12-02 a batch fixer loosened a safety check's pattern to clear the reviewer's last finding, and
# the round passed, judged only against that finding. The stub fixer's change to b.txt here is that loosening.
def test_a_fix_that_lets_its_checks_stop_case_through_is_held_and_its_findings_stay_open(repo, config, stubs, capsys):
    with_stop_cases(repo, config, "fixed")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "the fix for #12 in round 1 changes a check, and a stop case slips through now: `b.txt`: " \
           "`tests/test_stop_b.py`. It is not merged, and its 3 findings stay open" in out
    wt = Path(config["project"]["worktrees"])
    assert "fixed" not in (wt / "demo-batch-b1" / "b.txt").read_text()
    assert "fix b" not in git(wt / "demo-batch-b1", "log", "--format=%s").splitlines()
    assert (wt / "demo-batch-b1" / "tests" / "test_stop_b.py").exists()
    reports = wt / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert (reports / "stop-cases-r1-12.log").exists()
    for text in ((reports / "pr.md").read_text(), (reports / "result.md").read_text()):
        assert "- Round 1, the fix for #12 changes a check, and a stop case slips through now" in text
        assert "  - left open: line 2 is wrong" in text
    assert "## Fixes held back" in (reports / "pr.md").read_text()


def test_a_fix_whose_checks_stop_cases_still_hold_merges(repo, config, stubs, capsys):
    with_stop_cases(repo, config, "loosened")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert "not merged" not in capsys.readouterr().out
    wt = Path(config["project"]["worktrees"])
    assert (wt / "demo-batch-b1" / "b.txt").read_text().endswith("fixed\n")
    assert "## Fixes held" not in (wt / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()


def test_the_reviewer_of_a_round_that_changes_a_check_gets_its_stop_cases(repo, config):
    config["gate"]["stop_cases"] = {"b.txt": ["tests/test_stop_b.py"], "guards/": ["tests/test_guards.py::test_a"]}
    config["checks"] = {**config.get("checks", {}), "related": "pytest {tests}"}
    b =batch.Batch.from_args(config, batch_args(repo, "12=card/b"))
    b.wt = repo
    git(repo, "checkout", "-q", "card/b")  # round 2 reviews main..card/b, which changes b.txt
    prompt = batch.reviewer_prompt(b, 2, "card/b", {"head": "main"}, "- none found")
    line = "This round changes checks that hold stop cases, the cases each check exists to stop: `b.txt`: " \
           "`tests/test_stop_b.py`. Judge each change to such a check"
    assert line in prompt and "guards/" not in prompt and "count it in N" in prompt
    assert re.search(r"\{\w+\}", prompt) is None
    git(repo, "checkout", "-q", "card/a")
    assert "stop cases" not in batch.reviewer_prompt(b, 2, "card/a", {"head": "card/a"}, "- none found")


def test_a_docs_only_batchs_round_checks_take_no_slot_and_any_other_change_does(repo, config, stubs, monkeypatch,
                                                                                capsys):
    """Regression (puffin-calendar batch 2026-12-05-access-1): each round's docs-only check ran in 9 seconds but
    waited about 6 minutes for the shared slots, 19.3 of the batch's 28.1 minutes."""
    held = []
    real = batch.hold_slots
    monkeypatch.setattr(batch, "hold_slots", lambda b, what, stack: held.append(what) or real(b, what, stack))
    git(repo, "checkout", "-q", "-b", "card/d", "main")
    commit(repo, {"docs/guide.md": "how\n", "README.md": "read me\n"}, "docs")
    git(repo, "checkout", "-q", "main")
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    assert batch.run_batch(config, batch_args(repo, "14=card/d")) == 0
    assert "round 1's checks take no test slot, since the batch changes only docs" in capsys.readouterr().out
    assert not [what for what in held if what.startswith("round 1's checks")], held
    args = batch_args(repo, "11=card/a")
    args.name = "b2"
    assert batch.run_batch(config, args) == 0
    assert "round 1's checks" in held and "take no test slot" not in capsys.readouterr().out


def test_the_reviewer_leaves_the_checks_running_beside_it_to_colony(repo, config):
    """Regression (puffin-calendar batches console-fixes-3 and -8): reviewers read `checks-<r>.log` while it still
    ran, reported a test as unrun that then passed, and wrote a Checks section that contradicted the one Colony
    appends with the round's real result."""
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    prompt = batch.reviewer_prompt(b, 1, "card/a", None, "- none found")
    assert "The round's checks run beside you, and their log may still be running when you read it." in prompt
    assert "write no section on the checks, and never count a test as unrun, missing or failing from that log" in prompt
    assert "- No section on the round's checks: Colony appends their result." in prompt


def test_the_reviewer_reads_a_bug_cards_report_first_and_counts_a_fix_never_seen_failing(repo, config, monkeypatch):
    """A bug card's fix went through seven attempts, each declared done without the bug seen failing first: the
    reviewer reads the reporter's words before the diff, and counts a bug card whose reproduction verdict is not
    `reproduced and fixed` as an open problem. Trial c-bunch-1: the reviewer judged four ordinary cards bug cards by
    itself and asked each for a verdict its builder was never told to record, a whole extra round. Colony is the one
    judge now (cards.is_bug): the card list marks the bug card with its verdict, and the card whose title merely holds
    the word "fix" carries no mark, so the reviewer asks it for none."""
    from colony import checks

    issues = {11: {"title": "builder-1: fix: the week never drafts", "body": "Reproduce: pytest -k week: fails"},
              12: {"title": "builder-2: the notice needs a fix for its missing word", "body": "Folders: docs/"}}
    monkeypatch.setattr(checks, "card_issue", lambda config, card: issues[card])
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "12=card/b"))
    prompt = batch.reviewer_prompt(b, 1, "card/a", None, "- none found")
    assert "#11 (`card/a`; bug card, reproduction: no reproduction recorded: no `colony check reproduce` run), " \
           "#12 (`card/b`)" in prompt
    assert "Colony alone marks the bug cards above with their reproduction verdicts. On a bug card, read its " \
           "`Report:` line, the reporter's own words, before the diff and the done-when list" in prompt
    assert "unless its verdict says `reproduced and fixed`, count one open problem naming that verdict" in prompt
    assert "Ask no other card for a reproduction; a bug-like one earns at most a line in your final reply, outside " \
           "N." in prompt
    assert len(cli.package_file("prompts", "reviewer.md").split()) <= 645  # no longer than in 0.20.0


@pytest.mark.parametrize("table, related, says", [
    ({"b.txt": "tests/test_b.py"}, "pytest {tests}", "is a table of checks and their stop-case tests"),
    ({"b.txt": []}, "pytest {tests}", "each with one test or more"),
    ({"b.txt": ["tests/test_b.py"]}, "", "needs [checks] related"),
])
def test_stop_cases_that_cant_run_are_refused_naming_the_key(config, table, related, says):
    config["gate"]["stop_cases"] = table
    config["checks"] = {**config.get("checks", {}), "related": related}
    with pytest.raises(SystemExit, match=re.escape(says)):
        batch.check_settings(config)


def test_a_fixers_own_running_command_counts_as_work_until_it_ends(tmp_path):
    """Regression (bench, batch ops-passkeys): a fixer waiting on its own check, with no output for 5 minutes, was
    stopped as silent while the check still ran."""
    started = {"type": "system", "subtype": "task_started", "task_id": "bg1", "tool_use_id": "t1"}
    ended = {"type": "system", "subtype": "task_notification", "task_id": "bg1", "status": "completed"}
    script = f"echo '{json.dumps(started)}'; sleep 1.5; echo '{json.dumps(ended)}'; sleep 30"
    proc = batch.portable.start_group(["sh", "-c", script], stdout=subprocess.PIPE, text=True)
    clock, log = time.monotonic(), tmp_path / "fixer.jsonl"

    def moved() -> bool:  # until its first line, the shell is still starting, which a loaded computer makes slow
        return not log.exists() or "task_started" not in log.read_text()

    stream, how = batch.watch_agent(proc, log, 0.3, moved)
    assert how == "stalled" and time.monotonic() - clock > 1.5 and '"task_notification"' in stream
    running: set[str] = set()
    call = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Bash"}]}}
    batch.track_commands(json.dumps(call), running)
    assert running == {"call:t2"}  # a command in the foreground, until its result
    batch.track_commands(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t2", "content": "Command running in background with ID: bg2"}]}}),
        running)
    batch.track_commands(json.dumps({**started, "task_id": "bg2"}), running)
    assert running == {"task:bg2"}
    batch.track_commands(json.dumps({"type": "system", "subtype": "background_tasks_changed", "tasks": []}), running)
    assert running == set()
    batch.track_commands("not json", running)


def test_a_fixer_runs_only_the_fast_check_of_its_findings_areas_whatever_the_gate_runs(repo, config):
    """Regression (bench, batch ops-passkeys): a fixer was told to run every area's full checks, `agent_checks.py all
    --keep-going`, because one finding's file was in no area and the gate ran the full checks."""
    with_areas(config)
    config["project"].update(fast_check="fast {areas}", checks="suite {areas}")
    config["gate"]["check"] = "full"
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    items = [Finding("web/page.tsx", 3, "wrong"), Finding("tools/x.sh", 0, "wrong too")]
    prompt = batch.fixer_prompt(b, 1, items, repo, "fix")
    assert "Run `fast web` in the foreground" in prompt and "`suite" not in prompt and "fast all" not in prompt
    assert "Run `fast all`" in batch.fixer_prompt(b, 1, [Finding("tools/x.sh", 0, "wrong")], repo, "fix")


def test_4370_a_fixers_check_names_every_area_its_cards_change_touches(repo, config):
    """Regression, card #4370: batch first-read-total-4299's fixers ran their check for `web` alone, the area of their
    findings, while the card's change also touched the backend, and Puffin's fast check refuses a run that leaves out
    an area the change touches, so every round failed and three fixes never merged."""
    with_areas(config)
    config["project"].update(fast_check="fast {areas}")
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    git(repo, "checkout", "-q", "card/a")  # a change to gen/api.json, in api, and the fixer's own commit in web
    commit(repo, {"web/page.tsx": "fixed\n"}, "fix")
    items = [Finding("web/page.tsx", 3, "wrong")]
    assert "Run `fast all` in the foreground" in batch.fixer_prompt(b, 1, items, repo, "fix")  # web and api: all
    assert batch.fixer_check(b, items, repo) == "fast all"
    assert batch.fixer_check(b, items) == "fast web"  # with no checkout, its findings' areas alone


def test_the_fixer_and_reviewer_prompts_carry_the_retro_lessons(repo, config):
    """Regression (puffin-calendar batches console-fixes-3, 2026-12-04-onboarding-redesign-2, 2026-12-03-why-here-2
    and 2026-12-03-site-discovery-2976): a fixer changed code for a note the review didn't count, a fixer spent
    turns on a browser check its worktree couldn't run, a reviewer's suggested fix went against the card, and a
    reviewer left a stale docs line to a later docs commit that never came."""
    config["gate"]["walk"] = True
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    fixer = batch.fixer_prompt(b, 1, [Finding("a.txt", 1, "wrong")], repo, "fix")
    assert "Change code only for these findings, the ones the review counted." in fixer
    assert "name it in your final reply as a possible card for the lead" in fixer
    assert "starts `question for the lead:`" in fixer
    assert "start no stack or browser, and say in one line that the walk covers it" in fixer and "390×844" not in fixer
    b.screens, b.walks, b.state["rounds"] = "away", "once", [{"walk": "pass"}]  # walks once: no later round walks
    assert "390×844" in batch.fixer_prompt(b, 2, [Finding("a.txt", 1, "wrong")], repo, "fix")
    b.screens, b.state["rounds"] = "later", []  # screen checks `later`: no round walks
    assert "390×844" in batch.fixer_prompt(b, 2, [Finding("a.txt", 1, "wrong")], repo, "fix")
    config["gate"]["walk"] = False
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    assert "390×844" in batch.fixer_prompt(b, 1, [Finding("a.txt", 1, "wrong")], repo, "fix")
    reviewer = batch.reviewer_prompt(b, 1, "card/a", None, "- none found")
    assert "Each finding's smallest fix keeps the card's text and its done-when list." in reviewer
    assert "start the finding with `question for the lead:`" in reviewer
    assert "The round's fixers fix the notes too." in reviewer
    assert re.search(r"\{\w+\}", fixer + reviewer) is None


def test_a_fixer_that_keeps_committing_is_never_counted_silent(tmp_path):
    log = tmp_path / "fixer.jsonl"
    proc = subprocess.Popen(["sh", "-c", "sleep 1.5; echo done"], stdout=subprocess.PIPE, text=True)
    asked = []
    assert batch.watch_agent(proc, log, 0.2, lambda: asked.append(1) or True) == ("done\n", "done")
    assert asked  # silent past 0.2 s, it went on only on its new commits
    proc = batch.portable.start_group(["sh", "-c", "sleep 30"], stdout=subprocess.PIPE, text=True)
    started = time.monotonic()
    assert batch.watch_agent(proc, log, 0.5, lambda: False) == ("", "stalled")
    assert time.monotonic() - started < 10


def test_a_generated_only_conflict_installs_the_worktree_and_the_regens_folder_before_regen(repo, config,
                                                                                            monkeypatch):
    config["project"].update(install="npm ci", regen="cd api && true && node ../tools/gen/generate.mjs")
    b = batch.Batch(config, "b1", {}, "main", repo, ("one", ""))
    git(repo, "worktree", "add", "-q", "-b", b.branch, str(b.wt), "main")
    (b.wt / "api").mkdir()
    for name, text in (("package.json", "{}"), ("package-lock.json", "{}"), ("generate.mjs", "")):
        (b.wt / "tools" / "gen").mkdir(parents=True, exist_ok=True)
        (b.wt / "tools" / "gen" / name).write_text(text)
    ran = []
    monkeypatch.setattr(b, "shell", lambda step, cmd, cwd: ran.append((step, cmd, Path(cwd))))
    batch.merge_into_batch(b, "card/a")
    batch.merge_into_batch(b, "card/b")  # both change gen/api.json: a conflict in generated paths alone
    assert ran == [("install", "npm ci", b.wt),
                   ("install tools/gen", "npm ci --no-audit --no-fund", b.wt / "tools" / "gen"),
                   ("regen", config["project"]["regen"], b.wt)]
    assert batch.regen_folders(b.wt, "node tools/gen/generate.mjs") == ["tools/gen"]
    assert batch.regen_folders(b.wt, "cd tools/gen && node generate.mjs") == ["tools/gen"]


def test_a_conflict_outside_generated_paths_stops_the_batch(repo, config, stubs, capsys):
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "13=card/c")) == 1
    assert "merging card/c conflicts outside the generated paths: a.txt" in capsys.readouterr().out
    assert not stubs["claude"].exists()
    stopped = git(repo, "rev-parse", "demo/batch-b1")
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1
    assert "already exists; pick another --name" in capsys.readouterr().out
    assert git(repo, "rev-parse", "demo/batch-b1") == stopped


def test_a_rounds_fixers_make_their_worktrees_one_at_a_time(repo, config, monkeypatch):
    """Regression (puffin-colony CI on PR #284, ubuntu 3.13): a round's fixers made their worktrees at once, and git
    failed one with "failed to read .git/worktrees/<name>/commondir", the folder of a worktree another add was still
    making."""
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    batch.assemble(b)
    head = git(b.wt, "rev-parse", "HEAD")
    running, most, real = [0], [0], batch._git

    def slow_git(cwd, *args, check=True):
        if args[:2] != ("worktree", "add"):
            return real(cwd, *args, check=check)
        running[0] += 1
        most[0] = max(most[0], running[0])
        time.sleep(0.05)  # long enough for another thread's add to start beside this one
        try:
            return real(cwd, *args, check=check)
        finally:
            running[0] -= 1

    monkeypatch.setattr(batch, "_git", slow_git)
    cards = [str(n) for n in range(20, 26)]
    with futures.ThreadPoolExecutor(max_workers=len(cards)) as pool:
        made = list(pool.map(lambda card: batch.add_worktree(b.root, b.fix_names(card, 1)[1], "-q", "-b",
                                                             b.fix_names(card, 1)[0], start=head), cards))
    assert made == [None] * len(cards)
    assert most[0] == 1
    assert all((b.fix_names(card, 1)[1] / "a.txt").exists() for card in cards)


def test_a_fixer_that_commits_nothing_stops_the_batch_only_after_the_other_fixes_merge(repo, config, monkeypatch):
    """Regression (puffin-calendar batch 2026-12-04-student-2-grades-mail): a fixer that committed nothing stopped
    the batch before the other fixers' branches merged, so a fix made in round 3 and again in round 5 was dropped
    both times, and later rounds reported a finding that already had a fix."""
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "12=card/b", "13=card/a"))
    batch.assemble(b)
    b.state["rounds"] = [{"round": 1}]
    head = git(b.wt, "rev-parse", "HEAD")

    def fix_card(b, r, card, items, head):
        if card == "12":
            raise batch.Stop(f"the fixer for #{card} in round {r} committed nothing")
        branch, path = b.fix_names(card, r)
        batch.add_worktree(b.root, path, "-q", "-b", branch, start=head)  # as fix_card makes it, beside the others
        commit(path, {f"{card}.txt" if card == "13" else "a.txt": "fixed\n"}, "fix")
        return branch, path, ""

    monkeypatch.setattr(batch, "fix_card", fix_card)
    monkeypatch.setattr(batch, "owner_of", lambda path, cards, wt, start: {"a.txt": "11", "c.txt": "13"}.get(path, "12"))
    monkeypatch.setattr(batch, "hold_to_stop_cases",  # #13's fix loosens a check: held, so it merges nothing
                        lambda b, r, card, head, path: {"why": "a stop case fails", "checks": {}, "log": "x.log"}
                        if card == "13" else None)
    monkeypatch.setattr(batch, "stop_cases_text", lambda checks: "")
    with pytest.raises(batch.Stop, match=r"^the fixer for #12 in round 1 committed nothing; the fixes for #11 merged "
                                         r"into the batch first, so `--resume` goes on with them$"):
        batch.fix_round(b, 1, [Finding("a.txt", 1, "wrong"), Finding("b.txt", 1, "wrong too"),
                               Finding("c.txt", 1, "wrong three")])
    assert not (b.wt / "13.txt").exists()
    assert (b.wt / "a.txt").read_text() == "fixed\n" and git(b.wt, "rev-parse", "HEAD") != head


def test_557_a_finding_that_survives_a_fix_goes_to_the_next_fixer_with_its_attempts_and_stops_after_two(
        repo, config, monkeypatch):
    """Regression (puffin-colony#557, batch student-autofill-review): one review finding went through 5 fix rounds,
    each a fresh fixer that knew nothing of the fixes before it, and the batch never stopped to ask why."""
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    batch.assemble(b)
    told = []

    def fix_card(b, r, card, items, head):
        told.append(batch.earlier_text(b, card, items))
        branch, path = b.fix_names(card, r)
        batch.add_worktree(b.root, path, "-q", "-b", branch, start=head)
        commit(path, {"a.txt": f"try {r}\n"}, f"fix: try {r}")
        return branch, path, ""

    monkeypatch.setattr(batch, "fix_card", fix_card)
    monkeypatch.setattr(batch, "owner_of", lambda path, cards, wt, start: "11")
    monkeypatch.setattr(batch, "hold_to_stop_cases", lambda b, r, card, head, path: None)
    b.state["rounds"] = [{"round": 1}]
    batch.fix_round(b, 1, [Finding("a.txt", 3, "the total is wrong", "review")])
    assert told == [""]  # a first fix has nothing before it
    b.state["rounds"].append({"round": 2})
    batch.fix_round(b, 2, [Finding("a.txt", 4, "the total is still off by one", "review")])  # worded anew
    assert "## Earlier fixes that did not hold" in told[1]
    assert 'round 1\'s fixer was told "the total is wrong" and committed "fix: try 1"' in told[1]
    b.state["rounds"].append({"round": 3})
    with pytest.raises(batch.Stop, match=r"^the total is off survived 2 fixes on #11 \(rounds 1, 2\)"):
        batch.fix_round(b, 3, [Finding("a.txt", 4, "the total is off", "review")])
    assert len(told) == 2  # no third fixer ran
    config["gate"]["fix_rounds"] = 3
    b.state["rounds"][-1] = {"round": 3}
    batch.fix_round(b, 3, [Finding("a.txt", 4, "the total is off", "review")])  # [gate] fix_rounds allows a third
    assert "round 2's fixer" in told[2]


def test_a_stopped_batch_goes_on_with_resume_in_its_worktree_keeping_its_rounds(repo, config, stubs, capsys,
                                                                                monkeypatch):
    """Regression (bench trace, rank 1): a stopped batch could only run again as a new full batch, assembling,
    checking, reviewing and walking every card once more."""
    monkeypatch.setenv("COLONY_STUB_MODE", "lazy")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    out = capsys.readouterr().out
    assert "the fixer for #12 in round 1 committed nothing" in out
    assert "`colony batch --resume --name b1` with the same cards" in out
    wt = Path(config["project"]["worktrees"]) / "demo-batch-b1"
    stopped_head = git(wt, "rev-parse", "HEAD")
    state_file = wt / ".colony" / "reports" / "b1" / "state.json"
    stopped = json.loads(state_file.read_text())  # a host replied "can't run here" before the stop (#3929)
    state_file.write_text(json.dumps({**stopped, "cant_run": {"box": {"backend": "it has no check_env_file"}}}))
    git(repo, "checkout", "-q", "card/b")  # the card's builder fixes the cause on its branch
    commit(repo, {"b.txt": "b2\n"}, "fix the card")
    git(repo, "checkout", "-q", "main")
    monkeypatch.delenv("COLONY_STUB_MODE")
    assert batch.run_batch(config, Namespace(**{**vars(batch_args(repo, "11=card/a", "12=card/b")), "resume": True})) == 0
    out = capsys.readouterr().out
    assert "goes on after its 1 recorded rounds, with the cards' new commits" in out and "done in round 2" in out
    assert git(wt, "merge-base", "--is-ancestor", stopped_head, "HEAD") == ""  # the same branch, built on
    assert (wt / "b.txt").read_text() == "b2\n"
    state = json.loads(state_file.read_text())
    assert [x["round"] for x in state["rounds"]] == [1, 2] and state["result"] == "done" and state["running"] == {}
    assert "cant_run" not in state  # the resume follows a fix, so the host is asked again, as `--on box` needs
    assert stubs["claude"].read_text().count("You are the fresh batch reviewer") == 2  # round 1 never ran again


def owned(monkeypatch, alive):
    """A batch whose lead is pat-lead on a private repo, with each card's builder live while `alive` says; returns the
    start lines the batch sends the builders."""
    from colony import private, transport

    monkeypatch.setattr(wait, "lead_name", lambda config, args=None: "pat-lead")
    monkeypatch.setattr(private, "is_public", lambda config: False)
    monkeypatch.setattr(batch, "owner_alive", lambda b, name: alive(name))
    monkeypatch.setattr(batch, "OWNER_POLL", 0)
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line, card)) or 9)
    return sent


def test_a_rounds_findings_go_back_to_the_cards_own_builder_and_no_fixer_starts(repo, config, stubs, capsys,
                                                                                monkeypatch):
    """colony.md section 4: 43% of closed cards needed a fixer after the builder's done, each a cold session that
    read the card again, in 2.29 rounds on average. The builder that owns the card fixes its findings with its whole
    context, and the round merges its pushed branch."""
    sent = owned(monkeypatch, lambda name: True)

    def done(b, card, since):  # the builder fixes the card on its branch, then posts done
        git(repo, "checkout", "-q", "card/b")
        commit(repo, {"b.txt": "b2\n"}, "fix the review's findings")
        git(repo, "checkout", "-q", "main")
        return "done, card/b pushed, fast check: passed"

    monkeypatch.setattr(batch, "owner_done", done)
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "round 1's 3 findings for #12 went back to card, its builder" in out and "done in round 2" in out
    assert "You are a fast builder" not in stubs["claude"].read_text()  # no fixer session
    [(to, line, card)] = sent
    assert (to, card) == ("card", 12) and line.startswith("for card: start: batch b1 round 1 left 3 findings on your "
                                                          "branch: fix them with your whole context")
    assert "(from pat-lead)" in line and "colony-attachment" in line and "`b.txt:1` line 1 is wrong" in line
    wt = Path(config["project"]["worktrees"]) / "demo-batch-b1"
    assert (wt / "b.txt").read_text() == "b2\n"
    state = json.loads((wt / ".colony" / "reports" / "b1" / "state.json").read_text())
    assert state["rounds"][0]["tries"]["12"]["commits"] == ["fix the review's findings"]


def test_the_owner_path_nudges_a_builder_whose_wait_stopped_and_looks_for_its_done_line_every_15_seconds(
        repo, config, stubs, capsys, monkeypatch):
    """Trial c-bunch-1: each owner follow-up took 2 or 3 whole minutes, since the batch looked for the builder's done
    line once a minute (18 s late on average, up to 36 s), and a builder whose wait had stopped would read its findings
    only when something woke it. The batch now looks every 15 s, a builder's own wait's pace, asks whether the builder
    still runs only once a minute, and nudges a builder with no wait running on this computer."""
    from colony import nudge

    assert batch.OWNER_POLL == wait.INTERVAL == 15
    looks, nudged = [], []
    sent = owned(monkeypatch, lambda name: looks.append(name) or True)
    monkeypatch.setattr(nudge, "idle", lambda config, name: True)
    monkeypatch.setattr(nudge, "here", lambda config, name: True)
    monkeypatch.setattr(nudge, "nudge", lambda config, name, card=None: nudged.append((name, card)) or (True, "sent"))
    answers = iter(["", "", "done"])

    def done(b, card, since):
        if (said := next(answers)) == "done":
            git(repo, "checkout", "-q", "card/b")
            commit(repo, {"b.txt": "b2\n"}, "fix the review's findings")
            git(repo, "checkout", "-q", "main")
        return said

    monkeypatch.setattr(batch, "owner_done", done)
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    assert len(sent) == 1 and nudged == [("card", 12)]
    assert "card's wait isn't running, so it was nudged: sent" in capsys.readouterr().out
    assert looks.count("card") == 2  # once as the round starts (owners), once in the three looks for its done line


@pytest.mark.parametrize("shared, write_at, slept", [(True, 3, 3), (True, None, 15), (False, 3, 15)])
def test_a_round_looks_for_its_builders_done_line_as_soon_as_this_computer_writes_to_github(monkeypatch, shared,
                                                                                           write_at, slept):
    """Trial c-bunchb-1: the builder's done line came 49 s after the request, and the batch saw it 13 s later, at
    its next 15-second look. A write from this computer, as the done line is, now ends the pause at the next second's
    look; with no write, or without the computer's shared reads, the pause is OWNER_POLL as before, and the pause
    itself asks GitHub nothing."""
    from types import SimpleNamespace

    monkeypatch.setattr(wait, "GH_SHARED", shared)
    clock = [1000.0]

    def sleep(seconds):
        clock[0] += seconds
        if write_at is not None and clock[0] - 1000.0 == write_at:
            wait.gh_wrote()

    monkeypatch.setattr(batch.time, "time", lambda: clock[0])
    monkeypatch.setattr(batch.time, "sleep", sleep)
    monkeypatch.setattr(wait, "gh", lambda *args, **kwargs: pytest.fail("the pause reads nothing from GitHub"))
    batch.owner_pause(SimpleNamespace(stopping=False))
    assert clock[0] - 1000.0 == slept


REPRO_FINDING = Finding("", 0, "#12 is a bug card and its reproduction says no reproduction recorded: no `colony "
                                "check reproduce` run")


def test_a_fixer_that_records_the_reproduction_its_findings_asked_for_needs_no_commit(repo, config, monkeypatch,
                                                                                     capsys):
    """Relay pass, 2026-12-17: round 1's only finding on a bug card was "no reproduction recorded". The fixer recorded
    it with `colony check reproduce`, which commits nothing, and the batch stopped with no pull request. A finding
    that asks for evidence is settled by the evidence: the round reads the verdict again, by the rule the reviewer is
    given, and stops for a fixer that committed nothing only while a finding that needs code is still open."""
    b = batch.Batch.from_args(config, batch_args(repo, "12=card/b"))
    batch.assemble(b)
    b.state["rounds"] = [{"round": 1}]
    head = git(b.wt, "rev-parse", "HEAD")
    monkeypatch.setattr(batch, "run_agent", lambda *args, **kwargs: None)  # a fixer that commits nothing
    verdict = ["reproduced and fixed: failed at 1111111, passes at 2222222, `pytest -k week`"]
    monkeypatch.setattr(checks, "card_reproduction", lambda config, root, n, ref: verdict[0])
    branch, path, failing = batch.fix_card(b, 1, "12", [REPRO_FINDING], head)
    assert (branch, failing) == ("demo/fix-b1-12-r1", "")
    assert "committed nothing, and needed no commit: the reproduction its findings asked for is recorded now" in \
        capsys.readouterr().out
    batch.merge_into_batch(b, branch)  # an empty fix merges as nothing
    assert git(b.wt, "rev-parse", "HEAD") == head
    git(b.root, "worktree", "remove", "--force", str(path))
    git(b.root, "branch", "-D", branch)
    with pytest.raises(batch.Stop, match="committed nothing"):  # a finding that needs code is still open
        batch.fix_card(b, 1, "12", [REPRO_FINDING, Finding("b.txt", 1, "line 1 is wrong")], head)
    git(b.root, "worktree", "remove", "--force", str(path))
    git(b.root, "branch", "-D", branch)
    verdict[0] = "no reproduction recorded: no `colony check reproduce` run"
    with pytest.raises(batch.Stop, match="committed nothing"):  # the records don't show it yet
        batch.fix_card(b, 1, "12", [REPRO_FINDING], head)


def test_an_owner_that_answers_with_the_reproduction_asked_for_ends_the_wait_with_no_new_commit(
        repo, config, monkeypatch, capsys):
    """The owner path likewise: a done line naming the request with no new commit was a retry that waited on, up to
    45 minutes, though the reproduction asked for was recorded. Once every finding of the request asked for evidence
    the records now show, the wait ends, with nothing new to merge."""
    b = batch.Batch.from_args(config, batch_args(repo, "12=card/b"))
    batch.assemble(b)
    b.state["rounds"] = [{"round": 1}]
    head = git(b.wt, "rev-parse", "HEAD")
    owned(monkeypatch, lambda name: True)
    b.lead = "pat-lead"
    monkeypatch.setattr(batch, "owner_done", lambda b, card, since: "done, card/b pushed (from card)")
    monkeypatch.setattr(checks, "card_reproduction", lambda config, root, n, ref: "reproduced and fixed: failed at 1")
    ref, path, failing = batch.owner_fix(b, 1, "12", [REPRO_FINDING], head, "card")
    assert failing == "" and git(path, "rev-parse", "HEAD") == git(repo, "rev-parse", "card/b")
    assert "answered fix-b1-r1-12-card-" in capsys.readouterr().out
    request = next(iter(b.state["owner_requests"].values()))
    assert request["status"] == "answered"


def test_a_builder_that_finds_nothing_to_fix_ends_the_wait_at_once(repo, config, monkeypatch, capsys):
    """c-bunchb-1: a builder asked about a finding already fixed found nothing to do and could only ask its lead,
    while the round waited 45 minutes for a new commit. Its done line naming the request with `nothing to fix: already
    fixed at <commit>` now ends the wait, and the next round's review judges the finding again; the request tells
    the builder that form."""
    b = batch.Batch.from_args(config, batch_args(repo, "12=card/b"))
    batch.assemble(b)
    b.state["rounds"] = [{"round": 1}]
    head = git(b.wt, "rev-parse", "HEAD")
    sent = owned(monkeypatch, lambda name: True)
    b.lead = "pat-lead"
    monkeypatch.setattr(batch, "owner_done", lambda b, card, since: "done fix-…, nothing to fix: already fixed at 8c06eed")
    started = time.time()
    ref, path, failing = batch.owner_fix(b, 1, "12", [Finding("b.txt", 1, "line 1 is wrong")], head, "card")
    assert time.time() - started < 30 and failing == ""
    assert git(path, "rev-parse", "HEAD") == git(repo, "rev-parse", "card/b")  # nothing new to merge
    assert "with nothing to fix and no new commit, so the round ends its wait: the next round's review judges" in \
        capsys.readouterr().out
    assert "nothing to fix: already fixed at <commit>" in sent[0][1]
    request = next(iter(b.state["owner_requests"].values()))
    assert request["status"] == "answered" and request["said"] == "nothing to fix"


def test_a_card_whose_builder_is_gone_gets_a_fixer_as_before(repo, config, stubs, capsys, monkeypatch):
    looks = iter([True, False])  # live when the round starts, gone at its first look
    owned(monkeypatch, lambda name: next(looks, False))
    monkeypatch.setattr(batch, "owner_done", lambda b, card, since: "")
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "card is gone, so a fixer takes #12's findings" in out and "done in round 2" in out
    assert stubs["claude"].read_text().count("You are a fast builder") == 1


def test_fixes_fixers_keeps_a_fresh_fixer_per_card_and_a_wrong_value_is_refused(repo, config, stubs, capsys,
                                                                               monkeypatch):
    sent = owned(monkeypatch, lambda name: True)
    config["gate"]["fixes"] = "fixers"
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    assert sent == [] and stubs["claude"].read_text().count("You are a fast builder") == 1
    for key, value in (("fixes", "builders"), ("owner_fix_minutes", 0)):
        with pytest.raises(SystemExit, match=f"\\[gate\\] {key} is"):
            batch.check_settings({**config, "gate": {**config["gate"], key: value}})
    assert batch.owner_name("origin/builder-2/41") == "builder-2" and batch.owner_name("main") == ""


def test_resume_refuses_a_batch_that_is_not_there_or_already_ended(repo, config, stubs, capsys, monkeypatch):
    args = Namespace(**{**vars(batch_args(repo, "11=card/a")), "resume": True})
    assert batch.run_batch(config, args) == 1
    assert "there is no stopped batch b1 to go on with" in capsys.readouterr().out
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    capsys.readouterr()
    assert batch.run_batch(config, args) == 1
    assert "the batch already ended (done)" in capsys.readouterr().out


def test_a_refused_resume_leaves_the_batchs_state_and_reports_as_they_were(repo, config, stubs, capsys, monkeypatch):
    """Regression (puffin-ai/puffin-colony#337): a resume of a batch that had ended wrote this run's empty state over
    its state.json, so its cards read "no batch started", and the next resume took its "stopped:" result as one to go
    on with."""
    from colony import improve

    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    before = {name: (reports / name).read_text() for name in ("state.json", "result.md")}
    args = Namespace(**{**vars(batch_args(repo, "11=card/a")), "resume": True})
    for _ in range(2):  # the second resume is refused for the same reason as the first
        assert batch.run_batch(config, args) == 1
        out = capsys.readouterr().out
        # a refusal is no stop, which the playbook tells the lead to make a card of and resume
        assert "colony batch b1: --resume refused: the batch already ended (done)" in out and "stopped:" not in out
    assert {name: (reports / name).read_text() for name in before} == before
    assert improve.batch_step(config, 11) == "waiting for the person's merge"


def test_a_batch_that_stops_or_is_signalled_leaves_no_step_marked_running(repo, config, stubs, monkeypatch):
    """Regression (bench trace, rank 7): a stopped batch's state.json kept its steps as running, so status and the
    trace counted them running for hours."""
    def stopping_gate(b, r, last=False):
        b.running(f"checks-r{r}", True)
        raise batch.Stop("the checks' host went away")

    monkeypatch.setattr(batch, "gate", stopping_gate)
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1
    state_file = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "state.json"
    state = json.loads(state_file.read_text())
    assert state["running"] == {} and state["result"].startswith("stopped: the checks' host went away")
    b = batch.Batch(config, "b1", {"11": "card/a"}, "main", repo, ("one", ""))
    b.running("review-r2", True)
    monkeypatch.setattr(batch.os, "_exit", lambda code: (_ for _ in ()).throw(SystemExit(code)))
    restore = batch.stop_on_signal(b)
    try:
        with pytest.raises(SystemExit):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
    finally:
        restore()
    state = json.loads(state_file.read_text())
    assert state["running"] == {} and state["result"] == "stopped: by SIGTERM"


def test_colony_stop_clears_the_running_steps_of_a_batch_whose_process_ended(config, tmp_path):
    ended = subprocess.Popen(["true"])
    ended.wait()
    folders = {}
    for name, pid in (("gone", ended.pid), ("old", None), ("live", os.getpid())):
        folders[name] = Path(config["project"]["worktrees"]) / f"demo-batch-{name}" / ".colony" / "reports" / name
        folders[name].mkdir(parents=True)
        (folders[name] / "state.json").write_text(json.dumps({"running": {"checks-r1": "09:00"}, "rounds": [],
                                                              **({"pid": pid} if pid else {})}))
    assert batch.clear_stale_running(config) == ["gone", "old"]
    for name in ("gone", "old"):
        state = json.loads((folders[name] / "state.json").read_text())
        assert state["running"] == {} and state["result"] == "stopped: its process ended"
    assert json.loads((folders["live"] / "state.json").read_text())["running"] == {"checks-r1": "09:00"}


# Colony 0.2: the reviewer's risk list, the card stats in the PR body, and the agents' account


def behind_origin(repo):
    """Publish card/a with one more commit than the local card/a has; return the local and origin commits."""
    git(repo, "checkout", "-q", "card/a")
    old = git(repo, "rev-parse", "HEAD")
    commit(repo, {"a.txt": "a2\n"}, "fixed on origin")
    git(repo, "push", "-q", "origin", "card/a")
    new = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "update-ref", "refs/heads/card/a", old)
    return old, new


def test_a_card_whose_local_branch_is_behind_origin_merges_origins_tip_and_says_so(repo, config, capsys):
    old, new = behind_origin(repo)
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    batch.assemble(b)
    assert b.cards == {"11": "origin/card/a"}
    assert git(b.wt, "merge-base", "--is-ancestor", new, "HEAD") == ""
    out = capsys.readouterr().out
    assert f"card #11's local card/a at {old[:10]} is behind origin; it merges origin/card/a at {new[:10]}" in out


def test_a_card_whose_local_and_origin_branches_diverged_stops_naming_both_commits(repo, config):
    _, new = behind_origin(repo)
    git(repo, "checkout", "-q", "card/a")
    commit(repo, {"b.txt": "local only\n"}, "local only")
    local = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    with pytest.raises(batch.Stop, match=f"local card/a at {local[:10]} and origin/card/a at {new[:10]} have "
                                         "diverged"):
        batch.assemble(b)


def test_a_card_named_as_origin_branch_merges_origins_tip(repo, config):
    _, new = behind_origin(repo)
    b = batch.Batch.from_args(config, batch_args(repo, "11=origin/card/a"))
    batch.assemble(b)
    assert b.cards == {"11": "origin/card/a"}
    assert git(b.wt, "merge-base", "--is-ancestor", new, "HEAD") == ""


def test_a_card_whose_done_line_says_its_fast_check_failed_is_refused_naming_the_card_the_line_and_the_step(
        repo, config, stubs, monkeypatch):
    failed = "fast check: failed for backend, exit 1: 2 failed, 40 passed in 9s"
    card_comments(monkeypatch, {"11": ["for pat-lead: done, builder-1/11 pushed, fast check: passed: 41 passed "
                                       "(from builder-1)"],
                                "12": [f"for pat-lead: done, builder-2/12 pushed, {failed} (from builder-2)"]})
    with pytest.raises(cli.ColonyError) as refused:
        batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b"))
    said = str(refused.value)
    assert "card #12's fast check failed" in said and failed in said and "#11" not in said
    assert "its builder reruns `colony fast-check` on the card's branch and posts a new done line" in said
    assert not Path(config["project"]["worktrees"], "demo-batch-b1").exists() and not stubs["claude"].exists()


def test_a_code_card_whose_fast_check_did_not_run_is_refused_and_a_later_passing_done_line_clears_it(
        repo, config, stubs, monkeypatch):
    skipped = "fast check: not run for backend, its output only says NOT RUN: NOT RUN backend (no test runner)"
    lines = {"12": [f"**for pat-lead: done, builder-2/12 pushed, {skipped} (from builder-2)**"]}
    card_comments(monkeypatch, lines)
    with pytest.raises(cli.ColonyError, match=r"card #12's fast check did not run, as its done line says: "
                                              r"\"done, builder-2/12 pushed, fast check: not run for backend"):
        batch.run_batch(config, batch_args(repo, "12=card/b"))
    lines["12"].append("for pat-lead: done, builder-2/12 pushed, fast check: passed for backend: 3 passed "
                       "(from builder-2)")
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0


def test_a_card_whose_helper_could_not_run_its_fast_check_goes_in_on_a_pass_recorded_here_at_its_commit(
        repo, config, stubs, monkeypatch, tmp_path, capsys):
    """#4112: builder-77 on Windows could not install the backend, whose lockfile installs only on Linux and macOS,
    so its lead ran the fast check at the same commit on Macs-Laptop. Only a pass at the very commit counts."""
    from colony import checks, presence

    monkeypatch.setattr(checks, "HOME", tmp_path / "colony-home")
    monkeypatch.setenv(presence.COMPUTER_ENV, "Macs-Laptop")
    skipped = "fast check: not run for backend, its output only says NOT RUN: NOT RUN backend (the lockfile)"
    card_comments(monkeypatch, {"12": [f"for pat-lead: done, builder-2/12 pushed, {skipped} (from builder-2)"]})
    sha = git(repo, "rev-parse", "card/b")
    tree = git(repo, "rev-parse", "card/b^{tree}")

    def ran(key, result, commit=sha, at=0.0, kind="fast"):
        checks.record(checks.colony_home(config), key, {"result": result, "kind": kind, "label": "fast check",
                                                         "commit": commit, "tree": tree, "at": at or time.time()})

    ran("other", "pass", commit=git(repo, "rev-parse", "card/a"))  # another commit clears nothing
    ran("batch", "pass", kind="checks")  # nor does a batch's own check
    with pytest.raises(cli.ColonyError, match=r"card #12's fast check did not run"):
        batch.run_batch(config, batch_args(repo, "12=card/b"))
    ran("lead", "pass", at=time.time() - 60)
    ran("again", "fail")  # the newest run at the commit decides
    with pytest.raises(cli.ColonyError, match=r"card #12's fast check did not run"):
        batch.run_batch(config, batch_args(repo, "12=card/b"))
    ran("again", "pass")
    capsys.readouterr()
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    assert (f"card #12's done line says its fast check did not run, and a fast check passed at its commit "
            f"{sha[:10]} on Macs-Laptop, so it goes in") in capsys.readouterr().out


def test_a_docs_only_card_whose_fast_check_touched_no_check_area_goes_in(repo, config, stubs, monkeypatch):
    card_comments(monkeypatch, {"11": ["for pat-lead: done, builder-1/11 pushed, fast check: not run, the change "
                                       "touches no check area (from builder-1)"]})
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0


def test_the_reviewer_reads_the_batch_risk_list_first(repo, config):
    git(repo, "checkout", "-q", "-b", "card/d", "main")
    commit(repo, {"auth/session.py": "TOKEN_TTL = 30\n", "a.txt": "d\n"}, "sessions")
    git(repo, "push", "-q", "origin", "main")
    b = batch.Batch.from_args(config, batch_args(repo, "14=card/d"))
    b.wt = repo
    prompt = batch.reviewer_prompt(b, 1, "card/d", None, batch.risk_list(b, "card/d"))
    rest = prompt.split("Read these places first.", 1)[1]
    assert "- auth: auth/session.py" in rest.split("Check the batch", 1)[0]
    assert re.search(r"\{\w+\}", prompt) is None
    assert batch.risk_list(b, "main") == "- none found"


# Card 2768: batch 2026-12-02-gradescope's reviews carried untrue docstrings as notes nothing fixed. The gate census
# then found docs findings were 49% of round 1's open count, driving rounds that only reworded comments.
def test_a_docstring_the_batch_made_untrue_is_a_docs_note_outside_the_open_count(repo, config):
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    b.wt = repo
    prompt = batch.reviewer_prompt(b, 1, "card/a", None, "- none found")
    checklist = prompt.split("Check the batch against each item of this checklist:", 1)[1].split("The rules are", 1)[0]
    assert checklist.strip().splitlines()[-1] == f"{len(config['gate']['rubric'])}. {config['gate']['rubric'][-1]}"
    assert "made untrue is a docs note" in prompt and "`## Docs notes`" in prompt
    report = ("open: 1\n1. bugs: 1\n2. tests: 0\n\n## New findings\n\n"
              "colony/models.py:12 — the total is off by one — bugs — add one\n\n## Docs notes\n\n"
              "colony/models.py:135 — the `version` docstring still says Canvas's update stamp — say it holds a stamp\n"
              "\n## Checks\n\n- Round 1: `true` pass\n")
    counted, notes = batch.split_notes(report)
    assert batch.parse_open(counted) == 1 and "## Checks" in counted
    assert [f.line for f in batch.parse_findings(counted)] == [12]
    assert [f.line for f in batch.parse_findings(notes)] == [135]
    assert batch.split_notes("open: 0\n") == ("open: 0\n", "")


def test_a_docs_only_review_opens_the_pull_request_listing_its_notes(repo, config, stubs, capsys, monkeypatch):
    """A review whose only findings are wording says `open: 0`: the round passes, and the pull request lists the notes."""
    def review(b, role, prompt, cwd, step, report, parse, **kwargs):
        report.write_text("open: 0\n- bugs: 0\n\n## Docs notes\n\nb.txt:1 — the comment says b, the line says b1 — "
                          "say b1\n")
        return {}

    monkeypatch.setattr(batch, "run_agent", review)
    monkeypatch.setattr(batch, "walk_skip", lambda settings, rounds, changed, screens=None: "no walk here")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert "done in round 1" in capsys.readouterr().out
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    body = (reports / "pr.md").read_text()
    assert "## Docs notes\nWording the last review found untrue, outside its open count:\n" in body
    assert "- `b.txt:1` — the comment says b, the line says b1 — say b1" in body
    assert (reports / "result.md").read_text().startswith("result: done")


def test_the_fixers_of_a_round_with_counted_findings_fix_its_docs_notes_too(repo, config, monkeypatch):
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    b.state["rounds"] = [{"round": 1, "notes": [["b.txt", 1, "the comment is untrue", "docs"]]}]
    handed = []
    monkeypatch.setattr(batch, "fix_round", lambda b, r, findings: handed.append(findings) or
                        (_ for _ in ()).throw(batch.Stop("enough")))
    monkeypatch.setattr(batch, "resume", lambda b: None)
    monkeypatch.setattr(batch, "gate", lambda b, r, last=False: [Finding("a.txt", 2, "the sum is wrong", "review")])
    monkeypatch.setattr(batch, "send_back", lambda b, r, findings: None)
    monkeypatch.setattr(batch, "commit_reports", lambda b, result: None)
    b.resume = True
    assert batch.run_rounds(b) == 1
    assert handed == [[Finding("a.txt", 2, "the sum is wrong", "review"), Finding("b.txt", 1, "the comment is untrue",
                                                                                  "docs")]]
    b.state["rounds"].append({"round": 2})
    assert batch.round_notes(b) == []  # the next review lists the notes still untrue


def test_a_risk_list_git_cant_read_never_stops_the_review(repo, config):
    config["project"]["base"] = "gone"
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    b.wt = repo
    assert batch.risk_list(b, "card/a").startswith("- the risk list could not be read (the base origin/gone names no")


def test_card_stats_that_cant_be_read_leave_a_line_in_the_pr_body(repo, config, monkeypatch):
    from colony import cycle

    def unreadable(*args, **kwargs):
        raise cli.ColonyError("gh issue view failed: HTTP 502\nmore detail")

    monkeypatch.setattr(cycle, "stats_table", unreadable)
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    assert batch.card_stats(b) == "The card stats could not be read: gh issue view failed: HTTP 502."


def test_the_agents_run_on_account_else_on_the_persons_first_account_with_room(repo, config, tmp_path):
    config["accounts"]["admin"] = {"config_dir": str(tmp_path / "admin"), "person": "pat"}
    for folder in ("admin", "account"):
        (tmp_path / folder).mkdir()
    assert batch.Batch.from_args(config, batch_args(repo, "11=card/a")).account[0] == "one"
    config["people"] = {**config.get("people", {}), "pat": {"accounts": ["admin", "one"]}}
    assert batch.Batch.from_args(config, batch_args(repo, "11=card/a")).account == ("admin", str(tmp_path / "admin"))
    args = batch_args(repo, "11=card/a")
    args.account = "one"
    assert batch.Batch.from_args(config, args).account[0] == "one"


# Tidy at the end of every batch, the PR body's closing keywords, and hack mode's demo review


def test_every_batch_that_runs_ends_with_tidy_whether_it_opens_its_pr_or_stops(repo, config, stubs, capsys,
                                                                              monkeypatch):
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    monkeypatch.setenv("COLONY_STUB_MODE", "lazy")
    args = batch_args(repo, "11=card/a", "12=card/b")
    args.name = "b2"
    assert batch.run_batch(config, args) == 1
    assert batch.run_batch(config, batch_args(repo, "11=card/a", dry_run=True)) == 0
    assert stubs["tidy"].read_text() == "b1\nb2\n"  # a dry run runs nothing, tidy included
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert body.startswith("result: done\n") and "\n\n## Cards\n- Closes #11, from `card/a`\n- Closes #12, from `card/b`\n" in body


def test_the_pr_lists_tests_a_commit_names_as_removed_or_weakened_and_added_skip_marks(repo, config, stubs):
    """Regression (puffin-calendar batches console-fixes-3 and 2026-12-03-routine-weeks): "Removed tests" listed only
    deleted test files, so a test a commit cut or loosened, and named on a `Removed-tests:` or `Weakened-tests:` line,
    never reached the pull request the person merges, which said "None."."""
    commit(repo, {"tests/test_old.py": "def test_old(): pass\n", "tests/test_keep.py": "def test_keep(): pass\n"},
           "tests")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "card/d")
    commit(repo, {"tests/test_keep.py": "def test_keep(): assert 2 <= 3\n", "tests/login.spec.ts": "xit('later')\n"},
           "loosen\n\nRemoved-tests: none\nWeakened-tests: test_keep, its bound is now <= 3")
    commit(repo, {"a.txt": "d\n"}, "cut\n\nRemoved-tests: test_roles_page in roles.spec.mts")
    git(repo, "rm", "-q", "tests/test_old.py")
    git(repo, "commit", "-qm", "drop the old test")
    git(repo, "checkout", "-q", "main")
    assert batch.run_batch(config, batch_args(repo, "14=card/d")) == 0
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    section = body.split("## Removed and weakened tests\n")[1].split("\n\n")[0].splitlines()
    loosen, cut = git(repo, "log", "-2", "--format=%h", "card/d~1").splitlines()[::-1]
    assert section == ["- `tests/test_old.py`, deleted",
                       f"- test_keep, its bound is now <= 3 (Weakened-tests in {loosen})",
                       f"- test_roles_page in roles.spec.mts (Removed-tests in {cut})",
                       "- `tests/login.spec.ts` adds the skip mark `xit(`"], body


def test_a_card_named_by_keep_open_is_referenced_not_closed_and_a_stray_one_is_refused(repo, config, stubs):
    """Regression (puffin-calendar batches console-fixes-11 and -12): every card was written as `Closes #N`, so the
    merge twice closed a card whose done-when only a run on the base after the merge could show."""
    args = batch_args(repo, "11=card/a", "12=card/b")
    args.keep_open = ["#12"]
    assert batch.run_batch(config, args) == 0
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert ("\n\n## Cards\n- Closes #11, from `card/a`\n- Refs #12, from `card/b`: it stays open, since "
            "a run after the merge decides it\n") in body
    assert cards.finishing([{"body": body, "state": "MERGED"}]).keys() == {11}  # tidy closes #11 alone
    args = batch_args(repo, "11=card/a")
    args.keep_open = ["13"]
    with pytest.raises(SystemExit, match="--keep-open 13: the batch carries no card #13; its cards are #11"):
        batch.Batch.from_args(config, args)


def test_tidy_at_the_end_runs_colony_tidy_on_the_repo_in_the_background_and_a_failure_never_changes_the_batch(
        repo, config, capsys, monkeypatch, tmp_path):
    """Trial c-bunch-1: tidy's closes, board reads and branch deletes held `colony batch` 13 s past its pull request,
    so the lead heard of it 13 s late. Tidy now starts in the background and the batch returns."""
    monkeypatch.setenv("HOME", str(tmp_path))  # its state file goes to a home of its own, never the real ~/.colony
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    started = []
    monkeypatch.setattr(portable, "start_group", lambda cmd, **kwargs: started.append((cmd, kwargs)))
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    batch.tidy_at_end(b)
    [(cmd, kwargs)] = started
    assert cmd[1:] == ["-m", "colony", "tidy"] and kwargs["cwd"] == str(repo)
    assert kwargs["stdout"].name == str(batch.tidy_log(b)) and kwargs["stdin"] == subprocess.DEVNULL
    assert f"colony tidy runs in the background; its report goes to {batch.tidy_log(b)}" in capsys.readouterr().out

    def broken(cmd, **kwargs):
        raise OSError("no python")

    monkeypatch.setattr(portable, "start_group", broken)
    batch.tidy_at_end(b)
    assert "colony batch b1: tidy did not run: no python" in capsys.readouterr().out


HACK_TOML = '''
[project]
mode = "hack"
name = "demo"
repo = "example/demo"
base = "main"
worktrees = "{wt}"
checks = "false"
fast_check = "true"
[accounts.one]
config_dir = "{account}"
person = "pat"
[roles]
{roles}
[messages]
board = 12
'''


@pytest.fixture
def hack_config(tmp_path):
    """A hack mode colony.toml, with its board issue, #12."""
    roles = "\n".join(f'{role} = {{ model = "m-{role}", effort = "low" }}' for role in cli.ROLES)
    path = tmp_path / "hack.toml"
    path.write_text(HACK_TOML.format(wt=(tmp_path / "wt").as_posix(), account=(tmp_path / "account").as_posix(), roles=roles))
    return cli.load_config(path)


def demo_args(repo, dry_run=False):
    """The args the parser makes for `colony batch --review --name demo`, with no --card."""
    return Namespace(name="demo", card=None, from_branch=None, dry_run=dry_run, repo=str(repo), review=True)


def test_hack_review_with_no_cards_reviews_the_demo_build_and_posts_one_line_on_the_board(repo, hack_config, stubs,
                                                                                        capsys):
    head = git(repo, "rev-parse", "origin/main")
    assert batch.run_batch(hack_config, demo_args(repo)) == 0
    claude = stubs["claude"].read_text()
    assert claude.count("You are the fresh batch reviewer") == 1 and "fast builder" not in claude  # no fixers
    origin = repo.parent / "origin.git"
    report = git(origin, "show", "demo/batch-demo:.colony/reports/demo/review-1.md")
    assert report.startswith("open: 3")
    assert git(origin, "rev-parse", "main") == head  # the base never moves
    link = "https://github.com/example/demo/blob/demo/batch-demo/.colony/reports/demo/review-1.md"
    line = f"[pat's Claude] @all demo build {head[:7]} reviewed: open: 3, fast check pass, report: {link} (from pat-lead)"
    gh = stubs["gh"].read_text().splitlines()
    # One read of the board's comment count, so a long board moves first (tidy.keep_board), then one line, and no
    # pull request.
    assert gh == ["api", "repos/example/demo/issues/12", "issue", "comment", "12", "--repo", "example/demo", "--body",
                  line]
    checks = (Path(hack_config["project"]["worktrees"]) / "demo-batch-demo" / ".colony" / "reports" / "demo" /
              "checks-1.md").read_text()
    assert "`true` exited 0" in checks  # the fast check, not the full checks
    assert stubs["tidy"].read_text() == "demo\n"
    assert f"open 3. {link}" in capsys.readouterr().out


def test_the_demo_reviewer_reads_the_whole_build_and_its_dry_run_runs_nothing(repo, hack_config, stubs, capsys):
    assert batch.run_batch(hack_config, demo_args(repo, dry_run=True)) == 0
    out = capsys.readouterr().out
    assert not stubs["claude"].exists() and not stubs["gh"].exists()
    for expected in ("one fresh reviewer", "no fixers", f"diff {batch.EMPTY_TREE} HEAD", "the demo build, origin/main",
                     "@all <the open count>", "--- reviewer"):
        assert expected in out, expected
    assert re.search(r"\{\w+\}", out) is None


def test_no_cards_is_the_demo_review_only_in_hack_mode_with_review(repo, config, hack_config):
    with pytest.raises(SystemExit, match="at least one --card"):
        batch.Batch.from_args(config, demo_args(repo))
    args = demo_args(repo)
    args.review = False
    with pytest.raises(SystemExit, match="--review alone reviews the demo build"):
        batch.Batch.from_args(hack_config, args)


def test_a_round_after_a_passing_walk_walks_only_when_a_screen_file_changes():
    settings = {"walk": True, "walk_paths": ["web/"]}
    passed = [{"walk": "pass"}]
    assert not batch.walk_skip(settings, [], ["web/lib/words.ts"])
    assert batch.walk_skip(settings, passed, ["web/lib/words.ts", "api/app.py"])
    assert not batch.walk_skip(settings, passed, ["web/lib/words.ts", "web/panel.tsx"])
    assert not batch.walk_skip(settings, [{"walk": "fail"}], ["api/app.py"])
    assert batch.walk_skip({"walk": False}, [], ["web/panel.tsx"])


def test_a_round_walks_when_its_change_touches_walk_paths_and_every_round_walks_when_they_are_empty():
    settings = {"walk": True, "walk_paths": ["web/", "*.css"]}
    assert batch.walk_skip(settings, [], ["web/panel.tsx", "api/app.py"]) == ""  # a needed walk
    assert batch.walk_skip(settings, [], ["theme.css"]) == ""
    assert batch.walk_skip(settings, [], ["api/app.py", "README.md"]) == \
        "this change touches none of [gate] walk_paths (web/, *.css)"
    assert batch.walk_skip(settings, [{"walk": "pass"}], ["web/lib/words.ts"]) == \
        "a walk passed, and this change touches no screen file (.tsx, .css) under [gate] walk_paths (web/, *.css)"
    for unset in ({"walk": True}, {"walk": True, "walk_paths": []}):  # the default: every round walks, as before
        assert batch.walk_skip(unset, [], ["api/app.py"]) == "" and batch.walk_skip(unset, [], ["README.md"]) == ""


def test_once_walks_one_time_after_a_pass_and_walks_again_while_a_failed_walk_is_open():
    """Review of 0.20.0: `once` skipped the walk after a failed one, the failure fell out of the round's findings and
    the batch merged. `once` limits how often the browser runs for screens that have not failed, nothing more."""
    settings = {"walk": True, "walk_paths": ["web/"]}
    assert batch.walk_skip(settings, [], ["web/panel.tsx"], "once") == ""
    assert batch.walk_skip(settings, [{"walk": "pass"}], ["web/panel.tsx"], "once") == \
        "screen checks are once (`colony checks`), and an earlier round's walk passed"
    assert batch.walk_skip(settings, [{"walk": "fail"}], ["web/panel.tsx"], "once") == ""
    assert batch.walk_skip(settings, [{"walk": "skipped"}, {"walk": "fail"}], ["web/panel.tsx"], "once") == ""
    skipped = {"walk": "skipped", "walk_skip": batch.LATER_SKIP}
    assert batch.walk_skip(settings, [{"walk": "fail"}, skipped], ["api/app.py"], "once") == ""  # still open
    assert batch.walk_skip(settings, [{"walk": "fail", "walk_override": "pass, by the person"}], ["web/panel.tsx"],
                           "once").startswith("screen checks are once")


def test_a_skipped_round_resolves_no_failed_walk_under_any_rule():
    """No skip rule clears a failure: after pass, fail, then a skipped round, a change with no screen file walks."""
    settings = {"walk": True, "walk_paths": ["web/"]}
    rounds = [{"walk": "pass"}, {"walk": "fail"}, {"walk": "skipped", "walk_skip": batch.LATER_SKIP}]
    assert batch.open_walk_failure(rounds) is rounds[1]
    for screens in ("here", "once", "loop"):
        assert batch.walk_skip(settings, rounds, ["api/app.py"], screens) == ""
    assert batch.walk_skip(settings, rounds, ["api/app.py"], "later") == batch.LATER_SKIP
    assert batch.open_walk_failure([*rounds, {"walk": "pass"}]) is None
    assert batch.open_walk_failure([*rounds[:2], {"walk": "skipped", "walk_override": "pass, by the person"}]) is None


def test_each_walk_skip_reason_names_the_rule_that_gave_it():
    settings = {"walk": True, "walk_paths": ["web/"]}
    reasons = {"walk-off": batch.walk_skip({"walk": False}, [], ["web/a.tsx"]),
               "fast": batch.walk_skip({"walk": False, "walk_off": batch.FAST_WALK_OFF}, [], ["web/a.tsx"]),
               "tiny": batch.walk_skip({"walk": False, "walk_off": batch.TINY_WALK_OFF}, [], ["web/a.tsx"]),
               "later": batch.walk_skip(settings, [], ["web/a.tsx"], "later"),
               "once": batch.walk_skip(settings, [{"walk": "pass"}], ["web/a.tsx"], "once"),
               "no-screen-file": batch.walk_skip(settings, [{"walk": "pass"}], ["web/a.ts"]),
               "walk-paths": batch.walk_skip(settings, [], ["api/a.py"])}
    assert {rule: batch.skip_rule(reason) for rule, reason in reasons.items()} == {rule: rule for rule in reasons}
    assert batch.skip_rule("no walk here") == "other"
    assert batch.walk_word({"walk": "skipped", "walk_skip": reasons["walk-paths"]}, full=False) == "skipped (walk-paths)"
    assert batch.walk_word({"walk": "skipped"}) == "skipped"  # a round from before 0.20 keeps no reason


def test_loop_walks_again_after_each_failed_walk_until_one_passes():
    settings = {"walk": True, "walk_paths": ["web/"]}
    assert not batch.walk_skip(settings, [{"walk": "fail"}], ["api/app.py"], "loop")
    assert not batch.walk_skip(settings, [{"walk": "fail"}, {"walk": "fail"}], ["api/app.py"], "loop")
    assert batch.walk_skip(settings, [{"walk": "fail"}, {"walk": "pass"}], ["api/app.py"], "loop")


def test_a_batch_whose_cards_change_no_walk_path_skips_the_walk_and_says_so(repo, config, stubs, capsys):
    assert config["gate"]["walk"] and config["gate"]["walk_paths"] == ["web/"]  # the cards change a.txt and b.txt
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "colony batch b1: round 1 skips the walk: this change touches none of [gate] walk_paths (web/)" in out
    assert "round 2 skips the walk: this change touches none of [gate] walk_paths (web/)" in out
    assert "walker" not in stubs["claude"].read_text().lower()
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert "| 1 | 3 | skipped (walk-paths) |" in body
    result = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "result.md")
    for r, left in ((1, 3), (2, 0)):  # the tracked report keeps each round's rule and reason, which bench reads too
        assert (f"- Round {r}: open {left}, walk skipped, checks pass; walk skipped by rule walk-paths: this change "
                "touches none of [gate] walk_paths (web/)\n") in result.read_text()


class Clock:
    """A clock for person_walk whose sleep moves time on, calling `then` at each sleep."""

    def __init__(self, then=lambda: None):
        self.now, self.then = 1000.0, then

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.then()


GUIDE_READY = "guide: ready http://localhost:3000/calendar\n- opened /calendar\n- signed in as the test account\nstop: none\n"


def waiting_batch(repo, config, monkeypatch, minutes=None, lead="lead", guide=GUIDE_READY):
    """A batch whose round 1 would walk web/panel.tsx, with its lines and walker runs recorded rather than run. Its
    guide writes `guide` as its report, and its prompts and closes are kept in b.guided."""
    if minutes is not None:
        config["gate"]["walk_after_minutes"] = minutes
    b = batch.Batch(config, "b1", {}, "main", repo, ("one", ""))
    b.lead = lead
    b.reports.mkdir(parents=True)
    sent, walkers = [], []
    b.guided = []

    def agent(b, role, prompt, cwd, step, report=None, *a, **k):
        if role == "guide":
            b.guided.append(prompt)
            report.write_text(guide)
        else:
            walkers.append(role)
        return {"role": role}

    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line)))
    monkeypatch.setattr(batch, "run_agent", agent)
    monkeypatch.setattr(batch, "close_guide", lambda b, r: b.guided.append(f"closed {r}"))
    monkeypatch.setattr(batch, "_git", lambda *a, **k: "")
    monkeypatch.setattr(batch.Batch, "install", lambda self, path, here=False: None)
    return b, sent, walkers


def test_the_person_walks_first_and_their_answer_in_time_stands_in_for_the_walker(repo, config, monkeypatch):
    b, sent, walkers = waiting_batch(repo, config, monkeypatch)
    walked = Namespace(name="b1", result="fail", what=["the", "save", "button", "does", "nothing"], repo=str(repo))
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: b.reports)
    clock = Clock(lambda: clock.now > 1000 + 5 * 60 and not (b.reports / "walked-1.md").exists()
                  and batch.walked(config, walked))
    monkeypatch.setattr(batch, "time", clock)
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) is None
    assert walkers == []
    [(to, line)] = sent
    assert to == "lead" and "walk: round 1 changed web/panel.tsx" in line and "colony walked b1 pass" in line
    assert "in 30 min" in line and "batch-b1" in line
    report = (b.reports / "walk-1.md").read_text()
    assert batch.parse_walk(report) == "fail" and "the save button does nothing" in report
    assert (b.reports / "walked-1.md").exists() and not (b.reports / batch.WALKED).exists()


def test_a_repeated_walk_round_replaces_the_walked_file_an_earlier_run_kept(repo, config, monkeypatch):
    """A resumed batch repeats round 1, whose walked-1.md the run before it kept: the rename stopped the batch with
    WinError 183 on Windows, where it never overwrites. Now the new answer stands and replaces the old file."""
    b, sent, walkers = waiting_batch(repo, config, monkeypatch)
    (b.reports / "walked-1.md").write_text("walk: pass\nthe run before\n")
    walked = Namespace(name="b1", result="fail", what=["the", "save", "button", "does", "nothing"], repo=str(repo))
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: b.reports)
    answered = []
    clock = Clock(lambda: clock.now > 1000 + 5 * 60 and not answered and answered.append(batch.walked(config, walked)))
    monkeypatch.setattr(batch, "time", clock)
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) is None
    assert walkers == []
    assert "the save button does nothing" in (b.reports / "walked-1.md").read_text()
    assert not (b.reports / batch.WALKED).exists()


def test_colony_walked_walker_ends_the_wait_and_sends_the_walker_within_one_poll(repo, config, monkeypatch, capsys):
    """Card 3777: with the person away, a lead could only wait out [gate] walk_after_minutes. `colony walked <name>
    walker` ends the wait at once: the walker walks, its report is the round's, and no pass or fail is made up."""
    b, sent, walkers = waiting_batch(repo, config, monkeypatch)
    handed = Namespace(name="b1", result="walker", what=[], repo=str(repo))
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: b.reports)
    asked = []

    def lead_hands_it_over():
        if clock.now >= 1000 + 5 * 60 and not asked:
            asked.append(clock.now)
            assert batch.walked(config, handed) == 0

    clock = Clock(lead_hands_it_over)
    monkeypatch.setattr(batch, "time", clock)
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) == {"role": "walker"}
    assert walkers == ["walker"] and clock.now <= asked[0] + batch.WALK_POLL == asked[0] + 1  # a look is a file's
    [(to, line)] = sent
    assert "or `walker` to send the walker now, else it walks in 30 min" in line
    assert not (b.reports / "walk-1.md").exists()  # the walker writes the round's report, not the person's answer
    assert batch.parse_walk((b.reports / "walked-1.md").read_text()) is None
    assert "once_from" not in b.state and batch.round_screens(b) == "here"  # later rounds still ask the person
    assert "round 1's walk goes to the walker now" in capsys.readouterr().out


def test_colony_walked_walker_takes_no_words(config, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: tmp_path)
    assert batch.walked(config, Namespace(name="b1", result="walker", what=["looks", "fine"])) == 1
    assert not (tmp_path / batch.WALKED).exists() and "takes no words" in capsys.readouterr().out
    args = cli.build_parser().parse_args(["walked", "b1", "walker"])
    assert batch.walked(config, args) == 0
    assert (tmp_path / batch.WALKED).read_text().startswith("walk: walker\n")


@pytest.mark.parametrize("computer, full_ask, note_whole", [
    ("zerzar", True, True),
    ("a-build-runner-named-runnervm5g69j", False, True),  # CI's runner name cut the sign-in note before review
    ("a-computer-with-a-very-long-name-" * 3, False, False),  # no line could hold it whole
])
def test_a_walk_line_with_many_long_screens_and_a_browser_note_still_fits_one_line(repo, config, monkeypatch,
                                                                                   computer, full_ask, note_whole):
    """Card 3777: the walk line's third answer made it longer, and one over MAX_LINE is never posted. The screens are
    cut first, then the ask is worded shorter, and the guide's sign-in note stays whole unless no line could hold it."""
    b, sent, walkers = waiting_batch(repo, config, monkeypatch, minutes=1)
    monkeypatch.setattr(batch, "time", Clock())
    where = f"the browser on {computer} waits on a sign-in at http://localhost:3000/login for the person to sign in " \
            "themselves"
    changed = [f"web/src/app/settings/notifications/very-long-screen-name-{n}/page.tsx" for n in range(5)]
    assert batch.person_walk(b, 1, changed, where) == ""
    [(to, line)] = sent
    start = line.index("walk: round 1 changed web/src/app/sett")
    end = line.index("else it walks in 1 min") + len("else it walks in 1 min")
    assert len(line[start:end]) <= wait.MAX_LINE and "`walker`" in line and "pass" in line and "fail" in line
    assert ("`walker` to send the walker now" in line) == full_ask
    assert (where in line) == note_whole
    assert line.index("…", start) < line.index("the browser on")  # the screens are cut first


def test_with_no_answer_in_walk_after_minutes_the_walker_walks(repo, config, monkeypatch, capsys):
    b, sent, walkers = waiting_batch(repo, config, monkeypatch, minutes=2)
    (b.reports / batch.WALKED).write_text("walk: pass\n")  # left before this round asked, so not its answer
    clock = Clock()
    monkeypatch.setattr(batch, "time", clock)
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) == {"role": "walker"}
    assert walkers == ["walker"] and len(sent) == 1 and clock.now >= 1000 + 2 * 60
    assert "no walk from the person in 2 min, so the walker walks" in capsys.readouterr().out


@pytest.mark.parametrize("minutes,lead,dry", [(0, "lead", False), (None, "", False), (None, "lead", True)])
def test_zero_minutes_no_lead_or_a_dry_run_walks_at_once_and_asks_no_one(repo, config, monkeypatch, minutes, lead, dry):
    b, sent, walkers = waiting_batch(repo, config, monkeypatch, minutes=minutes, lead=lead)
    b.dry = dry
    monkeypatch.setattr(batch, "time", Clock(lambda: pytest.fail("the round waited")))
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) == {"role": "walker"}
    assert sent == [] and walkers == ["walker"]


@pytest.mark.parametrize("walks", ["once", "loop"])
def test_away_once_and_loop_send_the_walker_at_once_and_ask_no_one(repo, config, monkeypatch, walks):
    b, sent, walkers = waiting_batch(repo, config, monkeypatch)
    b.screens, b.walks = "away", walks
    monkeypatch.setattr(batch, "time", Clock(lambda: pytest.fail("the round waited")))
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) == {"role": "walker"}
    assert sent == [] and walkers == ["walker"] and batch.round_screens(b) == walks
    settings = {"walk": True, "walk_paths": ["web/"]}
    assert batch.walk_skip(settings, [{"walk": "fail"}], ["web/panel.tsx"], batch.round_screens(b)) == ""
    walked_again = batch.walk_skip(settings, [{"walk": "pass"}], ["web/panel.tsx"], batch.round_screens(b))
    assert (walked_again == "") == (walks == "loop")


def test_here_asks_no_one_for_a_round_that_changes_no_screen(repo, config, monkeypatch):
    """Card 4031: a batch that changes no screen never pings the person. A round that walks again after a failed walk
    with no screen file changed walks with the walker and asks no one."""
    config["gate"]["walk_paths"] = ["web/"]
    b, sent, walkers = waiting_batch(repo, config, monkeypatch)
    monkeypatch.setattr(batch, "time", Clock(lambda: pytest.fail("the round waited")))
    assert batch.walk_round(b, 2, "abc", ["api/app.py"]) == {"role": "walker"}
    assert sent == [] and walkers == ["walker"] and b.guided == []


def away_batch(repo, config, monkeypatch, who="here", walks="once", away=("away", "loop"), typed=0.0, quiet=None):
    """A batch whose person's screen checks are `who` and `walks`, with `away` as their away mode, `quiet` as their
    quiet hours, and their last typed prompt at `typed`."""
    from colony import profile, recover

    monkeypatch.setattr(profile, "screen_checks", lambda config, person=None, root=None: (who, walks))
    monkeypatch.setattr(profile, "away_mode", lambda config, person=None, root=None: away)
    monkeypatch.setattr(profile, "quiet_hours", lambda config, person=None, root=None: quiet)
    monkeypatch.setattr(recover, "last_typed", lambda config, person="": typed)
    config["gate"]["walk_after_minutes"] = 30
    return batch.Batch(config, "b1", {}, "main", repo, ("one", ""))


NOON = datetime(2026, 12, 7, 12, 0).timestamp()


@pytest.mark.parametrize("typed, quiet, away, expected", [
    (0.0, None, ("away", "loop"), ("here", "once")),  # no prompt typed yet: here
    (NOON - 10 * 60, None, ("away", "loop"), ("here", "once")),  # typed 10 min ago, under walk_after_minutes
    (NOON - 40 * 60, None, ("away", "loop"), ("away", "loop")),  # 40 min ago: the away mode, away loop by default
    (NOON - 40 * 60, None, ("later", "loop"), ("later", "loop")),
    (NOON - 60, ("11:00-13:00", 11 * 60, 13 * 60), ("away", "once"), ("away", "once")),  # inside quiet hours
    (NOON - 60, ("23:00-08:00", 23 * 60, 8 * 60), ("away", "loop"), ("here", "once")),  # outside them
])
def test_here_becomes_the_away_mode_while_the_person_is_away(repo, config, monkeypatch, typed, quiet, away, expected):
    """Card 4031: while the person is away, by their quiet hours or by no prompt typed in a lead or orchestrator
    session on this computer for [gate] walk_after_minutes, `here` follows their away mode and asks no one."""
    b = away_batch(repo, config, monkeypatch, typed=typed, quiet=quiet, away=away)
    who, walks, why = batch.screen_mode(b, NOON)
    assert (who, walks) == expected
    assert ("counts as away" in why) == (expected[0] != "here")
    if typed == NOON - 40 * 60:
        assert "last typed in a lead or orchestrator session on this computer 40 min ago" in why
    if quiet and expected[0] != "here":
        assert "inside their quiet hours, 11:00-13:00" in why


@pytest.mark.parametrize("who, walks", [("later", "loop"), ("away", "once"), ("away", "loop")])
def test_screen_checks_other_than_here_stay_as_the_person_set_them_while_away(repo, config, monkeypatch, who, walks):
    b = away_batch(repo, config, monkeypatch, who=who, walks=walks, typed=NOON - 600 * 60)
    assert batch.screen_mode(b, NOON)[:2] == (who, walks)


def test_later_walks_nothing_and_keeps_each_screen_until_colony_walked_even_after_the_batch(repo, config, monkeypatch,
                                                                                           capsys):
    """Card 4031: with screen checks `later`, a round that would walk walks nothing and asks no one: each changed
    screen waits in one later list, with its batch, its pull request and how to walk it, which `colony checks`
    shows, until `colony walked <batch> pass|fail` takes the batch's screens off it."""
    config["gate"].update(walk=True, walk_paths=["web/"])
    config["walk"] = {"screens": {"/calendar": ["web/calendar/"], "/settings": ["web/settings/"]}}
    settings = config["gate"]
    assert batch.walk_skip(settings, [], ["web/calendar/page.tsx"], "later") == batch.LATER_SKIP
    assert batch.walk_skip(settings, [], ["api/app.py"], "later").startswith("this change touches none")
    b = batch.Batch(config, "b1", {}, "main", repo, ("one", ""))
    b.screens = "later"
    assert batch.round_screens(b) == "later"
    assert batch.later_add(b, 1, ["web/calendar/page.tsx", "web/settings/page.tsx"]) == ["/calendar", "/settings"]
    batch.later_add(b, 2, ["web/calendar/page.tsx"])  # a screen waits once per batch
    other = batch.Batch(config, "b2", {}, "main", repo, ("one", ""))
    batch.later_add(other, 1, ["web/settings/page.tsx"])
    lines = batch.later_lines(config)
    assert lines[0] == "Screens waiting for you: 3"
    assert lines[1].startswith(f"- /calendar, batch b1, branch {b.branch}, its pull request not open yet: walk it ")
    assert lines[1].endswith("then `colony walked b1 pass` or `fail \"<what>\"`")
    assert "the walk" not in batch.later_opened(other, "https://github.com/o/r/pull/9")
    assert batch.later_opened(b, "https://github.com/o/r/pull/8") == \
        "its 2 changed screens wait in the later list for the person's walk"
    assert "- /settings, batch b1, https://github.com/o/r/pull/8: walk it there" in batch.later_lines(config)[2]
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: None)  # the batch has ended
    assert batch.walked(config, Namespace(name="b1", result="pass", what=[])) == 0
    assert "batch b1's 2 screens are off the later list" in capsys.readouterr().out
    assert batch.walked(config, Namespace(name="b2", result="fail", what=["the", "list", "is", "empty"])) == 0
    assert 'make a card of what failed: "the list is empty"' in capsys.readouterr().out
    assert batch.later_lines(config) == ["Screens waiting for you: none"]
    assert batch.walked(config, Namespace(name="b1", result="pass", what=[])) == 1  # nothing left to clear


def test_later_after_a_failed_walk_keeps_the_screens_that_walk_covered(repo, config):
    """PR 401's review: a `later` round after a failed walk walks nothing, so its later list holds the screens the
    failed walk covered, even when the round's own change feeds no screen."""
    config["gate"].update(walk=True, walk_paths=["web/"])
    config["walk"] = {"screens": {"/calendar": ["web/calendar/"], "/settings": ["web/settings/"]}}
    rounds = [{"walk": "fail", "screens": ["/calendar"]}]
    assert batch.walk_skip(config["gate"], rounds, ["api/x.py"], "later") == batch.LATER_SKIP
    assert batch.round_walk_screens(config, rounds, ["api/x.py"]) == ["/calendar"]
    assert batch.round_walk_screens(config, rounds, ["web/settings/page.tsx"]) == ["/calendar", "/settings"]
    assert batch.round_walk_screens(config, [{"walk": "pass", "screens": ["/calendar"]}], ["api/x.py"]) == []
    b = batch.Batch(config, "b1", {}, "main", repo, ("one", ""))
    b.state["rounds"] = rounds
    assert batch.later_add(b, 2, ["api/x.py"]) == ["/calendar"]
    assert batch.later_lines(config)[1].startswith("- /calendar, batch b1, ")


def test_here_guides_with_a_test_account_stops_at_a_real_sign_in_and_the_persons_answer_stands_in(
        repo, config, monkeypatch):
    config["walk"] = {"browser": "agent-browser"}
    b, sent, walkers = waiting_batch(repo, config, monkeypatch,
                                     guide="guide: sign-in http://localhost:3000/login\n- opened /calendar\nstop: none\n")
    walked = Namespace(name="b1", result="pass", what=[], repo=str(repo))
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: b.reports)
    clock = Clock(lambda: not (b.reports / "walked-1.md").exists() and batch.walked(config, walked))
    monkeypatch.setattr(batch, "time", clock)
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) is None
    [prompt, closed] = b.guided
    assert "Sign in with a test account only" in prompt and "Never type into a real account's sign-in" in prompt
    assert "--headed --session colony-guide-b1" in prompt and str(b.reports / "guide-1.md") in prompt
    assert closed == "closed 1" and walkers == []
    [(to, line)] = sent
    assert "waits on a sign-in at http://localhost:3000/login for the person to sign in themselves" in line
    assert line.index("waits on a sign-in") < line.index("colony walked b1 pass")
    assert batch.parse_walk((b.reports / "walk-1.md").read_text()) == "pass"


def test_here_with_no_answer_falls_back_to_once_one_walker_pass_and_no_later_walk(repo, config, monkeypatch, capsys):
    b, sent, walkers = waiting_batch(repo, config, monkeypatch, minutes=2)
    monkeypatch.setattr(batch, "time", Clock())
    assert batch.round_screens(b) == "here"
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) == {"role": "walker"}
    assert walkers == ["walker"] and b.state["once_from"] == 1 and len(b.guided) == 2
    assert "is open at http://localhost:3000/calendar" in sent[0][1]
    assert "no walk from the person in 2 min, so the walker walks once" in capsys.readouterr().out
    assert batch.round_screens(b) == "once"
    settings = {"walk": True, "walk_paths": ["web/"]}
    assert batch.walk_skip(settings, [{"walk": "pass"}], ["web/panel.tsx"], batch.round_screens(b)) == \
        "screen checks are once (`colony checks`), and an earlier round's walk passed"
    assert batch.walk_skip(settings, [{"walk": "fail"}], ["web/panel.tsx"], batch.round_screens(b)) == ""


def test_a_walk_line_that_cant_be_posted_walks_at_once(repo, config, monkeypatch, capsys):
    b, sent, walkers = waiting_batch(repo, config, monkeypatch)

    def refuse(*args, **kwargs):
        raise cli.ColonyError("gh is down")

    monkeypatch.setattr(transport, "send", refuse)
    monkeypatch.setattr(batch, "time", Clock(lambda: pytest.fail("the round waited")))
    assert batch.walk_round(b, 1, "abc", ["web/panel.tsx"]) == {"role": "walker"}
    assert "the walk line was not posted, so the walker walks now: gh is down" in capsys.readouterr().out


@pytest.mark.parametrize("value", [-1, "30", True])
def test_walk_after_minutes_that_is_not_minutes_is_refused(config, value):
    config["gate"]["walk_after_minutes"] = value
    with pytest.raises(SystemExit, match="walk_after_minutes is the minutes the person has"):
        batch.check_settings(config)


def test_colony_walked_refuses_a_fail_that_says_nothing_and_a_batch_not_here(config, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: tmp_path if name == "b1" else None)
    assert batch.walked(config, Namespace(name="b1", result="fail", what=[])) == 1
    assert batch.walked(config, Namespace(name="b9", result="pass", what=[])) == 1
    assert not (tmp_path / batch.WALKED).exists()
    assert batch.walked(config, Namespace(name="b1", result="pass", what=[])) == 0
    assert batch.parse_walk((tmp_path / batch.WALKED).read_text()) == "pass"
    out = capsys.readouterr().out
    assert "a fail says what failed" in out and "no batch named b9" in out


def test_paid_checks_run_once_in_the_passing_round_inside_the_ceiling_and_the_pr_shows_the_spend(repo, config, stubs,
                                                                                               capsys):
    config["budget"]["provider_dollars"] = 5
    config["gate"]["paid_checks"] = "echo \"ceiling $COLONY_SPEND_CEILING\" > ../paid.txt; echo 'spent: $1.25'"
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    assert "done in round 2." in capsys.readouterr().out
    wt = Path(config["project"]["worktrees"])
    assert (wt / "paid.txt").read_text() == "ceiling 5.00\n"
    reports = wt / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert not (reports / "paid-checks-1.log").exists() and (reports / "paid-checks-2.log").exists()
    body = (reports / "pr.md").read_text()
    assert "## Paid checks\n- Round 2: `" in body and "pass, $1.25 spent of a $5.00 ceiling" in body
    assert "- Total: $1.25 spent by the paid checks, of the $5.00 budget" in body


def test_paid_checks_never_run_at_a_zero_budget_and_a_spend_past_the_budget_stops_the_batch(repo, config, stubs,
                                                                                           capsys):
    config["gate"]["paid_checks"] = "echo ran > ../paid.txt; echo 'spent: $2'"
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    wt = Path(config["project"]["worktrees"])
    assert not (wt / "paid.txt").exists()
    assert "None: [gate] paid_checks is unset or [budget] provider_dollars is 0, so no check that costs money ran." in (
        wt / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    config["budget"]["provider_dollars"] = 1
    args = batch_args(repo, "11=card/a", "12=card/b")
    args.name = "b2"
    capsys.readouterr()
    assert batch.run_batch(config, args) == 1
    assert "the paid checks spent $2.00, past the $1.00 budget" in capsys.readouterr().out
    assert git(repo.parent / "origin.git", "branch", "--list", "demo/batch-b2") == ""


@pytest.mark.parametrize("login, said", [
    ({"oauthAccount": {"billingType": "stripe_subscription"}},
     "The batch ran on one, a subscription seat, so its priced use is not money spent."),
    ({"primaryApiKey": "not-a-key"}, "The batch ran on one, billed at API prices, so its priced use is money spent."),
    ({}, "The batch ran on one. Priced use is money spent only on an account billed at API prices"),
])
def test_the_pr_body_labels_priced_review_use_apart_from_the_paid_checks(repo, config, stubs, login, said):
    # The second stranger trial's PR showed a review at $0.61 under Cost beside "Paid checks: ... $0.00 spent", which
    # read as two figures that disagree about what was paid.
    account = Path(config["accounts"]["one"]["config_dir"])
    account.mkdir(parents=True, exist_ok=True)
    (account / ".claude.json").write_text(json.dumps(login))
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    paid = body.split("## Paid checks\n")[1].split("\n\n")[0]
    assert paid == "None: [gate] paid_checks is unset or [budget] provider_dollars is 0, so no check that costs money ran."
    minutes = body.split("## Minutes\n")[1].split("## ")[0]
    assert "| Step | Runs | Minutes | Priced use |" in minutes and "| Cost |" not in minutes
    assert re.search(r"\| review \| \d+ \| [\d.]+ \| \$0\.[1-9]\d \|", minutes)
    assert "Priced use is each agent's model use at API prices, as Claude Code reports it." in minutes
    assert said in minutes


def test_fast_runs_the_fast_check_once_with_no_agents_and_writes_gate_fast_in_the_pr(repo, config, stubs, capsys):
    args = batch_args(repo, "11=card/a", "12=card/b")
    args.fast = True
    assert batch.run_batch(config, args) == 0
    assert "done in round 1. https://example.test/pull/1" in capsys.readouterr().out
    assert not stubs["claude"].exists()
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert body.startswith("gate: fast\n")
    assert "| 1 | skipped | skipped (fast) | pass |" in body and "- Round 1: `true` pass" in body
    assert "walk skipped by rule fast: `colony batch --fast` runs no walk" in \
        (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "result.md").read_text()
    assert config["gate"]["walk"] is True and config["gate"]["max_rounds"] == 3  # the default gate is unchanged


def test_a_tiny_card_gets_the_fast_check_and_one_cheap_reviewer_and_opens_its_own_pr(repo, config, stubs, capsys,
                                                                                       monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    config["project"]["fast_check"] = "echo quick"
    config["roles"]["reviewer"]["effort"] = "high"
    args = batch_args(repo, "13=card/c")  # one line of a.txt, and the card predicts size S
    args.tiny = True
    assert batch.run_batch(config, args) == 0
    assert "done in round 1. https://example.test/pull/1" in capsys.readouterr().out
    claude = stubs["claude"].read_text()
    assert claude.count("You are the fresh batch reviewer") == 1 and "fast builder" not in claude
    assert "walker" not in claude.lower()
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert body.startswith("gate: tiny\n") and "- Closes #13, from `card/c`" in body
    assert "- Round 1: `echo quick` pass" in body and "| 1 | 0 | skipped (tiny) | pass |" in body
    args.dry_run, args.name = True, "b2"
    assert batch.run_batch(config, args) == 0
    assert "--model m-reviewer --effort low" in capsys.readouterr().out  # the cheap reviewer


@pytest.mark.parametrize("review_seconds,checks_seconds,order", [(0, 2, "review\nchecks\n"),
                                                                 (2, 0, "checks\nreview\n")])
def test_the_review_report_ends_on_the_rounds_checks_line_whichever_finished_first(
        repo, config, stubs, tmp_path, monkeypatch, review_seconds, checks_seconds, order):
    """Regression (retro of batch 2026-12-02-gradescope): the reviewer runs beside the checks, so its report could
    not show the round's test run; the batch appends their line once both are done."""
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    order_file = tmp_path / "order.txt"
    monkeypatch.setenv("COLONY_STUB_ORDER", str(order_file))
    monkeypatch.setenv("COLONY_STUB_REVIEW_SECONDS", str(review_seconds))
    config["project"]["fast_check"] = f"sleep {checks_seconds}; echo checks >> {order_file.as_posix()}; echo quick"
    args = batch_args(repo, "13=card/c")
    args.tiny = True
    assert batch.run_batch(config, args) == 0
    assert order_file.read_text() == order
    report = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" /
              "review-1.md").read_text()
    assert report.startswith("open: 0\n")
    assert report.endswith(f"\n## Checks\n\n- Round 1: `{config['project']['fast_check']}` pass: quick\n")


def test_a_tiny_card_with_findings_stops_without_a_fixer(repo, config, stubs, capsys):
    args = batch_args(repo, "13=card/c")
    args.tiny = True
    assert batch.run_batch(config, args) == 1
    assert "the TINY path runs no fixers, and round 1 left 3 open" in capsys.readouterr().out
    assert "fast builder" not in stubs["claude"].read_text() and "pr" not in stubs["gh"].read_text().split()


def test_a_card_that_is_no_tiny_card_falls_back_to_the_ordinary_batch(repo, config, stubs, capsys):
    config["roles"]["reviewer"]["effort"] = "high"
    config["cycle"] = {"tiny_code_lines": 0}  # card/c's changed line is now over the TINY lines
    args = batch_args(repo, "13=card/c", dry_run=True)
    args.tiny = True
    assert batch.run_batch(config, args) == 0
    out = capsys.readouterr().out
    assert "#13 is no TINY card (its diff is SMALL: 2 non-test code lines, over 0), so it takes the ordinary batch" in out
    assert "fixers, in parallel" in out and "--model m-reviewer --effort high" in out
    args.card = ["13=card/c", "11=card/a"]
    with pytest.raises(SystemExit, match="--tiny takes one --card"):
        batch.Batch.from_args(config, args)


def test_fast_stops_when_the_checks_fail_and_runs_no_fixer_or_pr(repo, config, stubs, capsys):
    config["project"]["checks"] = "echo 'FAIL web lint (3s), exit 1'; exit 1"
    args = batch_args(repo, "11=card/a", "12=card/b")
    args.fast = True
    assert batch.run_batch(config, args) == 1
    assert "the fast check failed, and --fast runs no fixers: checks failed: FAIL web lint" in capsys.readouterr().out
    assert not stubs["claude"].exists() and gh_beyond_done_lines(stubs) == ""
    assert git(repo.parent / "origin.git", "branch", "--list", "demo/*") == ""
    args.dry_run, args.name = True, "b2"
    assert batch.run_batch(config, args) == 0
    plan = capsys.readouterr().out
    assert "no reviewer, walk or fixers" in plan and "--- fixer" not in plan and "--- reviewer" not in plan



# Colony 0.5: checks for the areas a change touched, timeout reruns, a narrowed walk, three rounds, and rate limits


AREAS = {"web": ["web/"], "api": ["api/", "gen/"]}

# A check log in the shape a repo's check script prints: a step's FAIL line, its failure lines indented below it
PUFFIN_LOG = """PASS ruff check (3s)
FAIL pytest (1135s), exit 1. Full log: /tmp/checks/pytest.log
  ERROR tests/features/test_stream.py::test_a_paused_card_asks_its_question
  E           Failed: Timeout (>30.0s) from pytest-timeout.
  ============================ FAILED CPU time limits ============================
  FAILED tests/unit/test_migration_line.py::test_history_reaches_its_head
PASS web check (40s)
Logs: /tmp/checks
"""


def with_areas(config, **checks):
    """The config with [checks] areas set, `{areas}` in its check command, and any other [checks] keys given."""
    config["checks"] = {"areas": dict(AREAS), "all": "all", **checks}
    return config


def test_a_change_touches_the_areas_its_paths_are_in_and_an_unknown_path_touches_every_area(config):
    with_areas(config, skip=["docs/", "*.md"])
    assert batch.areas_of(config, ["web/page.tsx"]) == ["web"]
    assert batch.areas_of(config, ["gen/api.json", "web/page.tsx"]) == ["web", "api"]
    assert batch.areas_of(config, ["docs/guide.txt", "README.md"]) == []
    assert batch.areas_of(config, ["tools/build.sh"]) == ["web", "api"]
    assert batch.areas_of({**config, "checks": {}}, ["web/page.tsx"]) == []
    cmd = "python3 tools/agent_checks.py {areas} --keep-going"
    assert batch.check_command(config, cmd, ["api"]) == "python3 tools/agent_checks.py api --keep-going"
    assert batch.check_command(config, cmd, ["api", "web"]) == "python3 tools/agent_checks.py all --keep-going"
    assert batch.check_command(config, "true", ["api"]) == "true"
    assert batch.matches("apps/web/src/a.tsx", ["apps/*/src/*.tsx"]) and not batch.matches("web2/a", ["web/"])


def test_a_round_runs_the_fast_check_for_the_areas_its_paths_touch_and_check_full_brings_the_suites_back(repo, config):
    with_areas(config)
    config["project"].update(fast_check="fast {areas}", checks="suite {areas}")
    assert config["gate"]["check"] == "fast"  # every mode's default
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    assert checks.round_plan(b, ["web/page.tsx"], batch.round_areas(b, None, ["web/page.tsx"])).cmd == "fast web"
    assert checks.round_plan(b, ["gen/api.json"], batch.round_areas(b, None, ["gen/api.json"])).cmd == "fast api"
    unnamed = checks.round_plan(b, ["tools/x.sh"], batch.round_areas(b, None, ["tools/x.sh"]))
    assert (unnamed.cmd, unnamed.areas) == ("fast all", ["web", "api"])  # no area names it: every area runs
    args = batch_args(repo, "11=card/a")
    args.fast = True  # --fast: the fast check too, once
    assert checks.round_plan(batch.Batch.from_args(config, args), ["web/page.tsx"], ["web"]).cmd == "fast web"
    config["gate"]["check"] = "full"  # the project's setting turns the whole suites back on
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    assert checks.round_plan(b, ["web/page.tsx"], ["web"]).cmd == "suite web"
    assert configs.batch_kind(b.config, False) == "checks"
    args.fast = True
    assert checks.round_plan(batch.Batch.from_args(config, args), ["web/page.tsx"], ["web"]).cmd == "fast web"


def test_a_later_round_checks_the_areas_that_failed_and_the_areas_its_fixes_touched(repo, config):
    b = batch.Batch.from_args(with_areas(config), batch_args(repo, "11=card/a"))
    assert batch.round_areas(b, None, ["web/page.tsx"]) == ["web"]
    assert batch.round_areas(b, {"failed_areas": ["api"]}, ["web/page.tsx"]) == ["web", "api"]
    assert batch.round_areas(b, {"failed_areas": []}, []) == []
    b.wt = repo
    failures = [Finding("gen/api.json", 0, "failing test gen/api.json"), Finding("", 0, "checks failed: FAIL lint")]
    assert batch.failed_areas(b, ["api"], failures[:1]) == ["api"]
    assert batch.failed_areas(b, ["web", "api"], failures[1:]) == ["web", "api"]
    assert batch.failed_areas(b, None, failures) == []
    config.pop("checks")
    assert batch.round_areas(b, None, ["web/page.tsx"]) is None


def test_the_check_output_names_its_failing_and_erroring_tests_and_the_failures_they_dont_explain():
    found = batch.parse_check_failures(PUFFIN_LOG)
    assert [batch.test_id(f) for f in found] == [
        "tests/features/test_stream.py::test_a_paused_card_asks_its_question",
        "tests/unit/test_migration_line.py::test_history_reaches_its_head"]
    tests = {batch.test_id(f) for f in found}
    assert batch.other_failures(PUFFIN_LOG, tests) == []
    assert batch.other_failures(PUFFIN_LOG + "FAIL web bundle (0s), exit 1\n", tests) == ["FAIL web bundle (0s), exit 1"]
    assert sorted(batch.other_failures("FAIL pytest (9s), exit 1\n  ERROR tests/x.py - ImportError\n", tests)) == [
        "ERROR tests/x.py - ImportError", "FAIL pytest (9s), exit 1"]
    assert batch.timing_tests(PUFFIN_LOG, sorted(tests)) == sorted(tests)
    assert batch.timing_tests(PUFFIN_LOG + "FAILED tests/y.py::test_b - AssertionError\n", ["tests/y.py::test_b"]) == []
    assert batch.timing_tests("FAILED tests/y.py::test_b\n", ["tests/y.py::test_b"]) == []


def check_run(b, r, cmd):
    """Run `cmd` as round r's background checks, the way gate starts them, and wait for them (run_checks)."""
    log = b.reports / f"checks-{r}.log"
    command, shell, env = portable.shell(cmd, None)
    with log.open("wb") as out:
        proc = subprocess.Popen(command, shell=shell, cwd=b.wt, env=env, stdout=out, stderr=subprocess.STDOUT)
    return batch.run_checks(b, r, cmd, proc, log, 0.0, "10:00")


def test_a_test_that_failed_on_a_timeout_runs_once_more_alone_and_counts_only_when_it_fails_again(repo, config,
                                                                                               tmp_path):
    (tmp_path / "log.txt").write_text(PUFFIN_LOG)
    rerun = "echo {test} >> ../reruns.txt; case {test} in *stream*) true ;; *) exit 1 ;; esac"
    b = batch.Batch.from_args(with_areas(config, rerun=rerun), batch_args(repo, "11=card/a"))
    b.wt, b.reports = repo, tmp_path / "reports"
    b.reports.mkdir()
    passed, _, failures, _ = check_run(b, 1, f"cat {(tmp_path / 'log.txt').as_posix()}; exit 1")
    assert not passed
    assert [batch.test_id(f) for f in failures] == ["tests/unit/test_migration_line.py::test_history_reaches_its_head"]
    assert (tmp_path / "reruns.txt").read_text().count("\n") == 2
    report = (b.reports / "checks-1.md").read_text()
    assert "passed alone on a rerun, so not counted: tests/features/test_stream.py::test_a_paused" in report
    assert "passed alone" in (b.reports / "checks-1.log").read_text()

    b.config["checks"]["rerun"] = "true"
    passed, _, failures, _ = check_run(b, 2, f"cat {(tmp_path / 'log.txt').as_posix()}; exit 1")
    assert passed and failures == [] and (b.reports / "checks-2.md").read_text().startswith("checks: pass")
    (tmp_path / "log.txt").write_text(PUFFIN_LOG + "FAIL web bundle (0s), exit 1. Full log: /tmp/web.log\n")
    passed, _, failures, _ = check_run(b, 3, f"cat {(tmp_path / 'log.txt').as_posix()}; exit 1")
    assert not passed and failures == [Finding("", 0, "checks failed: FAIL web bundle (0s), exit 1. Full log: /tmp/web.log")]
    assert "| rerun | 3 |" in batch.minutes_table((b.reports / "minutes.md").read_text())


VITEST_LOG = """ × src/cal/week.test.tsx > renders the week
 × src/cal/day.test.tsx > loads the day
   → Test timed out in 5000ms.
"""
MAKE_LOG = """eslint src
/repo/src/cal/day.ts
  3:7  error  'unused' is assigned a value but never used  no-unused-vars

✖ 1 problem (1 error, 0 warnings)

make: *** [lint] Error 1
vitest run
 × src/cal/day.test.tsx > loads the day
   → Test timed out in 5000ms.

 Test Files  1 failed (1)
make: *** [test] Error 1
make: Target `check' not remade because of errors.
"""


def test_a_failing_test_with_no_reason_is_never_rerun_as_a_timeout_beside_one_that_timed_out(repo, config, tmp_path):
    tests = ["src/cal/week.test.tsx", "src/cal/day.test.tsx"]
    assert batch.timing_tests(VITEST_LOG, tests) == ["src/cal/day.test.tsx"]
    assert batch.timing_tests(" FAIL  src/cal/day.test.tsx > loads the day\nError: Test timed out in 5000ms.\n",
                              tests[1:]) == tests[1:]
    (tmp_path / "log.txt").write_text(VITEST_LOG)
    b = batch.Batch.from_args(with_areas(config, rerun="echo {test} >> ../reruns.txt"), batch_args(repo, "11=card/a"))
    b.wt, b.reports = repo, tmp_path / "reports"
    b.reports.mkdir()
    passed, _, failures, _ = check_run(b, 1, f"cat {(tmp_path / 'log.txt').as_posix()}; exit 1")
    assert (tmp_path / "reruns.txt").read_text() == "src/cal/day.test.tsx\n"
    assert not passed and [batch.test_id(f) for f in failures] == ["src/cal/week.test.tsx"]


def test_a_timeout_that_passes_alone_never_clears_a_round_whose_other_steps_failed(repo, config, tmp_path):
    (tmp_path / "log.txt").write_text(MAKE_LOG)
    b = batch.Batch.from_args(with_areas(config, rerun="true"), batch_args(repo, "11=card/a"))
    b.wt, b.reports = repo, tmp_path / "reports"
    b.reports.mkdir()
    passed, _, failures, _ = check_run(b, 1, f"cat {(tmp_path / 'log.txt').as_posix()}; exit 2")
    assert "passed alone on a rerun, so not counted: src/cal/day.test.tsx" in (b.reports / "checks-1.md").read_text()
    assert not passed
    assert failures == [Finding("", 0, "checks failed: make: *** [lint] Error 1; make: *** [test] Error 1")]
    assert batch.other_failures("error: the linker failed\n", {"src/a.test.ts"}) == [
        "error: the linker failed", "the output names no failing test or step"]
    assert batch.other_failures(" FAIL  src/a.test.ts > b\nError: Test timed out in 5000ms.\n", {"src/a.test.ts"}) == []


def pyright_log(path: str) -> str:
    """A repo check script's output whose only failure is pyright's error on `path`, as Puffin's prints it."""
    return (f"PASS pytest (234s): 173 tests passed\nFAIL pyright (273s), exit 1. Full log: /tmp/pyright.log\n"
            f"    {path}:9:24 - error: Type of \"select\" is partially unknown\n  1 error, 0 warnings, 0 informations\n"
            "FAST all failed in 279s.\n")


def test_checks_that_failed_only_on_type_errors_in_untouched_files_on_a_busy_computer_run_once_more(
        repo, config, tmp_path, monkeypatch):
    from colony import capacity

    git(repo, "checkout", "-q", "card/a")  # the batch changes a.txt and gen/api.json
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    b.wt, b.reports = repo, tmp_path / "reports"
    b.reports.mkdir()
    load = {"value": 18.0}
    monkeypatch.setattr(capacity, "cores", lambda: 18)
    monkeypatch.setattr(capacity, "read_load", lambda count: load["value"])
    log = tmp_path / "log.txt"

    def run(r: int, text: str, passes_again: bool = True):
        log.write_text(text)
        again = "echo FAST all passed; exit 0" if passes_again else f"cat {log.as_posix()}; exit 1"
        return check_run(b, r, f"echo run >> ../runs-{r}.txt; if [ -f ../ran-{r} ]; then {again}; fi; "
                               f"touch ../ran-{r}; cat {log.as_posix()}; exit 1")

    passed, line, failures, _ = run(1, pyright_log(f"{repo.resolve()}/apps/backend/tests/support/student_runs.py"))
    assert passed and failures == [] and line == "FAST all passed"
    assert (tmp_path / "runs-1.txt").read_text() == "run\nrun\n"
    report = (b.reports / "checks-1.md").read_text()
    assert report.startswith("checks: pass")
    assert ("- the first run failed only on type errors in files no card changes "
            "(apps/backend/tests/support/student_runs.py), at a load of 18.0 on 18 cores, so the checks ran once "
            "more and passed") in report
    assert "=== colony: the checks once more" in (b.reports / "checks-1.log").read_text()
    assert "| rerun | 1 |" in batch.minutes_table((b.reports / "minutes.md").read_text())

    passed, _, failures, _ = run(2, pyright_log("src/other.py"), passes_again=False)
    assert not passed and (tmp_path / "runs-2.txt").read_text() == "run\nrun\n"
    assert failures == [Finding("", 0, "checks failed: FAIL pyright (273s), exit 1. Full log: /tmp/pyright.log")]
    assert "so the checks ran once more and failed again" in (b.reports / "checks-2.md").read_text()

    # No rerun: an error in a file the batch changes, a failed test beside it, or a computer under its load limit.
    for r, text in [(3, pyright_log(f"{repo}/a.txt")), (4, pyright_log("src/other.py") + "FAIL pytest (3s), exit 1\n"),
                    (5, pyright_log("src/other.py") + "FAILED tests/test_x.py::test_y - AssertionError\n")]:
        assert not run(r, text)[0] and (tmp_path / f"runs-{r}.txt").read_text() == "run\n"
    load["value"] = 17.9
    assert not run(6, pyright_log("src/other.py"))[0] and (tmp_path / "runs-6.txt").read_text() == "run\n"
    assert "once more" not in (b.reports / "checks-6.md").read_text()


def test_a_type_error_counts_as_stray_only_when_type_errors_are_the_runs_only_failures(tmp_path):
    changed = ["apps/backend/src/puffin/app.py"]
    assert batch.stray_type_errors("src/a.py:3: error: Name \"x\" is not defined\nsrc/b.ts(3,5): error TS2322: no\n",
                                   changed, tmp_path) == ["src/a.py", "src/b.ts"]
    assert batch.stray_type_errors(f"{tmp_path}/src/puffin/app.py:3:5 - error: x\n", ["src/puffin/app.py"],
                                   tmp_path) == []
    assert batch.stray_type_errors("src/puffin/app.py:3:5 - error: x\n", changed, tmp_path) == []  # from a folder
    windows = Path("C:/repo")  # pyright on Windows names a file with a lower-case drive and backslashes
    assert batch.stray_type_errors("  c:\\repo\\apps\\a.py:9:24 - error: x\n", changed, windows) == ["apps/a.py"]
    assert batch.stray_type_errors("  c:\\repo\\apps\\backend\\src\\puffin\\app.py:9:24 - error: x\n", changed,
                                   windows) == []
    assert batch.stray_type_errors("src/a.py:3: error: x\nmake: *** [types] Error 1\n", changed, tmp_path) == []
    assert batch.stray_type_errors("FAIL lint (1s), exit 1\n  bad\n" + pyright_log("src/a.py"), changed,
                                   tmp_path) == []
    assert batch.stray_type_errors("FAIL pyright (1s), exit 1\n", changed, tmp_path) == []


def test_a_batch_checks_only_the_areas_its_change_touched_and_minutes_md_shows_what_that_saved(repo, config, stubs):
    with_areas(config, skip=["*.txt"], minutes=41)
    config["project"]["checks"] = "echo {areas} >> ../areas.txt"
    config["walk"] = {"minutes": 27, "cost": 6}
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    wt = Path(config["project"]["worktrees"])
    assert (wt / "areas.txt").read_text() == "api\n"  # round 1: gen/api.json; round 2's fix touched only b.txt
    reports = wt / "demo-batch-b1" / ".colony" / "reports" / "b1"
    body = (reports / "pr.md").read_text()
    assert "- Round 1: `echo api >> ../areas.txt` pass" in body
    assert "- Round 2: skipped, the change touches no check area" in body and "| 2 | 0 | skipped (walk-paths) | skipped |" in body
    assert re.search(r"\| saved: checks \| 2 \| (8[01]\.\d|8[12]\.0) \| \$0\.00 \|", body)
    assert "| saved: walk | 2 | 54.0 | $12.00 |" in body
    state = (reports / "state.json").read_text()
    assert '"areas": [\n        "api"\n      ]' in state


def test_a_batch_round_runs_every_areas_check_for_paths_no_area_names_never_skipped(repo, config, stubs):
    """Regression (bench-9): a batch whose change was outside every check area ran no check at all."""
    with_areas(config)
    config["project"]["checks"] = "echo {areas} >> ../areas.txt"
    assert batch.areas_of(config, ["tools/build.sh"], checked=True) == []
    assert batch.outside_areas(config, ["tools/build.sh", "gen/api.json"]) == ["tools/build.sh"]
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    wt = Path(config["project"]["worktrees"])
    # a.txt and b.txt, then the fix to b.txt, by colony's run of the fixer's own check and by round 2: every area
    assert (wt / "areas.txt").read_text() == "all\nall\nall\n"
    body = (wt / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert "- Round 1: `echo all >> ../areas.txt` pass" in body
    assert "- Round 2: `echo all >> ../areas.txt` pass" in body


# The output a fast check prints for a backend card when it runs the web checks alone: nothing was checked
NOTHING_RAN = "BASE origin/main: the fork point.\nNOT RUN web: no changed file is in its folders.\nLogs: /tmp/c\n" \
              "FAST web passed in 0s.\n"


def test_a_check_whose_output_only_says_not_run_ran_nothing():
    assert batch.ran_nothing(NOTHING_RAN)
    assert not batch.ran_nothing(PUFFIN_LOG)
    assert not batch.ran_nothing("NOT RUN backend tests: no test file matches.\nPASS web lint (3s)\n")
    assert not batch.ran_nothing("NOT RUN e2e: no browser.\n12 passed in 3.1s\n")
    assert not batch.ran_nothing("all good\n")


@pytest.fixture
def fast_card(repo, config, monkeypatch):
    """A builder's card branch in the repo, with [checks] areas and an echoing `{areas}` fast check; returns a
    function that commits the card's files and runs `colony fast-check` there, giving its exit code and output."""
    with_areas(config, skip=["docs/"])
    config["project"]["fast_check"] = "echo checked {areas}"
    git(repo, "checkout", "-q", "-b", "builder-1/7", "main")
    monkeypatch.chdir(repo)

    def run(files: dict, capsys, committed: bool = True) -> tuple[int, str]:
        if committed:
            commit(repo, files, "the card")
        else:
            for name, text in files.items():
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(text)
        code = checks.run_fast_check(config, Namespace(dry_run=False))
        return code, capsys.readouterr().out
    return run


def test_a_web_cards_fast_check_runs_for_the_web_area_and_its_last_line_says_passed(fast_card, capsys):
    code, out = fast_card({"web/page.tsx": "x\n"}, capsys)
    assert code == 0
    assert out.splitlines() == ["$ echo checked web", "checked web", "fast check: passed for web: checked web"]


def test_a_backend_cards_fast_check_runs_for_its_area_with_uncommitted_files_counted(fast_card, capsys):
    code, out = fast_card({"api/routes.py": "x\n"}, capsys, committed=False)
    assert code == 0
    assert out.splitlines()[-1] == "fast check: passed for api: checked api"


def test_a_docs_only_cards_fast_check_is_not_run_and_runs_no_command(fast_card, capsys):
    code, out = fast_card({"docs/guide.md": "x\n"}, capsys)
    assert code == batch.NOT_RUN_EXIT
    assert out.splitlines() == ["fast check: not run, the change touches no check area"]


def test_a_fast_check_that_only_says_not_run_is_not_run_and_a_failing_one_failed(fast_card, config, capsys):
    config["project"]["fast_check"] = "printf '%s' '" + NOTHING_RAN + "'"
    code, out = fast_card({"api/routes.py": "x\n"}, capsys)
    assert code == batch.NOT_RUN_EXIT
    assert out.splitlines()[-1] == "fast check: not run, its output only says NOT RUN: FAST web passed in 0s."
    config["project"]["fast_check"] = "echo 'FAIL web lint (3s)'; exit 1"
    code, out = fast_card({}, capsys, committed=False)
    assert code == 1 and out.splitlines()[-1] == "fast check: failed, exit 1: FAIL web lint (3s)"


def test_a_change_outside_every_area_whose_check_says_not_run_is_taken_by_the_batch(fast_card, config, capsys):
    """Card 2895: on 2026-12-03 card #2861 changed only tools/docs_checks.py and its test. Every area's fast check
    ran and said NOT RUN, its line didn't say the change touches no check area, and the batch refused it three
    times."""
    config["project"]["fast_check"] = "printf '%s' '" + NOTHING_RAN + "'; : {areas}"
    code, out = fast_card({"tools/docs_checks.py": "x\n", "tools/test_docs_checks.py": "t\n"}, capsys)
    last = out.splitlines()[-1]
    assert code == batch.NOT_RUN_EXIT
    assert last == ("fast check: not run for web api, the change touches no check area, and its output only says "
                    "NOT RUN: FAST web passed in 0s.")
    assert batch.unchecked(f"done, builder-1/7 pushed, {last}") == ""
    # A change that touches an area and checks nothing still keeps its card out.
    code, out = fast_card({"api/routes.py": "x\n"}, capsys)
    assert batch.unchecked(f"done, builder-1/7 pushed, {out.splitlines()[-1]}") == "did not run"


def test_a_rounds_checks_report_names_its_commit_tree_computer_minutes_count_and_log(repo, config, stubs,
                                                                                     monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    monkeypatch.setenv("COLONY_COMPUTER", "test-mac")
    config["project"]["checks"] = "echo '==== 3 passed, 1 skipped in 0.20s ===='; echo all done"
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    wt = Path(config["project"]["worktrees"]) / "demo-batch-b1"
    reports = wt / ".colony" / "reports" / "b1"
    head = json.loads((reports / "state.json").read_text())["rounds"][0]["head"]
    report = (reports / "checks-1.md").read_text()
    assert report.startswith("checks: pass\n\n`echo '==== 3 passed, 1 skipped in 0.20s ===='; echo all done` exited 0: "
                             "all done\n")
    assert f"- commit {head} (tree {git(wt, 'rev-parse', head + '^{tree}')})\n" in report
    assert re.search(r"^- ran on this computer \(test-mac\) in \d+\.\d minutes$", report, re.M)
    assert "- tests: 3 passed, 1 skipped in 0.20s\n" in report
    assert "- log: `checks-1.log` on test-mac, not committed\n" in report


def test_a_batch_round_whose_checks_only_say_not_run_reports_not_run_not_pass(repo, config, stubs, tmp_path):
    (tmp_path / "nothing.log").write_text(NOTHING_RAN)
    config["project"]["checks"] = f"cat {(tmp_path / 'nothing.log').as_posix()}"
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert (reports / "checks-1.md").read_text().startswith("checks: not run")
    body = (reports / "pr.md").read_text()
    assert "| 1 | 3 | skipped (walk-paths) | not run |" in body
    assert "` not run: its output only says NOT RUN: FAST web passed in 0s." in body


def test_minutes_table_lists_what_each_kind_of_skipped_step_saved_below_the_total():
    table = batch.minutes_table(["10:00 checks-r1 4.0", "10:05 saved checks-r1 37.0", "10:30 saved walk-r1 27.0 $6.00",
                                 "10:40 saved walk-r2 20.5 $4.50"])
    assert "| **total** | 1 | 4.0 | $0.00 |" in table
    assert table.endswith("| saved: checks | 1 | 37.0 | $0.00 |\n| saved: walk | 2 | 47.5 | $10.50 |\n"
                          "| **saved** | 3 | 84.5 | $10.50 |")


def test_the_settings_refuse_areas_without_areas_and_an_unknown_browser_and_skip_web_checks(repo, config, tmp_path):
    # [project] web_checks is gone: loading skips it with a note that names its replacement, so a batch still runs.
    # It stopped every batch before, which broke `colony batch` for a repo that upgraded.
    from colony import configs

    text = (tmp_path / "colony.toml").read_text().replace('checks = "true"', 'checks = "true"\nweb_checks = "x"')
    (tmp_path / "colony.toml").write_text(text)
    loaded = cli.load_config(tmp_path / "colony.toml")
    assert "web_checks" not in loaded["project"]
    assert any("[project] web_checks" in note and "[checks] areas" in note for note in configs.LAST)
    batch.Batch.from_args(loaded, batch_args(repo, "11=card/a"))
    config["project"]["checks"] = "run {areas}"
    with pytest.raises(SystemExit, match=r"\[checks\] areas names none"):
        batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    with_areas(config)
    config["walk"] = {"browser": "lynx"}
    with pytest.raises(SystemExit, match="'playwright' or 'agent-browser', not 'lynx'"):
        batch.Batch.from_args(config, batch_args(repo, "11=card/a"))


def test_the_settings_refuse_env_areas_that_are_no_check_area(repo, config):
    with_areas(config)
    config["project"]["check_env_areas"] = ["nope"]
    with pytest.raises(SystemExit, match=r"check_env_areas is a list of \[checks\] areas names"):
        batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    config["project"]["check_env_areas"] = [next(iter(AREAS))]
    batch.Batch.from_args(config, batch_args(repo, "11=card/a"))


def mapped_batch(repo, config):
    """A batch of one card naming the Berkeley branch's sources step, with test_journeys' map in its worktree and in
    the repo, and `[journeys] sign_in` set."""
    from test_journeys import BRANCH, TRUNK

    config["journeys"] = {"dir": "journeys", "sign_in": "http://localhost:4199/as/{persona}?to={route}"}
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    for root in (Path(b.wt), repo):
        (root / "journeys/student").mkdir(parents=True, exist_ok=True)
        (root / "journeys/first-day.md").write_text(TRUNK)
        (root / "journeys/student/berkeley.md").write_text(BRANCH.replace('status = "planned"', 'status = "built"'))
    b.reports.mkdir(parents=True, exist_ok=True)
    b.state["steps"] = ["student.berkeley.calendar"]
    return b


def test_with_a_map_the_walker_walks_the_changed_steps_paths_from_the_persona_at_the_step_before(repo, config):
    b = mapped_batch(repo, config)
    prompt = batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    assert ("- berkeley-student: open http://localhost:4199/as/maya-at-sources?to=/student, as maya-at-sources "
            "standing at student.berkeley.sources, then walk student.berkeley.calendar.") in prompt
    assert "web/page.tsx" not in prompt and re.search(r"\{\w+\}", prompt) is None
    b.state["steps"] = []  # cards that name no step walk the screens as before
    assert "Walk only the screens that use these changed files: `web/page.tsx`." in \
           batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])


def test_the_walkers_step_lines_and_colony_walked_are_recorded_on_the_batchs_steps(repo, config, monkeypatch,
                                                                                    capsys):
    from colony import journeys

    b = mapped_batch(repo, config)
    (b.reports / "walk-1.md").write_text("walk: pass\n\nstep student.berkeley.calendar: pass\nstep start.enter-email: "
                                         "fail — not this batch's — x.png\n")
    batch.record_step_walks(b, 1)
    assert {step: kinds["walk"]["result"] for step, kinds in journeys.read_walks(config).items()} == \
           {"student.berkeley.calendar": "pass"}
    b.save()
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: b.reports)
    assert batch.walked(config, Namespace(name="b1", result="fail", what=["the", "week", "is", "empty"],
                                          repo=str(repo))) == 0
    assert "recorded as the last look of student.berkeley.calendar" in capsys.readouterr().out
    look = journeys.read_walks(config)["student.berkeley.calendar"]["look"]
    assert (look["result"], look["batch"]) == ("fail", "b1")


def test_the_walker_walks_only_the_screens_the_changed_files_feed(config):
    config["gate"]["walk_paths"] = ["web/"]
    config["walk"] = {"screens": {"/calendar": ["web/calendar/"], "/settings": ["web/settings/", "web/*.css"]}}
    changed = ["web/calendar/day.tsx", "web/app.css", "web/lib/words.ts", "api/app.py"]
    assert batch.walk_screens(config, changed) == (["/calendar", "/settings"], ["web/lib/words.ts"])
    text = batch.screens_text(config, changed)
    assert text.startswith("Walk only these screens, which this round's changed files feed: /calendar, /settings.")
    assert "Also walk the screens that use these changed files: `web/lib/words.ts`." in text and "api/app.py" not in text
    assert batch.screens_text(config, ["api/app.py"]).startswith("This round changed no screen file")


def test_559_a_one_screen_batch_walks_only_that_screen_on_the_walk_model_and_its_round_keeps_the_walk_tokens(
        repo, config, stubs, monkeypatch):
    """Regression (puffin-colony#559): each batch walk on 2026-12-11 cost about 1.5% of an account's week for the
    screens one card changed, on the walker's own model. A check walk runs on `[walk] model`, smaller by default;
    a taste pass keeps the walker's model, and the round keeps what the walk spent, so its cost can be judged."""
    config["walk"] = {"screens": {"/calendar": ["web/calendar/"], "/settings": ["web/settings/"]}}
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    prompt = batch.walker_prompt(b, 1, "abc123", ["web/settings/page.tsx"])
    assert "Walk only these screens, which this round's changed files feed: /settings." in prompt
    assert "/calendar" not in prompt
    ran = []

    def run_agent(b, role, prompt, cwd, step, report=None, parse=None, add_dirs=(), model=""):
        ran.append(batch.claude_cmd(b.config, role, prompt, add_dirs, model))
        return {"usage": {"input_tokens": 10, "cache_read_input_tokens": 9_000, "output_tokens": 990}}

    b.screens = "away"  # the walker walks, with no person asked
    real_run_agent = batch.run_agent
    monkeypatch.setattr(batch, "walk_checkout", lambda b, head: None)
    monkeypatch.setattr(batch, "run_agent", run_agent)
    model = lambda: ran[-1][ran[-1].index("--model") + 1]  # noqa: E731
    walked = batch.walk_round(b, 1, "abc123", ["web/settings/page.tsx"])
    assert model() == batch.WALK_MODEL == "sonnet" and batch.result_tokens(walked) == 10_000
    config["walk"]["model"] = "haiku"
    batch.walk_round(b, 1, "abc123", ["web/settings/page.tsx"])
    assert model() == "haiku"
    (repo.parent / "taste.md").write_text("- No raw data.\n")
    config["gate"]["taste"] = str(repo.parent / "taste.md")
    batch.walk_round(b, 1, "abc123", ["web/settings/page.tsx"])
    assert model() == "m-walker"  # a taste pass scores how screens look, on the walker's own model
    del config["gate"]["taste"]
    monkeypatch.setattr(batch, "run_agent", real_run_agent)  # the batch below runs its reviewer on the stub claude

    def walk_round(b, r, head, changed):
        (b.reports / f"walk-{r}.md").write_text("walk: pass\n")
        return {"usage": {"output_tokens": 1_200}}

    monkeypatch.setattr(batch, "walk_round", walk_round)
    monkeypatch.setattr(batch, "walk_skip", lambda settings, rounds, changed, screens=None: "" if not rounds else
                        "round 1 walked")
    (repo / "web").mkdir(exist_ok=True)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    rounds = json.loads((reports / "state.json").read_text())["rounds"]
    assert [x["walk_tokens"] for x in rounds] == [1_200, 0]  # round 2 skipped its walk


def test_a_walker_on_agent_browser_drives_its_cli_with_no_mcp_server(repo, config, tmp_path):
    default = batch.claude_cmd(config, "walker", "walk")
    assert default[default.index("--output-format") + 1] == "stream-json" and "--verbose" in default
    assert "--strict-mcp-config" not in default
    config["walk"] = {"browser": "agent-browser"}
    cmd = batch.claude_cmd(config, "walker", "walk")
    assert cmd[cmd.index("--allowedTools") + 1] == "Bash(agent-browser:*)" and "--strict-mcp-config" in cmd
    assert "--strict-mcp-config" not in batch.claude_cmd(config, "reviewer", "review")
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    prompt = batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    assert "`agent-browser skills get core`" in prompt and "--session colony-walk-b1" in prompt
    assert "Walk only the screens that use these changed files: `web/page.tsx`." in prompt
    assert re.search(r"\{\w+\}", prompt) is None


def test_after_the_last_round_each_open_finding_becomes_a_card_and_the_pr_lists_them(repo, config, stubs, capsys,
                                                                                    monkeypatch):
    from colony import tidy

    made = []

    def make_card(config, title, body, size, lead, capped=True):
        made.append((title, size, lead, capped))
        if len(made) == 2:
            raise tidy.Duplicate(77, title)
        return 100 + len(made)

    monkeypatch.setattr(tidy, "make_card", make_card)
    monkeypatch.setenv("COLONY_STUB_MODE", "stubborn")
    config["gate"]["max_rounds"] = 5  # Colony runs 3 at most
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "round 3 of 3 left 3 findings open, now cards the pull request lists." in out
    assert out.count("[gate] max_rounds = 5 is above Colony's cap of 3; running 3") == 1  # said once, never cut silently
    assert stubs["claude"].read_text().count("You are a fast builder") == 2
    assert made[0] == ("Batch b1 left open: line 1 is wrong — tests — change it", "S", "pat-lead", False)
    body = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    report = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" / "result.md"
    facts = report.read_text().split("\n\n")[1]
    assert "- open: 3 findings, now cards #101, #77, #103\n" in facts and "- production: not verified by this batch" in facts
    assert "- walk: skipped in round 3 by rule walk-paths: " in facts and facts in body
    # A background batch's lead never reads its log: the cap is in the fact block and the first round's record too.
    assert "- rounds: [gate] max_rounds = 5 is above Colony's cap of 3; running 3\n" in facts
    state = json.loads((report.parent / "state.json").read_text())
    assert state["rounds"][0]["capped"] == "[gate] max_rounds = 5 is above Colony's cap of 3; running 3"
    assert "capped" not in state["rounds"][1]
    assert report.read_text().splitlines()[0] == "result: 3 findings open"  # never `done` with findings carried
    assert improve.batch_step(config, 11) == "waiting for the person's merge"
    carried = body.split("## Left open, now cards\n", 1)[1].split("\n\n", 1)[0]
    assert "- #101 review: `b.txt:1` — line 1 is wrong" in carried and "- #77, already open: review: `b.txt:2`" in carried
    assert "Closes #101" not in body and "## Open problems by round\n3 → 3 → 3\n" in body


def test_a_walk_failure_stays_open_in_a_later_round_that_cannot_walk_until_the_person_passes_it(
        repo, config, stubs, capsys, monkeypatch):
    """Review of 0.20.0: a round that skipped the walk dropped the earlier failure, so the batch said `result: done`
    with `open: none`. Round 1 walks away-once and fails; round 2's screen checks are later, so no walk can run."""
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    config["safety"] = {"merge_into": ["main"]}
    config["gate"].update(walk=True, walk_paths=[""])
    guard_says(monkeypatch)
    modes = iter([("away", "once", "test")])
    monkeypatch.setattr(batch, "screen_mode", lambda b: next(modes, ("later", "once", "test")))

    def walk_round(b, r, head, changed):
        (b.reports / f"walk-{r}.md").write_text("walk: fail\nform: fail\nform — the save does nothing — "
                                                "shots/form.png — b.txt:1\n")

    monkeypatch.setattr(batch, "walk_round", walk_round)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    out = capsys.readouterr().out
    assert "walk failing since round 1, and round 2 of 3 did not walk again (screen checks are later" in out
    assert "run `colony walked b1 pass`, then `colony batch --resume --name b1` opens the pull request" in out
    assert gh_beyond_done_lines(stubs) == ""  # no push, no pull request, no merge
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    facts = (reports / "result.md").read_text().split("\n\n")[1].splitlines()
    assert facts[3].startswith("- walk: skipped in round 2 by rule later: ") and \
        facts[3].endswith("; failed in round 1 (screens a.txt, b.txt, gen/api.json; walk-1.md)")
    assert facts[4] == "- open: round 1's failing walk from round 2, not made into cards, since the batch stopped"
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: reports)
    assert batch.walked(config, Namespace(name="b1", result="pass", what=[], repo=str(repo))) == 0
    capsys.readouterr()
    assert batch.run_batch(config, Namespace(**{**vars(batch_args(repo, "11=card/a", "12=card/b")), "resume": True})) == 0
    assert "done in round 2" in capsys.readouterr().out
    facts = (reports / "result.md").read_text().split("\n\n")[1].splitlines()
    assert facts[3].endswith("; failed in round 1, then passed by the person (`colony walked`) (screens a.txt, b.txt, "
                             "gen/api.json; walk-1.md)")


@pytest.mark.parametrize("later", [False, True])
def test_a_failed_walk_whose_findings_went_back_to_the_builder_stays_open_until_a_walk_passes(
        repo, config, stubs, capsys, monkeypatch, later):
    """One owner per task meets the open walk failure: round 1's walk fails on #12's file and its findings go back
    to #12's own builder, which pushes a fix. The builder's done line passes no walk: round 2 walks again under
    `once`, and the batch lands only when that walk passes; under `later`, which cannot walk, it stops."""
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    config["safety"] = {"merge_into": ["main"]}
    config["gate"].update(walk=True, walk_paths=[""])
    guard_says(monkeypatch)
    sent = owned(monkeypatch, lambda name: True)
    modes = iter([("away", "once", "test")])
    monkeypatch.setattr(batch, "screen_mode", lambda b: next(modes, ("later" if later else "away", "once", "test")))

    def walk_round(b, r, head, changed):
        (b.reports / f"walk-{r}.md").write_text("walk: fail\nform: fail\nform — the save does nothing — "
                                                "shots/form.png — b.txt:1\n" if r == 1 else "walk: pass\n")

    def done(b, card, since):
        git(repo, "checkout", "-q", "card/b")
        commit(repo, {"b.txt": "b2\n"}, "fix the save")
        git(repo, "checkout", "-q", "main")
        return "done, card/b pushed, fast check: passed"

    monkeypatch.setattr(batch, "walk_round", walk_round)
    monkeypatch.setattr(batch, "owner_done", done)
    code = batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b"))
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    state = json.loads((reports / "state.json").read_text())
    assert any("the save does nothing" in line for _, line, _ in sent)  # the walk finding went to the builder
    assert "You are a fast builder" not in stubs["claude"].read_text()  # no fixer started
    assert state["rounds"][0]["walk"] == "fail"
    if later:
        assert code == 1 and state["rounds"][1]["walk_open"] == 1
        assert "walk failing since round 1, and round 2 of 3 did not walk again" in capsys.readouterr().out
        assert "pr\nmerge" not in stubs["gh"].read_text()
    else:
        assert code == 0 and state["rounds"][1]["walk"] == "pass"  # walked again despite once, and passed
        assert "pr\ncreate" in stubs["gh"].read_text()


def test_a_check_that_still_fails_in_the_last_round_stops_the_batch(repo, config, stubs, capsys):
    # Round 1 passes, so its findings go to fixers, whose own checks pass; from round 2 on, the batch's check fails.
    config["project"]["checks"] = ('[ "${PWD##*/}" = demo-batch-b1 ] || exit 0; [ -f ../ran ] || '
                                   '{ touch ../ran; exit 0; }; '
                                   'echo "FAILED tests/test_x.py::test_$(git rev-parse --short HEAD)"; exit 1')
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    assert "round 3 of 3 still fails its checks (failing test tests/test_x.py::test_" in capsys.readouterr().out
    assert gh_beyond_done_lines(stubs) == ""
    assert git(repo.parent / "origin.git", "branch", "--list", "demo/*") == ""


def test_a_walk_that_still_fails_in_the_last_round_stops_the_batch_until_the_person_passes_it(repo, config, stubs,
                                                                                                 capsys, monkeypatch):
    """Regression (gate census: 12 batches ended `result: done` on a failed walk): the last round's walk findings went
    to cards and the pull request opened, so a failing walk never blocked anything."""
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    monkeypatch.setattr(batch, "walk_skip", lambda settings, rounds, changed, screens=None: "")

    def walk_round(b, r, head, changed):  # every round's walker fails on #12's file
        (b.reports / f"walk-{r}.md").write_text("walk: fail\nform: fail\nform — the save does nothing — "
                                                "shots/form.png — b.txt:1\n")

    monkeypatch.setattr(batch, "walk_round", walk_round)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    out = capsys.readouterr().out
    assert "walk failing in round 3 of 3 (form — the save does nothing" in out
    assert "The person's `colony walked b1 pass` overrides it" in out
    assert gh_beyond_done_lines(stubs) == ""  # no push, no pull request
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert (reports / "result.md").read_text().startswith("result: stopped: walk failing in round 3 of 3")
    facts = (reports / "result.md").read_text().split("\n\n")[1].splitlines()
    assert facts[0].startswith("- batch: stopped after round 3: walk failing in round 3 of 3 (form")
    assert facts[3:] == ["- walk: failed in round 3 (walk-3.md)",
                         "- open: a failing walk from round 3, not made into cards, since the batch stopped",
                         "- production: not verified by this batch"]
    reviews = stubs["claude"].read_text().count("You are the fresh batch reviewer")
    monkeypatch.setattr(batch, "_find_reports", lambda config, name, args=None: reports)
    assert batch.walked(config, Namespace(name="b1", result="pass", what=[], repo=str(repo))) == 0
    capsys.readouterr()
    assert batch.run_batch(config, Namespace(**{**vars(batch_args(repo, "11=card/a", "12=card/b")), "resume": True})) == 0
    out = capsys.readouterr().out
    assert "the person's walk passes round 3's failed walk, so the pull request opens" in out and "done in round 3" in out
    assert "pr\ncreate" in stubs["gh"].read_text()
    assert stubs["claude"].read_text().count("You are the fresh batch reviewer") == reviews  # no round ran again
    state = json.loads((reports / "state.json").read_text())
    assert len(state["rounds"]) == 3 and state["rounds"][-1]["walk_override"] and state["result"] == "done"
    assert (reports / "walked-3.md").exists() and not (reports / batch.WALKED).exists()
    assert "| 3 | 0 | fail (the person passed it) |" in (reports / "pr.md").read_text()


def test_a_fix_that_fails_its_own_check_goes_back_to_its_fixer_once_and_then_is_held(repo, config, stubs, capsys):
    """Regression (#207): a fixer handed in a fix whose own check had failed, and the next round's checks failed
    on it."""
    config["project"]["checks"] = ("grep -q fixed b.txt && { echo 'FAILED tests/test_fixed.py::test_fixed'; exit 1; }; "
                                   "true")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert ("the fix for #12 in round 1 fails its check, so it goes back to its fixer: failing test "
            "tests/test_fixed.py::test_fixed") in out
    assert stubs["claude"].read_text().count("You are a fast builder") == 2  # its first run, then once more
    wt = Path(config["project"]["worktrees"])
    assert "fixed" not in (wt / "demo-batch-b1" / "b.txt").read_text()  # held, never merged
    body = (wt / "demo-batch-b1" / ".colony" / "reports" / "b1" / "pr.md").read_text()
    assert "## Fixes held back" in body
    assert "it still fails its own check after one more try: failing test tests/test_fixed.py::test_fixed" in body



def test_a_check_that_fails_on_the_start_point_alone_stops_the_batch_with_no_fixer(repo, config, stubs, capsys):
    # A broken base, or a check's database that is down, fails every branch: no fixer chases what the cards didn't do.
    config["project"]["checks"] = "echo 'FAILED tests/test_db.py::test_connects'; exit 1"
    config["gate"].update(review=False, walk=False)
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 1
    out = capsys.readouterr().out
    start = git(repo, "rev-parse", "origin/main")[:9]
    assert (f"every failing check also fails on origin/main alone at {start}, without the cards "
            "(tests/test_db.py::test_connects): the cards are not to blame, so no fixer runs") in out
    assert not stubs["claude"].exists()
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert f"fails on origin/main alone at {start} too, so no fixer gets it" in (reports / "checks-1.md").read_text()
    assert not (Path(config["project"]["worktrees"]) / "demo-batch-b1-start").exists()


def test_cards_that_fail_the_checks_together_go_back_to_their_builders_with_their_own_lines_and_no_fixer(
        repo, config, stubs, capsys):
    # test_db fails on main already; card/b's test_b fails beside card/a's change; test_x is in a file no card touched.
    git(repo, "checkout", "-q", "card/b")
    commit(repo, {"tests/test_b.py": "def test_b(): ...\n"}, "card b's test")
    git(repo, "push", "-q", "origin", "card/b")
    git(repo, "checkout", "-q", "main")
    config["project"]["checks"] = ("echo 'FAILED tests/test_db.py::test_connects'; [ -f tests/test_b.py ] && "
                                   "echo 'FAILED tests/test_b.py::test_b' && echo 'FAILED tests/test_x.py::test_x'; "
                                   "exit 1")
    config["gate"].update(review=False, walk=False)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 1
    out = capsys.readouterr().out
    assert not stubs["claude"].exists()  # no fixer chases what a card's builder hands back
    assert ("round 1's checks fail on demo/batch-b1 with every card merged (#12: failing test "
            "tests/test_b.py::test_b; every card: failing test tests/test_x.py::test_x), so no fixer runs and each "
            "card goes back to its builder with these lines") in out
    assert "round 1's checks: first failure at" in out and "round 2" not in out
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    state = json.loads((reports / "state.json").read_text())
    assert [x["on_start"] for x in state["rounds"]] == [["failing test tests/test_db.py::test_connects"]]
    assert list(state["start_checks"].values()) == [["tests/test_db.py::test_connects"]]  # run once, then kept



def test_a_check_env_that_names_a_remote_database_gets_a_note_with_its_host_alone(repo, config, stubs, capsys,
                                                                                   tmp_path, monkeypatch):
    # Checks that share one hosted database slow each other down; a batch's checks and its base check add more.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env = tmp_path / "check.env"
    env.write_text("DATABASE_URL=postgres://app:s3cret@ep-cool-1.neon.tech/db\nTEST_DB=postgres://localhost/test\n")
    config["project"]["check_env_file"] = str(env)
    config["gate"].update(review=False, walk=False)
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "note: the checks' env names a database on ep-cool-1.neon.tech" in out
    assert "s3cret" not in out and "localhost" not in out


RATE_STUB = r'''#!/usr/bin/env python3
import json, os, sys, time
prompt = sys.argv[sys.argv.index("-p") + 1]
folder = os.environ.get("CLAUDE_CONFIG_DIR", "")
with open(os.environ["COLONY_STUB_LOG"], "a") as log:
    log.write(os.path.basename(folder) + "\n")
mode = os.environ.get("COLONY_STUB_MODE", "")
print(json.dumps({"type": "system", "subtype": "init"}), flush=True)
if mode == "stall":
    time.sleep(30)
elif folder.endswith("account") and mode == "retry":
    for attempt in range(1, 300):
        print(json.dumps({"type": "system", "subtype": "api_retry", "attempt": attempt, "max_retries": 10,
                          "retry_delay_ms": 100, "error_status": 429, "error": "rate_limit"}), flush=True)
        time.sleep(0.1)
elif folder.endswith("account") and mode == "subscription":
    print(json.dumps({"type": "assistant", "message": {"model": "<synthetic>", "content": [
        {"type": "text", "text": "You've hit your limit · resets 3pm (Europe/Berlin)"}]}}))
    print(json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0, "duration_ms": 10,
                      "result": "You've hit your limit · resets 3pm (Europe/Berlin)"}))
    sys.exit(1)
elif folder.endswith("account") and mode == "rejected":
    print(json.dumps({"type": "result", "is_error": True, "total_cost_usd": 0, "duration_ms": 10, "result":
                      "API Error: 429 {\"type\":\"error\",\"error\":{\"type\":\"rate_limit_error\",\"message\":"
                      "\"This request would exceed your account's rate limit. Please try again later.\"}}"}))
    sys.exit(1)
elif mode == "turns":
    print(json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.4, "duration_ms": 431000, "result": "walked"}))
    print(json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.5, "duration_ms": 2000, "result": "noted"}))
    sys.exit(0)
elif mode == "silent":
    time.sleep(0.5)
    sys.exit(0)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "the rate limit doc says hi"}]}}))
print(json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.5, "duration_ms": 60000, "result": "done"}))
'''


@pytest.fixture
def rate_stub(tmp_path, monkeypatch, config, repo):
    """A stub claude that hits the rate limit on the account `one` (the folder `account`) in the way
    COLONY_STUB_MODE names, and a batch whose person, pat, has the accounts one and two."""
    bin_dir = tmp_path / "rate-bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(RATE_STUB)
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("COLONY_STUB_LOG", str(tmp_path / "rate.log"))
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: None)
    monkeypatch.setattr(batch, "RATE_LIMIT_GRACE", 1)
    for folder in ("account", "two"):
        (tmp_path / folder).mkdir()
    config["accounts"]["two"] = {"config_dir": str(tmp_path / "two"), "person": "pat"}
    config["people"] = {"pat": {"accounts": ["one", "two"]}}
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    b.reports = tmp_path / "reports"
    b.reports.mkdir()
    assert b.account[0] == "one" and b.person == "pat"
    return b


@pytest.mark.parametrize("mode", ["retry", "rejected", "subscription"])
def test_a_step_on_a_rate_limited_account_runs_again_on_the_next_account_with_room(rate_stub, tmp_path, monkeypatch,
                                                                                    capsys, mode):
    monkeypatch.setenv("COLONY_STUB_MODE", mode)
    b, started = rate_stub, time.monotonic()
    data = batch.run_agent(b, "reviewer", "review it", tmp_path, "review-r1")
    assert data["total_cost_usd"] == 0.5 and time.monotonic() - started < 15
    assert (tmp_path / "rate.log").read_text() == "account\ntwo\n"
    assert b.account[0] == "two" and b.limited == {"one"}
    assert b.state["switches"][0]["from"] == "one" and b.state["switches"][0]["to"] == "two"
    assert (b.reports / "review-r1-two.jsonl").exists()
    assert "review-r1 hit the rate limit on one; it runs again on two" in capsys.readouterr().out
    b.state["rounds"] = []
    monkeypatch.setattr(batch, "removed_tests", lambda b: [])
    monkeypatch.setattr(batch, "card_stats", lambda b: "")
    assert "## Account switches\n- " + b.state["switches"][0]["at"] + " review-r1 hit the rate limit on one, and ran again on two" in \
        batch.pr_body(b)


def test_a_rate_limit_with_no_account_left_with_room_stops_naming_the_account(rate_stub, tmp_path, monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "rejected")
    rate_stub.config["people"]["pat"]["accounts"] = ["one"]
    with pytest.raises(batch.Stop, match="review-r1 hit the rate limit on the account one, and no other account of "
                                          "pat's has room"):
        batch.run_agent(rate_stub, "reviewer", "review it", tmp_path, "review-r1")


def test_an_agent_that_goes_silent_is_stopped_and_its_step_fails(rate_stub, tmp_path, monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "stall")
    monkeypatch.setattr(batch, "STALL_SECONDS", 1)
    started = time.monotonic()
    with pytest.raises(batch.Stop, match=r"review-r1 failed twice \(stalled"):
        batch.run_agent(rate_stub, "reviewer", "review it", tmp_path, "review-r1")
    assert time.monotonic() - started < 20


def test_an_agents_minutes_sum_every_turns_result_not_only_the_last(rate_stub, tmp_path, monkeypatch):
    # A walk that ran 431 seconds, then answered a late notice in a 2-second turn, once showed 0.0 minutes.
    monkeypatch.setenv("COLONY_STUB_MODE", "turns")
    data = batch.run_agent(rate_stub, "walker", "walk it", tmp_path, "walk-r1")
    assert data["duration_ms"] == 433000 and data["total_cost_usd"] == 0.5 and data["result"] == "noted"
    assert re.fullmatch(r"\d\d:\d\d walk-r1 7\.2 \$0\.50\n", (rate_stub.reports / "minutes.md").read_text())


def test_an_agent_with_no_result_line_counts_the_wall_clock_since_it_started(rate_stub, tmp_path, monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "silent")
    data = batch.run_agent(rate_stub, "walker", "walk it", tmp_path, "walk-r1")
    assert 500 <= data["duration_ms"] < 15000
    assert re.fullmatch(r"\d\d:\d\d walk-r1 0\.\d\n", (rate_stub.reports / "minutes.md").read_text())


def test_the_rate_limit_signs_come_only_from_claude_codes_own_events():
    sign = batch.rate_limit_sign
    assert sign('{"type":"system","subtype":"api_retry","error_status":429,"error":"rate_limit"}') == "waiting"
    assert sign('{"type":"system","subtype":"api_retry","error_status":529,"error":"overloaded"}') is None
    assert sign('{"type":"rate_limit_event","rate_limit_info":{"status":"rejected"}}') == "waiting"
    assert sign('{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning"}}') == "moving"
    assert sign('{"type":"result","is_error":true,"result":"rate_limit_error: slow down"}') == "limited"
    assert sign('{"type":"result","is_error":false,"result":"read the rate limit code"}') is None
    assert sign('{"type":"user","message":{"content":"rate_limit_error in a file"}}') == "moving"
    assert sign("API Error: This request would exceed your account's rate limit.") == "limited"
    assert sign("plain progress") is None
    # A Claude subscription's limit, and any message Claude Code marks with "error": "rate_limit", end the run.
    assert sign('{"type":"assistant","message":{"model":"<synthetic>","content":[{"type":"text","text":'
                '"You\'ve hit your limit · resets 3pm (Europe/Berlin)"}]}}') == "limited"
    assert sign('{"type":"result","is_error":true,"result":"Claude AI usage limit reached|1794250800"}') == "limited"
    assert sign('{"type":"result","is_error":true,"result":"5-hour limit reached ∙ resets 3pm"}') == "limited"
    assert sign('{"type":"assistant","message":{"content":[{"type":"text","text":"API Error: 429"}]},'
                '"error":"rate_limit"}') == "limited"
    assert sign('{"type":"assistant","message":{"content":[{"type":"text","text":"The doc: usage limit reached '
                'means wait"}]}}') == "moving"
    assert sign('{"type":"result","is_error":false,"result":"You\'ve hit your limit"}') is None
    assert batch.RATE_LIMIT_GRACE == 300  # a short burst of 429s on a shared account rides it out


def test_the_next_account_with_room_skips_the_limited_ones(config, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: None)
    for folder in ("account", "admin"):
        (tmp_path / folder).mkdir()
    config["accounts"]["admin"] = {"config_dir": str(tmp_path / "admin"), "person": "pat"}
    config["people"] = {"pat": {"accounts": ["admin", "one"]}}
    assert cli.pick_with_room(config, "pat")[0] == "admin"
    assert cli.pick_with_room(config, "pat", skip={"admin"})[0] == "one"
    assert cli.pick_with_room(config, "pat", skip={"admin", "one"}) is None


def test_a_dry_run_names_the_areas_the_rerun_the_browser_and_the_three_rounds(repo, config, stubs, capsys):
    with_areas(config, rerun="uv run pytest {test}")
    config["project"]["fast_check"] = "python3 tools/agent_checks.py {areas} --fast"
    config["walk"] = {"browser": "agent-browser"}
    config["gate"]["max_rounds"], config["gate"]["walk_paths"] = 5, ["gen/"]
    assert batch.run_batch(config, batch_args(repo, "11=card/a", dry_run=True)) == 0
    out = capsys.readouterr().out
    for expected in ("the fast check, in the background, for the areas a round touches: $ python3 "
                     "tools/agent_checks.py <areas> --fast", "areas: web = web/; api = api/, gen/; every area: all",
                     "runs once more by itself: $ uv run pytest {test}", "on agent-browser:",
                     "rounds: at most 3; done at the fast check passes, open: 0", "each finding still open becomes a card",
                     "Walk only the screens that use these changed files: `gen/api.json`.",
                     "python3 tools/agent_checks.py all --fast"):
        assert expected in out, expected
    assert re.search(r"\{\w+\}", out.replace("{test}", "")) is None


STOP_SCRIPT = r'''
import concurrent.futures as futures, json, os, signal, subprocess, sys, threading
from pathlib import Path
from colony import batch, portable
from handing import handed, passing
config, folder, agent, where = json.loads(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
batch.claude_cmd = lambda *args, **kwargs: [sys.executable, agent]
b = batch.Batch(config, "b1", {}, "HEAD", folder, ("one", str(folder)))
b.reports = folder
batch.stop_on_signal(b)
if os.name == "nt":  # a person's terminal gives Ctrl-C to what it runs; whatever started this test may not
    import ctypes
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
alive = handed(os.environ["ALIVE"])  # each agent inherits it, so it ends when the last one does
popen, stop_groups, started, retried = subprocess.Popen, portable.stop_groups, [], threading.Event()


def start(*args, **kwargs):
    if args[0] != [sys.executable, agent]:  # such as the taskkill that stops a group on Windows
        return popen(*args, **kwargs)
    inherit, value = passing(alive)
    proc = popen(*args, **{**kwargs, **inherit, "env": {**kwargs["env"], "ALIVE": value}})
    started.append(proc)
    if where == "main":  # the signal comes while the main thread is inside b.spawn
        signal.raise_signal(signal.SIGTERM)
    elif len(started) > 2:  # a stopped agent's run tried again: it stays between its Popen and the count
        retried.set()
        threading.Event().wait()
    return proc


def stop_then_wait(procs):  # the handler exits only once a stopped agent's run has tried again, or ended
    stop_groups(procs)
    retried.wait()


subprocess.Popen = start
if where == "main":
    b.spawn([sys.executable, agent], env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("the start returned", flush=True)
else:
    portable.stop_groups = stop_then_wait
    with futures.ThreadPoolExecutor(max_workers=2) as pool:  # it waits on its agents as run_round does
        runs = [pool.submit(batch.run_agent, b, "reviewer", "review it", folder, step) for step in ("review-r1", "walk-r1")]
        for run in runs:
            run.add_done_callback(lambda _: retried.set())
        for run in runs:
            portable.waited(run)
    print("the pool ended", flush=True)
'''
LONG_AGENT = r'''
import json, os, subprocess, sys, time
from handing import handed, passing
alive = handed(os.environ["ALIVE"])
inherit, value = passing(alive)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], **inherit)
os.write(alive, f"{os.getpid()} {child.pid}\n".encode())
print(json.dumps({"type": "system", "subtype": "init"}), flush=True)
time.sleep(600)
'''


def handed(value: str) -> int:
    """The pipe's write end that $ALIVE hands this process (passing), as a file descriptor."""
    if os.name == "nt":
        import msvcrt

        return msvcrt.open_osfhandle(int(value), os.O_WRONLY)
    return int(value)


def passing(fd: int) -> tuple[dict, str]:
    """The Popen arguments that let a child inherit the pipe's write end `fd`, and the value its $ALIVE gives it
    (handed): the descriptor on macOS and Linux, and the handle on Windows, which has no pass_fds."""
    if os.name == "nt":
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        os.set_handle_inheritable(handle, True)
        return {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}, str(handle)
    return {"pass_fds": (fd,)}, str(fd)


class Pipe:
    """The read end of the pipe every agent and agent's child holds open, read on a thread, since Windows can't
    select on a pipe."""

    def __init__(self, fd: int):
        import queue
        import threading

        self.fd, self.chunks, self.empty = fd, queue.Queue(), queue.Empty
        self.thread = threading.Thread(target=self.pump, daemon=True)
        self.thread.start()

    def pump(self) -> None:
        while chunk := os.read(self.fd, 4096):
            self.chunks.put(chunk)
        self.chunks.put(b"")

    def read(self, until, seconds: float) -> tuple[str, bool]:
        """Read until until(text) holds or its last writer closes it, waiting at most `seconds` in all. Returns the
        text and whether its last writer closed it."""
        text, deadline = "", time.monotonic() + seconds
        while not until(text):
            try:
                chunk = self.chunks.get(timeout=max(0.0, deadline - time.monotonic()))
            except self.empty:
                return text, False
            if not chunk:
                return text, True
            text += chunk.decode()
        return text, False

    def close(self) -> None:
        """Close it once it ended. While a process still holds it, the thread still reads it, so it stays open."""
        if not self.thread.is_alive():
            os.close(self.fd)


def run_stop_script(config: dict, folder: Path, where: str, signum: str = "") -> tuple[subprocess.Popen, Pipe]:
    """Start STOP_SCRIPT, with its agents in a thread pool (`where` "pool") or one started on the main thread
    ("main"). Returns it, and the pipe every agent and agent's child holds open. On Windows, a script that `signum`
    will reach (interrupt) gets a console of its own, hidden, and a Ctrl-Break its own process group too."""
    import inspect
    import sys

    (folder / "stop.py").write_text(STOP_SCRIPT)
    (folder / "agent.py").write_text(LONG_AGENT)
    (folder / "handing.py").write_text(f"import os, subprocess\n\n\n{inspect.getsource(handed)}\n\n"
                                       f"{inspect.getsource(passing)}")
    reader, writer = os.pipe()
    inherit, value = passing(writer)
    if os.name == "nt" and signum:
        inherit["startupinfo"].dwFlags |= subprocess.STARTF_USESHOWWINDOW  # its wShowWindow 0 is SW_HIDE
        inherit["creationflags"] = subprocess.CREATE_NEW_CONSOLE | (
            subprocess.CREATE_NEW_PROCESS_GROUP if signum == "SIGBREAK" else 0)
    env = {**os.environ, "PYTHONPATH": str(Path(batch.__file__).resolve().parents[1]), "ALIVE": value}
    run = subprocess.Popen([sys.executable, str(folder / "stop.py"), json.dumps(config), str(folder),
                            str(folder / "agent.py"), where], env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, **inherit)
    os.close(writer)
    return run, Pipe(reader)


SEND_CTRL = r'''
import ctypes, sys
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
pid, event = int(sys.argv[1]), int(sys.argv[2])
kernel32.FreeConsole()
if not kernel32.AttachConsole(pid):
    sys.exit(f"AttachConsole failed: {ctypes.get_last_error()}")
kernel32.SetConsoleCtrlHandler(None, True)  # this process ignores the Ctrl-C it sends to everyone on the console
if not kernel32.GenerateConsoleCtrlEvent(event, pid if event else 0):  # a Ctrl-Break goes to the script's group
    sys.exit(f"GenerateConsoleCtrlEvent failed: {ctypes.get_last_error()}")
'''


def interrupt(run: subprocess.Popen, signum: str) -> None:
    """Send what a person's key sends: the signal on macOS and Linux, and on Windows a real CTRL_C_EVENT to every
    process on the script's console, or a CTRL_BREAK_EVENT to its process group, from a process attached there."""
    if os.name != "nt":
        run.send_signal(getattr(signal, signum))
        return
    event = signal.CTRL_BREAK_EVENT if signum == "SIGBREAK" else signal.CTRL_C_EVENT
    sent = subprocess.run([sys.executable, "-c", SEND_CTRL, str(run.pid), str(event)], capture_output=True,
                          text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    assert sent.returncode == 0, sent.stderr


# Windows has no SIGTERM one process sends another, so its second key is Ctrl-Break.
@pytest.mark.parametrize("signum", ["SIGINT", "SIGBREAK" if os.name == "nt" else "SIGTERM"])
def test_ctrl_c_stops_every_running_agent_and_ends_the_batch_without_waiting_on_them(config, tmp_path, signum):
    """Each stopped agent's run tries again at once, and the batch exits while that run is between its Popen and
    counting the process: the retry never starts, so nothing the batch started outlives it."""
    run, pipe = run_stop_script(config, tmp_path, "pool", signum)
    try:
        lines, _ = pipe.read(lambda text: text.count("\n") == 2, 30)
        if lines.count("\n") != 2:
            run.kill()
            pytest.fail(f"the agents never started: {run.communicate()[0]}")
        started = time.monotonic()
        interrupt(run, signum)
        out, _ = run.communicate(timeout=30)
        assert time.monotonic() - started < 15
        assert run.returncode == 128 + getattr(signal, signum), out
        assert f"colony batch b1: stopped by {signum}, with the 2 processes it had running" in out
        assert "the pool ended" not in out
        rest, ended = pipe.read(lambda text: False, 15)
        assert ended, f"a process the batch started outlived it: {lines + rest}"
    finally:
        pipe.close()


def test_a_signal_while_the_main_thread_starts_a_program_stops_that_program_too(config, tmp_path):
    run, pipe = run_stop_script(config, tmp_path, "main")
    try:
        out, _ = run.communicate(timeout=30)
        assert run.returncode == 128 + signal.SIGTERM, out
        assert "colony batch b1: stopped by SIGTERM, with the 1 processes it had running" in out
        assert "the start returned" not in out
        lines, ended = pipe.read(lambda text: False, 15)
        assert ended, f"the program the batch started outlived it: {lines}"
    finally:
        pipe.close()


LEAVING_AGENT = r'''
import os, subprocess, sys
from handing import handed, passing
alive = handed(os.environ["ALIVE"])
inherit, value = passing(alive)
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], **inherit)
os.write(alive, b"started\n")
'''


def test_a_stopped_program_takes_a_child_whose_parent_already_ended_with_it(tmp_path):
    """Regression: on Windows `taskkill /T` finds a program's children by their parent, so a child that outlived its
    parent, or started while taskkill ran, outlived the stop. The program's job holds every process it started."""
    import inspect

    (tmp_path / "agent.py").write_text(LEAVING_AGENT)
    (tmp_path / "handing.py").write_text(f"import os, subprocess\n\n\n{inspect.getsource(handed)}\n\n"
                                         f"{inspect.getsource(passing)}")
    reader, writer = os.pipe()
    inherit, value = passing(writer)
    proc = portable.start_group([sys.executable, str(tmp_path / "agent.py")], env={**os.environ, "ALIVE": value},
                                **inherit)
    os.close(writer)
    pipe = Pipe(reader)
    try:
        lines, ended = pipe.read(lambda text: "started" in text, 30)
        assert "started" in lines and not ended
        assert proc.wait(timeout=30) == 0  # its child lives on, holding the pipe
        portable.stop_group(proc)
        rest, ended = pipe.read(lambda text: False, 15)
        assert ended, f"the program's child outlived its stop: {rest}"
    finally:
        pipe.close()


@pytest.mark.parametrize("windows", [True, False])
def test_waited_gives_a_future_or_a_process_its_result_and_times_out_as_their_own_waits_do(monkeypatch, windows):
    """On Windows waited() waits in steps, so a Ctrl-C's handler runs between them; either way it gives the same."""
    monkeypatch.setattr(portable, "WINDOWS", windows)
    monkeypatch.setattr(portable, "WAIT_STEP", 0.05)
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        later = threading.Event()
        assert portable.waited(pool.submit(lambda: time.sleep(0.2) or "done")) == "done"
        held = pool.submit(later.wait)
        started = time.monotonic()
        with pytest.raises(futures.TimeoutError):
            portable.waited(held, 0.2)
        assert 0.15 < time.monotonic() - started < 2
        later.set()
        failed = pool.submit(lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            portable.waited(failed)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            portable.waited(proc, 0.2)
    finally:
        proc.kill()
    code = portable.waited(proc)
    assert code is not None and code == proc.returncode
    assert portable.waited(subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"]), 30) == 3


class AheadClock:
    """batch's time module with a clock that a test moves ahead, as a wait would."""
    def __init__(self):
        self.ahead = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self) -> float:
        return time.time() + self.ahead


def minute_lines(config, name="b1") -> list[str]:
    reports = Path(config["project"]["worktrees"]) / f"demo-batch-{name}" / ".colony" / "reports" / name
    return [line.split(" ", 1)[1] for line in (reports / "minutes.md").read_text().splitlines()]


def test_a_round_that_waits_for_a_check_slot_writes_the_wait_apart_from_its_check_minutes(repo, config, stubs,
                                                                                           monkeypatch):
    """Regression (bench #2677): `checks-r<n>` was timed from before the wait for a slot, so the bench could not tell
    queue wait from check time."""
    clock, hold = AheadClock(), batch.hold_slots
    monkeypatch.setattr(batch, "time", clock)

    def waits(b, what, stack):
        clock.ahead += 150  # two and a half minutes in the slot's queue
        return hold(b, what, stack)

    monkeypatch.setattr(batch, "hold_slots", waits)
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    lines = minute_lines(config)
    queue, checks_r1 = lines.index("checks-queue-r1 2.5"), lines.index("checks-r1 0.0")
    assert queue < checks_r1  # the wait, then the checks alone: 2.5 + 0.0 minutes, the round's wall time


def test_a_round_that_takes_a_free_check_slot_writes_no_queue_line(repo, config, stubs):
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    lines = minute_lines(config)
    assert "checks-r1 0.0" in lines and not any(line.startswith("checks-queue") for line in lines)


def test_a_hosts_wait_for_its_check_slot_is_written_apart_from_its_check_minutes(repo, config, stubs, monkeypatch):
    from colony import remote_checks

    assert remote_checks.reply_fields(0, "9 passed", 60.0, 90.0)["queued"] == 90.0
    monkeypatch.setattr(remote_checks, "placed", lambda b, areas=None, r=None: ([], ["win"], "no free test slot here"))
    monkeypatch.setattr(remote_checks, "run_round", lambda b, r, cmd, areas, head, **placing: {
        "computer": "win", "passed": True, "code": 0, "seconds": 60, "queued": 90, "last": "9 passed"})
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    lines = minute_lines(config)
    assert lines.index("checks-queue-r1 1.5") < lines.index("checks-r1 1.0")


def test_a_round_with_no_free_test_slot_here_takes_a_hosts_checks_as_its_result(repo, config, stubs, monkeypatch,
                                                                                tmp_path):
    from colony import remote_checks

    config["project"]["checks"] = f"touch {(tmp_path / 'ran-here').as_posix()}"
    config["gate"]["review"] = False  # no fixer, whose own check colony runs on this computer
    asked = []
    monkeypatch.setattr(remote_checks, "placed", lambda b, areas=None, r=None: ([], ["win"], "no free test slot here"))
    monkeypatch.setattr(remote_checks, "run_round", lambda b, r, cmd, areas, head, **placing: asked.append(r) or {
        "computer": "win", "passed": True, "code": 0, "seconds": 60, "last": "9 passed"})
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert asked[0] == 1 and not (tmp_path / "ran-here").exists()  # the host ran them, not this computer
    assert "ran on win" in (reports / "checks-1.md").read_text()
    # no host took them: the round runs here as before (another command, so the ledger's kept pass is not reused)
    config["project"]["checks"] = f"touch {(tmp_path / 'ran-here').as_posix()} && true"
    monkeypatch.setattr(remote_checks, "run_round", lambda b, r, cmd, areas, head, **placing: None)
    args = batch_args(repo, "11=card/a")
    args.name = "b2"
    assert batch.run_batch(config, args) == 0
    assert (tmp_path / "ran-here").exists()


def test_a_batch_on_a_host_runs_its_install_and_every_check_there_never_here(repo, config, stubs, monkeypatch,
                                                                            tmp_path, capsys):
    # A Windows lead whose lockfile supports only Linux and macOS: `--on box` installs and checks on box alone.
    from colony import remote_checks

    config["project"]["install"] = f"touch {(tmp_path / 'installed-here').as_posix()}"
    config["project"]["checks"] = f"touch {(tmp_path / 'ran-here').as_posix()}"
    config["gate"].update(review=False, walk=False)
    monkeypatch.setattr(batch, "live_host", lambda config, computer, alive=None: None)
    asked = []
    monkeypatch.setattr(remote_checks, "placed", lambda b, areas=None, r=None: ([], ["box"], f"--on names {b.on}"))
    monkeypatch.setattr(remote_checks, "run_round", lambda b, r, cmd, areas, head, **placing: asked.append(
        (head, placing.get("ref", "HEAD"))) or {"computer": "box", "passed": False, "code": 1, "seconds": 60,
                                               "last": "1 failed", "lines": ["FAILED tests/test_db.py::test_connects"]})
    args = batch_args(repo, "11=card/a")
    args.on = "box"
    assert batch.run_batch(config, args) == 1
    out = capsys.readouterr().out
    start = git(repo, "rev-parse", "origin/main")
    assert not (tmp_path / "installed-here").exists() and not (tmp_path / "ran-here").exists()
    assert asked[0][1] == "HEAD" and (start, start) in asked  # the round's head, then the start commit, both on box
    assert f"every failing check also fails on origin/main alone at {start[:9]}" in out
    # a fixer's own check goes to box too, on the fix's commit
    b = batch.Batch.from_args(config, args)
    fix = git(repo, "rev-parse", "HEAD")
    assert batch.check_fix(b, 1, "11", "pytest -q", repo) == "failing test tests/test_db.py::test_connects"
    assert asked[-1] == (fix, fix) and not (tmp_path / "ran-here").exists()
    # box doesn't take the round: the batch stops with its --on line, and never runs the checks here instead
    monkeypatch.setattr(remote_checks, "run_round", lambda b, r, cmd, areas, head, **placing: None)
    config["project"]["checks"] = f"touch {(tmp_path / 'ran-here').as_posix()} && true"
    args.name = "b2"
    assert batch.run_batch(config, args) == 1
    assert "`colony batch --resume --name b2 --on box`" in capsys.readouterr().out
    assert not (tmp_path / "ran-here").exists()


LOCK_REFUSAL = "echo 'error: The current platform is not compatible with the lockfile' >&2; exit 2"


def test_an_install_the_lockfile_refuses_here_moves_the_batch_to_the_one_host_that_fits(repo, config, stubs,
                                                                                       monkeypatch, capsys):
    from colony import remote_checks

    config["project"]["install"] = LOCK_REFUSAL
    config["gate"].update(review=False, walk=False)
    monkeypatch.setattr(remote_checks, "fitting_hosts", lambda config, alive, root=None: ["box"])
    monkeypatch.setattr(remote_checks, "placed", lambda b, areas=None, r=None: ([], [b.on] if b.on else [], f"--on names {b.on}"))
    asked = []
    monkeypatch.setattr(remote_checks, "run_round", lambda b, r, cmd, areas, head, **placing: asked.append(b.on) or {
        "computer": "box", "passed": True, "code": 0, "seconds": 60, "last": "9 passed"})
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 0
    assert "so the batch moves to box, the one live host that fits" in capsys.readouterr().out
    assert asked == ["box"]
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert json.loads((reports / "state.json").read_text())["on"] == "box"  # a --resume goes on there


def test_an_install_the_lockfile_refuses_here_names_the_hosts_that_fit_and_the_on_line_to_rerun(repo, config, stubs,
                                                                                               monkeypatch, capsys):
    from colony import remote_checks

    config["project"]["install"] = LOCK_REFUSAL
    config["gate"].update(review=False, walk=False)
    monkeypatch.setattr(remote_checks, "fitting_hosts", lambda config, alive, root=None: ["box", "mini"])
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) == 1
    out = capsys.readouterr().out
    assert ("the live hosts that fit are box, mini, so rerun with the same cards as "
            "`colony batch --resume --name b1 --on box` or `colony batch --resume --name b1 --on mini`") in out
    monkeypatch.setattr(remote_checks, "fitting_hosts", lambda config, alive, root=None: [])
    args = batch_args(repo, "11=card/a")
    args.name = "b2"
    assert batch.run_batch(config, args) == 1
    assert "no live host on another system runs: run `colony host` on one" in capsys.readouterr().out
    # any other install failure stops the batch as before, without moving it
    config["project"]["install"] = "echo 'network down' >&2; exit 1"
    args.name = "b3"
    assert batch.run_batch(config, args) == 1
    assert "install exited 1: network down" in capsys.readouterr().out


CHECK_GUARD ="""git fetch -q origin main
if ! git diff --quiet HEAD origin/main -- check.sh; then
  echo "FAILED: origin/main holds a newer check.sh than this branch"
  exit 1
fi
echo "checks passed{note}"
"""


def test_a_round_merges_the_base_first_when_the_base_holds_newer_check_scripts(repo, config, stubs, capsys,
                                                                              monkeypatch):
    """Regression (puffin-calendar retros dev-red-engine, student-2-grades-mail, access-3, console-fixes-12 and -13):
    a round started after the base changed the check script ran the batch's old copy, which refused to run, and the
    start commit failed the same way, so the gate put it on the base and no fixer ran (#226)."""
    commit(repo, {"check.sh": CHECK_GUARD.format(note="")}, "the check script")
    git(repo, "push", "-q", "origin", "main")
    config["project"]["checks"] = "sh check.sh"
    real_fix_round = batch.fix_round

    def fix_then_land_a_newer_check(b, r, findings):
        real_fix_round(b, r, findings)
        if r == 1:  # the base gains a newer check script while the batch is between rounds
            commit(repo, {"check.sh": CHECK_GUARD.format(note=", the newer script")}, "a newer check script")
            git(repo, "push", "-q", "origin", "main")

    monkeypatch.setattr(batch, "fix_round", fix_then_land_a_newer_check)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "round 2 merged origin/main first, since it holds newer check scripts" in out
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    state = json.loads((reports / "state.json").read_text())
    merged = state["base_merges"]["2"]
    assert [x["checks"] for x in state["rounds"]] == ["pass", "pass"]
    assert state["rounds"][1]["head"] == merged["after"]
    assert "checks passed, the newer script" in (reports / "checks-2.log").read_text()
    # The round's review covers the fix alone, not the base's commit.
    b = batch.Batch(config, "b1", {"11": "card/a", "12": "card/b"}, "main", repo, ("one", ""))
    prompt = batch.reviewer_prompt(b, 2, merged["after"], state["rounds"][0], "", merged["before"])
    assert f"{state['rounds'][0]['head']}..{merged['before']}" in prompt


def test_a_batch_with_a_fix_round_and_a_failed_walk_records_each_cards_quality(repo, config, stubs, monkeypatch):
    """Regression (builder-6's review of #3761): nothing checked that a real batch writes each round's `fixed` and
    `by_card` and calls record_quality, so dropping any of them failed no test."""
    monkeypatch.setattr(batch, "walk_skip", lambda settings, rounds, changed, screens=None: "" if not rounds or
                        batch.open_walk_failure(rounds) else "round 1 walked")

    def walk_round(b, r, head, changed):  # round 1's walker fails on #12's file; round 2 walks the fix and passes
        (b.reports / f"walk-{r}.md").write_text("walk: fail\nform: fail\nform — the line is wrong — shots/form.png — "
                                                "b.txt:1\n" if r == 1 else "walk: pass\n")

    monkeypatch.setattr(batch, "walk_round", walk_round)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    quality = {r["card"]: {key: r[key] for key in improve.QUALITY if key in r}
               for r in improve.read() if r["kind"] == "quality"}
    # the review's 3 findings and the walk's are on b.txt, #12's file: one fix round for #12 alone
    assert quality == {11: {"review_open": 0, "fix_rounds": 0, "walk_failed": False},
                       12: {"review_open": 3, "fix_rounds": 1, "walk_failed": True}}


TASTE_PASS = ("taste: /form desktop — plain words — pass — reads well — shots/form-desktop.png — b.txt\n"
              "taste: /form phone — plain words — pass — reads well — shots/form-phone.png — b.txt\n")
TASTE_MISS = "taste: /form phone — no raw data — miss — shows the row's JSON — shots/form-phone.png — b.txt:1\n"


TASTE_RUBRIC = "# Taste\n\n- Plain words.\n- No raw data.\n"


def taste_batch(repo, config, monkeypatch, report: str, rubric: str | None = TASTE_RUBRIC,
                shots: tuple[str, ...] = ()) -> tuple[dict, list]:
    """Run a two-card batch whose round 1 walker writes `report`, and each of `shots` as a screenshot in the reports
    folder, with `[gate] taste` naming a file that holds `rubric`, or unset when it is None; return the batch's state
    and the findings each fix round got."""
    if rubric is not None:
        (repo.parent / "taste.md").write_text(rubric)
        config["gate"]["taste"] = str(repo.parent / "taste.md")
    monkeypatch.setattr(batch, "walk_skip", lambda settings, rounds, changed, screens=None: "" if not rounds or
                        batch.open_walk_failure(rounds) else "round 1 walked")
    passing = "walk: pass\nform: pass\n" + (TASTE_PASS + TASTE_RAW_DESKTOP + TASTE_RAW_PHONE if rubric else "")

    def walk_round(b, r, head, changed):  # a failed round 1 walk is walked again, and passes, in round 2
        for shot in shots:
            (b.reports / shot).parent.mkdir(parents=True, exist_ok=True)
            (b.reports / shot).write_bytes(b"PNG " + shot.encode())
        (b.reports / f"walk-{r}.md").write_text(report if r == 1 else passing)

    monkeypatch.setattr(batch, "walk_round", walk_round)
    fixed, real_fix_round = [], batch.fix_round

    def fix_round(b, r, findings):
        fixed.append(findings)
        real_fix_round(b, r, findings)

    monkeypatch.setattr(batch, "fix_round", fix_round)
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    return json.loads((reports / "state.json").read_text()), fixed


def test_a_taste_miss_fails_a_walk_that_says_pass_and_reaches_the_cards_fixer_with_its_screenshot(
        repo, config, stubs, monkeypatch):
    """Card 3858: raw data dumps and cramped frames passed both the reviewer and the walker. A `[gate] taste` miss
    fails the walk like a blocker, even when the walker wrote `walk: pass`, and goes to the card's fixer."""
    state, fixed = taste_batch(repo, config, monkeypatch, "walk: pass\nform: pass\n" + TASTE_PASS + TASTE_MISS)
    assert state["rounds"][0]["walk"] == "fail"
    [walked] = [[f for f in round_ if f.source == "walk"] for round_ in fixed[:1]]
    assert walked == [batch.Finding("b.txt", 1, TASTE_MISS.strip(), "walk")]  # the miss alone, not the passes
    assert "shots/form-phone.png" in walked[0].text
    quality = {r["card"]: r["walk_failed"] for r in improve.read() if r["kind"] == "quality"}
    assert quality == {11: False, 12: True}  # b.txt is #12's file


TASTE_RAW_DESKTOP = "taste: /form desktop — No raw data — pass — no JSON — shots/form-desktop.png — b.txt\n"
TASTE_RAW_PHONE = "taste: /form phone — no raw data. — pass — no JSON — shots/form-phone.png — b.txt\n"


@pytest.mark.parametrize("report, unscored", [
    # every item passes on both screenshots, written in another case and with or without the rubric's full stop
    ("walk: pass\nform: pass\n" + TASTE_PASS + TASTE_RAW_DESKTOP + TASTE_RAW_PHONE, []),
    # the walker skipped the scoring
    ("walk: pass\nform: pass\n", ["the walker scored no screenshot against the [gate] taste rubric"]),
    # regression (builder-9's review of #331): one item scored on desktop alone passed the whole walk
    ("walk: pass\nform: pass\n" + TASTE_PASS + TASTE_RAW_DESKTOP,
     ['the walker didn\'t score "No raw data." on phone for /form']),
    ("walk: pass\nform: pass\n" + TASTE_PASS,
     ['the walker didn\'t score "No raw data." on desktop for /form',
      'the walker didn\'t score "No raw data." on phone for /form']),
])
def test_a_walk_with_a_taste_rubric_passes_only_when_every_item_is_scored_on_both_screenshots_and_passes(
        repo, config, stubs, monkeypatch, report, unscored):
    state, fixed = taste_batch(repo, config, monkeypatch, report)
    assert state["rounds"][0]["walk"] == ("fail" if unscored else "pass")
    walked = [f for round_ in fixed for f in round_ if f.source == "walk"]
    assert [f.text for f in walked] == unscored


def test_taste_result_scores_every_item_at_both_widths_on_each_screen_the_walker_named():
    items = ["Plain words.", "No raw data."]
    both = "".join(f"taste: {screen} {width} — {item} — pass — fine — shots/{screen}-{width}.png — web/page.tsx\n"
                   for screen in ("home", "/settings") for width in ("desktop", "phone") for item in items)
    assert batch.taste_result("pass", "walk: pass\n" + both, items) == ("pass", [])
    short = both.replace("taste: /settings phone — No raw data. — pass", "taste: /settings phone — Raw data — pass")
    assert batch.taste_result("pass", "walk: pass\n" + short, items) == (
        "fail", [batch.Finding("", 0, 'the walker didn\'t score "No raw data." on phone for /settings')])
    assert batch.taste_result("fail", "walk: fail\n", items) == ("fail", [])  # a failed walk stays failed
    assert batch.taste_result("pass", "walk: pass\n", None) == ("pass", [])  # no rubric, no scoring


def test_the_screenshots_a_walk_scored_go_to_the_shots_branch_and_never_the_batch_branch(repo, config, stubs,
                                                                                          monkeypatch):
    """Card 3862: a release shows the person each changed screen's screenshots, so the batch pushes the ones its walk
    scored against the taste rubric, by file name in its reports folder, to its shots branch, and no other image;
    the batch branch, which merges into the base, holds none."""
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    lines = "".join(f"taste: /form {width} — {item} — pass — fine — {where}form-{width}.png — b.txt\n"
                    for width, where in (("desktop", f"{reports.as_posix()}/"), ("phone", ""))
                    for item in ("Plain words.", "No raw data."))
    taste_batch(repo, config, monkeypatch, "walk: pass\nform: pass\n" + lines,
                shots=("form-desktop.png", "form-phone.png", "stray.png", "walk-shots/step-1.png"))
    origin = repo.parent / "origin.git"
    merged = git(origin, "ls-tree", "-r", "--name-only", "demo/batch-b1", ".colony/reports/b1/").split()
    assert merged and all(p.endswith(".md") for p in merged)  # the reports, with no image
    kept = git(origin, "ls-tree", "-r", "--name-only", "shots/demo/batch-b1", ".colony/reports/b1/").split()
    assert {Path(p).name for p in kept} == {"form-desktop.png", "form-phone.png"}
    shown = subprocess.run(["git", "show", "shots/demo/batch-b1:.colony/reports/b1/form-phone.png"], cwd=origin,
                           capture_output=True, check=True).stdout
    assert shown == b"PNG form-phone.png"
    assert batch.taste_shots(lines)[:2] == [("/form", "desktop", f"{reports.as_posix()}/form-desktop.png")] * 2


def test_a_rubric_item_that_holds_a_spaced_dash_of_its_own_is_scored_whole():
    """builder-9's probe on #336: the item is the line's text up to its pass or miss part, so a dash in it is no cut."""
    items = ["No raw data — show words", "Nothing cramped – at phone width"]
    lines = "".join(f"taste: home {width} — {item} — {verdict} — fine — shots/home-{width}.png — web/page.tsx\n"
                    for width in ("desktop", "phone") for item, verdict in zip(items, ("pass", "pass")))
    assert batch.taste_result("pass", "walk: pass\n" + lines, items) == ("pass", [])
    missed = lines.replace("phone — Nothing cramped – at phone width — pass", "phone — Nothing cramped – at phone width — miss")
    assert batch.taste_result("pass", "walk: pass\n" + missed, items) == ("fail", [])


def test_with_no_taste_rubric_the_walk_runs_as_before_and_with_one_the_walker_gets_its_items(repo, config, stubs,
                                                                                               monkeypatch):
    state, fixed = taste_batch(repo, config, monkeypatch, "walk: pass\nform: pass\n", rubric=None)
    assert state["rounds"][0]["walk"] == "pass" and [f for round_ in fixed for f in round_ if f.source == "walk"] == []
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    assert "taste rubric" not in batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    config["gate"]["taste"] = "taste.md"
    with pytest.raises(batch.Stop, match=r"\[gate\] taste names taste.md, which can't be read"):
        batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    b.walk_wt.mkdir(parents=True, exist_ok=True)
    (b.walk_wt / "taste.md").write_text("# Taste\n\nNotes the walker skips.\n")
    with pytest.raises(batch.Stop, match="lists no rubric item"):
        batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    (b.walk_wt / "taste.md").write_text("# Taste\n\n- No raw data.\n* Nothing cramped.\n")
    prompt = batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    assert "desktop 1280×800 and a phone 390×844 screenshot of each changed screen" in prompt
    assert "- No raw data.\n- Nothing cramped." in prompt and "pass|miss" in prompt
    assert re.search(r"\{\w+\}", prompt) is None


SECTIONED_RUBRIC = """# Taste rubric

- a note the section setting never scores

### The rubric

Every screen passes these.

1. **Own context.** The screen names the user's school.
   - for example, "Stanford, fall term"
2. **No raw data.** No ids or zero counts.

```markdown
- not an item, an example inside a fence
```

#### Examples under it

- an example that still sits inside The rubric

### The premium bar

- the puffin mascot

### The ceiling lines

```markdown
# not a heading inside a fence
```

8. **One focal point.** A blurred screenshot still shows one element first.
- **No generated tells.**

## Open questions

- whether eight ceiling lines are enough

### Empty

No list here.
"""


def test_taste_can_name_a_section_and_scores_only_its_list_lines(repo, config, monkeypatch):
    """Card 4015: puffin-calendar's rubric page holds its items as numbered lines under `### The rubric`, beside
    `- ` bullets that are no items, and 0.14.0 scored every `- ` line of the whole file. `<file>#<heading>` reads the
    `- `, `* ` and `N. ` lines under that heading down to the next heading of the same or a higher level."""
    b = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    b.walk_wt.mkdir(parents=True, exist_ok=True)
    (b.walk_wt / "taste.md").write_text(SECTIONED_RUBRIC)
    config["gate"]["taste"] = "taste.md#The rubric"
    # pr396-review.md: a nested example and a fenced sample are no items, and a numbered item keeps its number
    assert batch.taste_rubric(b) == ("taste.md#The rubric", [
        "1. **Own context.** The screen names the user's school.", "2. **No raw data.** No ids or zero counts.",
        "an example that still sits inside The rubric"])
    config["gate"]["taste"] = "taste.md#the ceiling lines"  # the heading matches without regard to case
    assert batch.taste_rubric(b)[1] == ["8. **One focal point.** A blurred screenshot still shows one element first.",
                                        "**No generated tells.**"]
    config["gate"]["taste"] = "taste.md"  # a bare file keeps the whole-file `- ` reading
    assert batch.taste_rubric(b)[1] == [
        "a note the section setting never scores", 'for example, "Stanford, fall term"',
        "not an item, an example inside a fence", "an example that still sits inside The rubric",
        "the puffin mascot", "**No generated tells.**", "whether eight ceiling lines are enough"]
    config["gate"]["taste"] = "taste.md#No such heading"
    with pytest.raises(batch.Stop, match="has no heading 'No such heading'"):
        batch.taste_rubric(b)
    config["gate"]["taste"] = "taste.md#Empty"
    with pytest.raises(batch.Stop, match=r"names taste.md#Empty, which lists no rubric item: write one list line"):
        batch.taste_rubric(b)
    config["gate"]["taste"] = "taste.md#The rubric"
    prompt = batch.walker_prompt(b, 1, "abc123", ["web/page.tsx"])
    assert "- 2. **No raw data.** No ids or zero counts." in prompt and "puffin mascot" not in prompt
    assert "Stanford" not in prompt and "inside a fence" not in prompt


def test_a_heading_ending_in_a_hash_matches_whole():
    """pr396-review.md's nit: a closing `#` sequence needs a space before it, as CommonMark reads it, so `## C#` is C#."""
    assert batch.rubric_section("## C#\n\n- one\n", "C#") == ["", "- one"]
    assert batch.rubric_section("## C#\n\n- one\n", "C") is None
    assert batch.rubric_section("## Closed ##\n- one\n", "Closed") == ["- one"]


def test_a_taste_line_matches_a_numbered_item_with_or_without_its_number():
    """pr396-review.md: a numbered item keeps its number in the walker's list, and the walker's `taste:` line may copy
    the number or leave it out; both score the item."""
    items = ["14. **Designed states.** The empty state passes lines 1 to 13."]
    for item in ("14. Designed states. The empty state passes lines 1 to 13.",
                 "**Designed states.** The empty state passes lines 1 to 13."):
        report = "walk: pass\n" + "".join(f"taste: list {width} — {item} — pass — reads well — list-{width}.png\n"
                                           for width in ("desktop", "phone"))
        assert batch.taste_result("pass", report, items) == ("pass", [])


def test_taste_redesign_adds_its_items_only_to_a_batch_with_a_redesign_card(repo, config, monkeypatch):
    """Card 4015: `[gate] taste_redesign` names a second section, the ceiling lines a redesign also passes. Its items
    join the walker's only when a card of the batch has a `Redesign:` line, and its card is read once per batch."""
    from colony import wait

    bodies, reads = {"11": "Fix the list.\n", "12": "Redesign: the Sources step\n"}, []

    def gh(*args):
        reads.append(args[2])
        return json.dumps({"body": bodies[args[2]]}) if args[:2] == ("issue", "view") else ""

    monkeypatch.setattr(wait, "gh", gh)
    config["gate"]["taste"] = "taste.md#The rubric"
    config["gate"]["taste_redesign"] = "taste.md#The ceiling lines"
    plain = batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    plain.walk_wt.mkdir(parents=True, exist_ok=True)
    (plain.walk_wt / "taste.md").write_text(SECTIONED_RUBRIC)
    assert len(batch.taste_rubric(plain)[1]) == 3 and reads == ["11"]
    redesign = batch.Batch.from_args(config, batch_args(repo, "11=card/a", "12=card/b"))
    setting, items = batch.taste_rubric(redesign)
    assert setting == "taste.md#The rubric and taste.md#The ceiling lines"
    assert items[3:] == ["8. **One focal point.** A blurred screenshot still shows one element first.",
                         "**No generated tells.**"]
    batch.taste_rubric(redesign)
    assert reads == ["11", "11", "12"]  # each batch reads its cards once
    config["gate"]["taste_redesign"] = "taste.md#Empty"  # a wrong setting stops a batch with no redesign card too
    with pytest.raises(batch.Stop, match="taste_redesign names taste.md#Empty, which lists no rubric item"):
        batch.taste_rubric(batch.Batch.from_args(config, batch_args(repo, "11=card/a")))


def test_a_batch_that_carries_findings_over_records_each_cards_quality(repo, config, stubs, monkeypatch):
    """Regression (builder-8's review of #299): only the clean path's record_quality was tested, so a batch whose last
    round left findings open, now cards, could record no quality and fail no test."""
    from colony import tidy

    monkeypatch.setattr(tidy, "make_card", lambda config, title, body, size, lead, capped=True: 101)
    monkeypatch.setenv("COLONY_STUB_MODE", "stubborn")
    assert batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b")) == 0
    quality = {r["card"]: {key: r[key] for key in improve.QUALITY if key in r}
               for r in improve.read() if r["kind"] == "quality"}
    # the 3 findings stay open on b.txt, #12's file, through rounds 1 and 2's fixers, and round 3 carries them over
    assert quality == {11: {"review_open": 0, "fix_rounds": 0, "walk_failed": False},
                       12: {"review_open": 3, "fix_rounds": 2, "walk_failed": False}}


def test_the_check_scripts_default_to_the_repo_files_the_check_commands_name(repo, config, stubs):
    config["project"].update(checks="python3 tools/check.py {areas} --keep-going", fast_check="sh 'tools/fast.sh'")
    b = batch.Batch(config, "b1", {}, "main", repo, ("one", ""))
    for name in ("tools/check.py", "tools/fast.sh"):
        (b.wt / name).parent.mkdir(parents=True, exist_ok=True)
        (b.wt / name).write_text("")
    assert batch.check_scripts(b) == ["tools/check.py", "tools/fast.sh"]
    config["checks"] = {"scripts": ["tools/agent_checks.py"]}
    assert batch.check_scripts(b) == ["tools/agent_checks.py"]


def test_4282_the_settings_refuse_a_probe_of_no_check_area_or_with_no_command(repo, config):
    with_areas(config)
    area = next(iter(AREAS))
    for probes in ({"nope": "true"}, {area: ""}, ["true"]):
        config["checks"]["probes"] = probes
        with pytest.raises(SystemExit, match=r"\[checks\] probes is a table of \[checks\] areas names"):
            batch.Batch.from_args(config, batch_args(repo, "11=card/a"))
    config["checks"]["probes"] = {area: "uv sync --frozen"}
    batch.Batch.from_args(config, batch_args(repo, "11=card/a"))


def test_4282_a_round_no_computer_can_install_runs_nowhere_and_the_batch_stops_with_why(repo, config, stubs,
                                                                                         monkeypatch, tmp_path, capsys):
    from colony import remote_checks

    config["project"]["checks"] = f"touch {(tmp_path / 'ran-here').as_posix()}"
    config["gate"]["review"] = False

    def nowhere(b, areas=None, r=None):
        raise remote_checks.Nowhere("no computer can install the backend area: this one's probe failed")

    monkeypatch.setattr(remote_checks, "placed", nowhere)
    assert batch.run_batch(config, batch_args(repo, "11=card/a")) != 0
    assert not (tmp_path / "ran-here").exists()  # never run here, so no install failure fails the round
    out = capsys.readouterr().out
    assert ("round 1's checks run nowhere: no computer can install the backend area: this one's probe failed; once a "
            "computer can, go on with `colony batch --resume --name b1` and the same cards") in out


def test_a_batch_reads_its_cards_done_lines_and_steps_side_by_side(monkeypatch, tmp_path):
    """Trial c-bunchb-1: the batch read its six cards' issues one after the other, before it assembled and again for
    their steps, about 2.5 s each time; they go side by side now. In a plain loop the barrier would break."""
    import threading
    from types import SimpleNamespace

    both = threading.Barrier(2, timeout=10)

    def gh(*args, **kwargs):
        both.wait()
        field = args[-1]
        return json.dumps({"comments": []} if field == "comments" else {"body": f"Steps: s{args[2]}"})

    monkeypatch.setattr(wait, "gh", gh)
    b = SimpleNamespace(cards={"11": "card/a", "12": "card/b"}, config={"project": {"repo": "example/demo"}},
                        project={"repo": "example/demo"}, name="b1", state={}, save=lambda: None)
    batch.refuse_unchecked_cards(b)  # no done line says a fast check failed: nothing refused
    from colony import journeys

    monkeypatch.setattr(cards, "elsewhere", lambda config, body: "")
    monkeypatch.setattr(journeys, "steps_named", lambda body: [body.split(": ")[1]])
    assert batch.card_steps(b) == ["s11", "s12"]
