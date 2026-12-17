# How it works

Puffin Colony runs one loop: you ask, a lead plans, builders build, a gate checks, and you merge one pull request. Around the loop sit the knowledge vault, the tiers, the board and the learning step. This page walks through it step by step and names the command or file behind each step. [cycle.md](cycle.md) covers tiers, specs, research, the Needs issue, the board, handover, stats and retro in full.

This is Startup, the whole system. Hack and Solo turn parts of it off, and [Hack and Solo](#hack-and-solo) below says how they differ. [modes.md](modes.md) compares all three.

## The loop at a glance

```mermaid
flowchart TD
    ask["You ask the lead"] --> tier{"Which tier?"}
    tier -- "unknown" --> research["Researcher: a cited report"]
    research --> tier
    tier -- "FEATURE" --> spec["Spec agent: requirements,<br/>design and tasks, you approve"]
    spec --> cards
    tier -- "TINY or SMALL" --> cards["Builders build the cards,<br/>one branch each"]
    cards --> gate{{"Gate: checks, a fresh reviewer,<br/>a browser walk"}}
    gate -- "open problems" --> fix["Each card's own builder fixes it"]
    fix --> gate
    gate -- "0 open" --> pr["One PR for you to merge"]
    pr --> retro["Retro: each lesson becomes<br/>a rule and a check"]
```

**What you do:** talk to the lead in plain words, answer what it can't decide, and merge. Setup also adds:

- **A knowledge vault**, `knowledge/`, of typed pages with `[[links]]` that Obsidian reads, and the repo's own docs checks run by `colony check-docs`. See [knowledge.md](knowledge.md).
- **Rules in three levels**, from a short core in every session to full rules on demand, from the `lean` or `puffin` preset or your own. See [presets.md](presets.md).
- **A board and a Needs issue.** Cards live on a GitHub Project, and the decisions only you make go to `Needs <you>`, each with a default. See [cycle.md](cycle.md).
- **Guards.** A wait guard, hooks that tell the lead when a builder is stuck, and a ledger that fails when lint suppressions grow. Colony never pushes to your base branch, except `colony merge` in Hack, and its merge guard keeps every agent from merging into a branch you haven't allowed. Its kill guard refuses a kill by name or pattern, and after a crash `colony crash-report` says what stopped and why, and `colony resume` reopens it. See [safety.md](safety.md).
- **Messages.** Agents talk in one-line issue comments: on the card, on the coordination issue between leads, or on your Needs issue. See [messages.md](messages.md).

## The pieces

| Piece | What it is |
| --- | --- |
| **You** | The person. You talk to your lead, answer what it can't decide, and merge. |
| **The lead** | One interactive Claude Code session per person. It picks tiers, plans, hands out work, merges, and runs the gate. |
| **Builders** | Interactive Claude Code sessions, each with a name such as `builder-2`. Each builds one card at a time on its own branch. |
| **The spec agent and the researcher** | Sessions the lead opens with `colony spec` for a FEATURE and `colony research` for an unknown. They write pages in the vault, not code. |
| **Cards** | GitHub issues titled `<builder>: <what>`, each with up to 3 done-when results, the folders it touches, and a prediction. |
| **The board** | A GitHub Project that shows each card's Status, Lead, Helper, Size and Last update, and no other field. `colony tidy` keeps it short. |
| **Lines** | One-sentence issue comments, `for <name>: … (from <name>)`, that the agents use to talk. See [messages.md](messages.md). |
| **Your Needs issue** | `Needs <you>`, where the lead posts each decision only you make, with its default. |
| **The gate** | `colony batch`. It runs the fast checks of the areas a round touches, a fresh reviewer and a browser walk, and sends each card's findings back to the builder that owns it, round by round, until 0 problems are open. |
| **The PR** | One pull request per batch, into your base branch, for you to merge, or landed on green by the batch itself when `[safety] merge_into` allows its base. |
| **The vault** | `knowledge/`, the typed pages that hold what the team decided, built and found out. See [knowledge.md](knowledge.md). |

Everything Colony writes into your repo lives in `.colony/` at its root, apart from the vault and the Claude Code files it merges into. Every command finds that root with `git rev-parse --show-toplevel`, so you can run it from any folder in the clone. Outside a clone, it runs in a repo it remembers: see [commands.md](commands.md#any-folder).

## 1. Install

```sh
uv tool install git+https://github.com/puffin-ai/puffin-colony
```

Colony needs Python 3.11 or later, `git`, `gh` and `claude`. It uses `cmux` when it is on your PATH. It has no Python dependencies of its own.

## 2. Setup, the first time

Run `colony` in a repo that has no `.colony/colony.toml`. It starts an interactive Claude Code session in this terminal, whose first message is the setup prompt from the installed package.

**It reads, without asking:**
- the stack, from `package.json`, `pyproject.toml`, `go.mod`, `Cargo.toml`, `Gemfile`, `pom.xml` or whatever is there, and the app folders;
- the test, lint, typecheck, build and install commands, from those files, a Makefile and `.github/workflows/`. From them it picks a fast check, which a builder runs after each change, and a full check, which runs everything CI runs;
- generated files and the command that rebuilds them;
- the repo's `owner/name` and default branch, with `gh repo view`;
- every `CLAUDE.md` and `AGENTS.md`, whose rules stay;
- any docs folder, such as `docs/`, `wiki/` or a folder of decision records;
- whether your `gh` login has the project scope the board needs, from the scopes line of `gh auth status`;
- the Claude Code settings folders on this computer (`~/.claude` and any `~/.claude-*`), by name only, never their contents;
- your name, from `git config user.name`.

**It asks the mode first:** `hack`, `solo` or `startup`. The rest of this step is Startup's setup. Hack asks about the team, owners and the demo instead, and Solo asks only the base branch and the rules; see [modes.md](modes.md).

**Then it asks at most 5 questions,** in one message, each with a default:
1. Who is on the team, and which Claude accounts (settings folders) does each one use?
2. Which branch do PRs go to?
3. Which rules: `lean`, `puffin` or `own`?
4. Any spend limit on model calls inside the app's own evals? Default $0.
5. Anything agents must never do here?

Then it shows one yes-or-no list, each item with its default: the MCPs, the role and starter skills, the knowledge vault (at `knowledge/`, or your docs folder adopted in place), the hooks, the board, and the lines that load the core from `CLAUDE.md`.

**It writes:**

| File | What it holds |
| --- | --- |
| `.colony/colony.toml` | Your settings. See [configuration.md](configuration.md). |
| `.colony/core.md`, `<app>/AGENTS.md`, `.colony/rules/*.md` | The chosen preset in three levels: the core, each app's essentials, and the full rules. See [presets.md](presets.md). |
| `.colony/rules/project.md` | Your answers to question 5, as must-not lines. |
| `.colony/playbook.md` | The cycle the lead, the builders, the spec agent and the researcher follow, with your branch and commands filled in. |
| `.colony/prompts/spec.md`, `.colony/prompts/researcher.md` | The briefs the lead gives the spec agent and the researcher. |
| `knowledge/` | The vault: its folders and readmes, the 29 page types in `.types/`, and the decision log. See [knowledge.md](knowledge.md). |
| `.colony/hooks/wait_guard.py`, `.claude/settings.json` | The wait guard and the two posting hooks, merged in with yours. See [safety.md](safety.md#hooks). |
| `.colony/suppressions.json` | Today's count of lint and type suppressions per file, which may only shrink. |
| `.mcp.json`, `.claude/skills/` | The MCPs and skills you accept: Playwright for the walk, Context7 for library docs, the role skills and the starter skills. |
| `.claude/rules/` | Links to the knowledge rules, so each loads when an agent opens a matching file. |
| `CLAUDE.md` | After a yes, an `@.colony/core.md` import at the top and one line that points to the playbook. With only `AGENTS.md`, the lines go there. |

It also makes the board with `colony board init`, after a yes, and puts its link in the PR.

**It opens a PR.** It commits only those files on a `colony/setup` branch, with the message `chore: set up Puffin Colony`, pushes that branch, and opens a PR into your base branch. It never pushes to the base branch.

Merge the PR, pull, and run `colony` again. `colony --dry-run` shows the setup plan and runs nothing.

## 3. Your lead opens

After setup, `colony` opens your lead.

1. **It works out who you are:** `--person`, else `$COLONY_PERSON`, else the one person `colony.toml` names, else the person whose name matches your git user.
2. **It picks your account.** `--account <name>` names one. Otherwise it takes your `[people.<you>] accounts` in order, skips any out of 5-hour or weekly room, and puts the one with the most weekly room left for each hour until its weekly reset first, so usage about to expire gets spent. Accounts with no reading come next, and `last_resort` accounts only when nothing else has room. It prints why, such as `admin: weekly resets in 20 h, 30% left, 1.5% an hour to use until then`. `[pool]` can change the order and the switch points, and keep accounts free; see [capacity.md](capacity.md).
3. **It sets the session's environment:** `COLONY_SESSION=lead`, `COLONY_PERSON`, `CLAUDE_CONFIG_DIR` (left unset for `~/.claude`, since Claude Code ties a login to that value), the retry watchdog settings, and `CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000`.
4. **It starts Claude Code:**
   ```sh
   claude --remote-control <project>-lead --model <lead model> --effort <lead effort> \
     --permission-mode auto "Run \`colony\` and do what it prints, then run \`colony playbook lead\` …"
   ```
   Remote Control lets you follow the session from the Claude apps under that title.
5. **It opens where it can.** It uses a new cmux workspace when cmux takes its commands (inside cmux). There, the workspace runs the session's launch command from a file, `~/.colony/<project>/launch/<session>.sh`, because a typed line stops at 1,024 bytes on macOS and a lead's prompt runs longer. It uses this terminal when you run it at one, or when you pass `--here`. Otherwise, as when a lead opens builders from inside its own session, it starts a background Claude session under Remote Control. You follow that session in the Claude app, or with `claude attach <id>`.

The lead starts with the startup routine's briefing, which comes by itself: its orders and mode, the last handover, the project summary, the live leads, the open pull requests and cards, the decisions that wait on you, and the room for helpers. It resumes the plan or the handover without asking, or asks you one question. Before each plan it studies the project's own source of truth for what the product is, such as the knowledge vault, and checks every product claim in a lead's brief against it. See [boot.md](boot.md).

`colony --dry-run` prints the command line and the env names, never their values, and runs nothing.

## 4. The lead sizes the request

You tell the lead what you want. It picks a tier before it writes a card:

- **TINY** and **SMALL** go straight to cards.
- **FEATURE** goes to the spec agent, which the lead opens with `colony spec "<feature>"`. It writes the requirements, design and tasks in the vault, and you approve the requirements on your Needs issue before any card is cut.
- **An unknown** goes to the researcher first, which the lead opens with `colony research "<question>"`. Its report ends with every finding as a rule, a check, or a decision for you.

The details are in [cycle.md](cycle.md#tiers).

## 5. The lead writes cards

```sh
colony card new "builder-2: dark mode switch in settings" \
  --body "<task, done-when list, folders, and predicted: S, 45 s>" --size S
```

That opens the issue and puts it on the board as To do, with the lead and the size. A card is an issue only when its work starts this week: an idea for later is one line, `colony idea "<the idea>"`, in the future-work register. `colony card new` refuses past 10 open cards per lead, and refuses a duplicate of an open card. Each card has up to 3 done-when results, the folders it touches, and a prediction line that `colony stats` compares with the actual time later. Cards that touch the same folders go to the same builder, which keeps conflicts down. When the lead knows the files, it names them on a `Files:` line, because finding code is a large part of a small change. `colony card new` names each open card that plans to touch the same folders or files, and a card can wait for others with `--waits-for`, so it starts once they land ([cycle.md](cycle.md#cards-that-wait-for-others)).

## 6. Builders build

**The lead opens builders as cards need them.** Up to `max_builders` (default 4) run on this machine, fewer while it is busy, and at most `[pool] max_busy` (3) on one account; `colony helpers <n> --open` opens them in waves ([capacity.md](capacity.md#helpers-in-waves)):

```sh
colony open builder-2
```

`colony open` uses cmux when it can, and otherwise starts the builder as a background session you can follow in the Claude app. For more builders than one machine should run, the lead looks at `colony who` for a computer whose account has room, and asks you to run `colony join` there. It takes the next free builder name, and joins your one live lead, or asks once which one. On first use there, `join` says what is missing: a clone of the repo, the `claude` login for the account it picked, or `gh auth`.

A builder's name is lowercase letters, digits, dots and dashes, such as `builder-2`, and it can't be `lead`. Each builder starts with:

```text
Run `colony playbook builder`, your part of .colony/playbook.md. You are builder-2. Start the wait. Before you change anything on a card, study its files and the pages that decide them. A bug card starts with the diagnosing-bugs skill: reproduce the bug before you edit.
```

**The lead hands out a card** with `colony post 41 builder-2 "start: this card"`, and sets the card's Status and Helper on the board.

**Each builder then:**
1. keeps `colony wait` running in the background all session;
2. stamps the card's Last update on the board, `colony board set 41 Last_update=now`, at the start and after each commit: progress goes there, never in a line;
3. makes the change in its own worktree and branch, `<worktrees>/<project>-builder-2-<card>` on `builder-2/<card>`, cut from `origin/<base>`, with the command `colony take` prints; `<worktrees>` is `.worktrees` inside the repo by default ([folders.md](folders.md#worktrees));
4. runs the fast check and fixes what it reports;
5. writes a test for a bug fix or new logic (a style change needs none), and checks touch or layout work in a browser at phone width, 390×844;
6. updates the living spec and wiki pages the change makes stale, in the same commit;
7. commits, pushes its branch, and posts `colony post 41 lead "done, builder-2/41 pushed, <the fast check's last line>"`;
8. takes the next card at once.

Builders run at medium effort by default, write no reports, and ask no person anything. When unsure, a builder sends the lead a question with its own default, `question: <the question>? I'm going with <default>`, and keeps building on that default.

## 7. The lead merges each done card

When a `done` line arrives, the lead runs `colony tier --head origin/<branch>`. When the branch prints a higher tier than its card, it raises the card's Tier. Then it sets the card to In review and merges that branch into the batch so far, so a conflict shows now and not at the end:

```sh
colony worktree add next-<batch> origin/<base> --detach    # first card of a batch
git fetch origin && git -C "$(colony worktree path next-<batch>)" merge --no-ff --no-edit origin/<branch>
```

`<batch>` is today's date, such as `2026-11-05`, with `-2` for a second batch that day. On a conflict, the lead aborts the merge and asks the builder to merge the other branch into its own, resolve it, push, and post `done` again.

## 8. The gate loop

Once a card is done, or when you ask, the lead runs the gate in the background, with every card done by then (most batches hold one card):

```sh
colony batch --name 2026-11-05 --card 41=builder-2/41 --card 42=builder-3/42 --card 44=builder-2/44
```

`colony status --name 2026-11-05` shows the round, the open count, the walk, the steps running now, and the minutes so far. `colony batch --dry-run …` prints every branch, command and round-1 prompt, and runs nothing.

### Assemble

1. It fetches `origin` and finds each card's branch, locally or on `origin`.
2. It makes the batch branch `<project>/batch-<name>` in its own worktree under `worktrees`, from `origin/<base>` (or `--from <branch>`).
3. It merges each card with `--no-ff`. A conflict only in `generated` files takes the card's side and runs `regen`. Any other conflict stops the batch.
4. It runs `install` in the new worktree.

### Each round

Three things run in parallel:

- **The checks.** The fast check, `fast_check`, runs in the background, with `colony suppressions` among them, and the whole suites are left to CI and to release time. `[gate] check = "full"` runs the full `checks` instead. With `[checks] areas`, a round runs only the areas its change touched: Colony maps each changed path to its areas and fills `{areas}` in the command with their names, or with `[checks] all` when every area runs. A path no area names runs its own tests through `[checks] related` when a test names it, and otherwise every area's check, so it is never left unchecked. A change only under `[checks] skip` runs none, so the round skips the checks. After a fix round, the next round runs the areas that failed plus the areas the fixes touched. A failing test whose every failure reason names a timeout or a time limit runs once more by itself with `[checks] rerun`, and counts only when it fails again; a failing test with no reason never reruns. A type checker starved for time under load can report errors on code no card touched, so checks whose only failures are type errors, such as pyright's `path:9:24 - error:`, in files the batch does not change run once more when the computer is at or past its load limit, `[machine] busy_load` a core. The second run's result counts, and `checks-<round>.md` names the files and the load. An error in a file the batch changes, a failed test or any other failure beside them never reruns. The checks then pass only when nothing else in the output failed: no other failed step, no test runner `ERROR` line, and no sign such as make's `*** [lint] Error 1` or a compiler's `error:` outside the failing tests' own lines. Before a round's checks, when the base changed one of the check scripts, `[checks] scripts`, since the batch's merge base, the batch merges `origin/<base>` first, so it never runs a stale copy of the script, and the round's review and check plan still cover only the batch's own change; `state.json` keeps each such merge under `base_merges`. When the checks still fail, the same command runs once on the batch's start commit alone, its merge base with the base after any such merge, without the cards, in a worktree of its own that goes away after. A failure that shows there too isn't the cards' doing, so no fixer gets it, and `checks-<round>.md` says so. When it is the only failure left, the batch stops and says to fix the base, or the checks' setup, such as a database that is down. In the related scope, a round runs the tests for its change and the guard tests instead of the whole suite, and `colony batch --full` runs the full suite. A pass on the same code is reused from the ledger, the first failing line shows in `colony status` the moment it streams, and `[checks] caps` stops a round that runs too long. See [checks.md](checks.md).
- **A fresh reviewer.** A new headless session reads the round's diff and checks it against the rubric and the rules, the core and the essentials among them. It reads the places on the risk list first, which `colony batch` takes from `colony tier` at the round's head. It must try to refute each finding before it reports it. Its report starts with `open: N`, the confirmed problems still open, and lists each one as `open: path:line — what is wrong — the rule it breaks — the smallest fix`, or `open: #<card> — …` for a finding with no file, such as a missing reproduction; `colony batch` also reads the forms earlier reviewers wrote, such as `… — fixed.` after the finding. When the findings it can place fall short of `N`, it keeps every other line, by the card it names or for the lead, who gets them in one line, and records the gap; a finding carried from an earlier round goes back to the card that round sent it to. A docstring, comment or living-spec line the batch's change made untrue is a docs note, listed under `## Docs notes` and left out of `N`, so wording alone never starts a fix round; the fixers of a round with counted findings fix the notes too, and the pull request lists the last review's notes under its own `## Docs notes` heading. A note that is only style is left out. Each finding's smallest fix keeps the card's text; a finding whose only fix would go against the card starts `question for the lead:`, and its fixer changes no code for it. When the report's item lines add up to more than `N`, `colony batch` takes their sum as the open count. From round 2, it reviews only that round's diff and marks each earlier finding `fixed:` or `open:`. It starts beside the checks, with no wait, and its prompt says their log may still be running, so it writes no section on them and counts no test as unrun or failing from the log. Once both are done, in either order, `colony batch` appends the round's checks line, the command and its pass or fail result with the counts, to `review-<round>.md` under its own `## Checks` heading, after it has read the report's open count and findings.
- **A browser walk.** A headless walker starts your stack from a second worktree and walks each card's flows at desktop 1280×800 and phone 390×844, with touch input on the phone, in light and dark. It walks only the screens the round's changed files feed, as `[walk] screens` maps them, and traces any other changed screen file to its screens itself. It drives the browser `[walk] browser` names: the Playwright MCP, or the `agent-browser` CLI, which runs with no MCP server loaded. Its report starts with `walk: pass` or `walk: fail`. With `[gate] taste`, the walker also takes a desktop and a phone screenshot of each changed screen, and scores each against the project's taste rubric, one line per item. Any miss fails the walk like a blocker ([configuration.md](configuration.md#writing-a-taste-rubric)). The batch pushes those screenshots to a branch of their own, `shots/<tag>/batch-<name>`, in the way `colony image` saves an image, and never to the batch branch, so no image reaches your base's history. `colony release` shows them to you from there ([releases.md](releases.md#the-screens-it-ships)). A round skips the walk when it changes none of the `walk_paths`, the user-facing files, unless the last walk failed. Each round that skips it names the rule that did, in `result.md` beside the round and in the pull request's round table: `walk-paths` (the change touches none of `walk_paths`), `no-screen-file` (a walk passed, and the change touches no screen file under them), `walk-off` (`[gate] walk = false`), `fast` or `tiny` (`colony batch --fast` or `--tiny`), `later` (the person's screen checks are later) or `once` (they are once, and a round walked already), so a count of skipped walks needs no `state.json`.

`minutes.md` holds one `HH:MM step minutes [$cost]` line for each step a batch ran: `assemble`, `review-r<n>`, `walk-r<n>`, `fix-r<n>-<card>`, `checks-r<n>`, `start-checks-r<n>`, `rerun-r<n>` and `paid-checks-r<n>`. When a round's checks wait for a slot, here or on a host, `checks-queue-r<n>` holds the minutes they waited and `checks-r<n>` the minutes they ran, timed from when the slot freed, so the two add up to the round's wall time; a round that finds a slot free writes no queue line. The minutes table sums each kind of step, the name before its round.

It also records what each skip saved, as `saved` lines that the minutes table sums below its total: a skipped check run saves `[checks] minutes` (else the batch's own run of every area), a run of some areas saves that less its own minutes, and a skipped or narrowed walk saves `[walk] minutes` and `cost` the same way.

Every agent streams its events, and Colony watches the stream. When an agent's account hits its rate limit, Colony stops it and runs the step again on the person's next account with room, the same pick a session makes. A limit is a 429 `rate_limit_error` that Claude Code keeps retrying for `RATE_LIMIT_GRACE` seconds (5 minutes), so a short burst on a shared account rides it out, or a message that gives up on it at once: one Claude Code marks `"error": "rate_limit"`, or a subscription's "You've hit your limit · resets 3pm". The switch doesn't count as one of the step's two tries, and the PR body lists it. An agent that prints nothing for 20 minutes is stopped as failed. Each agent, check and rerun runs in its own process group, and on Windows in a job object that holds every process it starts, even one whose parent has ended, so Ctrl-C (or SIGTERM, or Ctrl-Break on Windows) reaches the batch alone, and the batch stops every one of them before it exits. It stops within half a second, not once the agent it waits on ends: on Windows, where a wait doesn't take Ctrl-C, it waits on its agents and checks in half-second steps. Once the stop has begun, the batch starts nothing new, not even the second try of an agent the stop just ended, so no process it started outlives it.

**A round passes** when the checks pass, the reviewer reports `open: 0`, and the walk passed or was skipped.

### Fix

A card's done line holds only once the cards pass the checks together. So when round 1's checks fail with every card merged, or the checks of the first round of a resumed batch, no fixer runs: the batch stops and names each failing line with the card that last changed its file, or every card when no card changed it, and each card goes back to its builder. Its builder fixes it on the card's branch with the other cards merged in, and `colony batch --resume` goes on. A failure the start commit shows alone never goes back.

Otherwise every finding becomes a fix item: each review finding, each failed walk flow, and each failing test the check output names. Each item goes to the card whose branch last changed its file. By default, `[gate] fixes = "owner"`, a card's items go back to the builder that owns it, the `<builder>` of its branch `<builder>/<n>`, while that builder is live: a `start:` line from the lead with the items attached. Each such request has an id, `fix-<batch>-r<round>-<card>-<builder>-<commit>`, kept in the batch's `state.json` with the commit of the card's branch the findings were raised on. The builder fixes them with its whole context, pushes and posts done again naming that id, and the round, which looks for that done line every 15 seconds, and within a second of any GitHub write from this computer, as the done line is, nudges a builder whose wait isn't running on this computer, and waits up to `[gate] owner_fix_minutes` (45), merges its branch once a done line from that builder names that id and the branch has a new commit; a done line without the id, from another builder or for an older request, never ends the wait, and one with no new commit counts as a retry while the wait goes on. `minutes.md` gets `owner-r<round>-<card>`, the whole interval, which `colony measure` counts as rework exactly as a fixer's, and inside it `owner-wait` (to the first new commit), `owner-work` (from it), `owner-retry` and `owner-fallback` lines; one builder's fix and another's run in parallel. On a public repo, where the items would be public on the card, with the builder gone, or with no done line in time, the card gets a fixer instead, as every card does under `fixes = "fixers"`; when a builder had the request, `result.md` and the pull request list the move under "Findings moved from a builder to a fixer", and the builder gets a line on the card saying its done line no longer counts. The fixer works on a fix branch of its own cut from the batch, never on the builder's branch, so two sessions never edit one branch. Each card with items for fixers gets one fixer, and the fixers run in parallel. They make their worktrees one at a time, though: git fails a `git worktree add` that reads the folder of a worktree another add is still making. Each fixer:

- works on its own branch, `<project>/fix-<batch>-<card>-r<round>`, cut from the batch head. When a removed run of the same batch left fix branches, the batch deletes them and their worktrees as it starts, and says so in one line, because git refuses to cut a branch that already exists. `colony tidy` deletes a removed batch's leftover fix branches too;
- fixes the code, adds a test that fails without the fix, and commits. It changes code only for the findings the review counted, names an uncounted note in its final reply as a possible card for the lead, and changes no code for a `question for the lead:` finding. With the walk on, it leaves the screens to the next round's walk and starts no stack or browser, unless your screen checks are `once` and a round has walked already, since no later round walks then;
- runs only the fast check, in the foreground, whatever the gate runs, since the next round checks the whole change. It names its findings' check areas and every area the change in its worktree touches against the batch base, since a repo's fast check can refuse a run that leaves out an area the change touches;
- commits each fix the check needs, and does not push.

Colony then runs that check itself on the fixer's commits, unless they touch no check area, with the round's cap, into `fix-check-r<round>-<card>.log`. A fix that fails it goes straight back to its fixer with the failing lines, once. When it still fails, the fix is held: it does not merge, its findings stay open, and the pull request names it under "Fixes held back" with its log.

The fix branches merge back into the batch, and the next round starts. A fix that changes a check `[gate] stop_cases` names, such as a safety check's pattern, list or threshold, is held to that check's stop cases, not only to the finding it answers: before it merges, its stop-case tests run, as they stood before the fix, against the fixed check. When one fails, or the run passes the round's cap, the fix is held: it does not merge, its findings stay open, and the batch's `result.md` and pull request name it with its log. The reviewer of a round whose diff changes such a check gets the check's stop cases in its brief, and counts a change that lets one through as open. A fixer with no output and no new commit for 5 minutes is stopped; each new commit counts as work, so the 5 minutes start again, and so does a command the fixer started and still waits on, in the foreground or the background, until the 20-minute stall. A stopped fixer's uncommitted edits are committed on its fix branch, never dropped with its worktree. A stopped fixer with commits, such as one that committed and then waited on a background check, has them merged, and the next round reviews them. One that made none starts again at once, once, in the same worktree with its edits, and the round's record names it. Stopped again with nothing to keep, it merges nothing: the round goes on with its findings still open. The batch's `result.md` and pull request name each stopped fixer, and each finding it left open.

### Stop rules

A batch stops, and doesn't open a PR, when:
- the checks fail the same way in two rounds in a row;
- a fixer commits nothing, once every other fixer's commits in that round have merged, so `--resume` goes on with them;
- a merge conflicts outside the generated files;
- the checks still fail in the last round;
- the walk still fails in the last round, until the person overrides it: `colony walked <batch> pass`, then `colony batch --resume` with the same name and cards, opens the PR with no new round when the cards have not changed;
- an agent fails twice, or leaves no valid report twice.

A batch runs at most 3 rounds, fewer when `max_rounds` says so. When the last round passes its checks and its walk with review findings still open, each finding becomes a card of its own, and the PR opens listing them. A failing check or a failing walk still stops the batch.

When an agent's account hits its rate limit and none of the person's other accounts has room, the batch stops, naming the account.

On a stop, it commits its reports to the batch branch and prints `stopped: <why>`. The lead turns the cause into a card for the builder who owns it. Once the fix is pushed, `colony batch --resume` with the same name and cards goes on with the same batch in its own worktree: it keeps every round it recorded, merges what the cards' branches gained since, and starts the next round, which checks, reviews and walks only those commits and what failed before, never the whole batch again. A batch that stops, on a stop rule, Ctrl-C, SIGTERM or Ctrl-Break, leaves no step marked running in its `state.json`, and `colony stop` clears the running steps of any batch whose process has ended.

## 9. The pull request

When a round passes, or the last round leaves only review findings, the batch:

1. writes the PR body to `pr.md` and commits the round reports, with `result: done` in `result.md` only when no finding is left open, and `result: <n> findings open` when the last round left some as cards. Other tools read that first line, so it keeps its form, and a stopped batch's says `result: stopped: <why>`. Beneath it, one line each, `result.md` says whether the batch finished or stopped and why, the last checks that ran with their result, command and commit, whether the review ran and what it counted open, with its docs notes, the walk's result and the screens and journey steps it covered, or the rule and reason that skipped it, what is still open and the cards it became, and `production: not verified by this batch`, since no step of a batch reaches production;
2. pushes the batch branch, and only that branch;
3. opens a PR into your base branch, titled `<project>: batch <name> (#41, #42, #44)`;
4. lands it on green, with no go line from a lead, when `[safety] merge_into` names a branch. The merge guard's own check of its `gh pr merge` must pass first: `merge_into` on the default branch must allow the base, and no freeze may stand in the way; an open bundle only gets a comment naming the batch. GitHub's branch rules then decide. A merge they refuse for now, such as one that waits on required checks, is queued with `--auto`. A batch whose last round left findings open never lands. The batch says on the coordination issue whether it landed, and why it didn't. With `merge_into` empty, the default, the PR waits for you.

The PR body starts with the same first line and facts as `result.md`, then holds the cards, the findings the last round left open as new cards, open problems by round (such as `7 → 4 → 1 → 0`), a table of each round's open count, walk and checks, the check commands and their result lines, the paid checks, any account switches, any test files the batch deletes, a minutes table that sums each kind of step's runs, minutes and priced use and what the skips saved, and a card stats table of each card's predicted and actual minutes and tokens.

The PR body keeps the two money figures apart. Priced use, in the minutes table, is each agent's model use at API prices, as Claude Code reports it. A line under the table names the accounts the batch ran on and says whether that is money spent: on a subscription seat it isn't, on an account billed at API prices it is, and when Colony can't read the billing it says priced use is money spent only on an API-billed account. The Paid checks section counts only the `[gate] paid_checks` runs, the checks that cost money, each with the dollars it spent against its ceiling. With none, it says no check that costs money ran.

The lead removes `<worktrees>/<project>-next-<batch>`, tells you the link, and keeps the other cards moving.

## 10. The batch teaches

After each batch, the lead runs two commands in the background:

- **`colony stats --card 41=builder-2/41 …`** prints the card stats table again: each card's predicted and actual minutes and tokens, read from its lines and its builder's transcripts. The lead uses it to predict the next cards better.
- **`colony retro --name 2026-11-05`** runs one agent on the batch's reports. Each lesson becomes a rule line plus a check, or a decision for you, in one PR. A note alone is never enough.

See [cycle.md](cycle.md#stats) for both.

## 11. You merge

The merge is yours. In Startup and Solo, Colony never merges into your base branch, and never pushes to it. When you merge, the lead sets the cards to Done. Hack is the one exception, below.

## Hack and Solo

### Hack

1. **Setup** asks the team's logins and names, who owns which folders, the base branch (default `main`), whether agents may merge after the fast check (default yes), and the demo time. It writes the owner table into `AGENTS.md` and a hack core of about 300 words as the rules. It opens the issue `Board: <project>`, pins it, and writes its number to `[messages] board`. It copies the board script to `tools/board`.
2. **Each person runs `colony`** on their own machine and gets a lead named `<login>-main-lead`. The leads are peers, and each may open builders. The lead and its builders follow the playbook's Hack section, which has no cards: the lead hands out tasks as lines on the board, and each builder lands its own branch with `colony merge`.
3. **Every line goes to the board,** not to cards. A post starts with `[<name>'s <agent>]`, such as `[Ana's Claude]`, and `colony post` adds the prefix. A post is addressed to a session when it starts with `for <name>:`, contains `@<login>` for the session's person, or contains `@all`. A post for a person goes to their lead.
4. **Posts reach the agent between prompts.** `colony wait` keeps the lines addressed to this session that it hasn't printed under `unread` in `~/.colony/<project>/<session>.json`. When you send a prompt, the prompt hook prints them, empties `unread`, and makes no network call. When `colony wait` isn't running, the hook makes one ETag-cached `gh api` call, at most once per 30 seconds. It gives that call a few seconds at most, and when GitHub didn't answer in time, or the lines are over a minute old, it says so in one line instead of holding up your prompt.
5. **The gate is the fast check.** `colony merge <branch>` fetches, merges the branch into the base locally, and runs the fast check. It pushes the base only when the check passes and `[gate] merge_after_fast_check = true`. Otherwise it opens a PR. It never force-pushes. Before the demo, `colony batch --review --name <n>`, with no `--card`, has one fresh reviewer read the demo build, `origin/<base>` as it stands, and posts the open count and the report's link on the board.

Codex and other agents take part through `tools/board`. The step-by-step guide is [hackathon.md](hackathon.md).

### Solo

Solo is one lead with cards and builders, as above, and a gate of the checks and a reviewer. The browser walk is optional. The knowledge vault, specs, research, the card board and the retro are off until you turn them on. The prompt hook shows the lead new lines when you send a prompt.

## Where things live

| Where | What |
| --- | --- |
| `.colony/colony.toml`, `.colony/core.md`, `.colony/rules/`, `.colony/playbook.md`, `.colony/prompts/` | Your settings, rules, playbook and briefs, committed by setup |
| `<app>/AGENTS.md` | Each app's essentials |
| `knowledge/` | The vault, its page types in `.types/`, and the decision log `decisions.md` |
| `.colony/suppressions.json`, `.colony/hooks/` | The suppressions record and the wait guard |
| `.claude/settings.json`, `.claude/skills/`, `.claude/rules/`, `.mcp.json` | The hooks, skills, rule links and MCPs, merged with yours |
| `.colony/reports/<batch>/` | Each batch's reports: `review-N.md`, `walk-N.md`, `checks-N.md`, `minutes.md`, `result.md`, `pr.md`, and `retro.md`. Only the `.md` files are committed. `checks-N.md` holds the round's command and its last line, the commit and tree it ran on, the computer that ran it and its minutes, the runner's count line, such as `412 passed, 3 skipped`, when that is not the last line, and where its log stays, since no log is committed. |
| `<worktrees>/<project>-batch-<batch>` | The batch worktree, where the checks run |
| `<worktrees>/<project>-batch-<batch>-walk` | The walker's worktree, detached at each round's head |
| `<worktrees>/<project>-fix-<batch>-<card>-r<round>` | A fixer's worktree, removed after its merge |
| `<worktrees>/<project>-retro-<batch>` | The retro agent's worktree |
| `<worktrees>/<project>-merge` | Colony's merge worktree, kept warm between merges |
| `<worktrees>/<project>-<builder>-<card>` | A builder's worktree, made by the command `colony take` prints, never beside the clone |
| `<worktrees>/<project>-next-<batch>` | The lead's early-merge worktree |
| `tools/board` | Hack only: the board script for Codex and other agents |
| `~/.colony/<project>/<session>.json` | Each session's wait state: its read time, ETag and lines already seen, the lead's stale-card record, and `unread`, the lines the prompt hook prints next |
| `.colony/colony.local.toml` | This computer's own settings over `.colony/colony.toml`, which git never tracks. See [configuration.md](configuration.md#layers) |
| `.git/colony/leads.json` | The clone's lead registry: each lead's folders, the rest of the repo's owner, loans, borrows and asks, which every worktree of the clone reads. See [folders.md](folders.md) |
| `.colony/team.toml`, `~/.config/colony/profile.toml` | The team's standing orders, committed, and your own, never committed. See [profiles.md](profiles.md) |
| `~/.colony/<project>/waits/<pid>.json` | Each running `colony wait`: its session, and whether it follows. `colony waits` reads them |
| `~/.colony/<project>/names.json` | The session names the waits learned from GitHub, which `colony post` and `colony say` check a recipient against |
| `~/.colony/<project>/<session>-delivered.json`, `<session>-acked.json` | The lines shown to a session, and its last `colony ack`, for redelivery after a compaction or restart |
| `~/.colony/<project>/<lead>-starts.json` | The lead's start lines that wait for an acknowledgement |
| `~/.colony/<project>/<session>-shown.json` | A helper's start lines shown to its session and not yet acted on |
| `~/.colony/<project>/sessions/<name>.json` | The session ledger: each session's Claude Code id, start folder, account and last sign of life, which `colony crash-report` and `colony resume` read |
| `~/.colony/<project>/tasks/<pid>.json` | A long background command while it runs, such as `colony wait`; one left behind stopped from outside |
| `~/.colony/<project>/summary.json`, `<session>-seen.json` | The project summary, and the commit each session last started on. See [boot.md](boot.md) |
| `~/.colony/<project>/<session>-handover.json` | Each session's automatic handover, readable by you alone |
| `~/.colony/<project>/plan-<lead>.json`, `<lead>-helper-orders.json` | A lead's plan for its request, and the orders it passes its helpers |
| `~/.colony/<project>/decisions.json`, `spend.json`, `approvals.json`, `approvals.live` | The decisions asked, answered and taken alone, today's spending, what you approved for the helpers, and a marker that exists while one of this project's approvals is live, so the approvals hook runs only then. See [decisions.md](decisions.md) |
| `<user config folder>/modes/<name>.toml`, `.colony/modes/<name>.toml` | Your own modes, and the team's |
| `~/.colony/<project>/<session>-intent.json`, `<session>-pulse.json` | Each session's intent and last report, and the pulse its wait writes every minute: when its transcript last moved, the call it waits on, and its helper agents. See [watch.md](watch.md) |
| `~/.colony/<project>/watchdog.json`, `watchdog.log` | The watchdog's heartbeat and log |
| `~/.colony/<project>/usage-history.json` | Each account's fresh usage readings for a day, with the helpers it ran then, from which the burn rates and forecasts come. See [capacity.md](capacity.md#plan-around-resets) |
| `~/.colony/subagents/<session id>.json` | The subagent calls the subagent guard let through whose files haven't appeared yet. See [safety.md](safety.md#the-subagent-guard) |
| `~/.colony/<project>/progress.json`, `<lead>-folded.json` | The cards' progress as last read, and the helper lines the lead's digest folded |

Every command, with one line each, is in [commands.md](commands.md).
