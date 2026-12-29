"""The LaCrosse integration."""

import asyncio
import logging
from typing import Any

import pylacrosse
from serialx import SerialException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_DEVICE,
    CONF_SENSORS,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_BAUD,
    CONF_DATARATE,
    CONF_FREQUENCY,
    CONF_JEELINK_LED,
    CONF_SENSOR_NAME,
    CONF_TOGGLE_INTERVAL,
    CONF_TOGGLE_MASK,
    DOMAIN,
    SIGNAL_READING,
    sensor_device_key,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.platform_only_config_schema(DOMAIN)

type LaCrosseConfigEntry = ConfigEntry[pylacrosse.LaCrosse]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Prepare the YAML import batch."""
    from .sensor import async_prepare_imports  # noqa: PLC0415

    async_prepare_imports(hass, config)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LaCrosseConfigEntry) -> None:
    """Set up LaCrosse from a config entry."""

    async def _async_create() -> pylacrosse.LaCrosse:
        return await hass.async_add_executor_job(
            _create_lacrosse, hass, entry.entry_id, dict(entry.data)
        )

    # Keep creation running after setup cancellation so cleanup can close the receiver.
    creation = entry.async_create_task(hass, _async_create(), eager_start=False)

    async def _async_close(*_: object) -> None:
        await asyncio.wait({creation})
        if creation.cancelled() or creation.exception():
            _LOGGER.debug("Unable to create LaCrosse receiver for cleanup")
            return
        await hass.async_add_executor_job(creation.result().close)

    entry.async_on_unload(_async_close)
    await asyncio.wait({creation})
    try:
        lacrosse = creation.result()
    except (OSError, SerialException) as exc:
        raise ConfigEntryNotReady(f"Unable to open serial port: {exc}") from exc

    entry.runtime_data = lacrosse
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if any(CONF_SENSOR_NAME in sensor for sensor in entry.data[CONF_SENSORS].values()):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_SENSORS: {
                    key: {
                        sensor_key: value
                        for sensor_key, value in sensor.items()
                        if sensor_key != CONF_SENSOR_NAME
                    }
                    for key, sensor in entry.data[CONF_SENSORS].items()
                },
            },
        )
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))


async def async_reload_entry(hass: HomeAssistant, entry: LaCrosseConfigEntry) -> None:
    """Reload the receiver when its configured sensors change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: LaCrosseConfigEntry, device: AnyDeviceEntry
) -> bool:
    """Remove a sensor from the receiver."""
    sensors = entry.data[CONF_SENSORS]
    for sensor_key in sensors:
        if (
            DOMAIN,
            sensor_device_key(entry.entry_id, sensor_key),
        ) in device.identifiers:
            hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_SENSORS: {
                        key: sensor
                        for key, sensor in sensors.items()
                        if key != sensor_key
                    },
                },
            )
            return True
    return False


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
    except Exception:
        lacrosse.close()
        raise

    return lacrosse
