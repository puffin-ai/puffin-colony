"""Tests for `colony dashboard`: what needs the person first, with buttons that act; each computer with a tile per
lead and its helpers; a gone lead never shown live, gone helpers folded into one pill, a lead with nothing live as a
grey pill; today's lanes from real times only; the plan with a closed group shown done; POSTs refused without the
page's token or from another origin; a terminal brought up from the cmux ids a pulse saved; and an idle server, no
usage fetch and no model call, with GitHub read at most once a minute."""
import html
import json
import re
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from datetime import UTC, datetime

import pytest

import test_journeys
from colony import board, boot, capacity, cli, dashboard, decisions, journeys, presence, progress, wait, watch
from test_journeys import repo, tracked  # noqa: F401  (fixtures)

CONFIG = {"project": {"name": "demo", "repo": "acme/demo"}, "accounts": {}, "safety": {"merge_into": ["dev"]}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(cli.NO_REFRESH_ENV, "")  # noted, so the Reader's own setting is undone after the test
    monkeypatch.delenv(cli.NO_REFRESH_ENV)
    monkeypatch.setattr(capacity, "HELD_ONLY", False)  # undone after the test too
    monkeypatch.setitem(wait.GITHUB, "max_wait", wait.GITHUB["max_wait"])  # and the Reader's max_wait
    monkeypatch.setattr(presence, "computer", lambda: "pc-2")
    monkeypatch.setattr(decisions, "comment", lambda *a, **k: pytest.fail("a test posted on GitHub"))
    for name in watch.CMUX_ENV.values():
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def noon() -> float:
    """12:00 today here, so nothing in a test crosses midnight."""
    return dashboard.midnight(time.time()) + 12 * 3600


def fixture_team(monkeypatch, now: float, extra: list | None = None) -> list:
    """A lead with a working helper, a helper stuck on a Bash prompt, a helper gone 20 minutes and one gone 2 hours, a
    live lead with nothing live, a lead gone an hour whose helper still works, and a host on another computer, as
    GitHub shows them; board cards, two merged pull requests, and the orchestrator's plan: one group running, one done
    today, one started whose lead was never seen, one queued and one drafted; two pending decisions and one answered.
    Returns the GitHub readings, each as (the reader's time, the source)."""
    statuses = [
        presence.Status("serdar-web-lead", "lead", person="serdar", computer="pc-2", account="team", at=now - 60,
                        watch={"intent": "waiting", "why": "its helpers", "since": now - 600,
                               "agents": [{"what": "plan", "started": now - 60, "last": now - 10},
                                          {"what": "review", "started": now - 60, "last": now - 10}]}),
        presence.Status("builder-1", "helper", lead="serdar-web-lead", computer="pc-2", account="team", at=now - 60,
                        branch="builder-1/41", watch={"intent": "working", "why": "#41", "since": now - 900,
                                                      "report": "the form fits 320 px, tests next",
                                                      "reported_at": now - 120}),
        presence.Status("builder-5", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 60,
                        waiting="Bash", waiting_since=now - 600, watch={"intent": "working", "why": "#42"}),
        presence.Status("builder-8", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 20 * 60,
                        watch={"intent": "working", "why": "#43"}),
        presence.Status("builder-9", "helper", lead="serdar-web-lead", computer="pc-2", at=now - 2 * 3600,
                        watch={"intent": "working", "why": "#44"}),
        presence.Status("serdar-idle-lead", "lead", person="serdar", computer="pc-2", at=now - 60,
                        watch={"intent": "waiting", "why": "the person", "since": now - 600}),
        presence.Status("serdar-old-lead", "lead", person="serdar", computer="pc-2", at=now - 3600,
                        watch={"intent": "working", "why": "the old work", "since": now - 4 * 3600}),
        presence.Status("builder-3", "helper", lead="serdar-old-lead", computer="pc-2", at=now - 60,
                        watch={"intent": "working", "why": "#46"}),
        presence.Status("host-pc-7", "host", person="serdar", computer="pc-7", at=now - 60,
                        host={"os": "linux", "cores": 8, "load": 12.0, "free_memory_gb": 3.5, "max_helpers": 2,
                              "busy": True, "helpers": ["builder-11", "builder-12", "builder-13"]}),
        *(extra or []),
    ]
    reads = []

    def statuses_now(config, at):
        reads.append((CLOCK[0], "statuses"))
        return statuses, ""

    def cards_or_note(config):
        reads.append((CLOCK[0], "cards"))
        return [progress.Card(41, "login form on phones", "In progress", "builder-1", "serdar-web-lead",
                              predicted=30, started=now - 45 * 60),
                progress.Card(42, "password reset mail", "In progress", "builder-5", "serdar-web-lead"),
                progress.Card(40, "login form", "Done", "builder-1", "serdar-web-lead"),
                progress.Card(45, "remember me", "To do", "", "serdar-web-lead"),
                progress.Card(46, "old page", "In progress", "builder-3", "serdar-old-lead"),
                progress.Card(47, "push mail", "To do", "", "serdar-push-lead"),
                progress.Card(48, "api docs", "In progress", "", "serdar-api-lead"),
                progress.Card(49, "chat box", "Done", "", "serdar-chat-lead")], None

    def merged_today(config, at):
        reads.append((CLOCK[0], "merged"))
        return [{"number": 7, "title": "dark mode switch", "base": "dev", "at": now - 1800, "head": "builder-1/40"},
                {"number": 6, "title": "the api batch", "base": "dev", "at": now - 3000,
                 "head": "puffin/batch-2026-12-04-api"}]
    monkeypatch.setattr(watch, "statuses_now", statuses_now)
    monkeypatch.setattr(progress, "cards_or_note", cards_or_note)
    monkeypatch.setattr(dashboard, "merged_today", merged_today)
    boot.write_plan(CONFIG, "serdar-orchestrator", {
        "request": "ship the login form", "lead": "serdar-orchestrator", "shape": "orchestrator", "groups": [
            {"name": "web", "folders": ["web/"], "done": ["it works"], "helpers": 2, "started": now - 3600,
             "lead": "serdar-web-lead"},
            {"name": "api", "folders": ["api/"], "done": ["it works"], "helpers": 1, "started": now - 7200,
             "done_at": now - 600, "lead": "serdar-api-lead"},
            {"name": "push", "folders": ["push/"], "done": ["it sends"], "helpers": 1, "started": now - 1800,
             "lead": "serdar-push-lead"},
            {"name": "chat", "folders": ["chat/"], "done": ["it chats"], "helpers": 1, "started": now - 7200,
             "lead": "serdar-chat-lead"},
            {"name": "docs", "folders": ["docs/"], "done": ["it says so"], "helpers": 1, "queued": now - 3600},
            {"name": "mobile", "folders": ["mobile/"], "done": ["it fits"], "helpers": 1, "draft": True}]})
    asked = [now - 300]  # each decision asked before the reader's now, whatever the hour the test runs
    with monkeypatch.context() as clock:
        clock.setattr(decisions, "time", types.SimpleNamespace(time=lambda: asked[0]))
        decisions.record(CONFIG, kind="ask", question="spend $5 on a test run", default="no",
                         status=decisions.PENDING, lead="serdar-web-lead", options=["yes", "no"], issue=99)
        asked[0] = now - 290
        decisions.record(CONFIG, kind="stop", question="merge dev into main", default="wait",
                         status=decisions.PENDING, lead="serdar-web-lead")
        asked[0] = now - 280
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


def tile(page: str, label: str) -> str:
    """One lead's tile on the floor, by its label."""
    for found in re.findall(r'<div class="lead[^"]*".*?(?=<div class="lead|</div></div></div><div class="machine|'
                            r'</div></div></div></div>)', part(page, "now"), re.S):
        if re.search(rf'<span class="dot [a-z]+"></span>{re.escape(label)}</div>', found):
            return found
    raise AssertionError(f"no tile for {label}")


@pytest.fixture
def page(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    return built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)


def test_the_page_runs_top_to_bottom_header_sessions_accounts_needs_work_today_then_the_plan_row(page, home):
    order = ['<header class="glass">', 'href="#needs"', 'id="now"', 'id="accounts"', 'id="needs"', 'id="merged"',
             'id="progress"', 'id="planned"', 'id="today"', 'id="plan"', 'id="decided"', "<footer>"]
    assert [page.index(mark) for mark in order] == sorted(page.index(mark) for mark in order)
    assert f"v{dashboard.__version__}" in page and 'title="acme/demo"' in page
    assert '<div class="logo"><svg viewBox="-3 -3 232 184"' in page and 'fill="#ff8300"' in page  # inline
    assert 'href="https://puffincalendar.com"' in page and "Puffin Colony</a>" in page
    assert "<script src" not in page and "<link" not in page and "url(http" not in page  # nothing remote
    assert str(home) not in page  # no path on this computer


def test_the_theme_switch_offers_system_light_and_dark_and_a_remembered_choice_lands_before_first_paint(page):
    head = page[:page.index("</head>")]
    assert head.index("localStorage.getItem('colony-theme')") < head.index("<style>")  # before the style: no flash
    assert "try{" in dashboard.THEME_FIRST and "catch(e){}" in dashboard.THEME_FIRST
    header = page[page.index("<header"):page.index("</header>")]
    assert [m for m in re.findall(r'data-theme-pick="([a-z]+)"', header)] == ["system", "light", "dark"]
    # the light tokens follow the OS unless dark is chosen, and apply whenever light is chosen
    light = f"{{{dashboard.LIGHT}}}"
    assert f'@media (prefers-color-scheme:light){{:root:not([data-theme="dark"]){light}}}' in dashboard.STYLE
    assert f':root[data-theme="light"]{light}' in dashboard.STYLE
    assert "@LIGHT@" not in dashboard.STYLE


def test_every_card_wears_the_glass_surface(page):
    rule = dashboard.STYLE[:dashboard.STYLE.index("{", dashboard.STYLE.index(".glass,"))]
    assert all(f".{card}" in rule for card in ("box", "machine", "acct", "need", "calm", "lead"))
    assert "backdrop-filter:blur(var(--glass-blur)) saturate(var(--glass-saturate))" in dashboard.STYLE


def test_needs_you_puts_a_stuck_prompt_first_then_the_rest_oldest_first_with_buttons(page):
    needs = part(page, "needs")
    kinds = re.findall(r'<div class="k">(\w+) · ', needs)
    assert kinds == ["STUCK", "QUESTION", "MERGE", "DRAFT"]
    assert '<div class="need stuck">' in needs and "builder-5 waits on a Bash prompt" in needs
    assert "Answer it in its window on pc-2" in needs  # no cmux id saved, so no button pretends to bring it up
    assert 'href="https://github.com/acme/demo/issues/99"' in needs
    question = needs[needs.index("spend $5"):needs.index("merge dev into main")]
    assert '<button class="opt def"' in question and ">no</button>" in question  # the default solid
    assert '<button class="opt"' in question and ">yes</button>" in question
    assert ">Other…</button>" in question and 'data-done="Recorded"' in question
    merge = needs[needs.index("merge dev into main"):needs.index("The mobile group")]
    assert ">yes</button>" in merge and '<button class="opt def"' in merge and ">wait</button>" in merge
    draft = needs[needs.index("The mobile group"):]
    assert ">Approve</button>" in draft and "&quot;do&quot;: &quot;approve&quot;" in draft
    assert "colony answer" not in page and "colony plan approve" not in page  # a button acts: no command to type


def test_nothing_waits_says_so_calmly(home):
    page = dashboard.render(dashboard.View("demo", "acme/demo", noon()))
    assert '<section class="calm" id="needs">Nothing waits on you.</section>' in page


def test_a_gone_lead_is_never_shown_live(page):
    old = tile(page, "old")  # its helper still works, so it keeps a tile, grey
    assert old.startswith('<div class="lead gone"') and "lead gone" in old
    assert '<span class="dot off"></span>old' in old and "bring up" not in old
    assert '<span class="dot working"></span>builder-3' in old  # its helper's own state stays true
    for word in ("working", "waiting", "building", "running"):
        assert f'<div class="s">{word}' not in old
    pills = page[page.index('<div class="pills">'):page.index('id="accounts"')]
    assert "push · 1 left" in pills  # a started group whose lead never showed: a grey pill, not a running tile
    assert "api" not in pills  # its group is closed
    assert "chat" not in pills  # nothing left on the board and nobody live: nothing to show
    assert 'class="dot off"></span>push' not in page


def test_a_lead_with_nothing_live_and_nothing_left_is_a_tile_only_while_it_is_live(page):
    idle = tile(page, "idle")
    assert 'class="lead gone"' not in idle and "waiting on the person" in idle
    assert '<div class="helpers">' not in idle


def test_gone_helpers_fold_into_one_pill(page):
    gone = page[page.index('<details class="pill" id="gone">'):]
    gone = gone[:gone.index("</details>")]
    assert "<summary>+2 gone helpers</summary>" in gone and "builder-9 · serdar-web-lead · last seen 2 h" in gone
    assert "builder-8 · serdar-web-lead · last seen 23 min" in gone  # past presence.STATUS_STALE: gone, not live
    floor = part(page, "now")
    assert floor.count("builder-9") == floor.count("builder-8") == 1  # in the fold alone
    web = tile(page, "web")
    assert "builder-8" not in web and "builder-1" in web and "builder-5" in web


def test_a_lead_tile_carries_its_ring_and_each_helper_its_time_against_the_prediction(page):
    web = tile(page, "web")
    assert 'style="--p:25;--q:75"' in web and ">1/4</span>" in web  # 1 done, 2 in flight, 1 left
    assert 'title="1 done, 2 in flight, 1 left"' in web
    assert 'href="https://github.com/acme/demo/issues/41"' in web and "login form on phones" in web
    assert '<span class="tbar over" title="48 of 30 min predicted"><i style="width:100%"></i>' in web
    assert web.index("builder-5") < web.index("builder-1")  # stuck first
    machine = part(page, "now")
    assert '<span class="name">pc-2</span>' in machine and '<span class="name">pc-7</span>' in machine
    assert machine.index(">pc-2<") < machine.index(">pc-7<")  # this computer first
    pc7 = machine[machine.index(">pc-7<"):]
    assert "helpers 3/2" in pc7 and '<span class="bar over">' in pc7 and "Nothing runs here now." in pc7


def test_today_draws_only_what_is_known(page):
    today = part(page, "today")
    lanes = re.findall(r'<span class="ln" title="([^"]+)">', today)
    assert "serdar-web-lead" in lanes and "serdar-api-lead" in lanes
    assert "serdar-push-lead" not in lanes  # its group started, but no session ever showed: its end is not known
    web = today[today.index('title="serdar-web-lead"'):]
    web = web[:web.index('<div class="lane">') if '<div class="lane">' in web else len(web)]
    assert '<div class="seg work"' in web and 'title="12:00 merged #7 dark mode switch"' not in web
    assert 'merged #7 dark mode switch"' in web  # its helper's branch names its card, so its lead
    api = today[today.index('title="serdar-api-lead"'):]
    assert '<div class="seg done"' in api.split('<div class="lane">')[0]
    assert 'merged #6 the api batch"' in api.split('<div class="lane">')[0]  # the batch branch names its group
    assert '<div class="now"' in today


def test_the_plan_shows_a_closed_group_done_and_drafts_before_queued(page):
    plan = part(page, "plan")
    names = re.findall(r'<div class="grp (\w+)"><span title="(\w+)">', plan)
    assert names[:5] == [("running", "web"), ("running", "push"), ("running", "chat"), ("draft", "mobile"),
                         ("queued", "docs")]
    assert ("done", "api") in names and '<summary>1 group done</summary>' in plan
    api = plan[plan.index('title="api"'):]
    assert '<i class="d" style="width:100%"></i>' in api.split("</div>")[0] + api.split("</div>")[1]
    merged, decided_part = part(page, "merged"), part(page, "decided")
    assert 'href="https://github.com/acme/demo/pull/7"' in merged and "#7 Dark mode switch" in merged  # its title in plain words
    assert "no, drop it" in decided_part and 'title="keep the old login page"' in decided_part


def test_the_page_refreshes_in_place_and_shows_times_in_the_viewers_zone(page):
    assert 'http-equiv="refresh"' not in page  # no full-page reload
    assert f"setInterval(refresh,{dashboard.REFRESH * 1000})" in page and "replaceWith" in page
    assert "prefers-color-scheme:light" in page and 'name="viewport"' in page
    assert re.search(r'<time datetime="[^"]+Z" data-at="\d+" data-f="clock">\d\d:\d\d</time>', page)


def test_an_accounts_ring_shows_its_week_and_turns_red_when_full(home):
    view = dashboard.View("demo", "acme/demo", noon(), rings=[dashboard.Ring("main", 34, "ok", "main: wk 34%"),
                                                               dashboard.Ring("spare", 100, "full", "spare: wk 100%")])
    page = dashboard.render(view)
    assert '<div class="ring ok" style="--p:34"></div><b>main</b> 34%' in page
    assert '<div class="ring full" style="--p:100"></div><b>spare</b> full' in page


# Acting from the page


def serve(reader: dashboard.Reader):
    httpd = dashboard.server(reader, 0)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    thread.start()
    return httpd


def post(port: int, body: dict, token: str | None, origin: str | None = "default") -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = f"http://127.0.0.1:{port}" if origin == "default" else origin
    if token is not None:
        headers["X-Colony-Token"] = token
    request = urllib.request.Request(f"http://127.0.0.1:{port}/act", data=json.dumps(body).encode(), headers=headers,
                                     method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as refused:
        return refused.code, json.loads(refused.read() or b"{}")


def test_a_refused_post_is_answered_only_after_its_body_is_read(home, monkeypatch):
    # Windows resets a connection closed with its body unread, and the client's send then fails with WinError 10053
    # where it should read the refusal: the server reads the whole body before it answers.
    import socket
    now = noon()
    fixture_team(monkeypatch, now)
    httpd = serve(dashboard.Reader(CONFIG, clock=lambda: now))
    port = httpd.server_port
    body = json.dumps({"do": "answer", "id": "D1", "words": "yes"}).encode()
    head = (f"POST /act HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://evil.example\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
            client.sendall(head)
            client.settimeout(0.5)
            with pytest.raises(TimeoutError):
                client.recv(1)  # no answer while the body is still on its way
            client.settimeout(10)
            client.sendall(body)
            answer = b""
            while chunk := client.recv(4096):
                answer += chunk
        assert answer.startswith(b"HTTP/1.0 403 ") or answer.startswith(b"HTTP/1.1 403 ")
        assert b"only the dashboard's own page may act" in answer
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_github_read_never_sleeps_on_the_request_thread(home, monkeypatch):
    """The dashboard answered nothing for minutes: its one request thread built the page, and each GitHub read slept in
    this computer's gate, up to [github] max_wait a call. A read that would wait now fails at once, and the page
    shows the last good reading."""
    now, slept = noon(), []
    reader = dashboard.Reader(CONFIG, clock=lambda: now)
    monkeypatch.setattr(wait, "GH_SHARED", True)
    monkeypatch.setattr(wait, "GH_CLOCK", types.SimpleNamespace(now=time.time, sleep=slept.append))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a read that would wait reached GitHub"))
    wait.write_json(wait.gh_home() / "calls.json", {"calls": [], "until": time.time() + 30})  # a rate limit for 30 s
    reader.read("merged", now)
    assert slept == [] and "merged" in reader.failed


def test_a_post_without_the_pages_token_or_from_another_origin_is_refused_and_changes_nothing(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    reader = dashboard.Reader(CONFIG, clock=lambda: now)
    page = reader.html()
    token = re.search(r'<meta name="colony-token" content="([^"]+)">', page)[1]
    assert token == reader.token and len(token) >= 40
    assert dashboard.Reader(CONFIG).token != token  # minted at each start
    httpd = serve(reader)
    port = httpd.server_port
    act = {"do": "answer", "id": "D1", "words": "yes"}
    try:
        assert post(port, act, None)[0] == 403
        assert post(port, act, "")[0] == 403
        assert post(port, act, token[:-1] + ("A" if token[-1] != "A" else "B"))[0] == 403
        assert post(port, act, token, origin="http://evil.example")[0] == 403
        assert post(port, act, token, origin=None)[0] == 403
        assert decisions.read_ledger(CONFIG)["items"][0]["status"] == decisions.PENDING  # nothing changed
        code, said = post(port, act, token)
        assert (code, said) == (200, {"ok": True, "said": "D1 answered: yes"})
        item = decisions.read_ledger(CONFIG)["items"][0]
        assert item["status"] == decisions.ANSWERED and item["answer"]["words"] == "yes"
        assert item["answer"]["how"] == "on the dashboard"
        assert post(port, act, token)[0] == 409  # answered already: it waits on nobody
        assert post(port, {"do": "rm -rf"}, token)[0] == 409
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as answer:  # GET stays read-only
            assert answer.status == 200 and "frame-ancestors 'none'" in answer.headers["Content-Security-Policy"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_approve_runs_plan_approve_and_records_the_yes(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    reader = dashboard.Reader(CONFIG, clock=lambda: now)
    reader.html()
    assert reader.act({"do": "approve", "plan": "serdar-orchestrator", "group": "mobile"}) == "mobile's draft approved"
    held = boot.read_plan(CONFIG, "serdar-orchestrator")
    assert next(g for g in held["groups"] if g["name"] == "mobile")["approved"]["words"] == "yes"
    with pytest.raises(cli.ColonyError, match="has no draft"):
        reader.act({"do": "approve", "plan": "serdar-orchestrator", "group": "web"})
    page = built(reader, now + 60, 1)
    assert "The mobile group" not in part(page, "needs")


def test_a_terminal_is_brought_up_from_the_cmux_ids_its_pulse_saved(home, monkeypatch):
    now = time.time()
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "ws-AB12")
    monkeypatch.setenv("CMUX_SURFACE_ID", "sf-CD34")
    watch.write_pulse("demo", "builder-1", "helper", lead="serdar-web-lead", now=now)
    monkeypatch.delenv("CMUX_WORKSPACE_ID")
    monkeypatch.delenv("CMUX_SURFACE_ID")
    member = watch.local_members(CONFIG)["builder-1"]
    assert member.cmux == {"workspace": "ws-AB12", "surface": "sf-CD34"}
    monkeypatch.setattr(cli, "cmux_command", lambda: "/bin/cmux")
    assert dashboard.focus_commands(member.cmux) == [
        ["/bin/cmux", "select-workspace", "--workspace", "ws-AB12"],
        ["/bin/cmux", "focus-panel", "--panel", "sf-CD34", "--workspace", "ws-AB12"]]
    fixture_team(monkeypatch, now)
    reader = dashboard.Reader(CONFIG, clock=lambda: now)
    page = reader.html()
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: ran.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert 'data-focus="builder-1" tabindex="0" role="button"' in page
    assert 'data-focus="builder-5"' not in page  # no saved id: not clickable
    assert reader.act({"do": "focus", "name": "builder-1"}) == "builder-1's window is in front"
    assert ran[:2] == dashboard.focus_commands(member.cmux)
    with pytest.raises(cli.ColonyError, match="no cmux window is known for builder-5"):
        reader.act({"do": "focus", "name": "builder-5"})


def test_a_pulse_keeps_no_cmux_id_that_could_carry_a_command(home, monkeypatch):
    assert watch.cmux_of({"CMUX_WORKSPACE_ID": "ws-1", "CMUX_SURFACE_ID": "x; rm -rf ~"}) == {}
    assert watch.cmux_of({"CMUX_WORKSPACE_ID": "ws-1"}) == {}
    assert watch.cmux_of({"workspace": "ws-1", "surface": "sf-2"}) == {"workspace": "ws-1", "surface": "sf-2"}
    assert "cmux" not in watch.write_pulse("demo", "builder-1", "helper")  # outside cmux, nothing saved


# What it costs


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
    assert '<b>main</b> no reading' in page
    assert not marker.exists(), "the usage_command ran"
    assert not [args for args in ran if "claude" in " ".join(map(str, args if isinstance(args, list) else [args]))]
    at = [when for when, _ in reads]
    assert 3 <= len(reads) <= 11 and {source for _, source in reads} == set(dashboard.SOURCES)
    assert all(b - a >= dashboard.GITHUB_EVERY for a, b in zip(at, at[1:])), reads


def test_the_server_answers_on_127_0_0_1_alone_and_costs_nothing_while_idle(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    httpd = serve(dashboard.Reader(CONFIG, clock=lambda: now))
    port = httpd.server_port
    try:
        assert httpd.server_address[0] == "127.0.0.1"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as answer:
            assert answer.status == 200 and b'id="today"' in answer.read()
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


# Accounts, Work and Ask about this


def usage_reading(folder, five: float, week: float, now: float) -> None:
    """A usage reading saved in an account folder, as Claude Code saves it."""
    folder.mkdir(parents=True, exist_ok=True)
    windows = {"five_hour": {"utilization": five, "resets_at": datetime.fromtimestamp(now + 2 * 3600, UTC).isoformat()},
               "seven_day": {"utilization": week, "resets_at": datetime.fromtimestamp(now + 3 * 86400, UTC).isoformat()}}
    (folder / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {"utilization": windows}}))


def test_each_account_shows_both_windows_its_helpers_and_opens_to_its_forecast(home, monkeypatch):
    now = time.time()
    fixture_team(monkeypatch, now)
    usage_reading(home / "team", 40, 85, now)
    config = {**CONFIG, "accounts": {"team": {"config_dir": str(home / "team"), "person": "serdar"},
                                     "spare": {"config_dir": str(home / "nowhere"), "person": "anas"}}}
    capacity._readings.clear()
    page = built(dashboard.Reader(config, clock=lambda: now), now, 1)
    accounts = part(page, "accounts")
    team = accounts[accounts.index('id="acct-team"'):accounts.index('id="acct-spare"')]
    assert team.startswith('id="acct-team"><summary>')  # a <details>: a click opens it
    assert "<small>serdar</small>" in team and "helpers 1/" in team  # builder-1's status names the team account
    assert '<span class="pc">40%</span>' in team and '<span class="pc">85%</span>' in team
    assert '<span class="bar warn"><i style="width:85%">' in team  # past WARN_AT
    assert team.count("resets <time") == 2
    body = team[team.index('<div class="body">'):]
    assert "<dt>Helpers on it</dt><dd>builder-1</dd>" in body and "<dt>Forecast</dt>" in body
    assert 'data-ask="' in body and "the account team" in body and "Weekly window: 85% used" in body
    spare = accounts[accounts.index('id="acct-spare"'):]
    assert "its folder is on another computer" in spare and "helpers 0/" in spare
    assert str(home) not in page


def test_work_shows_done_in_progress_and_planned_each_linked(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    root = home / "repo"
    (root / ".colony").mkdir(parents=True)
    (root / ".colony" / "future-work.md").write_text(
        "# Future work\n\n## Ideas\n\n- 2026-12-01: an older idea\n- 2026-12-03: a share sheet for plans\n\n"
        "## Later\n\n- not an idea\n")
    monkeypatch.setattr(cli, "repo_root", lambda: root)
    commit = dashboard.Item("abc1234", "fix the login form", "https://github.com/acme/demo/commit/abc1234def",
                            now - 600, note="origin/dev")
    monkeypatch.setattr(dashboard, "commits", lambda config: [commit])
    from colony import tidy
    monkeypatch.setattr(tidy, "future_work_path", lambda config, top: top / ".colony" / "future-work.md")
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    done, flight, planned = part(page, "merged"), part(page, "progress"), part(page, "planned")
    assert 'href="https://github.com/acme/demo/pull/7"' in done  # merged today
    assert 'href="https://github.com/acme/demo/issues/40"' in done and "login form" in done  # a Done card
    assert 'href="https://github.com/acme/demo/commit/abc1234def"' in done and "newest commits on dev" in done
    login = flight[flight.index("#41"):]
    login = login[:login.index('<div class="wi">')] if '<div class="wi">' in login else login
    assert 'href="https://github.com/acme/demo/issues/41"' in flight and "login form on phones" in login
    assert 'href="https://github.com/acme/demo/tree/builder-1/41"' in login and "builder-1" in login
    assert "the form fits 320 px, tests next" in login  # its builder's last line
    assert flight.index("#42") < flight.index("#41")  # its builder is stuck on a prompt: first
    assert 'href="https://github.com/acme/demo/tree/builder-5/42"' in flight  # no branch said: <helper>/<card>
    assert 'href="https://github.com/acme/demo/issues/45"' in planned and "remember me" in planned
    assert planned.index("a share sheet for plans") < planned.index("an older idea")  # newest first
    assert "not an idea" not in planned
    assert 'href="https://github.com/acme/demo/blob/HEAD/.colony/future-work.md"' in planned
    assert 'title="Copy a prompt about #41' in flight


def test_an_old_card_in_review_gets_no_branch_or_line_from_the_card_its_builder_moved_on_to(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now)
    cards = progress.cards_or_note

    def with_old_review(config):
        found, note = cards(config)
        return [*found, progress.Card(39, "old signup review", "In review", "builder-1", "serdar-web-lead")], note
    monkeypatch.setattr(progress, "cards_or_note", with_old_review)
    flight = part(built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3), "progress")
    old = flight[flight.index("#39"):]
    old = old[:old.index('<div class="wi">')] if '<div class="wi">' in old else old
    assert 'href="https://github.com/acme/demo/tree/builder-1/39"' in old  # builder-1's status says builder-1/41
    assert "builder-1/41" not in old and "the form fits 320 px" not in old and "In review" in old
    assert flight.index("#41") < flight.index("#39")  # the card its builder is on comes first


def test_the_page_is_for_the_person_dashboard_names_with_person_else_colony_person(home, monkeypatch):
    served = []

    class Idle:
        def serve_forever(self, poll_interval):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(dashboard, "server", lambda reader, port: served.append(reader.viewer) or Idle())
    monkeypatch.setenv(cli.PERSON_ENV, "serdar")
    for argv in (["dashboard", "--no-open", "--person", "Burak"], ["dashboard", "--no-open"]):
        args = cli.build_parser().parse_args(argv)
        assert args.run(CONFIG, args) == 0
    assert served == ["burak", "serdar"]


def test_the_viewer_sees_only_their_own_waits_and_decisions_and_others_read_only_on_labeled_computers(
        home, monkeypatch):
    now = noon()
    mac = "Buraks-MacBook-Pro"
    fixture_team(monkeypatch, now, extra=[
        presence.Status("burak-mail-lead", "lead", person="burak", computer=mac, at=now - 60,
                        watch={"intent": "working", "why": "#50", "since": now - 600}),
        presence.Status("builder-21", "helper", lead="burak-mail-lead", computer=mac, at=now - 60,
                        watch={"intent": "working", "why": "#50", "report": "the mail queue drains"}),
        presence.Status("builder-22", "helper", lead="burak-mail-lead", computer=mac, at=now - 60,
                        waiting="Bash", waiting_since=now - 600, watch={"intent": "working", "why": "#51"})])
    decisions.record(CONFIG, kind="ask", question="send burak's mail on fridays", default="yes",
                     status=decisions.PENDING, lead="burak-mail-lead", person="burak")
    decisions.record(CONFIG, kind="scope", question="drop burak's digest", default="no",
                     status=decisions.ANSWERED, lead="burak-mail-lead", answer="yes, drop it")
    reader = dashboard.Reader(CONFIG, clock=lambda: now, viewer="serdar")
    page = built(reader, now, 3)
    needs, decided = part(page, "needs"), part(page, "decided")
    assert "burak" not in needs and "builder-22" not in needs  # no wait or decision of Burak's
    assert "spend $5 on a test run" in needs and "builder-5 waits on a Bash prompt" in needs  # Serdar's own stay
    assert "burak" not in decided and "keep the old login page" in decided
    sessions, others = part(page, "now"), part(page, "others")
    assert "burak" not in sessions and "builder-21" not in sessions
    assert '<span class="name">pc-2 (yours)</span>' in sessions  # this computer
    assert '<span class="name">pc-7 (yours)</span>' in sessions  # Serdar's host status names it his
    assert f'<span class="name">{mac} (Burak)</span>' in others and '<h3 class="sub">Burak</h3>' in others
    assert '<span class="dot working"></span>mail' in others  # Burak's lead, with what his helpers work on
    assert "builder-21" in others and "the mail queue drains" in others and "builder-22" in others
    assert "<button" not in others and 'data-focus="builder-21"' not in others  # read-only
    burak = next(i for i in decisions.read_ledger(CONFIG)["items"] if i["question"].startswith("send burak"))
    with pytest.raises(cli.ColonyError, match="waits on burak, not on you"):
        reader.act({"do": "answer", "id": burak["id"], "words": "no"})
    with pytest.raises(cli.ColonyError, match="burak's session"):
        reader.act({"do": "focus", "name": "builder-22"})
    assert next(i for i in decisions.read_ledger(CONFIG)["items"] if i["id"] == burak["id"])["status"] == \
        decisions.PENDING


def test_another_persons_gone_lead_with_cards_left_shows_under_others_grey_with_its_cards(home, monkeypatch):
    now = noon()
    mac = "Buraks-MacBook-Pro"
    fixture_team(monkeypatch, now, extra=[
        presence.Status("burak-mail-lead", "lead", person="burak", computer=mac, at=now - 3600,
                        watch={"intent": "working", "why": "#60", "since": now - 2 * 3600})])
    cards = progress.cards_or_note

    def more(config):
        found, note = cards(config)
        return [*found, progress.Card(59, "the mail queue drains", "Done", "builder-21", "burak-mail-lead"),
                progress.Card(60, "builder-21: retry a failed send", "In progress", "builder-21", "burak-mail-lead",
                              started=now - 2 * 3600),
                progress.Card(61, "digest on fridays", "To do", lead="burak-mail-lead"),
                progress.Card(62, "a docs index", "To do", lead="burak-docs-lead")], note
    monkeypatch.setattr(progress, "cards_or_note", more)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now, viewer="serdar"), now, 3)
    sessions, others = part(page, "now"), part(page, "others")
    assert "burak" not in sessions  # not a pill of Serdar's: his own stay pills (test_a_gone_lead_is_never_shown_live)
    mail = others[others.index(f'<span class="name">{mac} (Burak)</span>'):]
    mail = mail[mail.index('<div class="lead gone"'):]
    assert "lead gone · 1 of 3 done · 2 left" in mail
    assert ">retry a failed send</a>" in mail and "now: In progress, no one on it" in mail  # each open card
    assert ">digest on fridays</a>" in mail and "now: To do, no one on it" in mail
    assert "the mail queue drains" not in others  # a done card is in the ring, not a row
    docs = others[others.index('<span class="name">computer unknown (Burak)</span>'):]
    assert "lead not seen" in docs and ">a docs index</a>" in docs  # a lead never seen, known by its cards alone
    assert "<button" not in others and 'data-focus="burak-mail-lead"' not in others  # read-only


def test_a_closed_card_never_shows_in_review_and_a_lead_gone_a_day_reads_stale_with_when_it_was_seen(
        home, monkeypatch):
    now = noon()
    mac = "Buraks-MacBook-Pro"
    fixture_team(monkeypatch, now, extra=[
        presence.Status("burak-mail-lead", "lead", person="burak", computer=mac, at=now - 3 * 24 * 3600,
                        watch={"intent": "working", "why": "#60", "since": now - 4 * 24 * 3600}),
        presence.Status("serdar-push-lead", "lead", person="serdar", computer="pc-2", at=now - 2 * 24 * 3600,
                        watch={"intent": "working", "why": "#47", "since": now - 3 * 24 * 3600})])

    def item(number, status, state="OPEN", reason=""):
        return {"id": f"I{number}", "number": number, "title": f"mail card {number}", "state": state,
                "stateReason": reason, "updatedAt": "2026-12-01T10:00:00Z",
                "fields": {"status": status, "lead": "burak-mail-lead", "helper": "", "size": "S"}}
    items = [item(60, "In review", "CLOSED", "COMPLETED"), item(61, "In progress"),
             item(62, "In review", "CLOSED", "NOT_PLANNED")]
    monkeypatch.setattr(board, "find_board", lambda config: {"id": "P1"})
    monkeypatch.setattr(board, "items", lambda found: items)
    monkeypatch.setattr(progress, "window_of", lambda config, number: {})
    cards = progress.cards_or_note
    monkeypatch.setattr(progress, "cards_or_note",
                        lambda config: (cards(config)[0] + progress.survey(config), None))
    page = built(dashboard.Reader(CONFIG, clock=lambda: now, viewer="serdar"), now, 3)
    others = part(page, "others")
    mail = others[others.index(f'<span class="name">{mac} (Burak)</span>'):]
    mail = mail[mail.index('<div class="lead gone"'):]
    assert "stale · lead last seen 3 days ago · 1 of 2 done · 1 left" in mail  # #60 closed is done, #62 dropped
    assert ">mail card 61</a>" in mail and "now: In progress, no one on it" in mail
    assert "In review" not in mail and "mail card 62" not in page
    assert "1 left · stale · lead last seen 2 days ago" in part(page, "now")  # the viewer's own gone lead's pill


def with_canvas_cards(monkeypatch, now: float) -> None:
    """Two more cards of the web lead: #52 titled with its builder's name, and #53 with a plain summary line."""
    cards = progress.cards_or_note

    def more(config):
        found, note = cards(config)
        return [*found, progress.Card(52, "builder-13: canvas on in production", "In progress", "builder-13",
                                      "serdar-web-lead", started=now - 20 * 60),
                progress.Card(53, "builder-14: canvas toolbar", "In progress", "builder-14", "serdar-web-lead",
                              started=now - 30 * 60, summary="the canvas toolbar shows on phones")], note
    monkeypatch.setattr(progress, "cards_or_note", more)


def task_row(asked: str, number: int) -> str:
    """One task's row under What you asked for, by its card."""
    return next(row for row in asked.split('<li class="task')[1:] if f'/issues/{number}"' in row)


def test_what_you_asked_for_shows_each_group_in_plain_words_with_each_tasks_own_now_note(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now, extra=[
        presence.Status("builder-13", "helper", lead="serdar-web-lead", computer="pc-2", account="team", at=now - 60,
                        branch="builder-13/52", watch={"intent": "working", "why": "#52",
                                                       "report": "#2603: PR #111 CI failed", "reported_at": now - 60}),
        presence.Status("builder-14", "helper", lead="serdar-web-lead", computer="pc-2", account="team", at=now - 60,
                        branch="builder-14/53", watch={"intent": "working", "why": "#53",
                                                       "report": "the canvas loads in 2 s",
                                                       "reported_at": now - 3 * 3600})])
    with_canvas_cards(monkeypatch, now)
    page = built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3)
    asked = part(page, "asked")
    assert page.index('id="asked"') < page.index('id="now"')  # first, above Sessions
    assert asked.count('<div class="ask box"') == 5  # web, push, chat, docs, mobile: the api group is done
    web = asked[asked.index("<h3>It works</h3>"):asked.index("<h3>It sends</h3>")]  # its first done-when result
    assert "<b>1 of 6 tasks done</b>" in web
    login = task_row(asked, 41)  # its builder's note names no card and came after the card started: it shows
    assert '<span class="st working">working</span>' in login and "now: the form fits 320 px, tests next" in login
    assert 'title="#41 · builder-1 · pc-2 · team">#41 · builder-1 · pc-2 · team</div>' in login
    canvas = task_row(asked, 52)  # its builder's note is about #2603: never shown on #52
    assert ">canvas on in production</a>" in canvas and "builder-13:" not in canvas  # no builder in the summary
    assert "now: starting" in canvas and "#2603" not in page
    toolbar = task_row(asked, 53)  # its summary line, and a note from before the card started is no note for it
    assert ">the canvas toolbar shows on phones</a>" in toolbar and "now: starting" in toolbar
    assert "the canvas loads in 2 s" not in page
    assert '<span class="st you">waiting on you</span>' in task_row(asked, 42)  # builder-5 is stuck on a prompt
    assert '<span class="st done">done</span>' in task_row(asked, 40) and "now:" not in task_row(asked, 40)
    assert '<span class="st todo">not started</span>' in task_row(asked, 45)
    web_tile = tile(page, "web")  # the floor's rows say the same
    assert "now: the form fits 320 px, tests next" in web_tile and "now: starting" in web_tile
    assert "1 of 6 done" in web_tile  # the ring in words


def test_a_group_whose_cards_were_never_read_says_its_tasks_are_not_read_yet(home, monkeypatch):
    """Every panel said `no tasks yet` though each group had landed many cards: the board's cards had no good reading
    yet, as on a fresh dashboard or while GitHub's budget is spent, and an empty list read as no tasks."""
    now = noon()
    fixture_team(monkeypatch, now)
    monkeypatch.setattr(progress, "cards_or_note", lambda config: ([], "Progress: unknown, because the board was "
                                                                       "not read: rate-limited, retry after 60 s"))
    asked = part(built(dashboard.Reader(CONFIG, clock=lambda: now), now, 3), "asked")
    assert asked.count('<div class="ask box"') >= 1
    assert asked.count("<b>tasks not read yet</b>") == asked.count('<div class="ask box"')
    assert "no tasks yet" not in asked and "no task on the board yet" not in asked


def test_stopped_helpers_and_cards_no_one_holds_fold_away_and_a_moved_lead_shows_once(home, monkeypatch):
    now = noon()
    fixture_team(monkeypatch, now, extra=[
        presence.Status("serdar-move-lead", "lead", person="serdar", computer="Serdars-Mac", at=now - 60,
                        watch={"intent": "working", "why": "the move"})])
    reader = dashboard.Reader(CONFIG, clock=lambda: now)
    built(reader, now, 3)
    at = CLOCK[0]
    watch.write_pulse("demo", "builder-1", "helper", lead="serdar-web-lead", now=at - 10 * 60)  # its wait stopped
    watch.write_pulse("demo", "serdar-move-lead", "lead", now=at - 30)  # it runs here now
    reader.page_at = float("-inf")
    page = reader.html()
    sessions = part(page, "now")
    assert "builder-1 · serdar-web-lead · last seen" in sessions  # in the gone fold alone
    assert 'data-focus=""><span><span class="dot working"></span>builder-1' not in tile(page, "web")
    assert "Serdars-Mac" not in page and sessions.count("serdar-move-lead") == 1  # once, at its live place
    assert '<span class="dot working"></span>move</div>' in tile(page, "move")
    flight, planned = part(page, "progress"), part(page, "planned")
    live, older = flight[:flight.index('id="progress-older"')], flight[flight.index('id="progress-older"'):]
    assert "#42" in live and "#46" in live  # builder-5 and builder-3 are live on their cards
    assert "<summary>Older, no one on it (2)</summary>" in older and "#41" in older and "#48" in older
    assert "#41" not in live and "#48" not in live  # its builder stopped; no builder at all
    live, older = planned[:planned.index('id="todo-older"')], planned[planned.index('id="todo-older"'):]
    assert "#45" in live and "#47" in older and "#47" not in live  # the push lead was never seen
    assert '<span class="st off">no one on it</span>' in task_row(part(page, "asked"), 41)


def test_ideas_skip_a_tables_head_row(home, monkeypatch):
    root = home / "repo"
    (root / ".colony").mkdir(parents=True)
    (root / ".colony" / "future-work.md").write_text(
        "## Ideas\n\n| Idea | Why |\n| --- | --- |\n| 2026-12-02: one | it helps |\n| 2026-12-03: two | |\n")
    monkeypatch.setattr(cli, "repo_root", lambda: root)
    from colony import tidy
    monkeypatch.setattr(tidy, "future_work_path", lambda config, top: top / ".colony" / "future-work.md")
    found, link = dashboard.ideas(CONFIG)
    assert [i.text for i in found] == ["2026-12-03: two", "2026-12-02: one"]
    assert link == "https://github.com/acme/demo/blob/HEAD/.colony/future-work.md"


@pytest.fixture
def history(home, monkeypatch):
    """A self-improve history file of the test's own, so no test reads or writes the clone's."""
    from colony import improve

    path = home / "history.jsonl"
    monkeypatch.setattr(improve, "history_path", lambda: path)
    return path


def log(path, *records: dict) -> None:
    from colony import improve

    for record in records:
        improve.append(record, path)


def test_improve_shows_each_cards_time_quality_and_steps_from_the_history(home, history):
    t0 = noon() - 3600
    log(history,
        {"kind": "task", "card": 7, "tier": "S", "minutes": 3, "expected": {"edit": 2}, "ideal": {"edit": 1},
         "steps": {"edit": 2, "tests": 1}, "slowest": "edit", "tokens": 1_500_000, "tokens_how": "measured",
         "at": t0},
        {"kind": "quality", "card": 7, "review_open": 2, "fix_rounds": 1, "walk_failed": True, "at": t0 + 10},
        {"kind": "task", "card": 8, "tier": "M", "minutes": 12, "expected": {"edit": 10}, "ideal": {"edit": 5},
         "steps": {"edit": 12}, "slowest": "edit", "at": t0 + 100})
    shown = dashboard.improve_report(CONFIG, noon())
    assert [(t.card, t.minutes, t.expected, t.bugs) for t in shown.tasks] == [(8, 12.0, 10.0, []), (7, 3.0, 2.0, [])]
    page = dashboard.render(dashboard.View("demo", "acme/demo", noon(), improve=shown))
    panel = html.unescape(part(page, "improve"))
    assert "<h2>Improve</h2>" in panel and "Cards · the last 2" in panel
    assert panel.index("#8 M: 12 min") < panel.index("#7 S: 3 min")  # newest first
    row = next(r for r in re.findall(r'<details class="case">.*?</details>', panel) if "#7 S: 3 min" in r)
    assert "#7 S: 3 min, expected 2 min, ideal 1 min" in row
    assert 'href="https://github.com/acme/demo/issues/7"' in row
    assert '<span class="quality">2 open in review, 1 fix round, walk failed</span>' in row
    assert '<span class="cost">tokens 1.5M measured</span>' in row
    assert re.findall(r'title="([a-z ]+): ', row) == ["edit", "tests"]  # its steps as one bar, in STEPS order
    assert "Colony bug" not in row and "not batched yet" in panel  # card 8 has no quality yet


def test_an_overrun_is_a_colony_bug_with_its_cause_and_the_panel_shows_the_one_trend_by_cause(home, history):
    """Each round shows its top causes, and the trend is improve.trend's table, the one `colony improve` prints
    (card 3763), never a second one worked out again from the bug records."""
    from colony import improve

    t0 = noon() - 3600
    log(history,
        {"kind": "task", "card": 8, "tier": "M", "minutes": 30, "expected": {"edit": 10}, "ideal": {"edit": 5},
         "steps": {"edit": 30}, "slowest": "edit", "at": t0},
        {"kind": "bug", "cause": "slow task: edit", "card": 8, "slowest": "edit", "at": t0},
        {"kind": "round", "label": "this hour", "bugs": 1, "at": t0 + 200,
         "causes": {"slow task: edit": {"count": 1}}},
        {"kind": "bug", "cause": "slow task: lock waits", "card": 9, "running": True, "opened": t0 + 250,
         "at": t0 + 300},
        {"kind": "task", "card": 9, "tier": "S", "minutes": 9, "expected": {"edit": 2}, "ideal": {"edit": 1},
         "steps": {"edit": 1, "lock waits": 8}, "slowest": "lock waits", "at": t0 + 310},
        {"kind": "bug", "cause": "slow task: edit", "card": 5, "at": t0 + 320},
        {"kind": "bug", "cause": "slow task: edit", "card": 6, "at": t0 + 330},
        {"kind": "bug", "cause": "refused: colony post: too-long", "at": t0 + 340},
        {"kind": "round", "label": "in batch b1", "bugs": 4, "at": t0 + 400,
         "causes": {"slow task: edit": {"count": 2, "minutes": 12}, "slow task: lock waits": {"count": 1}}},
        {"kind": "bug", "cause": "stuck wait", "card": 11, "at": t0 + 500})
    shown = dashboard.improve_report(CONFIG, noon())
    assert {t.card: t.bugs for t in shown.tasks} == {9: ["slow task: lock waits"], 8: ["slow task: edit"]}
    page = dashboard.render(dashboard.View("demo", "acme/demo", noon(), improve=shown))
    panel = html.unescape(part(page, "improve"))
    assert re.search(r'<details class="case over"><summary>.*?#9 S: 9 min, expected 2 min.*?'
                     r'<span class="bug">Colony bug: slow task: lock waits</span>', panel)
    assert "Past 1.5 times its expected time a card is a Colony bug" in panel
    assert "this hour</b> · 1 bug: slow task: edit (1)</span>" in panel
    assert "in batch b1</b> · 4 bugs: slow task: edit (2), slow task: lock waits (1), " \
           "refused: colony post: too-long (1)</span>" in panel
    assert "since the last round</b> · 1 bug: stuck wait (1)</span>" in panel
    assert "up from" not in panel and "(1, new)" not in panel  # no trend of the panel's own
    assert "<h3 class=\"sub\">Trend by cause</h3>" in panel
    assert "<tr><td>slow task: edit</td><td>2 bugs, 12 min a task</td><td>worse: 1 bug</td></tr>" in panel
    assert "<tr><td>slow task: lock waits</td><td>1 bug</td><td>new</td></tr>" in panel
    page = "\n".join(improve.page_lines(CONFIG, noon()))  # the same table in colony improve
    assert "| slow task: edit | 2 bugs, 12 min a task | worse: 1 bug |" in page and page.count("Trend by cause") == 1


def test_a_bug_logged_after_a_tasks_done_line_shows_on_that_task_not_the_cards_next_one(home, history):
    """Builder-2's probe on #335: card 8 waited past its prediction after its done line, then its fix round ran fast.
    The waiting bug names the done line it follows, so it belongs to that task alone."""
    t0 = noon() - 3600
    log(history,
        {"kind": "task", "card": 8, "tier": "S", "minutes": 3, "expected": {"edit": 2}, "ideal": {"edit": 1},
         "steps": {"edit": 3}, "slowest": "edit", "at": t0},
        {"kind": "bug", "cause": "slow task, after done: no batch started", "card": 8, "slowest": "no batch started",
         "done": t0, "at": t0 + 600},
        {"kind": "task", "card": 8, "tier": "S", "minutes": 1, "expected": {"edit": 2}, "ideal": {"edit": 1},
         "steps": {"edit": 1}, "slowest": "edit", "at": t0 + 900})
    shown = dashboard.improve_report(CONFIG, noon())
    assert [(t.card, t.minutes, t.bugs) for t in shown.tasks] == [
        (8, 1.0, []), (8, 3.0, ["slow task, after done: no batch started"])]


def test_the_bugs_since_the_last_round_keep_every_cause_past_the_top(home, history):
    from colony import improve

    t0 = noon() - 3600
    log(history,
        {"kind": "bug", "cause": "slow task: edit", "at": t0},
        {"kind": "bug", "cause": "slow task: tests", "at": t0 + 1},
        {"kind": "bug", "cause": "stuck wait", "at": t0 + 2},
        {"kind": "bug", "cause": "refused: colony post: too-long", "at": t0 + 3},
        {"kind": "round", "label": "r1", "bugs": 4, "at": t0 + 10},
        {"kind": "bug", "cause": "slow task: edit", "at": t0 + 20},
        {"kind": "bug", "cause": "slow task: tests", "at": t0 + 21},
        {"kind": "bug", "cause": "stuck wait", "at": t0 + 22},
        {"kind": "bug", "cause": "slow task: lock waits", "at": t0 + 23})
    since = "Colony bugs since the last round: " + ", ".join(
        f"{cause} (1)" for cause in ("slow task: edit", "slow task: tests", "stuck wait", "slow task: lock waits"))
    assert since + "." in "\n".join(improve.page_lines(CONFIG, noon()))  # all four, past [improve] top (3)
    panel = html.unescape(part(dashboard.render(dashboard.View(
        "demo", "acme/demo", noon(), improve=dashboard.improve_report(CONFIG, noon()))), "improve"))
    assert "slow task: lock waits (1)" in panel
    assert "r1</b> · 4 bugs: slow task: edit (1), slow task: tests (1), stuck wait (1)</span>" in panel  # its top 3


def test_a_task_logged_with_no_card_links_nowhere(home, history):
    log(history, {"kind": "task", "tier": "S", "minutes": 3, "expected": {"edit": 2}, "ideal": {"edit": 1},
                  "steps": {"edit": 3}, "slowest": "edit", "at": noon() - 60})
    panel = html.unescape(part(dashboard.render(dashboard.View(
        "demo", "acme/demo", noon(), improve=dashboard.improve_report(CONFIG, noon()))), "improve"))
    assert "S: 3 min, expected 2 min, ideal 1 min" in panel
    assert "#None" not in panel and "/issues/None" not in panel


def test_the_panel_and_colony_improve_show_one_report(home, history, capsys, monkeypatch):
    from colony import improve

    one = improve.Report(2.0, [improve.TaskRow(4, "S", 9.0, 2.0, 1.0, "edit", {"edit": 9.0}, {}, ["slow task: edit"],
                                          "1.5M measured")],
                         [], [], {}, [])
    monkeypatch.setattr(improve, "report", lambda config, now, shown=10: one)
    assert dashboard.improve_report(CONFIG, noon()) is one
    text = "\n".join(improve.page_lines(CONFIG, noon()))
    assert "| #4 | S | 9 min | not batched yet | 1.5M measured | 2 min | 1 min | edit | edit 9 min | slow task: edit |" in text
    monkeypatch.setattr(improve, "report", lambda config, now, shown=10: None)
    assert improve.page_lines(CONFIG, noon()) == [] and dashboard.improve_report(CONFIG, noon()) is None


def test_the_bench_speed_panel_is_gone(home, history, monkeypatch):
    root = home / "repo"
    results = root / "bench" / "results"
    results.mkdir(parents=True)
    monkeypatch.setattr(dashboard.cli, "repo_root", lambda: root)
    (results / "run.json").write_text(json.dumps({"run": "r1", "kind": "run", "made_at": "2026-12-02T21:00:00Z",
                                                  "cases": {"one-line-fix": {"total": {"median": 14.3}}}}))
    config = {**CONFIG, "bench": {"results": "bench/results"}}
    assert not hasattr(dashboard, "speed") and not hasattr(dashboard, "Speed")
    page = dashboard.Reader(config, clock=noon).html()
    assert 'id="speed"' not in page and ">Speed<" not in page and "One line fix" not in page
    assert 'id="improve"' not in page  # nothing logged: no panel


def test_improves_tokens_are_each_tasks_recorded_tokens_and_read_no_card_on_github(home, history, monkeypatch):
    """Each card shows the tokens its task's record holds (improve.tokens_words), measured, predicted or none, as
    `colony improve` does, and the panel reads no card on GitHub for them."""
    asked: list = []
    monkeypatch.setattr(dashboard.wait, "gh", lambda *args: asked.append(args) or "{}")
    t0 = noon() - 3600
    log(history,
        {"kind": "task", "card": 11, "tier": "S", "minutes": 3, "tokens": 1_500_000, "tokens_how": "measured",
         "at": t0},
        {"kind": "task", "card": 12, "tier": "S", "minutes": 3, "tokens": 2_000_000, "tokens_how": "predicted",
         "at": t0 + 10},
        {"kind": "task", "card": 13, "tier": "S", "minutes": 3, "tokens": None, "tokens_how": "none", "at": t0 + 20})
    shown = dashboard.improve_report(CONFIG, noon())
    assert [(t.card, t.tokens) for t in shown.tasks] == [(13, "none recorded"), (12, "2.0M predicted"),
                                                         (11, "1.5M measured")]
    panel = html.unescape(dashboard.improve_html(shown, "o/r", noon()))
    for words in ("tokens 1.5M measured", "tokens 2.0M predicted", "tokens none recorded"):
        assert f'<span class="cost">{words}</span>' in panel
    assert "Colony has no real per-token price, so it shows no cost" in panel and "Cost:" not in panel
    reader = dashboard.Reader(CONFIG, clock=noon)
    monkeypatch.setattr(reader, "github", lambda now: None)  # the page's own minute of GitHub reads, apart
    assert "tokens 1.5M measured" in html.unescape(reader.html())
    assert asked == [] and not hasattr(dashboard, "card_cost") and not hasattr(reader, "card_costs")


def test_commits_come_from_the_local_branch_work_merges_into_and_link_to_github(home, monkeypatch):
    root = home / "repo"
    root.mkdir()
    author = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "dev", str(root)], check=True)
    for word in ("one", "two"):
        (root / word).write_text(word)
        subprocess.run(["git", *author, "-C", str(root), "add", word], check=True)
        subprocess.run(["git", *author, "-C", str(root), "commit", "-q", "-m", f"add {word}"], check=True)
    monkeypatch.chdir(root)
    found = dashboard.commits(CONFIG)
    assert [c.title for c in found] == ["add two", "add one"] and found[0].note == "dev"
    assert re.fullmatch(r"https://github\.com/acme/demo/commit/[0-9a-f]{40}", found[0].link)
    assert len(found[0].ref) == 7


