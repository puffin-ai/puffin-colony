"""colony build --parallel: the same plan, proof and statuses as colony build, with the waits on its critical path
taken off or overlapped (the design, its measured stage budget and its one live run: reset/notes/slim/trial5/
FAST-DESIGN.md, written while this mode was called fast).

`--parallel`, or `[build] mode = "parallel"`, turns it on; normal mode stays the default. Code:

1. reads the plan, or makes one from the person's words alone (`--request`, build.request_plan), with no model turn;
2. splits the cards into at most `[build] parallel.parts` parts (parts_of): cards whose files overlap stay together;
3. runs one pipeline per part at once (run_part), each in its own worktree on its own branch: a slim builder with the
   whole request and its part's cards; its reviewer starts the moment the part's first commit lands, not when the
   builder's session ends; the part's checks run on a thread beside the review; findings and failing checks go back to
   the same builder session, resumed; the same reviewer session, resumed, reads only the fix, the checks beside it.
   Two review rounds per part at most, two reviewers for a risk-flagged part, the rule exemption per part;
4. pushes the branch and opens the draft on a thread at the first commit of any part (draft), off the critical path;
5. merges the parts (integrate); a conflict goes to the later part's builder, in its own session. Coverage is checked
   per file, by content (uncovered): every path the final head changes must hold exactly what a proven review read,
   chained back to the base. Paths no part review read as they stand get one review of just those paths at the final
   head (integration_review). Then the push of the final head and the checks on it run at once;
6. is ready only when the checks pass on the pushed final head, coverage holds, no blocking finding is open in any
   part, the walk covers it where a Journey step is fed, and no part failed: one part's failure leaves the whole change
   not ready, whatever the others did (verdict).

Each stage's start and seconds from the request, each part's commit, the draft and ready times, and every session's
tokens and dollars, once per session across resumes, per role, go into record.json as in normal mode.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shlex
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from colony import batch, build, cli, portable
from colony.batch import Stop
from colony.build import BLOCKED, MAX_ROUNDS, PERSON, READY

POLL = 0.25  # seconds between looks at a part's branch for its builder's first commit


# The parts


def parts_of(plan: build.Plan, most: int) -> list[list[int]]:
    """The cards' indexes split into at most `most` parts: cards whose files overlap (build.overlaps) in one group,
    each card with no files a group of its own, then the groups, heaviest first, each onto the lightest part. A
    group weighs its predicted minutes when every card has some, else its count of cards."""
    cards = plan.cards
    root = list(range(len(cards)))

    def find(i: int) -> int:
        while root[i] != i:
            i = root[i]
        return i

    for i, card in enumerate(cards):
        for j in range(i + 1, len(cards)):
            if any(build.overlaps(a, b) for a in card.files for b in cards[j].files):
                root[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for i in range(len(cards)):
        groups.setdefault(find(i), []).append(i)
    timed = all(card.minutes > 0 for card in cards)

    def weight(group: list[int]) -> float:
        return sum(cards[i].minutes for i in group) if timed else len(group)

    parts: list[list[int]] = [[] for _ in range(min(most, len(groups)))]
    for group in sorted(groups.values(), key=lambda g: (-weight(g), g[0])):
        min(parts, key=lambda p: (weight(p), parts.index(p))).extend(group)
    return sorted((sorted(p) for p in parts if p), key=lambda p: p[0])


@dataclass
class Part:
    """One part of a parallel build: its cards, branch and worktree, its builder's and reviewers' sessions, its reviews,
    the builder's answers, its checks, its risk flags, and its own status, "" while nothing failed."""

    k: int
    cards: list
    branch: str
    wt: Path
    builder_session: str = ""
    builder_account: tuple = ()  # the account its builder's session ran on, which every resume of it runs on
    reviewer_sessions: dict = field(default_factory=dict)
    reviewer_accounts: dict = field(default_factory=dict)
    reviews: list = field(default_factory=list)
    answers: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    flags: list = field(default_factory=list)
    status: str = ""
    why: str = ""
    report: dict = field(default_factory=dict)

    def git(self, *args: str, check: bool = True) -> str:
        return batch._git(self.wt, *args, check=check)

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")


class Job:
    """A call run on its own thread, whose result, or exception, comes back with result()."""

    def __init__(self, fn, *args, **kwargs):
        self.box: dict = {}

        def go() -> None:
            try:
                self.box["value"] = fn(*args, **kwargs)
            except BaseException as e:  # noqa: BLE001 - handed back to the caller of result()
                self.box["error"] = e

        self.thread = threading.Thread(target=go, daemon=True)
        self.thread.start()

    def alive(self) -> bool:
        return self.thread.is_alive()

    def result(self):
        self.thread.join()
        if "error" in self.box:
            raise self.box["error"]
        return self.box.get("value")


@dataclass
class Run:
    """One parallel build: the Build it records into, its parts, and the draft that opens on a thread."""

    b: build.Build
    parts: list[Part]
    wt_lock: threading.Lock = field(default_factory=threading.Lock)  # the integration worktree, one user at a time
    draft_job: Job | None = None

    def event(self, what: str, **more) -> None:
        """A moment into the record, seconds from the request, such as a part's first commit."""
        with self.b.lock:
            self.b.record.setdefault("events", []).append({"at": self.b.seconds(), "what": what, **more})

    def landed(self, part: Part, sha: str) -> None:
        """A part's first commit landed: note it, and open the draft on a thread once, at the first of them."""
        self.event(f"part {part.k}: first commit", head=sha)
        with self.wt_lock:
            if self.draft_job is None:
                self.draft_job = Job(self.draft, sha)

    def draft(self, sha: str) -> None:
        """Push the branch at a part's first commit and open the draft pull request, off the critical path. A failure
        is recorded, and the draft is tried again once the final head is pushed."""
        b = self.b
        try:
            with self.wt_lock:
                b.git("merge", "--ff-only", "-q", sha)
                build.push(b)
            build.open_draft(b)
        except Exception as e:  # noqa: BLE001 - GitHub or git refused; the end tries again
            b.record["draft_error"] = f"{type(e).__name__}: {e}"[:400]


