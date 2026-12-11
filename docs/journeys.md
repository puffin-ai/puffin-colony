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
| `branches` | The steps this one can lead to, by id. The order a walk meets a journey's steps follows them, from its first step. |
| `uses` | The shared steps this one shows inside it, by id, so a change to a shared step marks this one changed too. |
| `route` | The address the step's screen opens at. |
| `start_as` | The persona whose saved progress stands at this step. |
| `files` | The source files that draw the step, as globs. |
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
- a check's `by` whose file no `[journeys.runners]` glob matches.

A good map ends on `journeys check: <n> journey(s) and <n> step(s) under journeys/ clean`. A repo with no map folder passes with `no map`.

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

A step counts as changed by a branch when the branch changes a file its `files` globs match, or when it `uses` a step that changed, through any number of `uses`. A change to `settings.appearance` so changes `onboarding.appearance`, which shows it.

- `colony card new` refuses a step id the map lacks, and names the closest ids. A card with no `Steps:` line gets a note naming the steps whose `files` its `Folders:` and `Files:` lines draw, with the line to add.
- `colony take` checks the ids again, because the map can change between the card's writing and its take.
- `colony fast-check`, on a builder's `<helper>/<n>` branch, reads card `n` and fails before any test runs when the branch changes a step the card's line does not name. It names each step and why it changed, and prints the `Steps:` line to put on the card. A card that does not read leaves the line unchecked, with a note.

A card that adds a screen adds its step to the map in the same branch, and names the new id on its `Steps:` line.

## Settings

`[journeys]` in `.colony/colony.toml`:

| Key | Default | What it does |
| --- | --- | --- |
| `dir` | `"journeys"` | The map's folder, from the repo's top. |
| `routes` | none | A command that prints the app's routes, one per line, which the route drift check reads. |
| `sign_in` | none | A link pattern with `{persona}` and `{route}`, which turns a step's persona and route into one sign-in link. |
| `runners` | none | A table of test path glob to the command that runs one test, with `{path}` and `{name}`. Every test a `by` names must match one glob. |

```toml
[journeys]
dir = "knowledge/wiki/journeys"
routes = "python3 tools/list_routes.py"
sign_in = "http://localhost:3000/as/{persona}?to={route}"

[journeys.runners]
"apps/web/**/*.test.tsx" = "npx vitest run {path} -t {name}"
"apps/backend/**/test_*.py" = "uv run pytest {path} -k {name}"
```

A glob's `**/` also matches no folder at all, so `apps/web/**/*.test.tsx` matches `apps/web/a.test.tsx`. The first glob that matches a path gives its command.
