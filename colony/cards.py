"""Card housekeeping: what a card plans to touch, what it waits for, the lead's queue, the files a branch changed, and
the cards a merged pull request finished.

- A card's body names its folders on a `Folders:` line and, when the lead knows them, its files on a `Files:` line
  (planned_paths). `colony card new` warns about each open card that plans to touch the same paths (overlaps), and
  `colony card overlaps` lists every such pair among the open cards.
- A `Waits for: #12, #13` line holds a card until those cards land (waits_for). `colony card new --waits-for 12,13`
  writes it, `colony card waits <n> 12,13` changes it later, and `colony take` refuses a card whose wait isn't over
  (refuse_waiting). A card lands when its issue closes as completed, its Status is Done, or a merged pull request
  finishes it, on whatever branch it merged into (Landing).
- The lead's queue is its To do cards that wait for nothing still open, oldest first (queue_of). `colony card next`
  prints it, and `--start` hands the first one to a free helper. Every 10 minutes the lead's wait runs the same check
  (lead_lines, through cycle.stale_lines): it starts a card whose wait is over for the helper its title names, when
  that helper is free, and tells a lead whose cards sit queued what to hand out next. Neither starts a card another
  live helper holds, by its Helper field or by a line on it since its last start line (holder).
- A helper's done line takes its lead's next ready card (take_next) under this computer's lock, and its `took:` line
  is a claim read back: the earliest claim since the lead's last start line keeps the card (claim_holder).
- changed_files reads a branch's changed files from its diff against the base. A helper's done line carries that
  list (done_files), and `colony card files` prints it.
- finishing maps each open card to the merged pull request that finished it, on whatever branch it merged into, which
  `colony tidy` uses to close the cards GitHub left open.
- A card whose title names a builder reserves that name for its lead (reserved), until the card closes or the helper
  that took it stops. Another lead's card with that name is refused, with the next free name, and so is `colony open`
  with it, while a new helper's name skips it (cli.free_helper).
- A TINY card skips the batch: its predicted size is S and its branch's diff is TINY (cycle.classify), and nothing
  else makes it one (tiny_reasons). The lead's wait starts a ready S card that names no helper for the first free
  helper, and `colony batch --tiny` takes it through the fast check and one cheap reviewer to its own pull request.

Optional settings live in `[cards]`: `auto_start` ("waits", "all" or "off") and `remind_minutes`.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from colony import board, cli, wait

# The same line cli.card_folders reads, parsed here without a look at the disk, since a check reads many cards.
FOLDERS = re.compile(r"^\W*folders?\W*:\s*(.+)$", re.I)
FILES = re.compile(r"^\W*files?\W*:\s*(.+)$", re.I)
WAITS = re.compile(r"^\W*waits?\s+(?:for|on)\W*:(.*)$", re.I)
# A card's `Repo: <owner>/<name>` line: the repo its work lives in, when that isn't this one, such as a Colony fix's.
REPO = re.compile(r"^\W*repo\W*:\s*`?([\w.-]+/[\w.-]+)`?\W*$", re.I)
# GitHub's closing keywords in a pull request's body, such as `Closes #12`, which batch.pr_body writes for each card.
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.I)
CARD_BRANCH = re.compile(r"([a-z0-9][a-z0-9.-]*)/(\d+)")  # a helper's card branch, <name>/<n>
IMAGE_PREFIX = "card"  # cli.card_branch's card/<n> holds a card's images, never its work
AUTO_START = ("waits", "all", "off")
REMIND_MINUTES = 60
RESERVE_HOURS = 24  # a card's builder name stays reserved only while its Last update is younger than this
MERGED_READ = 200  # merged pull requests a landing check reads, newest first
LANDED, DROPPED, OPEN = "landed", "dropped", "open"
TO_DO, IN_PROGRESS = "To do", "In progress"


def settings(config: dict) -> dict:
    """The [cards] table with its defaults: auto_start, one of AUTO_START, and remind_minutes, a whole number."""
    table = config.get("cards", {}) or {}
    auto = table.get("auto_start", "waits")
    if auto not in AUTO_START:
        raise cli.ColonyError(f"[cards] auto_start is one of {', '.join(AUTO_START)}, not {auto!r}")
    remind = table.get("remind_minutes", REMIND_MINUTES)
    if isinstance(remind, bool) or not isinstance(remind, int) or remind < 1:
        raise cli.ColonyError(f"[cards] remind_minutes must be a whole number of at least 1, not {remind!r}")
    return {"auto_start": auto, "remind_minutes": remind}


# What a card plans to touch


def norm(path: str, file: bool = False) -> str:
    """A planned path as a card names it, made comparable: relative, a folder with one trailing slash, and a file as
    it is. On a `Folders:` line a name whose last part has no dot counts as a folder, as presence.folder reads one not
    made yet; on a `Files:` line (`file`) only a name given with a trailing slash does."""
    given = path.strip().strip("`'\"")
    clean = given.removeprefix("./").strip("/")
    if not clean or clean.startswith("..") or given.startswith(("/", "~")):
        return ""
    if given.endswith("/"):
        return clean + "/"
    return clean if file or "." in clean.rsplit("/", 1)[-1] else clean + "/"


def line_paths(text: str, pattern: re.Pattern, file: bool = False) -> list[str]:
    """The paths on the first line of a card's text that the pattern matches, such as its `Files:` line."""
    for line in (text or "").splitlines():
        found = pattern.match(line.strip())
        if found:  # the paths alone, without the prose beside them (cli.path_words)
            return [path for path in (norm(part, file) for part in cli.path_words(found[1])) if path]
    return []


def prose_lines(text: str) -> list[str]:
    """A warning for each `Folders:` or `Files:` line of a card's text that holds words no path reads as, which take
    skips (cli.listed_words), for `colony card new`: the lead fixes the line when a word was meant as a path."""
    found = []
    for name, pattern in (("Folders", FOLDERS), ("Files", FILES)):
        line = next((m for m in map(pattern.match, (raw.strip() for raw in (text or "").splitlines())) if m), None)
        prose = cli.listed_words(line[1])[1] if line else []
        if prose:
            found.append(f"warning: the {name}: line's {', '.join(repr(word) for word in prose)} read as no path, so "
                         f"`{cli.NAME} take` skips {'it' if len(prose) == 1 else 'them'}: give a folder a trailing "
                         "`/`, such as `infra/`, if one was meant")
    return found


def elsewhere(config: dict, body: str) -> str:
    """The repo a card's `Repo:` line names when it isn't this project's repo, else "": its `Files:` line then names
    that repo's paths, never this one's."""
    for line in (body or "").splitlines():
        found = REPO.match(line.strip())
        if found:
            return found[1] if found[1].lower() != config["project"]["repo"].lower() else ""
    return ""


def planned_paths(body: str) -> list[str]:
    """The folders and files a card's body says it touches: its `Folders:` line, then its `Files:` line."""
    return list(dict.fromkeys(line_paths(body, FOLDERS) + line_paths(body, FILES, file=True)))


# A UI card's Experience brief and its screenshots. Builders built screens to a functional spec, "offers connecting
# Canvas", and never looked at what they drew (card 3860): a UI card states the screen's experience, and its builder's
# done line shows it at each width and theme.


EXPERIENCE = re.compile(r"^[^\w\n]*experience[^\w\n]*:", re.I | re.M)  # the brief's first line, `Experience:`
BRIEF_PARTS = (("First", "what the person sees first"), ("Words", "the words"),
               ("Main action", "the one main action"), ("Hidden", "what is hidden"), ("Layout", "the layout"))
REDESIGN = re.compile(r"^[^\w\n]*redesign[^\w\n]*:", re.I | re.M)  # a card that redraws a screen, `Redesign: <which>`
SHOTS = tuple((width, theme) for width in ("desktop", "phone") for theme in ("light", "dark"))


def ui_paths(config: dict) -> list[str]:
    """`[gate] ui_paths`, the folders and files that hold UI code, as planned paths (norm); empty when unset."""
    return [path for path in (norm(str(entry)) for entry in config.get("gate", {}).get("ui_paths") or []) if path]


def redesign_directions(config: dict) -> int:
    """`[gate] redesign_directions`, how many directions a redesign card builds before the person picks one: 1 when
    unset."""
    n = config.get("gate", {}).get("redesign_directions", 1)
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise cli.ColonyError(f"[gate] redesign_directions must be a whole number of at least 1, not {n!r}")
    return n


def ui_reason(config: dict, body: str) -> str:
    """Why a card is a UI card, in words for a refusal, or "" when it isn't: it is marked `Redesign:`, or its
    `Folders:` or `Files:` line names a path inside or around `[gate] ui_paths`."""
    if REDESIGN.search(body or ""):
        return "is a redesign"
    ui = ui_paths(config)
    return "touches [gate] ui_paths" if any(overlap(p, u) for p in planned_paths(body or "") for u in ui) else ""


def brief_of(body: str) -> str:
    """A card's Experience brief: its `Experience:` line and the lines after it, up to a line that starts no part of
    the brief after a blank line, or a label of another kind, one or two words and a colon that ends the line or
    comes before a space, such as `Done when:`, with or without a blank line before it; "" with none. A URL or a
    sentence with a colon after its first words, such as `Note the week: …`, stays in the brief."""
    found = EXPERIENCE.search(body or "")
    if not found:
        return ""
    start = body.rfind("\n", 0, found.start()) + 1
    lines = body[start:].splitlines()
    part = re.compile(r"^\s*[-*]?\s*(?:" + "|".join(label for label, _ in BRIEF_PARTS) + r")\s*:", re.I)
    other = re.compile(r"^[-*]?\s*\w+(?: \w+)?:(?:\s|$)")  # a label at the line's start, unindented: `Done when:`
    kept = [lines[0]]
    for line in lines[1:]:
        if line.strip() and not part.match(line) and (not kept[-1].strip() or other.match(line)):
            break  # a blank line then something else, or another label: the brief is over
        kept.append(line)
    return "\n".join(kept).strip()


