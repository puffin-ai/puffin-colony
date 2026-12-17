"""Tests for the roles rule: every session a person types into is a lead (plain `colony` inside it, `colony claim`), helpers belong to
one lead (`colony join`, `colony take`), presence across computers (status comments, `colony who`), the leads'
heartbeats, and the accounts' usage, resets and order."""
import argparse
import json
import multiprocessing
import os
import shlex
import subprocess
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path

import pytest

from conftest import stub_path
from colony import capacity, cli, presence, wait
from colony.trust import project_key

PACKAGE = Path(str(resources.files("colony")))
CONFIG = """
[project]
name = "demo"
repo = "acme/demo"
base = "dev"
worktrees = "~/trees"
checks = "make check"
[accounts.main]
config_dir = "~/.claude"
person = "ana"
[accounts.admin]
config_dir = "~/.claude-work"
person = "ana"
[roles]
lead = { model = "m", effort = "high" }
builder = { model = "m", effort = "medium" }
reviewer = { model = "m", effort = "high" }
walker = { model = "m", effort = "medium" }
fixer = { model = "m", effort = "medium" }
[gate]
rubric = ["bugs"]
max_rounds = 5
walk = true
[budget]
provider_dollars = 0
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary HOME, a PATH with a stub folder and no real claude or gh, and no session env."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", stub_path(tmp_path / 'bin'))
    for key in (cli.SESSION_ENV, cli.PERSON_ENV, wait.TOKEN_ENV, wait.LEAD_ENV, "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    return tmp_path


@pytest.fixture
def host(home, monkeypatch):
    """A fresh git repo to run in, with no .colony folder yet."""
    repo = home / "host"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    return repo.resolve()


@pytest.fixture
def config(host):
    """A two-account config for ana, written to .colony/colony.toml and loaded."""
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG)
    return cli.load_config()


class GitHub:
    """Stand-in status comments: `read` returns them, and `keep`'s writes land here instead of GitHub."""

    def __init__(self, monkeypatch):
        self.comments: list[dict] = []
        self.calls: list[tuple] = []
        self.unreadable = ""  # set: reading the comments fails with this error
        self.down = ""  # set: every gh call fails with this error
        self.deployments: list[dict] = []  # GitHub's deployments, each with its newest status as "status"
        monkeypatch.setattr(presence, "where", lambda config, within=600: 5)
        monkeypatch.setattr(wait, "gh", self.gh)

    def add(self, status: presence.Status) -> None:
        self.comments.append({"id": 100 + len(self.comments), "body": presence.body(status),
                              "author_association": "OWNER"})

    def gh(self, *args: str) -> str:
        self.calls.append(args)
        if self.down:
            raise wait.GhError(self.down)
        if args[:2] == ("api", "--paginate"):
            if self.unreadable:
                raise wait.GhError(self.unreadable)
            if "--jq" in args:  # one comment per line, as gh prints `--jq '.[]'`
                return "".join(json.dumps(comment) + "\n" for comment in self.comments)
            return json.dumps(self.comments)
        if args[:3] == ("api", "-X", "PATCH"):
            number = int(args[3].rsplit("/", 1)[-1])
            next(c for c in self.comments if c["id"] == number)["body"] = args[5].removeprefix("body=")
            return "{}"
        if args[:2] == ("issue", "list"):
            return json.dumps([{"number": 5, "title": wait.COORDINATION}])
        if args[0] == "api" and "/deployments" in args[1]:
            if "/statuses" in args[1]:
                number = int(args[1].split("/deployments/")[1].split("/")[0])
                return json.dumps([next(d["status"] for d in self.deployments if d["id"] == number)])
            return json.dumps(self.deployments)
        if args[0] == "api":
            self.comments.append({"id": 100 + len(self.comments), "body": args[3].removeprefix("body="),
                                  "author_association": "OWNER"})
            return json.dumps({"id": self.comments[-1]["id"]})
        return json.dumps({"body": "Folders: apps/web/\npredicted: S, 20 min"})  # a card handed out has a size


@pytest.fixture
def github(monkeypatch):
    return GitHub(monkeypatch)


def lead(name="ana-engine-lead", folders=(), computer="PC-2", at=None, person="ana") -> presence.Status:
    return presence.Status(name, "lead", person=person, computer=computer, account="admin", folders=list(folders),
                           at=time.time() if at is None else at)


def hi(capsys, monkeypatch=None) -> str:
    """Plain `colony` inside a Claude Code session."""
    import os
    os.environ["CLAUDECODE"] = "1"
    try:
        assert cli.main([]) == 0
    finally:
        del os.environ["CLAUDECODE"]
    return capsys.readouterr().out


# A session a person opens is a lead


def test_colony_in_a_session_with_no_config_runs_setup_in_that_session(host, capsys):
    out = hi(capsys)
    assert "not set up in this repo, since .colony/colony.toml is missing. Set it up in this session" in out
    assert "You are setting up Puffin Colony in this repository." in out  # the setup prompt itself, to follow here


def test_colony_in_a_terminal_opens_setup_or_a_lead_session_instead(host, capsys, monkeypatch):
    opened = []
    monkeypatch.setattr(cli, "setup", lambda args: opened.append("setup") or 0)
    monkeypatch.setattr(cli, "lead", lambda config, args: opened.append("lead") or 0)
    assert cli.main([]) == 0
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG)
    assert cli.main([]) == 0
    assert opened == ["setup", "lead"]


def test_colony_hi_is_no_longer_a_command():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["hi"])


