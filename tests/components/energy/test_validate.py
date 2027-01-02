"""Test that validation works."""

from typing import Any

import pytest

from homeassistant.components.energy import validate
from homeassistant.components.energy.data import EnergyManager
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.json import JSON_DUMP

ENERGY_UNITS_STRING = ", ".join(tuple(UnitOfEnergy))

ENERGY_PRICE_UNITS_STRING = ", ".join(f"EUR/{unit}" for unit in tuple(UnitOfEnergy))


@pytest.fixture(autouse=True)
async def setup_energy_for_validation(
    mock_energy_manager: EnergyManager,
) -> EnergyManager:
    """Ensure energy manager is set up for validation tests."""
    return mock_energy_manager


async def test_validation_empty_config(hass: HomeAssistant) -> None:
    """Test validating an empty config."""
    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [],
        "fixed_costs": [],
    }


@pytest.mark.parametrize(
    ("state_class", "energy_unit", "extra"),
    [
        ("total_increasing", UnitOfEnergy.MILLIWATT_HOUR, {}),
        ("total_increasing", UnitOfEnergy.KILO_WATT_HOUR, {}),
        ("total_increasing", UnitOfEnergy.MEGA_WATT_HOUR, {}),
        ("total_increasing", UnitOfEnergy.WATT_HOUR, {}),
        ("total", UnitOfEnergy.KILO_WATT_HOUR, {}),
        ("total", UnitOfEnergy.KILO_WATT_HOUR, {"last_reset": "abc"}),
        ("measurement", UnitOfEnergy.KILO_WATT_HOUR, {"last_reset": "abc"}),
        ("total_increasing", UnitOfEnergy.GIGA_JOULE, {}),
        ("total_increasing", UnitOfEnergy.CALORIE, {}),
    ],
)
async def test_validation(
    hass: HomeAssistant,
    mock_energy_manager,
    mock_get_metadata,
    state_class,
    energy_unit,
    extra,
) -> None:
    """Test validating success."""
    for key in (
        "device_cons",
        "battery_import",
        "battery_export",
        "battery_from_solar",
        "battery_to_home",
        "solar_production",
    ):
        hass.states.async_set(
            f"sensor.{key}",
            "123",
            {
                "device_class": "energy",
                "unit_of_measurement": energy_unit,
                "state_class": state_class,
                **extra,
            },
        )

    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_import",
                    "stat_energy_to": "sensor.battery_export",
                },
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from_solar": "sensor.battery_from_solar",
                    "stat_energy_to_home": "sensor.battery_to_home",
                },
                {
                    "resource": "electricity",
                    "type": "production",
                    "stat_energy_from": "sensor.solar_production",
                },
            ],
            "devices": [
                {"resource": "electricity", "stat_consumption": "sensor.device_cons"}
            ],
        }
    )
    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [[], [], []],
        "devices": [[]],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_entity_missing(
    hass: HomeAssistant, mock_energy_manager
) -> None:
    """Test validating missing entity for device."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "electricity", "stat_consumption": "sensor.not_exist"}
            ]
        }
    )
    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "statistics_not_defined",
                    "affected_entities": {("sensor.not_exist", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.not_exist", None)},
                    "translation_placeholders": None,
                },
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_stat_missing(
    hass: HomeAssistant, mock_energy_manager
) -> None:
    """Test validating missing statistic for device with non entity stats."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "electricity", "stat_consumption": "external:not_exist"}
            ]
        }
    )
    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "statistics_not_defined",
                    "affected_entities": {("external:not_exist", None)},
                    "translation_placeholders": None,
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_entity_unavailable(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating missing stat for device."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "electricity", "stat_consumption": "sensor.unavailable"}
            ]
        }
    )
    hass.states.async_set("sensor.unavailable", "unavailable", {})

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "entity_unavailable",
                    "affected_entities": {("sensor.unavailable", "unavailable")},
                    "translation_placeholders": None,
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_entity_non_numeric(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating missing stat for device."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "electricity", "stat_consumption": "sensor.non_numeric"}
            ]
        }
    )
    hass.states.async_set("sensor.non_numeric", "123,123.10")

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "entity_state_non_numeric",
                    "affected_entities": {("sensor.non_numeric", "123,123.10")},
                    "translation_placeholders": None,
                },
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_entity_unexpected_unit(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating missing stat for device."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {
                    "resource": "electricity",
                    "stat_consumption": "sensor.unexpected_unit",
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.unexpected_unit",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {("sensor.unexpected_unit", "beers")},
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_recorder_not_tracked(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating device based on untracked entity."""
    mock_is_entity_recorded["sensor.not_recorded"] = False
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "electricity", "stat_consumption": "sensor.not_recorded"}
            ]
        }
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "recorder_untracked",
                    "affected_entities": {("sensor.not_recorded", None)},
                    "translation_placeholders": None,
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_no_last_reset(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating device based on untracked entity."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "electricity", "stat_consumption": "sensor.no_last_reset"}
            ]
        }
    )
    hass.states.async_set(
        "sensor.no_last_reset",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "measurement",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "entity_state_class_measurement_no_last_reset",
                    "affected_entities": {("sensor.no_last_reset", None)},
                    "translation_placeholders": None,
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_solar(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating missing stat for device."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "production",
                    "stat_energy_from": "sensor.solar_production",
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.solar_production",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {("sensor.solar_production", "beers")},
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                }
            ]
        ],
        "devices": [],
        "fixed_costs": [],
    }


@pytest.mark.usefixtures("mock_get_metadata")
@pytest.mark.parametrize(
    ("unit", "issues"),
    [
        pytest.param(
            "beers",
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {("sensor.home_energy", "beers")},
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                }
            ],
            id="unexpected_unit",
        ),
        pytest.param("kWh", [], id="valid"),
    ],
)
async def test_validation_home(
    hass: HomeAssistant,
    mock_energy_manager: EnergyManager,
    unit: str,
    issues: list[dict[str, Any]],
) -> None:
    """Test validating the whole-home meter unit."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "home",
                    "stat_energy_to": "sensor.home_energy",
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.home_energy",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": unit,
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [issues],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_battery(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating missing stat for device."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_import",
                    "stat_energy_to": "sensor.battery_export",
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.battery_import",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.battery_export",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {
                        ("sensor.battery_import", "beers"),
                        ("sensor.battery_export", "beers"),
                    },
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                },
            ]
        ],
        "devices": [],
        "fixed_costs": [],
    }


