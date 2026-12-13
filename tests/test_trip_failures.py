"""Tests for polls where some of a trip's details can't be fetched."""

from __future__ import annotations

import logging
from datetime import timedelta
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

from custom_components.tripsy.coordinator import KEEP_FAILED_DETAILS_FOR

from .common import API_URL, load_json, mock_config_entry, mock_tripsy_api

DOWN: dict[str, Any] = {"status": 503, "text": "down"}
THROTTLED: dict[str, Any] = {"status": 429, "headers": {"Retry-After": "600"}}
REJECTED: dict[str, Any] = {"status": 401, "json": {"detail": "Invalid token."}}
NOT_FOUND: dict[str, Any] = {"status": 404, "json": {"detail": "Not found."}}
FORBIDDEN: dict[str, Any] = {"status": 403, "json": {"detail": "No access."}}
UNREADABLE: dict[str, Any] = {"text": "not json"}
KINDS = ("transportations", "hostings", "activities")


def serve(aioclient_mock: AiohttpClientMocker, **overrides: dict[str, Any]) -> None:
    """Serve the fixture account, with some endpoints replaced.

    Keys are ``<kind>_<trip id>``, such as ``transportations_42``, or ``trips``.
    """
    aioclient_mock.clear_requests()
    if (trips := overrides.pop("trips", None)) is not None:
        aioclient_mock.get(f"{API_URL}/v2/trips", params={"page": "1"}, **trips)
    for key, response in overrides.items():
        kind, trip_id = key.rsplit("_", 1)
        aioclient_mock.get(f"{API_URL}/v2/trip/{trip_id}/{kind}", params={"page": "1"}, **response)
    mock_tripsy_api(aioclient_mock)


def ids(items: tuple[Any, ...]) -> list[int]:
    return sorted(item.id for item in items)


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


