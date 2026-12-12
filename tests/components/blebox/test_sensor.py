"""Blebox sensors tests."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
from unittest.mock import AsyncMock, Mock, PropertyMock

import blebox_uniapi
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.blebox.const import CO2_LEVEL, DOMAIN, OPEN_STATUS
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfDensity,
    UnitOfLength,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .conftest import (
    async_setup_config_entry,
    async_setup_entities,
    async_setup_entity,
    mock_feature,
    mock_only_feature,
    setup_multi_feature_product,
)

TANK_FILL_LEVEL_UNIQUE_ID = "BleBox-multiSensor-1afe34db9437-fillLevel_2"
PROBE_ISSUE_ID = f"probe_not_configured_{TANK_FILL_LEVEL_UNIQUE_ID}"


@pytest.fixture(name="airsensor")
def airsensor_fixture():
    """Return a default AirQuality sensor mock."""
    feature = mock_feature(
        "sensors",
        blebox_uniapi.sensor.AirQuality,
        unique_id="BleBox-airSensor-1afe34db9437-0.air",
        full_name="airSensor-0.air",
        device_class="pm1",
        unit="concentration_of_mp",
        native_value=None,
        index=None,
    )
    type(feature).name = PropertyMock(return_value=None)
    product = feature.product
    type(product).name = PropertyMock(return_value="My air sensor")
    type(product).model = PropertyMock(return_value="airSensor")
    type(product).product = PropertyMock(return_value="airSensor")
    return (feature, "sensor.my_air_sensor_pm1")


@pytest.fixture(name="tempsensor")
def tempsensor_fixture():
    """Return a default Temperature sensor mock."""
    feature = mock_feature(
        "sensors",
        blebox_uniapi.sensor.Temperature,
        unique_id="BleBox-tempSensor-1afe34db9437-0.temperature",
        full_name="tempSensor-0.temperature",
        device_class="temperature",
        unit="celsius",
        current=None,
        native_value=None,
        index=None,
    )
    type(feature).name = PropertyMock(return_value=None)
    product = feature.product
    type(product).name = PropertyMock(return_value="My temperature sensor")
    type(product).model = PropertyMock(return_value="tempSensor")
    type(product).product = PropertyMock(return_value="tempSensor")
    return (feature, "sensor.my_temperature_sensor_temperature")


async def test_init(
    tempsensor, hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test sensor default state."""

    _, entity_id = tempsensor
    entry = await async_setup_entity(hass, entity_id)
    assert entry.unique_id == "BleBox-tempSensor-1afe34db9437-0.temperature"

    state = hass.states.get(entity_id)
    assert state.name == "My temperature sensor Temperature"

    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert state.state == STATE_UNKNOWN

    device = device_registry.async_get(entry.device_id)

    assert device.name == "My temperature sensor"
    assert device.identifiers == {("blebox", "abcd0123ef5678")}
    assert device.manufacturer == "BleBox"
    assert device.model == "tempSensor"
    assert device.sw_version == "1.23"


async def test_update(tempsensor, hass: HomeAssistant) -> None:
    """Test sensor update."""

    feature_mock, entity_id = tempsensor

    feature_mock.native_value = 25.18
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert state.state == "25.18"


