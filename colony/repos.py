"""The repos this computer has run Colony in, so `colony` works from any folder.

- Each command that loads a repo's `.colony/colony.toml` records the repo's top folder and the time in `repos.json`,
  in the personal config folder (profile.config_home), at most once a minute (remember). It records the clone's main
  checkout, not a worktree, when the main checkout has the config too. A file it can't write never stops the command.
  A repo under the system temp folder or /tmp, as test runs and trials make, is never remembered, and reading the
  list drops repos whose folder is gone (read).
- Outside a git checkout, a command that needs a repo picks one (choose): `$COLONY_REPO` when set, else the default the
  person set, else the only remembered repo that still has its config. With several and no default it stops and lists
  them; with none it stops and says to run `colony` once inside the repo.
- It then runs there (run_there): one line on stderr, a change into the repo, and the repo's pinned launcher,
  `.colony/bin/colony`, with the same arguments when the repo has one, so the repo's own Colony version runs. Without
  a launcher the command carries on in this process. It can't loop: the launcher starts inside the repo, which was
  checked to be a git checkout, so it never picks a repo again.
- Inside a checkout, the repo's pin decides too (hand_off): when its launcher pins another version than this one, the
  command runs through the launcher with the same arguments, before it is even parsed, so a command only the pinned
  version knows still works. The launcher's own install, a matching version, and an editable install run inside the
  Colony repo itself never hand off, and `$COLONY_NO_HANDOFF=1` turns it off. An editable install matches no pin, since
  its branch's code is no release, so a clone's own colony runs the pinned release in other repos.
- A computer may run a Colony checkout's main in place of the pin (source): `[colony] source = "<path>"` in this
  computer's `.colony/colony.local.toml`, read from no tracked file, so a change that lands on that checkout's main
  works on the next command while other computers keep the release. The hand-off then runs that checkout's code with
  this Python, and the launcher does the same with its own. A path that is no Colony checkout, or a checkout off
  main, gets one line on stderr, and the pin runs. `colony config` and the briefing name the code in force
  (source_line).
- Your own install says, at most once a day, on stderr in one line, when it is older than the newest release tag on
  GitHub or the pin of the repo it runs for, with the command that updates it for how it was installed
  (update_notice). It never installs anything, and it says nothing offline, inside a helper session, before a hook
  command (cli.main), or when it can't tell how it was installed.
- `colony repos` lists the remembered repos, marking the default and any that are gone. `colony repos default <path>`
  sets the default, and `colony repos forget <path>` drops one.

Python 3.11+ standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from colony import __version__, cli, portable, wait

FILE = "repos.json"  # in the personal config folder: {"default": path, "repos": {path: {"last_used": iso time}}}
REPO_ENV = f"{cli.NAME.upper()}_REPO"  # a repo to run in from any folder, ahead of the default
EVERY = 60  # seconds: a repo's time is written again only when it is older than this
ANYWHERE = ("profile", "prefer", "checks", "small", "trust", "tools", "setup", "skill-install", "fix-links", "repos")  # these need no repo
NO_HANDOFF_ENV = f"{cli.NAME.upper()}_NO_HANDOFF"  # 1: run this install's own code even where a repo pins another
SOURCE = ("colony", "source")  # this computer's Colony checkout to run in place of the pin, in the local file only
# The origin a [colony] source checkout must fetch from, after a trailing .git is dropped: Colony's repo on GitHub.
SOURCE_ORIGINS = ("https://github.com/puffin-ai/puffin-colony", "git@github.com:puffin-ai/puffin-colony",
                  "ssh://git@github.com/puffin-ai/puffin-colony")
PIN = re.compile(r"^pin=(\S+)$", re.MULTILINE)  # the launcher's pin line, as guards.launcher writes it
NOTICE_FILE = "update-check.json"  # in the personal config folder: when the update notice last asked GitHub
NOTICE_EVERY = 24 * 3600  # seconds: the update notice asks GitHub at most once a day
NOTICE = True  # the tests turn the update notice off, so no test asks GitHub
TEMP_FOLDERS = (tempfile.gettempdir(), "/tmp")  # repos under these are throwaway: never remembered


def path() -> Path:
    """Where the remembered repos live: repos.json in the personal config folder."""
    from colony import profile
    return profile.config_home() / FILE


def read() -> dict:
    """The remembered repos and the default, empty when the file is missing or unreadable. A repo whose folder is gone
    is dropped, so a deleted clone or trial folder never lingers in the list."""
    data = wait.read_json(path(), {})
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("repos"), dict):
        data["repos"] = {}
    data["repos"] = {repo: entry for repo, entry in data["repos"].items() if Path(repo).is_dir()}
    return data


def throwaway(folder: Path) -> bool:
    """Whether a folder is under the system temp folder or /tmp, where test runs and trials make repos that are gone
    within the day, so remembering them would only fill the list."""
    for temp in TEMP_FOLDERS:
        try:
            if folder.resolve().is_relative_to(Path(temp).resolve()):
                return True
        except OSError:
            continue
    return False


def has_config(folder: Path) -> bool:
    """Whether a folder holds a Colony repo's .colony/colony.toml."""
    return (folder / cli.DIR / cli.CONFIG_NAME).is_file()