def test_setup_print_prints_the_filled_setup_prompt(host, capsys):
    assert cli.main(["setup", "--print"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("You are setting up Puffin Colony in this repository.") and "{package}" not in out


def test_setup_hands_a_new_orchestrator_the_study_step(host, capsys):
    """A new orchestrator studies the product's own source of truth before its first plan, whether it follows the
    printed setup prompt or the setup skill, and the summary no longer stands in for that study."""
    assert cli.main(["setup", "--print"]) == 0
    out = capsys.readouterr().out
    assert "## Study before the first plan" in out
    for part in ("studies the project before its first plan", "source of truth for what the product is",
                 "checks every product claim in a lead's brief", "never a replacement for that study"):
        assert part in out, part
    setup = (Path(cli.__file__).resolve().parent / "skills" / "colony-setup" / "SKILL.md").read_text()
    assert "study the project before your first plan" in setup and "source of truth" in setup


def test_the_pointer_line_setup_writes_sends_a_plain_hi_to_colony_hi():
    prompt = cli.fill_names(cli.package_file("prompts", "setup.md"))
    assert prompt.count("run `colony` first and do what it prints.") == 2


def test_a_new_chat_with_no_lead_alive_becomes_the_main_lead_without_a_question(home, config, github, capsys,
                                                                                monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-work"))
    out = hi(capsys)
    assert "this session leads ana-main-lead, over the whole repo" in out
    beat = json.loads((home / ".colony" / "demo" / "ana-main-lead.heartbeat").read_text())
    assert beat["session"] == "ana-main-lead" and beat["account"] == "admin"
    assert f"COLONY_SESSION=lead COLONY_LEAD=ana-main-lead COLONY_PERSON=ana {wait.TOKEN_ENV}={beat['token']}" in out
    assert "?" not in out.split("Next:")[1]  # it asks the person nothing about what it is
    assert presence.registry()["ana-main-lead"] == {"person": "ana", "folders": []}
    assert presence.parse(github.comments[0]["body"]).name == "ana-main-lead"  # its status comment



def test_a_dry_run_names_the_lead_it_would_claim_and_claims_nothing(home, config, github, capsys):
    import os
    os.environ["CLAUDECODE"] = "1"
    try:
        assert cli.main(["--dry-run"]) == 0
    finally:
        del os.environ["CLAUDECODE"]
    assert "this session would lead ana-main-lead, over the whole repo. Nothing ran." in capsys.readouterr().out
    assert not (home / ".colony" / "demo").exists()  # no heartbeat
    assert not presence.registry() and not github.comments  # no registry entry, no status comment
    assert cli.claim(config, argparse.Namespace(stream="web", folders=["apps/web"], person=None, dry_run=True)) == 0
    assert "This session would lead ana-web-lead, over apps/web/. Nothing ran." in capsys.readouterr().out
    assert not presence.registry() and not github.comments

def test_a_quiet_lead_person_hears_only_conversation_and_what_they_must_act_on(home, host, config, github, capsys):
    (host / ".colony" / "colony.toml").write_text(CONFIG + "\n[people.ana]\nquiet_lead = true\n")
    assert "ana wants a quiet lead ([people.ana] quiet_lead = true): act on notifications silently" in hi(capsys)


def test_a_lead_keeps_the_person_posted_by_default(home, config, github, capsys):
    assert not cli.quiet_lead(config, "ana")
    assert "quiet lead" not in hi(capsys)


def test_a_new_chat_beside_a_live_lead_is_a_lead_too_and_asks_only_whats_mine(home, config, github, capsys):
    github.add(lead(folders=["apps/api/"]))
    out = hi(capsys)
    assert "- ana-engine-lead (ana, PC-2): apps/api/" in out
    assert 'ask the person only "What\'s mine?"' in out and "avoiding apps/api/" in out
    assert "builder" not in out.lower().split("next:")[1]  # it never offers to be a builder
    assert not list((home / ".colony" / "demo").glob("*.heartbeat"))  # it claims nothing before the answer


def orchestrator_mode() -> None:
    """The person's own profile sets team.shape to orchestrator."""
    import os
    folder = Path(os.environ["COLONY_CONFIG_HOME"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profile.toml").write_text('[team]\nshape = "orchestrator"\n')


def orchestrate(config, area=None, **flags):
    args = argparse.Namespace(area=area, person=None, dry_run=False)
    vars(args).update(flags)
    return cli.orchestrate(config, args)


@pytest.mark.parametrize("others", [[], ["apps/api/"]])
def test_in_orchestrator_mode_plain_colony_takes_the_plain_name_and_no_folders(home, config, github, capsys, others):
    orchestrator_mode()
    if others:
        github.add(lead(folders=others))  # a lead alive is no orchestrator of ana's, so it asks nothing
    out = hi(capsys)
    assert "is an orchestrator" in out and "This session is the orchestrator ana-orchestrator, over no folders" in out
    assert "COLONY_LEAD=ana-orchestrator" in out and "which area" not in out
    assert "What's mine" not in out and "colony claim" not in out and "ana-main-lead" not in out
    assert presence.registry() == {"ana-orchestrator": {"person": "ana", "folders": []}}


def test_in_orchestrator_mode_plain_colony_asks_the_area_only_when_the_person_has_an_orchestrator(home, config,
                                                                                                github, capsys):
    orchestrator_mode()
    github.add(lead(name="ana-orchestrator"))
    out = hi(capsys)
    assert "ana's live orchestrators: ana-orchestrator." in out
    assert "ask the person only which area this orchestrator runs" in out
    assert "colony orchestrator <area>" in out and "ana-<area>-orchestrator" in out
    assert not list((home / ".colony").rglob("*.heartbeat")) and not presence.registry()  # it claims nothing


def test_an_orchestrator_holds_no_folders_and_its_group_leads_claims_never_clash_with_it(home, config, github, capsys):
    orchestrator_mode()
    assert orchestrate(config, "engine") == 0
    out = capsys.readouterr().out
    assert "This session is the orchestrator ana-engine-orchestrator, over no folders" in out
    assert "COLONY_SESSION=lead COLONY_LEAD=ana-engine-orchestrator COLONY_PERSON=ana" in out
    assert presence.registry()["ana-engine-orchestrator"] == {"person": "ana", "folders": []}
    status = presence.parse(github.comments[0]["body"])
    assert status.name == "ana-engine-orchestrator" and status.kind == "lead" and not status.rest
    assert "- folders: no folders, as an orchestrator" in github.comments[0]["body"]
    # Its group leads claim the rest of the repo and folders, and none clashes with it.
    assert cli.claim(config, argparse.Namespace(stream="auth", folders=[], person=None)) == 0
    assert cli.claim(config, argparse.Namespace(stream="ui", folders=["apps/web"], person=None)) == 0
    capsys.readouterr()
    assert cli.main(["who"]) == 0
    assert "- ana-engine-orchestrator: ana on" in (who := capsys.readouterr().out)
    assert "Folders: no folders, as an orchestrator." in who
    assert cli.main(["leads"]) == 0
    leads = capsys.readouterr().out
    assert "The rest of the repo: ana-auth-lead." in leads
    assert "ana-engine-orchestrator" in leads and "no folders, as an orchestrator" in leads
    with pytest.raises(cli.ColonyError, match="is an orchestrator, which holds no folders"):
        import os
        os.environ[wait.LEAD_ENV] = "ana-engine-orchestrator"
        try:
            cli.claim(config, argparse.Namespace(stream="apps/api", folders=[], add=True, release=False, person=None))
        finally:
            del os.environ[wait.LEAD_ENV]


def test_orchestrator_names_the_session_plainly_with_no_area_and_by_area_with_one(home, config, github, capsys):
    assert orchestrate(config) == 0  # no area: the person's plain orchestrator, whatever the mode
    out = capsys.readouterr().out
    assert "This session is the orchestrator ana-orchestrator, over no folders" in out
    assert "COLONY_SESSION=lead COLONY_LEAD=ana-orchestrator COLONY_PERSON=ana" in out
    assert orchestrate(config, "engine") == 0  # an area: today's <person>-<area>-orchestrator
    assert "This session is the orchestrator ana-engine-orchestrator" in capsys.readouterr().out
    assert orchestrate(config, "marketing") == 0  # a second area: a second orchestrator of the same person
    assert set(presence.registry()) == {"ana-orchestrator", "ana-engine-orchestrator", "ana-marketing-orchestrator"}
    assert presence.orchestrator_of("Ana") == "ana-orchestrator"
    assert cli.lead_named("ana-orchestrator") and cli.orchestrator_named("ana-orchestrator")
    assert cli.lead_named("ana-marketing-orchestrator") and not cli.lead_named("builder-1")


def stop(home, name):
    """The orchestrator's session stopped: its heartbeat goes stale."""
    beat = home / ".colony" / "demo" / f"{name}.heartbeat"
    stale = json.loads(beat.read_text())
    stale["at"] -= wait.HEARTBEAT_FRESH + 1
    beat.write_text(json.dumps(stale))


def test_a_stopped_orchestrator_resumes_by_its_name(home, config, github, capsys):
    orchestrator_mode()
    assert orchestrate(config, "engine") == 0
    assert orchestrate(config) == 0
    stop(home, "ana-engine-orchestrator")
    stop(home, "ana-orchestrator")
    github.comments.clear()
    capsys.readouterr()
    out = hi(capsys)  # no orchestrator of ana's alive: plain colony resumes the plain one, and names the other
    assert "Stopped, and resumed by naming its area: ana-engine-orchestrator." in out
    assert "This session resumes the orchestrator ana-orchestrator" in out
    assert orchestrate(config, "engine") == 0
    assert "This session resumes the orchestrator ana-engine-orchestrator" in capsys.readouterr().out


def posted(github) -> list[str]:
    """The bodies of the lines posted with `gh issue comment`."""
    return [call[call.index("--body") + 1] for call in github.calls if call[:2] == ("issue", "comment")]


def plan_of(home, name):
    return json.loads((home / ".colony" / "demo" / f"plan-{name}.json").read_text())


@pytest.mark.parametrize("live", [True, False])
def test_rename_moves_an_orchestrator_with_its_plan_handover_and_status_and_tells_its_leads(
        home, config, github, capsys, monkeypatch, live):
    from colony import boot, folders, messages, tidy

    monkeypatch.setenv(cli.CLAUDE_SESSION_ENV, "0d6f1c2e-5b7a-4c3d-9e8f-1a2b3c4d5e6f")
    assert orchestrate(config, "feedback") == 0
    old, new = "ana-feedback-orchestrator", "ana-orchestrator"
    state = home / ".colony" / "demo"
    identity = cli.identity_path("0d6f1c2e-5b7a-4c3d-9e8f-1a2b3c4d5e6f")
    token = json.loads(identity.read_text())[wait.TOKEN_ENV]
    now = time.time()
    boot.write_plan(config, old, {"request": "the testers' feedback", "lead": old, "person": "ana",
                                  "shape": "orchestrator", "groups": [
                                      {"name": "web", "lead": "ana-web-lead", "started": now, "folders": ["web/"]},
                                      {"name": "api", "lead": "ana-api-lead", "started": now, "done_at": now},
                                      {"name": "docs", "folders": ["docs/"]}]})
    wait.write_json(boot.handover_path(config, old), {"who": old, "at": now})
    wait.write_json(state / f"{old}-web-lead.json", {"someone": "else's"})  # another session's file stays
    assert (state / f"{old}-status.json").exists() and (state / f"{old}.heartbeat").exists()
    if not live:
        stop(home, old)
        github.comments.clear()  # its status comment is gone too
    github.calls.clear()
    capsys.readouterr()
    if live:  # run inside the orchestrator itself
        monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
        monkeypatch.setenv(wait.LEAD_ENV, old)
        monkeypatch.setenv(wait.TOKEN_ENV, token)
        assert orchestrate(config, rename="ana-orchestrator") == 0
    else:  # a stopped one, named by its area
        assert orchestrate(config, "feedback", rename="ana-orchestrator") == 0
    out = capsys.readouterr().out
    assert f"Renamed {old} to {new}" in out and "told ana-web-lead." in out
    # Its plan, handover, status and heartbeat carry the new name; nothing of the old name is left but a stranger's.
    assert plan_of(home, new)["lead"] == new and not (state / f"plan-{old}.json").exists()
    assert wait.read_json(boot.handover_path(config, new), {})["who"] == old  # its text moves as it was
    assert (state / f"{new}-status.json").exists()
    assert json.loads((state / f"{new}.heartbeat").read_text())["session"] == new
    assert [p.name for p in state.iterdir() if p.name.startswith(old) and p.suffix != ".lock"] == \
        [f"{old}-web-lead.json"]
    assert new in presence.registry() and old not in presence.registry()
    assert json.loads(identity.read_text())[wait.LEAD_ENV] == new  # its session's next command runs as the new name
    # Only the group lead still at work hears it, in one line.
    told = [line for body in posted(github) for line in wait.strip_extras(body).splitlines()]
    assert [line.split(":", 1)[0] for line in told] == ["for ana-web-lead"]
    assert f"your orchestrator {old} is now {new}" in told[0] and f"colony say {new}" in told[0]
    if live:
        assert f"stop your `colony wait` and start it again in the background, so it reads the lines for {new}" in out
    # A group lead's `colony say` to the new name lands with the new orchestrator's wait.
    github.calls.clear()
    monkeypatch.setenv(cli.SESSION_ENV, cli.LEAD)
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    monkeypatch.delenv(cli.CLAUDE_SESSION_ENV)
    here = messages.local_names("demo")  # what this computer knows, which a line's name check reads
    assert here[new] == "lead" and old not in here
    monkeypatch.setattr(tidy, "keep_short", lambda config, number: None)  # the issue is far from full
    assert cli.main(["say", new, "web: the first done-when result is met"]) == 0
    monkeypatch.setenv(wait.LEAD_ENV, new)
    landed = [line for body in posted(github) for line, _ in wait.taken(body, wait.lead_session(config, new), "5")]
    assert landed == ["for ana-orchestrator: web: the first done-when result is met (from ana-web-lead)"]
    assert folders.leads()[new] == {"person": "ana", "folders": []}


def test_rename_refuses_a_taken_name_an_unknown_orchestrator_and_no_name(home, config, github, capsys):
    assert orchestrate(config, "feedback") == 0
    assert orchestrate(config, "engine") == 0
    with pytest.raises(cli.ColonyError, match="ana-engine-orchestrator is taken"):
        orchestrate(config, "feedback", rename="engine")
    with pytest.raises(cli.ColonyError, match="holds no orchestrator ana-web-orchestrator"):
        orchestrate(config, "web", rename="ana-orchestrator")
    with pytest.raises(cli.ColonyError, match="name the orchestrator to rename"):
        orchestrate(config, rename="ana-orchestrator")
    assert orchestrate(config, "feedback", rename="ana-orchestrator", dry_run=True) == 0
    assert "This would rename ana-feedback-orchestrator to ana-orchestrator" in capsys.readouterr().out
    assert "ana-feedback-orchestrator" in presence.registry()  # a dry run moves nothing


def test_colony_o_names_the_plain_orchestrator_just_as_colony_orchestrator_does(home, config, github, capsys):
    assert cli.main(["orchestrator", "--dry-run"]) == 0
    long = capsys.readouterr().out
    assert cli.main(["o", "--dry-run"]) == 0
    assert capsys.readouterr().out == long and "would be the orchestrator ana-orchestrator" in long
    assert cli.main(["o"]) == 0
    out = capsys.readouterr().out
    assert "This session is the orchestrator ana-orchestrator, over no folders" in out
    assert "COLONY_SESSION=lead COLONY_LEAD=ana-orchestrator COLONY_PERSON=ana" in out
    assert set(presence.registry()) == {"ana-orchestrator"}
    assert '"o" is short for "orchestrator", and runs `colony o`' in hi(capsys)  # the first message `o`


def feedback_orchestrator_with_a_loan(config, capsys):
    """ana-feedback-orchestrator with a plan and a handover, and ana-web-lead, alive here, lending it web/."""
    from colony import boot, folders

    assert orchestrate(config, "feedback") == 0
    name = "ana-feedback-orchestrator"
    boot.write_plan(config, name, {"request": "the testers' feedback", "lead": name, "person": "ana",
                                   "shape": "orchestrator", "groups": []})
    wait.write_json(boot.handover_path(config, name), {"who": name, "at": time.time()})
    assert cli.claim(config, argparse.Namespace(stream="web", folders=["web/"], person=None)) == 0
    with folders.changing() as data:
        data["lent"].append({"from": "ana-web-lead", "to": name, "paths": ["web/"], "cards": [7], "at": time.time()})
    capsys.readouterr()
    return name


def test_retire_deletes_a_stopped_orchestrators_plan_handover_state_registry_entry_and_the_loans_to_it(
        home, config, github, capsys):
    from colony import boot, folders

    name = feedback_orchestrator_with_a_loan(config, capsys)
    stop(home, name)
    github.comments[:] = [c for c in github.comments if name not in c["body"]]  # its status comment is gone too
    state = home / ".colony" / "demo"
    assert cli.main(["leads"]) == 0
    assert f"lends web/ to {name} for #7" in capsys.readouterr().out
    assert orchestrate(config, "feedback", retire=True, dry_run=True) == 0
    dry = capsys.readouterr().out
    assert f"This would retire {name}, deleting" in dry and "Nothing ran." in dry
    assert f"plan-{name}.json" in dry and f"{name}-handover.json" in dry and f"{name}.heartbeat" in dry
    assert "its registry entry" in dry and "1 loan other leads made to it (ana-web-lead's web/)" in dry
    assert boot.plan_path(config, name).exists() and name in presence.registry()  # a dry run deletes nothing
    assert orchestrate(config, name, retire=True) == 0  # named in full this time
    out = capsys.readouterr().out
    assert f"Retired {name}: deleted" in out and f"{name}-status.json" in out and "1 loan other leads made to it" in out
    assert not [p.name for p in state.iterdir() if p.name.startswith(name) and p.suffix != ".lock"]
    assert not boot.plan_path(config, name).exists()
    assert name not in presence.registry() and "ana-web-lead" in presence.registry()
    assert not folders.load()["lent"]
    assert cli.main(["leads"]) == 0
    assert name not in capsys.readouterr().out  # no loan to it, and no registry entry, is listed any more


def test_retire_deletes_copies_of_a_stopped_orchestrators_plan_even_when_they_are_all_that_is_left(
        home, config, github, capsys):
    from colony import boot

    name = feedback_orchestrator_with_a_loan(config, capsys)
    stop(home, name)
    github.comments[:] = [c for c in github.comments if name not in c["body"]]
    plan = boot.plan_path(config, name)
    copy = plan.with_name(f"{plan.name}.bak")
    copy.write_text(plan.read_text())
    assert orchestrate(config, name, retire=True) == 0
    assert f"{plan.name}.bak" in capsys.readouterr().out and not copy.exists() and not plan.exists()
    copy.write_text("{}")  # a copy made by hand after it retired: nothing else of it is left
    assert orchestrate(config, "feedback", retire=True) == 0
    assert f"Retired {name}: deleted 1 file ({copy.name})" in capsys.readouterr().out and not copy.exists()


@pytest.mark.parametrize("where", ["here", "PC-2"])
def test_retire_refuses_a_live_orchestrator_here_or_on_another_computer_and_one_this_computer_lacks(
        home, config, github, capsys, where):
    name = feedback_orchestrator_with_a_loan(config, capsys)
    if where != "here":  # it stopped here, and runs on another computer now
        stop(home, name)
        github.comments[:] = [c for c in github.comments if name not in c["body"]]
        github.add(lead(name=name, computer=where))
    with pytest.raises(cli.ColonyError, match=f"{name} is alive {'here' if where == 'here' else 'on PC-2'}"):
        orchestrate(config, "feedback", retire=True)
    assert name in presence.registry() and (home / ".colony" / "demo" / f"plan-{name}.json").exists()
    with pytest.raises(cli.ColonyError, match="holds no orchestrator ana-web-orchestrator"):
        orchestrate(config, "web", retire=True)
    with pytest.raises(cli.ColonyError, match="name the orchestrator to retire"):
        orchestrate(config, retire=True)


def test_a_second_lead_avoids_the_first_ones_folders(home, config, github, capsys):
    github.add(lead(folders=["apps/api/"]))
    with pytest.raises(cli.ColonyError, match="apps/api/db/ overlaps apps/api/ of ana-engine-lead"):
        cli.claim(config, argparse.Namespace(stream="data", folders=["apps/api/db"], person=None))
    assert cli.claim(config, argparse.Namespace(stream="web", folders=["apps/web"], person=None)) == 0
    assert "This session leads ana-web-lead, over apps/web/." in capsys.readouterr().out
    assert presence.registry()["ana-web-lead"]["folders"] == ["apps/web/"]


def test_a_lead_name_alive_on_another_computer_is_refused(home, config, github):
    github.add(lead(name="ana-web-lead", computer="PC-2"))
    with pytest.raises(cli.ColonyError, match="ana-web-lead is alive on another computer"):
        cli.claim(config, argparse.Namespace(stream="web", folders=[], person=None))


def test_a_stale_status_counts_as_gone(home, config, github, capsys):
    github.add(lead(folders=["apps/api/"], at=time.time() - presence.STATUS_STALE - 1))
    out = hi(capsys)
    assert "this session leads ana-main-lead" in out  # the stale lead is not alive, so this one takes the repo
    assert cli.main(["who"]) == 0
    assert "Gone, no status in 15 minutes: ana-engine-lead" in capsys.readouterr().out


def test_a_lead_whose_session_ended_counts_as_gone_at_once(home, config, github, capsys, monkeypatch):
    ended = subprocess.Popen(["true"])
    ended.wait()  # a process id that has ended
    monkeypatch.setenv(wait.CLAUDE_PID_ENV, str(ended.pid))
    assert "this session leads ana-main-lead" in hi(capsys)
    beat = wait.read_heartbeat("demo", "ana-main-lead")
    assert beat["pid"] == ended.pid and time.time() - beat["at"] < wait.HEARTBEAT_FRESH
    github.add(lead(name="ana-main-lead", computer=presence.computer()))  # its status comment is fresh too
    assert "ana-main-lead" not in [status.name for status in presence.everyone(config)[0]]
    monkeypatch.setenv(wait.CLAUDE_PID_ENV, str(os.getpid()))  # a new session, alive
    assert "this session leads ana-main-lead" in hi(capsys)
    assert wait.read_heartbeat("demo", "ana-main-lead")["pid"] == os.getpid()
    assert "ana-main-lead" in [status.name for status in presence.everyone(config)[0]]


def test_a_lead_session_colony_opened_claims_its_name_when_it_runs_colony(home, config, github, capsys, monkeypatch):
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    assert "this session leads ana-main-lead" in hi(capsys)


def test_a_session_colony_opened_stays_a_helper_and_never_asks(home, config, capsys, monkeypatch):
    monkeypatch.setenv(cli.SESSION_ENV, "builder-3")
    out = hi(capsys)
    assert "This session is builder-3, which colony opened, and is a helper, for good" in out
    assert "never asks the person anything" in out
    assert not list((home / ".colony").rglob("*.heartbeat"))


def test_colony_opens_a_lead_whose_first_prompt_runs_colony_hi(home, config, capsys):
    assert cli.lead(config, argparse.Namespace(person="ana", here=True, dry_run=True)) == 0
    assert "'Run `colony` and do what it prints" in capsys.readouterr().out


# Helpers belong to one lead


def join(config, lead=None, **flags):
    args = argparse.Namespace(lead=lead, person="ana", account=None, here=True, dry_run=True, in_session=False)
    vars(args).update(flags)
    return cli.join(config, args)


def test_join_with_one_lead_joins_it_under_the_next_free_name(home, config, github, capsys):
    github.add(lead(folders=["apps/api/"]))
    github.add(presence.Status("builder-1", "helper", person="ana", lead="ana-engine-lead", at=time.time()))
    join(config, in_session=True, dry_run=False)
    out = capsys.readouterr().out
    assert "This session is builder-2, a helper of ana-engine-lead" in out
    assert presence.parse(github.comments[-1]["body"]).name == "builder-2"  # it claimed the name at once
    assert "COLONY_SESSION=builder-2 COLONY_LEAD=ana-engine-lead COLONY_PERSON=ana" in out
    assert "Never ask the person anything" in out


def test_join_tells_its_lead_with_a_joined_line_the_leads_wait_wakes_on(home, config, github):
    github.add(lead(folders=["apps/api/"]))
    join(config, in_session=True, dry_run=False)
    line = "for ana-engine-lead: joined: builder-1 (from builder-1)"
    assert ("issue", "comment", "5", "--repo", config["project"]["repo"], "--body", line) in github.calls
    assert wait.taken(line, wait.lead_session(config, "ana-engine-lead"), "5") == [(line, True)]


def test_join_asks_once_which_lead_when_there_are_two(home, config, github, capsys, monkeypatch):
    github.add(lead(folders=["apps/api/"]))
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    asked = []
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or "web")
    join(config, in_session=True)
    assert len(asked) == 1 and "1. ana-engine-lead: apps/api/" in asked[0] and "2. ana-web-lead: apps/web/" in asked[0]
    assert "a helper of ana-web-lead" in capsys.readouterr().out


def test_a_pasted_join_inside_a_session_connects_with_no_further_step(home, config, github, capsys, monkeypatch):
    github.add(lead(folders=["apps/api/"]))
    monkeypatch.setenv("CLAUDECODE", "1")
    join(config, lead="ana-engine-lead", dry_run=False)  # no --in-session: being in a session is enough
    out = capsys.readouterr().out
    assert "This session is builder-1, a helper of ana-engine-lead" in out and "Opening" not in out
    assert presence.parse(github.comments[-1]["body"]).lead == "ana-engine-lead"


def test_join_lead_skips_the_question(home, config, github, capsys, monkeypatch):
    github.add(lead(folders=["apps/api/"]))
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    monkeypatch.setattr("builtins.input", lambda text: pytest.fail("join <lead> asked"))
    join(config, lead="engine", in_session=True)
    assert "a helper of ana-engine-lead" in capsys.readouterr().out


def test_join_with_two_leads_and_no_terminal_names_them_instead_of_guessing(home, config, github):
    github.add(lead(folders=["apps/api/"]))
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    with pytest.raises(cli.ColonyError, match="you have 2 live leads, so name one"):
        join(config, in_session=True)


def test_join_with_no_lead_alive_says_to_say_hi_first(home, config, github):
    with pytest.raises(cli.ColonyError, match="open a session in the repo and say hi first"):
        join(config, in_session=True)


def test_a_second_computers_join_skips_a_name_whose_session_has_not_started_yet(home, config, github, capsys,
                                                                               monkeypatch):
    github.add(lead(folders=["apps/api/"]))
    monkeypatch.setattr(cli, "launch", lambda *parts, **flags: 0)  # its session and wait haven't started yet
    monkeypatch.setattr(cli, "join_missing", lambda config, args: [])
    monkeypatch.setattr("colony.capacity.choose_helper_account", lambda config, args: None)
    monkeypatch.setenv(presence.COMPUTER_ENV, "Macs-Laptop")
    join(config, dry_run=False, account="admin")
    claimed = presence.parse(github.comments[-1]["body"])
    assert (claimed.name, claimed.computer, claimed.account) == ("builder-1", "Macs-Laptop", "admin")
    monkeypatch.setenv(presence.COMPUTER_ENV, "Zerzar")
    capsys.readouterr()
    join(config, dry_run=False)
    assert "Joining ana-engine-lead as builder-2." in capsys.readouterr().out


def test_open_refuses_a_name_live_on_another_computer(home, config, github, monkeypatch):
    github.add(lead(folders=["apps/api/"]))
    github.add(presence.Status("builder-2", "helper", person="ana", lead="ana-web-lead", computer="Zerzar",
                               at=time.time()))
    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    args = argparse.Namespace(name="builder-2", person="ana", account=None, on=None, here=True, dry_run=True)
    with pytest.raises(cli.ColonyError, match="builder-2 did not open: it is live on Zerzar for ana-web-lead, whose name "
                                              "it is: `colony open builder-1 --person ana` opens a free name now"):
        cli.open_builder(config, args)


def test_a_helper_refuses_a_card_outside_its_leads_folders(home, config, github, monkeypatch):
    from colony import board

    presence.write_registry({"ana-engine-lead": {"person": "ana", "folders": ["apps/api/"]}})
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    taken = []
    monkeypatch.setattr(board, "set_fields", lambda config, card, pairs: taken.append((card, pairs)))
    with pytest.raises(cli.ColonyError, match="touches apps/web/, outside ana-engine-lead's folders"):
        cli.take(config, argparse.Namespace(card=12))
    assert taken == []
    presence.write_registry({"ana-engine-lead": {"person": "ana", "folders": ["apps/"]}})
    assert cli.take(config, argparse.Namespace(card=12)) == 0
    assert taken == [(12, [("Status", "In progress"), ("Helper", "builder-1")])]


def test_take_prints_the_worktree_command_under_the_worktrees_folder(home, config, github, monkeypatch, capsys):
    from colony import board

    presence.write_registry({"ana-engine-lead": {"person": "ana", "folders": ["apps/"]}})
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    monkeypatch.setattr(board, "set_fields", lambda config, card, pairs: None)
    assert cli.take(config, argparse.Namespace(card=12)) == 0
    folder = (Path(config["project"]["worktrees"]) / f"{config['project']['name']}-builder-1-12").as_posix()
    base = config["project"]["base"]
    assert f"git fetch origin && git worktree add {folder} -b builder-1/12 origin/{base}" in capsys.readouterr().out
    assert "\\" not in folder


def test_a_helper_of_the_rest_refuses_a_card_in_another_leads_folders(home, config, github, monkeypatch):
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    with pytest.raises(cli.ColonyError, match="touches apps/web/, which ana-web-lead holds"):
        cli.take(config, argparse.Namespace(card=12))


def test_a_helper_takes_only_its_own_leads_lines(home, monkeypatch):
    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    me = wait.builder_session({"project": {}}, "builder-1")
    assert me.leads == frozenset({"ana-engine-lead"})
    assert wait.taken("for builder-1: start: #4 (from ana-engine-lead)", me, "4")
    assert not wait.taken("for builder-1: start: #4 (from ana-web-lead)", me, "4")


def whoami(config, *flags):
    parser = argparse.ArgumentParser()
    presence.add_commands(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["whoami", *flags])
    return args.run(config, args)


def test_whoami_names_a_helpers_session_lead_person_and_stream(home, config, monkeypatch, capsys):
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    assert whoami(config) == 0
    assert capsys.readouterr().out == ("session: builder-2\nkind: helper\nlead: ana-engine-lead\nperson: ana\n"
                                       "stream: engine\n")
    assert whoami(config, "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"session": "builder-2", "kind": "helper", "lead": "ana-engine-lead",
                                                   "person": "ana", "stream": "engine"}


def test_whoami_for_a_lead_from_before_lead_names_has_no_stream(home, config, monkeypatch, capsys):
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    assert whoami(config, "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"session": "lead", "kind": "lead", "lead": "ana-lead",
                                                   "person": "ana", "stream": ""}
    monkeypatch.delenv(cli.SESSION_ENV)
    with pytest.raises(cli.ColonyError, match="COLONY_SESSION is not set"):
        whoami(config)


# Presence: one status comment per session, edited in place


def test_a_status_comment_round_trips_and_addresses_no_one():
    status = lead(folders=["apps/api/"])
    text = presence.body(status)
    assert presence.parse(text, 7).folders == ["apps/api/"] and presence.parse(text, 7).comment == 7
    assert not wait.taken(text, wait.lead_session({"project": {"name": "demo"}}, "ana-web-lead"), "5")


def test_keep_edits_the_one_comment_in_place_when_it_changes_and_at_least_every_ten_minutes(home, config, github):
    state: dict = {}
    status = lead(name="ana-main-lead")
    every = presence.STATUS_EVERY + presence.spread(status)  # each name its own moment, so sessions don't write as one
    assert 0 <= presence.spread(status) < presence.STATUS_SPREAD
    assert presence.spread(status) != presence.spread(lead(name="ana-web-lead"))
    assert presence.keep(config, status, state, now=1000.0)
    assert not presence.keep(config, status, state, now=1000.0 + every - 1)
    assert not presence.keep(config, replace(status, at=2000.0), state, now=1000.0 + every)  # nothing new but the time
    changed = replace(status, folders=["apps/api/"])
    assert presence.keep(config, changed, state, now=1000.0 + every)
    assert not presence.keep(config, changed, state, now=1000.0 + every + presence.STATUS_KEEPALIVE - 1)
    assert presence.keep(config, changed, state, now=1000.0 + every + presence.STATUS_KEEPALIVE)  # still live
    assert presence.STATUS_KEEPALIVE + presence.STATUS_SPREAD < presence.STATUS_STALE
    assert len(github.comments) == 1 and any(call[:3] == ("api", "-X", "PATCH") for call in github.calls)
    fresh: dict = {}  # a new session of the same name finds the old comment instead of adding one
    presence.keep(config, status, fresh, now=5000.0)
    assert len(github.comments) == 1 and fresh["status_id"] == state["status_id"]


def test_a_post_holding_brackets_never_breaks_the_status_read(home, config, github):
    github.add(lead(name="sam-main-lead", person="sam"))
    github.comments.append({"id": 900, "body": "[Sam's Claude] [merged] sam/x → dev 1a2b3c4, fast check passed"})
    assert [status.name for status in presence.read(config)] == ["sam-main-lead"]


def test_a_status_is_posted_fresh_when_the_old_comments_cant_be_read(home, config, github):
    github.unreadable = "gh api failed: HTTP 502"
    state: dict = {}
    assert presence.keep(config, lead(name="ana-main-lead"), state, now=1000.0)
    assert len(github.comments) == 1 and state["status_id"] == github.comments[0]["id"]


def test_who_says_unknown_instead_of_none_when_github_was_not_read(home, config, github, capsys):
    github.unreadable = "gh api failed: HTTP 502"
    assert cli.main(["who"]) == 0
    out, err = capsys.readouterr()
    assert "Helpers: unknown, because GitHub was not read." in out and "none alive" not in out
    assert "GitHub was not read" in err


def test_the_status_keeper_warns_once_per_error_not_at_every_poll(home, config, github, capsys):
    github.down = "gh api failed: check your internet connection or https://githubstatus.com"
    run = presence.keeper(config, argparse.Namespace(person=None), "ana-main-lead", "lead")
    run(), run(), run()
    assert capsys.readouterr().err.count("the status comment was not kept") == 1
    github.down = "gh api failed: HTTP 401"
    run()
    assert "HTTP 401" in capsys.readouterr().err


REAL_WHERE = presence.where  # before the github fixture stands in for it


def test_a_note_the_wait_cannot_write_never_skips_the_status(home, config, github, monkeypatch, capsys):
    """Bench run 2026-12-02-6: on Windows, two waits replacing lead-coordination-checked.json at once got WinError 5,
    and the status edit that wrote it was skipped, so the host vanished from the other computers."""
    monkeypatch.setattr(presence, "where", REAL_WHERE)
    project, repo = config["project"]["name"], config["project"]["repo"]
    wait.remember_issue(wait.state_path(project, f"{cli.LEAD}-coordination"), repo, 5)
    real = os.replace

    def refused(src, dst):
        if str(dst).endswith("coordination-checked.json"):
            raise PermissionError(13, "Access is denied")  # WinError 5, as Windows gives it
        return real(src, dst)

    monkeypatch.setattr(os, "replace", refused)
    monkeypatch.setattr(wait.time, "sleep", lambda seconds: None)
    run = presence.keeper(config, argparse.Namespace(person=None), "ana-main-lead", "lead")
    run()
    err = capsys.readouterr().err
    assert "the status comment was not kept" not in err
    assert err.count("lead-coordination-checked.json was not written") == 1
    assert [s.name for s in presence.read(config)] == ["ana-main-lead"]
    assert not list(wait.state_folder(project).glob(".lead-coordination-checked.json.*"))


def test_who_lists_every_live_lead_and_helper_across_computers(home, config, github, capsys):
    github.add(lead(folders=["apps/api/"], person="sam", name="sam-engine-lead", computer="Sam-PC"))
    github.add(presence.Status("builder-2", "helper", person="sam", lead="sam-engine-lead", computer="Sam-PC",
                               account="work", room=["work: 5h 10%"], at=time.time()))
    wait.beat("demo", "ana-lead", "admin", "")  # a lead from before names, on this computer
    assert cli.main(["who"]) == 0
    out = capsys.readouterr().out
    assert "- sam-engine-lead: sam on Sam-PC, account admin" in out and "Folders: apps/api/." in out
    assert "- builder-2 (helper of sam-engine-lead): sam on Sam-PC, account work" in out
    assert "Room: work: 5h 10%." in out
    assert "- ana-lead: ana on " in out


def test_who_warns_of_two_live_helpers_with_one_name(home, config, github, capsys, monkeypatch):
    """A status comment holds one session per name: the Mac's builder-2 shows its status, and Zerzar's builder-2 shows
    in Zerzar's host status alone."""
    now = time.time()
    alive = [presence.Status("builder-2", "helper", person="ana", lead="ana-engine-lead", computer="Ana-Mac", at=now),
             presence.Status("host-zerzar", "host", person="ana", computer="Zerzar", at=now,
                             host={"helpers": ["builder-2", "builder-3"], "max_helpers": 8})]
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    assert cli.main(["who"]) == 0
    out = capsys.readouterr().out
    assert "Warning: two live helpers are named builder-2, on Ana-Mac and Zerzar. Lines and stops for builder-2 need " \
           "--on <computer>; keep one and stop the other with `colony stop builder-2 --on <computer>`." in out
    assert "builder-3" not in out.split("Warning:")[1]  # one live builder-3: no warning


def test_who_names_a_helper_with_no_card_whose_lead_is_gone_as_one_to_stop(home, config, capsys, monkeypatch):
    # Puffin-Calendar/puffin-calendar#4159: puffin-builder-8 held one of Macs-Laptop's helper slots for two days after
    # its lead's group was done, and nothing said to stop it.
    now = time.time()
    elsewhere = f"{presence.computer()}-other"  # never this computer, so it reads the same on any computer
    helper = lambda name, lead_, **watch_: presence.Status(name, "helper", person="ana", lead=lead_,  # noqa: E731
                                                           computer=elsewhere, at=now, watch=watch_)
    alive = [lead("ana-live-lead", computer=presence.computer()),
             helper("puffin-builder-8", "ana-done-lead", intent="waiting", why="next start line", since=now - 2 * 86400),
             helper("builder-4", "ana-done-lead", started=now - 3 * 3600),  # no intent set, open three hours
             helper("builder-5", "ana-done-lead", intent="waiting", since=now - 20 * 60),  # not long enough yet
             helper("builder-6", "ana-done-lead", intent="working", since=now - 5 * 3600),  # on a card
             helper("builder-7", "ana-live-lead", intent="waiting", since=now - 5 * 3600)]  # its lead is live
    monkeypatch.setattr(presence, "everyone", lambda config, now=None: (alive, [], ""))
    assert cli.main(["who"]) == 0
    out = capsys.readouterr().out
    assert "To stop, holding a slot for a lead that is gone (2):\n" \
           f"- builder-4 on {elsewhere} has held a helper slot with no card for 3 h, and its lead ana-done-lead " \
           f"is gone: `colony stop builder-4 --on {elsewhere}` frees it\n" \
           f"- puffin-builder-8 on {elsewhere} has held a helper slot with no card for 48 h, and its lead " \
           f"ana-done-lead is gone: `colony stop puffin-builder-8 --on {elsewhere}` frees it" in out
    assert not any(f"- builder-{n} on" in out for n in (5, 6, 7))
    alive[1].computer = presence.computer()  # a helper on this computer needs no --on
    monkeypatch.setitem(config, "watch", {"stray_minutes": 10})
    lines = presence.strays(config, alive, now)
    assert "`colony stop puffin-builder-8` frees it" in lines[-1] and any("builder-5" in line for line in lines)


def test_who_and_status_print_the_live_commit_outside_hack_mode_too(home, config, github, capsys):
    # Work merges through pull requests here, and the person asks "is it live?" all the same.
    assert cli.main(["who"]) == 0
    assert "Live:" not in capsys.readouterr().out  # no deploy known, as for a library: no line
    github.deployments = [{"id": 1, "sha": "a" * 40, "environment": "Production",
                           "status": {"state": "success", "created_at": "2026-11-10T10:00:00Z",
                                      "environment_url": "https://demo.example"}}]
    assert cli.main(["who"]) == 0
    assert "Live: aaaaaaa on https://demo.example, since 2026-11-10T10:00:00Z" in capsys.readouterr().out
    cli.main(["status"])
    assert "Live: aaaaaaa on https://demo.example" in capsys.readouterr().out


def test_who_lists_this_leads_open_needs_in_every_mode(home, config, github, capsys):
    from colony import share

    wait.write_json(share.needs_path(cli.load_config()), {"next": 2, "open": [
        {"n": 1, "to": "@ben", "what": "the export API", "at": time.time() - 600}]})
    assert cli.main(["who"]) == 0
    assert "Open needs: 1, the oldest 10 min: `colony need` lists them." in capsys.readouterr().out


def test_status_names_each_lead_on_this_computer_with_account_and_heartbeat_age(home, config, capsys):
    assert cli.main(["status"]) == 1
    assert "lead: none running on this computer (no heartbeat)" in capsys.readouterr().out
    wait.beat("demo", "ana-engine-lead", "admin", "t", now=time.time() - 30, named=True)
    wait.beat("demo", "ana-lead", "main", "", now=time.time() - 3 * 3600)
    cli.main(["status"])
    out = capsys.readouterr().out
    assert "lead: ana-engine-lead on account admin, heartbeat 30 s ago" in out
    assert "lead: none running as ana-lead on this computer (its heartbeat is 3 h old)" in out


# The heartbeat is the lock on one lead's name


def heartbeat(home: Path, name="lead") -> dict:
    return json.loads((home / ".colony" / "demo" / f"{name}.heartbeat").read_text())


def test_two_sessions_never_hold_the_same_lead_while_its_heartbeat_is_fresh(home):
    first = wait.beat("demo", "ana-lead", "main", "aaaaaaaaaaaa")
    with pytest.raises(wait.LeadTaken, match="ana-lead on account main holds the lead"):
        wait.beat("demo", "ana-lead", "admin", "bbbbbbbbbbbb")
    again = wait.beat("demo", "ana-lead", "main", "aaaaaaaaaaaa", now=first["at"] + 15)
    assert again["at"] == first["at"] + 15 and heartbeat(home)["token"] == "aaaaaaaaaaaa"


def test_named_leads_keep_their_own_heartbeats_side_by_side(home):
    wait.beat("demo", "ana-engine-lead", "main", "aaaaaaaaaaaa", named=True)
    wait.beat("demo", "ana-web-lead", "admin", "bbbbbbbbbbbb", named=True)
    assert heartbeat(home, "ana-engine-lead")["token"] == "aaaaaaaaaaaa"
    assert heartbeat(home, "ana-web-lead")["token"] == "bbbbbbbbbbbb"


def test_a_heartbeat_at_two_minutes_is_stale_and_can_be_taken(home):
    wait.beat("demo", "ana-lead", "main", "aaaaaaaaaaaa", now=1000.0)
    with pytest.raises(wait.LeadTaken):
        wait.beat("demo", "ana-lead", "admin", "bbbbbbbbbbbb", now=1000.0 + wait.HEARTBEAT_FRESH - 1)
    wait.beat("demo", "ana-lead", "admin", "bbbbbbbbbbbb", now=1000.0 + wait.HEARTBEAT_FRESH)
    assert heartbeat(home)["token"] == "bbbbbbbbbbbb"


def _claim(home: str, token: str, start, results) -> None:
    """One process's claim of the lead, after the start signal, for the race test."""
    import os
    os.environ["HOME"] = home
    start.wait()
    try:
        wait.beat("demo", "ana-lead", "main", token)
        results.put(token)
    except wait.LeadTaken:
        results.put(None)


def test_of_many_sessions_claiming_at_once_exactly_one_holds_the_lead(home):
    context = multiprocessing.get_context("spawn")
    start, results = context.Event(), context.Queue()
    workers = [context.Process(target=_claim, args=(str(home), f"{n:012}", start, results)) for n in range(6)]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(30)
    won = [token for token in (results.get(timeout=5) for _ in workers) if token]
    assert len(won) == 1 and heartbeat(home)["token"] == won[0]


def test_a_lead_from_before_names_keeps_its_wait_and_heartbeat(home, monkeypatch):
    """The live lead runs with COLONY_SESSION=lead and no COLONY_LEAD: nothing about it changes."""
    calls = []
    monkeypatch.setattr(wait, "wait", lambda *args, **kwargs: calls.append((args, kwargs)) or 0)
    monkeypatch.setattr(wait.shutil, "which", lambda name: "/bin/gh")
    monkeypatch.setattr(wait, "coordination_issue", lambda repo, project: 5)
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    config = {"project": {"repo": "acme/demo", "name": "demo"}, "features": {"board": False}}
    assert wait.run(config, argparse.Namespace(person=None, waiting_on=None)) == 0
    assert heartbeat(home)["session"] == "ana-lead" and calls[0][0][-1] is None  # no status comment
    assert wait.lead_session(config, "ana-lead").names == frozenset({"lead", "ana-lead"})
    wait.beat("demo", "ana-lead", "other", "theirs000000", now=time.time() + wait.HEARTBEAT_FRESH)
    with pytest.raises(wait.LeadTaken):
        wait.run(config, argparse.Namespace(person=None, waiting_on=None))


def test_the_wait_loop_beats_and_keeps_the_status_at_each_poll(home, monkeypatch):
    beats, statuses = [], []
    monkeypatch.setattr(wait, "poll", lambda repo, state, me, *_: state["pending"].append(["for lead: hi", True]))
    me = wait.Session(name=cli.LEAD, names=frozenset({cli.LEAD}))
    assert wait.wait("acme/demo", "demo", me, heartbeat=lambda: beats.append(1),
                     status=lambda: statuses.append(1)) == 0
    assert beats == [1] and statuses == [1]


def test_a_lead_keeps_its_heartbeat_while_a_poll_waits_on_github(home, monkeypatch):
    """#552: a poll waiting out a GitHub rate limit outlasted HEARTBEAT_FRESH, and the loop beats only between
    polls, so a live lead read as `no lead alive`. The heartbeat now runs on its own while the poll waits."""
    beats = []

    def slow_poll(repo, state, me, *_):
        time.sleep(0.5)  # stands in for gh_gate's sleep on a rate limit
        state["pending"].append(["for lead: hi", True])
    monkeypatch.setattr(wait, "BEAT_EVERY", 0.05, raising=False)
    monkeypatch.setattr(wait, "poll", slow_poll)
    me = wait.Session(name=cli.LEAD, names=frozenset({cli.LEAD}))
    assert wait.wait("acme/demo", "demo", me, heartbeat=lambda: beats.append(1)) == 0
    assert len(beats) >= 4


def test_a_lead_taken_between_polls_ends_the_wait_at_its_next_beat(home):
    calls = []

    def taken():
        calls.append(1)
        raise wait.LeadTaken("ana-lead holds the lead")
    pacer = wait.Pacer(taken, every=0.01)
    pacer.thread.join(5)
    with pytest.raises(wait.LeadTaken):
        pacer()
    assert calls == [1]  # the loop's beat raises what the thread met, and writes nothing more


def test_a_heartbeat_that_fails_to_write_never_stops_the_wait(home, monkeypatch, capsys):
    def broken():
        raise OSError("disk full")
    monkeypatch.setattr(wait, "poll", lambda repo, state, me, *_: state["pending"].append(["for lead: hi", True]))
    me = wait.Session(name=cli.LEAD, names=frozenset({cli.LEAD}))
    assert wait.wait("acme/demo", "demo", me, heartbeat=broken) == 0
    assert "the heartbeat was not written: disk full" in capsys.readouterr().err


# Accounts: each person's order, 5-hour and weekly use with their resets, and the last resort


def usage(home: Path, folder: str, five=None, week=None, week_resets_in=timedelta(days=3),
          five_resets_in=timedelta(hours=2)) -> str:
    path = home / folder
    path.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resets_at": (now + five_resets_in).isoformat()}
    if week is not None:
        windows["seven_day"] = {"utilization": week, "resets_at": (now + week_resets_in).isoformat()}
    if windows:
        (path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {"utilization": windows}}))
    return str(path)


def accounts(home, *specs, last=()):
    """Ana's shape: [people.ana] accounts in order, and last_resort."""
    found = {name: {"config_dir": usage(home, name, **kw), "person": "ana"} for name, kw in [*specs, *last]}
    order = [name for name, _ in specs]
    return {"project": {}, "accounts": found,
            "people": {"ana": {"accounts": order, "last_resort": [name for name, _ in last]}}}


def test_use_it_or_lose_it_the_most_weekly_room_an_hour_until_the_reset_comes_first(home):
    config = accounts(home, ("team", {"five": 5, "week": 10, "week_resets_in": timedelta(days=5)}),
                      ("admin", {"five": 40, "week": 70, "week_resets_in": timedelta(hours=20)}),
                      ("ana", {"five": 0, "week": 0, "week_resets_in": timedelta(days=6)}))
    name, _, why = cli.pick(config, "ana")
    assert name == "admin" and why == ("admin: weekly resets in 19 h, 30% left, 1.5% an hour to use until then; 5h 40% "
                                       "used, resets in 1 h")


def test_a_tie_on_the_weekly_reset_goes_to_the_most_five_hour_room(home):
    same = timedelta(days=2)
    config = accounts(home, ("team", {"five": 60, "week": 10, "week_resets_in": same}),
                      ("admin", {"five": 20, "week": 10, "week_resets_in": same}))
    assert cli.pick(config, "ana")[0] == "admin"


def test_out_of_five_hour_room_or_near_it_with_a_far_reset_is_skipped(home):
    config = accounts(home, ("team", {"five": 97, "week": 10, "week_resets_in": timedelta(hours=1)}),
                      ("admin", {"five": 85, "week": 10, "week_resets_in": timedelta(hours=2),
                                 "five_resets_in": timedelta(hours=3)}),
                      ("ana", {"five": 50, "week": 10}))
    assert cli.pick(config, "ana")[0] == "ana"
    near_reset = accounts(home, ("admin", {"five": 85, "week": 10, "five_resets_in": timedelta(minutes=20)}),
                          ("ana", {"five": 10, "week": 10, "week_resets_in": timedelta(days=6)}))
    assert cli.pick(near_reset, "ana")[0] == "admin"  # near its limit, but the reset is minutes off


def test_a_full_week_is_skipped(home):
    config = accounts(home, ("team", {"five": 0, "week": 97, "week_resets_in": timedelta(hours=1)}),
                      ("admin", {"five": 0, "week": 50}))
    assert cli.pick(config, "ana")[0] == "admin"


def test_an_account_with_no_reading_ranks_after_known_room_in_the_persons_order(home):
    config = accounts(home, ("team", {}), ("admin", {"five": 60, "week": 50}))
    assert cli.pick(config, "ana")[0] == "admin"
    config = accounts(home, ("team", {}), ("admin", {"five": 99}))
    name, _, why = cli.pick(config, "ana")
    assert name == "team" and "no saved reading" in why


def test_the_last_resort_is_used_only_when_no_other_account_has_room(home):
    config = accounts(home, ("team", {"five": 99}), ("admin", {"five": 50, "week": 10}),
                      last=[("engineering", {"five": 0, "week": 0, "week_resets_in": timedelta(hours=1)})])
    assert cli.pick(config, "ana")[0] == "admin"  # engineering resets sooner, but it is the last resort
    config = accounts(home, ("team", {"five": 99}), ("admin", {"week": 99}),
                      last=[("engineering", {"five": 0, "week": 0})])
    name, _, why = cli.pick(config, "ana")
    assert name == "engineering" and why.endswith("(last resort)")


def test_every_account_out_of_room_names_the_first_and_says_why(home):
    config = accounts(home, ("team", {"five": 99}), ("admin", {"five": 98}))
    name, _, why = cli.pick(config, "ana")
    assert name == "team" and why.startswith("every account is out of room, so team, the first")


def test_a_session_prints_why_its_account_was_picked(home, config, capsys):
    usage(home, ".claude-work", five=10, week=40, week_resets_in=timedelta(hours=30))
    cli.lead(config, argparse.Namespace(person="ana", here=True, dry_run=True, account=None))
    assert "why: admin: weekly resets in 29 h, 60% left, 2.0% an hour to use until then; 5h 10% used" in \
        capsys.readouterr().out


def test_the_person_comes_from_the_gh_login_through_people(home, monkeypatch):
    config = {"accounts": {"a": {"config_dir": "x", "person": "ana"}, "b": {"config_dir": "y", "person": "sam"}},
              "people": {"ana": {"login": "ana-gh"}}}
    monkeypatch.setattr(cli, "git_user", lambda: set())
    monkeypatch.setattr(cli, "gh_login", lambda: "ana-gh")
    assert cli.default_person(config) == "ana"


def test_the_room_text_names_both_windows_and_their_resets(home):
    folder = usage(home, "admin", five=40, week=63)
    text = cli.room_text("admin", folder)
    assert text.startswith("admin: 5h 40% (resets ") and ", week 63% (resets " in text and text.endswith(" UTC)")
    assert cli.room_text("x", usage(home, "x")) == "x: no reading"


# The setup skill


def test_skill_install_copies_the_setup_skill_into_a_settings_folder(home, capsys):
    folder = home / ".claude-work"
    folder.mkdir()
    assert cli.main(["skill-install", "--config-dir", str(folder)]) == 0
    copied = folder / "skills" / "colony-setup" / "SKILL.md"
    assert copied.read_text() == (PACKAGE / "skills" / "colony-setup" / "SKILL.md").read_text()


# Opening helpers: ask every time, with the last answer as the default; colony view


def helpers(config, count=2, **flags):
    args = argparse.Namespace(count=count, open=False, paste=False, person="ana", account=None, dry_run=True)
    vars(args).update(flags)
    return cli.helpers(config, args)


def test_the_lead_asks_open_or_paste_every_time_with_the_last_answer_as_the_default(home, config, github, capsys,
                                                                                   monkeypatch):
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    helpers(config)
    out = capsys.readouterr().out
    assert '"I need 2 helpers. Open them myself on main, or you paste?" [Open them] [I\'ll paste]' in out
    helpers(config, paste=True, dry_run=False)
    out = capsys.readouterr().out
    assert out.count("  colony join ana-main-lead\n") == 2
    assert "helpers_answer" in (config_path := cli.local_path()).read_text() and config_path.exists()
    assert "local.toml" in (cli.local_path().parent / ".gitignore").read_text()
    helpers(config)  # asked again, now with the last answer first
    assert "[I'll paste] [Open them]" in capsys.readouterr().out


def test_open_them_opens_each_helper_for_this_lead_under_free_names(home, config, github, capsys, monkeypatch):
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    monkeypatch.setattr(cli, "cmux_usable", lambda: False)
    helpers(config, open=True)
    out = capsys.readouterr().out
    assert "demo-builder-1" in out and "demo-builder-2" in out
    assert "paste this into any cmux terminal: colony view" in out
    assert not cli.local_path().exists()  # a dry run keeps the last answer as it was


def test_colony_view_builds_one_cmux_command_per_running_session(home, config, capsys, monkeypatch):
    (home / ".claude-work").mkdir()
    (home / ".claude").mkdir()
    listed = {str(home / ".claude-work"): [{"id": "aa11", "name": "demo-lead", "cwd": "/r"},
                                             {"id": "bb22", "name": "demo-builder-1", "cwd": "/r"},
                                             {"id": "cc33", "name": "other-project-lead", "cwd": "/x"}],
              str(home / ".claude"): [{"id": "dd44", "name": "demo-builder-2", "cwd": "/r"}]}

    def run(argv, **kwargs):
        folder = kwargs["env"].get("CLAUDE_CONFIG_DIR", str(home / ".claude"))
        return subprocess.CompletedProcess(argv, 0, json.dumps(listed[folder]), "")
    monkeypatch.setattr(cli.subprocess, "run", run)
    commands = cli.view_commands(config)
    assert [c[3] for c in commands] == ["demo-builder-2", "demo-lead", "demo-builder-1"] or \
        sorted(c[3] for c in commands) == ["demo-builder-1", "demo-builder-2", "demo-lead"]
    assert len(commands) == 3  # one per running Colony session, none for another project
    admin = next(c for c in commands if c[3] == "demo-lead")
    assert admin[-1] == shlex.join(["env", f"CLAUDE_CONFIG_DIR={home / '.claude-work'}", "claude", "attach", "aa11"])
    default = next(c for c in commands if c[3] == "demo-builder-2")
    assert default[-1] == "claude attach dd44"  # the default folder stays unset, or the login is lost


def test_blocked_sessions_are_the_colony_sessions_claude_agents_lists_as_blocked(home, config, monkeypatch):
    (home / ".claude").mkdir()
    listed = [{"id": "aa11", "name": "demo-builder-1", "state": "blocked"},
              {"id": "bb22", "name": "demo-builder-2", "state": "working"},
              {"id": "cc33", "name": "other-builder-3", "state": "blocked"}]
    monkeypatch.setattr(cli.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, json.dumps(listed), ""))
    blocked = cli.blocked_sessions(config)
    assert list(blocked) == ["builder-1"] and blocked["builder-1"]["id"] == "aa11"
    assert cli.attach_text(blocked["builder-1"]) == "claude attach aa11"
    assert cli.attach_text({"id": "aa11", "config_dir": str(home / ".claude-work")}) == \
        f"CLAUDE_CONFIG_DIR={home / '.claude-work'} claude attach aa11"


# A background helper never waits unseen on the .mcp.json question

SERVERS = ["playwright", "context7"]


@pytest.mark.parametrize("root, key, windows", [
    ("C:\\Users\\ana\\repo", "C:/Users/ana/repo", True),  # Claude Code writes both forms on Windows
    ("C:\\Users\\ana\\repo", "c:\\users\\ana\\repo\\", True),
    ("/Users/ana/repo", "/Users/ana/repo/", False),  # macOS
    ("/home/ana/repo", "/home/ana/repo", False),  # Linux
])
def test_the_repos_own_project_entry_answers_its_mcp_servers_on_every_system(home, monkeypatch, root, key, windows):
    folder = home / ".claude-work"
    folder.mkdir()
    monkeypatch.setattr(cli, "mcp_servers", lambda path: SERVERS)
    state = folder / ".claude.json"
    state.write_text(json.dumps({"projects": {
        key + "-other": {"enableAllProjectMcpServers": True},  # another repo's answer counts for nothing here
        key: {"enabledMcpjsonServers": [], "disabledMcpjsonServers": []}}}))
    assert cli.unanswered_mcp(str(folder), root, windows) == SERVERS
    state.write_text(json.dumps({"projects": {key: {"enabledMcpjsonServers": ["playwright"]}}}))
    assert cli.unanswered_mcp(str(folder), root, windows) == ["context7"]
    state.write_text(json.dumps({"projects": {key: {"enabledMcpjsonServers": ["playwright"],
                                                    "disabledMcpjsonServers": ["context7"]}}}))
    assert cli.unanswered_mcp(str(folder), root, windows) == []  # a no is an answer too: no prompt waits
    state.write_text(json.dumps({"projects": {key: {"enableAllProjectMcpServers": True}}}))
    assert cli.unanswered_mcp(str(folder), root, windows) == []


def test_a_posix_path_keeps_its_case_and_a_windows_one_does_not():
    assert cli.portable.same_path("C:\\Users\\Ana\\Repo", "c:/users/ana/repo/", windows=True)
    assert not cli.portable.same_path("/home/Ana/repo", "/home/ana/repo", windows=False)
    assert not cli.portable.same_path("/home/ana/repo", "/home/ana/repo2", windows=False)


def test_the_repos_settings_files_answer_its_mcp_servers_and_no_mcp_json_asks_nothing(home, host):
    folder = str(home / ".claude-work")
    assert cli.unanswered_mcp(folder, str(host)) == []  # no .mcp.json: Claude Code asks nothing
    (host / ".mcp.json").write_text(json.dumps({"mcpServers": {name: {} for name in SERVERS}}))
    assert cli.unanswered_mcp(folder, str(host)) == SERVERS
    (host / ".claude").mkdir()
    (host / ".claude" / "settings.local.json").write_text(json.dumps({"enabledMcpjsonServers": ["playwright"]}))
    assert cli.unanswered_mcp(folder, str(host)) == ["context7"]
    (host / ".claude" / "settings.json").write_text(json.dumps({"enableAllProjectMcpServers": True}))
    assert cli.unanswered_mcp(folder, str(host)) == []


def test_open_them_stops_before_a_background_helper_would_wait_on_the_mcp_question(home, config, github, capsys,
                                                                                    monkeypatch):
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    monkeypatch.setattr(cli, "cmux_usable", lambda: False)
    host = cli.repo_root()
    (host / ".mcp.json").write_text(json.dumps({"mcpServers": {name: {} for name in SERVERS}}))
    helpers(config, open=True)  # the dry run says it would stop, and opens nothing
    assert "would stop: a background session would wait unseen on Claude Code's one-time question" in \
        capsys.readouterr().out
    ran, real_run = [], subprocess.run
    monkeypatch.setattr(cli.subprocess, "run", lambda argv, **kwargs: ran.append(argv) or real_run(argv, **kwargs))
    with pytest.raises(cli.ColonyError) as stopped:
        helpers(config, open=True, dry_run=False)
    text = str(stopped.value)
    assert "(playwright, context7)" in text and f"in {host}" in text and "Colony changes no setting" in text
    assert not any("--bg" in argv for argv in ran)  # no helper opened
    assert not (host / ".claude").exists()  # and no setting written
    (host / ".claude").mkdir()
    (host / ".claude" / "settings.local.json").write_text(json.dumps({"enabledMcpjsonServers": SERVERS}))
    helpers(config, open=True)
    assert "would stop" not in capsys.readouterr().out


# A helper whose account never trusted the repo would wait on Claude Code's trust question, which Colony answers for
# the repo's own folders and otherwise names for the person

def trust(folder: str, *paths: str) -> None:
    """Write the account's state file as Claude Code does once the person trusts each of `paths`."""
    state = cli.usage_file(folder)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"projects": {path: {"hasTrustDialogAccepted": True} for path in paths}}))


