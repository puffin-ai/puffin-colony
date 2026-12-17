"""Tests for folders.py: one lead registry every worktree and computer reads, loans and borrows of folders, one owner
for the rest of the repo, silent and long-gone leads, and worktrees kept inside the repo's worktrees folder."""
import argparse
import json
import subprocess
import time

import pytest

from colony import cli, folders, presence, wait
from test_hi import CONFIG, GitHub, config, github, home, host, lead  # noqa: F401  (fixtures)

HOURS = 3600


def commit_all(repo, message="setup"):
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message],
                   check=True)


def as_lead(monkeypatch, name):
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    monkeypatch.setenv(wait.LEAD_ENV, name)
    monkeypatch.setenv(cli.PERSON_ENV, name.split("-", 1)[0])


def as_helper(monkeypatch, name, of):
    monkeypatch.setenv(cli.SESSION_ENV, name)
    monkeypatch.setenv(wait.LEAD_ENV, of)


def card_says(monkeypatch, github, body):
    """The card's body, as `gh issue view` gives it, with the prediction line every card handed out has."""
    real = github.gh

    def gh(*args):
        if args[:2] == ("issue", "view"):
            github.calls.append(args)
            return json.dumps({"body": f"{body}\npredicted: S, 20 min"})
        return real(*args)
    monkeypatch.setattr(wait, "gh", gh)


def posted(github) -> list[str]:
    return [call[-1] for call in github.calls if call[:2] == ("issue", "comment")]


def take(config, card):
    return cli.take(config, argparse.Namespace(card=card))


@pytest.fixture
def board(monkeypatch):
    from colony import board as cards

    taken = []
    monkeypatch.setattr(cards, "set_fields", lambda config, card, pairs: taken.append(card))
    return taken


# One registry for every copy of the repo


