"""colony build: one plan, one headless builder, checks, a fresh review run by code, fixes by the same builder, and one
pull request, with no model polling anything and nothing passed between sessions through GitHub.

The lead writes the plan, a TOML file with the person's words and the cards (read_plan), and runs `colony build
<plan>` once, as a background command. Code then:

1. makes the branch `<project>/build-<name>` in its own worktree from origin/<base>, and installs there;
2. starts one builder for the whole plan as a headless Claude Code session, on the account the capacity pick gives
   (batch._account), with a brief file (write_brief) and the context cuts for its role (session_flags), and waits for
   the process to end;
3. runs the scoped checks, with the cards' own checks, through the batch's check runner and ledger (run_checks), then
   pushes the branch and opens a draft pull request;
4. starts a fresh reviewer with the request's words, the constraints, the plan and the diff as a file, whose findings
   come back in a fixed schema (REVIEW_SCHEMA). Review is forced for every change, besides the one rule in code that
   exempts it (exemption): no code path and no risk path touched. Risk-flagged work (RISK, risk_flags) gets two
   independent reviewers at once;
5. resumes the same builder session with the findings (fix_round): it fixes each or declines it with a reason, which
   is recorded. Code reruns the checks, and when a finding was blocking, or the fix changed code, the reviewer reads
   only the fix. MAX_ROUNDS rounds at most; more is the person's call;
6. walks the Journey steps the change feeds (journeys.changed_steps), with the batch's walker, never by file type;
7. writes one evidence record as the pull request's body, marks it ready only when the checks and a proven review
   cover its final head (verdict), and ends on one of STATUSES.

With `[build] review = "subagent"` the review runs as a sub-agent inside the builder's own session instead. Either
way code demands proof that the review ran and covers the final head (session_review_proof, subagent_proofs,
covered), and never takes a session's word for it. Every step's times, each session's tokens and dollars, resumes
and sub-agents among them, the GitHub calls and writes, the pushes, the retries and any intervention go into the run's
record.json (Build.record). `--follow`, `--pause`, `--go-on` and `--stop` act on a running build, and `--status` names
the command that resumes the builder's session in a terminal.

Headless builders are a pilot: `[build] builders = "headless"` turns this command on, and with `"panes"`, the default,
the lead runs cards and `colony batch` with pane builders as before (headless_on). The reports go to
`<worktrees>/<project>-build-<name>-reports`, outside the worktree, so no builder commits them.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import tokenize
import tomllib
from collections import Counter
from concurrent import futures
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from colony import batch, cli, cycle, portable
from colony.batch import Finding, Stop

READY, BLOCKED, PERSON = "ready", "blocked", "needs the person"
STATUSES = (READY, BLOCKED, PERSON)
EXIT = {READY: 0, BLOCKED: 1, PERSON: 3}  # the command's exit code for each status
# One meaning per status, and what the lead does next. ready: code proved the checks and a review at the pull
# request's head. blocked: code could not prove it (a check fails or none ran, the review is missing, unproven or
# stale, the walk fails, a step or GitHub failed); the person steps in only to say whether to try again. needs the
# person: everything code can prove holds, and a decision only the person may make is left: a finding the builder and
# the reviewer still disagree on after two rounds, or their yes to risk-flagged work.
NEXT = {READY: "give the person the pull request; the merge is theirs",
        BLOCKED: "tell the person what failed, then, with their say, fix the cause in a new plan and run "
                 "`colony build` again under a new --name",
        PERSON: "ask the person the one decision above; on their yes to risk-flagged work they mark the pull request "
                "ready, and on a disputed finding their answer goes into a new plan"}
REVIEW_CONTEXT = "colony/review"  # the commit status a ready build posts on the reviewed head (review_status)
MAX_ROUNDS = 2  # review rounds: a full review, then one read of the fix; a third is the person's call
# The review's depth and the person's yes, as data. A change on the risk list (cycle.risks_of) under one of `kinds`
# gets two reviewers at once, the walk and the person's yes. At least `lines` changed lines of code (cycle.counts:
# tests, lockfiles and generated files left out) get two reviewers and nothing more, so a medium bunch stays simple.
# `[build] risk` names others. The 200-line threshold is compound-engineering's review-depth rule.
RISK = {"kinds": ["migrations", "auth", "payments", "deletion"], "lines": 200}
# Large separable work, as data: at least `cards` cards, each with its own files that no other card's files share and
# its own checks, whose predicted `minutes` add up to at least `minutes`. Its builder keeps the sub-agent tool and may
# fan out by file ownership; everything else gets the slim profile, with no sub-agent tool. 15 minutes: trial 4's six
# large modules held about 17 minutes of one agent's module work (the plain session's sub-agents took 1.7 to 5.9
# minutes each) and gained from fanning out, while the medium six took one plain session 1.5 minutes in all.
LARGE = {"cards": 3, "minutes": 15}
# setup: run the map's browser checks on the base before the builder (preflight), a pass reused for setup_minutes.
DEFAULTS = {"builders": "panes", "review": "session", "slim": True, "walk": True, "risk": RISK, "large": LARGE,
            "setup": True, "setup_minutes": 60}
BUILDERS = ("panes", "headless")
PLACEMENTS = ("session", "subagent")
# The context cuts measured in trial 3's preflight: a first turn of 9,180 tokens against 31,135 without them, with
# the tool definitions, MCP servers and skill listing gone (research-context.md, cuts 1, 2, 3, 7 and 8).
SLIM_ENV = {"CLAUDE_CODE_DISABLE_ARTIFACT": "1", "CLAUDE_CODE_DISABLE_WORKFLOWS": "1",
            "CLAUDE_CODE_DISABLE_ADVISOR_TOOL": "1"}
SLIM_DENY = ("AskUserQuestion", "Agent", "Task", "Workflow", "ScheduleWakeup", "ReportFindings", "ReadNotifications",
             "ShareOnboardingGuide", "ListAgents", "Artifact", "Skill", "WebFetch", "WebSearch", "NotebookEdit",
             "TodoWrite", "CronCreate", "Monitor")
TOOLS = {"builder": "Bash,Read,Edit,Write", "reviewer": "Read,Bash"}
SUBAGENT_TOOLS = ("Task", "Agent")  # the tool a session starts a sub-agent with, by the name its version gives it
# What a headless builder or reviewer must not inherit from the lead's session that runs `colony build`: the hooks
# would take it for that lead, and print the lead's briefing into its first turn.
SESSION_KEYS = (cli.SESSION_ENV, cli.PERSON_ENV, "COLONY_LEAD", "COLONY_ACCOUNT", cli.CLAUDE_SESSION_ENV, "CLAUDECODE",
                "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT")

# What no build session may run: code alone pushes, opens, edits and readies the pull request. Permission rules, so a
# sub-agent keeps its Bash; prefix rules, which a determined session can get around, so finish checks GitHub too.
SESSION_DENY = ["Bash(gh pr:*)", "Bash(gh api:*)", "Bash(gh issue:*)", "Bash(git push:*)", "Bash(gh workflow:*)"]

FINDING_SCHEMA = {"type": "object", "required": ["id", "severity", "file", "what_goes_wrong"], "properties": {
    "id": {"type": "string"}, "severity": {"type": "string", "enum": ["blocking", "minor"]},
    "file": {"type": "string"}, "line": {"type": "integer"}, "what_goes_wrong": {"type": "string"},
    "input_that_shows_it": {"type": "string"}, "smallest_fix": {"type": "string"}}}
REVIEW_SCHEMA = {"type": "object", "required": ["reviewed_base", "reviewed_head", "findings", "verdicts"],
                 "properties": {
                     "reviewed_base": {"type": "string"}, "reviewed_head": {"type": "string"},
                     "findings": {"type": "array", "items": FINDING_SCHEMA},
                     "verdicts": {"type": "array", "items": {"type": "object", "required": ["id", "state"],
                                                             "properties": {
                                                                 "id": {"type": "string"},
                                                                 "state": {"type": "string",
                                                                           "enum": ["resolved", "open"]},
                                                                 "why": {"type": "string"}}}}}}
ANSWERS = {"type": "array", "items": {"type": "object", "required": ["id", "action", "reason"], "properties": {
    "id": {"type": "string"}, "action": {"type": "string", "enum": ["fixed", "declined"]},
    "reason": {"type": "string"}}}}
REPORT_SCHEMA = {"type": "object", "required": ["status", "summary"], "properties": {
    "status": {"type": "string", "enum": ["DONE", "DONE_WITH_CONCERNS", "BLOCKED"]}, "summary": {"type": "string"},
    "commits": {"type": "array", "items": {"type": "string"}},
    "checks_run": {"type": "array", "items": {"type": "string"}},
    "concerns": {"type": "array", "items": {"type": "string"}}, "answers": ANSWERS}}
FIX_SCHEMA = {"type": "object", "required": ["answers"], "properties": {"answers": ANSWERS}}


def settings(config: dict) -> dict:
    """`[build]` over DEFAULTS, checked: builders, review placement, the context cuts, the walk and the risk rule."""
    found = {**DEFAULTS, **(config.get("build") or {})}
    found["risk"] = {**RISK, **(found.get("risk") or {})}
    found["large"] = {**LARGE, **(found.get("large") or {})}
    large = found["large"]
    if any(isinstance(large.get(k), bool) or not isinstance(large.get(k), (int, float)) or large[k] < 1
           for k in ("cards", "minutes")):
        raise cli.ColonyError("[build] large is { cards = <at least this many cards>, minutes = <predicted minutes "
                              "they add up to> }")
    if found["builders"] not in BUILDERS:
        raise cli.ColonyError(f'[build] builders is "panes" or "headless", not {found["builders"]!r}')
    if found["review"] not in PLACEMENTS:
        raise cli.ColonyError(f'[build] review is "session" or "subagent", not {found["review"]!r}')
    if not isinstance(found["setup"], bool):
        raise cli.ColonyError("[build] setup is true or false")
    minutes = found["setup_minutes"]
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0:
        raise cli.ColonyError("[build] setup_minutes is the minutes a setup check's pass is reused, 0 or more")
    risk = found["risk"]
    if not isinstance(risk.get("kinds"), list) or not isinstance(risk.get("lines"), int) or risk["lines"] < 1:
        raise cli.ColonyError("[build] risk is { kinds = [<risk list kinds>], lines = <changed code lines> }")
    return found


def headless_on(config: dict) -> bool:
    """Whether this repo runs the headless pilot, `[build] builders = "headless"`."""
    return settings(config)["builders"] == "headless"


def entry_line(config: dict) -> str:
    """What Colony itself tells a lead in a repo that builds with `colony build`, wherever it would take the old card
    and helper path: the briefing, `colony playbook lead`, and `colony helpers`, `colony open` and `colony card new`.
    "" while pane builders are on. A live lead given a task in such a repo took the old path twice before."""
    try:
        if not headless_on(config):
            return ""
    except cli.ColonyError:
        return ""
    return (f"This repo builds with `{cli.NAME} build` ([build] builders = \"headless\"): run `{cli.NAME} build "
            "--last-request` once in the background, which reads the person's message word for word, and wait for "
            "ready, blocked or needs the person. Open no helper and make no card for that work; "
            f"`{cli.NAME} playbook build` says how.")


def now() -> str:
    """The time now, as UTC ISO text for the record."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# The plan


@dataclass
class Card:
    """One card of the plan: its title, the task, its done-when results, the commands that check it, the files and
    Journey steps it names, and the GitHub issue the pull request closes, when it has one."""

    title: str
    task: str = ""
    done_when: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    issue: int | None = None
    minutes: float = 0.0  # the lead's prediction of one agent's minutes for it, which the sizing rule reads


@dataclass
class Plan:
    """The lead's plan: the person's words, the constraints both builder and reviewer get, and the cards."""

    request: str
    constraints: list[str]
    cards: list[Card]
    path: Path


