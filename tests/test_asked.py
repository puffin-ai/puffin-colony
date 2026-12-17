"""Tests for the person's words in request intake (colony/asked.py and boot.py's phrases, plan clarify and plan
stretch): the phrases the prompt hook knows, what it keeps of what the person types and for how long, the off switch,
the `Asked:` check on plans and cards, the one-line confirmation, and a stretch's floors. The adopted skills and the
third-party notices are tested in test_presets.py."""
import argparse
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from colony import asked, boot, cli, guards, profile, wait

CONFIG = {"project": {"name": "demo", "repo": "acme/demo", "base": "main", "checks": "make check",
                      "fast_check": "make fast", "worktrees": "~/trees"},
          "accounts": {"main": {"config_dir": "~/.claude", "person": "ana"}},
          "roles": {role: {"model": "m", "effort": "high"} for role in cli.ROLES}, "features": {"board": False}}
HOUR = 3600


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A set-up repo, `demo` on main, run from inside, as ana's main lead."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    (tmp_path / "home").mkdir()
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    (root / ".colony").mkdir()
    (root / ".colony" / "colony.toml").write_text('[project]\nname = "demo"\nbase = "main"\n')
    monkeypatch.chdir(root)
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv(cli.PERSON_ENV, "ana")
    monkeypatch.setenv(wait.LEAD_ENV, "ana-main-lead")
    monkeypatch.setattr(boot, "post_plan", lambda config, held: None)
    monkeypatch.setattr(boot, "publish_quietly", lambda config: None)
    personal('[intake]\nkeep_words = "on"\n')  # the person turned keeping on; off is the default (tested below)
    return root


def run(capsys, *argv: str) -> tuple[int, str]:
    args = cli.build_parser().parse_args(list(argv))
    code = args.run(CONFIG, args)
    return code, capsys.readouterr().out


def typed(text: str, at: float | None = None, event: str = "UserPromptSubmit") -> None:
    """The person types `text` in this lead session: the prompt hook's keeping part runs."""
    asked.keep(CONFIG, {"hook_event_name": event, "prompt": text}, now=at)


def personal(text: str) -> None:
    path = Path(os.environ["COLONY_CONFIG_HOME"]) / profile.PERSONAL_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def kept_texts() -> list[str]:
    return [entry["text"] for entry in asked.kept(CONFIG)]


# The phrases the prompt hook knows


@pytest.mark.parametrize("message, kinds", [
    ("just do it", ["skip"]), ("Just do it!", ["skip"]), ("ok, just do it", ["skip"]), ("no questions", ["skip"]),
    ("Fix the login form. Just do it.", ["skip"]), ("skip the questions, please", ["skip"]),
    ("just build it", ["skip"]), ("grill me", ["grill"]), ("interview me on this", []),
    ("go deeper", ["sharpen"]), ("Make Local faster. Go deeper.", ["sharpen"]), ("sharpen this", ["sharpen"]),
    ("be ambitious", ["sharpen"]), ("what would an expert do?", ["sharpen"]),
    ("reframe this", ["reframe"]), ("what's this called?", ["reframe"]), ("What is this called", ["reframe"]),
    ("push this further", ["stretch"]), ("yes, push it harder", ["stretch"]), ("be delusional", ["stretch"]),
    ("10x this", ["stretch"]), ("100x it.", ["stretch"]), ("stop pushing", ["stop"]),
    ("always push my features further", ["always"]),
])
def test_the_hook_knows_each_phrase_as_the_whole_message_or_its_first_or_last_sentence(message, kinds):
    assert boot.phrases(message) == kinds


@pytest.mark.parametrize("message", [
    "push this to main", "I'll go deeper into the logs later", "don't just do it, ask me first",
    "can you reframe this paragraph in the docs", "what is this called in the API?", "be ambitious with the layout",
    "the 10x this quarter goal is in the doc", "Make Local faster", "ok is everythign done", "Lets go one by one",
    "we can push this further next week. For now fix the bug and report back", "no questions were asked by the user",
    "how do we sharpen this knife-edge case without breaking the tests", "",
])
def test_the_hook_never_matches_a_phrase_inside_other_words(message):
    assert boot.phrases(message) == []


