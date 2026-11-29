"""Test the Anova BLE temperature unit select."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.anova_ble.client import AnovaBLEError, TemperatureUnit
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import STOPPED_STATE

ENTITY_ID = "select.anova_temperature_unit"


@pytest.fixture
def platforms() -> list[Platform]:
    """Only set up the select platform."""
    return [Platform.SELECT]


async def test_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the select entity matches the snapshot."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_select_unit(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test switching the unit reads back the new state."""
    mock_anova.async_get_state.return_value = replace(
        STOPPED_STATE, unit=TemperatureUnit.FAHRENHEIT
    )
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: ENTITY_ID, SelectServiceArgument.OPTION: "fahrenheit"},
        blocking=True,
    )
    mock_anova.async_set_unit.assert_awaited_once_with(TemperatureUnit.FAHRENHEIT)
    assert hass.states.get(ENTITY_ID).state == "fahrenheit"


async def test_select_unit_error(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test a failed switch raises a translated error."""
    mock_anova.async_set_unit.side_effect = AnovaBLEError("boom")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                SelectServiceArgument.OPTION: "fahrenheit",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "communication_error"
