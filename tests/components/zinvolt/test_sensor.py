"""Tests for the Zinvolt sensor."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from zinvolt.models import BatteryState

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.zinvolt.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

PV_ENTITY_ID = "sensor.zinvolt_batterij_photovoltaic_power"
PV_UNIQUE_ID = "ZVG011025120088.photovoltaic_power"


def _register_pv_entity(
    entity_registry: er.EntityRegistry, config_entry: MockConfigEntry
) -> None:
    """Register the photovoltaic power entity as if it was created before."""
    config_entry.add_to_hass(entity_registry.hass)
    entity_registry.async_get_or_create(
        SENSOR_DOMAIN,
        DOMAIN,
        PV_UNIQUE_ID,
        config_entry=config_entry,
        suggested_object_id="zinvolt_batterij_photovoltaic_power",
    )


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_zinvolt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    mock_zinvolt_client.get_battery_status.return_value.current_power.photovoltaic_power = 325

    with patch("homeassistant.components.zinvolt._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_offline_battery_sensors_unknown(
    hass: HomeAssistant,
    mock_zinvolt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Sensors report unavailable when the battery is offline."""
    _register_pv_entity(entity_registry, mock_config_entry)
    mock_zinvolt_client.get_battery_status.return_value = BatteryState.from_json(
        await async_load_fixture(hass, "current_state_offline.json", DOMAIN)
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.zinvolt_batterij_battery").state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.zinvolt_batterij_power").state == STATE_UNAVAILABLE

    pv_state = hass.states.get(PV_ENTITY_ID)
    assert pv_state is not None
    assert pv_state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("pv_power", [0, None], ids=["zero", "missing"])
async def test_photovoltaic_power_not_created_without_usage(
    hass: HomeAssistant,
    mock_zinvolt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    pv_power: int | None,
) -> None:
    """Test the photovoltaic sensor is not created without PV production."""
    mock_zinvolt_client.get_battery_status.return_value.current_power.photovoltaic_power = pv_power

    with patch("homeassistant.components.zinvolt._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PV_ENTITY_ID) is None
    assert (
        entity_registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, PV_UNIQUE_ID) is None
    )


async def test_photovoltaic_power_created_when_producing(
    hass: HomeAssistant,
    mock_zinvolt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the photovoltaic sensor is created when PV production is reported."""
    mock_zinvolt_client.get_battery_status.return_value.current_power.photovoltaic_power = 325

    with patch("homeassistant.components.zinvolt._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get(PV_ENTITY_ID)
    assert state is not None
    assert state.state == "325"


@pytest.mark.parametrize(
    ("pv_power", "expected_state"),
    [
        pytest.param(0, "0", id="zero"),
        pytest.param(None, STATE_UNKNOWN, id="missing"),
    ],
)
async def test_photovoltaic_power_created_when_registered(
    hass: HomeAssistant,
    mock_zinvolt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    pv_power: int | None,
    expected_state: str,
) -> None:
    """Test a previously created photovoltaic sensor is restored without usage."""
    _register_pv_entity(entity_registry, mock_config_entry)
    mock_zinvolt_client.get_battery_status.return_value.current_power.photovoltaic_power = pv_power

    with patch("homeassistant.components.zinvolt._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get(PV_ENTITY_ID)
    assert state is not None
    assert state.state == expected_state


async def test_photovoltaic_power_created_after_usage(
    hass: HomeAssistant,
    mock_zinvolt_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the photovoltaic sensor is added once PV production is reported."""
    current_power = mock_zinvolt_client.get_battery_status.return_value.current_power
    current_power.photovoltaic_power = 0

    with patch("homeassistant.components.zinvolt._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    assert hass.states.get(PV_ENTITY_ID) is None

    current_power.photovoltaic_power = 150
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(PV_ENTITY_ID)
    assert state is not None
    assert state.state == "150"

    current_power.photovoltaic_power = 0
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(PV_ENTITY_ID)
    assert state is not None
    assert state.state == "0"
