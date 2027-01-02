"""Test the Switch config flow."""

import asyncio
from typing import Any
from unittest.mock import Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.typing import WebSocketGenerator
from pytest_unordered import unordered

from homeassistant import config_entries
from homeassistant.components.alarm_control_panel import AlarmControlPanelEntityFeature
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.template import DOMAIN, async_setup_entry
from homeassistant.components.template.config_flow import (
    OPTIONS_FLOW,
    TEMPLATE_TYPES,
    _section_fields,
    config_schema,
    options_schema,
)
from homeassistant.components.template.cover import COVER_OPTIONS
from homeassistant.components.template.options import TemplateOption
from homeassistant.components.template.vacuum import (
    DEPRECATED_HELPER_INCOMPLETE_FAN_SPEED_ISSUE_ID,
)
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
    selector,
)

SWITCH_BEFORE_OPTIONS = {
    "name": "test_template_switch",
    "template_type": "switch",
    "turn_off": [{"event": "test_template_switch", "event_data": {"event": "off"}}],
    "turn_on": [{"event": "test_template_switch", "event_data": {"event": "on"}}],
    "value_template": "{{ now().minute % 2 == 0 }}",
}


SWITCH_AFTER_OPTIONS = {
    "name": "test_template_switch",
    "template_type": "switch",
    "turn_off": [{"event": "test_template_switch", "event_data": {"event": "off"}}],
    "turn_on": [{"event": "test_template_switch", "event_data": {"event": "on"}}],
    "state": "{{ now().minute % 2 == 0 }}",
    "value_template": "{{ now().minute % 2 == 0 }}",
}

SENSOR_OPTIONS = {
    "name": "test_template_sensor",
    "template_type": "sensor",
    "state": "{{ 'a' if now().minute % 2 == 0 else 'b' }}",
}

BINARY_SENSOR_OPTIONS = {
    "name": "test_template_sensor",
    "template_type": "binary_sensor",
    "state": "{{ now().minute % 2 == 0 else }}",
}

NUMBER_OPTIONS = {
    "state": "{{ 10 }}",
    "min": 0,
    "max": 100,
    "step": 0.1,
    "set_value": {
        "action": "input_number.set_value",
        "target": {"entity_id": "input_number.test"},
        "data": {"value": "{{ value }}"},
    },
}


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "template_state",
        "input_states",
        "input_attributes",
        "extra_input",
        "extra_options",
        "extra_attrs",
    ),
    [
        (
            "alarm_control_panel",
            {"value_template": "{{ states('alarm_control_panel.one') }}"},
            "armed_away",
            {"one": "armed_away", "two": "disarmed"},
            {},
            {"code_options": {"code_arm_required": True, "code_format": "number"}},
            {"code_arm_required": True, "code_format": "number"},
            {},
        ),
        (
            "alarm_control_panel",
            {},
            "unknown",
            {"one": "armed_away", "two": "disarmed"},
            {},
            {"code_options": {"code_arm_required": True, "code_format": "number"}},
            {"code_arm_required": True, "code_format": "number"},
            {"assumed_state": True},
        ),
        (
            "binary_sensor",
            {
                "state": (
                    "{{ states('binary_sensor.one') == 'on'"
                    " or states('binary_sensor.two') == 'on' }}"
                )
            },
            "on",
            {"one": "on", "two": "off"},
            {},
            {},
            {},
            {},
        ),
        (
            "climate",
            {},
            "heat",
            {"one": "heat", "two": "cool"},
            {},
            {
                "hvac_mode_options": {
                    "hvac_mode": "{{ states('climate.one') }}",
                    "hvac_modes": "{{ ['off', 'heat', 'cool', 'heat_cool'] }}",
                    "set_hvac_mode": [],
                }
            },
            {
                "hvac_mode": "{{ states('climate.one') }}",
                "hvac_modes": "{{ ['off', 'heat', 'cool', 'heat_cool'] }}",
                "set_hvac_mode": [],
            },
            {},
        ),
        (
            "sensor",
            {
                "state": (
                    "{{ float(states('sensor.one')) + float(states('sensor.two')) }}"
                )
            },
            "50.0",
            {"one": "30.0", "two": "20.0"},
            {},
            {},
            {},
            {},
        ),
        (
            "button",
            {},
            "unknown",
            {"one": "30.0", "two": "20.0"},
            {},
            {
                "device_class": "restart",
                "press": [
                    {
                        "action": "input_boolean.toggle",
                        "target": {"entity_id": "input_boolean.test"},
                        "data": {},
                    }
                ],
            },
            {
                "device_class": "restart",
                "press": [
                    {
                        "action": "input_boolean.toggle",
                        "target": {"entity_id": "input_boolean.test"},
                        "data": {},
                    }
                ],
            },
            {},
        ),
        (
            "cover",
            {"state": "{{ states('cover.one') }}"},
            "open",
            {"one": "open", "two": "closed"},
            {},
            {
                "device_class": "garage",
                "position_options": {
                    "set_cover_position": [
                        {
                            "action": "input_number.set_value",
                            "target": {"entity_id": "input_number.test"},
                            "data": {"position": "{{ position }}"},
                        }
                    ],
                },
            },
            {
                "device_class": "garage",
                "set_cover_position": [
                    {
                        "action": "input_number.set_value",
                        "target": {"entity_id": "input_number.test"},
                        "data": {"position": "{{ position }}"},
                    }
                ],
            },
            {},
        ),
        (
            "cover",
            {},
            "unknown",
            {"one": "open", "two": "closed"},
            {},
            {
                "device_class": "garage",
                "position_options": {
                    "set_cover_position": [
                        {
                            "action": "input_number.set_value",
                            "target": {"entity_id": "input_number.test"},
                            "data": {"position": "{{ position }}"},
                        }
                    ],
                },
            },
            {
                "device_class": "garage",
                "set_cover_position": [
                    {
                        "action": "input_number.set_value",
                        "target": {"entity_id": "input_number.test"},
                        "data": {"position": "{{ position }}"},
                    }
                ],
            },
            {"assumed_state": True},
        ),
        (
            "event",
            {"event_type": "{{ states('event.one') }}"},
            "2024-07-09T00:00:00.000+00:00",
            {"one": "single", "two": "double"},
            {},
            {"event_types": "{{ ['single', 'double'] }}"},
            {"event_types": "{{ ['single', 'double'] }}"},
            {},
        ),
        (
            "fan",
            {"state": "{{ states('fan.one') }}"},
            "on",
            {"one": "on", "two": "off"},
            {},
            {
                "turn_on": [],
                "turn_off": [],
                "speed_options": {
                    "percentage": "{{ 50 }}",
                    "set_percentage": [],
                    "speed_count": 4,
                },
            },
            {
                "turn_on": [],
                "turn_off": [],
                "percentage": "{{ 50 }}",
                "set_percentage": [],
                "speed_count": 4,
            },
            {"percentage": 50, "percentage_step": 25},
        ),
        (
            "fan",
            {},
            "unknown",
            {"one": "on", "two": "off"},
            {},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
            {"assumed_state": True},
        ),
        (
            "image",
            {"url": "{{ states('sensor.one') }}"},
            "2024-07-09T00:00:00+00:00",
            {"one": "http://www.test.com", "two": ""},
            {},
            {"verify_ssl": True},
            {"verify_ssl": True},
            {},
        ),
        (
            "light",
            {"state": "{{ states('light.one') }}"},
            "on",
            {"one": "on", "two": "off"},
            {},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
            {},
        ),
        (
            "light",
            {},
            "unknown",
            {"one": "on", "two": "off"},
            {},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
            {"assumed_state": True},
        ),
        (
            "lock",
            {"state": "{{ states('lock.one') }}"},
            "locked",
            {"one": "locked", "two": "unlocked"},
            {},
            {"lock": [], "unlock": []},
            {"lock": [], "unlock": []},
            {},
        ),
        (
            "lock",
            {},
            "unknown",
            {"one": "locked", "two": "unlocked"},
            {},
            {"lock": [], "unlock": []},
            {"lock": [], "unlock": []},
            {"assumed_state": True},
        ),
        (
            "number",
            {"state": "{{ states('number.one') }}"},
            "30.0",
            {"one": "30.0", "two": "20.0"},
            {},
            {
                "min": "0",
                "max": "100",
                "step": "0.1",
                "unit_of_measurement": "cm",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "unit_of_measurement": "cm",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {},
        ),
        (
            "number",
            {},
            "unknown",
            {"one": "30.0", "two": "20.0"},
            {},
            {
                "min": "0",
                "max": "100",
                "step": "0.1",
                "unit_of_measurement": "cm",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "unit_of_measurement": "cm",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {"assumed_state": True},
        ),
        (
            "select",
            {"state": "{{ states('select.one') }}"},
            "on",
            {"one": "on", "two": "off"},
            {},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {},
        ),
        (
            "select",
            {},
            "unknown",
            {"one": "on", "two": "off"},
            {},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {"assumed_state": True},
        ),
        (
            "switch",
            {"value_template": "{{ states('switch.one') }}"},
            "on",
            {"one": "on", "two": "off"},
            {},
            {},
            {},
            {},
        ),
        (
            "switch",
            {},
            "unknown",
            {"one": "on", "two": "off"},
            {},
            {},
            {},
            {"assumed_state": True},
        ),
        (
            "update",
            {"installed_version": "{{ states('update.one') }}"},
            "off",
            {"one": "2.0", "two": "1.0"},
            {},
            {
                "latest_version": "{{ '2.0' }}",
                "install_options": {"install": [], "backup": True},
                "release_options": {"title": "{{ 'Firmware' }}"},
            },
            {
                "latest_version": "{{ '2.0' }}",
                "install": [],
                "backup": True,
                "title": "{{ 'Firmware' }}",
            },
            {
                "title": "Firmware",
                "supported_features": (
                    UpdateEntityFeature.INSTALL | UpdateEntityFeature.BACKUP
                ),
            },
        ),
        (
            "media_player",
            {"state": "{{ states('media_player.one') }}"},
            "playing",
            {"one": "playing", "two": "paused"},
            {},
            {},
            {},
            {},
        ),
        (
            "vacuum",
            {"state": "{{ states('vacuum.one') }}"},
            "docked",
            {"one": "docked", "two": "cleaning"},
            {},
            {"start": []},
            {"start": []},
            {},
        ),
        (
            "vacuum",
            {},
            "unknown",
            {"one": "docked", "two": "cleaning"},
            {},
            {"start": []},
            {"start": []},
            {"assumed_state": True},
        ),
        (
            "water_heater",
            {"operation_mode": "{{ states('water_heater.one') }}"},
            "eco",
            {"one": "eco", "two": "electric"},
            {},
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
            {},
        ),
        (
            "weather",
            {"condition": "{{ states('weather.one') }}"},
            "sunny",
            {"one": "sunny", "two": "cloudy"},
            {},
            {
                "temperature": "{{ 20 }}",
                "humidity": "{{ 50 }}",
                "forecast_options": {"forecast_daily": "{{ [] }}"},
            },
            {
                "temperature": "{{ 20 }}",
                "humidity": "{{ 50 }}",
                "forecast_daily": "{{ [] }}",
            },
            {"supported_features": WeatherEntityFeature.FORECAST_DAILY},
        ),
    ],
)
@pytest.mark.freeze_time("2024-07-09 00:00:00+00:00")
async def test_config_flow(
    hass: HomeAssistant,
    template_type: str,
    state_template: dict[str, Any],
    template_state: str,
    input_states: dict[str, Any],
    input_attributes: dict[str, Any],
    extra_input: dict[str, Any],
    extra_options: dict[str, Any],
    extra_attrs: dict[str, Any],
) -> None:
    """Test the config flow."""
    input_entities = ["one", "two"]
    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}",
            input_states[input_entity],
            input_attributes.get(input_entity, {}),
        )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type

    availability = {"availability": "{{ True }}"}
    icon = {"icon": "{{ 'mdi:check' }}"}

    with patch(
        "homeassistant.components.template.async_setup_entry", wraps=async_setup_entry
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "My template",
                **state_template,
                **extra_input,
                "additional_options": availability | icon,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "My template"
    assert result["data"] == {}
    assert result["options"] == {
        "name": "My template",
        "template_type": template_type,
        **state_template,
        **extra_options,
        **availability,
        **icon,
    }
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert config_entry.data == {}
    assert config_entry.options == {
        "name": "My template",
        "template_type": template_type,
        **state_template,
        **extra_options,
        **availability,
        **icon,
    }

    state = hass.states.get(f"{template_type}.my_template")
    assert state.state == template_state
    assert state.attributes["icon"] == "mdi:check"
    for key, value in extra_attrs.items():
        assert state.attributes[key] == value


async def test_config_flow_sensor_unit_of_measurement_context(
    hass: HomeAssistant,
) -> None:
    """Test the unit and device class field contexts refer to fields in the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "sensor"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "sensor"

    # Serialize the form the way it is sent to the frontend
    fields = {
        field["name"]: field
        for field in probatio.to_field_list(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
    }
    expected_context = {
        "filter_device_class": "device_class",
        "filter_state_class": "state_class",
    }
    assert (
        fields["unit_of_measurement"]["selector"]["unit_of_measurement"]["context"]
        == expected_context
    )
    # The frontend reads the context values from sibling fields in the same form
    allowed_context_keys = selector.UnitOfMeasurementSelector().allowed_context_keys
    for context_key, field_name in expected_context.items():
        assert (
            next(iter(fields[field_name]["selector"]))
            in allowed_context_keys[context_key]
        )
    assert fields["device_class"]["selector"]["device_class"]["context"] == {
        "filter_unit_of_measurement": "unit_of_measurement"
    }
    assert (
        next(iter(fields["unit_of_measurement"]["selector"]))
        in selector.DeviceClassSelector.allowed_context_keys[
            "filter_unit_of_measurement"
        ]
    )


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "extra_input",
        "extra_options",
    ),
    [
        (
            "sensor",
            {"state": "{{ 15 }}"},
            {},
            {},
        ),
        (
            "binary_sensor",
            {"state": "{{ false }}"},
            {},
            {},
        ),
        (
            "climate",
            {},
            {
                "hvac_mode_options": {
                    "hvac_mode": "{{ 'heat' }}",
                    "hvac_modes": "{{ ['off', 'heat', 'cool', 'heat_cool'] }}",
                    "set_hvac_mode": [],
                }
            },
            {
                "hvac_mode": "{{ 'heat' }}",
                "hvac_modes": "{{ ['off', 'heat', 'cool', 'heat_cool'] }}",
                "set_hvac_mode": [],
            },
        ),
        (
            "switch",
            {"value_template": "{{ false }}"},
            {},
            {},
        ),
        (
            "button",
            {},
            {},
            {},
        ),
        (
            "cover",
            {"state": "{{ 'open' }}"},
            {"position_options": {"set_cover_position": []}},
            {"set_cover_position": []},
        ),
        (
            "event",
            {"event_type": "{{ 'single' }}"},
            {"event_types": "{{ ['single', 'double'] }}"},
            {"event_types": "{{ ['single', 'double'] }}"},
        ),
        (
            "fan",
            {"state": "{{ states('fan.one') }}"},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
        ),
        (
            "image",
            {
                "url": "{{ states('sensor.one') }}",
            },
            {"verify_ssl": True},
            {"verify_ssl": True},
        ),
        (
            "light",
            {"state": "{{ states('light.one') }}"},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
        ),
        (
            "lock",
            {"state": "{{ states('lock.one') }}"},
            {"lock": [], "unlock": []},
            {"lock": [], "unlock": []},
        ),
        (
            "number",
            {"state": "{{ states('number.one') }}"},
            {
                "min": "0",
                "max": "100",
                "step": "0.1",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
        ),
        (
            "alarm_control_panel",
            {"value_template": "{{ states('alarm_control_panel.one') }}"},
            {"code_options": {"code_arm_required": True, "code_format": "number"}},
            {"code_arm_required": True, "code_format": "number"},
        ),
        (
            "select",
            {"state": "{{ states('select.one') }}"},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
        ),
        (
            "update",
            {"installed_version": "{{ states('update.one') }}"},
            {"latest_version": "{{ '2.0' }}"},
            {"latest_version": "{{ '2.0' }}"},
        ),
        (
            "media_player",
            {"state": "{{ states('media_player.one') }}"},
            {},
            {},
        ),
        (
            "vacuum",
            {"state": "{{ states('vacuum.one') }}"},
            {"start": []},
            {"start": []},
        ),
        (
            "water_heater",
            {"operation_mode": "{{ 'eco' }}"},
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
        ),
        (
            "weather",
            {"condition": "{{ states('weather.one') }}"},
            {"temperature": "{{ 20 }}", "humidity": "{{ 50 }}"},
            {"temperature": "{{ 20 }}", "humidity": "{{ 50 }}"},
        ),
    ],
)
async def test_config_flow_device(
    hass: HomeAssistant,
    template_type: str,
    state_template: dict[str, Any],
    extra_input: dict[str, Any],
    extra_options: dict[str, Any],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test remove the device registry configuration entry when the device changes."""

    # Configure a device registry
    entry_device = MockConfigEntry()
    entry_device.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry_device.entry_id,
        identifiers={("test", "identifier_test1")},
        connections={("mac", "20:31:32:33:34:01")},
    )
    await hass.async_block_till_done()

    device_id = device.id
    assert device_id is not None

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type

    with patch(
        "homeassistant.components.template.async_setup_entry", wraps=async_setup_entry
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "My template",
                "device_id": device_id,
                **state_template,
                **extra_input,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "My template"
    assert result["data"] == {}
    assert result["options"] == {
        "name": "My template",
        "template_type": template_type,
        "device_id": device_id,
        **state_template,
        **extra_options,
    }
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert config_entry.data == {}
    assert config_entry.options == {
        "name": "My template",
        "template_type": template_type,
        "device_id": device_id,
        **state_template,
        **extra_options,
    }


@pytest.mark.parametrize(
    (
        "template_type",
        "old_state_template",
        "new_state_template",
        "template_state",
        "input_states",
        "extra_options",
        "options_options",
        "key_template",
        "suggested_device_class",
    ),
    [
        (
            "binary_sensor",
            {
                "state": (
                    "{{ states('binary_sensor.one') == 'on'"
                    " or states('binary_sensor.two') == 'on' }}"
                )
            },
            {
                "state": (
                    "{{ states('binary_sensor.one') == 'on'"
                    " and states('binary_sensor.two') == 'on' }}"
                )
            },
            ["on", "off"],
            {"one": "on", "two": "off"},
            {"device_class": "motion"},
            {"device_class": "window"},
            "state",
            "motion",
        ),
        (
            "sensor",
            {
                "state": (
                    "{{ float(states('sensor.one')) + float(states('sensor.two')) }}"
                )
            },
            {
                "state": (
                    "{{ float(states('sensor.one')) - float(states('sensor.two')) }}"
                )
            },
            ["50.0", "10.0"],
            {"one": "30.0", "two": "20.0"},
            {},
            {},
            "state",
            None,
        ),
        (
            "button",
            {},
            {},
            ["unknown", "unknown"],
            {"one": "30.0", "two": "20.0"},
            {
                "device_class": "restart",
                "press": [
                    {
                        "action": "input_boolean.toggle",
                        "target": {"entity_id": "input_boolean.test"},
                        "data": {},
                    }
                ],
            },
            {
                "press": [
                    {
                        "action": "input_boolean.toggle",
                        "target": {"entity_id": "input_boolean.test"},
                        "data": {},
                    }
                ],
            },
            "state",
            None,
        ),
        (
            "cover",
            {"state": "{{ states('cover.one') }}"},
            {"state": "{{ states('cover.two') }}"},
            ["open", "closed"],
            {"one": "open", "two": "closed"},
            {"open_cover": [], "close_cover": []},
            {"open_cover": [], "close_cover": []},
            "state",
            None,
        ),
        (
            "event",
            {"event_type": "{{ states('event.one') }}"},
            {"event_type": "{{ states('event.two') }}"},
            # The reloaded entity restores the first timestamp, so the second
            # event is bumped by 1ms to stay a distinct state change.
            ["2024-07-09T00:00:00.000+00:00", "2024-07-09T00:00:00.001+00:00"],
            {"one": "single", "two": "double"},
            {"event_types": "{{ ['single', 'double'] }}"},
            {"event_types": "{{ ['single', 'double'] }}"},
            "event_type",
            None,
        ),
        (
            "fan",
            {"state": "{{ states('fan.one') }}"},
            {"state": "{{ states('fan.two') }}"},
            ["on", "off"],
            {"one": "on", "two": "off"},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
            "state",
            None,
        ),
        (
            "image",
            {
                "url": "{{ states('sensor.one') }}",
            },
            {
                "url": "{{ states('sensor.two') }}",
            },
            ["2024-07-09T00:00:00+00:00", "2024-07-09T00:00:00+00:00"],
            {"one": "http://www.test.com", "two": "http://www.test2.com"},
            {"verify_ssl": True},
            {
                "url": "{{ states('sensor.two') }}",
                "verify_ssl": True,
            },
            "url",
            None,
        ),
        (
            "light",
            {"state": "{{ states('light.one') }}"},
            {"state": "{{ states('light.two') }}"},
            ["on", "off"],
            {"one": "on", "two": "off"},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
            "state",
            None,
        ),
        (
            "lock",
            {"state": "{{ states('lock.one') }}"},
            {"state": "{{ states('lock.two') }}"},
            ["locked", "unlocked"],
            {"one": "locked", "two": "unlocked"},
            {"lock": [], "unlock": []},
            {"lock": [], "unlock": []},
            "state",
            None,
        ),
        (
            "number",
            {"state": "{{ states('number.one') }}"},
            {"state": "{{ states('number.two') }}"},
            ["30.0", "20.0"],
            {"one": "30.0", "two": "20.0"},
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "device_class": "distance",
                "unit_of_measurement": "cm",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "device_class": "current",
                "unit_of_measurement": "mA",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            "state",
            "distance",
        ),
        (
            "alarm_control_panel",
            {"value_template": "{{ states('alarm_control_panel.one') }}"},
            {"value_template": "{{ states('alarm_control_panel.two') }}"},
            ["armed_away", "disarmed"],
            {"one": "armed_away", "two": "disarmed"},
            {},
            {},
            "value_template",
            None,
        ),
        (
            "select",
            {"state": "{{ states('select.one') }}"},
            {"state": "{{ states('select.two') }}"},
            ["on", "off"],
            {"one": "on", "two": "off"},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            "state",
            None,
        ),
        (
            "switch",
            {"value_template": "{{ states('switch.one') }}"},
            {"value_template": "{{ states('switch.two') }}"},
            ["on", "off"],
            {"one": "on", "two": "off"},
            {},
            {},
            "value_template",
            None,
        ),
        (
            "update",
            {"installed_version": "{{ states('update.one') }}"},
            {"installed_version": "{{ states('update.two') }}"},
            ["off", "on"],
            {"one": "2.0", "two": "1.0"},
            {"latest_version": "{{ '2.0' }}"},
            {"latest_version": "{{ '2.0' }}"},
            "installed_version",
            None,
        ),
        (
            "media_player",
            {"state": "{{ states('media_player.one') }}"},
            {"state": "{{ states('media_player.two') }}"},
            ["playing", "paused"],
            {"one": "playing", "two": "paused"},
            {},
            {},
            "state",
            None,
        ),
        (
            "vacuum",
            {"state": "{{ states('vacuum.one') }}"},
            {"state": "{{ states('vacuum.two') }}"},
            ["docked", "cleaning"],
            {"one": "docked", "two": "cleaning"},
            {"start": []},
            {"start": []},
            "state",
            None,
        ),
        (
            "water_heater",
            {"operation_mode": "{{ states('water_heater.one') }}"},
            {"operation_mode": "{{ states('water_heater.two') }}"},
            ["eco", "electric"],
            {"one": "eco", "two": "electric"},
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
            "operation_mode",
            None,
        ),
        (
            "weather",
            {"condition": "{{ states('weather.one') }}"},
            {"condition": "{{ states('weather.two') }}"},
            ["sunny", "cloudy"],
            {"one": "sunny", "two": "cloudy"},
            {"temperature": "{{ 20 }}", "humidity": "{{ 50 }}"},
            {"temperature": "{{ 20 }}", "humidity": "{{ 50 }}"},
            "condition",
            None,
        ),
    ],
)
@pytest.mark.freeze_time("2024-07-09 00:00:00+00:00")
async def test_options(
    hass: HomeAssistant,
    template_type: str,
    old_state_template: dict[str, Any],
    new_state_template: dict[str, Any],
    template_state: list[str],
    input_states: dict[str, Any],
    extra_options: dict[str, Any],
    options_options: dict[str, Any],
    key_template: str,
    suggested_device_class: str | None,
) -> None:
    """Test reconfiguring."""
    input_entities = ["one", "two"]

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[input_entity], {}
        )

    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": template_type,
            **old_state_template,
            **extra_options,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(f"{template_type}.my_template")
    assert state.state == template_state[0]

    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert get_schema_suggested_value(
        result["data_schema"].schema, key_template
    ) == old_state_template.get(key_template)
    assert "name" not in result["data_schema"].schema
    assert (
        get_schema_suggested_value(result["data_schema"].schema, "device_class")
        == suggested_device_class
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            **new_state_template,
            **options_options,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "name": "My template",
        "template_type": template_type,
        **new_state_template,
        **extra_options,
        **options_options,
    }
    assert config_entry.data == {}
    assert config_entry.options == {
        "name": "My template",
        "template_type": template_type,
        **new_state_template,
        **extra_options,
        **options_options,
    }
    assert config_entry.title == "My template"

    # Check config entry is reloaded with new options
    await hass.async_block_till_done()
    state = hass.states.get(f"{template_type}.my_template")
    assert state.state == template_state[1]

    # Check we don't get suggestions from another entry
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type

    assert get_schema_suggested_value(result["data_schema"].schema, "name") is None
    assert (
        get_schema_suggested_value(result["data_schema"].schema, key_template) is None
    )


