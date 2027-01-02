"""Support for AlarmDecoder devices."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import logging
import threading
from typing import Any

from adext import AdExt
from alarmdecoder.devices import SerialDevice, SocketDevice
from alarmdecoder.util import CommError, NoDeviceError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.signal_type import SignalTypeFormat

from .const import (
    CONF_DEVICE_BAUD,
    CONF_DEVICE_PATH,
    DOMAIN,
    PROTOCOL_SERIAL,
    PROTOCOL_SOCKET,
    SIGNAL_PANEL_MESSAGE,
    SIGNAL_REL_MESSAGE,
    SIGNAL_RFX_MESSAGE,
    SIGNAL_ZONE_FAULT,
    SIGNAL_ZONE_RESTORE,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
INIT_TIMEOUT = 30
RECONNECT_DELAY = 5
PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
]

type AlarmDecoderConfigEntry = ConfigEntry[AlarmDecoderData]


@dataclass
class AlarmDecoderData:
    """Runtime data for the AlarmDecoder class."""

    client: AdExt
    restart: bool = False
    closed: bool = False
    connecting: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the component."""
    async_setup_services(hass)
    return True


def _forwarder(
    hass: HomeAssistant, entry: AlarmDecoderConfigEntry, signal: SignalTypeFormat[Any]
) -> Callable[..., None]:
    """Return an event handler that passes its data on to the entry's entities.

    The library calls handlers with one keyword argument: message= or zone=.
    """
    entry_signal = signal.format(entry.entry_id)

    def forward(sender: Any, **kwargs: Any) -> None:
        (payload,) = kwargs.values()
        dispatcher_send(hass, entry_signal, payload)

    return forward


async def async_migrate_entry(
    hass: HomeAssistant, entry: AlarmDecoderConfigEntry
) -> None:
    """Migrate an AlarmDecoder config entry to the current version."""
    if entry.minor_version < 2:
        await _async_migrate_unique_ids(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=2)


async def _async_migrate_unique_ids(
    hass: HomeAssistant, entry: AlarmDecoderConfigEntry
) -> None:
    """Key the entities on the config entry instead of the serial."""
    entity_registry = er.async_get(hass)

    @callback
    def migrate_unique_id(entity: er.RegistryEntry) -> dict[str, str] | None:
        """Swap the serial prefix of a unique ID for the config entry ID.

        Before minor version 2, unique IDs began with the serial number the
        interface reports, which isn't unique: some compatible interfaces all
        report ffffffff. Neither serials nor entry IDs contain a dash.
        """
        prefix, _, key = entity.unique_id.partition("-")
        if not key or prefix == entry.entry_id:
            return None
        new_unique_id = f"{entry.entry_id}-{key}"
        if entity_registry.async_get_entity_id(entity.domain, DOMAIN, new_unique_id):
            return None
        return {"new_unique_id": new_unique_id}

    await er.async_migrate_entries(hass, entry.entry_id, migrate_unique_id)


async def async_setup_entry(
    hass: HomeAssistant, entry: AlarmDecoderConfigEntry
) -> None:
    """Set up AlarmDecoder config flow."""
    entry.async_on_unload(entry.add_update_listener(_update_listener))

    ad_connection = entry.data
    protocol = ad_connection[CONF_PROTOCOL]

    def stop_alarmdecoder(event):
        """Handle the shutdown of AlarmDecoder."""
        _LOGGER.debug("Shutting down alarmdecoder")
        close_controller()

    def open_controller() -> None:
        """Connect, unless already closed, and honor a close that came meanwhile."""
        with data.lock:
            if data.closed:
                return
            data.connecting = True
        try:
            controller.open(baud)
        finally:
            with data.lock:
                data.connecting = False
                closed = data.closed
            if closed:
                controller.close()
        data.restart = True

    def close_controller() -> None:
        """Close the connection once, or leave that to a connect in progress."""
        with data.lock:
            if data.closed:
                return
            data.closed = True
            # close() can't interrupt connect(), which would then leave the
            # connection open, so open_controller() closes when it finishes.
            if data.connecting:
                return
        controller.close()

    async def async_close_controller() -> None:
        """Close the connection without blocking the event loop."""
        await hass.async_add_executor_job(close_controller)

    async def async_reconnect() -> None:
        """Try to reconnect until it works; unloading the entry cancels this."""
        while True:
            try:
                await hass.async_add_executor_job(open_controller)
            except (CommError, NoDeviceError) as err:
                # CommError: the connect succeeded but the first write failed.
                _LOGGER.debug(
                    "Failed to connect (%s). Retrying in %s seconds",
                    err,
                    RECONNECT_DELAY,
                )
                await asyncio.sleep(RECONNECT_DELAY)
            else:
                _LOGGER.debug("Established a connection with the alarmdecoder")
                return

    @callback
    def start_reconnect() -> None:
        """Reconnect in the background, so that it can't hold up startup."""
        entry.async_create_background_task(
            hass, async_reconnect(), "alarmdecoder reconnect"
        )

    def handle_closed_connection(event):
        """Restart after unexpected loss of connection."""
        if data.closed or not data.restart:
            return
        data.restart = False
        _LOGGER.warning("AlarmDecoder unexpectedly lost connection")
        hass.add_job(start_reconnect)

    baud = ad_connection.get(CONF_DEVICE_BAUD)
    if protocol == PROTOCOL_SOCKET:
        host = ad_connection[CONF_HOST]
        port = ad_connection[CONF_PORT]
        controller = AdExt(SocketDevice(interface=(host, port)))
    if protocol == PROTOCOL_SERIAL:
        path = ad_connection[CONF_DEVICE_PATH]
        controller = AdExt(SerialDevice(interface=path))

    controller.on_message += _forwarder(hass, entry, SIGNAL_PANEL_MESSAGE)
    controller.on_rfx_message += _forwarder(hass, entry, SIGNAL_RFX_MESSAGE)
    controller.on_zone_fault += _forwarder(hass, entry, SIGNAL_ZONE_FAULT)
    controller.on_zone_restore += _forwarder(hass, entry, SIGNAL_ZONE_RESTORE)
    controller.on_close += handle_closed_connection
    controller.on_expander_message += _forwarder(hass, entry, SIGNAL_REL_MESSAGE)

    data = entry.runtime_data = AlarmDecoderData(controller)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_alarmdecoder)
    )
    entry.async_on_unload(async_close_controller)

    try:
        async with asyncio.timeout(INIT_TIMEOUT):
            await hass.async_add_executor_job(open_controller)
            await controller.is_init()
    except (CommError, NoDeviceError) as err:
        raise ConfigEntryNotReady(f"Can't connect to the AlarmDecoder: {err}") from err
    except TimeoutError as err:
        raise ConfigEntryNotReady(
            f"No response from the AlarmDecoder within {INIT_TIMEOUT} seconds"
        ) from err

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: AlarmDecoderConfigEntry
) -> None:
    """Unload a AlarmDecoder entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def _update_listener(hass: HomeAssistant, entry: AlarmDecoderConfigEntry) -> None:
    """Handle options update."""
    _LOGGER.debug("AlarmDecoder options updated: %s", entry.as_dict()["options"])
    await hass.config_entries.async_reload(entry.entry_id)
