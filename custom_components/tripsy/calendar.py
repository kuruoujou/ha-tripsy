"""A calendar of trips, legs, stays and activities."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from aiotripsy import Activity, Hosting, Transportation, Trip
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import TripsyConfigEntry, TripsyCoordinator
from .entity import TripsyEntity
from .itinerary import TripsyData

PARALLEL_UPDATES = 0


def _trip_event(trip: Trip) -> CalendarEvent | None:
    if trip.hidden or (dates := trip.dates) is None:
        return None
    start, end = dates
    return CalendarEvent(
        start=start,
        end=max(end, start) + timedelta(days=1),
        summary=trip.name,
        description=trip.description or None,
        uid=f"trip-{trip.id}",
    )


def _leg_summary(leg: Transportation) -> str:
    label = leg.transport_number or leg.name or leg.transportation_type or "Transport"
    if leg.departure_description and leg.arrival_description:
        return f"{label}: {leg.departure_description} → {leg.arrival_description}"
    return label


def _timed_end(start: datetime, end: datetime | None) -> datetime:
    return dt_util.as_local(end if end is not None and end >= start else start)


def _leg_event(leg: Transportation, trip_name: str | None) -> CalendarEvent | None:
    if leg.hidden or leg.departure_at is None:
        return None
    return CalendarEvent(
        start=dt_util.as_local(leg.departure_at),
        end=_timed_end(leg.departure_at, leg.arrival_at),
        summary=_leg_summary(leg),
        location=leg.departure_description or leg.departure_address,
        description=trip_name,
        uid=f"transportation-{leg.id}",
    )


def _stay_event(stay: Hosting, trip_name: str | None) -> CalendarEvent | None:
    if stay.hidden or stay.starts_at is None:
        return None
    return CalendarEvent(
        start=dt_util.as_local(stay.starts_at),
        end=_timed_end(stay.starts_at, stay.ends_at),
        summary=stay.name or "Stay",
        location=stay.address,
        description=trip_name,
        uid=f"hosting-{stay.id}",
    )


def _activity_event(activity: Activity, trip: Trip | None) -> CalendarEvent | None:
    # Tripsy sends "" for a value that isn't set.
    if activity.all_day and not activity.timezone and trip is not None and trip.timezone:
        # Date it where the trip is, not in UTC.
        activity = replace(activity, timezone=trip.timezone)
    if activity.hidden or activity.starts_at is None or activity.starts_local is None:
        return None
    start: date | datetime
    end: date | datetime
    if activity.all_day:
        start = activity.starts_local.date()
        last = activity.ends_local.date() if activity.ends_local else start
        end = max(last, start) + timedelta(days=1)
    else:
        start = dt_util.as_local(activity.starts_at)
        end = _timed_end(activity.starts_at, activity.ends_at)
    return CalendarEvent(
        start=start,
        end=end,
        summary=activity.name or "Activity",
        location=activity.address,
        description=trip.name if trip else None,
        uid=f"activity-{activity.id}",
    )


def build_events(data: TripsyData) -> list[CalendarEvent]:
    """Return every event, sorted by start.

    All dated trips appear; legs, stays and activities only for trips the
    coordinator synced (recent, current and upcoming ones).
    """
    candidates = [
        *(_trip_event(trip) for trip in data.trips.values()),
        *(_leg_event(leg, data.trip_name(leg.trip)) for leg in data.transportations),
        *(_stay_event(stay, data.trip_name(stay.trip)) for stay in data.hostings),
        *(_activity_event(item, data.trip(item.trip)) for item in data.activities),
    ]
    events = [event for event in candidates if event is not None]
    return sorted(events, key=lambda event: (event.start_datetime_local, event.uid or ""))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TripsyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the calendar."""
    async_add_entities([TripsyCalendar(entry.runtime_data)])


class TripsyCalendar(TripsyEntity, CalendarEntity):
    """The account's itinerary as a calendar."""

    _attr_translation_key = "itinerary"

    def __init__(self, coordinator: TripsyCoordinator) -> None:
        """Create the calendar."""
        super().__init__(coordinator, "calendar")

    @property
    def event(self) -> CalendarEvent | None:
        """Return the event in progress, or else the next one."""
        now = dt_util.now()
        return next(
            (e for e in build_events(self.coordinator.data) if e.end_datetime_local > now),
            None,
        )

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return events overlapping the range."""
        return [
            event
            for event in build_events(self.coordinator.data)
            if event.start_datetime_local < end_date and event.end_datetime_local > start_date
        ]
