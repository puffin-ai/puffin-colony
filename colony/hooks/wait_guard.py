#!/usr/bin/env python3
"""Puffin Colony's wait guard: refuse a Bash call that waits in the foreground, so a session never blocks on a poll.
The same script holds the push guard, the kill guard, the merge guard and the ready guard, described below.

Claude Code runs it before each Bash call, with the call as JSON on stdin. Exit code 2 refuses the call, and stderr
names the way to wait instead: run_in_background, or `colony wait`. `colony hooks install` copies this file into a
repo's .colony/hooks/ and adds it to .claude/settings.json. Standard library only, and it imports nothing of Colony's,
so it runs with any python3, 3.9 and later.

In the foreground it refuses a sleep longer than MAX_SLEEP_SECONDS; a while, until, for or select loop that sleeps;
an endless `while true`, `while :` or `until false` loop; watch, `gh pr checks --watch` and `gh run watch`; and a
`python -c` program that sleeps long or sleeps in a loop. A call made with run_in_background passes, and so does a
command, loop or group the line ends with &. A `wait` on the jobs the same line started passes, and those jobs'
waits become its own, so `sleep 600 & wait` is refused. A sleep whose length it can't read, such as `sleep $DELAY`,
passes. It drops here-document bodies first, because a body is text a command reads, not a command; the push, kill
and merge guards below read bodies as commands, so no here-document the guard misreads can hide one. A line whose
quoting Python's shlex can't read, such as a $(...) holding quotes inside a double-quoted word, which the shell reads
fine, passes too, unless its plain text holds a sleep over MAX_SLEEP_SECONDS.

The push guard lets a `git push` run, in every mode and even in the background, only in one form, with its
destination in full, and refuses every other: `git push [-u] [--force-with-lease] [--dry-run] <remote>
HEAD:refs/heads/<branch>`, or a plain local branch in place of HEAD (-q and -v may join it, since they change only
what git prints). A full destination makes git apply no refmap and ignore push.default and the upstream. The remote
is a plain name this clone's `git remote` lists, with no remote.<name>.push or remote.<name>.mirror in its git config,
whose push address, after its pushurl and git's pushInsteadOf, is the repo it fetches from. The branch is a plain
branch name, never a protected one: the base, `[project] base` in .colony/colony.toml (main when
unset), the repo's default branch, origin's HEAD (main when git can't say), `[safety] protect` and `[safety]
land_direct`. For HEAD, the branch checked out must not be protected either, and nothing earlier on the line may change it. A push is refused
whatever its words when its line sets a GIT_, HOME or XDG_CONFIG_HOME variable, moves it to another folder (a cd, `git
-C`, `env -C`, `sudo -D`), points git elsewhere (`-c`, --config-env, --git-dir, --work-tree), or runs a `git config`,
`git branch` or `git remote` before it: working out where git then pushes is a guess, and the guard doesn't guess.
Land work on a protected branch through a pull request, or, on a branch `[safety] land_direct` names in both the
working copy and the copy on the code host's default branch, through `colony land <branch>`, whose own push the
guard never sees: Colony checks the same yes there (land_refusal), and lands only a TINY or SMALL branch the fast
check passed on. A tag push runs only in one form, `git push [-q] <remote>
refs/tags/<tag>`, for a tag a `[safety] push_tags` pattern matches in both the working copy and the copy on the
remote's default branch (tag_refusal); with none, every tag push is refused. A line whose quoting it can't read is refused whenever it
holds `git` and `push`: run such a push on its own. One push from another folder runs: `git -C <path> push -u
origin HEAD:refs/heads/<branch>` alone on its line, when <path> is in a repository `[safety] push_from` in this
computer's .colony/colony.local.toml lists, or a worktree of one, checked in that repository, and never into
dev, main or a branch either repository protects. The person lists one at their own terminal with `colony safety
push-from <path>`, and a helper, whose $COLONY_SESSION is its name, sends only its own <name>/<card> branch there.
A tag push into another repo runs too, as `git -C <path> push origin refs/tags/<tag>` alone on its line, when
<path>'s origin is a repo `[safety] merge_other` names, such as `merge_other = {"acme/lib" = ["main"]}`, in both this
working copy and the colony.toml on this repo's default branch on the code host, and the code host says the tag's
commit is on a branch it names there, never a copy of that branch on this computer (other_tag_refusal).

The kill guard refuses, in every mode and even in the background, a kill by pattern or by name: pkill, killall,
skill, `fuser -k`, `taskkill /IM` and PowerShell's `Stop-Process -Name`, and a `kill` whose process ids come from a
search of the running processes on the same line, such as `kill $(pgrep -f x)`, `pgrep x | xargs kill` or a loop over
`ps` output. It also refuses `kill -1`, `kill 0` and a negative id, which signal every process or a whole group. A
pattern matches more than anyone means: on macOS, `pkill -f "colony wait" -U $(id -u) -n` reads each word after the
pattern as one more pattern, and ended every Claude Code session on the computer. A kill of numbers, job specs such
as %1, or `$!` passes. A session closes another by name with `colony stop <name>`.

The merge guard refuses a merge the person hasn't allowed. A `gh pr merge`, and a GitHub tool's merge of a pull
request, pass only when the pull request is in this repo, origin's, and its base is a branch `[safety] merge_into`
allows, or in another repo whose base `[safety] merge_other` names for that repo, read as merge_into is and waiting
on that repo's own holds; a `gh api` call that merges is refused, since `gh pr merge` is the way the guard can check. A GitHub tool that
commits straight onto a protected branch name is refused unless `merge_into` allows it in this repo. A merge into
the integration branch while a bundle, a pull request from it into the release branch, is open goes through at
once, and the guard comments on the bundle, naming what joined it, so its author and the person see it.

The person can also give a yes of their own that runs out: `colony approve merge <branch> [--for HOURS] [--lead
<lead>]`, at their own terminal, lets their leads and orchestrators, or the one named, merge pull requests in this
repo, origin's, into that branch, while `merge_into` stays as it is for everyone else (merge_yes). The guard reads it
from this repo's approvals on this computer, ~/.colony/<project>/approvals.json, and the session's person and lead
from $COLONY_PERSON and $COLONY_LEAD, or the identity Colony saved for its Claude Code session; a helper, and every
other person's session, stays refused. Even then a merge passes only once every required check on the pull request
passed, or when its base requires none, every check on it, at least one, a pending or skipped one never counting
(yes_refusal), and a freeze or red hold still makes it wait. It never carries `gh pr merge --admin`, which merges
past the branch's protection. The guard then posts on the pull request who is merging it under whose yes, until when
(tell_yes), and logs the merge in ~/.colony/<project>/yes-log.json (log_yes). Under the same yes, that lead may
approve its own merge's release run's waiting deployment, `gh api -X POST .../actions/runs/<run>/pending_deployments`
with state=approved, only for an environment [safety] approve_environments names, once each job approve_after names
passed in that run, and only for the push run of a pull request it merged under that yes, by the log and the code
host's record of the merge commit (deployment_refusal); a rejection and a read pass. It posts that on the pull request
too (tell_approval). The file guard keeps a session's file tools off the files the yes is read from and its log, but
they are on this computer, so this yes holds back an agent's honest mistake, as the rest of the guard does; the code
host's branch protection and environment reviewers are the lock.

What the person allows comes from the code host, never from a file or a ref on this computer, which an agent can
edit: a merge_into pattern counts only when the working copy names it and so does the colony.toml on the default
branch of the pull request's repo, read with `gh api`, and only when that repo is origin's, as git reads origin's
address after its url rewrites. When GitHub can't be read, nothing is allowed. The guard refuses what rewrites that
picture: `git update-ref` or `symbolic-ref` on refs/remotes/, a fetch into refs/remotes/ by hand, `git remote
set-head` with a branch, `set-url`, `rename` or `remove` of origin, `git config --edit`, and config that changes a
remote's URL, fetch or push refspec or mirror, a URL rewrite, an include, push.default, remote.pushDefault, or a
branch's merge, remote or pushRemote.

Both follow a push or merge wherever a line hides it: `sh -c`, `eval`, sudo, git and gh aliases, and refuse an xargs or
a shell alias that builds one. Beside that, a line whose raw text names a kill, a `git push` or a gh merge anywhere
must be one plain command of that kind, with no other command, substitution, here-document, eval or `sh -c` around
it, no `;`, `&`, `|`, `$'`, `$"` or backslash in its raw text, and that one match at its very start, since quoting
the shell reads otherwise can hide one; text that only names one is refused too, with the advice
to write it to a file.
A `gh pr merge` that shares its line with a cd, a wrapper that moves it, or a GH_ or GIT_ variable is refused,
since the pull request checked may not be the one merged.

The ready guard keeps a Colony session, one $COLONY_SESSION or its saved identity names, from showing work no batch
gated as ready: `gh pr create` without --draft, `gh pr ready` without --undo, a `gh api` call that opens a pull request
that is no draft or marks one ready, and a GitHub tool's create_pull_request without draft: true or
update_pull_request with draft: false pass only when the pull request's head commit is in this computer's gate record,
~/.colony/<project>/gates.json, which `colony batch` writes once it has gated that commit (gh_readies, tool_readies).
A draft always passes, for the person to mark ready. The file guard keeps the gate record from the file tools.

The file guard refuses Claude Code's Write, Edit, MultiEdit and NotebookEdit on the files that decide which code runs
for the repo (file_refusal): any colony.local.toml, anything under a .git folder or a worktree's .git file, the
pinned releases under ~/.cache/puffin-colony, and the files of the checkout [colony] source names, outside its
worktrees. It refuses them too on the files the merge guard reads the person's merge yes from: a project's
~/.colony/<project>/approvals.json, yes-log.json, merges.json and merge-yeses.json, and a session's saved identity
under ~/.colony/sessions/. A Bash line that names merges.json, merge-yeses.json or gates.json, even split by quotes, is refused
too (state_refusal). A Bash line that writes one of the others, or a program that builds one's name itself, is not:
no reading of a line can find every way a program writes a file.

A hook stops an agent's honest mistakes, never a determined one: an agent that can edit .claude/settings.json, this
script or .git/config by hand can get past it, and so does a push, a merge or a kill inside a script or a program
a line runs, which the guard doesn't read. The real lock is the code host's branch protection, which `colony
safety protect` turns on.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path, PurePath
from urllib.parse import quote, unquote, urlsplit

MAX_SLEEP_SECONDS = 10  # a short pause, such as the seconds a server takes to start, stays allowed
LOOPS = {"while", "until", "for", "select"}
ENDLESS = {"while": {"true", ":"}, "until": {"false"}}  # a loop condition that never ends the loop
KEYWORDS = {"!", "if", "then", "else", "elif", "fi", "do", "esac", "in"}  # words that can stand before a command
# Each wrapper runs the command after it: the options that take the next word as their value, and the number of
# plain words before the command.
WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "command": (frozenset(), 0),
    "env": (frozenset({"-u", "--unset", "-C", "--chdir"}), 0),
    "exec": (frozenset({"-a"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "nohup": (frozenset(), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "time": (frozenset({"-f", "-o"}), 0),
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "busybox": (frozenset(), 0),  # busybox sh, busybox kill: the applet after it runs
}
# The shells, by name, with a version suffix too, such as bash5, ksh93 or bash-5.2 (is_shell).
SHELLS = ("sh", "bash", "rbash", "zsh", "dash", "ksh", "mksh", "oksh", "loksh", "pdksh", "ash", "yash", "posh", "csh",
          "tcsh", "fish")
SHELL_RE = re.compile(rf"^(?:{'|'.join(SHELLS)})(?:[-_]?[0-9][0-9.]*)?$")


def is_shell(name: str) -> bool:
    """Whether a program's name is a shell's (SHELLS), with or without a version."""
    return bool(SHELL_RE.fullmatch(name))
PYTHON = re.compile(r"^python(\d+(\.\d+)?)?$")
PYTHON_SLEEP = re.compile(r"\bsleep\(\s*([^)]*?)\s*\)")
PYTHON_LOOP = re.compile(r"\b(while|for)\b")
GH_REPO_FLAGS = {"-R", "--repo"}
# A here-document's operator, - for <<-, and its delimiter: in single quotes, in double quotes, or bare (split_heredocs
# skips <<<, a here-string, which has no body).
HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([A-Za-z0-9_][A-Za-z0-9_.-]*))")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
DURATION = re.compile(r"^(\d+(?:\.\d*)?|\.\d+)([smhd]?)$")
UNIT_SECONDS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
# The shell's operators, longest first. shlex reads a run of punctuation as one token, such as `);` after a $(...),
# so tokens() splits a run into these.
OPERATORS = ("&&", "||", ";;", "|&", ">>", "<<", ">&", "<&", "&>", ">|", "(", ")", ";", "&", "|", "<", ">")
PUNCTUATION = set("();<>|&")
RAW_SLEEP = re.compile(r"(?<![\w.-])sleep\s+([0-9.]+[smhd]?)(?![\w.])")
RAW_GIT = re.compile(r"git")  # in a line shlex can't read, any git with a push is refused (pushes())
# The plain-line rule: a line whose raw text names a push, a gh merge or a kill (RAW_KILL) anywhere must be one plain
# command of that kind, which the guard's own reading then checks; quoting, a substitution or a here-document can
# otherwise hide one from that reading.
RAW_PUSH = re.compile(r"(?<![\w.-])git\b[^\n;&|]*?\spush(?=\s|$|[;&|)'\"])")
RAW_MERGE = re.compile(r"(?<![\w.-])gh\b[^\n;&|]*?\s(?:pr\s+merge(?=\s|$|[;&|)'\"])|api\s[^\n;&|]*?"
                       r"(?:/merges?\b|/pending_deployments\b|mergePullRequest|enablePullRequestAutoMerge"
                       r"|mergeBranch|approveDeployments))")
NOT_PLAIN = ("\n", "$(", "`", "<<", "<(", ">(")  # raw text a plain command never holds
# Raw characters a plain command never holds either: each separates commands, or starts quoting ($'...', $"...", a
# backslash) that the guard's reader may read otherwise than the shell, and so hide a separator.
NOT_PLAIN_CHARACTERS = (";", "&", "|", "$'", '$"', "\\")
PLAIN_STEP = {"push": "run the push as its own plain command", "merge": "run the pull request step as its own plain "
              "command", "kill": "run the kill as its own plain command, by its exact process id"}
LIST_SEPARATORS = {";", "&&", "||", ";;"}
PIPES = {"|", "|&"}
BACKGROUND = "&"
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                     "--attr-source", "--shallow-file"}  # git's, before `push`
# Commands that can change the branch checked out, git config or the folder for a later push on the same line, which
# the guard reads before the line runs.
LINE_CHANGES_GIT = {"checkout", "switch", "config", "branch", "remote", "symbolic-ref"}
LINE_CHANGES = {"cd", "pushd", "popd"}
GIT_VARIABLE = re.compile(r"^(GIT_\w*|HOME|XDG_CONFIG_HOME)(=|$)")  # where git finds its repo and its config
BASE = re.compile(r'^\s*base\s*=\s*"([^"]+)"', re.M)
# The push guard's allow-list: the only words a push may hold besides its remote and branch. Each changes nothing about
# what is pushed or where: -u records the upstream, --force-with-lease rewrites only a branch of the agent's own, a
# dry run pushes nothing, and the rest change what git prints.
PUSH_FLAGS = {"-u", "--set-upstream", "--force-with-lease", "--dry-run", "-n", "-q", "--quiet", "-v", "--verbose"}
REMOTE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")  # a remote's plain name: no slash, no URL, no path
# A push from a sibling repository the person lists, `[safety] push_from` in this computer's colony.local.toml, takes
# this one form alone (sibling_refusal), and never reaches these branches, whatever that repository protects.
LOCAL_TOML = "colony.local.toml"
SESSION_ENV = "COLONY_SESSION"  # set in every session Colony opens; a helper sends only its own <name>/<card>
# A session's lead and person, as cli.session_env sets them, and Claude Code's id for it, which names the identity
# Colony saved for a session it didn't open (cli.remember_identity): the merge guard reads whose yes covers a merge.
LEAD_ENV, PERSON_ENV, CLAUDE_SESSION_ENV = "COLONY_LEAD", "COLONY_PERSON", "CLAUDE_CODE_SESSION_ID"
CLAUDE_SESSION_ID = re.compile(r"[A-Za-z0-9-]{1,100}")
STATE_FOLDER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*")  # a project's state folder in ~/.colony
NO_CHECKS = re.compile(r"no (?:required )?checks reported", re.I)  # gh pr checks, when a pull request has none
SIBLING_FORM = "`git -C <path> push -u origin HEAD:refs/heads/<branch>`"
ALWAYS_PROTECTED = ("dev", "main")
# Claude Code's tools that write a file, which the file guard reads (file_refusal), and the input naming the file.
FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
SOURCE_KEY = re.compile(r"""^[ \t]*source[ \t]*=[ \t]*["']([^"'\n]+)["']""", re.M)  # [colony] source, as the launcher reads it
# A plain branch name, as git check-ref-format allows one, without globs, refs/, HEAD or a leading dash.
BRANCH = re.compile(r"^(?!-)(?!refs/)(?!HEAD$)(?!.*(?:\.\.|//|@\{|\.lock(?:/|$)|/\.))"
                    r"[A-Za-z0-9_.][A-Za-z0-9_./-]*(?<![./])$")
# The way out for text that only names a push, a merge or a kill, such as a commit message: a file. It is no way out
# for a GraphQL query read from a file, which the merge guard reads (api_merge).
TEXT_ADVICE = (" If these words are only text, such as a commit message or a pull request body that names them, write "
               "the text to a file with your file tool and pass the file, as `git commit -F <file>` and `gh pr create "
               "--body-file <file>` do.")
FILE_LIMIT = 1_000_000  # bytes of a query file the guard reads; a longer one it can't check
PUSH_REFUSAL = ("push guard: refused, {reason}. A push takes one form alone: `git push [-u] [--force-with-lease] "
                "[--dry-run] <remote> HEAD:refs/heads/<branch>`, or `<local branch>:refs/heads/<branch>` in place of "
                "HEAD, where the remote is one this clone names, with no push refspec or mirror in its git config, "
                "whose push and fetch addresses are one repo, and the branch is your own, never {branches}. Land "
                "work on those through a pull request (in Hack, `colony merge <branch>`), or ask your person."
                + TEXT_ADVICE)
REFUSAL = ("wait guard: refused, {reason}. A foreground wait blocks the session. Start the command with "
           "run_in_background and carry on, or start `colony wait` with run_in_background and act on its lines.")

# The kill guard
PATTERN_KILLERS = {"pkill", "killall", "killall5", "skill"}  # each signals every process a name or pattern matches
# The programs that look running processes up by name or pattern, whose output a kill must never take as its ids.
SEARCHES = re.compile(r"(?<![\w.-])(?:pgrep|pidof|pkill|ps|lsof|fuser|tasklist|wmic|get-process|gps)(?![\w-])", re.I)
ELEVATORS = {"sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "--user", "--group", "--host",
                                "--prompt", "--chdir", "--close-from", "--role", "--type", "--other-user"}),
             "doas": frozenset({"-u", "-C"})}
POWERSHELLS = {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}
KILLERS = {*PATTERN_KILLERS, "kill", "taskkill", "fuser", "powershell", "pwsh"}  # what a kill's plain line may run
POWERSHELL_KILL = re.compile(r"\b(?:stop-process|spps)\b[^;|]*\s-(?:name|processname)\b"
                             r"|\|\s*(?:stop-process|spps|kill)\b"
                             r"|\.kill\(\)", re.I)
REDIRECTIONS = {">", ">>", "<", "<<", ">&", "<&", "&>", ">|"}
# A kill's name ends the word: a file or a folder named after one, such as SKILL.md or skill/, is no kill, while a
# Windows program's .exe still is one.
RAW_KILL = re.compile(r"(?<![\w.-])(?:pkill|killall|killall5|skill|taskkill|fuser|stop-process|spps)"
                      r"(?![\w/-]|\.(?!exe\b)\w)"
                      r"|(?<![\w.-])kill\b[^;&|\n]*(?:\$\(|`)|\bxargs\b[^;&|\n]*\bkill\b", re.I)
# The plain-line rule skips a kill's name inside a quoted argument that only mentions it in prose, such as
# `--done "the lead skill"`: a plain word comes right before it, not a separator, a bracket, a quote or a word that
# runs what follows it. A name at a quote's start, or in a quote with a substitution, may still be code a program
# runs, such as `python -c "os.system('pkill x')"`, so the rule still reads it.
PROSE_WORD = re.compile(r"[A-Za-z][A-Za-z']*[,:]?")
RUNS_NEXT = {"sudo", "doas", "nohup", "timeout", "env", "exec", "command", "builtin", "nice", "time", "xargs",
             "watch", "then", "do", "else", "system", "spawn", "popen", "run", "call", "shell", "script", "eval",
             "source", "parallel", "ssh", "kill"}
KILL_REFUSAL = ("kill guard: refused, {reason}. A kill by name or pattern can end every Claude Code session, the "
                "terminal app and the background tasks on this computer. Close a Colony session by its name with "
                "`colony stop <name>`. For any other process, find the one you mean, check it with "
                "`ps -p <pid> -o pid=,command=`, and kill that number alone: `kill <pid>`."
                + TEXT_ADVICE)

# The merge guard
SAFETY = "safety"  # the colony.toml table that holds merge_into and protect
GH_TIMEOUT = 10  # seconds the guard gives one GitHub read, such as `gh pr view` naming a pull request's branch
# The guard's own limit on one call's checks, in seconds. Claude Code runs a call whose hook it stops at the hook's
# timeout (guards.GUARD_TIMEOUT, set above this), so the guard keeps its own: past it, a read gets no more time, and
# the call is refused (OutOfTime). A merge's four GitHub reads fit inside it. COLONY_GUARD_DEADLINE may only shorten it.
DEADLINE = 50
STARTED = time.monotonic()


class OutOfTime(Exception):
    """The guard's checks of one call ran past its deadline (time_left)."""


