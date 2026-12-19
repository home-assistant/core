"""Tests for YoLink sensors."""

from copy import deepcopy
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from yolink.const import (
    ATTR_DEVICE_HUB,
    ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
    ATTR_DEVICE_MULTI_FUNCTIONAL_SENSOR,
    ATTR_DEVICE_OUTLET,
    ATTR_DEVICE_POWER_FAILURE_ALARM,
    ATTR_DEVICE_SOIL_TH_SENSOR,
    ATTR_DEVICE_SPEAKER_HUB,
    ATTR_DEVICE_TH_SENSOR,
    ATTR_DEVICE_WATER_DEPTH_SENSOR,
    ATTR_DEVICE_WATER_METER_CONTROLLER,
)
from yolink.device import YoLinkDevice, YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.components.yolink import DOMAIN
from homeassistant.const import (
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import setup_device

MODEL_WATER_METER_YS5018_UC = "YS5018-UC"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_model", "has_core_temperature"),
    [
        pytest.param("YS6614-UC", True, id="ys6614-uc"),
        pytest.param("YS6614-EC", True, id="ys6614-ec"),
        pytest.param("YS6614", True, id="ys6614"),
        pytest.param("YS6602-UC", False, id="other-model"),
    ],
)
async def test_core_temperature_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_model: str,
    has_core_temperature: bool,
) -> None:
    """Test core temperature is exposed for the supported outlet model."""
    device = _mock_device(
        device_id="outlet",
        device_name="Outlet",
        device_type=ATTR_DEVICE_OUTLET,
        device_model=device_model,
        state={"coreTemperature": 25},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "outlet coreTemperature"
    )
    assert (entity_id is not None) is has_core_temperature


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_water_depth_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Expose water depth for supported devices."""
    device = _mock_device(
        device_id="water-depth",
        device_name="Water Depth",
        device_type=ATTR_DEVICE_WATER_DEPTH_SENSOR,
        device_model="YS8007-UC",
        state={"waterDepth": 1.5},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "water-depth waterDepth"
    )
    assert entity_id is not None


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("enabled", "beep_state", "mute_state"),
    [(True, "enabled", "muted"), (False, "disabled", "unmuted")],
)
async def test_power_failure_alarm_audio_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    enabled: bool,
    beep_state: str,
    mute_state: str,
) -> None:
    """Test the power failure alarm's beep and mute status sensors."""
    device = _mock_device(
        device_id="power-failure-alarm",
        device_name="Alarm",
        device_type=ATTR_DEVICE_POWER_FAILURE_ALARM,
        device_model="YS7106-UC",
        state={"beep": enabled, "mute": enabled},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    beep = hass.states.get("sensor.alarm_power_failure_alarm_beep")
    assert beep is not None
    assert beep.state == beep_state
    mute = hass.states.get("sensor.alarm_power_failure_alarm_mute")
    assert mute is not None
    assert mute.state == mute_state


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_volume_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Test that each volume device exposes its corresponding entity."""
    alarm = _mock_device(
        device_id="alarm",
        device_name="Alarm",
        device_type=ATTR_DEVICE_POWER_FAILURE_ALARM,
        device_model="YS7106-UC",
        state={"sound": 2},
    )
    speaker = _mock_device(
        device_id="speaker",
        device_name="Speaker",
        device_type=ATTR_DEVICE_SPEAKER_HUB,
        device_model="YS1604-UC",
        state={"online": True, "options": {"volume": 8}},
    )
    await _async_setup_devices(
        hass, mock_config_entry, mock_yolink_home, [alarm, speaker]
    )

    alarm_volume = hass.states.get("sensor.alarm_power_failure_alarm_volume")
    assert alarm_volume is not None
    assert alarm_volume.state == "medium"
    speaker_volume = hass.states.get("number.speaker_volume")
    assert speaker_volume is not None
    assert float(speaker_volume.state) == 8

    assert (
        entity_registry.async_get_entity_id(
            NUMBER_DOMAIN, DOMAIN, "alarm options_volume"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, "speaker sound")
        is None
    )


def _mock_device(
    *,
    device_id: str,
    device_name: str,
    device_type: str,
    device_model: str,
    state: dict[str, Any],
) -> YoLinkDevice:
    """Create a YoLink device with a mocked API response."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute = AsyncMock(
        return_value=BRDP(
            code="000000",
            desc="Success",
            data={"state": deepcopy(state), "reportAt": dt_util.utcnow().isoformat()},
        )
    )
    return create_device(
        YoLinkDeviceMode(
            deviceId=device_id,
            name=device_name,
            token="REDACTED",
            type=device_type,
            modelName=device_model,
        ),
        client,
    )


