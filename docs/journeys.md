# Journeys

A journey map is one text map of the paths a project's users walk, kept beside the code. Each step says what the user does and sees, where it leads, and which checks prove it. `colony journeys check` reads the map and checks that it holds together.

## The map

The map is a folder of Markdown pages, `journeys/` at the repo's top unless `[journeys] dir` names another. Every page under it, in any subfolder, is read. A page holds one or more fenced ```` ```toml ```` blocks, and each block with a `[[steps]]` table is one journey. The rest of the page is free text for people to read on GitHub. A TOML block holding no `[[steps]]` is left alone.

One journey is the trunk, the path from sign-up to the first thing a user gets done. Each other journey is a branch, which leaves the map at one step and comes back at another:

```toml
journey = "berkeley-student"
leaves_at = "onboarding.modules"   # a branch only
returns_to = "onboarding.week"     # a branch only
gate = "warn"                      # optional; a journey gates a release by default

[[steps]]
id = "student.berkeley.sources"
name = "Sources step"
status = "built"
user_does = "Reads the school card and presses Connect UC Berkeley, or Skip"
screen_shows = "Bring UC Berkeley into your week"
branches = ["student.berkeley.calnet-sign-in", "student.berkeley.calendar"]
uses = []
route = "/student"
start_as = "maya-at-sources"
files = ["apps/web/src/features/student/_components/setup/sources-step.tsx"]
shot = false

[[steps.checks]]
says = "The card's title reads Bring UC Berkeley into your week"
runs_as = "maya"
by = "apps/web/src/features/student/_components/setup/sources-step.test.tsx::shows the title"
```

### A journey's fields

| Field | What it holds |
| --- | --- |
| `journey` | The journey's name, unique across the map. Required. |
| `leaves_at` | A branch only: the step of another journey it leaves from. |
| `returns_to` | A branch only: the step it comes back to. |
| `gate` | `block`, the default, or `warn`. A `warn` journey's steps warn instead of stopping a release. |

### A step's fields

| Field | What it holds |
| --- | --- |
| `id` | The step's stable name, `<area>.<step>`, unique across the map. Required. It never changes once a card or a check names it. |
| `name` | The step's name on screen. |
| `status` | `built`, the default, `planned` or `retired`. A step the app drops is marked `retired` and keeps its id, and no new step may take that id. |
| `user_does` | What the user does, in one sentence. |
| `screen_shows` | What the screen shows, in the app's own words. |
| `branches` | The steps this one can lead to, by id. They set the order a walk meets a journey's steps: from its first step, each step comes after every step that leads to it, so a fallback such as Skip comes after the main path that also leads there. An edge back to a step already passed, such as Back, orders nothing. |
| `uses` | The shared steps this one shows inside it, by id, so a change to a shared step marks this one changed too. |
| `route` | The address the step's screen opens at. |
| `start_as` | The persona whose saved progress stands at this step. |
| `files` | The source files that draw the step, as globs. Colony also counts the test file of each of its checks, so editing a test marks the step changed and its old runs stale, and the files its checks' runs executed (see [What a run records](#what-a-run-records)), so `files` can stay short. |
| `shot` | `true` asks for a screenshot of the step. Default `false`. |

### A check's fields

Each `[[steps.checks]]` table under a step is one check the user sees.

| Field | What it holds |
| --- | --- |
| `says` | What the user sees when the check passes. Required. |
| `runs_as` | The persona it runs as. |
| `by` | What proves it: a test, as `path::test name` from the repo's top; `walk` for a persona walk; or `look` for the person's own look. Empty until a test names it. |

## `colony journeys check`

The check reads every journey and fails, naming the file, the line and the step, on:

- a TOML block that does not read, a field a journey, step or check lacks, or a value of the wrong kind;
- a duplicate journey name or step id;
- a `branches`, `uses`, `leaves_at` or `returns_to` id the map lacks;
- a new step reusing a retired step's id;
- a check's `by` whose path is no file;
- a check's `by` whose test name its file does not hold as plain text. Some runners pass a name no test bears, such as `node --test --test-name-pattern`, which counts the file itself as one passing test, so a renamed or misspelled test would keep its step green;
- a check's `by` whose file no `[journeys.runners]` glob matches.

A good map ends on `journeys check: <n> journey(s) and <n> step(s) under journeys/ clean`. A repo with no map folder passes with `no map`.

