"""colony suppressions and colony hooks: the guards a repo keeps on its agents.

`colony suppressions` holds each file's count of lint and type suppressions to `.colony/suppressions.json`, a record
that only shrinks. `colony hooks install` merges Colony's hooks into `.claude/settings.json`, keeping the hooks already
there: the wait guard (hooks/wait_guard.py, copied into `.colony/hooks/`), which also holds the push, merge, ready and
kill guards; three that post a line on the coordination issue, `prompted` and `asking` when a builder waits on a
permission pop-up, and
`stopped` when a turn ends on an error; the prompt hook, `unread`, which shows a session the lines addressed to it
that it hasn't read, when it starts and before each prompt; `ended`, when a session ends; and `tasks`, at the end of
each turn, which tells a session when one of its background tasks stopped. The last two, `stopped` and `unread` also
keep the session ledger that `colony crash-report` and `colony resume` read (recover.py). Every mode installs them all.

A hook's line that can't post, because gh fails, waits in the outbox, ~/.colony/<project>/outbox.json, and the next
hook run or wait poll on the computer posts it, oldest first (flush_outbox), so it is never lost. So does a `colony
post` or `colony say` comment that GitHub's rate limit holds up, on its card (wait.keep_for_later). The prompt hook also
says, at most once a day, when the session runs without CLAUDE_CODE_RETRY_WATCHDOG, which Colony sets for its
sessions so a usage limit or a dropped connection never ends a turn for good.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from colony import __version__, cli, portable

LEDGER = "suppressions.json"  # in .colony/
GUARD = "wait_guard.py"  # in the package's hooks/, copied to .colony/hooks/
AGENT_GUARD = "agent_guard.py"  # the subagent guard, beside it (hooks/agent_guard.py, docs/safety.md)
AGENT_MATCHER = "Agent|Task"  # the tool that starts a subagent; Task in older Claude Code versions
ASKING_REPEAT = 600  # a builder posts at most one asking line per 10 minutes
ERROR_CODE = re.compile(r"[a-z_]{1,40}")
UNREAD_EVERY = 30  # with no wait running, the prompt hook reads GitHub itself at most once per 30 seconds
WAIT_FRESH = 60  # a wait whose last poll is under a minute old is running, and the prompt hook leaves GitHub to it
STALE_AFTER = 60  # unread lines from a read of GitHub older than this say how old they are
# Each hook's time budget in seconds (hook_budget), well inside the timeout Claude Code gives it: the prompt and tool
# hooks a few seconds, the session start, which prints the briefing, somewhat more. Past it a GitHub call gives up
# (wait.budget), and HARD_GRACE seconds later the hook ends itself with what it printed.
BUDGETS = {"unread": 3.0, "tool": 3.0, "tasks": 3.0, "ended": 3.0, "asking": 5.0, "stopped": 5.0, "turn": 5.0,
           "compact": 5.0, "end": 5.0, "start": 8.0}
HARD_GRACE = 2.0
HOOK_TIMEOUT = 20  # seconds Claude Code gives the prompt hook before it goes on without it
# Seconds Claude Code gives the wait guard. Claude Code runs a call whose hook runs past its timeout, so this sits
# above the guard's own deadline (wait_guard.DEADLINE), past which the guard refuses the call itself.
GUARD_TIMEOUT = 90
OUTBOX = "outbox"  # ~/.colony/<project>/outbox.json: the hooks' lines that failed to post, oldest first
WATCHDOG_ENV = "CLAUDE_CODE_RETRY_WATCHDOG"
WATCHDOG_EVERY = 24 * 3600  # the prompt hook says a session runs without the watchdog at most once a day
# The starter skills shipped in skills/ beside the role skills, which setup offers.
STARTER_SKILLS = ("diagnosing-bugs", "tdd", "code-review", "resolving-merge-conflicts", "retro", "implement-spec",
                  "prototype", "grill-me", "writing-for-agents", "git-guardrails", "sharpen", "reframe", "stretch")

PY = (".py", ".pyi")
JS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte", ".astro")
CSS = (".css", ".scss", ".sass", ".less")
JVM = (".java", ".kt", ".kts", ".scala")
# Each kind of suppression: its name in the record, its pattern, and the file endings it is read in.
KINDS = [(kind, re.compile(pattern), endings) for kind, pattern, endings in (
    ("noqa", r"(?i)#\s*(?:(?:ruff|flake8):\s*)?noqa\b", PY),  # ruff and flake8 take it in any case
    ("type-ignore", r"#\s*type:\s*ignore\b", PY),
    ("pyright-ignore", r"#\s*pyright:\s*ignore\b", PY),
    ("pylint-disable", r"#\s*pylint:\s*disable", PY),
    ("xfail", r"\bxfail\b", PY),
    ("test-skip", r"\bpytest\.(?:mark\.skip(?:if)?\b|skip\(|importorskip\()|\bunittest\.skip|@mark\.skip", PY),
    ("eslint-disable", r"\b(?:eslint|oxlint)-disable", JS),
    ("biome-ignore", r"biome-ignore", JS + CSS),
    ("ts-expect-error", r"@ts-expect-error", JS + CSS),
    ("ts-ignore", r"@ts-ignore", JS + CSS),
    ("ts-nocheck", r"@ts-nocheck", JS),
    ("test-skip", r"\b(?:test|it|describe|suite|setup|teardown|\w+Test)\.(?:skip|todo|fixme|skipIf)\b(?:\.each)?\s*\("
                  r"|\b(?:test|it|describe|suite)\(\s*[\"'`][^\"'`]*[\"'`]\s*,\s*\{[^}]*\b(?:skip|todo)\s*:", JS + CSS),
    ("stylelint-disable", r"stylelint-disable", JS + CSS),
    ("nolint", r"//\s*nolint\b", (".go",)),
    ("test-skip", r"\bt\.Skip(?:f|Now)?\(", (".go",)),
    ("allow", r"#!?\[allow\(", (".rs",)),
    ("test-skip", r"#\[ignore\b", (".rs",)),
    ("rubocop-disable", r"rubocop:disable", (".rb",)),
    ("suppress-warnings", r"@SuppressWarnings\b", JVM),
    ("test-skip", r"@(?:Disabled|Ignore)\b", JVM),
    ("swiftlint-disable", r"swiftlint:disable", (".swift",)),
    ("shellcheck-disable", r"shellcheck\s+disable", (".sh", ".bash", ".zsh")),
    ("pragma-warning", r"#pragma\s+warning\s+disable", (".cs",)),
)]

Counts = dict[str, dict[str, int]]  # path -> kind -> count, holding only the files and kinds that occur


def tracked_files(root: Path, paths: list[str]) -> list[str]:
    """The repo's tracked files under `paths` (the whole repo when empty), relative to its top."""
    run = subprocess.run(["git", "ls-files", "-z", "--", *paths], cwd=root, capture_output=True, text=True)
    if run.returncode:
        raise cli.ColonyError(f"git ls-files failed: {run.stderr.strip()[:200]}")
    return [path for path in run.stdout.split("\0") if path]


def count(root: Path, paths: list[str]) -> Counts:
    """Count each kind of suppression in each file."""
    counts: Counts = {}
    for path in paths:
        kinds = [(kind, pattern) for kind, pattern, endings in KINDS if path.lower().endswith(endings)]
        if not kinds or not (root / path).is_file():
            continue
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        found: Counter[str] = Counter()
        for kind, pattern in kinds:
            found[kind] += len(pattern.findall(text))
        kept = {kind: number for kind, number in sorted(found.items()) if number}
        if kept:
            counts[path] = kept
    return counts


def compare(counts: Counts, record: Counts) -> tuple[list[str], list[str]]:
    """The lines naming each count above its record, and each record a count fell below."""
    rises, falls = [], []
    for path in sorted(set(counts) | set(record)):
        now, recorded = counts.get(path, {}), record.get(path, {})
        for kind in sorted(set(now) | set(recorded)):
            seen, allowed = now.get(kind, 0), recorded.get(kind, 0)
            if seen > allowed:
                rises.append(f"{path}: {seen} {kind}, the record allows {allowed}")
            elif seen < allowed:
                falls.append(f"{path}: {seen} {kind}, the record holds {allowed}")
    return rises, falls


def shrink(counts: Counts, record: Counts) -> Counts:
    """Lower each record to today's count, never raising one or adding a file."""
    lowered: Counts = {}
    for path, recorded in record.items():
        kept = {kind: low for kind, allowed in recorded.items() if (low := min(allowed, counts.get(path, {}).get(kind, 0)))}
        if kept:
            lowered[path] = kept
    return lowered


def load_ledger(path: Path) -> Counts:
    """Read the record, `{"<path>": {"<kind>": <count>}}`."""
    try:
        record = json.loads(path.read_text())
    except ValueError as e:
        raise cli.ColonyError(f"{path} is not valid JSON ({e}): fix it, then run this again") from None
    if not isinstance(record, dict) or not all(isinstance(kinds, dict) for kinds in record.values()):
        raise cli.ColonyError(f'{path} must map each file to its counts, such as {{"src/a.py": {{"noqa": 1}}}}')
    return record


