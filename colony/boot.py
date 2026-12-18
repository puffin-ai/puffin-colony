"""Starting a session with no onboarding: the startup routine, the project summary, the automatic handover, modes,
request intake, and the standing orders a lead passes its helpers (docs/boot.md).

- **The startup routine** (`colony boot`, and by itself when a lead opens: at the end of plain `colony` in a session,
  and from the SessionStart hook) loads the merged standing orders and the last handover, refreshes the project
  summary, reads the live leads on every computer, the open pull requests, the lead's cards, the plan and the pending
  decisions, and this computer's and the accounts' room. It prints a short briefing that names the active mode, and
  ends on one next step: resume the plan, or ask the person one question (briefing). The network parts run side by
  side under one deadline, and a part that isn't read in time says so.
- **The project summary** is built once from git, and refreshed from what changed since it was built: only the areas
  a change touched are read again. Each session also hears what changed since its own last start (summary, since).
- **The automatic handover** is a snapshot each session keeps after every turn (the Stop hook), saves in full before
  a compaction and when the session ends, and, for a lead, posts in the shape `colony handover` uses, so the next
  session, here or on another computer, reads it. What the person said stays on this computer.
- **Modes** are named bundles of profile settings and rules, switched on with one word, `colony mode <name>`: the
  package's own in modes/work/, the team's in .colony/modes/ (read from origin/<base>, like the team profile), and a
  person's own in <config home>/modes/. profile.load lays the active one between the personal profile and the session
  (mode_layer).
- **Request intake** (`colony plan`) turns one request into task groups, each with the folders it owns, its done-when
  results and its helpers, and starts them: an orchestrator opens one lead per group, which reports to it, and a lead
  gets one card per group. It shows the plan first only when the profile, the mode or the request asks. The plan
  keeps a record every card cut from it carries: the person's words as `Asked:`, checked against what they typed
  (asked.py), each question settled (`colony plan clarify`) and an approved stretch (`colony plan stretch`), and
  `plan start` prints the one-line confirmation the person hears. The prompt hook names the phrases that switch a
  part on or off, such as "just do it" or "push this further" (phrases).
- **Orders reach helpers**: a helper's first prompt carries its lead's standing orders for helpers and the approvals
  the person gave at their own terminal on that computer (helper_brief). The lead publishes its standing orders, as
  text alone, for helpers on other computers, which read them only from the lead's own person's comment
  (publish_orders, published_orders). No approval ever travels on the code host.

Python 3.11+ standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sys
import threading
import time
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from colony import cli, portable, profile, wait

DEADLINE = 12.0  # seconds the briefing's network parts get, together, so the SessionStart hook ends within its 20
# What a session runs for a part of the briefing that wasn't read: the briefing says so rather than wait for it.
NOT_READ = {"leads": f"; `{cli.NAME} who` reads them", "prs": "; `gh pr list` reads them",
            "cards": f"; `{cli.NAME} board` reads them"}
ASSEMBLY = 2.0  # seconds of the session start hook's budget kept for the briefing's local lines after its parts
STALE_HANDOVER = 7 * 24 * 3600  # an automatic handover older than a week is left out of the briefing
TAIL = 256 * 1024  # the bytes of a transcript's end the handover reads
SAID_KEPT, SAID_MAX, LAST_MAX = 3, 600, 1000  # the person's last messages a handover keeps, and their length
EXPIRED = (cli.ColonyError, OSError, ValueError, KeyError, TypeError)  # what a hook or a briefing part survives


def _git(root, *args: str) -> str | None:
    """One read-only git command's output in `root`, stripped, or None when it fails or, inside a hook's time budget
    (wait.budget), doesn't end within it."""
    import subprocess

    try:
        run = portable.run_within(["git", "-C", str(root), "-c", "core.quotePath=false", *args],
                                  wait.call_timeout(60, "git"), capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError, wait.OutOfTime):
        return None
    return run.stdout.strip() if run.returncode == 0 else None


def me() -> str:
    """This session's name, $COLONY_SESSION, lowercased: `lead`, or a helper's name."""
    return os.environ.get(cli.SESSION_ENV, "").lower()


def lead_of(config: dict, args=None) -> str:
    """The lead this session is or belongs to, by its claimed name, or `<person>-lead`; "" when nobody can say."""
    try:
        return wait.lead_name(config, args or argparse.Namespace(person=None))
    except cli.ColonyError:
        return ""


def state(config: dict, name: str) -> Path:
    """One of this module's files for the project on this computer, ~/.colony/<project>/<name>.json."""
    return wait.state_path(config["project"]["name"], name)


def ago(at: float, now: float | None = None) -> str:
    """How long ago a Unix time was, such as `3 h ago`."""
    return f"{cli.ago(max(0.0, (time.time() if now is None else now) - at))} ago"


def clean(text: str, limit: int) -> str:
    """A text on one line, cut to `limit` characters, with what looks like a secret left out."""
    text = " ".join(str(text or "").split())
    if profile.looks_secret(text):
        return "(left out: it looked like a secret)"
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


# Modes: named bundles of profile settings


MODES_DIR = "modes"  # <config home>/modes/<name>.toml for a person's own, .colony/modes/<name>.toml for the team's
BUILT_IN = ("modes", "work")  # the package's own: orchestrator, unattended, plan-first, speed
MODE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
OFF = ("off", "none", "normal")
NOT_IN_A_MODE = ("description", "mode", "person")  # a mode file's own text, and keys a mode never sets


@dataclass
class Mode:
    """One mode: its name, whose it is, what it is for, its profile data, and any problem reading it."""

    name: str
    where: str
    about: str = ""
    data: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)


def personal_mode_path(name: str) -> Path:
    return profile.config_home() / MODES_DIR / f"{name}.toml"


def team_mode_path(name: str) -> str:
    return f"{cli.DIR}/{MODES_DIR}/{name}.toml"


def has_ref(root: Path, ref: str) -> bool:
    return bool(ref) and _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") is not None


def team_mode_text(name: str, root: Path | None, base: str) -> tuple[str, str]:
    """The team's mode file and where it came from: the copy on origin/<base>, so it changes only through a merged
    pull request, else the working copy when there is no origin/<base>; ("", "") when there is none."""
    if root is None:
        return "", ""
    rel, ref = team_mode_path(name), f"origin/{base}" if base else ""
    if has_ref(root, ref):
        text = _git(root, "show", f"{ref}:{rel}")
        return (text, f"the team's, {rel} on {ref}") if text else ("", "")
    path = Path(root) / rel
    try:
        return path.read_text(encoding="utf-8"), f"the team's, {rel}"
    except OSError:
        return "", ""


def built_in_text(name: str) -> str:
    item = resources.files(__package__).joinpath(*BUILT_IN, f"{name}.toml")
    return item.read_text(encoding="utf-8") if item.is_file() else ""


def read_mode(name: str, text: str, where: str) -> Mode:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return Mode(name, where, problems=[f"the mode {name} ({where}) is not valid TOML ({e}), so it adds nothing"])
    about = data.get("description")
    return Mode(name, where, about.strip() if isinstance(about, str) else "", data)


def find_mode(name: str, root: Path | None = None, base: str = "") -> Mode | None:
    """The mode called `name`: the person's own first, then the team's, then the package's; None when none is."""
    if not MODE_NAME.fullmatch(name or ""):
        return None
    path = personal_mode_path(name)
    if path.is_file():
        try:
            return read_mode(name, path.read_text(encoding="utf-8"), f"yours, {profile.display(path)}")
        except OSError as e:
            return Mode(name, "yours", problems=[f"{profile.display(path)} could not be read ({e})"])
    text, where = team_mode_text(name, root, base)
    if text:
        return read_mode(name, text, where)
    text = built_in_text(name)
    return read_mode(name, text, "built in") if text else None


def mode_names(root: Path | None = None, base: str = "") -> list[str]:
    """Every mode's name: the person's own, the team's and the package's, sorted."""
    names = {p.stem for p in (profile.config_home() / MODES_DIR).glob("*.toml")}
    names |= {item.name[:-5] for item in resources.files(__package__).joinpath(*BUILT_IN).iterdir()
              if item.name.endswith(".toml")}
    if root is not None:
        names |= {p.stem for p in (Path(root) / cli.DIR / MODES_DIR).glob("*.toml")}
        ref = f"origin/{base}" if base else ""
        if has_ref(root, ref):
            listed = _git(root, "ls-tree", "--name-only", f"{ref}:{cli.DIR}/{MODES_DIR}") or ""
            names |= {line[:-5] for line in listed.splitlines() if line.endswith(".toml")}
    return sorted(name for name in names if MODE_NAME.fullmatch(name))


def mode_layer(name: str, root=None, base: str = "") -> profile.Layer:
    """The active mode's bundle as a profile Layer, which profile.load lays between the personal profile and the
    session. An unknown mode adds nothing, and says so as a warning."""
    root = Path(root) if root else None
    found = find_mode(name, root, base)
    if found is None:
        return profile.Layer("mode", f"mode {name}", problems=[
            f"the mode {name} is not defined, so it adds nothing: `{cli.NAME} mode` lists the modes"])
    data = {key: value for key, value in found.data.items() if key not in NOT_IN_A_MODE}
    layer = profile.layer_from(data, "mode", f"mode {name} ({found.where})")
    dropped = [key for key in ("mode", "person") if key in found.data]
    layer.problems = [*found.problems, *(f"the mode {name} sets {key}, which a mode never sets, so it is not used"
                                         for key in dropped), *layer.problems]
    return layer


def mode_profile(found: Mode) -> profile.Profile:
    """A mode's own orders, as a Profile, for `colony mode show`."""
    layer = profile.layer_from({k: v for k, v in found.data.items() if k not in NOT_IN_A_MODE}, "mode",
                               f"mode {found.name}")
    return profile.Profile(settings=profile.merge(None, [layer], {}), rules=layer.rules,
                           warnings=found.problems + layer.problems)


MODE_WORD = re.compile(r"^\s*(mode\s+)?([a-z0-9][a-z0-9-]{0,39})(\s+mode)?\s*[.!]?\s*$", re.I)
# The person's whole message saying they are away, such as "I'm going to sleep" or "away until 8:00", or back
AWAY_WORDS = re.compile(r"^\s*(i['’]?m\s+|i\s+am\s+)?(going\s+to\s+(sleep|bed)|off\s+to\s+(sleep|bed)|away|afk|"
                        r"signing\s+off|good\s*night)(\s+(until|till)\s+(\d{1,2}:\d{2}))?\s*[.!]*\s*$", re.I)
BACK_WORDS = re.compile(r"^\s*(i['’]?m\s+|i\s+am\s+)?back\s*[.!]*\s*$", re.I)
# Request intake's phrases (docs/boot.md#the-persons-words): each kind, its words, and the line the lead hears. One
# counts only as the person's whole message or as its whole first or last sentence or clause, with words such as
# "ok" or "please" around it, so "push this to main" or "I'll go deeper into the logs later" never match.
PHRASES = (
    ("skip", r"just (?:do|build) it|no (?:more )?questions|skip the questions",
     "The person said to just do it: ask no question on this request. Take your own pick on anything open, say it in "
     f"one line, and when it becomes a plan record that with `{cli.NAME} plan clarify --skipped`."),
    ("grill", r"grill me|interview me",
     f"The person asked to be grilled: run `{cli.NAME} playbook grill-me` and follow it before any card."),
    ("sharpen", r"go deeper|sharpen (?:this|it)|be ambitious|what would an expert do",
     f"The person asked to go deeper: run `{cli.NAME} playbook sharpen` and follow it on their request, then put "
     "what it finds in the plan's done-when results and a `Method:` line on each card."),
    ("reframe", r"reframe (?:this|it)|what(?:'s| is) this called",
     f"The person asked for the expert words: run `{cli.NAME} playbook reframe` and follow it on their request."),
    ("stretch", r"push (?:this|it) (?:further|harder)|be delusional|(?:10|100)x (?:this|it)",
     f"The person asked to push this further: run `{cli.NAME} playbook stretch` and follow it. Measure a baseline "
     f"first; `{cli.NAME} plan stretch` then shows the target with Colony's floors as a proposal, and records it "
     "only with the person's yes in their own words, given after you show them that proposal."),
    ("stop", r"stop pushing",
     "The person asked you to stop pushing: run and offer no stretch for the rest of this session."),
    ("always", r"always push my features further",
     f"Offer the person once to keep this as a standing order, and on a yes run `{cli.NAME} prefer add \"Offer to push "
     "each of my features further, from a measured baseline and with Colony's floors\"`."),
)
AROUND = r"(?:(?:ok(?:ay)?|yes|yeah|yep|sure|alright|so|and|then|now|please|pls)[\s,]+)*"
AFTER = r"(?:[\s,]+(?:please|pls|now|then|thanks|thx))*\s*[.!?]*\s*"
PHRASE_WORDS = [(kind, re.compile(rf"^\s*{AROUND}(?:{words}){AFTER}$", re.I), line) for kind, words, line in PHRASES]
CLAUSES = re.compile(r"(?<=[.!?;])\s+|\n+|,\s+|\s+[-–—]+\s+|:\s+")


def phrases(prompt: str) -> list[str]:
    """The kinds of request-intake phrase the person's message holds (PHRASES): the whole message, or its whole
    first or last sentence or clause, matches one. Plain matching, no model and no network, inside the hook's
    budget."""
    text = (prompt or "").replace("’", "'").strip()
    if not text or len(text) > 2000:
        return []
    parts = [part for part in CLAUSES.split(text) if part.strip()]
    tried = [text, *parts[:1], *parts[-1:]]
    return [kind for kind, pattern, _ in PHRASE_WORDS if any(pattern.match(part) for part in tried)]


