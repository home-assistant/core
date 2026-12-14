"""The LaCrosse integration."""

import asyncio
import logging
from typing import Any

import pylacrosse
from serial import SerialException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.dispatcher import dispatcher_send

from .const import (
    CONF_BAUD,
    CONF_DATARATE,
    CONF_FREQUENCY,
    CONF_JEELINK_LED,
    CONF_TOGGLE_INTERVAL,
    CONF_TOGGLE_MASK,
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
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))


async def async_reload_entry(hass: HomeAssistant, entry: LaCrosseConfigEntry) -> None:
    """Reload the receiver when its configuration or sensor subentries change."""
    await hass.config_entries.async_reload(entry.entry_id)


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
