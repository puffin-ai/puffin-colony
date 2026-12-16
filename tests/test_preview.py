"""A done screen card goes on the person's local stack, with its changed screen open and a ping (preview.py)."""
import json

import pytest

from colony import batch, decisions, hosting, presence, preview, profile, transport, wait

HERE, MAC = "zerzar", "Macs-Laptop"
COMMAND = "tools/start-puffin-local/start-puffin-local --branch {branches}"


def config(host=HERE, command=COMMAND, walk_paths=("apps/web/",)):
    found = {"project": {"name": "demo", "repo": "ana/demo", "base": "dev"}, "gate": {"walk_paths": list(walk_paths)},
             "people": {"ana": {"login": "ana-gh"}}}
    if command is not None:
        found["preview"] = {"command": command, "host": host}
    return found


def done(card, builder="builder-9"):
    return f"#{card} for lead: done, {builder}/{card} pushed, fast check: passed web (from {builder})"


@pytest.fixture
def world(monkeypatch, tmp_path):
    """This computer, the person here with screen checks `here once`, every branch changing a screen and waiting for
    its batch; what goes to the host, the runner and GitHub is recorded instead."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(presence, "computer", lambda: HERE)
    seen = {"checks": ("here", "once"), "away": "", "files": ["apps/web/src/app/page.tsx"], "batched": set(),
            "taken": [], "posted": [], "comments": [], "sent": [], "spawned": []}
    monkeypatch.setattr(profile, "screen_checks", lambda config, person=None, root=None: seen["checks"])
    monkeypatch.setattr(batch, "away_reason", lambda config, person, root=None, now=None: seen["away"])
    monkeypatch.setattr(preview, "changed_files", lambda config, root, branch: seen["files"])
    monkeypatch.setattr(preview, "unbatched", lambda config, root, branch: branch not in seen["batched"])
    monkeypatch.setattr(hosting, "post", lambda config, text: seen["posted"].append(text))
    monkeypatch.setattr(hosting.cli, "gh_login", lambda: "ana-gh")
    monkeypatch.setattr(presence, "read_comments", lambda config: seen["comments"])
    monkeypatch.setattr(decisions, "needs_issue", lambda config, person: 77)
    monkeypatch.setattr(decisions, "comment", lambda config, number, body: seen["sent"].append((number, body)))
    monkeypatch.setattr(transport, "send", lambda config, to, line, card=None: seen["sent"].append((card, line)))
    monkeypatch.setattr(preview, "take_again", lambda config: seen["spawned"].append(True))
    return seen


def step(cfg, lines, now=1000.0):
    return preview.step(cfg, "lead", "ana", ".", lines, now=now)


def queued(cfg):
    return wait.read_json(wait.state_path("demo", preview.QUEUE), {}).get("next")


def test_the_command_repeats_its_flag_once_per_branch():
    assert preview.command_line(COMMAND, ["origin/builder-1/10", "origin/builder-2/11"]) == \
        "tools/start-puffin-local/start-puffin-local --branch origin/builder-1/10 --branch origin/builder-2/11"
    assert preview.command_line("start {branches} --all", ["a", "b"]) == "start a b --all"
    assert preview.command_line(COMMAND, []) == "tools/start-puffin-local/start-puffin-local"


def test_the_last_preview_line_of_the_output_is_read():
    output = "1. fetch\npreview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": false}\n" \
             "preview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": true, \"held\": [\"origin/b/1\"]}\n"
    assert preview.preview_of(output) == {"web": "http://127.0.0.1:4160", "ready": True, "held": ["origin/b/1"]}
    assert preview.preview_of("api 200\n") is None


def test_no_preview_section_reads_nothing_and_changes_nothing(world, monkeypatch):
    monkeypatch.setattr(preview, "changed_files", lambda *a: pytest.fail("no [preview] reads no branch"))
    state = {"pending": [[done(10), True]]}
    assert preview.lead_check(config(command=None), "lead", "ana", ".")(state) == []
    assert state["pending"] == [[done(10), True]]
    assert queued(config()) is None and world["posted"] == []


def test_here_puts_a_done_screen_card_on_the_local_stack_and_holds_every_unbatched_branch(world):
    cfg = config()
    assert step(cfg, [done(10)]) == ["preview: #10 go on the local stack here, with 1 branches"]
    assert step(cfg, [done(10), done(11, "builder-8")]) == ["preview: #11 go on the local stack here, with 2 branches"]
    request = queued(cfg)
    assert request["branches"] == ["origin/builder-8/11", "origin/builder-9/10"]  # the earlier card's preview stays
    assert [c["card"] for c in request["cards"]] == [10, 11]  # merged while no run took the first
    assert world["spawned"] == [True]  # one runner, the second request waits for it
    world["batched"].add("builder-9/10")
    step(cfg, [done(12)])
    assert queued(cfg)["branches"] == ["origin/builder-9/12", "origin/builder-8/11"]  # its batch took #10


def test_the_branch_asked_for_goes_first_so_a_conflict_skips_a_carried_one(world):
    """Records: #3868 and #4229 were skipped as conflicting with #4299, carried from an earlier card and merged
    first. The command merges in the order given, so the card just asked for now goes first."""
    cfg = config()
    step(cfg, [done(4299, "builder-96")])
    step(cfg, [done(3868, "builder-8")])
    assert queued(cfg)["branches"] == ["origin/builder-8/3868", "origin/builder-96/4299"]


def test_a_branch_the_stack_skipped_leaves_the_preview_and_a_rebased_one_replaces_its_card(world):
    """Records: builder-2/4416 conflicted, was replaced by builder-2/4416-rebased, and was still asked for, and
    skipped, in 15 later runs. A newer branch for the card replaces the older one, and a skipped branch leaves the
    preview list."""
    cfg = config()
    step(cfg, [done(4416, "builder-2")])
    rebased = "#4416 for lead: done, builder-2/4416-rebased pushed, fast check: passed web (from builder-2)"
    step(cfg, [rebased, done(4417, "builder-2")], now=1100.0)
    assert list(wait.read_json(preview.state_file(cfg), {})["branches"]) == ["builder-2/4416-rebased",
                                                                           "builder-2/4417"]
    request = {"id": list(wait.read_json(preview.state_file(cfg), {})["asked"])[-1]}
    preview.keep_result("demo", request, {"preview": {"web": "http://w", "ready": False, "skipped": [
        {"branch": "origin/builder-2/4417", "reason": "it conflicts with what the stack already holds"}]},
        "error": "exit 1", "cards": []})
    lines = step(cfg, [], now=1200.0)
    assert lines[0] == ("preview: builder-2/4417 leaves the local stack, which skipped it: it conflicts with what "
                        "the stack already holds")
    assert list(wait.read_json(preview.state_file(cfg), {})["branches"]) == ["builder-2/4416-rebased"]


def test_a_card_that_changes_no_screen_stays_off(world):
    world["files"] = ["apps/backend/src/app.py"]
    assert step(config(), [done(10)]) == [] and queued(config()) is None


@pytest.mark.parametrize("checks,away,why", [
    (("away", "loop"), "", "screen checks are away loop"),
    (("later", "once"), "", "screen checks are later"),
    (("here", "once"), "it is 23:10 here, inside their quiet hours, 23:00-08:00", "counts as away"),
])
def test_away_later_and_a_person_away_keep_the_batch_walk(world, checks, away, why):
    world["checks"], world["away"] = checks, away
    lines = step(config(), [done(10)])
    assert len(lines) == 1 and lines[0].startswith("preview: #10 stays off the local stack") and why in lines[0]
    assert queued(config()) is None and world["posted"] == []


def test_once_walks_a_card_the_first_time_and_loop_after_each_done_line(world):
    cfg = config()
    step(cfg, [done(10)])
    step(cfg, [done(10), done(10).replace("passed", "passed again")])
    assert [c["walk"] for c in queued(cfg)["cards"]] == ["once", ""]
    world["checks"] = ("here", "loop")
    step(cfg, [done(10).replace("passed", "passed a third time")])
    assert queued(cfg)["cards"][-1]["walk"] == "loop"


def test_another_preview_host_gets_a_request_and_its_reply_brings_the_ping(world):
    cfg = config(host=MAC)
    assert step(cfg, [done(10)]) == [f"preview: #10 go on the local stack on {MAC}, through a preview request"]
    kind, data = hosting.parse(world["posted"][0])
    assert kind == "preview" and data["to"] == MAC and data["branches"] == ["origin/builder-9/10"]
    assert world["posted"][0].startswith(f"preview request: #10 (lead) on {MAC}, with 1 branches")
    result = {"preview": {"web": "http://127.0.0.1:4160", "ready": True}, "error": "",
              "cards": [{"card": 10, "branch": "builder-9/10", "builder": "builder-9", "mode": "once",
                         "guide": "ready", "url": "http://127.0.0.1:4160/calendar", "walk": "pass"}]}
    world["comments"] = [{"user": {"login": "ana-gh"},
                          "body": hosting.body("reply", {"id": data["id"], "text": "ran", "result": result})}]
    lines = step(cfg, [], now=1100.0)
    assert lines[0] == (f"preview: #10 (builder-9/10) is open at its changed screen on {MAC}: "
                        "http://127.0.0.1:4160/calendar; pinged @ana-gh on #77")
    assert lines[1] == f"preview: #10's walk on {MAC}: pass"
    assert world["sent"] == [(77, f"@ana-gh preview: #10 (builder-9/10) is open at its changed screen on {MAC}: "
                                  "http://127.0.0.1:4160/calendar (from lead)")]
    assert step(cfg, [], now=1200.0) == []  # answered once


def test_a_failed_loop_walk_goes_back_to_the_cards_builder(world):
    result = {"preview": {"web": "http://w", "ready": True}, "cards": [
        {"card": 11, "branch": "builder-8/11", "builder": "builder-8", "mode": "loop", "guide": "ready", "url": "u",
         "walk": "fail", "findings": ["apps/web/src/page.tsx: the save button does nothing"]}]}
    lines = preview.finish(config(), "lead", "ana", HERE, result)
    assert lines[-1] == "preview: #11's walk findings went to builder-8"
    card, line = world["sent"][-1]
    assert card == 11 and line.startswith("for builder-8: the preview walk of #11 failed: apps/web/src/page.tsx")
    assert preview.finish(config(), "lead", "ana", HERE, {"preview": {"ready": False}, "error": "exit 1"}) == \
        [f"preview: the stack on {HERE} did not start: exit 1"]


def test_a_failed_walk_reaches_the_person_as_failed_with_its_reason(world):
    """Records: 12 of 14 walks failed, and each was a bare `fail` in the lead's digest after a line that said the
    screen was open. A failed walk is told to the person on its own line, with its reason."""
    result = {"preview": {"web": "http://w", "ready": True}, "cards": [
        {"card": 4517, "branch": "builder-1/4517", "builder": "builder-1", "mode": "once", "guide": "ready",
         "url": "u", "walk": "fail", "findings": ["sign-in: the test account is over its daily code ceiling"]},
        {"card": 12, "branch": "b/12", "builder": "b", "mode": "once", "guide": "ready", "url": "u",
         "walk": "no report"}]}
    lines = preview.finish(config(), "lead", "ana", HERE, result)
    failed = f"the walk of #4517 (builder-1/4517) on {HERE} failed: sign-in: the test account is over its daily code"
    assert lines[1] == f"preview: {failed} ceiling; pinged @ana-gh on #77"
    assert world["sent"][1] == (77, f"@ana-gh preview: {failed} ceiling (from lead)")
    assert lines[3] == f"preview: #12's walk on {HERE}: left no report" and len(world["sent"]) == 3


def test_a_walk_blocked_before_the_screen_still_gives_its_reason():
    """Records: #4517's and #4483's walks failed on sign-in before any screen, with no screenshot to name, so the
    walk's failure lines gave no finding. The flow lines that say fail are the reason then."""
    text = ("walk: fail\nCourse sheet, failed read says so: fail, not walked: no sign-in possible; 0 of 4 runs\n"
            "console errors: none\n")
    assert preview.walk_failures(text) == ["Course sheet, failed read says so: fail, not walked: no sign-in possible; "
                                           "0 of 4 runs"]
    shot = "walk: fail\nflow 1 — the button does nothing — walk-shots/a.png — apps/web/src/page.tsx\n"
    assert preview.walk_failures(shot)[0].startswith("apps/web/src/page.tsx: flow 1")


