"""The anti-bloat limits, and `colony tidy`, which keeps the cards, the long issues, the board and the worktrees small.

- `colony idea "<one line>"` appends a dated line to the future-work register: `<vault>/future-work.md`, or
  `.colony/future-work.md` where there is no vault (hack and solo). An idea is never an issue.
- `colony card new "<title>" --body … --size S|M|L [--lead <name>]` makes a card, which is an issue only when its work
  starts this week. It refuses a body with no `Folders:` line, when the lead already has `[limits]
  open_cards_per_lead` open cards, counted by the board's Lead field, and when an open issue's title says the same
  thing. It puts the card on the board as To do, names each open card that plans to touch the same paths
  (cards.overlaps), and with `--waits-for` writes the card's `Waits for:` line. `colony card overlaps`, `waits`,
  `next` and `files` live in cards.py.
- `check_kind` is the rule for a card line: a helper sends its lead only done, question, blocked and urgent lines, and
  a lead sends its helpers start, answer and urgent lines. Lead-to-lead lines are free text. `colony post` applies it.
- The coordination issue and each Needs issue rotate at `[limits] issue_comments` comments (`rotate`): the old one
  gets a closing comment with the open items from its last 50 comments and closes, and a fresh one with the same title
  links back to it. `keep_short` makes the same check from the comment count before a post. In hack mode the board
  moves the same way at `[limits] board_comments` comments before a post (`keep_board`), and the fresh board is
  pinned in its place.
- `colony tidy [--dry-run]` closes each finished card GitHub left open, one a merged pull request finished on
  whatever branch it merged into, or whose Status is Done (finished_steps), and adds each reopen after a card's pull
  request merged to the card's quality in the self-improving agent's history, once (reopen_step), and each merged
  revert of a card's merged pull request, once (revert_steps), each at its own time;
  closes a card with no update in `[limits] stale_days`, or moves it to future-work when its work never started; rotates the long issues; archives Done items after `[limits] archive_days`; reads the repo's
  `delete_branch_on_merge` for its report and never changes a repo setting; and removes each finished worktree that is clean (`finished`), keeping and naming a dirty
  one, and keeping an ended batch's until its retro has run (`retro_owed`), with the space it freed, and each clean,
  merged worktree of another clone that sits in this repo's worktrees folder, as a Colony fix card's builder leaves
  one (foreign_worktree_steps); and deletes each branch whose work is on origin's integration branch or base, on
  origin and here (branch_steps), and each local fix branch of a batch whose worktree is gone, with its own worktree
  (fix_steps), unless `[tidy] delete_branches` is false; and removes the state files of helpers with no file changed
  in `[limits] stale_days`, and preview reports and launch files older than that (state_steps), never a live
  session's or a lead's. `--dry-run` also lists the worktrees it
  leaves, with each one's size and last commit date. It prints the counts before and after. `colony batch` runs it
  at its end.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path

from colony import board, cli, portable, wait

LIMITS = {"open_cards_per_lead": 10, "stale_days": 7, "issue_comments": 200, "archive_days": 7, "board_comments": 300,
          "tidy_writes": 20}
SUMMARY_COMMENTS = 50  # a rotation's closing comment lists the open items among the old issue's last 50 comments
NEAR = 0.75  # two titles whose meaningful words overlap this much name the same card
STOP_WORDS = {"a", "an", "the", "to", "of", "and", "or", "for", "in", "on", "with", "is", "it", "at", "by"}
HELPER_KINDS = ("done", "took", "question", "blocked", "urgent")  # took: its own take of its lead's next card
LEAD_KINDS = ("start", "answer", "stop", "urgent")
KIND = re.compile(r"([a-z]+)\s*[:,]", re.I)
OPEN_ITEM = re.compile(r"(question|blocked|urgent)\s*:", re.I)
DECIDES = re.compile(r"\bdecides:\s*(.+?)\s+Default:", re.I)
CARD_BRANCH = re.compile(r"[a-z0-9][a-z0-9.-]*/(\d+)")  # a card's branch, <name>/<n>
NEEDS = re.compile(r"Needs \S+")
MOVED = re.compile(r"Closed at \d+ comments; this thread goes on in #(\d+)")  # the note on an issue that moved on
HOPS = 5  # closed boards a post follows, one after another, before it posts where it is
IDEAS = "## Ideas"


def limits(config: dict) -> dict[str, int]:
    """The [limits] table over LIMITS, each a whole number, at least 1, but tidy_writes, which may be 0: no writes."""
    table = config.get("limits", {}) or {}
    found = {}
    for key, default in LIMITS.items():
        value, least = table.get(key, default), 0 if key == "tidy_writes" else 1
        if isinstance(value, bool) or not isinstance(value, int) or value < least:
            raise cli.ColonyError(f"[limits] {key} must be a whole number of at least {least}, not {value!r}")
        found[key] = value
    return found


def issue_number(url: str) -> int:
    """The number at the end of an issue's address, as `gh issue create` prints it."""
    return int(url.strip().rstrip("/").rsplit("/", 1)[-1])


def card_title(title: str) -> str:
    """A card's title without its `<helper>:` start, such as `login form` for `builder-2: login form`."""
    head, sep, rest = title.partition(":")
    return rest.strip() if sep and cli.SESSION_NAME.fullmatch(head.strip().lower()) else title.strip()


# Lines


BARE_KIND = re.compile(r"([a-z]+)(?:\s*[-–—]\s*|\s+)(?=\S)", re.I)  # a kind word with a space or a dash, no : or ,


def free_text(from_lead: bool, to: str) -> bool:
    """Whether a lead's line goes to another lead or a person, which is free text with no kind."""
    return from_lead and (to.startswith("@") or to.endswith((f"-{cli.LEAD}", f"-{cli.ORCHESTRATOR}")))


def with_kind(from_lead: bool, to: str, sentence: str) -> str:
    """The sentence with the `:` its kind word lacks, or a done's `,`: `done builder-2/41 pushed` reads `done,
    builder-2/41 pushed`, and `question - keep it?` reads `question: keep it?`, since the sender clearly meant that
    kind and its refusal cost a retry (#266). Any other sentence is as it was, for check_kind."""
    if free_text(from_lead, to) or KIND.match(sentence):
        return sentence
    found = BARE_KIND.match(sentence)
    kind = found[1].lower() if found else ""
    if kind not in (LEAD_KINDS if from_lead else HELPER_KINDS):
        return sentence
    return f"{kind}{',' if kind == 'done' else ':'} {sentence[found.end():]}"


def check_kind(from_lead: bool, to: str, sentence: str) -> None:
    """Refuse a card line of a kind its sender may not send. A helper's line to its lead starts done, question:,
    blocked: or urgent:, and a lead's line to a helper starts start:, answer: or urgent:. A lead's line for another
    lead, `<person>-lead`, `@<login>` or `@all`, is free text. Progress goes in the board's fields, never in a line."""
    if free_text(from_lead, to):
        return
    found = KIND.match(sentence)
    kind = found[1].lower() if found else ""
    allowed = LEAD_KINDS if from_lead else HELPER_KINDS
    if kind in allowed:
        return
    who = "a lead's line to its helper" if from_lead else "a helper's line to its lead"
    kinds = ", ".join(f"`{k}:`" for k in allowed)
    progress = "" if from_lead else f"; progress goes on the board, with `{cli.NAME} board set <n> ...`"
    raise cli.ColonyError(f"{who} starts with {kinds}, and this one starts {sentence.split(' ', 1)[0]!r}{progress}")


# Ideas


def future_work_path(config: dict, root: Path) -> Path:
    """The future-work register: `[knowledge] future_work`, a path from the repo's top, when set. Without it, the one
    register the repo tracks: `future-work.md` or `future-work/README.md` inside the knowledge vault with the vault on,
    and `.colony/future-work.md` without it. With none or several, it refuses and names the setting, so an idea never
    lands in a file nobody chose."""
    if named := str(config.get("knowledge", {}).get("future_work") or "").strip():
        return root / named
    if config.get("features", {}).get("knowledge"):
        where = str(config.get("knowledge", {}).get("vault", "knowledge")).strip().rstrip("/")
        found = [name for name in cli._out(["git", "-C", str(root), "ls-files", "--", where]).splitlines()
                 if name.endswith(("/future-work.md", "/future-work/README.md"))]
    else:
        where = cli.DIR
        found = cli._out(["git", "-C", str(root), "ls-files", "--", f"{where}/future-work.md"]).splitlines()
    if len(found) == 1:
        return root / found[0]
    some = f"{len(found)} future-work registers, {', '.join(found)}" if found else "no committed future-work register"
    raise cli.ColonyError(f"{where}/ holds {some}: name the one for ideas in .colony/colony.toml, as [knowledge] "
                          f'future_work = "{where}/future-work.md" or another path from the repo top')


def add_idea(path: Path, text: str, today: str) -> str:
    """Add `- <today>: <text>` at the end of the register's Ideas section, making the file or the section when it is
    missing, and return the line. When the section holds a table, the idea goes in as a row after its last one, with
    `<today>: <text>` in the first cell and the others empty. An idea too long for one line under wait.MAX_LINE is
    kept cut to fit, with a note (wait.cut_line)."""
    text = " ".join(text.split())
    if not text:
        raise cli.ColonyError("an idea is one line, and this one is empty")
    line = f"- {today}: {wait.cut_line(text, wait.MAX_LINE - 1 - len(f'- {today}: '), 'the idea')}"
    page = path.read_text() if path.exists() else ("# Future work\n\nIdeas and deferred work, one dated line each. None "
                                                    "of them is a card: a card is an issue only when its work starts "
                                                    "this week.\n")
    start = page.find(f"\n{IDEAS}\n")
    if start == -1:
        page = page.rstrip("\n") + f"\n\n{IDEAS}\n\n{line}\n"
    else:
        end = page.find("\n## ", start + 1)
        end = len(page) if end == -1 else end
        lines = page[:end].split("\n")
        heading = lines.index(IDEAS)
        rows = [i for i, row in enumerate(lines) if i > heading and row.lstrip().startswith("|")]
        if rows:
            cells = lines[rows[0]].strip().strip("|").count("|") + 1
            line = f"| {today}: {text} |" + " |" * (cells - 1)
            lines.insert(rows[-1] + 1, line)
            page = "\n".join(lines) + page[end:]
        else:
            section = page[:end].rstrip("\n")
            page = f"{section}\n{line}\n" + (f"\n{page[end:].lstrip(chr(10))}" if end < len(page) else "")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, newline="\n")
    return line