BATTERY_DIRECTIONS = {
    "resource": "electricity",
    "type": "storage",
    "stat_energy_from_grid": "sensor.battery_from_grid",
    "stat_energy_from_solar": "sensor.battery_from_solar",
    "stat_energy_to_home": "sensor.battery_to_home",
    "stat_energy_to_grid": "sensor.battery_to_grid",
}


@pytest.mark.usefixtures("mock_get_metadata")
async def test_validation_battery_directions(
    hass: HomeAssistant, mock_energy_manager: EnergyManager
) -> None:
    """Test validating the energy statistics of a battery measured per direction."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                BATTERY_DIRECTIONS,
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": "sensor.grid_export",
                    "cost_adjustment_day": 0.0,
                },
                {
                    "resource": "electricity",
                    "type": "production",
                    "stat_energy_from": "sensor.solar_production",
                },
            ]
        }
    )
    for key in ("battery_from_grid", "battery_from_solar", "battery_to_home"):
        hass.states.async_set(
            f"sensor.{key}",
            "10.10",
            {
                "device_class": "energy",
                "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                "state_class": "total_increasing",
            },
        )
    hass.states.async_set(
        "sensor.battery_to_grid",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    result = (await validate.async_validate(hass)).as_dict()
    assert result["sources"][0] == [
        {
            "type": "entity_unexpected_unit_energy",
            "affected_entities": {("sensor.battery_to_grid", "beers")},
            "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
        },
    ]


@pytest.mark.usefixtures("mock_get_metadata")
@pytest.mark.parametrize(
    ("other_sources", "issues"),
    [
        pytest.param(
            [],
            [
                {
                    "type": "battery_from_grid_without_grid_import",
                    "affected_entities": {("sensor.battery_from_grid", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "battery_to_grid_without_grid_export",
                    "affected_entities": {("sensor.battery_to_grid", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "battery_from_solar_without_solar",
                    "affected_entities": {("sensor.battery_from_solar", None)},
                    "translation_placeholders": None,
                },
            ],
            id="no_sources",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": None,
                    "cost_adjustment_day": 0.0,
                },
                {
                    "resource": "electricity",
                    "type": "production",
                    "stat_energy_from": "sensor.solar_production",
                },
            ],
            [
                {
                    "type": "battery_to_grid_without_grid_export",
                    "affected_entities": {("sensor.battery_to_grid", None)},
                    "translation_placeholders": None,
                },
            ],
            id="grid_import_only",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": None,
                    "stat_energy_to": "sensor.grid_export",
                    "cost_adjustment_day": 0.0,
                },
            ],
            [
                {
                    "type": "battery_from_grid_without_grid_import",
                    "affected_entities": {("sensor.battery_from_grid", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "battery_from_solar_without_solar",
                    "affected_entities": {("sensor.battery_from_solar", None)},
                    "translation_placeholders": None,
                },
            ],
            id="grid_export_only",
        ),
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_import",
                    "stat_energy_to": "sensor.grid_export",
                    "cost_adjustment_day": 0.0,
                },
                {
                    "resource": "electricity",
                    "type": "production",
                    "stat_energy_from": "sensor.solar_production",
                },
            ],
            [],
            id="all_sources",
        ),
    ],
)
async def test_validation_battery_directions_without_source(
    hass: HomeAssistant,
    mock_energy_manager: EnergyManager,
    other_sources: list[dict[str, Any]],
    issues: list[dict[str, Any]],
) -> None:
    """Test a battery direction without its source type is a warning."""
    await mock_energy_manager.async_update(
        {"sources": [BATTERY_DIRECTIONS, *other_sources]}
    )
    for key in (
        "battery_from_grid",
        "battery_from_solar",
        "battery_to_home",
        "battery_to_grid",
    ):
        hass.states.async_set(
            f"sensor.{key}",
            "10.10",
            {
                "device_class": "energy",
                "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                "state_class": "total_increasing",
            },
        )

    result = (await validate.async_validate(hass)).as_dict()
    assert result["sources"][0] == issues


async def test_validation_grid(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating grid with sensors for energy and cost/compensation."""
    mock_is_entity_recorded["sensor.grid_cost_1"] = False
    mock_is_entity_recorded["sensor.grid_compensation_1"] = False
    mock_get_metadata["sensor.grid_cost_1"] = None
    mock_get_metadata["sensor.grid_compensation_1"] = None
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_consumption_1",
                    "stat_energy_to": "sensor.grid_production_1",
                    "stat_cost": "sensor.grid_cost_1",
                    "stat_compensation": "sensor.grid_compensation_1",
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.grid_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.grid_production_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    result = await validate.async_validate(hass)
    # verify its also json serializable
    JSON_DUMP(result)

    assert result.as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {
                        ("sensor.grid_consumption_1", "beers"),
                        ("sensor.grid_production_1", "beers"),
                    },
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                },
                {
                    "type": "statistics_not_defined",
                    "affected_entities": {
                        ("sensor.grid_cost_1", None),
                        ("sensor.grid_compensation_1", None),
                    },
                    "translation_placeholders": None,
                },
                {
                    "type": "recorder_untracked",
                    "affected_entities": {
                        ("sensor.grid_cost_1", None),
                        ("sensor.grid_compensation_1", None),
                    },
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {
                        ("sensor.grid_cost_1", None),
                        ("sensor.grid_compensation_1", None),
                    },
                    "translation_placeholders": None,
                },
            ]
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_grid_external_cost_compensation(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating grid with non entity stats for energy and cost/compensation."""
    mock_get_metadata["external:grid_cost_1"] = None
    mock_get_metadata["external:grid_compensation_1"] = None
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_consumption_1",
                    "stat_energy_to": "sensor.grid_production_1",
                    "stat_cost": "external:grid_cost_1",
                    "stat_compensation": "external:grid_compensation_1",
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.grid_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.grid_production_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {
                        ("sensor.grid_consumption_1", "beers"),
                        ("sensor.grid_production_1", "beers"),
                    },
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                },
                {
                    "type": "statistics_not_defined",
                    "affected_entities": {
                        ("external:grid_cost_1", None),
                        ("external:grid_compensation_1", None),
                    },
                    "translation_placeholders": None,
                },
            ]
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_grid_price_not_exist(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata, mock_is_entity_recorded
) -> None:
    """Test validating grid with errors.

    - The price entity for the auto generated cost entity does not exist.
    - The auto generated cost entities are not recorded.
    """
    mock_is_entity_recorded["sensor.grid_consumption_1_cost"] = False
    mock_is_entity_recorded["sensor.grid_production_1_compensation"] = False
    hass.states.async_set(
        "sensor.grid_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.grid_production_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_consumption_1",
                    "stat_energy_to": "sensor.grid_production_1",
                    "entity_energy_price": "sensor.grid_price_1",
                    "number_energy_price_export": 0.10,
                }
            ]
        }
    )
    await hass.async_block_till_done()

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.grid_price_1", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "recorder_untracked",
                    "affected_entities": {
                        ("sensor.grid_consumption_1_cost", None),
                        ("sensor.grid_production_1_compensation", None),
                    },
                    "translation_placeholders": None,
                },
            ]
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_grid_auto_cost_entity_errors(
    hass: HomeAssistant,
    mock_energy_manager,
    mock_get_metadata,
    mock_is_entity_recorded,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test validating grid when the auto generated cost entity config is incorrect.

    The intention of the test is to make sure the validation does not throw due to the
    bad config.
    """
    hass.states.async_set(
        "sensor.grid_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.grid_production_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "flow_from": [
                        {
                            "stat_energy_from": "sensor.grid_consumption_1",
                            "entity_energy_price": None,
                            "number_energy_price": 0.20,
                        }
                    ],
                    "flow_to": [
                        {
                            "stat_energy_to": "sensor.grid_production_1",
                            "entity_energy_price": None,
                            "number_energy_price": 0.10,
                        }
                    ],
                }
            ]
        }
    )
    await hass.async_block_till_done()

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [[]],
        "devices": [],
        "fixed_costs": [],
    }