def prompt_lines(config: dict, prompt: str) -> list[str]:
    """The prompt hook's part: when the person's whole message says they are away, such as `going to sleep`, or back,
    tell the lead to run `colony away` or `colony back`; when it holds a request-intake phrase (phrases), such as
    `just do it`, `go deeper` or `push this further`, the line for each, noted by its kind in the session ledger; when
    it is a mode's name, such as `speed` or `mode speed`, tell the lead to switch it on; `mode off` switches the mode
    off. It never raises."""
    if said := phrases(prompt):
        try:
            from colony import asked

            asked.note_phrases(config, said)
        except EXPIRED as e:
            print(f"{cli.NAME} hooks unread: the phrase was not noted: {e}", file=sys.stderr)
        return [line for kind, _, line in PHRASE_WORDS if kind in said]
    if away := AWAY_WORDS.match(prompt or ""):
        until = f" --until {away[7]}" if away[7] else ""
        return [f"The person says they are away: run `{cli.NAME} away{until}`, so no one asks them until they are "
                "back. It changes when Colony asks, never what you may do."]
    if BACK_WORDS.match(prompt or ""):
        return [f"The person is back: run `{cli.NAME} back`."]
    found = MODE_WORD.match(prompt or "")
    if not found:
        return []
    word, said = found[2].lower(), bool(found[1] or found[3])
    if word in OFF:
        return [f"The person turned the mode off: run `{cli.NAME} mode off`."] if said else []
    try:
        known = find_mode(word, profile.repo(), str(config.get("project", {}).get("base", "") or ""))
    except EXPIRED:
        return []
    if known is None:
        return []
    return [f"The person named the {word} mode: run `{cli.NAME} mode {word}`, which switches it on for this session, "
            "and follow the orders it prints."]


def mode_cmd(config: dict, args) -> int:
    """`colony mode [<name> | off | show <name> | define <name> …] [--personal]`: list the modes, switch one on for
    this session (or with --personal, for every session), switch it off, show one, or define your own."""
    words = [word for word in args.words]
    root, base = cli.repo_root(), str(config["project"].get("base", "") or "")
    if not words:
        return list_modes(config, root, base)
    first = words[0].lower()
    if first == "show":
        if len(words) != 2:
            raise cli.ColonyError(f"say which mode: `{cli.NAME} mode show <name>`")
        found = find_mode(words[1].lower(), root, base)
        if found is None:
            raise cli.ColonyError(f"no mode is called {words[1]!r}: `{cli.NAME} mode` lists them")
        print(f"The {found.name} mode ({found.where}): {found.about or 'no description'}")
        lines = profile.order_lines(mode_profile(found), "lead")
        print("\n".join(f"- {line}" for line in lines) or "- It sets nothing.")
        return 0
    if first == "define":
        return define_mode(args, words[1:], root)
    if len(words) != 1:
        raise cli.ColonyError(f"one word switches a mode on: `{cli.NAME} mode <name>`, or `{cli.NAME} mode off`")
    target = argparse.Namespace(team=False, session=not args.personal, person=args.person)
    if first in OFF:
        path, level, was = profile.change(target, lambda data, level: profile.drop_value(data, "mode"))
        print(f"The mode is {'off' if was else 'already off'}: {profile.written(path, level)}.")
    else:
        found = find_mode(first, root, base)
        if found is None:
            raise cli.ColonyError(f"no mode is called {first!r}: `{cli.NAME} mode` lists them, and `{cli.NAME} mode "
                                  f"define {first} --set <key>=<value>` makes it")
        try:
            path, level, _ = profile.change(target, lambda data, level: profile.set_value(data, "mode", found.name))
        except cli.ColonyError as e:
            if args.personal:
                raise
            raise cli.ColonyError(f"{e}; or switch it on for every session with --personal") from None
        print(f"The {found.name} mode is on ({found.where}): {profile.written(path, level)}.")
    merged = profile.load(config=config)
    print(profile.render(merged, "lead"))
    publish_quietly(config)
    return 0


def list_modes(config: dict, root: Path, base: str) -> int:
    active = profile.load(config=config)
    setting = active.settings.get("mode")
    print(f"Active mode: {setting.value} (from {setting.source})." if setting else "No mode is on.")
    for name in mode_names(root, base):
        found = find_mode(name, root, base)
        if found is not None:
            mark = " (on)" if setting and setting.value == name else ""
            print(f"- {name}{mark}, {found.where}: {found.about or 'no description'}")
    print(f"`{cli.NAME} mode <name>` switches one on for this session, `--personal` for every session, and "
          f"`{cli.NAME} mode off` switches it off. `{cli.NAME} mode show <name>` shows what it sets.")
    return 0


def define_mode(args, words: list[str], root: Path) -> int:
    """`colony mode define <name> [--set <key>=<value> …] [--rule "<rule>" …] [--about "<what it is for>"]
    [--team]`: write a mode of your own, or with --team the team's .colony/modes/<name>.toml for a pull request."""
    profile.refuse_helper()
    if len(words) != 1 or not MODE_NAME.fullmatch(words[0].lower()):
        raise cli.ColonyError(f"name the mode in one word of lowercase letters, digits and dashes: `{cli.NAME} mode "
                              "define <name> --set <key>=<value>`")
    name = words[0].lower()
    if name in OFF:
        raise cli.ColonyError(f"{name!r} switches the mode off, so it can't name a mode")
    data: dict = {}
    if args.about:
        if profile.looks_secret(args.about):
            raise cli.ColonyError("the description looks like it holds a secret, and a mode never holds one")
        data["description"] = " ".join(args.about.split())
    for pair in args.set or []:
        key_name, sep, text = pair.partition("=")
        key = profile.BY_NAME.get(key_name.strip())
        if not sep or key is None or key.name == "mode" or key.name.startswith("person."):
            raise cli.ColonyError(f"--set takes <key>=<value> with a profile key a mode may set, not {pair!r}: "
                                  f"`{cli.NAME} profile keys` lists them")
        if args.team and not key.team:
            raise cli.ColonyError(f"{key.name} is a person's own setting, which a team mode can't set")
        if key.name in profile.AUTHORITY:
            raise cli.ColonyError(f"{key.name} grants authority, which a mode never sets: set it in a profile, "
                                  f"with `{cli.NAME} profile set`")
        profile.set_value(data, key.name, profile.parse_value(key, text))
    today = datetime.now(timezone.utc).date().isoformat()
    for rule in args.rule or []:
        text = " ".join(rule.split())
        if found := profile.looks_secret(text):
            raise cli.ColonyError(f"the rule holds what looks like {found}, and a mode never holds a secret")
        profile.add_rule(data.setdefault("rules", []), text, today)
    if not any(key != "description" for key in data):
        raise cli.ColonyError("a mode sets something: give it --set <key>=<value> or --rule \"<rule>\"")
    if args.team:
        path = root / team_mode_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(profile.dumps(data, f"{cli.DISPLAY}: the team's {name} mode, switched on with `{cli.NAME} "
                                            f"mode {name}`. It changes through a reviewed pull request."),
                        encoding="utf-8", newline="\n")
        print(f"wrote {team_mode_path(name)}: commit it on a branch and open a pull request. The team's modes take "
              "effect when it merges.")
        return 0
    path = personal_mode_path(name)
    profile.write_profile(path, data, "mode")
    print(f"wrote {profile.display(path)}: `{cli.NAME} mode {name}` switches it on.")
    return 0


# The project summary


SUMMARY_VERSION = 1
SUMMARY_AREAS = 12  # the most areas the summary names
LANGUAGES = {".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript",
             ".mjs": "JavaScript", ".cjs": "JavaScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
             ".swift": "Swift", ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C", ".h": "C", ".cpp": "C++",
             ".cc": "C++", ".m": "Objective-C", ".sql": "SQL", ".css": "CSS", ".scss": "CSS", ".html": "HTML",
             ".vue": "Vue", ".svelte": "Svelte", ".sh": "Shell", ".md": "Markdown", ".mdx": "Markdown",
             ".tf": "Terraform", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".scala": "Scala",
             ".lua": "Lua", ".r": "R", ".toml": "TOML", ".yaml": "YAML", ".yml": "YAML", ".json": "JSON"}
NOT_CODE = ("Markdown", "TOML", "YAML", "JSON")  # an area's code languages come before these
ABOUT_FILES = ("README.md", "AGENTS.md", "CLAUDE.md", "readme.md")


def area(path: str) -> str:
    from colony import cycle

    return cycle.area(path)


def first_words(text: str, limit: int) -> str:
    """The first paragraph of prose in a Markdown text, on one line and cut to `limit`: no front matter, heading,
    badge, list, table, quote, code or HTML."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text or "", flags=re.S)
    paragraph, fenced = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        if not line or line.startswith(("#", "|", "<", "!", "[!", ">", "@", "-", "*", "+")) or line[0].isdigit() \
                and re.match(r"\d+[.)]\s", line):
            if paragraph:
                break
            continue
        paragraph.append(line)
    words = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", " ".join(paragraph))
    words = re.sub(r"[*_`]", "", words)
    return clean(words, limit)


def describe(root: Path, ref: str, folder: str) -> str:
    """What a folder is for: the first paragraph of its README, AGENTS.md or CLAUDE.md, at `ref`."""
    for name in ABOUT_FILES:
        path = f"{folder}/{name}" if folder not in ("", ".") else name
        text = _git(root, "show", f"{ref}:{path}")
        if text:
            about = first_words(text, 160)
            if about:
                return about
    return ""


def summary_ref(root: Path, config: dict) -> str:
    """What the summary reads: origin/<base>, the merged work, when it exists, else HEAD."""
    base = str(config["project"].get("base", "") or "")
    return f"origin/{base}" if has_ref(root, f"origin/{base}" if base else "") else "HEAD"


def build_summary(root: Path, config: dict, ref: str, head: str, old: dict | None = None,
                  touched: set[str] | None = None) -> dict:
    """The summary of the repo at `ref`: what it is, its areas with their files, languages and purpose, and its
    checks. With `old` and `touched`, an area no change touched keeps the purpose read before."""
    files = [path for path in (_git(root, "ls-tree", "-r", "--name-only", ref) or "").splitlines() if path]
    counts, languages = Counter(), {}
    for path in files:
        name = area(path)
        counts[name] += 1
        language = LANGUAGES.get(Path(path).suffix.lower())
        if language:
            languages.setdefault(name, Counter())[language] += 1
    before = {item["name"]: item.get("about", "") for item in (old or {}).get("areas", []) if isinstance(item, dict)}
    areas = []
    for name, count in counts.most_common():
        if name == ".":
            continue
        reuse = old is not None and touched is not None and name in before and name not in touched
        about = before[name] if reuse else describe(root, ref, name)
        counted = (languages.get(name) or Counter()).most_common()
        top = [language for language, _ in sorted(counted, key=lambda pair: (pair[0] in NOT_CODE, -pair[1]))][:2]
        areas.append({"name": name, "files": count, "languages": top, "about": about})
    reuse_top = old is not None and touched is not None and "." not in touched and old.get("about")
    return {"version": SUMMARY_VERSION, "project": config["project"].get("name", ""), "ref": ref, "head": head,
            "built": (old or {}).get("built") if old else time.time(), "refreshed": time.time(),
            "files": len(files), "about": old["about"] if reuse_top else describe(root, ref, "."),
            "areas": areas, "checks": str(config["project"].get("checks", "") or ""),
            "fast_check": str(config["project"].get("fast_check", "") or "")}


def summary(config: dict, root: Path | None = None, rebuild: bool = False) -> dict:
    """The project summary, built once and refreshed from what changed since: the same commit reuses it whole, and a
    newer one reads again only the areas its changes touched. It lives in ~/.colony/<project>/summary.json."""
    root = Path(root) if root else cli.repo_root()
    ref = summary_ref(root, config)
    head = _git(root, "rev-parse", ref) or ""
    path = state(config, "summary")
    old = wait.read_json(path, None)
    old = old if isinstance(old, dict) and old.get("version") == SUMMARY_VERSION else None
    if old and not rebuild and old.get("head") == head and old.get("ref") == ref:
        return old
    touched = None
    if old and not rebuild and old.get("head"):
        changed = _git(root, "diff", "--name-only", old["head"], head)
        touched = {area(line) for line in changed.splitlines() if line} if changed is not None else None
    made = build_summary(root, config, ref, head, old if touched is not None else None, touched)
    wait.write_json(path, made)
    return made


def since(config: dict, root: Path, name: str, head: str, note: bool = True) -> dict | None:
    """What changed on the summary's branch since session `name` last started here: its commits, their areas and
    the newest subjects, or None when nothing did or it never started. `note` records this start."""
    path = state(config, f"{name}-seen")
    seen = wait.read_json(path, {})
    seen = seen if isinstance(seen, dict) else {}
    if note and head:
        wait.write_json(path, {"head": head, "at": time.time()})
    old = seen.get("head")
    if not old or not head or old == head:
        return None
    count = _git(root, "rev-list", "--count", f"{old}..{head}")
    if count is None:
        return None
    subjects = (_git(root, "log", "--format=%s", "-n", "3", f"{old}..{head}") or "").splitlines()
    names = (_git(root, "diff", "--name-only", old, head) or "").splitlines()
    return {"from": old[:9], "to": head[:9], "commits": int(count or 0), "subjects": subjects,
            "areas": sorted({area(line) for line in names if line} - {"."}), "at": seen.get("at")}


def summary_lines(made: dict, change: dict | None = None, short: bool = False) -> list[str]:
    """The summary as a few lines: what the project is, its areas, and what changed since this session last
    started."""
    head = f"Project {made.get('project') or 'here'}"
    head += f": {made['about']}" if made.get("about") else ""
    lines = [f"{head.rstrip('.')}. {made.get('files', 0)} files on {made.get('ref', 'HEAD')}."]
    areas = made.get("areas", [])[:6 if short else SUMMARY_AREAS]
    if areas:
        parts = []
        for item in areas:
            what = ", ".join([f"{item['files']} files", *item.get("languages", [])])
            parts.append(f"{item['name']} ({what}" + (f"; {clean(item['about'], 90)})" if item.get("about") and
                                                       not short else ")"))
        more = len(made.get("areas", [])) - len(areas)
        lines.append("Areas: " + "; ".join(parts) + (f"; and {more} more." if more > 0 else "."))
    checks = made.get("fast_check") or made.get("checks")
    if checks and not short:
        lines.append(f"Checks: {checks}.")
    if change and change.get("commits"):
        when = f", {ago(change['at'])}" if isinstance(change.get("at"), (int, float)) else ""
        newest = "; ".join(f'"{clean(s, 70)}"' for s in change.get("subjects", [])[:3])
        lines.append(f"Since this session last started{when} ({change['from']}..{change['to']}): "
                     f"{change['commits']} commit{'s' if change['commits'] != 1 else ''}"
                     + (f" in {', '.join(change['areas'][:6])}" if change.get("areas") else "")
                     + (f"; the newest: {newest}." if newest else "."))
    return lines


def summary_cmd(config: dict, args) -> int:
    """`colony summary [--rebuild] [--json]`: the project summary, refreshed from what changed since it was built."""
    root = cli.repo_root()
    made = summary(config, root, rebuild=args.rebuild)
    if args.json:
        print(json.dumps(made, ensure_ascii=False))
        return 0
    print("\n".join(summary_lines(made, since(config, root, wait.state_name(me() or cli.LEAD), made["head"],
                                                  note=False))))
    return 0


# The automatic handover


def handover_path(config: dict, name: str) -> Path:
    return state(config, f"{name}-handover")


def read_transcript(path) -> tuple[list[str], str]:
    """The person's last messages and the session's last words in a Claude Code transcript, read from its end. A
    tool's result, a command's wrapper and a hook's note are no message of the person's."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TAIL))
            data = handle.read()
    except (OSError, TypeError):
        return [], ""
    lines = data.split(b"\n")
    if size > TAIL:
        lines = lines[1:]  # the first may be cut
    said, last = [], ""
    for raw in lines:
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        content = (record.get("message") or {}).get("content") if isinstance(record.get("message"), dict) else None
        if record.get("type") == "user" and not record.get("isMeta") and not record.get("toolUseResult"):
            if isinstance(content, list):
                content = " ".join(block.get("text", "") for block in content
                                   if isinstance(block, dict) and block.get("type") == "text")
            text = str(content or "").strip()
            if text and not text.startswith(("<", "Caveat:", "[Request interrupted")):
                said.append(text)
        elif record.get("type") == "assistant" and isinstance(content, list):
            texts = [block.get("text", "") for block in content if isinstance(block, dict) and
                     block.get("type") == "text" and block.get("text", "").strip()]
            if texts:
                last = " ".join(texts)
    return [clean(text, SAID_MAX) for text in said[-SAID_KEPT:]], clean(last, LAST_MAX) if last else ""


