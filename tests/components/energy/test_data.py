"""Test energy data storage and migration."""

from typing import Any

import probatio
import pytest

from homeassistant.components.energy.data import (
    BATTERY_SOURCE_SCHEMA,
    FLOW_FROM_GRID_SOURCE_SCHEMA,
    FLOW_TO_GRID_SOURCE_SCHEMA,
    GAS_SOURCE_SCHEMA,
    HEAT_SOURCE_SCHEMA,
    POWER_CONFIG_SCHEMA,
    STORAGE_MINOR_VERSION,
    STORAGE_VERSION,
    WATER_SOURCE_SCHEMA,
    EnergyManager,
    source_id_prefix,
    source_to_legacy,
)
from homeassistant.components.energy.resources import (
    ENERGY_SOURCE_SCHEMA,
    FIXED_COSTS_SCHEMA,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, storage


async def test_energy_preferences_no_migration_needed(hass: HomeAssistant) -> None:
    """Test that data of the current version doesn't get migrated."""
    new_data = {
        "sources": [],
        "devices": [
            {
                "resource": "water",
                "stat_consumption": "sensor.water_meter",
                "name": "Water heater",
            }
        ],
        "fixed_costs": [],
    }

    old_store = storage.Store(
        hass, STORAGE_VERSION, "energy", minor_version=STORAGE_MINOR_VERSION
    )
    await old_store.async_save(new_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data == new_data


async def test_energy_preferences_load_resolves_renamed_power_sensor(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a stale stat_rate is pointed at the renamed power sensor on load."""
    entity_registry.async_get_or_create(
        "sensor",
        "energy",
        "energy_power_battery_inverted_sensor_battery_power",
        suggested_object_id="renamed_power",
    )
    hass_storage["energy"] = {
        "version": 1,
        "minor_version": 3,
        "key": "energy",
        "data": {
            "energy_sources": [
                {
                    "type": "battery",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "power_config": {"stat_rate_inverted": "sensor.battery_power"},
                    "stat_rate": "sensor.battery_power_inverted",
                }
            ],
            "device_consumption": [],
            "device_consumption_water": [],
        },
    }

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert manager.data["sources"][0]["stat_rate"] == "sensor.renamed_power"


async def test_energy_preferences_migration_from_version_1_6(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that power transforms of external statistics are removed."""
    grid_external = {"type": "grid", "stat_energy_from": "external:grid_import"}
    battery_external = {
        "type": "battery",
        "stat_energy_from": "sensor.battery_energy_from",
        "stat_energy_to": "sensor.battery_energy_to",
    }
    grid_standard = {
        "stat_energy_from": "sensor.grid_import",
        "stat_rate": "external:grid_power",
    }
    battery_entity = {
        "stat_energy_from": "sensor.battery_2_energy_from",
        "stat_energy_to": "sensor.battery_2_energy_to",
        "stat_rate": "sensor.battery_power_inverted",
    }
    hass_storage["energy"] = {
        "version": 1,
        "minor_version": 6,
        "key": "energy",
        "data": {
            "energy_sources": [
                {
                    **grid_external,
                    "power_config": {
                        "stat_rate_from": "external:grid_import_power",
                        "stat_rate_to": "external:grid_export_power",
                    },
                    "stat_rate": (
                        "sensor.energy_grid_external:grid_import_power"
                        "_external:grid_export_power_net_power"
                    ),
                },
                {
                    **battery_external,
                    "power_config": {"stat_rate_inverted": "external:battery_power"},
                    "stat_rate": "sensor.external:battery_power_inverted",
                },
                {
                    "type": "grid",
                    "stat_energy_from": None,
                    "stat_energy_to": None,
                    "power_config": {"stat_rate_inverted": "external:grid_power"},
                    "stat_rate": "sensor.external:grid_power_inverted",
                },
                {
                    **grid_standard,
                    "type": "grid",
                    "power_config": {"stat_rate": "external:grid_power"},
                },
                {
                    **battery_entity,
                    "type": "battery",
                    "power_config": {"stat_rate_inverted": "sensor.Battery_Power"},
                },
            ],
            "device_consumption": [],
            "device_consumption_water": [],
            "device_consumption_gas": [],
            "fixed_costs": [],
        },
    }

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert manager.data["sources"] == [
        {**grid_external, "resource": "electricity", "type": "meter"},
        {**battery_external, "resource": "electricity", "type": "storage"},
        {
            **grid_standard,
            "resource": "electricity",
            "type": "meter",
            "rate_config": {"stat_rate": "external:grid_power"},
        },
        {
            **battery_entity,
            "resource": "electricity",
            "type": "storage",
            "rate_config": {"stat_rate_inverted": "sensor.Battery_Power"},
        },
    ]


async def test_energy_preferences_default(hass: HomeAssistant) -> None:
    """Test default preferences."""
    assert EnergyManager.default_preferences() == {
        "sources": [],
        "devices": [],
        "fixed_costs": [],
    }


async def test_energy_preferences_empty_store(hass: HomeAssistant) -> None:
    """Test loading with no existing data."""
    manager = EnergyManager(hass)
    await manager.async_initialize()

    # Verify data is None when no existing data
    assert manager.data is None


async def test_energy_preferences_migration_from_version_1_1(
    hass: HomeAssistant,
) -> None:
    """Test migrating data from v1.1, without device_consumption_water."""
    old_data = {
        "energy_sources": [],
        "device_consumption": [],
    }

    # Save with old version (1.1) - migration will run
    old_store = storage.Store(hass, 1, "energy", minor_version=1)
    await old_store.async_save(old_data)

    # Load with manager - should trigger migration
    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data == {"sources": [], "devices": [], "fixed_costs": []}


async def test_energy_preferences_migration_from_version_1_3(
    hass: HomeAssistant,
) -> None:
    """Test migrating data from v1.3, without device_consumption_gas."""
    old_data = {
        "energy_sources": [],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    # Save with old version (1.3) - migration will run
    old_store = storage.Store(hass, 1, "energy", minor_version=3)
    await old_store.async_save(old_data)

    # Load with manager - should trigger migration
    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data == {"sources": [], "devices": [], "fixed_costs": []}


async def test_energy_preferences_migration_from_version_1_4(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that cost_adjustment_day is removed when migrating from v1.4 to v1.5."""
    grid_source = {
        "type": "grid",
        "stat_energy_from": "sensor.grid_import",
        "stat_energy_to": None,
        "stat_cost": None,
        "stat_compensation": None,
        "entity_energy_price": None,
        "number_energy_price": 0.15,
        "entity_energy_price_export": None,
        "number_energy_price_export": None,
    }
    gas_source = {"type": "gas", "stat_energy_from": "sensor.gas"}
    hass_storage["energy"] = {
        "version": 1,
        "minor_version": 4,
        "key": "energy",
        "data": {
            "energy_sources": [{**grid_source, "cost_adjustment_day": 0.5}, gas_source],
            "device_consumption": [],
            "device_consumption_water": [],
            "device_consumption_gas": [],
        },
    }

    manager = EnergyManager(hass)
    await manager.async_initialize()

    migrated = [
        {**grid_source, "resource": "electricity", "type": "meter"},
        {**gas_source, "resource": "gas", "type": "meter"},
    ]
    assert manager.data is not None
    assert manager.data["sources"] == migrated
    assert hass_storage["energy"]["minor_version"] == STORAGE_MINOR_VERSION
    assert hass_storage["energy"]["data"]["sources"] == migrated


async def test_energy_preferences_migration_from_version_1_7(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test migrating data from v1.7, without device_consumption_heat."""
    hass_storage["energy"] = {
        "version": 1,
        "minor_version": 7,
        "key": "energy",
        "data": {
            "energy_sources": [],
            "device_consumption": [],
            "device_consumption_water": [],
            "device_consumption_gas": [],
            "fixed_costs": [],
        },
    }

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data == {"sources": [], "devices": [], "fixed_costs": []}


@pytest.mark.parametrize("minor_version", range(1, 9))
async def test_energy_preferences_migration_to_version_2(
    hass: HomeAssistant, hass_storage: dict[str, Any], minor_version: int
) -> None:
    """Test the sources, devices and fixed costs are migrated to version 2."""
    grid = {
        "stat_energy_from": "sensor.grid_import",
        "stat_energy_to": "sensor.grid_export",
        "stat_cost": None,
        "entity_energy_price": None,
        "number_energy_price": 0.3,
        "stat_compensation": None,
        "entity_energy_price_export": None,
        "number_energy_price_export": None,
        "stat_rate": "sensor.grid_power",
    }
    grid_power = {"stat_rate": "sensor.grid_power"}
    solar = {"stat_energy_from": "sensor.solar", "config_entry_solar_forecast": None}
    battery = {
        "stat_energy_from_grid": "sensor.battery_from_grid",
        "stat_energy_from_solar": "sensor.battery_from_solar",
        "stat_energy_to_home": "sensor.battery_to_home",
        "stat_rate": (
            "sensor.energy_battery_battery_from_grid_power_battery_to_home_power"
            "_net_power"
        ),
    }
    battery_power = {
        "stat_rate_from_grid": "sensor.battery_from_grid_power",
        "stat_rate_to_home": "sensor.battery_to_home_power",
    }
    home = {"stat_energy_to": "sensor.home"}
    meter = {
        "stat_cost": None,
        "entity_energy_price": None,
        "number_energy_price": None,
    }
    fixed_cost = {
        "id": "standing_charge",
        "name": "Standing charge",
        "number_amount": 0.62,
        "entity_amount": None,
        "period": "day",
    }
    hass_storage["energy"] = {
        "version": 1,
        "minor_version": minor_version,
        "key": "energy",
        "data": {
            "energy_sources": [
                {"type": "grid", **grid, "power_config": grid_power},
                {"type": "solar", **solar},
                {"type": "battery", **battery, "power_config": battery_power},
                {"type": "home", **home},
                {"type": "gas", "stat_energy_from": "sensor.gas", **meter},
                {"type": "water", "stat_energy_from": "sensor.water", **meter},
                {"type": "heat", "stat_energy_from": "sensor.heat", **meter},
            ],
            "device_consumption": [
                {"stat_consumption": "sensor.fridge", "name": "Fridge"}
            ],
            "device_consumption_water": [{"stat_consumption": "sensor.shower"}],
            "device_consumption_gas": [{"stat_consumption": "sensor.stove"}],
            "device_consumption_heat": [
                {"stat_consumption": "sensor.radiator", "stat_rate": "sensor.heat"}
            ],
            "fixed_costs": [
                {**fixed_cost, "type": "grid"},
                {**fixed_cost, "id": "gas_standing_charge", "type": "gas"},
            ],
        },
    }

    manager = EnergyManager(hass)
    await manager.async_initialize()

    migrated = {
        "sources": [
            {
                "resource": "electricity",
                "type": "meter",
                **grid,
                "rate_config": grid_power,
            },
            {"resource": "electricity", "type": "production", **solar},
            {
                "resource": "electricity",
                "type": "storage",
                **battery,
                "rate_config": battery_power,
            },
            {"resource": "electricity", "type": "home", **home},
            {
                "resource": "gas",
                "type": "meter",
                "stat_energy_from": "sensor.gas",
                **meter,
            },
            {
                "resource": "water",
                "type": "meter",
                "stat_energy_from": "sensor.water",
                **meter,
            },
            {
                "resource": "heat",
                "type": "meter",
                "stat_energy_from": "sensor.heat",
                **meter,
            },
        ],
        "devices": [
            {
                "resource": "electricity",
                "stat_consumption": "sensor.fridge",
                "name": "Fridge",
            },
            {"resource": "gas", "stat_consumption": "sensor.stove"},
            {"resource": "water", "stat_consumption": "sensor.shower"},
            {
                "resource": "heat",
                "stat_consumption": "sensor.radiator",
                "stat_rate": "sensor.heat",
            },
        ],
        "fixed_costs": [
            {**fixed_cost, "resource": "electricity"},
            {**fixed_cost, "id": "gas_standing_charge", "resource": "gas"},
        ],
    }
    assert manager.data == migrated
    assert hass_storage["energy"]["version"] == STORAGE_VERSION
    assert hass_storage["energy"]["minor_version"] == STORAGE_MINOR_VERSION
    assert hass_storage["energy"]["data"] == migrated


async def test_battery_power_config_inverted_sets_stat_rate(
    hass: HomeAssistant,
) -> None:
    """Test battery with inverted power_config sets stat_rate."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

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

    # Verify stat_rate was set to the expected entity_id
    assert manager.data is not None
    assert len(manager.data["sources"]) == 1
    source = manager.data["sources"][0]
    assert source["stat_rate"] == "sensor.battery_power_inverted"
    # Verify power_config is preserved
    assert source["rate_config"] == {"stat_rate_inverted": "sensor.battery_power"}


async def test_battery_power_config_two_sensors_sets_stat_rate(
    hass: HomeAssistant,
) -> None:
    """Test that battery with two-sensor power_config sets stat_rate."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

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

    assert manager.data is not None
    source = manager.data["sources"][0]
    # Entity ID includes discharge sensor name to avoid collisions
    assert (
        source["stat_rate"]
        == "sensor.energy_battery_battery_discharge_battery_charge_net_power"
    )


async def test_battery_stat_soc_round_trip(
    hass: HomeAssistant,
) -> None:
    """Test that battery stat_soc is preserved through async_update."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "stat_soc": "sensor.battery_state_of_charge",
                }
            ],
        }
    )

    assert manager.data is not None
    source = manager.data["sources"][0]
    assert source["stat_soc"] == "sensor.battery_state_of_charge"


@pytest.mark.parametrize(
    "capacity_config",
    [
        pytest.param({"capacity": 13.5}, id="manual"),
        pytest.param({"entity_capacity": "sensor.battery_capacity"}, id="sensor"),
    ],
)
async def test_battery_capacity_round_trip(
    hass: HomeAssistant,
    capacity_config: dict[str, float | str],
) -> None:
    """Test that battery capacity is preserved through async_update."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    battery_source = {
        "resource": "electricity",
        "type": "storage",
        "stat_energy_from": "sensor.battery_energy_from",
        "stat_energy_to": "sensor.battery_energy_to",
        **capacity_config,
    }
    sources = ENERGY_SOURCE_SCHEMA([battery_source])

    await manager.async_update({"sources": sources})

    assert manager.data is not None
    assert manager.data["sources"][0] == battery_source


@pytest.mark.parametrize(
    "capacity_config",
    [
        pytest.param({"capacity": 0}, id="zero"),
        pytest.param({"capacity": -1}, id="negative"),
        pytest.param(
            {"capacity": 13.5, "entity_capacity": "sensor.battery_capacity"},
            id="both",
        ),
        pytest.param({"entity_capacity": "invalid"}, id="invalid-entity"),
        pytest.param({"entity_capacity": ""}, id="empty-entity"),
        pytest.param({"entity_capacity": "number.capacity"}, id="wrong-domain"),
    ],
)
def test_battery_capacity_invalid(capacity_config: dict[str, float | str]) -> None:
    """Reject invalid or ambiguous battery capacity sources."""
    with pytest.raises(probatio.Invalid):
        BATTERY_SOURCE_SCHEMA(
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from": "sensor.battery_energy_from",
                "stat_energy_to": "sensor.battery_energy_to",
                **capacity_config,
            }
        )


async def test_grid_power_config_inverted_sets_stat_rate(
    hass: HomeAssistant,
) -> None:
    """Test that grid with inverted power_config sets stat_rate."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": None,
                    "stat_cost": None,
                    "stat_compensation": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                    "entity_energy_price_export": None,
                    "number_energy_price_export": None,
                    "rate_config": {
                        "stat_rate_inverted": "sensor.grid_power",
                    },
                }
            ],
        }
    )

    assert manager.data is not None
    grid_source = manager.data["sources"][0]
    assert grid_source["stat_rate"] == "sensor.grid_power_inverted"


async def test_power_config_standard_uses_stat_rate_directly(
    hass: HomeAssistant,
) -> None:
    """Test that power_config with standard stat_rate uses it directly."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "rate_config": {
                        "stat_rate": "sensor.battery_power",
                    },
                }
            ],
        }
    )

    assert manager.data is not None
    source = manager.data["sources"][0]
    # stat_rate should be set directly from power_config.stat_rate
    assert source["stat_rate"] == "sensor.battery_power"


