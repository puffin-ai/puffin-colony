"""Tests for the first run on a computer: `colony` installs the colony-setup skill once, with no extra command."""
from importlib import resources
from pathlib import Path

from colony import cli

from conftest import REAL_FIRST_RUN

PACKAGE = Path(str(resources.files("colony")))
REPO = Path(__file__).resolve().parent.parent
SETUP_WORDS = "set up Puffin Colony"


def test_the_install_steps_name_the_words_that_start_setup_in_a_fresh_repo():
    """The setup skill loads in every repo, so a plain hi must not start setup where nobody wants Colony: the
    README and the install page give the words its description answers to, and never a bare hi for setup."""
    description = (PACKAGE / "skills" / "colony-setup" / "SKILL.md").read_text().split("\n---", 1)[0]
    assert SETUP_WORDS in description
    assert "says hi or opens a session without a task in a repo whose CLAUDE.md or AGENTS.md names" in description
    for page in (REPO / "README.md", REPO / "docs" / "install.md"):
        text = page.read_text()
        assert SETUP_WORDS in text, page.name
        for bare in ("Say **hi**", "there and say hi", "saying hi is enough"):
            assert bare not in text, (page.name, bare)


def test_the_first_run_installs_the_setup_skill_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "first_run", REAL_FIRST_RUN)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["tools"]) == 0  # no Claude settings folder yet: nothing written, no marker
    assert not (tmp_path / ".claude").exists()

    (tmp_path / ".claude").mkdir()
    assert cli.main(["tools"]) == 0
    skill = tmp_path / ".claude" / "skills" / "colony-setup" / "SKILL.md"
    assert skill.read_text() == (PACKAGE / "skills" / "colony-setup" / "SKILL.md").read_text()
    assert (tmp_path / ".claude" / cli.FIRST_RUN).exists()
    assert "installed the colony-setup skill" in capsys.readouterr().err

    skill.parent.joinpath("SKILL.md").unlink()  # the person removed it: the next run leaves it removed
    assert cli.main(["tools"]) == 0
    assert not skill.exists()
    assert "installed" not in capsys.readouterr().err


def test_the_first_run_uses_the_settings_folder_claude_config_dir_names(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "first_run", REAL_FIRST_RUN)
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["tools"]) == 0
    assert (folder / "skills" / "colony-setup" / "SKILL.md").exists()
    assert (folder / cli.FIRST_RUN).exists()


def uv_run(monkeypatch, prefix: str, listed: str = ""):
    """A stand-in uv: record each call, and answer `uv tool list` with `listed`."""
    calls = []
    monkeypatch.setattr(cli.sys, "prefix", prefix)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/bin/{name}" if name == "uv" else None)
    monkeypatch.setattr(cli, "_out", lambda argv: calls.append(argv) or listed)

    def run(argv, **kwargs):
        calls.append(argv)
        return cli.subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(cli.subprocess, "run", run)
    return calls


def test_a_uvx_or_npx_run_installs_colony_for_good_once(monkeypatch, capsys):
    calls = uv_run(monkeypatch, "/Users/x/.cache/uv/archive-v0/AbC123")
    cli.install_permanently()
    assert ["uv", "tool", "install", "puffin-colony"] in calls and ["uv", "tool", "update-shell"] in calls
    assert "installing Puffin Colony for good" in capsys.readouterr().err
    calls = uv_run(monkeypatch, "/Users/x/.cache/uv/archive-v0/AbC123", listed="puffin-colony v0.2.0\n- colony\n")
    cli.install_permanently()
    assert calls == [["uv", "tool", "list"]]  # already installed for good: nothing more


def test_a_permanent_install_never_installs_again(monkeypatch):
    calls = uv_run(monkeypatch, "/Users/x/.local/share/uv/tools/puffin-colony")
    cli.install_permanently()
    assert calls == []


def test_the_first_run_installs_for_good_before_the_skill(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "first_run", REAL_FIRST_RUN)
    seen = []
    monkeypatch.setattr(cli, "install_permanently", lambda: seen.append("install"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    cli.main(["tools"])
    assert seen == ["install"]
