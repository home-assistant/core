"""The tests for the utility_meter sensor platform."""

from datetime import timedelta
from decimal import Decimal

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.select import DOMAIN as SELECT_DOMAIN, SelectService
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.components.utility_meter import DEFAULT_OFFSET
from homeassistant.components.utility_meter.const import (
    DAILY,
    DOMAIN,
    HOURLY,
    QUARTER_HOURLY,
    UtilityMeterEntityStateAttribute,
)
from homeassistant.components.utility_meter.sensor import (
    COLLECTING,
    PAUSED,
    UtilityMeterSensor,
    UtilitySensorExtraStoredData,
)
from homeassistant.components.utility_meter.services import (
    UtilityMeterService,
    UtilityMeterServiceArgument,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
    UnitOfEnergy,
    UnitOfVolume,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture(autouse=True)
async def set_utc(hass: HomeAssistant):
    """Set timezone to UTC."""
    await hass.config.async_set_time_zone("UTC")


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "tariffs": ["onpeak", "midpeak", "offpeak"],
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": ["onpeak", "midpeak", "offpeak"],
            },
        ),
    ],
)
async def test_state(hass: HomeAssistant, yaml_config, config_entry_config) -> None:
    """Test utility sensor state."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
        entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = config_entry_config["source"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    hass.states.async_set(
        entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_onpeak")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    state = hass.states.get("sensor.energy_bill_midpeak")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_onpeak")
    assert state is not None
    assert state.state == "1"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    state = hass.states.get("sensor.energy_bill_midpeak")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: "select.energy_bill", "option": "offpeak"},
        blocking=True,
    )

    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=20)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            6,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_onpeak")
    assert state is not None
    assert state.state == "1"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    state = hass.states.get("sensor.energy_bill_midpeak")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == "3"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    await hass.services.async_call(
        DOMAIN,
        UtilityMeterService.CALIBRATE,
        {
            TargetKey.ENTITY_ID: "sensor.energy_bill_midpeak",
            UtilityMeterServiceArgument.VALUE: "100",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill_midpeak")
    assert state is not None
    assert state.state == "100"

    await hass.services.async_call(
        DOMAIN,
        UtilityMeterService.CALIBRATE,
        {
            TargetKey.ENTITY_ID: "sensor.energy_bill_midpeak",
            UtilityMeterServiceArgument.VALUE: "0.123",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill_midpeak")
    assert state is not None
    assert state.state == "0.123"

    # test invalid state
    hass.states.async_set(
        entity_id,
        "*",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == "3"

    # test unavailable source
    hass.states.async_set(
        entity_id,
        STATE_UNAVAILABLE,
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == "unavailable"


async def test_tariff_select_update_does_not_duplicate_tracking(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a tariff select update without tariff change does not double count."""
    source_entity_id = "sensor.energy"
    for name, cycle in (("Daily energy", "daily"), ("Total energy", "none")):
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options={
                "cycle": cycle,
                "delta_values": False,
                "name": name,
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": source_entity_id,
                "tariffs": ["heating", "dhw"],
            },
            title=name,
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    for select_entity_id in ("select.daily_energy", "select.total_energy"):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {TargetKey.ENTITY_ID: select_entity_id, "option": "dhw"},
            blocking=True,
        )

    hass.states.async_set(
        source_entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    # Renaming the tariff select writes its state again with the same tariff
    entity_registry.async_update_entity("select.daily_energy", name="Daily tariff")
    await hass.async_block_till_done()
    assert hass.states.get("select.daily_energy").state == "dhw"

    hass.states.async_set(
        source_entity_id,
        3,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.daily_energy_dhw").state == "1"
    assert hass.states.get("sensor.daily_energy_heating").state == "0"
    assert hass.states.get("sensor.total_energy_dhw").state == "1"
    assert hass.states.get("sensor.total_energy_heating").state == "0"

    for select_entity_id in ("select.daily_energy", "select.total_energy"):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {TargetKey.ENTITY_ID: select_entity_id, "option": "heating"},
            blocking=True,
        )

    hass.states.async_set(
        source_entity_id,
        5,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.daily_energy_dhw")
    assert state.state == "1"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED
    assert hass.states.get("sensor.daily_energy_heating").state == "2"
    assert hass.states.get("sensor.total_energy_dhw").state == "1"
    assert hass.states.get("sensor.total_energy_heating").state == "2"


async def test_tariff_select_update_keeps_last_valid_state(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a tariff select update without tariff change keeps the last reading."""
    source_entity_id = "sensor.energy"
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "none",
            "delta_values": False,
            "name": "Energy bill",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": False,
            "source": source_entity_id,
            "tariffs": ["peak", "offpeak"],
        },
        title="Energy bill",
        version=2,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    attributes = {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR}
    for value in (2, 3, STATE_UNAVAILABLE):
        hass.states.async_set(source_entity_id, value, attributes)
        await hass.async_block_till_done()

    # Renaming the tariff select writes its state again with the same tariff
    entity_registry.async_update_entity("select.energy_bill", name="Tariff")
    await hass.async_block_till_done()
    assert hass.states.get("select.energy_bill").state == "peak"

    hass.states.async_set(source_entity_id, 6, attributes)
    await hass.async_block_till_done()

    # The usage while the source was unavailable is still counted
    assert hass.states.get("sensor.energy_bill_peak").state == "4"
    assert hass.states.get("sensor.energy_bill_offpeak").state == "0"


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "always_available": True,
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": [],
                "always_available": True,
            },
        ),
    ],
)
async def test_state_always_available(
    hass: HomeAssistant, yaml_config, config_entry_config
) -> None:
    """Test utility sensor state."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
        entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = config_entry_config["source"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    hass.states.async_set(
        entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert state.state == "1"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    # test unavailable state
    hass.states.async_set(
        entity_id,
        "unavailable",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert state.state == "1"

    # test unknown state
    hass.states.async_set(
        entity_id,
        None,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert state.state == "1"


@pytest.mark.parametrize(
    "yaml_config",
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "tariffs": ["onpeak", "onpeak"],
                    }
                }
            },
            None,
        ),
    ],
)
async def test_not_unique_tariffs(hass: HomeAssistant, yaml_config) -> None:
    """Test utility sensor state initialization."""
    assert not await async_setup_component(hass, DOMAIN, yaml_config)


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "tariffs": ["onpeak", "midpeak", "offpeak"],
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": ["onpeak", "midpeak", "offpeak"],
            },
        ),
    ],
)
async def test_init(hass: HomeAssistant, yaml_config, config_entry_config) -> None:
    """Test utility sensor state initialization."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
        entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = config_entry_config["source"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_onpeak")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    hass.states.async_set(
        entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )

    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_onpeak")
    assert state is not None
    assert state.state == "0"
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    state = hass.states.get("sensor.energy_bill_offpeak")
    assert state is not None
    assert state.state == "0"
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )


async def test_unique_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test unique_id configuration option."""
    yaml_config = {
        "utility_meter": {
            "energy_bill": {
                "name": "Provider A",
                "unique_id": "1",
                "source": "sensor.energy",
                "tariffs": ["onpeak", "midpeak", "offpeak"],
            }
        }
    }
    assert await async_setup_component(hass, DOMAIN, yaml_config)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert len(entity_registry.entities) == 4
    assert entity_registry.entities["select.energy_bill"].unique_id == "1"
    assert entity_registry.entities["sensor.energy_bill_onpeak"].unique_id == "1_onpeak"


