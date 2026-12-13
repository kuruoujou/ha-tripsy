"""Diagnostics with tokens and personal details removed.

Itinerary items keep only the fields in ``KEEP``: IDs, flags, dates and times,
time zones and types. Every other field is redacted, including any field a
future aiotripsy adds, so nothing new leaks by default. Empty values stay
visible, because "this was missing" often explains a bug.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .coordinator import Failure, TripsyConfigEntry

ENTRY_TO_REDACT = {"token", "title", "unique_id"}

KEEP = frozenset(
    {
        *("id", "trip", "hidden", "has_dates", "all_day", "checked", "automatic_updates"),
        *("starts_at", "ends_at", "departure_at", "arrival_at", "number_of_days"),
        *("timezone", "departure_timezone", "arrival_timezone"),
        *("transportation_type", "activity_type", "period"),
        *("collaborators_count", "created_at", "updated_at"),
    }
)


def _kept(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value


def _redact_item(item: Any) -> dict[str, Any]:
    return {
        name: _kept(value) if name in KEEP or value in (None, "", []) else REDACTED
        for name, value in asdict(item).items()
    }


def _failing_trips(failures: dict[tuple[int, str], Failure]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for (trip_id, kind), failure in sorted(failures.items()):
        result.setdefault(str(trip_id), {})[kind] = {
            "since": dt_util.as_utc(failure.since).isoformat(),
            "error": failure.error,
            "showing_last_fetched": failure.showing_last_fetched,
        }
    return result


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TripsyConfigEntry
) -> dict[str, Any]:
    """Return redacted entry data and the latest itinerary snapshot."""
    coordinator = entry.runtime_data
    data = coordinator.data
    interval = coordinator.update_interval
    return {
        "entry": async_redact_data(entry.as_dict(), ENTRY_TO_REDACT),
        "update_interval_seconds": interval.total_seconds() if interval else None,
        "last_update_success": coordinator.last_update_success,
        "failing_trips": _failing_trips(coordinator.failures),
        "data": {
            "trips": {str(trip_id): _redact_item(trip) for trip_id, trip in data.trips.items()},
            "transportations": [_redact_item(leg) for leg in data.transportations],
            "hostings": [_redact_item(stay) for stay in data.hostings],
            "activities": [_redact_item(item) for item in data.activities],
        },
    }