@pytest.mark.parametrize(
    (
        "template_type",
        "old_state_template",
        "new_state_template",
        "input_states",
        "extra_options",
        "suggested_device_class",
    ),
    [
        (
            "binary_sensor",
            {
                "state": (
                    "{{ states('binary_sensor.one') == 'on'"
                    " or states('binary_sensor.two') == 'on' }}"
                )
            },
            {
                "state": (
                    "{{ states('binary_sensor.one') == 'on'"
                    " and states('binary_sensor.two') == 'on' }}"
                )
            },
            {"one": "on", "two": "off"},
            {"device_class": "motion"},
            "motion",
        ),
        (
            "number",
            {"state": "{{ states('number.one') }}"},
            {"state": "{{ states('number.two') }}"},
            {"one": "30.0", "two": "20.0"},
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "device_class": "distance",
                "unit_of_measurement": "cm",
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            "distance",
        ),
    ],
)
@pytest.mark.freeze_time("2024-07-09 00:00:00+00:00")
async def test_options_remove_device_class(
    hass: HomeAssistant,
    template_type: str,
    old_state_template: dict[str, Any],
    new_state_template: dict[str, Any],
    input_states: dict[str, Any],
    extra_options: dict[str, Any],
    suggested_device_class: str | None,
) -> None:
    """Test removing the device class in options."""

    input_entities = ["one", "two"]

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[input_entity], {}
        )

    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": template_type,
            **old_state_template,
            **extra_options,
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert (
        get_schema_suggested_value(result["data_schema"].schema, "device_class")
        == suggested_device_class
    )

    extra_options.pop("device_class")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            **new_state_template,
            **extra_options,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "name": "My template",
        "template_type": template_type,
        **new_state_template,
        **extra_options,
    }
    assert config_entry.options == {
        "name": "My template",
        "template_type": template_type,
        **new_state_template,
        **extra_options,
    }
    assert "device_class" not in config_entry.options


@pytest.mark.parametrize(
    "template_type", [step for step in OPTIONS_FLOW if step != "init"]
)
def test_config_and_options_sections_match(template_type: str) -> None:
    """Test the config and options flows have the same section fields.

    Both flows flatten their input with the sections of the options schema.
    """

    def _fields(schema: probatio.Schema) -> dict[str, list[tuple[type, str]]]:
        # Markers compare equal by key only, the marker type matters too
        return {
            section_key: [(type(field), field.schema) for field in fields]
            for section_key, fields in _section_fields(schema).items()
        }

    assert _fields(config_schema(template_type)) == _fields(
        options_schema(template_type)
    )


@pytest.mark.parametrize(
    ("template_type", "has_picture"),
    [
        *(
            pytest.param(template_type, True, id=template_type)
            for template_type in TEMPLATE_TYPES
            if template_type != Platform.IMAGE
        ),
        pytest.param(Platform.IMAGE, False, id="image"),
    ],
)
def test_picture_field(template_type: str, has_picture: bool) -> None:
    """Test the picture field is offered for every type except image."""
    config_fields = _section_fields(config_schema(template_type))
    options_fields = _section_fields(options_schema(template_type))
    assert ("picture" in config_fields["additional_options"]) is has_picture
    assert ("picture" in options_fields["additional_options"]) is has_picture


