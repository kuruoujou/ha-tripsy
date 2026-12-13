"""Tests for the downloadable diagnostics."""

from __future__ import annotations

import json
from dataclasses import fields

from aiotripsy import Activity, Hosting, Transportation, Trip
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.tripsy.diagnostics import KEEP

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
        *("Test User", "Italy", "Boston", "Harbor Hotel", "AZ609", "ITA Airways", "23A"),
    )
    for secret in secrets:
        assert secret not in text
    assert result["entry"]["data"]["token"] == REDACTED
    assert result["entry"]["title"] == REDACTED
    assert result["entry"]["unique_id"] == REDACTED
    trip = result["data"]["trips"]["42"]
    assert trip["name"] == REDACTED
    assert trip["starts_at"] == "2026-06-01"
    assert trip["timezone"] == "Europe/Rome"
    leg = result["data"]["transportations"][0]
    assert leg["departure_at"] == "2026-05-31T22:30:00+00:00"
    assert leg["transportation_type"] == "airplane"
    assert result["update_interval_seconds"] == 300


async def test_every_other_field_is_redacted(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    result = await get_diagnostics_for_config_entry(hass, hass_client, setup_integration)
    items = [
        *result["data"]["trips"].values(),
        *result["data"]["transportations"],
        *result["data"]["hostings"],
        *result["data"]["activities"],
    ]

    assert items
    for item in items:
        for name, value in item.items():
            assert name in KEEP or value in (REDACTED, None, "", []), name


def test_kept_fields_exist() -> None:
    # Guards against a typo silently keeping nothing.
    names = {f.name for model in (Trip, Transportation, Hosting, Activity) for f in fields(model)}

    assert names >= KEEP
