"""Common test objects."""

from collections.abc import Iterable
from contextlib import suppress
import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import ANY, MagicMock, patch

from freezegun import freeze_time
import probatio
import pytest
from typing_extensions import sentinel
import yaml

from homeassistant import config as module_hass_config
from homeassistant.components import mqtt
from homeassistant.components.mqtt import MqttService, debug_info
from homeassistant.components.mqtt.const import (
    DOMAIN,
    MQTT_CONNECTION_STATE,
    SUPPORTED_COMPONENTS,
)
from homeassistant.components.mqtt.entity import MQTT_ATTRIBUTES_BLOCKED
from homeassistant.components.mqtt.models import DATA_MQTT, PublishPayloadType
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    ATTR_ENTITY_ID,
    STATE_UNAVAILABLE,
    EntityCategory,
)
from homeassistant.core import HassJobType, HomeAssistant
from homeassistant.generated.mqtt import MQTT
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_mqtt_message
from pytest_homeassistant.typing import MqttMockHAClientGenerator, MqttMockPahoClient

DEFAULT_CONFIG_DEVICE_INFO_ID = {
    "identifiers": ["helloworld"],
    "manufacturer": "Whatever",
    "name": "Beer",
    "model": "Glass",
    "model_id": "XYZ001",
    "hw_version": "rev1",
    "serial_number": "1234deadbeef",
    "sw_version": "0.1-beta",
    "suggested_area": "default_area",
    "configuration_url": "http://example.com",
}

