"""Actions for the Axis integration."""

import axis
import probatio

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .const import (
    ATTR_PORT,
    DOMAIN,
    SERVICE_ACTIVATE_VIRTUAL_INPUT,
    SERVICE_DEACTIVATE_VIRTUAL_INPUT,
)

VIRTUAL_INPUT_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(ATTR_PORT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=64)
        ),
    }
)


async def _async_set_virtual_input(call: ServiceCall) -> None:
    """Activate or deactivate a virtual input port."""
    _, config_entry = service.async_get_device_and_config_entry(
        call.hass, DOMAIN, call.data[ATTR_DEVICE_ID]
    )
    virtual_input = config_entry.runtime_data.api.vapix.virtual_input
    if not virtual_input.supported:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="virtual_input_not_supported",
            translation_placeholders={"name": config_entry.title},
        )

    port: int = call.data[ATTR_PORT]
    try:
        if call.service == SERVICE_ACTIVATE_VIRTUAL_INPUT:
            await virtual_input.activate(port)
        else:
            await virtual_input.deactivate(port)
    except axis.AxisException as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="virtual_input_failed",
            translation_placeholders={"port": str(port)},
        ) from err


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up the Axis actions."""
    for service_name in (
        SERVICE_ACTIVATE_VIRTUAL_INPUT,
        SERVICE_DEACTIVATE_VIRTUAL_INPUT,
    ):
        hass.services.async_register(
            DOMAIN,
            service_name,
            _async_set_virtual_input,
            schema=VIRTUAL_INPUT_SCHEMA,
        )