def brief_missing(body: str) -> list[str]:
    """What a card's Experience brief lacks, in words: the `Experience:` line itself, or each part with no words
    after its label, such as `- Words: …`."""
    brief = brief_of(body)
    if not brief:
        return ["the Experience: line"]
    return [f"{what} ({label}:)" for label, what in BRIEF_PARTS
            if not re.search(rf"^\s*[-*]?\s*{label}\s*:\s*\S", brief, re.I | re.M)]


def refuse_unbriefed(config: dict, body: str) -> None:
    """Refuse a UI card (ui_reason) whose body has no full Experience brief, naming what it lacks."""
    why = ui_reason(config, body)
    missing = brief_missing(body) if why else []
    if missing:
        parts = "; ".join(f"`{label}:` {what}" for label, what in BRIEF_PARTS)
        raise cli.ColonyError(f"this card {why}, so its body needs an Experience: brief, and it lacks "
                              f"{', '.join(missing)}. Write an `Experience:` line, then one line for each part: "
                              f"{parts}")


def with_directions(config: dict, body: str) -> str:
    """A redesign card's body with its `Directions:` line, from `[gate] redesign_directions`: it starts from a blank
    page, never from the old component. Any other card's body as it is."""
    if not REDESIGN.search(body or "") or re.search(r"^[^\w\n]*directions[^\w\n]*:", body, re.I | re.M):
        return body
    n = redesign_directions(config)
    return (f"{body.rstrip()}\n\nDirections: {n}. A redesign starts from a blank page, never from the old component: "
            f"build {n} direction{'s' if n > 1 else ''}, each against the Experience brief and the taste rubric, "
            "screenshotted at desktop and phone width in light and dark"
            + (", and the person picks one." if n > 1 else "."))


def shots_missing(files: list[str]) -> list[str]:
    """Each width and theme (SHOTS) that no screenshot's file name names, such as "phone dark"."""
    names = [re.split(r"[\\/]", f)[-1].lower() for f in files]
    return [f"{width} {theme}" for width, theme in SHOTS
            if not any(re.search(rf"\b{width}\b", re.sub(r"[_\W]", " ", n)) and
                       re.search(rf"\b{theme}\b", re.sub(r"[_\W]", " ", n)) for n in names)]


def ui_done(config: dict, card: int, body: str, files: list[str], save: bool = True) -> str:
    """A helper's done line on card `card`, whose body is `body`, needs screenshots when it is a UI card: refuse one
    with none at a width and theme (shots_missing), and screenshots on any other card. Else return the attachment's
    text: the screenshots, saved on the card's branch as `colony image` saves one (cli.save_images), and the card's
    Experience brief quoted; "" for any other card. With `save` false, as in a dry run, it checks the same, files
    included (cli.image_targets), but saves nothing and returns "". The screenshots are pushed before the line is
    sent, so the line never names a file its branch lacks: a send that fails leaves them on the branch, and the
    retry pushes nothing new (cli.save_files)."""
    why = ui_reason(config, body)
    if not why:
        if files:
            raise cli.ColonyError(f"#{card} is no UI card: it neither touches [gate] ui_paths nor has a Redesign: "
                                  "line, so its done line carries no --shots")
        return ""
    missing = shots_missing(files)
    if missing:
        each, example = ("direction", "a-desktop-light.png") if REDESIGN.search(body) else \
            ("changed screen", "list-desktop-light.png")
        raise cli.ColonyError(f"#{card} {why}, so its done line carries --shots, a screenshot of each {each} at each "
                              f"width and theme, named by them, such as {example}: none for {', '.join(missing)}")
    if not save:
        cli.image_targets(card, files)
        return ""
    saved = cli.save_images(config, card, files)
    brief = brief_of(body)
    return (f"screenshots on {cli.card_branch(card)}: " + ", ".join(saved)
            + (f"\n\nThe card's brief:\n\n{brief}" if brief else ""))


def inside(path: str, planned: list[str]) -> bool:
    """Whether a changed file sits in one of a card's planned paths: in a folder, or the very file."""
    return any(path == entry or (entry.endswith("/") and path.startswith(entry)) for entry in planned)


def overlap(a: str, b: str) -> bool:
    """Whether two planned paths overlap: the same path, or a folder that holds the other."""
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def shared(mine: list[str], theirs: list[str]) -> list[tuple[str, str]]:
    """Each pair of overlapping paths, one from each list."""
    return [(a, b) for a in mine for b in theirs if overlap(a, b)]


@dataclass
class Overlap:
    """An open card whose planned paths overlap another's: its number and title, and the pairs of paths."""

    number: int
    title: str
    pairs: list[tuple[str, str]] = field(default_factory=list)

    def text(self) -> str:
        """The overlap in words, each of the other card's paths once, such as `src/auth/ (this card:
        src/auth/login.ts)`, or the path alone when both cards name it."""
        parts = []
        for theirs in dict.fromkeys(theirs for _, theirs in self.pairs):
            mine = [m for m, t in self.pairs if t == theirs]
            parts.append(theirs if theirs in mine else f"{theirs} (this card: {', '.join(mine)})")
        return "; ".join(parts)


def is_card(issue: dict) -> bool:
    """Whether an open issue is a card, and not the coordination issue or a Needs issue."""
    from colony import tidy

    return not tidy.is_tracking(issue.get("title", ""))


def overlaps(body: str, issues: list[dict], skip: int | None = None) -> list[Overlap]:
    """The open cards among `issues` (each with a body) that plan to touch what `body` plans to touch, other than card
    `skip`, and other than a card this one waits for, or one that waits for it."""
    mine, found = planned_paths(body), []
    waits = set(waits_for(body))
    for issue in issues:
        number = issue.get("number")
        if not mine or number in (None, skip) or number in waits or not is_card(issue):
            continue
        theirs = issue.get("body") or ""
        if skip is not None and skip in waits_for(theirs):
            continue
        pairs = [(a, b) for a, b in shared(mine, planned_paths(theirs))]
        if pairs:
            found.append(Overlap(number, issue.get("title", ""), pairs))
    return found


def overlap_lines(number: int | None, found: list[Overlap]) -> list[str]:
    """What `colony card new` prints for a new card's overlaps: one line per open card, and what to do about it."""
    if not found:
        return []
    lines = [f"overlap: #{o.number} {o.title} plans to touch {o.text()} too" for o in found]
    first = found[0].number
    wait_cmd = f"`{cli.NAME} card waits {number} {first}`" if number is not None else f"--waits-for {first}"
    return lines + [f"  Give overlapping cards to one helper, or make this card wait for the other: {wait_cmd}"]


# What a card waits for


def waits_for(body: str) -> list[int]:
    """The cards a card's `Waits for:` line names, such as [12, 13] for `Waits for: #12, #13`."""
    for line in (body or "").splitlines():
        found = WAITS.match(line.strip())
        if found:
            return list(dict.fromkeys(int(n) for n in re.findall(r"#?(\d+)", found[1])))
    return []


def with_waits(body: str, numbers: list[int]) -> str:
    """A card's body with its `Waits for:` line set to these cards, added at the end when it has none, and taken out
    for no cards."""
    lines = [line for line in (body or "").splitlines() if not WAITS.match(line.strip())]
    while lines and not lines[-1].strip():
        lines.pop()
    if numbers:
        lines.append("Waits for: " + ", ".join(f"#{n}" for n in numbers))
    return "\n".join(lines)


def merged_pulls(repo: str, limit: int = MERGED_READ) -> list[dict]:
    """The repo's newest merged pull requests, each with its number, body, base and head branch, and merge time."""
    listed = json.loads(wait.gh("pr", "list", "--repo", repo, "--state", "merged", "--limit", str(limit), "--json",
                                "number,body,baseRefName,headRefName,mergedAt,url") or "[]")
    return [pull for pull in listed if isinstance(pull, dict)] if isinstance(listed, list) else []


def finishing(pulls: list[dict], helpers: dict[int, str] | None = None) -> dict[int, dict]:
    """Each card a merged pull request finishes, mapped to that pull request: one whose body says `Closes #<n>` (or
    fixes or resolves), on whatever branch it merged into, or one whose head is the card's own branch, `<helper>/<n>`,
    when `helpers` names that card's helper. A pull request still open or closed unmerged finishes nothing. A card
    several merged pull requests finish maps to the latest merged, by `mergedAt`, whatever order they are listed in."""
    from colony import cycle

    def merged_at(pull: dict) -> datetime:
        stamp = pull.get("mergedAt")
        return cycle.moment(stamp) if stamp else datetime.min.replace(tzinfo=timezone.utc)

    found: dict[int, dict] = {}
    for pull in pulls:
        if str(pull.get("state", "MERGED")).upper() != "MERGED" and not pull.get("mergedAt"):
            continue
        numbers = [int(n) for n in CLOSING.findall(pull.get("body") or "")]
        branch = CARD_BRANCH.fullmatch(str(pull.get("headRefName", "")))
        if branch and branch[1] != IMAGE_PREFIX and helpers and helpers.get(int(branch[2])) == branch[1]:
            numbers.append(int(branch[2]))
        for number in numbers:
            if number not in found or merged_at(pull) > merged_at(found[number]):
                found[number] = pull
    return found


def title_helper(title: str) -> str:
    """The helper a card's title names, `builder-2` for `builder-2: the login form`, or ""."""
    head, sep, _ = (title or "").partition(":")
    name = head.strip().lower()
    return name if sep and cli.SESSION_NAME.fullmatch(name) and name != cli.LEAD else ""


