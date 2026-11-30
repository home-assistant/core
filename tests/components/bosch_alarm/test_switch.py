"""Tests for Bosch Alarm component."""

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2.connection import NackError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import call_observable, setup_integration


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.bosch_alarm.PLATFORMS", [Platform.SWITCH]):
        yield


async def test_update_switch_device(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    output: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that output state changes after turning on the output."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "switch.output_a"
    assert hass.states.get(entity_id).state == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    output.is_active.return_value = True
    await call_observable(hass, output.status_observer)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_unlock_door(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    door: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that door state changes after unlocking the door."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "switch.main_door_locked"
    assert hass.states.get(entity_id).state == STATE_ON
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    door.is_locked.return_value = False
    door.is_open.return_value = True
    await call_observable(hass, door.status_observer)
    assert hass.states.get(entity_id).state == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    door.is_locked.return_value = True
    door.is_open.return_value = False
    await call_observable(hass, door.status_observer)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_secure_door(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    door: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that door state changes after unlocking the door."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "switch.main_door_secured"
    assert hass.states.get(entity_id).state == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    door.is_secured.return_value = True
    await call_observable(hass, door.status_observer)
    assert hass.states.get(entity_id).state == STATE_ON
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    door.is_secured.return_value = False
    await call_observable(hass, door.status_observer)
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_cycle_door(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    door: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that door state changes after unlocking the door."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "switch.main_door_momentarily_unlocked"
    assert hass.states.get(entity_id).state == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    door.is_cycling.return_value = True
    await call_observable(hass, door.status_observer)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_switch(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the switch state."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_bypass_point(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    points: dict[int, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that point bypass state changes after bypassing the point."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "switch.window_bypassed"
    assert hass.states.get(entity_id).state == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_panel.point_bypass.assert_awaited_once_with(0)
    points[0].is_bypassed.return_value = True
    await call_observable(hass, points[0].status_observer)
    assert hass.states.get(entity_id).state == STATE_ON
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_panel.point_unbypass.assert_awaited_once_with(0)
    points[0].is_bypassed.return_value = False
    await call_observable(hass, points[0].status_observer)
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_bypass_only_bypassable_points(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that bypass switches are only created for bypassable points."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("switch.window_bypassed")
    assert hass.states.get("switch.door_bypassed") is None


@pytest.mark.parametrize(
    ("service", "panel_method", "translation_key"),
    [
        (SwitchService.TURN_ON, "point_bypass", "bypass_failed"),
        (SwitchService.TURN_OFF, "point_unbypass", "unbypass_failed"),
    ],
)
async def test_bypass_point_refused(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    panel_method: str,
    translation_key: str,
) -> None:
    """Test that a refused bypass raises an error."""
    await setup_integration(hass, mock_config_entry)
    getattr(mock_panel, panel_method).side_effect = NackError()
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "switch.window_bypassed"},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
