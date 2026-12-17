"""`colony measure`: how long each thing took, what it cost, and whether Colony is making the team better, from the
records Colony already keeps. It makes no model call and no network call, and it writes nothing.

It reads each batch folder under `.colony/reports` (minutes.md, result.md, checks-N.md, review-N.md, walk-N.md and
pr.md) and two git logs of this checkout: when each folder was first committed, which dates the batch, and the
merges of `<tag>/batch-<name>` branches into the history, which give the first commit to merged and the last batch
commit to merged. It rolls them up per card, batch, day, week or range, beside the period before of the same length.

The parsers are ported from the step tracer the Puffin team wrote for its bench (`tools/bench/tracer/reports.py`),
which kept them free of the product's paths so they could move here, with the faults measured in 2026-12 fixed: the
minutes line takes `-back`, `-retry` and an argument after the step, `fix-check` and `guide` count as steps, an unknown
step is reported instead of dropped, the dollars on each line are kept per role, and the card stats read durations
written as text (`25.7 min`, `39 s`). The tracer's step names stay, and so does its rule that the person's wait sits
beside the total and never in it.

A card's rework counts the same whoever does it: a fixer's `fix-r<round>-<card>` line and its own builder's
`owner-r<round>-<card>` line (batch.owner_fix) are both rework, each request once per round and card, so changing who
fixes a card never changes right first time or the gate's minutes. The owner path's wait, work, retries and hand-over
to a fixer are read apart, inside that rework and never added to it. Summed step minutes and the elapsed minutes on
the clock, where steps that ran side by side count once, are both shown under their own names.

Every number says where it came from, and a number the records cannot give is unknown, never zero: the lead's and
the builders' use is in no report, and a model step with no price is listed as unpriced. A number whose inputs could
not all be read says which, and is never set beside the period before or ranked (gaps, not_compared).
"""
from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from colony import cli

# `17:52 review-r1 2.3 $2.01`, `18:02 fix-r1-2434 1.5 $3.84`, `17:52 saved checks-r1 1.3`, `22:24 fix-r1-2465-retry
# 1.6`, `09:10 fix-r2-2465-back 4.0`, `08:01 install web 0.4`, `09:00 guide-r1-retry 3.1 $0.40`
MINUTES_LINE = re.compile(
    r"^(?P<clock>\d\d:\d\d) (?P<saved>saved )?(?P<step>[a-z]+(?:-[a-z]+)*?)(?:-r(?P<round>\d+))?(?:-(?P<card>\d+))?"
    r"(?:-retry|-back|-restart)?(?: [\w./-]+)? (?P<minutes>\d+(?:\.\d+)?)(?: \$(?P<cost>\d+(?:\.\d+)?))?\s*$")
STAMP = re.compile(r"^colony: (?P<version>\S+) gate (?P<gate>[0-9a-f]+)\s*$", re.M)  # batch.stamp's line
# A report's step name, to the tracer's step it counts in (results.STEPS), and the steps the tracer left out. A card's
# rework is the same step whoever does it: a fixer's `fix-r1-12` or its own builder's `owner-r1-12` (batch.owner_fix).
STEPS = {"checks-queue": "checks_queue", "checks": "checks", "review": "review", "walk": "walk", "guide": "guide",
         "fix": "rework", "owner": "rework", "fix-check": "rework_checks", "install": "upkeep", "assemble": "upkeep",
         "resume": "upkeep", "start-checks": "upkeep", "regen": "upkeep"}
# The owner path's lines inside its `owner-r<round>-<card>` interval (batch.OWNER_DETAIL), read apart and never added
# to the steps: the builder's wait before its first new commit, its work from that commit, a done line that came with
# no new commit, and the hand-over to a fixer.
OWNER_DETAIL = {"owner-wait": "wait", "owner-work": "work", "owner-retry": "retries", "owner-fallback": "fallbacks"}
ORDER = ("checks_queue", "checks", "review", "walk", "guide", "rework", "rework_checks", "upkeep")
STEP_LABELS = {"checks_queue": "checks queue", "rework": "rework: fixer or owner", "rework_checks": "rework: fix-check"}
GATE = ORDER[:-1]  # the gate's own minutes: every step but upkeep
# The steps a model session runs, whose minutes.md line carries its priced use; such a line with no $ is unpriced.
MODEL_STEPS = ("review", "walk", "guide", "rework")
DAY = 24 * 60
KINDS = ("bugs", "security and privacy", "tests", "performance", "accessibility", "docs")  # review-N.md's categories
STOP_KINDS = (("merge conflict", "conflicts outside"), ("fixer committed nothing", "committed nothing"),
              ("findings left", "still has"), ("checks still fail", "fails its checks"),
              ("checks still fail", "checks failed"), ("fixer stalled", "failed twice"),
              ("base already fails", "also fails on"), ("no check slot", "no free slot"), ("push failed", "push"),
              ("a command failed", "exited"), ("already ended", "already ended"))
