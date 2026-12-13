"""Tests for setting up the integration and polling Tripsy."""

from __future__ import annotations

import logging
import time
from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.tripsy.const import DOMAIN
from custom_components.tripsy.oauth import async_ensure_implementation

from .common import (
    API_URL,
    CLIENT_ID,
    TOKEN_URL,
    load_json,
    mock_config_entry,
    mock_tripsy_api,
)


def requested_paths(aioclient_mock: AiohttpClientMocker) -> list[str]:
    return [call[1].path for call in aioclient_mock.mock_calls]


def reauth_flows(hass: HomeAssistant) -> list[object]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_setup_fetches_details_only_for_nearby_trips(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    assert setup_integration.state is ConfigEntryState.LOADED
    paths = requested_paths(aioclient_mock)
    assert "/v2/trip/41/hostings" in paths
    assert "/v2/trip/42/transportations" in paths
    assert not any(path.startswith(("/v2/trip/40/", "/v2/trip/50/")) for path in paths)


async def test_requests_use_the_oauth_access_token(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    assert aioclient_mock.mock_calls[0][3]["Authorization"] == "Bearer old-access"


async def test_polls_every_five_minutes_before_a_departure(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    assert setup_integration.runtime_data.update_interval == timedelta(minutes=5)


async def test_unauthorized_starts_reauth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    aioclient_mock.get(f"{API_URL}/v2/trips", status=401, json={"detail": "Invalid token."})
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1


async def test_server_error_retries_later(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    aioclient_mock.get(f"{API_URL}/v2/trips", status=503, text="down")
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_expired_token_is_refreshed_with_the_client_that_issued_it(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    aioclient_mock.post(
        TOKEN_URL,
        json={"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600},
    )
    mock_tripsy_api(aioclient_mock)
    entry = mock_config_entry(expires_at=time.time() - 60)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    refresh = aioclient_mock.mock_calls[0]
    assert str(refresh[1]) == TOKEN_URL
    assert refresh[2]["grant_type"] == "refresh_token"
    assert refresh[2]["client_id"] == CLIENT_ID
    assert refresh[2]["refresh_token"] == "old-refresh"
    assert entry.data["token"]["access_token"] == "new-access"
    assert entry.data["token"]["client_id"] == CLIENT_ID
    assert aioclient_mock.mock_calls[1][3]["Authorization"] == "Bearer new-access"


async def test_rejected_refresh_starts_reauth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    aioclient_mock.post(TOKEN_URL, status=400, json={"error": "invalid_grant"})
    entry = mock_config_entry(expires_at=time.time() - 60)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1


@pytest.mark.parametrize("status", [503, 429])
async def test_refresh_outage_retries_later(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
    status: int,
) -> None:
    aioclient_mock.post(TOKEN_URL, status=status, text="busy")
    entry = mock_config_entry(expires_at=time.time() - 60)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(setup_integration.entry_id)

    assert setup_integration.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN in hass.data  # the OAuth implementation stays registered for reuse


async def test_refresh_without_access_token_retries_later(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    aioclient_mock.post(TOKEN_URL, json={"expires_in": 3600})
    entry = mock_config_entry(expires_at=time.time() - 60)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.data["token"]["access_token"] == "old-access"


async def test_implementation_is_named_tripsy(hass: HomeAssistant) -> None:
    assert async_ensure_implementation(hass).name == "Tripsy"


async def test_rate_limit_waits_as_long_as_tripsy_asks(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
) -> None:
    coordinator = setup_integration.runtime_data
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{API_URL}/v2/trips", params={"page": "1"}, status=429, headers={"Retry-After": "7200"}
    )

    await coordinator.async_refresh()
    assert coordinator.last_update_success is False

    # Normal polling would retry within the hour; Tripsy asked for two.
    frozen_now.tick(timedelta(minutes=90))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1

    frozen_now.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 2


async def test_refresh_timeout_retries_later(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    # Home Assistant leaves a bare TimeoutError from the token request unmapped,
    # and aiotripsy passes token errors through unchanged.
    aioclient_mock.post(TOKEN_URL, exc=TimeoutError())
    entry = mock_config_entry(expires_at=time.time() - 60)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_trip_repeated_across_pages_is_synced_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    # The trip list shifted between page requests, so trip 41 came back twice.
    first_page = {**load_json("trips.json"), "next": f"{API_URL}/v2/trips?page=2"}
    boston = next(t for t in first_page["results"] if t["id"] == 41)
    aioclient_mock.get(f"{API_URL}/v2/trips", params={"page": "1"}, json=first_page)
    aioclient_mock.get(
        f"{API_URL}/v2/trips", params={"page": "2"}, json={"next": None, "results": [boston]}
    )
    mock_tripsy_api(aioclient_mock)
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert requested_paths(aioclient_mock).count("/v2/trip/41/hostings") == 1
    assert len(entry.runtime_data.data.hostings) == len(load_json("hostings_41.json")["results"])


async def test_one_failing_trip_keeps_its_previous_details(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = setup_integration.runtime_data
    before = coordinator.data
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{API_URL}/v2/trip/42/transportations", params={"page": "1"}, status=503, text="down"
    )
    mock_tripsy_api(aioclient_mock)

    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data.transportations == before.transportations
    assert coordinator.data.hostings == before.hostings
    assert "/v2/trip/41/hostings" in requested_paths(aioclient_mock)
    assert "keeping its previous details" in caplog.text


async def test_failing_trip_on_the_first_poll_retries_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    aioclient_mock.get(
        f"{API_URL}/v2/trip/42/transportations", params={"page": "1"}, status=503, text="down"
    )
    mock_tripsy_api(aioclient_mock)
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_sign_in_rejected_for_one_trip_starts_reauth(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{API_URL}/v2/trip/42/hostings", params={"page": "1"}, status=401, json={"detail": "no"}
    )
    mock_tripsy_api(aioclient_mock)

    await setup_integration.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert setup_integration.runtime_data.last_update_success is False
    assert len(reauth_flows(hass)) == 1


async def test_rate_limit_on_one_trip_fails_the_poll(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{API_URL}/v2/trip/42/activities",
        params={"page": "1"},
        status=429,
        headers={"Retry-After": "600"},
    )
    mock_tripsy_api(aioclient_mock)

    await setup_integration.runtime_data.async_refresh()

    assert setup_integration.runtime_data.last_update_success is False


async def test_polling_decisions_are_logged(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.tripsy")
    mock_tripsy_api(aioclient_mock)
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert "Fetched 4 trips and the details of 2" in caplog.text
    assert "Polling Tripsy every 0:05:00" in caplog.text
