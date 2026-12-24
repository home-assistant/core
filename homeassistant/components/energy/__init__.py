"""The Energy integration."""

import functools

from homeassistant.components import frontend
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, discovery
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from . import websocket_api
from .const import DOMAIN
from .data import async_get_manager
from .repairs import async_check_gas_in_energy_units

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

__all__ = [
    "DOMAIN",
    "async_get_manager",
    "is_configured",
]


async def is_configured(hass: HomeAssistant) -> bool:
    """Return a boolean to indicate if energy is configured."""
    manager = await async_get_manager(hass)
    if manager.data is None:
        return False
    return bool(manager.data != manager.default_preferences())


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Energy."""
    websocket_api.async_setup(hass)
    frontend.async_register_built_in_panel(hass, DOMAIN, DOMAIN, "mdi:lightning-bolt")

    hass.async_create_task(
        discovery.async_load_platform(hass, Platform.SENSOR, DOMAIN, {}, config),
        eager_start=True,
    )
    hass.data[DOMAIN] = {
        "cost_sensors": {},
        "fixed_cost_sensors": {},
    }
    async_at_started(hass, _async_check_issues)

    return True


async def _async_check_issues(hass: HomeAssistant) -> None:
    """Check the preferences for issues now and after each update."""
    manager = await async_get_manager(hass)
    check = functools.partial(async_check_gas_in_energy_units, hass, manager)
    manager.async_listen_updates(check)
    await check()
