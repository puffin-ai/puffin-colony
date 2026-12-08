"""Tests for `colony host`: the prerequisite checks, what keeps it running on Windows, macOS and Linux, its status
comment and who may write one, each account's one cap across computers, and the permission mode a session on
another computer opens in."""
import argparse
import json
import subprocess
import sys
import time
import xml.dom.minidom
from pathlib import Path

import pytest

from conftest import stub_path
from test_capacity import CONFIG, running, usage
from colony import accounts, boot, capacity, cli, host, hosting, portable, presence, transport, wait

PEOPLE = '[people]\nlogins = ["ana-gh", "ben-gh"]\n[people.ana]\nlogin = "ana-gh"\n'


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo with the capacity tests' config and ana's login, run from inside it, on a HOME with the account folders."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", stub_path(tmp_path / "bin"))
    for key in ("CLAUDE_CONFIG_DIR", cli.SESSION_ENV, wait.LEAD_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    for name in ("main", "team", "spare"):
        (tmp_path / name).mkdir()
    root = tmp_path / "host"
    (root / ".colony").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".colony" / "colony.toml").write_text(CONFIG.replace("[people.ana]\n", "") + PEOPLE
                                                  + 'accounts = ["main", "team", "spare"]\n')
    monkeypatch.chdir(root)
    return root


def args(**more) -> argparse.Namespace:
    found = argparse.Namespace(person="ana", account=None, dry_run=False, once=True, keep_running=False, stop=False,
                               status=False)
    vars(found).update(more)
    return found


def machine(monkeypatch, cores=8, load=1.5, free=12.0):
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(cores, 32.0, free, 200.0, load))


# 1. The prerequisite checks, and what keeps the host running


