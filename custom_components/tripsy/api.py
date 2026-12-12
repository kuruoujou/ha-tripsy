"""Bridge Home Assistant's OAuth session to aiotripsy."""

from __future__ import annotations

import aiohttp
from aiotripsy import AbstractAuth, TripsyAuthenticationError, TripsyConnectionError
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session


class ConfigEntryAuth(AbstractAuth):
    """Supply a fresh access token from the config entry, refreshing it when needed."""

    def __init__(self, session: aiohttp.ClientSession, oauth_session: OAuth2Session) -> None:
        """Wrap the entry's OAuth session."""
        super().__init__(session)
        self._oauth_session = oauth_session

    async def async_get_access_token(self) -> str:
        """Return a valid access token, mapping refresh failures to aiotripsy errors."""
        try:
            await self._oauth_session.async_ensure_token_valid()
        except OAuth2TokenRequestReauthError as err:
            raise TripsyAuthenticationError("Tripsy rejected the refresh token") from err
        except aiohttp.ClientError as err:
            raise TripsyConnectionError("Could not refresh the Tripsy token") from err
        return str(self._oauth_session.token["access_token"])


class AccessTokenAuth(AbstractAuth):
    """Use one access token as-is, for the sign-in flow before an entry exists."""

    def __init__(self, session: aiohttp.ClientSession, access_token: str) -> None:
        """Hold the token."""
        super().__init__(session)
        self._access_token = access_token

    async def async_get_access_token(self) -> str:
        """Return the token."""
        return self._access_token
