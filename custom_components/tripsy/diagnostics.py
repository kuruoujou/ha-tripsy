"""Diagnostics with tokens and personal details removed."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import TripsyConfigEntry

TO_REDACT = {
    "token",
    "title",
    "email",
    "owner",
    "guests",
    "notes",
    "photo_url",
    "provider_reservation_code",
    "provider_reservation_description",
    "provider_location_url",
    "provider_url",
    "apple_maps_id",
    "departure_apple_maps_id",
    "arrival_apple_maps_id",
    "google_places_id",
    "address",
    "departure_address",
    "arrival_address",
    "latitude",
    "longitude",
    "departure_latitude",
    "departure_longitude",
    "arrival_latitude",
    "arrival_longitude",
    "phone",
    "website",
    "room_number",
    "seat_number",
    "description",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TripsyConfigEntry
) -> dict[str, Any]:
    """Return redacted entry data and the latest itinerary snapshot."""
    coordinator = entry.runtime_data
    data = coordinator.data
    interval = coordinator.update_interval
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "update_interval_seconds": interval.total_seconds() if interval else None,
        "last_update_success": coordinator.last_update_success,
        "data": async_redact_data(
            {
                "trips": {str(trip_id): asdict(trip) for trip_id, trip in data.trips.items()},
                "transportations": [asdict(leg) for leg in data.transportations],
                "hostings": [asdict(stay) for stay in data.hostings],
                "activities": [asdict(item) for item in data.activities],
            },
            TO_REDACT,
        ),
    }
