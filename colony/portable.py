"""What differs between macOS and Linux, where Colony began, and Windows: a file lock, handing the terminal to a
session, and the shell that runs a repo's commands. On macOS and Linux each helper makes the calls Colony always made."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Callable, Iterator

WINDOWS = os.name == "nt"
RETRY_SECONDS = 0.05  # how often a blocking lock on Windows tries again

if WINDOWS:
    import msvcrt
else:
    import fcntl


@contextmanager
def lock(handle: IO, block: bool = True) -> Iterator[bool]:
    """Hold an exclusive lock on `handle`, one process at a time on this computer, and yield True, then release it.
    With `block` false, yield False at once when another process holds it.

    macOS and Linux use flock. Windows has no fcntl, so it locks the file's first byte with msvcrt, which works on an
    empty file too, since the byte may lie past the end."""
    if not WINDOWS:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if block else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
        return
    while True:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if not block:
                yield False
                return
            time.sleep(RETRY_SECONDS)
    try:
        yield True
    finally:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def needs_utf8() -> bool:
    """Whether this Python reads and writes text in a code page other than UTF-8: Windows' Python outside its UTF-8
    mode, which decodes files and program output as the ANSI code page, such as cp1252, while gh, git and Colony's own
    files are UTF-8. macOS and Linux run in a UTF-8 locale already."""
    return WINDOWS and not sys.flags.utf8_mode


def relaunch_in_utf8(argv: list[str]) -> int:
    """Run this colony command again in Python's UTF-8 mode, and return its exit code."""
    return subprocess.run([sys.executable, "-X", "utf8", "-m", "colony", *argv]).returncode


def is_terminal(stream) -> bool:
    """Whether a person types into `stream`: its isatty() on macOS and Linux. On Windows isatty() is true for the NUL
    device too, as in `colony < NUL` or under Claude Code's Bash tool, so the stream must also have a console mode."""
    if not WINDOWS:
        return stream.isatty()
    if not stream.isatty():
        return False
    import ctypes

    try:
        handle = msvcrt.get_osfhandle(stream.fileno())
    except (OSError, ValueError):  # no handle of its own, such as a test's stand-in stream: its isatty() answers
        return True
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_ulong())))


CREATE_NEW_CONSOLE = 0x00000010  # Windows' process flag for a console window of its own
CREATE_NO_WINDOW = 0x08000000  # Windows' process flag for a console with no window
DETACHED_PROCESS = 0x00000008  # Windows' process flag for no console at all


def window_kind() -> str:
    """What a host opens a session in on Windows: a Windows Terminal tab, else a console window."""
    return "Windows Terminal tab" if shutil.which("wt") else "console window"


WT_WINDOW = "colony-host"  # the Windows Terminal window a host's sessions open in


def window_line(argv: list[str], title: str, cwd: str) -> tuple[list[str], int]:
    """The command that opens `argv` in a window of its own on Windows, never cmux, and its process flags: a new tab in
    the Windows Terminal (`wt`) window named WT_WINDOW, or a new console window when `wt` is missing. `wt` starts
    that window when it's missing and adds the tab to it when it's there; `-w 0`, the most recent window, waited
    without a tab when the only one was the person's own, started from Explorer, which a host's scheduled task can't
    reach. `wt` reads every `;` in its command line as the start of its next command, quoted or not, so each one in
    `argv` goes in escaped, as `\\;`."""
    if wt := shutil.which("wt"):
        return [wt, "-w", WT_WINDOW, "new-tab", "--title", title, "-d", cwd,
                *(part.replace(";", "\\;") for part in [program(argv[0]), *argv[1:]])], 0
    return [program(argv[0]), *argv[1:]], CREATE_NEW_CONSOLE


def new_window(argv: list[str], title: str, cwd: str, env: dict[str, str]) -> subprocess.Popen:
    """Open `argv` in a window of its own (window_line) and return at once with the process that opened it: `wt`,
    which ends once the tab opens, or `argv` itself in a console window."""
    line, flags = window_line(argv, title, cwd)
    return subprocess.Popen(line, cwd=cwd, env=env, creationflags=flags)


