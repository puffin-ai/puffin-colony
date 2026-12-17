"""The self-improving agent: Colony logs each finished task's steps and each of its own bugs, and files issues in its own
repo for the top causes, so a slow or refused path gets fixed instead of repeated.

- **On or off.** The person's profile key `improve.enabled`, asked once at setup with `on` as the default (profile.py).
  With it off, nothing here writes or files anything.
- **Predictions.** A task's time is measured from `colony take` to its `done` line, against a prediction per step
  from similar past tasks in the history (predict.py): `expected`, learned, and `ideal`, at frontier speed with no
  waiting. Every finished task is in the history the next prediction reads, so each one recalibrates them. A card's
  tier is its prediction line's, `predicted: S, …` (S, M or L), and TINY when the card says TINY. Short times read in
  seconds, such as 45 s (cycle.duration_text).
- **The history.** One file per clone, `.colony/improve/history.jsonl` in the main checkout, which the clone's exclude
  file keeps out of commits. Each line is one JSON record: `open` when a helper takes a card, with its prediction,
  `step` for a step Colony timed or an agent logged, `task` when the card is done, with its features, read from the
  card's own branch (card_branch), that branch, its minutes by step and its prediction's, `quality` for what
  happened to a card after its `done` line, `bug`, and `round`.
- **Tokens.** A finished task's record carries its tokens and where they come from, `tokens` and `tokens_how`: the
  one count `colony stats` uses (cycle.card_tokens), the tokens this helper's transcripts on this computer spent from
  `colony take` to its `done` line, "measured", else the card's prediction line's, "predicted", else none. Colony has
  no real per-token price, so it shows tokens and never a cost.
- **Quality.** A finished task's quality joins its time: the review's open count, its fix rounds and a failed walk,
  which `colony batch` adds once its pull request opens (batch.record_quality), and each reopen after its pull
  request merged, and each merged revert of its pull request, which `colony tidy` adds when it finds one
  (tidy.finished_steps, tidy.revert_steps). Each comes later than the task, as a `quality` record for the same card,
  and quality_of joins them to the task they follow; a reopen is recorded at its own time, and a revert at the time
  the pull request it reverts merged. `colony improve`, the status page and the dashboard's Improve panel show it
  beside the task's time (quality_words), all from one report (report).
- **The steps.** open, startup reading, edit, tests, lock waits, review, merge, release and upgrade. `colony lock`
  times its wait as `lock waits`, and a command under a lock named for tests as `tests`; a background check run, such
  as a fast check, its wait and its run the same way (check_ran); `colony improve step` logs any other. What no step
  accounts for counts as `edit`.
- **Bugs.** Each of these counts as a Colony bug, logged with the slowest step of its task: a task past
  `[improve] bug_factor` (1.5) times its prediction, a refused `colony` command that counts (see Refusals), a check
  run again with `--again` on code it passed on, a stuck wait, which the lead's `stale:` line names, a task whose measured tokens pass bug_factor times
  its predicted ones, `costly task: <step>` (task_done), a card with more than one fix round or a failed walk in a
  batch, `quality: fix rounds` and `quality: walk failed`, once per card per batch (judge_quality), and a lead whose
  idle wakes cost more tokens in the last `every_minutes` than its work, `idle wakes: lead` (idle_check), read from
  its own transcripts with the one token count `colony stats` uses, and a helper started afresh more than
  `[improve] restarts` (3) times in a day, `helper restarts`, once a day (helper_restarts).
- **Refusals.** Every refused `colony` command is kept as a `refusal` record, named for its command and reason kind,
  such as `colony post` and `too-long` (reason_kind), with the refusal's message on one line, cut to 200 characters,
  with the text the agent tried to send, in any shape, and any secret taken out. Most refusals are a rule doing its
  job, so one counts as a Colony bug, `refused: colony post: too-long`, only when a session meets the same refusal 3
  times in an hour (its message failed to teach), or at once when its kind says Colony itself got in the way:
  `other`, a refusal no pattern names, and `rate-limited`. GitHub being down is never Colony's bug (suspected).
- **Rounds.** After each batch, and in the lead's wait once `[improve] every_minutes` (60) passed while bugs came in,
  the improver groups the bugs since the last round by cause key (cause_key: a slow task stuck on a refused command
  counts as that refusal) and proposes its `[improve] top` (3) causes to the person (propose): a `gate` decision in
  this computer's decision ledger, which `colony decisions` and the lead's briefing list, and which each round adds
  to while it waits. The orchestrator gets one line, such as "3 Colony bugs this hour: top cause slow task: lock
  waits (2); D7 asks the person to file them in puffin-ai/puffin-colony: ...; overhead lock waits 4 min a task", the
  step whose expected time is furthest above its ideal over the last tasks; with no orchestrator alive, the lead that
  ran the round gets it. Nothing goes to GitHub or the backlog before the person's yes, which the lead records with
  `colony answer D7 yes`. Then the next round or wait files it (file_approved): one issue per cause in `[improve]
  repo` (Colony's own), or a comment on the oldest open one for the same key, found by listing the open issues
  (issue_for), so a cause never gets a second open issue; `colony improve dedupe` closes any such duplicate. The issue
  holds causes, counts, sizes and minutes only: never a card title, a path, a command's output or the project's name.
  Only a yes that says card also makes a size S card for the top cause in the project's backlog, `Colony fix:
  <cause>`, for the live lead whose folders hold `.colony/bin/` (else the round's lead), through `tidy.new_card`,
  `card new`'s own path, so the open-card limit and duplicate check hold; an open card with that title gets a comment
  instead. A no files nothing, and the history keeps every bug. `colony improve` shows each cause's trend against the
  round before and the release before.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from colony import cli, portable, wait

STEPS = ("open", "startup reading", "edit", "tests", "lock waits", "waiting", "review", "merge", "release", "upgrade")
DEFAULTS = {"similar": 10, "bug_factor": 1.5, "every_minutes": 60, "top": 3, "restarts": 3,
            "repo": "puffin-ai/puffin-colony"}
HISTORY = Path(cli.DIR) / "improve" / "history.jsonl"
TITLE = "improve: "  # each issue's title: `improve: <cause>`
CARD_TITLE = "Colony fix: "  # each round's card for its top cause, in the project's repo: `Colony fix: <cause>`
COLONY_FOLDER = f"{cli.DIR}/bin/"  # Colony's own folder in a host repo, the round card's Folders: line
TINY = re.compile(r"\bTINY\b")
QUALITY = ("review_open", "fix_rounds", "walk_failed", "reopened_at", "reverted_at")  # the fields a `quality` record may carry
AFTER_MERGE = {"reopened_at": "reopened", "reverted_at": "reverted"}  # what happened after merge, by its count


def settings(config: dict) -> dict:
    """[improve] over its defaults, checked: similar, top and restarts whole numbers above 0, bug_factor above 1,
    every_minutes above 0, and repo as owner/name."""
    table = config.get("improve") or {}
    if not isinstance(table, dict):
        raise cli.ColonyError("[improve] is a table, such as bug_factor = 1.5")
    for key in table:
        if key not in DEFAULTS:
            raise cli.ColonyError(f"[improve] has no key {key!r}: its keys are {', '.join(DEFAULTS)}")
    found = {**DEFAULTS, **table}
    for key in ("similar", "top", "restarts"):
        if isinstance(found[key], bool) or not isinstance(found[key], int):
            raise cli.ColonyError(f"[improve] {key} is a whole number above 0")
    for key, low in (("similar", 0), ("bug_factor", 1), ("every_minutes", 0), ("top", 0), ("restarts", 0)):
        value = found[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= low:
            raise cli.ColonyError(f"[improve] {key} is a number above {low}")
    if not isinstance(found["repo"], str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", found["repo"]):
        raise cli.ColonyError("[improve] repo is owner/name, such as puffin-ai/puffin-colony")
    return found


def enabled(config: dict) -> bool:
    """Whether the person's profile has self-improvement on, `improve.enabled`, on by default. A profile that can't be
    read counts as on, the default."""
    from colony import profile

    try:
        return profile.load(config=config).value("improve.enabled", "on") != "off"
    except (cli.ColonyError, OSError, ValueError):
        return True


def tier_of(text: str) -> str:
    """A card's tier from its text: TINY when it says so, else its prediction line's S, M or L, else S."""
    from colony import cycle, predict

    if TINY.search(text or ""):
        return "TINY"
    found = cycle.prediction_of(text or "")
    return found.size if found and found.size in predict.TIERS else "S"


# The history file


def history_path() -> Path:
    """The clone's history file, in its main checkout, kept out of commits by the clone's exclude file."""
    from colony import folders

    root = folders.main_checkout() or cli.repo_root()
    try:
        folders.exclude(f"/{HISTORY.parent.as_posix()}/")
    except (cli.ColonyError, OSError):
        pass  # outside a clone the file is still written
    return Path(root) / HISTORY


def read(path: Path | None = None) -> list[dict]:
    """Every record the history holds, oldest first; a broken line is skipped."""
    path = path or history_path()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("kind"), str):
            records.append(record)
    return records


def append(record: dict, path: Path | None = None, unless=None) -> dict | None:
    """Add one record, stamped now unless it has a time, under the history's lock. With `unless`, a check of the
    records, the history is read again under the lock and nothing is added, None returned, when the check holds: the
    watchdog and a lead's wait run the same checks, so each read before the other wrote, and card 3981's running bug
    was logged twice 0.15 s apart."""
    path = path or history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": time.time(), **record}
    with open(path.with_suffix(".lock"), "a") as handle, portable.lock(handle):
        if unless is not None and unless(read(path)):
            return None
        with open(path, "a", encoding="utf-8") as out:
            out.write(json.dumps(record, sort_keys=True) + "\n")
    return record


def session() -> str:
    return os.environ.get(wait.LEAD_ENV, "") or os.environ.get(cli.SESSION_ENV, "")


def open_task(records: list[dict], who: str = "", card: int | None = None) -> dict | None:
    """The newest `open` record of this session, or of this card, with no `task` record after it."""
    done: set[int] = set()
    for record in reversed(records):
        if record["kind"] == "task":
            done.add(record.get("card"))
        elif record["kind"] == "open" and record.get("card") not in done:
            if (card is not None and record.get("card") == card) or (card is None and record.get("session") == who):
                return record
    return None


def steps_of(records: list[dict], opened: dict) -> dict[str, float]:
    """The minutes by step logged for a task since it opened."""
    found: dict[str, float] = {}
    for record in records:
        if record["kind"] == "step" and record.get("card") == opened.get("card") and \
                float(record.get("at", 0)) >= float(opened.get("at", 0)):
            found[record["step"]] = found.get(record["step"], 0.0) + float(record.get("minutes", 0))
    return found


def slowest(steps: dict[str, float]) -> str:
    return max(steps, key=lambda step: steps[step]) if steps else ""


def tasks_of(records: list[dict]) -> list[dict]:
    return [r for r in records if r["kind"] == "task"]


def forecast_for(config: dict, features: dict, fallback: float | None, records: list[dict]):
    """The prediction for a task with these features, from the finished tasks in the history."""
    from colony import predict

    return predict.forecast(tasks_of(records), features, int(settings(config)["similar"]), fallback)


# What other commands call: each never raises, and does nothing with improve.enabled off


def quietly(work):
    """Run one logging step; a failure says so on stderr and never stops the command that called it."""
    def run(config: dict, *args, **kwargs):
        try:
            if config and enabled(config):
                return work(config, *args, **kwargs)
        except Exception as e:  # a logging step never stops the command that called it, whatever went wrong
            print(f"{cli.NAME}: self-improve logged nothing: {e}", file=sys.stderr)
        return None
    run.__doc__ = work.__doc__
    return run


@quietly
def task_open(config: dict, card: int, text: str = "", now: float | None = None) -> dict:
    """`colony take`'s part: the task opens now, with its card's features and its prediction from similar past
    tasks: expected and ideal minutes by step."""
    from colony import cards, cycle, predict

    tier = tier_of(text)
    features = predict.features(tier, cards.planned_paths(text or ""), text=text or "")
    own = cycle.prediction_of(text or "")
    found = forecast_for(config, features, own.minutes if own else None, read())
    basis = f"from {found.similar} similar past task{'s' if found.similar != 1 else ''}" if found.similar else \
        "from the card's own prediction, with no similar past task yet"
    print(f"Self-improve expects #{card} to take {cycle.duration_text(found.total)} {basis}; at frontier speed "
          f"{cycle.duration_text(found.ideal_total)}.")
    return append({"kind": "open", "card": int(card), "tier": tier, "features": features, "expected": found.expected,
                   "ideal": found.ideal, "similar": found.similar, "session": session(),
                   "helper": os.environ.get(cli.SESSION_ENV, "").lower(),
                   "predicted_tokens": own.tokens if own else None, "at": time.time() if now is None else now})


@quietly
def task_again(config: dict, card: int, helper: str, now: float | None = None) -> dict | None:
    """A lead's `start:` line on a card whose task a done line closed, such as a review's fixes: the card runs again
    from now, so its wait since that done line is no batch's (waiting_check), and the helper's next done line closes
    the round. It opens again as the card's last `open` said, only when the line goes to `helper`, the helper that
    record names: a start line to another session on the card, such as a reviewer's, leaves the card's wait as it was
    (pr402-review.md). A card that runs already, or that no `colony take` opened, is left as it is too."""
    records = read()
    newest = next((r for r in reversed(records) if r["kind"] in ("task", "open") and r.get("card") == card), None)
    opened = next((r for r in reversed(records) if r["kind"] == "open" and r.get("card") == card), None)
    if newest is None or newest["kind"] != "task" or opened is None or \
            not helper or helper.lower() != str(opened.get("helper") or "").lower():
        return None
    return append({**opened, "at": time.time() if now is None else now})


def expected_total(opened: dict) -> float:
    """A task's expected minutes, from its open record: its prediction by step, else an agent's edit time for its
    tier."""
    from colony import predict

    expected = opened.get("expected") or {"edit": predict.agent_edit(opened.get("tier", "S"))}
    return float(sum(expected.values()))


def late_while_running(records: list[dict], opened: dict) -> bool:
    """Whether the task `opened` was already logged as a bug while it ran (running_check), so its done counts it no
    second time."""
    return any(r["kind"] == "bug" and r.get("running") and r.get("card") == opened.get("card")
               and r.get("opened") == opened.get("at") for r in records)


@quietly
def step(config: dict, name: str, minutes: float, card: int | None = None, now: float | None = None) -> dict | None:
    """Log minutes spent on one step of a task: the card's, else this session's open task's. With no task open it logs
    nothing."""
    if name not in STEPS:
        raise cli.ColonyError(f"{name!r} is not a step: the steps are {', '.join(STEPS)}")
    opened = open_task(read(), session(), card)
    if opened is None:
        return None
    return append({"kind": "step", "card": opened["card"], "step": name, "minutes": round(float(minutes), 2),
                   "at": time.time() if now is None else now})


@quietly
def waited(config: dict, who: str, since: float, end: float) -> dict | None:
    """A wait `who` declared (watch.WAITS: `colony intent waiting` or `holding`) that just ended: its minutes since
    `who`'s running task opened, as that task's `waiting` step. task_done counts what no step accounts for as `edit`,
    so without it, a helper held on purpose for hours was logged as `slow task: edit`. Nothing with no task open."""
    who = who.lower()
    opened = next((o for o in reversed(open_tasks(read(), end))
                   if who in (str(o.get("helper") or "").lower(), str(o.get("session") or "").lower())), None)
    if opened is None or (minutes := (end - max(since, float(opened["at"]))) / 60) <= 0:
        return None
    return append({"kind": "step", "card": opened["card"], "step": "waiting", "minutes": round(minutes, 2), "at": end})


@quietly
def check_ran(config: dict, helper: str, asked: float, started: float, ended: float) -> list[dict]:
    """A check run that just ended in the background (checks.runner), such as a builder's fast check: its wait from
    `asked` for room and its locks' slots, as `helper`'s running task's `lock waits` step, and its run from `started`,
    as its `tests` step, each counted from no earlier than the task opened. task_done counts what no step accounts for
    as `edit`, so without it, a task's fast checks were logged as `slow task: edit` (puffin-colony#439). Nothing with
    no task of `helper`'s open."""
    helper = helper.lower()
    opened = next((o for o in reversed(open_tasks(read(), ended)) if str(o.get("helper") or "").lower() == helper),
                  None)
    if not helper or opened is None:
        return []
    logged = []
    for name, begin, end in (("lock waits", asked, started), ("tests", started, ended)):
        seconds = end - max(begin, float(opened["at"]))
        if seconds >= 1:
            logged.append(append({"kind": "step", "card": opened["card"], "step": name,
                                  "minutes": round(seconds / 60, 2), "at": ended}))
    return logged


