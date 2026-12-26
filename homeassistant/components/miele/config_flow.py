"""Config flow for Miele."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio

from homeassistant.components.application_credentials import AuthImplementation
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlowResult,
)
from homeassistant.exceptions import (
    ImplementationUnavailableError,
    UnknownImplementationError,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2FlowHandler,
    async_get_config_entry_implementation,
)

from .api import DeviceSpecificAuth
from .const import CONF_DEVICE_SPECIFIC, DOMAIN


class OAuth2FlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Config flow to handle Miele OAuth2 authentication."""

    DOMAIN = DOMAIN
    _device_specific: bool | None = None

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return logger."""
        return logging.getLogger(__name__)

    @override
    async def async_step_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a provider only for personal application credentials."""
        if user_input is None and isinstance(self.flow_impl, AuthImplementation):
            if self._device_specific is None:
                return await self.async_step_provider()
            if self._device_specific and not isinstance(
                self.flow_impl, DeviceSpecificAuth
            ):
                self.flow_impl = DeviceSpecificAuth(self.flow_impl)
        return await super().async_step_auth(user_input)

    async def async_step_provider(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the Miele sign-in provider."""
        if user_input is not None:
            self._device_specific = user_input[CONF_DEVICE_SPECIFIC]
            return await self.async_step_auth()

        default = True
        if self.source == SOURCE_RECONFIGURE:
            default = self._get_reconfigure_entry().data.get(
                CONF_DEVICE_SPECIFIC, False
            )
        return self.async_show_form(
            step_id="provider",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_DEVICE_SPECIFIC, default=default): bool}
            ),
        )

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
            return self.async_show_form(
                step_id="reauth_confirm",
            )

        entry = self._get_reauth_entry()
        try:
            implementation = await async_get_config_entry_implementation(
                self.hass, entry
            )
        except ImplementationUnavailableError, UnknownImplementationError:
            return self.async_abort(reason="reauth_provider_unavailable")

        self._device_specific = entry.data.get(CONF_DEVICE_SPECIFIC, False)
        return await self._async_step_auth_with(implementation)

    async def async_step_reconfigure(
        self, user_input: Mapping[str, Any] | None = None
    ) -> ConfigFlowResult:
        """User initiated reconfiguration."""
        return await self.async_step_user()

    @override
    async def async_oauth_create_entry(self, data: dict) -> ConfigFlowResult:
        """Create or update the config entry."""
        if isinstance(self.flow_impl, AuthImplementation):
            token = data["token"]
            if any(
                not isinstance(value, str) or not value.strip()
                for value in (token.get("access_token"), token.get("refresh_token"))
            ):
                return self.async_abort(reason="oauth_error")

        if isinstance(self.flow_impl, DeviceSpecificAuth):
            data[CONF_DEVICE_SPECIFIC] = True

        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data=data
            )

        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(), data=data
            )
        return await super().async_oauth_create_entry(data)
