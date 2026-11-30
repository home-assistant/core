"""Config flow for the Evohome integration."""

import logging
from typing import Any

import evohomeasync2 as ec2
from evohomeasync2.const import SZ_USER_ID

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .storage import TokenManager

_LOGGER = logging.getLogger(__name__)


class _NoSystemsError(Exception):
    """The account has no location with a temperature control system."""


async def _async_log_in(
    hass: HomeAssistant, username: str, password: str
) -> tuple[str, TokenManager]:
    """Log in with the credentials, and return the account's user id.

    The new tokens aren't cached until the flow accepts the account.
    """

    token_manager = TokenManager(
        hass, username, password, async_get_clientsession(hass), use_cache=False
    )
    client = ec2.EvohomeClient(token_manager)

    await client.setup()

    if not any(loc.tcs for loc in client.locations):
        raise _NoSystemsError

    return client.user_account[SZ_USER_ID], token_manager


class EvohomeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for evohome."""

    VERSION = 1

    _token_manager: TokenManager

    async def _async_validate(
        self, username: str, password: str
    ) -> tuple[str | None, str | None]:
        """Check the credentials, and return the user id or the reason they failed."""

        try:
            user_id, self._token_manager = await _async_log_in(
                self.hass, username, password
            )
        except ec2.BadUserCredentialsError:
            return None, "invalid_auth"
        except ec2.ApiCallFailedError, ec2.BadApiResponseError:
            return None, "cannot_connect"
        except _NoSystemsError:
            return None, "no_systems"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return None, "unknown"
        return user_id, None

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the configuration from configuration.yaml, as new or changed."""

        user_id, error = await self._async_validate(
            import_data[CONF_USERNAME], import_data[CONF_PASSWORD]
        )
        if error is not None:
            return self.async_abort(reason=error)

        await self._token_manager.save_cache_to_store()

        if entries := self._async_current_entries():
            return self.async_update_reload_and_abort(
                entries[0],
                unique_id=user_id,
                title=import_data[CONF_USERNAME],
                data=import_data,
                reason="already_configured",
            )

        await self.async_set_unique_id(user_id)
        return self.async_create_entry(
            title=import_data[CONF_USERNAME], data=import_data
        )
