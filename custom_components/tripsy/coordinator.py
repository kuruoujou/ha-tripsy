"""Fetch the account's itinerary from Tripsy on an adaptive schedule."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from aiotripsy import (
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
from .itinerary import (
    NORMAL_POLL,
    TripsyData,
    next_poll_interval,
    trips_to_sync,
    unfinished_trip_ids,
)

type TripsyConfigEntry = ConfigEntry[TripsyCoordinator]

# A trip's details, by the name of the TripsyData field that holds them.
KINDS = ("transportations", "hostings", "activities")

# How long a part of a trip that keeps failing to update shows its last details.
# After that they are left out rather than shown stale without end.
KEEP_FAILED_DETAILS_FOR = timedelta(hours=6)


@dataclass(frozen=True, kw_only=True)
class Failure:
    """One part of a trip, such as its legs, that is failing to update."""

    since: datetime
    error: str  # the error's class and HTTP status, never its message
    earlier: tuple[Any, ...]  # the details fetched before it started failing
    outcome: str  # what the user sees instead

    @property
    def showing_last_fetched(self) -> bool:
        """Whether the earlier details are still shown."""
        return self.outcome == SHOWING


SHOWING = "showing the last ones fetched"
NOTHING_EARLIER = "there are none from before to show"
EXPIRED = "no longer showing the last ones fetched"


def describe(err: BaseException) -> str:
    """Name an error without its message, which can quote Tripsy data."""
    status = getattr(err, "status", None)
    return f"{type(err).__name__}, HTTP {status}" if status else type(err).__name__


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
        # Parts of trips failing to update, by trip ID and kind.
        self.failures: dict[tuple[int, str], Failure] = {}

    async def _async_update_data(self) -> TripsyData:
        now = dt_util.now()
        previous: TripsyData | None = self.data  # None until the first poll succeeds
        fresh: dict[str, list[Any]] = {kind: [] for kind in KINDS}
        kept: dict[str, list[Any]] = {kind: [] for kind in KINDS}
        failures: dict[tuple[int, str], Failure] = {}
        try:
            trips = {trip.id: trip for trip in await self.client.async_get_trips()}
            to_sync = trips_to_sync(trips.values(), now, self._unfinished_trip_ids(previous, now))
            for trip in to_sync:
                await self._async_sync_trip(trip.id, now, previous, fresh, kept, failures)
        except TripsyAuthenticationError as err:
            raise ConfigEntryAuthFailed("Tripsy rejected the sign-in") from err
        except TripsyRateLimitError as err:
            raise UpdateFailed(
                f"Tripsy is rate limiting requests ({describe(err)})",
                retry_after=err.retry_after,
            ) from err
        except TripsyError as err:
            LOGGER.debug("Could not update from Tripsy: %s", err)
            raise UpdateFailed(f"Could not update from Tripsy ({describe(err)})") from err

        # Only a completed poll replaces the failures, which forgets those that
        # recovered and those of trips no longer synced.
        self.failures = failures
        data = TripsyData(
            trips=trips,
            transportations=_merge(fresh["transportations"], kept["transportations"]),
            hostings=_merge(fresh["hostings"], kept["hostings"]),
            activities=_merge(fresh["activities"], kept["activities"]),
        )
        LOGGER.debug("Fetched %d trips and the details of %d", len(trips), len(to_sync))
        interval = next_poll_interval(data, now)
        if interval != self.update_interval:
            LOGGER.debug("Polling Tripsy every %s", interval)
        self.update_interval = interval
        return data

    def _unfinished_trip_ids(self, previous: TripsyData | None, now: datetime) -> set[int]:
        """Trips with a leg or stay under way in the last poll or in a failing part.

        Remembering a failing part's details here means a trip kept in sync only
        by an unfinished leg isn't dropped once those details stop being shown.
        """
        remembered = [item for failure in self.failures.values() for item in failure.earlier]
        ids = unfinished_trip_ids(
            (item for item in remembered if isinstance(item, Transportation)),
            (item for item in remembered if isinstance(item, Hosting)),
            now,
        )
        if previous is not None:
            ids |= previous.unfinished_trip_ids(now)
        return ids

    async def _async_sync_trip(
        self,
        trip_id: int,
        now: datetime,
        previous: TripsyData | None,
        fresh: dict[str, list[Any]],
        kept: dict[str, list[Any]],
        failures: dict[tuple[int, str], Failure],
    ) -> None:
        """Fetch one trip's legs, stays and activities, coping with each that fails.

        A rejected sign-in or a rate limit fails the whole poll, whichever of the
        three requests saw it. Any other failure affects only its own part, which
        shows the details fetched before it failed for ``KEEP_FAILED_DETAILS_FOR``
        and is then left out. Before the first successful poll there is nothing to
        show, so an outage fails the poll and setup is retried.
        """
        results = await asyncio.gather(
            self.client.async_get_transportations(trip_id),
            self.client.async_get_hostings(trip_id),
            self.client.async_get_activities(trip_id),
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        for fatal in (TripsyAuthenticationError, TripsyRateLimitError):
            for err in errors:
                if isinstance(err, fatal):
                    raise err
        for err in errors:
            if not isinstance(err, TripsyError):
                raise err
            if previous is None and isinstance(err, TripsyConnectionError):
                raise err

        for kind, result in zip(KINDS, results, strict=True):
            key = (trip_id, kind)
            old = self.failures.get(key)
            if not isinstance(result, BaseException):
                fresh[kind].extend(result)
                if old is not None:
                    LOGGER.info("The %s of trip %s update from Tripsy again", kind, trip_id)
                continue
            if old is None:
                earlier = previous.of_trip(kind, trip_id) if previous is not None else ()
                since = now
            else:
                earlier, since = old.earlier, old.since
            if not earlier:
                outcome = NOTHING_EARLIER
            elif now - since < KEEP_FAILED_DETAILS_FOR:
                outcome = SHOWING
                kept[kind].extend(earlier)
            else:
                outcome = EXPIRED
            failure = Failure(since=since, error=describe(result), earlier=earlier, outcome=outcome)
            failures[key] = failure
            if old is None or (old.error, old.outcome) != (failure.error, failure.outcome):
                LOGGER.warning(
                    "Could not update the %s of trip %s from Tripsy (%s); %s",
                    kind,
                    trip_id,
                    failure.error,
                    outcome,
                )
            LOGGER.debug(
                "Could not update the %s of trip %s from Tripsy: %s", kind, trip_id, result
            )


def _merge[T](fresh: list[T], kept: list[T]) -> tuple[T, ...]:
    """Combine items once each by ID, preferring the first fresh copy.

    Paging can list an item twice, and a leg can move between trips mid-poll or
    while one trip's fetch is failing.
    """
    by_id: dict[int, T] = {}
    for item in (*fresh, *kept):
        by_id.setdefault(item.id, item)  # type: ignore[attr-defined]
    return tuple(by_id.values())
