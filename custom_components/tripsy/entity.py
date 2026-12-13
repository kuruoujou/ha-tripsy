"""Base entity for Tripsy."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TripsyCoordinator

# States depend on the clock as well as the data, such as when a flight departs.
# Recompute them every minute between polls; unchanged states are not rewritten.
CLOCK_REFRESH = timedelta(minutes=1)


class TripsyEntity(CoordinatorEntity[TripsyCoordinator]):
    """An entity on the account's Tripsy service device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TripsyCoordinator, key: str) -> None:
        """Tie the entity to the account."""
        super().__init__(coordinator)
        account_id = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{account_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(account_id))},
            name="Tripsy",
            manufacturer="Tripsy",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://my.tripsy.app",
        )

    @callback
    def _async_update_from_data(self) -> None:
        """Recompute cached state from the data and the clock before it is written.

        Entities whose state and attributes come from the same item compute both
        here, from one reading of the clock, so they can't describe different items.
        """

    async def async_added_to_hass(self) -> None:
        """Compute the first state, then also refresh on the clock."""
        self._async_update_from_data()
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_clock_tick, CLOCK_REFRESH)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self._async_update_from_data()
        super()._handle_coordinator_update()

    @callback
    def _async_clock_tick(self, _now: datetime) -> None:
        self._async_update_from_data()
        self.async_write_ha_state()