Before that line the check prints how much of the product source the steps cover, which never fails it: `journeys check: the steps cover 412 of 3508 product source files (11.7%); 9 built step(s) have declared inputs only`. A file counts as covered when a step that is not retired covers it: its `files` match it, it is a check's test file, or a run of its checks executed it.

### What counts as product source

Product source is the code a step should cover, and the code a run can record: files git tracks ending in `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`, `.mts` or `.cts`. With `[checks] areas` set, only files inside an area's folders count. Never counted:

- a docs folder of `[cycle] docs`;
- a `[project] generated` glob;
- the map's own folder, `[journeys] dir`;
- a test: a file a `[journeys.runners]` glob matches, a name such as `test_*.py`, `*_test.py`, `conftest.py`, `*.test.*` or `*.spec.*`, or a file inside a `tests`, `test`, `__tests__` or `e2e` folder.

### Changes no step covers

A changed product source file that no step covers never passes in silence. `colony fast-check` prints `note: no Journey step covers: <files>` first, `colony journeys run --changed <ref>` prints `journeys run: no Journey step covers: <files>`, and each `colony batch` round that runs journey checks prints the same, each naming the first ten files. It is a note, never a fail: the fix is a step whose checks run that code, or a `files` glob that names it.

### How well selection by changed files does

`--changed` and the batch's checks pick checks by the files a change touches, which can miss a failure. Each `colony journeys run --all` measures it against the last full run on a clean checkout: it works out which checks `--changed <that commit>` would have run, with the map as it stood before this run, and records, beside its own results, each failing check that selection would have missed and each check it would have run that passed. `colony journeys check` sums the newest 20 such runs: `journeys check: across 4 full run(s), selecting checks by changed files missed 1 of 3 failing check(s) (last: web/a.test.ts::signs up) and would have run 12 check(s) needlessly`. The measure is kept in `journeys/selection.json` and changes no result.

### Route drift

With `[journeys] routes` set, the check runs that command from the repo's top and reads one route per line. It fails on:

- a route the command prints that no step's `route` covers and no `unmapped` entry names, which it prints as `journeys/: <route>: the app has this route and no step's route covers it`;
- a built step's `route` that no printed route covers, named by its file, line and step. A planned step's route may not exist yet and a retired step's is gone, so neither is held to the list, though a planned step's route still covers a printed one.

Two routes cover each other when they match segment by segment, with the query and fragment left off. A `[name]` segment on either side matches any one segment, `[...name]` matches one or more, and `[[...name]]` matches none or more. So `/as/[name]` covers a step's `/as/maya`, and `/student` covers `/student?view=setup`.

A route no user path needs, such as a page only developers open, goes on an `unmapped` list with its reason. The list can sit in any ```toml block of a map page, a journey's own or a block of its own:

```toml
unmapped = [
  { route = "/dev/flags", why = "a developer page" },
]
```

Each entry needs a `route` and its `why`. A command that fails or runs past 120 seconds stops the check with its exit code and the end of its output. Without `[journeys] routes` the check skips route drift and says so once.

## How cards name steps

A card names the steps it changes on a `Steps:` line in its body, beside its `Folders:` line, such as `Steps: student.berkeley.sources, student.berkeley.calnet-sign-in`. A card that changes no step writes `Steps: none`. All of this needs `[journeys] dir` set in `.colony/colony.toml` and a map in that folder; a project without them sees no change. A card whose `Repo:` line names another repo names that repo's steps, so it goes unchecked here.

A step counts as changed by a branch when the branch changes one of its inputs: a file its `files` globs match, its checks' test files, or a file its checks' runs executed. It also counts when it `uses` a step that changed, through any number of `uses`. A change to `settings.appearance` so changes `onboarding.appearance`, which shows it.

- `colony card new` refuses a step id the map lacks, and names the closest ids. A card with no `Steps:` line gets a note naming the steps whose `files` its `Folders:` and `Files:` lines draw, with the line to add.
- `colony take` checks the ids again, because the map can change between the card's writing and its take.
- `colony fast-check`, on a builder's `<helper>/<n>` branch, reads card `n` and prints a note when the branch changes a step the card's line does not name. It names each step and why it changed, and prints the `Steps:` line to put on the card, then goes on: the note never fails the check. A changed journey test file draws no step here, since one test may check several steps. A card that does not read leaves the line unchecked, with a note.