def save_ledger(path: Path, record: Counts) -> None:
    """Write the record in path order, one file's counts per group of lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = {name: dict(sorted(kinds.items())) for name, kinds in sorted(record.items())}
    path.write_text(json.dumps(ordered, indent=2) + "\n", newline="\n")


def suppressions(config: dict, args) -> int:
    """`colony suppressions [--update]`: fail when a file's count of a kind rises above the record, or falls below it
    until --update writes the lower count. --update never raises a count or adds a file; the first run records."""
    root = cli.repo_root()
    path = root / cli.DIR / LEDGER
    counts = count(root, tracked_files(root, list(config.get("suppressions", {}).get("paths", []))))
    total = sum(sum(kinds.values()) for kinds in counts.values())
    if not path.exists():
        if not args.update:
            raise cli.ColonyError(f"{cli.DIR}/{LEDGER} is missing: run `{cli.NAME} suppressions --update` to record "
                                  "today's counts")
        save_ledger(path, counts)
        print(f"recorded {total} suppressions in {len(counts)} files in {cli.DIR}/{LEDGER}")
        return 0
    record = load_ledger(path)
    rises, falls = compare(counts, record)
    if args.update and falls:
        save_ledger(path, shrink(counts, record))
        print(f"lowered {len(falls)} records in {cli.DIR}/{LEDGER}")
    for line in rises:
        print(f"RISE {line}")
    if rises:
        print("A suppression silences a check, and no agent weakens a check to make it pass: fix the finding, or ask "
              "the person.")
        return 1
    if falls and not args.update:
        for line in falls:
            print(f"FALL {line}")
        print(f"Run `{cli.NAME} suppressions --update` to lower the record.")
        return 1
    print(f"{total} suppressions in {len(counts)} files, none above the record.")
    return 0


def python_command(path: str, *args: str, root: str = "$CLAUDE_PROJECT_DIR") -> str:
    """A hook's shell command that runs a script under `root` with the first Python it finds, and skips a missing
    script."""
    run = " ".join(f'"{part}"' for part in ("$f", *args))
    return (f'f="{root}/{path}"; [ -f "$f" ] || exit 0; if python3 -V >/dev/null 2>&1; then exec python3 '
            f"{run}; elif python -V >/dev/null 2>&1; then exec python {run}; else exec py -3 {run}; fi")


# The identity colony keeps for a Claude Code session a person opened (cli.remember_identity): its hooks run too.
IDENTITY_FILE = "$HOME/.colony/sessions/${CLAUDE_CODE_SESSION_ID:-none}.json"
PLUGIN_BIN = '"${CLAUDE_PLUGIN_ROOT}/bin/colony"'  # the plugin's own `colony`: a hook's PATH lacks the plugin's bin/


def colony_command(action: str, program: str = cli.NAME) -> str:
    """A hook's shell command that runs `colony hooks <action>` in a Colony session, and skips every other one."""
    return (f'{{ [ -n "${cli.SESSION_ENV}" ] || [ -f "{IDENTITY_FILE}" ]; }} && command -v {program} >/dev/null 2>&1 || exit 0; '
            f'cd "$CLAUDE_PROJECT_DIR" && exec {program} hooks {action}')


def quiet_command(action: str, program: str = cli.NAME) -> str:
    """A hook's shell command that runs `colony hooks <action>` in a Colony session, skips every other one, and always
    exits 0: a UserPromptSubmit hook that exits 2 would erase the person's prompt."""
    return (f'{{ [ -n "${cli.SESSION_ENV}" ] || [ -f "{IDENTITY_FILE}" ]; }} && command -v {program} >/dev/null 2>&1 || exit 0; '
            f'cd "$CLAUDE_PROJECT_DIR" 2>/dev/null && {program} hooks {action}; exit 0')


def step_aside(marker: str, ready: str) -> str:
    """The start of a plugin hook's command: exit when the repo's settings carry the same hook from `colony hooks
    install`, found by its `marker`, and `ready` says that hook can run, so each hook runs once."""
    files = " ".join(f'"$CLAUDE_PROJECT_DIR/.claude/{name}"' for name in ("settings.json", "settings.local.json"))
    return f"{ready} && grep -qsF {shlex.quote(marker)} {files} && exit 0; "


LAUNCHER = f"{cli.DIR}/bin/{cli.NAME}"  # in a host repo: the launcher that runs the Colony version the repo pins
REPO_BIN = f'"$CLAUDE_PROJECT_DIR/{LAUNCHER}"'  # the launcher, as the repo's hooks run it


def path_command() -> str:
    """The repo's SessionStart hook that puts the launcher's folder first on the Bash tool's PATH, through the
    CLAUDE_ENV_FILE Claude Code runs before each Bash command, so a plain `colony` runs the repo's pin. On Windows,
    Git's bash gets the folder in its own form from cygpath, /c/..., since bash splits PATH at the colon of C:/..."""
    line = f'export PATH="%s/{cli.DIR}/bin:$PATH"\\n'
    return (f'[ -n "$CLAUDE_ENV_FILE" ] && [ -x {REPO_BIN} ] && {{ top=$CLAUDE_PROJECT_DIR; '
            f'! command -v cygpath >/dev/null 2>&1 || top=$(cygpath -u "$top"); '
            f"printf '{line}' \"$top\" >> \"$CLAUDE_ENV_FILE\"; }}; exit 0")


# The tools the guard reads before they run: every Bash call, Claude Code's file tools, which the file guard checks
# (wait_guard.FILE_TOOLS), and the GitHub tools that merge a pull request or commit straight onto a branch, which the
# merge guard checks (wait_guard.MCP_PR_MERGES and MCP_COMMITS).
GUARD_MATCHER = ("Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*__(merge_pull_request|merge_merge_request|merge_pr"
                 "|push_files|create_or_update_file|delete_file)")


def hook_entries(plugin: bool = False) -> list[tuple[str, str | None, dict, str]]:
    """Colony's hooks: (event, matcher, hook, the marker that finds the hook in a settings file). The repo's run the
    wait guard `colony hooks install` copies and the repo's launcher, and put the launcher on PATH. The `plugin`'s run
    the wait guard and `colony` from the plugin's own copy, and step aside where the repo's own copy of a hook can
    run. A marker matches a hook from before the launcher too, so an install updates it in place."""
    guard = f"colony/hooks/{GUARD}" if plugin else f"{cli.DIR}/hooks/{GUARD}"
    root = "${CLAUDE_PLUGIN_ROOT}" if plugin else "$CLAUDE_PROJECT_DIR"
    program = PLUGIN_BIN if plugin else REPO_BIN
    unread_hook = {"type": "command", "command": quiet_command("unread", program), "timeout": HOOK_TIMEOUT}
    agents = f"colony/hooks/{AGENT_GUARD}" if plugin else f"{cli.DIR}/hooks/{AGENT_GUARD}"
    entries = [
        ("PreToolUse", GUARD_MATCHER, {"type": "command", "command": python_command(guard, root=root),
                                        "timeout": GUARD_TIMEOUT}, guard),
        ("PreToolUse", AGENT_MATCHER, {"type": "command", "command": python_command(agents, root=root)}, agents),
        ("PermissionRequest", None,
         {"type": "command", "command": colony_command("prompted", program), "async": True}, "hooks prompted"),
        ("Notification", "permission_prompt",
         {"type": "command", "command": colony_command("asking", program), "async": True}, "hooks asking"),
        ("StopFailure", None, {"type": "command", "command": colony_command("stopped", program), "async": True},
         "hooks stopped"),
        ("UserPromptSubmit", None, unread_hook, "hooks unread"),
        ("SessionStart", None, dict(unread_hook), "hooks unread"),
        ("SessionStart", None, {"type": "command", "command": build_note_command()}, BUILD_NOTE_MARK),
        ("SessionEnd", None, {"type": "command", "command": quiet_command("ended", program), "timeout": HOOK_TIMEOUT},
         "hooks ended"),
        ("Stop", None, {"type": "command", "command": quiet_command("tasks", program), "timeout": HOOK_TIMEOUT},
         "hooks tasks"),
    ]
    from colony import boot  # the startup routine, the automatic handover, and the approvals hook (boot.py)

    if not plugin:
        return [*entries, ("SessionStart", None, {"type": "command", "command": path_command()}, "CLAUDE_ENV_FILE"),
                *boot.hook_entries(program)]
    entries += boot.hook_entries(program)
    # The repo's guards need only their copied scripts, and its other hooks need its launcher.
    launcher = f"[ -x {REPO_BIN} ]"

    def ready(marker: str) -> str:
        script = marker.rsplit("/", 1)[-1]
        return f'[ -f "$CLAUDE_PROJECT_DIR/{cli.DIR}/hooks/{script}" ]' if script in (GUARD, AGENT_GUARD) else launcher

    return [(event, matcher, {**hook, "command": step_aside(marker, ready(marker)) + hook["command"]}, marker)
            for event, matcher, hook, marker in entries]


