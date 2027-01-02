"""The tests for the MoldIndicator sensor."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import sensor
from homeassistant.components.mold_indicator.const import (
    CONF_CALIBRATION_FACTOR,
    CONF_INDOOR_HUMIDITY,
    CONF_INDOOR_TEMP,
    CONF_OUTDOOR_TEMP,
    DEFAULT_NAME,
    DOMAIN,
    MoldIndicatorEntityStateAttribute,
)
from homeassistant.const import (
    CONF_NAME,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCapabilityAttribute,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
def init_sensors_fixture(hass: HomeAssistant) -> None:
    """Set up things to be run when tests are started."""
    hass.states.async_set(
        "test.indoortemp",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.outdoortemp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.indoorhumidity",
        "50",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )


async def test_setup(hass: HomeAssistant) -> None:
    """Test the mold indicator sensor setup."""
    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.attributes.get("unit_of_measurement") == PERCENTAGE


async def test_device_id_yaml(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no device is set for a YAML-configured MoldIndicator."""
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
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "sensor.test_source",
                "calibration_factor": 2.0,
                "unique_id": "mold_indicator_yaml",
            }
        },
    )
    await hass.async_block_till_done()

    mold_indicator_entity = entity_registry.async_get("sensor.mold_indicator")
    assert mold_indicator_entity is not None
    assert mold_indicator_entity.device_id is None
    assert "attempts to attach a device to an entity" not in caplog.text


async def test_setup_from_config_entry(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """Test the mold indicator sensor setup from a config entry."""

    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.attributes.get("unit_of_measurement") == PERCENTAGE


async def test_setup_from_config_entry_with_registry_ids(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test sources stored as entity registry IDs are resolved to entity IDs."""
    indoor_humidity = entity_registry.async_get_or_create(
        "sensor", "test", "indoor_humidity", suggested_object_id="indoor_humidity"
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_NAME: DEFAULT_NAME,
            CONF_INDOOR_TEMP: "sensor.indoor_temp",
            CONF_INDOOR_HUMIDITY: indoor_humidity.id,
            CONF_OUTDOOR_TEMP: "sensor.outdoor_temp",
            CONF_CALIBRATION_FACTOR: 2.0,
        },
        title=DEFAULT_NAME,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(
        "sensor.indoor_temp",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "sensor.outdoor_temp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "sensor.indoor_humidity",
        "50",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.mold_indicator").state != STATE_UNAVAILABLE
    entity_entry = entity_registry.async_get("sensor.mold_indicator")
    assert entity_entry.capabilities[EntityCapabilityAttribute.SOURCE_ENTITIES] == [
        "sensor.indoor_temp",
        "sensor.outdoor_temp",
        "sensor.indoor_humidity",
    ]


async def test_invalidcalib(hass: HomeAssistant) -> None:
    """Test invalid sensor values."""
    hass.states.async_set(
        "test.indoortemp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.outdoortemp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.indoorhumidity",
        "0",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )

    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 0,
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )


async def test_invalidhum(hass: HomeAssistant) -> None:
    """Test invalid sensor values."""
    hass.states.async_set(
        "test.indoortemp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.outdoortemp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.indoorhumidity",
        "-1",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )

    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )

    hass.states.async_set(
        "test.indoorhumidity",
        "A",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )

    hass.states.async_set(
        "test.indoorhumidity",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )


async def test_calculation(hass: HomeAssistant) -> None:
    """Test the mold indicator internal calculations."""
    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind

    # assert dewpoint
    dewpoint = moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT)
    assert dewpoint
    assert dewpoint > 9.2
    assert dewpoint < 9.3

    # assert temperature estimation
    esttemp = moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP)
    assert esttemp
    assert esttemp > 14.9
    assert esttemp < 15.1

    # assert mold indicator value
    state = moldind.state
    assert state
    assert state == "68"


async def test_unknown_sensor(hass: HomeAssistant) -> None:
    """Test the sensor_changed function."""
    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "test.indoortemp",
        STATE_UNKNOWN,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )

    hass.states.async_set(
        "test.indoortemp",
        "30",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.outdoortemp",
        STATE_UNKNOWN,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )

    hass.states.async_set(
        "test.outdoortemp",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.indoorhumidity",
        STATE_UNKNOWN,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )

    hass.states.async_set(
        "test.indoorhumidity",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == "23"

    dewpoint = moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT)
    assert dewpoint
    assert dewpoint > 4.5
    assert dewpoint < 4.6

    esttemp = moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP)
    assert esttemp
    assert esttemp == 27.5


async def test_sensor_changed(hass: HomeAssistant) -> None:
    """Test the sensor_changed function."""
    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    hass.states.async_set(
        "test.indoortemp",
        "30",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mold_indicator").state == "90"

    hass.states.async_set(
        "test.outdoortemp",
        "25",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mold_indicator").state == "57"

    hass.states.async_set(
        "test.indoorhumidity",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mold_indicator").state == "23"


@pytest.mark.parametrize("new_state", [STATE_UNAVAILABLE, STATE_UNKNOWN])
async def test_unavailable_sensor_recovery(hass: HomeAssistant, new_state: str) -> None:
    """Test recovery when sensor becomes unavailable then available."""
    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # Initial state should be valid
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == "68"

    # Set indoor temp to unavailable
    hass.states.async_set(
        "test.indoortemp",
        new_state,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE
    assert moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is None
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP) is None
    )

    # Recover by setting a valid value - should immediately work
    hass.states.async_set(
        "test.indoortemp",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == "68"
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is not None
    )
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP)
        is not None
    )


async def test_all_sensors_unavailable_recovery(hass: HomeAssistant) -> None:
    """Test recovery when all sensors become unavailable and then available again."""
    assert await async_setup_component(
        hass,
        sensor.DOMAIN,
        {
            "sensor": {
                "platform": "mold_indicator",
                "indoor_temp_sensor": "test.indoortemp",
                "outdoor_temp_sensor": "test.outdoortemp",
                "indoor_humidity_sensor": "test.indoorhumidity",
                "calibration_factor": 2.0,
            }
        },
    )
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # Initial state should be valid
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == "68"

    # Set all sensors to unavailable
    hass.states.async_set(
        "test.indoortemp",
        STATE_UNAVAILABLE,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.outdoortemp",
        STATE_UNAVAILABLE,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    hass.states.async_set(
        "test.indoorhumidity",
        STATE_UNAVAILABLE,
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE

    # Recover all sensors one by one
    hass.states.async_set(
        "test.indoortemp",
        "20",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE  # Still unavailable, needs all sensors

    hass.states.async_set(
        "test.outdoortemp",
        "10",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == STATE_UNAVAILABLE  # Still unavailable, needs humidity

    hass.states.async_set(
        "test.indoorhumidity",
        "50",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    moldind = hass.states.get("sensor.mold_indicator")
    assert moldind
    assert moldind.state == "68"  # Now should recover fully
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.DEWPOINT) is not None
    )
    assert (
        moldind.attributes.get(MoldIndicatorEntityStateAttribute.CRITICAL_TEMP)
        is not None
    )
