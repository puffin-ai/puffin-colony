"""Tests for the presets' three rule levels (core, essentials, rules) and the skills the package ships."""
import re
import tomllib
from importlib import resources
from pathlib import Path

import pytest

from colony import cli, guards

PACKAGE = Path(str(resources.files("colony")))
PRESETS = PACKAGE / "presets"
SKILLS = PACKAGE / "skills"
LEAN_RULES = ("coding", "testing", "security", "performance", "accessibility", "git", "conversation", "skills")
PUFFIN_RULES = ("performance", "full-stack", "accessibility", "coding", "design-principles", "testing",
                "performance-service", "security-and-privacy", "database", "commits", "pull-requests", "writing",
                "docs", "conversation", "skills")
HONESTY = ("Report a failure as a failure", "Quote the output behind every success claim", "Never weaken a check",
           "Keep secrets out of output", "Add, remove or upgrade no dependency", "spend no money")
POINTERS = (".colony/rules/", "AGENTS.md", ".colony/playbook.md", "skills.md")
KNOWLEDGE_RULES = PACKAGE / "knowledge" / "rules"
# The words every session of a role loads before any work, per preset: the core, the CLAUDE.md pointer line, and every
# shipped skill's description. A line one role alone uses belongs in that role's skill, which loads only for it.
ALWAYS_LOADED_BUDGET = {"lean": 1150, "puffin": 1325, "hack": 1100}
LEAN_CORE_BEFORE = 595  # the lean core's words before its role-only lines moved into the role skills
PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w-]*)\}")


def files(preset: str) -> list[Path]:
    return sorted(path for path in (PRESETS / preset).rglob("*") if path.is_file())


def shipped_skills() -> list[str]:
    return sorted(path.name for path in SKILLS.iterdir() if path.is_dir() and not path.name.startswith((".", "_")))


@pytest.mark.parametrize("preset", ["lean", "puffin"])
def test_each_preset_holds_the_three_levels(preset):
    root = PRESETS / preset
    assert sorted(path.name for path in root.iterdir() if not path.name.startswith(".")) == [
        "core.md", "essentials", "rules"]
    assert list((root / "essentials").glob("*.md")) and list((root / "rules").glob("*.md"))


@pytest.mark.parametrize("preset", ["lean", "puffin"])
def test_each_core_is_under_1500_words_holds_the_honesty_duties_and_points_to_the_other_levels(preset):
    text = (PRESETS / preset / "core.md").read_text()
    assert len(text.split()) < 1500
    for line in HONESTY + POINTERS:
        assert line in text, line


@pytest.mark.parametrize("preset", ["lean", "puffin"])
def test_every_rule_a_core_or_an_essentials_file_names_ships_in_its_preset(preset):
    shipped = {path.name for path in (PRESETS / preset / "rules").glob("*.md")}
    for path in [PRESETS / preset / "core.md", *sorted((PRESETS / preset / "essentials").glob("*.md"))]:
        for named in re.findall(r"`([\w-]+\.md)`", path.read_text()):
            assert named in shipped | {"CLAUDE.md", "AGENTS.md", "SKILL.md"}, (path.name, named)


@pytest.mark.parametrize("path", [path for preset in ("lean", "puffin")
                                  for path in sorted((PRESETS / preset / "essentials").glob("*.md"))],
                         ids=lambda path: f"{path.parent.parent.name}-{path.stem}")
def test_each_essentials_file_numbers_its_must_lines_and_each_line_names_its_rule(path):
    lines = re.findall(r"^(\d+)\. (.+)$", path.read_text(), re.M)
    assert len(lines) >= 5
    assert [int(number) for number, _ in lines] == list(range(1, len(lines) + 1))
    for _, line in lines:
        assert line.startswith(("You must", "A GET must")), line
        assert re.search(r"\(`[^`]+\.md`", line), line
    assert "`.colony/rules/`" in path.read_text()


def test_the_lean_preset_holds_its_rules_and_one_essentials_template():
    assert sorted(path.stem for path in (PRESETS / "lean" / "rules").iterdir()) == sorted(LEAN_RULES)
    assert [path.name for path in (PRESETS / "lean" / "essentials").iterdir()] == ["generic.md"]


@pytest.mark.parametrize("name", LEAN_RULES)
def test_each_lean_rule_is_short_and_has_must_and_must_not_lines(name):
    text = (PRESETS / "lean" / "rules" / f"{name}.md").read_text()
    assert len(text.split()) < 400
    assert "## Must\n" in text and "## Must not\n" in text


