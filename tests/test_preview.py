"""A done screen card goes on the person's local stack, with its changed screen open and a ping (preview.py)."""
import itertools
import json

import pytest

from colony import batch, decisions, hosting, presence, preview, profile, transport, wait

HERE, MAC = "zerzar", "Macs-Laptop"
COMMAND = "tools/start-puffin-local/start-puffin-local --branch {branches}"
SHA, COMMIT = "9d0105f0f6aa", "5681dc2d2a"


def guide(state="ready", url="http://127.0.0.1:4160/x", account="the student test account", data="ok", missing="",
          why=""):
    """What guide_of reads from a guide's report."""
    return {"guide": state, "url": url, "why": why, "account": account, "data": data, "missing": missing}


def checked(branch, url):
    """The checks a ready card passed, as the line to the person names them."""
    return (f" (checked: the stack at {COMMIT} holds origin/{branch} at 9d0105f0f6; signed in as the student test "
            f"account; {url} answers 200; the test data serves the step)")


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
            "taken": [], "posted": [], "comments": [], "sent": [], "spawned": [], "holds": (0, "")}
    monkeypatch.setattr(profile, "screen_checks", lambda config, person=None, root=None: seen["checks"])
    monkeypatch.setattr(batch, "away_reason", lambda config, person, root=None, now=None: seen["away"])
    monkeypatch.setattr(preview, "changed_files", lambda config, root, branch: seen["files"])
    monkeypatch.setattr(preview, "unbatched", lambda config, root, branch: branch not in seen["batched"])
    monkeypatch.setattr(preview, "tip", lambda root, branch: SHA)
    monkeypatch.setattr(preview, "holds", lambda root, commit, sha, branch: seen["holds"])
    monkeypatch.setattr(preview, "route", lambda url: {"ok": True, "detail": f"{url} answers 200"})
    ticks = itertools.count(0, 10)  # each reading of a run's clock is 10 s after the last
    monkeypatch.setattr(preview, "clock", lambda: next(ticks))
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
                         "guide": "ready", "state": "ready", "url": "http://127.0.0.1:4160/calendar", "walk": "pass"}]}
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
        {"card": 11, "branch": "builder-8/11", "builder": "builder-8", "mode": "loop", "state": "ready", "url": "u",
         "walk": "fail", "findings": ["apps/web/src/page.tsx: the save button does nothing"]}]}
    lines = preview.finish(config(), "lead", "ana", HERE, result)
    assert lines[-1] == "preview: #11's walk findings went to builder-8"
    card, line = world["sent"][-1]
    assert card == 11 and line.startswith("for builder-8: the preview walk of #11 failed: apps/web/src/page.tsx")
    assert preview.finish(config(), "lead", "ana", HERE, {"preview": {"ready": False}, "error": "exit 1"}) == \
        [f"preview: Preview blocked: the stack on {HERE} did not start: exit 1"]


