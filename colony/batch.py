"""colony batch and colony status: take a batch of finished cards through checks, review, walk and fixes to one pull request.

The command line in cli.py calls `run_batch(config, args)` and `batch_status(config, args)` with the dict
`load_config` returns. The args read are `name`, `card` (a list of `N=BRANCH`), `from_branch` and `dry_run`, and the
optional `account`, `person`, `review` and `repo`. The account rules and the repository root come from cli.py. Each
batch's reports go to `.colony/reports/<batch>/` in its worktree, and land on the batch branch.

The mode's [gate] keys shape the gate: `check` is "fast" ([project] fast_check for the areas a round touches, every
mode's default) or "full" ([project] checks, the whole suites, which a project turns back on), `review` runs a fresh
reviewer each round (`--review` adds it when false), and `walk` walks the changed screens. The whole suites are left
to CI and to release time. Startup and solo run the reviewer, and solo walks only when `walk` is true; hack runs the
fast check alone. `[gate] paid_checks`, a command whose model calls cost money, runs once in the round that otherwise
passes, only while `[budget] provider_dollars` is above 0 (paid_checks). `colony batch --fast` runs the fast check
once, for the areas its cards touch, with no reviewer, walk or fixers, and opens the pull request when it passes, with
`gate: fast` in its body.

Fast batches. With `[checks] areas`, a round runs only the areas its change touched, through `{areas}` in the check
command, and a round after a fix adds the areas that failed (round_areas). In the related scope, `[checks] scope`, a
round runs the tests for its change and the guards instead, beside the fast check, and `--full` runs the full suite
(checks.round_plan). A pass on the same code with the same command is reused from the ledger, and the first failing
line shows in state.json the moment it streams (checks.py). A failing test whose output names a timeout
or a time limit runs once more by itself with `[checks] rerun`, and counts only when it fails again (rerun_timeouts).
Checks that failed only on type errors in files the batch does not change, on a computer at or past its load limit,
run once more, and the second run's result counts (rerun_stray_type_errors).
The walk runs only when the change touches `[gate] walk_paths`, and a round that skips it says why (walk_skip). It
walks only the screens the changed files feed (`[walk] screens`), with the browser `[walk] browser` names. minutes.md records the minutes each skip saved.
The person's screen checks, `colony checks <here|later|away> [once|loop]` (profile.screen_checks), read at each
round's start (screen_mode), shape the walk: who looks, and how hard the walker looks when it walks. `here`, the
default, has the person walk first: a guide agent opens the changed screen in a visible browser on this computer,
signed in with a test account and never a real one (guide_round), then the round asks the lead and waits
`[gate] walk_after_minutes` for `colony walked`, whose answer stands in for the walker's (person_walk);
`colony walked <name> walker` ends the wait at once and sends the walker. With no answer in time the walker walks
from then on. A round that changes no screen asks no one. While the person is away, by `colony away`, by their quiet
hours or by no prompt typed in a lead or orchestrator session on this computer for walk_after_minutes (person_away),
`here` becomes their away mode, `colony checks away-mode`, and asks no one. `away` has the walker walk and asks no
one; `later` walks nothing and puts each changed screen on the later list the person walks when back (later_add), and
`colony walked` takes a batch's screens off it. The walker's `once` walks until one walk passes and no later round
walks again; `loop` also walks again when a later change touches a screen file. Under every mode a failed walk stays
open, walked again or among each round's findings, until a walk passes or `colony walked <name> pass` passes it
(walk_skip, open_walk_failure).
A batch runs at most MAX_ROUNDS rounds: after the last, each finding still open becomes a card the pull request lists, while failing checks or a failing walk still stop it (carry_over, walk_overridden). An agent that hits its account's rate limit, a 429 that lasts
RATE_LIMIT_GRACE seconds or a message that gives up on it, is stopped and its step runs again on the person's next
account with room (run_agent). Ctrl-C or SIGTERM, or Ctrl-Break on Windows, stops every agent, check and rerun the
batch has running, each in its own process group, and ends the batch at once (stop_on_signal). However a batch ends,
no step stays marked running in its state.json. `colony batch --resume` goes on with a stopped batch in its own worktree: it keeps the rounds it
recorded, merges what the cards' branches gained since, and runs the next round on that change (resume).
A round's findings go back to the builder that owns each card, by its branch, `<builder>/<n>`, when that builder
is live: a `start:` line from the batch's lead with the findings attached and a request id (request_id), and the
round waits up to `[gate] owner_fix_minutes` for a done line from that builder naming that id and a new commit on the
card's branch, then merges the card's branch (owner_fix). A fixer that takes over is recorded and the builder told. The builder fixes them with its
whole context instead of a cold fixer session. A builder that is gone, a line that can't be posted, no done line in
time, a public repo, or `[gate] fixes = "fixers"` gives the card a fixer, as before.
Checks that fail with every card merged, in round 1 or a resumed batch's first round, stop the batch and send each
failing line back to its card's builder, never to a fixer (send_back). Colony runs each fixer's own check on its
commits, and a fix that fails it goes back to its fixer once, then is held (check_fix).

`colony batch --tiny` takes one TINY card (cards.tiny_reasons: predicted size S and a TINY diff) straight through:
the fast check once and one cheap reviewer, the reviewer's model at low effort, with no walk or fixers, and opens
its own pull request, with `gate: tiny` in its body, whose CI gates the merge. A card that is no TINY card, or a
larger diff, falls back to the ordinary batch, and says why (tiny_or_batch).

In hack mode, `colony batch --review --name <n>` with no `--card` reviews the demo build: one fresh reviewer reads
origin/<base> as it stands, beside the fast check, with no fixers, and one line on the board gives the open count and
the report's link (review_demo). Every batch that runs ends with `colony tidy` (tidy_at_end).

Once a batch's pull request opens, each card's quality goes into the self-improving agent's history beside its time
(record_quality): the review's open count in round 1, the rounds a fixer worked on it, and whether a walk failed on
it. With several cards, a card's share is the findings routed to it (route).
"""

from __future__ import annotations

import concurrent.futures as futures
import contextlib
import fnmatch
import json
import os
import queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple

from colony import cards as card_lines
from colony import cli, configs, folders, portable, remote_checks

REPORTS = f"{cli.DIR}/reports"  # each batch's reports folder, inside its worktree
GATES = "gates"  # the gate record, each head commit a batch opened its pull request at (record_gate)
RISKS_PLACE = "- the batch's risk list, from `colony tier` at each round's head"  # a dry run's stand-in
PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")
OPEN = re.compile(r"open:\s*(\d+)\b", re.I)
# A review report's line for one checklist item, `2. security and privacy: 0`, in the block right after `open: N`.
ITEM_COUNT = re.compile(r"^\s*(?:\d+[.)]|[-*])?\s*[A-Za-z][^:]{0,60}:\s*\**(\d+)\**\s*$")
# The review's section for wording findings: each docstring, comment or living-spec line the batch made untrue. They
# stay out of `open: N`, so wording alone never drives a round, and the fixers of a round with counted findings fix
# them too (round_notes), since batch 2026-12-02-gradescope ended with such lines still untrue.
DOCS_NOTES = re.compile(r"^#{1,4}\s*docs notes\b.*$", re.I | re.M)
WALK = re.compile(r"walk:\s*(pass|fail)\b", re.I)
# A walk report's score of one screenshot against one `[gate] taste` rubric item (taste_scores):
# `taste: <screen> <desktop|phone> — <item> — pass|miss — <reason> — <screenshot> — <likely file>`.
TASTE = re.compile(r"^\W*taste:.*?\s[—–]\s+.*?\s[—–]\s+\W*(pass|miss)\b", re.I)
WALK_AFTER = 30  # [gate] walk_after_minutes: how long the person has to walk a changed screen before the walker does
WALK_POLL = 1  # seconds between looks for the person's answer, a file `colony walked` leaves here: a look is free
WALKED = "walked.md"  # where `colony walked` leaves the person's answer for the round waiting on it (person_walk)
GUIDE = re.compile(r"^\s*guide:\s*(ready|sign-in)\b[ \t]*(\S*)", re.I)  # a guide report's first line (parse_guide)
GUIDE_STOP = re.compile(r"^\s*stop:\s*(.+?)\s*$", re.I | re.M)  # the command that stops the guide's stack
FINDING = re.compile(r"^\s*(?:[-*]|\d+[.)])?\s*`?(?P<path>[^\s`:]+):(?P<line>\d+)(?:[-–:]\d+)*`?\s*(?:—|–|--?)\s*(?P<text>\S.*)$")
# A review finding's state. The prompt asks for a leading `open:` or `fixed:` token (STATE_LEAD); reviewers before it
# wrote the state after the finding, after a spaced dash, as `— fixed: …`, `— fixed.`, `— open` or `— still open`
# (STATE_TAIL), or alone after the last sentence, `… the six models. fixed` or `… closed for this batch: fixed`
# (STATE_END). A line whose state none of them reads is open (finding_state).
STATE_LEAD = re.compile(r"^\s*(?:[-*]|\d+[.)])?\s*\**\s*(open|fixed)\**\s*:\s*", re.I)
STATE_TAIL = re.compile(r"\s(?:—|–|--?)\s+\**(still open|not fixed|fixed|open)\b\**(?=\s*(?:[.:;,(]|$))", re.I)
STATE_END = re.compile(r"[.):]\s+(fixed|open)\W*$", re.I)
CARD_REF = re.compile(r"(?<![\w/])#(\d+)\b")  # a card a finding names, such as `#4651 (builder-3/4651) — …`
UNPLACED = "?"  # a Finding's card when the batch could not place it on any card: it goes to the lead (tell_unplaced)
PROSE = "prose"  # read_review's state for a line that is no finding by its form
LEADS_WITH_CARD = re.compile(r"^\s*(?:[-*]|\d+[.)])?\s*[*`]*(?:#\d+|[a-z0-9][a-z0-9.-]*/\d+)\b", re.I)
IMAGE = re.compile(r"\.(png|jpe?g|webp|gif)\b", re.I)
PYTEST_FAILED = re.compile(r"\b(?:FAILED|ERROR)\s+(\S+?\.py)::(\S+)")  # a failed test, or one that errored
PYTEST_ERROR = re.compile(r"\s*ERROR\s+[^\s:]+\.py(::|\s+-\s|\s*$)")  # a test that errored, such as in collection
JS_FAILED = re.compile(r"(?:\bFAIL\b|×|✗)\s+(\S+\.(?:test|spec)\.[cm]?[jt]sx?)(?:\s*>\s*(.+))?")
SPENT = re.compile(r"^\s*spent:\s*\$?(\d+(?:\.\d+)?)\s*$", re.I | re.M)  # a paid check's report of its dollars
MINUTE = re.compile(r"^(\d{1,2}:\d{2})\s+(\S+)\s+(\d+(?:\.\d+)?)(?:\s+\$(\d+(?:\.\d+)?))?")
SAVED = re.compile(r"^(\d{1,2}:\d{2})\s+saved\s+(\S+)\s+(\d+(?:\.\d+)?)(?:\s+\$(\d+(?:\.\d+)?))?")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's empty tree: a diff from it holds every file
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|e2e)/|(^|/)test_[^/]*\.py$|_test\.py$|\.(test|spec)\.[cm]?[jt]sx?$")
MAX_ROUNDS = 3  # the most rounds a batch runs; [gate] max_rounds may lower it
FIX_ROUNDS = 2  # [gate] fix_rounds: the fixes one finding gets on one card before the batch stops on it
TIMING = re.compile(r"time\s?out|timed out|time limit|deadline exceeded", re.I)  # a failure the load may have caused
SECTION = re.compile(r"^\s*([=_-])\1{2,}(.*?)[=_-]*\s*$")  # a section header, such as `=== short test summary info ===`
DETAIL = re.compile(r"^\s*(E\s|→|\w*Error\b)")  # a failure's detail line: pytest's `E`, vitest's `→`, an `Error:`
# A sign of a failure that names no test: make's `*** [lint] Error 1`, a compiler's `error:` or `error TS2322`, npm's
# `npm ERR!`, or a Python traceback.
FAILURE_SIGNAL = re.compile(r"^\S*make(\[\d+\])?: \*\*\*|\berror(\[\w+\])?:|\berror TS\d+|\bError \d+\b|npm ERR!|"
                            r"Traceback \(most recent call last\)", re.I)
# A type checker's error on a file: pyright's `path:9:24 - error:`, mypy's `path:9: error:`, tsc's `path(9,24): error`.
TYPE_ERROR = re.compile(r"^\s*(?P<path>(?:[A-Za-z]:)?[^\s:()]+\.\w+)(?::\d+(?::\d+)?|\(\d+,\d+\))(?: -|:) error\b")
DURATION = re.compile(r"\d+(\.\d+)?m?s\b")  # a duration in a check's line, such as 3s or 120ms, which varies by run
RERUN_MAX = 10  # a run with more failing tests than this reruns none of them
RERUN_SECONDS = 600  # one test's rerun past this counts as failed again
FIX_LINES = 5  # the failing lines of a fixer's check that go back to it, and to the reports
QUEUE_SECONDS = 3  # a shorter wait for a check slot shows as 0.0 minutes, so minutes.md writes no queue line
STEP_KIND = re.compile(r"^(.+?)(?:-r\d+\b.*)?$")  # a minutes.md step's kind: its name before its round
# The owner path's lines inside its `owner-r<round>-<card>` interval (owner_minutes, owner_fix, hand_to_fixer): shown
# apart in the minutes table and never added to its total, which `owner` already holds.
OWNER_DETAIL = ("owner-wait", "owner-work", "owner-retry", "owner-fallback")
RATE_LIMIT = re.compile(r"rate_limit_error|exceed your account's rate limit|\brate[ _]limit(ed)?\b", re.I)
# A Claude subscription's limit, as Claude Code words it at the start of its message: "You've hit your limit · resets
# 3pm", "Claude AI usage limit reached|<time>", "5-hour limit reached ∙ resets 3pm".
SUBSCRIPTION_LIMIT = re.compile(r"^\W*(you['’]ve hit your (\w+ )?limit\b|(claude (ai )?)?usage limit reached\b|"
                                r"[\w -]{0,30}\blimit reached\b.{0,80}\bresets?\b)", re.I)
RATE_LIMIT_GRACE = 300  # seconds an agent may wait on its account's rate limit before the step moves accounts
STALL_SECONDS = 1200  # an agent that prints nothing this long has hung, and its run ends as failed
FIXER_SILENT_SECONDS = 300  # a fixer with no output and no new commit this long is stopped, and its round goes on
BROWSERS = ("playwright", "agent-browser")  # [walk] browser
WALK_MODEL = "sonnet"  # [walk] model: a check walk's model, smaller than a taste pass's (walk_model)


class Finding(NamedTuple):
    """One problem for a fixer: the file it is in (empty when unknown), its line (0 when unknown), what is wrong, who
    found it (review, walk or checks; empty from the parsers, which gate fills in), and the card it is about when the
    finding names one rather than a file ("" routes it by its file, UNPLACED sends it to the lead)."""

    path: str
    line: int
    text: str
    source: str = ""
    card: str = ""


class Stop(Exception):
    """A stop rule fired; the message says why."""


class Refused(Stop):
    """A `--resume` refused before the batch's saved state is loaded: the stop leaves state.json and the reports as
    they are, since this run's state is empty, and writing it would drop the batch's cards and its result (#337)."""


class Silent(Exception):
    """A fixer went silent, with no output and no new commit for FIXER_SILENT_SECONDS, and was stopped."""


# Pure helpers


def fill(template: str, **values) -> str:
    """Replace each `{name}` in a prompt template with its value, raising KeyError for a placeholder with no value."""

    def value(match: re.Match) -> str:
        if match[1] not in values:
            raise KeyError(f"the template needs a value for {{{match[1]}}}")
        return str(values[match[1]])

    return re.sub(r"\{(\w+)\}", value, template)


def classify_conflict(paths, generated_globs) -> str:
    """Class a merge conflict as "generated" when every conflicted path matches a generated glob, else "other"."""
    paths = list(paths)
    if paths and all(any(fnmatch.fnmatchcase(p, g) for g in generated_globs) for p in paths):
        return "generated"
    return "other"


def _first_line(text: str) -> str:
    """Return a report's first non-blank line, without Markdown emphasis or heading marks around it."""
    return next((line.strip().strip("`*# ") for line in text.splitlines() if line.strip()), "")


def parse_open(text: str) -> int | None:
    """Read `open: N`, the confirmed problems still open, from a review report's first line, or None when it is not there.

    The checklist's item lines right after it count too: when they add up to more than N, their sum is the count, so
    an item the reviewer counted, such as one untrue docstring under docs, still keeps the batch from ending."""
    match = OPEN.match(_first_line(text))
    if not match:
        return None
    lines = [line for line in text.splitlines() if line.strip()][1:]
    items = 0
    for line in lines:
        item = ITEM_COUNT.match(line)
        if not item:
            break
        items += int(item[1])
    return max(int(match[1]), items)


def split_notes(text: str) -> tuple[str, str]:
    """A review report as its counted part and its docs notes (DOCS_NOTES), the section that runs to the next heading
    or the end; the notes are "" when the report has none."""
    found = DOCS_NOTES.search(text)
    if not found:
        return text, ""
    rest = text[found.end():]
    end = re.search(r"^#{1,4}\s", rest, re.M)
    return text[:found.start()] + (rest[end.start():] if end else ""), rest[:end.start()] if end else rest


def parse_walk(text: str) -> str | None:
    """Read `walk: pass` or `walk: fail` from a walk report's first line, or None when it is not there."""
    match = WALK.match(_first_line(text))
    return match[1].lower() if match else None


def finding_state(line: str) -> str | None:
    """A review line's state, "open" or "fixed", from its leading token (STATE_LEAD), else the last state after a
    spaced dash (STATE_TAIL), else a state alone at its end (STATE_END); None when it names none. `still open` and
    `not fixed` are open."""
    found = STATE_LEAD.match(line)
    if found is None:
        tails = list(STATE_TAIL.finditer(line))
        found = tails[-1] if tails else STATE_END.search(line)
    if found is None:
        return None
    return "fixed" if found[1].lower() == "fixed" else "open"


def card_named(line: str, cards: dict[str, str]) -> str:
    """The batch card a line names, by its number (`#4651`) or its branch (`builder-3/4651`), first one first; ""
    when it names none of the batch's cards."""
    for number in CARD_REF.findall(line):
        if number in cards:
            return number
    return next((card for card, branch in cards.items() if branch and re.search(
        rf"(?<![\w/.-]){re.escape(branch.removeprefix('origin/'))}(?![\w/.-])", line)), "")


def finding_words(text: str) -> str:
    """A finding's words without the state a reviewer wrote after them and what follows it (STATE_TAIL, STATE_END),
    so `x — fix it` and `x — fix it — fixed (…)` read as the same finding."""
    tails = list(STATE_TAIL.finditer(text))
    cut = tails[-1].start() if tails else (found.start() if (found := STATE_END.search(text)) else len(text))
    return " ".join(text[:cut].split()).rstrip(" .")


def read_review(text: str, cards: dict[str, str]) -> list[tuple[Finding, str | None]]:
    """Each line of a review report's counted part after its first, with its state (finding_state), as a Finding:
    `path:line — …` by its file; one that names no file but starts with a batch card or is marked with a state, such
    as `#4651 (builder-3/4651) — no reproduction recorded …`, with the card it names (card_named), else UNPLACED; and
    every other line, prose such as `No new findings.`, with the card it names or UNPLACED and the state PROSE, so
    the caller decides whether the reviewer's count needs it. A finding with no state is open. The checklist's count
    lines, headings and blank lines are left out. Lines at one file and line are one finding, with its first words and
    its last marked state, when their words are the same (finding_words) or neither is marked fixed; a line marked fixed with other
    words is another finding, so a carried finding marked fixed never hides a new one at the same place."""
    found: dict[tuple, tuple[Finding, str | None]] = {}
    for raw in (text.split("\n## Checks", 1)[0]).splitlines()[1:]:
        if not raw.strip() or re.match(r"\s*#{1,6}\s", raw) or ITEM_COUNT.match(raw):
            continue
        state, line = finding_state(raw), STATE_LEAD.sub("", raw, count=1)
        match = FINDING.match(line)
        if match and ("/" in match["path"] or "." in match["path"]):
            key = (match["path"].strip("*"), match["line"])
            finding = Finding(key[0], int(match["line"]), match["text"].strip())
        else:
            card = card_named(line, cards)
            finding = Finding("", 0, line.strip(), card=card or UNPLACED)
            key = (finding.card, finding.text)
            if state is None and not (card and LEADS_WITH_CARD.match(line)):
                state = PROSE  # no file, no state, and no card it starts with: a sentence, until the count needs it
        same = next((at for at, (was, was_state) in found.items() if at[0] == key and (
            finding_words(was.text) == finding_words(finding.text) or (state != "fixed" and was_state != "fixed"))),
            None)
        if same is not None:  # read twice, such as carried and then summed up: its first words, its last marked state
            finding, state = found[same][0], state if state not in (None, PROSE) else found[same][1]
        found[same or (key, len(found))] = (finding, state)
    return list(found.values())


def parse_findings(text: str) -> list[Finding]:
    """Read each `path:line — what is wrong — …` line of a review report, leaving out earlier findings marked fixed
    (read_review)."""
    return [f for f, state in read_review(text, {}) if f.path and state != "fixed"]


def taste_scores(text: str) -> list[str]:
    """The verdict of each `taste:` line of a walk report, "pass" or "miss", in order (TASTE)."""
    return [match[1].lower() for raw in text.splitlines() if (match := TASTE.match(raw))]


def taste_key(item: str) -> str:
    """A rubric item as a `taste:` line is matched to it: its words, in lower case, without punctuation, and without a
    numbered item's number, which a `taste:` line may copy or leave out."""
    return " ".join(re.findall(r"\w+", re.sub(r"^\W*\d+[.)]\s+", "", item).lower()))


def taste_lines(text: str) -> list[tuple[str, str, list[str], int]]:
    """Each `taste:` line of a walk report (TASTE), in order, as its screen, its width, its parts between spaced
    dashes, and the index of its pass or miss part: the first one after the item that starts with pass or miss, so
    an item that holds a spaced dash of its own, such as `No raw data — show words`, is read whole."""
    found = []
    for raw in text.splitlines():
        if not TASTE.match(raw):
            continue
        parts = [part.strip(" `*") for part in re.split(r"\s+[—–]\s+", raw.strip())]
        verdict = next(at for at in range(2, len(parts)) if re.match(r"\W*(pass|miss)\b", parts[at], re.I))
        screen, _, width = re.sub(r"^\W*taste:\s*", "", parts[0], flags=re.I).rpartition(" ")
        found.append((screen.strip(), width.lower(), parts, verdict))
    return found


def taste_scored(text: str) -> set[tuple[str, str, str]]:
    """The (screen, width, item) each `taste:` line of a walk report scores, pass or miss, with the item as taste_key
    reads it: the line's text from its screen and width up to its pass or miss part (taste_lines)."""
    return {(screen, width, taste_key(" ".join(parts[1:verdict])))
            for screen, width, parts, verdict in taste_lines(text)}


def taste_shots(text: str) -> list[tuple[str, str, str]]:
    """The (screen, width, screenshot) of each `taste:` line of a walk report that names one, in order, with the
    screenshot as the line names it: its first part after the pass or miss part that names an image."""
    return [(screen, width, shot) for screen, width, parts, verdict in taste_lines(text)
            if (shot := next((part for part in parts[verdict + 1:] if IMAGE.search(part)), ""))]


def taste_files(b: "Batch") -> list[Path]:
    """The screenshots the batch's walk reports score in `taste:` lines (taste_shots) that are in its reports
    folder, found by their file name there, so they go to the batch's shots branch (save_shots)."""
    names = {Path(shot.replace("\\", "/")).name for report in sorted(b.reports.glob("walk-*.md"))
             for _, _, shot in taste_shots(report.read_text(encoding="utf-8", errors="replace"))}
    return [b.reports / name for name in sorted(names) if (b.reports / name).is_file()]


def taste_result(walk: str, text: str, items: list[str] | None) -> tuple[str, list[Finding]]:
    """A walk's result with the taste rubric applied: a `taste:` miss fails the walk like a blocker, even one whose
    report says `walk: pass`. With `items`, the `[gate] taste` rubric's items the walker had to score, a passing walk
    fails too unless each screen its `taste:` lines name has every item scored at both desktop and phone width, and
    one with no `taste:` line at all fails, since it skipped the scoring. Returns the result and, for a walk the
    rubric failed, the findings that stand in when no miss line parses (parse_walk_failures): one for each score the
    walker left out."""
    scores = taste_scores(text)
    if walk == "pass" and "miss" in scores:
        return "fail", []
    if walk != "pass" or not items:
        return walk, []
    if not scores:
        return "fail", [Finding("", 0, "the walker scored no screenshot against the [gate] taste rubric")]
    scored = taste_scored(text)
    missing = [Finding("", 0, f'the walker didn\'t score "{item}" on {width} for {screen}')
               for screen in dict.fromkeys(screen for screen, _, _ in sorted(scored))
               for width in ("desktop", "phone") for item in items
               if (screen, width, taste_key(item)) not in scored]
    return ("fail", missing) if missing else ("pass", [])


HEADING = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")  # a Markdown heading, its level and its words
FENCE = re.compile(r"^\s*(```|~~~)")  # a code fence's opening or closing line, inside which no line is a heading
LIST_LINE = re.compile(r"^( *)(?:[-*]\s+(\S.*)|(\d+[.)]\s+\S.*))$")  # its indent, and a bullet's words or a numbered line


def rubric_section(text: str, heading: str) -> list[str] | None:
    """The lines of `text` under the heading whose words are `heading`, matched without regard to case, down to the next
    heading of the same or a higher level; None when no heading matches. A `#` line inside a code fence is no heading."""
    want, level, found, fenced = heading.strip().lower(), 0, None, False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        head = None if fenced else HEADING.match(line)
        if found is not None and head and len(head[1]) <= level:
            break
        if found is not None:
            found.append(line)
        elif head and head[2].strip().lower() == want:
            level, found = len(head[1]), []
    return found


def section_items(lines: list[str]) -> list[str]:
    """The rubric items of a section's lines: its list lines, `- `, `* ` or `N. `, outside code fences and at the
    section's shallowest list indent, so a nested example or a fenced sample is no item. A numbered item keeps its
    number, since items refer to each other by number, as in "lines 1 to 13"."""
    found, fenced = [], False
    for line in lines:
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (m := LIST_LINE.match(line.expandtabs(4))):
            found.append((len(m[1]), (m[2] or m[3]).strip()))
    top = min((indent for indent, _ in found), default=0)
    return [item for indent, item in found if indent == top]


def rubric_items(b: Batch, key: str) -> tuple[str, list[str]] | None:
    """`[gate] <key>`, a taste rubric, as its setting and its items, read in the walk checkout at the round's head;
    None when unset. A setting of `<file>#<heading>` reads the top-level list lines under that heading (rubric_section,
    section_items); a bare `<file>` reads each `- ` or `* ` line of the whole file. A file, a heading or a list that
    is missing stops the batch, since a walk scored against nothing would pass every screen."""
    setting = str(b.config["gate"].get(key) or "").strip()
    if not setting:
        return None
    path, sep, heading = setting.partition("#")
    file = Path(path.strip()).expanduser()
    file = file if file.is_absolute() else (b.walk_wt if b.walk_wt.exists() else b.root) / file  # a dry run has none
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as e:
        raise Stop(f"[gate] {key} names {path.strip()}, which can't be read in the walk checkout: {e}") from e
    if sep:
        lines = rubric_section(text, heading)
        if lines is None:
            raise Stop(f"[gate] {key} names {setting}, but {path.strip()} has no heading {heading.strip()!r}")
        items = section_items(lines)
    else:
        items = [m[1].strip() for m in re.finditer(r"^\s*[-*]\s+(\S.*)$", text, re.M)]
    if not items:
        line = "list line, `- <item>` or `1. <item>`," if sep else "`- <item>` line"
        raise Stop(f"[gate] {key} names {setting}, which lists no rubric item: write one {line} for each")
    return setting, items


def has_redesign(b: Batch) -> bool:
    """Whether a card of the batch has a `Redesign:` line (cards.REDESIGN), read from GitHub once per batch. A card
    that can't be read counts as no redesign, with a note, so the batch still scores the `[gate] taste` items."""
    if b.redesign is None:
        from colony import wait

        b.redesign = False
        for card in b.cards:
            try:
                found = card_lines.cardless_card(b.config, card) if card_lines.is_cardless(card) else json.loads(
                    wait.gh("issue", "view", card, "--repo", b.project["repo"], "--json", "body") or "{}")
            except (cli.ColonyError, ValueError, OSError) as e:
                print(f"colony batch {b.name}: card {card_lines.label(card)} could not be read, so it counts as no "
                      f"redesign and [gate] taste_redesign doesn't apply to it: {e}", flush=True)
                continue
            if card_lines.REDESIGN.search(found.get("body") or ""):
                b.redesign = True
                break
    return b.redesign


def taste_rubric(b: Batch) -> tuple[str, list[str]] | None:
    """`[gate] taste`, the project's taste rubric, as its setting and its items (rubric_items), with the items of
    `[gate] taste_redesign` after them when a card of the batch is a redesign (has_redesign); None when taste is
    unset. Both settings are read in every batch, so a wrong taste_redesign stops the first batch, not the first
    redesign."""
    found = rubric_items(b, "taste")
    if found is None:
        return None
    setting, items = found
    redesign = rubric_items(b, "taste_redesign")
    if redesign and has_redesign(b):
        more, extra = redesign
        return f"{setting} and {more}", items + [item for item in extra if item not in items]
    return setting, items


def taste_text(b: Batch) -> str:
    """The walker prompt's taste section: a desktop and a phone screenshot of each changed screen, each scored
    against every `[gate] taste` rubric item, one `taste:` line each (taste_scores); empty with no rubric."""
    found = taste_rubric(b)
    if found is None:
        return ""
    path, items = found
    listed = "\n".join(f"- {item}" for item in items)
    return (f"Taste: score how each changed screen reads and looks against the project's taste rubric, {path}. Take a "
            f"desktop 1280×800 and a phone 390×844 screenshot of each changed screen, in light, and save them in "
            f"{b.reports}. For each screenshot, write one line per rubric item in your report, after the failures, as "
            f"`taste: <screen> <desktop|phone> — <item> — pass|miss — <reason> — <screenshot path> — <likely file>`, "
            f"with the item in the rubric's own words. A miss fails the walk like a blocker: the first line is then "
            f"`walk: fail`. So does an item left unscored on either screenshot of a screen. The rubric's items:\n{listed}")


def parse_walk_failures(text: str) -> list[Finding]:
    """Read each `flow — what happened — screenshot — likely file` line of a walk report, using the likely file as the
    path. A `taste:` line is a failure only when it scores a miss (taste_scores). A line in another form with a
    spaced dash, such as one with no screenshot, is kept whole with the card UNPLACED, for gate to place by the card
    it names or send to the lead, never dropped."""
    found = []
    for raw in text.splitlines()[1:]:
        scored = TASTE.match(raw)
        if scored and scored[1].lower() != "miss":
            continue
        parts = [part.strip(" `*-") for part in re.split(r"\s+[—–]\s+", raw.strip())]
        if len(parts) < 3 or not any(IMAGE.search(part) for part in parts):
            if len(parts) >= 2 and not raw.lstrip().startswith("#"):  # a failure in another form: kept, never dropped
                found.append(Finding("", 0, raw.strip(), card=UNPLACED))
            continue
        place = re.fullmatch(r"([^\s:]+?)(?::(\d+))?", parts[-1])
        if place and not IMAGE.search(parts[-1]) and ("/" in place[1] or "." in place[1]):
            found.append(Finding(place[1], int(place[2] or 0), raw.strip()))
        else:
            found.append(Finding("", 0, raw.strip()))
    return found


