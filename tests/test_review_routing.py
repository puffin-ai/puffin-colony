from types import SimpleNamespace
import json
from colony import batch, wait
from test_batch import batch_args, config, repo, stubs  # noqa: F401  the batch fixtures

def test_done_for_another_branch_cannot_complete_a_request(monkeypatch):
    b = SimpleNamespace(project={'repo':'example/demo'}, cards={'12':'builder-2/12'},lead='pat-lead',config={})
    comment={"createdAt":"2026-12-16T19:01:00Z","body":"for other-lead: done, builder-3/79 pushed, fast check: passed (from builder-3)"}
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"comments":[comment]}))
    assert not batch.owner_done(b,'12','2026-12-16T19:00:00Z')


# The positive cases beside the review's: the done line that names the request and comes from its builder ends its
# own wait; a stale, a duplicate or another builder's line never does.

RID = "fix-b1-r1-12-builder-2-abc1234"


def waiting():
    request = {"id": RID, "builder": "builder-2", "status": "waiting", "card": "12"}
    return SimpleNamespace(project={'repo': 'example/demo'}, cards={'12': 'builder-2/12'}, lead='pat-lead', config={},
                           state={"owners": {"12": RID}, "owner_requests": {RID: request}}), request


def serve(monkeypatch, *bodies):
    comments = [{"createdAt": f"2026-12-16T19:0{i + 1}:00Z", "body": body} for i, body in enumerate(bodies)]
    monkeypatch.setattr(wait, "gh", lambda *args: json.dumps({"comments": comments}))


def test_the_builders_done_line_naming_its_request_ends_its_own_wait(monkeypatch):
    b, request = waiting()
    serve(monkeypatch, f"for pat-lead: done {RID}, builder-2/12 pushed, fast check: passed (from builder-2)")
    assert batch.owner_done(b, '12', '2026-12-16T19:00:00Z').startswith(f"done {RID}, builder-2/12 pushed")
    assert request["replied"] == "2026-12-16T19:01:00Z"  # the next look starts after it


def test_a_stale_a_duplicate_or_another_builders_done_line_never_ends_the_wait(monkeypatch):
    b, request = waiting()
    serve(monkeypatch,
          "for pat-lead: done, builder-2/12 pushed, fast check: passed (from builder-2)",  # no id
          "for pat-lead: done fix-b1-r0-12-builder-2-0000000, pushed (from builder-2)",  # an older request
          f"for pat-lead: done {RID}0, pushed (from builder-2)",  # an id that only starts like it
          f"for pat-lead: done {RID}, builder-3/12 pushed (from builder-3)")  # the id, from another builder
    assert batch.owner_done(b, '12', '2026-12-16T19:00:00Z') == ""
    assert batch.owner_done(b, '12', '2026-12-16T19:00:00Z') == ""  # a second look adds nothing twice
    assert len(request["stale"]) == 3  # the builder's own lines that answered nothing, kept on the request
    serve(monkeypatch, f"for pat-lead: done {RID}, builder-2/12 pushed (from builder-2)")
    request["status"] = "answered"  # answered once already: the same line again is a duplicate
    assert batch.owner_done(b, '12', '2026-12-16T19:00:00Z') == ""


def test_a_done_line_with_no_new_commit_is_a_retry_and_the_wait_goes_on(monkeypatch, repo, config, stubs, capsys):
    from pathlib import Path

    from test_batch import commit, git, owned

    owned(monkeypatch, lambda name: True)
    calls = []

    def done(b, card, since):
        calls.append(since)
        if len(calls) == 2:  # the first done line came before any commit; the second after one
            git(repo, "checkout", "-q", "card/b")
            commit(repo, {"b.txt": "b2\n"}, "fix findings")
            git(repo, "checkout", "-q", "main")
        return "done"

    monkeypatch.setattr(batch, "owner_done", done)
    assert batch.run_batch(config, batch_args(repo, "12=card/b")) == 0
    out = capsys.readouterr().out
    assert "posted done for fix-b1-r1-12-card-" in out and "with no new commit on card/b, so the round goes on" in out
    minutes = (Path(config["project"]["worktrees"]) / "demo-batch-b1" / ".colony" / "reports" / "b1" /
               "minutes.md").read_text()
    assert "owner-retry-r1-12 0.0" in minutes and "owner-work-r1-12" in minutes and "fix-r1-12" not in minutes
    assert "done in round 2" in out