@pytest.mark.parametrize(
    ("yaml_config", "entity_id", "name"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "name": "dog",
                        "source": "sensor.energy",
                        "tariffs": ["onpeak", "midpeak", "offpeak"],
                    }
                }
            },
            "sensor.energy_bill_onpeak",
            "dog onpeak",
        ),
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "name": "dog",
                        "source": "sensor.energy",
                    }
                }
            },
            "sensor.dog",
            "dog",
        ),
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                    }
                }
            },
            "sensor.energy_bill",
            "energy_bill",
        ),
    ],
)
async def test_entity_name(hass: HomeAssistant, yaml_config, entity_id, name) -> None:
    """Test utility sensor state initialization."""
    assert await async_setup_component(hass, DOMAIN, yaml_config)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.name == name


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_configs"),
    [
        (
            {
                "utility_meter": {
                    "energy_meter": {
                        "source": "sensor.energy",
                        "net_consumption": True,
                    },
                    "gas_meter": {
                        "source": "sensor.gas",
                    },
                }
            },
            None,
        ),
        (
            None,
            [
                {
                    "cycle": "none",
                    "delta_values": False,
                    "name": "Energy meter",
                    "net_consumption": True,
                    "offset": 0,
                    "periodically_resetting": True,
                    "source": "sensor.energy",
                    "tariffs": [],
                },
                {
                    "cycle": "none",
                    "delta_values": False,
                    "name": "Gas meter",
                    "net_consumption": False,
                    "offset": 0,
                    "periodically_resetting": True,
                    "source": "sensor.gas",
                    "tariffs": [],
                },
            ],
        ),
    ],
)
@pytest.mark.parametrize(
    (
        "energy_sensor_attributes",
        "gas_sensor_attributes",
        "energy_meter_attributes",
        "gas_meter_attributes",
    ),
    [
        (
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: "some_archaic_unit"},
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.ENERGY,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            },
            {
                EntityStateAttribute.DEVICE_CLASS: None,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: "some_archaic_unit",
            },
        ),
        (
            {},
            {},
            {
                EntityStateAttribute.DEVICE_CLASS: None,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: None,
            },
            {
                EntityStateAttribute.DEVICE_CLASS: None,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: None,
            },
        ),
        (
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.GAS,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            },
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.WATER,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: "some_archaic_unit",
            },
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.GAS,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
            },
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.WATER,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: "some_archaic_unit",
            },
        ),
    ],
)
async def test_device_class(
    hass: HomeAssistant,
    yaml_config,
    config_entry_configs,
    energy_sensor_attributes,
    gas_sensor_attributes,
    energy_meter_attributes,
    gas_meter_attributes,
) -> None:
    """Test utility device_class."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
    else:
        for config_entry_config in config_entry_configs:
            config_entry = MockConfigEntry(
                data={},
                domain=DOMAIN,
                options=config_entry_config,
                title=config_entry_config["name"],
            )
            config_entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()

    entity_id_energy = "sensor.energy"
    entity_id_gas = "sensor.gas"

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

    await hass.async_block_till_done()

    hass.states.async_set(entity_id_energy, 2, energy_sensor_attributes)
    hass.states.async_set(entity_id_gas, 2, gas_sensor_attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_meter")
    assert state is not None
    assert state.state == "0"
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        is SensorStateClass.TOTAL
    )
    for attr, value in energy_meter_attributes.items():
        assert state.attributes.get(attr) == value

    state = hass.states.get("sensor.gas_meter")
    assert state is not None
    assert state.state == "0"
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        is SensorStateClass.TOTAL_INCREASING
    )
    for attr, value in gas_meter_attributes.items():
        assert state.attributes.get(attr) == value


@pytest.mark.parametrize(
    ("source_device_class", "unit", "expected_device_class"),
    [
        pytest.param(
            SensorDeviceClass.MONETARY, "EUR", SensorDeviceClass.MONETARY, id="monetary"
        ),
        pytest.param(SensorDeviceClass.POWER, "W", None, id="power"),
        pytest.param(
            SensorDeviceClass.TEMPERATURE_DELTA,
            "°C",
            SensorDeviceClass.TEMPERATURE_DELTA,
            id="temperature_delta",
        ),
    ],
)
async def test_state_class_without_total_increasing(
    hass: HomeAssistant,
    source_device_class: SensorDeviceClass,
    unit: str,
    expected_device_class: SensorDeviceClass | None,
) -> None:
    """Test a source device class that does not allow total_increasing."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            "utility_meter": {
                "cost_meter": {
                    "source": "sensor.energy_cost",
                }
            }
        },
    )
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    hass.states.async_set(
        "sensor.energy_cost",
        2,
        {
            EntityStateAttribute.DEVICE_CLASS: source_device_class,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: unit,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.cost_meter")
    assert state is not None
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == expected_device_class
    )
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        is SensorStateClass.TOTAL
    )


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "tariffs": [
                            "tariff0",
                            "tariff1",
                            "tariff2",
                            "tariff3",
                            "tariff4",
                        ],
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": [
                    "tariff0",
                    "tariff1",
                    "tariff2",
                    "tariff3",
                    "tariff4",
                ],
            },
        ),
    ],
)
async def test_restore_state(
    hass: HomeAssistant, yaml_config, config_entry_config
) -> None:
    """Test utility sensor restore state."""
    # Home assistant is not runnit yet
    hass.set_state(CoreState.not_running)

    last_reset_1 = "2020-12-21T00:00:00.013073+00:00"
    last_reset_2 = "2020-12-22T00:00:00.013073+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            # sensor.energy_bill_tariff0 is restored as expected, including device
            # class
            (
                State(
                    "sensor.energy_bill_tariff0",
                    "0.1",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: PAUSED,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset_1,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfVolume.CUBIC_METERS,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "0.2",
                    },
                    "native_unit_of_measurement": "gal",
                    "last_reset": last_reset_2,
                    "last_period": "1.3",
                    "last_valid_state": None,
                    "status": "collecting",
                    "input_device_class": "water",
                },
            ),
            # sensor.energy_bill_tariff1 is restored as expected, except device
            # class
            (
                State(
                    "sensor.energy_bill_tariff1",
                    "1.1",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: PAUSED,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset_1,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.MEGA_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "1.2",
                    },
                    "native_unit_of_measurement": "kWh",
                    "last_reset": last_reset_2,
                    "last_period": "1.3",
                    "last_valid_state": None,
                    "status": "paused",
                },
            ),
        ],
    )

    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # restore from cache
    state = hass.states.get("sensor.energy_bill_tariff0")
    assert state.state == "0.2"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
        == last_reset_2
    )
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfVolume.GALLONS
    )
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.WATER
    )

    state = hass.states.get("sensor.energy_bill_tariff1")
    assert state.state == "1.2"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
        == last_reset_2
    )
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.ENERGY
    )

    # utility_meter is loaded, now set sensors according to utility_meter:

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    state = hass.states.get("select.energy_bill")
    assert state.state == "tariff0"

    state = hass.states.get("sensor.energy_bill_tariff0")
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    for entity_id in ("sensor.energy_bill_tariff1",):
        state = hass.states.get(entity_id)
        assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED


