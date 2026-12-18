# Starting a session

You open a session and start working at once. You don't tell the lead again who it is, how your team works, which accounts to use or what happened last time: your standing orders, the last handover and the state of the team come to it by themselves. This page covers the parts that make that work: the startup routine, the project summary, the automatic handover, modes, request intake, and the orders a lead passes its helpers. Your standing orders themselves are in [profiles.md](profiles.md), and what a lead asks you is in [decisions.md](decisions.md).

## The startup routine

When a session becomes a lead, Colony runs the startup routine without being asked: at the end of plain `colony` inside the session, at the end of `colony claim` and `colony orchestrator`, and from the SessionStart hook when a lead's session resumes. `colony boot` runs it again by hand, and `--offline` skips GitHub.

It reads, side by side and within 12 seconds:

1. **Your standing orders**, merged from the team profile, your personal profile, the active mode and the session ([profiles.md](profiles.md)).
2. **The last handover**: the automatic one this computer saved, and the last one posted on `Colony: coordination` for this lead.
3. **The project summary**, refreshed from what changed since it was built, and what changed since this session last started.
4. **The live leads on every computer**, from their status comments, and your helpers.
5. **The open pull requests** and **your open cards** on the board. A pull request from outside the team, someone not in `[people] logins`, or with no logins named, someone without access to the repo, shows as its number alone, `#57 from outside the team`: a title is anyone's text, and the briefing goes into the lead's context.
6. **The plan**, when one is open, and **the decisions that wait on you**.
7. **This computer's room** for helpers, and **each of your accounts' room**, with how old each reading is, from [capacity](capacity.md). It flags any of your accounts that is missing on this computer or signed out, any new signed-in folder not yet in the pool, any account whose forecast runs out before its reset, and another person's account that names this computer's default folder. When the sign-in there shows this computer's own team person, that folder counts as theirs here and the briefing only notes it; otherwise it warns. Online, it also warns when this computer's `gh` login is missing from `[people] logins`.

Then it prints a short briefing. Its first line names the active mode. A part not read in time says so, with the command that reads it, and the rest goes on: the session start hook keeps a budget of a few seconds, so it never waits on GitHub. Its last line is the next step, and it is one of three things:

- **Resume.** When a plan has task groups not done, or the last handover names a next step from the last three days, the lead carries on at once and asks nothing first.
- **Your setup questions.** When you have no personal profile yet, the lead's first reply asks its short setup questions, in one message, before any request ([profiles.md](profiles.md#setup-asked-once)). Its reply to your first request then holds the plan alone.
- **One question.** Otherwise the lead asks you one question: the oldest decision that waits on you, or "What should we work on first?" with its pick from the open pull requests and cards.

A briefing looks like this:

```
Puffin Colony briefing for ana-main-lead, 2026-11-24 09:00 UTC. Mode: unattended (from personal).
Orders: 14 in force; decisions: unattended; never raise: the office move (`colony profile show` lists them).
Last handover (2026-11-23 18:40 UTC, 14 h ago, saved when the session ended on Ana-Laptop):
- Next: task group web of the plan (started; done when: the screen loads)
Project demo: Demo plans your week for you. 412 files on origin/main.
Areas: web (230 files, TypeScript); api (120 files, Python); docs (40 files, Markdown).
Since this session last started, 14 h ago (a1b2c3d4e..e4f5a6b7c): 9 commits in web, docs; the newest: "web: the login screen".
Live leads: ana-main-lead (you) on Ana-Laptop, the rest of the repo; sam-web-lead on PC-2, web/.
Your helpers: builder-1, builder-2.
Open pull requests (2): #212 Login screen; #214 Docs for the API (draft).
This computer: 2 more helpers now, of 4 at once (8 cores, load 2.1).
Accounts: main: 5h 40%, week 63% (resets Sat 10:00 UTC), read 2 min ago.
Plan for "Ship the new onboarding": 1 of 3 task groups done.
Next: resume the plan at once, without asking: task group web of the plan (started; done when: the screen loads).
```

## The project summary

