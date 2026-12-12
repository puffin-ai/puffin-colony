"""Tests for the research run every [research] every_days, and for the check that its findings bind something."""
import argparse

from colony import cli, research, wait

CONFIG = {"project": {"name": "demo", "repo": "acme/demo", "base": "dev"}, "accounts": {}}
DAY = 86400


def test_a_run_is_due_on_a_new_clone_and_again_every_days_after_the_last(no_research_run, capsys):
    opened = []
    start = no_research_run
    assert start(CONFIG, now=1000 * DAY, opener=lambda config, args: opened.append(args.question)).startswith(
        "started the research run")
    assert start(CONFIG, now=1013 * DAY, opener=lambda config, args: opened.append(args.question)) == ""  # not due
    assert start(CONFIG, now=1014 * DAY, opener=lambda config, args: opened.append(args.question)) != ""
    assert len(opened) == 2
    assert "`.colony/research-sources.md` first" in opened[0] and "cost, caching, review loops, model choice" in \
        opened[0]
    assert "knowledge/research/agent-orchestration/agent-orchestration-research-" in opened[0]
    assert "colony research --check" in opened[0]
    said = research.due_text(CONFIG, now=1014 * DAY)
    assert said.startswith("The next research run is due ") and "every 14 days" in said
    assert research.due_text({**CONFIG, "research": {"every_days": 0}}).startswith("The research run is off")


def test_two_passes_at_once_start_the_run_once(no_research_run):
    """The stamp is written before the researcher opens, so a pass that comes while it opens never starts another."""
    opened = []

    def opener(config, args):
        opened.append(args)
        assert no_research_run(CONFIG, now=1000 * DAY + 1, opener=opener) == ""  # a second pass, while it opens

    assert no_research_run(CONFIG, now=1000 * DAY, opener=opener) != ""
    assert len(opened) == 1 and opened[0].background and not opened[0].dry_run


def test_a_run_no_account_takes_keeps_the_last_date_and_tries_again_later(no_research_run):
    def refused(config, args):
        raise cli.ColonyError("no account has room")

    assert no_research_run(CONFIG, now=1000 * DAY, opener=lambda c, a: None) != ""
    assert no_research_run(CONFIG, now=1014 * DAY, opener=refused) == \
        "the research run was not started: no account has room"
    stamp = wait.read_json(research.stamp_path(), {})
    assert stamp["started"] == 1000 * DAY
    assert no_research_run(CONFIG, now=1014 * DAY + 60, opener=refused) == ""  # not before RETRY
    assert no_research_run(CONFIG, now=1014 * DAY + research.RETRY, opener=lambda c, a: None) != ""


REPORT = """# Report

## Findings and their rules

| Finding | Rule line | Check | Count today | Owner |
| --- | --- | --- | --- | --- |
| Cache the prompt prefix | [costs.md](../../.colony/rules/costs.md#caching): must cache | `tests/test_cache.py` | 0 | lead |
| Route easy steps to a smaller model | none | planned: [#4601](https://github.com/acme/demo/issues/4601) | 3 | lead |
| Review once per batch | [review.md](../../.colony/rules/review.md#rounds): must review | none | 0 | lead |
| Watch the queue | | | 0 | lead |

## My judgment
"""


def ask(**flags):
    """`colony research` with these flags and no question."""
    return cli.research(CONFIG, argparse.Namespace(**{"question": None, "due": False, "check": None, **flags}))


def test_check_names_each_finding_that_binds_no_rule_line_with_a_check_and_no_card(tmp_path, capsys):
    report = tmp_path / "report.md"
    report.write_text(REPORT)
    assert ask(check=str(report)) == 1
    out = capsys.readouterr().out
    assert "Review once per batch" in out and "Watch the queue" in out
    assert "Cache the prompt prefix" not in out and "smaller model" not in out
    report.write_text(REPORT.split("| Review once")[0])
    assert ask(check=str(report)) == 0
    report.write_text("# Report\n\nNo table.\n")
    assert research.unbound(report.read_text()) == ['the report has no "Findings and their rules" table']


def test_due_says_when_the_next_run_is(capsys):
    assert ask(due=True) == 0
    assert "due now, on the watchdog's next pass (never ran on this clone, every 14 days)" in capsys.readouterr().out