class Landing:
    """Whether cards have landed, read once per check: from the board's items, else each issue's state, and from the
    merged pull requests, read only when a card is still open."""

    def __init__(self, config: dict, items: list[dict]):
        self.repo = config["project"]["repo"]
        self.items = {item["number"]: item for item in items if item.get("number") is not None}
        self.issues: dict[int, dict] = {}
        self.pulls: dict[int, dict] | None = None

    def issue(self, number: int) -> dict:
        """A card's state and why it closed, from the board, else from one `gh issue view`."""
        if number in self.items:
            return self.items[number]
        if number not in self.issues:
            try:
                self.issues[number] = json.loads(wait.gh("issue", "view", str(number), "--repo", self.repo, "--json",
                                                         "state,stateReason,title") or "{}")
            except (cli.ColonyError, ValueError):
                self.issues[number] = {}
        return self.issues[number]

    def merged(self) -> dict[int, dict]:
        """Each card a merged pull request finished, read once. A card's helper, which its own branch is named after,
        comes from the board, else from the title of the issue `issue` read."""
        if self.pulls is None:
            try:
                helpers = {n: title_helper(issue.get("title", "")) for n, issue in self.issues.items()}
                helpers.update({n: title_helper(item.get("title", "")) or board.field_value(item, "Helper").lower()
                                for n, item in self.items.items() if item.get("fields") is not None})
                self.pulls = finishing(merged_pulls(self.repo), helpers)
            except (cli.ColonyError, ValueError):
                self.pulls = {}
        return self.pulls

    def state(self, number: int) -> str:
        """LANDED, DROPPED (closed as not planned) or OPEN."""
        issue = self.issue(number)
        if str(issue.get("state", "")).upper() == "CLOSED":
            return DROPPED if str(issue.get("stateReason") or "").upper() == "NOT_PLANNED" else LANDED
        if issue.get("fields") is not None and board.squash(board.field_value(issue, "Status")) == board.squash(
                board.DONE):
            return LANDED
        return LANDED if number in self.merged() else OPEN

    def why(self, number: int) -> str:
        """How a landed card landed, for a line: the pull request and branch, when one finished it."""
        pull = (self.pulls or {}).get(number)
        return f"#{number} (#{pull['number']} into {pull.get('baseRefName', '?')})" if pull else f"#{number}"


def is_small(body: str) -> bool:
    """Whether a card's body predicts size S, `predicted: S, 20 min`, the only size a TINY card has."""
    from colony import cycle

    guess = cycle.prediction_of(body or "")
    return guess is not None and guess.size == "S"


TIER_LINE = re.compile(r"^\W*tier\W*:\s*(TINY|SMALL)\b", re.I | re.M)  # a card body's `Tier: SMALL` line
NUMBERED = re.compile(r"^\d+\.\s+\S")  # an area file's numbered must-line, such as `1. You must ...`
AREA_FILES = ("AGENTS.md", "CLAUDE.md")
RULE_PATHS = re.compile(r"^paths:\s*\n((?:\s+-\s*.+\n?)+)", re.M)  # a path-scoped rule's `paths:` list


# A bug card: its title starts `fix:` or `bug:`, after the helper it names when it names one, or its body has a
# `Kind: bug` line. Its `Reproduce:` line names the command that shows the bug under the reporter's conditions.
BUG_TITLE = re.compile(r"^(?:[a-z0-9][a-z0-9.-]*:\s*)?(?:fix|bug)(?:\([^)]*\))?:", re.I)
BUG_KIND = re.compile(r"^\W*kind\W*:\s*bug\b", re.I | re.M)
REPRODUCE = re.compile(r"^\W*reproduce\W*:[ \t]*(.*)$", re.I | re.M)


def is_bug(title: str, body: str) -> bool:
    """Whether a card is a bug card, by its title (`fix: …`, `bug: …`, `builder-2: fix: …`) or a `Kind: bug` line."""
    return BUG_TITLE.match((title or "").strip()) is not None or BUG_KIND.search(body or "") is not None


NOT_REPRODUCED = re.compile(r"^not\s+reproduced\W*", re.I)  # `Reproduce: not reproduced: <what was tried>`
PLACEHOLDERS = {"", "todo", "tbd", "n/a", "na", "none", "unknown", "-", "?", "..."}
REPRODUCE_HOW = ("the command that shows the bug under the reporter's conditions (their kind of account, their data "
                 "size, the screen they were on) and what it printed, such as `Reproduce: pytest tests/test_week.py -k "
                 "drafts on an existing account with 17,700 events: times out after 30 s`. It fails before the fix and "
                 "passes after, so the fix is checked against the bug the person saw, not a fresh account. When you "
                 "tried and could not reproduce it, write `Reproduce: not reproduced: <what you ran, under which "
                 "conditions, and what it showed>`, and its builder reproduces it first")


def refuse_unreproduced(title: str, body: str) -> None:
    """Refuse a bug card (is_bug) without a `Reproduce:` line that says something: the failing command under the
    reporter's conditions, or `not reproduced:` with what was tried, so a lead that could not reproduce the bug is
    never pushed into making a command up. Seven fixes for one onboarding bug were declared without one."""
    if not is_bug(title, body):
        return
    found = REPRODUCE.search(body or "")
    text = found[1].strip().strip("`").strip() if found else ""
    if not found or text.lower() in PLACEHOLDERS:
        raise cli.ColonyError(f"a bug card, titled `fix:` or `bug:` or with a `Kind: bug` line, needs a `Reproduce:` "
                              f"line: {REPRODUCE_HOW}")
    if NOT_REPRODUCED.match(text) and NOT_REPRODUCED.sub("", text, count=1).strip().lower() in PLACEHOLDERS:
        raise cli.ColonyError("a bug card's `Reproduce: not reproduced` line says what you tried: `Reproduce: not "
                              "reproduced: <what you ran, under which conditions, and what it showed>`, so its builder "
                              "starts from there")

def starts_lean(body: str, size: str = "", title: str = "") -> bool:
    """Whether a card is small enough that its builder starts lean: size S, by its prediction or its board `size`, or
    a `Tier: TINY` or `Tier: SMALL` line. Its builder reads only the card and the files it names at startup, and its
    first prompt carries them (lean_brief). A bug card, or one with a `Reproduce:` line, never starts lean: its
    builder reproduces the bug first and may need to read anywhere in the repo to find the cause."""
    if is_bug(title, body) or REPRODUCE.search(body or ""):
        return False
    return is_small(body) or size.upper() == "S" or TIER_LINE.search(body or "") is not None


def area_lines(root: Path, path: str) -> tuple[str, list[str]]:
    """The numbered must-lines that bind a path, and the file they come from: the nearest AGENTS.md or CLAUDE.md in
    its folder or a folder above it, below the repo's root, else `.colony/rules/essentials.md`; ("", []) for none.
    The root's own AGENTS.md and core load in every session already, so they never repeat here."""
    folder = (root / path.rstrip("/"))
    folder = folder if path.endswith("/") or folder.is_dir() else folder.parent
    while folder != root and root in folder.parents:
        for name in AREA_FILES:
            if (folder / name).is_file():
                found = folder / name
                lines = [line.strip() for line in found.read_text(encoding="utf-8", errors="replace").splitlines()
                         if NUMBERED.match(line.strip())]
                if lines:
                    return found.relative_to(root).as_posix(), lines
        folder = folder.parent
    essentials = root / cli.DIR / "rules" / "essentials.md"
    if essentials.is_file():
        lines = [line.strip() for line in essentials.read_text(encoding="utf-8", errors="replace").splitlines()
                 if NUMBERED.match(line.strip())]
        return f"{cli.DIR}/rules/essentials.md", lines
    return "", []


def braces(pattern: str) -> list[str]:
    """A glob with `{a,b}` choices as the plain globs it stands for, such as `*.{ts,tsx}` as `*.ts` and `*.tsx`."""
    found = re.search(r"\{([^{}]*)\}", pattern)
    if not found:
        return [pattern]
    return [glob for choice in found[1].split(",")
            for glob in braces(pattern[:found.start()] + choice + pattern[found.end():])]


def path_rules(root: Path, paths: list[str]) -> list[str]:
    """The path-scoped rules under `.claude/rules/` whose `paths:` globs match one of `paths`, by their file names.
    Claude Code loads each one itself when the builder opens a matching file, so the brief names them and no more."""
    from fnmatch import fnmatch

    found = []
    for rule in sorted((root / ".claude" / "rules").glob("*.md")):
        listed = RULE_PATHS.search(rule.read_text(encoding="utf-8", errors="replace"))
        globs = [glob for line in (listed[1].splitlines() if listed else [])
                 for glob in braces(line.strip().lstrip("-").strip().strip("\"'"))]
        # fnmatch's `*` crosses slashes, so `**/` is any folders already; this adds the case of none
        globs += [variant for glob in globs if "**/" in glob
                  for variant in {glob.removeprefix("**/"), glob.replace("/**/", "/"),
                                  glob.removeprefix("**/").replace("/**/", "/")}]
        if any(fnmatch(path.rstrip("/"), glob) or fnmatch(path.rstrip("/") + "/x", glob)
               for path in paths for glob in globs):
            found.append(rule.relative_to(root).as_posix())
    return found


