"""Ending a person's part. Without it, a lead closes its helpers by finding and killing their processes, can miss
one, and after a handoff the other person's builders keep asking the side that closed.

`colony stop [<name> ...]` stops this project's Colony sessions on this computer that run in this clone, its main
checkout or a worktree of it, never another clone's of the same names (this_clone): a background one with `claude stop`,
which keeps its conversation, and an interactive one with a terminate signal to the one process id `claude agents`
lists for it. It is the safe way to close a session by name, where a kill by pattern, which the kill guard refuses,
can end every session on the computer. It never stops the session that runs it, and keeps one whose own folders hold
uncommitted work unless --force: a helper's are its worktrees, never the main checkout every session shares. The session ledger notes each stop as on purpose, so `colony resume` leaves it be.
A stopped session's `colony wait`s on this computer's list stop with it, each by its exact process id once it is checked
to be a colony wait, on Windows too: a wait ends by itself once its session is gone, but one started under an older
Colony, or without $CLAUDE_PID, never checks, and its heartbeat would hold a helper slot.
A stopped session's status comment that shows this computer is cleared at once, so it no longer counts as its lead's
live helper or its account's busy one: a status counts as live until STATUS_STALE, 15 minutes, without it.
The board hears who stopped, or outside hack mode the coordination issue, except in solo mode, which has one person.

`colony handoff @<login>` hands this person's open work to another person's lead: the branches not yet in the base,
with their commits, a warning for each one never pushed, and this lead's claimed paths, which it releases. The board
gets it as one line for that login.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from colony import cli, presence, wait


def stop_background(agent: dict) -> None:
    """Stop a background session with `claude stop <id>`, on its own account."""
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_CONFIG_DIR"}
    if agent.get("config_dir") and not cli.is_default_dir(agent["config_dir"]):
        env["CLAUDE_CONFIG_DIR"] = agent["config_dir"]
    subprocess.run(["claude", "stop", str(agent["id"])], env=env, capture_output=True, text=True, timeout=30)


def stop_interactive(agent: dict) -> None:
    """Ask an interactive session to end: a terminate signal, which Claude Code ends on, keeping the conversation. It
    signals one process id over 1 alone: 0, -1 or a negative id would reach a whole group, or every process."""
    pid = int(agent["pid"])
    if pid <= 1:
        raise ValueError(f"{pid} is no single session's process id")
    os.kill(pid, signal.SIGTERM)


def own_folders(config: dict, agent: dict) -> list[str]:
    """The folders whose unsaved work is the session's own: its working folder, unless a helper's is this clone's
    main checkout, which every session shares, and each worktree of this clone `colony take` made for it,
    `<project>-<name>-<card>` on the branch `<name>/<card>` (cli.worktree_command)."""
    from colony import capacity, folders

    project = config["project"]["name"]
    name = short(project, agent)
    folder = agent.get("cwd") or ""
    main = folders.main_checkout()
    found = []
    if folder and Path(folder).is_dir():
        top = cli._out(["git", "-C", folder, "rev-parse", "--show-toplevel"])
        if capacity.is_lead(name) or not (main and top and Path(top).resolve() == main.resolve()):
            found.append(folder)
    if main and name and not capacity.is_lead(name):
        found += [tree["path"] for tree in folders.listed(main)[1:]
                  if tree["branch"].startswith(f"{name}/") or Path(tree["path"]).name.startswith(f"{project}-{name}-")]
    return list(dict.fromkeys(found))


def uncommitted(config: dict, agent: dict) -> str:
    """The first of the session's own folders (own_folders) that holds uncommitted or untracked work, or ""."""
    for folder in own_folders(config, agent):
        run = subprocess.run(["git", "-C", folder, "status", "--porcelain"], capture_output=True, text=True)
        if run.returncode == 0 and run.stdout.strip():
            return folder
    return ""


