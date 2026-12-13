"""Fetch the account's itinerary from Tripsy on an adaptive schedule."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from aiotripsy import (
    TripsyAuthenticationError,
    TripsyClient,
    TripsyConnectionError,
    TripsyError,
    TripsyForbiddenError,
    TripsyNotFoundError,
    TripsyRateLimitError,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER
from .itinerary import (
    KINDS,
    NORMAL_POLL,
    Kind,
    TripsyData,
    known_legs_and_stays,
    next_poll_interval,
    trips_to_sync,
    unfinished_trip_ids,
)

type TripsyConfigEntry = ConfigEntry[TripsyCoordinator]

# How long a part of a trip that keeps failing to update shows its last details.
# After that they are left out rather than shown stale without end.
KEEP_FAILED_DETAILS_FOR = timedelta(hours=6)

# Errors that mean the details are gone or no longer ours to show, such as a
# shared trip whose owner removed us. These are left out at once.
GONE = (TripsyForbiddenError, TripsyNotFoundError)


class Outcome(StrEnum):
    """What is shown instead of a part of a trip that failed to update."""

    SHOWING = "showing the last ones fetched"
    NOTHING_EARLIER = "there are none from before to show"
    LEFT_OUT = "leaving out the last ones fetched"


@dataclass(frozen=True, kw_only=True)
class Failure:
    """One part of a trip, such as its legs, that is failing to update."""

    since: datetime
    error: str  # the error's class and HTTP status, never its message
    earlier: tuple[Any, ...]  # the details fetched before it started failing
    outcome: Outcome


class _HasId(Protocol):
    @property
    def id(self) -> int: ...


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
        fresh: dict[Kind, list[Any]] = {kind: [] for kind in KINDS}
        kept: dict[Kind, list[Any]] = {kind: [] for kind in KINDS}
        failures: dict[tuple[int, str], Failure] = {}
        # Logged only once the poll completes, so an aborted poll that is retried
        # doesn't report the same changes twice.
        log: list[tuple[int, str, tuple[object, ...]]] = []
        try:
            trips = {trip.id: trip for trip in await self.client.async_get_trips()}
            legs, stays = known_legs_and_stays(previous, self._remembered())
            to_sync = trips_to_sync(trips.values(), now, unfinished_trip_ids(legs, stays, now))
            for trip in to_sync:
                await self._async_sync_trip(trip.id, now, previous, fresh, kept, failures, log)
        except TripsyAuthenticationError as err:
            raise ConfigEntryAuthFailed("Tripsy rejected the sign-in") from err
        except TripsyRateLimitError as err:
            raise UpdateFailed(
                f"Tripsy is rate limiting requests ({describe(err)})",
                retry_after=err.retry_after,
            ) from err
        except TripsyError as err:
            # Not chained: Home Assistant logs the chain, and a parse error's
            # message can quote Tripsy data.
            raise UpdateFailed(f"Could not update from Tripsy ({describe(err)})") from None

        # Only a completed poll replaces the failures, which forgets those that
        # recovered and those of trips no longer synced.
        self.failures = failures
        for level, msg, args in log:
            LOGGER.log(level, msg, *args)
        data = TripsyData(
            trips=trips,
            transportations=_merge(fresh["transportations"], kept["transportations"]),
            hostings=_merge(fresh["hostings"], kept["hostings"]),
            activities=_merge(fresh["activities"], kept["activities"]),
        )
        LOGGER.debug("Fetched %d trips and the details of %d", len(trips), len(to_sync))
        interval = next_poll_interval(data, now, self._remembered())
        if interval != self.update_interval:
            LOGGER.debug("Polling Tripsy every %s", interval)
        self.update_interval = interval
        return data

    def _remembered(self) -> list[Any]:
        """Return the earlier details of every failing part, shown or not.

        Their unfinished legs and stays keep a trip in sync and set the poll
        interval, so a trip synced only for a delayed flight home isn't dropped
        once its details stop being shown.
        """
        return [item for failure in self.failures.values() for item in failure.earlier]

    async def _async_sync_trip(
        self,
        trip_id: int,
        now: datetime,
        previous: TripsyData | None,
        fresh: dict[Kind, list[Any]],
        kept: dict[Kind, list[Any]],
        failures: dict[tuple[int, str], Failure],
        log: list[tuple[int, str, tuple[object, ...]]],
    ) -> None:
        """Fetch one trip's legs, stays and activities, coping with each that fails.

        A rejected sign-in or a rate limit fails the whole poll, whichever of the
        three requests saw it. Any other failure affects only its own part. If
        the details are gone or no longer ours (403 or 404), they are left out at
        once; otherwise the details fetched before the failure are shown for
        ``KEEP_FAILED_DETAILS_FOR`` and then left out. Before the first
        successful poll there is nothing to show, so an outage fails the poll and
        setup is retried.
        """
        fetchers: dict[Kind, Callable[[int], Awaitable[list[Any]]]] = {
            "transportations": self.client.async_get_transportations,
            "hostings": self.client.async_get_hostings,
            "activities": self.client.async_get_activities,
        }
        results = await asyncio.gather(
            *(fetchers[kind](trip_id) for kind in KINDS), return_exceptions=True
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
                    log.append(
                        (
                            logging.INFO,
                            "The %s of trip %s update from Tripsy again",
                            (kind, trip_id),
                        )
                    )
                continue
            if old is None:
                earlier = previous.of_trip(kind, trip_id) if previous is not None else ()
                since = now
            else:
                earlier, since = old.earlier, old.since
            if not earlier:
                outcome = Outcome.NOTHING_EARLIER
            elif isinstance(result, GONE) or now - since >= KEEP_FAILED_DETAILS_FOR:
                outcome = Outcome.LEFT_OUT
            else:
                outcome = Outcome.SHOWING
                kept[kind].extend(earlier)
            failure = Failure(since=since, error=describe(result), earlier=earlier, outcome=outcome)
            failures[key] = failure
            changed = old is None or (old.error, old.outcome) != (failure.error, failure.outcome)
            log.append(
                (
                    logging.WARNING if changed else logging.DEBUG,
                    "Could not update the %s of trip %s from Tripsy (%s); %s",
                    (kind, trip_id, failure.error, outcome.value),
                )
            )


def _merge[T: _HasId](fresh: list[T], kept: list[T]) -> tuple[T, ...]:
    """Combine items once each by ID, preferring the first fresh copy.

    Paging can list an item twice, and a leg can move between trips mid-poll or
    while one trip's fetch is failing.
    """
    by_id: dict[int, T] = {}
    for item in (*fresh, *kept):
        by_id.setdefault(item.id, item)
    return tuple(by_id.values())