def test_the_host_queues_a_preview_request_once_and_replies_when_its_run_ends(world, monkeypatch):
    cfg = config(host=HERE)
    data = {"id": "abc", "to": HERE, "lead": "lead", "person": "ana", "branches": ["origin/b/10"],
            "cards": [{"card": 10, "branch": "b/10", "builder": "b", "files": [], "walk": "once"}],
            "at": hosting.time.time()}
    comment = {"user": {"login": "ana-gh"}, "body": hosting.body("preview", data)}
    monkeypatch.setattr(presence, "everyone", lambda config, now: ([], []))
    assert hosting.serve(cfg, "ana", comments=[comment], alive=[]) == ["preview request abc runs now"]
    assert hosting.serve(cfg, "ana", comments=[comment], alive=[]) == []  # taken once
    results = {"abc": {"preview": {"web": "http://w", "ready": True}, "cards": [{"card": 10, "guide": "ready"}]}}
    wait.write_json(wait.state_path("demo", preview.RESULTS), results)
    assert preview.replies(cfg) == ["preview ran on http://w: #10 ready"]
    kind, reply = hosting.parse(world["posted"][-1])
    assert kind == "reply" and reply["id"] == "abc" and reply["result"]["cards"][0]["guide"] == "ready"
    assert preview.replies(cfg) == []  # replied once


