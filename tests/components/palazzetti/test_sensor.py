"""Tests for the Palazzetti sensor platform."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pypalazzetti.temperature import TemperatureDefinition, TemperatureDescriptionKey
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.palazzetti.const import SCAN_INTERVAL
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_palazzetti_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.palazzetti.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_disabled_by_default(
    hass: HomeAssistant,
    mock_palazzetti_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test default enabled and disabled entities."""
    with patch("homeassistant.components.palazzetti.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    pellet_level_entry = entity_registry.async_get("sensor.stove_pellet_level")
    assert pellet_level_entry is not None
    assert pellet_level_entry.disabled_by is None

    for entity_id in (
        "sensor.stove_hydro_temperature_1",
        "sensor.stove_hydro_temperature_2",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_dynamic_temperature_sensor_discovery(
    hass: HomeAssistant,
    mock_palazzetti_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test temperature sensors discovered after initial setup are added dynamically."""
    room_temp = TemperatureDefinition(
        description_key=TemperatureDescriptionKey.ROOM_TEMP,
        state_property="T1",
    )
    wood_temp = TemperatureDefinition(
        description_key=TemperatureDescriptionKey.WOOD_COMBUSTION_TEMP,
        state_property="T3",
    )
    mock_palazzetti_client.list_temperatures.return_value = [room_temp]

    with patch("homeassistant.components.palazzetti.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get("sensor.stove_room_temperature")) is not None
    assert state.state == "21.5"
    assert hass.states.get("sensor.stove_wood_combustion_temperature") is None

    # Probe becomes non-zero on a subsequent coordinator update
    mock_palazzetti_client.list_temperatures.return_value = [room_temp, wood_temp]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        wood_state := hass.states.get("sensor.stove_wood_combustion_temperature")
    ) is not None
    assert wood_state.state == "45"

    # Subsequent update with same probes does not duplicate or break entities
    mock_palazzetti_client.T3 = 189.0
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        wood_state := hass.states.get("sensor.stove_wood_combustion_temperature")
    ) is not None
    assert wood_state.state == "189.0"