@pytest.mark.parametrize(
    "last_valid_state",
    [
        pytest.param(Decimal(0), id="zero"),
        pytest.param(Decimal("12.5"), id="non_zero"),
        pytest.param(None, id="none"),
    ],
)
def test_extra_restore_state_data_roundtrip(last_valid_state: Decimal | None) -> None:
    """Test the extra restore state data survives a roundtrip, including a 0 state."""
    data = UtilitySensorExtraStoredData(
        Decimal(3),
        "kWh",
        Decimal(1),
        dt_util.utcnow(),
        last_valid_state,
        COLLECTING,
        SensorDeviceClass.ENERGY,
    )

    assert UtilitySensorExtraStoredData.from_dict(data.as_dict()) == data


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": [],
            },
        ),
    ],
)
async def test_service_reset_no_tariffs(
    hass: HomeAssistant, yaml_config, config_entry_config
) -> None:
    """Test utility sensor service reset for sensor with no tariffs."""
    # Home assistant is not runnit yet
    hass.state = CoreState.not_running
    last_reset = "2023-10-01T00:00:00+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill",
                    "3",
                    attributes={
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "3",
                    },
                    "native_unit_of_measurement": "kWh",
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": None,
                    "status": "collecting",
                    "input_device_class": "energy",
                },
            ),
        ],
    )

    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state
    assert state.state == "3"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET) == last_reset
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "0"

    now = dt_util.utcnow()
    with freeze_time(now):
        await hass.services.async_call(
            domain=DOMAIN,
            service=UtilityMeterService.RESET,
            service_data={},
            target={"entity_id": "sensor.energy_bill"},
            blocking=True,
        )

        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state
    assert state.state == "0"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
        == now.isoformat()
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "3"


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_configs"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                    },
                    "water_bill": {
                        "source": "sensor.water",
                    },
                },
            },
            None,
        ),
        (
            None,
            [
                {
                    "cycle": "none",
                    "delta_values": False,
                    "name": "Energy bill",
                    "net_consumption": False,
                    "offset": 0,
                    "periodically_resetting": True,
                    "source": "sensor.energy",
                    "tariffs": [],
                },
                {
                    "cycle": "none",
                    "delta_values": False,
                    "name": "Water bill",
                    "net_consumption": False,
                    "offset": 0,
                    "periodically_resetting": True,
                    "source": "sensor.water",
                    "tariffs": [],
                },
            ],
        ),
    ],
)
async def test_service_reset_no_tariffs_correct_with_multi(
    hass: HomeAssistant, yaml_config, config_entry_configs
) -> None:
    """Test complex utility sensor service reset for multiple sensors with no tarrifs.

    See GitHub issue #114864: Service "utility_meter.reset" affects all meters.
    """

    # Home assistant is not runnit yet
    hass.state = CoreState.not_running
    last_reset = "2023-10-01T00:00:00+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill",
                    "3",
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "3",
                    },
                    "native_unit_of_measurement": "kWh",
                    "last_reset": last_reset,
                    "last_period": "0",
                    "status": "collecting",
                },
            ),
            (
                State(
                    "sensor.water_bill",
                    "6",
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "6",
                    },
                    "native_unit_of_measurement": "kWh",
                    "last_reset": last_reset,
                    "last_period": "0",
                    "status": "collecting",
                },
            ),
        ],
    )

    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
    else:
        for entry in config_entry_configs:
            config_entry = MockConfigEntry(
                data={},
                domain=DOMAIN,
                options=entry,
                title=entry["name"],
            )
            config_entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state
    assert state.state == "3"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET) == last_reset
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "0"

    state = hass.states.get("sensor.water_bill")
    assert state
    assert state.state == "6"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET) == last_reset
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "0"

    now = dt_util.utcnow()
    with freeze_time(now):
        await hass.services.async_call(
            domain=DOMAIN,
            service=UtilityMeterService.RESET,
            service_data={},
            target={"entity_id": "sensor.energy_bill"},
            blocking=True,
        )

        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state
    assert state.state == "0"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
        == now.isoformat()
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "3"

    state = hass.states.get("sensor.water_bill")
    assert state
    assert state.state == "6"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET) == last_reset
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "0"


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "net_consumption": True,
                        "source": "sensor.energy",
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": True,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": [],
            },
        ),
    ],
)
async def test_net_consumption(
    hass: HomeAssistant, yaml_config, config_entry_config
) -> None:
    """Test utility sensor state."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
        entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = config_entry_config["source"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

    hass.states.async_set(
        entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            1,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None

    assert state.state == "-1"


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "net_consumption": False,
                        "source": "sensor.energy",
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "source": "sensor.energy",
                "tariffs": [],
            },
        ),
    ],
)
async def test_non_net_consumption(
    hass: HomeAssistant,
    yaml_config,
    config_entry_config,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test utility sensor state."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
        entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = config_entry_config["source"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

    hass.states.async_set(
        entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            1,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            None,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()
    assert "invalid new state " in caplog.text

    state = hass.states.get("sensor.energy_bill")
    assert state is not None

    assert state.state == "0"


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "delta_values": True,
                        "source": "sensor.energy",
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": True,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": [],
            },
        ),
    ],
)
async def test_delta_values(
    hass: HomeAssistant,
    yaml_config,
    config_entry_config,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test utility meter "delta_values" mode."""
    # Home assistant is not runnit yet
    hass.set_state(CoreState.not_running)

    now = dt_util.utcnow()
    with freeze_time(now):
        if yaml_config:
            assert await async_setup_component(hass, DOMAIN, yaml_config)
            await hass.async_block_till_done()
            entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
        else:
            config_entry = MockConfigEntry(
                data={},
                domain=DOMAIN,
                options=config_entry_config,
                title=config_entry_config["name"],
            )
            config_entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()
            entity_id = config_entry_config["source"]

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            1,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            None,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()
    assert "invalid new state from sensor.energy : None" in caplog.text

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
        hass.states.async_set(
            entity_id,
            6,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None

    assert state.state == "10"


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "periodically_resetting": False,
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": False,
                "source": "sensor.energy",
                "tariffs": [],
            },
        ),
    ],
)
async def test_non_periodically_resetting(
    hass: HomeAssistant, yaml_config, config_entry_config
) -> None:
    """Test utility meter "non periodically resetting" mode."""
    # Home assistant is not runnit yet
    hass.set_state(CoreState.not_running)

    now = dt_util.utcnow()
    with freeze_time(now):
        if yaml_config:
            assert await async_setup_component(hass, DOMAIN, yaml_config)
            await hass.async_block_till_done()
            entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
        else:
            config_entry = MockConfigEntry(
                data={},
                domain=DOMAIN,
                options=config_entry_config,
                title=config_entry_config["name"],
                version=2,
            )
            config_entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()
            entity_id = config_entry_config["source"]

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            1,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.state == "2"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "3"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            STATE_UNKNOWN,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.state == "2"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "3"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            6,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.state == "5"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "6"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
        hass.states.async_set(
            entity_id,
            9,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state.state == "8"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "9"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING


@pytest.mark.parametrize(
    ("yaml_config", "config_entry_config"),
    [
        (
            {
                "utility_meter": {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "periodically_resetting": False,
                        "tariffs": ["low", "high"],
                    }
                }
            },
            None,
        ),
        (
            None,
            {
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": False,
                "source": "sensor.energy",
                "tariffs": ["low", "high"],
            },
        ),
    ],
)
async def test_non_periodically_resetting_meter_with_tariffs(
    hass: HomeAssistant, yaml_config, config_entry_config
) -> None:
    """Test test_non_periodically_resetting_meter_with_tariffs."""
    if yaml_config:
        assert await async_setup_component(hass, DOMAIN, yaml_config)
        await hass.async_block_till_done()
        entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options=config_entry_config,
            title=config_entry_config["name"],
            version=2,
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entity_id = config_entry_config["source"]

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

    await hass.async_block_till_done()

    hass.states.async_set(
        entity_id,
        2,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_low")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "2"
    )
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    state = hass.states.get("sensor.energy_bill_high")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        == UnitOfEnergy.KILO_WATT_HOUR
    )

    now = dt_util.utcnow() + timedelta(seconds=10)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_low")
    assert state is not None
    assert state.state == "1"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "3"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    state = hass.states.get("sensor.energy_bill_high")
    assert state is not None
    assert state.state == "0"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: "select.energy_bill", "option": "high"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_low")
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    state = hass.states.get("sensor.energy_bill_high")
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING

    now = dt_util.utcnow() + timedelta(seconds=20)
    with freeze_time(now):
        hass.states.async_set(
            entity_id,
            6,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill_low")
    assert state is not None
    assert state.state == "1"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE)
        == "None"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == PAUSED

    state = hass.states.get("sensor.energy_bill_high")
    assert state is not None
    assert state.state == "3"
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_VALID_STATE) == "6"
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.STATUS) == COLLECTING


