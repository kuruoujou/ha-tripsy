"""Fetch the account's itinerary from Tripsy on an adaptive schedule."""

from __future__ import annotations

import asyncio

from aiotripsy import (
    TripsyAuthenticationError,
    TripsyClient,
    TripsyError,
    TripsyRateLimitError,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER
from .itinerary import NORMAL_POLL, TripsyData, next_poll_interval, trips_to_sync

type TripsyConfigEntry = ConfigEntry[TripsyCoordinator]


class TripsyCoordinator(DataUpdateCoordinator[TripsyData]):
    """Poll all trips, then the legs, stays and activities of nearby trips.

    Each poll fetches everything again rather than using ``updatedSince``. An
    incremental sync would need extra requests for deletions, so for the handful
    of trips in range a full fetch makes fewer calls.
    """

    config_entry: TripsyConfigEntry

    def __init__(self, hass: HomeAssistant, entry: TripsyConfigEntry, client: TripsyClient) -> None:
        """Create the coordinator."""
        super().__init__(hass, LOGGER, config_entry=entry, name=DOMAIN, update_interval=NORMAL_POLL)
        self.client = client

    async def _async_update_data(self) -> TripsyData:
        now = dt_util.now()
        try:
            trips = await self.client.async_get_trips()
            data = TripsyData(
                trips={trip.id: trip for trip in trips},
                transportations=[],
                hostings=[],
                activities=[],
            )
            for trip in trips_to_sync(trips, now):
                legs, stays, activities = await asyncio.gather(
                    self.client.async_get_transportations(trip.id),
                    self.client.async_get_hostings(trip.id),
                    self.client.async_get_activities(trip.id),
                )
                data.transportations.extend(legs)
                data.hostings.extend(stays)
                data.activities.extend(activities)
        except TripsyAuthenticationError as err:
            raise ConfigEntryAuthFailed("Tripsy rejected the sign-in") from err
        except TripsyRateLimitError as err:
            raise UpdateFailed(
                f"Tripsy is rate limiting requests: {err}", retry_after=err.retry_after
            ) from err
        except TripsyError as err:
            raise UpdateFailed(f"Could not update from Tripsy: {err}") from err

        self.update_interval = next_poll_interval(data, now)
        return data