def snapshot(config: dict, name: str, event: str, payload: dict) -> dict:
    """This session's handover as it stands: the person's last messages and its own last words from the transcript,
    the plan, the pending decisions and those taken alone, its branch and uncommitted files, and the next step."""
    from colony import decisions, presence

    old = wait.read_json(handover_path(config, name), {})
    old = old if isinstance(old, dict) else {}
    said, last = read_transcript(payload.get("transcript_path"))
    root = Path(payload.get("cwd") or ".")
    branch = _git(root, "branch", "--show-current") or ""
    dirty = len([line for line in (_git(root, "status", "--porcelain") or "").splitlines() if line.strip()])
    lead = lead_of(config) if me() == cli.LEAD else ""
    held = read_plan(config, lead) if lead else None
    snap = {"who": lead or name, "session": me(), "event": event, "at": time.time(), "computer": presence.computer(),
            "said": said or old.get("said", []), "last": last or old.get("last", ""),
            "plan": plan_lines(held) if held else [], "pending": decisions.pending_lines(config) if lead else [],
            "decided": decisions.recent_lines(config, lead) if lead else [], "branch": branch, "dirty": dirty,
            "next": next_step(held, said or old.get("said", [])), "posted": old.get("posted", "")}
    return snap


def next_step(held: dict | None, said: list[str]) -> str:
    """The step to carry on with: the plan's first task group not done, else the person's last request."""
    if held:
        group = next((g for g in held.get("groups", []) if not g.get("done_at")), None)
        if group:
            state_word = "started" if group.get("started") else "not started"
            return (f"task group {group['name']} of the plan ({state_word}; done when: "
                    f"{'; '.join(group.get('done', []))})")
    return f"the person's last request: \"{said[-1]}\"" if said else ""