def idea(config: dict, args) -> int:
    """`colony idea "<one line>"`: write an idea to the future-work register, never as an issue."""
    path = future_work_path(config, cli.repo_root())
    line = add_idea(path, args.text, board.utcnow().strftime("%Y-%m-%d"))
    print(f"{path}: {line}")
    print("Commit it with your next change.")
    return 0


# Cards


def title_words(title: str) -> list[str]:
    """A title's words, lowercase and without punctuation, after its `<helper>:` start."""
    return re.findall(r"[a-z0-9]+", card_title(title).lower())


def duplicate(title: str, issues: list[dict]) -> dict | None:
    """The open issue whose title names the same card: the same words, ignoring case and punctuation, or meaningful
    words that overlap by NEAR or more."""
    mine = title_words(title)
    words = set(mine) - STOP_WORDS
    for issue in issues:
        theirs = title_words(issue.get("title", ""))
        if theirs == mine:
            return issue
        other = set(theirs) - STOP_WORDS
        if words and other and len(words & other) / len(words | other) >= NEAR:
            return issue
    return None


def open_issues(repo: str, bodies: bool = False) -> list[dict]:
    """The repo's open issues, each as {number, title}, and its body too with `bodies`."""
    return wait.gh_json("issue", "list", "--repo", repo, "--state", "open", "--json",
                        "number,title,body" if bodies else "number,title", "--limit", "1000")


def is_tracking(title: str) -> bool:
    """Whether an issue is one of Colony's own threads, the coordination issue or a Needs issue, and not a card."""
    return title == wait.COORDINATION or NEEDS.fullmatch(title) is not None


def lead_cards(items: list[dict], lead: str) -> list[dict]:
    """The board's open cards whose Lead field names `lead`."""
    return [item for item in items if board.is_open_card(item)
            and board.field_value(item, "Lead").lower() == lead.lower()]


class Duplicate(cli.ColonyError):
    """A new card's title names an open issue's card: `number` is that issue."""

    def __init__(self, number: int, title: str):
        super().__init__(f"#{number} is already open as {title!r}: add to it instead of opening a duplicate")
        self.number = number


def board_cards(config: dict) -> tuple[dict | None, list[dict]]:
    """The board and its items, which make_card counts the lead's open cards on, or (None, []) with the board off."""
    found = board.need_board(config) if config.get("features", {}).get("board", True) else None
    return found, board.items(found) if found else []


def card_reads(config: dict, bodies: bool) -> tuple[list[dict], tuple[dict | None, list[dict]]]:
    """make_card's two reads, the repo's open issues (with their bodies when `bodies`) and the board's cards
    (board_cards), side by side: one waited on the other, a board of three pages at about 1.5 s each (wait.side_by_side).
    """
    issues, held = wait.side_by_side(lambda read: read(), [lambda: open_issues(config["project"]["repo"], bodies),
                                                          lambda: board_cards(config)])
    return issues, held


def make_card(config: dict, title: str, body: str, size: str, lead: str, capped: bool = True,
              issues: list[dict] | None = None, kin: str = "", held: tuple | None = None) -> int:
    """Make a card, an issue on the board as To do with its Lead and Size, and return its number. It refuses in hack
    mode, at the lead's `[limits] open_cards_per_lead` when `capped`, and on a duplicate of an open issue (Duplicate).
    `colony batch` makes the findings its last round leaves open uncapped, since they come from finished work.
    `issues` are the repo's open issues when the caller read them already, and `held` the board and its cards
    (board_cards), read with them (card_reads). An open issue whose title starts with `kin`, a family of cards with
    one title pattern such as a self-improve round's `Colony fix: <cause>`, counts against the limit but is never
    taken for a duplicate, since its title differs from this one only by its cause."""
    if wait.hack(config):
        raise cli.ColonyError("hack mode has no cards: hand a task out with a `start:` line on the board")
    repo, lead = config["project"]["repo"], lead.lower()
    if not title or not body.strip():
        raise cli.ColonyError("a card needs a title and a --body")
    limit = limits(config)["open_cards_per_lead"]
    if issues is None and held is None:
        issues, held = card_reads(config, bodies=False)
    issues = open_issues(repo) if issues is None else issues
    found, on = held if held is not None else board_cards(config)
    count = len(lead_cards(on, lead)) if found else \
        len([issue for issue in issues if not is_tracking(issue.get("title", ""))])
    if capped and count >= limit:
        raise cli.ColonyError(f"{lead} has {count} open cards, and [limits] open_cards_per_lead is {limit}: close or "
                              "finish one first")
    same = duplicate(title, [i for i in issues if not (kin and str(i.get("title", "")).startswith(kin))])
    if same is not None:
        raise Duplicate(same["number"], same.get("title", ""))
    from colony import cards, presence

    named = cards.title_helper(title)  # a builder another lead's open card names is that lead's (cards.reserved)
    if found and named in cards.reserved(on, lead):
        try:  # unless the helper that took that card has stopped
            alive = {s.name.lower() for s in presence.everyone(config)[0] if s.kind == "helper"}
        except (cli.ColonyError, OSError, ValueError, KeyError):
            alive = None
        cards.refuse_reserved(named, cards.reserved(on, lead, alive), "no card made")
    number = issue_number(wait.gh("issue", "create", "--repo", repo, "--title", title, "--body", body))
    if found:
        for again in (True, False):  # each board write is safe to repeat, so GitHub's own failure gets one more try
            try:
                board.set_fields(config, number, [("Status", "To do"), ("Lead", lead), ("Size", size)], found=found,
                                 new=again)  # a retry reads the item: the first try may have added it
                break
            except cli.ColonyError as e:
                if not (again and isinstance(e, wait.GhError) and wait.GH_DOWN.search(str(e))):
                    raise cli.ColonyError(f"made #{number}, but the board didn't take it: {e}") from None
    return number


def card_new(config: dict, args) -> int:
    """`colony card new "<title>" --body … --size S|M|L [--summary <words>] [--lead <name>] [--waits-for N,N]`: make a
    card and put it on the board as To do, with its Lead and Size. It refuses a body with no `Folders:` line, since
    `colony take` refuses such a card later, a bug card with no `Reproduce:` line (cards.refuse_unreproduced), at the
    lead's open-card limit, and on a duplicate of an open issue. Its first line is `Asked:`, the person's words,
    checked against what they typed (asked.card_line): --asked gives it, else the body's own, else a bug card's
    `Report:` line stands for it, else the lead's plan gives it, else a note says what to add. It
    names each open card that plans to touch the same folders or files, and with --waits-for writes the card's `Waits
    for:` line, so the card starts once those land. --summary writes a `Summary:` line first, the plain words the
    dashboard shows for the card (progress.summary_of)."""
    from colony import asked, boot

    lead = (args.lead or wait.lead_name(config, args)).lower()
    plan = boot.read_plan(config, lead)
    if plan and plan["groups"] and all(g.get("done_at") for g in plan["groups"]):
        plan = None  # a finished plan's request is no longer this card's
    body, notes = (args.body, []) if wait.hack(config) else asked.card_line(
        config, args.body, getattr(args, "asked", None) or "", plan)
    _, lines = new_card(config, args.title, body, args.size, lead, getattr(args, "summary", None) or "",
                        getattr(args, "waits_for", None) or [])
    print("\n".join([*lines, *notes]))
    return 0


def new_card(config: dict, title: str, body: str, size: str, lead: str, summary: str = "",
             waits: list[int] = (), issues: list[dict] | None = None, kin: str = "") -> tuple[int, list[str]]:
    """`colony card new`'s path, for it and for a self-improve round's card (improve.file_card): check the body's
    `Folders:` line and a bug card's `Reproduce:` line, write its `Waits for:`, `Summary:` and derived `predicted:`
    lines, make the card (make_card, with its open-card limit and duplicate check against `issues`, the repo's open
    issues, read when None, and `kin`), and return its number with the lines `card new` prints."""
    from colony import cards, cycle

    if not wait.hack(config) and not cli.card_folders(body or ""):  # hack mode refuses every card, in make_card
        raise cli.ColonyError("a card's --body names the folders it touches on a `Folders:` line, such as "
                              "`Folders: apps/web/, tests/`: `colony take` refuses a card without one")
    if not wait.hack(config):  # a bug card carries its Reproduce: line (cards.refuse_unreproduced)
        cards.refuse_unreproduced(title, body)
    if not wait.hack(config):  # a UI card or a redesign carries its Experience brief, and a redesign its directions
        cards.refuse_unbriefed(config, body)
    from colony import journeys

    journeys.refuse_unknown(config, body)  # a Steps: line names only steps the journey map holds
    title, lead, given = " ".join(title.split()), lead.lower(), body
    body = body if wait.hack(config) else cards.with_directions(config, body)
    body = cards.with_waits(body, list(waits)) if waits else body
    if summary := " ".join((summary or "").split()):  # the plain line the dashboard shows
        body = f"Summary: {summary}\n\n{body}"
    derived = None if wait.hack(config) or cycle.prediction_of(body or "") else cycle.derived_prediction(config, size)
    if derived:  # a card's predicted minutes and tokens come from its size when its body predicts none
        body = f"{body.rstrip()}\n\n{derived}"
    held = None
    if issues is None and not wait.hack(config):
        issues, held = card_reads(config, bodies=True)
    number = make_card(config, title, body, size, lead, issues=issues, kin=kin, held=held)
    lines = [f"#{number} {title} (Status=To do, Lead={lead}, Size={size})"]
    if waits:
        open_numbers = {issue.get("number") for issue in issues or []}
        lines.append(f"#{number} waits for {cards.refs(list(waits))}, and starts once "
                     f"{'it lands' if len(waits) == 1 else 'they land'}"
                     + "".join(f"; #{n} is not open, so it may have landed already" for n in waits
                               if n not in open_numbers))
    lines += cards.prose_lines(body) + cards.overlap_lines(number, cards.overlaps(body, issues or [], skip=number))
    if offer := journeys.offer_line(config, body):
        lines.append(offer)
    if calibrated := derived or cycle.calibration_line(config, size, cycle.prediction_of(given)):
        lines.append(calibrated)
    return number, lines


