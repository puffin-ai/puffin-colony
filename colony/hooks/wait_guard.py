#!/usr/bin/env python3
"""Puffin Colony's wait guard: refuse a Bash call that waits in the foreground, so a session never blocks on a poll.
The same script holds the push guard, the kill guard and the merge guard, described below.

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

The file guard refuses Claude Code's Write, Edit, MultiEdit and NotebookEdit on the files that decide which code runs
for the repo (file_refusal): any colony.local.toml, anything under a .git folder or a worktree's .git file, the
pinned releases under ~/.cache/puffin-colony, and the files of the checkout [colony] source names, outside its
worktrees. It refuses them too on the files the merge guard reads the person's merge yes from: a project's
~/.colony/<project>/approvals.json, yes-log.json, merges.json and merge-yeses.json, and a session's saved identity
under ~/.colony/sessions/. A Bash line that names merges.json or merge-yeses.json, even split by quotes, is refused
too (state_refusal). A Bash line that writes one of the others, or a program that builds one's name itself, is not:
no reading of a line can find every way a program writes a file.

A hook stops an agent's honest mistakes, never a determined one: an agent that can edit .claude/settings.json, this
script or .git/config by hand can get past it. The real lock is the code host's branch protection, which `colony
safety protect` turns on.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import NamedTuple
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
# for a command: the guard reads a script a line runs (scripts), and a GraphQL query read from a file (api_merge).
TEXT_ADVICE = (" If these words are only text, such as a commit message or a pull request body that names them, write "
               "the text to a file with your file tool and pass the file, as `git commit -F <file>` and `gh pr create "
               "--body-file <file>` do. A push, a merge or a kill moved into a file or a script is still refused: run "
               "it as its own plain command.")
FILE_LIMIT = 1_000_000  # bytes of a script or a query file the guard reads; a longer one it can't check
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
    run = subprocess.run(argv, cwd=cwd or None, capture_output=True, text=True, timeout=time_left(GH_TIMEOUT))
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
HOLDS_REF = "refs/colony/holds"  # origin's merge freeze and red holds, which `colony freeze` and `colony health` keep
ADMIN = "--admin"  # gh pr merge's flag that merges past the branch's protection
APPROVALS = "approvals.json"  # the person's approvals in a project's state folder, as decisions keeps them
MERGES = "merges.json"  # each lead's lasting merge mode per branch, beside it, as decisions.merges_path keeps them
MERGE_MODES = ("auto", "ask", "off")  # decisions.MERGE_MODES, which the guard can't import
MERGE_YESES = "merge-yeses.json"  # the person's yes to each pull request in ask mode, as decisions.merge_yeses_path keeps
MERGE_YES_PHRASE = "colony merge yes"  # decisions.MERGE_YES_PHRASE: a comment's yes, before the head commit's sha
# A Bash line that names a file the merge guard reads the person's ask mode from, quotes left out: only `colony merges`
# at their own terminal writes them (state_refusal).
MERGE_STATE = re.compile(r"(?<![\w-])(merge-yeses|merges)\.json(?![\w-])", re.IGNORECASE)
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
SCRIPT_REFUSAL = ("script guard: refused, {reason}. The script guard reads each shell script a line runs, and the "
                  "scripts it runs in turn, so a push, a merge or a kill can't hide in one; it refuses a script it "
                  "can't read or find.")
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


def without_heredoc_bodies(command: str) -> str:
    """The command line without the bodies of its here-documents (split_heredocs)."""
    return split_heredocs(command)[0]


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


def colony_toml(cwd: str) -> str:
    """The text of the repo's .colony/colony.toml: the one in $CLAUDE_PROJECT_DIR, else in cwd, else beside this
    script's copy, or "" when there is none."""
    places = [os.environ.get("CLAUDE_PROJECT_DIR", ""), cwd, str(Path(__file__).resolve().parents[2])]
    for place in places:
        path = Path(place) / ".colony" / "colony.toml" if place else None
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


def base_branch(cwd: str) -> str:
    """[project] base from the repo's .colony/colony.toml, else main."""
    return project_base(colony_toml(cwd)) or "main"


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
    file tools out of. A deployment approval reads it back (deployment_refusal) and the status page shows the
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


# Scripts: a push, a merge or a kill moved into a file the line runs as a script


