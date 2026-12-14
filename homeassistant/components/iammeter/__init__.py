"""The IamMeter integration."""

from asyncio import timeout
from datetime import timedelta
import logging
from typing import Any

from iammeter.client import Client
from requests import RequestException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, debounce
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]
type IammeterConfigEntry = ConfigEntry[DataUpdateCoordinator[dict[str, Any]]]


async def async_read_meter(hass: HomeAssistant, client: Client) -> dict[str, Any]:
    """Read the meter and require an identity for its entities."""
    try:
        async with timeout(8):
            data: dict[str, Any] = await hass.async_add_executor_job(client.get_data)
    except (
        RequestException,
        TimeoutError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        UnboundLocalError,
    ) as err:
        raise UpdateFailed("Unable to read the meter") from err
    if (
        not isinstance(data.get("sn"), str)
        or not data["sn"].strip()
        or not data.get("Model")
    ):
        raise UpdateFailed("Missing meter identity")
    return data


async def async_setup_entry(hass: HomeAssistant, entry: IammeterConfigEntry) -> None:
    """Set up the meter from a config entry."""
    client = await hass.async_add_executor_job(
        Client, entry.data[CONF_HOST], entry.data[CONF_PORT]
    )

    async def async_update_data() -> dict[str, Any]:
        data = await async_read_meter(hass, client)
        if data["sn"] != entry.unique_id:
            raise UpdateFailed("Unexpected meter serial number")
        return data

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name=entry.title,
        update_method=async_update_data,
        update_interval=timedelta(seconds=30),
        request_refresh_debouncer=debounce.Debouncer(
            hass, _LOGGER, cooldown=0.3, immediate=True
        ),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: IammeterConfigEntry) -> None:
    """Unload the meter."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