def test_an_account_trusts_the_repo_by_its_own_entry_or_a_folder_above_it(home, host):
    folder = str(home / ".claude-work")
    assert not cli.trusted(folder, str(host))  # no state file yet
    trust(folder, f"{host}-other", str(host / "apps"))  # another repo, and a folder inside this one
    assert not cli.trusted(folder, str(host))
    cli.usage_file(folder).write_text(json.dumps({"projects": {str(host): {"hasTrustDialogAccepted": False}}}))
    assert not cli.trusted(folder, str(host))
    trust(folder, f"{host}/")
    assert cli.trusted(folder, str(host)) and cli.trusted(folder, str(host / ".worktrees" / "card"))
    trust(folder, str(host.parent))
    assert cli.trusted(folder, str(host))


def test_opening_a_helper_answers_the_trust_question_only_once_the_person_said_it_may(home, config, github, capsys,
                                                                                    monkeypatch):
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    monkeypatch.setattr(cli, "cmux_usable", lambda: False)
    host = cli.repo_root()
    helpers(config, count=1, open=True)  # off until the person's own `colony trust on`
    out = capsys.readouterr().out
    assert "would wait: demo-builder-1 waits on Claude Code's trust question" in out and "would answer" not in out
    assert "Colony did not answer it, as you have not said it may: run `colony trust on` once and Colony answers it " \
           "for your accounts in this repository's own folders from then on" in out
    assert cli.main(["trust", "on"]) == 0
    said = capsys.readouterr().out
    assert said.startswith("Trust answers: on: wrote ") and "without anyone having seen the question" in said
    helpers(config, count=1, open=True)
    out = capsys.readouterr().out
    assert "would answer: Colony answered Claude Code's trust question \"Yes, I trust this folder\" for " \
           f"{host} on account " in out and "as it is this repository's checkout and you said it may" in out
    assert "would wait" not in out
    folders = [str(home / ".claude"), str(home / ".claude-work")]
    assert not any(cli.usage_file(folder).exists() for folder in folders)  # a dry run writes nothing
    helpers({**config, "pool": {"answer_trust": False}}, count=1, open=True)  # the repo can say no
    out = capsys.readouterr().out
    assert "the person answers \"Yes, I trust this folder\" there once. Colony did not answer it, as this " \
           "repository's colony.toml sets [pool] answer_trust = false" in out and "would answer" not in out
    (host / ".colony" / "team.toml").write_text('[trust]\nanswer = "off"\n', newline="")
    helpers(config, count=1, open=True)
    out = capsys.readouterr().out
    assert "Colony did not answer it, as this repository's team profile sets trust.answer = off" in out
    (host / ".colony" / "team.toml").unlink()
    for folder in folders:
        trust(folder, str(host))
    helpers(config, count=1, open=True)
    assert "would wait" not in (out := capsys.readouterr().out) and "would answer" not in out