def parse_check_failures(output: str) -> list[Finding]:
    """Read each failing test name from a check run's output, or one finding naming the failed checks when none parses."""
    found, seen = [], set()
    for raw in output.splitlines():
        if match := PYTEST_FAILED.search(raw):
            finding = Finding(match[1], 0, f"failing test {match[1]}::{match[2]}")
        elif match := JS_FAILED.search(raw):
            finding = Finding(match[1], 0, f"failing test {match[1]}" + (f" > {match[2].strip()}" if match[2] else ""))
        else:
            continue
        if finding.text not in seen:
            seen.add(finding.text)
            found.append(finding)
    if not found:
        fails = [line.strip() for line in output.splitlines() if line.startswith("FAIL")]
        last = [line.strip() for line in output.splitlines() if line.strip()][-1:]
        found.append(Finding("", 0, "checks failed: " + "; ".join(fails[:5] or last or ["no output"])))
    return found


def owner_of(path: str, card_branches, repo, base: str | None = None) -> str:
    """Name the card whose branch made the newest commit to path since base, falling back to the first card.

    base defaults to the point all the card branches share.
    """
    branches = dict(card_branches)
    cards = list(branches)
    if not path or len(cards) < 2:
        return cards[0]
    base = base or _git(repo, "merge-base", "--octopus", *branches.values(), check=False)
    best, newest = cards[0], -1
    for card, branch in branches.items():
        stamp = _git(repo, "log", "-1", "--format=%ct", f"{base}..{branch}", "--", path, check=False)
        if stamp.isdigit() and int(stamp) > newest:
            best, newest = card, int(stamp)
    return best


def fast_gate(config: dict) -> bool:
    """Whether the gate runs the fast check, `[gate] check = "fast"` (every mode's default), instead of the whole
    suites, `[project] checks`, which `[gate] check = "full"` turns back on."""
    return config["gate"]["check"] == "fast"


def fast_check(project: dict) -> str:
    """The fast check's command: [project] fast_check, else the full checks."""
    return project.get("fast_check") or project["checks"]


def provider_dollars(config: dict) -> float:
    """The dollars the app's own checks may spend on model calls, [budget] provider_dollars, 0 when unset."""
    return float(config.get("budget", {}).get("provider_dollars") or 0)


def trailer(config: dict) -> str:
    """The line every commit and pull request the runners make ends with: [project] trailer, else the fixer's
    Assisted-by line."""
    return config["project"].get("trailer") or f"Assisted-by: claude-code:{config['roles']['fixer']['model']}"


def main_checkout(root: Path) -> Path | None:
    """The repo's main checkout, which every worktree of it shares: the folder that holds its .git."""
    run = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root, capture_output=True, text=True)
    if run.returncode or not run.stdout.strip():
        return None
    common = Path(run.stdout.strip())
    common = common if common.is_absolute() else (root / common).resolve()
    return common.parent if common.name == ".git" else None


def env_file(config: dict, root: Path, strict: bool = False) -> Path | None:
    """[project] check_env_file: an absolute path, else the file in `root`, else in the repo's main checkout, since
    a worktree, such as a helper's or the merge's, has no copy of an untracked file such as .env.local. None when
    the setting is empty. A computer sets its own in .colony/colony.local.toml, over the team's. When the team's file
    is missing here, this computer's own checks run without it and say so once (env_note), since the path may name
    another computer's folder. A missing file is a ColonyError when this computer's own value names it, a typo here,
    or when `strict`: a host declines another computer's checks without it (remote_checks.run_here), since the file
    can carry private test database settings that a run without them would miss."""
    named = config["project"].get("check_env_file")
    if not named:
        return None
    path = Path(named).expanduser()
    main = main_checkout(root)
    places = [path] if path.is_absolute() else list(dict.fromkeys([root / path, *([main / path] if main else [])]))
    found = next((place for place in places if place.is_file()), None)
    if found is None:
        where = ' nor '.join(str(place.parent) for place in places)
        if not strict and not set_here():
            env_note(f"[project] check_env_file names {named}, which is in neither {where}, so the checks run "
                     f"without it; set this computer's own under [project] in {cli.DIR}/{configs.LOCAL}")
            return None
        if strict and not set_here():
            raise cli.ColonyError(f"[project] check_env_file names {named}, which is in neither {where}: put it "
                                  f"there, or set this computer's own under [project] in {cli.DIR}/{configs.LOCAL}")
        raise cli.ColonyError(f"[project] check_env_file in {cli.DIR}/{configs.LOCAL} names {named}, which is in "
                              f"neither {where}: put it there, or fix the path")
    return found


def env_needed_by(config: dict, areas) -> str:
    """What in a check of `areas` needs [project] check_env_file, for a host's "can't run here": every check while
    `[project] check_env_areas` names no area, as before that setting; every area when the request names none, since
    its command then runs them all; else the first of `areas` the setting names. Empty when the check needs no env
    file, so a host without the file runs it (remote_checks.run_here)."""
    named = config["project"].get("check_env_areas") or []
    if not named or not isinstance(named, list):
        return "every check ([project] check_env_areas names no area)"
    if not areas:
        return "a check of every area"
    return next((f"the {area} area" for area in areas if area in named), "")


def set_here() -> bool:
    """Whether this computer's own .colony/colony.local.toml sets [project] check_env_file."""
    try:
        layers = configs.local_layers(cli.config_path())
        return any("check_env_file" in configs.read(layer).get("project", {}) for layer in layers)
    except (cli.ColonyError, OSError):
        return False


noted: set[str] = set()  # the notes env_note printed in this process


def env_note(text: str) -> None:
    """Print one note on stderr, once per process: a check run reads the env file more than once."""
    if text not in noted:
        noted.add(text)
        print(f"{cli.NAME}: note: {text}.", file=sys.stderr, flush=True)


def checks_env(config: dict, root: Path) -> dict:
    """The environment for the checks: check_env_file's values (env_file) added, and provider keys dropped at a zero
    budget."""
    env = dict(os.environ)
    if (found := env_file(config, root)) is not None:
        for line in found.read_text().splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and key and not key.startswith("#"):
                env[key.strip()] = value.strip().strip("'\"")
    if not config.get("budget", {}).get("provider_dollars"):
        for key in PROVIDER_KEYS:
            env.pop(key, None)
    return env


def minutes_table(lines) -> str:
    """Sum `HH:MM step minutes [$cost]` lines per kind of step (STEP_KIND: the name before its round, such as
    `checks` for `checks-r2` and `checks-queue` for `checks-queue-r2`) into a Markdown table,
    then the owner path's lines inside its own interval (OWNER_DETAIL) below the total and outside it, then the
    `HH:MM saved step minutes [$cost]` lines the same way, as what the skipped and narrowed steps saved."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    rows: dict[str, list[float]] = {}
    saved: dict[str, list[float]] = {}
    inside: dict[str, list[float]] = {}
    for line in lines:
        match = SAVED.match(line.strip()) or MINUTE.match(line.strip())
        if match:
            kind = STEP_KIND.match(match[2])[1]
            held = saved if match.re is SAVED else inside if kind in OWNER_DETAIL else rows
            row = held.setdefault(kind, [0, 0.0, 0.0])
            row[0] += 1
            row[1] += float(match[3])
            row[2] += float(match[4] or 0)
    table = ["| Step | Runs | Minutes | Priced use |", "| --- | ---: | ---: | ---: |"]
    table += [f"| {kind} | {runs:.0f} | {mins:.1f} | ${cost:.2f} |" for kind, (runs, mins, cost) in rows.items()]
    totals = [sum(row[i] for row in rows.values()) for i in range(3)]
    table.append(f"| **total** | {totals[0]:.0f} | {totals[1]:.1f} | ${totals[2]:.2f} |")
    table += [f"| within owner: {kind.removeprefix('owner-')} | {runs:.0f} | {mins:.1f} | ${cost:.2f} |"
              for kind, (runs, mins, cost) in inside.items()]
    if saved:
        table += [f"| saved: {kind} | {runs:.0f} | {mins:.1f} | ${cost:.2f} |" for kind, (runs, mins, cost) in saved.items()]
        totals = [sum(row[i] for row in saved.values()) for i in range(3)]
        table.append(f"| **saved** | {totals[0]:.0f} | {totals[1]:.1f} | ${totals[2]:.2f} |")
    return "\n".join(table)


# Shelling out


def _run(cmd: list[str], cwd, check: bool = True, env=None) -> subprocess.CompletedProcess:
    """Run one command given as a list and capture its text output; raise Stop when check is set and it fails."""
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and proc.returncode:
        raise Stop(f"`{shlex.join(cmd[:3])}` failed: {(proc.stderr or proc.stdout).strip()[-600:]}")
    return proc


def _git(cwd, *args: str, check: bool = True) -> str:
    """Run one git command in cwd and return its stripped output."""
    return _run(["git", *args], cwd, check).stdout.strip()


WORKTREE_ADD = threading.Lock()  # one `git worktree add` at a time in this process (add_worktree)


def add_worktree(root: Path, path: Path, *options: str, start: str) -> None:
    """Make a worktree of the clone at root, one at a time across the batch's threads. `git worktree add` reads every
    worktree's folder under .git/worktrees, and one that another add is still making has no commondir yet, so
    parallel adds, such as a round's fixers, fail with git's "failed to read .git/worktrees/<name>/commondir"."""
    with WORKTREE_ADD:
        _git(root, *folders.worktree_arguments(root, path, *options, start=start))


def matches(path: str, patterns) -> bool:
    """Say whether a path matches any pattern: a glob when it holds `*`, `?` or `[`, else a path prefix."""
    return any(fnmatch.fnmatchcase(path, p) if any(c in p for c in "*?[") else path.startswith(p) for p in patterns)


def _touches(paths: list[str], patterns: list[str]) -> bool:
    """Say whether any path matches any of the patterns (matches)."""
    return any(matches(path, patterns) for path in paths)


def check_areas(config: dict) -> dict[str, list[str]]:
    """`[checks] areas`: each check area's name and the paths that are its, in the file's order; empty when unset."""
    return dict(config.get("checks", {}).get("areas") or {})


def areas_of(config: dict, paths, checked: bool = False) -> list[str]:
    """The check areas a change to `paths` touches, in `[checks] areas` order. A path under `[checks] skip` touches
    none, such as a docs page; a path no area names touches every area, so an unknown file never goes unchecked. With
    `checked`, for planning a check, it touches none: its folder's own tests check it, else every area's check does
    (outside_areas, checks.scoped)."""
    areas, skip, touched = check_areas(config), config.get("checks", {}).get("skip") or [], set()
    for path in paths:
        if matches(path, skip):
            continue
        mine = {name for name, patterns in areas.items() if matches(path, patterns)}
        touched |= mine or (set() if checked else set(areas))
    return [name for name in areas if name in touched]


def outside_areas(config: dict, paths) -> list[str]:
    """The paths no check area names and `[checks] skip` leaves in, when the repo names areas: no area's check covers
    them."""
    areas, skip = check_areas(config), config.get("checks", {}).get("skip") or []
    return [path for path in paths if areas and not matches(path, skip)
            and not any(matches(path, patterns) for patterns in areas.values())]


def check_command(config: dict, cmd: str, areas: list[str] | None) -> str:
    """The check command with `{areas}` filled in: `[checks] all` when every area runs and it is set, else the areas'
    names joined by spaces. A command without `{areas}`, or a batch with no areas (None), runs as it is."""
    if areas is None or "{areas}" not in cmd:
        return cmd
    every = config.get("checks", {}).get("all") or ""
    words = every if every and set(areas) == set(check_areas(config)) else " ".join(areas)
    return cmd.replace("{areas}", words)


def every_area(config: dict, cmd: str) -> str:
    """A check command run for every check area (check_command), as the demo review, a retro and hack mode's merge
    run it."""
    return check_command(config, cmd, list(check_areas(config)))


# A check's output that only says NOT RUN ran nothing: a NOT RUN line, and no line that reports a check that ran, such
# as a PASS or FAIL line, TAP's ok or not ok, or a test runner's `12 passed`.
NOT_RUN = re.compile(r"^\W*NOT RUN\b", re.M)
RAN = re.compile(r"^\W*(PASS|PASSED|FAIL|FAILED|ERROR|ok|not ok)\b|\b\d+ (passed|failed)\b", re.M)
NOT_RUN_EXIT = 2  # `colony fast-check`'s exit code when nothing was checked (checks.run_fast_check)
ONLY_NOT_RUN = "its output only says NOT RUN: "  # starts the result line of a check run that checked nothing


def ran_nothing(output: str) -> bool:
    """Whether a check's output only says NOT RUN, so the check counts as not run even when it exited 0."""
    return bool(NOT_RUN.search(output)) and not RAN.search(output)


