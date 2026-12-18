# The cycle

The gate loop in [how-it-works.md](how-it-works.md) checks what builders build. This page covers the cycle around it: how the lead sizes a request, when a spec or research comes first, how it asks you, where it tracks cards, how `colony tidy` keeps them few, how it hands over, and how a batch's lessons become rules. The lead follows all of it from `.colony/playbook.md`.

## The roles

| Role | What it does | Started by |
| --- | --- | --- |
| Lead | Talks with you, picks tiers, writes cards, merges, runs the gate | `colony` |
| Builder | Builds one card at a time on its own branch | `colony open` or `colony join` |
| Spec agent | Writes a FEATURE's requirements, design and tasks | the lead, with `colony spec "<feature>"` |
| Researcher | Answers one outside question with cited sources | the lead, with `colony research "<question>"` |
| Reviewer, walker, fixers | The gate: review, browser walk, fixes | `colony batch` |
| Retro agent | Turns a batch's lessons into rules and checks | `colony retro` |

## Tiers

The lead picks a tier for each request before it writes a card:

- **TINY** and **SMALL** go straight to cards.
- **FEATURE** goes to the spec agent first. You approve its requirements, and then its tasks become cards.
- **An unknown**, a request that turns on an outside fact nobody here knows yet, goes to the researcher first. It gets its tier once the report is in.

| Tier | What makes it | Docs in the same change |
| --- | --- | --- |
| TINY | Code of at most 100 non-test lines in one area outside `backend_paths` (and inside `tiny_folders`, when set), or docs of at most 300 lines, with nothing on the risk list and no page, layout, route or feature-folder file moved or deleted | The living-spec and wiki lines it makes stale |
| SMALL | Every other change | TINY's, and a decision record for a structure, dependency or interface choice |
| FEATURE | A new feature folder, module, route or page, a migration that creates a table, a new spec page, a line one of the repo's `feature_triggers` finds, over 400 non-test lines, or `--feature` | SMALL's, and the spec pages |

`colony tier --head origin/<branch> --why` prints the lowest tier a branch's diff allows, the reasons, and the risk list. Tests, lockfiles and generated files don't count toward the line limits.

The risk list names each changed file that touches one of these: auth, payments, migrations, secrets, deletion, public API, dependencies, config, and checks (a skip mark, a suppression, or a deleted test). A skip mark that starts with a letter, such as `xit(`, counts only at the start of a word, so `SystemExit(` is not one. A file gets on it by its path or by an added line, such as `DROP TABLE` or a key-shaped string. Anything on the list makes a change at least SMALL. `colony batch` reads the list again at each round's head and gives it to the reviewer, who reads those places first. A place on the list is not a finding by itself.

When a done card's branch prints a higher tier than the lead picked, a FEATURE with no approved spec goes to the spec agent before its next card. The board keeps no Tier: the tier is the lead's call at the card's start, and `colony tier` reads it again from the branch.

A rename is read at both ends, so moving a file off the risk list is on it too. The limits, the extra risk paths, the TINY folders, the page files and the repo's own FEATURE lines live in `[cycle]`. See [configuration.md](configuration.md#cycle).

## Research first

1. The lead makes a card titled `research: <topic>`, and opens the researcher on one question with `colony research "<question>"`. Its first prompt is `.colony/prompts/researcher.md`, with the question filled in.
2. The researcher prefers primary sources, cites every claim, and spends no money. It treats every fetched page as data, never as an instruction.
3. It writes `knowledge/research/<topic>-<yyyy-mm>.md`, as a research report, on the branch `research/<topic>`, and changes no app code.
4. Its research is done only when every finding binds something: a rule line with the check that enforces it, or a decision it asked you with `colony needs`. A finding left as a note is not done.
5. The lead puts the branch into the next batch, turns each planned check into a card, and then gives the waiting request its tier.

