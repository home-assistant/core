"""Test the Anova BLE timer switch."""

from dataclasses import replace
from unittest.mock import MagicMock

from pyanova_ble import AnovaBLENotRunningError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.anova_ble.const import DEFAULT_TIMER_MINUTES
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import RUNNING_STATE

ENTITY_ID = "switch.anova_timer"


@pytest.fixture
def platforms() -> list[Platform]:
    """Only set up the switch platform."""
    return [Platform.SWITCH]


async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the switch matches the snapshot."""
    mock_anova.async_get_state.return_value = RUNNING_STATE
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("timer_minutes", "expected"),
    [
        pytest.param(0, DEFAULT_TIMER_MINUTES, id="new"),
        pytest.param(12, None, id="resume"),
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    timer_minutes: int,
    expected: int | None,
) -> None:
    """Test a paused timer resumes and a finished one starts afresh."""
    mock_anova.async_get_state.return_value = replace(
        RUNNING_STATE, timer_minutes=timer_minutes, timer_running=False
    )
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_anova.async_start_timer.assert_awaited_once_with(expected)


async def test_turn_off(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test pausing the timer reads back the new state."""
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_anova.async_stop_timer.assert_awaited_once_with()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_turn_on_not_cooking(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test starting the timer while not cooking raises a translated error."""
    mock_anova.async_start_timer.side_effect = AnovaBLENotRunningError("stopped")
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_key == "not_cooking"
