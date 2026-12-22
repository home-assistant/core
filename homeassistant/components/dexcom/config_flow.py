"""Config flow for Dexcom integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from pydexcom import Dexcom, Region
from pydexcom.errors import AccountError, SessionError

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

from .const import CONF_ACCOUNT_ID, CONF_SERVER, DOMAIN, SERVER_OUS, SERVER_US

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Required(CONF_SERVER): probatio.In({SERVER_US, SERVER_OUS}),
    }
)
REAUTH_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)


class DexcomConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Dexcom."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors = {}
        if user_input is not None:
            try:
                dexcom = await self.hass.async_add_executor_job(
                    lambda: Dexcom(
                        username=user_input[CONF_USERNAME],
                        password=user_input[CONF_PASSWORD],
                        region=Region.OUS
                        if user_input[CONF_SERVER] == SERVER_OUS
                        else Region.US,
                    )
                )
            except SessionError:
                errors["base"] = "cannot_connect"
            except AccountError:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected error")
                errors["base"] = "unknown"

            if "base" not in errors:
                await self.async_set_unique_id(user_input[CONF_USERNAME])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input[CONF_USERNAME],
                    data={**user_input, CONF_ACCOUNT_ID: dexcom.account_id},
                )

        return self.async_show_form(
            step_id="user", data_schema=DATA_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication with a new password."""
        errors = {}
        reauth_entry = self._get_reauth_entry()
        account_id: str | None = reauth_entry.data.get(CONF_ACCOUNT_ID)

        if user_input is not None:
            try:
                dexcom = await self.hass.async_add_executor_job(
                    lambda: Dexcom(
                        account_id=account_id,
                        username=None
                        if account_id
                        else reauth_entry.data[CONF_USERNAME],
                        password=user_input[CONF_PASSWORD],
                        region=Region.OUS
                        if reauth_entry.data[CONF_SERVER] == SERVER_OUS
                        else Region.US,
                    )
                )
            except SessionError:
                errors["base"] = "cannot_connect"
            except AccountError:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected error")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={**user_input, CONF_ACCOUNT_ID: dexcom.account_id},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"username": reauth_entry.data[CONF_USERNAME]},
            errors=errors,
        )