MERGE = re.compile(r"^Merge (?:pull request #\d+ from |branch ')\S*?/batch-([\w.-]+?)'?(?: into \S+)?$")
REVERT = re.compile(r'^Revert "Merge (?:pull request #\d+ from |branch \')\S*?/batch-([\w.-]+?)\'?(?: into \S+)?"')
UNKNOWN = "unknown"


def parse_minutes(text: str) -> dict:
    """One minutes.md: minutes and dollars per step (STEPS, an unknown step as `other:<name>`), the cards whose rework
    was asked for, by a fixer or by their own builder, each card's own rework minutes, each request for rework once as
    (round, card), the owner path's detail apart (OWNER_DETAIL), the steps a model ran with no price, the elapsed
    minutes from the clocks (elapsed), the lines it could not read, and the Colony stamp. A saved run took no time."""
    found = {"minutes": {}, "dollars": {}, "fixed": set(), "card_minutes": {}, "requests": set(), "owner": {},
             "unpriced": {}, "spans": [], "lines": 0, "unparsed": []}
    for line in (x.strip() for x in text.splitlines()):
        if not line or STAMP.match(line):
            continue
        m = MINUTES_LINE.match(line)
        if not m:
            found["unparsed"].append(line)
            continue
        found["lines"] += 1
        minutes = 0.0 if m["saved"] else float(m["minutes"])
        if m["step"] in OWNER_DETAIL:
            part = OWNER_DETAIL[m["step"]]
            found["owner"][part] = found["owner"].get(part, 0.0) + (1 if part in ("retries", "fallbacks") else minutes)
            continue
        step = STEPS.get(m["step"], f"other:{m['step']}")
        found["minutes"][step] = found["minutes"].get(step, 0.0) + minutes
        if not m["saved"]:
            found["spans"].append((int(m["clock"][:2]) * 60 + int(m["clock"][3:]), minutes))
        if m["cost"] and not m["saved"]:
            found["dollars"][step] = found["dollars"].get(step, 0.0) + float(m["cost"])
        elif not m["saved"] and minutes and step in MODEL_STEPS:
            role = "owner follow-up" if m["step"] == "owner" else step
            found["unpriced"][role] = found["unpriced"].get(role, 0) + 1
        if m["card"] and step in ("rework", "rework_checks"):
            card = int(m["card"])
            found["card_minutes"][card] = found["card_minutes"].get(card, 0.0) + minutes
            if step == "rework":
                found["fixed"].add(card)
                found["requests"].add((int(m["round"] or 0), card))
    found["elapsed"] = elapsed(found.pop("spans"))
    return found


def elapsed(spans: list[tuple[int, float]]) -> float | None:
    """The minutes a batch's steps took on the clock, each step's span counted once however many ran beside it: the
    union of the spans `HH:MM` plus its minutes. Each clock is read within 12 hours of the first line's, so a batch
    that runs past midnight still adds up; a resumed batch's idle time between runs is in no span. None with no
    line. The clocks are to the minute, so it is within about a minute of the truth per step."""
    if not spans:
        return None
    first = spans[0][0]
    marks = sorted((start, start + minutes) for start, minutes in
                   (((clock - first) % DAY - (DAY if (clock - first) % DAY > DAY / 2 else 0), m) for clock, m in spans))
    total, end = 0.0, None
    for start, stop in marks:
        if end is None or start > end:
            total, end = total + stop - start, stop
        elif stop > end:
            total, end = total + stop - end, stop
    return round(total, 1)


def stop_kind(reason: str) -> str:
    """The short kind of a stopped batch's reason (STOP_KINDS), or `other`."""
    return next((kind for kind, words in STOP_KINDS if words in reason), "other")


def parse_result(text: str) -> dict:
    """One result.md: its first word, how it ended and its walks by skip rule (cycle.batch_facts, which reads the
    0.20 fact block and the older files alike), the kind of stop, each round, and the Colony stamp."""
    from colony import cycle

    first = re.search(r"^result:\s*(.*)$", text, re.M)
    line = first[1].strip() if first else ""
    rounds = [{"round": int(n), "open": int(o) if o.isdigit() else None, "walk": w, "checks": c}
              for n, o, w, c, _ in cycle.ROUND_LINE.findall(text)]
    facts = cycle.batch_facts(text)
    return {"result": (re.match(r"[a-z]+", line) or [None])[0], "ended": facts["ended"], "rounds": rounds,
            "stop": stop_kind(line) if line.startswith("stopped") else None,
            "skipped": [rule for walk, rule, _ in facts["walks"] if walk == "skipped"]}