async def test_options_section_fields(hass: HomeAssistant) -> None:
    """Test fields in a section are suggested from and stored as flat options."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "binary_sensor",
            "state": "{{ True }}",
            "availability": "{{ True }}",
            "icon": "{{ 'mdi:check' }}",
            "picture": "{{ '/local/picture.png' }}",
            "delay_on": {"seconds": 1},
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.my_template")
    assert state.attributes["icon"] == "mdi:check"
    assert state.attributes["entity_picture"] == "/local/picture.png"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    additional_schema = result["data_schema"].schema["additional_options"].schema.schema
    delay_section = result["data_schema"].schema["delay_options"]
    assert delay_section.options == {"collapsed": True}
    delay_schema = delay_section.schema.schema
    assert get_schema_suggested_value(additional_schema, "availability") == "{{ True }}"
    assert get_schema_suggested_value(additional_schema, "icon") == "{{ 'mdi:check' }}"
    assert (
        get_schema_suggested_value(additional_schema, "picture")
        == "{{ '/local/picture.png' }}"
    )
    assert get_schema_suggested_value(delay_schema, "delay_on") == {"seconds": 1}

    # Cleared fields must be removed from the stored options
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ False }}",
            "additional_options": {"icon": "{{ 'mdi:close' }}"},
            "delay_options": {"delay_on": {"seconds": 2}},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "binary_sensor",
        "state": "{{ False }}",
        "icon": "{{ 'mdi:close' }}",
        "delay_on": {"seconds": 2},
    }

    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.my_template")
    assert state.attributes["icon"] == "mdi:close"
    assert "entity_picture" not in state.attributes


async def test_options_climate_sections(hass: HomeAssistant) -> None:
    """Test the climate options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "climate",
            "hvac_modes": "{{ ['off', 'heat', 'cool'] }}",
            "hvac_mode": "{{ 'heat' }}",
            "set_hvac_mode": [],
            "target_temperature": "{{ 20 }}",
            "set_temperature": [],
            "min_temperature": 5.0,
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("climate.my_template")
    assert state.state == "heat"
    assert state.attributes["temperature"] == 20
    assert state.attributes["min_temp"] == 5.0

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    hvac_mode_section = result["data_schema"].schema["hvac_mode_options"]
    temperature_section = result["data_schema"].schema["temperature_options"]
    # The HVAC mode section has required fields, so it is not collapsed
    assert hvac_mode_section.options == {"collapsed": False}
    assert temperature_section.options == {"collapsed": True}
    assert (
        get_schema_suggested_value(hvac_mode_section.schema.schema, "hvac_modes")
        == "{{ ['off', 'heat', 'cool'] }}"
    )
    assert (
        get_schema_suggested_value(temperature_section.schema.schema, "min_temperature")
        == 5.0
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "hvac_mode_options": {
                "hvac_modes": "{{ ['off', 'cool'] }}",
                "hvac_mode": "{{ 'cool' }}",
                "set_hvac_mode": [],
            },
            "temperature_options": {
                "target_temperature": "{{ 21 }}",
                "set_temperature": [],
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "climate",
        "hvac_modes": "{{ ['off', 'cool'] }}",
        "hvac_mode": "{{ 'cool' }}",
        "set_hvac_mode": [],
        "target_temperature": "{{ 21 }}",
        "set_temperature": [],
    }
    await hass.async_block_till_done()

    # The entry is reloaded with the edited options
    state = hass.states.get("climate.my_template")
    assert state.state == "cool"
    assert state.attributes["temperature"] == 21
    # The cleared min temperature falls back to the default
    assert state.attributes["min_temp"] == 7.0


async def test_options_climate_temperature_limits_migrated(
    hass: HomeAssistant,
) -> None:
    """Test v2 climate temperature limits move to the temperature section."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "climate",
            "hvac_modes": "{{ ['off', 'heat'] }}",
            "set_hvac_mode": [],
            "additional_options": {
                "availability": "{{ True }}",
                "min_temperature": 5.0,
                "max_temperature": 30.0,
            },
        },
        title="My template",
        version=2,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (config_entry.version, config_entry.minor_version) == (3, 1)
    state = hass.states.get("climate.my_template")
    assert state.attributes["min_temp"] == 5.0
    assert state.attributes["max_temp"] == 30.0

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    temperature_section = result["data_schema"].schema["temperature_options"]
    additional_section = result["data_schema"].schema["additional_options"]
    assert (
        get_schema_suggested_value(temperature_section.schema.schema, "min_temperature")
        == 5.0
    )
    assert (
        get_schema_suggested_value(temperature_section.schema.schema, "max_temperature")
        == 30.0
    )
    assert (
        get_schema_suggested_value(additional_section.schema.schema, "availability")
        == "{{ True }}"
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "hvac_mode_options": {
                "hvac_modes": "{{ ['off', 'heat'] }}",
                "set_hvac_mode": [],
            },
            "temperature_options": {
                "min_temperature": 5.0,
                "max_temperature": 25.0,
            },
            "additional_options": {"availability": "{{ True }}"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "climate",
        "hvac_modes": "{{ ['off', 'heat'] }}",
        "set_hvac_mode": [],
        "availability": "{{ True }}",
        "min_temperature": 5.0,
        "max_temperature": 25.0,
    }
    await hass.async_block_till_done()

    state = hass.states.get("climate.my_template")
    assert state.attributes["min_temp"] == 5.0
    assert state.attributes["max_temp"] == 25.0


async def test_options_cover_supported_speeds(hass: HomeAssistant) -> None:
    """Test the cover speeds are shown in the position section."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            "state": "{{ 'open' }}",
            "set_cover_position": [],
            "supported_speeds": ["slow", "fast"],
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state.attributes["supported_speeds"] == ["slow", "fast"]

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    position_section = result["data_schema"].schema["position_options"]
    assert get_schema_suggested_value(
        position_section.schema.schema, "supported_speeds"
    ) == ["slow", "fast"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'open' }}",
            "position_options": {
                "set_cover_position": [],
                "supported_speeds": ["slow", "medium", "fast"],
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "cover",
        "state": "{{ 'open' }}",
        "set_cover_position": [],
        "supported_speeds": ["slow", "medium", "fast"],
    }
    await hass.async_block_till_done()

    # The entry is reloaded with the edited speeds
    state = hass.states.get("cover.my_template")
    assert state.attributes["supported_speeds"] == ["slow", "medium", "fast"]


LIGHT_OPTIONS = {
    "name": "My template",
    "template_type": "light",
    "turn_on": [],
    "turn_off": [],
    "set_temperature": [],
}


def _get_schema_key(data_schema: probatio.Schema, key: str) -> probatio.Marker | None:
    """Return the marker of a key in a schema."""
    return next((marker for marker in data_schema.schema if marker == key), None)


async def test_options_update_sections(hass: HomeAssistant) -> None:
    """Test the update options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "update",
            "installed_version": "{{ '1.0' }}",
            "latest_version": "{{ '2.0' }}",
            "install": [],
            "backup": True,
            "title": "{{ 'Firmware' }}",
            "release_url": "{{ 'https://example.com' }}",
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("update.my_template")
    assert state.attributes["title"] == "Firmware"
    assert state.attributes["release_url"] == "https://example.com"
    assert state.attributes["supported_features"] == (
        UpdateEntityFeature.INSTALL | UpdateEntityFeature.BACKUP
    )

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    assert schema["install_options"].options == {"collapsed": True}
    assert schema["release_options"].options == {"collapsed": True}
    assert (
        get_schema_suggested_value(schema["install_options"].schema.schema, "backup")
        is True
    )
    assert (
        get_schema_suggested_value(schema["release_options"].schema.schema, "title")
        == "{{ 'Firmware' }}"
    )

    # The title is changed, the release URL and the install options are cleared
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "installed_version": "{{ '1.0' }}",
            "latest_version": "{{ '2.0' }}",
            "install_options": {},
            "release_options": {"title": "{{ 'Software' }}"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "update",
        "installed_version": "{{ '1.0' }}",
        "latest_version": "{{ '2.0' }}",
        "title": "{{ 'Software' }}",
    }
    await hass.async_block_till_done()

    state = hass.states.get("update.my_template")
    assert state.attributes["title"] == "Software"
    assert state.attributes["release_url"] is None
    assert state.attributes["supported_features"] == 0


async def test_options_alarm_control_panel_sections(hass: HomeAssistant) -> None:
    """Test the alarm control panel options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "alarm_control_panel",
            "value_template": "{{ 'disarmed' }}",
            "arm_away": [],
            "trigger": [],
            "code_arm_required": False,
            "code_format": "text",
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("alarm_control_panel.my_template")
    assert state.attributes["supported_features"] == (
        AlarmControlPanelEntityFeature.ARM_AWAY | AlarmControlPanelEntityFeature.TRIGGER
    )
    assert state.attributes["code_arm_required"] is False
    assert state.attributes["code_format"] == "text"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    arm_section = result["data_schema"].schema["arm_actions"]
    code_section = result["data_schema"].schema["code_options"]
    assert arm_section.options == {"collapsed": True}
    assert code_section.options == {"collapsed": True}
    assert get_schema_suggested_value(arm_section.schema.schema, "arm_away") == []
    assert (
        get_schema_suggested_value(code_section.schema.schema, "code_format") == "text"
    )

    # Arm away and trigger are cleared, the code options fall back to their defaults
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "value_template": "{{ 'disarmed' }}",
            "arm_actions": {"arm_home": []},
            "code_options": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "alarm_control_panel",
        "value_template": "{{ 'disarmed' }}",
        "arm_home": [],
        "code_arm_required": True,
        "code_format": "number",
    }
    await hass.async_block_till_done()

    state = hass.states.get("alarm_control_panel.my_template")
    assert (
        state.attributes["supported_features"]
        == AlarmControlPanelEntityFeature.ARM_HOME
    )
    assert state.attributes["code_arm_required"] is True
    assert state.attributes["code_format"] == "number"


async def test_options_cover_sections(hass: HomeAssistant) -> None:
    """Test the cover position options are grouped in a section."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            "state": "{{ 'open' }}",
            "open_cover": [],
            "close_cover": [],
            "position": "{{ 50 }}",
            "set_cover_position": [],
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state.attributes["current_position"] == 50
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    position_section = result["data_schema"].schema["position_options"]
    assert position_section.options == {"collapsed": True}
    assert (
        get_schema_suggested_value(position_section.schema.schema, "position")
        == "{{ 50 }}"
    )
    assert (
        get_schema_suggested_value(position_section.schema.schema, "set_cover_position")
        == []
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'open' }}",
            "open_cover": [],
            "close_cover": [],
            "position_options": {
                "position": "{{ 75 }}",
                "set_cover_position": [],
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "cover",
        "state": "{{ 'open' }}",
        "open_cover": [],
        "close_cover": [],
        "position": "{{ 75 }}",
        "set_cover_position": [],
    }
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state.attributes["current_position"] == 75

    # Clearing the section removes both position options
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'open' }}",
            "open_cover": [],
            "close_cover": [],
            "position_options": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "cover",
        "state": "{{ 'open' }}",
        "open_cover": [],
        "close_cover": [],
    }
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert not state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION


async def test_config_flow_cover_tilt_and_additional_options(
    hass: HomeAssistant,
) -> None:
    """Test creating a cover with the tilt and additional options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cover"}
    )
    assert result["type"] is FlowResultType.FORM
    tilt_section = result["data_schema"].schema["tilt_options"]
    assert tilt_section.options == {"collapsed": True}
    assert [key.schema for key in tilt_section.schema.schema] == [
        "tilt",
        "set_cover_tilt_position",
        "tilt_optimistic",
        "open_tilt_position",
        "closed_tilt_positions",
        "tilt_start_angle",
        "tilt_end_angle",
    ]
    additional_section = result["data_schema"].schema["additional_options"]
    assert [key.schema for key in additional_section.schema.schema] == [
        "availability",
        "icon",
        "picture",
        "optimistic",
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "My template",
            **COVER_OPEN_CLOSE_INPUT,
            "tilt_options": {
                "tilt": "{{ 30 }}",
                "set_cover_tilt_position": [],
                "tilt_optimistic": True,
                "open_tilt_position": "{{ 80 }}",
                "closed_tilt_positions": "{{ [0, 100] }}",
                "tilt_start_angle": "{{ -90 }}",
                "tilt_end_angle": "{{ 90 }}",
            },
            "additional_options": {
                "optimistic": "on",
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": "cover",
        **COVER_OPEN_CLOSE_INPUT,
        "tilt": "{{ 30 }}",
        "set_cover_tilt_position": [],
        "tilt_optimistic": True,
        "open_tilt_position": "{{ 80 }}",
        "closed_tilt_positions": "{{ [0, 100] }}",
        "tilt_start_angle": "{{ -90 }}",
        "tilt_end_angle": "{{ 90 }}",
        "optimistic": "on",
    }
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state.attributes["assumed_state"] is True
    assert state.attributes["current_tilt_position"] == 30
    assert state.attributes["open_tilt_position"] == 80
    assert state.attributes["closed_tilt_positions"] == [0, 100]
    assert state.attributes["tilt_start_angle"] == -90
    assert state.attributes["tilt_end_angle"] == 90
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION


@pytest.mark.parametrize(
    ("optimistic", "assumed_state"),
    [
        pytest.param({}, True, id="not_set_without_state_template"),
        pytest.param({"optimistic": "off"}, None, id="off"),
    ],
)
async def test_options_cover_tilt_and_additional_options(
    hass: HomeAssistant,
    optimistic: dict[str, str],
    assumed_state: bool | None,
) -> None:
    """Test editing and clearing the cover tilt and additional options."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            **COVER_OPEN_CLOSE_INPUT,
            "tilt": "{{ 30 }}",
            "set_cover_tilt_position": [],
            "optimistic": "on",
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    tilt_schema = result["data_schema"].schema["tilt_options"].schema.schema
    assert get_schema_suggested_value(tilt_schema, "tilt") == "{{ 30 }}"
    assert get_schema_suggested_value(tilt_schema, "set_cover_tilt_position") == []
    additional_schema = result["data_schema"].schema["additional_options"].schema.schema
    assert get_schema_suggested_value(additional_schema, "optimistic") == "on"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            **COVER_OPEN_CLOSE_INPUT,
            "tilt_options": {},
            "additional_options": optimistic,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "cover",
        **COVER_OPEN_CLOSE_INPUT,
        **optimistic,
    }
    await hass.async_block_till_done()

    state = hass.states.get("cover.my_template")
    assert state.attributes.get("assumed_state") is assumed_state
    assert not (
        state.attributes["supported_features"] & CoverEntityFeature.SET_TILT_POSITION
    )


async def test_options_fan_sections(hass: HomeAssistant) -> None:
    """Test the fan speed options are grouped in a section."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "fan",
            "state": "{{ 'on' }}",
            "turn_on": [],
            "turn_off": [],
            "percentage": "{{ 50 }}",
            "set_percentage": [],
            "speed_count": 4,
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("fan.my_template")
    assert state.attributes["percentage"] == 50
    assert state.attributes["percentage_step"] == 25
    assert state.attributes["supported_features"] & FanEntityFeature.SET_SPEED

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    speed_section = result["data_schema"].schema["speed_options"]
    assert speed_section.options == {"collapsed": True}
    assert (
        get_schema_suggested_value(speed_section.schema.schema, "percentage")
        == "{{ 50 }}"
    )
    assert (
        get_schema_suggested_value(speed_section.schema.schema, "set_percentage") == []
    )
    assert get_schema_suggested_value(speed_section.schema.schema, "speed_count") == 4

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'on' }}",
            "turn_on": [],
            "turn_off": [],
            "speed_options": {
                "percentage": "{{ 75 }}",
                "set_percentage": [],
                "speed_count": 2,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "fan",
        "state": "{{ 'on' }}",
        "turn_on": [],
        "turn_off": [],
        "percentage": "{{ 75 }}",
        "set_percentage": [],
        "speed_count": 2,
    }
    await hass.async_block_till_done()

    state = hass.states.get("fan.my_template")
    assert state.attributes["percentage"] == 75
    assert state.attributes["percentage_step"] == 50

    # Clearing the section removes all speed options
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'on' }}",
            "turn_on": [],
            "turn_off": [],
            "speed_options": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "fan",
        "state": "{{ 'on' }}",
        "turn_on": [],
        "turn_off": [],
    }
    await hass.async_block_till_done()

    state = hass.states.get("fan.my_template")
    assert not state.attributes["supported_features"] & FanEntityFeature.SET_SPEED


