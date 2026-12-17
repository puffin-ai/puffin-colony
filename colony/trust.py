"""Claude Code's folder-trust question, answered for the person's own repository.

The first time an account opens a folder, Claude Code asks "Do you trust this folder?", and a helper Colony opens in
cmux, a window or the background waits there where nobody sees it. Claude Code has no flag, setting or environment
variable that trusts a folder for an interactive or background session. Its documentation names one way besides the
question: `projects["<path>"].hasTrustDialogAccepted` set to true in the account's state file, `.claude.json`, where
the path is the repository's root, its main checkout's root for a worktree
(https://code.claude.com/docs/en/permissions#project-allow-rules-and-workspace-trust).

Colony writes that one key only with the person's own yes, `colony trust on`, kept in their personal profile on this
computer, outside every checkout, where no repository writes (consent). A repository can turn it off, with
`[pool] answer_trust = false` in its colony.toml or `trust.answer = "off"` in its team profile, but never on. And only
for a folder that is the person's own project: the top of a checkout that shares its git common dir with the checkout
Colony runs in, or a separate clone whose origin is the same repository as that checkout's origin, by host, owner
and name, never a home folder or a folder above it (own_folder).
Every other case keeps the line that asks the person to answer once (cli.trust_step).

An entry that already says `"hasTrustDialogAccepted": false` stays false (declined). Claude Code 2.1.309 never writes
false when the person answers: "No, exit" ends it and writes nothing. But false is the initial value of every project
entry it adds (`projects[key] ?? defaults`, defaults holding false) when it saves anything about a folder, such as a
session's cost, and a session the person let go on with "No, continue without these permissions" saves such an entry
too. So false can stand for the person's no, and Colony leaves it to them.

The write is as careful as Claude Code's own: it takes the lock Claude Code takes, `<state file>.lock`, a folder made
with mkdir as the proper-lockfile package makes it and taken over once it is older than STALE_SECONDS, stamped with
an owner token and removed only while it still holds that token, so a lock another process took over meanwhile
stays (take, release); it changes the
one key in the one project entry, or adds the entry in the shape Claude Code adds it (NEW_ENTRY); it writes a
temporary file in the same folder and renames it into place, after checking that the file is still the one it read,
starting over when it is not; and it writes nothing when the file is missing, a link, does not parse, or would not
come back byte for byte from what was parsed (answer).
"""

from __future__ import annotations

import json
import os
import random
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from colony import cli, portable

# The project entry Claude Code adds when the person trusts a folder it has no entry for: its defaults for a project,
# with the answer set (`{...defaults, hasTrustDialogAccepted: true}` in Claude Code 2.1.309).
NEW_ENTRY = {"allowedTools": [], "mcpContextUris": [], "mcpServers": {}, "enabledMcpjsonServers": [],
             "disabledMcpjsonServers": [], "hasTrustDialogAccepted": True,
             "hasClaudeMdExternalIncludesApproved": False, "hasClaudeMdExternalIncludesWarningShown": False}
KEY = "hasTrustDialogAccepted"
STALE_SECONDS = 10  # a lock folder older than this is a dead holder's: proper-lockfile's own stale time
LOCK_SECONDS = 5  # how long to wait for a live holder's lock before giving up
TRIES = 3  # reads and writes before giving up, when the file changes under each one


def own_folder(root: str) -> tuple[str, str] | None:
    """The folder whose project entry Colony may answer for a session in `root`, with why, or None when it may not.

    `root` must be the top of a git checkout whose clone has a main checkout (a `.git` folder), and that clone must
    be the one Colony runs in (the same git common dir), or a separate clone whose origin is the same repository as
    the origin of the one Colony runs in: host, owner and name all equal (same_origin). Never a name from a config
    file the repository controls, and never a match on the end of a URL. The folder is the clone's main checkout, the
    key Claude Code trusts a worktree by. A home folder, or a folder above it, never. Anything uncertain is None."""
    from colony import folders

    top, _ = cli.git_said(["git", "-C", root, "rev-parse", "--show-toplevel"])
    found, _ = cli.git_said(["git", "-C", root, "rev-parse", "--path-format=absolute", "--git-common-dir"])
    if not top or not found or Path(top).resolve() != Path(root).resolve():
        return None
    common = Path(found).resolve()
    if common.name != ".git":
        return None
    main = common.parent
    home = Path.home().resolve()
    if main == home or main in home.parents:
        return None
    try:
        here = folders.common_dir().resolve()
    except cli.ColonyError:
        return None
    if common == here:
        if main == Path(root).resolve():
            return str(main), "it is this repository's checkout"
        return str(main), f"it is a worktree of this repository's checkout {main}"
    if here.name != ".git" or not (ours := origin(str(here))) or origin(str(main)) != ours:
        return None
    return str(main), f"it is a clone of {ours}, this repository's origin"


