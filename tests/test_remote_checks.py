"""A batch round's checks run on a host when this computer has no free test slot: the routing, the replies, the host's
side and the logins it trusts."""
from types import SimpleNamespace

import pytest

from colony import capacity, cli, hosting, presence, remote_checks

CONFIG = {"project": {"name": "demo", "repo": "ana/demo"}, "people": {"ana": {"login": "ana-gh"}},
          "locks": {"tests": {"slots": 1}}}
HERE, LEAD = "this-mac", "ana-main-lead"
HEAD = "0123456789abcdef0123456789abcdef01234567"


def host(computer, tests_free):
    return presence.Status(f"host-{computer}", "host", computer=computer, host={"tests_free": tests_free})


def lead():
    return presence.Status(LEAD, "lead", computer=HERE)


@pytest.fixture(autouse=True)
def setting(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(presence, "computer", lambda: HERE)
    monkeypatch.setattr(hosting.cli, "gh_login", lambda: "ana-gh")
    monkeypatch.setattr(remote_checks, "round_limit", lambda b: 3600)
    remote_checks.running.clear()
    posted = []
    monkeypatch.setattr(hosting, "post", lambda config, text: posted.append(text))
    return posted


def batch(tmp_path):
    pushed = []
    return SimpleNamespace(config=CONFIG, lead=LEAD, tag="demo", name="b1", person="ana", reports=tmp_path,
                           git=lambda *args: pushed.append(args), pushed=pushed)


@pytest.fixture(autouse=True)
def dropped(monkeypatch):
    found = []
    monkeypatch.setattr(remote_checks, "drop_branch", lambda b, branch, head: found.append(branch))
    return found


class Replies:
    """The coordination issue's comments as a host answers each check request: `answers` maps a computer to its
    final reply's fields, or None for a host that never takes the request."""

    def __init__(self, posted, answers, login="ana-gh"):
        self.posted, self.answers, self.login = posted, answers, login

    def __call__(self):
        comments = []
        for text in list(self.posted):
            kind, data = hosting.parse(text)
            if kind != "check" or self.answers.get(data["to"]) is None:
                continue
            for fields in ({"state": "taken", "text": "taken"}, {"state": "done", "text": "done",
                                                                 **self.answers[data["to"]]}):
                comments.append({"user": {"login": self.login},
                                 "body": hosting.body("reply", {"id": data["id"], **fields})})
        return comments


def clock():
    now = [1000.0]
    return (lambda: now[0]), (lambda seconds: now.__setitem__(0, now[0] + seconds))


def asked(posted):
    return [hosting.parse(text)[1]["to"] for text in posted if hosting.parse(text)[0] == "check"]


def test_a_busy_local_lock_routes_the_round_to_the_host_with_a_free_slot(setting, dropped, tmp_path):
    assert remote_checks.free_slots(CONFIG) == 1
    with capacity.hold("tests", 1, 1, {"pid": 1, "session": "", "command": "another batch"}):
        assert remote_checks.free_slots(CONFIG) == 0  # every test slot here is held
    b, (now, sleep) = batch(tmp_path), clock()
    alive = [lead(), host("full-pc", 0), host("win", 2)]
    passed = {"passed": True, "code": 0, "seconds": 90.0, "last": "2319 passed", "lines": []}
    reply = remote_checks.run_round(b, 2, "pytest -q", ["app"], HEAD, alive=alive,
                                    comments=Replies(setting, {"win": passed}), sleep=sleep, now=now)
    assert asked(setting) == ["win"] and reply["computer"] == "win" and reply["passed"]
    assert b.pushed == [("push", "-u", "origin", f"HEAD:refs/heads/demo/check-b1-r2-{HEAD[:9]}")]
    assert dropped == [f"demo/check-b1-r2-{HEAD[:9]}"]  # the round's branch goes once its checks end
    data = hosting.parse(setting[0])[1]
    assert (data["commit"], data["areas"], data["cmd"], data["lead"]) == (HEAD, ["app"], "pytest -q", LEAD)


def test_with_no_host_the_round_waits_here_as_today(setting, tmp_path):
    b = batch(tmp_path)
    assert remote_checks.run_round(b, 1, "pytest -q", None, HEAD, alive=[lead()]) is None
    assert remote_checks.run_round(b, 1, "pytest -q", None, HEAD, alive=[lead(), host("win", 0)]) is None
    assert setting == [] and b.pushed == []


def test_a_hosts_pass_and_fail_replies_become_the_rounds_result(tmp_path):
    b = batch(tmp_path)
    passed, line, failures, minutes = remote_checks.result(
        b, 1, "pytest -q", {"computer": "win", "passed": True, "code": 0, "seconds": 120, "last": "9 passed"})
    assert (passed, failures, minutes) == (True, [], 2.0) and "ran on win" in line
    assert (tmp_path / "checks-1.md").read_text().startswith("checks: pass")
    reply = {"computer": "win", "passed": False, "code": 1, "seconds": 60, "last": "1 failed",
             "lines": ["FAILED tests/test_a.py::test_one - assert 1 == 2"]}
    passed, line, failures, minutes = remote_checks.result(b, 2, "pytest -q", reply)
    assert not passed and len(failures) == 1 and "test_one" in failures[0].text
    report = (tmp_path / "checks-2.md").read_text()
    assert report.startswith("checks: fail") and "\n- ran on win in 1.0 minutes\n" in report


def test_a_cant_run_here_reply_moves_on_to_the_next_host(setting, tmp_path):
    b, (now, sleep) = batch(tmp_path), clock()
    alive = [lead(), host("win", 3), host("box", 1)]
    answers = {"win": {"cant": "the check command is not found here (exit 9009)"},
               "box": {"passed": False, "code": 1, "seconds": 30, "last": "1 failed", "lines": ["boom"]}}
    reply = remote_checks.run_round(b, 1, "make test", None, HEAD, alive=alive, comments=Replies(setting, answers),
                                    sleep=sleep, now=now)
    assert asked(setting) == ["win", "box"] and reply["computer"] == "box" and not reply["passed"]
    assert len(b.pushed) == 1  # the commit goes up once


def test_a_host_that_never_takes_the_request_is_passed_over(setting, tmp_path):
    b, (now, sleep) = batch(tmp_path), clock()
    reply = remote_checks.run_round(b, 1, "make test", None, HEAD, alive=[lead(), host("win", 1)],
                                    comments=Replies(setting, {}), sleep=sleep, now=now)
    assert reply is None and asked(setting) == ["win"] and now() > 1000 + hosting.PATIENCE


def test_a_request_or_reply_from_a_login_not_the_persons_is_ignored(monkeypatch, setting, tmp_path):
    taken = []
    monkeypatch.setattr(remote_checks, "take", lambda config, data, person: taken.append(data["id"]) or "took")
    request = {"to": HERE, "lead": LEAD, "batch": "b1", "round": 1, "branch": "demo/check-b1-r1", "commit": HEAD,
               "cmd": "pytest -q", "at": 1000.0}

    def comment(login, **data):
        return {"user": {"login": login}, "body": hosting.body("check", {**request, **data})}

    gone = presence.Status("ana-gone-lead", "lead", person="ana", computer="other-pc", at=0.0)  # its status is stale
    comments = [comment("mallory", id="c1"),
                {"id": 60, "user": {"login": "ana-gh"}, "author_association": "OWNER", "body": presence.body(gone)},
                comment("ana-gh", id="c2", lead="ana-gone-lead")]
    # the gone lead's request is answered rather than dropped in silence (#4163); mallory's is never read
    assert hosting.serve(CONFIG, "ana", comments, [lead()], now=1010.0) == \
        ["can't run here: its lead ana-gone-lead shows no live status here"] and taken == []
    comments += [{"user": {"login": "ana-gh"}, "body": setting[-1]}, comment("ana-gh", id="c3")]  # answered once
    assert hosting.serve(CONFIG, "ana", comments, [lead()], now=1010.0) == ["took"] and taken == ["c3"]
    # the batch side counts no reply from another login either
    b, (now, sleep) = batch(tmp_path), clock()
    forged = Replies(setting, {"win": {"passed": True, "code": 0}}, login="mallory")
    assert remote_checks.run_round(b, 1, "pytest -q", None, HEAD, alive=[lead(), host("win", 1)], comments=forged,
                                   sleep=sleep, now=now) is None


def test_the_host_runs_a_check_once_and_its_reply_carries_no_env_value(monkeypatch, setting):
    monkeypatch.setenv("SERVICE_TOKEN", "s3cr3t-value")
    monkeypatch.setattr(remote_checks, "run_here", lambda config, data: remote_checks.reply_fields(
        1, "FAILED tests/test_a.py::test_one - token s3cr3t-value refused", 3.0))
    data = {"id": "c9", "round": 1, "batch": "b1"}
    started = remote_checks.take(CONFIG, data, "ana")
    assert started and remote_checks.take(CONFIG, data, "ana") is None  # a later pass never takes it twice
    for thread in __import__("threading").enumerate():
        if thread.name == "check-c9":
            thread.join(5)
    kind, reply = hosting.parse(setting[-1])
    assert reply["state"] == "done" and not reply["passed"]
    assert "s3cr3t-value" not in setting[-1]


def test_a_host_without_the_teams_check_env_file_declines_another_computers_checks(tmp_path):
    """The env file can carry the private test database settings, so a host never runs a batch's checks without it."""
    config = {**CONFIG, "project": {**CONFIG["project"], "check_env_file": (tmp_path / "check.env").as_posix()}}
    data = {"id": "c1", "commit": "abc1234", "branch": "colony/check-c1", "cmd": "make check"}
    with pytest.raises(cli.ColonyError, match=r"check_env_file names .*check\.env, which is in neither"):
        remote_checks.run_here(config, data, root=tmp_path)


def area_host(tmp_path, monkeypatch, check_env_areas=None):
    """A host clone of a repo with a web and a backend check area, whose team check_env_file is not on this computer,
    and the commit a batch sent it on its own branch."""
    import subprocess

    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    origin, root = tmp_path / "origin.git", tmp_path / "host"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(root))
    (root / "a.txt").write_text("a\n")
    git(root, "add", "a.txt")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "a")
    git(root, "push", "-q", "origin", "HEAD:refs/heads/demo/check-b1-r1")
    monkeypatch.chdir(tmp_path)
    project = {**CONFIG["project"], "check_env_file": (tmp_path / "check.env").as_posix(),
               "worktrees": (tmp_path / "wt").as_posix()}
    if check_env_areas is not None:
        project["check_env_areas"] = check_env_areas
    config = {**CONFIG, "project": project, "checks": {"areas": {"web": ["web/"], "backend": ["backend/"]}}}
    data = {"id": "c2", "commit": git(root, "rev-parse", "HEAD"), "branch": "demo/check-b1-r1",
            "cmd": 'python -c "print(42)"', "batch": "b1"}
    return config, data, root