DEFAULT_CONFIG_DEVICE_INFO_MAC = {
    "connections": [[dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"]],
    "manufacturer": "Whatever",
    "name": "Beer",
    "model": "Glass",
    "model_id": "XYZ001",
    "hw_version": "rev1",
    "serial_number": "1234deadbeef",
    "sw_version": "0.1-beta",
    "suggested_area": "default_area",
    "configuration_url": "http://example.com",
}

MOCK_SUBENTRY_ALARM_CONTROL_PANEL_COMPONENT_LOCAL_CODE = {
    "4b06357ef8654e8d9c54cee5bb0e9391": {
        "platform": "alarm_control_panel",
        "name": "Alarm",
        "entity_category": "config",
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{action}}",
        "value_template": "{{ value_json.value }}",
        "code": "1234",
        "code_arm_required": True,
        "code_disarm_required": True,
        "code_trigger_required": True,
        "payload_arm_away": "ARM_AWAY",
        "payload_arm_custom_bypass": "ARM_CUSTOM_BYPASS",
        "payload_arm_home": "ARM_HOME",
        "payload_arm_night": "ARM_NIGHT",
        "payload_arm_vacation": "ARM_VACATION",
        "payload_trigger": "TRIGGER",
        "supported_features": ["arm_home", "arm_away", "trigger"],
        "retain": False,
        "entity_picture": "https://example.com/4b06357ef8654e8d9c54cee5bb0e9391",
    },
}
MOCK_SUBENTRY_ALARM_CONTROL_PANEL_COMPONENT_REMOTE_CODE = {
    "4b06357ef8654e8d9c54cee5bb0e9392": {
        "platform": "alarm_control_panel",
        "name": "Alarm",
        "entity_category": None,
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{action}}",
        "value_template": "{{ value_json.value }}",
        "code": "REMOTE_CODE",
        "code_arm_required": True,
        "code_disarm_required": True,
        "code_trigger_required": True,
        "payload_arm_away": "ARM_AWAY",
        "payload_arm_custom_bypass": "ARM_CUSTOM_BYPASS",
        "payload_arm_home": "ARM_HOME",
        "payload_arm_night": "ARM_NIGHT",
        "payload_arm_vacation": "ARM_VACATION",
        "payload_trigger": "TRIGGER",
        "supported_features": ["arm_home", "arm_away", "arm_custom_bypass"],
        "retain": False,
        "entity_picture": "https://example.com/4b06357ef8654e8d9c54cee5bb0e9392",
    },
}
MOCK_SUBENTRY_ALARM_CONTROL_PANEL_COMPONENT_REMOTE_CODE_TEXT = {
    "4b06357ef8654e8d9c54cee5bb0e9393": {
        "platform": "alarm_control_panel",
        "name": "Alarm",
        "entity_category": None,
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{action}}",
        "value_template": "{{ value_json.value }}",
        "code": "REMOTE_CODE_TEXT",
        "code_arm_required": True,
        "code_disarm_required": True,
        "code_trigger_required": True,
        "payload_arm_away": "ARM_AWAY",
        "payload_arm_custom_bypass": "ARM_CUSTOM_BYPASS",
        "payload_arm_home": "ARM_HOME",
        "payload_arm_night": "ARM_NIGHT",
        "payload_arm_vacation": "ARM_VACATION",
        "payload_trigger": "TRIGGER",
        "supported_features": ["arm_home", "arm_away", "arm_vacation"],
        "retain": False,
        "entity_picture": "https://example.com/4b06357ef8654e8d9c54cee5bb0e9393",
    },
}
MOCK_SUBENTRY_BINARY_SENSOR_COMPONENT = {
    "5b06357ef8654e8d9c54cee5bb0e939b": {
        "platform": "binary_sensor",
        "name": "Hatch",
        "device_class": "door",
        "entity_category": None,
        "state_topic": "test-topic",
        "payload_on": "ON",
        "payload_off": "OFF",
        "expire_after": 1200,
        "off_delay": 5,
        "value_template": "{{ value_json.value }}",
        "entity_picture": "https://example.com/5b06357ef8654e8d9c54cee5bb0e939b",
    },
}
MOCK_SUBENTRY_BUTTON_COMPONENT = {
    "365d05e6607c4dfb8ae915cff71a954b": {
        "platform": "button",
        "name": "Restart",
        "device_class": "restart",
        "command_topic": "test-topic",
        "entity_category": None,
        "payload_press": "PRESS",
        "command_template": "{{ value }}",
        "retain": False,
        "entity_picture": "https://example.com/365d05e6607c4dfb8ae915cff71a954b",
    },
}
MOCK_SUBENTRY_CLIMATE_COMPONENT = {
    "b085c09efba7ec76acd94e2e0f851386": {
        "platform": "climate",
        "name": "Cooler",
        "entity_category": None,
        "entity_picture": "https://example.com/b085c09efba7ec76acd94e2e0f851386",
        "temperature_unit": "C",
        "mode_command_topic": "mode-command-topic",
        "mode_command_template": "{{ value }}",
        "mode_state_topic": "mode-state-topic",
        "mode_state_template": "{{ value_json.mode }}",
        "modes": ["off", "heat", "cool", "auto"],
        # single target temperature
        "temperature_command_topic": "temperature-command-topic",
        "temperature_command_template": "{{ value }}",
        "temperature_state_topic": "temperature-state-topic",
        "temperature_state_template": "{{ value_json.temperature }}",
        "min_temp": 8,
        "max_temp": 28,
        "precision": "0.1",
        "temp_step": 1.0,
        "initial": 19.0,
        # power settings
        "power_command_topic": "power-command-topic",
        "power_command_template": "{{ value }}",
        "payload_on": "ON",
        "payload_off": "OFF",
        # current action settings
        "action_topic": "action-topic",
        "action_template": "{{ value_json.current_action }}",
        # target humidity
        "target_humidity_command_topic": "target-humidity-command-topic",
        "target_humidity_command_template": "{{ value }}",
        "target_humidity_state_topic": "target-humidity-state-topic",
        "target_humidity_state_template": "{{ value_json.target_humidity }}",
        "min_humidity": 20,
        "max_humidity": 80,
        # current temperature
        "current_temperature_topic": "current-temperature-topic",
        "current_temperature_template": "{{ value_json.temperature }}",
        # current humidity
        "current_humidity_topic": "current-humidity-topic",
        "current_humidity_template": "{{ value_json.humidity }}",
        # preset mode
        "preset_mode_command_topic": "preset-mode-command-topic",
        "preset_mode_command_template": "{{ value }}",
        "preset_mode_state_topic": "preset-mode-state-topic",
        "preset_mode_value_template": "{{ value_json.preset_mode }}",
        "preset_modes": ["auto", "eco"],
        # fan mode
        "fan_mode_command_topic": "fan-mode-command-topic",
        "fan_mode_command_template": "{{ value }}",
        "fan_mode_state_topic": "fan-mode-state-topic",
        "fan_mode_state_template": "{{ value_json.fan_mode }}",
        "fan_modes": ["off", "low", "medium", "high"],
        # swing mode
        "swing_mode_command_topic": "swing-mode-command-topic",
        "swing_mode_command_template": "{{ value }}",
        "swing_mode_state_topic": "swing-mode-state-topic",
        "swing_mode_state_template": "{{ value_json.swing_mode }}",
        "swing_modes": ["off", "on"],
        # swing horizontal mode
        "swing_horizontal_mode_command_topic": "swing-horizontal-mode-command-topic",
        "swing_horizontal_mode_command_template": "{{ value }}",
        "swing_horizontal_mode_state_topic": "swing-horizontal-mode-state-topic",
        "swing_horizontal_mode_state_template": (
            "{{ value_json.swing_horizontal_mode }}"
        ),
        "swing_horizontal_modes": ["off", "on"],
    },
}
MOCK_SUBENTRY_CLIMATE_HIGH_LOW_COMPONENT = {
    "b085c09efba7ec76acd94e2e0f851387": {
        "platform": "climate",
        "name": "Cooler",
        "entity_category": None,
        "entity_picture": "https://example.com/b085c09efba7ec76acd94e2e0f851387",
        "temperature_unit": "C",
        "mode_command_topic": "mode-command-topic",
        "mode_command_template": "{{ value }}",
        "mode_state_topic": "mode-state-topic",
        "mode_state_template": "{{ value_json.mode }}",
        "modes": ["off", "heat", "cool", "auto"],
        # high/low target temperature
        "temperature_low_command_topic": "temperature-low-command-topic",
        "temperature_low_command_template": "{{ value }}",
        "temperature_low_state_topic": "temperature-low-state-topic",
        "temperature_low_state_template": "{{ value_json.temperature_low }}",
        "temperature_high_command_topic": "temperature-high-command-topic",
        "temperature_high_command_template": "{{ value }}",
        "temperature_high_state_topic": "temperature-high-state-topic",
        "temperature_high_state_template": "{{ value_json.temperature_high }}",
        "min_temp": 8,
        "max_temp": 28,
        "precision": "0.1",
        "temp_step": 1.0,
        "initial": 19.0,
    },
}
MOCK_SUBENTRY_CLIMATE_NO_TARGET_TEMP_COMPONENT = {
    "b085c09efba7ec76acd94e2e0f851388": {
        "platform": "climate",
        "name": "Cooler",
        "entity_category": None,
        "entity_picture": "https://example.com/b085c09efba7ec76acd94e2e0f851388",
        "temperature_unit": "C",
        "mode_command_topic": "mode-command-topic",
        "mode_command_template": "{{ value }}",
        "mode_state_topic": "mode-state-topic",
        "mode_state_template": "{{ value_json.mode }}",
        "modes": ["off", "heat", "cool", "auto"],
    },
}
MOCK_SUBENTRY_COVER_COMPONENT = {
    "b37acf667fa04c688ad7dfb27de2178b": {
        "platform": "cover",
        "name": "Blind",
        "device_class": "blind",
        "entity_category": None,
        "command_topic": "test-topic",
        "payload_stop": None,
        "payload_stop_tilt": "STOP",
        "payload_open": "OPEN",
        "payload_close": "CLOSE",
        "position_closed": 0,
        "position_open": 100,
        "position_template": "{{ value_json.position }}",
        "position_topic": "test-topic/position",
        "set_position_template": "{{ value }}",
        "set_position_topic": "test-topic/position-set",
        "state_closed": "closed",
        "state_closing": "closing",
        "state_open": "open",
        "state_opening": "opening",
        "state_stopped": "stopped",
        "state_topic": "test-topic",
        "tilt_closed_value": 0,
        "tilt_max": 100,
        "tilt_min": 0,
        "tilt_opened_value": 100,
        "tilt_optimistic": False,
        "tilt_command_topic": "test-topic/tilt-set",
        "tilt_command_template": "{{ value }}",
        "tilt_status_topic": "test-topic/tilt",
        "tilt_status_template": "{{ value_json.position }}",
        "retain": False,
        "entity_picture": "https://example.com/b37acf667fa04c688ad7dfb27de2178b",
    },
}
MOCK_SUBENTRY_DATE_COMPONENT = {
    "aa261f6feed443e7b7d5f3fbe2a47411": {
        "platform": "date",
        "name": "Delivery day",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "value_template": "{{ value_json.value }}",
        "retain": False,
        "entity_picture": "https://example.com/aa261f6feed443e7b7d5f3fbe2a47411",
    },
}
MOCK_SUBENTRY_DATETIME_COMPONENT = {
    "aa261f6feed443e7b7d5f3fbe2a47412": {
        "platform": "datetime",
        "name": "Maintenance service",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "value_template": "{{ value_json.value }}",
        "timezone": "GMT",
        "retain": False,
        "entity_picture": "https://example.com/aa261f6feed443e7b7d5f3fbe2a47412",
    },
}
MOCK_SUBENTRY_FAN_COMPONENT = {
    "717f924ae9ca4fe9864d845d75d23c9f": {
        "platform": "fan",
        "name": "Breezer",
        "command_topic": "test-topic",
        "entity_category": None,
        "state_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_value_template": "{{ value_json.value }}",
        "percentage_command_topic": "test-topic/pct",
        "percentage_state_topic": "test-topic/pct",
        "percentage_command_template": "{{ value }}",
        "percentage_value_template": "{{ value_json.percentage }}",
        "payload_reset_percentage": "None",
        "preset_modes": ["eco", "auto"],
        "preset_mode_command_topic": "test-topic/prm",
        "preset_mode_state_topic": "test-topic/prm",
        "preset_mode_command_template": "{{ value }}",
        "preset_mode_value_template": "{{ value_json.preset_mode }}",
        "payload_reset_preset_mode": "None",
        "oscillation_command_topic": "test-topic/osc",
        "oscillation_state_topic": "test-topic/osc",
        "oscillation_command_template": "{{ value }}",
        "oscillation_value_template": "{{ value_json.oscillation }}",
        "payload_oscillation_off": "oscillate_off",
        "payload_oscillation_on": "oscillate_on",
        "direction_command_topic": "test-topic/dir",
        "direction_state_topic": "test-topic/dir",
        "direction_command_template": "{{ value }}",
        "direction_value_template": "{{ value_json.direction }}",
        "payload_off": "OFF",
        "payload_on": "ON",
        "entity_picture": "https://example.com/717f924ae9ca4fe9864d845d75d23c9f",
        "optimistic": False,
        "retain": False,
        "speed_range_max": 100,
        "speed_range_min": 1,
    },
}
MOCK_SUBENTRY_IMAGE_COMPONENT_DATA = {
    "24402bcbd5b64a54bc32695a5ef752bf": {
        "platform": "image",
        "name": "Merchandise",
        "entity_category": None,
        "image_topic": "test-topic",
        "content_type": "image/jpeg",
        "image_encoding": "b64",
        "entity_picture": "https://example.com/24402bcbd5b64a54bc32695a5ef752bf",
    },
}
MOCK_SUBENTRY_IMAGE_COMPONENT_URL = {
    "326104eb58af48c9ab1f887cded499bb": {
        "platform": "image",
        "name": "Merchandise",
        "entity_category": None,
        "url_topic": "test-topic",
        "url_template": "{{ value_json.value }}",
        "entity_picture": "https://example.com/326104eb58af48c9ab1f887cded499bb",
    },
}
MOCK_SUBENTRY_LIGHT_BASIC_KELVIN_COMPONENT = {
    "8131babc5e8d4f44b82e0761d39091a2": {
        "platform": "light",
        "name": "Basic light",
        "on_command_type": "last",
        "optimistic": True,
        "payload_off": "OFF",
        "payload_on": "ON",
        "command_topic": "test-topic",
        "entity_category": None,
        "schema": "basic",
        "state_topic": "test-topic",
        "color_temp_kelvin": True,
        "state_value_template": "{{ value_json.value }}",
        "brightness_scale": 255,
        "max_kelvin": 6535,
        "min_kelvin": 2000,
        "white_scale": 255,
        "entity_picture": "https://example.com/8131babc5e8d4f44b82e0761d39091a2",
    },
}
MOCK_SUBENTRY_LIGHT_JSON_COMPONENT = {
    "b5a3c9d0e7f14a6c9b2d8e4f1a0c7d63": {
        "platform": "light",
        "name": "JSON light",
        "schema": "json",
        "command_topic": "test-topic",
        "entity_category": None,
        "supported_color_modes": ["color_temp", "rgb"],
        "color_temp_kelvin": True,
        "brightness_scale": 255,
        "flash": False,
        "flash_time_long": 10,
        "flash_time_short": 2,
        "max_kelvin": 6535,
        "min_kelvin": 2000,
        "transition": False,
        "white_scale": 255,
        "entity_picture": "https://example.com/b5a3c9d0e7f14a6c9b2d8e4f1a0c7d63",
    },
}
MOCK_SUBENTRY_LOCK_COMPONENT = {
    "3faf1318016c46c5aea26707eeb6f100": {
        "platform": "lock",
        "name": "Lock",
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{ value }}",
        "value_template": "{{ value_json.value }}",
        "code_format": "^\\d{4}$",
        "payload_open": "OPEN",
        "payload_lock": "LOCK",
        "payload_unlock": "UNLOCK",
        "payload_reset": "None",
        "state_jammed": "JAMMED",
        "state_locked": "LOCKED",
        "state_locking": "LOCKING",
        "state_unlocked": "UNLOCKED",
        "state_unlocking": "UNLOCKING",
        "retain": False,
        "entity_category": None,
        "entity_picture": "https://example.com/3faf1318016c46c5aea26707eeb6f100",
        "optimistic": True,
    },
}
MOCK_SUBENTRY_NOTIFY_COMPONENT1 = {
    "363a7ecad6be4a19b939a016ea93e994": {
        "platform": "notify",
        "name": "Milkman alert",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "entity_picture": "https://example.com/363a7ecad6be4a19b939a016ea93e994",
        "retain": False,
    },
}
MOCK_SUBENTRY_NOTIFY_COMPONENT2 = {
    "6494827dac294fa0827c54b02459d309": {
        "platform": "notify",
        "name": "The second notifier",
        "entity_category": None,
        "command_topic": "test-topic2",
        "entity_picture": "https://example.com/6494827dac294fa0827c54b02459d309",
    },
}
MOCK_SUBENTRY_NOTIFY_COMPONENT_NO_NAME = {
    "5269352dd9534c908d22812ea5d714cd": {
        "platform": "notify",
        "name": None,
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "entity_picture": "https://example.com/5269352dd9534c908d22812ea5d714cd",
        "retain": False,
    },
}
MOCK_SUBENTRY_NOTIFY_BAD_SCHEMA = {
    "b10b531e15244425a74bb0abb1e9d2c6": {
        "platform": "notify",
        "name": "Test",
        "command_topic": "bad#topic",
    },
}
MOCK_SUBENTRY_NUMBER_COMPONENT_CUSTOM_UNIT = {
    "f9261f6feed443e7b7d5f3fbe2a47413": {
        "platform": "number",
        "name": "Speed",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "min": 0.0,
        "max": 10.0,
        "step": 2.0,
        "mode": "box",
        "unit_of_measurement": "bla",
        "value_template": "{{ value_json.value }}",
        "payload_reset": "None",
        "retain": False,
        "entity_picture": "https://example.com/f9261f6feed443e7b7d5f3fbe2a47413",
    },
}
MOCK_SUBENTRY_NUMBER_COMPONENT_DEVICE_CLASS_UNIT = {
    "f9261f6feed443e7b7d5f3fbe2a47414": {
        "platform": "number",
        "name": "Speed",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "min": 0.0,
        "max": 10.0,
        "step": 2.0,
        "mode": "slider",
        "device_class": "carbon_monoxide",
        "unit_of_measurement": "ppm",
        "value_template": "{{ value_json.value }}",
        "payload_reset": "None",
        "retain": False,
        "entity_picture": "https://example.com/f9261f6feed443e7b7d5f3fbe2a47414",
    },
}
MOCK_SUBENTRY_NUMBER_COMPONENT_NO_UNIT = {
    "f9261f6feed443e7b7d5f3fbe2a47414": {
        "platform": "number",
        "name": "Speed",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "min": 0.0,
        "max": 10.0,
        "step": 2.0,
        "mode": "auto",
        "value_template": "{{ value_json.value }}",
        "payload_reset": "None",
        "retain": False,
        "entity_picture": "https://example.com/f9261f6feed443e7b7d5f3fbe2a47414",
    },
}
MOCK_SUBENTRY_NUMBER_COMPONENT_NONE_UNIT = {
    "a9261f6feed443e7b7d5f3fbe2a47414": {
        "platform": "number",
        "name": "Purifier",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "min": 0.0,
        "max": 10.0,
        "step": 2.0,
        "mode": "auto",
        "device_class": "aqi",
        "unit_of_measurement": "None",
        "value_template": "{{ value_json.value }}",
        "payload_reset": "None",
        "retain": False,
        "entity_picture": "https://example.com/a9261f6feed443e7b7d5f3fbe2a47414",
    },
}
MOCK_SUBENTRY_NUMBER_COMPONENT_AQI_UNIT_NONE = {
    "a9261f6feed443e7b7d5f3fbe2a47414": {
        "platform": "number",
        "name": "Purifier",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "min": 0.0,
        "max": 10.0,
        "step": 2.0,
        "mode": "auto",
        "device_class": "aqi",
        "unit_of_measurement": None,
        "value_template": "{{ value_json.value }}",
        "payload_reset": "None",
        "retain": False,
        "entity_picture": "https://example.com/a9261f6feed443e7b7d5f3fbe2a47414",
    },
}
MOCK_SUBENTRY_SELECT_COMPONENT = {
    "fa261f6feed443e7b7d5f3fbe2a47414": {
        "platform": "select",
        "name": "Mode",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "options": ["beer", "milk"],
        "value_template": "{{ value_json.value }}",
        "retain": False,
        "entity_picture": "https://example.com/fa261f6feed443e7b7d5f3fbe2a47414",
    },
}
MOCK_SUBENTRY_SENSOR_COMPONENT = {
    "e9261f6feed443e7b7d5f3fbe2a47412": {
        "platform": "sensor",
        "name": "Energy",
        "entity_category": None,
        "device_class": "enum",
        "state_topic": "test-topic",
        "options": ["low", "medium", "high"],
        "expire_after": 30,
        "value_template": "{{ value_json.value }}",
        "entity_picture": "https://example.com/e9261f6feed443e7b7d5f3fbe2a47412",
    },
}
MOCK_SUBENTRY_SENSOR_COMPONENT_UOM_NULL = {
    "b0f85790a95d4889924602effff06b6e": {
        "platform": "sensor",
        "name": "Air quality",
        "device_class": "aqi",
        "entity_category": None,
        "state_class": "measurement",
        "state_topic": "test-topic",
        # `unit_of_measurement` is stored as a string;
        # it will be filtered from the config when exported or when set up.
        "unit_of_measurement": "None",
        "entity_picture": "https://example.com/b0f85790a95d4889924602effff06b6e",
    },
}
MOCK_SUBENTRY_SENSOR_COMPONENT_AQI_UNIT_NONE = {
    "b0f85790a95d4889924602effff06b6e": {
        "platform": "sensor",
        "name": "Air quality",
        "device_class": "aqi",
        "entity_category": None,
        "state_class": "measurement",
        "state_topic": "test-topic",
        "unit_of_measurement": None,
        "entity_picture": "https://example.com/b0f85790a95d4889924602effff06b6e",
    },
}
MOCK_SUBENTRY_SENSOR_COMPONENT_STATE_CLASS = {
    "a0f85790a95d4889924602effff06b6e": {
        "platform": "sensor",
        "name": "Energy",
        "entity_category": None,
        "state_class": "measurement",
        "state_topic": "test-topic",
        "entity_picture": "https://example.com/a0f85790a95d4889924602effff06b6e",
    },
}
MOCK_SUBENTRY_SENSOR_COMPONENT_LAST_RESET = {
    "e9261f6feed443e7b7d5f3fbe2a47412": {
        "platform": "sensor",
        "name": "Energy",
        "entity_category": None,
        "state_class": "total",
        "last_reset_value_template": "{{ value_json.value }}",
        "state_topic": "test-topic",
        "entity_picture": "https://example.com/e9261f6feed443e7b7d5f3fbe2a47412",
    },
}
MOCK_SUBENTRY_SIREN_COMPONENT = {
    "3faf1318023c46c5aea26707eeb6f12e": {
        "platform": "siren",
        "name": "Siren",
        "entity_category": None,
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{ value }}",
        "command_off_template": "{{ value }}",
        "state_value_template": "{{ value_json.value }}",
        "payload_off": "OFF",
        "payload_on": "ON",
        "available_tones": ["Happy hour", "Cooling alarm"],
        "support_volume_set": True,
        "support_duration": True,
        "entity_picture": "https://example.com/3faf1318023c46c5aea26707eeb6f12e",
        "optimistic": True,
    },
}
MOCK_SUBENTRY_SWITCH_COMPONENT = {
    "3faf1318016c46c5aea26707eeb6f12e": {
        "platform": "switch",
        "name": "Outlet",
        "entity_category": None,
        "device_class": "outlet",
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{ value }}",
        "value_template": "{{ value_json.value }}",
        "payload_off": "OFF",
        "payload_on": "ON",
        "entity_picture": "https://example.com/3faf1318016c46c5aea26707eeb6f12e",
        "optimistic": True,
    },
}
MOCK_SUBENTRY_TEXT_COMPONENT = {
    "09261f6feed443e7b7d5f3fbe2a47413": {
        "platform": "text",
        "name": "MOTD",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "min": 0.0,
        "max": 10.0,
        "mode": "password",
        "pattern": "^[a-z_]*$",
        "value_template": "{{ value_json.value }}",
        "retain": False,
        "entity_picture": "https://example.com/09261f6feed443e7b7d5f3fbe2a47413",
    },
}
MOCK_SUBENTRY_TIME_COMPONENT = {
    "aa261f6feed443e7b7d5f3fbe2a47413": {
        "platform": "time",
        "name": "Happy hour",
        "entity_category": None,
        "command_topic": "test-topic",
        "command_template": "{{ value }}",
        "state_topic": "test-topic",
        "value_template": "{{ value_json.value }}",
        "retain": False,
        "entity_picture": "https://example.com/aa261f6feed443e7b7d5f3fbe2a47413",
    },
}
MOCK_SUBENTRY_VALVE_COMPONENT_STATE = {
    "09261f6feed443e7b7d5f32345a47413": {
        "platform": "valve",
        "name": "Ice cream",
        "entity_category": None,
        "device_class": None,
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{ value }}",
        "value_template": "{{ value_json.value }}",
        "reports_position": False,
        "payload_open": "OPEN",
        "payload_close": "CLOSE",
        "payload_stop": "STOP",
        "state_open": "open",
        "state_opening": "opening",
        "state_closed": "closed",
        "state_closing": "closing",
        "entity_picture": "https://example.com/09261f6feed443e7b7d5f32345a47413",
        "retain": True,
        "optimistic": True,
    },
}
MOCK_SUBENTRY_VALVE_COMPONENT_POSITION = {
    "09261f6feed443e7b7d5f32345a47414": {
        "platform": "valve",
        "name": "Ice cream",
        "entity_category": None,
        "device_class": "water",
        "command_topic": "test-topic",
        "state_topic": "test-topic",
        "command_template": "{{ value }}",
        "value_template": "{{ value_json.value }}",
        "reports_position": True,
        "position_closed": 0,
        "position_open": 100,
        "payload_stop": "STOP",
        "state_opening": "opening",
        "state_closing": "closing",
        "entity_picture": "https://example.com/09261f6feed443e7b7d5f32345a47414",
        "retain": True,
        "optimistic": False,
    },
}
MOCK_SUBENTRY_WATER_HEATER_COMPONENT = {
    "b085c09efba7ec76acd94e2e0f851123": {
        "platform": "water_heater",
        "name": "Boyler",
        "entity_category": None,
        "entity_picture": "https://example.com/b085c09efba7ec76acd94e2e0f851123",
        "temperature_unit": "C",
        "mode_command_topic": "mode-command-topic",
        "mode_command_template": "{{ value }}",
        "mode_state_topic": "mode-state-topic",
        "mode_state_template": "{{ value_json.mode }}",
        "modes": ["off", "gas", "electric"],
        # target temperature
        "temperature_command_topic": "temperature-command-topic",
        "temperature_command_template": "{{ value }}",
        "temperature_state_topic": "temperature-state-topic",
        "temperature_state_template": "{{ value_json.temperature }}",
        "min_temp": 43,
        "max_temp": 60,
        "precision": "0.1",
        "initial": 43,
        # power settings
        "power_command_topic": "power-command-topic",
        "power_command_template": "{{ value }}",
        "payload_on": "ON",
        "payload_off": "OFF",
        # current temperature
        "current_temperature_topic": "current-temperature-topic",
        "current_temperature_template": "{{ value_json.temperature }}",
    },
}

