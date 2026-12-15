"""Tests for the Geniushub climate platform."""

from unittest.mock import ANY, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("mock_geniushub_cloud")
async def test_cloud_all_sensors(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the creation of the Genius Hub climate entities."""
    with patch("homeassistant.components.geniushub.PLATFORMS", [Platform.CLIMATE]):
        await setup_integration(hass, mock_cloud_config_entry)

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_cloud_config_entry.entry_id
    )


@pytest.mark.usefixtures("mock_geniushub_cloud")
async def test_set_temperature(
    hass: HomeAssistant,
    mock_cloud_config_entry: MockConfigEntry,
) -> None:
    """Test setting the temperature overrides the zone for an hour."""
    with patch("homeassistant.components.geniushub.PLATFORMS", [Platform.CLIMATE]):
        await setup_integration(hass, mock_cloud_config_entry)

    with patch(
        "geniushubclient.zone.GeniusZone.set_override", autospec=True
    ) as mock_set_override:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: "climate.bedroom",
                ClimateServiceArgument.TEMPERATURE: 21.5,
            },
            blocking=True,
        )

    mock_set_override.assert_awaited_once_with(ANY, 21.5, 3600)