def this_clone(agent: dict) -> bool:
    """Whether a listed session runs in this clone, the main checkout or a worktree of it, by the git common dir its
    folder shares with the one stop runs in; a folder in no clone counts, a folder gone from disk counts when it was
    inside the main checkout, and a session that names no folder counts. In trial 2 `colony stop builder-1` in a fresh clone found the old builder-1
    sessions of another checkout of the same project, under the same names, and kept them for that checkout's
    uncommitted work, while the trial's own builders went on."""
    from colony import folders

    cwd = str(agent.get("cwd") or "")
    if not cwd:
        return True
    try:
        ours = folders.common_dir().resolve()
    except cli.ColonyError:
        return True  # outside a clone stop can't tell, and stops by name as before
    if Path(cwd).is_dir():
        try:
            return folders.common_dir(Path(cwd)).resolve() == ours
        except cli.ColonyError:
            return True  # a folder in no clone is no other clone's
    main = ours.parent if ours.name == ".git" else None
    return main is not None and (Path(cwd).resolve() == main or main in Path(cwd).resolve().parents)


def short(project: str, agent: dict) -> str:
    """A session's Colony name, without `<project>-`, in lower case, such as builder-2."""
    return str(agent.get("name", "")).removeprefix(f"{project}-").lower()


def choose(project: str, given: list[str], sessions: list[dict]) -> tuple[list[dict], list[str]]:
    """The sessions the given names mean (cli.session_meant): a session of the name given, else the one whose window
    title it is, so `colony stop puffin-builder-8` stops a helper of that name and else builder-8. Returns them, and
    the names given that mean none of them."""
    names = {short(project, session) for session in sessions}
    wanted = {cli.session_meant(project, name, names) for name in given}
    return ([session for session in sessions if short(project, session) in wanted],
            [name for name in given if cli.session_meant(project, name, names) not in names])


def workspace_sessions(config: dict, wanted: set[str], skip: str) -> list[dict]:
    """The cmux fallback, for a name `claude agents` lists on no account: each cmux workspace titled as Colony opens
    that session, `<project>-<name>`, other than the workspace `skip`, as a session closed by closing its workspace."""
    project = config["project"]["name"]
    found = []
    for space in cli.cmux_workspaces():
        name = space["title"].lower().removeprefix(f"{project}-")
        if space["title"].lower().startswith(f"{project}-") and name in wanted and space["id"] != skip \
                and this_clone(space):
            found.append({"name": f"{project}-{name}", "kind": "cmux", "cmux_workspace": space["id"],
                          "cwd": space["cwd"]})
    return found


def end(agent: dict) -> str:
    """End one session the way it runs, and say how: `claude stop` for a background one; for an interactive one a
    terminate signal, then its cmux workspace closed when it runs in one, or the words of why it stayed open; for one
    cmux alone shows, its workspace closed, or raise why not, so the stop keeps it and names it."""
    if agent.get("kind") == "background":
        stop_background(agent)
        return ""
    if agent.get("kind") != "cmux":
        stop_interactive(agent)
    if agent.get("cmux_workspace"):
        if not (why := cli.close_workspace(agent["cmux_workspace"])):
            return ", and closed its cmux workspace"
        if agent.get("kind") == "cmux":
            raise OSError(why)
        return f", but its cmux workspace stayed open: {why}"
    return ""


def stop_waits(project: str, name: str) -> list[int]:
    """Stop the waits this computer's list holds for session `name`, each by its exact process id once it is checked
    to be a colony wait (waits.ours), and return the ids that ended. A wait stops by itself once its session is gone
    (wait._wait), but one from an older Colony never checks, so the stop ends it here."""
    from colony import waits

    return [entry["pid"] for entry in waits.listed(project)
            if entry.get("session") == name and waits.ours(entry["pid"]) and waits.stop(entry["pid"])]


def clear_stopped_status(config: dict, name: str, statuses: list) -> str:
    """Clear the status comment of `name`, a session this computer's stop just ended, when its newest status shows
    this computer, so no lead, account or wave counts it as live while it goes stale. Returns words for the stop
    line, or "" when there was none to clear."""
    here = presence.computer()
    for status in statuses:
        if status.name.lower() == name and status.kind != "host" and status.computer == here and status.comment:
            text = clear_status(config, status, "this computer's `colony stop` stopped it")
            return ", and cleared its status" if text.startswith("Cleared") else f". {text}"
    return ""


