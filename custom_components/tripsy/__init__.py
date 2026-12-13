"""The Tripsy integration: your Tripsy itinerary as a calendar and sensors."""

from __future__ import annotations

from aiotripsy import TripsyClient
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)

from .api import ConfigEntryAuth
from .coordinator import TripsyConfigEntry, TripsyCoordinator
from .oauth import async_ensure_implementation

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: TripsyConfigEntry) -> bool:
    """Set up Tripsy from a config entry."""
    # Registers Tripsy's sign-in with Home Assistant; needed after every restart.
    async_ensure_implementation(hass)
    implementation = await async_get_config_entry_implementation(hass, entry)
    session = OAuth2Session(hass, entry, implementation)
    client = TripsyClient(ConfigEntryAuth(async_get_clientsession(hass), session))

    coordinator = TripsyCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TripsyConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