def save_snapshot(config: dict, name: str, snap: dict) -> None:
    path = handover_path(config, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        json.dump(snap, handle, ensure_ascii=False)
    os.replace(part, path)


def handover_body(config: dict, snap: dict) -> str:
    """The posted handover, in the shape `colony handover` writes, so `colony handover --read` finds it: who, when,
    the decisions, the open questions and the next step. What the person said stays on this computer."""
    from colony import board, cycle

    decisions = "; ".join(snap.get("decided", [])[-5:]) or "none"
    pending = "; ".join(snap.get("pending", [])[:5]) or "none"
    step = snap.get("next", "")
    step = step if step.startswith("task group") else f"carry on from the automatic handover on {snap['computer']}"
    body = cycle.handover_text(snap["who"], clean(decisions, 900), clean(pending, 900), clean(step, 400),
                               board.utcnow())
    return f"{body}\n<!-- {cli.NAME}-handover automatic, {snap['event']} -->"


def post_handover(config: dict, snap: dict) -> str:
    """Post a lead's automatic handover when it says something new, through the outbox when GitHub can't take it
    now. Returns what was posted, "" for nothing."""
    from colony import guards, transport

    if not (snap.get("plan") or snap.get("pending") or snap.get("decided")):
        return ""
    key = hashlib.sha256(json.dumps([snap.get("decided"), snap.get("pending"), snap.get("next")]).encode()).hexdigest()
    if key == snap.get("posted"):
        return ""
    body = handover_body(config, snap)
    try:
        transport.send(config, cli.LEAD, body)
    except (wait.GhError, *guards.POST_FAILURES):
        guards.keep_in_outbox(config, cli.LEAD, body)
    snap["posted"] = key
    return body


def handover_lines(snap: dict, full: bool = True) -> list[str]:
    """A saved handover as lines for the next session."""
    when = datetime.fromtimestamp(snap.get("at", 0), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    why = {"compact": "before a compaction", "end": "when the session ended", "turn": "after its last turn"}
    lines = [f"Last handover ({when}, {ago(snap.get('at', 0))}, saved {why.get(snap.get('event'), 'by itself')} on "
             f"{snap.get('computer', 'this computer')}):"]
    if snap.get("next"):
        lines.append(f"- Next: {snap['next']}")
    for line in snap.get("plan", [])[:6 if full else 3]:
        lines.append(f"- Plan: {line}")
    if snap.get("pending"):
        lines.append(f"- Waiting on the person: {'; '.join(snap['pending'][:4])}")
    if snap.get("decided") and full:
        lines.append(f"- Decided alone: {'; '.join(snap['decided'][-4:])}")
    if full:
        for text in snap.get("said", []):
            lines.append(f"- The person said: \"{text}\"")
        if snap.get("last"):
            lines.append(f"- Your last words: {snap['last']}")
    if snap.get("branch"):
        lines.append(f"- Branch {snap['branch']}, {snap.get('dirty', 0)} uncommitted files.")
    return lines


def last_handover(config: dict, name: str) -> dict | None:
    held = wait.read_json(handover_path(config, name), None)
    if not isinstance(held, dict) or time.time() - float(held.get("at") or 0) > STALE_HANDOVER:
        return None
    return held


def team_comments(config: dict, number: int) -> list[dict]:
    """The comments on issue `number` that the team wrote, oldest first: by one of [people] logins, or, with none set,
    by someone GitHub says has access to the repo, as status comments are read (presence.by_team). An outsider's
    comment on a public repo never reaches a session's prompt this way. They come from the waits' shared copy when it
    holds them (presence.issue_comments), so the briefing seldom asks GitHub for them."""
    from colony import presence

    logins = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    comments = presence.issue_comments(config["project"]["repo"], number)
    return [comment for comment in comments if isinstance(comment, dict) and presence.by_team(comment, logins)]


def posted_handover(config: dict, lead: str) -> str:
    """This lead's last handover the team posted on the coordination issue, as `colony handover --read` finds it."""
    if wait.hack(config):
        return ""
    number = wait.coordination_issue(config["project"]["repo"], config["project"]["name"])
    mine = [c.get("body", "") for c in team_comments(config, number)
            if str(c.get("body", "")).startswith(f"handover from {lead},")]
    return mine[-1] if mine else ""


# Request intake: the plan


ASKS_FOR_PLAN = re.compile(r"\b(plan first|show (me )?(the |your )?plan|before you start|wait for my (yes|ok|go)|"
                           r"run it by me|check with me first)\b", re.I)


def done_leads(config: dict) -> frozenset[str]:
    """The leads of the task groups marked done in every plan on this computer: their folders count no more, though
    a status comment of theirs may still name them until it is next edited or goes stale."""
    folder = wait.state_path(config["project"]["name"], "plan-x").parent
    found = set()
    for path in sorted(folder.glob("plan-*.json")) if folder.is_dir() else []:
        held = wait.read_json(path, None)
        groups = held.get("groups") if isinstance(held, dict) else None
        for group in groups if isinstance(groups, list) else []:
            if isinstance(group, dict) and group.get("done_at") and group.get("lead"):
                found.add(str(group["lead"]).lower())
    return frozenset(found)


def plan_path(config: dict, lead: str) -> Path:
    return state(config, f"plan-{lead}")


def read_plan(config: dict, lead: str) -> dict | None:
    held = wait.read_json(plan_path(config, lead), None)
    return held if isinstance(held, dict) and isinstance(held.get("groups"), list) else None


def write_plan(config: dict, lead: str, held: dict) -> None:
    wait.write_json(plan_path(config, lead), held)


def plan_lines(held: dict) -> list[str]:
    """Each task group of a plan in one line: its name, lead, folders, done-when results and where it stands, a group
    queued for room with its place in the plan's queue."""
    lines, queue = [], [g["name"] for g in queued_groups(held)]
    for group in held.get("groups", []):
        where = "done" if group.get("done_at") else "started" if group.get("started") else "not started"
        if group["name"] in queue:
            where = f"queued for room, place {queue.index(group['name']) + 1} of {len(queue)}"
        if group.get("draft") and not group.get("approved"):
            where += ", the draft waits for the person's yes"
        owner = (f", lead {group['lead']}" if group.get("lead") else f", build {group['build']}" if group.get("build")
                 else ", a talk" if group.get("talk") else "")
        lines.append(f"{group['name']} ({where}{owner}): folders {', '.join(group['folders'])}; done when "
                     f"{'; '.join(group['done'])}")
    return lines


def shows_first(merged: profile.Profile, request: str, asked: bool = False) -> str:
    """Why the plan is shown before it starts, or "" when it starts at once: the request asks, or the profile or the
    mode says so."""
    if asked or ASKS_FOR_PLAN.search(request or ""):
        return "the request asks to see the plan first"
    setting = merged.settings.get("intake.plan")
    if setting and setting.value == "show":
        return f"intake.plan is show (from {setting.source})"
    return ""


def plan_cmd(config: dict, args) -> int:
    """`colony plan …`: request intake (see the module's docstring)."""
    action = args.action or "show"
    lead = lead_of(config, args)
    if not lead:
        raise cli.ColonyError(f"say whose plan this is: run it as a lead, or with --person")
    if action != "show":
        if me() and me() != cli.LEAD:
            raise cli.ColonyError(f"{me()} is a helper: only a lead makes and starts a plan")
    return {"new": plan_new, "group": plan_group, "show": plan_show, "start": plan_start, "done": plan_done,
            "approve": plan_approve, "move": plan_move, "clarify": plan_clarify,
            "stretch": plan_stretch}[action](config, args, lead)


def plan_new(config: dict, args, lead: str) -> int:
    request = " ".join(args.request.split())
    if not request:
        raise cli.ColonyError("say the request, in quotes")
    held = read_plan(config, lead)
    if held and not args.replace and any(not g.get("done_at") for g in held["groups"]):
        raise cli.ColonyError(f"{lead} has a plan with task groups not done yet: `{cli.NAME} plan` shows it, and "
                              f"--replace starts a new one")
    merged = profile.load(config=config)
    # A session `colony orchestrator` made orchestrates, whatever team.shape says.
    shape = cli.ORCHESTRATOR if cli.orchestrator_named(lead) else merged.value("team.shape", "lead")
    why = shows_first(merged, request, args.show_first)
    try:
        person = cli.person_of(config, args)
    except cli.ColonyError:
        person = ""
    from colony import asked

    words = asked.check(config, request)
    held = {"request": args.request.strip(), "lead": lead, "person": person, "shape": shape, "show_first": why,
            "created": time.time(), "approved": None, "groups": [],
            "asked": {"words": words.words, "status": words.status, "at": words.at}}
    if "skip" in words.phrases:  # the message said "just do it": no question on this request
        held["clarified"] = [{"skipped": True, "at": time.time()}]
    write_plan(config, lead, held)
    most, helpers = merged.value("team.max_leads", 3), merged.value("team.helpers_per_lead", 4)
    print(f"Plan for \"{held['request']}\", kept word for word.")
    print(f"{words.line()}: {words.said()}.")
    if held.get("clarified"):
        print("The person said to just do it: recorded `Clarified: skipped by the person`, so ask no question.")
    if shape == "orchestrator":
        print(f"Team shape: orchestrator. Split it into task groups, each with its own lead that runs at most "
              f"{helpers} helpers and reports to you; at most {most} leads run at once, and later groups start as "
              "earlier ones finish.")
    else:
        print(f"Team shape: lead. Split it into task groups, one card each, built by your helpers, at most {helpers} "
              "at once.")
    print("Give each group a short name, the folders it owns (no two groups share one), and up to 3 done-when "
          f"results: `{cli.NAME} plan group <name> --folders <folder>/ … --done \"<result>\" … [--helpers <n>] "
          "[--draft]`. --draft drafts it first, and builds it only after the person's yes on the draft.")
    if why:
        print(f"Then show the plan to the person ({why}): `{cli.NAME} plan show`, and start it on their yes with "
              f"`{cli.NAME} plan start --approved \"<their words, exactly>\"`.")
    else:
        print(f"Then start it at once with `{cli.NAME} plan start`, which posts the plan for the record; the person "
              "is not asked first.")
    return 0


def plan_group(config: dict, args, lead: str) -> int:
    from colony import presence

    held = read_plan(config, lead)
    if held is None:
        raise cli.ColonyError(f"no plan yet: `{cli.NAME} plan new \"<the request>\"` starts one")
    name = args.name.lower()
    if not presence.STREAM.fullmatch(name):
        raise cli.ColonyError(f"{args.name!r} is not a group name: lowercase letters, digits and dashes, such as web")
    folders = list(dict.fromkeys(presence.folder(f) for f in args.folders or []))
    done = [" ".join(text.split()) for text in args.done or [] if text.strip()]
    if not folders:
        raise cli.ColonyError("a task group owns its folders: give --folders <folder>/ …")
    if not done or len(done) > 3:
        raise cli.ColonyError("a task group has 1 to 3 done-when results: give each with --done \"<result>\"")
    merged = profile.load(config=config)
    most = merged.value("team.helpers_per_lead", 4)
    helpers = args.helpers if args.helpers is not None else min(2, most)
    if not 1 <= helpers <= most:
        raise cli.ColonyError(f"a group runs 1 to {most} helpers (team.helpers_per_lead)")
    others = [g for g in held["groups"] if g["name"] != name and not g.get("done_at")]  # a done group holds nothing
    clash = [f"{mine} overlaps {theirs} of {g['name']}" for g in others for mine in folders for theirs in g["folders"]
             if presence.overlaps(mine, theirs)]
    if clash:
        raise cli.ColonyError(f"two groups never share a folder: {'; '.join(clash)}")
    group = {"name": name, "folders": folders, "done": done, "helpers": helpers, "draft": args.draft,
             **({"talk": True} if getattr(args, "talk", False) else {})}
    names = [g["name"] for g in held["groups"]]
    if name in names:  # a group changed keeps its place, and where it stands
        old = held["groups"][names.index(name)]
        held["groups"][names.index(name)] = {**{k: v for k, v in old.items() if k in KEPT}, **group}
    else:
        held["groups"].append(group)
    write_plan(config, lead, held)
    from colony import build

    how = ("a talk with the person first" if group.get("talk") else f"built with `{cli.NAME} build --group {name}`"
           if build.entry_line(config) else f"{helpers} helpers")
    print(f"Task group {name}: folders {', '.join(folders)}; done when {'; '.join(done)}; {how}"
          + ("; drafted first" if args.draft else "") + ".")
    return 0


KEPT = ("started", "lead", "done_at", "approved")  # what a changed group keeps of where it stood


def plan_show(config: dict, args, lead: str) -> int:
    held = read_plan(config, args.of or lead)
    if held is None:
        print(f"No plan for {args.of or lead}. `{cli.NAME} plan new \"<the request>\"` starts one.")
        return 0
    if getattr(args, "json", False):
        print(json.dumps(held, ensure_ascii=False))
        return 0
    groups = [g for g in held["groups"] if not args.group or g["name"] == args.group]
    print(f"Plan of {held['lead']} for \"{held['request']}\" ({held['shape']}):")
    void = stretch_void(config, held)
    for line in record_lines({k: v for k, v in held.items() if not (void and k == "stretched")}):
        print(f"  {line}")
    if void:
        print(f"  Stretch void, carried by no card: {void}")
    for line in plan_lines({"groups": groups}):
        print(f"- {line}")
    if not held["groups"]:
        print(f"- no task group yet: `{cli.NAME} plan group <name> --folders … --done …`")
    if held.get("approved"):
        print(f"The person's yes: \"{held['approved']['words']}\".")
    elif held.get("show_first"):
        print(f"It starts after the person's yes ({held['show_first']}).")
    return 0


def clarified_line(item: dict) -> str:
    """One `Clarified:` line of a plan's record, spec-kit's question and answer shape."""
    if item.get("skipped"):
        return "Clarified: skipped by the person"
    how = ("default, not asked" if item.get("default")
           else f"asked {time.strftime('%H:%M', time.localtime(item.get('at') or 0))}")
    return f"Clarified: {item['question']} → {item['answer']} ({how})"


def stretched_line(item: dict) -> str:
    """A plan's `Stretched:` line: the target, its baseline, its floors and the person's yes, with its decision."""
    from colony import asked

    how = "approved, unverified" if item.get("status") == asked.TRUST else "approved"
    return (f"Stretched: {item['target']}; baseline {item['baseline']}; floors: {'; '.join(item['floors'])}; proof: "
            f"{item['proof']} ({how} in {item.get('decision', '?')}: \"{item['approved']}\")")


def record_lines(held: dict) -> list[str]:
    """A plan's record of the request, which every card cut from it carries: the person's words (`Asked:`), each
    question settled (`Clarified:`) and the approved stretch (`Stretched:`). A plan from before them has none."""
    from colony import asked

    lines = []
    if held.get("asked"):
        mine = held["asked"]
        lines.append(asked.Asked(mine["words"], mine.get("status", asked.LEADS), mine.get("at")).line())
    lines += [clarified_line(item) for item in held.get("clarified") or [] if isinstance(item, dict)]
    if held.get("stretched"):
        lines.append(stretched_line(held["stretched"]))
    return lines


CONFIRM_WORDS = 40  # the most words the confirmation line has


def confirmation(held: dict) -> str:
    """The one line the person hears when the plan starts, in their terms: their words in quotes, what was added to
    them, the groups and the first done-when result, and how to undo it. Under CONFIRM_WORDS words: the later parts
    go first, then the quote is cut."""
    from colony import asked

    mine = held.get("asked") or {}
    words, status = mine.get("words") or held["request"], mine.get("status")
    note = {asked.TRUST: " (unverified: Colony keeps no copy of what you type)",
            asked.LEADS: " (in my words, not yours)"}.get(status, "")
    parts = [item["answer"] for item in held.get("clarified") or [] if isinstance(item, dict) and item.get("answer")]
    if held.get("stretched"):
        parts.append(f"{held['stretched']['target']}, with the checks and your budget as floors")
    groups = [g for g in held["groups"] if not g.get("done_at")]
    parts.append(f"{len(groups)} group{'s' if len(groups) != 1 else ''}")
    if groups and groups[0].get("done"):
        parts.append(f"done when {groups[0]['done'][0]}")
    quote = words.split()

    def line() -> str:
        cut = " ".join(quote) + ("..." if len(quote) < len(words.split()) else "")
        return f"Got it: \"{cut}\"{note} — {', '.join(parts)}. Say no to change it."

    while len(line().split()) > CONFIRM_WORDS and len(parts) > 1:
        parts.pop()
    while len(line().split()) > CONFIRM_WORDS and len(quote) > 4:
        quote = quote[:-1]
    return line()


def floors(config: dict) -> list[str]:
    """What a stretch must not break, filled from what Colony already enforces: the fast and full checks, the Journey
    evidence when the repo has a map, the bug cards' reproductions, the person's budget and their authority settings."""
    from colony import journeys

    project, merged = config.get("project") or {}, profile.load(config=config)
    fast, full = project.get("fast_check"), project.get("checks")
    found = [f"the fast check passes (`{fast}`)"] if fast and fast != full else []
    found += [f"the full check passes (`{full}`)"] if full else []
    try:
        if (cli.repo_root() / journeys.read_settings(config).dir).is_dir():
            found.append(f"every Journey step the change touches keeps its evidence (`{cli.NAME} journeys`)")
    except (cli.ColonyError, OSError, ValueError, KeyError, TypeError):
        pass
    found.append(f"`{cli.NAME} check reproduce` still says `reproduced and fixed` on every bug card it touches")
    budget = merged.value("budgets.dollars_per_day", 0)
    found.append(f"spend stays within ${budget:g} a day without the person's yes" if budget
                 else "no paid spend without the person's yes")
    found.append(f"merge, spend, release and scope settings unchanged (merge.policy "
                 f"{merged.value('merge.policy', 'pr')})")
    return found


def plan_clarify(config: dict, args, lead: str) -> int:
    held = read_plan(config, lead)
    if held is None:
        raise cli.ColonyError(f"no plan yet: `{cli.NAME} plan new \"<the request>\"` starts one")
    question, answer = " ".join((args.question or "").split()), " ".join((args.answer or "").split())
    if args.skipped:
        item = {"skipped": True, "at": time.time()}
    elif question and answer:
        item = {"question": question, "answer": answer, "default": args.default, "at": time.time()}
    else:
        raise cli.ColonyError(f"give the question and the answer: `{cli.NAME} plan clarify \"<question>\" "
                              "\"<answer>\"`, with --default when you took your own pick, or --skipped when the person "
                              "said to just do it")
    held.setdefault("clarified", []).append(item)
    write_plan(config, lead, held)
    print(f"Recorded: {clarified_line(item)}. Every card cut from the plan carries it.")
    return 0


def stretch_terms(config: dict, held: dict, item: dict) -> dict:
    """What a stretch approval is an approval of: the person, the lead, the plan (its request and when it was made),
    the baseline, the target, the floors (Colony's, which carry the budget and the authority settings, and the lead's)
    and the proof. A change to any of them voids it (stretch_void)."""
    return {"person": held.get("person") or "", "lead": held.get("lead") or "", "plan": held.get("created"),
            "request": held["request"], "baseline": item["baseline"], "target": item["target"],
            "floors": list(item["floors"]), "proof": item["proof"]}


def stretch_key(terms: dict) -> str:
    """A short fingerprint of a stretch's terms, kept on its decision and on the plan."""
    return hashlib.sha256(json.dumps(terms, sort_keys=True, default=str).encode()).hexdigest()[:12]


def stretch_void(config: dict, held: dict) -> str:
    """Why the plan's approved stretch no longer holds, or "": its decision is not the person's yes, or its terms,
    the floors read again now among them, differ from the ones the person approved."""
    from colony import decisions

    item = held.get("stretched")
    if not item:
        return ""
    if not item.get("decision") or not decisions.approved(config, item["decision"]):
        return "it has no answered yes in the decisions ledger"
    extra = item.get("extra_floors") or []
    now = stretch_terms(config, held, {**item, "floors": [*floors(config), *extra]})
    if stretch_key(now) != item.get("key"):
        changed = [k for k, v in now.items() if v != (item.get("terms") or {}).get(k)]
        return f"its {', '.join(changed) or 'terms'} changed since the person said yes"
    return ""


def check_stretch(config: dict, held: dict, lead: str, write: bool = True) -> None:
    """Drop the plan's stretch when it is void (stretch_void), saying why, so no card carries a target the person
    did not approve as it now stands; `write` False drops it for this run alone, as a dry run does."""
    why = stretch_void(config, held)
    if why:
        print(f"The stretch \"{held['stretched']['target']}\" is void: {why}. Show the person the proposal again "
              f"with `{cli.NAME} plan stretch`, and record it only on their new yes.")
        held.pop("stretched")
        if write:
            write_plan(config, lead, held)


def plan_stretch(config: dict, args, lead: str) -> int:
    """`colony plan stretch --baseline … --target … [--floor …] [--proof …] [--approved "<their words>"]`. Without
    --approved it shows the stretch and keeps it as a pending `scope` decision in the decisions ledger (decisions.py),
    tied to this plan, person, baseline, target, floors and proof, for the lead to show the person. With --approved
    it records the person's answer to that same pending proposal: only a yes, read as one (decisions.reads_yes), typed
    after the proposal was shown when Colony keeps what they type, and never while they are away, becomes the
    plan's `Stretched:` line; a no closes the proposal; any other change to its terms needs a new proposal."""
    from colony import asked, cards, decisions

    held = read_plan(config, lead)
    if held is None:
        raise cli.ColonyError(f"no plan yet: `{cli.NAME} plan new \"<the request>\"` starts one")
    baseline, target = " ".join((args.baseline or "").split()), " ".join((args.target or "").split())
    if baseline.lower() in cards.PLACEHOLDERS:
        raise cli.ColonyError("a stretch starts from a measured baseline: give --baseline \"<the command you ran>: "
                              "<what it printed>\", such as --baseline \"pytest tests/bench.py: 41 s to the first "
                              "preview\", measured before any target is set")
    if not target:
        raise cli.ColonyError("give the target, one number on one axis or one quantifier, such as --target \"10x "
                              "less time to the first preview\" or --target \"every past bug in git log has a test\"")
    extra = [" ".join(f.split()) for f in args.floor or [] if f.strip()]
    item = {"baseline": baseline, "target": target, "floors": [*floors(config), *extra],
            "proof": " ".join((args.proof or "").split()) or f"the baseline's measurement, run again: {baseline}"}
    terms = stretch_terms(config, held, item)
    key = stretch_key(terms)
    pending = [d for d in decisions.read_ledger(config)["items"] if d.get("stretch") and d.get("lead") == lead
               and d.get("status") == decisions.PENDING]
    if not args.approved:
        for old in pending:  # one proposal waits at a time: a new one replaces any other
            if old.get("key") != key:
                decisions.answer(config, old["id"], post=False)
        same = next((d for d in pending if d.get("key") == key), None)
        proposal = same or decisions.record(
            config, kind="scope", question=f"raise the target of \"{held['request']}\" to: {target}",
            default="keep the target as asked", status=decisions.PENDING, lead=lead, person=held.get("person") or "",
            why=f"baseline {baseline}; proof {item['proof']}", verdict=decisions.HOLD, stretch=terms, key=key)
    print(f"Stretch for \"{held['request']}\":")
    print(f"- Baseline: {item['baseline']}\n- Target: {item['target']}\n- Proof: {item['proof']}")
    print("- Floors, each of which holds or the stretch stops:")
    print("\n".join(f"  - {line}" for line in item["floors"]))
    print("- If the target is missed: report the best measured value and the bottleneck with its evidence, as "
          "`Stretched: missed, best <value> of <target>, bottleneck <what>`, never as done.")
    if not args.approved:
        print(f"Not recorded: kept as proposal {proposal['id']}, which waits on the person. Show them this now, in one "
              f"line, and ask. On their new yes run the same command with --approved \"<their reply, exactly>\". A yes "
              "from before this proposal, a no, or a change to the baseline, target, floors, proof, plan or person "
              "is never a yes to it. Being away is never a yes.")
        return 0
    proposal = next((d for d in pending if d.get("key") == key), None)
    if proposal is None:
        shown = f" ({', '.join(d['id'] for d in pending)} has other terms)" if pending else ""
        raise cli.ColonyError(f"no proposal with these terms waits on the person{shown}: run the same command without "
                              "--approved, show them the proposal it prints, and pass their new reply with --approved")
    words = " ".join(args.approved.split())
    said = decisions.reads_yes(words)
    if said is False:
        decisions.answer(config, proposal["id"], words=words, how="said in chat", post=False)
        raise cli.ColonyError(f"\"{words}\" is a no: {proposal['id']} is closed with it and nothing is stretched")
    if said is None:
        raise cli.ColonyError(f"\"{words}\" reads as neither yes nor no, so nothing is recorded: ask the person once "
                              f"more, yes or no, to {proposal['id']}")
    yes = asked.check(config, words, after=float(proposal.get("at") or 0))
    if yes.status == asked.LEADS:
        raise cli.ColonyError(f"a stretch is recorded only with the person's yes in their own words, typed after "
                              f"{proposal['id']} was shown, and \"{yes.words}\" is not in what they typed since: ask "
                              "them, and pass their reply exactly with --approved")
    away = profile.stated_away(config, held.get("person") or "")
    if away is not None and (yes.status == asked.TRUST or (yes.at or 0) < (away.get("since") or 0)):
        raise cli.ColonyError(f"the person said they are away, and being away is never a yes to a stretch: keep it "
                              f"as an offer with `{cli.NAME} ask`, and record it with --approved on their own yes "
                              "when they are back")
    how = "typed after the proposal" if yes.status == asked.TYPED else f"unverified: {asked.SETTING} is off"
    decisions.answer(config, proposal["id"], words=words, how=how, post=False)
    held["stretched"] = {**item, "approved": words, "status": yes.status, "at": time.time(),
                         "decision": proposal["id"], "key": key, "terms": terms, "extra_floors": extra}
    write_plan(config, lead, held)
    print(f"Recorded: {stretched_line(held['stretched'])}.")
    if held.get("started"):
        print("The plan has started already: add that line to each card it changes.")
    if yes.status == asked.TRUST:
        print(f"Their yes is {yes.said()}.")
    return 0


def study_step(config: dict, folders: list[str]) -> str:
    """The sentence that tells a group lead to study its area before it writes a card: the folders it owns, and the
    pages that decide them, the knowledge vault's among them when `[knowledge] vault` names one."""
    vault = str(config.get("knowledge", {}).get("vault") or "").strip().rstrip("/")
    pages = (f"their README and AGENTS.md files and the `{vault}/` pages on them" if vault
             else "their README and AGENTS.md files and the docs on them")
    return (f"Before you write a card, study your group's area: the code in {', '.join(folders)}, and the pages that "
            f"decide it, {pages}.")


def held_groups(config: dict, lead: str | None = None) -> list[str]:
    """One line per group queued for room, from `lead`'s plan, or every plan on this computer with no lead: the group,
    its plan's lead and its place in the plan's queue (queued_groups)."""
    paths = [plan_path(config, lead)] if lead else sorted(plan_path(config, "x").parent.glob("plan-*.json"))
    lines = []
    for path in paths:
        held = wait.read_json(path, None)
        if isinstance(held, dict) and isinstance(held.get("groups"), list):
            queue = queued_groups(held)
            lines += [f"task group {g['name']} of {held.get('lead', '')}: queued for room, place {i} of {len(queue)}"
                      for i, g in enumerate(queue, 1)]
    return lines


def lead_brief(config: dict, held: dict, group: dict) -> str:
    """The first prompt of a task group's lead: claim its folders, study its area, its group and done-when results,
    and report to the orchestrator."""
    orchestrator = held["lead"]
    done = " ".join(f"{i}) {text}" for i, text in enumerate(group["done"], 1))
    draft = (" This group is drafted first: write the draft only, send it to the orchestrator, and build nothing until "
             f"{orchestrator} tells you the person said yes." if group.get("draft") and not group.get("approved")
             else "")
    record = (f"Put these lines first on each card you make, which the reviewer reads first: "
              f"{' | '.join(record_lines(held))}. " if held.get("asked") else "")
    from colony import build

    if build.entry_line(config):  # headless builds: the lead talks, then builds with `colony build`, with no helper
        work = (f" This group is a talk with the person first: agree it with them, then build what they agree with "
                f"`{cli.NAME} build --last-request` once, in the background, after they state the whole request in "
                f"one message, or `{cli.NAME} build --request \"<their words, exactly>\"`. Open no helper and make no "
                "card.")
        return (f"You lead one task group of {orchestrator}'s plan. First run `{cli.NAME} claim {group['name']} "
                f"{' '.join(group['folders'])}` inside this session, then run `{cli.NAME} playbook build`. "
                f"{study_step(config, group['folders'])} The request: \"{held['request']}\". Your group: "
                f"{group['name']}, in {', '.join(group['folders'])}. Done when: {done}.{draft}{work} Report to "
                f"{orchestrator} with `{cli.NAME} say {orchestrator} \"{group['name']}: <what>\"` when the person "
                f"agrees, when a build ends and when you are blocked. `{cli.NAME} plan show --of {orchestrator} "
                f"--group {group['name']}` shows your group again.")
    return (f"You lead one task group of {orchestrator}'s plan. First run `{cli.NAME} claim {group['name']} "
            f"{' '.join(group['folders'])}` inside this session, then run `{cli.NAME} playbook lead`, and "
            f"start. {study_step(config, group['folders'])} The request: \"{held['request']}\". {record}Your group: "
            f"{group['name']}, in {', '.join(group['folders'])}. "
            f"Done when: {done}.{draft} Run at most {group['helpers']} helpers, and hand every hands-on task to them, "
            f"besides a TINY change, as `{cli.NAME} tier` reads it, under the person's `{cli.NAME} small self`, which "
            f"you write yourself. "
            f"Report to {orchestrator} with `{cli.NAME} say {orchestrator} "
            f"\"{group['name']}: <what>\"` when a done-when result is met, when you are blocked, and when the group is "
            f"done, and ask {orchestrator}, never the person, unless it tells you to. `{cli.NAME} plan show --of "
            f"{orchestrator} --group {group['name']}` shows your group again.")


def plan_start(config: dict, args, lead: str) -> int:
    held = read_plan(config, lead)
    if held is None or not held["groups"]:
        raise cli.ColonyError(f"the plan has no task group yet: `{cli.NAME} plan group <name> --folders … "
                              "--done …`")
    if held.get("show_first") and not held.get("approved") and not args.approved:
        print(f"Not started: the plan starts after the person's yes ({held['show_first']}). Show it to them:")
        plan_show(config, argparse.Namespace(of=None, group=None, json=False), lead)
        print(f"On their yes, run `{cli.NAME} plan start --approved \"<their words, exactly>\"`.")
        return 0
    if args.approved and not held.get("approved"):
        held["approved"] = {"words": args.approved, "at": time.time()}
        if not args.dry_run:  # a dry run records no decision
            from colony import decisions

            decisions.record(config, kind="plan", question=f"start the plan for \"{held['request']}\"",
                             default="start", status="answered", answer=args.approved, lead=lead)
    check_stretch(config, held, lead, write=not args.dry_run)
    waiting = [g for g in held["groups"] if not g.get("started") and not g.get("done_at")]
    if waiting and not held.get("started"):
        print(f"Tell the person, as the first sentence of your reply: {confirmation(held)}")
    from colony import build

    if build.entry_line(config):  # headless builds: `colony build` per build group, a lead only for a talk
        start_headless(config, args, held, lead, waiting)
    elif held["shape"] == "orchestrator":
        reopened = reopen_groups(config, args, held, lead)  # a started group whose lead never claimed, or died
        for group in waiting:  # every group joins the plan's queue now, in plan order (open_groups opens it)
            group.setdefault("queued", time.time())
        opened = open_groups(config, args, held, lead) + reopened
        later = len(queued_groups(held))
        print(f"Opened {opened} lead{'s' if opened != 1 else ''}, one per task group, each reporting to {lead}."
              + (f" {later} more {'are' if later != 1 else 'is'} queued for room (team.max_leads), each starting "
                 f"by itself when `{cli.NAME} plan done` frees a lead slot." if later else ""))
        print(f"Keep `{cli.NAME} wait` running: their reports come as lines. Mark a finished group with `{cli.NAME} "
              "plan done <group>`, which starts the next queued group.")
    else:
        record = "\n".join(record_lines(held))
        for i, group in enumerate(waiting, 1):
            body = ((f"{record}\n\n" if record else "") + f"{held['request']}. Task group {group['name']}. Done when: "
                    + " ".join(f"{n}) {text}" for n, text in enumerate(group["done"], 1))
                    + (" Draft it first: build nothing until the person's yes." if group.get("draft") else "")
                    + f" Folders: {', '.join(group['folders'])}. predicted: M, 60 min")
            title = f"builder-{i}: {group['name']}"
            print(f"{cli.NAME} card new {shlex.quote(title)} --body {shlex.quote(body)} --size M")
            if not args.dry_run:
                group["started"] = time.time()
        helpers = sum(g["helpers"] for g in waiting)
        print(f"Run those to make the cards, then `{cli.NAME} helpers {helpers}`, and hand each card to a helper. "
              "You build nothing yourself.")
    if not args.dry_run:
        held["started"] = held.get("started") or time.time()
        write_plan(config, lead, held)
        post_plan(config, held)
        publish_quietly(config)
    return 0


def start_headless(config: dict, args, held: dict, lead: str, waiting: list[dict]) -> None:
    """`plan start` where the repo builds with `colony build`: each build group is one `colony build --group <name>`
    the caller runs in the background, with no lead, helper or card; a talk group, a conversation with the person
    such as a design to agree, gets a lead under an orchestrator, which builds the same way once the talk turns into
    work, and is the lead's own talk under a lead. The caller writes the plan."""
    builds = [g for g in waiting if not g.get("talk")]
    talks = [g for g in waiting if g.get("talk")]
    for group in builds:
        if group.get("draft") and not group.get("approved"):
            print(f"Task group {group['name']} is drafted first: show the person its draft, and on their yes run "
                  f"`{cli.NAME} plan approve {group['name']} \"<their yes>\"`, then its build below.")
    ready = [g for g in builds if not (g.get("draft") and not g.get("approved"))]
    if ready:
        print("Run each as its own background command, and wait for its one last line, ready, blocked or needs the "
              "person; open no helper and make no card for them:")
        for group in ready:
            print(f"  {cli.NAME} build --group {group['name']}")
    if talks and held["shape"] == "orchestrator":
        reopen_groups(config, args, held, lead)
        for group in talks:
            group.setdefault("queued", time.time())
        opened = open_groups(config, args, held, lead)
        print(f"Opened {opened} lead{'s' if opened != 1 else ''} for the talk group"
              f"{'s' if len(talks) != 1 else ''} {', '.join(g['name'] for g in talks)}: each talks with the person, "
              f"builds with `{cli.NAME} build` once the talk turns into work, and reports to {lead}.")
    elif talks:
        for group in talks:
            group["started"] = group.get("started") or (None if args.dry_run else time.time())
        print(f"Talk with the person about {', '.join(g['name'] for g in talks)} first; once they agree, build it "
              f"with `{cli.NAME} build --last-request` after they state it in one message.")
    if builds or talks:
        print(f"Mark a finished group with `{cli.NAME} plan done <group>`.")


def queued_groups(held: dict) -> list[dict]:
    """The groups queued for room: started with the plan, their lead not opened yet, in plan order."""
    return [g for g in held["groups"] if g.get("queued") and not g.get("started") and not g.get("done_at")]


def open_groups(config: dict, args, held: dict, lead: str) -> int:
    """Open a lead for each queued group while a lead slot is free, `team.max_leads` less the groups running, in plan
    order, and return how many opened. A group whose open failed stays queued, and the line says so. The caller
    writes the plan."""
    running = len([g for g in held["groups"] if g.get("started") and not g.get("done_at")])
    room = max(0, profile.load(config=config).value("team.max_leads", 3) - running)
    opened = 0
    for group in queued_groups(held)[:room]:
        if code := open_group_lead(config, args, held, group, lead):
            print(f"The lead of task group {group['name']} did not open (exit {code}): it stays queued, and "
                  f"`{cli.NAME} plan start` tries it again.")
            continue
        opened += 1
    return opened


LEAD_CLAIM_SECONDS = 10 * 60  # a group lead opened this recently may still be starting: plan start leaves it be


def group_lead_name(held: dict, group: dict, lead: str) -> str:
    """The name a task group's lead claims: `<person>-<group>-lead`."""
    return f"{(held.get('person') or lead.split('-', 1)[0]).lower()}-{group['name']}-lead"


def open_group_lead(config: dict, args, held: dict, group: dict, lead: str) -> int:
    """Open a task group's lead, in a session named `<project>-<group>-lead`, with its folders and brief
    (lead_brief), and mark the group started under that lead's name only once it opened, launch's code 0, which
    it returns: a host's "not opened", or no answer, leaves the group as it was. An open request GitHub can't take
    now, such as under its rate limit, returns 1 the same way, so the plan is still written and the other groups
    still open. The caller writes the plan."""
    title = f"{config['project']['name']}-{group['name']}-lead"
    ns = argparse.Namespace(person=getattr(args, "person", None), account=getattr(args, "account", None),
                            here=False, dry_run=args.dry_run, hosts=True)
    try:
        code = cli.launch(config, ns, cli.LEAD, "lead", lead_brief(config, held, group), title=title)
    except wait.GhError as e:
        print(f"{title}: its open request was not posted: {e}", file=sys.stderr)
        return 1
    if not args.dry_run and not code:
        group["started"] = time.time()
        group["lead"] = group_lead_name(held, group, lead)
    return code


def live_leads(config: dict) -> set[str] | None:
    """The names of the live leads (presence.everyone), or None when they can't be read."""
    from colony import presence

    try:
        alive = presence.everyone(config)[0]
    except (cli.ColonyError, OSError, ValueError, KeyError):
        return None
    return {status.name.lower() for status in alive if status.kind == "lead"}


def reopen_groups(config: dict, args, held: dict, lead: str) -> int:
    """Open again the lead of each started group, not done, whose lead isn't live: it never claimed, such as when
    its open failed, or it has gone. A live lead is left alone, and so is one opened under LEAD_CLAIM_SECONDS ago,
    which may still be starting: `colony open <its name>` opens it at once. Returns how many opened."""
    started = [g for g in held["groups"] if g.get("started") and not g.get("done_at") and not g.get("build")]
    if not started:
        return 0
    alive = live_leads(config)
    if alive is None:
        print("Reopened no group lead: the live leads can't be read now, so none is taken for gone.")
        return 0
    opened = 0
    for group in started:
        name = group.get("lead") or group_lead_name(held, group, lead)
        if name.lower() in alive:
            continue
        if time.time() - float(group["started"]) < LEAD_CLAIM_SECONDS:
            print(f"{name} opened under {LEAD_CLAIM_SECONDS // 60} minutes ago and may still be starting: "
                  f"`{cli.NAME} open {name}` opens it again now.")
            continue
        if code := open_group_lead(config, args, held, group, lead):
            print(f"{name}, the lead of task group {group['name']}, did not open again (exit {code}): "
                  f"`{cli.NAME} open {name}` tries it again.")
            continue
        print(f"Reopened {name}, the lead of task group {group['name']}: it never claimed or is gone.")
        opened += 1
    return opened


def plan_group_of(config: dict, name: str) -> tuple[str, dict, dict] | None:
    """The orchestrator, plan and group of the plans on this computer whose lead is `name`, started, queued or
    done, or None when `name` leads no group."""
    folder = wait.state_path(config["project"]["name"], "plan-x").parent
    for path in sorted(folder.glob("plan-*.json")) if folder.is_dir() else []:
        owner = path.stem.removeprefix("plan-")
        held = read_plan(config, owner)
        for group in held["groups"] if held else []:
            if isinstance(group, dict) and \
                    (group.get("lead") or group_lead_name(held, group, owner)).lower() == name.lower():
                return owner, held, group
    return None


def open_plan_lead(config: dict, args, found: tuple[str, dict, dict]) -> int:
    """`colony open <name>` on a task group's lead name: open that started group's lead, with its folders and
    brief, never a helper of the caller. It refuses while that lead is live, so a group has one lead, and for a
    group that is done or not started yet, such as one queued for room."""
    owner, held, group = found
    if group.get("done_at"):
        raise cli.ColonyError(f"{args.name} did not open: task group {group['name']} of {owner}'s plan is done")
    if not group.get("started"):
        raise cli.ColonyError(f"{args.name} did not open: task group {group['name']} of {owner}'s plan hasn't "
                              f"started yet: `{cli.NAME} plan` shows its place in the queue for room, and "
                              f"`{cli.NAME} plan start` starts it")
    alive = live_leads(config)
    if alive is None:
        raise cli.ColonyError(f"{args.name} did not open: the live leads can't be read now, so it can't tell "
                              "whether that lead is still live: try again in a minute")
    if args.name.lower() in alive:
        raise cli.ColonyError(f"{args.name} did not open: it is live, leading task group {group['name']} of "
                              f"{owner}'s plan, and a group has one lead")
    if code := open_group_lead(config, args, held, group, owner):
        print(f"{args.name}, the lead of task group {group['name']} of {owner}'s plan, did not open (exit {code}).")
        return code
    if not args.dry_run:
        write_plan(config, owner, held)
    print(f"Opened {args.name}, the lead of task group {group['name']} of {owner}'s plan.")
    return 0


def post_plan(config: dict, held: dict) -> None:
    """Post the plan on the coordination issue for the record, with its groups attached; it never stops the start."""
    from colony import board, guards, transport

    text = "\n".join([f"Request: {held['request']}", *(f"- {line}" for line in plan_lines(held))])
    body = (f"plan from {held['lead']}, {board.stamp(board.utcnow())}: {clean(held['request'], 200)}\n"
            + transport.attachment("the plan", text))
    try:
        transport.send(config, cli.LEAD, body)
    except (wait.GhError, cli.ColonyError, *guards.POST_FAILURES) as e:
        print(f"{cli.NAME}: the plan was not posted for the record: {e}", file=sys.stderr)


def plan_done(config: dict, args, lead: str) -> int:
    """`colony plan done <group>`: mark a task group done and release its folders. Under standing order p35 its lead,
    when live, takes the next queued group with its helpers (hand_on), and is closed with them only when no group
    waits; a lead slot that frees starts the next queued group."""
    held = read_plan(config, lead)
    group = next((g for g in (held or {}).get("groups", []) if g["name"] == args.name.lower()), None)
    if group is None:
        raise cli.ColonyError(f"the plan has no task group {args.name!r}: `{cli.NAME} plan` shows them")
    group["done_at"] = time.time()
    write_plan(config, lead, held)
    if group.get("lead"):
        from colony import folders

        folders.release(group["lead"])  # a done group's folders stop counting, even while its lead is kept open
        if not hand_on(config, held, group["lead"], lead):
            close_group(config, group["lead"], getattr(args, "force", False))
        write_plan(config, lead, held)
    if queued_groups(held):  # the lead slot this group frees goes to the next queued group at once
        if opened := open_groups(config, args, held, lead):
            print(f"Started {opened} queued group{'s' if opened != 1 else ''} in the lead slot it freed.")
        write_plan(config, lead, held)
    left = [g["name"] for g in held["groups"] if not g.get("done_at")]
    waiting = [g["name"] for g in held["groups"] if not g.get("started") and not g.get("queued")]
    print(f"Task group {group['name']} is done." + (f" Still going: {', '.join(left)}." if left else
                                                     " Every group is done: tell the person, with the links."))
    if waiting:
        print(f"Start the next with `{cli.NAME} plan start`: {', '.join(waiting)} wait.")
    return 0


def hand_on(config: dict, held: dict, group_lead: str, lead: str) -> bool:
    """Hand the live lead of a group just done the plan's next queued group, standing order p35's "a finished lead gets
    the next work in its area": the group starts under that lead's own name, which keeps its session and helpers, its
    folders are claimed for it (folders.record_claim), and it hears the group in one line. Returns False, handing
    nothing, when no group is queued or that lead isn't live. The caller writes the plan."""
    from colony import folders, presence

    queued = queued_groups(held)
    if not queued:
        return False
    try:
        alive = presence.everyone(config)[0]
    except (cli.ColonyError, wait.GhError, OSError, ValueError, KeyError):
        return False
    if group_lead.lower() not in {s.name.lower() for s in alive if s.kind == "lead"}:
        return False
    nxt = queued[0]
    person = (held.get("person") or lead.split("-", 1)[0]).lower()
    folders.record_claim(config, alive, group_lead, person, list(nxt["folders"]))
    nxt["started"], nxt["lead"] = time.time(), group_lead
    done = " ".join(f"{i}) {text}" for i, text in enumerate(nxt["done"], 1))
    folders.tell(config, group_lead, f"urgent: next group: task group {nxt['name']} of {lead}'s plan is yours now, "
                                     f"with your helpers, its folders {', '.join(nxt['folders'])} claimed for you. "
                                     f"Done when: {done}. `{cli.NAME} plan show --of {lead} --group {nxt['name']}` "
                                     "shows it", lead)
    print(f"{group_lead} takes task group {nxt['name']} next, with its helpers (p35).")
    return True


def plan_move(config: dict, args, lead: str) -> int:
    """`colony plan move <group> --to <lead>`: move a started task group from its lead to another lead: its open
    cards (their board Lead field, cards.move_cards), its claimed folders with its loans and borrows
    (folders.move_claim), and its helpers, which hear their new lead in an urgent `moved:` line their own wait follows
    (wait.follow_move_line), on any computer. Each lead hears one line."""
    from colony import capacity, cards, folders, presence

    held = read_plan(config, lead)
    group = next((g for g in (held or {}).get("groups", []) if g["name"] == args.name.lower()), None)
    if group is None:
        raise cli.ColonyError(f"the plan has no task group {args.name!r}: `{cli.NAME} plan` shows them")
    old = str(group.get("lead") or "").lower()
    if group.get("done_at") or not old:
        raise cli.ColonyError(f"task group {group['name']} is {'done' if group.get('done_at') else 'not started'}: "
                              "only a started group has a lead to move it from")
    new = cards.move_target(args.to, old)
    helpers = group_helpers(config, old)
    alive, _, _ = presence.everyone(config)  # a helper on another computer hears its new lead too
    told = sorted({*helpers, *(s.name for s in alive if s.kind == "helper" and s.lead.lower() == old)})
    board_on = config.get("features", {}).get("board", True) and not wait.hack(config)
    moved = cards.move_cards(config, old, new) if board_on else []
    paths = folders.move_claim(old, new)
    project = config["project"]["name"]
    opened = capacity.read(project, "opened")
    for name in helpers:
        if isinstance(opened.get(name), dict):
            opened[name]["lead"] = new
    wait.write_json(capacity.state(project, "opened"), opened)
    group["lead"] = new
    write_plan(config, lead, held)
    for name in told:
        folders.tell(config, name, f"urgent: moved: your lead is now {new}: post your lines to it, as "
                                   f"`{cli.NAME} post <n> lead`", lead)
    what = (f"{len(moved)} open card{'s' if len(moved) != 1 else ''}, folders {', '.join(paths) or 'none'}, and "
            f"helpers {', '.join(told) or 'none'}")
    folders.tell(config, old, f"moved: task group {group['name']} is {new}'s now, with {what}: start nothing more "
                              "on it", lead)
    folders.tell(config, new, f"moved: task group {group['name']} is yours now, from {old}, with {what}: "
                              f"`{cli.NAME} plan show --of {lead} --group {group['name']}` shows it", lead)
    print(f"Moved task group {group['name']} from {old} to {new}: {what}. Both leads and each helper heard.")
    return 0


def group_helpers(config: dict, group_lead: str) -> list[str]:
    """The helpers a group's lead opened or took on, from what this computer itself knows: the ones Colony noted
    opening for it here (capacity.remember_opened), and the local sessions whose own process environment names it
    as their lead. Never from status comments, which anyone who can comment on the repo can write, so a forged one
    can't make `plan done` stop a session here."""
    from colony import capacity

    opened = capacity.read(config["project"]["name"], "opened")
    names = {name for name, entry in opened.items() if isinstance(entry, dict)
             and str(entry.get("lead", "")).lower() == group_lead}
    lead_env, session_env, prefix = wait.LEAD_ENV, cli.SESSION_ENV, f"{config['project']['name']}-"
    for agent in cli.running_sessions(config):
        env = agent.get("env") or {}
        if env.get(lead_env, "").lower() == group_lead and env.get(session_env, "").lower() not in ("", cli.LEAD):
            names.add(str(agent["name"]).removeprefix(prefix).lower())
    names.discard(group_lead)
    return sorted(names)


def close_group(config: dict, group_lead: str, force: bool = False) -> None:
    """Close a finished group's sessions: cancel the helpers still queued for its lead, then stop its lead and every
    helper it opened, on any account and in any terminal (stop.close), keeping one with uncommitted work unless
    `force`. A session that already ended is skipped, and a failure says so without undoing the group's done."""
    from colony import capacity, stop

    if left := capacity.cancel_waves(config, group_lead):
        print(f"Cancelled {left} helper{'s' if left != 1 else ''} still queued for {group_lead}.")
    names = [group_lead, *group_helpers(config, group_lead)]
    try:
        stopped, kept = stop.close(config, names, force=force, missing_ok=True)
    except (cli.ColonyError, OSError, ValueError) as e:
        print(f"{cli.NAME} plan done: {group_lead}'s sessions were not closed: {e}. Close them with "
              f"`{cli.NAME} stop {' '.join(names)}`.", file=sys.stderr)
        return
    if stopped:
        stop.tell_stopped(config, stopped, kept)
    if kept:
        print(f"Kept {', '.join(kept)}, with uncommitted work: commit it, or close {'it' if len(kept) == 1 else 'them'}"
              f" with `{cli.NAME} stop <name> --force`.")


def plan_approve(config: dict, args, lead: str) -> int:
    held = read_plan(config, lead)
    group = next((g for g in (held or {}).get("groups", []) if g["name"] == args.name.lower()), None)
    if group is None:
        raise cli.ColonyError(f"the plan has no task group {args.name!r}: `{cli.NAME} plan` shows them")
    if not group.get("draft"):
        raise cli.ColonyError(f"{group['name']} has no draft to approve: it builds at once")
    group["approved"] = {"words": args.words, "at": time.time()}
    write_plan(config, lead, held)
    from colony import decisions

    decisions.record(config, kind="gate", question=f"build the draft of task group {group['name']}",
                     default="build it", status="answered", answer=args.words, lead=lead)
    target = group.get("lead") or "its lead"
    print(f"The person's yes on {group['name']}'s draft is recorded, word for word. Tell {target}: `{cli.NAME} say "
          f"{group.get('lead') or '<its lead>'} \"approved: build {group['name']}\"`." if held["shape"] ==
          "orchestrator" else f"The person's yes on {group['name']}'s draft is recorded, word for word: cut its build "
                              "card now.")
    return 0


# Orders for helpers


ORDERS_HEAD = "orders for the helpers of {lead}"
ORDERS_FENCE = re.compile(r"(~{4,})text\n(.*?)\n\1\n", re.S)


def orders_path(config: dict, lead: str) -> Path:
    return state(config, f"{lead}-helper-orders")


def person_of_lead(lead: str) -> str:
    """The person a lead belongs to: its name starts with theirs, such as ana in ana-main-lead."""
    return lead.split("-", 1)[0] if lead else ""


def own_orders(config: dict, lead: str) -> dict:
    """The orders this lead's session passes its helpers: its standing orders for helpers, with its session and its
    mode, and, for its helpers on this computer, the approvals the person gave here at their own terminal."""
    from colony import decisions

    merged = profile.load(config=config)
    orders = profile.render(merged, "helper") if profile.order_lines(merged, "helper") else ""
    person = os.environ.get(cli.PERSON_ENV, "").lower() or person_of_lead(lead)
    approvals = decisions.live_approvals(config, person, lead) if person else []
    return {"lead": lead, "text": with_approvals(orders, approvals), "orders": orders, "modes": cli.own_modes(config),
            "at": time.time()}


def with_approvals(orders: str, approvals: list[dict]) -> str:
    """A helper's orders, then a line for each approval that covers it on this computer."""
    from colony import decisions

    lines = [orders] if orders else []
    return "\n".join(lines + [f"The person approved at their own terminal, so it runs without a permission question: "
                              f"{line}" for line in decisions.approval_lines(approvals)])


def publish_orders(config: dict, lead: str, post: bool = True) -> dict:
    """Keep this lead's orders for helpers where its helpers read them: a file on this computer, and, when its
    standing orders or its roles' permission modes changed, a comment on the coordination issue for helpers on other
    computers. The comment carries the orders as text and the permission modes (cli.own_modes), so a session on
    another computer opens as this one's do: an approval never travels."""
    from colony import board, transport

    held = own_orders(config, lead)
    key = hashlib.sha256(json.dumps([held["orders"], held["modes"]], sort_keys=True).encode()).hexdigest()
    path = orders_path(config, lead)
    before = wait.read_json(path, {})
    held["key"], held["posted"] = key, (before or {}).get("posted", "") if isinstance(before, dict) else ""
    if post and held["posted"] != key and (held["orders"] or held["modes"] or held["posted"]) and not wait.hack(config):
        body = (f"{ORDERS_HEAD.format(lead=lead)}, {board.stamp(board.utcnow())}\n"
                + transport.attachment("the orders", json.dumps({"orders": held["orders"], "modes": held["modes"]})))
        transport.send(config, cli.LEAD, body)
        held["posted"] = key
    wait.write_json(path, held)
    return held


def publish_quietly(config: dict) -> None:
    """publish_orders for this lead, saying on stderr when it can't, and never stopping the command that ran it."""
    lead = lead_of(config)
    if me() != cli.LEAD or not lead:
        return
    try:
        publish_orders(config, lead)
    except (wait.GhError, *EXPIRED) as e:
        print(f"{cli.NAME}: the orders for helpers were not published: {e}", file=sys.stderr)


def known_coordination(config: dict) -> int | None:
    """The coordination issue's number, remembered on this computer or found by its title, without making one."""
    repo = config["project"]["repo"]
    known = wait.remembered_issue(wait.state_path(config["project"]["name"], f"{cli.LEAD}-coordination"), repo)
    if known is not None:
        return known
    listed = json.loads(wait.gh("issue", "list", "--repo", repo, "--state", "open", "--search",
                                f'"{wait.COORDINATION}" in:title', "--json", "number,title", "--limit", "50") or "[]")
    numbers = sorted(issue["number"] for issue in listed if issue.get("title") == wait.COORDINATION)
    return numbers[-1] if numbers else None


def person_logins(config: dict, person: str) -> frozenset[str]:
    """A person's own logins on the code host: `[people.<person>] login`, and the [people] logins whose name is
    theirs. Empty when colony.toml names none."""
    if not person:
        return frozenset()
    table = config.get("people", {}).get(person)
    own = {str(table["login"]).lower()} if isinstance(table, dict) and table.get("login") else set()
    return frozenset(own | set(wait.person_logins(config, person)))


def published_orders(config: dict, lead: str) -> str:
    """A lead's standing orders for helpers as it last published them on the coordination issue (published)."""
    return published(config, lead)["orders"]


def published(config: dict, lead: str) -> dict:
    """A lead's orders for helpers as it last published them on the coordination issue, as {orders, modes}: only from
    a comment one of the lead's own person's logins wrote, and empty when colony.toml names none of their logins, so a
    comment by an outsider or another person never reaches a helper's prompt or its permission mode. Anything but the
    orders' text and known permission modes is ignored."""
    empty = {"orders": "", "modes": {}}
    logins = person_logins(config, person_of_lead(lead))
    number = known_coordination(config) if logins else None
    if number is None:
        return empty
    repo = config["project"]["repo"]
    out = wait.gh("api", "--paginate", f"repos/{repo}/issues/{number}/comments?per_page=100", "--jq", ".[]")
    comments = [json.loads(line) for line in out.splitlines() if line.strip()]
    head = ORDERS_HEAD.format(lead=lead) + ","
    for comment in reversed(comments):
        author = str((comment.get("user") or {}).get("login") or "").lower() if isinstance(comment, dict) else ""
        body = str(comment.get("body", "")) if author in logins else ""
        found = ORDERS_FENCE.search(body) if body.startswith(head) else None
        if found:
            try:
                data = json.loads(found[2].replace("&lt;!--", "<!--").replace("--&gt;", "-->"))
            except ValueError:
                return empty
            if not isinstance(data, dict):
                return empty
            modes = data.get("modes") if isinstance(data.get("modes"), dict) else {}
            return {"orders": str(data.get("orders") or ""),
                    "modes": {role: mode for role, mode in modes.items() if role in cli.ROLES + cli.BUILDER_LIKE
                              and mode in cli.PERMISSION_MODES}}
    return empty


def helper_brief(config: dict, lead: str = "", fetch: bool = False) -> str:
    """The orders a helper's first prompt carries: the lead's own, when the lead opens it on this computer; else the
    copy its lead keeps on this computer; else, with `fetch`, the standing orders its lead published on the
    coordination issue, as text alone (published_orders), with the approvals the person gave on this computer. ""
    when there are none."""
    from colony import decisions

    lead = (lead or os.environ.get(wait.LEAD_ENV, "")).lower()
    if not config.get("project", {}).get("name"):
        return ""
    try:
        if me() == cli.LEAD and (not lead or lead == lead_of(config)):
            own = lead or lead_of(config)
            return publish_orders(config, own, post=False)["text"] if own else own_orders(config, "")["text"]
        held = wait.read_json(orders_path(config, lead), None) if lead else None
        if isinstance(held, dict):
            return str(held.get("text", ""))
        if not (fetch and lead and config["project"].get("repo") and not wait.hack(config)):
            return ""
        orders = published_orders(config, lead)
        person = person_of_lead(lead)
        here = decisions.live_approvals(config, person, lead) if orders and person else []
        return with_approvals(orders, here) if orders else ""
    except (wait.GhError, *EXPIRED) as e:
        print(f"{cli.NAME}: the helper's orders were not read: {e}", file=sys.stderr)
        return ""


def orders_cmd(config: dict, args) -> int:
    """`colony orders [--publish]`: the orders this lead passes its helpers, and with --publish, publish them now."""
    lead = lead_of(config, args)
    if me() != cli.LEAD:
        print(helper_brief(config, lead) or "No orders from your lead yet.")
        return 0
    held = publish_orders(config, lead, post=args.publish)
    print(held["text"] or "No orders for helpers: the profiles set none, and the person approved nothing for them.")
    if args.publish:
        print(f"Published for {lead}'s helpers on every computer.")
    return 0


# The startup routine


def run_parts(parts: dict, deadline: float) -> dict:
    """Run each part, a function of no arguments, in its own thread, and return each result, an exception, or None
    for one not done by the deadline. The threads are daemons, so one stuck on the network never holds the exit."""
    results: dict = {}

    def run(name, part):
        try:
            results[name] = part()
        except Exception as e:  # noqa: BLE001  a part's failure is one line of the briefing, never the whole
            results[name] = e

    threads = [threading.Thread(target=run, args=item, daemon=True) for item in parts.items()]
    for thread in threads:
        thread.start()
    end = time.monotonic() + deadline
    for thread in threads:
        thread.join(max(0.0, end - time.monotonic()))
    return {name: results.get(name) for name in parts}


def leads_part(config: dict, lead: str) -> list[str]:
    from colony import presence

    alive, _, note = presence.everyone(config)
    leads = sorted((s for s in alive if s.kind == "lead"), key=lambda s: s.name)
    helpers = sorted(s.name for s in alive if s.kind == "helper" and s.lead == lead)
    lines = []
    if leads:
        lines.append("Live leads: " + "; ".join(
            f"{s.name}{' (you)' if s.name == lead else ''} on {s.computer or 'an unknown computer'}, "
            f"{', '.join(s.folders) or 'the rest of the repo'}" for s in leads) + ".")
    else:
        lines.append("Live leads: none but you.")
    lines.append(f"Your helpers: {', '.join(helpers)}." if helpers else "Your helpers: none running.")
    return lines + ([note] if note else [])


def prs_part(config: dict) -> list[str]:
    """The open pull requests, newest first. One from outside the team shows as its number alone, never its title:
    a title is anyone's text, and the briefing goes into the lead's context. The team is [people] logins when it
    names any, else whoever has access to the repo (presence.TRUSTED), as decisions.teammates reads it."""
    from colony import presence

    listed = json.loads(wait.gh("api", f"repos/{config['project']['repo']}/pulls?state=open&per_page=20") or "[]")
    listed = [pr for pr in listed if isinstance(pr, dict)] if isinstance(listed, list) else []
    if not listed:
        return ["Open pull requests: none."]
    logins = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))

    def shown_pr(pr: dict) -> str:
        author = str((pr.get("user") or {}).get("login") or "").lower()
        team = author in logins if logins else pr.get("author_association") in presence.TRUSTED
        if not team:
            return f"#{pr.get('number')} from outside the team"
        return f"#{pr.get('number')} {clean(pr.get('title', ''), 60)}{' (draft)' if pr.get('draft') else ''}"
    shown = "; ".join(shown_pr(pr) for pr in listed[:5])
    more = f"; and {len(listed) - 5} more" if len(listed) > 5 else ""
    return [f"Open pull requests ({len(listed)}): {shown}{more}."]


