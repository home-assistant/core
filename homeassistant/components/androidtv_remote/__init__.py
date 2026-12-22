"""The Android TV Remote integration."""

from asyncio import timeout
import logging
from typing import TYPE_CHECKING

from androidtvremote2 import CannotConnect, ConnectionClosed, InvalidAuth

from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_NAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import CONF_WAKE_PORT, DOMAIN
from .helpers import (
    AndroidTVRemoteConfigEntry,
    create_api,
    get_enable_ime,
    get_wake_port,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER, Platform.REMOTE]


async def async_migrate_entry(
    hass: HomeAssistant, entry: AndroidTVRemoteConfigEntry
) -> None:
    """Migrate old entry."""
    _LOGGER.debug(
        "Migrating Android TV Remote config entry from version %s.%s",
        entry.version,
        entry.minor_version,
    )
    if entry.version == 1 and entry.minor_version < 2:
        _migrate_bluetooth_connection(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=2)


@callback
def _migrate_bluetooth_connection(
    hass: HomeAssistant, entry: AndroidTVRemoteConfigEntry
) -> None:
    """Migrate Bluetooth MAC previously stored as a network MAC connection."""
    mac = entry.data[CONF_MAC]
    dev_reg = dr.async_get(hass)
    old_connection = (dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))
    new_connection = (dr.CONNECTION_BLUETOOTH, dr.format_mac(mac).upper())
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if old_connection in device.connections:
            dev_reg.async_update_device(
                device.id,
                new_connections=(device.connections - {old_connection})
                | {new_connection},
            )


async def async_setup_entry(
    hass: HomeAssistant, entry: AndroidTVRemoteConfigEntry
) -> None:
    """Set up Android TV Remote from a config entry."""
    _LOGGER.debug("async_setup_entry: %s", entry.data)
    api = create_api(
        hass,
        entry.data[CONF_HOST],
        get_enable_ime(entry),
        wake_port=get_wake_port(entry),
    )

    try:
        async with timeout(5.0):
            await api.async_connect()
    except InvalidAuth as exc:
        # The Android TV is hard reset or the certificate and key files were deleted.
        raise ConfigEntryAuthFailed from exc
    except (CannotConnect, ConnectionClosed, TimeoutError) as exc:
        if CONF_WAKE_PORT not in entry.data:
            # The Android TV is network unreachable. Raise exception and
            # let Home Assistant retry later. If device gets a new IP
            # address the zeroconf flow will update the config.
            raise ConfigEntryNotReady from exc

    @callback
    def on_hass_stop(event: Event) -> None:
        """Stop push updates when hass stops."""
        api.disconnect()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_hass_stop)
    )
    entry.async_on_unload(api.disconnect)

    entry.runtime_data = api

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def update_device_registry() -> None:
        if TYPE_CHECKING:
            assert entry.unique_id
        if device_info := api.device_info:
            dev_reg = dr.async_get(hass)
            device = dev_reg.async_get_device_by_identifier(
                (DOMAIN, entry.unique_id), entry.entry_id
            )
            if device is not None and (
                device.manufacturer != device_info["manufacturer"]
                or device.model != device_info["model"]
            ):
                dev_reg.async_update_device(
                    device.id,
                    manufacturer=device_info["manufacturer"],
                    model=device_info["model"],
                )

    @callback
    def is_available_updated(is_available: bool) -> None:
        if is_available:
            update_device_registry()
        _LOGGER.info(
            "%s %s at %s",
            "Reconnected to" if is_available else "Disconnected from",
            entry.data[CONF_NAME],
            entry.data[CONF_HOST],
        )

    api.add_is_available_updated_callback(is_available_updated)

    def reauth_needed() -> None:
        """Start a reauth flow if Android TV is hard reset while reconnecting."""
        entry.async_start_reauth(hass)

    # Start a task (canceled in disconnect) to keep reconnecting if device becomes
    # network unreachable. If device gets a new IP address the zeroconf flow will
    # update the config entry data and reload the config entry.
    api.keep_reconnecting(reauth_needed)


async def async_unload_entry(
    hass: HomeAssistant, entry: AndroidTVRemoteConfigEntry
) -> None:
    """Unload a config entry."""
    _LOGGER.debug("async_unload_entry: %s", entry.data)
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