async def test_battery_without_power_config_unchanged(hass: HomeAssistant) -> None:
    """Test that battery without power_config is unchanged."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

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

    assert manager.data is not None
    source = manager.data["sources"][0]
    assert source["stat_rate"] == "sensor.battery_power"
    assert "rate_config" not in source


async def test_power_config_takes_precedence_over_stat_rate(
    hass: HomeAssistant,
) -> None:
    """Test that power_config takes precedence when both are provided."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    # Frontend sends both stat_rate and power_config
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "stat_rate": "sensor.battery_power",  # This should be ignored
                    "rate_config": {
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
        }
    )

    assert manager.data is not None
    source = manager.data["sources"][0]
    # stat_rate should be overwritten to point to the generated inverted sensor
    assert source["stat_rate"] == "sensor.battery_power_inverted"


async def test_power_config_validation_empty() -> None:
    """Test that empty power_config raises validation error."""
    with pytest.raises(
        probatio.Invalid, match="rate_config must have at least one option"
    ):
        POWER_CONFIG_SCHEMA({})


async def test_power_config_validation_multiple_methods() -> None:
    """Test that power_config with multiple methods raises validation error."""
    # Both stat_rate and stat_rate_inverted (should fail due to Exclusive)
    with pytest.raises(probatio.Invalid):
        POWER_CONFIG_SCHEMA(
            {
                "stat_rate": "sensor.power",
                "stat_rate_inverted": "sensor.power",
            }
        )

    # Both stat_rate and stat_rate_from/to (should fail due to Exclusive)
    with pytest.raises(probatio.Invalid):
        POWER_CONFIG_SCHEMA(
            {
                "stat_rate": "sensor.power",
                "stat_rate_from": "sensor.discharge",
                "stat_rate_to": "sensor.charge",
            }
        )

    # Both stat_rate_inverted and stat_rate_from/to (should fail due to Exclusive)
    with pytest.raises(probatio.Invalid):
        POWER_CONFIG_SCHEMA(
            {
                "stat_rate_inverted": "sensor.power",
                "stat_rate_from": "sensor.discharge",
                "stat_rate_to": "sensor.charge",
            }
        )