The summary is the map: it shows where each area is, so the lead need not explore the repo to find it. It never replaces studying the project. At the start of each session and before each plan, the lead reads the project's own source of truth for what the product is and how it is decided, the knowledge vault's pages on the product's vision, its map and its terms, or the README and the docs where there is no vault, and checks every product claim in a lead's brief against it before sending the brief. The playbook's Starting a session section holds that step, and `colony setup` hands it to a new orchestrator.

Colony builds the summary once from git: what the project is, from the top README; each area, its file count, its main languages and its purpose, from that folder's README or AGENTS.md; and the checks. It reads `origin/<base>`, the merged work, when it exists, else `HEAD`.

It is refreshed, not rebuilt. On the same commit it is reused whole. On a newer one, only the areas a change touched are read again. Each session also hears what changed since it last started on this computer: the commits, their areas and the newest subjects. `colony summary` prints it, and `--rebuild` builds it again from scratch. It lives in `~/.colony/<project>/summary.json`.

## The automatic handover

Every session hands over by itself, so a compaction, a crash or a closed window loses nothing:

| When | What Colony does |
| --- | --- |
| After every turn (the Stop hook) | Keeps the session's snapshot current on this computer, so a crash leaves the last turn's |
| Before a compaction (PreCompact) | Saves the handover, and posts a lead's on `Colony: coordination` |
| When the session ends (SessionEnd) | The same |
| When the session starts again after a compaction (SessionStart) | Prints the handover, so the session carries on from its `Next:` line |
| When a lead starts again | The briefing shows it |

A handover holds the next step, the plan's task groups, the decisions that wait on you and the ones taken alone, the branch and its uncommitted files, your last three messages and the session's last words. It is saved in `~/.colony/<project>/<session>-handover.json`, which only you can read. The briefing reads a posted handover only from a comment the team wrote, so an outsider's comment on a public repo never reaches it. What you said stays on this computer: the posted handover, in the shape `colony handover` writes, carries only the decisions, the open questions and the next step, and is posted only when one of them changed. A handover that can't post waits in the outbox. `colony handover` still posts one by hand.

## Modes

