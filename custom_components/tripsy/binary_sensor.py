"""Binary sensors for travelling and departure days."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import TripsyConfigEntry, TripsyCoordinator
from .entity import TripsyEntity
from .itinerary import TripsyData, away, current_trip, departure_today

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TripsyBinarySensorDescription(BinarySensorEntityDescription):
    """Compute on/off from the data and the time."""

    is_on_fn: Callable[[TripsyData, datetime], bool]


BINARY_SENSORS: tuple[TripsyBinarySensorDescription, ...] = (
    TripsyBinarySensorDescription(
        key="traveling",
        translation_key="traveling",
        is_on_fn=lambda data, now: current_trip(data, now) is not None,
    ),
    TripsyBinarySensorDescription(
        key="departure_today",
        translation_key="departure_today",
        is_on_fn=departure_today,
    ),
    TripsyBinarySensorDescription(
        key="away",
        translation_key="away",
        is_on_fn=away,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TripsyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    async_add_entities(
        TripsyBinarySensor(entry.runtime_data, description) for description in BINARY_SENSORS
    )


class TripsyBinarySensor(TripsyEntity, BinarySensorEntity):
    """A binary sensor computed from the itinerary and the current time."""

    entity_description: TripsyBinarySensorDescription

    def __init__(
        self, coordinator: TripsyCoordinator, description: TripsyBinarySensorDescription
    ) -> None:
        """Create the binary sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @callback
    def _async_update_from_data(self) -> None:
        """Compute the state from the data and the clock."""
        self._attr_is_on = self.entity_description.is_on_fn(self.coordinator.data, dt_util.now())