def top(root: Path) -> Path:
    """The folder to remember for a repo: the clone's main checkout when it has the config too, else `root`, so each
    worktree of one clone counts as that one repo."""
    from colony import folders
    main = folders.main_checkout(root)
    return (main if main and has_config(main) else root).resolve()


def remember(root: Path | None = None, now: datetime | None = None) -> None:
    """Record a repo, this one by default, and the time it was used. Best effort: a failure never stops the
    command."""
    try:
        folder = top(root or cli.repo_root())
        if throwaway(folder):
            return
        key = str(folder)
        now = now or datetime.now(timezone.utc)
        data = read()
        entry = data["repos"].get(key)
        last = entry.get("last_used", "") if isinstance(entry, dict) else ""
        try:
            if (now - datetime.fromisoformat(last)).total_seconds() < EVERY:
                return
        except (TypeError, ValueError):
            pass
        data["repos"][key] = {"last_used": now.isoformat(timespec="seconds")}
        wait.write_json(path(), data)
    except Exception:  # remembering is a convenience, and nothing in it may break a command
        pass


def in_checkout(folder: Path | None = None) -> bool:
    """Whether a folder, this one by default, is in a git checkout."""
    if folder is None:
        try:
            cli.repo_root()
        except cli.ColonyError:
            return False
        return True
    return bool(cli._out(["git", "-C", str(folder), "rev-parse", "--show-toplevel"]))


def choose() -> Path:
    """The repo to run in from outside one: $COLONY_REPO, else the default, else the only remembered repo that still
    has its config. Stops with a clear error when there is no clear pick."""
    named = os.environ.get(REPO_ENV, "")
    if named:
        folder = Path(named).expanduser().resolve()
        if not has_config(folder):
            raise cli.ColonyError(f"${REPO_ENV} is {named}, which has no {cli.DIR}/{cli.CONFIG_NAME}: point it at the "
                                  "top folder of a Colony repo")
        return folder
    data = read()
    default = data.get("default")
    if isinstance(default, str) and default:
        if not has_config(Path(default)):
            raise cli.ColonyError(f"the default repo, {default}, has no {cli.DIR}/{cli.CONFIG_NAME} any more: set "
                                  f"another with `{cli.NAME} repos default <path>`, or forget it with "
                                  f"`{cli.NAME} repos forget {default}`")
        return Path(default)
    alive = [Path(repo) for repo in data["repos"] if has_config(Path(repo))]
    if len(alive) == 1:
        return alive[0]
    if alive:
        listed = "\n".join(f"  {repo}" for repo in sorted(alive))
        raise cli.ColonyError(f"this folder is not in a git checkout, and {cli.NAME} knows {len(alive)} repos:\n"
                              f"{listed}\nrun it inside one, set one with `{cli.NAME} repos default <path>`, or set "
                              f"${REPO_ENV}")
    raise cli.ColonyError(f"run {cli.NAME} inside a clone of your repo: this folder is not in a git checkout. Run "
                          f"{cli.NAME} once inside the repo, and after that it works from any folder")


