"""colony board: the GitHub Project the cards live on, with five fields per card: Status, Lead, Helper, Size and
Last update.

`colony board init` makes the project from the repo's owner, titled `Colony: <project name>`, links it to the repo
and adds the five fields, keeping every field and option already there. `colony board set <card> field=value ...` adds
the card's issue to the board, sets the fields and stamps Last update; it refuses any other field, such as an old
board's State. `[board] number` in colony.toml names another project. The lead's wait reads the board for stale cards
through `cycle.stale_lines`, and `colony tidy` counts, closes and archives cards through `items`. Every computer's gh
login needs the project scope: `gh auth refresh -s project`.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from colony import cli, portable, wait

STATUS = ("To do", "In progress", "In review", "Done")
# Words agents give for a Status the board names otherwise, such as `Status=Ready` when a lead hands out a card or
# `Status=Blocked` when one stalls, squashed, with the option each sets: a card that waits on something stays In
# progress, and says why with an intent or a `blocked:` line (#384).
STATUS_WORDS = {
    **dict.fromkeys(("ready", "todo", "backlog", "open", "new", "queued"), "To do"),
    **dict.fromkeys(("blocked", "waiting", "onhold", "held", "doing", "working", "started", "active", "building",
                     "wip"), "In progress"),
    **dict.fromkeys(("review", "reviewing"), "In review"),
    **dict.fromkeys(("closed", "merged", "complete", "completed", "finished", "shipped"), "Done"),
}
STALLED = {"blocked", "waiting", "onhold", "held"}
SIZES = ("S", "M", "L")
DONE = "Done"
# The only fields the board holds, with their options, or None for a text field. The lead sets Status, Lead, Helper
# and Size, and every `colony board set` stamps Last update, so a helper's progress is a stamp that wakes no one.
FIELDS = {"Status": STATUS, "Lead": None, "Helper": None, "Size": SIZES, "Last update": None}
LAST_UPDATE = "Last update"
OWED = "owed-marks"  # the board marks GitHub's rate limit held back from `colony take` (owe)
UPDATE_FORMAT = "%Y-%m-%d %H:%M UTC"
READ_FORMATS = (UPDATE_FORMAT, "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ")
COLORS = ("GRAY", "BLUE", "YELLOW", "GREEN", "ORANGE", "RED", "PINK", "PURPLE")
SCOPE_HINT = " (the gh login needs the project scope: gh auth refresh -s project)"

FIELDS_QUERY = """query($id: ID!) { node(id: $id) { ... on ProjectV2 { fields(first: 50) { nodes {
  ... on ProjectV2FieldCommon { id name dataType }
  ... on ProjectV2SingleSelectField { options { id name color description } }
} } } } }"""

ITEMS_QUERY = """query($id: ID!, $cursor: String) { node(id: $id) { ... on ProjectV2 {
  items(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { id
    content { ... on Issue { number url state stateReason title body updatedAt closedAt }
              ... on PullRequest { number url state title updatedAt closedAt } }
    fieldValues(first: 30) { nodes {
      ... on ProjectV2ItemFieldTextValue { text field { ... on ProjectV2FieldCommon { name } } }
      ... on ProjectV2ItemFieldSingleSelectValue { name field { ... on ProjectV2FieldCommon { name } } }
    } } } } } } }"""

CARD_ITEM_QUERY = """query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) {
  issue(number: $number) { projectItems(first: 20) { nodes { id isArchived project { id }
    fieldValues(first: 30) { nodes {
      ... on ProjectV2ItemFieldTextValue { text field { ... on ProjectV2FieldCommon { id } } }
      ... on ProjectV2ItemFieldSingleSelectValue { optionId field { ... on ProjectV2FieldCommon { id } } }
    } } } } } } }"""


def utcnow() -> datetime:
    """The time now, in UTC; tests replace it."""
    return datetime.now(timezone.utc)


def squash(text: str) -> str:
    """A field or option name compared loosely: lowercase, without spaces, dashes or underscores, so `last_update`
    names Last update and `Todo` matches To do."""
    return re.sub(r"[\s_-]+", "", text.lower())


def stamp(at: datetime) -> str:
    """A Last update value, such as `2026-11-05 14:05 UTC`."""
    return at.astimezone(timezone.utc).strftime(UPDATE_FORMAT)


def read_stamp(text: str) -> datetime | None:
    """A Last update value as a UTC time, or None when it is empty or unreadable."""
    for form in READ_FORMATS:
        try:
            return datetime.strptime(text.strip(), form).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def title(config: dict) -> str:
    """The board's title: `[board] title`, else `Colony: <project name>`."""
    own = config.get("board", {}).get("title")
    return own if isinstance(own, str) and own.strip() else f"{cli.NAME.capitalize()}: {config['project']['name']}"


