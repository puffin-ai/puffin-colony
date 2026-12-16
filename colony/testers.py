"""The registry of the test accounts and fixtures a person prepared, which testers and leads reuse.

`.colony/fixtures.toml` lists the test accounts and the fixtures, such as seeded data or a sandbox, that a person
prepared, by reference only: what each one is, where it lives, its login name, and where its secret is kept, never the
secret itself (looks_secret refuses one). `colony fixtures` lists them, `colony fixtures add` records one, and `colony
fixtures remove` drops one. Testers and leads read it before they ask for anything, and `colony needs` refuses to ask
the person for a test account or test data while the registry holds some (check_question), unless `--new-fixture`
says the registry lacks what is needed.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from colony import board, cli

REGISTRY = "fixtures.toml"
TABLES = {"account": "accounts", "fixture": "fixtures"}
KEYS = ("what", "where", "login", "secret_at", "how", "note", "by", "added")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
HEADER = """\
# The test accounts and fixtures a person prepared, which testers and leads reuse before they ask for new ones.
# References only: what each one is, where it lives, its login name, and where its secret is kept, such as a
# password manager's entry. Never a password, a token or any other secret. `colony fixtures add` writes this file.
"""
# A question for the person about test accounts or test data, which the registry may answer already.
FIXTURE_QUESTION = re.compile(r"\btest(?:ing)?[\s-]+(?:accounts?|users?|logins?|data|fixtures?|cards?|"
                              r"environments?|credentials?)\b|\bfixtures?\b|\bseed(?:ed)?\s+data\b|\bsandbox\b", re.I)


# The registry of test accounts and fixtures


def registry_path(root: Path | None = None) -> Path:
    """The registry, .colony/fixtures.toml at the top of the repo."""
    return (root or cli.repo_root()) / cli.DIR / REGISTRY


def read_registry(path: Path | None = None) -> dict[str, dict[str, dict]]:
    """The registry as {"accounts": {name: entry}, "fixtures": {name: entry}}, empty when there is no file."""
    path = path or registry_path()
    found: dict[str, dict[str, dict]] = {table: {} for table in TABLES.values()}
    if not path.exists():
        return found
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise cli.ColonyError(f"{path}: {e}") from None
    for table in TABLES.values():
        for name, entry in (data.get(table) or {}).items():
            if isinstance(entry, dict):
                found[table][name] = {key: str(value) for key, value in entry.items() if key in KEYS}
    return found


def write_registry(data: dict[str, dict[str, dict]], path: Path | None = None) -> None:
    """Write the registry, each entry's keys in KEYS order, as TOML basic strings."""
    path = path or registry_path()
    lines = [HEADER]
    for table in TABLES.values():
        for name in sorted(data.get(table, {})):
            lines.append(f"[{table}.{name}]")
            lines += [f"{key} = {json.dumps(data[table][name][key], ensure_ascii=False)}" for key in KEYS
                      if data[table][name].get(key)]
            lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip("\n") + "\n", newline="\n")


def looks_secret(text: str) -> str | None:
    """What in a value looks like a secret, named and never shown (profile.looks_secret)."""
    from colony import profile

    return profile.looks_secret(text)


def entry_text(name: str, entry: dict) -> str:
    """One registry entry in a line, such as `staging-admin: an admin on staging; login: qa@example.test`."""
    parts = [entry.get("what", "")]
    for key, label in (("where", "where"), ("login", "login"), ("secret_at", "secret kept in"), ("how", "how"),
                       ("note", "note")):
        if entry.get(key):
            parts.append(f"{label}: {entry[key]}")
    return f"{name}: " + "; ".join(part for part in parts if part)


def registry_lines(data: dict[str, dict[str, dict]]) -> list[str]:
    """The registry as `colony fixtures` prints it, or one line saying it is empty."""
    lines = []
    for kind, table in TABLES.items():
        entries = data.get(table, {})
        if entries:
            lines.append(f"Test {table} ({len(entries)}):" if kind == "account" else f"Fixtures ({len(entries)}):")
            lines += [f"- {entry_text(name, entries[name])}" for name in sorted(entries)]
    return lines or [f"No test account or fixture is recorded yet: when the person prepares one, record it with "
                     f"`{cli.NAME} fixtures add`."]


def names(data: dict[str, dict[str, dict]]) -> list[str]:
    """Every entry's name, accounts first."""
    return [name for table in TABLES.values() for name in sorted(data.get(table, {}))]


