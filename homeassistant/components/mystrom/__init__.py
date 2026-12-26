"""The myStrom integration."""

import asyncio

import pymystrom
from pymystrom.bulb import MyStromBulb
from pymystrom.exceptions import MyStromConnectionError
from pymystrom.pir import MyStromPir
from pymystrom.switch import MyStromSwitch

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

from .const import DOMAIN
from .models import MyStromConfigEntry, MyStromData

# Model aliases from pymystrom.device_types and the myStrom mobile app.
# https://github.com/myStrom/mystrom-opensource-mobileapp#device-types
DEVICE_TYPES = {
    "plugs": {
        "WSW": 101,  # WiFi Switch CH v1
        "LCS": 120,  # WiFi Switch Zero
        "WS2": 106,  # WiFi Switch CH
        "WSE": 107,  # WiFi Switch EU
    },
    "bulbs": {
        "WRB": 102,  # WiFi Bulb
        "Bulb": 102,  # WiFi Bulb
        "WRS": 105,  # WiFi Strip
    },
    "motion_sensors": {
        "WMS": 110,  # WiFi PIR
    },
}

SUPPORTED_TYPES: dict[str, set[int | str]] = {
    category: {*models, *models.values()} for category, models in DEVICE_TYPES.items()
}

PLATFORMS_PLUGS = [Platform.SENSOR, Platform.SWITCH]
PLATFORMS_BULB = [Platform.LIGHT, Platform.SENSOR]
PLATFORMS_MOTION_SENSOR = [Platform.SENSOR]


async def _async_get_device_state(
    device: MyStromSwitch | MyStromBulb | MyStromPir, ip_address: str
) -> None:
    try:
        if isinstance(device, MyStromPir):
            await asyncio.gather(
                device.get_light(), device.get_motion(), device.get_temperatures()
            )
        else:
            await device.get_state()
    except MyStromConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": ip_address},
        ) from err


def _get_mystrom_bulb(host: str, mac: str) -> MyStromBulb:
    return MyStromBulb(host, mac)


def _get_mystrom_pir(host: str) -> MyStromPir:
    return MyStromPir(host)


def _get_mystrom_switch(host: str) -> MyStromSwitch:
    return MyStromSwitch(host)


async def async_setup_entry(hass: HomeAssistant, entry: MyStromConfigEntry) -> None:
    """Set up myStrom from a config entry."""
    host = entry.data[CONF_HOST]
    try:
        info = await pymystrom.get_device_info(host)
    except MyStromConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        ) from err

    info.setdefault("type", 101)

    device_type = info["type"]
    if device_type in SUPPORTED_TYPES["plugs"]:
        device = _get_mystrom_switch(host)
        platforms = PLATFORMS_PLUGS
        await _async_get_device_state(device, info["ip"])
    elif device_type in SUPPORTED_TYPES["bulbs"]:
        mac = info["mac"]
        device = _get_mystrom_bulb(host, mac)
        platforms = PLATFORMS_BULB
        await _async_get_device_state(device, info["ip"])
        if device.bulb_type not in ["rgblamp", "strip"]:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="unsupported_bulb",
                translation_placeholders={"host": host, "mac": mac},
            )
    elif device_type in SUPPORTED_TYPES["motion_sensors"]:
        device = _get_mystrom_pir(host)
        platforms = PLATFORMS_MOTION_SENSOR
        await _async_get_device_state(device, info["ip"])
    else:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_device_type",
            translation_placeholders={"device_type": str(device_type)},
        )

    entry.runtime_data = MyStromData(
        device=device,
        info=info,
    )
    await hass.config_entries.async_forward_entry_setups(entry, platforms)


async def async_unload_entry(hass: HomeAssistant, entry: MyStromConfigEntry) -> None:
    """Unload a config entry."""
    device_type = entry.runtime_data.info["type"]
    platforms = []
    if device_type in SUPPORTED_TYPES["plugs"]:
        platforms.extend(PLATFORMS_PLUGS)
    elif device_type in SUPPORTED_TYPES["bulbs"]:
        platforms.extend(PLATFORMS_BULB)
    elif device_type in SUPPORTED_TYPES["motion_sensors"]:
        platforms.extend(PLATFORMS_MOTION_SENSOR)
    await hass.config_entries.async_unload_platforms_or_raise(entry, platforms)
