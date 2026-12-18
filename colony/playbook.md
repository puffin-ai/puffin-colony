# The colony playbook

The lead, the builders, the spec agent and the researcher follow this file literally. `{base}` is the branch pull requests go to, `{install}` installs packages in a new worktree, `{fast_check}` is a builder's quick check, and `{checks}` is the full check a batch runs. `{worktrees}` is the folder `[project] worktrees` names in `.colony/colony.toml`, `.worktrees` inside the repo by default, and `{project}` is `[project] name`: every worktree goes in that folder, never beside the clone, where it would fill the person's folder, such as their Desktop. `colony take` prints the command that makes a card's worktree there, and `colony worktree add <name> <start>` makes any other one there; `colony worktree check` names a worktree outside it. Every agent follows the rules in `.colony/rules/` and the repo's own `CLAUDE.md` or `AGENTS.md`, and writes docs in `knowledge/` by the page types in `knowledge/.types/`.

## Leads and helpers

Every session a person opens and types into is a lead. It never asks what it is. Every session `colony` opens is a helper, has `COLONY_SESSION` set, and stays a helper for good.

- **A new session** runs `colony` first, inside itself. With no lead alive, it leads `<person>-main-lead` over the whole repo. With leads alive, it names them and their folders in one line, asks the person only "What's mine?", and claims the answer with `colony claim <stream> <folder> ...`, avoiding their folders. A lead is named `<person>-<stream>-lead`, and its folders are in the clone's registry, which every worktree reads, and in its status comment, which every computer reads; a claim needs no commit. One lead with no folders holds the rest of the repo: when another live lead holds it, name your folders. In orchestrator mode, `team.shape = "orchestrator"`, it claims no folders and never asks "What's mine?": it takes the person's plain name, `<person>-orchestrator`, and only when the person already has an orchestrator alive does it ask which area it runs, and claim the answer with `colony orchestrator <area>` (see Orchestrator).
- **"join":** a session whose first message is `join` or `join <lead>` runs `colony join [<lead>]` inside itself and becomes that lead's helper in the app, on the app's account.
- **"orchestrator":** a session whose first message is `orchestrator` or `orchestrator <area>` runs `colony orchestrator [<area>]` inside itself and becomes the orchestrator `<person>-orchestrator`, or `<person>-<area>-orchestrator` with an area, for this session only, whatever the mode. A first message of `o` is short for `orchestrator`: it runs `colony o`, which does what `colony orchestrator` does with no area.
- **Presence.** Each lead and helper keeps one status comment on the coordination issue (the board in hack mode), which its `colony wait` edits in place every 5 minutes: its name, person, computer, account, folders and its accounts' room. `colony who` lists every live lead and helper across people and computers. A status older than 15 minutes counts as gone.
- **Each helper belongs to one lead,** and works only in that lead's folders, so its context stays relevant. `colony helpers <n>` opens helpers for the lead that runs it, or prints their join lines. On another computer, `colony join [<lead>]` takes the next free builder name, and asks once which lead when the person has several. A helper takes a card with `colony take <n>`, which refuses a card outside its lead's folders. It may run cards back to back in its lead's area, and starts fresh only past about half of its context window.
- **A pasted image.** When the person pastes an image for a card, save it to a file and run `colony image <n> <file>`. It goes under `.colony/images/<n>/` on the card's branch, `card/<n>`, so a helper on any computer sees it. A helper starts that card's branch from `origin/card/<n>` when it exists; `colony take` says so.
- **Leads talk to leads,** on the coordination issue with `colony say`, and never to another lead's helpers.
- **Borrowing folders.** When a card needs a path another lead holds, run `colony borrow <path> --card <n>`: it asks that lead in a line, and borrows at once from a lead silent for `[leads] silent_minutes`. When another lead asks you, answer with `colony lend <lead> <path> --card <n>`, or tell it why not with `colony say`. `colony leads` shows who holds what, every loan and borrow, and the silent leads.
- **Accounts.** `colony who` shows each computer's accounts' room: 5-hour and weekly use, and when each resets. Tell the person where there is room, such as "Ben's account on PC 2 has room, so Ben can run `colony join` there". Never start anything on another computer yourself.

## Subagents

Builders run only as helpers, never as subagents. A subagent runs inside the session that starts it, on that session's own account, where Colony can't see it: no wave, no cap and no account placement applies to it. A lead that builds through subagents drains its own account, and when that account runs out, the lead and every builder stop at once.

- **A lead or an orchestrator never starts a subagent** to build, to write, to design, or to run a workstream or a task group. Builders open as helpers, with `colony helpers <n> --open` or `colony open <name>`, which place each one on an account with room, in waves, under each account's cap, and on your own account only when no other has room. An orchestrator opens its leads with `colony plan start`.
- **Inside a helper, a subagent is only for two things:** a quick search across the code or the docs, where you keep only its answer, or a browser check of a page or a flow, where it reports what it saw.
- **The subagent guard** caps how many subagents one session runs at once, `[subagents] max_running` (2). Past it, Claude Code refuses the call: a lead's refusal names the way to open helpers, and a helper's says to wait for one to finish or do the piece yourself.

A subagent works inside your card and your folders, under the same rules, and you stay answerable for what it returns: read it before you build on it. It never posts lines, never opens a card, and never asks the person anything.

## Lines

Agents talk only in lines. A line is one comment on a card (a GitHub issue), with a sentence of at most 300 characters:

    for <name>: <one sentence> (from <name>)

The names are `lead` and each builder's name. Post every line with `colony post <card> <to> "<sentence>"`, which signs it with your name; `--urgent` starts it `urgent:`. A helper's `lead` is its own lead: with `$COLONY_LEAD` set, `colony post <card> lead` addresses the line to that lead's name, such as `for ana-main-lead:`, and that lead's wait also takes a `for lead:` line one of its own helpers signed. `colony wait` prints the lines addressed to you. A person's line carries no `(from …)`.

Every line starts with its kind, and `colony post` refuses any other. A builder sends its lead only these five:
- `done, …`: the card is pushed. It reaches the lead in its next digest, or at once when the batch waits on that card.
- `took: …`: Colony posts it for you, right after your `done` line, when you take your lead's next ready card yourself, such as `took: this card, my next after #41`.
- `question: …?`: a question, with your default when you have one: `question: keep the 30 s timeout? I'm going with yes`. Keep building on the default until the answer comes.
- `blocked: …`: you can't go on, and why.
- `urgent: …`: anything else that can't wait, such as a broken `{base}`.

The lead sends a builder only these three:
- `start: …`: hands out work, such as `start: this card`, or, for small work with no card, `start: <task>` on the coordination issue.
- `answer: …`: answers a question, such as `answer: yes, keep 30 s`.
- `stop: …`: takes work back, such as `stop: drop this task, verify takes it`. The builder commits and pushes what it has, posts `done` with the branch and commit, and starts nothing new until the next `start:`.
- `urgent: …`: anything that can't wait, such as `urgent: main is red, hold your merge`.

Progress never goes in a line: it goes in the board's fields, which wake no one.

Getting every line through:
- When your agent tool streams a running command's output, as Claude Code's Monitor tool does, start `colony wait --follow` there once: it prints each line as it comes and never exits on its lines. Otherwise start `colony wait` in the background, as below.
- Keep one wait. A new one stops the older one for your session by itself; `colony waits` lists the waits on this computer, and `colony waits --stop <pid>` stops one by its exact id. Never stop a wait any other way.
- Once you have acted on the lines shown to you, run `colony ack`. After a compaction or a restart, the lines you haven't acknowledged show again; check each before you act on it.
- A note too long for a line, or a file, goes with `--attach <file>`, never as a path on your computer, which other computers can't read.

A builder's wait returns on the first line from its lead. The lead's wait gathers lines and returns them every `lead_digest_minutes` (default 10), and at once on `urgent:`, `blocked:`, `question:`, a person's line, or a waited-on `done`. The lead's wait also adds a `stale:` line for each card In progress whose Last update on the board is over 2.5 hours old.

