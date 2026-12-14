"""Test the resources of the energy integration."""

from unittest.mock import patch

import pytest

from homeassistant.components.energy import validate
from homeassistant.components.energy.data import EnergyManager
from homeassistant.components.energy.resources import (
    ENERGY_RESOURCES,
    SOURCE_TYPE_TO_RESOURCE,
    VOLUME_FLOW_RATE_UNITS,
    EnergyResource,
    SourceAdapter,
    UnitClassSpec,
)
from homeassistant.components.energy.sensor import (
    EnergyCostSensor,
    EnergyRateSensor,
    PriceUnitMismatchError,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import UnitOfMass, UnitOfVolume, UnitOfVolumeFlowRate
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_conversion import MassConverter, VolumeConverter
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

MASS_UNITS = UnitClassSpec(
    unit_class="mass",
    device_classes=(SensorDeviceClass.WEIGHT,),
    units=(UnitOfMass.KILOGRAMS, UnitOfMass.GRAMS, UnitOfMass.POUNDS),
    default_metric=UnitOfMass.KILOGRAMS,
    default_imperial=UnitOfMass.POUNDS,
    unit_error="entity_unexpected_unit_pellets",
    price_unit_error="entity_unexpected_unit_pellets_price",
)
VOLUME_UNITS = UnitClassSpec(
    unit_class="volume",
    device_classes=(SensorDeviceClass.VOLUME_STORAGE,),
    units=(UnitOfVolume.LITERS, UnitOfVolume.CUBIC_METERS),
    default_metric=UnitOfVolume.CUBIC_METERS,
    default_imperial=UnitOfVolume.CUBIC_FEET,
    unit_error="entity_unexpected_unit_pellets",
    price_unit_error="entity_unexpected_unit_pellets_price",
)
PELLETS = EnergyResource(key="pellets", usage_unit_classes=(MASS_UNITS, VOLUME_UNITS))
WOOD = EnergyResource(
    key="wood", usage_unit_classes=(MASS_UNITS,), default_price_unit_from_system=True
)


def test_registry() -> None:
    """Test the keys of the resources match the v1 preferences."""
    assert {
        source_type: resource.key
        for source_type, resource in SOURCE_TYPE_TO_RESOURCE.items()
    } == {
        "grid": "electricity",
        "solar": "electricity",
        "battery": "electricity",
        "home": "electricity",
        "gas": "gas",
        "water": "water",
        "heat": "heat",
    }
    assert [
        (resource.device_consumption_key, resource.fixed_cost_type)
        for resource in ENERGY_RESOURCES.values()
    ] == [
        ("device_consumption", "grid"),
        ("device_consumption_gas", "gas"),
        ("device_consumption_water", "water"),
        ("device_consumption_heat", "heat"),
    ]


def test_custom_resource_units() -> None:
    """Test a resource derives its converters and price units from its specs."""
    assert PELLETS.usage_converter(UnitOfMass.GRAMS) is MassConverter
    assert PELLETS.usage_converter(UnitOfVolume.LITERS) is VolumeConverter
    assert PELLETS.price_units == ("/kg", "/g", "/lb", "/L", "/m³")
    # A price without a unit is not converted when the meter has several classes
    assert PELLETS.default_price_unit(METRIC_SYSTEM) is None
    assert WOOD.default_price_unit(METRIC_SYSTEM) == UnitOfMass.KILOGRAMS
    assert WOOD.default_price_unit(US_CUSTOMARY_SYSTEM) == UnitOfMass.POUNDS


@pytest.mark.usefixtures("hass")
async def test_cost_sensor_converts_mass_price() -> None:
    """Test the cost sensor converts a price per mass unit to the meter unit."""
    with patch.dict(SOURCE_TYPE_TO_RESOURCE, {"pellets": PELLETS}):
        sensor = EnergyCostSensor(
            SourceAdapter(
                source_type="pellets",
                flow_type=None,
                stat_energy_key="stat_energy_from",
                total_money_key="stat_cost",
                translation_key="cost",
                entity_id_suffix="cost",
            ),
            {"stat_energy_from": "sensor.pellets", "stat_cost": None},
        )

    assert (
        sensor._convert_energy_price(0.5, UnitOfMass.GRAMS, UnitOfMass.KILOGRAMS) == 500
    )
    with pytest.raises(PriceUnitMismatchError):
        sensor._convert_energy_price(0.5, UnitOfVolume.LITERS, UnitOfMass.KILOGRAMS)


@pytest.mark.parametrize(
    ("price_unit", "mismatch"), [("EUR/L", True), ("EUR/g", False), ("EUR", False)]
)
async def test_validate_custom_resource_price_unit_mismatch(
    mock_energy_manager: EnergyManager,
    mock_get_metadata: dict,
    hass: HomeAssistant,
    price_unit: str,
    mismatch: bool,
) -> None:
    """Test a resource with several unit classes reports a price of another class."""
    hass.states.async_set(
        "sensor.pellets",
        "10",
        {
            "device_class": SensorDeviceClass.WEIGHT,
            "unit_of_measurement": UnitOfMass.KILOGRAMS,
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.pellets_price", "0.3", {"unit_of_measurement": price_unit}
    )
    ctx = validate.ValidationContext(hass)
    issues = validate.ValidationIssues()

    PELLETS.validate_source(
        ctx,
        {
            "type": "pellets",
            "stat_energy_from": "sensor.pellets",
            "stat_cost": None,
            "entity_energy_price": "sensor.pellets_price",
            "number_energy_price": None,
        },
        [],
        issues,
    )
    await ctx.async_run()

    mismatch_issue = issues.issues.get("entity_pellets_price_unit_mismatch")
    if mismatch:
        assert mismatch_issue is not None
        assert mismatch_issue.affected_entities == {
            ("sensor.pellets_price", price_unit)
        }
    else:
        assert mismatch_issue is None


@pytest.mark.parametrize(
    ("resource", "rate_unit", "expected_issue"),
    [
        ("electricity", "W", None),
        ("electricity", "L/min", "entity_unexpected_unit_power"),
        ("water", "L/min", None),
        ("water", "W", "entity_unexpected_unit_volume_flow_rate"),
    ],
)
async def test_validate_device_rate(
    mock_energy_manager: EnergyManager,
    mock_get_metadata: dict,
    hass: HomeAssistant,
    resource: str,
    rate_unit: str,
    expected_issue: str | None,
) -> None:
    """Test the rate of a device is validated against the rate of its resource."""
    hass.states.async_set(
        "sensor.device_rate",
        "1",
        {
            "device_class": ENERGY_RESOURCES[resource]
            .rate_unit_class.device_classes[0]
            .value,
            "unit_of_measurement": rate_unit,
            "state_class": "measurement",
        },
    )
    ctx = validate.ValidationContext(hass)
    issues = validate.ValidationIssues()

    ENERGY_RESOURCES[resource].validate_device(
        ctx,
        {"stat_consumption": "sensor.missing", "stat_rate": "sensor.device_rate"},
        issues,
    )
    await ctx.async_run()

    rate_issues = {
        issue_type
        for issue_type, issue in issues.issues.items()
        if ("sensor.device_rate", rate_unit) in issue.affected_entities
    }
    assert rate_issues == ({expected_issue} if expected_issue else set())


@pytest.mark.usefixtures("recorder_mock")
async def test_rate_sensor_combines_flow_rates(hass: HomeAssistant) -> None:
    """Test a rate sensor of a flow rate combines the sensors in L/min."""
    sensor = EnergyRateSensor(
        "water",
        VOLUME_FLOW_RATE_UNITS,
        {"stat_rate_from": "sensor.flow_in", "stat_rate_to": "sensor.flow_out"},
        "unique_id",
        "sensor.water_net_flow",
    )
    sensor.hass = hass
    hass.states.async_set(
        "sensor.flow_in",
        "1.2",
        {"unit_of_measurement": UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR},
    )
    hass.states.async_set(
        "sensor.flow_out",
        "5",
        {"unit_of_measurement": UnitOfVolumeFlowRate.LITERS_PER_MINUTE},
    )

    sensor._update_state()

    assert sensor.device_class is SensorDeviceClass.VOLUME_FLOW_RATE
    assert sensor.native_unit_of_measurement == UnitOfVolumeFlowRate.LITERS_PER_MINUTE
    assert sensor.native_value == pytest.approx(15)


@pytest.mark.usefixtures("recorder_mock")
async def test_rate_sensor_inverts_flow_rate(hass: HomeAssistant) -> None:
    """Test a rate sensor of a flow rate inverts the sensor in its own unit."""
    sensor = EnergyRateSensor(
        "water",
        VOLUME_FLOW_RATE_UNITS,
        {"stat_rate_inverted": "sensor.flow"},
        "unique_id",
        "sensor.flow_inverted",
    )
    sensor.hass = hass
    hass.states.async_set(
        "sensor.flow",
        "3",
        {"unit_of_measurement": UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR},
    )

    sensor._update_state()

    assert sensor.native_unit_of_measurement == (
        UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
    )
    assert sensor.native_value == -3
