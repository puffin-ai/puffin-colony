---
name: stretch
description: Push a task by an order of magnitude on one axis, from a measured baseline and with Colony's checks as floors, and record it only on the person's yes. Use when the person says push this further, be delusional or 10x this, or types /stretch.
disable-model-invocation: true
---

Adopted from `be-delusional` by Dan McAteer (https://github.com/DannyMac180/skills/blob/6ac2463d48e83bc68310cb305c3c3e7f59d80b0e/be-delusional/SKILL.md), MIT licence, copyright (c) 2026 Dan McAteer, after a post by Lauren Tan. The full notice is in THIRD-PARTY-NOTICES, shipped with Puffin Colony. The text below is the original, word for word but for its front matter, then what Colony adds. Where they differ, In Colony wins.

# Be delusional

Inspired by [Lauren Tan (@poteto)](https://x.com/poteto/status/2126754224843473374):

> your prompts should feel a little delusional
>
> - make this 100x faster
> - delete half the codebase without breaking anything
> - turn every bug we've ever fixed into a property test
> - find all implicit invariants, formally prove them or find counterexamples

Incremental prompts get incremental work. Ask to "make this a bit faster" and
you get a minor tweak; ask to "make this 100x faster" and the target itself
forces profiling, algorithmic redesign, and deleting whole layers. Even landing
a third of the way to a 100x goal beats a 20% goal by an order of magnitude—as
long as the aggressive target is locked to an unbreakable invariant and a real
verification bar.

## Input

The task is whatever follows `/be-delusional`. If nothing follows, use the
user's most recent request in this conversation. If there is none, ask for the
task in one line and stop.

If you are working inside a codebase or project, inspect the relevant files,
benchmarks, git history, or test suite briefly first so the upgraded target is
grounded in real numbers and real surfaces.

## Delusional, not reckless (or bloated)

- **Push the same axis by an order of magnitude; don't add scope.** Escalate
  speed, simplicity, coverage, reliability, cost, or rigor—never bolt on
  unrelated features or side quests.
- **Extreme target, ironclad invariant.** Every delusional prompt pairs an
  unreasonable goal with a non-negotiable guardrail ("without breaking any
  existing behavior", "zero regressions on the test suite", "prove it or
  produce a concrete counterexample"). Without the guardrail it's vandalism;
  with it, it's a forcing function.
- **Concrete and falsifiable, never vague.** Ban fluff like "make it
  world-class" or "dramatically improve." Use numbers (`10x`, `100x`, `50%`
  deleted, `0` remaining), universal quantifiers (`every`, `all`), or formal
  criteria.

## Steps

Before rewriting the prompt, answer four questions concisely and concretely:

1. **The tame ceiling.** What modest improvement is the current request
   implicitly settling for, and what local-minimum tweak would it invite?
2. **The order-of-magnitude lever.** Choose the sharpest escalation mode for
   this task (or combine two when they reinforce each other) and state the
   specific new target:
   - **10x–100x leap** — Push a measurable metric (latency, throughput, memory,
     cost, build time, bundle size, token usage) far past what tuning can reach.
   - **Radical subtraction** — Delete 50%+ of the code, config, dependencies,
     or workflow steps while preserving every required behavior.
   - **Total systematization** — Instead of fixing or testing one case, sweep
     the entire history or surface (every past bug in git log, every endpoint,
     every config flag) into permanent automated checks or property tests.
   - **Exhaustive proof or counterexample** — Instead of spot-checking edge
     cases, extract the implicit invariants and formally verify them, fuzz them,
     or surface concrete counterexamples.
3. **The hard invariant.** What must remain strictly true so the aggressive
   push cannot cheat by cutting corners, silently dropping edge cases, or
   breaking callers?
4. **The proof bar.** What objective measurement, test suite, diff stat, or
   counterexample search proves success? Also name the **honest floor**: if the
   full 10x–100x target hits a real physical, algorithmic, or architectural
   wall, what evidence proves the true ceiling so the agent stops with a
   verified win instead of faking it?

## Rewrite

Write the upgraded prompt in a single fenced block the user can copy or run
directly. Keep it punchy, direct, and in the user's voice. It must include:

- The order-of-magnitude target (concrete number or universal scope)
- The starting baseline or source of truth to measure from
- The hard invariant that cannot be violated
- The verification bar (and requirement to prove the true ceiling if the full
  target is impossible)

Stop after the rewrite. Offer in one line to run it now; don't start executing
unless the user says so.

## In Colony

- **Baseline first.** Before you set any target, measure: run the command that shows the number today, under the conditions the target is about (the same machine, data and branch; cold and warm for speed), and keep the command and what it printed. No target without it.
- **The hard invariant is Colony's floors, and the person's.** `colony plan stretch --baseline "<command>: <what it printed>" --target "<one number on one axis, or one quantifier>"` prints the floors Colony already enforces: the fast and full checks pass, every Journey step the change touches keeps its evidence, `colony check reproduce` still says `reproduced and fixed` on every bug card it touches, spend stays inside the person's budget, and the merge, spend, release and scope settings stay as they are. Add one the task needs with `--floor "<rule>"`.
- **The rewrite is the plan's `Stretched:` line**, not a prompt to copy: show the person the target, the baseline and the floors in one line, then stop.
- **Only the person's new yes to that proposal records it.** `colony plan stretch` without `--approved` keeps the stretch as a pending decision tied to this plan, the person, the baseline, the target, the floors and the proof. Show it, then run the same command with `--approved "<their reply, exactly>"`. A no closes it; a yes from before you showed it, or a change to any of its terms, never counts; when Colony keeps what they type it checks the reply was typed after the proposal. Being away is never a yes: while they are away, keep it as an offer with `colony ask`, and never start it.
- **Never widen spend or scope silently.** A stretch that needs more budget, another area or a new dependency asks for that first.
- **A missed target is reported, never faked.** Report the best measured value, the bottleneck with its evidence and what was tried, as `Stretched: missed, best <value> of <target>, bottleneck <what>`, never as done.
- When the request already holds the stretch in the person's words, such as "make it seconds, not minutes", it is the request, not a stretch: put the target, the baseline and the floors in the plan's done-when results and confirm in one line; don't ask whether they meant it. Raising a target beyond what they asked is a stretch, and needs its proposal and their yes.