def test_ask_about_this_copies_a_prompt_with_the_decisions_details_and_calls_no_model(page, home):
    needs = part(page, "needs")
    question = needs[needs.index("spend $5"):needs.index("merge dev into main")]
    assert "Your default: <b>no</b>" in question
    assert '<details class="facts" id="need-D1"><summary>Details</summary>' in question
    assert "<dt>Options</dt><dd>yes; no</dd>" in question and "<dt>Asked by</dt><dd>serdar-web-lead</dd>" in question
    ask = re.search(r'data-ask="([^"]+)" data-what="D1"', page)[1]
    prompt = html.unescape(ask)
    assert prompt.startswith("I'm looking at my Puffin Colony dashboard for acme/demo, at decision D1")
    assert "- Question: spend $5 on a test run" in prompt and "- Your default: no" in prompt
    assert "- Issue: https://github.com/acme/demo/issues/99" in prompt and "Help me decide" in prompt
    assert 'href="https://github.com/acme/demo/issues/99" rel="noreferrer" target="_blank">D1</a>' in needs
    assert "navigator.clipboard" in page and "anthropic.com" not in page  # the browser copies; nothing is sent
    assert str(home) not in prompt


def test_every_outside_link_opens_in_a_new_tab(page):
    outside = [a for a in re.findall(r"<a [^>]*>", page) if 'href="https://' in a]
    assert outside and all('target="_blank"' in a and 'rel="noreferrer"' in a for a in outside)