def ended_here(config: dict, names: list[str]) -> dict[str, tuple[dict, str]]:
    """The given names whose session the ledger shows ended on this computer since its last start, by its SessionEnd
    or a stop (recover.ENDED, which a start clears), each with words for when and, unless a stop already noted it,
    the agent note_stopped finds it by: a second stop of a session already gone finds nothing to stop, which is no
    unknown name."""
    from colony import recover

    project = config["project"]["name"]
    entries = {entry["name"]: entry for entry in recover.read_ledger(config)
               if entry.get("ended") or entry.get("stopped")}
    found, now = {}, time.time()
    for name in names:
        meant = cli.session_meant(project, name, entries)
        if entry := entries.get(meant):
            at = recover.number(entry.get("stopped") or entry.get("ended"))
            by = f"stopped by {entry['stopped_by']}" if entry.get("stopped") and entry.get("stopped_by") else "ended"
            agent = {} if entry.get("stopped") else {"sessionId": entry.get("id"), "name": meant}
            found[name] = (agent, f"{by} {presence.ago(at, now)}")
    return found


class Missing(cli.ColonyError):
    """The named sessions close found running nowhere on this computer."""

    def __init__(self, names) -> None:
        self.names = sorted(names)
        super().__init__(f"no session named {', '.join(self.names)} runs on this computer, on any account, nor in a "
                         "cmux workspace here")


