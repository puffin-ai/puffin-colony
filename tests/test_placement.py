"""Tests for [placement]: a project keeps an area's cards on given systems, such as Puffin's backend off Windows,
whose uv.lock leaves Windows out, so a backend card on a Windows helper ended with a fast check that failed or never
ran (hosting.misplaced, `colony take`, a lead's start line)."""
import argparse
import time

import pytest

from colony import cli, host as host_part, hosting, presence, wait
from test_folders import as_helper, as_lead, board, card_says, take  # noqa: F401  (fixtures)
from test_hi import CONFIG, GitHub, config, github, home, host, lead  # noqa: F401  (fixtures)

HERE = "pc-1"


def placed(config: dict) -> dict:
    return {**config, "checks": {"areas": {"backend": ["apps/backend/"], "web": ["apps/web/"]}},
            "placement": {"backend": ["darwin", "linux"]}, "people": {"ana": {"login": "ana-gh"}}}


def helper(name: str, computer: str) -> presence.Status:
    return presence.Status(name, "helper", person="ana", lead="ana-engine-lead", computer=computer, at=time.time())


def add_host(github: GitHub, computer: str, system: str) -> None:
    """A live host's status, which counts only from its own person's login."""
    status = presence.Status(f"host-{computer}", "host", person="ana", computer=computer, at=time.time(),
                             host={"os": system, "open_now": 2, "cores": 8})
    github.add(status)
    github.comments[-1]["user"] = {"login": "ana-gh"}


@pytest.fixture
def windows(monkeypatch, github):
    """This computer is HERE, on Windows, and ana-engine-lead holds apps/."""
    monkeypatch.setattr(presence, "computer", lambda: HERE)
    monkeypatch.setattr(host_part, "system", lambda: "windows")
    github.add(lead(name="ana-engine-lead", folders=["apps/"], computer=HERE))
    return github


def test_a_backend_card_skips_a_windows_helper_and_names_one_that_fits(home, config, windows, board, monkeypatch):
    as_helper(monkeypatch, "builder-1", "ana-engine-lead")
    card_says(monkeypatch, windows, "Folders: apps/backend/")
    windows.add(helper("builder-2", "mac-1"))
    add_host(windows, "mac-1", "darwin")
    with pytest.raises(cli.ColonyError) as refused:
        take(placed(config), 12)
    assert str(refused.value) == (
        "card #12 touches backend, which [placement] keeps on macOS or Linux, and builder-1 runs on Windows (pc-1): "
        'hand it to builder-2, on mac-1: `colony post 12 builder-2 "start: …"`')
    assert board == []  # the card stays unmarked for the helper that fits
    card_says(monkeypatch, windows, "Folders: apps/web/")
    assert take(placed(config), 13) == 0  # a web card still goes anywhere
    card_says(monkeypatch, windows, "Folders: apps/backend/")
    assert take(config, 14) == 0  # with no [placement], placement stays as it is


def test_a_parent_folder_touches_the_placed_area_inside_it(home, config, windows, board, monkeypatch):
    as_helper(monkeypatch, "builder-1", "ana-engine-lead")
    card_says(monkeypatch, windows, "Folders: apps/")
    add_host(windows, "box", "linux")
    with pytest.raises(cli.ColonyError, match=r"open a helper on box: `colony open builder-\d+ --on box`"):
        take(placed(config), 12)


def test_a_lead_cannot_start_a_windows_helper_on_a_backend_card(home, config, windows, monkeypatch):
    as_lead(monkeypatch, "ana-engine-lead")
    card_says(monkeypatch, windows, "Folders: apps/backend/")
    windows.add(helper("builder-1", "win-2"))
    add_host(windows, "win-2", "windows")
    monkeypatch.setattr(host_part, "system", lambda: "darwin")  # this computer fits
    line = argparse.Namespace(card=12, to="builder-1", sentence=["start: take #12"], urgent=False, withdraw=None,
                              person=None, attach=None, dry_run=False)
    with pytest.raises(cli.ColonyError, match=r"builder-1 can't start #12: .* builder-1 runs on Windows \(win-2\): "
                                              r"open a helper here: `colony open builder-\d+`"):
        wait.post(placed(config), line)
    assert not any(call[:2] == ("issue", "comment") for call in windows.calls)  # nothing was posted


def test_a_helper_whose_system_is_unknown_is_not_refused(home, config, windows):
    alive = [helper("builder-1", "far-away")]
    assert hosting.misplaced(placed(config), alive, 12, ["apps/backend/"], "builder-1", "far-away",
                             "ana-engine-lead") == ""


def test_placement_names_only_known_areas_and_systems(home, host):
    (host / ".colony").mkdir()
    base = CONFIG + '[checks]\nareas = { backend = ["apps/backend/"] }\n'
    (host / ".colony" / "colony.toml").write_text(base + '[placement]\nbackend = ["darwin", "linux"]\n')
    assert hosting.placement(cli.load_config()) == {"backend": ["darwin", "linux"]}
    (host / ".colony" / "colony.toml").write_text(base + '[placement]\napi = ["linux"]\n')
    with pytest.raises(cli.ColonyError, match=r"\[placement\] names 'api', which \[checks\] areas doesn't hold"):
        cli.load_config()
    (host / ".colony" / "colony.toml").write_text(base + '[placement]\nbackend = ["macos"]\n')
    with pytest.raises(cli.ColonyError, match=r"\[placement\] backend lists systems from windows, darwin, linux"):
        cli.load_config()