def part_names(b: build.Build, k: int) -> tuple[str, Path]:
    """A part's branch and worktree, beside the build's own."""
    return f"{b.tag}/build-{b.name}-p{k}", b.worktrees / f"{b.tag}-build-{b.name}-p{k}"


def taken(b: build.Build, count: int) -> str:
    """Why the build's name is taken here, as build.taken says, or a part's branch or worktree is there already."""
    steps, there = [], ""
    for k in range(1, count + 1):
        branch, wt = part_names(b, k)
        if wt.exists():
            there = there or str(wt)
            steps.append(f"git worktree remove --force {shlex.quote(str(wt))}")
        if batch._git(b.root, "branch", "--list", branch, check=False):
            there = there or branch
            steps.append(f"git branch -D {branch}")
    if why := build.taken(b):
        return why + ("; " + "; ".join(steps) if steps else "")
    if there:
        return f"{there} is there already: pass another --name, or, once that build is done with, remove it: " + \
            "; ".join(steps)
    return ""


def part_cap(b: build.Build) -> tuple[int, str]:
    """The most parts this build may run at once, and what sets it: each part is one helper's worth of sessions, a
    builder and then its reviewer, so the account's cap of busy helpers (capacity.cap, `max_busy`) and this
    computer's (capacity.limits, by its cores and memory and `[machine] max_helpers`) both bound it."""
    from colony import capacity

    account = capacity.cap(b.config, b.account[0], capacity.policy(b.config))
    here = capacity.limits(b.config)["helpers"]
    if account <= here:
        return account, f"the account {b.account[0]} runs at most {account} helpers at once (max_busy)"
    return here, f"this computer runs at most {here} helpers at once, by its cores, memory and [machine] max_helpers"


def make_parts(b: build.Build) -> list[Part]:
    """The build's parts, by parts_of over `[build] parallel.parts`."""
    most = build.settings(b.config)["parallel"]["parts"]
    found = []
    for k, idx in enumerate(parts_of(b.plan, most), 1):
        branch, wt = part_names(b, k)
        found.append(Part(k, [b.plan.cards[i] for i in idx], branch, wt))
    return found


def prepare(run: Run) -> Job:
    """Fetch the base, make the build's worktree and one per part from the same base commit, and install in the
    parts' at once. The build's own worktree installs on a thread, which the final checks wait for."""
    b = run.b
    with b.step("worktree"):
        # The pull request's base and the repo's own base, as normal mode fetches them (build.prepare): a check script
        # such as Calendar's agent_checks.py compares with origin/<its base>.
        bases = dict.fromkeys([b.project["base"], getattr(b, "home_base", "") or b.project["base"]])
        batch._git(b.root, "fetch", "origin", *bases, check=False)
        b.reports.mkdir(parents=True)
        b.state["pid"] = os.getpid()
        b.save()
        batch.add_worktree(b.root, b.wt, "--no-track", "-b", b.branch, start=b.start)
        b.base_sha = b.git("merge-base", f"origin/{b.project['base']}", "HEAD")  # where the pull request's range starts
        for part in run.parts:
            batch.add_worktree(b.root, part.wt, "--no-track", "-b", part.branch, start=b.base_sha)
        b.record.update(base=b.base_sha, branch=b.branch, worktree=str(b.wt), reports=str(b.reports),
                        account=b.account[0])
    with b.step("install"):
        jobs = [Job(b.install, part.wt, here=True) for part in run.parts]
        for job in jobs:
            job.result()
    return Job(b.install, b.wt, here=True)



# One part's pipeline


def brief(run: Run, part: Part) -> Path:
    """Write a part's builder brief (prompts/build-part.md): the whole request word for word, the constraints, its own
    cards, the others' titles, and the parallel mode's rules: one commit, end at once, no self-review."""
    b = run.b
    sub = build.Plan(b.plan.request, b.plan.constraints, part.cards, b.plan.path)
    others = [f"- {card.title}" + (f" (files: {', '.join(card.files)})" if card.files else "")
              for p in run.parts if p is not part for card in p.cards]
    path = b.reports / f"p{part.k}-brief.md"
    large = b.size == "large"
    path.write_text(batch.fill(
        cli.package_file("prompts", "build-part.md"), parts=len(run.parts), project=b.tag, checkout=part.wt,
        branch=part.branch, base_sha=b.base_sha, base=b.start, request=b.plan.request,
        constraints=build.constraints_text(b.plan), cards=build.cards_text(sub),
        others="\n".join(others) or "- none: you build the whole plan", trailer=b.trailer,
        fan_out=build.fan_out_rule(b), no_agents="" if large else " Start no agent of any kind."), newline="\n")
    return path


def first_commit(part: Part, since: str, job: Job) -> str | None:
    """The part's head once its builder's first commit past `since` lands, while the builder may still be writing
    its report; None when the builder ended with no commit."""
    while job.alive():
        head = part.head()
        if head != since:
            return head
        time.sleep(POLL)
    head = part.head()
    return head if head != since else None