def task_tokens(config: dict, opened: dict, now: float) -> tuple[float | None, str]:
    """A task's tokens from `colony take` to now, by the one count `colony stats` uses (cycle.card_tokens): measured
    in its helper's transcripts on this computer, else its card's predicted tokens, else (None, "none"). Transcripts
    that can't be read count as none measured."""
    from datetime import datetime, timezone

    from colony import cycle

    predicted = opened.get("predicted_tokens")
    try:
        return cycle.card_tokens(config, str(opened.get("helper") or ""),
                                 datetime.fromtimestamp(float(opened["at"]), timezone.utc),
                                 datetime.fromtimestamp(now, timezone.utc), predicted)
    except (cli.ColonyError, OSError, ValueError):
        return (float(predicted), "predicted") if predicted else (None, "none")


def tokens_words(task: dict) -> str:
    """A task's tokens in words, such as "1.5M measured" or "2.0M predicted", or "none recorded"."""
    from colony import cycle

    tokens, how = task.get("tokens"), task.get("tokens_how")
    return f"{cycle.tokens_text(tokens)} {how}" if tokens is not None and how in ("measured", "predicted") \
        else "none recorded"


def card_branch(opened: dict) -> str | None:
    """The branch a done task's diff is read from, so a done line posted from another folder, such as the main
    checkout, still measures the card's own work. The card's branch is its helper's `<helper>/<card>`, or one with a
    suffix, such as `<helper>/<card>-revert`. It is HEAD when the folder has one checked out, else the newest of them
    on this repo's origin, else "" when this repo has none, as for a review or a fix whose work lives in another repo.
    None when there is no helper or git can't tell, so the folder's HEAD is read as before."""
    from colony import cards

    helper = str(opened.get("helper") or os.environ.get(cli.SESSION_ENV, "")).lower()
    if not helper or opened.get("card") is None:
        return None
    own = f"{helper}/{opened['card']}"
    try:
        here = cards._git(Path.cwd(), "rev-parse", "--abbrev-ref", "HEAD").strip()
        if here == own or here.startswith(f"{own}-"):
            return "HEAD"
        pushed = cards._git(Path.cwd(), "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)",
                            f"refs/remotes/origin/{own}", f"refs/remotes/origin/{own}-*").split()
    except (cli.ColonyError, OSError):
        return None
    return pushed[0] if pushed else ""


@quietly
def task_done(config: dict, card: int | None, now: float | None = None) -> dict | None:
    """A helper's `done` line's part: the task ends now. Its minutes by step land in the history, what no step
    accounts for as `edit`, with its features as its own branch's diff gives them (card_branch), wherever the line is
    posted from, and that branch, so the next prediction counts it and waiting_check knows a card with none here; a
    task past bug_factor times its expected time is a bug, with its slowest step; and so is one whose measured tokens
    pass bug_factor times its card's predicted tokens, `costly task`. A task with no predicted tokens, or only
    predicted ones, is never costly: nothing was measured to judge."""
    from colony import cycle, predict

    now = time.time() if now is None else now
    records = read()
    opened = open_task(records, session(), card)
    if opened is None:
        return None
    minutes = max(0.0, (now - float(opened["at"])) / 60)
    steps = steps_of(records, opened)
    steps["edit"] = steps.get("edit", 0.0) + max(0.0, minutes - sum(steps.values()))
    steps = {name: round(value, 3) for name, value in steps.items() if value > 0 or name == "edit"}
    tier, features = opened.get("tier", "S"), dict(opened.get("features") or {})
    branch = card_branch(opened)
    base = f"origin/{config['project'].get('base', 'main')}"
    # what the branch really changed; an empty diff, such as the posting folder's own HEAD for a fix whose work lives
    # in another repo, keeps the card's planned features, else the task is filed with no area and no files, and a
    # later card like it is predicted from unlike tasks (puffin-colony#310)
    if branch != "" and (diff := predict.changed(base, head=branch or "HEAD")) and diff[0]:
        planned_screen = bool(features.get("screen"))
        features = predict.features(tier, *diff)
        features["screen"] = features["screen"] or planned_screen  # a card that said screen keeps it
    expected = opened.get("expected") or {"edit": predict.agent_edit(tier)}
    total = sum(expected.values())
    tokens, how = task_tokens(config, opened, now)
    task = append({"kind": "task", "card": opened["card"], "tier": tier, "features": features, "expected": expected,
                   **({} if branch is None else {"branch": branch}),
                   "ideal": opened.get("ideal") or {}, "minutes": round(minutes, 3), "steps": steps,
                   "slowest": slowest(steps), "tokens": tokens, "tokens_how": how, "at": now})
    if minutes > settings(config)["bug_factor"] * total and not late_while_running(records, opened):
        top = task["slowest"]
        append({"kind": "bug", "cause": f"slow task: {top}", "card": opened["card"], "slowest": top,
                "what": f"a {tier} task took {cycle.duration_text(minutes)} against its expected "
                        f"{cycle.duration_text(total)}, {cycle.duration_text(steps[top])} of it on {top}", "at": now})
    predicted = opened.get("predicted_tokens")
    if how == "measured" and predicted and tokens > settings(config)["bug_factor"] * float(predicted):
        top = task["slowest"]
        append({"kind": "bug", "cause": f"costly task: {top}", "card": opened["card"], "slowest": top,
                "tokens": tokens, "predicted_tokens": predicted,
                "what": f"a {tier} task spent {cycle.tokens_text(tokens)} tokens against its predicted "
                        f"{cycle.tokens_text(float(predicted))}, its slowest step {top}", "at": now})
    return task


@quietly
def bug(config: dict, cause: str, what: str = "", card: int | None = None, slowest_step: str = "",
        now: float | None = None, **more: str) -> dict:
    """Log one Colony bug by its cause, with the slowest step of the task it happened in: the one given, else that
    task's slowest so far, else none. `more` adds fields, such as a refusal's command, reason and line (refused)."""
    records = read()
    opened = open_task(records, session(), card)
    if not slowest_step and opened is not None:
        slowest_step = slowest(steps_of(records, opened))
    record = {"kind": "bug", "cause": cause, "what": what, "slowest": slowest_step,
              "card": card if card is not None else (opened or {}).get("card"), **more,
              "at": time.time() if now is None else now}
    if (found := repeat_of(records, record)) is not None:  # a bug an earlier card fixed: say so, and why it is back
        from colony import folders

        root = Path(folders.main_checkout() or cli.repo_root())
        record.update({"repeat_of": found.get("card"), "fix": found.get("commit"),
                       "repeat": why_back(root, config.get("project", {}).get("base", "main"), found,
                                          str(more.get("file") or ""))})
    return append(record)


# A bug that comes back


def match_key(record: dict) -> tuple[str, str, str]:
    """What makes two bugs one bug: the cause key (cause_key), the failing check and its message. The file stays out,
    so a bug back in a file its fix never touched still matches, and its answer says the fix was too small."""
    return bug_key(record), str(record.get("check") or ""), " ".join(str(record.get("message") or "").split())


@quietly
def fixed(config: dict, cause: str, card: int, commit: str, check: str = "", message: str = "",
          now: float | None = None) -> dict | None:
    """Record that card `card` fixed this cause with `commit`, so the same bug later reads as a repeat (repeat_of)."""
    return append({"kind": "fix", "cause": cause, "check": check, "message": message, "card": int(card),
                   "commit": commit, "at": time.time() if now is None else now})