def time_left(limit: float) -> float:
    """The seconds a read may take: `limit`, or what is left of the guard's deadline when that is less. Raises
    OutOfTime when nothing is left, so the call is refused rather than let through by Claude Code's own timeout."""
    try:
        deadline = min(DEADLINE, max(0.0, float(os.environ.get("COLONY_GUARD_DEADLINE", DEADLINE))))
    except ValueError:
        deadline = DEADLINE
    left = deadline - (time.monotonic() - STARTED)
    if left <= 0:
        raise OutOfTime(f"its checks took more than {deadline:g} seconds")
    return min(limit, left)


# GitHub's rate limit. Every session on a computer shares one login's limit, and Colony notes in
# ~/.colony/gh/calls.json until when it waits one out (wait.gh_limited). A guard lookup GitHub refuses for it, or one
# made while the computer waits, would read as "can't say", which refuses a call for a reason it doesn't have; the
# guard notes the limit instead, and its refusal says to retry after it (limited_reason, limit_line).
GH_RATE = re.compile(r"rate limit|secondary rate|abuse detection|HTTP 429", re.I)  # as wait.GH_RATE
LIMIT_RETRY = 60  # the seconds a refusal says to wait when GitHub gave none
LIMITED: dict[str, float] = {}  # {"seconds": N} once a lookup of this call met the limit


def gh_calls_path() -> Path:
    """Colony's note of this computer's GitHub calls, in wait.gh_home, which COLONY_GH_HOME moves."""
    return Path(os.environ.get("COLONY_GH_HOME") or Path.home() / ".colony" / "gh") / "calls.json"


def limited_for() -> float:
    """The seconds left of a rate limit this computer waits out, by calls.json, else 0."""
    try:
        until = json.loads(gh_calls_path().read_text()).get("until")
    except (OSError, ValueError, AttributeError):
        return 0.0
    return max(0.0, float(until) - time.time()) if isinstance(until, (int, float)) else 0.0


def gh_read(argv: list[str], cwd: str = "") -> subprocess.CompletedProcess:
    """One of the guard's GitHub reads, `gh` with its arguments, within the guard's deadline. While this computer
    waits out a rate limit it isn't made, and one GitHub refuses for the limit notes it in LIMITED; both come back
    failed, as a read gh couldn't make."""
    if (left := limited_for()) > 0:
        LIMITED["seconds"] = max(LIMITED.get("seconds", 0.0), left)
        return subprocess.CompletedProcess(argv, 1, "", "rate-limited")
    try:
        run = subprocess.run(argv, cwd=cwd or None, capture_output=True, text=True, timeout=time_left(GH_TIMEOUT))
    except subprocess.TimeoutExpired:
        # A read can expire at its own limit or at the guard deadline. Preserve the latter's refusal reason.
        time_left(GH_TIMEOUT)
        raise
    if run.returncode and GH_RATE.search(run.stderr or ""):
        LIMITED["seconds"] = max(LIMITED.get("seconds", 0.0), limited_for() or LIMIT_RETRY)
    return run


def limited_reason(which: str) -> str:
    """The merge guard's reason when a lookup for `which` met GitHub's rate limit, else ""."""
    if not LIMITED:
        return ""
    return (f"rate-limited, retry after {round(LIMITED['seconds'])} s: GitHub refused a lookup of the guard's for "
            f"its rate limit, so the guard can't check {which} yet")


def limit_line(refusals: list[str]) -> list[str]:
    """The refusals, and when a lookup met GitHub's rate limit and none says so, a line that says so: a reason above
    it may come from the lookup GitHub refused, not from the call."""
    if not LIMITED or any("rate-limited" in refusal for refusal in refusals):
        return refusals
    return [*refusals, f"guard: rate-limited, retry after {round(LIMITED['seconds'])} s: GitHub refused one of the "
                       "guard's lookups for its rate limit, so a reason above may come from that, not from this call."]
YES_LOG = "yes-log.json"  # what the person's merge yes did, in a project's state folder (log_yes)
YES_LOG_KEPT = 200  # the entries it keeps, the newest
DEPLOYMENTS = re.compile(r"^repos/([^/]+/[^/]+)/actions/runs/(\d+)/pending_deployments$")
HOLDS_REF = "refs/colony/holds"  # origin's merge freeze and an older Colony's red holds (colony freeze)
ADMIN = "--admin"  # gh pr merge's flag that merges past the branch's protection
APPROVALS = "approvals.json"  # the person's approvals in a project's state folder, as decisions keeps them
MERGES = "merges.json"  # each lead's lasting merge mode per branch, beside it, as decisions.merges_path keeps them
MERGE_MODES = ("auto", "ask", "off")  # decisions.MERGE_MODES, which the guard can't import
MERGE_YESES = "merge-yeses.json"  # the person's yes to each pull request in ask mode, as decisions.merge_yeses_path keeps
MERGE_YES_PHRASE = "colony merge yes"  # decisions.MERGE_YES_PHRASE: a comment's yes, before the head commit's sha
# A Bash line that names a file the merge guard reads the person's ask mode from, quotes left out: only `colony merges`
# at their own terminal writes them (state_refusal).
MERGE_STATE = re.compile(r"(?<![\w-])(merge-yeses|merges|gates)\.json(?![\w-])", re.IGNORECASE)
PR_MERGE_VALUE_OPTIONS = {"-t", "--subject", "-b", "--body", "-F", "--body-file", "--match-head-commit", "-A",
                          "--author-email"}
GH_API_VALUE_OPTIONS = {"-X", "--method", "-H", "--header", "-f", "--raw-field", "-F", "--field", "--input", "-q",
                        "--jq", "-t", "--template", "--hostname", "-p", "--preview", "--cache"}
GH_API_FIELDS = {"-f", "--raw-field", "-F", "--field", "--input"}
GRAPHQL_MERGE = re.compile(r"\b(?:mergePullRequest|enablePullRequestAutoMerge|mergeBranch)\b")
GRAPHQL_APPROVE = re.compile(r"\bapproveDeployments\b")  # the guard checks an approval on the REST call alone
MCP_PR_MERGES = {"merge_pull_request", "merge_merge_request", "merge_pr"}  # a GitHub tool's name after its server's
MCP_COMMITS = {"push_files", "create_or_update_file", "delete_file"}  # tools that commit straight onto a branch
TOML_ITEM = re.compile(r"\s+|#[^\n]*|,|\"((?:[^\"\\\n]|\\.)*)\"|'([^'\n]*)'|\]")
INLINE_GAP = re.compile(r"[ \t]*,?[ \t]*")  # between an inline table's entries, on one line as TOML asks
INLINE_ENTRY = re.compile(r'"([^"\\\n]+)"[ \t]*=[ \t]*\[')  # one entry, `"owner/name" = [`
OTHER = "merge_other"  # [safety] merge_other: other repos' branches a session may merge into or push a tag onto
TABLE_HEADER = re.compile(r"^[ \t]*\[\[?[ \t]*[A-Za-z0-9_.\"' -]+\]\]?[ \t]*(?:#.*)?$", re.M)
# origin's URL as git config holds it: its host and owner/name, from https://, ssh:// or git@host: forms.
ORIGIN = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/\s]+@)?([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?::\d+)?[:/]"
                    r"([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
PR_URL = re.compile(r"^(https?://[^/\s]+/[^/\s]+/[^/\s]+)/pull/(\d+)")
# The settings that say where origin is, what a fetch writes into refs/remotes/, and where a push goes, which the
# guard reads, with the includes that can set them.
REMOTE_KEYS = re.compile(r"^(?:remote\.[^\s]+\.(?:url|pushurl|fetch|push|mirror)|url\.[^\s]+\.(?:insteadof"
                         r"|pushinsteadof)|push\.default|remote\.pushdefault"
                         r"|branch\.[^\s]+\.(?:merge|remote|pushremote)|include\.path|includeif\.[^\s]+\.path)$", re.I)
CONFIG_WRITES = {"--add", "--replace-all", "--unset", "--unset-all", "--rename-section", "--remove-section", "-e",
                 "--edit"}
CONFIG_READS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list", "--get-color",
                "--get-colorbool"}
# git's own commands, which no alias can shadow; any other word after `git` may be an alias, which the guard expands.
GIT_COMMANDS = frozenset((
    "add", "am", "apply", "archive", "bisect", "blame", "branch", "bundle", "cat-file", "check-ignore", "checkout",
    "cherry", "cherry-pick", "clean", "clone", "commit", "config", "count-objects", "describe", "diff", "difftool",
    "fetch", "for-each-ref", "format-patch", "fsck", "gc", "grep", "hash-object", "help", "init", "log", "ls-files",
    "ls-remote", "ls-tree", "maintenance", "merge", "merge-base", "mergetool", "mv", "name-rev", "notes", "prune",
    "pull", "push", "range-diff", "rebase", "reflog", "remote", "replace", "reset", "restore", "rev-list",
    "rev-parse", "revert", "rm", "shortlog", "show", "show-branch", "show-ref", "sparse-checkout", "stash", "status",
    "submodule", "switch", "symbolic-ref", "tag", "update-index", "update-ref", "var", "version", "whatchanged",
    "worktree"))
GH_COMMANDS = frozenset((
    "agent-task", "alias", "api", "attestation", "auth", "browse", "cache", "codespace", "completion", "config",
    "copilot", "extension", "gist", "gpg-key", "help", "issue", "label", "org", "pr", "preview", "project", "release",
    "repo", "ruleset", "run", "search", "secret", "ssh-key", "status", "variable", "version", "workflow"))
GH_VARIABLE = re.compile(r"^(GH_\w*|GITHUB_\w*|HOME|XDG_CONFIG_HOME)(=|$)")  # where gh finds its repo, host and config
DEPTH = 4  # nested shells, evals and aliases the guard follows before it refuses
FOLDER_OPTIONS = ("-C", "-D", "--chdir", "--git-dir", "--work-tree")  # a wrapper's options that move a command
MOVING_GROUP = re.compile(r"^-[A-Za-z0-9]*[CD]|^--ch")  # -C or -D inside a short option group, or a --chdir prefix
MERGE_REFUSAL = ("merge guard: refused, {reason}. No agent merges or pushes into a branch without the person's yes: "
                 "push your own branch and open a pull request for the person to merge (in Hack, `colony merge "
                 "<branch>`). The person allows merges into a branch with `merge_into` under [safety] in "
                 ".colony/colony.toml, on the repo's default branch on GitHub, or for their own leads, for a few "
                 "hours, with `colony approve merge <branch>` at their own terminal."
                 + TEXT_ADVICE)


def sleep_seconds(arguments: list[str]) -> float | None:
    """How long a sleep with these arguments waits, or None when its length can't be read."""
    if not arguments:
        return None
    total = 0.0
    for word in arguments:
        match = DURATION.match(word)
        if match is None:
            return None
        total += float(match[1]) * UNIT_SECONDS[match[2]]
    return total


def split_heredocs(command: str) -> tuple[str, bool]:
    """The command line without the bodies of its here-documents, and whether every body ended at its terminator.

    A `<<` opens a here-document only where the shell reads commands: outside single and double quotes and comments,
    or inside a $(...) or `...`, even one within double quotes, as in git commit -m "$(cat <<'EOF' ... EOF)". So text
    that only looks like one, such as "<<EOF" in quotes, never hides the lines after it. A body starts on the line
    after its opener's and ends at a line that is its delimiter exactly, after leading tabs alone for <<-. A body
    that never ends counts as not ended, and its lines stay in the text."""
    out: list[str] = []
    pending: list[tuple[str, bool]] = []  # each opened here-document's delimiter, and whether it is <<-
    stack: list[str] = []  # the quotes and substitutions the scan is inside
    at, size, word_start = 0, len(command), True
    while at < size:
        char, top = command[at], stack[-1] if stack else ""
        if top == "'":
            stack.pop() if char == "'" else None
            out.append(char)
            at += 1
            continue
        if top == "((":  # arithmetic, where << shifts bits
            if command.startswith("))", at):
                stack.pop()
                out.append("))")
                at += 2
            else:
                out.append(char)
                at += 1
            continue
        if char == "\\":
            out.append(command[at:at + 2])
            at += 2
            word_start = False
            continue
        if top == '"':
            if command.startswith("$((", at):
                stack.append("((")
                out.append("$((")
                at += 3
                continue
            if command.startswith("$(", at):
                stack.append("$(")
                out.append("$(")
                at += 2
                continue
            if char == '"':
                stack.pop()
            elif char == "`":
                stack.append("`")
            out.append(char)
            at += 1
            continue
        if char == "\n" and pending:  # the bodies start on the next line, one after another
            out.append(char)
            at += 1
            while pending:
                delimiter, tabs = pending.pop(0)
                while True:
                    if at >= size:
                        return command, False  # no terminator: nothing counts as a body
                    end = command.find("\n", at)
                    end = size if end == -1 else end
                    line, at = command[at:end], end + 1
                    if (line.lstrip("\t") if tabs else line) == delimiter:
                        break
            word_start = True
            continue
        if char == "#" and word_start:  # a comment, to the end of its line
            end = command.find("\n", at)
            end = size if end == -1 else end
            out.append(command[at:end])
            at = end
            continue
        if command.startswith("<<<", at):  # a here-string, which has no body
            out.append("<<<")
            at += 3
            word_start = False
            continue
        arithmetic = 3 if command.startswith("$((", at) else 2 if command.startswith("((", at) and word_start else 0
        if arithmetic:
            stack.append("((")
            out.append(command[at:at + arithmetic])
            at += arithmetic
            continue
        opener = HEREDOC.match(command, at) if command.startswith("<<", at) else None
        if opener:
            delimiter = next(part for part in (opener[2], opener[3], opener[4]) if part is not None)
            pending.append((delimiter, opener[1] == "-"))
            out.append(opener[0])
            at = opener.end()
            word_start = False
            continue
        if char in "'\"":
            stack.append(char)
        elif char == "`":
            stack.pop() if top == "`" else stack.append("`")
        elif command.startswith("$(", at):
            stack.append("$(")
            out.append("$(")
            at += 2
            word_start = True
            continue
        elif char == "(":
            stack.append("(")
        elif char == ")" and top in ("$(", "("):
            stack.pop()
        out.append(char)
        at += 1
        word_start = char in " \t\n;&|()"
    return "".join(out), not pending


def raw_text(command: str) -> str:
    """The text a guard scans in a line whose quoting can't be read: the line without its here-documents' bodies
    when each one ended at its terminator, else the whole line, so a body that may be no body hides nothing."""
    text, ended = split_heredocs(command)
    return text if ended else command


def python_waits(code: str) -> list[str]:
    """Why a `python -c` program waits: a sleep in a loop, or a long sleep."""
    sleeps = PYTHON_SLEEP.findall(code)
    if not sleeps:
        return []
    if PYTHON_LOOP.search(code):
        return ["a Python loop that sleeps polls in the foreground"]
    found = []
    for argument in sleeps:
        seconds = sleep_seconds([argument])
        if seconds is not None and seconds > MAX_SLEEP_SECONDS:
            found.append(f"a Python sleep({argument}) waits {seconds:g} seconds in the foreground")
    return found


def without_repo_flag(arguments: list[str]) -> list[str]:
    """gh's arguments without --repo and its value, so the command's words can be matched."""
    kept: list[str] = []
    skip = False
    for word in arguments:
        if skip:
            skip = False
        elif word in GH_REPO_FLAGS:
            skip = True
        elif not word.startswith("--repo="):
            kept.append(word)
    return kept


def program_words(words: list[str]) -> list[str]:
    """One simple command's words from the program it runs, past assignments, keywords and wrappers. `command -v`
    runs nothing, and `env -S` splits its string into the command it runs."""
    return program_parts(words)[1]


def program_parts(words: list[str]) -> tuple[list[str], list[str]]:
    """A simple command's words before its program (assignments, keywords, wrappers and their options, with env's
    -S strings split as env splits them), and the program with its arguments (program_words)."""
    head: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if ASSIGNMENT.match(word) or word in KEYWORDS:
            head.append(word)
            index += 1
            continue
        name = PurePath(word).name
        if name not in WRAPPERS:
            break
        value_options, plain_words = WRAPPERS[name]
        head.append(word)
        index += 1
        while index < len(words) and words[index].startswith("-"):
            option = words[index]
            if name == "command" and option in ("-v", "-V"):
                return [*head, *words[index:]], []  # command -v names a program and runs none
            if name == "env":
                parts = env_parts(words[index:])
                if parts is None:
                    return head[:-1], ["env", *words[index:]]
                inner_head, program = program_parts(parts[1])
                return [*head, *parts[0], *inner_head], program
            step = 2 if option in value_options else 1
            head += words[index:index + step]
            index += step
        head += words[index:index + plain_words]
        index += plain_words
    return head, words[index:]


# env's long options, as getopt matches any unique prefix: each a flag, one that takes a value, one that takes one only
# after =, or -S's string, which env splits into more words.
ENV_LONG = {"--ignore-environment": "flag", "--null": "flag", "--debug": "flag", "--list-signal-handling": "flag",
            "--unset": "value", "--chdir": "value", "--split-string": "split", "--default-signal": "optional",
            "--ignore-signal": "optional", "--block-signal": "optional", "--argv0": "value"}


def env_split(value: str) -> list[str] | None:
    """env -S's string as the words env splits it into, or None when it holds an escape, a variable or a #, which env
    reads its own way (a # starts a comment that drops the rest of the string) and the guard can't be sure of."""
    if "\\" in value or "$" in value or "#" in value:
        return None
    try:
        return shlex.split(value)
    except ValueError:
        return None


def env_parts(arguments: list[str]) -> tuple[list[str], list[str]] | None:
    """The command env runs, from the words after `env`, as getopt reads env's options: bundled short options such as
    -iS, a long option's unique prefix, -u, -C, -P and -a with their values, and -S's string split into more words
    that env reads again. It gives the words env reads as its own (options, their values and assignments, a split
    string's words among them), then the command. None when env holds an option the guard doesn't know, or a string
    it can't be sure of."""
    queue = list(arguments)
    own: list[str] = []
    while queue:
        word = queue.pop(0)
        own.append(word)
        if word == "--":
            return own, queue
        if word == "-":
            continue  # the same as -i
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            matches = [option for option in ENV_LONG if option.startswith(name)]
            if len(matches) != 1:
                return None
            kind = ENV_LONG[matches[0]]
            if kind == "value" and not equals:
                if not queue:
                    return None
                own.append(queue.pop(0))
            elif kind == "split":
                if not equals:
                    if not queue:
                        return None
                    value = queue.pop(0)
                parts = env_split(value)
                if parts is None:
                    return None
                queue = [*parts, *queue]
            continue
        if word.startswith("-") and len(word) > 1:
            letters = word[1:]
            for at, letter in enumerate(letters):
                rest = letters[at + 1:]
                if letter in "i0v":
                    continue
                if letter in "uCPa":
                    if not rest:
                        if not queue:
                            return None
                        own.append(queue.pop(0))
                    break
                if letter == "S":
                    if not rest:
                        if not queue:
                            return None
                        rest = queue.pop(0)
                    parts = env_split(rest)
                    if parts is None:
                        return None
                    queue = [*parts, *queue]
                    break
                return None
            continue
        if ASSIGNMENT.match(word):
            continue
        return own[:-1], [word, *queue]
    return own, []