def close(config: dict, names: list[str], force: bool = False, missing_ok: bool = False) -> tuple[list[str], list[str]]:
    """Stop this project's sessions in this clone (this_clone) by name, or every other one when `names` is empty, on
    any account and in any terminal: background and interactive sessions `claude agents` lists on each settings folder, and, for a name it
    lists nowhere, the cmux workspace Colony opened it in. It never stops the session that runs it, and keeps one
    whose own folders (own_folders) hold uncommitted work unless `force`. A stopped lead's queued waves are cancelled,
    and its helpers stop with it, as `plan done` closes a group's lead through here: its warm ones (capacity.drop_warm)
    and the ones this computer's records give it (boot.group_helpers) here, and each one on another computer through
    that computer's host (stop_elsewhere), also for a named lead that runs on no session here; a stopped session's start lines go again no more, and its status comment here is cleared (clear_stopped_status),
    so it stops counting as a live helper at once. Returns the names stopped and the names kept; a name found
    nowhere raises, unless `missing_ok`."""
    from colony import capacity, messages, recover

    me = os.environ.get(cli.CLAUDE_SESSION_ENV, "")
    own_space = os.environ.get(cli.CMUX_WORKSPACE_ENV, "")
    project = config["project"]["name"]
    here = [agent for agent in cli.running_sessions(config) if not (me and agent.get("sessionId") == me)
            and not (own_space and agent.get("cmux_workspace") == own_space) and this_clone(agent)]
    given = [name.strip().lower() for name in names if name.strip()]
    missing: list[str] = []
    if given:
        chosen, missing = choose(project, given, here)
        if missing:
            more, missing = choose(project, missing, workspace_sessions(
                config, {*missing, *(name.removeprefix(f"{project}-") for name in missing)}, own_space))
            chosen += more
        if missing and (gone := ended_here(config, missing)):
            for name, (agent, how) in gone.items():
                try:  # so `colony resume` leaves it be, as for a session this stop ended
                    if agent:
                        recover.note_stopped(config, agent, recover.session_name() or "a person")
                except (OSError, ValueError) as e:
                    print(f"{cli.NAME} stop: the session ledger didn't note {name}'s stop: {e}", file=sys.stderr)
                print(f"{name} already ended on this computer, {how}: nothing to stop")
            missing = [name for name in missing if name not in gone]
            capacity.forget_opening(config, [name.removeprefix(f"{project}-") for name in gone])  # its slot frees too
        if missing and not missing_ok:
            raise Missing(missing)
    else:
        chosen = here
    stopped, kept, statuses, warm, done, led = [], [], None, [], set(), []
    for agent in chosen:
        name = str(agent.get("name") or agent.get("id") or agent.get("pid"))
        if not force and (folder := uncommitted(config, agent)):
            kept.append(name)
            print(f"kept {name}: its folder {folder} holds uncommitted work; commit or drop it, or run "
                  f"`{cli.NAME} stop {short(project, agent)} --force`")
            continue
        try:
            how = end(agent)
        except (OSError, subprocess.SubprocessError, KeyError, ValueError) as e:
            kept.append(name)
            print(f"kept {name}: it didn't stop: {e}", file=sys.stderr)
            continue
        stopped.append(name)
        done.add(short(project, agent))
        try:
            if ended := stop_waits(project, short(project, agent)):
                how += f", and its wait{'s' if len(ended) > 1 else ''}, process {', '.join(map(str, ended))}"
        except (OSError, subprocess.SubprocessError) as e:
            print(f"{cli.NAME} stop: {name}'s wait didn't stop, `{cli.NAME} waits` lists it: {e}", file=sys.stderr)
        if statuses is None:  # read once, after the first stop, so its wait can't edit its status back
            try:
                statuses = presence.read(config)
            except (cli.ColonyError, OSError, ValueError, KeyError) as e:
                statuses = []
                print(f"{cli.NAME} stop: the statuses were not read, so a stopped helper may count as live for up to "
                      f"{presence.STATUS_STALE // 60} minutes: {e}", file=sys.stderr)
        how += clear_stopped_status(config, short(project, agent), statuses)
        print(f"stopped {name}{how}")
        if capacity.is_lead(short(project, agent)) and (left := capacity.cancel_waves(config, short(project, agent))):
            print(f"cancelled {left} helper{'s' if left != 1 else ''} still queued for {short(project, agent)}")
        if capacity.is_lead(short(project, agent)):
            warm += capacity.drop_warm(config, short(project, agent))
            led.append(short(project, agent))
        messages.forget_starts(config, short(project, agent))
        try:
            recover.note_stopped(config, agent, recover.session_name() or "a person")
        except (OSError, ValueError) as e:
            print(f"{cli.NAME} stop: the session ledger didn't note {name}'s stop: {e}", file=sys.stderr)
    capacity.forget_opening(config, sorted(done))  # a stopped helper's slot frees at once, listed or not
    if given and missing_ok:  # `plan done` of a group whose lead runs on no session here still closes its helpers
        led += [one for one in (name.removeprefix(f"{project}-") for name in missing) if capacity.is_lead(one)]
    from colony import boot

    warm += [helper for lead in led for helper in boot.group_helpers(config, lead)]  # each helper a closed lead had here
    if warm := [name for name in dict.fromkeys(warm) if name not in done]:  # never [], which would stop every session
        more, held = close(config, warm, force, missing_ok=True)
        stopped, kept = stopped + more, kept + held
    for lead in dict.fromkeys(led):
        stop_elsewhere(config, lead, force)
    return stopped, kept


def stop_elsewhere(config: dict, lead: str, force: bool = False) -> list[str]:
    """Ask each live host that runs a helper of the closed `lead` to stop it, as that lead's (hosting.led_elsewhere,
    hosting.request_stop), so no helper outlives its lead on another computer. The host keeps one with uncommitted
    work unless `force`, and tells the lead. Returns the names asked."""
    from colony import hosting

    try:
        far = hosting.led_elsewhere(config, lead)
    except (cli.ColonyError, OSError, ValueError, KeyError) as e:
        print(f"{cli.NAME} stop: {lead}'s helpers on other computers were not looked up, so they may still run: {e}",
              file=sys.stderr)
        return []
    for name, computer in sorted(far.items()):
        hosting.request_stop(config, name, computer, force=force, lead=lead)
    return sorted(far)