def test_a_host_without_the_env_file_runs_a_check_whose_areas_need_none_of_it(tmp_path, monkeypatch):
    """A web-only check needs no test database, so a host without the file runs it rather than decline it."""
    config, data, root = area_host(tmp_path, monkeypatch, ["backend"])
    reply = remote_checks.run_here(config, {**data, "areas": ["web"]}, root=root)
    assert reply.get("passed") is True and reply["last"] == "42"


def test_a_host_without_the_env_file_declines_a_check_of_an_area_that_needs_it_and_names_it(tmp_path, monkeypatch):
    config, data, root = area_host(tmp_path, monkeypatch, ["backend"])
    for areas in (["web", "backend"], []):  # a request that names no area runs every one
        with pytest.raises(cli.ColonyError, match=r"(the backend area|a check of every area) needs the env file: "
                                                  r"\[project\] check_env_file names .*check\.env"):
            remote_checks.run_here(config, {**data, "areas": areas}, root=root)


def test_a_repo_that_names_no_env_areas_declines_every_check_without_the_env_file_as_before(tmp_path, monkeypatch):
    config, data, root = area_host(tmp_path, monkeypatch)
    with pytest.raises(cli.ColonyError, match=r"every check \(\[project\] check_env_areas names no area\) needs"):
        remote_checks.run_here(config, {**data, "areas": ["web"]}, root=root)