SCRIPT_SOURCES = {"source", "."}  # the shell's own commands that run a file's lines
SHELL_VALUE_OPTIONS = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}  # a shell's options that take a value
STDIN_NAMES = {"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}  # a shell's script read from standard input
PIPES = {"|", "|&"}  # the operators that feed a command's standard input from the one before
SPECIAL_FILES = ("/dev/", "/proc/")  # files that read a stream, never a script the guard can read in full
# The first bytes of a real program: ELF, Mach-O (both byte orders, 32 and 64 bit, and fat), and Windows' PE. A file
# counts as one only with a zero byte on its first line too, as bash's own check asks before it runs a file as a
# script when the system can't run it as a program.
PROGRAM_MAGIC = (b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
                 b"\xca\xfe\xba\xbe", b"MZ")
# A #! line's interpreter that is a shell, which reads the file as shell commands; any other, such as node or python,
# runs a program the guard doesn't read (docs/safety.md says so).
SHELL_NAME = re.compile(rf"^(?:{'|'.join((*SHELLS, 'busybox'))})(?:[-_]?[0-9][0-9.]*)?$")
# The #! interpreters that run a program, which the guard doesn't read but whose text it still scans for a push, a
# merge or a kill. An interpreter it doesn't know is read as a shell: never skipped.
KNOWN_PROGRAMS = re.compile(r"^(?:node|nodejs|deno|bun|tsx|ts-node|python[0-9.]*|pypy[0-9.]*|ruby[0-9.]*|perl[0-9.]*"
                            r"|php[0-9.]*|java|lua[0-9.]*|luajit|Rscript|julia|elixir|erl|escript|osascript"
                            r"|tclsh[0-9.]*|swift|kotlin|scala|groovy|guile|racket|sbcl)$")
SINKS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/fd/1", "/dev/fd/2"}  # outputs that write no file
# Interpreters an npm or pnpm launcher runs, from its own folder when the file is there (node_launcher).
INTERPRETERS = {"node", "nodejs", "python", "python3", "python2", "deno", "bun", "ruby", "perl", "php", "java",
                "lua", "Rscript", "julia", "elixir", "erl"}
# Programs that build other programs: a program run by its path that doesn't exist yet is one of theirs when one of
# them runs earlier on the same line, as in `go build -o bin/app . && ./bin/app`.
BUILDERS = {"make", "gmake", "bmake", "ninja", "cmake", "meson", "go", "cargo", "rustc", "gcc", "g++", "cc", "c++",
            "clang", "clang++", "tsc", "esbuild", "npm", "pnpm", "yarn", "bun", "npx", "bunx", "deno", "mvn", "gradle",
            "gradlew", "bazel", "bazelisk", "swift", "swiftc", "xcodebuild", "dotnet", "msbuild", "zig", "javac",
            "kotlinc", "scalac", "sbt", "ghc", "stack", "cabal", "dune", "mix", "uv", "pip", "pip3", "poetry",
            "nix-build", "just", "task", "pyinstaller"}
# Colony's own launcher, .colony/bin/colony, installs uv with this line, which pipes Astral's installer into sh. The
# guard knows the line as Colony writes it (guards.UV_INSTALL; a test keeps the two equal), and only that line.
UV_INSTALLER = "https://astral.sh/uv/install.sh"
UV_INSTALL = (f"if command -v curl >/dev/null 2>&1; then curl -LsSf {UV_INSTALLER}; else wget -qO- {UV_INSTALLER}; fi "
              "2>/dev/null | sh >/dev/null 2>&1")
SHELL_NO_SCRIPT = {"--version", "--help"}  # a shell asked only to describe itself runs no script
HELD = (("push", RAW_PUSH, "a `git push`"), ("merge", RAW_MERGE, "a gh merge"), ("kill", RAW_KILL, "a kill"))
# In a script's text the guard can't read as commands, what may run another script.
RAW_SCRIPT = re.compile(r"(?<![\w.-])(?:bash|sh|zsh|dash|source|eval)(?![\w-])|(?:^|[\s;&|(])\.\s|(?:^|[\s;&|(])\.{0,2}/")
NESTED = "nests shells, evals or scripts deeper than the guard follows, so run them plainly"
# Programs that only look at their words, or run commands somewhere this clone's credentials aren't, such as a
# container or another computer: a shell's name among their words runs nothing here. Any other program that names a
# shell among its words, such as caffeinate, arch, xargs or find -exec, may run it, so the script guard refuses it,
# except where xargs runs a shell with a -c line written out on the line (FEEDERS, fed_line).
INERT = {"which", "type", "whereis", "whence", "hash", "file", "ls", "stat", "readlink", "realpath", "echo", "printf",
         "cat", "head", "tail", "info", "help", "apropos", "grep", "egrep", "fgrep", "rg", "ag", "ack", "wc", "sort",
         "uniq", "cut", "tr", "basename", "dirname", "test", "[", "chsh", "chmod", "chown", "touch", "mkdir", "rm",
         "rmdir", "cp", "mv", "ln", "jq", "yq", "diff", "cmp", "tee", "du", "df", "ps", "pgrep", "pidof", "id",
         "whoami", "uname", "hostname", "date", "printenv", "tput", "stty", "true", "false", "shellcheck", "shfmt"}
SHELL_WORD = re.compile(rf"^(?:\S*/)?(?:{'|'.join((*SHELLS, 'busybox'))})(?:[-_]?[0-9][0-9.]*)?$")
# Programs whose words are a program of their own, which can run a command anywhere in it, such as sed's e command or
# awk's system(): a shell's name anywhere in their words counts.
TEXT_RUNNERS = {"sed", "gsed", "awk", "gawk", "nawk", "mawk"}
# Programs that run a command of their own words on this computer, adding words they read from their input or from
# the files they find: a shell they run with a -c line written out on the line is read as a shell's -c line is
# (fed_line), and refused only where a fed word can reach its code.
FEEDERS = {"xargs", "gxargs"}  # find, whose actions can run more than one command, stays refused
FED_SHELLS = {"sh", "bash", "dash"}  # the shells whose -c line the guard models; zsh, fish, csh and ksh stay refused
# The programs a word xargs feeds a -c line may reach as an argument: each only prints it or changes folder, and no
# option of theirs runs a program. printf takes one only after a written-out format (runs_fed).
FED_READERS = {"echo", "cd", "printf"}
# The long options of xargs the guard knows; any other one, such as GNU's `--repl=X` for --replace, is refused.
XARGS_LONG = {"--null", "--no-run-if-empty", "--verbose", "--exit", "--open-tty", "--interactive", "--show-limits"}
XARGS_LONG_VALUED = ("--max-procs=", "--max-args=", "--max-lines=", "--max-chars=", "--delimiter=", "--arg-file=",
                     "--eof=", "--process-slot-var=")
# A -c line that holds one of these beside a fed word is refused: bash's arithmetic and tests can run a command from
# a word (`a[$(cmd)]`), and a backquote, a declaration or a non-plain `${...}` the guard doesn't follow.
FED_UNREAD = re.compile(r"\(\(|\[\[|\$\[|`|(?<![\w-])(?:let|declare|typeset|local|readonly|export)(?![\w-])"
                        r"|\$\{(?![A-Za-z_][A-Za-z0-9_]*\}|[0-9]+\}|[@*#]\})")
# A shell parameter a -c line reads: a positional one ($1, ${2}, $@, $*), or a name ($dir, ${dir:-x}).
PARAMETER = re.compile(r"\$(?:\{[#!]?)?([0-9]+|[@*]|[A-Za-z_][A-Za-z0-9_]*)")
ASSIGNED = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.S)
SHELL_IN_TEXT = re.compile(rf"(?<![\w.-])(?:{'|'.join((*SHELLS, 'busybox'))})(?:[-_]?[0-9][0-9.]*)?(?![\w.-])")
STDIN_REFUSAL = ("a shell on this line reads its script on standard input from something the guard can't read: save "
                 "the script to a file, read it, and run it as `sh <file>`")
PLAIN_FOLDER = re.compile(r"^[^\s$`*?\[\]{}~'\"\\]+$|^~(?:/[^\s$`*?\[\]{}'\"\\]*)?$")  # a folder a cd names in full


def shell_segments(line: list[str], cwd: str = "") -> list[tuple[list[str], str, str, str, bool]]:
    """A line's simple commands as sequence() splits them, each with what a redirection gives its standard input,
    descriptor 0: the file after a `<`, or "<<" for what the guard can't read as a file, a here-document, a
    here-string, a copy of another descriptor (`<&3`, `0>&3`) or any other operator on descriptor 0, else ""; the
    operator before it, such as | for a command fed by a pipe; the folder it runs in, or "" when the guard can't
    name it; and whether it may write a file, by its program (writer) or an output redirection to a
    file. It follows a cd or pushd to a folder named in full, logically, as the shell does, and a ( ) group's own; a
    cd with no folder or ~, one where the line or this computer sets CDPATH or the line sets HOME, a popd, or a
    wrapper's -C or --chdir leaves the folder unknown. A redirection of any other descriptor, such as `3< file` or
    `2> file`, leaves standard input be."""
    found: list[tuple[list[str], str, str, str, bool]] = []
    words: list[str] = []
    given, before, skip, stdin, writes = "", "", "", False, False
    here, stack = cwd or ".", []
    cdpath = bool(os.environ.get("CDPATH")) or any(re.match(r"^(?:export\s+)?(?:CDPATH|HOME)=", word) or
                                                   word in ("CDPATH", "HOME") for word in line)

    def moved(done: list[str], after: str) -> str:
        """The folder after a finished command, followed by `after`."""
        program = run_program(done)
        if moves_folder(done):
            return here  # a wrapper moves only its own command
        name = PurePath(program[0]).name if program else ""
        if name not in LINE_CHANGES:
            return here
        if name == "popd" or not here or after in ("|", "|&", "&"):
            return ""
        operands = [word for word in program[1:] if word != "--"]
        if len(operands) != 1 or operands[0].startswith(("-", "~")) or not PLAIN_FOLDER.fullmatch(operands[0]):
            return ""  # no folder, ~, an option or a word the guard can't read: HOME and the rest may differ
        target = operands[0]
        if cdpath and not target.startswith(("/", "./", "../")):
            return ""  # CDPATH may send a bare name elsewhere
        folder = os.path.normpath(os.path.join(here, target))  # logical, as cd follows .. by default
        return folder if os.path.isdir(folder) else ""

    for token in line:
        if skip:
            if stdin:
                given = token if skip == "<" else "<<"
            elif skip.startswith((">", "&>")) and not skip.endswith("&") and os.path.normpath(token) not in SINKS:
                writes = True  # output to a file, a /dev/../ path too
            skip, stdin = "", False
        elif token in REDIRECTIONS or token.startswith("<<"):
            descriptor = int(words.pop()) if words and words[-1].isdigit() else None
            skip = token
            # Standard input changes when the redirection targets descriptor 0: any operator that names it, such as
            # `0>&3`, and an input one that names none. Only a plain `<` gives a file the guard can read.
            stdin = descriptor == 0 or (descriptor is None and token.startswith("<"))
        elif token and set(token) <= PUNCTUATION:
            if words:
                own = "" if moves_folder(words) else here
                found.append((words, given, before, own, writes or writer(words)))
                here = moved(words, token)
            if token == "(":
                stack.append(here)
            elif token == ")" and stack:  # a group's end; a case pattern's ) closes no group
                here = stack.pop()
            words, given, before, writes = [], "", token, False
        elif token not in ("{", "}"):
            words.append(token)
    if words:
        own = "" if moves_folder(words) else here
        found.append((words, given, before, own, writes or writer(words)))
    return found