def test_a_run_holds_the_branches_and_opens_each_card(world, monkeypatch, tmp_path):
    ran = []

    class Done:
        returncode, stderr = 0, ""
        stdout = "api 200\npreview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": true}\n"

    monkeypatch.setattr(preview.subprocess, "run",  # on Windows the line goes through the environment (portable.shell)
                        lambda command, env=None, **kw: ran.append(f"{command} {env or ''}") or Done())
    monkeypatch.setattr(preview, "agent", lambda config, role, prompt, root, report, parse:
                        ("ready", "http://127.0.0.1:4160/x") if role == "guide" else "pass")
    data = {"id": "r1", "branches": ["origin/b/10", "origin/c/11"],
            "cards": [{"card": 10, "branch": "b/10", "builder": "b", "files": ["apps/web/a.tsx"], "walk": "once"}]}
    result = preview.run_once(config(), data, root=tmp_path)
    assert "--branch origin/b/10 --branch origin/c/11" in str(ran[0])
    assert result["cards"] == [{"card": 10, "branch": "b/10", "builder": "b", "mode": "once", "guide": "ready",
                                "url": "http://127.0.0.1:4160/x", "walk": "pass"}]
    json.dumps(result)  # it goes back in a reply's JSON


def test_4364_a_run_killed_in_its_walk_still_pings_the_person_and_its_walk_follows_as_a_second_line(
        world, monkeypatch, capsys):
    """Regression, card #4364: the first real preview's run died in #4351's walk, after its guide had opened the
    changed screen, and with no result kept nobody pinged the person. A card's result is kept as its guide reports,
    so the ping goes out before the walk; the walk's result follows as one more line, and nothing is told twice."""
    class Killed(BaseException):
        pass

    class Done:
        returncode, stderr = 0, ""
        stdout = "preview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": true}\n"

    def agent(config, role, prompt, root, report, parse):
        if role == "walker":
            raise Killed  # the run ends here, before any result of its own
        return "ready", "http://127.0.0.1:4160/onboarding"

    monkeypatch.setattr(preview.subprocess, "run", lambda *a, **kw: Done())
    monkeypatch.setattr(preview, "agent", agent)
    cfg = config()
    step(cfg, [done(10)])
    with pytest.raises(Killed):
        preview.run(cfg)
    ping = f"#10 (builder-9/10) is open at its changed screen on {HERE}: http://127.0.0.1:4160/onboarding"
    assert step(cfg, [], now=1100.0) == [f"preview: {ping}; pinged @ana-gh on #77"]
    assert world["sent"] == [(77, f"@ana-gh preview: {ping} (from lead)")]
    assert "#10's guide: ready http://127.0.0.1:4160/onboarding" in capsys.readouterr().out  # preview-run.log
    assert step(cfg, [], now=1200.0) == []  # pinged once, and the request waits on for its walk
    request = {"id": next(iter(wait.read_json(preview.state_file(cfg), {})["asked"]))}  # the run took it
    whole = {"preview": {"web": "http://127.0.0.1:4160", "ready": True}, "error": "",
             "cards": [{"card": 10, "branch": "builder-9/10", "builder": "builder-9", "mode": "once",
                        "guide": "ready", "url": "http://127.0.0.1:4160/onboarding", "walk": "pass"}]}
    preview.keep_result("demo", request, whole)
    assert step(cfg, [], now=1300.0) == [f"preview: #10's walk on {HERE}: pass"]
    assert len(world["sent"]) == 1 and step(cfg, [], now=1400.0) == []