def lean_brief(root: Path, number: int, title: str, body: str) -> str:
    """A small card's part of its builder's first prompt: the card's title and body, the paths it names, and the rule
    lines that bind them (area_lines, path_rules), so the builder starts with no reading call."""
    paths = planned_paths(body)
    parts = [f"Card #{number}: {title}", "", body.strip()]
    if paths:
        parts += ["", "Its paths: " + ", ".join(paths)]
    by_file: dict[str, list[str]] = {}
    for path in paths:
        source, lines = area_lines(root, path)
        if source:
            by_file.setdefault(source, lines)
    for source, lines in by_file.items():
        parts += ["", f"The lines from {source} that bind them:", *lines]
    if rules := path_rules(root, paths):
        parts += ["", "These path rules load when you open their files: " + ", ".join(rules)]
    return "\n".join(parts)


def is_cardless(key: str) -> bool:
    """Whether a batch or stats entry is cardless work, keyed by its branch, rather than a card's number."""
    return not str(key).lstrip("#").isdigit()


def label(key: str) -> str:
    """A batch or stats entry as a person reads it: `#12` for a card, or the branch in backticks for cardless work."""
    return f"`{key}`" if is_cardless(key) else f"#{str(key).lstrip('#')}"


def cardless_card(config: dict, branch: str) -> dict:
    """Cardless work as a card, in the shape `gh issue view --json title,body,comments` gives, for cycle.card_window
    and the batch's fast-check read: the newest done line on the coordination issue that names `branch`, signed by the
    builder the branch is named after (`<builder>/<slug>`), and the last start line for that builder before it. The
    title names the builder and the body is the start's sentence, which carries its prediction when it has one."""
    builder = branch.removeprefix("origin/").partition("/")[0].lower()
    repo = config["project"]["repo"]
    number = wait.coordination_issue(repo, config["project"]["name"])
    found = json.loads(wait.gh("issue", "view", str(number), "--repo", repo, "--json", "comments") or "{}")
    comments = sorted(found.get("comments") or [], key=lambda c: c.get("createdAt") or "")
    name = branch.removeprefix("origin/")

    def lines(comment: dict) -> list[tuple[str, str, str]]:
        said = []
        for raw in wait.strip_extras(comment.get("body") or "").splitlines():
            text = wait.MARKUP.sub("", wait.PREFIX.sub("", wait.MARKUP.sub("", raw)))
            line, signed = wait.LINE.match(text), wait.SIGNED.search(text)
            if line and not text.startswith(wait.WITHDRAWN):
                said.append((line[1].lower(), signed[1].lower() if signed else "", line[2]))
        return said

    done = next((c for c in reversed(comments) for _, sender, sentence in lines(c)
                 if sender == builder and wait.DONE.match(sentence) and name in sentence), None)
    before = [c for c in comments if done is None or (c.get("createdAt") or "") <= (done.get("createdAt") or "")]
    start, sentence = next(((c, s) for c in reversed(before) for to, sender, s in lines(c)
                            if to == builder and sender != builder and wait.START.match(s)), (None, ""))
    return {"title": f"{builder}: {sentence or name}", "body": wait.SIGNED.sub("", sentence).strip(),
            "comments": [c for c in (start, done) if c is not None], "cardless": True}


def tiny_reasons(config: dict, body: str, ref: str, cwd=None) -> list[str]:
    """Why a card's branch `ref` is no TINY card, or [] when it is one: a TINY card counts only by its predicted
    size, S, and the lines its branch changes, a TINY diff against origin/<base> (cycle.tier_of)."""
    from colony import cycle

    reasons = [] if is_small(body) else ["its predicted size is not S"]
    verdict = cycle.tier_of(config, f"origin/{config['project']['base']}", ref, cwd)
    if verdict.tier != cycle.TINY:
        reasons.append(f"its diff is {verdict.tier}: {'; '.join(verdict.reasons) or 'over the TINY lines'}")
    return reasons


def refs(numbers: list[int]) -> str:
    """Card numbers in words, such as `#12 and #13`."""
    texts = [f"#{n}" for n in numbers]
    return texts[0] if len(texts) == 1 else ", ".join(texts[:-1]) + f" and {texts[-1]}"


def board_size(config: dict, number: int) -> str:
    """A card's Size on the board, or "" when it has none, the board is off or there is no board."""
    if not config.get("features", {}).get("board", True):
        return ""
    found = board.find_board(config)
    item = next((item for item in board.items(found) if number_of(item) == number), None) if found else None
    return board.field_value(item, "Size").upper() if item else ""


def refuse_unsized(config: dict, number: int, body: str) -> None:
    """Refuse to hand out card `number`, by a start line or `colony take`, when it has no size: no prediction line
    and no Size on the board. A card with a Size and no line gets its line now (cycle.derived_prediction), so its
    predicted minutes and tokens show in `colony stats` and `colony progress`."""
    from colony import cycle

    if cycle.prediction_of(body or ""):
        return
    size = board_size(config, int(number))
    if size not in board.SIZES:
        raise cli.ColonyError(f"card #{number} has no size, so nobody can judge its time: give it one, "
                              f"{' or '.join(board.SIZES)}, with `{cli.NAME} board set {number} Size=S` or a "
                              "`predicted: S, 20 min` line in its body")
    line = cycle.derived_prediction(config, size)
    wait.gh("issue", "edit", str(number), "--repo", config["project"]["repo"], "--body", f"{body.rstrip()}\n\n{line}")
    print(f"#{number} {line}")


def refuse_waiting(config: dict, number: int, body: str, lead: bool = False) -> None:
    """Refuse to take card `number` while a card its `Waits for:` line names hasn't landed, for `colony take`, and
    the lead's `start:` line on it, before it is sent (`lead`), so no helper is handed a card its take refuses."""
    deps = waits_for(body)
    if not deps:
        return
    view = Landing(config, [])
    still = [dep for dep in deps if view.state(dep) != LANDED]
    if still and lead:
        raise cli.ColonyError(f"card #{number} waits for {refs(still)}, which {'has' if len(still) == 1 else 'have'} "
                              f"not landed, so its helper's take would refuse it: start it once "
                              f"{'it lands' if len(still) == 1 else 'they land'}, or clear the wait first with "
                              f"`{cli.NAME} card waits {number} \"\"`")
    if still:
        raise cli.ColonyError(f"card #{number} waits for {refs(still)}, which {'has' if len(still) == 1 else 'have'} "
                              f"not landed: your lead starts it once {'it lands' if len(still) == 1 else 'they land'}, "
                              f"or clears the wait with `{cli.NAME} card waits {number} \"\"`. Meanwhile run "
                              f"`{cli.NAME} intent waiting \"#{number} waits for {refs(still)}\"` and take your "
                              "next start line")


# The lead's queue


def this_lead(config: dict) -> str:
    """This session's lead name, as the board's Lead field holds it, or "" when it can't be told."""
    try:
        return wait.lead_name(config, None).lower()
    except cli.ColonyError:
        return ""


def number_of(item: dict) -> int:
    """A board item's card number, 0 for an item with none."""
    return int(item.get("number") or 0)


def status_is(item: dict, status: str) -> bool:
    """Whether a board item's Status is this one."""
    return board.squash(board.field_value(item, "Status")) == board.squash(status)


def busy_helpers(items: list[dict]) -> set[str]:
    """The helpers named on an open card In progress, lowercased."""
    return {board.field_value(item, "Helper").lower() for item in items
            if board.is_open_card(item) and status_is(item, IN_PROGRESS) and board.field_value(item, "Helper")}


def reserved(items: list[dict], lead: str, alive: set[str] | None = None,
             now: datetime | None = None) -> dict[str, tuple[int, str]]:
    """The builder names other leads' open cards reserve, each as name -> (card, its lead). A card whose title names a
    builder holds that name for its own lead until it closes, until the helper that took it, its Helper field,
    stops: is not among `alive`, the live helpers' names (None counts each one as running), or until its Last update
    is RESERVE_HOURS old, so a card nobody works on holds no name for days (#318). A live helper's name stays taken
    through its status, whatever its card holds."""
    lead, found = lead.lower(), {}
    now = now or datetime.now(timezone.utc)
    for item in items:
        name, owner = title_helper(item.get("title", "")), board.field_value(item, "Lead").lower()
        if not name or not owner or owner == lead or not board.is_open_card(item) or status_is(item, "Done"):
            continue
        took = board.field_value(item, "Helper").lower()
        if took and alive is not None and took not in alive:
            continue
        updated = board.read_stamp(board.field_value(item, board.LAST_UPDATE))
        if updated is not None and now - updated > timedelta(hours=RESERVE_HOURS):
            continue
        found.setdefault(name, (number_of(item), owner))
    return found


def reserved_now(config: dict, lead: str, alive: list | None = None) -> dict[str, tuple[int, str]]:
    """reserved, read from the board, with the live helpers from `alive`, presence's statuses, read when not given;
    {} with no board, or when the board can't be read, which leaves names as they were."""
    from colony import presence

    if not config.get("features", {}).get("board", True) or wait.hack(config):
        return {}
    try:
        found = board.find_board(config)
        if not found:
            return {}
        if alive is None:
            alive = presence.everyone(config)[0]
        return reserved(board.items(found), lead, {s.name.lower() for s in alive if s.kind == "helper"})
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return {}


def unreserved(name: str, held: dict) -> str:
    """The next builder name after `name` that no other lead's card reserves."""
    n = int(name.rsplit("-", 1)[1]) + 1 if re.fullmatch(r"builder-\d+", name.lower()) else 1
    while f"builder-{n}" in held:
        n += 1
    return f"builder-{n}"


def refuse_reserved(name: str, held: dict, what: str) -> None:
    """Refuse `what` with a builder name another lead's open card reserves, naming the card and the next free name."""
    if name.lower() in held:
        card, owner = held[name.lower()]
        raise cli.ColonyError(f"{what}: {name} is reserved for {owner}, whose card #{card} names it, until that card "
                              f"closes or its helper stops: name {unreserved(name, held)} instead")