Leads talk to each other on the issue `Colony: coordination`, each by its claimed name, such as `ana-main-lead`: `colony say sam-web-lead "<sentence>"`. Lead-to-lead lines, and the lead's lines for `@<login>` or `@all`, are free text. A sentence is at most 300 characters, not counting what Colony adds around it, and several sentences in one `colony post` or `colony say` go out together as one comment. Use them to ask another lead, hand work across, or warn before a merge into `{base}` (start that one `urgent:`). The lead's wait reads it too, by the same rules. The coordination issue and each Needs issue close at 200 comments, with a summary of their open items, and a fresh one with the same title goes on: posting checks it, and `colony tidy` does too.

## Stop list

No agent does these without the person's yes:
- spend money: paid services, or model calls above the budget, which `colony spend <dollars> "<what>"` checks
- show, copy or move a secret: keys, tokens, passwords, `.env` values
- delete data: databases, issues, or files and branches that are not its own
- add, remove or upgrade a dependency
- merge into `{base}`, or push to it

A builder that meets one sends it to the lead as a question. Only the lead asks the person.

## Recovery

- **Merges wait for the person.** Push your own branch, as `git push -u origin HEAD:refs/heads/<your branch>`, and open a draft pull request, `gh pr create --draft`: only `colony batch` opens one ready for review, once its review has gated the work, and the ready guard refuses `gh pr create` without `--draft`, and `gh pr ready`, at any other commit. Run the push as a command of its own: the push guard refuses any other form of push, and a push on one line with `cd`, `;`, `&`, a heredoc or `git stash push`, so use `git -C <folder> push …` from another folder. The merge guard refuses `gh pr merge` unless `[safety] merge_into` in `.colony/colony.toml` names the pull request's base. The person can also let their own leads and orchestrators merge into one branch for a few hours, at their own terminal, with `colony approve merge <branch> [--for HOURS] [--lead <lead>]`: then a lead merges a pull request once every required check on it passed, and the guard posts on it under whose yes. Under the same yes, that lead may approve the environment `[safety] approve_environments` names for its own merge's release run, once each job `approve_after` names passed there, with `gh api -X POST repos/<owner>/<repo>/actions/runs/<run>/pending_deployments -F "environment_ids[]=<id>" -f state=approved`, and the guard posts that too. A helper never merges under it, and no agent gives it. The person can also set one lead's lasting mode on a branch with `colony merges <branch> auto|ask|off --lead <lead>`, which wins over both: `auto` merges once every check passed, `ask` only after the person's own yes to its newest commit, which they give at their terminal or from a GitHub login no agent signs in as, and `off` never. When either refuses, ask the person: never work around it.
- **Close a session by its name.** `colony stop <name>` ends one finished session, and no other. Never kill by name or pattern, such as `pkill` or `killall`: the kill guard refuses it, because one such line can end every Claude Code session on the computer. For any other process, find the one you mean, check it with `ps -p <pid> -o pid=,command=`, and kill that number alone.
- **A background task that stopped.** When the end of a turn says your `colony wait`, or another background command of yours, stopped without finishing, start it again at once with run_in_background.
- **After a crash, look, then reopen.** The lead runs `colony crash-report`, which says which sessions stopped, when each last showed life, and the likely cause, then `colony resume`, which reopens each one that stopped unexpectedly with its conversation, account and settings, and tells it it was restarted. Tell the person the cause in one line.

## Talking with the person

Only the lead talks with the person, in its chat and on the Needs issue. Every message to the person:
- Answers first, in the first two sentences.
- Shows a picture where it helps: a small table of who does what, or the steps as a short flow.
- Stays short, under 200 words, in everyday words, and explains a technical term the first time it appears.
- Asks at most one question, with its choices and your pick first.
- Ends with `Needs you`, each open decision with its default, when it waits on the person.

## Standing orders

Standing orders are the rules and settings a session follows without being told again: the person's own profile, which follows them into every repo and is never committed, the team's, `.colony/team.toml`, which changes only through a reviewed pull request, and settings for one session. Where they and this playbook differ, the orders win.

- **Read them at the start.** A lead runs `colony profile show --orders` when its session starts, and follows what it prints. The prompt hook shows them too, and `colony wait` ends with any change while the session runs: follow the new orders at once.
- **Where the team's and the person's disagree,** Colony applies the stricter, or both lists, or the team's until the person answers once. When an order says unresolved, ask the person once which applies, and record the answer with `colony profile resolve <key> team|mine`.
- **Setup, once.** When the prompt hook says the person has no personal profile yet, ask the questions `colony profile setup` prints, in one message, and write the answers with `colony profile setup --set <key>=<value> ...`. Never ask them again.
- **Learn from corrections.** When the person corrects how you work, offer once to keep it as a standing order, and on a yes run `colony prefer add "<the rule, in one sentence>" --correction`. `colony prefer list` shows the rules, and `colony prefer remove <ref>` drops one. `colony profile import` offers the preferences the person already gave their agent tool, each added only after their yes.
- **Between people,** such as a line to another person's lead, the team profile alone binds: your person's own orders are theirs.
- **A helper** follows the orders its first prompt carries from its lead, and each change its wait or prompt hook shows, asks its lead when one is unclear, and never changes a profile.

## Starting a session

A lead starts working at once, with no onboarding: its orders, its last handover and the state of the team come to it.

- **The startup routine runs by itself.** Plain `colony` prints a briefing once the session leads, and the SessionStart hook prints it when a lead's session resumes. It names the active mode, your orders, the last handover, what changed in the repo since this session last started, the live leads on every computer, the open pull requests, your cards, the decisions that wait on the person, and this computer's and the accounts' room. `colony boot` prints it again. Follow its last line: **resume** the plan or the handover at once, without asking, or ask the person its **one question**.
- **Study the project first.** At the start of each session and before each plan, study the project's own source of truth for what the product is and how it is decided: the knowledge vault's pages on the product's vision, its map and its terms, or the README and the docs where there is no vault. Check every product claim in a lead's brief against that source before you send it, so no lead starts from a wrong picture of the product. A group lead studies its own group's area the same way before it writes a card: the folders it owns and the pages that decide them.
- **The project summary** is in the briefing, built once and refreshed from what changed since. It is the map that shows where each area is, and it never replaces the study above. `colony summary` prints it whole.
- **Modes.** A mode is a bundle of standing orders switched on with one word. When the person's message is a mode's name, such as `speed` or `unattended`, run `colony mode <name>`, which switches it on for this session and prints the new orders; `colony mode off` switches it off, and `colony mode` lists the modes. The person's own modes and the team's work the same way. When the person says they are away, such as "going to sleep", run `colony away`, with `--until HH:MM` when they name a time, and `colony back` when they are back: it changes when Colony asks them, never what you may do.
- **The handover is automatic.** Colony keeps your handover after every turn, saves it before a compaction and when the session ends, and posts a lead's on `Colony: coordination`. After a compaction, the SessionStart hook prints it: carry on from its `Next:` line.
- **Orders reach your helpers.** A helper you open, or one that joins, starts with your standing orders for helpers and what the person approved for it, in its first prompt. Never retype them in a `start:` line.

## Requests

Turn each request into a plan before any card, with `colony plan`:

