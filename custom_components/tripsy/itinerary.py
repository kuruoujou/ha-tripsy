"""Pure itinerary logic: which trip, leg or stay matters right now.

Everything here takes ``now`` as an aware datetime in Home Assistant's time zone,
so calendar-day questions ("is the trip today?") follow the user's local day.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from aiotripsy import Activity, Hosting, Transportation, Trip

SYNC_DAYS_BEHIND = 1
SYNC_DAYS_AHEAD = 60

FAST_POLL = timedelta(minutes=5)
NORMAL_POLL = timedelta(minutes=30)
SLOW_POLL = timedelta(hours=1)
FAST_POLL_WINDOW = timedelta(hours=24)


@dataclass(frozen=True, kw_only=True)
class TripsyData:
    """One snapshot of the account, as fetched by the coordinator."""

    trips: dict[int, Trip]
    transportations: list[Transportation]
    hostings: list[Hosting]
    activities: list[Activity]


def _dated(trips: Iterable[Trip]) -> list[tuple[Trip, date, date]]:
    return [(t, *t.dates) for t in trips if not t.hidden and t.dates is not None]


def current_trip(data: TripsyData, now: datetime) -> Trip | None:
    """Return the trip whose dates include today, preferring the earliest start."""
    today = now.date()
    ongoing = [(start, t) for t, start, end in _dated(data.trips.values()) if start <= today <= end]
    return min(ongoing, key=lambda pair: (pair[0], pair[1].id), default=(None, None))[1]


def next_trip(data: TripsyData, now: datetime) -> Trip | None:
    """Return the earliest trip that starts after today."""
    today = now.date()
    upcoming = [(start, t) for t, start, _ in _dated(data.trips.values()) if start > today]
    return min(upcoming, key=lambda pair: (pair[0], pair[1].id), default=(None, None))[1]


def trips_to_sync(trips: Iterable[Trip], now: datetime) -> list[Trip]:
    """Return trips worth fetching legs, stays and activities for.

    That is any visible, dated trip that ended no earlier than yesterday and
    starts within the next ``SYNC_DAYS_AHEAD`` days.
    """
    today = now.date()
    earliest_end = today - timedelta(days=SYNC_DAYS_BEHIND)
    latest_start = today + timedelta(days=SYNC_DAYS_AHEAD)
    return [t for t, start, end in _dated(trips) if end >= earliest_end and start <= latest_start]


def _visible_legs(data: TripsyData) -> list[Transportation]:
    return [leg for leg in data.transportations if not leg.hidden]


def next_departure(data: TripsyData, now: datetime) -> Transportation | None:
    """Return the leg with the earliest departure still in the future."""
    upcoming = [
        leg
        for leg in _visible_legs(data)
        if leg.departure_at is not None and leg.departure_at > now
    ]
    return min(upcoming, key=lambda leg: (leg.departure_at, leg.id), default=None)


def next_arrival(data: TripsyData, now: datetime) -> Transportation | None:
    """Return the leg with the earliest arrival still in the future, including one under way."""
    upcoming = [
        leg for leg in _visible_legs(data) if leg.arrival_at is not None and leg.arrival_at > now
    ]
    return min(upcoming, key=lambda leg: (leg.arrival_at, leg.id), default=None)


def departure_today(data: TripsyData, now: datetime) -> bool:
    """Return True if any leg departs on today's local calendar day."""
    return any(
        leg.departure_at.astimezone(now.tzinfo).date() == now.date()
        for leg in _visible_legs(data)
        if leg.departure_at is not None
    )


def current_stay(data: TripsyData, now: datetime) -> Hosting | None:
    """Return the stay between check-in and check-out right now."""
    ongoing = [
        stay
        for stay in data.hostings
        if not stay.hidden
        and stay.starts_at is not None
        and stay.ends_at is not None
        and stay.starts_at <= now < stay.ends_at
    ]
    return min(ongoing, key=lambda stay: (stay.starts_at, stay.id), default=None)


def next_poll_interval(data: TripsyData, now: datetime) -> timedelta:
    """Poll faster around departures and slower when nothing is coming up."""
    for leg in _visible_legs(data):
        if leg.departure_at is None:
            continue
        departs_soon = now <= leg.departure_at <= now + FAST_POLL_WINDOW
        in_transit = leg.arrival_at is not None and leg.departure_at <= now < leg.arrival_at
        if departs_soon or in_transit:
            return FAST_POLL
    if not trips_to_sync(data.trips.values(), now):
        return SLOW_POLL
    return NORMAL_POLL