def origin(folder: str) -> str:
    """The origin of the clone `folder` is in, as host/owner/name (same_origin), or "" without one or when unsure."""
    url, _ = cli.git_said(["git", "-C", folder, "remote", "get-url", "origin"])
    return same_origin(url)


def same_origin(url: str) -> str:
    """A remote URL as `host/owner/name`, lowercase, with its scheme, user, port and `.git` dropped, so
    https://GitHub.com/Acme/Demo.git and git@github.com:acme/demo name the same repository; "" for a URL that names no
    host and path for certain, such as a folder, a file:// URL or one with an empty or `..` part."""
    url = url.strip().lower()
    if re.match(r"[a-z][a-z0-9+.-]*://", url):
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http", "ssh", "git", "git+ssh"):
            return ""
        try:
            host = parts.hostname or ""
        except ValueError:
            return ""
        path = parts.path
    elif match := re.fullmatch(r"(?:[^@/:]+@)?([^@/:]{2,}):(.+)", url):  # scp-like, never a drive letter C:
        host, path = match[1], match[2]
    else:
        return ""
    names = path.strip("/").removesuffix(".git").split("/")
    if not host or len(names) < 2 or any(name in ("", ".", "..") for name in names):
        return ""
    return "/".join([host, *names])


def consent(config: dict, person: str, root: str) -> str:
    """Why Colony may not answer the trust question for the person in the repository at `root`, or "" when it may.

    Only the person's own `colony trust on`, trust.answer in their personal profile on this computer, says yes: a
    file a repository can't write. A profile kept inside this repository's folders doesn't count. The repository can
    say no, with `[pool] answer_trust = false` in its colony.toml or colony.local.toml, or trust.answer off in its
    team profile, and its yes counts for nothing."""
    from colony import capacity, folders, profile

    if not capacity.policy(config).answer_trust:
        return "this repository's colony.toml sets [pool] answer_trust = false"
    base = str(config.get("project", {}).get("base", "") or "")
    team, _ = profile.team_layer(Path(root), base)
    if team and team.settings.get("trust.answer") == "off":
        return "this repository's team profile sets trust.answer = off"
    path = profile.personal_path(person or None).resolve()
    main = folders.main_checkout(Path(root))
    mains = {Path(root).resolve(), *([main.resolve()] if main else [])}
    if any(path == folder or folder in path.parents for folder in mains):
        return f"your personal profile, {path}, sits inside this repository, which could write it"
    layer, _ = profile.personal_layer(person or None)
    if not layer or layer.settings.get("trust.answer") != "on":
        return (f"you have not said it may: run `{cli.NAME} trust on` once and Colony answers it for your accounts "
                "in this repository's own folders from then on")
    return ""


def answered_line(folder: str, account: str, why: str) -> str:
    """The one line that says Colony answered the trust question, for which folder and account, and why."""
    return (f"Colony answered Claude Code's trust question \"Yes, I trust this folder\" for {folder} on account "
            f"{account}, as {why} and you said it may (`{cli.NAME} trust off` leaves it to you)")


def declined(config_dir: str, folders: list[str], windows: bool = portable.WINDOWS) -> str:
    """The first of `folders` whose project entry in the account's state file says hasTrustDialogAccepted false,
    which may be the person's no, or "" when none does."""
    projects = cli._state(config_dir).get("projects")
    for folder in folders:
        entry = projects.get(project_key(folder, windows)) if isinstance(projects, dict) else None
        if isinstance(entry, dict) and entry.get(KEY) is False:
            return folder
    return ""


def declined_line(folder: str) -> str:
    """Why Colony leaves the question to the person when the account's entry for `folder` already says false."""
    return (f"the account's Claude Code state file already says hasTrustDialogAccepted false for {folder}, which "
            "can be the person's no, so Colony does not change it")


