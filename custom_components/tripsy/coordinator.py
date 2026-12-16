"""Fetch the account's itinerary from Tripsy on an adaptive schedule."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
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
from .errors import describe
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
# shared trip whose owner removed us. These are left out at once and stay left
# out until the part updates again.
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
    error: str  # from describe(), never the error's message
    earlier: tuple[Any, ...]  # the details fetched before it started failing
    outcome: Outcome
    gone: bool  # a 403 or 404 since it started failing


type FailureKey = tuple[int, Kind]
type LogLine = tuple[int, str, tuple[object, ...]]


class _HasId(Protocol):
    @property
    def id(self) -> int: ...


@dataclass
class _Poll:
    """What one poll gathers. Nothing here takes effect unless the poll completes."""

    now: datetime
    previous: TripsyData | None  # None until the first poll succeeds
    fresh: dict[Kind, list[Any]] = field(default_factory=lambda: {k: [] for k in KINDS})
    kept: dict[Kind, list[Any]] = field(default_factory=lambda: {k: [] for k in KINDS})
    failures: dict[FailureKey, Failure] = field(default_factory=dict)
    # Logged only once the poll completes, so an aborted poll that is retried
    # doesn't report the same changes twice.
    log: list[LogLine] = field(default_factory=list)

    def details(self, kind: Kind) -> tuple[Any, ...]:
        """Fresh items of ``kind``, then kept ones, each ID once."""
        return _merge(self.fresh[kind], self.kept[kind])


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
        # Parts of trips failing to update.
        self.failures: dict[FailureKey, Failure] = {}

    async def _async_update_data(self) -> TripsyData:
        poll = _Poll(now=dt_util.now(), previous=self.data)
        # Every error is raised without its chain: Home Assistant logs the chain,
        # and aiotripsy's messages can quote Tripsy data.
        try:
            trips = {trip.id: trip for trip in await self.client.async_get_trips()}
            legs, stays = known_legs_and_stays(poll.previous, remembered=self._remembered())
            unfinished = unfinished_trip_ids(legs, stays, poll.now)
            to_sync = trips_to_sync(trips.values(), poll.now, unfinished)
            for trip in to_sync:
                await self._async_sync_trip(trip.id, poll)
        except TripsyAuthenticationError:
            raise ConfigEntryAuthFailed("Tripsy rejected the sign-in") from None
        except TripsyRateLimitError as err:
            raise UpdateFailed(
                f"Tripsy is rate limiting requests ({describe(err)})",
                retry_after=err.retry_after,
            ) from None
        except TripsyError as err:
            raise UpdateFailed(f"Could not update from Tripsy ({describe(err)})") from None

        # Commit: replacing the failures forgets those that recovered and those
        # of trips no longer synced.
        self.failures = poll.failures
        for level, msg, args in poll.log:
            LOGGER.log(level, msg, *args)
        data = TripsyData(
            trips=trips,
            transportations=poll.details("transportations"),
            hostings=poll.details("hostings"),
            activities=poll.details("activities"),
            account_id=_account_id(self.config_entry.unique_id),
        )
        LOGGER.debug("Fetched %d trips and the details of %d", len(trips), len(to_sync))
        # Parts we lost access to don't count: polling them every few minutes
        # would only repeat the 403s.
        interval = next_poll_interval(data, poll.now, remembered=self._remembered(gone=False))
        if interval != self.update_interval:
            LOGGER.debug("Polling Tripsy every %s", interval)
        self.update_interval = interval
        return data

    def _remembered(self, *, gone: bool = True) -> list[Any]:
        """Return the earlier details of failing parts, shown or not.

        Their unfinished legs and stays keep a trip in sync and set the poll
        interval, so a trip synced only for a delayed flight home isn't dropped
        once its details stop being shown. ``gone=False`` skips parts that
        returned 403 or 404.
        """
        return [
            item
            for failure in self.failures.values()
            if gone or not failure.gone
            for item in failure.earlier
        ]

    async def _async_sync_trip(self, trip_id: int, poll: _Poll) -> None:
        """Fetch one trip's legs, stays and activities, coping with each that fails.

        A rejected sign-in or a rate limit fails the whole poll, whichever of the
        three requests saw it. Any other failure affects only its own part. If
        the details are gone or no longer ours (403 or 404), they are left out
        until the part updates again; otherwise the details fetched before the
        failure are shown for ``KEEP_FAILED_DETAILS_FOR`` and then left out.
        Before the first successful poll there is nothing to show, so an outage
        fails the poll and setup is retried.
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
            if poll.previous is None and isinstance(err, TripsyConnectionError):
                raise err

        for kind, result in zip(KINDS, results, strict=True):
            if isinstance(result, BaseException):
                self._record_failure(trip_id, kind, result, poll)
                continue
            poll.fresh[kind].extend(result)
            if (trip_id, kind) in self.failures:
                poll.log.append(
                    (logging.INFO, "The %s of trip %s update from Tripsy again", (kind, trip_id))
                )

    def _record_failure(self, trip_id: int, kind: Kind, err: BaseException, poll: _Poll) -> None:
        """Decide what to show for a part that failed, and note what changed."""
        old = self.failures.get((trip_id, kind))
        if old is None:
            previous = poll.previous
            earlier = previous.of_trip(kind, trip_id) if previous is not None else ()
            since, gone = poll.now, False
        else:
            earlier, since, gone = old.earlier, old.since, old.gone
        gone = gone or isinstance(err, GONE)
        if not earlier:
            outcome = Outcome.NOTHING_EARLIER
        elif gone or poll.now - since >= KEEP_FAILED_DETAILS_FOR:
            outcome = Outcome.LEFT_OUT
        else:
            outcome = Outcome.SHOWING
            poll.kept[kind].extend(earlier)
        failure = Failure(
            since=since, error=describe(err), earlier=earlier, outcome=outcome, gone=gone
        )
        poll.failures[(trip_id, kind)] = failure
        changed = old is None or (old.error, old.outcome) != (failure.error, failure.outcome)
        poll.log.append(
            (
                logging.WARNING if changed else logging.DEBUG,
                "Could not update the %s of trip %s from Tripsy (%s); %s",
                (kind, trip_id, failure.error, outcome.value),
            )
        )


def _account_id(unique_id: str | None) -> int | None:
    """Return the Tripsy user ID the entry was set up with (its unique ID)."""
    return int(unique_id) if unique_id is not None and unique_id.isdigit() else None


def _merge[T: _HasId](fresh: list[T], kept: list[T]) -> tuple[T, ...]:
    """Combine items once each by ID, preferring the first fresh copy.

    Paging can list an item twice, and a leg can move between trips mid-poll or
    while one trip's fetch is failing.
    """
    by_id: dict[int, T] = {}
    for item in (*fresh, *kept):
        by_id.setdefault(item.id, item)
    return tuple(by_id.values())