PLUGIN_HOOKS = "hooks/hooks.json"  # in the package: the plugin's hooks (.claude-plugin/plugin.json names it)


def plugin_hooks() -> dict:
    """The plugin's hooks file: the hooks `colony hooks install` writes, in the hooks.json form Claude Code reads
    from a plugin. tests/test_plugin.py keeps the shipped file equal to it."""
    hooks: dict[str, list] = {}
    for event, matcher, hook, _ in hook_entries(plugin=True):
        hooks.setdefault(event, []).append({**({"matcher": matcher} if matcher else {}), "hooks": [hook]})
    hooks["SessionStart"].append({"hooks": [{"type": "command", "command": first_run_command()}]})
    return {"description": f"{cli.DISPLAY}'s hooks, the ones `{cli.NAME} hooks install` writes, and its first run",
            "hooks": hooks}


UV_INSTALLER = "https://astral.sh/uv/install.sh"  # Astral's official installer, which puts uv in ~/.local/bin
UV_HOME_BIN = "$HOME/.local/bin/uv"  # where that installer puts uv, which bin/colony looks in too
UV_INSTALL = (f"if command -v curl >/dev/null 2>&1; then curl -LsSf {UV_INSTALLER}; else wget -qO- {UV_INSTALLER}; fi "
              "2>/dev/null | sh >/dev/null 2>&1")
PACKAGE = "puffin-colony"
GITHUB = "https://github.com/puffin-ai/puffin-colony"


BUILD_NOTE_MARK = "colony-build-note"  # finds the hook in a settings file
BUILD_NOTE = ("The person set this repo up so that Colony builds and reviews every change: `colony build` runs a "
              "builder, the checks and an independent reviewer, and opens the pull request. Do not edit code, commit, "
              "push or open a pull request in this session. For the person's request, run `colony build "
              "--last-request` once, as a background command, and wait for its last line: ready, blocked or needs "
              "the person. Colony reads the person's message itself, word for word, and fetches the base itself: "
              "write no plan and retype nothing. Add `--base <branch>` only when the person names the branch the pull "
              "request goes into. If a permission check refuses the command, do not retry it or work around it: "
              "show the person the exact command and ask them to run it themselves by typing it after `!`.")


def build_note_command() -> str:
    """The SessionStart hook that tells every session in a repo with `[build] builders = "headless"` that changes go
    through `colony build`, the person's own included, since a session given a task does it itself otherwise and
    Colony's briefing comes only after `colony` runs. Colony's own build sessions ($COLONY_BUILD) skip it. The local
    file's `builders` wins over the tracked one's. A plain shell check, so it costs no Python start."""
    event = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": BUILD_NOTE}}
    key = "^[[:space:]]*builders[[:space:]]*="
    return (f'[ -n "${cli.BUILD_ENV}" ] && exit 0; cd "$CLAUDE_PROJECT_DIR" 2>/dev/null || exit 0; '
            f'f={cli.DIR}/colony.local.toml; grep -qsE "{key}" "$f" || f={cli.DIR}/colony.toml; '
            f'grep -qsE "{key}[[:space:]]*[\\"\']headless" "$f" || exit 0; '
            f"printf '%s\\n' {shlex.quote(json.dumps(event))}; exit 0 # {BUILD_NOTE_MARK}")


def first_run_command() -> str:
    """The plugin's SessionStart hook: the plugin's bin/colony runs Colony through uv, so when the computer has no uv,
    install it with Astral's official installer and say so in one line. With uv in place it says nothing, and it
    always exits 0."""
    def say(message: str) -> str:
        event = {"systemMessage": message,
                 "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": message}}
        return f"printf '%s\\n' {shlex.quote(json.dumps(event))}"
    installed = say(f"{cli.DISPLAY} installed uv, which runs the {cli.NAME} command, with Astral's installer "
                    f"({UV_INSTALLER}).")
    failed = say(f"{cli.DISPLAY} could not install uv, which runs the {cli.NAME} command: install it from "
                 f"https://docs.astral.sh/uv/ and start a new session.")
    have_uv = f'command -v uv >/dev/null 2>&1 || [ -x "{UV_HOME_BIN}" ]'
    return f"{have_uv} && exit 0; {UV_INSTALL}; if {have_uv}; then {installed}; else {failed}; fi; exit 0"


def launcher(pin: str = __version__) -> str:
    """The repo's .colony/bin/colony: run Colony `pin` from its tag on GitHub, installed through uv once per computer
    into a cache folder per version and run from there, so a run costs one Python start. It installs uv when the
    computer has none, saying so, and puts its own folder first on PATH for the commands Colony starts. In the main
    checkout, where every session on the computer runs, it runs the pin of origin's `[project] base` branch when that
    one is newer, so a base branch nobody pulled there never runs an old release: card #4020, whose `colony take`
    refusals came from a dev checkout two releases behind origin's, without the fix that took them. With
    `[colony] source` in the main checkout's local file naming a clone of Colony's GitHub repo on main, at
    origin/main and holding the commit uv recorded for the pin, it runs that checkout's code with the pinned install's Python, and otherwise says in one line why the pin runs (repos.source)."""
    from colony import configs, repos
    return f'''#!/bin/sh
# {cli.DISPLAY}'s launcher, which `{cli.NAME} hooks install` writes and `{cli.NAME} upgrade` moves. This repo runs
# the {cli.DISPLAY} version pinned below, from its tag on GitHub, installed once per computer under
# ~/.cache/{PACKAGE}/.
pin={pin}
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
PATH="$here:$PATH"; export PATH
# The main checkout runs its base branch's pin on origin when that one is newer, since every session on the computer
# runs from it and its own branch, such as a dev nobody pulls, can lag the base by releases. A worktree keeps its own.
common=$(git -C "$here" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
if [ -n "$common" ] && [ "$common" = "$(git -C "$here" rev-parse --path-format=absolute --git-dir 2>/dev/null)" ]; then
    base=$(sed -n "/^\\[project\\]/,/^\\[/s/^[[:space:]]*base[[:space:]]*=[[:space:]]*[\\"']\\([^\\"']*\\)[\\"'].*/\\1/p" "$common/../{cli.DIR}/{cli.CONFIG_NAME}" 2>/dev/null | head -n 1)
    newer=
    # Git for Windows' shell reads <ref>:<path> as a list of paths to convert, unless told not to.
    [ -n "$base" ] && newer=$(MSYS_NO_PATHCONV=1 git --git-dir="$common" cat-file -p "refs/remotes/origin/$base:{LAUNCHER}" 2>/dev/null | sed -n 's/^pin=\\([0-9][0-9]*\\.[0-9][0-9]*\\.[0-9][0-9]*\\)$/\\1/p' | head -n 1)
    if [ -n "$newer" ] && awk -v a="$pin" -v b="$newer" 'BEGIN {{ split(a, x, "."); split(b, y, "."); for (i = 1; i <= 3; i++) if (y[i] + 0 != x[i] + 0) exit !(y[i] + 0 > x[i] + 0); exit 1 }}'; then
        pin=$newer
    fi
fi
cache="${{XDG_CACHE_HOME:-$HOME/.cache}}/{PACKAGE}/v$pin"
py="$cache/bin/python"; [ -x "$py" ] || py="$cache/Scripts/python.exe"
if [ ! -x "$py" ]; then
    uv=$(command -v uv) || uv="{UV_HOME_BIN}"
    if [ ! -x "$uv" ]; then
        echo "{cli.NAME}: installing uv, which runs {cli.DISPLAY}, with Astral's installer ({UV_INSTALLER})" >&2
        {UV_INSTALL}
        [ -x "$uv" ] || {{ echo "{cli.NAME}: uv did not install: see https://docs.astral.sh/uv/" >&2; exit 127; }}
    fi
    echo "{cli.NAME}: fetching {cli.DISPLAY} v$pin for this repo, once per computer" >&2
    mkdir -p "$(dirname -- "$cache")" && tmp="$cache.$$" && unset VIRTUAL_ENV &&
        "$uv" venv -q --relocatable --python ">=3.11" "$tmp" &&
        VIRTUAL_ENV="$tmp" "$uv" pip install -q "{PACKAGE} @ git+{GITHUB}@v$pin" ||
        {{ rm -rf "$tmp"; echo "{cli.NAME}: could not install {cli.DISPLAY} v$pin" >&2; exit 1; }}
    mv "$tmp" "$cache" 2>/dev/null || rm -rf "$tmp"  # a run beside this one got there first
    py="$cache/bin/python"; [ -x "$py" ] || py="$cache/Scripts/python.exe"
fi
# This computer may run a {cli.DISPLAY} checkout's main in place of the pin: [colony] source in the main checkout's
# {cli.DIR}/{configs.LOCAL}, never a worktree's, where an agent works. When the folder is no clone of {cli.DISPLAY}'s
# repo on GitHub, is off main, is not at origin/main, or lacks the pinned release's commit, it says so and runs the pin.
src=
local="$common/../{cli.DIR}/{configs.LOCAL}"
if [ -n "$common" ] && [ -f "$local" ]; then
    src=$(sed -n "/^\\[colony\\]/,/^\\[/s/^[[:space:]]*source[[:space:]]*=[[:space:]]*[\\"']\\([^\\"']*\\)[\\"'].*/\\1/p" "$local" | tail -n 1)
fi
if [ -n "$src" ]; then
    named=$src
    case $src in "~"/*) src="$HOME${{src#\\~}}" ;; esac
    origin=$(git -C "$src" remote get-url origin 2>/dev/null); origin=${{origin%.git}}
    if [ ! -f "$src/{cli.NAME}/__init__.py" ] || ! grep -q 'name = "{PACKAGE}"' "$src/pyproject.toml" 2>/dev/null; then
        echo "{cli.NAME}: [colony] source $named is no {cli.DISPLAY} checkout, so this runs the pinned v$pin" >&2; src=
    elif {" && ".join(f'[ "$origin" != {shlex.quote(url)} ]' for url in repos.SOURCE_ORIGINS)}; then
        echo "{cli.NAME}: [colony] source $named is no clone of {repos.SOURCE_ORIGINS[0]}, so this runs the pinned v$pin" >&2; src=
    else
        branch=$(git -C "$src" symbolic-ref --short HEAD 2>/dev/null)
        head=$(git -C "$src" --no-replace-objects rev-parse --verify --quiet HEAD 2>/dev/null)
        # The commit the pin was installed from, which uv recorded from GitHub, must be in the checkout's history.
        built=$(sed -n 's/.*"commit_id": *"\\([0-9a-f]\\{{40\\}}\\)".*/\\1/p' "$cache"/[Ll]ib/*/puffin_colony-*.dist-info/direct_url.json "$cache"/[Ll]ib/*/*/puffin_colony-*.dist-info/direct_url.json 2>/dev/null | head -n 1)
        if [ "$branch" != main ]; then
            echo "{cli.NAME}: [colony] source $named is on ${{branch:-a detached HEAD}}, not main, so this runs the pinned v$pin" >&2; src=
        elif [ -z "$head" ] || [ "$head" != "$(git -C "$src" --no-replace-objects rev-parse --verify --quiet refs/remotes/origin/main 2>/dev/null)" ]; then
            echo "{cli.NAME}: [colony] source $named is not at origin/main, so this runs the pinned v$pin" >&2; src=
        elif [ -z "$built" ] || ! git -C "$src" --no-replace-objects merge-base --is-ancestor "$built" HEAD 2>/dev/null; then
            echo "{cli.NAME}: [colony] source $named is not built on the pinned release's commit, so this runs the pinned v$pin" >&2; src=
        fi
    fi
fi
unset VIRTUAL_ENV
if [ -n "$src" ]; then  # the checkout's package comes ahead of the pinned one; Windows' Python reads C:/...;...
    sep=:
    command -v cygpath >/dev/null 2>&1 && src=$(cygpath -m "$src") && sep=";"
    PYTHONPATH="$src${{PYTHONPATH:+$sep$PYTHONPATH}}"; export PYTHONPATH
fi
exec "$py" -P -m {cli.NAME} "$@"
'''


