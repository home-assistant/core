"""Test for the SmartThings cover platform."""

from unittest.mock import AsyncMock

from pysmartthings import Attribute, Capability, Command, Status
from pysmartthings.models import HealthStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
)
from homeassistant.components.smartthings.const import MAIN
from homeassistant.const import (
    ATTR_BATTERY_LEVEL,
    STATE_OPEN,
    STATE_OPENING,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import (
    setup_integration,
    snapshot_smartthings_entities,
    trigger_health_update,
    trigger_update,
)


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_integration(hass, mock_config_entry)

    snapshot_smartthings_entities(hass, entity_registry, snapshot, Platform.COVER)


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
@pytest.mark.parametrize(
    ("action", "command"),
    [
        (CoverService.OPEN, Command.OPEN),
        (CoverService.CLOSE, Command.CLOSE),
    ],
)
async def test_cover_open_close(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    action: str,
    command: Command,
) -> None:
    """Test cover open and close command."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        COVER_DOMAIN,
        action,
        {TargetKey.ENTITY_ID: "cover.curtain_1a"},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "571af102-15db-4030-b76b-245a691f74a5",
        Capability.WINDOW_SHADE,
        command,
        MAIN,
    )


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_cover_set_position(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cover set position command."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.SET_POSITION,
        {TargetKey.ENTITY_ID: "cover.curtain_1a", CoverServiceArgument.POSITION: 25},
        blocking=True,
    )
    devices.execute_device_command.assert_called_once_with(
        "571af102-15db-4030-b76b-245a691f74a5",
        Capability.SWITCH_LEVEL,
        Command.SET_LEVEL,
        MAIN,
        argument=25,
    )


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_cover_battery(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test battery extra state attribute."""
    devices.get_device_status.return_value[MAIN][Capability.BATTERY] = {
        Attribute.BATTERY: Status(50)
    }
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("cover.curtain_1a")
    assert state
    assert state.attributes[ATTR_BATTERY_LEVEL] == 50


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_cover_battery_updating(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test battery extra state attribute."""
    devices.get_device_status.return_value[MAIN][Capability.BATTERY] = {
        Attribute.BATTERY: Status(50)
    }
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("cover.curtain_1a")
    assert state
    assert state.attributes[ATTR_BATTERY_LEVEL] == 50

    await trigger_update(
        hass,
        devices,
        "571af102-15db-4030-b76b-245a691f74a5",
        Capability.BATTERY,
        Attribute.BATTERY,
        49,
    )

    state = hass.states.get("cover.curtain_1a")
    assert state
    assert state.attributes[ATTR_BATTERY_LEVEL] == 49


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_state_update(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test state update."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("cover.curtain_1a").state == STATE_OPEN

    await trigger_update(
        hass,
        devices,
        "571af102-15db-4030-b76b-245a691f74a5",
        Capability.WINDOW_SHADE,
        Attribute.WINDOW_SHADE,
        "opening",
    )

    assert hass.states.get("cover.curtain_1a").state == STATE_OPENING


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_position_update(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test position update."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get("cover.curtain_1a").attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 100
    )

    await trigger_update(
        hass,
        devices,
        "571af102-15db-4030-b76b-245a691f74a5",
        Capability.SWITCH_LEVEL,
        Attribute.LEVEL,
        50,
    )

    assert (
        hass.states.get("cover.curtain_1a").attributes[
            CoverEntityStateAttribute.CURRENT_POSITION
        ]
        == 50
    )


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_availability(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test availability."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("cover.curtain_1a").state == STATE_OPEN

    await trigger_health_update(
        hass, devices, "571af102-15db-4030-b76b-245a691f74a5", HealthStatus.OFFLINE
    )

    assert hass.states.get("cover.curtain_1a").state == STATE_UNAVAILABLE

    await trigger_health_update(
        hass, devices, "571af102-15db-4030-b76b-245a691f74a5", HealthStatus.ONLINE
    )

    assert hass.states.get("cover.curtain_1a").state == STATE_OPEN


@pytest.mark.parametrize("device_fixture", ["c2c_shade"])
async def test_availability_at_start(
    hass: HomeAssistant,
    unavailable_device: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unavailable at boot."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("cover.curtain_1a").state == STATE_UNAVAILABLE