def cards_part(config: dict, lead: str) -> list[str]:
    from colony import board

    if wait.hack(config) or not config.get("features", {}).get("board", True):
        return []
    found = board.find_board(config)
    if found is None:
        return []
    mine = [item for item in board.items(found) if board.is_open_card(item)
            and board.field_value(item, "Lead").lower() in (lead, cli.LEAD)]
    if not mine:
        return ["Your open cards: none."]
    shown = "; ".join(f"#{item['number']} {board.field_value(item, 'Status') or 'To do'}"
                      + (f", {board.field_value(item, 'Helper')}" if board.field_value(item, "Helper") else "")
                      + f": {clean(item['title'], 50)}" for item in mine[:6])
    return [f"Your open cards ({len(mine)}): {shown}" + (f"; and {len(mine) - 6} more." if len(mine) > 6 else ".")]


def capacity_part(config: dict, person: str) -> list[str]:
    from colony import capacity

    here = cli.running_sessions(config)
    room = capacity.limits(config, running=len(capacity.local_helpers(config, here)))
    load = "unknown" if room.get("load") is None else f"{room['load']:.1f}"
    lines = [f"This computer: {room['open_now']} more helpers now, of {room['helpers']} at once "
             f"({room['cores']} cores, load {load})" + (f"; busy: {'; '.join(room['why'])}." if room["busy"] else ".")]
    try:
        names = list(dict.fromkeys(sum(cli.person_accounts(config, person), []))) if person \
            else list(config["accounts"])
    except cli.ColonyError:
        names = list(config.get("accounts", {}))
    rooms = [cli.room_text(name, config["accounts"][name]["config_dir"]) for name in names
             if name in config["accounts"]]
    if rooms:
        lines.append("Accounts: " + "; ".join(rooms) + ".")
    from colony import accounts, forecast  # accounts missing, signed out or new, and any that runs out before a reset

    return (lines + accounts.briefing_lines(config, names) + accounts.mapped_lines(config)
            + accounts.other_person_lines(config, person) + forecast.risk_lines(config, names))


