"""Use Colony's fake GitHub and worker fixtures to check the merge decision."""
from pathlib import Path

from test_batch import batch, batch_args, config, guard_says, repo, stubs


def test_failed_walk_still_blocks_automatic_merge_in_once_mode(repo, config, stubs, monkeypatch):
    monkeypatch.setenv("COLONY_STUB_MODE", "clean")
    config["safety"] = {"merge_into": ["main"]}
    config["gate"]["walk"] = True
    config["gate"]["walk_paths"] = [""]
    guard_says(monkeypatch)
    monkeypatch.setattr(batch, "screen_mode", lambda b: ("away", "once", "review test"))

    def failing_walk(b, r, head, changed):
        (b.reports / f"walk-{r}.md").write_text(
            "walk: fail\nform: fail\nform — the save does nothing — shots/form.png — b.txt:1\n"
        )

    monkeypatch.setattr(batch, "walk_round", failing_walk)
    batch.run_batch(config, batch_args(repo, "11=card/a", "12=card/b"))
    reports = Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1"
    assert "walk: fail" in (reports / "walk-1.md").read_text()
    assert "pr\nmerge" not in stubs["gh"].read_text(), (reports / "result.md").read_text()
