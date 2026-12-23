"""Tests for Midea binary_sensor.py."""

from collections.abc import Callable
from unittest.mock import patch

from midealocal.const import DeviceType
from midealocal.devices.a1 import DeviceAttributes as A1Attributes
from midealocal.devices.ac import DeviceAttributes as ACAttributes
from midealocal.devices.b0 import DeviceAttributes as B0Attributes
from midealocal.devices.ca import DeviceAttributes as CAAttributes
from midealocal.devices.dc import DeviceAttributes as DCAttributes
from midealocal.devices.e1 import DeviceAttributes as E1Attributes
from midealocal.devices.e2 import DeviceAttributes as E2Attributes
from midealocal.devices.e3 import DeviceAttributes as E3Attributes
from midealocal.devices.x26 import DeviceAttributes as X26Attributes
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import DummyDevice, SetDeviceAttribute, entity_entries
from .const import TEST_DEVICE_ID


def _ac_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.comfort_mode: False,
            ACAttributes.eco_mode: False,
            ACAttributes.boost_mode: False,
            ACAttributes.sleep_mode: False,
            ACAttributes.frost_protect: False,
            ACAttributes.fan_speed: 103,
            ACAttributes.swing_vertical: True,
            ACAttributes.swing_horizontal: True,
            ACAttributes.indoor_humidity: 50,
            ACAttributes.full_dust: True,
            ACAttributes.water_pump_running: True,
            ACAttributes.error_code: 0,
        },
    )


def _a1_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.A1,
        attributes={
            A1Attributes.power: True,
            A1Attributes.tank_full: False,
            A1Attributes.error_code: 0x25,
        },
    )


def _b0_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.B0,
        attributes={
            B0Attributes.door: False,
            B0Attributes.child_lock: True,
        },
    )


def _ca_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.CA,
        attributes={
            CAAttributes.refrigerator_door: True,
            CAAttributes.freezer_door: False,
            CAAttributes.refrigerator_door_overtime: True,
            CAAttributes.freezer_door_overtime: False,
        },
    )


def _e1_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.E1,
        attributes={
            E1Attributes.door: True,
            E1Attributes.rinse_aid: False,
            E1Attributes.salt: True,
        },
    )


def _e2_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.E2,
        attributes={
            E2Attributes.protection: True,
            E2Attributes.heating: True,
            E2Attributes.keep_warm: False,
        },
    )


def _e3_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.E3,
        attributes={
            E3Attributes.protection: False,
        },
    )


def _x26_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.X26,
        attributes={X26Attributes.current_radar: True},
    )


def _dc_device() -> DummyDevice:
    return DummyDevice(
        DeviceType.DC,
        attributes={
            DCAttributes.door_warn: True,
        },
    )


@pytest.mark.parametrize(
    "device",
    [
        pytest.param(_a1_device(), id="a1"),
        pytest.param(_ac_device(), id="ac"),
        pytest.param(_b0_device(), id="b0"),
        pytest.param(_ca_device(), id="ca"),
        pytest.param(_dc_device(), id="dc"),
        pytest.param(_e1_device(), id="e1"),
        pytest.param(_e2_device(), id="e2"),
        pytest.param(_e3_device(), id="e3"),
        pytest.param(_x26_device(), id="x26"),
    ],
)
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device: DummyDevice,
) -> None:
    """Test binary_sensor entities are created."""
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.BINARY_SENSOR]):
        await setup_integration(hass, config_entry, device)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_binary_sensor_state_update(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    set_device_attribute: SetDeviceAttribute,
) -> None:
    """Test binary_sensor state follows push updates from the device."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.full_dust: False,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.BINARY_SENSOR]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_full_dust"]

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "off"

    await set_device_attribute(device, ACAttributes.full_dust, True)

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "on"


async def test_binary_sensor_unknown_for_non_bool_value(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
) -> None:
    """Test binary_sensor is unknown when the device reports a non-bool value."""
    device = DummyDevice(
        DeviceType.AC,
        attributes={
            ACAttributes.power: True,
            ACAttributes.mode: 1,
            ACAttributes.target_temperature: 22.0,
            ACAttributes.indoor_temperature: 21.0,
            ACAttributes.full_dust: None,
        },
    )
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.BINARY_SENSOR]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_full_dust"]

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == "unknown"


@pytest.mark.parametrize(
    ("error_code", "expected_state"),
    [
        pytest.param(0, "off", id="no_error"),
        pytest.param(0x25, "on", id="error"),
        pytest.param(None, "unknown", id="unset"),
    ],
)
async def test_error_binary_sensor(
    hass: HomeAssistant,
    mock_config_entry: Callable[[DummyDevice], MockConfigEntry],
    set_device_attribute: SetDeviceAttribute,
    error_code: int | None,
    expected_state: str,
) -> None:
    """Test the problem binary_sensor follows the device error code."""
    device = _ac_device()
    config_entry = mock_config_entry(device)
    with patch("homeassistant.components.midea._PLATFORMS", [Platform.BINARY_SENSOR]):
        await setup_integration(hass, config_entry, device)

    entity_entry = entity_entries(hass, config_entry)[f"{TEST_DEVICE_ID}_error"]

    await set_device_attribute(device, ACAttributes.error_code, error_code)

    state = hass.states.get(entity_entry.entity_id)
    assert state is not None
    assert state.state == expected_state