# The Open button and Refresh


def test_the_open_button_focuses_a_sessions_cmux_workspace_through_the_tokened_post(home, monkeypatch):
    now = time.time()
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "ws-AB12")
    monkeypatch.setenv("CMUX_SURFACE_ID", "sf-CD34")
    watch.write_pulse("demo", "builder-1", "helper", lead="serdar-web-lead", now=now)
    monkeypatch.delenv("CMUX_WORKSPACE_ID")
    monkeypatch.delenv("CMUX_SURFACE_ID")
    fixture_team(monkeypatch, now)
    monkeypatch.setattr(cli, "cmux_command", lambda: "/bin/cmux")
    reader = dashboard.Reader(CONFIG, clock=lambda: now)
    page = reader.html()
    assert '<button class="mini" type="button" data-open="builder-1"' in page
    stuck = page[page.index("</span>builder-5</span>"):]
    assert '<button class="mini" type="button" disabled title="No cmux workspace' in stuck[:stuck.index("</div>")]
    ran = []
    real_run = subprocess.run

    def run(argv, *rest, **kw):
        if argv and (argv[0] == "/bin/cmux" or argv[:2] == ["open", "-a"]):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0)
        return real_run(argv, *rest, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    httpd = serve(reader)
    port = httpd.server_port
    try:
        assert post(port, {"do": "focus", "name": "builder-1"}, None)[0] == 403
        assert post(port, {"do": "focus", "name": "builder-1"}, reader.token, origin="http://evil.example")[0] == 403
        assert ran == []  # refused: cmux never ran
        assert post(port, {"do": "focus", "name": "builder-1"}, reader.token) == (
            200, {"ok": True, "said": "builder-1's window is in front"})
        assert ran[:2] == [["/bin/cmux", "select-workspace", "--workspace", "ws-AB12"],
                           ["/bin/cmux", "focus-panel", "--panel", "sf-CD34", "--workspace", "ws-AB12"]]
        code, said = post(port, {"do": "focus", "name": "builder-5"}, reader.token)
        assert code == 409 and "no cmux window is known for builder-5" in said["error"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_refresh_reads_every_github_source_at_once_and_no_more_than_every_few_seconds(home, monkeypatch):
    now = noon()
    reads = fixture_team(monkeypatch, now)
    CLOCK[0] = now
    reader = dashboard.Reader(CONFIG, clock=lambda: CLOCK[0])
    for step in range(5):  # five page loads in 50 seconds: one GitHub reading
        CLOCK[0] = now + step * 10
        page = reader.html()
    assert len(reads) == 1
    assert '<button class="mini" id="again" type="button"' in page
    CLOCK[0] = now + 55
    assert reader.act({"do": "refresh"}) == "Read GitHub again"
    assert sorted(source for at, source in reads if at == now + 55) == sorted(dashboard.SOURCES)
    CLOCK[0] = now + 55 + dashboard.REFRESH_FLOOR - 1
    assert "so the page shows that reading" in reader.act({"do": "refresh"})
    assert len(reads) == 4  # a press too soon reads nothing
    CLOCK[0] = now + 60
    reader.html()
    assert len(reads) == 4  # the minute starts over from the press
    CLOCK[0] = now + 55 + dashboard.GITHUB_EVERY
    reader.html()
    assert len(reads) == 5
    page = reader.html()
    assert 'title="GitHub is read at most once a minute, or on Refresh">GitHub <time' in page


def test_4303_a_helper_row_with_an_estimate_shows_its_cards_summary_beside_the_title_and_one_without_only_the_title():
    summed = dashboard.row_html(dashboard.Row("builder-1", "working", 41, "login form on phones", 30, 12.0,
                                              summary="the login form fits a phone <390 px>"), "acme/demo")
    bare = dashboard.row_html(dashboard.Row("builder-5", "working", 42, "password reset mail", 30, 12.0), "acme/demo")
    assert ">login form on phones</a></b>" in summed
    assert ('<span class="plain" title="the login form fits a phone &lt;390 px&gt;">the login form fits a phone '
            '&lt;390 px&gt;</span>') in summed
    assert summed.index("login form on phones") < summed.index('class="plain"') < summed.index('class="tbar')
    assert ">password reset mail</a></b>" in bare and 'class="plain"' not in bare


SIGN_IN = "http://localhost:4199/as/{persona}?to={route}"
MAPPED = {**CONFIG, "journeys": {**test_journeys.RUN_CONFIG["journeys"], "sign_in": SIGN_IN}}


def test_the_journeys_view_draws_the_trunk_in_walk_order_with_each_branch_beside_its_step(home, tracked):
    trees, note = dashboard.trails(MAPPED, {})
    assert note == ""
    [trunk] = trees
    assert [s.id for s in trunk.spots] == ["start.enter-email", "onboarding.modules", "onboarding.week"]
    [branch] = trunk.branches["onboarding.modules"]
    assert [s.id for s in branch.spots] == ["student.berkeley.sources", "student.berkeley.calendar"]
    assert [s.colour for s in branch.spots] == ["unobserved", "planned"]
    page = dashboard.render(dashboard.View("demo", "acme/demo", noon(), journeys=trees))
    found = drawn(page)  # the map the page's script draws: the branch leaves Modules and comes back at Your week
    assert [(j["leaves_at"], j["returns_to"], j["steps"]) for j in found["journeys"]] == [
        ("", "", ["start.enter-email", "onboarding.modules", "onboarding.week"]),
        ("onboarding.modules", "onboarding.week", ["student.berkeley.sources", "student.berkeley.calendar"])]
    sources = found["steps"]["student.berkeley.sources"]
    assert (sources["name"], sources["checks"], sources["words"]) == ("Sources step", 1, "never observed")
    assert 'Journeys <span class="n">· 5 steps · 4 never observed · 1 planned</span>' in page
    assert 'data-jgo="walk"' in page and 'data-jgo="fit"' in page and "data-jdir" not in page


def drawn(page: str) -> dict:
    """The map JSON the Journeys view hands its script."""
    return json.loads(page.split('<script type="application/json" id="j-data">')[1].split("</script>")[0])


def test_the_journeys_data_closes_no_script_whatever_a_step_says(home, tracked):
    [trunk] = dashboard.trails(MAPPED, {})[0]
    trunk.spots[0].name = "</script><script>alert(1)</script>"
    page = dashboard.journeys_html([trunk], "")
    assert "</script><script>alert(1)" not in page
    assert drawn(page)["steps"]["start.enter-email"]["name"] == "</script><script>alert(1)</script>"


def test_a_branch_whose_step_is_on_no_trunk_is_drawn_after_the_trunks(home, tracked):
    test_journeys.broken(tracked, "journeys/student/berkeley.md", 'leaves_at = "onboarding.modules"',
                         'leaves_at = "elsewhere"')
    trunk, branch = dashboard.trails(MAPPED, {})[0]
    assert trunk.branches == {} and branch.name == "berkeley-student"
    assert [(j["name"], j["leaves_at"]) for j in drawn(dashboard.journeys_html([trunk, branch], ""))["journeys"]][1:] \
        == [("berkeley-student", "elsewhere")]


def test_a_project_with_no_map_shows_no_journeys_view(home):
    assert dashboard.trails(CONFIG, {}) == ([], "")
    assert 'id="journeys"' not in dashboard.render(dashboard.View("demo", "acme/demo", noon()))


def test_a_step_links_to_its_sign_in_as_its_persona_at_its_route_or_says_why_not(home, tracked):
    [trunk] = dashboard.trails(MAPPED, {})[0]
    sources = trunk.branches["onboarding.modules"][0].spots[0]
    assert sources.link == "http://localhost:4199/as/maya-at-sources?to=/student" and sources.why == ""
    start = trunk.spots[0]  # its check runs_as maya, which never stands in for a start_as, and it has no route
    assert start.link == "" and start.why == "no persona stands at this step; the step has no route"
    step = journeys.Step("a.b", "j", "p", 1, route="/student?view=setup&step=school", start_as="tomás",
                         checks=[journeys.Check("says", runs_as="a fresh address")])
    assert dashboard.step_link(journeys.Settings(sign_in=SIGN_IN), step) == (
        "http://localhost:4199/as/tom%C3%A1s?to=/student%3Fview%3Dsetup%26step%3Dschool", "")
    step.start_as = ""
    assert dashboard.step_link(journeys.Settings(sign_in=SIGN_IN), step) == ("", "no persona stands at this step")
    assert dashboard.step_link(journeys.Settings(), journeys.Step("a.b", "j", "p", 1)) == (
        "", "[journeys] sign_in is not set; no persona stands at this step; the step has no route")
    found = drawn(dashboard.journeys_html([trunk], ""))["steps"]
    assert found["student.berkeley.sources"]["link"] == "http://localhost:4199/as/maya-at-sources?to=/student"
    assert (found["start.enter-email"]["link"], found["start.enter-email"]["why"]) == (
        "", "no persona stands at this step; the step has no route")


def test_a_steps_last_walk_and_look_show_on_it_once_recorded(home, tracked):
    journeys.record_walks(MAPPED, "walk", {"student.berkeley.sources": "pass"}, "b1")
    journeys.record_walks(MAPPED, "look", {"student.berkeley.sources": "fail"}, "b1")
    [trunk] = dashboard.trails(MAPPED, {})[0]
    sources = trunk.branches["onboarding.modules"][0].spots[0]
    today = time.strftime("%Y-%m-%d")
    assert (sources.walk, sources.look) == (f"pass on {today}", f"fail on {today}")
    assert trunk.spots[0].walk == ""


def test_a_steps_panel_shows_its_failing_output_its_checks_and_its_open_cards(home, tracked):
    step = test_journeys.berkeley(tracked)
    (tracked / f"{test_journeys.TEST}.fail").write_text("")
    assert journeys.run_checks(MAPPED, tracked, [step])[step.checks[0].by]["result"] == "fail"
    cards = {7: progress.Card(7, "Modules", "In progress", steps=["onboarding.modules", step.id]),
             3: progress.Card(3, "Week", "Done", steps=["onboarding.week"])}
    [trunk] = dashboard.trails(MAPPED, cards)[0]
    sources = trunk.branches["onboarding.modules"][0].spots[0]
    assert (sources.colour, sources.output, sources.cards) == (
        "failing", "/journeys/output?step=student.berkeley.sources", [7])
    [proof] = sources.proofs
    assert (proof["says"], proof["how"], proof["result"]) == (step.checks[0].says, "test", "fail") and proof["at"]
    drawn_step = dashboard.journeys_view.step_data(sources, dashboard.COLOUR_WORDS, "acme/demo")
    assert (drawn_step["proof"], drawn_step["declared"], proof["proof"]) == (  # a render test reads as one
        "unit or render test", True, "unit or render test")
    modules, week = trunk.spots[1:]
    assert dashboard.journeys_view.step_data(modules, dashboard.COLOUR_WORDS, "acme/demo")["cards"] == [
        {"n": 7, "url": "https://github.com/acme/demo/issues/7"}]
    assert (modules.output, week.cards) == ("", [])  # nothing of Modules fails, and Week's card is done
    reader = dashboard.Reader(MAPPED)
    assert reader.output(step.id).startswith(f"{step.checks[0].by} failed at ")
    with pytest.raises(cli.ColonyError, match="no step 'nope'"):
        reader.output("nope")
    with pytest.raises(cli.ColonyError, match="no check of onboarding.week failed"):
        reader.output("onboarding.week")


def test_the_output_control_reads_no_file_outside_colonys_runs(home, tracked):
    step = test_journeys.berkeley(tracked)
    (tracked / "secret.txt").write_text("not for the page")
    head = test_journeys.git(tracked, "rev-parse", "HEAD")  # a run on a commit the clone lacks shows no output
    journeys.record_runs(MAPPED, {step.checks[0].by: {"result": "fail", "commit": head, "at": noon(),
                                                     "log": str(tracked / "secret.txt")}})
    shown = dashboard.Reader(MAPPED).output(step.id)
    assert "not for the page" not in shown and shown.endswith("Colony kept no output for this run")
