"""Tests for the downloadable diagnostics."""

from __future__ import annotations

import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

REDACTED = "**REDACTED**"


async def test_diagnostics_redact_secrets_and_personal_details(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,  # first, so the API token is issued at frozen time
    hass_client: ClientSessionGenerator,
) -> None:
    result = await get_diagnostics_for_config_entry(hass, hass_client, setup_integration)
    text = json.dumps(result)

    secrets = (
        *("old-access", "old-refresh", "SECRET1", "SECRET2", "SECRET3", "SECRET4"),
        *("1 Harbor St", "+1 555", "Pat Partner", "pat@example.com", "pat.jpg", "Door code"),
    )
    for secret in secrets:
        assert secret not in text
    assert result["entry"]["data"]["token"] == REDACTED
    stay = result["data"]["hostings"][0]
    assert stay["latitude"] == REDACTED
    assert stay["name"] == "Harbor Hotel"
    assert result["data"]["trips"]["42"]["name"] == "Italy"
    assert result["update_interval_seconds"] == 300