async def test_flow_from_validation_multiple_prices() -> None:
    """Test that flow_from validation rejects both entity and number price."""
    # Both entity_energy_price and number_energy_price should fail
    with pytest.raises(
        probatio.Invalid,
        match="Define either an entity or a fixed number for the price",
    ):
        FLOW_FROM_GRID_SOURCE_SCHEMA(
            {
                "stat_energy_from": "sensor.energy",
                "entity_energy_price": "sensor.price",
                "number_energy_price": 0.15,
            }
        )


async def test_energy_sources_validation_multiple_grids() -> None:
    """Test that multiple grid sources are allowed (like batteries)."""
    # Multiple grid sources should now pass validation
    result = ENERGY_SOURCE_SCHEMA(
        [
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.grid1_import",
                "stat_energy_to": "sensor.grid1_export",
            },
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.grid2_import",
                "stat_energy_to": None,
            },
        ]
    )
    assert len(result) == 2
    assert result[0]["stat_energy_from"] == "sensor.grid1_import"
    assert result[1]["stat_energy_from"] == "sensor.grid2_import"


async def test_power_config_validation_passes() -> None:
    """Test that valid power_config passes validation."""
    # Test standard stat_rate
    result = POWER_CONFIG_SCHEMA({"stat_rate": "sensor.power"})
    assert result == {"stat_rate": "sensor.power"}

    # Test inverted
    result = POWER_CONFIG_SCHEMA({"stat_rate_inverted": "sensor.power"})
    assert result == {"stat_rate_inverted": "sensor.power"}

    # Test two-sensor combined
    result = POWER_CONFIG_SCHEMA(
        {"stat_rate_from": "sensor.discharge", "stat_rate_to": "sensor.charge"}
    )
    assert result == {
        "stat_rate_from": "sensor.discharge",
        "stat_rate_to": "sensor.charge",
    }

    # Test standard stat_rate allows external statistics
    result = POWER_CONFIG_SCHEMA({"stat_rate": "external:grid_power"})
    assert result == {"stat_rate": "external:grid_power"}

    # Test mixed case entity IDs are kept as they are
    result = POWER_CONFIG_SCHEMA({"stat_rate_inverted": "sensor.Grid_Power"})
    assert result == {"stat_rate_inverted": "sensor.Grid_Power"}