# Long issues


def issue_info(repo: str, number: int) -> dict:
    """One issue as the REST API answers it: its state, title, body and comment count, in one cheap call."""
    info = json.loads(wait.gh("api", f"repos/{repo}/issues/{number}") or "{}")
    if not isinstance(info, dict) or "comments" not in info:
        raise cli.ColonyError(f"GitHub gave no comment count for #{number}")
    return info


def open_items(comments: list[dict], needs: bool) -> list[str]:
    """The open items in a run of comments: each `question:`, `blocked:` or `urgent:` line, and on a Needs issue
    each decision posted after the person's last answer, which is a line with no `(from …)`."""
    found, decisions = [], []
    for comment in comments:
        for raw in (comment.get("body") or "").splitlines():
            line = wait.MARKUP.sub("", wait.PREFIX.sub("", wait.MARKUP.sub("", raw)))
            addressed = wait.LINE.match(line)
            sentence = addressed[2] if addressed else line
            if OPEN_ITEM.match(sentence):
                found.append(line)
            elif needs and DECIDES.search(sentence):
                decisions.append(line)
            elif needs and addressed and not wait.SIGNED.search(line):
                decisions = []  # the person answered: what came before is settled, as far as a line can tell
    return found + [f"unanswered: {line}" for line in decisions]


def continued_body(old: str, number: int, count: int) -> str:
    """A rotated issue's body: the old one's text, without its own `Continues` line, and a link to the old issue."""
    text = "\n".join(line for line in (old or "").splitlines() if not line.startswith("Continues #")).strip()
    return f"{text}\n\nContinues #{number}, closed at {count} comments." if text else f"Continues #{number}."


def fresh_issue(repo: str, number: int, info: dict) -> int:
    """Open the successor of a full issue, with its title and a body that links back to it; return its number."""
    return issue_number(wait.gh("issue", "create", "--repo", repo, "--title", info.get("title", ""), "--body",
                                continued_body(info.get("body", ""), number, int(info.get("comments", 0)))))


def rotate(config: dict, number: int, info: dict, new: int | None = None) -> int:
    """Close a full issue and open its successor with the same title, or move it to `new` when that is open already;
    return the new number. The old issue first gets a closing comment with the open items from its last
    SUMMARY_COMMENTS comments. A new coordination issue is checked for a twin another computer opened in the same
    moment (settle), and the one kept is remembered at once, so this computer's posts and wait follow it. The hack
    board settles its own twins (move_board)."""
    repo, title, count = config["project"]["repo"], info.get("title", ""), int(info.get("comments", 0))
    comments = json.loads(wait.gh("issue", "view", str(number), "--repo", repo, "--json", "comments") or "{}")
    items = open_items((comments.get("comments") or [])[-SUMMARY_COMMENTS:], NEEDS.fullmatch(title) is not None)
    new = new or fresh_issue(repo, number, info)
    # Each copy starts `carried:`, so no wait takes it a second time: every wait read it on the old issue.
    listed = "\n".join(f"- {wait.CARRIED}{item[:wait.MAX_LINE]}" for item in items) or "- none found"
    wait.gh("issue", "comment", str(number), "--repo", repo, "--body",
            f"Closed at {count} comments; this thread goes on in #{new}.\n\nOpen items from its last "
            f"{SUMMARY_COMMENTS} comments:\n{listed}")
    wait.gh("issue", "close", str(number), "--repo", repo)
    if title == wait.COORDINATION:
        try:
            new = settle(repo, info, number, new)
        except (cli.ColonyError, ValueError, KeyError, TypeError) as e:
            print(f"{cli.NAME}: the coordination issue moved to #{new}, which was not checked for a twin: {e}",
                  file=sys.stderr)
        wait.coordination_issue(repo, config["project"]["name"], moved=new)
    return new