def _color_temperature_schema(data_schema: probatio.Schema) -> probatio.Schema:
    """Return the schema of the light color temperature section."""
    return data_schema.schema["color_temperature_options"].schema


async def test_options_light_sections(hass: HomeAssistant) -> None:
    """Test the light options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "light",
            "state": "{{ 'on' }}",
            "turn_on": [],
            "turn_off": [],
            "level": "{{ 100 }}",
            "set_level": [],
            "hs": "{{ (40, 50) }}",
            "set_hs": [],
            "temperature_kelvin": "{{ 3000 }}",
            "set_temperature": [],
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("light.my_template")
    assert state.attributes["brightness"] == 100
    assert state.attributes["hs_color"] == (40, 50)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    assert schema["brightness_options"].options == {"collapsed": True}
    assert schema["hs_options"].options == {"collapsed": True}
    assert schema["color_temperature_options"].options == {"collapsed": True}
    assert (
        get_schema_suggested_value(schema["brightness_options"].schema.schema, "level")
        == "{{ 100 }}"
    )
    assert (
        get_schema_suggested_value(schema["hs_options"].schema.schema, "hs")
        == "{{ (40, 50) }}"
    )
    assert (
        get_schema_suggested_value(
            schema["color_temperature_options"].schema.schema, "temperature_kelvin"
        )
        == "{{ 3000 }}"
    )

    # The brightness and color temperature are changed and the HS color is cleared
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'on' }}",
            "turn_on": [],
            "turn_off": [],
            "brightness_options": {"level": "{{ 200 }}", "set_level": []},
            "hs_options": {},
            "color_temperature_options": {
                "temperature_kelvin": "{{ 4000 }}",
                "set_temperature": [],
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "light",
        "state": "{{ 'on' }}",
        "turn_on": [],
        "turn_off": [],
        "level": "{{ 200 }}",
        "set_level": [],
        "temperature_kelvin": "{{ 4000 }}",
        "set_temperature": [],
    }
    await hass.async_block_till_done()

    state = hass.states.get("light.my_template")
    assert state.attributes["brightness"] == 200
    assert state.attributes["supported_color_modes"] == ["color_temp"]
    assert state.attributes["color_temp_kelvin"] == 4000


async def test_config_flow_light_temperature_kelvin(hass: HomeAssistant) -> None:
    """Test the light config flow only offers the color temperature in kelvin."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "light"}
    )
    assert result["type"] is FlowResultType.FORM
    section_schema = _color_temperature_schema(result["data_schema"])
    assert _get_schema_key(section_schema, "temperature_kelvin") is not None
    assert _get_schema_key(section_schema, "temperature") is None


async def test_options_light_without_temperature(hass: HomeAssistant) -> None:
    """Test the light options flow hides the temperature when it is not configured."""
    config_entry = MockConfigEntry(
        data={}, domain=DOMAIN, options=LIGHT_OPTIONS, title="My template"
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    section_schema = _color_temperature_schema(result["data_schema"])
    assert _get_schema_key(section_schema, "temperature_kelvin") is not None
    assert _get_schema_key(section_schema, "temperature") is None


@pytest.mark.parametrize(
    ("user_input", "expected_options"),
    [
        pytest.param(
            {"set_temperature": []},
            {"set_temperature": [], "temperature": "{{ 500 }}"},
            id="keep_temperature",
        ),
        pytest.param(
            {"set_temperature": [], "temperature": "{{ 500 }}"},
            {"set_temperature": [], "temperature": "{{ 500 }}"},
            id="keep_submitted_temperature",
        ),
        pytest.param(
            {"set_temperature": [], "temperature_kelvin": "{{ 2000 }}"},
            {"set_temperature": [], "temperature_kelvin": "{{ 2000 }}"},
            id="replace_temperature",
        ),
        pytest.param(
            {
                "set_temperature": [],
                "temperature": "{{ 500 }}",
                "temperature_kelvin": "{{ 2000 }}",
            },
            {"set_temperature": [], "temperature_kelvin": "{{ 2000 }}"},
            id="replace_submitted_temperature",
        ),
        pytest.param({}, {}, id="remove_temperature_action"),
        pytest.param(
            {"temperature": "{{ 500 }}"}, {}, id="remove_temperature_action_submitted"
        ),
    ],
)
async def test_options_light_deprecated_temperature(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    expected_options: dict[str, Any],
) -> None:
    """Test the deprecated light temperature is read only in the options flow."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={**LIGHT_OPTIONS, "temperature": "{{ 500 }}"},
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    section_schema = _color_temperature_schema(result["data_schema"])
    temperature_key = _get_schema_key(section_schema, "temperature")
    assert temperature_key is not None
    assert section_schema.schema[temperature_key].config["read_only"] is True
    assert get_schema_suggested_value(section_schema.schema, "temperature") == (
        "{{ 500 }}"
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "turn_on": [],
            "turn_off": [],
            "color_temperature_options": user_input,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "light",
        "turn_on": [],
        "turn_off": [],
        **expected_options,
    }


async def test_options_light_deprecated_temperature_rejected_input(
    hass: HomeAssistant,
) -> None:
    """Test a rejected input keeps the deprecated light temperature for the retry."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={**LIGHT_OPTIONS, "temperature": "{{ 500 }}"},
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "turn_on": INVALID_ACTION,
            "turn_off": [],
            "color_temperature_options": {
                "set_temperature": [],
                "temperature_kelvin": "{{ 2000 }}",
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_action"}
    section_schema = _color_temperature_schema(result["data_schema"])
    assert _get_schema_key(section_schema, "temperature") is not None

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "turn_on": [],
            "turn_off": [],
            "color_temperature_options": {"set_temperature": []},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {**LIGHT_OPTIONS, "temperature": "{{ 500 }}"}


async def test_options_media_player_sections(hass: HomeAssistant) -> None:
    """Test the media player options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "media_player",
            "state": "{{ 'playing' }}",
            "volume_level": "{{ 0.5 }}",
            "volume_set": [],
            "is_volume_muted": "{{ False }}",
            "volume_mute": [],
            "source": "{{ 'TV' }}",
            "source_list": "{{ ['TV', 'Radio'] }}",
            "select_source": [],
            "media_play": [],
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.my_template")
    assert state.attributes["volume_level"] == 0.5
    assert state.attributes["is_volume_muted"] is False
    assert state.attributes["source"] == "TV"
    assert state.attributes["supported_features"] & MediaPlayerEntityFeature.VOLUME_MUTE

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    assert schema["volume_options"].options == {"collapsed": True}
    assert schema["mute_options"].options == {"collapsed": True}
    assert schema["source_options"].options == {"collapsed": True}
    assert schema["playback_options"].options == {"collapsed": True}
    assert (
        get_schema_suggested_value(
            schema["volume_options"].schema.schema, "volume_level"
        )
        == "{{ 0.5 }}"
    )
    assert (
        get_schema_suggested_value(
            schema["mute_options"].schema.schema, "is_volume_muted"
        )
        == "{{ False }}"
    )
    assert (
        get_schema_suggested_value(schema["source_options"].schema.schema, "source")
        == "{{ 'TV' }}"
    )
    assert (
        get_schema_suggested_value(
            schema["playback_options"].schema.schema, "media_play"
        )
        == []
    )

    # The volume and source are changed and the mute options are cleared
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'playing' }}",
            "volume_options": {"volume_level": "{{ 0.8 }}", "volume_set": []},
            "mute_options": {},
            "source_options": {
                "source": "{{ 'Radio' }}",
                "source_list": "{{ ['TV', 'Radio'] }}",
                "select_source": [],
            },
            "playback_options": {"media_play": []},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "media_player",
        "state": "{{ 'playing' }}",
        "volume_level": "{{ 0.8 }}",
        "volume_set": [],
        "source": "{{ 'Radio' }}",
        "source_list": "{{ ['TV', 'Radio'] }}",
        "select_source": [],
        "media_play": [],
    }
    await hass.async_block_till_done()

    state = hass.states.get("media_player.my_template")
    assert state.attributes["volume_level"] == 0.8
    assert state.attributes["source"] == "Radio"
    assert not (
        state.attributes["supported_features"] & MediaPlayerEntityFeature.VOLUME_MUTE
    )


async def test_options_vacuum_sections(hass: HomeAssistant) -> None:
    """Test the vacuum options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "vacuum",
            "state": "{{ 'cleaning' }}",
            "start": [],
            "fan_speed": "{{ 'low' }}",
            "fan_speeds": ["low", "high"],
            "set_fan_speed": [],
            "stop": [],
            "locate": [],
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("vacuum.my_template")
    assert state.attributes["fan_speed"] == "low"
    assert state.attributes["supported_features"] & VacuumEntityFeature.LOCATE

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    assert schema["fan_speed_options"].options == {"collapsed": True}
    assert schema["command_actions"].options == {"collapsed": True}
    assert get_schema_suggested_value(
        schema["fan_speed_options"].schema.schema, "fan_speeds"
    ) == ["low", "high"]
    assert (
        get_schema_suggested_value(schema["command_actions"].schema.schema, "stop")
        == []
    )

    # The fan speed is changed and the locate action is cleared
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'cleaning' }}",
            "start": [],
            "fan_speed_options": {
                "fan_speed": "{{ 'high' }}",
                "fan_speeds": ["low", "high"],
                "set_fan_speed": [],
            },
            "command_actions": {"stop": []},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "vacuum",
        "state": "{{ 'cleaning' }}",
        "start": [],
        "fan_speed": "{{ 'high' }}",
        "fan_speeds": ["low", "high"],
        "set_fan_speed": [],
        "stop": [],
    }
    await hass.async_block_till_done()

    state = hass.states.get("vacuum.my_template")
    assert state.attributes["fan_speed"] == "high"
    assert not state.attributes["supported_features"] & VacuumEntityFeature.LOCATE


async def test_options_weather_sections(hass: HomeAssistant) -> None:
    """Test the weather forecast options are grouped in a section."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "weather",
            "condition": "{{ 'sunny' }}",
            "humidity": "{{ 50 }}",
            "temperature": "{{ 20 }}",
            "forecast_daily": "{{ [] }}",
            "forecast_hourly": "{{ [] }}",
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("weather.my_template")
    assert state.attributes["supported_features"] == (
        WeatherEntityFeature.FORECAST_DAILY | WeatherEntityFeature.FORECAST_HOURLY
    )

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    forecast_section = result["data_schema"].schema["forecast_options"]
    assert forecast_section.options == {"collapsed": True}
    assert (
        get_schema_suggested_value(forecast_section.schema.schema, "forecast_daily")
        == "{{ [] }}"
    )
    assert (
        get_schema_suggested_value(forecast_section.schema.schema, "forecast_hourly")
        == "{{ [] }}"
    )

    # The hourly forecast is cleared
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "condition": "{{ 'sunny' }}",
            "humidity": "{{ 50 }}",
            "temperature": "{{ 20 }}",
            "forecast_options": {"forecast_daily": "{{ [] }}"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "weather",
        "condition": "{{ 'sunny' }}",
        "humidity": "{{ 50 }}",
        "temperature": "{{ 20 }}",
        "forecast_daily": "{{ [] }}",
    }
    await hass.async_block_till_done()

    state = hass.states.get("weather.my_template")
    assert state.attributes["supported_features"] == (
        WeatherEntityFeature.FORECAST_DAILY
    )

    # Clearing the section removes all forecast options
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "condition": "{{ 'sunny' }}",
            "humidity": "{{ 50 }}",
            "temperature": "{{ 20 }}",
            "forecast_options": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "weather",
        "condition": "{{ 'sunny' }}",
        "humidity": "{{ 50 }}",
        "temperature": "{{ 20 }}",
    }
    await hass.async_block_till_done()

    state = hass.states.get("weather.my_template")
    assert state.attributes["supported_features"] == 0


async def test_options_water_heater_sections(hass: HomeAssistant) -> None:
    """Test the water heater options are grouped in sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "water_heater",
            "operation_list": "{{ ['off', 'eco', 'electric'] }}",
            "operation_mode": "{{ 'eco' }}",
            "set_operation_mode": [],
            "turn_on": [],
            "turn_off": [],
            "target_temperature": "{{ 50 }}",
            "set_temperature": [],
            "min_temperature": 40.0,
            "away_mode": "{{ 'on' }}",
            "turn_away_mode_on": [],
            "turn_away_mode_off": [],
        },
        title="My template",
        version=3,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("water_heater.my_template")
    assert state.state == "eco"
    assert state.attributes["temperature"] == 50
    assert state.attributes["min_temp"] == 40.0
    assert state.attributes["away_mode"] == "on"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    on_off_section = schema["on_off_actions"]
    temperature_section = schema["temperature_options"]
    away_mode_section = schema["away_mode_options"]
    assert on_off_section.options == {"collapsed": True}
    assert temperature_section.options == {"collapsed": True}
    assert away_mode_section.options == {"collapsed": True}
    assert (
        get_schema_suggested_value(schema, "operation_list")
        == "{{ ['off', 'eco', 'electric'] }}"
    )
    assert get_schema_suggested_value(on_off_section.schema.schema, "turn_on") == []
    assert (
        get_schema_suggested_value(temperature_section.schema.schema, "min_temperature")
        == 40.0
    )
    assert (
        get_schema_suggested_value(away_mode_section.schema.schema, "away_mode")
        == "{{ 'on' }}"
    )

    # The operation mode and target temperature are changed, the minimum
    # temperature and the on/off and away mode sections are cleared
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "operation_list": "{{ ['off', 'eco', 'electric'] }}",
            "operation_mode": "{{ 'electric' }}",
            "set_operation_mode": [],
            "on_off_actions": {},
            "temperature_options": {
                "target_temperature": "{{ 55 }}",
                "set_temperature": [],
            },
            "away_mode_options": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "water_heater",
        "operation_list": "{{ ['off', 'eco', 'electric'] }}",
        "operation_mode": "{{ 'electric' }}",
        "set_operation_mode": [],
        "target_temperature": "{{ 55 }}",
        "set_temperature": [],
    }
    await hass.async_block_till_done()

    # The entry is reloaded with the edited options
    state = hass.states.get("water_heater.my_template")
    assert state.state == "electric"
    assert state.attributes["temperature"] == 55
    # The cleared minimum temperature falls back to the default
    assert state.attributes["min_temp"] == 43.3
    assert "away_mode" not in state.attributes