def live_helpers(config: dict, lead: str) -> list[str]:
    """The live helpers of this lead, by their status comments (presence.everyone); [] when none posts a status, as
    a lead from before lead names has none."""
    from colony import presence

    alive, _, _ = presence.everyone(config)
    return sorted({status.name.lower() for status in alive if status.kind == "helper" and status.lead.lower() == lead})


def alive_helpers(config: dict) -> set[str]:
    """Every live helper's name, of any lead, lowercased (presence.everyone)."""
    from colony import presence

    alive, _, _ = presence.everyone(config)
    return {status.name.lower() for status in alive if status.kind == "helper"}


START_LINE = re.compile(r"\bstart:", re.I)
STOP_LINE = re.compile(r"\bfor\s+(\S+?):\s*stop:", re.I)


def posted_since_start(config: dict, number: int, lead: str) -> list[str]:
    """The senders, oldest first, of the comments on card `number` since the lead's last line holding `start:`, each
    by its comment's sender's note (wait.note_of), leaving out a helper the lead stopped on the card since. A note can
    be forged on a public repo, which at most holds a card back from the queue. It reads the card as `colony take`
    does (cli.take), body and comments, so a take that follows at once, as a done line's does (take_next), gets the
    computer's copy (wait.cached_read) unless a write came between."""
    found = json.loads(wait.gh("issue", "view", str(number), "--repo", config["project"]["repo"], "--json",
                               "body,comments") or "{}")
    since, stopped = [], set()
    for comment in found.get("comments") or []:
        body = comment.get("body") or ""
        sender, lines = str(wait.note_of(body).get("from") or "").lower(), wait.without_note(body)
        if sender == lead and START_LINE.search(lines):
            since, stopped = [], set()
        elif sender == lead:
            stopped.update(name.lower() for name in STOP_LINE.findall(lines))
        elif sender:
            since.append(sender)
    return [sender for sender in since if sender not in stopped]


def holder(config: dict, item: dict, helper: str, lead: str, alive: set[str]) -> str:
    """Another live helper that holds the card the queue would hand `helper`, said as the line names it: the one its
    Helper field names, else the last one that posted on it since its last start line; "" when none does. A helper
    that stopped holds nothing, so its card can be handed on."""
    named = board.field_value(item, "Helper").lower()
    if named and named != helper and named in alive:
        return f"{named}, its Helper,"
    for sender in reversed(posted_since_start(config, item["number"], lead)):
        if sender != helper and sender in alive:
            return f"{sender}, which posted on it since its last start line,"
    return ""


TOOK_LINE = re.compile(r"^[\s>*_`-]*for\s+\S+?:\s*took:", re.I | re.M)  # a helper's claim (take_next)
START_FOR = re.compile(r"^[\s>*_`-]*for\s+(\S+?):\s*start:", re.I | re.M)  # the lead's hand-out, to one helper


def claimants(config: dict, number: int, lead: str, comments: list | None = None) -> list[str]:
    """The helpers that claimed card `number`, earliest first, read from its comments as GitHub orders them (or from
    `comments`, read already): since the lead's last `start:` line, the helper that line names, then each helper that
    posted a `took:` line (take_next), each once. A lead's later `for <helper>: stop:` line takes that helper's claim
    back. The board's Helper field is not the record: two takes can each write it, and the last write wins there,
    where the first claim wins here."""
    if comments is None:
        comments = json.loads(wait.gh("issue", "view", str(number), "--repo", config["project"]["repo"], "--json",
                                      "comments") or "{}").get("comments")
    claims = []
    for comment in comments or []:
        body = comment.get("body") or ""
        sender, lines = str(wait.note_of(body).get("from") or "").lower(), wait.without_note(body)
        if sender == lead and (named := START_FOR.search(lines)):
            claims = [named[1].lower()]
        elif sender == lead:
            claims = [name for name in claims if name not in {n.lower() for n in STOP_LINE.findall(lines)}]
        elif sender and TOOK_LINE.search(lines) and sender not in claims:
            claims.append(sender)
    return claims


def claim_holder(config: dict, number: int, lead: str, me: str, alive: set[str],
                 comments: list | None = None) -> str:
    """The one helper that holds card `number` by the tie-break rule: the earliest claimant (claimants) that is `me`
    or a live helper, "" when none is. Every taker applies this same rule once its own claim is on the card, and the
    comment order is the same for every reader on every computer, so exactly one of two racing takers keeps it."""
    return next((name for name in claimants(config, number, lead, comments) if name == me or name in alive), "")


def moved_from(item: dict, helper: str) -> str:
    """", moved from builder-6, which stopped" for a card whose Helper field names a helper other than `helper`; the
    queue hands such a card on only once that helper stopped (holder)."""
    named = board.field_value(item, "Helper").lower()
    return f", moved from {named}, which stopped" if named and named != helper else ""


