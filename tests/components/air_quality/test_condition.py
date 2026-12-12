"""Test air quality conditions."""

from typing import Any

import pytest
from pytest_homeassistant.components.common import (
    ConditionStateDescription,
    TargetSupport,
    assert_condition_behavior_all,
    assert_condition_behavior_any,
    assert_condition_options_supported,
    assert_conditions_target_support,
    assert_numerical_condition_unit_conversion,
    parametrize_condition_states_all,
    parametrize_condition_states_any,
    parametrize_numerical_condition_above_below_all,
    parametrize_numerical_condition_above_below_any,
    parametrize_target_entities,
    target_entities,
)

from homeassistant.components.air_quality.condition import CONDITIONS
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityStateAttribute,
    UnitOfDensity,
    UnitOfRadiationConcentration,
    UnitOfRatio,
)
from homeassistant.core import HomeAssistant

_UGM3_UNIT_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfDensity.MICROGRAMS_PER_CUBIC_METER
}
_PPB_UNIT_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRatio.PARTS_PER_BILLION
}
_PPM_UNIT_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRatio.PARTS_PER_MILLION
}
_BQM3_UNIT_ATTRIBUTES = {
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER
}


@pytest.fixture
async def target_binary_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple binary sensor entities associated with different targets."""
    return await target_entities(hass, "binary_sensor")


@pytest.fixture
async def target_sensors(hass: HomeAssistant) -> dict[str, list[str]]:
    """Create multiple sensor entities associated with different targets."""
    return await target_entities(hass, "sensor")


_PLAIN_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}
_PPB_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {
            "number": 50,
            "unit_of_measurement": UnitOfRatio.PARTS_PER_BILLION,
        },
    }
}
_UGM3_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {
            "number": 50,
            "unit_of_measurement": UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        },
    }
}
_BQM3_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {
            "number": 50,
            "unit_of_measurement": (
                UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER
            ),
        },
    }
}


_CONDITION_TARGET_SUPPORT: dict[str, TargetSupport] = {
    "is_gas_detected": TargetSupport.STANDARD,
    "is_gas_cleared": TargetSupport.STANDARD,
    "is_co_detected": TargetSupport.STANDARD,
    "is_co_cleared": TargetSupport.STANDARD,
    "is_smoke_detected": TargetSupport.STANDARD,
    "is_smoke_cleared": TargetSupport.STANDARD,
    "is_co_value": TargetSupport.STANDARD,
    "is_ozone_value": TargetSupport.STANDARD,
    "is_voc_value": TargetSupport.STANDARD,
    "is_voc_ratio_value": TargetSupport.STANDARD,
    "is_no_value": TargetSupport.STANDARD,
    "is_no2_value": TargetSupport.STANDARD,
    "is_so2_value": TargetSupport.STANDARD,
    "is_radon_value": TargetSupport.STANDARD,
    "is_co2_value": TargetSupport.STANDARD,
    "is_pm1_value": TargetSupport.STANDARD,
    "is_pm25_value": TargetSupport.STANDARD,
    "is_pm4_value": TargetSupport.STANDARD,
    "is_pm10_value": TargetSupport.STANDARD,
    "is_n2o_value": TargetSupport.STANDARD,
}


@pytest.mark.parametrize(
    ("condition_key", "base_options", "supports_behavior", "supports_duration"),
    [
        # State-based conditions
        ("air_quality.is_gas_detected", {}, True, True),
        ("air_quality.is_gas_cleared", {}, True, True),
        ("air_quality.is_co_detected", {}, True, True),
        ("air_quality.is_co_cleared", {}, True, True),
        ("air_quality.is_smoke_detected", {}, True, True),
        ("air_quality.is_smoke_cleared", {}, True, True),
        # Numerical conditions with unit conversion (μg/m³ base)
        ("air_quality.is_co_value", _UGM3_THRESHOLD, True, True),
        ("air_quality.is_ozone_value", _UGM3_THRESHOLD, True, True),
        ("air_quality.is_voc_value", _UGM3_THRESHOLD, True, True),
        ("air_quality.is_no_value", _UGM3_THRESHOLD, True, True),
        ("air_quality.is_no2_value", _UGM3_THRESHOLD, True, True),
        ("air_quality.is_so2_value", _UGM3_THRESHOLD, True, True),
        # Numerical conditions with unit conversion (ppb base)
        ("air_quality.is_voc_ratio_value", _PPB_THRESHOLD, True, True),
        # Numerical conditions with unit conversion (Bq/m³ base)
        ("air_quality.is_radon_value", _BQM3_THRESHOLD, True, True),
        # Numerical conditions without unit conversion
        ("air_quality.is_co2_value", _PLAIN_THRESHOLD, True, True),
        ("air_quality.is_pm1_value", _PLAIN_THRESHOLD, True, True),
        ("air_quality.is_pm25_value", _PLAIN_THRESHOLD, True, True),
        ("air_quality.is_pm4_value", _PLAIN_THRESHOLD, True, True),
        ("air_quality.is_pm10_value", _PLAIN_THRESHOLD, True, True),
        ("air_quality.is_n2o_value", _PLAIN_THRESHOLD, True, True),
    ],
)
async def test_air_quality_condition_options_validation(
    hass: HomeAssistant,
    condition_key: str,
    base_options: dict[str, Any] | None,
    supports_behavior: bool,
    supports_duration: bool,
) -> None:
    """Test that air_quality conditions support the expected options."""
    await assert_condition_options_supported(
        hass,
        condition_key,
        base_options,
        supports_behavior=supports_behavior,
        supports_duration=supports_duration,
    )


def test_condition_target_support() -> None:
    """Certify the condition registry matches its declared target support."""
    assert_conditions_target_support(CONDITIONS, _CONDITION_TARGET_SUPPORT)


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_any(
            condition="air_quality.is_gas_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.GAS
            },
        ),
        *parametrize_condition_states_any(
            condition="air_quality.is_gas_cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.GAS
            },
        ),
        *parametrize_condition_states_any(
            condition="air_quality.is_co_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.CO
            },
        ),
        *parametrize_condition_states_any(
            condition="air_quality.is_co_cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.CO
            },
        ),
        *parametrize_condition_states_any(
            condition="air_quality.is_smoke_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.SMOKE
            },
        ),
        *parametrize_condition_states_any(
            condition="air_quality.is_smoke_cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.SMOKE
            },
        ),
    ],
)
async def test_air_quality_binary_condition_behavior_any(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the air quality binary sensor condition with 'any' behavior."""
    await assert_condition_behavior_any(
        hass,
        target_entities=target_binary_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("binary_sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_condition_states_all(
            condition="air_quality.is_gas_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.GAS
            },
        ),
        *parametrize_condition_states_all(
            condition="air_quality.is_gas_cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.GAS
            },
        ),
        *parametrize_condition_states_all(
            condition="air_quality.is_co_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.CO
            },
        ),
        *parametrize_condition_states_all(
            condition="air_quality.is_co_cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.CO
            },
        ),
        *parametrize_condition_states_all(
            condition="air_quality.is_smoke_detected",
            target_states=[STATE_ON],
            other_states=[STATE_OFF],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.SMOKE
            },
        ),
        *parametrize_condition_states_all(
            condition="air_quality.is_smoke_cleared",
            target_states=[STATE_OFF],
            other_states=[STATE_ON],
            required_filter_attributes={
                EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.SMOKE
            },
        ),
    ],
)
async def test_air_quality_binary_condition_behavior_all(
    hass: HomeAssistant,
    target_binary_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test the air quality binary sensor condition with 'all' behavior."""
    await assert_condition_behavior_all(
        hass,
        target_entities=target_binary_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_co_value",
            device_class="carbon_monoxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_ozone_value",
            device_class="ozone",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_voc_value",
            device_class="volatile_organic_compounds",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_voc_ratio_value",
            device_class="volatile_organic_compounds_parts",
            threshold_unit=UnitOfRatio.PARTS_PER_BILLION,
            unit_attributes=_PPB_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_no_value",
            device_class="nitrogen_monoxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_no2_value",
            device_class="nitrogen_dioxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_so2_value",
            device_class="sulphur_dioxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_radon_value",
            device_class="radon",
            threshold_unit=UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER,
            unit_attributes=_BQM3_UNIT_ATTRIBUTES,
        ),
    ],
)
async def test_air_quality_numerical_with_unit_condition_behavior_any(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test air quality numerical conditions with unit conversion and 'any' behavior."""
    await assert_condition_behavior_any(
        hass,
        target_entities=target_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_co_value",
            device_class="carbon_monoxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_ozone_value",
            device_class="ozone",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_voc_value",
            device_class="volatile_organic_compounds",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_voc_ratio_value",
            device_class="volatile_organic_compounds_parts",
            threshold_unit=UnitOfRatio.PARTS_PER_BILLION,
            unit_attributes=_PPB_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_no_value",
            device_class="nitrogen_monoxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_no2_value",
            device_class="nitrogen_dioxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_so2_value",
            device_class="sulphur_dioxide",
            threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_radon_value",
            device_class="radon",
            threshold_unit=UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER,
            unit_attributes=_BQM3_UNIT_ATTRIBUTES,
        ),
    ],
)
async def test_air_quality_numerical_with_unit_condition_behavior_all(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test air quality numerical conditions with unit conversion and 'all' behavior."""
    await assert_condition_behavior_all(
        hass,
        target_entities=target_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_co2_value",
            device_class="carbon_dioxide",
            unit_attributes=_PPM_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_pm1_value",
            device_class="pm1",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_pm25_value",
            device_class="pm25",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_pm4_value",
            device_class="pm4",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_pm10_value",
            device_class="pm10",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_any(
            "air_quality.is_n2o_value",
            device_class="nitrous_oxide",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
    ],
)
async def test_air_quality_numerical_no_unit_condition_behavior_any(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test air quality numerical conditions.

    Without unit conversion and 'any' behavior.
    """
    await assert_condition_behavior_any(
        hass,
        target_entities=target_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


@pytest.mark.parametrize(
    ("condition_target_config", "entity_id", "entities_in_target"),
    parametrize_target_entities("sensor"),
)
@pytest.mark.parametrize(
    ("condition", "condition_options", "states"),
    [
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_co2_value",
            device_class="carbon_dioxide",
            unit_attributes=_PPM_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_pm1_value",
            device_class="pm1",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_pm25_value",
            device_class="pm25",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_pm4_value",
            device_class="pm4",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_pm10_value",
            device_class="pm10",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
        *parametrize_numerical_condition_above_below_all(
            "air_quality.is_n2o_value",
            device_class="nitrous_oxide",
            unit_attributes=_UGM3_UNIT_ATTRIBUTES,
        ),
    ],
)
async def test_air_quality_numerical_no_unit_condition_behavior_all(
    hass: HomeAssistant,
    target_sensors: dict[str, list[str]],
    condition_target_config: dict,
    entity_id: str,
    entities_in_target: int,
    condition: str,
    condition_options: dict[str, Any],
    states: list[ConditionStateDescription],
) -> None:
    """Test air quality numerical conditions.

    Without unit conversion and 'all' behavior.
    """
    await assert_condition_behavior_all(
        hass,
        target_entities=target_sensors,
        condition_target_config=condition_target_config,
        entity_id=entity_id,
        entities_in_target=entities_in_target,
        condition=condition,
        condition_options=condition_options,
        states=states,
    )


async def test_air_quality_condition_unit_conversion_co(
    hass: HomeAssistant,
) -> None:
    """Test that the CO condition converts units correctly."""
    _unit_ugm3 = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfDensity.MICROGRAMS_PER_CUBIC_METER
    }
    _unit_ppm = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRatio.PARTS_PER_MILLION
    }
    _unit_invalid = {EntityStateAttribute.UNIT_OF_MEASUREMENT: "not_a_valid_unit"}

    await assert_numerical_condition_unit_conversion(
        hass,
        condition="air_quality.is_co_value",
        entity_id="sensor.test",
        pass_states=[
            {
                "state": "500",
                "attributes": {
                    "device_class": "carbon_monoxide",
                    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                },
            }
        ],
        fail_states=[
            {
                "state": "100",
                "attributes": {
                    "device_class": "carbon_monoxide",
                    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                },
            }
        ],
        numerical_condition_options=[
            {
                "threshold": {
                    "type": "between",
                    "value_min": {
                        "number": 0.2,
                        "unit_of_measurement": UnitOfRatio.PARTS_PER_MILLION,
                    },
                    "value_max": {
                        "number": 0.8,
                        "unit_of_measurement": UnitOfRatio.PARTS_PER_MILLION,
                    },
                }
            },
            {
                "threshold": {
                    "type": "between",
                    "value_min": {
                        "number": 200,
                        "unit_of_measurement": UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                    },
                    "value_max": {
                        "number": 800,
                        "unit_of_measurement": UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                    },
                }
            },
        ],
        limit_entity_condition_options={
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.above"},
                "value_max": {"entity": "sensor.below"},
            }
        },
        limit_entities=("sensor.above", "sensor.below"),
        limit_entity_states=[
            (
                {"state": "0.2", "attributes": _unit_ppm},
                {"state": "0.8", "attributes": _unit_ppm},
            ),
            (
                {"state": "200", "attributes": _unit_ugm3},
                {"state": "800", "attributes": _unit_ugm3},
            ),
        ],
        invalid_limit_entity_states=[
            (
                {"state": "0.2", "attributes": _unit_invalid},
                {"state": "0.8", "attributes": _unit_invalid},
            ),
            (
                {"state": "200", "attributes": _unit_invalid},
                {"state": "800", "attributes": _unit_invalid},
            ),
        ],
    )


