"""Tests for the pure itinerary logic that drives every entity."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiotripsy import Hosting, Transportation, Trip, UserSummary

from custom_components.tripsy.itinerary import (
    TripsyData,
    current_stay,
    current_trip,
    departure_today,
    home_arrival,
    home_departure,
    known_legs_and_stays,
    next_arrival,
    next_departure,
    next_poll_interval,
    next_trip,
    traveling,
    trips_to_sync,
    unfinished_trip_ids,
)

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 5, 31, 12, 0, tzinfo=NY)  # 16:00Z


def trip(trip_id: int, start: date | None, end: date | None, **kw: object) -> Trip:
    return Trip(id=trip_id, name=f"Trip {trip_id}", starts_at=start, ends_at=end, **kw)  # type: ignore[arg-type]


def leg(leg_id: int, dep: datetime | None, arr: datetime | None, **kw: object) -> Transportation:
    return Transportation(id=leg_id, trip=1, departure_at=dep, arrival_at=arr, **kw)  # type: ignore[arg-type]


def unfinished(snapshot: TripsyData) -> set[int]:
    return unfinished_trip_ids(*known_legs_and_stays(snapshot, remembered=()), NOW)


def data(
    trips: list[Trip] | None = None,
    legs: list[Transportation] | None = None,
    stays: list[Hosting] | None = None,
    account_id: int | None = None,
) -> TripsyData:
    return TripsyData(
        trips={t.id: t for t in trips or []},
        transportations=tuple(legs or ()),
        hostings=tuple(stays or ()),
        activities=(),
        account_id=account_id,
    )


# --- trips -----------------------------------------------------------------


def test_current_trip_includes_first_and_last_day() -> None:
    first_day = trip(1, date(2026, 5, 31), date(2026, 6, 5))
    last_day = trip(2, date(2026, 5, 20), date(2026, 5, 31))

    assert current_trip(data([first_day]), NOW) == first_day
    assert current_trip(data([last_day]), NOW) == last_day


def test_current_trip_uses_home_assistant_local_date() -> None:
    # 23:30 in New York on 30 May is already 31 May in UTC; the trip starts 31 May.
    late_evening = datetime(2026, 5, 30, 23, 30, tzinfo=NY)
    starts_tomorrow = trip(1, date(2026, 5, 31), date(2026, 6, 5))

    assert current_trip(data([starts_tomorrow]), late_evening) is None


def test_current_trip_ignores_hidden_and_undated_trips() -> None:
    hidden = trip(1, date(2026, 5, 30), date(2026, 6, 2), hidden=True)
    undated = trip(2, date(2026, 5, 30), date(2026, 6, 2), has_dates=False)

    assert current_trip(data([hidden, undated]), NOW) is None


def test_current_trip_prefers_earliest_start_when_trips_overlap() -> None:
    later = trip(1, date(2026, 5, 30), date(2026, 6, 2))
    earlier = trip(2, date(2026, 5, 28), date(2026, 6, 1))

    assert current_trip(data([later, earlier]), NOW) == earlier


def test_next_trip_is_earliest_future_trip() -> None:
    ongoing = trip(1, date(2026, 5, 30), date(2026, 6, 2))
    far = trip(2, date(2026, 9, 1), date(2026, 9, 5))
    soon = trip(3, date(2026, 6, 10), date(2026, 6, 12))

    assert next_trip(data([ongoing, far, soon]), NOW) == soon


def test_next_trip_is_none_without_future_trips() -> None:
    past = trip(1, date(2026, 1, 1), date(2026, 1, 5))

    assert next_trip(data([past]), NOW) is None


def test_trips_to_sync_covers_recent_current_and_upcoming_trips() -> None:
    trips = [
        trip(1, date(2026, 5, 1), date(2026, 5, 28)),  # ended 3 days ago: skip
        trip(2, date(2026, 5, 1), date(2026, 5, 29)),  # ended 2 days ago: keep
        trip(3, date(2026, 7, 30), date(2026, 8, 2)),  # starts in 60 days: keep
        trip(4, date(2026, 7, 31), date(2026, 8, 2)),  # starts in 61 days: skip
        trip(5, None, None, has_dates=False),  # undated: skip
        trip(6, date(2026, 5, 30), date(2026, 6, 1), hidden=True),  # hidden: skip
    ]

    assert [t.id for t in trips_to_sync(trips, NOW)] == [2, 3]


def test_return_flight_landing_two_local_days_after_the_trip_stays_synced() -> None:
    # Home Assistant in Tokyo. The trip ends 10 June in Los Angeles; the flight home
    # leaves at 23:00 that night and lands at 05:00 on 12 June, Tokyo time.
    tokyo, los_angeles = ZoneInfo("Asia/Tokyo"), ZoneInfo("America/Los_Angeles")
    la_trip = trip(1, date(2026, 6, 1), date(2026, 6, 10), timezone="America/Los_Angeles")
    flight = leg(
        1, datetime(2026, 6, 10, 23, tzinfo=los_angeles), datetime(2026, 6, 12, 5, tzinfo=tokyo)
    )
    in_the_air = datetime(2026, 6, 12, 1, 0, tzinfo=tokyo)

    assert trips_to_sync([la_trip], in_the_air) == [la_trip]
    assert next_arrival(data([la_trip], [flight]), in_the_air) == flight


def test_trip_with_a_leg_still_under_way_stays_synced_past_its_dates() -> None:
    ended = trip(1, date(2026, 5, 20), date(2026, 5, 25))
    delayed = leg(1, NOW - timedelta(hours=2), NOW + timedelta(hours=1))
    previous = data([ended], [delayed])

    assert trips_to_sync([ended], NOW) == []
    assert trips_to_sync([ended], NOW, unfinished(previous)) == [ended]
    assert next_poll_interval(previous, NOW, remembered=()) == timedelta(minutes=5)


def test_trip_with_a_stay_still_under_way_stays_synced_past_its_dates() -> None:
    ended = trip(1, date(2026, 5, 20), date(2026, 5, 25))
    stay = Hosting(
        id=1, trip=1, starts_at=NOW - timedelta(days=7), ends_at=NOW + timedelta(hours=1)
    )

    previous = data([ended], stays=[stay])

    assert trips_to_sync([ended], NOW, unfinished(previous)) == [ended]
    assert next_poll_interval(previous, NOW, remembered=()) == timedelta(minutes=30)


def test_finished_items_and_hidden_trips_are_not_kept_synced() -> None:
    ended = trip(1, date(2026, 5, 20), date(2026, 5, 25))
    hidden = trip(2, date(2026, 5, 20), date(2026, 5, 25), hidden=True)
    landed = leg(1, NOW - timedelta(hours=3), NOW - timedelta(hours=1))
    hidden_leg = Transportation(id=2, trip=2, departure_at=NOW, arrival_at=NOW + timedelta(hours=1))
    no_times = Transportation(id=3, trip=1)
    stay = Hosting(id=1, trip=1, starts_at=NOW - timedelta(days=7), ends_at=NOW)

    previous = data([ended, hidden], [landed, hidden_leg, no_times], [stay])

    assert trips_to_sync([ended, hidden], NOW, unfinished(previous)) == []


def test_trip_name_lookup() -> None:
    snapshot = data([trip(1, None, None)])

    assert snapshot.trip_name(1) == "Trip 1"
    assert snapshot.trip_name(2) is None
    assert snapshot.trip_name(None) is None


# --- transportation ---------------------------------------------------------


def test_next_departure_is_earliest_future_departure() -> None:
    departed = leg(1, NOW - timedelta(hours=1), NOW + timedelta(hours=2))
    later = leg(2, NOW + timedelta(days=2), NOW + timedelta(days=2, hours=3))
    sooner = leg(3, NOW + timedelta(hours=5), NOW + timedelta(hours=8))

    assert next_departure(data(legs=[departed, later, sooner]), NOW) == sooner


def test_next_departure_skips_hidden_and_undated_legs() -> None:
    hidden = leg(1, NOW + timedelta(hours=1), None, hidden=True)
    undated = leg(2, None, None)

    assert next_departure(data(legs=[hidden, undated]), NOW) is None


def test_next_arrival_includes_leg_in_progress() -> None:
    in_flight = leg(1, NOW - timedelta(hours=1), NOW + timedelta(hours=2))
    tomorrow = leg(2, NOW + timedelta(days=1), NOW + timedelta(days=1, hours=2))

    assert next_arrival(data(legs=[tomorrow, in_flight]), NOW) == in_flight


def test_departure_today_uses_local_calendar_day() -> None:
    this_morning = leg(1, datetime(2026, 5, 31, 6, 0, tzinfo=NY), None)
    tomorrow_utc_tonight_local = leg(2, datetime(2026, 6, 1, 2, 0, tzinfo=UTC), None)  # 22:00 NY
    tomorrow = leg(3, datetime(2026, 6, 1, 6, 0, tzinfo=NY), None)

    assert departure_today(data(legs=[this_morning]), NOW) is True
    assert departure_today(data(legs=[tomorrow_utc_tonight_local]), NOW) is True
    assert departure_today(data(legs=[tomorrow]), NOW) is False


# --- stays -------------------------------------------------------------------


def test_current_stay_is_between_check_in_and_check_out() -> None:
    stay = Hosting(
        id=1, name="Hotel", starts_at=NOW - timedelta(days=1), ends_at=NOW + timedelta(hours=1)
    )
    checked_out = Hosting(id=2, name="Old", starts_at=NOW - timedelta(days=3), ends_at=NOW)
    upcoming = Hosting(
        id=3, name="Next", starts_at=NOW + timedelta(hours=2), ends_at=NOW + timedelta(days=2)
    )

    assert current_stay(data(stays=[checked_out, upcoming, stay]), NOW) == stay
    assert current_stay(data(stays=[checked_out, upcoming]), NOW) is None


# --- polling -----------------------------------------------------------------


def test_poll_every_five_minutes_within_a_day_of_departure() -> None:
    soon = leg(1, NOW + timedelta(hours=23), NOW + timedelta(hours=30))

    assert next_poll_interval(
        data([trip(1, date(2026, 6, 1), date(2026, 6, 3))], [soon]), NOW, remembered=()
    ) == timedelta(minutes=5)


def test_poll_every_five_minutes_while_in_transit() -> None:
    in_flight = leg(1, NOW - timedelta(hours=1), NOW + timedelta(hours=1))

    assert next_poll_interval(
        data([trip(1, date(2026, 5, 31), date(2026, 6, 3))], [in_flight]), NOW, remembered=()
    ) == timedelta(minutes=5)


def test_poll_every_thirty_minutes_with_trips_but_no_imminent_departure() -> None:
    later = leg(1, NOW + timedelta(days=3), NOW + timedelta(days=3, hours=2))

    assert next_poll_interval(
        data([trip(1, date(2026, 6, 3), date(2026, 6, 5))], [later]), NOW, remembered=()
    ) == timedelta(minutes=30)


def test_poll_hourly_without_trips_to_sync() -> None:
    far = trip(1, date(2026, 12, 1), date(2026, 12, 5))

    assert next_poll_interval(data([far]), NOW, remembered=()) == timedelta(hours=1)


def test_poll_ignores_legs_without_a_departure_time() -> None:
    undated = leg(1, None, None)

    assert next_poll_interval(
        data([trip(1, date(2026, 6, 3), date(2026, 6, 5))], [undated]), NOW, remembered=()
    ) == timedelta(minutes=30)


def test_hidden_legs_and_stays_do_not_keep_a_trip_synced() -> None:
    ended = trip(1, date(2026, 5, 20), date(2026, 5, 25))
    hidden_leg = leg(1, NOW - timedelta(hours=1), NOW + timedelta(hours=1), hidden=True)
    hidden_stay = Hosting(id=1, trip=1, hidden=True, ends_at=NOW + timedelta(days=1))

    assert trips_to_sync([ended], NOW, unfinished(data([ended], [hidden_leg], [hidden_stay]))) == []


def test_an_unfinished_leg_keeps_a_trip_for_at_most_a_week_past_its_end() -> None:
    # A typo such as an arrival in 2062 must not keep a past trip synced forever.
    week_ago = trip(1, date(2026, 5, 20), date(2026, 5, 24))
    longer = trip(2, date(2026, 5, 20), date(2026, 5, 23))
    typo = datetime(2062, 1, 1, tzinfo=UTC)
    legs = [
        leg(1, NOW - timedelta(hours=1), typo),
        Transportation(id=2, trip=2, departure_at=NOW - timedelta(hours=1), arrival_at=typo),
    ]

    assert trips_to_sync([week_ago, longer], NOW, unfinished(data([week_ago, longer], legs))) == [
        week_ago
    ]


def test_a_leg_under_way_for_days_does_not_keep_fast_polling() -> None:
    current = trip(1, date(2026, 5, 20), date(2026, 6, 5))
    long_ago = leg(1, NOW - timedelta(days=3), datetime(2062, 1, 1, tzinfo=UTC))

    assert next_poll_interval(data([current], [long_ago]), NOW, remembered=()) == timedelta(
        minutes=30
    )


def test_trip_lookup() -> None:
    first = trip(1, None, None)
    snapshot = data([first])

    assert snapshot.trip(1) == first
    assert snapshot.trip(2) is None
    assert snapshot.trip(None) is None


def test_remembered_stay_keeps_a_trip_synced_and_polling() -> None:
    # The stay is no longer shown (its part kept failing) but hasn't ended.
    ended = trip(1, date(2026, 5, 20), date(2026, 5, 25))
    stay = Hosting(
        id=1, trip=1, starts_at=NOW - timedelta(days=7), ends_at=NOW + timedelta(hours=1)
    )
    snapshot = data([ended])
    unfinished_ids = unfinished_trip_ids(*known_legs_and_stays(snapshot, remembered=[stay]), NOW)

    assert trips_to_sync([ended], NOW, unfinished_ids) == [ended]
    assert next_poll_interval(snapshot, NOW, remembered=()) == timedelta(hours=1)
    assert next_poll_interval(snapshot, NOW, remembered=[stay]) == timedelta(minutes=30)


def test_remembered_leg_departing_soon_polls_fast() -> None:
    current = trip(1, date(2026, 5, 20), date(2026, 6, 5))
    soon = leg(1, NOW + timedelta(hours=2), NOW + timedelta(hours=4))

    assert next_poll_interval(data([current]), NOW, remembered=[soon]) == timedelta(minutes=5)
    hidden = leg(2, NOW + timedelta(hours=2), NOW + timedelta(hours=4), hidden=True)
    assert next_poll_interval(data([current]), NOW, remembered=[hidden]) == timedelta(minutes=30)


# --- traveling, home departure and home arrival ------------------------------


def ny(day: int, hour: int = 0, minute: int = 0, month: int = 6) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=NY)


def owned(
    leg_id: int,
    trip_id: int,
    dep: datetime,
    arr: datetime,
    owner: int = 1,
    assigned: list[int] | None = None,
) -> Transportation:
    return Transportation(
        id=leg_id,
        trip=trip_id,
        departure_at=dep,
        arrival_at=arr,
        owner=UserSummary(id=owner),
        assigned_users=assigned or [],
    )


# Trip 1 is 1-5 June: out at 08:00 on the 1st, home at 18:00 on the 5th.
JUNE = trip(1, date(2026, 6, 1), date(2026, 6, 5))
OUT = owned(1, 1, ny(1, 8), ny(1, 11))
HOME = owned(2, 1, ny(5, 15), ny(5, 18))


def test_traveling_from_the_first_departure_to_the_flight_home() -> None:
    snapshot = data([JUNE], [OUT, HOME], account_id=1)

    assert traveling(snapshot, ny(1, 7, 59)) is False
    assert traveling(snapshot, ny(1, 8)) is True
    assert traveling(snapshot, ny(5, 17, 59)) is True
    assert traveling(snapshot, ny(5, 18)) is False


def test_home_arrival_is_the_last_leg_landing_on_the_last_day() -> None:
    connection = owned(3, 1, ny(5, 9), ny(5, 13))

    assert home_arrival(data([JUNE], [OUT, HOME, connection], account_id=1), NOW) == HOME


def test_home_arrival_is_the_current_trips_while_traveling() -> None:
    later = trip(2, date(2026, 6, 20), date(2026, 6, 22))
    later_home = owned(3, 2, ny(22, 9), ny(22, 12))
    snapshot = data([JUNE, later], [OUT, HOME, later_home], account_id=1)

    assert home_arrival(snapshot, ny(3)) == HOME
    assert home_arrival(snapshot, ny(10)) == later_home
    assert home_arrival(snapshot, ny(23)) is None


def test_a_trip_without_legs_is_traveling_for_all_of_its_days() -> None:
    road_trip = data([JUNE], account_id=1)

    assert traveling(road_trip, ny(31, 23, 59, month=5)) is False
    assert traveling(road_trip, ny(1)) is True
    assert traveling(road_trip, ny(5, 23, 59)) is True
    assert traveling(road_trip, ny(6)) is False
    assert home_arrival(road_trip, NOW) is None


def test_without_a_leg_on_the_first_day_traveling_starts_at_midnight() -> None:
    # A road trip there, then a flight back.
    snapshot = data([JUNE], [HOME], account_id=1)

    assert traveling(snapshot, ny(1)) is True
    assert traveling(snapshot, ny(5, 18)) is False


def test_without_a_leg_home_traveling_ends_after_the_last_day() -> None:
    # Only the way out is logged, so there is no flight home to time.
    snapshot = data([JUNE], [OUT], account_id=1)

    assert traveling(snapshot, ny(5, 23, 59)) is True
    assert traveling(snapshot, ny(6)) is False
    assert home_arrival(snapshot, NOW) is None


def test_the_way_out_of_a_day_trip_is_not_the_way_home() -> None:
    day_trip = trip(1, date(2026, 6, 1), date(2026, 6, 1))
    train = owned(1, 1, ny(1, 8), ny(1, 10))

    assert home_arrival(data([day_trip], [train], account_id=1), NOW) is None
    assert traveling(data([day_trip], [train], account_id=1), ny(1, 23)) is True


def test_red_eyes_either_side_of_the_trip_count() -> None:
    evening_before = owned(1, 1, ny(31, 21, month=5), ny(1, 6))
    landing_next_day = owned(2, 1, ny(5, 22), ny(6, 6))
    snapshot = data([JUNE], [evening_before, landing_next_day], account_id=1)

    assert traveling(snapshot, ny(31, 21, month=5)) is True
    assert traveling(snapshot, ny(6, 5)) is True
    assert traveling(snapshot, ny(6, 6)) is False
    assert home_arrival(snapshot, NOW) == landing_next_day


def test_legs_far_outside_the_trip_do_not_stretch_it() -> None:
    # A typo, such as the wrong year, must not keep anyone traveling for months.
    typo_out = owned(1, 1, ny(1, 8, month=1), ny(1, 11, month=1))
    typo_home = owned(2, 1, ny(5, 15, month=9), ny(5, 18, month=9))
    snapshot = data([JUNE], [typo_out, typo_home], account_id=1)

    assert traveling(snapshot, ny(31, 23, month=5)) is False
    assert traveling(snapshot, ny(6)) is False
    assert home_arrival(snapshot, NOW) is None


def test_back_to_back_trips_are_one_time_traveling() -> None:
    # Long Beach logs only the flight there; the next trip starts by flying on.
    long_beach = trip(1, date(2026, 6, 1), date(2026, 6, 3))
    there = owned(1, 1, ny(1, 8), ny(1, 14))
    onward_trip = trip(2, date(2026, 6, 3), date(2026, 6, 8))
    onward = owned(2, 2, ny(3, 15), ny(3, 20))
    back = owned(3, 2, ny(8, 10), ny(8, 13))
    snapshot = data([long_beach, onward_trip], [there, onward, back], account_id=1)

    for moment in (ny(1, 8), ny(3, 12), ny(3, 23, 59), ny(4), ny(8, 12)):
        assert traveling(snapshot, moment) is True, moment
    assert traveling(snapshot, ny(8, 13)) is False
    assert home_arrival(snapshot, ny(2)) == back


def test_only_the_accounts_own_legs_count_when_it_has_some() -> None:
    # On a shared trip the companion flies from elsewhere, earlier and later.
    companion_out = owned(3, 1, ny(31, 22, month=5), ny(1, 2), owner=2)
    companion_home = owned(4, 1, ny(5, 20), ny(5, 23), owner=2)
    snapshot = data([JUNE], [OUT, HOME, companion_out, companion_home], account_id=1)

    assert traveling(snapshot, ny(1, 7)) is False
    assert traveling(snapshot, ny(5, 19)) is False
    assert home_arrival(snapshot, NOW) == HOME


def test_a_companions_legs_count_on_a_trip_where_the_account_has_none() -> None:
    # Travelling together, with one of them logging the flights for both.
    snapshot = data([JUNE], [OUT, HOME], account_id=2)

    assert traveling(snapshot, ny(1, 7)) is False
    assert traveling(snapshot, ny(1, 8)) is True
    assert home_arrival(snapshot, NOW) == HOME


def test_hidden_legs_and_trips_do_not_count_for_traveling() -> None:
    hidden_home = Transportation(
        id=3, trip=1, departure_at=ny(5, 15), arrival_at=ny(5, 18), hidden=True
    )
    hidden_trip = trip(1, date(2026, 6, 1), date(2026, 6, 5), hidden=True)

    assert home_arrival(data([JUNE], [OUT, hidden_home]), NOW) is None
    assert traveling(data([hidden_trip], [OUT, HOME]), ny(3)) is False


def test_home_departure_is_the_first_leg_out_until_it_leaves() -> None:
    later = trip(2, date(2026, 6, 20), date(2026, 6, 22))
    later_out = owned(3, 2, ny(20, 9), ny(20, 12))
    snapshot = data([JUNE, later], [OUT, HOME, later_out], account_id=1)

    assert home_departure(snapshot, NOW) == OUT
    assert home_departure(snapshot, ny(1, 7, 59)) == OUT
    assert home_departure(snapshot, ny(1, 8)) == later_out
    assert home_departure(snapshot, ny(21)) is None


def test_home_departure_is_unknown_without_a_leg_out() -> None:
    # A road trip there, then a flight back.
    snapshot = data([JUNE], [HOME], account_id=1)

    assert home_departure(snapshot, NOW) is None


def test_home_departure_of_back_to_back_trips_is_the_first_trips() -> None:
    first = trip(1, date(2026, 6, 1), date(2026, 6, 3))
    there = owned(1, 1, ny(1, 8), ny(1, 14))
    second = trip(2, date(2026, 6, 3), date(2026, 6, 8))
    onward = owned(2, 2, ny(3, 15), ny(3, 20))
    snapshot = data([first, second], [there, onward], account_id=1)

    assert home_departure(snapshot, NOW) == there
    assert home_departure(snapshot, ny(2)) is None


def test_home_departure_leaves_out_a_companions_leg() -> None:
    companion_out = owned(3, 1, ny(31, 22, month=5), ny(1, 2), owner=2)
    snapshot = data([JUNE], [OUT, HOME, companion_out], account_id=1)

    assert home_departure(snapshot, NOW) == OUT


def test_a_leg_assigned_to_the_account_counts_whoever_logged_it() -> None:
    # One of them logged the way out, the other the way home for both.
    out = owned(1, 1, ny(1, 8), ny(1, 11), owner=1, assigned=[1])
    home = owned(2, 1, ny(5, 15), ny(5, 18), owner=2, assigned=[1, 2])
    snapshot = data([JUNE], [out, home], account_id=1)

    assert home_arrival(snapshot, NOW) == home
    assert traveling(snapshot, ny(5, 17)) is True
    assert traveling(snapshot, ny(5, 18)) is False


def test_a_leg_assigned_to_others_is_not_the_accounts_even_if_it_logged_it() -> None:
    # Logged by the account, but for the companion, who flies home later.
    companion_home = owned(3, 1, ny(5, 20), ny(5, 23), owner=1, assigned=[2])
    snapshot = data([JUNE], [OUT, HOME, companion_home], account_id=1)

    assert home_arrival(snapshot, NOW) == HOME


def test_legs_assigned_to_others_are_not_borrowed_when_the_account_has_none() -> None:
    # Only the companion is flying; the shared trip has nothing for the account.
    theirs = owned(1, 1, ny(1, 8), ny(1, 11), owner=2, assigned=[2])
    unassigned = owned(2, 1, ny(5, 15), ny(5, 18), owner=2)
    snapshot = data([JUNE], [theirs, unassigned], account_id=1)

    assert home_departure(snapshot, ny(31, month=5)) is None
    assert home_arrival(snapshot, NOW) == unassigned


def guest(user_id: int, *, travelling: bool) -> dict[str, object]:
    return {"id": user_id, "permissions": {"is_travelling": travelling}}


def test_a_trip_the_account_is_not_travelling_on_does_not_count() -> None:
    # Shared so the account can follow along, but only the companion is going.
    following = trip(
        1,
        date(2026, 6, 1),
        date(2026, 6, 5),
        guests=[guest(2, travelling=True), guest(1, travelling=False)],
    )
    snapshot = data([following], [OUT, HOME], account_id=1)

    assert traveling(snapshot, ny(3)) is False
    assert home_departure(snapshot, NOW) is None
    assert home_arrival(snapshot, NOW) is None


def test_a_trip_counts_when_the_account_is_travelling_or_not_listed() -> None:
    going = trip(1, date(2026, 6, 1), date(2026, 6, 5), guests=[guest(1, travelling=True)])
    unlisted = trip(1, date(2026, 6, 1), date(2026, 6, 5), guests=[guest(2, travelling=False)])

    assert traveling(data([going], account_id=1), ny(3)) is True
    assert traveling(data([unlisted], account_id=1), ny(3)) is True
