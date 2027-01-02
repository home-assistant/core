"""Config flow for Hisense ConnectLife."""

import logging
from typing import override

import jwt
from jwt import InvalidTokenError

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import config_entry_oauth2_flow

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class OAuth2FlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Config flow to handle Hisense ConnectLife OAuth2 authentication."""

    DOMAIN = DOMAIN
    VERSION = 1

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return logger."""
        return _LOGGER

    @override
    async def async_oauth_create_entry(self, data: dict) -> ConfigFlowResult:
        """Create an entry from OAuth2 credentials."""
        try:
            unique_id = jwt.decode(
                data["token"]["access_token"],
                options={"verify_signature": False},
            )["sub"]
        except InvalidTokenError, KeyError, TypeError:
            return self.async_abort(
                reason="oauth_error", translation_domain="homeassistant"
            )

        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return await super().async_oauth_create_entry(data)
