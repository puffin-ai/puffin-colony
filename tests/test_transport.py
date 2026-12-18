"""Tests for colony/transport.py: a stand-in `gh` on PATH logs its calls, so nothing reaches GitHub. Every line goes
as an issue comment, and `transport.send` is the one place that posts it."""
import json
import subprocess
import sys
from argparse import Namespace
from importlib import resources
from pathlib import Path

import pytest

from conftest import stub_path
from colony import cli, transport, wait

STUB = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).resolve().parent
with open(here / "calls.jsonl", "a") as log:
    body = [sys.stdin.buffer.read().decode("utf-8")] if "--body-file" in sys.argv else []  # a long body comes on stdin
    log.write(json.dumps(sys.argv[1:] + body) + "\\n")
sys.stdout.write("https://github.com/acme/demo/issues/12#issuecomment-1\\n")
"""
GITHUB = {"project": {"repo": "acme/demo", "name": "demo"}}


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A temporary HOME and the stand-in gh first on PATH; returns a reader of the calls it got."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(STUB.replace("{python}", sys.executable))
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", stub_path(bin_dir))
    monkeypatch.setenv("COLONY_PERSON", "ana")
    log = bin_dir / "calls.jsonl"
    return lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_line_goes_as_one_comment_on_its_card(gh):
    assert transport.send(GITHUB, "lead", "for lead: done, b/1 pushed (from builder-1)", card=12) == 12
    assert gh() == [["issue", "comment", "12", "--repo", "acme/demo", "--body",
                     "for lead: done, b/1 pushed (from builder-1)"]]


@pytest.mark.parametrize("value", ["relay", "carrier-pigeon"])
def test_a_transport_other_than_github_is_refused_with_how_to_fix_it(gh, value):
    with pytest.raises(cli.ColonyError, match=f"transport = '{value}' is gone: every line goes by GitHub now"):
        transport.send({**GITHUB, "messages": {"transport": value}}, "lead", "for lead: done (from b)", card=12)
    assert gh() == []


def test_an_older_configs_github_transport_line_still_works(gh):
    transport.send({**GITHUB, "messages": {"transport": "github"}}, "lead", "for lead: done (from b)", card=12)
    assert len(gh()) == 1


@pytest.mark.parametrize("line, why", [
    ("for builder-1: use ghp_abcdefghijklmnopqrstuvwxyz0123456789 (from lead)", "a token"),
    ("for builder-1: the key is s3cr3t-value-0123456789 (from lead)", "the value of $DEMO_API_KEY"),
])
def test_a_line_never_carries_a_secret(gh, monkeypatch, line, why):
    monkeypatch.setenv("DEMO_API_KEY", "s3cr3t-value-0123456789")
    with pytest.raises(cli.ColonyError, match="never carries a secret") as raised:
        transport.send(GITHUB, "builder-1", line, card=12)
    assert why in str(raised.value) and "s3cr3t" not in str(raised.value)
    assert gh() == []


# colony post: every card line, from builders and the lead


@pytest.mark.parametrize("session, to, sentence, urgent, line", [
    ("builder-2", "lead", "blocked: the test database won't start", False,
     "for lead: blocked: the test database won't start (from builder-2)"),
    ("builder-2", "Lead", "main is  red", True, "for lead: urgent: main is red (from builder-2)"),
    ("lead", "builder-2", "start: this card", False, "for builder-2: start: this card (from lead)"),
    ("builder-2", "lead", "done, builder-2/41 pushed, 12 passed", False,
     "for lead: done, builder-2/41 pushed, 12 passed (from builder-2)"),
])
def test_post_sends_a_card_line_as_a_comment(gh, sized_card, monkeypatch, capsys, session, to, sentence, urgent, line):
    from colony import board

    monkeypatch.setattr(board, "set_fields", lambda config, card, pairs: pairs)  # a done's board move, tested below
    monkeypatch.setenv("COLONY_SESSION", session)
    assert wait.post(GITHUB, Namespace(card=41, to=to, sentence=sentence, urgent=urgent)) == 0
    assert capsys.readouterr().out == f"#41 {line}\n"
    assert gh() == [["issue", "comment", "41", "--repo", "acme/demo", "--body", line]]


def test_post_is_a_command_on_the_command_line(gh, tmp_path):
    host = tmp_path / "host"
    (host / ".colony").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(host)], check=True)
    (host / ".colony" / "colony.toml").write_text(Path(str(resources.files("colony") / "colony.toml.example")).read_text())
    env = {"HOME": str(tmp_path), "PATH": stub_path(tmp_path / 'bin'), "COLONY_SESSION": "builder-2"}
    run = subprocess.run([sys.executable, "-m", "colony", "post", "#41", "lead", "done, builder-2/41 pushed"],
                         capture_output=True, text=True, cwd=host, env=env)
    assert run.returncode == 0, run.stderr
    assert run.stdout == "#41 for lead: done, builder-2/41 pushed (from builder-2)\n"
    # The comment goes first; then the done line looks for the board to move the card to In review.
    assert gh()[0] == ["issue", "comment", "41", "--repo", "owner/myapp",
                       "--body", "for lead: done, builder-2/41 pushed (from builder-2)"]
    assert gh()[1][:2] == ["project", "list"]
    bad = subprocess.run([sys.executable, "-m", "colony", "post", "the next one", "lead", "hi"],
                         capture_output=True, text=True, cwd=host, env=env)
    assert bad.returncode == 2 and "another session's name" in bad.stderr
    args = cli.build_parser().parse_args(["post", "41", "lead", "main is red", "--urgent"])
    assert (args.card, args.to, args.sentence, args.urgent, args.run.__wrapped__) == (41, "lead", "main is red", True,
                                                                                  wait.post)


def test_the_limit_counts_the_sentence_alone_not_the_lines_wrapper(gh, sized_card, monkeypatch):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    sentence = "start: " + "x" * 293  # 300 characters, and the line around it is longer
    assert wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence=sentence, urgent=False)) == 0
    with pytest.raises(cli.ColonyError, match="this one has 301, so cut 1"):
        wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence=sentence + "y", urgent=False))
    assert len(gh()) == 1


def test_a_lead_may_tell_its_helper_to_stop(gh, monkeypatch):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    assert wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence="stop: drop T84, verify takes it",
                                       urgent=False)) == 0


def test_several_sentences_go_out_as_one_comment_or_not_at_all(gh, sized_card, monkeypatch, capsys):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    args = cli.build_parser().parse_args(["post", "41", "builder-2", "start: the ops page", "answer: use one table"])
    assert wait.post(GITHUB, args) == 0
    body = gh()[0][-1]
    assert body == "for builder-2: start: the ops page (from lead)\nfor builder-2: answer: use one table (from lead)"
    helper = wait.Session("builder-2", frozenset({"builder-2"}), leads=frozenset({"lead"}))
    assert len(wait.taken(body, helper, "41")) == 2
    too_long = cli.build_parser().parse_args(["post", "41", "builder-2", "start: a", "answer: " + "x" * 300])
    with pytest.raises(cli.ColonyError, match="so cut"):
        wait.post(GITHUB, too_long)
    assert len(gh()) == 1  # nothing of the second post went out


def test_post_reads_a_card_number_only_when_the_first_word_is_one():
    parse = cli.build_parser().parse_args
    assert (parse(["post", "staff", "start: a", "answer: b"]).card, parse(["post", "staff", "start: a"]).to) == (None, "staff")
    assert parse(["post", "staff", "start: a", "answer: b"]).sentence == ["start: a", "answer: b"]
    assert parse(["post", "#41", "lead", "done"]).card == 41
    assert parse(["say", "sam-lead", "one", "two"]).sentence == ["one", "two"]


@pytest.mark.parametrize("session, to, sentence, why", [
    ("", "lead", "hello", "set COLONY_SESSION"),
    ("builder-2", "builder-2", "hello", "another session's name"),
    ("builder-2", "the lead", "hello", "another session's name"),
    ("builder-2", "lead", "  ", "a line holds one sentence, and this one is empty"),
    ("builder-2", "lead", "w" * 305, "at most 300 characters"),  # one word: words alone are cut between them (#406)
])
def test_post_needs_a_session_another_name_and_one_short_sentence(gh, monkeypatch, session, to, sentence, why):
    monkeypatch.setenv("COLONY_SESSION", session)
    with pytest.raises(cli.ColonyError, match=why):
        wait.post(GITHUB, Namespace(card=41, to=to, sentence=sentence, urgent=False))
    assert gh() == []


def test_a_long_sentence_goes_as_lines_cut_at_its_sentence_ends_in_one_comment(gh, sized_card, monkeypatch, capsys):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    first, second, third = "start: " + "a" * 180 + ".", "b" * 200 + ";", "c" * 100 + "?"
    sentence = f"{first} {second} {third}"  # 492 characters: refused before #266, and each piece fits 300
    assert wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence=sentence, urgent=False)) == 0
    body = gh()[0][-1]
    assert body == (f"for builder-2: {first} (from lead)\nfor builder-2: … {second} (from lead)\n"
                    f"for builder-2: … {third} (from lead)")
    helper = wait.Session("builder-2", frozenset({"builder-2"}), leads=frozenset({"lead"}))
    assert len(wait.taken(body, helper, "41")) == 3  # the wait reads each piece as a line of its own
    assert "a sentence of 492 characters is over 300, so it goes as 3 lines" in capsys.readouterr().err


@pytest.mark.parametrize("gap, opens", [(", ", ""), (": ", ""), (" — ", "— "), (" - ", "- ")])
def test_a_sentence_just_over_the_limit_with_no_sentence_end_is_cut_at_a_comma_colon_or_dash(
        gh, sized_card, monkeypatch, capsys, gap, opens):
    """Card 4010 (#365): a single sentence a few characters over 300, with no `. ? ! ;` in it, was refused, so its
    agent wrote it again. It is cut at a comma, colon or dash, as at a sentence end, and goes in one comment."""
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    head, tail = "done, builder-2/41 pushed with " + "a" * 200, "b" * 95
    sentence = f"{head}{gap}{tail}"  # 328 or 329 characters, with no . ? ! or ; in it
    assert wait.post(GITHUB, Namespace(card=41, to="lead", sentence=sentence, urgent=False)) == 0
    assert gh()[0][-1] == (f"for lead: {head}{gap.rstrip() if not opens else ''} (from builder-2)\n"
                           f"for lead: … {opens}{tail} (from builder-2)")
    assert f"a sentence of {len(sentence)} characters is over 300, so it goes as 2 lines, cut at its sentence ends, " \
           "commas or spaces" in capsys.readouterr().err


def test_a_long_sentence_with_no_punctuation_at_all_is_cut_between_its_words(gh, sized_card, monkeypatch, capsys):
    """#406: a sentence over 300 with no `. ? ! ;`, comma, colon or dash was refused, the top refusal of a round, so
    its agent wrote it again. It is cut between its words, the kind word kept on the first line, in one comment."""
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    sentence = "done builder-2/41 pushed and " + " ".join(["the walk passed"] * 30)  # 508 characters
    assert wait.post(GITHUB, Namespace(card=41, to="lead", sentence=sentence, urgent=False)) == 0
    lines = gh()[0][-1].split("\n")
    assert len(lines) == 2 and lines[0].startswith("for lead: done, builder-2/41 pushed and the walk passed")
    assert lines[1].startswith("for lead: … ") and all(line.endswith(" (from builder-2)") for line in lines)
    sent = [line.removeprefix("for lead: ").removeprefix("… ").removesuffix(" (from builder-2)") for line in lines]
    assert all(len(piece) <= 300 for piece in sent) and " ".join(sent) == "done, " + sentence.removeprefix("done ")
    assert "so it goes as 2 lines, cut at its sentence ends, commas or spaces" in capsys.readouterr().err


def test_a_long_sentence_with_no_sentence_end_within_the_limit_is_still_refused(gh, sized_card, monkeypatch):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    with pytest.raises(cli.ColonyError, match=r"so cut 14 or end a sentence \(\. \? ! ;\) within each 300") as refused:
        wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence="start: short. " + "x" * 312, urgent=False))
    assert gh() == []
    # The refusal names the one sentence over the limit, as it would go out, and shows it cut at the limit (#313).
    message = str(refused.value)
    assert "at most 300 characters, and this one has 314" in message and "short" not in message
    assert message.endswith(f"cut at 300: … {'x' * 298}…")


@pytest.mark.parametrize("session, to, sentence, line", [
    ("builder-2", "lead", "done builder-2/41 pushed", "for lead: done, builder-2/41 pushed (from builder-2)"),
    ("builder-2", "lead", "Question - keep the old table?", "for lead: question: keep the old table? (from builder-2)"),
    ("builder-2", "lead", "blocked — main is red", "for lead: blocked: main is red (from builder-2)"),
    ("lead", "builder-2", "answer use one table", "for builder-2: answer: use one table (from lead)"),
])
def test_a_kind_word_with_no_colon_is_given_one_not_refused(gh, monkeypatch, session, to, sentence, line):
    from colony import board

    monkeypatch.setattr(board, "set_fields", lambda config, card, pairs: pairs)  # a done's board move
    monkeypatch.setenv("COLONY_SESSION", session)
    assert wait.post(GITHUB, Namespace(card=41, to=to, sentence=sentence, urgent=False)) == 0
    assert gh()[0] == ["issue", "comment", "41", "--repo", "acme/demo", "--body", line]


@pytest.mark.parametrize("to", ["@all", "ana-main-lead"])
def test_a_leads_free_text_line_that_starts_with_a_kind_word_keeps_its_words(gh, monkeypatch, to):
    """A lead's line to a person or another lead is free text (tidy.free_text), so no `,` or `:` is filled in."""
    monkeypatch.setenv("COLONY_SESSION", "lead")
    assert wait.post(GITHUB, Namespace(card=41, to=to, sentence="answer use one table", urgent=False)) == 0
    assert gh()[0][-1].endswith(" answer use one table (from lead)")  # a lead kind word, yet no `answer:`


@pytest.mark.parametrize("sentence, why", [
    (["done, b/41 pushed", "and the docs too"], "this one starts 'and'"),  # each line is read alone, so names its kind
    (["", "no kind here"], "a line holds one sentence, and this one is empty"),  # the empty one is named first
    ("progress builder-2/41", "this one starts 'progress'"),  # a word that is no kind stays refused
])
def test_post_still_refuses_a_sentence_with_no_kind_and_names_an_empty_one_first(gh, monkeypatch, sentence, why):
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    with pytest.raises(cli.ColonyError, match=why):
        wait.post(GITHUB, Namespace(card=41, to="lead", sentence=sentence, urgent=False))
    assert gh() == []


def test_a_body_too_long_for_a_command_line_goes_to_gh_on_stdin(gh):
    line = "for lead: done, b/1 pushed (from builder-1)\n" + "a note line ✓\n" * 700  # over ARGUMENT_MAX
    assert len(line) > transport.ARGUMENT_MAX
    assert transport.send(GITHUB, "lead", line, card=12) == 12
    assert gh() == [["issue", "comment", "12", "--repo", "acme/demo", "--body-file", "-", line]]


@pytest.mark.parametrize("session, sentence, features, moved", [
    ("builder-2", "done, builder-2/41 pushed", {}, [(41, [("Status", "In review")])]),
    ("builder-2", "question: keep 30 s? I'm going with yes", {}, []),
    ("lead", "urgent: stop this card", {}, []),
    ("builder-2", "done, builder-2/41 pushed", {"features": {"board": False}}, []),
])
def test_a_helpers_done_moves_its_card_to_in_review(gh, monkeypatch, session, sentence, features, moved):
    from colony import board

    calls = []
    monkeypatch.setattr(board, "set_fields", lambda config, card, pairs: calls.append((card, pairs)) or pairs)
    monkeypatch.setenv("COLONY_SESSION", session)
    to = "builder-2" if session == "lead" else "lead"
    assert wait.post({**GITHUB, **features}, Namespace(card=41, to=to, sentence=sentence, urgent=False)) == 0
    assert calls == moved and len(gh()) == 1


def test_a_board_that_fails_leaves_the_done_line_sent(gh, monkeypatch, capsys):
    from colony import board

    def refuse(config, card, pairs):
        raise cli.ColonyError("this repo has no board yet")

    monkeypatch.setattr(board, "set_fields", refuse)
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    assert wait.post(GITHUB, Namespace(card=41, to="lead", sentence="done, pushed", urgent=False)) == 0
    assert gh()[0][:3] == ["issue", "comment", "41"]
    assert "#41 stays as it was on the board: this repo has no board yet" in capsys.readouterr().err


def test_a_dry_run_of_post_or_say_prints_the_lines_and_posts_nothing(gh, monkeypatch, capsys):
    monkeypatch.setenv("COLONY_SESSION", "lead")
    parse = cli.build_parser().parse_args
    assert parse(["--dry-run", "post", "41", "lead", "done"]).dry_run
    assert parse(["post", "41", "lead", "done", "--dry-run"]).dry_run
    assert parse(["say", "sam-lead", "hello", "--dry-run"]).dry_run
    assert wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence="start: the form", urgent=False,
                                       dry_run=True)) == 0
    assert capsys.readouterr().out == "dry run, nothing posted: #41 for builder-2: start: the form (from lead)\n"
    assert gh() == []