def branch_changes(root: Path, base: str) -> list[str]:
    """The files a branch changes against origin/<base>: its commits since it forked, its uncommitted edits and its
    new untracked files, as paths from the repo's top."""
    fork = _git(root, "merge-base", f"origin/{base}", "HEAD")
    changed = _git(root, "diff", "--name-only", fork).splitlines()
    changed += _git(root, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted({path for path in changed if path})


def test_id(finding: Finding) -> str:
    """The test a check finding names, as its output named it (`path::name` for pytest, the file for a JS runner), or
    an empty string for a finding that names no test."""
    text = finding.text.removeprefix("failing test ")
    return "" if text == finding.text else text.split(" > ")[0]


def indent(line: str) -> int:
    """How far a line is indented."""
    return len(line) - len(line.lstrip())


def failure_lines(output: str) -> tuple[list[str], dict[int, list[int]], list[str]]:
    """Read a check run's output: its lines; each line that names a failing test (parse_check_failures' patterns),
    with the detail lines under it; and the section header each line sits in, or "". A test's detail lines follow it,
    indented deeper or marked as details (DETAIL), up to a blank line, a section header or the next test line, such as
    pytest's `E   Failed: Timeout` or vitest's `→ Test timed out in 5000ms.`"""
    lines = output.splitlines()
    tests = [i for i, line in enumerate(lines) if PYTEST_FAILED.search(line) or JS_FAILED.search(line)]
    headers, header, depth = [], "", 0
    for line in lines:
        if section := SECTION.match(line):
            header, depth = section[2].strip(), indent(line)
        elif line.strip() and indent(line) < depth:
            header, depth = "", 0  # a line further out ends the section
        headers.append(header)
    blocks = {}
    for i in tests:
        block = []
        for j in range(i + 1, len(lines)):
            line = lines[j]
            if PYTEST_FAILED.search(line) or JS_FAILED.search(line) or not line.strip() or \
                    SECTION.match(line) or not (indent(line) > indent(lines[i]) or DETAIL.match(line)):
                break
            block.append(j)
        blocks[i] = block
    return lines, blocks, headers


def other_failures(output: str, tests: set[str]) -> list[str]:
    """The failures in a check run's output that none of `tests` explains: each top-level `FAIL <step>` line whose
    indented lines below it name none of them, each test runner `ERROR` line, and each failure signal outside the
    failing tests' own lines (FAILURE_SIGNAL), such as make's `*** [lint] Error 1`. Output that names no failing test
    and no `FAIL` step can't be accounted for, so it counts as a failure of its own."""
    lines, blocks, _ = failure_lines(output)
    own = {i for test, block in blocks.items() for i in (test, *block)}
    found, block, head = [], [], None

    def close() -> None:
        if head is not None and not any(test in line for line in [head, *block] for test in tests):
            found.append(head.strip())

    for i, line in enumerate(lines):
        if PYTEST_ERROR.match(line) and not any(test in line for test in tests):
            found.append(line.strip())
        elif i not in own and not line.startswith(("FAIL", "PASS")) and FAILURE_SIGNAL.search(line):
            found.append(line.strip())
        if line[:1].isspace() or not line.strip():
            block.append(line)
            continue
        close()
        head, block = (line, []) if line.startswith("FAIL") else (None, [])
    close()
    if not blocks and not any(line.startswith("FAIL") for line in lines):
        found.append("the output names no failing test or step")
    return list(dict.fromkeys(found))


def walk_skip(settings: dict, rounds: list[dict], changed: list[str], screens: str = "here") -> str:
    """Why this round skips the walk, or "" when it walks: when an earlier walk's failure is still open
    (open_walk_failure), or the change touches `[gate] walk_paths`, every path when that is empty. With the person's
    screen checks `once` (profile.screen_checks), a round after one whose walk passed never walks again; a failed walk
    is walked again under every mode until a walk passes, since `once` limits how often the browser runs and never
    turns a failure into a pass. With `later`, a round that would walk walks nothing, and says its screens wait in the
    later list (LATER_SKIP); a failure still open then stays among the round's findings (gate).

    Once a walk has passed, a later round walks only when its change touches a screen file under walk_paths, one
    ending in a screen_suffixes entry (".tsx" and ".css" by default), so a fix that only moves code does not wait
    on a second walk of the same screens.
    """
    if not settings.get("walk"):
        return settings.get("walk_off") or WALK_OFF
    reason = _walk_skip(settings, rounds, changed, screens)
    return LATER_SKIP if not reason and screens == "later" else reason


LATER_SKIP = (f"screen checks are later (`{cli.NAME} checks`): the changed screens wait in the later list for the "
              "person")
WALK_OFF = "[gate] walk is off"
FAST_WALK_OFF = f"`{cli.NAME} batch --fast` runs no walk"  # from_args turns the walk off for --fast and --tiny
TINY_WALK_OFF = f"`{cli.NAME} batch --tiny` runs no walk"
# Each rule that skips a walk (walk_skip), by a short name the reports and `colony stats --batches` count, and the
# words its reason starts with.
SKIP_RULES = (("walk-off", WALK_OFF), ("fast", FAST_WALK_OFF), ("tiny", TINY_WALK_OFF), ("later", LATER_SKIP),
              ("once", "screen checks are once"), ("no-screen-file", "a walk passed, and this change touches no screen"),
              ("walk-paths", "this change touches none of [gate] walk_paths"))


def skip_rule(reason: str) -> str:
    """The short name of the rule that gave walk_skip's reason (SKIP_RULES), or "other" for a reason none starts,
    such as a test's own."""
    return next((rule for rule, words in SKIP_RULES if reason.startswith(words)), "other")


def walk_word(x: dict, full: bool = True) -> str:
    """A round's walk in the reports: pass, fail, the person's pass of a failed walk, or skipped with the rule that
    skipped it (skip_rule) and, when `full`, its reason; a round from before Colony 0.20 keeps no reason."""
    if x.get("walk_override"):
        return f"{x['walk']} (the person passed {'it' if x['walk'] == 'fail' else 'the open failed walk'})"
    if x["walk"] == "skipped" and x.get("walk_skip"):
        rule = skip_rule(x["walk_skip"])
        return f"skipped by rule {rule}: {x['walk_skip']}" if full else f"skipped ({rule})"
    return str(x["walk"])


def _walk_skip(settings: dict, rounds: list[dict], changed: list[str], screens: str) -> str:
    """walk_skip's reason, before screen checks `later` hold back a walk that would run."""
    if open_walk_failure(rounds):
        return ""
    if screens == "once" and any(x["walk"] == "pass" or x.get("walk_override") for x in rounds):
        return f"screen checks are once (`{cli.NAME} checks`), and an earlier round's walk passed"
    paths = settings.get("walk_paths") or [""]
    if any(x["walk"] == "pass" for x in rounds):
        suffixes = tuple(settings.get("screen_suffixes") or (".tsx", ".css"))
        if not _touches([path for path in changed if path.endswith(suffixes)], paths):
            return (f"a walk passed, and this change touches no screen file ({', '.join(suffixes)}) under "
                    f"[gate] walk_paths ({', '.join(paths)})")
        return ""
    return "" if _touches(changed, paths) else f"this change touches none of [gate] walk_paths ({', '.join(paths)})"


def open_walk_failure(rounds: list[dict]) -> dict | None:
    """The round whose failed walk is still open: the last round that walked or was passed by the person, when its
    walk failed and no `colony walked <name> pass` passed it (walk_overridden). None once a walk passed after it. A
    round that skipped the walk resolves nothing, whatever rule skipped it."""
    for x in reversed(rounds):
        if x.get("walk_override") or x["walk"] == "pass":
            return None
        if x["walk"] == "fail":
            return x
    return None


def walk_browser(config: dict) -> str:
    """The walker's browser, `[walk] browser`: "playwright" (Playwright MCP, the default) or "agent-browser" (the
    agent-browser CLI)."""
    name = config.get("walk", {}).get("browser") or BROWSERS[0]
    if name not in BROWSERS:
        raise cli.ColonyError(f"[walk] browser is {' or '.join(map(repr, BROWSERS))}, not {name!r}")
    return name


def walk_screens(config: dict, changed: list[str]) -> tuple[list[str], list[str]]:
    """The screens a round's changed files feed, and the changed screen files no screen claims. A changed file is a
    screen file when it is under `[gate] walk_paths` (every file when that is empty); `[walk] screens` maps each
    screen to the paths that feed it."""
    paths = config["gate"].get("walk_paths") or [""]
    screens = dict(config.get("walk", {}).get("screens") or {})
    files = [path for path in changed if matches(path, paths)]
    fed = [name for name, patterns in screens.items() if any(matches(path, patterns) for path in files)]
    loose = [path for path in files if not any(matches(path, patterns) for patterns in screens.values())]
    return fed, loose


def screens_text(config: dict, changed: list[str]) -> str:
    """The walker prompt's line on what to walk: the screens the changed files feed (walk_screens), and the changed
    files no screen claims, for the walker to trace to their screens. Every other screen stays unwalked."""
    fed, loose = walk_screens(config, changed)
    lines = []
    if fed:
        lines.append("Walk only these screens, which this round's changed files feed: " + ", ".join(fed) + ".")
    if loose:
        shown = ", ".join(f"`{path}`" for path in loose[:30]) + (f" and {len(loose) - 30} more" if len(loose) > 30 else "")
        lines.append(("Also walk" if fed else "Walk only") + " the screens that use these changed files: " + shown + ".")
    if not lines:
        lines.append("This round changed no screen file: walk only the flows a previous walk failed.")
    return " ".join(lines) + " Leave every other screen unwalked."


def browser_text(config: dict, reports: Path, name: str) -> str:
    """The walker prompt's line on how to drive the browser, for `[walk] browser`."""
    if walk_browser(config) == "agent-browser":
        session = f"colony-walk-{re.sub(r'[^A-Za-z0-9-]', '-', name)}"
        return ("Drive the browser with the `agent-browser` CLI through Bash, and no other browser tool. Run "
                "`agent-browser skills get core` once first for its commands. Pass `--session " + session + "` on "
                "every command. Set the phone size with `agent-browser set device \"iPhone 14\"` (touch input) and "
                "desktop with `set viewport 1280 800`, the theme with `set media dark` or `set media light`, and save "
                f"screenshots under {reports}/walk-shots/. Run `agent-browser --session {session} close` at the end.")
    return "Drive the browser through the Playwright MCP tools."


def walk_model(b: Batch) -> str:
    """The walker's model for this batch's walks: a walk that scores the `[gate] taste` rubric is a taste pass, on the
    walker role's own model (""); any other walk checks flows, on `[walk] model`, WALK_MODEL by default. Each check
    walk on the walker's model cost about 1.5% of an account's week for one card's screens (puffin-colony#559)."""
    if taste_rubric(b) is not None:
        return ""
    return str(b.config.get("walk", {}).get("model") or WALK_MODEL)


def result_tokens(data: dict | None) -> int:
    """The tokens a headless claude run's result line says it spent, input, cached and output, by the same fields as
    the one token count (cycle.measure); 0 when it names none."""
    used = (data or {}).get("usage")
    return int(sum(float(used.get(key) or 0) for key in ("input_tokens", "cache_creation_input_tokens",
                                                         "cache_read_input_tokens", "output_tokens"))) \
        if isinstance(used, dict) else 0


def claude_cmd(config: dict, role: str, prompt: str, add_dirs=(), model: str = "", extra=()) -> list[str]:
    """Build the headless `claude -p` command for one role, with its model, or `model` in its place, effort and
    optional agent. It streams its events as JSON lines, which run_agent watches for a rate limit. The guide
    (guide_round) runs on the walker's model and effort, with no agent, whose own steps would close the browser. A
    walker or guide on agent-browser loads no MCP servers and may run `agent-browser` without asking. `extra` goes
    last, as given, such as `colony build`'s `--resume`, `--json-schema` and context cuts (build.session_flags)."""
    settings = config["roles"]["walker" if role == "guide" else role]
    cmd = ["claude", "-p", prompt, "--model", model or settings["model"], "--effort", settings["effort"],
           "--permission-mode", "auto", "--output-format", "stream-json", "--verbose"]
    if settings.get("agent") and role != "guide":
        cmd += ["--agent", settings["agent"]]
    if role in ("walker", "guide") and walk_browser(config) == "agent-browser":
        cmd += ["--strict-mcp-config", "--allowedTools", "Bash(agent-browser:*)"]
    for folder in add_dirs:
        cmd += ["--add-dir", str(folder)]
    return cmd + list(extra)


def _result(stdout: str) -> dict:
    """Read the result a headless claude run prints: the last `{"type": "result", …}` line of its stream, with its
    duration_ms the sum over every result line, since each turn (such as one answering a late notice) prints its own;
    or an empty dict when it printed none."""
    found, total, timed = {}, 0, False
    for line in stdout.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("type") == "result":
            found = dict(data)
            if isinstance(data.get("duration_ms"), (int, float)):
                total, timed = total + data["duration_ms"], True
    if timed:
        found["duration_ms"] = total
    return found


def rate_limit_sign(line: str) -> str | None:
    """What one line of a headless claude run says about its account's rate limit: "limited" when the run has given up
    on it, its message carries `"error": "rate_limit"`, or its subscription's limit is reached (SUBSCRIPTION_LIMIT),
    "waiting" when it is retrying after a 429 or the account's window is rejected, "moving" when the run made
    progress, and None for a line that says neither. Only Claude Code's own events count, never a tool's output, so a
    file that mentions rate limits never trips it."""
    try:
        data = json.loads(line)
    except ValueError:
        return "limited" if RATE_LIMIT.search(line) or SUBSCRIPTION_LIMIT.search(line) else None
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    if kind == "system" and data.get("subtype") == "api_retry":
        return "waiting" if data.get("error_status") == 429 or "rate_limit" in str(data.get("error")) else None
    if data.get("error") == "rate_limit":  # Claude Code's mark on a message that gave up on the limit
        return "limited"
    if kind == "rate_limit_event":
        return "waiting" if (data.get("rate_limit_info") or {}).get("status") == "rejected" else "moving"
    if kind == "result":
        text = str(data.get("result", ""))
        error = data.get("is_error") and (RATE_LIMIT.search(f"{text} {data.get('errors', '')}") or
                                          SUBSCRIPTION_LIMIT.search(text))
        return "limited" if error else None
    if kind == "assistant":
        content = (data.get("message") or {}).get("content") or []
        text = " ".join(part.get("text", "") for part in content if isinstance(part, dict))
        if SUBSCRIPTION_LIMIT.search(text):
            return "limited"
        if text.startswith("API Error") and RATE_LIMIT.search(text):
            return "waiting"
        return "moving"
    return "moving" if kind in ("user", "stream_event") else None


def track_commands(line: str, running: set[str]) -> None:
    """Keep `running`, the commands a headless claude run started and still waits on, current with one line of its
    stream: a tool call until its result comes back, and a background task from its start until its notification,
    an update to a finished status, or a background_tasks_changed list without it."""
    try:
        data = json.loads(line)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    kind, sub = data.get("type"), data.get("subtype")
    if kind in ("assistant", "user"):
        for part in (data.get("message") or {}).get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use" and part.get("id"):
                running.add(f"call:{part['id']}")
            elif part.get("type") == "tool_result":
                running.discard(f"call:{part.get('tool_use_id')}")
    elif kind == "system" and sub == "task_started" and data.get("task_id"):
        running.add(f"task:{data['task_id']}")
    elif kind == "system" and sub == "task_notification":
        running.discard(f"task:{data.get('task_id')}")
    elif kind == "system" and sub == "task_updated":
        if (data.get("patch") or {}).get("status") in ("completed", "failed", "killed"):
            running.discard(f"task:{data.get('task_id')}")
    elif kind == "system" and sub == "background_tasks_changed":
        live = {f"task:{t.get('task_id')}" for t in data.get("tasks") or [] if isinstance(t, dict)}
        running -= {name for name in running if name.startswith("task:") and name not in live}


# One batch


@dataclass
class Batch:
    """One batch run: its config, cards, names, paths and running state."""

    config: dict
    name: str
    cards: dict[str, str]
    start: str
    root: Path
    account: tuple[str, str]
    dry: bool = False
    review: bool = True
    checks_only: bool = False  # `colony batch --fast`: the fast check once, with no reviewer, walk or fixers
    full: bool = False  # `colony batch --full`: every round runs the full suite, whatever [checks] scope says
    tiny: bool = False  # `colony batch --tiny` on a TINY card: the fast check and one cheap reviewer, no walk or fixers
    resume: bool = False  # `colony batch --resume`: go on with the stopped batch of this name in its worktree (resume)
    sender: str = ""  # the demo review's signature on its board line, the lead's `<login>-main-lead`
    person: str = ""  # whose accounts a rate-limited step moves to (switch_account)
    screens: str = "here"  # who looks at the changed screens, here, later or away, set at each round's start (gate)
    walks: str = "once"  # how hard the walker looks, once or loop, set with screens (screen_mode)
    lead: str = ""  # the lead that runs the batch, which a host checks is live before it runs a round's checks
    on: str = ""  # `colony batch --on <computer>`: the host its rounds' checks run on (remote_checks.place)
    here: bool = False  # `colony batch --here`: its checks run here unless no test slot is free
    keep_open: set = field(default_factory=set)  # `colony batch --keep-open N`: cards the merge must not close
    limited: set = field(default_factory=set)  # the accounts that hit their rate limit in this batch
    lock: threading.RLock = field(default_factory=threading.RLock)
    procs: set = field(default_factory=set)  # the agents, checks and reruns running now, each in its own group
    stopping: bool = False  # Ctrl-C or SIGTERM came: every running process is being stopped (stop_on_signal)
    starting: bool = False  # the main thread is inside spawn, between its Popen and counting the process as running
    deferred: int = 0  # the signal that came while the main thread was inside spawn, which spawn raises again
    installed: set = field(default_factory=set)  # the worktrees installed for a regen (install_for_regen)
    redesign: bool | None = None  # whether a card has a `Redesign:` line, read once (has_redesign); None: not yet read
    state: dict = field(default_factory=lambda: {"round": 0, "running": {}, "rounds": [], "paid_spent": 0.0,
                                                       "switches": []})

    @classmethod
    def from_args(cls, config: dict, args) -> Batch:
        """Work out the batch from the parsed command line, refusing a bad name or card."""
        name = getattr(args, "name", None) or ""
        if not re.fullmatch(r"[\w.-]+", name):
            raise SystemExit(f"colony batch needs --name made of letters, digits, dots and dashes, got {name!r}")
        cards, twice = {}, {}
        for item in getattr(args, "card", None) or []:
            number, sep, branch = item.partition("=")
            if not sep and "/" in item and card_lines.is_cardless(item.strip()):
                number, branch = item.strip(), item.strip()  # cardless work, keyed by its branch
            elif not sep or not number.strip("# ") or not branch.strip():
                raise SystemExit(f"--card wants N=BRANCH, or a cardless BRANCH, got {item!r}")
            number, branch = number.strip("# "), branch.strip()
            if cards.get(number, branch) != branch:
                twice.setdefault(number, [cards[number]]).append(branch)
            cards[number] = branch
        for number, branches in twice.items():
            cards[number] = claimed_branch(config, args, number, branches)
        demo = not cards and cli.mode(config) == "hack" and bool(getattr(args, "review", False))
        if not cards and not demo:
            raise SystemExit("colony batch needs at least one --card N=BRANCH (in hack mode, --review alone reviews "
                             "the demo build)")
        if demo and getattr(args, "from_branch", None):
            raise SystemExit("colony batch --review with no --card reviews origin/<base> as it stands: drop --from")
        start = getattr(args, "from_branch", None) or f"origin/{config['project']['base']}"
        review = bool(config["gate"]["review"] or getattr(args, "review", False))
        checks_only = bool(getattr(args, "fast", False))
        if checks_only and demo:
            raise SystemExit("colony batch --fast takes cards: --review alone reviews the demo build")
        if checks_only:
            config = {**config, "gate": {**config["gate"], "check": "fast", "walk": False, "max_rounds": 1,
                                         "walk_off": FAST_WALK_OFF}}
            review = False
        tiny = bool(getattr(args, "tiny", False))
        if tiny and (len(cards) != 1 or checks_only or getattr(args, "full", False)):
            raise SystemExit("colony batch --tiny takes one --card, without --fast or --full")
        if tiny:
            reviewer = {**config["roles"]["reviewer"], "effort": "low"}  # one cheap reviewer
            config = {**config, "gate": {**config["gate"], "check": "fast", "walk": False, "max_rounds": 1,
                                         "walk_off": TINY_WALK_OFF}, "roles": {**config["roles"], "reviewer": reviewer}}
            review = True
        check_settings(config)
        account = _account(config, args)
        b = cls(config, name, cards, start, _root(config, args), account,
                bool(getattr(args, "dry_run", False)), review, checks_only, bool(getattr(args, "full", False)),
                person=_person(config, args, account[0]), tiny=tiny, resume=bool(getattr(args, "resume", False)))
        from colony import wait

        with contextlib.suppress(cli.ColonyError):
            b.lead = wait.lead_name(config, args)
        b.on, b.here = str(getattr(args, "on", None) or ""), bool(getattr(args, "here", False))
        if b.on and b.here:
            raise SystemExit("colony batch takes --on <computer> or --here, not both")
        if b.on:
            live_host(config, b.on)
        b.keep_open = {str(n).strip("# ") for n in getattr(args, "keep_open", None) or []}
        stray = sorted(b.keep_open - set(cards), key=lambda n: (len(n), n))
        if stray:
            raise SystemExit(f"colony batch --keep-open {stray[0]}: the batch carries no card #{stray[0]}; its cards "
                             f"are {', '.join(card_lines.label(n) for n in cards)}")
        if demo:
            b.sender = wait.lead_name(config, args)
        return b

    @property
    def demo(self) -> bool:
        """Whether this is hack mode's demo review: no cards, one reviewer on origin/<base> as it stands."""
        return not self.cards

    def __post_init__(self) -> None:
        """Work out the names and paths every step uses.

        project and tag are the config's [project] table and short name; branch is the batch branch; wt is its
        worktree, where the checks run and the reports live; walk_wt is the walker's second worktree; reports is
        the round files' folder; trailer is the line every commit the run makes or asks for ends with.
        """
        self.project = self.config["project"]
        self.tag = self.project["name"]
        self.branch = f"{self.tag}/batch-{self.name}"
        self.worktrees = Path(self.project["worktrees"]).expanduser()
        self.wt = self.worktrees / f"{self.tag}-batch-{self.name}"
        self.walk_wt = self.worktrees / f"{self.tag}-batch-{self.name}-walk"
        self.reports = self.wt / REPORTS / self.name
        self.trailer = trailer(self.config)

    def fix_names(self, card: str, r: int) -> tuple[str, Path]:
        """The fix branch and worktree for one card in one round; cardless work's branch, as its key, with its slashes
        made dashes."""
        card = re.sub(r"[^\w.-]", "-", str(card))
        return f"{self.tag}/fix-{self.name}-{card}-r{r}", self.worktrees / f"{self.tag}-fix-{self.name}-{card}-r{r}"

    def git(self, *args: str, check: bool = True) -> str:
        """Run git in the batch worktree."""
        return _git(self.wt, *args, check=check)

    def agent_env(self) -> dict:
        """The environment for headless agents: the picked account, and no API key, so runs use the account.

        The default settings folder leaves CLAUDE_CONFIG_DIR unset, since Claude Code ties a login to its value.
        """
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR")}
        if not cli.is_default_dir(self.account[1]):
            env["CLAUDE_CONFIG_DIR"] = self.account[1]
        return env

    def check_env(self) -> dict:
        """The environment for the checks (checks_env)."""
        return checks_env(self.config, self.root)

    def spawn(self, cmd, **kwargs) -> subprocess.Popen:
        """Start a program in its own process group (portable.start_group) and count it as running, so Ctrl-C's handler
        (stop_on_signal) stops it with the rest. Popen and the count happen under the lock, which the handler takes
        first, so a program never starts unseen while the handler stops the batch and exits: once the batch is
        stopping, spawn raises Stop and starts nothing. The handler runs on the main thread, where the lock lets it
        in again, so a signal that comes while the main thread itself is inside spawn waits for it (deferred)."""
        main = threading.current_thread() is threading.main_thread()
        with self.lock:
            if self.stopping:
                raise Stop("the batch is stopping")
            self.starting = main
            try:
                proc = portable.start_group(cmd, **kwargs)
                self.procs.add(proc)
            finally:
                self.starting = False
            signum, self.deferred = self.deferred, 0
        if signum:
            signal.raise_signal(signum)
        return proc

    def ended(self, proc: subprocess.Popen) -> None:
        """Count a process spawn began as ended."""
        with self.lock:
            self.procs.discard(proc)

    def save(self) -> None:
        """Write state.json for `colony status`."""
        with self.lock:
            if self.reports.is_dir():
                (self.reports / "state.json").write_text(json.dumps(self.state, indent=2), newline="\n")

    def running(self, step: str, on: bool) -> None:
        """Mark a step as running or ended in state.json."""
        with self.lock:
            if on:
                self.state["running"][step] = time.strftime("%H:%M")
            else:
                self.state["running"].pop(step, None)
            self.save()

    def minute(self, step: str, minutes: float, cost=None, clock: str | None = None) -> None:
        """Append `HH:MM step minutes [$cost]` to minutes.md."""
        line = f"{clock or time.strftime('%H:%M')} {step} {minutes:.1f}" + (f" ${cost:.2f}" if cost is not None else "")
        with self.lock, (self.reports / "minutes.md").open("a") as out:
            out.write(line + "\n")

    def saved(self, step: str, minutes: float, cost=None) -> None:
        """Append `HH:MM saved step minutes [$cost]` to minutes.md: what a skipped or narrowed step saved."""
        if minutes > 0 or (cost or 0) > 0:
            self.minute(f"saved {step}", max(minutes, 0.0), None if cost is None else max(cost, 0.0))

    def shell(self, step: str, cmd: str, cwd: Path) -> None:
        """Run one of the config's shell commands (regen, install) as a timed step; stop the run when it fails."""
        started, clock = time.time(), time.strftime("%H:%M")
        self.running(step, True)
        command, shell, env = portable.shell(cmd, self.check_env())
        proc = subprocess.run(command, shell=shell, cwd=cwd, env=env, capture_output=True, text=True)
        self.running(step, False)
        self.minute(step, (time.time() - started) / 60, clock=clock)
        if proc.returncode:
            raise Stop(f"{step} exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[-600:]}")

    @property
    def away(self) -> str:
        """The host `--on` names when it isn't this computer, else "": the batch's install and every check run there,
        never here, so a lead whose platform the lockfile leaves out can batch."""
        from colony import presence

        return self.on if self.on and self.on != presence.computer() else ""

    def install(self, cwd: Path, here: bool = False) -> None:
        """Install packages in a new worktree when the config names an install command. A batch that runs away, on
        another host (away), installs only for a step that needs packages on this computer (`here`), such as regen or
        the walk, since the host installs before each check it runs (remote_checks.run_here). With no --on or --here,
        an install the lockfile's platforms leave out (remote_checks.LOCK_PLATFORM) moves the batch away (move_away)."""
        if not self.project.get("install") or (self.away and not here):
            return
        try:
            self.shell("install", self.project["install"], cwd)
        except Stop as e:
            if here or self.on or self.here or not remote_checks.LOCK_PLATFORM.search(str(e)):
                raise
            self.move_away(str(e))

    def move_away(self, why: str, alive: list | None = None) -> None:
        """Move the batch to the one live host that fits (remote_checks.fitting_hosts) when its install can't run on
        this computer's platform, and keep that in state.json for --resume; with no host or several, stop naming them
        and the exact --on line to rerun with."""
        from colony import presence

        if alive is None:
            try:
                alive = presence.everyone(self.config)[0]
            except (cli.ColonyError, OSError, ValueError, KeyError):
                alive = []
        fit = remote_checks.fitting_hosts(self.config, alive, self.wt)
        if len(fit) == 1:
            self.on = self.state["on"] = fit[0]
            self.save()
            print(f"colony batch {self.name}: install can't run on this computer, whose platform the lockfile leaves "
                  f"out, so the batch moves to {self.on}, the one live host that fits: install and every check run "
                  "there", flush=True)
            return
        rerun = " or ".join(f"`{cli.NAME} batch --resume --name {self.name} --on {host}`" for host in fit)
        where = (f"the live hosts that fit are {', '.join(fit)}, so rerun with the same cards as {rerun}" if fit else
                 f"no live host on another system runs: run `{cli.NAME} host` on one, then rerun with the same cards as "
                 f"`{cli.NAME} batch --resume --name {self.name} --on <host>`")
        raise Stop(f"install can't run on this computer, whose platform the lockfile leaves out ({why[-300:]}); {where}")

    def install_for_regen(self) -> None:
        """Before regen: the worktree's install, once, then each package folder the regen command runs in
        (regen_folders) that the install left without node_modules, by its lockfile: `npm ci`, else `npm install`.
        assemble installs again after the last merge, since a later card may change the lockfile."""
        if self.wt not in self.installed:
            self.install(self.wt, here=True)
            self.installed.add(self.wt)
        for folder in regen_folders(self.wt, self.project.get("regen", "")):
            path = self.wt / folder
            if not (path / "node_modules").is_dir():
                npm = "npm ci" if (path / "package-lock.json").is_file() else "npm install"
                self.shell(f"install {folder}", f"{npm} --no-audit --no-fund", path)


def regen_folders(root: Path, cmd: str) -> list[str]:
    """The package folders, relative to `root`, that a regen command runs in, read from the command itself: each
    folder it `cd`s into and the folder of each file it names, that holds a package.json. For `node
    tools/api-generator/generate.mjs` that is tools/api-generator, which a workspace's install never covers."""
    try:
        words = shlex.split(cmd)
    except ValueError:
        return []
    found, here, after_cd = [], Path("."), False
    for word in words:
        if word in ("&&", "||", ";", "|"):
            after_cd = False
            continue
        if after_cd:
            here, after_cd = Path(os.path.normpath(here / word)), False
            candidate = here
        elif word == "cd":
            after_cd = True
            continue
        else:
            candidate = Path(os.path.normpath(here / word))
            candidate = candidate.parent if (root / candidate).is_file() else candidate
        if (root / candidate / "package.json").is_file() and candidate.as_posix() not in found:
            found.append(candidate.as_posix())
    return found


def _root(config: dict, args=None) -> Path:
    """The host repository: --repo when given, else the checkout the command runs in."""
    return Path(getattr(args, "repo", None) or cli.repo_root()).expanduser()


def live_host(config: dict, computer: str, alive: list | None = None) -> None:
    """Refuse `colony batch --on <computer>` unless the computer is this one or a live host."""
    from colony import hosting, presence

    if computer == presence.computer():
        return
    if alive is None:
        try:
            alive = presence.everyone(config)[0]
        except (cli.ColonyError, OSError, ValueError, KeyError) as e:
            raise SystemExit(f"colony batch --on {computer}: the live hosts can't be read: {e}") from None
    if not any(status.computer == computer for status in hosting.hosts(alive)):
        raise SystemExit(f"colony batch --on {computer}: no live host has that name; `{cli.NAME} who` lists them")


def _person(config: dict, args, account: str) -> str:
    """Whose accounts the batch moves between when one hits its rate limit: --person, else the session's
    COLONY_PERSON, else cli.default_person, else the person the batch's account belongs to."""
    try:
        return cli.person_of(config, args)
    except cli.ColonyError:
        return config["accounts"][account]["person"]


def check_settings(config: dict) -> None:
    """Refuse a colony.toml whose checks or walk settings this version can't run: `{areas}` in a check command with no
    areas named, a `[gate] stop_cases` that is not a table of checks and their tests or has no `[checks] related` to
    run them, a `[gate] walk_after_minutes` that is not a number of minutes, 0 or more, a `[checks]` or `[ci]` key
    checks.validate refuses, and an unknown `[walk] browser`. A setting an upgrade removed, such as `[project]
    web_checks`, never gets here: loading skips it with a note (configs.MIGRATIONS)."""
    from colony import checks

    project = config["project"]
    if not check_areas(config) and any("{areas}" in (project.get(key) or "") for key in ("checks", "fast_check")):
        raise SystemExit("[project] checks has {areas}, but [checks] areas names none: add the areas and their paths")
    named = project.get("check_env_areas") or []
    if not isinstance(named, list) or any(name not in check_areas(config) for name in named):
        raise SystemExit("[project] check_env_areas is a list of [checks] areas names, the areas whose checks need "
                         "[project] check_env_file")
    probes = config.get("checks", {}).get("probes", {})
    if not isinstance(probes, dict) or not all(
            area in check_areas(config) and isinstance(cmd, str) and cmd for area, cmd in probes.items()):
        raise SystemExit('[checks] probes is a table of [checks] areas names and the command that passes only where '
                         'that area\'s checks install, such as { backend = "python3 tools/agent_checks.py backend --can-run" }')
    table = config["gate"].get("stop_cases", {})
    if not isinstance(table, dict) or not all(
            isinstance(check, str) and check and isinstance(cases, list) and cases
            and all(isinstance(case, str) and case for case in cases) for check, cases in table.items()):
        raise SystemExit('[gate] stop_cases is a table of checks and their stop-case tests, such as '
                         '{ "tools/guards/secrets.py" = ["tests/test_secrets.py"] }, each with one test or more')
    if table and not checks.settings(config)["related"]:
        raise SystemExit("[gate] stop_cases needs [checks] related, the command that runs the stop-case tests")
    after = config["gate"].get("walk_after_minutes", WALK_AFTER)
    if isinstance(after, bool) or not isinstance(after, (int, float)) or after < 0:
        raise SystemExit("[gate] walk_after_minutes is the minutes the person has to walk a changed screen before the "
                         "walker does, such as 30, or 0 to walk at once")
    if str(config["gate"].get("fixes", "owner")) not in ("owner", "fixers"):
        raise SystemExit('[gate] fixes is "owner", each card\'s findings back to its own builder, or "fixers", a fresh '
                         'fixer session per card')
    minutes = config["gate"].get("owner_fix_minutes", OWNER_FIX_MINUTES)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        raise SystemExit("[gate] owner_fix_minutes is how long a round waits for a builder to fix its card's findings, "
                         "such as 45")
    try:
        checks.validate(config)
        walk_browser(config)
    except cli.ColonyError as e:
        raise SystemExit(str(e)) from None


def _account(config: dict, args) -> tuple[str, str]:
    """Pick the agents' account as (name, config_dir) (capacity.agent_account): --account, else the person's
    accounts with room, the most weekly room an hour first, then their last-resort accounts, a live lead's own in its
    place there while the lead keeps its room.

    The person is --person, else the session's COLONY_PERSON, else cli.default_person.
    """
    from colony import capacity

    return capacity.agent_account(config, args)[:2]


# Prompts


def _cards_text(b: Batch) -> str:
    """List the cards with their branches for a prompt."""
    return ", ".join(f"{card_lines.label(n)} (`{ref}`)" for n, ref in b.cards.items())


def review_cards_text(b: Batch) -> str:
    """The reviewer's list of the cards, each with its branch, and each bug card by Colony's rule marked with its
    reproduction's verdict (checks.card_reproduction), so Colony alone says which cards owe a reproduction: in a
    trial the reviewer judged four ordinary cards bug cards by itself and asked each for a verdict its builder was
    never told to record, which cost a whole round."""
    def one(n: str, ref: str) -> str:
        said = reproduction_now(b, n)
        return f"{card_lines.label(n)} (`{ref}`" + (f"; bug card, reproduction: {said})" if said else ")")
    return ", ".join(one(n, ref) for n, ref in b.cards.items())


EVIDENCE = re.compile(r"reproduc", re.I)  # a finding that asks for a bug card's reproduction to be recorded


def reproduction_now(b: Batch, card: str) -> str | None:
    """A batch card's reproduction verdict now (checks.card_reproduction), at its own branch's head, else at the
    batch's head, where a fixer records it on the batch's code; None for a card that is no bug card."""
    from colony import checks

    said = checks.card_reproduction(b.config, b.root, card, b.cards[card])
    if said is None or said.startswith(checks.REPRODUCED) or not Path(b.wt).is_dir():
        return said
    head = b.git("rev-parse", "HEAD", check=False)
    at_head = checks.card_reproduction(b.config, b.root, card, head) if head else None
    return at_head if at_head and at_head.startswith(checks.REPRODUCED) else said


def settled_by_evidence(b: Batch, card: str, items: list[Finding]) -> bool:
    """Whether every one of a card's findings asked for evidence, not code, and the records now show it: each names the
    card's reproduction (EVIDENCE), none says the fix still fails, and the verdict, read again by the rule the reviewer
    is given (reproduction_now), is `reproduced and fixed`. Such findings are settled by `colony check reproduce`,
    which commits nothing, so an answer with no new commit ends them instead of stopping the batch."""
    from colony import checks

    if not items or not all(EVIDENCE.search(f.text) and checks.STILL_FAILING not in f.text for f in items):
        return False
    said = reproduction_now(b, card)
    return bool(said) and said.startswith(checks.REPRODUCED)


def risk_list(b: Batch, head: str) -> str:
    """The batch's risk list from the base to `head`, the reviewer's attention list (cycle.risk_text), or a line that
    says why it couldn't be read: the list guides the review and never stops a batch."""
    from colony import cycle

    try:
        return cycle.risk_text(b.config, f"origin/{b.project['base']}", head, b.wt)
    except cli.ColonyError as e:
        return f"- the risk list could not be read ({str(e).splitlines()[0][:200]}): read every changed path with care"


def stop_cases_brief(b: Batch, diff_range: str) -> str:
    """The reviewer's line for a round whose diff changes a check `[gate] stop_cases` names: the check and its stop
    cases, to judge the change against. Empty when the round changes none, or before the batch's checkout exists, as
    in a dry run."""
    if not b.config["gate"].get("stop_cases") or not Path(b.wt).is_dir():
        return ""
    named = stop_cases(b.config, _git(b.wt, "diff", "--name-only", diff_range, check=False).splitlines())
    if not named:
        return ""
    return (f"This round changes checks that hold stop cases, the cases each check exists to stop: "
            f"{stop_cases_text(named)}. Judge each change to such a check, such as a loosened pattern, list or "
            "threshold, against its stop cases as well as the finding it answers. A change that lets any stop case "
            "through is an open problem: count it in N.")


def reviewer_prompt(b: Batch, r: int, head: str, prev: dict | None, risks: str, upto: str = "HEAD") -> str:
    """Fill the reviewer template for round r, reviewing from the base, or from the previous round's head up to
    `upto`, the head before a merge of the base this round (merge_newer_checks), with the batch's risk list
    (risk_list) as its attention list, and the stop cases of each check the round changes (stop_cases_brief)."""
    gate = b.config["gate"]
    earlier = b.reports / f"review-{r - 1}.md"
    previous = "" if prev is None else f"This is round {r}. The previous report is {earlier}: mark each of its findings fixed or open."
    if b.demo:  # the demo build as it stands: its whole tree, against the empty tree
        diff_range, cards = f"{EMPTY_TREE} HEAD", (f"none. This review reads the demo build, origin/{b.project['base']} "
                                                   "as it stands: put what would break the demo first")
    else:
        diff_range = f"origin/{b.project['base']}...HEAD" if prev is None else f"{prev['head']}..{upto}"
        cards = review_cards_text(b)
    return fill(cli.package_file("prompts", "reviewer.md"), project=b.tag, checkout=b.wt, branch=b.branch, head=head,
                diff_range=diff_range,
                generated=", ".join(f"`{g}`" for g in b.project.get("generated", [])), cards=cards,
                previous=previous, risks=risks, stop_cases=stop_cases_brief(b, diff_range),
                rubric="\n".join(f"{i}. {item}" for i, item in enumerate(gate["rubric"], 1)),
                rules=", ".join(f"`{rule}`" for rule in gate.get("rules", [])), report=b.reports / f"review-{r}.md")


def guide_session(name: str) -> str:
    """The agent-browser session the guide leaves open for the person, one per batch."""
    return f"colony-guide-{re.sub(r'[^A-Za-z0-9-]', '-', name)}"


def guide_browser_text(config: dict, name: str) -> str:
    """The guide prompt's line on the browser: a visible window the person can use once the guide is done."""
    if walk_browser(config) == "agent-browser":
        session = guide_session(name)
        return ("Drive the browser with the `agent-browser` CLI through Bash, and no other browser tool. Run "
                f"`agent-browser skills get core` once first for its commands. Pass `--headed --session {session}` on "
                "every command, so the window shows on this computer, and set desktop size with `set viewport 1280 "
                "800`. Never close it.")
    return "Drive the browser through the Playwright MCP tools, in a visible window, and leave it open."


def guide_prompt(b: Batch, r: int, head: str, changed: list[str]) -> str:
    """Fill the guide template for round r: the screens the round's `changed` files feed and the visible browser."""
    return fill(cli.package_file("prompts", "guide.md"), walk_checkout=b.walk_wt, head=head, busy=b.wt,
                cards=_cards_text(b), screens=screens_text(b.config, changed),
                browser=guide_browser_text(b.config, b.name), report=b.reports / f"guide-{r}.md")


def parse_guide(text: str) -> tuple[str, str] | None:
    """A guide report's first line as (ready or sign-in, the page's address), or None when it has neither."""
    lines = text.strip().splitlines()
    found = GUIDE.match(lines[0]) if lines else None
    return (found.group(1).lower(), found.group(2)) if found else None


def walked_steps(b: Batch) -> list[str]:
    """The steps the batch changes, as its walk and `colony walked` take them: those its cards name (card_steps) and
    each step that uses one; none without a map."""
    from colony import journeys

    if (mapped := journeys.load(b.config, b.wt)) is None or not (named := card_steps(b)):
        return []
    return list(journeys.spread(mapped, dict.fromkeys(named, "named")))


def walker_prompt(b: Batch, r: int, head: str, changed: list[str]) -> str:
    """Fill the walker template for round r: with a map, the journey paths through the steps the batch changes, each
    from its start persona's sign-in link, with the screenshots of its `shot = true` steps (journeys.walk_text);
    else, or when no built step lies on one, the screens the round's `changed` files feed (screens_text). Then the browser to drive (browser_text), the previous walk
    report when there is one, and the `[gate] taste` rubric to score each changed screen's screenshots against
    (taste_text)."""
    from colony import journeys

    earlier = b.reports / f"walk-{r - 1}.md"
    previous = f"The previous walk report is {earlier}: walk its failed flows first." if r > 1 and earlier.exists() else ""
    paths = journeys.walk_text(b.config, journeys.load(b.config, b.wt) or [], ids, head) if (ids := walked_steps(b)) else ""
    return fill(cli.package_file("prompts", "walker.md"), walk_checkout=b.walk_wt, head=head, busy=b.wt,
                cards=_cards_text(b), screens=paths or screens_text(b.config, changed), previous=previous,
                browser=browser_text(b.config, b.reports, b.name), taste=taste_text(b),
                report=b.reports / f"walk-{r}.md")


def fixer_check(b: Batch, items: list[Finding], checkout: Path | None = None) -> str:
    """A fixer's check for one card's findings: the fast check, whatever the gate runs, for the check areas its
    findings' files are in and the ones the change in its `checkout` touches against the batch base, as the round's
    check takes them (areas_of), or every area only when none of them names one: a repo's fast check can refuse a run
    that leaves out an area the change touches, so a check of the findings' areas alone failed every round (card
    #4370). The gate's own round checks the whole change after. In the related scope of a fast gate it is the round's
    check for the findings' files and failing tests (checks.round_plan)."""
    from colony import checks as scoped

    paths = [f.path for f in items]
    named = [p for p in paths if p]
    changed = _git(checkout, "diff", "--name-only", f"origin/{b.project['base']}...HEAD", check=False).splitlines() \
        if checkout and Path(checkout).is_dir() else []
    areas = areas_of(b.config, named, checked=True) or areas_of(b.config, named) or list(check_areas(b.config))
    touched = set(areas) | set(areas_of(b.config, changed, checked=True))
    areas = [name for name in check_areas(b.config) if name in touched] or areas
    checks = check_command(b.config, fast_check(b.project), areas)
    if paths and all(paths) and fast_gate(b.config) and not b.full and scoped.settings(b.config)["scope"] != "areas":
        planned = scoped.round_plan(b, paths, areas, [test_id(f) for f in items if test_id(f)])
        checks = planned.cmd or checks
    return checks


def fixer_prompt(b: Batch, r: int, items: list[Finding], checkout: Path, branch: str, earlier: str = "") -> str:
    """Fill the fixer template with one card's findings and its check (fixer_check), and `earlier`, what the batch's
    earlier fixes of the same findings tried and how they failed (earlier_text). With the walk on, the fixer
    leaves the screens to the next round's walk, since a fixer's worktree runs no stack, unless no later round walks:
    the screen checks are `later`, or the walker walks `once` and a round has walked already (walk_skip)."""
    lines = []
    for f in items:
        place = f"{f.path}:{f.line} — " if f.path and f.line else f"{f.path} — " if f.path else ""
        lines.append(f"- {place}{f.text}")
    walked = round_screens(b) == "later" or round_screens(b) == "once" and any(
        x.get("walk") in ("pass", "fail") for x in b.state.get("rounds", []))
    browser = ("Leave the screens to the next round's browser walk: start no stack or browser, and say in one line "
               "that the walk covers it." if b.config["gate"].get("walk") and not walked else
               "Then check the flow yourself in a browser at phone width 390×844, with touch input.")
    prompt = fill(cli.package_file("prompts", "fixer.md"), project=b.tag, checkout=checkout, branch=branch, round=r,
                  batch=b.name, reports=b.reports, findings="\n".join(lines), checks=fixer_check(b, items, checkout),
                  trailer=b.trailer, browser=browser)
    return f"{prompt}\n\n{earlier}" if earlier else prompt


# The run


def watch_agent(proc: subprocess.Popen, log: Path, stall: float | None = None, moved=None) -> tuple[str, str]:
    """Copy a headless claude run's stream to `log` as it comes, and say how the run ended: "done" when it exited,
    "limited" when its account hit the rate limit (rate_limit_sign): at once when the run gives up on it, or after
    RATE_LIMIT_GRACE seconds of retrying with no progress, and "stalled" after `stall` seconds, STALL_SECONDS by
    default, with no line at all and, when `moved` is given, no other sign of work: moved() says whether the run made
    progress some other way, such as a new commit. A command the run started and still waits on (track_commands),
    such as its own check in the foreground or the background, counts as work until STALL_SECONDS. A limited or
    stalled run is stopped with every process it started. Beside the log, `<log>.at` gets the seconds since the run
    started at which each line came, one a line, so a reader can time what happened inside it, such as a sub-agent.
    Returns (the stream, how it ended)."""
    stall = STALL_SECONDS if stall is None else stall
    lines: queue.Queue = queue.Queue()
    running: set[str] = set()

    def read() -> None:
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    kept: list[str] = []
    waiting = None  # when the run began waiting on the rate limit
    heard = began = time.monotonic()
    with log.open("w") as out, log.with_suffix(".at").open("w") as stamps:
        while True:
            try:
                line = lines.get(timeout=0.2)
            except queue.Empty:
                line = ""
            now = time.monotonic()
            if line is None:
                proc.wait()
                return "".join(kept), "done"
            how = ""
            if line:
                out.write(line)
                out.flush()
                stamps.write(f"{now - began:.1f}\n")
                stamps.flush()
                kept.append(line)
                heard = now
                track_commands(line, running)
                sign = rate_limit_sign(line)
                if sign == "limited":
                    how = "limited"
                elif sign == "waiting":
                    waiting = waiting or now
                elif sign == "moving":
                    waiting = None
            if not how and waiting is not None and now - waiting >= RATE_LIMIT_GRACE:
                how = "limited"
            if not how and now - heard >= stall and not (running and now - heard < STALL_SECONDS):
                if moved is not None and moved():
                    heard = now
                else:
                    how = "stalled"
            if how:
                portable.stop_group(proc)
                return "".join(kept), how


def switch_account(b: Batch, name: str, step: str) -> None:
    """Move the batch off an account that hit its rate limit: mark it limited, and when the batch still runs on it,
    take the person's next account with room (cli.pick_with_room). Stop the batch when none has room."""
    with b.lock:
        b.limited.add(name)
        if b.account[0] != name:  # another step moved the batch already
            return
        from colony import capacity  # a live lead's own account in its place, while the lead keeps its room

        found = capacity.pick_keeping_lead_room(b.config, b.person, skip=b.limited)
        if found is None:
            raise Stop(f"{step} hit the rate limit on the account {name}, and no other account of {b.person}'s has "
                       f"room: run it again once {name} resets, or add an account")
        b.account = found[0], found[1]
        b.state["switches"].append({"step": step, "from": name, "to": found[0], "at": time.strftime("%H:%M")})
        b.save()
    print(f"colony batch {b.name}: {step} hit the rate limit on {name}; it runs again on {found[2]}")


def run_agent(b: Batch, role: str, prompt: str, cwd: Path, step: str, report: Path | None = None,
              parse=None, add_dirs=(), silent: float | None = None, moved=None, label: str | None = None,
              model: str = "", extra=()) -> dict:
    """Run one headless claude session, watching its stream (watch_agent), and record its minutes and cost. It runs
    once more when it fails, stalls or leaves no valid report. When its account hits the rate limit, it runs again
    on the next account with room (switch_account), and that run is not one of its two tries. With `silent`, a run
    with no output, and no progress moved() sees, for that many seconds is stopped and raises Silent, with no retry.
    `label` names its log and minutes line, `step` by default, `model` runs it on a model other than its role's, and
    `extra` ends its command (claude_cmd)."""
    cmd = claude_cmd(b.config, role, prompt, add_dirs, model, extra)
    attempt, label = 1, label or step
    while True:
        account = b.account[0]
        started, clock = time.time(), time.strftime("%H:%M")
        b.running(label, True)
        proc = b.spawn(cmd, cwd=cwd, env=b.agent_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, errors="replace")
        try:
            stdout, how = watch_agent(proc, b.reports / f"{label}.jsonl", silent, moved)
        finally:
            b.ended(proc)
        b.running(label, False)
        data = _result(stdout)
        data.setdefault("duration_ms", (time.time() - started) * 1000)  # no result line: the wall clock since it started
        b.minute(label, data["duration_ms"] / 60000, data.get("total_cost_usd"), clock)
        if how == "limited":
            switch_account(b, account, step)
            label = f"{step}{'-retry' if attempt == 2 else ''}-{b.account[0]}"
            continue
        if how == "stalled" and silent is not None:
            raise Silent(f"{step} was silent {silent / 60:g} minutes, with no output and no new commit; its log is "
                         f"{b.reports / f'{label}.jsonl'}")
        ok = how == "done" and proc.returncode == 0 and not data.get("is_error")
        if ok and report is not None:
            ok = report.exists() and (parse is None or parse(report.read_text()) is not None)
        if ok:
            return data
        if attempt == 2:
            why = f"stalled, silent {STALL_SECONDS // 60} minutes" if how == "stalled" else f"exit {proc.returncode}"
            raise Stop(f"{step} failed twice ({why}); its log is {b.reports / f'{label}.jsonl'}")
        attempt, label = 2, f"{step}-retry"


def merge_into_batch(b: Batch, ref: str) -> None:
    """Merge a branch into the batch with --no-ff, taking its side of a generated-only conflict and running regen."""
    proc = _run(["git", "merge", "--no-ff", "--no-edit", ref], b.wt, check=False)
    if proc.returncode == 0:
        return
    paths = b.git("diff", "--name-only", "--diff-filter=U").splitlines()
    if classify_conflict(paths, b.project.get("generated", [])) != "generated":
        b.git("merge", "--abort", check=False)
        raise Stop(f"merging {ref} conflicts outside the generated paths: {', '.join(paths) or proc.stderr.strip()}")
    try:
        b.git("checkout", "--theirs", "--", *paths)
        if b.project.get("regen"):
            b.install_for_regen()  # a fresh batch worktree has no packages yet: regen's imports need them
            b.shell("regen", b.project["regen"], b.wt)
        b.git("add", "-A", "--", ".", f":(exclude){REPORTS}/{b.name}")
        b.git("commit", "--no-edit")
    except Stop:
        b.git("merge", "--abort", check=False)
        raise


def card_ref(b: Batch, card: str, branch: str) -> str:
    """The ref to merge for a card's branch: the local branch, or origin's when only origin has it, when the local one
    is behind it, or when the card names origin/<branch>. A local branch and origin's that have diverged stop the
    batch, naming both commits."""
    def sha(ref: str) -> str:
        return _run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], b.root, check=False).stdout.strip()

    def behind(old: str, new: str) -> bool:
        return _run(["git", "merge-base", "--is-ancestor", old, new], b.root, check=False).returncode == 0

    name = branch.removeprefix("origin/")
    remote = sha(f"refs/remotes/origin/{name}")
    if branch.startswith("origin/"):
        if not remote:
            raise Stop(f"card {card_lines.label(card)}'s branch {branch} is not on origin")
        return branch
    local = sha(f"refs/heads/{branch}")
    if not local and not remote:
        raise Stop(f"card {card_lines.label(card)}'s branch {branch} is neither a local branch nor on origin")
    if not local:
        return f"origin/{branch}"
    if not remote or behind(remote, local):
        return branch
    if behind(local, remote):
        print(f"colony batch {b.name}: card {card_lines.label(card)}'s local {branch} at {local[:10]} is behind origin; it merges "
              f"origin/{branch} at {remote[:10]}", flush=True)
        return f"origin/{branch}"
    raise Stop(f"card {card_lines.label(card)}'s local {branch} at {local[:10]} and origin/{branch} at {remote[:10]} have diverged; "
               f"bring them together, or take origin's with --card {card}=origin/{branch}")