def merge_hooks(path: Path) -> tuple[list[str], list[str]]:
    """Merge Colony's hooks into a Claude Code settings file, keeping every other key and every hook already there,
    and return the events whose hook was added and those whose hook was brought up to date.

    A Colony hook already in the file, found by its marker, is updated in place, and so is the matcher of a group that
    holds that hook alone, such as the guard's, which once read Bash calls only. A file that is not a JSON object with
    a `hooks` object of lists is left as it is, with an error that says so.
    """
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except ValueError as e:
            raise cli.ColonyError(f"{path} is not valid JSON ({e}): fix it, then run this again") from None
    if not isinstance(data, dict) or not isinstance(data.setdefault("hooks", {}), dict):
        raise cli.ColonyError(f"{path} must hold a JSON object with a hooks object: fix it, then run this again")
    added, updated = [], []
    for event, matcher, hook, marker in hook_entries():
        groups = data["hooks"].setdefault(event, [])
        if not isinstance(groups, list):
            raise cli.ColonyError(f"{path}: hooks.{event} must be a list: fix it, then run this again")
        mine = [(group, entry) for group in groups if isinstance(group, dict) for entry in group.get("hooks", [])
                if isinstance(entry, dict) and marker in str(entry.get("command", ""))]
        if not mine:
            groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [hook]})
            added.append(event)
            continue
        stale = False
        for group, entry in mine:
            if entry != hook:
                entry.clear()
                entry.update(hook)
                stale = True
            if matcher and group.get("matcher") != matcher and len(group.get("hooks", [])) == 1:
                group["matcher"] = matcher  # a group that also holds the person's own hooks keeps its matcher
                stale = True
        if stale:
            updated.append(event)
    if added or updated:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", newline="\n")
    return list(dict.fromkeys(added)), list(dict.fromkeys(updated))  # SessionStart carries two of Colony's hooks


# Under headless builds, the lead's one command, which auto mode's classifier refused in two live runs of trial 5
# (an agent-written plan) and allowed in two (`--last-request`): with this narrow rule, set up by the person who turns
# headless builds on, it never waits on that judgement. The builders and reviewers it starts still run in auto mode.
BUILD_ALLOW = "Bash(colony build:*)"


def allow_build(path: Path) -> bool:
    """Add BUILD_ALLOW to the settings file's permissions.allow, keeping everything else; False when it was there."""
    data = json.loads(path.read_text()) if path.exists() else {}
    allow = data.setdefault("permissions", {}).setdefault("allow", [])
    if BUILD_ALLOW in allow:
        return False
    allow.append(BUILD_ALLOW)
    path.write_text(json.dumps(data, indent=2) + "\n", newline="\n")
    return True


def install(config: dict, args) -> int:
    """`colony hooks install`: merge Colony's hooks into .claude/settings.json, copy the wait guard and the subagent
    guard into .colony/hooks/, and write the launcher, .colony/bin/colony, pinned to this version. Every mode gets the
    same hooks."""
    root = cli.repo_root()
    if not args.dry_run and config.get("project", {}).get("worktrees"):
        from colony import folders  # setup's step: a worktrees folder inside the repo stays out of `git status`

        folders.keep_out(config["project"]["worktrees"], folders.main_checkout(root))
    # --local writes this machine's settings.local.json, which git ignores, so the hooks don't reach a CI job.
    name = "settings.local.json" if getattr(args, "local", False) else "settings.json"
    settings, guard = root / ".claude" / name, root / cli.DIR / "hooks" / GUARD
    events = ", ".join(dict.fromkeys(event for event, *_ in hook_entries()))
    if args.dry_run:
        print(f"hooks plan for {root}:")
        print(f"  .claude/{name}: merge the {events} hooks, keeping every hook already there")
        print(f"  {cli.DIR}/hooks/{GUARD}: the wait guard, copied from the package")
        print(f"  {cli.DIR}/hooks/{AGENT_GUARD}: the subagent guard, copied from the package")
        print(f"  {LAUNCHER}: the launcher, pinned to {cli.DISPLAY} {__version__}")
        print("Nothing ran.")
        return 0
    added, updated = merge_hooks(settings)
    from colony import build

    if build.headless_on(config) and allow_build(settings):
        added.append(f"permissions.allow {BUILD_ALLOW}")
    agents = root / cli.DIR / "hooks" / AGENT_GUARD
    for path, text in ((guard, resources.files(__package__).joinpath("hooks", GUARD).read_text()),
                       (agents, resources.files(__package__).joinpath("hooks", AGENT_GUARD).read_text()),
                       (root / LAUNCHER, launcher())):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, newline="\n")
        path.chmod(0o755)
    done = f"added {', '.join(added) or 'nothing'}" + (f", updated {', '.join(updated)}" if updated else "")
    print(f"wrote .claude/{name}: {done}, and kept every hook already there")
    print(f"wrote {cli.DIR}/hooks/{GUARD}")
    print(f"wrote {cli.DIR}/hooks/{AGENT_GUARD}")
    print(f"wrote {LAUNCHER}, pinned to {cli.DISPLAY} {__version__}")
    return 0


def version_of(tag: str) -> tuple[int, ...] | None:
    """A release tag's version as numbers, such as (0, 4, 0) for v0.4.0, or None for any other tag."""
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    return tuple(int(part) for part in match.groups()) if match else None


