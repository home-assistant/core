"""The tests for the Number component."""

from collections.abc import Generator
from enum import StrEnum
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockModule,
    MockPlatform,
    async_mock_restore_state_shutdown_restart,
    import_and_test_deprecated_constant_enum,
    mock_config_flow,
    mock_integration,
    mock_platform,
    mock_restore_cache_with_extra_data,
    setup_test_component_platform,
)

from homeassistant.components import number as number_module
from homeassistant.components.number import (
    AMBIGUOUS_UNITS,
    DOMAIN,
    NumberDeviceClass,
    NumberEntity,
    NumberEntityCapabilityAttribute,
    NumberEntityDescription,
    NumberMode,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.number.const import (
    DEVICE_CLASS_UNITS as NUMBER_DEVICE_CLASS_UNITS,
)
from homeassistant.components.sensor import (
    DEVICE_CLASS_UNITS as SENSOR_DEVICE_CLASS_UNITS,
    NON_NUMERIC_DEVICE_CLASSES,
    SensorDeviceClass,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import (
    CONF_PLATFORM,
    EntityStateAttribute,
    Platform,
    TargetKey,
    UnitOfConductivity,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfEnergyDistance,
    UnitOfInformation,
    UnitOfLength,
    UnitOfPower,
    UnitOfRatio,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from . import common

TEST_DOMAIN = "test"


class MockNumber(MockEntity, NumberEntity):
    """Mock NumberEntity class to test unit of measurement."""

    @property
    def device_class(self):
        """Return the class of this sensor."""
        return self._handle("device_class")

    @property
    def native_unit_of_measurement(self):
        """Return the native unit_of_measurement of this sensor."""
        return self._handle("native_unit_of_measurement")

    @property
    def native_value(self):
        """Return the native value of this sensor."""
        return self._handle("native_value")


class MockDefaultNumberEntity(NumberEntity):
    """Mock NumberEntity device to use in tests.

    This class falls back on defaults for min_value, max_value, step.
    """

    @property
    def native_value(self):
        """Return the current value."""
        return 0.5


class MockNumberEntity(NumberEntity):
    """Mock NumberEntity device to use in tests.

    This class customizes min_value, max_value as overridden methods.
    Step is calculated based on the smaller max_value and min_value.
    """

    @property
    def native_max_value(self) -> float:
        """Return the max value."""
        return 0.5

    @property
    def native_min_value(self) -> float:
        """Return the min value."""
        return -0.5

    @property
    def native_unit_of_measurement(self):
        """Return the current value."""
        return "native_cats"

    @property
    def native_value(self):
        """Return the current value."""
        return 0.5


class MockNumberEntityAttr(NumberEntity):
    """Mock NumberEntity device to use in tests.

    This class customizes min_value, max_value by setting _attr members.
    Step is calculated based on the smaller max_value and min_value.
    """

    _attr_native_max_value = 1000.0
    _attr_native_min_value = -1000.0
    _attr_native_step = 100.0
    _attr_native_unit_of_measurement = "native_dogs"
    _attr_native_value = 500.0


class MockNumberEntityDescr(NumberEntity):
    """Mock NumberEntity device to use in tests.

    This class customizes min_value, max_value by entity description.
    Step is calculated based on the smaller max_value and min_value.
    """

    def __init__(self) -> None:
        """Initialize the clas instance."""
        self.entity_description = NumberEntityDescription(
            "test",
            native_max_value=10.0,
            native_min_value=-10.0,
            native_step=2.0,
            native_unit_of_measurement="native_rabbits",
        )

    @property
    def native_value(self):
        """Return the current value."""
        return None


class MockNumberEntityAttrWithDescription(NumberEntity):
    """Mock NumberEntity device to use in tests.

    This class sets an entity description and overrides
    all the values with _attr members to ensure the _attr
    members take precedence over the entity description.
    """

    def __init__(self) -> None:
        """Initialize the clas instance."""
        self.entity_description = NumberEntityDescription(
            "test",
            native_max_value=10.0,
            native_min_value=-10.0,
            native_step=2.0,
            native_unit_of_measurement="native_rabbits",
        )

    _attr_native_max_value = 1000.0
    _attr_native_min_value = -1000.0
    _attr_native_step = 100.0
    _attr_native_unit_of_measurement = "native_dogs"
    _attr_native_value = 500.0


async def test_step(hass: HomeAssistant) -> None:
    """Test the step calculation."""
    number = MockDefaultNumberEntity()
    number.hass = hass
    assert number.step == 1.0

    number_2 = MockNumberEntity()
    number_2.hass = hass
    assert number_2.step == 0.1


async def test_attributes(hass: HomeAssistant) -> None:
    """Test the attributes."""
    number = MockDefaultNumberEntity()
    number.hass = hass
    assert number.max_value == 100.0
    assert number.min_value == 0.0
    assert number.step == 1.0
    assert number.unit_of_measurement is None
    assert number.value == 0.5
    assert number.capability_attributes == {
        NumberEntityCapabilityAttribute.MAX: 100.0,
        NumberEntityCapabilityAttribute.MIN: 0.0,
        NumberEntityCapabilityAttribute.MODE: NumberMode.AUTO,
        NumberEntityCapabilityAttribute.STEP: 1.0,
    }

    number_2 = MockNumberEntity()
    number_2.hass = hass
    assert number_2.max_value == 0.5
    assert number_2.min_value == -0.5
    assert number_2.step == 0.1
    assert number_2.unit_of_measurement == "native_cats"
    assert number_2.value == 0.5
    assert number_2.capability_attributes == {
        NumberEntityCapabilityAttribute.MAX: 0.5,
        NumberEntityCapabilityAttribute.MIN: -0.5,
        NumberEntityCapabilityAttribute.MODE: NumberMode.AUTO,
        NumberEntityCapabilityAttribute.STEP: 0.1,
    }

    number_3 = MockNumberEntityAttr()
    number_3.hass = hass
    assert number_3.max_value == 1000.0
    assert number_3.min_value == -1000.0
    assert number_3.step == 100.0
    assert number_3.unit_of_measurement == "native_dogs"
    assert number_3.value == 500.0
    assert number_3.capability_attributes == {
        NumberEntityCapabilityAttribute.MAX: 1000.0,
        NumberEntityCapabilityAttribute.MIN: -1000.0,
        NumberEntityCapabilityAttribute.MODE: NumberMode.AUTO,
        NumberEntityCapabilityAttribute.STEP: 100.0,
    }

    number_4 = MockNumberEntityDescr()
    number_4.hass = hass
    assert number_4.max_value == 10.0
    assert number_4.min_value == -10.0
    assert number_4.step == 2.0
    assert number_4.unit_of_measurement == "native_rabbits"
    assert number_4.value is None
    assert number_4.capability_attributes == {
        NumberEntityCapabilityAttribute.MAX: 10.0,
        NumberEntityCapabilityAttribute.MIN: -10.0,
        NumberEntityCapabilityAttribute.MODE: NumberMode.AUTO,
        NumberEntityCapabilityAttribute.STEP: 2.0,
    }

    number_5 = MockNumberEntityAttrWithDescription()
    number_5.hass = hass
    assert number_5.max_value == 1000.0
    assert number_5.min_value == -1000.0
    assert number_5.step == 100.0
    assert number_5.native_step == 100.0
    assert number_5.unit_of_measurement == "native_dogs"
    assert number_5.value == 500.0
    assert number_5.capability_attributes == {
        NumberEntityCapabilityAttribute.MAX: 1000.0,
        NumberEntityCapabilityAttribute.MIN: -1000.0,
        NumberEntityCapabilityAttribute.MODE: NumberMode.AUTO,
        NumberEntityCapabilityAttribute.STEP: 100.0,
    }


async def test_set_value(
    hass: HomeAssistant,
    mock_number_entities: list[MockNumberEntity],
) -> None:
    """Test we can only set valid values."""
    setup_test_component_platform(hass, DOMAIN, mock_number_entities)

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get("number.test")
    assert state.state == "50.0"
    assert state.attributes.get(NumberEntityCapabilityAttribute.STEP) == 1.0

    await hass.services.async_call(
        DOMAIN,
        NumberService.SET_VALUE,
        {NumberServiceArgument.VALUE: 60.0, TargetKey.ENTITY_ID: "number.test"},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("number.test")
    assert state.state == "60.0"

    # test range validation
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            NumberService.SET_VALUE,
            {NumberServiceArgument.VALUE: 110.0, TargetKey.ENTITY_ID: "number.test"},
            blocking=True,
        )
    assert exc.value.translation_domain == DOMAIN
    assert exc.value.translation_key == "out_of_range"
    assert (
        str(exc.value)
        == "Value 110.0 for number.test is outside valid range 0.0 - 100.0"
    )

    await hass.async_block_till_done()
    state = hass.states.get("number.test")
    assert state.state == "60.0"


@pytest.mark.parametrize(
    (
        "unit_system",
        "native_unit",
        "state_unit",
        "initial_native_value",
        "initial_state_value",
        "updated_native_value",
        "updated_state_value",
        "native_max_value",
        "state_max_value",
        "native_min_value",
        "state_min_value",
        "native_step",
        "state_step",
    ),
    [
        (
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.FAHRENHEIT,
            100,
            100,
            50,
            50,
            140,
            140,
            -9,
            -9,
            3,
            3,
        ),
        (
            US_CUSTOMARY_SYSTEM,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.FAHRENHEIT,
            38,
            100,
            10,
            50,
            60,
            140,
            -23,
            -10,
            3,
            3,
        ),
        (
            METRIC_SYSTEM,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.CELSIUS,
            100,
            38,
            50,
            10,
            140,
            60,
            -9,
            -23,
            3,
            3,
        ),
        (
            METRIC_SYSTEM,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.CELSIUS,
            38,
            38,
            10,
            10,
            60,
            60,
            -23,
            -23,
            3,
            3,
        ),
    ],
)
async def test_temperature_conversion(
    hass: HomeAssistant,
    unit_system,
    native_unit,
    state_unit,
    initial_native_value,
    initial_state_value,
    updated_native_value,
    updated_state_value,
    native_max_value,
    state_max_value,
    native_min_value,
    state_min_value,
    native_step,
    state_step,
) -> None:
    """Test temperature conversion."""
    hass.config.units = unit_system
    entity0 = common.MockNumberEntity(
        name="Test",
        native_max_value=native_max_value,
        native_min_value=native_min_value,
        native_step=native_step,
        native_unit_of_measurement=native_unit,
        native_value=initial_native_value,
        device_class=NumberDeviceClass.TEMPERATURE,
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(initial_state_value))
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == state_unit
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == state_max_value
    assert state.attributes[NumberEntityCapabilityAttribute.MIN] == state_min_value
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == state_step

    await hass.services.async_call(
        DOMAIN,
        NumberService.SET_VALUE,
        {
            NumberServiceArgument.VALUE: updated_state_value,
            TargetKey.ENTITY_ID: entity0.entity_id,
        },
        blocking=True,
    )

    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(updated_state_value))
    assert entity0._values["native_value"] == updated_native_value

    # Set to the minimum value
    await hass.services.async_call(
        DOMAIN,
        NumberService.SET_VALUE,
        {
            NumberServiceArgument.VALUE: state_min_value,
            TargetKey.ENTITY_ID: entity0.entity_id,
        },
        blocking=True,
    )

    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(state_min_value), rel=0.1)

    # Set to the maximum value
    await hass.services.async_call(
        DOMAIN,
        NumberService.SET_VALUE,
        {
            NumberServiceArgument.VALUE: state_max_value,
            TargetKey.ENTITY_ID: entity0.entity_id,
        },
        blocking=True,
    )

    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(state_max_value), rel=0.1)