# The fast check's result in a done line, as `colony fast-check` ends (checks.result_line): `fast check: passed …`,
# `failed …`, `failing …`, `not run …`, `cancelled …`, `stopped …` or `running in the background …`.
FAST_CHECK_SAID = re.compile(r"\bfast check:\s*(passed|failed|failing|not run|cancelled|stopped|running)\b(.*)", re.I)
NO_CHECK_AREA = "the change touches no check area"  # a docs-only card's not run line (checks.run_scoped)
RERUN_STEP = ("its builder reruns `colony fast-check` on the card's branch and posts a new done line with its last "
              "line, then the batch runs again")


def fast_check_line(comments: list[dict]) -> str:
    """The newest done line among a card's comments that says how its fast check ended, such as `done, builder-1/12
    pushed, fast check: failed …`, or "" when no done line says."""
    from colony import wait

    found = ""
    for comment in sorted(comments, key=lambda c: c.get("createdAt") or ""):
        for raw in (comment.get("body") or "").splitlines():
            line = wait.MARKUP.sub("", raw)
            said = wait.LINE.match(line)
            if said and wait.DONE.match(said[2]) and FAST_CHECK_SAID.search(said[2]):
                found = said[2].strip()
    return found


def unchecked(line: str) -> str:
    """Why a done line's fast check keeps its card out of a batch: "failed", or "did not run" for a card with code to
    check; "" when it passed, still runs, or did not run because the change touches no check area, as a docs-only
    card's does."""
    said = FAST_CHECK_SAID.search(line)
    status = said[1].lower() if said else ""
    if status in ("failed", "failing", "cancelled", "stopped"):
        return "failed"
    if status == "not run" and NO_CHECK_AREA not in said[2]:
        return "did not run"
    return ""


FAST_KINDS = ("fast", "full")  # the ledger kinds of `colony fast-check` and `colony fast-check --full`


