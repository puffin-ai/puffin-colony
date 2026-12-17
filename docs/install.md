# Install

You need [Claude Code](https://code.claude.com) (signed in), `git`, and the GitHub CLI `gh` (signed in). Your repo must be on GitHub. Colony itself is a Python 3.11+ tool with no dependencies; every way below gets you the same `colony` command.

## Every way to install

Colony isn't on PyPI or npm yet, so today every working route installs it from GitHub:

| Way | Command | What you get |
| --- | --- | --- |
| uv tool | `uv tool install git+https://github.com/puffin-ai/puffin-colony` | `colony` and `puffin-colony` on your PATH for good. Add `@v<version>` to pin a release. Update with `uv tool upgrade puffin-colony`. |
| uvx | `uvx --from git+https://github.com/puffin-ai/puffin-colony colony` | Runs Colony once, without installing it. Sessions need `colony` on PATH, so install it with uv tool before setup. |
| From source | `git clone https://github.com/puffin-ai/puffin-colony && cd puffin-colony && uv tool install --editable .` | The command runs your clone, so your edits take effect at once. |

These package routes come with the first PyPI and npm release, and fail until then, because PyPI and npm have no `puffin-colony` package yet:

| Way | Command | What you'll get |
| --- | --- | --- |
| uvx | `uvx puffin-colony` | Runs the latest release, and on the first run installs it for good with `uv tool install puffin-colony`, so `colony` is on your PATH after. |
| npx | `npx puffin-colony` | The same, for people with Node. It runs `uvx puffin-colony`, or `python3 -m colony` when uv is missing and the package is installed, and says how to install uv when neither works. |
| uv tool | `uv tool install puffin-colony` | `colony` and `puffin-colony` on your PATH for good. Update with `uv tool upgrade puffin-colony`. |
| npm | `npm install -g puffin-colony` | `colony` and `puffin-colony` on your PATH, through the same wrapper as npx. |
| curl installer | `curl -LsSf https://raw.githubusercontent.com/puffin-ai/puffin-colony/main/install.sh \| sh` | Installs uv first when it is missing (it says so before it does, with Astral's official installer), then runs `uv tool install puffin-colony`. |
| pipx | `pipx install puffin-colony` | The same as uv tool, with pipx. |

The sessions Colony opens run `colony` commands themselves (`colony`, `colony wait`, `colony helpers`), so Colony must be on PATH. `uv tool install` puts it there for good. Once the package is published, a first `uvx` or `npx` run will do the same, once, and say so.

Installing the command doesn't set your repo up. Setup runs inside Claude Code: open your repo there and say "set up Puffin Colony". A plain "hi" doesn't start setup in a repo that doesn't run Colony yet, since the setup skill loads in every repo you open. `colony` in a plain terminal prints the setup prompt, which is written for the agent.

### A helper's first start

`colony helpers --open` starts each helper in a new terminal workspace. When a helper runs on a different Claude settings folder from yours, such as a second account's, Claude Code first asks whether that account trusts the repo's folder. Colony answers it for the account only once you have run `colony trust on`, which says what it allows, and only when the folder is this repo's own checkout, a git worktree of it or a separate clone whose `origin` is the same repository as this checkout's `origin` (host, owner and name); it prints one line that says so, and the repo's own hooks and settings then run there without you having seen the question for that account. Until then, the helper waits in its workspace until someone does, so open it the first time, check the folder is your repo, and choose to trust it. After that, helpers on that account start without asking.

### The walker's browser

A batch's walker drives a browser. By default it uses the Playwright MCP, which setup offers. With `[walk] browser = "agent-browser"` in `.colony/colony.toml`, it runs the [agent-browser](https://github.com/vercel-labs/agent-browser) CLI instead, which needs Node and one install on each computer that runs batches. The second command downloads the Chrome it drives:

```sh
npm install -g agent-browser && agent-browser install
```

`agent-browser doctor` then checks the install.

## The repo carries Colony

A repo that runs Colony pins it the way a package file pins a dependency, so a teammate's setup is to clone the repo, open it in Claude Code, and log in. They need no plugin, no click and no command.

- **The launcher.** `.colony/bin/colony` is a short shell script that names one Colony version, its pin. `colony setup` writes it through `colony hooks install`, and so does every later `colony hooks install`, pinned to the version that ran. The first time it runs on a computer, it installs that version from its tag on GitHub (`git+https://github.com/puffin-ai/puffin-colony@v<pin>`) through uv, into `~/.cache/puffin-colony/v<pin>/`. Every run after that starts Colony from there, so a run costs one Python start. If the computer has no uv, the launcher installs it first with Astral's official installer and says so.
- **A base branch nobody pulled.** Every session on a computer runs Colony from the repo's main checkout, and that checkout's branch, such as a `dev` that leads and helpers never pull because they work in worktrees, can fall releases behind. So in the main checkout the launcher reads the pin of `[project] base` as `origin` last fetched it, and runs that release when it is newer, compared by number, than its own. It needs no pull and changes no file. A worktree runs its own branch's pin, so a branch can try a pin before it lands. Before this, a stale `dev` checkout kept running 0.14.0 after origin's `dev` pinned 0.16.0, and its `colony take` kept refusing cards by a rule 0.14.1 had fixed (card #4020).
- **The PATH.** The repo's `.claude/settings.json` carries a SessionStart hook that adds `export PATH="<repo>/.colony/bin:$PATH"` to the `CLAUDE_ENV_FILE` Claude Code runs before each Bash command. On Windows it names `<repo>` as Git's bash does, `/c/...`, through `cygpath`, since bash splits PATH at the colon of `C:/...`. So a plain `colony` in any session in the repo runs the pinned version. Colony's other hooks run `"$CLAUDE_PROJECT_DIR/.colony/bin/colony"` directly, because a hook doesn't read that file.
- **A newer release.** At most once a day, the lead's session shows one line when a newer Colony tag than the pin exists, with a link to its CHANGELOG. `colony upgrade` creates a branch, `colony/upgrade-v<new>`, and moves the pin. Then, running under the new version, it rewrites the files Colony copied into the repo: the launcher, the wait guard, the hooks, and the role skills the repo has. It migrates `.colony/colony.toml` too: a renamed setting moves to its new place, and a removed one is commented out with what replaces it. Before anything else, the upgrade moves your own uncommitted edits of `.colony/colony.toml` into `.colony/colony.local.toml`, which git never tracks, gives the tracked file back its committed text, and prints which settings it kept, so no upgrade or pull meets them again. It does what `colony config local --from-edits` does. An edit that removes a key can't move, since a local file can't remove one, so it still stops the upgrade. It commits all of that, ready for you to push and open a PR. `colony upgrade --to v<version>` pins a release other than the newest.

- **Your own `colony` follows the pin.** A `colony` you installed yourself, in a terminal or anywhere else, runs the version the repo pins too. Inside a checkout whose launcher pins another version than yours, it hands the command to the launcher with the same arguments, before it even reads them, so a command only the pinned version knows still works. Outside a repo it does the same for the repo it picks (see [Any folder](commands.md#any-folder)). The launcher's own install and a matching version run the command themselves. An editable install (`uv tool install --editable .`) matches no pin, because a clone's branch is no release, so it runs the pinned release in other repos and its own code only inside the Colony repo itself. `COLONY_NO_HANDOFF=1` turns the hand-off off, such as to try your clone in another repo.
- **Run a checkout's `main` on your computer.** To have a change that lands on Colony's `main` work on your next command, without waiting for a release, name your Colony checkout in the repo's `.colony/colony.local.toml`, which git never tracks:

  ```toml
  [colony]
  source = "~/Coding/Puffin/puffin-colony"
  ```

  The launcher then runs that checkout's code with the pinned install's Python, and your own `colony` hands the command to that code too. The checkout must exist and be on `main`. When it isn't, the command says why in one line and runs the pinned release. Run `git -C <checkout> pull` to take the newest `main`. The committed pin doesn't change, so other computers keep the release, and tagged releases still go out in batches for them. `colony config` and the lead's briefing name the code in force. See [configuration.md](configuration.md#colony).
- **When your own `colony` is out of date.** At most once a day, your own install says on stderr, in one line, when it is older than the newest release tag on GitHub or than the pin of the repo it runs for, with the command that updates it for how you installed it: `uv tool upgrade puffin-colony`, `git -C <clone> pull` for an editable install, `npm install -g puffin-colony@latest`, or `pipx upgrade puffin-colony`. It never installs anything by itself. It says nothing offline, inside a helper session, from a repo's launcher, in a hook command (`colony hooks`, `colony session-hook`), or when it can't tell how it was installed. It remembers the day in `update-check.json` in your personal config folder.

The plugin and a `colony` you installed yourself still work beside the launcher. In a repo that carries Colony, the plugin's `colony` hands over to the repo's launcher, and the plugin's hooks step aside, so each hook runs once.

## As a Claude Code plugin

The plugin is the way to try Colony in a repo that hasn't adopted it yet. The Colony repo is also a Claude Code plugin marketplace, from GitHub alone. `.claude-plugin/marketplace.json` names one plugin, `puffin-colony`, whose skills are Colony's own (`colony/skills/`) and whose hooks are the ones `colony hooks install` writes (`colony/hooks/hooks.json`). The wait guard runs from the plugin's own copy.

To have every teammate's Claude Code offer it in your repo, name the marketplace and turn the plugin on in the repo's `.claude/settings.json`:

```json
{
  "extraKnownMarketplaces": {
    "puffin-colony": {
      "source": { "source": "github", "repo": "puffin-ai/puffin-colony" }
    }
  },
  "enabledPlugins": {
    "puffin-colony@puffin-colony": true
  }
}
```

When a teammate trusts the repo's folder, Claude Code asks them to install it. One person can also install it alone with `/plugin marketplace add puffin-ai/puffin-colony`, then `/plugin install puffin-colony@puffin-colony`.

The plugin also gives sessions the `colony` command. Claude Code puts the plugin's `bin/` on the Bash tool's PATH, and `bin/colony` runs Colony from the plugin's own copy through uv, on Python 3.11 or later, which uv fetches when the computer has none. The plugin's hooks run that same `bin/colony`. A `colony` you installed yourself comes first on PATH and wins.

uv is the one thing the plugin needs. When the computer has none, the plugin's first hook of the session installs it with Astral's official installer (`curl -LsSf https://astral.sh/uv/install.sh | sh`, which puts it in `~/.local/bin`) and says so in one line. When that fails, it says so and points to [uv's install page](https://docs.astral.sh/uv/).

The manual route still works: `uv tool install git+https://github.com/puffin-ai/puffin-colony@v<version>` puts `colony` on your own terminal's PATH as well. A repo that runs the plugin doesn't also need `colony hooks install`. With both, each hook still runs once: a plugin hook steps aside where the repo's settings carry the same hook and it can run, which for the wait guard means its copied script is there, and for the others the repo's launcher. Claude Code on claude.ai and Cowork don't install a plugin with a top-level `bin/`, so there Colony takes the manual route.

## On Windows

Colony runs on Windows with [Git for Windows](https://gitforwindows.org), which Claude Code needs there too.

- It runs your repo's commands, such as `checks` and `fast_check`, through Git's bash, so a `colony.toml` written on a Mac works unchanged.
- When PATH has no real `python3` or `python`, only the Store's alias or nothing, a command it runs, `colony lock` included, gets both, as the Python that runs Colony, from `~/.colony/python` at the front of its PATH. So `colony lock colony-tests -- python3 tools/agent_checks.py web --fast` runs as on a Mac, and so do the `python3` lines that script starts through cmd.exe.
- It restarts itself once in Python's UTF-8 mode, so it reads gh's output and your files as UTF-8.
- Its hooks run `python3`. Put `%USERPROFILE%\.local\bin`, where `uv tool install` and `uv python install --default` write, before `%LOCALAPPDATA%\Microsoft\WindowsApps` on your PATH. Or turn off the python and python3 aliases under Settings > Apps > Advanced app settings > App execution aliases, which only open the Microsoft Store.
- Turn on Developer Mode (Settings > System > For developers), so git can make symbolic links. Without it, or with git's `core.symlinks` off, git writes each link as a one-line text file, and a linked rule or skill silently never loads. `colony` and `colony join` say so in one line, and `colony fix-links` repairs the repo and all its worktrees.
- Windows refuses a path of 260 characters or more unless the computer turns long paths on (`LongPathsEnabled` under `HKLM\SYSTEM\CurrentControlSet\Control\FileSystem`, set from an admin shell), and a worktree under `.worktrees/` adds its name to every path. `colony check-docs` reads a page past that limit through Windows' long-path prefix, `\\?\`, so it checks the whole vault from any worktree, and a page it still can't read stops it with one line that names the page. A plugin in `[knowledge] plugins` reads files with its own code, so it needs the same care. Run `git config --global core.longpaths true` too, so git can check those files out.
- cmux is macOS only, so helpers open in this terminal or as background sessions.
- Colony running with no console, as a host's logon task runs it, starts the programs it runs with no window, so no empty Windows Terminal windows pile up. A session's own window still opens.
- To run the tests: `uv run --with pytest python -X utf8 -m pytest tests`. CI runs them on Windows too, on every pull request.

## Then `colony` does everything

Run `colony` in your repo. The first time, it sets the repo up; every time after, it opens the lead. `colony --help` lists the rest, and [commands.md](commands.md) explains each one.

The first time `colony` runs on a computer, it also installs the `colony-setup` skill into your Claude settings folder (`~/.claude`, or the one `CLAUDE_CONFIG_DIR` names), as `colony skill-install` does. After that, opening Claude Code in any repo and saying "set up Puffin Colony" is enough: the session sets Colony up, with no extra command. Once a repo runs Colony, "hi" opens its lead. It happens once; a marker file, `.colony-first-run` in that folder, records it, so a skill you remove stays removed.

## Publishing a release (maintainers)

A pushed tag `v*` publishes nothing by itself: the plugin and `uv tool install git+...@v<version>` install from the tag on GitHub, and the tag is the release. The workflow `.github/workflows/release.yml` publishes to PyPI and npm only when a maintainer runs it by hand, under Actions → release → Run workflow, with the tag to publish. It checks that the tag matches `colony/__init__.py`, `npm/package.json` and `.claude-plugin/plugin.json`, runs the tests, builds the sdist and the wheel, publishes them to PyPI with trusted publishing (no token), and then publishes `npm/` to npm with the `NPM_TOKEN` secret.

### One-time setup

1. **PyPI: create the project with a trusted publisher.**
   1. Create an account at <https://pypi.org/account/register/>, verify the email, and turn on two-factor authentication (PyPI requires it to publish).
   2. Open <https://pypi.org/manage/account/publishing/>. Under "Add a new pending publisher", choose GitHub and fill in:
      - PyPI Project Name: `puffin-colony`
      - Owner: `puffin-ai`
      - Repository name: `puffin-colony`
      - Workflow name: `release.yml`
      - Environment name: `pypi`
   3. Click "Add". The first release creates the project, and the pending publisher becomes its trusted publisher.
2. **GitHub: create the `pypi` environment.** In the repo, Settings → Environments → New environment, name it `pypi`. Optionally add yourself under "Required reviewers", so each PyPI release waits for your approval.
3. **npm: create the account, and the org if you want one.**
   1. Create an account at <https://www.npmjs.com/signup> and turn on two-factor authentication.
   2. The package name is the unscoped `puffin-colony`, so no org is needed; npm creates the package on the first publish. To share it with teammates, create the org at <https://www.npmjs.com/org/create> (for example `puffin-ai`), and after the first release add the package to the org's team under the package's Settings.
4. **npm: create a token and add the `NPM_TOKEN` secret.**
   1. On npmjs.com: your avatar → Access Tokens → Generate New Token → Granular Access Token. Give it read and write access to packages, scoped to `puffin-colony` (before the first publish, choose "All packages", then narrow it after), and turn on "Bypass two-factor authentication" so CI can publish.
   2. In the GitHub repo: Settings → Secrets and variables → Actions → New repository secret. Name `NPM_TOKEN`, value the token.
5. **Release.** With the version in `colony/__init__.py`, `npm/package.json` and `.claude-plugin/` all at `0.3.0`, on the main branch:

   ```sh
   git tag v0.3.0
   git push origin refs/tags/v0.3.0
   ```

   That releases it on GitHub. Colony's push guard lets an agent push the tag only when `[safety] push_tags` names it, as this repo's `.colony/colony.toml` does with `["v*"]`, in both the working copy and the copy on the default branch ([safety.md](safety.md#the-push-guard)). Otherwise run them in your own terminal. To publish it to PyPI and npm too, run the workflow: Actions → release → Run workflow, with tag `v0.3.0`, or `gh workflow run release.yml -f tag=v0.3.0`. Watch the run under the repo's Actions tab. Then check `uvx puffin-colony --help` and `npx puffin-colony --help`.

For each later release, raise the version in `colony/__init__.py`, `npm/package.json`, `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`, by the rule in [Which number to raise](#which-number-to-raise), regenerate `colony/hooks/hooks.json` from `guards.plugin_hooks()`, add a CHANGELOG.md entry, commit, and tag `v<version>`.

### Which number to raise

A version reads MAJOR.MINOR.PATCH, such as 0.7.11. The release picks its number by what its merged pull requests change for a team that upgrades, going by the one that changes the most:

- **Patch**, such as 0.7.11 to 0.7.12: fixes, changes a team has nothing to do about, such as a clearer message, a faster check or a docs page, and anything that only adds, such as a new command, flag or `colony.toml` key. Every command, `colony.toml` key and step that worked before still works the same way. The release's summary line names each addition.
- **Minor**, such as 0.7 to 0.8, with the patch back at 0: a break, or a new refusal of work that passed before. A break is a removed or renamed command, flag or key, a new step to upgrade, or a change in what a command does by default. A new refusal is a guard or a command that now refuses something it allowed. The release's summary line names each one, and says what to do about it, such as the command the person runs.
- **Major**, such as 1.4 to 2.0: from 1.0 on, a change that breaks what worked before, such as a removed or renamed command or key, or a `colony.toml` that no longer loads. Before 1.0, a minor carries these, and its summary line says what breaks.

1.0 is a promise, not a size: from then on, commands, `colony.toml` keys and the pin-and-upgrade steps break only in a new major. It comes after a long stretch of stable daily use, in which releases raise only the patch, because nothing broke and nothing new was refused. The person decides when that stretch has been long enough. Teams outside Puffin relying on Colony are one more sign it's time.

From 0.8 to 0.14, a new command, flag or key raised the minor too. From 0.15.0 on, an addition raises only the patch, so a minor tells a team that upgrades that something it relied on breaks or is now refused, and the summary line says what. A release that adds a command and also adds a refusal raises the minor, since it goes by the change that does the most.

### Checking a build locally

```sh
uv build
uvx --from ./dist/puffin_colony-0.3.0-py3-none-any.whl puffin-colony --help
cd npm && npm pack --dry-run
```
