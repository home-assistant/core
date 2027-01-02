"""Constants for the Shelly integration."""

from enum import StrEnum
from logging import Logger, getLogger
import re
from typing import Final, TypedDict

from aioshelly.const import (
    MODEL_BULB,
    MODEL_BULB_RGBW,
    MODEL_BUTTON1,
    MODEL_BUTTON1_V2,
    MODEL_DIMMER,
    MODEL_DIMMER_2,
    MODEL_DUO,
    MODEL_DW,
    MODEL_DW_2,
    MODEL_GAS,
    MODEL_HT,
    MODEL_MOTION,
    MODEL_MOTION_2,
    MODEL_RGBW2,
    MODEL_VALVE,
    MODEL_VINTAGE_V2,
)

from homeassistant.components.number import NumberMode
from homeassistant.const import UnitOfVolumeFlowRate

DOMAIN: Final = "shelly"

LOGGER: Logger = getLogger(__package__)

STORAGE_ID: Final = 0

# BLE provisioning
PROVISIONING_TIMEOUT: Final = 35  # 35 seconds to wait for device to connect to WiFi
CONF_SSID: Final = "ssid"

CONF_COAP_PORT: Final = "coap_port"

# max BLOCK light transition time in milliseconds (min=0)
BLOCK_MAX_TRANSITION_TIME_MS: Final = 5000

# min RPC light transition time in seconds (max=10800, limited by light entity to 6553)
RPC_MIN_TRANSITION_TIME_SEC = 0.5

# time in seconds between two cover state updates when moving
RPC_COVER_UPDATE_TIME_SEC = 1.0

RGBW_MODELS: Final = (
    MODEL_BULB,
    MODEL_RGBW2,
)

MOTION_MODELS: Final = (
    MODEL_MOTION,
    MODEL_MOTION_2,
)

MODELS_SUPPORTING_LIGHT_TRANSITION: Final = (
    MODEL_DUO,
    MODEL_BULB_RGBW,
    MODEL_DIMMER,
    MODEL_DIMMER_2,
    MODEL_RGBW2,
    MODEL_VINTAGE_V2,
)

MODELS_SUPPORTING_LIGHT_EFFECTS: Final = (
    MODEL_BULB,
    MODEL_BULB_RGBW,
    MODEL_RGBW2,
)

MODELS_WITH_WRONG_SLEEP_PERIOD: Final = (
    MODEL_DW,
    MODEL_DW_2,
    MODEL_HT,
)

# Bulbs that support white & color modes
DUAL_MODE_LIGHT_MODELS: Final = (
    MODEL_BULB,
    MODEL_BULB_RGBW,
)

# Refresh interval for REST sensors
REST_SENSORS_UPDATE_INTERVAL: Final = 60

# Refresh interval for RPC polling sensors
RPC_SENSORS_POLLING_INTERVAL: Final = 60

# Interval for checking the BLU TRV firmware repository for a newer version
BLU_TRV_UPDATE_CHECK_INTERVAL: Final = 24 * 3600

CONF_SLEEP_PERIOD: Final = "sleep_period"

# Multiplier used to calculate the "update_interval" for shelly devices.
UPDATE_PERIOD_MULTIPLIER: Final = 2.2

# Reconnect interval for GEN2 devices
RPC_RECONNECT_INTERVAL = 60

# Shelly Air - Maximum work hours before lamp replacement
SHAIR_MAX_WORK_HOURS: Final = 9000

# Map Shelly input events
INPUTS_EVENTS_DICT: Final = {
    "S": "single",
    "SS": "double",
    "SSS": "triple",
    "L": "long",
    "SL": "single_long",
    "LS": "long_single",
}

# List of battery devices that maintain a permanent WiFi connection
BATTERY_DEVICES_WITH_PERMANENT_CONNECTION: Final = [
    MODEL_MOTION,
    MODEL_MOTION_2,
    MODEL_VALVE,
]

# Button/Click events for Block & RPC devices
EVENT_SHELLY_CLICK: Final = "shelly.click"

SHELLY_EMIT_EVENT_PATTERN: Final = re.compile(
    r"(?:Shelly\s*\.\s*emitEvent\s*\(\s*[\"'`])(\w*)"
)

ATTR_CLICK_TYPE: Final = "click_type"
ATTR_CHANNEL: Final = "channel"
ATTR_DEVICE: Final = "device"
ATTR_GENERATION: Final = "generation"
CONF_SUBTYPE: Final = "subtype"
ATTR_BETA: Final = "beta"
CONF_OTA_BETA_CHANNEL: Final = "ota_beta_channel"

BASIC_INPUTS_EVENTS_TYPES: Final = {"single", "long"}

