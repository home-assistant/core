"""Tests for the Mill select platform."""

from collections.abc import Generator
from enum import Enum
from unittest.mock import MagicMock, patch

from mill_local import DisplayUnit, PredictiveHeatingType
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def select_platform_only() -> Generator[None]:
    """Set up only the select platform."""
    with patch("homeassistant.components.mill.PLATFORMS", [Platform.SELECT]):
        yield


async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test the select entities."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "option", "method", "expected"),
    [
        pytest.param(
            "select.mill_heatergen3panel_predictive_heating",
            "advanced",
            "set_predictive_heating_type",
            PredictiveHeatingType.ADVANCED,
            id="predictive_heating",
        ),
        pytest.param(
            "select.mill_heatergen3panel_display_unit",
            "fahrenheit",
            "set_display_unit",
            DisplayUnit.FAHRENHEIT,
            id="display_unit",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_select_option(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    entity_id: str,
    option: str,
    method: str,
    expected: Enum,
) -> None:
    """Test changing a select option."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    getattr(mock_mill_local_client, method).assert_called_once_with(expected)
