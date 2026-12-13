"""Tests for polls where some of a trip's details can't be fetched."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from .common import API_URL, load_json, mock_config_entry, mock_tripsy_api

DOWN: dict[str, Any] = {"status": 503, "text": "down"}
THROTTLED: dict[str, Any] = {"status": 429, "headers": {"Retry-After": "600"}}
REJECTED: dict[str, Any] = {"status": 401, "json": {"detail": "Invalid token."}}
NOT_FOUND: dict[str, Any] = {"status": 404, "json": {"detail": "Not found."}}


def serve(aioclient_mock: AiohttpClientMocker, **overrides: dict[str, Any]) -> None:
    """Serve the fixture account, with some endpoints replaced.

    Keys are ``<kind>_<trip id>``, such as ``transportations_42``.
    """
    aioclient_mock.clear_requests()
    for key, response in overrides.items():
        kind, trip_id = key.rsplit("_", 1)
        aioclient_mock.get(f"{API_URL}/v2/trip/{trip_id}/{kind}", params={"page": "1"}, **response)
    mock_tripsy_api(aioclient_mock)


def ids(items: tuple[Any, ...]) -> list[int]:
    return sorted(item.id for item in items)


async def refresh(entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()


# --- which errors fail the poll -----------------------------------------------------


@pytest.mark.parametrize("fatal", [THROTTLED, REJECTED], ids=["rate limit", "sign-in rejected"])
async def test_sign_in_and_rate_limit_errors_fail_the_poll_even_beside_an_outage(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    fatal: dict[str, Any],
) -> None:
    # The outage answers first; the error that matters must still win.
    serve(aioclient_mock, transportations_42=DOWN, activities_42=fatal)

    await refresh(setup_integration)

    assert setup_integration.runtime_data.last_update_success is False


async def test_sign_in_rejected_for_one_trip_starts_reauth(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    serve(aioclient_mock, transportations_42=DOWN, hostings_42=REJECTED)

    await refresh(setup_integration)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_outage_on_the_first_poll_retries_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    serve(aioclient_mock, transportations_42=DOWN)
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


# --- what replaces the details that failed -------------------------------------------


async def test_only_the_part_that_failed_keeps_its_earlier_details(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    coordinator = setup_integration.runtime_data
    before = coordinator.data
    legs = load_json("transportations_42.json")
    legs["results"] = [{**legs["results"][0], "departure_gate": "C7"}]
    serve(aioclient_mock, transportations_42={"json": legs}, activities_42=DOWN)

    await refresh(setup_integration)

    assert coordinator.last_update_success is True
    assert [leg.departure_gate for leg in coordinator.data.transportations] == ["C7"]
    assert coordinator.data.activities == before.activities


async def test_unusable_details_are_left_out_rather_than_kept_forever(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    serve(aioclient_mock, activities_42=NOT_FOUND)

    await refresh(setup_integration)

    assert setup_integration.runtime_data.last_update_success is True
    assert setup_integration.runtime_data.data.activities == ()


async def test_unusable_details_on_the_first_poll_do_not_block_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, frozen_now: FrozenDateTimeFactory
) -> None:
    serve(aioclient_mock, activities_42={"text": "not json"})
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.data.activities == ()
    assert ids(entry.runtime_data.data.transportations) == [501, 502]


async def test_a_leg_moved_to_another_trip_is_not_shown_twice(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    legs = load_json("transportations_42.json")
    moved = {**legs["results"][0], "trip": 41}
    serve(
        aioclient_mock,
        transportations_41={"json": {"next": None, "results": [moved]}},
        transportations_42=DOWN,
    )

    await refresh(setup_integration)

    data = setup_integration.runtime_data.data
    assert ids(data.transportations) == [501, 502]
    assert next(leg for leg in data.transportations if leg.id == 501).trip == 41


# --- telling the user -----------------------------------------------------------------


async def test_failing_trip_is_reported_once_and_its_recovery_logged(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.tripsy")
    serve(aioclient_mock, activities_42=DOWN)

    await refresh(setup_integration)
    await refresh(setup_integration)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "trip 42" in warnings[0].getMessage()
    assert "keeping the details from an earlier poll" in warnings[0].getMessage()

    serve(aioclient_mock)
    await refresh(setup_integration)

    assert "Trip 42 updates from Tripsy again" in caplog.text


async def test_warning_says_when_nothing_could_be_kept(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(aioclient_mock, hostings_42=NOT_FOUND)

    await refresh(setup_integration)

    assert "leaving out the details that failed" in caplog.text


async def test_diagnostics_list_failing_trips(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_client: ClientSessionGenerator,
) -> None:
    serve(aioclient_mock, activities_42=DOWN)
    await refresh(setup_integration)

    result = await get_diagnostics_for_config_entry(hass, hass_client, setup_integration)

    assert result["failing_trips"] == {"42": "2026-05-31T16:00:00+00:00"}


async def test_unexpected_errors_are_not_swallowed(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = setup_integration.runtime_data

    async def broken(trip_id: int) -> list[object]:
        raise RuntimeError("bug")

    monkeypatch.setattr(coordinator.client, "async_get_activities", broken)

    await refresh(setup_integration)

    assert coordinator.last_update_success is False
