# Capacity: accounts, limits and the computer

A team runs many sessions at once, on one or more AI accounts and one or more computers. This page says how Colony shares that out: which account each session uses, how many helpers open at once, what happens when an account hits its usage limit, how the team hears about expired sign-ins, how much one computer runs at once, how runs share a thing only one can use, and what happens after a computer sleeps. Every setting here is in [configuration.md](configuration.md), and every command in [commands.md](commands.md#capacity).

`colony capacity` shows all of it in one place: this computer's cores, memory, free disk and load, how many helpers, test runs and builds it runs at once, each account's room with how old its reading is, its helpers and its forecast, the accounts kept for a live lead, the sessions waiting for a limit to reset, and the locks held. It takes a live reading of every account first. `--json` prints the same for a script or another command. `colony accounts` lists every account on each computer; see [Finding accounts](#finding-accounts).

## The account pool

An account is one AI login a session can run on. For Claude Code it is a settings folder, such as `~/.claude` or `~/.claude-work`. Each person lists their accounts in order, `[people.<person>] accounts`, with the ones used only when nothing else has room in `last_resort`.

`[pool]` holds the team's rules for that pool:

- **The order of use.** `order = "pace"`, the default, works out each account's weekly pace: the weekly room it has left divided by the hours until its weekly window resets, at least one hour. That is how much it would have to use each hour so none of its week goes to waste. The account with the highest pace goes first, then the one with the most 5-hour room. It is a soft aim for choosing, never a limit: the caps and the fit check still decide how many helpers an account takes. So 95% left with a reset tomorrow, about 4% an hour, goes before 95% left over 5 days, under 1% an hour, and 90% left over 2 days goes before 10% left over 1 day. `order = "reset"` uses the account whose weekly window resets soonest first, whatever it has left. `order = "listed"` uses the person's own order: the first account with room.
- **When to switch.** An account with any window at or past `out_at` percent (95 by default) has no room. One whose 5-hour window is at or past `near_at` (80) with its reset more than `near_hours` (1) away is skipped too.
- **Accounts kept free.** An account in `reserve` is never picked. A session uses it only when you name it with `--account`.
- **Helpers per account.** At most `max_busy` helpers (3 by default) run on one account at once, so they don't all hit its limit together. One account can set its own `max_busy`.

**Billing.** Before `colony open`, `colony join` or a wave places a helper, Colony reads how the account is billed, from the `billingType` Claude Code saves with its sign-in. A plan's seat, such as a Pro, Max or Team subscription, takes helpers. An account billed at API prices, such as one signed in through the SDK's sign-in to a Console organization, or one with an API key and no sign-in, takes none, even when you name it with `--account`, until you say yes for that account with `[accounts.<name>] api_billing = true`. An account whose billing Colony can't read, such as another provider's, is placed as before. `colony capacity` and `colony accounts` show each account's billing kind.

Any provider can be in the pool. A Claude Code account's usage comes from its settings folder. Any other account names a `usage_command`, which prints its usage in the same shape Claude Code saves, `{"five_hour": {"utilization": 40, "resets_at": "<ISO time>"}, "seven_day": {...}}`, and Colony judges it the same way.

## Helpers in waves

`colony helpers <n> --open` opens `[pool] wave` helpers now (3 by default). It starts the rest in the background, as `colony open-later`, which opens one more wave every `wave_seconds` (60). Each helper opens on the person's best account that is under its `max_busy`, and only while this computer has room for another helper. Every wave, a queued one too, also counts a live host's free slots, since each helper goes to the computer with the most room ([Opening on a host](#opening-on-a-host)), so a busy computer's queued waves drain to a host with a free slot. Only the fallback for an open request no host answered opens here alone, and it posts no request of its own. When no account is under its cap, or the computer is busy, the next wave waits. After an hour with no room, the lead gets one line saying how many helpers didn't open. `--on <computer>` pins every wave to that computer's slots, so a card that must run there waits for it instead of opening on the host with the most room, and `--queue` waits past the hour; `colony open <name> --on <computer> --queue` queues one named helper the same way. The waves log to `~/.colony/<project>/helpers-waves.log`. Each line names a helper by the name it registers with and its lead posts to, such as `builder-6`, never by its window title, `<project>-builder-6`, which no line reaches.

Each queued wave belongs to the lead that ran `colony helpers`, and `~/.colony/<project>/waves` notes it with the helpers it still has to open. A wave quits before it opens anything more when its lead's group is marked done with `colony plan done`, when its lead is stopped with `colony stop`, or when its lead's wait last polled 15 minutes ago or more, so a finished group never gets new helpers. It also quits once its lead has as many live helpers as it asked for, counted from their status comments: `colony stop` clears a stopped helper's status at once, so a stopped helper never counts there. `colony waves` lists a lead's queued waves, each with its place in the queue, and `colony waves --cancel` cancels them by hand.

**Freed slots go out in turn.** The queued waves on this computer form one queue, in the order they were queued. When a helper slot frees, the wave first in line gets it, and a wave that just opened a helper goes to the back, so the leads take turns. A new `colony helpers --open` stands at the back too, so it can't jump ahead of a wave that is already waiting. While several leads wait, no wave takes more than its fair share: the free slots divided by the waiting leads, at least one. A wave whose own accounts took no helper last time keeps no place ahead, so a wave held up by its own accounts never blocks the rest.

Helper names are unique across the whole project, across leads, people and computers. A card whose title names a builder, such as `builder-8: the login form`, reserves that name for its lead until the card closes, the helper that took it stops, or its Last update is 24 hours old: another lead's `colony card new` with that name is refused, naming the next free one, and so is `colony open` with it, and a new helper's name skips it. A new helper takes the first `builder-<n>` that no helper's status comment edited in the last 24 hours names, live or gone, that no local session uses on any account, that no session opened in the last 15 minutes uses, and whose wait didn't poll in the last 15 minutes. A helper whose wait stopped, or whose computer slept, still runs under its name after its status goes stale, so the stale status keeps holding the name, and two leads never open two helpers of the same name. A name that any live host's status lists among the helpers on its computer is taken too, even when that helper's own status isn't in view. So a live `builder-2` on another computer never gets a second `builder-2` here. A name this computer's open request still waits on a host for is taken as well, before that helper has a status or a place in the host's listing. `colony open <name>` refuses a name a live host on another computer lists the same way as one a live helper's status holds there.

A helper that comes back after its status went stale, such as after a restart of its computer, keeps its own name and lead, unless another live session took the name while it was away. Then its `colony wait` refuses to start, naming the computer and the lead that hold the name, so it takes none of that session's lines. The helper pushes what it has and runs `colony join <lead>` for a free name. A restart after a sleep (see below) leaves such a helper stopped, and says why, instead of opening or waking it. A helper whose status is fresh never went away, so a wait that only restarts reads no extra statuses.

When two live helpers share a name anyway, Colony finds them by their computers. It reads three things: a helper's status, each live host's list of its helpers, and the waits that polled on this computer in the last 15 minutes. `colony who` prints a warning that names both computers. The wait sends an urgent line once, and again only when the computers sharing the name change. Every lead's wait sends one for each shared name, and a helper's wait sends one for its own name. Until one of the two stops, `colony post` and `colony stop` refuse to guess which helper a line or a stop is for. Each needs `--on <computer>`, naming one of the computers that runs that name. Only the helper of that name on that computer takes a line posted with `--on`. `colony stop` reads the statuses when it runs. `colony post` makes no extra call to GitHub: it goes by what this computer's waits or `colony who` found in the last 15 minutes.

`colony open <name>` and `colony join` follow the same caps for one helper. When every account is at its cap, they refuse and say so. `colony open` also holds this computer's helper slots: when this computer already runs its most helpers and no live host has room, it refuses and says so, never opening a 5th helper on room for 4. The refusal names `colony open <name> --queue`, with the options given, which opens it when a slot frees. `--account` opens on the account you name, whatever its room, but never past its cap, with a usage reading or without one.

A wave never opens a helper on an account where it would run the account out before its reset ([Plan around resets](#plan-around-resets)), and on a live lead's own account only while the lead keeps its room ([The lead's own account](#the-leads-own-account)). When no account can take one more helper before its reset, or every account is out of room, the wave opens fewer, and the background run starts the rest right after the soonest reset, without counting that wait against its hour of patience.

## Warm helpers

A helper opened for a card spends its first minutes reading the playbook, its role's guide and the project summary. A warm helper has done that before its card exists, so a card starts in seconds. `[pool] warm = <n>`, 0 by default, keeps `n` warm helpers open for each lead, and `colony helpers --warm <n>` sets the count for the lead's own session, over the setting; `colony helpers --warm` alone opens the ones missing now.

- **It opens primed.** A warm helper opens as any helper does, on an account under its cap, in a wave. Its prompt has it read its role's guide and the summary once, run `colony intent holding "warm"`, and wait for a start line.
- **The watch leaves it be.** A helper holding `"warm"` raises no idle, overdue or stalled line however long it waits, and it keeps no lead busy, so a lead whose only helpers are warm still shows idle.
- **It counts against its account's cap.** A warm helper is a busy helper: it holds one of its account's `max_busy` slots, and the pool opens no more than the accounts have room for. The line says how many opened and why the rest didn't.
- **It takes the next card first.** `colony card next --start` hands a card to a warm helper, one still priming with no status included, before it asks for a new one, and `colony helpers <n>` counts the warm ones it has: with one warm, `colony helpers 2` opens one new helper and names the warm one to start.
- **The pool refills.** When a warm helper takes a card, through `colony card start` or by starting other work, the pool opens another in its place, up to `n`, while an account has room. The lead's wait tops the pool up each cycle too.
- **It closes with its lead.** `colony stop <lead>` and `colony plan done` stop the lead's warm helpers with it, since they hold no card, and drop the session's count. A smaller `colony helpers --warm <n>` closes the newest warm helpers past `n`.

`~/.colony/<project>/warm.json` notes each lead's count and its warm helpers.

## Builders are helpers, never subagents

Every builder runs as a helper Colony opens, with `colony helpers <n> --open` or `colony open <name>`, so it gets an account with room, a place in a wave and a slot under its account's cap. A subagent runs inside the session that starts it, on that session's own account, where none of this applies and the watch can't count it. When a lead builds through subagents, they all drain the lead's own 5-hour window, and when it runs out, the lead and every builder stop at once.

So a lead or an orchestrator never starts a subagent to build, and a helper starts one only for a quick search or a browser check. The subagent guard holds every Colony session to `[subagents] max_running` (2) at once, and tells a lead past it how to open helpers instead; see [safety.md](safety.md#the-subagent-guard).

## The lead's own account

Every account you have is used by its room and its reset times, the account a live lead or orchestrator runs on included. They all stand in one ranking, the most weekly room an hour until the reset first ([the order of use](#the-account-pool)), and a lead's own account takes its place there like any other. So three accounts at 5% of the week, the lead's resetting tomorrow and the others in 5 and 6 days, put the next helpers on the lead's account first: about 4% an hour to use against under 1%, since its unused week is lost tomorrow. Two accounts at 95% of the week and the lead's at 5% put them on the lead's account too.

A lead's own account takes helpers with two limits that leave the lead room, so its own team never cuts it off:

- **A lower cap:** at most one fewer helper than the account's cap, and at least one. With the default `max_busy` of 3, two helpers share the lead's account.
- **The lead's share of each window:** the fit check ([Plan around resets](#plan-around-resets)) counts the lead as one more busy session while no rate is measured, and opens a helper there only while the lead keeps 10% of each window until the window resets. A lead's account that is out of room takes no helper.

When that starts, Colony prints one plain warning, such as `Warning: account main is ana-main-lead's own, so helpers share it with the lead: at most 2 at once, one fewer than its cap, and only while the lead keeps 10% of each window until it resets.` Past the lower cap, a new helper is refused, with why.

In orchestrator mode, `colony plan start` opens each group lead on the account with the most room, as any session opens, and helpers then follow the rule above.

`--account <name>` still opens where you say. `[pool] share_lead_accounts = true` treats a lead's account as any other, with its full cap and no room kept for the lead. To keep helpers off an account always, the lead's or any other, put it in `[pool] reserve`, which stays strict. `colony capacity` marks each account kept for a lead.

The same rule holds for every session Colony starts beside a lead: a researcher or spec agent opens as a helper does, and `colony helpers <n>` asks you about the account its first helper would open on. A batch's reviewers, fixers and walkers take a live lead's own account in its place in the ranking too, from the leads this computer knows, only while the lead and the agent leave the lead 10% of each window, and a rate-limited one moves by the same ranking. `colony join --in-session` makes the session that runs it a helper on the account it already runs on, which no session can change: on a live lead's own account, it says so in one line.

## Fresh readings

A usage reading is a copy saved when it was fetched, and an old copy looks just like a new one. So Colony fetches a live reading before it places a session, and every room line says how old its reading is, such as `main: 5h 40% (resets 23:50 UTC), week 63% (resets Sat 10:00 UTC), read 3 min ago`. That line shows in `colony who`, in every status comment, in the briefing, in `colony capacity` and in `colony watch`.

A reading older than `[pool] stale_minutes` (15) never places a session. When a live fetch fails, such as for an account signed out or a computer offline, the account's room counts as unknown, its old numbers are not used, and it comes after every account with a fresh reading. A helper never opens on an account with no reading, or one past `stale_minutes`: it counts as no room, and when no other account has room the helper waits, with each account's reason, which `colony capacity` shows too. A reading is fetched again once it is 10 minutes old, so `stale_minutes` is 10 at the least.

The lead runs `colony capacity` before it opens helpers and at least every 30 minutes while they run, and quotes an account's usage only with how old its reading is. Its wait also takes a live reading of every account on its computer every 10 minutes.

## Plan around resets

Each fresh reading of an account on this computer is kept for a day, with how many helpers ran on the account then, in `~/.colony/<project>/usage-history.json`. From them Colony works out each window's **burn rate**: how many percent its use rose an hour over the last hour of the 5-hour window, or the last day of the weekly one, and that rate divided by the helpers it ran, the **rate per busy helper**. Two readings of one window make a rate when they are at least 15 minutes apart for the 5-hour window, or 3 hours for the weekly one: usage comes in whole percents, so a shorter span of the slow weekly window would read one step as a fast pace.

At that pace, the **forecast** says when each window reaches `[pool] out_at`, and whether that comes before the window resets. `colony capacity` and `colony accounts` show it beside each account's reset times, such as `5-hour: runs out around 07:10 UTC, before it resets at 09:39 UTC (18.0% an hour); 6.0% an hour per busy helper, over 3.0 helpers`.

**Before a helper opens,** Colony checks it fits: the account's pace with one more helper there, from the account's own rate per helper, else the pool's average, else `[pool] helper_rate` (10% of the 5-hour window an hour), a guess used only until readings show the real rate. When the account would run out more than 15 minutes before a reset, and within two hours from now, the helper goes to the next account where it fits. A run-out further off never holds a helper back: a helper opened now finishes a typical card within two hours, and every later wave reads the account again. Before, a guessed pace projected over a whole fresh window refused accounts that had used only a few percent. The weekly pace with more helpers scales the measured pace by the helpers the account ran meanwhile, counting never fewer than one, so a lead that ran mostly alone does not multiply its own pace. When none fits, it waits, and the background run opens it right after the soonest reset. Set `helper_rate = 0` to check only against measured rates. `--account` opens where you say.

**The lead's wait warns ahead,** in plain words, once when the forecast first shows an account running out before its reset, and once more, as `urgent:`, when that is under 30 minutes away. It names the fewest helpers to move and the account with room for them, such as:

```
account main runs out around 07:10 UTC at its pace (30% of its 5-hour window an hour, with 3 helpers here), and that window resets at 09:39 UTC: move 2 helpers to team, which has room for them: as each finishes its card, stop it with `colony stop <name>`, and open the next one with `colony open <name> --account team`
```

When no account has room, it says to open no more helpers there and let the ones there finish. The warning counts the helpers on the lead's computer. The briefing names any account that runs out before its reset too.

## Finding accounts

`colony accounts` lists every account in the pool. Each one on this computer shows whether it is signed in, its live usage and reset times, how old the reading is, its billing kind, its helpers against its cap, and its forecast. An account whose folder is missing here says so. The accounts on other computers show as their sessions' status comments last showed them, with how long ago. New signed-in settings folders here come last.

`colony accounts scan` looks where `[pool] scan_folders` says (`~/.claude`, `~/.claude-*` and `~/.claude_*` by default) for signed-in settings folders that no `[accounts.<name>]` table names, and offers to add each one, named after its folder, such as `work` for `~/.claude-work`. In a terminal it asks for each; elsewhere it prints the command; `--add` adds them all. It finds Claude Code folders: an account of another provider is added by hand, with its `usage_command` and `auth_command`.

`colony accounts login <name>` is the short way to add or sign in an account here. A new account, or one whose folder is missing on this computer, gets a folder named after it, `~/.claude-<name>`, which `colony accounts scan` reads back to the same name, written as `colony accounts add` writes one. Then Claude Code's subscription login runs on that folder in your terminal. You sign in and pass any second step yourself, and Colony never sees what you type. `colony accounts` shows each account's folder.

`colony accounts add <name> --dir <folder> [--person <person>]` writes the account into this computer's own layer, `.colony/colony.local.toml`, never the shared `.colony/colony.toml`, since a folder's path belongs to one computer. For an account the team's file already names, it writes only this computer's folder for it. The config must still load with it, or nothing changes. When `[people.<person>] accounts` lists that person's accounts by name, add the new one there too.

The briefing flags any of your accounts that is missing on this computer or signed out, any new signed-in folder not yet in the pool, and another person's account whose folder is this computer's default, `~/.claude`, when that sign-in shows no sign of being theirs. When the sign-in shows exactly one other team person, this computer gives the default folder to that person as the config loads, with no file changed ([configuration.md](configuration.md)), and the briefing only notes it. The lead's wait flags, in its digest, an account whose folder leaves this computer and a new folder that appears. An expired sign-in is the service check's to flag, as an `urgent:` line; with `[services] builtin = false`, the wait flags that too.

## When a usage limit resets

When a session's turn ends on its account's usage limit, Claude Code runs the StopFailure hook. Colony notes the session, its account and when that account resets, in `~/.colony/<project>/limited.json`.

Once the reset time has passed and the account has room again, Colony wakes the session, the least forceful way that works:

1. When the session's own `colony wait` still runs, it prints a line saying the limit reset, which wakes the session.
2. Otherwise the lead's wait, or `colony wake --follow`, wakes it. A background session that sits idle is stopped with `claude stop` and opened again under its own id, the way `colony resume` opens one ([safety.md](safety.md#recovery)): `claude --resume` on the account that holds its conversation, in the folder it started in, in cmux or the background, with a prompt to carry on. An idle session in a cmux window gets the prompt typed in. A session that is busy, or waits on a person's answer, is left alone.

Before its reset, while its account is still out of room, the session doesn't sit idle there:

- **Another account has room.** Colony moves the session to the person's best account with room, by the pick's ranking, where a live lead's own account keeps its share. It copies the conversation to that account's folder and opens it again under its own name and id, the way a wake does, with a prompt that names the move. Then it stops the old copy. Later restarts open the session on the new account. A move that fails is tried again 10 minutes later.
- **No account has room.** The session gives back what it can't work on, once: a helper's card goes to its lead with an `urgent:` line, and a lead's claim on its folders is dropped. Its intent becomes `holding`, and its limit still wakes it at the reset, with a prompt to take no card until a start line gives it one and, for a lead, to claim its folders again.

`colony wake --follow` starts by itself when the hook notes a limit, or when a wait sees one noted, and stops once no session waits for a reset. Only one runs per project on each computer. It needs no lead and no wait, so a session still wakes when every wait on the computer ended during the limit.

## Service checks

Work stops when a sign-in expires or a limit runs out on any service the team relies on. Each service gets a check: a command and a pass condition. By default it passes when the command ends with 0. A check can also ask for text in the output, `expect`, or for its first number to be at least or at most a value, such as requests left on an API.

Colony always checks each account whose folder is on this computer (signed in, and with room) and GitHub's `gh auth status`. Add your own in `[services.<name>]`, such as a cloud CLI, a package registry, another AI provider or a local test database. Your own checks run in the repo's top folder. A local service's table can add `restart`, the command that starts it again, which `colony resume` runs when its check fails ([safety.md](safety.md#recovery)). With `for_checks`, the checks need it: before `colony fast-check`, `colony check`, a batch round's checks or a merge's fast check run on this computer, Colony runs its check, and when it fails, its `restart` and the check again, so a test database a restart of the computer left stopped comes back on the first check. One session at a time restarts a service, and the line the check prints says what happened. `colony services` runs them all now. The lead's wait runs each one every `every_minutes` (30), and raises one `urgent:` line when a check starts to fail, with its `fix`, and one line when it passes again. Colony never prints a check's output, since a sign-in command can print a token.

## The right account

A session's account comes from the settings folder that holds its own transcript, `<folder>/projects/*/<session id>.jsonl`. The environment alone can be wrong: a background session can carry another session's `CLAUDE_CONFIG_DIR`. When no folder holds the transcript, `$CLAUDE_CONFIG_DIR` decides, with `~` expanded and links followed.

Colony opens each session with `COLONY_ACCOUNT`, the account it picked. When a session runs on another account than that one, or on an account `[pool] reserve` keeps free that nobody named for it, its lead gets one `urgent:` line saying so. `colony who`, `colony status` and every status comment show the account the session really runs on.

## This computer

Colony reads this computer with the Python standard library alone: its cores, its total and free memory (from `/proc/meminfo` on Linux, `sysctl` and `vm_stat` on macOS, and the system's memory call on Windows), the free disk where worktrees go, and its load (the 1-minute load average, or on Windows the share of busy cores).

From that it sets what runs at once:

- **Helpers:** the total memory past `keep_free_gb`, divided by `helper_gb`, at most the cores and `max_helpers` (`[project] max_builders` by default, 4).
- **Test runs and builds:** the cores not busy now divided by `test_cores` or `build_cores`, and the free memory divided by `test_gb` or `build_gb`, at least 1 each.

The computer is **busy** while its load per core is at or past `busy_load`, its free memory leaves less than one helper's share, or its free disk is under `keep_free_disk_gb`. While it is busy, no new helper opens here, test runs and builds drop toward 1, and the lead hears one line when it turns busy and one when it has room again. A load that hovers at the limit gives one of each, not a flip on every reading: the room line comes only once the load has stayed 10% under the limit, and the computer otherwise free, for 5 minutes. Both lines go only to a lead with work on this computer: a helper it opened whose wait runs here, or a start of its own, or for a helper of its, waiting in the load queue. A lead with nothing here hears neither.

The **helper cap** holds on every path too: `colony open`, a wave, `colony join`, a researcher or spec agent and a host serving a request each count this computer's helpers before one opens here, and refuse past the cap. A helper Colony opened here counts from the moment it opens, for up to 15 minutes before `claude agents` lists it, as one waiting on Claude Code's trust question isn't listed; `colony stop` frees its slot at once. The count and the helper's note are made under one lock on this computer, so two opens at once never both take the last slot. A resumed session takes the slot it had.

The **memory floor**, `min_free_memory_gb` (3 GB), is read at the moment a helper would open, on every path: a wave, a queued open, `--on` and a host serving a request. Under it nothing opens, and a host replies `not opened` with the memory it has free and the floor, since its status comment may be 5 minutes old.

### The load limit

The **load limit** is `busy_load` times the cores, 8.0 on an 8-core computer by default. Past it, no new helper or batch check starts here. `colony open` sends the helper at once to a live host with a free slot ([Opening on a host](#opening-on-a-host)). With no such host, it waits in the **load queue**, as a batch round's checks and every background check run do, such as `colony fast-check`'s. Each waits its turn, first come first served, and goes when it is first in line and the load is under the limit, at most one every 20 seconds, so the 1-minute load catches up with each start before the next. While others wait, a new start joins the back of the line even at a low load. A start that waited 30 minutes goes anyway, so no work waits forever. The queue is one for the computer, under `~/.colony/locks/load-queue/`, and a start that dies frees its place. `colony capacity` shows the load limit and what waits on it.

## Hosts

A second computer becomes a host with one command, pasted once: `colony host`. It says what the computer still lacks (a clone, the `claude` login, `gh auth`), then installs itself to start at every login: a Task Scheduler task on Windows, a launchd agent on macOS, a systemd user unit on Linux. From then on it keeps one status comment on the coordination issue, of kind `host`, edited every 5 minutes, with:

- the computer's name and system, its cores, its load and its free memory;
- its helper cap and how many more may open now, by the rules of [This computer](#this-computer), and whether it is busy and why;
- the helpers running there;
- its free test slots: how many check runs it can start now, the fewest free slots among its own `colony lock` locks a check run holds (`tests`, the one-slot `batch-checks` and each `[checks] locks` lock), by which a batch places its rounds' checks ([checks.md](checks.md#checks-on-another-computer));
- each of the person's accounts signed in there, with its live usage, reset times and how old that reading is.

`colony who`, `colony capacity` and `colony accounts` list each live host with its room, beside this computer's. A host whose comment is older than 15 minutes counts as gone. When the coordination issue moves at its comment limit, every computer follows the move once it reads the moved note, within one wait poll or one host pass, and each lead, helper and host posts its status on the fresh issue at once rather than at its next 5-minute edit. A host that finds the issue it posts to closed, such as the twin two racing rotations opened ([cycle.md](cycle.md#tidy)), moves to the open one by itself at its next status after its 10-minute check of the issue, or at once when it reads that issue's moved note. For 10 minutes after a move, Colony still reads the old issue too, so a host whose status or reply landed there just before it followed still shows and still counts. Only a comment one of the host person's own logins wrote counts, `[people.<person>] login` or `[people] logins`: a teammate's or an outsider's is ignored, so no one else can make a host look free. `colony host --status` says whether it runs, and `colony host --stop` removes it. A host only reads and reports.

On Windows the task names the person's own Windows user, so no administrator is needed: a logon task that names no user fires at any user's logon, and Windows refuses it to anyone else with "Access is denied". When the install fails, `colony host` leaves nothing behind, so `--status` says it is not installed. The task runs Colony under `pythonw.exe`, which has no console, so Colony starts each program it runs there, such as `git`, `gh` and `claude`, with no window. Before, Windows gave each of them a console of its own, and Windows 11 showed each one as an empty Windows Terminal window: on 2026-12-02 the host on Zerzar opened about 9 a minute, in stacks that slowed the computer.

The host writes its own log, `~/.colony/<project>/host.log`, on every system: a line when it starts, each room it reports, each request it acts on, each failed pass, and the traceback of a crash. It doesn't depend on the service manager, since the Windows task runs with no console and nothing catches its output. The launchd agent points its output at the same file and the host writes each line there once; the systemd unit's journal gets a copy too. Past 1 MB the host cuts the log to its newest half.

**One cap per account, across computers.** An account signed in on two computers has one `[pool] max_busy` cap. Each helper's own status comment names its account, so its helpers on every computer count against that one cap, each once; a host's list of its helpers adds none twice.

**No permission prompt on another computer.** A session opened on a computer whose config sets no `permission_mode` for its role, such as a host or one that ran `colony join`, starts in the mode its lead published for that role, with the same allow list ([configuration.md](configuration.md)). A helper on Windows once waited 8 minutes on a Bash permission prompt because its computer lacked the lead's local mode.

**A prompt bypassPermissions still shows reaches the lead at once.** Claude Code can still ask in `bypassPermissions`. On 2026-12-02 a helper on Zerzar, launched in that mode, waited about 5 minutes on `git -C <repo> worktree add <folder> && cd <folder> && colony check-docs`, a compound command that `cd`s into another directory beside `git`, a form Claude Code's permission docs say prompts. So the PermissionRequest hook, `colony hooks prompted`, posts `urgent: <helper> waits for a person's approval on <computer>` for the helper's lead as the prompt opens. The line goes to `$COLONY_LEAD`, the name a named lead's wait answers to. The Notification hook, `colony hooks asking`, covers a Claude Code without PermissionRequest, and one prompt posts one line. A helper avoids such prompts by giving git the folder with `git -C <folder>` in place of a `cd`, or by running the `cd` in a call of its own.

### Hosts the team shares

By default a host serves its own person alone: it acts only on requests their own login wrote, and its lead reads replies only from it. `[pool] shared_hosts = true` makes every host serve the whole team. Ana's computer then hosts Ben's helpers too:

- The host takes a request from any team login, `[people] logins` and each `[people.<person>] login`. Anyone else's is still ignored, and with no logins named, only the person's own count.
- It lists every account signed in on it, not only its person's, so a teammate's lead can place a session on a shared account there.
- It opens the session as the person the request names, so Ben's helper runs as Ben, under his lead's standing orders, when Ben is on the team. A request that names no one on the team opens as the host's own person.
- A lead reads a host's replies from any team login, since Ana's host replies on her login.

A host's own status still counts only when its person's login wrote it, so no teammate can make a host look free. Set `shared_hosts` on every computer, best in the team's `colony.toml`: the lead's computer needs it to read the replies, and the host's to take the requests.

## Opening on a host

When a `colony host` runs on another computer, the lead's opens, `colony helpers <n> --open`, `colony open <name>` and an orchestrator's group lead, pick the computer for each session. The account comes first, under its one cap across computers. Then the session goes to the live computer with the most room where that account is signed in, by one rule. A host counts only while it has a free slot and its load per core is under `[machine] busy_load`:

1. While this computer has no free slot, past its [load limit](#the-load-limit) or running its most helpers, the session goes at once to the live host with a free slot. `colony open` waits in the load queue only when no host takes it. A wave of `colony helpers --open` never opens past this computer's slots: when no host takes the session, the helpers left wait for a later wave.
2. Otherwise a computer named in `[pool] prefer_hosts` goes first, the earlier in the list the better. For example, `prefer_hosts = ["Zerzar"]` in the Mac's `colony.local.toml` sends every session to Zerzar while it has room, and to the Mac only when Zerzar is full, busy or down.
3. Among computers the list ranks the same, the session goes to the one with the most free helper slots as a share of its cap: a host's `max_helpers` from its status, this computer's helper limit. The lower load per core breaks a tie, and this computer wins a full tie.

A host opens no helper past its own helper cap, whichever computer asked: it replies "not opened", such as "it runs its most helpers, 3 of 3".

So computers fill in step with their size: a 4-helper laptop with 2 slots free and an 8-helper host with 4 free both have half free, and the lower load per core takes the next session. The lead counts the sessions it sent a host until that host's next status shows them, so one wave never sends all its helpers to one host on one reading. Each line says where it opens. A person's `colony join` always opens here. With no live host, everything opens here as before.

For a host, the lead posts an open request on the coordination issue: the session's name, its lead, the role, the card and the account. The host reads the requests every 30 seconds and acts on one only when it names this computer, one of the person's own logins wrote it, or any team login with [shared hosts](#hosts-the-team-shares), it is under 3 minutes old, no reply answers it yet, and the lead it names is live.

A lead with no status on the issue at all counts as live, since its fresh request is its newest word. Right after the coordination issue moves, a lead's request can reach the new issue before the lead's status does. When the lead's status is stale or was cleared by `colony stop`, the host opens nothing and replies "not opened <name> on <computer>: its lead <lead> shows no live status here", or "can't run here: ..." to a check request. The asking lead's wait shows that reply as its line, and for a helper named for a card, the card gets the not-opened line too, so the lead hears at once rather than at the fallback.

The host opens the session with `colony open`'s own rules: the account's cap, the trust-question check and answer, the lead's published standing orders, and the launchers' permission mode and allow list. On Windows it opens a new tab in the Windows Terminal window named `colony-host`, which `wt` starts when it's missing, so a host's tabs never wait on the person's own window; when `wt` is missing, it opens a new console window, never cmux; on macOS a cmux workspace, else a background session. The window or the cmux workspace runs `colony host-session`, which takes the launch, says so at once, starts the session and says so again once it has run 20 seconds. A new tab or `cmux new-workspace` ends at once, before the session in it runs, so the host waits up to 90 seconds for a window to run `colony host-session`: a Windows Terminal tab on a loaded computer has taken 75 seconds. On Windows, when no window has run it after 45 seconds, the host opens a second one, and the session starts in whichever runs it first; the other ends at once. When neither has run it within 90 seconds, the host takes the launch itself, so a window that runs `colony host-session` later starts no session, and it replies "not opened" with the command it ran. It answers no Claude Code prompt. For a helper, it then waits up to 140 seconds from the open until the helper's `colony wait` has polled on that computer, which is how a session registers with Colony. A helper may need well over 60 seconds to start its wait, and 140 seconds, with the host's 30-second pass, still ends inside the requester's 3 minutes, so the host replies before the lead's fallback opens the helper elsewhere; a session that runs but never registers, or that ends first, isn't opened. It replies "opened <name> on <computer>, account <a>" only once the session runs and, for a helper, has registered. Otherwise it replies exactly why not, such as "no session started within 90 s", "the session runs (process 4321) but did not register with colony within 140 s" or "the session ended with 1 before it registered". When the requested account isn't signed in on the host, it opens nothing and replies "not opened", naming the accounts it has. A refusal because git can't read the checkout carries git's own error line, such as `(git: fatal: not a git repository ...)`, which tells a missing checkout from a broken one, such as a stray `core.worktree` in `.git/config`.

The lead's wait reads the replies once a minute and passes each on. `colony open <name>`, with or without `--on <computer>`, waits for its own reply instead of returning at once: up to 5 minutes 50 seconds, the host's 3 minutes to take the request, its 140 seconds for the session to register and one 30-second pass. It exits 0 only on "opened", 1 with the host's reason on "not opened", and 1 when no reply comes, saying so; the request then stays pending, so the fallback below applies as before. For a helper, "opened" counts only once the helper's own status comment shows from that host, updated since the request, within 140 seconds of the reply: a host before 0.7.7 replies "opened" once the session runs, before it registers, and such a helper may never run. Without that status, it exits 1 and says the host replied "opened" but the helper has not registered there. `colony helpers <n> --open` and a group lead's open still return at once, and each line says the session is not opened yet. When a host replies "not opened" to a helper's request that names a card, Colony posts a `blocked:` line for the lead on that card, signed with the helper's name. It counts as the helper's answer there, so the lead's resends of its start line stop, and a later helper given the same name never takes that start line as its own: the card stays with that name until the lead gives it out again. A request with no reply within 5 minutes 50 seconds, the same span `open --on` waits, falls back to this computer's wave queue, one helper for each, and the lead hears it. That fallback, `colony open-later --here-only`, opens here alone and posts no request of its own, so it never loops. A host that took the request inside its 3 minutes may reply well after them, once the helper has registered, so a fallback at 3 minutes opened that helper a second time. `colony stop <name>` posts a stop request for a session a host runs, and that host stops it the same way. A session the host hasn't opened yet, `colony stop <name>` cancels: it replies "cancelled" to the open request, which the host then skips, and drops it from this computer's pending requests, so the fallback never opens it here. `colony who` names the computer each session runs on.

A host also runs a batch round's checks when it has more room than the batch's computer, or that computer has no free test slot or is past its load limit: see [checks.md](checks.md#checks-on-another-computer).

## A build on a host

A whole `colony build` can run on a host instead of the lead's computer. `colony build <plan> --on <computer>` names the host. With `[build] hosts = true`, the build goes where the rules above would open a session: the account is picked first, then the computer with the most room where that account is signed in, `[pool] prefer_hosts` first. With neither, `colony build` reads nothing from the coordination issue and runs here, as before. `--on` with this computer's own name runs it here too.

The lead's computer posts one build request on the coordination issue: the plan's text, which holds the person's words, or the words alone for `--request` and `--last-request`, which the lead's computer reads from its own session's record, word for word, the name, the base branch, a `--from` branch, the reviewer placement, the account and the person. The host runs the same `colony build` code in the background, `colony build --hosted <request>`, with its own clone and its own signed-in accounts. The builder, the reviewer, the fix rounds, the checks, the pull request, the gate record, the `colony/review` status on the reviewed head and the ready mark all happen there, with no other message between the two computers. The host replies once when it takes the request, "taken: build <name> runs on <computer>, account <a>, for <person>; step: starting". It edits that reply in place each time the build reaches a new step, and posts one final reply with the status line, the pull request and where the record is on the host. The lead's command prints each step and ends on the same line and exit code a build here ends on, with `(ran on <computer>)` and `Record: <computer>: <path>`. `colony build --status <name>` on the lead's computer reads those replies at any time and uses no model turn.

Before it starts anything, the host checks that it has what the build needs: a plan that reads, `[build] builders = "headless"` in its own config, the account signed in there, a clone with an origin, the base branch and any `--from` branch on that origin, `gh` signed in, the name not used there before, and room, counting the builds it already runs. When one is missing, it replies "not started <name> on <computer>: <why>", and the lead's command ends blocked with that reason. Each failure ends with a clear line:

- `--on` a computer that is no live host, or one with no room: nothing is posted. The command says so and names `--on <this computer>`.
- No host takes the request within 4 minutes, the host's 3 minutes and two of its passes: the lead's computer replies "cancelled" to it, so the host never starts it late, and ends blocked.
- The host's status goes older than 15 minutes while the lead waits: the lead stops waiting and ends blocked. A taken build goes on there if the host comes back, and `colony build --status <name>` reads its reply then.
- No result 12 hours after the host took it: the lead stops waiting the same way.
- The hosted build ends with no result, because it crashed or was stopped: the host's next pass replies blocked, naming its log and the branch that keeps its work.
- The lead's computer goes away mid-build: the build finishes on the host all the same, and its reply stays on the issue.
- Two requests of one name: the lead's computer refuses to ask for a name it already asked a host for, unless that host did not start it, and the host refuses a name it runs or has run.

A host takes a build request only from the host person's own logins, or with [shared hosts](#hosts-the-team-shares) from a teammate's login. A teammate's build asks more of a host than a helper does, since a whole plan holds check commands that code runs there, so it gets narrower rules than an open request:

- It runs for the person whose login wrote the request, never for the person the request merely names.
- It runs only on an account of that person's own or a shared one (`person = "any"`) signed in on the host. Never on an account of the host person's own, or one whose settings folder is the same as one of theirs, and it sees no other account, so a step that hits its rate limit can't move to the host person's.
- It builds in a worktrees folder of its own, `<worktrees>/teammates/<person>`.
- A plan whose cards' `files` or `checks` name a path outside the repo, one that starts with `/`, `~` or a drive letter, or climbs out with `..`, is refused.

Its sessions still run as the host owner's operating-system user. [safety.md](safety.md#hosts) says what that means.

## Locks

Some things only one run can use at a time, such as a shared local test database or a fixed port. Run such a command under a named lock:

```sh
colony lock test-db -- pytest -q
```

A second run waits for the lock in its queue and says who holds it and how many wait ahead. The slots go to the queue in arrival order, across every session and repo on this computer: a run takes a free slot only while fewer runs wait ahead of it than slots are free, so a short run that comes later never takes the slot ahead of one that waits. A run gives up after `--wait` minutes (30 by default) and leaves the queue; a batch's checks wait in it with no time-out, keeping their place. A lock can have several slots, `[locks.<name>] slots` or `--slots`, so that many runs go at once; the command gets its slot number in `$COLONY_LOCK_SLOT`, so each run can use its own database or port. The locks `tests` and `builds` take this computer's test runs and builds at once as their slots. Everything else runs in parallel as far as the computer allows.

A lock is a file per slot in `~/.colony/locks/`, shared by every repo on the computer. Each waiting run holds a ticket in `~/.colony/locks/<name>.queue/`, and a run that crashes frees its slot or its place in line at once. `colony lock --list` names each held lock, who holds it and for how long, and under each holder its queue in order.

Every check run that `colony fast-check`, `colony check run` or a batch starts holds a slot of `tests` by itself, except a batch round of a batch that changes only documentation, which holds none ([checks.md](checks.md#every-check-fast-or-in-the-background)). To lock a check for every helper on something more, name the lock in `[checks] locks`, such as `locks = ["test-db"]`, and the command gets its slot in `$COLONY_LOCK_SLOT_TEST_DB`; see [checks.md](checks.md#every-check-fast-or-in-the-background). Or put the lock in the command itself, such as `fast_check = "colony lock test-db -- npm test"`.

## Sleep and wake

A computer that sleeps stops every process on it. Colony notices a sleep by comparing two clocks: the wall clock, which runs through sleep, and an awake clock, which doesn't. A restart of the computer shows as the awake clock going back.

The lead's wait, the [watchdog](watch.md#the-watchdog), while no lead's wait runs on this computer, and `colony wake --follow` all watch for it. The watchdog keeps its clocks in `~/.colony/<project>/watchdog-clock.json`, so the one the computer starts after a restart sees that restart. A restart of Claude Code alone shows in no clock: the lead's wait and the watchdog read it from every background session Colony saw running being gone, on two checks in a row, so one listing that failed opens nothing.

After a sleep, a restart of the computer or a restart of Claude Code, they start again what stopped:

- each lead, and each background helper, Colony saw running before (it notes them every 5 minutes) that no longer runs opens again under its own id, as `colony resume` opens one;
- each idle helper whose wait stopped is woken, as for a reset limit, and after a sleep or a restart each idle lead too;
- a helper whose name another live session took while it was stopped stays stopped, with a line that names the computer and the lead now holding the name;
- a helper in a window that closed is named, with `colony open <name>` to open it again.
- a local service the checks need, such as the test database, comes back on the first check that needs it (`for_checks` in [`[services]`](configuration.md#services)).

The lead's wait and the watchdog then post one line on the coordination issue, for the leads, naming what they started again, such as `this computer slept for 31 minutes; builder-1: no longer ran; started again under its own id`.

A session a person stopped on purpose stays stopped: `colony stop` removes the sessions it stops from that note, and a session that said `colony intent done` is skipped. The session that runs the check is never touched. After waking a computer with neither a lead's wait nor a watchdog running, run `colony wake --after-sleep` to do the same by hand.
