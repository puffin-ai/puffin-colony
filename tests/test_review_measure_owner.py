from pathlib import Path

from colony import measure
from test_batch import repo, config, stubs, owned, git, commit, batch, batch_args


def test_returning_to_owner_is_still_rework(repo, config, stubs, monkeypatch):
    owned(monkeypatch, lambda name: True)

    def done(b, card, since):
        git(repo, "checkout", "-q", "card/b")
        commit(repo, {"b.txt": "b2\n"}, "fix findings")
        git(repo, "checkout", "-q", "main")
        return "done, card/b pushed, fast check: passed"

    monkeypatch.setattr(batch, "owner_done", done)
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    print((reports / "minutes.md").read_text())
    row = measure.read_folder(reports)
    assert row["cards"] == [12]
    print(row["fixed"], row['minutes'])
    assert 12 in row["fixed"]


def test_measure_keeps_time_and_first_pass_equal_when_only_worker_changes(tmp_path):
    records = []
    for worker in ("fix", "owner"):
        folder = tmp_path / worker
        folder.mkdir()
        (folder / "pr.md").write_text("- Closes #12, from `origin/builder-1/12`\n")
        (folder / "minutes.md").write_text(f"17:52 review-r1 2.3 $2.01\n18:02 {worker}-r1-12 45.0\n")
        row = dict(measure.read_folder(folder), merged=True, reverted=False)
        metrics = measure.rollup([row])
        records.append((measure.gate_minutes(row),metrics['right_first_time']['value']))
    print(records)
    assert records[0] == records[1]


# The positive cases beside the review's: a card reworked by its builder and then a fixer counts once, the owner's
# time is read apart and never added twice, and the batch writes those lines and says who took the card over.

def test_a_card_its_builder_then_a_fixer_both_worked_counts_once_and_the_owner_time_is_read_apart(tmp_path):
    import pytest

    folder = tmp_path / "b"
    folder.mkdir()
    (folder / "pr.md").write_text("- Closes #12, from `origin/builder-1/12`\n- Closes #13, from `origin/builder-2/13`\n"
                                  "- Closes #14, from `origin/builder-3/14`\n")
    (folder / "minutes.md").write_text(
        "17:52 review-r1 2.3 $2.01\n17:55 owner-r1-12 45.0\n17:55 owner-wait-r1-12 45.0\n"
        "18:40 owner-fallback-r1-12 0.0\n18:40 fix-r1-12 10.0 $1.50\n17:55 fix-r1-13 20.0 $0.90\n")
    row = dict(measure.read_folder(folder), merged=True, reverted=False)
    assert row["fixed"] == {12, 13} and row["requests"] == {(1, 12), (1, 13)}  # #12 once, though two worked on it
    assert row["owner"] == {"wait": 45.0, "fallbacks": 1}  # apart, and not in the steps
    assert measure.gate_minutes(row) == pytest.approx(2.3 + 45 + 10 + 20)  # summed steps
    assert row["elapsed"] == pytest.approx(2.3 + 45 + 10)  # on the clock: #13's fixer ran beside the owner's wait
    metrics = measure.rollup([row])
    assert metrics["right_first_time"]["value"] == round(1 / 3, 3) and metrics["rework_requests"]["value"] == 2
    assert metrics["owner"]["value"] == {"wait": 45.0, "fallbacks": 1}
    # the owner's follow-up has no price in any report: unknown, and the cost is never compared on it
    assert metrics["unpriced"]["value"]["owner follow-up"] == "unknown (1 run)"
    assert metrics["dollars"]["missing"] == ["owner follow-up unpriced in 1 run"]
    assert measure.not_compared(metrics["dollars"], measure.rollup([])["dollars"]).startswith(
        "not compared, inputs unread: this period: owner follow-up unpriced in 1 run")
    assert not measure.not_compared(metrics["right_first_time"], metrics["right_first_time"])


def test_a_builder_gone_mid_wait_hands_its_card_to_a_fixer_on_the_record_and_the_card_counts_once(
        repo, config, stubs, monkeypatch, capsys):
    import json

    looks = iter([True, False])  # live when the round starts, gone at its first look
    sent = owned(monkeypatch, lambda name: next(looks, False))
    monkeypatch.setattr(batch, "owner_done", lambda b, card, since: "")
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    lines = [line.split()[1] for line in (reports / "minutes.md").read_text().splitlines()
             if line[:1].isdigit()]
    assert [x for x in lines if "-12" in x] == ["owner-r1-12", "owner-wait-r1-12", "owner-fallback-r1-12",
                                                 "fix-r1-12", "fix-check-r1-12"]
    row = measure.read_folder(reports)
    assert row["fixed"] == {12} and row["requests"] == {(1, 12)} and row["owner"]["fallbacks"] == 1
    result = (reports / "result.md").read_text()
    assert "Findings moved from a builder to a fixer:\n- Round 1, #12: from card to a fixer at " in result
    state = json.loads((reports / "state.json").read_text())
    [request] = state["owner_requests"].values()
    assert request["status"] == "fixer" and request["builder"] == "card" and request["card"] == "12"
    assert request["id"] in result
    [(to, told, card)] = [s for s in sent if "moved to a fixer" in s[1]]  # the builder hears it on the card
    assert (to, card) == ("card", 12) and request["id"] in told and "push nothing more" in told
