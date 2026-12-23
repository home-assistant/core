"""Constants for the Imou tests."""

from pyimouapi.bulb_light import empty_bulb_state
from pyimouapi.const import (
    PARAM_BATTERY,
    PARAM_COLLECTION_POINT,
    PARAM_COLLECTION_POINT_PROMPT,
    PARAM_CURRENT_OPTION,
    PARAM_DEVICE_VOLUME,
    PARAM_MOTION_DETECT,
    PARAM_NIGHT_VISION_MODE,
    PARAM_OPTIONS,
    PARAM_RESTART_DEVICE,
    PARAM_STATE,
    PARAM_STATE_VARIANT,
    PARAM_STATUS,
    PARAM_STORAGE_USED,
    STATE_VARIANT_ENUM,
    STATE_VARIANT_NUMERIC,
)
from pyimouapi.ha_device import DeviceStatus, ImouHaDevice

from homeassistant.components.imou.button import PARAM_MUTE, PARAM_PTZ_UP
from homeassistant.components.imou.const import (
    CONF_API_URL,
    CONF_APP_ID,
    CONF_APP_SECRET,
    PARAM_ALARM_PIR,
    PARAM_DOOR_CONTACT_STATUS,
    PARAM_FRAME_REVERSE,
    PARAM_HEADER_DETECT,
    PARAM_LIGHT,
    PARAM_LINKAGE_SIREN,
    PARAM_LINKAGE_WHITE_LIGHT,
    PARAM_PET_DETECT,
    PARAM_PLAY_SOUND,
    PARAM_PLUG_SWITCH,
    PARAM_SMART_TRACK,
    PARAM_WIDE_DYNAMIC,
)
from homeassistant.components.imou.number import PARAM_COUNT_DOWN_SWITCH

UNKNOWN_TEXT_KEY = "unknown_text_key"

TEST_APP_ID = "test_app_id"
TEST_APP_SECRET = "test_app_secret"
TEST_API_URL = "sg"

USER_INPUT = {
    CONF_APP_ID: TEST_APP_ID,
    CONF_APP_SECRET: TEST_APP_SECRET,
    CONF_API_URL: TEST_API_URL,
}

CONFIG_ENTRY_DATA = {
    CONF_APP_ID: TEST_APP_ID,
    CONF_APP_SECRET: TEST_APP_SECRET,
    CONF_API_URL: TEST_API_URL,
}

UNKNOWN_BUTTON_KEY = "legacy_unknown_button"
UNKNOWN_SWITCH_KEY = "legacy_unknown_switch"
UNKNOWN_SENSOR_KEY = "legacy_unknown_sensor"
UNKNOWN_SELECT_KEY = "legacy_unknown_select"
UNKNOWN_BINARY_SENSOR_KEY = "legacy_unknown_binary_sensor"

DEFAULT_BINARY_SENSORS = {
    PARAM_DOOR_CONTACT_STATUS: {PARAM_STATE: True},
}

DEFAULT_SELECTS = {
    PARAM_NIGHT_VISION_MODE: {
        PARAM_CURRENT_OPTION: "intelligent",
        PARAM_OPTIONS: ["intelligent", "fullcolor", "infrared", "off"],
    },
    PARAM_DEVICE_VOLUME: {
        PARAM_CURRENT_OPTION: "medium",
        PARAM_OPTIONS: ["mute", "low", "medium", "high"],
    },
    PARAM_COLLECTION_POINT: {
        PARAM_CURRENT_OPTION: PARAM_COLLECTION_POINT_PROMPT,
        PARAM_OPTIONS: [
            PARAM_COLLECTION_POINT_PROMPT,
            "Front door",
            "Back yard",
        ],
    },
}

DEFAULT_SWITCHES = {
    PARAM_ALARM_PIR: {PARAM_STATE: False},
    PARAM_MOTION_DETECT: {PARAM_STATE: False},
    PARAM_HEADER_DETECT: {PARAM_STATE: True},
    PARAM_LIGHT: {PARAM_STATE: False},
    PARAM_FRAME_REVERSE: {PARAM_STATE: False},
    PARAM_LINKAGE_SIREN: {PARAM_STATE: False},
    PARAM_LINKAGE_WHITE_LIGHT: {PARAM_STATE: False},
    PARAM_PET_DETECT: {PARAM_STATE: False},
    PARAM_PLAY_SOUND: {PARAM_STATE: True},
    PARAM_PLUG_SWITCH: {PARAM_STATE: True},
    PARAM_SMART_TRACK: {PARAM_STATE: False},
    PARAM_WIDE_DYNAMIC: {PARAM_STATE: True},
}