def test_a_command_this_computer_has_not_got_replies_cant_run_here():
    assert "not found here" in remote_checks.reply_fields(127, "sh: make: command not found", 0.1)["cant"]
    assert "not found here" in remote_checks.reply_fields(9009, "'make' is not recognized", 0.1)["cant"]


def roomy(computer, tests_free, load, cores):
    return presence.Status(f"host-{computer}", "host", computer=computer,
                           host={"tests_free": tests_free, "load": load, "cores": cores})


def test_a_batch_on_a_computer_past_its_load_limit_sends_its_checks_to_the_roomiest_live_host_else_runs_them_here(
        setting, monkeypatch, tmp_path):
    """Bench 2026-12-02: the lead's Mac ran at load 40 to 98 on 18 cores while Zerzar sat at load 9 on 32."""
    monkeypatch.setattr(capacity, "machine", lambda config: capacity.Machine(18, 64, 40, 500, 60.0))
    free, busy, _ = remote_checks.local_room(CONFIG)
    assert free == 1 and busy  # a test slot is free here, but the computer is past its load limit
    b, (now, sleep) = batch(tmp_path), clock()
    alive = [lead(), roomy("box", 1, 6.0, 4), roomy("zerzar", 1, 9.0, 32), roomy("full", 0, 0.0, 8)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (list(alive), [], ""))
    seen, hosts, why = remote_checks.placed(b)
    assert [host.computer for host in hosts] == ["zerzar", "box"]  # the lower load per core first, on a tie of slots
    assert why == "this computer is past its load limit"
    passed = {"passed": True, "code": 0, "seconds": 60.0, "last": "9 passed", "lines": []}
    reply = remote_checks.run_round(b, 1, "pytest -q", None, HEAD, alive=seen, hosts=hosts, why=why,
                                    comments=Replies(setting, {"zerzar": passed}), sleep=sleep, now=now)
    assert asked(setting) == ["zerzar"] and reply["computer"] == "zerzar" and reply["passed"]
    alive[1:] = []  # no host is live: the round's checks run here
    assert remote_checks.placed(b)[1:] == ([], "")