def test_a_failed_walk_reaches_the_person_as_failed_with_its_reason(world):
    """Records: 12 of 14 walks failed, and each was a bare `fail` in the lead's digest after a line that said the
    screen was open. A failed walk is told to the person on its own line, with its reason."""
    result = {"preview": {"web": "http://w", "ready": True}, "cards": [
        {"card": 4517, "branch": "builder-1/4517", "builder": "builder-1", "mode": "once", "state": "ready",
         "url": "u", "walk": "fail", "findings": ["sign-in: the test account is over its daily code ceiling"]},
        {"card": 12, "branch": "b/12", "builder": "b", "mode": "once", "state": "ready", "url": "u",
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
    results = {"abc": {"preview": {"web": "http://w", "ready": True}, "cards": [{"card": 10, "state": "ready"}]}}
    wait.write_json(wait.state_path("demo", preview.RESULTS), results)
    assert preview.replies(cfg) == ["preview ran on http://w: #10 ready"]
    kind, reply = hosting.parse(world["posted"][-1])
    assert kind == "reply" and reply["id"] == "abc" and reply["result"]["cards"][0]["state"] == "ready"
    assert preview.replies(cfg) == []  # replied once


def test_a_run_holds_the_branches_and_opens_each_card(world, monkeypatch, tmp_path):
    ran = []

    class Done:
        returncode, stderr = 0, ""
        stdout = "api 200\npreview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": true, \"commit\": \"5681dc2d2a\"}\n"

    monkeypatch.setattr(preview.subprocess, "run",  # on Windows the line goes through the environment (portable.shell)
                        lambda command, env=None, **kw: ran.append(f"{command} {env or ''}") or Done())
    monkeypatch.setattr(preview, "agent", lambda config, role, prompt, root, report, parse:
                        guide() if role == "guide" else "pass")
    data = {"id": "r1", "branches": ["origin/b/10", "origin/c/11"],
            "cards": [{"card": 10, "branch": "b/10", "sha": SHA, "builder": "b", "files": ["apps/web/a.tsx"],
                       "walk": "once"}]}
    result = preview.run_once(config(), data, root=tmp_path)
    assert "--branch origin/b/10 --branch origin/c/11" in str(ran[0])
    assert result["cards"] == [{"card": 10, "branch": "b/10", "builder": "b", "mode": "once", "checks": {
        "revision": {"ok": True, "detail": f"the stack at {COMMIT} holds origin/b/10 at 9d0105f0f6"},
        "sign-in": {"ok": True, "detail": "signed in as the student test account"},
        "route": {"ok": True, "detail": "http://127.0.0.1:4160/x answers 200"},
        "data": {"ok": True, "detail": "the test data serves the step"}}, "sha": SHA,
        "guide": "ready", "url": "http://127.0.0.1:4160/x", "state": "ready", "reason": "", "ready_seconds": 20,
        "walk": "pass"}]
    assert result["startup_seconds"] == 10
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
        stdout = "preview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": true, \"commit\": \"5681dc2d2a\"}\n"

    def agent(config, role, prompt, root, report, parse):
        if role == "walker":
            raise Killed  # the run ends here, before any result of its own
        return guide(url="http://127.0.0.1:4160/onboarding")

    monkeypatch.setattr(preview.subprocess, "run", lambda *a, **kw: Done())
    monkeypatch.setattr(preview, "agent", agent)
    cfg = config()
    step(cfg, [done(10)])
    with pytest.raises(Killed):
        preview.run(cfg)
    ping = (f"#10 (builder-9/10) is open at its changed screen on {HERE}: http://127.0.0.1:4160/onboarding"
            + checked("builder-9/10", "http://127.0.0.1:4160/onboarding")
            + "; stack up in 10 s, screen ready 20 s after the run began")
    assert step(cfg, [], now=1100.0) == [f"preview: {ping}; pinged @ana-gh on #77"]
    assert world["sent"] == [(77, f"@ana-gh preview: {ping} (from lead)")]
    assert "#10's guide: ready http://127.0.0.1:4160/onboarding" in capsys.readouterr().out  # preview-run.log
    assert step(cfg, [], now=1200.0) == []  # pinged once, and the request waits on for its walk
    request = {"id": next(iter(wait.read_json(preview.state_file(cfg), {})["asked"]))}  # the run took it
    whole = {"preview": {"web": "http://127.0.0.1:4160", "ready": True}, "error": "",
             "cards": [{"card": 10, "branch": "builder-9/10", "builder": "builder-9", "mode": "once",
                        "state": "ready", "url": "http://127.0.0.1:4160/onboarding", "walk": "pass"}]}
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
        {"card": 10, "branch": "builder-9/10", "builder": "builder-9", "mode": "", "state": "ready", "url": "u"}]})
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


