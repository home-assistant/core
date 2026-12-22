"""Test the Energy websocket API."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from pytest_homeassistant.common import MockConfigEntry, flush_store, mock_platform
from pytest_homeassistant.components.recorder.common import (
    async_recorder_block_till_done,
    async_wait_recording_done,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.energy import DOMAIN, data, is_configured
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.db_schema import StatisticsShortTerm
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_import_statistics,
    get_metadata,
)
from homeassistant.components.recorder.util import session_scope
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture(autouse=True)
async def setup_integration(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    """Set up the integration."""
    assert await async_setup_component(hass, DOMAIN, {})


def _without_legacy_keys(result: dict[str, Any]) -> dict[str, Any]:
    """Return the preferences in a result, without the deprecated keys."""
    return {
        "sources": result["sources"],
        "devices": result["devices"],
        "fixed_costs": [
            {key: value for key, value in fixed_cost.items() if key != "type"}
            for fixed_cost in result["fixed_costs"]
        ],
    }


@pytest.fixture
def mock_energy_platform(hass: HomeAssistant) -> None:
    """Mock an energy platform."""
    hass.config.components.add("some_domain")
    mock_platform(
        hass,
        "some_domain.energy",
        Mock(
            async_get_solar_forecast=AsyncMock(
                return_value={
                    "wh_hours": {
                        "2021-06-27T13:00:00+00:00": 12,
                        "2021-06-27T14:00:00+00:00": 8,
                    }
                }
            )
        ),
    )


async def test_get_preferences_no_data(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we get error if no preferences set."""
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert not msg["success"]
    assert msg["error"] == {"code": "not_found", "message": "No prefs"}


async def test_get_preferences_default(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test we get preferences."""
    assert not await is_configured(hass)
    manager = await data.async_get_manager(hass)
    manager.data = data.EnergyManager.default_preferences()
    client = await hass_ws_client(hass)

    assert not await is_configured(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["success"]
    assert msg["result"] == {
        "sources": [],
        "devices": [],
        "fixed_costs": [],
        "energy_sources": [],
        "device_consumption": [],
        "device_consumption_gas": [],
        "device_consumption_water": [],
        "device_consumption_heat": [],
    }


async def test_save_preferences(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    mock_energy_platform,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test we can save preferences."""
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)

    # Test saving default prefs is also valid.
    default_prefs = data.EnergyManager.default_preferences()

    await client.send_json({"id": 5, "type": "energy/save_prefs", **default_prefs})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["success"]
    assert _without_legacy_keys(msg["result"]) == default_prefs

    new_prefs = {
        "sources": [
            # Grid 1: heat_pump_meter paired with return_to_grid_peak + power
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.heat_pump_meter",
                "stat_energy_to": "sensor.return_to_grid_peak",
                "stat_cost": "heat_pump_kwh_cost",
                "stat_compensation": None,
                "entity_energy_price": None,
                "number_energy_price": None,
                "entity_energy_price_export": None,
                "number_energy_price_export": None,
                "stat_rate": "sensor.grid_power",
                "name": "Main Grid",
            },
            # Grid 2: heat_pump_meter_2 paired with return_to_grid_offpeak
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.heat_pump_meter_2",
                "stat_energy_to": "sensor.return_to_grid_offpeak",
                "stat_cost": None,
                "stat_compensation": None,
                "entity_energy_price": None,
                "number_energy_price": 0.20,
                "entity_energy_price_export": None,
                "number_energy_price_export": 0.20,
            },
            {
                "resource": "electricity",
                "type": "production",
                "stat_energy_from": "my_solar_production",
                "stat_rate": "my_solar_power",
                "config_entry_solar_forecast": ["predicted_config_entry"],
                "name": "Panels",
            },
            {
                "resource": "electricity",
                "type": "storage",
                "stat_energy_from": "my_battery_draining",
                "stat_energy_to": "my_battery_charging",
                "stat_rate": "my_battery_power",
                "stat_soc": "sensor.my_battery_state_of_charge",
                "entity_capacity": "sensor.my_battery_capacity",
                "name": "Battery",
            },
            {
                "resource": "gas",
                "type": "meter",
                "stat_energy_from": "sensor.gas",
                "stat_cost": None,
                "entity_energy_price": None,
                "number_energy_price": None,
                "name": "My gas",
            },
            {
                "resource": "water",
                "type": "meter",
                "stat_energy_from": "sensor.water",
                "stat_cost": None,
                "entity_energy_price": None,
                "number_energy_price": None,
                "name": "My water",
            },
            {
                "resource": "heat",
                "type": "meter",
                "stat_energy_from": "sensor.heat",
                "stat_cost": None,
                "entity_energy_price": None,
                "number_energy_price": None,
                "name": "My heat",
            },
        ],
        "devices": [
            {
                "resource": "electricity",
                "stat_consumption": "some_device_usage",
                "name": "My Device",
                "included_in_stat": "sensor.some_other_device",
                "stat_rate": "sensor.some_device_power",
            },
            {
                "resource": "gas",
                "stat_consumption": "sensor.gas_meter",
                "name": "Gas Meter",
            },
            {
                "resource": "water",
                "stat_consumption": "sensor.water_meter",
                "name": "Water Meter",
            },
            {
                "resource": "heat",
                "stat_consumption": "sensor.heat_meter",
                "stat_rate": "sensor.heat_meter_power",
                "name": "Heat Meter",
            },
        ],
        "fixed_costs": [
            {
                "id": "standing_charge",
                "resource": "electricity",
                "name": "Standing charge",
                "number_amount": 0.62,
                "entity_amount": None,
                "period": "day",
            },
            {
                "id": "gas_standing_charge",
                "resource": "gas",
                "name": "Gas standing charge",
                "number_amount": None,
                "entity_amount": "sensor.gas_standing_charge",
                "period": "month",
            },
        ],
    }

    await client.send_json({"id": 6, "type": "energy/save_prefs", **new_prefs})

    msg = await client.receive_json()

    assert msg["id"] == 6
    assert msg["success"]
    assert _without_legacy_keys(msg["result"]) == new_prefs

    assert data.STORAGE_KEY not in hass_storage, "expected not to be written yet"

    await flush_store((await data.async_get_manager(hass))._store)

    assert hass_storage[data.STORAGE_KEY]["data"] == new_prefs

    assert await is_configured(hass)

    # Verify info reflects data.
    await client.send_json({"id": 7, "type": "energy/info"})

    msg = await client.receive_json()

    assert msg["id"] == 7
    assert msg["success"]
    assert msg["result"] == {
        "cost_sensors": {
            "sensor.heat_pump_meter_2": "sensor.heat_pump_meter_2_cost",
            "sensor.return_to_grid_offpeak": (
                "sensor.return_to_grid_offpeak_compensation"
            ),
        },
        "fixed_cost_sensors": {
            "standing_charge": "sensor.standing_charge_fixed_cost",
            "gas_standing_charge": "sensor.gas_standing_charge_fixed_cost",
        },
        "solar_forecast_domains": ["some_domain"],
    }

    # Prefs with limited options (defaults will be applied by schema)
    new_prefs_2 = {
        "sources": [
            {
                "resource": "electricity",
                "type": "meter",
                "stat_energy_from": "sensor.heat_pump_meter",
                "stat_energy_to": None,
                "stat_cost": None,
                "stat_compensation": None,
                "entity_energy_price": None,
                "number_energy_price": None,
                "entity_energy_price_export": None,
                "number_energy_price_export": None,
            },
            {
                "resource": "electricity",
                "type": "production",
                "stat_energy_from": "my_solar_production",
                "config_entry_solar_forecast": None,
            },
        ],
    }

    await client.send_json({"id": 8, "type": "energy/save_prefs", **new_prefs_2})

    msg = await client.receive_json()

    assert msg["id"] == 8
    assert msg["success"]
    assert _without_legacy_keys(msg["result"]) == {**new_prefs, **new_prefs_2}
    assert "deprecated" not in caplog.text