def test_an_idle_computer_keeps_its_checks_unless_a_host_has_more_room_and_on_and_here_choose_for_it(monkeypatch):
    alive = [lead(), roomy("zerzar", 2, 9.0, 32), roomy("box", 1, 4.0, 4)]

    def placed(**kwargs):
        hosts, why = remote_checks.place(CONFIG, alive, **kwargs)
        return [host.computer for host in hosts], why

    idle = (1, False, 0.5)  # one free test slot here, at load 0.5 a core
    assert placed(local=idle) == (["zerzar"], "it has more room than this computer")  # box has less: load 1.0 a core
    assert placed(local=(1, False, 2.0)) == (["zerzar", "box"], "it has more room than this computer")
    assert placed(local=(3, False, 0.0)) == ([], "")  # no host has more room
    assert placed(local=(0, False, 0.0)) == (["zerzar", "box"], "no free test slot here")
    assert placed(here=True, local=idle) == ([], "")  # --here: as before, a host only with no free slot here
    assert placed(here=True, local=(0, False, 0.0)) == (["zerzar", "box"], "no free test slot here")
    assert placed(on="box", local=idle) == (["box"], "--on names box")
    assert placed(on=HERE, local=(0, True, 9.0)) == ([], "")
    from colony import batch as batches

    batches.live_host(CONFIG, "box", alive)
    batches.live_host(CONFIG, HERE, alive)
    with pytest.raises(SystemExit, match="no live host has that name"):
        batches.live_host(CONFIG, "gone", alive)


def on_system(computer, os_name):
    return presence.Status(f"host-{computer}", "host", computer=computer, host={"tests_free": 1, "os": os_name})


def test_a_lockfile_that_leaves_this_platform_out_fits_the_live_hosts_on_another_system(monkeypatch):
    from colony import host as hosts

    monkeypatch.setattr(hosts, "system", lambda: "windows")
    alive = [lead(), on_system("zerzar", "windows"), on_system("box", "linux"), on_system("mini", "darwin"),
             presence.Status("host-old", "host", computer="old", host={"tests_free": 1}),
             on_system(HERE, "linux")]  # this computer is never its own host
    assert remote_checks.fitting_hosts(CONFIG, alive) == ["box", "mini"]
    assert remote_checks.fitting_hosts({**CONFIG, "placement": {"ios": ["darwin"]}}, alive) == ["mini"]
    # a placement no other system meets narrows nothing: the platform alone decides
    assert remote_checks.fitting_hosts({**CONFIG, "placement": {"desktop": ["windows"]}}, alive) == ["box", "mini"]
    for said in ("error: The current platform is not compatible with the lockfile's supported environments",
                 "npm error code EBADPLATFORM"):
        assert remote_checks.LOCK_PLATFORM.search(said)
    assert not remote_checks.LOCK_PLATFORM.search("error: Failed to fetch: connection reset")


def test_a_round_can_send_another_commit_than_head_for_the_host_to_check(setting, dropped, tmp_path):
    b, (now, sleep) = batch(tmp_path), clock()
    alive = [lead(), host("win", 2)]
    passed = {"passed": True, "code": 0, "seconds": 9.0, "last": "9 passed", "lines": []}
    remote_checks.run_round(b, 1, "pytest -q", [], HEAD, alive=alive, hosts=[alive[1]], why="--on names win",
                            ref=HEAD, comments=Replies(setting, {"win": passed}), sleep=sleep, now=now)
    assert b.pushed == [("push", "-u", "origin", f"{HEAD}:refs/heads/demo/check-b1-r1-{HEAD[:9]}")]


ENV_CONFIG = {**CONFIG, "project": {**CONFIG["project"], "check_env_file": "/nowhere/check.env",
                                    "check_env_areas": ["backend"]}}


def env_host(computer, env_file):
    return presence.Status(f"host-{computer}", "host", computer=computer,
                           host={"tests_free": 2, "load": 1.0, "cores": 8, "env_file": env_file})