def latest_release() -> str | None:
    """The newest release tag on GitHub, such as v0.4.0, or None when git can't reach it within a few seconds."""
    try:
        run = portable.run_within(["git", "ls-remote", "--tags", "--refs", GITHUB, "v*"], UPGRADE_TIMEOUT,
                                  capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    tags = [line.rsplit("refs/tags/", 1)[-1] for line in run.stdout.splitlines()] if not run.returncode else []
    releases = [tag for tag in tags if version_of(tag)]
    return max(releases, key=version_of) if releases else None


UPGRADE_EVERY = 24 * 3600  # the lead's note on a newer release shows at most once a day
UPGRADE_TIMEOUT = 5  # seconds the background read may spend asking GitHub for the tags
RELEASES = "newest-release.txt"  # in wait.gh_home(): the newest release tag the background read found, or nothing


def known_release(now: float | None = None) -> str | None:
    """The newest release tag as the background read (keep_releases) found it under UPGRADE_EVERY ago, "" when it
    found none or couldn't reach GitHub, or None when there is no such read yet: then it starts one, which the prompt
    hook never waits for."""
    from colony import wait

    path = wait.gh_home() / RELEASES
    try:
        if (time.time() if now is None else now) - path.stat().st_mtime < UPGRADE_EVERY:
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    detach("keep_releases")
    return None


def keep_releases() -> None:
    """The background half of the lead's upgrade note: ask GitHub for the newest release tag (latest_release) and keep
    it, or nothing, for known_release."""
    from colony import wait

    tag = latest_release() or ""
    path = wait.gh_home() / RELEASES
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}")
    part.write_text(tag + "\n", newline="\n")
    os.replace(part, path)