def command_waits(words: list[str], in_loop: bool) -> list[str]:
    """Why one simple command waits in the foreground. waits() reads a `wait`, since it knows the line's jobs."""
    program = program_words(words)
    if not program:
        return []
    name, arguments = PurePath(program[0]).name, program[1:]
    if name == "sleep":
        if in_loop:
            return ["a loop that sleeps polls in the foreground"]
        seconds = sleep_seconds(arguments)
        if seconds is not None and seconds > MAX_SLEEP_SECONDS:
            return [f"`{' '.join(program)}` waits {seconds:g} seconds in the foreground"]
    elif PYTHON.match(name):
        return [reason for i, word in enumerate(arguments[:-1]) if word == "-c"
                for reason in python_waits(arguments[i + 1])]
    elif name == "watch":
        return ["watch reruns a command in the foreground"]
    elif name == "gh":
        arguments = without_repo_flag(arguments)
        if arguments[:2] == ["pr", "checks"] and any(w == "--watch" or w.startswith("--watch=") for w in arguments):
            return ["`gh pr checks --watch` waits on the checks in the foreground"]
        if arguments[:2] == ["run", "watch"]:
            return ["`gh run watch` waits on the run in the foreground"]
    elif is_shell(name):
        return [reason for i, word in enumerate(arguments[:-1]) if word.startswith("-") and "c" in word.lstrip("-")
                for reason in waits(arguments[i + 1], in_loop)]
    elif name == "eval":
        return waits(" ".join(arguments), in_loop)
    return []


class Frame:
    """An open loop or group, with the waits found in it so far."""

    def __init__(self, kind: str, keyword: str = "") -> None:
        self.kind = kind
        self.keyword = keyword  # a loop's while, until, for or select
        self.in_condition = kind == "loop"  # a loop reads its condition until `do`
        self.found: list[str] = []
        self.pipeline: list[str] = []  # the waits of the pipeline being read, dropped if it ends with &
        self.words: list[str] = []


def operators(run: str) -> list[str]:
    """A run of punctuation, such as `);` or `)|`, as the shell's operators in it."""
    found = []
    while run:
        operator = next((op for op in OPERATORS if run.startswith(op)), run[0])
        found.append(operator)
        run = run[len(operator):]
    return found


