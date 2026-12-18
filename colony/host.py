"""`colony host`: a second computer, pasted once, that keeps itself running and reports its room.

`colony host` says what this computer still lacks (a clone, the claude login, gh auth, as `colony join` checks), then
installs itself to start at every login and after a restart: a Task Scheduler task on Windows, a launchd agent on
macOS, a systemd user unit on Linux. The installed command, `colony host --run`, keeps one status comment of kind
`host` (presence.host_body): this computer's name, system, cores, load, free memory, helper cap and running helpers,
and each of the person's accounts signed in here with its live usage, reset times and how old the reading is. A host
whose comment is older than presence.STATUS_STALE counts as gone. `--stop` removes it and `--status` says whether it
runs.

The host itself opens no session: its serve pass (hosting.serve) opens the helpers, runs the checks and previews,
and runs the whole builds (remote_build) that requests ask of it. It never prints a token or an `.env` value, and its status
counts only when one of its person's own logins wrote it (presence.read).
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
import traceback
from pathlib import Path
from xml.sax.saxutils import escape

from colony import cli, portable, presence

RUN_EVERY = presence.STATUS_EVERY  # the host edits its status comment this often
SLEEP = time.sleep  # the tests stub it


def system() -> str:
    """This computer's system as a host status names it: windows, darwin or linux."""
    if portable.WINDOWS:
        return "windows"
    return "darwin" if sys.platform == "darwin" else "linux"


def label(config: dict) -> str:
    """The name the task, agent or unit runs under, one per project, such as colony-host-puffin."""
    return f"{cli.NAME}-host-{config['project']['name']}"


def run_argv() -> list[str]:
    """The command the installed host runs: this Python, in UTF-8 mode, running `colony host --run`."""
    python = sys.executable
    if portable.WINDOWS:  # pythonw runs with no console window at every logon
        windowless = Path(python).with_name("pythonw.exe")
        python = str(windowless) if windowless.is_file() else python
    return [python, "-X", "utf8", "-m", cli.NAME, "host", "--run"]


def log_path(config: dict) -> Path:
    from colony import wait

    return wait.state_path(config["project"]["name"], "host").with_suffix(".log")


def windows_user() -> str:
    """This Windows user as Task Scheduler names one, DOMAIN\\name. A logon trigger that names no user fires at any
    user's logon, which only an administrator may set up, so schtasks refused the task with Access is denied."""
    import getpass

    name, domain = os.environ.get("USERNAME") or getpass.getuser(), os.environ.get("USERDOMAIN", "")
    return f"{domain}\\{name}" if domain else name