def read_plan(path: Path) -> Plan:
    """Read a plan file: `request`, the person's words word for word, an optional `constraints` list, and one
    `[[cards]]` table per card with `title`, and optionally `task`, `done_when`, `checks`, `files`, `steps`, `issue`
    and `minutes`, the predicted minutes the sizing rule reads (sizing). A plan's checks are local commands the lead
    wrote, which code runs: never a line read from an issue."""
    try:
        data = tomllib.loads(Path(path).read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise cli.ColonyError(f"the plan {path} does not read: {e}") from None
    request = str(data.get("request") or "").strip()
    if not request:
        raise cli.ColonyError(f"the plan {path} has no `request`: the person's words, word for word")
    cards = []
    for i, raw in enumerate(data.get("cards") or [], 1):
        if not isinstance(raw, dict) or not str(raw.get("title") or "").strip():
            raise cli.ColonyError(f"the plan {path}: card {i} needs a `title`")
        lists = {key: [str(x) for x in raw.get(key) or []] for key in ("done_when", "checks", "files", "steps")}
        issue = raw.get("issue")
        if issue is not None and (isinstance(issue, bool) or not isinstance(issue, int)):
            raise cli.ColonyError(f"the plan {path}: card {i}'s `issue` is an issue number")
        minutes = raw.get("minutes", 0)
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0:
            raise cli.ColonyError(f"the plan {path}: card {i}'s `minutes` is the minutes one agent would take on it")
        cards.append(Card(str(raw["title"]).strip(), str(raw.get("task") or "").strip(), issue=issue,
                          minutes=float(minutes), **lists))
    if not cards:
        raise cli.ColonyError(f"the plan {path} has no `[[cards]]`: one table per card, each with its title")
    return Plan(request, [str(c) for c in data.get("constraints") or []], cards, Path(path))


def split(plan: Plan) -> list[Plan]:
    """The parts of a plan, each for one builder in its own worktree. The seam a later parallel path plugs into: it
    would split large, separable work here, each part 10 minutes or more on its own files with its own checks, run a
    builder per part and merge them before the review. Today every plan is one part, for one builder."""
    return [plan]


def overlaps(a: str, b: str) -> bool:
    """Whether two planned paths touch the same file: the same path, or one a folder the other sits in."""
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def sizing(config: dict, plan: Plan) -> tuple[str, str]:
    """The plan's size by the rule `[build] large` holds (LARGE), and why: "large" when enough cards each own files
    no other card's touch and carry their own checks, with enough predicted minutes between them; else "medium",
    which covers small. A card with no files, a shared file or no check keeps the plan medium."""
    rule = settings(config)["large"]
    cards = plan.cards
    minutes = sum(card.minutes for card in cards)
    if len(cards) < rule["cards"]:
        return "medium", f"{len(cards)} card(s), under the {rule['cards']} large work needs"
    if lone := [card.title for card in cards if not card.files or not card.checks]:
        return "medium", f"card {lone[0]!r} names no files of its own or no check, so the work does not split cleanly"
    for n, card in enumerate(cards):
        for other in cards[n + 1:]:
            if any(overlaps(a, b) for a in card.files for b in other.files):
                return "medium", f"cards {card.title!r} and {other.title!r} share files"
    if minutes < rule["minutes"]:
        return "medium", f"{minutes:g} predicted minutes, under the {rule['minutes']:g} large work needs"
    return "large", (f"{len(cards)} cards on separate files, each with its own checks, {minutes:g} predicted minutes "
                     f"(at least {rule['cards']} cards and {rule['minutes']:g} minutes, `[build] large`)")


def cards_text(plan: Plan) -> str:
    """The plan's cards for a brief, each with its task, done-when results, checks, files and steps."""
    out = []
    for n, card in enumerate(plan.cards, 1):
        lines = [f"### {n}. {card.title}" + (f" (#{card.issue})" if card.issue else "")]
        lines += [card.task] if card.task else []
        lines += ["Done when:", *[f"- {item}" for item in card.done_when]] if card.done_when else []
        lines += ["Checks, each must pass:", *[f"- `{cmd}`" for cmd in card.checks]] if card.checks else []
        lines += [f"Files it owns: {', '.join(card.files)}"] if card.files else []
        lines += [f"Journey steps: {', '.join(card.steps)}"] if card.steps else []
        out.append("\n".join(lines))
    return "\n\n".join(out)


def constraints_text(plan: Plan) -> str:
    """The plan's constraints as bullets, or a line that says there are none beyond the request."""
    return "\n".join(f"- {c}" for c in plan.constraints) or "- none beyond the request and the repo's own rules"


# The rules in code: what needs no review, and what is risk-flagged


def changes(root: Path, base: str, head: str) -> list[cycle.FileChange]:
    """The files and lines `head` changes against `base`, renames found, read from git in `root`."""
    diff = batch._git(root, "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "-U0", "-M", base,
                      head)
    return cycle.parse_diff(diff)


DOC_SUFFIXES = (".md", ".markdown", ".rst", ".txt", ".adoc")  # what the exemption reads as text: never code under docs/


def is_doc(path: str, config: dict) -> bool:
    """Whether a changed path is documentation for the exemption: in a docs folder by cycle.is_docs, and text by its
    suffix, so a docs site's code or a Sphinx conf.py under docs/ is code here."""
    return cycle.is_docs(path, config) and path.lower().endswith(DOC_SUFFIXES)


CODING = re.compile(r"^[ \t\f]*#.*?coding[:=]")  # a source encoding line, which changes how Python reads the file


def python_code(text: str) -> list[tuple[int, str]] | None:
    """A Python file's tokens with its comments and blank lines left out, or None when it doesn't tokenize. A comment
    that changes how the file runs or reads, a `#!` line or an encoding line, stays in as code."""
    try:
        found = []
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.NL or (tok.type == tokenize.COMMENT and not tok.string.startswith("#!")
                                           and not CODING.match(tok.string)):
                continue
            found.append((tok.type, tok.string))
        return found
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return None


def show(root: Path, ref: str, path: str) -> str | None:
    """A file's text at a commit, or None when it isn't there."""
    run = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=root, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    return run.stdout if run.returncode == 0 else None


def exemption(config: dict, root: Path, base: str, head: str) -> str:
    """Why the change from `base` to `head` needs no review, or "" when it needs one. The only exemption, and the
    model never decides it: every changed file is documentation (is_doc) or a Python file changed only in its
    comments and blank lines (python_code), none was added, deleted or renamed outside the docs, and nothing is on
    the risk list (cycle.risks_of). A file in any other language, a docstring or a prompt is code here."""
    found = changes(root, base, head)
    if not found:
        return ""
    kinds = []
    for change in found:
        if cycle.risks_of(change, config):
            return ""
        if is_doc(change.path, config) and (change.status != "R" or is_doc(change.old_path, config)):
            kinds.append("docs")
            continue
        if change.status != "M" or not change.path.endswith(".py"):
            return ""
        before, after = show(root, base, change.path), show(root, head, change.path)
        if before is None or after is None:
            return ""
        old, new = python_code(before), python_code(after)
        if old is None or new is None or old != new:
            return ""
        kinds.append("comments")
    return ("no code path and no risk path touched: only "
            + " and ".join(sorted(set(kinds), key=["docs", "comments"].index)).replace("docs", "documentation"))


SIZE_FLAG = "changed code lines"  # how a size flag reads, which raises review depth alone (needs_yes)


def needs_yes(flags: list[str]) -> list[str]:
    """The flags that need the person's yes and the walk: a place on the risk list of a named kind. Size alone raises
    the review to two reviewers and nothing more."""
    return [flag for flag in flags if SIZE_FLAG not in flag]


def risk_flags(config: dict, root: Path, base: str, head: str) -> list[str]:
    """The reasons the change is flagged under `[build] risk` (RISK): each place on the risk list of a named kind,
    which needs two reviewers, the walk and the person's yes, and the changed code lines at or past `lines`, which
    needs two reviewers only (needs_yes). Empty when neither."""
    rule = settings(config)["risk"]
    found, lines = [], 0
    for change in changes(root, base, head):
        found += [f"{kind}: {change.path}" for kind, _ in cycle.risks_of(change, config) if kind in rule["kinds"]]
        if not cycle.is_docs(change.path, config) and cycle.counts(change.path, config):
            lines += change.lines
    if lines >= rule["lines"]:
        found.append(f"{lines} changed code lines, at or past {rule['lines']}")
    return list(dict.fromkeys(found))


# Sessions


def session_flags(config: dict, role: str, schema: dict | None = None, resume: str = "", subagent: bool = False
                  ) -> list[str]:
    """The flags a builder or reviewer session ends with: its schema, the session to resume, and the context cuts for
    its role (SLIM_ENV, SLIM_DENY, TOOLS) unless `[build] slim = false`. A builder that runs its own reviewer as a
    sub-agent keeps the sub-agent tool. `--disallowedTools` takes every word after it, so it comes last."""
    flags = (["--json-schema", json.dumps(schema)] if schema else []) + (["--resume", resume] if resume else [])
    flags += ["--forward-subagent-text"] if role == "builder" else []  # the sub-agents' messages too, for their tokens
    rules = {"permissions": {"deny": SESSION_DENY}}
    if not settings(config)["slim"]:
        return flags + ["--settings", json.dumps(rules)]
    tools = TOOLS[role] + (",Task" if subagent else "")
    deny = [name for name in SLIM_DENY if not (subagent and name in SUBAGENT_TOOLS)]
    return flags + ["--tools", tools, "--strict-mcp-config", "--disable-slash-commands",
                    "--settings", json.dumps({"env": SLIM_ENV, **rules}),
                    "--disallowedTools", *deny]


def parts_of(data: dict) -> list[dict]:
    """An event's message parts, the mappings in its `message.content`, and nothing else: a real stream's events carry
    `message` in more than one shape, such as `system/permission_denied`, whose `message` is the refusal's text, and
    a user message whose content is one string."""
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [part for part in content if isinstance(part, dict)] if isinstance(content, list) else []


def read_stream(path: Path) -> list[dict]:
    """The JSON events of a headless session's stream log, skipping any line that isn't one."""
    events = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return events
    for line in lines:
        with contextlib.suppress(ValueError):
            data = json.loads(line)
            if isinstance(data, dict):
                events.append(data)
    return events


def session_id(events: list[dict]) -> str:
    """The session a stream belongs to: its result's id, else the first event that names one."""
    for data in reversed(events):
        if data.get("type") == "result" and data.get("session_id"):
            return str(data["session_id"])
    return next((str(d["session_id"]) for d in events if d.get("session_id")), "")


USAGE_KEYS = {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_input_tokens",
              "cache_write": "cache_creation_input_tokens"}


def usage_of(used) -> dict:
    """A usage block's four token counts, 0 for each it lacks."""
    used = used if isinstance(used, dict) else {}
    return {name: int(used.get(key) or 0) for name, key in USAGE_KEYS.items()}


def stream_times(path: Path) -> list[float | None]:
    """The seconds into its run at which each line of a stream log came, from the `.at` file beside it
    (batch.watch_agent), one per line; None for a line it has no time for."""
    try:
        said = path.with_suffix(".at").read_text().split()
        count = len(path.read_text(errors="replace").splitlines())
    except OSError:
        return []
    found = []
    for n in range(count):
        try:
            found.append(float(said[n]))
        except (IndexError, ValueError):
            found.append(None)
    return found


def timed_stream(path: Path) -> list[tuple[float | None, dict]]:
    """A stream log's JSON events, each with the seconds into its run when it came (stream_times)."""
    times = stream_times(path)
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    found = []
    for n, line in enumerate(lines):
        with contextlib.suppress(ValueError):
            data = json.loads(line)
            if isinstance(data, dict):
                found.append((times[n] if n < len(times) else None, data))
    return found


def subagent_usage(events: list[dict], times: list[float | None] | None = None) -> dict[str, dict]:
    """Each sub-agent's tokens in a stream, by the tool call that started it: the usage of every assistant message
    its `parent_tool_use_id` names, each message counted once, and its tool calls; with `times`, one per event, its
    seconds from the call that started it to the result that came back. Sub-agents' messages reach the stream when
    the session runs with `--forward-subagent-text`, as a large or sub-agent-review builder does (session_flags)."""
    seen, found, started = set(), {}, {}
    times = times or [None] * len(events)
    for at, data in zip(times, events):
        parent = data.get("parent_tool_use_id")
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        for part in parts_of(data):
            if parent:
                continue
            kind = (data.get("type"), part.get("type"))
            if kind == ("assistant", "tool_use") and part.get("name") in SUBAGENT_TOOLS:
                started[part.get("id")] = at
                found.setdefault(part.get("id"), {"tokens": usage_of({}), "messages": 0, "tool_calls": 0,
                                                  "seconds": None})
            elif kind == ("user", "tool_result") and part.get("tool_use_id") in started:
                begun = started[part["tool_use_id"]]
                if at is not None and begun is not None:
                    found[part["tool_use_id"]]["seconds"] = round(at - begun, 1)
        if data.get("type") != "assistant" or not parent:
            continue
        entry = found.setdefault(parent, {"tokens": usage_of({}), "messages": 0, "tool_calls": 0, "seconds": None})
        entry["tool_calls"] += sum(1 for part in parts_of(data) if part.get("type") == "tool_use")
        mid = message.get("id")
        if mid and mid in seen:
            continue
        seen.add(mid)
        entry["messages"] += 1
        for name, value in usage_of(message.get("usage")).items():
            entry["tokens"][name] += value
    return found


MODEL_KEYS = {"input": "inputTokens", "output": "outputTokens", "cache_read": "cacheReadInputTokens",
              "cache_write": "cacheCreationInputTokens"}


def session_usage(result: dict) -> dict | None:
    """A result's `modelUsage` summed over its models: the whole session's tokens so far, its sub-agents' and every
    earlier run of it, as Claude Code reports them; None when the result names none."""
    models = result.get("modelUsage")
    if not isinstance(models, dict) or not models:
        return None
    return {name: sum(int((m or {}).get(key) or 0) for m in models.values() if isinstance(m, dict))
            for name, key in MODEL_KEYS.items()}


def session_entry(path: Path, role: str, kind: str) -> dict:
    """One session run's line in the record, from its stream log: its label, role, new or resume, session id, model,
    turns, seconds, the dollars and session tokens Claude Code reported (a whole session's so far, since a resumed
    session reports its totals, not the run's), the run's own main-loop tokens (`usage`), its sub-agents, and whether
    it ended in error."""
    timed = timed_stream(path)
    events = [data for _, data in timed]
    result = batch._result("\n".join(json.dumps(d) for d in events))
    model = next((str(d.get("model")) for d in events if d.get("type") == "system" and d.get("subtype") == "init"), "")
    return {"label": path.stem, "role": role, "kind": kind, "session_id": session_id(events), "model": model,
            "turns": result.get("num_turns"), "seconds": round(float(result.get("duration_ms") or 0) / 1000, 1),
            "dollars": result.get("total_cost_usd"), "session_tokens": session_usage(result),
            "tokens": usage_of(result.get("usage")),
            "subagents": subagent_usage(events, [at for at, _ in timed]),
            "error": bool(result.get("is_error")) or not result,
            "retry": "-retry" in path.stem}


# One build


@dataclass
class Build(batch.Batch):
    """One `colony build` run: a Batch's account, agents, checks and reports, for one branch from one builder.

    The batch's names give way to the build's own: branch `<project>/build-<name>`, its worktree beside the batch
    worktrees, and its reports outside the worktree."""

    plan: Plan | None = None
    placement: str = "session"
    size: str = "medium"  # the sizing rule's answer (sizing): a large plan's builder keeps the sub-agent tool
    started: float = 0.0  # the monotonic clock at the request, which every step's seconds count from
    base_sha: str = ""
    sessions_seen: set = field(default_factory=set)
    record: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__post_init__()
        self.branch = f"{self.tag}/build-{self.name}"
        self.wt = self.worktrees / f"{self.tag}-build-{self.name}"
        self.walk_wt = self.worktrees / f"{self.tag}-build-{self.name}-walk"
        self.base_wt = self.worktrees / f"{self.tag}-build-{self.name}-base"  # the setup check's (base_checkout)
        self.reports = self.worktrees / f"{self.tag}-build-{self.name}-reports"
        self.redesign = False  # a plan has no issue to read a `Redesign:` line from (batch.has_redesign)
        self.started = self.started or time.monotonic()
        self.record = self.record or {
            "name": self.name, "placement": self.placement, "status": "", "why": "", "requested": now(),
            "steps": [], "sessions": [], "checks": [], "reviews": [], "answers": [], "walks": [], "github": [],
            "pushes": 0, "retries": 0, "interventions": [], "draft_seconds": None, "ready_seconds": None}

    def agent_env(self) -> dict:
        """The batch's agent environment without the lead's session keys (SESSION_KEYS), so a builder or reviewer
        hook never takes it for the lead that ran `colony build`, and with a Colony identity of its own,
        `build-<name>`, so the guards hold it, the ready guard among them, while $COLONY_BUILD quiets the hooks that
        show a lead's or helper's lines (cli.BUILD_QUIET). A large build's builder may fan out past the subagent
        guard's cap ($COLONY_FAN_OUT)."""
        env = {k: v for k, v in super().agent_env().items() if k not in SESSION_KEYS}
        env.update({cli.SESSION_ENV: f"build-{self.name}".lower(), cli.BUILD_ENV: self.name,
                    "COLONY_FAN_OUT": "1" if self.size == "large" else "0"})
        return env

    def spawn(self, cmd, **kwargs) -> subprocess.Popen:
        """The batch's spawn, with each running process's id kept in state.json, so `--pause` and `--go-on` reach
        its process group from another terminal."""
        proc = super().spawn(cmd, **kwargs)
        with self.lock:
            self.state.setdefault("pids", []).append(proc.pid)
            self.save()
        return proc

    def ended(self, proc: subprocess.Popen) -> None:
        super().ended(proc)
        with self.lock:
            if proc.pid in self.state.get("pids", []):
                self.state["pids"].remove(proc.pid)
            self.save()

    def seconds(self) -> float:
        """Seconds since the request."""
        return round(time.monotonic() - self.started, 1)

    @contextlib.contextmanager
    def step(self, name: str):
        """Time one step into the record: its start and end, as UTC and as seconds since the request."""
        entry = {"step": name, "start": now(), "at": self.seconds()}
        self.record["steps"].append(entry)
        self.state["step"] = name
        self.save()
        try:
            yield entry
        finally:
            entry.update(end=now(), seconds=round(self.seconds() - entry["at"], 1))
            self.save_record()

    def save_record(self) -> None:
        """Write record.json beside the reports."""
        with self.lock:
            if self.reports.is_dir():
                (self.reports / "record.json").write_text(json.dumps(self.record, indent=1, default=str),
                                                          newline="\n")

    def head(self) -> str:
        """The branch's head commit."""
        return self.git("rev-parse", "HEAD")

    def gh(self, *args: str) -> str:
        """One GitHub call through Colony's gh (wait.gh, which logs it), noted in the record with whether it writes."""
        from colony import wait

        self.record["github"].append({"at": self.seconds(), "call": wait.call_name(args), "write": wait.writes(args)})
        return wait.gh(*args)

    def agent(self, role: str, prompt: str, step: str, schema: dict | None = None, resume: str = "",
              cwd: Path | None = None, kind: str = "new", account: tuple | None = None) -> tuple[dict, dict]:
        """Run one builder or reviewer session (batch.run_agent) with its flags (session_flags), and add each run it
        made, a retry or a run moved to another account among them, to the record's sessions. Returns the result line
        and the last run's record entry."""
        subagent = role == "builder" and (self.placement == "subagent" or self.size == "large")
        held = self.account
        pinned = account or (self.record.get("builder_account") if role == "builder" else None)
        if resume and pinned:
            # A session's transcript lives in the settings folder it ran under: a resume runs on that account,
            # whatever account a rate limit moved the other sessions to.
            self.account = tuple(pinned)
        try:
            data = batch.run_agent(self, role, prompt, cwd or self.wt, step, add_dirs=[self.reports],
                                   extra=session_flags(self.config, role, schema, resume, subagent))
        finally:
            if resume:
                self.account = held
        runs = []
        if not isinstance(data.get("structured_output"), dict):  # the schema's tool call, when the result lacks it
            logs = sorted(self.reports.glob(f"{step}*.jsonl"), key=lambda p: p.stat().st_mtime)
            found = [part.get("input") for e in read_stream(logs[-1]) if logs and e.get("type") == "assistant"
                     and not e.get("parent_tool_use_id") for part in parts_of(e)
                     if isinstance(part, dict) and part.get("name") == "StructuredOutput"] if logs else []
            if found and isinstance(found[-1], dict):
                data = {**data, "structured_output": found[-1]}
        with self.lock:
            for path in sorted(self.reports.glob(f"{step}*.jsonl"), key=lambda p: p.stat().st_mtime):
                if path.name not in self.sessions_seen and (path.stem == step or path.stem.startswith(f"{step}-")):
                    self.sessions_seen.add(path.name)
                    runs.append(session_entry(path, role, kind))
            self.record["sessions"] += runs
            self.record["retries"] += max(0, len(runs) - 1)  # a run again after a failure, or on another account
        self.save_record()
        return data, runs[-1] if runs else {}


def build_name(args, plan_path: Path | None) -> str:
    """The build's name: --name, else the plan file's name without its suffix."""
    name = getattr(args, "name", None) or (plan_path.stem if plan_path else "")
    if not re.fullmatch(r"[\w.-]+", name or ""):
        raise cli.ColonyError(f"a build's name is letters, digits, dots and dashes, got {name!r}: pass --name")
    return name


def request_plan(words: str) -> Plan:
    """A plan of one card from the person's words alone, for `colony build --request`: the request is the task, and
    the scoped checks are its checks."""
    words = words.strip()
    if not words:
        raise cli.ColonyError("`colony build --request` needs the person's words")
    title = " ".join(words.split())
    return Plan(words, [], [Card(title if len(title) <= 70 else title[:69].rstrip() + "…", words)], Path("request"))


def last_request(path: Path | None = None) -> str:
    """The person's last message in the session that runs `colony build --last-request`, read from its own Claude
    Code transcript (watch.transcript), word for word: the lead never retypes it. Trial 5's lead rewrote a 4,289
    character request into 3,859 characters of its own, and its hand-written plan was the launch auto mode refused.
    Tool results, hook context, command output and meta entries are not the person's words and are skipped."""
    from colony import watch

    path = path or watch.transcript()
    if path is None:
        raise cli.ColonyError("`colony build --last-request` reads this session's transcript, and none was found: "
                              "pass the person's words with --request instead")
    found = ""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for raw in lines:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("type") != "user" or entry.get("isMeta"):
                continue
            content = (entry.get("message") or {}).get("content")
            if isinstance(content, list):
                if any(isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
                    continue
                content = "\n".join(part.get("text", "") for part in content
                                    if isinstance(part, dict) and part.get("type") == "text")
            if isinstance(content, str) and content.strip() and not content.lstrip().startswith("<"):
                found = content
    if not found:
        raise cli.ColonyError(f"no message from the person in {path}: pass their words with --request instead")
    return found


def make(config: dict, args) -> Build:
    """The Build for the command line: its plan, name, account (batch._account), person, placement and start."""
    if getattr(args, "last_request", False):
        args.request = last_request()
    if getattr(args, "request", None):
        plan = request_plan(args.request)
        if not getattr(args, "name", None):
            args.name = f"request-{time.strftime('%m%d-%H%M%S')}"
    else:
        plan = read_plan(Path(args.plan).expanduser())
    placement = getattr(args, "review", None) or settings(config)["review"]
    home = config["project"]["base"]  # the repo's own base, which its check scripts may compare with (prepare)
    if getattr(args, "base", None):  # the branch the pull request goes into, when it is not [project] base
        config = {**config, "project": {**config["project"], "base": args.base}}
    account = batch._account(config, args)
    start = getattr(args, "from_branch", None) or f"origin/{config['project']['base']}"
    labels = {str(card.issue) if card.issue else f"card-{n}": "" for n, card in enumerate(plan.cards, 1)}
    b = Build(config, build_name(args, plan.path), labels, start, batch._root(config, args), account,
              bool(getattr(args, "dry_run", False)), True, person=batch._person(config, args, account[0]),
              plan=plan, placement=placement)
    b.cards = dict.fromkeys(labels, b.branch)
    b.home_base = home
    b.size, why = sizing(config, plan)
    b.record.update(size=b.size, size_why=why)
    b.screens, b.walks = "away", "once"  # the walker walks: no line asks the person, and nothing waits on GitHub
    return b


# The steps


def taken(b: Build) -> str:
    """Why the build's name is taken on this computer, "" when it is free: its branch, worktree or reports exist."""
    for what, there in ((b.wt, b.wt.exists()), (b.reports, b.reports.exists()),
                        (b.branch, bool(batch._git(b.root, "branch", "--list", b.branch, check=False)))):
        if there:
            steps = [f"git worktree remove --force {shlex.quote(str(path))}" for path in (b.wt, b.walk_wt, b.base_wt)
                     if path.exists()]
            steps += [f"rm -r {shlex.quote(str(b.reports))}"] if b.reports.exists() else []
            steps += [f"git branch -D {b.branch}"]
            return (f"{what} is there already: pass another --name, or, once that build is done with, remove it: "
                    + "; ".join(steps))
    return ""


def prepare(b: Build) -> None:
    """Fetch the base, make the branch in its own worktree, install there, and note the base commit every range starts
    from."""
    with b.step("worktree"):
        # The repo's own base too, when --base names another: a check script such as Calendar's agent_checks.py
        # compares with origin/<its base>, and trial 5's clone without it failed every check with "OK" in its log.
        bases = dict.fromkeys([b.project["base"], getattr(b, "home_base", "") or b.project["base"]])
        batch._git(b.root, "fetch", "origin", *bases, check=False)
        b.reports.mkdir(parents=True)
        b.state["pid"] = os.getpid()
        b.save()
        batch.add_worktree(b.root, b.wt, "--no-track", "-b", b.branch, start=b.start)
        # Every range starts where the pull request's does: its merge base with the base branch, so a `--from` branch's
        # own commits are checked, reviewed and weighed for risk with the builder's, never carried in unread.
        b.base_sha = b.git("merge-base", f"origin/{b.project['base']}", "HEAD")
        b.record.update(base=b.base_sha, branch=b.branch, worktree=str(b.wt), reports=str(b.reports),
                        account=b.account[0])
    with b.step("install"):
        b.install(b.wt, here=True)


def write_brief(b: Build) -> Path:
    """Write the builder's brief file (prompts/build-brief.md), and for the sub-agent placement the reviewer's brief it
    hands its sub-agent; return the brief's path. The builder's first prompt only points at it."""
    if b.placement == "subagent":
        sub = b.reports / "review-subagent.md"
        sub.write_text(review_brief(b, subagent=True), newline="\n")
        rule = (f"Once the code is committed, start exactly one sub-agent with the Task tool, with the prompt `Read "
                f"the "
                f"review brief at {sub} and follow it.` Its reply is a JSON object of findings: fix each or decline it "
                "with your reason, then commit. When you changed code after its review, start one more sub-agent "
                "with the same prompt, to read only the fix. Two reviews at most. Never write or edit a reviewer's "
                "reply yourself: code reads it from this session's own record, and put each finding's answer, by its "
                "id, in your report's `answers`.")
    else:
        rule = ("Start no agent of any kind, and review your own diff by reading it. A fresh reviewer that code starts "
                "reads your diff after you end, and its findings come back to this same session.")
    path = b.reports / "brief.md"
    path.write_text(batch.fill(cli.package_file("prompts", "build-brief.md"), project=b.tag, checkout=b.wt,
                               branch=b.branch, base_sha=b.base_sha, base=b.start, request=b.plan.request,
                               constraints=constraints_text(b.plan), cards=cards_text(b.plan), trailer=b.trailer,
                               review_rule=rule, fan_out=fan_out_rule(b)), newline="\n")
    return path


def fan_out_rule(b: Build) -> str:
    """The brief's line on sub-agents for building: a large plan's builder may start one at once per card, each on
    the files that card owns; any other builder works alone."""
    if b.size != "large":
        return "Do all the work yourself, in this one session."
    return ("This plan is large and splits by file ownership: you may start sub-agents with the Task tool, several at "
            "once, one per card, each told its card's task, the files it owns and may change, the constraints and its "
            "checks, and told to change no other file and not to commit. Do a card yourself when that is quicker. "
            "Once they are done, read their changes, run every card's checks yourself, and commit.")


def reply_of(data: dict) -> dict:
    """A session's structured reply: its `structured_output`, else the JSON object its last message holds, since a
    run can end without the schema's output; an empty dict when it gave neither."""
    found = data.get("structured_output")
    if not isinstance(found, dict):
        found = json_object(str(data.get("result") or ""))
    return found if isinstance(found, dict) else {}


def answers_of(reply: dict) -> dict[str, dict]:
    """A builder's answers by finding id, each `fixed` or `declined` with its reason; any other entry is left out."""
    return {a["id"]: {"id": a["id"], "action": a["action"], "reason": str(a.get("reason") or "")}
            for a in reply.get("answers") or [] if isinstance(a, dict) and isinstance(a.get("id"), str)
            and a.get("action") in ("fixed", "declined")}


def builder(b: Build) -> dict:
    """Start the builder on its brief and wait for its session to end; return its report (reply_of; empty when it gave
    none). Its session id is kept for every resume."""
    brief = write_brief(b)
    with b.step("build"):
        data, entry = b.agent("builder", f"Read your brief at {brief} and follow it.", "build", REPORT_SCHEMA)
    b.record["builder_session"] = str(data.get("session_id") or entry.get("session_id") or "")
    b.record["builder_account"] = list(b.account)  # the account its session ran on, after any move (agent)
    b.record["report"] = report = reply_of(data)
    return report


def commit_leftovers(b: Build, why: str) -> None:
    """Commit what a session left uncommitted in the worktree, and say so in the record: code never pushes a head
    that is not what the checks ran on."""
    if not b.git("status", "--porcelain", check=False):
        return
    b.git("add", "-A")
    b.git("commit", "-qm", f"build: {why}\n\n{b.trailer}")
    b.record.setdefault("leftovers", []).append({"at": b.seconds(), "why": why})


def card_checks(b: Build) -> list[str]:
    """The plan's own check commands, each once, in card order."""
    return list(dict.fromkeys(cmd for card in b.plan.cards for cmd in card.checks))


def plan_steps(b: Build, changed: list[str]) -> list[str]:
    """The Journey steps the build checks and walks: those the cards name, and every step the change feeds, by the
    files its checks cover or ran (journeys.changed_steps); none without a map. Kept in state.json, where the batch's
    walker and journey checks read them (batch.card_steps)."""
    from colony import journeys

    named = [step for card in b.plan.cards for step in card.steps]
    mapped = journeys.load(b.config, b.wt)
    fed = [step.id for step in journeys.changed_steps(mapped, changed)] if mapped else []
    b.state["steps"] = list(dict.fromkeys(named + fed))
    b.save()
    return fed


def run_checks(b: Build, n: int) -> dict:
    """Run the scoped checks on the head, as a batch round runs them: the check `[checks] scope` plans for the change
    (checks.round_plan) with the cards' own checks after it, a pass the ledger keeps for the same code reused, the
    batch's slots, cap and reruns (batch.run_checks), the result kept in the ledger; then, once they pass, the checks
    of the Journey steps the change feeds (batch.journey_checks). A plan's own area check the planned run covers is
    left out (subsumed); a failing browser check that fails on the base too ends the build blocked on the setup
    (base_fails). Returns the run's entry, which the record keeps."""
    from colony import checks

    head = b.head()
    changed = b.git("diff", "--name-only", f"{b.base_sha}..HEAD").splitlines()
    areas = batch.areas_of(b.config, changed, checked=True) if batch.check_areas(b.config) else None
    plan_steps(b, changed)
    planned = checks.round_plan(b, changed, areas)
    own = card_checks(b)
    dropped = [cmd for cmd in own if planned.cmd and subsumed(b.config, cmd, planned.cmd, areas)]
    steps = [cmd for cmd in [planned.cmd, *(c for c in own if c not in dropped)] if cmd]
    cmd = checks.compose(list(dict.fromkeys(steps))) if steps else ""
    entry = {"run": n, "head": head, "cmd": cmd, "at": b.seconds(), "reused": False, "findings": []}
    if dropped:
        entry["dropped"] = dropped  # the plan's own area checks the planned run already covers (subsumed)
    journey: list[Finding] = []  # the failing Journey step checks, once the scoped checks pass
    with b.step(f"checks-{n}"):
        if not cmd:
            entry.update(result="skipped", line=f"skipped: {batch.NO_CHECK_AREA}, and the plan names no check")
        elif reused := checks.reusable_pass(b.config, (key := checks.commit_key(b, "HEAD", cmd))[0]):
            entry.update(result="pass", reused=True, line=f"reused: passed on this same code: {reused.get('line', '')}")
        else:
            log = b.reports / f"checks-{n}.log"
            with contextlib.ExitStack() as slots:
                slot_env = batch.hold_slots(b, f"build {b.name}'s checks", slots)
                started, clock = time.time(), time.strftime("%H:%M")
                b.running(f"checks-r{n}", True)
                with log.open("wb") as out:
                    command, shell, env = portable.shell(cmd, {**b.check_env(), **slot_env})
                    proc = b.spawn(command, shell=shell, cwd=b.wt, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                   stderr=subprocess.STDOUT)
                passed, line, failures, minutes = batch.run_checks(b, n, cmd, proc, log, started, clock, None,
                                                                   batch.round_cap(b), slot_env)
            result = ("not run" if line.startswith(batch.ONLY_NOT_RUN) else "pass") if passed else "fail"
            checks.keep(b, key[0], key[1], key[2], cmd, result, line, minutes,
                        {batch.failure_key(f) for f in failures})
            entry.update(result=result, line=line, findings=[f._replace(source="checks") for f in failures]
                         or ([Finding("", 0, f"the checks failed: {line}", "checks")] if not passed else []))
        if entry["result"] == "pass":
            if journey := [f._replace(source="checks") for f in batch.journey_checks(b, n)]:
                entry.update(result="fail", line=f"{len(journey)} Journey step check(s) failed", findings=journey)
    entry["findings"] = [list(f) for f in entry["findings"]]
    b.record["checks"].append(entry)
    b.save_record()
    if journey and (failing := base_fails(b, journey)):
        b.record["setup"] = {"head": b.base_sha, "failing": failing, "after": n}
        b.save_record()
        raise SetupBroken(f"the browser checks that fail on {head[:12]} fail on the base {b.base_sha[:12]} too, "
                          f"so they are not the change's: {setup_text(failing)}")
    return entry


def push(b: Build) -> None:
    """Push the branch, never the base, and count the push."""
    if not b.branch.startswith(f"{b.tag}/build-"):
        raise Stop(f"refusing to push {b.branch}")
    batch._run(["git", "push", "-u", "origin", f"refs/heads/{b.branch}:refs/heads/{b.branch}"], b.wt)
    b.record["pushes"] += 1


def open_draft(b: Build) -> None:
    """Open the draft pull request into the base, its body a placeholder the evidence record replaces."""
    title = f"{b.tag}: {b.plan.cards[0].title}" + (f" (+{len(b.plan.cards) - 1} more)" if len(b.plan.cards) > 1 else "")
    body = (f"Draft from `colony build {b.name}`: the review and its evidence record follow.\n\n"
            f"> {b.plan.request.splitlines()[0][:300]}\n\n{b.trailer}\n")
    from colony import wait

    with b.step("draft"):
        try:
            made = json.loads(b.gh("api", f"repos/{b.project['repo']}/pulls", "-X", "POST", "-f", f"title={title}",
                                   "-f", f"head={b.branch}", "-f", f"base={b.project['base']}", "-F", "draft=true",
                                   "-f", f"body={body}") or "{}")
        except wait.GhError as e:
            stray(b, e)
    b.record["pr"] = {"number": made.get("number"), "url": made.get("html_url", "")}
    b.record["draft_seconds"] = b.seconds()
    b.save_record()


def stray(b: Build, error: Exception) -> None:
    """After code's draft could not open: when a pull request for the branch is open already, which no session may
    open, make it a draft again and keep it as the build's, so the evidence names it; then stop the build."""
    found = json.loads(b.gh("pr", "list", "--repo", b.project["repo"], "--head", b.branch, "--state", "open",
                            "--json", "number,isDraft,url") or "[]")
    if not found:
        raise Stop(f"the draft pull request did not open: {error}")
    pr = found[0]
    if not pr.get("isDraft"):
        b.gh("pr", "ready", str(pr["number"]), "--repo", b.project["repo"], "--undo")
        b.record["ready_undone"] = now()
    b.record["pr"] = {"number": pr["number"], "url": pr.get("url", "")}
    raise Stop(f"a session opened pull request #{pr['number']} itself, which only code may do; it is a draft again")


# The review


def diff_file(b: Build, name: str, base: str, head: str) -> Path:
    """Write the review's package: the commits, a stat and the full diff from `base` to `head`, generated paths left
    out, with surrounding context; return its path."""
    exclude = [f":(exclude){glob}" for glob in b.project.get("generated", [])]
    log = b.git("log", "--format=%h %s", f"{base}..{head}", check=False)
    stat = b.git("diff", "--stat", base, head, "--", ".", *exclude, check=False)
    diff = batch._run(["git", "diff", "--no-color", "--no-ext-diff", "-U10", base, head, "--", ".", *exclude],
                      b.wt).stdout
    path = b.reports / name
    path.write_text(f"Range {base}..{head}\n\nCommits:\n{log or '(none)'}\n\n{stat}\n\n{diff or '(no change)'}\n",
                    newline="\n")
    return path


def answers_text(findings: list[dict], answers: dict[str, dict]) -> str:
    """The earlier findings with the builder's answer to each, for a reviewer's read of the fix."""
    lines = []
    for f in findings:
        said = answers.get(f["id"])
        reply = f"{said['action']}: {said['reason']}" if said else "no answer"
        lines.append(f"- {f['id']} ({f['severity']}) {f.get('file', '')}:{f.get('line', 0)} — "
                     f"{f['what_goes_wrong']} — the builder: {reply}")
    return "\n".join(lines)


def review_brief(b: Build, base: str = "", head: str = "", diff: str = "", earlier: list[dict] | None = None,
                 answers: dict[str, dict] | None = None, subagent: bool = False) -> str:
    """The reviewer's brief (prompts/build-review.md): the request's words, the constraints, the plan, the change
    from `base` to `head` in the `diff` file and, when it reads a fix, the `earlier` findings with the builder's
    answers. A sub-agent's brief has it read the range itself and reply with the JSON object alone, since no schema
    binds a sub-agent's reply."""
    verdicts = ("Give each earlier finding a verdict: `resolved` when the defect is gone or the builder's reason for "
                "declining it holds, `open` otherwise. Report as new findings only defects the fix itself brought in.")
    if subagent:
        change = (f"First run `git -C {shlex.quote(str(b.wt))} rev-parse HEAD`; then read the change with `git -C "
                  f"{shlex.quote(str(b.wt))} diff <base>..<that commit>`, both commits written out in full: the first "
                  f"review's base is {b.base_sha}, and a review of a fix starts from the head the review before it "
                  "read. "
                  "Set `reviewed_base` and `reviewed_head` to those two commits, exactly. Code checks your own record "
                  "for that diff.")
        previous = f"\nWhen the builder gives you earlier findings and its answers, you read a fix. {verdicts}"
        reply = ("Your whole reply is one JSON object and nothing else, in this shape: "
                 + json.dumps(REVIEW_SCHEMA["properties"], separators=(",", ":"))
                 + ", with `findings` and `verdicts` lists, empty when there are none.")
    else:
        change = (f"This round reads only the fix, {base}..{head}, in {diff}: read it first, all of it." if earlier
                  else f"The change is {base}..{head}, in {diff}: read it first, all of it.")
        previous = "" if not earlier else (f"\nThe earlier findings and the builder's answers:\n\n"
                                           f"{answers_text(earlier, answers or {})}\n\n{verdicts}")
        reply = (f"Your reply is the structured object this session's schema asks for. Set `reviewed_base` to {base} "
                 f"and `reviewed_head` to {head}, exactly.")
    return batch.fill(cli.package_file("prompts", "build-review.md"), project=b.tag, request=b.plan.request,
                      constraints=constraints_text(b.plan), cards=cards_text(b.plan), checkout=b.wt, change=change,
                      previous=previous, reply=reply)


def valid_review(reply, base: str, head: str) -> str:
    """Why a reviewer's reply is no proof of a review of `base`..`head`, or "" when it is: it must be the schema's
    object (REVIEW_SCHEMA), checked here field by field, never taken on trust, naming exactly that range."""
    if not isinstance(reply, dict):
        return "the reviewer gave no structured reply"
    for key in ("reviewed_base", "reviewed_head"):
        if not isinstance(reply.get(key), str):
            return f"the reply has no {key}"
    if not isinstance(reply.get("findings"), list) or not isinstance(reply.get("verdicts"), list):
        return "the reply's findings or verdicts are not lists"
    for f in reply["findings"]:
        if not isinstance(f, dict) or not all(isinstance(f.get(k), str) and f.get(k) for k in
                                              ("id", "file", "what_goes_wrong")) or f.get("severity") not in (
                "blocking", "minor"):
            return f"a finding does not match the schema: {json.dumps(f)[:200]}"
    for v in reply["verdicts"]:
        if not isinstance(v, dict) or not isinstance(v.get("id"), str) or v.get("state") not in ("resolved", "open"):
            return f"a verdict does not match the schema: {json.dumps(v)[:200]}"
    if not same_commit(reply["reviewed_head"], head) or not same_commit(reply["reviewed_base"], base):
        return (f"the reply names {reply['reviewed_base'][:12]}..{reply['reviewed_head'][:12]}, not the range it was "
                f"given, {base[:12]}..{head[:12]}")
    return ""


def same_commit(said: str, sha: str) -> bool:
    """Whether a commit a session named, whole or a prefix of 7 or more, is `sha`."""
    said = said.strip().lower()
    return len(said) >= 7 and sha.lower().startswith(said)


def read_the_diff(events: list[dict], diff: Path, base: str, head: str) -> bool:
    """Whether a reviewer's stream shows it read the change: a tool call naming the diff file, or a `git diff` of the
    range. Its own say-so counts for nothing."""
    for data in events:
        if data.get("type") != "assistant" or data.get("parent_tool_use_id"):
            continue
        for part in parts_of(data):
            if isinstance(part, dict) and part.get("type") == "tool_use":
                said = json.dumps(part.get("input") or {})
                if diff.name in said or ("git" in said and "diff" in said and (base[:7] in said or head[:7] in said)):
                    return True
    return False


def session_review_proof(b: Build, step: str, data: dict, diff: Path, base: str, head: str) -> tuple[dict, str]:
    """A code-run reviewer's reply and why it is no proof, "" when it is: its run ended clean, its reply matches the
    schema and names the range (valid_review), and its stream shows it read the diff (read_the_diff)."""
    reply = data.get("structured_output")
    if data.get("is_error"):
        return {}, "the reviewer's run ended in error"
    if why := valid_review(reply, base, head):
        return {}, why
    log = max(b.reports.glob(f"{step}*.jsonl"), key=lambda p: p.stat().st_mtime, default=None)
    if log is None or not read_the_diff(read_stream(log), diff, base, head):
        return {}, "the reviewer's own record shows no read of the diff"
    return reply, ""


def review_round(b: Build, r: int, base: str, head: str, earlier: list[dict], answers: dict[str, dict],
                 seats: int) -> dict:
    """Run round r's review of `base`..`head` with `seats` fresh reviewers at once (two for risk-flagged work), each
    proven (session_review_proof) and given one more try when its proof falls short. A later round reads only the
    fix, with the `earlier` findings and the builder's `answers`. Returns the round's entry: the range, every finding,
    its id led by the round and the seat's letter (`1-f1`, `1a-f1`) so no two rounds' ids meet, the verdicts, and
    why it is not proven, "" when it is."""
    diff = diff_file(b, f"review-{r}.diff", base, head)
    brief = b.reports / f"review-{r}.md"
    brief.write_text(review_brief(b, base, head, str(diff), earlier, answers), newline="\n")
    letters = list("ab"[:seats]) if seats > 1 else [""]
    # A read of the fix resumes the reviewer that read the round before, seat by seat, so it keeps what it read.
    before = next((x for x in reversed(b.record["reviews"]) if x.get("placement") == "session"), None)
    names = (list("ab"[:before["seats"]]) if before["seats"] > 1 else [""]) if before and r > 1 else []
    earlier_seats = dict(zip(names, before.get("sessions") or [])) if names else {}
    earlier_accounts = dict(zip(names, before.get("accounts") or [])) if names else {}

    def seat(letter: str) -> tuple[str, dict, str, str, list]:
        why = ""
        for attempt in (1, 2):
            step = f"review-{r}{letter}" + ("" if attempt == 1 else "-again")
            again = earlier_seats.get(letter, "") if attempt == 1 else ""
            ran_on = tuple(earlier_accounts.get(letter) or b.account) if again else b.account
            data, entry = b.agent("reviewer", f"Read your review brief at {brief} and follow it.", step,
                                  REVIEW_SCHEMA, resume=again, kind="resume" if again else "new", account=ran_on)
            reply, why = session_review_proof(b, step, data, diff, base, head)
            if not why:
                return letter, reply, "", entry.get("session_id", ""), list(ran_on)
        return letter, {}, why, "", []

    with b.step(f"review-{r}"), futures.ThreadPoolExecutor(max_workers=len(letters)) as pool:
        seats_done = list(pool.map(seat, letters))
    undo_probes(b, head, r)
    entry = {"round": r, "placement": "session", "base": base, "head": head, "seats": len(letters),
             "diff_sha256": hashlib.sha256(diff.read_bytes()).hexdigest(), "findings": [], "verdicts": [],
             "sessions": [s[3] for s in seats_done], "accounts": [s[4] for s in seats_done],
             "why": "; ".join(s[2] for s in seats_done if s[2])}
    for letter, reply, _, _, _ in seats_done:
        for f in reply.get("findings") or []:
            entry["findings"].append({**f, "id": f"{r}{letter}-{f['id']}"})
        entry["verdicts"] += reply.get("verdicts") or []
    b.record["reviews"].append(entry)
    b.save_record()
    return entry


def undo_probes(b: Build, head: str, r: int) -> None:
    """A reviewer may run probes in the checkout (prompts/build-review.md), never change it: put back anything a probe
    left, a moved head, an edited file or a new one that git would commit, and note it in the record, so no reviewer's
    leftover reaches a commit."""
    moved = b.head() != head
    left = b.git("status", "--porcelain", check=False)
    if not moved and not left:
        return
    b.git("reset", "-q", "--hard", head)
    b.git("clean", "-fdq")
    b.record.setdefault("reviewer_leftovers", []).append(
        {"round": r, "at": b.seconds(), "moved_head": moved, "files": left.splitlines()[:20]})


def tool_text(content) -> str:
    """A tool result's text: a plain string, or the text parts of a list."""
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) for part in content or [] if isinstance(part, dict))