def test_the_puffin_preset_ships_every_rule_its_essentials_and_its_core():
    names = {path.relative_to(PRESETS / "puffin").as_posix() for path in files("puffin")}
    assert names == {f"rules/{rule}.md" for rule in PUFFIN_RULES} | {
        "essentials/nextjs.md", "essentials/fastapi.md", "essentials/generic.md", "core.md"}


def test_the_lean_files_hold_no_vault_links_no_product_and_only_the_check_placeholders():
    for path in files("lean"):
        text = path.read_text()
        assert "[[" not in text and "glass" not in text.lower() and "puffin calendar" not in text.lower(), path
        assert set(PLACEHOLDER.findall(text)) <= {"fast_check", "checks"}, path


@pytest.mark.parametrize("preset", ["lean", "puffin"])
def test_each_skills_rule_names_every_shipped_skill(preset):
    text = (PRESETS / preset / "rules" / "skills.md").read_text()
    for name in shipped_skills():
        assert f"`{name}`" in text, name


@pytest.mark.parametrize("name", shipped_skills())
def test_every_shipped_skill_has_a_skill_md_with_its_name_and_a_description(name):
    folder = SKILLS / name
    assert [path.name for path in folder.iterdir() if not path.name.startswith(".")] == ["SKILL.md"]
    text = (folder / "SKILL.md").read_text()
    front = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert front, name
    fields = dict(line.split(": ", 1) for line in front[1].splitlines())
    assert fields["name"] == name
    description = fields["description"]
    assert len(description) > 40 and "Use when" in description, name
    assert description[0].isalpha() and ": " not in description and " #" not in description, name  # plain YAML
    assert "[[" not in text and "glass" not in text.lower() and "puffin calendar" not in text.lower(), name
    assert not re.search(r"\]\((?!https?://)", text), name  # a link to a sibling file the package doesn't ship


def test_the_starter_set_is_every_shipped_skill_beside_the_role_skills():
    assert set(guards.STARTER_SKILLS) == set(shipped_skills()) - set(cli.ROLE_SKILLS) - {cli.SETUP_SKILL}
    assert len(guards.STARTER_SKILLS) == 13


def skill_description(name: str) -> str:
    return re.search(r"^description: (.*)$", (SKILLS / name / "SKILL.md").read_text(), re.M)[1]


def person_only(name: str) -> bool:
    """Whether only the person may invoke the skill, `disable-model-invocation: true`: Claude Code keeps its
    description out of the context until the person invokes it, so it costs no always-loaded words."""
    return re.search(r"^disable-model-invocation: true$", (SKILLS / name / "SKILL.md").read_text(), re.M) is not None


def pointer_line() -> str:
    """The line setup adds at the end of CLAUDE.md beside `@.colony/core.md`."""
    return re.search(r"``( This repo runs .*?) ``", cli.package_file("prompts", "setup.md"))[1]


@pytest.mark.parametrize("preset", sorted(ALWAYS_LOADED_BUDGET))
def test_the_always_loaded_words_stay_under_the_budget(preset):
    words = len((PRESETS / preset / "core.md").read_text().split()) + len(pointer_line().split()) + 2
    words += sum(len(skill_description(name).split()) for name in shipped_skills() if not person_only(name))
    assert words <= ALWAYS_LOADED_BUDGET[preset], words


def test_the_skills_only_the_person_invokes_are_the_ones_the_prompt_hook_names():
    assert sorted(name for name in shipped_skills() if person_only(name)) == ["reframe", "sharpen", "stretch"]
    assert set(cli.PLAYBOOK_SKILLS) == {"reframe", "sharpen", "stretch", "grill-me"}


def test_the_lean_core_is_a_third_shorter_than_before_its_role_lines_moved():
    assert len((PRESETS / "lean" / "core.md").read_text().split()) <= LEAN_CORE_BEFORE * 2 // 3


@pytest.mark.parametrize("preset", ["lean", "puffin"])
def test_each_core_leaves_the_lines_one_role_uses_to_that_roles_skill(preset):
    core = (PRESETS / preset / "core.md").read_text()
    for line in ("colony wait", "A builder talks only to its lead", "The lead answers first", "conversation.md",
                 "What to open for a task", "Add no shim"):
        assert line not in core, line
    builder = (SKILLS / "colony-builder" / "SKILL.md").read_text()
    lead = (SKILLS / "colony-lead" / "SKILL.md").read_text()
    for line in ("run_in_background", "Run the fast check before you end a turn", "existing helper",
                 "one concern", "You talk only to your lead", "`testing.md`", "`security-and-privacy.md`",
                 "Update the docs that describe a behavior"):
        assert line in builder, line
    for line in ("run_in_background", "Only you talk with the person", "`.colony/rules/conversation.md`",
                 "Update the docs that describe a behavior", "docs-life-cycle.md"):
        assert line in lead, line