def gen_config(cycle, offset=None):
    """Generate configuration."""
    config = {
        "utility_meter": {"energy_bill": {"source": "sensor.energy", "cycle": cycle}}
    }

    if offset:
        config["utility_meter"]["energy_bill"]["offset"] = {
            "days": offset.days,
            "seconds": offset.seconds,
        }
    return config


async def _test_self_reset(
    hass: HomeAssistant, config, start_time, expect_reset=True
) -> None:
    """Test energy sensor self reset."""
    now = dt_util.parse_datetime(start_time)
    with freeze_time(now):
        assert await async_setup_component(hass, DOMAIN, config)
        await hass.async_block_till_done()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        entity_id = config[DOMAIN]["energy_bill"]["source"]

        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            1,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
        )
        await hass.async_block_till_done()

    now += timedelta(seconds=30)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        hass.states.async_set(
            entity_id,
            3,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    now += timedelta(seconds=30)
    with freeze_time(now):
        # Listen for events and check that state in the first event
        # after reset is actually 0, issue #142053
        events = []

        async def handle_energy_bill_event(event):
            events.append(event)

        unsub = async_track_state_change_event(
            hass,
            "sensor.energy_bill",
            handle_energy_bill_event,
        )

        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
        unsub()
        hass.states.async_set(
            entity_id,
            6,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    if expect_reset:
        assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "2"
        assert (
            state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
            == dt_util.as_utc(now).isoformat()
        )  # last_reset is kept in UTC
        assert state.state == "3"
        # In first event state should be 0
        assert len(events) == 2
        assert events[0].data.get("new_state").state == "0"
        assert events[1].data.get("new_state").state == "0"
    else:
        assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "0"
        assert state.state == "5"
        start_time_str = dt_util.parse_datetime(start_time).isoformat()
        assert (
            state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
            == start_time_str
        )

    # Check next day when nothing should happen for weekly,
    # monthly, bimonthly and yearly
    if config["utility_meter"]["energy_bill"].get("cycle") in [
        QUARTER_HOURLY,
        HOURLY,
        DAILY,
    ]:
        now += timedelta(minutes=5)
    else:
        now += timedelta(days=5)
    with freeze_time(now):
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
        hass.states.async_set(
            entity_id,
            10,
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
            force_update=True,
        )
        await hass.async_block_till_done()
    state = hass.states.get("sensor.energy_bill")
    if expect_reset:
        assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "2"
        assert state.state == "7"
    else:
        assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "0"
        assert state.state == "9"


async def test_self_reset_cron_pattern(hass: HomeAssistant) -> None:
    """Test cron pattern reset of meter."""
    config = {
        "utility_meter": {
            "energy_bill": {"source": "sensor.energy", "cron": "0 0 1 * *"}
        }
    }

    await _test_self_reset(hass, config, "2017-01-31T23:59:00.000000+00:00")


async def test_self_reset_quarter_hourly(hass: HomeAssistant) -> None:
    """Test quarter-hourly reset of meter."""
    await _test_self_reset(
        hass, gen_config("quarter-hourly"), "2017-12-31T23:59:00.000000+00:00"
    )


async def test_self_reset_quarter_hourly_first_quarter(hass: HomeAssistant) -> None:
    """Test quarter-hourly reset of meter."""
    await _test_self_reset(
        hass, gen_config("quarter-hourly"), "2017-12-31T23:14:00.000000+00:00"
    )


async def test_self_reset_quarter_hourly_second_quarter(hass: HomeAssistant) -> None:
    """Test quarter-hourly reset of meter."""
    await _test_self_reset(
        hass, gen_config("quarter-hourly"), "2017-12-31T23:29:00.000000+00:00"
    )


async def test_self_reset_quarter_hourly_third_quarter(hass: HomeAssistant) -> None:
    """Test quarter-hourly reset of meter."""
    await _test_self_reset(
        hass, gen_config("quarter-hourly"), "2017-12-31T23:44:00.000000+00:00"
    )


@pytest.mark.parametrize(
    ("offset", "next_reset"),
    [
        pytest.param(timedelta(0), "2024-01-03T13:00:00+00:00", id="no_offset"),
        pytest.param(timedelta(minutes=5), "2024-01-03T13:05:00+00:00", id="5_min"),
        pytest.param(timedelta(minutes=20), "2024-01-03T13:05:00+00:00", id="20_min"),
        pytest.param(timedelta(minutes=50), "2024-01-03T13:05:00+00:00", id="50_min"),
        pytest.param(
            timedelta(hours=1, minutes=35), "2024-01-03T13:05:00+00:00", id="95_min"
        ),
    ],
)
@freeze_time("2024-01-03T12:52:00+00:00")
async def test_quarter_hourly_offset(
    hass: HomeAssistant, offset: timedelta, next_reset: str
) -> None:
    """Test a quarter-hourly meter with an offset of 15 minutes or more resets every quarter."""
    assert await async_setup_component(
        hass, DOMAIN, gen_config("quarter-hourly", offset)
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.NEXT_RESET) == next_reset
    )


async def test_self_reset_hourly(hass: HomeAssistant) -> None:
    """Test hourly reset of meter."""
    await _test_self_reset(
        hass, gen_config("hourly"), "2017-12-31T23:59:00.000000+00:00"
    )


async def test_self_reset_hourly_dst(hass: HomeAssistant) -> None:
    """Test hourly reset of meter in DST change conditions."""

    hass.config.time_zone = "Europe/Lisbon"
    dt_util.set_default_time_zone(dt_util.get_time_zone(hass.config.time_zone))
    await _test_self_reset(
        hass, gen_config("hourly"), "2023-10-29T01:59:00.000000+00:00"
    )


async def test_self_reset_hourly_dst2(hass: HomeAssistant) -> None:
    """Test weekly reset of meter in DST change conditions."""

    hass.config.time_zone = "Europe/Berlin"
    dt_util.set_default_time_zone(dt_util.get_time_zone(hass.config.time_zone))
    await _test_self_reset(
        hass, gen_config("daily"), "2024-10-26T23:59:00.000000+02:00"
    )

    state = hass.states.get("sensor.energy_bill")
    last_reset = dt_util.parse_datetime("2024-10-27T00:00:00.000000+02:00")
    assert (
        dt_util.as_local(
            dt_util.parse_datetime(
                state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET)
            )
        )
        == last_reset
    )

    next_reset = dt_util.parse_datetime("2024-10-28T00:00:00.000000+01:00").isoformat()
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.NEXT_RESET) == next_reset
    )