@pytest.mark.parametrize(
    "rate_config",
    [
        pytest.param(
            {"stat_rate_inverted": "external:grid_power"},
            id="inverted_external",
        ),
        pytest.param(
            {
                "stat_rate_from": "external:grid_import",
                "stat_rate_to": "external:grid_export",
            },
            id="two_sensors_both_external",
        ),
        pytest.param(
            {
                "stat_rate_from": "external:grid_import",
                "stat_rate_to": "sensor.grid_export",
            },
            id="two_sensors_from_external",
        ),
        pytest.param(
            {
                "stat_rate_from": "sensor.grid_import",
                "stat_rate_to": "external:grid_export",
            },
            id="two_sensors_to_external",
        ),
    ],
)
async def test_power_config_rejects_external_stats_for_transforms(
    rate_config: dict[str, str],
) -> None:
    """Test power_config rejects external statistics for transform sensors."""
    with pytest.raises(probatio.Invalid, match="Power sensor must be an entity"):
        POWER_CONFIG_SCHEMA(rate_config)


async def test_grid_power_config_standard_stat_rate(hass: HomeAssistant) -> None:
    """Test that grid with power_config using standard stat_rate works correctly."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": None,
                    "stat_cost": None,
                    "stat_compensation": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                    "entity_energy_price_export": None,
                    "number_energy_price_export": None,
                    "rate_config": {
                        "stat_rate": "sensor.grid_power",
                    },
                }
            ],
        }
    )

    assert manager.data is not None
    grid_source = manager.data["sources"][0]
    # stat_rate should be set directly from power_config.stat_rate
    assert grid_source["stat_rate"] == "sensor.grid_power"


async def test_grid_new_format_validates_correctly() -> None:
    """Test that new unified grid format validates correctly."""
    # Valid grid source with import and export
    result = ENERGY_SOURCE_SCHEMA(
        [
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.energy_import",
                "stat_energy_to": "sensor.energy_export",
                "stat_cost": None,
                "stat_compensation": None,
                "entity_energy_price": None,
                "number_energy_price": 0.15,
                "entity_energy_price_export": None,
                "number_energy_price_export": 0.08,
            },
        ]
    )
    assert len(result) == 1
    assert result[0]["stat_energy_from"] == "sensor.energy_import"
    assert result[0]["stat_energy_to"] == "sensor.energy_export"

    # Valid grid source with import only (no export)
    result = ENERGY_SOURCE_SCHEMA(
        [
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.energy_import",
                "stat_energy_to": None,
            },
        ]
    )
    assert result[0]["stat_energy_to"] is None


async def test_async_update_when_data_is_none(hass: HomeAssistant) -> None:
    """Test async_update when manager.data is None uses default preferences."""
    manager = EnergyManager(hass)
    await manager.async_initialize()

    # Ensure data is None (empty store)
    assert manager.data is None

    # Call async_update - should use default_preferences as base
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "production",
                    "stat_energy_from": "sensor.solar_energy",
                    "config_entry_solar_forecast": None,
                }
            ],
        }
    )

    # Verify data was created with the update and default fields
    assert manager.data is not None
    assert len(manager.data["sources"]) == 1
    assert manager.data["sources"][0]["type"] == "production"
    # Default fields should be present
    assert manager.data["devices"] == []
    assert manager.data["fixed_costs"] == []


async def test_grid_power_without_power_config(hass: HomeAssistant) -> None:
    """Test that grid without power_config is preserved unchanged."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": None,
                    "stat_cost": None,
                    "stat_compensation": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                    "entity_energy_price_export": None,
                    "number_energy_price_export": None,
                    # No power_config, just stat_rate directly
                    "stat_rate": "sensor.grid_power",
                }
            ],
        }
    )

    assert manager.data is not None
    grid_source = manager.data["sources"][0]
    # stat_rate should be preserved unchanged
    assert grid_source["stat_rate"] == "sensor.grid_power"
    assert "rate_config" not in grid_source