A card that adds a screen adds its step to the map in the same branch, and names the new id on its `Steps:` line.

## Running the checks

`colony journeys run` runs the `by` tests of chosen built steps through `[journeys.runners]`, from the repo's top:

- `--steps a.b, c.d` runs those steps' checks;
- `--changed <ref>` runs the checks of the steps changed since the ref, its commits and the uncommitted files, and of each step that `uses` one;
- `--all` runs every built step's checks.

Each `by` test's file picks its runner, the first glob that matches. Colony fills the runner's `{path}` and `{name}` in, each quoted as one word for the shell that runs it, so `-t {name}` takes a test name with spaces, commas and quotes whole. A runner with `{name}` runs one test per command. A runner without it runs a test file once for every check that names a test in that file. Either way a check's result is its own test's, as the runner reported it, never the command's exit alone: Colony reads TAP lines (`ok 1 - shows the title`, as Node's test runner prints them), the marks of Node's spec reporter, of Vitest's and Jest's verbose reporters and of Playwright's list reporter (`✔ shows the title`), and, for pytest, the JUnit file it has pytest write through `PYTEST_ADDOPTS`. A test reported skipped or todo, or a check whose test the output names nowhere while the command passed, such as a `--test-name-pattern` no test matches, is recorded as `blocked` with why, since the test never ran; a runner that prints no per-test results needs a reporter that does, such as `--reporter=verbose` for Vitest. A `walk` or `look` check runs no command here. A check whose test file is missing, or that no runner matches, runs no command: it is recorded as `blocked`, and the run prints what is missing, such as `journeys run: blocked web/a.test.tsx::signs up (not run: the test file web/a.test.tsx is missing)`. A check whose test file does not hold its test name, as `colony journeys check` fails it, runs no command either: it is recorded as failed, so its step is failing.