def recorded_pass(b: Batch, card: str) -> str:
    """What says a card's commit passed its fast check on this computer, such as `a fast check passed at its commit
    1a2b3c4d5e on Macs-Laptop`, or "". A helper whose system the lockfile leaves out never passes one, so its lead,
    or another of the person's sessions here, runs it on a clean checkout of the card's branch (#4112). The newest
    fast check this computer's ledger keeps for the commit the batch would merge, with no change past it, decides:
    a failed one, or one at another commit, clears nothing."""
    from colony import checks, presence, wait

    _git(b.root, "fetch", "origin", check=False)
    try:
        ref = card_ref(b, card, b.cards[card])
    except Stop:
        return ""
    sha = _git(b.root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    tree = _git(b.root, "rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}", check=False) if sha else ""
    found = wait.read_json(checks.ledger_path(checks.colony_home(b.config)), {})
    runs = [entry for entry in (found.values() if isinstance(found, dict) else []) if isinstance(entry, dict)
            and entry.get("kind") in FAST_KINDS and sha and entry.get("commit") == sha and entry.get("tree") == tree]
    newest = max(runs, key=lambda entry: entry.get("at", 0), default={})
    if newest.get("result") != "pass":
        return ""
    return f"a fast check passed at its commit {sha[:10]} on {presence.computer()}"


def refuse_unchecked_cards(b: Batch) -> None:
    """`colony batch`'s check before it assembles: refuse each card whose newest done line says its fast check failed,
    or did not run on a change with code to check, naming the card, the line and the one step that clears it. A card
    whose done line can't be read, or has none, goes in, with a note when the read failed. Cardless work's done line
    is the one on the coordination issue that names its branch (cards.cardless_card)."""
    from colony import wait

    def read(card: str) -> dict | Exception:
        try:
            return card_lines.cardless_card(b.config, card) if card_lines.is_cardless(card) else \
                wait.gh_json("issue", "view", card, "--repo", b.project["repo"], "--json", "comments")
        except (cli.ColonyError, ValueError, OSError) as e:
            return e

    refused = []
    for card, found in zip(list(b.cards), wait.side_by_side(read, list(b.cards))):  # the cards' reads at once
        if isinstance(found, Exception):
            print(f"colony batch {b.name}: card {card_lines.label(card)}'s done line could not be read, so its fast "
                  f"check goes unchecked: {found}", flush=True)
            continue
        line = fast_check_line(found.get("comments") or [])
        why = unchecked(line)
        if why and (passed := recorded_pass(b, card)):
            print(f"colony batch {b.name}: card {card_lines.label(card)}'s done line says its fast check {why}, and "
                  f"{passed}, so it goes in", flush=True)
        elif why:
            refused.append(f"card {card_lines.label(card)}'s fast check {why}, as its done line says: \"{line}\"")
    if refused:
        raise cli.ColonyError(f"colony batch {b.name} refuses {'; '.join(refused)}. To clear it, {RERUN_STEP}")


def assemble(b: Batch) -> None:
    """Make the batch branch in its own worktree from the start point and merge each card branch into it."""
    started, clock = time.time(), time.strftime("%H:%M")
    _git(b.root, "fetch", "origin")
    for card, branch in b.cards.items():
        b.cards[card] = card_ref(b, card, branch)
    add_worktree(b.root, b.wt, "--no-track", "-b", b.branch, start=b.start)
    b.reports.mkdir(parents=True, exist_ok=True)
    b.state.update(batch=b.name, branch=b.branch, cards=b.cards, pid=os.getpid(), keep_open=sorted(b.keep_open))
    for ref in b.cards.values():
        merge_into_batch(b, ref)
    b.minute("assemble", (time.time() - started) / 60, clock=clock)
    b.install(b.wt)


def resume(b: Batch) -> None:
    """Go on with a stopped batch in its own worktree (`colony batch --resume`): load its state.json, keeping every
    round it recorded, and merge what each card's branch gained since the stop. The next round then checks, reviews
    and walks only that change and what failed before (gate), never the whole batch again."""
    from colony import recover

    path = b.reports / "state.json"
    if not path.is_file():
        raise Refused(f"{b.wt} holds no state.json to go on from: run the batch under a new --name, without --resume")
    saved = json.loads(path.read_text())
    if saved.get("pid") not in (None, os.getpid()) and recover.alive(saved["pid"]):
        raise Refused(f"the batch still runs, as process {saved['pid']}: `colony status --name {b.name}` follows it")
    if saved.get("result") and not str(saved["result"]).startswith("stopped"):
        raise Refused(f"the batch already ended ({saved['result']}), so there is nothing to go on with")
    started, clock = time.time(), time.strftime("%H:%M")
    b.state = {**b.state, **saved, "running": {}, "pid": os.getpid()}
    b.state.pop("result", None)
    b.state.pop("cant_run", None)  # a resume follows a fix, so a host that replied "can't run here" is asked again

    if not b.on and not b.here and b.state.get("on"):
        b.on = str(b.state["on"])  # the host an earlier run moved to (Batch.move_away)
        live_host(b.config, b.on)
    b.state["keep_open"] = sorted(b.keep_open | set(saved.get("keep_open") or []))  # a resume keeps the first run's too
    _git(b.root, "fetch", "origin")
    for card, branch in b.cards.items():
        b.cards[card] = card_ref(b, card, branch)
    b.state["cards"] = b.cards
    before = b.git("rev-parse", "HEAD")
    for ref in b.cards.values():
        merge_into_batch(b, ref)
    b.save()
    b.minute("resume", (time.time() - started) / 60, clock=clock)
    head = b.git("rev-parse", "HEAD")
    if head != before:
        b.install(b.wt)
    print(f"colony batch {b.name}: goes on after its {len(b.state['rounds'])} recorded rounds, "
          + (f"with the cards' new commits, {before[:9]}..{head[:9]}" if head != before else "with no new commit"),
          flush=True)


def send_back(b: Batch, r: int, findings: list[Finding]) -> None:
    """Stop the batch when round r's checks fail with every card merged before any fixer touched the branch: round 1,
    or the first round of a resumed batch, whose cards their builders fixed. A card's done line holds only once the
    cards pass the checks together, so each failing line goes back to the builder of the card that last changed its
    file (owner_of), or of every card when none did, never to a fixer. gate has already left out the failures the
    start commit shows alone (split_on_start)."""
    blamed: dict[str, list[str]] = {}
    for f in findings:
        if f.source != "checks":
            continue
        path = _resolve(b, f.path) if f.path else ""
        touched = path and any(b.git("log", "-1", "--format=%h", f"{b.start}..{ref}", "--", path, check=False)
                               for ref in b.cards.values())
        card = card_lines.label(owner_of(path, b.cards, b.wt, b.start)) if touched else "every card"
        blamed.setdefault(card, []).append(f.text)
    if not blamed:
        return
    named = "; ".join(f"{card}: {', '.join(texts[:FIX_LINES])}" for card, texts in blamed.items())
    raise Stop(f"round {r}'s checks fail on {b.branch} with every card merged ({named}), so no fixer runs and each "
               f"card goes back to its builder with these lines. Once its builder has fixed it on the card's branch with "
               f"every other card of the batch merged in, and its fast check passes, run the batch again with "
               f"--resume. checks-{r}.md has the whole result")


def walk_after(config: dict) -> float:
    """[gate] walk_after_minutes: the minutes the person has to walk a round's changed screens before the walker
    does, WALK_AFTER by default; 0 walks at once."""
    return float(config["gate"].get("walk_after_minutes", WALK_AFTER))


def walked(config: dict, args) -> int:
    """Run `colony walked <name> pass|fail [what]`: leave the person's walk for the batch round waiting on it, as a walk
    report (parse_walk) that stands in for the walker's. `colony walked <name> walker` ends the round's wait for the
    person at once and hands the walk to the walker, whose report is the round's: no pass or fail is made up, and the
    batch's screen checks stay as they were (person_walk). A pass or a fail also takes the batch's screens off the
    later list (later_clear), even once the batch has ended; a fail then needs a card of what failed."""
    what = " ".join(args.what).strip()
    cleared = later_clear(config, args.name) if args.result == "pass" or (args.result == "fail" and what) else 0
    if cleared:
        print(f"colony walked: batch {args.name}'s {cleared} screens are off the later list"
              + (f'; make a card of what failed: "{what}"' if args.result == "fail" else ""))
    folder = _find_reports(config, args.name, args)
    if folder is None:
        if cleared:
            return 0
        print(f"colony walked: no batch named {args.name} on this computer")
        return 1
    if args.result == "walker":
        if what:
            print("colony walked: `walker` hands the walk to the walker and takes no words; a person's finding goes in "
                  'a fail, such as: colony walked <name> fail "the save does nothing"')
            return 1
        (folder / WALKED).write_text("walk: walker\n\nThe person did not walk the screens: the walker walks them now.\n",
                                     newline="\n")
        print(f"colony walked: batch {args.name}'s round waiting on the person sends its walker now")
        return 0
    if args.result == "fail" and not what:
        print('colony walked: a fail says what failed, such as: colony walked <name> fail "the save does nothing"')
        return 1
    note = f"\n- {what}\n" if what else ""
    (folder / WALKED).write_text(f"walk: {args.result}\n\nThe person walked the screens.\n{note}", newline="\n")
    print(f"colony walked: batch {args.name} has the person's walk: {args.result}")
    record_look(config, args, folder)
    return 0


def record_look(config: dict, args, folder: Path) -> None:
    """Record the person's pass or fail as the last look of each step the batch changed: those its cards named, kept
    in its state.json (card_steps), and each step that uses one."""
    from colony import journeys, wait

    named = wait.read_json(folder / "state.json", {}).get("steps") or []
    if not named or (mapped := journeys.load(config, _root(config, args))) is None:
        return
    ids = list(journeys.spread(mapped, dict.fromkeys(named, "named")))
    journeys.record_walks(config, "look", dict.fromkeys(ids, args.result), args.name)
    print(f"colony walked: recorded as the last look of {', '.join(ids)}")


def person_waits(b: Batch) -> bool:
    """Whether a round can wait for the person's walk: `[gate] walk_after_minutes` above 0, no dry run, and a lead to
    ask."""
    return walk_after(b.config) > 0 and not b.dry and bool(b.lead)


def person_away(b: Batch, now: float | None = None) -> str:
    """Why the batch's person counts as away from this computer, or "" when they count as here (away_reason)."""
    return away_reason(b.config, b.person, b.root, now)


def away_reason(config: dict, person: str, root=None, now: float | None = None) -> str:
    """Why the person counts as away from this computer, or "" when they count as here, read in order: they said so
    with `colony away`, until `colony back` or the time they named (profile.stated_away); the time is inside their
    quiet hours (profile.quiet_hours); or the last prompt they typed in a lead or an orchestrator session on this
    computer (recover.last_typed) is older than `[gate] walk_after_minutes`. With no such prompt yet, they count as
    here. Only this computer's sessions count, so a comment from their phone does not."""
    from datetime import datetime

    from colony import profile, recover

    now = time.time() if now is None else now
    stated = profile.stated_away(config, person, now)
    if stated is not None:
        until = stated.get("until")
        return "they said they are away" + (f", until {datetime.fromtimestamp(until):%H:%M}"
                                            if isinstance(until, (int, float)) else "")
    hours = profile.quiet_hours(config, person or None, root)
    clock = datetime.fromtimestamp(now)
    if profile.in_quiet_hours(hours, clock.hour * 60 + clock.minute):
        return f"it is {clock:%H:%M} here, inside their quiet hours, {hours[0]}"
    minutes, typed = walk_after(config), recover.last_typed(config, person)
    if minutes > 0 and typed and now - typed > minutes * 60:
        return (f"they last typed in a lead or orchestrator session on this computer {(now - typed) / 60:.0f} min "
                f"ago, more than [gate] walk_after_minutes ({minutes:g})")
    return ""


# The later list: the changed screens a batch with screen checks `later` leaves for the person to walk when back.
# One list for the project on this computer, ~/.colony/<project>/later.json, which `colony walked` empties batch by
# batch, even after the batch ended.
LATER = "later"


def later_path(config: dict) -> Path:
    from colony import wait

    return wait.state_path(config["project"]["name"], LATER)


def change_later(config: dict, change) -> list[dict]:
    """Change the later list under its lock, and return it as written."""
    from colony import wait

    path = later_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as handle, portable.lock(handle):
        found = wait.read_json(path, [])
        found = [entry for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []
        found = change(found)
        wait.write_json(path, found)
    return found


def later_entries(config: dict) -> list[dict]:
    """The screens waiting in the later list, oldest first."""
    from colony import wait

    found = wait.read_json(later_path(config), [])
    return [entry for entry in found if isinstance(entry, dict)] if isinstance(found, list) else []


def round_walk_screens(config: dict, rounds: list[dict], changed: list[str]) -> list[str]:
    """The screens a round walks, or waits on under `later`: those its changed files feed (walk_screens), and,
    when an earlier walk's failure is still open (open_walk_failure), the screens that walk covered, which its round
    record keeps as `screens`."""
    fed, loose = walk_screens(config, changed)
    again = (open_walk_failure(rounds) or {}).get("screens") or []
    return list(dict.fromkeys([*again, *(fed or loose)]))


def later_add(b: Batch, r: int, changed: list[str]) -> list[str]:
    """Put the screens round r walks (round_walk_screens) on the later list, a failed walk's included, each once
    per batch, with the batch, its branch and its pull request once it opens (later_opened); return the screens."""
    screens = round_walk_screens(b.config, b.state["rounds"], changed)

    def add(found: list[dict]) -> list[dict]:
        listed = {entry.get("screen") for entry in found if entry.get("batch") == b.name}
        return found + [{"batch": b.name, "screen": screen, "round": r, "branch": b.branch, "pr": "",
                         "at": time.time()} for screen in screens if screen not in listed]

    if screens:
        change_later(b.config, add)
    return screens


def later_opened(b: Batch, url: str) -> str:
    """Name the batch's pull request on its screens in the later list, once it opens. Returns why the batch doesn't
    land on its own while any of them waits, for land, or ""."""
    waiting = []

    def name_pr(found: list[dict]) -> list[dict]:
        for entry in found:
            if entry.get("batch") == b.name:
                entry["pr"] = url
                waiting.append(entry.get("screen"))
        return found

    change_later(b.config, name_pr)
    return f"its {len(waiting)} changed screens wait in the later list for the person's walk" if waiting else ""


def later_clear(config: dict, name: str) -> int:
    """Take batch `name`'s screens off the later list; how many there were."""
    gone = []
    change_later(config, lambda found: [entry for entry in found if entry.get("batch") != name or gone.append(entry)])
    return len(gone)


def later_lines(config: dict) -> list[str]:
    """The later list as lines for `colony checks`: each screen with its batch, its pull request or branch, and how to
    walk it."""
    found = later_entries(config)
    if not found:
        return ["Screens waiting for you: none"]
    lines = [f"Screens waiting for you: {len(found)}"]
    for entry in found:
        name = entry.get("batch", "")
        where = entry.get("pr") or f"branch {entry.get('branch', '')}, its pull request not open yet"
        lines.append(f"- {entry.get('screen', '')}, batch {name}, {where}: walk it there, then `{cli.NAME} walked "
                     f"{name} pass` or `fail \"<what>\"`")
    return lines


def walk_checkout(b: Batch, head: str) -> None:
    """Move the walk worktree to the round's head, making it the first time."""
    if b.walk_wt.exists():
        _git(b.walk_wt, "checkout", "--detach", head)
    else:
        add_worktree(b.root, b.walk_wt, "--detach", start=head)
        try:
            b.install(b.walk_wt, here=True)
        except Stop as e:
            if not b.away:
                raise
            print(f"colony batch {b.name}: the walk's install fails here while the checks run on {b.away}, so the "
                  f"walker gets the worktree uninstalled: {e}", flush=True)


def guide_round(b: Batch, r: int, head: str, changed: list[str]) -> str:
    """Run the guide for round r before the person is asked: it opens the changed screen in a visible browser on this
    computer, signed in with a test account, or stopped on a real account's sign-in, and writes its steps to
    guide-<r>.md. Returns where the browser waits, for the walk line, or "" when the guide could not set it up, which
    leaves the round's line as it was before the guide."""
    from colony import presence

    walk_checkout(b, head)
    report = b.reports / f"guide-{r}.md"
    try:
        run_agent(b, "guide", guide_prompt(b, r, head, changed), b.walk_wt, f"guide-r{r}", report, parse_guide,
                  add_dirs=[b.reports])
    except Stop as e:
        print(f"colony batch {b.name}: round {r}'s guide set up no browser, so the person is asked without one: {e}",
              flush=True)
        return ""
    found = parse_guide(report.read_text()) if report.exists() else None
    if found is None:
        return ""
    status, url = found
    where = f" at {url}" if url else ""
    if status == "sign-in":
        return f"the browser on {presence.computer()} waits on a sign-in{where} for the person to sign in themselves"
    return f"the browser on {presence.computer()} is open{where}"


def close_guide(b: Batch, r: int) -> None:
    """Once the person answered or the wait ended, stop the stack the guide started, by its report's `stop:` line,
    and close its agent-browser window. Each step is best-effort: what fails is printed, and the round goes on."""
    report = b.reports / f"guide-{r}.md"
    stop = GUIDE_STOP.search(report.read_text()) if report.exists() else None
    steps = []
    if stop and stop.group(1).lower() != "none":
        steps.append(stop.group(1))
    if walk_browser(b.config) == "agent-browser":
        steps.append(shlex.join(["agent-browser", "--session", guide_session(b.name), "close"]))
    for step in steps:
        command, shell, env = portable.shell(step, dict(os.environ))
        try:
            portable.run_within(command, 120, shell=shell, cwd=b.walk_wt, env=env, capture_output=True)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"colony batch {b.name}: round {r}'s guide left something running: {step}: {e}", flush=True)


WALK_SCREENS_LEAST = 20  # the characters of screen names a walk line keeps before it words its ask shorter


def walk_line(name: str, r: int, screens: list[str], where: str, minutes: float, most: int) -> str:
    """The walk line for round r, at most `most` characters: the screens, the guide's note `where` on the browser,
    and the ask naming `colony walked <name> pass`, `fail` and `walker`. To fit, the screens are cut first, down to
    WALK_SCREENS_LEAST, then the ask is worded shorter. The note stays whole, since the person acts on it, such as
    signing in at its URL; it is cut only when even the shorter ask and the least screens leave it no room, where a
    line over `most` would never be posted."""
    head, least = f"walk: round {r} changed ", WALK_SCREENS_LEAST
    note = f"; {where}" if where else ""
    asks = (f"; ask the person to try them, then run `{cli.NAME} walked {name} pass` or `fail \"<what>\"`, or "
            f"`walker` to send the walker now, else it walks in {minutes:g} min",
            f"; ask the person, then `{cli.NAME} walked {name} pass`, `fail \"<what>\"` or `walker` now, else it walks "
            f"in {minutes:g} min")
    ask = next((a for a in asks if len(head) + least + len(note) + len(a) <= most), asks[-1])
    if len(head) + least + len(note) + len(ask) > most:
        note = note[:most - len(head) - least - len(ask) - 1] + "…"
    tail = note + ask
    room = max(least, min(100, most - len(head) - len(tail)))
    what = ", ".join(screens[:3]) + (f" and {len(screens) - 3} more" if len(screens) > 3 else "")
    what = what or "no screen, so the flows the last walk failed"
    what = what if len(what) <= room else what[:room - 1] + "…"
    return f"{head}{what}{tail}"


def person_walk(b: Batch, r: int, changed: list[str], where: str = "") -> str:
    """Give the person `[gate] walk_after_minutes` to walk round r's changed screens first: post one line for the
    lead, who asks them, naming `where` the guide left the browser when it did, and wait for the answer `colony walked`
    leaves. Returns the answer, a walk report starting `walk: pass` or `walk: fail`, kept as walked-<r>.md; or "" when
    none came in time, which marks the batch's screen checks as fallen back to the walker's walk from round r (`once_from` in
    state.json); when `colony walked <name> walker` handed the walk to the walker, at the next WALK_POLL, with the
    screen checks left as they were; or when there is no wait: 0 minutes, a dry run, or a batch with no lead to ask.
    The walk line names all three answers. To fit MAX_LINE it cuts the screens to their least, then words the ask
    shorter, and keeps the guide's note on the browser whole, since the person acts on it, such as signing in at its
    URL; only a note too long for any line is cut (walk_line)."""
    minutes = walk_after(b.config)
    if not person_waits(b):
        return ""
    from colony import transport, wait

    (b.reports / WALKED).unlink(missing_ok=True)  # an answer left before this round asked is not this round's
    fed, loose = walk_screens(b.config, changed)
    screens = fed or loose
    sentence = walk_line(b.name, r, screens, where, minutes, wait.MAX_LINE)
    try:
        transport.send(b.config, b.lead, wait.checked(wait.compose(b.lead, sentence, f"batch-{b.name}"), sentence))
    except (cli.ColonyError, OSError) as e:
        print(f"colony batch {b.name}: the walk line was not posted, so the walker walks now: {e}", flush=True)
        return ""
    print(f"colony batch {b.name}: round {r} waits up to {minutes:g} min for the person's walk", flush=True)
    path, end = b.reports / WALKED, time.time() + minutes * 60
    while True:
        if path.exists():
            answer = path.read_text()
            path.replace(b.reports / f"walked-{r}.md")  # a repeated round overwrites it, on Windows too
            if parse_walk(answer) is None:  # `colony walked <name> walker`: no pass or fail, the walker walks now
                print(f"colony batch {b.name}: round {r}'s walk goes to the walker now, as `{cli.NAME} walked` asked",
                      flush=True)
                return ""
            return answer
        if time.time() >= end:
            then = "once" if b.walks == "once" else "and walks again after a failed walk until one passes"
            print(f"colony batch {b.name}: no walk from the person in {minutes:g} min, so the walker walks {then}",
                  flush=True)
            with b.lock:
                b.state["once_from"] = r
                b.save()
            return ""
        time.sleep(WALK_POLL)


def round_screens(b: Batch) -> str:
    """How a round walks, as walk_skip reads it: `here` while the person is asked, `later` when no one walks, else
    the walker's walk, once or loop, which a `here` wait that ended with no answer falls back to (person_walk)."""
    if b.screens == "here" and not b.state.get("once_from"):
        return "here"
    return "later" if b.screens == "later" else b.walks


def screen_mode(b: Batch, now: float | None = None) -> tuple[str, str, str]:
    """The screen checks a round follows, read at its start: who looks, how hard the walker looks, and why. The
    person's own (profile.screen_checks), except that `here` becomes their away mode (profile.away_mode) while they
    are away (person_away), so no one is asked then."""
    from colony import profile

    who, walks = profile.screen_checks(b.config, b.person or None, b.root)
    if who != "here":
        return who, walks, f"the person's screen checks are {profile.shown_checks(who, walks)}"
    away = person_away(b, now)
    if not away:
        return who, walks, "the person's screen checks are here, and they count as at this computer"
    who, walks = profile.away_mode(b.config, b.person or None, b.root)
    return who, walks, f"the person counts as away, since {away}, so here becomes their away mode"


def walk_round(b: Batch, r: int, head: str, changed: list[str]) -> dict | None:
    """With the person's screen checks `here`, no fallback yet, and a changed screen, the guide opens the changed
    screen for them (guide_round) and they get their time to walk first (person_walk): their answer becomes the
    round's walk report, and no walker runs. Otherwise, such as a round that walks again after a failed walk with no
    screen changed, which asks no one, move the walk worktree to the round's head and run the walker there on the
    screens the round's `changed` files feed; return its run's result (run_agent)."""
    if b.screens == "here" and not b.state.get("once_from") and any(walk_screens(b.config, changed)):
        where = guide_round(b, r, head, changed) if person_waits(b) else ""
        answer = person_walk(b, r, changed, where)
        if where:
            close_guide(b, r)
        if answer:
            (b.reports / f"walk-{r}.md").write_text(answer, newline="\n")
            return None
    walk_checkout(b, head)
    result = run_agent(b, "walker", walker_prompt(b, r, head, changed), b.walk_wt, f"walk-r{r}",
                       b.reports / f"walk-{r}.md", parse_walk, add_dirs=[b.reports], model=walk_model(b))
    record_step_walks(b, r)
    return result


def record_step_walks(b: Batch, r: int) -> None:
    """Record the walker's `step <id>: pass|fail` lines of round r's report as each changed step's last walk, and keep
    each changed step's newest screenshots (journeys.keep_newest_shots)."""
    from colony import journeys

    report = b.reports / f"walk-{r}.md"
    if not report.exists() or not (ids := walked_steps(b)):
        return
    journeys.keep_newest_shots(b.config, ids)
    found = {step: result for step, result in journeys.parse_step_walks(report.read_text()).items() if step in ids}
    if found:
        journeys.record_walks(b.config, "walk", found, b.name)


def round_areas(b: Batch, prev: dict | None, changed: list[str]) -> list[str] | None:
    """The check areas a round runs, in `[checks] areas` order: the areas its change touches (areas_of), and after a
    fix round also the areas whose checks failed in that round; the demo review checks every area. None when the
    batch names no areas, so the whole check command runs every round."""
    every = list(check_areas(b.config))
    if not every or b.demo:
        return every or None
    areas = set(areas_of(b.config, changed, checked=True)) | set((prev or {}).get("failed_areas") or [])
    return [name for name in every if name in areas]


def failed_areas(b: Batch, ran: list[str] | None, failures: list[Finding]) -> list[str]:
    """The areas among `ran` that a round's check failures are in: each failing file's areas, and every area that
    ran for a failure that names no file or a file no area claims."""
    if not ran:
        return []
    hit = set()
    for f in failures:
        path = _resolve(b, f.path) if f.path else ""
        mine = set(areas_of(b.config, [path])) & set(ran) if path else set()
        hit |= mine or set(ran)
    return [name for name in ran if name in hit]


def timing_tests(output: str, tests: list[str]) -> list[str]:
    """The failing tests a timeout or a time limit explains: each test with at least one reason, every one of which
    names a timeout or a time limit (TIMING). A test's reasons are what follows ` - ` on its own lines, its detail
    lines (failure_lines), and the section header its line sits in when that header names a time limit. A test with
    no reason is never a timing failure."""
    if not TIMING.search(output):
        return []
    lines, blocks, headers = failure_lines(output)
    picked = []
    for test in tests:
        reasons = []
        for i, block in blocks.items():
            if test not in lines[i]:
                continue
            if " - " in lines[i]:
                reasons.append(lines[i].split(" - ", 1)[1])
            reasons += [lines[j] for j in block]
            if TIMING.search(headers[i]):
                reasons.append(headers[i])
        if reasons and all(TIMING.search(reason) for reason in reasons):
            picked.append(test)
    return picked


def rerun_timeouts(b: Batch, r: int, output: str, failures: list[Finding], log: Path) -> tuple[list[Finding], list[str]]:
    """Run each failing test a timeout or a time limit may explain (timing_tests) once more by itself with
    `[checks] rerun`, its `{test}` filled in, appending each run to the round's log. Returns the findings that still
    count and the tests that passed alone. Nothing reruns without `[checks] rerun`, or past RERUN_MAX failing tests."""
    cmd = b.config.get("checks", {}).get("rerun")
    tests = [test_id(f) for f in failures if test_id(f)]
    if not cmd or not tests or len(tests) > RERUN_MAX:
        return failures, []
    timed = timing_tests(output, tests)
    if not timed:
        return failures, []
    step, cleared = f"rerun-r{r}", []
    started, clock = time.time(), time.strftime("%H:%M")
    b.running(step, True)
    with log.open("a") as out:
        for test in timed:
            out.write(f"\n=== colony: {test}, once more by itself ===\n")
            out.flush()
            command, shell, env = portable.shell(cmd.replace("{test}", shlex.quote(test)), b.check_env())
            proc = b.spawn(command, shell=shell, cwd=b.wt, env=env, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT)
            try:
                code = portable.waited(proc, min(RERUN_SECONDS, round_cap(b) or RERUN_SECONDS))
            except subprocess.TimeoutExpired:
                portable.stop_group(proc)
                code = None
            finally:
                b.ended(proc)
            out.write(f"=== colony: {test} {'passed alone' if code == 0 else 'failed again'} ===\n")
            out.flush()
            if code == 0:
                cleared.append(test)
    b.running(step, False)
    b.minute(step, (time.time() - started) / 60, clock=clock)
    return [f for f in failures if test_id(f) not in cleared], cleared


def stray_type_errors(output: str, changed: list[str], wt: Path) -> list[str]:
    """The files a failed run's type errors name (TYPE_ERROR), when they are its only failures and the batch changes
    none of those files, as a type checker starved for time under load reports on code no card touched. Empty when a
    test failed, another failure shows (FAILURE_SIGNAL), a `FAIL <step>` line holds no type error below it, or an
    error names a changed file, by its path from the checkout or from a folder in it. A Windows path, such as
    pyright's `c:\\repo\\src\\a.py`, is read with forward slashes and its checkout matched in any case."""
    prefixes = tuple(dict.fromkeys(f"{path.as_posix()}/".lower() for path in (wt, wt.resolve())))
    places, typed = [], True  # typed: the `FAIL <step>` being read has a type error below it
    for line in output.splitlines():
        if PYTEST_FAILED.search(line) or JS_FAILED.search(line) or PYTEST_ERROR.match(line):
            return []
        if line.startswith("FAIL"):
            if not typed:
                return []
            typed = False
        if error := TYPE_ERROR.match(line):
            path = error["path"].replace("\\", "/")
            path = next((path[len(p):] for p in prefixes if path.lower().startswith(p)), path)
            if any(name == path or name.endswith(f"/{path}") for name in changed):
                return []
            places.append(path)
            typed = True
        elif FAILURE_SIGNAL.search(line):
            return []
    return sorted(set(places)) if typed else []


def busy_load(config: dict) -> str:
    """This computer's load as `a load of 18.0 on 18 cores` when it is at or past its load limit
    (capacity.load_limit), else an empty string."""
    from colony import capacity

    count = capacity.cores()
    load = capacity.read_load(count)
    return f"a load of {load:.1f} on {count} cores" if load is not None and load >= capacity.load_limit(config, count) \
        else ""


def rerun_stray_type_errors(b: Batch, r: int, cmd: str, output: str, log: Path, cap: float,
                            env: dict | None) -> tuple[int | None, str, str]:
    """Run a failed round's checks once more, appending the run to the round's log, when its only failures are type
    errors on files the batch does not change (stray_type_errors) and this computer is busy (busy_load). Returns the
    rerun's exit code and output with the line checks-<r>.md gets, or None, `output` and "" when nothing reran. The
    rerun runs on the slots the first run holds, with `env` naming them, and stops past `cap` seconds."""
    from colony import checks

    places = stray_type_errors(output, b.git("diff", "--name-only", f"origin/{b.project['base']}...HEAD").splitlines(),
                               b.wt)
    load = busy_load(b.config) if places else ""
    if not load:
        return None, output, ""
    step, started, clock = f"rerun-r{r}", time.time(), time.strftime("%H:%M")
    marker = f"\n=== colony: the checks once more, since their only errors are type errors in files no card " \
             f"changes, at {load} ===\n"
    b.running(step, True)
    with log.open("a") as out:
        out.write(marker)
        out.flush()
        command, shell, env = portable.shell(cmd, {**b.check_env(), **(env or {})})
        proc = b.spawn(command, shell=shell, cwd=b.wt, env=env, stdin=subprocess.DEVNULL, stdout=out,
                       stderr=subprocess.STDOUT)
        try:
            code = checks.wait_capped(proc, cap)
        finally:
            b.ended(proc)
    b.running(step, False)
    b.minute(step, (time.time() - started) / 60, clock=clock)
    if code is None:
        raise Stop(f"round {r}'s checks ran past their cap of {checks.span(cap)} once more and were stopped; their "
                   f"log is {log}")
    named = ", ".join(places[:3]) + (f" and {len(places) - 3} more" if len(places) > 3 else "")
    line = f"- the first run failed only on type errors in files no card changes ({named}), at {load}, so the " \
           f"checks ran once more and {'passed' if code == 0 else 'failed again'}"
    return code, log.read_text(errors="replace").split(marker, 1)[1], line


TEST_COUNT = re.compile(r"\b\d+ (?:passed|failed|tests?)\b")  # a runner's count line, such as `412 passed, 3 skipped`


def checks_facts(b: Batch, where: str = "", minutes: float | None = None, output: str = "", last: str = "",
                 log: str = "") -> list[str]:
    """checks-<round>.md's lines under its result line, so a reader with only the tracked reports can tell what ran:
    the commit and tree it ran on, where it ran and how long it took, the runner's own count line when its output has
    one apart from the result line, and where its log stays, since no log is committed. `where` is a host's name, or
    "" for this computer."""
    from colony import presence

    sha, tree = ((b.git("rev-parse", "HEAD", "HEAD^{tree}") or "").split() + ["?", "?"])[:2]
    here = presence.computer()
    lines = [f"- commit {sha} (tree {tree})"]
    if minutes is not None:
        lines.append(f"- ran on {where or f'this computer ({here})'} in {minutes:.1f} minutes")
    count = next((line.strip(" =") for line in reversed(output.splitlines()) if TEST_COUNT.search(line)), "")
    if count and count not in last:
        lines.append(f"- tests: {count}")
    if log:
        lines.append(f"- log: `{log}` on {where or here}, not committed")
    return lines


def run_checks(b: Batch, r: int, cmd: str, proc: subprocess.Popen, log: Path, started: float, clock: str,
               watcher: threading.Thread | None = None, cap: float = 0, env: dict | None = None):
    """Wait for the round's background checks, run them once more when they failed only on type errors outside the
    batch's change on a busy computer (rerun_stray_type_errors), rerun the tests a timeout may have failed
    (rerun_timeouts), and write checks-<r>.md; return (passed, result line, failures, the run's minutes before any
    rerun). `env` names the slots the run holds, which a rerun runs on too. The checks pass after
    a failed run when every failing test passed alone and the output shows no other failure (other_failures). A run
    that exits 0 but only says NOT RUN (ran_nothing) blocks nothing, and its line starts ONLY_NOT_RUN, so the round
    and the pull request say the checks did not run. A run past `cap` seconds, `[checks] caps`, is stopped, and stops
    the batch. `watcher` is the thread that marks the first failure as it streams (checks.watch_log)."""
    from colony import checks

    code = checks.wait_capped(proc, cap)
    b.ended(proc)
    if watcher is not None:
        watcher.join(timeout=5)
    if code is None:
        b.running(f"checks-r{r}", False)
        b.minute(f"checks-r{r}", (time.time() - started) / 60, clock=clock)
        raise Stop(f"round {r}'s checks ran past their cap of {checks.span(cap)} and were stopped; their log is {log}")
    minutes = (time.time() - started) / 60
    b.running(f"checks-r{r}", False)
    b.minute(f"checks-r{r}", minutes, clock=clock)
    output, again = log.read_text(errors="replace"), ""
    if code:
        rerun, output, again = rerun_stray_type_errors(b, r, cmd, output, log, cap, env)
        code = code if rerun is None else rerun
    last = next((line.strip() for line in reversed(output.splitlines()) if line.strip()), "no output")
    failures, cleared = ([], []) if code == 0 else rerun_timeouts(b, r, output, parse_check_failures(output), log)
    passed = code == 0
    if cleared and not failures:
        others = other_failures(output, set(cleared))
        passed = not others
        failures = [Finding("", 0, "checks failed: " + "; ".join(others[:5]))] if others else []
    if passed and code == 0 and ran_nothing(output):
        last = f"{ONLY_NOT_RUN}{last}"
    status = ("not run" if last.startswith(ONLY_NOT_RUN) else "pass") if passed else "fail"
    summary = [f"checks: {status}", "", f"`{cmd}` exited {code}: {last}", "",
               *checks_facts(b, "", minutes, output, last, log.name)]
    alone = ([again] if again else []) + [f"- passed alone on a rerun, so not counted: {test}" for test in cleared]
    (b.reports / f"checks-{r}.md").write_text("\n".join(summary + alone + [f"- {f.text}" for f in failures]) + "\n",
                                              newline="\n")
    return passed, last, failures, minutes


def hold_slots(b: Batch, what: str, stack: contextlib.ExitStack) -> dict:
    """Take a slot of each lock a batch's checks hold (checks.batch_locks), `tests`, `batch-checks` and each
    `[checks] locks` lock, into `stack`, which frees them when it closes; return the environment that names the slots (capacity.slot_env). With
    no slot free, the batch waits in each lock's queue in arrival order and never times out while it keeps its place
    (capacity.hold). First the check waits its turn while this computer is past its load limit
    (capacity.wait_for_room)."""
    from colony import capacity, checks

    note = {"pid": os.getpid(), "session": os.environ.get(cli.SESSION_ENV, ""),
            "command": f"{cli.NAME} batch {b.name}: {what}"}
    try:
        capacity.wait_for_room(capacity.load_limit(b.config), note, stop=lambda: b.stopping)
    except cli.ColonyError as e:
        raise Stop(f"{what} did not start: {e}") from None
    try:
        held = stack.enter_context(capacity.hold_all(checks.batch_locks(b.config), None, note))
    except cli.ColonyError as e:
        raise Stop(f"{what} found no free slot: {e}") from None
    return capacity.slot_env(held)


def docs_only(b: Batch) -> bool:
    """Whether every path the batch changes against its base is documentation, by `[cycle] docs` (cycle.is_docs). Such
    a batch's round checks take seconds, so they take no `tests` or `batch-checks` slot and wait for no load limit."""
    from colony import cycle

    changed = b.git("diff", "--name-only", f"origin/{b.project['base']}...HEAD", check=False).splitlines()
    return bool(changed) and all(cycle.is_docs(path, b.config) for path in changed)


def queued(b: Batch, r: int, since: float, clock: str, seconds: float | None = None) -> tuple[float, str]:
    """Write `checks-queue-r<r>`, the minutes round r's checks waited for a slot: `seconds`, a host's own wait, else
    the time since `since`. A wait under QUEUE_SECONDS writes nothing. Return the time and clock the checks start
    from, now, so `checks-r<r>` holds check time alone."""
    now = time.time()
    seconds = now - since if seconds is None else seconds
    if seconds >= QUEUE_SECONDS:
        b.minute(f"checks-queue-r{r}", seconds / 60, clock=clock)
    return now, time.strftime("%H:%M")


def failure_key(finding: Finding) -> str:
    """What makes two runs' failures the same one: the test it names, else its text without durations."""
    return test_id(finding) or DURATION.sub("", finding.text)


def start_failures(b: Batch, r: int, cmd: str) -> tuple[str, set[str]]:
    """The batch's start commit, and the failures `cmd` shows there alone, without the cards, each as failure_key:
    none when it passes there, or when the install fails there, which tells nothing. It runs once per command in a
    batch, in a worktree of its own that it removes after, and state.json keeps the answer. The ledger keeps it too,
    by the commit's code and the command, so a later batch from the same start reuses it (checks.keep)."""
    from colony import checks

    sha = b.git("merge-base", "HEAD", b.start)
    known = b.state.setdefault("start_checks", {})
    kept = f"{sha} {cmd}"  # by the commit too: a merge of the base (merge_newer_checks) moves the merge base
    if kept in known:
        return sha, set(known[kept])
    key, _, tree = checks.commit_key(b, sha, cmd)
    hit = checks.lookup(checks.colony_home(b.config), key) if checks.settings(b.config)["reuse"] else None
    if hit and hit.get("result") in ("pass", "fail"):
        failing = set(hit.get("failures") or []) if hit["result"] == "fail" else set()
        b.saved(f"start-checks-r{r}", float(hit.get("seconds") or 0) / 60)
        known[kept] = sorted(failing)
        b.save()
        return sha, failing
    if b.away:
        return sha, start_failures_away(b, r, cmd, sha, key, tree, kept)
    wt = b.worktrees / f"{b.tag}-batch-{b.name}-start"
    step, started, clock = f"start-checks-r{r}", time.time(), time.strftime("%H:%M")
    b.running(step, True)
    try:
        if wt.exists():
            _git(b.root, "worktree", "remove", "--force", str(wt))
        add_worktree(b.root, wt, "--detach", start=sha)
        try:
            b.install(wt)
        except Stop:
            return sha, set()
        log = b.reports / f"checks-start-{r}.log"
        with contextlib.ExitStack() as slots, log.open("wb") as out:
            slot_env = hold_slots(b, f"round {r}'s checks on the start commit", slots)
            command, shell, env = portable.shell(cmd, {**b.check_env(), **slot_env})
            proc = b.spawn(command, shell=shell, cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT)
            try:
                code = checks.wait_capped(proc, round_cap(b))
            finally:
                b.ended(proc)
        output = log.read_text(errors="replace")
        if code is None:  # past the round's cap: the start commit tells nothing, and nothing is kept
            with (b.reports / f"checks-{r}.md").open("a") as out:
                out.write(f"- the run on {b.start} alone was stopped past its cap of {checks.span(round_cap(b))}, "
                          "so it tells nothing\n")
            return sha, set()
        failing = {failure_key(f) for f in parse_check_failures(output)} if code else set()
    finally:
        _git(b.root, "worktree", "remove", "--force", str(wt), check=False)
        b.running(step, False)
        b.minute(step, (time.time() - started) / 60, clock=clock)
    last = next((line.strip() for line in reversed(output.splitlines()) if line.strip()), "no output")
    checks.keep(b, key, sha, tree, cmd, "fail" if code else "pass", last, (time.time() - started) / 60, failing)
    known[kept] = sorted(failing)
    b.save()
    return sha, failing


def start_failures_away(b: Batch, r: int, cmd: str, sha: str, key: str, tree: str, kept: str) -> set[str]:
    """start_failures for a batch that runs away (Batch.away): the start commit's checks run on that host, which
    installs first. None fail when it doesn't take them or can't install, which tells nothing, and nothing is kept."""
    from colony import checks

    step, started, clock = f"start-checks-r{r}", time.time(), time.strftime("%H:%M")
    b.running(step, True)
    try:
        _, hosts, why = remote_checks.placed(b)
        reply = remote_checks.run_round(b, r, cmd, [], sha, hosts=hosts, why=why, ref=sha) if hosts else None
    finally:
        b.running(step, False)
        b.minute(step, (time.time() - started) / 60, clock=clock)
    if reply is None:
        return set()
    lines = "\n".join(str(line) for line in reply.get("lines") or [])
    failing = set() if reply.get("passed") else {failure_key(f) for f in parse_check_failures(lines)}
    checks.keep(b, key, sha, tree, cmd, "pass" if reply.get("passed") else "fail", str(reply.get("last") or ""),
                float(reply.get("seconds") or 0) / 60, failing)
    b.state.setdefault("start_checks", {})[kept] = sorted(failing)
    b.save()
    return failing


def split_on_start(b: Batch, r: int, cmd: str, failures: list[Finding]) -> tuple[list[Finding], list[Finding], str]:
    """Split a failing round's check findings into the cards' own and the ones the start commit shows alone
    (start_failures), note the latter in checks-<r>.md, and return both with the start commit. No fixer gets one the
    start commit shows: the cards are not to blame for it."""
    sha, there = start_failures(b, r, cmd)
    on_start = [f for f in failures if failure_key(f) in there]
    if on_start:
        with (b.reports / f"checks-{r}.md").open("a") as out:
            out.write("".join(f"- fails on {b.start} alone at {sha[:9]} too, so no fixer gets it: {f.text}\n"
                              for f in on_start))
    return [f for f in failures if f not in on_start], on_start, sha


def round_cap(b: Batch) -> float:
    """The seconds a round's checks may run before they are stopped: `[checks] caps` for the kind the round runs,
    `full`, `fast` for a fast gate, or `checks` (configs.batch_kind); 0 is no cap."""
    from colony import configs

    return configs.cap(b.config, configs.batch_kind(b.config, b.full))


def checks_yardstick(b: Batch) -> float | None:
    """The minutes a round's checks take with every area: `[checks] minutes`, else this batch's own run of them,
    else None."""
    named = b.config.get("checks", {}).get("minutes")
    return float(named) if named else b.state.get("every_area_minutes")


def record_saved(b: Batch, r: int, areas: list[str] | None, check_minutes: float, walk: bool, walked: dict | None) -> None:
    """Write what round r's narrowed checks and walk saved to minutes.md, against running every check area and the
    full walk each round: skipped checks save their yardstick (checks_yardstick), checks for some areas the yardstick
    less their minutes; a skipped walk saves `[walk] minutes` and `cost`, and a narrowed walk those less its own."""
    every = list(check_areas(b.config))
    if areas is not None and set(areas) != set(every):
        yardstick = checks_yardstick(b)
        if yardstick:
            b.saved(f"checks-r{r}", yardstick - (check_minutes if areas else 0))
    settings = b.config.get("walk", {})
    if b.config["gate"].get("walk") and settings.get("minutes"):
        minutes, cost = float(settings["minutes"]), settings.get("cost")
        if not walk:
            b.saved(f"walk-r{r}", minutes, cost)
        elif walked:
            spent = walked.get("total_cost_usd")
            b.saved(f"walk-r{r}", minutes - walked["duration_ms"] / 60000,  # run_agent's total, as in minutes.md
                    None if cost is None or spent is None else float(cost) - spent)


def check_scripts(b: Batch) -> list[str]:
    """The files whose newer copy on the base means a round merges the base first (merge_newer_checks): `[checks]
    scripts`, else each file of the batch's checkout that `[project] checks` or `fast_check` names as a word, such as
    tools/check.sh in `sh tools/check.sh {areas}`."""
    named = (b.config.get("checks") or {}).get("scripts")
    if named is not None:
        return list(named)
    words = []
    for cmd in (b.project.get("checks") or "", b.project.get("fast_check") or ""):
        try:
            words += shlex.split(cmd)
        except ValueError:
            continue
    return [word for word in dict.fromkeys(words) if "{" not in word and not word.startswith("-")
            and (b.wt / word).is_file()]


def merge_newer_checks(b: Batch, r: int) -> str:
    """Merge origin/<base> into the batch before round r's checks when the base changed a check script
    (check_scripts) since the batch's merge base, so the round runs the base's checks and not a stale copy that may
    refuse to run. A batch made from another start (--from) or a merge that conflicts changes nothing. Return the
    batch's head before the merge, or "" when nothing merged."""
    base = f"origin/{b.project['base']}"
    scripts = check_scripts(b)
    if b.demo or b.dry or b.start != base or not scripts:
        return ""
    _git(b.root, "fetch", "origin", b.project["base"], check=False)
    if not b.git("diff", "--name-only", f"HEAD...{base}", "--", *scripts, check=False):
        return ""
    before = b.git("rev-parse", "HEAD")
    try:
        merge_into_batch(b, base)
    except Stop as e:
        print(f"colony batch {b.name}: round {r} runs its checks without {base}'s newer check scripts: {e}",
              flush=True)
        return ""
    after = b.git("rev-parse", "HEAD")
    b.state.setdefault("base_merges", {})[str(r)] = {"before": before, "after": after}
    b.save()
    print(f"colony batch {b.name}: round {r} merged {base} first, since it holds newer check scripts "
          f"({before[:9]}..{after[:9]})", flush=True)
    b.install(b.wt)
    return before


def gate(b: Batch, r: int, last: bool = False) -> list[Finding]:
    """Run round r's checks, review and walk in parallel, record them, and return the findings, each marked with its
    source (checks, review or walk).

    The checks are the fast check alone for a fast gate (fast_gate), else the full checks, for the round's check
    areas (round_areas); a round with no area to check skips them. In the related scope they are the tests for the
    round's change and the guards, beside the fast check, and the tests the round before failed (checks.round_plan);
    `colony batch --full` runs the full suite. A pass the ledger keeps for the same code and command is reused, and
    the first failing line is marked in state.json the moment it streams (checks.watch_log). The review runs when
    b.review is set, and the walk unless walk_skip gives a reason. The paid checks run when the checks pass and
    nothing else is open, or in the `last` round when the checks pass. Once the checks and the review are both done, in either
    order, the review report gets the checks' line (checks_line) under its own `## Checks` heading, read after the
    report's open count and findings. The round is done, and the findings empty, when the checks
    pass, the review reports `open: 0` or was skipped, and the walk passed or was skipped.
    """
    from colony import checks as scoped

    project, settings = b.project, b.config["gate"]
    upto = merge_newer_checks(b, r) or "HEAD"  # the round's own change ends before a merge of the base
    head = b.git("rev-parse", "HEAD")
    prev = b.state["rounds"][-1] if b.state["rounds"] else None
    changed = b.git("diff", "--name-only", f"{prev['head']}..{upto}" if prev else f"origin/{project['base']}...HEAD").splitlines()
    areas = round_areas(b, prev, changed)
    planned = scoped.round_plan(b, changed, areas, (prev or {}).get("failed_tests") or [])
    areas = planned.areas  # a path no area names and no test covers runs every area (checks.scoped)
    cmd = planned.cmd or ""
    from colony import profile

    b.screens, b.walks, why = screen_mode(b)
    b.state["screens"], b.state["walks"] = b.screens, b.walks
    if settings.get("walk"):
        print(f"colony batch {b.name}: round {r}'s screen checks are {profile.shown_checks(b.screens, b.walks)}: "
              f"{why}", flush=True)
    skip = walk_skip(settings, b.state["rounds"], changed, round_screens(b))
    walk = not skip
    if skip == LATER_SKIP:
        later_add(b, r, changed)
    if skip and settings.get("walk"):
        print(f"colony batch {b.name}: round {r} skips the walk: {skip}", flush=True)
    b.state["round"] = r
    log = b.reports / f"checks-{r}.log"
    started, clock = time.time(), time.strftime("%H:%M")
    proc, reused, watcher, key = None, None, None, ("", "", "")
    cap = round_cap(b)
    if planned.cmd is not None:
        key = scoped.commit_key(b, "HEAD", cmd)
        reused = scoped.reusable_pass(b.config, key[0])
    slots = contextlib.ExitStack()  # the round's checks hold their slots until run_checks returns (hold_slots)
    slot_env: dict = {}
    light = planned.cmd is not None and not reused and docs_only(b)  # docs alone: no slot, no host, no wait
    if light:
        print(f"colony batch {b.name}: round {r}'s checks take no test slot, since the batch changes only docs",
              flush=True)

    def start_here() -> tuple[subprocess.Popen, threading.Thread]:
        nonlocal started, clock, slot_env
        slot_env = {} if light else hold_slots(b, f"round {r}'s checks", slots)
        started, clock = queued(b, r, started, clock)  # the wait for a slot, or for a host, is no check time
        from colony import recover

        for line in recover.bring_back(b.config, areas):
            print(f"colony batch {b.name}: round {r}'s checks: {line}", flush=True)
        with log.open("wb") as out:
            command, shell, env = portable.shell(cmd, {**b.check_env(), **slot_env})
            started_proc = b.spawn(command, shell=shell, cwd=b.wt, env=env, stdout=out, stderr=subprocess.STDOUT)

        def first_failure(line: str) -> None:
            with b.lock:
                b.state.setdefault("first_failures", {})[str(r)] = {"line": line, "at": time.strftime("%H:%M")}
                b.save()
            print(f"colony batch {b.name}: round {r}'s checks: first failure at {time.strftime('%H:%M')}: {line}",
                  flush=True)

        return started_proc, scoped.watch_log(log, started_proc, first_failure, scoped.settings(b.config)["failure"])

    remote, remote_reply = None, None  # the live host with the most room may run them (remote_checks.place)
    if planned.cmd is not None and not reused:
        b.running(f"checks-r{r}", True)
        try:
            alive, hosts, why = ([], [], "") if b.dry or (light and not b.away) else remote_checks.placed(b, areas, r)
        except remote_checks.Nowhere as e:  # an install that can't run anywhere fails no round: the batch waits
            raise Stop(f"round {r}'s checks run nowhere: {e}; once a computer can, go on with "
                       f"`{cli.NAME} batch --resume --name {b.name}` and the same cards") from None
        if b.away and not hosts:
            raise Stop(f"round {r}'s checks run only on {b.away}, which --on names, and it can't take them: {why}")
        if hosts:
            remote = futures.ThreadPoolExecutor(max_workers=1)
            remote_reply = remote.submit(remote_checks.run_round, b, r, cmd, areas, head, alive=alive, hosts=hosts,
                                         why=why)
        else:
            proc, watcher = start_here()
    review_report, walk_report = b.reports / f"review-{r}.md", b.reports / f"walk-{r}.md"
    with slots, futures.ThreadPoolExecutor(max_workers=2) as pool:
        review = pool.submit(run_agent, b, "reviewer", reviewer_prompt(b, r, head, prev, risk_list(b, head), upto), b.wt,
                             f"review-r{r}", review_report, parse_open) if b.review else None
        walking = pool.submit(walk_round, b, r, head, changed) if walk else None
        on_start, start_sha, reply = [], "", None
        if remote is not None:
            reply = portable.waited(remote_reply)
            remote.shutdown()
            if reply is None and b.away:
                raise Stop(f"round {r}'s checks run only on {b.away}, which --on names, and it didn't take them; once "
                           f"`{cli.NAME} who` lists it live, go on with `{cli.NAME} batch --resume --name {b.name} "
                           f"--on {b.away}` and the same cards")
            if reply is None:
                proc, watcher = start_here()  # no host took them: wait for a slot here, as before
        if reply is not None:
            b.running(f"checks-r{r}", False)
            queued(b, r, started, clock, float(reply.get("queued") or 0))
            b.minute(f"checks-r{r}", float(reply.get("seconds") or 0) / 60, clock=clock)
            passed, line, check_findings, check_minutes = remote_checks.result(b, r, cmd, reply)
            if passed and not line.startswith(ONLY_NOT_RUN):
                scoped.keep(b, key[0], key[1], key[2], cmd, "pass", line, check_minutes)
            elif not passed:
                scoped.keep(b, key[0], key[1], key[2], cmd, "fail", line, check_minutes,
                            {failure_key(f) for f in check_findings})
            if b.away and not passed and check_findings and not b.checks_only and not b.demo:
                check_findings, on_start, start_sha = split_on_start(b, r, cmd, check_findings)  # on that host too
        elif reused:
            line = (f"reused: passed on this same code at {scoped.clock(reused.get('at', 0))}: "
                    f"{reused.get('line', '')}")
            passed, check_findings, check_minutes = True, [], 0.0
            (b.reports / f"checks-{r}.md").write_text("\n".join(["checks: pass", "", f"`{cmd}` {line}", "",
                                                                 *checks_facts(b)]) + "\n", newline="\n")
            b.saved(f"checks-r{r}", float(reused.get("seconds") or 0) / 60)
        elif proc is None:
            passed, line, check_findings, check_minutes = True, "skipped: the change touches no check area", [], 0.0
            (b.reports / f"checks-{r}.md").write_text("\n".join(["checks: skipped", "", line, "", *checks_facts(b)])
                                                      + "\n", newline="\n")
        else:
            passed, line, check_findings, check_minutes = run_checks(b, r, cmd, proc, log, started, clock, watcher,
                                                                     cap, slot_env)
            slots.close()  # free the slots now: the start commit's checks below take their own
            if proc.returncode == 0 and passed and not line.startswith(ONLY_NOT_RUN):
                scoped.keep(b, key[0], key[1], key[2], cmd, "pass", line, check_minutes)
            elif not passed:
                scoped.keep(b, key[0], key[1], key[2], cmd, "fail", line, check_minutes,
                            {failure_key(f) for f in check_findings})
            if not passed and check_findings and not b.checks_only and not b.demo:
                check_findings, on_start, start_sha = split_on_start(b, r, cmd, check_findings)
        if planned.untested:
            with (b.reports / f"checks-{r}.md").open("a") as out:
                out.write("".join(f"- no test names `{path}`\n" for path in planned.untested[:30]))
        if review:
            portable.waited(review)
        walked = portable.waited(walking) if walking else None
    if proc is not None and (areas is None or set(areas) == set(check_areas(b.config))):
        b.state.setdefault("every_area_minutes", check_minutes)
    record_saved(b, r, areas, check_minutes, walk, walked)
    review_text, notes = split_notes(review_report.read_text()) if b.review else ("", "")
    open_count = parse_open(review_text) if b.review else 0
    walk_text = walk_report.read_text() if walk else ""
    walk_result = parse_walk(walk_text) if walk else "skipped"
    person = parse_walk((b.reports / f"walked-{r}.md").read_text()) if (b.reports / f"walked-{r}.md").exists() else None
    rubric = taste_rubric(b) if walk and person is None else None  # a person's walk is their own
    walk_result, unscored = taste_result(walk_result, walk_text, rubric[1] if rubric else None)
    signature = sorted(DURATION.sub("", f.text) for f in check_findings)
    ran = proc is not None or reply is not None or bool(reused)
    checks = "skipped" if not ran else "fail" if not passed else "not run" if line.startswith(ONLY_NOT_RUN) \
        else "pass"
    screens = round_walk_screens(b.config, b.state["rounds"], changed)
    still = None if walk else open_walk_failure(b.state["rounds"])  # a failure no walk of this round can clear
    b.state["rounds"].append({"round": r, "head": head, "open": open_count if b.review else "skipped", "walk": walk_result,
                              "walk_skip": skip, "screens": screens, "walk_tokens": result_tokens(walked),
                              **({"walk_open": still["round"]} if still else {}),
                              "checks": checks, "checks_cmd": cmd if ran else "", "checks_line": line,
                              "checks_signature": signature, "areas": areas,
                              "failed_areas": failed_areas(b, areas, check_findings),
                              "failed_tests": [test_id(f) for f in check_findings if test_id(f)],
                              "on_start": [f.text for f in on_start],
                              "notes": [list(f._replace(source="docs")) for f in parse_findings(notes)]})
    b.save()
    if b.review:  # the reviewer ran beside the checks, so its report gets their result once both are done
        with review_report.open("a") as out:
            out.write(f"\n## Checks\n\n{checks_line(b.state['rounds'][-1])}\n")
    if not passed and on_start and not check_findings:
        names = ", ".join(test_id(f) or f.text for f in on_start[:3])
        raise Stop(f"every failing check also fails on {b.start} alone at {start_sha[:9]}, without the cards ({names}): "
                   f"the cards are not to blame, so no fixer runs. Fix {b.start}, or the checks' setup, then run the "
                   "batch again")
    if not passed and prev and prev["checks"] == "fail" and prev["checks_signature"] == signature:
        raise Stop(f"the checks failed the same way in rounds {r - 1} and {r}")
    findings = review_findings(b, r, review_text, open_count, review_report) if b.review else []
    if walk_result not in ("pass", "skipped"):
        failed = parse_walk_failures(walk_text) or unscored or [Finding("", 0, f"the walk failed; read {walk_report}")]
        findings += [f._replace(source="walk", card=card_named(f.text, b.cards) or (UNPLACED if f.card else ""))
                     for f in failed]
    elif still:
        findings += still_open(b, still, skip)
    tell_unplaced(b, r, [f for f in findings if f.card == UNPLACED])
    if passed:
        findings += [f._replace(source="checks") for f in journey_checks(b, r)]
    if passed and (not findings or last):
        findings += [f._replace(source="checks") for f in paid_checks(b, r)]
    return findings + [f._replace(source="checks") for f in check_findings]


def review_findings(b: Batch, r: int, text: str, open_count: int, report: Path) -> list[Finding]:
    """The review's open findings for round r (read_review), never fewer than the reviewer counts. A finding marked
    fixed is left out; one with no state is open. When the reviewer counts none, only a line marked open counts, so
    a note under `open: 0` drives no round. When the findings the batch read fall short of the reviewer's `open: N`,
    every line it could not read as a finding is kept, by the card it names or for the lead (UNPLACED), and one more
    names the gap when none is left; the mismatch is printed and kept in the round's record as `review_count`."""
    read = read_review(text, b.cards)
    counted = [f for f, state in read if state == "open" or (state is None and open_count)]
    if len(counted) != open_count:
        print(f"colony batch {b.name}: round {r}'s review counts {open_count} open, and the batch read {len(counted)} "
              f"findings in it; it acts on {max(len(counted), open_count)}", flush=True)
        with b.lock:
            b.state["rounds"][-1]["review_count"] = {"reviewer": open_count, "read": len(counted)}
            b.save()
    if len(counted) < open_count:
        counted += [f for f, state in read if state == PROSE]
    if len(counted) < open_count:
        counted.append(Finding("", 0, f"the review counts {open_count} open problems and the batch read "
                                      f"{len(counted)}; read {report}", card=UNPLACED))
    return [f._replace(source="review") for f in counted]


def tell_unplaced(b: Batch, r: int, items: list[Finding]) -> None:
    """Send the lead the round's findings the batch could not place on any card, each in full, in one line with them
    attached, and keep them in the round's record as `unplaced`: no fixer gets them, and they stay open."""
    if not items:
        return
    from colony import transport, wait

    with b.lock:
        b.state["rounds"][-1]["unplaced"] = [f.text for f in items]
        b.save()
    print(f"colony batch {b.name}: round {r} could not place {len(items)} findings on a card; they go to the lead",
          flush=True)
    if not b.lead or b.dry:
        return
    sentence = (f"batch {b.name} round {r}: the batch could not place {len(items)} findings on a card, so no builder or "
                "fixer has them: they are attached")
    try:
        transport.send(b.config, b.lead, wait.checked(wait.compose(b.lead, sentence, f"batch-{b.name}"), sentence)
                       + "\n\n" + transport.attachment(f"unplaced-r{r}.md", "".join(f"- {f.text}\n" for f in items)))
    except (cli.ColonyError, OSError) as e:
        print(f"colony batch {b.name}: the unplaced findings did not reach the lead: {e}", flush=True)


def still_open(b: Batch, x: dict, skip: str) -> list[Finding]:
    """The findings of round x's failed walk, still open in a round that skipped the walk (open_walk_failure): each
    names the round that failed and why no walk ran since, so the round cannot pass on a walk it never made."""
    report = b.reports / f"walk-{x['round']}.md"
    failed = parse_walk_failures(report.read_text(errors="replace")) if report.exists() else []
    why = f"round {x['round']}'s walk failed and no walk has passed since ({skip})"
    return [f._replace(text=f"{why}: {f.text}", source="walk")
            for f in failed or [Finding("", 0, f"read {report.name}")]]


def card_steps(b: Batch) -> list[str]:
    """The step ids the batch's cards name on their `Steps:` lines, read once and kept in state.json as `steps`, where
    `colony walked` finds them. A card that does not read, a cardless branch and a card for another repo name none."""
    from colony import cards, journeys, wait

    if isinstance(b.state.get("steps"), list):
        return b.state["steps"]

    def read(card: str) -> str | Exception:
        try:
            return wait.gh_json("issue", "view", card, "--repo", b.project["repo"], "--json", "body").get("body") or ""
        except (cli.ColonyError, ValueError, OSError) as e:
            return e

    ids, numbered = [], [card for card in b.cards if not card_lines.is_cardless(card)]
    for card, body in zip(numbered, wait.side_by_side(read, numbered)):  # the cards' reads at once
        if isinstance(body, Exception):
            print(f"colony batch {b.name}: card {card_lines.label(card)} could not be read, so its steps are neither "
                  f"checked nor walked: {body}", flush=True)
            continue
        if not cards.elsewhere(b.config, body):
            ids += [i for i in journeys.steps_named(body) or [] if i not in ids]
    b.state["steps"] = ids
    b.save()
    return ids


def journey_checks(b: Batch, r: int) -> list[Finding]:
    """Run the checks of every step the batch's cards name on their `Steps:` lines in round r, in the batch's
    worktree, recording each (journeys.run_checks), and return the failed ones as findings. First it names the changed
    product source no step covers (journeys.uncovered_line), a note that never fails the round. Nothing runs without a
    map; a card that does not read, a cardless branch and a card for another repo name no step here."""
    from colony import journeys

    if (mapped := journeys.load(b.config, b.wt)) is None:
        return []
    try:
        line = journeys.uncovered_line(b.config, mapped, branch_changes(b.wt, b.config["project"]["base"]))
    except (cli.ColonyError, KeyError):  # origin has no base to compare with
        line = ""
    if line:
        print(f"colony batch {b.name}: {line}", flush=True)
    if not (steps := journeys.steps_by_id(mapped, card_steps(b))):
        return []
    print(f"colony batch {b.name}: round {r} runs the checks of steps {', '.join(s.id for s in steps)}", flush=True)
    results = journeys.run_checks(b.config, b.wt, steps)
    return [Finding(by.split("::", 1)[0], 0, f"{'blocked' if entry['result'] == 'blocked' else 'failing'} journey "
                    f"check {by}; " + "; ".join(part for part in (entry.get("why", ""),
                                                               f"its output: {entry['log']}" if entry["log"] else "")
                                                 if part))
            for by, entry in results.items() if entry["result"] != "pass"]


def paid_checks(b: Batch, r: int) -> list[Finding]:
    """Run `[gate] paid_checks` in round r, the round that otherwise passes, and return its failures as findings.

    It runs only when the command is set and `[budget] provider_dollars` is above 0. It gets the dollars the batch has
    left as COLONY_SPEND_CEILING, must stop at that ceiling, and must print `spent: $<dollars>` as its own total. The
    batch stops when it prints none, or when the batch's spend passes the budget.
    """
    cmd, budget = b.config["gate"].get("paid_checks"), provider_dollars(b.config)
    if not cmd or budget <= 0:
        return []
    left = budget - b.state["paid_spent"]
    if left <= 0:
        raise Stop(f"the paid checks have spent the whole ${budget:.2f} budget")
    command, shell, env = portable.shell(cmd, {**b.check_env(), "COLONY_SPEND_CEILING": f"{left:.2f}"})
    log, step = b.reports / f"paid-checks-{r}.log", f"paid-checks-r{r}"
    started, clock = time.time(), time.strftime("%H:%M")
    b.running(step, True)
    with log.open("wb") as out:
        code = subprocess.run(command, shell=shell, cwd=b.wt, env=env, stdout=out, stderr=subprocess.STDOUT).returncode
    b.running(step, False)
    b.minute(step, (time.time() - started) / 60, clock=clock)
    output = log.read_text(errors="replace")
    reported = SPENT.findall(output)
    if not reported:
        raise Stop(f"the paid checks printed no `spent: $<dollars>` line; their log is {log}")
    spent = float(reported[-1])
    b.state["paid_spent"] += spent
    b.state["rounds"][-1]["paid"] = {"cmd": cmd, "result": "pass" if code == 0 else "fail", "spent": spent,
                                     "ceiling": left}
    b.save()
    if b.state["paid_spent"] > budget:
        raise Stop(f"the paid checks spent ${b.state['paid_spent']:.2f}, past the ${budget:.2f} budget")
    return [] if code == 0 else parse_check_failures(output)


def paid_lines(b: Batch) -> list[str]:
    """The PR body's paid checks section: each round's run of the checks that cost money, with the dollars spent
    against its ceiling. The agents' priced use is not in it: the minutes table shows that (priced_use_line)."""
    runs = [x for x in b.state["rounds"] if x.get("paid")]
    if not runs:
        return ["None: [gate] paid_checks is unset or [budget] provider_dollars is 0, so no check that costs money ran."]
    lines = [f"- Round {x['round']}: `{x['paid']['cmd']}` {x['paid']['result']}, ${x['paid']['spent']:.2f} spent "
             f"of a ${x['paid']['ceiling']:.2f} ceiling" for x in runs]
    return lines + [f"- Total: ${b.state['paid_spent']:.2f} spent by the paid checks, of the "
                    f"${provider_dollars(b.config):.2f} budget"]


def priced_use_line(b: Batch) -> str:
    """The line under the PR body's minutes table that says what its Priced use column is: each agent's model use at
    API prices, as Claude Code reports it, which is money spent only on an account billed at API prices
    (capacity.billing). It names the accounts the batch ran on, its first and each one a switch moved it to."""
    from colony import capacity

    names = list(dict.fromkeys([b.account[0], *(s["to"] for s in b.state.get("switches", []))]))
    kinds = {capacity.billing(b.config, name) if name in b.config.get("accounts", {}) else capacity.UNKNOWN
             for name in names}
    said = f"Priced use is each agent's model use at API prices, as Claude Code reports it. The batch ran on {', '.join(names)}"
    if kinds == {capacity.SUBSCRIPTION}:
        return f"{said}, a subscription seat, so its priced use is not money spent."
    if kinds == {capacity.API}:
        return f"{said}, billed at API prices, so its priced use is money spent."
    return f"{said}. Priced use is money spent only on an account billed at API prices, not on a subscription seat."


def _resolve(b: Batch, path: str) -> str:
    """Turn a finding's path into a repository path: drop the checkout prefix, and find a test path given from a subfolder."""
    path = path.removeprefix(str(b.wt) + "/")
    if not path or (b.wt / path).exists():
        return path
    hits = b.git("ls-files", "--", f":(glob)**/{path}", check=False).splitlines()
    return hits[0] if hits else path


def stop_cases(config: dict, changed) -> dict[str, list[str]]:
    """The checks `[gate] stop_cases` names that the changed paths touch, each with its stop cases: the tests, or
    test ids, holding the cases the check exists to stop. A key is a check's path, a prefix or a glob (matches)."""
    table = (config.get("gate") or {}).get("stop_cases") or {}
    return {check: list(cases) for check, cases in table.items() if _touches(list(changed), [check])}


def stop_cases_text(named: dict[str, list[str]]) -> str:
    """The checks and their stop cases as one line for a prompt or a report."""
    return "; ".join(f"`{check}`: " + ", ".join(f"`{case}`" for case in cases) for check, cases in named.items())


def hold_to_stop_cases(b: Batch, r: int, card: str, head: str, path: Path) -> dict | None:
    """Hold a fix that changes a check `[gate] stop_cases` names to that check's stop cases, not only to its findings:
    run the cases as they stood at the round's `head`, before the fixer could loosen or drop one, against the fixed
    check, with `[checks] related` and no guards. Returns None when the fix touches no such check or every case still
    holds; otherwise the hold, with the checks, the cases and the log, and the fix must not merge. A run past the
    round's cap tells nothing, so it holds too."""
    from colony import checks

    changed = _git(path, "diff", "--name-only", f"{head}..HEAD", check=False).splitlines()
    named = stop_cases(b.config, changed)
    if not named:
        return None
    cases = list(dict.fromkeys(case for group in named.values() for case in group))
    files = list(dict.fromkeys(case.split("::")[0] for case in cases))
    at_head = [f for f in files if not _run(["git", "cat-file", "-e", f"{head}:{f}"], path, check=False).returncode]
    at_fix = [f for f in files if not _run(["git", "cat-file", "-e", f"HEAD:{f}"], path, check=False).returncode]
    log = b.reports / f"stop-cases-r{r}-{card}.log"
    step, started, clock = f"stop-cases-r{r}-{card}", time.time(), time.strftime("%H:%M")
    b.running(step, True)
    try:
        if at_head:
            _git(path, "checkout", head, "--", *at_head)
        no_guards = {**b.config, "checks": {**(b.config.get("checks") or {}), "guards": []}}
        steps = checks.related_steps(no_guards, path, [], extra=cases)[0]
        if not steps:
            code = 1
            log.write_text(f"none of the stop cases {', '.join(cases)} is at {head[:9]}, so none could run\n",
                           newline="\n")
        else:
            with log.open("wb") as out:
                command, shell, env = portable.shell(checks.compose(steps), b.check_env())
                proc = b.spawn(command, shell=shell, cwd=path, env=env, stdin=subprocess.DEVNULL, stdout=out,
                               stderr=subprocess.STDOUT)
                try:
                    code = checks.wait_capped(proc, round_cap(b))
                finally:
                    b.ended(proc)
    finally:
        # Put the fix's own case files back, so its branch merges as the fixer committed it.
        if at_fix:
            _git(path, "checkout", "HEAD", "--", *at_fix, check=False)
        for f in set(at_head) - set(at_fix):
            _git(path, "rm", "-q", "--cached", "--", f, check=False)
            (path / f).unlink(missing_ok=True)
        b.running(step, False)
        b.minute(step, (time.time() - started) / 60, clock=clock)
    if code == 0:
        return None
    return {"card": card, "checks": named, "log": str(log.relative_to(b.wt)),
            "why": "its stop cases ran past the round's cap" if code is None else "a stop case slips through now"}


def check_fix(b: Batch, r: int, card: str, cmd: str, path: Path) -> str:
    """Run a fixer's check, `cmd` (fixer_check), in its worktree on the slots a round's checks take (hold_slots),
    appending to `fix-check-r<r>-<card>.log` in the reports; return "" when it passes, else its failing lines
    (parse_check_failures). A run past the round's cap fails. A batch that runs away (Batch.away) runs it on that host,
    on the fix's commit, and a host that doesn't take it leaves the fix to the next round's checks there."""
    from colony import checks

    if b.away:
        sha = _git(path, "rev-parse", "HEAD")
        _, hosts, why = remote_checks.placed(b)
        reply = remote_checks.run_round(b, r, cmd, [], sha, hosts=hosts, why=why, ref=sha) if hosts else None
        if reply is None:
            print(f"colony batch {b.name}: {b.away} didn't run the check of round {r}'s fix for "
                  f"{card_lines.label(card)}, so the next round's checks there test it", flush=True)
            return ""
        lines = [str(line) for line in reply.get("lines") or []]
        found = parse_check_failures("\n".join(lines))
        return "" if reply.get("passed") else "; ".join(
            [f.text for f in found[:FIX_LINES]] or lines[:FIX_LINES] or [str(reply.get("last") or "it failed")])
    log = b.reports / f"fix-check-r{r}-{card}.log"
    step, started, clock = f"fix-check-r{r}-{card}", time.time(), time.strftime("%H:%M")
    with contextlib.ExitStack() as slots:
        slot_env = hold_slots(b, f"the check of round {r}'s fix for {card_lines.label(card)}", slots)
        b.running(step, True)
        with log.open("ab") as out:
            start = out.tell()
            out.write(f"=== colony: {cmd} ===\n".encode())
            out.flush()
            command, shell, env = portable.shell(cmd, {**b.check_env(), **slot_env})
            proc = b.spawn(command, shell=shell, cwd=path, env=env, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT)
            try:
                code = checks.wait_capped(proc, round_cap(b))
            finally:
                b.ended(proc)
        b.running(step, False)
        b.minute(step, (time.time() - started) / 60, clock=clock)
    if code == 0:
        return ""
    if code is None:
        return f"it ran past the round's cap of {checks.span(round_cap(b))}"
    output = log.read_bytes()[start:].decode(errors="replace")
    return "; ".join(f.text for f in parse_check_failures(output)[:FIX_LINES])


def fix_card(b: Batch, r: int, card: str, items: list[Finding], head: str) -> tuple[str, Path, str]:
    """Cut one card's fix branch from the batch head, run its fixer there, with what the batch's earlier fixes of the
    same findings tried (earlier_text), and return the branch once it holds a commit,
    with its worktree and what still fails its check. A fixer with no output and no new commit for
    FIXER_SILENT_SECONDS is stopped. One stopped so before its first commit starts again at once in the same worktree,
    with its edits, once; stopped so again, or after a commit, it raises Silent. Colony then runs the fixer's own check
    (check_fix), unless the fix touches no check area, and a fix that fails it goes straight back to its fixer with the
    failing lines, once; the third value is what fails the check after that, or "" once it passes. A fixer that
    commits nothing stops the batch, unless every finding asked for evidence the records now show
    (settled_by_evidence): then its empty branch merges as nothing, and the next round reads the verdict again."""
    from colony import checks

    branch, path = b.fix_names(card, r)
    add_worktree(b.root, path, "-b", branch, start=head)
    b.install(path)
    seen = [head]

    def moved() -> bool:
        now = _git(path, "rev-parse", "HEAD", check=False)
        changed, seen[0] = now != seen[0], now
        return changed

    step, prompt = f"fix-r{r}-{card}", fixer_prompt(b, r, items, path, branch, earlier_text(b, card, items))
    try:
        run_agent(b, "fixer", prompt, path, step, add_dirs=[b.reports], silent=FIXER_SILENT_SECONDS, moved=moved)
    except Silent as e:
        if _git(path, "rev-list", "--count", f"{head}..HEAD") != "0":
            raise
        print(f"colony batch {b.name}: the fixer for {card_lines.label(card)} in round {r} was stopped: {e}. It starts again now.",
              flush=True)
        with b.lock:
            b.state["rounds"][-1].setdefault("restarted_fixers", []).append(card)
            b.save()
        run_agent(b, "fixer", prompt, path, step, add_dirs=[b.reports], silent=FIXER_SILENT_SECONDS, moved=moved,
                  label=f"{step}-restart")
    if _git(path, "rev-list", "--count", f"{head}..HEAD") == "0":
        if settled_by_evidence(b, card, items):  # it recorded what was asked, which needs no commit
            print(f"colony batch {b.name}: the fixer for {card_lines.label(card)} in round {r} committed nothing, and "
                  "needed no commit: the reproduction its findings asked for is recorded now, reproduced and fixed", flush=True)
            return branch, path, ""
        raise Stop(f"the fixer for {card_lines.label(card)} in round {r} committed nothing")
    touched = _git(path, "diff", "--name-only", f"{head}..HEAD").splitlines()
    if checks.round_plan(b, touched, round_areas(b, None, touched)).cmd is None:
        return branch, path, ""  # the fix touches no check area, so a round would run no check on it either
    cmd = fixer_check(b, items, path)
    failing = check_fix(b, r, card, cmd, path)
    if failing:
        print(f"colony batch {b.name}: the fix for {card_lines.label(card)} in round {r} fails its check, so it goes back to its fixer: "
              f"{failing}", flush=True)
        run_agent(b, "fixer", f"{prompt}\n\nColony ran `{cmd}` on your commits, and it failed: {failing}. Fix that, "
                              "commit, and run the check again until it passes.", path, step, add_dirs=[b.reports],
                  silent=FIXER_SILENT_SECONDS, moved=moved, label=f"{step}-back")
        keep_edits(b, path, card, r)
        failing = check_fix(b, r, card, cmd, path)
    return branch, path, failing


OWNER_FIX_MINUTES = 45  # [gate] owner_fix_minutes: how long a round waits for a card's builder to fix its findings
# Seconds between looks for the builder's new done line (owner_fix): a builder's wait reads its lines every
# wait.INTERVAL (15 s), and a look every 60 s left a done line unseen for up to a minute, 18 s on average in a trial.
OWNER_POLL = 15
OWNER_LOOK = 60  # seconds between looks at whether the builder still runs, which reads every session's status
OWNER_TICK = 1  # seconds between looks at this computer's last GitHub write while a round waits (owner_pause)
# A builder's done line for a request whose findings it finds already fixed, or not its card's: `done <id>, nothing to
# fix: already fixed at <commit>` or `done <id>, nothing to fix: not this card's` (ask_owner, the builder's playbook).
NOTHING_TO_FIX = re.compile(r"\bnothing to fix\b", re.I)


def fixes_by_owner(config: dict) -> bool:
    """`[gate] fixes`: "owner", the default, sends a round's findings back to the builder that owns the card, which
    fixes them with its whole context; "fixers" opens a fresh fixer session per card, as Colony did before."""
    return str(config["gate"].get("fixes", "owner")) == "owner"


def claimed_branch(config: dict, args, number: str, branches: list[str]) -> str:
    """The one branch a batch counts for card `number` when it was given two builders' branches for it: the one of
    the builder that holds the card by its claims (cards.claimants), the earliest one with a branch here, with a line
    that names the branch left out. With no claim to choose by, the batch refuses, naming both."""
    from colony import wait

    lead = ""
    with contextlib.suppress(cli.ColonyError):
        lead = wait.lead_name(config, args).lower()
    claims = card_lines.claimants(config, int(number), lead) if number.isdigit() else []
    owners = {owner_name(branch).lower(): branch for branch in branches}
    holder = next((name for name in claims if name in owners), "")
    if not holder:
        raise SystemExit(f"colony batch: #{number} was given {len(branches)} builders' branches, "
                         f"{', '.join(branches)}, and no claim on the card says whose it is: give it one --card")
    others = [branch for branch in branches if branch != owners[holder]]
    print(f"colony batch: #{number} counts {owners[holder]}, the branch of {holder}, which holds the card; it leaves "
          f"out {', '.join(others)}", file=sys.stderr)
    return owners[holder]


def owner_name(branch: str) -> str:
    """The session a card's branch belongs to, the `<builder>` of `<builder>/<n>` or `<builder>/<slug>`; "" for a
    branch with no such prefix."""
    name, sep, rest = branch.removeprefix("origin/").partition("/")
    return name if sep and rest else ""


def owner_alive(b: Batch, name: str) -> bool:
    """Whether a builder is live on any computer, by the team's status comments (presence.everyone), or on this
    computer by its wait's last poll when GitHub can't be read."""
    from colony import capacity, presence

    try:
        alive, _, note = presence.everyone(b.config)
    except (cli.ColonyError, OSError, ValueError, KeyError):
        alive, note = [], "unread"
    return any(s.name == name for s in alive) or (bool(note) and capacity.wait_running(b.tag, name))


def owners(b: Batch, groups: dict[str, list[Finding]]) -> dict[str, str]:
    """The cards of a round whose findings go back to their own builder (owner_fix), each with that builder: every
    card whose branch names a live builder, under `[gate] fixes = "owner"`, while the batch knows its lead, who signs
    the line. On a public repo the findings would be public on the card, so the fixers take them there."""
    from colony import private

    if not fixes_by_owner(b.config) or not b.lead:
        return {}
    found = {card: name for card in groups if (name := owner_name(b.cards[card])) and owner_alive(b, name)}
    if found and private.is_public(b.config):
        print(f"colony batch {b.name}: the repo is public, so the findings go to fixers, never onto the cards",
              flush=True)
        return {}
    return found


def request_id(b: Batch, r: int, card: str, owner: str, tip: str) -> str:
    """The id of one request for rework, `fix-<batch>-r<round>-<card>-<builder>-<commit>`, the commit being the tip of
    the card's branch the findings were raised on, its first 7 characters. The builder's done line names it, so a
    reply ties to this batch, round, card, builder and commit, and no other (owner_done)."""
    key = re.sub(r"[^\w.-]", "-", str(card))
    return f"fix-{b.name}-r{r}-{key}-{owner}-{tip[:7]}"


def ask_owner(b: Batch, r: int, card: str, items: list[Finding], owner: str, rid: str) -> str:
    """Post round r's findings for a card to the builder that owns it, as a `start:` line from the batch's lead with
    the findings attached and the request's id, which its done line must name, and return when it went out, as
    GitHub stamps comments; "" when it could not be posted. A builder whose wait isn't running on this computer reads
    no line until something wakes it, so the batch nudges it (nudge.nudge), as a post's nudge does."""
    from colony import nudge, transport, wait

    sentence = (f"start: batch {b.name} round {r} left {len(items)} findings on your branch: fix them with your whole "
                f"context, run {cli.NAME} fast-check, push, and post done again naming {rid}; they are attached")
    notes = "\n".join(f"- {f.source or 'review'}: " + (f"`{f.path}:{f.line}` " if f.path else "") + f.text
                      for f in items)
    where = "" if card_lines.is_cardless(card) else f"{card} "
    notes += (f"\n\nWhen they are fixed and pushed, post `{cli.NAME} post {where}{b.lead} \"done {rid}, <your branch> "
              "pushed, <the fast check's last line>\"`. A done line without this id, or with no new commit on your "
              f"branch, does not end the round's wait. When nothing is left to fix, post `{cli.NAME} post {where}"
              f"{b.lead} \"done {rid}, nothing to fix: already fixed at <commit>\"`, or `nothing to fix: not this "
              "card's`, and the round judges them again at once.")
    try:
        body = (wait.checked(wait.compose(owner, sentence, b.lead), sentence) + "\n\n"
                + transport.attachment(f"findings-r{r}-{card}.md", notes + "\n"))
        asked = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        transport.send(b.config, owner, body, None if card_lines.is_cardless(card) else int(card))
    except (cli.ColonyError, OSError, ValueError) as e:
        print(f"colony batch {b.name}: the findings for {card_lines.label(card)} could not reach {owner}, so a fixer "
              f"takes them: {e}", flush=True)
        return ""
    if nudge.idle(b.config, owner) and nudge.here(b.config, owner):
        done, what = nudge.nudge(b.config, owner, None if card_lines.is_cardless(card) else int(card))
        print(f"colony batch {b.name}: {owner}'s wait isn't running, so it was nudged: {what}" if done else
              f"colony batch {b.name}: {owner}'s wait isn't running, and no nudge reached it: {what}", flush=True)
    return asked


def owner_pause(b: Batch) -> None:
    """Wait for the next look at a builder's done line: OWNER_POLL seconds, or less once this computer wrote to
    GitHub since the pause began (wait.last_write), as the builder's own done line does, so the look reads it at once
    instead of up to OWNER_POLL later. Without a write a look reads the computer's copy (wait.cached_read), so the
    early looks cost GitHub no more than the 15-second ones did; a builder on another computer is still looked for
    every OWNER_POLL. In trial c-bunchb-1 the batch saw a done line 13 s after it was posted."""
    from colony import wait

    seen = wait.last_write() if wait.GH_SHARED else None
    end = time.time() + OWNER_POLL
    while (left := end - time.time()) > 0 and not b.stopping:
        time.sleep(min(OWNER_TICK, left))
        if seen is not None and wait.last_write() != seen:
            return


def owner_request(b, card: str) -> dict | None:
    """The request for rework a card's round waits on now (owner_fix), or None: `state["owners"]` names its id and
    `state["owner_requests"]` holds it."""
    state = getattr(b, "state", None) or {}
    rid = (state.get("owners") or {}).get(card)
    request = (state.get("owner_requests") or {}).get(rid) if rid else None
    return request if request and request.get("status") == "waiting" else None


def owner_done(b: Batch, card: str, since: str) -> str:
    """The done line that answers the request the card's round waits on (owner_request), posted after `since` on the
    card, or on the coordination issue for cardless work, or "". It counts only when it names that request's id and
    is signed by the builder it went to; a done line for another card, branch, lead or builder, one naming an older
    request, and one with no id are passed by, and a passed-by line from the builder itself is noted on the request as
    stale. The accepted line's time is kept on the request as `replied`, so a later look starts after it."""
    from colony import wait

    request = owner_request(b, card)
    if request is None:
        return ""
    try:
        found = card_lines.cardless_card(b.config, card) if card_lines.is_cardless(card) else json.loads(
            wait.gh("issue", "view", card, "--repo", b.project["repo"], "--json", "comments") or "{}")
    except (cli.ColonyError, ValueError, OSError):
        return ""
    lock = getattr(b, "lock", None) or contextlib.nullcontext()
    for comment in sorted(found.get("comments") or [], key=lambda c: c.get("createdAt") or ""):
        at = comment.get("createdAt") or ""
        if at <= since:
            continue
        for raw in (comment.get("body") or "").splitlines():
            said = wait.LINE.match(wait.MARKUP.sub("", raw))
            if not said or not wait.DONE.match(said[2]):
                continue
            signed = wait.SIGNED.search(said[2])
            sender = signed[1].lower() if signed else ""
            named = re.search(rf"(?<![\w.-]){re.escape(request['id'])}(?![\w.-])", said[2])
            if named and sender == request["builder"].lower():
                with lock:
                    request["replied"] = at
                return said[2].strip()
            seen = {"at": at, "line": said[2].strip()[:200]}
            if sender == request["builder"].lower():  # its own line, about something else or an older request
                with lock:
                    if seen not in request.setdefault("stale", []):  # each look reads the same comments again
                        request["stale"].append(seen)
    return ""


def new_commits(b: Batch, card: str, tip: str) -> tuple[str, list[float]]:
    """The ref of a card's branch after a fetch, and the commit times of the commits it gained since `tip`, oldest
    first; no times when it gained none."""
    _git(b.root, "fetch", "origin", check=False)
    ref = card_ref(b, card, b.cards[card])
    times = _git(b.root, "log", "--format=%ct", "--reverse", f"{tip}..{ref}", check=False).split()
    return ref, [float(t) for t in times if t.isdigit()]


def owner_minutes(b: Batch, r: int, card: str, started: float, ended: float, first: float | None) -> None:
    """Write the owner path's minutes lines for one request: `owner-r<r>-<card>`, the whole interval from the request
    to its end, which measure counts as the card's rework exactly as a fixer's `fix-r<r>-<card>`; then, inside it and
    never added to it, `owner-wait-r<r>-<card>`, the request to the builder's first new commit, and
    `owner-work-r<r>-<card>`, that commit to the end, from the commit's own time. With no new commit the whole
    interval is waiting."""
    clock = time.strftime("%H:%M", time.localtime(started))
    b.minute(f"owner-r{r}-{card}", (ended - started) / 60, clock=clock)
    first = min(max(first, started), ended) if first is not None else ended
    b.minute(f"owner-wait-r{r}-{card}", (first - started) / 60, clock=clock)
    if first < ended:
        b.minute(f"owner-work-r{r}-{card}", (ended - first) / 60, clock=time.strftime("%H:%M", time.localtime(first)))


def hand_to_fixer(b: Batch, r: int, card: str, owner: str, request: dict | None, why: str) -> None:
    """Record that a card's findings move from its builder to a fixer: the request's status, an `owner-fallback`
    minutes line, the round's `owner_changes`, which result.md and the PR body list, and a line to the builder on
    the card saying so, so a builder that comes back knows the findings are no longer its own and pushes nothing more
    for them. The fixer works on a fix branch of its own cut from the batch, never on the builder's branch."""
    from colony import transport, wait

    change = {"card": card, "from": owner, "to": "a fixer", "why": why, "request": (request or {}).get("id", ""),
              "at": time.strftime("%H:%M")}
    with b.lock:
        if request is not None:
            request["status"] = "fixer"
        b.state["rounds"][-1].setdefault("owner_changes", []).append(change)
        b.save()
    b.minute(f"owner-fallback-r{r}-{card}", 0.0)
    if request is None:
        return
    sentence = (f"batch {b.name} round {r}'s findings on this card moved to a fixer ({why}): push nothing more for "
                f"{request['id']}, whose done line no longer counts; the batch merges the fixer's own branch")
    try:
        transport.send(b.config, owner, wait.checked(wait.compose(owner, sentence, b.lead), sentence),
                       None if card_lines.is_cardless(card) else int(card))
    except (cli.ColonyError, OSError, ValueError) as e:
        print(f"colony batch {b.name}: {owner} could not be told that {card_lines.label(card)} moved to a fixer: {e}",
              flush=True)


def owner_fix(b: Batch, r: int, card: str, items: list[Finding], head: str, owner: str) -> tuple[str, Path, str]:
    """Send a card's findings back to the builder that owns it (ask_owner), which fixes them with its whole context
    instead of a cold fixer session, and wait for the done line that answers this request (owner_done), up to
    `[gate] owner_fix_minutes`. The request has an id (request_id) kept in state.json with its batch, round, card,
    builder and the commit of the card's branch it was raised on; the wait ends only on a done line from that builder
    naming that id, followed by a new commit on that card's branch. A matching done line with no new commit is
    counted as a retry (an `owner-retry` minutes line) and the wait goes on, unless it says `nothing to fix`
    (NOTHING_TO_FIX), or every finding asked for evidence the records now show (settled_by_evidence): either ends the
    wait with nothing new to merge, and the next round judges the findings again. Returns what fix_card returns: the
    builder's pushed branch to merge, a detached worktree of it, which hold_to_stop_cases reads, and "" for its check,
    which the builder ran and the next round runs again. A builder that is gone, a line that can't be posted, or no
    answer in time leaves the card to a fixer (hand_to_fixer, then fix_card), and says why."""
    minutes = float(b.config["gate"].get("owner_fix_minutes", OWNER_FIX_MINUTES))
    try:
        tip = _git(b.root, "rev-parse", card_ref(b, card, b.cards[card]))
    except Stop as e:
        hand_to_fixer(b, r, card, owner, None, f"its branch could not be read: {e}")
        return fix_card(b, r, card, items, head)
    rid = request_id(b, r, card, owner, tip)
    request = {"id": rid, "batch": b.name, "round": r, "card": card, "builder": owner, "branch": b.cards[card],
               "commit": tip, "status": "waiting", "asked": ""}
    with b.lock:
        b.state.setdefault("owner_requests", {})[rid] = request
        b.state.setdefault("owners", {})[card] = rid
        b.save()
    asked = ask_owner(b, r, card, items, owner, rid)
    why = "" if asked else "the line could not be posted"
    if asked:
        request["asked"] = asked
        print(f"colony batch {b.name}: round {r}'s {len(items)} findings for {card_lines.label(card)} went back to "
              f"{owner}, its builder, as {rid}; the round waits up to {minutes:g} min for its done line", flush=True)
        step, started, since, first, looked = f"owner-r{r}-{card}", time.time(), asked, None, 0.0
        b.running(step, True)
        try:
            while not why:
                if b.stopping:
                    raise Stop("the batch was stopped")
                owner_pause(b)
                if said := owner_done(b, card, since):
                    ref, times = new_commits(b, card, tip)
                    if times:
                        first = times[0]
                        break
                    if NOTHING_TO_FIX.search(said):  # the builder found nothing open: the round judges it again now
                        settled = settled_by_evidence(b, card, items)
                        request["said"] = "nothing to fix"
                        print(f"colony batch {b.name}: {owner} answered {rid} with nothing to fix and no new commit, so "
                              "the round ends its wait: " + ("the records show the reproduction asked for" if settled
                                                             else "the next round's review judges its findings again"),
                              flush=True)
                        break
                    if settled_by_evidence(b, card, items):  # it recorded the reproduction asked for: no commit due
                        print(f"colony batch {b.name}: {owner} answered {rid} with the reproduction its findings asked "
                              "for, reproduced and fixed, so the round ends its wait with no new commit", flush=True)
                        break
                    since = request.get("replied") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    b.minute(f"owner-retry-r{r}-{card}", 0.0)
                    print(f"colony batch {b.name}: {owner} posted done for {rid} with no new commit on {ref}, so the "
                          "round goes on waiting", flush=True)
                look = time.time() - looked >= OWNER_LOOK
                looked = time.time() if look else looked
                if look and not owner_alive(b, owner):
                    why = f"{owner} is gone"
                elif time.time() - started > minutes * 60:
                    why = f"{owner} posted no done line for {rid} in {minutes:g} min"
        finally:
            b.running(step, False)
            owner_minutes(b, r, card, started, time.time(), first)
    if why:
        print(f"colony batch {b.name}: {why}, so a fixer takes {card_lines.label(card)}'s findings", flush=True)
        hand_to_fixer(b, r, card, owner, request, why)
        return fix_card(b, r, card, items, head)
    with b.lock:
        request["status"] = "answered"
        b.save()
    _, path = b.fix_names(card, r)
    add_worktree(b.root, path, "--detach", start=ref)
    return ref, path, ""


def keep_edits(b: Batch, path: Path, card: str, r: int) -> bool:
    """Commit the edits a stopped fixer left uncommitted in its worktree, on its fix branch, so they merge with its
    commits and the next round reviews them, never dropped with the worktree. Says whether there were any."""
    if not _git(path, "status", "--porcelain", check=False):
        return False
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", f"fix: the stopped fixer's uncommitted edits for {card_lines.label(card)}, round {r}\n\n"
                                     f"Colony committed them when it stopped the fixer as silent.\n\n{b.trailer}")
    return True


