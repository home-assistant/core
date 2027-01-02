"""Test the Energy sensors."""

from collections.abc import Callable, Coroutine
import copy
from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.energy import DOMAIN, async_get_manager, data
from homeassistant.components.energy.data import HEAT_SOURCE_SCHEMA
from homeassistant.components.energy.resources import POWER_UNITS
from homeassistant.components.energy.sensor import (
    EnergyCostSensor,
    EnergyRateSensor,
    SensorManager,
    SourceAdapter,
)
from homeassistant.components.recorder.core import Recorder
from homeassistant.components.recorder.util import session_scope
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorStateClass,
)
from homeassistant.components.sensor.recorder import compile_statistics  # pylint: disable=home-assistant-component-root-import
from homeassistant.const import (
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfVolume,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    restore_state,
)
from homeassistant.helpers.json import json_bytes
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.json import json_loads
from homeassistant.util.unit_conversion import _WH_TO_CAL, _WH_TO_J
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

TEST_TIME_ADVANCE_INTERVAL = timedelta(milliseconds=10)


@pytest.fixture
async def setup_integration(
    recorder_mock: Recorder,
) -> Callable[[HomeAssistant], Coroutine[Any, Any, None]]:
    """Set up the integration."""

    async def setup_integration(hass: HomeAssistant) -> None:
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    return setup_integration


@pytest.fixture(autouse=True)
def frozen_time(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """Freeze clock for tests."""
    freezer.move_to("2022-04-19 07:53:05")
    return freezer


def get_statistics_for_entity(statistics_results, entity_id):
    """Get statistics for a certain entity, or None if there is none."""
    for statistics_result in statistics_results:
        if statistics_result["meta"]["statistic_id"] == entity_id:
            return statistics_result
    return None


async def test_cost_sensor_no_states(
    setup_integration, hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test sensors are created."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "foo",
            "stat_cost": None,
            "entity_energy_price": "bar",
            "number_energy_price": None,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    await setup_integration(hass)
    # pylint: disable-next=fixme
    # TODO: No states, should the cost entity refuse to setup?


async def test_cost_sensor_attributes(
    setup_integration,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Test sensor attributes."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 1,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    await setup_integration(hass)

    cost_sensor_entity_id = "sensor.energy_consumption_cost"
    entry = entity_registry.async_get(cost_sensor_entity_id)
    assert entry.entity_category is None
    assert entry.disabled_by is None
    assert entry.hidden_by == er.RegistryEntryHider.INTEGRATION


async def test_cost_sensor_names(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test cost sensors are named after their energy sensor."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.grid_import",
            "stat_energy_to": "sensor.grid_export",
            "stat_cost": None,
            "stat_compensation": None,
            "entity_energy_price": None,
            "number_energy_price": 0.3,
            "entity_energy_price_export": None,
            "number_energy_price_export": 0.1,
        }
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    hass.states.async_set(
        "sensor.grid_import", 100, {EntityStateAttribute.FRIENDLY_NAME: "Meter import"}
    )
    await setup_integration(hass)

    assert (
        hass.states.get("sensor.grid_import_cost").attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "Meter import cost"
    )
    # The export sensor has no state yet, so its entity ID names it
    assert (
        hass.states.get("sensor.grid_export_compensation").attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "Grid export compensation"
    )


@pytest.mark.parametrize(
    ("initial_energy", "initial_cost"), [(0, "0.0"), (None, "unknown")]
)
@pytest.mark.parametrize(
    ("price_entity", "fixed_price"), [("sensor.energy_price", None), (None, 1)]
)
@pytest.mark.parametrize(
    (
        "usage_sensor_entity_id",
        "cost_sensor_entity_id",
        "flow_type",
        "energy_source_data",
        "price_update_key",
    ),
    [
        (
            "sensor.energy_consumption",
            "sensor.energy_consumption_cost",
            "flow_from",
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.energy_consumption",
            },
            "number_energy_price",
        ),
        (
            "sensor.energy_production",
            "sensor.energy_production_compensation",
            "flow_to",
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_to": "sensor.energy_production",
            },
            "number_energy_price_export",
        ),
    ],
)
async def test_cost_sensor_price_entity_total_increasing(
    frozen_time,
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    initial_energy,
    initial_cost,
    price_entity,
    fixed_price,
    usage_sensor_entity_id,
    cost_sensor_entity_id,
    flow_type,
    energy_source_data: dict[str, Any],
    price_update_key: str,
) -> None:
    """Test energy cost price from total_increasing type sensor entity."""

    def _compile_statistics(_):
        with session_scope(hass=hass) as session:
            return compile_statistics(
                hass, session, now, now + timedelta(seconds=1), {}
            ).platform_stats

    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }

    energy_data = data.EnergyManager.default_preferences()
    # Build energy source from test parameter data, adding price fields
    energy_source = copy.deepcopy(energy_source_data)
    if flow_type == "flow_from":
        energy_source["entity_energy_price"] = price_entity
        energy_source["number_energy_price"] = fixed_price
    else:
        energy_source["entity_energy_price_export"] = price_entity
        energy_source["number_energy_price_export"] = fixed_price
    energy_data["sources"].append(energy_source)

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    now = dt_util.utcnow()
    last_reset_cost_sensor = now.isoformat()

    # Optionally initialize dependent entities
    if initial_energy is not None:
        hass.states.async_set(
            usage_sensor_entity_id,
            initial_energy,
            energy_attributes,
        )
    hass.states.async_set("sensor.energy_price", "1")

    await setup_integration(hass)

    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == initial_cost
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.MONETARY
    )
    if initial_cost != "unknown":
        assert (
            state.attributes[SensorEntityStateAttribute.LAST_RESET]
            == last_reset_cost_sensor
        )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "EUR"

    # Optional late setup of dependent entities
    if initial_energy is None:
        hass.states.async_set(
            usage_sensor_entity_id,
            "0",
            energy_attributes,
        )
        await hass.async_block_till_done()

    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "0.0"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.MONETARY
    )
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "EUR"

    entry = entity_registry.async_get(cost_sensor_entity_id)
    assert entry
    postfix = "cost" if flow_type == "flow_from" else "compensation"
    assert entry.unique_id == f"{usage_sensor_entity_id}_grid_{postfix}"
    assert entry.hidden_by is er.RegistryEntryHider.INTEGRATION

    # Energy use bumped to 10 kWh
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "10",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "10.0"  # 0 EUR + (10-0) kWh * 1 EUR/kWh = 10 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Nothing happens when price changes
    if price_entity is not None:
        hass.states.async_set(price_entity, "2")
        await hass.async_block_till_done()
    else:
        energy_data = copy.deepcopy(energy_data)
        energy_data["sources"][0][price_update_key] = 2
        client = await hass_ws_client(hass)
        await client.send_json({"id": 5, "type": "energy/save_prefs", **energy_data})
        msg = await client.receive_json()
        assert msg["success"]
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "10.0"  # 10 EUR + (10-10) kWh * 2 EUR/kWh = 10 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Additional consumption is using the new price
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "14.5",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "19.0"  # 10 EUR + (14.5-10) kWh * 2 EUR/kWh = 19 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Check generated statistics
    await async_wait_recording_done(hass)
    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, cost_sensor_entity_id)
    assert statistics["stat"]["sum"] == 19.0

    # Energy sensor has a small dip, no reset should be detected
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "14",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "18.0"  # 19 EUR + (14-14.5) kWh * 2 EUR/kWh = 18 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Energy sensor is reset, with initial state at 4kWh, 0 kWh is used as zero-point
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "4",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "8.0"  # 0 EUR + (4-0) kWh * 2 EUR/kWh = 8 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        != last_reset_cost_sensor
    )
    last_reset_cost_sensor = state.attributes[SensorEntityStateAttribute.LAST_RESET]

    # Energy use bumped to 10 kWh
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "10",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "20.0"  # 8 EUR + (10-4) kWh * 2 EUR/kWh = 20 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Check generated statistics
    await async_wait_recording_done(hass)
    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, cost_sensor_entity_id)
    assert statistics["stat"]["sum"] == 38.0


@pytest.mark.parametrize(
    ("initial_energy", "initial_cost"), [(0, "0.0"), (None, "unknown")]
)
@pytest.mark.parametrize(
    ("price_entity", "fixed_price"), [("sensor.energy_price", None), (None, 1)]
)
@pytest.mark.parametrize(
    (
        "usage_sensor_entity_id",
        "cost_sensor_entity_id",
        "flow_type",
        "energy_source_data",
        "price_update_key",
    ),
    [
        (
            "sensor.energy_consumption",
            "sensor.energy_consumption_cost",
            "flow_from",
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.energy_consumption",
            },
            "number_energy_price",
        ),
        (
            "sensor.energy_production",
            "sensor.energy_production_compensation",
            "flow_to",
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_to": "sensor.energy_production",
            },
            "number_energy_price_export",
        ),
    ],
)
@pytest.mark.parametrize("energy_state_class", ["total", "measurement"])
async def test_cost_sensor_price_entity_total(
    frozen_time,
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    initial_energy,
    initial_cost,
    price_entity,
    fixed_price,
    usage_sensor_entity_id,
    cost_sensor_entity_id,
    flow_type,
    energy_source_data: dict[str, Any],
    price_update_key: str,
    energy_state_class,
) -> None:
    """Test energy cost price from total type sensor entity."""

    def _compile_statistics(_):
        with session_scope(hass=hass) as session:
            return compile_statistics(
                hass, session, now, now + timedelta(seconds=0.17), {}
            ).platform_stats

    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: energy_state_class,
    }

    energy_data = data.EnergyManager.default_preferences()
    # Build energy source from test parameter data, adding price fields
    energy_source = copy.deepcopy(energy_source_data)
    if flow_type == "flow_from":
        energy_source["entity_energy_price"] = price_entity
        energy_source["number_energy_price"] = fixed_price
    else:
        energy_source["entity_energy_price_export"] = price_entity
        energy_source["number_energy_price_export"] = fixed_price
    energy_data["sources"].append(energy_source)

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    now = dt_util.utcnow()
    last_reset = dt_util.utc_from_timestamp(0).isoformat()
    last_reset_cost_sensor = now.isoformat()

    # Optionally initialize dependent entities
    if initial_energy is not None:
        hass.states.async_set(
            usage_sensor_entity_id,
            initial_energy,
            {**energy_attributes, "last_reset": last_reset},
        )
    hass.states.async_set("sensor.energy_price", "1")

    await setup_integration(hass)

    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == initial_cost
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.MONETARY
    )
    if initial_cost != "unknown":
        assert (
            state.attributes[SensorEntityStateAttribute.LAST_RESET]
            == last_reset_cost_sensor
        )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "EUR"

    # Optional late setup of dependent entities
    if initial_energy is None:
        hass.states.async_set(
            usage_sensor_entity_id,
            "0",
            {**energy_attributes, "last_reset": last_reset},
        )
        await hass.async_block_till_done()

    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "0.0"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.MONETARY
    )
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "EUR"

    entry = entity_registry.async_get(cost_sensor_entity_id)
    assert entry
    postfix = "cost" if flow_type == "flow_from" else "compensation"
    assert entry.unique_id == f"{usage_sensor_entity_id}_grid_{postfix}"
    assert entry.hidden_by is er.RegistryEntryHider.INTEGRATION

    # Energy use bumped to 10 kWh
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "10",
        {**energy_attributes, "last_reset": last_reset},
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "10.0"  # 0 EUR + (10-0) kWh * 1 EUR/kWh = 10 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Nothing happens when price changes
    if price_entity is not None:
        hass.states.async_set(price_entity, "2")
        await hass.async_block_till_done()
    else:
        energy_data = copy.deepcopy(energy_data)
        energy_data["sources"][0][price_update_key] = 2
        client = await hass_ws_client(hass)
        await client.send_json({"id": 5, "type": "energy/save_prefs", **energy_data})
        msg = await client.receive_json()
        assert msg["success"]
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "10.0"  # 10 EUR + (10-10) kWh * 2 EUR/kWh = 10 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Additional consumption is using the new price
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "14.5",
        {**energy_attributes, "last_reset": last_reset},
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "19.0"  # 10 EUR + (14.5-10) kWh * 2 EUR/kWh = 19 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Check generated statistics
    await async_wait_recording_done(hass)
    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, cost_sensor_entity_id)
    assert statistics["stat"]["sum"] == 19.0

    # Energy sensor has a small dip
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "14",
        {**energy_attributes, "last_reset": last_reset},
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "18.0"  # 19 EUR + (14-14.5) kWh * 2 EUR/kWh = 18 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Energy sensor is reset, with initial state at 4kWh, 0 kWh is used as zero-point
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    last_reset = dt_util.utcnow()
    hass.states.async_set(
        usage_sensor_entity_id,
        "4",
        {**energy_attributes, "last_reset": last_reset},
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "8.0"  # 0 EUR + (4-0) kWh * 2 EUR/kWh = 8 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        != last_reset_cost_sensor
    )
    last_reset_cost_sensor = state.attributes[SensorEntityStateAttribute.LAST_RESET]

    # Energy use bumped to 10 kWh
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "10",
        {**energy_attributes, "last_reset": last_reset},
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "20.0"  # 8 EUR + (10-4) kWh * 2 EUR/kWh = 20 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Check generated statistics
    await async_wait_recording_done(hass)
    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, cost_sensor_entity_id)
    assert statistics["stat"]["sum"] == 38.0


