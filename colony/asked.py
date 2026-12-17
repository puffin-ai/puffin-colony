"""The person's own words: what the prompt hook keeps of what they type, and the `Asked:` line checked against it
(docs/boot.md#the-persons-words).

- **What is kept, and where.** In a lead or an orchestrator session, the prompt hook keeps each message the person
  typed, never one Colony typed for them (recover.typed_by_person, OPENERS), the last KEEP of them, cut to
  KEPT_CHARS, in ~/.colony/<project>/asked/<session>.json on this computer alone. They never go into the repository, a GitHub
  comment, a shared log or the call log. A message that looks like it holds a secret is not kept.
- **For how long.** A message older than KEEP_SECONDS (48 hours) is deleted the next time any hook or command reads
  or writes the folder: every prompt and session start, and every `Asked:` check.
- **The off switch.** `intake.keep_words = "off"` in a profile: the hook keeps nothing and deletes what it kept, and
  an `Asked:` line is taken on trust, which the plan and its confirmation line say.
- **The check.** `colony plan new`, `colony plan clarify`, `colony plan stretch` and `colony card new` look for the
  lead's quote in the kept messages, after folding case, quotes and spaces. Found, it is the person's: `Asked:`. Not
  found, it is kept as `Asked (lead's words):`, so a paraphrase shows as one and is never refused.

Only the words the lead quotes on a plan or a card leave this computer, as the request always did. Python 3.11+
standard library only.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from colony import cli, wait

KEEP = 20  # the most messages kept per session
KEEP_SECONDS = 48 * 3600  # how long a kept message lives
KEPT_CHARS = 4000  # the longest part of one message kept
FOLDER = "asked"  # ~/.colony/<project>/asked/<session>.json
SETTING = "intake.keep_words"
MIN_WORDS = 3  # a quote shorter than this counts only as a whole message, so "yes" never matches inside another
PHRASES_KEPT = 50  # the phrase matches the session ledger keeps
TYPED, LEADS, TRUST = "typed", "lead", "trust"  # an Asked line's standing: found, not found, or not checked
# A card body's `Asked:` line, or the lead's own words marked so; a bug card's `Report:` line counts as one.
ASKED = re.compile(r"^\W*asked(?P<lead>\s*\(lead'?s words\))?\W*:[ \t]*(?P<words>.*)$", re.I | re.M)
REPORT = re.compile(r"^\W*report\W*:[ \t]*(.*)$", re.I | re.M)
# The first prompts Colony itself types into a lead it opens (cli.LEAD_PROMPT, boot.lead_brief), never kept as the
# person's: a group lead's brief quotes the request and the plan's record lines.
OPENERS = (f"Run `{cli.NAME}` and do what it prints", "You lead one task group of")
QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "`": "'"})


def folder(config: dict) -> Path:
    """The project's folder of kept messages on this computer, ~/.colony/<project>/asked."""
    return wait.state_path(config["project"]["name"], FOLDER).with_suffix("")


def keeping(config: dict) -> bool:
    """Whether the person's typed messages are kept: `intake.keep_words` is not `off` in the merged profile."""
    from colony import profile

    return profile.load(config=config).value(SETTING, "on") != "off"


def fold(text: str) -> str:
    """A text for comparing quotes: lowercase, one kind of quote, one space, and no quotes or stops around it."""
    text = " ".join(str(text or "").translate(QUOTES).lower().split())
    return text.strip(" \"'.!?,;:")


def fresh(entries, now: float) -> list[dict]:
    """The kept entries younger than KEEP_SECONDS, oldest first."""
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("at"), (int, float))
            and isinstance(e.get("text"), str) and now - e["at"] < KEEP_SECONDS]


def forget(config: dict) -> None:
    """Delete every kept message of the project on this computer, as `intake.keep_words = "off"` asks."""
    for path in sorted(folder(config).glob("*.json")) if folder(config).is_dir() else []:
        path.unlink(missing_ok=True)


def kept(config: dict, now: float | None = None) -> list[dict]:
    """Every kept message of the project's lead and orchestrator sessions on this computer, oldest first. A file
    that holds an expired message is written again without it, and one left empty is deleted."""
    now = time.time() if now is None else now
    found = []
    for path in sorted(folder(config).glob("*.json")) if folder(config).is_dir() else []:
        held = wait.read_json(path, [])
        held = held if isinstance(held, list) else []
        alive = fresh(held, now)
        if not alive:
            path.unlink(missing_ok=True)
        elif len(alive) != len(held):
            wait.write_json(path, alive)
        found += alive
    return sorted(found, key=lambda e: e["at"])