def moves_folder(words: list[str]) -> bool:
    """Whether a simple command's wrapper runs its program in another folder: -C, -D, --chdir and the rest
    (FOLDER_OPTIONS), also inside a short option group such as env's -iC, or as a --chdir prefix."""
    return any(moving_word(word) for word in command_parts(words)[0])


# Commands that write no file and run no other command (writer). Any command not listed may write one, so an earlier
# command on a line may have made the program a later one runs.
KEEPS_FILES = {"cd", "pushd", "popd", "echo", "printf", "test", "[", "[[", "true", "false", ":", "dirname",
               "basename", "uname", "pwd", "exit", "export", "unset", "ls", "cat", "grep", "rm", "rmdir", "mkdir",
               "chmod", "which", "type", "sleep", "wait", "date"}


def writer(words: list[str]) -> bool:
    """Whether a simple command may write a file: every command but one KEEPS_FILES lists, and any whose words run a
    command of their own, such as a quoted $(...) or `...`. A command the guard doesn't know counts as a write."""
    if any(mark in word for word in words for mark in ("$(", "`", "<(", ">(")):
        return True
    program = run_program(words)
    return bool(program) and PurePath(program[0]).name not in KEEPS_FILES


class Variables(NamedTuple):
    """What a text binds: the values the guard can follow (`values`), every name it binds in any way (`bound`),
    whether it holds something that may bind any name unseen (`opaque`, REBINDS), whether a name it never binds
    may take this computer's value (`environment`), which a line that ran it may have bound unseen, and whether it
    may change how it, or a script it runs, reads its own lines (`steers`, STEERS), when it follows no value; and the
    lines it read in full as an own-folder idiom (`settled`, own_folder), which the script check then leaves out."""

    values: dict
    bound: frozenset
    opaque: bool = False
    environment: bool = True
    steers: bool = False
    settled: frozenset = frozenset()


NO_VARIABLES = Variables({}, frozenset())
NAME_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SCRIPT_FOLDER = re.compile(r'\$\(dirname\s+"?(?:\$0|\$\(echo\s+"\$0"\s*\|\s*sed\s[^)]*\))"?\)')
PLAIN_VALUE = re.compile(r"""[^\s$`'";|&()<>\\]+|'[^'\n]*'|"[^"$`\\]*\"""")
SET_OPTIONS = re.compile(r"set(?:\s+[-+][A-Za-z]+(?:\s+[a-z]+)?)*")  # set -eu, set -euo pipefail
# Commands that bind the names they are given, in bash and zsh.
BINDER_NAMES = ("read|export|readonly|unset|getopts|mapfile|readarray|vared|zparseopts|strftime|zstat|sysread|getln"
                "|compgen|zformat|zregexparse|pcre_match|zle")
BINDERS = re.compile(rf"\b(?:{BINDER_NAMES})\b([^;\n|&]*)")
# What may bind a name the guard can't see or name: eval, source or ., an alias or a function (one named dirname,
# say), declare, typeset or local (a nameref among them), let, arithmetic, select, coproc, trap, enable, printf -v,
# print -v, wait -p, set -A, ${NAME=value}, an array element, a named descriptor such as {NAME}>, and a binding
# command given a name made at run time, such as read "$n". A text that holds any of them resolves no variable.
RUN_TIME_BINDS = (r"\b(?:eval|alias|declare|typeset|let|select|coproc|trap|enable)\b"
                  r"|\bprintf?\b[^;\n|&]*\s-v|\bwait\b[^;\n|&]*\s-p|\bset\s+[-+]A\b"
                  r"|\(\(|\$\{[A-Za-z_]\w*:?=|[A-Za-z_]\w*\[[^\]\n]*\]\+?=|\{[A-Za-z_]\w*\}\s*[<>]"
                  rf"|\b(?:{BINDER_NAMES}|local)\b[^;\n|&<>]*\s[\"']*[$`]")
REBINDS = re.compile(RUN_TIME_BINDS + r"|\b(?:function|local)\b|[\w-]+\s*\(\s*\)", re.M)
# A file a script sources runs in the script's own shell, so it may bind the script's names: the script follows its
# values past it only when the guard reads the file and finds nothing in it that may (quiet_source).
SOURCES = re.compile(r"\bsource\b|(?:^|[;&|(\s])\.\s", re.M)
# What a sourced file may not hold: any of REBINDS but its own functions and `local`, which bind nothing of the
# script's that the file doesn't name, and no further source.
SOURCED_REBINDS = re.compile(RUN_TIME_BINDS + r"|\bsource\b|(?:^|[;&|(\s])\.\s", re.M)
# The values that name a script's own folder, or its repo's top folder, set once at its top (own_folder). REF is the
# script's path, as $0 or ${BASH_SOURCE[0]}; DIRNAME its folder, as dirname names it.
REF = r'"?(?P<ref>\$0|\$\{BASH_SOURCE\[0\]\})"?'
DIRNAME = rf'\$\(dirname\s+(?:--\s+)?{REF}\)'
QUIET = r'(?:\s*(?:>\s*/dev/null(?:\s+2>&1)?|&>\s*/dev/null|2>\s*/dev/null))?'
OWN_FOLDER = [
    ("dirname", re.compile(DIRNAME)),
    ("logical", re.compile(rf'\$\(cd\s+(?:--\s+)?"?{DIRNAME}"?{QUIET}\s*&&\s*pwd{QUIET}\)')),
    ("physical", re.compile(rf'\$\(cd\s+(?:--\s+)?"?{DIRNAME}"?{QUIET}\s*&&\s*pwd\s+-P{QUIET}\)')),
    ("physical", re.compile(rf'\$\((?:realpath|readlink\s+-f)\s+(?:--\s+)?"?{DIRNAME}"?\)')),
    ("target", re.compile(rf'\$\(dirname\s+(?:--\s+)?"?\$\((?:realpath|readlink\s+-f)\s+(?:--\s+)?{REF}\)"?\)')),
    ("top", re.compile(r'\$\(git\s+rev-parse\s+--show-toplevel\)')),
]
# Variables the shell sets itself, such as PWD after a cd or REPLY after a read: the guard's own environment says
# nothing of them. Only an upper-case name may come from this computer's environment (zsh's path and cdpath are
# PATH's and CDPATH's).
SHELL_SET = {"PWD", "OLDPWD", "REPLY", "OPTARG", "OPTIND", "MAPFILE", "READLINE_LINE", "RANDOM", "SRANDOM",
             "SECONDS", "LINENO", "BASH_REMATCH", "BASH_SOURCE", "BASH_ARGV", "BASH_ARGC", "BASH_LINENO",
             "BASH_COMMAND", "BASH_SUBSHELL", "BASHPID", "FUNCNAME", "PIPESTATUS", "COPROC", "DIRSTACK",
             "EPOCHREALTIME", "EPOCHSECONDS", "HISTCMD", "SHLVL", "PPID", "UID", "EUID", "GROUPS", "MATCH"}
ENVIRONMENT_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
# Characters the shell reads as part of a word but Python's splitlines() and strip() read as a line break or a space,
# such as a form feed or a Unicode line separator: a text that holds one resolves no variable.
STRAY = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029]")
# What in a text can change how a script reads its own lines, the script's own text or the line that runs it: the
# programs its commands find (PATH), a file bash, sh or zsh reads first (BASH_ENV, ENV, ZDOTDIR, HOME), how it splits
# words (IFS), its options, the libraries its programs load (LD_, DYLD_), functions passed down in the environment
# (BASH_FUNC_, export -f), and env with options, such as env -u PATH. A text that holds any of them follows no value
# of its own, and nor does a script it runs (within).
STEERS = re.compile(r"\b(?:BASH_ENV|ENV|ZDOTDIR|HOME|XDG_CONFIG_HOME|IFS|SHELLOPTS|BASHOPTS|LD_\w+|DYLD_\w+)\+?="
                    r"|(?i:\b(?:path|cdpath|fpath|module_path|manpath)\+?=)|BASH_FUNC_|\bexport\b[^;\n|&]*\s-f\b"
                    r"|\benv\s+-")
