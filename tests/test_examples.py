"""The examples/ folder: each example's colony.toml loads with Colony's own config reader, and names only keys the
docs, the example config or a mode's defaults describe."""
import re
import tomllib
from importlib import resources
from pathlib import Path

import pytest

from colony import cli

REPO = Path(__file__).resolve().parent.parent
PACKAGE = Path(str(resources.files("colony")))
EXAMPLES = sorted((REPO / "examples").glob("*/colony.toml"))
# Tables whose keys are names the team picks, such as an account's or a lock's: their inner keys are checked instead.
NAMED = {"accounts", "people", "locks", "services"}


def described() -> str:
    """Every text that describes a key: the docs, the example config and the mode files."""
    files = [*(REPO / "docs").glob("*.md"), PACKAGE / "colony.toml.example", *(PACKAGE / "modes").glob("*.toml")]
    return "\n".join(path.read_text() for path in files)


def keys(config: dict):
    """Each (table, key) a config sets, with a named table's inner keys in place of its names."""
    for table, values in config.items():
        for key, value in values.items():
            if table in NAMED and isinstance(value, dict) and key != "names":
                yield from ((f"{table}.{key}", inner) for inner in value)
            else:
                yield table, key


def test_there_are_examples_and_each_has_a_readme():
    assert len(EXAMPLES) >= 3
    for path in EXAMPLES:
        assert (path.parent / "README.md").is_file(), path.parent.name


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.parent.name)
def test_each_example_loads_with_the_config_reader(path, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    config = cli.load_config(path)
    assert config["project"]["mode"] == tomllib.loads(path.read_text())["project"]["mode"]


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.parent.name)
def test_each_example_names_only_described_keys(path):
    text = described()
    unknown = [f"[{table}] {key}" for table, key in keys(tomllib.loads(path.read_text()))
               if not re.search(rf"`(\[[\w.-]+\] )?{re.escape(key)}`|^#? *{re.escape(key)} *=", text, re.M)]
    assert unknown == []


def test_the_readme_links_the_examples():
    assert "(examples/)" in (REPO / "README.md").read_text()