def test_a_phrase_tells_the_lead_what_to_run_and_is_noted_by_its_kind_alone(repo):
    lines = boot.prompt_lines(CONFIG, "Make Local faster. Push this further.")
    assert len(lines) == 1 and "run `colony playbook stretch`" in lines[0] and "`colony plan stretch`" in lines[0]
    assert "only with the person's yes in their own words, given after you show them that proposal" in lines[0]
    [line] = boot.prompt_lines(CONFIG, "just do it")
    assert "ask no question on this request" in line and "`colony plan clarify --skipped`" in line
    ledger = wait.read_json(Path(os.environ["HOME"]) / ".colony" / "demo" / "sessions" / "ana-main-lead.json", {})
    assert [p["phrase"] for p in ledger["phrases"]] == ["stretch", "skip"]
    assert "Local" not in json.dumps(ledger)  # never the message itself
    assert boot.prompt_lines(CONFIG, "push this to main") == []


def test_the_phrases_cost_no_model_and_no_network_call(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a process ran"))
    monkeypatch.setattr(wait, "gh", lambda *a, **k: pytest.fail("GitHub was read"))
    assert boot.phrases("ok, go deeper") == ["sharpen"]


# What the hook keeps, for how long, and the off switch


def test_the_prompt_hook_keeps_the_persons_typed_messages_on_this_computer_alone(repo, monkeypatch, capsys):
    monkeypatch.setattr(guards, "read_unread", lambda *a, **k: [])
    monkeypatch.setattr(guards, "stale_note", lambda *a, **k: "")
    monkeypatch.setattr(guards, "upgrade_note", lambda config: "")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "UserPromptSubmit",
                                                              "prompt": "Make Local faster"})))
    assert guards.unread(CONFIG, argparse.Namespace()) == 0
    path = Path(os.environ["HOME"]) / ".colony" / "demo" / "asked" / "ana-main-lead.json"
    assert [e["text"] for e in json.loads(path.read_text())] == ["Make Local faster"]
    assert not list(repo.rglob("*.json"))  # nothing in the repository


def test_it_keeps_the_last_20_and_never_a_secret_a_colony_prompt_or_a_helpers(repo, monkeypatch):
    for i in range(25):
        typed(f"message {i}")
    assert kept_texts() == [f"message {i}" for i in range(5, 25)]
    typed("my token = abcdef123456")
    typed("[colony nudge 3] read your lines")
    typed('You lead one task group of ana-main-lead\'s plan. The request: "Make Local faster".')
    monkeypatch.setenv(cli.SESSION_ENV, "builder-2")
    typed("a helper's prompt")
    assert kept_texts()[-1] == "message 24"


def test_a_kept_message_is_deleted_after_48_hours(repo):
    start = 1_000_000.0
    typed("the old one", at=start)
    typed("the new one", at=start + 47 * HOUR)
    assert [e["text"] for e in asked.kept(CONFIG, start + 47 * HOUR)] == ["the old one", "the new one"]
    path = asked.folder(CONFIG) / "ana-main-lead.json"
    assert [e["text"] for e in asked.kept(CONFIG, start + 48 * HOUR)] == ["the new one"]
    assert [e["text"] for e in json.loads(path.read_text())] == ["the new one"]  # written again without it
    typed("", at=start + 96 * HOUR, event="SessionStart")  # a session start drops what expired too
    assert not path.exists()


def test_with_keep_words_off_nothing_is_kept_what_was_kept_goes_and_asked_is_unverified(repo, capsys):
    typed("Make Local faster")
    assert kept_texts() == ["Make Local faster"]
    personal('[intake]\nkeep_words = "off"\n')
    typed("another message")
    assert not list(asked.folder(CONFIG).glob("*.json"))
    assert asked.check(CONFIG, "Make Local faster").status == asked.TRUST
    code, out = run(capsys, "plan", "new", "Make Local faster")
    assert 'Asked (unverified): "Make Local faster": unverified: Colony keeps no copy of what the person types' in out
    run(capsys, "plan", "group", "web", "--folders", "web/", "--done", "the screen loads")
    code, out = run(capsys, "plan", "start", "--dry-run")
    assert "(unverified: Colony keeps no copy of what you type)" in out
    body, notes = asked.card_line(CONFIG, 'Asked (unverified): "fix it"\nFolders: web/')
    assert body.startswith('Asked (unverified): "fix it"') and notes == []  # read back as marked, never as the person's