def json_object(text: str):
    """The JSON object a reply holds, from its first `{` to its last `}`, or None."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except ValueError:
        return None


def subagent_proofs(events: list[dict]) -> list[dict]:
    """The reviews a builder's sub-agents returned, in order, from the session's own stream: each sub-agent tool call
    of the main session, the reply that came back to it as its tool result, which only the sub-agent writes, and the
    tool calls the sub-agent made on its way, with what each was given, and the prompt the builder gave it. The
    builder's own words about a review count for nothing."""
    calls, replies, prompts, inputs = {}, {}, {}, {}
    used = Counter()
    for data in events:
        parent = data.get("parent_tool_use_id")
        for part in parts_of(data):
            if not isinstance(part, dict):
                continue
            if data.get("type") == "assistant" and part.get("type") == "tool_use":
                if parent:
                    used[parent] += 1
                    inputs.setdefault(parent, []).append(json.dumps(part.get("input") or {}))
                elif part.get("name") in SUBAGENT_TOOLS:
                    calls[part.get("id")] = len(calls)
                    prompts[part.get("id")] = json.dumps(part.get("input") or {})
            elif data.get("type") == "user" and part.get("type") == "tool_result" and not parent \
                    and part.get("tool_use_id") in calls:
                replies[part["tool_use_id"]] = tool_text(part.get("content"))
    return [{"call": call, "tool_calls": used[call], "reply": json_object(replies.get(call, "")),
             "prompt": prompts.get(call, ""), "inputs": inputs.get(call, [])}
            for call in sorted(calls, key=calls.get) if call in replies]