SHBTN_INPUTS_EVENTS_TYPES: Final = {"single", "double", "triple", "long"}

RPC_INPUTS_EVENTS_TYPES: Final = {
    "btn_down",
    "btn_up",
    "single_push",
    "double_push",
    "triple_push",
    "long_push",
}

BLOCK_INPUTS_EVENTS_TYPES: Final = {
    "single",
    "double",
    "triple",
    "long",
    "single_long",
    "long_single",
}

SHIX3_1_INPUTS_EVENTS_TYPES = BLOCK_INPUTS_EVENTS_TYPES

INPUTS_EVENTS_SUBTYPES: Final = {
    "button": 1,
    "button1": 1,
    "button2": 2,
    "button3": 3,
    "button4": 4,
    "button5": 5,
}

SHBTN_MODELS: Final = [MODEL_BUTTON1, MODEL_BUTTON1_V2]

STANDARD_RGB_EFFECTS: Final = {
    0: "Off",
    1: "Meteor Shower",
    2: "Gradual Change",
    3: "Flash",
}

SHBLB_1_RGB_EFFECTS: Final = {
    0: "Off",
    1: "Meteor Shower",
    2: "Gradual Change",
    3: "Flash",
    4: "Breath",
    5: "On/Off Gradual",
    6: "Red/Green Change",
}

SHTRV_01_TEMPERATURE_SETTINGS: Final = {
    "min": 4,
    "max": 31,
    "step": 0.5,
    "default": 20.0,
}
RPC_THERMOSTAT_SETTINGS: Final = {
    "min": 5,
    "max": 35,
    "step": 0.5,
}

BLU_TRV_TEMPERATURE_SETTINGS: Final = {
    "min": 4,
    "max": 30,
    "step": 0.1,
    "default": 20.0,
}

# Kelvin value for colorTemp
KELVIN_MAX_VALUE: Final = 6500
KELVIN_MIN_VALUE_WHITE: Final = 2700
KELVIN_MIN_VALUE_COLOR: Final = 3000

# Sleep period
BLOCK_WRONG_SLEEP_PERIOD = 21600
BLOCK_EXPECTED_SLEEP_PERIOD = 43200

# Time to wait before reloading entry upon device config change
ENTRY_RELOAD_COOLDOWN = 60

SHELLY_GAS_MODELS = [MODEL_GAS]

SHELLY_WALL_DISPLAY_MODEL_PREFIX = "SAWD"

CONF_BLE_SCANNER_MODE = "ble_scanner_mode"
CONF_BLE_FILTER = "ble_filter"
CONF_BLE_ALLOWED_ADDRESSES = "ble_allowed_addresses"
CONF_BLE_MIN_RSSI = "ble_min_rssi"


class BLEScannerMode(StrEnum):
    """BLE scanner mode."""

    DISABLED = "disabled"
    ACTIVE = "active"
    PASSIVE = "passive"
    AUTO = "auto"


BLE_SCANNER_MIN_FIRMWARE = "1.5.1"

MAX_PUSH_UPDATE_FAILURES = 5
PUSH_UPDATE_ISSUE_ID = "push_update_{unique}"

NOT_CALIBRATED_ISSUE_ID = "not_calibrated_{unique}"

FIRMWARE_UNSUPPORTED_ISSUE_ID = "firmware_unsupported_{unique}"

BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID = "ble_scanner_firmware_unsupported_{unique}"
OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID = (
    "outbound_websocket_incorrectly_enabled_{unique}"
)
DEPRECATED_FIRMWARE_ISSUE_ID = "deprecated_firmware_{unique}"
OPEN_WIFI_AP_ISSUE_ID = "open_wifi_ap_{unique}"
RTSP_DISABLED_ISSUE_ID = "rtsp_disabled_{unique}"
BLU_TRV_MULTIPLE_GATEWAYS_ISSUE_ID = "blu_trv_multiple_gateways_{unique}_{addr}"
IR_RAW_RECEIVE_DISABLED_ISSUE_ID = "ir_raw_receive_disabled_{unique}"
IR_RAW_RECEIVE_MIN_FIRMWARE = 20260903
# Older firmware reports the brightness level as the 0-255 backlight value
WALL_DISPLAY_UI_MIN_FIRMWARE = "2.6.2"
COIOT_UNCONFIGURED_ISSUE_ID = "coiot_unconfigured_{unique}"


class DeprecatedFirmwareInfo(TypedDict):
    """TypedDict for Deprecated Firmware Info."""

    min_firmware: str
    ha_version: str


