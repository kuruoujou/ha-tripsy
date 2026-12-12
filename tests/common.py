"""Constants and builders shared by the Tripsy tests."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.tripsy.const import DOMAIN

AUTHORIZE_URL = "https://my.tripsy.app/o/authorize/"
TOKEN_URL = "https://my.tripsy.app/o/token/"
REGISTER_URL = "https://my.tripsy.app/o/register/"
API_URL = "https://api.tripsy.app"
API_ME_URL = f"{API_URL}/v1/me"
REDIRECT_URI = "https://example.com/auth/external/callback"
CLIENT_ID = "dcr-client-1"
FIXTURES = Path(__file__).parent / "fixtures"

USER_JSON: dict[str, Any] = {
    "id": 1,
    "name": "Test User",
    "username": "testuser",
    "email": "test@example.com",
    "timezone": "America/New_York",
}


def mock_config_entry(*, pref_disable_polling: bool = False, **token: Any) -> MockConfigEntry:
    """Return an entry for user 1 holding a token issued to CLIENT_ID."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Test User",
        unique_id="1",
        pref_disable_polling=pref_disable_polling,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "token_type": "Bearer",
                "expires_in": 3600,
                "expires_at": time.time() + 365 * 86400,  # outlives any time jump in tests
                "client_id": CLIENT_ID,
                **token,
            },
        },
    )


def load_json(name: str) -> Any:
    """Load a JSON fixture from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())


def mock_tripsy_api(aioclient_mock: AiohttpClientMocker) -> None:
    """Serve the fixture account: trips 41 and 42 are in the sync window."""
    aioclient_mock.get(f"{API_URL}/v2/trips", params={"page": "1"}, json=load_json("trips.json"))
    for trip_id in (41, 42):
        for kind in ("transportations", "hostings", "activities"):
            name = f"{kind}_{trip_id}.json"
            body = load_json(name) if (FIXTURES / name).exists() else load_json("empty.json")
            aioclient_mock.get(
                f"{API_URL}/v2/trip/{trip_id}/{kind}", params={"page": "1"}, json=body
            )