def handover_part(config: dict, lead: str) -> str:
    return posted_handover(config, lead)


def login_part(config: dict) -> list[str]:
    """A warning when `[people] logins` names logins but not the one gh is signed in as here: Colony reads a status
    comment or a start acknowledgement only from a team login (presence.by_team), so this person's would all be dropped
    and their helpers would look dead. Nothing when the list is empty, since then the repo's own access decides."""
    logins = frozenset(str(login).lower() for login in config.get("people", {}).get("logins", []))
    if not logins:
        return []
    login = cli.gh_login()
    if not login or login in logins:
        return []
    return [f"Warning: your code-host login {login} is missing from [people] logins in {cli.DIR}/{cli.CONFIG_NAME}, "
            "so Colony drops this computer's status comments and start acknowledgements, and your helpers look dead "
            "to their leads, until a pull request adds it."]


def briefing(config: dict, args=None, offline: bool = False, deadline: float = DEADLINE) -> list[str]:
    """The startup routine's briefing for this lead (see the module's docstring)."""
    from colony import decisions

    lead = lead_of(config, args)
    name = wait.state_name(cli.LEAD) if me() == cli.LEAD else (lead or cli.LEAD)
    try:
        person = cli.person_of(config, args or argparse.Namespace(person=None))
    except cli.ColonyError:
        person = ""
    merged = profile.load(config=config)
    setting = merged.settings.get("mode")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    mode = f"Mode: {setting.value} (from {setting.source})." if setting else "Mode: none (`colony mode` lists them)."
    lines = [f"{cli.DISPLAY} briefing for {lead or 'this lead'}, {stamp}. {mode}"]
    from colony import build  # a repo that builds with `colony build` says so first, from the running Colony

    lines += [line] if (line := build.entry_line(config)) else []
    autonomy = merged.value("decisions.autonomy", "routine")
    count = len(profile.order_lines(merged, "lead"))
    lines.append(f"Orders: {count} in force; decisions: {autonomy}"
                 + (f"; never raise: {', '.join(merged.value('decisions.never_raise'))}"
                    if merged.value("decisions.never_raise") else "")
                 + f" (`{cli.NAME} profile show` lists them)."
                 + (f" {len(merged.unresolved)} wait for the person's answer once." if merged.unresolved else ""))
    if away := profile.away_line(config, person):
        lines.append(away)
    from colony import preview  # the previews saved for the person's look while they were away
    lines += preview.owed_lines(config)
    try:
        from colony import repos
        lines.append(repos.source_line(cli.repo_root()))  # the pin, or this computer's [colony] source
    except cli.ColonyError:
        pass
    parts = {}
    if not offline and config["project"].get("repo"):
        parts = {"leads": lambda: leads_part(config, lead), "prs": lambda: prs_part(config),
                 "cards": lambda: cards_part(config, lead), "posted": lambda: handover_part(config, lead),
                 "orders": lambda: publish_orders(config, lead) if me() == cli.LEAD and lead else None,
                 "login": lambda: login_part(config)}
    parts["capacity"] = lambda: capacity_part(config, person)
    parts["summary"] = lambda: summary(config)
    got = run_parts(parts, deadline)
    if isinstance(got.get("login"), list):
        lines += got["login"]
    snap = last_handover(config, name)
    posted = got.get("posted") if isinstance(got.get("posted"), str) else ""
    if snap:
        lines += handover_lines(snap, full=True)
    if posted:
        first, *rest = posted.splitlines()
        if not snap or "automatic" not in posted:
            lines.append(f"Last posted {first}: " + "; ".join(line for line in rest if not line.startswith("<!--")))
    made = got.get("summary")
    if isinstance(made, dict):
        root = cli.repo_root()
        lines += summary_lines(made, since(config, root, name, made.get("head", "")), short=True)
    elif made is not None:
        lines.append(f"Project summary: not built ({made}).")
    for part in ("leads", "prs", "cards", "capacity"):
        result = got.get(part)
        if isinstance(result, list):
            lines += result
        elif part in got:
            lines.append(f"{part.capitalize()}: not read in time{NOT_READ.get(part, '')}." if result is None else
                         f"{part.capitalize()}: not read ({clean(str(result), 150)}){NOT_READ.get(part, '')}.")
    held = read_plan(config, lead) if lead else None
    if held:
        done = len([g for g in held["groups"] if g.get("done_at")])
        lines.append(f"Plan for \"{clean(held['request'], 120)}\": {done} of {len(held['groups'])} task groups done.")
    pending = decisions.pending_lines(config)
    if pending:
        lines.append(f"Waiting on the person ({len(pending)}): {'; '.join(pending[:3])}"
                     + (f"; and {len(pending) - 3} more (`{cli.NAME} decisions`)." if len(pending) > 3 else "."))
    taken = decisions.recent_lines(config, lead)
    if taken:
        lines.append(f"Decided alone since the last handover: {len(taken)} (`{cli.NAME} decisions --log`).")
    line = next_line(held, snap, pending, setup=profile.needs_setup(person or None))
    if line.startswith(SETUP_NEXT):
        profile.mark_nudged(config["project"]["name"], cli.LEAD)  # the prompt hook won't ask them again
    lines.append(line)
    return lines