def rate_limited(*args, **kwargs):
    raise wait.RateLimited("gh issue comment: rate-limited, retry after 110 s", 110)


def test_a_rate_limited_post_waits_in_the_outbox_for_its_card_and_the_next_flush_posts_it(gh, monkeypatch, capsys):
    from colony import board, guards  # puffin-ai/puffin-colony#323: the post was refused, and had to be sent again

    moved = []
    monkeypatch.setattr(board, "set_fields", lambda config, card, pairs: moved.append(card) or pairs)
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    send = transport.send
    monkeypatch.setattr(transport, "send", rate_limited)
    assert wait.post(GITHUB, Namespace(card=41, to="lead", sentence="done, builder-2/41 pushed", urgent=False)) == 0
    out = capsys.readouterr()
    assert out.out == "kept for lead: done, builder-2/41 pushed (from builder-2)\n"
    assert "rate-limited, retry after 110 s, so the comment waits in the outbox" in out.err
    assert gh() == [] and moved == []  # the board would meet the same rate limit
    assert [(item["to"], item["card"]) for item in guards.read_outbox(GITHUB)] == [("lead", 41)]
    monkeypatch.setattr(transport, "send", send)
    assert guards.flush_outbox(GITHUB) == 1
    assert gh() == [["issue", "comment", "41", "--repo", "acme/demo", "--body",
                     "for lead: done, builder-2/41 pushed (from builder-2)"]]
    assert guards.read_outbox(GITHUB) == []