def test_a_helper_opened_in_the_background_starts_trusted_and_the_line_says_why(home, config, github, capsys,
                                                                               monkeypatch):
    github.add(lead(folders=["apps/api/"]))
    monkeypatch.setattr(cli, "cmux_usable", lambda: False)
    monkeypatch.setattr("colony.capacity.memory_floor", lambda config: "")
    monkeypatch.setattr(cli, "join_missing", lambda config, args: [])
    (home / "bin").mkdir()
    (home / "bin" / "claude").write_text("#!/bin/sh\nexit 0\n")
    (home / "bin" / "claude").chmod(0o755)
    host = cli.repo_root()
    assert cli.main(["trust", "on"]) == 0  # the person's own yes, in their personal profile
    state = cli.usage_file(str(home / ".claude-work"))
    state.parent.mkdir()
    shape = {"numStartups": 3, "projects": {"/elsewhere": {"hasTrustDialogAccepted": True}}}
    state.write_text(json.dumps(shape, indent=2), newline="")  # Claude Code's own \n, on Windows too
    join(config, dry_run=False, here=False, account="admin")
    out = capsys.readouterr().out
    assert f"Colony answered Claude Code's trust question \"Yes, I trust this folder\" for {host} on account " \
           "admin, as it is this repository's checkout and you said it may" in out and "Tell the lead" not in out
    projects = json.loads(state.read_text())["projects"]
    key = project_key(str(host))  # C:/Users/... on Windows, as Claude Code writes it
    assert list(projects) == ["/elsewhere", key] and projects[key]["hasTrustDialogAccepted"] is True
    state.write_text("{broken")  # a file Colony can't write back exactly falls back to the person's answer
    join(config, dry_run=False, here=False, account="admin")
    out = capsys.readouterr().out
    assert "Tell the lead: " in out and "Colony did not answer it, as the account's Claude Code state file could " \
           "not be changed safely" in out and state.read_text() == "{broken"
    said_no = json.dumps({"projects": {key: {"hasTrustDialogAccepted": False}}}, indent=2)
    state.write_text(said_no, newline="")  # false may be the person's no: it stays
    join(config, dry_run=False, here=False, account="admin")
    out = capsys.readouterr().out
    assert "Tell the lead: " in out and f"already says hasTrustDialogAccepted false for {host}, which can be the " \
           "person's no, so Colony does not change it" in out and state.read_text() == said_no