def repeat_of(records: list[dict], record: dict) -> dict | None:
    """The newest fix recorded before this bug for the same bug (match_key), or None for a new bug."""
    key, at = match_key(record), float(record.get("at") or time.time())
    fixes = [r for r in records if r.get("kind") == "fix" and match_key(r) == key and float(r.get("at", 0)) <= at]
    return max(fixes, key=lambda r: float(r.get("at", 0)), default=None)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def fix_lines(root: Path, commit: str) -> dict[str, list[str]]:
    """The lines a fix commit added, by file, blank ones left out."""
    added: dict[str, list[str]] = {}
    path = ""
    for line in _git(root, "show", "--format=", "-U0", "--no-color", commit).stdout.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and path and line[1:].strip():
            added.setdefault(path, []).append(line[1:])
    return added


def why_back(root: Path, base: str, fix: dict, file: str = "") -> list[str]:
    """The answer block for a repeat: whether the earlier fix landed on origin/<base>, and if it did, why the bug came
    back, with its evidence. Broken by a later change: a line the fix added is gone from the base, and the newest
    later commit that took it out is named. Wrong root cause: every line of the fix is still there and the bug is back
    in a file the fix changed. Too small: every line is still there and the bug is back in a file the fix never
    touched."""
    card, commit, ref = fix.get("card"), str(fix.get("commit") or ""), f"origin/{base}"
    head = f"Repeat: this bug came back after card #{card}'s fix {commit[:10]}."
    if _git(root, "merge-base", "--is-ancestor", commit, ref).returncode != 0:
        return [head, f"Did the fix land: no, {ref} doesn't hold {commit[:10]}, so the bug was never fixed there."]
    added = fix_lines(root, commit)
    for path, lines in added.items():
        now = set(_git(root, "show", f"{ref}:{path}").stdout.splitlines())
        for line in lines:
            if line in now:
                continue
            later = _git(root, "log", "--format=%h %s", "-S", line, f"{commit}..{ref}", "--", path).stdout
            by = later.splitlines()[0] if later.strip() else "a later change"
            return [head, f"Did the fix land: yes, on {ref}.",
                    f"Why it came back: broken by a later change: {by} took `{line.strip()}` out of {path}."]
    files = ", ".join(sorted(added)) or "no file"
    if not file or file in added:
        return [head, f"Did the fix land: yes, on {ref}.",
                f"Why it came back: wrong root cause: every line of the fix is still on {ref}, and the same failure "
                f"came back in {file or files}, which the fix changed."]
    return [head, f"Did the fix land: yes, on {ref}.",
            f"Why it came back: too small: every line of the fix is still on {ref}, but it changed only {files}, "
            f"and the failure came back in {file}."]


@quietly
def quality(config: dict, card: int, now: float | None = None, **fields) -> dict | None:
    """Add to a card's quality as it happens, in one `quality` record: `review_open`, the review's open count,
    `fix_rounds`, `walk_failed`, `reopened_at`, the time of a reopen after its pull request merged, or `reverted_at`,
    the time a revert of that pull request merged. A reopen is recorded at its own time, not at the time tidy found
    it, and a revert at `now`, which tidy.revert_steps sets to the time the reverted pull request merged, so each joins
    the task done before it (quality_of). One already recorded at that time is not recorded again, so every tidy can
    look for it."""
    from colony import cycle

    unknown = sorted(set(fields) - set(QUALITY))
    if unknown:
        raise cli.ColonyError(f"{', '.join(unknown)} is no quality field: they are {', '.join(QUALITY)}")
    key = next((name for name in AFTER_MERGE if fields.get(name)), "")
    if key and any(r["kind"] == "quality" and r.get("card") == int(card) and r.get(key) == fields[key]
                   for r in read()):
        return None
    if now is None:
        now = cycle.moment(fields[key]).timestamp() if key else time.time()
    return append({"kind": "quality", "card": int(card), **fields, "at": now})


QUALITY_BUGS = (("quality: fix rounds", lambda found: int(found.get("fix_rounds") or 0) > 1,
                 lambda found: f"a fixer worked on the card in {int(found['fix_rounds'])} rounds of one batch"),
                ("quality: walk failed", lambda found: bool(found.get("walk_failed")),
                 lambda found: "a walk failed on the card in its batch"))


@quietly
def judge_quality(config: dict, card: int, batch: str, found: dict, now: float | None = None) -> list[dict]:
    """`colony batch`'s part, beside its quality (batch.record_quality): a card a fixer worked on in more than one
    round is a bug, `quality: fix rounds`, and one a walk failed on is too, `quality: walk failed`, each with the
    slowest step of the card's newest task. Each is logged once per card per batch, so a resumed batch that records
    its quality again adds none."""
    records = read()
    task = next((r for r in reversed(records) if r["kind"] == "task" and r.get("card") == int(card)), None)
    top = (task or {}).get("slowest", "")
    logged = []
    for cause, judged, what in QUALITY_BUGS:
        if not judged(found):
            continue
        record = {"kind": "bug", "cause": cause, "card": int(card), "batch": batch, "slowest": top,
                  "what": what(found), "at": time.time() if now is None else now}
        if (added := append(record, unless=lambda rs, c=cause: any(
                r["kind"] == "bug" and r.get("cause") == c and r.get("card") == int(card) and r.get("batch") == batch
                for r in rs))) is not None:
            logged.append(added)
    return logged


def quality_of(records: list[dict], task: dict) -> dict:
    """A finished task's quality: the `quality` records for its card from its `done` line up to the card's next
    task, the newest review_open, fix_rounds and walk_failed, `reopened`, how many distinct reopens, and `reverted`,
    how many distinct reverts."""
    card, start = task.get("card"), float(task.get("at", 0))
    later = [float(r.get("at", 0)) for r in records if r["kind"] == "task" and r.get("card") == card
             and float(r.get("at", 0)) > start]
    end = min(later, default=float("inf"))
    found: dict = {}
    after: dict[str, set] = {name: set() for name in AFTER_MERGE}
    for record in records:
        if record["kind"] != "quality" or record.get("card") != card or not start <= float(record.get("at", 0)) < end:
            continue
        found.update({key: record[key] for key in ("review_open", "fix_rounds", "walk_failed") if key in record})
        for name, seen in after.items():
            if record.get(name):
                seen.add(record[name])
    found.update({AFTER_MERGE[name]: len(seen) for name, seen in after.items() if seen})
    return found


def card_quality(records: list[dict], card: int) -> dict | None:
    """The quality of the card's newest finished task, or None when the history holds no finished task for it."""
    tasks = [r for r in records if r["kind"] == "task" and r.get("card") == card]
    return quality_of(records, tasks[-1]) if tasks else None


def quality_words(found: dict | None) -> str:
    """A task's quality in words, such as "2 open in review, 1 fix round, walk failed, reopened, reverted", or "not
    batched yet" when nothing is recorded for it."""
    if not found:
        return "not batched yet"
    words = []
    if "review_open" in found:
        words.append(f"{found['review_open']} open in review")
    if "fix_rounds" in found:
        n = int(found["fix_rounds"])
        words.append("no fix round" if not n else f"{n} fix round{'s' if n != 1 else ''}")
    if found.get("walk_failed"):
        words.append("walk failed")
    for word in AFTER_MERGE.values():
        if n := int(found.get(word) or 0):
            words.append(word if n == 1 else f"{word} {n} times")
    return ", ".join(words) or "not batched yet"


TESTS_LOCK = re.compile(r"test", re.IGNORECASE)


@contextmanager
def timed(config: dict, lock: str, asked: float):
    """`colony lock`'s part, entered once the lock is held: the minutes since `asked` are `lock waits`, and the run
    under a lock named for tests, such as colony-tests, is `tests`. Both go on this session's open task."""
    held = time.time()
    try:
        yield
    finally:
        if held - asked >= 1:
            step(config, "lock waits", (held - asked) / 60)
        if TESTS_LOCK.search(lock):
            step(config, "tests", (time.time() - held) / 60)


# Why a command was refused, by the first pattern its message matches: the kinds a round groups refusals by.
REASONS = (
    ("secret", re.compile(r"never carries a secret|holds a secret's shape")),
    ("too-long", re.compile(r"(at most|under) \d+ characters")),
    ("empty", re.compile(r"\bempty\b|^say what you are|^a report is one line of progress")),
    ("local-path", re.compile(r"is a path on this computer|reaches sessions on other computers, where")),
    ("no-session", re.compile(r"is not set: this is not a|^set \w+ to this session's name")),
    ("unknown-name", re.compile(r"needs another session's name|takes a session's name|no session (named|called)|"
                                r"unknown (name|session|helper)|no such (session|helper|lead)|names no login|"
                                r"is not @<login>|no live or registered session is named|is the window title|"
                                r"no live host named", re.I)),
    ("not-your-card", re.compile(r"outside (your|its|the) lead|outside [\w.-]+'s folders|, which [\w.-]+ holds:|"
                                 r"not your card|another lead's|names no folders", re.I)),
    ("wrong-kind", re.compile(r"starts with .*, and this one starts")),
    ("unsized", re.compile(r"has no size, so nobody can judge")),
    ("no-room", re.compile(r"no account has room for one more helper|runs its most helpers, \d+, and no live host has "
                           r"room")),
    ("waiting", re.compile(r"waits for #\d+.*not landed|plan hasn't started yet")),
    ("frozen", re.compile(r"\bis paused: .*A fix gets through once it is named")),
    ("unchecked", re.compile(r"fast check (failed|did not run), as its done line says")),
    ("not-for-you", re.compile(r"\bis for (a )?(leads?|helpers?|builders?)\b")),
    ("turned-off", re.compile(r"is off in \w+ mode")),
    ("rate-limited", re.compile(r"rate-limited, retry after|\bretry after \d+ s\b|GitHub's rate limit")),
    ("github-down", wait.GH_DOWN),  # GitHub's own failure, never a usage mistake
    ("attach", re.compile(r"is public, so anyone could read .*--public|can't be attached|\bis not a file\b|"
                                r"\bis not an image file\b")),
    ("usage", re.compile(r"\bneeds\b|\btakes\b|\busage\b", re.I)),
)
LINE_MAX = 200  # characters of a refusal's first line the history keeps
QUOTED_MIN = 16  # characters in a row the line shares with the attempted text, from which they count as quoted


def reason_kind(message: str) -> str:
    """The kind of a refusal's message, such as too-long or empty (REASONS), else other."""
    return next((kind for kind, pattern in REASONS if pattern.search(message)), "other")


def without_attempt(line: str, attempted: list[str]) -> str:
    """The line with each run of QUOTED_MIN characters or more that the attempted text also holds, such as the start
    of a too-long sentence the refusal quotes, as <text>, each quoted piece of it of any length, such as the first
    word a wrong-kind line quotes, as '<text>', and anything that looks like a secret as <secret>. The line and the
    text are matched with their whitespace collapsed, and the text also as repr() escapes it, so a quote of a
    sentence with a double space, a tab or a newline matches too; the line is logged collapsed."""
    from colony import transport

    whole = " ".join(attempted)
    shapes = [shape for a in [*attempted, whole] if a for shape in (a, repr(a)[1:-1])]
    texts = {" ".join(shape.split()) for shape in shapes}
    line = " ".join(line.split())
    line = re.sub(r"""(?<!\w)(['"])(.+?)\1(?!\w)""",  # a quote, never the apostrophe of a word such as lead's
                  lambda m: f"{m[1]}<text>{m[1]}" if any(m[2] in t for t in texts) else m[0], line)
    texts = [t for t in texts if len(t) >= QUOTED_MIN]
    out, i = [], 0
    while i < len(line):
        end = next((j for j in range(len(line), i + QUOTED_MIN - 1, -1) if any(line[i:j] in t for t in texts)), 0)
        if end:
            out.append("<text>")
            i = end
        else:
            out.append(line[i])
            i += 1
    return transport.SECRET.sub("<secret>", "".join(out))


# Which refusals count as Colony bugs. A refusal is the rule doing its job, a guard or a check that stopped a
# mistake, unless its kind says Colony itself got in the way: those count at once. A rule's refusal counts only when
# one session meets it REPEATS times in REPEAT_MINUTES for the same command and reason, since its message then
# failed to teach and the session works around it. GitHub's own failure is never Colony's. Every refusal is kept in
# the history as a `refusal` record either way.
IN_THE_WAY = frozenset({"other", "rate-limited"})  # Colony failed in a way it never named, or spent GitHub's budget
NOT_COLONYS = frozenset({"github-down"})  # GitHub's own failure
REPEATS = 3
REPEAT_MINUTES = 60