def detach(function: str) -> None:
    """Run one of this module's functions in a process of its own that the hook never waits for, in its own session
    with no output: the network half of a hook's work. A failure to start it says so on stderr."""
    package = str(Path(__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))}
    try:
        portable.start_group([sys.executable, "-c", f"from colony import guards; guards.{function}()"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    except OSError as e:
        print(f"{cli.NAME}: {function} did not start: {e}", file=sys.stderr)


def upgrade_note(config: dict, now: float | None = None, latest=None) -> str:
    """The lead's line when a newer Colony release than the running one, the repo's pin, exists, with a link to what
    changed, at most once a day per project, else an empty string. The day counts from the last check. The tag comes
    from `latest`, else from the background read (known_release): while that runs, the note waits for a later
    prompt, so the prompt hook never asks GitHub itself."""
    from colony import wait

    now = time.time() if now is None else now
    path = wait.state_path(config["project"]["name"], "upgrade-check")
    last = wait.read_json(path, 0)
    if isinstance(last, (int, float)) and now - last < UPGRADE_EVERY:
        return ""
    tag = latest() if latest else known_release()
    if tag is None:
        return ""
    wait.write_json(path, now)
    if not tag or version_of(tag) <= version_of(f"v{__version__}"):
        return ""
    return (f"{cli.DISPLAY} {tag} is out, and this repo pins v{__version__}; what changed: {GITHUB}/blob/{tag}/"
            f"CHANGELOG.md. `{cli.NAME} upgrade` moves the pin on a branch, ready for a PR.")


def upgrade(config: dict, args) -> int:
    """`colony upgrade`: on a new branch, move the launcher's pin to the newest release, have that release refresh
    the files Colony copied into the repo (`colony upgrade --refresh`), and commit, ready for a PR."""
    from colony import merge

    from colony import configs, repos

    root = cli.repo_root()
    if args.refresh and args.dry_run:
        install(config, argparse.Namespace(dry_run=True, local=False))  # prints the hooks plan, writes nothing
        print(f"  the role skills in .claude/skills/ copied again from the package, and old settings in {cli.DIR}/ "
              "migrated. Nothing ran.")
        return 0
    if args.refresh:
        install(config, argparse.Namespace(dry_run=False, local=False))
        present = [name for name in cli.ROLE_SKILLS if (root / ".claude" / "skills" / name).is_dir()]
        if present:
            print("wrote", ", ".join(cli.copy_skills(root, present)[0]))
        for line in configs.refresh(root):  # old settings migrated, and the local file kept out of git
            print(line)
        return 0
    tag = args.to or latest_release()
    if not tag or not version_of(tag):
        raise cli.ColonyError(f"no release tag found at {GITHUB}: check the network, or pass --to v<version>")
    if version_of(tag) <= version_of(f"v{__version__}"):
        print(f"{cli.DISPLAY} v{__version__} is the newest release, so the pin stays.")
        return 0
    branch = f"{cli.NAME}/upgrade-{tag}"
    if args.dry_run:
        print(f"upgrade plan: on a new branch {branch}, pin {LAUNCHER} to {tag}, run `{cli.NAME} upgrade --refresh` "
              f"under it to refresh the copied files, and commit. Nothing ran.")
        return 0
    for line in configs.keep_local_edits(root):  # a person's own setting moves into the local file, never lost
        print(line)
    if changes := merge._git(root, "status", "--porcelain"):
        raise cli.ColonyError("the working tree has changes: commit or set them aside, then upgrade"
                              + configs.upgrade_hint(changes))
    merge._git(root, "switch", "-c", branch)
    (root / LAUNCHER).parent.mkdir(parents=True, exist_ok=True)  # a repo from before the launcher has no bin/ yet
    (root / LAUNCHER).write_text(launcher(tag.removeprefix("v")), newline="\n")
    (root / LAUNCHER).chmod(0o755)
    command = repos.launcher(root)  # on Windows through Git's bash, which runs the sh launcher
    if command is None:
        raise cli.ColonyError(f"{tag} can't run {LAUNCHER} on this computer: on Windows it runs through Git for "
                              f"Windows' bash, which wasn't found. {branch} holds the new pin, uncommitted")
    refresh = subprocess.run([*command, "upgrade", "--refresh"], cwd=root)
    if refresh.returncode:
        raise cli.ColonyError(f"{tag} could not refresh the copied files: {branch} holds the new pin, uncommitted")
    merge._git(root, "add", "-A", "--", *(name for name in (cli.DIR, ".claude") if (root / name).exists()))
    merge._git(root, "commit", "-q", "-m", f"chore({cli.NAME}): upgrade {cli.DISPLAY} to {tag}")
    print(f"{branch} pins {tag}, with the copied files refreshed: push it and open a PR.")
    return 0


def hook_event() -> dict:
    """The JSON event Claude Code passes a hook on stdin, or an empty one when stdin holds no JSON object."""
    try:
        event = {} if sys.stdin.isatty() else json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}
    return event if isinstance(event, dict) else {}


@contextmanager
def hook_budget(event: str, *command: str):
    """Run a hook under its time budget, BUDGETS[event]: every GitHub call in it gives up at the budget's end
    (wait.budget), so no hook waits on the network, a rate limit or the shared copy's lock. When this process is the
    hook itself, `colony <command>`, it also ends itself HARD_GRACE seconds past the budget with what it printed, exit
    0, whatever else it waits on, so Claude Code never cancels it at its own timeout."""
    from colony import wait

    seconds = BUDGETS[event]
    timer = None
    if command and sys.argv[1:1 + len(command)] == list(command):
        timer = threading.Timer(seconds + HARD_GRACE, hard_stop, args=(" ".join(command), seconds))
        timer.daemon = True
        timer.start()
    try:
        with wait.budget(seconds):
            yield
    finally:
        if timer is not None:
            timer.cancel()


def hard_stop(command: str, seconds: float) -> None:
    """End a hook that ran past its budget: say so on stderr, keep what it printed, and exit 0."""
    try:
        print(f"{cli.NAME} {command}: stopped at its {seconds:g} s time budget, with what it had", file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(0)


def outbox_path(config: dict) -> Path:
    """The outbox: ~/.colony/<project>/outbox.json."""
    from colony import wait

    return wait.state_path(config["project"]["name"], OUTBOX)


@contextmanager
def outbox_lock(config: dict, block: bool = True, suffix: str = ".lock"):
    """Hold the outbox's flush lock, and yield whether it is held: a flush that finds another one running skips. With
    suffix `.edit.lock`, the lock on the file's contents, which only a read and write of the file holds, never a
    post, so a hook that keeps a line never waits on GitHub behind a flush."""
    path = outbox_path(config).with_suffix(suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle, portable.lock(handle, block) as got:
        yield got


def read_outbox(config: dict) -> list[dict]:
    """The outbox's lines, each `{to, line, at}` and the `card` it goes on, if any, oldest first; an unreadable entry is
    left out."""
    from colony import wait

    items = wait.read_json(outbox_path(config), [])
    return [item for item in items if isinstance(item, dict) and item.get("to") and item.get("line")] \
        if isinstance(items, list) else []


def write_outbox(config: dict, items: list[dict]) -> None:
    """Write the outbox whole, or remove it when it is empty."""
    from colony import wait

    if items:
        wait.write_json(outbox_path(config), items)
    else:
        outbox_path(config).unlink(missing_ok=True)


# What a post that GitHub or gh refused raises: its line waits in the outbox. Any other ColonyError, such as a line
# that holds a secret, would fail again, so its line is never kept.
POST_FAILURES = (OSError, ValueError, KeyError, subprocess.SubprocessError)


def flush_outbox(config: dict) -> int:
    """Post the outbox's lines, oldest first, and return how many posted. The first that fails again stays, with every
    later one, for the next hook run or wait poll. It never raises, and skips while another flush runs. A line kept
    while it posts stays, after the ones it didn't post."""
    from colony import transport, wait

    try:
        if not outbox_path(config).exists():
            return 0
        with outbox_lock(config, block=False) as held:
            if not held:
                return 0
            items, sent = read_outbox(config), 0
            for item in items:
                try:
                    card = item.get("card")
                    transport.send(config, item["to"], item["line"],
                                   card=card if isinstance(card, int) and not isinstance(card, bool) else None)
                except (wait.GhError, *POST_FAILURES) as e:
                    print(f"{cli.NAME}: {len(items) - sent} lines wait in the outbox, {outbox_path(config)}: {e}",
                          file=sys.stderr)
                    break
                except cli.ColonyError as e:
                    print(f"{cli.NAME}: an outbox line can never post, and is dropped: {e}", file=sys.stderr)
                sent += 1
            with outbox_lock(config, suffix=".edit.lock"):
                done = items[:sent]
                write_outbox(config, [item for item in read_outbox(config) if item not in done])
            return sent
    except (OSError, ValueError, KeyError) as e:
        print(f"{cli.NAME}: the outbox was not read: {e}", file=sys.stderr)
        return 0


def keep_in_outbox(config: dict, to: str, line: str, card: int | None = None) -> None:
    """Add a line to the end of the outbox, for issue `card`, or for the coordination issue or board when None
    (transport.send)."""
    item = {"to": to, "line": line, "at": time.time(), **({"card": int(card)} if card is not None else {})}
    with outbox_lock(config, suffix=".edit.lock"):
        write_outbox(config, [*read_outbox(config), item])


def post(config: dict, to: str, sentence: str, sender: str) -> int:
    """Post `for <to>: <sentence> (from <sender>)` on the coordination issue, where the lead's wait reads it, through
    transport.send, after the outbox's older lines. A line gh can't post, or one behind lines still waiting, goes to
    the end of the outbox."""
    from colony import transport, wait

    line = f"for {to}: {sentence} (from {sender})"
    flush_outbox(config)
    try:
        if read_outbox(config):
            raise wait.GhError("older lines still wait to post")
        number = transport.send(config, to, line)
    except (wait.GhError, *POST_FAILURES) as e:
        try:
            keep_in_outbox(config, to, line)
        except OSError as kept:
            print(f"{cli.NAME} hooks: the line was not posted: {e}, nor kept: {kept}", file=sys.stderr)
            return 1
        print(f"{cli.NAME} hooks: the line was not posted: {e}. It waits in {outbox_path(config)}, and the next hook "
              f"or wait posts it.", file=sys.stderr)
        return 1
    except cli.ColonyError as e:
        print(f"{cli.NAME} hooks: the line was not posted: {e}", file=sys.stderr)
        return 1
    print(f"#{number} {line}")
    return 0


def session_names(config: dict, args) -> tuple[str, str, str]:
    """This session's name, its person, and its lead's name on the coordination issue: $COLONY_LEAD, such as
    ana-engine-lead, whose wait answers to that name alone, else ana-lead."""
    from colony import wait

    me = os.environ.get(cli.SESSION_ENV, "").lower()
    named = os.environ.get(wait.LEAD_ENV, "").lower()
    try:
        person = cli.person_of(config, args).lower()
    except cli.ColonyError:
        return me, "", named or cli.LEAD  # several people and no COLONY_PERSON: every lead takes a line for `lead`
    return me, person, named or f"{person}-{cli.LEAD}"


def asking(config: dict, args) -> int:
    """`colony hooks prompted`, the PermissionRequest hook, which runs as a permission prompt opens, and `colony hooks
    asking`, the Notification hook for permission_prompt, which runs once a prompt has gone about six seconds without
    a keystroke and covers a Claude Code without PermissionRequest: an urgent line for the builder's lead, at most
    once per 10 minutes, so one prompt posts one line. It decides nothing, so the prompt stays for a person to answer.
    The lead posts none, because its own pop-up is in front of its person. It runs under its time budget
    (hook_budget): a line GitHub doesn't take in time waits in the outbox."""
    from colony import wait

    hook_event()  # read and dropped: a prompt can quote a command, a path or a token, so it stays in the window
    me, _, lead = session_names(config, args)
    if not me or me == cli.LEAD:
        return 0
    last_path = wait.state_path(config["project"]["name"], f"{me}-asking")
    last = wait.read_json(last_path, 0)
    if isinstance(last, (int, float)) and time.time() - last < ASKING_REPEAT:
        return 0
    wait.write_json(last_path, time.time())
    with hook_budget("asking", "hooks", str(getattr(args, "action", "") or "asking")):
        return post(config, lead, f"urgent: {me} waits for a person's approval on {platform.node()[:60]}", me)


def stopped(config: dict, args) -> int:
    """`colony hooks stopped`, the StopFailure hook: a line saying the turn ended on an error, for a builder's lead,
    or for the lead's person. It names the error's code word alone, never text that could quote a secret."""
    from colony import recover

    error = str(hook_event().get("error") or "")
    me, person, lead = session_names(config, args)
    if not me:
        return 0
    cause = error if ERROR_CODE.fullmatch(error) else "unknown error"
    from colony import capacity

    capacity.note_limited(config, me, cause)  # a usage limit: wake the session once its account resets
    keep_ledger("stopped", lambda: recover.note_error(config, cause.replace(" ", "_")))
    at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with hook_budget("stopped", "hooks", "stopped"):  # a line GitHub doesn't take in time waits in the outbox
        if me == cli.LEAD:
            sender = lead if person else cli.LEAD
            return post(config, person or cli.LEAD, f"{sender} stopped on an error ({cause}) at {at}", sender)
        return post(config, lead, f"{me} stopped on an error ({cause}) at {at}", me)


def keep_ledger(action: str, record) -> None:
    """Run one write to the session ledger (recover.py), which never stops a hook: a problem goes to stderr."""
    try:
        record()
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME} hooks {action}: the session ledger was not written: {e}", file=sys.stderr)


def ended(config: dict, args) -> int:
    """`colony hooks ended`, the SessionEnd hook: the session ledger notes when this session ended and Claude Code's
    reason, so `colony crash-report` can tell a person's exit from a signal or a crash."""
    from colony import recover

    event = hook_event()
    with hook_budget("ended", "hooks", "ended"):
        keep_ledger("ended", lambda: recover.note_end(config, event))
        release_ended_lead(event)
    return 0


PERSON_ENDS = ("prompt_input_exit", "logout")  # SessionEnd reasons that mean the person ended the session


def release_ended_lead(event: dict) -> None:
    """When the person ends a lead's session, drop its claim from this clone's registry, so a lead opened with "hi"
    holds no folders after it ends; its status ages out as any gone session's does. A compaction, a clear or a crash
    keeps the claim for the session that carries on."""
    from colony import folders, wait

    name = os.environ.get(wait.LEAD_ENV, "").lower()
    if os.environ.get(cli.SESSION_ENV, "").lower() != cli.LEAD or not name or event.get("reason") not in PERSON_ENDS:
        return
    try:
        folders.release(name)
    except (OSError, ValueError, cli.ColonyError) as e:
        print(f"{cli.NAME} hooks ended: the lead {name} was not released: {e}", file=sys.stderr)


def tasks(config: dict, args) -> int:
    """`colony hooks tasks`, the Stop hook, at the end of each turn: stamp the session ledger, and when one of this
    session's background tasks, such as its `colony wait`, stopped without finishing, block the stop once with a
    note that says to start it again, so the session carries on and does."""
    from colony import recover

    event = hook_event()
    with hook_budget("tasks", "hooks", "tasks"):
        keep_ledger("tasks", lambda: recover.note_session(config, event, "turn"))
        try:
            note = recover.task_note(config, event)
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"{cli.NAME} hooks tasks: {e}", file=sys.stderr)
            return 0
    if note:
        print(json.dumps({"decision": "block", "reason": note}))
    return 0


def save_state(path: Path, state: dict) -> None:
    """Write a wait's state file whole, through a temporary file, so a wait reading it never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(state), newline="\n")
    os.replace(temporary, path)


def read_unread(config: dict, args, me: str) -> list[dict]:
    """The unread cache's lines for the session `me`, taken out of its state file (see `unread`)."""
    from colony import wait

    path = wait.state_path(config["project"]["name"], wait.state_name(me))
    state = wait.read_json(path, {})
    state = state if isinstance(state, dict) else {}
    now = time.time()
    running = now - float(state.get("polled_at") or 0) < WAIT_FRESH
    if not running and now - float(state.get("hook_polled_at") or 0) >= UNREAD_EVERY:
        state["hook_polled_at"] = now  # before the call, so a hanging network is tried again only after the interval
        save_state(path, state)
        wait.read_from(config["project"]["name"], wait.state_name(me), state, me != cli.LEAD)
        state.setdefault("pending", [])
        try:
            wait.poll(config["project"]["repo"], state, wait.session(config, args, me))
            state["hook_read_at"] = time.time()  # stale_note's age of the lines
        except (cli.ColonyError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            print(f"{cli.NAME} hooks unread: GitHub was not read, and the hook tries again in {UNREAD_EVERY} seconds: "
                  f"{e}", file=sys.stderr)
        save_state(path, state)
        flush_outbox(config)  # with the time the read left; a running wait flushes it at each poll
    entries = [entry for entry in state.get("unread") or [] if isinstance(entry, dict)]
    if not entries:
        return []
    if running:
        # The wait owns the file: read it again just before writing, and take out only the lines shown here. The
        # wait drops them from its own gathered lines when it next reads the file (wait.drop_shown).
        state = wait.read_json(path, {})
        state = state if isinstance(state, dict) else {}
        state["unread"] = [entry for entry in state.get("unread") or [] if entry not in entries]
    else:
        shown = {wait.unread_text(entry) for entry in entries}
        wait.note_hook_starts(state, shown, me)
        wait.acknowledge(path, state, shown)  # shown, not taken: `colony take` or `colony ack` acknowledges it
        state["unread"] = []
        state["pending"] = [item for item in state.get("pending", []) if not item or item[0] not in shown]
        state["listed"] = [text for text in state.get("listed", []) if text not in shown]
    save_state(path, state)
    return entries


def stale_note(config: dict, me: str, now: float | None = None) -> str:
    """The line that says the session's lines may be missing, when its last read of GitHub, by its wait (`polled_at`)
    or by the prompt hook (`hook_read_at`), is over STALE_AFTER old, as when GitHub didn't answer within the hook's
    budget, else an empty string."""
    from colony import wait

    state = wait.read_json(wait.state_path(config["project"]["name"], wait.state_name(me)), {})
    state = state if isinstance(state, dict) else {}
    read = max(float(state.get("polled_at") or 0), float(state.get("hook_read_at") or 0))
    now = time.time() if now is None else now
    if now - read < STALE_AFTER:
        return ""
    read_when = f"was last read for {me} {cli.ago(now - read)} ago" if read else f"wasn't read for {me}"
    return f"GitHub {read_when}, so lines may be missing: `{cli.NAME} wait` reads it."


def watchdog_note(config: dict, me: str, now: float | None = None) -> str:
    """The line that says this session runs without CLAUDE_CODE_RETRY_WATCHDOG, at most once a day per session, else
    an empty string."""
    from colony import wait

    if os.environ.get(WATCHDOG_ENV, "").strip() not in ("", "0", "false"):
        return ""
    now = time.time() if now is None else now
    path = wait.state_path(config["project"]["name"], f"{wait.state_name(me)}-watchdog")
    last = wait.read_json(path, 0)
    if isinstance(last, (int, float)) and now - last < WATCHDOG_EVERY:
        return ""
    wait.write_json(path, now)
    return (f"{me} runs without {WATCHDOG_ENV}=1, so a usage limit or a dropped connection can end a turn for good: "
            f"reopen it through `{cli.NAME}`, which sets it (this note shows once a day).")


def unread(config: dict, args) -> int:
    """`colony hooks unread`, the UserPromptSubmit and SessionStart hook: print the lines addressed to this session that
    it hasn't read, then empty the unread cache they came from.

    The cache is `unread` in the state file `colony wait` keeps, ~/.colony/<project>/<session>.json. While a wait runs,
    which its last poll (`polled_at`, under WAIT_FRESH seconds old) shows, the hook makes no network call. Otherwise it
    reads GitHub itself through wait.poll, with the wait's read time and ETag, at most once per UNREAD_EVERY seconds,
    so the lines it shows never print again in a later wait. It never stops the prompt: a problem goes to stderr. It
    also stamps the session ledger (recover.note_session), from the event's ids, and for a prompt the person typed in
    a lead or an orchestrator session, the time they typed it.

    It runs under its time budget (hook_budget, a few seconds): GitHub not read within it, or not read for over
    STALE_AFTER seconds, is one line saying so (stale_note), and the lines it has show all the same."""
    with hook_budget("unread", "hooks", "unread"):
        return show_unread(config, args)


def show_unread(config: dict, args) -> int:
    """The prompt hook's work, under its budget (unread)."""
    from colony import asked, messages, recover, wait

    # The standing orders' correction reminder reads the prompt (profile.py), and the session ledger checks whether it
    # opens like a prompt Colony types itself (recover.typed_by_person). In a lead or an orchestrator session the
    # person's typed message is kept on this computer for 48 hours when they turned `intake.keep_words` on, so an
    # `Asked:` line can be checked against it (asked.py); it goes nowhere else. Redelivery and the rest of the ledger read only
    # the event's name, source and ids.
    event = hook_event()
    me = os.environ.get(cli.SESSION_ENV, "").lower()
    if not me:
        return 0
    kind = "start" if event.get("hook_event_name") == "SessionStart" else "prompt"
    keep_ledger("unread", lambda: recover.note_session(config, event, kind))
    try:
        asked.keep(config, event)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME} hooks unread: the person's words were not kept: {e}", file=sys.stderr)
    from colony import profile  # the standing orders when a session starts, and any change since (profile.py)

    for line in profile.hook_lines(config, me, str(event.get("prompt") or "")):
        print(line)
    try:
        note = watchdog_note(config, me)
    except (OSError, ValueError, KeyError) as e:
        note = ""
        print(f"{cli.NAME} hooks unread: {e}", file=sys.stderr)
    if note:
        print(note)
    if me == cli.LEAD:
        try:
            note = upgrade_note(config)
        except (OSError, ValueError, KeyError) as e:
            note = ""
            print(f"{cli.NAME} hooks unread: {e}", file=sys.stderr)
        if note:
            print(note)
    try:
        entries = read_unread(config, args, me)
        stale = stale_note(config, me)
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"{cli.NAME} hooks unread: {e}", file=sys.stderr)
        return 0
    if entries:
        print(f"Unread lines for {me}, which colony wait won't print again:")
        print("\n".join(wait.unread_text(entry) for entry in entries))
    if stale:
        print(stale)
    # After a compaction or a restart, the lines shown before it that the session hasn't acknowledged (messages.py).
    messages.redeliver_hook(config, me, {key: event.get(key) for key in ("hook_event_name", "source")},
                            [wait.unread_text(entry) for entry in entries])
    return 0


