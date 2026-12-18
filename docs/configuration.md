# Configuration

Colony keeps its settings in `.colony/colony.toml` at the root of your repo. Setup writes it from [`colony/colony.toml.example`](../colony/colony.toml.example) and fills in every value, so you rarely edit it by hand. When you do, commit the change like any other file: every machine reads the same settings.

Each mode has its defaults in the package, in `colony/modes/<mode>.toml`. Colony reads the mode's file first, then `.colony/colony.toml`, and any key in your file overrides the default. See [modes.md](modes.md#the-defaults-files). A setting only you want on this computer goes in `.colony/colony.local.toml`, which git never tracks: see [Layers](#layers).

Paths may start with `~`. Every command checks the required keys when it starts, and names the missing one in a single line, such as `colony.toml: [project] needs 'checks'`. Every table below `[budget]` is optional, and each of its keys has a default.

## `[project]`

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `mode` | no | `"hack"` | The mode: `"hack"`, `"solo"` or `"startup"`. Setup asks it first. It picks the defaults file, and what runs: see [modes.md](modes.md). Without it, `startup`. |
| `name` | yes | `"myapp"` | A short name. It starts session titles (`myapp-lead`), branch names (`myapp/batch-2026-11-05`), worktree names, and the board's title. |
| `repo` | yes | `"owner/myapp"` | The GitHub repo, as `owner/name`. Cards, lines and PRs live here, and the board belongs to its owner. |
| `base` | yes | `"main"` | The branch PRs go to. Colony never pushes to it, except `colony merge` in Hack with `[gate] merge_after_fast_check = true`. |
| `preset` | no | `"lean"` | The rules setup copied: `lean`, `puffin` or `own`. A record for you; the commands don't read it. |
| `max_builders` | no | `4` | How many builders the lead opens on this machine. More join from other computers with `colony join`. |
| `worktrees` | no | `".worktrees"` | Where builders, batches, fixers, the merge and the retro make every worktree. Default: `.worktrees`, inside the repo. A relative path starts from the repo's main checkout, so a command run in a worktree never nests one inside it, and a folder inside the repo is kept out of `git status` by a line in the clone's own `.git/info/exclude`, which nothing commits. A folder outside the repo still works, and the lead hears once a day that worktrees belong inside it. See [folders.md](folders.md#worktrees). |
| `fast_check` | no | `"npm test"` | A builder's quick check after each change. Setup writes it into the playbook. |
| `checks` | yes | `"python3 tools/checks.py {areas}"` | The full check a batch runs. It runs through your shell, so `&&` works. Setup adds `&& colony suppressions` to it. With `[checks] areas`, `{areas}` takes the names of the areas a round runs. |
| `backend_paths` | no | `["api/", "server/"]` | Path prefixes whose change is never TINY. |
| `generated` | no | `["src/generated/*"]` | Globs for files a build writes. When a merge conflicts only in these, Colony takes the card's side and runs `regen`. Their lines don't count toward a tier. |
| `regen` | no | `"npm run codegen"` | The command that rebuilds the generated files. In `colony batch`, before regen runs, `install` runs once in the batch's worktree. Then each package folder regen runs in gets `npm ci`, or `npm install` without a package-lock.json, when it has a package.json and no node_modules. Colony reads those folders from the regen command itself: each folder it `cd`s into, and the folder of each file it names, such as `tools/api-generator` for `node tools/api-generator/generate.mjs`. |
| `check_env_file` | no | `"~/.config/myapp/check.env"` | A local file of `KEY=VALUE` lines added to the checks' environment. A relative path starts at the checkout the command runs in, and when the file isn't there, at the repo's main checkout, so a helper's worktree and the merge worktree use the main checkout's `.env.local`. Keep it out of git. Colony never prints its values. When it names a database on another computer, such as a hosted Postgres, `colony merge` and `colony batch` print a note once a day with the host alone: every check run writes to that database, and a shared one slows as runs pile up. |
| `check_env_areas` | no | `["backend"]` | The `[checks] areas` whose checks need `check_env_file`, such as the ones that reach the test database. A host without the file runs another computer's batch check when none of its areas is listed, and declines one that has a listed area, or names no area, since that command runs them all. Empty, the default, every check needs the file, as before. `colony batch` refuses a name `[checks] areas` doesn't hold. |
| `deploy_environment` | no | `"Production"` | The GitHub deployment environment that is the live app, which hosts such as Vercel and Netlify record. `colony who` and `colony status` print its newest successful deploy and what landed on the base since. Default: `Production`. A hack config from before this key names it under `[hack]`, which still counts. |
| `install` | no | `"npm ci"` | Runs in each new worktree: the batch's, the walker's and each fixer's. A host runs it before each check it takes. With `colony batch --on <host>`, it runs on that host alone, besides regen's and the walk's. When it fails here because the lockfile leaves this platform out, the batch moves to a live host on a system that fits, or names those hosts ([checks.md](checks.md#a-lead-on-a-platform-the-lockfile-leaves-out)). |
| `trailer` | no | `"Assisted-by: claude-code:claude-opus-5-5"` | The line every batch, fixer and retro commit ends with. Default: `Assisted-by: claude-code:<the fixer's model>`. |

`check_env_file` accepts `export KEY=VALUE`, skips `#` lines, and strips quotes around a value.

### Each repo's state folder

Colony keeps each repo's state on this computer in `~/.colony/<name>/`, such as the sessions' read times, heartbeats, plans, handovers and check runs. Two repos can share a `name`, such as two that took setup's default, or a fork and its upstream, so each state folder records its repo in `repo.json`. The first repo of a name keeps `~/.colony/<name>/`. Another repo of that name gets `~/.colony/<name>@<owner>-<repo>/`, so neither reads the other's state. The first command in a repo says in one line which folder it took and why.

A folder an older Colony made records no repo. A repo claims it, with no step for you, when its saved lines name that repo more often than any other, so its state keeps working. When they name another repo as often, the repo starts in a fresh `<name>@<owner>-<repo>` folder instead.

Colony saves an issue number with its repo, such as the coordination issue's, and uses a saved number only for that repo. A number saved for another repo, or by an older Colony with no repo, is never used to post or edit. Colony finds the issue again by its title in this repo.

`check_env_file` is often a path on one computer, so each computer can set its own: put `[project] check_env_file = "<path>"` in `.colony/colony.local.toml`, which counts over the team's value and which git never tracks (`colony config local` makes it). When the team's file is missing on a computer that sets no value of its own, that computer's own checks, such as `colony fast-check`, `colony merge` and a batch's rounds, run without it. Colony prints one note naming the setting and the local file. A value in `colony.local.toml` that names a missing file still stops with an error, since that is a typo on this computer. A host never runs another computer's batch checks that need the file without it: it answers "can't run here", naming the area that needs it, and the batch moves on to a computer that has it, because the file can carry the private test database settings. Its status says whether it has the file, so a batch doesn't ask it such a round in the first place. Which checks need it is `check_env_areas`: with `check_env_areas = ["backend"]`, a host without the file still runs a round that checks only `web`. With no `check_env_areas`, every check needs it.

## `[accounts.<name>]`

One table per Claude Code settings folder. You need at least one.

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `config_dir` | yes | `"~/.claude"` | The settings folder. `~/.claude` is Claude Code's default, and Colony leaves `CLAUDE_CONFIG_DIR` unset for it. |
| `person` | yes | `"ana"` | Whose account it is. `"any"` shares it with everyone. |
| `provider` | no | `"claude"` | The AI provider the account belongs to. `"claude"`, the default, reads its usage and sign-in from its settings folder. Any other provider uses `usage_command` and `auth_command`. |
| `usage_command` | no | `"python3 tools/usage.py"` | A command that prints the account's usage as JSON in Claude Code's shape, `{"five_hour": {"utilization": 40, "resets_at": "<ISO time>"}, "seven_day": {...}}`. It runs with the account's folder in `$COLONY_ACCOUNT_DIR`, at most once every 10 minutes. With it, any provider's account is judged for room like a Claude Code one. |
| `auth_command` | no | `"tools/signed-in.sh"` | A command that ends with 0 while the account is signed in. Its service check uses it instead of Claude Code's own sign-in check. |
| `max_busy` | no | `2` | The most helpers this account runs at once, instead of `[pool] max_busy`. |
| `api_billing` | no | `true` | Your yes to placing helpers on this account when it is billed at API prices, not a subscription seat. Without it, `colony open`, `colony join` and helper waves refuse such an account. `false` by default. See [capacity.md](capacity.md#the-account-pool). |

A folder's path belongs to one computer. Put this computer's accounts, or this computer's folder for an account the team's file names, in `.colony/colony.local.toml`: `colony accounts add <name> --dir <folder>` writes it there, and `colony accounts scan` finds signed-in folders the pool lacks. Every computer has the default folder, `~/.claude`, and it holds the login of whoever uses that computer, so each computer gives it to its own person with no hand edit. When the team's file names that folder for one person's account, such as `[accounts.ana] config_dir = "~/.claude"`, and the sign-in there shows exactly one other team person, Colony reads the config as that person's on this computer: one word of the login's name or email is the person's name or one of their code-host logins. The other person's account then counts as on another computer, and an account named after this computer's person names the default folder, added to their `[people.<person>] accounts` when that table lists accounts. No file changes, and the briefing notes it. When the sign-in shows no team person, or several, the team's mapping stands, and the briefing warns and names the command that maps this computer's folders instead. See [capacity.md](capacity.md#finding-accounts).

```toml
[accounts.ana]
config_dir = "~/.claude"
person = "ana"

[accounts.ben]
config_dir = "~/.claude"
person = "ben"
```

**How a session picks its account.** `--account <name>` names one outright. Otherwise the person is `--person`, else `$COLONY_PERSON`, else the one person the config names, else the one git's user matches, else the one the `gh` login maps to through `[people.<person>] login`. Their accounts are `[people.<person>] accounts`, in order, else every account whose person is theirs or `any`. Each account's 5-hour and weekly use, with their reset times, come from its folder's `.claude.json`. An account out of 5-hour room (95%), near it (80%) with the reset over an hour off, or out of weekly room (95%) is skipped. Of the rest, the one with the most weekly room left for each hour until its weekly reset goes first, "use it or lose it", then the one with the most 5-hour room. An account with no reading comes after those, and `last_resort` accounts only when nothing else has room. Every session prints why its account was picked. `prefer_account` and `drain` are gone; an old config that has them still loads, and they do nothing. `[pool]`, below, sets the order of use, the percentages at which a session switches, the accounts kept free, and how many helpers one account runs at once. [capacity.md](capacity.md) says more.

**How much the lead tells the person.** `[people.<person>] quiet_lead = true` makes that person's lead act on notifications silently, and write to them only to converse or when they must act; its own status lines go on the board, never in chat. `colony` prints the line when it starts a lead for that person. It is false by default, and the lead keeps the person posted on progress.

Most teams list one account per person. Spreading one person's work across several seats may conflict with [Anthropic's terms](https://www.anthropic.com/legal), so check them before you list more than one for yourself.

## `[roles]`

Each role takes a `model` and an `effort`. The first five are required. `spec` and `researcher` are optional, and need both keys when you add them.

| Role | Required | Runs as | Default effort | What it does |
| --- | --- | --- | --- | --- |
| `lead` | yes | interactive | `high` | Talks with you, picks tiers, writes cards, merges, runs the gate |
| `builder` | yes | interactive | `medium` | Builds one card at a time |
| `reviewer` | yes | headless, fresh each round | `high` | Reviews the round's diff against the rubric and rules |
| `walker` | yes | headless | `medium` | Walks the changed flows in a browser |
| `fixer` | yes | headless, one per card | `medium` | Fixes the findings routed to its card |
| `spec` | no | interactive, opened by `colony spec` | the builder's | Writes a FEATURE's requirements, design and tasks from `.colony/prompts/spec.md`. Without it, it takes the builder's settings. |
| `researcher` | no | interactive, opened by `colony research` | the builder's | Answers one outside question from `.colony/prompts/researcher.md`. Without it, it takes the builder's settings. |
| `retro` | no | headless, after a batch | the reviewer's | Turns a batch's lessons into rules and checks. Without it, `colony retro` uses the reviewer's settings. |

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `model` | yes | `"claude-opus-5-5"` | The model the role runs on |
| `effort` | yes | `"medium"` | Claude Code's effort level for the role, such as `medium` or `high` |
| `agent` | no | `"ui-check"` | For a headless role, a Claude Code subagent to run as (`claude -p --agent <name>`). The interactive roles ignore it. |
| `permission_mode` | no | `"auto"` | For the interactive roles, Claude Code's permission mode: `default`, `acceptEdits`, `plan`, `auto`, `dontAsk` or `bypassPermissions`. Default `auto`. Headless roles always run in `auto`. A lead publishes its roles' modes with its orders for helpers (`colony orders --publish`), and a session opened on a computer that sets none for its role, such as a host or a computer that ran `colony join`, starts in the mode its lead published, with the same allow list. Only a comment one of the lead's person's own logins wrote counts. |

```toml
[roles]
lead       = { model = "claude-opus-5-5", effort = "high" }
builder    = { model = "claude-opus-5-5", effort = "medium" }
reviewer   = { model = "claude-opus-5-5", effort = "high" }
walker     = { model = "claude-opus-5-5", effort = "medium", agent = "ui-check" }
fixer      = { model = "claude-opus-5-5", effort = "medium" }
spec       = { model = "claude-opus-5-5", effort = "high" }
researcher = { model = "claude-opus-5-5", effort = "high" }
```

## `[gate]`

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `rubric` | yes | `["bugs", "security and privacy", "tests", "performance", "accessibility"]` | The reviewer's checklist. Its report gives each item's open count. It is a checklist, not a score. Docstrings, comments and living-spec lines the batch made untrue are docs notes outside every count. |
| `rules` | no | `[".colony/core.md", ".colony/rules/*.md", "CLAUDE.md"]` | The files the reviewer and the retro check against. Setup lists the core, the preset's rules, and your own `CLAUDE.md` and `AGENTS.md`. |
| `fix_rounds` | no | `2` | The most fixes one finding gets. Each fixer is told the fixes before it that did not hold: what each was told, its commits and the check that still failed. A finding still open after this many fixes stops the batch, so its card goes back to its lead to decide the cause. |
| `fixes` | no | `"owner"` | Who fixes a round's findings. `"owner"`, the default: the builder that owns each card, by its branch `<builder>/<n>`, while it is live, as a `start:` line from the lead with the findings attached, so it fixes them with its whole context; a card whose builder is gone, that sends no done line in `owner_fix_minutes`, or on a public repo, gets a fixer. `"fixers"`: a fresh fixer session per card every round, as Colony did before. |
| `owner_fix_minutes` | no | `45` | How long a round waits for a card's builder to post its new done line, naming the round's request id, with a new commit on its branch, before a fixer takes the findings. |
| `max_rounds` | yes | `3` | The most rounds a batch runs, at most 3. When the last round passes its checks and walk with review findings open, each becomes a card and the PR opens listing them. Failing checks or a failing walk in the last round stop the batch; the person's `colony walked <batch> pass` overrides the walk. |
| `check` | no | `"full"` | What a batch round runs: `"fast"`, `[project] fast_check` for the check areas the round touches, or `"full"`, the whole `[project] checks`. Default `"fast"` in every mode: the whole suites are left to CI and to release time, and `"full"` turns them back on for this project's batches. `colony batch --full` runs the full suite for one batch. |
| `walk` | yes | `true` | Whether to walk the changed screens in a browser. Set `false` for a repo with no web UI. |
| `walk_paths` | no | `["web/", "app/"]` | The user-facing files, as path prefixes or globs. A round that changes none of them skips the walk, unless the last walk failed, and prints one line that says so and why. Empty walks every round. With the person's screen checks `once` (`colony checks`), no round walks after a walk passed; a failed walk is walked again until one passes. |
| `walk_after_minutes` | no | `30` | With the person's screen checks `here` (`colony checks`, the default), how long the person has to walk a round's changed screens before the walker does, and how long since their last prompt in a lead or orchestrator session on this computer before they count as away, when `here` follows their away mode and asks no one ([commands.md](commands.md)). With `away` the walker walks at once, and with `later` no one walks. A round that would walk first runs a guide agent: it opens the changed screen in a visible browser on this computer with `[walk] browser`, signs in with a test account the repo's walker settings or docs name, and stops on a real account's sign-in, leaving the browser there for the person. Its steps go to `guide-<round>.md` in the batch's reports. Then the round posts one `walk:` line for its lead, naming the screens and where the browser is, and the lead asks the person to try them. The person's answer, given with `colony walked <batch> pass` or `colony walked <batch> fail "<what>"`, becomes the round's walk report, and no walker runs. `colony walked <batch> walker` ends the wait at once and sends the walker, whose report is the round's, and later rounds still ask the person first. Either way the guide's stack and browser are closed. With no answer in time, the walker walks from then on, one time with the walker's `once`, the default for `here`, so no later round walks. A round that changes no screen asks no one. A guide that can't set the browser up leaves the line as it was, with no browser named. `0` walks at once, and so does a dry run or a batch with no lead. |
| `taste` | no | `".colony/taste.md"` | The project's taste rubric: a Markdown file, from the repo's top, with one item per `- ` line, or one section of a page, as `"<file>#<heading>"` ([Writing a taste rubric](#writing-a-taste-rubric)). With it, the walker takes a desktop 1280×800 and a phone 390×844 screenshot of each changed screen. It scores each one against every item and writes one line each in its walk report, as `taste: <screen> <desktop\|phone> — <item> — pass\|miss — <reason> — <screenshot> — <likely file>`. Any miss fails the walk like a blocker, even when the report says `walk: pass`. The miss goes with its screenshot to the card's fixer in the fix round. A walk that scores nothing fails too, and so does one that leaves any item unscored on either screenshot of a screen it scored. A walk the person gave with `colony walked` is their own, so no rubric applies to it. A rubric that is missing, names a heading the file doesn't have, or lists no item stops the batch. Unset, the walk runs with no taste check. |
| `taste_redesign` | no | `"docs/taste.md#The ceiling lines"` | More taste items for a redesign, read the same way as `taste`. When a card in the batch has a `Redesign:` line, the walker scores these items after the `taste` items, so one walk report scores both. A walk covers the whole batch and doesn't say which card changed which screen, so these items are scored on every changed screen of that walk, not only the redesign's own. Batches with no redesign card leave them out, but every batch reads the setting, so a wrong one stops the first batch. The batch reads each card from GitHub once to find the `Redesign:` line. A card it can't read counts as no redesign, and a line says so. It applies only while `taste` is set. Unset by default. |
| `stop_cases` | no | `{ "tools/guards/secrets.py" = ["tests/test_secrets.py"] }` | Each check, as a path, a prefix or a glob, with the tests or test ids that hold the cases it exists to stop. A batch fix that changes the check runs those tests, as they stood before the fix, through `[checks] related` against the fixed check, and merges only when they pass: a loosened pattern, list or threshold that lets a stop case through is held, and its findings stay open. The reviewer of a round that changes the check gets its stop cases to judge against. Needs `[checks] related`. Empty by default. |
| `paid_checks` | no | `"npm run eval"` | A command whose model calls cost money, such as your app's evals. A batch runs it once, in the round whose checks, review and walk pass, or in the last round when its checks pass, only while `[budget] provider_dollars` is above 0. It gets the dollars the batch has left as `COLONY_SPEND_CEILING`, must stop there, and must print `spent: $<dollars>`. The batch stops when it prints none or spends past the budget, and the PR lists what it spent. Empty by default. |
| `ui_paths` | no | `["apps/web/", "packages/ui/"]` | The folders that hold screens, as path prefixes. A card whose `Folders:` or `Files:` line names a path in one of them, or a folder that holds one, is a UI card. `colony card new` refuses one whose body has no full Experience brief ([Writing an Experience brief](#writing-an-experience-brief)). Its builder's done line needs `--shots`: one screenshot of each changed screen at desktop and phone width, in light and dark, each named by its width and theme, such as `list-phone-dark.png`. They are saved on the card's branch, `card/<n>`, as `colony image` saves a file, and they go under the line with the card's brief. A card with a `Redesign:` line is a UI card wherever its folders are. Empty by default, so only a redesign is a UI card. A done line reads its card from GitHub only while `ui_paths` is set or it carries `--shots`. So with it empty, a done line with no `--shots` goes as it always did, unchecked even on a redesign: a redesign's screenshots are checked only when its done line carries `--shots`. With it set, a done line with no `--shots` whose card GitHub doesn't return still goes, saying the UI card check didn't run, and a warning names the error; one with `--shots` is refused until the card can be read. `--shots` on a card that is no UI card is refused. |
| `redesign_directions` | no | `3` | How many directions a redesign card builds. `colony card new` adds a `Directions:` line to a card with a `Redesign:` line, which tells its builder to start from a blank page, never from the old component, and to build that many directions for the person to choose from. Its done line carries `--shots` for each direction. Default `1`. |
| `merge_after_fast_check` | no | `true` | Hack only. `true` lets `colony merge <branch>` push the base after the fast check passes on the merged result. Otherwise `colony merge` opens a PR. Setup asks, with yes as the default. |

### Writing a taste rubric

A taste rubric says how a screen should read and look, so the walker can judge what a diff can't show, such as a raw data dump or a cramped frame. Write it as a Markdown file in your repo, and name it in `[gate] taste`. Each `- ` line is one item. Colony ignores the rest of the file, so you can add headings and notes. Make each item a plain yes-or-no question that a person could answer from one screenshot, at desktop or phone width:

```markdown
# Taste

- Text speaks to the person in plain words, with no raw ids, JSON or field names.
- No text says the same thing twice on one screen.
- Each icon names its action, with no generic placeholder icon.
- No box sits inside another box for no reason.
- Nothing is cramped: content has room at phone width, and no text is cut off.
```

The rubric can also be one section of a page that holds other lists, such as a design spec in your docs. Name the section after a `#`: `taste = "<file>#<heading>"`. The heading matches without regard to case. Colony then reads the top-level list lines under that heading, `- `, `* ` or numbered `1. `, down to the next heading of the same or a higher level, and skips every other line of the page. A nested bullet, such as an example under an item, is no item, and neither is a line inside a code fence, list line or `#` line. A numbered item keeps its number, so an item that names others by number, such as "lines 1 to 13", still reads. Puffin Calendar keeps its rubric in one vault page, with the lines every screen passes under one heading and the lines a redesign also passes under another:

```toml
[gate]
taste = "knowledge/wiki/product/design-system/puffins-taste-rubric.md#The rubric"
taste_redesign = "knowledge/wiki/product/design-system/puffins-taste-rubric.md#The ceiling lines"
```

```markdown
### The rubric

Every changed screen must pass each line at desktop and at phone width.

1. **Own context.** The screen names the user's own context, such as their school, in place of a generic label.
2. **No raw data.** The screen shows no raw data, ids, codes, or zero counts that carry no meaning to the user.

### The premium bar

- the puffin mascot and the brand files
```

Here the walker scores the two numbered lines and skips the premium bar's bullet. `taste_redesign` adds the ceiling lines when a card in the batch has a `Redesign:` line.

Keep it short: the walker scores every item for every screenshot, so each item adds time to each changed screen. The walker names each item in the rubric's own words. Colony matches them without regard to case or punctuation, or to a numbered item's number, which the walker may copy or leave out, reading the item from a `taste:` line up to its `pass` or `miss` part, so an item may hold a dash of its own, such as `No raw data — show words`. An item it can't match counts as unscored, so the walk fails. The screenshots it scores are in light only, to keep the scoring short, while the walk itself still runs light and dark. The batch pushes the screenshots its `taste:` lines name, from its reports folder, to its own shots branch, `shots/<tag>/batch-<name>`, which never merges, and `colony release` sends them to you when the release pull request opens ([releases.md](releases.md#the-screens-it-ships)).

### Writing an Experience brief

A UI card's body says what the person should see and do, before its builder draws anything. Under an `Experience:` line, write one line for each of the five parts:

```markdown
Experience:
- First: the week, with today's lessons on top
- Words: "Your week", and each lesson's name
- Main action: Add a lesson
- Hidden: past weeks, behind a menu
- Layout: one column on a phone, the week beside the list at desktop width
```

- **First** is what the person sees first, the screen's focal point.
- **Words** are the words on the screen, such as its heading and buttons.
- **Main action** is the one thing the screen asks the person to do.
- **Hidden** is what stays out of sight, such as old items or rare settings.
- **Layout** is how the screen is arranged at desktop and phone width.

`colony card new` refuses a UI card with no `Experience:` line, or with a part missing or left empty, and names what it lacks. The brief ends at a blank line followed by a line that is no part of it, or at a label of another kind, one or two words and a colon at the line's start, such as `Done when:`, with or without a blank line before it. A link, or a sentence with a colon after its first few words, stays in the brief.

## `[checks]`

Optional. It lets a batch check only the areas a change touches. Without `areas`, every round runs the whole `[project] checks`.

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `areas` | no | `{ web = ["apps/web/"], backend = ["apps/backend/"] }` | Each check area and its paths, as prefixes or globs. A check runs the areas its changed paths are in. A changed path no area names runs its own tests through `related` when it is one command and a test names it; otherwise it runs every area's check, `[checks] all`, so it never goes unchecked. The area names fill `{areas}` in `[project] checks`. |
| `probes` | no | `{ backend = "python3 tools/agent_checks.py backend --can-run" }` | Each check area's probe: a command that exits 0 only on a computer where that area's checks can install. Each computer runs it in its main checkout once an hour, and a host states the result in its status. A batch round of a probed area runs only on a computer whose probe passed, or whose newest check of that area passed. A host before this release, which states no areas, is asked only when no computer states it can. With none able, the batch stops and says why. An area with no probe places by room alone. Each key must be a name in `areas`. See [checks.md](checks.md#only-where-the-round-installs). |
| `all` | no | `"all"` | What `{areas}` takes when every area runs. Empty joins every area's name. |
| `skip` | no | `["docs/", "*.md"]` | Paths whose change runs no check, such as docs. A round that changes only these skips the checks. |
| `rerun` | no | `"cd apps/backend && uv run pytest {test}"` | A failing test whose every failure reason names a timeout or a time limit runs once more by itself with this command, `{test}` its id as the output named it. It counts only when it fails again, and the round passes on its reruns only when nothing else in the output failed. Empty reruns nothing. |
| `minutes` | no | `41` | A run of every area's minutes, the yardstick for the minutes `minutes.md` says a narrowed round saved. Without it, the batch's own run of every area. |
| `scripts` | no | `["tools/agent_checks.py", "tools/docs_checks.py"]` | The check scripts whose newer copy on the base means a batch round merges the base before its checks, so a round never runs a stale copy that may refuse to run. Without it, the files of the repo that `[project] checks` and `fast_check` name, such as `tools/checks.py` in `python3 tools/checks.py {areas}`. A batch made from another start with `--from`, or a merge that conflicts, merges nothing. |

These keys make checks proportional, fast and never repeated. [checks.md](checks.md) says how each works. Every one is optional, and a config with none of them checks the way it always did.

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `scope` | no | `"related"` | What a check runs: `"related"`, the tests for the change and the guards beside the fast check; `"areas"`, the check command for the areas the change touches; or `"full"`, `[project] checks` for every area. Default: `"related"` once `related` is set, else `"areas"`. `--full` asks for the full suite. |
| `related` | no | `"uv run pytest {tests}"` | The command that runs the tests for a change. `{tests}` takes the tests found for the change and the guards, and `{files}` the changed files, for a runner that finds tests itself, such as `"npx vitest related {files} --run"`. As a table of check areas, each area gets its own command and its own paths: `{ web = { run = "npx vitest run {tests}", in = "apps/web" }, api = "uv run pytest {tests}" }`, where `in` is the folder it runs in and its paths start from. |
| `guards` | no | `["tests/test_architecture.py"]` | The guard tests, such as architecture tests, which run with every related check: paths, folders, test ids or globs. As a table of check areas, an area's guards run when the change touches that area. |
| `own` | no | `"python3 -I {test}"` | The command that runs the tests of a changed path no check area names, such as a check script under `tools/`, without changing the areas' scope. `{test}` runs it once per test file, and `{tests}` once for them all. Without it, a one-command `related` runs them; with neither, such a path runs every area's check. |
| `importers` | no | `true` | Whether a changed Python module also runs every Python test that imports it, besides the test named after it. Default `false`. |
| `tests` | no | `{ "setup.cfg" = ["tests/"] }` | Tests for files whose tests aren't named after them, as a path or glob and its tests. |
| `budgets` | no | `{ fast = 120, checks = 300, full = 0 }` | How many seconds a command follows each kind of check before it leaves it running in the background and returns: `fast` for `colony fast-check`, `checks` for `colony check run`, `full` for the full suite. 0 sends it to the background at once. Default: 300, 300 and 0. |
| `caps` | no | `{ full = 3600 }` | A run past its kind's cap, in seconds, is stopped and counts as failed; a batch round past its cap stops the batch. Every command that runs a check follows it: `fast` holds `colony fast-check`, `colony merge`'s check and a fast gate's batch round, `checks` holds `colony check run` and a batch round, and `full` the full suite. A batch's run on its start commit and its reruns stop at the round's cap too. Default: no cap. |
| `reuse` | no | `true` | Whether a pass on the same code with the same command is reused instead of run again. Default `true`. |
| `failure` | no | `'^BROKEN: '` | A regular expression for the repo's own failure line, beside the ones Colony knows, so its first failure shows at once. |
| `locks` | no | `["test-db"]` | Locks every check run holds a slot of while it runs, besides `tests`, for things only one run can use at a time, such as a shared test database. `[locks.<name>] slots` sets how many runs share each. See [checks.md](checks.md#every-check-fast-or-in-the-background). |

## `[build]`

Optional. It turns on `colony build`, the default path's pilot: one headless builder for the lead's plan, the checks, a fresh review run by code, fixes by the same builder session, and one pull request ([commands.md](commands.md#the-cycle)).

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `builders` | no | `"headless"` | `"headless"` turns `colony build` on, and the lead's playbook follows its Build section. `"panes"`, the default, keeps today's pane builders: cards, `colony card next --start` and `colony batch`. |
| `review` | no | `"subagent"` | Where the reviewer runs: `"session"`, the default, a fresh session code starts with the diff as a file; or `"subagent"`, a sub-agent inside the builder's own session. Either way code proves the review from the session's own stream and checks that it covers the final head. `--review` overrides it for one build. |
| `risk` | no | `{ kinds = ["migrations", "auth", "payments", "deletion"], lines = 200 }` | A change on the risk list (`colony tier`) under one of `kinds` gets two reviewers at once and the walk, and ends on `needs the person` for the person's yes. At least `lines` changed lines of code, tests, lockfiles and generated files left out, raise the review to two reviewers and nothing more. Risk is read again at the final head, after every fix. A read of a fix resumes each seat's reviewer session. The example is the default. |
| `large` | no | `{ cards = 3, minutes = 15 }` | Large separable work: at least `cards` cards, each with its own `files` that no other card's touch and its own `checks`, whose `minutes` add up to at least `minutes`. Its builder keeps the sub-agent tool and its brief lets it fan out, one sub-agent per card on the files that card owns; any other plan's builder gets the slim profile, with no sub-agent tool. The example is the default: trial 4's six large modules held about 17 minutes of one agent's work and gained from fanning out, while the medium six took one plain session 1.5 minutes in all. |
| `slim` | no | `false` | Whether each builder and reviewer session starts with its context cut: only its role's tools, no MCP servers, no skill listing. Default `true`. |
| `walk` | no | `false` | Whether a build walks the Journey steps its change feeds, by `[journeys]`. Default `true`; with no map nothing is walked, and the record says so. |
| `mode` | no | `"parallel"` | `"normal"`, the default, runs the path above. `"parallel"` runs every build as `colony build --parallel` does. See [Normal or parallel](#normal-or-parallel) below. |
| `parallel` | no | `{ parts = 3, size = "part" }` | `parts`: how many parts a parallel build runs at once, 1 to 6, 3 by default. Each part is one builder and then its reviewer, one helper's worth. `size`: how the size rule in `risk.lines` applies: `"part"`, the default, weighs each part's own changed code lines, what its one reviewer reads, and gives a part past the threshold two reviewers, never the person's yes; `"none"` lets the split into parts stand in for the second reviewer. A place on the risk list of a named kind always gets two reviewers and the person's yes. |

### Normal or parallel

**Normal mode is the everyday one, and light on your accounts' limits:** one builder and one reviewer per build, two sessions. **Parallel mode spends more sessions and tokens to finish sooner.** Use it on days when using up the accounts' limits is acceptable, for work whose cards split into separate files.

Parallel mode builds and reviews each part at once:

- The cards are split into parts by the files they own. Cards whose `files` overlap stay in one part.
- Each part gets its own worktree, branch, builder and reviewer. The reviewer starts the moment its part's first commit lands.
- Code merges the parts. Every file the final head changes must hold exactly the content a proven review read; a file two parts changed gets one more review of its merged content.
- One part's failure leaves the whole change not ready.

**How many parts it runs.** The fewest of:

- `parallel.parts`, 3 by default;
- the plan's independent groups of cards, by the files they own;
- the cap, which is the lower of the account's `max_busy` (how many helpers it runs at once) and this computer's helper limit, set by its cores and memory and `[machine] max_helpers`.

More parts than the cap is refused with a message that names the cap; Colony never runs quietly with fewer. `colony build --parallel <plan> --dry-run` prints the parts and why there are that many.

**What one live run measured,** on the six medium bench tasks with 3 parts:

- ready at 193.6 s from the request;
- 6 top-level sessions;
- 38,861 output tokens across roles, about twice a normal build's;
- 4 of 5 defect checks passed.

This is one run, not a settled figure. Its record and the reasons it was slower than predicted are in the trial notes.

**The caveat:** each reviewer sees only its own part's change, besides the whole request. A defect that lives between two parts, in files neither shares, is read by no single reviewer. The merged head's checks are the guard there.

## `[placement]`

Optional. It keeps an area's cards on the systems that can build it, such as a backend whose lockfile leaves Windows out. Each key is a `[checks] areas` name, and its value lists the systems its cards run on, from `windows`, `darwin` (macOS) and `linux`:

```toml
[placement]
backend = ["darwin", "linux"]
```

A card touches an area when a path on its `Folders:` or `Files:` line sits in the area, or holds it, as `apps/` holds `apps/backend/`. For a card that touches a placed area:

- The lead's `start:` line to a live helper on another system is refused, and nothing is posted.
- `colony take` on such a helper is refused, and the card stays as it was.

Each refusal says why, then names the lead's next step as one command. That's a live helper of the same lead on a fitting system, to hand the card to. Failing that, it's `colony open <name>` on this computer when it fits, or `colony open <name> --on <host>` for a live host that fits. A helper's system is its computer's: this computer's own, or the one a host's status reports. A helper whose system Colony can't see isn't refused. Without `[placement]`, any helper takes any card, as before. `colony` refuses a `[placement]` that names an area `[checks] areas` doesn't hold, or any other system name.

## `[leads]`

Optional. When a lead counts as silent, and when a gone lead drops from the registry. See [folders.md](folders.md).

| Key | Default | What it does |
| --- | --- | --- |
| `silent_minutes` | `120` | A lead whose own session has done nothing this long is silent, though its wait keeps its status fresh. Its folders can be borrowed or claimed, and the rest of the repo taken over, each with a line that tells it. An ask for its folders is granted then. |
| `drop_after_hours` | `72` | A lead gone this long, with no status and no heartbeat, drops from the registry with its loans, and `colony who` stops listing it. |

## `[ci]`

Optional. How `colony ci` starts the project's CI on a commit, and what it does with the result. See [checks.md](checks.md#ci-on-any-commit).

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `start` | no | `"gh workflow run ci.yml --ref {branch}"` | The command that starts your CI on a commit, with `{sha}`, `{short}`, `{branch}` and `{repo}` filled in. Empty, the default: Colony pushes the commit to a branch of its own, which starts any CI that runs on a push, unless a branch on origin already holds it. |
| `branch` | no | `"ci/{short}"` | The branch that push makes, deleted once CI ends, and only while it still holds the commit Colony pushed. Default `"colony-ci/{short}"`. It must name the commit with `{short}` or `{sha}` and nothing else, so each commit gets a branch of its own, and it may never be a protected branch: the base, the default branch, a `[safety] protect` pattern or a long-lived branch. Colony refuses any other. |
| `cancel_superseded` | no | `true` | Cancel the runs on older commits of the same branch, which the newer commit made pointless. Default `true`. |
| `post` | no | `true` | Post the result on the commit's pull request, else on the commit. Default `true`. |
| `poll_seconds` | no | `20` | How often it reads the commit's checks. Default 20. |
| `start_minutes` | no | `10` | How long it waits for a first check to show before it says how to start CI. Default 10. |
| `wait_minutes` | no | `120` | The longest it watches. Default 120. |

## `[walk]`

Optional.

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `browser` | no | `"agent-browser"` | The walker's browser: `"playwright"`, the Playwright MCP and the default, or `"agent-browser"`, the [agent-browser](https://github.com/vercel-labs/agent-browser) CLI, which the walker runs through Bash with no MCP server loaded. |
| `screens` | no | `{ "/calendar" = ["apps/web/src/calendar/"] }` | Each screen and the paths that feed it. A round walks only the screens its changed files feed, and the walker traces any other changed `walk_paths` file to its screens. |
| `model` | no | `"haiku"` | The model a check walk runs on, `"sonnet"` by default, smaller than the walker's own. A walk that scores the `[gate] taste` rubric is a taste pass and keeps the walker role's model. Each round keeps its walk's tokens as `walk_tokens`. |
| `minutes`, `cost` | no | `27`, `6` | A full walk's minutes and dollars, the yardstick for what a skipped or narrowed walk saved in `minutes.md`. |

## `[preview]`

Optional. Puts each done screen card on the person's local stack within minutes of its done line, before any batch, with its changed screen open and a ping. With no `[preview]` command, nothing changes.

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `command` | yes | `"tools/start-puffin-local/start-puffin-local --branch {branches}"` | Starts the stack from the base with the named branches merged in. `{branches}` stands for each branch, and the flag right before it repeats once per branch, so `--branch {branches}` becomes `--branch origin/a --branch origin/b`. Its output ends on one `preview: {json}` line, with `web`, the stack's address, `ready`, true once it answers, and `commit`, the commit the stack runs; `held`, the branches it merged, and `skipped`, each branch it left out as `{"branch", "reason"}`, are optional. Without `commit`, no card can be confirmed, so every card is blocked. An optional `{fixture}`, such as `--fixture {fixture}`, repeats the same way once per persona of the cards' Journey steps, so the stack can load their saved progress, and drops out with none. |
| `host` | no | `"Macs-Laptop"` | The computer that runs the stack, by its `colony host` name. Unset, the lead's own computer runs it. Another computer gets a preview request on the coordination issue, like `colony open`'s open requests, which its `colony host` loop takes and answers once the run ends. |

The lead's wait reads each `done` line. When the branch changes a file under `[gate] walk_paths`, and the person's screen checks are `here` and they count as at their computer, the preview host runs the command with every done screen branch whose commit `origin/<base>` doesn't hold yet, so earlier cards stay on the stack. The branches just asked for go first, so a conflict skips an earlier card's branch rather than the new one; a branch the stack skipped leaves the list until its card's next done line, and a card's newer branch, such as a rebased one, replaces its older one. One stack runs at a time: a card that comes while a run is going is on the next run. Then Colony checks that the stack holds the commit the card's done line pushed: a card the stack skipped, does not hold, or whose commit it can't confirm is **blocked**, with no guide and no walk, and the person hears "Preview blocked" and why, as they do when the stack did not start. Otherwise a guide agent opens the card's changed screen in a visible browser on the host, signed in with a test account and never a real one, at the changed step. With a journey map, the guide starts at the Journey step the card's change touches: the first built step whose `files` the change matches, its `route` opened through `[journeys] sign_in` on the stack's own address, signed in as its `start_as` persona, whose saved progress stands there, so nobody signs up or imports again to reach it. The line to the person names the step. When the map gives that step no route or no persona, the line says so and the guide finds the step from the card, as without a map. The lead's digest gets the link, and the person gets an @-mention on their Needs issue with the card, the branch and the link, as soon as the guide reports and before any walk, so a run that dies in its walk still sends it. A card whose guide set up no screen, neither open nor waiting on a sign-in, is blocked too, and no walk runs on it. Before the person is asked to look, four checks run, and the line to them names each: the revision; the sign-in, from the guide's `account:` line; the route, where Colony requests the guide's address itself, and Page not found, a server error or no answer blocks the card; and the test data, from the guide's `data:` line, where `missing` blocks it. A guide may also report `guide: blocked <reason>`, when the screen shows the old code or a service the step needs is off. Two times are kept apart in each result and named in the ready line: `startup_seconds`, until the stack answered, and each card's `ready_seconds`, from the run's start until its screen passed its checks. Your note on a preview, `colony preview note <card> "<text>"`, is kept with the commit and address you were shown and goes to the card's builder on the card; the card's next revision opens at that same state, and its line names the note and both commits. The walk's result follows as one more digest line. A failed walk also reaches the person on its own line, with its reason from the walk's report, never folded into the line that the screen is open. Only the lead whose done line asked for the preview pings, so two leads on one computer never ping twice. With the walker's `once`, the walker then walks that card's screens one time. With `loop`, it walks after each of the card's done lines, and a failed walk's findings go to the card's builder as a line on the card. The person turns it off with `colony checks away` or `colony checks later`, which keep the batch's walk as before, and back on with `colony checks here`. While they are away, by `colony away`, their quiet hours or `[gate] walk_after_minutes` with no prompt typed, no card goes on the stack: each done screen card is saved for their return with its revision, and so is a screen that opened, or waited on their sign-in, after they left, with its address. The briefing and `colony back` list them. The lead's first pass once they are back asks one preview for the saved cards whose branches still wait for a batch; a card a batch took meanwhile is to be looked at on the integration branch. A card stays saved, whatever any walk found, until `colony preview looked <card> pass` or `fail`, since an automated check never stands in for the person's look. The host keeps its log in `~/.colony/<project>/preview-run.log`, a line for each request, guide and walk, and the exception or the terminate signal that ended a run, and each run's guide and walk reports in `~/.colony/<project>/preview-reports/`.

## `[budget]`

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `provider_dollars` | yes | `0` | Model spend allowed inside your app's own checks and evals. Raise it only with the person's yes. |
| `use_api_key` | no | `false` | `true` lets the lead and builders bill `ANTHROPIC_API_KEY`. Otherwise Colony drops it, so sessions use the account's subscription. |

At `0`, the checks run without `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` in their environment. Above `0`, those keys stay for the checks. Colony reads the value itself only for `[gate] paid_checks`, whose ceiling it sets. Agents treat any spend above it as a stop-list item that needs your yes.

Whatever the budget, Colony removes `ANTHROPIC_API_KEY` from the reviewer's, walker's, fixers' and retro's environment, so they always run on your Claude Code login and never bill an API key.

## `[messages]`

How lines travel between sessions. See [messages.md](messages.md).

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `board` | no | `12` | Hack only. The number of the pinned `Board: <project>` issue, which setup opens and pins. Every line goes there instead of to cards. |
| `lead_digest_minutes` | no | `10` | How long the lead's wait gathers lines before it prints them as a digest. A line that can't wait prints at once: `urgent:`, `blocked:` and `question:` lines, your lines, and `done` for a card the batch waits on. |
| `max_line` | no | `300` | The most characters a line's sentence holds. `post` and `say` cut a longer sentence at its sentence ends, else at its commas, colons and dashes, else between its words, into several lines; a longer note goes as a file, with `--attach`. Default 300. |
| `start_ack_minutes` | no | `10` | How long a lead's `start:` line waits for the helper to acknowledge it, once its session acts on it, before it goes again. `0` asks for no acknowledgement. Default 10. |
| `start_resends` | no | `1` | How many times an unacknowledged start line goes again, each with a warning to the lead, before the lead hears it at once, and again until the helper acts. Default 1. |
| `nudge` | no | `"auto"` | When `colony post` and `colony say` nudge the recipient's cmux workspace on this computer: `"off"`, `"auto"` for a recipient whose wait isn't running here, or `"always"`. `--nudge` nudges once whatever it says. Default `"off"`. |
| `redeliver_minutes` | no | `60` | After a compaction or a restart, how far back the SessionStart hook shows the lines a session was shown and hasn't acknowledged with `colony ack`. `0` shows none. Default 60. |
| `check_names` | no | `true` | Refuse a line for a name no learned, live or registered session has. Default true. |
| `refuse_local_paths` | no | `true` | Cut each path on this computer that a line names to its file name, with a note on stderr naming the path and `--attach`, since a session on another computer can't read it; `false` sends the path as it is. A local path is anything under `~/`, or an absolute path that names a file or folder here, such as `/tmp/x.md`, read without a line, column or anchor after it, so `/tmp/x.md:12` and `/tmp/x.md#L4` count. A path nothing here has, such as the web route `/home/feed`, and a device such as `/dev/null` pass. Default true. |

## `[people]`

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `logins` | no | `["ana-gh", "ben-gh"]` | The team's GitHub logins. Agents post through their person's own login, so the lead tells a person's line from an agent's by its signature. A line signed with one of these logins counts as a person's line, and reaches the lead at once. When the list is set but lacks this computer's `gh` login, the briefing warns, because Colony then drops this computer's status comments and its helpers look dead to their leads. |

## `[knowledge]`

The knowledge vault and the repo's own docs checks. See [knowledge.md](knowledge.md).

| Key | Example | What it does |
| --- | --- | --- |
| `vault` | `"knowledge"` | The vault's folder, from the repo root. Default `knowledge`. |
| `future_work` | `"knowledge/future-work.md"` | The future-work register `colony idea` and `colony tidy` write to, from the repo root. Unset, they use the one committed register: `future-work.md` or `future-work/README.md` inside the vault, or `.colony/future-work.md` with no vault. They refuse when there is none or several, and never make a file this setting doesn't name. |
| `plugins` | `["tools/docs_checks.py"]` | The repo's own checks, as Python files in the repo. Each file has `CHECKS`, its checks with their default modes, an optional `ONE_PAGE` for the ones `--staged` runs, and `run(check, repo, vault, files)`, which returns `(path, line, message)` problems. A plug-in that crashes fails the run. |
| `<check>` | `no_glass = "warn"` | One plug-in check's mode: `off`, `note`, `warn` or `fail`. A key that names no check is left alone. |

```toml
[knowledge]
vault = "knowledge"
plugins = ["tools/docs_checks.py"]
no_glass = "warn"
```

## `[journeys]`

The journey map and the commands its checks run. See [journeys.md](journeys.md#settings).

| Key | Example | What it does |
| --- | --- | --- |
| `dir` | `"journeys"` | The map's folder, from the repo root. Default `journeys`. |
| `routes` | `"python3 tools/list_routes.py"` | A command that prints the app's routes, one per line. `colony journeys check` fails on a route no step covers and no `unmapped` entry names, and on a built step's route it no longer prints; without it the check skips route drift. See [journeys.md](journeys.md#route-drift). |
| `sign_in` | `"http://localhost:3000/as/{persona}?to={route}"` | A link pattern that turns a persona and a route into one sign-in link. It must use the app's own host, because the session cookie its persona page sets reaches no other host: `localhost` and `127.0.0.1` differ. `colony journeys check` fails when the persona page redirects to another host. See [journeys.md](journeys.md#settings). |
| `app` | `"http://localhost:3000"` | The app's local address. Colony refuses a `sign_in` whose host differs from it, naming both hosts. |
| `runners` | `{ "apps/web/**/*.test.tsx" = "npx vitest run {path} -t {name} --reporter=verbose" }` | Test path glob to the command that runs one test, with `{path}` and `{name}`. The command must print each test's own result, as TAP, a verbose reporter or pytest do, or its checks stay blocked. `colony journeys check` fails on a check's `by` whose file no glob matches. |
| `share` | `false` | Whether each journey run pushes this computer's counted runs to its own ref on origin, `refs/colony/journeys/<writer>`, for other computers and the release gate. Default `true`; `false` keeps the evidence on this computer. See [journeys.md](journeys.md#evidence-every-computer-reads). |

## `[board]`

| Key | Example | What it does |
| --- | --- | --- |
| `number` | `7` | The number of a GitHub Project the repo's owner already has, to use as the card board. (Hack's board issue is `[messages] board`.) Without it, Colony finds the owner's open project titled `Colony: <name>`, which `colony board init` makes. |
| `title` | `"Demo Colony"` | The board's title, which `colony board init` gives it and every command finds it by. Default: `Colony: <name>`. |

Every computer's `gh` login needs the project scope for the board: `gh auth refresh -s project`.

## `[cycle]`

Tiers and stale cards. See [cycle.md](cycle.md). Setup writes this table only when your repo needs something the defaults miss.

| Key | Default | What it does |
| --- | --- | --- |
| `tiny_code_lines` | `100` | The most non-test code lines a TINY change holds |
| `tiny_docs_lines` | `300` | The most docs lines a TINY change holds |
| `feature_code_lines` | `400` | Over this many non-test code lines, a change is a FEATURE |
| `docs` | `["knowledge/", "docs/", ".colony/reports/"]` | The documentation folders. Their lines count as docs, and a new page under `<folder>/specs/` makes a FEATURE. |
| `feature_folders` | `[]` | Folders whose new entries are features, beside those named `features`, `modules`, `routes`, `pages` and `screens` |
| `risk` | `{ payments = ["src/ledger/"] }` | Extra path fragments per risk kind, for code the built-in list misses. A path an entry starts, such as `REVIEW.md` or `guide/`, is never docs, so it stays on the list. |
| `tiny_folders` | `["apps/web/", "apps/site/"]` | When set, the only folders a TINY change's code may be in. Any other non-docs file, a test or a root file too, makes it at least SMALL. |
| `structure_files` | `["apps/*/src/screens/*.screen.tsx"]` | Globs (`*` crosses folders) of page, layout or route files, beside the built-in `app/**/page`, `layout` and `route` files. A new one is a FEATURE. Moving or deleting one, or any file under `feature_folders`, is never TINY. |
| `feature_triggers` | see below | The repo's own FEATURE lines, each `{ path, why, added, removed, line }` |
| `stale_hours` | `2.5` | How long a card In progress can go without an update before the lead gets a `stale:` line |

Each `feature_triggers` entry names a file glob, `path`, the reason `--why` prints, `why`, and a regular expression, `added`, `removed` or both. `added` makes the change a FEATURE when it finds something, its first group or else the whole match, more often in the file's added lines than in its removed ones, so moving or editing a line keeps no trigger unless what the pattern captures changes. `removed` reads the other way, for a name that leaves a list. `line`, optional, limits both to the lines it matches. Triggers read test files too.

```toml
[[cycle.feature_triggers]]
why = "a new registry key"
path = "src/commands/registry.py"
added = '^\s*"([a-z_]+)"\s*:\s*Entry\('

[[cycle.feature_triggers]]
why = "a name leaving the held-back list"
path = "src/tools/list.py"
line = '^\s*HELD\b'
removed = '"([^"]+)"'
```

## `[limits]`

The anti-bloat limits that `colony card new` and `colony tidy` keep. See [cycle.md](cycle.md#tidy). Each is a whole number.

| Key | Default | What it does |
| --- | --- | --- |
| `open_cards_per_lead` | `10` | The most open cards one lead may have, by the board's Lead field. `colony card new` refuses past it. |
| `stale_days` | `7` | After this many days with no update, `colony tidy` closes a card, or moves it to future-work when its work never started |
| `issue_comments` | `200` | At this many comments, the coordination issue or a Needs issue closes with a summary of its open items, and a fresh one goes on |
| `archive_days` | `7` | After this many days Done, or closed, `colony tidy` archives a board item |
| `tidy_writes` | `20` | The most GitHub changes one `colony tidy` run makes: card closes, archives and branch deletes on origin, finished cards first, then stale ones, then the oldest items. The rest wait for later runs, and tidy says how many. `0` makes no GitHub change at all, a rotation of a full issue included, and leaves the local steps, such as removing finished worktrees. GitHub's secondary limits allow about 80 content-creating requests a minute and 500 an hour for a login, shared by every session on it. |
| `board_comments` | `300` | Hack mode: at this many comments, the next post closes the board, opens a fresh `Board: <project>` issue that links the old one, and pins it. `tools/board` follows it. |

## `[tidy]`

What `colony tidy` may change besides the cards and worktrees. See [cycle.md](cycle.md#tidy).

| Key | Default | What it does |
| --- | --- | --- |
| `delete_branches` | `true` | Delete each branch whose work is on origin's integration branch or base, on origin and in this clone, and each local fix branch of a removed batch. `false` leaves every branch. |

## `[suppressions]`

| Key | Example | What it does |
| --- | --- | --- |
| `paths` | `["src", "tests"]` | The folders `colony suppressions` counts. Default: every tracked file. |

## `[tools]`

`colony tools` prints this table after it writes the tools you accepted, and setup adds it. It records `mcp`, the MCP servers, and `skills`, the skill folders. The commands don't read it.

## Standing orders

How a session works for its person and the team, such as how much a lead decides alone or when the full suite runs, lives in profiles, not in `colony.toml`: your personal profile, the team profile `.colony/team.toml`, and session settings. [profiles.md](profiles.md) has the format and how they combine. How a batch checks changed screens, `here`, `once` or `loop`, is one of them, `checks.screens`, which `colony checks` sets in your personal profile. Who writes a small change, `self` or `helper`, is another, `changes.small`, which `colony small` sets.

| Name | Example | What it does |
| --- | --- | --- |
| `COLONY_CONFIG_HOME` | `~/dotfiles/colony` | The folder that holds your personal profile and your remembered repos. Without it: `%APPDATA%\colony` on Windows, else `$XDG_CONFIG_HOME/colony`, else `~/.config/colony`. |
| `COLONY_REPO` | `~/code/shop` | The repo a command runs in when you run it outside a git checkout, ahead of the default. Inside a checkout it is ignored. See [Remembered repos](#remembered-repos). |
| `COLONY_NO_HANDOFF` | `1` | Runs the `colony` you started with its own code, even where the repo's launcher pins another version. Without it, that `colony` hands the command to the launcher. See [commands.md](commands.md#any-folder). |

## Remembered repos

`repos.json`, in the same folder as your personal profile, lists the repos Colony ran in on this computer, so a command works from any folder (see [commands.md](commands.md#any-folder)). Colony writes it, at most once a minute per repo, and a write that fails never stops a command. A repo under the system temp folder or `/tmp` is never remembered, and a repo whose folder is gone drops out of the list. Change it with `colony repos default <path>` and `colony repos forget <path>`.

```json
{"default": "/Users/ana/code/shop", "repos": {"/Users/ana/code/shop": {"last_used": "2026-11-30T09:12:00+00:00"}}}
```

## `[pool]`

Optional. The team's rules for its pool of accounts. Every key has a default. See [capacity.md](capacity.md#the-account-pool).

| Key | Default | What it does |
| --- | --- | --- |
| `order` | `"pace"` | The order accounts with room are used in: `"pace"`, the most weekly room an hour until its reset first, the room left divided by the hours to the weekly reset, so usage about to expire gets spent, then the most 5-hour room; `"reset"`, the soonest weekly reset first, then the most 5-hour room; or `"listed"`, the person's own order in `[people.<person>] accounts`. |
| `out_at` | `95` | A window at or past this percent has no room, and a new session switches to the next account. |
| `near_at` | `80` | A 5-hour window at or past this percent, with its reset more than `near_hours` away, is skipped too. |
| `near_hours` | `1` | How far off a reset must be for `near_at` to skip the account. |
| `reserve` | `[]` | Accounts kept free: never picked, used only when named with `--account`. A session that runs on one anyway is named to its lead. |
| `max_busy` | `3` | The most helpers one account runs at once, on every computer together. `colony helpers`, `colony open` and `colony join` open no helper past it, on an account named with `--account` too. |
| `warm` | `0` | How many warm helpers each lead keeps open: primed with its role's guide and the project summary, holding `"warm"`, ready for the next card. Each counts against its account's `max_busy`. `colony helpers --warm <n>` sets it for one session. See [capacity.md](capacity.md#warm-helpers). |
| `wave` | `3` | How many helpers `colony helpers <n> --open` opens at once. The rest open in later waves. |
| `wave_seconds` | `60` | The pause between waves. |
| `stale_minutes` | `15` | A usage reading older than this never places a session: its account's room counts as unknown, and its old numbers are not used. An account with no reading, or one this old, takes no helper. At least 10, since a reading is fetched again once it is 10 minutes old. See [capacity.md](capacity.md#fresh-readings). |
| `share_lead_accounts` | `false` | How helpers use the account a live lead or orchestrator runs on. False puts it in the one ranking by reset times with the rest: helpers share it at most one fewer than its cap, and only while the lead keeps 10% of each window until it resets, with one warning. True treats it as any other account. To keep helpers off an account always, put it in `reserve`. See [capacity.md](capacity.md#the-leads-own-account). |
| `helper_rate` | `10` | The percent of the 5-hour window one busy helper uses an hour, a guess the fit check uses only until readings show the account's real rate. `0` checks only against measured rates. See [capacity.md](capacity.md#plan-around-resets). |
| `scan_folders` | `["~/.claude", "~/.claude-*", "~/.claude_*"]` | Where `colony accounts scan` looks for signed-in settings folders the pool lacks. See [capacity.md](capacity.md#finding-accounts). |
| `prefer_hosts` | `[]` | Computers a new session opens on first, highest first, by the names `colony who` shows. A listed computer with a free slot and a load per core under `[machine] busy_load` takes the session before an unlisted one, this computer included, whatever their shares of free slots. Usually set in this computer's `colony.local.toml`, such as `prefer_hosts = ["Zerzar"]`, so work goes to the person's own computer only when Zerzar is full, busy or down. See [capacity.md](capacity.md#opening-on-a-host). |
| `answer_trust` | `true` | `false` says no, for this repo, to Colony answering Claude Code's one-time "Do you trust this folder?" question for the accounts it opens helpers on. `true` never says yes: only each person's own `colony trust on`, in their personal profile outside the checkout, lets Colony answer it, and only for this repo's own folders: the main checkout, a git worktree of it (the same git common dir as the checkout Colony runs in), or a separate clone whose `origin` is the same repository as this checkout's `origin` (host, owner and name), never a name from `[project] repo` or the end of a URL; never a home folder or a folder above one. It then sets `hasTrustDialogAccepted` in that account's `.claude.json` for the main checkout, adding an entry that holds that key alone when there is none, the key [Claude Code's documentation](https://code.claude.com/docs/en/permissions#project-allow-rules-and-workspace-trust) names, under Claude Code's own lock, and prints one line naming the folder, the account and why. An entry that already says `hasTrustDialogAccepted: false` stays false: Claude Code writes false into every new entry and keeps such an entry after the person chose "No, continue without these permissions", so it can be their no. A team profile's `trust.answer = "off"` says no too. Otherwise the lead gets the line that asks the person to answer once, with the reason. |
| `shared_hosts` | `false` | `true` makes every computer's `colony host` serve the whole team, not only its own person: it takes open, stop, check and preview requests from any team login, `[people] logins` and each `[people.<person>] login`, offers every account signed in on it, and opens a teammate's session as that person. Leads then read a host's replies from any team login too. A host's own status still counts only from its person's logins, and no one outside the team's logins reaches it. Set it on every computer, best in `colony.toml`. See [capacity.md](capacity.md#hosts-the-team-shares). |

```toml
[pool]
order = "pace"
reserve = ["admin"]
max_busy = 3
```

## `[github]`

Optional, usually in `colony.local.toml`, since it is one computer's. Every Colony session on a computer shares one GitHub login, and so its limits: 5,000 REST calls an hour, a separate GraphQL budget, and secondary limits on bursts that refuse a call with "API rate limit already exceeded" even with points left. Every `gh` call Colony makes goes through one gate per computer, `~/.colony/gh/`. It keeps no budget or share of its own: only a limit GitHub gives holds a call back, so Colony never refuses its own command below GitHub's limits. Computers on one login can together pass the login's hourly limit; GitHub then refuses, and each computer's sessions wait it out, as below.

- **A 304 is free.** A wait's poll asks with the last ETag, and GitHub counts no 304, the answer that nothing changed. A call whose `gh` never started, such as one Windows refuses for its command line, never reached GitHub, and the call log keeps it as `failed`.
- **Long fields go on stdin.** Windows takes a command line of at most 32,767 characters. A `gh api` call over 30,000 sends its longest `-f name=value` on stdin as `-F name=@-`, which `gh` reads as the same text, so a long status still goes out.
- **A call log.** Each call goes in `~/.colony/gh/calls.jsonl`: when, which computer, which call, whether it writes, who made it, as the colony command and its session, such as `wait builder-2 (status)`, the Colony function that asked for it, such as `presence.issue_comments`, and how it ended: `ok`, `304`, `failed` or `rate-limited`. At 5 MB it moves to `calls.1.jsonl`. `colony gh-calls` counts the last hour's calls by call and ending, and its writes by who made them, `--minutes 30` another span. Run it on each computer to see what spends the login.
- **Shared reads.** A read, such as `gh issue view`, `gh pr list`, `gh project item-list`, a `gh api` GET or a GraphQL query such as the board's items, comes from the copy another session on this computer got under `read_ttl` seconds ago. Any write from this computer drops every copy, so a session never reads its own change stale, except a status comment's edit in place: the statuses are read up to `read_ttl` old, here as from any other computer. The waits' poll of the coordination issue already shares one copy ([messages.md](messages.md#colony-wait)). A status comment is edited only when it says something new, and at least every 10 minutes so it stays live, each name at its own moment ([messages.md](messages.md#presence-heartbeats-and-status-comments)).
- **The board's identity and fields are kept for an hour.** Which project the board is and which fields it has change only with `colony board init`, so `~/.colony/gh/board/` keeps them past writes; a field or option missing from the kept list is read again, and `board init` or a failed board write drops it. Each card's own item is read before every write.
- **A rate limit waits.** When GitHub refuses a call for its rate limit, the call waits until the login's limit resets, by `gh api rate_limit`, which GitHub doesn't count. For a secondary limit it backs off 5 seconds, then 10, 20, up to 5 minutes, each with up to half again as jitter. Then it runs again, so the call is not lost. Every session on the computer waits it out too, rather than spend calls GitHub would refuse. A wait longer than `max_wait` raises `rate-limited, retry after N s` instead, and the command fails with that line. `colony wait` sleeps it out and reads again. The guard hook's refusal says the same ([safety.md](safety.md#the-merge-guard)).

| Key | Default | What it does |
| --- | --- | --- |
| `read_ttl` | `60` | Seconds a read's copy serves every session on this computer. `0` shares none. |
| `max_wait` | `60` | The longest one call waits, in seconds, for a rate limit, before it fails with `rate-limited, retry after N s`. `colony dashboard` never waits: a read that would fails at once, and the page shows the last good reading. |

```toml
[github]
read_ttl = 60
max_wait = 60
```

## `[subagents]`

Optional. How many subagents one Colony session runs at once. The subagent guard, a hook, refuses a call past it. Builders run as helpers, never as subagents; see [capacity.md](capacity.md#builders-are-helpers-never-subagents) and [safety.md](safety.md#the-subagent-guard).

| Key | Default | What it does |
| --- | --- | --- |
| `max_running` | `2` | The most subagents one session runs at once. `0` lets none run. The guard reads `.colony/colony.local.toml` first, then `.colony/colony.toml`. |

```toml
[subagents]
max_running = 2
```

## `[machine]`

Optional. What one helper, test run and build needs on this computer, and what stays free for the person. Colony reads the cores, memory, free disk and load itself, and sets from these how many helpers, test runs and builds run at once. See [capacity.md](capacity.md#this-computer).

| Key | Default | What it does |
| --- | --- | --- |
| `helper_gb` | `1` | The memory one helper session needs, in GB. |
| `test_gb`, `build_gb` | `2`, `2` | The memory one test run or one build needs, in GB. |
| `test_cores`, `build_cores` | `2`, `2` | The cores one test run or one build keeps busy. |
| `keep_free_gb` | `2` | Memory left for the person and the system, in GB. |
| `keep_free_disk_gb` | `10` | Below this much free disk where worktrees go, the computer counts as busy. |
| `busy_load` | `1` | At or past this load per core, the computer counts as busy: no new helper opens, and test runs and builds drop toward one at a time. Times the cores, it is the load limit: past it, a new helper or batch check waits its turn for room. See [capacity.md](capacity.md#the-load-limit). |
| `min_free_memory_gb` | `3` | Below this much free memory, read at the moment a helper would open, no helper opens on this computer: not a wave's, a queued one's, an `--on` one's or a host's request. A host replies `not opened` with the memory it has free and this floor, whatever its status comment last showed. While it is under the floor, the host's pass also stops one of its own helpers with no open card each time, the one idle longest, and says why on the coordination issue (standing order p35). |
| `max_helpers` | `[project] max_builders` | The most helpers on this computer, whatever its size. |
| `max_tests`, `max_builds` | none | The most test runs or builds at once, whatever the computer's size. |

## `[services]`

Optional. A check for each service the team relies on, such as an AI provider, a cloud CLI, the code host or a package registry, or a local service your work needs, such as a test database. Colony always checks each account whose folder is on this computer, and `gh auth status`, unless `builtin = false`. `colony services` runs every check, and the lead's wait runs each one on its own schedule and says when one fails. It is one table for every command: `colony crash-report` and `colony resume` judge each `[services.<name>]` by the same check and pass condition, and `colony resume` runs the `restart` of one that fails ([`[recover]`](#recover)). See [capacity.md](capacity.md#service-checks).

| Key | Default | What it does |
| --- | --- | --- |
| `builtin` | `true` | Whether to check each account and GitHub besides your own checks. |

Each `[services.<name>]` table, named in lowercase letters, digits and dashes:

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `check` | yes | `"aws sts get-caller-identity"` | The command that checks the service. It runs through your shell, in the repo's top folder, where its `restart` runs too. Its output is read, never printed. |
| `exit` | no | `0` | The exit code that passes. Default `0`. |
| `expect` | no | `"Logged in"` | A regular expression the output must match. |
| `at_least`, `at_most` | no | `500` | The first number in the output must be at least, or at most, this, such as requests left on an API. |
| `every_minutes` | no | `30` | How often the lead's wait runs it. Default 30. |
| `timeout` | no | `20` | Seconds it may run. Default 20. |
| `fix` | no | `"aws sso login"` | What the person does when it fails. The alert names it. |
| `restart` | no | `"docker compose up -d db"` | For a local service, a command that brings it back when its check fails. `colony resume` runs it, in the repo's top folder for up to 5 minutes, then the check again, and so do the checks that need it (`for_checks`); `colony services` and the lead's wait never do. |
| `for_checks` | no | `["backend"]` | The checks need this service: `true` for every area, or the `[checks] areas` whose checks need it. Before `colony fast-check`, `colony check`, a batch round's checks or a merge's fast check run on this computer for those areas, a failing check runs its `restart`, then the check again, so a test database a restart of the computer left stopped comes back on the first check. A service with no `restart` is named, for you to start by hand. Default `false`. |

```toml
[services.aws]
check = "aws sts get-caller-identity"
fix = "aws sso login"

[services.github-api]
check = "gh api rate_limit --jq .resources.core.remaining"
at_least = 500
fix = "wait for GitHub's hourly reset"

[services.db]
check = "pg_isready -h localhost -p 5432"
restart = "docker compose up -d db"
for_checks = ["backend"]
```

## `[locks]`

Optional. Each `[locks.<name>]` table sets one named lock's `slots`, how many runs may hold it at once, 1 by default. A lock needs no table to work: `colony lock <name> -- <command>` makes it. The locks `tests` and `builds` take this computer's test runs and builds at once as their slots. See [capacity.md](capacity.md#locks).

```toml
[locks.test-db]
slots = 1
```

## `[try]`

Optional. How `colony try` starts the project's latest work on the person's own computer, with no gate ([commands.md](commands.md#checks)). With no `start`, `colony try` says what to fill.

| Key | Default | What it does |
| --- | --- | --- |
| `start` | none | The command that starts the project, such as `"npm run dev"` or `"docker compose up"`. It runs through your shell in the try worktree, `<worktrees>/<project>-try`, in a process group of its own that outlives `colony try`, and `colony try` records its pid with the time it started. The next `colony try` stops that process, with everything it started, before it starts the new code, and leaves the pid alone when another program has it now. On macOS and Linux a command that hands its server off and ends, such as a script that starts it in the background, is stopped through its process group. On Windows the command must keep running while the project runs, so no `docker compose up -d`: once it has ended, `colony try` can't reach what it started, and says so. |
| `address` | none | Where to open the project once it runs, such as `"http://localhost:3000"`. `colony try` waits up to a minute for it to answer, then says ready with it, or `Try blocked` and why. With none, it can't tell whether the project is ready. |

```toml
[try]
start = "npm run dev"
address = "http://localhost:3000"
```

## `[colony]`

Which Colony code runs for the repo on this computer. Colony reads it only from the main checkout's `.colony/colony.local.toml`, since a folder belongs to one computer: a tracked `.colony/colony.toml` never sets it, other computers keep the release the launcher pins, and a worktree's own local file never sets it either, since agents work in worktrees and could name their own code there.

| Key | Default | What it does |
| --- | --- | --- |
| `source` | none | A Puffin Colony checkout on this computer, such as `"~/Coding/Puffin/puffin-colony"`, whose `main` runs in place of the pinned release, so a change that lands there works on the next command. The repo's launcher, `.colony/bin/colony`, runs that checkout's code with the pinned install's Python, and your own `colony` hands the command to it the same way (see [install.md](install.md#the-repo-carries-colony)). The checkout must exist, be a clone whose origin is `https://github.com/puffin-ai/puffin-colony` (over HTTPS or SSH), be on `main` at the commit `refs/remotes/origin/main` names, and hold the commit the pinned release was installed from. When it isn't, the command says why in one line, such as `colony: [colony] source ~/Coding/Puffin/puffin-colony is on feature, not main, so this runs the pinned v0.8.0`, and runs the pin. `colony config` and the lead's briefing name the code in force. |

## `[improve]`

Optional. The self-improving agent's settings, used while the person's profile has `improve.enabled` on ([profiles.md](profiles.md), [cycle.md](cycle.md#self-improve)). There are no fixed time budgets: each task's time is predicted per step from similar past tasks in the clone's history.

- `similar`, 10 by default: how many of the nearest past tasks a prediction counts.
- `bug_factor`, 1.5 by default: a task that takes longer than this many times its expected time is a Colony bug, while it runs too. It must be above 1.
- `every_minutes`, 60 by default: how often the lead's wait runs a round while bugs come in. A batch runs one when it ends, too.
- `top`, 3 by default: how many of the most frequent causes a round proposes to the person, who says yes before any issue is filed.
- `restarts`, 3 by default: a helper started afresh more times than this in a day is a Colony bug, `helper restarts`.
- `repo`, `puffin-ai/puffin-colony` by default: the repo, as owner/name, that the issues go to.

```toml
[improve]
bug_factor = 1.5
top = 3
```

## `[safety]`

What the merge guard lets agents land, and which branches it protects. See [safety.md](safety.md#the-merge-guard). Both keys take branch names and patterns, such as `release/*`. A table with neither key, or no table, is the safe default: agents merge nothing and open pull requests. While a bundle, the pull request from the integration branch into the release branch, is open, a merge into the integration branch goes through at once, and the guard comments on the bundle, naming what joined it: see [safety.md](safety.md#the-merge-guard).

| Key | Default | What it does |
| --- | --- | --- |
| `merge_into` | `[]` | The branches agents may merge pull requests into, such as `["dev"]`. A green `colony batch` lands its own pull request into a branch it allows, under the same check, with no go line from a lead. It never allows a push: the push guard refuses every push into a protected branch, named in `merge_into` or not. The guard counts a branch only when both this working copy and the copy on GitHub's default branch name it, read with `gh api`, so it takes effect once you merge it into the default branch. When GitHub can't be read, nothing is allowed. A force push or a deletion of the base stays refused. |
| `push_from` | `[]` | This computer's sibling repositories a session may push its own branch from, such as `["~/code/puffin-colony"]`, in the one form `git -C <path> push -u origin HEAD:refs/heads/<branch>`. A worktree of a listed repository counts too. The push guard reads it only from `.colony/colony.local.toml`, since a folder belongs to one computer, and never lets such a push reach `dev`, `main` or a branch either repository protects; a helper's push only its own `<name>/<card>` branch. You set it at your own terminal with `colony safety push-from <path>`, which no agent's session can run. See [safety.md](safety.md#the-push-guard). |
| `push_tags` | `[]` | The tags agents may push, as patterns such as `["v*"]`, in the one form `git push <remote> refs/tags/<tag>`, which only creates a tag: a forced push, a delete, `--tags` and `--mirror` stay refused. The guard counts a pattern only when both this working copy and the copy on GitHub's default branch name it, as for `merge_into`. Empty, every tag push is refused. See [safety.md](safety.md#the-push-guard). |
| `protect` | `[]` | More branches no agent may push to, such as `["staging", "release/*"]`. The base and the repo's default branch are always protected. `colony safety protect` puts the same branches under a GitHub ruleset. |
| `merge_other` | `{}` | The branches of other repositories agents may merge pull requests into, and push a release tag onto from a clone, as an inline table from `owner/name` to branches or patterns, such as `{"puffin-ai/puffin-colony" = ["main"]}`. A tag push runs only as `git -C <clone> push origin refs/tags/<tag>`, for a tag on origin's copy of a branch it names. It counts as `merge_into` does, from both copies, and only for a repository on origin's host. That repository's holds on the branch still make a merge wait. See [safety.md](safety.md#the-merge-guard). |
| `approve_environments` | `[]` | The GitHub environments, such as `["production"]`, that a lead may approve under the person's merge yes (`colony approve merge`), for the release run of a pull request it merged under that yes, once every job `approve_after` names passed in that run. It counts as `merge_into` does, from both copies. Empty, every approval is refused; a rejection always passes. See [safety.md](safety.md#the-merge-guard). |
| `approve_after` | `[]` | The jobs that must pass in a release run before a lead approves an environment `approve_environments` names, by the name the run shows, such as `["Release to staging"]`. It counts as `merge_into` does, from both copies; empty, every approval is refused. |
| `land_direct` | `[]` | The branches a lead's `colony land <branch>` may push a card's branch straight onto, with no pull request, such as `["main"]`: only a TINY or SMALL branch, and only after the fast check passes on the result. The guard counts a branch only when both this working copy and the copy on GitHub's default branch name it, as for `merge_into`. A branch it names is protected like `protect`, so every other push to it stays refused. See [safety.md](safety.md#the-push-guard). |

## `[recover]`

What `colony crash-report` and `colony resume` look at. See [safety.md](safety.md#recovery).

| Key | Default | What it does |
| --- | --- | --- |
| `within_hours` | `24` | How far back both look for sessions that showed life. `--within` overrides it. |
| `context_window` | `200000` | The tokens a session's context holds. `colony open` continues a builder's last conversation with `claude --resume` when it stopped within `within_hours`, ran for the same lead from the repo's top folder, and holds under half of this, so the builder keeps what it learned instead of rereading the playbook. An open with `--card` starts afresh. |

Both also read the [`[services]`](#services) tables, the same ones `colony services` checks. The crash report names each one whose check fails, judged by its exit code, `expect`, `at_least` and `at_most` within its `timeout`, and `colony resume` runs its `restart`, then its check again. A table with no `restart` is named, for you to start by hand.

## `[watch]`

Optional. How the team watch, the reporting rhythm and the watchdog behave. Every key has a default. See [watch.md](watch.md).

| Key | Default | What it does |
| --- | --- | --- |
| `idle_minutes` | `20` | A session that has done nothing this long, with no reason given, is idle, and its lead hears of it. |
| `report_minutes` | `30` | A working helper sends a report at least this often. Its own wait reminds it, and its lead hears when it misses two. |
| `agent_minutes` | `45` | How long a helper's own helper agent may run. The helper hears past it, and its lead past twice it. |
| `intent_hours` | `4` | A wait or a hold with no end time is checked after this long. |
| `late_after` | `1` | A card In progress past this many times its predicted minutes is late, and its lead hears once, and once more at twice that. |
| `every_minutes` | `2` | How often the lead's wait and the watchdog look at the team. |
| `watchdog` | `true` | Whether the lead's wait starts the watchdog when none runs on its computer. |
| `escalate_minutes` | `60` | A lead or an orchestrator whose wait or hold is this long past due, or that has sat idle with no helper busy and no reason given this long past `idle_minutes`, has its person mentioned on GitHub. See [watch.md](watch.md#who-hears-a-silent-lead). |
| `stray_minutes` | `60` | A live helper with no card, waiting or holding for this long while its lead shows no live status, because the lead was stopped or its group is done, is named in `colony who` as one to stop, with the `colony stop` command for it. |
| `orphan_minutes` | `60` | A helper whose lead has shown no live status for this long, its status gone stale or cleared, is stopped by its own computer's `colony host` at its next report, and the host says so on the coordination issue. One whose folder holds uncommitted work is kept, said once. |
| `idle_close_minutes` | `30` | A helper with no open card on any lead's board this long, whose last card for its lead is done, is named in its lead's wait in a `done:` line to close, one of standing order p35's reasons. Before then its own `done` line takes its lead's next ready card, or moves it to a live lead of the same person with ready cards and no free helper. |
| `group_stall_minutes` | `60` | A started plan group, not done, whose lead and helpers have sent no report or intent change for this long, gets one urgent line to its orchestrator, unless its lead declared a wait or a hold. See [watch.md](watch.md#a-stalled-group). |
| `quit_hours` | `24` | A watchdog started without `--stay` ends after this long with no session alive on its computer. |

```toml
[watch]
idle_minutes = 30
report_minutes = 45
watchdog = false
```

## `[dashboard]`

Optional. Where `colony dashboard` serves its page. See [watch.md](watch.md#the-dashboard).

| Key | Default | What it does |
| --- | --- | --- |
| `port` | `7777` | The port on 127.0.0.1, a whole number from 1024 to 65535. `colony dashboard --port <n>` overrides it for one run. |

## Layers

Colony reads three layers, each over the one before, and a table merges key by key:

1. the mode's defaults, in the package's `colony/modes/<mode>.toml`;
2. `.colony/colony.toml`, the team's, which git tracks;
3. `.colony/colony.local.toml`, this computer's own, which git never tracks. The main checkout's counts in every worktree of the clone, and a worktree's own, when it has one, counts over it.

Put a setting only you want here, such as `[checks] caps = { fast = 600 }`, in the local file, so no tracked file changes, and an upgrade or a pull never meets it. `colony config local` makes the file and keeps it out of git; `colony config local --from-edits` moves your uncommitted edits of `.colony/colony.toml` into it, and `colony upgrade` does the same by itself before it starts, and says which settings it kept. `colony config` shows the layers and every note.

### Old settings

When a release renames or removes a setting, Colony reads the old one at its new place, or skips it, and says so with its replacement, once a day where a lead starts and where a batch starts, and every time in `colony config`. A command never stops on it. `colony config migrate`, which `colony upgrade` runs, rewrites `.colony/colony.toml`: it moves a renamed key and comments out a removed one with the reason.

| Old setting | Now |
| --- | --- |
| `[project] web_checks` | Gone: name each check area's paths in `[checks] areas`, and put `{areas}` in `[project] checks`. |
| `[hack] deploy_environment` | `[project] deploy_environment`. |
| `[people.<person>] prefer_account` | Gone: `[pool] order` and `[people.<person>] accounts` set which account goes first. |
| `[people.<person>] drain` | Gone: `[pool] reserve` keeps an account free, and `[pool] out_at` says when a session switches. |
| `[github] calls_per_minute` | Gone: Colony no longer caps its own calls, and waits out only a limit GitHub itself reports. |

## `[cards]`

Optional. How the lead's wait treats the lead's queue of To do cards. See [cycle.md](cycle.md#the-leads-queue).

| Key | Default | What it does |
| --- | --- | --- |
| `auto_start` | `"waits"` | Which ready cards the lead's wait starts by itself, for the helper the card's title names, when that helper is live and free: `"waits"`, a card whose `Waits for:` cards just landed; `"all"`, any ready card; `"off"`, none, so the lead hands out each one. Unless it is `"off"`, a ready card that names no helper and predicts size S starts for the first free helper. |
| `remind_minutes` | `60` | How long before the lead's wait names the same queued card again, while the queue and the free helpers stay the same. |

```toml
[cards]
auto_start = "waits"
remind_minutes = 60
```

## Test accounts and fixtures

The test accounts and fixtures the person prepared live in `.colony/fixtures.toml`, which `colony fixtures add` writes. See [testing.md](testing.md#test-accounts-and-fixtures).

## Releases and branch health

Optional. These keys set the release, the merge freeze, and the long-lived branches. [releases.md](releases.md) says how each works.

The branches come from `[project]`:

| Key | Required | Example | What it does |
| --- | --- | --- | --- |
| `integration` | no | `"dev"` | Where the team's work gathers: the branch a release is cut from and comes back into. Default: the base. |
| `release` | no | `"main"` | The branch a release goes into. Default: origin's default branch, when that differs from the integration branch. |
| `deploy_workflow` | no | `"deploy.yml"` | The workflow `colony release --after` watches on the release branch until it ends. |

### `[release]`

| Key | Default | What it does |
| --- | --- | --- |
| `freeze` | `true` | `colony release` freezes the integration branch for every person's leads while the release's checks run. |
| `freeze_hours` | `12` | How long a freeze lasts unless it is lifted first, so a forgotten one never blocks the team for long. |
| `migrations` | `[]` | Paths or globs of the project's migrations, such as `["db/changes/*"]`, besides the ones Colony knows by their path, such as `migrations/` or `.sql`. The release's description lists them. |
| `long_lived` | `[]` | Other long-lived branches each release goes into too, such as `["staging"]`. `colony release --after` brings the release branch into each. |

```toml
[project]
integration = "dev"
release = "main"

[release]
long_lived = ["staging"]
migrations = ["db/changes/*"]
```

## What the sessions' environment holds

Colony sets these for every interactive session: the lead, each builder, the researcher and the spec agent. You don't set them yourself.

| Name | Value |
| --- | --- |
| `COLONY_SESSION` | `lead`, the builder's name, `researcher` or `spec` |
| `COLONY_PERSON` | Whose session it is |
| `COLONY_LEAD` | The lead's name, such as `ana-engine-lead`, on a lead from `colony claim` and on each of its helpers. A helper belongs to this lead. |
| `COLONY_ACCOUNT` | The account Colony opened the session on, which its checks compare with the one it runs on |
| `CLAUDE_CONFIG_DIR` | The picked settings folder, left unset for `~/.claude` |
| `CLAUDE_CODE_RETRY_WATCHDOG` | `1`. Without it, the prompt hook says so once a day. |
| `CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS` | `21600000`, the longest the retry watchdog waits: 6 hours |
| `CLAUDE_CODE_AUTO_COMPACT_WINDOW` | `250000` |

`--dry-run` prints these names, never their values. The hooks run only in a session that has `COLONY_SESSION`. `colony whoami --json` prints the session's name, kind, lead, person and stream for a repo's own tools.