def builder_ended(run: Run, part: Part, job: Job, step: str) -> dict:
    """Wait for a part's builder session to end, keep its session id, and commit what it left uncommitted. Returns
    its structured reply."""
    data, entry = job.result()
    if not part.builder_session:
        part.builder_session = str(data.get("session_id") or entry.get("session_id") or "")
        part.builder_account = tuple(run.b.account)  # after any move a rate limit made while it ran
    if part.git("status", "--porcelain", check=False):
        part.git("add", "-A")
        part.git("commit", "-qm", f"build: edits the builder of part {part.k} left uncommitted in {step}\n\n"
                                  f"{run.b.trailer}")
        run.b.record.setdefault("leftovers", []).append({"at": run.b.seconds(), "part": part.k, "step": step})
    return build.reply_of(data)


def part_checks(run: Run, part: Part) -> dict:
    """Run the part's cards' checks on its head, in its worktree, beside the review, and return the run's entry."""
    b = run.b
    cmds = list(dict.fromkeys(cmd for card in part.cards for cmd in card.checks))
    n = len(part.checks) + 1
    head = part.head()
    entry = {"part": part.k, "run": n, "head": head, "cmd": "", "at": b.seconds(), "findings": []}
    if not cmds:
        entry.update(result="skipped", line="the part's cards name no check; the checks on the final head follow")
    else:
        entry["cmd"] = cmd = _compose(cmds)
        log = b.reports / f"p{part.k}-checks-{n}.log"
        with b.step(f"p{part.k}-checks-{n}"), log.open("wb") as out:
            command, shell, env = portable.shell(cmd, b.check_env())
            proc = b.spawn(command, shell=shell, cwd=part.wt, env=env, stdin=subprocess.DEVNULL, stdout=out,
                           stderr=subprocess.STDOUT)
            try:
                proc.wait(timeout=batch.round_cap(b) or None)
            except subprocess.TimeoutExpired:
                portable.stop_group(proc)
            finally:
                b.ended(proc)
        text = log.read_text(errors="replace")
        last = ([line.strip() for line in text.splitlines() if line.strip()] or ["no output"])[-1]
        passed = proc.returncode == 0
        entry.update(result="pass" if passed else "fail", line=last[:300],
                     findings=[] if passed else [list(f) for f in batch.parse_check_failures(text)])
    part.checks.append(entry)
    with b.lock:
        b.record.setdefault("part_checks", []).append(entry)
    b.save_record()
    return entry


def _compose(cmds: list[str]) -> str:
    """The cards' checks as one command that runs each and fails when any failed (checks.compose)."""
    from colony import checks

    return checks.compose(cmds)


def review_brief(run: Run, part: Part | None, base: str, head: str, diff: Path, earlier: list[dict],
                 paths: list[str] = ()) -> str:
    """A part reviewer's brief (prompts/build-review.md): the whole request and constraints, its part's cards, the
    range in the diff file, and for a read of a fix the earlier findings with the builder's answers. With no part,
    the integration review of `paths` alone at the final head."""
    b = run.b
    cards = part.cards if part else b.plan.cards
    plan_text = build.cards_text(build.Plan(b.plan.request, b.plan.constraints, cards, b.plan.path))
    checkout = part.wt if part else b.wt
    if part:
        plan_text += ("\n\nThe plan's other cards are built and reviewed apart, at the same time: judge this change "
                      "against the whole request above.")
        if earlier:
            change = f"This round reads only the fix, {base}..{head}, in {diff}: read it first, all of it."
        else:
            change = f"The change is {base}..{head}, in {diff}: read it first, all of it."
        change += (f" Its builder may still be ending while you read: read a file as reviewed with `git -C {checkout} "
                   f"show {head}:<path>`.")
    else:
        change = (f"The change is {base}..{head}, limited to the paths two parts both changed or a merge resolved: "
                  f"{', '.join(paths)}, in {diff}: read it first, all of it. Each part's own reviewer read every other "
                  "path.")
    answers = {}
    for p in run.parts:
        answers.update(p.answers)
    previous = "" if not earlier else (
        "\nThe earlier findings and the builder's answers:\n\n" + build.answers_text(earlier, answers) + "\n\nGive "
        "each earlier finding a verdict: `resolved` when the defect is gone or the builder's reason for declining it "
        "holds, `open` otherwise. Report as new findings only defects the fix itself brought in.")
    reply = (f"Your reply is the structured object this session's schema asks for. Set `reviewed_base` to {base} and "
             f"`reviewed_head` to {head}, exactly.")
    return batch.fill(cli.package_file("prompts", "build-review.md"), project=b.tag, request=b.plan.request,
                      constraints=build.constraints_text(b.plan), cards=plan_text, checkout=checkout, change=change,
                      previous=previous, reply=reply)