def launcher(root: Path) -> list[str] | None:
    """How to run the repo's pinned launcher, .colony/bin/colony, or None when it has none or it can't run here."""
    script = root / cli.DIR / "bin" / cli.NAME
    if not script.is_file():
        return None
    if portable.WINDOWS:  # a sh script, which Windows runs through Git's bash
        bash = portable.git_bash()
        return [bash, str(script)] if bash else None
    return [str(script)] if os.access(script, os.X_OK) else None


def run_there(argv: list[str]) -> int | None:
    """Outside a git checkout, for a command that needs a repo: pick one, say so, and move into it. Returns the exit
    code of the repo's launcher when it ran the command, or None when the command should carry on in this process
    (it is in a checkout already, needs no repo, or the repo has no launcher)."""
    if in_checkout():
        return None
    root = choose()
    if not in_checkout(root):
        raise cli.ColonyError(f"{root} is not a git checkout any more: run {cli.NAME} inside a clone of your repo")
    print(f"{cli.NAME}: not in a repo, so running in {root}", file=sys.stderr)
    os.chdir(root)
    command = launcher(root)
    if command is None:
        return None
    return subprocess.run([*command, *argv], cwd=root).returncode  # inside a checkout, so it never picks again


# Following the repo's pin


def pin(root: Path) -> str | None:
    """The version the repo's launcher pins, such as 0.7.1, or None when it has no launcher or no pin line."""
    try:
        text = (root / cli.DIR / "bin" / cli.NAME).read_text()
    except (OSError, UnicodeDecodeError):
        return None
    found = PIN.search(text)
    return found.group(1) if found else None


def launcher_cache() -> Path:
    """The folder the launchers install each pinned version into, as the launcher script names it."""
    from colony import guards
    return (Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / guards.PACKAGE).resolve()


def installed() -> tuple[str, str]:
    """How this colony was installed, and the command that updates it: `launcher` for a repo's pinned launcher, which
    the pin updates, `editable` for a clone, `pipx`, `uv` for uv tool, `npm`, or ("", "") when it can't tell."""
    from colony import guards
    prefix = Path(sys.prefix).resolve()
    if prefix.is_relative_to(launcher_cache()):
        return "launcher", ""
    source = Path(__file__).resolve().parent.parent  # a clone holds the package beside its pyproject.toml
    if (source / "pyproject.toml").is_file():
        return "editable", f"git -C {source} pull"
    if "pipx" in prefix.parts:
        return "pipx", f"pipx upgrade {guards.PACKAGE}"
    if {"uv", "tools"} <= set(prefix.parts):
        return "uv", f"uv tool upgrade {guards.PACKAGE}"
    found = shutil.which(cli.NAME)
    # npm's wrapper runs this through uvx. npm links it from node_modules, or on Windows writes colony.cmd beside the
    # node_modules folder that holds it.
    found = Path(found).resolve() if found else None
    if found and ("node_modules" in found.parts or (found.suffix.lower() == ".cmd" and (
            found.parent / "node_modules" / guards.PACKAGE).is_dir())):
        return "npm", f"npm install -g {guards.PACKAGE}@latest"
    return "", ""


def colony_repo(root: Path) -> bool:
    """Whether a checkout is a clone of Colony itself, where an editable install runs its own code."""
    try:
        project = (root / "pyproject.toml").read_text()
    except (OSError, UnicodeDecodeError):
        return False
    from colony import guards
    return (root / "colony" / "__init__.py").is_file() and f'name = "{guards.PACKAGE}"' in project


