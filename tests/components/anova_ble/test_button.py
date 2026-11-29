"""Test the Anova BLE clear alarm button."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

ENTITY_ID = "button.anova_clear_alarm"


@pytest.fixture
def platforms() -> list[Platform]:
    """Only set up the button platform."""
    return [Platform.BUTTON]


async def test_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the button matches the snapshot."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_press(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test pressing clears the alarm and reads back the state."""
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_anova.async_clear_alarm.assert_awaited_once_with()
    assert mock_anova.async_get_state.await_count == 2
