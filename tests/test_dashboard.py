"""Tests for `colony dashboard`: the page's five sections from a fixture team and plan, no usage fetch and no model
call while it runs, GitHub read at most once a minute, and an idle server that costs nothing."""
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
    """A lead with a working helper and a host on another computer as GitHub shows them, a board card, a merged pull
    request, and the orchestrator's plan: one group running, one done today, one queued and one drafted. Returns the
    GitHub readings, each as (the reader's time, the source)."""
    statuses = [
        presence.Status("serdar-web-lead", "lead", person="serdar", computer="pc-2", at=now - 60,
                        watch={"intent": "waiting", "why": "its helpers", "since": now - 600}),
        presence.Status("builder-1", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 60,
                        watch={"intent": "working", "why": "#41", "since": now - 900,
                               "report": "the login form passes its tests", "reported_at": now - 120}),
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
        return [progress.Card(41, "login form on phones", "In progress", "builder-1", "serdar-web-lead")], None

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
                     lead="serdar-web-lead")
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


def test_the_page_shows_the_five_sections_from_the_team_and_the_plan(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    sections = ["<h2>Power</h2>", "<h2>Building now</h2>", "<h2>Waits on you</h2>", "<h2>Done today</h2>",
                "<h2>Queued</h2>"]
    assert [page.index(title) for title in sections] == sorted(page.index(title) for title in sections)
    power, building, waits, done, queued = (page[page.index(a):page.index(b)] for a, b in
                                            zip(sections, [*sections[1:], "<details>"]))
    assert "Computer pc-2: linux, 8 cores, load 12.0" in power and "helpers 3 of 2" in power
    assert "<li class=over>Computer pc-2" in power  # busy, and past its helper cap
    assert "web, lead serdar-web-lead" in building and "builder-1: working on #41 login form on phones" in building
    assert "Last report 5 min ago: the login form passes its tests" in building  # 2 min before, read 3 min on
    assert "spend $5 on a test run (default: no" in waits and "The draft of group mobile" in waits
    assert "#7 dark mode switch, into dev" in done and "Group api of serdar-orchestrator&#x27;s plan, done" in done
    assert "Group docs of serdar-orchestrator&#x27;s plan, place 1 of 1: it waits for a lead slot" in queued
    assert "<summary>The status page</summary>" in page and "## Helpers" in page
    assert str(home) not in page  # no path on this computer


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
    assert "Account main: no reading" in page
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
            assert answer.status == 200 and b"<h2>Queued</h2>" in answer.read()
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
