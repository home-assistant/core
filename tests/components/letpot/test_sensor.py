"""Test sensor entities for the LetPot integration."""

from dataclasses import replace
from unittest.mock import MagicMock, patch

from letpot.models import TemperatureUnit
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from . import MAX_STATUS, setup_integration


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sensor entities."""
    with patch("homeassistant.components.letpot.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_fahrenheit_temperature_unit(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_device_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that TemperatureUnit.FAHRENHEIT (0) is not treated as falsy."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    fahrenheit_status = replace(
        MAX_STATUS,
        temperature_unit=TemperatureUnit.FAHRENHEIT,
        temperature_value=68,
    )
    with (
        patch("homeassistant.components.letpot.PLATFORMS", [Platform.SENSOR]),
        patch(
            "tests.components.letpot.conftest._mock_device_status",
            return_value=fahrenheit_status,
        ),
    ):
        await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get("sensor.garden_temperature")
    assert entry is not None
    assert entry.unit_of_measurement == UnitOfTemperature.FAHRENHEIT

    state = hass.states.get("sensor.garden_temperature")
    assert state is not None
    assert state.state == "68"
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.FAHRENHEIT