def keep_short(config: dict, number: int) -> int:
    """Before a post on the coordination or a Needs issue: rotate it when it holds [limits] issue_comments comments,
    and return the issue to post on. It reads one comment count, and a failure never stops the post."""
    try:
        info = issue_info(config["project"]["repo"], number)
        if info.get("state") == "open" and int(info["comments"]) >= limits(config)["issue_comments"]:
            return rotate(config, number, info)
    except (cli.ColonyError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the comment count of #{number} was not checked: {e}", file=sys.stderr)
    return number


def board_path(config: dict) -> Path:
    """Where this computer remembers the fresh issue the hack board moved to, keyed by [messages] board."""
    return wait.state_path(config["project"]["name"], "board")


def board_now(config: dict) -> int:
    """The hack board's issue as this computer last saw it: [messages] board, or the fresh issue it moved to. It makes
    no call."""
    from colony import transport

    start = transport.board_issue(config)
    known = wait.read_json(board_path(config), {})
    moved = known.get(str(start)) if isinstance(known, dict) else None
    return moved if isinstance(moved, int) and not isinstance(moved, bool) and moved > start else start


def made_path(config: dict) -> Path:
    """Where this computer remembers each fresh board it opened, keyed by the full board it opened it for, so a move
    that stopped half-way is finished on the board it made, never on a second one."""
    return wait.state_path(config["project"]["name"], "board-made")


def notes(repo: str, number: int, count: int, later: bool = True) -> list[int]:
    """The issues that the moved notes on issue `number` point to, after it, lowest first; with `later` False, before
    it too, as on a twin settle closed. A note is near the end, so this reads the last two pages of `count`
    comments."""
    last, found = max(1, -(-count // 100)), set()
    for page in range(max(1, last - 1), last + 1):
        listed = json.loads(wait.gh("api", f"repos/{repo}/issues/{number}/comments?per_page=100&page={page}") or "[]")
        for comment in listed if isinstance(listed, list) else []:
            note = MOVED.match((comment.get("body") or "") if isinstance(comment, dict) else "")
            if note and (int(note[1]) > number or not later and int(note[1]) != number):
                found.add(int(note[1]))
    return sorted(found)


def open_after(repo: str, title: str, number: int) -> list[int]:
    """The open issues with this title after `number`, lowest first, as GitHub's search finds them. A brand-new issue
    can be missing for a while, so a moved note comes first wherever there is one."""
    listed = json.loads(wait.gh("issue", "list", "--repo", repo, "--state", "open", "--search", f'"{title}" in:title',
                                "--json", "number,title", "--limit", "20") or "[]")
    return sorted(issue["number"] for issue in listed
                  if issue.get("title") == title and isinstance(issue.get("number"), int) and issue["number"] > number)


def successor(repo: str, info: dict, number: int) -> int | None:
    """The fresh board a full or closed one moved to, or None: the lowest issue its moved notes point to, else the
    lowest open issue with its title after it. The lowest wins, so when two posts moved the board at once, Colony and
    tools/board agree on one."""
    pointed = notes(repo, number, int(info.get("comments", 0)))
    if pointed:
        return pointed[0]
    later = open_after(repo, info.get("title", ""), number)
    return later[0] if later else None


def settle(repo: str, info: dict, number: int, new: int) -> int:
    """After the board or the coordination issue `number` moved to `new`: when another post or computer moved it at the
    same moment, keep the lowest fresh issue and close each other one with a note that points to it. Return the issue
    kept. Each mover reads the old issue's notes after posting its own, so the later of two always sees both."""
    title, count = info.get("title", ""), int(info.get("comments", 0)) + 1  # rotate's own note is one more
    found = {new, *notes(repo, number, count), *open_after(repo, title, number)}
    keep = min(found)
    for other in sorted(found - {keep}):
        twin = issue_info(repo, other)
        if twin.get("state") == "open":
            wait.gh("issue", "comment", str(other), "--repo", repo, "--body",
                    f"Closed at {twin['comments']} comments; this thread goes on in #{keep}. Two moves of this thread "
                    f"came at once, and #{keep} is the one kept.")
            wait.gh("issue", "close", str(other), "--repo", repo)
    return keep


def move_board(config: dict, number: int, info: dict) -> int:
    """Move a full board to a fresh pinned issue and return it. A fresh board that is open already, from another
    post's move or from this computer's move that stopped half-way, is taken instead of opening one more."""
    repo, made = config["project"]["repo"], wait.read_json(made_path(config), {})
    new = made.get(str(number)) if isinstance(made, dict) else None
    new = new if isinstance(new, int) and not isinstance(new, bool) and new > number else successor(repo, info, number)
    if new is None:
        new = fresh_issue(repo, number, info)
        wait.write_json(made_path(config), {str(number): new})
    new = rotate(config, number, info, new)
    try:
        new = settle(repo, info, number, new)
    except (cli.ColonyError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the board moved to #{new}, which was not checked for a twin: {e}", file=sys.stderr)
    for action, issue in (("unpin", number), ("pin", new)):
        try:
            wait.gh("issue", action, str(issue), "--repo", repo)
        except cli.ColonyError as e:
            print(f"{cli.NAME}: #{issue} was not {action}ned, and the board works anyway: {e}", file=sys.stderr)
    return new


def keep_board(config: dict) -> int:
    """Before a post on the hack board: follow a closed board to the fresh one it moved to, and move a board that holds
    [limits] board_comments comments to a fresh pinned issue with the same title (move_board), so a read stays short.
    Return the issue to post on, which this computer remembers. It reads one issue, and a failure never stops the
    post."""
    from colony import transport

    repo, start, number = config["project"]["repo"], transport.board_issue(config), board_now(config)
    try:
        info = issue_info(repo, number)
        for _ in range(HOPS):
            later = successor(repo, info, number) if info.get("state") == "closed" else None
            if later is None:
                break
            number, info = later, issue_info(repo, later)
        if info.get("state") == "open" and int(info["comments"]) >= limits(config)["board_comments"]:
            number = move_board(config, number, info)
    except (cli.ColonyError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME}: the board #{number} was not checked: {e}", file=sys.stderr)
    if number != board_now(config):
        wait.write_json(board_path(config), {str(start): number})
    return number


# Worktrees


def worktrees(root: Path) -> list[dict]:
    """The repo's worktrees from `git worktree list --porcelain`, each as {path, branch, main}. The first is the main
    checkout."""
    run = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True, text=True)
    if run.returncode:
        raise cli.ColonyError(f"git worktree list failed: {run.stderr.strip()[:200]}")
    found = []
    for block in run.stdout.strip().split("\n\n"):
        entry = dict(line.partition(" ")[::2] for line in block.splitlines() if line.strip())
        if "worktree" in entry:
            found.append({"path": portable.native(entry["worktree"]), "branch": entry.get("branch", "").removeprefix("refs/heads/"),
                          "main": not found, "locked": "locked" in entry, "bare": "bare" in entry})
    return found


def dirt(path: str) -> str:
    """What keeps a worktree: uncommitted or untracked changes, or "" when it is clean."""
    run = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True, text=True)
    if run.returncode:
        return "git can't read it"
    return "uncommitted or untracked changes" if run.stdout.strip() else ""


def card_closed(repo: str, number: int, open_numbers: set[int], closing: set[int]) -> bool:
    """Whether card `number` is closed, or closes in this tidy. An issue not on the open list is asked about once."""
    if number in closing:
        return True
    if number in open_numbers:
        return False
    try:
        state = json.loads(wait.gh("issue", "view", str(number), "--repo", repo, "--json", "state") or "{}")
    except (cli.ColonyError, ValueError):
        return False
    return state.get("state") == "CLOSED"


# colony tidy


@dataclass
class Tally:
    """What tidy counts: open cards per lead, comments per long issue, and what it changed."""

    cards: dict[str, int] = field(default_factory=dict)
    comments: dict[str, int] = field(default_factory=dict)
    closed: int = 0
    moved: int = 0
    finished: int = 0
    rotated: int = 0
    archived: int = 0
    removed: int = 0
    freed: int = 0
    kept: list[str] = field(default_factory=list)
    retros: list[str] = field(default_factory=list)
    others: list[str] = field(default_factory=list)
    removing: list[str] = field(default_factory=list)
    dropping: list[str] = field(default_factory=list)
    setting: str = "not read"
    deleted: int = 0
    unmerged: int = 0
    branches: str = ""
    cleared: int = 0
    later: dict[str, int] = field(default_factory=dict)


@dataclass
class Step:
    """One change tidy makes: the line that says it, the change, and its effect on the tally; `github` when the
    change is a write to GitHub, which [limits] tidy_writes caps (budgeted), and the card a close is for."""

    says: str
    do: Callable[[], str | None]
    effect: Callable[[Tally], None]
    github: bool = False
    card: int | None = None


def budgeted(steps: list[Step], kind: str, before: Tally, room: list[int]) -> list[Step]:
    """The steps a run makes, in the order given: each GitHub write while `room` has some left, counting it off, and
    every other step. The writes past it wait for a later run and are counted under `kind` in before.later.

    On 2026-12-17 one trial batch's tidy archived 230 board items in five minutes, a backlog no earlier run had
    cleared, once Colony no longer spread its own writes out. GitHub's secondary limits allow about 80
    content-creating requests a minute and 500 an hour for a login, shared by every session on it, so a run makes at
    most [limits] tidy_writes (20) of them, the oldest first, and a backlog drains over the next runs."""
    kept = []
    for step in steps:
        if step.github and room[0] <= 0:
            before.later[kind] = before.later.get(kind, 0) + 1
            continue
        room[0] -= step.github
        kept.append(step)
    return kept


def card_steps(config: dict, root: Path, items: list[dict], now: datetime, after: Tally,
               skip: set | frozenset = frozenset()) -> tuple[list[Step], set]:
    """Close each open card with no update in [limits] stale_days, or move it to future-work when it is still To do,
    with one line on the card that says why; return the steps and the cards they close. The cards in `skip` close as
    finished instead (finished_steps)."""
    repo, days = config["project"]["repo"], limits(config)["stale_days"]
    steps, closing = [], set()
    for item in sorted(items, key=lambda item: board.last_touched(item) or now):  # the oldest first (budgeted)
        touched = board.last_touched(item)
        if not board.is_open_card(item) or item.get("number") is None or touched is None or item["number"] in skip:
            continue
        if now - touched < timedelta(days=days):
            continue
        number, lead = item["number"], board.field_value(item, "Lead") or "(no lead)"
        since = touched.strftime("%Y-%m-%d")
        closing.add(number)
        if board.squash(board.field_value(item, "Status")) == board.squash("To do"):
            why = f"moved to future-work: its work never started, and it shows no update since {since}"
            entry = f"{card_title(item.get('title') or f'card #{number}')} (was #{number})"

            def move(number=number, why=why, entry=entry):
                add_idea(future_work_path(config, root), entry, now.strftime("%Y-%m-%d"))
                close_card(repo, number, why)

            steps.append(Step(f"#{number}: {why}", move, lambda t, lead=lead: count_off(t, lead, "moved"), True,
                              number))
        else:
            why = f"closed: it shows no update since {since}; reopen it when its work starts again"
            steps.append(Step(f"#{number}: {why}", lambda number=number, why=why: close_card(repo, number, why),
                              lambda t, lead=lead: count_off(t, lead, "closed"), True, number))
    return steps, closing


def close_card(repo: str, number: int, why: str, reason: str = "not planned") -> None:
    """Close a card as not planned, or as completed, with one line that says why."""
    wait.gh("issue", "close", str(number), "--repo", repo, "--reason", reason, "--comment", f"tidy: {why}")


def finished_steps(config: dict, items: list[dict], pulls: Callable[[], list[dict]]) -> tuple[list[Step], set]:
    """Close each card GitHub left open though its work is finished, as completed, with one line that says why: one
    whose board Status is Done, or one a merged pull request finishes, on whatever branch it merged into
    (cards.finishing). GitHub closes a card by itself only when a pull request that says `Closes #<n>` merges into
    the repo's default branch, so the cards of an integration branch stayed open. A reopen holds: a card reopened
    after the pull request merged stays open until a newer one merges or its Status is Done (reopen_holds), so tidy
    never closes again a card whose lead reopened it for its next part. Each such reopen also goes into the card's
    quality once (reopen_step). Return the steps and the cards."""
    from colony import cards, improve

    repo, steps, closing = config["project"]["repo"], [], set()
    still = [item for item in items if item.get("number") is not None and item.get("state") in ("", "OPEN")]
    if not still:
        return [], set()
    helpers = {item["number"]: cards.title_helper(item.get("title", "")) or board.field_value(item, "Helper").lower()
               for item in still}
    merged = cards.finishing(pulls(), helpers)
    reopens = reopened(repo, sorted(number for number in merged if number in helpers))
    history = improve.read() if reopens and improve.enabled(config) else None
    for item in still:
        number, lead = item["number"], board.field_value(item, "Lead") or "(no lead)"
        pull = merged.get(number)
        held = pull and reopen_holds(reopens, number, pull)
        if held and history is not None and (step := reopen_step(config, history, number, reopens[number], pull)):
            steps.append(step)
        if held and board.squash(board.field_value(item, "Status")) != board.squash(board.DONE):
            print(f"  #{number}: left open: {held}")
            continue
        if pull and not held:
            why = (f"closed: #{pull['number']} merged into {pull.get('baseRefName') or 'its base'}, which finishes it; "
                   "GitHub closes a card by itself only when a pull request merges into the default branch")
        elif board.squash(board.field_value(item, "Status")) == board.squash(board.DONE):
            why = "closed: its Status on the board is Done"
        else:
            continue
        closing.add(number)
        # A Done card is off the lead's open count already, and with no board there is no count.
        counted = board.is_open_card(item) and item.get("on_board", True)
        steps.append(Step(f"#{number}: {why}",
                          lambda number=number, why=why: close_card(repo, number, why, reason="completed"),
                          lambda t, lead=lead, counted=counted: count_off(t, lead, "finished") if counted
                          else setattr(t, "finished", t.finished + 1), True, number))
    return steps, closing


def reopen_step(config: dict, history: list[dict], number: int, at: str, pull: dict) -> Step | None:
    """The step that adds a reopen after the card's pull request merged to its quality (improve.quality), at the
    reopen's time, so it joins the task done before it, or None when the history holds that reopen already."""
    from colony import improve

    if any(r["kind"] == "quality" and r.get("card") == number and r.get("reopened_at") == at for r in history):
        return None

    def add() -> None:
        improve.quality(config, number, reopened_at=at)

    return Step(f"#{number}: reopened at {at} after #{pull['number']} merged: added to its quality", add,
                lambda t: None)


REVERTS = re.compile(r"\breverts\s+(?:[\w.-]+/[\w.-]+)?#(\d+)\b", re.I)  # GitHub's revert body: Reverts owner/repo#<n>
REVERT_BRANCH = re.compile(r"revert-(\d+)-")  # and its branch: revert-<n>-<the reverted branch>


def revert_steps(config: dict, pulls: list[dict]) -> list[Step]:
    """The steps that add each merged revert of a card's merged pull request to the card's quality (improve.quality):
    a pull request whose body says `Reverts <repo>#<n>`, or whose branch is GitHub's `revert-<n>-…`, reverts pull
    request <n>, and the cards <n> finishes are the ones its body closes and its own card branch, `<helper>/<card>`.
    The record is written at the time <n> merged, so it joins the part <n> finished, even when the card's next part
    was done before the revert merged; `reverted_at` keeps the revert's own merge time. Only a card the history holds a
    finished task for gets one, and each revert once."""
    from colony import cards, cycle, improve

    by_number = {pull["number"]: pull for pull in pulls if pull.get("number") is not None}
    history, steps = None, []
    for pull in pulls:
        at = str(pull.get("mergedAt") or "")
        found = REVERTS.search(pull.get("body") or "") or REVERT_BRANCH.match(str(pull.get("headRefName", "")))
        reverted = by_number.get(int(found[1])) if found and at else None
        if not reverted or not reverted.get("mergedAt"):
            continue
        numbers = {int(n) for n in cards.CLOSING.findall(reverted.get("body") or "")}
        if branch := cards.CARD_BRANCH.fullmatch(str(reverted.get("headRefName", ""))):
            numbers.add(int(branch[2]))
        history = improve.read() if history is None else history
        for number in sorted(numbers):
            if not any(r["kind"] == "task" and r.get("card") == number for r in history) or any(
                    r["kind"] == "quality" and r.get("card") == number and r.get("reverted_at") == at for r in history):
                continue
            steps.append(Step(f"#{number}: #{reverted['number']} was reverted by #{pull['number']}, merged at {at}: "
                              "added to its quality",
                              lambda number=number, at=at, when=cycle.moment(reverted["mergedAt"]).timestamp():
                              improve.quality(config, number, now=when, reverted_at=at),
                              lambda t: None))
    return steps


REOPEN_READ = 50  # cards per GraphQL query in reopened


def reopened(repo: str, numbers: list[int]) -> dict[int, str] | None:
    """When each card was last reopened, as GitHub's ISO time, for the cards ever reopened; None when GitHub can't
    say, so finished_steps closes none of them by a pull request (reopen_holds)."""
    owner, _, name = repo.partition("/")
    found: dict[int, str] = {}
    for start in range(0, len(numbers), REOPEN_READ):
        part = numbers[start:start + REOPEN_READ]
        fields = " ".join(f"c{n}: issue(number: {n}) {{ timelineItems(itemTypes: [REOPENED_EVENT], last: 1) "
                          "{ nodes { ... on ReopenedEvent { createdAt } } } }" for n in part)
        try:
            data = board.graphql(f'query {{ repository(owner: "{owner}", name: "{name}") {{ {fields} }} }}')
        except (cli.ColonyError, ValueError):
            return None
        for n in part:
            issue = ((data.get("repository") or {}).get(f"c{n}") or {})
            nodes = (issue.get("timelineItems") or {}).get("nodes") or []
            if nodes and nodes[-1].get("createdAt"):
                found[n] = str(nodes[-1]["createdAt"])
    return found


def reopen_holds(reopens: dict[int, str] | None, number: int, pull: dict) -> str:
    """Why a reopen keeps a card open though `pull` merged, or "": the card was reopened after that pull request
    merged, by a person or a lead, so only a newer merged pull request or a Done Status closes it. A card whose
    reopens GitHub couldn't read, or whose pull request gives no merge time, is held while it was ever reopened."""
    from colony import cycle

    if reopens is None:
        return f"#{pull['number']} merged, but GitHub couldn't say whether the card was reopened since"
    at = reopens.get(number)
    if not at:
        return ""
    merged_at = str(pull.get("mergedAt") or "")
    if merged_at and cycle.moment(merged_at) >= cycle.moment(at):
        return ""
    return f"it was reopened at {at} after #{pull['number']} merged, and a reopen holds until a newer pull request " \
           "for it merges or its Status is Done"


def count_off(tally: Tally, lead: str, how: str) -> None:
    """Take one card off a lead's open count, as closed or moved."""
    tally.cards[lead] = tally.cards.get(lead, 1) - 1
    setattr(tally, how, getattr(tally, how) + 1)


def archive_steps(config: dict, found: dict, items: list[dict], now: datetime) -> list[Step]:
    """Archive each item Done, or closed, for over [limits] archive_days, the longest done first (budgeted)."""
    days, steps = limits(config)["archive_days"], []
    for item in items:
        if board.is_open_card(item):
            continue
        done_at = board.last_touched(item)
        if item.get("closedAt"):
            closed = datetime.fromisoformat(item["closedAt"].replace("Z", "+00:00"))
            done_at = max(done_at, closed) if done_at else closed
        if done_at is None or now - done_at < timedelta(days=days):
            continue
        name = f"#{item['number']}" if item.get("number") else item["id"]
        steps.append((done_at, Step(f"archive {name} from the board: done since {done_at:%Y-%m-%d}",
                                    lambda item=item: board.archive(config, found, item["id"]),
                                    lambda t: setattr(t, "archived", t.archived + 1), True)))
    return [step for _, step in sorted(steps, key=lambda pair: pair[0])]


def rotation_steps(config: dict, issues: list[dict], before: Tally) -> list[Step]:
    """Count the comments on the coordination issue and each Needs issue, and rotate each one at its limit."""
    repo, limit, steps = config["project"]["repo"], limits(config)["issue_comments"], []
    for issue in issues:
        title = issue.get("title", "")
        if not is_tracking(title) or (title == wait.COORDINATION and wait.hack(config)):
            continue
        label = f"#{issue['number']} {title}"
        try:
            info = issue_info(repo, issue["number"])
        except (cli.ColonyError, ValueError) as e:
            print(f"  {label}: its comment count was not read, so it is left as it is: {e}")
            continue
        before.comments[label] = int(info["comments"])
        if before.comments[label] >= limit:

            def turn(number=issue["number"], info=info):
                return f"now #{rotate(config, number, info)}"

            steps.append(Step(f"rotate {label}: {before.comments[label]} comments, at the limit of {limit}", turn,
                              lambda t, label=label: (t.comments.__setitem__(label, 0),
                                                      setattr(t, "rotated", t.rotated + 1))))
    return steps


def read_setting(config: dict, before: Tally) -> None:
    """Read the repo's delete_branch_on_merge for the report. Tidy never changes a repo setting: it deletes the
    branches whose work is on a target itself (branch_steps), so the setting stays the person's to choose."""
    try:
        info = json.loads(wait.gh("api", f"repos/{config['project']['repo']}") or "{}")
    except (cli.ColonyError, ValueError) as e:
        before.setting = f"not read: {e}"
        return
    if not isinstance(info, dict) or "delete_branch_on_merge" not in info:
        before.setting = "not read (the gh login may lack admin rights)"
        return
    before.setting = "on" if info["delete_branch_on_merge"] else "off, left as it is"


def pull_requests(repo: str, bodies: bool = False) -> list[dict]:
    """The repo's newest pull requests, open, closed and merged, from one `gh pr list`, each with its head branch and
    state, and with `bodies` its number, base branch and body too; [] when gh can't read them."""
    fields = "headRefName,state" + (",number,baseRefName,body,mergedAt" if bodies else "")
    try:
        listed = json.loads(wait.gh("pr", "list", "--repo", repo, "--state", "all", "--limit", "1000", "--json",
                                    fields) or "[]")
    except (cli.ColonyError, ValueError):
        return []
    return [pull for pull in listed if isinstance(pull, dict)] if isinstance(listed, list) else []


def states_of(pulls: list[dict]) -> dict[str, set[str]]:
    """Each branch's pull request states, OPEN, CLOSED or MERGED."""
    states: dict[str, set[str]] = {}
    for pull in pulls:
        if pull.get("headRefName"):
            states.setdefault(pull["headRefName"], set()).add(str(pull.get("state", "")).upper())
    return states


def pull_states(repo: str) -> dict[str, set[str]]:
    """Each branch's pull request states, OPEN, CLOSED or MERGED, from one `gh pr list`; {} when gh can't read them."""
    return states_of(pull_requests(repo))


def ended(states: set[str]) -> bool:
    """Whether a branch's pull requests are all merged or closed: it has one, and none is open."""
    return bool(states) and "OPEN" not in states


def merge_idle(config: dict) -> bool:
    """Whether no merge or release holds this computer's merge lock right now."""
    path = wait.state_path(config["project"]["name"], "merge").with_suffix(".lock")
    if not path.exists():
        return True
    with open(path, "a") as held, portable.lock(held, block=False) as got:
        return got


def merged_into_base(root: Path, path: str, base: str) -> bool:
    """Whether a worktree's HEAD is already in origin/<base>, so nothing in it is left to merge."""
    head = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True)
    return not head.returncode and not subprocess.run(
        ["git", "-C", str(root), "merge-base", "--is-ancestor", head.stdout.strip(), f"origin/{base}"],
        capture_output=True).returncode


def finished(config: dict, root: Path, tree: dict, open_numbers: set, closing: set,
             pulls: Callable[[], dict]) -> str | None:
    """Why a worktree's work is over, or None: a closed card, or one whose pull request merged; a batch, fix or retro
    branch whose pull requests all merged or closed, and that batch's walk; an idle merge worktree whose head is in
    the base; an image worktree left behind. A branch with no pull request yet is never finished."""
    tag, repo, name = config["project"]["name"], config["project"]["repo"], Path(tree["path"]).name
    branch, card = tree["branch"], CARD_BRANCH.fullmatch(tree["branch"])
    if card:
        number, states = int(card[1]), pulls().get(tree["branch"], set())
        if card_closed(repo, number, open_numbers, closing):
            return f"card #{number} is closed"
        return f"card #{number}'s pull request merged" if ended(states) and "MERGED" in states else None
    if re.fullmatch(rf"{re.escape(tag)}/(batch|fix|retro)-.+", branch):
        states = pulls().get(branch, set())
        return f"{branch}'s pull request {'merged' if 'MERGED' in states else 'closed'}" if ended(states) else None
    if branch:
        return None
    walk = re.fullmatch(rf"{re.escape(tag)}-batch-(.+)-walk", name)
    if walk:
        return f"batch {walk[1]} has ended" if ended(pulls().get(f"{tag}/batch-{walk[1]}", set())) else None
    if name == f"{tag}-merge":
        base = config["project"]["base"]
        return f"no merge is running, and its head is in origin/{base}" \
            if merge_idle(config) and merged_into_base(root, tree["path"], base) else None
    if re.fullmatch(rf"{re.escape(tag)}-image-\d+", name):
        return "`colony image` left it behind"
    return None


RETRO = "retro"  # a batch's state.json key: "ran" once `colony retro` has run on its reports, "none" when marked as needing none


def retro_owed(config: dict, tree: dict) -> str:
    """The batch whose reports this worktree holds and whose retro hasn't run, or "": its state.json says neither
    that the retro ran nor that the batch needs none. A repo with the retro off owes none, and a worktree with no
    reports folder holds nothing a retro could read. A state.json that can't be read still owes one, so tidy keeps
    what it can't judge."""
    found = re.fullmatch(rf"{re.escape(config['project']['name'])}/batch-(.+)", tree["branch"])
    if not found or not config.get("features", {}).get("retro", True):
        return ""
    reports = Path(tree["path"]) / cli.DIR / "reports" / found[1]
    if not reports.is_dir():
        return ""
    state = wait.read_json(reports / "state.json", {})
    return "" if isinstance(state, dict) and state.get(RETRO) in ("ran", "none") else found[1]


def mark_retro(reports: Path, how: str) -> bool:
    """Record in a batch's state.json that its retro ran ("ran") or that it needs none ("none"), so tidy may remove
    its reports. Returns False when the folder has no state.json, as a batch's committed reports in the main checkout."""
    path = reports / "state.json"
    state = wait.read_json(path, None)
    if not isinstance(state, dict):
        return False
    state[RETRO] = how
    path.write_text(json.dumps(state, indent=2), newline="\n")
    return True


def colony_owned(config: dict, tree: dict) -> bool:
    """Whether Colony made this worktree for a batch, fix, retro or walk, whose untracked round reports never keep it."""
    tag = re.escape(config["project"]["name"])
    return bool(re.fullmatch(rf"{tag}/(batch|fix|retro)-.+", tree["branch"]) or
                (not tree["branch"] and re.fullmatch(rf"{tag}-batch-.+-walk", Path(tree["path"]).name)))


def dirt_beyond_reports(path: str) -> str:
    """What keeps a Colony worktree: changes other than its untracked files under .colony/, or ""."""
    run = subprocess.run(["git", "-C", path, "status", "--porcelain"], capture_output=True, text=True)
    if run.returncode:
        return "git can't read it"
    rest = [line for line in run.stdout.splitlines() if line.strip() and
            not (line.startswith("?? ") and line[3:].strip('"').startswith(f"{cli.DIR}/"))]
    return "uncommitted or untracked changes" if rest else ""


def folder_size(path: str) -> int:
    """The bytes under a folder, never following a link or a junction."""
    total, stack = 0, [path]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False) and not getattr(entry, "is_junction", lambda: False)():
                    stack.append(entry.path)
                else:
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def sizes(paths: list[str]) -> dict[str, int]:
    """Each folder's size, measured side by side."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(paths, pool.map(folder_size, paths)))


def human(count: int) -> str:
    """A byte count as people read it, such as 1.2 GB."""
    if count < 1000:
        return f"{count} bytes"
    size = float(count)
    for unit in ("KB", "MB", "GB"):
        size /= 1000
        if size < 1000 or unit == "GB":
            return f"{size:.1f} {unit}"
    return f"{size:.1f} GB"


def last_commit(path: str) -> str:
    """The date of a worktree's last commit, or "no commit"."""
    run = subprocess.run(["git", "-C", path, "log", "-1", "--format=%cs"], capture_output=True, text=True)
    return run.stdout.strip() if not run.returncode and run.stdout.strip() else "no commit"


