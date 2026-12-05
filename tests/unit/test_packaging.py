"""The licence declared in ``pyproject.toml`` must be the one the repo ships."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_declared_licence_matches_license_file():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert project["license"] == "MIT"
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License\n")
    # PEP 639: a licence expression replaces the "License ::" classifiers.
    assert not [c for c in project["classifiers"] if c.startswith("License ::")]