def helper_room(config: dict) -> int:
    """How many more helpers this computer opens now (capacity.limits), 0 when it can't be read."""
    from colony import capacity

    try:
        return capacity.limits(config, running=len(capacity.local_helpers(config, cli.running_sessions(config))))[
            "open_now"]
    except (cli.ColonyError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        return 0


@dataclass
class Queue:
    """A lead's To do cards: the ready ones, oldest first, each with the cards it waited for, and the ones that still
    wait, each with the cards it waits on and the ones that closed without landing."""

    ready: list[tuple[dict, list[int]]] = field(default_factory=list)
    waiting: list[tuple[dict, list[int], list[int]]] = field(default_factory=list)
    view: Landing | None = None


def queue_of(config: dict, items: list[dict], lead: str) -> Queue:
    """The lead's queue: its open To do cards on the board, split into the ready and the waiting. A card a helper
    took while a rate limit held its mark back (board.owe) reads To do until a wait sends it, so it is left out."""
    queue = Queue(view=Landing(config, items))
    taken = board.owed(config)
    todo = sorted((item for item in items if board.is_open_card(item) and item.get("number")
                   and item["number"] not in taken
                   and board.field_value(item, "Lead").lower() == lead and status_is(item, TO_DO)), key=number_of)
    for item in todo:
        deps = waits_for(item.get("body") or "")
        states = {dep: queue.view.state(dep) for dep in deps}
        still = [dep for dep, state in states.items() if state == OPEN]
        dropped = [dep for dep, state in states.items() if state == DROPPED]
        if still or dropped:
            queue.waiting.append((item, still, dropped))
        else:
            queue.ready.append((item, deps))
    return queue


def start_card(config: dict, number: int, helper: str, title: str = "") -> str:
    """Hand card `number` to `helper`: when the title names another helper, retitle it for this one first, so its
    stats find the start line, then post `start: this card` through `colony post`, and set Status In progress and
    Helper on the board. When the helper was warm, the lead's warm pool opens another in its place
    (capacity.took_card). Return what the post printed, and that line."""
    from colony import tidy

    named = title_helper(title)
    if title and named and named != helper:
        wait.gh("issue", "edit", str(number), "--repo", config["project"]["repo"], "--title",
                f"{helper}: {tidy.card_title(title)}")
    args = argparse.Namespace(card=number, to=helper, sentence="start: this card", urgent=False, person=None,
                              attach=None, nudge=False, allow_unknown=False, public=False, private=False)
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        wait.post(config, args)
    board.set_fields(config, number, [("Status", IN_PROGRESS), ("Helper", helper)])
    from colony import capacity

    return "\n".join(part for part in (printed.getvalue().strip(), capacity.took_card(config, helper)) if part)


def free_for(item: dict, me: str, alive: set[str], busy: set[str]) -> bool:
    """Whether helper `me` may take a ready card itself: its title names no other helper that is live or busy, and
    its Helper field names no other live helper. Such a card waits for the helper it names."""
    named, helper = title_helper(item.get("title", "")), board.field_value(item, "Helper").lower()
    return not (named and named != me and (named in alive or named in busy)) and \
        not (helper and helper != me and helper in alive)


def takes_next(config: dict) -> bool:
    """Whether a helper's done line takes its lead's next card (take_next): only where the config says it has a board,
    [features] board, which every mode's file sets, so never in hack mode, with the board off, or for a config that
    names no features at all."""
    return not wait.hack(config) and config.get("features", {}).get("board", False) is True


def take_next(config: dict, me: str, lead: str, done: int) -> str | None:
    """After helper `me` posts done on card `done`, it takes its lead's next ready card itself, as `colony take` does
    (In progress, Helper, the worktree command printed), and posts one `took:` line to its lead on that card, so a
    helper that finished its card goes on with no start line from the lead. The card is the one `colony card next
    --start` would hand it: the first ready To do card free for it (free_for) that no other live helper
    holds (holder). A card its take refuses, such as one outside the lead's folders, is left for the lead.

    Two helpers that finish together must never take the same card. On this computer the read and the take run under
    one lock (take_lock), so a second helper reads the board only after the first one's mark and `took:` line are
    out. Across computers no lock is shared, so the `took:` line is a claim that is read back (claim_holder): when
    another helper's claim came first, this one gives the card up, puts its Helper field back to the holder, says so
    in one line and takes the next ready card; it never builds a card it does not hold.
    Return what the take and the line printed, "" when nothing of the lead's is ready, or None when there is no
    board to read (takes_next, or no board made yet), where a done line takes nothing and says nothing of it."""
    with take_lock(config):
        return take_next_held(config, me, lead, done)


@contextlib.contextmanager
def take_lock(config: dict):
    """Hold this computer's lock on handing out a lead's next card (portable.lock), so two local sessions never read
    the same "next" card at once: take_next, and the lead's wait when it starts a queued card (lead_lines)."""
    from colony import portable

    lock = wait.state_path(config["project"]["name"], "take-next").with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as handle, portable.lock(handle):
        yield


def take_next_held(config: dict, me: str, lead: str, done: int) -> str | None:
    """take_next's work, under its lock: read the board, take the first ready card free for `me`, post its `took:`
    claim, read the claim back, and on a lost claim give the card up and go on to the next."""
    from colony import cli as colony_cli

    found = board.find_board(config) if takes_next(config) else None
    if found is None:
        return None
    items = board.items(found)
    queue = queue_of(config, items, lead)
    if not queue.ready:
        return ""
    alive, busy = alive_helpers(config), busy_helpers(items)
    lost = []
    for item, _ in queue.ready:
        if not free_for(item, me, alive, busy) or holder(config, item, me, lead, alive):
            continue
        number = item["number"]
        printed = io.StringIO()
        try:
            with contextlib.redirect_stdout(printed):
                colony_cli.take(config, argparse.Namespace(card=number))
        except colony_cli.ColonyError as e:
            print(f"#{number} is ready but stays with {lead}: {e}", file=sys.stderr)
            continue
        args = argparse.Namespace(card=number, to=colony_cli.LEAD, sentence=f"took: this card, my next after #{done}",
                                  urgent=False, person=None, attach=None, nudge=False, allow_unknown=False,
                                  public=False, private=False)
        with contextlib.redirect_stdout(printed):
            wait.post(config, args)
        kept = claim_holder(config, number, lead, me, alive)
        if kept and kept != me:  # another session's claim came first: it keeps the card, and its Helper field
            board.set_fields(config, number, [("Helper", kept)])
            lost.append(f"#{number} is {kept}'s, not mine: its claim came first, so I don't build it.")
            continue
        return "\n".join([*lost, printed.getvalue().strip()])
    return "\n".join([*lost, "Nothing else of your lead's is ready: wait for its next start line."] if lost else [])


def lead_with_work(config: dict, items: list[dict], me: str, lead: str) -> str:
    """The live lead of helper `me`'s person, other than its own `lead`, that has a ready card free for it (free_for)
    and no free helper of its own: every live helper of that lead is on an In progress card. The one with the oldest
    ready card goes first; "" when none has. Standing order p35: an idle helper moves to a lead with work before
    anything closes it."""
    from colony import presence

    alive, _, _ = presence.everyone(config)
    person = (next((s.person for s in alive if s.name.lower() == me), "") or os.environ.get(cli.PERSON_ENV, "")).lower()
    names, busy = {s.name.lower() for s in alive if s.kind == "helper"}, busy_helpers(items)
    found = []
    for status in alive:
        other = status.name.lower()
        if status.kind != "lead" or other == lead or not person or status.person.lower() != person:
            continue
        theirs = {s.name.lower() for s in alive if s.kind == "helper" and s.lead.lower() == other} - {me}
        ready = [item for item, _ in queue_of(config, items, other).ready if free_for(item, me, names, busy)]
        if ready and not theirs - busy:
            found.append((number_of(ready[0]), other))
    return min(found)[1] if found else ""


def move_to_work(config: dict, me: str, lead: str, done: int) -> str:
    """A helper whose lead has nothing ready moves to the lead lead_with_work finds, keeping its session: it notes the
    move for its wait, its status and its later commands (wait.moved_lead), its folders become its new lead's, each
    lead hears one line, and it takes its new lead's next card (take_next). Returns what it printed, "" when no lead
    has work for it."""
    found = board.find_board(config) if takes_next(config) else None
    new = lead_with_work(config, board.items(found), me, lead) if found is not None else ""
    if not new:
        return ""
    from colony import capacity, folders

    project = config["project"]["name"]
    moves = wait.read_json(wait.moved_path(project, me), {})
    wait.write_json(wait.moved_path(project, me), {**(moves if isinstance(moves, dict) else {}), lead: new})
    opened = capacity.read(project, "opened")
    if isinstance(opened.get(me), dict):
        opened[me]["lead"] = new
        wait.write_json(capacity.state(project, "opened"), opened)
    os.environ[wait.LEAD_ENV] = new
    folders.tell(config, lead, f"moved: {me} had no card of yours and moved to {new}, which has ready cards and no "
                               "free helper", me)
    folders.tell(config, new, f"moved: {me} is yours now, from {lead}, which had nothing ready for it: it takes your "
                              "next ready card", me)
    took = take_next(config, me, new, done)
    return f"Moved to {new}, which has ready cards and no free helper; {lead} had nothing ready." + \
        (f"\n{took}" if took else "")


def queue_path(config: dict, lead: str) -> Path:
    """Where the lead's wait remembers the cards it started and the queue lines it gave, on this computer."""
    return wait.state_path(config["project"]["name"], f"{lead}-queue")


def lead_lines(config: dict, items: list[dict], now: datetime) -> list[str]:
    """The lead's wait's queue check, every STALE_CHECK_MINUTES with the stale-card check: for this lead's To do
    cards, start each card whose wait just ended for the helper its title names, when that helper is live and free
    (with [cards] auto_start "all", any ready card so), and a ready size-S card that names no helper for the first
    free one, unless auto_start is "off"; say once when a card waits for one that closed without
    landing; and when ready cards sit queued while a helper of this lead is free, none of its cards is in progress,
    or every helper is busy and this computer has room for more (helper_room), give one `queued:` line naming the
    next, again only when that changes or after remind_minutes."""
    if wait.hack(config):
        return []
    lead = this_lead(config)
    if not lead:
        return []
    queue = queue_of(config, items, lead)
    if not queue.ready and not queue.waiting:
        return []
    options = settings(config)
    path = queue_path(config, lead)
    state = wait.read_json(path, {})
    state = state if isinstance(state, dict) else {}
    started, told = state.setdefault("started", {}), state.setdefault("told", {})
    lines = []
    for item, still, dropped in queue.waiting:
        key = f"dropped:{item['number']}:{','.join(map(str, dropped))}"
        if dropped and key not in told:
            told[key] = now.isoformat()
            lines.append(f"#{item['number']} waits for {refs(dropped)}, which closed without landing: change its "
                         f"wait with `{cli.NAME} card waits {item['number']} <cards>`, or close it")
    mine_running = any(board.is_open_card(item) and status_is(item, IN_PROGRESS)
                       and board.field_value(item, "Lead").lower() == lead for item in items)
    busy = busy_helpers(items)
    helpers = live_helpers(config, lead) if queue.ready else []
    free = [name for name in helpers if name not in busy]
    queued, alive = [], None
    with take_lock(config):  # no helper on this computer takes a card while the queue starts one
        for item, deps in queue.ready:
            number, named = item["number"], title_helper(item.get("title", ""))
            wanted = options["auto_start"] == "all" or (options["auto_start"] == "waits" and deps)
            if not named and free and options["auto_start"] != "off" and is_small(item.get("body") or ""):
                named, wanted = free[0], True  # a TINY card names no helper: the first free one takes it
            if wanted and named in free and str(number) not in started:
                try:  # another live helper may hold it, by its Helper field or its lines since its start
                    alive = alive_helpers(config) if alive is None else alive
                    held, why = holder(config, item, named, lead, alive), ""
                except (cli.ColonyError, OSError, ValueError, AttributeError) as e:
                    held, why = "?", f"GitHub couldn't say whether another helper holds it ({e})"
                if held:
                    key = f"held:{number}:{held.split(',')[0]}"
                    if key not in told:
                        told[key] = now.isoformat()
                        lines.append(f"#{number} is ready, but {why or held + ' holds it'}, so the queue doesn't start "
                                     f"it for {named}")
                    continue
                try:
                    start_card(config, number, named, item.get("title", ""))
                except (cli.ColonyError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
                    lines.append(f"#{number} is ready, but starting it for {named} failed: {e}")
                    queued.append(item)
                    continue
                started[str(number)] = now.isoformat()
                free.remove(named)
                since = (f"{', '.join(queue.view.why(dep) for dep in deps)} landed" if deps
                         else "it was next in your queue")
                lines.append(f"#{number} started: {named} has it now{moved_from(item, named)}, since {since}")
                continue
            queued.append(item)
    room = helper_room(config) if queued and not free and mine_running else 0  # spread the queue over new helpers
    if queued and (free or not mine_running or room):
        key = ",".join(str(item["number"]) for item in queued) + "|" + ",".join(free) + f"|{bool(room)}"
        last = told.get("queue") if isinstance(told.get("queue"), dict) else {}
        due = last.get("key") != key or now - datetime.fromisoformat(last.get("at", now.isoformat())) >= timedelta(
            minutes=options["remind_minutes"])
        if due:
            told["queue"] = {"key": key, "at": now.isoformat()}
            first = queued[0]
            more = f", and {len(queued) - 1} more of your cards," if len(queued) > 1 else ""
            hand = f"hand it out now with `{cli.NAME} card next --start`"
            if free:
                who = f"{', '.join(free)} {'is' if len(free) == 1 else 'are'} free"
            elif room:
                count = min(room, len(queued))
                who = f"every helper of yours is busy and this computer has room for {room} more"
                hand = f"open {count} with `{cli.NAME} helpers {count} --open`, then {hand}"
            else:
                who = "none of your cards is in progress"
            lines.append(f"queued: #{first['number']} {first.get('title', '')}{more} is ready while {who}: {hand}")
    keep = now - timedelta(days=7)
    state["started"] = {n: at for n, at in started.items() if datetime.fromisoformat(at) >= keep}
    state["told"] = {k: v for k, v in told.items() if k == "queue" or datetime.fromisoformat(v) >= keep}
    wait.write_json(path, state)
    return lines


def warm_lines(config: dict, items: list[dict], now: datetime) -> list[str]:
    """The lead's wait's warm check, with the stale-card check: keep the lead's warm pool full, [pool] warm or its
    session's `colony helpers --warm <n>`, opening one in place of each warm helper that took a card, while its
    account and a computer have room (capacity.fill_warm). One line naming the ones it opened."""
    from colony import capacity

    lead = this_lead(config) if not wait.hack(config) else ""
    if not lead or not capacity.warm_wanted(config, lead):
        return []
    new, _ = capacity.fill_warm(config, lead, busy=busy_helpers(items))
    if not new:
        return []
    return [f"warm: {capacity.names_text(new)} opened warm, so {capacity.warm_wanted(config, lead)} wait for your "
            f"next card: `{cli.NAME} card next --start` hands it out"]


def card_helper(item: dict) -> str:
    """The helper a card belongs to: its Helper field, else the helper its title names, lowercased, or ""."""
    return (board.field_value(item, "Helper") or title_helper(item.get("title", ""))).lower()


def done_lines(config: dict, items: list[dict], now: datetime) -> list[str]:
    """The lead's wait's closing reminder, with the stale-card check, under standing order p35: a helper that finished
    its card stays warm, taking its lead's next card or moving to a lead with work (take_next, move_to_work), and is
    closed only for one of p35's reasons. This one is its: one `done:` line for each live helper of this lead whose
    last card of this lead is done (closed, or Status Done) and which has had no card anywhere, open on any lead's
    board, for [watch] idle_close_minutes since the wait first saw it so, naming the reason. Each helper and card is
    named once. A helper is not named while the lead has a ready To do card free for it (free_for)."""
    if wait.hack(config):
        return []
    lead = this_lead(config)
    if not lead:
        return []
    mine = [item for item in items if item.get("number") and board.field_value(item, "Lead").lower() == lead
            and card_helper(item)]
    if not mine:
        return []
    from colony import watch

    path = queue_path(config, lead)
    state = wait.read_json(path, {})
    state = state if isinstance(state, dict) else {}
    told, idle = state.setdefault("told", {}), state.setdefault("idle", {})
    limit = watch.settings(config).idle_close_minutes
    lines, ready, alive, busy = [], None, None, busy_helpers(items)
    held = {board.field_value(item, "Helper").lower() for item in items if board.is_open_card(item)}
    for name in live_helpers(config, lead):
        theirs = sorted((item for item in mine if card_helper(item) == name), key=number_of)
        if not theirs or any(board.is_open_card(item) for item in theirs) or name in held:
            idle.pop(name, None)  # it has a card: its idle time starts again
            continue
        last = theirs[-1]["number"]
        key = f"done:{name}:{last}"
        if ready is None:  # read once, and only for a helper that would be named
            ready, alive = [item for item, _ in queue_of(config, items, lead).ready], alive_helpers(config)
        if any(free_for(item, name, alive, busy) for item in ready):
            idle.pop(name, None)
            continue
        since = idle.setdefault(name, now.isoformat())
        minutes = (now - datetime.fromisoformat(since)).total_seconds() / 60
        if key not in told and minutes >= limit:
            told[key] = now.isoformat()
            lines.append(f"#{last} done: {name} has had no card anywhere for {int(minutes)} minutes, one of p35's "
                         f"reasons to close a helper: close it with `{cli.NAME} stop {name}`, or hand it a card")
    wait.write_json(path, state)
    return lines


# The files a branch changed


def _git(cwd, *args: str) -> str:
    """One git command's output in cwd; raise ColonyError when it fails."""
    run = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=cwd, capture_output=True, text=True)
    if run.returncode:
        raise cli.ColonyError(run.stderr.strip() or f"git {' '.join(args[:2])} failed")
    return run.stdout


def changed_files(cwd, base: str, head: str = "HEAD") -> list[tuple[str, str]]:
    """Each file `head` changed since it left `base`, as (status, path): A, M, D, R with `old -> new`, from the diff
    of their merge base with `head`, the same diff the batch merges."""
    merge_base = _git(cwd, "merge-base", base, head).strip()
    found = []
    for line in _git(cwd, "diff", "--name-status", "-M", "--no-color", merge_base, head).splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            status = parts[0][:1]
            found.append((status, f"{parts[1]} -> {parts[2]}" if status in "RC" and len(parts) > 2 else parts[1]))
    return found


def uncommitted(cwd) -> list[str]:
    """The files changed in the worktree and not committed, untracked ones too."""
    return [line[3:].strip() for line in _git(cwd, "status", "--porcelain").splitlines() if line.strip()]


def unpushed(cwd, branch: str) -> str:
    """Why HEAD isn't on origin as pushed, or "" when origin/<branch> holds it."""
    remote = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"origin/{branch}"], cwd=cwd,
                            capture_output=True, text=True)
    if remote.returncode:
        return f"origin/{branch} doesn't exist: push the branch"
    ahead = _git(cwd, "rev-list", "--count", f"origin/{branch}..HEAD").strip()
    return f"HEAD is {ahead} commit{'s' if ahead != '1' else ''} ahead of origin/{branch}: push it" \
        if ahead not in ("", "0") else ""


