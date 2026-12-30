"""Config flow for Honeywell Lyric."""

from collections.abc import Mapping
import logging
from typing import Any, cast, override

from aiolyric import Lyric
from aiolyric.exceptions import LyricAuthenticationException, LyricException

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AccessTokenLyricClient, LyricLocalOAuth2Implementation, get_account_id
from .const import DOMAIN


class OAuth2FlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Config flow to handle Honeywell Lyric OAuth2 authentication."""

    DOMAIN = DOMAIN

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return logger."""
        return logging.getLogger(__name__)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    @override
    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create an oauth config entry or update existing entry for reauth."""
        # Until an entry has its account's ID instead of the domain, there is no
        # telling whether it is the account being added.
        if self.source != SOURCE_REAUTH and any(
            entry.unique_id == DOMAIN
            for entry in self._async_current_entries(include_ignore=False)
        ):
            return self.async_abort(reason="existing_entry_unidentified")

        lyric = Lyric(
            AccessTokenLyricClient(
                async_get_clientsession(self.hass), data["token"]["access_token"]
            ),
            cast(LyricLocalOAuth2Implementation, self.flow_impl).client_id,
        )
        try:
            await lyric.get_locations()
        except LyricAuthenticationException:
            return self.async_abort(reason="invalid_auth")
        except LyricException:
            return self.async_abort(reason="cannot_connect")

        if not lyric.locations:
            return self.async_abort(reason="no_locations")

        account_id = get_account_id(lyric)
        await self.async_set_unique_id(account_id or DOMAIN)

        if self.source != SOURCE_REAUTH:
            if account_id is None and self._async_current_entries(include_ignore=False):
                return self.async_abort(reason="unknown_account")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Lyric", data=data)

        reauth_entry = self._get_reauth_entry()
        if account_id is None:
            if reauth_entry.unique_id != DOMAIN:
                return self.async_abort(reason="unknown_account")
            return self.async_update_reload_and_abort(reauth_entry, data=data)
        if reauth_entry.unique_id == DOMAIN:
            self._abort_if_unique_id_configured()
        else:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
        return self.async_update_reload_and_abort(
            reauth_entry, unique_id=account_id, data=data
        )
