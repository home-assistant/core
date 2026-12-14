"""Tests for the eGauge sensor platform."""

from datetime import timedelta
from unittest.mock import MagicMock

from egauge_async.exceptions import EgaugeParsingException
from freezegun.api import FrozenDateTimeFactory
from httpx2 import ConnectError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.egauge.const import CONF_INVERT_REGISTERS, DOMAIN
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorStateClass,
)
from homeassistant.const import ATTR_RESTORED, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

pytestmark = pytest.mark.usefixtures("init_integration")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    # Verify main device created with hostname
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "ABC123456"), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry == snapshot


async def test_inverted_register_reports_the_opposite_sign(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_egauge_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an inverted register's power flips and a separate sensor counts energy.

    The original energy sensor stays in the registry but is not provided, so
    its statistics are left as they were.
    """
    # A consuming circuit: the meter reports its power as negative, and the
    # counter integrating that measurement runs negative with it.
    counters = {
        "Grid": -450000000.0,  # -125 kWh in Ws
        "Solar": 315000000.0,  # 87.5 kWh in Ws
        "Temp": 0.0,
        "L1": 12345678.0,
        "S1": 12345.0,
    }
    mock_egauge_client.get_current_measurements.return_value = {
        "Grid": -1500.0,
        "Solar": -2500.0,
        "Temp": 45.0,
        "L1": 123.4,
        "S1": 1.2,
    }
    mock_egauge_client.get_current_counters.return_value = counters
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    def entity_id_for(register: str, key: str) -> str:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"ABC123456_{register}_{key}"
        )
        assert entity_id
        return entity_id

    def state_for(register: str, key: str) -> State:
        state = hass.states.get(entity_id_for(register, key))
        assert state
        return state

    # The meter's own reading, before the option is set.
    assert state_for("Grid", "power").state == "-1500.0"
    assert state_for("Grid", "energy").state == "-125.0"

    enabled = dt_util.utcnow()
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_INVERT_REGISTERS: ["Grid"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert state_for("Grid", "power").state == "1500.0"
    # The original energy sensor keeps its registry entry but is not provided.
    original = state_for("Grid", "energy")
    assert original.state == STATE_UNAVAILABLE
    assert original.attributes[ATTR_RESTORED]
    # The inverted energy counts from when inversion was enabled, as a total
    # whose cycle starts then.
    assert entity_id_for("Grid", "energy_inverted") == (
        "sensor.egauge_home_grid_inverted_energy"
    )
    energy = state_for("Grid", "energy_inverted")
    assert energy.state == "0.0"
    assert (
        energy.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert (
        energy.attributes[SensorEntityStateAttribute.LAST_RESET] == enabled.isoformat()
    )

    mock_egauge_client.get_current_counters.return_value = {
        **counters,
        "Grid": -453600000.0,  # 1 kWh more consumed
    }
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert state_for("Grid", "energy_inverted").state == "1.0"

    # A reload keeps counting from the stored baseline, in the same cycle.
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    energy = state_for("Grid", "energy_inverted")
    assert energy.state == "1.0"
    assert (
        energy.attributes[SensorEntityStateAttribute.LAST_RESET] == enabled.isoformat()
    )

    # The register beside it, and a register of another type, are untouched.
    solar = state_for("Solar", "energy")
    assert solar.state == "87.5"
    assert (
        solar.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL_INCREASING
    )
    assert SensorEntityStateAttribute.LAST_RESET not in solar.attributes
    assert state_for("Solar", "power").state == "-2500.0"
    assert state_for("L1", "voltage").state == "123.4"
    assert state_for("S1", "current").state == "1.2"


async def test_only_invertible_sensors_flip_sign(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a selected register flips only sensors whose description is invertible."""
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_INVERT_REGISTERS: ["Solar"]}
    )
    await hass.async_block_till_done()
    # Voltage and current registers cannot be picked; store them as if they had been.
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_INVERT_REGISTERS: ["Solar", "L1", "S1"],
        },
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.egauge_home_solar_power").state == "2500.0"
    # Voltage and current are not invertible, so selecting them changes nothing.
    assert hass.states.get("sensor.egauge_home_l1_voltage").state == "123.4"
    assert hass.states.get("sensor.egauge_home_s1_current").state == "1.2"


@pytest.mark.parametrize(
    "exception", [EgaugeParsingException, ConnectError("Connection failed")]
)
@pytest.mark.freeze_time("2025-01-15T10:00:00+00:00")
async def test_sensor_error(
    hass: HomeAssistant,
    mock_egauge_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    exception: Exception,
) -> None:
    """Test errors that occur after setup are handled."""

    # Trigger exception on next update
    mock_egauge_client.get_current_measurements.side_effect = exception

    # Trigger update
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Test Grid power sensor
    state = hass.states.get("sensor.egauge_home_grid_power")
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Test Grid energy sensor
    state = hass.states.get("sensor.egauge_home_grid_energy")
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Clear exception
    mock_egauge_client.get_current_measurements.side_effect = None

    # Trigger update
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Test Grid power sensor is available
    state = hass.states.get("sensor.egauge_home_grid_power")
    assert state
    assert state.state == "1500.0"

    # Test Grid energy sensor is available
    state = hass.states.get("sensor.egauge_home_grid_energy")
    assert state
    assert state.state == "125.0"


@pytest.mark.freeze_time("2025-01-15T10:00:00+00:00")
async def test_register_removed(
    hass: HomeAssistant,
    mock_egauge_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test case where a register is removed on the eGauge device."""

    # Remove "Grid" register
    original_measurements = await mock_egauge_client.get_current_measurements()
    original_counters = await mock_egauge_client.get_current_counters()
    new_measurements = {k: v for k, v in original_measurements.items() if k != "Grid"}
    new_counters = {k: v for k, v in original_counters.items() if k != "Grid"}
    mock_egauge_client.get_current_measurements.return_value = new_measurements
    mock_egauge_client.get_current_counters.return_value = new_counters

    # Trigger update
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Test Grid power sensor
    state = hass.states.get("sensor.egauge_home_grid_power")
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Test Grid energy sensor
    state = hass.states.get("sensor.egauge_home_grid_energy")
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Test that other sensors still work
    state = hass.states.get("sensor.egauge_home_solar_power")
    assert state
    assert state.state == "-2500.0"

    state = hass.states.get("sensor.egauge_home_solar_energy")
    assert state
    assert state.state == "87.5"

    # Restore "Grid" register
    mock_egauge_client.get_current_measurements.return_value = original_measurements
    mock_egauge_client.get_current_counters.return_value = original_counters

    # Trigger update
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Test Grid power sensor is available
    state = hass.states.get("sensor.egauge_home_grid_power")
    assert state
    assert state.state == "1500.0"

    # Test Grid energy sensor is available
    state = hass.states.get("sensor.egauge_home_grid_energy")
    assert state
    assert state.state == "125.0"
