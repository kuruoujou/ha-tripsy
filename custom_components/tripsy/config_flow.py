"""Config flow: sign in to Tripsy with OAuth."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from aiotripsy import TripsyClient, TripsyError
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler

from .api import AccessTokenAuth
from .const import DOMAIN, LOGGER
from .errors import describe
from .oauth import async_ensure_implementation


class TripsyFlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Sign in, or sign in again after Tripsy rejects the stored token."""

    DOMAIN = DOMAIN
    VERSION = 1

    @property
    def logger(self) -> logging.Logger:
        """Logger used by the OAuth helper."""
        return LOGGER

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Start sign-in."""
        # Registers Tripsy's sign-in with Home Assistant; needed after every restart.
        async_ensure_implementation(self.hass)
        return await super().async_step_user(user_input)

    async def async_step_auth(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Send the user to Tripsy, aborting if this install can't get a client."""
        try:
            return await super().async_step_auth(user_input)
        except TripsyError as err:
            LOGGER.error("Could not register an OAuth client with Tripsy (%s)", describe(err))
            return self.async_abort(reason="cannot_connect")

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start signing in again."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before sending the user to Tripsy."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Identify the account, then create or update its entry."""
        client = TripsyClient(
            AccessTokenAuth(async_get_clientsession(self.hass), data["token"]["access_token"])
        )
        try:
            user = await client.async_get_me()
        except TripsyError as err:
            LOGGER.error("Could not read the Tripsy profile (%s)", describe(err))
            return self.async_abort(reason="cannot_connect")

        await self.async_set_unique_id(str(user.id))
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)

        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=user.name or user.username or "Tripsy", data=data)