def test_a_host_without_the_env_file_is_never_offered_a_backend_round_but_one_with_it_is(setting, monkeypatch,
                                                                                          tmp_path):
    """#3929: Zerzar has no check.env, so every backend round it was asked came back "can't run here"."""
    b, (now, sleep) = batch(tmp_path), clock()
    b.config = ENV_CONFIG
    alive = [lead(), env_host("zerzar", False), env_host("box", True)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (list(alive), [], ""))
    monkeypatch.setattr(remote_checks, "local_room", lambda config: (0, False, 0.0))
    for areas in (["backend"], ["web", "backend"], None):  # a round of every area checks the backend too
        assert [host.computer for host in remote_checks.placed(b, areas)[1]] == ["box"]
    assert [host.computer for host in remote_checks.placed(b, ["web"])[1]] == ["zerzar", "box"]
    passed = {"passed": True, "code": 0, "seconds": 9.0, "last": "9 passed", "lines": []}
    reply = remote_checks.run_round(b, 1, "pytest -q", ["backend"], HEAD, alive=alive,
                                    comments=Replies(setting, {"zerzar": {"cant": "no env"}, "box": passed}),
                                    sleep=sleep, now=now)
    assert asked(setting) == ["box"] and reply["computer"] == "box"
    status = presence.clean_host({"tests_free": 1, "env_file": True})
    assert status["env_file"] is True and presence.clean_host({"tests_free": 1})["env_file"] is None


def test_a_host_that_said_cant_run_here_for_an_area_is_not_asked_it_again_in_the_batch(setting, tmp_path):
    b, (now, sleep) = batch(tmp_path), clock()
    alive = [lead(), host("zerzar", 3), host("box", 1)]
    missing = {"cant": "the install exited 1: the backend's migrations need a database it can't reach"}
    passed = {"passed": True, "code": 0, "seconds": 9.0, "last": "9 passed", "lines": []}
    answers = Replies(setting, {"zerzar": missing, "box": passed})
    remote_checks.run_round(b, 1, "pytest -q", ["backend"], HEAD, alive=alive, comments=answers, sleep=sleep, now=now)
    assert asked(setting) == ["zerzar", "box"] and b.state["cant_run"] == {"zerzar": {"backend": missing["cant"]}}
    setting.clear()
    remote_checks.run_round(b, 2, "pytest -q", ["backend"], HEAD, alive=alive, comments=answers, sleep=sleep, now=now)
    remote_checks.run_round(b, 3, "pytest -q", None, HEAD, alive=alive, comments=answers, sleep=sleep, now=now)
    assert asked(setting) == ["box", "box"]  # nor a round of every area, which checks the backend too
    setting.clear()
    remote_checks.run_round(b, 4, "pytest -q", ["web"], HEAD, alive=alive, comments=answers, sleep=sleep, now=now)
    assert asked(setting)[0] == "zerzar"  # another area it may still run: it is asked first again


def test_a_host_whose_install_refused_the_lockfile_is_asked_no_later_round_of_any_area(setting, tmp_path, capsys):
    """#4132: Zerzar, on Windows, took round 1 for its room and its install refused the lockfile at once. The round
    goes to the next host, and no later round asks Zerzar, whatever its areas, since its install can never pass."""
    b, (now, sleep) = batch(tmp_path), clock()
    alive = [lead(), host("zerzar", 3), host("box", 1)]
    lockfile = {"cant": "the install exited 2: error: The current Python platform is not compatible with the "
                        "lockfile's supported environments"}
    passed = {"passed": True, "code": 0, "seconds": 9.0, "last": "9 passed", "lines": []}
    answers = Replies(setting, {"zerzar": lockfile, "box": passed})
    reply = remote_checks.run_round(b, 1, "pytest -q", ["backend"], HEAD, alive=alive, comments=answers, sleep=sleep,
                                    now=now)
    assert asked(setting) == ["zerzar", "box"] and reply["computer"] == "box"
    assert b.state["cant_run"] == {"zerzar": {remote_checks.INSTALL: lockfile["cant"]}}
    setting.clear()
    for r, areas in ((2, ["web"]), (3, None), (4, ["backend"])):
        remote_checks.run_round(b, r, "pytest -q", areas, HEAD, alive=alive, comments=answers, sleep=sleep, now=now)
    assert asked(setting) == ["box", "box", "box"]
    setting.clear()
    alone = [lead(), host("zerzar", 3)]  # with no other host the round runs here instead of failing the batch
    assert remote_checks.run_round(b, 5, "pytest -q", ["web"], HEAD, alive=alone, comments=answers, sleep=sleep,
                                   now=now) is None
    assert asked(setting) == [] and "zerzar: it replied can't run here earlier in this batch" in capsys.readouterr().out


BACKEND_LOCK = """version = 1
revision = 3
requires-python = "==3.14.*"
supported-markers = [
    "(platform_machine == 'aarch64' and sys_platform == 'linux') or (platform_machine == 'x86_64' and sys_platform == 'linux')",
    "platform_machine == 'arm64' and sys_platform == 'darwin'",
]

[[package]]
name = "absl-py"
"""


def locked_repo(tmp_path, files: dict[str, str]):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return repo


