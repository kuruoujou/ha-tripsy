"""OAuth 2 for Tripsy, with no client set up in advance.

Tripsy offers open dynamic client registration, so each Home Assistant install
registers its own public client (PKCE, no secret) the first time someone signs
in. The ``client_id`` is stored per redirect URI, because the redirect URI is
fixed at registration and differs between installs with and without My Home
Assistant.

A refresh token only works with the client that issued it. Each token therefore
carries its ``client_id``, so refreshing keeps working even if a later sign-in
registers a different client.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

from aiotripsy import (
    OAUTH_AUTHORIZE_URL,
    OAUTH_TOKEN_URL,
    async_register_client,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestConnectionError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    LocalOAuth2Implementation,
    LocalOAuth2ImplementationWithPkce,
    async_register_implementation,
)
from homeassistant.helpers.storage import Store

from .const import DOMAIN, OAUTH_CLIENT_NAME, OAUTH_SCOPE

STORAGE_KEY = f"{DOMAIN}.oauth_clients"
STORAGE_VERSION = 1


class TripsyOAuth2Implementation(LocalOAuth2ImplementationWithPkce):
    """PKCE implementation whose client is registered on first use."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the implementation; no network access happens here."""
        super().__init__(
            hass,
            DOMAIN,
            client_id="",
            authorize_url=OAUTH_AUTHORIZE_URL,
            token_url=OAUTH_TOKEN_URL,
        )
        self._store: Store[dict[str, str]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._clients: dict[str, str] | None = None
        self._lock = asyncio.Lock()

    @property
    def name(self) -> str:
        """Name shown if Home Assistant asks which sign-in to use."""
        return "Tripsy"

    @property
    def extra_authorize_data(self) -> dict[str, Any]:
        """Add the scope to PKCE's code challenge."""
        return {"scope": OAUTH_SCOPE, **super().extra_authorize_data}

    async def async_client_id(self, redirect_uri: str) -> str:
        """Return the client registered for ``redirect_uri``, registering it if needed.

        Raises ``aiotripsy.TripsyError`` if registration fails.
        """
        async with self._lock:
            if self._clients is None:
                self._clients = await self._store.async_load() or {}
            if (client_id := self._clients.get(redirect_uri)) is None:
                client_id = await async_register_client(
                    async_get_clientsession(self.hass),
                    client_name=OAUTH_CLIENT_NAME,
                    redirect_uris=[redirect_uri],
                )
                self._clients[redirect_uri] = client_id
                await self._store.async_save(self._clients)
            return client_id

    async def async_generate_authorize_url(self, flow_id: str) -> str:
        """Make sure this install has a client, then build the authorize URL."""
        self.client_id = await self.async_client_id(self.redirect_uri)
        return await super().async_generate_authorize_url(flow_id)

    async def async_resolve_external_data(self, external_data: Any) -> dict[str, Any]:
        """Exchange the code with the client used to authorize, and remember that client."""
        redirect_uri = external_data["state"]["redirect_uri"]
        client_id = await self.async_client_id(redirect_uri)
        token = await self._async_token_request(
            client_id,
            {
                "grant_type": "authorization_code",
                "code": external_data["code"],
                "redirect_uri": redirect_uri,
                **self.extra_token_resolve_data,
            },
        )
        return {**token, "client_id": client_id}

    async def _async_refresh_token(self, token: dict[str, Any]) -> dict[str, Any]:
        """Refresh with the client that issued ``token``."""
        new_token = await self._async_token_request(
            token["client_id"],
            {"grant_type": "refresh_token", "refresh_token": token["refresh_token"]},
        )
        # Mirrors the check in Home Assistant's LocalOAuth2Implementation._async_refresh_token.
        if not new_token.get("access_token"):
            raise OAuth2TokenRequestConnectionError(domain=DOMAIN)
        return {**token, **new_token}

    async def _async_token_request(self, client_id: str, data: dict[str, Any]) -> dict[str, Any]:
        # Reuse Home Assistant's token request and error mapping for a given client,
        # without changing shared state that a concurrent refresh might read.
        # LocalOAuth2Implementation._token_request is private, so a Home Assistant
        # release can change it; the sign-in and refresh tests call it for real.
        for_client = LocalOAuth2Implementation(
            self.hass, DOMAIN, client_id, "", self.authorize_url, self.token_url
        )
        return cast(dict[str, Any], await for_client._token_request(data))


def async_ensure_implementation(hass: HomeAssistant) -> TripsyOAuth2Implementation:
    """Register the implementation once per Home Assistant run and return it.

    Home Assistant only finds an implementation that has been registered, so this
    must run before setting up an entry and before a sign-in flow, which can start
    without the integration being set up.
    """
    domain_data: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    if (implementation := domain_data.get("oauth")) is None:
        implementation = domain_data["oauth"] = TripsyOAuth2Implementation(hass)
        async_register_implementation(hass, DOMAIN, implementation)
    return cast(TripsyOAuth2Implementation, implementation)