RESTORE_DATA = {
    "native_max_value": 200.0,
    "native_min_value": -10.0,
    "native_step": 2.0,
    "native_unit_of_measurement": "°F",
    "native_value": 123.0,
}


async def test_restore_number_save_state(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
) -> None:
    """Test RestoreNumber."""
    entity0 = common.MockRestoreNumber(
        name="Test",
        native_max_value=200.0,
        native_min_value=-10.0,
        native_step=2.0,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        native_value=123.0,
        device_class=NumberDeviceClass.TEMPERATURE,
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    # Trigger saving state
    await async_mock_restore_state_shutdown_restart(hass)

    assert len(hass_storage[RESTORE_STATE_KEY]["data"]) == 1
    state = hass_storage[RESTORE_STATE_KEY]["data"][0]["state"]
    assert state["entity_id"] == entity0.entity_id
    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    assert extra_data == RESTORE_DATA
    assert isinstance(extra_data["native_value"], float)


@pytest.mark.parametrize(
    (
        "native_max_value",
        "native_min_value",
        "native_step",
        "native_value",
        "native_value_type",
        "extra_data",
        "device_class",
        "uom",
    ),
    [
        (
            200.0,
            -10.0,
            2.0,
            123.0,
            float,
            RESTORE_DATA,
            NumberDeviceClass.TEMPERATURE,
            "°F",
        ),
        (100.0, 0.0, None, None, type(None), None, None, None),
        (100.0, 0.0, None, None, type(None), {}, None, None),
        (100.0, 0.0, None, None, type(None), {"beer": 123}, None, None),
        (
            100.0,
            0.0,
            None,
            None,
            type(None),
            {"native_unit_of_measurement": "°F", "native_value": {}},
            None,
            None,
        ),
    ],
)
async def test_restore_number_restore_state(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    native_max_value,
    native_min_value,
    native_step,
    native_value,
    native_value_type,
    extra_data,
    device_class,
    uom,
) -> None:
    """Test RestoreNumber."""
    mock_restore_cache_with_extra_data(hass, ((State("number.test", ""), extra_data),))

    entity0 = common.MockRestoreNumber(
        device_class=device_class,
        name="Test",
        native_value=None,
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    assert hass.states.get(entity0.entity_id)

    assert entity0.native_max_value == native_max_value
    assert entity0.native_min_value == native_min_value
    assert entity0.native_step == native_step
    assert entity0.native_value == native_value
    assert type(entity0.native_value) is native_value_type
    assert entity0.native_unit_of_measurement == uom


@pytest.mark.parametrize(
    (
        "device_class",
        "native_unit",
        "custom_unit",
        "state_unit",
        "native_value",
        "custom_value",
    ),
    [
        # Not a supported temperature unit
        (
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            "my_temperature_unit",
            UnitOfTemperature.CELSIUS,
            1000,
            1000,
        ),
        (
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.FAHRENHEIT,
            37.5,
            99.5,
        ),
        (
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.CELSIUS,
            100,
            38.0,
        ),
        (
            NumberDeviceClass.VOLUME_FLOW_RATE,
            UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
            UnitOfVolumeFlowRate.GALLONS_PER_MINUTE,
            UnitOfVolumeFlowRate.GALLONS_PER_MINUTE,
            50.0,
            "13.2",
        ),
        (
            NumberDeviceClass.VOLUME_FLOW_RATE,
            UnitOfVolumeFlowRate.GALLONS_PER_MINUTE,
            UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
            UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
            13.0,
            "49.2",
        ),
    ],
)
async def test_custom_unit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_class,
    native_unit,
    custom_unit,
    state_unit,
    native_value,
    custom_value,
) -> None:
    """Test custom unit."""
    entry = entity_registry.async_get_or_create("number", "test", "very_unique")
    entity_registry.async_update_entity_options(
        entry.entity_id, "number", {"unit_of_measurement": custom_unit}
    )
    await hass.async_block_till_done()

    entity0 = common.MockNumberEntity(
        name="Test",
        native_value=native_value,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(custom_value))
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == state_unit


@pytest.mark.parametrize(
    (
        "native_unit",
        "custom_unit",
        "used_custom_unit",
        "default_unit",
        "native_value",
        "custom_value",
        "default_value",
    ),
    [
        (
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.CELSIUS,
            37.5,
            99.5,
            37.5,
        ),
        (
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.CELSIUS,
            100,
            100,
            38.0,
        ),
        # Not a supported temperature unit
        (
            UnitOfTemperature.CELSIUS,
            "no_unit",
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.CELSIUS,
            1000,
            1000,
            1000,
        ),
    ],
)
async def test_custom_unit_change(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    native_unit,
    custom_unit,
    used_custom_unit,
    default_unit,
    native_value,
    custom_value,
    default_value,
) -> None:
    """Test custom unit changes are picked up."""
    entity0 = common.MockNumberEntity(
        name="Test",
        native_value=native_value,
        native_unit_of_measurement=native_unit,
        device_class=NumberDeviceClass.TEMPERATURE,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    # Default unit conversion according to unit system
    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(default_value))
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == default_unit

    entity_registry.async_update_entity_options(
        "number.test", "number", {"unit_of_measurement": custom_unit}
    )
    await hass.async_block_till_done()

    # Unit conversion to the custom unit
    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(custom_value))
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == used_custom_unit
    )

    entity_registry.async_update_entity_options(
        "number.test", "number", {"unit_of_measurement": native_unit}
    )
    await hass.async_block_till_done()

    # Unit conversion to another custom unit
    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(native_value))
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == native_unit

    entity_registry.async_update_entity_options("number.test", "number", None)
    await hass.async_block_till_done()

    # Default unit conversion according to unit system
    state = hass.states.get(entity0.entity_id)
    assert float(state.state) == pytest.approx(float(default_value))
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == default_unit