def test_a_host_on_a_system_the_lockfile_leaves_out_is_never_offered_a_round_for_its_room(setting, monkeypatch,
                                                                                        tmp_path, capsys):
    """#4132: a batch sent round 1 to Zerzar, a Windows host, for its room, though the backend's uv lockfile installs
    only on Linux and macOS, and Zerzar's install failed at once."""
    from colony import host as hosts

    b, (now, sleep) = batch(tmp_path), clock()
    b.wt = locked_repo(tmp_path, {"apps/backend/uv.lock": BACKEND_LOCK, "apps/web/package.json": "{}"})
    alive = [lead(), on_system("zerzar", "windows"), on_system("box", "linux"),
             presence.Status("host-old", "host", computer="old", host={"tests_free": 1})]  # no system: it may fit
    alive[1].host["tests_free"] = 3
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (list(alive), [], ""))
    monkeypatch.setattr(remote_checks, "local_room", lambda config: (0, False, 0.0))
    for areas in (["web"], ["backend"], None):  # the install runs for every area, so none goes to Zerzar
        assert [status.computer for status in remote_checks.placed(b, areas, 1)[1]] == ["box", "old"]
    passed = {"passed": True, "code": 0, "seconds": 9.0, "last": "9 passed", "lines": []}
    reply = remote_checks.run_round(b, 1, "pytest -q", ["web"], HEAD, alive=alive, sleep=sleep, now=now,
                                    comments=Replies(setting, {"zerzar": passed, "box": passed}))
    assert asked(setting) == ["box"] and reply["computer"] == "box"
    alive[2:] = []
    _, kept, why = remote_checks.placed(b, ["web"], 2)
    assert kept == [] and why == ("no host can run them (zerzar: its system, windows, is one apps/backend/uv.lock "
                                  "leaves out: it installs on darwin, linux)")
    assert f"round 2's checks: {why}, so they run here" in capsys.readouterr().out
    monkeypatch.setattr(hosts, "system", lambda: "windows")  # a move away keeps to the systems it installs on
    alive += [on_system("mini", "darwin"), on_system("box", "linux")]
    assert remote_checks.fitting_hosts(CONFIG, alive, b.wt) == ["box", "mini"]
    b.wt = locked_repo(tmp_path / "linux-only", {"uv.lock": BACKEND_LOCK.replace(
        "    \"platform_machine == 'arm64' and sys_platform == 'darwin'\",\n", "")})
    assert remote_checks.fitting_hosts(CONFIG, alive, b.wt) == ["box"]


@pytest.mark.parametrize("marker, systems", [
    ("sys_platform == 'linux' and (platform_machine == 'aarch64' or platform_machine == 'x86_64')", {"linux"}),
    ("sys_platform != 'win32'", {"linux", "darwin"}),
    ("platform_system == 'Windows' or os_name == 'nt'", {"windows"}),
    ("os_name == \"posix\"", {"linux", "darwin"}),
    ("'linux' in sys_platform or sys_platform in 'darwin win32'", {"linux", "darwin", "windows"}),
    ("python_version >= '3.12'", {"linux", "darwin", "windows"}),
    ("sys_platform == 'linux' and", {"linux", "darwin", "windows"}),  # unreadable: it leaves nothing out
    ("(sys_platform == 'darwin'", {"linux", "darwin", "windows"}),
])
def test_a_markers_systems_follow_pep_508_and_an_unreadable_one_leaves_nothing_out(marker, systems):
    assert remote_checks.marker_systems(marker) == systems


def test_a_lockfile_with_no_supported_markers_or_outside_git_limits_nothing(tmp_path):
    repo = locked_repo(tmp_path, {"uv.lock": BACKEND_LOCK.split("supported-markers")[0] + "\n[[package]]\n"})
    assert remote_checks.lock_limits(repo) == {} and remote_checks.lock_systems(repo) == {"windows", "darwin", "linux"}
    assert remote_checks.lock_limits(None) == {} and remote_checks.lock_limits(tmp_path / "gone") == {}
    (repo / "untracked").mkdir()
    (repo / "untracked" / "uv.lock").write_text(BACKEND_LOCK, encoding="utf-8")  # git doesn't track it
    assert remote_checks.lock_limits(repo) == {}


def test_a_refused_round_of_every_area_keeps_the_host_off_only_rounds_of_every_area(setting, monkeypatch, tmp_path,
                                                                                    capsys):
    """Which area a refused round of every area failed on is unknown, so a narrower round asks the host again."""
    b = batch(tmp_path)
    remote_checks.refused(b, "box", None, "the install exited 2")
    alive = [lead(), host("box", 1)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (list(alive), [], ""))
    monkeypatch.setattr(remote_checks, "local_room", lambda config: (0, False, 0.0))
    assert [status.computer for status in remote_checks.placed(b, ["web"], 3)[1]] == ["box"]
    _, hosts, why = remote_checks.placed(b, None, 3)
    assert hosts == [] and "box: it replied can't run here earlier in this batch: the install exited 2" in why
    assert f"colony batch b1: round 3's checks: {why}, so they run here" in capsys.readouterr().out


