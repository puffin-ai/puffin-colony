"""The Journeys view's step panel: its Verification, Validation and Cards sections (journeys_view.sections)."""
from pathlib import Path

from colony import dashboard, journeys_view

PASS = {"says": "the sources list shows bCourses", "how": "test", "result": "pass", "at": 1796900000.0}
UNNAMED = {"says": "each source shows its last sync", "how": "none", "result": "", "at": None}
WALK = {"says": "a student finds their sources", "how": "walk", "result": "fail", "at": 1796900100.0}
LOOK = {"says": "the list reads at a glance", "how": "look", "result": "pass", "at": 1796900200.0}


def panel(spot: dashboard.Spot) -> list[tuple]:
    return [(s["title"], s["kind"], s["items"], s["empty"])
            for s in journeys_view.step_data(spot, dashboard.COLOUR_WORDS, "acme/demo")["sections"]]


def test_a_steps_panel_shows_its_tests_its_walks_and_looks_and_its_cards_in_three_sections_in_that_order():
    """#4566: the panel ran a step's checks and cards together; now tests verify, walks and looks validate, and the
    cards that name the step come last, each in its own section."""
    spot = dashboard.Spot("student.berkeley.sources", "Sources", "red", 4, proofs=[WALK, PASS, LOOK, UNNAMED],
                          cards=[7, 12])
    assert panel(spot) == [
        ("Verification", "checks", [PASS, UNNAMED], "No test checks this step yet"),
        ("Validation", "checks", [WALK, LOOK], "No persona walk or look of this step yet"),
        ("Cards", "cards", [{"n": 7, "url": "https://github.com/acme/demo/issues/7"},
                            {"n": 12, "url": "https://github.com/acme/demo/issues/12"}],
         "No open card names this step")]


def test_a_step_with_no_checks_and_no_cards_keeps_each_section_with_its_empty_line():
    spot = dashboard.Spot("onboarding.week", "Week", "grey", 0)
    assert [(title, items, empty) for title, _, items, empty in panel(spot)] == [
        ("Verification", [], "No test checks this step yet"),
        ("Validation", [], "No persona walk or look of this step yet"),
        ("Cards", [], "No open card names this step")]


def test_the_panels_script_draws_the_sections_the_data_gives_and_no_list_of_its_own():
    script = Path(journeys_view.__file__).read_text(encoding="utf-8")
    assert "s.sections.forEach" in script and "sc.empty" in script
    assert "s.proofs" not in script and "s.cards" not in script and "Open cards" not in script