def has_console() -> bool:
    """Whether this process has a console: always on macOS and Linux, where it doesn't matter, even with WINDOWS set
    to take Windows' paths there, since their Python has no Windows calls. On Windows not under pythonw.exe, which a
    host's logon task runs (host.run_argv)."""
    import ctypes

    windll = getattr(ctypes, "windll", None)
    if not WINDOWS or windll is None:
        return True
    return bool(windll.kernel32.GetConsoleCP())  # 0, a failure, when there's no console


def hide_child_windows() -> bool:
    """In a Windows process with no console, such as a host: start every program it runs with no window, and return
    True. Windows gives each console program such a process starts a console of its own, and Windows 11 shows each one
    as an empty Windows Terminal window. A host runs git, gh and claude a few times a minute, so before this, the
    empty windows piled up on the person's screen and slowed the computer. With CREATE_NO_WINDOW the program gets a
    console with no window, and the programs it starts in turn share it. A program started with CREATE_NEW_CONSOLE,
    such as a session's console window, or with DETACHED_PROCESS keeps its own flags. Anywhere else this does nothing
    and returns False."""
    if not WINDOWS or has_console():
        return False
    start = subprocess.Popen.__init__
    if getattr(start, "hides_windows", False):
        return True

    def windowless(self, *args, creationflags: int = 0, **kwargs):
        if not creationflags & (CREATE_NEW_CONSOLE | DETACHED_PROCESS):
            creationflags |= CREATE_NO_WINDOW
        start(self, *args, creationflags=creationflags, **kwargs)

    windowless.hides_windows = True
    subprocess.Popen.__init__ = windowless
    return True


def console_python() -> str:
    """The Python that runs Colony, with a console: python.exe in place of the windowless pythonw.exe a Windows host
    runs under (host.run_argv), whose child would have no console to type into."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe" and (console := python.with_name("python.exe")).is_file():
        return str(console)
    return str(python)


def program(name: str, path: str | None = None) -> str:
    """The path to run a program by: its name on macOS and Linux. On Windows, the full path from PATH, or from `path`,
    because a program installed as a .cmd shim, as npm installs one, starts only by its full path without a shell."""
    return (shutil.which(name, path=path) or name) if WINDOWS else name


PYTHON_NAMES = ("python3", "python")


def real_python(name: str, path: str) -> bool:
    """Whether `name` on `path` finds a Python: Windows' App execution alias in WindowsApps only opens the Store."""
    found = shutil.which(name, path=path)
    return bool(found) and "windowsapps" not in found.lower()


def with_python(env: dict[str, str] | None) -> dict[str, str] | None:
    """The env a repo's command runs with. On Windows, where `python3` is usually missing or the Store's alias, a
    folder at the front of PATH holds `python3` and `python` for the Python that runs Colony, as a .cmd for cmd.exe
    and a script for Git's bash, so a check line written on a Mac, such as `python3 tools/check.py`, and the checks
    that script starts in turn, run the same. A real Python already on PATH stays; macOS and Linux keep `env`."""
    if not WINDOWS:
        return env
    merged = dict(os.environ if env is None else env)
    path = merged.get("PATH", "")
    missing = [name for name in PYTHON_NAMES if not real_python(name, path)]
    if not missing:
        return env
    folder = Path.home() / ".colony" / "python"
    folder.mkdir(parents=True, exist_ok=True)
    for name in missing:
        (folder / f"{name}.cmd").write_text(f'@"{sys.executable}" %*\r\n', newline="\n")
        script = folder / name
        script.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n', newline="\n")
        script.chmod(0o755)
    merged["PATH"] = os.pathsep.join([str(folder), path])
    return merged


def process_env(inherited: dict[str, str], env: dict[str, str], default_dir: bool) -> dict[str, str]:
    """The environment a session's process starts with: the caller's, then the session's own. On Windows, a session on
    the default settings folder also drops an inherited CLAUDE_CONFIG_DIR here, the work `env -u` does on macOS and
    Linux (cli.claude_argv), since Windows has no `env`."""
    merged = {**inherited, **env}
    if WINDOWS and default_dir and "CLAUDE_CONFIG_DIR" not in env:
        merged.pop("CLAUDE_CONFIG_DIR", None)
    return merged