def same_repo(config: dict, cwd) -> bool:
    """Whether cwd is a clone of the repo colony.toml names, by its origin's address. A Windows path's backslashes
    count as slashes, as in an origin cloned from C:\\...\\acme\\demo."""
    run = subprocess.run(["git", "remote", "get-url", "origin"], cwd=cwd, capture_output=True, text=True)
    url = run.stdout.strip().lower().replace("\\", "/").removesuffix(".git") if not run.returncode else ""
    repo = config["project"]["repo"].lower()
    return bool(url) and (url.endswith(f"/{repo}") or url.endswith(f":{repo}"))


def files_report(config: dict, cwd, base: str | None = None, head: str = "HEAD",
                 body: str | None = None) -> tuple[int, str, str]:
    """A branch's changed files from its diff, as (count, label, text): the files, then what is uncommitted, what is
    not pushed, and the changed files outside the card's planned paths when its body is given."""
    base = base or f"origin/{config['project']['base']}"
    _git(cwd, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    branch = _git(cwd, "rev-parse", "--abbrev-ref", head).strip() if head == "HEAD" else head.removeprefix("origin/")
    files = changed_files(cwd, base, head)
    lines = [f"{status} {path}" for status, path in files] or ["(none)"]
    if head == "HEAD":
        if left := uncommitted(cwd):
            lines += ["", "Not committed, so not on the branch: " + ", ".join(left)]
        if branch and branch != "HEAD" and (note := unpushed(cwd, branch)):
            lines += ["", f"Not pushed: {note}"]
    planned = planned_paths(body or "")
    if planned:
        outside = [path for _, entry in files for path in [entry.split(" -> ")[-1]] if not inside(path, planned)]
        if outside:
            lines += ["", f"Outside the card's planned paths ({', '.join(planned)}): " + ", ".join(outside)]
    label = f"changed files: {len(files)}, from git diff {base}...{branch or head}"
    return len(files), label, "\n".join(lines)


def card_head(cwd, helper: str, card: int) -> str:
    """The branch a helper's done line reads its changed files from: HEAD when it is the card's branch,
    `<helper>/<card>`; else origin/<helper>/<card> when that exists, as when the helper posts from another folder; else
    HEAD."""
    branch = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD").strip()
    own = f"{helper}/{card}"
    if not helper or branch == own:
        return "HEAD"
    remote = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"origin/{own}^{{commit}}"], cwd=cwd,
                            capture_output=True, text=True)
    return "HEAD" if remote.returncode else f"origin/{own}"


def done_evidence(config: dict, card: int, cwd=None) -> tuple[str, str | None]:
    """A bug card's done line's reproduction verdict, ` (reproduction: <verdict>: <why>)`, at the head its changed
    files are read from (card_head), from the runs `colony check reproduce` recorded (checks.repro_verdict), with the
    card's body read for it, which done_files reuses. "" for a card that wants no reproduction, and ("", None) outside
    a clone of the repo, as done_files goes, or when the card can't be read: missing evidence is shown and counted in
    review, and never stops a done line."""
    from colony import checks

    cwd = cwd or Path.cwd()
    try:
        if not same_repo(config, cwd):
            return "", None
        issue = checks.card_issue(config, card)
    except (cli.ColonyError, OSError, ValueError):
        return "", None
    body = issue.get("body") or ""
    if not checks.bug_lines(issue.get("title") or "", body)[0]:
        return "", body
    try:
        head = card_head(cwd, os.environ.get(cli.SESSION_ENV, "").lower(), card)
        tree, before = checks.tree_of(cwd, head), checks.before_head(cwd, head)
    except (cli.ColonyError, OSError, subprocess.SubprocessError):
        tree, before = None, None
    verdict, why, _ = checks.repro_verdict(checks.reproductions(config, card), tree, before)
    return f" (reproduction: {verdict}: {why})", body


def done_files(config: dict, card: int | None, text: str, cwd=None, body: str | None = None) -> str:
    """A helper's done comment with its branch's changed files attached, read from its diff against the base, so the
    lead never relies on a list the helper typed. The branch is the folder's HEAD, or the pushed card branch when the
    helper posts from another folder (card_head); for cardless work, with no card, it is the folder's HEAD. Outside a
    clone of the repo, or when git can't tell, the comment goes as it is, and stderr says why. `body` is the card's
    body when the caller has read it already (done_evidence)."""
    from colony import transport

    cwd = cwd or Path.cwd()
    try:
        if not same_repo(config, cwd):
            return text
        try:
            card_body = body if body is not None else "" if card is None else json.loads(wait.gh(
                "issue", "view", str(card), "--repo", config["project"]["repo"], "--json", "body") or "{}"
            ).get("body") or ""
        except (cli.ColonyError, ValueError, AttributeError):
            card_body = ""
        head = "HEAD" if card is None else card_head(cwd, os.environ.get(cli.SESSION_ENV, "").lower(), card)
        _, label, listing = files_report(config, cwd, head=head, body=card_body)
    except (cli.ColonyError, OSError, subprocess.SubprocessError) as e:
        print(f"{cli.NAME} post: the done line goes without its changed files: {e}", file=sys.stderr)
        return text
    return f"{text}\n\n{transport.attachment(label, listing)}"


