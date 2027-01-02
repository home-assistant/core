"""Config flow for Rainforest Eagle integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from .const import (
    CONF_CLOUD_ID,
    CONF_HARDWARE_ADDRESS,
    CONF_INSTALL_CODE,
    DOMAIN,
    TYPE_EAGLE_100,
    TYPE_EAGLE_200,
)
from .data import CannotConnect, InvalidAuth, async_get_type

_LOGGER = logging.getLogger(__name__)


def create_schema(user_input: Mapping[str, Any] | None) -> probatio.Schema:
    """Create user schema with passed in defaults if available."""
    if user_input is None:
        user_input = {}
    return probatio.Schema(
        {
            probatio.Required(CONF_HOST, default=user_input.get(CONF_HOST)): str,
            probatio.Required(
                CONF_CLOUD_ID, default=user_input.get(CONF_CLOUD_ID)
            ): str,
            probatio.Required(
                CONF_INSTALL_CODE, default=user_input.get(CONF_INSTALL_CODE)
            ): str,
        }
    )


async def _async_validate_connection(
    hass: HomeAssistant,
    cloud_id: str,
    install_code: str,
    host: str,
    required_hardware_address: str | None = None,
    *,
    expected_gateway_type: str | None = None,
) -> tuple[dict[str, str], str | None, str | None]:
    """Return form errors, gateway type, and meter address."""
    try:
        eagle_type, hardware_address = await async_get_type(
            hass, cloud_id, install_code, host, required_hardware_address
        )
    except CannotConnect:
        return {"base": "cannot_connect"}, None, None
    except InvalidAuth:
        return {"base": "invalid_auth"}, None, None
    except Exception:
        _LOGGER.exception("Unexpected exception")
        return {"base": "unknown"}, None, None

    if not eagle_type:
        return {"base": "unknown_device_type"}, None, None
    if eagle_type not in (TYPE_EAGLE_100, TYPE_EAGLE_200):
        return {"base": "unsupported_device_type"}, None, None
    if expected_gateway_type is not None and eagle_type != expected_gateway_type:
        return {CONF_HOST: "gateway_type_mismatch"}, None, None
    if (eagle_type == TYPE_EAGLE_200 and not hardware_address) or (
        expected_gateway_type is not None
        and hardware_address != required_hardware_address
    ):
        error = (
            "no_meters_connected"
            if expected_gateway_type is None
            else "meter_not_connected"
        )
        return {"base": error}, None, None

    return {}, eagle_type, hardware_address


class RainforestEagleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Rainforest Eagle."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=create_schema(user_input)
            )

        await self.async_set_unique_id(user_input[CONF_CLOUD_ID])
        self._abort_if_unique_id_configured()
        errors, eagle_type, hardware_address = await _async_validate_connection(
            self.hass,
            user_input[CONF_CLOUD_ID],
            user_input[CONF_INSTALL_CODE],
            user_input[CONF_HOST],
        )
        if not errors:
            return self.async_create_entry(
                title=user_input[CONF_CLOUD_ID],
                data={
                    **user_input,
                    CONF_TYPE: eagle_type,
                    CONF_HARDWARE_ADDRESS: hardware_address,
                },
            )

        return self.async_show_form(
            step_id="user", data_schema=create_schema(user_input), errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the integration."""
        entry = self._get_reconfigure_entry()
        cloud_id = entry.data[CONF_CLOUD_ID]
        configured_hardware_address = entry.data[CONF_HARDWARE_ADDRESS]
        errors: dict[str, str] = {}

        if user_input is not None:
            errors, _, _ = await _async_validate_connection(
                self.hass,
                cloud_id,
                user_input[CONF_INSTALL_CODE],
                user_input[CONF_HOST],
                configured_hardware_address,
                expected_gateway_type=entry.data[CONF_TYPE],
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_HOST: user_input[CONF_HOST],
                        CONF_INSTALL_CODE: user_input[CONF_INSTALL_CODE],
                    },
                )

        form_data = user_input if user_input is not None else entry.data
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOST, default=form_data[CONF_HOST]): str,
                    probatio.Required(CONF_CLOUD_ID, default=cloud_id): TextSelector(
                        TextSelectorConfig(read_only=True)
                    ),
                    probatio.Required(
                        CONF_INSTALL_CODE, default=form_data[CONF_INSTALL_CODE]
                    ): str,
                }
            ),
            errors=errors,
        )