def test_keeping_is_off_by_default_and_one_command_turns_it_on_saying_what_it_keeps(repo, capsys):
    personal("")  # no setting: the default
    typed("Make Local faster")
    assert not asked.keeping(CONFIG) and kept_texts() == []
    code, out = run(capsys, "plan", "new", "Make Local faster")
    assert 'Asked (unverified): "Make Local faster"' in out and "profile set intake.keep_words on" in out
    profile.set_cmd(argparse.Namespace(key="intake.keep_words", value="on", team=False, session=False, person=None))
    out = capsys.readouterr().out
    assert "intake.keep_words = on" in out
    for part in ("last 20 messages", "4,000 characters", "on this computer only", "48 hours", "never in the "
                 "repository or on GitHub", "Off, the default, keeps nothing"):
        assert part in out, part
    assert asked.keeping(CONFIG)
    typed("Make Local faster")
    assert kept_texts() == ["Make Local faster"]


def test_setup_says_what_keeping_what_you_type_means(repo, capsys):
    personal("")
    profile.setup_cmd(argparse.Namespace(set=None, defaults=True, again=True, person=None, team=False,
                                         session=False))
    out = capsys.readouterr().out
    assert "Your typed messages: With intake.keep_words on, Colony keeps the last 20 messages" in out
    assert "Turn it on with `colony profile set intake.keep_words on`" in out and not asked.keeping(CONFIG)


def test_the_leads_wait_expires_kept_messages_on_its_timer_without_a_new_message(repo, monkeypatch):
    from colony import cycle, improve

    typed("the old one", at=1_000_000.0)
    path = asked.folder(CONFIG) / "ana-main-lead.json"
    assert path.exists()
    monkeypatch.setattr(cycle, "stale_lines", lambda config, now: [])
    monkeypatch.setattr(improve, "lead_check", lambda config, lines: [])
    check, every = wait.stale_check(CONFIG)
    assert check() == [] and every == cycle.STALE_CHECK_MINUTES * 60
    assert not path.exists()  # long past 48 hours, and the person typed nothing since
    typed("a new one")
    personal('[intake]\nkeep_words = "off"\n')
    check()
    assert not list(asked.folder(CONFIG).glob("*.json"))  # turned off: the timer deletes the rest too


# The Asked line on plans and cards


def test_plan_new_finds_the_persons_words_or_keeps_them_as_the_leads(repo, capsys):
    typed("ok so  Make Local faster, the previews take forever")
    code, out = run(capsys, "plan", "new", "make local faster")
    assert 'Asked: "make local faster": found in what the person typed at ' in out
    assert boot.read_plan(CONFIG, "ana-main-lead")["asked"]["status"] == asked.TYPED
    code, out = run(capsys, "plan", "new", "Speed up the local preview stack", "--replace")
    assert 'Asked (lead\'s words): "Speed up the local preview stack": not found in what the person typed' in out
    code, out = run(capsys, "plan", "show")
    assert 'Asked (lead\'s words): "Speed up the local preview stack"' in out
    assert asked.check(CONFIG, "the").status == asked.LEADS  # a short quote counts only as a whole message


def test_just_do_it_in_the_message_records_that_no_question_is_asked(repo, capsys):
    typed("could you finish the manual entry real quick, just do it")
    code, out = run(capsys, "plan", "new", "could you finish the manual entry real quick")
    assert "recorded `Clarified: skipped by the person`, so ask no question" in out
    assert boot.record_lines(boot.read_plan(CONFIG, "ana-main-lead"))[1] == "Clarified: skipped by the person"


def test_every_card_plan_start_cuts_carries_the_record_and_the_person_hears_one_line(repo, capsys):
    typed("Make Local faster")
    run(capsys, "plan", "new", "Make Local faster")
    code, out = run(capsys, "plan", "clarify", "speed means?", "time until the changed screen is usable")
    assert code == 0 and "Recorded: Clarified: speed means? → time until the changed screen is usable (asked " in out
    run(capsys, "plan", "group", "web", "--folders", "web/", "--done", "the bench shows 4.1 s or less")
    run(capsys, "plan", "group", "api", "--folders", "api/", "--done", "the preview endpoint answers in 1 s")
    code, out = run(capsys, "plan", "start")
    [line] = [line for line in out.splitlines() if line.startswith("Tell the person")]
    said = line.split(": ", 1)[1]
    assert said == ('Got it: "Make Local faster" — time until the changed screen is usable, 2 groups, done when the '
                    "bench shows 4.1 s or less. Say no to change it.")
    assert len(said.split()) <= boot.CONFIRM_WORDS
    assert out.count('Asked: "Make Local faster"\nClarified: speed means?') == 2  # in each card's body
    code, out = run(capsys, "plan", "start")
    assert "Tell the person" not in out  # once, when it starts


