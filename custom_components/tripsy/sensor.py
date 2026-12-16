"""Sensors for the trip, leg and stay that matter now."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aiotripsy import Hosting, Transportation, Trip
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import TripsyConfigEntry, TripsyCoordinator
from .entity import TripsyEntity
from .itinerary import (
    TripsyData,
    current_stay,
    current_trip,
    home_arrival,
    home_departure,
    next_arrival,
    next_departure,
    next_trip,
)

PARALLEL_UPDATES = 0


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _trip_attrs(trip: Trip) -> dict[str, Any]:
    dates = trip.dates
    return {
        "start_date": dates[0].isoformat() if dates else None,
        "end_date": dates[1].isoformat() if dates else None,
        "timezone": trip.timezone,
    }


def _departure_attrs(data: TripsyData, leg: Transportation) -> dict[str, Any]:
    return {
        "name": leg.name,
        "type": leg.transportation_type,
        "carrier": leg.company,
        "number": leg.transport_number,
        "origin": leg.departure_description,
        "destination": leg.arrival_description,
        "terminal": leg.departure_terminal,
        "gate": leg.departure_gate,
        "seat": leg.seat_number,
        "local_time": _iso(leg.departure_local),
        "arrival": _iso(leg.arrival_at),
        "trip": data.trip_name(leg.trip),
    }


def _arrival_attrs(data: TripsyData, leg: Transportation) -> dict[str, Any]:
    return {
        "name": leg.name,
        "type": leg.transportation_type,
        "carrier": leg.company,
        "number": leg.transport_number,
        "origin": leg.departure_description,
        "destination": leg.arrival_description,
        "terminal": leg.arrival_terminal,
        "gate": leg.arrival_gate,
        "local_time": _iso(leg.arrival_local),
        "trip": data.trip_name(leg.trip),
    }


def _stay_attrs(data: TripsyData, stay: Hosting) -> dict[str, Any]:
    return {
        "check_in": _iso(stay.starts_local),
        "check_out": _iso(stay.ends_local),
        "address": stay.address,
        "trip": data.trip_name(stay.trip),
    }


@dataclass(frozen=True, kw_only=True)
class TripsySensorDescription[T](SensorEntityDescription):
    """Pick an item from the data, then its state and attributes."""

    item_fn: Callable[[TripsyData, datetime], T | None]
    value_fn: Callable[[T], str | datetime | None]
    attrs_fn: Callable[[TripsyData, T], dict[str, Any]]


SENSORS: tuple[TripsySensorDescription[Any], ...] = (
    TripsySensorDescription[Trip](
        key="current_trip",
        translation_key="current_trip",
        item_fn=current_trip,
        value_fn=lambda trip: trip.name,
        attrs_fn=lambda _data, trip: _trip_attrs(trip),
    ),
    TripsySensorDescription[Trip](
        key="next_trip",
        translation_key="next_trip",
        item_fn=next_trip,
        value_fn=lambda trip: trip.name,
        attrs_fn=lambda _data, trip: _trip_attrs(trip),
    ),
    TripsySensorDescription[Transportation](
        key="next_departure",
        translation_key="next_departure",
        device_class=SensorDeviceClass.TIMESTAMP,
        item_fn=next_departure,
        value_fn=lambda leg: leg.departure_at,
        attrs_fn=_departure_attrs,
    ),
    TripsySensorDescription[Transportation](
        key="next_arrival",
        translation_key="next_arrival",
        device_class=SensorDeviceClass.TIMESTAMP,
        item_fn=next_arrival,
        value_fn=lambda leg: leg.arrival_at,
        attrs_fn=_arrival_attrs,
    ),
    TripsySensorDescription[Hosting](
        key="current_stay",
        translation_key="current_stay",
        item_fn=current_stay,
        value_fn=lambda stay: stay.name,
        attrs_fn=_stay_attrs,
    ),
    TripsySensorDescription[Transportation](
        key="home_departure",
        translation_key="home_departure",
        device_class=SensorDeviceClass.TIMESTAMP,
        item_fn=home_departure,
        value_fn=lambda leg: leg.departure_at,
        attrs_fn=_departure_attrs,
    ),
    TripsySensorDescription[Transportation](
        key="home_arrival",
        translation_key="home_arrival",
        device_class=SensorDeviceClass.TIMESTAMP,
        item_fn=home_arrival,
        value_fn=lambda leg: leg.arrival_at,
        attrs_fn=_arrival_attrs,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TripsyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    async_add_entities(TripsySensor(entry.runtime_data, description) for description in SENSORS)


class TripsySensor(TripsyEntity, SensorEntity):
    """A sensor computed from the itinerary and the current time."""

    entity_description: TripsySensorDescription[Any]

    def __init__(
        self, coordinator: TripsyCoordinator, description: TripsySensorDescription[Any]
    ) -> None:
        """Create the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @callback
    def _async_update_from_data(self) -> None:
        """Pick the item once, then take the state and attributes from it."""
        data = self.coordinator.data
        item = self.entity_description.item_fn(data, dt_util.now())
        if item is None:
            self._attr_native_value = None
            self._attr_extra_state_attributes = {}
            return
        # Tripsy sends "" for blank fields, such as the name of most flights.
        self._attr_native_value = self.entity_description.value_fn(item) or None
        self._attr_extra_state_attributes = {
            key: None if value == "" else value
            for key, value in self.entity_description.attrs_fn(data, item).items()
        }
