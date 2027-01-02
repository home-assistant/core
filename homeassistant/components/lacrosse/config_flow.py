"""Config flow for the LaCrosse integration."""

from collections.abc import Mapping
import logging
from typing import Any, Final, override

import probatio
import pylacrosse
from serialx import SerialException

from homeassistant.components import usb
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_DEVICE, CONF_ID, CONF_NAME, CONF_SENSORS, CONF_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.selector import SerialPortSelector
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import ulid as ulid_util

from . import LaCrosseConfigEntry
from .const import (
    CONF_BAUD,
    CONF_DATARATE,
    CONF_FREQUENCY,
    CONF_JEELINK_LED,
    CONF_LEGACY_CONFIGURED_TYPES,
    CONF_LEGACY_ENTITY_KEYS,
    CONF_SENSOR_NAME,
    CONF_TOGGLE_INTERVAL,
    CONF_TOGGLE_MASK,
    DEFAULT_BAUD,
    DEFAULT_DEVICE,
    DOMAIN,
    sensor_device_key,
)

_LOGGER = logging.getLogger(__name__)

RECEIVER_OPTION_KEYS: Final = (
    CONF_DATARATE,
    CONF_FREQUENCY,
    CONF_JEELINK_LED,
    CONF_TOGGLE_INTERVAL,
    CONF_TOGGLE_MASK,
)

STEP_SENSOR_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ID): cv.positive_int,
        probatio.Optional(CONF_SENSOR_NAME): cv.string,
    }
)

EMPTY_VALUES: Final = (None, "")
CONF_SENSOR: Final = "sensor"


def _test_connection(data: dict[str, Any]) -> None:
    """Test that the receiver can be opened."""
    receiver = pylacrosse.LaCrosse(data[CONF_DEVICE], data[CONF_BAUD])
    receiver.open()
    receiver.close()


async def _async_test_connection(
    hass: HomeAssistant, data: dict[str, Any]
) -> str | None:
    """Test the receiver and return a form error when it cannot be opened."""
    try:
        await hass.async_add_executor_job(_test_connection, data)
    except SerialException:
        return "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected error while testing the receiver")
        return "unknown"
    return None


def _receiver_data(user_input: dict[str, Any]) -> dict[str, Any]:
    """Return receiver config from user input, dropping empty optional values."""
    data = {
        CONF_DEVICE: user_input[CONF_DEVICE],
        CONF_BAUD: user_input[CONF_BAUD],
        CONF_SENSORS: {},
    }
    for key in RECEIVER_OPTION_KEYS:
        if (value := user_input.get(key)) not in EMPTY_VALUES:
            data[key] = round(value * 1000) if key == CONF_FREQUENCY else value
    return data


def _step_receiver_data_schema() -> probatio.Schema:
    """Return the schema for the receiver configuration step."""
    optional_fields: dict[Any, Any] = {}
    for key in RECEIVER_OPTION_KEYS:
        optional_fields[probatio.Optional(key)] = (
            cv.boolean
            if key == CONF_JEELINK_LED
            else cv.positive_float
            if key == CONF_FREQUENCY
            else cv.positive_int
        )

    return probatio.Schema(
        {
            probatio.Required(CONF_DEVICE): SerialPortSelector(),
            probatio.Required(CONF_BAUD, default=DEFAULT_BAUD): cv.positive_int,
            **optional_fields,
        }
    )


