# Checks

Colony tests less and watches more. A check runs the tests for what changed, not the whole suite. A slow check goes on in the background while work continues. Its first failure shows the moment it appears. A check that already passed on the same code never runs again. And `colony ci` starts the project's CI on any commit and posts the result where the team sees it.

All of this lives in `colony/checks.py`. Its settings are `[checks]` and `[ci]` in [configuration.md](configuration.md#checks), and its commands are in [commands.md](commands.md#checks).

## Why

In one long run, a team of leads and helpers ran the full suite far more often than it needed to. Each run took about 25 minutes. People waited on runs, learned of a failure only when a whole run ended, tested the same commit again and again, and started and watched CI by hand. The rules below remove each of those costs.

## Test in proportion to the change

`[checks] scope` says what a check runs. It has three values.

| Scope | What a check runs | When it is the default |
| --- | --- | --- |
| `related` | The tests for the changed code, plus the repo's guard tests, beside `[project] fast_check` for the areas the change touches | Once `[checks] related` names a command |
| `areas` | The check command for the areas the change touches, as Colony always did | Without `[checks] related` |
| `full` | `[project] checks` for every area: the full suite | Never. `--full` asks for it, as at release time or when the person asks |

So a repo that sets nothing new keeps checking the way it did.

**How Colony finds the tests for a change.** For each changed file:

- A changed test is its own test.
- A changed file in a test folder that is not a test, such as `conftest.py`, a helper or a fixture, runs the nearest folder above it that holds tests.
- A code file runs the tests named after it: `test_board.py`, `board_test.go`, `board.test.ts`, `Board.spec.tsx`, `BoardTest.java` or `board_spec.rb` for `board.py` or `Board.tsx`. When several folders hold one, the nearest wins.
- With `[checks] importers = true`, a changed Python module also runs every Python test that imports it, as `import colony.batch`, `from colony.batch import …` or `from colony import batch`, at any indent. A module under `src/` counts by its shorter names too, so `src/puffin/store.py` is `puffin.store`. It is off by default, since a module many tests import runs them all.
- `[checks] tests` maps any other file to its tests, such as `{ "setup.cfg" = ["tests/"] }`.
- A file under `[checks] skip`, such as a docs page, counts for nothing.

The fast check prints each test it picked and why, before its command:

```text
picked tests/test_batch.py: named after colony/batch.py; imports colony/batch.py
picked tests/test_merge.py: imports colony/batch.py
```

**How puffin-colony picks its own tests.** Colony's own `.colony/colony.toml` runs the related scope with `importers = true`. So a change to `colony/<mod>.py` runs `tests/test_<mod>.py` and every test that imports `colony.<mod>`, and a changed test runs itself. A change to `tests/conftest.py` or another helper in `tests/`, to `pyproject.toml`, to `uv.lock` or to `colony/hooks/`, which the tests load by path, runs the full suite. A change that no test covers at all runs the full suite too. A change only to `docs/` or the top-level pages, such as `README.md`, runs nothing. The full suite stays for CI and a release, and `colony fast-check --full` runs it. Each computer keeps its `[accounts.<name>]` in its untracked `.colony/colony.local.toml`.

**A path no check area names.** A changed file outside every `[checks] areas` entry and outside `[checks] skip`, such as `setup.cfg` or a script under `tools/`, runs its own tests when a test names the file. `[checks] own` is the command for them: `{test}` in it runs once per test file, for tests that are scripts of their own, such as `own = "python3 -I {test}"`, and `{tests}` runs once for all of them. It leaves the areas in the scope they had. Without `own`, `[checks] related` runs them when it is one command with `{tests}`. So a change to a check's own code, such as a docs checker under `tools/`, runs that checker's tests. When no test of its own covers it, or there is no such command, the check runs every area's check, `{areas}` filled with `[checks] all`, as the config says. So a change outside every area never goes unchecked.

When every area's check then says only NOT RUN, its line says so in the words a batch takes: `fast check: not run for web api, the change touches no check area, and its output only says NOT RUN: …`. `colony batch` takes a card whose done line says `the change touches no check area`, as it takes a docs-only card, and refuses one whose change touched an area and whose check still ran nothing.

**Guard tests** are the tests that protect the whole repo, such as architecture or import-boundary tests. `[checks] guards` lists them, and they run with every related check. As a table of check areas, each area's guards run when the change touches that area.

**The command.** `[checks] related` is the command that runs the tests. `{tests}` in it takes the tests Colony found and the guards. `{files}` takes the changed files themselves, for a runner that finds the tests itself, such as `vitest related {files}` or `jest --findRelatedTests {files}`. In a repo with several apps, give each check area its own command, and its own folder with `in`:

```toml
[checks]
areas = { web = ["apps/web/"], api = ["apps/api/"] }
related = { web = { run = "npx vitest run {tests}", in = "apps/web" }, api = "uv run pytest {tests}" }
guards = { api = ["apps/api/tests/test_architecture.py"] }
```

With `in`, the paths start from that folder, so the web command above gets `src/week.test.ts`.

**Nothing goes unchecked.** A changed file that no test names is listed, as `note: no test names <file>`, and in the batch's `checks-<round>.md`. When no fast check, no guard and no test covers a code change, the check runs the area's check command instead, as the `areas` scope would.

**In a batch.** Each round runs the fast check for the check areas its change touches, `[project] fast_check`, and leaves the whole suites to CI and to release time; `[gate] check = "full"` runs `[project] checks` instead. In the related scope, each round runs the related check for that round's change. A round after a fix also runs the tests that failed in the round before, so the fix is proven. `colony batch --full` runs the full suite every round. A fixer's prompt names the related check for its findings' files.

## Every check fast, or in the background

Each kind of check has a time budget in seconds, `[checks] budgets`:

| Kind | Used by | Default |
| --- | --- | --- |
| `fast` | `colony fast-check` | 300 |
| `checks` | `colony check run`, and a batch round | 300 |
| `full` | `--full`, the full suite | 0 |

A command follows its check's output up to the budget. Past it, the command returns and the check goes on in the background, so no one waits. A budget of 0 sends the check to the background at once, which is why the full suite never holds anyone up. `--wait <seconds>` sets the budget for one run.

A check that returns early ends on this line, and exits 3:

```text
fast check: running in the background past its 300 s budget, so work goes on: `colony check watch fast-…` follows it, and `colony check status` shows it
```

`[checks] caps` stops a run past its cap, in seconds, and counts it as failed. Without a cap, a run goes on until it ends. A batch round past its cap stops the batch. Every command that runs a check follows the same settings: `colony merge` runs the fast check for the merged change in `[checks] scope` and stops it past the `fast` cap, a batch whose gate runs the fast check stops its round past the `fast` cap, and a batch's run on its start commit and its reruns stop at the round's cap.

While its check runs, each background run, and each batch round's checks, holds one slot of the `tests` lock, the same lock `colony lock tests` takes (see [capacity.md](capacity.md#locks)). The lock has as many slots as test runs this computer runs at once, so a busy computer runs fewer checks at a time, and `[locks.tests] slots` sets the number yourself. A batch round's checks also hold the one slot of the `batch-checks` lock, so one batch's checks run on a computer at a time however many test slots are free, and the next batch waits its turn or runs on a host; `[locks.batch-checks] slots` raises it. A run also holds one slot of each lock `[checks] locks` names, such as `["test-db"]` for one shared test database. Its command gets each slot's number in `$COLONY_LOCK_SLOT_<NAME>`, such as `$COLONY_LOCK_SLOT_TEST_DB`, so each run can use its own database or port. A run with no free slot waits in the background in the lock's queue, and `colony check status` says what it waits for. The slots go to the queue in arrival order, across every session on this computer, so a short fast check that starts later never takes the slot ahead of a batch that waits. Its cap counts from when it gets its slots, and a background run gives up after 30 minutes. A batch round's checks write their wait to `minutes.md` as `checks-queue-r<n>`, apart from `checks-r<n>`, their run's own minutes. A batch that changes only documentation, every path under `[cycle] docs` or a Markdown file at the repo's top, runs its round checks here at once: they take no slot of any lock, so their command gets no `$COLONY_LOCK_SLOT_<NAME>`, and they wait for no load limit, since such checks take seconds. A batch round's checks never time out while they wait in the queue: they keep their place until a slot frees, or run on any computer with a free slot ([Checks on another computer](#checks-on-another-computer)).

Each run lives on this computer, under `~/.colony/<project>/checks/runs/`: its state, and its whole output in a log. `colony check status` lists the runs, the running ones first, with how long each has run against its budget and its first failure. `colony status` lists the running ones too. Colony keeps the newest 50 ended runs.

## Watch runs live

A check's output streams to the command that follows it, line by line. The moment a line shows a failure, the run marks it as its first failure, and every command that follows the run prints it at once:

```text
colony: first failure, 42 s in: FAILED tests/test_board.py::test_moves
```

`--until-failure` returns right there, with exit 1, and leaves the rest running, so fixing starts while the other tests run. `colony check watch <run> --until-failure` does the same for a run already going.

A line shows a failure when it is pytest's `FAILED` or `ERROR` line, a pytest progress line with an `F` or `E`, a JS runner's `FAIL` or `×` line, go's `--- FAIL:`, cargo's `... FAILED`, TAP's `not ok`, make's `***`, npm's `npm ERR!`, or a check script's `FAIL <step>` line. `[checks] failure` adds the repo's own sign, as a regular expression.

In a batch, the round's first failing line goes into `state.json`, and the batch prints it as it comes. `colony status` shows it: `checks, round 1: first failure at 10:42: …`.

`colony check cancel <run>` stops a run, and so do Ctrl-C while you follow it and a newer run in the same checkout. Each waits up to 10 seconds for the run's runner to record the end, so the next reader, such as `colony check status`, already sees it cancelled. When the runner takes longer, `colony check cancel` says it asked the run to stop and the runner has not recorded the end yet, instead of `cancelled <run>`.

## No repeated runs

Colony keeps each result in a ledger, `~/.colony/<project>/checks/ledger.json`, by:

- the code it ran on: a git tree that holds the checkout's uncommitted and new files too, so the same files give the same tree whatever the commit;
- the command, with its areas and tests filled in;
- a digest of `[project] check_env_file`, so a changed env file runs again. The values are never kept.

A pass on the same code with the same command is reused, and says so: `fast check: passed …: (reused: it passed on this same code at 10:03 …)`. `--again` runs it anyway, and `[checks] reuse = false` turns reuse off. A check that failed always runs again when you ask for it.

Two more rules keep runs from piling up:

- **Join, don't repeat.** When the same check on the same code is already running, a second command joins that run and follows it.
- **Cancel what newer code made pointless.** A new run in the same checkout, of the same kind, on other code, cancels the older one.

A batch reuses a pass for its head's code, and the answer of its start-commit check, which tells whether a failure was there before the cards. So a second batch from the same start never runs that check again.

## A bug card's reproduction

A bug card's builder shows the bug failing before the fix and passing after with `colony check reproduce "<command>"`. Colony runs the command you typed in this checkout, shows its output as it comes, and keeps the result in the ledger above under the card's number: the command, the commit, the tree and whether the checkout held uncommitted changes, all read before the command runs, then its exit code, its last 10 lines and when. `--at origin/main` runs it on the code before the fix, in a detached worktree of its own after `[project] install`, which goes away after, so your checkout is never touched; a failing run you record before your first edit counts the same. `--card N` names the card on a branch that is not `<helper>/<n>`, and with no command it runs nothing and lists the card's runs. A session that owns a bug with no card runs it on its own branch, such as `ana-main-lead/week`, never the base: the runs are kept under that branch, and the pull request of a batch that takes the branch as cardless work lists its verdict as it lists a bug card's. It never refuses on the result.

From the card's runs, Colony reads one verdict at a head, by its code, the way the gate does:

| Verdict | When |
| --- | --- |
| `reproduced and fixed` | The newest run on the head's code passed, and the same command failed before it in time, on other code whose commit is an ancestor of the head: before the fix, on this branch. A failure recorded after the pass, on another branch, or on a commit this clone lacks proves nothing. |
| `evidence incomplete: the command differs` | As above, but the command is not the card's `Reproduce:` line. Run the card's own command before the fix (`--at`) and at the head. |
| `not reproduced: passes, never seen failing` | It passes on the head's code, and no failure of that command was recorded. A pass alone is never a fix. |
| `still failing` | The newest run on the head's code failed. |
| `no reproduction recorded` | No run on the head's code, or only runs on uncommitted changes, which never count. |

`colony check reproduce` with no command prints the verdict at this head, or at `--at <branch>`.

A bug card's done line carries its verdict, `done, … (reproduction: reproduced and fixed: failed at 1a2b3c4, passes at 5d6e7f8)`, so the lead's digest shows it. The batch reviewer reads each bug card's `Report:` line before the diff, checks the verdict, and counts a card whose verdict is not `reproduced and fixed` as an open problem. The pull request lists each bug card with its verdict under `## Bug cards`. Missing evidence never refuses a command: it is shown and counted in review.

Colony never runs the card's own `Reproduce:` line: a card's body is anyone's to edit on GitHub, so it runs only what the builder types, and says when that differs from the card's line.

## Checks on another computer

A batch round's checks, the fast check and the full checks alike, run on the live computer with the most room, as a new helper does ([hosts](capacity.md#hosts)). Each [host](capacity.md#hosts)'s status comment gives its free test slots and its load per core. A free test slot counts the runs already in its queue: a slot held or owed to one is not free.

- While this computer has no free test slot, or is past its load limit (`[machine] busy_load`), every live host with a free slot is asked at once.
- Otherwise a host is asked only when it has more room than this computer: more free test slots, the lower load per core breaking a tie.
- The hosts are asked in turn, the most free slots first, the lower load per core breaking a tie.
- `colony batch --on <computer>` names the host for every round. The batch refuses at its start a name that is neither a live host nor this computer. On another computer, the install and every check run there alone, never here ([A lead on a platform the lockfile leaves out](#a-lead-on-a-platform-the-lockfile-leaves-out)).
- `colony batch --here` keeps the checks here, and asks a host only when no test slot is free here, as a batch did before.

The reviewer, the walk and the fixers run on this computer. A host runs only a live lead's checks, and a round asks one like this:

1. It pushes the round's commit to a branch of its own, `<project>/check-<batch>-r<round>-<short sha>`, as `git push -u origin HEAD:refs/heads/<branch>`, the push guard's one allowed form.
2. It posts a check request on the coordination issue: the commit, the branch, the areas and the check command.
3. The host takes it on its next pass, every 30 seconds, and replies that it took it. It fetches the commit into a worktree of its own, runs the project's `install`, then the check command as written, under its own `colony lock` slots. On Windows, `python3` runs as the Python that runs Colony.
4. It replies with pass or fail, the exit code, the duration and the first failing lines, and removes its worktree. The reply carries no environment value: each value of the check env file, and of every variable whose name says key, token, secret or password, is hidden.
5. The batch takes that reply as the round's result, writes it to `checks-<round>.md` as a run here would, and says in one line which computer ran it. It deletes the round's branch, while it still holds the round's commit.

A host acts only on a request one of the person's own logins wrote, for a live lead, and the batch counts only a reply from those logins. When the host can't run the command, because the program or a service is missing there, or the round checks an area `[project] check_env_areas` lists and the host has no `check_env_file`, it replies "can't run here: <why>", and the batch tries the next host. A host that doesn't take the request within 3 minutes is passed over the same way. The batch never asks a host a round it knows the host can't run. Each host's status says whether it has `check_env_file`, so a host without the file gets no round of an area `check_env_areas` lists, nor a round of every area. A host on a system a uv lockfile leaves out gets no round at all, since the install runs for every area: the batch reads each `uv.lock` git tracks in its worktree, and a lockfile's `supported-markers`, which `[tool.uv] environments` writes, name the systems it installs on. A host whose status names no system still gets rounds, and so does every host when a marker can't be read. A host whose install refused the lockfile anyway, with uv's, pip's or npm's platform error, gets no later round of any area in the batch, and the round goes to the next host or runs here. A host that replied "can't run here" for an area for any other reason gets no round of that area again for the rest of the batch, until a `--resume`, which follows a fix and asks it again. One that refused a round of every area gets no later round of every area, but a narrower round still asks it, since its reply didn't say which area failed. When none of the picked hosts can run a round, the batch prints each host's reason at once, `no host can run them (<computer>: <why>; …)`, and runs the round here; a batch run with `--on` stops with those reasons instead. With no live host, or none left to ask, the round runs here, waiting in this computer's queue for a slot, in arrival order and with no time-out. Approvals stay per computer: a request approves nothing on the host.

### Only where the round installs

An area whose install works on some computers and not others, such as a backend whose tests need POSIX, which a Windows computer runs only through WSL, gets a probe: `[checks] probes`, such as `{ backend = "python3 tools/agent_checks.py backend --can-run" }`. A probed area's checks run only on a computer that can install it:

- **What each computer can install.** Each computer runs each probe in its main checkout, at most once an hour, or at once when the probe changed, and counts the area as able when the probe exits 0 within 10 minutes. A host's newest passing check of an area counts as able too, so a host whose probe once failed says it can again from a check that passed there. Each host states the result in its status, area by area, and the batch's computer runs its own.
- **Where a round goes.** A round of a probed area, or of every area, goes only to a computer that can install each of its probed areas. While this computer can, it runs the round or asks a roomier host that states it can, as above. While it can't, the round goes to the hosts that state they can, the roomiest first, even when this computer has a free slot. A host that states it can't never gets the round: `<computer>: it can't install the backend area: its probe failed there ([checks] probes)`.
- **A host from before probes.** Its status states no areas, so it counts as unknown, not able. It gets a probed round only when neither this computer nor any host states it can, and the batch prints `no computer states it can install the <area> area, this one's probe failed, so <computers>, which state no areas, are asked`.
- **No computer can.** When neither this computer nor any live host can install the round, and no host is unknown, the round runs nowhere. The batch stops with `round <n>'s checks run nowhere: no computer can install the <area> area: …` and each host's reason, and fails no round for it. Go on with `colony batch --resume` once a computer can.

An area with no probe places by room alone, as before, and a repo with no probes checks the way it always did. `--on <computer>` and a batch that runs away skip this choice, but the host named still gets no round it states it can't install.

### A lead on a platform the lockfile leaves out

A lockfile can support only some platforms. A uv lockfile with `environments` for Linux and macOS is one, and so is an npm package that names its `os`. Then `install` can never pass on a Windows lead, so the batch moves its install and checks to a host that the lockfile supports.

- **With `--on <host>`**, the host installs before each check it runs. Nothing installs or checks on the lead. That covers every round's checks, the start commit's check, which says whether a failure was there before the cards, and each fixer's own check, run on the fix's commit. The batch pushes each of those commits to its own check branch for the host to fetch.
- **A host that doesn't take a round** stops the batch and never falls back to this computer. The stop names the line to go on with: `colony batch --resume --name <n> --on <host>` with the same cards.
- **With no `--on` or `--here`**, an install that fails because the lockfile leaves this platform out has three outcomes:
  - When exactly one live host fits, the batch moves there by itself and says so. `state.json` keeps the host, so `--resume` goes on there.
  - When several fit, the batch stops and names them, with the exact `--on` line for each.
  - When none fits, the batch stops and says to run `colony host` on one.

  A host fits when its status names a system other than this computer's, and one that every uv lockfile's `supported-markers` include. When `[placement]` allows only some systems for an area, the batch keeps to those, unless that would leave no host. Any other install failure stops the batch as before.
- **Steps that still run on the lead:** the reviewer and the fixers, as agents. The fixers' worktrees aren't installed. Regen needs packages here, so a batch whose cards both change a generated file still stops when its install can't run here. A fix that a `[gate] stop_cases` rule names is checked here too, and it holds when it can't run.
- **The walk** tries the install here, and goes on without it when that fails.

So a Windows lead whose lockfile supports only Linux and macOS runs `colony host` on a Mac or Linux computer once, then batches as usual. Run `colony batch --on <that computer> --name <n> --card …` when you know it in advance. Otherwise the batch finds it after the first install fails.

### A helper on a platform the lockfile leaves out

A helper whose system the lockfile leaves out can't pass `colony fast-check`, so its done line says `not run` or `failed`, and the batch would refuse its card. To clear the card, its lead, or another of the person's sessions on the computer that runs the batch, runs `colony fast-check` on a clean checkout of the card's branch at the commit the helper pushed.

Before it refuses a card, the batch reads this computer's check ledger. When the newest fast check there for the commit the batch would merge passed, with no change past that commit, the card goes in. The batch then prints a line that names the commit and this computer, such as `a fast check passed at its commit 1a2b3c4d5e on Macs-Laptop, so it goes in`.

These clear nothing:
- a pass at another commit, such as one from before the helper's last push;
- a newest run at the commit that failed;
- a run on another computer, since each computer keeps its own ledger.

## CI on any commit

```sh
colony ci [<ref>]
```

It works with any CI. Colony reads the code host's checks on the commit, which every CI reports, and names no workflow.

1. **It skips what already ran.** When CI already passed on the commit, it says so and stops. When checks already run there, it watches them instead of starting new ones. `--again` starts it anyway.
2. **It starts CI.** `[ci] start` is the command that starts your CI, with `{sha}`, `{short}`, `{branch}` and `{repo}` filled in, such as `gh workflow run ci.yml --ref {branch}`. Without it, Colony pushes the commit to a branch of its own, `[ci] branch` (`colony-ci/<short sha>`), which starts any CI that runs on a push, unless a branch on origin already holds the commit. It deletes that branch once CI ends.
3. **It cancels what the commit made pointless.** Runs on older commits of the same branch, ones the commit builds on, are cancelled through `gh run cancel`. Runs on other commits are left alone. `[ci] cancel_superseded = false` turns this off.
4. **It watches live.** Every `[ci] poll_seconds`, it reads the commit's check runs and statuses, prints each check as it ends, and prints the first failure at once. `--until-failure` returns there. It stops watching after `[ci] wait_minutes`, and says how to start CI when no check shows within `[ci] start_minutes`.
5. **It posts the result where the team sees it.** On the commit's open pull request, else on the commit itself, or on a card with `--issue <n>`: the result, a table of every check with its link, and the first failure. `--no-post` or `[ci] post = false` posts nothing.

It keeps the result in the ledger, so `colony check status` shows CI on the checkout's commit beside its own checks.

## Exit codes

| Code | `colony fast-check`, `colony check run`, `colony check watch`, `colony ci` |
| --- | --- |
| 0 | Passed, or reused a pass |
| 1 | Failed, or failing at its first failure with `--until-failure` |
| 2 | Not run: the change touches no check area, such as a docs-only change, or the output only says NOT RUN |
| 3 | Still running in the background past its budget |