def keep(config: dict, event: dict, now: float | None = None) -> None:
    """The prompt hook's part: keep the message the person typed in a lead or an orchestrator session, with the
    request-intake phrases it holds (boot.phrases), and drop what has expired. It keeps nothing, and deletes what it
    kept, when `intake.keep_words` is off."""
    from colony import boot, profile, recover

    name = recover.session_name()
    if not name or not cli.lead_named(name):
        return
    if not keeping(config):
        forget(config)
        return
    now = time.time() if now is None else now
    kept(config, now)  # every other session's expired messages go too
    prompt = str(event.get("prompt") or "")
    if event.get("hook_event_name") == "SessionStart" or not prompt.strip() or not recover.typed_by_person(prompt) \
            or prompt.lstrip().startswith(OPENERS) or profile.looks_secret(prompt):
        return
    path = folder(config) / f"{name}.json"
    held = wait.read_json(path, [])
    entry = {"at": now, "text": prompt.strip()[:KEPT_CHARS]}
    if said := boot.phrases(prompt):
        entry["phrases"] = said
    wait.write_json(path, [*fresh(held if isinstance(held, list) else [], now), entry][-KEEP:])


def note_phrases(config: dict, said: list[str], now: float | None = None) -> None:
    """Add the request-intake phrases the person's message held, by their kind alone, to this session's ledger
    file, so a count shows how often each part runs. The message itself is never written there."""
    from colony import recover

    name = recover.session_name()
    if not said or not name:
        return
    at = time.time() if now is None else now

    def change(entry: dict) -> None:
        old = [p for p in entry.get("phrases") or [] if isinstance(p, dict)]
        entry["phrases"] = [*old, *({"phrase": kind, "at": at} for kind in said)][-PHRASES_KEPT:]

    recover.update(config["project"]["name"], name, change)


@dataclass
class Asked:
    """The words a lead quoted as the person's, and their standing: TYPED, found in a kept message (its time in
    `at`, its phrases in `phrases`); LEADS, not found; or TRUST, not checked, with keeping off."""

    words: str
    status: str
    at: float | None = None
    phrases: tuple = ()

    def line(self, label: str = "Asked") -> str:
        """The record line, such as `Asked: "Make Local faster"` or `Asked (lead's words): "…"`."""
        mark = " (lead's words)" if self.status == LEADS else ""
        return f"{label}{mark}: \"{self.words}\""

    def said(self) -> str:
        """Where the words stand, in one clause for the lead."""
        if self.status == TYPED:
            return f"found in what the person typed at {time.strftime('%H:%M', time.localtime(self.at))}"
        if self.status == TRUST:
            return (f"taken on trust: Colony keeps no copy of what the person types ({SETTING} is off), so it can't "
                    "check them")
        return (f"not found in what the person typed in the last {KEEP_SECONDS // 3600} hours, so it is kept as "
                "your words, `Asked (lead's words):`; quote their message exactly when you can")


def check(config: dict, words: str, now: float | None = None) -> Asked:
    """The standing of words a lead quotes as the person's: found in a kept message, as a whole message or a part
    of at least MIN_WORDS words; not found; or not checked when keeping is off."""
    words = " ".join(str(words or "").split()).strip().strip("\"").strip()
    if not keeping(config):
        return Asked(words, TRUST)
    quote = fold(words)
    for entry in reversed(kept(config, now)):
        text = fold(entry["text"])
        if quote and (quote == text or (len(quote.split()) >= MIN_WORDS and quote in text)):
            return Asked(words, TYPED, entry["at"], tuple(entry.get("phrases") or ()))
    return Asked(words, LEADS)


def card_line(config: dict, body: str, words: str = "", plan: dict | None = None) -> tuple[str, list[str]]:
    """A card body with its `Asked:` line checked, and the notes `colony card new` prints. `words`, from --asked,
    becomes the line, in place of one the body has; else the body's own line is checked, and marked as the lead's
    words when it isn't the person's; else a bug card's `Report:` line stands for it; else the lead's open plan's
    line is copied in. A card with none gets a note saying what to add, never a refusal."""
    found = ASKED.search(body or "")
    if words.strip():
        asked = check(config, words)
        body = ASKED.sub("", body, count=1).lstrip("\n") if found else body
    elif found and not found["lead"]:
        asked = check(config, found["words"])
        body = ASKED.sub("", body, count=1).lstrip("\n")
    elif found or REPORT.search(body or ""):
        return body, []
    elif plan and plan.get("asked", {}).get("words"):
        held = plan["asked"]
        asked = Asked(held["words"], held.get("status", LEADS), held.get("at"))
        return f"{asked.line()}\n{body}", [f"{asked.line()}: copied from the plan of {plan.get('lead', 'this lead')}."]
    else:
        return body, ["note: this card has no `Asked:` line: add `--asked \"<the person's words>\"`, so the reviewer "
                      "checks the change against what they asked."]
    note = [] if asked.status == TYPED else [f"note: {asked.line()}: {asked.said()}."]
    return f"{asked.line()}\n{body}", note
