# Changelog

## 0.7.9, 2026-12-02

`colony stop` ends a stopped session's waits, Colony hands out no card without a size, and a card's area can be kept on the systems that build it. `colony take` checks a card's `Files:` line and works in Solo mode, a helper's first wait catches its start line, and `colony batch` refuses a card whose fast check failed, logs each round's checks in its review report and changes no repo setting. Two repos of one project name keep their state apart, and the whole suite runs on Windows in CI.

- `colony stop` also stops the stopped session's waits on this computer's list, each by its exact process id once it is checked to be a colony wait, on Windows too, and its stop line names them. Before, on 2026-12-02 on Zerzar, `colony stop` ended builder-4's and operator-2's sessions and left each one's wait heartbeating, holding two helper slots: both waits had started under an older Colony, before a wait ended with its session, and a running wait keeps the code it started with (#167).
- `colony batch` refuses a card whose newest done line says its fast check failed, or didn't run on a change with code to check, and names the card, the line and the step that clears it: its builder reruns `colony fast-check` and posts a new done line. A docs-only card whose line says the change touches no check area goes in. Before, on 2026-12-02 Puffin's batch exam-weights took such a card (#166).
- `[placement]` in `colony.toml` keeps an area's cards on the systems that build it, such as `backend = ["darwin", "linux"]`. A lead's start line to a live helper on another system, and that helper's `colony take`, are refused before anything changes, and the refusal names the next step as one command: a fitting helper of the same lead, `colony open <name>` here, or `colony open <name> --on <host>`. Without the table nothing changes. Before, a backend card handed to a Windows helper ended with a fast check that failed or never ran, since Puffin's backend lockfile leaves Windows out (#165).
- `colony take` checks a card's `Files:` line, when it has one, in place of its `Folders:` line, so a broad folder that holds another lead's narrower path no longer refuses a card whose files are all the helper's lead's. Without a `Files:` line, a refusal names the narrower `Folders:` line that would pass, such as `use Folders: tools/agent_checks.py, tools/test_agent_checks.py`. Before, on 2026-12-02 `take` refused three such cards (#164).
- `colony batch` appends each round's checks line, its command and result, to that round's review report under `## Checks`, once both the checks and the reviewer are done, after the batch has read the report's open count. Before, a reviewer that ran beside the checks couldn't verify the round's test run from its log (#163).
- `colony tidy` closes every open card a merged pull request finishes, also one the board read lacks. Before, on 2026-12-02 the tidy at the end of a batch left a card open whose PR had merged, because its paginated board read missed that card (#162).
- The reviewer's checklist always ends with a `docs` item, and a docstring, comment or living-spec line the batch's change made untrue counts as open under it; a note that is only style stays uncounted. The batch also sums the item lines after `open: N` and takes the larger. Before, a batch's reviews carried untrue docstrings and a stale spec line as notes, and the batch ended with them still untrue (#161).
- Colony never hands out a card with no size: a lead's start line and `colony take` refuse a card with neither a prediction line nor a Size, and an older card with a Size gets its derived prediction line, `predicted: M, 45 min, 8.0M tokens (from its size: …)`, minutes from the size's measured median when there is one. `colony card new` writes that line too. Before, a card with a Size and no prediction line showed `-` in `colony stats` (#160).
- A batch's PR body labels each agent's model use at API prices as Priced use, says from each account's billing whether that use is money spent, and counts only the `[gate] paid_checks` runs as money spent on checks. Before, a review's $0.61 under Cost beside "Paid checks: None … $0.00 spent" read as two figures that disagreed (#159).
- `colony tidy`, and so every batch, changes no repo setting on GitHub: it reads `delete_branch_on_merge` and reports it, and deletes the finished branches itself as before. Before, tidy turned that setting on unasked (#158).
- A new person's setup questions come in the lead's first reply, before any plan: the briefing's last line asks them when the person has no profile yet and no plan or handover waits, and the prompt hook doesn't ask them again. Before, the reply to the person's first request carried the plan, its notes and 8 setup questions at once (#157).
- A helper's first `colony wait` in a session prints at once a start line the prompt hook showed that session before the wait ran, unless the session already acted on it, and `colony take` and `colony ack` now react to such a start. Before, the wait skipped it as already shown and sat until the lead's resend 10 minutes later (#156).
- The README, `docs/install.md` and the colony-setup skill tell a person in a repo that doesn't run Colony yet to say "set up Puffin Colony"; a plain "hi" still opens the lead where `CLAUDE.md` or `AGENTS.md` names Colony. Before, the README said "hi" starts setup, and in a fresh repo it didn't (#153).
- In Solo mode, or any mode with the card board off, `colony take <n>` takes the card with no board: it checks the card's folders and waits, acknowledges its start line, sets the helper's intent and prints the worktree command. Before, it refused with "this repo has no board yet: run `colony board init`", so on 2026-12-02 a helper in the second stranger trial had to make its worktree with `colony worktree add` instead. With the board on and none made, the message stays (#155).
- Two repos that share a `[project] name` keep their state apart. The first keeps `~/.colony/<name>/`, which now records its repo, and another gets `~/.colony/<name>@<owner>-<repo>/`. A folder from an older Colony stays with the repo its saved lines name most, with no step for you. Before, two trial repos that both took the default name `todo` shared one folder: the second's builder read the first's state, and the status page was written over the second repo's card #3 (#154).
- Colony saves each issue number with its repo, and never posts on or edits an issue by a number saved for another repo, or saved by an older Colony with none: it finds the coordination issue and the status page again by title (#154).
- The whole test suite passes on Windows, and CI runs it there, on `windows-latest`, beside Linux's 3.11 and 3.13. 30 tests failed on Windows: five found faults in Colony itself, fixed in the lines below, and the rest assumed POSIX paths, file modes or line ends (#152).
- On Windows, `colony batch`'s paid checks run through Git's bash, as every other repo command does. Before, they ran through cmd.exe, so a check written for sh failed there (#152).
- On Windows, Colony knows a clone whose origin is a local Windows path, such as `C:\src\acme\demo`, as the repo `colony.toml` names. Before, the backslashes kept the origin from matching (#152).
- On Windows, a check worktree that goes away after its run is removed: its background runner starts from the checkout it came from, not inside that worktree, which Windows can't remove while a process works in it. On every platform the runner removes the worktree before it writes the result, so `colony check watch` returns with the worktree already gone; before, it could return while the worktree was still there (#152).
- On Windows, Colony knows an npm install by the `colony.cmd` npm writes beside `node_modules`, so its update notice names the npm command that updates it. Before, an npm install on Windows got no notice (#152).
- On Windows, the plugin's `bin/colony` gives Python its own folder in the `C:\...` form, on a `;`-joined PYTHONPATH. Before, it gave the `/c/...` form, which Windows' Python can't read (#152).

## 0.7.8, 2026-12-02

On Windows, a host opens sessions in a window of its own, and the guards, `colony upgrade` and `colony waits` now work. An open waits for the host's reply and goes to a host with room when this computer is busy, `colony stop` asks where the helper runs, a wait ends with its session, and every computer follows a moved coordination issue at once.

- On Windows, `colony upgrade` runs the repo's launcher through Git for Windows' bash, as `colony` does from outside a repo. Before, it started the `#!/bin/sh` launcher itself, which Windows can't start (`[WinError 193] %1 is not a valid Win32 application`), so every upgrade stopped before its refresh with the new pin uncommitted. Without Git's bash it now says so plainly (#149).
- On Windows, `colony waits` lists only waits that still run, and `colony waits --stop <pid>` and `--stop-leftovers` end a listed wait, once Windows' process table shows its command line is a `colony wait`; any other process is still left alone. A Windows command line keeps its backslashes when it's checked. Before, on 2026-12-02 on Zerzar `colony waits` listed three waits whose sessions had ended and refused to stop them, so they were ended with the Windows task tool (#150).
- On Windows, the SessionStart hook puts the repo's launcher first on the Bash tool's PATH as `/c/...`. Before, it wrote the `C:/...` folder Claude Code gives, which bash's PATH splits at the colon, so a plain `colony` ran whichever Colony came first on PATH, not the version the repo pins. Run `colony hooks install` to update the hook (#147).
- On Windows, the script guard reads a script with CRLF line ends, as `core.autocrlf` checks one out, the way Git's bash runs it, without the CR. Before, the CR left a variable such as `DIR=$(dirname "$0")` unresolved, so the guard refused the script. On macOS and Linux, where bash keeps the CR as part of the word, the guard still refuses it (#147).
- The guard tests pass on Windows: 48 failed there. Their scripts are now written with LF line ends, the paths they put in shell text and TOML in `/` form, their PATH through `stub_path`, and the test shim gives Git's bash the PATH a test sets (#147).
- A `colony wait` ends once the Claude Code session it runs in, `$CLAUDE_PID`, no longer runs, before it edits the session's status comment again. On 2026-12-02 Zerzar's host stopped builder-32 and found no builder-27 or builder-28, yet `colony who` showed all three seen a minute or two ago: each one's wait outlived its session and kept its status fresh (#146).
- `colony stop <name>` asks the computer where the helper's newest record shows: its status, live or gone quiet, or a host's "opened" reply, dated by its request. On 2026-12-02 `colony stop wbench-12` asked Zerzar, though the helper ran on the lead's own Mac after a failed Zerzar open under the same name, and `colony stop builder-24` asked no host for a helper whose status had gone quiet on Zerzar. When no computer has the session, the error names the records it checked, and Colony clears a leftover status comment, one that shows the stopping computer or went quiet where no host runs, so `colony who` drops it (#146).
- `colony open <name>` on a host returns only after the host's reply, as `--on` did, and for a helper only once the helper's own status shows from that host. A host before 0.7.7 replies "opened" once the session runs, before the helper registers, so a lead on 0.7.7 now checks the registration itself and says plainly when it doesn't come. `colony helpers --open` and a group lead's open still return at once, and say the session is not opened yet. Before, on 2026-12-02 `colony open` returned 2 seconds after its request, before Zerzar's "opened" 27 seconds later, so the start line went first; and Zerzar's 0.7.4 host replied "opened" for wbench-11 and wbench-12, which never registered (#145).
- `colony open <name>` on a computer past its load limit sends the helper at once to a live host with a free slot where its account is signed in, and waits in the load queue only when no host takes it. Before, it waited for this computer's load to drop before it asked any host, so on 2026-12-02 an open on a Mac at load 86 on 18 cores waited about 12 minutes while a host reported 2 free slots (#144).
- Ctrl-C or SIGTERM on a batch leaves no process it started running. A batch starts each agent, check and rerun under the lock its stop takes, so once the stop has begun it starts nothing new, and a signal that comes while the main thread is starting a check waits until that check counts. Before, an agent the stop ended ran again at once, and when the batch exited between that second try's start and its count, the try and its child kept running, which made the batch Ctrl-C test fail now and then in CI (#142).
- After the coordination issue moves at its comment limit, a live host shows in `colony who` at once, and its replies count. Every wait and host follows the move as soon as it reads the moved note, instead of keeping the closed issue for up to 10 minutes, and each status goes on the fresh issue at once, not at its next 5-minute edit. For 10 minutes after a move, Colony also reads the old issue, where a computer that hadn't followed yet may have posted. Before, on 2026-12-02 a host kept editing its status on the closed issue, so `colony who` and `colony open --on` lost it for 11 minutes, and its "opened" reply landed there unread, so the lead's fallback opened the helper a second time (#141).
- A lead's open request falls back to its own wave queue only after 5 minutes 50 seconds with no reply, the span `colony open --on` waits, not at 3 minutes. A host takes a request within 3 minutes and then waits up to 140 seconds for the helper to register, so its "opened" could come after the fallback had opened that helper a second time (#141).
- On Windows, a lead whose Claude Code session ended counts as gone at once, as on macOS and Linux: the heartbeat's `$CLAUDE_PID` is checked through Windows itself. Before, Windows never checked it, so an ended lead stayed alive in `colony who`, boot and `colony leads` until its status comment went stale 15 minutes later (#143).
- `--attach` sends a file written with Windows line endings with plain ones, so the comment reads the same from every computer. Before, its `\r\n` went into the comment as written (#143).
- A Windows host opens each session in a Windows Terminal window of its own, named `colony-host`: `wt` starts it when it's missing and adds the tab to it when it's there. Before, the host opened with `wt -w 0`, the most recent window, and when the only one was the person's own, started from Explorer, the host's scheduled task got no tab until a window it could reach existed, so every open failed with "the Windows Terminal tab never ran colony host-session" (#140).

## 0.7.7, 2026-12-02

A remote open waits for the host's word that the helper registered, `colony stop` cancels a pending open, an open bundle no longer freezes landings, a host without the check env file runs the checks that need none of it, and a removed batch's rerun clears its old fix branches.

- `[project] check_env_areas` names the `[checks] areas` whose checks need `check_env_file`, such as `["backend"]`. A host without the file now runs another computer's batch check whose areas are none of those, such as a web-only round, and declines only one that checks a listed area or names no area, with a "can't run here" that names the area. Set nothing, and every check needs the file, as before. `colony batch` refuses a name `[checks] areas` doesn't hold (#138).
- A rerun of a removed batch no longer stops at round 1's fixer. A batch that starts where a removed run of the same name left local fix branches, `<project>/fix-<batch>-<card>-r<round>`, deletes them and their worktrees first and says so in one line. `colony tidy` deletes each local fix branch of a batch whose worktree is gone, or goes in that tidy, with its fix worktree, and keeps a running batch's. Before, the old branches stayed, and git refused to cut round 1's fix branch again (#137).
- The lead's busy and room lines hold steady near the load limit. Busy still comes at the limit, but the room line waits until the load has stayed 10% under the limit for 5 minutes, so a load that hovers at the limit gives one line of each, not a flip every few minutes. Both lines go only to a lead with a helper whose wait runs on that computer, or a start waiting in its load queue; `colony open` notes its lead on its queue ticket (#133).
- `colony open <name> --on <host>` waits for the host's reply, up to 5 minutes 50 seconds, and exits 0 only on "opened". On "not opened" it exits 1 with the host's reason, and with no reply it says so and exits 1, the lead's fallback applying as before. When a host doesn't open a helper named for a card, a `blocked:` line signed with the helper's name goes on that card, so the start line's resends stop and a later helper given that name never takes it. A folder git can't read as a checkout is refused with git's own error line. Before, `open --on` returned 0 as soon as the request was posted, so a lead sent its start line to a helper that never opened (#135, #136).
- A host replies "opened" to a helper's open request only once the helper has registered, meaning its `colony wait` has polled on that computer within 140 seconds of the open, inside the requester's 3-minute wait. Otherwise it replies "not opened" with why: the session's exit code when it ended first, or its process when it runs but never registered. On Windows, and on macOS through the same launcher, the host now names the requested account when it isn't signed in there, lists the accounts it has, and opens nothing. Before, a Windows host replied "opened" for a session that never registered, so `colony post` found no session of that name (#136).
- An open bundle no longer stops landings on the integration branch. A `gh pr merge`, a GitHub tool's merge or `colony merge` into it goes through at once, and Colony posts one comment on the bundle naming what joined it; the bundle's checks run again on its new head. Before, the first try stopped, and leads waited for the person's merge of the bundle rather than merge again, so the integration branch froze behind it. The merge guard's other refusals stand (#130).
- `colony stop <name>` cancels a pending open request for that session: a request no host has answered yet, under 3 minutes old, that one of the person's own logins posted, or that this computer still holds. It replies "cancelled <name> on <computer>" to it, so the host skips it, and drops it from this computer's pending requests, so the lead's fallback never opens it here. Before, the stop found no session and the host opened it anyway (#129).
- A batch round's checks that wait for a slot, under the `batch-checks` or `tests` lock, or for a host, write `checks-queue-r<n> <minutes>` to `minutes.md` once the slot frees, and `checks-r<n>` counts from then, so it holds check time alone. A host's reply carries its own slot wait as `queued`. A round that finds a slot free writes no queue line. The minutes table sums each kind of step by its name before the round, so `checks-queue`, `start-checks` and `paid-checks` each get their own row (#131).
- A new helper's first wait delivers every start line for it in the comment that holds its lead's newest one, in order, such as `start: take #41` and `start: then take #42` posted while the helper was still opening. Before, it caught up only the comment's last line, so the helper got its first card only with the lead's resend 10 minutes later (#128).
- `colony check cancel`, Ctrl-C on a followed run, and a newer run in the same checkout wait up to 10 seconds for the cancelled run's runner to record the end, so the next reader sees it cancelled. Before, `colony check cancel` printed `cancelled <run>` while the run still read as running until its runner caught up, which made the fast-check cancel test fail now and then in CI (#132).
- A macOS host replies "opened" only once the session it opened in cmux runs. Its cmux workspace runs the same `colony host-session` launcher as a Windows window, and the host waits up to 60 seconds for its word, else replies "not opened" with why. Before, it replied "opened" as soon as `cmux new-workspace` ended 0, so a session that never started still counted as opened and the lead's fallback never fired (#134).

## 0.7.6, 2026-12-02

A helper's own post on its card ends its start line's resends, agents may push a release tag the repo names, a missing check env file no longer stops a computer's checks, and the host writes its own log on every system.

- A `[project] check_env_file` that is missing on a computer no longer stops that computer's checks. When the team's file isn't there and `.colony/colony.local.toml` sets no value of its own, `colony fast-check`, `colony merge` and a batch run without it, after one note naming the setting and the local file. A local value that names a missing file still stops with an error. A host still declines another computer's batch checks without the file (#126).
- `colony host --run` writes its own log, `~/.colony/<project>/host.log`, on every system: its start, each report and request, each failed pass and a crash's traceback. On Windows the log stayed empty, since the logon task runs pythonw with no console and no redirect. The launchd agent still points at the same file, and each line lands there once. Past 1 MB the log keeps its newest half (#123).
- A helper's own line on a card ends its start line's resends: `colony post <n>` from the helper acknowledges that card's starts, and the lead's wait also counts any line the helper signed on the card since the start went, so a helper that posted `done` within the acknowledgement window never gets the start again (#124).
- `[safety] push_tags`, such as `["v*"]`, lets the push guard pass `git push <remote> refs/tags/<tag>` for a matching tag, which only creates one: a forced push, a delete, `--tags` and `--mirror` stay refused. A pattern counts only when the working copy and the colony.toml on GitHub's default branch both name it. Empty, the default, every tag push is refused as before. Colony's own repo sets `["v*"]`, so an agent can push a release's tag (#125).

## 0.7.5, 2026-12-02

Batches that land on green and take turns at the checks, leads and helpers that come back after a sleep or a restart, every plan group started at once, a fixer that resumes and keeps its edits, a fair first wait, helpers opened to measured room, and a Windows host without an administrator.

- One batch's checks run on a computer at a time: a batch round's checks hold the one slot of a new `batch-checks` lock beside their `tests` slot, so two batches' checks never share the computer however many test slots are free. The next batch waits its turn in the lock's queue, or runs its checks on a host with a free slot. `[locks.batch-checks] slots` raises the number (#119).
- After a sleep, a restart of the computer or a restart of Claude Code, the lead's wait and the watchdog start again every lead and helper on this computer that stopped, as `colony resume` does: leads are noted and reopened now, not only background helpers. They name what they started again in one line on the coordination issue. A session stopped with `colony stop` or `colony intent done` stays stopped. The watchdog's sleep clock outlives it, so the one the computer starts after a restart sees the restart. A restart of Claude Code alone counts once every background session Colony saw is gone on two checks in a row (#120).
- Every task group of an orchestrator's plan starts with the plan: `colony plan start` queues every group at once, in plan order, and opens leads up to `team.max_leads`, and `colony plan done <group>` opens the next queued group in the lead slot it frees, with no second `plan start`. `colony plan` shows a held group as `queued for room, place N of M`, and `colony progress` lists the queued groups above the cards, as `held` in its `--json` (#121).
- `colony batch --resume --name <n>` goes on with a stopped batch in its own worktree: it keeps the rounds it recorded, merges what the cards' branches gained since, and runs the next round on those commits and what failed, in place of a new full batch. A fixer stopped as silent before its first commit starts again at once, once. A batch that stops, or gets Ctrl-C or SIGTERM, leaves no step marked running in its `state.json`, and `colony stop` clears those of any batch whose process ended (#117).
- A batch's fixer runs only the fast check of its findings' check areas, in the foreground, whatever the gate runs, and commits before it runs it. A command the fixer started and still waits on counts as work, so it is not stopped as silent until the 20-minute stall. A fixer stopped as silent has its uncommitted edits committed on its fix branch and merged, never dropped with its worktree (#117).
- A green `colony batch` lands its own pull request, with no go line from a lead, when `[safety] merge_into` names a branch and the merge guard's own check of its `gh pr merge` passes: merge_into on the default branch allows the base, and no freeze or open bundle stands in the way. GitHub's branch rules still decide, and a merge waiting on required checks is queued with `--auto`. The batch says on the coordination issue whether it landed, and why it didn't, such as findings it left open (#118).
- A new helper's first wait delivers every line posted for it since its session opened: its first read starts a minute before the opening time in the session's file, in place of a read time an earlier session under the same name left behind. A wait behind the computer's shared read of the board now reads its own gap and leaves the shared read alone. Before, one wait hours behind started the shared read afresh from there, and every wait on the computer, the new helpers' included, got no line for about ten minutes while it read forward again (#114).
- `colony batch` merges the commits of a fixer it stopped as silent, such as one that committed and then waited on a background check, so the next round reviews the fix instead of an unchanged head (#113).
- A changed path no `[checks] areas` entry names, and no test of its own covers, runs every area's check (`[checks] all`), as the config says, instead of ending `not run` with no check at all. A path a test names still runs only that test (#113).
- `colony stats` and a batch's card stats count a card with no start line from the first commit on its branch, and take its builder from its `done` line (#113).
- `colony batch` merges a card's branch from origin when the local one is behind it, and says so in one line, so a stale worktree's branch no longer brings back conflicts origin already fixed. A local branch and origin's that have diverged stop the batch, naming both commits, and `--card N=origin/<branch>` is accepted (#108).
- `colony lock` takes `--wait` and `--slots` after the lock's name too, as in `colony lock tests --wait 60 -- pytest`; before, the first flag ran as the command. A word before the `--` it doesn't take, or a program that isn't on PATH, ends it with 2 and one line on stderr, never a traceback, and the command never runs (#115).
- Helpers open only to this computer's measured room. A queued wave counts this computer's free slots alone, since it never opens on a host; before, it added a live host's free slots and opened them all here, which ran 8 helpers on room for 4. `colony open <name>` refuses a helper past this computer's slots unless a live host has room, and says to queue it with `colony helpers <n> --open`. When every helper of a lead is busy, its ready cards queue and this computer has room for more, the lead's `queued:` line names how many to open, so the queue spreads over new helpers instead of running one after another (#116).
- `colony host` installs on Windows without an administrator: its logon task names the person's own Windows user, where a task naming no user failed with "Access is denied". A failed install leaves no task file behind, so `colony host --status` no longer calls it installed (#110).

## 0.7.4, 2026-12-02

A fair tests lock, the fast check in every batch round, helpers a host opens that start, a batch round's checks on a host with room, and a regen that installs first.

- `colony lock` serves its waiters in arrival order, across sessions on one computer: a run with no free slot takes a ticket in the lock's queue, so a short fast check that starts later never takes the slot ahead of a waiting batch. A batch's checks wait in the queue with no time-out, so the 30-minute stop no longer ends a queued batch, and a host's free test slots count its queue. `colony lock --list` shows each lock's queue in order under its holder (#109).
- A helper a Windows host opens now starts: the host's Windows Terminal tab ran `claude <prompt>` on `wt`'s command line, which `wt` cut at the prompt's first `;`. The window now runs `colony host-session`, which reads the session's command and environment from a launch file, and the host replies "opened" only once the session has run 20 seconds, else "not opened" with the launcher's error. Only a live `colony open` or `colony helpers --open` posts an open request: a queued wave opens on its own computer, a newer `colony helpers --open` replaces the lead's queued waves, and a wave ends once its lead has the helpers it asked for. `colony stop <name>` reaches a helper a host opened that never posted a status, by the host's "opened" reply (#111).
- A batch round's checks run on a host when this computer has no free test slot: the host's status comment reports its free test slots, the batch pushes the round's commit to a branch of its own and posts a check request, and the host runs the check command in a worktree of its own under its own locks, then replies with pass or fail, the duration and the first failing lines, with no environment value. A host that can't run the command replies "can't run here", and the batch tries the next one; with no host, the round waits here as before (#107).
- `colony batch` installs before it regenerates: on a conflict only in generated files, the batch worktree's `install` runs first, then each package folder the `regen` command runs in, such as `tools/api-generator`, so regen no longer fails with ERR_MODULE_NOT_FOUND in a fresh worktree (#105).
- Smart checks (#60): every mode's `[gate] check` is now "fast", so a batch round runs `[project] fast_check` for the areas its cards touch, and the whole suites are left to CI and release time. `colony batch --fast` runs the fast check once too. A project sets `[gate] check = "full"` to turn the whole suites back on (#93).

## 0.7.3, 2026-12-01

The launch release: a second computer joins as a host, the README and the repo are ready for strangers, and the fixes from the stranger trial and the long runs.

- `colony host` makes a second computer a host, pasted once (#97): it names what the computer lacks, installs itself to start at every login (a Task Scheduler task on Windows, a launchd agent on macOS, a systemd user unit on Linux), and keeps a status comment with the computer's room and each signed-in account's usage. `colony who`, `colony capacity` and `colony accounts` list each live host; an account's helpers on every computer count against its one cap. A session opened on another computer starts in the permission mode its lead published, so a helper on Windows no longer waits on a permission prompt. `--stop` removes the host and `--status` says whether it runs.
- Leads open helpers on a host (#102): `colony helpers --open`, `colony open` and an orchestrator's group lead send each session to the live computer with the most room, through an open request on the coordination issue that the host answers within 3 minutes, else the session waits in this computer's wave queue. On Windows the host opens a Windows Terminal tab, or a console window. `colony stop` reaches a session a host runs, and `--on <computer>` names the host for `colony open` and `colony stop`.
- `colony join` posts its helper's status comment before the session starts, so a second computer's join no longer takes the same builder name, and `colony open` refuses a name live on another computer or for another lead (#104). On Windows with no real `python3` on PATH, a command Colony runs now runs `python3` and `python` as the Python that runs Colony, instead of the Store's alias.
- A README that says what Colony is in 10 seconds, with a 27-second demo of real Colony output and the speed baseline's real numbers (#84).
- A social preview image for the repo's link cards (#76).
- Stronger issue and pull request templates (#76).
- An `examples/` folder with four ready setups, a solo Next.js app, a Python service, a hackathon team and a startup with a knowledge vault, each a `colony.toml` and a README, which a test loads with Colony's own config reader (#76).
- Examples, comments and tests use placeholder people, `ana`, `ben` and `pat`, in place of the founders' names, machines and logins (#75).
- The stranger trial's docs fixes (#86): the install page lists only the routes that work today, says a helper may first wait on Claude Code's folder-trust question, and says setup runs inside Claude Code.
- The stranger trial's code fixes (#91): Colony tells the lead when a helper will wait on Claude Code's folder-trust question and how to answer it, setup checks its work with `colony --dry-run`, a lead whose session ended counts as gone at once, and `colony help [command]` prints the command's help.
- Accounts: a helper opens only on a subscription account, and an API-billed one takes none until `[accounts.<name>] api_billing = true` (#72). An account with no usage reading, or a stale one, takes no helper, and an account named with `--account` keeps its cap (#87). `colony accounts login <name>` signs an account in, in a folder named after it (#98).
- Capacity: a freed helper slot goes to the queued waves in order, each lead taking its fair share (#83), and past `[machine] busy_load` no new helper or batch check starts until the computer's load falls, each waiting its turn (#101).
- Lines: a lead's stop, a card's move or close, or `colony stop` ends a start's resends (#90); a redirect goes back once, and `colony post --withdraw` takes a line back (#95); a card that names a builder holds that name for its lead (#99).
- Batches: `colony batch --tiny` gives a TINY card the fast check and one cheap reviewer, then its own pull request (#96); a silent fixer stops after 5 minutes and its round goes on (#100); a round that changes no `[gate] walk_paths` skips the walk and says why (#103).
- Checks: a path no check area names runs its own tests or ends `not run`, never a silent pass (#92), and the tests read a fixed load and memory, not the computer's (#85, #94).
- `colony stop` checks only a helper's own worktrees for unsaved work (#88), and `colony idea` writes only to the register the repo has committed, or refuses and names the setting (#89).

Upgrading: `colony upgrade` moves the pin to v0.7.3 and refreshes the launcher, the wait guard, the hooks and the role skills. To add a second computer, paste `colony host` there once. An account billed at API prices now takes no helper until you set `[accounts.<name>] api_billing = true` for it. When `colony idea` refuses, name your register with `[knowledge] future_work`.

## 0.7.2, 2026-12-01

- Your own `colony` follows the repo's pin inside a checkout too: when `.colony/bin/colony` pins another version, a `colony` you installed yourself hands the command to the launcher with the same arguments, before parsing it, as it already did outside a repo (#55). The launcher's own install, a matching version, and an editable install inside the Colony repo itself run in place; an editable install matches no pin elsewhere. `COLONY_NO_HANDOFF=1` turns it off.
- Your own `colony` says at most once a day, on stderr in one line, when it is older than the newest release on GitHub or the repo's pin, with the update command for how it was installed: `uv tool upgrade puffin-colony`, `git -C <clone> pull`, `npm install -g puffin-colony@latest` or `pipx upgrade puffin-colony`. It installs nothing itself, and stays silent offline and inside helper sessions (#55).

Upgrading: `colony upgrade` moves the pin to v0.7.2 and refreshes the launcher, the wait guard, the hooks and the role skills. Update your own install once with its update command, such as `uv tool upgrade puffin-colony` or `git -C <clone> pull` for an editable install; after that it says itself when it falls behind, and inside a repo it runs the repo's pin. Set `COLONY_NO_HANDOFF=1` to try a clone's own code in another repo.

## 0.7.1, 2026-12-01

- Lessons from long orchestrator runs (#50): an orchestrator studies the product's own source of truth before each plan, and finished helpers and group leads are closed. `colony stop` finds every session it opened. Helper names stay unique across leads, people and computers. A finished group's folders stop blocking a new group. The kill guard no longer refuses plain text, and a start line counts as taken only once it is read. Long launch commands no longer cut off in cmux. `colony upgrade` keeps uncommitted local settings, and the push guard allows a push from a sibling repository. A merge into dev warns of an open bundle, and a batch agent's minutes count every turn.
- `colony` runs from any folder (#52): each command remembers the repo it ran in, and outside a repo it picks `$COLONY_REPO`, the default, or the only remembered repo. `colony repos` lists them, `colony repos default <path>` sets the default, and `colony repos forget <path>` drops one.
- A session starts as a plain lead, and as an orchestrator only when you ask (#53): in orchestrator mode, plain `colony` asks only which area the session runs, and `colony orchestrator <area>` names it `<person>-<area>-orchestrator`, such as `ana-marketing-orchestrator`, over no folders, so its group leads' claims never clash with it. A first message of `orchestrator` or `orchestrator <area>` does the same in any mode, for that session only. One person runs one orchestrator per area, and naming a stopped one's area resumes it.
- `colony tidy` deletes each branch whose work is on origin's integration branch or base, on origin and in the clone, so the card branches a batch merges locally no longer pile up. It keeps protected branches, `colony-shared`, branches with an open pull request, checked-out branches and open cards' branches. `[tidy] delete_branches = false` turns it off (#51).

Upgrading: `colony upgrade` refreshes the launcher, the wait guard, the hooks and the role skills. `.colony/playbook.md`, `.colony/core.md` and `tools/board` are copies setup filled in, so copy them again from the package for the new rules, and fill in their placeholders as setup did. Run `colony repos default <path>` once, with your repo's folder, so `colony` works from any folder.

## 0.7.0, 2026-11-25

The run-lessons upgrade: 85 changes learned from one long run with several leads, orchestrators and many helpers. A session now starts from your standing orders without onboarding. Helpers open by live account readings and the computer's room. The watch knows a session that waits on purpose. Colony recovers what a crash or a sleep stopped, and every merge waits for your yes.

Changes to know before you upgrade:

- Agents merge into nothing by default. `[safety] merge_into` lists the branches they may merge pull requests into, and it counts only once it is on GitHub's default branch. A project whose leads merge into an integration branch must list it.
- The push guard allows one form of push alone, on a line of its own: `git push -u origin HEAD:refs/heads/<branch>`. Every other push is refused, and so is a kill by name or pattern, such as `pkill` or `killall`. Close a session with `colony stop <name>`.
- You approve a helper's command at your own terminal, with `colony approve`. No approval travels through GitHub.
- Worktrees go in `.worktrees` inside the repo by default, and Colony makes them nowhere else. Your own settings go in `.colony/colony.local.toml`, and `colony upgrade` migrates old settings.
- Every account is used by its room and reset times, in one ranking: `[pool] order = "pace"`, the new default, puts the account with the most weekly room left an hour until its reset first, a soft aim so no week goes to waste; `"reset"`, the old default, still ranks by the soonest reset. A lead's own account takes its place there, one fewer than its cap and only while the lead keeps 10% of each window; `[pool] share_lead_accounts = true` drops those limits. Each session runs at most `[subagents] max_running` subagents, 2 by default. Builders run only as helpers.
- `colony release` freezes the integration branch while the release is checked, lists every unreleased pull request, and brings the release back through a pull request instead of a merge.

Standing orders and starting a session (profiles.md, boot.md, decisions.md):

- Standing orders at three levels: your personal profile, which follows you into every repo, the team's `.colony/team.toml`, and settings for one session. The stricter rule wins when two disagree. `colony profile` shows each order and where it came from, and `colony prefer` adds, lists and removes rules, including a correction you made.
- Setup asks its questions once, and can import preferences from your agent tool's memory after you confirm each one. The personal profile is never committed, and no profile holds a secret.
- The startup routine runs by itself: it loads the orders and the last handover, refreshes the project summary, checks the live leads, pull requests, cards, accounts and the computer, then prints a short briefing and its next step. A handover is saved whenever a session ends, crashes or compacts.
- Named modes, such as `colony mode orchestrator` or `unattended`, switch a bundle of orders on with one word. A one-sentence request becomes a plan of task groups with owners and done-when results. Every helper starts with its lead's orders.
- A lead asks you only through `colony ask`, with a full explanation, and records your answer word for word. Topics not to raise, and a daily spending budget, bind every session.

Capacity (capacity.md):

- A policy for the team's pool of accounts, from any provider: which to use first, when to switch, and how many helpers each runs. `colony helpers <n> --open` opens helpers in waves, by live readings, and plans around each account's reset. `colony accounts` lists and finds accounts.
- Colony reads the computer's cores, memory, disk and load, and sets how many helpers, test runs and builds run at once. `colony lock` guards what can't be shared, such as one test database.
- A session stopped by a usage limit wakes when the limit resets, and after a sleep the helpers that stopped start again. `colony services` checks every service the team relies on, and the lead hears when one fails.

Messages (messages.md):

- `colony wait --follow` keeps running, one wait per session. Start lines are re-sent until acknowledged, a nudge wakes an idle recipient, unread lines come back after a compaction, and a line to an unknown name is refused. Leads on every computer see and message each other, and notes travel as attachments.

Watching (watch.md):

- The team watch knows a session that waits on purpose (`colony intent`), so it raises no false "stuck" alerts. Helpers report on a rhythm, cards show progress against their predictions, and helper chatter is folded. A watchdog keeps watching when every session has stopped, and a status page opens on a phone.

Safety and recovery (safety.md):

- `colony crash-report` says when each session stopped and the likely cause, and `colony resume` reopens every session that was alive before, on its own account and in its own folder. A background command stopped from outside, such as a session's `colony wait`, is named to its session so it starts again. `colony safety protect` turns on a GitHub ruleset for the protected branches.

Checks (checks.md):

- Checks run in proportion to the change, each within a time budget, and a slow one runs in the background while work goes on. Results stream as they arrive, a passing result is reused for the same commit, and `colony ci` starts CI on any commit and posts its results.

Folders (folders.md):

- One lead registry for every copy of the repo. A lead lends folders for a card, borrows from another, and frees those of a lead gone silent. Every command follows the configured check settings.

Releases (releases.md):

- The release pull request's description is written from the merged work: what changed, migrations, tests removed or changed, and check results. A merge freeze binds every person's leads. `colony release --only` releases a chosen part, and `colony branches --sync` keeps the long-lived branches in step. `colony health` keeps the shared branch green, `colony step` hands the person tested steps, and `colony plain check` keeps status messages plain.

Cards and testing (cycle.md, testing.md):

- `colony card new` names cards that plan to touch the same files. A card can wait for others and starts when they land, and an idle lead picks up its next queued card. A helper's changed files come from its diff, and finished cards close whatever branch they merged into. Testers reuse the accounts and fixtures you prepared, and share one findings list across computers.

Upgrading: `colony upgrade` refreshes the launcher, the wait guard, the hooks and the role skills, and migrates `.colony/colony.toml` with `colony config migrate`. Uncommitted edits of `.colony/colony.toml` stop it: `colony config local --from-edits` moves them into `.colony/colony.local.toml` first. `.colony/playbook.md`, `.colony/core.md` and `tools/board` are copies setup filled in, so copy them again from the package for the new rules, and fill in their placeholders as setup did. A project whose leads merge into an integration branch adds it to `[safety] merge_into`, on the default branch, before the new pin reaches its sessions.

## 0.6.0, 2026-11-12

Hack mode holds up through a long day with several people, each with a lead on their own computer: leads see each other reliably, merges queue across computers, the demo has a clock, and everyone knows what is live. The parts that help every mode now work in every mode. A builder's fast check runs for its card's area, `colony tidy` clears finished worktrees, and the push guard reads a push the way git does.

Fixed:

- `colony who` said "Helpers: none alive" whenever a post held `] [`, such as `colony merge`'s own `[merged]` line, so a helper stuck at a permission prompt went unseen. Status comments are now read one per line, and when GitHub can't be read, `who` says unknown, never none.
- The wait guard refused ordinary commands: joined operators such as `);`, and `$(...)` with quotes inside. It now splits them, and lets a line it can't read run, unless that line holds a `git push`.
- The 300-character limit counted the `for <to>: … (from <sender>)` around a sentence, so a sentence under the limit could be refused. It counts the sentence alone. `colony post` and `colony say` take several sentences as one comment, and a lead may send `stop:`.
- A relative `check_env_file` is found in the repo's main checkout when a worktree has no copy.
- Hack worktrees went next to the repo, where they piled up in the person's folder. They now go in `[project] worktrees`, helpers are granted only that folder, and `colony merge` removes a clean worktree once its branch lands.
- One `colony wait` listens per session: a newer one wins, and the older one says so. Lines a board move copies wake no one.
- `tools/board` posts are signed `(from <name>)`, so a lead's own posts don't wake it. A `for <name>:` line reaches that session alone, and `colony post all` means `@all`.
- A settings folder two people share is labeled by its person, and `--dry-run` posts nothing.
- `colony merge` names the failing tests, keeps each run's whole output in `~/.colony/<project>/merge-logs/`, runs a failed check once more, and tells a base that fails on its own apart from the branch.
- `colony --dry-run` and `colony claim --dry-run` in a repo with no live lead claimed the lead: they wrote the heartbeat, `.colony/leads.toml` and a status comment. They now say `would lead <name> ... Nothing ran.` and write nothing. The hack docs name the lead `<login>-main-lead`.
- A helper's first `colony wait` read back only the last hour, so a start line its lead posted earlier, while the helper waited on a prompt, never reached it. The first wait in each Claude Code session now looks further back for the newest start line its lead signed for it that it hasn't answered.
- Two named leads on one computer shared one listener file, so the second lead's wait stopped the first. Each lead's listener now carries its own name.

Hack mode:

- The lead reads gathered lines every 2 minutes. `urgent:`, `blocked:`, `question:` and the person's own lines still come at once.
- Setup asks the demo time, `[hack] demo`, with no default. `colony who` and `colony status` print the time left first, and the team lead's wait posts `@all freeze: only fixes from now` an hour before it.
- `colony merge` runs the fast check once, and notes a check that takes over 90 seconds. The person, at their own terminal, can switch the check off with `colony gate off` until the demo, for 4 hours at most.
- One merge runs at a time across every computer of the team: a merge takes the team's turn, a marker commit on origin's `refs/colony/merge-lock`. Several branches land with one check, and each alone when that fails.
- The hack rules let the person trade checks for speed, put building first, and make "be quiet" mean quiet.
- `colony handoff @<login>` hands this person's open branches and claimed paths to another person's lead.

Every mode:

- `colony who` and `colony status` print what is live, from GitHub's deployments to `[project] deploy_environment` or a `colony live <sha>` line, and what landed on the base since: merges, pull requests and squashed pull requests by name, and a count of other commits. Outside hack mode the line shows only once a deploy is known.
- The lead's wait warns when a helper's call has waited on a prompt for 10 minutes, and when the computer slept. On a Mac it keeps the computer awake while the lead runs. `colony who` shows each helper's folder, branch and any call that waits.
- A lead's identity is kept for its Claude Code session in `~/.colony/sessions/<id>.json`, readable by you alone, so commands and hooks run as the lead with no env line and no token.
- Claims take single files as well as folders, and `colony claim --add` and `--release` change them while leading. `colony stop` stops this project's sessions on this computer, but never one with uncommitted work unless `--force`. The other leads hear both, except in solo mode.
- `colony say --private` sends a line through `[messages] private_repo`, a private repo the team owns, and leaves only a pointer on a public board. `colony private` reads it.
- `colony share <file>` puts a file on the `colony-shared` branch and posts its link. `colony need` asks another lead for something and tracks it until `--done`.
- Every wait on a computer shares one read of GitHub, and a wait sleeps through GitHub's rate limit instead of failing.
- When a batch's checks fail, they run once more on the batch's start commit alone. A failure that shows there too goes to no fixer, and when it is the only one left, the batch stops and says to fix the base or the checks' setup.
- `colony batch` notes a check database on another computer, as `colony merge` does.
- The playbook's Lead section says the person comes first, what to do with the watchdog's alarms, and when to use `colony need` and `colony share`.
- `colony fast-check` runs `[project] fast_check` for the check areas the branch changes, and ends on one line for the done line: passed, failed or not run. A check that ran nothing counts as not run, in `colony batch`'s rounds too, never as a pass.
- `colony take <n>` prints the command that makes the card's worktree in `[project] worktrees`, which may now be relative. `colony tidy` removes the clean worktree of each finished card, batch, fix and retro, and the merge worktree when no merge runs.
- `colony helpers --open` and any background launch stop before opening a session that would wait on Claude Code's question about the repo's `.mcp.json` servers, and name the one-time step. A stale card whose helper waits on a prompt says so, with the `claude attach` command that answers it.
- Each role loads only its own lines: the lines only a builder or only the lead uses moved from each preset's core into the `colony-builder` and `colony-lead` skills.
- On Windows, git writes a symbolic link as a one-line text file when it can't make links, so a linked rule or skill never loads. `colony` and `colony join` say so, and `colony fix-links` turns each untouched stub back into a link in the repo and every worktree.

Security:

- Status comments and `live:` lines count only from the team's logins, or, with none set, from someone with access to the repo. Each field is checked.
- The push guard refuses a line it can't read when that line holds a `git push`.
- The push guard reads a push as git does: a shortened option such as `--del`, `--prune` and patterns such as `+refs/heads/*:refs/heads/*`, both readings of the first word after `--repo`, and, for a push that names no refspec, what `remote.<name>.push`, `remote.<name>.mirror` or `push.default` sends, such as every branch with `push.default=matching`. When git config can't say, or a command earlier on the line such as `git checkout` can change it, a forced push must name its branch.
- Only the person, at their own terminal, can switch the fast check off. No agent can.
- A private line goes out only after GitHub says, at that moment, that its repo is private.
- `colony share` asks for `--public` on a public repo, and refuses links, files that hold secrets, and files in folders such as `.ssh`.

Upgrading: `colony upgrade` refreshes the hooks and the role skills. `.colony/playbook.md`, `.colony/core.md` and `tools/board` are copies setup filled in, so copy them again from the package for the new rules, and fill in their placeholders as setup did. `[hack] deploy_environment` still counts.

## 0.5.0, 2026-11-07

Fast batches: a round checks and walks only what changed, a batch runs at most 3 rounds, and a rate limit moves a step to the next account instead of hanging it. Hack mode gets what a dry run of a two-person team found.

- With `[checks] areas`, a round runs only the check areas its change touched, through `{areas}` in `[project] checks`; a round after a fix adds the areas that failed. A change only under `[checks] skip` skips the checks. `[project] web_checks` is gone: a colony.toml that still has it is refused with a line naming `[checks] areas`.
- A failing test whose output names a timeout or a time limit runs once more by itself with `[checks] rerun`, and counts only when it fails again. Only a test whose every failure reason names a timeout or a time limit reruns, and a test with no reason never does. The round passes on its reruns only when nothing else in the output failed: a failed step, a test runner's `ERROR`, or a sign such as make's `*** [lint] Error 1` or a compiler's `error:`. Pytest's `ERROR path::test` lines now count as failing tests.
- The walk runs only when the change touches `walk_paths`, walks only the screens `[walk] screens` says the changed files feed, and can drive the `agent-browser` CLI with `[walk] browser = "agent-browser"`, with no MCP server loaded.
- `minutes.md` and the PR's minutes table show what each skipped or narrowed check run and walk saved, against `[checks] minutes` and `[walk] minutes` and `cost`.
- A batch runs at most 3 rounds. After the last, each review or walk finding still open becomes a card, and the PR opens listing them; failing checks still stop it.
- Agents stream their events, and Colony watches them: a step whose account hits its rate limit, a 429 that lasts 5 minutes or a Claude subscription's "You've hit your limit", runs again on the person's next account with room, and the batch stops naming the account when none has room. An agent silent for 20 minutes is stopped as failed.
- Ctrl-C, or SIGTERM, stops a batch with every agent, check and rerun it has running, each of which runs in its own process group.

Hack mode, from the dry run:

- A board at 300 comments (`[limits] board_comments`) moves to a fresh pinned `Board: <project>` issue that links the old one. `tools/board` follows it, and its reads stay incremental. When two posts move the board at once, the lowest fresh board is kept and the other closes with a link to it. A move that stopped half-way is finished on the board it opened, and a reader follows the old board's closing note before it searches by title.
- `colony merge` posts `[merged] <branch> → <base> <short sha>, fast check passed` on the board after it pushes.
- The wait guard refuses a `git push` that would force-push, rewrite or delete the base or the repo's default branch, in every mode. A plain push and a forced push of tags alone still run.
- `BOARD_WAIT=off` stops a `while tools/board wait; do <agent>; done` loop. `tools/board wait` asks GitHub only for what came since its last check.
- `AGENTS.md` asks for a `Not verified:` line, `DEPLOY: <what>, <when>, rollback: <how>`, file claims and releases, and handoffs that name a commit.
- Fixed: the prompt hook stayed off GitHub for a minute after `colony wait` ended, so it missed new posts.
- Fixed: hack setup wrote the setup person's worktrees path into the shared config. Hack's default, `~/worktrees`, now applies.
- docs/hackathon.md: only the person who runs setup needs Colony. Teammates clone, run `gh auth login`, and open Claude Code.

## 0.4.0, 2026-11-06

Colony comes with the repo, pinned like a package: a teammate clones, opens Claude Code and logs in.

- The repo carries `.colony/bin/colony`, a launcher pinned to one Colony version, which `colony hooks install` writes. It installs that version from its GitHub tag through uv once per computer, and installs uv when the computer has none.
- The repo's hooks run the launcher, and a SessionStart hook puts `.colony/bin` first on the Bash tool's PATH through `CLAUDE_ENV_FILE`.
- At most once a day, the lead sees one line when a newer release than the pin exists, with a link to what changed. `colony upgrade` moves the pin and refreshes the copied files on a branch, ready for a PR.
- The plugin's `colony` hands a repo that carries Colony to its launcher, and its hooks step aside where the launcher runs them.

## 0.3.1, 2026-11-06

- With both the plugin and `colony hooks install`, each hook runs once: a plugin hook steps aside where the repo's own copy can run, so a helper's error or approval line reaches its lead once.
- docs/install.md gives the plugin's real install commands.

## 0.3.0, 2026-11-06

Colony installs as a Claude Code plugin from GitHub, and the lead hears from its helpers sooner.

- Colony is a Claude Code plugin: the repo is a marketplace with one plugin, `puffin-colony`, carrying Colony's skills and hooks, and a session without the `colony` command is told how to install it (#21, #22).
- Colony runs on Windows, with every Windows difference in `colony/portable.py` (#4).
- `colony batch --fast` runs the full checks once and opens the PR (#5).
- Paid checks run inside the provider budget, with their spend in the PR (#6).
- `colony release` and `colony release --after` take the base into the release branch and back (#7), and warn the other leads first (#11).
- A helper's `done` line moves its card to In review (#8).
- The lead gets a `done` line at once while no batch runs (#9).
- The lead's wait raises a helper opened with `open` or `join` that posts no status within 5 minutes (#10).
- Colony finds cmux inside the app when it is not on PATH (#12).
- A tester role checks a release on the deployed app (#13).
- `colony sync` merges the base into a branch and rebuilds generated files (#14).
- `colony stats --calibrate` prints the median minutes per size (#15).
- A person can ask for a quiet lead with `[people.<person>] quiet_lead` (#16).
- Builders write one test per done-when result and post done at once (#17).
- Each new session takes its role name in the app's sidebar (#18).
- `colony join` tells its lead with a joined line (#19).
- A helper's line for `lead` reaches its own lead, and `colony say` takes `--urgent` (#20).