def owner(config: dict) -> str:
    """The login that owns the repo, and so the board."""
    return config["project"]["repo"].split("/")[0]


def scope_hint(error: str) -> str:
    """SCOPE_HINT, unless the error is GitHub's rate limit (wait.gh_gate): the hint on one sent a lead whose token
    already had the project scope to refresh it (#505)."""
    return "" if re.search(r"rate.?limit", error, re.I) else SCOPE_HINT


def _gh(*args: str) -> str:
    """One gh call for the board, whose error names the project scope it needs, unless it is a rate limit."""
    try:
        return wait.gh(*args)
    except cli.ColonyError as e:
        raise cli.ColonyError(f"{e}{scope_hint(str(e))}") from None


def _gh_json(*args: str):
    """One gh read for the board whose answer is JSON (wait.gh_json), its error naming the project scope as _gh's."""
    try:
        return wait.gh_json(*args)
    except cli.ColonyError as e:
        raise cli.ColonyError(f"{e}{scope_hint(str(e))}") from None


def graphql(query: str, **variables: str) -> dict:
    """Run one GraphQL query or mutation through gh and return its data."""
    args = ["api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        args += ["-f", f"{name}={value}"]
    answer = _gh_json(*args)
    if not isinstance(answer, dict) or answer.get("errors") or "data" not in answer:
        said = json.dumps(answer)
        raise cli.ColonyError(f"GitHub refused a board query: {said[:200]}{scope_hint(said)}")
    return answer["data"]


# What every board command read first, again and again: which project the board is and which fields it has. Neither
# changes when a card does, so this computer keeps each for KEEP_BOARD seconds (kept), past the writes that drop the
# read copies (wait.cached_read). In the trial of 2026-12-17 the two were 73 of a batch's 614 calls.
KEEP_BOARD = 3600
KEPT = "board"  # the folder under wait.gh_home() that holds them


def kept_path(key: str) -> Path:
    """The file that keeps one board read, by its key."""
    return wait.gh_home() / KEPT / f"{hashlib.sha1(key.encode()).hexdigest()}.json"


def kept(key: str):
    """A board read this computer kept under KEEP_BOARD seconds ago (keep), else None. Only with wait.GH_SHARED, as
    the read copies."""
    if not wait.GH_SHARED:
        return None
    entry = wait.read_json(kept_path(key), None)
    if not isinstance(entry, dict) or not isinstance(entry.get("at"), (int, float)) or "value" not in entry:
        return None
    return entry["value"] if time.time() - entry["at"] < KEEP_BOARD else None


def keep(key: str, value) -> None:
    """Keep a board read for the other commands on this computer (kept)."""
    if wait.GH_SHARED:
        wait.note_json(kept_path(key), {"at": time.time(), "value": value})


def forget(*keys: str) -> None:
    """Drop kept board reads, so the next command reads them from GitHub: after `board init` changed the fields, or a
    write that failed, which may have used a field or a board that is gone."""
    for key in keys:
        with contextlib.suppress(OSError):
            kept_path(key).unlink()


def board_key(config: dict) -> str:
    """The key the board's own identity is kept under (find_board): its owner and number, else its title."""
    return f"board {owner(config)} {config.get('board', {}).get('number') or title(config)}"


def find_board(config: dict) -> dict | None:
    """The board as {number, id, url}: the project `[board] number` names, else the owner's open project with the
    board's title, else None. A board found is kept for the other commands here (kept)."""
    if found := kept(board_key(config)):
        return found
    login, number = owner(config), config.get("board", {}).get("number")
    board = None
    if number:
        found = _gh_json("project", "view", str(number), "--owner", login, "--format", "json")
        board = {"number": found["number"], "id": found["id"], "url": found.get("url", "")}
    else:
        listed = _gh_json("project", "list", "--owner", login, "--format", "json", "--limit", "200")
        board = next(({"number": project["number"], "id": project["id"], "url": project.get("url", "")}
                      for project in listed.get("projects", [])
                      if project.get("title") == title(config) and not project.get("closed")), None)
    if board is not None:
        keep(board_key(config), board)
    return board


def need_board(config: dict) -> dict:
    """The board, or an error that says to make it."""
    board = find_board(config)
    if board is None:
        raise cli.ColonyError(f"this repo has no board yet: run `{cli.NAME} board init`")
    return board


def fields(board: dict, fresh: bool = False) -> dict[str, dict]:
    """The board's fields by squashed name, each with its id, name, dataType and, for a single select, its options:
    the copy this computer kept (kept), unless `fresh`, else one read, which is kept."""
    key = f"fields {board['id']}"
    if not fresh and isinstance(found := kept(key), dict):
        return found
    nodes = graphql(FIELDS_QUERY, id=board["id"])["node"]["fields"]["nodes"]
    found = {squash(node["name"]): node for node in nodes if node and node.get("name")}
    keep(key, found)
    return found


def _option(opt: dict) -> str:
    """One single-select option as a GraphQL input literal."""
    known = f"id: {json.dumps(opt['id'])}, " if opt.get("id") else ""
    return (f"{{{known}name: {json.dumps(opt['name'])}, color: {opt['color']}, "
            f"description: {json.dumps(opt.get('description') or '')}}}")


def ensure_options(field: dict, wanted: tuple[str, ...]) -> bool:
    """Give a single-select field each wanted option, in order and spelled as wanted, and return whether it changed.

    An option already there keeps its id, color and description, so no card loses its value, and an option the
    list doesn't name stays at the end.
    """
    have = field.get("options") or []
    if [opt["name"] for opt in have[:len(wanted)]] == list(wanted):
        return False
    options, used = [], set()
    for i, name in enumerate(wanted):
        old = next((opt for opt in have if squash(opt["name"]) == squash(name) and opt["id"] not in used), None)
        if old:
            used.add(old["id"])
        options.append({**(old or {"color": COLORS[i % len(COLORS)], "description": ""}), "name": name})
    options += [opt for opt in have if opt["id"] not in used]
    mutation = ("mutation($field: ID!) { updateProjectV2Field(input: {fieldId: $field, singleSelectOptions: ["
                + ", ".join(_option(opt) for opt in options) + "]}) { projectV2Field { ... on ProjectV2FieldCommon "
                "{ id } } } }")
    graphql(mutation, field=field["id"])
    return True


def items(board: dict) -> list[dict]:
    """Every item on the board: its id, issue number, url, state (OPEN or CLOSED), stateReason (COMPLETED or
    NOT_PLANNED for a closed issue), title, body, updatedAt and closedAt, and its fields by squashed name. The body
    holds a card's `Folders:`, `Files:` and `Waits for:` lines (cards.py)."""
    found, cursor = [], None
    while True:
        page = graphql(ITEMS_QUERY, id=board["id"], **({"cursor": cursor} if cursor else {}))["node"]["items"]
        for node in page["nodes"]:
            content = node.get("content") or {}
            values = {squash(value["field"]["name"]): value.get("text", value.get("name")) or ""
                      for value in (node.get("fieldValues") or {}).get("nodes") or []
                      if value and (value.get("field") or {}).get("name")}
            found.append({"id": node["id"], "number": content.get("number"), "url": content.get("url", ""),
                          "state": content.get("state", ""), "stateReason": content.get("stateReason") or "",
                          "title": content.get("title", ""), "body": content.get("body") or "",
                          "updatedAt": content.get("updatedAt", ""), "closedAt": content.get("closedAt", ""),
                          "fields": values})
        if not page["pageInfo"]["hasNextPage"]:
            return found
        cursor = page["pageInfo"]["endCursor"]


def init(config: dict, args) -> int:
    """`colony board init`: make the board, or find it, and give it every field with its options."""
    login, name, repo = owner(config), title(config), config["project"]["repo"]
    forget(board_key(config))  # init reads the board as GitHub has it now, never a kept copy
    board = find_board(config)
    made = board is None
    if made:
        created = json.loads(_gh("project", "create", "--owner", login, "--title", name, "--format", "json"))
        board = {"number": created["number"], "id": created["id"], "url": created.get("url", "")}
        _gh("project", "link", str(board["number"]), "--owner", login, "--repo", repo.split("/", 1)[-1])
    have, added, changed = fields(board, fresh=True), [], []
    for field, options in FIELDS.items():
        found = have.get(squash(field))
        if found is None:
            cmd = ["project", "field-create", str(board["number"]), "--owner", login, "--name", field,
                   "--data-type", "SINGLE_SELECT" if options else "TEXT"]
            _gh(*cmd, *(["--single-select-options", ",".join(options)] if options else []))
            added.append(field)
        elif options and found.get("dataType") == "SINGLE_SELECT" and ensure_options(found, options):
            changed.append(field)
    forget(f"fields {board['id']}")  # init may have changed them, so every command reads them again
    print(f"{'made' if made else 'found'} the board {name}: {board['url']}")
    print(f"fields added: {', '.join(added) or 'none'}; options added: {', '.join(changed) or 'none'}")
    return 0


def parse_pairs(pairs: list[str]) -> list[tuple[str, str]]:
    """Read `field=value` arguments as (field, value) pairs; an empty value clears the field."""
    parsed = []
    for pair in pairs:
        field, sep, value = pair.partition("=")
        if not sep or not field.strip():
            raise cli.ColonyError(f"{pair!r} is not field=value, such as Helper=builder-2")
        parsed.append((field.strip(), " ".join(value.split())))
    return parsed


def status_option(value: str, helper: bool = False) -> tuple[str, str]:
    """The Status option a value names, and a note saying which it set, "" when the value is an option or a word
    STATUS_WORDS doesn't know. A To do word, such as Ready, sets In progress when the same call gives the card a
    helper, `helper`, since a card with a helper is being built."""
    word = squash(value)
    option = STATUS_WORDS.get(word)
    if option is None or any(squash(name) == word for name in STATUS):
        return value, ""
    why = ", and the card says why it waits with `colony intent holding` or a `blocked:` line" if word in STALLED \
        else ""
    if helper and option == STATUS[0]:
        option, why = STATUS[1], ", since the same call gives the card a helper"
    return option, f"the board has no Status {value!r}, so it sets {option}{why}"


def edit_args(board: dict, item: str, field: dict, value: str) -> list[str]:
    """The `gh project item-edit` arguments that set one field of one item, or clear it for an empty value."""
    cmd = ["project", "item-edit", "--project-id", board["id"], "--id", item, "--field-id", field["id"]]
    if not value:
        return [*cmd, "--clear"]
    if field.get("dataType") == "SINGLE_SELECT":
        options = field.get("options") or []
        match = next((opt for opt in options if squash(opt["name"]) == squash(value)), None)
        if match is None:
            names = ", ".join(opt["name"] for opt in options)
            raise cli.ColonyError(f"{field['name']} has no option {value!r}: choose from {names}")
        return [*cmd, "--single-select-option-id", match["id"]]
    if field.get("dataType") == "TEXT":
        return [*cmd, "--text", value]
    raise cli.ColonyError(f"{field['name']} is a {field.get('dataType')} field; {cli.NAME} sets text and options")


def edits_mutation(board: dict, item: str, writes: list[tuple[dict, str]]) -> str:
    """One GraphQL mutation that sets or clears each of an item's fields in `writes`, one aliased field each, so a
    card's Status, Lead, Size and Last update cost GitHub one request instead of four `gh project item-edit` calls."""
    head = f"projectId: {json.dumps(board['id'])}, itemId: {json.dumps(item)}"
    parts = []
    for i, (field, value) in enumerate(writes):
        target = f"{head}, fieldId: {json.dumps(field['id'])}"
        if not value:
            parts.append(f"f{i}: clearProjectV2ItemFieldValue(input: {{{target}}}) {{ projectV2Item {{ id }} }}")
            continue
        args = edit_args(board, item, field, value)
        given = f"singleSelectOptionId: {json.dumps(args[-1])}" if args[-2] == "--single-select-option-id" else \
            f"text: {json.dumps(args[-1])}"
        parts.append(f"f{i}: updateProjectV2ItemFieldValue(input: {{{target}, value: {{{given}}}}}) "
                     "{ projectV2Item { id } }")
    return "mutation { " + " ".join(parts) + " }"


def set_fields(config: dict, card: int, pairs: list[tuple[str, str]], found: dict | None = None,
               new: bool = False) -> list[tuple[str, str]]:
    """Add the card's issue to the board and set each field, Last update to now unless given; return what was set.

    Every name and value is checked before the first write, so a typo changes nothing. `found` is the board when the
    caller read it already, and `new` says the issue was made a moment ago, so it is on no board and its item is not
    read first. One field that changes is one `gh project item-edit`; several go in one mutation (edits_mutation).
    """
    now = utcnow()
    helper = any(squash(field) == "helper" and value for field, value in pairs)
    notes, stamped = [], []
    for field, value in pairs:
        if squash(field) == squash(LAST_UPDATE) and value == "now":
            value = stamp(now)
        elif squash(field) == "status" and value:
            value, note = status_option(value, helper)
            notes += [note] if note else []
        stamped.append((field, value))
    pairs = stamped
    if not any(squash(field) == squash(LAST_UPDATE) for field, _ in pairs):
        pairs.append((LAST_UPDATE, stamp(now)))
    known = {squash(field) for field in FIELDS}
    unknown = [field for field, _ in pairs if squash(field) not in known]
    if unknown:
        raise cli.ColonyError(f"the board has no field {unknown[0]!r}: choose from {', '.join(FIELDS)}")
    board = found or need_board(config)
    copy = kept(f"fields {board['id']}")
    try:
        checked = checked_fields(board, pairs, copy if isinstance(copy, dict) else fields(board))
    except cli.ColonyError:  # a kept copy may be older than an option or field `board init` added since
        if not isinstance(copy, dict):
            raise
        checked = checked_fields(board, pairs, fields(board, fresh=True))
    url = f"https://github.com/{config['project']['repo']}/issues/{card}"
    try:
        item, held = ("", None) if new else card_item(config, board, card)
        if not item:  # an added item may be one the archive gives back with its old values, so each field is written
            item = json.loads(_gh("project", "item-add", str(board["number"]), "--owner", owner(config), "--url",
                                  url, "--format", "json"))["id"]
        writes = [(field, value) for field, value in checked if held is None
                  or held.get(field["id"], "") != (edit_args(board, item, field, value)[-1] if value else "")]
        if len(writes) == 1:
            _gh(*edit_args(board, item, *writes[0]))
        elif writes:
            graphql(edits_mutation(board, item, writes))
    except cli.ColonyError:  # the kept board or fields may be gone: the next command reads them again
        forget(board_key(config), f"fields {board['id']}")
        raise
    for note in notes:  # only once every write went through, so a refused call never claims to have set a Status
        print(f"{cli.NAME}: {note}", file=sys.stderr)
    return [(field["name"], value) for field, value in checked]


def checked_fields(board: dict, pairs: list[tuple[str, str]], have: dict[str, dict]) -> list[tuple[dict, str]]:
    """Each (field, value) pair with the board's field for it, every name and value checked before any write, so a
    typo changes nothing; raises on a field the board lacks or a value it has no option for."""
    missing = [field for field, _ in pairs if squash(field) not in have]
    if missing:
        raise cli.ColonyError(f"the board lacks the field {missing[0]!r}: run `{cli.NAME} board init`")
    checked = [(have[squash(field)], value) for field, value in pairs]
    for field, value in checked:
        edit_args(board, "", field, value)
    return checked


@contextlib.contextmanager
def owed_lock(config: dict):
    """Hold the owed marks' file lock, so a take saving one and a wait sending them never lose either."""
    lock = wait.state_path(config["project"]["name"], OWED).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as handle, portable.lock(handle):
        yield


def owed(config: dict) -> dict[int, list[list[str]]]:
    """The board marks this computer owes, {card: [[field, value], ...]}: each one `colony take` saved while
    GitHub's rate limit held (owe), until a wait sends it (send_owed)."""
    held = wait.read_json(wait.state_path(config["project"]["name"], OWED), {})
    return {int(card): pairs for card, pairs in held.items() if card.isdigit() and isinstance(pairs, list)} \
        if isinstance(held, dict) else {}


def owe(config: dict, card: int, pairs: list[tuple[str, str]]) -> None:
    """Save card `card`'s mark for the next wait to send: `colony take` was refused 16 times in one batch while a
    rate limit held its writes back, though its checks had passed (puffin-colony #507)."""
    with owed_lock(config):
        held = owed(config) | {int(card): [list(pair) for pair in pairs]}
        wait.write_json(wait.state_path(config["project"]["name"], OWED), {str(n): p for n, p in held.items()})


def send_owed(config: dict) -> int:
    """Set each owed mark on the board, oldest first, and return how many went. The first refused stays, with every
    later one, for the next wait poll. It never raises."""
    sent = []
    try:
        with owed_lock(config):
            held = owed(config)
            for card, pairs in held.items():
                try:
                    set_fields(config, card, [tuple(pair) for pair in pairs])
                except cli.ColonyError as e:
                    print(f"{cli.NAME}: #{card}'s board mark waits for the next try: {e}", file=sys.stderr)
                    break
                sent.append(card)
            if sent:
                wait.write_json(wait.state_path(config["project"]["name"], OWED),
                                {str(n): p for n, p in held.items() if n not in sent})
    except (OSError, ValueError) as e:
        print(f"{cli.NAME}: the owed board marks were not sent: {e}", file=sys.stderr)
    return len(sent)


def card_item(config: dict, board: dict, card: int) -> tuple[str, dict[str, str] | None]:
    """The card's item on the board, by one read, and the value each of its fields holds by field id: a text, or a
    single select's option id. ("", None) when the card is not on the board, or only in its archive. Each board write
    used to add the card first, a write even when it was there, and with the field writes that changed nothing these
    spent the login's writes until `colony card` and `colony take` were refused (puffin-colony #272)."""
    repo_owner, name = config["project"]["repo"].split("/", 1)
    answer = _gh_json("api", "graphql", "-f", f"query={CARD_ITEM_QUERY}", "-f", f"owner={repo_owner}",
                      "-f", f"name={name}", "-F", f"number={card}")
    issue = ((answer.get("data") or {}).get("repository") or {}).get("issue") or {}
    for node in (issue.get("projectItems") or {}).get("nodes") or []:
        if node and not node.get("isArchived") and (node.get("project") or {}).get("id") == board["id"]:
            values = (node.get("fieldValues") or {}).get("nodes") or []
            return node["id"], {value["field"]["id"]: value.get("text", value.get("optionId")) or ""
                                for value in values if value and (value.get("field") or {}).get("id")}
    return "", None


def set_command(config: dict, args) -> int:
    """`colony board set <card> field=value ...`: set a card's fields on the board. A helper that sets its card's
    fields has taken that card's start line, so its acknowledgement goes too (wait.session_acted)."""
    done = set_fields(config, args.card, parse_pairs(args.pairs))
    print(f"#{args.card} " + ", ".join(f"{field}={value or '(cleared)'}" for field, value in done))
    wait.session_acted(config, args.card)
    return 0


def field_value(item: dict, field: str) -> str:
    """One field's value on a board item, or "" when it has none."""
    return item["fields"].get(squash(field), "")


def is_open_card(item: dict) -> bool:
    """Whether a board item is an open card: its issue is open and its Status is not Done."""
    return item.get("state") in ("", "OPEN") and squash(field_value(item, "Status")) != squash(DONE)


def last_touched(item: dict) -> datetime | None:
    """When a card last changed: its Last update, else its issue's own last change, else None."""
    stamped = read_stamp(field_value(item, LAST_UPDATE))
    if stamped is not None:
        return stamped
    try:
        return datetime.fromisoformat(item["updatedAt"].replace("Z", "+00:00")) if item.get("updatedAt") else None
    except ValueError:
        return None


def archive(config: dict, board: dict, item: str) -> None:
    """Archive one item off the board. It stays in the project's archive, and its issue is untouched."""
    _gh("project", "item-archive", str(board["number"]), "--owner", owner(config), "--id", item)


def card_number(value: str) -> int:
    """A card's issue number, such as 12 or #12."""
    if not value.lstrip("#").isdigit():
        raise argparse.ArgumentTypeError(f"{value!r} is not a card number, such as 12")
    return int(value.lstrip("#"))


def add_commands(sub) -> None:
    """cli.py's route to this module: `colony board init` and `colony board set`."""
    p = sub.add_parser("board", help="the GitHub Project the cards live on: init, or set a card's fields")
    board_sub = p.add_subparsers(dest="board_command", metavar="board-command", required=True)
    q = board_sub.add_parser("init", help="make the board from the repo's owner, with its fields")
    q.set_defaults(run=init)
    q = board_sub.add_parser("set", help="set a card's fields, such as Helper=builder-2; it also stamps Last update")
    q.add_argument("card", type=card_number, help="the card's issue number")
    q.add_argument("pairs", nargs="+", metavar="field=value",
                   help=f"fields: {', '.join(FIELDS)}; an empty value clears one, and Last update=now stamps it")
    q.set_defaults(run=set_command)