# Provide firmware deprecation data:
# key: device model
# value: dict with:
#   min_firmware: minimum supported firmware version
#   ha_version: Home Assistant version when older firmware will be deprecated
# Example:
# DEPRECATED_FIRMWARES: dict[str, DeprecatedFirmwareInfo] = {
#   MODEL_WALL_DISPLAY: DeprecatedFirmwareInfo(
#     {"min_firmware": "2.3.0", "ha_version": "2025.10.0"}
#   ),
# }
DEPRECATED_FIRMWARES: dict[str, DeprecatedFirmwareInfo] = {}

GAS_VALVE_OPEN_STATES = ("opening", "opened")

OTA_BEGIN = "ota_begin"
OTA_ERROR = "ota_error"
OTA_PROGRESS = "ota_progress"
OTA_SUCCESS = "ota_success"

# Time allowed for a device to come back online after a firmware update
OTA_REBOOT_TIMEOUT: Final = 300

# BLU TRV firmware is first downloaded by the host device and then sent to the TRV,
# each phase reports its own progress
OTA_MSG_UPDATING = "Updating"

# The host device reports BLU TRV OTA events on the BTHome device component
# paired with the BLU TRV component
BTHOME_DEVICE_IDENTIFIER = "bthomedevice"

GEN1_RELEASE_URL = "https://shelly-api-docs.shelly.cloud/gen1/#changelog"
GEN2_RELEASE_URL = "https://shelly-api-docs.shelly.cloud/gen2/changelog/"
GEN2_BETA_RELEASE_URL = f"{GEN2_RELEASE_URL}#unreleased"
WALL_DISPLAY_RELEASE_URL = "https://github.com/ShellyGroup/Wall-Display-Changelog"
DEVICES_WITHOUT_FIRMWARE_CHANGELOG = (
    MODEL_MOTION,
    MODEL_MOTION_2,
    MODEL_VALVE,
)

CONF_GEN = "gen"

VIRTUAL_COMPONENTS = ("boolean", "button", "enum", "number", "text")
DYNAMIC_COMPONENTS_MAP = {
    "binary_sensor": {"types": ["boolean"], "modes": ["label"]},
    "button": {"types": ["button", "ircode"], "modes": ["button"]},
    "number": {"types": ["number"], "modes": ["field", "slider"]},
    "select": {"types": ["enum"], "modes": ["dropdown"]},
    "sensor": {"types": ["enum", "number", "text"], "modes": ["label"]},
    "switch": {"types": ["boolean"], "modes": ["toggle"]},
    "text": {"types": ["text"], "modes": ["field"]},
}

VIRTUAL_NUMBER_MODE_MAP = {
    "field": NumberMode.BOX,
    "slider": NumberMode.SLIDER,
}


API_WS_URL = "/api/shelly/ws"

COMPONENT_ID_PATTERN = re.compile(r"[a-z\d]+:\d+")

# Firmware ID looks like "20260724-105432/v1.5.0@aa8644cc"
FW_ID_VERSION_PATTERN = re.compile(r"/(?P<version>[^@]+)")

# Mapping for units that require conversion to a Home Assistant recognized unit
# e.g. "m3/min" to "m³/min"
DEVICE_UNIT_MAP = {
    "m3/min": UnitOfVolumeFlowRate.CUBIC_METERS_PER_MINUTE,
}

# We want to check only the first 5 KB of the script if it contains emitEvent()
# so that the integration startup remains fast.
MAX_SCRIPT_SIZE = 5120

All_LIGHT_TYPES = ("cct", "ledstrip", "light", "rgb", "rgbw")

# Shelly-X specific models
MODEL_NEO_WATER_VALVE = "NeoWaterValve"
MODEL_FRANKEVER_WATER_VALVE = "WaterValve"
MODEL_LINKEDGO_ST802_THERMOSTAT = "ST-802"
MODEL_LINKEDGO_ST1820_THERMOSTAT = "ST1820"
MODEL_FRANKEVER_IRRIGATION_CONTROLLER = "Irrigation"

ROLE_GENERIC = "generic"

RPC_ERROR_CODE_REMOTE_DISABLED = -110

TRV_CHANNEL = 0

DRIVER_MISSING_ERROR = "Sensor driver missing from firmware"


class ShellyService(StrEnum):
    """Store keys for Shelly services."""

    COMMAND = "command"
    GET_KVS_VALUE = "get_kvs_value"
    SET_KVS_VALUE = "set_kvs_value"
    SET_COVER_POSITION_AND_TILT = "set_cover_position_and_tilt"


class ShellyServiceArgument(StrEnum):
    """Store keys for Shelly service arguments."""

    COMMAND = "command"
    KEY = "key"
    PARAMS = "params"
    VALUE = "value"
    POSITION = "position"
    TILT_POSITION = "tilt_position"