@pytest.mark.parametrize(
    ("initial_energy", "initial_cost"), [(0, "0.0"), (None, "unknown")]
)
@pytest.mark.parametrize(
    ("price_entity", "fixed_price"), [("sensor.energy_price", None), (None, 1)]
)
@pytest.mark.parametrize(
    (
        "usage_sensor_entity_id",
        "cost_sensor_entity_id",
        "flow_type",
        "energy_source_data",
        "price_update_key",
    ),
    [
        (
            "sensor.energy_consumption",
            "sensor.energy_consumption_cost",
            "flow_from",
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.energy_consumption",
            },
            "number_energy_price",
        ),
        (
            "sensor.energy_production",
            "sensor.energy_production_compensation",
            "flow_to",
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_to": "sensor.energy_production",
            },
            "number_energy_price_export",
        ),
    ],
)
@pytest.mark.parametrize("energy_state_class", ["total"])
async def test_cost_sensor_price_entity_total_no_reset(
    frozen_time,
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    initial_energy,
    initial_cost,
    price_entity,
    fixed_price,
    usage_sensor_entity_id,
    cost_sensor_entity_id,
    flow_type,
    energy_source_data: dict[str, Any],
    price_update_key: str,
    energy_state_class,
) -> None:
    """Test energy cost price from total type sensor entity with no last_reset."""

    def _compile_statistics(_):
        with session_scope(hass=hass) as session:
            return compile_statistics(
                hass, session, now, now + timedelta(seconds=1), {}
            ).platform_stats

    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: energy_state_class,
    }

    energy_data = data.EnergyManager.default_preferences()
    # Build energy source from test parameter data, adding price fields
    energy_source = copy.deepcopy(energy_source_data)
    if flow_type == "flow_from":
        energy_source["entity_energy_price"] = price_entity
        energy_source["number_energy_price"] = fixed_price
    else:
        energy_source["entity_energy_price_export"] = price_entity
        energy_source["number_energy_price_export"] = fixed_price
    energy_data["sources"].append(energy_source)

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    now = dt_util.utcnow()
    last_reset_cost_sensor = now.isoformat()

    # Optionally initialize dependent entities
    if initial_energy is not None:
        hass.states.async_set(
            usage_sensor_entity_id,
            initial_energy,
            energy_attributes,
        )
    hass.states.async_set("sensor.energy_price", "1")

    await setup_integration(hass)

    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == initial_cost
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.MONETARY
    )
    if initial_cost != "unknown":
        assert (
            state.attributes[SensorEntityStateAttribute.LAST_RESET]
            == last_reset_cost_sensor
        )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "EUR"

    # Optional late setup of dependent entities
    if initial_energy is None:
        hass.states.async_set(
            usage_sensor_entity_id,
            "0",
            energy_attributes,
        )
        await hass.async_block_till_done()

    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "0.0"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.MONETARY
    )
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.TOTAL
    )
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "EUR"

    entry = entity_registry.async_get(cost_sensor_entity_id)
    assert entry
    postfix = "cost" if flow_type == "flow_from" else "compensation"
    assert entry.unique_id == f"{usage_sensor_entity_id}_grid_{postfix}"
    assert entry.hidden_by is er.RegistryEntryHider.INTEGRATION

    # Energy use bumped to 10 kWh
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "10",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "10.0"  # 0 EUR + (10-0) kWh * 1 EUR/kWh = 10 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Nothing happens when price changes
    if price_entity is not None:
        hass.states.async_set(price_entity, "2")
        await hass.async_block_till_done()
    else:
        energy_data = copy.deepcopy(energy_data)
        energy_data["sources"][0][price_update_key] = 2
        client = await hass_ws_client(hass)
        await client.send_json({"id": 5, "type": "energy/save_prefs", **energy_data})
        msg = await client.receive_json()
        assert msg["success"]
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "10.0"  # 10 EUR + (10-10) kWh * 2 EUR/kWh = 10 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Additional consumption is using the new price
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "14.5",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "19.0"  # 10 EUR + (14.5-10) kWh * 2 EUR/kWh = 19 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Check generated statistics
    await async_wait_recording_done(hass)
    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, cost_sensor_entity_id)
    assert statistics["stat"]["sum"] == 19.0

    # Energy sensor has a small dip
    frozen_time.tick(TEST_TIME_ADVANCE_INTERVAL)
    hass.states.async_set(
        usage_sensor_entity_id,
        "14",
        energy_attributes,
    )
    await hass.async_block_till_done()
    state = hass.states.get(cost_sensor_entity_id)
    assert state.state == "18.0"  # 19 EUR + (14-14.5) kWh * 2 EUR/kWh = 18 EUR
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == last_reset_cost_sensor
    )

    # Check generated statistics
    await async_wait_recording_done(hass)
    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, cost_sensor_entity_id)
    assert statistics["stat"]["sum"] == 18.0