async def test_tz_changes(hass: HomeAssistant) -> None:
    """Test that a timezone change changes the scheduler."""

    await hass.config.async_update(time_zone="Europe/Prague")

    await _test_self_reset(
        hass, gen_config("daily"), "2024-10-26T23:59:00.000000+02:00"
    )
    state = hass.states.get("sensor.energy_bill")
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.NEXT_RESET)
        == "2024-10-28T00:00:00+01:00"
    )

    await hass.config.async_update(time_zone="Pacific/Fiji")

    state = hass.states.get("sensor.energy_bill")
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.NEXT_RESET)
        != "2024-10-28T00:00:00+01:00"
    )


async def test_next_reset_not_shifted_on_restore(hass: HomeAssistant) -> None:
    """Test that a missed reset fires on restore after entity rename.

    When an entity is restored (e.g. after rename) and a reset was missed,
    the scheduler should catch up from last_reset rather than starting from
    now(), which would skip the missed reset entirely.
    """
    last_reset = "2024-10-27T00:00:00+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill",
                    "3",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: COLLECTING,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "3",
                    },
                    "native_unit_of_measurement": "kWh",
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": "3",
                    "status": "collecting",
                    "input_device_class": "energy",
                },
            ),
        ],
    )

    # Restore at noon on Oct 28 - the Oct 28 midnight reset was missed
    now = dt_util.parse_datetime("2024-10-28T12:00:00+00:00")
    with freeze_time(now):
        assert await async_setup_component(hass, DOMAIN, gen_config("daily"))
        await hass.async_block_till_done()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    # The missed reset should have fired as a catch-up, updating last_reset
    # and recording the previous period value. Without the fix, last_reset
    # stays at the original value because the scheduler starts from now()
    # and skips the missed period entirely.
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.LAST_RESET) != last_reset
    )
    assert state.attributes.get(UtilityMeterEntityStateAttribute.LAST_PERIOD) == "3"
    assert state.state == "0"