def test_a_rate_limited_say_waits_in_the_outbox_for_the_coordination_issue(gh, monkeypatch, capsys):
    from colony import guards, tidy

    monkeypatch.setenv("COLONY_SESSION", "lead")
    monkeypatch.setattr(wait, "coordination_issue", lambda repo, name: 7)  # the issue's rotation is tested in test_tidy
    monkeypatch.setattr(tidy, "keep_short", lambda config, issue: None)
    monkeypatch.setattr(transport, "send", rate_limited)
    assert wait.say(GITHUB, Namespace(person=None, to="sam-lead", sentence="the plan is ready")) == 0
    assert capsys.readouterr().out == "kept for sam-lead: the plan is ready (from ana-lead)\n"
    assert [(item["to"], item.get("card")) for item in guards.read_outbox(GITHUB)] == [("sam-lead", None)]


def test_a_rate_limited_stop_line_waits_in_the_outbox_and_still_ends_the_starts_it_stops(gh, sized_card, monkeypatch,
                                                                                         capsys):
    """builder-70's review of #368: a kept stop ends its helper's starts at once, so the lead's wait doesn't send a
    start again that the stop, still in the outbox, ends."""
    from colony import guards, messages

    monkeypatch.setenv("COLONY_SESSION", "lead")
    starts = [{"comment": n, "card": card, "to": to, "text": f"for {to}: start: card {card} (from lead)", "note": {},
               "at": 1.0, "first": 1.0, "sends": 1} for n, (card, to) in enumerate([(41, "builder-2"), (42, "builder-2"),
                                                                                    (43, "builder-3")])]
    wait.write_json(messages.starts_path("demo", wait.state_name(cli.LEAD)), starts)
    monkeypatch.setattr(transport, "send", rate_limited)
    assert wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence="stop: hold the form", urgent=False)) == 0
    assert capsys.readouterr().out.startswith("kept for builder-2: stop: hold the form")
    assert [(item["to"], item["card"]) for item in guards.read_outbox(GITHUB)] == [("builder-2", 41)]
    assert [(item["card"], item["to"]) for item in messages.read_starts("demo", wait.state_name(cli.LEAD))] == \
        [(43, "builder-3")]  # both of builder-2's starts end, and builder-3's stays


def test_a_rate_limited_start_line_is_still_refused_and_kept_nowhere(gh, sized_card, monkeypatch):
    from colony import guards

    monkeypatch.setenv("COLONY_SESSION", "lead")
    monkeypatch.setattr(transport, "send", rate_limited)
    with pytest.raises(wait.RateLimited, match="retry after 110 s"):
        wait.post(GITHUB, Namespace(card=41, to="builder-2", sentence="start: the form", urgent=False))
    assert guards.read_outbox(GITHUB) == []


def test_several_sentences_over_the_limit_go_out_as_their_sentences_with_no_refusal(gh, sized_card, monkeypatch):
    monkeypatch.setenv("COLONY_SESSION", "builder-2")
    sentence = "question: " + " ".join(f"part {n} says {'y' * 60}." for n in range(6))  # #313: over 300
    assert len(sentence) > 300
    assert wait.post(GITHUB, Namespace(card=41, to="lead", sentence=sentence, urgent=False)) == 0
    lines = gh()[0][-1].split("\n")
    assert len(lines) == 2 and all(len(line) <= 300 + len("for lead:  (from builder-2)") for line in lines)