def test_4364_only_the_lead_that_asked_pings_for_its_request(world):
    """Regression, card #4364: #4299's ping went to the person's Needs issue twice in one second, from
    serdar-fast-loop-lead's wait and serdar-onboarding-finish-lead's, since every lead's wait on a computer shares
    preview.json and each took the other's result. Only the lead that asked tells it."""
    cfg = config()
    step(cfg, [done(10)])
    request = {"id": next(iter(wait.read_json(preview.state_file(cfg), {})["asked"]))}
    preview.keep_result("demo", request, {"preview": {"web": "http://w", "ready": True}, "error": "", "cards": [
        {"card": 10, "branch": "builder-9/10", "builder": "builder-9", "mode": "", "guide": "ready", "url": "u"}]})
    assert preview.step(cfg, "other-lead", "ana", ".", [], now=1050.0) == []
    assert step(cfg, [], now=1100.0) == [f"preview: #10 (builder-9/10) is open at its changed screen on {HERE}: u; "
                                         "pinged @ana-gh on #77"]
    assert preview.step(cfg, "other-lead", "ana", ".", [], now=1150.0) == [] and len(world["sent"]) == 1


def test_4364_a_terminate_signal_ends_a_run_through_its_log():
    """Regression, card #4364: the run that died left an empty preview-run.log. A terminate or hang-up signal now
    ends it through its finally, with the signal named in the log."""
    import signal

    with pytest.raises(SystemExit) as raised:
        preview.ended(signal.SIGTERM, None)
    assert raised.value.code == 128 + signal.SIGTERM


