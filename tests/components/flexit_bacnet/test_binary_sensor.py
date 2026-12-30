"""Tests for the Flexit Nordic (BACnet) binary sensor entities."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.flexit_bacnet.const import DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_with_selected_platforms


async def test_binary_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test binary sensor states are correctly collected from library."""

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.BINARY_SENSOR]
    )
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("property_name", "unique_id"),
    [
        pytest.param(
            "free_cooling_active",
            "0000-0001-free_cooling_active",
            id="free_cooling_active",
        ),
        pytest.param(
            "dehumidification_by_slope",
            "0000-0001-dehumidification_by_slope",
            id="dehumidification_by_slope",
        ),
    ],
)
async def test_binary_sensor_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    property_name: str,
    unique_id: str,
) -> None:
    """Test binary sensors are not created on units without the object."""
    setattr(mock_flexit_bacnet, property_name, None)

    await setup_with_selected_platforms(
        hass, mock_config_entry, [Platform.BINARY_SENSOR]
    )

    assert not entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, unique_id
    )
    assert entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, "0000-0001-air_filter_polluted"
    )