def subagent_reviews(b: Build, events: list[dict], final: str) -> tuple[list[dict], str]:
    """The sub-agent reviews of a builder's stream as review entries, and why they don't prove a review of base to
    `final`, "" when they do: the builder gave the sub-agent the review brief, its reply matches the schema and names
    commits of the branch that lead to the final head, the sub-agent's own tool calls read the diff of exactly that
    range, both commits named, and the reviews chain from the base to the final head with no gap (covered)."""
    entries, why = [], ""
    proofs = [proof for proof in subagent_proofs(events)  # a large plan's builder also fans out to build: not reviews
              if isinstance(proof["reply"], dict) and {"reviewed_head", "findings"} & set(proof["reply"])]
    for n, proof in enumerate(proofs, 1):
        reply = proof["reply"]
        base = reply.get("reviewed_base", "") if isinstance(reply, dict) else ""
        head = reply.get("reviewed_head", "") if isinstance(reply, dict) else ""
        full_base = b.git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", check=False) if base else ""
        full_head = b.git("rev-parse", "--verify", "--quiet", f"{head}^{{commit}}", check=False) if head else ""
        problem = valid_review(reply, full_base or base, full_head or head) if full_base and full_head else \
            "the sub-agent's reply names no commit of this branch"
        if not problem and "review-subagent.md" not in proof.get("prompt", ""):
            problem = "the builder did not give the sub-agent the review brief"
        if not problem and batch._run(["git", "merge-base", "--is-ancestor", full_head, final], b.wt,
                                      check=False).returncode:
            problem = "the reviewed head is not on the branch"
        if not problem and not any("diff" in said and full_base[:7] in said and full_head[:7] in said
                                   for said in proof.get("inputs", [])):
            problem = (f"the sub-agent's own tool calls show no diff of {full_base[:12]}..{full_head[:12]}, the range "
                       "it claims it read")
        entries.append({"round": n, "placement": "subagent", "base": full_base, "head": full_head, "seats": 1,
                        "findings": [] if problem else [{**f, "id": f"{n}-{f['id']}", "raw": f["id"]}
                                                        for f in reply.get("findings") or []],
                        "verdicts": [] if problem else [{**v, "id": raw_id(entries, v["id"])}
                                                        for v in reply.get("verdicts") or []],
                        "call": proof["call"], "why": problem})
    if not entries:
        why = "the builder's session started no reviewer sub-agent"
    return entries, why