DEFAULT_SENSORS = {
    PARAM_STATUS: {PARAM_STATE: "online", PARAM_STATE_VARIANT: STATE_VARIANT_ENUM},
    PARAM_BATTERY: {PARAM_STATE: 85, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    PARAM_STORAGE_USED: {PARAM_STATE: 42, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "temperature_current": {
        PARAM_STATE: 22.5,
        PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC,
    },
    "humidity_current": {PARAM_STATE: 55.0, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "power": {PARAM_STATE: 12.3, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "voltage": {PARAM_STATE: 220.0, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "current": {PARAM_STATE: 0.5, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "switch_cnt": {PARAM_STATE: 3, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "use_electricity": {PARAM_STATE: 1.5, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
    "use_time": {PARAM_STATE: 120, PARAM_STATE_VARIANT: STATE_VARIANT_NUMERIC},
}


def create_online_device(
    device_id: str,
    name: str,
    *,
    channel_id: str | None = None,
    channel_name: str | None = None,
    parent_device_id: str | None = None,
    parent_product_id: str | None = None,
    button_keys: tuple[str, ...] = (),
    switches: dict[str, dict] | None = None,
    sensors: dict[str, dict] | None = None,
    selects: dict[str, dict] | None = None,
    binary_sensors: dict[str, dict] | None = None,
    bulb: dict[str, int | bool] | None = None,
    texts: dict[str, dict] | None = None,
) -> ImouHaDevice:
    """Build an online ImouHaDevice for tests."""
    return create_device(
        device_id,
        name,
        channel_id=channel_id,
        channel_name=channel_name,
        parent_device_id=parent_device_id,
        parent_product_id=parent_product_id,
        button_keys=button_keys,
        status=DeviceStatus.ONLINE,
        switches=switches,
        sensors=sensors,
        selects=selects,
        binary_sensors=binary_sensors,
        bulb=bulb,
        texts=texts,
    )


def create_offline_device(
    device_id: str,
    name: str,
    *,
    channel_id: str | None = None,
    button_keys: tuple[str, ...] = (),
    selects: dict[str, dict] | None = None,
) -> ImouHaDevice:
    """Build an offline ImouHaDevice for tests."""
    return create_device(
        device_id,
        name,
        channel_id=channel_id,
        button_keys=button_keys,
        status=DeviceStatus.OFFLINE,
        selects=selects,
    )


def create_device(
    device_id: str,
    name: str,
    *,
    channel_id: str | None = None,
    channel_name: str | None = None,
    parent_device_id: str | None = None,
    parent_product_id: str | None = None,
    button_keys: tuple[str, ...] = (),
    status: DeviceStatus = DeviceStatus.ONLINE,
    switches: dict[str, dict] | None = None,
    sensors: dict[str, dict] | None = None,
    selects: dict[str, dict] | None = None,
    binary_sensors: dict[str, dict] | None = None,
    bulb: dict[str, int | bool] | None = None,
    texts: dict[str, dict] | None = None,
) -> ImouHaDevice:
    """Build an ImouHaDevice for tests."""
    device = ImouHaDevice(device_id, name, "Imou", "m1", "1.0")
    if channel_id is not None:
        device.set_channel_id(channel_id)
    if channel_name is not None:
        device.set_channel_name(channel_name)
    if parent_device_id is not None:
        device.set_parent_device_id(parent_device_id)
    if parent_product_id is not None:
        device.set_parent_product_id(parent_product_id)
    for key in button_keys:
        device._buttons[key] = {}
    device._sensors[PARAM_STATUS] = {
        PARAM_STATE: status.value,
        PARAM_STATE_VARIANT: STATE_VARIANT_ENUM,
    }
    if switches:
        device._switches.update({key: dict(value) for key, value in switches.items()})
    if sensors:
        device._sensors.update({key: dict(value) for key, value in sensors.items()})
    if selects:
        device._selects.update({key: dict(value) for key, value in selects.items()})
    if binary_sensors:
        device._binary_sensors.update(
            {key: dict(value) for key, value in binary_sensors.items()}
        )
    if bulb is not None:
        device.bulb_light = dict(bulb)
    if texts:
        device._texts.update({key: dict(value) for key, value in texts.items()})
    return device


def light_mock_devices() -> list[ImouHaDevice]:
    """Return a fresh color-bulb device list for tests."""
    state = empty_bulb_state()
    state["on"] = True
    return [
        create_online_device(
            "d1",
            "Device 1",
            button_keys=(),
            bulb=state,
        ),
    ]


def number_mock_devices() -> list[ImouHaDevice]:
    """Return a fresh number-focused device list for tests."""
    return [
        create_online_device(
            "d1",
            "Device 1",
            button_keys=(),
            texts={PARAM_COUNT_DOWN_SWITCH: {PARAM_STATE: "15"}},
        ),
    ]


def default_mock_devices() -> list[ImouHaDevice]:
    """Return a fresh default device list for tests."""
    return [
        create_online_device(
            "d1",
            "Device 1",
            button_keys=(PARAM_MUTE, PARAM_PTZ_UP, PARAM_RESTART_DEVICE),
        ),
    ]


def sensor_mock_devices() -> list[ImouHaDevice]:
    """Return a fresh sensor-focused device list for tests."""
    return [
        create_online_device(
            "d1",
            "Device 1",
            button_keys=(),
            sensors=DEFAULT_SENSORS,
        ),
    ]


def select_mock_devices() -> list[ImouHaDevice]:
    """Return a fresh select-focused device list for tests."""
    return [
        create_online_device(
            "d1",
            "Device 1",
            button_keys=(),
            selects=DEFAULT_SELECTS,
        ),
    ]


def binary_sensor_mock_devices() -> list[ImouHaDevice]:
    """Return a fresh binary-sensor-focused device list for tests."""
    return [
        create_online_device(
            "d1",
            "Device 1",
            button_keys=(),
            binary_sensors=DEFAULT_BINARY_SENSORS,
        ),
    ]