def test_4364_a_card_whose_guide_set_up_no_screen_goes_to_the_digest_alone(monkeypatch):
    """Regression, card #4364: #3868's and #4229's guides set up no screen, and each still pinged the person on their
    Needs issue, four times tonight, with nothing to look at. Only a screen that is open or waits on a sign-in pings."""
    pinged = []
    monkeypatch.setattr(preview, "ping", lambda config, lead, person, sentence: pinged.append(sentence) or "; pinged")
    result = {"preview": {"web": "http://w", "ready": True}, "error": "", "cards": [
        {"card": 3868, "branch": "b/3868", "builder": "b", "mode": "", "url": "u"},
        {"card": 4229, "branch": "b/4229", "builder": "b", "mode": "", "guide": "failed", "url": "u"},
        {"card": 10, "branch": "b/10", "builder": "b", "mode": "", "guide": "sign-in", "url": "u"}]}
    lines = preview.finish(config(), "lead", "ana", HERE, result)
    assert lines == [f"preview: #3868 (b/3868) is on the stack (the guide set up no screen) on {HERE}: u",
                     f"preview: #4229 (b/4229) is on the stack (the guide set up no screen) on {HERE}: u",
                     f"preview: #10 (b/10) waits on a sign-in for you on {HERE}: u; pinged"]
    assert pinged == [f"#10 (b/10) waits on a sign-in for you on {HERE}: u"]