def test_host_names_each_missing_step_and_installs_nothing(repo, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(host, "run_quietly", lambda argv: calls.append(argv) or (0, ""))
    assert host.install(cli.load_config(), args()) == 1
    out = capsys.readouterr().out
    assert "missing: a clone of acme/demo" in out and "missing: claude: install Claude Code" in out
    assert "missing: gh auth: run `gh auth login`" in out and "nothing installed" in out
    assert calls == [] and not list(repo.parent.rglob("colony-host-demo.*"))


@pytest.mark.parametrize("kind", ["windows", "darwin", "linux"])
def test_the_host_installs_to_start_at_login_and_stop_removes_it(repo, monkeypatch, capsys, kind):
    monkeypatch.setattr(cli, "join_missing", lambda config, args: [])
    monkeypatch.setattr(host, "system", lambda: kind)
    calls, state = [], {"on": False}

    def run_quietly(argv):
        calls.append(argv)
        if argv == found["install"][-1]:
            state["on"] = True
        if argv in found["remove"]:
            state["on"] = False
        return 0, found["running"] if state["on"] and argv == found["query"] else ""
    monkeypatch.setattr(host, "run_quietly", run_quietly)
    config = cli.load_config()
    found = host.definition(config, kind, repo, host.run_argv())
    assert host.install(config, args()) == 0
    assert found["file"].read_text(encoding=found["encoding"]) == found["text"]
    assert all(command in calls for command in found["install"])
    assert "is a host now" in capsys.readouterr().out
    assert host.show_status(config, args()) == 0 and "The host runs here" in capsys.readouterr().out
    assert host.stop(config, args()) == 0 and not found["file"].exists()
    assert all(command in calls for command in found["remove"])
    assert host.show_status(config, args()) == 1 and "not installed" in capsys.readouterr().out


def test_the_windows_task_starts_at_logon_with_no_window_and_restarts(repo):
    found = host.definition(cli.load_config(), "windows", Path("C:/src/demo"),
                            ["C:/py/pythonw.exe", "-X", "utf8", "-m", "colony", "host", "--run"])
    task = xml.dom.minidom.parseString(found["text"].replace('encoding="UTF-16"', ""))
    assert task.getElementsByTagName("LogonTrigger")
    assert task.getElementsByTagName("Command")[0].firstChild.data == "C:/py/pythonw.exe"
    assert task.getElementsByTagName("Arguments")[0].firstChild.data == "-X utf8 -m colony host --run"
    assert task.getElementsByTagName("WorkingDirectory")[0].firstChild.data == str(Path("C:/src/demo"))  # C:\ there
    assert task.getElementsByTagName("ExecutionTimeLimit")[0].firstChild.data == "PT0S"  # runs for good
    assert task.getElementsByTagName("RestartOnFailure")
    assert found["encoding"] == "utf-16"  # schtasks /XML reads UTF-16
    assert found["install"][0][:4] == ["schtasks", "/Create", "/TN", "colony-host-demo"]
    assert ["schtasks", "/Delete", "/TN", "colony-host-demo", "/F"] in found["remove"]


def test_the_windows_task_names_its_user_so_no_administrator_is_needed(repo, monkeypatch):
    monkeypatch.setenv("USERDOMAIN", "ANA-PC")
    monkeypatch.setenv("USERNAME", "ana")
    found = host.definition(cli.load_config(), "windows", Path("C:/src/demo"), ["C:/py/pythonw.exe"])
    task = xml.dom.minidom.parseString(found["text"].replace('encoding="UTF-16"', ""))
    for part in ("LogonTrigger", "Principal"):  # a logon trigger with no user means any user's, an administrator's job
        users = task.getElementsByTagName(part)[0].getElementsByTagName("UserId")
        assert users and users[0].firstChild.data == "ANA-PC\\ana"


def test_a_host_that_failed_to_install_is_not_called_installed(repo, monkeypatch, capsys):
    monkeypatch.setattr(cli, "join_missing", lambda config, args: [])
    monkeypatch.setattr(host, "system", lambda: "windows")
    config = cli.load_config()
    found = host.definition(config, "windows", repo, host.run_argv())
    monkeypatch.setattr(host, "run_quietly", lambda argv: (1, "ERROR: Access is denied.") if argv == found["install"][0]
                        else (1, ""))
    with pytest.raises(cli.ColonyError, match="Access is denied"):
        host.install(config, args())
    assert not found["file"].exists()
    assert host.show_status(config, args()) == 1 and "is not installed" in capsys.readouterr().out


def test_the_launchd_agent_and_systemd_unit_run_at_login_and_keep_alive(repo, tmp_path):
    argv = ["/py/python", "-X", "utf8", "-m", "colony", "host", "--run"]
    agent = host.definition(cli.load_config(), "darwin", repo, argv, home=tmp_path)
    assert agent["file"] == tmp_path / "Library" / "LaunchAgents" / "colony-host-demo.plist"
    for part in ("<key>RunAtLoad</key><true/>", "<key>KeepAlive</key><true/>", "<string>--run</string>",
                 f"<key>WorkingDirectory</key><string>{repo}</string>"):
        assert part in agent["text"]
    assert agent["install"][0][:2] == ["launchctl", "bootstrap"]
    unit = host.definition(cli.load_config(), "linux", repo, argv, home=tmp_path)
    assert unit["file"] == tmp_path / ".config" / "systemd" / "user" / "colony-host-demo.service"
    for part in ("ExecStart=/py/python -X utf8 -m colony host --run", "Restart=always", "WantedBy=default.target"):
        assert part in unit["text"]
    assert ["systemctl", "--user", "enable", "--now", "colony-host-demo"] in unit["install"]


def one_round(repo, monkeypatch) -> Path:
    """Stub one host round that reports the room and serves one request, on this test's home; returns host.log."""
    monkeypatch.setenv("USERPROFILE", str(repo.parent))  # Path.home() on Windows
    monkeypatch.setattr(host, "report", lambda config, args: True)
    monkeypatch.setattr(hosting, "serve", lambda config, person: ["opened builder-3"])
    monkeypatch.setattr(hosting, "stop_orphans", lambda config: [])  # no helper here outlived its lead
    monkeypatch.setattr(presence, "computer", lambda: "Ana-PC")
    return host.log_path(cli.load_config())


def test_the_host_writes_its_own_log_with_no_console(repo, monkeypatch):
    """The Windows task runs pythonw, whose stdout and stderr are None: the round's lines still reach host.log."""
    log = one_round(repo, monkeypatch)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert host.run(cli.load_config(), args()) == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert [line[20:] for line in lines] == ["the host started on Ana-PC", "reported Ana-PC's room", "opened builder-3"]


def test_4281_each_report_pass_stops_the_hosts_helpers_whose_lead_is_gone(repo, monkeypatch):
    log = one_round(repo, monkeypatch)
    monkeypatch.setattr(hosting, "stop_orphans", lambda config: ["host-ana-pc stopped builder-5 on Ana-PC"])
    assert host.run(cli.load_config(), args()) == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert [line[20:] for line in lines] == ["the host started on Ana-PC", "reported Ana-PC's room",
                                             "host-ana-pc stopped builder-5 on Ana-PC", "opened builder-3"]


def test_the_launchd_log_gets_each_line_once_and_stays_small(repo, monkeypatch):
    """launchd points stdout at host.log too, so the host writes each line there once; past LOG_MAX it cuts the log
    to its newest half, from a line's start."""
    log = one_round(repo, monkeypatch)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as out:
        monkeypatch.setattr(sys, "stdout", out)
        assert host.run(cli.load_config(), args()) == 0
    assert log.read_text(encoding="utf-8").count("reported Ana-PC's room") == 1
    monkeypatch.setattr(host, "LOG_MAX", 100)
    log.write_text("".join(f"old line {n:02}\n" for n in range(20)), encoding="utf-8")
    host.log(cli.load_config(), "newest")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("old line") and len(lines) < 10 and lines[-1].endswith(" newest")


# 2. The host's status comment


def test_the_host_reports_its_room_and_each_signed_in_account(repo, monkeypatch):
    machine(monkeypatch)
    usage(repo.parent / "main", five=40, week=63)
    monkeypatch.setattr(cli, "signed_in", lambda folder: not folder.endswith("spare"))
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: None)
    monkeypatch.setattr(cli, "running_sessions", lambda config: [running("builder-3", repo.parent / "main")])
    monkeypatch.setattr(presence, "computer", lambda: "Ana-PC")
    status = host.status(cli.load_config(), args(), now=time.time())
    assert (status.name, status.kind, status.person, status.computer) == ("host-ana-pc", "host", "ana", "Ana-PC")
    room = status.host
    assert (room["cores"], room["load"], room["free_memory_gb"], room["helpers"]) == (8, 1.5, 12.0, ["builder-3"])
    assert room["max_helpers"] == 4 and room["open_now"] == 3 and room["busy"] is False
    assert [a["name"] for a in room["accounts"]] == ["main", "team"]  # spare is signed out here
    assert room["accounts"][0]["room"].startswith("main: 5h 40%") and "at" in room["accounts"][0]
    assert room["accounts"][1]["room"] == "team: no reading"
    parsed = presence.parse(presence.body(status), 7)
    assert parsed.kind == "host" and parsed.host == room  # the comment round-trips


