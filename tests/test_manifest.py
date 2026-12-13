"""Tests that the files describing the integration agree with what the tests run against."""

from __future__ import annotations

import json
import tomllib
from importlib.metadata import version
from pathlib import Path

from awesomeversion import AwesomeVersion
from homeassistant.const import __version__ as HA_VERSION

ROOT = Path(__file__).parent.parent
MANIFEST = json.loads((ROOT / "custom_components/tripsy/manifest.json").read_text())


def _locked_version(package: str) -> str:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    (entry,) = (p for p in lock["package"] if p["name"] == package)
    return str(entry["version"])


def test_tests_run_against_the_aiotripsy_users_install() -> None:
    (requirement,) = (r for r in MANIFEST["requirements"] if r.startswith("aiotripsy"))
    pinned = requirement.removeprefix("aiotripsy==")

    assert pinned == _locked_version("aiotripsy") == version("aiotripsy")


def test_tests_run_on_a_supported_home_assistant() -> None:
    minimum = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]

    assert AwesomeVersion(HA_VERSION) >= AwesomeVersion(minimum)
    assert _locked_version("homeassistant") == HA_VERSION