# A pasted image goes on the card's branch


def test_a_pasted_image_lands_on_the_cards_branch_for_every_helper(home, host, config, monkeypatch, capsys):
    remote = home / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(remote)], check=True)
    for step in (["remote", "add", "origin", str(remote)], ["commit", "-q", "--allow-empty", "-m", "start"],
                 ["push", "-q", "origin", "HEAD:dev"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *step], cwd=host, check=True)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    comments = []
    monkeypatch.setattr(wait, "gh", lambda *args: comments.append(args) or "")
    picture = home / "Screenshot 1.png"
    picture.write_bytes(b"\x89PNG fake")
    config["project"]["worktrees"] = str(home / "trees")
    assert cli.image(config, argparse.Namespace(card=12, file=str(picture))) == 0
    shown = subprocess.run(["git", "--git-dir", str(remote), "show", "card/12:.colony/images/12/Screenshot-1.png"],
                           capture_output=True, check=True).stdout
    assert shown == b"\x89PNG fake"
    assert "on the branch `card/12`" in comments[0][-1]
    assert not (host / ".colony" / "images").exists()  # the lead's own checkout is untouched
    assert not (home / "trees" / "demo-image-12").exists()  # the throwaway worktree is gone
    (home / "notes.txt").write_text("notes")
    with pytest.raises(cli.ColonyError, match="is not an image file"):
        cli.image(config, argparse.Namespace(card=12, file=str(home / "notes.txt")))
    # #546: a path that names no file is told so, with where it was read from, not called a file of another kind
    with pytest.raises(cli.ColonyError, match=r"Screenshot 2\.png is not a file, from .*: give its path from there"):
        cli.image(config, argparse.Namespace(card=12, file="Screenshot 2.png"))


