"""Test the resources of the energy integration."""

from typing import Any
from unittest.mock import patch

import pytest

from homeassistant.components.energy import DOMAIN, data, sensor, validate
from homeassistant.components.energy.const import LEGACY_SOURCE_TYPES
from homeassistant.components.energy.resources import (
    ENERGY_RESOURCES,
    EnergyResource,
    UnitClassSpec,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    EntityStateAttribute,
    UnitOfMass,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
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
    """Test the source types of the resources match the v1 preferences."""
    assert {
        (key, source_type)
        for key, resource in ENERGY_RESOURCES.items()
        for source_type in resource.source_schemas()
    } == set(LEGACY_SOURCE_TYPES.values())


def test_custom_resource_units() -> None:
    """Test a resource derives its converters and price units from its specs."""
    assert PELLETS.usage_converter(UnitOfMass.GRAMS) is MassConverter
    assert PELLETS.usage_converter(UnitOfVolume.LITERS) is VolumeConverter
    assert PELLETS.price_units == ("/kg", "/g", "/lb", "/L", "/m³")
    # A price without a unit is not converted when the meter has several classes
    assert PELLETS.default_price_unit(METRIC_SYSTEM) is None
    assert WOOD.default_price_unit(METRIC_SYSTEM) == UnitOfMass.KILOGRAMS
    assert WOOD.default_price_unit(US_CUSTOMARY_SYSTEM) == UnitOfMass.POUNDS


@pytest.mark.usefixtures("recorder_mock")
async def test_cost_sensor_converts_mass_price(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the cost sensor converts a price per mass unit through Home Assistant."""
    hass.states.async_set(
        "sensor.pellets",
        "10",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.WEIGHT,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfMass.KILOGRAMS,
            "state_class": SensorStateClass.TOTAL_INCREASING,
        },
    )
    hass.states.async_set(
        "sensor.pellets_price",
        "0.5",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: f"EUR/{UnitOfMass.GRAMS}"},
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "data": {
            **data.EnergyManager.default_preferences(),
            "sources": [
                {
                    "resource": "pellets",
                    "type": "meter",
                    "stat_energy_from": "sensor.pellets",
                    "stat_cost": None,
                    "entity_energy_price": "sensor.pellets_price",
                    "number_energy_price": None,
                }
            ],
        },
    }

    with (
        patch.dict(ENERGY_RESOURCES, {"pellets": PELLETS}),
        patch.object(
            sensor,
            "SOURCE_ADAPTERS",
            (*sensor.SOURCE_ADAPTERS, *PELLETS.cost_adapters()),
        ),
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

        cost_state = hass.states.get("sensor.pellets_cost")
        assert cost_state is not None
        assert cost_state.state == "0.0"

        hass.states.async_set(
            "sensor.pellets",
            "12",
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.WEIGHT,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfMass.KILOGRAMS,
                "state_class": SensorStateClass.TOTAL_INCREASING,
            },
        )
        await hass.async_block_till_done()

        cost_state = hass.states.get("sensor.pellets_cost")
        assert cost_state is not None
        assert float(cost_state.state) == pytest.approx(1000.0)

        hass.states.async_set(
            "sensor.pellets_price",
            "0.5",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: f"EUR/{UnitOfVolume.LITERS}"},
        )
        hass.states.async_set(
            "sensor.pellets",
            "15",
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.WEIGHT,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfMass.KILOGRAMS,
                "state_class": SensorStateClass.TOTAL_INCREASING,
            },
        )
        await hass.async_block_till_done()

        cost_state = hass.states.get("sensor.pellets_cost")
        assert cost_state is not None
        assert float(cost_state.state) == pytest.approx(1000.0)
        assert "does not match price unit" in caplog.text


@pytest.mark.usefixtures("mock_energy_manager", "mock_get_metadata")
@pytest.mark.parametrize(
    ("price_unit", "expected_entities"),
    [
        pytest.param("EUR/L", {("sensor.pellets_price", "EUR/L")}, id="mismatch"),
        pytest.param("EUR/g", set(), id="same_unit_class"),
        pytest.param("EUR", set(), id="no_usage_unit"),
    ],
)
async def test_validate_custom_resource_price_unit_mismatch(
    hass: HomeAssistant,
    price_unit: str,
    expected_entities: set[tuple[str, str]],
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
            "resource": "pellets",
            "type": "meter",
            "stat_energy_from": "sensor.pellets",
            "stat_cost": None,
            "entity_energy_price": "sensor.pellets_price",
            "number_energy_price": None,
        },
        [],
        issues,
    )
    await ctx.async_run()

    affected = {
        entity
        for issue_type, issue in issues.issues.items()
        if issue_type == "entity_pellets_price_unit_mismatch"
        for entity in issue.affected_entities
    }
    assert affected == expected_entities


@pytest.mark.usefixtures("mock_energy_manager", "mock_get_metadata")
@pytest.mark.parametrize(
    ("resource", "rate_unit", "expected_issues"),
    [
        pytest.param("electricity", "W", set(), id="electricity_valid"),
        pytest.param(
            "electricity",
            "L/min",
            {"entity_unexpected_unit_power"},
            id="electricity_invalid",
        ),
        pytest.param("water", "L/min", set(), id="water_valid"),
        pytest.param(
            "water",
            "W",
            {"entity_unexpected_unit_volume_flow_rate"},
            id="water_invalid",
        ),
    ],
)
async def test_validate_device_rate(
    hass: HomeAssistant,
    resource: str,
    rate_unit: str,
    expected_issues: set[str],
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
    assert rate_issues == expected_issues


@pytest.mark.usefixtures("recorder_mock")
async def test_rate_sensor_combines_flow_rates(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a rate sensor of a flow rate combines the sensors in L/min."""
    hass.states.async_set(
        "sensor.flow_in",
        "1.2",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: (
                UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
            )
        },
    )
    hass.states.async_set(
        "sensor.flow_out",
        "5",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: (
                UnitOfVolumeFlowRate.LITERS_PER_MINUTE
            )
        },
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "data": {
            **data.EnergyManager.default_preferences(),
            "sources": [
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water",
                    "stat_cost": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                    "rate_config": {
                        "stat_rate_from": "sensor.flow_in",
                        "stat_rate_to": "sensor.flow_out",
                    },
                }
            ],
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_water_flow_in_flow_out_net_power")
    assert state is not None
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.VOLUME_FLOW_RATE
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfVolumeFlowRate.LITERS_PER_MINUTE
    )
    assert float(state.state) == pytest.approx(15.0)

    hass.states.async_set(
        "sensor.flow_out",
        "10",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: (
                UnitOfVolumeFlowRate.LITERS_PER_MINUTE
            )
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.energy_water_flow_in_flow_out_net_power")
    assert state is not None
    assert float(state.state) == pytest.approx(10.0)


@pytest.mark.usefixtures("recorder_mock")
async def test_rate_sensor_inverts_flow_rate(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a rate sensor of a flow rate inverts the sensor in its own unit."""
    hass.states.async_set(
        "sensor.flow",
        "3",
        {
            EntityStateAttribute.UNIT_OF_MEASUREMENT: (
                UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
            )
        },
    )
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "data": {
            **data.EnergyManager.default_preferences(),
            "sources": [
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water",
                    "stat_cost": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                    "rate_config": {"stat_rate_inverted": "sensor.flow"},
                }
            ],
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    state = hass.states.get("sensor.flow_inverted")
    assert state is not None
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.VOLUME_FLOW_RATE
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
    )
    assert float(state.state) == pytest.approx(-3.0)


@pytest.mark.usefixtures("recorder_mock")
async def test_unknown_resource_skipped(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test an unknown stored resource does not break setup or validation."""
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "data": {
            **data.EnergyManager.default_preferences(),
            "sources": [
                {
                    "resource": "unknown_future_resource",
                    "type": "meter",
                    "stat_energy_from": "sensor.future",
                    "rate_config": {"stat_rate_inverted": "sensor.future_rate"},
                },
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water",
                    "rate_config": {"stat_rate_inverted": "sensor.water_flow"},
                },
            ],
            "devices": [
                {
                    "resource": "unknown_future_resource",
                    "stat_consumption": "sensor.future_device",
                }
            ],
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    # The sources after the unknown one still get their sensors
    assert hass.states.get("sensor.water_flow_inverted") is not None

    validation = (await validate.async_validate(hass)).as_dict()
    assert validation["sources"][0] == []
    assert validation["devices"] == [[]]
