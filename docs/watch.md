# Watching the team

A team of sessions needs someone to notice when one of them stops: a helper that went quiet, a lead that sat idle for hours, a card that runs far past its prediction. This page says how Colony watches, so a person doesn't have to. It flags only a session that is idle without a reason, so a session that waits on purpose never raises a false alarm. Every setting here is under `[watch]` in [configuration.md](configuration.md#watch), and every command is in [commands.md](commands.md#watch).

`colony watch` shows it all at once: each lead and helper with what it does and why, its last report and its helper agents, then what is worth a look, then the cards' progress.

## Intent: saying what you do and why

Each session says what it is doing with `colony intent`:

| Intent | Example | What the watch does |
| --- | --- | --- |
| `working` | `colony intent working "#41"` | Expects a report at least every `report_minutes`. |
| `waiting` | `colony intent waiting "#42 to land" --on ben-web-lead` | Raises nothing, until its end time passes, or the session it waits on stops. |
| `holding` | `colony intent holding "merges until the release checks pass" --for 90` | The same as waiting. |
| `done` | `colony intent done` | Raises nothing. |

`waiting` and `holding` need a reason. `--for <minutes>` gives the wait an end time; without one, the watch checks on it after `intent_hours` (4). `--on <session>` names the session you wait on, so the watch tells your lead when that session is gone, out of usage, idle or done. `colony intent clear` drops the intent, and `colony intent` alone prints it.

Colony sets the intent by itself at two moments: `colony take <n>` sets `working` on the card, and a helper's `done` line sets `waiting` for its next card, from its lead. A session stopped on its usage limit counts as waiting for the reset, and a lead whose helpers work counts as waiting on them.

The intent lives in `~/.colony/<project>/<session>-intent.json`, and goes out in the session's status comment at the wait's next poll, so a lead on another computer sees it. A reason is one line of at most 120 characters: a longer one is kept cut at 120, ending in `…`, with a note saying so. Colony refuses one that names a path on your computer, since the status comment is on GitHub.

## What the watch flags

The lead's wait looks at its helpers every `every_minutes` (2), and adds a line only for:

- **idle:** a helper that has done nothing for `idle_minutes` (20) and gave no reason. Its transcript says when it last acted.
- **quiet:** a working helper that missed two reports in a row.
- **overdue:** a wait or a hold past its end time.
- **stalled:** a wait on a session that is gone, out of usage, idle or done.
- **agent:** a helper's own helper agent that has run past twice `agent_minutes`.
- **done:** a helper still running whose every card for this lead is Done or closed, and which has had no open card on any lead's board for `[watch] idle_close_minutes` (30) since the wait first saw it so, one of standing order p35's reasons to close a helper: `#<n> done: <name> has had no card anywhere for <m> minutes, one of p35's reasons to close a helper: close it with `colony stop <name>`, or hand it a card`. It shows once per helper and card, and a helper handed a new card raises a new one when that card is done too. It doesn't show while the lead has a ready To do card the helper may take, one titled for no other live helper, since the helper's `done` line takes that card itself, or moves it to another lead of the same person with ready cards and no free helper.