async def _async_setup_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    devices: list[YoLinkDevice],
) -> None:
    """Set up YoLink with the supplied devices."""
    mock_yolink_home.return_value.get_devices.return_value = devices
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


def _assert_temperature_state(
    hass: HomeAssistant,
    entity_id: str,
    expected_temperature: float,
) -> None:
    """Assert a temperature sensor's public state and attributes."""
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == str(expected_temperature)
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "has_signal"),
    [
        pytest.param(ATTR_DEVICE_HUB, False, id="hub"),
        pytest.param(ATTR_DEVICE_SPEAKER_HUB, False, id="speaker-hub"),
        pytest.param(ATTR_DEVICE_TH_SENSOR, True, id="temperature-sensor"),
    ],
)
async def test_signal_strength_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    has_signal: bool,
) -> None:
    """Register signal strength for devices that support it."""
    device = _mock_device(
        device_id="hub",
        device_name="Hub",
        device_type=device_type,
        device_model="YS1603-UC",
        state={},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "hub loraInfo"
    )
    assert (entity_id is not None) is has_signal


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "has_battery"),
    [
        pytest.param(ATTR_DEVICE_TH_SENSOR, True, id="temperature-sensor"),
        pytest.param(ATTR_DEVICE_OUTLET, False, id="outlet"),
    ],
)
async def test_battery_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    has_battery: bool,
) -> None:
    """Test battery entity creation follows the device capability."""
    device = _mock_device(
        device_id="battery-test-device",
        device_name="Battery Test Device",
        device_type=device_type,
        device_model="YS9999-UC",
        state={},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    battery_entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "battery-test-device battery"
    )
    assert (battery_entity_id is not None) is has_battery


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_model", "device_id", "device_name"),
    [
        pytest.param(
            MODEL_WATER_METER_YS5018_UC,
            "water-meter-uc",
            "FlowSmart Water Meter UC",
            id="ys5018-uc",
        ),
        pytest.param(
            "YS5018-EC",
            "water-meter-ec",
            "FlowSmart Water Meter EC",
            id="ys5018-ec",
        ),
    ],
)
async def test_water_meter_temperature(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    water_meter_report: dict[str, Any],
    device_model: str,
    device_id: str,
    device_name: str,
) -> None:
    """Test YS5018 water meters expose top-level water temperature."""
    device = _mock_device(
        device_id=device_id,
        device_name=device_name,
        device_type=ATTR_DEVICE_WATER_METER_CONTROLLER,
        device_model=device_model,
        state=water_meter_report["data"],
    )

    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{device_id} temperature"
    )
    assert entity_id is not None
    _assert_temperature_state(hass, entity_id, 17.7)


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_other_water_meter_has_no_temperature_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    water_meter_report: dict[str, Any],
) -> None:
    """Test another water meter model does not expose temperature."""
    device = _mock_device(
        device_id="other-water-meter",
        device_name="Other Water Meter",
        device_type=ATTR_DEVICE_WATER_METER_CONTROLLER,
        device_model="YS5008-UC",
        state=water_meter_report["data"],
    )

    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, "other-water-meter temperature"
        )
        is None
    )


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "state", "expected_temperature"),
    [
        pytest.param(
            ATTR_DEVICE_TH_SENSOR,
            {"temperature": 20.1},
            20.1,
            id="th-sensor",
        ),
        pytest.param(
            ATTR_DEVICE_SOIL_TH_SENSOR,
            {"state": {"temperature": 20.2}},
            20.2,
            id="soil-th-sensor",
        ),
        pytest.param(
            ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
            {"state": {"temperature": 20.3}},
            20.3,
            id="multi-caps-leak-sensor",
        ),
        pytest.param(
            ATTR_DEVICE_MULTI_FUNCTIONAL_SENSOR,
            {"state": {"temperature": 20.4}},
            20.4,
            id="multi-functional-sensor",
        ),
    ],
)
async def test_existing_temperature_devices(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    state: dict[str, Any],
    expected_temperature: float,
) -> None:
    """Test existing temperature-capable device types remain supported."""
    device = _mock_device(
        device_id="temperature-device",
        device_name="Temperature Device",
        device_type=device_type,
        device_model="YS9999-UC",
        state=state,
    )

    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "temperature-device temperature"
    )
    assert entity_id is not None
    _assert_temperature_state(hass, entity_id, expected_temperature)


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "device_model", "has_humidity"),
    [
        pytest.param(
            ATTR_DEVICE_TH_SENSOR, "YS8003-UC", True, id="temperature-and-humidity"
        ),
        pytest.param(
            ATTR_DEVICE_TH_SENSOR, "YS8004-EC", False, id="temperature-only-with-suffix"
        ),
        pytest.param(
            ATTR_DEVICE_TH_SENSOR, "YS8004", False, id="temperature-only-without-suffix"
        ),
        pytest.param(ATTR_DEVICE_SOIL_TH_SENSOR, "YS8009-UC", True, id="soil-sensor"),
        pytest.param(
            ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR, "YS9999-UC", False, id="leak-sensor"
        ),
        pytest.param(
            ATTR_DEVICE_MULTI_FUNCTIONAL_SENSOR,
            "YS9999-UC",
            False,
            id="multifunctional",
        ),
    ],
)
async def test_humidity_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    device_model: str,
    has_humidity: bool,
) -> None:
    """Test humidity entity creation follows the device model capability."""
    device = _mock_device(
        device_id="test-sensor",
        device_name="Test Sensor",
        device_type=device_type,
        device_model=device_model,
        state={"temperature": 21.0},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    humidity_entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "test-sensor humidity"
    )
    assert (humidity_entity_id is not None) is has_humidity


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_water_meter_temperature_retained_on_partial_report(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    water_meter_report: dict[str, Any],
) -> None:
    """Test a partial report does not clear the last water temperature."""
    device = _mock_device(
        device_id="water-meter-uc",
        device_name="FlowSmart Water Meter UC",
        device_type=ATTR_DEVICE_WATER_METER_CONTROLLER,
        device_model=MODEL_WATER_METER_YS5018_UC,
        state=water_meter_report["data"],
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, "water-meter-uc temperature"
    )
    assert entity_id is not None
    _assert_temperature_state(hass, entity_id, 17.7)

    partial_report = {
        "state": {
            "valve": "closed",
            "waterFlowing": False,
        }
    }
    device.resolve_message(partial_report, "Report")
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, partial_report)
    await hass.async_block_till_done()

    _assert_temperature_state(hass, entity_id, 17.7)


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_sensor_availability_after_report_timeout(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Test that a new report restores a temperature sensor after its timeout."""
    device = _mock_device(
        device_id="temperature-device",
        device_name="Temperature Device",
        device_type=ATTR_DEVICE_TH_SENSOR,
        device_model="YS8003-UC",
        state={"temperature": 20.1},
    )
    await _async_setup_devices(hass, mock_config_entry, mock_yolink_home, [device])

    entity_id = "sensor.temperature_device_temperature"
    _assert_temperature_state(hass, entity_id, 20.1)

    freezer.tick(timedelta(seconds=device.keepalive_time + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    device.update_last_report_at(dt_util.utcnow())
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"temperature": 21.1})
    await hass.async_block_till_done()
    _assert_temperature_state(hass, entity_id, 21.1)


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_empty_battery_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A zero battery report maps to zero percent."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        "THSensor",
        {"temperature": 20, "battery": 0},
    )
    assert hass.states.get("sensor.device_battery").state == "0"