# Commands


def need_cards(config: dict) -> None:
    """Refuse a card command in hack mode, which has no cards."""
    if wait.hack(config):
        raise cli.ColonyError("hack mode has no cards: hand a task out with a `start:` line on the board")


def open_cards(config: dict) -> list[dict]:
    """The repo's open cards, each with its number, title and body."""
    listed = json.loads(wait.gh("issue", "list", "--repo", config["project"]["repo"], "--state", "open", "--json",
                                "number,title,body", "--limit", "1000") or "[]")
    return [issue for issue in listed if isinstance(issue, dict) and is_card(issue)]


def overlaps_command(config: dict, args) -> int:
    """`colony card overlaps`: every pair of open cards that plan to touch the same paths."""
    need_cards(config)
    cards = open_cards(config)
    pairs = 0
    for i, card in enumerate(cards):
        for found in overlaps(card.get("body") or "", cards[i + 1:], skip=card["number"]):
            pairs += 1
            print(f"#{card['number']} {card.get('title', '')} and #{found.number} {found.title}: {found.text()}")
    if not pairs:
        print("no two open cards plan to touch the same paths")
        return 0
    print(f"{pairs} overlapping pair{'s' if pairs != 1 else ''}: give each pair to one helper, or make one card wait "
          f"for the other with `{cli.NAME} card waits <n> <other>`")
    return 0


def waits_command(config: dict, args) -> int:
    """`colony card waits <n> <cards>`: set the cards card n waits for, or clear its wait with ""."""
    need_cards(config)
    repo = config["project"]["repo"]
    numbers = wait.card_numbers(args.cards)
    if args.card in numbers:
        raise cli.ColonyError(f"card #{args.card} can't wait for itself")
    found = json.loads(wait.gh("issue", "view", str(args.card), "--repo", repo, "--json", "body") or "{}")
    body = with_waits(found.get("body") or "", numbers)
    wait.gh("issue", "edit", str(args.card), "--repo", repo, "--body", body)
    print(f"#{args.card} waits for {refs(numbers)}" if numbers else f"#{args.card} waits for nothing now")
    return 0


def move_target(new: str, old: str = "") -> str:
    """The lead a move goes to, `--to`, by its name: refused when it is no lead's name, or the lead it moves from."""
    new = new.lower()
    if not cli.lead_named(new) or new == cli.LEAD:
        raise cli.ColonyError(f"{new} is no lead's name: move to a lead by its name, such as ana-web-lead; "
                              f"`{cli.NAME} leads` lists them")
    if new == old:
        raise cli.ColonyError(f"{new} leads it already")
    return new


def move_cards(config: dict, old: str, new: str, numbers: list[int] | None = None) -> list[int]:
    """Set the board's Lead field to lead `new` on cards `numbers`, or on every open card `old` leads; return them."""
    if numbers is None:
        numbers = sorted(item["number"] for item in board.items(board.need_board(config)) if item.get("number")
                         and board.is_open_card(item) and board.field_value(item, "Lead").lower() == old)
    for number in numbers:
        board.set_fields(config, number, [("Lead", new)])
    return numbers


def move_command(config: dict, args) -> int:
    """`colony card move <n> --to <lead>`: move one card to another lead, by its board Lead field, with one line on
    the card to the lead it leaves and one to the lead it joins. `colony plan move` moves a whole task group."""
    from colony import folders

    need_cards(config)
    item = next((item for item in board.items(board.need_board(config)) if item.get("number") == args.card), None)
    old = board.field_value(item, "Lead").lower() if item else ""
    new = move_target(args.to, old)
    me = wait.lead_name(config, args)
    move_cards(config, old, new, [args.card])
    if old and old != me:
        folders.tell(config, old, f"moved: #{args.card} is {new}'s now, moved by {me}", me, card=args.card)
    if new != me:
        folders.tell(config, new, f"moved: #{args.card} is yours now{f', from {old}' if old else ''}: "
                                  f"`{cli.NAME} card next` lists it when it is ready", me, card=args.card)
    print(f"#{args.card} is {new}'s now" + (f", moved from {old}; both leads heard." if old else f"; {new} heard."))
    return 0


def next_command(config: dict, args) -> int:
    """`colony card next [--start] [--helper <name>]`: the lead's queue, its ready To do cards oldest first and the
    ones that still wait; --start hands the first ready one to a free helper."""
    need_cards(config)
    lead = (args.lead or wait.lead_name(config, args)).lower()
    items = board.items(board.need_board(config))
    queue = queue_of(config, items, lead)
    if not args.start:
        for item, deps in queue.ready:
            since = f", since {', '.join(queue.view.why(dep) for dep in deps)} landed" if deps else ""
            print(f"ready: #{item['number']} {item.get('title', '')}{since}")
        for item, still, dropped in queue.waiting:
            gone = f"; {refs(dropped)} closed without landing" if dropped else ""
            waits = f"waits for {refs(still)}" if still else "waits"
            print(f"waiting: #{item['number']} {item.get('title', '')}: {waits}{gone}")
        if not queue.ready and not queue.waiting:
            print(f"{lead} has no To do card")
        return 0
    if not queue.ready:
        print(f"nothing of {lead}'s is ready to start" + (f": {len(queue.waiting)} card"
                                                          f"{'s' if len(queue.waiting) != 1 else ''} still wait"
                                                          if queue.waiting else ""))
        return 0
    from colony import capacity

    busy, helpers, alive = busy_helpers(items), live_helpers(config, lead), alive_helpers(config)
    # a warm helper takes the card before a new one opens, one still priming too, before its status shows
    if capacity.warm_state(config).get(lead):
        warm = capacity.warm_helpers(config, lead, capacity.live_statuses(config), busy)
        helpers += [name for name in warm if name not in helpers]
    for item, _ in queue.ready:  # the first ready card no other live helper holds (holder)
        named = title_helper(item.get("title", ""))
        helper = (args.helper or "").lower()
        if not helper:
            if named and named not in busy and (not helpers or named in helpers):
                helper = named
            else:
                helper = next((name for name in helpers if name not in busy), "")
        if not helper:
            raise cli.ColonyError(f"#{item['number']} is next, and no helper of yours is free: open one with "
                                  f"`{cli.NAME} helpers 1 --open`, or name one with --helper")
        held = holder(config, item, helper, lead, alive)
        if held:
            print(f"#{item['number']} is ready, but {held} holds it, so it stays with that helper")
            continue
        printed = start_card(config, item["number"], helper, item.get("title", ""))
        if printed:
            print(printed)
        instead = f", in place of {named}" if named and named != helper else ""
        print(f"#{item['number']} started for {helper}{instead}{moved_from(item, helper)}")
        return 0
    print(f"nothing of {lead}'s is ready to start: another live helper holds each ready card")
    return 0


def files_command(config: dict, args) -> int:
    """`colony card files [<n>] [--branch B] [--base B]`: a branch's changed files from its diff against the base,
    HEAD's by default, and with a card, the ones outside its planned paths."""
    body = None
    if args.card is not None:
        found = json.loads(wait.gh("issue", "view", str(args.card), "--repo", config["project"]["repo"], "--json",
                                   "body") or "{}")
        body = found.get("body") or ""
    _, label, listing = files_report(config, Path.cwd(), base=args.base, head=args.branch or "HEAD", body=body)
    print(label)
    print(listing)
    return 0


def add_card_commands(card_sub) -> None:
    """tidy.add_commands' route to this module: `colony card overlaps`, `waits`, `move`, `next` and `files`."""
    q = card_sub.add_parser("overlaps", help="list every pair of open cards that plan to touch the same folders or "
                                             "files")
    q.set_defaults(run=overlaps_command)
    q = card_sub.add_parser("waits", help="set the cards a card waits for; it starts when they land")
    q.add_argument("card", type=board.card_number, help="the card's issue number")
    q.add_argument("cards", help="the cards it waits for, such as 12,13; \"\" clears its wait")
    q.set_defaults(run=waits_command)
    q = card_sub.add_parser("next", help="the lead: your queue of ready To do cards; --start hands the next to a "
                                         "free helper")
    q.add_argument("--start", action="store_true", help="hand the first ready card to a free helper: the one its "
                                                        "title names, else the first free one")
    q.add_argument("--helper", help="the helper to hand it to, instead")
    q.add_argument("--lead", help="whose queue, by the lead's name; yours by default")
    q.add_argument("--person", help="whose lead you are, when colony.toml names several people")
    q.set_defaults(run=next_command)
    q = card_sub.add_parser("move", help="move one card to another lead, by its board Lead field; `plan move` "
                                         "moves a whole task group")
    q.add_argument("card", type=board.card_number, help="the card's issue number")
    q.add_argument("--to", required=True, metavar="LEAD", help="the lead it moves to, by its name")
    q.add_argument("--person", help="whose lead you are, when colony.toml names several people")
    q.set_defaults(run=move_command)
    q = card_sub.add_parser("files", help="a branch's changed files from its diff against the base, and with a card, "
                                          "the ones outside its planned paths")
    q.add_argument("card", nargs="?", type=board.card_number, help="the card, whose planned paths it checks")
    q.add_argument("--branch", help="the branch to read, such as origin/builder-2/41; HEAD by default")
    q.add_argument("--base", help="the base to compare with, origin/<base> by default")
    q.set_defaults(run=files_command)