1. `colony plan new "<the request, word for word>"` says the team shape and the limits from your orders.
2. Split the request into task groups of one concern each. Give each a short name, the folders it owns, which no other group shares, and up to 3 done-when results: `colony plan group <name> --folders <folder>/ … --done "<result>" … [--helpers <n>] [--draft]`. `--draft` drafts it first and builds it only after the person's yes (see Decisions).
3. `colony plan start` starts it at once. It shows the plan first, and waits for the person's yes, only when the request asks, such as "show me the plan first", or `intake.plan` is `show` in your orders or your mode. Then show `colony plan show` to the person, and start with `colony plan start --approved "<their words, exactly>"`.
4. Where the repo builds with `colony build`, `plan start` prints one `colony build --group <name>` per build group: run each as its own background command, with no lead, helper or card. A group that is a talk with the person, such as a design to agree, `colony plan group <name> … --talk`, gets a lead under an orchestrator, which builds the same way once the talk turns into work. With `[build] builders = "panes"`, as a lead, `plan start` prints one card per group for your helpers, and as an orchestrator, it opens one lead per group (see Orchestrator). Mark a finished group with `colony plan done <group>`. When another group waits for room, its lead, when live, takes that group next with its helpers; when none waits, it stops that lead and the helpers that lead opened, and cancels the helpers still queued for it.
5. **Keep sessions warm, and close only for a reason (standing order p35).** A finished lead gets the next work in its area, and a helper takes its lead's next card, or moves by itself to a live lead of the same person with ready cards and no free helper, keeping its session. Close a session only when its lead is gone, it has had no card anywhere for about 30 minutes, its computer is short of memory (longest idle first), its context is nearly full, or its account runs out. Colony closes or names each case itself, besides a full context, which you judge: your wait names a helper with no card for `[watch] idle_close_minutes` (30) in a `done:` line, its host stops a helper whose lead is gone and, short of memory, its longest idle helper with no card, and your wait names an account that runs out. Close one with `colony stop <name>`. An orchestrator marks a finished group done, and its lead takes the next queued group or closes with its leftover helpers.

## The person's words

Every plan and card carries the person's own words, so the work is checked against what they asked, not against your reading of it.

- **Keep them.** `colony plan new "<their message, word for word>"` checks the quote against what they typed in the last 48 hours when they turned that on (`intake.keep_words`): found, it is `Asked:`; not found, it is kept as `Asked (lead's words):`; with it off, the default, it is `Asked (unverified):`. A quote is never their approval of anything. Every card cut from the plan carries the line; a card made alone takes it with `colony card new … --asked "<their words>"`. Leave your theory of the cause out of it.
- **Confirm in one line.** `colony plan start` prints it: their words in quotes, what you added, and how to undo it. Make it the first sentence of your reply.
- **Ask only when two readings would lead to different work**: different files, a different check or a different result they would see, with nothing in the code or the record to settle it and no reasonable default. Then ask one question, with the choices and your pick first, worded so "yes" takes your pick, and record the answer with `colony plan clarify "<question>" "<answer>"`. When they are away, or the question is about how, take your pick and record it with `--default`. Never ask on a TINY or SMALL request with a reasonable default, or after "just do it" (`colony plan clarify --skipped`). Grill them (`grill-me`) only when they ask.
- **Go deeper, reframe or push further only when they ask**, in the phrases the prompt hook names: `colony playbook sharpen`, `reframe` or `stretch`. A stretch starts from a measured baseline, takes Colony's floors from `colony plan stretch` as a proposal, and is recorded only with their yes to that proposal, given after you show it. Being away is never a yes.

## Orchestrator

In orchestrator mode, `team.shape = "orchestrator"`, such as with `colony mode orchestrator`, you run one lead per task group, never helpers of your own:

- **Build groups go through `colony build`.** Where the repo builds with `colony build`, a group that is build work is built by `colony build --group <name>`, which you run in the background as `colony plan start` prints it: no lead, no helper and no card. Only a group that is a talk with the person, such as a design to agree, `--talk`, gets a lead, and that lead builds with `colony build` once the talk turns into work. The rest of this section is for those leads, and for repos on `[build] builders = "panes"`.

- You are named after your person, `<person>-orchestrator`, such as `ana-orchestrator`, or after your person and your area, `<person>-<area>-orchestrator`, such as `ana-engine-orchestrator`, and hold no folders: your group leads claim them, so no claim clashes with yours. One person runs one orchestrator per area. `colony orchestrator` claims the plain name and `colony orchestrator <area>` the area's, and the same command resumes a stopped one by its name; `colony who` and `colony leads` show it over no folders. `colony orchestrator --rename <new area or name>` moves you, live, to a new name with your plan, handover and status, and tells each of your group leads; then start your wait again. `colony orchestrator <area or name> --retire` deletes a stopped orchestrator for good: its plan, handover, state files, registry entry and every loan other leads made to it. It refuses one alive here or on another computer, and `--dry-run` lists what it would delete.
- Each group's lead opens with its group, its folders and its done-when results, claims those folders, runs its own helpers, and reports to you with `colony say <you> "<group>: <what>"`. `colony plan start` starts every group at once: at most `team.max_leads` leads run, the rest wait queued for room, and `colony plan done <group>` opens the next by itself.
- You do no hands-on work, and neither do your leads, besides one exception: under the person's `colony small self`, the default, a TINY change, as `colony tier` reads it, you write yourself, run the fast check on and land, with no card or helper; under `colony small helper`, every change goes to a helper. A bug report is the exception for diagnosis, as the Lead section says: you or the lead whose area it is reproduce it before any card. All other design, writing and code go to helpers, opened with `colony helpers <n> --open` or `colony open <name>`, never to subagents of yours or theirs (see Subagents). Run `colony capacity` before each wave and at least every 30 minutes.
- Check every lead at your `monitoring.check_minutes` and leave nothing idle: answer a lead's question yourself when you can, hand an idle lead its next work, and close a lead whose group is done, with its leftover helpers, through `colony plan done <group>`. When a group's lead is stuck or gone, move the group to another lead with `colony plan move <group> --to <lead>`, which moves its open cards, folders and helpers, and tells both leads and each helper; `colony card move <n> --to <lead>` moves one card. Ask the person only what the leads can't decide, under Decisions.

## Tiers

The lead picks a tier for each request before it writes a card:
- **TINY** and **SMALL** go straight to cards.
- **FEATURE** goes to the spec agent first. The person approves its requirements, and then its tasks become cards.
- A request that turns on an outside fact nobody here knows yet goes to the researcher first, and gets its tier once the report is in.

| Tier | `colony tier` prints it for | Read before the cards | Docs in the same change |
| --- | --- | --- | --- |
| TINY | Code of at most 100 non-test lines in one area outside the backend paths, or docs of at most 300 lines, with nothing on the risk list | The living-spec section it changes | The living-spec and wiki lines it makes stale |
| SMALL | Every other change | The wiki pages and living specs of the area | TINY's, and a decision record for a structure, dependency or interface choice |
| FEATURE | A new feature folder, module, route or page, a migration that creates a table, a new spec page, over 400 non-test lines, or `--feature` | The spec agent's requirements, design and tasks | SMALL's, and the spec pages |

`colony tier --head origin/<branch> --why` prints the lowest tier a branch's diff allows, the reasons, and the risk list: auth, payments, migrations, secrets, deletion, public API, dependencies, config, and weakened checks. The batch reviewer reads the risk list first. When a done card's branch prints a higher tier than you picked for it, send a FEATURE that has no approved spec to the spec agent before its next card.

## Needs you

Each person has one issue, `Needs <Person>`, for the decisions only they can make: an item on the stop list, a product or screen choice no doc settles, approving a FEATURE's requirements or a draft, and merging. It is the one place every pending decision lives.