def parse_review(text: str) -> dict:
    """One review-N.md: its open count and its findings per kind, in any of the three ways the reviewer wrote them
    (`bugs: 2`, `- bugs: 2`, `1. bugs: 2`)."""
    kinds = {}
    for kind in KINDS:
        m = re.search(r"^(?:-|\d+\.?)?\s*" + re.escape(kind) + r":\s*(\d+)", text, re.M)
        if m:
            kinds[kind] = int(m[1])
    opened = re.search(r"^open:\s*(\d+)", text, re.M)
    return {"open": int(opened[1]) if opened else None, "kinds": kinds}


def status(text: str, word: str) -> str | None:
    """The `<word>: <status>` line of a checks-N.md or walk-N.md, such as pass or fail."""
    m = re.search(rf"^{word}:\s*(\w+)", text, re.M)
    return m[1] if m else None


def duration(cell: str) -> float | None:
    """A card stats time in minutes, from a number (Colony up to 0.10) or its text (`25.7 min`, `39 s`, `2 h`)."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(s|min|h)?", cell.strip())
    if not m:
        return None
    return float(m[1]) * {"s": 1 / 60, "h": 60}.get(m[2] or "min", 1)


def tokens(cell: str) -> float | None:
    """A card stats token count (`12.8M`, `52K`, `900`), or None for `-` and for 0, which means no transcript."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([KM]?)", cell.strip().replace(",", ""))
    count = float(m[1]) * {"K": 1e3, "M": 1e6}.get(m[2], 1) if m else 0
    return count or None


def parse_pr(text: str) -> dict:
    """One pr.md: the cards it closed, and its card stats rows (builder minutes, tokens and lines), ported from the
    tracer's parse_pr with text durations read."""
    stats = []
    for n, rest in re.findall(r"^\| #(\d+) \|(.*)\|\s*$", text, re.M):
        cells = [c.strip() for c in rest.split("|")]
        if len(cells) < 9:
            continue
        lines = re.search(r"\+(\d+) -(\d+)", cells[-1])
        stats.append({"card": int(n), "size": cells[1], "predicted": duration(cells[3]), "wall": duration(cells[4]),
                      "active": duration(cells[5]), "tokens": tokens(cells[7]),
                      "lines": int(lines[1]) + int(lines[2]) if lines else None})
    return {"cards": [int(n) for n in re.findall(r"^- Closes #(\d+)", text, re.M)], "stats": stats}


def read_folder(folder: Path) -> dict:
    """Everything one batch folder holds that the measure reads, as plain data."""

    def text(name: str) -> str | None:
        path = folder / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None

    minutes, result, pr = text("minutes.md"), text("result.md"), text("pr.md")
    review = text("review-1.md")
    stamp = STAMP.search((result or "") + "\n" + (minutes or ""))
    return {"name": folder.name, "has_minutes": minutes is not None, **parse_minutes(minutes or ""),
            **(parse_result(result) if result is not None else {"result": None, "ended": None, "rounds": [],
                                                                  "stop": None, "skipped": []}),
            "review": parse_review(review) if review is not None else None,
            "walks": [status(p.read_text(errors="replace"), "walk") for p in sorted(folder.glob("walk-*.md"))],
            "checks": [status(p.read_text(errors="replace"), "checks") for p in sorted(folder.glob("checks-*.md"))],
            "has_pr": pr is not None, **parse_pr(pr or ""),
            "stamp": f"{stamp['version']} gate {stamp['gate']}" if stamp else None}


def git_lines(root: Path, *args: str) -> list[str] | None:
    """A read-only git command's output lines in `root`, or None when git could not run it."""
    out, why = cli.git_said(["git", "-C", str(root), *args])
    return None if why else out.splitlines()


def git_facts(root: Path, reports: str) -> dict:
    """From two git logs of this checkout: each folder's first commit (the batch's date), and for each batch branch
    merged into the first-parent history, its first and last commit and its merge, and whether a later commit reverted
    that merge. One walk of the history, oldest first, marks each commit as it is reached, so the commits a merge
    brings are exactly those of `merge^1..merge^2`."""
    facts: dict = {}
    added = git_lines(root, "log", "--diff-filter=A", "--format=@%aI", "--name-only", "--", reports)
    if added is None:
        return facts
    when = None
    for line in added:
        if line.startswith("@"):
            when = datetime.fromisoformat(line[1:])
        elif line.startswith(reports + "/") and line.count("/") > reports.count("/") + 1:
            facts.setdefault(line[len(reports) + 1:].split("/")[0], {})["added"] = when  # newest first: keeps oldest
    log = git_lines(root, "log", "--format=%H%x1f%P%x1f%aI%x1f%s", "HEAD") or []
    commits = {}
    for line in log:
        sha, parents, at, subject = line.split("\x1f", 3)
        commits[sha] = (parents.split(), datetime.fromisoformat(at), subject)
    chain, sha = [], log[0].split("\x1f", 1)[0] if log else None
    while sha in commits:
        chain.append(sha)
        sha = (commits[sha][0] or [None])[0]
    seen: set = set()
    for sha in reversed(chain):
        seen.add(sha)
        parents, at, subject = commits[sha]
        brought, stack = [], [p for p in parents[1:] if p not in seen]
        while stack:
            one = stack.pop()
            if one in seen or one not in commits:
                continue
            seen.add(one)
            brought.append(commits[one][1])
            stack.extend(commits[one][0])
        if (m := MERGE.match(subject)) and brought and "merged" not in facts.get(m[1], {}):
            facts.setdefault(m[1], {}).update(merged=at, first=min(brought), last=max(brought))
        if m := REVERT.match(subject):
            facts.setdefault(m[1], {})["reverted"] = at
    return facts


