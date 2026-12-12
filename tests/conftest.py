"""Shared fixtures for the Tripsy integration tests."""

from __future__ import annotations

# Import before any test freezes time: mashumaro compiles the models on import and
# would otherwise bake freezegun's fake date class into their parsers.
import aiotripsy  # noqa: F401
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .common import mock_config_entry, mock_tripsy_api

# 12:00 in New York on 31 May 2026: during the Boston trip, with the flight to
# Rome departing at 18:30 the same evening.
NOW = "2026-05-31T16:00:00+00:00"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/tripsy in every test."""


@pytest.fixture
async def frozen_now(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """Freeze time at NOW with Home Assistant in New York."""
    await hass.config.async_set_time_zone("America/New_York")
    freezer.move_to(NOW)
    return freezer


@pytest.fixture
def pref_disable_polling() -> bool:
    """Override with parametrize to set up the entry with polling turned off."""
    return False


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
    pref_disable_polling: bool,
) -> MockConfigEntry:
    """Set up one entry against the fixture account."""
    mock_tripsy_api(aioclient_mock)
    entry = mock_config_entry(pref_disable_polling=pref_disable_polling)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