def suspected(records: list[dict], refusal: dict) -> bool:
    """Whether a refusal just logged counts as a Colony bug: at once for a kind in IN_THE_WAY, never for one in
    NOT_COLONYS, and for any other, a rule's, once its session met it REPEATS times in REPEAT_MINUTES for the same
    command and reason, once a window."""
    kind = refusal["reason"]
    if kind in NOT_COLONYS or kind in IN_THE_WAY:
        return kind in IN_THE_WAY
    since = float(refusal["at"]) - REPEAT_MINUTES * 60

    def same(r: dict) -> bool:
        return all(r.get(key) == refusal[key] for key in ("session", "command", "reason")) and \
            float(r.get("at", 0)) >= since
    return sum(1 for r in records if r["kind"] == "refusal" and same(r)) >= REPEATS and \
        not any(r["kind"] == "bug" and same(r) for r in records)


@quietly
def refused(config: dict, command: str | None, message: str = "", attempted: list[str] | None = None) -> dict | None:
    """A `colony` command refused: a `refusal` record named for the command and its reason kind (reason_kind), with
    the refusal's message on one line, cut to LINE_MAX characters, and a Colony bug as well when it counts as one
    (suspected). The line never holds the text the agent tried to send, `attempted`, its command line's arguments
    (without_attempt), nor a secret. The whole message is cleaned before the cut, since a quote of a text with a
    newline in it spans lines, and a cut first left part of it. The bug, or None."""
    name = f"{cli.NAME} {command or '(no command)'}"
    kind = reason_kind(message)
    line = without_attempt(message, list(attempted or []))[:LINE_MAX]
    who = session().lower()
    opened = open_task(read(), session())
    record = append({"kind": "refusal", "command": name, "reason": kind, "line": line, "session": who,
                     "card": (opened or {}).get("card")})
    records = read()
    if not suspected(records, record):
        return None
    times = sum(1 for r in records if r["kind"] == "refusal" and r.get("session") == who and r.get("command") == name
                and r.get("reason") == kind and float(r.get("at", 0)) >= float(record["at"]) - REPEAT_MINUTES * 60)
    said = f"`{cli.NAME} {command or ''}` refused: {kind}" + (f", {times} times in {REPEAT_MINUTES} min"
                                                              if kind not in IN_THE_WAY else "")
    return bug(config, f"refused: {name}: {kind}", said, command=name, reason=kind, line=line, session=who)


# Tasks running late: a card past bug_factor times its prediction is a bug while it runs, not only once it is done


RUNNING_HOURS = 48  # an open task older than this is history, not a card running now, so no old record floods a round


def open_tasks(records: list[dict], now: float) -> list[dict]:
    """Each card's newest `open` record with no `task` record after it, opened in the last RUNNING_HOURS: the tasks
    that run now, oldest first."""
    seen: set = set()
    found = []
    for record in reversed(records):
        if record["kind"] in ("task", "open") and record.get("card") not in seen:
            seen.add(record.get("card"))
            if record["kind"] == "open" and now - float(record.get("at", 0)) < RUNNING_HOURS * 3600:
                found.append(record)
    return found[::-1]


def done_tasks(records: list[dict], now: float) -> list[tuple[dict, dict]]:
    """Each card whose newest `open` or `task` record is a `task`, finished in the last RUNNING_HOURS, with the `open`
    record it ended: the cards done-posted since, oldest first. A card opened again runs, and is open_tasks'."""
    seen: set = set()
    found = []
    for i in range(len(records) - 1, -1, -1):
        record = records[i]
        if record["kind"] in ("task", "open") and record.get("card") not in seen:
            seen.add(record.get("card"))
            if record["kind"] == "task" and now - float(record.get("at", 0)) < RUNNING_HOURS * 3600:
                opened = next((r for r in reversed(records[:i]) if r["kind"] == "open"
                               and r.get("card") == record.get("card")), {})
                found.append((record, opened))
    return found[::-1]


REVIEW_MINUTES = 10  # the board's In review cards are read at most this often, as the watchdog checks each pass
_review: dict = {"at": None, "cards": None}


def in_review(config: dict, now: float) -> set | None:
    """The numbers of the board's open In review cards: done-posted and not yet merged, since a merge moves a card to
    Done. None when the board is off or can't be read, so no card counts as waiting on a guess. Read at most every
    REVIEW_MINUTES, from the board's items alone, through gh's shared read copy (wait.gh): never each card's issue,
    which the progress survey reads and this needs none of."""
    from colony import board

    at = _review["at"]
    if at is not None and 0 <= now - at < REVIEW_MINUTES * 60:
        return _review["cards"]
    cards = None
    if config.get("features", {}).get("board", True):
        try:
            found = board.find_board(config)
            cards = None if found is None else {
                item["number"] for item in board.items(found) if item.get("state") in (None, "", "OPEN")
                and board.field_value(item, "Status") == "In review"}
        except (cli.ColonyError, OSError, ValueError, KeyError):
            cards = None
    _review.update(at=now, cards=cards)
    return cards


def batch_step(config: dict, card) -> str:
    """Where a done-posted card waits, from the state of the newest batch on this computer that holds it: `no batch
    started`, `batch running`, `batch failed` (stopped, or its process ended), `batch reviewed only`, or `waiting for
    the person's merge`, since a batch's result is `done` or `N findings open` once its pull request is open."""
    from colony import batch, recover

    states = []
    for path in [folder / "state.json" for folder in batch.worktree_reports(config)]:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(state, dict) and str(card) in {str(held) for held in state.get("cards") or {}}:
                states.append((path.stat().st_mtime, state))
        except (OSError, ValueError):
            continue
    if not states:
        return "no batch started"
    state = max(states, key=lambda found: found[0])[1]
    result = str(state.get("result") or "")
    if result.startswith("done") or re.fullmatch(r"\d+ findings? open", result):
        return "waiting for the person's merge"
    if result.startswith("reviewed"):
        return "batch reviewed only"
    if result or not recover.alive(state.get("pid")):
        return "batch failed"
    return "batch running"


def lock_waiting(helper: str) -> bool:
    """Whether `helper` waits in line for a named lock on this computer (capacity.lock_queue)."""
    from colony import capacity

    return any(str(ticket.get("session") or "").lower() == helper
               for name in capacity.lock_names() for ticket in capacity.lock_queue(name))


def stuck_step(config: dict, records: list[dict], opened: dict, now: float, alive: list | None = None) -> str:
    """The step a running task is stuck in, from what Colony knows, first match first: no lead alive, no helper alive
    (from `alive`, the live sessions, when they could be read), a lock wait, a wait its helper declared (for a batch,
    or another), a refused command since it opened, else the step furthest past its own prediction, where `edit` is the
    time no step accounts for. Words alone, never a name, a path or a message, since the cause goes in an issue."""
    from colony import watch

    lead, helper = str(opened.get("session") or "").lower(), str(opened.get("helper") or "").lower()
    if alive is not None:
        names = {str(s.name).lower() for s in alive}
        if lead and lead not in names:
            return "no lead alive"
        if helper and helper not in names:
            return "no helper alive"
    if helper and lock_waiting(helper):
        return "lock wait"
    intent = watch.read_intent(config["project"]["name"], helper) if helper else {}
    if intent.get("intent") in watch.WAITS:
        return "waiting for a batch" if re.search(r"\bbatch\b", str(intent.get("why") or ""), re.I) else \
            f"{intent['intent']} on purpose"
    since = float(opened.get("at", 0))
    refusals = [r for r in records if r["kind"] == "refusal" and r.get("card") == opened.get("card")
                and float(r.get("at", 0)) >= since and r.get("reason") not in NOT_COLONYS]
    if refusals:
        return f"refused command: {refusals[-1].get('command') or cli.NAME}: {refusals[-1]['reason']}"
    steps = steps_of(records, opened)
    steps["edit"] = steps.get("edit", 0.0) + max(0.0, (now - since) / 60 - sum(steps.values()))
    expected = opened.get("expected") or {}
    over = {name: taken - float(expected.get(name, 0)) for name, taken in steps.items()}
    worst = max(over, key=lambda name: over[name])
    return f"{worst} past its prediction"


def running_check(config: dict, now: float | None = None, alive: list | None = None) -> list[str]:
    """The watchdog's part, so it runs with every session stopped, and the lead's wait's (lead_check): each task that
    runs past `[improve] bug_factor` times its prediction is logged as a Colony bug now, once per task, named for the
    step it is stuck in (stuck_step), so a card that never finishes is still a bug; task_done counts it no second time.
    A card done-posted and not merged past it since its done line is one too (waiting_check). Each bug's line goes to
    the live orchestrator, else back to the caller. The live sessions are read only when a task is late. It never
    raises, and does nothing with improve off. With no task opened or done in the last RUNNING_HOURS in this clone's
    history it reads nothing more, so the watchdog's timer makes no GitHub call for it."""
    from colony import cycle

    now = time.time() if now is None else now
    try:
        records = read()
        if not open_tasks(records, now) and not done_tasks(records, now) or not enabled(config):
            return []
        factor = float(settings(config)["bug_factor"])
        late = [(opened, expected_total(opened)) for opened in open_tasks(records, now)
                if not late_while_running(records, opened)]
        late = [(opened, total) for opened, total in late if (now - float(opened.get("at", now))) / 60 > factor * total]
        lines = waiting_check(config, records, now, factor)
        if late and alive is None:
            alive = live_sessions(config)
        for opened, total in late:
            minutes = (now - float(opened["at"])) / 60
            stuck = stuck_step(config, records, opened, now, alive)
            if append({"kind": "bug", "cause": f"slow task, running: {stuck}", "card": opened.get("card"),
                       "slowest": stuck, "running": True, "opened": opened.get("at"),
                       "what": f"a {opened.get('tier', 'S')} task still running at {cycle.duration_text(minutes)} "
                               f"against its expected {cycle.duration_text(total)}, stuck on {stuck}", "at": now},
                      unless=lambda fresh, opened=opened: late_while_running(fresh, opened)) is None:
                continue  # another process logged it since this one read the history
            who = f" ({opened['helper']})" if opened.get("helper") else ""
            lines.append(f"#{opened.get('card')}{who} runs past {factor:g} times its prediction, "
                         f"{cycle.duration_text(minutes)} against {cycle.duration_text(total)}: stuck on {stuck}")
        if lines and (to := orchestrator(config)):
            from colony import folders

            for line in lines:
                folders.tell(config, to, line, session() or cli.NAME)
            return []
        return lines
    except Exception as e:  # a logging step never stops the watchdog or the wait that called it
        print(f"{cli.NAME}: self-improve's running check did not run: {e}", file=sys.stderr)
        return []


def nothing_to_merge(task: dict) -> bool:
    """Whether a done task has no branch in this repo, as its done line found it (card_branch): a review, or a fix
    whose work lives in another repo, such as Colony's own. No batch here merges it, so its wait is no step of this
    repo's. An empty diff in the folder the line was posted from is no proof, so a task with no `branch`, recorded
    before this or when git couldn't tell, still counts."""
    return task.get("branch") == ""


def lead_of(opened: dict) -> str:
    """The lead that opened a task, lowercased, from its `open` record's session, or "" when it names none."""
    return str(opened.get("session") or "").lower()