def test_4364_a_card_whose_guide_set_up_no_screen_is_blocked_and_says_why_once(monkeypatch):
    """Regression, card #4364, revised: #3868's and #4229's guides set up no screen, since the stack lacked their
    branches, and each pinged the person as "on the stack", four times, with nothing to look at. Such a card is now
    blocked: the person hears "Preview blocked" and the reason, once, and never that the screen is open."""
    pinged = []
    monkeypatch.setattr(preview, "ping", lambda config, lead, person, sentence: pinged.append(sentence) or "; pinged")
    result = {"preview": {"web": "http://w", "ready": True}, "error": "", "cards": [
        {"card": 3868, "branch": "b/3868", "builder": "b", "mode": "", "state": "blocked",
         "reason": "the stack skipped origin/b/3868: it conflicts with what the stack already holds"},
        {"card": 10, "branch": "b/10", "builder": "b", "mode": "", "state": "sign-in", "url": "u"}]}
    told = []
    lines = preview.finish(config(), "lead", "ana", HERE, result, told)
    assert lines == [f"preview: Preview blocked: #3868 (b/3868) on {HERE}: the stack skipped origin/b/3868: it "
                     "conflicts with what the stack already holds; pinged",
                     f"preview: #10 (b/10) waits on a sign-in for you on {HERE}: u; pinged"]
    assert preview.finish(config(), "lead", "ana", HERE, result, told) == [] and len(pinged) == 2


def run_card(monkeypatch, tmp_path, shown, card=None, found=None):
    """Run one request's run_once with a stack whose preview line is `shown`, recording which agents ran."""
    ran = []

    class Done:
        returncode, stderr = 0, ""
        stdout = "preview: " + json.dumps(shown) + "\n"

    monkeypatch.setattr(preview.subprocess, "run", lambda *a, **kw: Done())
    monkeypatch.setattr(preview, "agent", lambda config, role, prompt, root, report, parse:
                        ran.append(role) or ((found or guide()) if role == "guide" else "pass"))
    card = card or {"card": 4416, "branch": "builder-2/4416", "sha": SHA, "builder": "builder-2",
                    "files": ["apps/web/a.tsx"], "walk": "once"}
    result = preview.run_once(config(), {"id": "r1", "branches": [f"origin/{card['branch']}"], "cards": [card]},
                              root=tmp_path)
    return result, ran


@pytest.mark.parametrize("shown,holds,why", [
    ({"skipped": [{"branch": "origin/builder-2/4416", "reason": "it conflicts with what the stack already holds"}],
      "held": [], "commit": COMMIT}, (0, ""),
     "the stack skipped origin/builder-2/4416: it conflicts with what the stack already holds"),
    ({"held": ["origin/builder-96/4299"], "commit": COMMIT}, (0, ""), "the stack does not hold origin/builder-2/4416"),
    ({"held": ["origin/builder-2/4416"], "commit": COMMIT}, (1, ""),
     f"the stack at {COMMIT} does not hold origin/builder-2/4416 at 9d0105f0f6, the revision its done line asked for"),
    ({"held": ["origin/builder-2/4416"]}, (0, ""),
     "the stack's preview line names no commit, so its revision can't be confirmed"),
])
def test_4416_a_stack_without_the_branch_or_revision_asked_for_is_blocked_and_never_ready(
        world, monkeypatch, tmp_path, shown, holds, why):
    """Records, request 702ee6df0edf: the stack skipped builder-2/4416, the branch asked for, and its guide still
    reported ready; #3868's and #4229's walks ran on stacks that lacked their branches. Such a card is blocked, with
    the reason, and neither the guide nor the walker runs."""
    world["holds"] = holds
    result, ran = run_card(monkeypatch, tmp_path, dict(shown, web="http://127.0.0.1:4160", ready=True))
    card = result["cards"][0]
    assert card["state"] == "blocked" and card["reason"] == why and card["checks"]["revision"]["ok"] is False
    assert ran == [] and "guide" not in card and "walk" not in card
    lines = preview.finish(config(), "lead", "ana", HERE, result)
    assert lines == [f"preview: Preview blocked: #4416 (builder-2/4416) on {HERE}: {why}; pinged @ana-gh on #77"]
    assert "is open" not in lines[0]


def test_a_stack_that_did_not_start_is_blocked_for_the_cards_asked(world, monkeypatch, tmp_path):
    """Records: two runs ended when the stack's migrate step failed; the person heard nothing. They hear that the
    preview is blocked for the cards they asked, and why."""
    result, ran = run_card(monkeypatch, tmp_path, {"web": "http://127.0.0.1:4160", "ready": False})
    assert result["asked"] == [4416] and ran == []
    lines = preview.finish(config(), "lead", "ana", HERE, result)
    assert lines[0].startswith(f"preview: Preview blocked for #4416: the stack on {HERE} did not start: ")
    assert lines[0].endswith("; pinged @ana-gh on #77")