async def test_grid_migration_single_import_export(hass: HomeAssistant) -> None:
    """Test migration from legacy format with 1 import + 1 export creates 1 grid."""
    # Create legacy format data (v1.2) with flow_from/flow_to arrays
    old_data = {
        "energy_sources": [
            {
                "type": "grid",
                "flow_from": [
                    {
                        "stat_energy_from": "sensor.grid_import",
                        "stat_cost": "sensor.grid_cost",
                        "entity_energy_price": None,
                        "number_energy_price": None,
                    }
                ],
                "flow_to": [
                    {
                        "stat_energy_to": "sensor.grid_export",
                        "stat_compensation": None,
                        "entity_energy_price": "sensor.sell_price",
                        "number_energy_price": None,
                    }
                ],
                "cost_adjustment_day": 0.5,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    # Save with old version (1.2) - migration will run to upgrade to 1.3
    old_store = storage.Store(hass, 1, "energy", minor_version=2)
    await old_store.async_save(old_data)

    # Load with manager - should trigger migration
    manager = EnergyManager(hass)
    await manager.async_initialize()

    # Verify migration created unified grid source
    assert manager.data is not None
    assert len(manager.data["sources"]) == 1

    grid = manager.data["sources"][0]
    assert (grid["resource"], grid["type"]) == ("electricity", "meter")
    assert grid["stat_energy_from"] == "sensor.grid_import"
    assert grid["stat_energy_to"] == "sensor.grid_export"
    assert grid["stat_cost"] == "sensor.grid_cost"
    assert grid["stat_compensation"] is None
    assert grid["entity_energy_price"] is None
    assert grid["entity_energy_price_export"] == "sensor.sell_price"
    assert "cost_adjustment_day" not in grid

    # Should not have legacy fields
    assert "flow_from" not in grid
    assert "flow_to" not in grid


async def test_grid_migration_multiple_imports_exports_paired(
    hass: HomeAssistant,
) -> None:
    """Test migration with 2 imports + 2 exports creates 2 paired grids."""
    old_data = {
        "energy_sources": [
            {
                "type": "grid",
                "flow_from": [
                    {
                        "stat_energy_from": "sensor.grid_import_1",
                        "stat_cost": None,
                        "entity_energy_price": None,
                        "number_energy_price": 0.15,
                    },
                    {
                        "stat_energy_from": "sensor.grid_import_2",
                        "stat_cost": None,
                        "entity_energy_price": None,
                        "number_energy_price": 0.20,
                    },
                ],
                "flow_to": [
                    {
                        "stat_energy_to": "sensor.grid_export_1",
                        "stat_compensation": None,
                        "entity_energy_price": None,
                        "number_energy_price": 0.08,
                    },
                    {
                        "stat_energy_to": "sensor.grid_export_2",
                        "stat_compensation": None,
                        "entity_energy_price": None,
                        "number_energy_price": 0.05,
                    },
                ],
                "cost_adjustment_day": 0,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    old_store = storage.Store(hass, 1, "energy", minor_version=2)
    await old_store.async_save(old_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert len(manager.data["sources"]) == 2

    # First grid: paired import_1 with export_1
    grid1 = manager.data["sources"][0]
    assert grid1["stat_energy_from"] == "sensor.grid_import_1"
    assert grid1["stat_energy_to"] == "sensor.grid_export_1"
    assert grid1["number_energy_price"] == 0.15
    assert grid1["number_energy_price_export"] == 0.08

    # Second grid: paired import_2 with export_2
    grid2 = manager.data["sources"][1]
    assert grid2["stat_energy_from"] == "sensor.grid_import_2"
    assert grid2["stat_energy_to"] == "sensor.grid_export_2"
    assert grid2["number_energy_price"] == 0.20
    assert grid2["number_energy_price_export"] == 0.05


async def test_grid_migration_more_imports_than_exports(hass: HomeAssistant) -> None:
    """Test migration with 3 imports + 1 export creates 3 grids (first has export)."""
    old_data = {
        "energy_sources": [
            {
                "type": "grid",
                "flow_from": [
                    {"stat_energy_from": "sensor.import_1"},
                    {"stat_energy_from": "sensor.import_2"},
                    {"stat_energy_from": "sensor.import_3"},
                ],
                "flow_to": [
                    {"stat_energy_to": "sensor.export_1"},
                ],
                "cost_adjustment_day": 0,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    old_store = storage.Store(hass, 1, "energy", minor_version=2)
    await old_store.async_save(old_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert len(manager.data["sources"]) == 3

    # First grid: has both import and export
    grid1 = manager.data["sources"][0]
    assert grid1["stat_energy_from"] == "sensor.import_1"
    assert grid1["stat_energy_to"] == "sensor.export_1"

    # Second and third grids: import only
    grid2 = manager.data["sources"][1]
    assert grid2["stat_energy_from"] == "sensor.import_2"
    assert grid2["stat_energy_to"] is None

    grid3 = manager.data["sources"][2]
    assert grid3["stat_energy_from"] == "sensor.import_3"
    assert grid3["stat_energy_to"] is None


async def test_grid_migration_with_power(hass: HomeAssistant) -> None:
    """Test migration preserves power config from first grid.

    Note: stat_rate is regenerated from rate_config when the preferences are
    loaded, so a stale stat_rate from the legacy power array is replaced.
    """
    old_data = {
        "energy_sources": [
            {
                "type": "grid",
                "flow_from": [
                    {"stat_energy_from": "sensor.grid_import"},
                ],
                "flow_to": [
                    {"stat_energy_to": "sensor.grid_export"},
                ],
                "power": [
                    {
                        "stat_rate": "sensor.grid_power",
                        "power_config": {"stat_rate_inverted": "sensor.grid_power"},
                    }
                ],
                "cost_adjustment_day": 0,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    old_store = storage.Store(hass, 1, "energy", minor_version=2)
    await old_store.async_save(old_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    grid = manager.data["sources"][0]

    # Verify power_config is preserved as rate_config
    assert grid["rate_config"] == {"stat_rate_inverted": "sensor.grid_power"}

    assert grid["stat_rate"] == "sensor.grid_power_inverted"


async def test_grid_migration_import_only(hass: HomeAssistant) -> None:
    """Test migration with imports but no exports creates import-only grids."""
    old_data = {
        "energy_sources": [
            {
                "type": "grid",
                "flow_from": [
                    {"stat_energy_from": "sensor.grid_import"},
                ],
                "flow_to": [],
                "cost_adjustment_day": 0,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    old_store = storage.Store(hass, 1, "energy", minor_version=2)
    await old_store.async_save(old_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert len(manager.data["sources"]) == 1

    grid = manager.data["sources"][0]
    assert grid["stat_energy_from"] == "sensor.grid_import"
    assert grid["stat_energy_to"] is None


async def test_grid_migration_power_only(hass: HomeAssistant) -> None:
    """Test migration with only power configured (no import/export meters)."""
    old_data = {
        "energy_sources": [
            {
                "type": "grid",
                "flow_from": [],
                "flow_to": [],
                "power": [
                    {"stat_rate": "sensor.grid_power"},
                ],
                "cost_adjustment_day": 0.5,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    old_store = storage.Store(hass, 1, "energy", minor_version=2)
    await old_store.async_save(old_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert len(manager.data["sources"]) == 1

    grid = manager.data["sources"][0]
    assert (grid["resource"], grid["type"]) == ("electricity", "meter")
    # No import or export meters
    assert grid["stat_energy_from"] is None
    assert grid["stat_energy_to"] is None
    # Power is preserved
    assert grid["stat_rate"] == "sensor.grid_power"
    assert "cost_adjustment_day" not in grid


async def test_grid_new_format_no_migration_needed(hass: HomeAssistant) -> None:
    """Test that new format data doesn't get migrated."""
    new_data = {
        "energy_sources": [
            {
                "type": "grid",
                "stat_energy_from": "sensor.grid_import",
                "stat_energy_to": "sensor.grid_export",
                "stat_cost": None,
                "stat_compensation": None,
                "entity_energy_price": None,
                "number_energy_price": 0.15,
                "entity_energy_price_export": None,
                "number_energy_price_export": 0.08,
            }
        ],
        "device_consumption": [],
        "device_consumption_water": [],
    }

    # Save with current version (1.3)
    old_store = storage.Store(hass, 1, "energy", minor_version=3)
    await old_store.async_save(new_data)

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert len(manager.data["sources"]) == 1
    grid = manager.data["sources"][0]
    assert grid["stat_energy_from"] == "sensor.grid_import"
    assert grid["stat_energy_to"] == "sensor.grid_export"


async def test_grid_validation_single_import_price() -> None:
    """Test that grid validation rejects both entity and number import price."""
    with pytest.raises(
        probatio.Invalid,
        match="Define either an entity or a fixed number for import price",
    ):
        ENERGY_SOURCE_SCHEMA(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "entity_energy_price": "sensor.price",
                    "number_energy_price": 0.15,
                }
            ]
        )


async def test_grid_validation_single_export_price() -> None:
    """Test that grid validation rejects both entity and number export price."""
    with pytest.raises(
        probatio.Invalid,
        match="Define either an entity or a fixed number for export price",
    ):
        ENERGY_SOURCE_SCHEMA(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": "sensor.grid_export",
                    "entity_energy_price_export": "sensor.sell_price",
                    "number_energy_price_export": 0.08,
                }
            ]
        )


async def test_flow_from_rejects_entity_price_for_external_stat() -> None:
    """Test that entity_energy_price is rejected for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        FLOW_FROM_GRID_SOURCE_SCHEMA(
            {
                "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
                "entity_energy_price": "input_number.electricity_rate",
            }
        )


async def test_flow_from_rejects_number_price_for_external_stat() -> None:
    """Test that number_energy_price is rejected for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        FLOW_FROM_GRID_SOURCE_SCHEMA(
            {
                "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
                "number_energy_price": 0.15,
            }
        )


async def test_flow_from_allows_stat_cost_for_external_stat() -> None:
    """Test that stat_cost is allowed for external statistics."""
    result = FLOW_FROM_GRID_SOURCE_SCHEMA(
        {
            "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
            "stat_cost": "opower:utility_elec_12345_energy_cost",
            "entity_energy_price": None,
            "number_energy_price": None,
        }
    )
    assert result["stat_energy_from"] == "opower:utility_elec_12345_energy_consumption"
    assert result["stat_cost"] == "opower:utility_elec_12345_energy_cost"


async def test_flow_from_allows_no_cost_for_external_stat() -> None:
    """Test that external statistics with no cost config are allowed."""
    result = FLOW_FROM_GRID_SOURCE_SCHEMA(
        {
            "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
            "entity_energy_price": None,
            "number_energy_price": None,
        }
    )
    assert result["stat_energy_from"] == "opower:utility_elec_12345_energy_consumption"


async def test_flow_to_rejects_entity_price_for_external_stat() -> None:
    """Test that entity_energy_price is rejected for external export statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        FLOW_TO_GRID_SOURCE_SCHEMA(
            {
                "stat_energy_to": "external:grid_export",
                "entity_energy_price": "sensor.sell_price",
            }
        )


async def test_flow_to_rejects_number_price_for_external_stat() -> None:
    """Test that number_energy_price is rejected for external export statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        FLOW_TO_GRID_SOURCE_SCHEMA(
            {
                "stat_energy_to": "external:grid_export",
                "number_energy_price": 0.08,
            }
        )


async def test_grid_rejects_entity_price_for_external_import_stat() -> None:
    """Test that grid schema rejects entity price for external import stats."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        ENERGY_SOURCE_SCHEMA(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
                    "entity_energy_price": "input_number.electricity_rate",
                }
            ]
        )


async def test_grid_rejects_number_price_for_external_export_stat() -> None:
    """Test that grid schema rejects number price for external export stats."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        ENERGY_SOURCE_SCHEMA(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_to": "external:grid_export",
                    "number_energy_price_export": 0.08,
                }
            ]
        )


async def test_grid_allows_stat_cost_for_external_stat() -> None:
    """Test that grid schema allows stat_cost with external statistics."""
    result = ENERGY_SOURCE_SCHEMA(
        [
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
                "stat_cost": "opower:utility_elec_12345_energy_cost",
            }
        ]
    )
    assert (
        result[0]["stat_energy_from"] == "opower:utility_elec_12345_energy_consumption"
    )
    assert result[0]["stat_cost"] == "opower:utility_elec_12345_energy_cost"


async def test_gas_rejects_entity_price_for_external_stat() -> None:
    """Test that gas schema rejects entity price for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        GAS_SOURCE_SCHEMA(
            {
                "resource": "gas",
                "type": "meter",
                "stat_energy_from": "external:gas_consumption",
                "entity_energy_price": "sensor.gas_price",
            }
        )


async def test_gas_rejects_number_price_for_external_stat() -> None:
    """Test that gas schema rejects number price for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        GAS_SOURCE_SCHEMA(
            {
                "resource": "gas",
                "type": "meter",
                "stat_energy_from": "external:gas_consumption",
                "number_energy_price": 1.50,
            }
        )


async def test_water_rejects_entity_price_for_external_stat() -> None:
    """Test that water schema rejects entity price for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        WATER_SOURCE_SCHEMA(
            {
                "resource": "water",
                "type": "meter",
                "stat_energy_from": "external:water_consumption",
                "entity_energy_price": "sensor.water_price",
            }
        )


async def test_water_rejects_number_price_for_external_stat() -> None:
    """Test that water schema rejects number price for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        WATER_SOURCE_SCHEMA(
            {
                "resource": "water",
                "type": "meter",
                "stat_energy_from": "external:water_consumption",
                "number_energy_price": 0.005,
            }
        )


async def test_flow_from_allows_price_with_stat_cost_for_external_stat() -> None:
    """Test that price fields are allowed when stat_cost is already set."""
    result = FLOW_FROM_GRID_SOURCE_SCHEMA(
        {
            "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
            "stat_cost": "opower:utility_elec_12345_energy_cost",
            "entity_energy_price": "input_number.electricity_rate",
            "number_energy_price": None,
        }
    )
    assert result["stat_cost"] == "opower:utility_elec_12345_energy_cost"
    assert result["entity_energy_price"] == "input_number.electricity_rate"


async def test_flow_to_allows_price_with_stat_compensation_for_external_stat() -> None:
    """Test that price fields are allowed when stat_compensation is already set."""
    result = FLOW_TO_GRID_SOURCE_SCHEMA(
        {
            "stat_energy_to": "external:grid_export",
            "stat_compensation": "external:grid_compensation",
            "number_energy_price": 0.08,
        }
    )
    assert result["stat_compensation"] == "external:grid_compensation"
    assert result["number_energy_price"] == 0.08


async def test_grid_allows_price_with_stat_cost_for_external_stat() -> None:
    """Test that grid schema allows price when stat_cost is set for external stats."""
    result = ENERGY_SOURCE_SCHEMA(
        [
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "opower:utility_elec_12345_energy_consumption",
                "stat_cost": "opower:utility_elec_12345_energy_cost",
                "entity_energy_price": "input_number.electricity_rate",
            }
        ]
    )
    assert result[0]["stat_cost"] == "opower:utility_elec_12345_energy_cost"
    assert result[0]["entity_energy_price"] == "input_number.electricity_rate"


async def test_gas_allows_price_with_stat_cost_for_external_stat() -> None:
    """Test that gas schema allows price when stat_cost is set for external stats."""
    result = GAS_SOURCE_SCHEMA(
        {
            "resource": "gas",
            "type": "meter",
            "stat_energy_from": "external:gas_consumption",
            "stat_cost": "external:gas_cost",
            "entity_energy_price": "sensor.gas_price",
        }
    )
    assert result["stat_cost"] == "external:gas_cost"
    assert result["entity_energy_price"] == "sensor.gas_price"


async def test_water_allows_price_with_stat_cost_for_external_stat() -> None:
    """Test that water schema allows price when stat_cost is set for external stats."""
    result = WATER_SOURCE_SCHEMA(
        {
            "resource": "water",
            "type": "meter",
            "stat_energy_from": "external:water_consumption",
            "stat_cost": "external:water_cost",
            "number_energy_price": 0.005,
        }
    )
    assert result["stat_cost"] == "external:water_cost"
    assert result["number_energy_price"] == 0.005


async def test_heat_rejects_entity_price_for_external_stat() -> None:
    """Test that heat schema rejects entity price for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        HEAT_SOURCE_SCHEMA(
            {
                "resource": "heat",
                "type": "meter",
                "stat_energy_from": "external:heat_consumption",
                "entity_energy_price": "sensor.heat_price",
            }
        )


async def test_heat_rejects_number_price_for_external_stat() -> None:
    """Test that heat schema rejects number price for external statistics."""
    with pytest.raises(probatio.Invalid, match="not supported for external statistics"):
        HEAT_SOURCE_SCHEMA(
            {
                "resource": "heat",
                "type": "meter",
                "stat_energy_from": "external:heat_consumption",
                "number_energy_price": 0.08,
            }
        )


async def test_heat_allows_price_with_stat_cost_for_external_stat() -> None:
    """Test that heat schema allows price when stat_cost is set for external stats."""
    result = HEAT_SOURCE_SCHEMA(
        {
            "resource": "heat",
            "type": "meter",
            "stat_energy_from": "external:heat_consumption",
            "stat_cost": "external:heat_cost",
            "entity_energy_price": "sensor.heat_price",
        }
    )
    assert result["stat_cost"] == "external:heat_cost"
    assert result["entity_energy_price"] == "sensor.heat_price"


async def test_heat_energy_source_schema_round_trip_price_defaults() -> None:
    """Test heat price field defaults survive ENERGY_SOURCE_SCHEMA validation."""
    result = ENERGY_SOURCE_SCHEMA(
        [
            {
                "resource": "heat",
                "type": "meter",
                "stat_energy_from": "sensor.heat_consumption",
                "number_energy_price": 0.5,
            }
        ]
    )
    assert result[0]["stat_cost"] is None
    assert result[0]["entity_energy_price"] is None
    assert result[0]["number_energy_price"] == 0.5


BATTERY_DIRECTIONS_ENERGY = {
    "stat_energy_from_grid": "sensor.battery_from_grid",
    "stat_energy_from_solar": "sensor.battery_from_solar",
    "stat_energy_to_home": "sensor.battery_to_home",
    "stat_energy_to_grid": "sensor.battery_to_grid",
}
BATTERY_DIRECTIONS_POWER = {
    "stat_rate_from_grid": "sensor.battery_from_grid_power",
    "stat_rate_from_solar": "sensor.battery_from_solar_power",
    "stat_rate_to_home": "sensor.battery_to_home_power",
    "stat_rate_to_grid": "sensor.battery_to_grid_power",
}
BATTERY_TOTALS = {
    "resource": "electricity",
    "type": "storage",
    "stat_energy_from": "sensor.battery_energy_from",
    "stat_energy_to": "sensor.battery_energy_to",
}
GRID = {
    "resource": "electricity",
    "type": "meter",
    "stat_energy_from": "sensor.grid_import",
    "stat_energy_to": "sensor.grid_export",
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": None,
    "stat_compensation": None,
    "entity_energy_price_export": None,
    "number_energy_price_export": None,
}


@pytest.mark.parametrize(
    "sources",
    [
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                }
            ],
            id="all_directions",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from_grid": "sensor.battery_from_grid",
                    "stat_energy_to_home": "sensor.battery_to_home",
                }
            ],
            id="one_charge_one_discharge",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": BATTERY_DIRECTIONS_POWER,
                    "stat_rate": "sensor.energy_battery_net_power",
                }
            ],
            id="all_power_directions_with_generated_stat_rate",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {
                        "stat_rate_to_home": "sensor.battery_to_home_power"
                    },
                }
            ],
            id="power_direction_subset",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy",
                    "stat_energy_to": "sensor.battery_energy",
                    "rate_config": {"stat_rate": "sensor.battery_power"},
                    "stat_rate": "sensor.battery_power",
                }
            ],
            id="totals_with_one_statistic_twice",
        ),
        pytest.param(
            [
                BATTERY_TOTALS,
                {**BATTERY_TOTALS, "stat_energy_to": "sensor.other_energy_to"},
            ],
            id="totals_batteries_sharing_a_statistic",
        ),
        pytest.param(
            [
                GRID,
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "stat_energy_to_grid": "sensor.grid_export",
                },
            ],
            id="battery_to_grid_is_grid_export",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from_grid": "external:battery_from_grid",
                    "stat_energy_to_home": "sensor.battery_to_home",
                }
            ],
            id="external_direction_energy",
        ),
        pytest.param(
            [
                BATTERY_TOTALS,
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                },
            ],
            id="totals_and_directions_batteries",
        ),
    ],
)
async def test_battery_measurement_schema_valid(sources: list[dict[str, Any]]) -> None:
    """Test valid battery measurements pass validation unchanged."""
    assert ENERGY_SOURCE_SCHEMA(sources) == sources


@pytest.mark.parametrize(
    ("sources", "message"),
    [
        pytest.param(
            [{**BATTERY_TOTALS, "stat_energy_to_home": "sensor.battery_to_home"}],
            "either in total or per direction",
            id="totals_and_directions",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                }
            ],
            "group of inclusion 'total_energy'",
            id="one_total",
        ),
        pytest.param(
            [{"resource": "electricity", "type": "storage"}],
            "or at least one charge and one discharge direction",
            id="no_energy",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from_grid": "sensor.battery_from_grid",
                    "stat_energy_from_solar": "sensor.battery_from_solar",
                }
            ],
            "or at least one charge and one discharge direction",
            id="no_discharge_direction",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_to_home": "sensor.battery_to_home",
                    "stat_energy_to_grid": "sensor.battery_to_grid",
                }
            ],
            "or at least one charge and one discharge direction",
            id="no_charge_direction",
        ),
        pytest.param(
            [{**BATTERY_TOTALS, "rate_config": BATTERY_DIRECTIONS_POWER}],
            "direction power sensors need energy per direction",
            id="direction_power_with_totals",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {"stat_rate_inverted": "sensor.battery_power"},
                }
            ],
            "per direction needs direction power",
            id="signed_power_with_directions",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "stat_rate": "sensor.battery_power",
                }
            ],
            "needs its power sensors in rate_config",
            id="bare_stat_rate_with_directions",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from_grid": "sensor.battery_from_grid",
                    "stat_energy_to_home": "sensor.battery_to_home",
                    "rate_config": BATTERY_DIRECTIONS_POWER,
                }
            ],
            "stat_rate_from_solar needs stat_energy_from_solar",
            id="power_direction_without_energy",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "stat_energy_to_grid": "sensor.battery_to_home",
                }
            ],
            "can only be used once in a battery",
            id="energy_statistic_twice",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {"stat_rate_to_home": "sensor.battery_to_home"},
                }
            ],
            "can only be used once in a battery",
            id="energy_and_power_statistic_shared",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {
                        **BATTERY_DIRECTIONS_POWER,
                        "stat_rate_inverted": "sensor.battery_power",
                    },
                }
            ],
            "only one configuration method",
            id="direction_and_inverted_power",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {"stat_rate_to_home": "external:battery_power"},
                }
            ],
            "Power sensor must be an entity",
            id="external_direction_power",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": {"stat_rate_to_home": "sensor.Battery_Power"},
                }
            ],
            "Power sensor must be an entity",
            id="mixed_case_direction_power",
        ),
        pytest.param(
            [{**GRID, "rate_config": {"stat_rate_to_home": "sensor.power"}}],
            "not a valid option",
            id="grid_with_direction_power",
        ),
        pytest.param(
            [
                BATTERY_TOTALS,
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "stat_energy_to_home": "sensor.battery_energy_from",
                },
            ],
            "sensor.battery_energy_from is used in multiple batteries",
            id="direction_is_other_battery_total",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                },
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                },
            ],
            "sensor.battery_from_grid is used in multiple batteries",
            id="directions_shared_by_batteries",
        ),
        pytest.param(
            [
                {
                    **BATTERY_TOTALS,
                    "rate_config": {
                        "stat_rate_from": "sensor.battery_discharge",
                        "stat_rate_to": "sensor.battery_charge",
                    },
                },
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from_grid": "sensor.other_from_grid",
                    "stat_energy_to_home": "sensor.other_to_home",
                    "rate_config": {"stat_rate_to_home": "sensor.battery_discharge"},
                },
            ],
            "sensor.battery_discharge is used in multiple batteries",
            id="direction_power_is_other_battery_power",
        ),
    ],
)
async def test_battery_measurement_schema_invalid(
    sources: list[dict[str, Any]], message: str
) -> None:
    """Test invalid battery measurements are rejected."""
    with pytest.raises(probatio.Invalid, match=message):
        ENERGY_SOURCE_SCHEMA(sources)


@pytest.mark.parametrize(
    ("rate_config", "stat_rate"),
    [
        pytest.param(
            BATTERY_DIRECTIONS_POWER,
            "sensor.energy_battery_battery_from_grid_power_battery_from_solar_power"
            "_battery_to_home_power_battery_to_grid_power_net_power",
            id="all_directions",
        ),
        pytest.param(
            {
                "stat_rate_to_grid": "sensor.battery_to_grid_power",
                "stat_rate_from_solar": "sensor.battery_from_solar_power",
            },
            "sensor.energy_battery_battery_from_solar_power_battery_to_grid_power"
            "_net_power",
            id="subset_in_slot_order",
        ),
    ],
)
async def test_battery_power_config_directions_sets_stat_rate(
    hass: HomeAssistant, rate_config: dict[str, str], stat_rate: str
) -> None:
    """Test a battery with direction power sensors gets the generated net power."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    manager.data = manager.default_preferences()

    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    **BATTERY_DIRECTIONS_ENERGY,
                    "rate_config": rate_config,
                }
            ],
        }
    )

    assert manager.data is not None
    assert manager.data["sources"][0]["stat_rate"] == stat_rate


async def test_energy_preferences_migration_from_version_1_5(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test that fixed_costs is added when migrating from v1.5 to v1.6."""
    hass_storage["energy"] = {
        "version": 1,
        "minor_version": 5,
        "key": "energy",
        "data": {
            "energy_sources": [],
            "device_consumption": [],
            "device_consumption_water": [],
            "device_consumption_gas": [],
        },
    }

    manager = EnergyManager(hass)
    await manager.async_initialize()

    assert manager.data is not None
    assert manager.data["fixed_costs"] == []
    assert hass_storage["energy"]["minor_version"] == STORAGE_MINOR_VERSION


async def test_energy_preferences_update_fixed_costs(hass: HomeAssistant) -> None:
    """Test fixed costs are stored on update."""
    manager = EnergyManager(hass)
    await manager.async_initialize()
    fixed_costs = [
        {
            "id": "standing_charge",
            "resource": "electricity",
            "name": "Standing charge",
            "number_amount": 0.62,
            "entity_amount": None,
            "period": "day",
        }
    ]

    await manager.async_update({"fixed_costs": fixed_costs})

    assert manager.data is not None
    assert manager.data["fixed_costs"] == fixed_costs
    assert manager.data["sources"] == []


FIXED_COST = {
    "id": "standing_charge",
    "resource": "electricity",
    "name": "Standing charge",
    "number_amount": 0.62,
    "entity_amount": None,
    "period": "day",
}


@pytest.mark.parametrize(
    ("fixed_costs", "expected"),
    [
        pytest.param([FIXED_COST], [FIXED_COST], id="number_amount"),
        pytest.param(
            [
                {
                    "id": "gas_standing_charge",
                    "resource": "gas",
                    "name": "Gas standing charge",
                    "entity_amount": "sensor.gas_standing_charge",
                    "period": "month",
                }
            ],
            [
                {
                    "id": "gas_standing_charge",
                    "resource": "gas",
                    "name": "Gas standing charge",
                    "number_amount": None,
                    "entity_amount": "sensor.gas_standing_charge",
                    "period": "month",
                }
            ],
            id="entity_amount",
        ),
        pytest.param(
            [
                FIXED_COST,
                {
                    **FIXED_COST,
                    "id": "tax_rebate",
                    "name": "Energy tax rebate",
                    "number_amount": "-0.4561",
                    "period": "year",
                },
                {**FIXED_COST, "id": "water", "resource": "water"},
                {**FIXED_COST, "id": "heat", "resource": "heat"},
            ],
            [
                FIXED_COST,
                {
                    **FIXED_COST,
                    "id": "tax_rebate",
                    "name": "Energy tax rebate",
                    "number_amount": -0.4561,
                    "period": "year",
                },
                {**FIXED_COST, "id": "water", "resource": "water"},
                {**FIXED_COST, "id": "heat", "resource": "heat"},
            ],
            id="several_with_negative_amount",
        ),
    ],
)
async def test_fixed_costs_schema_valid(
    fixed_costs: list[dict[str, Any]], expected: list[dict[str, Any]]
) -> None:
    """Test valid fixed costs pass validation."""
    assert FIXED_COSTS_SCHEMA(fixed_costs) == expected


@pytest.mark.parametrize(
    ("fixed_costs", "message"),
    [
        pytest.param(
            [{**FIXED_COST, "number_amount": None}],
            "Define either an entity or a fixed number for the amount",
            id="no_amount",
        ),
        pytest.param(
            [{**FIXED_COST, "entity_amount": "sensor.standing_charge"}],
            "Define either an entity or a fixed number for the amount",
            id="both_amounts",
        ),
        pytest.param(
            [
                {
                    **FIXED_COST,
                    "number_amount": None,
                    "entity_amount": "external:standing_charge",
                }
            ],
            "entity_amount",
            id="external_statistic_amount",
        ),
        pytest.param(
            [FIXED_COST, {**FIXED_COST, "name": "Another"}],
            "Cannot specify standing_charge more than once",
            id="duplicate_id",
        ),
        pytest.param(
            [{**FIXED_COST, "number_amount": "nan"}], "number_amount", id="nan"
        ),
        pytest.param(
            [{**FIXED_COST, "number_amount": "inf"}], "number_amount", id="infinity"
        ),
        pytest.param(
            [{**FIXED_COST, "resource": "solar"}], "resource", id="solar_resource"
        ),
        pytest.param(
            [{**FIXED_COST, "resource": "grid"}], "resource", id="legacy_grid_type"
        ),
        pytest.param([{**FIXED_COST, "period": "week"}], "period", id="week_period"),
        pytest.param([{**FIXED_COST, "name": ""}], "name", id="empty_name"),
        pytest.param([{**FIXED_COST, "id": ""}], "id", id="empty_id"),
    ],
)
async def test_fixed_costs_schema_invalid(
    fixed_costs: list[dict[str, Any]], message: str
) -> None:
    """Test invalid fixed costs are rejected."""
    with pytest.raises(probatio.Invalid, match=message):
        FIXED_COSTS_SCHEMA(fixed_costs)


@pytest.mark.parametrize(
    ("resource", "source_type", "prefix"),
    [
        ("electricity", "meter", "grid"),
        ("electricity", "storage", "battery"),
        ("gas", "meter", "gas"),
        ("pellets", "meter", "pellets"),
        ("water", "storage", "water_storage"),
    ],
)
def test_source_id_prefix(resource: str, source_type: str, prefix: str) -> None:
    """Test the ID prefix of a source keeps the type before storage version 2."""
    assert source_id_prefix({"resource": resource, "type": source_type}) == prefix


def test_source_to_legacy_without_legacy_type() -> None:
    """Test a source of a resource and type that had no deprecated format."""
    assert (
        source_to_legacy(
            {"resource": "pellets", "type": "meter", "stat_energy_from": "sensor.p"}
        )
        is None
    )
