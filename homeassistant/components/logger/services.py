"""Services for the logger integration."""

import probatio

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN, LoggerService, LoggerServiceArgument
from .helpers import DATA_LOGGER, VALID_LOG_LEVEL, set_default_log_level, set_log_levels

SERVICE_SET_DEFAULT_LEVEL_SCHEMA = probatio.Schema(
    {LoggerServiceArgument.LEVEL: VALID_LOG_LEVEL}
)
SERVICE_SET_LEVEL_SCHEMA = probatio.Schema({cv.string: VALID_LOG_LEVEL})


@callback
def _async_service_handler(service: ServiceCall) -> None:
    """Handle logger services."""
    if service.service == LoggerService.SET_DEFAULT_LEVEL:
        set_default_log_level(service.hass, service.data[LoggerServiceArgument.LEVEL])
    else:
        service.hass.data[DATA_LOGGER].runtime_levels.update(service.data)
        set_log_levels(service.hass, service.data)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the logger services."""

    async_register_admin_service(
        hass,
        DOMAIN,
        LoggerService.SET_DEFAULT_LEVEL,
        _async_service_handler,
        schema=SERVICE_SET_DEFAULT_LEVEL_SCHEMA,
    )

    async_register_admin_service(
        hass,
        DOMAIN,
        LoggerService.SET_LEVEL,
        _async_service_handler,
        schema=SERVICE_SET_LEVEL_SCHEMA,
    )