STEERING = {"PATH", "BASH_ENV", "ENV", "ZDOTDIR", "HOME", "XDG_CONFIG_HOME", "IFS", "SHELLOPTS", "BASHOPTS", "CDPATH"}
# The names that hold where programs and functions are found, in any case: zsh ties path, cdpath, fpath and
# module_path to PATH, CDPATH, FPATH and MODULE_PATH.
SEARCH_PATHS = {"PATH", "CDPATH", "FPATH", "MODULE_PATH", "MANPATH"}
# The commands whose operands bind the names they hold, after the shell takes their quotes off (named_bindings).
EXPORTERS = {"export", "readonly", "unset", "env"}
# Names a line may set before it runs a script and still let the script follow its own values: they change no
# shell's reading. Any other name the line binds may reach the script, so the script follows none (within).
HARMLESS = {"CI", "NODE_ENV", "DEBUG", "VERBOSE", "FORCE_COLOR", "NO_COLOR", "TZ", "RUST_BACKTRACE",
            "PYTHONUNBUFFERED"}


def steering(name: str) -> bool:
    """Whether binding `name` can change how a script reads its own lines (STEERS)."""
    return name in STEERING or name.upper() in SEARCH_PATHS or name.startswith(("LD_", "DYLD_", "BASH_FUNC_", "GIT_"))


def named_bindings(text: str) -> set[str] | None:
    """The names a text binds, read as the shell reads its words, quotes taken off, so `export P"ATH"=x` binds PATH:
    each assignment before a command, env's among them, and each operand of export, readonly, unset or env. None when
    the guard can't read the text as words, or an operand binds a name it can't read, such as `export "$n=x"`."""
    try:
        line = tokens(text)
    except ValueError:
        return None
    found: set[str] = set()
    for words in simple_commands(line):
        head, program = command_parts(words)
        found |= {word.partition("=")[0] for word in head if ASSIGNMENT.match(word)}
        if program and PurePath(program[0]).name in EXPORTERS:
            for word in program[1:]:
                name = word.partition("=")[0]
                if word.startswith("-") and "=" not in word:
                    continue
                if not NAME_WORD.fullmatch(name):
                    return None
                found.add(name)
    return found


def only_read(name: str, text: str) -> bool:
    """Whether `text` names `name` in its one assignment and otherwise only as $name or ${name}: any other mention,
    such as read name, printf -v name, {name}> or ${name:=x}, may bind it, and so may one glued to an option, such as
    read -aname, so the end of any longer word that ends in the name counts as a mention too."""
    mentions = len(re.findall(rf"{name}(?!\w)", text))
    reads = len(re.findall(rf"\${name}(?!\w)|\$\{{{name}\}}", text))
    return mentions == reads + 1


def own_folder(value: str, path: str | None, cwd: str, sourced: bool) -> str | None:
    """The folder a value names when it is one of the idioms for a script's own folder (OWN_FOLDER), else None:
    `$(dirname "$0")` or `$(dirname "${BASH_SOURCE[0]}")`, as dirname gives it; that inside `$(cd … && pwd)`, in
    full, or `pwd -P`, `realpath` or `readlink -f`, with links followed; the folder of `$(realpath "$0")`; and
    `$(git rev-parse --show-toplevel)`, the repo's top folder from `cwd`. `path` is the script's path as it was run
    or sourced, and `cwd` the folder it starts in. A sourced file's $0 is the script's that sourced it, so only
    ${BASH_SOURCE[0]} names its own folder; a typed line (`path` None) names none."""
    if len(value) > 1 and value[0] == value[-1] == '"' and value[1:3] == "$(":
        value = value[1:-1]
    for kind, pattern in OWN_FOLDER:
        found = pattern.fullmatch(value)
        if not found:
            continue
        if kind == "top":
            try:
                run = subprocess.run(["git", "-C", cwd or ".", "rev-parse", "--show-toplevel"], capture_output=True,
                                     text=True, timeout=time_left(5))
            except (OSError, subprocess.SubprocessError):
                return None
            return run.stdout.strip() or None if run.returncode == 0 else None
        if path is None or (sourced and found["ref"] == "$0"):
            return None
        if kind == "dirname":
            return os.path.dirname(path) or "."
        if not cwd and not os.path.isabs(path):
            return None
        full = os.path.join(cwd, path)
        if kind == "logical":
            return os.path.normpath(os.path.dirname(full))
        if kind == "physical":
            return os.path.realpath(os.path.dirname(full))
        return os.path.dirname(os.path.realpath(full))  # target: the folder of the file the path links to
    return None


def quiet_source(word: str, folder: str, variables: Variables) -> Variables | None:
    """What a file a script sources binds, when it can't change the script's values: the guard reads it, it names
    none of them but as $name or ${name}, and it holds nothing SOURCED_REBINDS or STEERS matches. None when it may."""
    path = expand(word, variables)
    if not word or "$" in path or (not folder and not os.path.isabs(path)):
        return None
    status, text = script_text(path, folder, True)
    if status != "text" or SOURCED_REBINDS.search(text) or STRAY.search(text) or STEERS.search(text):
        return None
    body = "\n".join(line for line in text.split("\n") if not line.lstrip(" \t").startswith("#"))
    for name in variables.values:
        if len(re.findall(rf"{name}(?!\w)", body)) != len(re.findall(rf"\${name}(?!\w)|\$\{{{name}\}}", body)):
            return None
    found = script_variables(text, None, folder)
    return None if found.steers or named_bindings(text) is None else found


def script_variables(text: str, path: str | None, cwd: str = "", sourced: bool = False) -> Variables:
    """The variables a text binds. A name has a value the guard follows only when the text sets it once, in its
    straight-line start, the lines before any other command (blank lines, comments and `set -eu` aside), and
    otherwise names it only as $name or ${name} (only_read): to a plain word or a quoted one with no $, ` or \\, or
    to one of the idioms that name the script's own folder or its repo's top folder (own_folder; `path` is the script
    as it was run or sourced, `cwd` the folder it starts in, and a typed line's `path` is None). A text REBINDS
    matches resolves none, and so does one that sources a file that may change its values (quiet_source)."""
    counts: dict[str, int] = {}
    for match in re.finditer(r"(?<![\w$.\-/])([A-Za-z_][A-Za-z0-9_]*)\+?=", text):
        counts[match[1]] = counts.get(match[1], 0) + 1
    for match in BINDERS.finditer(text):
        for word in match[1].split():
            name = word.partition("=")[0]
            if NAME_WORD.fullmatch(name):
                counts[name] = counts.get(name, 0) + 2  # never a single plain binding
    for match in re.finditer(r"\bfor\s+([A-Za-z_][A-Za-z0-9_]*)\b", text):
        counts[match[1]] = counts.get(match[1], 0) + 2
    named = named_bindings(text)
    for name in named or ():
        counts.setdefault(name, 2)  # bound where only the shell's reading sees it, such as export P"ATH"=x
    opaque = bool(REBINDS.search(text) or STRAY.search(text)) or named is None
    steers = bool(STEERS.search(text)) or any(steering(name) for name in counts)
    lines = [line for line in text.split("\n") if not line.lstrip(" \t").startswith("#")]  # as the shell splits it
    body, values, settled = "\n".join(lines), {}, set()
    for line in [] if opaque or steers else lines:
        line = line.strip(" \t")
        named = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
        if not line or SET_OPTIONS.fullmatch(line):
            continue
        folder = own_folder(named[2], path, cwd, sourced) if named else None
        if not named or not (folder or SCRIPT_FOLDER.fullmatch(named[2]) or PLAIN_VALUE.fullmatch(named[2])):
            break  # the straight-line start ends at the first other command
        name, value = named[1], named[2]
        if counts.get(name) != 1 or not only_read(name, body):
            continue
        if folder:
            values[name] = folder
            settled.add(line)  # an idiom read in full: it runs nothing the script check needs to read
        elif not SCRIPT_FOLDER.fullmatch(value):
            values[name] = value.strip("'\"")
        elif path is not None and not sourced:
            values[name] = os.path.dirname(path) or "."
    found = Variables(values, frozenset(counts), opaque, steers=steers, settled=frozenset(settled))
    if opaque or not SOURCES.search(body):
        return found
    # Each file the text sources must leave its values be, and binds names of its own, which then never come from
    # this computer; any source the guard can't place, such as one behind `builtin`, resolves nothing.
    try:
        segments = shell_segments(tokens(text), cwd)
    except ValueError:
        return found._replace(values={}, opaque=True)
    placed = []
    for words, _, _, here, _ in segments:
        program = run_program(words)
        if program and program[0] in SCRIPT_SOURCES:
            placed.append((program[1] if len(program) > 1 else "", here))
    if len(placed) < len(SOURCES.findall(body)):
        return found._replace(values={}, opaque=True)
    for word, folder in placed:
        quiet = quiet_source(word, folder, found)
        if quiet is None:
            return found._replace(values={}, opaque=True)
        found = found._replace(bound=found.bound | quiet.bound)
    return found


