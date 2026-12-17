from test_asked import CONFIG, boot, repo, run, typed
from colony import cli

def test_unrelated_yes_before_new_plan_is_not_approval(repo, capsys):
    typed("yes please")
    run(capsys, "plan", "new", "Make Local faster")
    try:
        code,out=run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x less time to the preview", "--approved", "yes please")
    except cli.ColonyError:
        return
    print(code,out)
    assert "stretched" not in boot.read_plan(CONFIG,"ana-main-lead")

def test_a_refusal_is_not_approval(repo, capsys):
    run(capsys, "plan", "new", "Make Local faster")
    typed("No, do not change the target")
    try:
        code,out=run(capsys, "plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x less time to the preview", "--approved", "No, do not change the target")
    except cli.ColonyError:
        return
    print(code,out)
    assert "stretched" not in boot.read_plan(CONFIG,"ana-main-lead")


def test_a_yes_typed_after_its_proposal_is_shown_is_recorded_as_approval(repo, capsys):
    """The positive case beside the review's: a scoped approval still works, tied to its proposal's decision."""
    from colony import decisions

    stretch = ["plan", "stretch", "--baseline", "make bench: 41 s", "--target", "10x less time to the preview"]
    run(capsys, "plan", "new", "Make Local faster")
    code, out = run(capsys, *stretch)
    assert "kept as proposal D1" in out and "stretched" not in boot.read_plan(CONFIG, "ana-main-lead")
    typed("yes please")
    code, out = run(capsys, *stretch, "--approved", "yes please")
    held = boot.read_plan(CONFIG, "ana-main-lead")["stretched"]
    assert held["decision"] == "D1" and held["target"] == "10x less time to the preview"
    assert decisions.approved(CONFIG, "D1") and boot.stretch_void(CONFIG, boot.read_plan(CONFIG, "ana-main-lead")) == ""