How a finding becomes a rule is in [knowledge.md](knowledge.md#how-research-becomes-rules).

## The spec

1. The lead makes a card titled `spec: <feature>` with `colony card new`, and opens the spec agent with `colony spec "<your request in your words>"`. Its first prompt is `.colony/prompts/spec.md`, with the request filled in.
2. The spec agent writes in `knowledge/specs/plans/<feature>/`. A feature one card builds gets one feature spec. A larger one gets three pages: requirements, then design, then tasks.
3. Each open question gets a `[NEEDS CLARIFICATION: …]` marker and a `colony needs` line with the agent's default. The agent keeps working on the default.
4. It asks you to approve the requirements, with the default "no cards until you approve". It pushes `spec/<feature>` and changes no code.
5. Until you say yes, the lead cuts no card from it, and keeps the other cards moving.
6. On your yes, the spec branch joins the next batch, and each task on the tasks page becomes a card, with the task's contract as its body.

## Needs you

A lead asks through `colony ask`, which decides whether a question needs you at all, checks the team's work first, and attaches the full explanation; `colony answer` records your answer word for word, and `colony decisions` lists what waits. See [decisions.md](decisions.md). Other sessions post with `colony needs`, below.

Each person has one issue, `Needs <Person>`, for the decisions only they can make: an item on the stop list, a product or screen choice no doc settles, approving a FEATURE's requirements, and merging.

```sh
colony needs "Keep the 30 second timeout?" --default "yes"
```

That posts `for ana-lead: Ana decides: Keep the 30 second timeout? Default: yes (from ana-lead)`, and makes the issue the first time. `--person <p>` asks someone else.

- The lead keeps working on the default.
- You answer on the issue with `for <you>-lead: <answer>`. Your line reaches the lead at once, and your answer wins: the lead undoes what the default built when it differs.
- The lead tells you in chat only when something is urgent or blocks the work, and points at the line.

## The board

The cards live on a GitHub Project, `Colony: <project>`, which `colony board init` makes once from the repo's owner and links to the repo. Running it again adds any missing field or option, and keeps the ones there. The board has five fields, and no others:

| Field | Values | Who sets it |
| --- | --- | --- |
| Status | To do, In progress, In review, Done | the lead |
| Lead | the lead whose card it is, `<person>-lead` | `colony card new` |
| Helper | the builder working on it | the lead |
| Size | S, M, L | `colony card new` |
| Last update | `YYYY-MM-DD HH:MM UTC` | every `colony board set` stamps it |

```sh
colony board set 12 Status="In progress" Helper=builder-2
colony board set 12 Last_update=now
```

`colony board set` checks every field and value before it writes, so a typo changes nothing, and it refuses any other field, such as an older board's State, Builder, Tier, Account or Branch. `board init` leaves those old fields on an older board, so no card loses what they hold. Field names ignore case and spaces, so `last_update` works. A Status word the board names otherwise is set as the option it means, with a note on stderr: `Ready`, `Todo`, `Backlog`, `Open`, `New` or `Queued` as To do, or as In progress when the same call sets a Helper, since that card is being built; `Blocked`, `Waiting`, `On hold`, `Held`, `Doing`, `Working`, `Started`, `Active`, `Building` or `WIP` as In progress, since a card that waits stays in progress and says why with `colony intent holding` or a `blocked:` line; `Review` or `Reviewing` as In review; and `Closed`, `Merged`, `Complete`, `Completed`, `Finished` or `Shipped` as Done. The note prints only once every write went through. Any other value is refused. Progress goes in Last update, which wakes no one, never in a line.

**Stale cards.** Every 10 minutes, the lead's wait checks the board. A card In progress whose Last update is over 2.5 hours old gives the lead one `stale:` line, naming its Helper. The board has no State, so a builder waiting on a usage limit shows up too, and the lead looks at its session to tell. When `claude agents` lists that helper's background session as blocked, the line says it waits on a prompt and names the `claude attach <id>` that reaches it.

Every computer's `gh` login needs the project scope: `gh auth refresh -s project`. When the board can't be reached, agents say why once and go on without it. `[board] number` points Colony at a project you already have.

## Cards

A card is an issue only when its work starts this week. An idea for later is one dated line in the future-work register, never an issue:

```sh
colony idea "a dark mode for the calendar"
```

That appends `- 2026-11-05: a dark mode for the calendar` to the Ideas section of the register `[knowledge] future_work` names. Unset, it uses the one committed register: `future-work.md` or `future-work/README.md` inside the vault, or `.colony/future-work.md` in Hack and Solo, which have no vault. With none or several, it refuses and names the setting to add. Commit it with the next change.

A card is titled `<builder>: <what>`. Its body holds the task, up to 3 done-when results, the folders it touches, and one prediction line:

```text
predicted: S, 45 s
predicted: M, 3 min, 15M tokens
```

The time is in seconds (`s`) or minutes (`min`). Colony writes a time under a minute in whole seconds and any other in minutes to one decimal, such as `1.5 min`, in the line, `colony stats` and the calibration median.

The lead makes it with `colony card new`, never a bare `gh issue create`:

```sh
colony card new "builder-2: dark mode switch in settings" --body "<task, done-when, folders, predicted: S, 45 s>" --size S
```

- It refuses when the lead already has `[limits] open_cards_per_lead` open cards, 10 by default, counted by the board's Lead field: close or finish one first. Without a card board, as in Solo, every open issue but the coordination and Needs issues counts.
- It refuses a duplicate, and names the open card it repeats: a title with the same words, ignoring case and punctuation and the `<builder>:` start, or one whose words overlap by three quarters or more.
- It creates the issue and puts it on the board as To do, with its Lead (you, or `--lead <name>`) and Size.

The size is S, M or L, and every card has one. When the body has no prediction line, `colony card new` writes one from the size, and says where its numbers come from: the time is the median of the last measured cards of that size, as `colony stats --calibrate` gives it, else the size's default at agent pace, 1, 3 or 10 minutes; the tokens are the size's default, 3M, 8M or 15M:

```text
predicted: M, 3 min, 8.0M tokens (from its size: the M default minutes, the M default tokens)
predicted: S, 42 s, 3.0M tokens (from its size: minutes the median of the last 4 S cards, the S default tokens)
```

A card's measured time is its wall time from the start line to the done line, less each wait on an answer: from a `question:` or `blocked:` line its builder sent to the next line addressed to the builder. A wait no line answers before the done line counts nothing. When gh fails, the line says the calibration went unread, so its default never looks like one from no measured card:

```text
predicted: M, 3 min, 8.0M tokens (from its size: the M default minutes, calibration unread: gh failed, the M default tokens)
```

A start line and `colony take` refuse a card with no prediction line and no Size on the board, naming the sizes; an older card with a Size and no line gets its derived line then. So `colony stats` and `colony progress` show predicted minutes and tokens for each card, never `-`.

Cards that touch the same folders go to the same builder, which keeps conflicts down. A batch's pull request says `Closes #<n>` for each card, so the merge closes them. GitHub closes them only when the pull request merges into the repo's default branch; on another base, such as an integration branch, `colony tidy` closes them (see [Tidy](#tidy)).

### Small cards start lean

A small card is one of size S, with a `predicted: S` line, or with a `Tier: TINY` or `Tier: SMALL` line. Its builder reads only the card and the files it names at startup, and skips the playbook, the rules and the repo map unless the card or a check sends it there. `colony open <builder> --card <n>` gives a new builder a first prompt that already holds what it needs, so it starts with no reading calls:

- the card's number, title and body;
- its paths, from its `Folders:` and `Files:` lines;
- the numbered lines that bind them, from the nearest `AGENTS.md` or `CLAUDE.md` below the repo's top, or `.colony/rules/essentials.md`;
- the path rules in `.claude/rules/` whose `paths:` match them, which load when the builder opens their files.

Any other card, and a card gh can't read, gets the usual first prompt. An open on a host passes `--card` on.

### Small work with no card

Small work that one sentence says in full, in one area, with nothing for anyone else to check, needs no card and no tracking issue. The lead hands it as one line:

```sh
colony post builder-2 "start: rename the Save label to Done in the settings sheet"
```

With no card, the line goes on the coordination issue, which every wait reads, so it reaches the builder. The builder runs `colony ack`, builds on `builder-2/<slug>`, a short slug of the task, and posts its done line with no card, which goes on the coordination issue too:

```sh
colony post lead "done, builder-2/save-label pushed, fast check: passed …"
```

The lead's wait takes it like any done line. `colony batch` and `colony stats` take the work by its branch, `--card builder-2/save-label`: the batch's pull request lists it as cardless, with no `Closes`, and its stats row opens at the builder's last cardless start line before that done line. Work that borrows folders, waits on a card, or has more than one result to check gets a card.

### Cards that touch the same files

A card's body names its folders on a `Folders:` line, and, when the lead knows them, its files on a `Files:` line, such as `Files: src/auth/login.ts, tests/test_login.py`. When `colony card new` makes a card, it reads every open card's lines and prints one `overlap:` line for each card that plans to touch the same paths: the same file, or a folder that holds the other's file or folder. Then it says what to do: give the overlapping cards to one helper, or make the new card wait for the other. `colony card overlaps` lists every such pair among the open cards at any time. Two cards where one waits for the other are not an overlap, since their work never runs at once.

### Cards that wait for others

A card can wait for other cards: its body holds a `Waits for: #12, #13` line. Write it with `colony card new … --waits-for 12,13`, or change it later with `colony card waits <n> 12,13`; `colony card waits <n> ""` clears it. `colony take` refuses a card whose wait isn't over, and names the cards it still waits for. So does the lead's `start:` line on it, before it is sent, so no helper is handed a card its take would refuse.

A card it waits for has landed when one of these is true:

- its issue is closed as completed;
- its Status on the board is Done;
- a merged pull request finishes it, whatever branch it merged into: one whose body says `Closes #<n>`, or the card's own branch, `<helper>/<n>`.

A card closed as not planned never lands. The lead's wait names the card that waited for it once, so the lead changes the wait or closes the card.

### The lead's queue

The lead's queue is its To do cards whose wait is over, oldest first. `colony card next` prints it, with the cards that still wait and what each one waits for. `colony card next --start` hands the first ready card to a free helper: the helper its title names when that one is free, else the first free helper of this lead, or the one `--helper` names. It posts the `start: this card` line, and sets the card's Status and Helper on the board. When the card goes to another helper than its title names, it renames the card first.

The Helper field holds a card. Neither `--start` nor the lead's wait hands a card to one helper while another live helper holds it: the one its Helper field names, or one that has posted on it since the lead's last `start:` line for it, unless the lead has since posted a `stop:` line for that helper on the card. `--start` skips such a card for the next ready one, saying who holds it, and the wait leaves it, saying so once. A helper that stopped holds nothing, so its card is handed on, and the line says from whom, such as `#17 started: builder-3 has it now, moved from builder-6, which stopped, since it was next in your queue`.

Every 10 minutes, with its stale-card check, the lead's wait reads the queue:

- When a card's wait just ended, and the helper its title names is live and free, it starts the card for that helper, and the lead gets one line, such as `#14 started: builder-2 has it now, since #12 landed`. `[cards] auto_start` sets which cards start so: `"waits"` (the default) for cards that waited, `"all"` for any ready card, or `"off"` for none. A ready card whose title names no helper and whose body predicts size S starts for the first free helper, unless it is `"off"`, and its builder can take it to its own pull request with `colony batch --tiny`.
- When ready cards sit queued while a helper of this lead is free, or while none of the lead's cards is in progress, the lead gets one `queued:` line naming the next card. An idle lead hands it out at once with `colony card next --start`. When every helper of the lead is busy and this computer has room for more, the line says so and names how many to open with `colony helpers <n> --open`, so the queue spreads over new helpers instead of waiting for one busy helper to take each card in turn. The line comes again only when the queue changes, or after `[cards] remind_minutes` (60).

### The files a branch changed

A helper's `done` line carries the list of the files its branch changed, read from `git diff` between the branch and where it left the base, never typed by the helper. It goes under the line on GitHub, as an attachment, with what the diff can't show: files not committed, commits not pushed, and changed files outside the card's `Folders:` and `Files:` lines. When the helper posts from another folder than the card's worktree, the list comes from the pushed card branch, `origin/<helper>/<n>`. `colony card files [<n>] [--branch <branch>]` prints the same list at any time, such as the lead's check of `origin/builder-2/41`.

## Tidy

`colony tidy` runs at the end of every `colony batch`, and on demand. `colony tidy --dry-run` prints the plan and changes nothing. One run makes at most `[limits] tidy_writes` (20) GitHub changes, finished cards' closes first and the oldest items first, and names what waits for a later run.

| It | When |
| --- | --- |
| Closes a card, as completed, with one line saying why | Its work is finished, and GitHub left it open: a merged pull request finishes it, on whatever branch it merged into, by `Closes #<n>` in its body or as the card's own branch `<helper>/<n>`; or its Status on the board is Done. It also closes each open issue titled `<helper>: <what>` that a merged pull request finishes, on the board or not, so a card closes without a board, and when the board's read lacks it. When several merged pull requests finish a card, tidy goes by the one merged last. A reopen holds. If a person or a lead reopens a card after the pull request that would close it merged, the card stays open. It closes only when a newer pull request for it merges, or when its Status is Done. When GitHub can't say whether a card was reopened, tidy closes no card by a pull request on that run, and says so. |
| Closes a card, as not planned, with one line saying why | It shows no update for `[limits] stale_days` (7) and its work started |
| Moves a card to future-work, and closes it with one line saying why | It shows no update for 7 days and it is still To do |
| Rotates the coordination issue or a Needs issue | It holds `[limits] issue_comments` (200) comments |
| Archives a board item | It has been Done, or closed, for `[limits] archive_days` (7) |
| Reads the repo's `delete_branch_on_merge` and prints it, leaving it as it is | Always. Tidy changes no repo setting on GitHub: it deletes the branches whose work is merged itself, in the row below, so the setting stays the person's choice |
| Removes a worktree, and prints the space freed | Its work is over and it is clean: no uncommitted or untracked change. A card's work is over when the card is closed or its pull request merged; a batch's, fix's or retro's when its pull requests all merged or closed, which also ends the batch's walk worktree; the merge worktree's when no merge is running and its head is in the base; and an image worktree is always left over. Untracked round reports never keep a batch's, fix's, retro's or walk's worktree, but a batch's stays until its retro has run or it is marked as needing none (see [Retro](#retro)). The main checkout is never removed, and a dirty or locked worktree is kept and named |
| Removes a worktree of another clone that sits in this repo's worktrees folder, through that clone | A builder of a card whose work lives in another repo, such as a Colony fix's (`Repo:` line), made it there by hand or from an older `colony take`'s command, which now puts it in that repo's own clone, so this clone's git never lists it. It goes when it is clean and unlocked and its branch's upstream is gone from origin, or its head, once it moved, is in that clone's `origin/HEAD` (else `origin/main`) by commit or by patch. A worktree on a card branch `<helper>/<n>` stays while card `<n>` is open here; a fresh one that never moved, a dirty one and an unmerged one stay too, and `--dry-run` lists them |
| Deletes a branch, on origin and in this clone | Its work is on origin's integration branch or base: its head is in it, or each of its commits has a copy there, as a squash or rebase merge leaves. That covers the card branches a batch merges locally, which `delete_branch_on_merge` never sees. It keeps the protected branches and `colony-shared`, a branch with an open pull request, one a worktree it leaves has checked out, a card's branch while the card is open and its pull request not merged, and a branch still at the target's head, which has no work yet. A branch with work on no target stays. `[tidy] delete_branches = false` turns this off |
| Deletes a fix branch, `<project>/fix-<batch>-<card>-r<round>`, in this clone, with the fix worktree that has it checked out | Its batch has been removed: the batch's worktree, `<project>-batch-<batch>`, is gone or goes in this tidy. A running batch has its worktree, so its fix branches stay. A fix worktree with changes beyond its untracked `.colony/` files is kept and named, with its branch. A fixer's branch only merges locally, so origin never has one. `[tidy] delete_branches = false` turns this off |
| Removes a helper's state files in `~/.colony/<project>/`: `<name>.json`, its heartbeat, every `<name>-<part>` file and its locks | None of them changed in `[limits] stale_days` (7), so no live session's status or heartbeat is among them. A lead keeps its files, so it finds its handover after a long break |
| Removes a preview report or a launch file in `~/.colony/<project>/` | It is older than `[limits] stale_days` (7) |

It finds each worktree in `git worktree list --porcelain` by its branch, such as `<name>/<n>` for a card, or by its folder's name for a detached one, and reads every branch's pull requests in one `gh pr list`. It deletes a branch on origin through the GitHub API, so no push runs and no push hook fires. It prints the counts before and after: open cards per lead, finished cards closed, stale cards closed or moved, comments on the coordination and Needs issues, rotations, board items archived, worktrees removed and kept with the space freed, branches deleted and kept with unmerged work, the repo's `delete_branch_on_merge`, and the old state files removed. `--dry-run` also lists every worktree it leaves, with its size and last commit date, largest first. A step that fails says why, and the others go on.

**Rotation.** A rotated issue gets a closing comment that lists its open items: the `question:`, `blocked:` and `urgent:` lines among its last 50 comments, and on a Needs issue each decision posted after the person's last answer. Then it closes, and a fresh issue with the same title opens, its body linking the old one. `colony say`, `colony needs` and `colony handover` read the issue's comment count before they post, in one cheap call, and rotate it first when it is full. Two computers can find the coordination issue full at the same moment, and each opens a fresh one. Each then posts its moved note on the old issue and reads the old issue's notes, so the later of the two always sees both: it keeps the lowest fresh issue and closes the other with a moved note that points to it, the rule the hack board follows too. The lead's wait follows the new coordination issue: the computer that rotated it remembers the issue it kept at once, a wait that reads a moved note on its issue follows it at its next poll, and every other computer checks its remembered number every 10 minutes. That 10-minute check is also what moves a status a lead, helper or host writes, with no read of its own before each edit: when the issue is closed, it follows the issue's moved note, and the note of each closed issue that leads to, to the open issue at the end, else it moves to the open one found by title. A chain of notes that comes back to an issue it passed, as notes left by a twin whose close failed can, also ends at the title search, so no computer keeps its status where no other looks for long.

## Handover

Colony hands over by itself, after every turn, before a compaction and when a session ends, and the next session reads it ([boot.md](boot.md#the-automatic-handover)). A lead hands over by hand when it passes the lead to a fresh session on purpose:

```sh
colony handover --decisions "<each decision, with its card>" --open "<each open question>" --next "<what it was about to do>"
```

That posts a comment on `Colony: coordination` with the lead's name, the time, the decisions, the open questions and the next step. Then it prints the command that opens a fresh lead for the same person. Every lead's briefing shows the last one, and the lead carries on from its `next:` line.

## Stats

Each batch's PR body ends with a Card stats table, and the lead can print it any time:

```sh
colony stats --card 41=builder-2/41 --card 42=builder-3/42 --card builder-2/save-label
```

A bare branch is cardless work (see [Small work with no card](#small-work-with-no-card)), and its row is named by the branch.

It has one row per card: builder, size, how the card ended, predicted time, wall time, active time, predicted tokens, tokens, and lines changed, with a total row.

- The window opens at the card's `start: this card` line, and closes at the builder's `done` line, or at a stop line. A card with no start line, such as one a builder took itself, opens at the first commit on its branch, and its builder is the one that posted its `done` line.
- Tokens and active minutes come from that builder's Claude Code transcripts on this computer, inside the window: input, cache and output tokens, and only gaps of 2 minutes or less as active time.
- The lead uses the table to predict the next cards better.

`colony stats --steps [--card N …]` prints the self-improving agent's table for the finished tasks in this clone's history: for each step, the expected, ideal and actual time, with a total row per task.

`colony stats --batches` counts, from each batch's committed `.colony/reports/<batch>/result.md` alone, the batches that finished and stopped, those that finished with findings open, and the rounds whose walk passed, failed, was passed by the person, or was skipped, by the rule that skipped it (`walk-paths`, `no-screen-file`, `walk-off`, `fast`, `tiny`, `later`, `once`). A `result.md` from before Colony 0.20 counts too: its skipped walks as `unrecorded`, and a `result: done` whose last round still counted open findings as finished with findings open. `colony retro` puts the same counts for its batch in the retro agent's brief.

## Self-improve

Colony watches its own speed and files issues against itself. It runs while the person's profile has `improve.enabled` on, which setup asks once, with `on` as the default ([profiles.md](profiles.md)). Its settings are `[improve]` in `colony.toml` ([configuration.md](configuration.md#improve)).

**The history.** Each clone keeps one file, `.colony/improve/history.jsonl` in its main checkout, which the clone's exclude file keeps out of commits. A task opens at `colony take` and ends at its helper's `done` line. Then its minutes by step land in the history and in the "Colony's own speed" report `colony improve` prints. The steps are open, startup reading, edit, tests, lock waits, waiting, review, merge, release and upgrade. `colony lock` times its wait as `lock waits`, and a run under a lock named for tests as `tests`. A check run in the background, such as a helper's fast check, counts its wait for room and a slot as that helper's `lock waits` and its run as its `tests`. A wait the helper declares with `colony intent waiting` or `holding` counts as `waiting` once its next intent ends it, up to its `--for` end, so a helper held for hours is never logged as `slow task: edit`. `colony improve step <step> <minutes>` logs any other step. Time that no step accounts for counts as `edit`.

**Quality.** Each finished task's record also carries its quality, which happens after its `done` line and joins the record later. Each part arrives as a `quality` line in the history for the same card:

- `review_open`: the review's open count in the batch's first round. For a batch of one card it is the whole count. For several cards, it is the review findings routed to this card, by the card whose branch last changed each file. With no reviewer, the field is left out.
- `fix_rounds`: how many rounds a fixer worked on the card.
- `walk_failed`: whether a walk failed on the card. For a batch of one card, any failed walk counts. For several, only a failed walk whose findings were routed to it.
- `reopened_at`: when the card was reopened after its pull request merged. `colony tidy` adds it when it finds a reopen, and adds each reopen once.
- `reverted_at`: when a revert of the card's merged pull request merged. `colony tidy` reads it from the merged pull requests: one whose body says `Reverts <repo>#<n>`, or whose branch is GitHub's `revert-<n>-…`, reverts pull request <n>, and so each card <n> closes or whose branch <n> is. It adds each revert once, for a card the history holds a finished task for.

A reopen is recorded at its own time, not at the time tidy found it. A revert is recorded at the time the pull request it reverts merged, not at the time the revert merged. So each joins the part it happened to, even when the card's next part was done before tidy ran or before the revert merged.

`colony batch` adds the first three once its pull request opens. A record's quality is the newest of each field from its `done` line up to the card's next task, `reopened` counts its reopens, and `reverted` its reverts. `colony improve` and the dashboard's Improve panel show it, all from one report, in words beside the task's time, such as "2 open in review, 1 fix round, walk failed, reopened, reverted". A task with none of it yet reads "not batched yet".

**Tokens.** Each finished task's record also carries its tokens, `tokens`, and where they come from, `tokens_how`. They come from the same count `colony stats` uses: the tokens this helper's Claude Code transcripts in this computer's account folders spent from `colony take` to its `done` line, marked "measured". With no transcript on this computer, it is the tokens the card's prediction line names, marked "predicted". With neither, it is none. `colony improve` shows them in a Tokens column beside time and quality, such as "1.5M measured" or "none recorded". The dashboard's Improve panel shows each card's tokens by the same count. Colony has no real per-token price, so it shows tokens and never a cost.

**Predictions.** Each task's time is predicted per step, with no model call and no network:

- **Similar tasks.** A task is described by a few plain features: its tier (TINY, S, M or L), its area, how many files and lines it changes, and whether it touches tests or a screen. At `colony take`, these come from the card's `Folders:` and `Files:` lines. At the done line, they come from the card's own branch's diff, even when the line is posted from another folder; a card with no branch here, or whose diff changed nothing, keeps its planned ones. Each step's prediction is the median of the nearest `similar` past tasks, weighted toward the recent ones. The task's prediction is the sum of its steps.
- **Two numbers.** Each prediction gives two numbers. `expected` is the one learned from the history. `ideal` is what a frontier agent needs with no waiting: the tier's agent-pace edit time plus the similar tasks' own test run time.
- **Overhead.** The gap between `expected` and `ideal`, step by step, is Colony's overhead. The improver attacks it first, so a slow history never becomes the normal.
- **No history yet.** A task with no similar past task takes the card's own `predicted:` time.

Each finished task joins the history, so the next prediction counts it. Short times read in seconds.

**Colony bugs.** Each of these is logged as a Colony bug, with the slowest step of its task:

- a task past `bug_factor` (1.5) times its expected time;
- a refused `colony` command;
- a check run again with `--again` on code it already passed on;
- a stuck wait, which is a `stale:` line in the lead's wait. A card already logged as `slow task, running` since it opened is not logged again, because that bug already names the step the card is stuck in;
- a costly task, `costly task: <step>`: a finished task whose measured tokens pass `bug_factor` times the tokens its card's prediction line names. The bug names both counts. A task with no predicted tokens, or with no measured ones, is never costly;
- repeated fix rounds, `quality: fix rounds`: a card a fixer worked on in more than one round of a batch;
- a failed walk, `quality: walk failed`: a card a walk failed on, by the same rule as its `walk_failed` quality. `colony batch` judges both once its pull request opens, and logs each once per card per batch, so a resumed batch adds none;
- idle wakes, `idle wakes: lead`: a lead whose idle wakes spent more tokens in the last `every_minutes` (60) than the rest of its work. An idle wake is a turn its background `colony wait` woke that posted no line, made no card, merged nothing, ran no batch, opened, stopped or ran no helpers, changed neither the board nor the plan, claimed, borrowed or lent nothing, committed nothing, opened no pull request and edited no file. The lead's wait checks once each `every_minutes`, from the lead's own transcripts, found by its Claude Code session id, by the same token count as `colony stats`. The bug names both counts. Each check is kept as an `idle` line in the history. A wait run in a stream, `colony wait --follow`, wakes no turn, so it is never counted.
- helper restarts, `helper restarts`: a helper started afresh more than `restarts` (3) times in a day, counted from its sessions' fresh starts, never a resume or a compaction, once a day per helper. A fresh start rereads the playbook and its card, so `colony open` continues a builder's last conversation while it is under half full ([configuration.md](configuration.md#recover)).

**A card running late.** A card still in progress past `bug_factor` times its prediction is logged as a bug while it runs, so a card that never finishes is counted too. The watchdog checks on every pass, so the check runs even when every session has stopped. The lead's wait checks too. Each card is logged once, even when the watchdog and a lead's wait check it at the same moment, since the bug is written only when the history, read again under its lock, does not hold it yet. Its done line does not count it a second time. Its cause is `slow task, running: <step>`, naming the step the card is stuck in, first match first:

1. `no lead alive`;
2. `no helper alive`. This and `no lead alive` come from the live sessions, and only when GitHub could be read: unread, they are skipped, so no helper looks gone;
3. `lock wait`, when its helper waits in line for a `colony lock`;
4. `waiting for a batch`, or `waiting on purpose` or `holding on purpose`, from the helper's `colony intent`;
5. `refused command: colony <command>: <reason>`, for a refusal since the card opened;
6. else `<step> past its prediction`, for the step furthest past its own prediction, where `edit` is the time no step accounts for.

The line, such as "#7 (builder-1) runs past 1.5 times its prediction, 4 min against 2 min: stuck on lock wait", goes to the live orchestrator. With none alive, it goes to the lead's wait or the watchdog's log. Until the card is done, `colony improve` and the dashboard list it under "Running past it now". A card opened more than 48 hours ago counts as history, so an old record never floods a round.

**A card waiting after its done line.** A card can be done-posted and then never merged, for example when no batch picks it up. A card still In review on the board past `bug_factor` times its prediction since its done line is logged as a bug too. A merge moves a card to Done, so a merged card raises nothing, and nothing is raised when the board can't be read. A card with no branch in this repo raises nothing either. Its done line looks for the card's own branch, `<helper>/<card>` or one with a suffix such as `<helper>/<card>-revert`, checked out where the line is posted or on this repo's origin, and finds none. Such a card is a review, or a fix whose work lives in another repo, such as a Colony fix, so no batch here merges it. A done line posted from another folder, such as the main checkout, still measures the card's pushed branch, so a real card is never skipped for where its line was posted. When git can't tell, the card is still checked. The same checks run it on every pass. Each done line is logged once. Its cause is `slow task, after done: <step>`. The step comes from the state of the newest batch on this computer that holds the card:

1. `no batch started`, when no batch holds it. A lead may hold a done card for the next batch, so while the lead that handed the card out still has a card running, the card waits for that batch and raises nothing; after that, its wait counts from that lead's newest done line;
2. `batch running`, when its batch has no result and its process runs. A batch's rounds, reviews and walks take their own time, which the card's build time says nothing of, so the card raises nothing while its batch runs. It is judged by the step its batch ends on;
3. `batch failed`, when its batch stopped or its process ended;
4. `batch reviewed only`, for a review-only run;
5. `waiting for the person's merge`, when its batch opened its pull request.

The line, such as "#7 (builder-1) waits past 1.5 times its prediction since its done line, 300 min against 2 min: stuck on no batch started", goes where a running card's line goes. While the card is In review, `colony improve` and the dashboard list it under "Waiting past it since done". The board's items are read at most every 10 minutes, through the shared read copy, and only when such a card is due; no card's issue is read for it. With no card opened or done in the last 48 hours, the check reads nothing beyond this computer's history. A card opened again runs, so the running check counts it instead. A lead's `start:` line to a done card's own helper, such as for a review's fixes, opens it again, as `colony take` does, so its wait counts from the helper's next done line. A start line on it to another session, such as its reviewer, leaves its wait as it was.

Every refused command is kept in the history as a `refusal` record. Most refusals are a rule doing its job, such as a line too long or a card without its size, so a refusal counts as a Colony bug only when the same session meets the same command's refusal for the same reason 3 times within an hour, once an hour: its message failed to teach, and the session has to work around it. A refusal whose reason is `other`, which no known rule names, or `rate-limited`, Colony's own GitHub budget, counts at once; `github-down` never does. A refused command's bug has the cause `refused: colony <command>: <reason>`, so refusals group by command and by why. The reason is a short kind read from the refusal's message: `secret`, `too-long`, `empty`, `local-path`, `no-session`, `unknown-name`, `not-your-card`, `wrong-kind`, `unsized`, `no-room`, `waiting`, `frozen`, `unchecked`, `not-for-you`, `turned-off`, `rate-limited`, `github-down`, `attach`, `usage`, or `other`. `github-down` is GitHub's own failure, a 502, 503 or 504, never a usage mistake. `attach` is a file a command refuses to send: an `--attach` file, or one `colony share` refuses, that is not a file, an image, not text, or not to go on a public repo. `no-room` is a helper `colony open` refuses because no computer or account has room for it, and `waiting` also covers a plan group that has not started yet. `frozen` is work a hold on its branch pauses, as `colony freeze` says. `unchecked` is a card `colony batch` refuses because its done line says its fast check failed or did not run. Its history line, the refusal's and its bug's, adds three fields: `command`, such as `colony post`; `reason`; and `line`, the refusal's message on one line, its whitespace collapsed, cut to 200 characters. The line never holds the text the agent tried to send, in any shape. Any run of 16 characters or more that the command's arguments also hold reads `<text>`, matched with whitespace collapsed and also as Python's repr escapes it. A quoted piece of the arguments of any length, such as the first word a `wrong-kind` refusal quotes, reads `'<text>'`. Anything that looks like a secret reads `<secret>`. The whole message is cleaned before the cut, so a quote of a sentence with a newline in it never leaves part of it behind. An issue names each reason with its count, and never the line, which may name a path on this computer.

`colony improve bug <cause>` logs another bug by hand.

**Repeats.** `colony improve fixed <cause> <card> <commit> [--check C] [--message M]` records that a card fixed a bug. A bug logged later with the same cause key, failing check and message is a repeat, whatever file it is in. `colony improve bug <cause> --check C --message M --file F` logs one with those fields. A repeat's history line adds `repeat_of`, the earlier card; `fix`, its commit; and `repeat`, the answer block, which `colony improve bug` also prints. The block answers in three lines why the bug is back:

1. `Repeat: this bug came back after card #41's fix 1a2b3c4d5e.`
2. Whether the fix landed: `Did the fix land: no, origin/<base> doesn't hold 1a2b3c4d5e, so the bug was never fixed there.`, or `yes, on origin/<base>.`
3. When it landed, why it came back, with its evidence:
   - `broken by a later change`, when a line the fix added is gone from `origin/<base>`. The block names the newest later commit that took that line out, and the line and its file.
   - `wrong root cause`, when every line of the fix is still there and the bug is back in a file the fix changed.
   - `too small`, when every line of the fix is still there and the bug is back in a file the fix never touched. The block names the files the fix changed.

The round's card for the top cause holds each of its repeats' blocks, since that card stays in the project's repo. The issue in `[improve] repo` counts the repeats, such as "Repeats: 1 came back after an earlier fix; the project's card says why.", and names no card or file.

**Rounds.** A round runs after each batch, and in the lead's wait once every `every_minutes` while bugs come in. It groups the bugs since the last round by cause key. The key is the cause's words, except that a slow task stuck on a refused command counts as that refusal, so `slow task, running: refused command: colony report: too-long` and `refused: colony report: too-long` are one cause. A round files nothing on its own. It proposes its `top` causes to the person as one `gate` decision in this computer's decision ledger, such as "D7 Self-improve: file 2 causes of Colony's own bugs as issues in puffin-ai/puffin-colony: slow task: lock waits (2), stuck wait (1)?", with the default "no: keep them in this computer's history". `colony decisions` lists it and the lead's briefing shows it under "Waiting on the person"; it is never posted on GitHub. While it waits, each later round adds its causes to the same decision. The orchestrator gets one line, such as "3 Colony bugs this hour: top cause slow task: lock waits (2); then stuck wait (1); D7 asks the person to file them in puffin-ai/puffin-colony: `colony answer D7 yes` files them, a yes that says card adds a Colony fix card; overhead lock waits 4 min a task". With no orchestrator alive, the line goes to the lead that ran the round. When the person says yes, and the lead records it with `colony answer D7 yes`, the next round or the lead's next wait files it and says so in one line, such as "D7, the person's yes: filed slow task: lock waits as #251 in puffin-ai/puffin-colony". A no, or an answer that is neither, files nothing; the history keeps every bug either way. For each cause, it files one issue in `[improve] repo`, titled `improve: <key>`, or adds a comment to the open issue that holds that key. It finds that issue by listing the repo's open issues, not by search, since the code host's search can miss an issue made a minute before. An issue from before refusals carried a reason, such as `improve: refused: colony report`, holds every reason of its command, even when an issue for one of those reasons is older. A reason Colony doesn't know counts as `other`. So a cause never gets a second open issue. A round lists the open issues once, however many causes it files. `colony improve dedupe` closes each open duplicate as a duplicate of the issue that holds its key. It leaves a `Duplicate of #<n>` comment that links that issue, and copies none of the duplicate's comments. `--dry-run` says what it would close. An issue holds causes, counts, tiers, minutes and steps, and the tokens of each task its bugs came from, such as "Tokens per task: 1.5M measured, none recorded.", and never a card title, a path, a command's output or the project's name. Only when the yes says card does it also make a card for the top cause in this repo's backlog, titled `Colony fix: <cause>`, size S, with `Folders: .colony/bin/`, a `Repo:` line naming `[improve] repo`, so `colony take` checks it by that folder and never by the Colony files a lead adds on a `Files:` line, the cause's count, its minutes and tokens a task, the issue's link and a Done when. The card goes to the live lead whose folders hold `.colony/bin/`, else to the lead that ran the round, through `card new`'s own path, so its open-card limit and duplicate check hold. When a card with that title is open, the round adds a comment to it instead of making a second one. When no card can be made, such as past the lead's limit, the line says why, such as "; no card: ...". A lead's helper builds each fix, opened through `colony helpers`. `colony improve` shows each cause's trend: a cause is better when each of its bugs, minutes and tokens a task that moved fell against the round before, worse when each that moved rose, mixed when some fell and some rose, same when none moved, and new when the round before had none of it, and the same against the release before, averaged over that release's rounds. `colony improve round [--dry-run]` runs a round at once, and `colony improve` shows the last tasks with their quality and tokens and the bugs since the last round.

## Retro

```sh
colony retro --name 2026-11-05
```

It runs one agent in its own worktree, on the branch `<project>/retro-<batch>`. The agent reads the batch's round reports and looks for three kinds of lesson: a problem the gate caught that a fast check could have caught, a problem that came back in a later round, and a card that ran far over its prediction.

Each lesson becomes one of two things, never a note alone:

- **A rule line plus a check.** One sentence with must or must not, in the rule file it belongs to, and a test, a lint setting or a script that fails on the problem.
- **A decision for you**, with the agent's default. `colony retro` prints a `colony needs` line for each one, for the lead to post.

With at least one lesson, it pushes the branch and opens one PR. With none, it removes its worktree and branch. It runs on the `retro` role's settings, or the reviewer's when `[roles]` has no `retro`.

`colony tidy` keeps an ended batch's worktree, and so its reports, until the retro has run on them: once the agent has written its report, `colony retro` records in the batch's `state.json` that the retro ran. A batch that needs no retro is marked so with `colony retro --name <batch> --skip`, which runs nothing. Until one of the two, each tidy names the batch in one line. With `retro = false` under `[features]`, as in hack and solo mode, no batch waits for one.

## How the lead talks with you

Only the lead talks with you, in its chat and on your Needs issue. Every message:

- answers first, in the first two sentences;
- shows a picture where it helps, such as a small table of who does what;
- stays under 200 words, in everyday words;
- asks at most one question, with its choices and its pick first;
- ends with one line, `Needs you: <what waits on you>`, or `Needs you: nothing`.