def within(outer: Variables, inner: Variables) -> Variables:
    """The variables a script run from a line sees: its own values, unless the line may steer how the script reads
    its lines (STEERS, a name it binds that HARMLESS doesn't list, or a line that may bind any name unseen), and none
    from this computer for a name the line binds or exports, nor for any name when the line may bind one unseen."""
    steered = outer.opaque or outer.steers or bool(outer.bound - HARMLESS)
    return inner._replace(values={} if steered else inner.values, bound=inner.bound | outer.bound,
                          environment=inner.environment and outer.environment and not outer.opaque,
                          steers=inner.steers or steered)


def inner_variables(outer: Variables, text: str) -> Variables:
    """The variables a shell's -c line or eval's text sees: no value the guard follows, since an outer value may not
    reach a new shell and the text's own bindings come in an order the guard doesn't follow; this computer's own
    for a name neither text binds."""
    inner = script_variables(text, None)
    return Variables({}, outer.bound | inner.bound, outer.opaque or inner.opaque, outer.environment,
                     outer.steers or inner.steers)


def expand(word: str, variables: Variables) -> str:
    """A path word with variables filled in: a name the text binds takes the value script_variables follows, or none
    when it binds the name in a way the guard can't follow; an upper-case name it never binds, and no shell sets
    itself (SHELL_SET), takes this computer's value, unless a line that ran the text may have bound it. A $ left
    over is a variable the guard can't resolve, and so is a ~ when the text may bind HOME."""

    def fill(match: re.Match) -> str:
        name = match[1] or match[2]
        if variables.opaque:
            return match[0]
        if name in variables.values:
            return variables.values[name]
        if (not variables.environment or name in variables.bound or name in SHELL_SET
                or not ENVIRONMENT_NAME.fullmatch(name)):
            return match[0]
        return os.environ.get(name, match[0])

    filled = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", fill, word)
    if re.match(r"~(?:/|$)", filled) and (variables.opaque or not variables.environment or "HOME" in variables.bound):
        return "$HOME" + filled[1:]
    return os.path.expanduser(filled)


def script_named(program: list[str]) -> tuple[str, bool]:
    """The file a simple command runs as a script, and whether a shell or source reads it rather than a program run by
    its path: a shell's first operand (`bash f`, `sh -e f`), `-` when it reads its script on standard input (no
    operand, `-`, or -s in its options), the file `source f` or `. f` reads, or a program named by its path (`./f`).
    ("", False) for none."""
    if not program:
        return "", False
    if is_shell(PurePath(program[0]).name):
        if program[1:2] and program[1] in SHELL_NO_SCRIPT:  # only first: later, it is the script's own argument
            return "", True
        skip, ended = False, False
        for word in program[1:]:
            if skip:
                skip = False
            elif ended or not word.startswith(("-", "+")):
                return ("-" if word in STDIN_NAMES else word), True  # the first operand is the script
            elif word in ("-", "--"):
                ended = True  # the options end, and the next word is the script, whatever it looks like
            elif word in SHELL_VALUE_OPTIONS:
                skip = True
            elif word.startswith("-") and not word.startswith("--") and "s" in word[1:]:
                return "-", True  # -s: the script is standard input, and the operands only its arguments
        return "-", True
    if program[0] in SCRIPT_SOURCES:
        return (program[1] if len(program) > 1 else ""), True
    return (program[0], False) if "/" in program[0] else ("", False)


def runs_as_shell(data: bytes) -> bool:
    """Whether a file run by its path runs as shell commands: its #! line names a shell, through env or not, or it has
    no #! line and isn't a real program (PROGRAM_MAGIC with a zero byte on its first line), so a shell runs it as sh.
    A #! that names an interpreter KNOWN_PROGRAMS lists, such as node or python, runs a program; any other #!, one
    the guard doesn't know, is read as shell commands, so nothing is skipped by a name the guard can't place."""
    first = data.split(b"\n", 1)[0]
    if not data.startswith(b"#!"):
        return not (data.startswith(PROGRAM_MAGIC) and b"\0" in first)
    words = first[2:].split(b"\0", 1)[0].decode("utf-8", errors="replace").split()  # the system stops at a zero byte
    if not words:
        return True  # "#!" alone names nothing to run, so the system hands the file to sh
    interpreter = PurePath(words[0]).name
    if interpreter == "env":
        program = program_words(words)  # env's options and -S as the env wrapper reads them
        interpreter = PurePath(program[0]).name if program and program[0] != words[0] else ""
    return bool(SHELL_NAME.fullmatch(interpreter)) or not KNOWN_PROGRAMS.fullmatch(interpreter)


def script_text(name: str, cwd: str, read_by_shell: bool) -> tuple[str, str]:
    """A script's text, read from `cwd` as the shell finds it, its zero bytes dropped (and on Windows the CR of each
    CRLF line end, as Git's bash drops it), as ("text", its text); else
    ("program", its text) for a file run by its path that runs no shell commands (runs_as_shell), ("missing", "") for a file
    that isn't there, or ("unread", "") for one the guard can't read in full: no regular file, or longer than
    FILE_LIMIT. A file a shell or source reads is always text to the guard, as it is to the shell."""
    path = Path(os.path.expandvars(os.path.expanduser(name)))
    path = path if path.is_absolute() else Path(cwd or ".") / path
    if name in STDIN_NAMES or str(path).startswith(SPECIAL_FILES):
        return "unread", ""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return "unread", ""
        with open(path, "rb") as handle:
            data = handle.read(FILE_LIMIT + 1)
    except FileNotFoundError:
        return "missing", ""
    except OSError:
        return "unread", ""
    if not read_by_shell and not data.startswith(b"#!") and not runs_as_shell(data):
        return "program", ""  # a compiled program: its text is no script, and holds words such as git's own usage
    if len(data) > FILE_LIMIT:
        return "unread", ""
    text = data.replace(b"\0", b"").decode("utf-8", errors="replace")
    if os.name == "nt":  # Git's bash drops a CRLF line end's CR, which elsewhere is part of the word before it
        text = text.replace("\r\n", "\n")
    return ("text" if read_by_shell or runs_as_shell(data) else "program"), text


# npm's and pnpm's launchers (cmd-shim's, such as pnpm's node_modules/.bin/vitest), line for line: the line that
# names the launcher's own folder, the lines around it, and the lines that run its interpreter (node_launcher).
SHIM_FOLDER = 'basedir=$(dirname "$(echo "$0" | sed -e \'s,\\\\,/,g\')")'
SHIM_LINES = re.compile(r'#!/bin/sh|case `uname` in|\*CYGWIN\*(?:\|\*MINGW\*\|\*MSYS\*)?\)'
                        r'(?: basedir=`cygpath -w "\$basedir"`;;)?|if command -v cygpath > /dev/null 2>&1; then'
                        r'|basedir=`cygpath -w "\$basedir"`|fi|;;|esac|else|if \[ -z "\$NODE_PATH" \]; then'
                        r'|export NODE_PATH="[^"$`\\]*(?::\$NODE_PATH)?"|ret=\$\?|exit \$ret')