def raw_id(reviews: list[dict], said: str) -> str:
    """A finding id as a sub-agent or the builder gave it, such as `f1`, as the record holds it: the newest review's
    finding of that id, `2-f1`, else the id as given. Each sub-agent numbers its own findings from 1."""
    found = [f["id"] for x in reviews for f in x.get("findings", []) if f.get("raw") == said or f["id"] == said]
    return found[-1] if found else said


def covered(b: Build, reviews: list[dict], final: str) -> str:
    """Why the reviews don't cover the final head, "" when they do. Only a proven or exempt review counts, and the
    counted ones must chain from the base commit to `final` with no gap: each starts at the base or where a counted
    one before it ended. A review of an older head, an unproven one or a missing link is rejected, whatever any
    session said."""
    reach, unproven = {b.base_sha}, ""
    for x in reviews:
        if x.get("why"):
            unproven = unproven or f"round {x['round']}'s review is not proven: {x['why']}"
            continue
        if x["base"] in reach:
            reach.add(x["head"])
    if final in reach:
        return ""
    return unproven or f"no proven review reaches the final head {final[:12]}"


def open_findings(reviews: list[dict], answers: dict[str, dict]) -> list[dict]:
    """The findings still open after the last review: an earlier finding stays open until a later round's verdict
    resolves it, and every finding of the last round is open, since nothing read past it, besides a minor one the
    builder declined, whose reason stands unless a reviewer reopens it."""
    resolved = {v["id"] for x in reviews for v in x.get("verdicts", []) if v.get("state") == "resolved"}
    reopened = {v["id"] for x in reviews for v in x.get("verdicts", []) if v.get("state") == "open"}
    left = []
    for x in reviews:
        for f in x.get("findings", []):
            said = answers.get(f["id"], {})
            if f["id"] in resolved:
                continue
            if f["severity"] == "minor" and said.get("action") == "declined" and f["id"] not in reopened:
                continue
            left.append(f)
    return left


# The fix round


def findings_file(b: Build, r: int, items: list[dict]) -> Path:
    """Write round r's findings for the builder, each with its id, and return the path."""
    lines = [f"# Round {r}: to fix or decline", ""]
    for f in items:
        place = f"{f.get('file', '')}:{f.get('line', 0)}" if f.get("file") else "no file"
        lines += [f"## {f['id']} ({f.get('severity', 'blocking')}, from {f.get('source', 'review')}) {place}",
                  f.get("what_goes_wrong", ""), *([f"Input: {f['input_that_shows_it']}"]
                                                  if f.get("input_that_shows_it") else []),
                  *([f"Smallest fix: {f['smallest_fix']}"] if f.get("smallest_fix") else []), ""]
    path = b.reports / f"findings-{r}.md"
    path.write_text("\n".join(lines), newline="\n")
    return path


def as_items(findings: list[list], prefix: str, source: str) -> list[dict]:
    """Check or walk findings as items for the builder, each blocking, with an id of its own."""
    return [{"id": f"{prefix}{n}", "severity": "blocking", "file": f[0], "line": f[1], "what_goes_wrong": f[2],
             "source": source} for n, f in enumerate(findings, 1)]


def fix_round(b: Build, r: int, items: list[dict]) -> dict[str, dict]:
    """Resume the builder's own session with round r's findings (prompts/build-fix.md) and wait for it to end; commit
    anything it left uncommitted. Returns its answer per id, each `fixed` or `declined` with a reason, which the record
    keeps; an id it left unanswered gets none."""
    path = findings_file(b, r, items)
    sources = sorted({item.get("source", "review") for item in items})
    prompt = batch.fill(cli.package_file("prompts", "build-fix.md"), round=r, findings_file=path, branch=b.branch,
                        trailer=b.trailer, source=" and ".join({"review": "a fresh reviewer", "checks": "the checks",
                                                                "walk": "the walk"}.get(s, s) for s in sources))
    with b.step(f"fix-{r}"):
        data, _ = b.agent("builder", prompt, f"fix-{r}", FIX_SCHEMA, resume=b.record.get("builder_session", ""),
                          kind="resume")
    commit_leftovers(b, f"edits the builder left uncommitted in fix round {r}")
    asked = {item["id"] for item in items}
    answers = {i: a for i, a in answers_of(reply_of(data)).items() if i in asked}
    b.record["answers"] += [{"round": r, **a} for a in answers.values()]
    b.save_record()
    return answers


# The test setup, told apart from the change
#
# A build's browser checks and walk run on a local stack whose faults are not the change's: a sign-in code that never
# arrives, a seeded persona on the wrong step, a leftover worker, a used-up sign-in limit. Sent to the builder as
# findings, each such fault cost a rebuild and a fresh walk, and five of them surfaced one at a time over a night
# (Calendar, 2026-12-18: 7 of 14 feature builds stopped on the setup, not their code). So, as Anthropic's harness for
# long-running agents smoke-tests the app before each session's work, a build first runs the map's browser checks on
# its base (setup_check); a failing browser check on the change is run again on the base (base_fails), since a check
# that fails there too is not the change's to fix; and a walker that cannot reach a flow for the setup says
# `walk: blocked`. Each ends the build blocked on the setup (SetupBroken), with no builder round spent on it.


class SetupBroken(Stop):
    """The test setup fails apart from the change: on the base, or where the walker could not reach a flow."""


SETUP_NEXT = ("tell the person the test setup is broken, with the failures above; fix the setup on the base first, "
              "then run `colony build` again under a new --name: no builder round can fix it")
BLOCKED_WALK = re.compile(r"walk:\s*blocked\b", re.I)
BLOCKED_LINE = re.compile(r"^\W*blocked:\s*(.+)", re.I | re.M)


def next_line(record: dict, status: str) -> str:
    """What the lead does next: SETUP_NEXT for a build the setup stopped, else the status's NEXT."""
    return SETUP_NEXT if record.get("setup_broken") else NEXT[status]


def setup_steps(b: Build, root: Path) -> list:
    """The built steps of the map in `root` with a browser check (journeys.proof_kind) that a `[journeys.runners]`
    glob runs, the local walk the setup check runs; none without a map or with `[build] setup = false`. A check no
    runner runs is left to the change's own Journey checks, so a map with no runner never blocks every build."""
    from colony import journeys

    if not settings(b.config)["setup"] or (mapped := journeys.load(b.config, root)) is None:
        return []
    found = journeys.read_settings(b.config)
    return [step for journey in mapped for step in journey.steps if step.status == "built" and any(
        is_browser(found, c) for c in step.checks)]


def is_browser(found, check) -> bool:
    """Whether a Journey check is a browser test a runner runs."""
    from colony import journeys

    return bool(check.test_path and (runner := journeys.runner_for(found, check.test_path))
                and journeys.proof_kind(check.test_path, runner) == "browser")


