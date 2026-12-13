"""Fetch the account's itinerary from Tripsy on an adaptive schedule."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from aiotripsy import (
    Activity,
    Hosting,
    Transportation,
    TripsyAuthenticationError,
    TripsyClient,
    TripsyConnectionError,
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
        # When each trip that is failing to update first failed.
        self.failing_since: dict[int, datetime] = {}

    async def _async_update_data(self) -> TripsyData:
        now = dt_util.now()
        previous: TripsyData | None = self.data  # None until the first poll succeeds
        fresh, kept = _Details(), _Details()
        try:
            trips = {trip.id: trip for trip in await self.client.async_get_trips()}
            to_sync = trips_to_sync(trips.values(), now, previous)
            for trip in to_sync:
                await self._async_sync_trip(trip.id, now, previous, fresh, kept)
        except TripsyAuthenticationError as err:
            raise ConfigEntryAuthFailed("Tripsy rejected the sign-in") from err
        except TripsyRateLimitError as err:
            raise UpdateFailed(
                f"Tripsy is rate limiting requests: {err}", retry_after=err.retry_after
            ) from err
        except TripsyError as err:
            raise UpdateFailed(f"Could not update from Tripsy: {err}") from err

        synced = {trip.id for trip in to_sync}
        self.failing_since = {k: v for k, v in self.failing_since.items() if k in synced}
        data = TripsyData(
            trips=trips,
            transportations=_merge(fresh.transportations, kept.transportations),
            hostings=_merge(fresh.hostings, kept.hostings),
            activities=_merge(fresh.activities, kept.activities),
        )
        LOGGER.debug("Fetched %d trips and the details of %d", len(trips), len(to_sync))
        interval = next_poll_interval(data, now)
        if interval != self.update_interval:
            LOGGER.debug("Polling Tripsy every %s", interval)
        self.update_interval = interval
        return data

    async def _async_sync_trip(
        self,
        trip_id: int,
        now: datetime,
        previous: TripsyData | None,
        fresh: _Details,
        kept: _Details,
    ) -> None:
        """Fetch one trip's legs, stays and activities, coping with each that fails.

        A rejected sign-in or a rate limit fails the whole poll, whichever of the
        three requests saw it. Otherwise only the part that failed is affected:
        after an outage it keeps the details from the last poll, and after an
        unusable reply it is left out, so bad data doesn't freeze it forever.
        Before the first successful poll there is nothing to keep, so an outage
        fails the poll and setup is retried.
        """
        legs, stays, activities = await asyncio.gather(
            self.client.async_get_transportations(trip_id),
            self.client.async_get_hostings(trip_id),
            self.client.async_get_activities(trip_id),
            return_exceptions=True,
        )
        errors = [r for r in (legs, stays, activities) if isinstance(r, BaseException)]
        for fatal in (TripsyAuthenticationError, TripsyRateLimitError):
            for err in errors:
                if isinstance(err, fatal):
                    raise err
        for err in errors:
            if not isinstance(err, TripsyError):
                raise err
            if previous is None and isinstance(err, TripsyConnectionError):
                raise err

        kept_before = kept.count()
        _use(
            legs,
            previous.transportations if previous else (),
            trip_id,
            fresh.transportations,
            kept.transportations,
        )
        _use(stays, previous.hostings if previous else (), trip_id, fresh.hostings, kept.hostings)
        _use(
            activities,
            previous.activities if previous else (),
            trip_id,
            fresh.activities,
            kept.activities,
        )

        if not errors:
            if self.failing_since.pop(trip_id, None) is not None:
                LOGGER.info("Trip %s updates from Tripsy again", trip_id)
            return
        outcome = (
            "keeping the details from an earlier poll"
            if kept.count() > kept_before
            else "leaving out the details that failed"
        )
        first_failure = trip_id not in self.failing_since
        self.failing_since.setdefault(trip_id, now)
        LOGGER.log(
            logging.WARNING if first_failure else logging.DEBUG,
            "Could not update trip %s from Tripsy, %s: %s",
            trip_id,
            outcome,
            "; ".join(str(err) for err in errors),
        )


@dataclass
class _Details:
    transportations: list[Transportation] = field(default_factory=list)
    hostings: list[Hosting] = field(default_factory=list)
    activities: list[Activity] = field(default_factory=list)

    def count(self) -> int:
        return len(self.transportations) + len(self.hostings) + len(self.activities)


def _use[T: (Transportation, Hosting, Activity)](
    result: list[T] | BaseException,
    earlier: Iterable[T],
    trip_id: int,
    fresh: list[T],
    kept: list[T],
) -> None:
    """Add a fresh result, or after an outage the trip's items from the last poll."""
    if not isinstance(result, BaseException):
        fresh.extend(result)
    elif isinstance(result, TripsyConnectionError):
        kept.extend(item for item in earlier if item.trip == trip_id)


def _merge[T: (Transportation, Hosting, Activity)](fresh: list[T], kept: list[T]) -> tuple[T, ...]:
    """Combine fresh and kept items; a fresh copy wins, such as for a leg that moved trip."""
    seen: set[int] = {item.id for item in fresh}
    return tuple(fresh + [item for item in kept if item.id not in seen])