async def test_air_quality_condition_unit_conversion_radon(
    hass: HomeAssistant,
) -> None:
    """Test that the radon condition converts units correctly."""
    _unit_bqm3 = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER
    }
    _unit_pcil = {
        EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRadiationConcentration.PICOCURIES_PER_LITER
    }
    _unit_invalid = {EntityStateAttribute.UNIT_OF_MEASUREMENT: "not_a_valid_unit"}

    await assert_numerical_condition_unit_conversion(
        hass,
        condition="air_quality.is_radon_value",
        entity_id="sensor.test",
        pass_states=[
            {
                "state": "150",
                "attributes": {"device_class": "radon", **_unit_bqm3},
            }
        ],
        fail_states=[
            {
                "state": "50",
                "attributes": {"device_class": "radon", **_unit_bqm3},
            }
        ],
        numerical_condition_options=[
            {
                "threshold": {
                    "type": "between",
                    "value_min": {
                        "number": 2,
                        "unit_of_measurement": (
                            UnitOfRadiationConcentration.PICOCURIES_PER_LITER
                        ),
                    },
                    "value_max": {
                        "number": 8,
                        "unit_of_measurement": (
                            UnitOfRadiationConcentration.PICOCURIES_PER_LITER
                        ),
                    },
                }
            },
            {
                "threshold": {
                    "type": "between",
                    "value_min": {
                        "number": 74,
                        "unit_of_measurement": (
                            UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER
                        ),
                    },
                    "value_max": {
                        "number": 296,
                        "unit_of_measurement": (
                            UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER
                        ),
                    },
                }
            },
        ],
        limit_entity_condition_options={
            "threshold": {
                "type": "between",
                "value_min": {"entity": "sensor.above"},
                "value_max": {"entity": "sensor.below"},
            }
        },
        limit_entities=("sensor.above", "sensor.below"),
        limit_entity_states=[
            (
                {"state": "2", "attributes": _unit_pcil},
                {"state": "8", "attributes": _unit_pcil},
            ),
            (
                {"state": "74", "attributes": _unit_bqm3},
                {"state": "296", "attributes": _unit_bqm3},
            ),
        ],
        invalid_limit_entity_states=[
            (
                {"state": "2", "attributes": _unit_invalid},
                {"state": "8", "attributes": _unit_invalid},
            ),
            (
                {"state": "74", "attributes": _unit_invalid},
                {"state": "296", "attributes": _unit_invalid},
            ),
        ],
    )