@pytest.mark.parametrize(
    (
        "device_class",
        "native_unit",
        "custom_unit",
        "native_min_value",
        "native_max_value",
        "native_step",
        "default_step",
        "custom_step",
    ),
    [
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.WATT_HOUR,
            UnitOfEnergy.KILO_WATT_HOUR,
            0,
            22000,
            1000,
            1000,
            1.0,
            id="larger_unit",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.KILO_WATT_HOUR,
            UnitOfEnergy.WATT_HOUR,
            0.0,
            22.0,
            0.1,
            0.1,
            100.0,
            id="smaller_unit",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.WATT_HOUR,
            UnitOfEnergy.MEGA_WATT_HOUR,
            0,
            22000,
            1,
            1,
            0.000001,
            id="much_larger_unit",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.MINUTES,
            UnitOfTime.HOURS,
            0,
            600,
            15,
            15,
            0.25,
            id="ratio_not_a_power_of_ten",
        ),
        pytest.param(
            NumberDeviceClass.TEMPERATURE_DELTA,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.FAHRENHEIT,
            0.0,
            10.0,
            0.5,
            0.5,
            0.9,
            id="temperature_delta",
        ),
        pytest.param(
            NumberDeviceClass.POWER,
            UnitOfPower.MEGA_WATT,
            UnitOfPower.KILO_WATT,
            0,
            10,
            1,
            1,
            1000.0,
            id="no_floating_point_noise",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.KILO_WATT_HOUR,
            UnitOfEnergy.MEGA_JOULE,
            0.0,
            22.0,
            0.1,
            0.1,
            0.36,
            id="no_floating_point_noise_in_decimals",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY_DISTANCE,
            UnitOfEnergyDistance.WATT_HOUR_PER_KM,
            UnitOfEnergyDistance.KILO_WATT_HOUR_PER_100_KM,
            100,
            300,
            10,
            10,
            1.0,
            id="energy_distance",
        ),
        # The step is kept if its size is not the same over the whole range
        pytest.param(
            NumberDeviceClass.ENERGY_DISTANCE,
            UnitOfEnergyDistance.WATT_HOUR_PER_KM,
            UnitOfEnergyDistance.KM_PER_KILO_WATT_HOUR,
            100,
            300,
            10,
            10,
            10,
            id="inverse_unit",
        ),
        pytest.param(
            NumberDeviceClass.WIND_SPEED,
            UnitOfSpeed.KILOMETERS_PER_HOUR,
            UnitOfSpeed.BEAUFORT,
            0,
            100,
            1,
            1,
            1,
            id="beaufort",
        ),
        pytest.param(
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.FAHRENHEIT,
            5,
            30,
            0.5,
            0.5,
            0.5,
            id="temperature",
        ),
        pytest.param(
            NumberDeviceClass.POWER_FACTOR,
            None,
            UnitOfRatio.PERCENTAGE,
            0.0,
            1.0,
            0.05,
            0.05,
            5.0,
            id="no_native_unit",
        ),
        pytest.param(
            NumberDeviceClass.CONDUCTIVITY,
            "\u00b5S/cm",
            UnitOfConductivity.MILLISIEMENS_PER_CM,
            0,
            2000,
            100,
            100,
            0.1,
            id="ambiguous_native_unit",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.WATT_HOUR,
            UnitOfEnergy.KILO_WATT_HOUR,
            0.0,
            500.0,
            None,
            1.0,
            0.1,
            id="no_native_step",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.WATT_HOUR,
            "no_unit",
            0,
            22000,
            1000,
            1000,
            1000,
            id="unsupported_custom_unit",
        ),
        pytest.param(
            None,
            UnitOfEnergy.WATT_HOUR,
            UnitOfEnergy.KILO_WATT_HOUR,
            0,
            22000,
            1000,
            1000,
            1000,
            id="no_device_class",
        ),
    ],
)
async def test_custom_unit_step(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_class: NumberDeviceClass | None,
    native_unit: str | None,
    custom_unit: str,
    native_min_value: float,
    native_max_value: float,
    native_step: float | None,
    default_step: float,
    custom_step: float,
) -> None:
    """Test the step follows the unit when it is changed and changed back."""
    entity0 = common.MockNumberEntity(
        name="Test",
        native_min_value=native_min_value,
        native_max_value=native_max_value,
        native_step=native_step,
        native_value=native_max_value,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == default_step
    assert entity0.step == default_step

    entity_registry.async_update_entity_options(
        entity0.entity_id, DOMAIN, {"unit_of_measurement": custom_unit}
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == custom_step
    assert entity0.step == custom_step
    assert entity0.native_step == native_step

    entity_registry.async_update_entity_options(entity0.entity_id, DOMAIN, None)
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == default_step


@pytest.mark.parametrize(
    (
        "device_class",
        "native_unit",
        "custom_unit",
        "native_min_value",
        "native_max_value",
        "native_step",
        "custom_min_value",
        "custom_max_value",
    ),
    [
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.WATT_HOUR,
            UnitOfEnergy.KILO_WATT_HOUR,
            0,
            22000,
            1000,
            0.0,
            22.0,
            id="step_1",
        ),
        pytest.param(
            NumberDeviceClass.ENERGY,
            UnitOfEnergy.WATT_HOUR,
            UnitOfEnergy.MEGA_WATT_HOUR,
            1000,
            22000,
            1000,
            0.0,
            1.0,
            id="step_0.001",
        ),
        pytest.param(
            NumberDeviceClass.POWER,
            UnitOfPower.WATT,
            UnitOfPower.KILO_WATT,
            300,
            2200,
            100,
            0.0,
            3.0,
            id="step_0.1",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.MINUTES,
            UnitOfTime.HOURS,
            1,
            90,
            1,
            0.0,
            2.0,
            id="step_1/60",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.DAYS,
            UnitOfTime.WEEKS,
            1,
            360,
            1,
            0.0,
            52.0,
            id="step_1/7",
        ),
        pytest.param(
            NumberDeviceClass.VOLUME,
            UnitOfVolume.LITERS,
            UnitOfVolume.GALLONS,
            50,
            2500,
            50,
            13.0,
            661.0,
            id="step_13.2",
        ),
        pytest.param(
            NumberDeviceClass.DISTANCE,
            UnitOfLength.METERS,
            UnitOfLength.FEET,
            0,
            300,
            1,
            0.0,
            985.0,
            id="step_3.28",
        ),
        pytest.param(
            NumberDeviceClass.DATA_SIZE,
            UnitOfInformation.BYTES,
            UnitOfInformation.GIBIBYTES,
            0,
            2**42,
            2**38,
            0.0,
            4096.0,
            id="step_256_many_digits",
        ),
    ],
)
async def test_custom_unit_step_up(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_class: NumberDeviceClass,
    native_unit: str,
    custom_unit: str,
    native_min_value: int,
    native_max_value: int,
    native_step: int,
    custom_min_value: float,
    custom_max_value: float,
) -> None:
    """Test each step up in the custom unit is exactly one step in the native unit."""
    entry = entity_registry.async_get_or_create(DOMAIN, "test", "very_unique")
    entity_registry.async_update_entity_options(
        entry.entity_id, DOMAIN, {"unit_of_measurement": custom_unit}
    )
    entity0 = common.MockNumberEntity(
        name="Test",
        native_min_value=native_min_value,
        native_max_value=native_max_value,
        native_step=native_step,
        native_value=native_min_value,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert entity0.min_value == custom_min_value
    assert state.attributes[NumberEntityCapabilityAttribute.MAX] == custom_max_value

    for native_value in range(
        native_min_value + native_step, native_max_value + 1, native_step
    ):
        # The frontend rounds to a multiple of the step
        step = state.attributes[NumberEntityCapabilityAttribute.STEP]
        value = round((float(state.state) + step) / step) * step
        await hass.services.async_call(
            DOMAIN,
            NumberService.SET_VALUE,
            {
                NumberServiceArgument.VALUE: min(value, custom_max_value),
                TargetKey.ENTITY_ID: entity0.entity_id,
            },
            blocking=True,
        )
        assert entity0.native_value == native_value
        # A device that uses integers
        entity0._values["native_value"] = native_value
        entity0.async_write_ha_state()
        state = hass.states.get(entity0.entity_id)

    # The limits are rounded outward, and can be set
    for value, native_value in (
        (custom_max_value, native_max_value),
        (custom_min_value, native_min_value),
    ):
        await hass.services.async_call(
            DOMAIN,
            NumberService.SET_VALUE,
            {
                NumberServiceArgument.VALUE: value,
                TargetKey.ENTITY_ID: entity0.entity_id,
            },
            blocking=True,
        )
        assert entity0.native_value == native_value


@pytest.mark.parametrize(
    (
        "device_class",
        "native_unit",
        "custom_unit",
        "native_min_value",
        "native_max_value",
        "native_step",
        "custom_min_value",
        "accepted_min_value",
    ),
    [
        pytest.param(
            NumberDeviceClass.POWER,
            UnitOfPower.WATT,
            UnitOfPower.KILO_WATT,
            500,
            2500,
            1000,
            0.5,
            0.0,
            id="min_half_a_step",
        ),
        pytest.param(
            NumberDeviceClass.DISTANCE,
            UnitOfLength.CENTIMETERS,
            UnitOfLength.INCHES,
            66.0,
            131.0,
            1.0,
            66 / 2.54,
            25.9,
            id="step_0.39",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.MINUTES,
            20,
            600,
            5,
            1 / 3,
            0.0,
            id="step_1/12",
        ),
        pytest.param(
            NumberDeviceClass.POWER,
            UnitOfPower.WATT,
            UnitOfPower.KILO_WATT,
            -2500,
            2500,
            500,
            -2.5,
            -3.0,
            id="negative_min",
        ),
        pytest.param(
            NumberDeviceClass.DISTANCE,
            UnitOfLength.METERS,
            UnitOfLength.CENTIMETERS,
            0.07,
            0.14,
            0.07,
            7.0,
            7.0,
            id="no_floating_point_noise",
        ),
        # Without a step, the min is not changed
        pytest.param(
            NumberDeviceClass.POWER,
            UnitOfPower.WATT,
            UnitOfPower.KILO_WATT,
            500,
            2500,
            None,
            0.0,
            0.0,
            id="no_step",
        ),
        # A min with floating point noise is not shown below the accepted one
        pytest.param(
            NumberDeviceClass.SPEED,
            UnitOfSpeed.METERS_PER_SECOND,
            UnitOfSpeed.MILLIMETERS_PER_SECOND,
            4.3100000000000005,
            5.0,
            1.0,
            4310.000000000001,
            4310.000000000001,
            id="floating_point_noise",
        ),
    ],
)
async def test_custom_unit_slider(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_class: NumberDeviceClass,
    native_unit: str,
    custom_unit: str,
    native_min_value: float,
    native_max_value: float,
    native_step: float | None,
    custom_min_value: float,
    accepted_min_value: float,
) -> None:
    """Test each position of a slider, which counts from the min, is a native step."""
    entry = entity_registry.async_get_or_create(DOMAIN, "test", "very_unique")
    entity_registry.async_update_entity_options(
        entry.entity_id, DOMAIN, {"unit_of_measurement": custom_unit}
    )
    entity0 = common.MockNumberEntity(
        name="Test",
        native_min_value=native_min_value,
        native_max_value=native_max_value,
        native_step=native_step,
        native_value=native_max_value,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    attributes = hass.states.get(entity0.entity_id).attributes
    min_value = attributes[NumberEntityCapabilityAttribute.MIN]
    step = attributes[NumberEntityCapabilityAttribute.STEP]
    assert min_value == custom_min_value
    assert entity0.min_value == accepted_min_value

    values = [(accepted_min_value, native_min_value), (min_value, native_min_value)]
    if native_step:
        steps = int((native_max_value - native_min_value) / native_step)
        values += [
            (min_value + i * step, native_min_value + i * native_step)
            for i in range(1, steps + 1)
        ]
    for value, native_value in values:
        await hass.services.async_call(
            DOMAIN,
            NumberService.SET_VALUE,
            {
                NumberServiceArgument.VALUE: value,
                TargetKey.ENTITY_ID: entity0.entity_id,
            },
            blocking=True,
        )
        assert entity0.native_value == native_value


@pytest.mark.parametrize(
    (
        "device_class",
        "native_unit",
        "custom_unit",
        "native_step",
        "custom_value",
        "native_value",
    ),
    [
        pytest.param(
            NumberDeviceClass.DATA_SIZE,
            UnitOfInformation.BYTES,
            UnitOfInformation.GIBIBYTES,
            1,
            (10**13 + 1) / 2**30,
            10**13 + 1,
            id="whole_number",
        ),
        pytest.param(
            NumberDeviceClass.DATA_SIZE,
            UnitOfInformation.BYTES,
            UnitOfInformation.GIGABYTES,
            None,
            (10**13 - 1) / 10**9,
            10**13 - 1,
            id="whole_number_with_floating_point_noise",
        ),
        pytest.param(
            NumberDeviceClass.DATA_SIZE,
            UnitOfInformation.MEBIBYTES,
            UnitOfInformation.GIBIBYTES,
            1,
            12345678.900001 / 2**10,
            12345678.900001,
            id="fraction",
        ),
        pytest.param(
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            UnitOfTemperature.KELVIN,
            1,
            306.2,
            306.2 - 273.15,
            id="temperature",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.HOURS,
            60,
            1.017,
            3660,
            id="rounded_up_state_of_a_step",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.HOURS,
            60,
            0.083,
            300,
            id="rounded_down_state_of_a_step",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.MINUTES,
            0.1,
            0.0117,
            0.7,
            id="rounded_state_of_a_step_with_decimals",
        ),
        # What Chromium sends for the arrow keys of a number box
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.DAYS,
            UnitOfTime.WEEKS,
            1,
            1.14285714285714,
            8,
            id="step_with_15_digits",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.WEEKS,
            1,
            0.3306878306878,
            200000,
            id="step_with_13_digits",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.HOURS,
            60,
            1.016,
            3657.6,
            id="between_two_steps",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.HOURS,
            60,
            1.01667,
            3660.012,
            id="close_to_a_step",
        ),
        pytest.param(
            NumberDeviceClass.DURATION,
            UnitOfTime.SECONDS,
            UnitOfTime.HOURS,
            None,
            1.017,
            3661.2,
            id="no_step",
        ),
    ],
)
async def test_set_value_custom_unit_digits(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_class: NumberDeviceClass,
    native_unit: str,
    custom_unit: str,
    native_step: float | None,
    custom_value: float,
    native_value: float,
) -> None:
    """Test the native value has all digits, and is a step if the value stands for one."""
    entry = entity_registry.async_get_or_create(DOMAIN, "test", "very_unique")
    entity_registry.async_update_entity_options(
        entry.entity_id, DOMAIN, {"unit_of_measurement": custom_unit}
    )
    entity0 = common.MockNumberEntity(
        name="Test",
        native_min_value=0,
        native_max_value=10**14,
        native_step=native_step,
        native_value=0,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_PLATFORM: "test"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN,
        NumberService.SET_VALUE,
        {
            NumberServiceArgument.VALUE: custom_value,
            TargetKey.ENTITY_ID: entity0.entity_id,
        },
        blocking=True,
    )
    assert entity0.native_value == native_value


async def test_translated_unit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test translated unit."""

    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        return_value={
            "component.test.entity.number"
            ".test_translation_key.unit_of_measurement": "Tests"
        },
    ):
        entity0 = common.MockNumberEntity(
            name="Test",
            native_value=123,
            unique_id="very_unique",
        )
        entity0.entity_description = NumberEntityDescription(
            "test",
            translation_key="test_translation_key",
        )
        setup_test_component_platform(hass, DOMAIN, [entity0])

        assert await async_setup_component(
            hass, DOMAIN, {"number": {"platform": "test"}}
        )
        await hass.async_block_till_done()

        entity_id = entity0.entity_id
        state = hass.states.get(entity_id)
        assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "Tests"
        entry = entity_registry.async_get(entity_id)
        assert entry.original_unit_of_measurement == "Tests"


@pytest.mark.parametrize(
    (
        "unit_system",
        "device_class",
        "native_unit",
        "number_options",
        "state_unit",
        "original_unit",
    ),
    [
        pytest.param(
            US_CUSTOMARY_SYSTEM,
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            None,
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.CELSIUS,
            id="temperature_conversion",
        ),
        pytest.param(
            METRIC_SYSTEM,
            NumberDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            {"unit_of_measurement": UnitOfTemperature.FAHRENHEIT},
            UnitOfTemperature.FAHRENHEIT,
            UnitOfTemperature.CELSIUS,
            id="user_unit",
        ),
        pytest.param(
            METRIC_SYSTEM,
            NumberDeviceClass.POWER_FACTOR,
            None,
            {"unit_of_measurement": UnitOfRatio.PERCENTAGE},
            UnitOfRatio.PERCENTAGE,
            None,
            id="no_native_unit",
        ),
        pytest.param(
            METRIC_SYSTEM,
            NumberDeviceClass.VOLTAGE,
            "\u00b5V",
            None,
            UnitOfElectricPotential.MICROVOLT,
            UnitOfElectricPotential.MICROVOLT,
            id="ambiguous_unit",
        ),
    ],
)
async def test_original_unit_of_measurement(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    unit_system: UnitSystem,
    device_class: NumberDeviceClass,
    native_unit: str | None,
    number_options: dict[str, str] | None,
    state_unit: str,
    original_unit: str | None,
) -> None:
    """Test the unit before conversion is stored in the entity registry."""
    hass.config.units = unit_system
    entry = entity_registry.async_get_or_create("number", "test", "very_unique")
    entity_registry.async_update_entity_options(
        entry.entity_id, "number", number_options
    )

    entity0 = common.MockNumberEntity(
        name="Test",
        native_value=1,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
        unique_id="very_unique",
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    state = hass.states.get(entity0.entity_id)
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == state_unit
    entry = entity_registry.async_get(entity0.entity_id)
    assert entry.original_unit_of_measurement == original_unit


async def test_translated_unit_with_native_unit_raises(
    hass: HomeAssistant,
) -> None:
    """Test that translated unit."""

    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        return_value={
            "component.test.entity.number"
            ".test_translation_key.unit_of_measurement": "Tests"
        },
    ):
        entity0 = common.MockNumberEntity(
            name="Test",
            native_value=123,
            unique_id="very_unique",
        )
        entity0.entity_description = NumberEntityDescription(
            "test",
            translation_key="test_translation_key",
            native_unit_of_measurement="bad_unit",
        )
        setup_test_component_platform(hass, DOMAIN, [entity0])

        assert await async_setup_component(
            hass, DOMAIN, {"number": {"platform": "test"}}
        )
        await hass.async_block_till_done()
        # Setup fails so entity_id is None
        assert entity0.entity_id is None


@pytest.mark.parametrize(
    ("ambiguous_unit", "normalized_unit"),
    [
        (ambiguous_unit, normalized_unit)
        for ambiguous_unit, normalized_unit in AMBIGUOUS_UNITS.items()
    ],
)
async def test_ambiguous_unit_of_measurement_compat(
    hass: HomeAssistant, ambiguous_unit: str, normalized_unit: str
) -> None:
    """Test ambiguous native_unit_of_measurement values are corrected."""
    entity0 = MockNumber(
        name="Test",
        native_value="0.0",
        native_unit_of_measurement=ambiguous_unit,
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])

    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    # Check compatible unit is applied
    state = hass.states.get(entity0.entity_id)
    assert state.state == "0.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == normalized_unit


def test_device_classes_aligned() -> None:
    """Make sure all sensor device classes are also available in NumberDeviceClass."""

    for device_class in SensorDeviceClass:
        if device_class in NON_NUMERIC_DEVICE_CLASSES:
            continue

        assert hasattr(NumberDeviceClass, device_class.name)
        assert getattr(NumberDeviceClass, device_class.name).value == device_class.value

    for device_class, unit in SENSOR_DEVICE_CLASS_UNITS.items():
        if device_class in NON_NUMERIC_DEVICE_CLASSES:
            continue
        assert unit == NUMBER_DEVICE_CLASS_UNITS[device_class]


class MockFlow(ConfigFlow):
    """Test flow."""


@pytest.fixture(autouse=True)
def config_flow_fixture(hass: HomeAssistant) -> Generator[None]:
    """Mock config flow."""
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")

    with mock_config_flow(TEST_DOMAIN, MockFlow):
        yield


async def test_name(hass: HomeAssistant) -> None:
    """Test number name."""

    async def async_setup_entry_init(
        hass: HomeAssistant, config_entry: ConfigEntry
    ) -> None:
        """Set up test config entry."""
        await hass.config_entries.async_forward_entry_setups(
            config_entry, [Platform.NUMBER]
        )

    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")
    mock_integration(
        hass,
        MockModule(
            TEST_DOMAIN,
            async_setup_entry=async_setup_entry_init,
        ),
    )

    # Unnamed number without device class -> no name
    entity1 = NumberEntity()
    entity1.entity_id = "number.test1"

    # Unnamed number with device class but has_entity_name False -> no name
    entity2 = NumberEntity()
    entity2.entity_id = "number.test2"
    entity2._attr_device_class = NumberDeviceClass.TEMPERATURE

    # Unnamed number with device class and has_entity_name True -> named
    entity3 = NumberEntity()
    entity3.entity_id = "number.test3"
    entity3._attr_device_class = NumberDeviceClass.TEMPERATURE
    entity3._attr_has_entity_name = True

    # Unnamed number with device class and has_entity_name True -> named
    entity4 = NumberEntity()
    entity4.entity_id = "number.test4"
    entity4.entity_description = NumberEntityDescription(
        "test",
        NumberDeviceClass.TEMPERATURE,
        has_entity_name=True,
    )

    async def async_setup_entry_platform(
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Set up test number platform via config entry."""
        async_add_entities([entity1, entity2, entity3, entity4])

    mock_platform(
        hass,
        f"{TEST_DOMAIN}.{DOMAIN}",
        MockPlatform(async_setup_entry=async_setup_entry_platform),
    )

    config_entry = MockConfigEntry(domain=TEST_DOMAIN)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity1.entity_id)
    assert state
    assert state.attributes == {
        "max": 100.0,
        "min": 0.0,
        "mode": NumberMode.AUTO,
        "step": 1.0,
    }

    state = hass.states.get(entity2.entity_id)
    assert state
    assert state.attributes == {
        "device_class": "temperature",
        "max": 100.0,
        "min": 0.0,
        "mode": NumberMode.AUTO,
        "step": 1.0,
    }

    state = hass.states.get(entity3.entity_id)
    assert state
    assert state.attributes == {
        "device_class": "temperature",
        "friendly_name": "Temperature",
        "max": 100.0,
        "min": 0.0,
        "mode": NumberMode.AUTO,
        "step": 1.0,
    }

    state = hass.states.get(entity4.entity_id)
    assert state
    assert state.attributes == {
        "device_class": "temperature",
        "friendly_name": "Temperature",
        "max": 100.0,
        "min": 0.0,
        "mode": NumberMode.AUTO,
        "step": 1.0,
    }


def test_device_class_units(hass: HomeAssistant) -> None:
    """Test all numeric device classes have unit."""
    # DEVICE_CLASS_UNITS should include all device classes except:
    # - NumberDeviceClass.MONETARY
    # - Device classes enumerated in NON_NUMERIC_DEVICE_CLASSES
    assert set(NUMBER_DEVICE_CLASS_UNITS) == set(
        NumberDeviceClass
    ) - NON_NUMERIC_DEVICE_CLASSES - {NumberDeviceClass.MONETARY}


@pytest.mark.parametrize(
    ("device_class", "native_unit", "expected_units"),
    [
        pytest.param(
            NumberDeviceClass.TEMPERATURE,
            "hPa",
            "['K', '°C', '°F']",
            id="unit_not_valid_for_device_class",
        ),
        pytest.param(
            NumberDeviceClass.AQI,
            "%",
            "['no unit of measurement']",
            id="unit_for_device_class_without_unit",
        ),
    ],
)
async def test_invalid_unit_for_device_class(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_class: NumberDeviceClass,
    native_unit: str,
    expected_units: str,
) -> None:
    """Test a warning is logged once for a unit not valid for the device class."""
    entity0 = common.MockNumberEntity(
        name="Test",
        native_value=10,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])
    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    message = (
        f"Entity {entity0.entity_id} ({type(entity0)}) is using native unit of "
        f"measurement '{native_unit}' which is not a valid unit for the device "
        f"class ('{device_class}') it is using; expected one of {expected_units}. "
        "This will stop working in Home Assistant 2027.5"
    )
    assert message in caplog.text

    # The warning is logged only once per entity
    entity0.async_write_ha_state()
    await hass.async_block_till_done()
    assert caplog.text.count(message) == 1