def review(run: Run, part: Part | None, r: int, base: str, head: str, earlier: list[dict],
           paths: list[str] = ()) -> dict:
    """One review round of `base`..`head`, proven as in normal mode (build.session_review_proof), with one
    reviewer, two for risk-flagged work, each tried once more when its proof falls short. A part's later round
    resumes the same reviewer session; a failed proof's second try is a fresh one. A change the rule exempts
    (build.exemption) records the exemption instead. Returns the round's entry, added to the part's reviews and the
    record's, its findings' ids led by the part and round so none meet (`p2-1-f1`)."""
    b = run.b
    tag = f"p{part.k}" if part else "integration"
    label = f"{tag}-{r}"
    if not paths and (why := build.exemption(b.config, b.wt, base, head)):
        entry = {"round": label, "part": part.k if part else 0, "placement": "rule", "base": base, "head": head,
                 "paths": changed(b, base, head), "exempt": why, "findings": [], "verdicts": [], "why": ""}
        return keep_review(run, part, entry)
    diff = build.diff_file(b, f"{tag}-review-{r}.diff", base, head, paths)
    path = b.reports / f"{tag}-review-{r}.md"
    path.write_text(review_brief(run, part, base, head, diff, earlier, paths), newline="\n")
    flags = (part.flags if part else b.record.get("risk")) or []
    letters = list("ab") if two_seats(b, flags) else [""]
    cwd = part.wt if part else b.wt
    sessions = part.reviewer_sessions if part else {}
    accounts = part.reviewer_accounts if part else {}

    def seat(letter: str) -> tuple[str, dict, str, str, bool, list]:
        why = ""
        for attempt in (1, 2):
            step = f"{tag}-review-{r}{letter}" + ("" if attempt == 1 else "-again")
            resume = sessions.get(letter, "") if attempt == 1 else ""
            pinned = accounts.get(letter) if resume else None
            with b.step(step):
                data, entry = b.agent("reviewer", f"Read your review brief at {path} and follow it.", step,
                                      build.REVIEW_SCHEMA, resume=resume, cwd=cwd,
                                      kind="resume" if resume else "new",
                                      account=pinned if pinned and tuple(pinned) != tuple(b.account) else None)
            ran_on = list(pinned or b.account)
            reply, why = build.session_review_proof(b, step, data, diff, base, head)
            if not why:
                sid = str(data.get("session_id") or entry.get("session_id") or "")
                sessions[letter], accounts[letter] = sid, ran_on
                return letter, reply, "", sid, bool(resume), ran_on
        return letter, {}, why, "", False, []

    seats = [Job(seat, letter) for letter in letters]
    done = [job.result() for job in seats]
    # Exactly what this round covers: its range, the paths its diff file holds, and per seat the session, whether it
    # was the same reviewer resumed, and its account. A resumed reviewer's reply counts only for this range.
    entry = {"round": label, "part": part.k if part else 0, "placement": "session", "base": base, "head": head,
             "paths": list(paths) or reviewable(b, base, head), "seats": len(letters),
             "diff_sha256": hashlib.sha256(diff.read_bytes()).hexdigest(), "findings": [], "verdicts": [],
             "sessions": [s[3] for s in done], "resumed": [s[4] for s in done], "accounts": [s[5] for s in done],
             "why": "; ".join(s[2] for s in done if s[2])}
    for letter, reply, _, _, _, _ in done:
        entry["findings"] += [{**f, "id": f"{label}{letter}-{f['id']}"} for f in reply.get("findings") or []]
        entry["verdicts"] += reply.get("verdicts") or []
    return keep_review(run, part, entry)


def generated(b: build.Build, path: str) -> bool:
    """Whether a path is one `[project] generated` names, which no review reads, in normal mode either."""
    return batch.matches(path, b.project.get("generated", []))


def reviewable(b: build.Build, base: str, head: str) -> list[str]:
    """The paths a review's diff file holds for a range: every changed path but the generated ones (build.diff_file)."""
    return [p for p in changed(b, base, head) if not generated(b, p)]


def two_seats(b: build.Build, flags: list[str]) -> bool:
    """Whether a part's round gets two reviewers: a place on the risk list of a named kind (build.needs_yes), or a
    size flag, which `[build] parallel.size` weighs (PARALLEL)."""
    if build.needs_yes(flags):
        return True
    return any(build.SIZE_FLAG in flag for flag in flags) and build.settings(b.config)["parallel"]["size"] == "part"


def keep_review(run: Run, part: Part | None, entry: dict) -> dict:
    if part:
        part.reviews.append(entry)
    with run.b.lock:
        run.b.record["reviews"].append(entry)
    run.b.save_record()
    return entry


def fix(run: Run, part: Part, r: int, items: list[dict], prompt: str = "") -> dict:
    """Resume the part's builder session with round r's findings, or `prompt`, wait for it to end, commit what it
    left, and keep its answers per finding id."""
    b = run.b
    if not prompt:
        path = build.findings_file(b, r, items, f"p{part.k}-findings-{r}.md")
        sources = sorted({item.get("source", "review") for item in items})
        prompt = batch.fill(cli.package_file("prompts", "build-fix.md"), round=r, findings_file=path,
                            branch=part.branch, trailer=b.trailer,
                            source=" and ".join({"review": "a fresh reviewer", "checks": "the checks"}.get(s, s)
                                                for s in sources))
    step = f"p{part.k}-fix-{r}"
    with b.step(step):
        pinned = part.builder_account if part.builder_account and part.builder_account != tuple(b.account) else None
        job = Job(b.agent, "builder", prompt, step, build.FIX_SCHEMA, resume=part.builder_session, cwd=part.wt,
                  kind="resume", account=pinned)
        reply = builder_ended(run, part, job, step)
    asked = {item["id"] for item in items}
    answers = {i: a for i, a in build.answers_of(reply).items() if i in asked}
    part.answers.update(answers)
    with b.lock:
        b.record["answers"] += [{"round": f"p{part.k}-{r}", **a} for a in answers.values()]
    return answers


def undo_probes(run: Run, part: Part, label: str) -> None:
    """Put back anything a reviewer's probe left in the part's checkout (prompts/build-review.md), as normal mode does
    (build.undo_probes), once the part's builder has ended, so no builder edit is lost: uncommitted changes and
    untracked files go, the head stays. A leftover the builder committed before this is a change like any other, and
    the next round's review or the coverage rule must read it."""
    left = part.git("status", "--porcelain", check=False)
    if not left:
        return
    part.git("reset", "-q", "--hard", "HEAD")
    part.git("clean", "-fdq")
    with run.b.lock:
        run.b.record.setdefault("reviewer_leftovers", []).append(
            {"round": label, "part": part.k, "at": run.b.seconds(), "files": left.splitlines()[:20]})