MOCK_SUBENTRY_AVAILABILITY_DATA = {
    "availability": {
        "availability_topic": "test/availability",
        "availability_template": "{{ value_json.availability }}",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
}

MOCK_SUBENTRY_DEVICE_DATA = {
    "name": "Milk notifier",
    "sw_version": "1.0",
    "hw_version": "2.1 rev a",
    "model": "Model XL",
    "model_id": "mn002",
    "manufacturer": "Milk Masters",
    "configuration_url": "https://example.com",
}

MOCK_NOTIFY_SUBENTRY_DATA_MULTI = {
    "device": MOCK_SUBENTRY_DEVICE_DATA
    | {
        "mqtt_settings": {
            "qos": 2.0,
            "message_expiry_interval": {
                "days": 0,
                "hours": 0,
                "minutes": 1,
                "seconds": 30,
            },
        }
    },
    "components": MOCK_SUBENTRY_NOTIFY_COMPONENT1 | MOCK_SUBENTRY_NOTIFY_COMPONENT2,
} | MOCK_SUBENTRY_AVAILABILITY_DATA

MOCK_ALARM_CONTROL_PANEL_LOCAL_CODE_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_ALARM_CONTROL_PANEL_COMPONENT_LOCAL_CODE,
}
MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_TEXT_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 1}},
    "components": MOCK_SUBENTRY_ALARM_CONTROL_PANEL_COMPONENT_REMOTE_CODE_TEXT,
}
MOCK_ALARM_CONTROL_PANEL_REMOTE_CODE_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 1}},
    "components": MOCK_SUBENTRY_ALARM_CONTROL_PANEL_COMPONENT_REMOTE_CODE,
}
MOCK_BINARY_SENSOR_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 2}},
    "components": MOCK_SUBENTRY_BINARY_SENSOR_COMPONENT,
}
MOCK_BUTTON_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 2}},
    "components": MOCK_SUBENTRY_BUTTON_COMPONENT,
}
MOCK_CLIMATE_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_CLIMATE_COMPONENT,
}
MOCK_CLIMATE_HIGH_LOW_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 1}},
    "components": MOCK_SUBENTRY_CLIMATE_HIGH_LOW_COMPONENT,
}
MOCK_CLIMATE_NO_TARGET_TEMP_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 2}},
    "components": MOCK_SUBENTRY_CLIMATE_NO_TARGET_TEMP_COMPONENT,
}
MOCK_COVER_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_COVER_COMPONENT,
}
MOCK_DATE_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_DATE_COMPONENT,
}
MOCK_DATETIME_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_DATETIME_COMPONENT,
}
MOCK_FAN_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_FAN_COMPONENT,
}
MOCK_IMAGE_SUBENTRY_DATA_IMAGE_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_IMAGE_COMPONENT_DATA,
}
MOCK_IMAGE_SUBENTRY_DATA_IMAGE_URL = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_IMAGE_COMPONENT_URL,
}
MOCK_LIGHT_BASIC_KELVIN_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_LIGHT_BASIC_KELVIN_COMPONENT,
}
MOCK_LIGHT_JSON_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_LIGHT_JSON_COMPONENT,
}
MOCK_LOCK_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_LOCK_COMPONENT,
}
MOCK_NOTIFY_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 1}},
    "components": MOCK_SUBENTRY_NOTIFY_COMPONENT1,
}
MOCK_NOTIFY_SUBENTRY_DATA_NO_NAME = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NOTIFY_COMPONENT_NO_NAME,
}
MOCK_NUMBER_SUBENTRY_DATA_CUSTOM_UNIT = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NUMBER_COMPONENT_CUSTOM_UNIT,
}
MOCK_NUMBER_SUBENTRY_DATA_DEVICE_CLASS_UNIT = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NUMBER_COMPONENT_DEVICE_CLASS_UNIT,
}
MOCK_NUMBER_SUBENTRY_DATA_NO_UNIT = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NUMBER_COMPONENT_NO_UNIT,
}
MOCK_NUMBER_SUBENTRY_DATA_NONE_UNIT = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NUMBER_COMPONENT_NONE_UNIT,
}
MOCK_NUMBER_SUBENTRY_DATA_AQI_UNIT_NONE = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NUMBER_COMPONENT_AQI_UNIT_NONE,
}
MOCK_SELECT_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SELECT_COMPONENT,
}
MOCK_SENSOR_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SENSOR_COMPONENT,
}
MOCK_SENSOR_SUBENTRY_DATA_STATE_CLASS = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SENSOR_COMPONENT_STATE_CLASS,
}
MOCK_SENSOR_SUBENTRY_DATA_UOM_NONE = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SENSOR_COMPONENT_UOM_NULL,
}
MOCK_SENSOR_SUBENTRY_DATA_AQI_UNIT_NONE = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SENSOR_COMPONENT_AQI_UNIT_NONE,
}
MOCK_SENSOR_SUBENTRY_DATA_LAST_RESET_TEMPLATE = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SENSOR_COMPONENT_LAST_RESET,
}
MOCK_SIREN_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SIREN_COMPONENT,
}
MOCK_SWITCH_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_SWITCH_COMPONENT,
}
MOCK_TEXT_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_TEXT_COMPONENT,
}
MOCK_TIME_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_TIME_COMPONENT,
}
MOCK_VALVE_SUBENTRY_DATA_STATE = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_VALVE_COMPONENT_STATE,
}
MOCK_VALVE_SUBENTRY_DATA_POSITION = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 2}},
    "components": MOCK_SUBENTRY_VALVE_COMPONENT_POSITION,
}
MOCK_WATER_HEATER_SUBENTRY_DATA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_WATER_HEATER_COMPONENT,
}
MOCK_SUBENTRY_DATA_BAD_COMPONENT_SCHEMA = {
    "device": MOCK_SUBENTRY_DEVICE_DATA | {"mqtt_settings": {"qos": 0}},
    "components": MOCK_SUBENTRY_NOTIFY_BAD_SCHEMA,
}
MOCK_SUBENTRY_DATA_SET_MIX = {
    "device": MOCK_SUBENTRY_DEVICE_DATA
    | {
        "mqtt_settings": {
            "qos": 0,
            "message_expiry_interval": {
                "days": 0,
                "hours": 0,
                "minutes": 1,
                "seconds": 30,
            },
        }
    },
    "components": MOCK_SUBENTRY_FAN_COMPONENT
    | MOCK_SUBENTRY_NOTIFY_COMPONENT1
    | MOCK_SUBENTRY_NOTIFY_COMPONENT2
    | MOCK_SUBENTRY_LIGHT_BASIC_KELVIN_COMPONENT
    | MOCK_SUBENTRY_SWITCH_COMPONENT
    | MOCK_SUBENTRY_SENSOR_COMPONENT_UOM_NULL
    | MOCK_SUBENTRY_SIREN_COMPONENT,
} | MOCK_SUBENTRY_AVAILABILITY_DATA
_SENTINEL = sentinel("_SENTINEL")