def waiting_check(config: dict, records: list[dict], now: float, factor: float) -> list[str]:
    """running_check's part for a card done-posted and not yet merged, still In review on the board, past `factor`
    times its prediction since its done line: logged as a Colony bug once per done line, named for where its batch
    stands (batch_step), so a card no batch ever picks up is a bug too. A card with nothing to merge here
    (nothing_to_merge) waits on no batch, and is skipped. Its lines. The board is read only when such a card is due.

    The playbook has a lead batch every 3 to 5 done cards, so a done card no batch holds yet waits for its lead's
    other cards, not stuck: while the lead that opened it has a card still running (open_tasks) it is no bug, and
    after that its wait counts from that lead's newest done line, the moment its batch could start (#411).

    A card whose batch still runs is no bug yet: a batch takes its rounds, reviews and walks, which a card's own
    build time says nothing of. The card is judged once the batch ends, by how it ended
    (#351)."""
    from colony import cycle

    logged = {(r.get("card"), r.get("done")) for r in records if r["kind"] == "bug" and r.get("done") is not None}
    done = done_tasks(records, now)
    building = {lead_of(opened) for opened in open_tasks(records, now)} - {""}
    last_done: dict[str, float] = {}
    for task, opened in done:
        last_done[lead_of(opened)] = max(last_done.get(lead_of(opened), 0.0), float(task["at"]))
    due = [(task, opened, sum((task.get("expected") or {}).values())) for task, opened in done
           if (task.get("card"), task.get("at")) not in logged and not nothing_to_merge(task)]
    due = [(task, opened, total) for task, opened, total in due if (now - float(task["at"])) / 60 > factor * total]
    if not due or not (review := in_review(config, now)):
        return []
    lines = []
    for task, opened, total in due:
        if task.get("card") not in review:
            continue
        minutes = (now - float(task["at"])) / 60
        stuck = batch_step(config, task.get("card"))
        if stuck == "batch running":
            continue  # judged once its batch ends
        if stuck == "no batch started" and (lead := lead_of(opened)):
            if lead in building or (now - last_done.get(lead, 0.0)) / 60 <= factor * total:
                continue  # its batch waits for the lead's other cards, as the playbook says
        append({"kind": "bug", "cause": f"slow task, after done: {stuck}", "card": task.get("card"),
                "slowest": stuck, "done": task.get("at"),
                "what": f"a {task.get('tier', 'S')} task done-posted {cycle.duration_text(minutes)} ago and not "
                        f"merged, against its expected {cycle.duration_text(total)}, stuck on {stuck}", "at": now})
        who = f" ({opened['helper']})" if opened.get("helper") else ""
        lines.append(f"#{task.get('card')}{who} waits past {factor:g} times its prediction since its done line, "
                     f"{cycle.duration_text(minutes)} against {cycle.duration_text(total)}: stuck on {stuck}")
    return lines


def live_sessions(config: dict) -> list | None:
    """The live leads and helpers on every computer, or None when they can't be read, so no step is guessed from
    them. GitHub unread counts as unread: presence.everyone then lists only this computer's leads, with a note, and
    every helper would look gone. So does a rate limit this computer waits out: its status edits wait with it, so
    the statuses go stale while their sessions live, and read as `no lead alive` (#453)."""
    from colony import presence

    try:
        if wait.limited_for():
            return None
        alive, _, note = presence.everyone(config)
        return None if note else list(alive)
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return None


# Rounds: group the bugs, file an issue per top cause, and send one line


def since_round(records: list[dict]) -> list[dict]:
    """The bugs logged since the last round."""
    last = max((float(r.get("at", 0)) for r in records if r["kind"] == "round"), default=0.0)
    return [r for r in records if r["kind"] == "bug" and float(r.get("at", 0)) > last]


def issue_body(cause: str, bugs: list[dict], label: str, tasks: dict | None = None) -> str:
    """An issue's text: the cause, how many times, each bug's size and minutes and slowest step, and the tokens of
    each task its bugs came from (tokens_words), from `tasks`, each card's newest finished task. No card title or
    number, path, output or project name, since Colony's repo may be public and the project's may not."""
    steps = Counter(b.get("slowest") or "none" for b in bugs)
    found = [tasks[card] for card in dict.fromkeys(b.get("card") for b in bugs) if card in (tasks or {})]
    reasons = Counter(b["reason"] for b in bugs if b.get("reason"))
    lines = [f"Colony's self-improving agent logged {len(bugs)} bug{'s' if len(bugs) != 1 else ''} with the cause "
             f"`{cause}` {label}.", "", "Slowest steps: " + ", ".join(f"{step} ({n})" for step, n in steps.most_common())
             + ".", ""]
    if reasons:  # a refusal's reason kind, never its line, which may name a path on this computer
        lines[-1:-1] = ["Refused because: " + ", ".join(f"{kind} ({n})" for kind, n in reasons.most_common()) + "."]
    if found:
        lines[-1:-1] = ["Tokens per task: " + ", ".join(tokens_words(t) for t in found) + "."]
    if repeats := sum(1 for b in bugs if b.get("repeat")):  # the why, with its card and file, goes on the card only
        lines[-1:-1] = [f"Repeats: {repeats} came back after an earlier fix; the project's card says why."]
    lines += [f"- {short(b.get('what')) or cause}" for b in bugs[:20]]
    lines += ["", "A lead's helper builds the fix, opened through `colony helpers`. Filed by `colony improve round`."]
    return "\n".join(lines)


def short(text) -> str:
    from colony import watch

    return watch.short_text(text, 200)


# One open issue per cause


KINDS = frozenset([kind for kind, _ in REASONS] + ["other"])  # a refusal's reason kinds (reason_kind)
STUCK_ON_REFUSAL = re.compile(r"^slow task(?:, [^:]+)?: refused command: (.+)$")  # stuck_step's refusal, in a cause
ISSUES_LISTED = 1000  # open issues on [improve] repo read at most, to find each cause's


def cause_key(cause) -> str:
    """A cause's one key, so the same cause under several texts groups and files as one: its words with their
    whitespace collapsed, and a slow task stuck on a refused command (stuck_step), such as `slow task, running:
    refused command: colony report: too-long`, as that refusal, `refused: colony report: too-long`."""
    text = " ".join(str(cause or "").split()) or "unknown"
    found = STUCK_ON_REFUSAL.match(text)
    return f"refused: {found[1]}" if found else text


def bug_key(record: dict) -> str:
    """A bug's cause key (cause_key)."""
    return cause_key(record.get("cause"))


def refusal_parts(key: str) -> tuple[str, str] | None:
    """A refusal key's command and reason kind, such as ("colony report", "too-long"), with a reason outside REASONS
    as "other", since reason_kind gives every such reason that kind, and "" for the reason of one written before
    refusals carried it, such as `refused: colony report`, whose command holds no ": "; None for any other cause."""
    if not key.startswith("refused: "):
        return None
    rest = key[len("refused: "):]
    command, cut, kind = rest.rpartition(": ")
    if not cut:
        return rest, ""
    return command, kind if kind in KINDS else "other"


def improve_issues(repo: str) -> list[dict]:
    """The open `improve: <cause>` issues on `repo`, oldest first, each {"number", "key"}. Listed, never searched,
    since the code host's search lags a just-made issue and matched one text of a cause only."""
    listed = json.loads(wait.gh("issue", "list", "--repo", repo, "--state", "open", "--json", "number,title",
                                "--limit", str(ISSUES_LISTED)) or "[]")
    return sorted(({"number": int(item["number"]), "key": cause_key(str(item["title"])[len(TITLE):])}
                   for item in listed if str(item.get("title") or "").startswith(TITLE)), key=lambda i: i["number"])


def homes(issues: list[dict]):
    """The key each cause's issue is kept under, as a function of the key: the key itself, a refusal's as its command
    and reason kind (refusal_parts), except a refusal whose command has an open issue from before refusals carried a
    reason, such as `refused: colony report`, which holds every reason of that command, so its issues by reason are
    its duplicates."""
    legacy = {parts[0] for i in issues if (parts := refusal_parts(i["key"])) and not parts[1]}

    def home(key: str) -> str:
        parts = refusal_parts(key)
        if not parts:
            return key
        return f"refused: {parts[0]}" if parts[0] in legacy else f"refused: {parts[0]}: {parts[1]}"
    return home


def issue_for(key: str, issues: list[dict]) -> int | None:
    """The open issue that holds this cause key, among those kept under its home (homes): the oldest one titled with
    the home itself, so a command's issue from before refusals carried a reason holds every reason even when an issue
    by one reason is older, else the oldest; None when none is open."""
    home = homes(issues)
    under = [i for i in issues if home(i["key"]) == home(key)]
    held = [i for i in under if i["key"] == home(key)] or under
    return held[0]["number"] if held else None


def file_issue(config: dict, cause: str, bugs: list[dict], label: str, tasks: dict | None = None,
               issues: list[dict] | None = None) -> int:
    """The open issue for this cause's key in [improve] repo (issue_for), with these bugs added as a comment, or a new
    one titled `improve: <key>`, so a cause never gets a second open issue. `issues` is the open improve issues a round
    listed once (improve_issues), else they are listed now; a new issue joins it, so a later cause sees it."""
    repo, key = settings(config)["repo"], cause_key(cause)
    body = issue_body(key, bugs, label, tasks)
    issues = improve_issues(repo) if issues is None else issues
    found = issue_for(key, issues)
    if found is not None:
        wait.gh("issue", "comment", str(found), "--repo", repo, "--body", body)
        return found
    url = wait.gh("issue", "create", "--repo", repo, "--title", f"{TITLE}{key}", "--body", body)
    number = int(url.strip().rstrip("/").rsplit("/", 1)[-1])
    issues.append({"number": number, "key": key})
    return number


def dedupe(config: dict, dry_run: bool = False) -> list[str]:
    """Close each open improve issue on [improve] repo that another, older one holds the same cause for (issue_for),
    as a duplicate of that oldest one, with a link, and copy none of its comments. A line per issue, said as done or,
    with `dry_run`, as it would be."""
    repo = settings(config)["repo"]
    issues = improve_issues(repo)
    lines = []
    for issue in issues:
        keep = issue_for(issue["key"], issues)
        if keep is None or keep == issue["number"]:
            continue
        if not dry_run:
            wait.gh("issue", "close", str(issue["number"]), "--repo", repo, "--reason", "not planned", "--comment",
                    f"Duplicate of #{keep}: the same cause, `{issue['key']}`, is tracked there. Closed by "
                    f"`{cli.NAME} improve dedupe`.")
        lines.append(f"{'Would close' if dry_run else 'Closed'} #{issue['number']} ({issue['key']}) as a duplicate of "
                     f"#{keep}.")
    return lines


def cause_stats(bugs: list[dict], tasks: dict) -> dict[str, dict]:
    """Each cause's bugs this round, with the minutes and tokens a task of the finished tasks its bugs came from, from
    `tasks`, each card's newest finished task: {cause: {"count", "minutes", "tokens"}}, None where no task says."""
    found: dict[str, dict] = {}
    for cause, n in Counter(bug_key(b) for b in bugs).most_common():
        cards = dict.fromkeys(b.get("card") for b in bugs if bug_key(b) == cause)
        mine = [tasks[card] for card in cards if card in tasks]
        minutes = [float(t["minutes"]) for t in mine if isinstance(t.get("minutes"), (int, float))]
        tokens = [float(t["tokens"]) for t in mine if isinstance(t.get("tokens"), (int, float))]
        found[cause] = {"count": n, "minutes": round(sum(minutes) / len(minutes), 3) if minutes else None,
                        "tokens": round(sum(tokens) / len(tokens)) if tokens else None}
    return found


def colony_lead(config: dict) -> str:
    """The lead a round's card is for: the live lead whose folders hold Colony's own (COLONY_FOLDER), else the lead
    running the round, else none."""
    from colony import presence

    try:
        alive, _, _ = presence.everyone(config)
    except (cli.ColonyError, OSError, ValueError):
        alive = []
    names = sorted(s.name for s in alive if s.kind == "lead" and not cli.orchestrator_named(s.name)
                   and presence.inside(COLONY_FOLDER, s.folders or []))
    me = session().lower()
    return names[0] if names else (me if me and not cli.orchestrator_named(me) else "")


def card_body(config: dict, cause: str, stats: dict, issue: int, label: str,
              repeats: list[list[str]] | None = None) -> str:
    """A round's card: its Folders: line, its Repo: line, Colony's own repo, so `colony take` checks it by its folders
    and never by the Colony files a lead adds on a Files: line (folders.take_refusal), the cause, its counts and the issue's link. Like the issue, it names no card
    title or output. Each repeat's block (why_back) follows the cause, since the card stays in the project's repo."""
    from colony import cycle

    repo = settings(config)["repo"]
    per = [f"{cycle.duration_text(stats['minutes'])}" if stats.get("minutes") is not None else "",
           f"{cycle.tokens_text(stats['tokens'])} tokens" if stats.get("tokens") is not None else ""]
    per = [p for p in per if p]
    return "\n".join([
        f"Folders: {COLONY_FOLDER}", f"Repo: {repo}", "",
        f"Colony's self-improve round {label} found `{cause}` {stats['count']} time{'s' if stats['count'] != 1 else ''}, "
        "its top cause" + (f", at {' and '.join(per)} a task" if per else "") + ".", "",
        *[line for block in dict.fromkeys(map(tuple, repeats or [])) for line in (*block, "")],
        f"Issue: https://github.com/{repo}/issues/{issue}", "",
        f"Fix the cause where it lives, in Colony's own repo, {repo}, and close the issue there.", "",
        "Done when:",
        "1. The cause is fixed where it lives, and the issue closes.",
        "2. A regression test covers it, and fails without the fix."])