def test_a_named_leads_card_line_reaches_its_own_helper(home, sized_card, monkeypatch, capsys):
    posted = []
    monkeypatch.setattr("colony.transport.send", lambda config, to, line, card=None: posted.append(line) or card)
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-engine-lead")
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    config = {"project": {"repo": "acme/demo", "name": "demo"}}
    wait.post(config, argparse.Namespace(card=12, to="builder-1", sentence="start: this card", urgent=False))
    assert posted == ["for builder-1: start: this card (from ana-engine-lead)"]
    monkeypatch.setenv(cli.SESSION_ENV, "builder-1")
    helper = wait.builder_session(config, "builder-1")
    assert wait.taken(posted[0], helper, "12")  # the helper takes it


def test_every_new_session_is_told_to_take_its_role_name_in_the_sidebar(home, config, github, capsys):
    rename = "Rename this session in the app's sidebar to {}, with the app's own rename tool when you have one"
    assert cli.main(["research", "Which queue?", "--dry-run", "--person", "ana"]) == 0
    assert rename.format("researcher") in capsys.readouterr().out.replace("'\"'\"'", "'")  # shlex quotes each '
    github.add(lead(name="ana-main-lead"))
    assert cli.main(["join", "--in-session", "--person", "ana"]) == 0
    assert rename.format("builder-1") in capsys.readouterr().out
    # ana-main-lead holds the rest of the repo, and one lead holds it at a time, so the new lead names its folders.
    assert cli.main(["claim", "web", "apps/web/", "--person", "ana"]) == 0
    assert rename.format("ana-web-lead") in capsys.readouterr().out


