"""Tests for the Tripsy calendar."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant

pytestmark = pytest.mark.usefixtures("setup_integration")

ENTITY_ID = "calendar.tripsy_itinerary"


async def get_events(hass: HomeAssistant, start: str, end: str) -> dict[str, dict[str, Any]]:
    """Return events in [start, end) keyed by summary."""
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": ENTITY_ID, "start_date_time": start, "end_date_time": end},
        blocking=True,
        return_response=True,
    )
    assert response is not None
    events: list[dict[str, Any]] = response[ENTITY_ID]["events"]  # type: ignore[call-overload,index,assignment]
    return {event["summary"]: event for event in events}


async def test_state_is_on_during_a_trip(hass: HomeAssistant) -> None:
    state = hass.states.get(ENTITY_ID)

    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["message"] == "Boston"


async def test_calendar_is_named_itinerary(hass: HomeAssistant) -> None:
    state = hass.states.get(ENTITY_ID)

    assert state is not None
    assert state.attributes["friendly_name"] == "Tripsy Itinerary"


async def test_trips_are_all_day_events_including_their_last_day(hass: HomeAssistant) -> None:
    events = await get_events(hass, "2026-06-01T00:00:00-04:00", "2026-06-02T00:00:00-04:00")

    assert events["Italy"]["start"] == "2026-06-01"
    assert events["Italy"]["end"] == "2026-06-16"


async def test_flight_is_a_timed_event_with_route(hass: HomeAssistant) -> None:
    events = await get_events(hass, "2026-05-31T00:00:00-04:00", "2026-06-01T00:00:00-04:00")

    flight = events["AZ609: JFK → FCO"]
    assert flight["start"] == "2026-05-31T18:30:00-04:00"
    assert flight["end"] == "2026-06-01T06:30:00-04:00"
    assert flight["location"] == "JFK"
    assert flight["description"] == "Italy"


async def test_stays_and_activities_are_events(hass: HomeAssistant) -> None:
    events = await get_events(hass, "2026-05-30T00:00:00-04:00", "2026-06-10T00:00:00-04:00")

    assert events["Harbor Hotel"]["end"] == "2026-05-31T16:00:00-04:00"
    assert events["Harbor Hotel"]["location"] == "1 Harbor St, Boston"
    assert events["Colosseum Tour"]["start"] == "2026-06-03T05:00:00-04:00"


async def test_all_day_activity_uses_its_own_local_date(hass: HomeAssistant) -> None:
    # Starts 22:00Z on 4 June, which is already 5 June in Rome.
    events = await get_events(hass, "2026-06-04T00:00:00-04:00", "2026-06-07T00:00:00-04:00")

    assert events["Vatican Museums"]["start"] == "2026-06-05"
    assert events["Vatican Museums"]["end"] == "2026-06-06"


async def test_older_trips_appear_without_their_details(hass: HomeAssistant) -> None:
    events = await get_events(hass, "2026-01-01T00:00:00-05:00", "2026-01-31T00:00:00-05:00")

    assert list(events) == ["Ski week"]


async def test_range_filter_excludes_events_outside_it(hass: HomeAssistant) -> None:
    events = await get_events(hass, "2026-06-03T00:00:00-04:00", "2026-06-03T04:00:00-04:00")

    assert set(events) == {"Italy"}


async def test_undated_trips_are_never_shown(hass: HomeAssistant) -> None:
    events = await get_events(hass, "2026-01-01T00:00:00-05:00", "2026-12-31T00:00:00-05:00")

    assert "Someday" not in events
