"""Test for the SmartThings binary_sensor platform."""

from unittest.mock import AsyncMock

from pysmartthings import Attribute, Capability
from pysmartthings.models import HealthStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import (
    set_attribute_value,
    setup_integration,
    snapshot_smartthings_entities,
    trigger_health_update,
    trigger_update,
)


@pytest.fixture
def platforms() -> list[Platform]:
    """Return the platforms to set up."""
    return [Platform.BINARY_SENSOR]


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_integration(hass, mock_config_entry)

    snapshot_smartthings_entities(
        hass, entity_registry, snapshot, Platform.BINARY_SENSOR
    )


@pytest.mark.parametrize("device_fixture", ["da_ref_normal_000001"])
async def test_state_update(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test state update."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get("binary_sensor.theater_refrigerator_fridge_door").state
        == STATE_OFF
    )

    await trigger_update(
        hass,
        devices,
        "7db87911-7dce-1cf2-7119-b953432a2f09",
        Capability.CONTACT_SENSOR,
        Attribute.CONTACT,
        "open",
        component="cooler",
    )

    assert (
        hass.states.get("binary_sensor.theater_refrigerator_fridge_door").state
        == STATE_ON
    )


@pytest.mark.parametrize("device_fixture", ["da_ref_normal_100001"])
@pytest.mark.parametrize(
    ("model_number", "cooler_setpoint", "freezer_setpoint"),
    [
        pytest.param("DONGLE_0281|test", 1, None, id="refrigerator"),
        pytest.param("DONGLE_0280|test", None, -22, id="freezer"),
    ],
)
async def test_legacy_refrigerator_door(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    model_number: str,
    cooler_setpoint: int | None,
    freezer_setpoint: int | None,
) -> None:
    """Test the single physical door on legacy refrigerator and freezer profiles."""
    device = devices.get_devices.return_value[0]
    assert device.ocf is not None
    device.ocf.model_number = model_number

    set_attribute_value(
        devices,
        Capability.THERMOSTAT_COOLING_SETPOINT,
        Attribute.COOLING_SETPOINT,
        cooler_setpoint,
        component="cooler",
    )
    set_attribute_value(
        devices,
        Capability.THERMOSTAT_COOLING_SETPOINT,
        Attribute.COOLING_SETPOINT,
        freezer_setpoint,
        component="freezer",
    )
    await setup_integration(hass, mock_config_entry)

    entity_id = "binary_sensor.kjoleskap_door"
    device_id = device.device_id

    assert hass.states.get(entity_id).state == STATE_OFF
    assert hass.states.get("binary_sensor.kjoleskap_fridge_door") is None
    assert hass.states.get("binary_sensor.kjoleskap_freezer_door") is None
    assert hass.states.get("binary_sensor.kjoleskap_coolselect_door") is None

    assert [
        call.args[1]
        for call in devices.add_device_capability_event_listener.call_args_list
        if call.args[0] == device_id and call.args[2] == Capability.CONTACT_SENSOR
    ] == ["main"]

    await trigger_update(
        hass, devices, device_id, Capability.CONTACT_SENSOR, Attribute.CONTACT, "open"
    )
    assert hass.states.get(entity_id).state == STATE_ON

    await trigger_update(
        hass, devices, device_id, Capability.CONTACT_SENSOR, Attribute.CONTACT, "closed"
    )
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.parametrize("device_fixture", ["da_ref_normal_100001"])
async def test_other_refrigerator_with_null_compartment_contacts(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Keep existing compartment entities for unrelated refrigerator models."""
    device = devices.get_devices.return_value[0]
    assert device.ocf is not None
    device.ocf.model_number = "TP2X_REF_20K|test"

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("binary_sensor.kjoleskap_door") is None
    assert hass.states.get("binary_sensor.kjoleskap_fridge_door") is not None
    assert hass.states.get("binary_sensor.kjoleskap_freezer_door") is not None
    assert hass.states.get("binary_sensor.kjoleskap_coolselect_door") is not None


@pytest.mark.parametrize("device_fixture", ["da_ref_normal_000001"])
async def test_availability(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test availability."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get("binary_sensor.theater_refrigerator_fridge_door").state
        == STATE_OFF
    )

    await trigger_health_update(
        hass, devices, "7db87911-7dce-1cf2-7119-b953432a2f09", HealthStatus.OFFLINE
    )

    assert (
        hass.states.get("binary_sensor.theater_refrigerator_fridge_door").state
        == STATE_UNAVAILABLE
    )

    await trigger_health_update(
        hass, devices, "7db87911-7dce-1cf2-7119-b953432a2f09", HealthStatus.ONLINE
    )

    assert (
        hass.states.get("binary_sensor.theater_refrigerator_fridge_door").state
        == STATE_OFF
    )


@pytest.mark.parametrize("device_fixture", ["da_ref_normal_000001"])
async def test_availability_at_start(
    hass: HomeAssistant,
    unavailable_device: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unavailable at boot."""
    await setup_integration(hass, mock_config_entry)
    assert (
        hass.states.get("binary_sensor.theater_refrigerator_fridge_door").state
        == STATE_UNAVAILABLE
    )