async def test_options_water_heater_additional_options_migrated(
    hass: HomeAssistant,
) -> None:
    """Test v2 water heater additional options move to their sections."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "water_heater",
            "operation_list": "{{ ['off', 'eco'] }}",
            "set_operation_mode": [],
            "additional_options": {
                "availability": "{{ True }}",
                "min_temperature": 40.0,
                "max_temperature": 60.0,
                "away_mode": "{{ 'off' }}",
                "turn_away_mode_on": [],
                "turn_away_mode_off": [],
            },
        },
        title="My template",
        version=2,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (config_entry.version, config_entry.minor_version) == (3, 1)
    state = hass.states.get("water_heater.my_template")
    assert state.attributes["min_temp"] == 40.0
    assert state.attributes["max_temp"] == 60.0
    assert state.attributes["away_mode"] == "off"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    temperature_section = schema["temperature_options"]
    away_mode_section = schema["away_mode_options"]
    additional_section = schema["additional_options"]
    assert (
        get_schema_suggested_value(temperature_section.schema.schema, "min_temperature")
        == 40.0
    )
    assert (
        get_schema_suggested_value(temperature_section.schema.schema, "max_temperature")
        == 60.0
    )
    assert (
        get_schema_suggested_value(away_mode_section.schema.schema, "away_mode")
        == "{{ 'off' }}"
    )
    assert (
        get_schema_suggested_value(additional_section.schema.schema, "availability")
        == "{{ True }}"
    )
    assert list(additional_section.schema.schema) == [
        "availability",
        "icon",
        "picture",
    ]


async def test_config_flow_water_heater_on_off_actions_inclusive(
    hass: HomeAssistant,
) -> None:
    """Test the water heater on/off actions must be set together."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "water_heater"}
    )

    with pytest.raises(InvalidData, match="on_off_actions"):
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "name": "My template",
                "operation_list": "{{ ['off', 'eco'] }}",
                "set_operation_mode": [],
                "on_off_actions": {"turn_on": []},
            },
        )


@pytest.mark.parametrize(
    "fan_speed_input",
    [
        pytest.param(
            {"fan_speeds": ["high"], "set_fan_speed": []}, id="complete_group"
        ),
        pytest.param({}, id="remove_group"),
    ],
)
async def test_options_vacuum_incomplete_fan_speed(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    fan_speed_input: dict[str, Any],
) -> None:
    """Test editing a vacuum helper with incomplete fan speed options."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "vacuum",
            "start": [],
            "set_fan_speed": [],
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    issue_id = (
        f"{DEPRECATED_HELPER_INCOMPLETE_FAN_SPEED_ISSUE_ID}_{config_entry.entry_id}"
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "start": [],
            "fan_speed_options": {"set_fan_speed": [], "fan_speeds": []},
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "fan_speeds_required"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"start": [], "fan_speed_options": fan_speed_input},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "vacuum",
        "start": [],
        **fan_speed_input,
    }
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


def _assert_number_unit_of_measurement_context(data_schema: probatio.Schema) -> None:
    """Assert the unit of measurement and device class selectors filter each other."""
    # Serialize the form the way it is sent to the frontend
    fields = {
        field["name"]: field
        for field in probatio.to_field_list(
            data_schema, custom_serializer=cv.custom_serializer
        )
    }
    assert fields["unit_of_measurement"]["selector"]["unit_of_measurement"][
        "context"
    ] == {"filter_device_class": "device_class"}
    # The frontend reads the context value from a sibling field in the same form
    assert (
        next(iter(fields["device_class"]["selector"]))
        in selector.UnitOfMeasurementSelector().allowed_context_keys[
            "filter_device_class"
        ]
    )
    assert fields["device_class"]["selector"]["device_class"]["context"] == {
        "filter_unit_of_measurement": "unit_of_measurement"
    }
    assert (
        next(iter(fields["unit_of_measurement"]["selector"]))
        in selector.DeviceClassSelector.allowed_context_keys[
            "filter_unit_of_measurement"
        ]
    )


@pytest.mark.parametrize(
    ("device_class_input", "unit_of_measurement"),
    [
        pytest.param({"device_class": "distance"}, "cm", id="device_class_unit"),
        pytest.param(
            {"device_class": "distance"}, "cats", id="device_class_custom_unit"
        ),
        pytest.param({}, "cats", id="custom_unit"),
    ],
)
async def test_config_flow_number_unit_of_measurement(
    hass: HomeAssistant,
    device_class_input: dict[str, str],
    unit_of_measurement: str,
) -> None:
    """Test setting the number unit of measurement in the config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "number"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "number"

    _assert_number_unit_of_measurement_context(result["data_schema"])

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "My template",
            **NUMBER_OPTIONS,
            **device_class_input,
            "unit_of_measurement": unit_of_measurement,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": "number",
        **NUMBER_OPTIONS,
        **device_class_input,
        "unit_of_measurement": unit_of_measurement,
    }

    state = hass.states.get("number.my_template")
    assert state.attributes["unit_of_measurement"] == unit_of_measurement