def test_when_no_host_can_run_a_round_the_batch_says_so_at_once_with_each_hosts_reason(setting, monkeypatch,
                                                                                        tmp_path, capsys):
    b, (now, sleep) = batch(tmp_path), clock()
    b.config = ENV_CONFIG
    remote_checks.refused(b, "box", ["backend"], "the install exited 2")
    alive = [lead(), env_host("zerzar", False), env_host("box", True)]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (list(alive), [], ""))
    monkeypatch.setattr(remote_checks, "local_room", lambda config: (0, False, 0.0))
    _, hosts, why = remote_checks.placed(b, ["backend"])
    assert hosts == [] and why.startswith("no host can run them")
    assert "zerzar: it has no check_env_file, which the backend area needs" in why
    assert "box: it replied can't run here earlier in this batch: the install exited 2" in why
    assert why in capsys.readouterr().out
    started = now()
    assert remote_checks.run_round(b, 1, "pytest -q", ["backend"], HEAD, alive=alive, hosts=alive[1:],
                                   comments=Replies(setting, {}), sleep=sleep, now=now) is None
    assert now() == started and setting == [] and b.pushed == []  # no request, no wait
    assert "no host can run them" in capsys.readouterr().out
    b.away = "zerzar"  # a batch that runs only on a host stops with the reason instead
    assert "no check_env_file" in remote_checks.placed(b, ["backend"])[2]


def test_a_host_says_in_its_status_whether_it_has_the_check_env_file(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    assert remote_checks.env_file_here(CONFIG)  # none set: nothing is missing
    config = {**CONFIG, "project": {**CONFIG["project"], "check_env_file": (tmp_path / "check.env").as_posix()}}
    assert not remote_checks.env_file_here(config)
    (tmp_path / "check.env").write_text("A=1\n")
    assert remote_checks.env_file_here(config)


# Card #4282: a round goes only to a computer that can install its areas

PROBE_CONFIG = {**CONFIG, "checks": {"areas": {"web": ["apps/web/"], "backend": ["apps/backend/"]},
                                     "probes": {"backend": "cd apps/backend && uv sync --frozen"}}}


def probe_host(computer, areas=None, tests_free=2):
    """A live host with free test slots that states the areas it can install, or none, as one before this release."""
    room = {"tests_free": tests_free, "load": 1.0, "cores": 8, **({} if areas is None else {"areas": areas})}
    return presence.Status(f"host-{computer}", "host", computer=computer, host=presence.clean_host(room))


def probing(monkeypatch, tmp_path, alive, here_able, local=(0, False, 0.0)):
    b = batch(tmp_path)
    b.config = PROBE_CONFIG
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: ([lead(), *alive], [], ""))
    monkeypatch.setattr(remote_checks, "local_room", lambda config: local)
    monkeypatch.setattr(remote_checks, "able_here", lambda config: {"backend": here_able})
    return b


def computers(placed):
    return [status.computer for status in placed[1]]


def test_4282_a_backend_round_skips_a_host_that_cant_install_the_backend_and_goes_to_one_that_can(
        setting, monkeypatch, tmp_path):
    """On 2026-12-08 Zerzar could not install the backend, its uv.lock holding no Windows environment, while a round
    could still land there by room alone, so serdar-orchestrator kept backend checks on the Mac by hand. Each host now
    states the areas its probes install, and a backend round goes only to one that can."""
    zerzar, box = probe_host("zerzar", {"backend": False}, tests_free=4), probe_host("box", {"backend": True})
    b, (now, sleep) = probing(monkeypatch, tmp_path, [zerzar, box], here_able=True), clock()
    for areas in (["backend"], ["web", "backend"], None):  # a round of every area installs the backend too
        assert computers(remote_checks.placed(b, areas)) == ["box"]
    assert computers(remote_checks.placed(b, ["web"])) == ["zerzar", "box"]  # web has no probe: it places by room
    passed = {"passed": True, "code": 0, "seconds": 9.0, "last": "9 passed", "lines": []}
    reply = remote_checks.run_round(b, 1, "pytest -q", ["backend"], HEAD, alive=[lead(), zerzar, box],
                                    comments=Replies(setting, {"box": passed}), sleep=sleep, now=now)
    assert asked(setting) == ["box"] and reply["computer"] == "box"  # never asked of zerzar, even picked by room
    assert remote_checks.unfit(b, zerzar, ["backend"]) == ("it can't install the backend area: its probe failed "
                                                           "there ([checks] probes)")