@pytest.mark.parametrize("path", sorted((PRESETS / "puffin" / "essentials").glob("*.md")), ids=lambda path: path.stem)
def test_each_puffin_essentials_file_holds_the_shim_line_the_core_gave_up(path):
    assert "You must add no shim before the first release to users" in path.read_text()


def test_the_docs_life_cycle_rule_loads_only_for_the_vault():
    front = re.match(r"---\n(.*?)\n---\n", (KNOWLEDGE_RULES / "docs-life-cycle.md").read_text(), re.S)[1]
    assert front.split("paths:\n", 1)[1].splitlines() == ['  - "**/{knowledge}/**"']


def test_the_playbook_puts_every_worktree_in_the_worktrees_folder():
    from importlib import resources
    playbook = (Path(str(resources.files("colony"))) / "playbook.md").read_text()
    assert "worktree add ../" not in playbook and "worktree add --detach ../" not in playbook
    # A hack helper's worktree comes from `colony worktree add`, which puts it in the folder from any checkout.
    assert "colony worktree add <login>-<task> origin/{base}" in playbook and "`{worktrees}`" in playbook
    assert "colony worktree add next-<batch> origin/{base} --detach" in playbook


# The adopted skills and their notices


def test_colony_playbook_prints_an_adopted_skill_without_its_front_matter(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "repo_root", lambda: tmp_path)  # no playbook installed: the package's copies
    for name, first in (("stretch", "Adopted from `be-delusional` by Dan McAteer"),
                        ("sharpen", "Adopted from pstack's `sharpen` skill by Lauren Tan")):
        run = cli.build_parser().parse_args(["playbook", name])
        assert run.run({"project": {}}, run) == 0
        out = capsys.readouterr().out
        assert out.startswith(first) and f"name: {name}" not in out and "## In Colony" in out


def credited() -> list[str]:
    return sorted(path.parent.name for path in SKILLS.glob("*/SKILL.md") if "THIRD-PARTY-NOTICES" in path.read_text())


def test_the_notices_name_every_credited_file_with_its_licence_and_ship_in_the_package():
    notices = (PACKAGE.parent / "THIRD-PARTY-NOTICES").read_text()
    assert credited() == sorted(["sharpen", "reframe", "stretch", "grill-me", "diagnosing-bugs", "tdd", "prototype",
                                 "retro", "implement-spec", "writing-for-agents", "code-review", "git-guardrails"])
    for name in credited():
        assert f"colony/skills/{name}/SKILL.md" in notices, name
    for prompt in ("spec.md", "build-review.md", "build-brief.md"):
        assert f"colony/prompts/{prompt}" in notices, prompt
    for holder in ("Copyright (c) 2026 Lauren Tan", "Copyright (c) 2026 Dan McAteer", "Copyright (c) 2026 Matt Pocock",
                   "Copyright GitHub, Inc.", "Copyright (c) 2025 Jesse Vincent"):
        assert holder in notices, holder
    assert notices.count("Permission is hereby granted, free of charge") == 5
    project = tomllib.loads((PACKAGE.parent / "pyproject.toml").read_text())["project"]
    assert "THIRD-PARTY-NOTICES" in project["license-files"]  # a wheel puts it in dist-info/licenses/


def test_each_adopted_skill_keeps_the_original_text_and_names_its_source_commit():
    for name, source in (("sharpen", "cursor/plugins/blob/bf0c7cd8"), ("reframe", "cursor/plugins/blob/9e278fe4"),
                         ("stretch", "DannyMac180/skills/blob/6ac2463d")):
        text = (SKILLS / name / "SKILL.md").read_text()
        assert source in text and "MIT licence" in text and person_only(name)
    sharpen = (SKILLS / "sharpen" / "SKILL.md").read_text()
    assert "1. Say what a top professional in this field would do here that I'm not asking for." in sharpen
    stretch = (SKILLS / "stretch" / "SKILL.md").read_text()
    assert "Stop after the rewrite. Offer in one line to run it now" in stretch
    assert "Being away is never a yes" in stretch