def file_card(config: dict, cause: str, stats: dict, issue: int, label: str,
              repeats: list[list[str]] | None = None) -> str:
    """Make the card for a round's top cause for the Colony lead, by `colony card new`'s path (tidy.new_card), or add
    the round to the open card for the same cause: `CARD_TITLE<cause>`. Returns what happened in words, such as
    "card #12" or "added to card #12", or why there is no card, such as the lead's open-card limit."""
    from colony import tidy

    repo, title = config["project"]["repo"], f"{CARD_TITLE}{cause}"
    body = card_body(config, cause, stats, issue, label, repeats)
    try:
        issues = tidy.open_issues(repo, bodies=True)
        same = sorted(i["number"] for i in issues if i.get("title") == title)
        if same:
            wait.gh("issue", "comment", str(same[-1]), "--repo", repo, "--body", body)
            return f"added to card #{same[-1]}"
        lead = colony_lead(config)
        if not lead:
            return "no card: no lead to make it for"
        try:  # another cause's card counts against the lead's limit, and is no duplicate of this one (kin)
            number, _ = tidy.new_card(config, title, body, "S", lead, f"Fix Colony's top cause this round: {cause}",
                                      issues=issues, kin=CARD_TITLE)
        except tidy.Duplicate as e:  # an open card names this already: add to it, as make_card says
            wait.gh("issue", "comment", str(e.number), "--repo", repo, "--body", body)
            return f"added to card #{e.number}"
        return f"card #{number} for {lead}"
    except (cli.ColonyError, OSError, ValueError, KeyError) as e:
        from colony import watch

        return f"no card: {watch.short_text(str(e), 90)}"  # such as the lead's open-card limit


def round_line(bugs: list[dict], top: list[tuple[str, int]], proposal: str, repo: str, label: str,
               overhead: dict[str, float] | None = None) -> str:
    """The one line for the orchestrator: the round's top causes, the decision that proposes filing them (propose),
    and the step with the most overhead, expected above ideal."""
    from colony import cycle

    first, count = top[0]
    more = "; ".join(f"{cause} ({n})" for cause, n in top[1:])
    worst = next(iter(overhead or {}), "")
    return (f"{len(bugs)} Colony bug{'s' if len(bugs) != 1 else ''} {label}: top cause {first} ({count})"
            + (f"; then {more}" if more else "") + f"; {proposal} asks the person to file them in {repo}: "
            f"`{cli.NAME} answer {proposal} yes` files them, a yes that says card adds a Colony fix card"
            + (f"; overhead {worst} {cycle.duration_text(overhead[worst])} a task" if worst else ""))


def overhead(config: dict, records: list[dict]) -> dict[str, float]:
    """Colony's overhead by step, expected above ideal, over the last `similar` finished tasks, largest first."""
    from colony import predict

    return predict.gaps(tasks_of(records)[-int(settings(config)["similar"]):])


def orchestrator(config: dict) -> str:
    """The live orchestrator who hears the round's line: none when this session is one, or none is alive."""
    from colony import presence

    me = session().lower()
    if cli.orchestrator_named(me):
        return ""
    try:
        alive, _, _ = presence.everyone(config)
    except (cli.ColonyError, OSError, ValueError):
        return ""
    names = sorted(s.name for s in alive if s.kind == "lead" and cli.orchestrator_named(s.name))
    return names[0] if names else ""


PROPOSAL = "improve"  # the decision ledger's field that marks a round's proposal, with its causes and their bugs
CARD_WORD = re.compile(r"\bcards?\b", re.I)  # a yes that asks for the Colony fix card too
KEPT = ("cause", "slowest", "reason", "card", "what", "repeat", "tokens")  # a bug's fields a proposal keeps


def proposal_question(repo: str, causes: dict[str, list]) -> str:
    """A proposal's question: the causes it would file, the most bugs first, each with its count."""
    ranked = sorted(causes.items(), key=lambda pair: -len(pair[1]))
    return (f"Self-improve: file {len(ranked)} cause{'s' if len(ranked) != 1 else ''} of Colony's own bugs as issues "
            f"in {repo}: " + ", ".join(f"{cause} ({len(found)})" for cause, found in ranked) + "?")


def propose(config: dict, label: str, bugs: list[dict], top: list[tuple[str, int]]) -> dict:
    """Put a round's top causes to the person as a `gate` decision in the decision ledger (decisions.py), which
    `colony decisions` and the lead's briefing list, and which is never posted anywhere: one pending proposal at a
    time, which each round adds its causes and bugs to. Nothing is filed before the person's yes (file_approved).
    Returns the decision."""
    from colony import decisions

    repo = settings(config)["repo"]
    new = {cause: [{k: b[k] for k in KEPT if b.get(k) is not None} for b in bugs if bug_key(b) == cause]
           for cause, _ in top}

    def edit(held: dict) -> dict:
        item = next((i for i in held["items"] if i.get(PROPOSAL) and i.get("status") == decisions.PENDING), None)
        if item is None:
            item = {"id": f"D{held['next']}", "kind": "gate", "default": "no: keep them in this computer's history",
                    "why": f"Colony's self-improve groups its own bugs by cause. A yes files an issue for each cause "
                           f"in {repo}, Colony's own repo, or adds to the open one; a yes that says card also makes a "
                           "`Colony fix` card for the top cause in this repo's backlog. No files nothing.",
                    "options": [f"yes: file the issues in {repo}", "yes, with a card: and a Colony fix card here",
                                "no"],
                    "status": decisions.PENDING, "verdict": decisions.HOLD, "lead": session() or cli.LEAD,
                    "person": "", "at": time.time(), "issue": None, PROPOSAL: {"label": label, "causes": {}}}
            held["next"] += 1
            held["items"].append(item)
        causes = item[PROPOSAL]["causes"]
        for cause, found in new.items():
            causes.setdefault(cause, []).extend(found)
        item["question"] = proposal_question(repo, causes)
        return dict(item)
    return decisions.change_ledger(config, edit)


def approved_waiting(config: dict) -> bool:
    """Whether a proposal the person said yes to waits to be filed (file_approved), read from the ledger alone."""
    from colony import decisions

    return any(i.get(PROPOSAL) and i.get("status") == decisions.ANSWERED and i.get("yes") is True
               and not i.get("filed") for i in decisions.read_ledger(config)["items"])


def file_approved(config: dict) -> list[str]:
    """File each proposal the person said yes to (propose) that is not filed yet: an issue per cause in [improve]
    repo (file_issue), and, when the yes says card, the Colony fix card for its top cause (file_card). Each proposal
    is claimed under the ledger's lock first, so two rounds never file it twice. A line per proposal filed."""
    from colony import decisions

    if not approved_waiting(config):
        return []

    def claim(held: dict) -> list[dict]:
        ready = [i for i in held["items"] if i.get(PROPOSAL) and i.get("status") == decisions.ANSWERED
                 and i.get("yes") is True and not i.get("filed")]
        for item in ready:
            item["filed"] = {"at": time.time()}
        return [dict(item) for item in ready]
    ready = decisions.change_ledger(config, claim)
    repo, tasks = settings(config)["repo"], {t.get("card"): t for t in tasks_of(read())}
    listed = improve_issues(repo) if ready else []
    lines = []
    for item in ready:
        causes, label = item[PROPOSAL]["causes"], item[PROPOSAL]["label"]
        issues = {cause: file_issue(config, cause, found, label, tasks, listed) for cause, found in causes.items()}
        card = ""
        if CARD_WORD.search(str((item.get("answer") or {}).get("words") or "")):
            first = max(causes, key=lambda cause: len(causes[cause]))
            card = file_card(config, first, cause_stats(causes[first], tasks)[first], issues[first], label,
                             [b["repeat"] for b in causes[first] if b.get("repeat")])

        def done(held: dict, item=item, issues=issues) -> None:
            decisions.find(held, item["id"])["filed"]["issues"] = issues
        decisions.change_ledger(config, done)
        lines.append(f"{item['id']}, the person's yes: filed " + ", ".join(f"{cause} as #{n}" for cause, n in
                                                                          issues.items()) + f" in {repo}"
                     + (f"; {card}" if card else ""))
    return lines


def run_round(config: dict, label: str, now: float | None = None, dry_run: bool = False) -> list[str]:
    """File what the person said yes to (file_approved), then group the bugs since the last round by cause, record
    the round, and propose its top causes to the person (propose), with one line: to the live orchestrator, else back
    as this session's own (deliver). Nothing reaches GitHub or the backlog without the person's yes. [] with nothing
    to say."""
    now = time.time() if now is None else now
    records = read()
    bugs = since_round(records)
    s = settings(config)
    top = Counter(bug_key(b) for b in bugs).most_common(int(s["top"]))
    if dry_run:
        return [f"This would propose filing {len(top)} cause{'s' if len(top) != 1 else ''} in {s['repo']} to the "
                "person, for " + ", ".join(f"{cause} ({n})" for cause, n in top) + ". Nothing ran."] if bugs else []
    lines = file_approved(config)
    if bugs:
        from colony import __version__
        tasks = {t.get("card"): t for t in tasks_of(records)}  # each card's newest finished task
        append({"kind": "round", "label": label, "bugs": len(bugs), "causes": cause_stats(bugs, tasks),
                "version": __version__, "at": now})  # first, so a second lead finds it done
        item = propose(config, label, bugs, top)
        lines.append(round_line(bugs, top, item["id"], s["repo"], label, overhead(config, records)))
    return deliver(config, lines)


def deliver(config: dict, lines: list[str]) -> list[str]:
    """Send a round's lines to the live orchestrator and return [], else return them, as this session's own."""
    from colony import folders

    if lines and (to := orchestrator(config)):
        for line in lines:
            folders.tell(config, to, line, session() or cli.LEAD)
        return []
    return lines


# A lead's idle wakes: turns its `colony wait` woke that did no work


WAKE = re.compile(r"<task-notification>.*?<tool-use-id>([^<\s]+)</tool-use-id>", re.DOTALL)
WORK_TOOLS = frozenset({"Edit", "MultiEdit", "Write", "NotebookEdit"})  # an edit
WORK_COMMAND = re.compile(  # a line, a card, a merge or a batch, and running the helpers, the board or the plan
    r"\b(?:colony\s+(?:--\S+\s+)*(?:post|say|answer|card|idea|merge|land|batch|open|helpers|stop|board|plan|claim"
    r"|borrow|lend)|git\s+(?:merge|commit)|gh\s+pr\s+(?:merge|create))\b")


def text_of(content) -> str:
    """A transcript message's text: a string, or its text blocks joined, tool results left out."""
    if isinstance(content, list):
        return " ".join(block.get("text", "") for block in content if isinstance(block, dict)
                        and block.get("type") == "text")
    return content if isinstance(content, str) else ""


def wake_turns(files: list[Path]) -> list[tuple]:
    """The turns a lead's `colony wait` woke in its main transcripts, each (start, end, worked): from the notice that
    a background `colony wait` ended, matched by its tool use id, to the last entry before the next prompt or notice;
    it worked when it posted a line, made a card, merged, ran a batch, opened, stopped or ran helpers, changed the
    board or the plan, claimed, borrowed or lent paths, committed, opened a pull request or edited a file
    (WORK_COMMAND, WORK_TOOLS). A
    wait run in a stream, `colony wait --follow`, wakes no turn here."""
    from colony import cycle

    turns = []
    for path in files:
        if path.parent.name == "subagents":
            continue
        waits: set[str] = set()
        turn = None
        with path.open(encoding="utf-8", errors="replace") as lines:
            for raw in lines:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or not entry.get("timestamp"):
                    continue
                at, content = cycle.moment(entry["timestamp"]), (entry.get("message") or {}).get("content")
                if entry.get("type") == "user" and (text := text_of(content)):  # a prompt or a notice starts a turn
                    if turn:
                        turns.append(tuple(turn))
                    found = WAKE.search(text)
                    turn = [at, at, False] if found and found[1] in waits else None
                    continue
                for block in content if entry.get("type") == "assistant" and isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    command = str((block.get("input") or {}).get("command") or "")
                    if block.get("name") == "Bash" and re.search(r"\bcolony\s+wait\b", command):
                        waits.add(str(block.get("id")))
                    if turn and (block.get("name") in WORK_TOOLS or WORK_COMMAND.search(command)):
                        turn[2] = True
                if turn:
                    turn[1] = at
        if turn:
            turns.append(tuple(turn))
    return turns