def setup_check(b: Build, root: Path, reuse: bool = True, only: set[str] | None = None) -> dict[str, dict]:
    """Run the setup's checks (setup_steps) in `root`, one build at a time on this computer, and return the ones that
    did not pass, by their `by`; with `only`, the steps that hold those checks, and those checks' results alone. With
    `reuse`, a check run on the same tree is not run again when it passed within `[build] setup_minutes`, or ended
    either way while this build waited for the check, so builds started together share one run; an older failure is
    never reused, as Bazel caches only passes: the setup may have been fixed since."""
    from colony import capacity, journeys

    steps = [step for step in setup_steps(b, root) if only is None or any(c.by in only for c in step.checks)]
    if not steps:
        return {}
    tree = batch._git(root, "rev-parse", "HEAD^{tree}")
    window, asked = settings(b.config)["setup_minutes"] * 60, time.time()
    with capacity.hold(f"{b.tag}-setup-check", 1, None, {"session": b.name, "command": "colony build setup check"}):
        runs = journeys.read_local_runs(b.config)  # this computer's: another's pass says nothing of this setup

        def kept(by: str) -> dict | None:
            same = [run for run in runs.get(by, []) if run.get("tree") == tree and not run.get("dirty")]
            newest = max(same, key=lambda run: run.get("at", 0), default=None)
            if not reuse or newest is None:
                return None
            if newest.get("at", 0) >= asked or newest.get("result") == "pass" and time.time() - newest["at"] < window:
                return newest
            return None

        results = {c.by: run for step in steps for c in step.checks if c.test_path and (run := kept(c.by))}
        todo = [step for step in steps if not all(c.by in results for c in step.checks if c.test_path)]
        results.update(journeys.run_checks(b.config, root, todo) if todo else {})
    return {by: entry for by, entry in results.items() if entry["result"] != "pass" and (only is None or by in only)}


def setup_text(failing: dict[str, dict]) -> str:
    """The setup's failing checks in one line, each with its result, why and log."""
    return "; ".join(f"{by} {entry['result']}" + "".join(f" ({part})" for part in (entry.get("why"), entry.get("log"))
                                                       if part) for by, entry in failing.items())


def base_checkout(b: Build) -> Path:
    """The build's own worktree of the base, made and installed the first time, so the base is checked on the base's
    packages and the walk's worktree never moves off the change."""
    if not b.base_wt.exists():
        batch.add_worktree(b.root, b.base_wt, "--detach", start=b.base_sha)
        b.install(b.base_wt, here=True)
    return b.base_wt


def preflight(b: Build) -> None:
    """Before the builder starts: run the setup check on the base, in the build's own worktree while it still stands
    at the base, else in a worktree of the base (base_checkout). A failure ends the build before any session is
    spent."""
    with b.step("setup"):
        root = b.wt if b.head() == b.base_sha else None  # a --from branch: check the base itself
        if root is None and not setup_steps(b, b.wt):
            return
        failing = setup_check(b, root or base_checkout(b))
    b.record["setup"] = {"head": b.base_sha, "failing": failing}
    b.save_record()
    if failing:
        raise SetupBroken(f"the browser checks fail on the base {b.base_sha[:12]} before any change: "
                          f"{setup_text(failing)}")


def base_fails(b: Build, failing: list[Finding]) -> dict[str, dict]:
    """When browser checks failed on the change, run those same checks again on the base, never reusing a pass, since
    the setup can break during a build; return the ones that fail there too. A check the base does not have, or whose
    test it does not hold, is new with the change, so its failure is the change's; so is a unit check's."""
    from colony import journeys

    found = journeys.read_settings(b.config)
    named = {c.by for step in setup_steps(b, b.wt) for c in step.checks if is_browser(found, c)
             and any(f"journey check {c.by};" in f.text for f in failing)}
    if not named:
        return {}
    with b.step("setup-base"):
        root = base_checkout(b)
        mapped = journeys.load(b.config, root) or []
        held = {c.by for journey in mapped for step in journey.steps for c in step.checks if c.by in named
                and (root / c.test_path).is_file() and journeys.holds_name(root, c)}
        return setup_check(b, root, reuse=False, only=held) if held else {}


def subsumed(config: dict, cmd: str, planned: str, areas: list[str] | None) -> bool:
    """Whether a plan's check is the project's own area check (`[project] fast_check` or `checks` with `{areas}`) for
    some areas, while the planned run already runs that check for every area the change touches. Run alone, it
    narrows the areas, and a check script that refuses a change outside them fails in no time: Calendar's refused
    `backend --fast` on a change to web and ops, and the builder spent 8 to 22 minutes on it (2026-12-18)."""
    every, word = set(batch.check_areas(config)), config.get("checks", {}).get("all") or ""
    covered = set(areas or ())
    if word and covered == every:
        covered.add(word)  # the planned run named them all as `[checks] all` (batch.check_command)
    for template in (config["project"].get("fast_check"), config["project"].get("checks")):
        prefix = template.split("{areas}")[0] if template and "{areas}" in template else ""
        if not prefix.strip() or batch.check_command(config, template, areas) not in planned:
            continue
        pattern = re.escape(template).replace(re.escape("{areas}"), r"(?P<areas>\S+(?:\s+\S+)*?)")
        if (found := re.fullmatch(pattern, cmd.strip())) and set(found["areas"].split()) <= covered:
            return True
    return False


# The walk


# What the build adds to the batch's walker prompt: a flow the setup keeps out of reach is blocked, never failed, so
# it ends the build on the setup instead of going to the builder as a fix (pstack's verification skills: an
# unreachable feature is reported with its missing prerequisite, never as a pass).
WALK_BLOCKED = """

When the local setup, not this change, keeps a flow out of reach (the stack does not start, a sign-in code or email
never arrives, a persona link lands on another step, a service the app needs is down, a rate limit is used up), the
first line is `walk: blocked` instead, and each cause gets its own line `blocked: <what is missing> — <how you
know>`. Use it only for the setup: a screen of this change that is wrong, broken or missing is `walk: fail`."""


def walk_result(text: str) -> str | None:
    """A walk report's result: `walk: blocked` on its first line (WALK_BLOCKED), else batch.parse_walk's pass or
    fail."""
    return "blocked" if BLOCKED_WALK.match(batch._first_line(text)) else batch.parse_walk(text)


def walk(b: Build, n: int, head: str) -> dict | None:
    """Walk the Journey steps the change feeds, by the batch's walker on its own worktree at `head`
    (batch.walker_prompt), and return the walk's entry: its result, its failures and the steps it walked. None when
    no step is fed, or the project has no map or turns the walk off. A service change that feeds a step's checks or
    the files its runs executed walks it as a screen change does."""
    from colony import journeys

    changed = b.git("diff", "--name-only", f"{b.base_sha}..{head}").splitlines()
    fed = plan_steps(b, changed)
    if not settings(b.config)["walk"] or journeys.load(b.config, b.wt) is None or not fed:
        return None
    with b.step(f"walk-{n}"):
        batch.walk_checkout(b, head)
        report = b.reports / f"walk-{n}.md"
        batch.run_agent(b, "walker", batch.walker_prompt(b, n, head, changed) + WALK_BLOCKED, b.walk_wt,
                        f"walk-r{n}", report, walk_result, add_dirs=[b.reports], model=batch.walk_model(b))
        batch.record_step_walks(b, n)
    text = report.read_text(errors="replace") if report.exists() else ""
    for path in b.reports.glob(f"walk-r{n}*.jsonl"):
        if path.name not in b.sessions_seen:
            b.sessions_seen.add(path.name)
            b.record["sessions"].append(session_entry(path, "walker", "new"))
    result = walk_result(text) or "fail"
    if result == "blocked":
        why = "; ".join(BLOCKED_LINE.findall(text)) or f"the walker gave no reason; read {report}"
        b.record["walks"].append({"run": n, "head": head, "steps": fed, "result": result, "findings": [],
                                  "blocked": why})
        b.save_record()
        raise SetupBroken(f"the walker could not reach the flows on the local setup: {why}")
    entry = {"run": n, "head": head, "steps": fed, "result": result,
             "findings": [list(f) for f in batch.parse_walk_failures(text)] if result != "pass" else []}
    if result != "pass" and not entry["findings"]:
        entry["findings"] = [["", 0, f"the walk failed; read {report}"]]
    b.record["walks"].append(entry)
    b.save_record()
    return entry


def walk_covers(b: Build, final: str) -> tuple[bool, str]:
    """Whether the walk the change needs covers the final head: no step fed needs none; else a passing walk at the
    final head, or at an earlier head when nothing after it feeds a step."""
    from colony import journeys

    mapped = journeys.load(b.config, b.wt) if settings(b.config)["walk"] else None
    changed = b.git("diff", "--name-only", f"{b.base_sha}..{final}").splitlines()
    if mapped is None or not journeys.changed_steps(mapped, changed):
        return True, "no Journey step is fed" if mapped is not None else "no walk: the project has no Journey map"
    for x in reversed(b.record["walks"]):
        if x["result"] != "pass":
            return False, f"the walk at {x['head'][:12]} failed"
        later = b.git("diff", "--name-only", f"{x['head']}..{final}").splitlines()
        if x["head"] == final or not journeys.changed_steps(mapped, later):
            return True, f"walked {', '.join(x['steps'])} at {x['head'][:12]}: pass"
    return False, "the steps the change feeds were not walked"


# The loop


def failing_checks(b: Build, head: str) -> list[list]:
    """The findings of the last check run when it ran on `head` and failed; none otherwise."""
    last = b.record["checks"][-1] if b.record["checks"] else {}
    return last.get("findings") or [] if last.get("head") == head and last.get("result") != "pass" else []


def after_fix(b: Build, head: str) -> str:
    """After a session changed the branch: push it, and run the checks on its new head. Returns the new head."""
    new = b.head()
    if new != head:
        push(b)
        run_checks(b, len(b.record["checks"]) + 1)
    return new


def review_loop(b: Build, flags: list[str]) -> dict[str, dict]:
    """Review, fix and read the fix, at most MAX_ROUNDS review rounds, the checks and the walk beside them. Round 1
    reads the whole change, and a later round only the fix. A round whose change the rule exempts (exemption) records
    the exemption instead. The round's findings, failing checks and a failing walk go back to the builder's own
    session (fix_round); a later round runs when one of them was blocking or the fix changed code the rule doesn't
    exempt. Returns the builder's answers by finding id."""
    answers: dict[str, dict] = {}
    seats = 2 if flags else 1
    base, r = b.base_sha, 1
    while True:
        head = b.head()
        if why := exemption(b.config, b.wt, base, head):
            x = {"round": r, "placement": "rule", "base": base, "head": head, "exempt": why, "findings": [],
                 "verdicts": [], "why": ""}
            b.record["reviews"].append(x)
        else:
            earlier = [f for y in b.record["reviews"] for f in y.get("findings", [])]
            x = review_round(b, r, base, head, earlier, answers, seats)
        walked = walk(b, r, head) if r == 1 or not walk_covers(b, head)[0] else None
        if x["why"]:
            return answers  # not proven: the verdict says so
        still = open_findings(b.record["reviews"], answers)
        items = ([{**f, "source": "review"} for f in x["findings"] if f in still]
                 + as_items(failing_checks(b, head), "c", "checks")
                 + as_items((walked or {}).get("findings") or [], "w", "walk"))
        if not items or r == MAX_ROUNDS:
            return answers
        answers.update(fix_round(b, r, items))
        new = after_fix(b, head)
        blocking = any(item["severity"] == "blocking" for item in items)
        if not blocking and new == head:
            return answers  # minor findings declined or left, and nothing changed: nothing more to read
        if not blocking and (why := exemption(b.config, b.wt, head, new)):
            b.record["reviews"].append({"round": r + 1, "placement": "rule", "base": head, "head": new,
                                        "exempt": why, "findings": [], "verdicts": [], "why": ""})
            return answers
        base, r = head, r + 1


def subagent_loop(b: Build) -> dict[str, dict]:
    """The sub-agent placement: read the reviews the builder's sub-agents returned from its own stream
    (subagent_reviews), and when they don't cover the final head, or the checks fail on it, resume the builder once
    with what is missing, then read them again. The walk follows. Returns the builder's answers by finding id."""
    answers: dict[str, dict] = {}
    for attempt in (1, 2):
        events = [e for path in sorted(b.reports.glob("build*.jsonl")) + sorted(b.reports.glob("prove*.jsonl"))
                  for e in read_stream(path)]
        final = b.head()
        reviews, why = subagent_reviews(b, events, final)
        b.record["reviews"] = reviews
        for reply in (b.record.get("report") or {}, *b.record.get("proved", [])):
            answers.update({raw_id(reviews, i): {**a, "id": raw_id(reviews, i)} for i, a in answers_of(reply).items()})
        why = why or covered(b, reviews, final)
        failing = failing_checks(b, final)
        if (not why and not failing) or attempt == 2:
            b.record["subagent_proof"] = why or "covers the final head"
            break
        asks = [f"code found no proof that a reviewer sub-agent read your change up to {final}: {why}. Start one "
                f"sub-agent with the Task tool and the prompt `Read the review brief at "
                f"{b.reports / 'review-subagent.md'} and follow it.`, giving it the range from the last head a review "
                f"read, or from {b.base_sha} when none did, to the head you end on"] if why else []
        if failing:
            asks.append(f"the checks fail on {final[:12]}: {findings_file(b, 1, as_items(failing, 'c', 'checks'))} "
                        "names each failure; fix them, then have a reviewer sub-agent read that fix")
        with b.step("prove"):
            data, _ = b.agent("builder", "Round 2: " + "; and ".join(asks) + ". Fix or decline what it finds, commit, "
                              "and end with your report.", "prove", REPORT_SCHEMA,
                              resume=b.record.get("builder_session", ""), kind="resume")
        commit_leftovers(b, "edits the builder left uncommitted while proving its review")
        b.record.setdefault("proved", []).append(reply_of(data))
        after_fix(b, final)
    b.record["answers"] = [{"round": 0, **a} for a in answers.values()]
    walk(b, 1, b.head())
    return answers