def test_inside_a_cmux_workspace_colony_opened_a_claim_and_an_orchestrator_rename_it_and_else_print_the_hint(
        home, config, github, capsys, monkeypatch):
    rename = "Rename this session in the app's sidebar to {}, with the app's own rename tool when you have one"
    renamed, answer, real = [], {"code": 0}, cli.subprocess.run

    def run(argv, *args, **kwargs):
        if argv[0] != "/bin/cmux":
            return real(argv, *args, **kwargs)
        renamed.append(argv[1:])
        return subprocess.CompletedProcess(argv, answer["code"], b"", b"")

    monkeypatch.setattr(cli, "cmux_command", lambda: "/bin/cmux")
    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setenv(cli.CMUX_WORKSPACE_ENV, "workspace:3")
    monkeypatch.setenv(capacity.ACCOUNT_ENV, "one")  # the session Colony opened (cli.session_env)
    assert cli.main(["o"]) == 0
    out = capsys.readouterr().out
    assert "Renamed this cmux workspace to ana-orchestrator." in out and rename.format("ana-orchestrator") not in out
    assert renamed == [["rename-workspace", "--workspace", "workspace:3", "--", "ana-orchestrator"]]
    answer["code"] = 1  # cmux refuses: the hint, as with no cmux
    assert cli.main(["claim", "web", "apps/web/", "--person", "ana"]) == 0
    out = capsys.readouterr().out
    assert rename.format("ana-web-lead") in out and "Renamed this cmux workspace" not in out
    assert renamed[-1] == ["rename-workspace", "--workspace", "workspace:3", "--", "ana-web-lead"]
    monkeypatch.delenv(cli.CMUX_WORKSPACE_ENV)  # outside cmux: no call at all
    calls = len(renamed)
    assert cli.main(["claim", "api", "apps/api/", "--person", "ana"]) == 0
    assert rename.format("ana-api-lead") in capsys.readouterr().out and len(renamed) == calls
    # Trial 2026-12-17: a session Colony never opened, in a workspace of its own, keeps that workspace's name.
    monkeypatch.setenv(cli.CMUX_WORKSPACE_ENV, "workspace:9")
    monkeypatch.delenv(capacity.ACCOUNT_ENV)
    answer["code"] = 0
    assert cli.main(["claim", "docs", "docs/", "--person", "ana"]) == 0
    assert rename.format("ana-docs-lead") in capsys.readouterr().out and len(renamed) == calls