DISCOVERY_COUNT = sum(len(discovery_topic) for discovery_topic in MQTT.values())
DEVICE_DISCOVERY_COUNT = 2

type _MqttMessageType = list[tuple[str, str]]
type _AttributesType = list[tuple[str, Any]]
type _StateDataType = (
    list[tuple[_MqttMessageType, str, _AttributesType | None]]
    | list[tuple[_MqttMessageType, str, None]]
)


def help_all_subscribe_calls(mqtt_client_mock: MqttMockPahoClient) -> list[Any]:
    """Test of a call."""
    all_calls = []
    for call_l1 in mqtt_client_mock.subscribe.mock_calls:
        if isinstance(call_l1[1][0], list):
            for call_l2 in call_l1[1]:
                all_calls.extend(call_l2)
        else:
            all_calls.append(call_l1[1])
    return all_calls


def help_custom_config(
    mqtt_entity_domain: str,
    mqtt_base_config: ConfigType,
    mqtt_entity_configs: Iterable[ConfigType],
) -> ConfigType:
    """Tweak a default config for parametrization.

    Returns a custom config to be used as parametrization for with hass_config,
    based on the supplied mqtt_base_config and updated with mqtt_entity_configs.
    For each item in mqtt_entity_configs an entity instance is added to the config.
    """
    config: ConfigType = copy.deepcopy(mqtt_base_config)
    entity_instances: list[ConfigType] = []
    for instance in mqtt_entity_configs:
        base: ConfigType = copy.deepcopy(mqtt_base_config[DOMAIN][mqtt_entity_domain])
        base.update(instance)
        entity_instances.append(base)
    config[DOMAIN][mqtt_entity_domain] = entity_instances
    return config


async def help_test_availability_when_connection_lost(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator, domain: str
) -> None:
    """Test availability after MQTT disconnection."""
    mqtt_mock = await mqtt_mock_entry()
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    mqtt_mock.connected = False
    async_dispatcher_send(hass, MQTT_CONNECTION_STATE, False)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE


