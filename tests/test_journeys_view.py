"""Tests for the Journeys view's step panel: its Verification, Validation and Cards sections (journeys_view.sections)."""
from colony import dashboard, journeys_view


def test_a_step_with_tests_walks_and_cards_shows_verification_validation_and_cards_in_that_order():
    spot = dashboard.Spot(id="a.b", name="B", colour="verified", checks=3, cards=[4566], look="pass on 2026-12-11", proofs=[
        {"says": "The bar reads Step 1", "how": "walk", "result": "pass", "at": 2.0},
        {"says": "The title shows", "how": "test", "result": "fail", "at": 1.0},
        {"says": "Saves the pick", "how": "none", "result": "", "at": None}])
    found = journeys_view.step_data(spot, dashboard.COLOUR_WORDS, "acme/demo")["sections"]
    assert [s["title"] for s in found] == ["Verification", "Validation", "Cards"]
    assert [r["says"] for r in found[0]["rows"]] == ["The title shows", "Saves the pick"]
    assert [(r["says"], r["result"]) for r in found[1]["rows"]] == [("The bar reads Step 1", "pass"),
                                                                    ("Your last look", "pass")]
    assert found[2]["rows"] == [{"says": "#4566", "url": "https://github.com/acme/demo/issues/4566"}]


def test_a_step_with_no_test_walk_or_card_says_so_in_each_section():
    spot = dashboard.Spot(id="a.b", name="B", colour="planned", checks=0)
    found = journeys_view.step_data(spot, dashboard.COLOUR_WORDS, "")["sections"]
    assert [(s["title"], s["rows"], s["empty"]) for s in found] == [
        ("Verification", [], "No test checks this step yet."),
        ("Validation", [], "No persona walk or look of this step yet."),
        ("Cards", [], "No open card names this step.")]