def check_question(question: str, root: Path | None = None) -> None:
    """Refuse a question for the person about test accounts or test data while the registry holds some, so a lead
    reuses what the person prepared instead of asking again; `colony needs --new-fixture` asks anyway."""
    if not FIXTURE_QUESTION.search(question or ""):
        return
    try:
        data = read_registry(registry_path(root))
    except cli.ColonyError:
        return
    held = names(data)
    if held:
        raise cli.ColonyError(f"the person prepared test accounts and fixtures already: {', '.join(held)}. Read them "
                              f"with `{cli.NAME} fixtures` and reuse one; when none fits, ask again with --new-fixture, "
                              "and say what the registry lacks")


def fixtures_list(config: dict, args) -> int:
    """`colony fixtures [list] [--json]`: the test accounts and fixtures the person prepared."""
    data = read_registry()
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    print("\n".join(registry_lines(data)))
    return 0


def fixtures_add(config: dict, args) -> int:
    """`colony fixtures add account|fixture <name> --what … [--where …] [--login …] [--secret-at …] [--how …]
    [--note …]`: record one, or replace the one with that name. It refuses anything that looks like a secret."""
    if not NAME.fullmatch(args.name):
        raise cli.ColonyError(f"{args.name!r} is not a name: letters, digits, dashes and underscores, such as "
                              "staging-admin")
    values = {"what": args.what, "where": args.where, "login": args.login, "secret_at": args.secret_at,
              "how": args.how, "note": args.note}
    entry = {key: " ".join(str(value).split()) for key, value in values.items() if value and str(value).strip()}
    if not entry.get("what"):
        raise cli.ColonyError("say what it is with --what, such as --what \"an admin account on staging\"")
    for key, value in entry.items():
        if found := looks_secret(value):
            raise cli.ColonyError(f"--{key.replace('_', '-')} holds what looks like {found}, and the registry never "
                                  "holds a secret: name where the secret is kept with --secret-at instead")
    try:
        entry["by"] = cli.person_of(config, args)
    except cli.ColonyError:
        pass
    entry["added"] = board.utcnow().strftime("%Y-%m-%d")
    path = registry_path()
    data = read_registry(path)
    table = TABLES[args.kind]
    other = next((t for t in TABLES.values() if t != table and args.name in data[t]), None)
    if other:
        raise cli.ColonyError(f"{args.name} is one of the {other} already: remove it first, or pick another name")
    replaced = args.name in data[table]
    data[table][args.name] = entry
    write_registry(data, path)
    print(f"{'updated' if replaced else 'recorded'} {args.kind} {entry_text(args.name, entry)}")
    print(f"Commit {cli.DIR}/{REGISTRY} with your next change, so every computer reads it.")
    return 0


def fixtures_remove(config: dict, args) -> int:
    """`colony fixtures remove <name>`: drop one entry."""
    path = registry_path()
    data = read_registry(path)
    table = next((t for t in TABLES.values() if args.name in data[t]), None)
    if table is None:
        raise cli.ColonyError(f"the registry has no {args.name}: it holds {', '.join(names(data)) or 'nothing'}")
    del data[table][args.name]
    write_registry(data, path)
    print(f"removed {args.name}. Commit {cli.DIR}/{REGISTRY} with your next change.")
    return 0


def register(sub) -> None:
    """cli.py's route to this module: `colony fixtures`."""
    p = sub.add_parser("fixtures", help="the test accounts and fixtures the person prepared, by reference only: "
                                        "list, add or remove one")
    p.add_argument("--json", action="store_true", help="print the registry as JSON")
    p.set_defaults(run=fixtures_list)
    fx = p.add_subparsers(dest="fixtures_command", metavar="fixtures-command")
    q = fx.add_parser("list", help="list them")
    q.add_argument("--json", action="store_true", help="print the registry as JSON")
    q.set_defaults(run=fixtures_list)
    q = fx.add_parser("add", help="record a test account or a fixture the person prepared; never a secret")
    q.add_argument("kind", choices=tuple(TABLES), help="account or fixture")
    q.add_argument("name", help="a short name, such as staging-admin")
    q.add_argument("--what", required=True, help="what it is, such as \"an admin account on staging\"")
    q.add_argument("--where", help="where it lives, such as staging or the sandbox")
    q.add_argument("--login", help="an account's login name or address, which is not a secret")
    q.add_argument("--secret-at", dest="secret_at", help="where its password or key is kept, such as a password "
                                                         "manager's entry; never the secret itself")
    q.add_argument("--how", help="how to make or reset a fixture, such as a command")
    q.add_argument("--note", help="anything else a tester needs")
    q.add_argument("--person", help="who prepared it, you by default")
    q.set_defaults(run=fixtures_add)
    q = fx.add_parser("remove", help="drop one by its name")
    q.add_argument("name", help="its name")
    q.set_defaults(run=fixtures_remove)