async def help_test_availability_without_topic(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test availability without defined availability topic."""
    assert "availability_topic" not in config[DOMAIN][domain]
    await mqtt_mock_entry()
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE


async def help_test_default_availability_payload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    no_assumed_state: bool = False,
    state_topic: str | None = None,
    state_message: str | None = None,
) -> None:
    """Test availability by default payload with defined topic.

    This is a test helper for the MqttAvailability mixin.
    """
    # Add availability settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["availability_topic"] = "availability-topic"

    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    if state_topic is not None and state_message is not None:
        async_fire_mqtt_message(hass, state_topic, state_message)

        state = hass.states.get(f"{domain}.test")
        assert state and state.state == STATE_UNAVAILABLE

        async_fire_mqtt_message(hass, "availability-topic", "online")

        state = hass.states.get(f"{domain}.test")
        assert state and state.state != STATE_UNAVAILABLE


async def help_test_default_availability_list_payload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    no_assumed_state: bool = False,
    state_topic: str | None = None,
    state_message: str | None = None,
) -> None:
    """Test availability by default payload with defined topic.

    This is a test helper for the MqttAvailability mixin.
    """
    # Add availability settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["availability"] = [
        {"topic": "availability-topic1"},
        {"topic": "availability-topic2"},
    ]
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic1", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic2", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic2", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    if state_topic is not None and state_message is not None:
        async_fire_mqtt_message(hass, state_topic, state_message)

        state = hass.states.get(f"{domain}.test")
        assert state and state.state == STATE_UNAVAILABLE

        async_fire_mqtt_message(hass, "availability-topic1", "online")

        state = hass.states.get(f"{domain}.test")
        assert state and state.state != STATE_UNAVAILABLE


async def help_test_default_availability_list_payload_all(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    no_assumed_state: bool = False,
) -> None:
    """Test availability by default payload with defined topic.

    This is a test helper for the MqttAvailability mixin.
    """
    # Add availability settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["availability_mode"] = "all"
    config[DOMAIN][domain]["availability"] = [
        {"topic": "availability-topic1"},
        {"topic": "availability-topic2"},
    ]
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic2", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic2", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic2", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic1", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE


async def help_test_default_availability_list_payload_any(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    no_assumed_state: bool = False,
) -> None:
    """Test availability by default payload with defined topic.

    This is a test helper for the MqttAvailability mixin.
    """
    # Add availability settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["availability_mode"] = "any"
    config[DOMAIN][domain]["availability"] = [
        {"topic": "availability-topic1"},
        {"topic": "availability-topic2"},
    ]
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic2", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic2", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic1", "offline")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "online")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)


async def help_test_default_availability_list_single(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    domain: str,
    config: ConfigType,
) -> None:
    """Test availability list and availability_topic are mutually exclusive.

    This is a test helper for the MqttAvailability mixin.
    """
    # Add availability settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["availability"] = [
        {"topic": "availability-topic1"},
    ]
    config[DOMAIN][domain]["availability_topic"] = "availability-topic"

    with (
        patch("homeassistant.config.load_yaml_config_file", return_value=config),
        suppress(probatio.MultipleInvalid),
    ):
        await mqtt_mock_entry()

    assert (
        "two or more values in the same group of exclusion 'availability'"
        in caplog.text
    )


async def help_test_custom_availability_payload(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    no_assumed_state: bool = False,
    state_topic: str | None = None,
    state_message: str | None = None,
) -> None:
    """Test availability by custom payload with defined topic.

    This is a test helper for the MqttAvailability mixin.
    """
    # Add availability settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["availability_topic"] = "availability-topic"
    config[DOMAIN][domain]["payload_available"] = "good"
    config[DOMAIN][domain]["payload_not_available"] = "nogood"
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic", "good")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE
    if no_assumed_state:
        assert not state.attributes.get(ATTR_ASSUMED_STATE)

    async_fire_mqtt_message(hass, "availability-topic", "nogood")

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    if state_topic is not None and state_message is not None:
        async_fire_mqtt_message(hass, state_topic, state_message)

        state = hass.states.get(f"{domain}.test")
        assert state and state.state == STATE_UNAVAILABLE

        async_fire_mqtt_message(hass, "availability-topic", "good")

        state = hass.states.get(f"{domain}.test")
        assert state and state.state != STATE_UNAVAILABLE


async def help_test_discovery_update_availability(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test update of discovered MQTTAvailability.

    This is a test helper for the MQTTAvailability mixin.
    """
    await mqtt_mock_entry()
    # Add availability settings to config
    config1 = copy.deepcopy(config)
    config1[DOMAIN][domain]["availability_topic"] = "availability-topic1"
    config2 = copy.deepcopy(config)
    config2[DOMAIN][domain]["availability"] = [
        {"topic": "availability-topic2"},
        {"topic": "availability-topic3"},
    ]
    config3 = copy.deepcopy(config)
    config3[DOMAIN][domain]["availability_topic"] = "availability-topic4"
    data1 = json.dumps(config1[DOMAIN][domain])
    data2 = json.dumps(config2[DOMAIN][domain])
    data3 = json.dumps(config3[DOMAIN][domain])

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data1)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "availability-topic1", "offline")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    # Change availability_topic
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data2)
    await hass.async_block_till_done()

    # Verify we are no longer subscribing to the old topic
    async_fire_mqtt_message(hass, "availability-topic1", "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    # Verify we are subscribing to the new topic
    async_fire_mqtt_message(hass, "availability-topic2", "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    # Verify we are subscribing to the new topic
    async_fire_mqtt_message(hass, "availability-topic3", "offline")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    # Change availability_topic
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data3)
    await hass.async_block_till_done()

    # Verify we are no longer subscribing to the old topic
    async_fire_mqtt_message(hass, "availability-topic2", "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    # Verify we are no longer subscribing to the old topic
    async_fire_mqtt_message(hass, "availability-topic3", "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    # Verify we are subscribing to the new topic
    async_fire_mqtt_message(hass, "availability-topic4", "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE


async def help_test_setting_attribute_via_mqtt_json_message(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test the setting of attribute via MQTT with JSON payload.

    This is a test helper for the MqttAttributes mixin.
    """
    # Add JSON attributes settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["json_attributes_topic"] = "attr-topic"
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    async_fire_mqtt_message(hass, "attr-topic", '{ "val": "100" }')
    state = hass.states.get(f"{domain}.test")

    assert state and state.attributes.get("val") == "100"


async def help_test_setting_blocked_attribute_via_mqtt_json_message(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    extra_blocked_attributes: frozenset[str] | None,
) -> None:
    """Test the setting of blocked attribute via MQTT with JSON payload.

    This is a test helper for the MqttAttributes mixin.
    """
    await mqtt_mock_entry()
    extra_blocked_attribute_list = list(extra_blocked_attributes or [])

    # Add JSON attributes settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["json_attributes_topic"] = "attr-topic"
    data = json.dumps(config[DOMAIN][domain])
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()
    val = "abc123"

    for attr in MQTT_ATTRIBUTES_BLOCKED:
        async_fire_mqtt_message(hass, "attr-topic", json.dumps({attr: val}))
        state = hass.states.get(f"{domain}.test")
        assert state and state.attributes.get(attr) != val

    for attr in extra_blocked_attribute_list:
        async_fire_mqtt_message(hass, "attr-topic", json.dumps({attr: val}))
        state = hass.states.get(f"{domain}.test")
        assert state and state.attributes.get(attr) != val


async def help_test_setting_attribute_with_template(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test the setting of attribute via MQTT with JSON payload.

    This is a test helper for the MqttAttributes mixin.
    """
    # Add JSON attributes settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["json_attributes_topic"] = "attr-topic"
    config[DOMAIN][domain]["json_attributes_template"] = (
        "{{ value_json['Timer1'] | tojson }}"
    )
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    async_fire_mqtt_message(
        hass, "attr-topic", json.dumps({"Timer1": {"Arm": 0, "Time": "22:18"}})
    )
    state = hass.states.get(f"{domain}.test")

    assert state is not None
    assert state.attributes.get("Arm") == 0
    assert state.attributes.get("Time") == "22:18"


async def help_test_update_with_json_attrs_not_dict(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    domain: str,
    config: ConfigType,
) -> None:
    """Test attributes get extracted from a JSON result.

    This is a test helper for the MqttAttributes mixin.
    """
    # Add JSON attributes settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["json_attributes_topic"] = "attr-topic"
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    async_fire_mqtt_message(hass, "attr-topic", '[ "list", "of", "things"]')
    state = hass.states.get(f"{domain}.test")

    assert state and state.attributes.get("val") is None
    assert "JSON result was not a dictionary" in caplog.text


async def help_test_update_with_json_attrs_bad_json(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    domain: str,
    config: ConfigType,
) -> None:
    """Test JSON validation of attributes.

    This is a test helper for the MqttAttributes mixin.
    """
    # Add JSON attributes settings to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["json_attributes_topic"] = "attr-topic"
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        await mqtt_mock_entry()

    async_fire_mqtt_message(hass, "attr-topic", "This is not JSON")

    state = hass.states.get(f"{domain}.test")
    assert state and state.attributes.get("val") is None
    assert "Erroneous JSON: This is not JSON" in caplog.text


async def help_test_discovery_update_attr(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test update of discovered MQTTAttributes.

    This is a test helper for the MqttAttributes mixin.
    """
    await mqtt_mock_entry()
    # Add JSON attributes settings to config
    config1 = copy.deepcopy(config)
    config1[DOMAIN][domain]["json_attributes_topic"] = "attr-topic1"
    config2 = copy.deepcopy(config)
    config2[DOMAIN][domain]["json_attributes_topic"] = "attr-topic2"
    data1 = json.dumps(config1[DOMAIN][domain])
    data2 = json.dumps(config2[DOMAIN][domain])

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data1)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, "attr-topic1", '{ "val": "100" }')
    state = hass.states.get(f"{domain}.test")
    assert state and state.attributes.get("val") == "100"

    # Change json_attributes_topic
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data2)
    await hass.async_block_till_done()

    # Verify we are no longer subscribing to the old topic
    async_fire_mqtt_message(hass, "attr-topic1", '{ "val": "50" }')
    state = hass.states.get(f"{domain}.test")
    assert state and state.attributes.get("val") != "50"

    # Verify we are subscribing to the new topic
    async_fire_mqtt_message(hass, "attr-topic2", '{ "val": "75" }')
    state = hass.states.get(f"{domain}.test")
    assert state and state.attributes.get("val") == "75"


async def help_test_unique_id(
    hass: HomeAssistant, mqtt_mock_entry: MqttMockHAClientGenerator, domain: str
) -> None:
    """Test unique id option only creates one entity per unique_id."""
    await mqtt_mock_entry()
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(domain)) == 1


async def help_test_discovery_removal(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    data: str,
) -> None:
    """Test removal of discovered component.

    This is a test helper for the MqttDiscoveryUpdate mixin.
    """
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.test")
    assert state is not None
    assert state.name == "test"

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", "")
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.test")
    assert state is None


async def help_test_discovery_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    discovery_config1: DiscoveryInfoType,
    discovery_config2: DiscoveryInfoType,
    state_data1: _StateDataType | None = None,
    state_data2: _StateDataType | None = None,
) -> None:
    """Test update of discovered component.

    This is a test helper for the MqttDiscoveryUpdate mixin.
    """
    await mqtt_mock_entry()
    # Add some future configuration to the configurations
    config1 = copy.deepcopy(discovery_config1)
    config1["some_future_option_1"] = "future_option_1"
    config2 = copy.deepcopy(discovery_config2)
    config2["some_future_option_2"] = "future_option_2"
    discovery_data1 = json.dumps(config1)
    discovery_data2 = json.dumps(config2)

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", discovery_data1)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.beer")
    assert state is not None
    assert state.name == "Beer"

    if state_data1:
        for mqtt_messages, expected_state, attributes in state_data1:
            for topic, data in mqtt_messages:
                async_fire_mqtt_message(hass, topic, data)
            state = hass.states.get(f"{domain}.beer")
            assert state is not None
            if expected_state:
                assert state.state == expected_state
            if attributes:
                for attr, value in attributes:
                    assert state.attributes.get(attr) == value

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", discovery_data2)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.beer")
    assert state is not None
    assert state.name == "Milk"

    if state_data2:
        for mqtt_messages, expected_state, attributes in state_data2:
            for topic, data in mqtt_messages:
                async_fire_mqtt_message(hass, topic, data)
            state = hass.states.get(f"{domain}.beer")
            assert state is not None
            if expected_state:
                assert state.state == expected_state
            if attributes:
                for attr, value in attributes:
                    assert state.attributes.get(attr) == value

    state = hass.states.get(f"{domain}.milk")
    assert state is None


async def help_test_discovery_update_unchanged(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    data1: str,
    discovery_update: MagicMock,
) -> None:
    """Test update of discovered component without changes.

    This is a test helper for the MqttDiscoveryUpdate mixin.
    """
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data1)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.beer")
    assert state is not None
    assert state.name == "Beer"

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data1)
    await hass.async_block_till_done()

    assert not discovery_update.called


async def help_test_discovery_broken(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    data1: str,
    data2: str,
) -> None:
    """Test handling of bad discovery message."""
    await mqtt_mock_entry()
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data1)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.beer")
    assert state is None

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data2)
    await hass.async_block_till_done()

    state = hass.states.get(f"{domain}.milk")
    assert state is not None
    assert state.name == "Milk"
    state = hass.states.get(f"{domain}.beer")
    assert state is None


async def help_test_encoding_subscribable_topics(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    topic: str,
    value: Any,
    attribute: str | None = None,
    attribute_value: Any = None,
    init_payload: tuple[str, str] | None = None,
    skip_raw_test: bool = False,
) -> None:
    """Test handling of incoming encoded payload."""

    async def _test_encoding(
        hass: HomeAssistant,
        entity_id,
        topic,
        encoded_value,
        attribute,
        init_payload_topic,
        init_payload_value,
    ) -> Any:
        state = hass.states.get(entity_id)

        if init_payload_value:
            # Sometimes a device needs to have an initialization
            # pay load, e.g. to switch the device on.
            async_fire_mqtt_message(hass, init_payload_topic, init_payload_value)
            await hass.async_block_till_done()

        state = hass.states.get(entity_id)

        async_fire_mqtt_message(hass, topic, encoded_value)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)
        assert state is not None

        if attribute:
            return state.attributes.get(attribute)

        return state.state if state else None

    init_payload_value_utf8 = None
    init_payload_value_utf16 = None
    # setup test1 default encoding
    config1 = copy.deepcopy(config)
    if domain == "device_tracker":
        config1["unique_id"] = "test1"
    else:
        config1["name"] = "test1"
    config1[topic] = "topic/test1"
    # setup test2 alternate encoding
    config2 = copy.deepcopy(config)
    if domain == "device_tracker":
        config2["unique_id"] = "test2"
    else:
        config2["name"] = "test2"
    config2["encoding"] = "utf-16"
    config2[topic] = "topic/test2"
    # setup test3 raw encoding
    config3 = copy.deepcopy(config)
    if domain == "device_tracker":
        config3["unique_id"] = "test3"
    else:
        config3["name"] = "test3"
    config3["encoding"] = ""
    config3[topic] = "topic/test3"

    if init_payload:
        config1[init_payload[0]] = "topic/init_payload1"
        config2[init_payload[0]] = "topic/init_payload2"
        config3[init_payload[0]] = "topic/init_payload3"
        init_payload_value_utf8 = init_payload[1].encode("utf-8")
        init_payload_value_utf16 = init_payload[1].encode("utf-16")

    await mqtt_mock_entry()
    async_fire_mqtt_message(
        hass, f"homeassistant/{domain}/item1/config", json.dumps(config1)
    )
    async_fire_mqtt_message(
        hass, f"homeassistant/{domain}/item2/config", json.dumps(config2)
    )
    async_fire_mqtt_message(
        hass, f"homeassistant/{domain}/item3/config", json.dumps(config3)
    )
    await hass.async_block_till_done()

    expected_result = attribute_value or value

    # test1 default encoding
    assert (
        await _test_encoding(
            hass,
            f"{domain}.test1",
            "topic/test1",
            value.encode("utf-8"),
            attribute,
            "topic/init_payload1",
            init_payload_value_utf8,
        )
        == expected_result
    )

    # test2 alternate encoding
    assert (
        await _test_encoding(
            hass,
            f"{domain}.test2",
            "topic/test2",
            value.encode("utf-16"),
            attribute,
            "topic/init_payload2",
            init_payload_value_utf16,
        )
        == expected_result
    )

    # test3 raw encoded input
    if skip_raw_test:
        return

    with suppress(AttributeError, TypeError, ValueError):
        result = await _test_encoding(
            hass,
            f"{domain}.test3",
            "topic/test3",
            value.encode("utf-16"),
            attribute,
            "topic/init_payload3",
            init_payload_value_utf16,
        )
        assert result != expected_result


async def help_test_entity_device_info_with_identifier(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test device registry integration.

    This is a test helper for the MqttDiscoveryUpdate mixin.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"

    area_registry = ar.async_get(hass)
    device_registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.identifiers == {("mqtt", "helloworld")}
    assert device.manufacturer == "Whatever"
    assert device.name == "Beer"
    assert device.model == "Glass"
    assert device.model_id == "XYZ001"
    assert device.hw_version == "rev1"
    assert device.sw_version == "0.1-beta"
    assert device.area_id == area_registry.async_get_area_by_name("default_area").id
    assert device.configuration_url == "http://example.com"


async def help_test_entity_device_info_with_connection(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test device registry integration.

    This is a test helper for the MqttDiscoveryUpdate mixin.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_MAC)
    config["unique_id"] = "veryunique"

    area_registry = ar.async_get(hass)
    device_registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )
    assert device is not None
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, "02:5b:26:a8:dc:12")}
    assert device.manufacturer == "Whatever"
    assert device.name == "Beer"
    assert device.model == "Glass"
    assert device.model_id == "XYZ001"
    assert device.hw_version == "rev1"
    assert device.sw_version == "0.1-beta"
    assert device.area_id == area_registry.async_get_area_by_name("default_area").id
    assert device.configuration_url == "http://example.com"


async def help_test_entity_device_info_remove(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test device registry remove."""
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"

    dev_registry = dr.async_get(hass)
    ent_registry = er.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = dev_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique")

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", "")
    await hass.async_block_till_done()

    assert (
        dev_registry.async_get_device_by_identifier(
            ("mqtt", "helloworld"),
            hass.config_entries.async_entries("mqtt")[0].entry_id,
        )
        is None
    )
    assert not ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique")


async def help_test_entity_device_info_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test device registry update.

    This is a test helper for the MqttDiscoveryUpdate mixin.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"

    registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.name == "Beer"

    config["device"]["name"] = "Milk"
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None
    assert device.name == "Milk"


async def help_test_entity_name(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    expected_friendly_name: str | None = None,
    device_class: str | None = None,
) -> None:
    """Test device name setup with and without a device_class set.

    This is a test helper for the _setup_common_attributes_from_config mixin.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"
    expected_entity_name = "test"
    if device_class is not None:
        config["device_class"] = device_class
        # Do not set a name
        config.pop("name")
        expected_entity_name = device_class

    registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None

    entity_id = f"{domain}.default_area_beer_{expected_entity_name}"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == f"Beer {expected_friendly_name}"


async def help_test_entity_id_update_subscriptions(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    topics: list[str] | None = None,
) -> None:
    """Test MQTT subscriptions are kept when entity_id is updated."""
    # Add unique_id to config
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["unique_id"] = "TOTALLY_UNIQUE"
    config[DOMAIN][domain]["availability_topic"] = "avty-topic"

    if topics is None:
        # Add default topics to config
        config[DOMAIN][domain]["state_topic"] = "test-topic"
        topics = ["avty-topic", "test-topic"]
    assert "avty-topic" in topics
    entity_registry = er.async_get(hass)

    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        mqtt_mock = await mqtt_mock_entry()
    assert mqtt_mock is not None

    state = hass.states.get(f"{domain}.test")
    assert state is not None
    assert (
        mqtt_mock.async_subscribe.call_count
        == len(topics)
        + 2 * len(SUPPORTED_COMPONENTS)
        + DISCOVERY_COUNT
        + DEVICE_DISCOVERY_COUNT
    )
    for topic in topics:
        mqtt_mock.async_subscribe.assert_any_call(
            topic, ANY, ANY, ANY, HassJobType.Callback
        )
    mqtt_mock.async_subscribe.reset_mock()

    entity_registry.async_update_entity(
        f"{domain}.test", new_entity_id=f"{domain}.milk"
    )
    await hass.async_block_till_done()

    # The entity is not re-added, so its subscriptions are kept
    mqtt_mock.async_subscribe.assert_not_called()
    assert hass.states.get(f"{domain}.test") is None
    debug_info_entities = hass.data[DATA_MQTT].debug_info_entities
    assert f"{domain}.test" not in debug_info_entities
    assert debug_info_entities[f"{domain}.milk"]["subscriptions"].keys() >= set(topics)

    async_fire_mqtt_message(hass, "avty-topic", "online")
    state = hass.states.get(f"{domain}.milk")
    assert state and state.state != STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, "avty-topic", "offline")
    state = hass.states.get(f"{domain}.milk")
    assert state and state.state == STATE_UNAVAILABLE
    assert hass.states.get(f"{domain}.test") is None


async def help_test_entity_id_update_discovery_update(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    topic: str | None = None,
) -> None:
    """Test MQTT discovery update after entity_id is updated."""
    # Add unique_id to config
    await mqtt_mock_entry()
    config = copy.deepcopy(config)
    config[DOMAIN][domain]["unique_id"] = "TOTALLY_UNIQUE"

    if topic is None:
        # Add default topic to config
        config[DOMAIN][domain]["availability_topic"] = "avty-topic"
        topic = "avty-topic"

    entity_registry = er.async_get(hass)
    data = json.dumps(config[DOMAIN][domain])
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    async_fire_mqtt_message(hass, topic, "online")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state != STATE_UNAVAILABLE

    async_fire_mqtt_message(hass, topic, "offline")
    state = hass.states.get(f"{domain}.test")
    assert state and state.state == STATE_UNAVAILABLE

    entity_registry.async_update_entity(
        f"{domain}.test", new_entity_id=f"{domain}.milk"
    )
    await hass.async_block_till_done()

    config[DOMAIN][domain]["availability_topic"] = f"{topic}_2"
    data = json.dumps(config[DOMAIN][domain])
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(domain)) == 1
    # The debug info of the replaced subscription is removed from the renamed entity
    subscriptions = hass.data[DATA_MQTT].debug_info_entities[f"{domain}.milk"][
        "subscriptions"
    ]
    assert topic not in subscriptions
    assert f"{topic}_2" in subscriptions

    async_fire_mqtt_message(hass, f"{topic}_2", "online")
    state = hass.states.get(f"{domain}.milk")
    assert state and state.state != STATE_UNAVAILABLE


async def help_test_entity_debug_info(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test debug_info.

    This is a test helper for MQTT debug_info.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"
    config["platform"] = "mqtt"

    registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 1
    assert (
        debug_info_data["entities"][0]["discovery_data"]["topic"]
        == f"homeassistant/{domain}/bla/config"
    )
    assert debug_info_data["entities"][0]["discovery_data"]["payload"] == config
    assert len(debug_info_data["entities"][0]["subscriptions"]) == 1
    assert {"topic": "test-topic", "messages": []} in debug_info_data["entities"][0][
        "subscriptions"
    ]
    assert debug_info_data["entities"][0]["transmitted"] == []
    assert len(debug_info_data["triggers"]) == 0


async def help_test_entity_debug_info_max_messages(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test debug_info message overflow.

    This is a test helper for MQTT debug_info.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"

    registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"][0]["subscriptions"]) == 1
    assert {"topic": "test-topic", "messages": []} in debug_info_data["entities"][0][
        "subscriptions"
    ]

    with freeze_time(start_dt := dt_util.utcnow()):
        for i in range(debug_info.STORED_MESSAGES + 1):
            async_fire_mqtt_message(hass, "test-topic", f"{i}")

        debug_info_data = debug_info.info_for_device(hass, device.id)

    assert len(debug_info_data["entities"][0]["subscriptions"]) == 1
    assert (
        len(debug_info_data["entities"][0]["subscriptions"][0]["messages"])
        == debug_info.STORED_MESSAGES
    )
    messages = [
        {
            "payload": f"{i}",
            "qos": 0,
            "retain": False,
            "time": start_dt,
            "topic": "test-topic",
        }
        for i in range(1, debug_info.STORED_MESSAGES + 1)
    ]
    assert {"topic": "test-topic", "messages": messages} in debug_info_data["entities"][
        0
    ]["subscriptions"]


async def help_test_entity_debug_info_message(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
    service: str | None,
    command_topic: str | None = None,
    command_payload: str | None = None,
    state_topic: str | object | None = _SENTINEL,
    state_payload: bytes | str | None = None,
    service_parameters: dict[str, Any] | None = None,
) -> None:
    """Test debug_info.

    This is a test helper for MQTT debug_info.
    """
    # Add device settings to config
    await mqtt_mock_entry()
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"

    if command_topic is None:
        # Add default topic to config
        config["command_topic"] = "command-topic"
        command_topic = "command-topic"

    if command_payload is None:
        command_payload = "ON"

    if state_topic is _SENTINEL:
        # Add default topic to config
        config["state_topic"] = "state-topic"
        state_topic = "state-topic"

    if state_payload is None:
        state_payload = "ON"

    registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None

    debug_info_data = debug_info.info_for_device(hass, device.id)

    if state_topic is not None:
        assert len(debug_info_data["entities"][0]["subscriptions"]) >= 1
        assert {"topic": state_topic, "messages": []} in debug_info_data["entities"][0][
            "subscriptions"
        ]

        with freeze_time(start_dt := dt_util.utcnow()):
            async_fire_mqtt_message(hass, str(state_topic), state_payload)

            debug_info_data = debug_info.info_for_device(hass, device.id)
            assert len(debug_info_data["entities"][0]["subscriptions"]) >= 1
            assert {
                "topic": state_topic,
                "messages": [
                    {
                        "payload": str(state_payload),
                        "qos": 0,
                        "retain": False,
                        "time": start_dt,
                        "topic": state_topic,
                    }
                ],
            } in debug_info_data["entities"][0]["subscriptions"]

    expected_transmissions = []

    with freeze_time(start_dt := dt_util.utcnow()):
        if service:
            # Trigger an outgoing MQTT message
            if service:
                service_data = {ATTR_ENTITY_ID: f"{domain}.default_area_beer_test"}
                if service_parameters:
                    service_data.update(service_parameters)

                await hass.services.async_call(
                    domain,
                    service,
                    service_data,
                    blocking=True,
                )

            expected_transmissions = [
                {
                    "topic": command_topic,
                    "messages": [
                        {
                            "payload": str(command_payload),
                            "qos": 0,
                            "retain": False,
                            "time": start_dt,
                            "topic": command_topic,
                        }
                    ],
                }
            ]

        debug_info_data = debug_info.info_for_device(hass, device.id)
        assert debug_info_data["entities"][0]["transmitted"] == expected_transmissions


async def help_test_entity_debug_info_remove(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test debug_info.

    This is a test helper for MQTT debug_info.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"
    config["platform"] = "mqtt"

    registry = dr.async_get(hass)

    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 1
    assert (
        debug_info_data["entities"][0]["discovery_data"]["topic"]
        == f"homeassistant/{domain}/bla/config"
    )
    assert debug_info_data["entities"][0]["discovery_data"]["payload"] == config
    assert len(debug_info_data["entities"][0]["subscriptions"]) == 1
    assert {"topic": "test-topic", "messages": []} in debug_info_data["entities"][0][
        "subscriptions"
    ]
    assert len(debug_info_data["triggers"]) == 0
    assert (
        debug_info_data["entities"][0]["entity_id"]
        == f"{domain}.default_area_beer_test"
    )
    entity_id = debug_info_data["entities"][0]["entity_id"]

    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", "")
    await hass.async_block_till_done()

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 0
    assert len(debug_info_data["triggers"]) == 0
    assert entity_id not in hass.data["mqtt"].debug_info_entities


async def help_test_entity_debug_info_update_entity_id(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test debug_info.

    This is a test helper for MQTT debug_info.
    """
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["unique_id"] = "veryunique"
    config["platform"] = "mqtt"

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla/config", data)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )
    assert device is not None

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 1
    assert (
        debug_info_data["entities"][0]["discovery_data"]["topic"]
        == f"homeassistant/{domain}/bla/config"
    )
    assert debug_info_data["entities"][0]["discovery_data"]["payload"] == config
    assert (
        debug_info_data["entities"][0]["entity_id"]
        == f"{domain}.default_area_beer_test"
    )
    assert len(debug_info_data["entities"][0]["subscriptions"]) == 1
    assert {"topic": "test-topic", "messages": []} in debug_info_data["entities"][0][
        "subscriptions"
    ]
    assert len(debug_info_data["triggers"]) == 0

    entity_registry.async_update_entity(
        f"{domain}.default_area_beer_test", new_entity_id=f"{domain}.milk"
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    debug_info_data = debug_info.info_for_device(hass, device.id)
    assert len(debug_info_data["entities"]) == 1
    assert (
        debug_info_data["entities"][0]["discovery_data"]["topic"]
        == f"homeassistant/{domain}/bla/config"
    )
    assert debug_info_data["entities"][0]["discovery_data"]["payload"] == config
    assert debug_info_data["entities"][0]["entity_id"] == f"{domain}.milk"
    assert len(debug_info_data["entities"][0]["subscriptions"]) == 1
    assert {"topic": "test-topic", "messages": []} in debug_info_data["entities"][0][
        "subscriptions"
    ]
    assert len(debug_info_data["triggers"]) == 0
    assert (
        f"{domain}.default_area_beer_test" not in hass.data["mqtt"].debug_info_entities
    )


async def help_test_entity_disabled_by_default(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test device registry remove."""
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)
    config["enabled_by_default"] = False
    config["unique_id"] = "veryunique1"

    dev_registry = dr.async_get(hass)
    ent_registry = er.async_get(hass)

    # Discover a disabled entity
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla1/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique1")
    assert entity_id is not None and hass.states.get(entity_id) is None
    assert dev_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"), hass.config_entries.async_entries("mqtt")[0].entry_id
    )

    # Discover an enabled entity, tied to the same device
    config["enabled_by_default"] = True
    config["unique_id"] = "veryunique2"
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla2/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique2")
    assert entity_id is not None and hass.states.get(entity_id) is not None

    # Remove the enabled entity, the disabled entity keeps the device
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla2/config", "")
    await hass.async_block_till_done()
    assert ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique1")
    assert not ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique2")
    assert dev_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )

    # Remove the disabled entity, the device should be removed
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/bla1/config", "")
    await hass.async_block_till_done()
    assert not ent_registry.async_get_entity_id(domain, DOMAIN, "veryunique1")
    assert not dev_registry.async_get_device_by_identifier(
        ("mqtt", "helloworld"),
        hass.config_entries.async_entries("mqtt")[0].entry_id,
    )


async def help_test_entity_category(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test device registry remove."""
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)

    ent_registry = er.async_get(hass)

    # Discover an entity without entity category
    unique_id = "veryunique1"
    config["unique_id"] = unique_id
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/{unique_id}/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id is not None and hass.states.get(entity_id)
    entry = ent_registry.async_get(entity_id)
    assert entry is not None and entry.entity_category is None

    # Discover an entity with entity category set to "diagnostic"
    unique_id = "veryunique2"
    config["entity_category"] = EntityCategory.DIAGNOSTIC
    config["unique_id"] = unique_id
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/{unique_id}/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id is not None and hass.states.get(entity_id)
    entry = ent_registry.async_get(entity_id)
    assert entry is not None and entry.entity_category == EntityCategory.DIAGNOSTIC

    # Discover an entity with entity category set to "no_such_category"
    unique_id = "veryunique3"
    config["entity_category"] = "no_such_category"
    config["unique_id"] = unique_id
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/{unique_id}/config", data)
    await hass.async_block_till_done()
    assert not ent_registry.async_get_entity_id(domain, DOMAIN, unique_id)


async def help_test_entity_icon_and_entity_picture(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: ConfigType,
) -> None:
    """Test entity picture and icon."""
    await mqtt_mock_entry()
    # Add device settings to config
    config = copy.deepcopy(config[DOMAIN][domain])
    config["device"] = copy.deepcopy(DEFAULT_CONFIG_DEVICE_INFO_ID)

    ent_registry = er.async_get(hass)

    # Discover an entity without entity icon or picture
    unique_id = "veryunique1"
    config["unique_id"] = unique_id
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/{unique_id}/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, unique_id)
    state = hass.states.get(entity_id)
    assert entity_id is not None and state
    assert state.attributes.get("icon") is None
    assert state.attributes.get("entity_picture") is None

    # Discover an entity with an entity picture set
    unique_id = "veryunique2"
    config["entity_picture"] = "https://example.com/mypicture.png"
    config["unique_id"] = unique_id
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/{unique_id}/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, unique_id)
    state = hass.states.get(entity_id)
    assert entity_id is not None and state
    assert state.attributes.get("icon") is None
    assert state.attributes.get("entity_picture") == "https://example.com/mypicture.png"
    config.pop("entity_picture")

    # Discover an entity with an entity icon set
    unique_id = "veryunique3"
    config["icon"] = "mdi:emoji-happy-outline"
    config["unique_id"] = unique_id
    data = json.dumps(config)
    async_fire_mqtt_message(hass, f"homeassistant/{domain}/{unique_id}/config", data)
    await hass.async_block_till_done()
    entity_id = ent_registry.async_get_entity_id(domain, DOMAIN, unique_id)
    state = hass.states.get(entity_id)
    assert entity_id is not None and state
    assert state.attributes.get("icon") == "mdi:emoji-happy-outline"
    assert state.attributes.get("entity_picture") is None


async def help_test_publishing_with_custom_encoding(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    caplog: pytest.LogCaptureFixture,
    domain: str,
    config: ConfigType,
    service: str,
    topic: str,
    parameters: dict[str, Any] | None,
    payload: str,
    template: str | None,
    tpl_par: str = "value",
    tpl_output: PublishPayloadType = None,
) -> None:
    """Test a service with publishing MQTT payload with different encoding."""
    # prepare config for tests
    test_config: dict[str, dict[str, Any]] = {
        "test1": {"encoding": None, "cmd_tpl": False},
        "test2": {"encoding": "utf-16", "cmd_tpl": False},
        "test3": {"encoding": "", "cmd_tpl": False},
        "test4": {"encoding": "invalid", "cmd_tpl": False},
        "test5": {"encoding": "", "cmd_tpl": True},
    }
    setup_config = []
    service_data = {}
    for test_id, test_data in test_config.items():
        test_config_setup: dict[str, Any] = copy.copy(config[DOMAIN][domain])
        test_config_setup.update(
            {
                topic: f"cmd/{test_id}",
                "name": f"{test_id}",
            }
        )
        if test_data["encoding"] is not None:
            test_config_setup["encoding"] = test_data["encoding"]
        if template and test_data["cmd_tpl"]:
            test_config_setup[template] = (
                f"{{{{ (('%.1f'|format({tpl_par}))[0]"
                f" if is_number({tpl_par})"
                f" else {tpl_par}[0]) | ord | pack('b') }}}}"
            )
        setup_config.append(test_config_setup)

        # setup service data
        service_data[test_id] = {ATTR_ENTITY_ID: f"{domain}.{test_id}"}
        if parameters:
            service_data[test_id].update(parameters)

    # setup test entities using discovery
    mqtt_mock = await mqtt_mock_entry()
    for item, component_config in enumerate(setup_config):
        conf = json.dumps(component_config)
        async_fire_mqtt_message(
            hass, f"homeassistant/{domain}/component_{item}/config", conf
        )
    await hass.async_block_till_done()

    # 1) test with default encoding
    await hass.services.async_call(
        domain,
        service,
        service_data["test1"],
        blocking=True,
    )
    await hass.async_block_till_done()

    mqtt_mock.async_publish.assert_any_call(
        "cmd/test1", str(payload), 0, False, message_expiry_interval=None
    )
    mqtt_mock.async_publish.reset_mock()

    # 2) test with utf-16 encoding
    await hass.services.async_call(
        domain,
        service,
        service_data["test2"],
        blocking=True,
    )
    mqtt_mock.async_publish.assert_any_call(
        "cmd/test2",
        str(payload).encode("utf-16"),
        0,
        False,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()

    # 3) test with no encoding set should fail if payload is a string
    await hass.services.async_call(
        domain,
        service,
        service_data["test3"],
        blocking=True,
    )
    assert (
        f"Can't pass-through payload for publishing {payload} on"
        " cmd/test3 with no encoding set, need 'bytes'" in caplog.text
    )

    # 4) test with invalid encoding set should fail at discovery
    assert hass.states.get(f"{domain}.test4") is None
    assert "Error 'Unknown payload encoding 'invalid' at 'encoding''" in caplog.text

    # 5) test with command template and raw encoding if specified
    if not template:
        return

    await hass.services.async_call(
        domain,
        service,
        service_data["test5"],
        blocking=True,
    )
    mqtt_mock.async_publish.assert_any_call(
        "cmd/test5",
        tpl_output or str(payload)[0].encode("utf-8"),
        0,
        False,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()


async def help_test_reload_with_config(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    config: ConfigType,
) -> None:
    """Test reloading with supplied config."""
    new_yaml_config_file = tmp_path / "configuration.yaml"

    def _write_yaml_config() -> str:
        new_yaml_config = yaml.dump(config)
        new_yaml_config_file.write_text(new_yaml_config)
        assert new_yaml_config_file.read_text() == new_yaml_config
        return new_yaml_config

    await hass.async_add_executor_job(_write_yaml_config)

    with patch.object(module_hass_config, "YAML_CONFIG_FILE", new_yaml_config_file):
        await hass.services.async_call(
            "mqtt",
            MqttService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()


async def help_test_reloadable(
    hass: HomeAssistant,
    mqtt_client_mock: MqttMockPahoClient,
    domain: str,
    config: ConfigType,
) -> None:
    """Test reloading an MQTT platform."""
    # Set up with empty config
    config = copy.deepcopy(config[DOMAIN][domain])
    # Create and test an old config of 2 entities based on the config supplied
    old_config_1 = copy.deepcopy(config)
    old_config_1["name"] = "test_old_1"
    old_config_2 = copy.deepcopy(config)
    old_config_2["name"] = "test_old_2"

    old_config = {
        DOMAIN: {domain: [old_config_1, old_config_2]},
    }
    # Start the MQTT entry with the old config
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={mqtt.CONF_BROKER: "test-broker"},
        version=mqtt.CONFIG_ENTRY_VERSION,
        minor_version=mqtt.CONFIG_ENTRY_MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    mqtt_client_mock.connect.return_value = 0
    with patch("homeassistant.config.load_yaml_config_file", return_value=old_config):
        await hass.config_entries.async_setup(entry.entry_id)

    assert hass.states.get(f"{domain}.test_old_1")
    assert hass.states.get(f"{domain}.test_old_2")
    assert len(hass.states.async_all(domain)) == 2

    # Create temporary fixture for configuration.yaml based on the supplied config and
    # test a reload with this new config
    new_config_1 = copy.deepcopy(config)
    new_config_1["name"] = "test_new_1"
    new_config_2 = copy.deepcopy(config)
    new_config_2["name"] = "test_new_2"
    new_config_extra = copy.deepcopy(config)
    new_config_extra["name"] = "test_new_3"

    new_config = {
        DOMAIN: {domain: [new_config_1, new_config_2, new_config_extra]},
    }
    with patch("homeassistant.config.load_yaml_config_file", return_value=new_config):
        # Reload the mqtt entry with the new config
        await hass.services.async_call(
            "mqtt",
            MqttService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(hass.states.async_all(domain)) == 3

    assert hass.states.get(f"{domain}.test_new_1")
    assert hass.states.get(f"{domain}.test_new_2")
    assert hass.states.get(f"{domain}.test_new_3")


async def help_test_unload_config_entry(hass: HomeAssistant) -> None:
    """Test unloading the MQTT config entry."""
    mqtt_config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert mqtt_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mqtt_config_entry.entry_id)
    # work-a-round mypy bug https://github.com/python/mypy/issues/9005#issuecomment-1280985006
    updated_config_entry = mqtt_config_entry
    assert updated_config_entry.state is ConfigEntryState.NOT_LOADED
    await hass.async_block_till_done()


async def help_test_unload_config_entry_with_platform(
    hass: HomeAssistant,
    mqtt_mock_entry: MqttMockHAClientGenerator,
    domain: str,
    config: dict[str, dict[str, Any]],
) -> None:
    """Test unloading the MQTT config entry with a specific platform domain."""
    # prepare setup through configuration.yaml
    config_setup: dict[str, dict[str, Any]] = copy.deepcopy(config)
    config_setup[DOMAIN][domain]["name"] = "config_setup"
    config_name = config_setup

    with patch("homeassistant.config.load_yaml_config_file", return_value=config_name):
        await mqtt_mock_entry()

    # prepare setup through discovery
    discovery_setup = copy.deepcopy(config[DOMAIN][domain])
    discovery_setup["name"] = "discovery_setup"
    async_fire_mqtt_message(
        hass, f"homeassistant/{domain}/bla/config", json.dumps(discovery_setup)
    )
    await hass.async_block_till_done()

    # check if both entities were setup correctly
    config_setup_entity = hass.states.get(f"{domain}.config_setup")
    assert config_setup_entity

    discovery_setup_entity = hass.states.get(f"{domain}.discovery_setup")
    assert discovery_setup_entity

    await help_test_unload_config_entry(hass)

    async_fire_mqtt_message(
        hass, f"homeassistant/{domain}/bla/config", json.dumps(discovery_setup)
    )
    await hass.async_block_till_done()

    # check if both entities were unloaded correctly
    config_setup_entity = hass.states.get(f"{domain}.{config_name}")
    assert config_setup_entity is None

    discovery_setup_entity = hass.states.get(f"{domain}.discovery_setup")
    assert discovery_setup_entity is None


async def help_test_discovery_setup(
    hass: HomeAssistant, domain: str, discovery_data_payload: str, name: str
) -> None:
    """Test setting up an MQTT entity using discovery."""
    async_fire_mqtt_message(
        hass, f"homeassistant/{domain}/{name}/config", discovery_data_payload
    )
    await hass.async_block_till_done()
    state = hass.states.get(f"{domain}.{name}")
    assert state and state.state is not None


async def help_test_skipped_async_ha_write_state(
    hass: HomeAssistant, topic: str, payload1: str, payload2: str
) -> None:
    """Test entity.async_ha_write_state is only called on changes."""
    with patch(
        "homeassistant.components.mqtt.entity.MqttEntity.async_write_ha_state"
    ) as mock_async_ha_write_state:
        assert len(mock_async_ha_write_state.mock_calls) == 0
        async_fire_mqtt_message(hass, topic, payload1)
        await hass.async_block_till_done()
        assert len(mock_async_ha_write_state.mock_calls) == 1

        async_fire_mqtt_message(hass, topic, payload1)
        await hass.async_block_till_done()
        assert len(mock_async_ha_write_state.mock_calls) == 1

        async_fire_mqtt_message(hass, topic, payload2)
        await hass.async_block_till_done()
        assert len(mock_async_ha_write_state.mock_calls) == 2

        async_fire_mqtt_message(hass, topic, payload2)
        await hass.async_block_till_done()
        assert len(mock_async_ha_write_state.mock_calls) == 2