def earlier_card(b: Batch, f: Finding) -> str:
    """The card an earlier round of this batch sent the same finding to (finding_key, the rounds' `tries`), the
    latest first, so a finding carried open goes back to the builder or fixer asked about it, never to another
    card's; "" when no earlier round had it."""
    key = finding_key(f)
    for x in reversed(b.state.get("rounds", [])[:-1]):
        for card, tried in (x.get("tries") or {}).items():
            if key in (tried.get("keys") or []) and card in b.cards:
                return card
    return ""


def route(b: Batch, findings: list[Finding]) -> dict[str, list[Finding]]:
    """Each finding by the card it names, else the card an earlier round sent it to (earlier_card), else the card
    whose branch last changed its file (owner_of), its path resolved; one the batch could not place (UNPLACED) went
    to the lead and goes to no card. The round's record
    keeps how many each card got from each source, review, walk or checks, for its quality (card_quality)."""
    groups: dict[str, list[Finding]] = {}
    for f in findings:
        if f.card == UNPLACED:  # the lead has it (tell_unplaced)
            continue
        f = f._replace(path=_resolve(b, f.path))
        card = f.card if f.card in b.cards else earlier_card(b, f) or owner_of(f.path, b.cards, b.wt, b.start)
        groups.setdefault(card, []).append(f)
    with b.lock:
        b.state["rounds"][-1]["by_card"] = {card: {source: sum((f.source or "review") == source for f in items)
                                                   for source in {f.source or "review" for f in items}}
                                            for card, items in groups.items()}
        b.save()
    return groups


