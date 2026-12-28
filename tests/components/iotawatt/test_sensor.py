"""Test setting up sensors."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from iotawattpy.sensor import Sensor
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfEnergy,
    UnitOfReactivePower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import INPUT_SENSOR, OUTPUT_SENSOR, VAR_OUTPUT_SENSOR


async def test_sensor_type_input(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
) -> None:
    """Test input sensors work."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 0

    # Discover this sensor during a regular update.
    mock_iotawatt.getSensors.return_value["sensors"]["my_sensor_key"] = INPUT_SENSOR
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    mock_iotawatt.getSensors.return_value["sensors"].pop("my_sensor_key")
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_device_my_sensor") is None


async def test_sensor_type_output(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
) -> None:
    """Tests the sensor type of Output."""
    mock_iotawatt.getSensors.return_value["sensors"]["my_watthour_sensor_key"] = (
        OUTPUT_SENSOR
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids()) == 1

    state = hass.states.get("sensor.my_watthour_sensor")
    assert state is not None
    assert state.state == "243"
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "My WattHour Sensor"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfEnergy.WATT_HOUR
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENERGY
    )
    assert state.attributes["type"] == "Output"

    mock_iotawatt.getSensors.return_value["sensors"].pop("my_watthour_sensor_key")
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.my_watthour_sensor") is None


def _period_total_sensor(value: float, begin: str) -> Sensor:
    """Return an energy sensor integrated since the start of the period."""
    return Sensor(
        channel="N/A",
        base_name="My WattHour Sensor",
        suffix=None,
        io_type="Output",
        unit="WattHours",
        value=value,
        begin=begin,
        mac_addr="mock-mac",
        fromStart=True,
    )


async def test_last_reset_set_on_first_state(
    hass: HomeAssistant, mock_iotawatt: MagicMock, entry: MockConfigEntry
) -> None:
    """Test the first state written at startup already has last_reset."""
    mock_iotawatt.getSensors.return_value["sensors"]["my_watthour_sensor_key"] = (
        _period_total_sensor(243, "2026-11-14T00:00:00")
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.my_watthour_sensor")
    assert state is not None
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET] == "2026-11-14T00:00:00"
    )


async def test_last_reset_follows_new_period(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
) -> None:
    """Test last_reset moves to the start of a new period on update."""
    sensor = _period_total_sensor(243, "2026-11-14T00:00:00")
    mock_iotawatt.getSensors.return_value["sensors"]["my_watthour_sensor_key"] = sensor
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    sensor.setValue(5)
    sensor.setBegin("2026-11-15T00:00:00")
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.my_watthour_sensor")
    assert state is not None
    assert state.state == "5"
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET] == "2026-11-15T00:00:00"
    )


async def test_output_sensor_not_attached_to_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
) -> None:
    """Test only sensors with a unique ID are attached to the device."""
    mock_iotawatt.getSensors.return_value["sensors"] = {
        "my_sensor_key": INPUT_SENSOR,
        "my_watthour_sensor_key": OUTPUT_SENSOR,
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, "mock-mac"), entry.entry_id
    )
    assert device is not None

    input_entry = entity_registry.async_get("sensor.test_device_my_sensor")
    assert input_entry is not None
    assert input_entry.device_id == device.id

    # Outputs have no unique ID, hence no registry entry to attach a device to.
    assert hass.states.get("sensor.my_watthour_sensor") is not None
    assert entity_registry.async_get("sensor.my_watthour_sensor") is None

    assert "attempts to attach a device to an entity" not in caplog.text


async def test_sensor_type_output_reactive_power(
    hass: HomeAssistant, mock_iotawatt: MagicMock, entry: MockConfigEntry
) -> None:
    """Test reactive power output sensors work."""
    mock_iotawatt.getSensors.return_value["sensors"]["my_var_sensor_key"] = (
        VAR_OUTPUT_SENSOR
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.my_var_sensor")
    assert state is not None
    assert state.state == "500"
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.MEASUREMENT
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfReactivePower.VOLT_AMPERE_REACTIVE
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.REACTIVE_POWER
    )


@pytest.mark.parametrize(
    ("value", "expected_state"),
    [
        pytest.param(0.5, "50.0", id="value"),
        pytest.param(None, STATE_UNKNOWN, id="no_value"),
    ],
)
async def test_sensor_power_factor(
    hass: HomeAssistant,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
    value: float | None,
    expected_state: str,
) -> None:
    """Test power factor is reported as a percentage, or unknown without a value."""
    mock_iotawatt.getSensors.return_value["sensors"]["my_pf_sensor_key"] = Sensor(
        channel="N/A",
        base_name="My PF Sensor",
        suffix=None,
        io_type="Output",
        unit="PF",
        value=value,
        begin="",
        mac_addr="mock-mac",
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.my_pf_sensor")
    assert state is not None
    assert state.state == expected_state


async def test_sensor_recreated_after_temporary_removal(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_iotawatt: MagicMock,
    entry: MockConfigEntry,
) -> None:
    """Test a removed sensor is recreated if it reappears in later updates."""
    mock_iotawatt.getSensors.return_value["sensors"]["my_sensor_key"] = INPUT_SENSOR
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_device_my_sensor") is not None

    mock_iotawatt.getSensors.return_value["sensors"].pop("my_sensor_key")
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_device_my_sensor") is None

    mock_iotawatt.getSensors.return_value["sensors"]["my_sensor_key"] = INPUT_SENSOR
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_device_my_sensor") is not None