def hand_over(argv: list[str], env: dict[str, str] | None = None) -> int:
    """Hand this terminal to `argv`. macOS and Linux replace this process with it, so this never returns. Windows has no
    such exec: its os.exec* starts a new process and ends this one, and the shell and the session then both read the
    keyboard. There `argv` runs as a child, and its exit code comes back."""
    if not WINDOWS:
        if env is None:
            os.execvp(argv[0], argv)
        os.execvpe(argv[0], argv, env)
    return subprocess.run([program(argv[0]), *argv[1:]], env=env).returncode


def git_bash() -> str | None:
    """Git for Windows' bash, the one Claude Code's Bash tool runs: $CLAUDE_CODE_GIT_BASH_PATH, else the bash.exe
    beside git, else None. A bare `bash` on PATH is not trusted, because C:\\Windows\\System32\\bash.exe opens WSL."""
    named = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH", "")
    if named and Path(named).is_file():
        return named
    git = shutil.which("git")
    if not git:
        return None
    git_path = Path(git).resolve()
    for root in (git_path.parent.parent, git_path.parent.parent.parent):  # Git\cmd\git.exe, Git\mingw64\bin\git.exe
        bash = root / "bin" / "bash.exe"
        if bash.is_file():
            return str(bash)
    return None


SHELL_COMMAND = "COLONY_SHELL_COMMAND"  # where a repo's command rides into Git's bash on Windows (shell)


def shell(command: str, env: dict[str, str] | None) -> tuple[str | list[str], bool, dict[str, str] | None]:
    """What subprocess runs for a repo's shell command: its args, its `shell` flag and its env. macOS and Linux run the
    command as it is through /bin/sh, with `env` unchanged.

    Windows runs it through Git's bash, so a colony.toml written on a Mac, with `&&`, `~`, `$VAR` and single quotes,
    runs the same. The command rides in $COLONY_SHELL_COMMAND and not on the command line, because Git's bash rewrites
    a Windows command line: it globs `[`, `*` and `?`, and drops backslashes. Without Git's bash, cmd.exe runs it.
    Either way `python3` runs this Python when PATH has none (with_python)."""
    if WINDOWS:
        env = with_python(env)
        bash = git_bash()
        if bash:
            base = env if env is not None else os.environ
            return [bash, "-c", f'eval "${SHELL_COMMAND}"'], False, {**base, SHELL_COMMAND: command}
    return command, True, env


def quote(text: str) -> str:
    """`text` as one word of a repo's shell command, quoted for the shell that runs it (shell): POSIX quoting on macOS
    and Linux and in Git's bash on Windows, and cmd.exe's quoting on Windows without Git's bash."""
    if WINDOWS and not git_bash():
        return subprocess.list2cmdline([text])
    return shlex.quote(text)


def start_group(cmd, **kwargs) -> subprocess.Popen:
    """Start a program as subprocess.Popen(cmd, **kwargs) does, in its own process group, so stop_group can end it
    with every process it started, such as a dev server an agent ran: a new session on macOS and Linux. On Windows a
    new process group, which keeps a console's Ctrl-C from it, and a job object it and every process it starts belong
    to. `taskkill /T` alone missed a process started while it ran: a venv's python.exe is a launcher that starts the
    real interpreter, so an agent's tree grows for a while after it starts. The job doesn't end its processes when
    this one ends, so a program started to outlive it does."""
    if not WINDOWS:
        return subprocess.Popen(cmd, **kwargs, start_new_session=True)
    return in_job(subprocess.Popen(cmd, **kwargs, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP))


def in_job(proc: subprocess.Popen) -> subprocess.Popen:
    """On Windows, put a process just started into a job object of its own, which every process it starts from then
    on joins too, so end_job ends them all; the job is `proc.job`, and none is set when Windows refuses, as for a
    process that already ended. Returns `proc`."""
    import ctypes
    import weakref
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel32.CreateJobObjectW(None, None)
    if job and kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(proc._handle))):
        proc.job = job  # type: ignore[attr-defined]
        weakref.finalize(proc, kernel32.CloseHandle, wintypes.HANDLE(job))
    elif job:
        kernel32.CloseHandle(wintypes.HANDLE(job))
    return proc


def stop_group(proc: subprocess.Popen) -> None:
    """End a program started with start_group, and everything it started: SIGTERM to its group, then up to 5 seconds
    later SIGKILL to whatever of the group is left, on macOS and Linux. On Windows every process of its job, or
    `taskkill /T /F` on its tree when it has none, such as one that ended before its job could take it."""
    stop_groups([proc])


