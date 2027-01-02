"""Config flow for Wake on lan integration."""

from collections.abc import Mapping
from ipaddress import ip_address
import re
from typing import Any, override

import probatio

from homeassistant.const import CONF_BROADCAST_ADDRESS, CONF_BROADCAST_PORT, CONF_MAC
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.schema_config_entry_flow import (
    SchemaCommonFlowHandler,
    SchemaConfigFlowHandler,
    SchemaFlowError,
    SchemaFlowFormStep,
)
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
)

from .const import CONF_SECUREON_PASSWORD, DEFAULT_NAME, DOMAIN

MAC_REGEX = re.compile(r"([0-9a-f]{2}:){5}[0-9a-f]{2}")
HOSTNAME_REGEX = re.compile(
    r"(?=.{1,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*",
    re.IGNORECASE,
)


async def validate(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate input setup."""
    mac = dr.format_mac(user_input[CONF_MAC].strip())
    if not MAC_REGEX.fullmatch(mac):
        raise SchemaFlowError("invalid_mac_address")
    user_input[CONF_MAC] = mac

    user_input = await validate_options(handler, user_input)

    # Mac address needs to be unique
    handler.parent_handler._async_abort_entries_match({CONF_MAC: user_input[CONF_MAC]})  # noqa: SLF001

    return user_input


async def validate_options(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate input options."""
    if CONF_BROADCAST_PORT in user_input:
        # Convert float to int for broadcast port
        user_input[CONF_BROADCAST_PORT] = int(user_input[CONF_BROADCAST_PORT])

    if CONF_BROADCAST_ADDRESS in user_input:
        user_input[CONF_BROADCAST_ADDRESS] = _validate_destination(
            user_input[CONF_BROADCAST_ADDRESS]
        )

    return user_input


def _validate_destination(value: str) -> str:
    """Validate a broadcast destination: IP address or hostname."""
    value = value.strip()
    try:
        return str(ip_address(value))
    except ValueError:
        pass
    if re.fullmatch(r"[\d.]+", value) or not HOSTNAME_REGEX.fullmatch(
        value.removesuffix(".")
    ):
        raise SchemaFlowError("invalid_address")
    return value


DATA_SCHEMA = {probatio.Required(CONF_MAC): TextSelector()}
OPTIONS_SCHEMA = {
    probatio.Optional(probatio.Secret(CONF_SECUREON_PASSWORD)): TextSelector(),
    probatio.Optional(CONF_BROADCAST_ADDRESS): TextSelector(),
    probatio.Optional(CONF_BROADCAST_PORT): NumberSelector(
        NumberSelectorConfig(min=0, max=65535, step=1, mode=NumberSelectorMode.BOX)
    ),
}


CONFIG_FLOW = {
    "user": SchemaFlowFormStep(
        schema=probatio.Schema(DATA_SCHEMA).extend(OPTIONS_SCHEMA),
        validate_user_input=validate,
    ),
    "import": SchemaFlowFormStep(
        schema=probatio.Schema(DATA_SCHEMA).extend(OPTIONS_SCHEMA),
        validate_user_input=validate,
    ),
}
OPTIONS_FLOW = {
    "init": SchemaFlowFormStep(
        probatio.Schema(OPTIONS_SCHEMA), validate_user_input=validate_options
    ),
}


class WakeonLanConfigFlowHandler(SchemaConfigFlowHandler, domain=DOMAIN):
    """Handle a config flow for Wake on Lan."""

    config_flow = CONFIG_FLOW
    options_flow = OPTIONS_FLOW
    options_flow_reloads = True

    @callback
    @override
    def async_config_entry_title(self, options: Mapping[str, Any]) -> str:
        """Return config entry title."""
        mac: str = options[CONF_MAC]
        return f"{DEFAULT_NAME} {mac.upper()}"
