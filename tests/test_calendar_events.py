"""Edge cases for turning Tripsy items into calendar events."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from aiotripsy import Activity, Hosting, Transportation, Trip
from homeassistant.components.calendar import CalendarEvent
from homeassistant.core import HomeAssistant

from custom_components.tripsy.calendar import build_events
from custom_components.tripsy.itinerary import TripsyData

DEPARTS = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def utc(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("UTC")


def events_for(
    *,
    trips: list[Trip] | None = None,
    legs: list[Transportation] | None = None,
    stays: list[Hosting] | None = None,
    activities: list[Activity] | None = None,
) -> list[CalendarEvent]:
    data = TripsyData(
        trips={t.id: t for t in trips or []},
        transportations=tuple(legs or ()),
        hostings=tuple(stays or ()),
        activities=tuple(activities or ()),
    )
    return build_events(data)


def test_leg_without_arrival_is_a_zero_length_event() -> None:
    (event,) = events_for(legs=[Transportation(id=1, name="Car rental", departure_at=DEPARTS)])

    assert event.start == event.end == DEPARTS
    assert event.summary == "Car rental"


def test_leg_label_falls_back_to_type_then_generic() -> None:
    events = events_for(
        legs=[
            Transportation(id=1, transportation_type="bus", departure_at=DEPARTS),
            Transportation(id=2, departure_at=DEPARTS),
        ]
    )

    assert [e.summary for e in events] == ["bus", "Transport"]


def test_arrival_before_departure_does_not_produce_an_invalid_event() -> None:
    (event,) = events_for(
        legs=[
            Transportation(id=1, departure_at=DEPARTS, arrival_at=datetime(2026, 6, 1, tzinfo=UTC))
        ]
    )

    assert event.end == event.start


def test_hidden_and_undated_items_are_skipped() -> None:
    events = events_for(
        trips=[
            Trip(
                id=1,
                name="Hidden",
                starts_at=date(2026, 6, 1),
                ends_at=date(2026, 6, 2),
                hidden=True,
            )
        ],
        legs=[Transportation(id=1, hidden=True, departure_at=DEPARTS), Transportation(id=2)],
        stays=[Hosting(id=1, name="No dates")],
        activities=[Activity(id=1, name="No time")],
    )

    assert events == []


def test_unnamed_stay_and_all_day_activity_without_end() -> None:
    events = events_for(
        stays=[Hosting(id=1, starts_at=DEPARTS)],
        activities=[Activity(id=1, all_day=True, starts_at=DEPARTS)],
    )

    by_summary = {e.summary: e for e in events}
    assert by_summary["Stay"].end == DEPARTS
    assert by_summary["Activity"].start == date(2026, 6, 1)
    assert by_summary["Activity"].end == date(2026, 6, 2)


def test_all_day_activity_without_a_time_zone_uses_the_trip_time_zone() -> None:
    # 22:00 UTC on 1 June is already 2 June in Rome.
    rome = Trip(id=1, name="Italy", timezone="Europe/Rome")
    late = datetime(2026, 6, 1, 22, 0, tzinfo=UTC)
    events = events_for(
        trips=[rome],
        activities=[
            Activity(id=1, trip=1, name="Trip zone", all_day=True, starts_at=late),
            Activity(id=2, trip=1, name="Own zone", all_day=True, starts_at=late, timezone="UTC"),
            Activity(id=3, name="No trip", all_day=True, starts_at=late),
            # Tripsy sends "" for a value that isn't set.
            Activity(id=4, trip=1, name="Blank zone", all_day=True, starts_at=late, timezone=""),
        ],
    )

    by_summary = {e.summary: e for e in events}
    assert by_summary["Trip zone"].start == date(2026, 6, 2)
    assert by_summary["Own zone"].start == date(2026, 6, 1)
    assert by_summary["No trip"].start == date(2026, 6, 1)
    assert by_summary["Blank zone"].start == date(2026, 6, 2)