def check_items(entry: dict, head: str) -> list[dict]:
    """A failing check run on `head` as blocking items for the builder."""
    if entry.get("head") != head or entry.get("result") != "fail":
        return []
    return build.as_items(entry.get("findings") or [], "c", "checks")


def run_part(run: Run, part: Part) -> None:
    """One part's pipeline (see the module's docstring). Sets the part's status when it fails; the verdict reads
    its reviews, answers and checks otherwise."""
    b, k = run.b, part.k
    try:
        prompt = f"Read your brief at {brief(run, part)} and follow it."
        with b.step(f"p{k}-build"):
            job = Job(b.agent, "builder", prompt, f"p{k}-build", build.REPORT_SCHEMA, cwd=part.wt)
            head = first_commit(part, b.base_sha, job)
        if head is None:
            part.report = builder_ended(run, part, job, "build")
            job, head = None, part.head()
            if head == b.base_sha:
                said = part.report.get("summary") or "no report"
                part.status, part.why = BLOCKED, (f"part {k}'s builder committed nothing ("
                                                  f"{part.report.get('status', 'no status')}: {said[:200]})")
                return
        run.landed(part, head)
        base, r = b.base_sha, 1
        while True:
            # Risk read again at each round's head: a fix that brings risky work in gets two reviewers for its read.
            part.flags = build.risk_flags(b.config, b.wt, b.base_sha, head)
            earlier = [f for x in part.reviews for f in x.get("findings", [])]
            reading = Job(review, run, part, r, base, head, earlier)
            if job is not None:  # the builder ends its report while its reviewer reads
                part.report = builder_ended(run, part, job, "build")
                job = None
            checked = part_checks(run, part)
            x = reading.result()
            undo_probes(run, part, x["round"])
            if x["why"]:
                part.status, part.why = BLOCKED, f"part {k}'s review {x['round']} is not proven: {x['why']}"
                return
            now = part.head()
            still = build.open_findings(part.reviews, part.answers)
            items = [{**f, "source": "review"} for f in x["findings"] if f in still] + check_items(checked, now)
            if (not items and now == head) or r == MAX_ROUNDS:
                return
            new = now
            if items:
                fix(run, part, r, items)
                new = part.head()
                blocking = any(item["severity"] == "blocking" for item in items)
                if not blocking and new == head:
                    return  # minor findings declined or left, and nothing changed: nothing more to read
                if not blocking and (why := build.exemption(b.config, b.wt, head, new)):
                    keep_review(run, part, {"round": f"p{k}-{r + 1}", "part": k, "placement": "rule", "base": head,
                                            "head": new, "exempt": why, "findings": [], "verdicts": [], "why": ""})
                    return
            base, head, r = head, new, r + 1
    except (Stop, cli.ColonyError) as e:
        part.status, part.why = BLOCKED, f"part {k} stopped: {e}"
    except Exception as e:  # noqa: BLE001 - any failure leaves this part, and so the change, not ready
        part.status, part.why = BLOCKED, f"part {k} stopped: {type(e).__name__}: {e}"
        with b.lock:
            b.record.setdefault("part_tracebacks", {})[str(k)] = traceback.format_exc()[-4000:]


# The whole change


def is_ancestor(b: build.Build, older: str, newer: str) -> bool:
    return batch._run(["git", "merge-base", "--is-ancestor", older, newer], b.wt, check=False).returncode == 0


def resolve(run: Run, part: Part) -> str:
    """Merge the build's branch into a part whose merge conflicted, and give the conflict to that part's builder in its
    own session; "" once its head holds the build's head, else why not."""
    b = run.b
    target = b.head()
    merged = batch._run(["git", "merge", "--no-ff", "-m", f"build: merge the other parts into part {part.k}\n\n"
                         f"{b.trailer}", target], part.wt, check=False)
    if merged.returncode:
        files = part.git("diff", "--name-only", "--diff-filter=U", check=False).split()
        if not files:
            part.git("merge", "--abort", check=False)
            return f"part {part.k} does not merge with the others: {(merged.stderr or merged.stdout).strip()[-300:]}"
        run.event(f"part {part.k}: merge conflict", files=files)
        prompt = (f"Code merged `{target}`, the other parts' reviewed work, into your branch `{part.branch}`, and "
                  f"these files conflict: {', '.join(files)}. Resolve each, keeping both sides' intent, run your "
                  f"cards' checks, then `git add` them and `git commit --no-edit`, the message ending with "
                  f"`{b.trailer}`. Do not push. End with the structured reply this session's schema asks for, with an "
                  "empty `answers`.")
        fix(run, part, 0, [], prompt)
        if part.git("diff", "--name-only", "--diff-filter=U", check=False) or \
                batch._run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], part.wt, check=False).returncode == 0:
            part.git("merge", "--abort", check=False)
            return f"part {part.k}'s builder left the merge with the other parts unresolved"
    if not is_ancestor(b, target, part.head()):
        return f"part {part.k}'s head does not hold the other parts' work after the merge"
    return ""