def idle_wakes(config: dict, lead: str, start, end, session_id: str = "", homes=None, root=None) -> tuple[float, float]:
    """A lead's tokens between start and end, as (idle, work): `idle` its wake turns that did no work spent
    (wake_turns), `work` the rest, both by the one count `colony stats` uses (cycle.measure) on the lead's own
    transcripts (cycle.transcripts, by its Claude Code session id). A wait outside a git checkout has no
    transcripts to read, so both are 0: it once said so on stderr at every stale check."""
    from colony import capacity, cycle

    if root is None:
        try:
            root = cycle.main_root()
        except cli.ColonyError:
            return 0.0, 0.0
    homes = homes if homes is not None else \
        list(dict.fromkeys([*cycle.account_homes(config), Path(capacity.session_folder(config)).expanduser()]))
    files = cycle.transcripts(lead, homes, root, start, session_id)
    idle = sum(cycle.measure(files, max(begin, start), min(finish, end)).tokens
               for begin, finish, worked in wake_turns(files) if not worked and finish >= start and begin <= end)
    return float(idle), float(cycle.measure(files, start, end).tokens - idle)


@quietly
def idle_check(config: dict, now: float | None = None, session_id: str | None = None) -> dict | None:
    """The lead's wait's part, once each [improve] every_minutes: a lead whose idle wakes cost more tokens in the last
    window than its work did is a bug, `idle wakes: lead`, with both counts. Each check is kept as an `idle` record,
    so the next waits for the window to pass; one the lead's two waits race to write is kept once."""
    from datetime import datetime, timezone

    from colony import cycle

    lead, now = session(), time.time() if now is None else now
    every = float(settings(config)["every_minutes"]) * 60

    def checked(records: list[dict]) -> bool:
        return any(r["kind"] == "idle" and r.get("lead") == lead and now - float(r.get("at", 0)) < every
                   for r in records)

    session_id = os.environ.get(cli.CLAUDE_SESSION_ENV, "") if session_id is None else session_id
    if not lead or not session_id or checked(read()):  # a lead's transcripts are found by its session id alone
        return None
    idle, work = idle_wakes(config, lead, datetime.fromtimestamp(now - every, timezone.utc),
                            datetime.fromtimestamp(now, timezone.utc), session_id)
    if append({"kind": "idle", "lead": lead, "idle": idle, "work": work, "at": now}, unless=checked) is None \
            or idle <= work:
        return None
    return append({"kind": "bug", "cause": "idle wakes: lead", "lead": lead, "slowest": "waiting", "idle": idle,
                   "work": work, "what": f"a lead's idle wakes spent {cycle.tokens_text(idle)} tokens against "
                                         f"{cycle.tokens_text(work)} on its work in the last "
                                         f"{cycle.duration_text(every / 60)}", "at": now})


@quietly
def helper_restarts(config: dict, helper: str, starts: list[float], now: float | None = None) -> dict | None:
    """A helper's fresh start's part (recover.note_session): a helper started afresh more than [improve] restarts
    times in a day is a bug, `helper restarts`, logged once a day for that helper. Each fresh start rereads the
    playbook and its card, which builder-1 did 4 times on 2026-12-11."""
    from colony import cycle

    now = time.time() if now is None else now
    if len(starts) <= settings(config)["restarts"]:
        return None

    def logged(records: list[dict]) -> bool:
        return any(r["kind"] == "bug" and r.get("cause") == "helper restarts" and r.get("helper") == helper
                   and now - float(r.get("at", 0)) < 24 * 3600 for r in records)

    return append({"kind": "bug", "cause": "helper restarts", "helper": helper, "lead": session(),
                   "slowest": "startup reading", "starts": len(starts),
                   "what": f"{helper} started afresh {len(starts)} times in "
                           f"{cycle.duration_text((now - min(starts)) / 60)}, each rereading its playbook and card",
                   "at": now}, unless=logged)


def hourly(config: dict, now: float | None = None) -> list[str]:
    """The lead's wait's part, with its stale check: the idle wake check (idle_check), then a round once [improve]
    every_minutes passed since the last one and bugs came in, else the filing of what the person said yes to since
    (file_approved). It reads the ledger and the history on this computer alone until there is something to file. It
    never raises."""
    now = time.time() if now is None else now
    try:
        if not enabled(config):
            return []
        idle_check(config, now)
        records = read()
        bugs = since_round(records)
        last = max((float(r.get("at", 0)) for r in records if r["kind"] == "round"),
                   default=min((float(b.get("at", 0)) for b in bugs), default=now))  # the first hour: the first bug's
        if not bugs or now - last < float(settings(config)["every_minutes"]) * 60:
            return deliver(config, file_approved(config))  # a yes is filed at the lead's next wait
        return run_round(config, "this hour", now)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the self-improve round did not run: {e}", file=sys.stderr)
        return []


STALE = re.compile(r"^#(\d+) stale: ")


def lead_check(config: dict, stale: list[str], now: float | None = None) -> list[str]:
    """The lead's wait's part, after each stale check: each `stale:` line is a stuck wait, logged as a Colony bug, and
    the hourly round runs when it is due. It never raises.

    A card running_check already logged as a slow task since it opened is no second bug: that bug names the step it
    is stuck in, such as a wait its helper declared or no lead alive, and stale_hours runs past most predictions, so
    nearly every stale card was counted twice (#298)."""
    try:
        if not enabled(config):
            return []
        records = read() if stale else []
        counted = {opened.get("card") for opened in open_tasks(records, time.time() if now is None else now)
                   if late_while_running(records, opened)}
        for line in stale:
            if (found := STALE.match(line)) and int(found[1]) not in counted:
                bug(config, "stuck wait", "a card in progress showed no update past [cycle] stale_hours",
                    int(found[1]), now=now)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: self-improve logged nothing: {e}", file=sys.stderr)
    return running_check(config, now) + hourly(config, now)


def after_batch(config: dict, name: str) -> list[str]:
    """`colony batch`'s part, once it has run: a round for its bugs. It never raises."""
    try:
        return run_round(config, f"in batch {name}") if enabled(config) else []
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the self-improve round did not run: {e}", file=sys.stderr)
        return []


# The trend: each cause across rounds and releases


def release_stats(rounds: list[dict]) -> dict[str, dict]:
    """Each cause's mean a round over `rounds`, one release's: bugs (0 in a round without it), and minutes and tokens
    a task where a round says them."""
    found: dict[str, dict] = {}
    for cause in dict.fromkeys(c for r in rounds for c in r["causes"]):
        held = [r["causes"].get(cause) or {} for r in rounds]
        minutes = [h["minutes"] for h in held if h.get("minutes") is not None]
        tokens = [h["tokens"] for h in held if h.get("tokens") is not None]
        found[cause] = {"count": sum(h.get("count", 0) for h in held) / len(rounds),
                        "minutes": sum(minutes) / len(minutes) if minutes else None,
                        "tokens": sum(tokens) / len(tokens) if tokens else None}
    return found


def verdict(now: dict | None, then: dict | None) -> str:
    """Whether a cause got better or worse: fewer bugs, minutes and tokens a task is better. "new" when `then` had
    none of it, "same" when nothing moved, "mixed" when some measures got better and some worse."""
    if then is None:
        return "new"
    now = now or {"count": 0}
    moves = set()
    for key in ("count", "minutes", "tokens"):
        a, b = now.get(key), then.get(key)
        if a is not None and b is not None and round(a, 2) != round(b, 2):
            moves.add("better" if a < b else "worse")
    return "same" if not moves else moves.pop() if len(moves) == 1 else "mixed"


def stats_words(stats: dict | None) -> str:
    """A cause's numbers in a round, such as "3 bugs, 12 min and 1.5M tokens a task"."""
    from colony import cycle

    if not stats:
        return "none"
    n = stats.get("count", 0)
    per = ([cycle.duration_text(stats["minutes"])] if stats.get("minutes") is not None else []) + \
        ([f"{cycle.tokens_text(stats['tokens'])} tokens"] if stats.get("tokens") is not None else [])
    return f"{n:g} bug{'s' if n != 1 else ''}" + (f", {' and '.join(per)} a task" if per else "")


@dataclass
class Trend:
    """Each cause of the last round and the one before, against the round before and against the last release, the
    mean a round of the rounds an earlier Colony version ran, so each release is measured against the one before: the
    table `colony improve`, the status page (trend_lines) and the dashboard's Improve panel show."""

    version: str | None
    previous: str | None  # the release before, when its rounds are in the history
    head: list[str]
    rows: list[list[str]]

    def intro(self) -> str:
        return ("Trend by cause: the last round against the round before" + (
            f" and against Colony {self.previous}, the release before {self.version}" if self.previous else "")
            + "; fewer bugs, minutes and tokens a task is better.")


def trend(records: list[dict]) -> Trend | None:
    """The trend by cause (Trend), from the rounds that recorded their causes; None before the first."""
    rounds = [r for r in records if r["kind"] == "round" and isinstance(r.get("causes"), dict)]
    if not rounds:
        return None
    last, before = rounds[-1], (rounds[-2] if len(rounds) > 1 else None)
    version = last.get("version")
    earlier = [r for r in rounds if r.get("version") and r.get("version") != version]
    previous = earlier[-1].get("version") if earlier else None
    release = release_stats([r for r in earlier if r.get("version") == previous]) if previous else None
    causes = list(dict.fromkeys([*last["causes"], *(before or {}).get("causes", {})]))
    head = ["Cause", "Last round", "Round before"] + ([f"Colony {previous}, a round"] if release is not None else [])
    rows = []
    for cause in causes:
        now = last["causes"].get(cause)
        cells = [cause, stats_words(now)]
        if before is not None:
            then = before["causes"].get(cause)
            cells.append(f"{verdict(now, then)}: {stats_words(then)}" if then else "new")
        else:
            cells.append("no round before")
        if release is not None:
            then = release.get(cause)
            cells.append(f"{verdict(now, then)}: {stats_words(then)}" if then else "new" if now else "none")
        rows.append(cells)
    return Trend(version, previous if release is not None else None, head, rows)


def trend_lines(records: list[dict]) -> list[str]:
    """The trend by cause (trend) as the status page's Markdown table; [] before the first round that recorded its
    causes."""
    return trend_lines_of(trend(records))


def trend_lines_of(found: Trend | None) -> list[str]:
    """A Trend as a Markdown table, [] for None."""
    if found is None:
        return []
    return ["", found.intro(), "", "| " + " | ".join(found.head) + " |",
            "| " + " | ".join("---" for _ in found.head) + " |"] + ["| " + " | ".join(row) + " |" for row in found.rows]


# What `colony improve`, the status page and the dashboard's Improve panel show: one report, from the history


ROUNDS_SHOWN = 5  # the newest rounds a report keeps, with the bugs since the last one


@dataclass
class TaskRow:
    """One finished task: its time against its prediction, its quality (quality_of), and the causes of the Colony bugs
    its overrun logged, while it ran or at its done line (overruns), and its tokens in words (tokens_words)."""

    card: int | None
    tier: str
    minutes: float
    expected: float
    ideal: float
    slowest: str
    steps: dict[str, float]
    quality: dict
    bugs: list[str]
    tokens: str = "none recorded"  # tokens_words of its record


@dataclass
class RoundRow:
    """One round's bugs by cause, the most first, each (cause, count); `open` marks the bugs since the last round,
    which no round has grouped yet. The trend across rounds is the report's Trend, not the round's."""

    label: str
    at: float
    bugs: int
    causes: list[tuple[str, int]]
    open: bool = False


