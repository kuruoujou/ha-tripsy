"""Pure itinerary logic: which trip, leg or stay matters right now.

Everything here takes ``now`` as an aware datetime in Home Assistant's time zone,
so calendar-day questions ("is the trip today?") follow the user's local day.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, tzinfo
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
# How many local days outside a trip's dates a leg can still start or end it, such
# as a red-eye home landing the day after the last day. Legs further out, such as
# one with a typo in the year, don't stretch the time traveling.
EDGE_LEG_DAYS = 2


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
    # The Tripsy user the entry signed in as, to tell their legs from a companion's.
    account_id: int | None = None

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


def unfinished_trip_ids(
    legs: Iterable[Transportation], stays: Iterable[Hosting], now: datetime
) -> set[int]:
    """Return trips with a visible leg or stay that has not ended by ``now``."""
    leg_trips = (
        leg.trip
        for leg in _visible_legs(legs)
        if _ends_after(leg.arrival_at or leg.departure_at, now)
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


def _visible_legs(legs: Iterable[Transportation]) -> list[Transportation]:
    return [leg for leg in legs if not leg.hidden]


def next_departure(data: TripsyData, now: datetime) -> Transportation | None:
    """Return the leg with the earliest departure still in the future."""
    upcoming = [
        leg
        for leg in _visible_legs(data.transportations)
        if leg.departure_at is not None and leg.departure_at > now
    ]
    return min(upcoming, key=lambda leg: (leg.departure_at, leg.id), default=None)


def next_arrival(data: TripsyData, now: datetime) -> Transportation | None:
    """Return the leg with the earliest arrival still in the future, including one under way."""
    upcoming = [
        leg
        for leg in _visible_legs(data.transportations)
        if leg.arrival_at is not None and leg.arrival_at > now
    ]
    return min(upcoming, key=lambda leg: (leg.arrival_at, leg.id), default=None)


def departure_today(data: TripsyData, now: datetime) -> bool:
    """Return True if any leg departs on today's local calendar day."""
    return any(
        leg.departure_at.astimezone(now.tzinfo).date() == now.date()
        for leg in _visible_legs(data.transportations)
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
    data: TripsyData, now: datetime, *, remembered: Iterable[object]
) -> timedelta:
    """Poll faster around departures and slower when nothing is coming up.

    ``remembered`` holds legs and stays that are no longer shown, such as those
    of a part of a trip that keeps failing to update. They count as they do when
    choosing the trips to sync, so the next poll comes as soon as it should.
    """
    legs, stays = known_legs_and_stays(data, remembered=remembered)
    for leg in _visible_legs(legs):
        if leg.departure_at is None:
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
    data: TripsyData | None, *, remembered: Iterable[object]
) -> tuple[list[Transportation], list[Hosting]]:
    """Return the legs and stays in ``data`` together with those in ``remembered``."""
    items = [*remembered]
    legs = [
        *(data.transportations if data else ()),
        *(i for i in items if isinstance(i, Transportation)),
    ]
    stays = [*(data.hostings if data else ()), *(i for i in items if isinstance(i, Hosting))]
    return legs, stays


@dataclass(frozen=True, kw_only=True)
class _Travel:
    """A stretch of time traveling, on one or more trips."""

    start: datetime
    end: datetime
    leg_out: Transportation | None  # the leg whose departure starts it, if one does
    leg_home: Transportation | None  # the leg whose arrival ends it, if one does


def traveling(data: TripsyData, now: datetime) -> bool:
    """Return True while traveling, from the leg out to the leg home."""
    return any(travel.start <= now < travel.end for travel in _travels(data, now.tzinfo))


def home_departure(data: TripsyData, now: datetime) -> Transportation | None:
    """Return the leg out of the next stretch of traveling still to start."""
    travel = next((t for t in _travels(data, now.tzinfo) if now < t.start), None)
    return travel.leg_out if travel is not None else None


def home_arrival(data: TripsyData, now: datetime) -> Transportation | None:
    """Return the leg home of the next stretch of traveling still to end."""
    travel = next((t for t in _travels(data, now.tzinfo) if now < t.end), None)
    return travel.leg_home if travel is not None else None


def _travels(data: TripsyData, tz: tzinfo | None) -> list[_Travel]:
    """Return each trip's time traveling in order, joining any that overlap or touch.

    Trips where the account's guest entry says it isn't travelling are left out.

    Back-to-back trips, such as one that ends by flying on to the next, are one
    stretch, so its leg out is the first trip's and its leg home the last trip's.
    """
    legs_by_trip: dict[int, list[Transportation]] = {}
    for leg in _visible_legs(data.transportations):
        if leg.trip is not None:
            legs_by_trip.setdefault(leg.trip, []).append(leg)
    travels = sorted(
        (
            _trip_travel(_own_legs(legs_by_trip.get(t.id, []), data.account_id), start, end, tz)
            for t, start, end in _dated(data.trips.values())
            # A trip shared with the account to follow along, not to go on.
            if data.account_id is None or t.is_travelling(data.account_id) is not False
        ),
        key=lambda travel: travel.start,
    )
    joined: list[_Travel] = []
    for travel in travels:
        if joined and travel.start <= joined[-1].end:
            last = joined[-1]
            if travel.end > last.end:
                joined[-1] = replace(last, end=travel.end, leg_home=travel.leg_home)
            continue
        joined.append(travel)
    return joined


def _own_legs(legs: list[Transportation], account_id: int | None) -> list[Transportation]:
    """Return the account's own legs of a trip.

    A shared trip lists a companion's legs too, such as their flight from
    elsewhere. A leg assigned to guests in the app belongs to those guests,
    whoever logged it. An unassigned leg belongs to whoever logged it, and when
    the account has no legs of its own on the trip, as when the other person
    logged the flights for both, the unassigned legs count.
    """
    own = [leg for leg in legs if _is_own(leg, account_id)]
    return own or [leg for leg in legs if not leg.assigned_users]


def _is_own(leg: Transportation, account_id: int | None) -> bool:
    if leg.assigned_users:
        return account_id in leg.assigned_users
    return leg.owner is None or leg.owner.id == account_id


def _trip_travel(legs: list[Transportation], start: date, end: date, tz: tzinfo | None) -> _Travel:
    """Return the time traveling on one trip.

    It starts at the first leg leaving on or shortly before the first day, or
    else at midnight on that day. It ends when the last leg arriving on or
    shortly after the last day lands, or else at midnight after that day. The
    first leg of a day trip is the way there, never the way home.
    """

    def local_day(moment: datetime) -> date:
        return moment.astimezone(tz).date()

    def midnight(day: date) -> datetime:
        return datetime.combine(day, time(), tzinfo=tz)

    edge = timedelta(days=EDGE_LEG_DAYS)
    out = min(
        (
            leg
            for leg in legs
            if leg.departure_at is not None and start - edge <= local_day(leg.departure_at) <= start
        ),
        key=lambda leg: (leg.departure_at, leg.id),
        default=None,
    )
    home = max(
        (
            leg
            for leg in legs
            if leg is not out
            and leg.arrival_at is not None
            and end <= local_day(leg.arrival_at) <= end + edge
        ),
        key=lambda leg: (leg.arrival_at, leg.id),
        default=None,
    )
    return _Travel(
        start=out.departure_at if out is not None and out.departure_at else midnight(start),
        end=home.arrival_at
        if home is not None and home.arrival_at
        else midnight(end + timedelta(days=1)),
        leg_out=out,
        leg_home=home,
    )