def integrate(run: Run) -> str:
    """Merge every part into the build's branch, a part already in it skipped and one ahead of it fast-forwarded; a
    conflict goes to that part's builder (resolve). Returns "" or why the parts could not be put together."""
    b = run.b
    with b.step("merge"), run.wt_lock:
        for part in run.parts:
            head, ours = part.head(), b.head()
            if is_ancestor(b, head, ours):
                continue
            if is_ancestor(b, ours, head):
                b.git("merge", "--ff-only", "-q", head)
                continue
            titles = "; ".join(card.title for card in part.cards)[:200]
            merged = batch._run(["git", "merge", "--no-ff", "-m", f"build: part {part.k}, {titles}\n\n{b.trailer}",
                                 head], b.wt, check=False)
            if merged.returncode:
                b.git("merge", "--abort", check=False)
                if why := resolve(run, part):
                    return why
                b.git("merge", "--ff-only", "-q", part.head())
    return ""


def uncovered(b: build.Build, reviews: list[dict], final: str) -> list[str]:
    """The paths `final` changes from the base whose content no proven review covers. A path's content is covered
    when it is the base's, or when a proven or exempt review read that path in its range and its head holds exactly
    that content, and the path was covered at that review's base in turn. So a merge of reviewed parts is covered
    path by path, and a line no reviewer read as it stands is not, whatever any session said."""
    proven = [x for x in reviews if not x.get("why")]
    blobs: dict[tuple[str, str], str | None] = {}
    read: dict[int, set[str]] = {}

    def blob(ref: str, path: str) -> str | None:
        if (ref, path) not in blobs:
            got = batch._run(["git", "rev-parse", "-q", "--verify", f"{ref}:{path}"], b.wt, check=False)
            blobs[ref, path] = got.stdout.strip() if got.returncode == 0 else None
        return blobs[ref, path]

    def paths_read(n: int) -> set[str]:
        if n not in read:
            x = proven[n]
            read[n] = set(x["paths"]) if "paths" in x else set(reviewable(b, x["base"], x["head"]))
        return read[n]

    def covered(path: str, content: str | None, seen: frozenset) -> bool:
        if content == blob(b.base_sha, path):
            return True
        for n, x in enumerate(proven):
            if n in seen or path not in paths_read(n) or blob(x["head"], path) != content:
                continue
            if covered(path, blob(x["base"], path), seen | {n}):
                return True
        return False

    return [p for p in changed(b, b.base_sha, final)
            if not generated(b, p) and not covered(p, blob(final, p), frozenset())]


def coverage(b: build.Build, reviews: list[dict], final: str) -> dict[str, str]:
    """For the record, each path the final head changes and the review whose read covers its content there (the
    newest proven or exempt review that read the path and whose head holds that exact content), or "generated"; a path
    uncovered reports names none."""
    found = {}
    for path in changed(b, b.base_sha, final):
        if generated(b, path):
            found[path] = "generated: no review reads it"
            continue
        want = batch._run(["git", "rev-parse", "-q", "--verify", f"{final}:{path}"], b.wt, check=False).stdout.strip()
        for x in reversed(reviews):
            if x.get("why") or path not in (x["paths"] if "paths" in x else reviewable(b, x["base"], x["head"])):
                continue
            there = batch._run(["git", "rev-parse", "-q", "--verify", f"{x['head']}:{path}"], b.wt,
                               check=False).stdout.strip()
            if there == want:
                found[path] = f"{x['round']} ({x['base'][:12]}..{x['head'][:12]})"
                break
    return found


def changed(b: build.Build, base: str, head: str) -> list[str]:
    """The paths a range changes, a rename as its two paths."""
    return b.git("-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", base, head,
                 check=False).splitlines()


def integration_review(run: Run, paths: list[str]) -> dict:
    """One fresh review of just the paths no part review covers, at the final head."""
    b = run.b
    final = b.head()
    with b.step("integration-review"):
        return review(run, None, 1, b.base_sha, final, [], paths)


STEP = re.compile(r"\( (.+?) \) \|\| rc=\$\?;")  # one step of a command checks.compose made


def name_failing_steps(b: build.Build, entry: dict) -> dict:
    """When the checks on the final head fail with no failing test read from their output, run each step of the
    composed command again on its own and name the ones that fail, with their own first and last lines. The live
    run's checks failed on the project's check, which exited 2, and the build said "the checks fail: OK", the last
    line of a task check that passed after it."""
    if entry.get("result") != "fail" or any(f[0] for f in entry.get("findings") or []):
        return entry
    steps = STEP.findall(entry.get("cmd") or "") or [entry.get("cmd") or ""]
    failed = []
    for step in steps:
        command, shell, env = portable.shell(step, b.check_env())
        got = subprocess.run(command, shell=shell, cwd=b.wt, env=env, capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=batch.round_cap(b) or None)
        if got.returncode:
            lines = [line.strip() for line in (got.stdout + got.stderr).splitlines() if line.strip()] or ["no output"]
            said = lines[0] if len(lines) == 1 else f"{lines[0]} … {lines[-1]}"
            failed.append(f"`{step}` exited {got.returncode}: {said[:240]}")
    if failed:
        entry.update(line="; ".join(failed)[:600],
                     findings=[["", 0, f"checks failed: {text}", "checks", ""] for text in failed])
        b.save_record()
    return entry