@pytest.mark.parametrize(
    ("device_class_input", "unit_of_measurement"),
    [
        pytest.param({"device_class": "distance"}, "m", id="device_class_unit"),
        pytest.param(
            {"device_class": "distance"}, "cats", id="device_class_custom_unit"
        ),
        pytest.param({}, "cats", id="custom_unit"),
    ],
)
async def test_options_number_unit_of_measurement(
    hass: HomeAssistant,
    device_class_input: dict[str, str],
    unit_of_measurement: str,
) -> None:
    """Test changing the number unit of measurement in the options flow."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "number",
            **NUMBER_OPTIONS,
            "device_class": "distance",
            "unit_of_measurement": "cm",
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "number"

    _assert_number_unit_of_measurement_context(result["data_schema"])

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            **NUMBER_OPTIONS,
            **device_class_input,
            "unit_of_measurement": unit_of_measurement,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "number",
        **NUMBER_OPTIONS,
        **device_class_input,
        "unit_of_measurement": unit_of_measurement,
    }

    state = hass.states.get("number.my_template")
    assert state.attributes["unit_of_measurement"] == unit_of_measurement


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "extra_user_input",
        "input_states",
        "template_states",
        "extra_attributes",
        "listeners",
    ),
    [
        (
            "binary_sensor",
            (
                "{{ states.binary_sensor.one.state == 'on'"
                " or states.binary_sensor.two.state == 'on' }}"
            ),
            {},
            {"one": "on", "two": "off"},
            ["off", "on"],
            [{}, {}],
            [["one", "two"], ["one"]],
        ),
        (
            "sensor",
            "{{ float(states('sensor.one'), 0.0) + float(states('sensor.two'), 0.0) }}",
            {},
            {"one": "30.0", "two": "20.0"},
            ["0.0", "30.0", "50.0"],
            [{}, {}],
            [["one", "two"], ["one", "two"]],
        ),
    ],
)
async def test_config_flow_preview(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    state_template: str,
    extra_user_input: dict[str, Any],
    input_states: dict[str, Any],
    template_states: str,
    extra_attributes: list[dict[str, Any]],
    listeners: list[list[str]],
) -> None:
    """Test the config flow preview."""
    client = await hass_ws_client(hass)

    hass.states.async_set("binary_sensor.available", "on")
    await hass.async_block_till_done()

    input_entities = ["one", "two"]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert result["errors"] is None
    assert result["preview"] == "template"

    additional_options = {
        "additional_options": {
            "availability": "{{ is_state('binary_sensor.available', 'on') }}",
            "icon": "{{ 'mdi:check' }}",
            "picture": "{{ '/local/picture.png' }}",
        }
    }
    appearance_attributes = {
        "icon": "mdi:check",
        "entity_picture": "/local/picture.png",
    }

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": {
                "name": "My template",
                "state": state_template,
                **additional_options,
            }
            | extra_user_input,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    entities = [f"{template_type}.{_id}" for _id in listeners[0]]
    entities.append("binary_sensor.available")

    msg = await client.receive_json()
    assert msg["event"] == {
        "attributes": {"friendly_name": "My template"}
        | appearance_attributes
        | extra_attributes[0],
        "domain": template_type,
        "listeners": {
            "all": False,
            "domains": [],
            "entities": unordered(entities),
            "time": False,
        },
        "state": template_states[0],
    }

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[input_entity], {}
        )
        await hass.async_block_till_done()

    entities = [f"{template_type}.{_id}" for _id in listeners[1]]
    entities.append("binary_sensor.available")

    for template_state in template_states[1:]:
        msg = await client.receive_json()
        assert msg["event"] == {
            "attributes": {"friendly_name": "My template"}
            | appearance_attributes
            | extra_attributes[0]
            | extra_attributes[1],
            "domain": template_type,
            "listeners": {
                "all": False,
                "domains": [],
                "entities": unordered(entities),
                "time": False,
            },
            "state": template_state,
        }
    assert len(hass.states.async_all()) == 3

    # Test preview availability.
    hass.states.async_set("binary_sensor.available", "off")
    await hass.async_block_till_done()

    msg = await client.receive_json()
    assert msg["event"] == {
        "attributes": {"friendly_name": "My template"}
        | appearance_attributes
        | extra_attributes[0]
        | extra_attributes[1],
        "domain": template_type,
        "listeners": {
            "all": False,
            "domains": [],
            "entities": unordered(entities),
            "time": False,
        },
        "state": STATE_UNAVAILABLE,
    }

    assert len(hass.states.async_all()) == 3


EARLY_END_ERROR = "invalid template (TemplateSyntaxError: unexpected 'end of template')"
INVALID_TEMPLATE_ERROR = (
    "invalid template (TemplateSyntaxError: unexpected end of template, "
    "expected 'end of print statement'.)"
)
WATER_HEATER_REQUIRED = {
    "operation_list": "{{ ['off', 'eco'] }}",
    "set_operation_mode": [],
}
CLIMATE_HVAC_MODE_INPUT = {
    "hvac_mode_options": {"hvac_modes": "{{ ['off', 'heat'] }}", "set_hvac_mode": []}
}
COVER_OPEN_CLOSE_INPUT = {"open_cover": [], "close_cover": []}
INVALID_ACTION = [{}]
UNKNOWN_DEVICE_ACTION = [
    {
        "device_id": "unknown_device",
        "domain": "light",
        "entity_id": "light.one",
        "type": "turn_off",
    }
]
REQUIRED_OPTION_ERROR = (
    "Required option: '{0}' is missing for option '{1}'. "
    "Remove '{1}' from your config or add '{0}'."
)


@pytest.mark.parametrize(
    ("template_type", "state_template", "extra_user_input", "error"),
    [
        pytest.param(
            "cover",
            "{{ 'open' }}",
            {"open_cover": INVALID_ACTION, "close_cover": []},
            {"open_cover": "Unable to determine action at '[0]'"},
            id="cover_invalid_action",
        ),
        pytest.param(
            "cover",
            "{{ 'open' }}",
            {"position_options": {"set_cover_position": INVALID_ACTION}},
            {"set_cover_position": "Unable to determine action at '[0]'"},
            id="cover_invalid_action_in_section",
        ),
        pytest.param(
            "lock",
            "{{ 'locked' }}",
            {"lock": [], "unlock": UNKNOWN_DEVICE_ACTION},
            {"unlock": "Unknown device 'unknown_device' at '[0]'"},
            id="lock_unknown_device",
        ),
        ("binary_sensor", "{{", {}, {"state": EARLY_END_ERROR}),
        ("sensor", "{{", {}, {"state": EARLY_END_ERROR}),
        (
            "cover",
            "{{ 'open' }}",
            {},
            {
                "open_cover": (
                    "at least one of ['open_cover', 'set_cover_position'] is required"
                )
            },
        ),
        (
            "cover",
            "{{ 'open' }}",
            {**COVER_OPEN_CLOSE_INPUT, "tilt_options": {"tilt": "{{ 50 }}"}},
            {"tilt": REQUIRED_OPTION_ERROR.format("set_cover_tilt_position", "tilt")},
        ),
        (
            "cover",
            "{{ 'open' }}",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {
                    "tilt_start_angle": "{{ -45 }}",
                    "tilt_end_angle": "{{ 45 }}",
                },
            },
            {
                "tilt_start_angle": REQUIRED_OPTION_ERROR.format(
                    "set_cover_tilt_position", "tilt_start_angle"
                ),
                "tilt_end_angle": REQUIRED_OPTION_ERROR.format(
                    "set_cover_tilt_position", "tilt_end_angle"
                ),
            },
        ),
        (
            "cover",
            "{{ 'open' }}",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {
                    "set_cover_tilt_position": [],
                    "tilt_start_angle": "{{ -45 }}",
                },
            },
            {
                "tilt_start_angle": REQUIRED_OPTION_ERROR.format(
                    "tilt_end_angle", "tilt_start_angle"
                ),
            },
        ),
        (
            "cover",
            "{{ 'open' }}",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {"tilt_start_angle": "{{ -45 }}"},
            },
            {
                "tilt_start_angle": REQUIRED_OPTION_ERROR.format(
                    "set_cover_tilt_position", "tilt_start_angle"
                ),
            },
        ),
        (
            "light",
            "",
            {"hs_options": {"hs": "{{ (40, 50) }}"}},
            {"hs": REQUIRED_OPTION_ERROR.format("set_hs", "hs")},
        ),
        (
            "light",
            "",
            {"brightness_options": {"level": "{{ 100 }}"}},
            {"level": REQUIRED_OPTION_ERROR.format("set_level", "level")},
        ),
        (
            "light",
            "",
            {"color_temperature_options": {"temperature_kelvin": "{{ 3000 }}"}},
            {
                "temperature_kelvin": REQUIRED_OPTION_ERROR.format(
                    "set_temperature", "temperature_kelvin"
                )
            },
        ),
        (
            "media_player",
            "",
            {"source_options": {"source": "{{ 'TV' }}"}},
            {"source": REQUIRED_OPTION_ERROR.format("source_list", "source")},
        ),
        (
            "media_player",
            "",
            {"source_options": {"select_source": []}},
            {
                "select_source": REQUIRED_OPTION_ERROR.format(
                    "source_list", "select_source"
                )
            },
        ),
        (
            "vacuum",
            "",
            {"start": [], "fan_speed_options": {"fan_speed": "{{ 'high' }}"}},
            {"fan_speed": REQUIRED_OPTION_ERROR.format("fan_speeds", "fan_speed")},
        ),
        (
            "vacuum",
            "",
            {
                "start": [],
                "fan_speed_options": {"set_fan_speed": [], "fan_speeds": []},
            },
            {
                "set_fan_speed": REQUIRED_OPTION_ERROR.format(
                    "fan_speeds", "set_fan_speed"
                )
            },
        ),
        (
            "vacuum",
            "",
            {"start": [], "fan_speed_options": {"fan_speeds": ["high"]}},
            {"fan_speeds": REQUIRED_OPTION_ERROR.format("set_fan_speed", "fan_speeds")},
        ),
        (
            "media_player",
            "",
            {"volume_options": {"volume_up": []}},
            {"volume_up": REQUIRED_OPTION_ERROR.format("volume_down", "volume_up")},
        ),
        (
            "media_player",
            "",
            {"volume_options": {"volume_down": []}},
            {"volume_down": REQUIRED_OPTION_ERROR.format("volume_up", "volume_down")},
        ),
        (
            "climate",
            "",
            {
                **CLIMATE_HVAC_MODE_INPUT,
                "temperature_options": {"target_temperature": "{{ 20 }}"},
            },
            {
                "target_temperature": REQUIRED_OPTION_ERROR.format(
                    "set_temperature", "target_temperature"
                )
            },
        ),
        (
            "water_heater",
            "",
            {
                **WATER_HEATER_REQUIRED,
                "temperature_options": {"target_temperature": "{{ 50 }}"},
            },
            {
                "target_temperature": REQUIRED_OPTION_ERROR.format(
                    "set_temperature", "target_temperature"
                )
            },
        ),
        (
            "water_heater",
            "",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {"away_mode": "{{ 'on' }}"},
            },
            {
                "away_mode": REQUIRED_OPTION_ERROR.format(
                    "turn_away_mode_on", "away_mode"
                )
            },
        ),
        (
            "water_heater",
            "",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {"turn_away_mode_on": []},
            },
            {
                "turn_away_mode_on": REQUIRED_OPTION_ERROR.format(
                    "turn_away_mode_off", "turn_away_mode_on"
                )
            },
        ),
        (
            "sensor",
            "",
            {"device_class": "aqi", "unit_of_measurement": "cats"},
            {
                "unit_of_measurement": (
                    "'cats' is not a valid unit for device class 'aqi'; "
                    "expected no unit of measurement"
                ),
            },
        ),
        (
            "sensor",
            "",
            {"device_class": "temperature", "unit_of_measurement": "cats"},
            {
                "unit_of_measurement": (
                    "'cats' is not a valid unit for device class 'temperature'; "
                    "expected one of 'K', '°C', '°F'"
                ),
            },
        ),
        (
            "sensor",
            "",
            {"device_class": "timestamp", "state_class": "measurement"},
            {
                "state_class": (
                    "'measurement' is not a valid state class for device class "
                    "'timestamp'; expected no state class"
                ),
            },
        ),
        (
            "sensor",
            "",
            {"device_class": "aqi", "state_class": "total"},
            {
                "state_class": (
                    "'total' is not a valid state class for device class "
                    "'aqi'; expected 'measurement'"
                ),
            },
        ),
        (
            "sensor",
            "",
            {"device_class": "energy", "state_class": "measurement"},
            {
                "state_class": (
                    "'measurement' is not a valid state class for device class "
                    "'energy'; expected one of 'total', 'total_increasing'"
                ),
                "unit_of_measurement": (
                    "'None' is not a valid unit for device class 'energy'; "
                    "expected one of 'cal', 'Gcal', 'GJ', 'GWh', 'J',"
                    " 'kcal', 'kJ', 'kWh', 'Mcal', 'MJ', 'MWh',"
                    " 'mWh', 'thm', 'TWh', 'Wh'"
                ),
            },
        ),
        (
            "sensor",
            "{{ 1 }}",
            {"additional_options": None},
            {"additional_options": "expected a mapping"},
        ),
        (
            "sensor",
            "{{ 1 }}",
            {"state_class": None},
            {"state_class": "expected str"},
        ),
        (
            "climate",
            "",
            {
                "hvac_mode_options": {
                    "hvac_modes": "{{ ['off'] ",
                    "hvac_mode": "{{ 'off' ",
                    "set_hvac_mode": [],
                }
            },
            {
                "hvac_modes": INVALID_TEMPLATE_ERROR,
                "hvac_mode": INVALID_TEMPLATE_ERROR,
            },
        ),
    ],
)
async def test_config_flow_preview_bad_input(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    state_template: str,
    extra_user_input: dict[str, str],
    error: dict[str, str],
) -> None:
    """Test the config flow preview."""
    client = await hass_ws_client(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": {"name": "My template", "state": state_template}
            | extra_user_input,
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_user_input",
        "message": error,
    }


@pytest.mark.parametrize(
    ("user_input", "error", "valid_input"),
    [
        pytest.param(
            {"device_class": "aqi", "unit_of_measurement": "cats"},
            "unit_of_measurement_invalid",
            {"device_class": "aqi"},
            id="unit_not_allowed",
        ),
        pytest.param(
            {"device_class": "temperature", "unit_of_measurement": "cats"},
            "unit_of_measurement_invalid",
            {"device_class": "temperature", "unit_of_measurement": "°C"},
            id="invalid_unit",
        ),
        pytest.param(
            {"device_class": "timestamp", "state_class": "measurement"},
            "state_class_invalid",
            {"device_class": "timestamp", "state": "{{ now().isoformat() }}"},
            id="state_class_not_allowed",
        ),
        pytest.param(
            {"device_class": "aqi", "state_class": "total"},
            "state_class_invalid",
            {"device_class": "aqi", "state_class": "measurement"},
            id="invalid_state_class",
        ),
    ],
)
async def test_config_flow_sensor_invalid_device_class_options(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    error: str,
    valid_input: dict[str, Any],
) -> None:
    """Test the sensor config flow shows an error for invalid device class options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "sensor"},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", "state": "{{ 1 }}", **user_input},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", "state": "{{ 1 }}", **valid_input},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": "sensor",
        "state": "{{ 1 }}",
        **valid_input,
    }


async def test_options_flow_sensor_invalid_device_class_options(
    hass: HomeAssistant,
) -> None:
    """Test the sensor options flow shows an error for invalid device class options."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "sensor",
            "state": "{{ 20 }}",
            "device_class": "temperature",
            "unit_of_measurement": "°C",
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 20 }}",
            "device_class": "temperature",
            "unit_of_measurement": "cats",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unit_of_measurement_invalid"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 20 }}",
            "device_class": "temperature",
            "unit_of_measurement": "°F",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "sensor",
        "state": "{{ 20 }}",
        "device_class": "temperature",
        "unit_of_measurement": "°F",
    }


LIGHT_ACTIONS = {"turn_on": [], "turn_off": []}

LIGHT_REQUIRED_ACTIONS = pytest.mark.parametrize(
    ("section", "user_input", "error", "missing_option"),
    [
        pytest.param(
            "hs_options",
            {"hs": "{{ (40, 50) }}"},
            "hs_action_required",
            {"set_hs": []},
            id="hs",
        ),
        pytest.param(
            "brightness_options",
            {"level": "{{ 100 }}"},
            "level_action_required",
            {"set_level": []},
            id="level",
        ),
        pytest.param(
            "color_temperature_options",
            {"temperature_kelvin": "{{ 3000 }}"},
            "temperature_action_required",
            {"set_temperature": []},
            id="temperature_kelvin",
        ),
    ],
)


@LIGHT_REQUIRED_ACTIONS
async def test_config_flow_light_required_actions(
    hass: HomeAssistant,
    section: str,
    user_input: dict[str, Any],
    error: str,
    missing_option: dict[str, Any],
) -> None:
    """Test the light config flow rejects options without their action."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "light"},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", **LIGHT_ACTIONS, section: user_input},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "My template",
            **LIGHT_ACTIONS,
            section: {**user_input, **missing_option},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": "light",
        **LIGHT_ACTIONS,
        **user_input,
        **missing_option,
    }


@pytest.mark.parametrize(
    ("section", "user_input", "error", "missing_option"),
    [
        pytest.param(
            "source_options",
            {"source": "{{ 'TV' }}"},
            "source_list_required",
            {"source_list": "{{ ['TV'] }}"},
            id="source_without_list",
        ),
        pytest.param(
            "source_options",
            {"select_source": []},
            "source_list_required",
            {"source_list": "{{ ['TV'] }}"},
            id="select_source_without_list",
        ),
        pytest.param(
            "volume_options",
            {"volume_up": []},
            "volume_up_and_down_required",
            {"volume_down": []},
            id="volume_up_only",
        ),
        pytest.param(
            "volume_options",
            {"volume_down": []},
            "volume_up_and_down_required",
            {"volume_up": []},
            id="volume_down_only",
        ),
    ],
)
async def test_config_flow_media_player_required_options(
    hass: HomeAssistant,
    section: str,
    user_input: dict[str, Any],
    error: str,
    missing_option: dict[str, Any],
) -> None:
    """Test media player options are rejected without the option they require."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "media_player"},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", section: user_input},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", section: {**user_input, **missing_option}},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": "media_player",
        **user_input,
        **missing_option,
    }


@pytest.mark.parametrize(
    ("template_type", "user_input", "error", "fixed_input", "options"),
    [
        pytest.param(
            "cover",
            {"state": "{{ 'open' }}"},
            "open_or_position_action_required",
            {
                "state": "{{ 'open' }}",
                "position_options": {"set_cover_position": []},
            },
            {"state": "{{ 'open' }}", "set_cover_position": []},
            id="cover_without_open_or_position_action",
        ),
        pytest.param(
            "cover",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {"open_tilt_position": "{{ 80 }}"},
            },
            "tilt_action_required",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {
                    "open_tilt_position": "{{ 80 }}",
                    "set_cover_tilt_position": [],
                },
            },
            {
                **COVER_OPEN_CLOSE_INPUT,
                "open_tilt_position": "{{ 80 }}",
                "set_cover_tilt_position": [],
            },
            id="cover_tilt_option_without_tilt_action",
        ),
        pytest.param(
            "cover",
            {**COVER_OPEN_CLOSE_INPUT, "tilt_options": {"tilt": "{{ 50 }}"}},
            "tilt_action_required",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {"tilt": "{{ 50 }}", "set_cover_tilt_position": []},
            },
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt": "{{ 50 }}",
                "set_cover_tilt_position": [],
            },
            id="cover_tilt_without_tilt_action",
        ),
        pytest.param(
            "cover",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {
                    "set_cover_tilt_position": [],
                    "tilt_end_angle": "{{ 45 }}",
                },
            },
            "tilt_angles_required",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {
                    "set_cover_tilt_position": [],
                    "tilt_start_angle": "{{ -45 }}",
                    "tilt_end_angle": "{{ 45 }}",
                },
            },
            {
                **COVER_OPEN_CLOSE_INPUT,
                "set_cover_tilt_position": [],
                "tilt_start_angle": "{{ -45 }}",
                "tilt_end_angle": "{{ 45 }}",
            },
            id="cover_one_tilt_angle",
        ),
        pytest.param(
            "climate",
            {
                **CLIMATE_HVAC_MODE_INPUT,
                "temperature_options": {"target_temperature": "{{ 20 }}"},
            },
            "set_temperature_required",
            {
                **CLIMATE_HVAC_MODE_INPUT,
                "temperature_options": {
                    "target_temperature": "{{ 20 }}",
                    "set_temperature": [],
                },
            },
            {
                "hvac_modes": "{{ ['off', 'heat'] }}",
                "set_hvac_mode": [],
                "target_temperature": "{{ 20 }}",
                "set_temperature": [],
            },
            id="climate_target_temperature_without_action",
        ),
        pytest.param(
            "water_heater",
            {
                **WATER_HEATER_REQUIRED,
                "temperature_options": {"target_temperature": "{{ 50 }}"},
            },
            "set_temperature_required",
            {
                **WATER_HEATER_REQUIRED,
                "temperature_options": {
                    "target_temperature": "{{ 50 }}",
                    "set_temperature": [],
                },
            },
            {
                **WATER_HEATER_REQUIRED,
                "target_temperature": "{{ 50 }}",
                "set_temperature": [],
            },
            id="water_heater_target_temperature_without_action",
        ),
        pytest.param(
            "water_heater",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {"away_mode": "{{ 'on' }}"},
            },
            "away_mode_actions_required",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {
                    "away_mode": "{{ 'on' }}",
                    "turn_away_mode_on": [],
                    "turn_away_mode_off": [],
                },
            },
            {
                **WATER_HEATER_REQUIRED,
                "away_mode": "{{ 'on' }}",
                "turn_away_mode_on": [],
                "turn_away_mode_off": [],
            },
            id="water_heater_away_mode_without_actions",
        ),
        pytest.param(
            "water_heater",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {"turn_away_mode_on": []},
            },
            "away_mode_actions_required",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {
                    "turn_away_mode_on": [],
                    "turn_away_mode_off": [],
                },
            },
            {
                **WATER_HEATER_REQUIRED,
                "turn_away_mode_on": [],
                "turn_away_mode_off": [],
            },
            id="water_heater_away_mode_on_only",
        ),
        pytest.param(
            "water_heater",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {"turn_away_mode_off": []},
            },
            "away_mode_actions_required",
            {
                **WATER_HEATER_REQUIRED,
                "away_mode_options": {
                    "turn_away_mode_on": [],
                    "turn_away_mode_off": [],
                },
            },
            {
                **WATER_HEATER_REQUIRED,
                "turn_away_mode_on": [],
                "turn_away_mode_off": [],
            },
            id="water_heater_away_mode_off_only",
        ),
    ],
)
async def test_config_flow_required_options_in_sections(
    hass: HomeAssistant,
    template_type: str,
    user_input: dict[str, Any],
    error: str,
    fixed_input: dict[str, Any],
    options: dict[str, Any],
) -> None:
    """Test options in sections are rejected without the option they require."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", **user_input},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", **fixed_input},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": template_type,
        **options,
    }