def _import_sensors(
    sensors: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Group legacy YAML entities into physical sensor records."""
    grouped: dict[int, dict[str, Any]] = {}
    for key, sensor in sensors.items():
        sensor_id = sensor[CONF_ID]
        grouped_sensor = grouped.setdefault(
            sensor_id,
            {
                CONF_ID: sensor_id,
                CONF_LEGACY_CONFIGURED_TYPES: set(),
                CONF_LEGACY_ENTITY_KEYS: {},
            },
        )
        if (
            CONF_SENSOR_NAME not in grouped_sensor
            and isinstance(name := sensor.get(CONF_SENSOR_NAME), str)
            and name.strip()
        ):
            grouped_sensor[CONF_SENSOR_NAME] = name
        grouped_sensor[CONF_LEGACY_CONFIGURED_TYPES].add(sensor[CONF_TYPE])
        entity_keys = grouped_sensor[CONF_LEGACY_ENTITY_KEYS]
        entity_keys.setdefault(sensor[CONF_TYPE], []).append(key)

    return {
        ulid_util.ulid_now(): {
            **sensor,
            CONF_SENSOR_NAME: sensor.get(
                CONF_SENSOR_NAME, f"LaCrosse sensor {sensor[CONF_ID]}"
            ),
            CONF_LEGACY_CONFIGURED_TYPES: sorted(sensor[CONF_LEGACY_CONFIGURED_TYPES]),
        }
        for sensor in grouped.values()
    }


class LaCrosseConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for LaCrosse."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: LaCrosseConfigEntry) -> OptionsFlow:
        """Return the sensor management flow."""
        return LaCrosseOptionsFlow()

    async def async_step_import(self, import_config: ConfigType) -> ConfigFlowResult:
        """Import a config entry from configuration.yaml (sensor platform)."""
        resolved_device = await self.hass.async_add_executor_job(
            usb.get_serial_by_id, import_config.get(CONF_DEVICE, DEFAULT_DEVICE)
        )
        entry_input: dict[str, Any] = {
            CONF_DEVICE: resolved_device,
            CONF_BAUD: import_config[CONF_BAUD],
            CONF_DATARATE: import_config.get(CONF_DATARATE),
            CONF_FREQUENCY: import_config.get(CONF_FREQUENCY),
            CONF_JEELINK_LED: import_config.get(CONF_JEELINK_LED),
            CONF_TOGGLE_INTERVAL: import_config.get(CONF_TOGGLE_INTERVAL),
            CONF_TOGGLE_MASK: import_config.get(CONF_TOGGLE_MASK),
        }
        await self.async_set_unique_id(resolved_device)
        self._abort_if_unique_id_configured()
        if error := await _async_test_connection(self.hass, entry_input):
            return self.async_abort(reason=error)

        sensors: dict[str, dict[str, Any]] = {}
        for slug, sensor_config in import_config[CONF_SENSORS].items():
            sensor_input = dict(sensor_config)
            if (
                isinstance(name := sensor_input.pop(CONF_NAME, None), str)
                and name.strip()
            ):
                sensor_input[CONF_SENSOR_NAME] = name
            sensors[slug] = sensor_input

        return self.async_create_entry(
            title=entry_input[CONF_DEVICE],
            data={**entry_input, CONF_SENSORS: _import_sensors(sensors)},
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial receiver configuration step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_DEVICE] = await self.hass.async_add_executor_job(
                usb.get_serial_by_id, user_input[CONF_DEVICE]
            )
            await self.async_set_unique_id(user_input[CONF_DEVICE])
            self._abort_if_unique_id_configured()
            data = _receiver_data(user_input)
            if error := await _async_test_connection(self.hass, data):
                errors["base"] = error
            else:
                return self.async_create_entry(title=data[CONF_DEVICE], data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=_step_receiver_data_schema(),
            errors=errors or None,
        )


class LaCrosseOptionsFlow(OptionsFlow):
    """Manage the physical sensors configured on a receiver."""

    config_entry: LaCrosseConfigEntry
    _sensor_key: str

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whether to add or update a sensor."""
        menu_options = ["add_sensor"]
        if self.config_entry.data[CONF_SENSORS]:
            menu_options.append("select_sensor")
        return self.async_show_menu(step_id="init", menu_options=menu_options)

    async def async_step_add_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a sensor to the receiver."""
        errors: dict[str, str] = {}
        if user_input is not None:
            sensor_id = user_input[CONF_ID]
            sensors = self.config_entry.data[CONF_SENSORS]
            if any(sensor[CONF_ID] == sensor_id for sensor in sensors.values()):
                errors["base"] = "sensor_already_configured"
            else:
                name = user_input.get(CONF_SENSOR_NAME)
                sensor_config = {
                    CONF_ID: sensor_id,
                    CONF_SENSOR_NAME: (
                        name
                        if isinstance(name, str) and name.strip()
                        else f"LaCrosse sensor {sensor_id}"
                    ),
                }
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={
                        **self.config_entry.data,
                        CONF_SENSORS: {
                            **sensors,
                            ulid_util.ulid_now(): sensor_config,
                        },
                    },
                )
                return self.async_create_entry(data=dict(self.config_entry.options))
        return self.async_show_form(
            step_id="add_sensor",
            data_schema=STEP_SENSOR_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_select_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select a sensor to update."""
        if user_input is not None:
            self._sensor_key = user_input[CONF_SENSOR]
            if self._sensor_key not in self.config_entry.data[CONF_SENSORS]:
                return self.async_abort(reason="sensor_not_found")
            return await self.async_step_update_sensor()

        device_registry = dr.async_get(self.hass)
        choices = {}
        for key, sensor in self.config_entry.data[CONF_SENSORS].items():
            device = device_registry.async_get_device_by_identifier(
                (DOMAIN, sensor_device_key(self.config_entry.entry_id, key)),
                self.config_entry.entry_id,
            )
            if device is not None:
                name = device.name_by_user or device.name
            else:
                name = sensor.get(CONF_SENSOR_NAME)
                if not isinstance(name, str) or not name.strip():
                    name = f"LaCrosse sensor {sensor[CONF_ID]}"
            choices[key] = f"{name} ({sensor[CONF_ID]})"
        return self.async_show_form(
            step_id="select_sensor",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_SENSOR): probatio.In(choices)}
            ),
        )

    async def async_step_update_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update a sensor ID without changing its device or entities."""
        sensors = self.config_entry.data[CONF_SENSORS]
        if self._sensor_key not in sensors:
            return self.async_abort(reason="sensor_not_found")
        sensor = sensors[self._sensor_key]
        errors: dict[str, str] = {}
        if user_input is not None:
            new_id = user_input[CONF_ID]
            if any(
                other[CONF_ID] == new_id
                for key, other in sensors.items()
                if key != self._sensor_key
            ):
                errors["base"] = "sensor_already_configured"
            else:
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={
                        **self.config_entry.data,
                        CONF_SENSORS: {
                            **sensors,
                            self._sensor_key: {**sensor, CONF_ID: new_id},
                        },
                    },
                )
                return self.async_create_entry(data=dict(self.config_entry.options))

        return self.async_show_form(
            step_id="update_sensor",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema({probatio.Required(CONF_ID): cv.positive_int}),
                {CONF_ID: sensor[CONF_ID]},
            ),
            errors=errors,
        )