def test_holds_asks_git_whether_the_stack_commit_holds_the_revision(tmp_path):
    """The revision check against a real repository: the stack's merge holds the branch's commit, an older stack does
    not, and a commit git doesn't know is an error, not a yes."""
    import subprocess

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    old = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "the card")
    new = git("rev-parse", "HEAD")
    assert preview.holds(tmp_path, new, new, "b/1")[0] == 0
    assert preview.holds(tmp_path, old, new, "b/1")[0] == 1
    assert preview.holds(tmp_path, new, "0" * 40, "b/1")[0] not in (0, 1)


def test_the_guide_report_gives_its_state_account_and_data():
    report = ("guide: ready http://127.0.0.1:4160/student?view=setup\naccount: the berkeley student\n"
              "data: missing course materials: the fixture uploads none\nopened /student\n")
    assert preview.guide_of(report) == guide(url="http://127.0.0.1:4160/student?view=setup",
                                             account="the berkeley student", data="missing",
                                             missing="course materials: the fixture uploads none")
    assert preview.guide_of("guide: blocked the screen shows the old code\n")["why"] == "the screen shows the old code"
    assert preview.guide_of("guide: sign-in http://w/start\n")["account"] == ""
    assert preview.guide_of("guide: not-ready http://w\n") is None  # what #3868's guide wrote: no screen


@pytest.mark.parametrize("found,state,why,walked", [
    (guide(data="missing", missing="course materials"), "blocked", "the test data lacks course materials", []),
    (guide(why="the screen shows the old code", state="blocked", url=""), "blocked", "the screen shows the old code",
     []),
    (guide(state="sign-in", url="http://127.0.0.1:4160/start", account=""), "sign-in", "", ["walker"]),
    (guide(account="", data=""), "ready", "", ["walker"]),
])
def test_a_card_is_ready_only_when_the_guide_shows_the_step_and_no_check_fails(
        world, monkeypatch, tmp_path, found, state, why, walked):
    """Records: 9 of the 12 failed walks were sign-in, test data or an integration off, on screens the guide called
    ready. Before the person is asked to look, the sign-in, route and data checks run; a failed data or route check,
    or a guide that says blocked, blocks the card and no walk runs on it."""
    result, ran = run_card(monkeypatch, tmp_path, {"web": "http://127.0.0.1:4160", "ready": True, "commit": COMMIT,
                                                   "held": ["origin/builder-2/4416"]}, found=found)
    card = result["cards"][0]
    assert (card["state"], card["reason"]) == (state, why) and ran == ["guide"] + walked
    assert list(card["checks"]) == ["revision", "sign-in", "route", "data"]
    line = preview.finish(config(), "lead", "ana", HERE, result)[0]
    assert ("Preview blocked" in line) == (state == "blocked")
    if state == "ready":  # a check it could not make is said, not passed over
        assert "the guide named no account" in line and "did not say whether the test data serves the step" in line


def test_a_route_that_answers_404_blocks_the_card(world, monkeypatch, tmp_path):
    """Records: #4416's and #4432's dev routes answered Page not found on the stack's production build."""
    monkeypatch.setattr(preview, "route", lambda url: {"ok": False, "detail": f"{url} answers 404"})
    result, ran = run_card(monkeypatch, tmp_path, {"web": "http://w", "ready": True, "commit": COMMIT},
                           found=guide(url="http://127.0.0.1:4160/dev/library"))
    assert result["cards"][0]["reason"] == "http://127.0.0.1:4160/dev/library answers 404" and ran == ["guide"]