def definition(config: dict, kind: str, root: Path, argv: list[str], home: Path | None = None) -> dict:
    """What keeps the host running on `kind` (windows, darwin or linux): the file to write and its text, and the
    commands that install, remove and query it."""
    home = home or Path.home()
    name, log = label(config), log_path(config)
    path_env = os.environ.get("PATH", "")
    if kind == "windows":
        file = log.with_name(f"{name}.xml")
        user = escape(windows_user())
        text = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(cli.DISPLAY)} host: reports this computer's room</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(argv[0])}</Command>
      <Arguments>{escape(subprocess.list2cmdline(argv[1:]))}</Arguments>
      <WorkingDirectory>{escape(str(root))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
        return {"file": file, "text": text, "encoding": "utf-16",
                "install": [["schtasks", "/Create", "/TN", name, "/XML", str(file), "/F"], ["schtasks", "/Run", "/TN", name]],
                "remove": [["schtasks", "/End", "/TN", name], ["schtasks", "/Delete", "/TN", name, "/F"]],
                "query": ["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"], "running": "Running"}
    if kind == "darwin":
        file = home / "Library" / "LaunchAgents" / f"{name}.plist"
        args = "".join(f"\n    <string>{escape(part)}</string>" for part in argv)
        text = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{escape(name)}</string>
  <key>ProgramArguments</key>
  <array>{args}
  </array>
  <key>WorkingDirectory</key><string>{escape(str(root))}</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>{escape(path_env)}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict>
</plist>
"""
        domain = f"gui/{os.getuid() if hasattr(os, 'getuid') else 0}"
        return {"file": file, "text": text, "encoding": "utf-8",
                "install": [["launchctl", "bootstrap", domain, str(file)]],
                "remove": [["launchctl", "bootout", f"{domain}/{name}"]],
                "query": ["launchctl", "print", f"{domain}/{name}"], "running": "state = running"}
    file = home / ".config" / "systemd" / "user" / f"{name}.service"
    text = f"""[Unit]
Description={cli.DISPLAY} host: reports this computer's room

[Service]
ExecStart={shlex.join(argv)}
WorkingDirectory={root}
Environment=PATH={path_env}
Restart=always
RestartSec=60

[Install]
WantedBy=default.target
"""
    return {"file": file, "text": text, "encoding": "utf-8",
            "install": [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", name]],
            "remove": [["systemctl", "--user", "disable", "--now", name]],
            "query": ["systemctl", "--user", "is-active", name], "running": "active"}


def status(config: dict, args, now: float | None = None) -> presence.Status:
    """This computer as a host status: its room for helpers (capacity.limits), the helpers running here, and each of
    the person's accounts signed in here, with its live usage and how old the reading is, and how many check runs it
    can start now (remote_checks.free_slots), which a batch with no free test slot of its own asks for, and whether it
    can install each check area `[checks] probes` names (remote_checks.able_here), so a batch asks it no round it can't
    install."""
    from colony import capacity, hosting, remote_build, remote_checks

    now = time.time() if now is None else now
    person = cli.person_of(config, args)
    accounts = [(name, folder) for name, folder in hosting.host_accounts(config, person) if cli.signed_in(folder)]
    cli.refresh_usage([folder for _, folder in accounts])
    here = cli.running_sessions(config)
    helpers = capacity.local_helpers(config, here)
    room = capacity.limits(config, running=len(helpers) + remote_build.running_here(config))  # its builds too
    rows = []
    for name, folder in accounts:
        age = cli.reading_age(folder, now)
        rows.append({"name": name, "room": cli.room_text(name, folder), "at": now - age if age is not None else 0.0})
    computer = presence.computer()
    return presence.Status(presence.host_name(computer), "host", person=person, computer=computer,
                           room=[row["room"] for row in rows], at=now, host={
                               "os": system(), "cores": room["cores"], "load": room["load"],
                               "free_memory_gb": room["free_memory_gb"], "max_helpers": room["helpers"],
                               "open_now": room["open_now"], "tests_free": max(0, remote_checks.free_slots(config)),
                               "env_file": remote_checks.env_file_here(config),
                               "areas": remote_checks.able_here(config),
                               "busy": room["busy"], "why": room["why"],
                               "helpers": sorted(helpers), "accounts": rows})


def state_path(config: dict) -> Path:
    from colony import wait

    return wait.state_path(config["project"]["name"], f"{presence.host_name(presence.computer())}-status")


def report(config: dict, args) -> bool:
    """Keep this host's status comment once, when due (presence.keep), and remember it. Returns whether it wrote."""
    from colony import wait

    path = state_path(config)
    held = wait.read_json(path, {})
    held = held if isinstance(held, dict) else {}
    wrote = presence.keep(config, status(config, args), held)
    if wrote:
        wait.write_json(path, held)
    return wrote


def moved(config: dict) -> bool:
    """Whether the coordination issue moved since this host's status went on it (presence.moved): a pass that read
    the moved note (hosting.serve, wait.follow_move) then reports on the fresh issue at once."""
    from colony import wait

    held = wait.read_json(state_path(config), {})
    return isinstance(held, dict) and presence.moved(config, held)


def run(config: dict, args) -> int:
    """`colony host --run`: report this computer's room every RUN_EVERY seconds, and at once after the coordination
    issue moved (moved), stopping its helpers whose lead is gone then (hosting.stop_orphans) and, short of memory, its longest idle helper
    with no card (hosting.stop_for_memory), and act on the open and stop requests for it every hosting.SERVE_EVERY seconds
    (hosting.serve), until stopped. Each line goes to host.log (log): a
    failed pass says why there and tries again next time, and a crash leaves its traceback there. It never prints a
    token."""
    from colony import hosting

    once, reported = getattr(args, "once", False), 0.0
    log(config, f"the host started on {presence.computer()}")
    try:
        while True:
            try:
                if time.time() - reported >= RUN_EVERY or moved(config):
                    reported = time.time()
                    if report(config, args):
                        log(config, f"reported {presence.computer()}'s room")
                    for line in hosting.stop_orphans(config):  # a lead that died without a stop leaves none behind
                        log(config, line)
                    for line in hosting.stop_for_memory(config):  # p35: short of memory, the longest idle goes
                        log(config, line)
                for line in hosting.serve(config, cli.person_of(config, args)):
                    log(config, line)
            except (cli.ColonyError, OSError, ValueError, KeyError) as e:
                log(config, f"the host pass failed: {e}", error=True)
            if once:
                return 0
            SLEEP(hosting.SERVE_EVERY)
    except Exception:  # the service manager starts it again; the log keeps why it stopped
        log(config, f"the host stopped:\n{traceback.format_exc().rstrip()}", error=True)
        raise SystemExit(1) from None


LOG_MAX = 1_000_000  # bytes: past this, host.log keeps only its newest half


def log(config: dict, text: str, error: bool = False) -> None:
    """Append one stamped line to host.log itself, so the log never depends on the service manager: the Windows task
    runs pythonw, which has no console and no redirect. Echo it to stdout, or stderr for an error, unless that stream
    is missing or is host.log already, as the launchd agent's are, so no line lands there twice. It never raises."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
    path = log_path(config)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        trim(path)
        with path.open("a", encoding="utf-8") as out:
            out.write(line + "\n")
    except OSError:
        pass
    stream = sys.stderr if error else sys.stdout
    if stream is not None and not writes_to(stream, path):
        try:
            print(line, file=stream, flush=True)
        except (OSError, ValueError):
            pass


def trim(path: Path, most: int | None = None) -> None:
    """Cut the log at `path` in place to its newest half, from a line's start, once it passes `most` bytes (LOG_MAX).
    In place, so a stream the service manager holds open on it in append mode goes on writing to it."""
    most = LOG_MAX if most is None else most
    try:
        if path.stat().st_size <= most:
            return
    except OSError:
        return
    kept = path.read_bytes()[-(most // 2):]
    path.write_bytes(kept[kept.find(b"\n") + 1:])


def writes_to(stream, path: Path) -> bool:
    """Whether `stream` writes to the file at `path`."""
    try:
        return os.path.samestat(os.fstat(stream.fileno()), os.stat(path))
    except (OSError, AttributeError, ValueError):
        return False


def run_quietly(argv: list[str]) -> tuple[int, str]:
    """Run one install, remove or query command, and return its exit code and output."""
    try:
        done = subprocess.run([portable.program(argv[0]), *argv[1:]], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def install(config: dict, args) -> int:
    """`colony host`: name what this computer lacks, then install the host to start at every login, start it now, and
    say how to stop it."""
    missing = cli.join_missing(config, args)
    for item in missing:
        print("missing:", item)
    if missing and not args.dry_run:
        print(f"{cli.NAME} host: nothing installed. Fix each missing step, then run `{cli.NAME} host` again.")
        return 1
    kind, root = system(), cli.repo_root()
    found = definition(config, kind, root, run_argv())
    what = {"windows": "a Task Scheduler task at logon", "darwin": "a launchd agent",
            "linux": "a systemd user unit"}[kind]
    if args.dry_run:
        print(f"dry run: would write {found['file']} and install {what}, {label(config)}:")
        for command in found["install"]:
            print("  " + shlex.join(command))
        return 0
    if running(found):  # installed already: start it fresh, so a new colony version runs
        for command in found["remove"]:
            run_quietly(command)
    found["file"].parent.mkdir(parents=True, exist_ok=True)
    found["file"].write_text(found["text"], encoding=found["encoding"], newline="\n")
    for step, command in enumerate(found["install"]):
        code, out = run_quietly(command)
        if code:
            if step == 0:  # nothing is installed, so `--status` must not call the file an installed host
                found["file"].unlink(missing_ok=True)
            raise cli.ColonyError(f"`{shlex.join(command)}` failed: {out.strip()[:300]}")
    print(f"{presence.computer()} is a host now, as {what}, {label(config)}: it starts at every login and reports "
          f"this computer's room every {RUN_EVERY // 60} minutes. Log: {log_path(config)}.")
    print(f"`{cli.NAME} host --status` says whether it runs; `{cli.NAME} host --stop` removes it.")
    if kind == "darwin" and (held := protected(root, Path(run_argv()[0]))):
        print(f"Warning: {held} is a folder macOS guards, and a launchd agent waits there until you allow Python into "
              f"it in System Settings, Privacy & Security; a clone outside it needs nothing.")
    return 0


GUARDED = ("Desktop", "Documents", "Downloads")  # the home folders macOS keeps from a launchd agent until allowed


def protected(*paths: Path, home: Path | None = None) -> str:
    """The first home folder macOS guards that holds one of `paths`, such as ~/Desktop, or ""."""
    home = home or Path.home()
    for path in paths:
        for name in GUARDED:
            if path.resolve().is_relative_to((home / name).resolve()):
                return f"~/{name}"
    return ""


def running(found: dict) -> bool:
    code, out = run_quietly(found["query"])
    return code == 0 and found["running"] in out


def stop(config: dict, args) -> int:
    """`colony host --stop`: stop the host and remove what starts it at login."""
    found = definition(config, system(), cli.repo_root(), run_argv())
    if not found["file"].exists() and not running(found):
        print(f"No host runs here: {label(config)} is not installed.")
        return 0
    for command in found["remove"]:
        run_quietly(command)
    found["file"].unlink(missing_ok=True)
    if system() == "linux":
        run_quietly(["systemctl", "--user", "daemon-reload"])
    print(f"Stopped and removed {label(config)}: {presence.computer()} reports no room from now on, and counts as "
          f"gone {presence.STATUS_STALE // 60} minutes after its last report.")
    return 0


def show_status(config: dict, args) -> int:
    """`colony host --status`: whether the host runs here, and when it last reported."""
    from colony import wait

    found = definition(config, system(), cli.repo_root(), run_argv())
    held = wait.read_json(state_path(config), {})
    at = held.get("status_at") if isinstance(held, dict) else None
    last = f"last reported {cli.ago(max(0.0, time.time() - at))} ago" if isinstance(at, (int, float)) \
        else "no report yet"
    if running(found):
        print(f"The host runs here, {label(config)}, {last}.")
        return 0
    installed = "installed but not running" if found["file"].exists() else "not installed"
    print(f"No host runs here: {label(config)} is {installed}; {last}. `{cli.NAME} host` starts it.")
    return 1


def host_command(config: dict, args) -> int:
    """`colony host [--stop|--status|--run]`: install the host, or stop, show or run it. --dry-run is for the install,
    and is refused for --stop and --run, which it would not stop."""
    if getattr(args, "dry_run", False) and (args.keep_running or args.stop):
        raise cli.ColonyError(f"`{cli.NAME} host {'--run' if args.keep_running else '--stop'}` has no dry run, and "
                              "would run for real: nothing ran")
    if args.keep_running:
        return run(config, args)
    if args.stop:
        return stop(config, args)
    if args.status:
        return show_status(config, args)
    return install(config, args)


def add_commands(sub) -> None:
    """cli.py's route to this module: `host`."""
    p = sub.add_parser("host", help="make this computer a host: it starts at every login and reports its room")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--stop", action="store_true", help="stop the host and remove it")
    group.add_argument("--status", action="store_true", help="say whether the host runs here")
    group.add_argument("--run", dest="keep_running", action="store_true", help="report this computer's room until stopped (what the "
                                                          "installed host runs)")
    p.add_argument("--once", action="store_true", help="with --run, report once and end")
    p.add_argument("--person", help="whose computer this is, when $COLONY_PERSON is not set")
    p.add_argument("--account", help="the account whose claude login to check, else the person's first")
    p.add_argument("--dry-run", action="store_true", help="print what would be installed, and install nothing")
    p.set_defaults(run=host_command)
    from colony import hosting

    p = sub.add_parser("host-session", help="what a host's window runs: start the session its launch file names, "
                                              "and say whether it started")
    p.add_argument("file", help="the launch file the host wrote")
    p.set_defaults(run=hosting.host_session)