def card_quality(state: dict, cards: list[str]) -> dict[str, dict]:
    """Each card's quality from the batch's rounds: `review_open`, the review's open count in round 1, the whole
    count for a batch of one card and the review findings routed to it otherwise, left out when no reviewer ran;
    `fix_rounds`, the rounds a fixer worked on it; and `walk_failed`, a failed walk whose findings were routed to it,
    or any failed walk for a batch of one card."""
    rounds = state.get("rounds") or []
    if not rounds:
        return {}
    first, one = rounds[0], len(cards) == 1
    found = {}
    for card in cards:
        def mine(x: dict, source: str) -> int:
            return int(((x.get("by_card") or {}).get(card) or {}).get(source, 0))
        quality = {"fix_rounds": sum(card in (x.get("fixed") or []) for x in rounds),
                   "walk_failed": any(x.get("walk") == "fail" and (one or mine(x, "walk")) for x in rounds)}
        if first.get("open") != "skipped":
            quality["review_open"] = int(first.get("open") or 0) if one else mine(first, "review")
        found[card] = quality
    return found


def record_quality(b: Batch) -> None:
    """Add each card's quality (card_quality) to its record in the self-improving agent's history, once the pull
    request opens, and logs a card with repeated fix rounds or a failed walk as a Colony bug (improve.judge_quality). A
    card that isn't a number, such as one in hack mode, has no record."""
    from colony import improve

    for card, quality in card_quality(b.state, list(b.cards)).items():
        if str(card).isdigit():
            improve.quality(b.config, int(card), **quality)
            improve.judge_quality(b.config, int(card), b.name, quality)


def finding_key(finding: Finding) -> str:
    """What makes a finding of a later round the same one: the test it names, else its source and the file it is in,
    since a reviewer words the same problem anew each round, else its text without durations."""
    if test_id(finding):
        return test_id(finding)
    return f"{finding.source}:{finding.path}" if finding.path else " ".join(DURATION.sub("", finding.text).lower().split())


def earlier_tries(b: Batch, card: str, finding: Finding) -> list[dict]:
    """The batch's earlier fixes of this finding on this card, oldest first: each round's `tries` record for the card
    (fix_round) whose findings hold its key (finding_key), with that round's number."""
    key = finding_key(finding)
    return [{"round": x.get("round"), **x["tries"][card]} for x in b.state.get("rounds", [])[:-1]
            if key in ((x.get("tries") or {}).get(card) or {}).get("keys", [])]


def earlier_text(b: Batch, card: str, items: list[Finding]) -> str:
    """The fixer prompt's part on the findings an earlier round's fixer already tried: for each, what each fix
    committed, what it was told then, and what still fails it now, so the next fixer takes another route instead of
    repeating a fix blind (puffin-colony#557). Empty when no finding was tried before."""
    lines = []
    for f in items:
        for t in earlier_tries(b, card, f):
            commits = "; ".join(f'"{c}"' for c in t.get("commits") or []) or "nothing"
            told = "; ".join(t.get("findings") or [])
            check = f" Its own check then failed: {t['failing']}." if t.get("failing") else ""
            lines.append(f"- {f.text}: round {t['round']}'s fixer was told \"{told}\" and committed {commits}.{check} "
                         f"The round reports {b.reports}/review-{t['round'] + 1}.md and walk-{t['round'] + 1}.md show it "
                         "still open.")
    if not lines:
        return ""
    return "\n".join(["## Earlier fixes that did not hold", "",
                      "An earlier round's fixer already tried these findings, and they are still open. Read what it "
                      "changed (`git log -p` on this branch) and why it did not hold before you start, and fix the "
                      "cause another way; say in your commit why this fix differs.", "", *lines])


def round_notes(b: Batch) -> list[Finding]:
    """The docs notes of the newest round's review: wording findings outside its open count (DOCS_NOTES), which go to
    the fixers of a round that has counted findings, and never start a round of their own."""
    return [Finding(*f) for f in (b.state["rounds"][-1].get("notes") or [])] if b.state["rounds"] else []


def fix_round(b: Batch, r: int, findings: list[Finding]) -> None:
    """Route the findings to their cards, send each card's back to its own live builder (owner_fix) or, under
    `[gate] fixes = "fixers"` or with that builder gone, run one fixer per card, all in parallel, and merge every fix
    into the batch.
    A fixer stopped as silent (fix_card) has the edits it left uncommitted committed on its branch (keep_edits), and
    its commits merge, such as one that committed and then waited on a background check, and the next round reviews
    them. One with no commit and no edit merges nothing: the round goes on with its findings still open. A fix that
    still fails its own check after it went back to its fixer once (fix_card) merges nothing, and its findings stay
    open. A fix that changes a check `[gate] stop_cases` names merges only once that check's stop cases still hold
    (hold_to_stop_cases); a held one merges nothing, and its findings stay open. The round's record names each stopped fixer and each held
    fix for the reports (stopped_lines, held_lines). A fixer that stops the batch, such as one that committed nothing,
    stops it only once every other fix has merged, so a resumed batch keeps them.

    Each card's findings are kept in the round's record as its `tries`, with what its fixer committed and what still
    failed its check, and the next fixer of the same finding gets them (earlier_text). A finding `[gate] fix_rounds`
    (2) fixes already failed to close on its card stops the batch before a third, naming it, so the batch's lead
    decides instead of a fresh fixer repeating the fix to the last round (puffin-colony#557)."""
    head = b.git("rev-parse", "HEAD")
    groups = route(b, findings)
    if not groups:  # every finding went to the lead (tell_unplaced): no card has one to fix
        return
    most = int(b.config["gate"].get("fix_rounds", FIX_ROUNDS))
    for card, items in groups.items():
        for f in items:
            if f.source != "docs" and len(tried := earlier_tries(b, card, f)) >= most:  # a docs note never stops it
                rounds = ", ".join(str(t["round"]) for t in tried)
                raise Stop(f"{f.text} survived {len(tried)} fixes on {card_lines.label(card)} (rounds {rounds}), so no "
                           f"fixer tries it again: the card goes back to its lead to decide the cause")
    with b.lock:
        b.state["rounds"][-1]["fixed"] = sorted(groups)
        b.state["rounds"][-1]["tries"] = {card: {"keys": [finding_key(f) for f in items],
                                                 "findings": [f.text for f in items], "commits": [], "failing": ""}
                                          for card, items in groups.items()}
        b.save()
    fixed, stops, merged = [], [], []
    owned = owners(b, groups)
    with futures.ThreadPoolExecutor(max_workers=len(groups)) as pool:
        jobs = {card: pool.submit(owner_fix, b, r, card, items, head, owned[card]) if card in owned
                else pool.submit(fix_card, b, r, card, items, head) for card, items in groups.items()}
        for card, job in jobs.items():
            try:
                fixed.append((card, *portable.waited(job)))
            except Stop as e:
                if b.stopping:
                    raise
                stops.append(e)  # such as a fixer that committed nothing: the others' fixes still merge first
            except Silent as e:
                branch, path = b.fix_names(card, r)
                keep_edits(b, path, card, r)
                commits = int(_git(path, "rev-list", "--count", f"{head}..HEAD", check=False) or 0)
                stopped = {"card": card, "why": str(e), "findings": [f.text for f in groups[card]], "merged": commits}
                with b.lock:  # other fixers still run in the pool, and one restarted writes the round's record too
                    b.state["rounds"][-1].setdefault("stopped_fixers", []).append(stopped)
                    b.save()
                if commits:  # it committed, then waited, such as on a background check: its commits still count
                    fixed.append((card, branch, path, ""))
                    print(f"colony batch {b.name}: the fixer for {card_lines.label(card)} in round {r} was stopped: {e}. Its {commits} "
                          "commit(s) merge into the batch, and the next round reviews them.", flush=True)
                    continue
                _git(b.root, "worktree", "remove", "--force", str(path), check=False)
                print(f"colony batch {b.name}: the fixer for {card_lines.label(card)} in round {r} was stopped: {e}. The round goes on, and "
                      f"its {len(groups[card])} findings stay open.", flush=True)
    for card, branch, path, failing in fixed:
        with b.lock:
            b.state["rounds"][-1]["tries"][card].update(
                commits=_git(path, "log", "--format=%s", f"{head}..HEAD", check=False).splitlines(), failing=failing)
            b.save()
        if failing:
            log = b.reports / f"fix-check-r{r}-{card}.log"
            b.state["rounds"][-1].setdefault("held_fixers", []).append(
                {"card": card, "why": f"it still fails its own check after one more try: {failing}",
                 "log": str(log.relative_to(b.wt)), "findings": [f.text for f in groups[card]]})
            b.save()
            print(f"colony batch {b.name}: the fix for {card_lines.label(card)} in round {r} still fails its own check after one more "
                  f"try ({failing}). It is not merged, and its {len(groups[card])} findings stay open; the log is "
                  f"{log}.", flush=True)
            _git(b.root, "worktree", "remove", "--force", str(path))
            continue
        held = hold_to_stop_cases(b, r, card, head, path)
        if held:
            held["findings"] = [f.text for f in groups[card]]
            b.state["rounds"][-1].setdefault("held_fixers", []).append(held)
            b.save()
            print(f"colony batch {b.name}: the fix for {card_lines.label(card)} in round {r} changes a check, and {held['why']}: "
                  f"{stop_cases_text(held['checks'])}. It is not merged, and its {len(groups[card])} findings stay "
                  f"open; the log is {held['log']}.", flush=True)
        else:
            merge_into_batch(b, branch)
            merged.append(card_lines.label(card))
        _git(b.root, "worktree", "remove", "--force", str(path))
    if stops:
        raise Stop(f"{stops[0]}" + (f"; the fixes for {', '.join(merged)} merged into the batch first, so "
                                    "`--resume` goes on with them" if merged else ""))


def stopped_lines(b: Batch) -> list[str]:
    """The reports' lines for each fixer stopped as silent: its round, card and why, then each finding it left open."""
    lines = []
    for x in b.state["rounds"]:
        for s in x.get("stopped_fixers", []):
            if s.get("merged"):
                lines.append(f"- Round {x['round']}, the fixer for #{s['card']}: {s['why']}; its {s['merged']} "
                             "commit(s) were merged, and the next round reviewed them")
                continue
            lines.append(f"- Round {x['round']}, the fixer for #{s['card']}: {s['why']}")
            lines += [f"  - left open: {text}" for text in s["findings"]]
    return lines


def owner_change_lines(b: Batch) -> list[str]:
    """The reports' lines for each card whose findings moved from its builder to a fixer (hand_to_fixer): its round,
    the builder, why, and the request whose done line no longer counts."""
    return [f"- Round {x['round']}, #{c['card']}: from {c['from']} to {c['to']} at {c['at']}, {c['why']}"
            + (f"; request {c['request']} closed" if c.get("request") else "")
            for x in b.state["rounds"] for c in x.get("owner_changes", [])]


def held_lines(b: Batch) -> list[str]:
    """The reports' lines for each fix held to its check's stop cases (hold_to_stop_cases): its round, card, why, the
    checks and their cases, and the log, then each finding it left open."""
    lines = []
    for x in b.state["rounds"]:
        for h in x.get("held_fixers", []):
            if h.get("checks"):
                lines.append(f"- Round {x['round']}, the fix for #{h['card']} changes a check, and {h['why']}: "
                             f"{stop_cases_text(h['checks'])}; not merged, log `{h['log']}`")
            else:  # its own check still failed (fix_card)
                lines.append(f"- Round {x['round']}, the fix for #{h['card']}: {h['why']}; not merged, "
                             f"log `{h['log']}`")
            lines += [f"  - left open: {text}" for text in h.get("findings", [])]
    return lines


def carry_over(b: Batch, r: int, findings: list[Finding]) -> list[str]:
    """Make each finding the last round leaves open into a card of its own (tidy.make_card), uncapped and sized S,
    for the batch's lead, and return the pull request's lines for them: the new card, the open issue it duplicates,
    or why no card was made. Hack mode has no cards, so its lines list the findings alone."""
    from types import SimpleNamespace

    from colony import tidy, wait

    lead = wait.lead_name(b.config, SimpleNamespace(person=b.person))
    lines = []
    for f in findings:
        place = f"{f.path}:{f.line}" if f.path and f.line else f.path
        what = f"{f.source or 'review'}: " + (f"`{place}` — " if place else "") + f.text
        if wait.hack(b.config):
            lines.append(f"- {what}")
            continue
        words = re.sub(r"\s+", " ", f.text).strip()
        title = f"Batch {b.name} left open: " + (words if len(words) <= 70 else words[:69].rstrip() + "…")
        body = "\n".join([f"Colony batch `{b.name}` ran its {r} rounds and left this {f.source or 'review'} finding "
                          f"open on `{b.branch}`, whose pull request lists this card.", "",
                          f"- {(f'`{place}` — ' if place else '') + f.text}", "",
                          f"The round reports are in `{REPORTS}/{b.name}/` on that branch.", "", "## Done when", "",
                          "- The finding above is fixed, or shown not to be a problem, with a test where it is "
                          "promised behavior."])
        try:
            lines.append(f"- #{tidy.make_card(b.config, title, body, 'S', lead, capped=False)} {what}")
        except tidy.Duplicate as e:
            lines.append(f"- #{e.number}, already open: {what}")
        except (cli.ColonyError, OSError) as e:
            lines.append(f"- no card made ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__}): {what}")
    b.state["carried"] = lines
    b.save()
    return lines


PRODUCTION = "production: not verified by this batch"  # no check, review or walk of a batch reaches production
RESULT_WORDS = {"pass": "passed", "fail": "failed"}  # a round's checks or walk as a summary line says it


def walk_summary(b: Batch, rounds: list[dict]) -> str:
    """The summary's walk line (result_summary): the last round's walk, passed, failed, failed then passed by the
    person, or skipped with the rule and reason that skipped it, then the screens and the journey steps it covered
    (from its report's `step <id>:` lines), and, after a skip, the last round that walked and its result."""
    from colony import journeys

    if not rounds:
        return "walk: not run, since no round ran"
    last = rounds[-1]
    walked = [x for x in rounds if x["walk"] in ("pass", "fail")]
    passed_by_person = last["walk"] == "skipped" and last.get("walk_override")  # a still-open failure it passed
    if last["walk"] == "skipped":
        line = (f"walk: skipped in round {last['round']} by rule {skip_rule(last['walk_skip'])}: {last['walk_skip']}"
                if last.get("walk_skip") else f"walk: skipped in round {last['round']}")
        if not walked:
            return line + ("" if len(rounds) == 1 else "; no round walked")
        last, line = walked[-1], line + "; "
    else:
        line = "walk: "
    line += f"{RESULT_WORDS.get(last['walk'], last['walk'])} in round {last['round']}"
    line += ", then passed by the person (`colony walked`)" if last.get("walk_override") or passed_by_person else ""
    report = b.reports / f"walk-{last['round']}.md"
    steps = journeys.parse_step_walks(report.read_text(errors="replace")) if report.exists() else {}
    covered = ([f"screens {', '.join(last['screens'])}"] if last.get("screens") else []) + \
        ([f"steps {', '.join(f'{step} {said}' for step, said in steps.items())}"] if steps else []) + \
        ([report.name] if report.exists() else [])
    return line + (f" ({'; '.join(covered)})" if covered else "")


def result_summary(b: Batch, result: str) -> list[str]:
    """The short block of facts under result.md's first line, and at the top of the pull request body, one bullet
    each, so no single word stands for them all: whether the batch finished or stopped and why, the last checks that
    ran with their command and commit, the review and what it left open, the walk (walk_summary), what is still open
    and the cards it became, and that nothing here verified production. A reader needs only the tracked reports."""
    rounds = b.state["rounds"]
    n = len(rounds)
    if result.startswith("stopped:"):
        lines = [f"batch: stopped {f'after round {n}' if n else 'before round 1'}: {result.removeprefix('stopped:').strip()}"]
    elif result == "done" or result.endswith(("finding open", "findings open")):
        lines = [f"batch: finished after round {n}, with a pull request into {b.project['base']}"]
    else:
        lines = [f"batch: {result}"]
    if b.state.get("capped"):  # said once at the start, in the batch's log, which a background batch's lead never sees
        lines.append(f"rounds: {b.state['capped']}")
    ran = [x for x in rounds if x["checks"] != "skipped"]
    if not ran:
        lines.append(f"checks: not run{f' in any of the {n} rounds' if n > 1 else ''}"
                     + (f": {rounds[-1]['checks_line'].removeprefix('skipped: ')}" if rounds else ""))
    else:
        x = ran[-1]
        said = RESULT_WORDS.get(x["checks"], x["checks"])
        lines.append(f"checks: {said} in round {x['round']}" + (f", `{x['checks_cmd']}`" if x["checks_cmd"] else "")
                     + f", on commit {x['head'][:12]} (checks-{x['round']}.md)"
                     + (f"; round {rounds[-1]['round']} skipped them" if x is not rounds[-1] else ""))
    reviewed = [x for x in rounds if x["open"] != "skipped"]
    notes = round_notes(b) if rounds else []
    if not reviewed:
        lines.append("review: not run" + (f", since `{cli.NAME} batch --fast` runs none" if b.checks_only else ""))
    else:
        x = reviewed[-1]
        lines.append(f"review: ran in {len(reviewed)} round{'s' if len(reviewed) != 1 else ''}; round {x['round']} "
                     f"counted {x['open']} open" + (f", and {len(notes)} docs note{'s' if len(notes) != 1 else ''} "
                                                     "outside that count" if notes else ""))
    lines.append(walk_summary(b, rounds))
    carried = b.state.get("carried") or []
    if carried:
        cards = re.findall(r"^- #(\d+)", "\n".join(carried), re.M)
        lines.append(f"open: {len(carried)} finding{'s' if len(carried) != 1 else ''}"
                     + (f", now cards {', '.join(f'#{c}' for c in cards)}" if cards else "")
                     + (f"; {len(carried) - len(cards)} without a card, listed below" if len(cards) < len(carried) else ""))
    elif result.startswith("stopped:") and rounds:
        x = rounds[-1]
        left = ([f"{x['open']} review finding{'s' if x['open'] != 1 else ''}"] if isinstance(x["open"], int) and x["open"]
                else []) + (["failing checks"] if x["checks"] == "fail" else []) + \
            (["a failing walk"] if x["walk"] == "fail" and not x.get("walk_override") else
             [f"round {x['walk_open']}'s failing walk"] if x.get("walk_open") else [])
        lines.append(f"open: {' and '.join(left)} from round {x['round']}, not made into cards, since the batch stopped"
                     if left else f"open: none counted in round {x['round']}")
    else:
        lines.append("open: none")
    return [f"- {line}" for line in lines + [PRODUCTION]]


def stamp(b: Batch) -> str:
    """The `colony: <version> gate <hash>` line, appended once to minutes.md and returned for result.md, so a later
    `colony measure` can tell versions and gate settings apart without guessing from dates. The hash is of the
    settings that shape the gate: [gate], [checks], [walk], the roles, and whether the batch reviews or checks in full.
    No minutes line starts with a word, so the readers of minutes.md pass it by."""
    import hashlib

    from colony import __version__

    shape = {**{key: b.config.get(key) for key in ("gate", "checks", "walk", "roles")}, "review": b.review,
             "full": b.full}
    digest = hashlib.sha256(json.dumps(shape, sort_keys=True, default=str).encode()).hexdigest()[:8]
    line = f"colony: {__version__} gate {digest}"
    minutes = b.reports / "minutes.md"
    if line not in (minutes.read_text().splitlines() if minutes.exists() else []):
        with b.lock, minutes.open("a", newline="\n") as out:
            out.write(line + "\n")
    return line


def commit_reports(b: Batch, result: str) -> None:
    """Write result.md, its first line `result: <result>`, which other tools read, then its facts (result_summary)
    and each round, and commit the batch's Markdown reports to the batch branch, and push the screenshots its walks
    scored against the taste rubric to their own branch (save_shots), never the batch branch, so no image reaches the
    base's history."""
    if not b.reports.is_dir():
        return
    b.state["result"] = result
    b.save()
    rounds = [f"- Round {x['round']}: open {x['open']}, walk {x['walk']}, checks {x['checks']}"
              + (f"; walk {walk_word(x)}" if x.get("walk_skip") or x.get("walk_override") else "")
              for x in b.state["rounds"]]
    carried, stopped = b.state.get("carried", []), stopped_lines(b)
    rounds += ["", "Left open, now cards:", *carried] if carried else []
    rounds += ["", "Fixers stopped as silent:", *stopped] if stopped else []
    held = held_lines(b)
    rounds += ["", "Fixes held back:", *held] if held else []
    moved = owner_change_lines(b)
    rounds += ["", "Findings moved from a builder to a fixer:", *moved] if moved else []
    rounds += ["", stamp(b)]  # last, so the first line, the facts and the rounds stay where other tools read them
    (b.reports / "result.md").write_text("\n".join([f"result: {result}", "", *result_summary(b, result), "", *rounds])
                                         + "\n", newline="\n")
    b.git("add", "--", *sorted(str(p.relative_to(b.wt)) for p in b.reports.glob("*.md")))
    if _run(["git", "diff", "--cached", "--quiet"], b.wt, check=False).returncode:
        b.git("commit", "-m", f"docs(colony): batch {b.name} reports\n\n{b.trailer}")
    save_shots(b)


def shots_branch(branch: str) -> str:
    """The branch that holds a batch's taste screenshots, from its batch branch: shots/<tag>/batch-<name>. It is never
    merged, so its images stay out of the base's history; a release links them from there (release.screens)."""
    return f"shots/{branch}"


def save_shots(b: Batch) -> None:
    """Push the screenshots the batch's walks scored (taste_files) to its shots branch (shots_branch), at the same
    paths as in its reports folder, through colony image's own path (cli.save_files). A failure says so and stops
    nothing, since the screenshots only show the person the release."""
    files = taste_files(b)
    if not files:
        return
    try:
        cli.save_files(b.config, b.root, shots_branch(b.branch),
                       {p.relative_to(b.wt).as_posix(): p.read_bytes() for p in files},
                       f"docs(colony): batch {b.name} taste screenshots\n\n{b.trailer}", f"shots-{b.name}")
    except (cli.ColonyError, OSError) as e:
        print(f"colony batch {b.name}: the taste screenshots were not saved on {shots_branch(b.branch)}: {e}",
              flush=True)


# A commit message's line that names the tests it cut or loosened, such as `Removed-tests: test_old_login`.
NAMED_TESTS = re.compile(r"^\s*(Removed|Weakened)-tests:[ \t]*(.+?)\s*$", re.I | re.M)


def removed_tests(b: Batch) -> list[str]:
    """The pull request's removed and weakened tests, one line each: every test file the batch deletes, every test a
    commit of the batch names on a `Removed-tests:` or `Weakened-tests:` line, with the commit, and every test file
    whose added lines hold a skip mark (cycle.SKIP_PATTERNS). A line that only says none is left out."""
    from colony import cycle

    base = f"origin/{b.project['base']}"
    out = b.git("diff", "--name-status", f"{base}...HEAD")
    found = [f"`{line.split(chr(9))[1]}`, deleted" for line in out.splitlines()
             if line.startswith("D") and TEST_PATH.search(line.split("\t")[1])]
    for entry in b.git("log", "--reverse", "--format=%h%x00%B%x1e", f"{base}..HEAD").split("\x1e"):
        sha, _, message = entry.strip().partition("\0")
        for kind, names in NAMED_TESTS.findall(message):
            if names.strip(" .").lower() not in ("none", "no", "-"):
                found.append(f"{names} ({kind.capitalize()}-tests in {sha})")
    diff = b.git("diff", "--no-color", "--no-ext-diff", "-U0", f"{base}...HEAD")
    for change in cycle.parse_diff(diff):
        if TEST_PATH.search(change.path):
            mark = next((m for line in change.added for m, pattern in cycle.SKIP_PATTERNS if pattern.search(line)), "")
            if mark:
                found.append(f"`{change.path}` adds the skip mark `{mark}`")
    return list(dict.fromkeys(found))


def card_stats(b: Batch) -> str:
    """The cards' predicted and actual minutes and tokens (cycle.stats_table), or a line that says why they couldn't
    be read: the table informs the PR and never stops it."""
    from colony import cycle

    try:
        return cycle.stats_table(b.config, dict(b.cards), root=b.root)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        return f"The card stats could not be read: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}."


def checks_line(x: dict) -> str:
    """One round's line in the PR body's checks section: its command and result, or why it skipped them."""
    if x["checks"] == "skipped":
        return f"- Round {x['round']}: skipped, {x['checks_line'].removeprefix('skipped: ')}"
    if not x["checks_cmd"]:
        return f"- Round {x['round']}: {x['checks']}, {x['checks_line'].removeprefix(ONLY_NOT_RUN)}"
    return f"- Round {x['round']}: `{x['checks_cmd']}` {x['checks']}: {x['checks_line']}"


def pr_card_lines(b: Batch) -> list[str]:
    """The pull request's card lines: `Closes #N`, so the merge closes the card, or `Refs #N` for a card
    `--keep-open` names, whose done-when only a run after the merge can show, so the merge leaves it open. Cardless
    work is listed by its branch, with neither."""
    kept = b.keep_open | set(b.state.get("keep_open") or [])
    return [f"- cardless, from `{ref}`" if card_lines.is_cardless(n) else
            f"- Refs #{n}, from `{ref}`: it stays open, since a run after the merge decides it" if n in kept
            else f"- Closes #{n}, from `{ref}`" for n, ref in b.cards.items()]


def pr_reproductions(b: Batch) -> list[str]:
    """The pull request's section on the batch's bug cards, each with its reproduction's verdict
    (checks.reproduction_lines); none when the batch has no bug card."""
    from colony import checks

    found = checks.reproduction_lines(b.config, b.root, b.cards)
    return ["## Bug cards", "Only `reproduced and fixed` shows the bug failing before the fix and passing after, by "
            "the runs `colony check reproduce` recorded on this computer.", *found, ""] if found else []


def pr_body(b: Batch) -> str:
    """The pull request body: result.md's first line and facts (result_summary), the cards (pr_card_lines), each as
    `Closes #N` so the merge closes it, or `Refs #N` for a card `--keep-open` names, the findings the last round left
    open as cards of their own (carry_over), the last review's docs notes (round_notes), the open problems by round,
    the check results, the account switches, the removed and weakened tests, the minutes, and the card stats."""
    rounds, carried, switches = b.state["rounds"], b.state.get("carried", []), b.state.get("switches", [])
    minutes = (b.reports / "minutes.md").read_text().splitlines() if (b.reports / "minutes.md").exists() else []
    result = result_line(len(carried))
    return "\n".join([
        *(["gate: fast", ""] if b.checks_only else []),
        *(["gate: tiny", ""] if b.tiny else []),
        f"result: {result}", "", *result_summary(b, result), "",
        "## Cards", *pr_card_lines(b), "",
        *pr_reproductions(b),
        *(["## Left open, now cards", f"Round {len(rounds)}, the last, left these open; the merge leaves them open.",
           *carried, ""] if carried else []),
        *(["## Docs notes", "Wording the last review found untrue, outside its open count:",
           *[f"- `{f.path}:{f.line}` — {f.text}" for f in round_notes(b)], ""] if round_notes(b) else []),
        "## Open problems by round", " → ".join(str(x["open"]) for x in rounds), "",
        "| Round | Open | Walk | Checks |", "| --- | --- | --- | --- |",
        *[f"| {x['round']} | {x['open']} | {walk_word(x, full=False)} | {x['checks']} |" for x in rounds], "",
        "## Checks", *[checks_line(x) for x in rounds], "",
        "## Paid checks", *paid_lines(b), "",
        *(["## Account switches", *[f"- {s['at']} {s['step']} hit the rate limit on {s['from']}, and ran again on "
                                    f"{s['to']}" for s in switches], ""] if switches else []),
        *(["## Fixers stopped as silent", *stopped_lines(b), ""] if stopped_lines(b) else []),
        *(["## Fixes held back", *held_lines(b), ""] if held_lines(b) else []),
        *(["## Findings moved from a builder to a fixer", *owner_change_lines(b), ""] if owner_change_lines(b)
          else []),
        "## Removed and weakened tests", *([f"- {line}" for line in removed_tests(b)] or ["None."]), "",
        "## Minutes", minutes_table(minutes), "", priced_use_line(b), "",
        "## Card stats", card_stats(b), "",
        f"The round reports are in `{REPORTS}/{b.name}/`.", "", b.trailer, ""])