@pytest.mark.parametrize(
    ("device_class", "native_unit"),
    [
        pytest.param(
            NumberDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, id="valid_unit"
        ),
        pytest.param(NumberDeviceClass.AQI, None, id="no_unit"),
        pytest.param(NumberDeviceClass.MONETARY, "EUR", id="no_unit_restriction"),
        pytest.param(None, "hPa", id="no_device_class"),
    ],
)
async def test_valid_unit_for_device_class(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_class: NumberDeviceClass | None,
    native_unit: str | None,
) -> None:
    """Test no warning is logged for a unit that fits the device class."""
    entity0 = common.MockNumberEntity(
        name="Test",
        native_value=10,
        native_unit_of_measurement=native_unit,
        device_class=device_class,
    )
    setup_test_component_platform(hass, DOMAIN, [entity0])
    assert await async_setup_component(hass, DOMAIN, {"number": {"platform": "test"}})
    await hass.async_block_till_done()

    assert "is not a valid unit for the device class" not in caplog.text


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(number_module, id="number"),
        pytest.param(number_module.const, id="number.const"),
    ],
)
@pytest.mark.parametrize(
    ("replacement", "prefix"),
    [
        pytest.param(NumberEntityCapabilityAttribute.MAX, "ATTR_", id="ATTR_MAX"),
        pytest.param(NumberEntityCapabilityAttribute.MIN, "ATTR_", id="ATTR_MIN"),
        pytest.param(NumberEntityCapabilityAttribute.STEP, "ATTR_", id="ATTR_STEP"),
        pytest.param(NumberServiceArgument.VALUE, "ATTR_", id="ATTR_VALUE"),
        pytest.param(NumberService.SET_VALUE, "SERVICE_", id="SERVICE_SET_VALUE"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: StrEnum,
    prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, prefix, "2028.2.0"
    )


def test_deprecated_core_constant_reexports(caplog: pytest.LogCaptureFixture) -> None:
    """Test deprecated re-exports of core constants."""
    import_and_test_deprecated_constant_enum(
        caplog, number_module, NumberEntityCapabilityAttribute.MODE, "ATTR_", "2028.2.0"
    )