def test_the_route_check_asks_the_address_itself():
    """The route check against a real local server: a page passes, so does one that wants a session; Page not
    found, a server error and a closed port fail."""
    import http.server
    import threading

    class Pages(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response({"/ok": 200, "/private": 401, "/broken": 500}.get(self.path, 404))
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    web = f"http://127.0.0.1:{server.server_port}"
    try:
        assert preview.route(f"{web}/ok") == {"ok": True, "detail": f"{web}/ok answers 200"}
        assert preview.route(f"{web}/private")["ok"] is True
        assert preview.route(f"{web}/dev/library") == {"ok": False, "detail": f"{web}/dev/library answers 404"}
        assert preview.route(f"{web}/broken")["ok"] is False
    finally:
        server.shutdown()
        server.server_close()
    assert preview.route(f"{web}/ok")["ok"] is False  # nothing answers now
    assert preview.route("")["ok"] is None


def test_startup_and_the_time_until_the_screen_is_ready_are_kept_apart(world, monkeypatch, tmp_path):
    """Records: the stack answered in a median 37 s, and the guide's screen came a median 157 s after the run began;
    only the stack's own seconds were kept. Both are kept, apart, and the person's line names both."""
    ticks = iter([0, 37, 157, 200, 210, 220])
    monkeypatch.setattr(preview, "clock", lambda: next(ticks))
    result, ran = run_card(monkeypatch, tmp_path, {"web": "http://w", "ready": True, "commit": COMMIT,
                                                   "seconds": 35})
    assert result["startup_seconds"] == 37 and result["cards"][0]["ready_seconds"] == 157
    assert result["preview"]["seconds"] == 35  # the stack's own count stays beside it
    line = preview.finish(config(), "lead", "ana", HERE, result)[0]
    assert "; stack up in 37 s, screen ready 2 min 37 s after the run began; pinged" in line
    blocked, _ = run_card(monkeypatch, tmp_path, {"web": "http://w", "ready": True, "commit": COMMIT},
                          found=guide(data="missing"))
    assert "ready_seconds" not in blocked["cards"][0]  # a blocked screen never counts as ready


MAP = """# Student

```toml
journey = "student"

[[steps]]
id = "student.sources"
name = "Sources step"
route = "/student?view=setup&step=sources"
start_as = "maya-at-sources"
files = ["apps/web/src/sources/**"]

[[steps]]
id = "student.calendar"
name = "Calendar"
files = ["apps/web/src/calendar/**"]
```
"""
SIGN_IN = "http://localhost:3000/as/{persona}?to={route}"


def mapped(tmp_path, sign_in=SIGN_IN):
    """A config whose repo, `tmp_path`, holds a journey map of two steps; one names its route and persona."""
    (tmp_path / "journeys").mkdir(exist_ok=True)
    (tmp_path / "journeys" / "student.md").write_text(MAP, newline="\n")
    cfg = config()
    cfg["journeys"] = {"dir": "journeys", **({"sign_in": sign_in} if sign_in else {})}
    return cfg


def test_a_card_starts_at_the_journey_step_its_change_touches(world, monkeypatch, tmp_path):
    """4.3.2: a card whose change feeds a mapped step sends that step's route, persona and sign-in link, moved onto
    the stack's own address, to the guide, and the persona, its saved progress, to the command's `{fixture}`."""
    cfg = mapped(tmp_path)
    cfg["preview"]["command"] = COMMAND + " --fixture {fixture}"
    world["files"] = ["apps/web/src/sources/list.tsx"]
    preview.step(cfg, "lead", "ana", tmp_path, [done(10)], now=1000.0)
    card = queued(cfg)["cards"][0]
    assert card["step"] == {"id": "student.sources", "name": "Sources step", "persona": "maya-at-sources",
                            "route": "/student?view=setup&step=sources",
                            "link": "http://localhost:3000/as/maya-at-sources?to=/student%3Fview%3Dsetup%26step%3D"
                                    "sources"}
    ran, prompts = [], []

    class Done:
        returncode, stderr = 0, ""
        stdout = "preview: {\"web\": \"http://127.0.0.1:4160\", \"ready\": true, \"commit\": \"5681dc2d2a\"}\n"

    monkeypatch.setattr(preview.subprocess, "run", lambda command, env=None, **kw: ran.append(f"{command} {env}")
                        or Done())
    monkeypatch.setattr(preview, "agent", lambda config, role, prompt, root, report, parse:
                        prompts.append(prompt) or guide() if role == "guide" else "pass")
    result = preview.run_once(cfg, queued(cfg), root=tmp_path)
    assert "--fixture maya-at-sources" in ran[0]
    assert ("Start at Journey step `student.sources` (Sources step): open http://127.0.0.1:4160/as/maya-at-sources?"
            "to=/student%3Fview%3Dsetup%26step%3Dsources, which signs in as the test persona `maya-at-sources`") \
        in prompts[0]
    line = preview.finish(cfg, "lead", "ana", HERE, result)[0]
    assert "; at Journey step student.sources as maya-at-sources" in line


def test_a_step_the_map_names_no_route_or_persona_for_is_said_and_the_guide_finds_it_as_before(world, tmp_path):
    cfg = mapped(tmp_path)
    world["files"] = ["apps/web/src/calendar/week.tsx"]
    preview.step(cfg, "lead", "ana", tmp_path, [done(10)], now=1000.0)
    step = queued(cfg)["cards"][0]["step"]
    assert step["note"] == "the journey map names no route and no persona (`start_as`) for step student.calendar"
    assert preview.step_text(step, "http://w").startswith("No Journey step to start at: the journey map names no ")
    assert preview.step_said(step).startswith("; journey: the journey map names no route")
    assert preview.journey_step(config(), tmp_path, ["x"]) == {}  # no map: as before
    assert preview.journey_step(cfg, tmp_path, ["apps/backend/a.py"])["note"].startswith("no built step")
    assert preview.command_line("start {branches} --fixture {fixture}", ["a"], []) == "start a"


def test_preview_step_opens_one_step_on_the_stack_this_computer_last_ran(world, monkeypatch, tmp_path, capsys):
    """4.3.2: the person asks for one step by its id and gets its link on the running stack, as its persona, with
    the revision the stack runs; a stack that stopped answering is blocked."""
    cfg = mapped(tmp_path)
    monkeypatch.setattr(preview.cli, "repo_root", lambda: tmp_path)
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    args = type("Args", (), {"id": "student.sources", "open": True})
    assert preview.open_step(cfg, args) == 0
    assert "No preview stack has run on this computer; on the app's own address: http://localhost:3000/as/" \
        in capsys.readouterr().out
    preview.keep_result("demo", {"id": "r1"}, {"preview": {"web": "http://127.0.0.1:4160", "ready": True,
                                                           "commit": COMMIT, "held": ["origin/b/10"]}, "cards": []})
    asked = []
    monkeypatch.setattr(preview, "route", lambda url: asked.append(url) or {"ok": True, "detail": f"{url} answers 200"})
    assert preview.open_step(cfg, args) == 0
    out = capsys.readouterr().out
    assert f"The preview stack at http://127.0.0.1:4160 runs {COMMIT}, holding origin/b/10." in out
    assert "Open http://127.0.0.1:4160/as/maya-at-sources?to=/student%3Fview" in out
    assert asked == ["http://127.0.0.1:4160/student?view=setup&step=sources"]
    assert opened[-1].startswith("http://127.0.0.1:4160/as/maya-at-sources")
    monkeypatch.setattr(preview, "route", lambda url: {"ok": False, "detail": f"{url} does not answer"})
    assert preview.open_step(cfg, args) == 1 and "Preview blocked: " in capsys.readouterr().out
    with pytest.raises(preview.cli.ColonyError, match="'student.source' is no step of the map"):
        preview.open_step(cfg, type("Args", (), {"id": "student.source", "open": False}))


def owed(cfg):
    return wait.read_json(preview.state_file(cfg), {}).get("owed") or {}


def test_a_card_the_person_was_away_for_is_saved_and_goes_on_the_stack_once_they_are_back(world):
    """4.3.4: away, a done screen card is saved with its revision instead of lost, and nothing is asked; back, one
    request holds it, once, and it stays saved until the person's own word."""
    cfg = config()
    world["away"] = "they said they are away"
    lines = step(cfg, [done(10)])
    assert lines == ["preview: #10 stays off the local stack: the person counts as away, since they said they are "
                     "away; saved for their return"]
    assert queued(cfg) is None and owed(cfg)["10"]["sha"] == SHA
    assert preview.owed_lines(cfg)[1] == ("- #10 (builder-9/10 at 9d0105f0f6): it goes on the local stack at the "
                                          "lead's next pass; then `colony preview looked 10 pass` or `fail`")
    assert step(cfg, [], now=1100.0) == []  # still away: nothing asked
    world["away"] = ""
    lines = step(cfg, [], now=1200.0)
    assert lines == ["preview: the person is back: #10, saved while they were away, go on the local stack again",
                     "preview: #10 go on the local stack here, with 1 branches"]
    assert [(c["card"], c["sha"], c["walk"]) for c in queued(cfg)["cards"]] == [(10, SHA, "")]
    assert step(cfg, [], now=1300.0) == [] and "10" in owed(cfg)  # asked once, and still saved


def test_the_screen_opens_for_the_saved_card_and_only_the_persons_word_takes_it_off(world, monkeypatch, tmp_path,
                                                                                    capsys):
    """4.3.4: a walk that passes never counts as the person's look: the card stays saved with the address to open
    until `colony preview looked`, which keeps their verdict with the revision and as their look at the step."""
    cfg = mapped(tmp_path)
    world["files"] = ["apps/web/src/sources/list.tsx"]
    world["away"] = "it is 23:10 here, inside their quiet hours, 23:00-08:00"
    preview.step(cfg, "lead", "ana", tmp_path, [done(10)], now=1000.0)
    world["away"] = ""
    preview.step(cfg, "lead", "ana", tmp_path, [], now=1100.0)
    request = {"id": next(iter(wait.read_json(preview.state_file(cfg), {})["asked"]))}
    preview.keep_result("demo", request, {"preview": {"web": "http://w", "ready": True}, "error": "", "cards": [
        {"card": 10, "branch": "builder-9/10", "builder": "builder-9", "sha": SHA, "mode": "once", "state": "ready",
         "url": "http://w/student", "walk": "pass", "step": queued(cfg)["cards"][0]["step"]}]})
    preview.step(cfg, "lead", "ana", tmp_path, [], now=1200.0)
    assert owed(cfg)["10"]["url"] == "http://w/student"  # the walk passed, and it waits on for the person
    assert preview.owed_lines(cfg)[1].startswith("- #10 (builder-9/10 at 9d0105f0f6, Journey step student.sources): "
                                                 "open http://w/student;")
    from colony import journeys

    monkeypatch.setattr(journeys, "runs_folder", lambda config: tmp_path / "runs")

    assert preview.looked(cfg, type("Args", (), {"card": "#10", "result": "pass"})) == 0
    assert capsys.readouterr().out == ("Your look at #10 (builder-9/10 at 9d0105f0f6): pass, kept; off the saved "
                                       "list; Journey step student.sources's look is pass\n")
    assert owed(cfg) == {} and preview.owed_lines(cfg) == []
    assert journeys.read_walks(cfg)["student.sources"]["look"]["result"] == "pass"
    assert wait.read_json(preview.state_file(cfg), {})["looked"]["10"]["sha"] == SHA
    with pytest.raises(preview.cli.ColonyError, match="#11 has no preview"):
        preview.looked(cfg, type("Args", (), {"card": "11", "result": "fail"}))


def test_a_screen_that_opens_once_the_person_left_is_saved_and_a_batched_card_waits_on_the_integration_branch(world):
    cfg = config()
    step(cfg, [done(10)])
    request = {"id": next(iter(wait.read_json(preview.state_file(cfg), {})["asked"]))}
    preview.keep_result("demo", request, {"preview": {"web": "http://w", "ready": True}, "error": "", "cards": [
        {"card": 10, "branch": "builder-9/10", "builder": "builder-9", "sha": SHA, "mode": "", "state": "sign-in",
         "url": "http://w/start"}]})
    world["away"] = "they said they are away"
    lines = step(cfg, [], now=1100.0)
    assert lines[-1] == "preview: #10's screen at http://w/start is saved for the person's return: they said they are away"
    assert owed(cfg)["10"]["asked"] is True  # the screen is open already: no second request on return
    world["away"] = "they said they are away"
    step(cfg, [done(11)], now=1200.0)
    world["batched"].add("builder-9/11")
    world["away"] = ""
    assert step(cfg, [], now=1300.0) == []  # #11's batch took it: nothing to put on the stack
    assert "its batch took it, so look on the integration branch (`colony try`)" in preview.owed_lines(cfg)[2]
    world["checks"] = ("later", "once")
    step(cfg, [done(12)], now=1400.0)
    assert "12" not in owed(cfg)  # screen checks `later` are the batch's later list, not an absence


def test_a_note_is_kept_with_the_revision_and_the_next_revision_answers_it_at_the_same_state(world, monkeypatch,
                                                                                              tmp_path, capsys):
    """4.3.3: the person's note on a preview is kept with the commit and address they were shown and reaches the
    card's builder on the card; the card's next revision carries it, its guide opens the same state, and the line to
    the person names the note and both commits."""
    cfg = mapped(tmp_path)
    world["files"] = ["apps/web/src/sources/list.tsx"]
    preview.step(cfg, "lead", "ana", tmp_path, [done(10)], now=1000.0)
    request = {"id": next(iter(wait.read_json(preview.state_file(cfg), {})["asked"]))}
    preview.keep_result("demo", request, {"preview": {"web": "http://w", "ready": True}, "error": "", "cards": [
        {"card": 10, "branch": "builder-9/10", "builder": "builder-9", "sha": SHA, "mode": "", "state": "ready",
         "url": "http://127.0.0.1:4160/student?view=setup", "step": queued(cfg)["cards"][0]["step"]}]})
    preview.step(cfg, "lead", "ana", tmp_path, [], now=1100.0)
    world["sent"].clear()
    args = type("Args", (), {"card": "10", "text": "the  save button is hidden on a phone", "person": "ana"})
    assert preview.note(cfg, args) == 0
    assert capsys.readouterr().out == ("Your note on #10: kept with 9d0105f0f6 at http://127.0.0.1:4160/student?view="
                                       "setup, and sent to builder-9 on the card\n")
    assert world["sent"] == [(10, "for builder-9: the person's note on #10's preview at 9d0105f0f6, http://127.0.0.1:"
                                  "4160/student?view=setup: the save button is hidden on a phone. Revise it and post "
                                  "done again; the next preview opens there (from ana)")]
    monkeypatch.setattr(preview, "tip", lambda root, branch: "aaaabbbbcccc")
    preview.step(cfg, "lead", "ana", tmp_path, [done(10).replace("passed", "passed again")], now=1200.0)
    card = queued(cfg)["cards"][-1]
    assert card["answers"] == [{"text": "the save button is hidden on a phone", "sha": SHA,
                                "url": "http://127.0.0.1:4160/student?view=setup"}]
    prompts = []

    class Done:
        returncode, stderr = 0, ""
        stdout = "preview: {\"web\": \"http://127.0.0.1:5000\", \"ready\": true, \"commit\": \"5681dc2d2a\"}\n"

    monkeypatch.setattr(preview.subprocess, "run", lambda *a, **kw: Done())
    monkeypatch.setattr(preview, "agent", lambda config, role, prompt, root, report, parse:
                        prompts.append(prompt) or guide() if role == "guide" else "pass")
    result = preview.run_once(cfg, {"id": "r2", "branches": ["origin/builder-9/10"], "cards": [card]}, root=tmp_path)
    assert ('- on 9d0105f0f6, at http://127.0.0.1:5000/student?view=setup: "the save button is hidden on a phone"'
            in prompts[0])
    line = preview.finish(cfg, "lead", "ana", HERE, result)[0]
    assert ('; answers your note on 9d0105f0f6: "the save button is hidden on a phone" (was 9d0105f0f6, now '
            'aaaabbbbcc)') in line
    preview.step(cfg, "lead", "ana", tmp_path, [done(10).replace("passed", "passed a third time")], now=1300.0)
    assert "answers" not in queued(cfg)["cards"][-1]  # answered once
    with pytest.raises(preview.cli.ColonyError, match="#11 has no preview"):
        preview.note(cfg, type("Args", (), {"card": "11", "text": "x", "person": "ana"}))
