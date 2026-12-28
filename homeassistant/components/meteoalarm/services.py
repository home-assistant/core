"""Services for the MeteoAlarm integration."""

from enum import StrEnum

import probatio

from homeassistant.const import CommonServiceArgument
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN
from .coordinator import MeteoAlarmConfigEntry


class MeteoAlarmService(StrEnum):
    """Service names for MeteoAlarm."""

    GET_WARNINGS = "get_warnings"


GET_WARNINGS_SCHEMA = probatio.Schema(
    {probatio.Required(CommonServiceArgument.CONFIG_ENTRY_ID): cv.string}
)


@callback
def _get_warnings(call: ServiceCall) -> ServiceResponse:
    """Return the current warnings from the last successful update."""
    entry: MeteoAlarmConfigEntry = service.async_get_config_entry(
        call.hass, DOMAIN, call.data[CommonServiceArgument.CONFIG_ENTRY_ID]
    )
    return {"warnings": [*entry.runtime_data.current_alerts()]}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the MeteoAlarm services."""
    hass.services.async_register(
        DOMAIN,
        MeteoAlarmService.GET_WARNINGS,
        _get_warnings,
        schema=GET_WARNINGS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