@dataclass
class Report:
    """What self-improve shows: the last finished tasks, newest first, the cards running or waiting past their
    prediction now, Colony's overhead by step, the newest rounds, oldest first, and the trend by cause (trend)."""

    factor: float
    tasks: list[TaskRow]
    late: list[dict]
    waiting: list[dict]
    overhead: dict[str, float]
    rounds: list[RoundRow]
    trend: Trend | None = None


def overruns(records: list[dict], task: dict) -> list[str]:
    """The causes of the slow-task bugs logged for this task: from its card's task before it up to its done line, so
    one logged while it ran (running_check) counts as well as one at its done line (task_done), and one logged after
    its done line (waiting_check), which names that done line in its `done` field, whenever it came. A bug with a
    `done` field belongs only to the task it names, never to the card's next task."""
    card, end = task.get("card"), float(task.get("at", 0))
    start = max((float(r.get("at", 0)) for r in records if r["kind"] == "task" and r.get("card") == card
                 and float(r.get("at", 0)) < end), default=float("-inf"))

    def ours(r: dict) -> bool:
        if r.get("done") is not None:
            return float(r["done"]) == end
        return start < float(r.get("at", 0)) <= end
    return [str(r.get("cause")) for r in records if r["kind"] == "bug" and r.get("card") == card
            and str(r.get("cause") or "").startswith("slow task") and ours(r)]


def rounds_of(records: list[dict], top: int, now: float) -> list[RoundRow]:
    """Each round's bugs by cause, the bugs logged after the round before and up to it, as run_round grouped them,
    its top causes; then every cause since the last round. The newest ROUNDS_SHOWN."""
    bugs = [r for r in records if r["kind"] == "bug"]
    rows: list[RoundRow] = []
    start = float("-inf")

    def row(label: str, at: float, end: float, is_open: bool) -> None:
        counts = Counter(bug_key(b) for b in bugs if start < float(b.get("at", 0)) <= end)
        if counts or not is_open:
            rows.append(RoundRow(label, at, sum(counts.values()), counts.most_common(None if is_open else top),
                                 is_open))
    for mark in sorted((r for r in records if r["kind"] == "round"), key=lambda r: float(r.get("at", 0))):
        at = float(mark.get("at", 0))
        row(str(mark.get("label") or ""), at, at, False)
        start = at
    row("since the last round", now, float("inf"), True)
    return rows[-ROUNDS_SHOWN:]


def report(config: dict, now: float, shown: int = 10) -> Report | None:
    """The one report `colony improve`, the status page (page_lines) and the dashboard's Improve panel all show, from
    the history. None with improve off or nothing logged."""
    if not enabled(config):
        return None
    records = read()
    s = settings(config)
    tasks = [r for r in records if r["kind"] == "task"][-shown:]
    running = {(o.get("card"), o.get("at")) for o in open_tasks(records, now)}
    late = [b for b in records if b["kind"] == "bug" and b.get("running") and (b.get("card"), b.get("opened")) in running]
    done = {(task.get("card"), task.get("at")) for task, _ in done_tasks(records, now)}
    waiting = [b for b in records if b["kind"] == "bug" and (b.get("card"), b.get("done")) in done]
    if waiting:  # shown while the board has it In review, and not on a guess when the board can't be read
        review = in_review(config, now) or set()
        waiting = [b for b in waiting if b.get("card") in review]
    rounds, trended = rounds_of(records, int(s["top"]), now), trend(records)
    if not tasks and not rounds and not late and not waiting and trended is None:
        return None
    rows = [TaskRow(t.get("card"), str(t.get("tier") or ""), float(t.get("minutes", 0)),
                    float(sum((t.get("expected") or {}).values())), float(sum((t.get("ideal") or {}).values())),
                    str(t.get("slowest") or ""), dict(t.get("steps") or {}), quality_of(records, t),
                    overruns(records, t), tokens_words(t)) for t in reversed(tasks)]
    return Report(float(s["bug_factor"]), rows, late, waiting, overhead(config, records), rounds,
                  trended)


def stuck_words(bug: dict) -> str:
    """A late or waiting card in words, such as "#41 stuck on review", or "a task stuck on review" with no card."""
    named = f"#{bug['card']}" if bug.get("card") is not None else "a task"
    return f"{named} stuck on {bug.get('slowest')}"


def round_words(row: RoundRow) -> str:
    """A round's causes in words, such as "slow task: edit (3), refused: colony post: too-long (2)"."""
    return ", ".join(f"{cause} ({n})" for cause, n in row.causes)


def page_lines(config: dict, now: float, shown: int = 10) -> list[str]:
    """The status page's section and `colony improve`'s text, from report: the last finished tasks with their quality,
    steps and any Colony bug their overrun logged, the overhead, each round's top causes, and the trend by cause
    (trend_lines). [] with improve off or nothing logged."""
    found = report(config, now, shown)
    if found is None:
        return []
    from colony import cycle

    lines = ["## Colony's own speed", "", "Self-improve is on: each finished task's time and quality against the time "
             "expected from similar past tasks and the ideal at frontier speed; past "
             f"{found.factor:g} times the expected it is a Colony bug, while it runs too. Quality is "
             "the review's open count, the fix rounds, a failed walk and a reopen or revert after merge. Tokens are "
             "measured in the helper's transcripts on this computer, else predicted by its card; Colony has no "
             "per-token price, so no cost is shown.", ""]
    if found.late:
        lines += ["Running past it now: " + "; ".join(stuck_words(b) for b in found.late) + ".", ""]
    if found.waiting:
        lines += ["Waiting past it since done: " + "; ".join(stuck_words(b) for b in found.waiting) + ".", ""]
    if found.tasks:
        lines += ["| Card | Tier | Time | Quality | Tokens | Expected | Ideal | Slowest step | Steps | Colony bug |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for task in found.tasks:
            steps = ", ".join(f"{name} {cycle.duration_text(task.steps[name])}" for name in STEPS if name in task.steps)
            lines.append(f"| #{task.card} | {task.tier} | {cycle.duration_text(task.minutes)} "
                         f"| {quality_words(task.quality)} | {task.tokens} | {cycle.duration_text(task.expected)} | "
                         f"{cycle.duration_text(task.ideal)} | {task.slowest or '-'} | {steps or '-'} | "
                         f"{'; '.join(task.bugs) or '-'} |")
    if found.overhead:
        lines += ["", "Colony's overhead, expected above ideal a task: " + ", ".join(
            f"{step} {cycle.duration_text(minutes)}" for step, minutes in found.overhead.items()) + "."]
    closed = [row for row in found.rounds if not row.open]
    if closed:
        lines += ["", "Rounds, newest last, each with its top causes:"]
        lines += [f"- {row.label or 'a round'}, {time.strftime('%d %b %H:%M', time.localtime(row.at))}: "
                  f"{row.bugs} bug{'s' if row.bugs != 1 else ''}: {round_words(row)}" for row in closed]
    for row in found.rounds:
        if row.open:
            lines += ["", f"Colony bugs since the last round: {round_words(row)}."]
    return lines + trend_lines_of(found.trend)


def status_lines(config: dict, now: float) -> list[str]:
    """The status page's part: page_lines, or [] and a note on stderr when the history can't be read."""
    try:
        return page_lines(config, now)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the status page shows no self-improve section: {e}", file=sys.stderr)
        return []


# colony improve


def show(config: dict, args) -> int:
    """`colony improve`: whether it is on, the last tasks with their quality and steps, and the bugs since the last
    round."""
    if not enabled(config):
        print(f"Self-improve is off (improve.enabled): `{cli.NAME} profile set improve.enabled on` turns it on.")
        return 0
    lines = page_lines(config, time.time())
    print("\n".join(lines[2:]) if lines else f"Self-improve is on, and has logged nothing yet in {HISTORY.as_posix()}.")
    return 0


def step_cmd(config: dict, args) -> int:
    """`colony improve step <step> <minutes> [--card n]`: log a step Colony doesn't time itself."""
    if not enabled(config):
        print("Self-improve is off: nothing was logged.")
        return 0
    if args.step not in STEPS:
        raise cli.ColonyError(f"{args.step!r} is not a step: the steps are {', '.join(STEPS)}")
    logged = step(config, args.step, args.minutes, args.card)
    print(f"Logged {args.minutes:g} min of {args.step} on #{logged['card']}." if logged else
          "No task is open for this session or that card: nothing was logged.")
    return 0


def bug_cmd(config: dict, args) -> int:
    """`colony improve bug <cause> [what]`: log a Colony bug by hand, such as a stuck wait."""
    more = {name: value for name in ("check", "message", "file") if (value := getattr(args, name, ""))}
    logged = bug(config, args.cause, " ".join(args.what), args.card, **more)
    print(f"Logged a Colony bug: {args.cause}." if logged else "Self-improve is off: nothing was logged.")
    for line in (logged or {}).get("repeat") or []:
        print(line)
    return 0


def fixed_cmd(config: dict, args) -> int:
    """`colony improve fixed <cause> <card> <commit>`: record the fix of a cause, so its return reads as a repeat."""
    recorded = fixed(config, args.cause, args.card, args.commit, args.check, args.message)
    print(f"Recorded card #{args.card}'s fix of {args.cause}." if recorded else
          "Self-improve is off: nothing was recorded.")
    return 0


def round_cmd(config: dict, args) -> int:
    """`colony improve round [--dry-run]`: run a round now (run_round)."""
    if not enabled(config):
        print("Self-improve is off: no round ran.")
        return 0
    lines = run_round(config, args.label, dry_run=args.dry_run)
    print("\n".join(lines) if lines else "No Colony bug since the last round, or its line went to the orchestrator.")
    return 0


def dedupe_cmd(config: dict, args) -> int:
    """`colony improve dedupe [--dry-run]`: close each duplicate open improve issue on [improve] repo (dedupe)."""
    lines = dedupe(config, dry_run=args.dry_run)
    print("\n".join(lines) if lines else f"No duplicate open improve issue on {settings(config)['repo']}.")
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `colony improve` and its actions."""
    p = sub.add_parser("improve", help="the self-improving agent: the last tasks' steps and Colony's bugs; log a step "
                                       "or a bug; or run a round that proposes the top causes to the person")
    p.set_defaults(run=show)
    actions = p.add_subparsers(dest="action", metavar="action")
    a = actions.add_parser("step", help="log minutes of one step of a task: " + ", ".join(STEPS))
    a.add_argument("step", help="the step, in quotes when it has a space, such as \"startup reading\"")
    a.add_argument("minutes", type=float, help="how many minutes it took")
    a.add_argument("--card", type=int, help="the card, by default this session's open task")
    a.set_defaults(run=step_cmd)
    a = actions.add_parser("bug", help="log a Colony bug by its cause, such as \"stuck wait\"")
    a.add_argument("cause", help="the cause, a few words that group like bugs")
    a.add_argument("what", nargs="*", help="what happened, without paths or output")
    a.add_argument("--card", type=int, help="the card it happened on")
    a.add_argument("--check", default="", help="the failing check, which a repeat is matched by")
    a.add_argument("--message", default="", help="the check's failure message, which a repeat is matched by")
    a.add_argument("--file", default="", help="the file the failure is in, which the repeat's answer reads")
    a.set_defaults(run=bug_cmd)
    a = actions.add_parser("fixed", help="record the card and commit that fixed a cause, so its return reads as a "
                                         "repeat that says why it came back")
    a.add_argument("cause", help="the cause, as its bugs were logged")
    a.add_argument("card", type=int, help="the card that fixed it")
    a.add_argument("commit", help="the fix's commit")
    a.add_argument("--check", default="", help="the failing check the fix made pass")
    a.add_argument("--message", default="", help="the check's failure message")
    a.set_defaults(run=fixed_cmd)
    a = actions.add_parser("round", help="file what the person said yes to, then group the bugs since the last round "
                                         "by cause and propose the top causes to the person")
    a.add_argument("--label", default="now", help="how the line names the round, such as \"this hour\"")
    a.add_argument("--dry-run", action="store_true", help="say what it would propose, and change nothing")
    a.set_defaults(run=round_cmd)
    a = actions.add_parser("dedupe", help="close each open improve issue whose cause an older open one holds, as its "
                                          "duplicate, with a link")
    a.add_argument("--dry-run", action="store_true", help="say what it would close, and close nothing")
    a.set_defaults(run=dedupe_cmd)
