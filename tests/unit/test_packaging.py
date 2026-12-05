"""Packaging metadata: the licence, and the one name every entry point uses."""

import tomllib
from pathlib import Path

import doc_chipper

ROOT = Path(__file__).resolve().parents[2]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_declared_licence_matches_license_file():
    assert PROJECT["license"] == "MIT"
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License\n")
    # PEP 639: a licence expression replaces the "License ::" classifiers.
    assert not [c for c in PROJECT["classifiers"] if c.startswith("License ::")]


def test_distribution_command_and_plugin_groups_share_the_package_name():
    assert PROJECT["name"] == "doc-chipper"
    assert PROJECT["scripts"] == {"doc-chipper": "doc_chipper.cli:main"}
    assert (ROOT / "src" / "doc_chipper" / "__init__.py").is_file()
    groups = PROJECT["entry-points"]
    assert groups and all(group.startswith("doc_chipper.") for group in groups)
    targets = [target for group in groups.values() for target in group.values()]
    assert all(target.startswith("doc_chipper.") for target in targets)


def test_package_version_matches_the_released_version():
    """The release workflow checks the tag against ``pyproject.toml`` only."""
    assert doc_chipper.__version__ == PROJECT["version"]