def stop(config: dict, args) -> int:
    """`colony stop [<name> ...] [--force]`: see the module's docstring and close. Returns 1 when it kept a
    session."""
    project = config["project"]["name"]
    names = getattr(args, "names", []) or []
    from colony import hosting  # a session a host opened is stopped by that host

    on = getattr(args, "on", None)
    if names:  # two live helpers with one name: never guess which one to stop
        presence.check_unique(config, [name.strip().lower() for name in names],
                              f"{cli.NAME} stop <name>", on)
    here = bool(on) and on.lower() == presence.computer().lower()  # `--on` this computer: its own stop below alone
    person = getattr(args, "person", None) or os.environ.get(cli.PERSON_ENV, "")  # with none, this gh login's
    # A session a host hasn't opened yet: its open request is cancelled, so neither the host nor the fallback opens it.
    cancelled = hosting.cancel_open(config, names, person=person) if names and not on else {}
    names = [name for name in names if cli.session_meant(project, name, cancelled) not in cancelled]
    if cancelled and not names:
        return 0
    from colony import capacity  # a helper still queued here for a free slot is cancelled, so it never opens

    queued = capacity.cancel_named(config, names) if names and not on else {}
    for name, lead in queued.items():
        print(f"{name} had not opened yet, queued for a free slot for {lead}: cancelled, so it never opens")
    names = [name for name in names if name not in queued]
    if queued and not names:
        return 0
    if here:
        far = {}
    elif on:  # `--on <computer>` names the host outright
        far = {name.strip().lower(): on for name in names}
    else:
        far = hosting.remote(config, names, person=person) if names else {}
    for name, computer in far.items():
        hosting.request_stop(config, name, computer, force=bool(getattr(args, "force", False)))
    names = [name for name in names if cli.session_meant(project, name, far) not in far]
    if far and not names:
        return 0
    try:
        stopped, kept = close(config, names, args.force)
    except Missing as e:
        lines = leftovers(config, e.names, person=person)
        raise cli.ColonyError("\n".join([str(e), *lines])) from None
    from colony import batch  # a batch that ended with a stopped session keeps no step marked running

    if cleared := batch.clear_stale_running(config):
        print(f"{cli.NAME} stop: cleared the running steps of the stopped batches {', '.join(cleared)}")
    if not stopped and not kept:
        if not names:  # with names, each had already ended, and close said so
            print(f"No other {cli.DISPLAY} session of {project} runs on this computer.")
        return 0
    tell_stopped(config, stopped, kept)
    return 1 if kept else 0


def leftovers(config: dict, names: list[str], person: str = "", alive: list | None = None, gone: list | None = None,
              comments: list[dict] | None = None) -> list[str]:
    """For each named session this computer's stop found running nowhere: one line naming the records it checked, and
    its leftover status comment cleared, so `colony who` drops it. A status is leftover when it shows this computer,
    where the stop just looked, or when it went quiet on a computer no live host serves. A live status on such a
    computer may be a session that runs there, so it stays, and the line says where to stop it."""
    from colony import hosting

    alive, gone, comments = hosting.sightings(config, alive, gone, comments)
    here, now = presence.computer(), time.time()
    computers = sorted(status.computer for status in hosting.hosts(alive))
    seen = hosting.last_seen(config, names, alive, gone, comments, person)
    opened = hosting.opened_on(comments, hosting.own_logins(config, person))
    known = {status.name for status in [*alive, *gone]} | set(opened)
    lines = []
    for name in names:
        meant = cli.session_meant(config["project"]["name"], name, known)
        status = (seen.get(meant) or {}).get("status")
        live = status is not None and any(status is item for item in alive)
        checked = ["this computer's sessions on every account and its cmux workspaces",
                   f"its status: {status_text(status, live, now)}",
                   f"a host's opened reply: {opened[meant][0] if meant in opened else 'none'}",
                   f"live hosts: {', '.join(computers) or 'none'}"]
        line = f"{name}: checked {'; '.join(checked)}"
        if status is not None and status.computer != here and status.computer not in computers and live:
            line += (f". It shows on {status.computer}, which runs no {cli.NAME} host: run `{cli.NAME} stop {name}` "
                     "there")
        elif status is not None and (status.computer == here or status.computer not in computers):
            line += f". {clear_status(config, status)}"
        lines.append(line)
    return lines


def status_text(status, live: bool, now: float) -> str:
    """A status in a few words: its computer, and whether it is live or how long ago it went quiet."""
    if status is None:
        return "none"
    return f"{status.computer or 'no computer'}, {'live' if live else 'gone'}, {presence.ago(status.at, now)}"