def answer(config_dir: str, folder: str, windows: bool = portable.WINDOWS) -> bool:
    """Set hasTrustDialogAccepted for `folder` in the account's state file, under Claude Code's own lock, and return
    whether the file now says so. False, with the file untouched, when it is missing, a link, does not parse, would
    not be written back byte for byte, keeps changing, its lock stays held, or the entry already says false."""
    path = cli.usage_file(config_dir)
    key = project_key(folder, windows)
    lock = Path(f"{path}.lock")
    token = take(lock)
    if token is None:
        return False
    try:
        for _ in range(TRIES):
            done = write_once(path, key)
            if done is not None:
                return done
        return False
    finally:
        release(lock, token)


def take(lock: Path) -> tuple[int, int] | None:
    """Take Claude Code's lock on its state file: make the folder, as proper-lockfile does, and take one over whose
    holder stopped refreshing it STALE_SECONDS ago. Returns this holder's owner token (stamp), or None after
    LOCK_SECONDS of a live holder."""
    deadline = time.monotonic() + LOCK_SECONDS
    while True:
        try:
            lock.mkdir()
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > STALE_SECONDS:
                    lock.rmdir()
                    continue
            except OSError:
                pass
        except OSError:
            return None
        else:
            try:
                return stamp(lock)
            except OSError:
                release(lock, None)
                return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05 + random.random() * 0.15)


def stamp(lock: Path) -> tuple[int, int]:
    """Stamp the lock folder just made with this holder's owner token and return it: the folder's identity and a
    modified time of now plus a random part of a second, as stat then reads them back. proper-lockfile stamps its own
    lock's time the same way and checks it before it lets go. The token is not a file in the folder, because
    proper-lockfile takes a stale lock over with rmdir, which a file left inside would make fail."""
    when = time.time_ns() + secrets.randbelow(10 ** 9)  # never in the past, which would read as stale sooner
    os.utime(lock, ns=(when, when))
    held = lock.stat()
    return held.st_ino, held.st_mtime_ns


def release(lock: Path, token: tuple[int, int] | None) -> None:
    """Remove the lock folder only while it still holds this holder's token: after a stale takeover, another process
    may hold a new lock of the same name, and that one stays. None removes the folder just made, before any stamp."""
    try:
        held = lock.stat()
        if token is None or (held.st_ino, held.st_mtime_ns) == token:
            lock.rmdir()
    except OSError:
        pass


def project_key(folder: str, windows: bool = portable.WINDOWS) -> str:
    """The key Claude Code files a folder's project entry under, and reads its trust from: the folder itself, with
    forward slashes on Windows (C:/Users/ana/demo), as Claude Code 2.1.309 writes it. It reads the entry under exactly
    this key, so an older entry under C:\\Users\\ana\\demo or in another letter case does not count, and Colony
    adds the entry Claude Code would add instead of changing one Claude Code does not read."""
    return folder.replace("\\", "/") if windows else folder


def write_once(path: Path, key: str) -> bool | None:
    """One read, change and write of the state file: True once written or already answered, False when it must not
    be written, None when the file changed before the rename, so the caller reads it again."""
    try:
        if path.is_symlink():
            return False
        before = os.stat(path)
        raw = path.read_bytes()
    except OSError:
        return False
    try:
        text = raw.decode("utf-8")
        data = json.loads(text)
    except ValueError:
        return False
    if not isinstance(data, dict) or dumps(data) != text:
        return False
    projects = data.setdefault("projects", {})
    if not isinstance(projects, dict):
        return False
    entry = projects.get(key)
    if entry is not None and not isinstance(entry, dict):
        return False
    if isinstance(entry, dict) and entry.get(KEY) is True:
        return True
    if isinstance(entry, dict) and entry.get(KEY) is False:  # maybe the person's no (declined)
        return False
    if entry is None:
        projects[key] = dict(NEW_ENTRY)
    else:
        entry[KEY] = True
    temp = path.with_name(f"{path.name}.colony.{os.getpid()}.{secrets.token_hex(6)}")
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, before.st_mode & 0o777)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(dumps(data))
            out.flush()
            os.fsync(out.fileno())
        now = os.stat(path)
        if (now.st_mtime_ns, now.st_size, now.st_ino) != (before.st_mtime_ns, before.st_size, before.st_ino) \
                or path.read_bytes() != raw:
            temp.unlink()
            return None
        os.replace(temp, path)
        return True
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass
        return False


def dumps(data: dict) -> str:
    """The state file's text as Claude Code writes it: JSON indented by two spaces, characters as they are, and no
    newline at the end."""
    return json.dumps(data, indent=2, ensure_ascii=False)
