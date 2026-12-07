"""Predicting a task's time from similar past tasks: a plain function over the self-improving agent's local history
(improve.py), with no model call and no network, run in milliseconds.

- **Per step.** A task's time is predicted step by step, improve.STEPS, and its prediction is the sum of its steps.
- **Similar tasks.** A task is described by a few plain features: its tier (TINY, S, M, L), its area (the first
  folder of its first path), how many files and lines it changes, and whether it touches tests or a screen. At
  `colony take` the files come from the card's `Folders:` and `Files:` lines and the lines are unknown; at the done
  line both come from the branch's diff. The nearest `[improve] similar` (10) past tasks count, and each step's
  prediction is their median, weighted toward the recent ones (each older task weighs RECENT times the next).
- **Two numbers.** `expected` is the one learned from the history. `ideal` is what a frontier agent needs with no
  waiting: the agent-pace edit time for the tier (cycle.DEFAULT_MINUTES, the same S 1, M 3, L 10 minutes a card's
  prediction starts from) plus the similar tasks' own test run time. The gap between them, by step, is Colony's
  overhead, which the improver attacks first, so a slow history never becomes the normal.
- **No history yet.** With no similar task, `expected` is the card's own prediction line's time, which
  `colony stats --calibrate`'s medians feed, else the tier's agent pace, all of it on `edit`.
"""
from __future__ import annotations

import math
import re
import subprocess
from dataclasses import dataclass, field

TIERS = ("TINY", "S", "M", "L")
AGENT_EDIT = {"TINY": 0.25}  # minutes; S, M and L take cycle.DEFAULT_MINUTES
RECENT = 0.85  # the weight of each older similar task against the next newer one
SCREEN = re.compile(r"\.(tsx|jsx|vue|svelte|css|scss|html)$|(^|/)(screens?|pages|components)/", re.IGNORECASE)
TESTS = re.compile(r"(^|/)tests?/|(^|/)test_|_test\.|\.test\.|\.spec\.", re.IGNORECASE)


@dataclass
class Forecast:
    """A task's prediction: minutes by step, learned (`expected`) and at frontier speed (`ideal`), and how many
    similar past tasks it rests on."""

    expected: dict[str, float] = field(default_factory=dict)
    ideal: dict[str, float] = field(default_factory=dict)
    similar: int = 0

    @property
    def total(self) -> float:
        return sum(self.expected.values())

    @property
    def ideal_total(self) -> float:
        return sum(self.ideal.values())


def features(tier: str, paths: list[str], lines: int | None = None, text: str = "") -> dict:
    """A task's plain features, from its tier and the paths it touches (planned or changed), with its changed lines
    when known."""
    area = paths[0].strip("/").split("/")[0] if paths else ""
    return {"tier": tier if tier in TIERS else "S", "area": area, "files": len(paths), "lines": lines,
            "tests": any(TESTS.search(p) for p in paths),
            "screen": any(SCREEN.search(p) for p in paths) or bool(re.search(r"\bscreen\b", text, re.IGNORECASE))}


