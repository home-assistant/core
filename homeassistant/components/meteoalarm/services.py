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
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN
from .coordinator import MeteoAlarmConfigEntry


class MeteoAlarmService(StrEnum):
    """Service names for MeteoAlarm."""

    GET_WARNINGS = "get_warnings"


GET_WARNINGS_SCHEMA = probatio.Schema(
    {probatio.Required(CommonServiceArgument.CONFIG_ENTRY_ID): cv.string}
)


async def _async_get_warnings(call: ServiceCall) -> ServiceResponse:
    """Return the current warnings, updating first if the data is stale.

    Raises an error when the last update failed and no known warning is still
    current, as an empty list would mean there are no warnings.
    """
    entry: MeteoAlarmConfigEntry = service.async_get_config_entry(
        call.hass, DOMAIN, call.data[CommonServiceArgument.CONFIG_ENTRY_ID]
    )
    coordinator = entry.runtime_data
    await coordinator.async_refresh_if_stale()
    warnings = coordinator.current_alerts()
    if not warnings and not coordinator.last_update_success:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="warnings_unknown"
        )
    return {"warnings": [*warnings]}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the MeteoAlarm services."""
    hass.services.async_register(
        DOMAIN,
        MeteoAlarmService.GET_WARNINGS,
        _async_get_warnings,
        schema=GET_WARNINGS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