async def test_self_reset_daily(hass: HomeAssistant) -> None:
    """Test daily reset of meter."""
    await _test_self_reset(
        hass, gen_config("daily"), "2017-12-31T23:59:00.000000+00:00"
    )


async def test_self_reset_weekly(hass: HomeAssistant) -> None:
    """Test weekly reset of meter."""
    await _test_self_reset(
        hass, gen_config("weekly"), "2017-12-31T23:59:00.000000+00:00"
    )


@pytest.mark.parametrize(
    ("offset", "next_reset"),
    [
        pytest.param(timedelta(0), "2024-01-08T00:00:00+00:00", id="no_offset"),
        pytest.param(timedelta(days=6), "2024-01-07T00:00:00+00:00", id="6_days"),
        pytest.param(timedelta(days=7), "2024-01-08T00:00:00+00:00", id="7_days"),
        pytest.param(
            timedelta(days=8, hours=2), "2024-01-09T02:00:00+00:00", id="8_days"
        ),
        pytest.param(
            timedelta(days=27, hours=23, minutes=59),
            "2024-01-07T23:59:00+00:00",
            id="27_days",
        ),
    ],
)
@freeze_time("2024-01-03T12:00:00+00:00")
async def test_weekly_offset(
    hass: HomeAssistant, offset: timedelta, next_reset: str
) -> None:
    """Test a weekly meter with an offset of a week or more still resets weekly."""
    assert await async_setup_component(hass, DOMAIN, gen_config("weekly", offset))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert (
        state.attributes.get(UtilityMeterEntityStateAttribute.NEXT_RESET) == next_reset
    )


async def test_self_reset_monthly(hass: HomeAssistant) -> None:
    """Test monthly reset of meter."""
    await _test_self_reset(
        hass, gen_config("monthly"), "2017-12-31T23:59:00.000000+00:00"
    )


async def test_self_reset_bimonthly(hass: HomeAssistant) -> None:
    """Test bimonthly reset of meter occurs on even months."""
    await _test_self_reset(
        hass, gen_config("bimonthly"), "2017-12-31T23:59:00.000000+00:00"
    )


async def test_self_no_reset_bimonthly(hass: HomeAssistant) -> None:
    """Test bimonthly reset of meter does not occur on odd months."""
    await _test_self_reset(
        hass,
        gen_config("bimonthly"),
        "2018-01-01T23:59:00.000000+00:00",
        expect_reset=False,
    )


async def test_self_reset_quarterly(hass: HomeAssistant) -> None:
    """Test quarterly reset of meter."""
    await _test_self_reset(
        hass, gen_config("quarterly"), "2017-03-31T23:59:00.000000+00:00"
    )


async def test_self_reset_yearly(hass: HomeAssistant) -> None:
    """Test yearly reset of meter."""
    await _test_self_reset(
        hass, gen_config("yearly"), "2017-12-31T23:59:00.000000+00:00"
    )


async def test_self_no_reset_yearly(hass: HomeAssistant) -> None:
    """Test yearly reset of meter does not occur after 1st January."""
    await _test_self_reset(
        hass,
        gen_config("yearly"),
        "2018-01-01T23:59:00.000000+00:00",
        expect_reset=False,
    )


async def test_reset_yearly_offset(hass: HomeAssistant) -> None:
    """Test yearly reset of meter."""
    await _test_self_reset(
        hass,
        gen_config("yearly", timedelta(days=1, minutes=10)),
        "2018-01-02T00:09:00.000000+00:00",
    )


async def test_no_reset_yearly_offset(hass: HomeAssistant) -> None:
    """Test yearly reset of meter."""
    await _test_self_reset(
        hass,
        gen_config("yearly", timedelta(27)),
        "2018-04-29T23:59:00.000000+00:00",
        expect_reset=False,
    )


