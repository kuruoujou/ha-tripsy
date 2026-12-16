"""Tests for the Tripsy sensors and binary sensors."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import chain, repeat

import pytest
from aiotripsy import Transportation, UserSummary
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

pytestmark = pytest.mark.usefixtures("setup_integration")


def state_of(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    return state.state


def attrs_of(hass: HomeAssistant, entity_id: str) -> dict[str, object]:
    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    return dict(state.attributes)


async def test_current_and_next_trip(hass: HomeAssistant) -> None:
    assert state_of(hass, "sensor.tripsy_current_trip") == "Boston"
    assert attrs_of(hass, "sensor.tripsy_current_trip")["start_date"] == "2026-05-30"
    assert state_of(hass, "sensor.tripsy_next_trip") == "Italy"
    assert attrs_of(hass, "sensor.tripsy_next_trip")["end_date"] == "2026-06-15"


async def test_next_departure_is_a_timestamp_with_flight_details(hass: HomeAssistant) -> None:
    assert state_of(hass, "sensor.tripsy_next_departure") == "2026-05-31T22:30:00+00:00"
    attrs = attrs_of(hass, "sensor.tripsy_next_departure")
    assert attrs["device_class"] == "timestamp"
    assert attrs["number"] == "AZ609"
    assert attrs["carrier"] == "ITA Airways"
    assert attrs["origin"] == "JFK"
    assert attrs["destination"] == "FCO"
    assert attrs["terminal"] == "1"
    assert attrs["gate"] == "B22"
    assert attrs["seat"] == "23A"
    assert attrs["trip"] == "Italy"
    # Tripsy sends an empty name for most flights.
    assert attrs["name"] is None


async def test_next_arrival_uses_arrival_terminal_and_gate(hass: HomeAssistant) -> None:
    assert state_of(hass, "sensor.tripsy_next_arrival") == "2026-06-01T10:30:00+00:00"
    attrs = attrs_of(hass, "sensor.tripsy_next_arrival")
    assert attrs["terminal"] == "3"
    assert attrs["gate"] is None


async def test_current_stay(hass: HomeAssistant) -> None:
    assert state_of(hass, "sensor.tripsy_current_stay") == "Harbor Hotel"
    attrs = attrs_of(hass, "sensor.tripsy_current_stay")
    assert attrs["check_out"] == "2026-05-31T16:00:00-04:00"
    assert attrs["address"] == "1 Harbor St, Boston"


async def test_reservation_codes_never_reach_state_attributes(hass: HomeAssistant) -> None:
    assert len(hass.states.async_entity_ids()) >= 7
    for state in hass.states.async_all():
        assert "SECRET" not in str(state.attributes)


async def test_binary_sensors(hass: HomeAssistant) -> None:
    assert state_of(hass, "binary_sensor.tripsy_traveling") == STATE_ON
    assert state_of(hass, "binary_sensor.tripsy_departure_today") == STATE_ON


@pytest.mark.parametrize("pref_disable_polling", [True])
async def test_states_advance_with_time_without_polling(
    hass: HomeAssistant, frozen_now: FrozenDateTimeFactory, aioclient_mock: AiohttpClientMocker
) -> None:
    # 19:00 in New York: checked out at 16:00 and the flight left at 18:30.
    calls_before = aioclient_mock.call_count
    frozen_now.tick(timedelta(hours=7))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == calls_before
    assert state_of(hass, "sensor.tripsy_current_stay") == STATE_UNKNOWN
    assert state_of(hass, "sensor.tripsy_next_departure") == "2026-06-06T08:00:00+00:00"
    assert state_of(hass, "binary_sensor.tripsy_departure_today") == STATE_ON


async def test_departure_today_turns_off_at_local_midnight(
    hass: HomeAssistant, frozen_now: FrozenDateTimeFactory
) -> None:
    frozen_now.move_to("2026-06-01T04:01:00+00:00")  # 00:01 on 1 June in New York
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert state_of(hass, "binary_sensor.tripsy_departure_today") == STATE_OFF


async def test_entities_belong_to_one_service_device(
    hass: HomeAssistant, setup_integration: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    entries = er.async_entries_for_config_entry(entity_registry, setup_integration.entry_id)

    assert {entry.unique_id for entry in entries} >= {"1_next_departure", "1_traveling"}
    assert len({entry.device_id for entry in entries}) == 1


async def test_state_and_attributes_describe_the_same_leg(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The clock passes the first departure between reading the state and the attributes.
    readings = chain(
        [datetime(2026, 5, 31, 22, 29, 59, tzinfo=UTC)],
        repeat(datetime(2026, 5, 31, 22, 30, 1, tzinfo=UTC)),
    )
    monkeypatch.setattr(dt_util, "now", lambda: next(readings))
    entity = hass.data["entity_components"]["sensor"].get_entity("sensor.tripsy_next_departure")

    entity._handle_coordinator_update()

    assert state_of(hass, "sensor.tripsy_next_departure") == "2026-05-31T22:30:00+00:00"
    assert attrs_of(hass, "sensor.tripsy_next_departure")["number"] == "AZ609"


async def test_traveling_chains_the_boston_and_italy_trips(
    hass: HomeAssistant, frozen_now: FrozenDateTimeFactory
) -> None:
    # Boston has no legs, so it lasts until midnight; the flight to Rome leaves
    # the evening before Italy's first day, so Italy joins straight on.
    assert state_of(hass, "binary_sensor.tripsy_traveling") == STATE_ON
    frozen_now.move_to("2026-06-01T04:30:00+00:00")  # 00:30 on 1 June in New York
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert state_of(hass, "binary_sensor.tripsy_traveling") == STATE_ON


async def test_traveling_ends_at_midnight_after_a_trip_without_a_leg_home(
    hass: HomeAssistant, frozen_now: FrozenDateTimeFactory
) -> None:
    frozen_now.move_to("2026-06-16T04:00:00+00:00")  # midnight after Italy in New York
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert state_of(hass, "binary_sensor.tripsy_traveling") == STATE_OFF


async def test_there_is_no_separate_away_sensor(hass: HomeAssistant) -> None:
    assert hass.states.get("binary_sensor.tripsy_away") is None


async def test_home_departure_is_the_flight_out(hass: HomeAssistant) -> None:
    # Boston has no leg out, but it has started; the flight to Rome leaves
    # tonight as part of the same time traveling, so nothing is still to leave.
    assert state_of(hass, "sensor.tripsy_home_departure") == STATE_UNKNOWN


async def test_home_departure_is_a_timestamp_with_flight_details(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    coordinator = setup_integration.runtime_data
    data = coordinator.data
    # Drop Boston so Italy, which starts with the flight to Rome, is next.
    coordinator.async_set_updated_data(
        replace(data, trips={k: v for k, v in data.trips.items() if k != 41})
    )
    await hass.async_block_till_done()

    assert state_of(hass, "sensor.tripsy_home_departure") == "2026-05-31T22:30:00+00:00"
    attrs = attrs_of(hass, "sensor.tripsy_home_departure")
    assert attrs["device_class"] == "timestamp"
    assert attrs["friendly_name"] == "Tripsy Home departure"
    assert attrs["number"] == "AZ609"
    assert attrs["seat"] == "23A"
    assert attrs["trip"] == "Italy"


async def test_home_arrival_is_unknown_without_a_leg_home(hass: HomeAssistant) -> None:
    assert state_of(hass, "sensor.tripsy_home_arrival") == STATE_UNKNOWN


async def test_home_arrival_follows_the_leg_home_and_its_delays(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    coordinator = setup_integration.runtime_data
    flight_home = Transportation(
        id=503,
        trip=42,
        owner=UserSummary(id=1),
        transport_number="AZ610",
        departure_description="FCO",
        arrival_description="JFK",
        departure_at=datetime(2026, 6, 15, 8, 0, tzinfo=UTC),
        arrival_at=datetime(2026, 6, 15, 17, 0, tzinfo=UTC),
    )
    data = coordinator.data
    coordinator.async_set_updated_data(
        replace(data, transportations=(*data.transportations, flight_home))
    )
    await hass.async_block_till_done()

    assert state_of(hass, "sensor.tripsy_home_arrival") == "2026-06-15T17:00:00+00:00"
    attrs = attrs_of(hass, "sensor.tripsy_home_arrival")
    assert attrs["device_class"] == "timestamp"
    assert attrs["friendly_name"] == "Tripsy Home arrival"
    assert attrs["number"] == "AZ610"
    assert attrs["destination"] == "JFK"
    assert attrs["trip"] == "Italy"

    delayed = replace(flight_home, arrival_at=datetime(2026, 6, 15, 19, 0, tzinfo=UTC))
    coordinator.async_set_updated_data(
        replace(data, transportations=(*data.transportations, delayed))
    )
    await hass.async_block_till_done()

    assert state_of(hass, "sensor.tripsy_home_arrival") == "2026-06-15T19:00:00+00:00"


async def test_snapshot_knows_the_signed_in_account(setup_integration: MockConfigEntry) -> None:
    assert setup_integration.runtime_data.data.account_id == 1
