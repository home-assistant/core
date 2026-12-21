"""Tests for the Flexit Nordic (BACnet) sensor entities."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.flexit_bacnet.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow

from . import setup_with_selected_platforms


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test sensor states are correctly collected from library."""

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SENSOR])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("humidity", [None, 0.0])
async def test_extract_air_humidity_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    humidity: float | None,
) -> None:
    """Test extract air humidity sensor is not created on units without the sensor."""
    mock_flexit_bacnet.extract_air_humidity = humidity

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SENSOR])

    assert hass.states.get("sensor.device_name_extract_air_temperature")
    assert not entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, "0000-0001-extract_air_humidity"
    )


@pytest.mark.parametrize(
    ("property_name", "unique_id"),
    [
        pytest.param("plant_state", "0000-0001-plant_state", id="plant_state"),
        pytest.param(
            "plant_operating_mode",
            "0000-0001-plant_operating_mode",
            id="plant_operating_mode",
        ),
        pytest.param(
            "dehumidification_fan_control",
            "0000-0001-dehumidification_fan_control",
            id="dehumidification_fan_control",
        ),
        pytest.param(
            "humidity_setpoint_present",
            "0000-0001-humidity_setpoint",
            id="humidity_setpoint",
        ),
        pytest.param(
            "dehumidification_slope",
            "0000-0001-dehumidification_slope",
            id="dehumidification_slope",
        ),
    ],
)
async def test_sensor_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    property_name: str,
    unique_id: str,
) -> None:
    """Test sensors are not created on units without the object."""
    setattr(mock_flexit_bacnet, property_name, None)

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SENSOR])

    assert not entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)


async def test_plant_state_unknown_value(
    hass: HomeAssistant,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a plant state outside the known states is reported as unknown."""
    mock_flexit_bacnet.plant_state = 99

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SENSOR])

    assert hass.states.get("sensor.device_name_plant_state").state == STATE_UNKNOWN


async def test_plant_state_missing_value(
    hass: HomeAssistant,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a plant state that is missing after setup is reported as unknown."""
    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SENSOR])
    assert hass.states.get("sensor.device_name_plant_state").state != STATE_UNKNOWN

    mock_flexit_bacnet.plant_state = None
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, utcnow())
    await hass.async_block_till_done()

    assert hass.states.get("sensor.device_name_plant_state").state == STATE_UNKNOWN
