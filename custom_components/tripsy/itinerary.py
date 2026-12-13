"""Pure itinerary logic: which trip, leg or stay matters right now.

Everything here takes ``now`` as an aware datetime in Home Assistant's time zone,
so calendar-day questions ("is the trip today?") follow the user's local day.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

from aiotripsy import Activity, Hosting, Transportation, Trip

# Two days, because a flight home can land two local days after the trip's last day.
SYNC_DAYS_BEHIND = 2
SYNC_DAYS_AHEAD = 60
# How long past its last day a trip stays synced while a leg or stay is unfinished,
# such as a delayed flight home. The limit stops a typo, like an arrival in 2062,
# from keeping a past trip synced forever.
UNFINISHED_DAYS_BEHIND = 7
# A leg that departed longer ago than this no longer counts as in transit for fast
# polling, so a long voyage or a typo doesn't poll every five minutes for days.
MAX_TRANSIT = timedelta(days=2)

FAST_POLL = timedelta(minutes=5)
NORMAL_POLL = timedelta(minutes=30)
SLOW_POLL = timedelta(hours=1)
FAST_POLL_WINDOW = timedelta(hours=24)


# The kinds of detail fetched per trip, named after the TripsyData fields.
type Kind = Literal["transportations", "hostings", "activities"]
KINDS: tuple[Kind, ...] = ("transportations", "hostings", "activities")


@dataclass(frozen=True, kw_only=True)
class TripsyData:
    """One snapshot of the account, as fetched by the coordinator."""

    trips: dict[int, Trip]
    transportations: tuple[Transportation, ...]
    hostings: tuple[Hosting, ...]
    activities: tuple[Activity, ...]

    def trip(self, trip_id: int | None) -> Trip | None:
        """Return the trip with ``trip_id``, if it is known."""
        return self.trips.get(trip_id) if trip_id is not None else None

    def trip_name(self, trip_id: int | None) -> str | None:
        """Return the name of the trip with ``trip_id``, if it is known."""
        trip = self.trip(trip_id)
        return trip.name if trip else None

    def of_trip(self, kind: Kind, trip_id: int) -> tuple[Any, ...]:
        """Return the ``kind`` items, such as ``"hostings"``, of one trip."""
        items: tuple[Any, ...] = getattr(self, kind)
        return tuple(item for item in items if item.trip == trip_id)

    def unfinished_trip_ids(self, now: datetime) -> set[int]:
        """Return trips with a visible leg or stay that has not ended by ``now``."""
        return unfinished_trip_ids(self.transportations, self.hostings, now)


def unfinished_trip_ids(
    legs: Iterable[Transportation], stays: Iterable[Hosting], now: datetime
) -> set[int]:
    """Return trips with a visible leg or stay that has not ended by ``now``."""
    leg_trips = (
        leg.trip
        for leg in legs
        if not leg.hidden and _ends_after(leg.arrival_at or leg.departure_at, now)
    )
    stay_trips = (stay.trip for stay in stays if not stay.hidden and _ends_after(stay.ends_at, now))
    return {trip_id for trip_id in (*leg_trips, *stay_trips) if trip_id is not None}


def _ends_after(end: datetime | None, now: datetime) -> bool:
    return end is not None and end > now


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


def trips_to_sync(
    trips: Iterable[Trip], now: datetime, unfinished: Collection[int] = frozenset()
) -> list[Trip]:
    """Return trips worth fetching legs, stays and activities for.

    That is any visible, dated trip that ended at most ``SYNC_DAYS_BEHIND`` days
    ago and starts within the next ``SYNC_DAYS_AHEAD`` days. A trip in
    ``unfinished``, one with a leg or stay not yet over such as a delayed flight
    home, also stays in for up to ``UNFINISHED_DAYS_BEHIND`` days past its end.

    The coordinator works out ``unfinished`` from what it fetched before. Nothing
    has been fetched on the first poll after a restart, so a trip that ended more
    than ``SYNC_DAYS_BEHIND`` days ago drops out then even if a leg is under way.
    """
    today = now.date()
    earliest_end = today - timedelta(days=SYNC_DAYS_BEHIND)
    earliest_unfinished_end = today - timedelta(days=UNFINISHED_DAYS_BEHIND)
    latest_start = today + timedelta(days=SYNC_DAYS_AHEAD)
    return [
        t
        for t, start, end in _dated(trips)
        if start <= latest_start
        and (end >= earliest_end or (t.id in unfinished and end >= earliest_unfinished_end))
    ]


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


def next_poll_interval(
    data: TripsyData, now: datetime, remembered: Iterable[object] = ()
) -> timedelta:
    """Poll faster around departures and slower when nothing is coming up.

    ``remembered`` holds legs and stays that are no longer shown, such as those
    of a part of a trip that keeps failing to update. They count as they do when
    choosing the trips to sync, so the next poll comes as soon as it should.
    """
    legs, stays = known_legs_and_stays(data, remembered)
    for leg in legs:
        if leg.hidden or leg.departure_at is None:
            continue
        departs_soon = now <= leg.departure_at <= now + FAST_POLL_WINDOW
        in_transit = (
            leg.arrival_at is not None
            and now - MAX_TRANSIT <= leg.departure_at <= now < leg.arrival_at
        )
        if departs_soon or in_transit:
            return FAST_POLL
    if not trips_to_sync(data.trips.values(), now, unfinished_trip_ids(legs, stays, now)):
        return SLOW_POLL
    return NORMAL_POLL


def known_legs_and_stays(
    data: TripsyData | None, remembered: Iterable[object] = ()
) -> tuple[list[Transportation], list[Hosting]]:
    """Return the legs and stays in ``data`` together with those in ``remembered``."""
    items = [*remembered]
    legs = [
        *(data.transportations if data else ()),
        *(i for i in items if isinstance(i, Transportation)),
    ]
    stays = [*(data.hostings if data else ()), *(i for i in items if isinstance(i, Hosting))]
    return legs, stays