async def test_update_failure(
    tempsensor,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that update failures cause config entry setup retry."""

    caplog.set_level(logging.ERROR)

    feature_mock, _entity_id = tempsensor
    feature_mock.product.async_update_data = AsyncMock(
        side_effect=blebox_uniapi.error.ClientError
    )

    await async_setup_config_entry(hass, config_entry)

    feature_mock.product.async_update_data.assert_called()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_update_with_error_state_is_unavailable(
    hass: HomeAssistant, tempsensor: tuple[Mock, str]
) -> None:
    """A sensor reporting an error state must become unavailable."""

    feature_mock, entity_id = tempsensor
    feature_mock.is_error = True
    feature_mock.native_value = None
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNAVAILABLE


async def test_update_recovers_after_error_state_clears(
    hass: HomeAssistant,
    tempsensor: tuple[Mock, str],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Entity becomes available again once the sensor reports a valid state."""

    feature_mock, entity_id = tempsensor
    feature_mock.is_error = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    feature_mock.is_error = False
    feature_mock.native_value = 21.5
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state.state == "21.5"


@pytest.fixture(name="tank_fill_level")
def tank_fill_level_fixture() -> tuple[Mock, str]:
    """Return a tankSensor fill level sensor mock."""
    feature = mock_feature(
        "sensors",
        blebox_uniapi.sensor.GenericSensor,
        unique_id=TANK_FILL_LEVEL_UNIQUE_ID,
        device_class="fillLevel",
        unit="percentage",
        native_value=20.5,
        sensor_id=2,
        index=2,
    )
    type(feature).name = PropertyMock(return_value=None)
    product = feature.product
    type(product).name = PropertyMock(return_value="My tankSensor")
    type(product).type = PropertyMock(return_value="multiSensor")
    type(product).model = PropertyMock(return_value="multiSensor")
    type(product).product = PropertyMock(return_value="tankSensor")
    return (feature, "sensor.my_tanksensor_fill_level")


async def test_probe_not_configured_issue(
    hass: HomeAssistant,
    tank_fill_level: tuple[Mock, str],
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unconfigured probe raises a repair issue that clears once configured."""

    feature_mock, entity_id = tank_fill_level
    feature_mock.is_error = True
    feature_mock.needs_configuration = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    issue = issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID)
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id
    assert issue.translation_key == "probe_not_configured"
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {
        "device_name": "My tankSensor",
        "sensor_name": "Fill level",
    }

    feature_mock.is_error = False
    feature_mock.needs_configuration = False
    feature_mock.native_value = 20.5
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "20.5"
    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is None


async def test_sensor_error_does_not_create_probe_issue(
    hass: HomeAssistant,
    tank_fill_level: tuple[Mock, str],
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A regular sensor error makes the entity unavailable without a repair issue."""

    feature_mock, entity_id = tank_fill_level
    feature_mock.is_error = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is None


async def test_probe_not_configured_issue_removed_with_entry(
    hass: HomeAssistant,
    tank_fill_level: tuple[Mock, str],
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Removing the config entry deletes the probe repair issue."""

    feature_mock, _entity_id = tank_fill_level
    feature_mock.is_error = True
    feature_mock.needs_configuration = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)
    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is not None

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is None


async def _async_reload(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()


async def _async_disable_and_enable_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    await hass.config_entries.async_set_disabled_by(
        config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    await hass.config_entries.async_set_disabled_by(config_entry.entry_id, None)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "unload_and_load",
    [
        pytest.param(_async_reload, id="reload"),
        pytest.param(_async_disable_and_enable_entry, id="entry_disable_enable"),
    ],
)
async def test_probe_not_configured_issue_ignore_survives_unload(
    hass: HomeAssistant,
    tank_fill_level: tuple[Mock, str],
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    unload_and_load: Callable[[HomeAssistant, MockConfigEntry], Awaitable[None]],
) -> None:
    """Unloading and loading the config entry keeps the ignored probe issue."""

    feature_mock, _entity_id = tank_fill_level
    feature_mock.is_error = True
    feature_mock.needs_configuration = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)
    ir.async_ignore_issue(hass, DOMAIN, PROBE_ISSUE_ID, True)

    await unload_and_load(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    issue = issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None


async def _async_disable_entity(
    hass: HomeAssistant, config_entry: MockConfigEntry, entity_id: str
) -> None:
    er.async_get(hass).async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )


async def _async_disable_device(
    hass: HomeAssistant, config_entry: MockConfigEntry, entity_id: str
) -> None:
    device_id = er.async_get(hass).async_get(entity_id).device_id
    dr.async_get(hass).async_update_device(
        device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )


async def _async_remove_entity(
    hass: HomeAssistant, config_entry: MockConfigEntry, entity_id: str
) -> None:
    er.async_get(hass).async_remove(entity_id)


async def _async_remove_feature(
    hass: HomeAssistant, config_entry: MockConfigEntry, entity_id: str
) -> None:
    type(config_entry.runtime_data.box).features = PropertyMock(
        return_value={"sensors": []}
    )
    await _async_reload(hass, config_entry)


@pytest.mark.parametrize(
    "remove_entity",
    [
        pytest.param(_async_disable_entity, id="entity_disabled"),
        pytest.param(_async_disable_device, id="device_disabled"),
        pytest.param(_async_remove_entity, id="entity_removed"),
        pytest.param(_async_remove_feature, id="feature_removed"),
    ],
)
async def test_probe_not_configured_issue_removed_with_entity(
    hass: HomeAssistant,
    tank_fill_level: tuple[Mock, str],
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    remove_entity: Callable[[HomeAssistant, MockConfigEntry, str], Awaitable[None]],
) -> None:
    """Disabling or removing the entity deletes the probe repair issue."""

    feature_mock, entity_id = tank_fill_level
    feature_mock.is_error = True
    feature_mock.needs_configuration = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)
    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is not None

    await remove_entity(hass, config_entry, entity_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is None


@pytest.mark.parametrize(
    "disable_entity",
    [
        pytest.param(_async_disable_entity, id="entity_disabled"),
        pytest.param(_async_disable_device, id="device_disabled"),
    ],
)
async def test_probe_not_configured_issue_removed_when_disabled_while_unloaded(
    hass: HomeAssistant,
    tank_fill_level: tuple[Mock, str],
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    disable_entity: Callable[[HomeAssistant, MockConfigEntry, str], Awaitable[None]],
) -> None:
    """Disabling the entity while the config entry is disabled deletes the issue."""

    feature_mock, entity_id = tank_fill_level
    feature_mock.is_error = True
    feature_mock.needs_configuration = True
    feature_mock.native_value = None
    await async_setup_config_entry(hass, config_entry)
    await hass.config_entries.async_set_disabled_by(
        config_entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is not None

    await disable_entity(hass, config_entry, entity_id)
    await hass.config_entries.async_set_disabled_by(config_entry.entry_id, None)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(entity_id).disabled
    assert issue_registry.async_get_issue(DOMAIN, PROBE_ISSUE_ID) is None


async def test_airsensor_init(
    airsensor, hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test airSensor default state."""

    _, entity_id = airsensor
    entry = await async_setup_entity(hass, entity_id)
    assert entry.unique_id == "BleBox-airSensor-1afe34db9437-0.air"

    state = hass.states.get(entity_id)
    assert state.name == "My air sensor PM1"

    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.PM1
    assert state.state == STATE_UNKNOWN

    device = device_registry.async_get(entry.device_id)

    assert device.name == "My air sensor"
    assert device.identifiers == {("blebox", "abcd0123ef5678")}
    assert device.manufacturer == "BleBox"
    assert device.model == "airSensor"
    assert device.sw_version == "1.23"


async def test_multi_sensor_single_has_no_channel_suffix(
    hass: HomeAssistant,
) -> None:
    """Test that a single indexed sensor shows no channel suffix."""
    feature = mock_feature(
        "sensors",
        blebox_uniapi.sensor.GenericSensor,
        unique_id="BleBox-smartMeter-aabbcc-voltage_0",
        full_name="smartMeter-voltage_0",
        device_class="voltage",
        unit="volt",
        native_value=None,
        sensor_id=0,
        index=0,
    )
    type(feature).name = PropertyMock(return_value=None)
    product = feature.product
    type(product).name = PropertyMock(return_value="My smart meter")
    type(product).model = PropertyMock(return_value="smartMeter")
    type(product).product = PropertyMock(return_value="smartMeter")

    await async_setup_entity(hass, "sensor.my_smart_meter_voltage")
    state = hass.states.get("sensor.my_smart_meter_voltage")
    assert state.name == "My smart meter Voltage"


async def test_multi_sensor_multiple_have_channel_suffix(
    hass: HomeAssistant,
) -> None:
    """Test SmartMeter-like device: index=0 (summary) has no suffix, index=1-3 (phases) get phase number suffix."""
    features = [
        mock_only_feature(
            blebox_uniapi.sensor.GenericSensor,
            unique_id=f"BleBox-smartMeter-aabbcc-voltage_{i}",
            full_name=f"smartMeter-voltage_{i}",
            device_class="voltage",
            unit="volt",
            native_value=None,
            sensor_id=i,
            index=i,
        )
        for i in range(4)
    ]

    setup_multi_feature_product("sensors", features, "My smart meter", "smartMeter")

    entity_ids = [
        "sensor.my_smart_meter_voltage",
        "sensor.my_smart_meter_voltage_1",
        "sensor.my_smart_meter_voltage_2",
        "sensor.my_smart_meter_voltage_3",
    ]
    await async_setup_entities(hass, entity_ids)

    assert hass.states.get(entity_ids[0]).name == "My smart meter Voltage"
    assert hass.states.get(entity_ids[1]).name == "My smart meter Voltage 1"
    assert hass.states.get(entity_ids[2]).name == "My smart meter Voltage 2"
    assert hass.states.get(entity_ids[3]).name == "My smart meter Voltage 3"


async def test_sensor_error_does_not_affect_sibling_sensors(
    hass: HomeAssistant,
) -> None:
    """A single errored sensor must not make sibling sensors unavailable."""
    ok_feature = mock_only_feature(
        blebox_uniapi.sensor.GenericSensor,
        unique_id="BleBox-multiSensor-aabbcc-humidity_0",
        full_name="multiSensor-humidity_0",
        device_class="humidity",
        unit="percentage",
        native_value=42,
        sensor_id=0,
        index=0,
    )
    error_feature = mock_only_feature(
        blebox_uniapi.sensor.Temperature,
        unique_id="BleBox-multiSensor-aabbcc-temperature_1",
        full_name="multiSensor-temperature_1",
        device_class="temperature",
        unit="celsius",
        current=None,
        native_value=None,
        is_error=True,
        sensor_id=1,
        index=1,
    )
    setup_multi_feature_product(
        "sensors", [ok_feature, error_feature], "My multi sensor", "multiSensor"
    )

    ok_entity_id = "sensor.my_multi_sensor_humidity"
    error_entity_id = "sensor.my_multi_sensor_temperature"
    await async_setup_entities(hass, [ok_entity_id, error_entity_id])

    assert hass.states.get(ok_entity_id).state == "42"
    assert hass.states.get(error_entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("entity_id", "device_class", "unit", "expected_state"),
    [
        pytest.param(
            "sensor.my_tanksensor_gauge_pressure",
            SensorDeviceClass.PRESSURE,
            UnitOfPressure.MBAR,
            "98",
            id="gauge_pressure",
        ),
        pytest.param(
            "sensor.my_tanksensor_liquid_height",
            SensorDeviceClass.DISTANCE,
            UnitOfLength.CENTIMETERS,
            "62.4",
            id="liquid_height",
        ),
        pytest.param(
            "sensor.my_tanksensor_fill_level",
            None,
            UnitOfRatio.PERCENTAGE,
            "20.5",
            id="fill_level",
        ),
        pytest.param(
            "sensor.my_tanksensor_volume",
            SensorDeviceClass.VOLUME_STORAGE,
            UnitOfVolume.LITERS,
            "3660.0",
            id="volume",
        ),
    ],
)
async def test_tank_sensor(
    hass: HomeAssistant,
    entity_id: str,
    device_class: SensorDeviceClass | None,
    unit: str,
    expected_state: str,
) -> None:
    """Test tankSensor fill level related sensors."""
    features = [
        mock_only_feature(
            blebox_uniapi.sensor.GenericSensor,
            unique_id=f"BleBox-multiSensor-aabbcc-{sensor_type}_{i}",
            device_class=sensor_type,
            unit=uniapi_unit,
            native_value=value,
            sensor_id=i,
            index=i,
        )
        for i, (sensor_type, uniapi_unit, value) in enumerate(
            [
                ("gaugePressure", "mbar", 98),
                ("liquidHeight", "cm", 62.4),
                ("fillLevel", "percentage", 20.5),
                ("volume", "L", 3660.0),
            ]
        )
    ]
    setup_multi_feature_product("sensors", features, "My tankSensor", "tankSensor")

    await async_setup_entities(hass, [entity_id])

    state = hass.states.get(entity_id)
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == unit
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    assert state.state == expected_state


async def test_airsensor_update(airsensor, hass: HomeAssistant) -> None:
    """Test air quality sensor state after update."""

    feature_mock, entity_id = airsensor

    feature_mock.native_value = 49
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfDensity.MICROGRAMS_PER_CUBIC_METER
    )

    assert state.state == "49"


@pytest.fixture(name="open_status_sensor")
def open_status_sensor_fixture():
    """Return a default openStatus sensor mock."""
    feature = mock_feature(
        "sensors",
        blebox_uniapi.sensor.GenericSensor,
        unique_id="BleBox-openSensor-1afe34db9437-0.openStatus",
        full_name="openSensor-0.openStatus",
        device_class="openStatus",
        native_value=None,
    )
    type(feature).name = PropertyMock(return_value=None)
    product = feature.product
    type(product).name = PropertyMock(return_value="My open sensor")
    type(product).model = PropertyMock(return_value="openSensor")
    type(product).product = PropertyMock(return_value="openSensor")
    return (feature, "sensor.my_open_sensor_open_status")


async def test_open_status_sensor_init(open_status_sensor, hass: HomeAssistant) -> None:
    """Test openStatus sensor initial state is unknown."""
    _, entity_id = open_status_sensor
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == list(
        OPEN_STATUS.values()
    )
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("raw_value", "expected_state"),
    [
        pytest.param(0, "open", id="0_open"),
        pytest.param(1, "unclosed_or_unlocked", id="1_unclosed_or_unlocked"),
        pytest.param(2, "ajar", id="2_ajar"),
        pytest.param(3, "closed_but_unlocked", id="3_closed_but_unlocked"),
        pytest.param(4, "closed", id="4_closed"),
    ],
)
async def test_open_status_sensor_value_mapping(
    open_status_sensor,
    hass: HomeAssistant,
    raw_value: int,
    expected_state: str,
) -> None:
    """Test that each raw numeric openStatus value maps to the correct string state."""
    feature_mock, entity_id = open_status_sensor

    feature_mock.native_value = raw_value

    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.state == expected_state
    assert state.state in OPEN_STATUS.values()


async def test_open_status_sensor_none_value(
    open_status_sensor, hass: HomeAssistant
) -> None:
    """Test that a None native_value yields an unknown state."""
    feature_mock, entity_id = open_status_sensor

    feature_mock.native_value = None
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN


@pytest.fixture(name="co2_definition_sensor")
def co2_definition_sensor_fixture():
    """Return a default co2Definition sensor mock."""
    feature = mock_feature(
        "sensors",
        blebox_uniapi.sensor.GenericSensor,
        unique_id="BleBox-co2Sensor-1afe34db9437-0.co2Definition",
        full_name="co2Sensor-0.co2Definition",
        device_class="co2Definition",
        native_value=None,
    )
    type(feature).name = PropertyMock(return_value=None)
    product = feature.product
    type(product).name = PropertyMock(return_value="My CO2 sensor")
    type(product).model = PropertyMock(return_value="co2Sensor")
    type(product).product = PropertyMock(return_value="co2Sensor")
    return (feature, "sensor.my_co2_sensor_carbon_dioxide_level")


async def test_co2_definition_sensor_init(
    co2_definition_sensor, hass: HomeAssistant
) -> None:
    """Test co2Definition sensor initial state is unknown."""
    _, entity_id = co2_definition_sensor
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == list(
        CO2_LEVEL.values()
    )
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("raw_value", "expected_state"),
    [
        pytest.param(0, "excellent", id="0_excellent"),
        pytest.param(1, "good", id="1_good"),
        pytest.param(2, "acceptable", id="2_acceptable"),
        pytest.param(3, "medium", id="3_medium"),
        pytest.param(4, "poor", id="4_poor"),
        pytest.param(5, "unhealthy", id="5_unhealthy"),
        pytest.param(6, "hazardous", id="6_hazardous"),
    ],
)
async def test_co2_definition_sensor_value_mapping(
    co2_definition_sensor,
    hass: HomeAssistant,
    raw_value: int,
    expected_state: str,
) -> None:
    """Test that each raw co2Definition value maps to the correct string state."""
    feature_mock, entity_id = co2_definition_sensor

    feature_mock.native_value = raw_value
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.state == expected_state
    assert state.state in CO2_LEVEL.values()


async def test_co2_definition_sensor_none_value(
    co2_definition_sensor, hass: HomeAssistant
) -> None:
    """Test that a None native_value yields an unknown state."""
    feature_mock, entity_id = co2_definition_sensor

    feature_mock.native_value = None
    await async_setup_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN
