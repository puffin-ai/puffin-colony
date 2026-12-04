"""Tests for `colony dashboard`: the page's sections from a fixture team and plan, what needs the person first with a
stuck prompt on top, helpers gone past GONE_AFTER folded into one Gone line, a lead with nothing live as one grey line,
the page refreshing in place, no usage fetch and no model call while it runs, GitHub read at most once a minute, and
an idle server that costs nothing."""
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from colony import boot, capacity, cli, dashboard, decisions, presence, progress, watch

CONFIG = {"project": {"name": "demo", "repo": "acme/demo"}, "accounts": {}, "safety": {"merge_into": ["dev"]}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(cli.NO_REFRESH_ENV, "")  # noted, so the Reader's own setting is undone after the test
    monkeypatch.delenv(cli.NO_REFRESH_ENV)
    monkeypatch.setattr(capacity, "HELD_ONLY", False)  # undone after the test too
    return tmp_path


def noon() -> float:
    """12:00 today here, so nothing in a test crosses midnight."""
    return dashboard.midnight(time.time()) + 12 * 3600


def fixture_team(monkeypatch, now: float) -> dict:
    """A lead with a working helper, a helper stuck on a Bash prompt, a helper gone 20 minutes and one gone 2 hours, a
    live lead with nothing live, and a host on another computer as GitHub shows them; board cards, a merged pull
    request, and the orchestrator's plan: one group running, one done today, one queued and one drafted; two pending
    decisions and one answered. Returns the GitHub readings, each as (the reader's time, the source)."""
    statuses = [
        presence.Status("serdar-web-lead", "lead", person="serdar", computer="pc-2", account="team", at=now - 60,
                        watch={"intent": "waiting", "why": "its helpers", "since": now - 600,
                               "agents": [{"what": "plan", "started": now - 60, "last": now - 10},
                                          {"what": "review", "started": now - 60, "last": now - 10}]}),
        presence.Status("builder-1", "helper", lead="serdar-web-lead", computer="pc-2", account="team", at=now - 60,
                        watch={"intent": "working", "why": "#41", "since": now - 900,
                               "report": "the login form passes its tests", "reported_at": now - 120,
                               "agents": [{"what": "read the docs", "started": now - 300, "last": now - 30}]}),
        presence.Status("builder-5", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 60,
                        waiting="Bash", waiting_since=now - 600, watch={"intent": "working", "why": "#42"}),
        presence.Status("builder-8", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 20 * 60,
                        watch={"intent": "working", "why": "#43"}),
        presence.Status("builder-9", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 2 * 3600,
                        watch={"intent": "working", "why": "#44", "report": "an old report",
                               "reported_at": now - 2 * 3600}),
        presence.Status("serdar-idle-lead", "lead", person="serdar", computer="pc-2", at=now - 60,
                        watch={"intent": "waiting", "why": "the person", "since": now - 600}),
        presence.Status("host-pc-2", "host", person="serdar", computer="pc-2", at=now - 60,
                        host={"os": "linux", "cores": 8, "load": 12.0, "free_memory_gb": 3.5, "max_helpers": 2,
                              "open_now": 0, "busy": True, "why": ["load 12.0 on 8 cores"],
                              "helpers": ["builder-1", "builder-2", "builder-3"]}),
    ]
    reads = []

    def statuses_now(config, at):
        reads.append((CLOCK[0], "statuses"))
        return statuses, ""

    def cards_or_note(config):
        reads.append((CLOCK[0], "cards"))
        return [progress.Card(41, "login form on phones", "In progress", "builder-1", "serdar-web-lead",
                              predicted=30, started=now - 900),
                progress.Card(42, "password reset mail", "In progress", "builder-5", "serdar-web-lead"),
                progress.Card(40, "login form", "Done", "builder-1", "serdar-web-lead"),
                progress.Card(45, "remember me", "To do", "", "serdar-web-lead")], None

    def merged_today(config, at):
        reads.append((CLOCK[0], "merged"))
        return [{"number": 7, "title": "dark mode switch", "base": "dev", "at": now - 1800}]
    monkeypatch.setattr(watch, "statuses_now", statuses_now)
    monkeypatch.setattr(progress, "cards_or_note", cards_or_note)
    monkeypatch.setattr(dashboard, "merged_today", merged_today)
    boot.write_plan(CONFIG, "serdar-orchestrator", {
        "request": "ship the login form", "lead": "serdar-orchestrator", "shape": "orchestrator", "groups": [
            {"name": "web", "folders": ["web/"], "done": ["it works"], "helpers": 2, "started": now - 3600,
             "lead": "serdar-web-lead"},
            {"name": "api", "folders": ["api/"], "done": ["it works"], "helpers": 1, "started": now - 7200,
             "done_at": now - 600, "lead": "serdar-api-lead"},
            {"name": "docs", "folders": ["docs/"], "done": ["it says so"], "helpers": 1, "queued": now - 3600},
            {"name": "mobile", "folders": ["mobile/"], "done": ["it fits"], "helpers": 1, "draft": True}]})
    decisions.record(CONFIG, kind="ask", question="spend $5 on a test run", default="no", status=decisions.PENDING,
                     lead="serdar-web-lead", options=["yes", "no"], issue=99)
    decisions.record(CONFIG, kind="stop", question="merge dev into main", default="wait", status=decisions.PENDING,
                     lead="serdar-web-lead")
    decisions.record(CONFIG, kind="scope", question="keep the old login page", default="no",
                     status=decisions.ANSWERED, lead="serdar-web-lead", answer="no, drop it")
    return reads


CLOCK = [0.0]  # the reader's time now, which the GitHub stubs note


def built(reader: dashboard.Reader, start: float, minutes: int) -> str:
    """The page after a reload every 10 seconds for `minutes`, more often than an open browser tab asks for it."""
    page = ""
    for step in range(minutes * 6 + 1):
        CLOCK[0] = start + step * 10
        reader.clock = lambda: CLOCK[0]
        page = reader.html()
    return page


def part(page: str, ident: str) -> str:
    """The section of the page with this id, up to the next section."""
    start = page.index(f'id="{ident}"')
    end = page.find("<section", start)
    return page[start:end if end > 0 else len(page)]


def test_the_page_shows_needs_first_then_leads_tiles_plan_and_lists(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    order = ['class="counts"', 'id="needs"', 'id="building"', 'id="power"', 'id="plan"', 'id="done"', 'id="queued"',
             'id="decided"', 'id="status-text"']
    assert [page.index(mark) for mark in order] == sorted(page.index(mark) for mark in order)
    assert f"Colony {dashboard.__version__}" in page and "acme/demo" in page
    assert '<b>3</b><span>Leads live' not in page and '<b>2</b><span>Leads live</span>' in page  # web and idle
    assert '<b>2</b><span>Cards in flight</span>' in page and '<b>1</b><span>Cards to do</span>' in page
    power = part(page, "power")
    assert "pc-2" in power and "12.0 on 8 cores" in power and "3 of 2" in power
    assert '<span class="flag">busy</span>' in power  # busy, and past its helper cap
    assert "<li>builder-1 · team</li>" in power  # which session runs on that computer, on which account
    building = part(page, "building")
    assert "serdar-web-lead" in building and '<div class="group">web</div>' in building
    assert "builder-1" in building and "#41 login form on phones" in building
    assert 'href="https://github.com/acme/demo/issues/41"' in building
    assert '<span class="state working">working</span>' in building
    assert "1 done · 2 in flight · 1 left" in building and "<li>it works</li>" in building
    assert "pc-2 · team · 1 agent" in building and "of 30 min predicted" in building
    assert '<div class="small">3 helpers · 2 agents · started' in building  # builder-9, gone 2 h, is not counted
    assert 'title="Last report 5 min ago: the login form passes its tests"' in building  # 2 min before, read 3 on
    plan = part(page, "plan")
    assert "ship the login form" in plan and '<span class="state queued">queued</span>' in plan
    assert '<span class="state draft">draft</span>' in plan and '<span class="state done">done</span>' in plan
    done, queued = part(page, "done"), part(page, "queued")
    assert 'href="https://github.com/acme/demo/pull/7"' in done and "#7 dark mode switch" in done
    assert done.index("Group api done") < done.index("#7 dark mode switch")  # newest first
    assert "Group docs" in queued and "place 1 of 1: waits for a lead slot" in queued
    assert "keep the old login page" in part(page, "decided") and "no, drop it" in part(page, "decided")
    assert str(home) not in page  # no path on this computer


def test_needs_you_puts_a_stuck_prompt_first_then_the_rest_oldest_first(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    needs = part(page, "needs")
    assert '<section class="needs on" id="needs">' in page and '<span class="n">4</span>' in needs
    lines = re.findall(r'<li class="need[^"]*">.*?</li>', needs)
    assert [re.search(r'class="tag[^"]*">(\w+)', line)[1] for line in lines] == ["Stuck", "Question", "Merge", "Draft"]
    stuck = lines[0]
    assert 'class="need stuck"' in stuck and "builder-5 waits on a Bash prompt" in stuck
    assert "#42 password reset mail" in stuck and "Answer it in builder-5&#x27;s window on pc-2" in stuck
    assert "spend $5 on a test run" in lines[1] and 'href="https://github.com/acme/demo/issues/99"' in lines[1]
    assert "Options: yes · no" in lines[1] and "<code>colony answer D1 &quot;&lt;your words&gt;&quot;</code>" in lines[1]
    assert "<code>colony plan approve mobile" in lines[3]
    assert '<span class="state stuck">stuck</span>' in part(page, "building")  # stuck on its lead's card too
    assert '<div class="count act"><b>4</b><span>Needs you</span>' in page


def test_nothing_waits_says_so_in_neutral_colours(home, monkeypatch):
    now = noon()
    view = dashboard.View("demo", "acme/demo", now)
    page = dashboard.render(view)
    assert 'class="needs" id="needs"' in page and "Nothing waits on you." in page and "act" not in part(page, "needs")


def test_a_helper_gone_past_30_minutes_shows_only_in_the_folded_gone_line(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    building = part(page, "building")
    gone = building[building.index('<details class="fold" id="gone">'):]
    cards = building[:building.index('<details class="fold" id="gone">')]
    assert "<summary>Gone (1)</summary>" in gone and "builder-9" in gone and "no sign for 2 h 3 min" in gone
    assert page.count("builder-9") == page.count("builder-9", page.index('id="gone"'), page.index('id="power"')) + \
        page[page.index('id="status-text"'):].count("builder-9")  # nowhere else but the folded status text
    assert "builder-9" not in cards and "an old report" not in cards
    assert "builder-8" in cards and '<span class="state gone">gone</span>' in cards  # gone 23 min: still on the card


def test_a_lead_with_nothing_live_is_one_grey_line(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    building = part(page, "building")
    assert '<ul class="quiet"><li>serdar-idle-lead · no live helper, no card</li></ul>' in building
    assert '<span class="name">serdar-idle-lead</span>' not in building


def test_the_page_refreshes_in_place_and_shows_times_in_the_viewers_zone(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    assert 'http-equiv="refresh"' not in page  # no full-page reload
    assert f"setInterval(refresh,{dashboard.REFRESH * 1000})" in page and "replaceWith" in page
    assert "prefers-color-scheme:dark" in page and 'name="viewport"' in page
    assert re.search(r'<time datetime="[^"]+Z" data-at="\d+" data-f="clock">\d\d:\d\d</time>', page)


def test_an_accounts_reset_shows_in_the_viewers_zone(home, monkeypatch):
    now = noon()
    tile = dashboard.Tile("account", "main", "Read 2 min ago", [dashboard.Bar("5h", 34, "34%", reset=now + 3600)])
    page = dashboard.render(dashboard.View("demo", "acme/demo", now, tiles=[tile]))
    assert 'style="width:34%"' in page and "<b>34%</b>" in page
    assert re.search(r'resets <time datetime="[^"]+" data-at="\d+" data-f="zone">\d\d:\d\d UTC</time>', page)


def test_it_fetches_no_usage_runs_no_model_and_reads_github_once_a_minute_at_most(home, monkeypatch):
    now = noon()
    reads = fixture_team(monkeypatch, now)
    marker = home / "usage-ran"
    script = home / "usage.py"
    script.write_text(f"open({str(marker)!r}, 'w').close()\nprint('{{}}')\n")
    (home / "main").mkdir()
    config = {**CONFIG, "accounts": {"main": {"config_dir": str(home / "main"), "person": "serdar",
                                              "usage_command": f"{sys.executable} {script}"}}}
    capacity._readings.clear()
    ran = []
    real_run, real_popen = subprocess.run, subprocess.Popen

    def run(args, *rest, **kw):
        ran.append(args)
        return real_run(args, *rest, **kw)

    class Popen(real_popen):
        def __init__(self, args, *rest, **kw):
            ran.append(args)
            super().__init__(args, *rest, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", Popen)
    monkeypatch.setattr(cli, "refresh_usage", lambda folders: pytest.fail("a usage reading was fetched"))
    page = built(dashboard.Reader(config, clock=lambda: now), now, 10)
    assert '<span class="name">main</span>' in page and "No reading" in page
    assert not marker.exists(), "the usage_command ran"
    assert not [args for args in ran if "claude" in " ".join(map(str, args if isinstance(args, list) else [args]))]
    at = [when for when, _ in reads]
    assert 3 <= len(reads) <= 11 and {source for _, source in reads} == set(dashboard.SOURCES)
    assert all(b - a >= dashboard.GITHUB_EVERY for a, b in zip(at, at[1:])), reads


def test_the_server_answers_on_127_0_0_1_alone_and_costs_nothing_while_idle(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    httpd = dashboard.server(dashboard.Reader(CONFIG, clock=lambda: now), 0)
    port = httpd.server_port
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    thread.start()
    try:
        assert httpd.server_address[0] == "127.0.0.1"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as answer:
            assert answer.status == 200 and b'id="queued"' in answer.read()
            assert "connect-src 'self'" in answer.headers["Content-Security-Policy"]
        forged = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": f"evil.example:{port}"})
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(forged, timeout=10)
        assert refused.value.code == 421
        before, start = time.process_time(), time.monotonic()
        time.sleep(2)
        spent, idle = time.process_time() - before, time.monotonic() - start
        assert spent < 0.01 * idle, f"the idle server used {spent / idle:.1%} of a core"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_port_comes_from_the_flag_then_the_config_and_a_wrong_one_is_refused():
    assert dashboard.port_of(CONFIG) == 7777
    assert dashboard.port_of({**CONFIG, "dashboard": {"port": 8123}}) == 8123
    assert dashboard.port_of({**CONFIG, "dashboard": {"port": 8123}}, 9000) == 9000
    with pytest.raises(cli.ColonyError, match="port is a whole number from 1024 to 65535"):
        dashboard.port_of({**CONFIG, "dashboard": {"port": 80}})