def read_batches(root: Path, reports: str | None = None) -> list[dict]:
    """Every batch folder under the checkout's report folder, with its date (git, else the date its name starts with,
    else its files' time, each saying which) and its merge facts from git, sorted by date."""
    if reports is None:
        from colony import batch as runner

        reports = runner.REPORTS
    folder = root / reports
    if not folder.is_dir():
        return []
    facts = git_facts(root, reports)
    rows = []
    for path in sorted(p for p in folder.iterdir() if p.is_dir()):
        row, fact = read_folder(path), facts.get(path.name, {})
        named = re.match(r"\d{4}-\d\d-\d\d", path.name)
        if fact.get("added"):
            row["date"], row["date_from"] = fact["added"].date(), "git: the folder's first commit"
        elif named:
            row["date"], row["date_from"] = date.fromisoformat(named[0]), "the folder's name"
        else:
            row["date"] = datetime.fromtimestamp(max(p.stat().st_mtime for p in [path, *path.iterdir()])).date()
            row["date_from"] = "the files' time"
        if fact.get("merged"):
            row["lead_hours"] = (fact["merged"] - fact["first"]).total_seconds() / 3600
            row["wait_hours"] = max((fact["merged"] - fact["last"]).total_seconds() / 3600, 0.0)
        row["merged"], row["reverted"] = bool(fact.get("merged")), bool(fact.get("reverted"))
        rows.append(row)
    return sorted(rows, key=lambda r: (r["date"], r["name"]))


def measure(value, n: int | None = None, source: str = "", why: str = "", missing: list[str] | None = None) -> dict:
    """One number with its sample count and where it came from; a None value is unknown, and says why. `missing`
    names the inputs it could not read, such as a minutes.md line or a role's price: such a number is partial, and
    the screen never compares or ranks it (screen)."""
    found = {"value": value, "n": n, "from": source} if value is not None else \
        {"value": None, "n": n, "from": source, "unknown": why or "no record holds it"}
    return {**found, "missing": missing} if missing else found


def spread(values: list[float], source: str, digits: int = 1, missing: list[str] | None = None) -> dict:
    """The median and p90 of the values, with their count, or unknown when there are none."""
    values = sorted(values)
    if not values:
        return measure(None, 0, source, "no batch in the period has it")
    return measure({"median": round(statistics.median(values), digits),
                    "p90": round(values[int(0.9 * (len(values) - 1))], digits)}, len(values), source,
                   missing=missing)


def unpriced_runs(rows: list[dict]) -> Counter:
    """The model runs per role with time and no price, over the rows."""
    found = Counter()
    for r in rows:
        found.update(r["unpriced"])
    return found


def gate_minutes(row: dict) -> float:
    """A batch's gate minutes: every step but upkeep, unknown steps left out."""
    return sum(row["minutes"].get(step, 0.0) for step in GATE)


def gaps(rows: list[dict]) -> dict[str, list[str]]:
    """The inputs a period's numbers could not read, by what they feed: `time`, each batch with a minutes.md line no
    rule reads or a step measure doesn't know; `cost`, each model step with time and no price (a fixer's or its own
    builder's rework, a review, a walk); `cards`, each batch whose pr.md closes cards with no minutes.md to say which
    needed rework."""
    time_gaps = [f"{r['name']}: " + ", ".join(
        ([f"{len(r['unparsed'])} lines not read"] if r["unparsed"] else [])
        + [f"step {k.removeprefix('other:')} unknown" for k in r["minutes"] if k.startswith("other:")])
        for r in rows if r["has_minutes"] and (r["unparsed"] or any(k.startswith("other:") for k in r["minutes"]))]
    unpriced = unpriced_runs(rows)
    return {"time": time_gaps,
            "cost": [f"{role} unpriced in {n} run{'s' if n != 1 else ''}" for role, n in sorted(unpriced.items())],
            "cards": [f"{r['name']}: pr.md with no minutes.md" for r in rows if r["has_pr"] and r["cards"]
                      and not r["has_minutes"]]}