def worktree_steps(config: dict, root: Path, issues: list[dict], closing: set, before: Tally,
                   pull_list: Callable[[], list[dict]] | None = None) -> list[Step]:
    """Remove each finished worktree (finished) when it is clean, and keep and name a dirty or locked one; each step
    notes the space it frees. The worktrees it leaves go in before.others, for the dry run's list. The main checkout is
    never removed. `pull_list` reads the pull requests once for the whole tidy, as plan shares it."""
    repo, steps, cache, leaving = config["project"]["repo"], [], {}, []
    open_numbers = {issue["number"] for issue in issues}

    def pulls() -> dict:
        if "states" not in cache:
            cache["states"] = states_of(pull_list()) if pull_list else pull_states(repo)
        return cache["states"]

    for tree in worktrees(root):
        if tree["main"] or tree["bare"] or Path(tree["path"]).resolve() == root.resolve():
            continue
        why = finished(config, root, tree, open_numbers, closing, pulls)
        if why and (owed := retro_owed(config, tree)):
            before.retros.append(owed)
            before.others.append(tree["path"])
            continue
        own = colony_owned(config, tree)
        kept = ("locked" if tree["locked"] else dirt_beyond_reports(tree["path"]) if own else dirt(tree["path"])) \
            if why else ""
        if kept:
            before.kept.append(f"{tree['path']} ({kept})")
        if not why or kept:
            before.others.append(tree["path"])
            continue
        leaving.append((tree["path"], why, own))
    before.removing += [path for path, _, _ in leaving]
    measured = sizes([path for path, _, _ in leaving])
    for path, why, own in leaving:
        steps.append(Step(f"remove the worktree {path}: {why}, and the worktree is clean ({human(measured[path])})",
                          lambda path=path, own=own: git_remove(root, path, force=own),
                          lambda t, size=measured[path]: (setattr(t, "removed", t.removed + 1),
                                                          setattr(t, "freed", t.freed + size))))
    return steps