def add_commands(sub) -> None:
    """cli.py's route to this module: `suppressions`, and `hooks install`, `hooks asking`, `hooks stopped` and
    `hooks unread`."""
    p = sub.add_parser("suppressions", help=f"count lint and type suppressions per file against "
                                            f"{cli.DIR}/{LEDGER}, and fail on growth")
    p.add_argument("--update", action="store_true",
                   help="lower the record to today's counts (it never raises one); the first run records them")
    p.set_defaults(run=suppressions)
    hooks = sub.add_parser("hooks", help="the wait guard, the lines a builder posts on a pop-up or an error, and the "
                                         "prompt hook")
    actions = hooks.add_subparsers(dest="action", metavar="action", required=True)
    p = actions.add_parser("install", help="merge Colony's hooks into .claude/settings.json, keeping the hooks there")
    p.add_argument("--dry-run", action="store_true", help="print what it would write, and run nothing")
    p.add_argument("--local", action="store_true",
                   help="write .claude/settings.local.json, this machine's only, instead of the shared settings.json")
    p.set_defaults(run=install)
    p = sub.add_parser("upgrade", help=f"move {LAUNCHER}'s pin to the newest {cli.DISPLAY} release on a new branch, "
                                       "with the copied files refreshed, ready for a PR")
    p.add_argument("--to", metavar="TAG", help="the release to pin, such as v0.4.0, instead of the newest")
    p.add_argument("--refresh", action="store_true", help="run by upgrade under the new pin: rewrite the copied files")
    p.add_argument("--dry-run", action="store_true", help="print what it would do, and run nothing")
    p.set_defaults(run=upgrade)
    p = actions.add_parser("prompted", help="the PermissionRequest hook: an urgent line for the lead as a permission "
                                            "prompt opens (Claude Code runs it)")
    p.set_defaults(run=asking)
    p = actions.add_parser("asking", help="the Notification hook: an urgent line for the lead (Claude Code runs it)")
    p.set_defaults(run=asking)
    p = actions.add_parser("stopped", help="the StopFailure hook: a line for the lead (Claude Code runs it)")
    p.set_defaults(run=stopped)
    p = actions.add_parser("unread", help="the prompt hook: the lines this session hasn't read, when it starts and "
                                          "before each prompt (Claude Code runs it)")
    p.set_defaults(run=unread)
    p = actions.add_parser("ended", help="the SessionEnd hook: the session ledger notes when and why this session "
                                         "ended (Claude Code runs it)")
    p.set_defaults(run=ended)
    p = actions.add_parser("tasks", help="the Stop hook: a note to start again a background task of this session's "
                                         "that stopped (Claude Code runs it)")
    p.set_defaults(run=tasks)
    safety = sub.add_parser("safety", help="the code host's own lock on the branches the merge guard protects")
    steps = safety.add_subparsers(dest="action", metavar="action", required=True)
    p = steps.add_parser("protect", help="the person turns on a GitHub ruleset for the base, the default branch and "
                                         "[safety] protect: no direct, forced or deleting push")
    p.add_argument("--reviews", type=int, default=0, metavar="N",
                   help="approvals each pull request needs from someone other than its author; 0 by default")
    p.add_argument("--dry-run", action="store_true", help="print the ruleset it would set, and run nothing")
    p.set_defaults(run=protect)
    p = steps.add_parser("push-from", help="the person, at their own terminal: list a sibling repository on this "
                                           "computer that sessions here may push their own branches from")
    p.add_argument("paths", nargs="*", metavar="path", help="the repository's folder, such as ~/code/puffin-colony; "
                                                            "none lists the ones in force")
    p.add_argument("--remove", action="store_true", help="take these repositories off the list")
    p.set_defaults(run=push_from)


