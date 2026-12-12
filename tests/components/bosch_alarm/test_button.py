"""Tests for Bosch Alarm component."""

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

from bosch_alarm_mode2 import PanelFeature
from bosch_alarm_mode2.connection import NackError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration

ENTITY_ID = "button.bosch_solution_3000_panic_alarm"


@pytest.fixture(autouse=True)
async def platforms() -> AsyncGenerator[None]:
    """Return the platforms to be loaded for this test."""
    with patch("homeassistant.components.bosch_alarm.PLATFORMS", [Platform.BUTTON]):
        yield


@pytest.mark.parametrize("model", ["solution_3000", "amax_3000"])
async def test_button(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the button state."""
    await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_panic_alarm(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test pressing the panic alarm button."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_panel.panic_alarm.assert_awaited_once()


@pytest.mark.parametrize("model", ["solution_3000"])
async def test_panic_alarm_refused(
    hass: HomeAssistant,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a refused panic alarm raises an error."""
    await setup_integration(hass, mock_config_entry)
    mock_panel.panic_alarm.side_effect = NackError()
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert exc_info.value.translation_key == "panic_alarm_failed"


@pytest.mark.parametrize("supported_features", [PanelFeature.POINT_BYPASS])
async def test_no_panic_alarm_without_feature(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_panel: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that no panic alarm button is created when unsupported."""
    await setup_integration(hass, mock_config_entry)
    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
