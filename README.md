# Puffin Colony

[![tests](https://github.com/puffin-ai/puffin-colony/actions/workflows/tests.yml/badge.svg)](https://github.com/puffin-ai/puffin-colony/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**A team of Claude Code agents for your repo. You say what you want. A lead plans it, helpers build it, and you get one pull request with the checks and any unresolved findings.**

![A request becomes cards, helpers build them on their own branches, the gate runs until 0 open, and one pull request comes out](docs/media/demo.gif)

<sub>Real output from Colony runs, with only the people's names changed. [How the demo was made](docs/faq.md#how-the-readme-demo-was-made).</sub>

## Real numbers

From one team's runs, Puffin Calendar's, a calendar app whose team builds Colony and runs it every day, measured on 2026-12-01. They are one team's numbers, not a benchmark, and yours will differ.

| What | Median |
| --- | --- |
| A simple question, answered by the lead | 0.4 minutes, over 85 questions |
| A small bug fix, from your message to merged | 55.6 minutes, over 36 fixes |
| A one-line fix, from your message to merged | 49.2 minutes, over 8 fixes |
| One batch's open problems, round by round | 3 → 2 → 0, on 2026-11-28, with the browser walk failing a layout the tests passed |

The fix times count Colony's minutes and leave out the time the change waited for a person to merge it, a median of 3.5 and 7.7 minutes more. Where the minutes go, step by step, and the numbers from the first batches are in the [FAQ](docs/faq.md#speed-baseline-2026-12-01).

## Quick start

You need [Claude Code](https://code.claude.com) (signed in), `git`, and the GitHub CLI [`gh`](https://cli.github.com) (signed in with `gh auth login`). Your repo must be on GitHub.

1. Add the plugin, in Claude Code:
   ```
   /plugin marketplace add puffin-ai/puffin-colony
   /plugin install puffin-colony@puffin-colony
   ```
   or from your terminal:
   ```sh
   claude plugin marketplace add puffin-ai/puffin-colony
   claude plugin install puffin-colony@puffin-colony
   ```
2. Open your repo in Claude Code.
3. Say **set up Puffin Colony**.
4. Merge the setup pull request before your first request.

A plain "hi" doesn't start setup in a repo that doesn't run Colony yet. The plugin loads in every repo you open, so only your words decide where Colony goes.

Colony asks which of 3 setups you want, then a few questions, each with a default. It opens one pull request with everything it wrote. Merge it first: helpers start their branches from your main branch, which has no Colony until that pull request is in. After that, "hi" opens your lead, and every teammate who clones the repo gets Colony with it.

Prefer to install by hand? `uv tool install git+https://github.com/puffin-ai/puffin-colony` puts `colony` on your PATH. Setup still runs inside Claude Code: open your repo there and say "set up Puffin Colony". `colony` in a plain terminal prints the setup prompt, which is written for the agent. Add `--dry-run` to any command to see its plan first. [Install](docs/install.md) covers every route, Windows, and repos that already run Colony.

## What happens

1. You say what you want, in plain words: "Add a dark mode switch, and fix the date picker on phones."
2. Your **lead**, the session you talk to, splits it into **cards** on a GitHub board. It asks you only what it can't decide, each time with a default.
3. **Helpers** build the cards at the same time, each on its own branch.
4. The **gate** runs your tests, a fresh **reviewer** that reads the change, and, for a web app, a **walker** that clicks through it in a browser. Each problem goes back to its card, for up to 3 rounds. A failing test or a failed walk blocks the pull request, and the result says what ran, what failed and what was skipped, and why.
5. You get **one pull request**. You read it and merge.

While they work, `colony dashboard` shows on one local page, at `http://127.0.0.1:7777`, which accounts and computers have room, what each lead and helper builds, what waits on you, what landed today and what is queued. It reads only what Colony already keeps, and Ctrl+C stops it. [Watch](docs/watch.md#the-dashboard) says more.

With a [journey map](docs/journeys.md), each step a person takes through your product reads verified, failing, blocked, intermittent, stale, never observed or planned, from its tests' runs on committed code. A preview of done work on your own computer says it is ready, or blocked and why, before it asks you to look. Say `colony away` when you step out, and nothing waits on you: what needs your look is saved for `colony back`.

What the agents learn stays in your repo as pages, not in a chat that ends. [Explained simply](docs/explained-simply.md) says more about each part, and [How it works](docs/how-it-works.md) goes step by step.

## Why Colony

- **A team, not one helper.** Claude Code plans, builds in parallel, checks its own work, and hands you one pull request.
- **You make the decisions, not the chores.** The lead asks only what it can't decide, with a default.
- **Quality is enforced.** A failing test always blocks, and a finding still open after the last round becomes a card.
- **Knowledge stays.** Research, specs and decisions live as pages in your repo.
- **Nothing new to run.** No servers, but the optional local dashboard. Standard-library Python on your own computer, with your own Claude account.

## Three setups

| | Hack | Solo | Startup |
| --- | --- | --- | --- |
| For | A team, for hours or a weekend | One person, a small project | A company's whole life cycle |
| Leads | One per person, as peers | One | One per person |
| Gate | The fast check, then `colony merge` | The checks and a reviewer | The checks, a reviewer and a browser walk |
| Vault, specs, research, retro | No | Off, can be turned on | Yes |

[Modes](docs/modes.md) compares them, and the [hackathon guide](docs/hackathon.md) takes a team from kickoff to the demo.

## Docs

- [Explained simply](docs/explained-simply.md), [Overview](docs/overview.md) and [How it works](docs/how-it-works.md): the system, from plain words to every step
- [Install](docs/install.md), [Modes](docs/modes.md) and the [Hackathon guide](docs/hackathon.md)
- [Commands](docs/commands.md) and [Configuration](docs/configuration.md): every command and every key
- [The cycle](docs/cycle.md), [The knowledge vault](docs/knowledge.md), [Decisions](docs/decisions.md) and [Profiles](docs/profiles.md)
- [Checks](docs/checks.md), [Safety](docs/safety.md), [Capacity](docs/capacity.md) and [Watch](docs/watch.md)
- [Starting a session](docs/boot.md), [Messages](docs/messages.md), [Presets](docs/presets.md), [Folders and worktrees](docs/folders.md), [Real-use testing](docs/testing.md) and [Releases](docs/releases.md)
- [Examples](examples/): four complete setups to copy, from a solo Next.js app to a startup with the vault
- [FAQ](docs/faq.md), with how Colony compares to other agent tools, and the [Roadmap](docs/roadmap.md)

## Develop

```sh
uv run --with pytest pytest -q tests
```

Colony is Python 3.11+ standard library only, and shells out to `git`, `gh`, `claude` and `cmux`. [CONTRIBUTING.md](CONTRIBUTING.md) says how to send a change, and [SECURITY.md](SECURITY.md) how to report a security problem.