def verdict(b: Build, flags: list[str], answers: dict[str, dict]) -> tuple[str, str]:
    """The run's status and why, from what code itself checked at the final head: the checks pass on it, the reviews
    chain to it (covered), no blocking finding is left open (open_findings), the walk it needs covers it
    (walk_covers), and the work is not risk-flagged, which waits for the person's yes. Never from a session's
    say-so."""
    final = b.head()
    last = b.record["checks"][-1] if b.record["checks"] else {}
    if last.get("head") != final:
        return BLOCKED, f"the checks did not run on the final head {final[:12]}"
    if last.get("result") == "skipped" and not exemption(b.config, b.wt, b.base_sha, final):
        return BLOCKED, ("no check ran on the final head: the plan names none and `[checks]` plans none for this "
                         "change, so nothing shows it works")
    if last.get("result") not in ("pass", "skipped"):
        return BLOCKED, f"the checks {last.get('result')} on the final head: {last.get('line', '')}"
    if why := covered(b, b.record["reviews"], final):
        said = b.record.get("subagent_proof") if b.placement == "subagent" and not b.record.get("risk") else ""
        return BLOCKED, f"no proven review covers the final head: {said or why}"
    left = open_findings(b.record["reviews"], answers)
    if blocking := [f for f in left if f["severity"] == "blocking"]:
        return PERSON, (f"{len(blocking)} blocking finding(s) still open after {len(b.record['reviews'])} review "
                        f"round(s), the most a build runs, so a third round is the person's call "
                        f"({blocking[0]['id']}: {blocking[0]['what_goes_wrong'][:160]})")
    walked, said = walk_covers(b, final)
    if not walked:
        return BLOCKED, f"the walk does not cover the final head: {said}"
    flags = list(dict.fromkeys(flags + risk_flags(b.config, b.wt, b.base_sha, final)))  # a fix may bring risk in
    b.record["risk"] = flags
    if flags := needs_yes(flags):
        seats = max((x.get("seats", 1) for x in b.record["reviews"]), default=0)
        return PERSON, (f"risk-flagged ({'; '.join(flags[:3])}): {seats} reviewer(s) a round, the walk: {said}; "
                        "it waits "
                        "for the person's yes")
    checked = "the checks pass" if last.get("result") == "pass" else "no check applies to a docs-only change"
    return READY, (f"{checked} and a proven review covers the final head"
                   + (f"; {len(left)} minor finding(s) left open, listed" if left else ""))


# The evidence record


def evidence(b: Build, status: str, why: str, answers: dict[str, dict], flags: list[str]) -> str:
    """The one evidence record, the pull request's body: the status, the person's words, the cards, each check run,
    review and walk with the head it covers, every finding with the builder's answer, and the measurements."""
    final = b.head() if b.wt.exists() else ""
    rec = b.record
    lines = [f"status: {status}: {why}", "", f"next: {next_line(b.record, status)}", "",
             *[f"> {line}" for line in b.plan.request.splitlines()], "", "## Cards"]
    lines += [f"- {c.title}" + (f" (Closes #{c.issue})" if c.issue else "") for c in b.plan.cards]
    lines += ["", f"## Proof at the final head `{final[:12]}`", "", "| Step | Range or head | Result |",
              "| --- | --- | --- |"]
    for x in rec["checks"]:
        lines.append(f"| checks {x['run']} | `{x['head'][:12]}` | {x['result']}: {x['line'][:120]} |")
    for x in rec["reviews"]:
        what = x.get("exempt") or (f"{len(x['findings'])} finding(s)" + (f", not proven: {x['why']}" if x.get("why")
                                                                         else ", proven"))
        who = {"rule": "exempt by rule", "subagent": "sub-agent", "session": f"{x.get('seats', 1)} reviewer(s)"}
        lines.append(f"| review {x['round']} ({who[x['placement']]}) | `{x['base'][:12]}..{x['head'][:12]}` | "
                     f"{what} |")
    for x in rec["walks"]:
        lines.append(f"| walk {x['run']} ({', '.join(x['steps'])}) | `{x['head'][:12]}` | {x['result']} |")
    lines += ["", f"Risk: {'; '.join(flags) if flags else 'not flagged'} (`[build] risk`: "
                  f"{json.dumps(settings(b.config)['risk'])})."]
    found = [f for x in rec["reviews"] for f in x.get("findings", [])]
    if found:
        lines += ["", "## Findings", ""]
        left = {f["id"] for f in open_findings(rec["reviews"], answers)}
        for f in found:
            said = answers.get(f["id"])
            lines.append(f"- {f['id']} ({f['severity']}) `{f['file']}:{f.get('line', 0)}` — {f['what_goes_wrong']}"
                         + (f" — builder: {said['action']}: {said['reason']}" if said else "")
                         + (" — open" if f["id"] in left else " — closed"))
    totals = rec["totals"] = session_totals(rec["sessions"])
    ready = f"{rec['ready_seconds']} s" if rec["ready_seconds"] is not None else "empty, since it is not ready"
    lines += ["", "## Measurement", "", f"- seconds from the request: draft {rec['draft_seconds']}, ready {ready}",
              *[f"- {s['label']} ({s['role']}, {s['kind']}): {s['turns']} turns, {s['seconds']} s reported, "
                f"this run's own tokens {tokens_text(s['tokens'])}; the session so far {dollars(s['dollars'])}"
                + "".join(f"; sub-agent {x['seconds']} s, {x['tool_calls']} tool calls, {tokens_text(x['tokens'])}"
                          for x in s["subagents"].values()) for s in rec["sessions"]],
              f"- the build: {totals['sessions']} session(s), {dollars(totals['dollars'])} and tokens "
              f"{tokens_text(totals['tokens'])}, each session's last reported totals, resumes not added again"
              + (" (partial: a session reported no totals)" if totals["partial"] else "")
              + (f"; within it {totals['subagents']['count']} sub-agent(s), {totals['subagents']['seconds']} s of "
                 f"their time, longest {totals['subagents']['longest_seconds']} s, tokens "
                 f"{tokens_text(totals['subagents']['tokens'])}" if totals["subagents"]["count"] else ""),
              f"- GitHub, before this record: {len(rec['github'])} calls, {sum(c['write'] for c in rec['github'])} "
              f"writes, {sum(issue_comment(c['call']) for c in rec['github'])} issue comments; this record and, when "
              f"ready, the ready mark follow; pushes {rec['pushes']}; retries {rec['retries']}",
              f"- interventions through colony build: {len(rec['interventions'])}; the lead's conversation with the "
              "person is not counted",
              f"- record: `{b.reports / 'record.json'}`", "", b.trailer, ""]
    return "\n".join(lines)


def session_totals(sessions: list[dict]) -> dict:
    """The build's dollars and tokens: per session, the last figures Claude Code reported for it, since a resumed
    session reports the whole session's cost and `modelUsage` so far, never a build and its resume added together;
    then summed over the sessions, a retry being a session of its own. A session whose last run reported no
    `modelUsage` counts its runs' own tokens instead, and one with no dollars, and that fallback, mark it partial.
    Its sub-agents' count, tokens and seconds are listed too, already inside their session's reported totals."""
    last: dict[str, dict] = {}
    for n, s in enumerate(sessions):
        last[s.get("session_id") or f"run-{n}"] = s
    tokens, dollars, partial = usage_of({}), 0.0, False
    for key, s in last.items():
        runs = [r for n, r in enumerate(sessions) if (r.get("session_id") or f"run-{n}") == key]
        used = s.get("session_tokens") or None
        if used is None:
            partial = True
            used = {name: sum(r["tokens"][name] for r in runs) for name in USAGE_KEYS}
        for name in USAGE_KEYS:
            tokens[name] += used[name]
        if isinstance(s.get("dollars"), (int, float)):
            dollars += s["dollars"]
        else:
            partial = True
    subs = [x for s in sessions for x in s.get("subagents", {}).values()]
    return {"tokens": tokens, "dollars": round(dollars, 4), "sessions": len(last), "partial": partial,
            "subagents": {"count": len(subs),
                          "tokens": {name: sum(x["tokens"][name] for x in subs) for name in USAGE_KEYS},
                          "seconds": round(sum(x["seconds"] or 0 for x in subs), 1),
                          "longest_seconds": max((x["seconds"] or 0 for x in subs), default=0)}}


def tokens_text(tokens: dict) -> str:
    """Token counts as a person reads them."""
    return ", ".join(f"{name.replace('_', ' ')} {tokens.get(name, 0):,}" for name in USAGE_KEYS)


def dollars(amount) -> str:
    """Reported dollars, or `$? (not reported)`."""
    return f"${amount:.2f}" if isinstance(amount, (int, float)) else "$? (not reported)"


def issue_comment(call: str) -> bool:
    """Whether a logged gh call writes an issue or pull request comment."""
    return call in ("issue comment", "pr comment") or bool(re.fullmatch(r"api repos/[^ ]+/issues/N/comments", call))


def finish(b: Build, status: str, why: str, answers: dict[str, dict], flags: list[str]) -> str:
    """Write the evidence record on the pull request, mark it ready only on READY, and close the record."""
    from colony import wait

    pr = b.record.get("pr") or {}
    if status == READY:
        b.record["ready_seconds"] = b.seconds()  # proof is complete now; marking it on GitHub follows
    if pr.get("number"):
        with b.step("evidence"):
            body = b.reports / "evidence.md"
            try:
                held = pr_state(b, pr["number"])
                final = b.head()
                if status == READY and held.get("headRefOid") != final:
                    status, why = BLOCKED, (f"GitHub's head of the pull request, {str(held.get('headRefOid'))[:12]}, "
                                            f"is not the final head code checked and reviewed, {final[:12]}")
                    b.record["ready_seconds"] = None
                body.write_text(evidence(b, status, why, answers, flags), newline="\n")
                b.gh("api", "-X", "PATCH", f"repos/{b.project['repo']}/pulls/{pr['number']}", "-f",
                     f"body={body.read_text()}")
                if status == READY:
                    batch.record_gate(b)  # the gate record the ready guard reads, at the exact reviewed head
                    review_status(b, final, pr)
                    b.gh("pr", "ready", str(pr["number"]), "--repo", b.project["repo"])
                    b.record["ready_at"] = now()
                elif not held.get("isDraft", True):  # marked ready by anything but code: take it back
                    b.gh("pr", "ready", str(pr["number"]), "--repo", b.project["repo"], "--undo")
                    b.record["ready_undone"] = now()
            except (wait.GhError, OSError, ValueError) as e:
                status, why = BLOCKED, f"GitHub refused the evidence record or the ready mark: {e}"
                b.record["ready_seconds"] = None
    elif status == READY:  # no pull request to mark: nothing is ready
        status, why, b.record["ready_seconds"] = BLOCKED, "no pull request was opened", None
    b.record.update(status=status, why=why, next=next_line(b.record, status), ended=now(), seconds=b.seconds(),
                    totals=session_totals(b.record["sessions"]),
                    final_head=b.head() if b.wt.exists() else "",
                    interventions_note=INTERVENTIONS_NOTE)
    b.record["interventions"] += read_interventions(b)
    b.state.update(result=f"{status}: {why}", running={}, pids=[])
    b.save()
    b.save_record()
    return status


def review_status(b: Build, sha: str, pr: dict) -> None:
    """Post REVIEW_CONTEXT as a success on the exact commit code checked and had reviewed. GitHub binds a commit status
    to its commit, so any later push leaves the pull request's new head without it: with REVIEW_CONTEXT required on
    the base (`colony safety protect`), GitHub itself refuses the merge until a new build proves the new head, with no
    one running `--status`."""
    b.gh("api", "-X", "POST", f"repos/{b.project['repo']}/statuses/{sha}", "-f", "state=success",
         "-f", f"context={REVIEW_CONTEXT}", "-f", f"target_url={pr.get('url') or ''}",
         "-f", "description=checks and an independent review cover this exact commit")
    b.record["review_status"] = {"context": REVIEW_CONTEXT, "sha": sha, "at": now()}


INTERVENTIONS_NOTE = ("counts only what reached `colony build` (--pause, --go-on, --stop); what the person says to the "
                      "lead is not counted")


def pr_state(b: Build, number) -> dict:
    """The pull request's head commit and draft state as GitHub holds them now."""
    found = json.loads(b.gh("pr", "view", str(number), "--repo", b.project["repo"], "--json", "headRefOid,isDraft")
                       or "{}")
    return found if isinstance(found, dict) else {}


def read_interventions(b: Build) -> list[dict]:
    """The interventions `--pause`, `--go-on` and `--stop` noted for this build while it ran."""
    path = b.reports / "interventions.jsonl"
    try:
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def crashed(b: Build, error: Exception) -> str:
    """For an exception no step expected: keep its traceback in crash.txt beside the record and in the record, and
    say where, and where the builder's work stays: code removes nothing, so its branch and worktree keep every
    commit."""
    import traceback

    text = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    path = b.reports / "crash.txt"
    with contextlib.suppress(OSError):
        b.reports.mkdir(parents=True, exist_ok=True)
        path.write_text(text, newline="\n")
    b.record["traceback"] = text
    kept = f"the builder's work stays on {b.branch} in {b.wt}" if b.wt.exists() else "no worktree was made yet"
    return (f"Colony itself failed: {type(error).__name__}: {error}; its traceback is in {path}, and {kept}. This is "
            "a Colony bug, not the work's")


def run(b: Build) -> str:
    """Run one build from its plan to one of STATUSES, recording every step; see the module's docstring."""
    flags: list[str] = []
    answers: dict[str, dict] = {}
    try:
        prepare(b)
        preflight(b)
        (b.plan,) = split(b.plan)  # one builder for the whole plan: the seam for a parallel path (split)
        report = builder(b)
        commit_leftovers(b, "edits the builder left uncommitted")
        if b.head() == b.base_sha:
            said = report.get("summary") or "no report"
            return finish(b, BLOCKED, f"the builder committed nothing ({report.get('status', 'no status')}: "
                                      f"{said[:200]})", answers, flags)
        run_checks(b, 1)
        push(b)
        open_draft(b)
        flags = risk_flags(b.config, b.wt, b.base_sha, b.head())
        b.record["risk"] = flags
        if b.placement == "subagent" and not flags:
            answers = subagent_loop(b)
        else:
            if b.placement == "subagent":
                b.record["placement_note"] = "risk-flagged: two code-run reviewers instead of the sub-agent"
            answers = review_loop(b, flags)
        status, why = verdict(b, flags, answers)
        return finish(b, status, why, answers, b.record.get("risk") or flags)
    except SetupBroken as e:
        b.record["setup_broken"] = str(e)
        return finish(b, BLOCKED, f"the test setup is broken, not the change: {e}", answers, flags)
    except (Stop, cli.ColonyError) as e:
        return finish(b, BLOCKED, f"stopped: {e}", answers, flags)
    except Exception as e:  # anything else still ends the record, so --status and --follow see the build ended
        return finish(b, BLOCKED, crashed(b, e), answers, flags)
    finally:
        with b.lock:
            b.state["running"] = {}
            b.save()