def tokens(command: str, bodies: bool = True) -> list[str]:
    """The command line's words and operators, here-document bodies read as commands too, so no shell parsing the
    guard gets wrong can hide a line: the kill, push and merge guards read lines so. With `bodies` false, as the wait
    guard reads them, a here-document's body is left out (split_heredocs), which can hide nothing those guards
    guard. Raises ValueError when the quoting can't be read, or, without bodies, a here-document has no terminator
    line. Each newline stays before the `;` that stands for it, so a comment ends with its line, as the shell ends it,
    and never hides the lines after it."""
    text, ended = (command, True) if bodies else split_heredocs(command)
    if not ended:
        raise ValueError("a here-document has no terminator line")
    lexer = shlex.shlex(text.replace("\n", "\n;"), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    found: list[str] = []
    for token in lexer:
        found += operators(token) if token and set(token) <= PUNCTUATION else [token]
    return found


def raw_sleeps(command: str) -> list[str]:
    """The long sleeps in a line whose quoting can't be read, found in its plain text."""
    found = []
    for argument in RAW_SLEEP.findall(raw_text(command)):
        seconds = sleep_seconds([argument])
        if seconds is not None and seconds > MAX_SLEEP_SECONDS:
            found.append(f"`sleep {argument}` waits {seconds:g} seconds in the foreground")
    return found


def waits(command: str, in_loop: bool = False) -> list[str]:
    """A reason for each foreground wait a command line holds, or none when it never waits in the foreground. A line
    whose quoting shlex can't read, such as a $(...) holding quotes inside a double-quoted word, which the shell
    reads fine, runs, unless its plain text holds a long sleep."""
    try:
        words = tokens(command, bodies=False)
    except ValueError:
        return raw_sleeps(command)
    stack = [Frame("top")]
    jobs: list[str] = []  # the waits of the jobs the line started in the background that no wait has blocked on yet

    def looping() -> bool:
        return in_loop or any(frame.kind == "loop" for frame in stack)

    def end_command() -> None:
        frame = stack[-1]
        if not frame.words:
            return
        program = program_words(frame.words)
        if frame.in_condition:
            if frame.words[0] == "do":
                frame.in_condition = False
            elif program and (name := PurePath(program[0]).name) in ENDLESS.get(frame.keyword, ()):
                frame.pipeline.append(f"an endless `{frame.keyword} {name}` loop polls in the foreground")
        if program and PurePath(program[0]).name == "wait":
            frame.pipeline += jobs  # a wait blocks on the line's jobs, so their waits become its own
            jobs.clear()
        else:
            frame.pipeline += command_waits(frame.words, looping())
        frame.words = []

    def end_pipeline(background: bool) -> None:
        end_command()
        frame = stack[-1]
        (jobs if background else frame.found).extend(frame.pipeline)
        frame.pipeline = []

    def close(kinds: set[str]) -> None:
        if len(stack) == 1 or stack[-1].kind not in kinds:
            return
        end_pipeline(background=False)
        closed = stack.pop()
        stack[-1].pipeline += closed.found  # the closed loop or group joins the parent's pipeline, so & covers it

    skip_next = False
    for token in words:
        frame = stack[-1]
        if skip_next:
            skip_next = False
        elif token in LIST_SEPARATORS:
            end_pipeline(background=False)
        elif token == BACKGROUND:
            end_pipeline(background=True)
        elif token in PIPES:
            end_command()
        elif set(token) <= set("<>&"):
            # A redirection names its file or descriptor in the next word, and a descriptor number before it, as
            # in 2>&1, reads as a word of its own.
            skip_next = True
            if frame.words and frame.words[-1].isdigit():
                frame.words.pop()
        elif not frame.words and token in LOOPS:
            stack.append(Frame("loop", token))
        elif not frame.words and token == "done":
            close({"loop"})
        elif token == "(" or (token == "{" and not frame.words):
            stack.append(Frame("group"))  # a subshell, a command substitution after its $, or a brace group
        elif token == ")" or (token == "}" and not frame.words):
            close({"group"})
        else:
            frame.words.append(token)
    while len(stack) > 1:
        close({stack[-1].kind})
    end_pipeline(background=False)
    return stack[0].found


def colony_toml(cwd: str, name: str = "colony.toml") -> str:
    """The text of the repo's .colony/colony.toml, or of another file there by `name`: the one in
    $CLAUDE_PROJECT_DIR, else in cwd, else beside this script's copy, or "" when there is none."""
    places = [os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd, str(Path(__file__).resolve().parents[2])]
    for place in places:
        path = Path(place) / ".colony" / name if place else None
        if path is None or not path.is_file():
            continue
        try:
            return path.read_text()
        except OSError:
            continue
    return ""


def project_base(text: str) -> str:
    """[project] base in a colony.toml's text, or ""."""
    project = re.split(r"^\s*\[(?!project\])", text.split("[project]", 1)[-1], maxsplit=1, flags=re.M)[0]
    found = BASE.search(project)
    return found[1] if found else ""


def current_branch(cwd: str) -> str:
    """The branch checked out in cwd, or "" when git can't say."""
    try:
        run = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=cwd or None,
                             capture_output=True, text=True, timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip() if run.returncode == 0 else ""


def default_branch(cwd: str) -> str:
    """The repo's default branch, origin's HEAD as git remembers it, else main."""
    try:
        run = subprocess.run(["git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], cwd=cwd or None,
                             capture_output=True, text=True, timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return "main"
    found = run.stdout.strip().removeprefix("refs/remotes/origin/") if run.returncode == 0 else ""
    return found or "main"


def table(text: str, name: str) -> str:
    """The body of a TOML text's [name] table, up to the next table header, or "" when it has none."""
    for header in TABLE_HEADER.finditer(text):
        label = header[0].split("#", 1)[0].strip()
        if not label.startswith("[[") and label.strip("[] \t") == name:
            rest = text[header.end():]
            following = TABLE_HEADER.search(rest)
            return rest[:following.start()] if following else rest
    return ""


def strings(body: str, key: str) -> list[str] | None:
    """A TOML table body's array of strings under `key`: [] when the key is missing, None when it can't be read."""
    start = re.search(rf"^[ \t]*{re.escape(key)}[ \t]*=[ \t]*\[", body, re.M)
    if not start:
        return []
    read = array_at(body, start.end())
    return read[0] if read else None


def array_at(body: str, at: int) -> tuple[list[str], int] | None:
    """The strings of a TOML array whose `[` ends just before `at`, and where the array ends, or None when it can't be
    read."""
    found: list[str] = []
    while True:
        item = TOML_ITEM.match(body, at)
        if item is None:
            return None
        if item[0] == "]":
            return found, item.end()
        if item[1] is not None:
            found.append(re.sub(r"\\(.)", r"\1", item[1]))
        elif item[2] is not None:
            found.append(item[2])
        at = item.end()


def inline_lists(body: str, key: str) -> dict[str, list[str]] | None:
    """A TOML table body's inline table of string arrays under `key`, such as `merge_other = {"acme/web" =
    ["main"]}`, with each name in lower case: {} when the key is missing, None when it can't be read."""
    start = re.search(rf"^[ \t]*{re.escape(key)}[ \t]*=[ \t]*\{{", body, re.M)
    if not start:
        return {}
    found: dict[str, list[str]] = {}
    at = start.end()
    while True:
        at = INLINE_GAP.match(body, at).end()
        if body[at:at + 1] == "}":
            return found
        entry = INLINE_ENTRY.match(body, at)
        read = array_at(body, entry.end()) if entry else None
        if read is None:
            return None
        found[entry[1].lower()] = [*found.get(entry[1].lower(), []), *read[0]]
        at = read[1]


def committed_toml(cwd: str, branches: list[str]) -> str | None:
    """The colony.toml on origin's copy of a branch on this computer, for the first of `branches` that has one, read
    with git's replace refs ignored, or None. It only widens what the guard protects: a ref under refs/remotes/ lives
    on this computer, so it never decides what the person allows, which Allowance reads from the code host."""
    for branch in dict.fromkeys(branches):
        try:
            run = subprocess.run(["git", "--no-replace-objects", "show",
                                  f"refs/remotes/origin/{branch}:.colony/colony.toml"],
                                 cwd=cwd or None, capture_output=True, text=True, timeout=time_left(5))
        except (OSError, subprocess.SubprocessError):
            return None
        if run.returncode == 0:
            return run.stdout
    return None


def project_value(text: str, key: str) -> str:
    """A string key of a colony.toml's [project] table, such as integration, or ""."""
    found = re.search(rf'^[ \t]*{re.escape(key)}[ \t]*=[ \t]*"([^"\n]+)"', table(text, "project"), re.M)
    return found[1].strip() if found else ""


def long_lived(text: str) -> list[str]:
    """The project's other long-lived branches a colony.toml names, as branches.py reads them: [project] integration,
    [project] release and [release] long_lived."""
    named = [project_value(text, "integration"), project_value(text, "release")]
    return [*filter(None, named), *(strings(table(text, "release"), "long_lived") or [])]


def protected_branches(cwd: str, text: str | None = None) -> list[str]:
    """The branches no push may rewrite, and none may update without the person's yes: the base in the working copy
    and in origin's copy, the repo's default branch, and both copies' [safety] protect, [safety] land_direct and
    long-lived branches ([project] integration and release, [release] long_lived), and dev and main always, since the
    default branch comes from origin's HEAD on this computer, a ref an agent could move. Origin's copy is read from a
    ref on this computer too, so it only ever adds names. `text` is the working copy's colony.toml when given, such as
    a sibling repo's own, else colony_toml's."""
    text = colony_toml(cwd) if text is None else text
    base, default = project_base(text) or "main", default_branch(cwd)
    extra = [*(strings(table(text, SAFETY), "protect") or []), *(strings(table(text, SAFETY), "land_direct") or []),
             *long_lived(text)]
    committed = committed_toml(cwd, [default, base])
    if committed is not None:
        extra += [*(strings(table(committed, SAFETY), "protect") or []),
                  *(strings(table(committed, SAFETY), "land_direct") or []), *filter(None, [project_base(committed)]),
                  *long_lived(committed)]
    return list(dict.fromkeys([base, default, *extra, *ALWAYS_PROTECTED]))


def remote_url(cwd: str, remote: str, push: bool = True) -> str:
    """Where git really goes for `remote`, a remote's name or a URL: with its pushurl (for a push) and git's url
    rewrites applied, as `git remote get-url` and `git ls-remote --get-url` say, or "" when git can't say."""
    if not remote:
        return ""
    named = not any(mark in remote for mark in ":/\\") and not remote.startswith((".", "~"))
    argv = (["git", "remote", "get-url", *(["--push"] if push else []), remote] if named
            else ["git", "ls-remote", "--get-url", remote])
    try:
        run = subprocess.run(argv, cwd=cwd or None, capture_output=True, text=True, timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip().splitlines()[0] if run.returncode == 0 and run.stdout.strip() else ""


def repo_of(url: str) -> tuple[str, str]:
    """A repo URL's host and owner/name, such as ("github.com", "acme/demo"), or ("", "") for no repo on a code
    host, such as a folder."""
    found = ORIGIN.match(url.strip())
    return (found[1].lower(), found[2]) if found else ("", "")


def origin_repo(cwd: str) -> tuple[str, str]:
    """origin's host and owner/name, from where `git remote get-url origin` says it is, or ("", "") when origin is no
    repo on a code host, or there is none."""
    return repo_of(remote_url(cwd, "origin", push=False))


def same_repo(one: tuple[str, str], other: tuple[str, str]) -> bool:
    """Whether two (host, owner/name) pairs name one repo on a code host."""
    return bool(one[1]) and one[0] == other[0] and one[1].lower() == other[1].lower()


def host_toml(host: str, repo: str, ref: str = "") -> str | None:
    """The colony.toml on a branch of the repo on its code host, read with `gh api`, `ref` "" for the default branch,
    or None when gh can't read it."""
    path = f"repos/{repo}/contents/.colony/colony.toml" + (f"?ref={quote(ref, safe='')}" if ref else "")
    argv = ["gh", "api", *(["--hostname", host] if host and host != "github.com" else []),
            "-H", "Accept: application/vnd.github.raw", path]
    try:
        run = gh_read(argv)
    except (OSError, subprocess.SubprocessError):
        return None
    return run.stdout if run.returncode == 0 else None


class Allowance:
    """The branches the person allows merges and pushes into, at one destination: a remote's name or a repo's URL.
    A [safety] merge_into pattern counts only when the working copy names it and so does the colony.toml on the
    destination repo's default branch on its code host, which no agent may push to. It counts only when the
    destination really is origin's repo, after git's pushurl and url rewrites, so a push to any other URL or remote
    gets no yes. A ref or a file on this computer counts for nothing here, since an agent can rewrite one. The host
    is read once, and only when a branch the working copy names is asked about, so a push of an agent's own branch
    makes no network call. When the host can't be read, nothing is allowed."""

    def __init__(self, cwd: str, destination: str = "origin", key: str = "merge_into") -> None:
        self.cwd, self.destination, self.key = cwd, destination, key
        self.named = strings(table(colony_toml(cwd), SAFETY), key) or []
        self.trusted: list[str] | None = None

    def host_named(self) -> list[str]:
        """The patterns under `key`, merge_into or push_tags, the copy on the destination's default branch names."""
        if self.trusted is None:
            self.trusted = []
            host, repo = repo_of(remote_url(self.cwd, self.destination))
            if same_repo((host, repo), origin_repo(self.cwd)):
                default = host_toml(host, repo)
                self.trusted = (strings(table(default, SAFETY), self.key) or []) if default is not None else []
        return self.trusted

    def permits(self, branch: str) -> bool:
        """Whether the person allows merges and pushes into this branch, or for push_tags, a push of this tag."""
        patterns = [pattern for pattern in self.named if fnmatch.fnmatchcase(branch, pattern)]
        return bool(patterns) and any(pattern in self.host_named() for pattern in patterns)


def land_refusal(cwd: str, branch: str) -> str:
    """Why `colony land` may not push a card's branch straight onto `branch`, or "". The person allows it for a
    branch `[safety] land_direct` names in the working copy and in the colony.toml on origin's default branch on the
    code host, as merge_into counts (Allowance). The push guard still refuses every other push to that branch, since
    land_direct protects it (protected_branches); colony land checks the tier and the fast check itself."""
    if not BRANCH.fullmatch(branch):
        return f"`{branch}` is not a plain branch name"
    allowance = Allowance(cwd, "origin", "land_direct")
    if not allowance.named:
        return f"[safety] land_direct names no branch, so nothing lands straight on {branch}"
    if not allowance.permits(branch):
        return (f"{branch} matches no [safety] land_direct name that both this copy and the colony.toml on origin's "
                "default branch name")
    return ""


def other_named(text: str | None, repo: str) -> list[str]:
    """The branch names and patterns a colony.toml's [safety] merge_other names for another repo, owner/name."""
    return (inline_lists(table(text or "", SAFETY), OTHER) or {}).get(repo.lower(), [])


def others_named(cwd: str) -> bool:
    """Whether the working copy's [safety] merge_other names any branch of another repo."""
    return any((inline_lists(table(colony_toml(cwd), SAFETY), OTHER) or {}).values())


def other_permits(cwd: str, there: tuple[str, str], branch: str) -> bool:
    """Whether the person allows a merge into, or a tag push onto, `branch` of another repo, `there` as (host,
    owner/name): a [safety] merge_other pattern for that repo counts only when the working copy names it and so does
    the colony.toml on origin's default branch on the code host, as merge_into counts (Allowance). The other repo
    must be on origin's host. When the host can't be read, nothing is allowed."""
    mine = origin_repo(cwd)
    if not there[1] or not mine[1] or there[0] != mine[0]:
        return False
    patterns = [pattern for pattern in other_named(colony_toml(cwd), there[1]) if fnmatch.fnmatchcase(branch, pattern)]
    if not patterns:
        return False
    trusted = other_named(host_toml(*mine), there[1])
    return any(pattern in trusted for pattern in patterns)


def permitted(branch: str, allowed: list[str]) -> bool:
    """Whether a list of merge_into patterns names this branch, as a name or a pattern such as release/*."""
    return any(fnmatch.fnmatchcase(branch, pattern) for pattern in allowed)


def branch_name(target: str) -> str:
    """A refspec's destination as a branch name: refs/heads/main and heads/main are main."""
    for prefix in ("refs/heads/", "heads/"):
        if target.startswith(prefix):
            return target[len(prefix):]
    return target


def reached(target: str, protected: list[str]) -> str:
    """The protected branch a refspec's destination names, or matches when it is a pattern such as refs/heads/*, or
    "". Git reads a destination such as heads/main as refs/heads/main, and its * matches across slashes, as fnmatch's
    does. A protected pattern, such as release/*, reaches each branch it matches."""
    for branch in protected:
        if any(mark in branch for mark in "*?["):
            if fnmatch.fnmatchcase(branch_name(target), branch):
                return branch_name(target)
        elif any(fnmatch.fnmatchcase(name, target) for name in (branch, f"heads/{branch}", f"refs/heads/{branch}")):
            return branch
    return ""


def config_key(key: str) -> str:
    """A config key the way git config prints it: the section and the name in lower case, a subsection as written."""
    section, _, rest = key.partition(".")
    subsection, dot, name = rest.rpartition(".")
    return f"{section.lower()}.{subsection}{dot}{name.lower()}"


def reaches(target: str, protected: list[str]) -> list[str]:
    """Every protected branch a refspec's destination names or matches, as reached finds each one."""
    return list(dict.fromkeys(found for branch in protected if (found := reached(target, [branch]))))


def git_alias(name: str, cwd: str, overrides: list[tuple[str, str | None]]) -> str | None:
    """What a git alias stands for: the line's own `-c alias.<name>=` value first, else git config's, "" for one a
    --config-env value sets, which the guard can't see, or None when `name` is no alias."""
    for key, value in reversed(overrides):
        if config_key(key) == f"alias.{name.lower()}":
            return "" if value is None else value
    try:
        run = subprocess.run(["git", "config", "--get", f"alias.{name}"], cwd=cwd or None, capture_output=True,
                             text=True, timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return None
    return run.stdout.strip() if run.returncode == 0 else None


def config_target(arguments: list[str]) -> str:
    """The key a `git config` with these arguments writes, or "" when it only reads."""
    words, skip = [], False
    for word in arguments:
        if skip:
            skip = False
        elif word in ("-f", "--file", "--blob", "--type", "--default", "--comment"):
            skip = True
        elif not word.startswith("-"):
            words.append(word)
    if any(word in CONFIG_READS for word in arguments) or words[:1] in (["get"], ["list"]):
        return ""
    if words[:1] in (["set"], ["unset"]):
        return words[1] if len(words) > 1 else ""
    writes = any(word in CONFIG_WRITES for word in arguments) or len(words) > 1
    return words[0] if words and writes else ""


def forges(command: str, arguments: list[str], overrides: list[tuple[str, str | None]]) -> str:
    """Why a git command rewrites what the guard reads as origin's: a ref under refs/remotes/, origin's address, or
    what a fetch writes into refs/remotes/; "" for any other git command."""
    words = [word for word in arguments if not word.startswith("-")]
    if command in ("fetch", "pull", "remote") and any(REMOTE_KEYS.match(config_key(key)) for key, _ in overrides):
        return f"`git -c` changes where origin is, or what `git {command}` writes into refs/remotes/"
    if command in ("update-ref", "symbolic-ref") and any(word.startswith("refs/remotes/") for word in arguments):
        return f"`git {command}` rewrites a ref under refs/remotes/, which the guard reads as origin's"
    if command in ("fetch", "pull") and any("refs/remotes/" in word.partition(":")[2] for word in words if ":" in word):
        return f"`git {command}` writes into refs/remotes/ by hand, which the guard reads as origin's"
    if command == "remote" and words[:1] == ["set-head"] and len(words) >= 3:
        return "`git remote set-head` with a branch points origin's HEAD by hand, which the guard reads"
    if command == "remote" and words[:1] in (["set-url"], ["rename"], ["remove"], ["rm"]) and words[1:2] == ["origin"]:
        return f"`git remote {words[0]} origin` changes origin, which the guard reads to know this repo"
    if command == "config" and (any(word in ("-e", "--edit") for word in arguments) or words[:1] == ["edit"]):
        return "`git config --edit` can change where origin is, which the guard reads, so ask the person"
    if command == "config" and (key := config_target(arguments)) and REMOTE_KEYS.match(config_key(key)):
        return f"`git config {key}` changes where origin is, or what a fetch writes into refs/remotes/"
    return ""


def sequence(line: list[str]) -> list[tuple[list[str], str, str]]:
    """A line's simple commands in order, each as (its words, the operator before it, the operator after it), "" at
    the line's ends. A redirection's file and a descriptor number before it are left out, and so are a group's
    braces."""
    found: list[tuple[list[str], str, str]] = []
    words: list[str] = []
    before, skip = "", False
    for token in line:
        if skip:
            skip = False
        elif token in REDIRECTIONS:
            skip = True
            if words and words[-1].isdigit():
                words.pop()
        elif token and set(token) <= PUNCTUATION:
            if words:
                found.append((words, before, token))
                words = []
            before = token
        elif token not in ("{", "}"):
            words.append(token)
    return [*found, (words, before, "")] if words else found


def simple_commands(line: list[str]) -> list[list[str]]:
    """A line's simple commands, each as its words (sequence)."""
    return [words for words, _, _ in sequence(line)]


def run_program(words: list[str]) -> list[str]:
    """A simple command's program and its arguments, past program_words' assignments and wrappers, and past sudo or
    doas with their options."""
    return command_parts(words)[1]


def command_parts(words: list[str]) -> tuple[list[str], list[str]]:
    """A simple command's words before the program it runs, found by position, with env's -S strings split and sudo
    or doas and their options among them, and the program with its arguments (run_program)."""
    head, program = program_parts(words)
    while program and PurePath(program[0]).name in ELEVATORS:
        options, index = ELEVATORS[PurePath(program[0]).name], 1
        while index < len(program) and program[index].startswith("-"):
            index += 2 if program[index] in options else 1
        inner_head, inner = program_parts(program[index:])
        head, program = [*head, *program[:index], *inner_head], inner
    return head, program


def moving_word(word: str) -> bool:
    """Whether a word before a command's program moves the command to another folder: -C, -D, --chdir, --git-dir or
    --work-tree (FOLDER_OPTIONS), -C or -D inside a short option group such as env's -iC, or any prefix of --chdir
    that getopt takes for it, such as env's --c."""
    name = word.partition("=")[0]
    return (name in FOLDER_OPTIONS or bool(MOVING_GROUP.match(word))
            or (len(name) > 2 and name.startswith("--") and "--chdir".startswith(name)))


def shell_lines(name: str, arguments: list[str]) -> list[str]:
    """The command lines a shell's -c, or an eval, runs."""
    if name == "eval":
        return [" ".join(arguments)]
    return [arguments[i + 1] for i, word in enumerate(arguments[:-1])
            if word.startswith("-") and not word.startswith("--") and "c" in word[1:]]  # -c, -ec, -lc; never --norc


def fed(arguments: list[str], program: str, known: frozenset[str], words: set[str]) -> str:
    """The subcommand of `program` an xargs line runs with words the guard can't see, when it is one of `words` or
    may be an alias, else ""."""
    names = [PurePath(word).name for word in arguments]
    if program not in names:
        return ""
    rest = [word for word in arguments[names.index(program) + 1:] if not word.startswith("-")]
    return next((word for word in rest if word in words), "") or (rest[0] if rest and rest[0] not in known else "")


def remotes(cwd: str) -> list[str]:
    """The remotes this clone names, as `git remote` lists them."""
    try:
        run = subprocess.run(["git", "remote"], cwd=cwd or None, capture_output=True, text=True, timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return []
    return run.stdout.split() if run.returncode == 0 else []


def git_config(cwd: str, key: str) -> list[str]:
    """Every value git config holds for a key here, or ["?"] when git can't say, which counts as one."""
    try:
        run = subprocess.run(["git", "config", "--get-all", key], cwd=cwd or None, capture_output=True, text=True,
                             timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return ["?"]
    return run.stdout.split("\n")[:-1] if run.returncode == 0 else [] if run.returncode == 1 else ["?"]


def one_repo(one: str, other: str) -> bool:
    """Whether two addresses git gives name one repo: the same owner/name on the same host, or the same address."""
    first, second = repo_of(one), repo_of(other)
    return same_repo(first, second) if first[1] or second[1] else bool(one) and one == other


def push_refusal(arguments: list[str], cwd: str, protected: list[str], changed: str = "") -> str:
    """Why a `git push` with these arguments, the words after `push`, takes no allowed form, or "". The allowed form
    is `[flags] <remote> <source>:refs/heads/<branch>`, with PUSH_FLAGS alone: a full destination, so git applies no
    refmap and no push.default. The source is HEAD or a plain branch name. The remote is one this clone names, with no
    remote.<name>.push or remote.<name>.mirror in its config, whose push address, after its pushurl and git's
    pushInsteadOf, is the repo it fetches from. The branch is a plain name that isn't protected. For HEAD, the branch
    checked out mustn't be protected either, and nothing before the push on its line (`changed`) may change it."""
    words = []
    for word in arguments:
        if word.startswith("-") and word != "-":
            if word not in PUSH_FLAGS:
                return f"`{word}` is not part of an allowed push"
        else:
            words.append(word)
    if len(words) != 2:
        return "this push names no remote and branch" if not words else \
            "a push names exactly one remote and one branch"
    remote, spec = words
    if not REMOTE_NAME.fullmatch(remote) or remote not in remotes(cwd):
        return f"`{remote}` is no remote this clone names"
    if spec.startswith("refs/tags/"):
        allowance = Allowance(cwd, remote, "push_tags")
        if allowance.named:
            return tag_refusal(arguments, remote, spec[len("refs/tags/"):], allowance, cwd)
    source, colon, destination = spec.partition(":")
    if not colon or not destination.startswith("refs/heads/"):
        return f"`{spec}` names no full destination, such as HEAD:refs/heads/<branch>"
    branch, head = destination[len("refs/heads/"):], source == "HEAD"
    if not source:
        return f"`{spec}` deletes {branch}"
    if not head and not BRANCH.fullmatch(source):
        return f"`{source}` is not HEAD or a plain branch name"
    if not BRANCH.fullmatch(branch):
        return f"`{destination}` is not a plain branch"
    if hit := reached(branch, protected):
        if permitted(hit, strings(table(colony_toml(cwd), SAFETY), "land_direct") or []):
            return f"{hit} is protected, and a lead lands a TINY or SMALL branch on it only with `colony land <branch>`"
        return f"{hit} is protected"
    for key in (f"remote.{remote}.push", f"remote.{remote}.mirror"):
        if git_config(cwd, key):
            return f"`{remote}` has {key} in git config, which can send a push elsewhere"
    if head:
        if changed:
            return f"{changed} on this line can change the branch HEAD names"
        current = current_branch(cwd)
        if not current:
            return "HEAD is no branch here"
        if hit := reached(current, protected):
            return f"{hit}, the branch checked out, is protected"
    fetch, push = remote_url(cwd, remote, push=False), remote_url(cwd, remote, push=True)
    if not fetch or not push:
        return f"git can't say where `{remote}` pushes"
    if not one_repo(fetch, push):
        return f"`{remote}` pushes to {push}, not to the repo it fetches from"
    return ""


def tag_refusal(arguments: list[str], remote: str, tag: str, allowance: Allowance, cwd: str) -> str:
    """Why `git push <remote> refs/tags/<tag>` isn't allowed, or "". The person allows a tag whose name a [safety]
    push_tags pattern matches, in the working copy and in the copy on the remote's default branch, read from the code
    host. The push names the tag in full, with no colon, so git sends the local tag under its own name. It can only
    create a tag: git refuses to move a tag the remote has unless the push is forced, so `--force-with-lease` is
    refused here, and a `+`, a delete, `--force`, `--tags` and `--mirror` never take this form. The remote is checked
    as for a branch."""
    if "--force-with-lease" in arguments:
        return "`--force-with-lease` can move a tag the remote has, and a tag push may only create one"
    if not BRANCH.fullmatch(tag):
        return f"`refs/tags/{tag}` is not a plain tag name"
    if not allowance.permits(tag):
        return (f"`{tag}` matches no [safety] push_tags pattern that both this copy and the colony.toml on "
                f"`{remote}`'s default branch name")
    return remote_refusal(cwd, remote)


def other_tag_refusal(target: str, there: tuple[str, str], tag: str, cwd: str) -> str:
    """Why `git -C <target> push origin refs/tags/<tag>`, a tag push into another repo, `there`, isn't allowed, or "".
    The person allows it when [safety] merge_other names a branch of that repo in this working copy and in the
    colony.toml on this repo's default branch on the code host (other_permits), and the tag's commit is on such a
    branch on the code host: its compare of the branch with the commit says the branch is behind it or identical. A
    copy of the branch on this computer counts for nothing, since an agent can move a ref. The push names the tag in
    full, so it only creates one, and the remote is checked as for any push (remote_refusal). When the host can't be
    read, the push is refused."""
    if not BRANCH.fullmatch(tag):
        return f"`refs/tags/{tag}` is not a plain tag name"
    branches = [branch for branch in other_named(colony_toml(cwd), there[1])
                if BRANCH.fullmatch(branch) and other_permits(cwd, there, branch)]
    if not branches:
        return (f"a tag push into {there[1]} needs a branch of it that [safety] merge_other names in both this copy "
                "and the colony.toml on this repo's default branch")
    commit = git_line(target, "--no-replace-objects", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return f"`{tag}` names no commit in {target}"

    def holds(branch: str) -> bool:
        found, _ = host_json(there[0], f"repos/{there[1]}/compare/{quote(branch, safe='')}...{commit}")
        return isinstance(found, dict) and found.get("status") in ("behind", "identical")

    if not any(holds(branch) for branch in branches):
        return f"`{tag}` is on no branch of {there[1]} that [safety] merge_other names, {', '.join(branches)}"
    return remote_refusal(target, "origin")


def remote_refusal(cwd: str, remote: str) -> str:
    """Why a push to `remote` could land elsewhere than the repo it fetches from, or "": a push refspec or mirror in
    its git config, or a push address, after its pushurl and git's pushInsteadOf, in another repo."""
    for key in (f"remote.{remote}.push", f"remote.{remote}.mirror"):
        if git_config(cwd, key):
            return f"`{remote}` has {key} in git config, which can send a push elsewhere"
    fetch, push = remote_url(cwd, remote, push=False), remote_url(cwd, remote, push=True)
    if not fetch or not push:
        return f"git can't say where `{remote}` pushes"
    if not one_repo(fetch, push):
        return f"`{remote}` pushes to {push}, not to the repo it fetches from"
    return ""


def git_line(folder: str, *arguments: str) -> str:
    """What one git command run in `folder` prints, stripped, or "" when it fails."""
    try:
        run = subprocess.run(["git", *arguments], cwd=folder or None, capture_output=True, text=True,
                             timeout=time_left(5))
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip() if run.returncode == 0 else ""


def main_checkout(folder: str) -> Path | None:
    """The main checkout of the repo `folder` is in, a worktree's too: the folder that holds its common .git, or None
    for no repo, or a bare one."""
    common = git_line(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return None
    path = Path(common).resolve()
    return path.parent if path.name == ".git" else None


def local_tomls(cwd: str) -> list[str]:
    """The text of each .colony/colony.local.toml this computer keeps for the session's repo: the one in the repo of
    $CLAUDE_PROJECT_DIR and of cwd, and in each one's main checkout. Git never tracks them."""
    folders: list[Path] = []
    for place in (os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd):
        if not place:
            continue
        top = git_line(place, "rev-parse", "--show-toplevel")
        folders += [Path(top).resolve()] if top else []
        folders += [found] if (found := main_checkout(place)) else []
    texts = []
    for folder in dict.fromkeys(folders):
        try:
            texts.append((folder / ".colony" / LOCAL_TOML).read_text())
        except OSError:
            continue
    return texts


def source_checkouts(cwd: str) -> list[Path]:
    """The Colony checkouts `[colony] source` names in this computer's colony.local.toml files for the session's repo,
    each as its resolved folder. Every file counts here, a worktree's too, since each named folder only adds to what
    the file guard protects."""
    found: list[Path] = []
    for text in local_tomls(cwd):
        for named in SOURCE_KEY.findall(table(text, "colony")):
            try:
                found.append(Path(os.path.expanduser(named.strip())).resolve())
            except (OSError, RuntimeError, ValueError):
                continue
    return list(dict.fromkeys(found))


def disk_identity(place: Path) -> tuple[int, int] | None:
    """The folder or file at `place` as the disk knows it, its device and file number, or None when it is missing or
    the file system gives no file number. Every spelling of one place has the same identity, such as C:/x,
    //localhost/C$/x and //?/C:/x on Windows, where their text differs."""
    try:
        status = os.stat(place)
    except (OSError, ValueError):
        return None
    return (status.st_dev, status.st_ino) if status.st_ino else None


def same_place(one: Path, other: Path) -> bool:
    """Whether two paths name one folder or file: by text, or by their identity on disk."""
    if os.path.normcase(str(one)) == os.path.normcase(str(other)):
        return True
    known = disk_identity(other)
    return known is not None and disk_identity(one) == known


def inside_folder(target: Path, root: Path) -> bool:
    """Whether `target` is `root` or inside it, however either path is spelled, and when either doesn't exist yet,
    such as a cache folder no release was installed in: its text under root's, or one of its folders is root's
    nearest folder that exists, on disk, with root's remaining names next."""
    if target == root or root in target.parents:
        return True
    base = next((place for place in (root, *root.parents) if disk_identity(place)), None)
    if base is None:
        return False
    known, rest = disk_identity(base), [os.path.normcase(part) for part in root.relative_to(base).parts]
    for place in (target, *target.parents):
        if disk_identity(place) == known:
            tail = [os.path.normcase(part) for part in target.relative_to(place).parts]
            if tail[:len(rest)] == rest:
                return True
    return False


def file_refusal(path: str, cwd: str) -> str:
    """Why Claude Code's Write, Edit, MultiEdit or NotebookEdit may not change the file at `path`, or "". Three kinds
    of file decide which code runs for the repo, so no session writes them through these tools, and the person edits
    them outside Claude Code: any colony.local.toml, which names [colony] source and push_from; anything in a .git
    folder, and a worktree's .git file, which names the repo the launcher reads its colony.local.toml from; the
    pinned releases the launcher installs under ~/.cache/puffin-colony; and the files of a checkout [colony] source
    names, outside the worktrees made from it. A symlink counts as the file it names."""
    try:
        target = Path(os.path.abspath(os.path.join(cwd, os.path.expanduser(path)))).resolve()
    except (OSError, RuntimeError, ValueError):
        return f"the guard can't tell which file {path} is"
    parts = [part.lower() for part in target.parts]
    if parts and parts[-1] == LOCAL_TOML:
        return (f"{target.as_posix()} names the Colony code and the sibling repositories this computer trusts, so "
                "only the person edits it, outside Claude Code")
    if ".git" in parts:
        return (f"{target.as_posix()} is git's own, and a worktree's .git file names the repo whose "
                f"{LOCAL_TOML} the launcher reads, so only git and the person change it")
    colony = Path.home() / ".colony"
    try:
        colony = colony.resolve()
    except (OSError, RuntimeError):
        pass
    if inside_folder(target, colony / "sessions"):
        return (f"{target.as_posix()} is the identity Colony saved for a session, which the merge guard reads its "
                "person and lead from, so only Colony writes it")
    if parts and parts[-1] == APPROVALS and same_place(target.parent.parent, colony):
        return (f"{target.as_posix()} holds the person's approvals, which the merge guard and the permission hook "
                "read, so only `colony approve` at the person's own terminal writes it")
    if parts and parts[-1] == MERGES and same_place(target.parent.parent, colony):
        return (f"{target.as_posix()} holds each lead's merge mode, which the merge guard reads, so only "
                "`colony merges` at the person's own terminal writes it")
    if parts and parts[-1] == MERGE_YESES and same_place(target.parent.parent, colony):
        return (f"{target.as_posix()} holds the person's yes to each pull request in ask mode, which the merge guard "
                "reads, so only `colony merges yes <pr>` at the person's own terminal writes it")
    if parts and parts[-1] == GATES and same_place(target.parent.parent, colony):
        return (f"{target.as_posix()} holds the head commits batches gated, which the ready guard reads, so only "
                "`colony batch` writes it")
    if parts and parts[-1] == YES_LOG and same_place(target.parent.parent, colony):
        return (f"{target.as_posix()} logs what the person's yes did, which the merge guard reads before it lets a "
                "lead approve a release's production environment, so only the guard writes it")
    cache = Path(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")) / "puffin-colony"
    try:
        cache = cache.resolve()
    except (OSError, RuntimeError):
        pass
    if inside_folder(target, cache):
        return (f"{target.as_posix()} is in {cache.as_posix()}, the pinned releases the launcher runs, which only "
                "the launcher installs")
    for source in source_checkouts(cwd):
        if not inside_folder(target, source):
            continue
        folder = next((place for place in (target, *target.parents) if place.is_dir()), None)
        top = git_line(str(folder), "rev-parse", "--show-toplevel") if folder else ""
        if not top or same_place(Path(top), source):
            return (f"{target.as_posix()} is in {source.as_posix()}, the checkout [colony] source runs in place of "
                    "the pinned release, so only the person changes it: work in a worktree of it instead")
    return ""


def sibling_repos(cwd: str) -> list[Path]:
    """The repositories the person lets a session push its own branch from, `[safety] push_from` in this computer's
    colony.local.toml, each as its resolved folder."""
    listed: list[Path] = []
    for text in local_tomls(cwd):
        for folder in strings(table(text, SAFETY), "push_from") or []:
            try:
                listed.append(Path(os.path.expanduser(folder)).resolve())
            except (OSError, RuntimeError):
                continue
    return list(dict.fromkeys(listed))


def sibling_refusal(folder: str, arguments: list[str], cwd: str) -> str:
    """Why a `git -C <folder> push` with these arguments, the words after `push`, may not run, or "". It runs only
    when <folder> is in a repository `[safety] push_from` lists in this computer's colony.local.toml, a worktree of
    one too, and only in the form `-u origin HEAD:refs/heads/<branch>`, which push_refusal then checks in that
    repository, with its protected branches, this repo's, and dev and main always among them."""
    moved = "`git -C` on this line can change where git pushes"
    target = Path(os.path.expanduser(folder))
    try:
        target = (target if target.is_absolute() else Path(cwd or ".") / target).resolve(strict=True)
    except (OSError, RuntimeError):
        return f"{moved}, and {folder} is no folder"
    if len(arguments) == 2 and arguments[0] == "origin" and arguments[1].startswith("refs/tags/"):
        there = origin_repo(str(target))
        if there[1] and not same_repo(there, origin_repo(cwd)):
            return other_tag_refusal(str(target), there, arguments[1][len("refs/tags/"):], cwd)
    home = main_checkout(str(target))
    if home is None or home not in sibling_repos(cwd):
        return (f"{moved}, and {folder} is in no repository `[safety] push_from` lists in .colony/{LOCAL_TOML}: ask "
                f"your person to run `colony safety push-from <that repository>` once at their own terminal, or push "
                "from that repository's own session")
    if len(arguments) != 3 or arguments[0] not in ("-u", "--set-upstream") or arguments[1] != "origin" \
            or not arguments[2].startswith("HEAD:refs/heads/"):
        return f"a push from another repository takes one form alone: {SIBLING_FORM}"
    session = os.environ.get(SESSION_ENV, "").strip().lower()  # a helper's name, which Colony opens it under
    branch = arguments[2].removeprefix("HEAD:refs/heads/")
    if session and session != "lead" and not branch.lower().startswith(f"{session}/"):
        return (f"{session} pushes only its own branches from another repository, {session}/<card>, never "
                f"{branch}")
    top = git_line(str(target), "rev-parse", "--show-toplevel")
    try:
        text = (Path(top) / ".colony" / "colony.toml").read_text() if top else ""
    except OSError:
        text = ""
    protected = [*protected_branches(str(target), text), *protected_branches(cwd), *ALWAYS_PROTECTED]
    return push_refusal(arguments, str(target), list(dict.fromkeys(protected)))


def line_variable(line: list[str], pattern: re.Pattern) -> str:
    """The first variable a line sets that `pattern` names, before a command, alone, or through export, unset,
    declare, typeset or readonly, as `NAME`, or ""."""
    for words in simple_commands(line):
        head, program = command_parts(words)
        named = [word.partition("=")[0] for word in head if pattern.match(word)]
        name = PurePath(program[0]).name if program else ""
        if name in ("export", "unset", "declare", "typeset", "readonly"):
            named += [word.partition("=")[0] for word in program[1:] if pattern.match(word)]
        if named:
            return f"`{named[0]}`"
    return ""


def pushes(command: str, cwd: str, depth: int = 0, changed: str = "", moved: str = "") -> tuple[list[str], list[str]]:
    """A reason for each `git push` in the command line that takes none of the allowed forms (push_refusal), and one
    for each git command that rewrites what the guard reads as origin's (forges), or that the guard can't follow. It
    follows `sh -c`, `eval`, sudo and git aliases to the push. A push is refused whatever its words when its line
    sets a GIT_, HOME or XDG_CONFIG_HOME variable, moves it to another folder (a cd, `git -C`, `env -C`), or points
    git elsewhere (`-c`, --config-env, --git-dir, --work-tree): where git pushes is then the guard's guess, and the
    guard doesn't guess. `moved` carries such a change into a nested shell's line. A line whose quoting can't be read
    is refused whenever its text holds `git` and `push` anywhere."""
    try:
        line = tokens(command)
    except ValueError:
        if RAW_GIT.search(command) and "push" in command:
            return ["this line's quoting could not be read and it holds a git push, so run the push as a command "
                    "of its own"], []
        return [], []
    if depth > DEPTH:
        return ["this line nests shells, evals or aliases too deep for the guard to follow, so run it plainly"], []
    refused: list[str] = []
    updates: list[str] = []
    moved = moved or line_variable(line, GIT_VARIABLE)  # where git finds its repo and config, for the whole line
    for words in simple_commands(line):
        head, program = command_parts(words)  # assignments and wrappers, such as sudo -D or env -C
        name = PurePath(program[0]).name if program else ""
        wrapped = next((f"`{word.partition('=')[0]}`" for word in head if moving_word(word)), "")
        if name == "git":
            index, overrides, elsewhere = 1, [], moved or wrapped
            expanded = 0
            while True:
                while index < len(program) and program[index].startswith("-"):
                    option, value = program[index], program[index + 1] if index + 1 < len(program) else ""
                    if option == "-c":
                        key, equals, setting = value.partition("=")
                        overrides.append((key, setting if equals else "true"))  # -c <key> alone sets it to true
                    elif option.startswith("--config-env"):  # --config-env=<key>=<variable>, or the pair as the value
                        overrides.append(((option.partition("=")[2] or value).rpartition("=")[0], None))
                    if option.partition("=")[0] in ("-C", "--git-dir", "--work-tree", "--config-env", "-c",
                                                    "--namespace", "--exec-path"):
                        elsewhere = elsewhere or f"`git {option.partition('=')[0]}`"
                    index += 2 if option in GIT_VALUE_OPTIONS else 1
                subcommand = program[index] if index < len(program) else ""
                if not subcommand or subcommand in GIT_COMMANDS:
                    break
                alias = git_alias(subcommand, cwd, overrides)
                if alias is None:  # an outside git-<name> program, unless this line can make it an alias
                    if changed or elsewhere:
                        updates.append(f"`git {subcommand}` may be an alias {changed or elsewhere} on this line "
                                       "defines, which the guard can't see")
                    break
                expanded += 1
                if not alias or expanded > DEPTH:
                    updates.append(f"the guard can't read what the git alias `{subcommand}` runs")
                    break
                if alias.startswith("!"):  # a shell alias: the guard reads the line it runs
                    found = pushes(f"{alias[1:]} {shlex.join(program[index + 1:])}", cwd, depth + 1, changed,
                                   elsewhere)
                    refused, updates = refused + found[0], updates + found[1]
                    break
                try:
                    program = [*program[:index], *shlex.split(alias), *program[index + 1:]]
                except ValueError:
                    updates.append(f"the guard can't read what the git alias `{subcommand}` runs")
                    break
            subcommand = program[index] if index < len(program) else ""
            # `git -C <path> push ...` alone, with nothing else that moves git on its line, may push from a listed
            # sibling repository (sibling_refusal).
            sibling = program[1:2] == ["-C"] and index == 3 and not (moved or wrapped or changed or expanded)
            if subcommand == "push" and sibling:
                reason = sibling_refusal(program[2], program[index + 1:], cwd)
                if reason:
                    refused.append(reason)
            elif subcommand == "push":
                reason = (f"{elsewhere} on this line can change where git pushes" if elsewhere else
                          push_refusal(program[index + 1:], cwd, protected_branches(cwd), changed))
                if reason:
                    refused.append(reason)
            else:
                if reason := forges(subcommand, program[index + 1:], overrides):
                    updates.append(reason)
                if subcommand in LINE_CHANGES_GIT:  # refused or not, what it changes holds for the rest of the line
                    changed = changed or f"`git {subcommand}`"
                    if subcommand in ("config", "branch", "remote"):  # each can change where a later push goes
                        moved = moved or f"`git {subcommand}`"
        elif is_shell(name) or name == "eval":
            for inner in shell_lines(name, program[1:]):
                found = pushes(inner, cwd, depth + 1, changed, moved or wrapped)
                refused, updates = refused + found[0], updates + found[1]
            if name == "eval":  # it runs in this shell, so its cd or checkout carries on along the line
                changed = changed or "`eval`"
                moved = moved or "`eval`"
        elif name == "xargs" and (sub := fed(program[1:], "git", GIT_COMMANDS, {"push"})):
            updates.append(f"`xargs` runs `git {sub}` with words the guard can't see, so run it as a command of "
                           "its own")
        elif name == "alias" and any(re.search(r"\bgit\b.*\bpush\b", word) for word in program[1:]):
            updates.append("this line defines a shell alias that pushes, which the guard can't follow")
        elif name in LINE_CHANGES:
            changed, moved = changed or f"`{name}`", moved or f"`{name}`"
    return refused, updates


# The merge guard


def pr_target(target: str, repo: str, cwd: str) -> tuple[str, str, str, str]:
    """The branch a pull request merges into, the URL of the repo it is in, its own branch and its number, from `gh pr
    view`, or ("", "", "", "") when gh can't say. `target` is its number, URL or branch, "" for the branch checked
    out, and `repo` the --repo given, if any."""
    argv = ["gh", "pr", "view", *([target] if target else []), *(["--repo", repo] if repo else []),
            "--json", "baseRefName,url,headRefName", "--jq", '.baseRefName + " " + .url + " " + .headRefName']
    try:
        run = gh_read(argv, cwd)
    except (OSError, subprocess.SubprocessError):
        return "", "", "", ""
    words = run.stdout.split() if run.returncode == 0 else []
    base, url, head = (words + ["", "", ""])[:3]
    found = PR_URL.match(url.strip())
    return (base, found[1], head, found[2]) if base and found else ("", "", "", "")


def host_json(host: str, path: str) -> tuple[object, bool]:
    """One `gh api` read from the code host, as host_toml reads: (its JSON, False), or (None, True) when the host says
    it has no such thing (HTTP 404), or (None, False) when it can't be read."""
    argv = ["gh", "api", *(["--hostname", host] if host and host != "github.com" else []), path]
    try:
        run = gh_read(argv)
    except (OSError, subprocess.SubprocessError):
        return None, False
    if run.returncode:
        return None, "HTTP 404" in run.stderr
    try:
        return json.loads(run.stdout), False
    except ValueError:
        return None, False


def origin_holds(home: str) -> list[dict] | None:
    """The holds of the repo at the URL `home`, as freeze.py keeps them on its refs/colony/holds: the JSON in the
    message of the commit that ref points at. They are read from the code host with `gh api`, as Allowance reads the
    person's yes, never through git, whose remotes and URL rewrites an agent can change. [] when the repo has no
    holds ref; None when they can't be read."""
    host, repo = repo_of(home)
    if not repo:
        return None
    ref, missing = host_json(host, f"repos/{repo}/git/ref/{HOLDS_REF.removeprefix('refs/')}")
    if missing:
        return []
    sha = ref.get("object", {}).get("sha") if isinstance(ref, dict) and isinstance(ref.get("object"), dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha):
        return None
    commit, _ = host_json(host, f"repos/{repo}/git/commits/{sha}")
    message = commit.get("message") if isinstance(commit, dict) else None
    if not isinstance(message, str):
        return None
    _, _, body = message.partition("\n\n")
    try:
        holds = json.loads(body or "[]")
    except ValueError:
        holds = []  # as freeze.read reads it
    return [hold for hold in holds if isinstance(hold, dict)] if isinstance(holds, list) else []


def held_by(base: str, cwd: str) -> list[str]:
    """The branches whose holds pause a merge into `base`, as freeze.reaches says: the branch itself, and for the
    base, the integration branch too when it differs, which the working copy or origin's copy of colony.toml names."""
    text = colony_toml(cwd)
    committed = committed_toml(cwd, [default_branch(cwd), project_base(text) or "main"]) or ""
    bases = {project_base(text) or "main", *filter(None, [project_base(committed)])}
    if base not in bases:
        return [base]
    return list(dict.fromkeys([base, *filter(None, (project_value(text, "integration"),
                                                    project_value(committed, "integration")))]))


def hold_words(hold: dict) -> str:
    """One hold in words, as freeze.describe says it."""
    branch, kind = str(hold.get("branch", "?")), hold.get("kind")
    why = f" ({hold['why']})" if hold.get("why") else ""
    if kind == "red":
        return f"{branch} is red: it fails its checks{why}"
    reason = "for the release" if kind == "release" else "by hand"
    return f"{branch} is frozen {reason}{why}, by {hold.get('by') or 'someone'}"


def holds_refusal(base: str, head: str, cwd: str, which: str, home: str, local: bool = True) -> str:
    """Why a merge into `base`, in the repo at the URL `home`, must wait for a live hold on it, the release freeze or
    a red hold, or "": a hold whose allow list names the pull request's branch or its card, `#<n>` from a branch such
    as ana/12, lets it through. When the holds can't be read, it waits too. In another repo (`local` False), only a
    hold on `base` itself counts, since this repo's colony.toml says nothing of that repo's integration branch."""
    holds = origin_holds(home)
    if holds is None:
        return limited_reason(which) or (f"origin's merge freeze, {HOLDS_REF}, could not be read, so the guard can't "
                                         f"tell whether {base} is frozen or red: merge once origin can be reached")
    card = re.search(r"(?:^|/)(\d+)$", head)
    names = {head, f"#{card[1]}" if card else ""} - {""}
    reach, now = held_by(base, cwd) if local else [base], time.time()
    for hold in holds:
        until = hold.get("until") or 0
        ended = isinstance(until, (int, float)) and not isinstance(until, bool) and 0 < until <= now
        if not ended and hold.get("branch") in reach and not names & set(map(str, hold.get("allow") or [])):
            return (f"{which} merges into {base}, and {hold_words(hold)}: merges wait until the hold ends, unless "
                    "`colony freeze allow` names this pull request's branch or card")
    return ""


def colony_identity() -> tuple[str, str, str]:
    """This session's Colony name, lead and person, lowercase: $COLONY_SESSION, $COLONY_LEAD and $COLONY_PERSON, each
    one the environment lacks from the identity Colony saved for its Claude Code session,
    ~/.colony/sessions/<$CLAUDE_CODE_SESSION_ID>.json, as cli.load_identity fills them in; "" for one neither gives."""
    names = (SESSION_ENV, LEAD_ENV, PERSON_ENV)
    found = {name: os.environ.get(name, "") for name in names}
    claude = os.environ.get(CLAUDE_SESSION_ENV, "")
    if not all(found.values()) and CLAUDE_SESSION_ID.fullmatch(claude):
        try:
            held = json.loads((Path.home() / ".colony" / "sessions" / f"{claude}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            held = {}
        for name in names:
            if not found[name] and isinstance(held, dict) and isinstance(held.get(name), str):
                found[name] = held[name]
    session, lead, person = (found[name].strip().lower() for name in names)
    return session, lead, person


def lead_name(session: str, lead: str) -> str:
    """The lead or orchestrator a session is, by its Colony name, or "" for a helper or no session: a lead opened as
    `lead` goes by $COLONY_LEAD, as cli.lead_named reads a lead's name."""
    if session == "lead":
        return lead or session
    return session if session.endswith(("-lead", "-orchestrator")) else ""


def state_folder(cwd: str) -> Path | None:
    """This repo's state folder on this computer, as wait.claim_folder chose it: ~/.colony/<[project] name>, unless
    its repo.json names another repo, then ~/.colony/<name>@<owner>-<repo>. None when colony.toml names no project."""
    text = colony_toml(cwd)
    name, repo = project_value(text, "name"), project_value(text, "repo")
    if not STATE_FOLDER.fullmatch(name) or ".." in name:
        return None
    top = Path.home() / ".colony"
    plain, other = top / name, top / f"{name}@{re.sub(r'[^A-Za-z0-9_.-]', '-', repo)}"

    def owner(folder: Path) -> str | None:
        try:
            held = json.loads((folder / "repo.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return str(held.get("repo")) if isinstance(held, dict) else None

    if repo and (owner(other) == repo or owner(plain) not in (None, repo)):
        return other
    return plain


def merge_yes(cwd: str, base: str = "") -> dict | None:
    """The person's own yes that lets this session merge into `base`, any branch when "", or None: a `colony approve
    merge <branch>` the person gave at their own terminal (decisions.approve_merge), in this repo's approvals on this
    computer, live, not revoked, of this session's person, and naming this lead or none, while this session is a lead
    or an orchestrator. The yes comes back with `session`, the lead's name, and `until` as a number."""
    session, lead, person = colony_identity()
    name, folder = lead_name(session, lead), state_folder(cwd)
    if not name or not person or folder is None:
        return None
    try:
        held = json.loads((folder / APPROVALS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    now = time.time()
    for item in held if isinstance(held, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("merge"), str) or item.get("revoked"):
            continue
        try:
            until = float(item.get("until") or 0)
        except (TypeError, ValueError):
            continue
        if until <= now or str(item.get("person") or "").lower() != person:
            continue
        if (item.get("lead") and str(item["lead"]).lower() != name) or (base and item["merge"] != base):
            continue
        return {**item, "session": name, "until": until}
    return None


def merge_mode(cwd: str, base: str = "") -> dict | None:
    """The person's lasting merge mode for this lead on `base`, any branch when "", or None: a `colony merges <branch>
    auto|ask|off --lead <lead>` the person set at their own terminal (decisions.merges_cmd), in this repo's merges.json
    on this computer, of this session's person, naming this lead or orchestrator. It comes back with `session`, the
    lead's name. A mode wins over [safety] merge_into and the person's merge yes for that lead and branch."""
    session, lead, person = colony_identity()
    name, folder = lead_name(session, lead), state_folder(cwd)
    if not name or not person or folder is None:
        return None
    try:
        held = json.loads((folder / MERGES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for item in held if isinstance(held, list) else []:
        if not isinstance(item, dict) or item.get("mode") not in MERGE_MODES or not isinstance(item.get("branch"), str):
            continue
        if str(item.get("person") or "").lower() != person or str(item.get("lead") or "").lower() != name:
            continue
        if not base or item["branch"] == base:
            return {**item, "session": name}
    return None


def mode_refusal(mode: dict, base: str, head: str, cwd: str, which: str, home: str, target: str, repo: str,
                 admin: bool) -> str:
    """Why the person's merge mode for this lead on `base` refuses this merge, or "": `off` refuses it; `auto` lets it
    through once its checks passed (yes_refusal) and says so on the pull request (tell_mode); `ask` once the person
    gave their yes to its head commit (person_said_yes). Neither ever with gh's --admin, and a live freeze or red
    hold on the base still makes it wait (holds_refusal)."""
    who, kind = person_title(str(mode.get("person"))), mode["mode"]
    setting = f"{who} set {mode['session']}'s merges into {base} to {kind} with `colony merges`"
    if kind == "off":
        return f"{which} merges into {base}, and {setting}, so {mode['session']} never merges into it"
    if admin:
        return (f"{which} merges into {base} under {setting}, never with {ADMIN}, which merges past the branch's "
                "protection")
    if kind == "auto":
        refusal, checks = yes_refusal({**mode, "under": f"{who}'s auto mode for {mode['session']}"}, base, target,
                                      repo, cwd, which)
    else:
        checks, said = "", person_said_yes(mode, target or head, repo, cwd, home)
        refusal = "" if said else limited_reason(which) or (
            f"{which} merges into {base} only after {who}'s yes to its newest commit, since {setting}: "
            f"`colony merges yes <pr>` at {who}'s own terminal, or {who}'s comment on it naming that commit, from a "
            "GitHub login no agent here is signed in as. Tell them it is ready, and wait")
    refusal = refusal or holds_refusal(base, head, cwd, which, home)
    if not refusal:
        note_bundle(base, head, cwd, home)
        if kind == "auto":
            tell_mode(home, target or head, mode, base, checks)
    return refusal


def gives_yes(body: str, head: str) -> bool:
    """Whether a comment gives the person's yes to the pull request's head commit `head`: one of its lines, trimmed, is
    MERGE_YES_PHRASE and then that commit's sha, or the first 7 or more of its characters, in any case, with any spaces
    between its words, the sha in backticks or not, and at most a full stop or an exclamation mark after it. A yes is
    for the commit it names, so a commit pushed after it, whatever date git gives it, needs a new one. A comment that
    only holds the words, such as "not yet, I'll write them once the copy is fixed" or a quote of an earlier yes, which
    starts with `>`, gives none, and neither does a line with no sha or another commit's."""
    head = str(head).lower()
    for line in str(body).splitlines():
        said = re.fullmatch(re.escape(MERGE_YES_PHRASE) + r" ([0-9a-f]{7,40})",
                            " ".join(line.lower().replace("`", " ").split()).rstrip(".!").rstrip())
        if said and re.fullmatch(r"[0-9a-f]{40}", head) and head.startswith(said.group(1)):
            return True
    return False


def signed_in_logins(cwd: str) -> set[str] | None:
    """Every GitHub login gh on this computer is signed in as, on any host, lowercased, which every agent session here
    can post as; None when `gh auth status` can't say."""
    try:
        run = gh_read(["gh", "auth", "status", "--json", "hosts"], cwd)
        found = json.loads(run.stdout) if run.returncode == 0 and run.stdout.strip() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    hosts = found.get("hosts") if isinstance(found, dict) else None
    if not isinstance(hosts, dict):
        return None
    return {str(account.get("login") or "").lower() for accounts in hosts.values() if isinstance(accounts, list)
            for account in accounts if isinstance(account, dict) and account.get("login")}


def local_yeses(cwd: str) -> list[dict]:
    """The person's yeses to pull requests in ask mode on this computer, MERGE_YESES, each with the repo, the pull
    request's number and the head commit it was given to, which only `colony merges yes <pr>` at their own terminal
    writes (decisions.merge_yes_cmd)."""
    folder = state_folder(cwd)
    if folder is None:
        return []
    try:
        held = json.loads((folder / MERGE_YESES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in held if isinstance(item, dict)] if isinstance(held, list) else []


def person_said_yes(mode: dict, target: str, repo: str, cwd: str, home: str) -> bool:
    """Whether the person gave their yes in ask mode to this pull request's head commit, so a commit pushed after it
    needs a new one: a `colony merges yes <pr>` at their own terminal for this repo, number and head commit
    (local_yeses), or a comment whose yes line names the head commit (gives_yes), by one of the logins the mode saved
    that gh here is not signed in as (signed_in_logins), since every agent posts as those. Each names the commit, never
    a time, since git's commit dates are the committer's to set and say nothing of when a commit was pushed. A pull
    request whose head or number can't be read has no yes, nor a comment while gh's logins can't be read."""
    argv = ["gh", "pr", "view", *([target] if target else []), *(["--repo", repo] if repo else []), "--json",
            "comments,headRefOid,number"]
    try:
        run = gh_read(argv, cwd)
        found = json.loads(run.stdout) if run.returncode == 0 and run.stdout.strip() else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    found = found if isinstance(found, dict) else {}
    person, there = str(mode.get("person") or "").lower(), repo_of(home)[1].lower()
    head, number = str(found.get("headRefOid") or "").lower(), str(found.get("number") or "")
    if not head or not number:
        return False
    if there and any(
            str(item.get("person") or "").lower() == person and str(item.get("repo") or "").lower() == there
            and str(item.get("number") or "") == number and str(item.get("head") or "").lower() == head
            for item in local_yeses(cwd)):
        return True
    mine = {str(login).lower() for login in mode.get("logins") or []}
    given = [comment for comment in found.get("comments") or []
             if isinstance(comment, dict) and isinstance(comment.get("author"), dict)
             and str(comment["author"].get("login") or "").lower() in mine
             and gives_yes(str(comment.get("body") or ""), head)]
    if not given:
        return False
    agents = signed_in_logins(cwd)
    return agents is not None and any(str(comment["author"].get("login")).lower() not in agents for comment in given)


def tell_mode(home: str, number: str, mode: dict, base: str, kind: str) -> None:
    """Post on the pull request that the lead is merging it in the person's auto mode, and which checks passed, as
    tell_yes does for a yes. A comment that fails is let go."""
    host, repo = repo_of(home)
    passed = "every required check passed" if kind == "required check" else "every check on this pull request passed"
    body = (f"{mode['session']} is merging this pull request into `{base}` in auto mode, which "
            f"{person_title(str(mode.get('person')))} set with `colony merges`, and {passed}.")
    try:
        subprocess.run(["gh", "pr", "comment", *([number] if number else []), "--repo",
                        repo if host in ("", "github.com") else f"{host}/{repo}", "--body", body],
                       capture_output=True, text=True, timeout=time_left(GH_TIMEOUT))
    except (OSError, subprocess.SubprocessError):
        pass


def pr_checks(target: str, repo: str, cwd: str, required: bool) -> list | None:
    """A pull request's checks from `gh pr checks`, the required ones alone when `required`, each with its name and
    bucket (pass, fail, pending, skipping or cancel); [] when gh says it has none; None when gh can't say."""
    argv = ["gh", "pr", "checks", *([target] if target else []), *(["--repo", repo] if repo else []),
            *(["--required"] if required else []), "--json", "name,bucket"]
    try:
        run = gh_read(argv, cwd)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        found = json.loads(run.stdout) if run.stdout.strip() else None
    except ValueError:
        found = None
    if isinstance(found, list):  # gh exits non-zero while a check fails or waits, and prints them all the same
        return found
    return [] if NO_CHECKS.search(run.stderr or "") else None


def person_title(person: str) -> str:
    """A person's name as a title shows it, such as Ana, as cycle.person_title writes it."""
    return person[:1].upper() + person[1:]


def until_text(until: float) -> str:
    """When a yes ends: `09:00 UTC` on today's UTC date, else with its date, as decisions.until_text writes it."""
    end = datetime.fromtimestamp(until, timezone.utc)
    return end.strftime("%H:%M UTC" if end.date() == datetime.now(timezone.utc).date() else "%Y-%m-%d %H:%M UTC")


def yes_refusal(yes: dict, base: str, target: str, repo: str, cwd: str, which: str) -> tuple[str, str]:
    """Why the person's merge yes doesn't cover this pull request yet, or "", and which checks count: the base's
    required checks when it has any, else every check on the pull request. At least one must count and each must
    have passed: a pending, skipped, cancelled or failed one never does."""
    kind, found = "required check", pr_checks(target, repo, cwd, True)
    if found == []:
        kind, found = "check", pr_checks(target, repo, cwd, False)
    if found is None:
        return limited_reason(which) or (f"`gh pr checks` could not say whether {which}'s checks passed, so the "
                                         "person's yes can't cover it yet"), kind
    if not found:
        return f"{which} has no check, and the person's yes covers a merge only once its checks passed", kind
    waiting = [check if isinstance(check, dict) else {} for check in found
               if not (isinstance(check, dict) and check.get("bucket") == "pass")]
    if waiting:
        names = ", ".join(f"{check.get('name') or 'a check'} ({check.get('bucket') or 'unknown'})" for check in waiting)
        under = yes.get("under") or f"{person_title(str(yes.get('person')))}'s yes ({yes.get('id')})"
        return (f"{which} merges into {base} under {under} only once every {kind} passed, and {names} "
                f"{'has' if len(waiting) == 1 else 'have'} not"), kind
    return "", kind


def tell_yes(home: str, number: str, yes: dict, base: str, kind: str) -> None:
    """Post on the pull request who is merging it under whose yes, until when, and which checks passed. The guard runs
    before the merge, which can still fail, so the comment says it is merging, never that it merged. A comment that
    fails is let go, as tell_bundle's is."""
    host, repo = repo_of(home)
    who = person_title(str(yes.get("person")))
    passed = "every required check passed" if kind == "required check" else \
        "every check on this pull request passed"
    body = (f"{yes['session']} is merging this pull request into `{base}` under {who}'s yes ({yes.get('id')}): {who} "
            f"lets "
            f"{yes.get('lead') or 'their leads and orchestrators'} merge into {base} until {until_text(yes['until'])}, "
            f"and {passed}.")
    try:
        subprocess.run(["gh", "pr", "comment", *([number] if number else []), "--repo",
                        repo if host in ("", "github.com") else f"{host}/{repo}", "--body", body],
                       capture_output=True, text=True, timeout=time_left(GH_TIMEOUT))
    except (OSError, subprocess.SubprocessError):
        pass


def yes_log(cwd: str) -> list[dict]:
    """What the person's merge yes did in this repo on this computer, oldest first (log_yes); [] when none."""
    folder = state_folder(cwd)
    try:
        held = json.loads((folder / YES_LOG).read_text(encoding="utf-8")) if folder else []
    except (OSError, ValueError):
        held = []
    return [entry for entry in held if isinstance(entry, dict)] if isinstance(held, list) else []


def log_yes(cwd: str, entry: dict, yes: dict) -> None:
    """Log one thing the guard let through under the person's yes, a merge or a deployment approval, with the
    session, person and yes it was, in ~/.colony/<project>/yes-log.json, which the file guard keeps every session's
    file tools out of. A deployment approval reads it back (deployment_refusal) and the dashboard shows the
    approvals (decisions.approved_lines). It keeps the last YES_LOG_KEPT entries; a write that fails is let go."""
    folder = state_folder(cwd)
    if folder is None:
        return
    held = [*yes_log(cwd), {**entry, "session": yes["session"], "person": str(yes.get("person") or "").lower(),
                            "id": yes.get("id"), "at": time.time()}][-YES_LOG_KEPT:]
    part = folder / f".{YES_LOG}.{os.getpid()}"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        part.write_text(json.dumps(held), encoding="utf-8", newline="\n")
        os.replace(part, folder / YES_LOG)
    except OSError:
        pass


def deployment_fields(values: list[tuple[str, str]], cwd: str, which: str) -> tuple[str, list[str], str]:
    """The state and environment ids a `gh api` call to a run's pending_deployments sends, from its fields or the
    JSON body its --input file holds, and why the guard can't read them, or "". A body from standard input, or a
    -F field read from a file, is refused, since the guard can't see what it approves."""
    state, ids, body = "", [], None
    for given, value in values:
        if given == "--input":
            if value in ("", "-"):
                return "", [], (f"{which} reads its body from standard input, which the guard can't read: write the "
                                "fields on the line")
            data = file_bytes(value, cwd)
            try:
                body = json.loads(data.decode("utf-8", errors="replace")) if data is not None else None
            except (ValueError, RecursionError):
                body = None
            if not isinstance(body, dict):
                return "", [], f"{which} sends {value} as its body, which the guard can't read as a JSON object"
            continue
        key, _, field = value.partition("=")
        if given in ("-F", "--field") and field.startswith("@"):
            return "", [], (f"{which} reads {key} from {field[1:] or 'standard input'}, which the guard doesn't "
                            "read: write it on the line")
        if key == "state":
            state = field
        elif key in ("environment_ids[]", "environment_ids"):
            ids.append(field)
    if body is not None:  # with --input, gh sends the file as the body and the fields in the query string
        found = body.get("environment_ids")
        state, ids = str(body.get("state") or ""), [str(item) for item in
                                                    (found if isinstance(found, list) else [found] if found else [])]
    return state, ids, ""


def deployment_refusal(repo: str, run: str, values: list[tuple[str, str]], cwd: str, host: str,
                       context: str = "") -> str:
    """Why approving run `run`'s waiting deployments in `repo`, owner/name, isn't allowed, or "". A rejection always
    passes. An approval takes the person's own merge yes for this session (merge_yes), and passes only when the run
    is the push of a pull request this session merged into that branch under that very yes (yes_log), every job
    [safety] approve_after names passed in it, and each environment it approves waits on the run and is one [safety]
    approve_environments names. Both keys count only where the working copy and the colony.toml on origin's
    default branch on the code host both name them, as merge_into counts (Allowance). The guard then says on the
    pull request who approves which environment under whose yes (tell_approval), and logs it (log_yes)."""
    which = f"`gh api` approving run {run}'s waiting deployments"
    state, ids, unread = deployment_fields(values, cwd, which)
    if unread:
        return unread
    if state == "rejected":
        return ""
    if context:
        return (f"{which} shares its line with {context}, so the repo the guard checks may not be the one it "
                "approves in: run it on a line of its own")
    there, mine = ((host or "github.com").lower(), repo), origin_repo(cwd)
    if not same_repo(there, mine):
        return limited_reason(which) or (f"{which} is in {repo}, not this repo's origin, "
                                         f"{mine[1] or 'which the guard cannot name'}")
    if not ids:
        return f"{which} names no environment_ids[] the guard can check"
    text, default = colony_toml(cwd), host_toml(*mine)
    if default is None:
        return limited_reason(which) or (f"the colony.toml on origin's default branch could not be read, so the "
                                         f"guard can't tell which environments the person lets a lead approve")
    named = {key: [item for item in strings(table(text, SAFETY), key) or []
                   if item in (strings(table(default, SAFETY), key) or [])]
             for key in ("approve_environments", "approve_after")}
    if not named["approve_environments"] or not named["approve_after"]:
        return (f"{which} approves a deployment, and [safety] approve_environments and approve_after, on this copy "
                "and on origin's default branch, don't both name what a lead may approve and what must pass first")
    yes = merge_yes(cwd)
    if not yes:
        return (f"{which} approves a deployment, which only the person's own merge yes lets their lead do, for the "
                "release of a pull request that lead merged under it")
    who, lead = f"{person_title(str(yes.get('person')))}'s yes ({yes.get('id')})", yes["session"]
    found, _ = host_json(mine[0], f"repos/{repo}/actions/runs/{run}")
    if not isinstance(found, dict):
        return limited_reason(which) or f"run {run} of {repo} could not be read, so the guard can't check it"
    if found.get("event") != "push":
        return f"run {run} started from {found.get('event') or 'an unknown event'}, not from a merge's push"
    branch, sha = str(found.get("head_branch") or ""), str(found.get("head_sha") or "")
    yes = merge_yes(cwd, branch) if branch else None
    if not yes:
        return f"run {run} releases {branch or 'no branch'}, which {who} doesn't let {lead} merge into"
    merged = {entry.get("number") for entry in yes_log(cwd) if entry.get("kind") == "merge"
              and entry.get("session") == yes["session"] and entry.get("id") == yes.get("id")
              and str(entry.get("repo") or "").lower() == repo.lower() and entry.get("base") == branch}
    pulls, _ = host_json(mine[0], f"repos/{repo}/commits/{sha}/pulls") if re.fullmatch(r"[0-9a-f]{40}", sha) else \
        ([], False)
    number = next((pull["number"] for pull in (pulls if isinstance(pulls, list) else []) if isinstance(pull, dict)
                   and pull.get("merge_commit_sha") == sha and pull.get("merged_at") and pull.get("number") in merged
                   and isinstance(pull.get("base"), dict) and pull["base"].get("ref") == branch), None)
    if number is None:
        return limited_reason(which) or f"run {run} releases no pull request {yes['session']} merged under {who}"
    jobs, _ = host_json(mine[0], f"repos/{repo}/actions/runs/{run}/jobs?per_page=100")
    jobs = [job for job in (jobs.get("jobs") if isinstance(jobs, dict) else None) or [] if isinstance(job, dict)]
    for name in named["approve_after"]:
        mine_jobs = [job for job in jobs if job.get("name") == name]
        if not any(job.get("status") == "completed" and job.get("conclusion") == "success" for job in mine_jobs):
            how = next((str(job.get("conclusion") or job.get("status") or "unknown") for job in mine_jobs), "not run")
            return limited_reason(which) or f"run {run}'s {name} has not passed ({how})"
    pending, _ = host_json(mine[0], f"repos/{repo}/actions/runs/{run}/pending_deployments")
    waiting = {str(item["environment"].get("id")): str(item["environment"].get("name") or "")
               for item in (pending if isinstance(pending, list) else [])
               if isinstance(item, dict) and isinstance(item.get("environment"), dict)}
    names = []
    for given in ids:
        if given not in waiting:
            return limited_reason(which) or f"environment {given} is not waiting on run {run}"
        if not permitted(waiting[given], named["approve_environments"]):
            return (f"run {run}'s environment {waiting[given]} is not one [safety] approve_environments names on "
                    "this copy and on origin's default branch")
        names.append(waiting[given])
    tell_approval(f"https://{mine[0]}/{repo}", str(number), yes, names, run, named["approve_after"])
    log_yes(cwd, {"kind": "approve", "repo": repo, "number": number, "run": int(run), "environments": names}, yes)
    return ""


def tell_approval(home: str, number: str, yes: dict, names: list[str], run: str, after: list[str]) -> None:
    """Post on the pull request whose release run this is who approves which environment under whose yes, until
    when, and which jobs passed first. A comment that fails is let go, as tell_yes's is."""
    host, repo = repo_of(home)
    who = person_title(str(yes.get("person")))
    which = " and ".join(f"`{name}`" for name in names)
    body = (f"{yes['session']} is approving the {which} deployment{'s' if len(names) > 1 else ''} of release run {run} "
            f"for this pull request under {who}'s yes ({yes.get('id')}), which lets "
            f"{yes.get('lead') or 'their leads and orchestrators'} merge into {yes['merge']} until "
            f"{until_text(yes['until'])}, after {' and '.join(after)} passed.")
    try:
        subprocess.run(["gh", "pr", "comment", number, "--repo", repo if host in ("", "github.com") else
                        f"{host}/{repo}", "--body", body], capture_output=True, text=True,
                       timeout=time_left(GH_TIMEOUT))
    except (OSError, subprocess.SubprocessError):
        pass


def pr_allowed(base: str, home: str, cwd: str, which: str = "this pull request", head: str = "", target: str = "",
               repo: str = "", admin: bool = False, number: str = "") -> str:
    """Why merging a pull request, from the branch `head`, into `base`, in the repo at the URL `home`, isn't allowed,
    or "". The yes comes from that repo's own default branch, and only when it is origin's repo; then a live freeze
    or red hold on the base still makes it wait (holds_refusal). In origin's repo, the person's lasting merge mode for
    this lead on the base, when they set one, decides alone (merge_mode, mode_refusal). Else a base merge_into
    doesn't name may still take the person's own merge yes for this session (merge_yes), once the pull request's checks
    passed
    (yes_refusal), and never with `admin`, gh's --admin, which merges past the branch's protection; the guard then
    says so on the pull request (tell_yes) and logs the merge, so the yes can approve its release run's production
    environment (log_yes, deployment_refusal). `target` and `repo` name the pull request as the merge did, its number,
    URL or branch and its --repo, and `number` is its number as `gh pr view` gave it."""
    if not base:
        return limited_reason(which) or f"`gh pr view` could not say which branch and repo {which} merges into"
    there, mine = repo_of(home), origin_repo(cwd)
    if not same_repo(there, mine):
        if other_permits(cwd, there, base):
            return holds_refusal(base, head, cwd, which, home, local=False)
        return limited_reason(which) or (f"{which} is in {there[1] or home}, not in this repo's origin, "
                f"{mine[1] or 'which the guard cannot name'}, and [safety] merge_other on the repo's default branch "
                f"doesn't name its {base or 'base'}")
    mode = merge_mode(cwd, base)
    if mode:
        return mode_refusal(mode, base, head, cwd, which, home, target, repo, admin)
    if Allowance(cwd, home).permits(base):
        refusal = holds_refusal(base, head, cwd, which, home)
        if not refusal:
            note_bundle(base, head, cwd, home)
        return refusal
    yes = merge_yes(cwd, base)
    if yes:
        if admin:
            return (f"{which} merges into {base} under {person_title(str(yes.get('person')))}'s yes "
                    f"({yes.get('id')}) only through its checks and the branch's protection, never with {ADMIN}, "
                    "which merges past the branch's protection")
        refusal, kind = yes_refusal(yes, base, target, repo, cwd, which)
        refusal = refusal or holds_refusal(base, head, cwd, which, home)
        if not refusal:
            note_bundle(base, head, cwd, home)
            tell_yes(home, target or head, yes, base, kind)
            if number.isdigit():
                log_yes(cwd, {"kind": "merge", "repo": repo_of(home)[1], "number": int(number), "base": base}, yes)
        return refusal
    return limited_reason(which) or \
        f"{which} merges into {base}, which [safety] merge_into on the repo's default branch doesn't name"


def bundle_branches(cwd: str) -> tuple[str, str]:
    """The integration branch, [project] integration else the base, and the release branch a bundle goes into,
    [project] release else the repo's default branch, "" when that is the integration branch itself."""
    text = colony_toml(cwd)
    integration = project_value(text, "integration") or project_base(text) or "main"
    release = project_value(text, "release") or default_branch(cwd)
    return integration, release if release != integration else ""


def open_bundle(home: str, integration: str, release: str) -> dict | None:
    """The open pull request from the integration branch into the release branch, in the repo at the URL `home`: its
    number, title, author and address, from `gh pr list`; None when there is none, or when gh can't say, since the
    warning is a courtesy, never a lock."""
    host, repo = repo_of(home)
    if not repo:
        return None
    argv = ["gh", "pr", "list", "--repo", repo if host in ("", "github.com") else f"{host}/{repo}", "--base", release,
            "--head", integration, "--state", "open", "--limit", "5", "--json", "number,title,author,url"]
    try:
        run = gh_read(argv)
        found = json.loads(run.stdout) if run.returncode == 0 and run.stdout.strip() else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return next((pr for pr in found if isinstance(pr, dict) and isinstance(pr.get("number"), int)), None) \
        if isinstance(found, list) else None


def bundle_author(bundle: dict) -> str:
    """The login of the person who opened a bundle, or "someone"."""
    author = bundle.get("author")
    return str(author.get("login")) if isinstance(author, dict) and author.get("login") else "someone"


def note_bundle(base: str, head: str, cwd: str, home: str) -> None:
    """Tell a bundle's author, with a comment on it, that a merge into the integration branch joins it, while a
    bundle, a pull request from that branch into the release branch, is open (tell_bundle). An open bundle never
    stops a landing: the merge goes through, and the bundle's checks run again on its new head."""
    integration, release = bundle_branches(cwd)
    if base != integration or not release:
        return
    bundle = open_bundle(home, integration, release)
    if bundle is not None:
        tell_bundle(home, bundle, base, head)


def tell_bundle(home: str, bundle: dict, base: str, head: str) -> None:
    """Tell a bundle's author, with a comment on it, that a merge into the integration branch joins it. A comment
    that fails is let go: the merge's own result matters more than the note."""
    host, repo = repo_of(home)
    what = f"The pull request from `{head}`" if head else "A pull request"
    body = (f"@{bundle_author(bundle)}: {what} is merging into `{base}` while this bundle is open, so it joins this "
            "bundle, and the bundle's checks run again on its new head.")
    try:
        subprocess.run(["gh", "pr", "comment", str(bundle["number"]), "--repo",
                        repo if host in ("", "github.com") else f"{host}/{repo}", "--body", body],
                       capture_output=True, text=True, timeout=time_left(GH_TIMEOUT))
    except (OSError, subprocess.SubprocessError):
        pass


def pr_merge(arguments: list[str], repo: str, cwd: str) -> str:
    """Why a `gh pr merge` with these arguments, the words after `merge`, merges into a branch the person hasn't
    allowed, or ""."""
    target, skip, admin = "", False, False
    for word in arguments:
        if skip:
            skip = False
        elif word in PR_MERGE_VALUE_OPTIONS:
            skip = True
        elif word == ADMIN or word.startswith(f"{ADMIN}="):
            admin = True
        elif not word.startswith("-") and not target:
            target = word
    if not Allowance(cwd).named and not others_named(cwd) and not merge_yes(cwd) and not merge_mode(cwd):
        return "`gh pr merge` merges a pull request, and [safety] merge_into allows no branch"
    base, home, head, number = pr_target(target, repo, cwd)
    return pr_allowed(base, home, cwd, head=head, target=target, repo=repo, admin=admin, number=number)


def file_bytes(name: str, cwd: str) -> bytes | None:
    """A file a call names, read as the shell finds it: from the call's folder, with ~ and $VARIABLES expanded, at
    most FILE_LIMIT bytes; None when it can't be read or is longer."""
    path = Path(os.path.expandvars(os.path.expanduser(name)))
    if not path.is_absolute():
        path = Path(cwd or ".") / path
    try:
        with open(path, "rb") as handle:
            data = handle.read(FILE_LIMIT + 1)
    except OSError:
        return None
    return data if len(data) <= FILE_LIMIT else None


def json_strings(value) -> list[str]:
    """Every string in a JSON value, its keys too, with its escapes decoded. It walks with a stack of its own, so no
    nesting can exhaust Python's."""
    found, stack = [], [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            found.append(item)
        elif isinstance(item, dict):
            found += [str(key) for key in item]
            stack += item.values()
        elif isinstance(item, list):
            stack += item
    return found


def graphql_source(option: str, value: str) -> str | None:
    """Where a `gh api` field's value comes from: the file a `-F key=@file` or `--input file` names, "-" for standard
    input, or None for a value written on the line. `-f` sends its value as it is, @ or not."""
    if option == "--input":
        return value
    if option in ("-F", "--field"):
        _, _, given = value.partition("=")
        return given[1:] if given.startswith("@") else None
    return None


def api_endpoint(path: str, host: str) -> tuple[str, str]:
    """A `gh api` endpoint as the API path and host it reaches. gh takes a full URL too, which reaches the URL's own
    host whatever --hostname says: https://api.github.com/<path> is github.com's <path>, and a GitHub Enterprise
    https://<host>/api/v3/<path> or /api/graphql is <host>'s. The path comes without slashes at its ends, its query
    and percent escapes, as GitHub reads it."""
    if "://" in path:
        url = urlsplit(path)
        host, path = (url.hostname or "").lower(), url.path
        path = path.strip("/")
        if host == "api.github.com":
            host = "github.com"
        elif path.startswith("api/v3/"):
            path = path[len("api/v3/"):]
        elif path == "api/graphql":
            path = "graphql"
    return unquote(path.partition("?")[0]).strip("/"), host


def api_merge(arguments: list[str], cwd: str = "", context: str = "") -> str:
    """Why a `gh api` call with these arguments, the words after `api`, merges through the API, or "". A GraphQL
    query read from a file is read from the call's folder; one from standard input, or from a file the guard can't
    read, is refused, since the guard can't see what it does. An approval of a run's waiting deployments passes only
    under the person's yes (deployment_refusal); `context` is what else on the line moves it, such as a cd."""
    method, path, values, option, host = "", "", [], "", ""
    for word in arguments:
        if option:
            method = word.upper() if option in ("-X", "--method") else method
            host = word if option == "--hostname" else host
            values += [(option, word)] if option in GH_API_FIELDS else []
            option = ""
        elif word in GH_API_VALUE_OPTIONS:
            option = word
        elif word.startswith("--method="):
            method = word.partition("=")[2].upper()
        elif word.startswith("--hostname="):
            host = word.partition("=")[2]
        elif word.startswith("-X"):
            method = word[2:].upper()
        elif word.startswith(("--field=", "--raw-field=", "--input=")):
            name, _, value = word.partition("=")
            values.append((name, value))
        elif word.startswith(("-f", "-F")) and len(word) > 2:
            values.append((word[:2], word[2:]))
        elif not word.startswith("-") and not path:
            path = word.strip("/")
    path, host = api_endpoint(path, host)
    writes = method == "POST" or (not method and values)
    if re.search(r"(?:^|/)pulls/[^/]+/merge$", path) and method == "PUT":
        return "`gh api` merges a pull request, which only `gh pr merge` may do, so the guard can check its base"
    if re.search(r"(?:^|/)merges$", path) and writes:
        return "`gh api` merges a branch, which only `gh pr merge` may do, so the guard can check its base"
    if (deployments := DEPLOYMENTS.match(path)) and writes:
        return deployment_refusal(deployments[1], deployments[2], values, cwd, host, context)
    if "pending_deployments" in path.lower() and writes:
        return (f"`gh api` writes to {path}, where the guard can't tell which run's waiting deployments it approves: "
                "name it as repos/<owner>/<repo>/actions/runs/<run>/pending_deployments")
    if path.lower() != "graphql":
        return ""
    approves = ("`gh api graphql` approves a run's waiting deployments, which the guard checks only on the REST call: "
                "run `gh api -X POST repos/<owner>/<repo>/actions/runs/<run>/pending_deployments` on a line of its own")
    merges = ("`gh api graphql` merges a pull request, which only `gh pr merge` may do, so the guard can check its "
              "base")
    for given, value in values:
        source = graphql_source(given, value)
        if source is None:
            if GRAPHQL_MERGE.search(value):
                return merges
            if GRAPHQL_APPROVE.search(value):
                return approves
            continue
        if source in ("", "-"):
            return ("`gh api graphql` reads its query from standard input, which the guard can't read: write the "
                    "query on the line, or in a file it names")
        data = file_bytes(source, cwd)
        if data is None:
            return (f"`gh api graphql` reads its query from {source}, which the guard can't read from this folder, "
                    "so it can't check that the query merges nothing")
        text = data.decode("utf-8", errors="replace")
        if given == "--input":  # a JSON body, whose \\u escapes GitHub decodes: read every string as GitHub will
            try:
                text = "\n".join(json_strings(json.loads(text)))
            except (ValueError, RecursionError):  # not JSON, or nested past what Python's reader follows
                return (f"`gh api graphql` sends {source} as its body, which the guard can't read as JSON, so it "
                        "can't check that the query merges nothing")
        if GRAPHQL_MERGE.search(text):
            return f"{merges}: {source} holds a merge mutation"
        if GRAPHQL_APPROVE.search(text):
            return f"{approves}: {source} holds approveDeployments"
    return ""


def gh_alias(name: str, cwd: str) -> str | None:
    """What a gh alias stands for, from `gh alias list`, or None when `name` is no alias."""
    try:
        run = subprocess.run(["gh", "alias", "list"], cwd=cwd or None, capture_output=True, text=True, timeout=time_left(10))
    except (OSError, subprocess.SubprocessError):
        return None
    for line in run.stdout.splitlines() if run.returncode == 0 else []:
        key, colon, value = line.partition(":")
        if colon and key.strip() == name:
            return value.strip().strip("'\"")
    return None


def context_change(line: list[str]) -> str:
    """What on a line can make a gh command act on another repo, host or folder than the one the guard checks: a cd,
    a wrapper that moves the command, such as `env -C` or `sudo -D`, or a GH_, GITHUB_ or GIT_ variable set or
    exported anywhere on it, since gh finds its repo through git; "" for none."""
    variable = line_variable(line, GH_VARIABLE) or line_variable(line, GIT_VARIABLE)
    for words in simple_commands(line):
        head, program = command_parts(words)
        name = PurePath(program[0]).name if program else ""
        if name in LINE_CHANGES:
            return f"`{name}`"
        moving = [word for word in head if moving_word(word)]
        if moving:
            return f"`{moving[0].partition('=')[0]}`"
    return variable


def gh_merges(command: str, cwd: str, depth: int = 0) -> list[str]:
    """A reason for each `gh` call on the line that merges a pull request into a branch [safety] merge_into doesn't
    allow, merges a pull request in another repo, merges through the API, or defines an alias that can merge. It
    follows `sh -c`, `eval`, sudo and gh aliases. A `gh pr merge` that shares its line with a cd, `env --chdir` or a
    GH_ variable is refused, since the pull request the guard checks may not be the one it merges. A line whose
    quoting can't be read is refused whenever it holds gh and merge."""
    try:
        line = tokens(command)
    except ValueError:
        if re.search(r"(?<![\w.-])gh(?![\w-])", command) and "merge" in command.lower():
            return ["this line's quoting could not be read and it holds a gh merge, so run the merge as a command of "
                    "its own"]
        return []
    if depth > DEPTH:
        return ["this line nests shells, evals or aliases too deep for the guard to follow, so run it plainly"]
    found = []
    context = context_change(line)
    for words in simple_commands(line):
        program = run_program(words)
        name = PurePath(program[0]).name if program else ""
        if is_shell(name) or name == "eval":
            found += [reason for inner in shell_lines(name, program[1:])
                      for reason in gh_merges(inner, cwd, depth + 1)]
            continue
        if name == "xargs" and (sub := fed(program[1:], "gh", GH_COMMANDS, {"merge", "api"})):
            found.append(f"`xargs` runs `gh` ({sub}) with words the guard can't see, so run it as a command of its own")
            continue
        if name == "alias" and any(re.search(r"\bgh\b.*\b(?:merge|api)\b", word) for word in program[1:]):
            found.append("this line defines a shell alias that merges, which the guard can't follow")
            continue
        if name not in ("gh", "gh.exe"):
            continue
        arguments = program[1:]
        repo = next((value for flag, value in zip(arguments, arguments[1:]) if flag in GH_REPO_FLAGS), "") or next(
            (word.partition("=")[2] for word in arguments if word.startswith("--repo=")), "")
        rest = without_repo_flag(arguments)
        for _ in range(DEPTH):  # a gh alias stands for the words it expands to
            if not rest or rest[0].startswith("-") or rest[0] in GH_COMMANDS:
                break
            alias = gh_alias(rest[0], cwd)
            if alias is None:
                break  # an extension, such as gh dash
            if alias.startswith("!"):
                found += gh_merges(f"{alias[1:]} {shlex.join(rest[1:])}", cwd, depth + 1)
                rest = []
                break
            try:
                rest = [*shlex.split(alias), *rest[1:]]
            except ValueError:
                found.append(f"the guard can't read what the gh alias `{rest[0]}` runs")
                rest = []
        if rest[:2] == ["alias", "set"] and any(re.search(r"\b(?:merge|api)\b|^!", word) for word in rest[2:]):
            found.append("`gh alias set` defines an alias that can merge, which the guard can't follow")
        elif rest[:2] == ["alias", "import"]:
            found.append("`gh alias import` can define aliases that merge, which the guard can't follow")
        elif rest[:2] == ["pr", "merge"] and "--disable-auto" not in rest:
            found.append(f"`gh pr merge` shares its line with {context}, so the pull request the guard checks may not "
                         "be the one it merges: run it on a line of its own, with --repo for another repo" if context
                         else pr_merge(rest[2:], repo, cwd))
        elif rest[:1] == ["api"]:
            found.append(api_merge(rest[1:], cwd, context))
    return [reason for reason in found if reason]


def tool_merges(tool: str, tool_input: dict, cwd: str) -> list[str]:
    """Why a GitHub tool's call, such as mcp__github__merge_pull_request, merges a pull request the person hasn't
    allowed, or commits straight onto a protected branch name. This repo is origin's, as `git remote get-url origin`
    says. A merge passes only in this repo, into a branch the person allows. A commit onto a protected branch name
    passes only in this repo, into an allowed branch, and is refused in any other repo; one that names no branch, or
    runs where origin can't be worked out, is refused."""
    action = tool.rsplit("__", 1)[-1]
    if action in MCP_PR_MERGES:
        if not Allowance(cwd).named and not others_named(cwd) and not merge_yes(cwd) and not merge_mode(cwd):
            return [f"`{action}` merges a pull request, and [safety] merge_into allows no branch"]
        number = next((str(tool_input[key]) for key in ("pullNumber", "pull_number", "number", "pr_number")
                       if tool_input.get(key)), "")
        owner, name = tool_input.get("owner"), tool_input.get("repo")
        if not (number and owner and name):
            return [f"`{action}` names no pull request number, owner and repo for the guard to check"]
        base, home, head, found = pr_target(number, f"{owner}/{name}", cwd)
        reason = pr_allowed(base, home, cwd, f"pull request {number}", head, target=number, repo=f"{owner}/{name}",
                            number=found)
        return [reason] if reason else []
    if action in MCP_COMMITS:
        owner, name, branch = tool_input.get("owner"), tool_input.get("repo"), str(tool_input.get("branch") or "")
        if not branch:
            return [f"`{action}` names no branch, so it commits onto the default branch"]
        mine = origin_repo(cwd)
        if not mine[1]:
            return [f"`{action}` commits onto {branch}, and the guard can't tell this repo from origin's URL to "
                    "check it"]
        held = reaches(branch, protected_branches(cwd))
        if not held:
            return []  # a branch of the agent's own
        there = (mine[0], f"{owner}/{name}") if owner and name else mine
        if not same_repo(there, mine):
            return [f"`{action}` commits onto {held[0]} in {there[1]}, which is not this repo's origin, {mine[1]}"]
        allowance = Allowance(cwd, f"https://{mine[0]}/{mine[1]}")
        refused = [b for b in held if not allowance.permits(b)]
        if refused:
            return [f"`{action}` commits straight onto {refused[0]}"]
        home = f"https://{mine[0]}/{mine[1]}"
        return [reason for b in held if (reason := holds_refusal(b, "", cwd, f"`{action}`", home))][:1]
    return []

# The ready guard


GATES = "gates.json"  # each head commit a batch opened its pull request at, in a project's state folder (batch.record_gate)
PR_CREATE_VALUE_OPTIONS = {"-a", "--assignee", "-B", "--base", "-b", "--body", "-F", "--body-file", "-H", "--head",
                           "-l", "--label", "-m", "--milestone", "-p", "--project", "-r", "--reviewer", "-t", "--title",
                           "-T", "--template", "--recover"}  # gh pr create's options that take the next word
MCP_PR_CREATE = {"create_pull_request"}  # a GitHub tool that opens a pull request, a draft only with draft: true
MCP_PR_UPDATE = {"update_pull_request"}  # one that marks a pull request ready with draft: false
READY_REFUSAL = ("ready guard: refused, {reason}. A Colony session shows work as ready only once `colony batch` or "
                 "`colony build` has gated it, and that command opens the pull request itself: in a repo with "
                 "[build] builders = \"headless\", run `colony build --request \"<the person's words>\"`; else run "
                 "the batch on the cards' branches; or open this one with `gh pr create --draft` and leave it a draft "
                 "for the person.")
# A `gh api` call that marks a pull request ready, or opens one that is no draft: GraphQL's mutations, or a REST post
# to a repo's pulls without draft=true.
READY_API = re.compile(r"\bmarkPullRequestReadyForReview\b|\bcreatePullRequest\b(?![\s\S]*\bdraft\s*:\s*true\b)")
API_PULLS = re.compile(r"^/?repos/[^/\s]+/[^/\s]+/pulls/?$")


def headless_builds(cwd: str) -> bool:
    """Whether the repo builds with `colony build`, `[build] builders = "headless"`, the local file's word first."""
    for name in ("colony.local.toml", "colony.toml"):
        found = re.search(r"^\s*builders\s*=\s*[\"']([\w-]+)[\"']", table(colony_toml(cwd, name), "build"), re.M)
        if found:
            return found[1] == "headless"
    return False


def held_to_ready(cwd: str) -> bool:
    """Whether the ready guard holds this session: a Colony session, or any agent session in a repo that builds with
    `colony build`, where only Colony's code opens and readies a pull request, since a plain session given a task
    there opened pull requests that were no drafts and no review had read."""
    return bool(colony_identity()[0]) or headless_builds(cwd)


def gated(cwd: str, sha: str) -> bool:
    """Whether this computer's gate record for the repo holds the commit `sha`: a batch pushed it and opened its pull
    request at it (batch.record_gate)."""
    folder = state_folder(cwd)
    if folder is None or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    try:
        held = json.loads((folder / GATES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(held, dict) and sha in held


def branch_commit(branch: str, cwd: str) -> str:
    """The commit a branch points at here, the local branch first, else origin's copy, or ""."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}") if branch else ():
        try:
            run = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=cwd or None,
                                 capture_output=True, text=True, timeout=time_left(5))
        except (OSError, subprocess.SubprocessError):
            return ""
        if run.returncode == 0 and run.stdout.strip():
            return run.stdout.strip()
    return ""


def pr_head(target: str, repo: str, cwd: str) -> str:
    """A pull request's head commit, from `gh pr view`, or "" when gh can't say. `target` is its number, URL or
    branch, "" for the branch checked out, and `repo` the --repo given, if any."""
    argv = ["gh", "pr", "view", *([target] if target else []), *(["--repo", repo] if repo else []),
            "--json", "headRefOid", "--jq", ".headRefOid"]
    try:
        run = gh_read(argv, cwd)
    except (OSError, subprocess.SubprocessError):
        return ""
    return run.stdout.strip() if run.returncode == 0 else ""


def ready_refusal(sha: str, what: str, cwd: str) -> str:
    """Why `what`, which shows a pull request as ready for review, may not run, or "": its head commit must be in
    this computer's gate record (gated)."""
    if gated(cwd, sha):
        return ""
    head = f"its head commit {sha[:12]}" if sha else "its head commit, which the guard could not read,"
    return f"{what} would show work as ready that no batch gated: {head} is in no Colony gate record on this computer"


def create_words(arguments: list[str]) -> tuple[bool, str]:
    """`gh pr create`'s arguments read: whether they ask for a draft, and the head branch --head names, or ""."""
    draft, head, skip = False, "", False
    for at, word in enumerate(arguments):
        if skip:
            skip = False
            continue
        if word in ("-d", "--draft", "--draft=true"):
            draft = True
        elif word in ("-H", "--head") and at + 1 < len(arguments):
            head = arguments[at + 1]
        elif word.startswith("--head="):
            head = word.partition("=")[2]
        skip = word in PR_CREATE_VALUE_OPTIONS
    return draft, head.rpartition(":")[2]


def gh_readies(command: str, cwd: str, depth: int = 0) -> list[str]:
    """A reason for each `gh` call on the line that shows a pull request as ready while no batch gated its head
    commit (ready_refusal): `gh pr create` without --draft, `gh pr ready` without --undo, and a `gh api` call that
    opens a pull request that is no draft or marks one ready (READY_API, API_PULLS). It follows `sh -c` and `eval`. A
    line whose quoting can't be read is refused when it holds such a gh call. Only a Colony session is held to it:
    the person's own sessions in the repo are not, unless the repo builds with `colony build` (held_to_ready)."""
    if not held_to_ready(cwd):
        return []
    try:
        line = tokens(command)
    except ValueError:
        if re.search(r"(?<![\w.-])gh(?![\w-])", command) and re.search(r"\bpr\s+(?:create|ready)\b|\bpulls\b|"
                                                                        r"PullRequest", command):
            return [reason for reason in [ready_refusal("", "this line, whose quoting the guard can't read,", cwd)]
                    if reason]
        return []
    if depth > DEPTH:
        return []  # gh_merges refuses a line nested this deep
    found = []
    for words in simple_commands(line):
        program = run_program(words)
        name = PurePath(program[0]).name if program else ""
        if is_shell(name) or name == "eval":
            found += [reason for inner in shell_lines(name, program[1:]) for reason in gh_readies(inner, cwd, depth + 1)]
            continue
        if name == "xargs" and (sub := fed(program[1:], "gh", GH_COMMANDS, {"create", "ready", "api"})):
            found.append(ready_refusal("", f"`xargs` running `gh` ({sub}) with words the guard can't see", cwd))
            continue
        if name not in ("gh", "gh.exe"):
            continue
        arguments = program[1:]
        repo = next((value for flag, value in zip(arguments, arguments[1:]) if flag in GH_REPO_FLAGS), "") or next(
            (word.partition("=")[2] for word in arguments if word.startswith("--repo=")), "")
        rest = without_repo_flag(arguments)
        for _ in range(DEPTH):  # a gh alias stands for the words it expands to, as gh_merges reads it
            if not rest or rest[0].startswith("-") or rest[0] in GH_COMMANDS:
                break
            alias = gh_alias(rest[0], cwd)
            if alias is None:
                break  # an extension, such as gh dash
            if alias.startswith("!"):
                found += gh_readies(f"{alias[1:]} {shlex.join(rest[1:])}", cwd, depth + 1)
                rest = []
                break
            try:
                rest = [*shlex.split(alias), *rest[1:]]
            except ValueError:
                found.append(ready_refusal("", f"the gh alias `{rest[0]}`, which the guard can't read,", cwd))
                rest = []
        if rest[:2] == ["pr", "create"]:
            draft, head = create_words(rest[2:])
            if not draft:
                found.append(ready_refusal(branch_commit(head or current_branch(cwd), cwd),
                                           "`gh pr create` without --draft", cwd))
        elif rest[:2] == ["pr", "ready"] and "--undo" not in rest:
            target = next((word for word in rest[2:] if not word.startswith("-")), "")
            found.append(ready_refusal(pr_head(target, repo, cwd), "`gh pr ready`", cwd))
        elif rest[:1] == ["api"] and (READY_API.search(" ".join(rest[1:])) or (
                any(API_PULLS.match(word) for word in rest[1:]) and not {"GET", "draft=true"} & set(rest)
                and any(word.startswith(("-f", "-F", "--field", "--raw-field", "--input")) or word == "POST"
                        for word in rest[1:]))):
            found.append(ready_refusal("", "this `gh api` call, which opens a pull request that is no draft or marks "
                                       "one ready,", cwd))
    return [reason for reason in found if reason]


def tool_readies(tool: str, tool_input: dict, cwd: str) -> list[str]:
    """Why a GitHub tool's call shows a pull request as ready while no batch gated its head commit (ready_refusal):
    a create_pull_request without draft: true, or an update_pull_request with draft: false, in a Colony session."""
    action = tool.rsplit("__", 1)[-1]
    reason = ""
    if not held_to_ready(cwd):
        return []
    if action in MCP_PR_CREATE and tool_input.get("draft") is not True:
        head = str(tool_input.get("head") or "").rpartition(":")[2]
        reason = ready_refusal(branch_commit(head, cwd), f"`{action}` without draft: true", cwd)
    elif action in MCP_PR_UPDATE and tool_input.get("draft") is False:
        number = next((str(tool_input[key]) for key in ("pullNumber", "pull_number", "number") if tool_input.get(key)),
                      "")
        owner, name = tool_input.get("owner"), tool_input.get("repo")
        sha = pr_head(number, f"{owner}/{name}", cwd) if number and owner and name else ""
        reason = ready_refusal(sha, f"`{action}` with draft: false", cwd)
    return [reason] if reason else []


# The kill guard


def kill_targets(arguments: list[str]) -> list[str] | None:
    """The process ids a `kill` with these arguments signals, past its signal option, or None for `kill -l`, which
    only lists the signals."""
    first = arguments[0] if arguments else ""
    if first in ("-l", "-L", "--list", "--table") or first.startswith("--list="):
        return None
    start = 2 if first in ("-s", "-n", "--signal") else 1 if first.startswith("-") and first != "-" else 0
    return [word for word in arguments[start:] if word != "--"]


def target_reason(word: str) -> str | None:
    """Why a kill target signals more than one chosen process: "" for an id over 1, a job such as %1, or $!; a
    reason for 0, 1, -1 or a negative group id; None for any other word, such as $pid, whose ids come from
    elsewhere."""
    if word.startswith("%") or word in ("$!", "${!}"):
        return ""
    if word.isdigit():
        number = int(word)
        return "" if number > 1 else "`kill 0` signals every process in this shell's group" if number == 0 else \
            "`kill 1` signals the system's first process"
    if word.startswith("-") and word[1:].isdigit():
        return ("`kill -1` signals every process you own, every Claude Code session among them" if word == "-1"
                else f"`kill {word}` signals the whole process group {word[1:]}")
    return None


def command_kills(program: list[str], searching: bool) -> list[str]:
    """Why one simple command, from its program on, kills by name or pattern. `searching` says the line looks
    running processes up, so a kill id that isn't a number can be a search's output."""
    if not program:
        return []
    name, arguments = PurePath(program[0]).name.lower(), program[1:]
    name = name[:-4] if name.endswith(".exe") else name
    if name in PATTERN_KILLERS:
        return [f"`{name}` signals every process its name or pattern matches"]
    if name == "kill":
        found = []
        for word in kill_targets(arguments) or []:
            reason = target_reason(word)
            if reason or (reason is None and searching):
                found.append(reason or "this `kill` takes its process ids from a search of the running processes")
        return found
    if name == "xargs":
        killer = next((PurePath(word).name for word in arguments if PurePath(word).name in {*PATTERN_KILLERS, "kill"}),
                      "")
        if killer in PATTERN_KILLERS:
            return [f"`{killer}` signals every process its name or pattern matches"]
        return ["`xargs kill` takes its process ids from a search of the running processes"] if killer and searching \
            else []
    if name == "fuser" and any(word == "--kill" or re.fullmatch(r"-[a-z]*k[a-z]*", word) for word in arguments):
        return ["`fuser -k` signals every process that uses a file or a port"]
    if name == "taskkill" and any(word.lstrip("/-").lower() in ("im", "fi") for word in arguments):
        return ["`taskkill /IM` or `/FI` ends every process its name or filter matches"]
    if name in POWERSHELLS and POWERSHELL_KILL.search(" ".join(arguments)):
        return ["PowerShell's `Stop-Process -Name`, or a pipe into it, ends every process the name or search matches"]
    if is_shell(name):
        return [reason for i, word in enumerate(arguments[:-1]) if word.startswith("-") and "c" in word.lstrip("-")
                for reason in kills(arguments[i + 1])]
    if name == "eval":
        return kills(" ".join(arguments))
    return []


def kills(command: str) -> list[str]:
    """A reason for each kill by name or pattern a command line holds (see the module's docstring). A line whose
    quoting can't be read is refused whenever its plain text holds such a kill."""
    try:
        line = tokens(command)
    except ValueError:
        if RAW_KILL.search(command):
            return ["this line's quoting could not be read and it holds a kill, so run the kill as a command of its "
                    "own"]
        return []
    searching = bool(SEARCHES.search(command))
    found = [reason for words in simple_commands(line) for reason in command_kills(run_program(words), searching)]
    return list(dict.fromkeys(found))


def quotes(command: str) -> list[tuple[int, int]] | None:
    """The spans of the raw line's quoted arguments, each from just inside its opening quote to its closing one, as
    the shell reads single and double quotes and a backslash outside single quotes; None when a quote is never
    closed."""
    spans: list[tuple[int, int]] = []
    index, opened, quote = 0, 0, ""
    while index < len(command):
        character = command[index]
        if character == "\\" and quote != "'":
            index += 2
            continue
        if quote and character == quote:
            spans.append((opened, index))
            quote = ""
        elif not quote and character in "'\"":
            quote, opened = character, index + 1
        index += 1
    return None if quote else spans


def mentioned_in_prose(command: str, match: re.Match, spans: list[tuple[int, int]] | None) -> bool:
    """Whether a kill's name the raw pattern found only sits in a quoted argument's prose (see PROSE_WORD): inside a
    quote with no substitution, right after a plain word that runs nothing after it."""
    for start, end in spans or []:
        if start <= match.start() and match.end() <= end:
            text = command[start:end]
            if "$(" in text or "`" in text:
                return False
            before = command[start:match.start()]
            if not before or not before[-1].isspace():
                return False
            words = before.split()
            return bool(words) and bool(PROSE_WORD.fullmatch(words[-1])) and words[-1].rstrip(",:").lower() not in \
                RUNS_NEXT
    return False


def kill_named(command: str) -> bool:
    """Whether the raw line names a kill the plain-line rule reads: any RAW_KILL match but one a quoted argument only
    mentions in prose. A line with a second line, a here-document, a substitution or `$'` quoting gets no such
    reading, since there the guard's reading of the quotes can differ from the shell's, as a "don't" in a
    here-document's body shows."""
    if any(mark in command for mark in (*NOT_PLAIN, "$'", '$"')):
        return bool(RAW_KILL.search(command))
    spans = quotes(command)
    return any(not mentioned_in_prose(command, match, spans) for match in RAW_KILL.finditer(command))


def kind_of(program: list[str]) -> str:
    """What one simple command runs, of what the plain-line rule asks about: "push" for `git push`, "merge" for
    `gh pr merge` or `gh api`, "kill" for a kill command, else ""."""
    name = PurePath(program[0]).name.lower() if program else ""
    name = name[:-4] if name.endswith(".exe") else name
    if name == "git":
        index = 1
        while index < len(program) and program[index].startswith("-"):
            index += 2 if program[index] in GIT_VALUE_OPTIONS else 1
        return "push" if program[index:index + 1] == ["push"] else ""
    if name == "gh":
        rest = without_repo_flag(program[1:])
        return "merge" if rest[:2] == ["pr", "merge"] or rest[:1] == ["api"] else ""
    if name in KILLERS or (name == "xargs" and any(PurePath(word).name in {*PATTERN_KILLERS, "kill"}
                                                   for word in program[1:])):
        return "kill"
    return ""


def plain_line(command: str, kind: str, pattern: re.Pattern) -> str:
    """Why a line whose raw text names a `kind` ("push", "merge" or "kill"), as `pattern` finds it, is no plain command
    of that kind, or "". A plain line is one simple command, with no other command, operator, substitution,
    here-document or process substitution, alias or function definition, eval or `sh -c`. Its raw text holds none of
    NOT_PLAIN and NOT_PLAIN_CHARACTERS, and `pattern` finds exactly one match there, at its very start, so the
    command the raw text names is the one the parser reads. And the command it runs is of that kind, so the guard's
    own reading of it is the shell's."""
    raw = command.strip()
    if mark := next((mark for mark in NOT_PLAIN if mark in raw), ""):
        return {"\n": "a second line", "<<": "a here-document"}.get(mark, f"a `{mark}`")
    if mark := next((mark for mark in NOT_PLAIN_CHARACTERS if mark in raw), ""):
        return f"a `{mark}`"
    matches = list(pattern.finditer(raw))
    if len(matches) != 1:
        return f"{len(matches)} of them named in its text"
    if matches[0].start():
        return "words before it, such as a wrapper, an assignment or another command"
    try:
        line = tokens(command)
    except ValueError:
        return "quoting the guard can't read"
    if operator := next((token for token in line if token in OPERATORS and token not in REDIRECTIONS), ""):
        return f"a `{operator}` that joins it to other commands"
    commands = simple_commands(line)
    program = run_program(commands[0]) if len(commands) == 1 else []
    name = PurePath(program[0]).name if program else ""
    if name in ("eval", "alias", "function") or is_shell(name) or kind_of(program) != kind:
        return f"`{name}` around it" if name in ("eval", "alias", "function") or is_shell(name) else \
            "words that only name it, as text does"
    return ""


def main() -> int:
    """Read the hook's call from stdin: exit 2 with the reasons for a foreground wait, a push that rewrites a protected
    branch, a merge or push the person hasn't allowed, or a kill by name or pattern, else 0. A GitHub tool's call,
    which Claude Code sends here too, is read for a merge alone, and a call of Claude Code's file tools for the file
    it writes (file_refusal). A call the guard can't read runs; an error while it
    checks one it could read refuses it, since Claude Code runs a call whose hook fails any other way."""
    raw = sys.stdin.read()
    try:
        call = json.loads(raw)
        tool_input = call["tool_input"]
        if not isinstance(tool_input, dict):
            raise TypeError("the input is not an object")
        tool = str(call.get("tool_name") or "Bash")
        cwd = str(call.get("cwd") or os.getcwd())
        if tool in FILE_TOOLS:
            path = tool_input.get(FILE_TOOLS[tool])
            if not isinstance(path, str) or not path:
                raise TypeError("the file is not named")
            try:
                reason = file_refusal(path, cwd)
            except Exception as e:  # as in check: refuse rather than let a write through unchecked
                reason = f"the guard could not check this write ({type(e).__name__}: {str(e)[:200]})"
            if reason:
                sys.stderr.write(f"file guard: refused, {reason}.\n")
                return 2
            return 0
        command = tool_input.get("command") if not tool.startswith("mcp__") else ""
        if not isinstance(command, str):
            raise TypeError("the command is not text")
    except RecursionError:  # a tool's arguments are the agent's to write: nesting can't hide a merge
        sys.stderr.write("guard: refused, this call is nested too deep for the guard to read, so it can't check it. "
                         "Send it again with plain arguments.\n")
        return 2
    except (ValueError, KeyError, TypeError):
        # A call the guard can't read runs, and Claude Code's own checks still apply to it, unless its text names a
        # GitHub tool that merges or commits, or a push, a merge or a kill, which it must never let through unchecked.
        names = (*MCP_PR_MERGES, *MCP_COMMITS)
        if any(f"__{name}" in raw for name in names) or RAW_PUSH.search(raw) or RAW_MERGE.search(raw) \
                or RAW_KILL.search(raw):
            sys.stderr.write("guard: refused, the guard could not read this call, and it names a push, a merge or a "
                             "kill. Send it again as a plain call.\n")
            return 2
        return 0
    try:
        return check(tool, tool_input, cwd, command)
    except OutOfTime as e:
        sys.stderr.write(f"guard: refused, {e}, mostly waiting on GitHub, so it could not check this call in time. "
                         "Run it again; when GitHub is slow, wait a minute first.\n")
        return 2
    except Exception as e:  # a bug or a surprise in the guard: refuse, never let the call through unchecked
        sys.stderr.write(f"guard: refused, the guard could not check this call ({type(e).__name__}: "
                         f"{str(e)[:200]}). Run it again on a line of its own; if it keeps happening, ask your "
                         "person.\n")
        return 2


def state_refusal(command: str) -> str:
    """Why a Bash line may not run because it names merges.json or merge-yeses.json, the files the merge guard reads
    each lead's merge mode and the person's yes in ask mode from, or gates.json, the gate record the ready guard reads,
    or "". Only `colony merges` at the person's own terminal writes the first two, and only `colony batch` and
    `colony build` the gate record, and no reading of a line can tell every write of a file from a read, so a line that
    names one, even split by quotes, is refused, and the Read and Grep tools read them. A program that builds the name
    itself gets past it, as docs/safety.md says."""
    named = MERGE_STATE.search(command.replace('"', "").replace("'", ""))
    if not named:
        return ""
    if named.group(1).lower() == "gates":
        return (f"ready guard: refused, this line names {named.group(0)}, which holds the head commits `colony batch` "
                "and `colony build` gated, for the ready guard, so only they write it, and no Bash line names it. "
                "Read it with the Read or Grep tool.")
    holds = "each lead's merge mode" if named.group(1).lower() == "merges" else \
        "the person's yes to each pull request in ask mode"
    return (f"merge guard: refused, this line names {named.group(0)}, which holds {holds} for the merge guard, so "
            "only `colony merges` at the person's own terminal writes it, and no Bash line names it. Read it with the "
            "Read or Grep tool, or list the modes with `colony merges`.")


def merge_refusals(merged: list[str]) -> list[str]:
    """The merge guard's message for its reasons, MERGE_REFUSAL for a merge the person hasn't allowed."""
    return [MERGE_REFUSAL.format(reason="; ".join(dict.fromkeys(merged)))] if merged else []


def ready_refusals(readied: list[str]) -> list[str]:
    """The ready guard's message for its reasons, READY_REFUSAL."""
    return [READY_REFUSAL.format(reason="; ".join(dict.fromkeys(readied)))] if readied else []


def check(tool: str, tool_input: dict, cwd: str, command: str) -> int:
    """The checks of one call main read: 2 with the reasons on stderr when a guard refuses it, else 0."""
    if tool.startswith("mcp__"):
        merged = tool_merges(tool, tool_input, cwd)
        readied = tool_readies(tool, tool_input, cwd)
        if merged or readied:
            sys.stderr.write("\n".join(limit_line([*merge_refusals(merged), *ready_refusals(readied)])) + "\n")
            return 2
        return 0
    rewrites: list[str] = []
    merged: list[str] = []
    killed: list[str] = []
    if "push" in command or re.search(r"(?<![\w.-])git(?![\w-])", command):
        rewrites, merged = pushes(command, cwd)
    readied: list[str] = []
    if "merge" in command.lower() or re.search(r"(?<![\w.-])gh(?![\w-])", command):
        merged += gh_merges(command, cwd)
    if re.search(r"(?<![\w.-])gh(?![\w-])", command):
        readied = gh_readies(command, cwd)
    lowered = command.lower()
    if any(word in lowered for word in ("kill", "fuser", "stop-process", "spps")):
        killed = kills(command)
    # The plain-line rule: a line that names a push, a gh merge or a kill anywhere is one plain command of that kind.
    for kind, pattern, reasons in (("push", RAW_PUSH, rewrites), ("merge", RAW_MERGE, merged),
                                   ("kill", RAW_KILL, killed)):
        named = kill_named(command) if kind == "kill" else bool(pattern.search(command))
        if named and (why := plain_line(command, kind, pattern)):
            what = {"push": "a `git push`", "merge": "a gh merge", "kill": "a kill"}[kind]
            reasons.append(f"this line names {what} with {why}: {PLAIN_STEP[kind]}")
    refusals = []
    if rewrites:
        branches = protected_branches(cwd)
        refusals.append(PUSH_REFUSAL.format(reason="; ".join(dict.fromkeys(rewrites)), branches=" and ".join(branches)))
    if merged:
        refusals += merge_refusals(merged)
    refusals += ready_refusals(readied)
    if killed:
        refusals.append(KILL_REFUSAL.format(reason="; ".join(dict.fromkeys(killed))))
    if state := state_refusal(command):
        refusals.append(state)
    if refusals:
        sys.stderr.write("\n".join(limit_line(refusals)) + "\n")
        return 2
    if tool_input.get("run_in_background") is True:
        return 0
    found = waits(command)
    if not found:
        return 0
    sys.stderr.write(REFUSAL.format(reason="; ".join(dict.fromkeys(found))) + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