@pytest.mark.parametrize(
    ("energy_unit", "factor"),
    [
        (UnitOfEnergy.MILLIWATT_HOUR, 1e6),
        (UnitOfEnergy.WATT_HOUR, 1000),
        (UnitOfEnergy.KILO_WATT_HOUR, 1),
        (UnitOfEnergy.MEGA_WATT_HOUR, 0.001),
        (UnitOfEnergy.GIGA_JOULE, _WH_TO_J / 1e6),
        (UnitOfEnergy.CALORIE, _WH_TO_CAL * 1e3),
    ],
)
async def test_cost_sensor_handle_energy_units(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    energy_unit,
    factor,
) -> None:
    """Test energy cost price from sensor entity."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: energy_unit,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Initial state: 10kWh
    hass.states.async_set(
        "sensor.energy_consumption",
        10 * factor,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Energy use bumped by 10 kWh
    hass.states.async_set(
        "sensor.energy_consumption",
        20 * factor,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "5.0"


@pytest.mark.parametrize(
    ("price_unit", "factor"),
    [
        (f"EUR/{UnitOfEnergy.MILLIWATT_HOUR}", 1e-6),
        (f"EUR/{UnitOfEnergy.WATT_HOUR}", 0.001),
        (f"EUR/{UnitOfEnergy.KILO_WATT_HOUR}", 1),
        (f"EUR/{UnitOfEnergy.MEGA_WATT_HOUR}", 1000),
        (f"EUR/{UnitOfEnergy.GIGA_JOULE}", 1000 / 3.6),
    ],
)
async def test_cost_sensor_handle_price_units(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    price_unit,
    factor,
) -> None:
    """Test energy cost price from sensor entity."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    price_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: price_unit,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": "sensor.energy_price",
            "number_energy_price": None,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Initial state: 10kWh
    hass.states.async_set("sensor.energy_price", "2", price_attributes)
    hass.states.async_set(
        "sensor.energy_consumption",
        10 * factor,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Energy use bumped by 10 kWh
    hass.states.async_set(
        "sensor.energy_consumption",
        20 * factor,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "20.0"


async def test_cost_sensor_handle_late_price_sensor(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test energy cost where the price sensor is not immediately available."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    price_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: f"EUR/{UnitOfEnergy.KILO_WATT_HOUR}",
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": "sensor.energy_price",
            "number_energy_price": None,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Initial state: 10kWh, price sensor not yet available
    hass.states.async_set("sensor.energy_price", "unknown", price_attributes)
    hass.states.async_set(
        "sensor.energy_consumption",
        10,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Energy use bumped by 10 kWh, price sensor still not yet available
    hass.states.async_set(
        "sensor.energy_consumption",
        20,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Energy use bumped by 10 kWh, price sensor now available
    hass.states.async_set("sensor.energy_price", "1", price_attributes)
    hass.states.async_set(
        "sensor.energy_consumption",
        30,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "20.0"

    # Energy use bumped by 10 kWh, price sensor available
    hass.states.async_set(
        "sensor.energy_consumption",
        40,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "30.0"

    # Energy use bumped by 10 kWh, price sensor no longer available
    hass.states.async_set("sensor.energy_price", "unknown", price_attributes)
    hass.states.async_set(
        "sensor.energy_consumption",
        50,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "30.0"

    # Energy use bumped by 10 kWh, price sensor again available
    hass.states.async_set("sensor.energy_price", "2", price_attributes)
    hass.states.async_set(
        "sensor.energy_consumption",
        60,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "70.0"


@pytest.mark.parametrize(
    "unit",
    [UnitOfVolume.CUBIC_FEET, UnitOfVolume.CUBIC_METERS, UnitOfVolume.LITERS],
)
async def test_cost_sensor_handle_gas(
    setup_integration, hass: HomeAssistant, hass_storage: dict[str, Any], unit
) -> None:
    """Test gas cost price from sensor entity."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: unit,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "gas",
            "type": "meter",
            "stat_energy_from": "sensor.gas_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.gas_consumption",
        100,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "0.0"

    # gas use bumped to 10 kWh
    hass.states.async_set(
        "sensor.gas_consumption",
        200,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "50.0"


async def test_cost_sensor_handle_gas_kwh(
    setup_integration, hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test gas cost price from sensor entity."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "gas",
            "type": "meter",
            "stat_energy_from": "sensor.gas_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.gas_consumption",
        100,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "0.0"

    # gas use bumped to 10 kWh
    hass.states.async_set(
        "sensor.gas_consumption",
        200,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "50.0"


@pytest.mark.parametrize(
    ("energy_unit", "factor", "number_energy_price", "entity_energy_price"),
    [
        pytest.param(
            UnitOfEnergy.KILO_WATT_HOUR,
            1,
            0.5,
            None,
            id="kwh_fixed_price",
        ),
        pytest.param(
            UnitOfEnergy.GIGA_JOULE,
            _WH_TO_J / 1e6,
            None,
            "sensor.heat_price",
            id="gj_eur_per_kwh",
        ),
        pytest.param(
            UnitOfEnergy.MEGA_WATT_HOUR,
            0.001,
            None,
            "sensor.heat_price",
            id="mwh_eur_per_kwh",
        ),
    ],
)
async def test_cost_sensor_handle_heat(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    energy_unit: str,
    factor: float,
    number_energy_price: float | None,
    entity_energy_price: str | None,
) -> None:
    """Test heat cost with fixed or entity price across energy units."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: energy_unit,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    heat_source: dict[str, Any] = {
        "resource": "heat",
        "type": "meter",
        "stat_energy_from": "sensor.heat_consumption",
        "number_energy_price": number_energy_price,
    }
    if entity_energy_price is not None:
        heat_source["entity_energy_price"] = entity_energy_price
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(HEAT_SOURCE_SCHEMA(heat_source))

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    if entity_energy_price is not None:
        hass.states.async_set(
            entity_energy_price,
            "0.5",
            {
                EntityStateAttribute.UNIT_OF_MEASUREMENT: f"EUR/{UnitOfEnergy.KILO_WATT_HOUR}",
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
            },
        )

    hass.states.async_set(
        "sensor.heat_consumption",
        100 * factor,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.heat_consumption_cost")
    assert state.state == "0.0"

    hass.states.async_set(
        "sensor.heat_consumption",
        200 * factor,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.heat_consumption_cost")
    assert state.state == "50.0"


@pytest.mark.parametrize(
    ("usage_unit", "price_unit"),
    [
        pytest.param(
            UnitOfVolume.CUBIC_METERS,
            UnitOfEnergy.KILO_WATT_HOUR,
            id="volume_usage_energy_price",
        ),
        pytest.param(
            UnitOfEnergy.KILO_WATT_HOUR,
            UnitOfVolume.CUBIC_METERS,
            id="energy_usage_volume_price",
        ),
    ],
)
async def test_cost_sensor_gas_price_unit_mismatch(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    usage_unit: str,
    price_unit: str,
) -> None:
    """Test a gas price unit that cannot be converted to the usage unit."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: usage_unit,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "gas",
            "type": "meter",
            "stat_energy_from": "sensor.gas_consumption",
            "stat_cost": None,
            "entity_energy_price": "sensor.gas_price",
            "number_energy_price": None,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.gas_price",
        "0.5",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: f"EUR/{price_unit}"},
    )
    hass.states.async_set("sensor.gas_consumption", 100, energy_attributes)

    await setup_integration(hass)

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "0.0"

    hass.states.async_set("sensor.gas_consumption", 200, energy_attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "0.0"
    assert (
        f"Not updating cost of sensor.gas_consumption: unit {usage_unit} does not "
        f"match price unit per {price_unit} of sensor.gas_price" in caplog.text
    )
    assert "Error while dispatching event" not in caplog.text

    # Warned once only
    caplog.clear()
    hass.states.async_set("sensor.gas_consumption", 300, energy_attributes)
    await hass.async_block_till_done()

    assert "Not updating cost" not in caplog.text
    assert "Error while dispatching event" not in caplog.text

    # Usage since the last update is priced once the units match
    hass.states.async_set(
        "sensor.gas_price",
        "0.5",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: f"EUR/{usage_unit}"},
    )
    hass.states.async_set("sensor.gas_consumption", 310, energy_attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state.state == "105.0"


@pytest.mark.parametrize(
    ("unit_system", "usage_unit", "growth"),
    [
        # 1 cubic foot = 7.47 gl, 100 ft3 growth @ 0.5/ft3:
        (US_CUSTOMARY_SYSTEM, UnitOfVolume.CUBIC_FEET, 374.025974025974),
        (US_CUSTOMARY_SYSTEM, UnitOfVolume.GALLONS, 50.0),
        # 128 fl. oz. = 1 gal, 100 fl. oz. growth @ 0.5/gal:
        (US_CUSTOMARY_SYSTEM, UnitOfVolume.FLUID_OUNCES, 0.390625),
        (METRIC_SYSTEM, UnitOfVolume.CUBIC_METERS, 50.0),
    ],
)
async def test_cost_sensor_handle_water(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    unit_system,
    usage_unit,
    growth,
) -> None:
    """Test water cost price from sensor entity."""
    hass.config.units = unit_system
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: usage_unit,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "water",
            "type": "meter",
            "stat_energy_from": "sensor.water_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.water_consumption",
        100,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.water_consumption_cost")
    assert state.state == "0.0"

    # water use bumped to 200 ft³/m³
    hass.states.async_set(
        "sensor.water_consumption",
        200,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.water_consumption_cost")
    assert float(state.state) == pytest.approx(growth)


@pytest.mark.parametrize("resource", ["gas", "water"])
async def test_cost_sensor_fixed_price_without_other_cost_keys(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    resource: str,
) -> None:
    """Test a fixed price works for a meter stored without the other cost keys."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfVolume.CUBIC_METERS,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": resource,
            "type": "meter",
            "stat_energy_from": "sensor.meter",
            "number_energy_price": 0.5,
        }
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    hass.states.async_set("sensor.meter", 100, energy_attributes)

    await setup_integration(hass)

    assert hass.states.get("sensor.meter_cost").state == "0.0"

    hass.states.async_set("sensor.meter", 200, energy_attributes)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.meter_cost").state == "50.0"


@pytest.mark.parametrize("state_class", [None])
async def test_cost_sensor_wrong_state_class(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    state_class,
) -> None:
    """Test energy sensor rejects sensor with wrong state_class."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: state_class,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.energy_consumption",
        10000,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == STATE_UNKNOWN
    assert (
        f"Found unexpected state_class {state_class} for sensor.energy_consumption"
        in caplog.text
    )

    # Energy use bumped to 10 kWh
    hass.states.async_set(
        "sensor.energy_consumption",
        20000,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize("state_class", [SensorStateClass.MEASUREMENT])
async def test_cost_sensor_state_class_measurement_no_reset(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    state_class,
) -> None:
    """Test energy sensor rejects state_class measurement with no last_reset."""
    energy_attributes = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
        SensorEntityCapabilityAttribute.STATE_CLASS: state_class,
    }
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.energy_consumption",
        10000,
        energy_attributes,
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == STATE_UNKNOWN

    # Energy use bumped to 10 kWh
    hass.states.async_set(
        "sensor.energy_consumption",
        20000,
        energy_attributes,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == STATE_UNKNOWN


async def test_inherit_source_unique_id(
    setup_integration,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Test sensor inherits unique ID from source."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "gas",
            "type": "meter",
            "stat_energy_from": "sensor.gas_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    source_entry = entity_registry.async_get_or_create(
        "sensor", "test", "123456", suggested_object_id="gas_consumption"
    )

    hass.states.async_set(
        "sensor.gas_consumption",
        100,
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfVolume.CUBIC_METERS,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.gas_consumption_cost")
    assert state
    assert state.state == "0.0"

    entry = entity_registry.async_get("sensor.gas_consumption_cost")
    assert entry
    assert entry.unique_id == f"{source_entry.id}_gas_cost"
    assert entry.hidden_by is er.RegistryEntryHider.INTEGRATION


async def test_cost_sensor_rename(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test energy/info reports the new cost sensor entity_id after a rename."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "gas",
            "type": "meter",
            "stat_energy_from": "sensor.gas_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    entity_registry.async_get_or_create(
        "sensor", "test", "123456", suggested_object_id="gas_consumption"
    )
    hass.states.async_set(
        "sensor.gas_consumption",
        100,
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfVolume.CUBIC_METERS,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await setup_integration(hass)

    entity_registry.async_update_entity(
        "sensor.gas_consumption_cost", new_entity_id="sensor.renamed_cost"
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "energy/info"})
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["cost_sensors"] == {
        "sensor.gas_consumption": "sensor.renamed_cost"
    }


FIXED_PRICE_GRID_SOURCE = {
    "resource": "electricity",
    "type": "meter",
    "stat_energy_from": "sensor.energy_consumption",
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": 2,
}
ENERGY_TOTAL_INCREASING_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
    SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
}
ENERGY_TOTAL_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
    SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
    SensorEntityStateAttribute.LAST_RESET: "2022-04-01T00:00:00+00:00",
}


def _fixed_price_grid_storage(hass_storage: dict[str, Any]) -> None:
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(FIXED_PRICE_GRID_SOURCE)
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }


@pytest.mark.parametrize(
    ("energy_attributes", "startup_energy", "startup_cost", "next_cost"),
    [
        pytest.param(
            ENERGY_TOTAL_INCREASING_ATTRIBUTES,
            "109",
            "18.0",  # 0 EUR + (109-100) kWh * 2 EUR/kWh
            "56.0",  # 18 EUR + (128-109) kWh * 2 EUR/kWh
            id="total_increasing",
        ),
        pytest.param(ENERGY_TOTAL_ATTRIBUTES, "109", "18.0", "56.0", id="total"),
        pytest.param(
            ENERGY_TOTAL_INCREASING_ATTRIBUTES,
            "4",
            "8.0",  # Meter was reset while stopped: 0 EUR + (4-0) kWh * 2 EUR/kWh
            "256.0",  # 8 EUR + (128-4) kWh * 2 EUR/kWh
            id="meter_reset_while_stopped",
        ),
        pytest.param(
            ENERGY_TOTAL_INCREASING_ATTRIBUTES,
            "-1",
            "0.0",  # Invalid reading, keep the restored reading
            "56.0",  # 0 EUR + (128-100) kWh * 2 EUR/kWh
            id="negative_reading",
        ),
    ],
)
async def test_cost_sensor_restore_state(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    energy_attributes: dict[str, Any],
    startup_energy: str,
    startup_cost: str,
    next_cost: str,
) -> None:
    """Test energy used while stopped is priced from the last priced reading."""
    _fixed_price_grid_storage(hass_storage)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.energy_consumption_cost", "10.0"),
                {
                    "native_value": 10.0,
                    "native_unit_of_measurement": "EUR",
                    "last_energy_sensor_state": {
                        "entity_id": "sensor.energy_consumption",
                        "state": "100",
                        "attributes": energy_attributes,
                    },
                },
            )
        ],
    )
    hass.states.async_set(
        "sensor.energy_consumption", startup_energy, energy_attributes
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == startup_cost
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == dt_util.utcnow().isoformat()
    )

    hass.states.async_set("sensor.energy_consumption", "128", energy_attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == next_cost
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == dt_util.utcnow().isoformat()
    )


@pytest.mark.parametrize(
    "extra_data",
    [
        pytest.param({}, id="empty"),
        pytest.param(
            {"native_value": 10.0, "native_unit_of_measurement": "EUR"},
            id="periodic_save",
        ),
        pytest.param(
            {
                "native_value": 10.0,
                "native_unit_of_measurement": "EUR",
                "last_energy_sensor_state": None,
            },
            id="no_energy_state",
        ),
        pytest.param(
            {
                "native_value": 10.0,
                "native_unit_of_measurement": "EUR",
                "last_energy_sensor_state": {"state": "100"},
            },
            id="invalid_energy_state",
        ),
    ],
)
async def test_cost_sensor_restore_invalid_data(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    extra_data: dict[str, Any],
) -> None:
    """Test the cost sensor starts from the first reading without a restored one."""
    _fixed_price_grid_storage(hass_storage)
    mock_restore_cache_with_extra_data(
        hass, [(State("sensor.energy_consumption_cost", "10.0"), extra_data)]
    )
    hass.states.async_set(
        "sensor.energy_consumption", "109", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == dt_util.utcnow().isoformat()
    )


@pytest.mark.parametrize(
    ("core_state", "stored_cost", "stored_energy_state"),
    [
        # Readings while stopping are priced on the next start
        pytest.param(CoreState.stopping, 20.0, "10", id="stopping"),
        pytest.param(CoreState.running, 30.0, None, id="periodic_save"),
    ],
)
async def test_cost_sensor_saves_restore_data(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    core_state: CoreState,
    stored_cost: float,
    stored_energy_state: str | None,
) -> None:
    """Test only the save made while stopping stores the last priced reading."""
    _fixed_price_grid_storage(hass_storage)
    hass.states.async_set(
        "sensor.energy_consumption", "0", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )
    await setup_integration(hass)
    hass.states.async_set(
        "sensor.energy_consumption", "10", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )
    await hass.async_block_till_done()

    hass.set_state(core_state)
    hass.states.async_set(
        "sensor.energy_consumption", "15", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )
    await hass.async_block_till_done()
    [stored_state] = restore_state.async_get(hass).async_get_stored_states()
    hass.set_state(CoreState.running)

    extra_data = json_loads(json_bytes(stored_state.extra_data.as_dict()))
    assert extra_data["native_value"] == stored_cost
    assert extra_data.get("last_energy_sensor_state", {}).get("state") == (
        stored_energy_state
    )


async def test_cost_sensor_readded_starts_over(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test energy used while costs were not tracked is not priced later."""
    _fixed_price_grid_storage(hass_storage)
    hass.states.async_set(
        "sensor.energy_consumption", "100", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )
    await setup_integration(hass)
    hass.states.async_set(
        "sensor.energy_consumption", "110", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_consumption_cost").state == "20.0"

    manager = await async_get_manager(hass)
    await manager.async_update(
        {"sources": [{**FIXED_PRICE_GRID_SOURCE, "number_energy_price": None}]}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_consumption_cost").state == "unavailable"

    hass.states.async_set(
        "sensor.energy_consumption", "400", ENERGY_TOTAL_INCREASING_ATTRIBUTES
    )
    await manager.async_update({"sources": [FIXED_PRICE_GRID_SOURCE]})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.energy_consumption_cost").state == "0.0"


@pytest.mark.parametrize(
    ("resource", "first_unit", "second_unit", "readings"),
    [
        pytest.param(
            "electricity",
            UnitOfEnergy.KILO_WATT_HOUR,
            UnitOfEnergy.WATT_HOUR,
            ("110000", "112000"),
            id="kwh_to_wh",
        ),
        pytest.param(
            "water",
            UnitOfVolume.CUBIC_METERS,
            UnitOfVolume.LITERS,
            ("110000", "112000"),
            id="m3_to_l",
        ),
        # Can't be converted, start over from the first reading in the new unit
        pytest.param(
            "gas",
            UnitOfEnergy.KILO_WATT_HOUR,
            UnitOfVolume.CUBIC_METERS,
            ("50", "52"),
            id="kwh_to_m3",
        ),
    ],
)
async def test_cost_sensor_meter_unit_change(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    resource: str,
    first_unit: str,
    second_unit: str,
    readings: tuple[str, str],
) -> None:
    """Test a meter changing its unit is not priced as usage."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": resource,
            "type": "meter",
            "stat_energy_from": "sensor.meter",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 2,
        }
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    attributes = {
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING
    }
    hass.states.async_set(
        "sensor.meter",
        "100",
        {**attributes, EntityStateAttribute.UNIT_OF_MEASUREMENT: first_unit},
    )
    await setup_integration(hass)
    hass.states.async_set(
        "sensor.meter",
        "110",
        {**attributes, EntityStateAttribute.UNIT_OF_MEASUREMENT: first_unit},
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.meter_cost").state == "20.0"

    # Same reading in the new unit
    hass.states.async_set(
        "sensor.meter",
        readings[0],
        {**attributes, EntityStateAttribute.UNIT_OF_MEASUREMENT: second_unit},
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.meter_cost").state == "20.0"

    # 2 kWh or m³ used
    hass.states.async_set(
        "sensor.meter",
        readings[1],
        {**attributes, EntityStateAttribute.UNIT_OF_MEASUREMENT: second_unit},
    )
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.meter_cost").state) == pytest.approx(24.0)


async def test_needs_power_sensor_standard(hass: HomeAssistant) -> None:
    """Test _needs_power_sensor returns False for standard stat_rate."""
    assert SensorManager._needs_power_sensor({"stat_rate": "sensor.power"}) is False


async def test_needs_power_sensor_inverted(hass: HomeAssistant) -> None:
    """Test _needs_power_sensor returns True for inverted config."""
    assert (
        SensorManager._needs_power_sensor({"stat_rate_inverted": "sensor.power"})
        is True
    )


async def test_needs_power_sensor_combined(hass: HomeAssistant) -> None:
    """Test _needs_power_sensor returns True for combined config."""
    assert (
        SensorManager._needs_power_sensor(
            {
                "stat_rate_from": "sensor.discharge",
                "stat_rate_to": "sensor.charge",
            }
        )
        is True
    )


async def test_needs_power_sensor_partial_combined(hass: HomeAssistant) -> None:
    """Test _needs_power_sensor returns False for incomplete combined config."""
    # Only stat_rate_from without stat_rate_to
    assert (
        SensorManager._needs_power_sensor({"stat_rate_from": "sensor.discharge"})
        is False
    )


async def test_power_sensor_manager_creation(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test SensorManager creates power sensors correctly."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up a source sensor
    hass.states.async_set(
        "sensor.battery_power",
        "100.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with battery that has inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor entity was created
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert float(state.state) == -100.0
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )


async def test_power_sensor_inverted_propagates_unit(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test inverted power sensor copies unit from the source state."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Use a non-default unit to prove we copy from the source rather than
    # hard-coding Watts.
    hass.states.async_set(
        "sensor.battery_power",
        "1.5",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT},
    )
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert float(state.state) == -1.5
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfPower.KILO_WATT
    )

    # Source switches to Watts — the inverted sensor should follow.
    hass.states.async_set(
        "sensor.battery_power",
        "200.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert float(state.state) == -200.0
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )


async def test_power_sensor_inverted_source_without_unit(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test inverted sensor reports no unit when source has none."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert float(state.state) == -100.0
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes


async def test_power_sensor_manager_cleanup(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test SensorManager removes power sensors when config changes."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensors
    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Create with inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify sensor exists and has a valid value
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert state.state == "-100.0"

    # Update to remove rate_config (use direct stat_rate)
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "stat_rate": "sensor.battery_power",
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify sensor becomes unavailable when entity is removed
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert state.state == "unavailable"


async def test_power_sensor_grid_combined(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test power sensor for grid with combined config."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensors
    hass.states.async_set(
        "sensor.grid_import",
        "500.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        "sensor.grid_export",
        "200.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with grid that has combined rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_energy_import",
                    "stat_energy_to": "sensor.grid_energy_export",
                    "rate_config": {
                        "stat_rate_from": "sensor.grid_import",
                        "stat_rate_to": "sensor.grid_export",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor entity was created
    state = hass.states.get("sensor.energy_grid_grid_import_grid_export_net_power")
    assert state is not None
    # 500 - 200 = 300 (net import)
    assert float(state.state) == 300.0
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Grid power"


async def test_power_sensor_device_assignment(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test power sensor is assigned to same device as source sensor."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Create a config entry for the device
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    # Create a device and register source sensor to it
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "battery_device")},
        name="Battery Device",
    )

    # Register the source sensor with the device
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "battery_power",
        suggested_object_id="battery_power",
        device_id=device_entry.id,
    )

    # Set up source sensor state
    hass.states.async_set(
        "sensor.battery_power",
        "100.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with battery that has inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor was created and assigned to same device
    power_sensor_entry = entity_registry.async_get("sensor.battery_power_inverted")
    assert power_sensor_entry is not None
    assert power_sensor_entry.device_id == device_entry.id


async def test_power_sensor_device_assignment_combined_second_sensor(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test power sensor checks second sensor if first has no device."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Create a config entry for the device
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    # Create a device and register second sensor to it
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "battery_device")},
        name="Battery Device",
    )

    # Register first sensor WITHOUT device
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "battery_discharge",
        suggested_object_id="battery_discharge",
    )

    # Register second sensor WITH device
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "battery_charge",
        suggested_object_id="battery_charge",
        device_id=device_entry.id,
    )

    # Set up source sensor states
    hass.states.async_set(
        "sensor.battery_discharge",
        "100.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        "sensor.battery_charge",
        "50.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with battery that has combined rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor was created and assigned to second sensor's device
    power_sensor_entry = entity_registry.async_get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert power_sensor_entry is not None
    assert power_sensor_entry.device_id == device_entry.id


async def test_power_sensor_inverted_availability(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test inverted power sensor availability follows source sensor."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensor as available
    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Configure battery with inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Power sensor should be available
    state = hass.states.get("sensor.battery_power_inverted")
    assert state
    assert state.state == "-100.0"

    # Make source unavailable
    hass.states.async_set("sensor.battery_power", "unavailable")
    await hass.async_block_till_done()

    # Power sensor should become unavailable
    state = hass.states.get("sensor.battery_power_inverted")
    assert state
    assert state.state == "unavailable"

    # Make source available again
    hass.states.async_set("sensor.battery_power", "50.0")
    await hass.async_block_till_done()

    # Power sensor should become available again
    state = hass.states.get("sensor.battery_power_inverted")
    assert state
    assert state.state == "-50.0"


async def test_power_sensor_combined_availability(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test combined power sensor availability requires both sources available."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up both source sensors as available
    hass.states.async_set("sensor.battery_discharge", "150.0")
    hass.states.async_set("sensor.battery_charge", "50.0")
    await hass.async_block_till_done()

    # Configure battery with combined rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Power sensor should be available and show net power
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "100.0"

    # Make first source unavailable
    hass.states.async_set("sensor.battery_discharge", "unavailable")
    await hass.async_block_till_done()

    # Power sensor should become unavailable
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "unavailable"

    # Make first source available again
    hass.states.async_set("sensor.battery_discharge", "200.0")
    await hass.async_block_till_done()

    # Power sensor should become available again
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "150.0"

    # Make second source unavailable
    hass.states.async_set("sensor.battery_charge", "unknown")
    await hass.async_block_till_done()

    # Power sensor should become unavailable again
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "unavailable"


async def test_power_sensor_battery_combined(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test power sensor for battery with combined config."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensors
    hass.states.async_set(
        "sensor.battery_discharge",
        "150.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        "sensor.battery_charge",
        "50.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with battery that has combined rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor entity was created
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state is not None
    # 150 - 50 = 100 (net discharging)
    assert float(state.state) == 100.0
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Battery power"

    # Test net charging scenario
    hass.states.async_set("sensor.battery_discharge", "30.0")
    hass.states.async_set("sensor.battery_charge", "80.0")
    await hass.async_block_till_done()

    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state is not None
    # 30 - 80 = -50 (net charging)
    assert float(state.state) == -50.0


async def test_power_sensor_combined_unit_conversion(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test power sensor combined mode with different units."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensors with different units (kW and W)
    hass.states.async_set(
        "sensor.battery_discharge",
        "1.5",  # 1.5 kW = 1500 W
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT},
    )
    hass.states.async_set(
        "sensor.battery_charge",
        "500.0",  # 500 W
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with battery that has combined rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor converts units properly
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state is not None
    # 1500 W - 500 W = 1000 W (units are converted to W internally)
    assert float(state.state) == 1000.0
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )


async def test_power_sensor_inverted_negative_values(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test inverted power sensor with negative source values."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensor with positive value
    hass.states.async_set(
        "sensor.battery_power",
        "100.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    # Update with battery that has inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify inverted value
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert float(state.state) == -100.0

    # Update source to negative value (should become positive)
    hass.states.async_set("sensor.battery_power", "-50.0")
    await hass.async_block_till_done()

    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert float(state.state) == 50.0


async def test_energy_data_removal(
    recorder_mock: Recorder, hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that cost sensors are removed when energy data is cleared."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 1,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    await hass.async_block_till_done()

    # Verify cost sensor was created
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state is not None
    assert state.state == "0.0"

    # Clear all energy data
    manager = await async_get_manager(hass)
    await manager.async_update({"sources": []})
    await hass.async_block_till_done()

    # Verify cost sensor becomes unavailable
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state is not None
    assert state.state == "unavailable"


async def test_stat_cost_already_configured(
    setup_integration, hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that no cost sensor is created when stat_cost is already configured."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": "sensor.existing_cost",
            "entity_energy_price": None,
            "number_energy_price": 1,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    hass.states.async_set("sensor.existing_cost", "50.0")

    await setup_integration(hass)

    # Verify no cost sensor was created (since stat_cost is configured)
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state is None


async def test_invalid_energy_state(
    setup_integration, hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test handling of invalid energy state value."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 1,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Set energy sensor with valid initial state
    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Update with invalid value
    hass.states.async_set(
        "sensor.energy_consumption",
        "not_a_number",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await hass.async_block_till_done()

    # Cost should remain unchanged
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"


async def test_invalid_energy_unit(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test handling of invalid energy unit."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 1,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Set energy sensor with valid state
    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Update with invalid unit
    hass.states.async_set(
        "sensor.energy_consumption",
        "200",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "invalid_unit",
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await hass.async_block_till_done()

    # Cost should remain unchanged and warning should be logged
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"
    assert "Found unexpected unit invalid_unit" in caplog.text

    # Update again with same invalid unit - should not log again
    caplog.clear()
    hass.states.async_set(
        "sensor.energy_consumption",
        "300",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "invalid_unit",
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await hass.async_block_till_done()

    # No new warning should be logged (already warned once)
    assert "Found unexpected unit" not in caplog.text


async def test_no_energy_unit(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test handling of missing energy unit."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 1,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Set energy sensor with valid state
    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Update with no unit
    hass.states.async_set(
        "sensor.energy_consumption",
        "200",
        {
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING
        },
    )
    await hass.async_block_till_done()

    # Cost should remain unchanged and warning should be logged
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"
    assert "Found unexpected unit None" in caplog.text


async def test_power_sensor_inverted_invalid_value(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test inverted power sensor with invalid source value."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensor with valid value
    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Configure battery with inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Power sensor should be available
    state = hass.states.get("sensor.battery_power_inverted")
    assert state
    assert state.state == "-100.0"

    # Update source to invalid value
    hass.states.async_set("sensor.battery_power", "not_a_number")
    await hass.async_block_till_done()

    # Power sensor should have unknown state (value is None)
    state = hass.states.get("sensor.battery_power_inverted")
    assert state
    assert state.state == "unknown"


async def test_power_sensor_combined_invalid_value(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test combined power sensor with invalid source value."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up both source sensors as valid
    hass.states.async_set("sensor.battery_discharge", "150.0")
    hass.states.async_set("sensor.battery_charge", "50.0")
    await hass.async_block_till_done()

    # Configure battery with combined rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Power sensor should be available
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "100.0"

    # Update first source to invalid value
    hass.states.async_set("sensor.battery_discharge", "invalid")
    await hass.async_block_till_done()

    # Power sensor should have unknown state (value is None)
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "unknown"

    # Restore first source
    hass.states.async_set("sensor.battery_discharge", "150.0")
    await hass.async_block_till_done()

    # Power sensor should work again
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "100.0"

    # Make second source invalid
    hass.states.async_set("sensor.battery_charge", "not_a_number")
    await hass.async_block_till_done()

    # Power sensor should have unknown state
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "unknown"


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    ("invalid_source", "value"),
    [
        pytest.param("sensor.battery_discharge", "150.0", id="discharge"),
        pytest.param("sensor.battery_charge", "50.0", id="charge"),
    ],
)
async def test_power_sensor_combined_invalid_unit(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    invalid_source: str,
    value: str,
) -> None:
    """Test combined power sensor with a source in a non-power unit."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    hass.states.async_set(
        "sensor.battery_discharge",
        "150.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        "sensor.battery_charge",
        "50.0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        invalid_source,
        value,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # The sensor is still added when a source has a non-power unit at setup
    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "unknown"
    assert (
        "Unable to combine sensor.battery_discharge and sensor.battery_charge: "
        "kWh is not a recognized power unit" in caplog.text
    )

    hass.states.async_set(
        invalid_source,
        value,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "100.0"

    hass.states.async_set(
        invalid_source,
        value,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    state = hass.states.get(
        "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )
    assert state
    assert state.state == "unknown"
    assert caplog.text.count("kWh is not a recognized power unit") == 1


async def test_power_sensor_naming_fallback(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test power sensor naming when source not in registry."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Set up source sensor WITHOUT registering it in entity registry
    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Configure battery with inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify sensor was created with fallback naming
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    # Name should be based on entity_id since not in registry
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Battery power inverted"
    )


async def test_power_sensor_no_device_assignment(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test power sensor when source sensors have no device."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Register source sensors WITHOUT device
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "battery_power",
        suggested_object_id="battery_power",
    )

    # Set up source sensor state
    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Update with battery that has inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify the power sensor was created without device
    power_sensor_entry = entity_registry.async_get("sensor.battery_power_inverted")
    assert power_sensor_entry is not None
    assert power_sensor_entry.device_id is None


async def test_power_sensor_keeps_existing_on_update(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test that existing power sensor is kept when config doesn't change."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Create initial config
    config = {
        "sources": [
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from": "sensor.battery_energy_from",
                "stat_energy_to": "sensor.battery_energy_to",
                "rate_config": {
                    "stat_rate_inverted": "sensor.battery_power",
                },
            }
        ],
    }
    await manager.async_update(config)
    await hass.async_block_till_done()

    # Verify power sensor exists
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert state.state == "-100.0"

    # Update source value
    hass.states.async_set("sensor.battery_power", "200.0")
    await hass.async_block_till_done()

    # Update manager with same config (should keep existing sensor)
    await manager.async_update(config)
    await hass.async_block_till_done()

    # Verify sensor still exists with updated value
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert state.state == "-200.0"


async def test_invalid_price_entity_value(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test handling of invalid energy price entity value."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": "sensor.energy_price",
            "number_energy_price": None,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Set up energy sensor
    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    # Set up price sensor with invalid value
    hass.states.async_set("sensor.energy_price", "not_a_number")

    await setup_integration(hass)

    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Update energy consumption - cost should not change due to invalid price
    hass.states.async_set(
        "sensor.energy_consumption",
        "200",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await hass.async_block_till_done()

    # Cost should remain at 0.0 because price is invalid
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"


async def test_power_sensor_naming_with_registry_name(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test power sensor naming uses registry name when available."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    # Register source sensor WITH a name
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "battery_power",
        suggested_object_id="battery_power",
        original_name="My Battery Power",
    )

    # Set up source sensor state
    hass.states.async_set("sensor.battery_power", "100.0")
    await hass.async_block_till_done()

    # Configure battery with inverted rate_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )
    await hass.async_block_till_done()

    # Verify sensor was created with registry name
    state = hass.states.get("sensor.battery_power_inverted")
    assert state is not None
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "My Battery Power inverted"
    )


async def test_missing_price_entity(
    setup_integration,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test handling when energy price entity doesn't exist."""
    energy_data = data.EnergyManager.default_preferences()
    energy_data["sources"].append(
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.energy_consumption",
            "stat_cost": None,
            "entity_energy_price": "sensor.nonexistent_price",
            "number_energy_price": None,
        }
    )

    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }

    # Set up energy sensor only (price sensor doesn't exist)
    hass.states.async_set(
        "sensor.energy_consumption",
        "100",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )

    await setup_integration(hass)

    # When price entity doesn't exist initially, sensor stays unknown
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == STATE_UNKNOWN

    # Now create the price entity
    hass.states.async_set("sensor.nonexistent_price", "1.5")
    await hass.async_block_till_done()

    # Update energy consumption - should initialize now that price exists
    hass.states.async_set(
        "sensor.energy_consumption",
        "200",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await hass.async_block_till_done()

    # Cost should be initialized (0.0 because it's the first
    # update after price became available)
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "0.0"

    # Update consumption again - now cost should increase
    hass.states.async_set(
        "sensor.energy_consumption",
        "300",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
        },
    )
    await hass.async_block_till_done()

    # Cost should be 150.0 (100 kWh * 1.5 EUR/kWh)
    state = hass.states.get("sensor.energy_consumption_cost")
    assert state.state == "150.0"


def _make_cost_sensor() -> EnergyCostSensor:
    """Build an EnergyCostSensor for the abort test."""
    return EnergyCostSensor(
        SourceAdapter(
            resource="electricity",
            source_type="meter",
            id_prefix="grid",
            flow_type="flow_from",
            stat_energy_key="stat_energy_from",
            total_money_key="stat_cost",
            translation_key="cost",
            entity_id_suffix="cost",
        ),
        {
            "stat_energy_from": "sensor.energy",
            "stat_cost": None,
            "entity_energy_price": "sensor.price",
            "number_energy_price": None,
        },
    )


def _make_power_sensor() -> EnergyRateSensor:
    """Build an EnergyRateSensor for the abort test."""
    return EnergyRateSensor(
        id_prefix="battery",
        rate_spec=POWER_UNITS,
        config={"stat_rate_inverted": "sensor.battery_power"},
        unique_id="test_unique_id",
        entity_id="sensor.test_power",
    )


@pytest.mark.usefixtures("recorder_mock", "hass")
@pytest.mark.parametrize(
    "make_sensor",
    [
        pytest.param(_make_cost_sensor, id="cost"),
        pytest.param(_make_power_sensor, id="power"),
    ],
)
async def test_add_finished_resolved_on_abort(
    make_sensor: Callable[[], EnergyCostSensor | EnergyRateSensor],
) -> None:
    """Test an aborted add resolves add_finished so SensorManager does not hang."""
    sensor = make_sensor()

    assert not sensor.add_finished.done()

    sensor.add_to_platform_abort()

    assert sensor.add_finished.done()


@pytest.mark.parametrize(
    ("source", "source_without_sensor", "unique_id", "entity_id"),
    [
        pytest.param(
            FIXED_PRICE_GRID_SOURCE,
            {**FIXED_PRICE_GRID_SOURCE, "number_energy_price": None},
            "sensor.energy_consumption_grid_cost",
            "sensor.energy_consumption_cost",
            id="cost",
        ),
        pytest.param(
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from": "sensor.battery_energy_from",
                "stat_energy_to": "sensor.battery_energy_to",
                "rate_config": {"stat_rate_inverted": "sensor.battery_power"},
            },
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from": "sensor.battery_energy_from",
                "stat_energy_to": "sensor.battery_energy_to",
                "stat_rate": "sensor.battery_power",
            },
            "energy_power_battery_inverted_sensor_battery_power",
            "sensor.battery_power_inverted",
            id="power",
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_disabled_sensor_removed_from_config(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    source: data.SourceType,
    source_without_sensor: data.SourceType,
    unique_id: str,
    entity_id: str,
) -> None:
    """Test removing a sensor the platform rejected because it is disabled."""
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        unique_id,
        suggested_object_id=entity_id.removeprefix("sensor."),
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    await manager.async_update({"sources": [source]})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None

    await manager.async_update({"sources": [source_without_sensor]})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None
    assert entity_registry.async_get(entity_id).disabled_by is (
        er.RegistryEntryDisabler.USER
    )


@pytest.mark.parametrize(
    ("energy_source", "power_entity_id"),
    [
        pytest.param(
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from": "sensor.battery_energy_from",
                "stat_energy_to": "sensor.battery_energy_to",
                "rate_config": {"stat_rate_inverted": "sensor.battery_power"},
            },
            "sensor.battery_power_inverted",
            id="battery_inverted",
        ),
        pytest.param(
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.grid_energy_import",
                "stat_energy_to": "sensor.grid_energy_export",
                "rate_config": {
                    "stat_rate_from": "sensor.grid_import",
                    "stat_rate_to": "sensor.grid_export",
                },
            },
            "sensor.energy_grid_grid_import_grid_export_net_power",
            id="grid_combined",
        ),
        pytest.param(
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from_grid": "sensor.battery_from_grid",
                "stat_energy_to_home": "sensor.battery_to_home",
                "rate_config": {
                    "stat_rate_from_grid": "sensor.battery_from_grid_power",
                    "stat_rate_to_home": "sensor.battery_to_home_power",
                },
            },
            "sensor.energy_battery_battery_from_grid_power_battery_to_home_power"
            "_net_power",
            id="battery_directions",
        ),
    ],
)
async def test_power_sensor_rename_updates_stat_rate(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    energy_source: data.SourceType,
    power_entity_id: str,
) -> None:
    """Test renaming a power sensor updates stat_rate in the preferences."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    await manager.async_update({"sources": [energy_source]})
    await hass.async_block_till_done()
    assert manager.data["sources"][0]["stat_rate"] == power_entity_id

    entity_registry.async_update_entity(
        power_entity_id, new_entity_id="sensor.renamed_power"
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.renamed_power") is not None
    assert manager.data["sources"][0]["stat_rate"] == "sensor.renamed_power"

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        hass_storage[data.STORAGE_KEY]["data"]["sources"][0]["stat_rate"]
        == "sensor.renamed_power"
    )


async def test_power_sensor_rename_other_entity_keeps_prefs(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test renaming an entity which is not a power sensor leaves prefs alone."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()
    entity_registry.async_get_or_create(
        "sensor", "test", "battery_power", suggested_object_id="battery_power"
    )

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {"stat_rate_inverted": "sensor.battery_power"},
                }
            ],
        }
    )
    await hass.async_block_till_done()
    prefs = manager.data

    entity_registry.async_update_entity(
        "sensor.battery_power", new_entity_id="sensor.battery_power_renamed"
    )
    await hass.async_block_till_done()

    assert manager.data is prefs
    assert prefs["sources"][0]["stat_rate"] == "sensor.battery_power_inverted"


async def test_power_sensor_suggested_entity_id_taken(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test stat_rate follows the power sensor when its entity_id is taken."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()
    entity_registry.async_get_or_create(
        "sensor", "test", "taken", suggested_object_id="battery_power_inverted"
    )

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {"stat_rate_inverted": "sensor.battery_power"},
                }
            ],
        }
    )
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            "sensor", DOMAIN, "energy_power_battery_inverted_sensor_battery_power"
        )
        == "sensor.battery_power_inverted_2"
    )
    assert manager.data["sources"][0]["stat_rate"] == "sensor.battery_power_inverted_2"


BATTERY_DIRECTIONS_ENERGY = {
    "stat_energy_from_grid": "sensor.battery_from_grid",
    "stat_energy_from_solar": "sensor.battery_from_solar",
    "stat_energy_to_home": "sensor.battery_to_home",
    "stat_energy_to_grid": "sensor.battery_to_grid",
}
BATTERY_DIRECTIONS_POWER = {
    "stat_rate_from_grid": "sensor.from_grid",
    "stat_rate_from_solar": "sensor.from_solar",
    "stat_rate_to_home": "sensor.to_home",
    "stat_rate_to_grid": "sensor.to_grid",
}
BATTERY_DIRECTIONS_NET_POWER = (
    "sensor.energy_battery_from_grid_from_solar_to_home_to_grid_net_power"
)


@pytest.mark.parametrize("power_key", list(BATTERY_DIRECTIONS_POWER))
async def test_needs_power_sensor_battery_direction(power_key: str) -> None:
    """Test _needs_power_sensor returns True for a single battery direction."""
    assert SensorManager._needs_power_sensor({power_key: "sensor.power"}) is True


async def test_power_sensor_battery_directions(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test the net power of a battery measured per direction."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    hass.states.async_set(
        "sensor.from_grid",
        "0.5",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.KILO_WATT},
    )
    hass.states.async_set(
        "sensor.from_solar",
        "300",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        "sensor.to_home",
        "1200",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    hass.states.async_set(
        "sensor.to_grid",
        "100",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": BATTERY_DIRECTIONS_POWER,
                }
            ],
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get(BATTERY_DIRECTIONS_NET_POWER)
    assert state
    # (1200 + 100) - (500 + 300): discharging is positive
    assert float(state.state) == 500.0
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Battery power"
    assert manager.data["sources"][0]["stat_rate"] == (BATTERY_DIRECTIONS_NET_POWER)

    hass.states.async_set(
        "sensor.to_home",
        "0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()
    state = hass.states.get(BATTERY_DIRECTIONS_NET_POWER)
    assert state
    # 100 - (500 + 300): charging is negative
    assert float(state.state) == -700.0

    hass.states.async_set("sensor.from_solar", "unavailable")
    await hass.async_block_till_done()
    state = hass.states.get(BATTERY_DIRECTIONS_NET_POWER)
    assert state
    assert state.state == "unavailable"


async def test_power_sensor_battery_one_charge_direction(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test a single charging direction gives negative net power."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    hass.states.async_set(
        "sensor.from_grid",
        "200",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
    )
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {"stat_rate_from_grid": "sensor.from_grid"},
                }
            ],
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_battery_from_grid_net_power")
    assert state
    assert float(state.state) == -200.0


async def test_power_sensor_battery_directions_device_assignment(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the net power sensor takes the first device of its direction sensors."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "battery_device")},
    )
    for object_id in ("from_grid", "from_solar"):
        entity_registry.async_get_or_create(
            "sensor", "test", object_id, suggested_object_id=object_id
        )
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "to_home",
        suggested_object_id="to_home",
        device_id=device_entry.id,
    )
    for entity_id in BATTERY_DIRECTIONS_POWER.values():
        hass.states.async_set(
            entity_id,
            "100",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
        )
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": BATTERY_DIRECTIONS_POWER,
                }
            ],
        }
    )
    await hass.async_block_till_done()

    power_sensor_entry = entity_registry.async_get(BATTERY_DIRECTIONS_NET_POWER)
    assert power_sensor_entry
    assert power_sensor_entry.device_id == device_entry.id


async def test_power_sensor_battery_directions_invalid_unit(
    recorder_mock: Recorder, hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the net power sensor with a direction sensor in a non-power unit."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    for entity_id in BATTERY_DIRECTIONS_POWER.values():
        hass.states.async_set(
            entity_id,
            "100",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
        )
    hass.states.async_set(
        "sensor.to_grid",
        "1",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": BATTERY_DIRECTIONS_POWER,
                }
            ],
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get(BATTERY_DIRECTIONS_NET_POWER)
    assert state
    assert state.state == "unknown"
    assert (
        "Unable to combine sensor.from_grid and sensor.from_solar and sensor.to_home"
        " and sensor.to_grid: kWh is not a recognized power unit" in caplog.text
    )


async def test_power_sensor_battery_measurement_switch(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    """Test switching a battery between total and direction power sensors."""
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    for entity_id in (
        "sensor.battery_discharge",
        "sensor.battery_charge",
        *BATTERY_DIRECTIONS_POWER.values(),
    ):
        hass.states.async_set(
            entity_id,
            "100",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfPower.WATT},
        )
    await hass.async_block_till_done()

    total_battery = {
        "resource": "electricity",
        "type": "storage",
        "stat_energy_from": "sensor.battery_energy_from",
        "stat_energy_to": "sensor.battery_energy_to",
        "rate_config": {
            "stat_rate_from": "sensor.battery_discharge",
            "stat_rate_to": "sensor.battery_charge",
        },
    }
    total_net_power = "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    two_directions = {
        "stat_rate_from_grid": "sensor.from_grid",
        "stat_rate_to_home": "sensor.to_home",
    }
    two_directions_net_power = "sensor.energy_battery_from_grid_to_home_net_power"

    await manager.async_update({"sources": [total_battery]})
    await hass.async_block_till_done()
    assert hass.states.get(total_net_power).state == "0.0"

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": two_directions,
                }
            ]
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(total_net_power).state == "unavailable"
    assert hass.states.get(two_directions_net_power).state == "0.0"
    assert manager.data["sources"][0]["stat_rate"] == two_directions_net_power

    # Another set of directions is another sensor
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": BATTERY_DIRECTIONS_POWER,
                }
            ]
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(two_directions_net_power).state == "unavailable"
    assert hass.states.get(BATTERY_DIRECTIONS_NET_POWER).state == "0.0"

    await manager.async_update({"sources": [total_battery]})
    await hass.async_block_till_done()
    assert hass.states.get(BATTERY_DIRECTIONS_NET_POWER).state == "unavailable"
    assert hass.states.get(total_net_power).state == "0.0"
    assert manager.data["sources"][0]["stat_rate"] == total_net_power


FIXED_COST = {
    "id": "standing_charge",
    "resource": "electricity",
    "name": "Standing charge",
    "number_amount": 0.62,
    "entity_amount": None,
    "period": "day",
}
FIXED_COST_ENTITY_ID = "sensor.standing_charge_fixed_cost"
FIXED_COST_AMOUNT_ATTRIBUTES = {EntityStateAttribute.UNIT_OF_MEASUREMENT: "EUR"}
# The start of the day of the frozen time, in Europe/Amsterdam
FIXED_COST_TODAY = "2022-04-19T00:00:00+02:00"


async def _setup_fixed_costs(
    hass: HomeAssistant,
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass_storage: dict[str, Any],
    *fixed_costs: dict[str, Any],
) -> None:
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    energy_data = data.EnergyManager.default_preferences()
    energy_data["fixed_costs"] = list(fixed_costs)
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    await setup_integration(hass)
    # Run the charge that is due once the sensor is added
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _move_to(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, time: str
) -> None:
    freezer.move_to(time)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _fixed_cost_total(hass: HomeAssistant) -> float:
    return float(hass.states.get(FIXED_COST_ENTITY_ID).state)


@pytest.mark.parametrize(
    ("period", "next_period_start"),
    [
        ("day", "2022-04-19 22:00:00+00:00"),
        ("month", "2022-04-30 22:00:00+00:00"),
        # Midnight in winter time
        ("year", "2022-12-31 23:00:00+00:00"),
    ],
)
async def test_fixed_cost_sensor_charges_at_period_start(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    frozen_time: FrozenDateTimeFactory,
    period: str,
    next_period_start: str,
) -> None:
    """Test a fixed cost is charged for the current period and each new one."""
    await _setup_fixed_costs(
        hass, setup_integration, hass_storage, {**FIXED_COST, "period": period}
    )

    state = hass.states.get(FIXED_COST_ENTITY_ID)
    assert state.state == "0.62"
    assert state.attributes == {
        EntityStateAttribute.FRIENDLY_NAME: "Standing charge",
        EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.MONETARY,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
        EntityStateAttribute.UNIT_OF_MEASUREMENT: "EUR",
        SensorEntityStateAttribute.LAST_RESET: dt_util.utcnow().isoformat(),
    }
    entry = entity_registry.async_get(FIXED_COST_ENTITY_ID)
    assert entry.unique_id == "fixed_cost_standing_charge"
    assert entry.hidden_by is er.RegistryEntryHider.INTEGRATION
    assert hass.data[DOMAIN]["fixed_cost_sensors"] == {
        "standing_charge": FIXED_COST_ENTITY_ID
    }

    next_start = dt_util.parse_datetime(next_period_start)
    await _move_to(hass, frozen_time, next_start - timedelta(seconds=1))
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    await _move_to(hass, frozen_time, next_start)
    assert _fixed_cost_total(hass) == pytest.approx(1.24)


async def test_fixed_cost_sensor_first_charge_in_statistics(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test the first charge is added after the zero point of the statistics."""
    now = dt_util.utcnow()

    def _compile_statistics(_):
        with session_scope(hass=hass) as session:
            return compile_statistics(
                hass, session, now, now + timedelta(seconds=1), {}
            ).platform_stats

    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)
    await async_wait_recording_done(hass)

    all_statistics = await hass.loop.run_in_executor(None, _compile_statistics, hass)
    statistics = get_statistics_for_entity(all_statistics, FIXED_COST_ENTITY_ID)
    assert statistics["stat"]["sum"] == pytest.approx(0.62)


async def test_fixed_cost_sensor_daylight_saving_time(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test a daily charge follows local midnight when the clocks change."""
    frozen_time.move_to("2022-03-26 12:00:00+00:00")
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    await _move_to(hass, frozen_time, "2022-03-26 23:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.24)

    # The clocks go forward, so the next midnight is an hour earlier in UTC
    await _move_to(hass, frozen_time, "2022-03-27 21:59:59+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.24)

    await _move_to(hass, frozen_time, "2022-03-27 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.86)


async def test_fixed_cost_sensor_negative_amount(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test a negative fixed cost, like a tax rebate, lowers the total."""
    await _setup_fixed_costs(
        hass,
        setup_integration,
        hass_storage,
        {**FIXED_COST, "number_amount": -0.4561},
    )

    assert _fixed_cost_total(hass) == pytest.approx(-0.4561)


@pytest.mark.parametrize(
    ("last_charged", "expected_total"),
    [
        pytest.param(FIXED_COST_TODAY, 10.0, id="charged_today"),
        pytest.param("2022-04-17T00:00:00+02:00", 11.24, id="missed_two_days"),
    ],
)
async def test_fixed_cost_sensor_restore(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    last_charged: str | None,
    expected_total: float,
) -> None:
    """Test the total continues and only periods that are due are charged."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(FIXED_COST_ENTITY_ID, "10.0"),
                {
                    "native_value": 10.0,
                    "native_unit_of_measurement": "EUR",
                    "last_reset": "2022-01-01T00:00:00+00:00",
                    "last_charged": last_charged,
                    "period": "day",
                },
            )
        ],
    )

    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)

    state = hass.states.get(FIXED_COST_ENTITY_ID)
    assert float(state.state) == pytest.approx(expected_total)
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == "2022-01-01T00:00:00+00:00"
    )


@pytest.mark.parametrize(
    "extra_data",
    [
        pytest.param(
            {
                "native_value": 10.0,
                "native_unit_of_measurement": "EUR",
                "last_charged": FIXED_COST_TODAY,
            },
            id="no_last_reset",
        ),
        pytest.param(
            {
                "native_value": "abc",
                "native_unit_of_measurement": "EUR",
                "last_reset": "2022-01-01T00:00:00+00:00",
                "last_charged": FIXED_COST_TODAY,
            },
            id="non_numeric_total",
        ),
        pytest.param(
            {
                "native_value": 10.0,
                "native_unit_of_measurement": "EUR",
                "last_reset": "2022-01-01T00:00:00+00:00",
                "last_charged": "yesterday",
            },
            id="invalid_last_charged",
        ),
        pytest.param(
            {
                "native_value": 10.0,
                "native_unit_of_measurement": "EUR",
                "last_reset": "2022-01-01T00:00:00+00:00",
                "last_charged": None,
                "period": "day",
            },
            id="no_last_charged",
        ),
        pytest.param(
            {
                "native_value": 10.0,
                "native_unit_of_measurement": "EUR",
                "last_reset": "2022-01-01T00:00:00+00:00",
                "last_charged": FIXED_COST_TODAY,
            },
            id="no_period",
        ),
    ],
)
async def test_fixed_cost_sensor_restore_invalid(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    extra_data: dict[str, Any],
) -> None:
    """Test incomplete restore data starts a new cycle."""
    mock_restore_cache_with_extra_data(
        hass, [(State(FIXED_COST_ENTITY_ID, "10.0"), extra_data)]
    )

    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)

    state = hass.states.get(FIXED_COST_ENTITY_ID)
    assert state.state == "0.62"
    assert (
        state.attributes[SensorEntityStateAttribute.LAST_RESET]
        == dt_util.utcnow().isoformat()
    )


async def test_fixed_cost_sensor_saves_restore_data(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test the total is stored with its cycle and the last charged period."""
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)

    [stored_state] = restore_state.async_get(hass).async_get_stored_states()

    assert json_loads(json_bytes(stored_state.extra_data.as_dict())) == {
        "native_value": 0.62,
        "native_unit_of_measurement": "EUR",
        "last_reset": dt_util.utcnow().isoformat(),
        "last_charged": "2022-04-19T00:00:00+02:00",
        "period": "day",
    }


async def test_fixed_cost_sensor_entity_amount(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test an amount entity is charged once it has a valid state."""
    await _setup_fixed_costs(
        hass,
        setup_integration,
        hass_storage,
        {**FIXED_COST, "number_amount": None, "entity_amount": "sensor.amount"},
    )
    assert _fixed_cost_total(hass) == 0

    hass.states.async_set("sensor.amount", "unavailable", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == 0

    hass.states.async_set("sensor.amount", "0.5", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(0.5)

    # A new amount is charged from the next period
    hass.states.async_set("sensor.amount", "0.7", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(0.5)

    await _move_to(hass, frozen_time, "2022-04-19 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.2)

    # Unknown at the period start, so charged once the amount is known
    hass.states.async_set("sensor.amount", "nan", FIXED_COST_AMOUNT_ATTRIBUTES)
    await _move_to(hass, frozen_time, "2022-04-20 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.2)

    hass.states.async_set("sensor.amount", "0.8", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(2.0)


async def test_fixed_cost_sensor_entity_amount_unit(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test an amount in another unit is charged once the unit is corrected."""
    hass.states.async_set(
        "sensor.amount", "30", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "EUR/month"}
    )
    await _setup_fixed_costs(
        hass,
        setup_integration,
        hass_storage,
        {**FIXED_COST, "number_amount": None, "entity_amount": "sensor.amount"},
    )
    assert _fixed_cost_total(hass) == 0

    hass.states.async_set(
        "sensor.amount", "1", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "EUR/day"}
    )
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(1)


async def test_fixed_cost_sensor_entity_amount_unknown_for_days(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test every period since the fixed cost was added waits for the amount."""
    await _setup_fixed_costs(
        hass,
        setup_integration,
        hass_storage,
        {**FIXED_COST, "number_amount": None, "entity_amount": "sensor.amount"},
    )
    await _move_to(hass, frozen_time, "2022-04-20 22:00:00+00:00")
    assert _fixed_cost_total(hass) == 0

    hass.states.async_set("sensor.amount", "0.5", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(1.5)


async def test_fixed_cost_sensor_update_config(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test a changed fixed cost applies from the next period."""
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)
    manager = await async_get_manager(hass)

    await manager.async_update(
        {"fixed_costs": [{**FIXED_COST, "name": "Network fee", "number_amount": 0.7}]}
    )
    await hass.async_block_till_done()
    state = hass.states.get(FIXED_COST_ENTITY_ID)
    assert float(state.state) == pytest.approx(0.62)
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Network fee"

    await _move_to(hass, frozen_time, "2022-04-19 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.32)

    # The current month counts as charged, the next one starts on May 1
    await manager.async_update(
        {"fixed_costs": [{**FIXED_COST, "number_amount": 0.7, "period": "month"}]}
    )
    await hass.async_block_till_done()
    await _move_to(hass, frozen_time, "2022-04-20 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.32)

    await _move_to(hass, frozen_time, "2022-04-30 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(2.02)

    # The days since the start of the month are not charged again
    await _move_to(hass, frozen_time, "2022-05-10 12:00:00+00:00")
    await manager.async_update(
        {"fixed_costs": [{**FIXED_COST, "number_amount": 0.7, "period": "day"}]}
    )
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(2.02)

    await _move_to(hass, frozen_time, "2022-05-10 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(2.72)


async def test_fixed_cost_sensor_period_change_while_amount_unknown(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test a period change keeps the current period due until it is charged."""
    fixed_cost = {**FIXED_COST, "number_amount": None, "entity_amount": "sensor.amount"}
    await _setup_fixed_costs(hass, setup_integration, hass_storage, fixed_cost)
    manager = await async_get_manager(hass)

    await manager.async_update({"fixed_costs": [{**fixed_cost, "period": "month"}]})
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == 0

    hass.states.async_set("sensor.amount", "5", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(5)


async def test_fixed_cost_sensor_restore_with_other_period(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test a period changed while the sensor was not running is not charged again."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(FIXED_COST_ENTITY_ID, "10.0"),
                {
                    "native_value": 10.0,
                    "native_unit_of_measurement": "EUR",
                    "last_reset": "2022-01-01T00:00:00+00:00",
                    "last_charged": "2022-04-01T00:00:00+02:00",
                    "period": "month",
                },
            )
        ],
    )

    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)

    assert _fixed_cost_total(hass) == pytest.approx(10.0)


async def test_fixed_cost_sensor_amount_entity_replaced(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test a period that waited for its amount entity is charged with a number."""
    fixed_cost = {**FIXED_COST, "number_amount": None, "entity_amount": "sensor.amount"}
    await _setup_fixed_costs(hass, setup_integration, hass_storage, fixed_cost)
    manager = await async_get_manager(hass)
    assert _fixed_cost_total(hass) == 0

    await manager.async_update({"fixed_costs": [FIXED_COST]})
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    hass.states.async_set("sensor.amount", "0.5", FIXED_COST_AMOUNT_ATTRIBUTES)
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(0.62)


async def test_fixed_cost_sensor_time_zone_change_east(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test a time zone where the next day already started charges that day."""
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)
    await hass.config.async_update(time_zone="America/Los_Angeles")
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    # 20:00 on April 19 in Los Angeles, 05:00 on April 20 in Amsterdam
    await _move_to(hass, frozen_time, "2022-04-20 03:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    await hass.config.async_update(time_zone="Europe/Amsterdam")
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(1.24)


async def test_fixed_cost_sensor_restore_in_other_time_zone(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test a day charged in another time zone is not charged again."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(FIXED_COST_ENTITY_ID, "10.0"),
                {
                    "native_value": 10.0,
                    "native_unit_of_measurement": "EUR",
                    "last_reset": "2022-01-01T00:00:00+00:00",
                    "last_charged": FIXED_COST_TODAY,
                    "period": "day",
                },
            )
        ],
    )
    await hass.config.async_set_time_zone("America/Los_Angeles")
    energy_data = data.EnergyManager.default_preferences()
    energy_data["fixed_costs"] = [FIXED_COST]
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "data": energy_data,
        "minor_version": data.STORAGE_MINOR_VERSION,
    }
    await setup_integration(hass)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert _fixed_cost_total(hass) == pytest.approx(10.0)


async def test_fixed_cost_sensor_time_zone_change(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test the next charge moves to midnight in a new time zone."""
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)

    await hass.config.async_update(currency="USD")
    await hass.config.async_update(time_zone="America/New_York")
    await hass.async_block_till_done()
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    await _move_to(hass, frozen_time, "2022-04-19 22:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(0.62)

    await _move_to(hass, frozen_time, "2022-04-20 04:00:00+00:00")
    assert _fixed_cost_total(hass) == pytest.approx(1.24)


async def test_fixed_cost_sensor_rename(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the entity ID for the frontend follows a renamed sensor."""
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)

    entity_registry.async_update_entity(
        FIXED_COST_ENTITY_ID, new_entity_id="sensor.network_fee"
    )
    await hass.async_block_till_done()

    assert hass.data[DOMAIN]["fixed_cost_sensors"] == {
        "standing_charge": "sensor.network_fee"
    }


@pytest.mark.parametrize(
    "amount",
    [
        {"number_amount": 0.62, "entity_amount": None},
        {"number_amount": None, "entity_amount": "sensor.amount"},
    ],
)
async def test_fixed_cost_sensor_removed(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    amount: dict[str, Any],
) -> None:
    """Test deleting a fixed cost removes its sensor and registry entry."""
    await _setup_fixed_costs(
        hass, setup_integration, hass_storage, {**FIXED_COST, **amount}
    )
    manager = await async_get_manager(hass)

    await manager.async_update({"fixed_costs": []})
    await hass.async_block_till_done()

    assert hass.states.get(FIXED_COST_ENTITY_ID) is None
    assert entity_registry.async_get(FIXED_COST_ENTITY_ID) is None
    assert hass.data[DOMAIN]["fixed_cost_sensors"] == {}

    # The same fixed cost can be added again right away
    await manager.async_update({"fixed_costs": [{**FIXED_COST, **amount}]})
    assert hass.data[DOMAIN]["fixed_cost_sensors"] == {
        "standing_charge": FIXED_COST_ENTITY_ID
    }


async def test_fixed_cost_sensor_disabled_after_added(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    frozen_time: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a fixed cost sensor disabled while running is left alone."""
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)
    manager = await async_get_manager(hass)
    entity_registry.async_update_entity(
        FIXED_COST_ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await manager.async_update({"fixed_costs": [{**FIXED_COST, "name": "Fee"}]})
    await _move_to(hass, frozen_time, "2022-04-19 22:00:00+00:00")

    assert hass.states.get(FIXED_COST_ENTITY_ID) is None
    assert "while it is disabled" not in caplog.text


async def test_fixed_cost_sensor_disabled(
    setup_integration: Callable[[HomeAssistant], Coroutine[Any, Any, None]],
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a disabled fixed cost sensor can be updated and deleted."""
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "fixed_cost_standing_charge",
        suggested_object_id="standing_charge_fixed_cost",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await _setup_fixed_costs(hass, setup_integration, hass_storage, FIXED_COST)
    manager = await async_get_manager(hass)
    assert hass.states.get(FIXED_COST_ENTITY_ID) is None

    await manager.async_update({"fixed_costs": [{**FIXED_COST, "name": "Fee"}]})
    await hass.async_block_till_done()
    assert hass.states.get(FIXED_COST_ENTITY_ID) is None

    await manager.async_update({"fixed_costs": []})
    await hass.async_block_till_done()
    assert entity_registry.async_get(FIXED_COST_ENTITY_ID) is None


@pytest.mark.usefixtures("recorder_mock")
async def test_sensor_ids_keep_source_types_of_version_1(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the sensors keep the unique and entity IDs of storage version 1."""
    meter_price = {"stat_cost": None, "number_energy_price": 0.5}
    assert await async_setup_component(hass, DOMAIN, {"energy": {}})
    manager = await async_get_manager(hass)
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": "sensor.grid_export",
                    **meter_price,
                    "stat_compensation": None,
                    "number_energy_price_export": 0.1,
                    "rate_config": {
                        "stat_rate_from": "sensor.grid_import_power",
                        "stat_rate_to": "sensor.grid_export_power",
                    },
                },
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_from",
                    "stat_energy_to": "sensor.battery_to",
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                },
                *(
                    {
                        "resource": resource,
                        "type": "meter",
                        "stat_energy_from": f"sensor.{resource}",
                        **meter_price,
                    }
                    for resource in ("gas", "water", "heat")
                ),
            ]
        }
    )
    await hass.async_block_till_done()

    assert {
        entry.unique_id: (entry.entity_id, entry.translation_key)
        for entry in entity_registry.entities.values()
        if entry.platform == DOMAIN
    } == {
        "sensor.grid_import_grid_cost": ("sensor.grid_import_cost", "cost"),
        "sensor.grid_export_grid_compensation": (
            "sensor.grid_export_compensation",
            "compensation",
        ),
        "sensor.gas_gas_cost": ("sensor.gas_cost", "cost"),
        "sensor.water_water_cost": ("sensor.water_cost", "cost"),
        "sensor.heat_heat_cost": ("sensor.heat_cost", "cost"),
        "energy_power_grid_combined_sensor_grid_import_power_sensor_grid_export_power": (
            "sensor.energy_grid_grid_import_power_grid_export_power_net_power",
            "grid_power",
        ),
        "energy_power_battery_combined_sensor_battery_discharge_sensor_battery_charge": (
            "sensor.energy_battery_battery_discharge_battery_charge_net_power",
            "battery_power",
        ),
    }
