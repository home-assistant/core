"""Support for Homekit device discovery."""

import asyncio
import contextlib
import logging

import aiohomekit
from aiohomekit.const import (
    BLE_TRANSPORT_SUPPORTED,
    COAP_TRANSPORT_SUPPORTED,
    IP_TRANSPORT_SUPPORTED,
)
from aiohomekit.exceptions import (
    AccessoryDisconnectedError,
    AccessoryNotFoundError,
    EncryptionError,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.async_ import create_eager_task

from .config_flow import normalize_hkid
from .connection import HKDevice, HomeKitControllerConfigEntry
from .const import DOMAIN, KNOWN_DEVICES
from .utils import async_get_controller

# Ensure all the controllers get imported in the executor
# since they are loaded late.
if BLE_TRANSPORT_SUPPORTED:
    from aiohomekit.controller import ble  # noqa: F401
if COAP_TRANSPORT_SUPPORTED:
    from aiohomekit.controller import coap  # noqa: F401
if IP_TRANSPORT_SUPPORTED:
    from aiohomekit.controller import ip  # noqa: F401

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup_entry(
    hass: HomeAssistant, entry: HomeKitControllerConfigEntry
) -> None:
    """Set up a HomeKit connection on a config entry."""
    conn = HKDevice(hass, entry, entry.data)
    entry.runtime_data = conn
    # Still filled in for custom integrations that look connections up here.
    # They should move to entry.runtime_data. Removing KNOWN_DEVICES needs a
    # deprecation plan first, so it is not done in this change.
    hass.data[KNOWN_DEVICES][conn.unique_id] = conn

    # For backwards compat
    if entry.unique_id is None:
        hass.config_entries.async_update_entry(
            entry, unique_id=normalize_hkid(conn.unique_id)
        )

    try:
        await conn.async_setup()
    except (
        TimeoutError,
        AccessoryNotFoundError,
        EncryptionError,
        AccessoryDisconnectedError,
    ) as ex:
        del hass.data[KNOWN_DEVICES][conn.unique_id]
        del entry.runtime_data
        with contextlib.suppress(TimeoutError):
            await conn.pairing.close()
        raise ConfigEntryNotReady from ex


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up for Homekit devices."""
    await async_get_controller(hass)

    hass.data[KNOWN_DEVICES] = {}

    async def _async_stop_homekit_controller(event: Event) -> None:
        await asyncio.gather(
            *(
                create_eager_task(connection.async_unload())
                for connection in hass.data[KNOWN_DEVICES].values()
            )
        )

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_homekit_controller)

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: HomeKitControllerConfigEntry
) -> None:
    """Disconnect from HomeKit devices before unloading entry."""
    await entry.runtime_data.async_unload()


async def async_remove_entry(
    hass: HomeAssistant, entry: HomeKitControllerConfigEntry
) -> None:
    """Cleanup caches before removing config entry."""
    hkid = entry.data["AccessoryPairingID"]

    controller = await async_get_controller(hass)

    # Remove the pairing on the device, making the device discoverable again.
    # Don't reuse any objects in hass.data as they are already unloaded
    controller.load_pairing(hkid, dict(entry.data))
    try:
        await controller.remove_pairing(hkid)
    except aiohomekit.AccessoryDisconnectedError:
        _LOGGER.warning(
            (
                "Accessory %s was removed from HomeAssistant but was not reachable "
                "to properly unpair. It may need resetting before you can use it with "
                "HomeKit again"
            ),
            entry.title,
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: HomeKitControllerConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove homekit_controller config entry from a device."""
    if config_entry.state is not ConfigEntryState.LOADED:
        return False
    connection = config_entry.runtime_data
    if device_entry.id in connection.child_devices.values():
        return False
    return not any(
        connection.accessory_identifier(accessory) in device_entry.identifiers
        for accessory in connection.entity_map.accessories
    )