def push_cmd(b: Batch) -> list[str]:
    """The one push the runner makes: the batch branch, never the base."""
    return ["git", "push", "-u", "origin", f"refs/heads/{b.branch}:refs/heads/{b.branch}"]


def pr_cmd(b: Batch, body: Path) -> list[str]:
    """The `gh pr create` command for the batch."""
    return ["gh", "pr", "create", "--repo", b.project["repo"], "--base", b.project["base"], "--head", b.branch,
            "--title", f"{b.tag}: batch {b.name} (" + ", ".join(card_lines.label(n) for n in b.cards) + ")", "--body-file", str(body)]


def result_line(left: int) -> str:
    """The result of a batch whose pull request opened: `done` only when no finding is left open, else how many the
    last round left open as cards (carry_over), so no reader takes a batch with open findings for a finished one."""
    return f"{left} finding{'s' if left != 1 else ''} open" if left else "done"


def open_pr(b: Batch) -> str:
    """Commit the reports, push the batch branch, and open its pull request into the base; return the PR's address."""
    if b.branch == b.project["base"] or not b.branch.startswith(f"{b.tag}/batch-"):
        raise Stop(f"refusing to push {b.branch}")
    body = b.reports / "pr.md"
    body.write_text(pr_body(b), newline="\n")
    commit_reports(b, result_line(len(b.state.get("carried") or [])))
    _run(push_cmd(b), b.wt)
    record_gate(b)
    return _run(pr_cmd(b, body), b.wt).stdout.strip()


def gates_path(project: str) -> Path:
    """The gate record, ~/.colony/<project>/gates.json: {<full head sha>: {"batch", "branch", "at"}}, one entry for each
    head commit a gate passed and opened its pull request at. record_gate writes it, and the guard reads it from the
    same place (wait_guard.gated), so any other gate that writes it keeps this shape."""
    from colony import wait

    return wait.state_path(project, GATES)


def record_gate(b: Batch) -> None:
    """Note the head commit the batch pushed for its pull request in this computer's gate record,
    ~/.colony/<project>/gates.json, by its full sha: the guard lets a session open a pull request that is no draft, or
    mark one ready, only at a commit this record holds (wait_guard.ready_refusal)."""
    from colony import wait

    path = gates_path(b.project["name"])
    held = wait.read_json(path, {})
    held = held if isinstance(held, dict) else {}
    wait.write_json(path, {**held, b.git("rev-parse", "HEAD"): {"batch": b.name, "branch": b.branch,
                                                                "at": time.time()}})


def land(b: Batch, url: str, why_not: str = "") -> str:
    """Land a green batch's pull request with no go line from a lead, when `[safety] merge_into` names a branch: the
    merge guard's own check (wait_guard.gh_merges) must pass for `gh pr merge`, so merge_into must allow the base on
    the default branch too, and no freeze may stand in the way, while an open bundle only gets a comment; GitHub's
    branch rules then decide, and a merge they refuse for now, such as one waiting on required checks, is queued with
    --auto. `why_not` is why the
    batch can't land, such as findings it left open. The outcome goes on the coordination issue (post_landing), and
    comes back as a sentence. With no merge_into, the pull request waits for a person as before, and "" comes back."""
    if not (b.config.get("safety") or {}).get("merge_into"):
        return ""
    if not why_not:
        from colony import recover

        cmd = ["gh", "pr", "merge", url, "--repo", b.project["repo"], "--merge"]
        refused = recover.guard().gh_merges(shlex.join(cmd), str(b.wt))
        if refused:
            why_not = f"the merge guard refused it: {refused[0]}"
        else:
            tries = [_run(cmd, b.wt, check=False)]
            if tries[0].returncode:
                tries.append(_run([*cmd, "--auto"], b.wt, check=False))
            if not tries[-1].returncode:
                said = (f"It landed on {b.project['base']}." if len(tries) == 1 else
                        f"It lands on {b.project['base']} once GitHub's required checks pass (auto-merge).")
                post_landing(b, f"batch {b.name} ({url}) is green: {said[0].lower()}{said[1:]}")
                return said
            out = (tries[-1].stderr or tries[-1].stdout or "").strip().splitlines()
            why_not = f"GitHub refused the merge: {out[-1] if out else f'exit {tries[-1].returncode}'}"
    said = f"It did not land: {why_not}. It waits for a person to merge it."
    post_landing(b, f"batch {b.name} ({url}) {said[0].lower()}{said[1:]}")
    return said


def post_landing(b: Batch, line: str) -> None:
    """Say on the coordination issue whether a batch landed, and why not; a post that fails says so on stderr alone,
    since the pull request stands either way."""
    from colony import wait

    try:
        number = wait.coordination_issue(b.project["repo"], b.project["name"])
        wait.gh("issue", "comment", str(number), "--repo", b.project["repo"], "--body", line)
    except (cli.ColonyError, OSError, ValueError) as e:
        print(f"colony batch {b.name}: could not post the landing on the coordination issue: {e}", file=sys.stderr)


def planned_changes(b: Batch) -> list[str]:
    """The files the cards change against the start, for a dry run's walker prompt: each card branch's diff, read
    without fetching, and empty when git can't read it."""
    changed: list[str] = []
    for ref in b.cards.values():
        for name in (ref, f"origin/{ref}"):
            try:
                proc = _run(["git", "diff", "--name-only", f"{b.start}...{name}"], b.root, check=False)
            except OSError:
                return changed
            if proc.returncode == 0:
                changed += [path for path in proc.stdout.splitlines() if path not in changed]
                break
    return changed


def plan(b: Batch) -> str:
    """Describe the run without running it: the branches, the commands, and round 1's prompts filled in."""
    project, settings = b.project, b.config["gate"]
    head = "<batch head>"
    generated = ", ".join(project.get("generated", []))
    fix_branch, fix_path = b.fix_names(next(iter(b.cards)), 1)
    lines = [f"colony batch {b.name}: dry run, nothing runs. Agents run as {b.account[0]}.", "", "Branches:",
             f"  batch  {b.branch} from {b.start}, in {b.wt}",
             *[f"  card   #{n} {ref}" for n, ref in b.cards.items()],
             f"  walk   detached worktree {b.walk_wt} at each round's head",
             f"  fix    {b.tag}/fix-{b.name}-<card>-r<round>, cut from the batch head, one per card with findings",
             f"  pr     {b.branch} into {project['base']}", "", "Commands:",
             "  $ git fetch origin",
             "  $ " + shlex.join(["git", "worktree", "add", "--no-track", "-b", b.branch, str(b.wt), b.start]),
             *["  $ " + shlex.join(["git", "merge", "--no-ff", "--no-edit", ref]) for ref in b.cards.values()],
             f"  a conflict only in {generated}: take the card's side, then $ {project.get('regen', '')}"]
    if project.get("install"):
        lines.append(f"  in each new worktree: $ {project['install']}")
    fast, areas, checks = fast_gate(b.config), check_areas(b.config), b.config.get("checks", {})
    cmd = fast_check(project) if fast else project["checks"]
    what = "the fast check" if fast else "checks"
    if areas:
        lines += [f"  {what}, in the background, for the areas a round touches: $ {check_command(b.config, cmd, ['<areas>'])}",
                  "    areas: " + "; ".join(f"{name} = {', '.join(paths)}" for name, paths in areas.items())
                  + (f"; every area: {checks['all']}" if checks.get("all") else "")
                  + (f"; a change only under {', '.join(checks['skip'])} runs none" if checks.get("skip") else ""),
                  "    round 1 runs the areas the cards change; a later round the areas that failed and the areas its "
                  "fixes touched"]
    else:
        lines.append(f"  {what}, in the background: $ {cmd}")
    from colony import checks as scoped

    scope = "full" if b.full else scoped.settings(b.config)["scope"]
    if scope == "full":
        lines.append(f"  --full: every round runs the full suite, $ {every_area(b.config, project['checks'])}")
    elif scope == "related":
        lines.append(f"  in the related scope, the checks are the tests for each round's change and the guards, "
                     f"beside the fast check: $ {scoped.settings(b.config)['related']}")
    lines.append("  a check that passed on this same code before is reused, and the first failing line shows in "
                 f"`{cli.NAME} status` the moment it streams")
    if round_cap(b):
        lines.append(f"  a round's checks past {scoped.span(round_cap(b))}, [checks] caps, are stopped, and stop the "
                     "batch")
    if checks.get("rerun"):
        lines.append(f"  a failing test whose output names a timeout or a time limit runs once more by itself: "
                     f"$ {checks['rerun']}")
    if not b.checks_only:
        lines.append(f"  a round whose checks fail runs them once more on {b.start} alone, without the cards: a failure "
                     "there too goes to no fixer, and stops the batch when it is the only one left")
    if settings.get("paid_checks") and provider_dollars(b.config) > 0:
        lines.append(f"  paid checks, once in the round that otherwise passes, with COLONY_SPEND_CEILING at most "
                     f"${provider_dollars(b.config):.2f}: $ {settings['paid_checks']}")
    if b.review:
        lines.append("  reviewer: $ " + shlex.join(claude_cmd(b.config, "reviewer", "<reviewer prompt>")))
    if settings.get("walk") and b.screens == "here":
        lines.append("  guide, with screen checks here: opens the changed screens in a visible browser, signed in "
                     "with a test account, before the person is asked: $ "
                     + shlex.join(claude_cmd(b.config, "guide", "<guide prompt>", [b.reports])))
    if settings.get("walk"):
        lines.append("  walker, when a round touches " + ", ".join(settings.get("walk_paths") or ["any file"])
                     + f", on {walk_browser(b.config)}: $ "
                     + shlex.join(claude_cmd(b.config, "walker", "<walker prompt>", [b.reports],
                                                walk_model(b))))
    done = ["the fast check passes" if fast else "checks pass", *(["open: 0"] if b.review else []),
            "walk pass or skipped"]
    rounds = min(int(settings.get("max_rounds", MAX_ROUNDS)), MAX_ROUNDS)
    if b.checks_only:
        lines.append("  no reviewer, walk or fixers: --fast stops when the checks fail")
    else:
        if fixes_by_owner(b.config):
            lines.append("  each card's findings go back to its own live builder as a start line with them attached, "
                         "and the round waits up to [gate] owner_fix_minutes for its done line; a card whose builder "
                         "is gone, or that sends no done line in time, gets a fixer")
        lines.append("  fixers, in parallel: $ " + shlex.join(claude_cmd(b.config, "fixer", "<fixer prompt>", [b.reports])))
    lines += [f"  rounds: at most {rounds}; done at {', '.join(done)}"
              + ("" if b.checks_only else f"; after round {rounds}, each finding still open becomes a card and the PR "
                 "opens, unless the checks or the walk fail"),
              "  an agent on a rate-limited account runs again on the person's next account with room",
              "  done: $ " + shlex.join(push_cmd(b)),
              "        $ " + shlex.join(pr_cmd(b, b.reports / "pr.md")), "", "Prompts for round 1:", ""]
    if b.review:
        lines += ["--- reviewer", reviewer_prompt(b, 1, head, None, RISKS_PLACE).rstrip(), ""]
    if settings.get("walk"):
        lines += ["--- walker", walker_prompt(b, 1, head, planned_changes(b)).rstrip(), ""]
    if b.checks_only:
        return "\n".join(lines).rstrip()
    example = [Finding("<path>", 1, "<each finding routed to this card>")]
    lines += [f"--- fixer, for card #{next(iter(b.cards))}", fixer_prompt(b, 1, example, fix_path, fix_branch).rstrip()]
    return "\n".join(lines)


def report_link(b: Batch) -> str:
    """The address of round 1's review report on the pushed batch branch."""
    return f"https://github.com/{b.project['repo']}/blob/{b.branch}/{REPORTS}/{b.name}/review-1.md"


def demo_plan(b: Batch) -> str:
    """Describe hack mode's demo review without running it."""
    lines = [f"colony batch {b.name}: dry run, nothing runs. The demo review runs as {b.account[0]}.", "",
             "  $ git fetch origin",
             "  $ " + shlex.join(["git", "worktree", "add", "--no-track", "-b", b.branch, str(b.wt), b.start]),
             f"  the fast check, in the background: $ {fast_check(b.project)}",
             "  one fresh reviewer: $ " + shlex.join(claude_cmd(b.config, "reviewer", "<reviewer prompt>")),
             "  no fixers: the demo build has no cards",
             "  then: $ " + shlex.join(push_cmd(b)),
             f"  and one line on the board, from {b.sender}: @all <the open count>, report: {report_link(b)}",
             f"  then: $ {cli.NAME} tidy", "", "--- reviewer",
             reviewer_prompt(b, 1, "<origin/" + b.project["base"] + ">", None, RISKS_PLACE).rstrip()]
    return "\n".join(lines)


def review_demo(b: Batch) -> int:
    """Hack mode's `colony batch --review --name <n>` with no cards: one fresh reviewer reads origin/<base> as it
    stands, beside the fast check, and writes its report. No fixers run. The report goes up on the batch branch, and
    one line on the board gives the open count and the report's link."""
    from colony import transport, wait

    try:
        assemble(b)
        gate(b, 1)
        last = b.state["rounds"][-1]
        commit_reports(b, f"reviewed: open {last['open']}, fast check {last['checks']}")
        _run(push_cmd(b), b.wt)
    except (Stop, OSError) as stop:
        print(f"colony batch {b.name} stopped: {stop}\nReports: {b.reports}")
        return 1
    head = last["head"][:7]
    sentence = (f"demo build {head} reviewed: open: {last['open']}, fast check {last['checks']}, "
                f"report: {report_link(b)}")
    print(f"colony batch {b.name}: reviewed origin/{b.project['base']} at {head}: open {last['open']}. "
          f"{report_link(b)}")
    try:
        line = wait.checked(wait.compose(f"@{wait.ALL}", sentence, b.sender), sentence)
        number = transport.send(b.config, f"@{wait.ALL}", line)
    except (cli.ColonyError, OSError) as e:
        print(f"colony batch {b.name}: the board line was not posted: {e}")
        return 1
    print(f"#{number} {line}")
    return 0


def drop_old_fixes(b: Batch) -> None:
    """Delete the local fix branches, and their worktrees, that a removed run of this batch left, and say so in one
    line: round 1's fixer cuts the same names, and git refuses a branch that already exists. Only a batch with no
    worktree and no branch starts here, so none of them is a running batch's."""
    from colony import tidy

    old = sorted(tidy.fix_branches(b.root, b.tag, b.name))
    if not old:
        return
    checked_out = {tree["branch"]: tree["path"] for tree in tidy.worktrees(b.root) if tree["branch"]}
    for branch in old:
        tidy.drop_fix_branch(b.root, branch, checked_out.get(branch))
    print(f"colony batch {b.name}: deleted the fix branches a removed run of this batch left, with their worktrees: "
          f"{', '.join(old)}", flush=True)


def tidy_log(b: Batch) -> Path:
    """Where the `colony tidy` a batch ends with writes its report: tidy-<batch>.log in the project's state folder."""
    from colony import wait

    return wait.state_path(b.project["name"], f"tidy-{b.name}").with_suffix(".log")


def tidy_at_end(b: Batch) -> None:
    """Start `colony tidy` on the repo once the batch has run, in the background, writing to tidy_log, so the batch's
    result and pull request reach the lead without waiting on it: in a trial tidy's closes, board reads and branch
    deletes held the batch's command 13 s past its pull request. Tidy never changes the batch's result: one that can't
    start prints and goes on."""
    from colony import improve

    log = tidy_log(b)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as out:
            portable.start_group([sys.executable, "-m", cli.NAME, "tidy"], cwd=str(b.root), stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=out)
        print(f"colony batch {b.name}: colony tidy runs in the background; its report goes to {log}", flush=True)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"colony batch {b.name}: tidy did not run: {e}")
    for line in improve.after_batch(b.config, b.name):  # the self-improving agent's round for the batch's bugs
        print(f"colony batch {b.name}: {line}")


def note_remote_database(b: Batch) -> None:
    """Note, at most once a day, a database the checks' env names on another computer: every check run writes to
    it, this batch's and its base check's among them, and a shared one slows as runs pile up."""
    from colony import merge  # merge imports this module, so it comes in here

    if hosts := merge.remote_databases(b.check_env()):
        merge.note_once(b.config, "database", f"the checks' env names a database on {', '.join(hosts)}, which isn't on "
                        "this computer: every check run writes to it, this batch's among them, and a shared one slows "
                        "as runs pile up; give the checks a database of their own")


WALK_STOP = "walk failing"  # how a last round's failed walk starts its stop reason, which readers match


def finish(b: Batch, r: int, rounds: int, findings: list[Finding]) -> int:
    """Open the pull request after round r: done when no finding is open, or, after the last round, with each
    finding still open made a card of its own (carry_over) that the pull request lists."""
    if findings:
        route(b, findings)
        carry_over(b, r, findings)
    url = open_pr(b)
    record_quality(b)
    if not findings:
        print(f"colony batch {b.name}: done in round {r}. {url} {land(b, url, later_opened(b, url))}".rstrip(),
              flush=True)
        return 0
    waiting = later_opened(b, url)
    left = land(b, url, f"round {r} left {len(findings)} findings open, now cards"
                + (f", and {waiting}" if waiting else ""))
    print(f"colony batch {b.name}: round {r} of {rounds} left {len(findings)} findings open, now cards "
          f"the pull request lists. {url} {left}".rstrip(), flush=True)
    return 0


def walk_overridden(b: Batch) -> list[Finding] | None:
    """The findings a resumed batch opens its pull request with, when its last round stopped only on a failing walk
    (run_rounds) and the person has since passed that walk with `colony walked <name> pass`: the round's other
    findings, which become cards. None when there is no such pass, or when the cards gained commits since that
    round, so the next round checks and walks the new code; the pass is then used up, since it judged older code."""
    blocked, answer = b.state.get("walk_blocked") or {}, b.reports / WALKED
    r = len(b.state["rounds"])
    if blocked.get("round") != r or not answer.exists() or parse_walk(answer.read_text()) != "pass":
        return None
    moved = [path for path in b.git("diff", "--name-only", f"{b.state['rounds'][-1]['head']}..HEAD").splitlines()
             if not path.startswith(f"{REPORTS}/")]
    if moved:
        answer.unlink()
        print(f"colony batch {b.name}: the person's walk passed round {r}, but the cards changed since "
              f"({moved[0]}), so the next round walks the new code", flush=True)
        return None
    answer.replace(b.reports / f"walked-{r}.md")
    b.state["rounds"][-1]["walk_override"] = "pass, by the person"
    b.state.pop("walk_blocked")
    b.save()
    print(f"colony batch {b.name}: the person's walk passes round {r}'s failed walk, so the pull request opens",
          flush=True)
    return [Finding(*f) for f in blocked.get("findings") or []]


def run_rounds(b: Batch) -> int:
    """Assemble the cards, or go on with a stopped batch (resume), then gate and fix round by round, at most MAX_ROUNDS
    rounds from there, until the PR opens or a stop rule fires. When the last round passes its checks with findings
    still open, each becomes a card (carry_over) and the PR opens listing them; failing checks or a failing walk in
    the last round stop the batch, and a resume after the person passed that walk opens the PR (walk_overridden).
    However it ends, no step stays marked running in state.json."""
    asked = int(b.config["gate"].get("max_rounds", MAX_ROUNDS))
    rounds = min(asked, MAX_ROUNDS)
    capped = f"[gate] max_rounds = {asked} is above Colony's cap of {MAX_ROUNDS}; running {MAX_ROUNDS}" \
        if asked > MAX_ROUNDS else ""
    if capped:  # a batch run in the background prints to its log, so the reports say it too (result_summary)
        print(f"colony batch {b.name}: {capped}", flush=True)
    try:
        resume(b) if b.resume else assemble(b)
        if capped:
            b.state["capped"] = capped
        note_remote_database(b)
        first = len(b.state["rounds"]) + 1
        rounds = first + rounds - 1  # the last round's number
        if b.resume and (overridden := walk_overridden(b)) is not None:
            return finish(b, len(b.state["rounds"]), len(b.state["rounds"]), overridden)
        for r in range(first, rounds + 1):
            findings = gate(b, r, last=r == rounds)
            if capped and r == first:  # the round's record says it where a person reads the reports
                b.state["rounds"][-1]["capped"] = capped
                b.save()
            if not findings:
                return finish(b, r, rounds, findings)
            if (still := b.state["rounds"][-1].get("walk_open")) and (
                    b.checks_only or b.tiny or r == rounds or all(f.source == "walk" for f in findings)):
                walk = [f for f in findings if f.source == "walk"]
                b.state["walk_blocked"] = {"round": r, "findings": [list(f) for f in findings if f not in walk]}
                raise Stop(f"{WALK_STOP} since round {still}, and round {r} of {rounds} did not walk again "
                           f"({b.state['rounds'][-1]['walk_skip']}): a failed walk blocks the pull request until a "
                           f"walk passes. Walk the screens and run `{cli.NAME} walked {b.name} pass`, then "
                           f"`{cli.NAME} batch --resume --name {b.name}` opens the pull request")
            if b.checks_only:
                raise Stop(f"the fast check failed, and --fast runs no fixers: {findings[0].text}")
            if b.tiny:
                raise Stop(f"the TINY path runs no fixers, and round 1 left {len(findings)} open: {findings[0].text}; "
                           "fix it on the card's branch, or run the ordinary `colony batch` for it")
            if r == 1 or (b.resume and r == first):
                send_back(b, r, findings)
            if r == rounds:
                failing = [f for f in findings if f.source == "checks"]
                if failing:
                    raise Stop(f"round {r} of {rounds} still fails its checks ({failing[0].text}), and a failing "
                               "check blocks the pull request")
                if walk := [f for f in findings if f.source == "walk"]:
                    b.state["walk_blocked"] = {"round": r, "findings": [list(f) for f in findings if f not in walk]}
                    raise Stop(f"{WALK_STOP} in round {r} of {rounds} ({walk[0].text}), and a failing walk blocks the "
                               f"pull request. The person's `{cli.NAME} walked {b.name} pass` overrides it, and "
                               f"`{cli.NAME} batch --resume --name {b.name}` then opens the pull request")
                return finish(b, r, rounds, findings)
            fix_round(b, r, [f for f in findings if not (still and f.source == "walk")] + round_notes(b))
    except Refused as stop:
        # never `stopped:`, which tells the lead to make a card of the cause and resume: a refusal stopped nothing
        print(f"colony batch {b.name}: --resume refused: {stop}\nReports: {b.reports}, as they were")
        return 1
    except (Stop, OSError) as stop:
        b.state["running"] = {}
        try:
            commit_reports(b, f"stopped: {stop}")
        except Stop as also:
            print(f"colony batch {b.name}: the reports could not be committed: {also}")
        print(f"colony batch {b.name} stopped: {stop}\nReports: {b.reports}. Go on with it, once its cause is fixed: "
              f"`colony batch --resume --name {b.name}` with the same cards")
        return 1
    finally:
        with b.lock:
            if b.state["running"]:
                b.state["running"] = {}
                b.save()
    return 1


def stop_on_signal(b: Batch) -> Callable[[], None]:
    """Make Ctrl-C and SIGTERM, and Ctrl-Break on Windows, stop the batch: each agent, check and rerun runs in its own
    process group, so the terminal's Ctrl-C never reaches them. The handler stops every group the batch has running
    (b.procs), clears the running steps in state.json and marks the batch stopped, so `colony batch --resume` goes on
    with it, then exits at once, 130 on Ctrl-C, 143 on SIGTERM and 149 on Ctrl-Break, without waiting on the threads
    that watch them. Ctrl-Break on Windows ended the batch with its agents left running. Python lets no handler of
    SIGBREAK run while the main thread waits, as on an agent, so a Ctrl-Break comes in as SIGINT, the one signal that
    wakes it, and the handler names the key that came (portable.on_ctrl_break). Returns what puts the handlers it
    replaced back."""
    came: list[int] = []  # SIGBREAK, once a Ctrl-Break came in as SIGINT

    def stop(signum, frame) -> None:
        signum = came[0] if came else signum
        if b.starting:  # this thread is inside b.spawn, which raises the signal again once its program counts
            b.deferred = signum
            return
        with b.lock:
            b.stopping = True
            running = list(b.procs)
        portable.stop_groups(running)
        with b.lock:
            b.state.update(running={}, result=f"stopped: by {signal.Signals(signum).name}")
            b.save()
        print(f"\ncolony batch {b.name}: stopped by {signal.Signals(signum).name}, with the {len(running)} processes it "
              f"had running. Reports: {b.reports}", flush=True)
        sys.stderr.flush()
        os._exit(128 + signum)

    def on_break() -> None:
        came.append(signal.SIGBREAK)
        signal.raise_signal(signal.SIGINT)

    signums = [signal.SIGINT, signal.SIGTERM] + ([signal.SIGBREAK] if portable.WINDOWS else [])
    replaced = {signum: signal.signal(signum, stop) for signum in signums}  # spawn raises a deferred SIGBREAK
    break_off = portable.on_ctrl_break(on_break)

    def restore() -> None:
        break_off()
        for signum, handler in replaced.items():
            signal.signal(signum, handler)

    return restore


def tiny_or_batch(config: dict, args):
    """`colony batch --tiny`'s args as they stand when its one card is a TINY card (cards.tiny_reasons), else the
    args of the ordinary batch for it, after a line that says why it falls back."""
    import argparse

    from colony import cards, wait

    if not getattr(args, "tiny", False) or not getattr(args, "card", None) or len(args.card) != 1:
        return args
    number, sep, ref = args.card[0].partition("=")
    ref = ref if sep else number  # cardless work names its branch alone
    root = _root(config, args)
    _git(root, "fetch", "origin", check=False)
    try:
        found = cards.cardless_card(config, ref.strip()) if cards.is_cardless(number.strip()) else json.loads(
            wait.gh("issue", "view", number.strip("# "), "--repo", config["project"]["repo"], "--json", "body") or "{}")
        reasons = cards.tiny_reasons(config, found.get("body") or "", ref.strip(), root)
    except (cli.ColonyError, ValueError, OSError) as e:
        reasons = [f"its card or branch could not be read: {e}"]
    if not reasons:
        return args
    print(f"colony batch: #{number.strip('# ')} is no TINY card ({'; '.join(reasons)}), so it takes the ordinary batch",
          flush=True)
    return argparse.Namespace(**{**vars(args), "tiny": False})


def run_batch(config: dict, args) -> int:
    """Run `colony batch`: the rounds for the cards (run_rounds), or in hack mode with no cards the demo review
    (review_demo), then `colony tidy` (tidy_at_end). Ctrl-C stops every agent the batch has running (stop_on_signal).
    `--tiny` takes a TINY card's fast path, or falls back to the ordinary batch (tiny_or_batch)."""
    b = Batch.from_args(config, tiny_or_batch(config, args))
    if b.dry:
        print(demo_plan(b) if b.demo else plan(b))
        return 0
    if b.resume and not b.wt.exists():
        print(f"colony batch {b.name}: there is no stopped batch {b.name} to go on with at {b.wt}; run it without "
              "--resume")
        return 1
    if not b.resume and (b.wt.exists() or _git(b.root, "branch", "--list", b.branch)):
        print(f"colony batch {b.name}: {b.branch} or {b.wt} already exists; pick another --name, or go on with a "
              "stopped batch with --resume")
        return 1
    if not b.demo:
        from colony import freeze

        freeze.guard_batch(config, b.root, b.project["base"], b.cards)  # a merge freeze pauses all but named fixes
        refuse_unchecked_cards(b)  # a card whose done line says its fast check failed or ran nothing stays out
    if not b.resume:
        drop_old_fixes(b)
    restore = stop_on_signal(b) if threading.current_thread() is threading.main_thread() else (lambda: None)
    try:
        result = review_demo(b) if b.demo else run_rounds(b)
        tidy_at_end(b)
    finally:
        restore()
    return result


def _find_reports(config: dict, name: str | None, args=None) -> Path | None:
    """Find a batch's reports folder, in its worktree or the repository; without a name, the newest one."""
    tag, worktrees = config["project"]["name"], Path(config["project"]["worktrees"]).expanduser()
    root = _root(config, args)
    if name:
        candidates = [worktrees / f"{tag}-batch-{name}" / REPORTS / name, root / REPORTS / name]
    else:
        candidates = sorted([*worktree_reports(config), *(root / REPORTS).glob("*")],
                            key=lambda p: p.stat().st_mtime, reverse=True)
    return next((p for p in candidates if p.is_dir()), None)


def worktree_reports(config: dict) -> list[Path]:
    """The reports folders in this computer's batch worktrees, `<tag>-batch-*/<REPORTS>/<name>`, sorted; none when
    [project] worktrees is unset."""
    tag, worktrees = config["project"]["name"], config["project"].get("worktrees")
    return [] if not worktrees else sorted(Path(worktrees).expanduser().glob(f"{tag}-batch-*/{REPORTS}/*"))


def clear_stale_running(config: dict) -> list[str]:
    """Clear the running steps in each batch's state.json on this computer whose batch process no longer runs, such
    as one that ended with the session `colony stop` stopped, and mark it stopped, so `colony status` and a trace
    never count its steps as running, and `colony batch --resume` goes on with it. Returns the batches it cleared."""
    from colony import recover

    cleared = []
    for path in [folder / "state.json" for folder in worktree_reports(config)]:
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not state.get("running") or recover.alive(state.get("pid")):
            continue
        state["running"] = {}
        state.setdefault("result", "stopped: its process ended")
        path.write_text(json.dumps(state, indent=2), newline="\n")
        cleared.append(path.parent.name)
    return cleared


def _latest(folder: Path, prefix: str) -> tuple[int, str]:
    """Return the highest round number and text among a folder's `<prefix>-<r>.md` files, or (0, "")."""
    found = [(int(m[1]), p) for p in folder.glob(f"{prefix}-*.md") if (m := re.fullmatch(rf"{prefix}-(\d+)\.md", p.name))]
    if not found:
        return 0, ""
    r, path = max(found)
    return r, path.read_text()


def batch_status(config: dict, args) -> int:
    """Run `colony status`: print the batch's round, last open count and walk, the steps running now, and the minutes so far."""
    folder = _find_reports(config, getattr(args, "name", None), args)
    if folder is None:
        print("colony status: no batch reports found")
        return 1
    state = json.loads((folder / "state.json").read_text()) if (folder / "state.json").exists() else {}
    review_round, review = _latest(folder, "review")
    walk_round_, walk = _latest(folder, "walk")
    open_count = parse_open(review)
    print(f"batch {folder.name}: round {max(state.get('round', 0), review_round)}, "
          f"open {'none yet' if open_count is None else f'{open_count} (round {review_round})'}, "
          f"walk {f'{parse_walk(walk)} (round {walk_round_})' if walk else 'none yet'}")
    running = state.get("running", {})
    print("running: " + (", ".join(f"{step} since {clock}" for step, clock in running.items()) or "nothing"))
    first = (state.get("first_failures") or {}).get(str(state.get("round", 0)))
    if first:
        print(f"checks, round {state.get('round')}: first failure at {first['at']}: {first['line']}")
    if state.get("result"):
        print(f"result: {state['result']}")
    minutes = folder / "minutes.md"
    print(minutes_table(minutes.read_text()) if minutes.exists() else "no minutes yet")
    return 0