def test_a_claim_in_the_main_checkout_is_what_every_worktree_reads_with_no_commit(home, host, config, github,
                                                                                  capsys, monkeypatch):
    commit_all(host)
    assert cli.claim(config, argparse.Namespace(stream="web", folders=["apps/web"], person=None)) == 0
    assert "needs no commit" in capsys.readouterr().out
    tree = folders.worktree_path(config, "builder-1-12")
    subprocess.run(["git", "-C", str(host), "worktree", "add", "-q", "-b", "b/12", str(tree)], check=True)
    monkeypatch.chdir(tree)
    assert presence.registry()["ana-web-lead"]["folders"] == ["apps/web/"]
    assert not (tree / ".colony" / "leads.toml").exists() and not (host / ".colony" / "leads.toml").exists()
    status = subprocess.run(["git", "-C", str(host), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout == ""  # neither the registry nor the worktree is an uncommitted change


def test_a_claim_outside_claude_code_prints_its_env_line_as_a_shell_needs_it(home, host, config, github, capsys):
    """Trial 2026-12-17: the claim's sentence went through str.capitalize(), which lowercased the variable names, so
    `colony_session=lead colony_lead=…` set nothing a later command reads."""
    assert cli.claim(config, argparse.Namespace(stream="web", folders=["apps/web"], person=None)) == 0
    out = capsys.readouterr().out
    assert f"Start every colony command with `{cli.SESSION_ENV}=lead {wait.LEAD_ENV}=ana-web-lead {cli.PERSON_ENV}=ana " \
           f"{wait.TOKEN_ENV}=" in out


def test_the_registry_from_before_is_read_once_from_the_main_checkout(home, host, config):
    (host / ".colony" / "leads.toml").write_text('[leads."ana-api-lead"]\nperson = "ana"\nfolders = ["api/"]\n')
    assert presence.registry() == {"ana-api-lead": {"person": "ana", "folders": ["api/"]}}
    presence.write_registry({**presence.registry(), "ana-web-lead": {"person": "ana", "folders": ["web/"]}})
    (host / ".colony" / "leads.toml").unlink()
    assert set(presence.registry()) == {"ana-api-lead", "ana-web-lead"}  # the shared file holds both now


def test_a_helper_on_another_computer_reads_its_leads_folders_from_the_leads_status(home, config, github, board,
                                                                                    monkeypatch):
    github.add(lead(name="ana-engine-lead", folders=["apps/api/"], computer="PC-2"))
    as_helper(monkeypatch, "builder-1", "ana-engine-lead")
    card_says(monkeypatch, github, "Folders: apps/web/")
    with pytest.raises(cli.ColonyError, match="touches apps/web/, outside ana-engine-lead's folders"):
        take(config, 12)  # before, an empty registry here made it the rest of the repo, and it took the card
    card_says(monkeypatch, github, "Folders: apps/api/db/")
    assert take(config, 12) == 0 and board == [12]


def no_board_made(monkeypatch):
    """A repo whose board was never made: finding it finds none, and each look is counted."""
    from colony import board as cards

    looked = []
    monkeypatch.setattr(cards, "find_board", lambda config: looked.append(1))
    return looked


def test_take_in_solo_mode_takes_the_card_with_no_board(home, host, github, monkeypatch, capsys):
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG.replace('base = "dev"', 'base = "dev"\nmode = "solo"'))
    config = cli.load_config()
    assert config["features"]["board"] is False
    looked = no_board_made(monkeypatch)
    github.add(lead(name="ana-main-lead", folders=["apps/"]))
    as_helper(monkeypatch, "builder-1", "ana-main-lead")
    card_says(monkeypatch, github, "Folders: apps/web/")
    assert take(config, 3) == 0  # before, it refused: "this repo has no board yet: run colony board init"
    out = capsys.readouterr().out
    assert "#3 is yours, builder-1." in out and "git worktree add" in out and "-b builder-1/3" in out
    assert looked == [] and "board init" not in out


def test_take_under_a_rate_limit_saves_its_board_mark_and_the_wait_sends_it(home, config, github,
                                                                                   monkeypatch, capsys):
    from colony import board

    marked, spent = [], [True]

    def set_fields(config, card, pairs):
        if spent[0]:
            raise wait.RateLimited("rate-limited, retry after 77 s", 77)
        marked.append((card, list(pairs)))
    monkeypatch.setattr(board, "set_fields", set_fields)
    github.add(lead(name="ana-main-lead", folders=["apps/"]))
    as_helper(monkeypatch, "builder-1", "ana-main-lead")
    card_says(monkeypatch, github, "Folders: apps/web/")
    assert take(config, 3) == 0  # before, it was refused, and helpers ran take again 16 times in one batch (#507)
    out = capsys.readouterr().out
    assert "#3 is yours, builder-1: In progress once your wait sends its board mark" in out and "-b builder-1/3" in out
    mark = [["Status", "In progress"], ["Helper", "builder-1"]]
    assert board.owed(config) == {3: mark}
    assert board.send_owed(config) == 0 and board.owed(config) == {3: mark}  # still spent: it waits
    spent[0] = False
    assert board.send_owed(config) == 1 and marked == [(3, [tuple(pair) for pair in mark])]
    assert board.owed(config) == {}


def test_take_puts_a_card_of_another_repo_in_that_repos_own_clone(home, config, github, monkeypatch, capsys, board,
                                                                    tmp_path):
    """A Colony fix's card, `Repo: puffin-ai/puffin-colony`: `colony take` printed a worktree under this repo's
    worktrees folder, which the builder made from Colony's clone, so neither repo's tidy cleaned it. Now its command
    makes it in Colony's own clone, which Colony knows from the remembered repos, in that clone's worktrees folder."""
    from colony import repos

    clone = tmp_path / "puffin-colony"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    subprocess.run(["git", "-C", str(clone), "remote", "add", "origin", "https://github.com/puffin-ai/puffin-colony.git"],
                   check=True)
    (clone / ".colony").mkdir()
    (clone / ".colony" / "colony.toml").write_text('[project]\nworktrees = "../colony-trees"\n')
    monkeypatch.setattr(repos, "read", lambda: {"repos": {str(clone): {}}})
    github.add(lead(name="ana-main-lead", folders=["apps/"]))
    as_helper(monkeypatch, "builder-1", "ana-main-lead")
    card_says(monkeypatch, github, "Folders: apps/web/\nRepo: puffin-ai/puffin-colony")
    assert take(config, 3) == 0
    out = capsys.readouterr().out
    main = folders.main_checkout(clone).as_posix()
    tree = (clone.resolve().parent / "colony-trees" / f"{config['project']['name']}-builder-1-3").as_posix()
    assert f"its worktree goes in that repo's clone, {main}" in out
    assert f"git -C {main} fetch origin && git -C {main} worktree add {tree} -b builder-1/3 origin/HEAD" in out
    assert config["project"]["worktrees"] not in out  # never this repo's worktrees folder

    monkeypatch.setattr(repos, "read", lambda: {"repos": {}})  # no clone of it known here: it says where instead
    assert take(config, 3) == 0
    out = capsys.readouterr().out
    assert "no clone of it is known on this computer: make its worktree in your own clone of puffin-ai/puffin-colony" \
        in out and "git -C" not in out and config["project"]["worktrees"] not in out


def test_take_with_the_board_on_and_none_made_still_says_to_make_it(home, config, github, monkeypatch):
    no_board_made(monkeypatch)
    github.add(lead(name="ana-main-lead", folders=["apps/"]))
    as_helper(monkeypatch, "builder-1", "ana-main-lead")
    card_says(monkeypatch, github, "Folders: apps/web/")
    with pytest.raises(cli.ColonyError, match=r"this repo has no board yet: run `colony board init`"):
        take(config, 3)


# Loans and borrows


def test_a_lead_lends_folders_for_named_cards_and_only_those_cards(home, config, github, board, monkeypatch, capsys):
    presence.write_registry({"ana-api-lead": {"person": "ana", "folders": ["apps/api/"]},
                             "ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    as_lead(monkeypatch, "ana-api-lead")
    with pytest.raises(cli.ColonyError, match="doesn't hold apps/web/"):
        folders.lend(config, argparse.Namespace(to="ana-web-lead", paths=["apps/web/"], card=[12], end=False))
    assert folders.lend(config, argparse.Namespace(to="ana-web-lead", paths=["apps/api/db"], card=[12],
                                                   end=False)) == 0
    assert "ana-api-lead lends apps/api/db/ to ana-web-lead for #12." in capsys.readouterr().out
    assert any(line.startswith("for ana-web-lead: lent: ana-api-lead lends apps/api/db/ for #12") for line in posted(github))
    assert presence.parse(github.comments[-1]["body"]).lent == [{"to": "ana-web-lead", "paths": ["apps/api/db/"],
                                                                 "cards": [12]}]
    as_helper(monkeypatch, "builder-2", "ana-web-lead")
    card_says(monkeypatch, github, "Folders: apps/web/, apps/api/db/")
    assert take(config, 12) == 0
    with pytest.raises(cli.ColonyError, match="touches apps/api/db/, outside ana-web-lead's folders"):
        take(config, 13)
    as_lead(monkeypatch, "ana-api-lead")
    assert folders.lend(config, argparse.Namespace(to="ana-web-lead", paths=[], card=[12], end=True)) == 0
    as_helper(monkeypatch, "builder-2", "ana-web-lead")
    with pytest.raises(cli.ColonyError, match="outside ana-web-lead's folders"):
        take(config, 12)


def test_borrowing_from_a_silent_lead_is_granted_at_once_and_tells_it(home, config, github, board, monkeypatch,
                                                                      capsys):
    quiet = lead(name="sam-api-lead", person="sam", folders=["apps/api/"])
    quiet.active = time.time() - 3 * HOURS  # its wait keeps the status fresh, but its session has done nothing
    github.add(quiet)
    presence.write_registry({"ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    as_lead(monkeypatch, "ana-web-lead")
    assert folders.borrow(config, argparse.Namespace(paths=["apps/api/"], card=[7], check=False,
                                                     give_back=False)) == 0
    assert "Borrowed apps/api/ from sam-api-lead for #7, since sam-api-lead has been silent for 180 minutes" in \
        capsys.readouterr().out
    assert any(line.startswith("for sam-api-lead: borrowed: ana-web-lead uses apps/api/ for #7") for line in posted(github))
    as_helper(monkeypatch, "builder-1", "ana-web-lead")
    card_says(monkeypatch, github, "Folders: apps/api/")
    assert take(config, 7) == 0
    as_lead(monkeypatch, "ana-web-lead")
    assert folders.borrow(config, argparse.Namespace(paths=[], card=[], check=False, give_back=True)) == 0
    as_helper(monkeypatch, "builder-1", "ana-web-lead")
    with pytest.raises(cli.ColonyError, match="outside ana-web-lead's folders"):
        take(config, 7)


def test_4263_a_refused_claim_and_a_helpers_borrow_name_the_exact_borrow_and_who_runs_it(home, config, github,
                                                                                        monkeypatch):
    """#4263: `colony borrow` was refused for a bare `colony borrow`, the one a refused claim named with no paths and
    no card, and a helper that ran it was told to claim a lead. The claim's refusal now names the paths and --card, and
    a helper hears that its lead borrows for it."""
    busy = lead(name="sam-api-lead", person="sam", folders=["apps/api/"])
    busy.active = time.time()
    github.add(busy)
    with pytest.raises(cli.ColonyError, match="borrow them for a card with `colony borrow apps/api/ --card <n>`"):
        folders.claim_check(config, [busy], "ana-web-lead", ["apps/api/db/", "apps/web/"])
    as_helper(monkeypatch, "builder-1", "ana-web-lead")
    with pytest.raises(cli.ColonyError, match="builder-1 is a helper, and only a lead lends and borrows folders: post "
                                              "`question:` on your card to your lead"):
        folders.borrow(config, argparse.Namespace(paths=["apps/api/"], card=[7], check=False, give_back=False))
    monkeypatch.delenv(wait.LEAD_ENV)
    monkeypatch.setenv(cli.SESSION_ENV, "lead")
    with pytest.raises(cli.ColonyError, match="first claim one"):
        folders.borrow(config, argparse.Namespace(paths=["apps/api/"], card=[7], check=False, give_back=False))


def test_an_ask_waits_for_a_lending_lead_and_is_granted_once_it_goes_silent(home, config, github, monkeypatch,
                                                                            capsys):
    busy = lead(name="sam-api-lead", person="sam", folders=["apps/api/"])
    busy.active = time.time()
    github.add(busy)
    presence.write_registry({"ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    as_lead(monkeypatch, "ana-web-lead")
    folders.borrow(config, argparse.Namespace(paths=["apps/api/x.py"], card=[9], check=False, give_back=False))
    assert "Asked sam-api-lead for apps/api/x.py for #9" in capsys.readouterr().out
    ask = next(line for line in posted(github) if "borrow: ana-web-lead asks" in line)
    assert "`colony lend ana-web-lead apps/api/x.py --card 9` says yes" in ask
    alive, _, _ = presence.everyone(config)
    assert folders.settle(config, "ana-web-lead", alive) == []  # it acts, so the ask waits
    later = time.time() + 3 * HOURS
    assert folders.settle(config, "ana-web-lead", alive, now=later)[0].startswith("borrowed apps/api/x.py for #9")
    assert folders.mine("ana-web-lead")["borrowed"][0]["from"] == "sam-api-lead"
    assert not folders.mine("ana-web-lead")["asks"]


def test_an_ask_the_holder_lent_drops(home, config, github, monkeypatch):
    holder = lead(name="sam-api-lead", person="sam", folders=["apps/api/"])
    holder.active = time.time()
    github.add(holder)
    presence.write_registry({"ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    as_lead(monkeypatch, "ana-web-lead")
    folders.borrow(config, argparse.Namespace(paths=["apps/api/"], card=[9], check=False, give_back=False))
    holder.lent = [{"to": "ana-web-lead", "paths": ["apps/api/"], "cards": [9]}]
    assert folders.settle(config, "ana-web-lead", [holder]) == ["sam-api-lead lent apps/api/ for #9"]
    assert not folders.mine("ana-web-lead")["asks"] and not folders.mine("ana-web-lead")["borrowed"]


def lend_after_many(config, github, monkeypatch, older=presence.LIST_MAX + 5):
    """ana-api-lead, with `older` loans to sam-ops-lead from before, lends apps/api/db/ to ana-web-lead for #12; its
    status comment then reads as posted from Buraks-MacBook-Pro, and this computer's registry knows only ana-web-lead,
    as on any computer but the lender's."""
    presence.write_registry({"ana-api-lead": {"person": "ana", "folders": ["apps/api/"]},
                             "ana-web-lead": {"person": "ana", "folders": ["apps/web/"]},
                             "sam-ops-lead": {"person": "sam", "folders": ["ops/"]}})
    then = time.time() - 600
    with folders.changing() as data:
        data["lent"] += [{"from": "ana-api-lead", "to": "sam-ops-lead", "paths": [f"apps/api/m{n}.py"],
                          "cards": [100 + n], "at": then + n} for n in range(older)]
    as_lead(monkeypatch, "ana-api-lead")
    assert folders.lend(config, argparse.Namespace(to="ana-web-lead", paths=["apps/api/db"], card=[12],
                                                   end=False)) == 0
    comment = next(c for c in github.comments if (s := presence.parse(c["body"])) and s.name == "ana-api-lead")
    status = presence.parse(comment["body"])
    status.computer = "Buraks-MacBook-Pro"
    comment["body"] = presence.body(status)
    presence.write_registry({"ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    return status


def test_a_lend_from_a_lead_with_many_loans_reaches_every_computer(home, config, github, board, monkeypatch):
    lend_after_many(config, github, monkeypatch)  # before, a status kept its first 30 loans, the oldest, so the new
    as_helper(monkeypatch, "builder-2", "ana-web-lead")  # lend reached no other computer (bench #2845, #2878)
    card_says(monkeypatch, github, "Folders: apps/api/db/")
    assert take(config, 12) == 0
    alive, _, _ = presence.everyone(config)
    assert folders.lent_to(alive, "ana-web-lead", 12) == ["apps/api/db/"]


def test_a_repeated_lend_for_the_same_paths_adds_its_cards_to_the_one_loan(home, config, github, monkeypatch):
    lend_after_many(config, github, monkeypatch, older=0)
    presence.write_registry({"ana-api-lead": {"person": "ana", "folders": ["apps/api/"]},
                             "ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    for card in (12, 14):
        assert folders.lend(config, argparse.Namespace(to="ana-web-lead", paths=["apps/api/db/"], card=[card],
                                                       end=False)) == 0
    assert [(g["to"], g["paths"], g["cards"]) for g in folders.mine("ana-api-lead")["lent"]] == \
        [("ana-web-lead", ["apps/api/db/"], [12, 14])]


def test_borrow_reads_a_lend_already_made_and_never_waits_for_it(home, config, github, monkeypatch, capsys):
    lend_after_many(config, github, monkeypatch)
    as_lead(monkeypatch, "ana-web-lead")
    with folders.changing() as data:  # an ask from before the lend, as when the lend crossed the ask
        data["asks"].append({"by": "ana-web-lead", "from": "ana-api-lead", "paths": ["apps/api/db/"], "cards": [12],
                             "at": time.time() - 60})
    capsys.readouterr()
    assert folders.borrow(config, argparse.Namespace(paths=[], card=[], check=True, give_back=False)) == 0
    assert "ana-api-lead lent apps/api/db/ for #12" in capsys.readouterr().out
    assert not folders.mine("ana-web-lead")["asks"]
    github.calls.clear()
    assert folders.borrow(config, argparse.Namespace(paths=["apps/api/db/x.py"], card=[12], check=False,
                                                     give_back=False)) == 0
    out = capsys.readouterr().out
    assert "ana-api-lead already lends apps/api/db/x.py for #12" in out and "Asked" not in out
    assert not folders.mine("ana-web-lead")["asks"] and not posted(github)  # no ask, and no line to the holder


def test_a_status_comment_keeps_only_well_formed_loans():
    status = lead(name="ana-api-lead")
    status.lent = [{"to": "ana-web-lead", "paths": ["apps/api/"], "cards": [3]}]
    text = presence.body(status).replace('"cards":[3]', '"cards":[3,"x",true]')
    parsed = presence.parse(text)
    assert parsed.lent == [{"to": "ana-web-lead", "paths": ["apps/api/"], "cards": [3]}]
    bad = presence.body(status).replace('"to":"ana-web-lead"', '"to":"Not A Name!"')
    assert presence.parse(bad).lent == []
    assert "- lends apps/api/ to ana-web-lead for #3" in presence.body(status)


# One owner for the rest of the repo


def test_one_lead_holds_the_rest_and_a_second_with_no_folders_is_refused(home, config, github, monkeypatch):
    owner = lead(name="sam-main-lead", person="sam")
    owner.active = time.time()
    github.add(owner)
    with pytest.raises(cli.ColonyError, match="sam-main-lead holds the rest of the repo, and one lead holds it"):
        cli.claim(config, argparse.Namespace(stream="launch", folders=[], person=None))
    assert cli.claim(config, argparse.Namespace(stream="launch", folders=["apps/site"], person=None)) == 0


def test_a_silent_rest_owner_hands_the_rest_to_the_next_claim_with_a_line(home, config, github, capsys):
    owner = lead(name="sam-main-lead", person="sam")
    owner.active = time.time() - 3 * HOURS
    github.add(owner)
    assert cli.claim(config, argparse.Namespace(stream="launch", folders=[], person=None)) == 0
    assert "over the rest of the repo" in capsys.readouterr().out
    assert any(line.startswith("for sam-main-lead: claimed: ana-launch-lead took the rest of the repo")
               for line in posted(github))
    alive, _, _ = presence.everyone(config)
    assert folders.rest_owner(config, alive) == "ana-launch-lead"  # the one that acts wins over the silent one


def test_a_lead_with_no_folders_that_does_not_hold_the_rest_takes_no_card(home, config, github, board, monkeypatch):
    for name, since in (("ana-launch-lead", 100.0), ("ana-walkfix-lead", 200.0)):
        status = lead(name=name)
        status.rest, status.since = True, since  # two from a race: the first claim holds the rest
        github.add(status)
    as_helper(monkeypatch, "builder-1", "ana-walkfix-lead")
    card_says(monkeypatch, github, "Folders: apps/web/")
    with pytest.raises(cli.ColonyError, match="ana-walkfix-lead holds no folders, and ana-launch-lead holds the rest"):
        take(config, 12)
    as_helper(monkeypatch, "builder-1", "ana-launch-lead")
    assert take(config, 12) == 0


def test_a_cards_files_decide_take_not_a_parent_folders_line(home, config, github, board, monkeypatch):
    """Regression (builder-40 on #2767, 2026-12-02): a card whose Folders line named tools/ was refused, though its
    Files were the very files its lead holds."""
    github.add(lead(name="ana-checks-lead", folders=["tools/agent_checks.py", "tools/test_agent_checks.py"]))
    as_helper(monkeypatch, "builder-1", "ana-checks-lead")
    card_says(monkeypatch, github, "Folders: tools/\nFiles: tools/agent_checks.py, tools/test_agent_checks.py")
    assert take(config, 12) == 0 and board == [12]
    card_says(monkeypatch, github, "Folders: tools/\nFiles: tools/agent_checks.py, tools/other.py")
    with pytest.raises(cli.ColonyError, match="touches tools/other.py, outside ana-checks-lead's folders"):
        take(config, 13)


def test_a_card_whose_work_lives_in_another_repo_is_taken_by_its_folders_not_that_repos_files(home, config, github,
                                                                                               board, monkeypatch):
    """Regression (puffin-ai/puffin-colony#319, 24 refusals on puffin-calendar): a Colony fix card's `Folders:` line is
    `.colony/bin/`, which the Colony lead holds, and its lead adds the Colony files it changes on a `Files:` line, such
    as `colony/batch.py`. Take checked those against this repo's folders and refused, so the lead borrowed paths this
    repo doesn't have. A card whose `Repo:` line names another repo is checked by its folders alone."""
    from colony import improve

    github.add(lead(name="ana-colony-lead", folders=[".colony/bin/", ".colony/hooks/"]))
    as_helper(monkeypatch, "builder-1", "ana-colony-lead")
    files = "Files: colony/batch.py, colony/release.py, tests/test_batch.py"
    card_says(monkeypatch, github, f"Folders: .colony/bin/\n{files}")  # no Repo: line, as before the fix
    with pytest.raises(cli.ColonyError, match="touches colony/batch.py, colony/release.py, tests/test_batch.py, "
                                              "outside ana-colony-lead's folders"):
        take(config, 12)
    made = improve.card_body(config, "refused: colony take: not-your-card", {"count": 2}, 319, "this hour")
    assert "\nRepo: puffin-ai/puffin-colony\n" in made
    card_says(monkeypatch, github, f"{made}\n{files}")
    assert take(config, 13) == 0 and board == [13]
    card_says(monkeypatch, github, f"Folders: apps/web/\nRepo: puffin-ai/puffin-colony\n{files}")
    with pytest.raises(cli.ColonyError, match="touches apps/web/, outside"):  # its folders still count
        take(config, 14)
    card_says(monkeypatch, github, f"Folders: .colony/bin/\nRepo: ACME/demo\n{files}")  # this repo: its files count
    with pytest.raises(cli.ColonyError, match="touches colony/batch.py"):
        take(config, 15)


def test_a_rest_owners_card_with_files_is_refused_only_for_a_file_another_lead_holds(home, config, github, board,
                                                                                    monkeypatch):
    owner = lead(name="ana-student-lead")
    owner.rest = True
    github.add(owner)
    github.add(lead(name="sam-rules-lead", person="sam", folders=["guide/rules/testing.md"]))
    as_helper(monkeypatch, "builder-1", "ana-student-lead")
    card_says(monkeypatch, github, "Folders: guide/rules/\nFiles: guide/rules/commits.md")
    assert take(config, 12) == 0
    card_says(monkeypatch, github, "Folders: guide/rules/\nFiles: guide/rules/commits.md, guide/rules/testing.md")
    with pytest.raises(cli.ColonyError, match="touches guide/rules/testing.md, which sam-rules-lead holds"):
        take(config, 13)


# Take's refusals name the next command (#276: 87 outside the lead's folders, 18 in another lead's, 3 not a helper,
# 2 no Folders line, 22 from prose read as paths)


def test_prose_on_a_folders_line_is_never_read_as_a_path_and_every_path_still_is(home, config, github, board,
                                                                                  monkeypatch):
    """Regression (#276): `(asked`, `near`, `the` and `line` became folders `asked/`, `near/`, `the/` and `line/`,
    outside the lead's folders, and take refused the card."""
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    as_helper(monkeypatch, "builder-1", "ana-web-lead")
    card_says(monkeypatch, github, "Folders: apps/web/ (asked of sam-lead, near the form's line)")
    assert take(config, 12) == 0 and board == [12]
    card_says(monkeypatch, github, "Folders: apps/web/ and (the API) apps/api/.")  # a path in prose still counts
    with pytest.raises(cli.ColonyError, match="touches apps/api/, outside ana-web-lead's folders"):
        take(config, 13)
    card_says(monkeypatch, github, "Folders: apps/web/\nFiles: apps/web/form.ts (the submit), apps/api/db.py")
    with pytest.raises(cli.ColonyError, match="touches apps/api/db.py, outside"):
        take(config, 14)


def test_a_card_outside_the_leads_folders_names_the_borrow_or_claim_its_lead_runs(home, config, github, board,
                                                                                  monkeypatch):
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    github.add(lead(name="sam-api-lead", person="sam", folders=["apps/api/"]))
    as_helper(monkeypatch, "builder-1", "ana-web-lead")
    card_says(monkeypatch, github, "Folders: apps/api/db/, tools/")
    with pytest.raises(cli.ColonyError) as refused:
        take(config, 12)
    assert str(refused.value) == (
        "card #12 touches apps/api/db/, tools/, outside ana-web-lead's folders (apps/web/): post `question:` to "
        "ana-web-lead, which runs `colony borrow apps/api/db/ --card 12` and `colony claim --add tools/`, then take "
        "it again; take no card outside them")


def test_a_card_in_another_leads_folders_names_the_borrow_its_lead_runs(home, config, github, board, monkeypatch):
    owner = lead(name="ana-student-lead")
    owner.rest = True
    github.add(owner)
    github.add(lead(name="sam-rules-lead", person="sam", folders=["guide/rules/testing.md"]))
    as_helper(monkeypatch, "builder-1", "ana-student-lead")
    card_says(monkeypatch, github, "Folders: guide/rules/\nFiles: guide/rules/commits.md, guide/rules/testing.md")
    with pytest.raises(cli.ColonyError, match=r"touches guide/rules/testing.md, which sam-rules-lead holds: post "
                                              r"`question:` to ana-student-lead, which runs `colony borrow "
                                              r"guide/rules/testing.md --card 13`, then take it again"):
        take(config, 13)


def test_a_lead_with_no_folders_is_told_the_claim_or_borrow_to_run(home, config, github, board, monkeypatch):
    for name, since in (("ana-launch-lead", 100.0), ("ana-walkfix-lead", 200.0)):
        status = lead(name=name)
        status.rest, status.since = True, since
        github.add(status)
    as_helper(monkeypatch, "builder-1", "ana-walkfix-lead")
    card_says(monkeypatch, github, "Folders: apps/web/")
    with pytest.raises(cli.ColonyError, match=r"ana-walkfix-lead runs `colony claim --add apps/web/`, or `colony "
                                              r"borrow apps/web/ --card 12`, before a helper takes it"):
        take(config, 12)


def test_take_outside_a_helper_names_who_runs_what(home, config, github, board, monkeypatch):
    card_says(monkeypatch, github, "Folders: apps/web/")
    as_lead(monkeypatch, "ana-web-lead")
    with pytest.raises(cli.ColonyError, match=r"take is for a helper, and this session is the lead: hand the card out "
                                              r'with `colony post 12 <helper> "start: …"`'):
        take(config, 12)
    monkeypatch.delenv(cli.SESSION_ENV)
    with pytest.raises(cli.ColonyError, match=r"start one with `colony join <lead>`, or run `colony take 12` in the "
                                              r"helper's own session"):
        take(config, 12)


def test_a_card_with_no_folders_line_names_the_edit_its_lead_makes(home, config, github, board, monkeypatch):
    as_helper(monkeypatch, "builder-1", "ana-web-lead")
    card_says(monkeypatch, github, "Files: apps/web/form.ts")
    with pytest.raises(cli.ColonyError, match=r"card #12 names no folders: post `question:` to ana-web-lead, which "
                                              r"adds a `Folders:` line to the card's body with `gh issue edit 12 "
                                              r"--body-file <file>`, then take it again"):
        take(config, 12)


def test_a_leads_start_line_warns_it_before_its_helper_is_refused(home, config, github, monkeypatch, capsys):
    """#276, and builder-9's review of #315: the warning reads this computer's leads and the registry, never GitHub,
    so a start line costs no extra call."""
    def here(name, folders):
        wait.write_json(wait.heartbeat_path(config["project"]["name"], name), {"session": name, "at": time.time()})
        return {"person": name.split("-")[0], "folders": folders}
    folders.write_leads({"ana-web-lead": here("ana-web-lead", ["apps/web/"]),
                         "sam-api-lead": here("sam-api-lead", ["apps/api/"])})
    github.add(lead(name="bo-docs-lead", person="bo", folders=["docs/"]))  # on GitHub alone: never read
    calls = len(github.calls)
    wait.warn_take(config, 12, "Folders: apps/web/", "builder-1", lead="ana-web-lead")
    assert capsys.readouterr().err == ""
    wait.warn_take(config, 12, "Folders: apps/api/", "builder-1", lead="ana-web-lead")
    assert capsys.readouterr().err.startswith(
        "warning: builder-1's `colony take 12` will refuse it: card #12 touches apps/api/, outside ana-web-lead's "
        "folders (apps/web/): post `question:` to ana-web-lead, which runs `colony borrow apps/api/ --card 12`")
    wait.warn_take(config, 12, "Folders: apps/web/", "builder-1", lead="bo-docs-lead")  # not here: no warning
    assert capsys.readouterr().err == "" and len(github.calls) == calls


def test_a_refusal_without_files_names_the_narrower_folders_line_that_would_pass(home, host, config, github, board,
                                                                                monkeypatch):
    github.add(lead(name="ana-checks-lead", folders=["tools/agent_checks.py", "tools/test_agent_checks.py"]))
    as_helper(monkeypatch, "builder-1", "ana-checks-lead")
    card_says(monkeypatch, github, "Folders: tools/")
    with pytest.raises(cli.ColonyError) as refused:
        take(config, 12)
    assert str(refused.value).endswith("; or use Folders: tools/agent_checks.py, tools/test_agent_checks.py, which "
                                       "builder-1 may take")
    card_says(monkeypatch, github, "Folders: apps/web/")
    with pytest.raises(cli.ColonyError) as refused:
        take(config, 13)
    assert "use Folders" not in str(refused.value)  # no part of apps/web/ would pass, so no line is named

    for name in ("commits.md", "testing.md", "writing.md"):
        (host / "guide" / "rules").mkdir(parents=True, exist_ok=True)
        (host / "guide" / "rules" / name).write_text("x\n")
    commit_all(host)
    owner = lead(name="ana-student-lead")
    owner.rest = True
    github.add(owner)
    github.add(lead(name="sam-rules-lead", person="sam", folders=["guide/rules/testing.md"]))
    as_helper(monkeypatch, "builder-2", "ana-student-lead")
    card_says(monkeypatch, github, "Folders: guide/rules/")
    with pytest.raises(cli.ColonyError) as refused:
        take(config, 14)
    assert str(refused.value).endswith("; or use Folders: guide/rules/commits.md, guide/rules/writing.md, which "
                                       "builder-2 may take")
    assert board == []


def test_a_claim_may_take_a_silent_leads_folders_and_tells_it(home, config, github, capsys):
    quiet = lead(name="sam-api-lead", person="sam", folders=["apps/api/"])
    quiet.active = time.time() - 3 * HOURS
    github.add(quiet)
    assert cli.claim(config, argparse.Namespace(stream="api", folders=["apps/api/"], person=None)) == 0
    assert any("claimed: ana-api-lead took apps/api/, since you were silent" in line for line in posted(github))


def test_who_marks_a_silent_lead_and_its_loans(home, config, github, capsys):
    quiet = lead(name="sam-api-lead", person="sam", folders=["apps/api/"])
    quiet.active, quiet.lent = time.time() - 3 * HOURS, [{"to": "ana-web-lead", "paths": ["apps/api/"], "cards": [4]}]
    github.add(quiet)
    assert cli.main(["who"]) == 0
    out = capsys.readouterr().out
    assert "Folders: apps/api/; lends apps/api/ to ana-web-lead for #4. Silent for 180 minutes" in out


# Leads gone for days


def test_leads_gone_past_drop_after_hours_leave_the_registry_and_who(home, host, config, github, capsys):
    (host / ".colony" / "colony.toml").write_text(CONFIG + "\n[leads]\ndrop_after_hours = 24\n")
    config = cli.load_config()
    presence.write_registry({"ana-old-lead": {"person": "ana", "folders": ["apps/old/"]},
                             "ana-web-lead": {"person": "ana", "folders": ["apps/web/"]}})
    github.add(lead(name="ana-web-lead", folders=["apps/web/"]))
    github.add(lead(name="ana-old-lead", folders=["apps/old/"], at=time.time() - 30 * HOURS))
    github.add(lead(name="ana-api-lead", folders=["apps/api/"], at=time.time() - 2 * HOURS))
    with folders.changing() as data:
        data["seen"]["ana-old-lead"] = time.time() - 30 * HOURS
    assert folders.leads_command(config, argparse.Namespace()) == 0
    out = capsys.readouterr().out
    assert "Dropped, gone for 24 hours or more: ana-old-lead." in out
    assert set(presence.registry()) == {"ana-web-lead"}
    assert cli.main(["who"]) == 0
    out = capsys.readouterr().out
    assert "Gone, no status in 15 minutes: ana-api-lead" in out and "ana-old-lead" not in out
    assert "And 1 gone for 24 hours or more, no longer listed." in out


def test_the_leads_settings_refuse_an_unknown_key_and_a_bad_value(home, host, config):
    for table, message in (("[leads]\nsilence = 5\n", "has no key 'silence'"),
                           ("[leads]\nsilent_minutes = 0\n", "silent_minutes is a number above 0")):
        (host / ".colony" / "colony.toml").write_text(CONFIG + "\n" + table)
        with pytest.raises(cli.ColonyError, match=message):
            cli.load_config()


# Worktrees inside the repo


def test_worktrees_default_to_a_folder_inside_the_main_checkout_from_any_worktree(home, host, monkeypatch):
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG.replace('worktrees = "~/trees"\n', ""))
    commit_all(host)
    config = cli.load_config()
    assert config["project"]["worktrees"] == str(host / ".worktrees")
    folders.ready(config)  # as `colony worktree add` does: it makes the folder and keeps it out of `git status`
    tree = host / ".worktrees" / "demo-builder-1-3"
    subprocess.run(["git", "-C", str(host), "worktree", "add", "-q", "-b", "b/3", str(tree)], check=True)
    monkeypatch.chdir(tree)
    assert cli.load_config()["project"]["worktrees"] == str(host / ".worktrees")  # never nested in the worktree
    assert "/.worktrees/" in (host / ".git" / "info" / "exclude").read_text().splitlines()
    status = subprocess.run(["git", "-C", str(host), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout == ""


def test_loading_the_config_writes_nothing_and_the_exclude_line_is_only_ever_appended(home, host, monkeypatch):
    """Regression: every config load could rewrite .git/info/exclude whole, which first empties it, so two commands
    starting at once could lose the person's own lines. Loading the config now writes nothing; folders.ready and
    `colony hooks install` add the line, appending it when it is missing and never rewriting the file."""
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG.replace('worktrees = "~/trees"\n', ""))
    commit_all(host)
    exclude = host / ".git" / "info" / "exclude"
    exclude.write_text("# the person's own\n*.local\nbuild/")  # no newline at its end
    config = cli.load_config()
    assert exclude.read_text() == "# the person's own\n*.local\nbuild/"
    monkeypatch.setattr(folders.Path, "write_text", lambda *args, **kwargs: pytest.fail("the file was rewritten"))
    folders.ready(config)
    assert exclude.read_text() == "# the person's own\n*.local\nbuild/\n/.worktrees/\n"
    folders.ready(config)
    assert exclude.read_text().count("/.worktrees/") == 1


def test_hooks_install_keeps_the_worktrees_folder_out_of_git_status(home, host):
    from colony import guards

    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG.replace('worktrees = "~/trees"\n', ""))
    commit_all(host)
    assert guards.install(cli.load_config(), argparse.Namespace(dry_run=False)) == 0
    assert "/.worktrees/" in (host / ".git" / "info" / "exclude").read_text().splitlines()


def test_worktree_add_makes_one_inside_the_folder_and_refuses_a_name_that_leaves_it(home, host, capsys):
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG.replace('worktrees = "~/trees"\n', ""))
    commit_all(host)
    config = cli.load_config()
    assert cli.main(["worktree", "add", "next-1", "HEAD", "--detach"]) == 0
    assert capsys.readouterr().out.strip() == (host / ".worktrees" / "demo-next-1").as_posix()
    with pytest.raises(cli.ColonyError, match="is not a worktree name"):
        folders.worktree_path(config, "../escape")
    assert cli.main(["worktree", "path", "builder-2-9"]) == 0
    assert capsys.readouterr().out.strip() == (host / ".worktrees" / "demo-builder-2-9").as_posix()


def test_worktree_check_names_each_worktree_outside_the_folder_and_how_to_move_it(home, host, capsys):
    (host / ".colony").mkdir()
    (host / ".colony" / "colony.toml").write_text(CONFIG.replace('worktrees = "~/trees"\n', ""))
    commit_all(host)
    stray = home / "Desktop" / "demo-builder-1-5"
    subprocess.run(["git", "-C", str(host), "worktree", "add", "-q", "-b", "b/5", str(stray)], check=True)
    assert cli.main(["worktree", "check"]) == 1
    out = capsys.readouterr().out
    assert "1 worktree sits outside" in out and f"git worktree move {stray.resolve().as_posix()}" in out
    config = cli.load_config()
    assert any("1 worktree sits outside" in line for line in folders.notes(config))


def test_a_worktrees_folder_outside_the_repo_is_named_once_a_day_when_the_lead_starts(home, config, github, capsys):
    from test_hi import hi

    out = hi(capsys)
    assert "[project] worktrees is" in out and 'set it to ".worktrees", inside the repo' in out
    assert "[project] worktrees is" not in hi(capsys)  # once a day
