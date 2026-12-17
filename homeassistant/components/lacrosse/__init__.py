"""The LaCrosse integration."""

import asyncio
import logging
from typing import Any

import pylacrosse
from serial import SerialException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import dispatcher_send

from .const import (
    CONF_BAUD,
    CONF_DATARATE,
    CONF_FREQUENCY,
    CONF_JEELINK_LED,
    CONF_TOGGLE_INTERVAL,
    CONF_TOGGLE_MASK,
    DOMAIN,
    SIGNAL_READING,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

type LaCrosseConfigEntry = ConfigEntry[pylacrosse.LaCrosse]


async def async_setup_entry(hass: HomeAssistant, entry: LaCrosseConfigEntry) -> None:
    """Set up LaCrosse from a config entry."""

    async def _async_create() -> pylacrosse.LaCrosse:
        return await hass.async_add_executor_job(
            _create_lacrosse, hass, entry.entry_id, dict(entry.data)
        )

    creation = entry.async_create_task(hass, _async_create(), eager_start=False)
    creation_observed = False

    async def _async_close(*_: object) -> None:
        await asyncio.wait({creation})
        if creation.cancelled():
            _LOGGER.error("LaCrosse receiver creation was cancelled before cleanup")
            return
        if exc := creation.exception():
            if not creation_observed:
                _LOGGER.error(
                    "Unable to create LaCrosse receiver after setup was cancelled",
                    exc_info=exc,
                )
            return
        await hass.async_add_executor_job(creation.result().close)

    entry.async_on_unload(_async_close)
    await asyncio.wait({creation})
    creation_observed = True
    try:
        lacrosse = creation.result()
    except SerialException as exc:
        raise ConfigEntryNotReady(f"Unable to open serial port: {exc}") from exc

    entry.runtime_data = lacrosse
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    device_registry = dr.async_get(hass)
    subentry_titles = {
        subentry.subentry_id: subentry.title
        for subentry in entry.get_subentries_of_type("sensor")
    }

    @callback
    def _device_updated(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] != "update" or "name_by_user" not in event.data.get(
            "changes", {}
        ):
            return
        device = device_registry.async_get(event.data["device_id"])
        if (
            device is None
            or device.config_entry_id != entry.entry_id
            or device.config_subentry_id is None
            or (subentry := entry.subentries.get(device.config_subentry_id)) is None
            or subentry.subentry_type != "sensor"
        ):
            return
        name = device.name_by_user or device.name
        if name is not None:
            hass.config_entries.async_update_subentry(entry, subentry, title=name)

    async def _reload_entry(hass: HomeAssistant, entry: LaCrosseConfigEntry) -> None:
        for subentry in entry.get_subentries_of_type("sensor"):
            previous_title = subentry_titles.get(subentry.subentry_id)
            subentry_titles[subentry.subentry_id] = subentry.title
            if previous_title is None or previous_title == subentry.title:
                continue
            device = device_registry.async_get_device_by_identifier(
                (DOMAIN, subentry.subentry_id), entry.entry_id
            )
            if device is None:
                continue
            if not subentry.title and device.name:
                hass.config_entries.async_update_subentry(
                    entry, subentry, title=device.name
                )
                subentry_titles[subentry.subentry_id] = device.name
            device_registry.async_update_device(
                device.id,
                name_by_user=(
                    subentry.title if subentry.title != device.name else None
                ),
            )
        await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _device_updated)
    )
    entry.async_on_unload(entry.add_update_listener(_reload_entry))


async def async_unload_entry(hass: HomeAssistant, entry: LaCrosseConfigEntry) -> None:
    """Unload a LaCrosse config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


def _create_lacrosse(
    hass: HomeAssistant, entry_id: str, config: dict[str, Any]
) -> pylacrosse.LaCrosse:
    """Open and configure a LaCrosse receiver."""
    usb_device: str = config[CONF_DEVICE]
    baud: int = config[CONF_BAUD]

    _LOGGER.debug("%s %s", usb_device, baud)

    lacrosse = pylacrosse.LaCrosse(usb_device, baud)
    lacrosse.open()

    try:
        if (led := config.get(CONF_JEELINK_LED)) is not None:
            lacrosse.led_mode_state(led)
        if (frequency := config.get(CONF_FREQUENCY)) is not None:
            lacrosse.set_frequency(frequency)
        if (datarate := config.get(CONF_DATARATE)) is not None:
            lacrosse.set_datarate(datarate)
        if (toggle_interval := config.get(CONF_TOGGLE_INTERVAL)) is not None:
            lacrosse.set_toggle_interval(toggle_interval)
        if (toggle_mask := config.get(CONF_TOGGLE_MASK)) is not None:
            lacrosse.set_toggle_mask(toggle_mask)

        # register_callback uses a registry shared by all receivers.
        def _dispatch_reading(
            sensor: pylacrosse.LaCrosseSensor, user_data: None
        ) -> None:
            dispatcher_send(
                hass, SIGNAL_READING.format(entry_id, sensor.sensorid), sensor
            )

        lacrosse.register_all(_dispatch_reading)
        lacrosse.start_scan()
    except SerialException:
        lacrosse.close()
        raise

    return lacrosse
