"""Tests for `colony check-docs`: each test writes a small vault into a temporary git repo, runs the repo's own
plug-in checks or writes the decision log, and reads what the run prints and returns."""
import argparse
import re
import subprocess
from argparse import Namespace
from pathlib import Path

import pytest

from colony import cli, portable, vault

TYPES = ("readme-page", "living-spec", "decision-record", "rule", "research-report", "singleton")


def page(kind: str, body: str, created: str = "2026-11-02", description: str = "A page for the tests.") -> str:
    """One vault page with frontmatter."""
    return f"---\ntype: {kind}\ncreated: {created}\ndescription: {description}\n---\n\n{body}\n"


def readme(title: str, *items: str) -> str:
    """A README that lists the given links under ## Pages."""
    return page("readme-page", f"# {title}\n\nThe folder's map.\n\n## Pages\n\n" + "".join(f"- {i}\n" for i in items))


BASE = {
    "knowledge/README.md": readme("Knowledge", "[[alpha]]: the first page.", "[The wiki](wiki/README.md)"),
    "knowledge/alpha.md": page("living-spec", "# Alpha\n\n## Scope\n\nThe app starts in `src/app.py:3`.\n\n"
                                              "See [[beta#Usage]] and [the wiki](wiki/README.md#pages)."),
    "knowledge/wiki/README.md": readme("Wiki", "[[beta]]: the second page."),
    "knowledge/wiki/beta.md": page("living-spec", "# Beta\n\n## Usage\n\nBack to [[alpha]]."),
    "src/app.py": "print('hi')\n",
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An empty git repo as the working folder."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def write(root: Path, files: dict, types=TYPES) -> None:
    """The base vault with `files` laid over it (None removes a base file), and a .types/ file per type."""
    for name, text in {**BASE, **files}.items():
        if text is not None:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
    for kind in types:
        (root / "knowledge/.types").mkdir(parents=True, exist_ok=True)
        (root / f"knowledge/.types/{kind}.md").write_text(f"# {kind}\n")


def run(capsys, knowledge=None, **flags) -> tuple[int, str]:
    """One `colony check-docs` run, with its exit code and what it printed."""
    args = Namespace(staged=flags.get("staged", False), strict=flags.get("strict", False),
                     index=flags.get("index", False))
    code = vault.check_docs({"knowledge": knowledge or {}}, args)
    return code, capsys.readouterr().out


def checked(repo, capsys, files=None, knowledge=None, **flags) -> tuple[int, str]:
    """Write the vault, then run the checks on it."""
    write(repo, files or {})
    return run(capsys, knowledge, **flags)


# decision_log

LOG_FILES = {
    "knowledge/wiki/calendar/use-db.md": page("decision-record", "# Use a database\n\nThis record replaces "
                                              "[[use-files]].", description="We store events in a database. Since 1."),
    "knowledge/wiki/calendar/pick-a-week.md": page("decision-record", "# Weeks start on Monday",
                                                   description=">\n  Weeks start on Monday.\n  Always."),
    "knowledge/archive/use-files.md": page("decision-record", "# Use files\n\nReplaced by [[use-db]].",
                                           description="We stored events in files."),
    "knowledge/archive/old-thing.md": page("decision-record", "# Old thing", description="An old thing."),
    "knowledge/wiki/ship-on-fridays.md": page("decision-record", "# Ship on Fridays", description="We ship on Fridays."),
}
LOG_BODY = """
## Calendar

- [[pick-a-week]]: Weeks start on Monday.
- [[use-db]]: We store events in a database.
- [[use-files]]: We stored events in files. (replaced by [[use-db]])

## General

- [[ship-on-fridays]]: We ship on Fridays.
- [[old-thing]]: An old thing. (replaced)
"""
def test_index_writes_the_log_by_area_active_first(repo, capsys):
    files = {**LOG_FILES, "knowledge/alpha.md": page("living-spec", "# Alpha\n\n[[gone]]")}
    code, out = checked(repo, capsys, files, index=True)
    assert code == 0, out
    assert out.strip() == "check-docs: wrote knowledge/decisions.md, 5 decision record(s)"
    head = f"---\ntype: singleton\ndescription: {vault.LOG_DESCRIPTION}\n---\n\n# Decisions\n\n{vault.LOG_NOTICE}\n"
    assert (repo / "knowledge/decisions.md").read_text() == head + LOG_BODY
    code, out = run(capsys, index=True)
    assert out.strip() == "check-docs: kept knowledge/decisions.md, 5 decision record(s)"


def test_index_rewrites_a_hand_edited_log(repo, capsys):
    checked(repo, capsys, LOG_FILES, index=True)
    log = repo / "knowledge/decisions.md"
    generated = log.read_text()
    log.write_text(generated + "- [[ship-on-fridays]]: An extra line.\n")
    code, out = run(capsys, index=True)
    assert code == 0 and "check-docs: wrote" in out
    assert log.read_text() == generated


def test_a_run_without_plugins_checks_nothing_and_writes_no_log(repo, capsys):
    code, out = checked(repo, capsys, LOG_FILES)
    assert code == 0
    assert out.strip() == "check-docs: no checks to run: [knowledge] plugins in .colony/colony.toml names none"
    assert not (repo / "knowledge/decisions.md").exists()


# modes and settings

def test_no_check_is_built_in_and_a_key_that_names_none_is_left_alone():
    """Regression: Colony 0.19 shipped 11 built-in checks, which a config may still name, such as `orphans = "off"`
    or `rule_budgets`. Those keys are left alone like any other key colony.toml doesn't use, never an error."""
    settings = vault.read_settings({"knowledge": {"orphans": "off", "links": "fail", "size_caps": "warn",
                                                  "rule_budgets": {"performance": 16000}, "caps": {"prd": 9}}})
    assert settings.modes == {} and settings.vault == "knowledge"


@pytest.mark.parametrize("knowledge, message", [
    ({"plugins": "tools/docs_checks.py"}, "plugins must be a list of strings"),
    ({"vault": ""}, "vault must name a folder"),
])
def test_a_bad_setting_is_an_error(repo, knowledge, message):
    with pytest.raises(cli.ColonyError, match=message):
        vault.read_settings({"knowledge": knowledge})


def test_the_vault_folder_comes_from_the_config(repo, capsys):
    for name, text in {**BASE, **LOG_FILES}.items():
        target = repo / name.replace("knowledge/", "docs/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    code, out = run(capsys, {"vault": "docs/"}, index=True)
    assert code == 0 and "wrote docs/decisions.md" in out, out
    with pytest.raises(cli.ColonyError, match="no vault at knowledge/"):
        run(capsys)


def test_add_commands_routes_check_docs():
    parser = argparse.ArgumentParser()
    vault.add_commands(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["check-docs", "--staged", "--strict"])
    assert args.run is vault.check_docs and args.staged and args.strict and not args.index


# Plug-ins: the repo's own checks

PLUGIN = '''
from pathlib import Path

CHECKS = {"no_glass": "fail", "nav_citations": "warn"}
ONE_PAGE = ("no_glass",)


def run(check, repo, vault, files):
    pages = sorted(Path(vault).rglob("*.md")) if files is None else sorted(p for p in files if p.suffix == ".md")
    if check == "no_glass":
        return [(page, n, "says glass") for page in pages
                for n, line in enumerate(page.read_text().splitlines(), 1) if "glass" in line]
    return [("knowledge/README.md", 0, "no NAV citation")]
'''


def plugged(repo, capsys, files=None, knowledge=None, plugin=PLUGIN, **flags):
    """Write the vault and the plug-in at tools/docs_checks.py, then run the checks with it."""
    (repo / "tools").mkdir(exist_ok=True)
    (repo / "tools" / "docs_checks.py").write_text(plugin)
    return checked(repo, capsys, files, {"plugins": ["tools/docs_checks.py"], **(knowledge or {})}, **flags)


def test_a_plugins_checks_run_in_their_modes_and_count_in_the_tally(repo, capsys):
    code, out = plugged(repo, capsys, {"knowledge/notes/a.md": page("note", "# A\\n\\nA glass wall.")})
    assert code == 1, out
    assert "knowledge/notes/a.md:" in out and ": says glass" in out
    assert "knowledge/README.md: warning: no NAV citation" in out
    assert "check-docs: no_glass 1, nav_citations 1 (warn)" in out.splitlines()


def test_a_plugin_check_takes_its_mode_from_the_config(repo, capsys):
    code, out = plugged(repo, capsys, {"knowledge/notes/a.md": page("note", "# A\\n\\nA glass wall.")},
                        {"no_glass": "warn", "nav_citations": "off"})
    assert "no_glass 1 (warn)" in out and "nav_citations off" in out
    code, out = run(capsys, {"plugins": ["tools/docs_checks.py"], "nav_citations": "warn"}, strict=True)
    assert code == 1 and "nav_citations 1," not in out and "nav_citations 1" in out


def test_staged_runs_only_a_plugins_one_page_checks_on_the_staged_files(repo, capsys):
    write(repo, {"knowledge/notes/a.md": page("note", "# A\\n\\nA glass wall.")})
    (repo / "tools").mkdir()
    (repo / "tools" / "docs_checks.py").write_text(PLUGIN)
    subprocess.run(["git", "add", "knowledge/notes/a.md"], cwd=repo, check=True)
    code, out = run(capsys, {"plugins": ["tools/docs_checks.py"]}, staged=True)
    assert code == 1 and ": says glass" in out
    assert "nav_citations" not in out.split("--staged skips")[0] and "nav_citations" in out.split("--staged skips")[1]


@pytest.mark.parametrize("plugin, message", [
    ("CHECKS = {'x': 'loud'}\ndef run(*a): return []", "CHECKS must map each check to off, note, warn or fail"),
    ("CHECKS = {'x': 'fail'}", "needs run(check, repo, vault, files)"),
    ("CHECKS = {'x': 'fail'}\nONE_PAGE = ('y',)\ndef run(*a): return []", "ONE_PAGE names a check not in its CHECKS"),
    ("import nothing_by_this_name", "failed to load: ModuleNotFoundError"),
])
def test_a_bad_plugin_is_an_error(repo, capsys, plugin, message):
    with pytest.raises(cli.ColonyError, match=re.escape(message)):
        plugged(repo, capsys, plugin=plugin)


def test_two_plugins_may_not_share_a_check_name(repo, capsys):
    (repo / "tools").mkdir()
    (repo / "tools" / "docs_checks.py").write_text(PLUGIN)
    (repo / "tools" / "more_checks.py").write_text("CHECKS = {'no_glass': 'fail'}\ndef run(*a): return []\n")
    with pytest.raises(cli.ColonyError, match="its check 'no_glass' has the name of another check"):
        checked(repo, capsys, knowledge={"plugins": ["tools/docs_checks.py", "tools/more_checks.py"]})


def test_a_plugin_check_that_crashes_fails_the_run_instead_of_passing(repo, capsys):
    with pytest.raises(cli.ColonyError, match="tools/docs_checks.py: x crashed, so the run counts as failed"):
        plugged(repo, capsys, plugin="CHECKS = {'x': 'fail'}\ndef run(*a): raise KeyError('nav')")
    with pytest.raises(cli.ColonyError, match="returned 'oops', not"):
        plugged(repo, capsys, plugin="CHECKS = {'x': 'fail'}\ndef run(*a): return ['oops']")


def test_a_plugin_outside_the_repo_is_refused(repo, capsys):
    with pytest.raises(cli.ColonyError, match="is not a Python file in this repo"):
        checked(repo, capsys, knowledge={"plugins": ["../elsewhere.py"]})


def test_a_note_warns_even_under_strict_while_a_warn_fails(repo, capsys):
    code, out = plugged(repo, capsys, {"knowledge/notes/a.md": page("note", "# A\\n\\nA glass wall.")},
                        {"no_glass": "warn", "nav_citations": "note"}, strict=True)
    assert code == 1 and "no_glass 1," in out and "nav_citations 1 (note)" in out
    assert "knowledge/README.md: warning: no NAV citation" in out
    (repo / "knowledge" / "notes" / "a.md").unlink()
    code, out = plugged(repo, capsys, knowledge={"nav_citations": "note"}, strict=True)
    assert code == 0 and "with 1 warning(s)" in out, out


def test_staged_runs_a_plugin_on_a_staged_file_outside_the_vault(repo, capsys):
    write(repo, {})
    (repo / "tools").mkdir()
    (repo / "tools" / "docs_checks.py").write_text(PLUGIN)
    (repo / "guide").mkdir()
    (repo / "guide" / "README.md").write_text("# Guide\n\nA glass door.\n")
    subprocess.run(["git", "add", "guide/README.md"], cwd=repo, check=True)
    code, out = run(capsys, {"plugins": ["tools/docs_checks.py"]}, staged=True)
    assert code == 1 and "guide/README.md:3: says glass" in out
    subprocess.run(["git", "reset", "-q"], cwd=repo, check=True)
    code, out = run(capsys, {"plugins": ["tools/docs_checks.py"]}, staged=True)
    assert code == 0 and "no staged pages" in out


LONG_NAME = "a-page-whose-name-alone-takes-the-path-past-the-limit-the-test-sets-for-windows.md"


@pytest.fixture
def windows_limit(repo, monkeypatch):
    """Windows' path limit, set just past the base vault's paths: a plain path at it or longer is missing, as on a
    Windows computer without LongPathsEnabled, and a long-path-prefixed one reads."""
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "MAX_PATH", len(str(repo)) + 60)

    def limited(original, missing):
        def call(path, *args, **kwargs):
            text = str(path)
            if text.startswith(portable.LONG_PREFIX):
                return original(Path(text[len(portable.LONG_PREFIX):]), *args, **kwargs)
            if len(text) >= portable.MAX_PATH:
                return missing(path)
            return original(path, *args, **kwargs)
        return call

    def unreadable(path):
        raise FileNotFoundError(2, "The system cannot find the path specified", str(path))

    monkeypatch.setattr(Path, "read_text", limited(Path.read_text, unreadable))
    monkeypatch.setattr(Path, "is_file", limited(Path.is_file, lambda path: False))
    monkeypatch.setattr(Path, "exists", limited(Path.exists, lambda path: False))
    return repo


def test_long_path_prefixes_only_a_windows_path_at_the_limit_made_absolute_first(repo, monkeypatch):
    monkeypatch.setattr(portable, "MAX_PATH", len(str(repo)) + 20)
    short, long = Path("knowledge/a.md"), Path("knowledge/wiki/../wiki") / LONG_NAME
    monkeypatch.setattr(portable, "WINDOWS", False)
    assert portable.long_path(long) == long
    monkeypatch.setattr(portable, "WINDOWS", True)
    assert portable.long_path(short) == short
    prefixed = portable.long_path(long)
    assert str(prefixed) == portable.LONG_PREFIX + str((repo / "knowledge" / "wiki" / LONG_NAME).absolute())
    assert portable.long_path(prefixed) == prefixed


def test_a_page_past_windows_path_limit_is_read_through_the_long_path_prefix(windows_limit, capsys):
    long_page = Path("knowledge/wiki") / LONG_NAME
    assert portable.too_long(windows_limit / long_page)
    code, out = checked(windows_limit, capsys, {
        "knowledge/wiki/README.md": readme("Wiki", "[[beta]]: the second page.", f"[[{LONG_NAME[:-3]}]]: a long one."),
        long_page.as_posix(): page("decision-record", "# Long\n\nReplaced by [[beta]] and [the map](README.md)."),
    }, index=True)
    assert code == 0, out
    assert "1 decision record(s)" in out
    assert f"- [[{LONG_NAME[:-3]}]]: A page for the tests. (replaced by [[beta]])" in \
        (windows_limit / "knowledge/decisions.md").read_text()


def test_a_page_check_docs_cannot_read_stops_it_with_one_line_naming_the_page(repo, capsys, monkeypatch):
    write(repo, {})
    target = repo / "knowledge" / "alpha.md"
    original = Path.read_text

    def refused(path, *args, **kwargs):
        if Path(str(path).removeprefix(portable.LONG_PREFIX)) == target:
            raise PermissionError(13, "Access is denied", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refused)
    with pytest.raises(cli.ColonyError) as error:
        run(capsys, index=True)
    message = str(error.value)
    assert "\n" not in message
    assert str(target) in message and "Access is denied" in message