def verdict(run: Run, flags: list[str]) -> tuple[str, str]:
    """The run's status and why, from what code checked at the final head: no part failed, the checks pass on it,
    coverage holds (uncovered), no blocking finding is open in any part, the walk covers it, and the work is not
    risk-flagged, which waits for the person's yes."""
    b = run.b
    if failed := [p for p in run.parts if p.status]:
        status = BLOCKED if any(p.status == BLOCKED for p in failed) else PERSON
        names = "; ".join(card.title for p in failed for card in p.cards)[:200]
        return status, f"not ready while a part is not: {failed[0].why} (cards: {names})"
    final = b.head()
    last = b.record["checks"][-1] if b.record["checks"] else {}
    if last.get("head") != final:
        return BLOCKED, f"the checks did not run on the final head {final[:12]}"
    if last.get("result") == "skipped" and not build.exemption(b.config, b.wt, b.base_sha, final):
        return BLOCKED, f"no check ran on the final head {final[:12]}: {last.get('line', '')}"
    if last.get("result") not in ("pass", "skipped"):
        return BLOCKED, f"the checks {last.get('result')} on the final head: {last.get('line', '')}"
    if left := uncovered(b, b.record["reviews"], final):
        return BLOCKED, f"no proven review covers {', '.join(left[:5])} as the final head {final[:12]} holds it"
    answers = all_answers(run)
    if blocking := [f for f in build.open_findings(b.record["reviews"], answers) if f["severity"] == "blocking"]:
        return PERSON, (f"{len(blocking)} blocking finding(s) still open after the review rounds a build runs, so "
                        f"more is the person's call ({blocking[0]['id']}: {blocking[0]['what_goes_wrong'][:160]})")
    walked, said = build.walk_covers(b, final)
    if not walked:
        return BLOCKED, f"the walk does not cover the final head: {said}"
    if yes := build.needs_yes(flags):  # size alone raised a part's review depth and asks nothing of the person
        return PERSON, f"risk-flagged at the final head ({'; '.join(yes[:3])}): it waits for the person's yes"
    left = build.open_findings(b.record["reviews"], answers)
    return READY, (f"the checks pass and proven reviews cover the final head, {len(run.parts)} part(s) at once"
                   + (f"; {len(left)} minor finding(s) left open, listed" if left else ""))


def all_answers(run: Run) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for part in run.parts:
        found.update(part.answers)
    return found


def by_role(sessions: list[dict]) -> dict[str, dict]:
    """The build's tokens and dollars per role, each session counted once across its resumes (build.session_totals)."""
    roles = sorted({s.get("role", "") for s in sessions})
    return {role: build.session_totals([s for s in sessions if s.get("role") == role]) for role in roles}


def part_status(run: Run, part: Part) -> tuple[str, str]:
    """A part's own standing, which never makes the whole change ready: its failure, else whether its reviews cover
    its head path by path and leave no blocking finding open, as code reads them."""
    if part.status:
        return part.status, part.why
    if not part.wt.exists() or not part.reviews:
        return "not reviewed", "no review ran on this part"
    head = part.head()
    if left := uncovered(run.b, part.reviews, head):
        return BLOCKED, f"no proven review covers {', '.join(left[:5])} at the part's head {head[:12]}"
    if blocking := [f for f in build.open_findings(part.reviews, part.answers) if f["severity"] == "blocking"]:
        return PERSON, f"{len(blocking)} blocking finding(s) open ({blocking[0]['id']})"
    return "reviewed", f"its reviews cover its head {head[:12]}"


def record_parts(run: Run) -> None:
    """Each part's line in the record: its cards, branch, head, status and the command that resumes its builder."""
    b = run.b
    account = b.config["accounts"].get(b.account[0], {}).get("config_dir", "")
    env = f"CLAUDE_CONFIG_DIR={shlex.quote(account)} " if account and not cli.is_default_dir(account) else ""
    lines = []
    for part in run.parts:
        status, why = part_status(run, part)
        lines.append({"part": part.k, "cards": [card.title for card in part.cards], "branch": part.branch,
                      "worktree": str(part.wt), "head": part.head() if part.wt.exists() else "",
                      "status": status, "why": why, "rounds": len(part.reviews),
                      "builder_session": part.builder_session,
                      "resume": (f"cd {shlex.quote(str(part.wt))} && {env}claude --resume {part.builder_session}"
                                 if part.builder_session else "")})
    b.record["parts"] = lines


def run(run_: Run) -> str:
    """Run one parallel build to one of build.STATUSES, recording every step."""
    b = run_.b
    flags: list[str] = []
    try:
        installing = prepare(run_)
        if b.record.get("from_request"):  # the plan code made from the words, for the record
            (b.reports / "plan.toml").write_text(build.plan_toml(b.plan), newline="\n")
        jobs = [Job(run_part, run_, part) for part in run_.parts]
        for job in jobs:
            job.result()
        if run_.draft_job is not None:
            run_.draft_job.result()
        record_parts(run_)
        if any(p.status for p in run_.parts):
            status, why = verdict(run_, flags)
            return build.finish(b, status, why, all_answers(run_), flags)
        if why := integrate(run_):
            return build.finish(b, BLOCKED, why, all_answers(run_), flags)
        installing.result()
        flags = build.risk_flags(b.config, b.wt, b.base_sha, b.head())
        b.record["risk"] = flags
        if paths := uncovered(b, b.record["reviews"], b.head()):
            x = integration_review(run_, paths)
            if x["why"]:
                return build.finish(b, BLOCKED, f"the review of {', '.join(paths[:5])}, which two parts both "
                                                 f"changed, is not proven: {x['why']}", all_answers(run_), flags)
        pushing = Job(build.push, b)
        name_failing_steps(b, build.run_checks(b, len(b.record["checks"]) + 1))
        pushing.result()
        if not (b.record.get("pr") or {}).get("number"):
            build.open_draft(b)
        build.walk(b, 1, b.head())
        record_parts(run_)
        b.record["coverage"] = coverage(b, b.record["reviews"], b.head())  # each file's covering review, readable
        status, why = verdict(run_, flags)
        return build.finish(b, status, why, all_answers(run_), flags)
    except (Stop, cli.ColonyError) as e:
        return build.finish(b, BLOCKED, f"stopped: {e}", all_answers(run_), flags)
    except Exception as e:  # noqa: BLE001 - anything else still ends the record, so --status and --follow see it end
        return build.finish(b, BLOCKED, build.crashed(b, e), all_answers(run_), flags)
    finally:
        with b.lock:
            b.state["running"] = {}
            b.save()
        b.record["totals_by_role"] = by_role(b.record["sessions"])
        b.save_record()