def test_the_account_label_follows_the_person_when_two_people_share_a_settings_folder(home, monkeypatch):
    shared = {"accounts": {"sam": {"config_dir": "~/.claude", "person": "sam"},
                           "ana": {"config_dir": "~/.claude", "person": "ana"}}}
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    assert cli.current_account(shared) == "ana"
    monkeypatch.delenv(cli.PERSON_ENV)
    assert cli.current_account(shared) == "sam"  # no person known: the first, as before


def test_a_lead_a_person_opened_keeps_its_identity_for_its_claude_code_session(home, config, github, capsys,
                                                                                monkeypatch):
    monkeypatch.setenv(cli.CLAUDE_SESSION_ENV, "0f1e2d3c")
    out = hi(capsys)
    assert "this session leads ana-main-lead" in out and "run colony commands as they are" in out
    assert wait.TOKEN_ENV not in out  # no token to copy into every command
    saved = home / ".colony" / "sessions" / "0f1e2d3c.json"
    # Windows keeps no POSIX mode bits (chmod sets only read-only there), so the mode is a POSIX promise
    assert saved.is_file() and (os.name == "nt" or saved.stat().st_mode & 0o777 == 0o600)
    held = json.loads(saved.read_text())
    assert (held[cli.SESSION_ENV], held[wait.LEAD_ENV], held[cli.PERSON_ENV]) == ("lead", "ana-main-lead", "ana")
    # A later command in the same session, with no env before it, is that lead.
    for key in (cli.SESSION_ENV, wait.LEAD_ENV, cli.PERSON_ENV, wait.TOKEN_ENV):
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)
    cli.load_identity()
    assert whoami(config) == 0
    assert "session: lead\nkind: lead\nlead: ana-main-lead\nperson: ana" in capsys.readouterr().out


def test_the_hooks_run_for_a_session_whose_identity_colony_saved():
    from colony import guards
    assert '.colony/sessions/${CLAUDE_CODE_SESSION_ID:-none}.json' in guards.colony_command("unread")
    assert '.colony/sessions/${CLAUDE_CODE_SESSION_ID:-none}.json' in guards.quiet_command("unread")


# Claims by file as well as by folder

def test_a_file_claim_overlaps_only_that_file_and_the_folders_that_hold_it():
    assert presence.overlaps("src/a.ts", "src/a.ts") and presence.overlaps("src/a.ts", "src/")
    assert presence.overlaps("src/", "src/ui/") and presence.overlaps("src/ui/", "src/")
    assert not presence.overlaps("src/a.ts", "src/a.tsx") and not presence.overlaps("src/a.ts", "src/b.ts")
    assert not presence.overlaps("src/", "srcs/")


def test_a_claimed_path_keeps_a_folders_slash_and_a_files_name(host):
    (host / "src").mkdir()
    assert presence.folder("src") == "src/" and presence.folder("./src/app.ts") == "src/app.ts"
    assert presence.folder("lib/") == "lib/"


def test_a_lead_adds_and_releases_files_and_never_takes_another_leads(home, config, github, capsys, monkeypatch):
    def claim(stream, *paths, add=False, release=False):
        return cli.claim(config, argparse.Namespace(stream=stream, folders=list(paths), person="ana", add=add,
                                                    release=release, dry_run=False))
    github.add(lead(name="sam-api-lead", person="sam", folders=["server/auth.ts"], computer="Sam-PC"))
    assert claim("web", "src/app.ts") == 0
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    assert claim("src/b.ts", "src/c.ts", add=True) == 0
    assert presence.claimed("ana-web-lead") == ["src/app.ts", "src/b.ts", "src/c.ts"]
    assert claim("src/b.ts", release=True) == 0
    assert presence.claimed("ana-web-lead") == ["src/app.ts", "src/c.ts"]
    with pytest.raises(cli.ColonyError, match="server/auth.ts overlaps server/auth.ts of sam-api-lead"):
        claim("server/auth.ts", add=True)
    with pytest.raises(cli.ColonyError, match="holds at least one path"):
        claim("src/app.ts", "src/c.ts", release=True)


def test_a_claim_change_tells_the_other_leads_in_startup_mode_and_no_one_in_solo_mode(home, config, github,
                                                                                    monkeypatch):
    # Several people lead in startup mode and read the coordination issue; solo mode has one person.
    from colony import transport

    sent = []
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: sent.append((to, line)) or 5)
    claim = lambda *paths, **kind: cli.claim(config, argparse.Namespace(  # noqa: E731
        stream=paths[0], folders=list(paths[1:]), person="ana", dry_run=False, **{"add": False, "release": False, **kind}))
    assert claim("web", "src/app.ts") == 0
    monkeypatch.setenv(wait.LEAD_ENV, "ana-web-lead")
    sent.clear()
    assert claim("src/b.ts", add=True) == 0
    assert sent == [("@all", "@all taking src/b.ts: ask ana-web-lead before you edit them")]
    config["project"]["mode"] = "solo"
    assert claim("src/b.ts", release=True) == 0
    assert len(sent) == 1


def test_who_reads_only_statuses_the_teams_logins_wrote(home, config, github, capsys):
    config["people"] = {"logins": ["ana", "sam"]}
    github.add(lead(name="sam-api-lead", person="sam", computer="Sam-PC"))
    github.comments[-1]["user"] = {"login": "sam"}
    github.add(lead(name="eve-main-lead", person="eve", computer="Eve-PC"))
    github.comments[-1]["user"] = {"login": "eve"}
    assert [status.name for status in presence.read(config)] == ["sam-api-lead"]