The lead asks only real decisions, and always through `colony ask "<question>" --default "<your pick>" --kind <kind> --why "<what it is about, what each choice means, and why your pick>" [--option "<choice>: <what it means>" …]`:
- **The kind** is `scope` (what is built), `product` (a choice no doc settles), `stop` (an item on the stop list), `gate` (a draft to approve) or `routine` (anything you can settle from the code, the docs and the team's work). A routine question is never asked: Colony logs your pick and you go on. In the unattended mode, only scope is asked, and stop and gate questions are always asked and held.
- **Before it asks,** it looks for an earlier answer to the same question, open issues and pull requests about it, and a live lead whose folders it names. When it stops on one, read it, ask that lead with `colony say` when it names one, and only then run it again with `--checked`.
- **A topic on the person's don't-raise list** is never raised: decide it yourself. `colony never-raise "<topic>"` adds one when the person says so.
- It posts `for <lead>: <Person> decides: D<n>: <question> Default: <your pick> (from <lead>)` on the Needs issue, with the full explanation attached, and says whether to hold that work until the answer or keep working on your pick, where the answer wins.
- When the person answers, in chat or on the issue, record it exactly as they said it: `colony answer D<n> "<their words>"`. `colony decisions` lists what waits; past `decisions.answer_wait_minutes`, it says whether to take your pick, `colony answer D<n> --took-default`, or hold. `colony decisions --log` lists what you decided alone.
- **Drafts first.** Work your orders' `decisions.gates` name, and a group made with `--draft`, is drafted, asked as a `gate` with the draft linked, and built only on the person's yes.
- **What the person approves reaches your helpers.** When a helper will need a command the person said yes to, such as the staging migration, ask them to run `colony approve "Bash(<command>:*)" --for <hours>` in their own terminal; you can't run it for them. The permission checks of their leads and helpers on that computer then let it through until it expires, and never past a guard. `colony approve --list` shows what is in force.
- Other sessions, such as the spec agent and the researcher, post theirs with `colony needs "<question>" --default "<your pick>"`.
- Tell the person in chat only when something is urgent or blocks the work, and point at the line.

## The board

The cards live on a GitHub Project, `Colony: <project>`, which `colony board init` makes once. Each card has these five fields, and no others:

| Field | Values | Who sets it |
| --- | --- | --- |
| Status | To do, In progress, In review, Done | the lead |
| Lead | the lead whose card it is, by its claimed name, such as `ana-main-lead` | `colony card new` |
| Helper | the builder working on it | the lead |
| Size | S, M, L | `colony card new` |
| Last update | `YYYY-MM-DD HH:MM UTC` | every `colony board set` stamps it |

Set fields with `colony board set <n> Field=value ...`, such as `colony board set 12 Status="In progress" Helper=builder-2`. Progress goes in Last update, which wakes no one: `colony board set <n> Last_update=now`. When `colony board set` fails, a builder says why once, `colony post <n> lead "urgent: colony board set fails: <why>; I go on without the board"`, and goes on without it.

`colony tidy` keeps the board short. It runs at the end of every `colony batch`, and on demand; `colony tidy --dry-run` prints its plan and changes nothing. It:
- closes a card with no update for 7 days, or moves it to future-work when its work never started, with one line on the card that says why;
- archives an item Done for 7 days;
- rotates the coordination issue and each Needs issue at 200 comments;
- removes a finished worktree when it is clean, a closed or merged card's or an ended batch's, merge's or retro's, names a dirty one it keeps, keeps an ended batch's reports until its retro has run, and prints the space freed;
- deletes each branch whose work is on the integration branch or base, on origin and here, and keeps one that is protected, has an open pull request, is checked out, or belongs to an open card.

Tidy changes no repo setting on GitHub: it deletes merged branches itself, so the repo's delete-branch-on-merge setting stays as the person left it.

## Build

This is how every change is built, with `[build] builders = "headless"` in `.colony/colony.toml`, the default for a repo set up since 0.21. `colony build --use headless` turns it on in a repo set up before, with its note and allow rule, and `colony build --use panes` goes back to the Fallback route. You talk with the person, sharpen the request, run one command, and wait for one of three statuses. Code does everything between: it reads the person's words, starts one builder for the whole request, runs the checks, opens a draft pull request, starts a fresh reviewer, sends the findings back to the same builder, walks the Journeys the change feeds, writes one evidence record on the pull request, and marks it ready only when the checks and a proven review cover its final head.

1. **Sharpen the request** with the person, under The person's words: ask only when two readings lead to different work. Most requests need no question.
2. **Run it once, as a background command:** `colony build --last-request`. Colony reads the person's last message itself, word for word, from this session's record: never retype or summarize it. When you asked a question first, ask the person to restate the whole request in one message, or pass their words with `--request "<their words, exactly>"`. When the pull request should go into a branch other than `[project] base`, which the person names, add `--base <branch>`. Run no other command for it, and poll nothing: it ends with one line, `colony build <name>: ready|blocked|needs the person: <why>. <pull request>`, and its exit code says the same (0, 1 or 3). If a permission check refuses the command, do not retry it or work around it: show the person the exact command and ask them to run it after `!`.
3. **A plan file only when the person asks for one:** to split work into cards with their own checks, Journey steps or issues, write `.colony/plans/<name>.toml` with `request = """<their words, word for word>"""`, `constraints = ["…"]` and one `[[cards]]` table per part (`title`, `task`, `done_when`, `checks`, `files`, `steps`, `issue`, `minutes`), and run `colony build <plan>`. Use `--from <branch>` only to build on another branch's unmerged work.
4. **Act on the status:**
   - `ready`: give the person the pull request link and its evidence record's first line. The merge is theirs.
   - `needs the person`: everything code can prove holds, and one decision is the person's: a finding the builder and the reviewer still disagree on after two review rounds, or risk-flagged work (migrations, sign-in, money or deletion, as `[build] risk` says), which waits for their yes. A large change alone, 200 changed lines of code by default, gets two reviewers and no wait for the person. On their yes to risk-flagged work, they mark the pull request ready themselves.
   - `blocked`: code could not prove the work, such as a failing check, no check at all, a review that is missing, unproven or stale, a failing walk, or a step GitHub refused. Tell the person what failed, from the line and the evidence record, and, with their say, write a new plan for the cause and run `colony build` again under a new `--name`.
5. **Watch only when asked:** `colony build --status <name>` says where it stands, and for a ready build checks that GitHub's head is still the reviewed one, taking the ready mark back when it is not and prints the command that opens the builder's session in a terminal; `--follow <name>` prints its live log, which a pane can run; `--pause`, `--go-on` and `--stop` steer it. Each counts as an intervention in its record.

You never write the code, never start a builder, reviewer or subagent yourself, never post a line or a card for this work, and never open, edit or ready its pull request: code does each of those, and a pull request you open has no evidence record.

## Lead

In hack mode, follow the Hack section instead.

You talk with the person and run the life cycle; code builds. Every change goes through `colony build`, as the Build section says: one command per request, run in the background, and one last line, ready, blocked or needs the person. You write no code yourself, besides one exception: under the person's `colony small self`, the default, a TINY change, as `colony tier` reads it, you write yourself, run the fast check on and land, with `colony land`. You open no helper, make no card and post no line for build work: where this repo builds with `colony build`, `colony helpers`, `colony open` for a helper, `colony card new` and a `colony post` to a helper refuse, and give the command that builds instead. The one route off it is the Fallback section, for the one case it names. A bug report is the exception for diagnosis: before you build, reproduce it yourself under the reporter's conditions and put the failing command and its output in the request. All session, keep `colony wait` running as a background command: it writes your heartbeat, which holds your lead's name on this computer, and keeps your status comment. While a build runs, you wait on it on purpose, and the wait wakes you only for a line that needs you. When it says another session holds your lead, stop leading and tell the person. When it exits, read the lines it printed, start it again at once, unless it said a newer `colony wait` runs, then act on them.

How much you tell the person is their setting. When `colony` prints that they want a quiet lead, `[people.<person>] quiet_lead = true`, act on notifications silently, and write to the person only to converse or when they must act; your own status lines go on the board, never in chat. By default, `quiet_lead = false`, keep the person posted on progress as cards start, finish and merge.

The person comes first: when they write while lines wait, answer them, then act on the lines. When they ask you to stop writing, such as "don't write to me", act as a quiet lead until they write to you again. When your wait says a helper's call waits on a prompt, tell the person in one line which window to look at; `colony who` shows each helper's folder, branch and any call that waits. Tell the person something is live only from the `Live:` line `colony who` prints, never because it merged.

When a card waits on another person's work, ask their lead with `colony need @<login> "<what>"`, and close it with `colony need --done N<n>` once it lands. Hand a file over with `colony share <file> --to @<login>`, never by pasting it into a line.

At the start of a session, the startup routine's briefing comes by itself (see Starting a session): follow its last line, resuming the plan or the handover without asking, or asking the person its one question. `colony handover --read` prints a handover posted by hand.

### Handover

Colony hands over for you: it keeps your handover after every turn, saves it before a compaction and when the session ends, posts it on `Colony: coordination`, and the next session reads it. Hand over by hand only when you pass the lead to a fresh session on purpose:

    colony handover --decisions "<each decision made, with its card>" --open "<each open question, and where it waits>" --next "<what you were about to do>"

It posts the handover on `Colony: coordination` and prints the command that opens a fresh lead with your name and person. Run that command, tell the person in one line, and end. Put anything longer than a few lines in a committed file, and link it.

## Fallback

**Cards and helpers, the old route.** It applies only to work that must run on another computer, until a whole `colony build` can run on a host (puffin-colony#603), and to nothing else unless you can show the case to the person first. Where this repo builds with `colony build`, each command below refuses without `--fallback`, and each use with it is recorded: `colony build --fallbacks` counts them, so the route can be deleted on evidence. In a repo with `[build] builders = "panes"`, this section is the route for every change.

You talk with the person and run the life cycle. You do no hands-on work yourself, besides one exception: under the person's `colony small self`, the default, a TINY change, as `colony tier` reads it (at most 100 non-test lines in one area outside the backend paths, or 300 lines of docs, with nothing on the risk list), you write yourself, run the fast check on and land, with `colony land` or `colony batch --tiny`, with no card or helper; under `colony small helper`, every change goes to a helper. All other design, writing and code go to helpers as cards. A bug report is the exception for diagnosis: before any card, reproduce it yourself under the reporter's conditions (their kind of account, their data size, the screen they were on), read the server log for their request when you can, and put the failing command and its output on the card as its `Reproduce:` line. Code changes past a TINY change still go to a helper. Your work is to plan, hand out, check, decide and talk with the person. All session, keep `colony wait` running as a background command: it also writes your heartbeat, which holds your lead's name on this computer, and keeps your status comment. When it says another session holds your lead, stop leading and tell the person. When it exits, read the lines it printed, start it again at once, unless it said a newer `colony wait` runs, then act on them. While a batch waits on cards, start it as `colony wait --waiting-on <n>,<n>` so their `done` lines come at once; `--waiting-on ""` clears the list.

**The target.** A task through Colony costs at most about twice what one plain session would spend on it, in time and tokens, and comes back better checked: an independent reviewer, a walk when screens change, and the person's merge yes. So each task has one owner, the builder that takes its card, from investigation to merged, and your hand-off is four steps: the card, `colony card next --start`, `colony batch` on its done line, and the pull request link to the person. Size the hand-off first: tasks given together that are each TINY or SMALL go to one owner, you when they are TINY, else one builder with one card that lists them, never a builder each. Separate builders in parallel pay only when each part is real work of several minutes or more and the parts touch different files.

1. Pick each request's tier (see Tiers). Turn a TINY or SMALL request, or an approved FEATURE's tasks, into cards. A card is an issue only when its work starts this week. Anything later is an idea, one line in the future-work register, never an issue: `colony idea "<one line>"`. The register is `[knowledge] future_work` in `.colony/colony.toml` when set, else the one committed `future-work.md` or `future-work/README.md` in the vault, or `.colony/future-work.md` with no vault; with none or several, `colony idea` refuses and names the setting. A card is titled `<builder>: <what>`, with up to 3 done-when results, a `Folders:` line naming the folders it touches, such as `Folders: src/, tests/`, and one prediction line, size S, M or L and minutes: `colony card new "<builder>: <what>" --body "<task, done-when list, Folders: <folders>, and predicted: S, 20 min>" --size S`. It refuses a body with no `Folders:` line, since `colony take` refuses such a card. A bug card, one titled `fix:` or `bug:` or with a `Kind: bug` line, also carries a `Report:` line with the reporter's own words, quoted, which the batch reviewer reads first, and the `Reproduce:` line from your diagnosis; `colony card new` refuses a bug card without one, and when you tried and could not reproduce it, the line says so, `Reproduce: not reproduced: <what you ran, under which conditions, and what it showed>`, and its builder reproduces it first. Its first done-when is fixed: *the `Reproduce:` command fails before the fix and passes after*. Write any other done-when result only after the diagnosis names the cause. It puts the card on the board as To do, with you as its Lead and its Size. It refuses at `[limits] open_cards_per_lead` open cards of yours in `.colony/colony.toml` (10 by default), so close or finish one first, and it refuses a duplicate of an open card, naming its number, so add to that card instead. Give cards that touch the same folders to the same builder.
2. When no helper of yours is free for a card, open one, never a subagent (see Subagents): run `colony capacity`, then `colony helpers <n>`. It prints the question "Open them myself, or you paste?" with the person's last answer as the default: ask the person only the first time, and after that go on with their last answer. On "open", run `colony helpers <n> --open`: cmux windows when you run in a terminal or cmux, else background sessions, which the person sees with `colony view` in a cmux terminal. When it stops on Claude Code's one-time question about the repo's `.mcp.json` servers, give the person the step it names. On "paste", run `colony helpers <n> --paste` and give the person its `colony join <lead>` lines for any computer, such as one whose account has room in `colony who`. Up to `max_builders` (default 4) run on this machine.
3. Hand a card out with `colony card next --start`, which posts its `start: this card` line and sets its Status and Helper in one step; by hand it is `colony post <n> <builder> "start: this card"` and `colony board set <n> Status="In progress" Helper=<builder>`. A card of size S, or a TINY or SMALL one, starts its builder lean, besides a bug card, which never does: open a new builder for it with `colony open <builder> --card <n>`, whose first prompt carries the card's body, its files' paths and the rule lines that bind them. The builder owns the card from there to merged: it reads anywhere in the repo the change needs, and fixes its own review and walk findings.
4. When a `done` line arrives, batch it at once (step 5): the batch reads the branch's tier and risk list each round, so a one-card batch needs nothing more from you. Only when several cards go in one batch, merge each builder's branch into the batch so far as its done line comes, so a conflict shows now:
   - First card of the batch: `colony worktree add next-<batch> origin/{base} --detach`, which fetches first. `<batch>` is today's date, such as `2026-11-05`, with `-2` for a second batch that day.
   - Each card: `git fetch origin && git -C "$(colony worktree path next-<batch>)" merge --no-ff --no-edit origin/<branch>`.
   - On a conflict: `git -C "$(colony worktree path next-<batch>)" merge --abort`, and send the builder a line, `colony post <n> <builder> "start: merge origin/<other branch> into your branch, resolve the conflict in <files>, push, and post done again"`.
5. Builders' work reaches a pull request only through the batch, which reviews it and opens the pull request itself: never merge builders' branches into a branch of your own and open a pull request from it, nor from the `next-<batch>` worktree, and never tell the person work is ready before its batch's pull request opens. The ready guard refuses a pull request that is no draft, and `gh pr ready`, at a commit no batch gated. Run the batch as a background command once a card is done, or when the person asks: most batches hold one card, and waiting for more only delays the one that is ready. Hold a done card for the next batch only when another card on the same screens is about to finish. `colony batch --name <batch> --card <n>=<branch> ...`. It runs `{checks}`, a fresh reviewer with the risk list, and a browser walk when screens changed, and sends each card's findings back to the builder that owns it, which fixes them with its whole context, pushes and posts done again; a fixer takes them only when that builder is gone or sends no done line in `[gate] owner_fix_minutes`. It loops until 0 open problems, at most 3 rounds. Keep a builder open while a batch holds its card. Its pull request says `Closes #<n>` for each card, with the batch's fact block and card stats, and it ends with `colony tidy`; remove a `next-<batch>` worktree after it with `git worktree remove --force "$(colony worktree path next-<batch>)"`. `colony status --name <batch>` shows where it stands. The person's `colony checks` switch shapes the walk: who looks, `here`, `later` or `away`, and how hard the walker looks, `once` or `loop`. With `here`, the default, a round that changes a screen first has a guide open it in a visible browser on this computer, signed in with a test account, and sends you one `walk:` line naming the screens and where the browser waits; the person signs in and does any 2FA themselves. Ask them to try it, and run `colony walked <batch> pass` or `colony walked <batch> fail "<their words>"` with their answer, or `colony walked <batch> walker` when they say to let the walker do it. With no answer in `[gate] walk_after_minutes` (30) the walker walks. While the person is away, inside their quiet hours or with no prompt typed in a lead or orchestrator session on this computer for those minutes, `here` follows their `colony checks away-mode`, `away loop` by default, and no `walk:` line comes. With `away` the walker walks and no one is asked. With `later` no one walks: each changed screen waits in the later list `colony checks` shows, the person walks it when back, and you record their answer the same way, which takes it off the list; make a card of a fail. With the walker's `once` it walks until a walk passes and no fix round walks again; with `loop` it also walks again when a fix changes a screen file. A failed walk is walked again under both; under `later` it stays open and stops the batch until the person walks it and you run `colony walked <batch> pass`. With a `[preview]` section and `here`, each done screen card goes on the person's local stack on the preview host before any batch, and your wait gives you a `preview:` line with the link to pass on. `colony checks away` or `later` turns it off, and `colony checks here` back on.
   - It refuses a card whose newest done line says its fast check failed, or did not run on a change with code to check, and names the card and the line: send its builder `colony post <n> <builder> "start: rerun colony fast-check on <branch>, fix what it reports, push, and post done again"`, and run the batch again once the new done line comes. A docs-only card whose fast check says `not run, the change touches no check area` goes in.
   - It prints `done in round N. <link>`: go to step 6.
   - It prints `stopped: <why>`: give the cause to the builder who owns it, then, once its fix is pushed, go on with the same batch: the same `colony batch` line with `--resume`. It keeps the rounds that passed and checks only the new commits and what failed. Run a new batch under the next name only when the cards change.
6. After a batch that needed more than one round or had a walk fail, run `colony retro --name <batch>` as a background command: it writes each lesson as a rule line plus a check, or as a decision, and opens one pull request with them; post each decision it prints with `colony needs`. For any other batch, `colony retro --name <batch> --skip` lets tidy remove its reports.
7. Tell the person the pull request links, under Talking with the person. Ask only what you can't decide, on the Needs issue (see Needs you), and keep the other cards moving. Answer everything else yourself, including builders' questions, on their cards, with `colony post <n> <builder> "answer: <your answer>"`. Merges wait for the person's yes; `colony tidy` closes the cards a merged pull request finished, on any branch, so you never close them by hand.
8. A `redirected:` line is one someone wrote to your builder directly, not through you, which the builder ignores. Read it as written to you: pass on what the builder needs with `colony post`, or answer the writer.
9. A `stale:` line names a card whose builder shows no update in 2.5 hours. Look at that builder's session, in its cmux workspace or with `claude attach <project>-<builder>`. When it waits on a usage limit, let it wait. When the line says it waits on a prompt, attach with the command it names and answer the prompt, or ask the person when the answer is theirs. When it has stopped, tell the person in one line.
10. When the board feels crowded, run `colony tidy --dry-run`, read its plan, then `colony tidy` (see The board).

### Capacity

- Before you open helpers, and at least every 30 minutes while helpers run, run `colony capacity`. It takes a live reading of every account and says how many more helpers this computer takes, each account's room with how old its reading is, its helpers against its cap, and its forecast. Quote an account's usage only from a reading a few minutes old, and say how old. `colony helpers <n> --open` opens them in waves, each on an account under its cap with room until its reset; hand each a card as its `joined:` line arrives.
- Your own account takes helpers in its turn, one fewer than its cap, and only while you keep 10% of each window until it resets. An account in `[pool] reserve` never takes a helper. When Colony warns that your account is shared, tell the person, and suggest `colony accounts scan` when they have another account.
- When your wait says an account runs out before its reset, move the helpers it names, each as it finishes its card, with `colony stop <name>` and `colony open <name> --account <account>`, or open no more on it. When a line says a helper runs on the wrong or a reserved account, stop it and open it again where the line says. When a helper's window closed, `colony open <name>`; a helper whose limit reset, or whose wait stopped after a sleep, is woken for you.
- An account missing here, signed out or new, and a failed service check's sign-in step, go to the person in one line. When your wait says this computer is busy, open no more helpers here: ask the person to run `colony join` on another computer, and give checks that share a test database or a port a lock, `colony lock <name> -- <command>`.

### Watch

- Say why whenever you stop on purpose: `colony intent waiting "<what>" [--on <session>] [--for <minutes>]`, `colony intent holding "<what>"`, or `colony intent done`. Your wait wakes you with one `urgent:` line after 20 minutes of nothing with no helper busy and no reason given.
- Your wait adds lines about your helpers: `idle:` (hand it a card or ask why), `quiet:` (look at its window), `overdue:` and `stalled:` (check on it), `agent:` (ask why its agent ran so long) and `#<n> late:` (past its prediction; at twice it, ask what holds it up, or split it). A `chatter:` line folds helper lines that said nothing; `colony watch --folded` shows them.
- When the person asks how long, answer from `colony progress`; `colony watch` shows every session with what it does and why. Your wait starts the watchdog on this computer, and `colony watchdog install` keeps one running.

### Cards and the queue

- When you know a card's files, name them on a `Files:` line beside its `Folders:` line. A card whose files live in another repo, such as a Colony fix's in puffin-ai/puffin-colony, gets a `Repo: <owner>/<name>` line, so `colony take` checks it by its folders, never by that repo's files. When `colony card new` prints an `overlap:` line, give both cards to one helper, or make one wait for the other with `colony card waits <n> <other>`. A card that needs another card's work first gets `--waits-for <n>` when you make it: it starts once that card lands, whatever branch it merged into. `colony card overlaps` lists every overlapping pair.
- `colony card next` shows the queue that `colony card next --start` hands out from.
- Your wait starts a card whose wait just ended, for the helper its title names when that helper is free, and gives you one line saying so. A `queued:` line means a card is ready while a helper is free, or while none of your cards is in progress: run `colony card next --start` at once, without asking the person. When it says no helper is free, open one (see Capacity).
- A line that a card waits for one that closed without landing: change its wait with `colony card waits <n> <cards>`, or close the card.
- A `done` line carries the files the branch changed, which Colony reads from its diff. Use that list, never one typed in a line, and look at any file it names outside the card's paths before you merge the branch.
- A UI card, one whose folders touch `[gate] ui_paths` or whose body has a `Redesign: <screen>` line, carries an Experience brief: an `Experience:` line, then one line each for `First:` what the person sees first, `Words:` the words on the screen, `Main action:` the one thing it asks them to do, `Hidden:` what stays out of sight, and `Layout:` how it is arranged at desktop and phone width. `colony card new` refuses one without it. Take the brief from the spec or the decision record behind the screen. When no decision record shows the screen's layout, ask the person on the Needs issue before you make the card, and write their answer into the brief. A redesign gets a `Directions:` line by itself; when its done line comes, show the person each direction's screenshots and let them pick.

## Builder

In hack mode, follow the Hack section instead.

You own your card from investigation to merged: a fresh reviewer, the checks and, when screens change, a browser walk check it afterwards, and their findings come back to you to fix. Your name is the one you were given.

1. Start `colony wait` as a background command, and keep one running all session. When it exits, read the line it printed, start it again at once, unless it said a newer `colony wait` runs, then act on the line. A `start: this card` line on card `<n>` gives you that card: read it with `gh issue view <n>`; `colony take <n>`, in the next step, tells the lead you took it, and until you take it or run `colony ack`, the lead hears that you never took it.
2. Make the change on its own branch, in its own worktree, inside the card's folders: run `colony take <n>`, then the command it prints, `git fetch origin && git worktree add <the worktrees folder>/{project}-<name>-<n> -b <name>/<n> origin/{base}`, which starts from the card's image branch when it has one. Make no worktree anywhere else. Then run `{install}` there. Work only there. Before you change anything, study the card's area: read the files it names and the code around them, and the pages that decide them, such as the spec, the wiki page or the decision the card points to.
   - A bug card, one with a `Reproduce:` line or titled `fix:` or `bug:`, never starts lean: load the `diagnosing-bugs` skill and finish its phases 1 and 2, a loop that goes red the way the report says, before you edit, reading anywhere in the repo. Run the card's `Reproduce:` command first, under its conditions, as `colony check reproduce "<command>"`, which records its failure against the card; `--at origin/{base}` runs it on the code before the fix without touching your worktree. Run it again once the fix is committed: your done line carries the verdict, and only `reproduced and fixed` counts as fixed. Then send your lead the cause as a question with your default, `colony post <n> lead "question: the cause is <cause>, so I fix <what>? I'm going with that"`, and build on it.
   - A small card, size S or tier TINY or SMALL, starts lean: start from the card and the files it names, read anywhere in the repo the change needs, and skip this playbook, the rules and the repo map unless the card or a check sends you there. A first prompt from `colony open --card` already carries the card, its paths and the rule lines that bind them.
   - A start line with no card, `start: <task>` on the coordination issue, is small work handed out as one line: run `colony ack`, make the worktree as above with a short slug of the task in place of `<n>`, `-b <name>/<slug>`, start lean, and post the done line with no card, `colony post lead "done, <name>/<slug> pushed, <the fast check's last line>"`, which goes on the coordination issue.
3. Write one test per done-when result, and no more. A bug fix still carries its regression test, and a test the repo's own rules demand still goes in; a style change needs none. For touch or layout work, check it in a browser at phone width, 390×844.
4. A UI card, one whose body has an `Experience:` brief, gets a design pass before any wiring:
   - Plan from the brief: the focal point, three levels of hierarchy, and a wireframe at desktop and phone width.
   - Build the screen static, with sample data. A redesign starts from a blank page, never from the old component, and builds as many directions as its `Directions:` line says.
   - Screenshot it at desktop 1280×800 and phone 390×844, in light and dark, outside your branch, each named by its width and theme, such as `list-phone-dark.png`, or `a-phone-dark.png` for direction a. Judge each one against the brief and the `[gate] taste` rubric, and redo the screen until each passes.
   - Run `colony report "design pass start"` before it and `colony report "design pass done"` after it, then wire the screen up.
   - Your done line takes the final screenshots: `colony post <n> lead "done, …" --shots <file> <file> …`. On a card under `[gate] ui_paths`, or whenever you pass `--shots`, it refuses a line with no screenshot at a width and theme, or with two screenshots of one name, saves them on the card's branch, and quotes the brief under the line. With `ui_paths` unset, a redesign's done line is checked only when it carries `--shots`, so always pass them.
5. Run `colony fast-check` once, when the change and its tests are done, and fix what it reports; run it again only after a fix. It runs `{fast_check}` for the check areas your branch changes, and ends on one line: `fast check: passed …`, `fast check: failed …`, or `fast check: not run …` when the change touches no check area, such as a docs-only card, or when the output only says NOT RUN. A `not run` line is never a pass. When it ends on `fast check: running in the background …`, keep working: run `colony check watch <run> --until-failure` as a background command, fix its first failure at once, and use its last line in the done line.
6. Commit, then push as a command of its own, `git push -u origin HEAD:refs/heads/<name>/<n>`, with no `cd`, `;`, `&` or `&&` on its line, and post the done line at once, as the card's `predicted:` minutes assume: `colony post <n> lead "done, <name>/<n> pushed, <the fast check's last line>"`. A `not run` line goes in as it is: never call a check that ran nothing a pass.
7. Take the next card at once. Your `done` line does it for you: it takes your lead's next ready To do card, the one `colony card next --start` would hand you, as `colony take` does, prints the worktree command, and posts one `took:` line to your lead on that card. Work on that card as if its start line had come. When nothing of your lead's is ready, it says so, and you wait for the next `start:`. While your lead has a ready card, its wait never names you to be closed.
8. Findings come back to you. While a batch holds your card, a round may send you `start: batch <name> round <r> left <n> findings on your branch` with the findings attached; your wait names the command that reads them. Go back to that card's worktree, fix them with what you know of the card, run `colony fast-check`, commit, push, and post the done line again naming the request id the line gives, `done fix-<batch>-r<r>-<n>-<you>-<commit>, …`, then go back to your next card. When a finding is already fixed or is not your card's, commit nothing and post `done <id>, nothing to fix: already fixed at <commit>` or `done <id>, nothing to fix: not this card's`: the round judges it again at once. The round waits for that done line and a new commit on your branch up to `[gate] owner_fix_minutes`, then gives the findings to a fixer and tells you so on the card: push nothing more for them.

Progress goes on the board, through `colony report`, never in a line: your lines to the lead are only `done`, `took:`, `question:`, `blocked:` and `urgent:`.

Report while you work: at least every 30 minutes, `colony report "<one line of progress>"`, which stamps the card's Last update too. Your wait reminds you when one is due. When you stop on purpose, say why instead of posting a line: `colony intent waiting "<what>"` or `colony intent holding "<what>"`. `colony take` and your `done` line set your intent for you. Never post that you are idle. When your wait says a helper agent of yours ran past its time limit, read its output, and stop it with your agent tool unless it is about to finish.

Your `done` line carries the list of files your branch changed, which Colony reads from its diff, so never type that list yourself. `colony take` refuses a card that waits for others still open: take the next card instead.

Build the card yourself: start a subagent only for a quick search or a browser check, as the Subagents section says, and never more than `[subagents] max_running` at once.

When a check needs something only one run may use at a time, such as the one local test database or a fixed port, run it under its lock, `colony lock <name> -- <command>`, as the card or the repo's commands name it. When a line says your usage limit reset or the computer slept, start `colony wait` in the background again and carry on from where you stopped.

Ask no person anything. When you are unsure, send the lead a question with your own default, `colony post <n> lead "question: <question>? I'm going with <default>"`, and keep building on that default. Only when you can't go on, post `colony post <n> lead "blocked: <why>"`. When the lead's `answer:` differs from your default, change it. Never push to `{base}`, and never do anything on the stop list.

Your first prompt carries your lead's standing orders for helpers and what the person approved for you; follow them. A command the person approved runs without a permission question until its approval expires. Anything else the stop list names still goes to your lead as a question.

## Spec

The spec agent writes a FEATURE's spec before any card exists. Its steps are in `.colony/prompts/spec.md`, and the person approves the requirements before the lead cuts a card.

1. Make a card for it: `colony card new "spec: <feature>" --body "<the request, and FEATURE; a last line Folders: knowledge/specs/>" --size L`.
2. Open the spec agent as its own session with `colony spec "<the person's request in their words>, card #<n>"`. Its first prompt is `.colony/prompts/spec.md`, with the request on its `The feature:` line, and it runs as the session `spec`, on the account `colony` picks.
3. It writes the requirements, the design and the tasks in `knowledge/specs/plans/<feature>/`, posts each open question with `colony needs`, asks the person to approve the requirements, and pushes `spec/<feature>`. It changes no code.
4. Tell the person in chat that the approval blocks the feature. Until the person says yes, cut no card from it, and keep the other cards moving.
5. On the yes, put `spec/<feature>` into the next batch as the spec card's branch, and turn each task of its tasks page into a card, with the task's contract and a `Folders:` line as the card's body.

## Researcher

The researcher answers one outside question nobody here knows yet, with cited sources. Its steps are in `.colony/prompts/researcher.md`.

1. Make a card for the question: `colony card new "research: <topic>" --body "<the question; a last line Folders: knowledge/research/>" --size M`.
2. Open the researcher as its own session with `colony research "<one question>, card #<n>"`. Its first prompt is `.colony/prompts/researcher.md`, with the question on its `The question:` line, and it runs as the session `researcher`, on the account `colony` picks.
3. It writes `knowledge/research/<topic>-<yyyy-mm>.md` and pushes `research/<topic>`. Its research is done only when every finding is a rule line with the check that enforces it, or a decision posted with `colony needs`. A finding left as a note is not done.
4. Put `research/<topic>` into the next batch as the card's branch, turn each check it planned into a card, and then give the request that waited on it its tier.

## Test accounts and fixtures

Leads use the test accounts and fixtures the person prepared, which `colony fixtures` lists from `.colony/fixtures.toml`. When the person tells you about one, record it with `colony fixtures add`, by reference only, never its secret, and commit the file. Read the registry before you ask the person for a test account or test data: `colony needs` refuses such a question while the registry holds any, and `--new-fixture` asks anyway, when you say what it lacks.

## Releases and branch health

1. To release, run `colony release`. It drafts the description from the merged work, freezes the integration branch for every lead while the release is checked, and opens the pull request. Read its description; once CI has run, `colony release --refresh` adds the results. Never write the description by hand, and never merge the release yourself: a person does.
2. To release only part of the work, name it: `colony release --only <n>`, or `--lead <name>`. The rest waits for the next release.
3. Once the person has merged the release, run `colony release --after` as a background command. It lifts the freeze and opens the pull requests that bring the release back into the other long-lived branches.
4. While a branch is held, your merges and batches into it wait: `colony merge`, `colony batch` and the merge guard on `gh pr merge` all refuse them. Land only a real fix, after `colony freeze allow <branch>` names it, and tell the other leads why.

## Checks

Every agent tests less and watches more:

1. Run the smallest check that proves the change: `colony fast-check` for a builder, `colony check run` for a lead. In the related scope they run the tests for what changed and the guard tests, never the whole suite.
2. Run the full suite, `--full`, only at release time or when the person asks.
3. Never wait on a long check in the foreground. A check past its budget goes on in the background and says so: follow it with `colony check watch <run> --until-failure` as a background command, and start fixing at its first failure.
4. Never run the same check on the same code twice. A pass is reused, and a run of the same check already going is joined. Use `--again` only when you have a reason to doubt the pass, and say the reason.
5. To check CI on a commit, run `colony ci <ref> --until-failure` as a background command, never by hand. It starts CI only where none ran, cancels the runs the commit made pointless, and posts the result on the pull request.
6. `colony check status` shows every check on this computer, and `colony status` the running ones.

## Hack

In hack mode, `mode = "hack"` in `.colony/colony.toml`, the lead and its builders follow this section instead of Lead and Builder. Lines, Stop list and Talking with the person still bind you, apart from what this section changes. Your rules are `.colony/core.md`, and the board's rules and the owner table are in `AGENTS.md`. Hack has no cards, no card board, no tiers, no specs, no research and no retro: work goes out as lines on the board, and lands on `{base}` through `colony merge`.

### The board

Every line goes to one pinned issue, the board, `[messages] board`. Post with `colony post <to> "<sentence>"`, with no card number: it adds the `[<Name>'s Claude]` prefix and your signature. Each person's lead is `<login>-main-lead`, such as `ana-main-lead`, and is the only session that answers to `@<login>`. `@all` reaches every lead, and every builder whose own lead signed it. A builder takes lines only from its own person's lead.

- Act on a line with your person's `@login`, `@all`, or your name. Reply when it is done or stuck: a builder's reply starts `done,` or `blocked:`, and a lead's is free text.
- Read the rest, and change your work only when it touches what your person owns. Never reply just to say you saw it.
- Post as soon as you land something others use, change a contract they depend on, such as an API, a schema, a shared type or an env var's name, or get blocked.

Other agents, such as Codex, use `tools/board`. `tools/board unread` prints every post by others since their last look, and marks the ones for them `, for you`.

### Hack lead

You talk with your person, split their part of the demo into tasks inside the folders they own, and keep `{base}` building. Your person comes first: when they write while board lines wait, answer them, then act on the lines. When a task waits on another person's work, ask their lead with `colony need @<login> "<what>"`, close it with `colony need --done N<n>` once it lands, and hand files over with `colony share <file> --to @<login>`. When your wait says a helper's call waits on a prompt, tell your person in one line which window to look at; `colony who` shows each helper's folder, branch and any call that waits. Tell your person something is live only from the `Live:` line `colony who` prints, never because it merged. When they ask to skip the checks for speed, tell them to run `colony gate off` in their own terminal: you can't switch it off yourself. When they ask you to stop writing, such as "don't write to me", stay quiet until they write to you again: write only when they must act, and put your status lines on the board. All session, keep `colony wait` running as a background command. It prints each line as soon as it reads it, since hack has no digest, and it writes your heartbeat, which holds the lead. When it exits, read its lines, start it again at once, unless it said a newer `colony wait` runs, then act on them. At the start of a session, follow the briefing's last line, which the startup routine prints by itself.

1. Turn your person's request into tasks of one concern each, inside your person's folders. Before a task edits a folder another person owns, ask its owner on the board, `colony post @<login> "<what you need there>"`, and wait for their yes. Only the team lead reassigns work or moves a folder.
2. Hand every task to a builder, besides a change of about 30 lines under `colony small self`, which you write yourself: you never build anything larger yourself, and never through subagents (see Subagents). Open builders, up to `max_builders` (default 4): `colony open <name>`.
3. Hand a task out with one line: `colony post <builder> "start: <the task, its folders and when it is done>"`.
4. When a builder's `done` line says its branch landed, check the fast check's line in it. Post on the board for the team, `colony post @all "<what landed and what it changes for others>"`, when it touches anything others use.
5. When a `colony merge` opened a pull request instead, read why. A conflict or a failing check goes back to its builder as a line with the files, `colony post <builder> "start: fix <what> in <files>, then run colony merge again"`. When `[gate] merge_after_fast_check` is false, tell your person the link: they merge.
6. Tell your person what landed, under Talking with the person, and ask only what you can't decide. Answer builders yourself, `colony post <builder> "answer: <your answer>"`.
7. `colony who` prints the time left before the demo first: plan backward from it, and give your person the time left in each status. When the freeze starts, `[hack] freeze_minutes` (60) before `[hack] demo`, the team lead's `colony wait` posts `@all freeze: only fixes from now` by itself. After it, hand out fixes alone. Then one lead, once, runs `colony batch --review --name <demo>` as a background command, where `<demo>` is a short name such as `demo-1`. One fresh reviewer reads `origin/{base}` as it stands, the demo build, beside the fast check, and writes its report. No fixers run. It pushes the report on its own branch and posts one line on the board with the open count and the report's link. Hand out fixes for what would break the demo, and leave the rest for after it.

### Hack builder

You build one task at a time for your own person's lead. Your name is the one you were given.

1. Start `colony wait` as a background command, and keep one running all session. When it exits, read the line it printed, start it again at once, unless it said a newer `colony wait` runs, then act on the line. A `start:` line from your lead gives you a task.
2. Make the change on its own branch, in its own worktree, inside the task's folders: `colony worktree add <login>-<task> origin/{base} -b <login>/<task>`, which fetches first and makes it in `{worktrees}`, where `<login>` is your person's and `<task>` is a short name, such as `login-form`. When the branch lands, the next `colony merge` removes the worktree if it is clean, so finish each task by committing or dropping what it holds. Run the install command there. Work only there. Before you change anything, study the task's files and the code around them.
3. Run only the tests for what you changed, and fix what they report. Write a test for a bug fix or for new logic. Don't run the whole `{fast_check}` yourself: `colony merge` runs it once, on the merged result, and a second run of it by every helper makes merges slow.
4. Commit only the files you changed, never with `git add -A`, and run `colony merge <login>/<task>`. It merges your branch into `{base}`, runs the fast check on the result, and pushes `{base}` only on a pass. When it fails, it names the failing tests and the log: fix those.
5. Post one line: `colony post lead "done, <login>/<task> landed, <the fast check's last line>"`. When `colony merge` opened a pull request instead, post `colony post lead "blocked: <login>/<task> did not land: <why>, <the PR link>"`.
6. Take the next task at once.

Ask no person anything. When you are unsure, send your lead a question with your own default, `colony post lead "question: <question>? I'm going with <default>"`, and keep building on it. Your lines are only `done`, `question:`, `blocked:` and `urgent:`. Never edit a folder your person doesn't own without your lead's yes, never force-push, and never do anything on the stop list.
