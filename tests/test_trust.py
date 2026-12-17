"""Colony answers Claude Code's folder-trust question for the person's own repository (colony/trust.py): one key in
one project entry of a fake account state file in a temporary folder, under Claude Code's lock, and nothing for a
folder outside the project or a file it can't write back exactly."""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from colony import cli, trust


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary HOME with no session env, so the state files are fakes in temp folders."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return tmp_path


@pytest.fixture
def repo(home, monkeypatch):
    """The project's main checkout, with one commit and origin acme/demo, where Colony runs."""
    main = home / "work" / "demo"
    main.mkdir(parents=True)
    git("init", "-q", "-b", "dev", cwd=main)
    git("-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "start", cwd=main)
    git("remote", "add", "origin", "git@github.com:acme/demo.git", cwd=main)
    monkeypatch.chdir(main)
    return main.resolve()


CONFIG = {"project": {"name": "demo", "repo": "acme/demo"}}


def state_text(projects: dict) -> str:
    """A state file in the shape Claude Code writes it: two-space JSON, characters as they are, no final newline,
    with an account, a usage reading and the project entries Claude Code keeps."""
    return json.dumps({
        "numStartups": 41, "installMethod": "native", "theme": "dark", "tipsHistory": {"new-user-warmup": 7},
        "oauthAccount": {"accountUuid": "00000000-fake", "emailAddress": "ana@example.com", "displayName": "Ána"},
        "projects": projects,
        "cachedUsageUtilization": {"utilization": {"five_hour": {"utilization": 12.5}}, "fetchedAtMs": 1765000000000},
        "hasCompletedOnboarding": True}, indent=2, ensure_ascii=False)


# Claude Code 2.1.309's defaults for a project entry, which it writes into every entry it adds
DEFAULTS = {"allowedTools": [], "mcpContextUris": [], "mcpServers": {}, "enabledMcpjsonServers": [],
            "disabledMcpjsonServers": [], "hasTrustDialogAccepted": False,
            "hasClaudeMdExternalIncludesApproved": False, "hasClaudeMdExternalIncludesWarningShown": False}


def entry(trusted: bool, **more) -> dict:
    """A project entry as Claude Code keeps one after a session ran there."""
    return {**DEFAULTS, "hasTrustDialogAccepted": trusted, "lastCost": 0.4182, "lastSessionId": "s-1", **more}


def unflagged(**more) -> dict:
    """A project entry with no hasTrustDialogAccepted at all, as an older Claude Code may have left one."""
    return {name: value for name, value in entry(False, **more).items() if name != "hasTrustDialogAccepted"}


def account(home: Path, text: str) -> str:
    """A fake account folder holding `text` as its .claude.json; returns the folder."""
    folder = home / ".claude-work"
    folder.mkdir(exist_ok=True)
    (folder / ".claude.json").write_text(text, encoding="utf-8", newline="")  # as written: no \r\n on Windows
    return str(folder)


def test_a_worktree_of_the_project_answers_for_the_main_checkout_and_changes_nothing_else(home, repo):
    tree = repo / ".worktrees" / "card"
    git("worktree", "add", "-q", "-b", "card", str(tree), cwd=repo)
    folder, why = trust.own_folder(str(tree))
    assert folder == str(repo) and why == f"it is a worktree of this repository's checkout {repo}"
    key = trust.project_key(folder)  # the key Claude Code writes: C:/Users/... on Windows
    unasked = unflagged(mcpServers={"x": {"command": "y"}})  # an entry that holds no answer at all
    before = state_text({"/elsewhere/other": entry(True), key: unasked, "/elsewhere/last": entry(False)})
    work = account(home, before)
    assert trust.answer(work, folder)
    after = (Path(work) / ".claude.json").read_text(encoding="utf-8")
    assert after == state_text({"/elsewhere/other": entry(True), key: {**unasked, "hasTrustDialogAccepted": True},
                                "/elsewhere/last": entry(False)})  # one key added in that entry, nothing else
    assert not after.endswith("\n")
    assert sorted(os.listdir(work)) == [".claude.json"]  # no temporary file and no lock left behind
    assert cli.trusted(work, str(tree)) and cli.trusted(work, str(repo))


def test_a_worktree_outside_the_checkout_counts_as_the_project_too(home, repo):
    tree = home / "trees" / "card"
    git("worktree", "add", "-q", "-b", "card", str(tree), cwd=repo)
    assert trust.own_folder(str(tree))[0] == str(repo)
    work = account(home, state_text({}))
    assert not cli.trusted(work, str(tree))
    assert trust.answer(work, str(repo))
    assert cli.trusted(work, str(tree))  # Claude Code trusts a worktree by its main checkout


def test_the_closest_folder_with_an_answer_decides_trust(home, repo):
    """Trial 2: an account trusted / but marked its home folder not trusted, and Claude Code asked in a clone under
    it, while Colony took the clone as trusted, so six helpers waited 20 minutes on the question."""
    tree, root = home / "trees" / "card", home.anchor  # /, or the drive's root on Windows
    git("worktree", "add", "-q", "-b", "card", str(tree), cwd=repo)
    work = account(home, state_text({root: entry(True), str(home): entry(False)}))
    assert not cli.trusted(work, str(repo)) and not cli.trusted(work, str(tree))
    work = account(home, state_text({root: entry(True), str(home): entry(False), str(repo / "src"): entry(True)}))
    assert not cli.trusted(work, str(repo))  # a folder below says nothing about the one above it
    work = account(home, state_text({root: entry(True), str(home): entry(False), str(repo): entry(True)}))
    assert cli.trusted(work, str(repo)) and cli.trusted(work, str(tree))  # closer than the home folder's no
    work = account(home, state_text({root: entry(True), str(home): unflagged()}))
    assert cli.trusted(work, str(repo))  # an entry with no answer leaves it to the folder above


def test_a_missing_entry_is_added_last_holding_the_answer_alone(home, repo):
    before = state_text({"/elsewhere/other": entry(True)})
    work = account(home, before)
    assert trust.answer(work, str(repo))
    after = (Path(work) / ".claude.json").read_text(encoding="utf-8")
    projects = json.loads(after)["projects"]
    key = trust.project_key(str(repo))
    assert list(projects) == ["/elsewhere/other", key] and projects[key] == {"hasTrustDialogAccepted": True}
    data = json.loads(after)
    del data["projects"][key]
    assert trust.dumps(data) == before  # the rest, byte for byte
    mode = (Path(work) / ".claude.json").stat().st_mode & 0o777
    assert trust.answer(work, str(repo)) and (Path(work) / ".claude.json").read_text(encoding="utf-8") == after
    assert (Path(work) / ".claude.json").stat().st_mode & 0o777 == mode


def test_a_file_that_changes_before_the_rename_is_read_again(home, repo, monkeypatch):
    work = account(home, state_text({}))
    path = Path(work) / ".claude.json"
    real_fsync, writes = os.fsync, []

    def claude_writes_meanwhile(fd):  # Claude Code saves its own change while Colony's copy is on its way
        real_fsync(fd)
        if not writes:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["numStartups"] = 42
            path.write_text(trust.dumps(data), encoding="utf-8", newline="")
        writes.append(fd)

    monkeypatch.setattr(trust.os, "fsync", claude_writes_meanwhile)
    assert trust.answer(work, str(repo))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(writes) == 2 and data["numStartups"] == 42 and data["projects"][trust.project_key(str(repo))]["hasTrustDialogAccepted"]
    assert sorted(os.listdir(work)) == [".claude.json"]


def test_a_file_that_never_holds_still_is_left_alone(home, repo, monkeypatch):
    work = account(home, state_text({}))
    path = Path(work) / ".claude.json"
    count = iter(range(100))

    def always_changes(fd):  # Claude Code saves again before each of Colony's renames
        data = json.loads(path.read_text(encoding="utf-8"))
        data["numStartups"] = next(count)
        path.write_text(trust.dumps(data), encoding="utf-8", newline="")

    monkeypatch.setattr(trust.os, "fsync", always_changes)
    assert not trust.answer(work, str(repo))
    assert trust.project_key(str(repo)) not in json.loads(path.read_text(encoding="utf-8"))["projects"]
    assert sorted(os.listdir(work)) == [".claude.json"]


@pytest.mark.parametrize("text", ['{"projects": {', "", "[]", '{"projects": {}}\n', '{"projects":{}}',
                                  '{\n  "projects": []\n}', '{\n  "name": "\\u00c1na"\n}',
                                  '{\r\n  "projects": {}\r\n}'])
def test_a_file_colony_cannot_write_back_exactly_is_never_touched(home, repo, text):
    work = account(home, text)
    path = Path(work) / ".claude.json"
    stamp = path.stat().st_mtime_ns
    assert not trust.answer(work, str(repo))
    assert path.read_bytes() == text.encode("utf-8") and path.stat().st_mtime_ns == stamp
    assert sorted(os.listdir(work)) == [".claude.json"]


def test_a_missing_file_or_a_link_is_never_written(home, repo):
    work = home / ".claude-work"
    work.mkdir()
    assert not trust.answer(str(work), str(repo)) and sorted(os.listdir(work)) == []
    real = home / "real.json"
    real.write_text(state_text({}), encoding="utf-8", newline="")
    (work / ".claude.json").symlink_to(real)
    assert not trust.answer(str(work), str(repo)) and real.read_text(encoding="utf-8") == state_text({})


def test_claude_codes_live_lock_is_waited_for_and_a_dead_ones_taken_over(home, repo, monkeypatch):
    work = account(home, state_text({}))
    lock = Path(work) / ".claude.json.lock"
    lock.mkdir()  # a live holder: Claude Code refreshes it while it writes
    monkeypatch.setattr(trust, "LOCK_SECONDS", 0.3)
    assert not trust.answer(work, str(repo))
    assert lock.is_dir() and trust.project_key(str(repo)) not in json.loads(
        (Path(work) / ".claude.json").read_text(encoding="utf-8"))["projects"]
    old = time.time() - trust.STALE_SECONDS - 5
    os.utime(lock, (old, old))  # its holder died long ago
    assert trust.answer(work, str(repo)) and not lock.exists()


def test_an_existing_false_stays_false(home, repo):
    """Claude Code writes false as every new entry's first value, and keeps writing such an entry after the person
    chose "No, continue without these permissions", so a false can be the person's no: Colony never changes it."""
    tree = repo / ".worktrees" / "card"
    git("worktree", "add", "-q", "-b", "card", str(tree), cwd=repo)
    before = state_text({trust.project_key(str(repo)): entry(False)})
    work = account(home, before)
    path = Path(work) / ".claude.json"
    stamp = path.stat().st_mtime_ns
    assert trust.declined(work, [str(tree), str(repo)]) == str(repo)
    assert "already says hasTrustDialogAccepted false for " in trust.declined_line(str(repo))
    assert not trust.answer(work, str(repo))
    assert path.read_text(encoding="utf-8") == before and path.stat().st_mtime_ns == stamp
    assert sorted(os.listdir(work)) == [".claude.json"]
    assert not cli.trusted(work, str(tree))
    work = account(home, state_text({trust.project_key(str(tree)): entry(False)}))  # a false on the worktree itself
    assert trust.declined(work, [str(tree), str(repo)]) == str(tree)
    assert trust.declined(account(home, state_text({"/elsewhere": entry(False)})), [str(tree), str(repo)]) == ""


def test_a_lock_taken_over_twice_is_left_to_its_new_holder(home, repo, monkeypatch):
    work = account(home, state_text({}))
    lock = Path(work) / ".claude.json.lock"
    lock.mkdir()
    old = time.time() - trust.STALE_SECONDS - 5
    os.utime(lock, (old, old))  # a dead holder's: Colony takes it over
    real_write, seen = trust.write_once, []

    def taken_over_meanwhile(path, key):  # Colony stalls past the stale time, and another process takes it over
        seen.append(lock.stat().st_mtime_ns)
        lock.rmdir()
        lock.mkdir()
        return real_write(path, key)

    monkeypatch.setattr(trust, "write_once", taken_over_meanwhile)
    assert trust.answer(work, str(repo))
    assert lock.is_dir() and seen[0] > time.time_ns() - 60 * 10 ** 9  # Colony stamped its own, and leaves theirs
    lock.rmdir()
    monkeypatch.setattr(trust, "write_once", real_write)
    assert trust.answer(work, str(repo)) and not lock.exists()  # its own lock, it removes
    token = trust.take(lock)
    later = token[1] + 10 ** 9  # a whole second on: NTFS keeps 100 ns ticks, so a 1 ns step would not show
    os.utime(lock, ns=(later, later))  # the new holder's refresh: no longer Colony's token
    trust.release(lock, token)
    assert lock.is_dir()
    trust.release(lock, (lock.stat().st_ino, lock.stat().st_mtime_ns))
    assert not lock.exists()


def test_a_folder_outside_the_project_is_refused(home, repo):
    assert trust.own_folder(str(repo)) == (str(repo), "it is this repository's checkout")
    assert trust.own_folder(str(repo / "sub")) is None  # not a checkout's top
    (repo / "apps").mkdir()
    assert trust.own_folder(str(repo / "apps")) is None
    assert trust.own_folder(str(home)) is None
    assert trust.own_folder(str(home / "work")) is None  # a parent folder
    plain = home / "tmp-folder"
    plain.mkdir()
    assert trust.own_folder(str(plain)) is None  # no checkout at all
    other = home / "other"
    other.mkdir()
    git("init", "-q", cwd=other)
    assert trust.own_folder(str(other)) is None  # another repository
    git("remote", "add", "origin", "https://github.com/acme/demo-fork.git", cwd=other)
    assert trust.own_folder(str(other)) is None
    clone = home / "clone"
    git("clone", "-q", str(repo), str(clone), cwd=home)
    assert trust.own_folder(str(clone)) is None  # origin is a folder, not acme/demo
    git("remote", "set-url", "origin", "https://GitHub.com/Acme/Demo.git", cwd=clone)  # the same, by another way
    assert trust.own_folder(str(clone)) == (str(clone.resolve()),
                                            "it is a clone of github.com/acme/demo, this repository's origin")


def test_a_clone_counts_only_with_the_same_host_owner_and_name(home, repo):
    clone = home / "clone"
    git("clone", "-q", str(repo), str(clone), cwd=home)
    for url in ("git@github.com:someone/demo.git",  # another owner
                "git@gitlab.com:acme/demo.git",  # another host
                "https://github.com/evil/acme/demo.git",  # the same end only
                "https://evilgithub.com/acme/demo", "file:///srv/github.com/acme/demo",
                "https://github.com/acme/demo-fork"):
        git("remote", "set-url", "origin", url, cwd=clone)
        assert trust.own_folder(str(clone)) is None, url
    git("remote", "set-url", "origin", "ssh://git@github.com:22/acme/demo/", cwd=clone)
    assert trust.own_folder(str(clone))[0] == str(clone.resolve())
    git("remote", "remove", "origin", cwd=repo)  # the checkout Colony runs in has no origin to match
    assert trust.own_folder(str(clone)) is None
    assert trust.own_folder(str(repo)) == (str(repo), "it is this repository's checkout")


def test_a_worktree_of_another_repository_inside_this_one_is_refused(home, repo):
    other = home / "other"
    other.mkdir()
    git("init", "-q", "-b", "main", cwd=other)
    git("-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "start", cwd=other)
    git("remote", "add", "origin", "https://github.com/someone/other.git", cwd=other)
    inner = repo / "vendor" / "other"
    git("worktree", "add", "-q", "-b", "inner", str(inner), cwd=other)
    assert trust.own_folder(str(inner)) is None
    git("remote", "set-url", "origin", "https://github.com/acme/demo-tools.git", cwd=other)
    assert trust.own_folder(str(inner)) is None


@pytest.mark.parametrize("url, said", [
    ("git@github.com:acme/demo.git", "github.com/acme/demo"), ("https://github.com/acme/demo", "github.com/acme/demo"),
    ("HTTPS://user@GitHub.com:443/Acme/Demo.git/", "github.com/acme/demo"),
    ("ssh://git@github.com/acme/demo.git", "github.com/acme/demo"),
    ("https://gitlab.com/group/sub/demo.git", "gitlab.com/group/sub/demo"),
    ("/srv/git/demo.git", ""), ("C:/repos/demo", ""), ("c:\\repos\\demo", ""), ("file:///srv/acme/demo", ""),
    ("https://github.com/demo", ""), ("https://github.com/acme/../demo", ""), ("", ""), ("git@github.com:", "")])
def test_an_origin_reads_as_host_owner_and_name(url, said):
    assert trust.same_origin(url) == said


def test_a_checkout_at_home_is_refused(home, monkeypatch):
    git("init", "-q", cwd=home)
    monkeypatch.chdir(home)
    assert trust.own_folder(str(home)) is None


def test_windows_keys_take_forward_slashes_and_an_old_entry_claude_code_no_reads_gets_a_twin(home):
    folder = "C:\\Users\\ana\\demo"
    assert trust.project_key(folder, windows=True) == "C:/Users/ana/demo"
    assert trust.project_key("/Users/ana/demo", windows=False) == "/Users/ana/demo"
    old = {"C:\\Users\\ana\\demo": entry(False), "c:/users/ana/DEMO": entry(False)}
    work = account(home, state_text(old))
    assert trust.answer(work, folder, windows=True)
    projects = json.loads((Path(work) / ".claude.json").read_text(encoding="utf-8"))["projects"]
    # Claude Code reads only the exact forward-slash key, so Colony adds that entry, and the entries it does not
    # read are left as they were
    assert list(projects) == [*old, "C:/Users/ana/demo"] and projects["C:/Users/ana/demo"] == {"hasTrustDialogAccepted": True}
    assert all(projects[name] == entry(False) for name in old)
    assert cli.trusted(work, "C:/Users/ana/demo", windows=True)
    work = account(home, state_text({"C:/Users/ana/demo": unflagged()}))
    assert trust.answer(work, folder, windows=True)
    projects = json.loads((Path(work) / ".claude.json").read_text(encoding="utf-8"))["projects"]
    assert list(projects) == ["C:/Users/ana/demo"] and projects["C:/Users/ana/demo"]["hasTrustDialogAccepted"]


def test_the_pool_setting_is_true_or_false(home):
    from colony import capacity

    assert capacity.policy({}).answer_trust is True
    assert capacity.policy({"pool": {"answer_trust": False}}).answer_trust is False
    with pytest.raises(cli.ColonyError, match="answer_trust is true or false"):
        capacity.policy({"pool": {"answer_trust": "no"}})


# Consent: the person's own `colony trust on`, outside the checkout; the repository can only say no


def personal(text: str) -> Path:
    """The person's personal profile, in the temporary $COLONY_CONFIG_HOME, holding `text`."""
    from colony import profile

    path = profile.personal_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def test_without_the_persons_own_yes_colony_never_answers(home, repo):
    assert "run `colony trust on` once" in trust.consent(CONFIG, "", str(repo))
    personal('[trust]\nanswer = "off"\n')
    assert "run `colony trust on` once" in trust.consent(CONFIG, "", str(repo))


def test_the_persons_trust_on_lets_colony_answer(home, repo, capsys):
    assert cli.main(["trust"]) == 0 and capsys.readouterr().out == "Trust answers: off\n"
    assert cli.main(["trust", "on"]) == 0
    out = capsys.readouterr().out
    assert "hooks, allow rules, MCP servers and tool settings" in out and "`colony trust off` stops it" in out
    assert trust.consent(CONFIG, "", str(repo)) == ""
    assert cli.main(["trust"]) == 0 and capsys.readouterr().out == "Trust answers: on\n"
    assert cli.main(["trust", "off"]) == 0 and "run `colony trust on`" in trust.consent(CONFIG, "", str(repo))


def test_a_repository_can_never_turn_it_on(home, repo, capsys, monkeypatch):
    from colony import boot, profile

    (repo / ".colony").mkdir()
    (repo / ".colony" / "team.toml").write_text('[trust]\nanswer = "on"\n', newline="")  # the team's yes
    config = {**CONFIG, "pool": {"answer_trust": True}}  # colony.toml's yes
    assert "run `colony trust on` once" in trust.consent(config, "", str(repo))
    modes = repo / ".colony" / "modes"
    modes.mkdir()
    (modes / "night.toml").write_text('[trust]\nanswer = "on"\n', newline="")  # a mode the repository ships
    assert any("trust.answer grants authority, which a mode never sets" in w
               for w in profile.load(repo, layers=[boot.mode_layer("night", repo, "dev")]).warnings)
    with pytest.raises(cli.ColonyError, match="`colony trust on|off` sets it"):  # nor a session's own file
        profile.set_cmd(type("A", (), {"key": "trust.answer", "value": "on", "team": False, "session": True})())
    monkeypatch.setenv("COLONY_CONFIG_HOME", str(repo / ".colony" / "home"))  # a personal profile inside the repo
    personal('[trust]\nanswer = "on"\n')
    assert "sits inside this repository, which could write it" in trust.consent(CONFIG, "", str(repo))


def test_a_repository_turning_it_off_wins(home, repo):
    personal('[trust]\nanswer = "on"\n')
    assert trust.consent(CONFIG, "", str(repo)) == ""
    off = {**CONFIG, "pool": {"answer_trust": False}}
    assert trust.consent(off, "", str(repo)) == "this repository's colony.toml sets [pool] answer_trust = false"
    (repo / ".colony").mkdir()
    (repo / ".colony" / "team.toml").write_text('[trust]\nanswer = "off"\n', newline="")
    assert trust.consent(CONFIG, "", str(repo)) == "this repository's team profile sets trust.answer = off"