# Watching and steering a running build


def find_reports(config: dict, name: str) -> Path:
    """A build's reports folder on this computer, by its name."""
    project = config["project"]
    path = Path(project["worktrees"]).expanduser() / f"{project['name']}-build-{name}-reports"
    if not path.is_dir():
        raise cli.ColonyError(f"no build {name} on this computer: its reports would be at {path}")
    return path


def state_of(folder: Path) -> dict:
    """A build's state.json, or an empty dict."""
    try:
        return json.loads((folder / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def resume_line(config: dict, folder: Path) -> str:
    """The command that opens the builder's session in a terminal, to watch it or take it over: its worktree, its
    account's settings folder and its session id, read from the build's own stream log."""
    record = {}
    with contextlib.suppress(OSError, ValueError):
        record = json.loads((folder / "record.json").read_text())
    sid = record.get("builder_session") or session_id(read_stream(folder / "build.jsonl"))
    if not sid:
        return "the builder's session has not started yet"
    account = (record.get("builder_account") or [None, ""])[1] or \
        config["accounts"].get(record.get("account", ""), {}).get("config_dir", "")
    env = f"CLAUDE_CONFIG_DIR={shlex.quote(account)} " if account and not cli.is_default_dir(account) else ""
    return f"cd {shlex.quote(record.get('worktree', ''))} && {env}claude --resume {sid}"


def recheck(config: dict, folder: Path, record: dict) -> str:
    """For a build that ended ready: read the pull request's head on GitHub, and when it is no longer the head code
    checked and reviewed, such as after a commit pushed later, take the ready mark back, record the build as blocked,
    and say so. "" when it still holds, or the build did not end ready."""
    from colony import wait

    pr = record.get("pr") or {}
    if record.get("status") != READY or not pr.get("number") or not record.get("final_head"):
        return ""
    repo = config["project"]["repo"]
    try:
        held = json.loads(wait.gh("pr", "view", str(pr["number"]), "--repo", repo, "--json", "headRefOid,isDraft")
                          or "{}")
    except (wait.GhError, ValueError) as e:
        return f"GitHub could not be read to check the pull request's head, so ready is not confirmed: {e}"
    if held.get("headRefOid") == record["final_head"]:
        return ""
    if not held.get("isDraft", True):
        wait.gh("pr", "ready", str(pr["number"]), "--repo", repo, "--undo")
    why = (f"the pull request's head moved to {str(held.get('headRefOid'))[:12]} after the review of "
           f"{record['final_head'][:12]}, so it is a draft again")
    record.update(status=BLOCKED, why=why, next=NEXT[BLOCKED], ready_seconds=None, ready_withdrawn=now())
    (folder / "record.json").write_text(json.dumps(record, indent=1, default=str), newline="\n")
    state = state_of(folder)
    state["result"] = f"{BLOCKED}: {why}"
    (folder / "state.json").write_text(json.dumps(state, indent=2), newline="\n")
    return f"ready withdrawn: {why}"


def note_intervention(folder: Path, what: str) -> None:
    """Note an intervention for the running build, which adds it to its record when it ends."""
    with (folder / "interventions.jsonl").open("a") as out:
        out.write(json.dumps({"at": now(), "what": what}) + "\n")


def follow(folder: Path, out=None, poll: float = 0.5, once: bool = False) -> int:
    """Print a build's live log as it comes, one short line per step, tool call and message, until the build ends:
    what a pane or the dashboard follows."""
    out = out or sys.stdout
    positions: dict[Path, int] = {}
    while True:
        for path in sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime):
            if path.name == "interventions.jsonl":
                continue
            with path.open(errors="replace") as handle:
                handle.seek(positions.get(path, 0))
                for line in handle:
                    if shown := shown_line(path.stem, line):
                        print(shown, file=out, flush=True)
                positions[path] = handle.tell()
        state = state_of(folder)
        if once or state.get("result"):
            if state.get("result"):
                print(f"result: {state['result']}", file=out, flush=True)
            return 0
        time.sleep(poll)


def shown_line(label: str, line: str) -> str:
    """One stream event as a short line for `--follow`: a tool call, a message's first words, or the result."""
    try:
        data = json.loads(line)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    who = f"{label}{' (sub-agent)' if data.get('parent_tool_use_id') else ''}"
    if data.get("type") == "assistant":
        parts = []
        for part in parts_of(data):
            if isinstance(part, dict) and part.get("type") == "tool_use":
                args = part.get("input") or {}
                parts.append(f"{part.get('name')}: {str(args.get('command') or args.get('file_path') or '')[:100]}")
            elif isinstance(part, dict) and part.get("type") == "text" and part.get("text", "").strip():
                parts.append(part["text"].strip().splitlines()[0][:140])
        return "\n".join(f"{who}: {p}" for p in parts)
    if data.get("type") == "result":
        return f"{who}: ended, {data.get('num_turns')} turns, ${data.get('total_cost_usd')}"
    return ""


def signal_pids(pids, signum) -> int:
    """Send a signal to each running agent's process group; return how many it reached."""
    reached = 0
    for pid in pids:
        with contextlib.suppress(OSError, ProcessLookupError):
            os.killpg(int(pid), signum)
            reached += 1
    return reached


def control(config: dict, args) -> int:
    """`colony build --status|--follow|--pause|--go-on|--stop <name>`: act on a build running on this computer."""
    name = args.status or args.follow or args.pause or args.go_on or args.stop
    folder = find_reports(config, name)
    state = state_of(folder)
    if args.follow:
        return follow(folder)
    if args.status:
        record = {}
        with contextlib.suppress(OSError, ValueError):
            record = json.loads((folder / "record.json").read_text())
        if withdrawn := recheck(config, folder, record):
            state = state_of(folder)
            print(f"build {name}: {withdrawn}")
        print(f"build {name}: {state.get('result') or 'running, step ' + str(state.get('step', 'starting'))}")
        if record.get("next"):
            print(f"next: {record['next']}")
        print(f"live log: {folder}/*.jsonl, or `{cli.NAME} build --follow {name}`")
        print(f"builder's session in a terminal: {resume_line(config, folder)}")
        if record.get("pr"):
            print(f"pull request: {record['pr'].get('url')}")
        return 0
    if state.get("result"):
        print(f"build {name} already ended: {state['result']}")
        return 1
    if portable.WINDOWS:
        print(f"{cli.NAME} build --{'pause' if args.pause else 'go-on' if args.go_on else 'stop'} works on macOS and "
              "Linux: on Windows, press Ctrl-C in the window that runs the build")
        return 2
    if args.stop:
        if not state.get("pid"):
            print(f"build {name} names no process to stop yet")
            return 1
        note_intervention(folder, "stop")
        os.kill(int(state["pid"]), signal.SIGTERM)  # the build stops every agent it runs (batch.stop_on_signal)
        print(f"build {name}: asked to stop. Take the builder over with: {resume_line(config, folder)}")
        return 0
    signum, what = (getattr(signal, "SIGSTOP", 0), "pause") if args.pause else (getattr(signal, "SIGCONT", 0), "go on")
    note_intervention(folder, what)
    reached = signal_pids(state.get("pids") or [], signum)
    print(f"build {name}: {what} sent to {reached} running agent(s)" + (
        f". Its step's clock keeps running; `{cli.NAME} build --go-on {name}` goes on" if args.pause else ""))
    return 0


# The command


def plan_text(b: Build) -> str:
    """A dry run's description: the branch, the account, each session's command with its flags, the rules, and the
    builder's brief."""
    base = f"origin/{b.project['base']}"
    flags = session_flags(b.config, "builder", REPORT_SCHEMA, subagent=b.placement == "subagent")

    def show_cmd(cmd: list[str]) -> str:  # a schema's JSON shown cut
        return shlex.join([part if len(part) < 120 else part[:60] + "…" for part in cmd])

    builder_cmd = batch.claude_cmd(b.config, "builder", "<read the brief>", [b.reports], "", flags)
    lines = [f"colony build {b.name}: dry run, nothing runs. Sessions run as {b.account[0]}.", "",
             f"  branch   {b.branch} from {b.start}, in {b.wt}",
             f"  size     {b.size}: {b.record.get('size_why', '')}",
             f"  reports  {b.reports} (record.json, every session's live log)",
             f"  builder  $ {show_cmd(builder_cmd)}",
             "  checks   the scoped check for the change ([checks] scope), then each card's checks, through the "
             "ledger",
             f"  draft    git push, then one draft pull request into {b.project['base']}",
             f"  review   {b.placement}: " + (
                 "$ " + show_cmd(batch.claude_cmd(b.config, "reviewer", "<read the review brief>", [b.reports], "",
                                                  session_flags(b.config, "reviewer", REVIEW_SCHEMA)))
                 if b.placement == "session" else "a sub-agent inside the builder's session, proven from its stream"),
             "  exempt   only a change with no code path and no risk path touched (docs, Python comments)",
             f"  risk     {json.dumps(settings(b.config)['risk'])}: two reviewers, the walk, and the person's yes",
             f"  fixes    the same builder session, resumed; {MAX_ROUNDS} review rounds at most",
             "  walk     the Journey steps the change feeds, by the batch's walker",
             "  ready    only when the checks and a proven review cover the final head", "",
             "--- brief (base commit filled in at the start)",
             batch.fill(cli.package_file("prompts", "build-brief.md"), project=b.tag, checkout=b.wt, branch=b.branch,
                        base_sha=f"<{base} at the start>", base=b.start, request=b.plan.request,
                        constraints=constraints_text(b.plan), cards=cards_text(b.plan), trailer=b.trailer,
                        review_rule="<the review rule for the placement>", fan_out=fan_out_rule(b))]
    return "\n".join(lines)


def run_build(config: dict, args) -> int:
    """Run `colony build`: a control flag acts on a running build (control); else the plan runs from start to one of
    STATUSES (run), printing its final line, `colony build <name>: <status>: <why>. <pull request>`, and exiting
    EXIT[status]."""
    if any(getattr(args, key, None) for key in ("status", "follow", "pause", "go_on", "stop")):
        return control(config, args)
    if not getattr(args, "plan", None) and not getattr(args, "request", None) and not getattr(args, "last_request", False):
        raise cli.ColonyError(f"`{cli.NAME} build` needs a plan file, `{cli.NAME} build <plan.toml>`, or the person's "
                              f"words, `{cli.NAME} build --request \"<their words>\"`")
    if not headless_on(config):
        raise cli.ColonyError('`colony build` runs headless builders, a pilot: set [build] builders = "headless" in '
                              f"{cli.DIR}/{cli.CONFIG_NAME} or {cli.DIR}/colony.local.toml to use it. With pane "
                              "builders the lead hands out cards and runs `colony batch`, as before")
    b = make(config, args)
    if b.dry:
        print(plan_text(b))
        return 0
    if why := taken(b):
        raise cli.ColonyError(f"colony build {b.name}: {why}")
    # A lead that saw no output read the build's empty log, `which colony` and `colony --help` while it waited (live
    # run m-n3: 3,654 output tokens against 639). One line at once says there is nothing to poll.
    print(f"colony build {b.name}: started. This command prints one more line when it ends, ready, blocked or needs "
          "the person, usually in 4 to 8 minutes: wait for it and read nothing in between. `colony build --status "
          f"{b.name}` says where it stands, if the person asks.", flush=True)
    restore = batch.stop_on_signal(b) if threading.current_thread() is threading.main_thread() else (lambda: None)
    try:
        status = run(b)
    finally:
        restore()
    pr = (b.record.get("pr") or {}).get("url", "")
    print(f"colony build {b.name}: {status}: {b.record['why']}." + (f" {pr}" if pr else "")
          + f"\nNext: {next_line(b.record, status)}.\nRecord: {b.reports / 'record.json'}", flush=True)
    return EXIT[status]


def register(sub) -> None:
    """cli.py's route to this module: `colony build`."""
    p = sub.add_parser("build", help="the default path: one headless builder for a plan, checks, a fresh review run "
                                     "by code, fixes by the same builder, one pull request, and one of three statuses")
    p.add_argument("plan", nargs="?", help="the plan file: the person's words and the cards with their checks")
    p.add_argument("--request", metavar="WORDS", help="the person's words, exactly, as a plan of one card, in place of "
                                                     "a plan file")
    p.add_argument("--last-request", action="store_true", help="the person's last message in this session, read "
                                                                 "word for word from its transcript, as a plan of "
                                                                 "one card: the normal way a lead starts a build")
    p.add_argument("--name", help="the build's name, the plan file's name by default")
    p.add_argument("--review", choices=PLACEMENTS, help="where the reviewer runs: a fresh session code starts "
                                                        "(session, the default) or a sub-agent inside the builder's "
                                                        "session (subagent), proven either way")
    p.add_argument("--base", metavar="BRANCH", help="the branch the pull request goes into, and the builder starts "
                                                     "from, when it is not [project] base")
    p.add_argument("--from", dest="from_branch", metavar="BRANCH",
                   help="start the builder from another branch's unmerged work; its commits go into the pull request "
                        "with the builder's, and code checks and reviews them all")
    p.add_argument("--person", help="whose accounts the sessions use")
    p.add_argument("--account", metavar="NAME", help="the account the sessions run on, instead of the pick")
    watching = p.add_mutually_exclusive_group()
    watching.add_argument("--status", metavar="NAME", help="where a build stands, its live log, and the command that "
                                                           "opens its builder's session in a terminal")
    watching.add_argument("--follow", metavar="NAME", help="print a running build's live log as it comes")
    watching.add_argument("--pause", metavar="NAME", help="pause a running build's agents (macOS and Linux)")
    watching.add_argument("--go-on", dest="go_on", metavar="NAME", help="let a paused build's agents go on")
    watching.add_argument("--stop", metavar="NAME", help="stop a running build and every agent it runs, and print "
                                                         "the command that takes its builder over")
    p.add_argument("--dry-run", action="store_true", help="print the plan and the sessions' commands, run nothing")
    p.set_defaults(run=run_build)