async def test_bad_offset(hass: HomeAssistant) -> None:
    """Test bad offset of meter."""
    assert not await async_setup_component(
        hass, DOMAIN, gen_config("monthly", timedelta(days=31))
    )


def test_calculate_adjustment_invalid_new_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test calculate_adjustment returns None if the new state is invalid."""
    mock_sensor = UtilityMeterSensor(
        cron_pattern=None,
        delta_values=False,
        meter_offset=DEFAULT_OFFSET,
        meter_type=DAILY,
        name="Test utility meter",
        net_consumption=False,
        parent_meter="sensor.test",
        periodically_resetting=True,
        sensor_always_available=False,
        unique_id="test_utility_meter",
        source_entity="sensor.test",
        tariff=None,
        tariff_entity=None,
    )

    new_state: State = State(entity_id="sensor.test", state="unknown")
    assert mock_sensor.calculate_adjustment(None, new_state) is None
    assert "Invalid state unknown" in caplog.text


async def test_unit_of_measurement_missing_invalid_new_state(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test suggestion is created when new_state has no unit_of_measurement."""
    yaml_config = {
        "utility_meter": {
            "energy_bill": {
                "source": "sensor.energy",
            }
        }
    }
    source_entity_id = yaml_config[DOMAIN]["energy_bill"]["source"]

    assert await async_setup_component(hass, DOMAIN, yaml_config)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    hass.states.async_set(
        source_entity_id, 4, {EntityStateAttribute.UNIT_OF_MEASUREMENT: None}
    )

    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    assert state.state == "0"
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) is None
    assert (
        f"Source sensor {source_entity_id} has no unit of measurement." in caplog.text
    )


async def test_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test for source entity device for Utility Meter."""
    source_config_entry = MockConfigEntry()
    source_config_entry.add_to_hass(hass)
    source_device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("sensor", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    source_entity = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "source",
        config_entry=source_config_entry,
        device_id=source_device_entry.id,
    )
    await hass.async_block_till_done()
    assert entity_registry.async_get(source_entity.entity_id) is not None

    utility_meter_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "Energy",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": source_entity.entity_id,
            "tariffs": ["peak", "offpeak"],
        },
        title="Energy",
    )

    utility_meter_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(utility_meter_config_entry.entry_id)
    await hass.async_block_till_done()

    utility_meter_entity = entity_registry.async_get("sensor.mock_title_energy_peak")
    assert utility_meter_entity is not None
    assert utility_meter_entity.device_id == source_entity.device_id

    utility_meter_entity = entity_registry.async_get("sensor.mock_title_energy_offpeak")
    assert utility_meter_entity is not None
    assert utility_meter_entity.device_id == source_entity.device_id

    utility_meter_no_tariffs_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "monthly",
            "delta_values": False,
            "name": "Energy",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": source_entity.entity_id,
            "tariffs": [],
        },
        title="Energy",
    )

    utility_meter_no_tariffs_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(
        utility_meter_no_tariffs_config_entry.entry_id
    )
    await hass.async_block_till_done()

    utility_meter_no_tariffs_entity = entity_registry.async_get(
        "sensor.mock_title_energy"
    )
    assert utility_meter_no_tariffs_entity is not None
    assert utility_meter_no_tariffs_entity.device_id == source_entity.device_id


async def test_device_id_yaml(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no device is set for a YAML-configured Utility Meter."""
    source_config_entry = MockConfigEntry()
    source_config_entry.add_to_hass(hass)
    source_device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("sensor", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    entity_registry.async_get_or_create(
        "sensor",
        "test",
        "source",
        config_entry=source_config_entry,
        device_id=source_device_entry.id,
    )
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "energy_bill": {
                    "source": "sensor.test_source",
                    "unique_id": "utility_meter_yaml",
                }
            }
        },
    )
    await hass.async_block_till_done()

    utility_meter_entity = entity_registry.async_get("sensor.energy_bill")
    assert utility_meter_entity is not None
    assert utility_meter_entity.device_id is None
    assert "attempts to attach a device to an entity" not in caplog.text