def test_the_confirmation_stays_under_40_words_however_long_the_request(repo, capsys):
    words = " ".join(f"word{i}" for i in range(60))
    run(capsys, "plan", "new", words)
    run(capsys, "plan", "group", "web", "--folders", "web/", "--done", " ".join(["long"] * 30))
    line = boot.confirmation(boot.read_plan(CONFIG, "ana-main-lead"))
    assert len(line.split()) <= boot.CONFIRM_WORDS and line.startswith('Got it: "word0 word1')
    assert "...\" (in my words, not yours) — 1 group. Say no to change it." in line


def test_plan_clarify_takes_a_default_or_a_skip_and_needs_both_parts_otherwise(repo, capsys):
    run(capsys, "plan", "new", "Add the calendar input")
    code, out = run(capsys, "plan", "clarify", "which calendar?", "the primary one", "--default")
    assert "Clarified: which calendar? → the primary one (default, not asked)" in out
    code, out = run(capsys, "plan", "clarify", "--skipped")
    assert "Clarified: skipped by the person" in out
    with pytest.raises(cli.ColonyError, match="give the question and the answer"):
        run(capsys, "plan", "clarify", "which calendar?")


def test_a_card_takes_asked_from_its_flag_its_body_its_report_line_or_the_plan_and_a_note_says_what_is_missing(
        repo, capsys):
    typed("the export button does nothing on Safari")
    body, notes = asked.card_line(CONFIG, "Folders: web/", "the export button does nothing on Safari")
    assert body == 'Asked: "the export button does nothing on Safari"\nFolders: web/' and notes == []
    body, notes = asked.card_line(CONFIG, 'Asked: "fix the CSV export"\nFolders: web/')
    assert body.startswith('Asked (lead\'s words): "fix the CSV export"\n') and "not found in what" in notes[0]
    assert asked.card_line(CONFIG, 'Report: "it does nothing"\nFolders: web/') == (
        'Report: "it does nothing"\nFolders: web/', [])  # a bug card's Report: line stands for it
    plan = {"lead": "ana-main-lead", "asked": {"words": "Make Local faster", "status": asked.TYPED, "at": 1.0}}
    body, notes = asked.card_line(CONFIG, "Folders: web/", plan=plan)
    assert body.startswith('Asked: "Make Local faster"\n') and "copied from the plan of ana-main-lead" in notes[0]
    body, notes = asked.card_line(CONFIG, "Folders: web/")
    assert body == "Folders: web/" and "add `--asked \"<the person's words>\"`" in notes[0]


# Stretch, with floors


def test_plan_stretch_needs_a_baseline_shows_colonys_floors_and_records_nothing_without_a_yes(repo, capsys):
    run(capsys, "plan", "new", "Make Local faster")
    with pytest.raises(cli.ColonyError, match="a stretch starts from a measured baseline"):
        run(capsys, "plan", "stretch", "--target", "10x less time to the first preview")
    with pytest.raises(cli.ColonyError, match="give the target"):
        run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s")
    code, out = run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s to the first preview", "--target",
                    "10x less time to the first preview", "--floor", "no screen loses a feature")
    for part in ("- Baseline: make bench: 41 s to the first preview", "the fast check passes (`make fast`)",
                 "the full check passes (`make check`)", "`colony check reproduce` still says `reproduced and fixed`",
                 "no paid spend without the person's yes", "merge, spend, release and scope settings unchanged",
                 "no screen loses a feature", "Stretched: missed, best <value> of <target>",
                 "Not recorded: kept as proposal D1, which waits on the person"):
        assert part in out, part
    assert "stretched" not in boot.read_plan(CONFIG, "ana-main-lead")


def test_a_stretch_is_recorded_only_with_the_persons_yes_to_its_proposal_typed_after_it(repo, capsys):
    from colony import decisions

    run(capsys, "plan", "new", "Make Local faster")
    stretch = ["plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x less time to the preview"]
    run(capsys, *stretch)  # the proposal, D1, shown to the person
    with pytest.raises(cli.ColonyError, match="only with the person's yes in their own words, typed after D1"):
        run(capsys, *stretch, "--approved", "yes push it")
    typed("yes push it")
    code, out = run(capsys, *stretch, "--approved", "yes push it")
    assert 'Recorded: Stretched: 10x less time to the preview; baseline make bench: 41 s; floors: ' in out
    assert '(approved in D1: "yes push it")' in out
    [item] = decisions.read_ledger(CONFIG)["items"]
    assert (item["kind"], item["status"], item["yes"]) == ("scope", decisions.ANSWERED, True)
    assert item["answer"]["how"] == "typed after the proposal" and item["stretch"]["target"] == "10x less time to the preview"
    assert decisions.approved(CONFIG, "D1")
    run(capsys, "plan", "group", "web", "--folders", "web/", "--done", "the bench shows 4.1 s")
    code, out = run(capsys, "plan", "start")
    assert "10x less time to the preview, with the checks and your budget as floors" in out
    assert "Stretched: 10x less time to the preview" in out.split("colony card new", 1)[1]


