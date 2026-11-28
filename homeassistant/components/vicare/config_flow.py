"""Config flow for ViCare integration."""

import asyncio
from collections.abc import Mapping
from http import HTTPStatus
import logging
from types import MappingProxyType
from typing import Any, override

from aiohttp import ClientError, ClientResponseError

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.exceptions import (
    ImplementationUnavailableError,
    OAuth2TokenRequestBaseError,
    UnknownImplementationError,
)
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.discovery_flow import DiscoveryKey
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

USER_DATA_URL = (
    "https://api.viessmann-climatesolutions.com/users/v1/users/me?sections=identity"
)


def _is_legacy_unique_id(unique_id: str | None) -> bool:
    """Return if the unique ID belongs to an entry created before account IDs."""
    return (
        unique_id is None
        or unique_id == "ViCare"
        or (len(unique_id) == 17 and unique_id.count(":") == 5)
    )


class ViCareFlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Handle a config flow for ViCare using OAuth2."""

    DOMAIN = DOMAIN
    VERSION = 2
    MINOR_VERSION = 1

    @property
    @override
    def logger(self) -> logging.Logger:
        """Return logger."""
        return logging.getLogger(__name__)

    async def _async_get_user_data(self, access_token: str) -> dict[str, Any]:
        """Return user data for an access token."""
        session = async_get_clientsession(self.hass)
        async with asyncio.timeout(10):
            async with session.get(
                USER_DATA_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            ) as response:
                response.raise_for_status()
                user_data: dict[str, Any] = await response.json()
                return user_data

    def _preserve_legacy_dhcp_discovery_key(self, entry: ConfigEntry) -> None:
        """Preserve the DHCP identity of a legacy entry before migration."""
        unique_id = entry.unique_id
        if unique_id is None or len(unique_id) != 17 or unique_id.count(":") != 5:
            return

        discovery_key = DiscoveryKey(
            domain="dhcp", key=unique_id.replace(":", ""), version=1
        )
        known_discovery_keys = entry.discovery_keys.get("dhcp", ())
        if discovery_key not in known_discovery_keys:
            self.hass.config_entries.async_update_entry(
                entry,
                discovery_keys=MappingProxyType(
                    entry.discovery_keys
                    | {"dhcp": tuple([*known_discovery_keys, discovery_key][-10:])}
                ),
            )

    async def _async_get_legacy_account_id(self, entry: ConfigEntry) -> str:
        """Return the account ID of an entry created before account IDs."""
        implementation = (
            await config_entry_oauth2_flow.async_get_config_entry_implementation(
                self.hass, entry
            )
        )
        session = config_entry_oauth2_flow.OAuth2Session(
            self.hass, entry, implementation
        )
        await session.async_ensure_token_valid()
        user_data = await self._async_get_user_data(session.token[CONF_ACCESS_TOKEN])
        return str(user_data["id"])

    @override
    async def async_oauth_create_entry(self, data: dict) -> ConfigFlowResult:
        """Create an entry after OAuth or update existing for reauth."""
        access_token = data[CONF_TOKEN][CONF_ACCESS_TOKEN]
        try:
            user_data = await self._async_get_user_data(access_token)
        except TimeoutError, ClientError:
            return self.async_abort(reason="cannot_connect")
        except ValueError:
            self.logger.exception("Invalid user data received from Viessmann")
            return self.async_abort(reason="unknown")

        try:
            account_id = str(user_data["id"])
            account_name = user_data["loginId"]
        except KeyError, TypeError:
            self.logger.exception("Invalid user data received from Viessmann")
            return self.async_abort(reason="unknown")

        if self.source not in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            for entry in self._async_current_entries(include_ignore=False):
                if not _is_legacy_unique_id(entry.unique_id):
                    continue
                if not entry.data.get(CONF_TOKEN):
                    return self.async_abort(reason="legacy_reconfigure_required")
                try:
                    legacy_account_id = await self._async_get_legacy_account_id(entry)
                except (
                    TimeoutError,
                    ClientError,
                    ImplementationUnavailableError,
                    OAuth2TokenRequestBaseError,
                ) as err:
                    if (
                        isinstance(err, ClientResponseError)
                        and 400 <= err.status <= 499
                        and err.status != HTTPStatus.TOO_MANY_REQUESTS
                    ):
                        return self.async_abort(reason="legacy_reconfigure_required")
                    return self.async_abort(reason="cannot_connect")
                except UnknownImplementationError:
                    return self.async_abort(reason="legacy_reconfigure_required")
                except KeyError, TypeError, ValueError:
                    self.logger.exception("Invalid user data received from Viessmann")
                    return self.async_abort(reason="unknown")
                if legacy_account_id == account_id:
                    return self.async_abort(reason="already_configured_account")

        await self.async_set_unique_id(account_id)
        if self.source == SOURCE_REAUTH:
            reauth_entry = self._get_reauth_entry()
            if _is_legacy_unique_id(reauth_entry.unique_id):
                self._abort_if_unique_id_configured(error="already_configured_account")
                self._preserve_legacy_dhcp_discovery_key(reauth_entry)
            else:
                self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                reauth_entry,
                unique_id=account_id,
                data={**reauth_entry.data, **data},
            )
        if self.source == SOURCE_RECONFIGURE:
            reconfigure_entry = self._get_reconfigure_entry()
            if _is_legacy_unique_id(reconfigure_entry.unique_id):
                self._abort_if_unique_id_configured(error="already_configured_account")
                self._preserve_legacy_dhcp_discovery_key(reconfigure_entry)
            else:
                self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                reconfigure_entry,
                unique_id=account_id,
                data_updates=data,
            )

        self._abort_if_unique_id_configured(error="already_configured_account")
        return self.async_create_entry(
            title=account_name,
            data=data,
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
            return self.async_show_form(step_id="reauth_confirm")

        return await self.async_step_user()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """User initiated reconfiguration."""
        return await self.async_step_user()

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Invoke when a Viessmann MAC address is discovered on the network."""
        if (discovery_key := self.context.get("discovery_key")) and any(
            discovery_key in entry.discovery_keys.get(discovery_key.domain, ())
            for entry in self._async_current_entries()
        ):
            return self.async_abort(reason="already_configured")

        formatted_mac = format_mac(discovery_info.macaddress)
        _LOGGER.debug("Found device with mac %s", formatted_mac)

        await self.async_set_unique_id(formatted_mac)
        self._abort_if_unique_id_configured()

        return await self.async_step_user()