Colony records each check's result, pass, fail or blocked, with its level of proof (see [A step's state](#a-steps-state)), the commit, the git tree of the files as they were, uncommitted changes included, whether there were uncommitted changes, and the time, in `journeys/runs.json` beside the checks ledger under `~/.colony/<project>/`. It keeps the last 10 runs of each check, and each command's last output in `journeys/logs/`. Each run also names its inputs: `inputs`, the list of files its steps' `files` match, its test file and the files it executed, and `inputs_tree`, a digest of each one's path and content as the commit held them.

### Evidence every computer reads

After each run Colony also writes this computer's counted runs, those on a committed, clean tree, to a ref of its own on origin, `refs/colony/journeys/<writer>`: one commit of `runs.json` and, under `files/`, the file lists its runs name. The writer id is the computer's name and a random part, made once per project and kept in `journeys/writer.txt`, since two computers can share a name. A run's log stays on the computer that ran it. Each writer writes only its own ref, so two computers writing at once never conflict, and nothing lands on a branch or in a pull request. A push replaces the ref only while origin still holds the commit this writer pushed last: a ref holding runs this computer did not write, such as one a copied Colony folder writes under the same id, is never overwritten, and the run says so. `[journeys] share = false` keeps the evidence on this computer: nothing is pushed, and other computers' refs are still read. Sharing is on by default, as Colony already pushes its batch branches, reports and screenshots to the same origin. `colony journeys show`, `colony journeys run` and `colony release` first fetch every computer's ref and read the other computers' runs beside this computer's own, so a fresh clone, another computer or CI sees the same states.

A ref under `refs/colony/` is the shared copy rather than a tracked file, because a run that writes a tracked file leaves the checkout dirty, so its own runs would count for nothing, and two computers committing one file would conflict in every merge. `colony freeze` keeps its holds the same way, in `refs/colony/holds`.

When origin refuses the push, as a code host's rule over `refs/colony/*` does, the run says so once, `journeys run: origin refused the shared copy of the evidence, so only this computer reads these runs: <origin's reason>`, and the runs stay in `runs.json` on this computer as before. A checkout without origin keeps the ref locally. A run from before Colony 0.20 reads as it always did.

A person without Colony reads the evidence with git:

```sh
git fetch origin 'refs/colony/journeys/*:refs/colony/journeys/*'
git show refs/colony/journeys/<computer>:runs.json
git show refs/colony/journeys/<computer>:files/<inputs>.txt   # the files a run was proven on
git diff --quiet <commit> HEAD -- $(git show refs/colony/journeys/<computer>:files/<inputs>.txt) && echo unchanged
```

The last line tells whether anything the run depended on changed since its commit. The run ends on `journeys run: <n> check(s) of <n> step(s) passed`, or names the count that failed or was blocked and exits 1.

### What a run records

Each runner command runs with two additions to its environment, so it records the files it executed without any package in Colony or in the project:

- `NODE_V8_COVERAGE` points at a folder of the run's own, and every Node process the command starts, test runner workers included, writes there the scripts it loaded.
- `PYTHONPATH` starts with a folder holding Colony's small file tracer as `sitecustomize.py`. Each Python process notes the file of each piece of code that starts running, once each, through `sys.monitoring` on Python 3.12 and later, or `sys.setprofile` before, and writes its list at exit and at most once a second while new files start, so a server the run stops still leaves most of its list. A `sitecustomize.py` the project already has still runs after it. A process started with `python -I` or `-S` reads no `PYTHONPATH` and records nothing. Timed on this computer, the tracer's cost stayed inside the noise of nine runs each way (about 5% either side), since each piece of code reports once and is then left alone.

Only files git tracks in the checkout count, so dependencies, build output and other ignored folders drop out, and so do `[project] generated` globs. Colony keeps each run's list once, under its digest, in `journeys/files/`, and the run names it. A step's inputs are its `files`, its checks' test files, and the files of the newest counted run of each check that recorded any. A step whose runs recorded nothing, such as one proven only by a walk or a look, or one whose runner checks a stack started apart from it, keeps its `files` alone, and `colony journeys show` marks it `declared inputs only`, so the thin parts of the map show.

The checks also run at three other times:

- A builder's `colony fast-check` runs the checks of the steps its card's `Steps:` line names, after the note on the line itself and before the tests near the change, and fails on a failed or blocked one.
- A lead's `colony batch` runs, in each round whose checks pass, the checks of every step its cards name, in the batch's worktree. A failed one is a check finding for the round's fixers.
- `colony release` runs the checks of the steps changed since the release branch, and of each step that uses one, before it opens the release pull request, and the whole tree once before production. See [The release gate](#the-release-gate).

## A step's state

`colony journeys show` prints each journey's steps, in the order a walk meets them, with their state, the short commit and date of the newest run that is evidence for that state, and their count of checks. A step's state comes from the runs of its test checks. Only a run on a committed, clean tree counts as evidence: a run on uncommitted changes is recorded and never counted, and the run says so. Changes inside a batch's own reports folder do not count as uncommitted. A run counts for the step only when it ran on the commit being judged (the checkout's HEAD, or the release's head), or on an ancestor of it with none of the step's files, its checks' test files, the files its runs executed, or those of a step it uses, changed since. A run on a later commit, on another branch not merged in, or on a commit this clone lacks never counts, whatever it says, on this computer's runs and on the runs shared from other computers alike. The other rows read only the runs that count:

| State | When |
| --- | --- |
| `planned` | The step's `status` is `planned`. |
| `never observed` | A check has no `by` yet, the step has no test check, or a test check has never run on a committed, clean tree. |
| `stale` | A test check has run, but no run counts here: each is from before the step last changed, or from another branch. `colony journeys run --steps <id>` runs it on this commit. |
| `blocked` | A test check's last counted run could not run: its test file is missing, no runner matches it, or the runner reported its test skipped, todo or not at all. |
| `failing` | A test check's last counted run failed, even when it passed before on the same code; the reason then says intermittent. |
| `intermittent` | A test check's last counted run passed, after it failed on the same code, one tree, within its last 10 runs. |
| `verified` | Every test check's last counted run passed. |

The first row that applies gives the state, and the map draws each state in its own colour. A `walk` or a `look` never verifies a step, because only the tests prove it works. A retired step is left out.

Beside the state, `colony journeys show` and the dashboard's step panel say what level of proof stands behind it, from each test check's newest counted run, such as `verified …, 1 check(s), proof: unit or render test`. So a render test handed a finished draft never reads as a run through the real app. There are four levels:

| Level | What it is |
| --- | --- |
| unit or render test | A test that runs the code in its own process, any test not named below. |
| browser run on a local stack | A test in an `e2e` folder, or one whose runner names `playwright`, `cypress`, `selenium` or `webdriver`. |
| agent's walk | A persona walk by the batch's walker. |
| person's look | The person's own look, `colony walked`. |

Each run records its level when it runs. A run from before Colony recorded levels reads its level from its test's path.

## The release gate

Every built step is a gate step, unless its journey says `gate = "warn"`. A planned step never gates, and a retired one is left out.

Before `colony release` opens the release pull request, it puts Colony's merge worktree at the release's head and runs the checks of the built steps changed since the release branch, and of each step that uses one, as `colony journeys run --changed` does. With `[project] install` set, it installs there first. Every other step keeps the state of its last runs. Then:

- A failing, blocked, stale or never observed gate step stops the release before anything freezes, and the error names each one with why, such as `a.sign-up is failing: web/a.test.tsx::signs up failed`.
- An intermittent gate step, one whose latest counted run passed after a failure on the same code, does not stop it, and the description names it, since its card must be open. When the latest counted run failed, the step is failing and stops the release, whatever passed before.
- A step of a `warn` journey that is not verified does not stop it either, and the description names it.

The release's description has a **Journeys gate** section. It lists each built step with its state, the short commit of the run that earned it, and why it is not verified, with `(warn)` on a `warn` journey's step. `colony release --refresh` rewrites the list.

The whole tree runs once before production: every gate step's checks at the release's head. Its count reads the same runs as the states: on a clean tree, at the head itself. `colony release --full-tree` runs it before the release opens, which also clears a step that is stale or never observed only because its checks have not run. On an open release, `colony release --refresh` runs it by itself when it has not run at the release's head yet, and `--full-tree` runs it again. The section says the full tree's result and when it ran, or that it has not run yet. A partial release, `--only` or `--lead`, gates the branch it cuts, and a stopped one deletes that branch again.

## Walks and looks

With a map, a batch's walker walks only the journey paths through the steps the batch changes: the steps its cards' `Steps:` lines name, and each step that uses one. Steps a walk meets one after another along a journey make one path. The walker starts each path signed in as the `start_as` persona of the step before the path's first step, through `[journeys] sign_in` filled with that persona and that step's `route`, so its saved progress already stands there. Each is encoded as one part of the link, so a route's own query, such as `/student?view=setup&step=sources`, stays inside it. The step before a branch's first step is the step it leaves at. For a change to `student.berkeley.calendar`, which follows `student.berkeley.sources`, whose `start_as` is `maya-at-sources`, the walker opens `http://127.0.0.1:4199/as/maya-at-sources?to=/student` and walks on from there. When that step has no `start_as`, or the path starts a journey, the prompt names the path as walked from the journey's start, which for a branch is the trunk's first step.

After its report's first line, the walker writes one line per step it walked, `step <id>: pass` or `step <id>: fail — what happened — screenshot path — likely file`, and Colony records each as the step's last walk. `colony walked <batch> pass` or `fail` records the person's answer as the last look of each step the batch changed. Each keeps its date and its batch in `journeys/walks.json`, beside the check runs, and `colony journeys show` prints them after a step's checks, as `last walk pass on 2026-12-11, last look pass on 2026-12-11`.

For each walked step with `shot = true`, the walker's prompt also asks for four screenshots: at 1280 by 800 and at 390 by 844, each in light and in dark. The walker saves them on the computer that walks, under `~/.colony/<project>/checks/journeys/shots/<step id>/`, never in the repo, named by the short commit walked, the size and the theme, such as `0123abcd9-phone-dark.png`. After each walk, Colony keeps the screenshots of each changed step's newest 5 commits and deletes older ones, but leaves a file of any other name. The dashboard's step panel shows them, the newest first. A screenshot never gates, because picture checks break on fonts and machines.

A batch whose cards name no built step, or a project without a map, walks the screens its changed files feed, as before. A walk or a look never verifies a step, because only the tests prove it works.

## The dashboard's Journeys view

`colony dashboard` shows the map as a canvas when `[journeys] dir` is set and holds a map, below What you asked for. Each journey is a tree: the trunk's steps run down the middle in the order a walk meets them, and each branch sits beside the trunk step it leaves at, on the right and the left in turn, and joins the trunk again at the step it returns to. A branch whose step is on no trunk follows the trunks. The page's own script draws it in plain SVG, with no library.

Each step shows its name and the colour of its state from the table above, and a legend says each colour in words. Step ids show only in a step's panel. A count of the steps by state heads the view.

- Drag pans the canvas, and the wheel, a pinch and the − and + buttons zoom it. Fit shows the whole tree with every step's name whole, at desktop and phone width. The control where a branch leaves its step closes and opens that branch.
- A click or a tap on a step, on its circle or its name, or Enter on a focused step, opens its panel at the right, a bottom sheet on a phone: its state with the level of proof behind it, such as `Verified by unit or render test`, and `Declared inputs only` when no run recorded what it executes; what the user does and what the screen shows; then three sections, each under its own heading. Verification lists the step's tests, each passed, failed or blocked with its last run and its level of proof. Validation lists its persona walks and the person's looks, each with its result. Cards lists the open cards whose `Steps:` line names the step, as links. A section with nothing in it says so in one line, such as "No open card names this step.", and never disappears. After them come its last check, walk and look, blank until Colony records them; and its kept screenshots, read only from that step's shots folder at `/journeys/shot?step=<id>&name=<file>`.
- The panel's Open in Colony Local opens `[journeys] sign_in` in a new tab, with `{persona}` filled by the step's `start_as` and `{route}` by its `route`, each URL-encoded, as the walker's links are. A check's `runs_as` never fills it, since it can name no persona whose saved progress stands at the step, such as `a fresh address`. A step with no `sign_in`, no `start_as` or no route shows why instead of a link, such as "no persona stands at this step".
- When the newest run of one of a step's checks failed, its panel links the output at `/journeys/output?step=<id>` on the dashboard's own address, as plain text: the check, its commit and time, then the end of the log Colony kept, read only from Colony's runs folder.
- Walk mode shows one journey as slides, a trunk alone or a trunk through one of its branches, with the step's newest screenshot, its name and its state's colour. Next, Back and the arrow keys move through it, and Escape closes it.
- The map draws only where a branch leaves its trunk step and returns. A map's `branches` list names no reason a step skips ahead, so the view draws no skip links.

The view reads the map and Colony's own run records, and makes no model call.

## Settings

`[journeys]` in `.colony/colony.toml`:

| Key | Default | What it does |
| --- | --- | --- |
| `dir` | `"journeys"` | The map's folder, from the repo's top. |
| `routes` | none | A command that prints the app's routes, one per line, which the route drift check reads. |
| `sign_in` | none | A link pattern with `{persona}` and `{route}`, which turns a step's persona and route into one sign-in link. It must use the app's own host, as the sign-in host check below says. |
| `app` | none | The app's local address, such as `http://127.0.0.1:4160`. Colony refuses a `sign_in` on another host. |
| `runners` | none | A table of test path glob to the command that runs one test, with `{path}` and `{name}`. Every test a `by` names must match one glob. |
| `share` | `true` | Push this computer's counted runs to its own ref on origin after each run. `false` keeps them on this computer. |

The sign-in link must use the app's own host. The persona page sets the session cookie on the host the link opens, and a browser sends a cookie only to that host, whatever its port. `localhost` and `127.0.0.1` count as two hosts. A link on `localhost` that redirects to an app on `127.0.0.1` lands signed out, on the app's sign-in screen instead of the step. Colony checks this in two places:

- Reading `[journeys]` refuses a `sign_in` whose host differs from `app`'s, with a line naming both hosts.
- `colony journeys check` opens `sign_in` as the map's first `start_as` persona without following the redirect. It fails when the persona page sends the browser to another host, and names both hosts. When the page doesn't answer, the check prints that it skipped this look and goes on.

```toml
[journeys]
dir = "knowledge/wiki/journeys"
routes = "python3 tools/list_routes.py"
sign_in = "http://localhost:3000/as/{persona}?to={route}"
app = "http://localhost:3000"

[journeys.runners]
"apps/web/**/*.test.tsx" = "npx vitest run {path} -t {name} --reporter=verbose"
"apps/backend/**/test_*.py" = "uv run pytest {path} -k {name}"
```

A glob's `**/` also matches no folder at all, so `apps/web/**/*.test.tsx` matches `apps/web/a.test.tsx`. The first glob that matches a path gives its command.
