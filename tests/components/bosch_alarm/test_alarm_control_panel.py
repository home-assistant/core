"""Tests for Bosch Alarm component."""

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2.connection import NackError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_CONTROL_PANEL_DOMAIN,
    AlarmControlPanelService,
    AlarmControlPanelState,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import call_observable, setup_integration


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch(
        "homeassistant.components.bosch_alarm.PLATFORMS", [Platform.ALARM_CONTROL_PANEL]
    ):
        yield


async def test_update_alarm_device(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    area: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that alarm panel state changes after arming the panel."""
    await setup_integration(hass, mock_config_entry)
    entity_id = "alarm_control_panel.area1"
    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    area.is_arming.return_value = True
    area.is_disarmed.return_value = False

    await hass.services.async_call(
        ALARM_CONTROL_PANEL_DOMAIN,
        AlarmControlPanelService.ARM_AWAY,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await call_observable(hass, area.status_observer)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMING

    area.is_arming.return_value = False
    area.is_all_armed.return_value = True

    await call_observable(hass, area.status_observer)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    area.is_triggered.return_value = True

    await call_observable(hass, area.alarm_observer)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    area.is_triggered.return_value = False

    await call_observable(hass, area.alarm_observer)

    await hass.services.async_call(
        ALARM_CONTROL_PANEL_DOMAIN,
        AlarmControlPanelService.DISARM,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    area.is_all_armed.return_value = False
    area.is_disarmed.return_value = True

    await call_observable(hass, area.status_observer)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED
    await hass.services.async_call(
        ALARM_CONTROL_PANEL_DOMAIN,
        AlarmControlPanelService.ARM_HOME,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    area.is_disarmed.return_value = False
    area.is_arming.return_value = True

    await call_observable(hass, area.status_observer)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMING

    area.is_arming.return_value = False
    area.is_part_armed.return_value = True

    await call_observable(hass, area.status_observer)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_HOME
    await hass.services.async_call(
        ALARM_CONTROL_PANEL_DOMAIN,
        AlarmControlPanelService.DISARM,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    area.is_part_armed.return_value = False
    area.is_disarmed.return_value = True

    await call_observable(hass, area.status_observer)
    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_alarm_control_panel(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the alarm_control_panel state."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_alarm_control_panel_availability(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the alarm_control_panel availability."""
    await setup_integration(hass, mock_config_entry)

    assert (
        hass.states.get("alarm_control_panel.area1").state
        == AlarmControlPanelState.DISARMED
    )

    mock_panel.connection_status.return_value = False

    await call_observable(hass, mock_panel.connection_status_observer)

    assert hass.states.get("alarm_control_panel.area1").state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("service", "panel_method", "translation_key"),
    [
        (AlarmControlPanelService.DISARM, "area_disarm", "disarm_failed"),
        (AlarmControlPanelService.ARM_HOME, "area_arm_part", "arm_failed"),
        (AlarmControlPanelService.ARM_AWAY, "area_arm_all", "arm_failed"),
    ],
)
async def test_area_command_refused(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    panel_method: str,
    translation_key: str,
) -> None:
    """Test that a command refused by the panel raises a readable error."""
    await setup_integration(hass, mock_config_entry)
    getattr(mock_panel, panel_method).side_effect = NackError("NACK: ", "No authority")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            ALARM_CONTROL_PANEL_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "alarm_control_panel.area1"},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"area": "Area1"}