SHIM_RUNS = re.compile(r'if \[ -x "\$basedir/(?P<own>[\w.-]+)" \]; then'
                       r'|(?:exec )?(?:"\$basedir/(?P<run>[\w.-]+)"|(?P<path>[\w.-]+)) +"\$basedir/[^"$`\\]*" "\$@"')


def node_launcher(text: str) -> str:
    """The interpreter an npm or pnpm launcher runs, such as node, when `text` is such a launcher line for line, else
    "". The launcher runs "$basedir/<interpreter>" from its own folder when that file is there, and the interpreter
    on PATH when it isn't."""
    named, folder = set(), False
    if STRAY.search(text):
        return ""
    for line in text.split("\n"):  # as the shell splits it
        line = line.strip(" \t")
        if line == SHIM_FOLDER:
            folder = True
        elif line and not SHIM_LINES.fullmatch(line):
            runs = SHIM_RUNS.fullmatch(line)
            if not runs:
                return ""
            named.add(runs["own"] or runs["run"] or runs["path"])
    return next(iter(named)) if folder and len(named) == 1 and named <= INTERPRETERS else ""


def script_findings(name: str, cwd: str, depth: int, read_by_shell: bool, built: bool = False,
                    wrote: bool = False, variables: Variables = NO_VARIABLES,
                    sourced: bool = False) -> list[tuple[str, str]]:
    """(kind, what) for each push, merge or kill a script holds, or a script it runs in turn holds: what follows the
    script's name in a reason, such as "holds a `git push`". Kind script is the script guard's: a script it can't
    read or find, a program run by its path that doesn't exist yet and that nothing earlier on the line (`built`)
    builds, and scripts nested deeper than DEPTH. A program it doesn't read still may not name a push, a merge or a
    kill in its text. An npm or pnpm launcher (node_launcher) whose own interpreter, such as "$basedir/node", isn't
    there runs the one on PATH, unless an earlier command on the line may write a file (`wrote`, writer) and none
    builds. `variables` are the line's that ran it (within), and `sourced` says a source or . reads it."""
    status, text = script_text(name, cwd, read_by_shell)
    if status == "program":
        return [(kind, f"holds {what}, in a program the guard doesn't read") for kind, pattern, what in HELD
                if pattern.search(text)]
    if status == "missing":
        if read_by_shell:
            return [("script", "can't be found from this folder: run it by a path the guard can read")]
        if built:
            return []  # a program the line builds first
        return [("script", "doesn't exist yet, and nothing earlier on this line builds it: run it on a line of its "
                           "own once it exists, so the guard can read it")]
    if status == "unread":
        return [("script", "can't be read in full from this folder, so the guard can't check that it pushes, merges "
                           "or kills nothing: run it by a path the guard can read")]
    held = [(kind, f"holds {what}, which the guard can't check inside a script") for kind, pattern, what in HELD
            if pattern.search(text)]
    if held:
        return held
    text = "\n".join(line for line in text.split("\n") if line.strip(" \t") != UV_INSTALL)  # Colony's own installer
    parsed = parsed_findings(text, cwd)  # what the guards' own reading finds, past quotes the raw patterns miss
    if parsed:
        return parsed
    try:
        tokens(text)
    except ValueError:  # its text can't be read as commands: refuse when it may run another script
        return [("script", f"runs commands the guard can't read, and may run another script, so {NESTED}")] \
            if RAW_SCRIPT.search(text) else []
    interpreter = node_launcher(text)
    if interpreter:
        own = os.path.join(os.path.dirname(name) or ".", interpreter)
        if script_text(own, cwd, False)[0] != "missing":
            return [(kind, f"runs {own}, which {what}")
                    for kind, what in script_findings(own, cwd, depth + 1, False, built, wrote, variables)]
        if built or not wrote:
            return []  # the launcher runs the interpreter on PATH
        return [("script", f"runs {own} when that file is there, and an earlier command on this line may write it: "
                           "run the launcher on a line of its own")]
    if depth >= DEPTH:
        return [("script", NESTED)] if scripts(text, cwd, DEPTH, probe=True) else []
    return [(kind, f"runs {inner}, which {what}" if inner else f"runs a line where {what}")
            for kind, inner, what in scripts(text, cwd, depth + 1, variables=within(variables,
                                             script_variables(text, name, cwd, sourced)), built=built, wrote=wrote)]


def parsed_findings(text: str, cwd: str) -> list[tuple[str, str]]:
    """(kind, what) for each push, merge or kill the guards' own reading of a script's text refuses, as they read a
    line typed directly: a push, a merge or a kill the raw patterns miss, such as git "push" or pk''ill."""
    try:
        rewrites, merged = pushes(text, cwd)
        merged = [*merged, *gh_merges(text, cwd)]
        killed = kills(text)
    except (ValueError, RecursionError):
        return [("script", "holds commands the guard can't read")]
    return [*(("push", f"holds a push the push guard refuses: {reason}") for reason in rewrites),
            *(("merge", f"holds a command the merge guard refuses: {reason}") for reason in merged),
            *(("kill", f"holds a kill the kill guard refuses: {reason}") for reason in killed)]


def fed_files(segments: list[tuple[list[str], str, str, str, bool]], index: int, given: str,
              before: str) -> list[str] | None:
    """The files a shell reads its script from on standard input: the regular file a `<` gives it, or the files a
    plain `cat` before a pipe gives it. None when anything else feeds it: a here-document or here-string, which can
    expand to a file's text, process substitution, another program, or a cat of its own standard input."""
    if given:
        return None if given == "<<" else [given]
    if before not in PIPES or not index:
        return None
    words, cat_given, *_ = segments[index - 1]
    feeder = run_program(words)
    files = [word for word in feeder[1:] if not word.startswith("-") or word == "-"]
    if not feeder or PurePath(feeder[0]).name != "cat" or cat_given or not files:
        return None
    return None if any(word in STDIN_NAMES or word.startswith(SPECIAL_FILES) for word in files) else files


XARGS_VALUED = set("adEILnPsJRS")  # xargs's short options that take a value, attached or as the next word
XARGS_FLAGS = set("0oprtx")
XARGS_OPTIONAL = set("eil")  # GNU's short options whose value can only be attached


def xargs_operand(options: list[str]) -> str:
    """The first word among xargs's words before the shell that is no xargs option or option value, or "" when every one
    is: xargs runs its first operand, so a word such as `git` there, not the shell, is the program it runs. An option
    letter the guard doesn't know counts as such a word, since its value may be the next word."""
    skip = False
    for i, word in enumerate(options):
        if skip:
            skip = False
            continue
        if word == "--":
            return options[i + 1] if i + 1 < len(options) else ""
        if word.startswith("--"):
            continue  # fed_line checks each long option against XARGS_LONG and XARGS_LONG_VALUED
        if not word.startswith("-") or word == "-":
            return word
        for j, letter in enumerate(word[1:], 1):
            if letter in XARGS_VALUED:
                skip = j == len(word) - 1
                break
            if letter in XARGS_OPTIONAL:
                break
            if letter not in XARGS_FLAGS:
                return word
    return ""