def source_setting(root: Path) -> str:
    """`[colony] source` from the main checkout's local file, or an empty string. No tracked file sets it, since a
    folder belongs to one computer, and a worktree's own local file never does, since an agent works in a worktree and
    could name its own code there."""
    from colony import configs, folders
    main = folders.main_checkout(root)
    local = main / cli.DIR / configs.LOCAL if main else None
    if local is None or not local.is_file():
        return ""
    try:
        table = configs.read(local).get(SOURCE[0])
    except (cli.ColonyError, OSError, UnicodeDecodeError):
        return ""
    value = table.get(SOURCE[1]) if isinstance(table, dict) else None
    return value.strip() if isinstance(value, str) else ""


def source(root: Path) -> tuple[Path | None, str]:
    """The Colony checkout this computer runs for the repo in place of its pin, and an empty note; or None and the one
    line that says why the pin runs instead, which is empty when no source is set."""
    named = source_setting(root)
    if not named:
        return None, ""
    folder = Path(named).expanduser()
    pinned = pin(root)
    instead = f"so this runs the pinned v{pinned}" if pinned else f"so this runs {cli.DISPLAY} v{__version__}"
    if not colony_repo(folder):
        return None, f"{cli.NAME}: [colony] source {named} is no {cli.DISPLAY} checkout, {instead}"
    origin = cli._out(["git", "-C", str(folder), "remote", "get-url", "origin"]).removesuffix(".git")
    if origin not in SOURCE_ORIGINS:
        return None, f"{cli.NAME}: [colony] source {named} is no clone of {SOURCE_ORIGINS[0]}, {instead}"
    branch = cli._out(["git", "-C", str(folder), "symbolic-ref", "--short", "HEAD"])
    if branch != "main":
        return None, f"{cli.NAME}: [colony] source {named} is on {branch or 'a detached HEAD'}, not main, {instead}"
    git = ["git", "-C", str(folder), "--no-replace-objects"]
    head = cli._out([*git, "rev-parse", "--verify", "--quiet", "HEAD"])
    if not head or head != cli._out([*git, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"]):
        return None, f"{cli.NAME}: [colony] source {named} is not at origin/main, {instead}"
    commit = pin_commit(pinned) if pinned else ""
    if not commit or subprocess.run([*git, "merge-base", "--is-ancestor", commit, "HEAD"],
                                    capture_output=True).returncode:
        return None, f"{cli.NAME}: [colony] source {named} is not built on the pinned release's commit, {instead}"
    return folder.resolve(), ""


def pin_commit(pinned: str) -> str:
    """The commit the pinned release was installed from, which uv records from GitHub in the install's
    direct_url.json, or "" when the install names none, such as before its first run."""
    for record in sorted((launcher_cache() / f"v{pinned}").glob("[Ll]ib/**/puffin_colony-*.dist-info/direct_url.json")):
        try:
            commit = json.loads(record.read_text()).get("vcs_info", {}).get("commit_id", "")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
            return commit
    return ""


def running_from(folder: Path) -> bool:
    """Whether this process runs the code of the checkout at `folder`."""
    return Path(__file__).resolve().parent.parent == folder.resolve()


def source_line(root: Path) -> str:
    """The code that runs for the repo on this computer, in one line, for `colony config` and the briefing."""
    folder, why = source(root)
    pinned = pin(root)
    release = f"the pinned v{pinned}" if pinned else f"{cli.DISPLAY} v{__version__}, with no pin"
    if folder is not None:
        commit = cli._out(["git", "-C", str(folder), "rev-parse", "--short", "HEAD"])
        return (f"Code: {folder.as_posix()} on main" + (f" at {commit}" if commit else "")
                + f", from [colony] source in {cli.DIR}/colony.local.toml; other computers run {release}.")
    if why:
        return f"Code: {release}. {why.removeprefix(f'{cli.NAME}: ')}."
    return f"Code: {release}."


def run_source(folder: Path, argv: list[str]) -> int:
    """Run the command with the checkout's code and this Python, which finds the checkout's package first."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(folder), os.environ.get("PYTHONPATH")]))}
    return subprocess.run([sys.executable, "-P", "-m", cli.NAME, *argv], env=env).returncode


def hand_off(argv: list[str]) -> int | None:
    """Inside a checkout whose launcher pins another version than this one: run the command through the launcher with
    the same arguments, so the repo's pin decides the version wherever colony runs. With `[colony] source` naming a
    Colony checkout on main, run that checkout's code instead (source). Returns the exit code of what ran, or None
    when the command should carry on in this process."""
    if os.environ.get(NO_HANDOFF_ENV, "") not in ("", "0"):
        return None
    try:
        root = cli.repo_root()
    except cli.ColonyError:
        return None  # outside a checkout, run_there picks a repo once the command is known
    pinned = pin(root)
    kind = installed()[0]
    if pinned is None or kind == "launcher":
        return None
    if kind == "editable" and colony_repo(root):
        return None
    folder, why = source(root)
    if folder is not None:  # the checkout's own process finds itself running from it, so it never loops
        return None if running_from(folder) else run_source(folder, argv)
    command = launcher(root)  # which says itself why the source can't run
    if command is None or (kind != "editable" and pinned == __version__):
        if why:
            print(why, file=sys.stderr)
        return None
    return subprocess.run([*command, *argv]).returncode  # the launcher's install matches the pin, so it never loops


def clone_of(repo: str, root: Path) -> Path | None:
    """This computer's clone of another repo, `repo` as owner/name, by its main checkout: the checkout
    `[colony] source` names for `root` (source_setting), else a remembered repo (read) whose origin is that repo on
    GitHub; None when Colony knows of none."""
    from colony import folders, freeze

    named = source_setting(root)
    folders_ = [Path(named).expanduser()] if named else []
    for folder in folders_ + [Path(found) for found in read()["repos"]]:
        if folder.is_dir() and freeze.github_repo(folder).lower() == repo.lower():
            return folders.main_checkout(folder) or folder
    return None


def worktrees_of(clone: Path) -> Path:
    """Another clone's worktrees folder: `[project] worktrees` in its own .colony/colony.toml, from the clone's
    folder when it is relative, else the default, .worktrees inside the clone."""
    from colony import configs, folders

    try:
        named = (configs.read(clone / cli.DIR / cli.CONFIG_NAME).get("project") or {}).get("worktrees")
    except (cli.ColonyError, OSError, UnicodeDecodeError, AttributeError):
        named = None
    folder = Path(named if isinstance(named, str) and named else folders.WORKTREES).expanduser()
    return folder if folder.is_absolute() else Path(os.path.normpath(clone / folder))


def repo_for() -> Path | None:
    """The repo a command runs for: the checkout it runs in, else the one it would pick from outside, else None."""
    try:
        return cli.repo_root()
    except cli.ColonyError:
        pass
    try:
        return choose()
    except cli.ColonyError:
        return None


def update_notice(now: float | None = None, latest=None) -> str:
    """One line when this install is older than the newest release on GitHub or the pin of the repo it runs for, with
    the command that updates it, at most once a day; else an empty string. Silent offline, inside a helper session,
    for a repo's launcher, and when it can't tell how it was installed. Best effort: nothing in it breaks a command."""
    from colony import guards, profile
    try:
        session = os.environ.get(cli.SESSION_ENV, "")
        if not NOTICE or (session and not cli.lead_named(session)):
            return ""
        here = guards.version_of(f"v{__version__}")
        update = installed()[1]
        if not update or here is None:
            return ""
        now = time.time() if now is None else now
        state = profile.config_home() / NOTICE_FILE
        last = wait.read_json(state, 0)
        if isinstance(last, (int, float)) and now - last < NOTICE_EVERY:
            return ""
        wait.write_json(state, now)  # the day counts from this check, online or not
        newest = (latest or guards.latest_release)()
        if not newest:
            return ""  # offline, or GitHub has no release tag
        root = repo_for()
        pinned = pin(root) if root else None
        ahead = [(tag, why) for tag, why in ((newest, "the newest release"), (f"v{pinned}", "this repo's pin"))
                 if (guards.version_of(tag) or ()) > here]
        if not ahead:
            return ""
        tag, why = max(ahead, key=lambda found: guards.version_of(found[0]))
        return f"{cli.NAME}: your {cli.DISPLAY} v{__version__} is older than {tag}, {why}: update it with `{update}`"
    except Exception:  # a notice is a convenience, and nothing in it may break a command
        return ""


# `colony repos`


def known() -> tuple[list[tuple[str, str, bool]], str]:
    """Each remembered repo as (path, last used, still has its config), the most recent first, and the default."""
    data = read()
    rows = [(repo, str(entry.get("last_used", "")) if isinstance(entry, dict) else "", has_config(Path(repo)))
            for repo, entry in data["repos"].items()]
    rows.sort(key=lambda row: row[1], reverse=True)
    default = data.get("default")
    return rows, default if isinstance(default, str) else ""


def used_ago(when: str, now: datetime | None = None) -> str:
    """When a repo was last used, such as `3 h ago`, or an empty string for a time it can't read."""
    try:
        seconds = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(when)).total_seconds()
    except (TypeError, ValueError):
        return ""
    return f"{cli.ago(max(seconds, 0))} ago"


def list_cmd(args) -> int:
    """`colony repos`: the remembered repos, the default marked, and any that are gone."""
    rows, default = known()
    if default and default not in [row[0] for row in rows]:
        rows.insert(0, (default, "", has_config(Path(default))))
    if not rows:
        print(f"No repos yet. Run {cli.NAME} once inside a repo, and it is remembered in {path()}.")
        return 0
    for repo, when, alive in rows:
        notes = [note for note in ("default" if repo == default else "",
                                   used_ago(when) and f"used {used_ago(when)}",
                                   "" if alive else f"gone: no {cli.DIR}/{cli.CONFIG_NAME}") if note]
        print(f"{'*' if repo == default else ' '} {repo}" + (f"  ({', '.join(notes)})" if notes else ""))
    if not default:
        print(f"No default. Set one with `{cli.NAME} repos default <path>`.")
    return 0


def default_cmd(args) -> int:
    """`colony repos default <path>`: the repo to run in from outside one, when $COLONY_REPO is not set."""
    folder = Path(args.path).expanduser().resolve()
    if not has_config(folder):
        raise cli.ColonyError(f"{folder} has no {cli.DIR}/{cli.CONFIG_NAME}: name the top folder of a Colony repo")
    data = read()
    data["default"] = str(folder)
    data["repos"].setdefault(str(folder), {"last_used": ""})
    wait.write_json(path(), data)
    print(f"Default repo: {folder}. {cli.NAME} runs there from any folder outside a repo.")
    return 0


def forget_cmd(args) -> int:
    """`colony repos forget <path>`: drop a remembered repo, and the default when it is that one."""
    data = read()
    given = Path(args.path).expanduser()
    matches = {str(given), str(given.resolve()), str(given.absolute())}
    found = [repo for repo in data["repos"] if repo in matches]
    was_default = data.get("default") in matches
    if not found and not was_default:
        raise cli.ColonyError(f"{args.path} is not a remembered repo: `{cli.NAME} repos` lists them")
    for repo in found:
        del data["repos"][repo]
    if was_default:
        data.pop("default", None)
    wait.write_json(path(), data)
    print(f"Forgot {found[0] if found else args.path}" + (", which was the default." if was_default else "."))
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `colony repos`, `repos default` and `repos forget`."""
    p = sub.add_parser("repos", help="list the repos colony remembers, which it runs in from outside a repo; set the "
                                     "default or forget one")
    p.set_defaults(run=list_cmd)
    actions = p.add_subparsers(dest="action", metavar="action")
    a = actions.add_parser("default", help="the repo to run in from outside one, when $COLONY_REPO is not set")
    a.add_argument("path", help="the repo's top folder, which holds .colony/colony.toml")
    a.set_defaults(run=default_cmd)
    a = actions.add_parser("forget", help="drop a remembered repo, and the default when it is that one")
    a.add_argument("path", help="the repo's folder, as `colony repos` lists it")
    a.set_defaults(run=forget_cmd)
