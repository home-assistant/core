"""Test for the SmartThings fan platform."""

from unittest.mock import AsyncMock

from pysmartthings import Attribute, Capability, Command
from pysmartthings.models import HealthStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.smartthings import MAIN
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import (
    setup_integration,
    snapshot_smartthings_entities,
    trigger_health_update,
    trigger_update,
)


@pytest.fixture
def platforms() -> list[Platform]:
    """Return the platforms to set up."""
    return [Platform.FAN]


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_integration(hass, mock_config_entry)

    snapshot_smartthings_entities(hass, entity_registry, snapshot, Platform.FAN)


@pytest.mark.parametrize(
    ("device_fixture", "entity_id", "device_id"),
    [
        ("fake_fan", "fan.theater_fake_fan", "f1af21a2-d5a1-437c-b10a-b34a87394b71"),
        ("da_ks_hood_01001", "fan.range_hood", "fa5fca25-fa7a-1807-030a-2f72ee0f7bff"),
    ],
)
@pytest.mark.parametrize(
    ("action", "command"),
    [
        (FanService.TURN_ON, Command.ON),
        (FanService.TURN_OFF, Command.OFF),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    action: str,
    command: Command,
    entity_id: str,
    device_id: str,
) -> None:
    """Test turning on and off."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        action,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        device_id,
        Capability.SWITCH,
        command,
        MAIN,
    )


@pytest.mark.parametrize("device_fixture", ["fake_fan"])
async def test_set_percentage(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the speed percentage of the fan."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {
            TargetKey.ENTITY_ID: "fan.theater_fake_fan",
            FanServiceArgument.PERCENTAGE: 50,
        },
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "f1af21a2-d5a1-437c-b10a-b34a87394b71",
        Capability.FAN_SPEED,
        Command.SET_FAN_SPEED,
        MAIN,
        argument=2,
    )


@pytest.mark.parametrize(
    ("device_fixture", "entity_id", "device_id"),
    [
        ("fake_fan", "fan.theater_fake_fan", "f1af21a2-d5a1-437c-b10a-b34a87394b71"),
        ("da_ks_hood_01001", "fan.range_hood", "fa5fca25-fa7a-1807-030a-2f72ee0f7bff"),
    ],
)
async def test_set_percentage_off(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    device_id: str,
) -> None:
    """Test setting the speed percentage of the fan."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: entity_id, FanServiceArgument.PERCENTAGE: 0},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        device_id,
        Capability.SWITCH,
        Command.OFF,
        MAIN,
    )


@pytest.mark.parametrize("device_fixture", ["fake_fan"])
async def test_set_percentage_on(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the speed percentage of the fan."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "fan.theater_fake_fan",
            FanServiceArgument.PERCENTAGE: 50,
        },
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "f1af21a2-d5a1-437c-b10a-b34a87394b71",
        Capability.FAN_SPEED,
        Command.SET_FAN_SPEED,
        MAIN,
        argument=2,
    )


@pytest.mark.parametrize("device_fixture", ["fake_fan"])
async def test_set_preset_mode(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the speed percentage of the fan."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: "fan.theater_fake_fan",
            FanServiceArgument.PRESET_MODE: "turbo",
        },
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "f1af21a2-d5a1-437c-b10a-b34a87394b71",
        Capability.AIR_CONDITIONER_FAN_MODE,
        Command.SET_FAN_MODE,
        MAIN,
        argument="turbo",
    )


@pytest.mark.parametrize("device_fixture", ["fake_fan"])
async def test_availability(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test availability."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("fan.theater_fake_fan").state == STATE_OFF

    await trigger_health_update(
        hass, devices, "f1af21a2-d5a1-437c-b10a-b34a87394b71", HealthStatus.OFFLINE
    )

    assert hass.states.get("fan.theater_fake_fan").state == STATE_UNAVAILABLE

    await trigger_health_update(
        hass, devices, "f1af21a2-d5a1-437c-b10a-b34a87394b71", HealthStatus.ONLINE
    )

    assert hass.states.get("fan.theater_fake_fan").state == STATE_OFF


@pytest.mark.parametrize("device_fixture", ["fake_fan"])
async def test_availability_at_start(
    hass: HomeAssistant,
    unavailable_device: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unavailable at boot."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("fan.theater_fake_fan").state == STATE_UNAVAILABLE


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
async def test_set_hood_percentage(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the speed percentage of the hood."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: "fan.range_hood", FanServiceArgument.PERCENTAGE: 50},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
        Capability.SAMSUNG_CE_HOOD_FAN_SPEED,
        Command.SET_HOOD_FAN_SPEED,
        MAIN,
        argument=16,
    )


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
async def test_set_hood_preset_mode(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting the preset mode of the hood."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: "fan.range_hood",
            FanServiceArgument.PRESET_MODE: "smart",
        },
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
        Capability.SAMSUNG_CE_HOOD_FAN_SPEED,
        Command.SET_HOOD_FAN_SPEED,
        MAIN,
        argument=14,
    )


@pytest.mark.parametrize("device_fixture", ["da_ks_hood_01001"])
async def test_updating_hood_preset_mode(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test updating the preset mode of the hood."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("fan.range_hood")
    assert state
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] is None
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] == 25

    await trigger_update(
        hass,
        devices,
        "fa5fca25-fa7a-1807-030a-2f72ee0f7bff",
        Capability.SAMSUNG_CE_HOOD_FAN_SPEED,
        Attribute.HOOD_FAN_SPEED,
        14,
    )

    state = hass.states.get("fan.range_hood")
    assert state
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] == "smart"
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] is None