def fed_line(name: str, arguments: list[str], at: int) -> tuple[str, str] | None:
    """For xargs (FEEDERS), whose words name a shell at `arguments[at]`: the shell's -c line, written out on the line,
    and a reason to refuse it ("" when it may run): an option bundles a replace option the guard can't read; the line
    holds the replace string (`{}`, or the -I, -i, -J or --replace value), so a word xargs reads is put into its code;
    or the line may run such a word, as a positional parameter or a name bound from one, as code (runs_fed). None when the shell has no -c line
    before its first operand: it then reads its script from a word or from standard input, which stays refused."""
    words = arguments[at + 1:]  # xargs ends nothing at `;` or `+`: every word after the line is a positional parameter
    line_at, skip = None, False
    for i, word in enumerate(words):
        if skip:
            skip = False
        elif not word.startswith(("-", "+")) or word in ("-", "--"):
            break
        elif word in SHELL_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("--") and "c" in word[1:]:
            line_at = i
            break
    if line_at is None:
        return None
    if line_at + 1 >= len(words):
        return "", "its shell has a -c option with no line after it"
    if words[line_at + 1].startswith(("-", "+")):  # the shell takes its line from the first word that is no option
        return "", "its shell has options after -c that the guard doesn't follow to its line"
    line, given = words[line_at + 1], words[line_at + 2:]
    feeder = PurePath(name).name.removeprefix("g")
    options = arguments[:at]
    stray = xargs_operand(options)
    if stray:
        return "", f"`{stray}` stands before the shell, so xargs runs that word, not the shell"
    replaces = {"{}"}
    for i, word in enumerate(options):
        value = options[i + 1] if i + 1 < len(options) else ""
        if word.startswith("-") and not word.startswith("--") and len(word) > 2 and word[1] not in "IJi" \
                and any(letter in "IJi" for letter in word[2:]):
            return "", f"`{word}` bundles a replace option the guard can't read"
        if word.startswith("--") and word != "--replace" and not word.startswith("--replace=") \
                and word not in XARGS_LONG and not word.startswith(XARGS_LONG_VALUED):
            return "", f"`{word}` is an xargs option the guard doesn't know"
        if word in ("-I", "-J"):
            replaces.add(value)
        elif word.startswith(("-I", "-J")) and not word.startswith("--"):
            replaces.add(word[2:])
        elif word.startswith("-i") and not word.startswith("--"):
            replaces.add(word[2:] or "{}")
        elif word == "--replace" or word.startswith("--replace="):
            replaces.add(word.partition("=")[2] or "{}")
    replaces.discard("")
    held = next((mark for mark in sorted(replaces)
                 if any(mark in word for word in [arguments[at], *words[:line_at + 1], line])), "")
    if held:
        return line, (f"its -c line holds `{held}`, which {feeder} fills with a word it reads, so that word becomes "
                      "the line's code")
    fed = {i for i, word in enumerate(given) if any(mark in word for mark in replaces)}
    # every position past the words the guard sees may hold a read word: plain xargs adds them there, BSD's -J puts
    # them in place of its value, and a quoted `;` or `|` ends the guard's reading of the words early
    return line, runs_fed(line, fed, len(given), feeder)


RESERVED = {"do", "then", "else", "elif", "if", "while", "until", "!"}  # words that start the command after them


def substitutions(word: str) -> list[str]:
    """The text inside each `$(...)` a word holds, as a quoted one stays inside its word."""
    found, start = [], word.find("$(")
    while start >= 0:
        depth, at = 0, start + 1
        for at in range(start + 1, len(word)):
            depth += {"(": 1, ")": -1}.get(word[at], 0)
            if depth == 0:
                break
        found.append(word[start + 2:at])
        start = word.find("$(", at + 1)
    return found


def every_command(text: str, depth: int = 0) -> list[list[str]]:
    """A line's simple commands, with those inside each `$(...)` a word holds, however deep. Raises ValueError when
    the quoting can't be read, or the substitutions nest deeper than DEPTH."""
    if depth > DEPTH:
        raise ValueError("substitutions nest too deep")
    commands = []
    for words in simple_commands(tokens(text)):
        part: list[str] = []
        for word in words:  # a reserved word such as `do` starts the command after it, as in `for f do "$f"`
            if word in RESERVED:
                if part:
                    commands.append(part)
                part = []
            else:
                part.append(word)
        if part:
            commands.append(part)
    for words in list(commands):
        for word in words:
            for inner in substitutions(word):
                commands += every_command(inner, depth + 1)
    return commands