@pytest.mark.parametrize("use_yaml", [True, False])
@pytest.mark.parametrize("always_available", [False, True])
@pytest.mark.parametrize("periodically_resetting", [True, False])
@pytest.mark.parametrize("source_unavailable_before_setup", [True, False])
async def test_restore_unavailable_source_at_startup(
    hass: HomeAssistant,
    use_yaml: bool,
    always_available: bool,
    periodically_resetting: bool,
    source_unavailable_before_setup: bool,
) -> None:
    """Test restored utility meter reflects unavailable source at startup."""
    hass.set_state(CoreState.not_running)
    last_reset = "2026-12-01T00:00:00+00:00"

    if source_unavailable_before_setup:
        hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill",
                    "2175",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: COLLECTING,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "2175",
                    },
                    "native_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": "500",
                    "status": COLLECTING,
                    "input_device_class": SensorDeviceClass.ENERGY,
                },
            ),
        ],
    )

    if use_yaml:
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                DOMAIN: {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "always_available": always_available,
                        "periodically_resetting": periodically_resetting,
                    }
                }
            },
        )
        await hass.async_block_till_done()
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options={
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": periodically_resetting,
                "source": "sensor.energy",
                "tariffs": [],
                "always_available": always_available,
            },
            title="Energy bill",
            version=2,
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    if source_unavailable_before_setup:
        pre_start_state = hass.states.get("sensor.energy_bill")
        assert pre_start_state is not None
        assert pre_start_state.state == (
            "2175" if always_available else STATE_UNAVAILABLE
        )
    else:
        hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    if always_available:
        assert state.state == "2175"
    else:
        assert state.state == STATE_UNAVAILABLE

    hass.states.async_set(
        "sensor.energy",
        "700",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_bill")
    assert state is not None
    expected = "2175" if periodically_resetting else "2375"
    assert state.state == expected


@pytest.mark.parametrize("use_yaml", [True, False])
async def test_restore_unavailable_source_at_startup_with_tariffs(
    hass: HomeAssistant,
    use_yaml: bool,
) -> None:
    """Test tariffed utility meter reflects source availability at startup and recovery."""
    hass.set_state(CoreState.not_running)
    last_reset = "2026-12-01T00:00:00+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill_onpeak",
                    "2175",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: COLLECTING,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "2175",
                    },
                    "native_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": "500",
                    "status": COLLECTING,
                    "input_device_class": SensorDeviceClass.ENERGY,
                },
            ),
            (
                State(
                    "sensor.energy_bill_offpeak",
                    "1000",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: PAUSED,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "1000",
                    },
                    "native_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": "500",
                    "status": PAUSED,
                    "input_device_class": SensorDeviceClass.ENERGY,
                },
            ),
        ],
    )

    if use_yaml:
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                DOMAIN: {
                    "energy_bill": {
                        "source": "sensor.energy",
                        "tariffs": ["onpeak", "offpeak"],
                        "always_available": False,
                    }
                }
            },
        )
        await hass.async_block_till_done()
    else:
        config_entry = MockConfigEntry(
            data={},
            domain=DOMAIN,
            options={
                "cycle": "none",
                "delta_values": False,
                "name": "Energy bill",
                "net_consumption": False,
                "offset": 0,
                "periodically_resetting": True,
                "source": "sensor.energy",
                "tariffs": ["onpeak", "offpeak"],
                "always_available": False,
            },
            title="Energy bill",
            version=2,
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == STATE_UNAVAILABLE

    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == STATE_UNAVAILABLE

    # Switching to offpeak while source is still unavailable keeps both unavailable
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.energy_bill", "option": "offpeak"},
        blocking=True,
    )
    await hass.async_block_till_done()

    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == STATE_UNAVAILABLE

    # Source recovers while offpeak is active: both active and paused tariffs recover
    hass.states.async_set(
        "sensor.energy",
        "700",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == "1000"

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == "2175"

    # Runtime outage propagates to paused sibling tariff as well
    hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == STATE_UNAVAILABLE

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == STATE_UNAVAILABLE

    # Recovery from unavailable to unknown updates both active and paused tariffs
    hass.states.async_set("sensor.energy", STATE_UNKNOWN)
    await hass.async_block_till_done()

    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == "1000"

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == "2175"


async def test_unavailable_source_with_disabled_tariff_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test source outage and recovery when a sibling tariff sensor is disabled."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "none",
            "delta_values": False,
            "name": "Energy bill",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": False,
            "source": "sensor.energy",
            "tariffs": ["onpeak", "offpeak"],
            "always_available": False,
        },
        title="Energy bill",
        version=2,
    )
    config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_offpeak",
        config_entry=config_entry,
        suggested_object_id="energy_bill_offpeak",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(
        "sensor.energy",
        "500",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == "0"
    assert hass.states.get("sensor.energy_bill_offpeak") is None

    hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == STATE_UNAVAILABLE

    hass.states.async_set(
        "sensor.energy",
        "700",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == "200"


async def test_restore_unavailable_source_missing_tariff_entity_at_startup(
    hass: HomeAssistant,
) -> None:
    """Test startup availability sync when tariff select entity is missing at start."""
    hass.set_state(CoreState.not_running)
    last_reset = "2026-12-01T00:00:00+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill_onpeak",
                    "2175",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: COLLECTING,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "2175",
                    },
                    "native_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": "500",
                    "status": COLLECTING,
                    "input_device_class": SensorDeviceClass.ENERGY,
                },
            ),
        ],
    )

    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "energy_bill": {
                    "source": "sensor.energy",
                    "tariffs": ["onpeak", "offpeak"],
                    "always_available": False,
                }
            }
        },
    )
    await hass.async_block_till_done()

    hass.states.async_remove("select.energy_bill")
    hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == STATE_UNAVAILABLE

    # Restored collecting tariff (async_noop placeholder) still recovers when source returns
    hass.states.async_set(
        "sensor.energy",
        "700",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    onpeak_state = hass.states.get("sensor.energy_bill_onpeak")
    assert onpeak_state is not None
    assert onpeak_state.state == "2175"


async def test_restore_unavailable_source_selected_tariff_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test enabled paused tariff recovers when the selected tariff sensor is disabled."""
    hass.set_state(CoreState.not_running)
    last_reset = "2026-12-01T00:00:00+00:00"

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    "sensor.energy_bill_offpeak",
                    "1000",
                    attributes={
                        UtilityMeterEntityStateAttribute.STATUS: PAUSED,
                        UtilityMeterEntityStateAttribute.LAST_RESET: last_reset,
                        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR,
                    },
                ),
                {
                    "native_value": {
                        "__type": "<class 'decimal.Decimal'>",
                        "decimal_str": "1000",
                    },
                    "native_unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                    "last_reset": last_reset,
                    "last_period": "0",
                    "last_valid_state": "500",
                    "status": PAUSED,
                    "input_device_class": SensorDeviceClass.ENERGY,
                },
            ),
        ],
    )

    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "cycle": "none",
            "delta_values": False,
            "name": "Energy bill",
            "net_consumption": False,
            "offset": 0,
            "periodically_resetting": True,
            "source": "sensor.energy",
            "tariffs": ["onpeak", "offpeak"],
            "always_available": False,
        },
        title="Energy bill",
        version=2,
    )
    config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_onpeak",
        config_entry=config_entry,
        suggested_object_id="energy_bill_onpeak",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set("sensor.energy", STATE_UNAVAILABLE)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.energy_bill_onpeak") is None
    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == STATE_UNAVAILABLE

    hass.states.async_set(
        "sensor.energy",
        "700",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfEnergy.KILO_WATT_HOUR},
    )
    await hass.async_block_till_done()

    offpeak_state = hass.states.get("sensor.energy_bill_offpeak")
    assert offpeak_state is not None
    assert offpeak_state.state == "1000"