def rollup(rows: list[dict]) -> dict:
    """The period's numbers from its batch folders: outcomes first (lead time, the person's wait, right first time,
    cost per merged batch, escaped defects), then the process numbers beside them. A number whose inputs could not
    all be read names them (gaps)."""
    missing = gaps(rows)
    timed = [r for r in rows if r["has_minutes"]]
    costed = [r for r in rows if r["dollars"]]
    resulted = [r for r in rows if r["ended"]]
    done = [r for r in resulted if r["ended"] in ("done", "open")]
    merged = [r for r in rows if r["merged"]]
    with_pr = [r for r in rows if r["has_pr"]]
    cards = sum(len(r["cards"]) for r in with_pr)
    fixed = sum(len(set(r["cards"]) & r["fixed"]) for r in with_pr)
    steps = {step: round(sum(r["minutes"].get(step, 0.0) for r in timed), 1) for step in ORDER}
    for r in timed:
        for step, minutes in r["minutes"].items():
            if step.startswith("other:"):
                steps[step] = round(steps.get(step, 0.0) + minutes, 1)
    roles = Counter()
    for r in costed:
        roles.update(r["dollars"])
    dollars = round(sum(roles.values()), 2)
    reviewed = [r["review"] for r in rows if r["review"] and r["review"]["kinds"]]
    found = Counter()
    for review in reviewed:
        found.update(review["kinds"])
    walks = Counter(w for r in rows for w in r["walks"] if w in ("pass", "fail"))
    checks = Counter(c for r in rows for c in r["checks"] if c in ("pass", "fail"))
    stats = [s for r in rows for s in r["stats"]]
    lead = [r["lead_hours"] for r in rows if "lead_hours" in r]
    unread = {line.split(":", 1)[0] for line in missing["time"]}
    slow = sorted((r for r in timed if r["name"] not in unread), key=gate_minutes, reverse=True)[:3]
    owner = Counter()
    for r in timed:
        owner.update(r["owner"])
    return {
        "batches": measure(len(rows), len(rows), "the report folders"),
        "lead_hours": spread(lead, "git: first batch commit to its merge", 1),
        "wait_hours": spread([r["wait_hours"] for r in rows if "wait_hours" in r],
                             "git: last batch commit to its merge, the person's wait, outside Colony's time", 1),
        "right_first_time": measure(round((cards - fixed) / cards, 3) if cards else None, cards,
                                    "pr.md Closes lines x minutes.md rework lines, a fixer's or the owner's",
                                    "no pr.md closes a card", missing["cards"]),
        "fixed_after_done": measure(fixed if cards else None, cards,
                                    "pr.md Closes lines x minutes.md rework lines, a fixer's or the owner's",
                                    missing=missing["cards"]),
        "rework_requests": measure(sum(len(r["requests"]) for r in timed) if timed else None, len(timed),
                                   "minutes.md rework lines, once per round and card, whoever did it",
                                   missing=missing["time"]),
        "cost_per_merged": measure(round(dollars / len(merged), 2) if merged and costed else None, len(merged),
                                   "minutes.md $ of every batch, stopped ones too, / git merges; no lead or builder",
                                   "no batch in the period merged, or none priced its use", missing["cost"]),
        "reverted": measure(sum(r["reverted"] for r in merged) if merged else None, len(merged),
                            "git: Revert commits of a batch merge", "no batch in the period merged"),
        "reopened": measure(None, None, "", "needs each card's GitHub timeline (stage 2)"),
        "ended": measure(dict(Counter(r["ended"] or "no result.md" for r in rows)), len(rows), "result.md first line"),
        "stopped_why": measure(dict(Counter(r["stop"] for r in rows if r["stop"]).most_common()),
                               sum(1 for r in rows if r["stop"]), "result.md first line"),
        "rounds": measure(round(statistics.mean(len(r["rounds"]) for r in resulted), 2) if resulted else None,
                          len(resulted), "result.md round lines"),
        "rounds_total": measure(sum(len(r["rounds"]) for r in resulted), sum(1 for r in resulted if r["rounds"]),
                                "result.md round lines"),
        "done_first_round": measure(round(sum(len(r["rounds"]) == 1 for r in done) / len(done), 3) if done else None,
                                    len(done), "result.md round lines"),
        "findings": measure(dict(found) if reviewed else None,
                            len(reviewed), "review-1.md category lines"),
        "walks_failed": measure(round(walks["fail"] / sum(walks.values()), 3) if walks else None,
                                sum(walks.values()), "walk-N.md"),
        "walks_skipped": measure(dict(Counter(rule for r in rows for rule in r["skipped"])),
                                 sum(len(r["skipped"]) for r in rows), "result.md rounds, rule from 0.20 on"),
        "checks_failed": measure(round(checks["fail"] / sum(checks.values()), 3) if checks else None,
                                 sum(checks.values()), "checks-N.md"),
        "step_minutes": measure(steps, len(timed), "minutes.md", missing=missing["time"]),
        "gate_minutes": spread([gate_minutes(r) for r in timed], "minutes.md, every step but upkeep, summed",
                               missing=missing["time"]),
        "elapsed_minutes": spread([r["elapsed"] for r in timed if r["elapsed"] is not None],
                                  "minutes.md clocks: each step's span once, however many ran beside it",
                                  missing=missing["time"]),
        "owner": measure({k: round(v, 1) for k, v in owner.items()} if owner else None,
                         sum(1 for r in timed if r["owner"]),
                         "minutes.md owner-wait, owner-work, owner-retry and owner-fallback lines, inside rework",
                         "no card's findings went back to its builder"),
        "dollars": measure(dollars if costed else None, len(costed), "minutes.md $ per run",
                           "no batch in the period priced its use", missing["cost"]),
        "dollars_by_role": measure({k: round(v, 2) for k, v in roles.items()}, len(costed), "minutes.md $ per run",
                                   missing=missing["cost"]),
        "unpriced": measure({"lead": UNKNOWN, "builder": UNKNOWN, **{role: f"{UNKNOWN} ({n} run{'s' if n != 1 else ''})" for role, n in
                                                                     sorted(unpriced_runs(rows).items())}},
                            len(rows), "no report prices them: unknown, never $0"),
        "dollars_per_batch": spread([sum(r["dollars"].values()) for r in costed], "minutes.md $ per run", 2,
                                    missing["cost"]),
        "builder_tokens": spread([s["tokens"] / 1e6 for s in stats if s["tokens"]],
                                 "pr.md card stats, M tokens per card, cache reads in", 1),
        "builder_minutes": spread([s["wall"] for s in stats if s["wall"] is not None], "pr.md card stats, wall"),
        "lead_tokens": measure(None, None, "", "lead sessions' use is in no report (stage 2: transcripts)"),
        "versions": measure(dict(Counter(r["stamp"] or "unrecorded" for r in rows)), len(rows),
                            "the colony: line in minutes.md or result.md"),
        "slowest": measure([{"batch": r["name"], "minutes": round(gate_minutes(r), 1),
                             "most": max(GATE, key=lambda s: r["minutes"].get(s, 0.0))} for r in slow], len(timed),
                           "minutes.md", missing=missing["time"]),
        "unparsed": measure(sum(len(r["unparsed"]) for r in rows), sum(r["lines"] for r in rows), "minutes.md"),
    }