def runs_fed(line: str, fed: set[int], beyond: int | None, feeder: str) -> str:
    """Why a shell's -c line may run as code a word xargs gives it, or "": `fed` holds the positional parameters that
    hold such a word, and so does every position from `beyond` on, when that is set. A name bound from one, by an
    assignment, a for loop, or read, holds one too. It fails closed: the line may hand such a word only to a program
    that only prints it or changes folder (FED_READERS), never run it as a program, read a parameter by a made-up name, or move the
    positions (shift, set) while it reads one; and a line that holds a function, or arithmetic, a test, a backquote, a
    declaration or a non-plain `${...}` (FED_UNREAD), beside any such word, is refused, since the guard doesn't follow
    them."""
    try:
        commands = every_command(line)
    except ValueError:
        return "its -c line can't be read as commands"
    names: set[str] = set()

    def is_fed(parameter: str) -> bool:
        if parameter.isdigit():
            return int(parameter) in fed or (beyond is not None and int(parameter) >= beyond)
        if parameter in ("@", "*"):
            return bool(fed - {0}) or beyond is not None
        return parameter in names

    def feeds(word: str) -> bool:
        return any(is_fed(found) for found in PARAMETER.findall(word))

    if "${!" in line and any(PARAMETER.findall(line)):
        return "its -c line reads a parameter by a name made when it runs"
    grown = True
    while grown:
        grown = False
        for words in commands:
            program = run_program(words)
            program_name = PurePath(program[0]).name if program else ""
            bound: list[str] = []
            for word in words:
                found = ASSIGNED.match(word)
                if found and feeds(found[2]):
                    bound.append(found[1])
            if words[0] in ("for", "select") and len(words) > 1 and (
                    any(feeds(word) for word in words[2:]) or ("in" not in words[2:] and is_fed("@"))):
                bound.append(words[1])  # a loop with no `in` list walks "$@"
            if program_name in ("read", "mapfile", "readarray", "getopts") or (
                    program_name == "printf" and any(word.startswith("-v") for word in program[1:])):
                bound += [word for word in program[1:] if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", word)]
            moves = program_name == "shift" or (program_name == "set" and any(
                word == "--" or not word.startswith(("-", "+")) for word in program[1:]))
            if moves and (fed or beyond is not None):
                if beyond != 0:
                    beyond, grown = 0, True  # the positions move, so every one may hold a fed word
            for name in bound:
                if name not in names:
                    names.add(name)
                    grown = True
    if not fed and beyond is None and not names:
        return ""
    if ("`" in line or re.search(r"(?:^|[\s;&|(])(?:function\s+\w|\w[\w.-]*\s*\(\s*\))", line)) and any(
            is_fed(found) for found in PARAMETER.findall(line)):
        return f"its -c line holds a backquote or a function beside a word {feeder} gives it"
    own = {words[1] for words in commands if words[0] in ("for", "select") and len(words) > 1}
    for words in commands:
        own |= {found[1] for word in words if (found := ASSIGNED.match(word))}
        program = run_program(words)
        if program and PurePath(program[0]).name in ("read", "getopts"):
            own |= {word for word in program[1:] if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", word)}
    stray = sorted({p for p in PARAMETER.findall(line) if not p.isdigit() and p not in ("@", "*") and p not in own})
    if stray:  # such as $_, the last word of the command before, which may be a fed one
        return f"its -c line reads `${stray[0]}`, which it doesn't set itself, beside a word {feeder} gives it"
    if FED_UNREAD.search(line):
        return (f"its -c line holds arithmetic, a test, a backquote, a declaration or a `${{...}}` the guard doesn't "
                f"follow, beside a word {feeder} gives it")
    for words in commands:
        program = run_program(words)
        if not program:
            continue
        if feeds(program[0]):
            return f"its -c line runs `{program[0]}`, which holds a word {feeder} gives it, as a program"
        name = PurePath(program[0]).name
        if not any(feeds(word) for word in program[1:]):
            continue
        if name not in FED_READERS or (name == "printf" and (len(program) < 2 or feeds(program[1])
                                                               or program[1].startswith("-"))):
            return (f"its -c line hands a word {feeder} gives it to `{name}`, which the guard doesn't know to run "
                    "nothing: only echo, cd, and printf after a written-out format may get one")
    return ""


def scripts(command: str, cwd: str, depth: int = 0, probe: bool = False, variables: Variables | None = None,
            built: bool = False, wrote: bool = False) -> list[tuple[str, str, str]]:
    """(kind, script, what) for each script the line runs, through a shell's -c and eval too, that holds a push, a
    merge or a kill, or runs a script that does, and each the script guard refuses (kind script); script is "" when
    the reason names no file. A shell that reads its script on standard input is read from the regular files a `<`
    or a plain `cat` gives it, and refused when fed by anything else. A shell that xargs runs with a -c line written
    out on the line is read as a -c line is, unless a word it feeds can reach its code (fed_line). Each file is read from the folder its command
    runs in, which a plain cd names (shell_segments); a relative script in a folder the guard can't name is refused.
    A file named with variables is read where the variables the text binds say (script_variables, `variables`, the
    script's own when this text is a script's); one the guard can't resolve is refused. `built` and `wrote` say a
    command before this text, on the line that ran it, may build or write a program. With `probe`, it only says
    whether the line runs any script or shell line at all."""
    variables = variables if variables is not None else script_variables(command, None, cwd)
    if variables.settled:  # an own-folder idiom, such as DIR="$(cd "$(dirname "$0")" && pwd)", read in full already
        command = "\n".join(line for line in command.split("\n") if line.strip(" \t") not in variables.settled)
    try:
        line = tokens(command)
    except ValueError:
        return []
    found: list[tuple[str, str, str]] = []
    segments = shell_segments(line, cwd)
    for index, (words, given, before, here, _) in enumerate(segments):
        program = run_program(words)
        name = PurePath(program[0]).name if program else ""
        built_before = built or any(PurePath(run_program(earlier)[0]).name in BUILDERS
                                    for earlier, *_ in segments[:index] if run_program(earlier))
        wrote_before = wrote or any(segment[4] for segment in segments[:index])
        if is_shell(name) or name == "eval":
            inner = shell_lines(name, program[1:])
            if inner:
                if probe:
                    return [("script", "", NESTED)]
                if depth >= DEPTH:
                    found.append(("script", "", f"this line {NESTED}"))
                else:
                    found += [item for text in inner for item in scripts(
                        text, here or cwd, depth + 1, variables=inner_variables(variables, text), built=built_before,
                        wrote=wrote_before)]
                continue
        if name == "env":  # env_parts couldn't read env's options or its -S string
            found.append(("script", "", "`env` holds an option or a string the guard can't read, so it can't tell what "
                                        "env runs: run the command without env, or with plain options"))
            continue
        arguments = program[2:] if name in ("gh", "gh.exe") else program[1:]  # gh's first word names a subcommand
        named = next((word for word in arguments for part in word.split()[:1] if SHELL_WORD.fullmatch(part)), "")
        if not named and name in TEXT_RUNNERS:
            named = next((hit[0] for word in arguments if (hit := SHELL_IN_TEXT.search(word))), "")
        if named and not is_shell(name) and name not in INERT | SCRIPT_SOURCES and name != "eval":
            shell = PurePath(named.split()[0]).name
            fed = fed_line(name, arguments, arguments.index(named)) if name in FEEDERS and named in arguments \
                and PurePath(named).name in FED_SHELLS else None
            if fed is not None:  # xargs runs the shell with a -c line written out here: read that line
                text, why = fed
                if why:
                    found.append(("script", "", f"`{name}` runs the shell `{shell}`, and {why}: run it with each word "
                                                "as a positional parameter the line doesn't run, such as `sh -c "
                                                "'echo \"$1\"' _ {}`"))
                elif probe:
                    return [("script", "", NESTED)]
                elif depth >= DEPTH:
                    found.append(("script", "", f"this line {NESTED}"))
                else:
                    found += scripts(text, here or cwd, depth + 1, variables=inner_variables(variables, text),
                                     built=built_before, wrote=wrote_before)
                continue
            found.append(("script", "", f"`{name}` names the shell `{shell}` among its words, and the guard can't tell "
                                        f"whether it runs it: run the shell as a command of its own, such as "
                                        f"`{shell} <file>`"))
            continue
        script, read_by_shell = script_named(program)
        if script and probe:
            return [("script", "", NESTED)]
        files = [script] if script and script != "-" else []
        if script == "-":
            fed = fed_files(segments, index, given, before)
            if fed is None:
                found.append(("script", "", STDIN_REFUSAL))
                continue
            files = fed
        for file in files:
            path = expand(file, variables)
            if "$" in path:
                found.append(("script", file, "names its file with a variable the guard can't resolve: run it by a "
                                              "path written in full"))
                continue
            if not here and not Path(path).is_absolute():
                found.append(("script", file, "runs from a folder the guard can't name: this line changes folder in a "
                                              "way it can't follow. Run the script by its full path, or cd to a folder "
                                              "named in full first"))
                continue
            found += [(kind, file, what)
                      for kind, what in script_findings(path, here, depth, read_by_shell, built_before, wrote_before,
                                                        variables, sourced=name in SCRIPT_SOURCES)]
    return found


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
    each lead's merge mode and the person's yes in ask mode from, or "". Only `colony merges` at the person's own
    terminal writes them, and no reading of a line can tell every write of a file from a read, so a line that names one,
    even split by quotes, is refused, and the Read and Grep tools read them. A program that builds the name itself
    gets past it, as docs/safety.md says."""
    named = MERGE_STATE.search(command.replace('"', "").replace("'", ""))
    if not named:
        return ""
    holds = "each lead's merge mode" if named.group(1).lower() == "merges" else \
        "the person's yes to each pull request in ask mode"
    return (f"merge guard: refused, this line names {named.group(0)}, which holds {holds} for the merge guard, so "
            "only `colony merges` at the person's own terminal writes it, and no Bash line names it. Read it with the "
            "Read or Grep tool, or list the modes with `colony merges`.")


def merge_refusals(merged: list[str]) -> list[str]:
    """The merge guard's message for its reasons, MERGE_REFUSAL for a merge the person hasn't allowed."""
    return [MERGE_REFUSAL.format(reason="; ".join(dict.fromkeys(merged)))] if merged else []


def check(tool: str, tool_input: dict, cwd: str, command: str) -> int:
    """The checks of one call main read: 2 with the reasons on stderr when a guard refuses it, else 0."""
    if tool.startswith("mcp__"):
        merged = tool_merges(tool, tool_input, cwd)
        if merged:
            sys.stderr.write("\n".join(limit_line(merge_refusals(merged))) + "\n")
            return 2
        return 0
    rewrites: list[str] = []
    merged: list[str] = []
    killed: list[str] = []
    if "push" in command or re.search(r"(?<![\w.-])git(?![\w-])", command):
        rewrites, merged = pushes(command, cwd)
    if "merge" in command.lower() or re.search(r"(?<![\w.-])gh(?![\w-])", command):
        merged += gh_merges(command, cwd)
    lowered = command.lower()
    if any(word in lowered for word in ("kill", "fuser", "stop-process", "spps")):
        killed = kills(command)
    # A push, a merge or a kill moved into a script the line runs, which the guards' reading of the line can't see,
    # and a script the script guard can't check.
    scripted: list[str] = []
    for kind, script, what in scripts(command, cwd):
        reason = f"the {'program' if 'exist yet' in what else 'script'} {script} {what}" if script else what
        {"push": rewrites, "merge": merged, "kill": killed, "script": scripted}[kind].append(reason)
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
    if killed:
        refusals.append(KILL_REFUSAL.format(reason="; ".join(dict.fromkeys(killed))))
    if scripted:
        refusals.append(SCRIPT_REFUSAL.format(reason="; ".join(dict.fromkeys(scripted))))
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