def stop_groups(procs: list[subprocess.Popen]) -> None:
    """End several programs started with start_group at once, as stop_group ends one: every group gets SIGTERM first,
    and SIGKILL goes to whatever is left 5 seconds later."""
    if WINDOWS:
        for proc in procs:
            end_job(proc)
            proc.wait()
        return
    import signal

    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, None)):
        for proc in procs:
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = None if wait is None else time.monotonic() + wait
        for proc in procs:
            try:
                proc.wait(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass


def end_job(proc: subprocess.Popen) -> None:
    """On Windows, end a process put in a job (in_job) and every process of its job at once, or its tree with
    `taskkill /T /F` when it has no job. It doesn't wait for them."""
    import ctypes
    from ctypes import wintypes

    job = getattr(proc, "job", None)
    if not (job and ctypes.windll.kernel32.TerminateJobObject(wintypes.HANDLE(job), 1)):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)


DRAIN_SECONDS = 0.5  # how long run_within reads the pipes of a program it ended at its timeout, on Windows


def run_within(cmd, timeout: float | None, input=None, **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run(cmd, input=input, timeout=timeout, **kwargs), with a timeout that holds on Windows whatever the
    program starts. There run() kills only the program at the timeout and then reads its pipes to their end, so a
    process the program started, such as the script a .cmd shim or a version manager runs, or the helper `git push`
    starts, held run() until it ended: a hook's 3 s budget took the 30 s a hanging gh slept. Here the program runs in
    a job (in_job), and at the timeout the whole job ends (end_job); its pipes are then read for DRAIN_SECONDS at
    most, and a process outside the job that still holds one is left behind, never waited on. Text input goes in as
    it is, since Windows' text mode would write each \\n of it as \\r\\n. macOS and Linux keep run(), which waits only
    for the program itself, and so does a test there that sets WINDOWS, since that Python makes no job."""
    if os.name != "nt":
        return subprocess.run(cmd, input=input, timeout=timeout, **kwargs)
    return run_as_job(cmd, timeout, input, in_job, end_job, **kwargs)


def run_as_job(cmd, timeout: float | None, input, join: Callable, end: Callable,
               **kwargs) -> subprocess.CompletedProcess:
    """run_within's work on Windows, with the calls that put the program in its job, `join(proc)`, and end that job,
    `end(proc)`, given, so a test on macOS and Linux runs the same steps with a process group in their place."""
    if kwargs.pop("capture_output", False):
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE
    proc = join(subprocess.Popen(cmd, **kwargs))
    if input is not None:
        feed(proc, input)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        end(proc)
        try:
            proc.communicate(timeout=DRAIN_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        raise subprocess.TimeoutExpired(proc.args, timeout) from None
    except BaseException:
        end(proc)
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def feed(proc: subprocess.Popen, data) -> None:
    """Write `data` to a process's stdin and close it, on a thread of its own, so a program that never reads it holds
    no caller past its timeout (run_within): Python's communicate() writes stdin before it waits on anything. Text
    goes in encoded as the stream's own encoding, past its newline translation. proc.stdin is cleared, so
    communicate() leaves it alone."""
    import threading

    stream, proc.stdin = proc.stdin, None
    raw = getattr(stream, "buffer", stream)
    if isinstance(data, str):
        data = data.encode(stream.encoding, stream.errors)

    def write() -> None:
        try:
            if data:
                raw.write(data)
                raw.flush()
        except (OSError, ValueError):  # the program ended or closed its stdin first
            pass
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    threading.Thread(target=write, daemon=True).start()


CTRL_BREAKS: list = []  # the handlers on_ctrl_break set, kept alive while Windows may call them


def on_ctrl_break(callback: Callable[[], None]) -> Callable[[], None]:
    """On Windows, call callback() on a console's Ctrl-Break, on the thread Windows starts for it, ahead of Python's
    own handler. Returns what takes it off again; elsewhere it does nothing."""
    if not WINDOWS:
        return lambda: None
    import ctypes
    import signal
    from ctypes import wintypes

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    def handler(event: int) -> bool:
        if event != signal.CTRL_BREAK_EVENT:
            return False
        callback()
        return True

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetConsoleCtrlHandler(handler, True)
    CTRL_BREAKS.append(handler)

    def off() -> None:
        kernel32.SetConsoleCtrlHandler(handler, False)
        CTRL_BREAKS.remove(handler)

    return off


WAIT_STEP = 0.5  # seconds between the checks waited() makes on Windows, so a Ctrl-C's handler runs within one


def waited(what, timeout: float | None = None):
    """A future's result, or a process's exit code, once it has one, as `what.result(timeout)` or `what.wait(timeout)`
    gives it. On Windows a signal handler runs only once the main thread's wait returns: no Python can break into a
    process wait there, and before 3.14 none can break into a wait on a future or a lock either (3.14 made those
    waits take Ctrl-C). So on Windows this waits in WAIT_STEP steps, and Ctrl-C stops a batch within one of them
    rather than once the agent it waits on ends."""
    from concurrent import futures

    future = isinstance(what, futures.Future)
    if not WINDOWS or (future and sys.version_info >= (3, 14)):
        return what.result(timeout) if future else what.wait(timeout)
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        left = None if end is None else end - time.monotonic()
        step = WAIT_STEP if left is None else max(0.0, min(WAIT_STEP, left))
        if future:
            if futures.wait([what], step).done:
                return what.result()
        else:
            try:
                return what.wait(step)
            except subprocess.TimeoutExpired:
                pass
        if left is not None and left <= WAIT_STEP:
            if future:
                raise futures.TimeoutError()
            raise subprocess.TimeoutExpired(what.args, timeout)


def native(path: str) -> str:
    """A path as this system writes it: unchanged on macOS and Linux. On Windows with backslashes throughout, since
    `~` there expands to C:\\Users\\<name>/... and git prints C:/..., and a mixed path prints and compares unlike."""
    return os.path.normpath(path) if WINDOWS else path


def same_path(a: str, b: str, windows: bool = WINDOWS) -> bool:
    """Whether two absolute paths name one folder, as Claude Code keys its projects. On Windows its state file holds
    both C:\\Users\\... and C:/Users/..., and case doesn't count there, so neither slashes nor case do; on macOS and
    Linux only a trailing slash is ignored."""
    def key(path: str) -> str:
        path = path.replace("\\", "/") if windows else path
        path = path.rstrip("/") or "/"
        return path.casefold() if windows else path
    return key(a) == key(b)


MAX_PATH = 260  # Windows' path limit, in characters, unless the computer turned long paths on (LongPathsEnabled)
LONG_PREFIX = "\\\\?\\"  # the prefix that takes a Windows path past MAX_PATH: \\?\C:\...


def too_long(path: Path | str) -> bool:
    """Whether Windows refuses this path at its plain length: on Windows, MAX_PATH characters or more once it is made
    absolute, as Windows counts a relative path from the working folder."""
    return WINDOWS and len(os.path.abspath(path)) >= MAX_PATH


def long_path(path: Path) -> Path:
    """The path to read or test a file by: unchanged under MAX_PATH and on macOS and Linux, and on Windows past it, the
    absolute path behind the long-path prefix, which Windows reads at any length. A worktree under `.worktrees/` adds
    its folder to a repo's longest names, so a vault file can pass the limit there. The prefix turns off Windows'
    own clean-up of a path, so the path is made absolute, with each `..` resolved, first."""
    if str(path).startswith(LONG_PREFIX) or not too_long(path):
        return path
    return Path(LONG_PREFIX + os.path.abspath(path))


LINK_MODE = "120000"  # the index mode git gives a symbolic link
FIX_LINKS = "colony fix-links"
DEVELOPER_MODE = "turn on Developer Mode (Settings > System > For developers)"


def _git(cwd: Path, *args: str) -> str:
    """A read-only git command's output in `cwd`, or "" when it fails."""
    run = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8")
    return run.stdout if run.returncode == 0 else ""


def can_symlink() -> bool:
    """Whether this process may make a symbolic link: always on macOS and Linux. Windows allows it only with Developer
    Mode on, or as an administrator."""
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        try:
            os.symlink("target", Path(folder) / "link")
        except OSError:
            return False
    return True


def index_links(checkout: Path) -> dict[str, str]:
    """Each symbolic link in a checkout's index, by its path, with its blob's id, which holds the link's target."""
    links = {}
    for line in _git(checkout, "ls-files", "-s", "-z").split("\0"):
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[0] == LINK_MODE:
            links[path] = parts[1]
    return links


def stubs(checkout: Path, links: dict[str, str]) -> list[str]:
    """The links git wrote as plain files in a checkout, as it does with core.symlinks false: one-line text files
    holding the target."""
    return [path for path in links if (checkout / path).is_file() and not (checkout / path).is_symlink()]


def symlinks_on(root: Path) -> bool:
    """Whether git makes real links in this repo: its core.symlinks."""
    return _git(root, "config", "--bool", "core.symlinks").strip() == "true"


def links_note(root: Path) -> str:
    """One line telling a person on Windows that their repo's symbolic links are plain text files, or would become
    them, and how to fix it, or "" when they are fine. On Windows, git writes a link as a text file holding its target
    when core.symlinks is false or it may not make links, so a linked rule or skill silently never loads. macOS and
    Linux make links always, so there it is always ""."""
    if not WINDOWS:
        return ""
    links = index_links(root)
    if not links:
        return ""
    plain = stubs(root, links)
    if not plain and symlinks_on(root):
        return ""
    allowed = can_symlink()
    if not plain and allowed:  # core.symlinks is off, but every link is a link: a fresh checkout would break them
        return (f"colony: this repo has {len(links)} symbolic links but git's core.symlinks is off here, so new "
                f"checkouts write them as text files. Run `{FIX_LINKS}`.")
    what = (f"{len(plain)} of this repo's {len(links)} symbolic links are plain text files here"
            if plain else f"this repo has {len(links)} symbolic links but this computer can't make links")
    how = f"{DEVELOPER_MODE}, then run `{FIX_LINKS}`" if not allowed else f"run `{FIX_LINKS}`"
    return f"colony: {what}, so the rules and skills they point to don't load. To fix it, {how}."


def checkouts(root: Path) -> list[Path]:
    """The repo's checkout and every worktree of it that still exists on disk."""
    found = []
    for line in _git(root, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):])
            if path.is_dir():
                found.append(path)
    return found or [root]