def push_from(config: dict, args) -> int:
    """`colony safety push-from [<path> …] [--remove]`: the person lists, once, the sibling repositories on this
    computer a session here may push its own branch from, `[safety] push_from` in this computer's
    .colony/colony.local.toml, which the push guard reads (sibling_refusal): a helper then sends its own
    `<name>/<card>` branch there in the one form `git -C <path> push -u origin HEAD:refs/heads/<branch>`. Only the
    person adds or removes one, at their own terminal and after a yes, never an agent's session; anyone may list."""
    from colony import accounts, configs, decisions

    target = accounts.local_file()
    current = configs.read(target)
    listed = [str(item) for item in ((current.get("safety") or {}).get("push_from") or []) if isinstance(item, str)]
    if not args.paths:
        print("\n".join(f"  {item}" for item in listed) if listed else "No sibling repository is listed: "
              f"`{cli.NAME} safety push-from <path>` at your own terminal lists one.")
        return 0
    if not decisions.at_own_terminal():
        raise cli.ColonyError("only the person lists a repository sessions may push from, at their own terminal: run "
                              f"`{cli.NAME} safety push-from {' '.join(args.paths)}` there yourself. An agent's "
                              "session can't change the list")
    folders = []
    for path in args.paths:
        found = subprocess.run(["git", "-C", os.path.expanduser(path), "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True, timeout=30)
        if found.returncode or not found.stdout.strip():
            raise cli.ColonyError(f"{path} is in no git repository on this computer")
        folders.append(accounts.short_path(Path(found.stdout.strip())))
    if args.remove:
        kept = [item for item in listed if item not in folders]
        verb = "Remove"
    else:
        kept = [*listed, *(folder for folder in folders if folder not in listed)]
        verb = "Let sessions here push their own branches, never dev, main or a protected one, from"
    answer = input(f"{verb} {', '.join(folders)}, in this computer's {cli.DIR}/colony.local.toml? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        return 1
    target.write_text(configs.dump(cli.merge_tables(current, {"safety": {"push_from": kept}}), configs.LOCAL_HEADER),
                      newline="\n")
    print(f"[safety] push_from: {', '.join(kept) or 'none'}. Git never tracks this file.")
    return 0


RULESET = f"{cli.DISPLAY}: protected branches"  # the ruleset's name on GitHub, which `colony safety protect` keeps


def ruleset(config: dict, reviews: int) -> dict:
    """The GitHub ruleset that locks the branches the merge guard protects: the default branch, the base, [safety]
    protect and the project's other long-lived branches, [project] integration and release and [release] long_lived
    (branches.py). It refuses a deletion and a force push, and asks for a pull request for every change, with
    `reviews` approvals from someone other than its author. It never covers what Colony itself pushes for a release:
    the freeze's holds, `refs/colony/holds`, which no branch ruleset reaches, and the branches of its own a partial
    release and a branch sync push, `<project>/release-*` and `<project>/sync-*` (release.py, branches.py), which a
    broad pattern in [safety] protect would otherwise lock."""
    from colony import branches

    include = ["~DEFAULT_BRANCH", *(f"refs/heads/{branch}" for branch in branches.protected(config))]
    project = config["project"]["name"]
    exclude = [f"refs/heads/{project}/release-*", f"refs/heads/{project}/sync-*"]
    review = {"required_approving_review_count": reviews, "dismiss_stale_reviews_on_push": False,
              "require_code_owner_review": False, "require_last_push_approval": False,
              "required_review_thread_resolution": False}
    rules = [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "pull_request", "parameters": review}]
    return {"name": RULESET, "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": include, "exclude": exclude}}, "rules": rules}


REVIEW_RULESET = f"{cli.DISPLAY}: reviewed builds"  # the second ruleset, under headless builds (review_ruleset)


def review_ruleset(config: dict) -> dict | None:
    """Under `[build] builders = "headless"`, the ruleset that requires `colony build`'s review status
    (build.REVIEW_CONTEXT) on a pull request's exact head, on `[project] base` alone: a push after the review leaves
    the new head without it, so GitHub holds the merge. Only the base: a release pull request from the integration
    branch carries a merge commit no build reviewed. The repo's admins may bypass it for a pull request, such as a hand
    -made one. None when headless builds are off."""
    from colony import build

    if not build.headless_on(config):
        return None
    return {"name": REVIEW_RULESET, "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": [f"refs/heads/{config['project']['base']}"], "exclude": []}},
            "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"}],
            "rules": [{"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False,
                "required_status_checks": [{"context": build.REVIEW_CONTEXT}]}}]}

def protect(config: dict, args) -> int:
    """`colony safety protect [--reviews N] [--dry-run]`: the person turns on the code host's own lock, which no agent
    can switch off from its computer, as it can a hook. One ruleset, RULESET, made or brought up to date through `gh
    api`. Returns 1 when GitHub refuses it, such as for a private repo on a plan without rulesets."""
    if args.reviews < 0:
        raise cli.ColonyError("--reviews is a count of approvals, 0 or more")
    repo, body = config["project"]["repo"], ruleset(config, args.reviews)
    branches = ", ".join(name.removeprefix("refs/heads/").replace("~DEFAULT_BRANCH", "the default branch")
                         for name in body["conditions"]["ref_name"]["include"])
    print(f"ruleset {RULESET!r} on {repo}: {branches}. It refuses a direct push, a force push and a deletion, and "
          f"asks for a pull request with {args.reviews} approval{'s' if args.reviews != 1 else ''} from someone else.")
    if extra := review_ruleset(config):
        print(f"ruleset {REVIEW_RULESET!r} on {repo}: {config['project']['base']} only. It requires the colony/review "
              "status `colony build` posts on the exact commit it had reviewed, so a push after the review blocks the "
              "merge until a new build proves the new head. A pull request no build made merges only by an admin's "
              "bypass.")
    if not args.reviews:
        print("A team where someone else reviews should add --reviews 1: GitHub never counts an author's own approval, "
              "and agents act with their person's login.")
    if cli.mode(config) == "hack" and config.get("gate", {}).get("merge_after_fast_check"):
        print(f"Hack: `{cli.NAME} merge` pushes the base, which this ruleset refuses. Set [gate] "
              "merge_after_fast_check = false, so it opens pull requests instead.")
    bodies = [body] + ([extra] if extra else [])
    if args.dry_run:
        for one in bodies:
            print(json.dumps(one, indent=2))
        print("Nothing ran.")
        return 0
    return max(put_ruleset(repo, one) for one in bodies)


def put_ruleset(repo: str, body: dict) -> int:
    """Make the ruleset named body["name"] on GitHub, or bring the one there up to date; 1 when GitHub refuses."""
    from colony import wait

    name = body["name"]
    try:
        found = wait.gh("api", f"repos/{repo}/rulesets", "--jq", f'.[] | select(.name == "{name}") | .id').split()
    except wait.GhError as e:
        print(f"{cli.NAME} safety protect: GitHub's rulesets were not read: {e}", file=sys.stderr)
        return 1
    method, path = ("PUT", f"repos/{repo}/rulesets/{found[0]}") if found else ("POST", f"repos/{repo}/rulesets")
    try:
        wait.gh("api", "-X", method, path, "--input", "-", input_text=json.dumps(body))
    except wait.GhError as e:
        said = str(e).split(" failed: ", 1)[-1]  # gh's own words, without wait.gh's "gh api -X failed: "
        print(f"{cli.NAME} safety protect: GitHub refused the ruleset {name!r}: {said}", file=sys.stderr)
        return 1
    print(f"{'updated' if found else 'made'} the ruleset {name!r}: https://github.com/{repo}/rules")
    return 0
