"""Test air quality trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    arm_trigger,
    parametrize_numerical_state_value_changed_trigger_states,
    parametrize_numerical_state_value_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.air_quality.trigger import TRIGGERS
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityStateAttribute,
    TargetKey,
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


_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_PLAIN_CROSSED_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}
_PPB_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {
            "number": 50,
            "unit_of_measurement": UnitOfRatio.PARTS_PER_BILLION,
        },
    }
}
_UGM3_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {
            "number": 50,
            "unit_of_measurement": UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
        },
    }
}
_BQM3_CROSSED_THRESHOLD = {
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


class TestAirQualityTriggers(EntityTriggerTests):
    """Test the air quality triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "gas_detected": TargetSupport.STANDARD,
        "gas_cleared": TargetSupport.STANDARD,
        "co_detected": TargetSupport.STANDARD,
        "co_cleared": TargetSupport.STANDARD,
        "smoke_detected": TargetSupport.STANDARD,
        "smoke_cleared": TargetSupport.STANDARD,
        "co_changed": TargetSupport.STANDARD,
        "co_crossed_threshold": TargetSupport.STANDARD,
        "ozone_changed": TargetSupport.STANDARD,
        "ozone_crossed_threshold": TargetSupport.STANDARD,
        "voc_changed": TargetSupport.STANDARD,
        "voc_crossed_threshold": TargetSupport.STANDARD,
        "voc_ratio_changed": TargetSupport.STANDARD,
        "voc_ratio_crossed_threshold": TargetSupport.STANDARD,
        "no_changed": TargetSupport.STANDARD,
        "no_crossed_threshold": TargetSupport.STANDARD,
        "no2_changed": TargetSupport.STANDARD,
        "no2_crossed_threshold": TargetSupport.STANDARD,
        "so2_changed": TargetSupport.STANDARD,
        "so2_crossed_threshold": TargetSupport.STANDARD,
        "radon_changed": TargetSupport.STANDARD,
        "radon_crossed_threshold": TargetSupport.STANDARD,
        "co2_changed": TargetSupport.STANDARD,
        "co2_crossed_threshold": TargetSupport.STANDARD,
        "pm1_changed": TargetSupport.STANDARD,
        "pm1_crossed_threshold": TargetSupport.STANDARD,
        "pm25_changed": TargetSupport.STANDARD,
        "pm25_crossed_threshold": TargetSupport.STANDARD,
        "pm4_changed": TargetSupport.STANDARD,
        "pm4_crossed_threshold": TargetSupport.STANDARD,
        "pm10_changed": TargetSupport.STANDARD,
        "pm10_crossed_threshold": TargetSupport.STANDARD,
        "n2o_changed": TargetSupport.STANDARD,
        "n2o_crossed_threshold": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("air_quality.gas_detected", {}, True, True),
        ("air_quality.gas_cleared", {}, True, True),
        ("air_quality.co_detected", {}, True, True),
        ("air_quality.co_cleared", {}, True, True),
        ("air_quality.smoke_detected", {}, True, True),
        ("air_quality.smoke_cleared", {}, True, True),
        ("air_quality.co_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.co_crossed_threshold", _UGM3_CROSSED_THRESHOLD, True, True),
        ("air_quality.co2_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.co2_crossed_threshold", _PLAIN_CROSSED_THRESHOLD, True, True),
        ("air_quality.pm1_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.pm1_crossed_threshold", _PLAIN_CROSSED_THRESHOLD, True, True),
        ("air_quality.pm25_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.pm25_crossed_threshold", _PLAIN_CROSSED_THRESHOLD, True, True),
        ("air_quality.pm4_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.pm4_crossed_threshold", _PLAIN_CROSSED_THRESHOLD, True, True),
        ("air_quality.pm10_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.pm10_crossed_threshold", _PLAIN_CROSSED_THRESHOLD, True, True),
        ("air_quality.ozone_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.ozone_crossed_threshold", _UGM3_CROSSED_THRESHOLD, True, True),
        ("air_quality.voc_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.voc_crossed_threshold", _UGM3_CROSSED_THRESHOLD, True, True),
        ("air_quality.voc_ratio_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.voc_ratio_crossed_threshold", _PPB_CROSSED_THRESHOLD, True, True),
        ("air_quality.no_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.no_crossed_threshold", _UGM3_CROSSED_THRESHOLD, True, True),
        ("air_quality.no2_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.no2_crossed_threshold", _UGM3_CROSSED_THRESHOLD, True, True),
        ("air_quality.n2o_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.n2o_crossed_threshold", _PLAIN_CROSSED_THRESHOLD, True, True),
        ("air_quality.so2_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.so2_crossed_threshold", _UGM3_CROSSED_THRESHOLD, True, True),
        ("air_quality.radon_changed", _CHANGED_THRESHOLD, False, False),
        ("air_quality.radon_crossed_threshold", _BQM3_CROSSED_THRESHOLD, True, True),
    ]
    TRIGGER_STATES = {
        "binary_sensor": [
            *parametrize_trigger_states(
                trigger="air_quality.co_detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.CO
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="air_quality.co_cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.CO
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="air_quality.gas_detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.GAS
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="air_quality.gas_cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.GAS
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="air_quality.smoke_detected",
                target_states=[STATE_ON],
                other_states=[STATE_OFF],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.SMOKE
                },
                trigger_from_none=False,
            ),
            *parametrize_trigger_states(
                trigger="air_quality.smoke_cleared",
                target_states=[STATE_OFF],
                other_states=[STATE_ON],
                required_filter_attributes={
                    EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.SMOKE
                },
                trigger_from_none=False,
            ),
        ],
        "sensor": [
            # With unit conversion (µg/m³ base unit)
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.co_changed",
                device_class=SensorDeviceClass.CO,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.co_crossed_threshold",
                device_class=SensorDeviceClass.CO,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.ozone_changed",
                device_class=SensorDeviceClass.OZONE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.ozone_crossed_threshold",
                device_class=SensorDeviceClass.OZONE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.voc_changed",
                device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.voc_crossed_threshold",
                device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.no_changed",
                device_class=SensorDeviceClass.NITROGEN_MONOXIDE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.no_crossed_threshold",
                device_class=SensorDeviceClass.NITROGEN_MONOXIDE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.no2_changed",
                device_class=SensorDeviceClass.NITROGEN_DIOXIDE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.no2_crossed_threshold",
                device_class=SensorDeviceClass.NITROGEN_DIOXIDE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.so2_changed",
                device_class=SensorDeviceClass.SULPHUR_DIOXIDE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.so2_crossed_threshold",
                device_class=SensorDeviceClass.SULPHUR_DIOXIDE,
                threshold_unit=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            # With unit conversion (ppb base unit)
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.voc_ratio_changed",
                device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
                threshold_unit=UnitOfRatio.PARTS_PER_BILLION,
                unit_attributes=_PPB_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.voc_ratio_crossed_threshold",
                device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
                threshold_unit=UnitOfRatio.PARTS_PER_BILLION,
                unit_attributes=_PPB_UNIT_ATTRIBUTES,
            ),
            # With unit conversion (Bq/m³ base unit)
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.radon_changed",
                device_class=SensorDeviceClass.RADON,
                threshold_unit=UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER,
                unit_attributes=_BQM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.radon_crossed_threshold",
                device_class=SensorDeviceClass.RADON,
                threshold_unit=UnitOfRadiationConcentration.BECQUEREL_PER_CUBIC_METER,
                unit_attributes=_BQM3_UNIT_ATTRIBUTES,
            ),
            # Without unit conversion (single-unit device classes)
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.co2_changed",
                device_class=SensorDeviceClass.CO2,
                unit_attributes=_PPM_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.co2_crossed_threshold",
                device_class=SensorDeviceClass.CO2,
                unit_attributes=_PPM_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.pm1_changed",
                device_class=SensorDeviceClass.PM1,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.pm1_crossed_threshold",
                device_class=SensorDeviceClass.PM1,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.pm25_changed",
                device_class=SensorDeviceClass.PM25,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.pm25_crossed_threshold",
                device_class=SensorDeviceClass.PM25,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.pm4_changed",
                device_class=SensorDeviceClass.PM4,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.pm4_crossed_threshold",
                device_class=SensorDeviceClass.PM4,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.pm10_changed",
                device_class=SensorDeviceClass.PM10,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.pm10_crossed_threshold",
                device_class=SensorDeviceClass.PM10,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_changed_trigger_states(
                "air_quality.n2o_changed",
                device_class=SensorDeviceClass.NITROUS_OXIDE,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
            *parametrize_numerical_state_value_crossed_threshold_trigger_states(
                "air_quality.n2o_crossed_threshold",
                device_class=SensorDeviceClass.NITROUS_OXIDE,
                unit_attributes=_UGM3_UNIT_ATTRIBUTES,
            ),
        ],
    }


async def test_air_quality_trigger_unit_conversion_co_ppm_to_ugm3(
    hass: HomeAssistant,
) -> None:
    """Test CO crossed_threshold trigger converts sensor value from ppm to μg/m³."""
    calls: list[str] = []
    entity_id = "sensor.test_co"

    # Sensor reports in ppm, trigger threshold is in μg/m³ (fixed unit for CO)
    # 1 ppm CO ≈ 1164 μg/m³ at 20°C, 1 atm
    hass.states.async_set(
        entity_id,
        "0.5",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.CO,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRatio.PARTS_PER_MILLION,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "air_quality.co_crossed_threshold",
        {
            "threshold": {
                "type": "above",
                "value": {"number": 1000, "unit_of_measurement": "μg/m³"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 0.5 ppm ≈ 582 μg/m³, which is below 1000 μg/m³ - should NOT trigger
    hass.states.async_set(
        entity_id,
        "0.5",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.CO,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRatio.PARTS_PER_MILLION,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 1 ppm ≈ 1164 μg/m³, which is above 1000 μg/m³ - should trigger
    hass.states.async_set(
        entity_id,
        "1",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.CO,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfRatio.PARTS_PER_MILLION,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    calls.clear()