def blobs(root: Path, ids: list[str]) -> dict[str, bytes]:
    """Each blob's content, by its id, read with one `git cat-file --batch`."""
    if not ids:
        return {}
    unique = sorted(set(ids))
    run = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=("\n".join(unique) + "\n").encode(),
                         capture_output=True, check=True)
    out, found, at = run.stdout, {}, 0
    for _ in unique:
        end = out.index(b"\n", at)
        blob_id, _, size = out[at:end].decode().split()
        at = end + 1
        found[blob_id] = out[at:at + int(size)]
        at += int(size) + 1
    return found


def make_link(path: Path, target: str) -> None:
    """Make `path` a symbolic link to `target`, a relative path with forward slashes as git stores it. Windows needs
    backslashes in a relative target, and its own kind of link for a folder, as Git for Windows makes them."""
    if WINDOWS:
        target = target.replace("/", "\\")
    os.symlink(target, path, target_is_directory=(path.parent / target).is_dir())


def repair_links(root: Path) -> dict:
    """Turn on core.symlinks and turn each link git wrote as a plain file back into a link, in the repo and every
    worktree. Only an untouched stub, whose text is exactly its target, becomes a link: an edited one is kept, and
    named. Returns the counts: `checkouts`, `restored`, `already` (links already), `missing` and `edited` (paths)."""
    subprocess.run(["git", "-C", str(root), "config", "core.symlinks", "true"], check=True, capture_output=True)
    report: dict = {"checkouts": 0, "restored": 0, "already": 0, "missing": 0, "edited": []}
    for checkout in checkouts(root):
        links = index_links(checkout)
        if not links:
            continue
        report["checkouts"] += 1
        plain = stubs(checkout, links)
        report["already"] += sum(1 for path in links if (checkout / path).is_symlink())
        report["missing"] += sum(1 for path in links if not os.path.lexists(checkout / path))
        targets = blobs(checkout, [links[path] for path in plain])
        changed = False
        for path in plain:
            file = checkout / path
            target = targets[links[path]]
            if file.read_bytes() != target:
                report["edited"].append(str(file))
                continue
            file.unlink()
            make_link(file, target.decode())
            report["restored"] += 1
            changed = True
        if changed:
            _git(checkout, "update-index", "-q", "--refresh")
    return report
