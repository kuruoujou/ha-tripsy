"""Fetch the account's itinerary from Tripsy on an adaptive schedule."""

from __future__ import annotations

import asyncio

from aiotripsy import (
    Activity,
    Hosting,
    Transportation,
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
        previous: TripsyData | None = self.data  # None until the first poll succeeds
        try:
            trips = {trip.id: trip for trip in await self.client.async_get_trips()}
            to_sync = trips_to_sync(trips.values(), now, previous)
            legs: list[Transportation] = []
            stays: list[Hosting] = []
            activities: list[Activity] = []
            for trip in to_sync:
                trip_legs, trip_stays, trip_activities = await self._async_trip_details(
                    trip.id, previous
                )
                legs.extend(trip_legs)
                stays.extend(trip_stays)
                activities.extend(trip_activities)
        except TripsyAuthenticationError as err:
            raise ConfigEntryAuthFailed("Tripsy rejected the sign-in") from err
        except TripsyRateLimitError as err:
            raise UpdateFailed(
                f"Tripsy is rate limiting requests: {err}", retry_after=err.retry_after
            ) from err
        except TripsyError as err:
            raise UpdateFailed(f"Could not update from Tripsy: {err}") from err

        data = TripsyData(
            trips=trips,
            transportations=tuple(legs),
            hostings=tuple(stays),
            activities=tuple(activities),
        )
        LOGGER.debug("Fetched %d trips and the details of %d", len(trips), len(to_sync))
        interval = next_poll_interval(data, now)
        if interval != self.update_interval:
            LOGGER.debug("Polling Tripsy every %s", interval)
        self.update_interval = interval
        return data

    async def _async_trip_details(
        self, trip_id: int, previous: TripsyData | None
    ) -> tuple[list[Transportation], list[Hosting], list[Activity]]:
        """Fetch one trip's details, or keep the last ones if only this trip fails.

        A rejected sign-in or a rate limit still fails the whole poll, and so
        does any error before the first successful poll.
        """
        try:
            legs, stays, activities = await asyncio.gather(
                self.client.async_get_transportations(trip_id),
                self.client.async_get_hostings(trip_id),
                self.client.async_get_activities(trip_id),
            )
        except TripsyAuthenticationError, TripsyRateLimitError:
            raise
        except TripsyError as err:
            if previous is None:
                raise
            LOGGER.warning(
                "Could not update trip %s from Tripsy, keeping its previous details: %s",
                trip_id,
                err,
            )
            return (
                [leg for leg in previous.transportations if leg.trip == trip_id],
                [stay for stay in previous.hostings if stay.trip == trip_id],
                [item for item in previous.activities if item.trip == trip_id],
            )
        return legs, stays, activities