A start line the helper never acted on has its own lines: a `warning:` in the digest when it goes again, then an `urgent:` until the helper runs `colony take`, `colony board set` on the card, posts any line of its own on the card, or runs `colony ack`, or until the lead stops the helper, moves the card, or the card closes ([messages.md](messages.md#start-lines-that-need-an-acknowledgement)). A wait that printed the line proves nothing, so a helper that never read it is raised, not counted as busy.

These lines wait for the lead's digest, and each shows once per stretch: the same helper idle for longer raises no second line, and one that works and then goes quiet again raises a new one. A session waiting, holding or done on purpose raises nothing, and neither does one stopped on its usage limit, which Colony wakes when the limit resets ([capacity.md](capacity.md#when-a-usage-limit-resets)). A helper whose tool call waits on a permission prompt has its own `urgent:` line.

The lead is watched too. When the lead itself has done nothing for `idle_minutes`, no helper of its is busy, and it gave no reason, its own wait wakes it with one `urgent:` line. A lead that has finished, or waits for the person, says so with `colony intent`.

The watch reads no screen and matches no words in what a session prints. It reads the intent each session gives, its transcript's times, its usage-limit record, and its status comment.

## The reporting rhythm

A working helper sends a short report at least every `report_minutes` (30):

```sh
colony report "the login form passes its tests; the phone layout is next"
```

The report goes out in its status comment, sets its intent to `working` when it was anything else, and stamps the card's Last update on the board. When a report is due, the helper's own wait reminds it with one line. When it misses two, its lead hears a `quiet:` line. Progress still never goes in a line to the lead.

## Helper agents

A helper may start helper agents of its own, such as Claude Code's subagents, for a quick search or a browser check alone: builders run as helpers, never as subagents, and the subagent guard caps each session at `[subagents] max_running` (see [safety.md](safety.md#the-subagent-guard)). The watch finds each one that runs, from the helper's transcript folder: what it does, when it started and when it last moved. They show in the helper's status comment, in `colony watch` and on the status page.

When one runs past `agent_minutes` (45), the helper's own wait tells it with one `urgent:` line, and again past twice that: the helper reads the agent's output and stops it unless it is about to finish. Past twice the limit, the lead hears an `agent:` line too. Colony can't stop an agent inside another session itself, so the helper stops it with its own agent tool.

## Progress and time estimates

Every card has a prediction, such as `predicted: S, 45 s` or `predicted: M, 3 min`. Its time runs from the lead's `start: this card` line to the helper's `done` line. `colony progress` lists your cards, and `--all` every lead's:

```text
- #41 (builder-2), In progress: 34 of 20 predicted min so far, past its prediction. dark mode switch
- #43, To do: predicted 30 min, not started. date picker on phones
Progress: 2 done, 1 in review, 2 in progress, 3 to do. About 70 minutes of predicted work is left; with 2 helpers at once, it ends near 15:40 UTC. #41 is past the prediction, so the estimate is low.
```

The estimate adds the minutes left on each card In progress and the predictions of the cards To do, and divides by the helpers working at once. A card past its prediction, or one with none, makes the estimate low, and the line says so.

When a card In progress passes `late_after` (1) times its prediction, the lead's wait adds one `late:` line, and one more at twice that, which asks what holds it up. Each card's issue is read once per change; `~/.colony/<project>/progress.json` keeps what was read.

## The watchdog

The watchdog is one process per project on each computer. It keeps watching when every session has stopped, such as when the orchestrator, or every lead, has hit its usage limit. It runs apart from every Claude Code session, with none of their identity, so a session that stops, hits its limit or closes leaves it running.

Each pass, every `every_minutes`, it:

1. starts again a wait that stopped: a session on this computer whose wait stopped while the session sits idle is woken with a prompt to start its wait again, unless it said it is done or waits for its usage limit;
2. tells an idle session about a background task of its that something stopped from outside, such as the agent tool or a crash, with what to start again. It reads the task files recovery keeps, and says what the session's own Stop hook would say at the end of its next turn, so the session hears it once ([safety.md](safety.md#recovery));
3. when no lead's wait runs on this computer, does that wait's part: wakes the sessions whose usage limit reset, and after a sleep, a restart of the computer or a restart of Claude Code starts again every lead and helper that stopped, but one a person stopped on purpose, and names them in one line on the coordination issue ([capacity.md](capacity.md#sleep-and-wake));
4. raises a lead or an orchestrator on this computer that has been silent too long to its person, as [who hears what](#who-hears-a-silent-lead) says, and a started plan group that has stalled to its orchestrator, as [a stalled group](#a-stalled-group) says;
5. logs each card running past `[improve] bug_factor` times its prediction as a Colony bug, naming the step it is stuck in ([cycle.md](cycle.md#self-improve));
6. keeps the status page current.

### Who hears a silent lead

A lead or an orchestrator is silent too long in either of two cases:

- **Past due:** its wait or hold is past due by `escalate_minutes` (60), even while its transcript still moves. A wait with no end time is due `intent_hours` (4) after it began.
- **Idle:** it has done nothing, with no helper busy on any computer and no reason given or its reason past due, for `escalate_minutes` past `idle_minutes`.

Who hears what, and when:

1. **The session itself** hears it first. Its own wait gives it one `urgent:` line as soon as its wait or hold is past due, or once it has been idle for `idle_minutes`.
2. **Its person** hears it next, through the watchdog on the session's computer, so it works after the session has ended. Their phone gets one GitHub mention for each stretch, on the session's card or the coordination issue. The mention says who is silent, since when, on which computer, and what the session said it waited on, such as `urgent: bo-web-orchestrator has been waiting on "the web group's leads" since 14:05 UTC, due 15:00 UTC, now 1 h 30 min past it; @bo, please look at its window on zerzar`. A lead's person comes from its name, `<person>-<stream>-lead`, and an orchestrator's from `<person>[-<area>]-orchestrator`.
3. **The status page** gets the same line, in an Urgent section at its top. The watchdog writes the page at once when that section changes, and keeps the line there until the session moves. A wait or hold past due moves when the session gives a new reason with `colony intent`, and an idle session moves when its transcript does. A new stretch brings a new mention. A restart of the watchdog, such as after a reboot, a login or a `quit_hours` exit, repeats no mention: it keeps what it raised in `~/.colony/<project>/watchdog-raised.json` and forgets each mark after two days.

A session that said it is done, waits for its usage limit to reset, or has been quiet past `quit_hours` raises nothing.

### A stalled group

A task group of an orchestrator's plan on this computer stalls when it started, isn't done, and has shown no progress for `group_stall_minutes` (60). Its progress is its start, and each report or intent change of its lead and the lead's helpers, such as a `colony take`, a done line or a `colony report`. Before it raises one, the watchdog reads the status comments on GitHub, so a lead on another computer counts too.

The orchestrator gets one `urgent:` line for each stretch, naming the group, its lead and its last progress, such as `urgent: plan group web of ana-orchestrator, lead ana-web-lead, has shown no progress for 1 h 30 min: its last was builder-2's intent working at 14:05 UTC: look at its lead's window, or stop the group`. The status page shows the same line in its Urgent section until the group moves. A group whose lead declared `colony intent waiting` or `holding` raises nothing.

The lead's wait starts the watchdog by itself when `[watch] watchdog` is on (the default) and none runs on its computer. `colony watchdog start` starts it by hand, and `colony watchdog status` says whether it runs, its last pass and its log. Started so, it ends after `quit_hours` (24) with no session alive on the computer.

For a watchdog the computer keeps running across restarts and logins, run `colony watchdog install`. On macOS it writes a launchd agent, `~/Library/LaunchAgents/com.colony.watchdog.<project>.plist`, and on Linux a systemd user unit, each set to start at login and again whenever it ends. Both carry your PATH and HOME, and nothing else from your environment. `colony watchdog uninstall` removes it. On other systems, `install` says which command to have the computer run at login.

`colony watchdog stop` ends it by its exact process id, from its heartbeat, `~/.colony/<project>/watchdog.json`. One runs per project on each computer: a second start says one runs already.

## The status page

The status page is one pinned issue, `Colony: status`, whose body the watchdog keeps current: a link the person can open on a phone. While a lead or an orchestrator is silent too long, the page opens with its urgent line ([who hears a silent lead](#who-hears-a-silent-lead)). It shows what is worth a look, the cards' progress with their predictions and when the work left ends, each account read on the watchdog's computer with when it was read and its forecast, and each lead and helper with what it does and why, its last report and its helper agents. A reading past `[pool] stale_minutes` says so, so an old number is never taken for today's; `colony watch` shows the same accounts with how long ago each was read. See [capacity.md](capacity.md#fresh-readings).

The watchdog writes it at most every `page_minutes` (5), only when something changed, and at least every 30 minutes so a reader sees it is alive. `colony watch --page` writes it at once and prints its link. Colony makes the issue the first time, and pins it when the repo has room for one more pinned issue. Set `[watch] page = false` to keep no page.

The page holds what the status comments already hold, plus card numbers and titles: never a path on a computer, a command's output, or a secret. On a public repo, anyone can read it, as they can the status comments.

## The dashboard

`colony dashboard` serves a local page at `http://127.0.0.1:7777` and opens it in the browser. It is for the person who runs many leads and helpers and wants one view of what waits on them, who builds what on which computer, and how the day went. Nothing runs unless you start it: it runs in the foreground of your terminal, Ctrl+C stops it, and stopping it changes nothing. `--port <n>` or `[dashboard] port` picks another port ([configuration.md](configuration.md#dashboard)), and `--no-open` leaves the browser closed.

The page is yours: the person who runs it, from `--person`, `$COLONY_PERSON` or the one person the config and your git or GitHub login name. Sessions, Needs you and You decided show only your own leads, your helpers and the decisions asked of you. Everyone else's leads and helpers show under **Others**, read-only. A session is the person its status comment names, else its lead's person. A decision is the person it was asked of, else its lead's person. When Colony can't tell whose page it is, it shows everything as yours, as before.

Every 30 seconds the page fetches itself again and swaps its body in place, so nothing flashes and a folded line you opened stays open. Top to bottom:

1. **Header:** the Puffin logo, the repo and branch, the Colony version, the live time, a ring per account on this computer with its week's use, when GitHub was last read, and **Refresh**. A ring turns amber past 80% and red when a window is full; a stale or missing reading is grey. Refresh reads all three GitHub sources at once, and a second press within 10 seconds reads nothing.
2. **Banner:** while anything waits on you, a line at the top says how many and jumps to Needs you.
3. **What you asked for:** a panel per task group of your plan that isn't done. Each is titled with the group's goal in plain words, its first done-when result, such as "Canvas on in production". Under the title are "1 of 4 tasks done" in words and an estimate from `colony progress`, such as "about 40 min left, done near 14:20". Until the dashboard has read the board's cards once, it says "tasks not read yet" there. Then comes a row per task:
   - What the card does in plain words: its `Summary:` line, which `colony card new --summary` writes, else its title without the builder it names. The summary wraps and is never cut mid-word.
   - Its state, in words and colour: working, waiting on you (a prompt, or a decision asked on the card), blocked (why), in review, done, not started, or no one on it.
   - "now:" with its helper's latest note for this card, or "starting" when there is none. A note that names another card first, such as "#2603: PR #111 CI failed" on #3620, never shows on it. Neither does a note from before the card started.
   - Its card number, helper, computer and account, in small grey text at the end, in full on hover.

   A plan whose lead is itself a group's lead is part of that group, so its groups get no panel of their own.
4. **Journeys:** with `[journeys] dir` set and a map in it, each journey as a tree, the trunk down the middle and each branch beside the step it leaves at, saying the step it returns to. Each step shows its name and count of checks, its colour, the date and short commit of its last check, and its last walk and look. A click on its name opens it signed in as its persona at its route, in a new tab, and a step with no link says why. Its second control opens its failing check's output, else its open card. See [journeys.md](journeys.md#the-dashboards-journeys-view).

5. **Sessions:** a panel per computer, this one first, with its load and helpers against its cap. On it is a tile per lead with a ring of its cards done, in flight and left, and "1 of 4 done" beside the ring in words. Inside the tile is each live helper, with what its card does, its "now:" note for that card, its card number and account in small grey text, and its minutes against the prediction, orange when over. A helper whose card has a prediction and a `Summary:` line shows the card's title and, under it, that summary in plain words, so the estimate can be judged against what the card does. A card with no `Summary:` line shows only its title. A session counts as gone when its wait stopped on this computer, with its pulse here older than 3 minutes, whatever its status comment still says. A lead with a fresh pulse here shows here alone, even when its status still names the computer it left. A lead shows its own state only while it is live on that computer: a gone lead's tile is grey and says "lead gone", and a lead with nothing live and work left is a grey pill under the panels. A lead gone a day or more with nothing live reads "stale · lead last seen 3 days ago" on its tile or pill, so its cards never read as live work. A card closed on GitHub counts as done whatever its board Status still says, so it never shows as in review, and one closed as not planned is left off the page. Every gone helper folds into one "+n gone helpers" pill. Each computer says whose it is: yours as "Zerzar (yours)", this one and any your host status or most of your sessions run on, and another person's by their name, such as "Buraks-MacBook-Pro (Burak)".

   **Others:** every other person's leads and helpers, what each works on, by person and on the computers they run on. Their lead that is gone, or was never seen, but still has open cards shows as a grey tile, `lead gone` or `lead not seen`, or stale with when its lead was last seen once it is gone a day, with a row per open card that says no one is on it, on the computer its last status named, else under "computer unknown". It has no button: you can't answer, approve or bring up another person's work from your page, and none of their decisions shows anywhere on it. The page refuses such a press too.
6. **Accounts:** each account in `[accounts]`, with its 5-hour and weekly use as bars, when each window resets, and its helpers against its cap. Click one to open it: the helpers on it, the forecast, how old its reading is, and its billing. An account whose folder is on another computer says so.
7. **Needs you:** a card for each session stuck on a permission prompt first, then each decision that waits on you, from `colony ask`, and each drafted plan group that waits for your yes, oldest first. Each card shows your default and opens to its details: the question, why it was asked, the options, its kind, who asked and when, and its issue. Each card has buttons: the decision's options with its default solid, and "Other…" for your own words. A press records your answer the way `colony answer <id> "<option>"` does, an Approve press approves the draft the way `colony plan approve` does, and the button shows that it took. A stuck session has "Bring up its window" when its terminal can be brought up, else it names the computer to answer on. With nothing waiting it says "Nothing waits on you".
8. **Work:** three columns, with each card in plain words. **Done** holds three things:
   - the pull requests merged since 00:00 on this computer's clock into a branch `[safety] merge_into` names, or into any branch when it names none, each by its title without its type prefix: `feat(dashboard): show the viewer their own waits` reads "Show the viewer their own waits";
   - the cards done;
   - the newest commits on the branch work merges into, read from your local git.

   **In progress** holds each card a live builder is on, with the builder, its branch and its note for that card, a stuck one first. **Planned** holds the To do cards of live leads and the newest ideas in future-work. A card no live session holds, because its builder stopped or its lead is gone, folds under "Older, no one on it (N)" in its column.
9. **Today:** a lane per lead, from its group's or its session's start to now while it runs, to its group's end when the group closed, or to its last sign, with a white tick for each pull request of its merged today and a line at now. A merge counts for a lead when its branch names a card on the lead's board (`<helper>/<card>`) or a plan group (`puffin/batch-<date>-<group>`). A lead whose times aren't known has no lane.
10. **The plan and You decided:** each plan group as a stacked bar of its lead's cards, running first and the done ones folded, where a closed group shows done whatever the board still holds; and the decisions answered in the last 24 hours with the answer.
11. **Improve:** what `colony improve` prints, from the same report, while self-improve is on and has logged something ([cycle.md](cycle.md#self-improve)); with it off, or nothing logged yet, there's no panel. First, any card running past its prediction now, or waiting past it since its `done` line, with the step it's stuck on. Then the last 10 finished cards, newest first, each as one line, such as "#7 S: 3 min, expected 2 min, ideal 1 min", linked to its card. Beside it:
    - each Colony bug its overrun logged, past `[improve] bug_factor` (1.5) times its expected time, while it ran, at its `done` line or while it waited after it, with its cause, such as "Colony bug: slow task: lock waits". A bug logged while a card waited after its `done` line stays on that task, even when the card runs again;
    - its quality: the review's open count, its fix rounds, a failed walk and any reopen or revert after merge, such as "2 open in review, 1 fix round", or "not batched yet";
    - its tokens, as its task's record in the self-improve history holds them from its `done` line, the same figure `colony improve` shows: measured in its helper's Claude Code transcripts on this computer the way `colony stats` counts them, else the tokens its prediction line names, each marked "measured" or "predicted", such as "tokens 1.5M measured". A card with neither says "tokens none recorded". Colony records no dollars per card: it has no real per-token price, so it shows no cost.

    Click a card to see its steps, such as edit, tests and lock waits, as one bar. Under the cards, Colony's overhead by step, its expected time above the ideal. Then the newest five rounds, each with its top causes and their counts, such as "slow task: edit (2)", and the bugs since the last round. Last, the trend by cause, the same table `colony improve` prints: each cause's bugs, minutes and tokens a task in the last round, against the round before and the release before, marked better, worse, mixed, same or new ([cycle.md](cycle.md#self-improve)). The panel reads nothing on GitHub for the cards' tokens, but it reads the board, at most every 10 minutes, to show the cards waiting past their prediction.

Every card, pull request, issue, decision, branch and commit links to GitHub and opens in a new tab.

Press **Open** on a session, or click a lead or a helper, to bring its terminal to the front. Each session's own `colony wait` saves its cmux workspace and surface in its pulse on this computer, and the dashboard runs `cmux select-workspace` and then `cmux focus-panel` with those ids, with no model call. A session outside cmux, on another computer, or on a Colony version before this one saved no ids, so its Open button is disabled.

**Ask about this**, on each decision, account and work item, copies a ready prompt to your clipboard: what the page knows about that item, and a question, such as the trade-offs of a decision's options. Paste it into a Claude session. The browser copies it, and the dashboard sends it nowhere and calls no model.

The page uses Puffin's glass look, frosted panels on warm charcoal, amber for what waits, orange for work in flight, green for done, and it follows your system's light or dark theme. It fits a phone without scrolling sideways, and loads no script, font or image from anywhere.

It costs almost nothing. It makes no model call and never fetches a usage reading: it shows the readings Colony already saved. It reads only what Colony already keeps: the state folder on this computer, and on GitHub the status comments, the board and the merged pull requests. It reads GitHub at most once a minute, one of the three each time, the oldest first, so none is more than three minutes old, unless you press Refresh. The Improve panel's tokens come from the self-improve history, with no GitHub read. The commits come from your local git, with no network call. A reload builds the page again at most every 30 seconds, and with no browser open it reads nothing.

The server binds 127.0.0.1 alone and answers only a request addressed to `127.0.0.1` or `localhost`. A GET only reads. A button's POST must come from the page itself, by its Origin, and carry the random token the server minted when it started and put in the page, so another web page can't press a button for you. Like the status page, it shows no path on a computer, no command output and no secret.

## Helper chatter

A helper that has nothing to do, or a wave of helpers joining, can send many lines that say little. The lead's wait folds them, so real results and questions reach the lead:

- A helper's line that only says it is idle, free, standing by or waiting for a card waits for the digest, even when it starts `urgent:` or `blocked:`, so it never wakes the lead by itself.
- When the digest prints, those lines become one, such as `chatter: builder-2 and builder-3 said they have nothing to do (4 lines folded)`. Several `joined:` lines become one, and a line that came several times shows once, with its count.
- A done line, a question, a person's line and every other line stay as they are.

`colony watch --folded` prints the folded lines, the newest 100. A helper with nothing to do says so with `colony intent waiting "<what>"`, which reaches the lead's watch with no line at all.