async def test_save_preferences_drops_cost_adjustment_day(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test cost_adjustment_day is still accepted but not stored."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.heat_pump_meter",
                    "cost_adjustment_day": 0,
                }
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["success"]
    assert msg["result"]["sources"] == [
        {
            "resource": "electricity",
            "type": "meter",
            "stat_energy_from": "sensor.heat_pump_meter",
            "stat_energy_to": None,
            "stat_cost": None,
            "stat_compensation": None,
            "entity_energy_price": None,
            "number_energy_price": None,
            "entity_energy_price_export": None,
            "number_energy_price_export": None,
        }
    ]


async def test_save_preferences_meter_cost_defaults(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test gas and water meters store the cost keys they leave out as None."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "sources": [
                {
                    "resource": resource,
                    "type": "meter",
                    "stat_energy_from": f"sensor.{resource}",
                    "number_energy_price": 0.5,
                }
                for resource in ("gas", "water")
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"]["sources"] == [
        {
            "resource": resource,
            "type": "meter",
            "stat_energy_from": f"sensor.{resource}",
            "stat_cost": None,
            "entity_energy_price": None,
            "number_energy_price": 0.5,
        }
        for resource in ("gas", "water")
    ]


async def test_handle_duplicate_from_stat(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we handle duplicate from stats across multiple grid sources."""
    client = await hass_ws_client(hass)

    # Try to create two grids with the same import meter
    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "sources": [
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.heat_pump_meter",
                },
                {
                    "resource": "electricity",
                    "type": "meter",
                    "stat_energy_from": "sensor.heat_pump_meter",
                },
            ],
        }
    )

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_validate(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can validate the preferences."""
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/validate"})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["success"]
    assert msg["result"] == {
        "sources": [],
        "devices": [],
        "fixed_costs": [],
        "energy_sources": [],
        "device_consumption": [],
        "device_consumption_gas": [],
        "device_consumption_water": [],
        "device_consumption_heat": [],
    }


async def test_get_solar_forecast(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, mock_energy_platform
) -> None:
    """Test we get preferences."""
    entry = MockConfigEntry(domain="some_domain")
    entry.add_to_hass(hass)

    manager = await data.async_get_manager(hass)

    manager.data = data.EnergyManager.default_preferences()
    manager.data["sources"].append(
        {
            "resource": "electricity",
            "type": "production",
            "stat_energy_from": "my_solar_production",
            "config_entry_solar_forecast": [entry.entry_id],
        }
    )
    client = await hass_ws_client(hass)
    await hass.async_block_till_done()

    await client.send_json({"id": 5, "type": "energy/solar_forecast"})

    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["success"]
    assert msg["result"] == {
        entry.entry_id: {
            "wh_hours": {
                "2021-06-27T13:00:00+00:00": 12,
                "2021-06-27T14:00:00+00:00": 8,
            }
        }
    }


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
async def test_fossil_energy_consumption_no_co2(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption when co2 data is missing."""
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime("2021-09-01 00:00:00"))
    period2 = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 23:00:00"))
    period2_day_start = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 00:00:00"))
    period3 = dt_util.as_utc(dt_util.parse_datetime("2021-10-01 00:00:00"))
    period4 = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 23:00:00"))
    period4_day_start = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 00:00:00"))

    external_energy_statistics_1 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 2,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 3,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 5,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 8,
        },
    )
    external_energy_metadata_1 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_1",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }
    external_energy_statistics_2 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 20,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 30,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 50,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 80,
        },
    )
    external_energy_metadata_2 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_2",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(
        hass, external_energy_metadata_1, external_energy_statistics_1
    )
    async_add_external_statistics(
        hass, external_energy_metadata_2, external_energy_statistics_2
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "hour",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(22.0),
        period2.isoformat(): pytest.approx(33.0 - 22.0),
        period3.isoformat(): pytest.approx(55.0 - 33.0),
        period4.isoformat(): pytest.approx(88.0 - 55.0),
    }

    await client.send_json(
        {
            "id": 2,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "day",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(22.0),
        period2_day_start.isoformat(): pytest.approx(33.0 - 22.0),
        period3.isoformat(): pytest.approx(55.0 - 33.0),
        period4_day_start.isoformat(): pytest.approx(88.0 - 55.0),
    }

    await client.send_json(
        {
            "id": 3,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "month",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(33.0),
        period3.isoformat(): pytest.approx((55.0 - 33.0) + (88.0 - 55.0)),
    }


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
async def test_fossil_energy_consumption_hole(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption when some data points lack sum."""
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime("2021-09-01 00:00:00"))
    period2 = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 23:00:00"))
    period2_day_start = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 00:00:00"))
    period3 = dt_util.as_utc(dt_util.parse_datetime("2021-10-01 00:00:00"))
    period4 = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 23:00:00"))
    period4_day_start = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 00:00:00"))

    external_energy_statistics_1 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": None,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 3,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 5,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 8,
        },
    )
    external_energy_metadata_1 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_1",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }
    external_energy_statistics_2 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 20,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": None,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 50,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 80,
        },
    )
    external_energy_metadata_2 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_2",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(
        hass, external_energy_metadata_1, external_energy_statistics_1
    )
    async_add_external_statistics(
        hass, external_energy_metadata_2, external_energy_statistics_2
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "hour",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(20.0),
        period2.isoformat(): pytest.approx(3.0),
        period3.isoformat(): pytest.approx(32.0),
        period4.isoformat(): pytest.approx(88.0 - 55.0),
    }

    await client.send_json(
        {
            "id": 2,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "day",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(20.0),
        period2_day_start.isoformat(): pytest.approx(3.0),
        period3.isoformat(): pytest.approx(32.0),
        period4_day_start.isoformat(): pytest.approx(88.0 - 55.0),
    }

    await client.send_json(
        {
            "id": 3,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "month",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(23.0),
        period3.isoformat(): pytest.approx((55.0 - 3.0) + (88.0 - 55.0) - 20.0),
    }


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
async def test_fossil_energy_consumption_no_data(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption when there is no data."""
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime("2021-09-01 00:00:00"))
    period2 = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 23:00:00"))
    period3 = dt_util.as_utc(dt_util.parse_datetime("2021-10-01 00:00:00"))
    period4 = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 23:00:00"))

    external_energy_statistics_1 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": None,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 3,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 5,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 8,
        },
    )
    external_energy_metadata_1 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_1",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }
    external_energy_statistics_2 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 20,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": None,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 50,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 80,
        },
    )
    external_energy_metadata_2 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_2",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(
        hass, external_energy_metadata_1, external_energy_statistics_1
    )
    async_add_external_statistics(
        hass, external_energy_metadata_2, external_energy_statistics_2
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1_missing",
                "test:total_energy_import_tariff_2_missing",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "hour",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}

    await client.send_json(
        {
            "id": 2,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1_missing",
                "test:total_energy_import_tariff_2_missing",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "day",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}

    await client.send_json(
        {
            "id": 3,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1_missing",
                "test:total_energy_import_tariff_2_missing",
            ],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "month",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
async def test_fossil_energy_consumption(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption with co2 sensor data."""
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime("2021-09-01 00:00:00"))
    period2 = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 23:00:00"))
    period2_day_start = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 00:00:00"))
    period3 = dt_util.as_utc(dt_util.parse_datetime("2021-10-01 00:00:00"))
    period4 = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 23:00:00"))
    period4_day_start = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 00:00:00"))

    external_energy_statistics_1 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 2,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 3,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 4,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 5,
        },
    )
    external_energy_metadata_1 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_1",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }
    external_energy_statistics_2 = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 20000,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 30000,
        },
        {
            "start": period3,
            "last_reset": None,
            "state": 2,
            "sum": 40000,
        },
        {
            "start": period4,
            "last_reset": None,
            "state": 3,
            "sum": 50000,
        },
    )
    external_energy_metadata_2 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import_tariff_2",
        "unit_class": "energy",
        "unit_of_measurement": "Wh",
    }
    external_co2_statistics = (
        {
            "start": period1,
            "last_reset": None,
            "mean": 10,
        },
        {
            "start": period2,
            "last_reset": None,
            "mean": 30,
        },
        {
            "start": period3,
            "last_reset": None,
            "mean": 60,
        },
        {
            "start": period4,
            "last_reset": None,
            "mean": 90,
        },
    )
    external_co2_metadata = {
        "has_sum": False,
        "mean_type": StatisticMeanType.ARITHMETIC,
        "name": "Fossil percentage",
        "source": "test",
        "statistic_id": "test:fossil_percentage",
        "unit_class": None,
        "unit_of_measurement": "%",
    }

    async_add_external_statistics(
        hass, external_energy_metadata_1, external_energy_statistics_1
    )
    async_add_external_statistics(
        hass, external_energy_metadata_2, external_energy_statistics_2
    )
    async_add_external_statistics(hass, external_co2_metadata, external_co2_statistics)
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:fossil_percentage",
            "period": "hour",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(11.0 * 0.2),
        period2.isoformat(): pytest.approx((33.0 - 22.0) * 0.3),
        period3.isoformat(): pytest.approx((44.0 - 33.0) * 0.6),
        period4.isoformat(): pytest.approx((55.0 - 44.0) * 0.9),
    }

    await client.send_json(
        {
            "id": 2,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:fossil_percentage",
            "period": "day",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(11.0 * 0.2),
        period2_day_start.isoformat(): pytest.approx((33.0 - 22.0) * 0.3),
        period3.isoformat(): pytest.approx((44.0 - 33.0) * 0.6),
        period4_day_start.isoformat(): pytest.approx((55.0 - 44.0) * 0.9),
    }

    await client.send_json(
        {
            "id": 3,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:fossil_percentage",
            "period": "month",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        period1.isoformat(): pytest.approx(11.0 * 0.5),
        period3.isoformat(): pytest.approx(
            ((44.0 - 33.0) * 0.6) + ((55.0 - 44.0) * 0.9)
        ),
    }


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
async def test_fossil_energy_consumption_partial_month(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption includes a trailing partial month."""
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime("2021-09-01 00:00:00"))
    period2 = dt_util.as_utc(dt_util.parse_datetime("2021-09-15 12:00:00"))

    external_energy_statistics = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 2,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 5,
        },
    )
    external_energy_metadata = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(
        hass, external_energy_metadata, external_energy_statistics
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": ["test:total_energy_import"],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": "month",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    # The data ends mid-month, the partial month must still be reported
    assert response["result"] == {period1.isoformat(): pytest.approx(5.0)}


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
@pytest.mark.parametrize(
    ("period", "first_stat", "last_stat", "first_bucket"),
    [
        # A fixed 1-day offset from the first hour of the 25h day 2021-10-31
        # would still be on that day
        ("day", "2021-10-30 12:00:00", "2021-10-31 00:00:00", "2021-10-30 00:00:00"),
        # A fixed 31-day offset from the first hour of October would still be
        # in October because the clocks go back on 2021-10-31
        ("month", "2021-09-15 00:00:00", "2021-10-01 00:00:00", "2021-09-01 00:00:00"),
    ],
)
async def test_fossil_energy_consumption_trailing_period_dst(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    period: str,
    first_stat: str,
    last_stat: str,
    first_bucket: str,
) -> None:
    """Test the trailing period is kept when a DST change follows the last hour."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime(first_stat))
    period2 = dt_util.as_utc(dt_util.parse_datetime(last_stat))
    first_period_start = dt_util.as_utc(dt_util.parse_datetime(first_bucket))

    external_energy_statistics = (
        {
            "start": period1,
            "last_reset": None,
            "state": 0,
            "sum": 2,
        },
        {
            "start": period2,
            "last_reset": None,
            "state": 1,
            "sum": 5,
        },
    )
    external_energy_metadata = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(
        hass, external_energy_metadata, external_energy_statistics
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": ["test:total_energy_import"],
            "co2_statistic_id": "test:co2_ratio_missing",
            "period": period,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {
        first_period_start.isoformat(): pytest.approx(2.0),
        period2.isoformat(): pytest.approx(3.0),
    }


async def test_fossil_energy_consumption_checks(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption parameter validation."""
    client = await hass_ws_client(hass)
    now = dt_util.utcnow()

    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": "donald_duck",
            "end_time": now.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:fossil_percentage",
            "period": "hour",
        }
    )

    msg = await client.receive_json()

    assert msg["id"] == 1
    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_start_time",
        "message": "Invalid start_time",
    }

    await client.send_json(
        {
            "id": 2,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": "donald_duck",
            "energy_statistic_ids": [
                "test:total_energy_import_tariff_1",
                "test:total_energy_import_tariff_2",
            ],
            "co2_statistic_id": "test:fossil_percentage",
            "period": "hour",
        }
    )

    msg = await client.receive_json()

    assert msg["id"] == 2
    assert not msg["success"]
    assert msg["error"] == {"code": "invalid_end_time", "message": "Invalid end_time"}


@pytest.mark.freeze_time("2021-08-01 01:00:00+00:00")
async def test_fossil_energy_consumption_check_missing_hour(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the API keeps the first hour of data for the time frame."""

    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2021-08-01 05:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    hour1 = dt_util.as_utc(dt_util.parse_datetime("2021-08-01 01:00:00"))
    hour2 = dt_util.as_utc(dt_util.parse_datetime("2021-08-01 02:00:00"))
    hour3 = dt_util.as_utc(dt_util.parse_datetime("2021-08-01 03:00:00"))
    hour4 = dt_util.as_utc(dt_util.parse_datetime("2021-08-01 04:00:00"))

    # add energy statistics for 4 hours
    energy_statistics_1 = (
        {
            "start": hour1,
            "last_reset": None,
            "state": 0,
            "sum": 1,
        },
        {
            "start": hour2,
            "last_reset": None,
            "state": 1,
            "sum": 3,
        },
        {
            "start": hour3,
            "last_reset": None,
            "state": 2,
            "sum": 5,
        },
        {
            "start": hour4,
            "last_reset": None,
            "state": 3,
            "sum": 8,
        },
    )
    energy_metadata_1 = {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Total imported energy",
        "source": "test",
        "statistic_id": "test:total_energy_import",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(hass, energy_metadata_1, energy_statistics_1)

    # add co2 statistics for 4 hours
    co2_statistics = (
        {
            "start": hour1,
            "last_reset": None,
            "mean": 10,
        },
        {
            "start": hour2,
            "last_reset": None,
            "mean": 30,
        },
        {
            "start": hour3,
            "last_reset": None,
            "mean": 60,
        },
        {
            "start": hour4,
            "last_reset": None,
            "mean": 90,
        },
    )
    co2_metadata = {
        "has_sum": False,
        "mean_type": StatisticMeanType.ARITHMETIC,
        "name": "Fossil percentage",
        "source": "test",
        "statistic_id": "test:fossil_percentage",
        "unit_class": None,
        "unit_of_measurement": "%",
    }

    async_add_external_statistics(hass, co2_metadata, co2_statistics)
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:total_energy_import",
            ],
            "co2_statistic_id": "test:fossil_percentage",
            "period": "hour",
        }
    )

    # check if we received deltas for the requested time frame
    response = await client.receive_json()
    assert response["success"]
    assert list(response["result"].keys()) == [
        hour1.isoformat(),
        hour2.isoformat(),
        hour3.isoformat(),
        hour4.isoformat(),
    ]


@pytest.mark.parametrize(
    ("compiled_energy", "short_term_co2", "expected_hour_14"),
    [
        pytest.param(
            (),
            (30.0, 50.0),
            pytest.approx(6.0),
            id="current_hour",
            marks=pytest.mark.freeze_time("2024-03-15 14:17:00+00:00"),
        ),
        pytest.param(
            (),
            (30.0, 50.0),
            pytest.approx(6.0),
            id="previous_hour_not_compiled",
            marks=pytest.mark.freeze_time("2024-03-15 15:00:05+00:00"),
        ),
        pytest.param(
            ({"start": "2024-03-15 14:00:00+00:00", "state": 35.0, "sum": 35.0},),
            (),
            pytest.approx(15.0),
            id="compiled_hour_without_co2",
            marks=pytest.mark.freeze_time("2024-03-15 15:17:00+00:00"),
        ),
    ],
)
async def test_fossil_energy_consumption_hour_without_hourly_co2(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    compiled_energy: tuple[dict[str, Any], ...],
    short_term_co2: tuple[float, ...],
    expected_hour_14: float,
) -> None:
    """Hours without an hourly CO₂ mean use its 5-minute means, else 100% fossil."""
    await hass.config.async_set_time_zone("UTC")
    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    hour_12 = dt_util.as_utc(dt_util.parse_datetime("2024-03-15 12:00:00+00:00"))
    hour_13 = dt_util.as_utc(dt_util.parse_datetime("2024-03-15 13:00:00+00:00"))
    hour_14 = dt_util.as_utc(dt_util.parse_datetime("2024-03-15 14:00:00+00:00"))
    day_start = dt_util.as_utc(dt_util.parse_datetime("2024-03-15 00:00:00+00:00"))
    day_end = dt_util.as_utc(dt_util.parse_datetime("2024-03-16 00:00:00+00:00"))

    energy_id = "sensor.total_energy_import"
    co2_id = "sensor.fossil_percentage"

    async_import_statistics(
        hass,
        {
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
            "name": "Total imported energy",
            "source": "recorder",
            "statistic_id": energy_id,
            "unit_class": "energy",
            "unit_of_measurement": "kWh",
        },
        (
            {
                "start": hour_12,
                "last_reset": None,
                "state": 10.0,
                "sum": 10.0,
            },
            {
                "start": hour_13,
                "last_reset": None,
                "state": 20.0,
                "sum": 20.0,
            },
            *(
                {
                    **row,
                    "start": dt_util.parse_datetime(row["start"]),
                    "last_reset": None,
                }
                for row in compiled_energy
            ),
        ),
    )
    async_import_statistics(
        hass,
        {
            "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "name": "Fossil percentage",
            "source": "recorder",
            "statistic_id": co2_id,
            "unit_class": None,
            "unit_of_measurement": "%",
        },
        (
            {"start": hour_12, "mean": 50.0, "min": 50.0, "max": 50.0},
            {"start": hour_13, "mean": 20.0, "min": 20.0, "max": 20.0},
        ),
    )
    await async_wait_recording_done(hass)

    metadata = get_metadata(hass, statistic_ids={energy_id, co2_id})
    metadata_id = metadata[energy_id][0]
    with session_scope(hass=hass) as session:
        for index, co2_mean in enumerate(short_term_co2):
            session.add(
                StatisticsShortTerm.from_stats(
                    metadata[co2_id][0],
                    {
                        "start": hour_14 + timedelta(minutes=5 * index),
                        "mean": co2_mean,
                        "min": co2_mean,
                        "max": co2_mean,
                    },
                )
            )
        for minutes, state, sum_ in (
            (0, 25.0, 25.0),
            (5, 30.0, 30.0),
            (10, 35.0, 35.0),
        ):
            session.add(
                StatisticsShortTerm.from_stats(
                    metadata_id,
                    {
                        "start": hour_14 + timedelta(minutes=minutes),
                        "last_reset": None,
                        "state": state,
                        "sum": sum_,
                    },
                )
            )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": day_start.isoformat(),
            "end_time": day_end.isoformat(),
            "energy_statistic_ids": [energy_id],
            "co2_statistic_id": co2_id,
            "period": "hour",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    # hour_12 change 10 * 50% = 5; hour_13 change 10 * 20% = 2. hour_14 change
    # 15 * average of the 5-minute means, or 100% fossil without them.
    assert response["result"] == {
        hour_12.isoformat(): pytest.approx(5.0),
        hour_13.isoformat(): pytest.approx(2.0),
        hour_14.isoformat(): expected_hour_14,
    }


@pytest.mark.freeze_time("2021-08-01 00:00:00+00:00")
async def test_fossil_energy_consumption_missing_sum(
    recorder_mock: Recorder, hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test fossil_energy_consumption statistics missing sum."""
    now = dt_util.utcnow()
    later = dt_util.as_utc(dt_util.parse_datetime("2022-09-01 00:00:00"))

    await async_setup_component(hass, "history", {})
    await async_setup_component(hass, "sensor", {})
    await async_recorder_block_till_done(hass)

    period1 = dt_util.as_utc(dt_util.parse_datetime("2021-09-01 00:00:00"))
    period2 = dt_util.as_utc(dt_util.parse_datetime("2021-09-30 23:00:00"))
    period3 = dt_util.as_utc(dt_util.parse_datetime("2021-10-01 00:00:00"))
    period4 = dt_util.as_utc(dt_util.parse_datetime("2021-10-31 23:00:00"))

    external_energy_statistics_1 = (
        {"start": period1, "last_reset": None, "state": 0, "mean": 2},
        {"start": period2, "last_reset": None, "state": 1, "mean": 3},
        {"start": period3, "last_reset": None, "state": 2, "mean": 4},
        {"start": period4, "last_reset": None, "state": 3, "mean": 5},
    )
    external_energy_metadata_1 = {
        "has_sum": False,
        "mean_type": StatisticMeanType.ARITHMETIC,
        "name": "Mean imported energy",
        "source": "test",
        "statistic_id": "test:mean_energy_import_tariff",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }

    async_add_external_statistics(
        hass, external_energy_metadata_1, external_energy_statistics_1
    )
    await async_wait_recording_done(hass)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "energy/fossil_energy_consumption",
            "start_time": now.isoformat(),
            "end_time": later.isoformat(),
            "energy_statistic_ids": [
                "test:mean_energy_import_tariff",
            ],
            "co2_statistic_id": "",
            "period": "hour",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"] == {}


async def test_save_home_source(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a whole-home consumption meter can be saved."""
    client = await hass_ws_client(hass)
    sources = [
        {
            "resource": "electricity",
            "type": "production",
            "stat_energy_from": "sensor.solar_production",
            "config_entry_solar_forecast": None,
        },
        {
            "resource": "electricity",
            "type": "home",
            "stat_energy_to": "sensor.home_energy",
            "stat_rate": "sensor.home_power",
            "name": "Main meter",
        },
    ]

    await client.send_json({"id": 5, "type": "energy/save_prefs", "sources": sources})
    msg = await client.receive_json()

    assert msg["id"] == 5
    assert msg["success"]
    assert msg["result"]["sources"] == sources

    await client.send_json({"id": 6, "type": "energy/get_prefs"})
    msg = await client.receive_json()

    assert msg["result"]["sources"] == sources


@pytest.mark.parametrize(
    "energy_sources",
    [
        pytest.param(
            [
                {
                    "resource": "electricity",
                    "type": "home",
                    "stat_energy_to": "sensor.home_a",
                },
                {
                    "resource": "electricity",
                    "type": "home",
                    "stat_energy_to": "sensor.home_b",
                },
            ],
            id="two_home_sources",
        ),
        pytest.param(
            [{"resource": "electricity", "type": "home"}], id="missing_stat_energy_to"
        ),
    ],
)
async def test_save_home_source_invalid(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    energy_sources: list[dict[str, Any]],
) -> None:
    """Test invalid home source configurations are rejected."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 5, "type": "energy/save_prefs", "sources": energy_sources}
    )
    msg = await client.receive_json()

    assert msg["id"] == 5
    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_save_battery_directions(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a battery measured per direction next to one measured in total."""
    client = await hass_ws_client(hass)
    total_battery = {
        "resource": "electricity",
        "type": "storage",
        "stat_energy_from": "sensor.battery_energy_from",
        "stat_energy_to": "sensor.battery_energy_to",
    }
    directions_battery = {
        "resource": "electricity",
        "type": "storage",
        "stat_energy_from_grid": "sensor.battery_from_grid",
        "stat_energy_from_solar": "sensor.battery_from_solar",
        "stat_energy_to_home": "sensor.battery_to_home",
        "rate_config": {
            "stat_rate_from_solar": "sensor.battery_from_solar_power",
            "stat_rate_to_home": "sensor.battery_to_home_power",
        },
    }

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "sources": [total_battery, directions_battery],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    saved = [
        total_battery,
        {
            **directions_battery,
            "stat_rate": "sensor.energy_battery_battery_from_solar_power"
            "_battery_to_home_power_net_power",
        },
    ]
    assert msg["result"]["sources"] == saved

    # Saving the stored preferences again keeps them
    await client.send_json({"id": 6, "type": "energy/save_prefs", "sources": saved})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"]["sources"] == saved


async def test_save_battery_directions_invalid(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a battery mixing total and direction energy is rejected."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "sources": [
                {
                    "resource": "electricity",
                    "type": "storage",
                    "stat_energy_from": "sensor.battery_energy_from",
                    "stat_energy_to": "sensor.battery_energy_to",
                    "stat_energy_to_home": "sensor.battery_to_home",
                }
            ],
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


_GRID = {
    "stat_energy_from": "sensor.grid_import",
    "stat_energy_to": None,
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": None,
    "stat_compensation": None,
    "entity_energy_price_export": None,
    "number_energy_price_export": None,
    "stat_rate": "sensor.grid_power",
}
GRID_SOURCE = {
    "resource": "electricity",
    "type": "meter",
    **_GRID,
    "rate_config": {"stat_rate": "sensor.grid_power"},
}
LEGACY_GRID_SOURCE = {
    "type": "grid",
    **_GRID,
    "power_config": {"stat_rate": "sensor.grid_power"},
}
_BATTERY = {
    "stat_energy_from": "sensor.battery_from",
    "stat_energy_to": "sensor.battery_to",
    "stat_rate": "sensor.battery_power_inverted",
}
BATTERY_SOURCE = {
    "resource": "electricity",
    "type": "storage",
    **_BATTERY,
    "rate_config": {"stat_rate_inverted": "sensor.battery_power"},
}
LEGACY_BATTERY_SOURCE = {
    "type": "battery",
    **_BATTERY,
    "power_config": {"stat_rate_inverted": "sensor.battery_power"},
}
_SOLAR = {"stat_energy_from": "sensor.solar"}
SOLAR_SOURCE = {"resource": "electricity", "type": "production", **_SOLAR}
LEGACY_SOLAR_SOURCE = {"type": "solar", **_SOLAR}
_GAS = {
    "stat_energy_from": "sensor.gas",
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": None,
}
GAS_SOURCE = {"resource": "gas", "type": "meter", **_GAS}
LEGACY_GAS_SOURCE = {"type": "gas", **_GAS}
SOURCES = [GRID_SOURCE, BATTERY_SOURCE, GAS_SOURCE]
LEGACY_SOURCES = [LEGACY_GRID_SOURCE, LEGACY_BATTERY_SOURCE, LEGACY_GAS_SOURCE]
FRIDGE = {"stat_consumption": "sensor.fridge"}
STOVE = {"stat_consumption": "sensor.stove"}
SHOWER = {"stat_consumption": "sensor.shower"}
STANDING_CHARGE = {
    "id": "standing_charge",
    "name": "Standing charge",
    "number_amount": 0.5,
    "entity_amount": None,
    "period": "day",
}
GAS_STANDING_CHARGE = {**STANDING_CHARGE, "id": "gas_standing_charge"}


async def test_get_preferences_legacy_keys(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the preferences include the deprecated keys of the 2026 format."""
    manager = await data.async_get_manager(hass)
    await manager.async_update(
        {
            "sources": SOURCES,
            "devices": [
                {"resource": "gas", **STOVE},
                {"resource": "electricity", **FRIDGE},
                {"resource": "water", **SHOWER},
            ],
            "fixed_costs": [
                {"resource": "electricity", **STANDING_CHARGE},
                {"resource": "gas", **GAS_STANDING_CHARGE},
            ],
        }
    )
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})
    msg = await client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "sources": SOURCES,
        "devices": [
            {"resource": "gas", **STOVE},
            {"resource": "electricity", **FRIDGE},
            {"resource": "water", **SHOWER},
        ],
        "fixed_costs": [
            {"resource": "electricity", "type": "grid", **STANDING_CHARGE},
            {"resource": "gas", "type": "gas", **GAS_STANDING_CHARGE},
        ],
        "energy_sources": LEGACY_SOURCES,
        "device_consumption": [FRIDGE],
        "device_consumption_gas": [STOVE],
        "device_consumption_water": [SHOWER],
        "device_consumption_heat": [],
    }


async def test_save_preferences_legacy_keys(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test saving the deprecated keys replaces only the given resources."""
    manager = await data.async_get_manager(hass)
    await manager.async_update(
        {
            "devices": [
                {"resource": "electricity", **FRIDGE},
                {"resource": "water", **SHOWER},
                {"resource": "gas", **STOVE},
            ]
        }
    )
    client = await hass_ws_client(hass)
    bath = {"stat_consumption": "sensor.bath"}

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "energy_sources": LEGACY_SOURCES,
            "device_consumption_water": [bath],
            "fixed_costs": [
                {"type": "grid", **STANDING_CHARGE},
                {"resource": "gas", **GAS_STANDING_CHARGE},
            ],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert manager.data == {
        "sources": SOURCES,
        "devices": [
            {"resource": "electricity", **FRIDGE},
            {"resource": "gas", **STOVE},
            {"resource": "water", **bath},
        ],
        "fixed_costs": [
            {"resource": "electricity", **STANDING_CHARGE},
            {"resource": "gas", **GAS_STANDING_CHARGE},
        ],
    }
    assert msg["result"]["energy_sources"] == LEGACY_SOURCES
    assert msg["result"]["device_consumption_water"] == [bath]
    assert msg["result"]["fixed_costs"][0]["type"] == "grid"
    assert (
        "Saving the energy preferences with energy_sources, device_consumption_water,"
        " fixed_costs[].type is deprecated and will be removed in Home Assistant"
        " 2028.1"
    ) in caplog.text


async def test_save_preferences_legacy_round_trip(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a legacy client spreading get_prefs output back into save_prefs."""
    manager = await data.async_get_manager(hass)
    await manager.async_update(
        {
            "sources": SOURCES,
            "devices": [
                {"resource": "electricity", **FRIDGE},
                {"resource": "water", **SHOWER},
            ],
            "fixed_costs": [{"resource": "electricity", **STANDING_CHARGE}],
        }
    )
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})
    prefs = (await client.receive_json())["result"]

    bath = {"stat_consumption": "sensor.bath"}
    await client.send_json(
        {
            "id": 6,
            "type": "energy/save_prefs",
            **prefs,
            "device_consumption_water": [SHOWER, bath],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert manager.data == {
        "sources": SOURCES,
        "devices": [
            {"resource": "electricity", **FRIDGE},
            {"resource": "water", **SHOWER},
            {"resource": "water", **bath},
        ],
        "fixed_costs": [{"resource": "electricity", **STANDING_CHARGE}],
    }
    assert "deprecated" in caplog.text


@pytest.mark.parametrize(
    ("changes", "sources"),
    [
        pytest.param(
            {"energy_sources": [*LEGACY_SOURCES, LEGACY_SOLAR_SOURCE]},
            [*SOURCES, SOLAR_SOURCE],
            id="energy_sources",
        ),
        pytest.param(
            {"sources": [*SOURCES, SOLAR_SOURCE]},
            [*SOURCES, SOLAR_SOURCE],
            id="sources",
        ),
    ],
)
async def test_save_preferences_round_trip_sources(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    changes: dict[str, Any],
    sources: list[dict[str, Any]],
) -> None:
    """Test spreading get_prefs output saves a change to either key of the sources."""
    manager = await data.async_get_manager(hass)
    await manager.async_update({"sources": SOURCES})
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})
    prefs = (await client.receive_json())["result"]

    await client.send_json({"id": 6, "type": "energy/save_prefs", **prefs, **changes})
    msg = await client.receive_json()

    assert msg["success"]
    assert manager.data["sources"] == sources


@pytest.mark.parametrize(
    "prefs",
    [
        {"sources": [GRID_SOURCE], "energy_sources": [LEGACY_SOLAR_SOURCE]},
        {"sources": [LEGACY_GRID_SOURCE]},
        {"energy_sources": [GRID_SOURCE]},
        {
            "devices": [{"resource": "electricity", **FRIDGE}],
            "device_consumption_gas": [STOVE],
        },
        {"fixed_costs": [{"resource": "gas", "type": "water", **STANDING_CHARGE}]},
        {"fixed_costs": [{"type": "electricity", **STANDING_CHARGE}]},
    ],
)
async def test_save_preferences_conflicting_legacy_keys(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, prefs: dict[str, Any]
) -> None:
    """Test conflicting or mixed up formats of a key and its deprecated key."""
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/save_prefs", **prefs})
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"
    assert (await data.async_get_manager(hass)).data is None


async def test_validate_legacy_keys(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the device issues are also split per deprecated key."""
    manager = await data.async_get_manager(hass)
    await manager.async_update(
        {
            "devices": [
                {"resource": "water", **SHOWER},
                {"resource": "electricity", **FRIDGE},
                {"resource": "water", "stat_consumption": "sensor.bath"},
            ]
        }
    )
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/validate"})
    msg = await client.receive_json()

    assert msg["success"]
    result = msg["result"]

    def issues(entity_id: str) -> list[dict[str, Any]]:
        return [
            {
                "type": issue_type,
                "affected_entities": [[entity_id, None]],
                "translation_placeholders": None,
            }
            for issue_type in ("statistics_not_defined", "entity_not_defined")
        ]

    assert result["devices"] == [
        issues("sensor.shower"),
        issues("sensor.fridge"),
        issues("sensor.bath"),
    ]
    assert result["device_consumption"] == [issues("sensor.fridge")]
    assert result["device_consumption_water"] == [
        issues("sensor.shower"),
        issues("sensor.bath"),
    ]
    assert result["device_consumption_gas"] == []
    assert result["device_consumption_heat"] == []
    assert result["energy_sources"] == result["sources"] == []


PELLETS_SOURCE = {
    "resource": "pellets",
    "type": "meter",
    "stat_energy_from": "sensor.pellets",
}


async def test_custom_resource_without_legacy_format(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a source without a deprecated format is kept out of energy_sources."""
    manager = await data.async_get_manager(hass)
    await manager.async_update({"sources": [GRID_SOURCE, PELLETS_SOURCE]})
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})
    prefs = (await client.receive_json())["result"]
    assert prefs["sources"] == [GRID_SOURCE, PELLETS_SOURCE]
    assert prefs["energy_sources"] == [LEGACY_GRID_SOURCE]

    await client.send_json({"id": 6, "type": "energy/validate"})
    result = (await client.receive_json())["result"]
    assert len(result["sources"]) == 2
    assert result["energy_sources"] == result["sources"][:1]

    await client.send_json(
        {"id": 7, "type": "energy/save_prefs", "energy_sources": [LEGACY_GAS_SOURCE]}
    )
    assert (await client.receive_json())["success"]
    assert manager.data["sources"] == [GAS_SOURCE, PELLETS_SOURCE]


async def test_save_preferences_round_trip_migrated_source(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a stored source without its default keys does not look changed."""
    manager = await data.async_get_manager(hass)
    stored_gas = {"resource": "gas", "type": "meter", "stat_energy_from": "sensor.gas"}
    await manager.async_update({"sources": [stored_gas]})
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})
    prefs = (await client.receive_json())["result"]

    await client.send_json(
        {
            "id": 6,
            "type": "energy/save_prefs",
            **prefs,
            "energy_sources": [*prefs["energy_sources"], LEGACY_SOLAR_SOURCE],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert manager.data["sources"] == [GAS_SOURCE, SOLAR_SOURCE]


@pytest.mark.parametrize(
    "fixed_cost",
    [
        {"resource": "electricity", "type": "gas"},
        {"resource": "gas", "type": "grid"},
    ],
)
async def test_save_preferences_round_trip_fixed_cost_resource(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fixed_cost: dict[str, str],
) -> None:
    """Test spreading get_prefs output saves a change to either key of a fixed cost."""
    manager = await data.async_get_manager(hass)
    await manager.async_update(
        {"fixed_costs": [{"resource": "electricity", **STANDING_CHARGE}]}
    )
    client = await hass_ws_client(hass)

    await client.send_json({"id": 5, "type": "energy/get_prefs"})
    prefs = (await client.receive_json())["result"]

    await client.send_json(
        {
            "id": 6,
            "type": "energy/save_prefs",
            **prefs,
            "fixed_costs": [{**prefs["fixed_costs"][0], **fixed_cost}],
        }
    )
    msg = await client.receive_json()

    assert msg["success"]
    assert manager.data["fixed_costs"] == [{"resource": "gas", **STANDING_CHARGE}]


async def test_save_preferences_fixed_cost_both_keys_changed(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a fixed cost whose resource and type both change to different values."""
    manager = await data.async_get_manager(hass)
    current = [{"resource": "electricity", **STANDING_CHARGE}]
    await manager.async_update({"fixed_costs": current})
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "fixed_costs": [{"resource": "gas", "type": "water", **STANDING_CHARGE}],
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"
    assert manager.data["fixed_costs"] == current


@pytest.mark.parametrize(
    ("bath_devices", "success"),
    [([SHOWER], True), ([{"stat_consumption": "sensor.bath"}], False)],
)
async def test_save_preferences_devices_and_legacy_keys(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    bath_devices: list[dict[str, str]],
    success: bool,
) -> None:
    """Test changes to devices and a deprecated key are saved when they agree."""
    manager = await data.async_get_manager(hass)
    current = [{"resource": "electricity", **FRIDGE}]
    await manager.async_update({"devices": current})
    client = await hass_ws_client(hass)
    devices = [{"resource": "water", **SHOWER}, {"resource": "electricity", **FRIDGE}]

    await client.send_json(
        {
            "id": 5,
            "type": "energy/save_prefs",
            "devices": devices,
            "device_consumption": [FRIDGE],
            "device_consumption_water": bath_devices,
        }
    )
    msg = await client.receive_json()

    assert msg["success"] is success
    assert manager.data["devices"] == (devices if success else current)