def test_being_away_is_never_a_yes_to_a_stretch(repo, capsys):
    run(capsys, "plan", "new", "Make Local faster")
    run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x")
    typed("yes push it")
    wait.write_json(profile.away_path(CONFIG), {"person": "ana", "since": 9e9, "until": None})
    with pytest.raises(cli.ColonyError, match="being away is never a yes"):
        run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x", "--approved",
            "yes push it")


def test_an_old_yes_a_no_an_unclear_answer_or_other_terms_never_approve_a_stretch(repo, capsys):
    from colony import decisions

    stretch = ["plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x less time to the preview"]
    run(capsys, "plan", "new", "Make Local faster")
    with pytest.raises(cli.ColonyError, match="no proposal with these terms waits on the person"):
        run(capsys, *stretch, "--approved", "yes")  # nothing was shown yet
    typed("yes please")  # before the proposal
    run(capsys, *stretch)
    with pytest.raises(cli.ColonyError, match="typed after D1"):
        run(capsys, *stretch, "--approved", "yes please")
    typed("hmm, maybe later")
    with pytest.raises(cli.ColonyError, match="reads as neither yes nor no"):
        run(capsys, *stretch, "--approved", "hmm, maybe later")
    typed("yes please")
    with pytest.raises(cli.ColonyError, match=r"no proposal with these terms .*\(D1 has other terms\)"):
        run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s", "--target", "100x", "--approved",
            "yes please")
    typed("No, do not change the target")
    with pytest.raises(cli.ColonyError, match="is a no: D1 is closed with it"):
        run(capsys, *stretch, "--approved", "No, do not change the target")
    assert decisions.read_ledger(CONFIG)["items"][0]["yes"] is False
    with pytest.raises(cli.ColonyError, match="no proposal with these terms"):
        run(capsys, *stretch, "--approved", "yes please")  # the closed proposal takes no later yes
    assert "stretched" not in boot.read_plan(CONFIG, "ana-main-lead")


def test_a_new_proposal_replaces_the_pending_one_and_a_changed_budget_voids_an_approved_stretch(repo, capsys):
    from colony import decisions

    run(capsys, "plan", "new", "Make Local faster")
    run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x")
    stretch = ["plan", "stretch", "--baseline", "make bench: 41 s", "--target", "100x"]
    code, out = run(capsys, *stretch)
    assert "proposal D2" in out and decisions.read_ledger(CONFIG)["items"][0]["status"] == decisions.WITHDRAWN
    typed("yes, go for it")
    run(capsys, *stretch, "--approved", "yes, go for it")
    assert boot.stretch_void(CONFIG, boot.read_plan(CONFIG, "ana-main-lead")) == ""
    personal('[intake]\nkeep_words = "on"\n[budgets]\ndollars_per_day = 50\n')  # a limit changed after the yes
    run(capsys, "plan", "group", "web", "--folders", "web/", "--done", "the bench shows 0.4 s")
    code, out = run(capsys, "plan", "start")
    assert 'The stretch "100x" is void: its floors changed since the person said yes' in out
    assert "Stretched:" not in out and "stretched" not in boot.read_plan(CONFIG, "ana-main-lead")


def test_with_keeping_off_an_approval_to_its_proposal_is_recorded_as_unverified(repo, capsys):
    personal('[intake]\nkeep_words = "off"\n')
    stretch = ["plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x"]
    run(capsys, "plan", "new", "Make Local faster")
    run(capsys, *stretch)
    code, out = run(capsys, *stretch, "--approved", "yes")
    assert '(approved, unverified in D1: "yes")' in out and "Their yes is unverified" in out


def test_an_ambitious_request_in_one_message_is_the_request_and_needs_no_stretch(repo, capsys):
    typed("make the local preview 10x faster, seconds not minutes")
    code, out = run(capsys, "plan", "new", "make the local preview 10x faster, seconds not minutes")
    assert 'Asked: "make the local preview 10x faster, seconds not minutes": found in what the person typed' in out
    run(capsys, "plan", "group", "web", "--folders", "web/", "--done", "the preview loads in seconds")
    code, out = run(capsys, "plan", "start")
    assert 'Got it: "make the local preview 10x faster, seconds not minutes"' in out