def clear_status(config: dict, status, why: str = f"`{cli.NAME} stop` found it running nowhere") -> str:
    """Clear a leftover status comment: its text says the session was stopped and `why`, without the hidden copy, so
    no reader counts it. A session that does run still edits its own comment back at its next status. Says what it
    did."""
    if not status.comment:
        return "Its status is no comment of the issue, so nothing was cleared"
    text = presence.cleared_body(status.name, why)
    try:
        wait.gh("api", "-X", "PATCH", f"repos/{config['project']['repo']}/issues/comments/{status.comment}", "-f",
                f"body={text}")
    except (cli.ColonyError, OSError) as e:
        return f"Its leftover status on {status.computer} was not cleared: {e}"
    return f"Cleared its leftover status on {status.computer}, so `{cli.NAME} who` drops it"


def tell_stopped(config: dict, stopped: list[str], kept: list[str]) -> None:
    """Forget the stopped sessions for a restart after sleep, and tell other people's leads, on the board or the
    coordination issue, except in solo mode."""
    from colony import capacity, transport

    project = config["project"]["name"]
    capacity.forget_seen(config, [name.removeprefix(f"{project}-").lower() for name in stopped])  # no restart after sleep
    if cli.mode(config) != "solo" and stopped:  # other people's leads hear it: on the board, or the coordination issue
        line = f"@{wait.ALL} {' and '.join(stopped)} stopped on {presence.computer()}"
        if kept:
            line += f"; {' and '.join(kept)} kept, with uncommitted work"
        try:
            transport.send(config, f"@{wait.ALL}", line)
        except cli.ColonyError as e:
            print(f"{cli.NAME} stop: the board didn't hear it: {e}", file=sys.stderr)


def open_work(root: Path, config: dict, login: str) -> list[str]:
    """This person's branches, `<login>/...`, local or on origin, with commits not yet in origin/<base>: each as
    `<branch> (<n> commits, at <sha>)`, with `never pushed: push it first` when origin lacks it."""
    base = config["project"]["base"]

    def git(*args: str) -> str:
        run = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        return run.stdout.strip() if run.returncode == 0 else ""

    local = set(git("for-each-ref", "--format=%(refname:short)", f"refs/heads/{login}/").split())
    remote = {name.removeprefix("origin/") for name in
              git("for-each-ref", "--format=%(refname:short)", f"refs/remotes/origin/{login}/").split()}
    found = []
    for branch in sorted(local | remote):
        ref = branch if branch in local else f"origin/{branch}"
        count = int(git("rev-list", "--count", f"origin/{base}..{ref}") or 0)
        if not count:
            continue
        sha = git("rev-parse", "--short=7", ref)
        unpushed = branch not in remote or int(git("rev-list", "--count", f"origin/{branch}..{branch}") or 0) > 0
        found.append(f"{branch} ({count} commit{'s' if count != 1 else ''}, at {sha}"
                     + (", never pushed: push it first)" if unpushed else ")"))
    return found


def handoff(config: dict, args) -> int:
    """`colony handoff @<login>`: see the module's docstring."""
    from colony import transport

    to = args.to.strip().lower()
    login = to.removeprefix("@")
    person = (os.environ.get(cli.PERSON_ENV) or cli.default_person(config)).lower()
    known = {str(name).lower() for name in config.get("people", {}).get("logins", [])}
    if not to.startswith("@") or login == person or (known and login not in known):
        raise cli.ColonyError(f"hand work to another person's lead, by their login, such as @ben (you are {person})")
    lead = os.environ.get(wait.LEAD_ENV, "").lower() or f"{person}-{cli.LEAD}"
    work = open_work(cli.repo_root(), config, person)
    leads = presence.registry()
    paths = [str(path) for path in leads.pop(lead, {}).get("folders", [])]
    presence.write_registry(leads)
    for line in work:
        print(f"open: {line}")
    line = (f"@{login} handoff: {lead} stops, and its work is yours: {'; '.join(work) or 'no open branch'}. "
            f"Its paths are free: {', '.join(paths) or 'none were claimed'}. Ask @{login}, not {lead}, from now on")
    transport.send(config, f"@{login}", line)
    print(line)
    return 0