def plan_text(run_: Run) -> str:
    """A dry run's description of a parallel build: the parts with their cards, files and checks, and each role's
    command."""
    b = run_.b
    flags = build.session_flags(b.config, "builder", build.REPORT_SCHEMA, subagent=b.size == "large")
    show = lambda cmd: shlex.join([p if len(p) < 120 else p[:60] + "…" for p in cmd])  # noqa: E731
    lines = [f"colony build {b.name} --parallel: dry run, nothing runs. Sessions run as {b.account[0]}.", "",
             "  plan     " + (f"made by code from the words in {b.plan.path}" if b.record.get("from_request")
                                 else str(b.plan.path)),
             f"  size     {b.size}: {b.record.get('size_why', '')}",
             f"  parts    {len(run_.parts)} at once: [build] parallel.parts asks {b.record.get('parts_asked')}, "
             "the plan "
             f"has {b.record.get('independent_groups')} independent group(s) of cards by the files they own, and "
             f"the cap is {b.record.get('parts_cap')} ({b.record.get('parts_cap_why')})"]
    for part in run_.parts:
        lines.append(f"  part {part.k}   {part.branch}, in {part.wt}")
        for card in part.cards:
            lines.append(f"           - {card.title}" + (f"; files {', '.join(card.files)}" if card.files else "")
                         + (f"; checks {', '.join(card.checks)}" if card.checks else ""))
    builder_cmd = batch.claude_cmd(b.config, "builder", "<read the part brief>", [b.reports], "", flags)
    lines += [f"  builder  $ {show(builder_cmd)}",
              "  review   per part, starting at its first commit: $ " + show(batch.claude_cmd(
                  b.config, "reviewer", "<read the review brief>", [b.reports], "",
                  build.session_flags(b.config, "reviewer", build.REVIEW_SCHEMA))),
              "  fixes    the part's builder session resumed; its reviewer session resumed reads the fix; "
              f"{MAX_ROUNDS} rounds at most",
              f"  draft    on a thread at the first commit: git push, one draft pull request into {b.project['base']}",
              "  merge    the parts into the branch; coverage checked per file, by content; an integration review "
              "of the paths no part review covers",
              "  ready    only when the checks pass on the pushed final head and proven reviews cover it", "",
              "--- the person's words, which every builder and reviewer reads whole", b.plan.request]
    return "\n".join(lines)


def run_parallel(config: dict, args, started: float) -> int:
    """`colony build --parallel`: make the build and its parts, then run it (run) or print its dry run, and print its
    final line, as normal mode does."""
    if getattr(args, "from_branch", None):
        # Every range here starts at the build's base, so a from-branch's own commits would reach the pull request
        # into the project's base unreviewed (REVIEW-preview.md, B1).
        raise cli.ColonyError(f"`{cli.NAME} build --parallel` builds from origin's base only: drop --from, or run "
                              "the build in normal mode")
    b = build.make(config, args, started)
    b.placement = "session"  # the parallel mode's reviewers are sessions code starts, proven from their own streams
    b.record.update(mode="parallel", placement="session", from_request=bool(getattr(args, "request", None)),
                    size_rule=f"[build] parallel.size = {build.settings(config)['parallel']['size']!r}")
    run_ = Run(b, make_parts(b))
    asked = build.settings(b.config)["parallel"]["parts"]
    most, why = part_cap(b)
    b.record.update(parts_asked=asked, parts_cap=most, parts_cap_why=why,
                    independent_groups=len(parts_of(b.plan, len(b.plan.cards))))
    if len(run_.parts) > most:  # refused, never run quietly with fewer parts than asked
        raise cli.ColonyError(f"colony build {b.name} --parallel would run {len(run_.parts)} parts at once, each a "
                              f"builder and then its reviewer, but {why}: set "
                              f"`[build] parallel = {{ parts = {most} }}` "
                              "or fewer, or raise that cap")
    b.record["parts"] = [{"part": p.k, "cards": [c.title for c in p.cards], "branch": p.branch} for p in run_.parts]
    if b.dry:
        print(plan_text(run_))
        return 0
    if why := taken(b, len(run_.parts)):
        raise cli.ColonyError(f"colony build {b.name}: {why}")
    print(f"colony build {b.name} --parallel: started, {len(run_.parts)} parts at once. This command prints one more "
          "line when it ends, ready, blocked or needs the person, usually in 3 to 5 minutes: wait for it and read "
          f"nothing in between. `colony build --status {b.name}` says where it stands, if the person asks.", flush=True)
    restore = batch.stop_on_signal(b) if threading.current_thread() is threading.main_thread() else (lambda: None)
    try:
        status = run(run_)
    finally:
        restore()
    pr = (b.record.get("pr") or {}).get("url", "")
    print(f"colony build {b.name}: {status}: {b.record['why']}." + (f" {pr}" if pr else "")
          + f"\nNext: {build.NEXT[status]}.\nRecord: {b.reports / 'record.json'}", flush=True)
    return build.EXIT[status]