A mode is a bundle of standing orders switched on with one word: `colony mode orchestrator`, `colony mode unattended`, `colony mode plan-first` or `colony mode speed`, or one you or your team define. [profiles.md](profiles.md#modes) lists what each sets and how to define your own. They are not the same as a repo's Hack, Solo or Startup mode in `colony.toml` ([modes.md](modes.md)), which picks Colony's defaults for the whole repo.

Presence works the same way. Say "going to sleep", "I'm away" or "away until 08:00" as your whole message, and the lead runs `colony away`, with `--until 08:00` when you named a time; "back" runs `colony back`. While you are away no batch or preview asks you, ahead of your quiet hours and your last prompt, and the briefing says so. Being away changes when Colony asks, never what an agent may do: no mode can set who merges where, the budget, the decision gates or the never-raise topics ([profiles.md](profiles.md#modes)).

A session starts as a plain lead by default. In orchestrator mode, plain `colony` makes it no lead and claims no folders: it names it `<person>-orchestrator`, such as `ana-orchestrator`, and only when you already have an orchestrator alive does it ask which area it runs, for `colony orchestrator <area>`, which names it `<person>-<area>-orchestrator`, such as `ana-engine-orchestrator` and `ana-marketing-orchestrator`, one per area, over no folders. A first message of `orchestrator` or `orchestrator <area>` makes the session an orchestrator in any mode, for that session only, the way `join` makes a helper, and the same name resumes a stopped one, with its plan. `colony orchestrator --rename <new>` moves an orchestrator to a new name with its plan, handover and status, and tells its group leads. Its plans take the orchestrator shape whatever `team.shape` says.

## Request intake

You say what you want in one sentence. The lead turns it into a plan, with `colony plan`, before any card:

1. `colony plan new "<the request>"` keeps your words and says the team shape and limits from your orders.
2. The lead splits it into task groups. Each has a short name, the folders it owns, which no other group shares, up to 3 done-when results, and how many helpers it runs: `colony plan group web --folders web/ --done "the screen loads" --helpers 2`.
3. `colony plan start` starts the work. It shows you the plan first only when you asked for that in the request, such as "show me the plan first", or your orders or mode say `intake.plan = "show"`. Then it starts on your yes, kept word for word: `colony plan start --approved "<your words>"`.

Where the repo builds with `colony build`, `[build] builders = "headless"`, a group is build work or a talk with you. Each build group is one `colony build --group <name>`, which `colony plan start` prints and the lead or orchestrator runs in the background, with no lead, helper or card. A talk group, made with `colony plan group <name> … --talk`, such as a design to agree with you, gets a lead under an orchestrator, and that lead builds with `colony build` once the talk turns into work.

With `[build] builders = "panes"`, what starting means depends on `team.shape`:

- **A lead** gets one card per group, which it hands to its helpers.
- **An orchestrator** opens one lead per group, as its own session named `<project>-<group>-lead`. Each claims its group's folders, studies its area before it writes a card, from the code in those folders and the pages that decide it, runs its own helpers, builds nothing itself, and reports to the orchestrator with `colony say`. Every group starts with the plan: at most `team.max_leads` leads run at once, and the rest are queued for room in plan order, shown with their place in `colony plan` and `colony progress`. `colony plan done <group>` opens the next queued group in the lead slot it frees, with no second `colony plan start`. A group lead whose open failed, so it never claimed, or that has gone, opens again two ways:
  - `colony open <its name>`, such as `colony open ana-web-lead`, opens it at once. On the lead name of a group queued for room or done, it refuses and opens no helper of that name.
  - `colony plan start` run again opens each such lead. It leaves alone a live lead, and one opened under 10 minutes ago, which may still be starting.

  Either way, the group's lead opens with its folders and brief, never as a helper, and a group with a live lead gets no second one. An open that fails, such as a host's "not opened", says so and leaves the group as it was, so the next `colony plan start` or `colony open` tries it again.

A group made with `--draft` is drafted first, and built only after your yes on the draft, which `colony plan approve <group> "<your words>"` records. `colony plan show` shows where each group stands, and `--of <lead>` shows another lead's plan on this computer, such as a group lead reading its orchestrator's.

## The person's words

Every plan and every card carries your own words as its `Asked:` line, so the batch reviewer checks the change against what you asked, not against the lead's reading of it. A simple request still goes straight to work: no extra question, no extra model call, and nothing rewrites your message.

- **Kept and checked.** `colony plan new "<your words>"` looks for the lead's quote in what you typed. Found, the line is `Asked: "…"`; not found, it is kept as `Asked (lead's words): "…"`, so a paraphrase shows as one and is never refused. Every card `colony plan start` cuts carries the line, and a card made alone takes it from `colony card new --asked "<your words>"`, else from the lead's open plan; a card with none gets a note saying what to add. A bug card's `Report:` line counts as its `Asked:` line.
- **One line back.** When the plan starts, the lead tells you in one line what it recorded: your words in quotes, anything it added, the groups and the first done-when result, then "Say no to change it." Under 40 words.
- **Questions, rarely.** The lead asks only when two readings of your request would lead to different work, at most one question, with its pick first so "yes" settles it, and records the answer with `colony plan clarify`. While you are away it takes its pick and records it as a default. "just do it" means no question at all.
- **Phrases the prompt hook knows.** Matched only as your whole message, or its whole first or last sentence, never inside other words, with no model and no network call:

| You say | What happens |
| --- | --- |
| "just do it", "just build it", "no questions", "skip the questions" | No question on this request; the plan records `Clarified: skipped by the person` |
| "grill me", "interview me" | The lead runs the `grill-me` skill before any card |
| "go deeper", "sharpen this", "be ambitious", "what would an expert do" | The lead runs the `sharpen` skill on your request |
| "reframe this", "what is this called" | The lead runs the `reframe` skill on your request |
| "push this further", "push this harder", "be delusional", "10x this" | The lead runs the `stretch` skill: a measured baseline first, then `colony plan stretch` shows the target with Colony's floors as a proposal, recorded only on your yes to it |
| "stop pushing" | No stretch is run or offered for the rest of the session |
| "always push my features further" | The lead offers once to keep it as a standing order |

Each match is noted by its kind alone, such as `stretch`, in the session's ledger file, `~/.colony/<project>/sessions/<session>.json`, so you can count how often each part runs.

- **A stretch has floors.** `colony plan stretch` refuses without a measured baseline, fills the floors from what Colony already enforces (the fast and full checks, Journey evidence, `colony check reproduce` on bug cards, your budget, your merge, spend, release and scope settings), and keeps it as a proposal, a pending `scope` decision in the decisions ledger (`colony decisions` lists it), tied to the plan, you, the baseline, the target, the floors and the proof. It records the target only with your yes to that proposal, given after the lead showed it to you: a no closes it, a yes typed before it never counts, and a change to any of its terms, your budget or authority settings among them, voids it, so the lead must ask again. Quoting your words is never approval: an old message never widens the work. An ambitious request in one message, such as "make it seconds, not minutes", is the request itself and needs no stretch. With Colony keeping what you type, it checks your yes was typed after the proposal; without, the yes is recorded as unverified. Being away is never a yes.

### What Colony keeps of what you type

This is off unless you turn it on, on this computer: `colony profile set intake.keep_words on`, which prints what follows, as `colony profile setup` does. Then, to check `Asked:` lines, the prompt hook keeps what you type to a lead or an orchestrator:

- **What:** your last 20 messages per lead session, each cut to 4,000 characters, never a message Colony typed for you and never one that looks like it holds a secret.
- **Where:** only on this computer, in Colony's state folder for the project, `~/.colony/<project>/asked/<session>.json`. Never in the repository, a GitHub comment, a shared log or the call log. Only the words the lead quotes on a plan or a card leave this computer, as the request always did.
- **How long:** 48 hours. An older message is deleted whenever a hook or a command reads or writes the folder (every message you type, every session start, and every `Asked:` check), and on a timer: the lead's wait checks every 10 minutes, with its stale-card check, whether or not you type again. While no lead's wait runs on this computer, the file stays until Colony next runs.
- **Off, the default:** `colony profile set intake.keep_words off`, or the team's profile. The hook keeps nothing and deletes what it kept, an `Asked:` line shows as `Asked (unverified):`, and the plan's confirmation line says so.

## Orders reach helpers

A helper's first prompt tells it to study each card's files and the pages that decide them before it changes anything. A helper starts with its lead's standing orders for helpers, such as when the full suite runs, whether it may merge, how to write and what you approved for it, in its first prompt. That holds whichever way it opens: `colony helpers <n> --open` and its later waves, `colony open`, `colony join`, and a researcher or spec agent the lead opens. The orders are read through the profiles, with the lead's mode and session settings ([profiles.md](profiles.md)). The lead keeps them on its computer for a helper that joins there, and posts them on `Colony: coordination`, only when they change, for a helper that joins on another computer. The posted copy is the standing orders as text alone, never an approval. A helper reads it only from a comment one of its lead's own person's logins wrote, `[people.<person>] login` or a `[people] logins` login whose name is theirs, and reads nothing when `colony.toml` names none. Approvals are the person's, given at their own terminal on each computer ([decisions.md](decisions.md#approvals-reach-helpers)). `colony orders` prints them, and `--publish` posts them now.

## The hooks

`colony hooks install` adds these with Colony's other hooks, and the plugin carries them too. Each runs `colony session-hook <event>`, only in a Colony session, and always lets the session go on:

| Hook | Event | What it does |
| --- | --- | --- |
| SessionStart | `start` | The briefing for a lead; the handover after a compaction |
| PreCompact | `compact` | Saves the handover, and posts a lead's |
| SessionEnd | `end` | The same |
| Stop | `turn` | Keeps the snapshot current, in the background |
| PreToolUse | `tool` | Lets through a call you approved at your own terminal ([decisions.md](decisions.md#approvals-reach-helpers)). It runs only while an approval is live |