@pytest.mark.parametrize(
    ("user_input", "error", "missing_option"),
    [
        pytest.param(
            {"fan_speed": "{{ 'high' }}", "set_fan_speed": []},
            "fan_speeds_required",
            {"fan_speeds": ["high"]},
            id="fan_speed_without_fan_speeds",
        ),
        pytest.param(
            {"set_fan_speed": []},
            "fan_speeds_required",
            {"fan_speeds": ["high"]},
            id="set_fan_speed_without_fan_speeds",
        ),
        pytest.param(
            {"set_fan_speed": [], "fan_speeds": []},
            "fan_speeds_required",
            {"fan_speeds": ["high"]},
            id="set_fan_speed_with_empty_fan_speeds",
        ),
        pytest.param(
            {"fan_speeds": ["high"]},
            "set_fan_speed_required",
            {"set_fan_speed": []},
            id="fan_speeds_without_set_fan_speed",
        ),
    ],
)
async def test_config_flow_vacuum_required_options(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    error: str,
    missing_option: dict[str, Any],
) -> None:
    """Test vacuum fan speed options are rejected without the option they require."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "vacuum"},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "My template", "start": [], "fan_speed_options": user_input},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "My template",
            "start": [],
            "fan_speed_options": {**user_input, **missing_option},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": "vacuum",
        "start": [],
        **user_input,
        **missing_option,
    }


@LIGHT_REQUIRED_ACTIONS
async def test_options_light_required_actions(
    hass: HomeAssistant,
    section: str,
    user_input: dict[str, Any],
    error: str,
    missing_option: dict[str, Any],
) -> None:
    """Test the light options flow rejects options without their action."""
    config_entry = MockConfigEntry(
        data={}, domain=DOMAIN, options=LIGHT_OPTIONS, title="My template"
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={**LIGHT_ACTIONS, section: user_input}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={**LIGHT_ACTIONS, section: {**user_input, **missing_option}},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "light",
        **LIGHT_ACTIONS,
        **user_input,
        **missing_option,
    }


async def test_options_cover_required_action(hass: HomeAssistant) -> None:
    """Test the cover options flow rejects a cover without open or position actions."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            "state": "{{ 'open' }}",
            "open_cover": [],
            "close_cover": [],
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"state": "{{ 'open' }}"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "open_or_position_action_required"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "state": "{{ 'open' }}",
            "position_options": {"set_cover_position": []},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "name": "My template",
        "template_type": "cover",
        "state": "{{ 'open' }}",
        "set_cover_position": [],
    }


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "input_states",
        "template_states",
        "error_events",
    ),
    [
        (
            "sensor",
            "{{ float(states('sensor.one')) + float(states('sensor.two')) }}",
            {"one": "30.0", "two": "20.0"},
            ["50.0"],
            [
                (
                    "ValueError: Template error: float got invalid input 'unknown' "
                    "when rendering template '{{ float(states('sensor.one')) + "
                    "float(states('sensor.two')) }}' but no default was specified"
                )
            ],
        ),
    ],
)
async def test_config_flow_preview_template_startup_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    state_template: str,
    input_states: dict[str, str],
    template_states: list[str],
    error_events: list[str],
) -> None:
    """Test the config flow preview."""
    client = await hass_ws_client(hass)

    input_entities = ["one", "two"]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": {"name": "My template", "state": state_template},
        }
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]

    for error_event in error_events:
        msg = await client.receive_json()
        assert msg["type"] == "event"
        assert msg["event"] == {"error": error_event}

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[input_entity], {}
        )

    msg = await client.receive_json()
    assert msg["type"] == "event"
    assert msg["event"]["state"] == template_states[0]


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "input_states",
        "template_states",
        "error_events",
    ),
    [
        (
            "sensor",
            "{{ float(states('sensor.one')) > 30 and undefined_function() }}",
            [{"one": "30.0", "two": "20.0"}, {"one": "35.0", "two": "20.0"}],
            ["False"],
            ["UndefinedError: 'undefined_function' is undefined"],
        ),
    ],
)
async def test_config_flow_preview_template_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    state_template: str,
    input_states: list[dict[str, str]],
    template_states: list[str],
    error_events: list[str],
) -> None:
    """Test the config flow preview."""
    client = await hass_ws_client(hass)

    input_entities = ["one", "two"]

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[0][input_entity], {}
        )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": {"name": "My template", "state": state_template},
        }
    )
    msg = await client.receive_json()
    assert msg["type"] == "result"
    assert msg["success"]

    msg = await client.receive_json()
    assert msg["type"] == "event"
    assert msg["event"]["state"] == template_states[0]

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[1][input_entity], {}
        )

    for error_event in error_events:
        msg = await client.receive_json()
        assert msg["type"] == "event"
        assert msg["event"] == {"error": error_event}


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "extra_user_input",
    ),
    [
        (
            "sensor",
            "{{ 1.0 / states('sensor.one') | float(0.0) }}",
            {"unit_of_measurement": "°C"},
        ),
    ],
)
async def test_config_flow_preview_bad_state(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    state_template: str,
    extra_user_input: dict[str, Any],
) -> None:
    """Test the config flow preview."""
    client = await hass_ws_client(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": template_type},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == template_type
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": {"name": "My template", "state": state_template}
            | extra_user_input,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    msg = await client.receive_json()
    assert msg["event"] == {"error": "ZeroDivisionError: division by zero"}


@pytest.mark.parametrize(
    (
        "template_type",
        "old_state_template",
        "new_state_template",
        "extra_config_flow_data",
        "extra_user_input",
        "input_states",
        "template_state",
        "extra_attributes",
        "listeners",
    ),
    [
        (
            "binary_sensor",
            (
                "{{ states('binary_sensor.one') == 'on'"
                " or states('binary_sensor.two') == 'on' }}"
            ),
            (
                "{{ states('binary_sensor.one') == 'on'"
                " and states('binary_sensor.two') == 'on' }}"
            ),
            {},
            {},
            {"one": "on", "two": "off"},
            "off",
            {},
            ["one", "two"],
        ),
        (
            "sensor",
            "{{ float(states('sensor.one')) + float(states('sensor.two')) }}",
            "{{ float(states('sensor.one')) - float(states('sensor.two')) }}",
            {},
            {},
            {"one": "30.0", "two": "20.0"},
            "10.0",
            {},
            ["one", "two"],
        ),
    ],
)
async def test_option_flow_preview(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    old_state_template: str,
    new_state_template: str,
    extra_config_flow_data: dict[str, Any],
    extra_user_input: dict[str, Any],
    input_states: dict[str, Any],
    template_state: str,
    extra_attributes: dict[str, Any],
    listeners: list[str],
) -> None:
    """Test the option flow preview."""
    client = await hass_ws_client(hass)

    input_entities = ["one", "two"]

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "state": old_state_template,
            "template_type": template_type,
        }
        | extra_config_flow_data,
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["preview"] == "template"

    for input_entity in input_entities:
        hass.states.async_set(
            f"{template_type}.{input_entity}", input_states[input_entity], {}
        )

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {
                "state": new_state_template,
                "additional_options": {
                    "icon": "{{ 'mdi:check' }}",
                    "picture": "{{ '/local/picture.png' }}",
                },
            }
            | extra_user_input,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    msg = await client.receive_json()
    assert msg["event"] == {
        "attributes": {
            "friendly_name": "My template",
            "icon": "mdi:check",
            "entity_picture": "/local/picture.png",
        }
        | extra_attributes,
        "domain": template_type,
        "listeners": {
            "all": False,
            "domains": [],
            "entities": unordered([f"{template_type}.{_id}" for _id in listeners]),
            "time": False,
        },
        "state": template_state,
    }
    assert len(hass.states.async_all()) == 3


async def test_option_flow_preview_cover_stored_device_class(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the options flow preview keeps the device class the form does not show."""
    client = await hass_ws_client(hass)
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            "state": "{{ 'open' }}",
            **COVER_OPEN_CLOSE_INPUT,
            "device_class": "garage",
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert "device_class" not in result["data_schema"].schema

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {"state": "{{ 'closed' }}", **COVER_OPEN_CLOSE_INPUT},
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    msg = await client.receive_json()
    assert msg["event"]["state"] == "closed"
    assert msg["event"]["attributes"]["device_class"] == "garage"


async def test_option_flow_preview_light_deprecated_temperature(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the options flow preview of a light helper with a temperature in mireds."""
    client = await hass_ws_client(hass)
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={**LIGHT_OPTIONS, "temperature": "{{ 500 }}"},
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {
                "state": "{{ true }}",
                "turn_on": [],
                "turn_off": [],
                "color_temperature_options": {
                    "set_temperature": [],
                    "temperature": "{{ 500 }}",
                },
            },
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    msg = await client.receive_json()
    assert msg["event"]["state"] == "on"
    assert msg["event"]["attributes"]["color_temp_kelvin"] == 2000


async def test_option_flow_sensor_preview_config_entry_removed(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the option flow preview where the config entry is removed."""
    client = await hass_ws_client(hass)

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "state": "Hello!",
            "template_type": "sensor",
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["preview"] == "template"

    await hass.config_entries.async_remove(config_entry.entry_id)

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {"state": "Goodbye!"},
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {"code": "home_assistant_error", "message": "Unknown error"}


@pytest.mark.parametrize(
    (
        "template_type",
        "state_template",
        "extra_input",
        "extra_options",
    ),
    [
        (
            "sensor",
            {"state": "{{ 15 }}"},
            {},
            {},
        ),
        (
            "binary_sensor",
            {"state": "{{ false }}"},
            {},
            {},
        ),
        (
            "button",
            {},
            {},
            {},
        ),
        (
            "climate",
            {},
            {
                "hvac_mode_options": {
                    "hvac_mode": "{{ states('climate.one') }}",
                    "hvac_modes": "{{ ['off', 'heat', 'cool', 'heat_cool'] }}",
                    "set_hvac_mode": [],
                }
            },
            {
                "hvac_mode": "{{ states('climate.one') }}",
                "hvac_modes": "{{ ['off', 'heat', 'cool', 'heat_cool'] }}",
                "set_hvac_mode": [],
            },
        ),
        (
            "cover",
            {"state": "{{ states('cover.one') }}"},
            {"position_options": {"set_cover_position": []}},
            {"set_cover_position": []},
        ),
        (
            "event",
            {"event_type": "{{ 'single' }}"},
            {"event_types": "{{ ['single', 'double'] }}"},
            {"event_types": "{{ ['single', 'double'] }}"},
        ),
        (
            "fan",
            {"state": "{{ states('fan.one') }}"},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
        ),
        (
            "image",
            {
                "url": "{{ states('sensor.one') }}",
                "verify_ssl": True,
            },
            {},
            {},
        ),
        (
            "light",
            {"state": "{{ states('light.one') }}"},
            {"turn_on": [], "turn_off": []},
            {"turn_on": [], "turn_off": []},
        ),
        (
            "lock",
            {"state": "{{ states('lock.one') }}"},
            {"lock": [], "unlock": []},
            {"lock": [], "unlock": []},
        ),
        (
            "number",
            {"state": "{{ states('number.one') }}"},
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
            {
                "min": 0,
                "max": 100,
                "step": 0.1,
                "set_value": {
                    "action": "input_number.set_value",
                    "target": {"entity_id": "input_number.test"},
                    "data": {"value": "{{ value }}"},
                },
            },
        ),
        (
            "alarm_control_panel",
            {"value_template": "{{ states('alarm_control_panel.one') }}"},
            {"code_options": {"code_arm_required": True, "code_format": "number"}},
            {"code_arm_required": True, "code_format": "number"},
        ),
        (
            "select",
            {"state": "{{ states('select.one') }}"},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
            {"options": "{{ ['off', 'on', 'auto'] }}", "select_option": []},
        ),
        (
            "switch",
            {"value_template": "{{ false }}"},
            {},
            {},
        ),
        (
            "update",
            {"installed_version": "{{ states('update.one') }}"},
            {"latest_version": "{{ '2.0' }}"},
            {"latest_version": "{{ '2.0' }}"},
        ),
        (
            "media_player",
            {"state": "{{ states('media_player.one') }}"},
            {},
            {},
        ),
        (
            "vacuum",
            {"state": "{{ states('vacuum.one') }}"},
            {"start": []},
            {"start": []},
        ),
        (
            "water_heater",
            {"operation_mode": "{{ 'eco' }}"},
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
            {
                "operation_list": "{{ ['off', 'eco', 'electric'] }}",
                "set_operation_mode": [],
            },
        ),
        (
            "weather",
            {"condition": "{{ states('weather.one') }}"},
            {"temperature": "{{ 20 }}", "humidity": "{{ 50 }}"},
            {"temperature": "{{ 20 }}", "humidity": "{{ 50 }}"},
        ),
    ],
)
async def test_options_flow_change_device(
    hass: HomeAssistant,
    template_type: str,
    state_template: dict[str, Any],
    extra_input: dict[str, Any],
    extra_options: dict[str, Any],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test remove the device registry configuration entry when the device changes."""

    # Configure a device registry
    entry_device1 = MockConfigEntry()
    entry_device1.add_to_hass(hass)
    device1 = device_registry.async_get_or_create(
        config_entry_id=entry_device1.entry_id,
        identifiers={("test", "identifier_test1")},
        connections={("mac", "20:31:32:33:34:01")},
    )
    entry_device2 = MockConfigEntry()
    entry_device2.add_to_hass(hass)
    device2 = device_registry.async_get_or_create(
        config_entry_id=entry_device1.entry_id,
        identifiers={("test", "identifier_test2")},
        connections={("mac", "20:31:32:33:34:02")},
    )
    await hass.async_block_till_done()

    device_id1 = device1.id
    assert device_id1 is not None

    device_id2 = device2.id
    assert device_id2 is not None

    # Setup the config entry with device 1
    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "template_type": template_type,
            "name": "My template",
            "device_id": device_id1,
            **state_template,
            **extra_options,
        },
        title="Template",
    )
    template_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    # Change to link to device 2
    result = await hass.config_entries.options.async_init(
        template_config_entry.entry_id
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "device_id": device_id2,
            **state_template,
            **extra_input,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "template_type": template_type,
        "name": "My template",
        "device_id": device_id2,
        **state_template,
        **extra_options,
    }
    assert template_config_entry.data == {}
    assert template_config_entry.options == {
        "template_type": template_type,
        "name": "My template",
        "device_id": device_id2,
        **state_template,
        **extra_options,
    }

    # Remove link with device
    result = await hass.config_entries.options.async_init(
        template_config_entry.entry_id
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            **state_template,
            **extra_input,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "template_type": template_type,
        "name": "My template",
        **state_template,
        **extra_options,
    }
    assert template_config_entry.data == {}
    assert template_config_entry.options == {
        "template_type": template_type,
        "name": "My template",
        **state_template,
        **extra_options,
    }

    # Change to link to device 1
    result = await hass.config_entries.options.async_init(
        template_config_entry.entry_id
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "device_id": device_id1,
            **state_template,
            **extra_input,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "template_type": template_type,
        "name": "My template",
        "device_id": device_id1,
        **state_template,
        **extra_options,
    }
    assert template_config_entry.data == {}
    assert template_config_entry.options == {
        "template_type": template_type,
        "name": "My template",
        "device_id": device_id1,
        **state_template,
        **extra_options,
    }