def changed(base: str, cwd=None, head: str = "HEAD") -> tuple[list[str], int] | None:
    """`head`'s changed files and lines against `base`, from `git diff --numstat`, or None when git can't tell."""
    try:
        done = subprocess.run(["git", "diff", "--numstat", f"{base}...{head}"], cwd=cwd, capture_output=True,
                              text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    paths, lines = [], 0
    for row in done.stdout.splitlines():
        added, removed, path = (row.split("\t", 2) + ["", ""])[:3]
        paths.append(path)
        lines += sum(int(n) for n in (added, removed) if n.isdigit())
    return paths, lines


def distance(a: dict, b: dict) -> float:
    """How unlike two tasks are: tiers apart count most, then a different area, files and lines on a log scale, and
    a difference in tests or screen."""
    def log(n) -> float:
        return math.log2(1 + max(0, n or 0))

    far = 2.0 * abs(TIERS.index(a.get("tier", "S")) - TIERS.index(b.get("tier", "S")))
    far += 1.0 if a.get("area") != b.get("area") else 0.0
    far += abs(log(a.get("files")) - log(b.get("files"))) / 2
    if a.get("lines") is not None and b.get("lines") is not None:
        far += abs(log(a["lines"]) - log(b["lines"])) / 4
    far += 0.5 * (bool(a.get("tests")) != bool(b.get("tests"))) + 0.5 * (bool(a.get("screen")) != bool(b.get("screen")))
    return far


def weighted_median(values: list[tuple[float, float]]) -> float:
    """The median of (value, weight) pairs: the value where half the weight lies on each side."""
    ordered = sorted(values)
    half, run = sum(w for _, w in ordered) / 2, 0.0
    for value, weight in ordered:
        run += weight
        if run >= half:
            return value
    return ordered[-1][0] if ordered else 0.0


def agent_edit(tier: str) -> float:
    from colony import cycle

    return float(AGENT_EDIT.get(tier) or cycle.DEFAULT_MINUTES.get(tier) or cycle.DEFAULT_MINUTES["S"])


def forecast(tasks: list[dict], wanted: dict, nearest: int = 10, fallback: float | None = None) -> Forecast:
    """The prediction for a task with the features `wanted`, from the finished `tasks` (oldest first, each with
    `features` and `steps`): per step, the recency-weighted median of the nearest ones. `fallback` is the card's own
    predicted minutes, for when no past task is found."""
    from colony import improve

    tier = wanted.get("tier", "S")
    past = [(distance(wanted, t.get("features") or {}), -i, t) for i, t in enumerate(tasks) if t.get("steps")]
    near = sorted(past, key=lambda found: (found[0], found[1]))[:nearest]
    near.sort(key=lambda found: found[1])  # newest first, so each older one weighs RECENT times less
    weights = [RECENT ** rank for rank in range(len(near))]
    expected = {}
    for step in improve.STEPS:
        found = [(float(t["steps"].get(step, 0.0)), w) for (_, _, t), w in zip(near, weights)]
        if found and (minutes := weighted_median(found)) > 0:
            expected[step] = round(minutes, 3)
    if not expected:
        expected = {"edit": round(fallback if fallback else agent_edit(tier), 3)}
    ideal = {"edit": agent_edit(tier)}
    if "tests" in expected:
        ideal["tests"] = expected["tests"]  # the near tests' own run time: the lock wait is a step of its own
    return Forecast(expected, ideal, len(near))


def gaps(tasks: list[dict]) -> dict[str, float]:
    """Colony's overhead by step over the given tasks: the mean of expected less ideal, largest first."""
    found: dict[str, list[float]] = {}
    for task in tasks:
        expected, ideal = task.get("expected") or {}, task.get("ideal") or {}
        for step in expected:
            found.setdefault(step, []).append(float(expected[step]) - float(ideal.get(step, 0.0)))
    means = {step: sum(v) / len(v) for step, v in found.items()}
    return dict(sorted(((s, round(m, 3)) for s, m in means.items() if m > 0), key=lambda item: -item[1]))


def step_table(tasks: list[dict]) -> list[str]:
    """`colony stats --steps`: for each finished task, newest first, each step's expected, ideal and actual time."""
    from colony import cycle, improve

    def at(minutes) -> str:
        return cycle.duration_text(float(minutes)) if minutes else "-"

    lines = ["| Card | Step | Expected | Ideal | Actual |", "| --- | --- | --- | --- | --- |"]
    for task in reversed(tasks):
        expected, ideal, actual = task.get("expected") or {}, task.get("ideal") or {}, task.get("steps") or {}
        for step in [s for s in improve.STEPS if s in expected or s in ideal or s in actual]:
            lines.append(f"| #{task.get('card')} | {step} | {at(expected.get(step))} | {at(ideal.get(step))} | "
                         f"{at(actual.get(step))} |")
        lines.append(f"| #{task.get('card')} | **total** | {at(sum(expected.values()))} | "
                     f"{at(sum(ideal.values()))} | {at(task.get('minutes'))} |")
    return lines
