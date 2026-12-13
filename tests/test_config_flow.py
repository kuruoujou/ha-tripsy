"""Tests for signing in to Tripsy with OAuth and per-install client registration."""

from __future__ import annotations

import logging
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.tripsy.const import DOMAIN

from .common import (
    API_ME_URL,
    AUTHORIZE_URL,
    CLIENT_ID,
    REDIRECT_URI,
    REGISTER_URL,
    TOKEN_URL,
    USER_JSON,
    mock_config_entry,
)

pytestmark = pytest.mark.usefixtures("current_request_with_host")


@pytest.fixture(autouse=True)
def no_entry_setup() -> Generator[AsyncMock]:
    """Stop created entries from polling Tripsy during flow tests."""
    with patch("custom_components.tripsy.async_setup_entry", return_value=True) as mock:
        yield mock


def mock_registration(aioclient_mock: AiohttpClientMocker, client_id: str = CLIENT_ID) -> None:
    aioclient_mock.post(REGISTER_URL, status=201, json={"client_id": client_id})


def mock_token(aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "read",
        },
    )


def calls_to(aioclient_mock: AiohttpClientMocker, url: str) -> list[tuple[Any, ...]]:
    return [call for call in aioclient_mock.mock_calls if str(call[1]).startswith(url)]


async def start_and_authorize(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, result: Any
) -> dict[str, list[str]]:
    """Follow the external step: return the authorize URL's query, then hit the callback."""
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["url"].startswith(f"{AUTHORIZE_URL}?")
    query = parse_qs(urlparse(result["url"]).query)
    client = await hass_client_no_auth()
    response = await client.get(f"/auth/external/callback?code=abcd&state={query['state'][0]}")
    assert response.status == 200
    return query


async def test_full_flow_creates_entry(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    mock_registration(aioclient_mock)
    mock_token(aioclient_mock)
    aioclient_mock.get(API_ME_URL, json=USER_JSON)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    query = await start_and_authorize(hass, hass_client_no_auth, result)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["read"]

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test User"
    assert result["result"].unique_id == "1"
    token = result["data"]["token"]
    assert token["access_token"] == "access-1"
    assert token["client_id"] == CLIENT_ID

    token_call = calls_to(aioclient_mock, TOKEN_URL)[0]
    assert token_call[2]["client_id"] == CLIENT_ID
    assert "code_verifier" in token_call[2]
    assert "client_secret" not in token_call[2]
    me_call = calls_to(aioclient_mock, API_ME_URL)[0]
    assert me_call[3]["Authorization"] == "Bearer access-1"


async def test_registration_sends_this_installs_redirect_uri(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_registration(aioclient_mock)

    await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    body = calls_to(aioclient_mock, REGISTER_URL)[0][2]
    assert body["redirect_uris"] == [REDIRECT_URI]
    assert body["token_endpoint_auth_method"] == "none"


async def test_registered_client_is_reused_across_flows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict[str, Any]
) -> None:
    mock_registration(aioclient_mock)

    await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert len(calls_to(aioclient_mock, REGISTER_URL)) == 1
    assert hass_storage[f"{DOMAIN}.oauth_clients"]["data"] == {REDIRECT_URI: CLIENT_ID}


async def test_stored_client_is_used_without_registering(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict[str, Any]
) -> None:
    hass_storage[f"{DOMAIN}.oauth_clients"] = {
        "version": 1,
        "key": f"{DOMAIN}.oauth_clients",
        "data": {REDIRECT_URI: "stored-client"},
    }

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert calls_to(aioclient_mock, REGISTER_URL) == []
    assert parse_qs(urlparse(result["url"]).query)["client_id"] == ["stored-client"]


async def test_new_redirect_uri_registers_another_client(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_storage: dict[str, Any]
) -> None:
    hass_storage[f"{DOMAIN}.oauth_clients"] = {
        "version": 1,
        "key": f"{DOMAIN}.oauth_clients",
        "data": {"https://old.example/auth/external/callback": "old-client"},
    }
    mock_registration(aioclient_mock, "new-client")

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert parse_qs(urlparse(result["url"]).query)["client_id"] == ["new-client"]


async def test_registration_failure_aborts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(REGISTER_URL, status=503, text="down")

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_profile_failure_aborts(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    mock_registration(aioclient_mock)
    mock_token(aioclient_mock)
    aioclient_mock.get(API_ME_URL, status=500)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    await start_and_authorize(hass, hass_client_no_auth, result)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_same_account_twice_aborts(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    mock_config_entry().add_to_hass(hass)
    mock_registration(aioclient_mock)
    mock_token(aioclient_mock)
    aioclient_mock.get(API_ME_URL, json=USER_JSON)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    await start_and_authorize(hass, hass_client_no_auth, result)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def reauth(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    entry: MockConfigEntry,
) -> Any:
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await start_and_authorize(hass, hass_client_no_auth, result)
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def test_reauth_updates_token(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    mock_registration(aioclient_mock)
    mock_token(aioclient_mock)
    aioclient_mock.get(API_ME_URL, json=USER_JSON)

    result = await reauth(hass, hass_client_no_auth, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["token"]["access_token"] == "access-1"


async def test_reauth_with_another_account_aborts(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    entry = mock_config_entry()
    entry.add_to_hass(hass)
    mock_registration(aioclient_mock)
    mock_token(aioclient_mock)
    aioclient_mock.get(API_ME_URL, json={**USER_JSON, "id": 2})

    result = await reauth(hass, hass_client_no_auth, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["token"]["access_token"] == "old-access"


async def test_profile_errors_are_logged_without_tripsy_data(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A parse error quotes the value it couldn't read, here the user's email.
    caplog.set_level(logging.DEBUG)
    mock_registration(aioclient_mock)
    mock_token(aioclient_mock)
    aioclient_mock.get(API_ME_URL, json={**USER_JSON, "id": {"email": "jane@example.com"}})

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    await start_and_authorize(hass, hass_client_no_auth, result)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["reason"] == "cannot_connect"
    assert "Could not read the Tripsy profile (TripsyResponseError, field User.id)" in caplog.text
    assert "jane@example.com" not in caplog.text


async def test_registration_errors_are_logged_without_the_reply(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    aioclient_mock.post(REGISTER_URL, status=400, json={"error": "SENTINEL-reply"})

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert result["reason"] == "cannot_connect"
    assert "Could not register an OAuth client with Tripsy (" in caplog.text
    assert "SENTINEL-reply" not in caplog.text