SETUP_NEXT = "Next: ask the person its short setup questions"


def next_line(held: dict | None, snap: dict | None, pending: list[str], setup: bool = False) -> str:
    """The briefing's last line: resume the plan, or ask the person its setup questions when it has no personal
    profile yet, or one question."""
    if held and any(not g.get("done_at") for g in held["groups"]):
        step = next_step(held, [])
        return (f"Next: resume the plan at once, without asking: {step}. Check on each task group's lead and helpers, "
                "and leave nothing idle.")
    if snap and snap.get("next") and time.time() - float(snap.get("at") or 0) < 3 * 24 * 3600:
        return f"Next: resume from the handover, without asking first: {snap['next']}."
    if setup:
        return (f"{SETUP_NEXT} first, in one message, as `{cli.NAME} profile setup` prints them, and no plan yet. "
                "Once they're answered, ask \"What should we work on first?\" with your pick from the open pull "
                "requests and cards above.")
    if pending:
        return f"Next: ask the person one question, the oldest waiting decision: {pending[0]}."
    return ("Next: ask the person one question, \"What should we work on first?\", with your pick from the open pull "
            "requests and cards above.")


def boot_cmd(config: dict, args) -> int:
    """`colony boot [--offline] [--json]`: the startup routine's briefing."""
    lines = briefing(config, args, offline=args.offline)
    if args.json:
        print(json.dumps({"lines": lines}, ensure_ascii=False))
    else:
        print("\n".join(lines))
    return 0