def card_view(rows: list[dict], card: int) -> dict:
    """One card across the batches that carried it: its own rework minutes, whether a fixer or its own builder
    reworked it after its done line, and its builder's row from the card stats."""
    stats = [s for r in rows for s in r["stats"] if s["card"] == card]
    return {"card": card, "batches": [r["name"] for r in rows],
            "fix_minutes": measure(round(sum(r["card_minutes"].get(card, 0.0) for r in rows), 1), len(rows),
                                   "minutes.md rework lines naming the card"),
            "fixed_after_done": measure(any(card in r["fixed"] for r in rows), len(rows), "minutes.md rework lines"),
            "builder": measure(stats[-1] if stats else None, len(stats), "pr.md card stats",
                               "no pr.md lists the card's stats")}


def week_start(day: date) -> date:
    """The Monday of a day's ISO week."""
    return day - timedelta(days=day.weekday())


def week_name(day: date) -> str:
    """A day's ISO week, such as 2026-W50."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def scope(rows: list[dict], args) -> tuple[str, list[dict], str, list[dict]]:
    """The period the command line asks for, its batches, and the period before it of the same length with its
    batches: a card or a batch against the batch before it, a day, an ISO week, or a range of days. With no scope, the
    ISO week of the newest batch."""
    def between(start: date, end: date) -> list[dict]:
        return [r for r in rows if start <= r["date"] < end]

    def before(first: dict) -> list[dict]:
        earlier = rows[:rows.index(first)]
        return earlier[-1:]

    if args.batch or args.card:
        picked = [r for r in rows if r["name"] == args.batch] if args.batch else \
            [r for r in rows if args.card in r["cards"] or args.card in r["card_minutes"]
             or any(s["card"] == args.card for s in r["stats"])]
        if not picked:
            raise cli.ColonyError(f"no batch folder {'is named ' + args.batch if args.batch else 'names card #'}"
                                  f"{'' if args.batch else args.card}")
        prev = before(picked[0])
        title = f"batch {args.batch}" if args.batch else f"card #{args.card} ({', '.join(r['name'] for r in picked)})"
        return title, picked, f"batch {prev[0]['name']}" if prev else "no batch before", prev
    if args.day:
        day = date.fromisoformat(args.day)
        return f"day {day}", between(day, day + timedelta(1)), f"day {day - timedelta(1)}", \
            between(day - timedelta(1), day)
    if args.since:
        start = date.fromisoformat(args.since)
        end = date.fromisoformat(args.until) + timedelta(1) if args.until else max(r["date"] for r in rows) + \
            timedelta(1)
        length = end - start
        return f"{start} to {end - timedelta(1)}", between(start, end), \
            f"{start - length} to {start - timedelta(1)}", between(start - length, start)
    if args.week:
        year, week = re.fullmatch(r"(\d{4})-?W(\d\d?)", args.week.upper()).groups()
        start = date.fromisocalendar(int(year), int(week), 1)
    else:
        start = week_start(max(r["date"] for r in rows))
    prev = start - timedelta(7)
    return f"week {week_name(start)} ({start} to {start + timedelta(6)})", between(start, start + timedelta(7)), \
        f"week {week_name(prev)}", between(prev, start)


def show(m: dict, kind: str = "") -> str:
    """One measure as the screen prints it; an unknown one as `unknown`."""
    v = m["value"]
    if v is None:
        return UNKNOWN
    if kind == "share":
        return f"{100 * v:.0f}% of {m['n']}"
    if kind in ("h", "min", "$", "M"):
        unit = {"$": "$"}.get(kind, "")
        tail = {"$": "", "min": " min", "h": " h", "M": "M"}[kind]
        return f"{unit}{v['median']:g}{tail}, p90 {unit}{v['p90']:g}{tail} (n {m['n']})"
    if isinstance(v, dict):
        items = sorted(v.items(), key=lambda kv: -kv[1] if isinstance(kv[1], (int, float)) else 0)
        return ", ".join(f"{k} {x:g}" if isinstance(x, (int, float)) else f"{k} {x}" for k, x in items) or "none"
    return f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def not_compared(cur: dict, prev: dict) -> str:
    """Why a number of this period is not set beside the period before's, or "": either one has an input it could
    not read (measure's `missing`). The first three are named, then how many more."""
    said = [f"this period: {x}" for x in cur.get("missing") or []] + \
        [f"the one before: {x}" for x in prev.get("missing") or []]
    if not said:
        return ""
    return "not compared, inputs unread: " + "; ".join(said[:3]) + (f"; and {len(said) - 3} more" if len(said) > 3
                                                                   else "")


def screen(title: str, cur: dict, prev_title: str, prev: dict, folders: int, card: dict | None = None) -> str:
    """The one screen: outcomes, each beside its process twin, then time, cost and what went wrong, this period
    beside the one before, and where each number came from."""
    def steps(m: dict, step: str) -> str:
        if m["value"] is None or not m["n"]:
            return UNKNOWN
        total = m["value"].get(step, 0.0)
        return f"{total:g} ({total / m['n']:.1f} per batch)"

    rows = [("Outcomes", None, None, None),
            ("Lead time, first commit to merged", "lead_hours", "h", None),
            ("  of it waiting on the person", "wait_hours", "h", None),
            ("Right first time (cards)", "right_first_time", "share", None),
            ("Cost per merged batch, stopped in", "cost_per_merged", "", "$"),
            ("Escaped: batch merges reverted", "reverted", "", None),
            ("Escaped: cards reopened", "reopened", "", None),
            ("Process", None, None, None),
            ("Batches", "batches", "", None),
            ("How they ended", "ended", "", None),
            ("Stopped, why", "stopped_why", "", None),
            ("Rounds per batch, mean", "rounds", "", None),
            ("Done in one round", "done_first_round", "share", None),
            ("Cards fixed after done", "fixed_after_done", "", None),
            ("Rework requests, round x card", "rework_requests", "", None),
            ("Owner path, inside rework", "owner", "", None),
            ("Round-1 findings by kind", "findings", "", None),
            ("Walk runs failed", "walks_failed", "share", None),
            ("Walks skipped, by rule", "walks_skipped", "", None),
            ("Check runs failed", "checks_failed", "share", None),
            ("Time (minutes)", None, None, None),
            ("Gate minutes per batch, summed", "gate_minutes", "min", None),
            ("Elapsed minutes per batch, clock", "elapsed_minutes", "min", None),
            *[(f"  {STEP_LABELS.get(step, step)}", "step_minutes", step, None) for step in ORDER],
            ("Cost (priced use)", None, None, None),
            ("Total", "dollars", "", "$"),
            ("By role", "dollars_by_role", "", None),
            ("Not priced", "unpriced", "", None),
            ("Per batch", "dollars_per_batch", "$", None),
            ("Builder tokens per card", "builder_tokens", "M", None),
            ("Builder wall minutes per card", "builder_minutes", "min", None),
            ("Lead sessions", "lead_tokens", "", None),
            ("Records", None, None, None),
            ("Colony version, gate settings", "versions", "", None),
            ("minutes.md lines not read", "unparsed", "", None)]
    extra = sorted(k for k in {**cur["step_minutes"]["value"], **prev["step_minutes"]["value"]} if ":" in k)
    at = rows.index(("Cost (priced use)", None, None, None))
    rows[at:at] = [(f"  {k}", "step_minutes", k, None) for k in extra]
    out = [f"Colony measure: {title}, beside {prev_title}",
           f"From {folders} batch folders; this period {cur['batches']['value']}, the one before "
           f"{prev['batches']['value']}. Unknown means no record holds it, never zero.", ""]
    out.append(f"  {'':<34} {'this period':<34} {'the one before':<34} from")
    for label, key, kind, money in rows:
        if key is None:
            out.append(label)
            continue
        pair = [steps(m[key], kind) if key == "step_minutes" else show(m[key], kind) for m in (cur, prev)]
        pair = [f"${p}" if money and p != UNKNOWN else p for p in pair]
        m = cur[key]
        source = m.get("unknown") if m["value"] is None and not prev[key]["value"] else m["from"]
        gap = not_compared(m, prev[key])
        if gap:  # an input of either period could not be read: the number is partial, never set beside the other
            pair = [f"{pair[0]} (partial)" if m.get("missing") and pair[0] != UNKNOWN else pair[0], "not compared"]
            source = gap
        if max(map(len, pair)) <= 34:
            out.append(f"  {label:<34} {pair[0]:<34} {pair[1]:<34} {source}")
        else:  # a long list of kinds: this period and the one before on lines of their own
            out += [f"  {label:<104} {source}", f"    this period:    {pair[0]}", f"    the one before: {pair[1]}"]
    slow = "; ".join(f"{s['batch']} {s['minutes']:g} min (most in {s['most']})" for s in cur["slowest"]["value"])
    out += ["", f"Slowest: {slow or 'none'}"]
    if cur["slowest"].get("missing"):
        out.append("Not ranked, a minutes.md input unread: " + "; ".join(cur["slowest"]["missing"]))
    if card:
        builder = card["builder"]["value"]
        out += [f"Card #{card['card']}: fix minutes {card['fix_minutes']['value']:g}, fixed after done "
                f"{'yes' if card['fixed_after_done']['value'] else 'no'}, builder "
                + (f"wall {show(measure(builder['wall']))} min, tokens {show(measure(builder['tokens']))}, lines "
                   f"{show(measure(builder['lines']))}" if builder else UNKNOWN)]
    return "\n".join(out)


def report(root: Path, args, reports: str | None = None) -> str:
    """The screen, or with --json the same numbers as JSON, for the checkout at `root`."""
    rows = read_batches(root, reports)
    if not rows:
        raise cli.ColonyError(f"no batch folder under {reports or '.colony/reports'} yet: a batch writes one")
    title, picked, prev_title, before = scope(rows, args)
    cur, prev = rollup(picked), rollup(before)
    card = card_view(picked, args.card) if getattr(args, "card", None) else None
    if args.json:
        return json.dumps({"period": title, "previous": prev_title, "folders": len(rows), "current": cur,
                           "before": prev, "card": card}, indent=2, default=str)
    return screen(title, cur, prev_title, prev, len(rows), card)


def run(config: dict, args) -> int:
    """`colony measure`: print the screen for the asked period of this checkout's batch reports."""
    print(report(cli.repo_root(), args))
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `colony measure` and its period options."""
    p = sub.add_parser("measure", help="how long each step took, what it cost, and the outcomes, for a card, batch, "
                                       "day, week or range beside the period before, from the batch reports")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--card", type=int, metavar="N", help="the batches that carried card N")
    which.add_argument("--batch", metavar="NAME", help="one batch, beside the batch before it")
    which.add_argument("--day", metavar="YYYY-MM-DD", help="the batches of one day")
    which.add_argument("--week", metavar="YYYY-Www", help="an ISO week, such as 2026-W50; the newest by default")
    which.add_argument("--since", metavar="YYYY-MM-DD", help="a range of days from this one")
    p.add_argument("--until", metavar="YYYY-MM-DD", help="with --since, the range's last day; the newest by default")
    p.add_argument("--json", action="store_true", help="print the numbers, each with where it came from, as JSON")
    p.set_defaults(run=run)