@pytest.mark.parametrize(
    ("step_id", "user_input", "expected_error"),
    [
        (
            "light",
            {
                "name": "",
                "state": "{{ state() }}",
                "turn_on": [],
                "turn_off": [],
                "brightness_options": {"level": "{{ statex() }}", "set_level": []},
            },
            "UndefinedError: 'statex' is undefined",
        ),
        (
            "sensor",
            {
                "name": "",
                "state": "{{ state() }}",
            },
            "UndefinedError: 'state' is undefined",
        ),
        (
            "light",
            {
                "name": "",
                "state": "{{ state() }}",
                "turn_on": [],
                "turn_off": [],
                "brightness_options": {
                    "level": "{{ states('sensor.abc') }}",
                    "set_level": [],
                },
            },
            "UndefinedError: 'state' is undefined",
        ),
    ],
)
async def test_preview_error(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    step_id: str,
    user_input: dict,
    expected_error: str,
) -> None:
    """Test preview will error if any template errors."""
    client = await hass_ws_client(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": step_id},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": user_input,
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] is None

    # Test expected error
    msg = await client.receive_json()
    assert "error" in msg["event"]
    assert msg["event"]["error"] == expected_error

    # Test No preview is created
    with pytest.raises(TimeoutError):
        await client.receive_json(timeout=0.01)


@pytest.mark.parametrize(
    ("step_id", "user_input", "expected_state"),
    [
        (
            "sensor",
            {
                "name": "",
                "state": "{{ this.state }}",
            },
            "unknown",
        ),
        (
            "binary_sensor",
            {
                "name": "",
                "state": "{{ this.state }}",
            },
            "off",
        ),
    ],
)
async def test_preview_this_variable_config_flow(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    step_id: str,
    user_input: dict,
    expected_state: str,
) -> None:
    """Test 'this' variable will not produce an error when rendering a template."""
    client = await hass_ws_client(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": step_id},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "config_flow",
            "user_input": user_input,
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] is None

    # Verify we do not get an error and that we receive a preview state.
    msg = await client.receive_json()
    assert "error" not in msg["event"]
    assert msg["event"]["state"] == expected_state


@pytest.mark.parametrize(
    ("template_type", "extra_config", "set_state", "expected_state"),
    [
        (
            "sensor",
            {},
            "foobar",
            "foobar",
        ),
        (
            "binary_sensor",
            {
                "state": "{{ this.state }}",
            },
            "on",
            "on",
        ),
    ],
)
async def test_preview_this_variable_options_flow(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    template_type: str,
    extra_config: dict,
    set_state: str,
    expected_state: str,
) -> None:
    """Test 'this' variable with options flow."""
    client = await hass_ws_client(hass)

    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": template_type,
            "state": "{{ None }}",
            **extra_config,
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = f"{template_type}.my_template"
    hass.states.async_set(entity_id, set_state)
    await hass.async_block_till_done()

    state = hass.states.get(f"{template_type}.my_template")
    assert state.state == expected_state

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["preview"] == "template"

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {
                "state": "{{ this.state }}",
                **extra_config,
            },
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None

    msg = await client.receive_json()
    assert msg["event"]["state"] == expected_state


SWITCH_TURN_ON = [{"action": "button.press", "target": {"entity_id": "button.wol"}}]
SWITCH_TURN_OFF = [{"action": "input_number.increment", "target": {}}]


async def test_config_flow_switch_with_same_actions_as_existing(
    hass: HomeAssistant,
) -> None:
    """Test a switch with the same actions as an existing one can be created."""
    MockConfigEntry(
        domain=DOMAIN,
        options={
            "template_type": "switch",
            "name": "Existing",
            "turn_on": SWITCH_TURN_ON,
            "turn_off": SWITCH_TURN_OFF,
        },
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "switch"}
    )
    with patch(
        "homeassistant.components.template.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"name": "New", "turn_on": SWITCH_TURN_ON, "turn_off": SWITCH_TURN_OFF},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("existing_options", "expected_result"),
    [
        pytest.param(
            {"template_type": "switch", "name": "Other", "turn_on": SWITCH_TURN_ON},
            FlowResultType.ABORT,
            id="same_switch",
        ),
        pytest.param(
            {"template_type": "light", "name": "Other", "turn_on": SWITCH_TURN_ON},
            FlowResultType.CREATE_ENTRY,
            id="other_template_type",
        ),
        pytest.param(
            {
                "template_type": "switch",
                "name": "Other",
                "turn_on": SWITCH_TURN_ON,
                "turn_off": SWITCH_TURN_OFF,
            },
            FlowResultType.CREATE_ENTRY,
            id="extra_turn_off",
        ),
        pytest.param(
            {
                "template_type": "switch",
                "name": "Other",
                "turn_on": SWITCH_TURN_ON,
                "value_template": "{{ True }}",
            },
            FlowResultType.CREATE_ENTRY,
            id="extra_value_template",
        ),
        pytest.param(
            {
                "template_type": "switch",
                "name": "Other",
                "turn_on": SWITCH_TURN_ON,
                "availability": "{{ False }}",
            },
            FlowResultType.CREATE_ENTRY,
            id="availability",
        ),
    ],
)
async def test_wake_on_lan_import(
    hass: HomeAssistant,
    existing_options: dict[str, Any],
    expected_result: FlowResultType,
) -> None:
    """Test the Wake on LAN import only aborts for an equivalent switch."""
    MockConfigEntry(domain=DOMAIN, options=existing_options).add_to_hass(hass)

    with patch(
        "homeassistant.components.template.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data={"name": "Test", "turn_on": SWITCH_TURN_ON},
        )

    assert result["type"] is expected_result


@pytest.mark.parametrize(
    ("template_type", "invalid_input", "valid_input", "options"),
    [
        pytest.param(
            "button",
            {"press": INVALID_ACTION},
            {"press": []},
            {"press": []},
            id="button",
        ),
        pytest.param(
            "cover",
            {"position_options": {"set_cover_position": INVALID_ACTION}},
            {"position_options": {"set_cover_position": []}},
            {"set_cover_position": []},
            id="cover_action_in_section",
        ),
        pytest.param(
            "cover",
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {"set_cover_tilt_position": INVALID_ACTION},
            },
            {
                **COVER_OPEN_CLOSE_INPUT,
                "tilt_options": {"set_cover_tilt_position": []},
            },
            {**COVER_OPEN_CLOSE_INPUT, "set_cover_tilt_position": []},
            id="cover_tilt_action",
        ),
        pytest.param(
            "lock",
            {"lock": [], "unlock": UNKNOWN_DEVICE_ACTION},
            {"lock": [], "unlock": []},
            {"lock": [], "unlock": []},
            id="lock_unknown_device",
        ),
    ],
)
async def test_config_flow_invalid_action(
    hass: HomeAssistant,
    template_type: str,
    invalid_input: dict[str, Any],
    valid_input: dict[str, Any],
    options: dict[str, Any],
) -> None:
    """Test the config flow rejects an action the entity cannot set up."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": template_type}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "My template", **invalid_input}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_action"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "My template", **valid_input}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "name": "My template",
        "template_type": template_type,
        **options,
    }


@pytest.mark.parametrize(
    ("stored_options", "expected_selector"),
    [
        pytest.param({}, None, id="not_stored"),
        pytest.param(
            {"legacy": "{{ 1 }}"},
            selector.TemplateSelector({"read_only": True}),
            id="stored",
        ),
    ],
)
async def test_options_flow_deprecated_option(
    hass: HomeAssistant,
    stored_options: dict[str, str],
    expected_selector: selector.TemplateSelector | None,
) -> None:
    """Test the options form shows a deprecated option read only when it is stored."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            **COVER_OPEN_CLOSE_INPUT,
            **stored_options,
        },
        title="My template",
        version=3,
    )
    config_entry.add_to_hass(hass)

    with patch.dict(
        COVER_OPTIONS.options,
        {
            "legacy": TemplateOption(
                selector=selector.TemplateSelector(), deprecated=True
            )
        },
    ):
        result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert (
        result["data_schema"].schema.get(probatio.Optional("legacy"))
        == expected_selector
    )


async def test_options_flow_invalid_action(hass: HomeAssistant) -> None:
    """Test the options flow rejects an invalid action and stores a valid one as entered."""
    options = {
        "name": "My template",
        "template_type": "switch",
        "value_template": "{{ true }}",
        "turn_on": [],
        "turn_off": [],
    }
    config_entry = MockConfigEntry(
        data={}, domain=DOMAIN, options=options, title="My template"
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "value_template": "{{ true }}",
            "turn_on": INVALID_ACTION,
            "turn_off": [],
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_action"}
    assert config_entry.options == options

    turn_on = [{"action": "light.turn_on", "target": {"entity_id": "light.one"}}]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"value_template": "{{ true }}", "turn_on": turn_on, "turn_off": []},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        **options,
        "turn_on": [{"action": "light.turn_on", "target": {"entity_id": "light.one"}}],
    }


async def test_option_flow_preview_invalid_action(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the option flow preview shows an invalid action on its field."""
    client = await hass_ws_client(hass)
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "switch",
            "value_template": "{{ true }}",
            "turn_on": [],
            "turn_off": [],
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {
                "value_template": "{{ true }}",
                "turn_on": INVALID_ACTION,
                "turn_off": [],
            },
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_user_input",
        "message": {"turn_on": "Unable to determine action at '[0]'"},
    }


async def test_option_flow_preview_invalid_section(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the option flow preview shows a section that is not a mapping."""
    client = await hass_ws_client(hass)
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "cover",
            "state": "{{ 'open' }}",
            **COVER_OPEN_CLOSE_INPUT,
        },
        title="My template",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    await client.send_json_auto_id(
        {
            "type": "template/start_preview",
            "flow_id": result["flow_id"],
            "flow_type": "options_flow",
            "user_input": {
                "state": "{{ 'open' }}",
                **COVER_OPEN_CLOSE_INPUT,
                "additional_options": None,
            },
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_user_input",
        "message": {"additional_options": "expected a mapping"},
    }


async def test_config_flow_preview_closed_during_validation(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the preview does not start when the connection closes during validation."""
    client = await hass_ws_client(hass)
    validating = asyncio.Event()
    release = asyncio.Event()

    async def blocked_validation(hass: HomeAssistant, actions: Any) -> list[Any]:
        validating.set()
        await release.wait()
        return actions

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "switch"}
    )

    preview_entity = Mock()
    with (
        patch(
            "homeassistant.components.template.config_flow.async_validate_actions",
            blocked_validation,
        ),
        patch.dict(
            "homeassistant.components.template.config_flow.CREATE_PREVIEW_ENTITY",
            {"switch": preview_entity},
        ),
    ):
        await client.send_json_auto_id(
            {
                "type": "template/start_preview",
                "flow_id": result["flow_id"],
                "flow_type": "config_flow",
                "user_input": {
                    "name": "My template",
                    "value_template": "{{ true }}",
                    "turn_on": [],
                    "turn_off": [],
                },
            }
        )
        await validating.wait()
        await client.close()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    preview_entity.assert_not_called()


async def test_config_flow_preview_unsubscribed_during_validation(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the preview ends with a result when it is unsubscribed during validation."""
    client = await hass_ws_client(hass)
    validating = asyncio.Event()
    release = asyncio.Event()

    async def blocked_validation(hass: HomeAssistant, actions: Any) -> list[Any]:
        validating.set()
        await release.wait()
        return actions

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "switch"}
    )

    preview_entity = Mock()
    start_preview = {
        "type": "template/start_preview",
        "flow_id": result["flow_id"],
        "flow_type": "config_flow",
        "user_input": {
            "name": "My template",
            "value_template": "{{ true }}",
            "turn_on": [],
            "turn_off": [],
        },
    }
    with (
        patch(
            "homeassistant.components.template.config_flow.async_validate_actions",
            blocked_validation,
        ),
        patch.dict(
            "homeassistant.components.template.config_flow.CREATE_PREVIEW_ENTITY",
            {"switch": preview_entity},
        ),
    ):
        await client.send_json_auto_id(start_preview)
        await validating.wait()
        await client.send_json_auto_id(
            {"type": "unsubscribe_events", "subscription": start_preview["id"]}
        )
        msg = await client.receive_json()
        assert msg["id"] == start_preview["id"] + 1
        assert msg["success"]

        release.set()
        msg = await client.receive_json()
        assert msg["id"] == start_preview["id"]
        assert msg["success"]

    preview_entity.assert_not_called()
