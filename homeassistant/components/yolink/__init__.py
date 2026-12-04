"""The yolink integration."""

import asyncio
from datetime import timedelta

from yolink.abstract_client import YoLinkClinet
from yolink.cloud_client import YoLinkCloudClinet
from yolink.const import ATTR_DEVICE_SMART_REMOTER
from yolink.device import YoLinkDevice
from yolink.exception import (
    YoLinkAuthFailError,
    YoLinkClientError,
    YoLinkConnectionError,
)

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    aiohttp_client,
    config_validation as cv,
    device_registry as dr,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from . import api
from .const import DOMAIN, SUPPORTED_REMOTERS
from .coordinator import YoLinkConfigEntry, YoLinkCoordinator, YoLinkEntryData
from .message_listener import YoLinkHomeMessageListener
from .services import async_setup_services

SCAN_INTERVAL = timedelta(minutes=5)

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.VALVE,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up YoLink."""

    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
    """Set up yolink from a config entry."""
    listener = YoLinkHomeMessageListener(hass, entry)
    implementation = await async_get_config_entry_implementation(hass, entry)
    session = OAuth2Session(hass, entry, implementation)
    auth_mgr = api.ConfigEntryAuth(
        hass, aiohttp_client.async_get_clientsession(hass), session
    )
    yolink_client: YoLinkClinet = YoLinkCloudClinet(auth_mgr)
    try:
        async with asyncio.timeout(10):
            await yolink_client.async_setup(listener)
    except YoLinkAuthFailError as yl_auth_err:
        raise ConfigEntryAuthFailed from yl_auth_err
    except YoLinkConnectionError as err:
        raise ConfigEntryNotReady from err
    except (YoLinkClientError, TimeoutError) as err:
        raise ConfigEntryNotReady from err

    device_coordinators = {}

    device_pairing_mapping = {}
    for device in yolink_client.get_devices():
        if (parent_id := device.paired_device_id) is not None:
            device_pairing_mapping[parent_id] = device.id

    for device in yolink_client.get_devices():
        if (
            device.type == ATTR_DEVICE_SMART_REMOTER
            and device.model not in SUPPORTED_REMOTERS
        ):
            continue
        paired_device: YoLinkDevice | None = None
        if (paired_device_id := device_pairing_mapping.get(device.id)) is not None:
            paired_device = yolink_client.get_device(paired_device_id)
        device_coordinator = YoLinkCoordinator(hass, entry, device, paired_device)
        try:
            await device_coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady:
            # Not failure by fetching device state
            device_coordinator.data = {}
        device_coordinators[device.id] = device_coordinator
    entry.runtime_data = YoLinkEntryData(yolink_client, device_coordinators)

    # Clean up yolink devices which are not associated to the account anymore.
    device_registry = dr.async_get(hass)
    device_entries = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    for device_entry in device_entries:
        for identifier in device_entry.identifiers:
            if (
                identifier[0] == DOMAIN
                and device_coordinators.get(identifier[1]) is None
            ):
                device_registry.async_remove_device(device_entry.id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def async_yolink_unload(event) -> None:
        """Unload yolink."""
        await yolink_client.async_unload()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_yolink_unload)
    )


async def async_unload_entry(hass: HomeAssistant, entry: YoLinkConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.client.async_unload()