def comments(monkeypatch, found: list[dict]) -> None:
    monkeypatch.setattr(presence, "read_comments", lambda config: found)


def comment(status: presence.Status, login: str) -> dict:
    return {"id": 1, "user": {"login": login}, "body": presence.body(status)}


def a_host(computer="Ana-PC", person="ana", at=None, helpers=()) -> presence.Status:
    return presence.Status(presence.host_name(computer), "host", person=person, computer=computer,
                           at=at or time.time(), room=["main: 5h 10%"],
                           host={"os": "windows", "cores": 8, "load": 0.5, "free_memory_gb": 9.5, "max_helpers": 4,
                                 "open_now": 3, "busy": False, "why": [], "helpers": list(helpers),
                                 "accounts": [{"name": "main", "room": "main: 5h 10%, read 1 min ago", "at": 1.0}]})


def test_who_capacity_and_accounts_show_a_live_host_with_its_room(repo, monkeypatch, capsys):
    comments(monkeypatch, [comment(a_host(helpers=["builder-5"]), "ana-gh")])
    monkeypatch.setattr(cli, "running_sessions", lambda config: [])
    machine(monkeypatch)
    config = cli.load_config()
    presence.who(config, argparse.Namespace(person="ana"))
    out = capsys.readouterr().out
    line = ("- Ana-PC (ana), 0 s ago: windows, 8 cores, load 0.5, 9.5 GB memory free, helpers 1 of 4 "
            "(builder-5), 3 more now. Accounts: main: 5h 10%, read 1 min ago.")
    assert "Hosts (1):\n" + line in out
    assert "Helpers: none alive." in out  # a host is no helper
    capacity.show(config, argparse.Namespace(person="ana", json=False))
    assert line in capsys.readouterr().out
    accounts.list_accounts(config, argparse.Namespace(json=False))
    assert line in capsys.readouterr().out


def test_a_host_comment_from_a_login_not_the_persons_is_ignored(repo, monkeypatch):
    config = cli.load_config()
    comments(monkeypatch, [comment(a_host(computer="Fake-PC"), "ben-gh")])  # a teammate's login, not ana's
    assert presence.hosts(presence.read(config)) == []
    comments(monkeypatch, [comment(a_host(computer="Fake-PC"), "stranger")])
    assert presence.hosts(presence.read(config)) == []
    comments(monkeypatch, [comment(a_host(), "ana-gh")])
    assert [s.computer for s in presence.hosts(presence.read(config))] == ["Ana-PC"]