def test_4282_a_computer_that_cant_install_sends_the_round_to_one_that_can_though_it_has_room(monkeypatch, tmp_path):
    box = probe_host("box", {"backend": True}, tests_free=0)  # full now: it runs the round when a slot frees
    b = probing(monkeypatch, tmp_path, [probe_host("zerzar", {"backend": False}), box], here_able=False,
                local=(4, False, 0.0))
    _, hosts, why = remote_checks.placed(b, ["backend"])
    assert [status.computer for status in hosts] == ["box"]
    assert why == "this computer can't install the backend area ([checks] probes)"
    assert computers(remote_checks.placed(b, ["web"])) == []  # a web round stays here, where there is room


def test_4282_a_host_that_states_no_areas_counts_as_unknown_and_is_asked_only_when_no_computer_can(
        monkeypatch, tmp_path, capsys):
    """The choice: a host from before this release states no areas, and so counts as unknown, not able. While this
    computer or any host states it can install the round, the unknown host gets none of it; with none able, it is
    asked, and the batch says so."""
    old = probe_host("old-pc", tests_free=4)
    b = probing(monkeypatch, tmp_path, [old, probe_host("box", {"backend": True})], here_able=True)
    assert computers(remote_checks.placed(b, ["backend"])) == ["box"]
    b = probing(monkeypatch, tmp_path, [old], here_able=True)
    assert computers(remote_checks.placed(b, ["backend"])) == []  # this computer can: the round waits here
    b = probing(monkeypatch, tmp_path, [old, probe_host("zerzar", {"backend": False})], here_able=False)
    _, hosts, why = remote_checks.placed(b, ["backend"], 2)
    assert [status.computer for status in hosts] == ["old-pc"]
    assert why == "no computer states it can install the backend area"
    assert ("round 2's checks: no computer states it can install the backend area, this one's probe failed, so old-pc, "
            "which state no areas, are asked") in capsys.readouterr().out


def test_4282_with_no_computer_able_to_install_the_round_runs_nowhere_and_says_why(monkeypatch, tmp_path):
    b = probing(monkeypatch, tmp_path, [probe_host("zerzar", {"backend": False})], here_able=False)
    with pytest.raises(remote_checks.Nowhere) as nowhere:
        remote_checks.placed(b, ["backend"])
    assert str(nowhere.value) == ("no computer can install the backend area: this one's probe failed ([checks] "
                                  "probes), and (zerzar: it can't install the backend area: its probe failed there "
                                  "([checks] probes))")
    b = probing(monkeypatch, tmp_path, [], here_able=False)
    with pytest.raises(remote_checks.Nowhere, match="this one's probe failed .*, and no host is live"):
        remote_checks.placed(b, None)


def test_4282_a_probe_runs_here_once_an_hour_and_a_passing_check_says_it_can_again(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)
    ran = []
    monkeypatch.setattr(remote_checks, "probe_passes", lambda config, probe, root=None: ran.append(probe) or False)
    assert remote_checks.able_here(PROBE_CONFIG, now=1000.0) == {"backend": False}
    assert remote_checks.able_here(PROBE_CONFIG, now=1000.0 + 3599) == {"backend": False} and len(ran) == 1
    remote_checks.note_check(PROBE_CONFIG, ["web"], now=2000.0)  # a web check tells nothing of the backend
    assert remote_checks.able_here(PROBE_CONFIG, now=2000.0) == {"backend": False}
    remote_checks.note_check(PROBE_CONFIG, [], now=2000.0)  # a check of every area installed the backend here
    assert remote_checks.able_here(PROBE_CONFIG, now=2000.0) == {"backend": True} and len(ran) == 1
    assert remote_checks.able_here(PROBE_CONFIG, now=2000.0 + 3600) == {"backend": False} and len(ran) == 2
    changed = {**PROBE_CONFIG, "checks": {**PROBE_CONFIG["checks"], "probes": {"backend": "uv sync --locked"}}}
    remote_checks.able_here(changed, now=2000.0 + 3601)
    assert ran[-1] == "uv sync --locked"  # a changed probe runs at once
    assert remote_checks.able_here(CONFIG) == {}  # a repo with no probes states none and places as before


def test_4282_a_probe_passes_by_its_exit_code_in_the_repos_checkout(tmp_path):
    (tmp_path / "apps").mkdir()
    assert remote_checks.probe_passes(CONFIG, "cd apps && exit 0", tmp_path)
    assert not remote_checks.probe_passes(CONFIG, "cd apps && exit 3", tmp_path)
    assert not remote_checks.probe_passes(CONFIG, "cd nowhere", tmp_path)


def test_4282_a_hosts_stated_areas_survive_its_status_comment_and_a_forged_entry_is_dropped():
    found = presence.clean_host({"tests_free": 1, "areas": {"backend": False, "web": True, "x y": True, "z": "yes"}})
    assert found["areas"] == {"backend": False, "web": True}
    assert "areas" not in presence.clean_host({"tests_free": 1})  # an older host's: unknown, not "none"
    assert remote_checks.installs(probe_host("old"), ["backend"]) == (None, "backend")