def after_claim(config: dict, args) -> None:
    """The startup routine at the end of plain `colony` in a session that just became a lead: the briefing, without
    being asked. It never stops `colony`."""
    try:
        print("\n".join(["", *briefing(config, args)]))
    except (wait.GhError, *EXPIRED) as e:
        print(f"{cli.NAME}: the briefing did not run: {e}. Run `{cli.NAME} boot` once.", file=sys.stderr)


# The hooks


HOOK_EVENTS = ("start", "compact", "end", "turn", "tool")
# Each project's marker, ~/.colony/<project>/approvals.live, exists while one of its approvals is live
# (decisions.live_marker). The tool hook's gate runs Colony only while some project has one, so it costs nothing
# otherwise; the project's own approvals then decide.
APPROVALS_LIVE = f'"$HOME/.{cli.NAME}"/*/approvals.live'


def session_hook(config: dict, args) -> int:
    """`colony session-hook <event>`, which Claude Code runs: `start` (SessionStart) prints the briefing for a lead, or
    after a compaction the handover; `compact` (PreCompact) and `end` (SessionEnd) save the handover and post a lead's;
    `turn` (Stop) keeps the snapshot current; `tool` (PreToolUse) lets a call the person approved through. Each runs
    under its time budget (guards.hook_budget): a briefing part GitHub doesn't give in time says so, and a handover
    GitHub doesn't take in time waits in the outbox. It always exits 0, and a problem goes to stderr."""
    from colony import decisions, guards

    payload = guards.hook_event()
    session = me()
    if not session:
        return 0
    name = wait.state_name(session)
    try:
        with guards.hook_budget(args.event, "session-hook", args.event):
            if args.event == "tool":
                answer = decisions.tool_decision(config, session, payload)
                if answer:
                    print(json.dumps(answer))
            elif args.event == "start":
                source = str(payload.get("source") or "")
                snap = last_handover(config, name)
                if source == "compact":
                    if snap:
                        print("\n".join([f"{cli.DISPLAY}: your conversation was compacted. Carry on from here.",
                                         *handover_lines(snap)]))
                elif session == cli.LEAD:
                    print("\n".join(briefing(config, args, deadline=max(1.0, wait.time_left() - ASSEMBLY))))
                elif snap and source == "resume":
                    print("\n".join(handover_lines(snap)))
            else:
                snap = snapshot(config, name, args.event, payload)
                save_snapshot(config, name, snap)  # first, so a post that runs out of time never loses it
                if args.event in ("compact", "end") and session == cli.LEAD and post_handover(config, snap):
                    save_snapshot(config, name, snap)  # with what it posted
    except (wait.GhError, *EXPIRED) as e:
        print(f"{cli.NAME} session-hook {args.event}: {e}", file=sys.stderr)
    return 0


def hook_command(event: str, program: str, gate: str = "") -> str:
    """A hook's shell command that runs `colony session-hook <event>` in a Colony session, skips every other one,
    and always exits 0."""
    from colony import guards

    return (f'{{ [ -n "${cli.SESSION_ENV}" ] || [ -f "{guards.IDENTITY_FILE}" ]; }} && command -v {program} '
            f'>/dev/null 2>&1 || exit 0; {gate}cd "$CLAUDE_PROJECT_DIR" 2>/dev/null && {program} session-hook {event}; '
            "exit 0")


def hook_entries(program: str) -> list[tuple[str, str | None, dict, str]]:
    """This module's hooks, in guards.hook_entries' shape: the startup routine, the automatic handover, and the
    approvals a helper's permission check reads."""
    from colony import guards

    def hook(event: str, **more) -> dict:
        gate = f'set -- {APPROVALS_LIVE}; [ -f "$1" ] || exit 0; ' if event == "tool" else ""
        return {"type": "command", "command": hook_command(event, program, gate), **more}

    return [("SessionStart", None, hook("start", timeout=guards.HOOK_TIMEOUT), "session-hook start"),
            ("PreCompact", None, hook("compact", timeout=guards.HOOK_TIMEOUT), "session-hook compact"),
            ("SessionEnd", None, hook("end", timeout=guards.HOOK_TIMEOUT), "session-hook end"),
            ("Stop", None, hook("turn", **{"async": True}), "session-hook turn"),
            ("PreToolUse", None, hook("tool", timeout=10), "session-hook tool")]


def register(sub) -> None:
    """cli.py's route to this module: boot, summary, mode, plan, orders and session-hook."""
    p = sub.add_parser("boot", help="the startup routine: orders, handover, project summary, leads, pull requests, "
                                    "cards, decisions and room, then the next step")
    p.add_argument("--offline", action="store_true", help="read nothing from GitHub")
    p.add_argument("--json", action="store_true", help="print the briefing's lines as JSON")
    p.add_argument("--person", help="whose session this is")
    p.set_defaults(run=boot_cmd)
    p = sub.add_parser("summary", help="the project summary, built once and refreshed from what changed")
    p.add_argument("--rebuild", action="store_true", help="build it again from scratch")
    p.add_argument("--json", action="store_true", help="print it as JSON")
    p.set_defaults(run=summary_cmd)
    p = sub.add_parser("mode", help="list the modes, switch one on with one word, switch it off, show or define one")
    p.add_argument("words", nargs="*", metavar="word", help="<name>, off, show <name>, or define <name>")
    p.add_argument("--personal", action="store_true", help="for every session, in your personal profile")
    p.add_argument("--team", action="store_true", help="define: the team's mode, .colony/modes/<name>.toml")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="define: a setting the mode holds")
    p.add_argument("--rule", action="append", metavar="RULE", help="define: a rule the mode holds")
    p.add_argument("--about", help="define: what the mode is for, in one sentence")
    p.add_argument("--person", help="whose profile, when $COLONY_PERSON is not set")
    p.set_defaults(run=mode_cmd)
    p = sub.add_parser("plan", help="request intake: turn one request into task groups with owners and done-when "
                                    "results, and start them")
    p.add_argument("--person", help="whose session this is")
    p.add_argument("--account", metavar="NAME", help=cli.ACCOUNT_HELP)
    p.set_defaults(run=plan_cmd, action=None, of=None, group=None, json=False)
    actions = p.add_subparsers(dest="action", metavar="action")
    a = actions.add_parser("new", help="start a plan for one request")
    a.add_argument("request", help="the request, in quotes, word for word")
    a.add_argument("--show-first", action="store_true", help="show the plan to the person before it starts")
    a.add_argument("--replace", action="store_true", help="replace a plan whose groups aren't done")
    a = actions.add_parser("group", help="add or change one task group")
    a.add_argument("name", help="the group's short name, such as web")
    a.add_argument("--folders", nargs="+", metavar="FOLDER", help="the folders it owns")
    a.add_argument("--done", action="append", metavar="RESULT", help="a done-when result; up to 3")
    a.add_argument("--helpers", type=int, help="how many helpers its lead runs")
    a.add_argument("--draft", action="store_true", help="draft it first, and build only after the person's yes")
    a.add_argument("--talk", action="store_true", help="a talk with the person first, such as a design to agree: it "
                                                       "gets a lead, which builds once the talk turns into work")
    a = actions.add_parser("show", help="the plan and where each group stands")
    a.add_argument("--of", metavar="LEAD", help="another lead's plan on this computer, such as your orchestrator's")
    a.add_argument("--group", help="one group alone")
    a.add_argument("--json", action="store_true", help="print it as JSON")
    a = actions.add_parser("start", help="start the groups: where the repo builds with `colony build`, one build "
                                         "per build group and a lead per talk group; else one lead each for an "
                                         "orchestrator, cards for a lead")
    a.add_argument("--approved", metavar="WORDS", help="the person's yes, word for word, when it is shown first")
    a.add_argument("--dry-run", action="store_true", help="print what it would open, and run nothing")
    a = actions.add_parser("done", help="mark a task group done, and close its lead and helpers")
    a.add_argument("name", help="the group")
    a.add_argument("--force", action="store_true", help="close a session of the group with uncommitted work too")
    a = actions.add_parser("move", help="move a task group's open cards, folders and helpers to another lead")
    a.add_argument("name", help="the group")
    a.add_argument("--to", required=True, metavar="LEAD", help="the lead it moves to, by its name")
    a = actions.add_parser("approve", help="record the person's yes on a group's draft")
    a.add_argument("name", help="the group")
    a.add_argument("words", help="the person's yes, word for word")
    a = actions.add_parser("clarify", help="record one question settled for the request, asked or your default")
    a.add_argument("question", nargs="?", help="the question, such as \"speed means?\"")
    a.add_argument("answer", nargs="?", help="the answer: the person's, or your pick with --default")
    a.add_argument("--default", action="store_true", help="you took your own pick; the person wasn't asked")
    a.add_argument("--skipped", action="store_true", help="the person said to just do it: no question asked")
    a = actions.add_parser("stretch", help="push the request by an order of magnitude, from a measured baseline and "
                                           "with Colony's floors; recorded only with the person's yes")
    a.add_argument("--baseline", metavar="MEASURED", help="the command you ran and what it printed, before the target")
    a.add_argument("--target", metavar="TARGET", help="one number on one axis or one quantifier, such as \"10x less "
                                                      "time to the first preview\"")
    a.add_argument("--floor", action="append", metavar="RULE", help="one more thing that must not break; the "
                                                                    "checks, Journeys, reproductions, budget and "
                                                                    "authority are there already")
    a.add_argument("--proof", metavar="MEASUREMENT", help="what shows the target met; the baseline's measurement by "
                                                         "default")
    a.add_argument("--approved", metavar="WORDS", help="the person's yes, word for word; without it nothing is "
                                                       "recorded")
    for name, parser in actions.choices.items():
        parser.set_defaults(dry_run=False, replace=False, show_first=False, approved=None)
    p = sub.add_parser("orders", help="the standing orders this lead passes its helpers")
    p.add_argument("--publish", action="store_true", help="publish them now for helpers on other computers")
    p.add_argument("--person", help="whose session this is")
    p.set_defaults(run=orders_cmd)
    p = sub.add_parser("session-hook", help="the startup, handover and approvals hooks (Claude Code runs them)")
    p.add_argument("event", choices=HOOK_EVENTS)
    p.set_defaults(run=session_hook)