@pytest.mark.parametrize(
    ("state", "unit", "expected"),
    [
        (
            "123,123.12",
            "$/kWh",
            {
                "type": "entity_state_non_numeric",
                "affected_entities": {("sensor.grid_price_1", "123,123.12")},
                "translation_placeholders": None,
            },
        ),
        (
            "123",
            "$/Ws",
            {
                "type": "entity_unexpected_unit_energy_price",
                "affected_entities": {("sensor.grid_price_1", "$/Ws")},
                "translation_placeholders": {"price_units": ENERGY_PRICE_UNITS_STRING},
            },
        ),
    ],
)
async def test_validation_grid_price_errors(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata, state, unit, expected
) -> None:
    """Test validating grid with price data that gives errors."""
    hass.states.async_set(
        "sensor.grid_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.grid_price_1",
        state,
        {"unit_of_measurement": unit, "state_class": "measurement"},
    )
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.grid_consumption_1",
                    "entity_energy_price": "sensor.grid_price_1",
                }
            ]
        }
    )
    await hass.async_block_till_done()

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [expected],
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_gas(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating gas with sensors for energy and cost/compensation."""
    mock_is_entity_recorded["sensor.gas_cost_1"] = False
    mock_is_entity_recorded["sensor.gas_compensation_1"] = False
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption_1",
                    "stat_cost": "sensor.gas_cost_1",
                },
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption_2",
                    "stat_cost": "sensor.gas_cost_2",
                },
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption_3",
                    "stat_cost": "sensor.gas_cost_2",
                },
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption_4",
                    "entity_energy_price": "sensor.gas_price_1",
                },
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption_3",
                    "entity_energy_price": "sensor.gas_price_2",
                },
            ]
        }
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        "sensor.gas_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.gas_consumption_2",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.gas_consumption_3",
        "10.10",
        {
            "device_class": "gas",
            "unit_of_measurement": "m³",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.gas_consumption_4",
        "10.10",
        {"unit_of_measurement": "beers", "state_class": "total_increasing"},
    )
    hass.states.async_set(
        "sensor.gas_cost_2",
        "10.10",
        {"unit_of_measurement": "EUR/kWh", "state_class": "total_increasing"},
    )
    hass.states.async_set(
        "sensor.gas_price_1",
        "10.10",
        {"unit_of_measurement": "EUR/m³", "state_class": "total_increasing"},
    )
    hass.states.async_set(
        "sensor.gas_price_2",
        "10.10",
        {"unit_of_measurement": "EUR/invalid", "state_class": "total_increasing"},
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_gas",
                    "affected_entities": {("sensor.gas_consumption_1", "beers")},
                    "translation_placeholders": {
                        "energy_units": ENERGY_UNITS_STRING,
                        "gas_units": "ft³, CCF, MCF, m³, L",
                    },
                },
                {
                    "type": "recorder_untracked",
                    "affected_entities": {("sensor.gas_cost_1", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.gas_cost_1", None)},
                    "translation_placeholders": None,
                },
            ],
            [],
            [],
            [
                {
                    "type": "entity_unexpected_device_class",
                    "affected_entities": {("sensor.gas_consumption_4", None)},
                    "translation_placeholders": None,
                },
            ],
            [
                {
                    "type": "entity_unexpected_unit_gas_price",
                    "affected_entities": {("sensor.gas_price_2", "EUR/invalid")},
                    "translation_placeholders": {
                        "price_units": (
                            f"{ENERGY_PRICE_UNITS_STRING},"
                            " EUR/ft³, EUR/CCF, EUR/MCF,"
                            " EUR/m³, EUR/L"
                        )
                    },
                },
            ],
        ],
        "devices": [],
        "fixed_costs": [],
    }


@pytest.mark.parametrize(
    ("usage_device_class", "usage_unit", "price_unit", "expected_issues"),
    [
        pytest.param(
            "gas",
            "m³",
            "EUR/kWh",
            [
                {
                    "type": "entity_gas_price_unit_mismatch",
                    "affected_entities": {("sensor.gas_price", "EUR/kWh")},
                    "translation_placeholders": None,
                }
            ],
            id="volume_usage_energy_price",
        ),
        pytest.param(
            "energy",
            "kWh",
            "EUR/m³",
            [
                {
                    "type": "entity_gas_price_unit_mismatch",
                    "affected_entities": {("sensor.gas_price", "EUR/m³")},
                    "translation_placeholders": None,
                }
            ],
            id="energy_usage_volume_price",
        ),
        pytest.param("gas", "m³", "EUR/L", [], id="volume_usage_volume_price"),
        pytest.param("energy", "kWh", "EUR/MWh", [], id="energy_usage_energy_price"),
        pytest.param(
            "gas",
            "m³",
            None,
            [
                {
                    "type": "entity_unexpected_unit_gas_price",
                    "affected_entities": {("sensor.gas_price", None)},
                    "translation_placeholders": {
                        "price_units": (
                            f"{ENERGY_PRICE_UNITS_STRING},"
                            " EUR/ft³, EUR/CCF, EUR/MCF,"
                            " EUR/m³, EUR/L"
                        )
                    },
                }
            ],
            id="price_unit_none",
        ),
    ],
)
@pytest.mark.usefixtures("mock_is_entity_recorded", "mock_get_metadata")
async def test_validation_gas_price_unit_mismatch(
    hass: HomeAssistant,
    mock_energy_manager: EnergyManager,
    usage_device_class: str,
    usage_unit: str,
    price_unit: str | None,
    expected_issues: list[dict[str, Any]],
) -> None:
    """Test validating a gas price unit that does not match the usage unit."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption",
                    "stat_cost": None,
                    "entity_energy_price": "sensor.gas_price",
                    "number_energy_price": None,
                },
            ]
        }
    )
    hass.states.async_set(
        "sensor.gas_consumption",
        "10.10",
        {
            "device_class": usage_device_class,
            "unit_of_measurement": usage_unit,
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.gas_price", "0.5", {"unit_of_measurement": price_unit}
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [expected_issues],
        "devices": [],
        "fixed_costs": [],
    }


@pytest.mark.usefixtures("mock_is_entity_recorded", "mock_get_metadata")
async def test_validation_gas_price_not_exist(
    hass: HomeAssistant, mock_energy_manager: EnergyManager
) -> None:
    """Test validating gas when the price entity does not exist."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption",
                    "stat_cost": None,
                    "entity_energy_price": "sensor.gas_price",
                    "number_energy_price": None,
                },
            ]
        }
    )
    hass.states.async_set(
        "sensor.gas_consumption",
        "10.10",
        {
            "device_class": "gas",
            "unit_of_measurement": "m³",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.gas_price", None)},
                    "translation_placeholders": None,
                }
            ]
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_gas_no_costs_tracking(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating gas with sensors without cost tracking."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.gas_consumption_1",
                    "stat_cost": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                },
            ]
        }
    )
    hass.states.async_set(
        "sensor.gas_consumption_1",
        "10.10",
        {
            "device_class": "gas",
            "unit_of_measurement": "m³",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [[]],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_grid_no_costs_tracking(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating grid with sensors for energy without cost tracking."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "flow_from": [
                        {
                            "stat_energy_from": "sensor.grid_energy",
                            "stat_cost": None,
                            "entity_energy_price": None,
                            "number_energy_price": None,
                        },
                    ],
                    "flow_to": [
                        {
                            "stat_energy_to": "sensor.grid_energy",
                            "stat_cost": None,
                            "entity_energy_price": None,
                            "number_energy_price": None,
                        },
                    ],
                    "power": [],
                }
            ]
        }
    )
    hass.states.async_set(
        "sensor.grid_energy",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [[]],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_water(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating water with sensors for energy and cost/compensation."""
    mock_is_entity_recorded["sensor.water_cost_1"] = False
    mock_is_entity_recorded["sensor.water_compensation_1"] = False
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_consumption_1",
                    "stat_cost": "sensor.water_cost_1",
                },
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_consumption_2",
                    "stat_cost": "sensor.water_cost_2",
                },
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_consumption_3",
                    "stat_cost": "sensor.water_cost_2",
                },
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_consumption_4",
                    "entity_energy_price": "sensor.water_price_1",
                },
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_consumption_3",
                    "entity_energy_price": "sensor.water_price_2",
                },
            ]
        }
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        "sensor.water_consumption_1",
        "10.10",
        {
            "device_class": "water",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_consumption_2",
        "10.10",
        {
            "device_class": "water",
            "unit_of_measurement": "ft³",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_consumption_3",
        "10.10",
        {
            "device_class": "water",
            "unit_of_measurement": "m³",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_consumption_4",
        "10.10",
        {"unit_of_measurement": "beers", "state_class": "total_increasing"},
    )
    hass.states.async_set(
        "sensor.water_cost_2",
        "10.10",
        {"unit_of_measurement": "EUR/kWh", "state_class": "total_increasing"},
    )
    hass.states.async_set(
        "sensor.water_price_1",
        "10.10",
        {"unit_of_measurement": "EUR/m³", "state_class": "total_increasing"},
    )
    hass.states.async_set(
        "sensor.water_price_2",
        "10.10",
        {"unit_of_measurement": "EUR/invalid", "state_class": "total_increasing"},
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_water",
                    "affected_entities": {("sensor.water_consumption_1", "beers")},
                    "translation_placeholders": {
                        "water_units": "ft³, CCF, MCF, m³, L, gal, fl. oz."
                    },
                },
                {
                    "type": "recorder_untracked",
                    "affected_entities": {("sensor.water_cost_1", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.water_cost_1", None)},
                    "translation_placeholders": None,
                },
            ],
            [],
            [],
            [
                {
                    "type": "entity_unexpected_device_class",
                    "affected_entities": {("sensor.water_consumption_4", None)},
                    "translation_placeholders": None,
                },
            ],
            [
                {
                    "type": "entity_unexpected_unit_water_price",
                    "affected_entities": {("sensor.water_price_2", "EUR/invalid")},
                    "translation_placeholders": {
                        "price_units": (
                            "EUR/ft³, EUR/CCF, EUR/MCF, EUR/m³, EUR/L, EUR/gal, EUR/fl. oz."
                        )
                    },
                },
            ],
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_heat(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating heat with sensors for energy and cost."""
    mock_is_entity_recorded["sensor.heat_cost_1"] = False
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "heat",
                    "type": "meter",
                    "stat_energy_from": "sensor.heat_consumption_1",
                    "stat_cost": "sensor.heat_cost_1",
                },
                {
                    "resource": "heat",
                    "type": "meter",
                    "stat_energy_from": "sensor.heat_consumption_2",
                    "entity_energy_price": "sensor.heat_price_1",
                },
                {
                    "resource": "heat",
                    "type": "meter",
                    "stat_energy_from": "sensor.heat_consumption_3",
                    "entity_energy_price": "sensor.heat_price_bad",
                },
            ]
        }
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        "sensor.heat_consumption_1",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.heat_consumption_2",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.heat_price_1",
        "0.12",
        {"unit_of_measurement": "EUR/kWh", "state_class": "measurement"},
    )
    hass.states.async_set(
        "sensor.heat_consumption_3",
        "10.10",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.heat_price_bad",
        "0.12",
        {"unit_of_measurement": "EUR/m³", "state_class": "measurement"},
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [
            [
                {
                    "type": "entity_unexpected_unit_energy",
                    "affected_entities": {("sensor.heat_consumption_1", "beers")},
                    "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
                },
                {
                    "type": "recorder_untracked",
                    "affected_entities": {("sensor.heat_cost_1", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.heat_cost_1", None)},
                    "translation_placeholders": None,
                },
            ],
            [],
            [
                {
                    "type": "entity_unexpected_unit_energy_price",
                    "affected_entities": {("sensor.heat_price_bad", "EUR/m³")},
                    "translation_placeholders": {
                        "price_units": ENERGY_PRICE_UNITS_STRING
                    },
                },
            ],
        ],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_water_no_costs_tracking(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating water with sensors without cost tracking."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_consumption_1",
                    "stat_cost": None,
                    "entity_energy_price": None,
                    "number_energy_price": None,
                },
            ]
        }
    )
    hass.states.async_set(
        "sensor.water_consumption_1",
        "10.10",
        {
            "device_class": "water",
            "unit_of_measurement": "m³",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [[]],
        "devices": [],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_water_entity_missing(
    hass: HomeAssistant, mock_energy_manager
) -> None:
    """Test validating missing entity for water device."""
    await mock_energy_manager.async_update(
        {"devices": [{"resource": "water", "stat_consumption": "sensor.not_exist"}]}
    )
    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "statistics_not_defined",
                    "affected_entities": {("sensor.not_exist", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.not_exist", None)},
                    "translation_placeholders": None,
                },
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_water_entity_unexpected_unit(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating water device with unexpected unit."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "water", "stat_consumption": "sensor.unexpected_unit"}
            ]
        }
    )
    hass.states.async_set(
        "sensor.unexpected_unit",
        "10.10",
        {
            "device_class": "water",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "entity_unexpected_unit_water",
                    "affected_entities": {("sensor.unexpected_unit", "beers")},
                    "translation_placeholders": {
                        "water_units": "ft³, CCF, MCF, m³, L, gal, fl. oz."
                    },
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_water_valid_units(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating water devices and a water price with valid water units."""
    await mock_energy_manager.async_update(
        {
            "sources": [
                {
                    "resource": "water",
                    "type": "meter",
                    "stat_energy_from": "sensor.water_fl_oz",
                    "entity_energy_price": "sensor.water_price_fl_oz",
                },
            ],
            "devices": [
                {"resource": "water", "stat_consumption": "sensor.water_m3"},
                {"resource": "water", "stat_consumption": "sensor.water_l"},
                {"resource": "water", "stat_consumption": "sensor.water_gal"},
                {"resource": "water", "stat_consumption": "sensor.water_fl_oz"},
            ],
        }
    )
    hass.states.async_set(
        "sensor.water_m3",
        "10.10",
        {
            "device_class": "water",
            "unit_of_measurement": "m³",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_l",
        "1000.0",
        {
            "device_class": "water",
            "unit_of_measurement": "L",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_gal",
        "100.0",
        {
            "device_class": "water",
            "unit_of_measurement": "gal",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_fl_oz",
        "1000.0",
        {
            "device_class": "water",
            "unit_of_measurement": "fl. oz.",
            "state_class": "total_increasing",
        },
    )
    hass.states.async_set(
        "sensor.water_price_fl_oz",
        "0.01",
        {"unit_of_measurement": "EUR/fl. oz.", "state_class": "measurement"},
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [[]],
        "devices": [[], [], [], []],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_water_recorder_not_tracked(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating water device based on untracked entity."""
    mock_is_entity_recorded["sensor.not_recorded"] = False
    await mock_energy_manager.async_update(
        {"devices": [{"resource": "water", "stat_consumption": "sensor.not_recorded"}]}
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "recorder_untracked",
                    "affected_entities": {("sensor.not_recorded", None)},
                    "translation_placeholders": None,
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_gas_entity_missing(
    hass: HomeAssistant, mock_energy_manager
) -> None:
    """Test validating missing entity for gas device."""
    await mock_energy_manager.async_update(
        {"devices": [{"resource": "gas", "stat_consumption": "sensor.not_exist"}]}
    )
    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "statistics_not_defined",
                    "affected_entities": {("sensor.not_exist", None)},
                    "translation_placeholders": None,
                },
                {
                    "type": "entity_not_defined",
                    "affected_entities": {("sensor.not_exist", None)},
                    "translation_placeholders": None,
                },
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_gas_entity_unexpected_unit(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating gas device with unexpected unit."""
    await mock_energy_manager.async_update(
        {"devices": [{"resource": "gas", "stat_consumption": "sensor.unexpected_unit"}]}
    )
    hass.states.async_set(
        "sensor.unexpected_unit",
        "10.10",
        {
            "device_class": "gas",
            "unit_of_measurement": "beers",
            "state_class": "total_increasing",
        },
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "entity_unexpected_unit_gas",
                    "affected_entities": {("sensor.unexpected_unit", "beers")},
                    "translation_placeholders": {
                        "energy_units": ENERGY_UNITS_STRING,
                        "gas_units": "ft³, CCF, MCF, m³, L",
                    },
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_gas_valid_units(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating gas devices with volume and energy units."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {"resource": "gas", "stat_consumption": "sensor.gas_m3"},
                {"resource": "gas", "stat_consumption": "sensor.gas_l"},
                {"resource": "gas", "stat_consumption": "sensor.gas_kwh"},
            ]
        }
    )
    for entity_id, device_class, unit in (
        ("sensor.gas_m3", "gas", "m³"),
        ("sensor.gas_l", "gas", "L"),
        ("sensor.gas_kwh", "energy", "kWh"),
    ):
        hass.states.async_set(
            entity_id,
            "10.10",
            {
                "device_class": device_class,
                "unit_of_measurement": unit,
                "state_class": "total_increasing",
            },
        )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [[], [], []],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_gas_recorder_not_tracked(
    hass: HomeAssistant, mock_energy_manager, mock_is_entity_recorded, mock_get_metadata
) -> None:
    """Test validating gas device based on untracked entity."""
    mock_is_entity_recorded["sensor.not_recorded"] = False
    await mock_energy_manager.async_update(
        {"devices": [{"resource": "gas", "stat_consumption": "sensor.not_recorded"}]}
    )

    assert (await validate.async_validate(hass)).as_dict() == {
        "sources": [],
        "devices": [
            [
                {
                    "type": "recorder_untracked",
                    "affected_entities": {("sensor.not_recorded", None)},
                    "translation_placeholders": None,
                }
            ]
        ],
        "fixed_costs": [],
    }


async def test_validation_device_consumption_heat(
    hass: HomeAssistant, mock_energy_manager, mock_get_metadata
) -> None:
    """Test validating heat devices measure energy, with an optional power rate."""
    await mock_energy_manager.async_update(
        {
            "devices": [
                {
                    "resource": "heat",
                    "stat_consumption": "sensor.heat_kwh",
                    "stat_rate": "sensor.heat_w",
                },
                {"resource": "heat", "stat_consumption": "sensor.heat_m3"},
                {
                    "resource": "heat",
                    "stat_consumption": "sensor.heat_gj",
                    "stat_rate": "sensor.heat_flow",
                },
                {
                    "resource": "heat",
                    "stat_consumption": "sensor.heat_l",
                    "stat_rate": "sensor.heat_l_min",
                },
            ]
        }
    )
    for entity_id, device_class, unit, state_class in (
        ("sensor.heat_kwh", "energy", "kWh", "total_increasing"),
        ("sensor.heat_w", "power", "W", "measurement"),
        ("sensor.heat_m3", "gas", "m³", "total_increasing"),
        ("sensor.heat_gj", "energy", "GJ", "total_increasing"),
        ("sensor.heat_flow", "volume_flow_rate", "m³/h", "measurement"),
        ("sensor.heat_l", "energy", "L", "total_increasing"),
        ("sensor.heat_l_min", "power", "L/min", "measurement"),
    ):
        hass.states.async_set(
            entity_id,
            "10.10",
            {
                "device_class": device_class,
                "unit_of_measurement": unit,
                "state_class": state_class,
            },
        )

    assert (await validate.async_validate(hass)).as_dict()["devices"] == [
        [],
        [
            {
                "type": "entity_unexpected_device_class",
                "affected_entities": {("sensor.heat_m3", "gas")},
                "translation_placeholders": None,
            },
        ],
        [
            {
                "type": "entity_unexpected_device_class",
                "affected_entities": {("sensor.heat_flow", "volume_flow_rate")},
                "translation_placeholders": None,
            },
        ],
        [
            {
                "type": "entity_unexpected_unit_energy",
                "affected_entities": {("sensor.heat_l", "L")},
                "translation_placeholders": {"energy_units": ENERGY_UNITS_STRING},
            },
            {
                "type": "entity_unexpected_unit_power",
                "affected_entities": {("sensor.heat_l_min", "L/min")},
                "translation_placeholders": {"power_units": ", ".join(UnitOfPower)},
            },
        ],
    ]


@pytest.mark.parametrize("unit", ["EUR", "EUR/day"])
async def test_validation_fixed_cost(
    hass: HomeAssistant, mock_energy_manager: EnergyManager, unit: str
) -> None:
    """Test validating fixed costs with a number and an entity amount."""
    hass.states.async_set(
        "sensor.standing_charge", "0.62", {"unit_of_measurement": unit}
    )
    await mock_energy_manager.async_update(
        {
            "fixed_costs": [
                {
                    "id": "number",
                    "resource": "electricity",
                    "name": "Network fee",
                    "number_amount": 5.99,
                    "entity_amount": None,
                    "period": "month",
                },
                {
                    "id": "entity",
                    "resource": "gas",
                    "name": "Standing charge",
                    "number_amount": None,
                    "entity_amount": "sensor.standing_charge",
                    "period": "day",
                },
            ]
        }
    )
    await hass.async_block_till_done()

    assert (await validate.async_validate(hass)).as_dict()["fixed_costs"] == [[], []]


@pytest.mark.parametrize(
    ("state", "unit", "expected"),
    [
        pytest.param(
            None,
            None,
            {
                "type": "entity_not_defined",
                "affected_entities": {("sensor.standing_charge", None)},
                "translation_placeholders": None,
            },
            id="missing",
        ),
        pytest.param(
            "unavailable",
            "EUR",
            {
                "type": "entity_state_non_numeric",
                "affected_entities": {("sensor.standing_charge", "unavailable")},
                "translation_placeholders": None,
            },
            id="unavailable",
        ),
        pytest.param(
            "nan",
            "EUR",
            {
                "type": "entity_state_non_numeric",
                "affected_entities": {("sensor.standing_charge", "nan")},
                "translation_placeholders": None,
            },
            id="not_a_number",
        ),
        pytest.param(
            "0.62",
            "EUR/month",
            {
                "type": "entity_unexpected_unit_fixed_cost",
                "affected_entities": {("sensor.standing_charge", "EUR/month")},
                "translation_placeholders": {
                    "currency": "EUR",
                    "currency_per_period": "EUR/day",
                },
            },
            id="unit_of_another_period",
        ),
        pytest.param(
            "0.62",
            "kEUR/day",
            {
                "type": "entity_unexpected_unit_fixed_cost",
                "affected_entities": {("sensor.standing_charge", "kEUR/day")},
                "translation_placeholders": {
                    "currency": "EUR",
                    "currency_per_period": "EUR/day",
                },
            },
            id="unit_ending_with_the_currency",
        ),
        pytest.param(
            "0.62",
            None,
            {
                "type": "entity_unexpected_unit_fixed_cost",
                "affected_entities": {("sensor.standing_charge", None)},
                "translation_placeholders": {
                    "currency": "EUR",
                    "currency_per_period": "EUR/day",
                },
            },
            id="no_unit",
        ),
    ],
)
async def test_validation_fixed_cost_entity_errors(
    hass: HomeAssistant,
    mock_energy_manager: EnergyManager,
    state: str | None,
    unit: str | None,
    expected: dict[str, Any],
) -> None:
    """Test validating the amount entity of a fixed cost."""
    if state is not None:
        hass.states.async_set(
            "sensor.standing_charge", state, {"unit_of_measurement": unit}
        )
    await mock_energy_manager.async_update(
        {
            "fixed_costs": [
                {
                    "id": "entity",
                    "resource": "electricity",
                    "name": "Standing charge",
                    "number_amount": None,
                    "entity_amount": "sensor.standing_charge",
                    "period": "day",
                }
            ]
        }
    )
    await hass.async_block_till_done()

    assert (await validate.async_validate(hass)).as_dict()["fixed_costs"] == [
        [expected]
    ]


@pytest.mark.parametrize("period", ["day", "month", "year"])
async def test_validation_fixed_cost_unit_placeholder(
    hass: HomeAssistant, mock_energy_manager: EnergyManager, period: str
) -> None:
    """Test the unit issue shows the unit for the period of the fixed cost."""
    hass.states.async_set(
        "sensor.standing_charge", "0.62", {"unit_of_measurement": "EUR/week"}
    )
    await mock_energy_manager.async_update(
        {
            "fixed_costs": [
                {
                    "id": "entity",
                    "resource": "electricity",
                    "name": "Standing charge",
                    "number_amount": None,
                    "entity_amount": "sensor.standing_charge",
                    "period": period,
                }
            ]
        }
    )
    await hass.async_block_till_done()

    [[issue]] = (await validate.async_validate(hass)).as_dict()["fixed_costs"]
    assert issue["type"] == "entity_unexpected_unit_fixed_cost"
    assert issue["translation_placeholders"] == {
        "currency": "EUR",
        "currency_per_period": f"EUR/{period}",
    }


async def test_validation_fixed_cost_sensor_not_recorded(
    hass: HomeAssistant,
    mock_energy_manager: EnergyManager,
    mock_is_entity_recorded: dict[str, bool],
) -> None:
    """Test validating a fixed cost sensor that is not recorded."""
    mock_is_entity_recorded["sensor.network_fee_fixed_cost"] = False
    await mock_energy_manager.async_update(
        {
            "fixed_costs": [
                {
                    "id": "number",
                    "resource": "electricity",
                    "name": "Network fee",
                    "number_amount": 5.99,
                    "entity_amount": None,
                    "period": "month",
                }
            ]
        }
    )
    await hass.async_block_till_done()

    assert (await validate.async_validate(hass)).as_dict()["fixed_costs"] == [
        [
            {
                "type": "recorder_untracked",
                "affected_entities": {("sensor.network_fee_fixed_cost", None)},
                "translation_placeholders": None,
            }
        ]
    ]