async def refresh(entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()


# --- which errors fail the poll -----------------------------------------------------


@pytest.mark.parametrize("fatal_kind", KINDS)
@pytest.mark.parametrize("fatal", [THROTTLED, REJECTED], ids=["rate limit", "sign-in rejected"])
async def test_sign_in_and_rate_limit_errors_fail_the_poll_wherever_they_occur(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    fatal: dict[str, Any],
    fatal_kind: str,
) -> None:
    # The other two requests are down; the error that matters must win from any slot.
    serve(aioclient_mock, **{f"{kind}_42": fatal if kind == fatal_kind else DOWN for kind in KINDS})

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


async def test_unexpected_errors_are_not_swallowed(
    hass: HomeAssistant, setup_integration: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = setup_integration.runtime_data

    async def broken(trip_id: int) -> list[object]:
        raise RuntimeError("bug")

    monkeypatch.setattr(coordinator.client, "async_get_activities", broken)

    await refresh(setup_integration)

    assert coordinator.last_update_success is False


# --- what replaces the details that failed -------------------------------------------


@pytest.mark.parametrize("failure", [DOWN, UNREADABLE], ids=["outage", "unusable reply"])
async def test_only_the_part_that_failed_shows_its_last_details_for_a_while(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    failure: dict[str, Any],
) -> None:
    coordinator = setup_integration.runtime_data
    before = coordinator.data
    legs = load_json("transportations_42.json")
    legs["results"] = [{**legs["results"][0], "departure_gate": "C7"}]
    serve(aioclient_mock, transportations_42={"json": legs}, activities_42=failure)

    await refresh(setup_integration)

    assert coordinator.last_update_success is True
    assert [leg.departure_gate for leg in coordinator.data.transportations] == ["C7"]
    assert coordinator.data.activities == before.activities

    frozen_now.tick(KEEP_FAILED_DETAILS_FOR - timedelta(minutes=1))
    await refresh(setup_integration)
    assert coordinator.data.activities == before.activities

    frozen_now.tick(timedelta(minutes=1))
    await refresh(setup_integration)
    assert coordinator.data.activities == ()
    assert warnings(caplog)[-1].endswith("leaving out the last ones fetched")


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


async def test_a_trip_kept_for_an_unfinished_leg_stays_synced_while_failing(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
) -> None:
    # Boston ended 31 May; its delayed flight home lands on 5 June.
    delayed = {
        "id": 551,
        "trip": 41,
        "departure_at": "2026-06-04T20:00:00Z",
        "arrival_at": "2026-06-05T12:00:00Z",
    }
    boston_legs = {"transportations_41": {"json": {"next": None, "results": [delayed]}}}
    coordinator = setup_integration.runtime_data
    serve(aioclient_mock, **boston_legs)
    await refresh(setup_integration)

    frozen_now.move_to("2026-06-04T16:00:00+00:00")  # 4 days after Boston ended
    serve(aioclient_mock, transportations_41=DOWN)
    await refresh(setup_integration)
    assert 551 in ids(coordinator.data.transportations)

    # Long enough that the kept leg is dropped; the trip must still be fetched.
    frozen_now.tick(KEEP_FAILED_DETAILS_FOR)
    await refresh(setup_integration)
    assert 551 not in ids(coordinator.data.transportations)
    frozen_now.tick(timedelta(minutes=5))
    await refresh(setup_integration)
    assert "/v2/trip/41/transportations" in [call[1].path for call in aioclient_mock.mock_calls]

    serve(aioclient_mock, **boston_legs)
    await refresh(setup_integration)
    assert 551 in ids(coordinator.data.transportations)


async def test_duplicates_are_shown_once_preferring_fresh_items(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    legs = load_json("transportations_42.json")
    moved = {**legs["results"][0], "trip": 41}
    serve(
        aioclient_mock,
        # Leg 501 moved to trip 41 and, mid-poll, was still listed twice there.
        transportations_41={"json": {"next": None, "results": [moved, moved]}},
        transportations_42=DOWN,
    )

    await refresh(setup_integration)

    data = setup_integration.runtime_data.data
    assert ids(data.transportations) == [501, 502]
    assert next(leg for leg in data.transportations if leg.id == 501).trip == 41


# --- telling the user -----------------------------------------------------------------


async def test_each_failing_part_is_reported_once_and_its_recovery_logged(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.tripsy")
    serve(aioclient_mock, activities_42=DOWN, hostings_41=NOT_FOUND)

    await refresh(setup_integration)
    await refresh(setup_integration)

    assert sorted(warnings(caplog)) == [
        "Could not update the activities of trip 42 from Tripsy "
        "(TripsyConnectionError, HTTP 503); showing the last ones fetched",
        "Could not update the hostings of trip 41 from Tripsy "
        "(TripsyNotFoundError, HTTP 404); leaving out the last ones fetched",
    ]

    serve(aioclient_mock, activities_42=NOT_FOUND)
    await refresh(setup_integration)

    assert "The hostings of trip 41 update from Tripsy again" in caplog.text
    assert warnings(caplog)[-1].startswith(
        "Could not update the activities of trip 42 from Tripsy (TripsyNotFoundError, HTTP 404)"
    )


async def test_warning_says_when_there_is_nothing_earlier_to_show(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(aioclient_mock, activities_42=NOT_FOUND)
    entry = mock_config_entry()
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert warnings(caplog)[-1].endswith("there are none from before to show")


async def test_logs_never_include_tripsy_data(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A parse error quotes the value it couldn't read, which can be a person.
    caplog.set_level(logging.DEBUG)
    person = {"id": {"name": "Jane Doe", "email": "jane@example.com"}}
    serve(aioclient_mock, activities_42={"json": {"next": None, "results": [person]}})
    await refresh(setup_integration)
    await refresh(setup_integration)

    serve(aioclient_mock, trips={"json": {"next": None, "results": [person]}})
    await refresh(setup_integration)

    assert setup_integration.runtime_data.last_update_success is False
    assert len(warnings(caplog)) == 2
    # The field that failed is named, so schema changes can be diagnosed.
    assert (
        "activities of trip 42 from Tripsy (TripsyResponseError, field Activity.id)" in caplog.text
    )
    assert "Could not update from Tripsy (TripsyResponseError, field Trip.id)" in caplog.text
    assert "jane@example.com" not in caplog.text


@pytest.mark.parametrize("status", [401, 429])
async def test_sign_in_and_rate_limit_errors_are_logged_without_the_reply(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    serve(aioclient_mock, trips={"status": status, "json": {"detail": "SENTINEL-reply"}})

    await refresh(setup_integration)
    await hass.async_block_till_done()

    assert setup_integration.runtime_data.last_update_success is False
    assert "SENTINEL-reply" not in caplog.text


async def test_diagnostics_say_what_is_failing_without_details(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_client: ClientSessionGenerator,
) -> None:
    serve(aioclient_mock, activities_42=DOWN)
    await refresh(setup_integration)

    result = await get_diagnostics_for_config_entry(hass, hass_client, setup_integration)

    assert result["failing_trips"] == {
        "42": {
            "activities": {
                "since": "2026-05-31T16:00:00+00:00",
                "error": "TripsyConnectionError, HTTP 503",
                "outcome": "SHOWING",
            }
        }
    }


# --- forgetting failures ----------------------------------------------------------------


async def test_failures_are_forgotten_when_the_trip_leaves_the_window(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
) -> None:
    coordinator = setup_integration.runtime_data
    serve(aioclient_mock, activities_41=DOWN)
    await refresh(setup_integration)
    assert set(coordinator.failures) == {(41, "activities")}

    frozen_now.move_to("2026-06-04T16:00:00+00:00")  # Boston ended 4 days ago
    await refresh(setup_integration)

    assert coordinator.failures == {}


async def test_a_failed_poll_forgets_nothing(
    hass: HomeAssistant, setup_integration: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    coordinator = setup_integration.runtime_data
    serve(aioclient_mock, activities_42=DOWN)
    await refresh(setup_integration)

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API_URL}/v2/trips", params={"page": "1"}, **DOWN)
    await refresh(setup_integration)

    assert coordinator.last_update_success is False
    assert set(coordinator.failures) == {(42, "activities")}


async def test_lost_access_leaves_details_out_at_once(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A collaborator's access to a shared trip was revoked: stop showing its details.
    serve(aioclient_mock, activities_42=FORBIDDEN)

    await refresh(setup_integration)

    assert setup_integration.runtime_data.data.activities == ()
    assert warnings(caplog)[-1].endswith("leaving out the last ones fetched")


async def test_poll_interval_counts_a_remembered_leg_in_the_air(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
) -> None:
    # Only Boston: it ended 31 May, and its delayed flight home is in the air on
    # 4 June while its legs have failed for longer than they are shown.
    boston = next(t for t in load_json("trips.json")["results"] if t["id"] == 41)
    only_boston = {"json": {"next": None, "results": [boston]}}
    delayed = {
        "id": 551,
        "trip": 41,
        "departure_at": "2026-06-04T20:00:00Z",
        "arrival_at": "2026-06-05T12:00:00Z",
    }
    coordinator = setup_integration.runtime_data
    serve(
        aioclient_mock,
        trips=only_boston,
        transportations_41={"json": {"next": None, "results": [delayed]}},
    )
    await refresh(setup_integration)

    frozen_now.move_to("2026-06-04T16:00:00+00:00")
    serve(aioclient_mock, trips=only_boston, transportations_41=DOWN)
    await refresh(setup_integration)
    frozen_now.move_to("2026-06-04T22:00:00+00:00")
    await refresh(setup_integration)

    assert coordinator.data.transportations == ()
    assert coordinator.update_interval == timedelta(minutes=5)


async def test_an_aborted_poll_does_not_repeat_its_log_lines(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.tripsy")
    # Trip 41 fails first; then trip 42 is rate limited, which aborts the poll.
    serve(aioclient_mock, hostings_41=DOWN, activities_42=THROTTLED)
    await refresh(setup_integration)
    assert not any(w.startswith("Could not update the") for w in warnings(caplog))

    serve(aioclient_mock, hostings_41=DOWN)
    await refresh(setup_integration)
    serve(aioclient_mock, hostings_41=DOWN)
    await refresh(setup_integration)

    part_warnings = [w for w in warnings(caplog) if w.startswith("Could not update the")]
    assert len(part_warnings) == 1


async def test_lost_access_stays_left_out_through_a_later_outage(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = setup_integration.runtime_data
    serve(aioclient_mock, activities_42=FORBIDDEN)
    await refresh(setup_integration)

    frozen_now.tick(timedelta(minutes=30))
    serve(aioclient_mock, activities_42=DOWN)
    await refresh(setup_integration)

    assert coordinator.data.activities == ()
    assert warnings(caplog)[-1].endswith(
        "(TripsyConnectionError, HTTP 503); leaving out the last ones fetched"
    )


async def test_lost_access_does_not_drive_fast_polling(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    frozen_now: FrozenDateTimeFactory,
) -> None:
    # Boston's flight home is in the air, but access to its legs was revoked.
    boston = next(t for t in load_json("trips.json")["results"] if t["id"] == 41)
    only_boston = {"json": {"next": None, "results": [boston]}}
    delayed = {
        "id": 551,
        "trip": 41,
        "departure_at": "2026-06-04T20:00:00Z",
        "arrival_at": "2026-06-05T12:00:00Z",
    }
    coordinator = setup_integration.runtime_data
    serve(
        aioclient_mock,
        trips=only_boston,
        transportations_41={"json": {"next": None, "results": [delayed]}},
    )
    await refresh(setup_integration)

    frozen_now.move_to("2026-06-04T22:00:00+00:00")
    serve(aioclient_mock, trips=only_boston, transportations_41=FORBIDDEN)
    await refresh(setup_integration)
    frozen_now.tick(timedelta(hours=1))
    serve(aioclient_mock, trips=only_boston, transportations_41=FORBIDDEN)
    await refresh(setup_integration)

    # Still fetched, to notice access coming back, but only at the slowest rate.
    assert coordinator.data.transportations == ()
    assert "/v2/trip/41/transportations" in [call[1].path for call in aioclient_mock.mock_calls]
    assert coordinator.update_interval == timedelta(hours=1)