def common_dir(path: Path) -> Path | None:
    """The git folder a checkout or worktree shares with its clone, resolved, or None when git can't read it."""
    run = subprocess.run(["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True)
    return Path(run.stdout.strip()).resolve() if not run.returncode and run.stdout.strip() else None


def default_targets(clone: Path) -> list[str]:
    """Where another clone's work lands: its origin's default branch (origin/HEAD), else origin/main or origin/master,
    those it has."""
    run = subprocess.run(["git", "-C", str(clone), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                         capture_output=True, text=True)
    remote = refs(clone, "refs/remotes/origin/")
    named = [run.stdout.strip()] if not run.returncode and run.stdout.strip() else []
    return list(dict.fromkeys(t for t in [*named, "origin/main", "origin/master"] if t.removeprefix("origin/") in remote))


def upstream_gone(path: str, branch: str) -> bool:
    """Whether a worktree's branch tracked a branch on origin that is gone, as a merged pull request's is once
    GitHub deletes it and the clone fetches with --prune."""
    run = subprocess.run(["git", "-C", path, "for-each-ref", "--format=%(upstream:track)", f"refs/heads/{branch}"],
                         capture_output=True, text=True)
    return not run.returncode and run.stdout.strip() == "[gone]"


def moved(path: str, branch: str) -> bool:
    """Whether a worktree's branch, or its HEAD when detached, ever moved since it was made, by its reflog: a fresh
    worktree a builder has just made holds no work of its own, however far its base has moved on since."""
    run = subprocess.run(["git", "-C", path, "reflog", "show", "--format=%H", f"refs/heads/{branch}" if branch else
                          "HEAD", "--"], capture_output=True, text=True)
    return not run.returncode and len(run.stdout.split()) > 1


def foreign_finished(config: dict, clone: Path, tree: dict, open_numbers: set, closing: set) -> str:
    """Why another clone's worktree is done, or "": its branch's upstream is gone, or its head is in that clone's
    default branch (default_targets) by commit or by patch after it moved (moved), never a fresh worktree. A card
    branch, `<helper>/<n>`, names a card of this repo, as a Colony fix card's builder made it: while that card is open
    its worktree stays, whatever its branch says."""
    card = CARD_BRANCH.fullmatch(tree["branch"])
    if card and int(card[1]) in open_numbers and int(card[1]) not in closing:
        return ""
    if tree["branch"] and upstream_gone(tree["path"], tree["branch"]):
        return f"its branch {tree['branch']} is gone from origin"
    head = subprocess.run(["git", "-C", tree["path"], "rev-parse", "HEAD"], capture_output=True, text=True)
    targets = default_targets(clone)
    if head.returncode or not targets or not moved(tree["path"], tree["branch"]):
        return ""
    where = landed(clone, head.stdout.strip(), targets)
    return f"its work is {where} in {clone}" if where else ""


def foreign_worktree_steps(config: dict, root: Path, issues: list[dict], closing: set, before: Tally) -> list[Step]:
    """Remove each worktree of another clone that sits in this repo's worktrees folder, as a builder of a card whose
    work lives in another repo (a Colony fix's `Repo:` line) makes it from `colony take`'s command, when it is clean,
    unlocked and done (foreign_finished); keep and name one with uncommitted work, and list one whose branch is not
    merged with the worktrees tidy leaves. Each is removed by its own clone, since this clone's git never lists it."""
    from colony import folders

    folder = folders.worktrees_folder(config)
    folder = folder if folder.is_absolute() else root / folder
    own, steps, open_numbers = common_dir(root), [], {issue["number"] for issue in issues}
    clones: dict[Path, set[str]] = {}
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if (path / ".git").is_file() and (common := common_dir(path)) and common != own:
            clones.setdefault(common.parent if common.name == ".git" else common, set()).add(str(path.resolve()))
    for clone, paths in clones.items():
        try:
            trees = [tree for tree in worktrees(clone) if str(Path(tree["path"]).resolve()) in paths]
        except cli.ColonyError:
            continue
        for tree in trees:
            path = tree["path"]
            kept = "locked" if tree["locked"] else dirt(path)
            if kept:
                before.kept.append(f"{path} ({kept}, a worktree of {clone})")
                before.others.append(path)
                continue
            why = foreign_finished(config, clone, tree, open_numbers, closing)
            if not why:
                before.others.append(path)
                continue
            before.removing.append(path)
            size = folder_size(path)
            steps.append(Step(f"remove the worktree {path} of {clone}: {why}, and the worktree is clean ({human(size)})",
                              lambda clone=clone, path=path: git_remove(clone, path),
                              lambda t, size=size: (setattr(t, "removed", t.removed + 1),
                                                    setattr(t, "freed", t.freed + size))))
    return steps


def git_remove(root: Path, path: str, force: bool = False) -> None:
    """Remove one clean worktree; git itself refuses a dirty one. `force` is only for a Colony worktree whose sole
    untracked files are its own, which dirt_beyond_reports has checked."""
    run = subprocess.run(["git", "-C", str(root), "worktree", "remove", *(["--force"] if force else []), path],
                         capture_output=True, text=True)
    if run.returncode:
        raise cli.ColonyError(f"git worktree remove {path}: {run.stderr.strip()[:200]}")


def other_worktrees(paths: list[str]) -> list[str]:
    """The dry run's list of the worktrees tidy leaves: each one's path, size and last commit date, largest first."""
    measured = sizes(paths)
    return [f"  - {path}: {human(measured[path])}, last commit {last_commit(path)}"
            for path in sorted(paths, key=lambda p: -measured[p])]


def deletes_branches(config: dict) -> bool:
    """`[tidy] delete_branches`, on unless the config turns it off."""
    value = (config.get("tidy") or {}).get("delete_branches", True)
    if not isinstance(value, bool):
        raise cli.ColonyError(f"[tidy] delete_branches must be true or false, not {value!r}")
    return value


def refs(root: Path, prefix: str) -> dict[str, str]:
    """Each branch under a ref prefix, such as refs/heads/, with the commit it points at."""
    run = subprocess.run(["git", "-C", str(root), "for-each-ref", "--format=%(objectname) %(refname)", prefix],
                         capture_output=True, text=True)
    if run.returncode:
        raise cli.ColonyError(f"git for-each-ref {prefix} failed: {run.stderr.strip()[:200]}")
    found = {}
    for line in run.stdout.splitlines():
        sha, _, ref = line.partition(" ")
        if ref.startswith(prefix) and ref != f"{prefix}HEAD":
            found[ref.removeprefix(prefix)] = sha
    return found


def landed(root: Path, ref: str, targets: list[str]) -> str:
    """Where a branch's work is: "merged into origin/dev" when its head is in a target, "landed on origin/dev by
    patch" when each of its commits has a copy there, as a squash or rebase merge leaves, else ""."""
    for target in targets:
        if not subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", ref, target],
                              capture_output=True).returncode:
            return f"merged into {target}"
    for target in targets:
        run = subprocess.run(["git", "-C", str(root), "cherry", target, ref], capture_output=True, text=True)
        if not run.returncode and not any(line.startswith("+") for line in run.stdout.splitlines()):
            return f"landed on {target} by patch"
    return ""


def delete_branch(root: Path, repo: str, name: str, on_origin: bool, here: bool) -> None:
    """Delete a branch on origin, through the GitHub API, and in this clone. A branch origin already lost counts as
    deleted there."""
    if on_origin:
        try:
            wait.gh("api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{name}")
        except cli.ColonyError as e:
            if "Reference does not exist" not in str(e):
                raise
        subprocess.run(["git", "-C", str(root), "update-ref", "-d", f"refs/remotes/origin/{name}"], capture_output=True)
    if here:
        run = subprocess.run(["git", "-C", str(root), "branch", "-D", name], capture_output=True, text=True)
        if run.returncode:
            raise cli.ColonyError(f"git branch -D {name}: {run.stderr.strip()[:200]}")


def branch_steps(config: dict, root: Path, issues: list[dict], closing: set, before: Tally,
                 pull_list: Callable[[], list[dict]] | None = None) -> list[Step]:
    """Delete each branch whose work is on origin's integration branch or base, on origin and in this clone, so
    branches a batch merged locally, which GitHub's delete_branch_on_merge never sees, go too. It keeps the protected
    branches and colony-shared, a branch with an open pull request, one a worktree tidy leaves has checked out, a
    card's branch while its card is open and its pull request not merged, and a branch still at a target's head,
    which has no work of its own yet. A branch with work on no target stays, and is counted."""
    if not deletes_branches(config):
        before.branches = "off ([tidy] delete_branches)"
        return []
    from colony import branches, share

    repo, found = config["project"]["repo"], branches.names(config)
    remote, local = refs(root, "refs/remotes/origin/"), refs(root, "refs/heads/")
    targets = [f"origin/{b}" for b in dict.fromkeys((found.integration, found.base)) if b in remote]
    if not targets:
        before.branches = f"not read: this clone has no origin/{found.integration} or origin/{found.base}"
        return []
    keep = [*branches.protected(config, root), share.BRANCH]
    heads = {remote[target.removeprefix("origin/")] for target in targets}
    states = states_of(pull_list()) if pull_list else pull_states(repo)
    leaving = set(before.removing)
    checked_out = {tree["branch"] for tree in worktrees(root)
                   if tree["branch"] and (tree["main"] or tree["path"] not in leaving)}
    open_numbers = {issue["number"] for issue in issues}
    steps = []
    for name in sorted(set(remote) | set(local)):
        if any(fnmatch(name, pattern) for pattern in keep) or "OPEN" in states.get(name, set()):
            continue
        if name in before.dropping:  # fix_steps deletes it
            continue
        if name in checked_out:
            continue
        copies = {sha: ref for sha, ref in ((local.get(name), f"refs/heads/{name}"),
                                             (remote.get(name), f"refs/remotes/origin/{name}")) if sha}
        if set(copies) & heads:
            continue
        whys = [landed(root, ref, targets) for ref in copies.values()]  # each copy's work, when the two differ
        why = whys[-1] if all(whys) else ""
        if not why:
            before.unmerged += 1
            continue
        card = CARD_BRANCH.fullmatch(name)
        if card and int(card[1]) in open_numbers and int(card[1]) not in closing \
                and "MERGED" not in states.get(name, set()):
            continue
        where = " and ".join(w for w, there in (("origin", name in remote), ("here", name in local)) if there)
        steps.append(Step(f"delete the branch {name} ({where}): {why}",
                          lambda name=name, o=name in remote, h=name in local: delete_branch(root, repo, name, o, h),
                          lambda t: setattr(t, "deleted", t.deleted + 1), name in remote))
    return steps


def fix_branches(root: Path, tag: str, batch: str | None = None) -> dict[str, str]:
    """Each local fix branch, `<tag>/fix-<batch>-<card>-r<round>`, with the name of the batch it belongs to: those of
    `batch`, or of every batch."""
    name = re.escape(batch) if batch else ".+"
    pattern = re.compile(rf"{re.escape(tag)}/fix-({name})-\d+-r\d+")
    return {branch: m[1] for branch in refs(root, "refs/heads/") if (m := pattern.fullmatch(branch))}


def drop_fix_branch(root: Path, branch: str, path: str | None) -> None:
    """Remove a fix branch's worktree, when one has it checked out, and delete the branch in this clone: a fixer's
    branch only ever merges locally into its batch, so origin never has it. A worktree whose folder is already gone is
    pruned."""
    if path and Path(path).exists():
        git_remove(root, path, force=True)
    elif path:
        subprocess.run(["git", "-C", str(root), "worktree", "prune"], capture_output=True)
    delete_branch(root, "", branch, on_origin=False, here=True)


def fix_steps(config: dict, root: Path, before: Tally) -> list[Step]:
    """Delete each local fix branch of a removed batch, one whose worktree is gone or goes in this tidy, with the fix
    worktree that has it checked out, so a rerun of that batch can cut its fix branches again. A running batch has
    its worktree, so its fix branches stay; so does a fix worktree with edits of its own, named, with its branch."""
    if not deletes_branches(config):
        return []
    tag, trees, leaving = config["project"]["name"], worktrees(root), set(before.removing)
    batches = {Path(tree["path"]).name for tree in trees if tree["path"] not in leaving}
    checked_out = {tree["branch"]: tree["path"] for tree in trees if tree["branch"]}
    steps = []
    for branch, name in sorted(fix_branches(root, tag).items()):
        if f"{tag}-batch-{name}" in batches:
            continue
        path = checked_out.get(branch)
        if path and Path(path).exists() and (kept := dirt_beyond_reports(path)):
            before.kept.append(f"{path} ({kept})")
            continue
        before.dropping.append(branch)
        steps.append(Step(f"delete the fix branch {branch} (here){' and its worktree' if path else ''}: batch {name} "
                          "has been removed",
                          lambda branch=branch, path=path: drop_fix_branch(root, branch, path),
                          lambda t: setattr(t, "deleted", t.deleted + 1)))
    return steps


# The files only a session writes, named <session><suffix>: a name found here is a session's, never a project-wide file's
SESSION_MARKS = (".heartbeat", "-status.json", "-handover.json", "-listener.json", "-pulse.json", "-intent.json")


def lock_of(name: str, path: Path) -> bool:
    """Whether a lock file is a session's own, `<name>.lock` or `<name>-<part>.lock`, by the rule cli.own_files reads
    for its other files: never another session's, such as `<name>-web-lead.lock`."""
    if not path.name.startswith((f"{name}.", f"{name}-")):
        return False
    part = path.name[len(name) + 1:].split(".")[0]
    return path.name[len(name)] == "." or not re.search(rf"(^|-)({cli.LEAD}|{cli.ORCHESTRATOR})(-|$)", part)


def remove_paths(paths: list[Path]) -> None:
    """Delete files and folders, each one gone already counting as removed."""
    for path in paths:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def gone_sessions(folder: Path, cutoff: float) -> dict[str, list[Path]]:
    """Each helper whose state files are all older than `cutoff`, with those files, locks among them: its own file,
    heartbeat and every `<name>-<part>` file (cli.own_files), each file going to the longest name it starts with, so
    builder-2's never take builder-2-web-lead's. A lead keeps its files, so a lead resumed after a long break finds its
    handover, and `colony orchestrator --retire` deletes them; so does a helper with a newer file, as a live session's
    status or heartbeat is."""
    files = sorted(folder.iterdir()) if folder.is_dir() else []
    names = {path.name[:-len(mark)] for path in files for mark in SESSION_MARKS if path.name.endswith(mark)}
    names = sorted((name for name in names if cli.SESSION_NAME.fullmatch(name)), key=len, reverse=True)
    owned: dict[str, list[Path]] = {}
    taken: set[Path] = set()
    for name in names:
        own = [path for path in cli.own_files(folder, name) if path not in taken]
        own += [path for path in files if path.suffix == ".lock" and path not in taken and lock_of(name, path)]
        taken.update(own)
        owned[name] = own
    return {name: own for name, own in owned.items() if own and not cli.lead_named(name)
            and all(path.stat().st_mtime < cutoff for path in own)}


def state_steps(config: dict, now: datetime) -> list[Step]:
    """Remove the state files of helpers long gone from ~/.colony/<project> (gone_sessions), and preview reports and
    launch files older than `[limits] stale_days`."""
    folder = wait.state_folder(config["project"]["name"])
    days = limits(config)["stale_days"]
    cutoff = (now - timedelta(days=days)).timestamp()
    steps = []
    for name, own in sorted(gone_sessions(folder, cutoff).items()):
        steps.append(Step(f"remove {len(own)} state files of {name}: none changed in {days} days",
                          lambda own=own: remove_paths(own),
                          lambda t, n=len(own): setattr(t, "cleared", t.cleared + n)))
    old = [path for kind in ("preview-reports", "launch") for path in sorted((folder / kind).glob("*"))
           if path.stat().st_mtime < cutoff]
    if old:
        steps.append(Step(f"remove {len(old)} preview reports and launch files older than {days} days",
                          lambda: remove_paths(old),
                          lambda t, n=len(old): setattr(t, "cleared", t.cleared + n)))
    return steps


def plan(config: dict, root: Path, now: datetime) -> tuple[Tally, list[Step]]:
    """Read everything tidy needs, changing nothing, and return the counts before and the steps."""
    before, steps, closing = Tally(), [], set()
    read_setting(config, before)
    repo = config["project"]["repo"]
    issues = open_issues(repo)
    found = board.find_board(config) if config.get("features", {}).get("board", True) else None
    items = board.items(found) if found else []
    for item in items:
        if board.is_open_card(item):
            lead = board.field_value(item, "Lead") or "(no lead)"
            before.cards[lead] = before.cards.get(lead, 0) + 1
    cache: dict[str, list[dict]] = {}
    candidates = list(items)
    if not wait.hack(config):  # an open issue titled `<helper>: <what>` is a card, on the board or not
        from colony import cards

        # With no board these are the only cards. With one, a card the board's read lacks, as one on 2026-12-02
        # lacked an open card, still closes when a merged pull request finishes it.
        listed = {item.get("number") for item in items}
        candidates += [{"number": issue["number"], "title": issue.get("title", ""), "state": "OPEN", "fields": {},
                        "on_board": False} for issue in issues
                       if issue["number"] not in listed and cards.title_helper(issue.get("title", ""))
                       and not is_tracking(issue.get("title", ""))]
    from colony import improve

    reverts = not wait.hack(config) and improve.enabled(config)  # a revert is read from the merged pull requests
    with_bodies = reverts or any(item.get("state") in ("", "OPEN") for item in candidates)

    def pulls() -> list[dict]:  # one `gh pr list` for the whole tidy, with bodies when a card is open
        if "pulls" not in cache:
            cache["pulls"] = pull_requests(repo, bodies=with_bodies)
        return cache["pulls"]

    # The GitHub writes a backlog can hold, finished cards first, share one run's [limits] tidy_writes (budgeted). A
    # card whose close waits stays open for the worktree and branch steps. A rotation is a few issues at most.
    room = [limits(config)["tidy_writes"]]
    done, closing = finished_steps(config, candidates, pulls) if not wait.hack(config) else ([], set())
    done = budgeted(done, "finished cards to close", before, room)
    steps += done + (revert_steps(config, pulls()) if reverts else [])
    if found:
        stale, closed = card_steps(config, root, items, now, before, skip=closing)
        stale = budgeted(stale, "stale cards to close", before, room)
        closing |= closed
        steps += stale + budgeted(archive_steps(config, found, items, now), "board items to archive", before, room)
    closing &= {step.card for step in steps}
    rotations = rotation_steps(config, issues, before)
    if rotations and not limits(config)["tidy_writes"]:  # 0 means no GitHub write, a rotation's too
        before.later["issues to rotate"] = len(rotations)
        rotations = []
    steps += rotations
    steps += worktree_steps(config, root, issues, closing, before, pulls)
    steps += foreign_worktree_steps(config, root, issues, closing, before)
    steps += fix_steps(config, root, before)
    steps += budgeted(branch_steps(config, root, issues, closing, before, pulls), "merged branches to delete on origin",
                      before, room)
    steps += state_steps(config, now)
    return before, steps


def report(before: Tally, after: Tally, dry: bool) -> list[str]:
    """The counts before and after, one line each."""
    leads = sorted(set(before.cards) | set(after.cards))
    lines = ["open cards per lead: " + (", ".join(f"{lead} {before.cards.get(lead, 0)} → {after.cards.get(lead, 0)}"
                                                  for lead in leads) or "none"),
             f"finished cards closed: {after.finished}",
             f"stale cards: {after.closed} closed, {after.moved} moved to future-work",
             "comments: " + (", ".join(f"{label} {count} → {after.comments.get(label, count)}"
                                       for label, count in before.comments.items()) or "no coordination or Needs issue"),
             f"rotations: {after.rotated}", f"board items archived: {after.archived}",
             f"worktrees: {after.removed} removed, {human(after.freed)} freed, {len(after.kept)} kept" +
             (f": {'; '.join(after.kept)}" if after.kept else ""),
             *(f"batch {name}: its reports stay until its retro runs, `{cli.NAME} retro --name {name}`, or "
               f"`{cli.NAME} retro --name {name} --skip` marks it as needing none" for name in before.retros),
             f"branches: {before.branches}" if before.branches else
             f"branches: {after.deleted} deleted, {before.unmerged} kept with work on no target",
             f"delete_branch_on_merge: {before.setting}", f"old state files removed: {after.cleared}",
             *(["left for later runs, past this run's [limits] tidy_writes: " +
                ", ".join(f"{count} {kind}" for kind, count in before.later.items())] if before.later else [])]
    return [f"  {line}" for line in lines] if not dry else [f"  {line} (planned)" for line in lines]


def run_tidy(config: dict, root: Path | None = None, dry: bool = False, now: datetime | None = None) -> int:
    """Plan tidy, then make each step, or with `dry` print the plan alone; print the counts before and after. A step
    that fails says so and the others go on; the result is 1 when one failed."""
    root, now = Path(root or cli.repo_root()), now or board.utcnow()
    before, steps = plan(config, root, now)
    after = Tally(dict(before.cards), dict(before.comments), kept=list(before.kept),
                  unmerged=before.unmerged, branches=before.branches)
    print(f"{cli.NAME} tidy: " + ("dry run, nothing changes. The plan:" if dry else
                                  f"{len(steps)} {'change' if len(steps) == 1 else 'changes'}"))
    failed = 0
    for step in steps:
        if dry:
            print(f"  - {step.says}")
            step.effect(after)
            continue
        try:
            note = step.do()
        except (cli.ColonyError, OSError, ValueError, KeyError) as e:
            failed += 1
            print(f"  - failed: {step.says}: {e}")
            continue
        step.effect(after)
        print(f"  - {step.says}" + (f", {note}" if note else ""))
    if dry and not steps:
        print("  - nothing to change")
    if dry and before.others:
        print("The other worktrees, which tidy leaves:")
        print("\n".join(other_worktrees(before.others)))
    print("Before → after:")
    print("\n".join(report(before, after, dry)))
    return 1 if failed else 0


def tidy(config: dict, args) -> int:
    """`colony tidy [--dry-run]`: tidy the cards, the long issues, the board and the worktrees."""
    return run_tidy(config, dry=args.dry_run)


def relax_batch(sub) -> None:
    """Let `colony batch` run without --card, for hack mode's `colony batch --review --name <n>`, which reviews the
    demo build; batch.Batch.from_args still asks for a card in every other case."""
    parser = sub.choices.get("batch")
    for action in parser._actions if parser else []:
        if action.dest == "card":
            action.required = False


def add_commands(sub) -> None:
    """cli.py's route to this module: `colony tidy`, `colony idea` and `colony card new`."""
    from colony import build

    p = sub.add_parser("tidy", help="close stale cards, rotate long issues, archive done items, remove finished "
                                    "clean worktrees and delete merged branches; prints the counts before and after")
    p.add_argument("--dry-run", action="store_true", help="print the plan and the other worktrees' sizes and "
                                                          "dates, and change nothing")
    p.set_defaults(run=tidy)

    p = sub.add_parser("idea", help="write one idea to the future-work register, never as an issue")
    p.add_argument("text", help="the idea, one line")
    p.set_defaults(run=idea)

    p = sub.add_parser("card", help="make a card: an issue on the board, only for work that starts this week")
    card_sub = p.add_subparsers(dest="card_command", metavar="card-command", required=True)
    q = card_sub.add_parser("new", help="make a card, refusing a body with no Folders: line, at the "
                                                    "lead's open-card limit and on a duplicate")
    q.add_argument("title", help="the card's title, such as \"builder-2: the login form\"")
    q.add_argument("--body", required=True, help="the task, up to 3 done-when results, a `Folders:` line "
                                                 "such as `Folders: apps/web/, tests/` (required: `colony take` "
                                                 "refuses a card without one), and the prediction line, such as "
                                                 "predicted: S, 20 min")
    q.add_argument("--size", required=True, choices=board.SIZES, help="the card's size")
    q.add_argument("--summary", metavar="WORDS", help="what the card does, in one plain line for the person, such as "
                                                      "\"the login form fits a phone\": the dashboard shows it")
    q.add_argument("--lead", help="the lead whose card it is, by its claimed name such as ana-main-lead, "
                                   "you by default")
    q.add_argument("--person", help="whose lead you are, when colony.toml names several people")
    q.add_argument("--waits-for", type=wait.card_numbers, metavar="N,N",
                   help="the cards this one waits for, such as 12,13: it starts once they land")
    q.add_argument("--asked", metavar="WORDS", help="the person's own words for this work, quoted as they typed "
                                                    "them: the card's first line, `Asked:`, which the reviewer reads "
                                                    "first")
    q.add_argument("--fallback", action="store_true", help="where this repo builds with `colony build`, take the old route anyway, for work that must run on another computer; each use is recorded")
    q.set_defaults(run=build.gated(card_new, f"`{cli.NAME} card new`"))
    from colony import cards

    cards.add_card_commands(card_sub)
    relax_batch(sub)