def test_a_host_whose_comment_is_stale_counts_as_gone(repo, monkeypatch):
    stale = a_host(at=time.time() - presence.STATUS_STALE - 1)
    assert presence.hosts(presence.live([stale])) == []


def test_a_forged_host_field_falls_back_to_its_default():
    status = a_host(helpers=["builder-1", "Not A Name!"])
    forged = presence.body(status).replace('"cores":8', '"cores":"lots"').replace('"load":0.5', '"load":"high"')
    parsed = presence.parse(forged.replace('"os":"windows"', '"os":"plan9"'))
    assert (parsed.host["cores"], parsed.host["load"], parsed.host["os"]) == (0, 0.0, "")
    assert parsed.host["helpers"] == ["builder-1"]


# 3. One cap per account across computers


def test_an_accounts_helpers_on_two_computers_count_against_its_one_cap(repo, monkeypatch):
    config = cli.load_config(None)
    config["pool"] = {"max_busy": 2}
    pool = capacity.policy(config)
    elsewhere = [presence.Status("builder-5", "helper", account="main", computer="Ana-PC"), a_host()]
    here = [running("builder-1", repo.parent / "main")]
    counts = capacity.busy(config, elsewhere, here)
    assert counts["main"] == {"builder-1", "builder-5"}
    assert capacity.full_accounts(config, counts, pool) == {"main"}  # one here, one on Ana-PC: its cap of 2
    assert capacity.busy(config, [a_host(helpers=["builder-5"])], here)["main"] == {"builder-1"}  # never twice


# 4. Sessions on another computer open in the lead's permission mode


def published_modes(monkeypatch, login: str, modes: dict) -> None:
    body = ("orders for the helpers of ana-main-lead, 2026-12-01 10:00 UTC\n"
            + transport.attachment("the orders", json.dumps({"orders": "", "modes": modes})))
    monkeypatch.setattr(boot, "known_coordination", lambda config: 5)
    monkeypatch.setattr(wait, "gh", lambda *a: json.dumps({"user": {"login": login}, "body": body}))


def test_the_lead_publishes_its_roles_permission_modes(repo, monkeypatch):
    local = repo / ".colony" / "colony.local.toml"
    local.write_text('[roles.builder]\npermission_mode = "bypassPermissions"\n')
    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append(line) or 5)
    boot.publish_orders(cli.load_config(), "ana-main-lead")
    assert len(sent) == 1 and '\\"builder\\": \\"bypassPermissions\\"' in json.dumps(sent[0])


@pytest.mark.parametrize("opener", ["join", "host"])
def test_a_windows_session_opens_in_the_leads_permission_mode_with_the_routine_allow_list(repo, monkeypatch, capsys,
                                                                                         opener):
    published_modes(monkeypatch, "ana-gh", {"builder": "bypassPermissions", "lead": "rm -rf"})
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(cli, "join_missing", lambda config, args: [])
    config = cli.load_config()
    assert cli.permission_mode(config, "builder") == "auto"  # nothing set here, and no lead named
    assert cli.permission_mode(config, "builder", "ana-main-lead") == "bypassPermissions"
    assert cli.permission_mode(config, "lead", "ana-main-lead") == "auto"  # an unknown mode is dropped
    launch = argparse.Namespace(person="ana", account="main", here=True, dry_run=True, lead_name="ana-main-lead")
    # `colony join` and a host's open both reach cli.launch, which builds the one command line
    if opener == "join":
        monkeypatch.setattr(cli, "pick_lead", lambda config, args, alive: "ana-main-lead")
        monkeypatch.setattr(presence, "everyone", lambda config: ([], [], ""))
        assert cli.join(config, launch) == 0
    else:
        assert cli.launch(config, launch, "builder-7", "builder", "Start.") == 0
    out = capsys.readouterr().out
    command = next(line for line in out.splitlines() if line.startswith("command: "))
    assert "--permission-mode bypassPermissions" in command and not command.startswith("command: env ")
    settings = json.loads(command.split("--settings ", 1)[1].split(" --permission-mode", 1)[0].strip("'"))
    assert settings["permissions"]["allow"] == list(cli.ROUTINE)


def test_a_permission_mode_another_login_publishes_never_reaches_a_session(repo, monkeypatch):
    published_modes(monkeypatch, "ben-gh", {"builder": "bypassPermissions"})
    assert cli.permission_mode(cli.load_config(), "builder", "ana-main-lead") == "auto"
