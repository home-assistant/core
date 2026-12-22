"""Tests for the energy repairs."""

import asyncio
import threading
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import flush_store
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components import recorder
from homeassistant.components.energy import DOMAIN, async_get_manager
from homeassistant.components.energy.data import EnergyManager
from homeassistant.components.energy.resources import ENERGY_SOURCE_SCHEMA
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

GAS_SOURCE = {
    "resource": "gas",
    "type": "meter",
    "stat_energy_from": "sensor.district_heating",
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": 0.1,
    "name": "District heating",
}
GAS_M3_SOURCE = {
    "resource": "gas",
    "type": "meter",
    "stat_energy_from": "sensor.gas_m3",
    "stat_cost": None,
    "entity_energy_price": None,
    "number_energy_price": None,
}
ISSUE_ID = "gas_in_energy_units_sensor.district_heating"
GAS_FIXED_COST = {
    "id": "gas_standing_charge",
    "resource": "gas",
    "name": "Standing charge",
    "number_amount": 0.5,
    "entity_amount": None,
    "period": "day",
}
GRID_FIXED_COST = {
    **GAS_FIXED_COST,
    "id": "grid_standing_charge",
    "resource": "electricity",
}
UNITS = {
    "sensor.district_heating": "kWh",
    "sensor.gas_m3": "m³",
    "sensor.gas_flow": "m³/h",
    "sensor.heat_power": "kW",
    "sensor.boiler": "kWh",
    "sensor.boiler_flow": "m³/h",
    "sensor.radiator": "kWh",
    "sensor.radiator_power": "W",
    "sensor.stove": "m³",
    "sensor.gas_therm": "thm",
    "sensor.floor": "kWh",
}


@pytest.fixture(autouse=True)
def mock_recorder(recorder_mock: Recorder) -> None:
    """Set up the recorder before Home Assistant."""


@pytest.fixture
async def manager(
    hass: HomeAssistant,
    mock_get_metadata: dict[str, Any],
) -> EnergyManager:
    """Set up energy and repairs with statistics in the units above."""
    mock_get_metadata.update(
        {stat: (1, {"unit_of_measurement": unit}) for stat, unit in UNITS.items()}
    )
    assert await async_setup_component(hass, "repairs", {})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    return await async_get_manager(hass)


async def _async_fix(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, step: str
) -> dict[str, Any]:
    """Run the fix flow of the issue with the given menu option."""
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    assert result["type"] == "menu"
    assert result["menu_options"] == ["migrate", "ignore"]
    assert result["description_placeholders"] == {"name": "District heating"}
    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": step}
    )
    await hass.async_block_till_done()
    return result


async def test_issue_per_gas_source_in_energy_units(
    issue_registry: ir.IssueRegistry, manager: EnergyManager
) -> None:
    """Test only gas sources measured in energy units, but therms, raise an issue."""
    await manager.async_update(
        {
            "sources": [
                GAS_SOURCE,
                GAS_M3_SOURCE,
                {**GAS_M3_SOURCE, "stat_energy_from": "sensor.gas_therm"},
                {**GAS_SOURCE, "resource": "heat", "stat_energy_from": "sensor.boiler"},
            ]
        }
    )

    assert set(issue_registry.issues) == {(DOMAIN, ISSUE_ID)}
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.is_fixable
    assert not issue.is_persistent
    assert issue.translation_placeholders == {"name": "District heating"}
    assert issue.learn_more_url == "https://www.home-assistant.io/docs/energy/"

    await manager.async_update({"sources": [GAS_M3_SOURCE]})

    assert not issue_registry.issues


async def test_issue_on_start(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    mock_get_metadata: dict[str, Any],
) -> None:
    """Test the issue is raised for the stored preferences."""
    mock_get_metadata["sensor.district_heating"] = (1, {"unit_of_measurement": "GJ"})
    hass_storage[DOMAIN] = {
        "version": 2,
        "minor_version": 1,
        "key": DOMAIN,
        "data": {**EnergyManager.default_preferences(), "sources": [GAS_SOURCE]},
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID)


async def test_issue_from_entity_unit(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    manager: EnergyManager,
    mock_get_metadata: dict[str, Any],
) -> None:
    """Test the entity gives the unit without statistics, and the name without one."""
    mock_get_metadata["sensor.district_heating"] = None
    hass.states.async_set(
        "sensor.district_heating",
        "1",
        {"unit_of_measurement": "MWh", "friendly_name": "Heat meter"},
    )
    source = {key: value for key, value in GAS_SOURCE.items() if key != "name"}

    await manager.async_update({"sources": [source]})

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_placeholders == {"name": "Heat meter"}


async def test_ignore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_storage: dict[str, Any],
    issue_registry: ir.IssueRegistry,
    manager: EnergyManager,
    mock_get_metadata: dict[str, Any],
) -> None:
    """Test ignoring the issue keeps the source and survives later checks."""
    await manager.async_update({"sources": [GAS_SOURCE]})

    result = await _async_fix(hass, hass_client, "ignore")

    assert result["type"] == "abort"
    assert result["reason"] == "issue_ignored"
    assert manager.data is not None
    assert manager.data["sources"] == [GAS_SOURCE]

    await manager.async_update({"sources": [GAS_SOURCE, GAS_M3_SOURCE]})
    # Statistics that are missing or without a unit keep the issue too
    mock_get_metadata["sensor.district_heating"] = None
    await manager.async_update({"sources": [GAS_SOURCE]})
    mock_get_metadata["sensor.district_heating"] = (1, {"unit_of_measurement": None})
    await manager.async_update({"sources": [GAS_SOURCE]})

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None
    await flush_store(issue_registry._store)
    stored = hass_storage[ir.STORAGE_KEY]["data"]["issues"]
    assert [(item["issue_id"], item["dismissed_version"]) for item in stored] == [
        (ISSUE_ID, issue.dismissed_version)
    ]


async def test_migrate(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    issue_registry: ir.IssueRegistry,
    manager: EnergyManager,
) -> None:
    """Test moving the last gas source moves gas devices and fixed costs too."""
    heat_device = {"resource": "heat", "stat_consumption": "sensor.floor_heating"}
    await manager.async_update(
        {
            "sources": [
                {**GAS_SOURCE, "stat_rate": "sensor.gas_flow"},
                {**GAS_SOURCE, "resource": "heat", "stat_energy_from": "sensor.boiler"},
            ],
            "devices": [
                heat_device,
                {
                    "resource": "gas",
                    "stat_consumption": "sensor.boiler",
                    "stat_rate": "sensor.boiler_flow",
                },
                {
                    "resource": "gas",
                    "stat_consumption": "sensor.radiator",
                    "stat_rate": "sensor.radiator_power",
                },
                {"resource": "gas", "stat_consumption": "sensor.stove"},
                {
                    "resource": "gas",
                    "stat_consumption": "sensor.floor",
                    "stat_rate": "sensor.new_power",
                },
            ],
            "fixed_costs": [GAS_FIXED_COST, GRID_FIXED_COST],
        }
    )

    result = await _async_fix(hass, hass_client, "migrate")

    assert result["type"] == "create_entry"
    assert manager.data == {
        "sources": [
            {**GAS_SOURCE, "resource": "heat"},
            {**GAS_SOURCE, "resource": "heat", "stat_energy_from": "sensor.boiler"},
        ],
        "devices": [
            heat_device,
            {"resource": "heat", "stat_consumption": "sensor.boiler"},
            {
                "resource": "heat",
                "stat_consumption": "sensor.radiator",
                "stat_rate": "sensor.radiator_power",
            },
            {"resource": "gas", "stat_consumption": "sensor.stove"},
            # A rate sensor of unknown unit is kept
            {
                "resource": "heat",
                "stat_consumption": "sensor.floor",
                "stat_rate": "sensor.new_power",
            },
        ],
        "fixed_costs": [{**GAS_FIXED_COST, "resource": "heat"}, GRID_FIXED_COST],
    }
    assert not issue_registry.issues


@pytest.mark.parametrize(
    ("unit", "price", "heat_price"),
    [("kWh", 0.1, 0.1), ("MWh", 80, 0.08), ("GJ", 36, 0.1296)],
)
async def test_migrate_converts_price_to_kwh(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    manager: EnergyManager,
    mock_get_metadata: dict[str, Any],
    unit: str,
    price: float,
    heat_price: float,
) -> None:
    """Test a gas price per unit of the meter becomes a heat price per kWh."""
    mock_get_metadata["sensor.district_heating"] = (1, {"unit_of_measurement": unit})
    await manager.async_update(
        {"sources": [{**GAS_SOURCE, "number_energy_price": price}]}
    )

    await _async_fix(hass, hass_client, "migrate")

    assert manager.data is not None
    assert manager.data["sources"][0]["number_energy_price"] == pytest.approx(
        heat_price
    )


async def test_migrate_preferences_changed_during_lookup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    manager: EnergyManager,
) -> None:
    """Test the units are looked up again for preferences saved meanwhile."""
    await manager.async_update({"sources": [GAS_SOURCE]})
    radiator = {"resource": "gas", "stat_consumption": "sensor.radiator"}
    lookup_started = threading.Event()
    resume = threading.Event()
    get_metadata = recorder.statistics.get_metadata

    def pause_first_lookup(
        hass: HomeAssistant, *, statistic_ids: set[str]
    ) -> dict[str, Any]:
        if not lookup_started.is_set():
            lookup_started.set()
            resume.wait(5)
        return get_metadata(hass, statistic_ids=statistic_ids)

    client = await hass_client()
    ws_client = await hass_ws_client(hass)
    result = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    with patch(
        "homeassistant.components.recorder.statistics.get_metadata",
        side_effect=pause_first_lookup,
    ):
        migrate = asyncio.create_task(
            process_repair_fix_flow(
                client, result["flow_id"], {"next_step_id": "migrate"}
            )
        )
        await hass.async_add_executor_job(lookup_started.wait, 5)
        await ws_client.send_json(
            {"id": 1, "type": "energy/save_prefs", "devices": [radiator]}
        )
        async with asyncio.timeout(5):
            while manager.data and not manager.data["devices"]:
                await asyncio.sleep(0)
        resume.set()
        await migrate
        assert (await ws_client.receive_json())["success"]

    assert manager.data is not None
    assert manager.data["devices"] == [{**radiator, "resource": "heat"}]


async def test_migrate_with_other_gas_source(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    manager: EnergyManager,
) -> None:
    """Test gas devices and fixed costs stay while another gas source is left."""
    gas_devices = [{"resource": "gas", "stat_consumption": "sensor.radiator"}]
    await manager.async_update(
        {
            "sources": [
                GAS_M3_SOURCE,
                {**GAS_SOURCE, "stat_rate": "sensor.heat_power"},
            ],
            "devices": gas_devices,
            "fixed_costs": [GAS_FIXED_COST],
        }
    )

    await _async_fix(hass, hass_client, "migrate")

    assert manager.data is not None
    assert manager.data["sources"] == [
        GAS_M3_SOURCE,
        {**GAS_SOURCE, "resource": "heat", "stat_rate": "sensor.heat_power"},
    ]
    assert manager.data["devices"] == gas_devices
    assert manager.data["fixed_costs"] == [GAS_FIXED_COST]


async def test_migrate_source_already_removed(
    hass_client: ClientSessionGenerator,
    manager: EnergyManager,
) -> None:
    """Test the flow aborts when the gas source is gone."""
    await manager.async_update({"sources": [GAS_SOURCE]})
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    await manager.async_update({"sources": [GAS_M3_SOURCE]})

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": "migrate"}
    )

    assert result["type"] == "abort"
    assert result["reason"] == "source_not_found"
    assert manager.data is not None
    assert manager.data["sources"] == [GAS_M3_SOURCE]


async def test_ignore_issue_already_removed(
    hass_client: ClientSessionGenerator,
    manager: EnergyManager,
) -> None:
    """Test ignoring aborts when the issue is gone."""
    await manager.async_update({"sources": [GAS_SOURCE]})
    client = await hass_client()
    result = await start_repair_fix_flow(client, DOMAIN, ISSUE_ID)
    await manager.async_update({"sources": [GAS_M3_SOURCE]})

    result = await process_repair_fix_flow(
        client, result["flow_id"], {"next_step_id": "ignore"}
    )

    assert result["type"] == "abort"
    assert result["reason"] == "source_not_found"


async def test_migrate_price_with_entity_unit(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    manager: EnergyManager,
) -> None:
    """Test the price is converted from the unit of the entity, the one it prices."""
    hass.states.async_set(
        "sensor.district_heating", "1", {"unit_of_measurement": "MWh"}
    )
    await manager.async_update({"sources": [{**GAS_SOURCE, "number_energy_price": 80}]})

    await _async_fix(hass, hass_client, "migrate")

    assert manager.data is not None
    assert manager.data["sources"][0]["number_energy_price"] == pytest.approx(0.08)


async def test_migrate_legacy_source(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    manager: EnergyManager,
) -> None:
    """Test an old stored gas source moves to a heat source that saves."""
    await manager.async_update(
        {
            "sources": [
                {
                    "resource": "gas",
                    "type": "meter",
                    "stat_energy_from": "sensor.district_heating",
                    "entity_energy_from": "sensor.district_heating",
                    "name": "District heating",
                }
            ]
        }
    )

    await _async_fix(hass, hass_client, "migrate")

    assert manager.data is not None
    assert manager.data["sources"] == [
        {
            "resource": "heat",
            "type": "meter",
            "stat_energy_from": "sensor.district_heating",
            "name": "District heating",
        }
    ]
    ENERGY_SOURCE_SCHEMA(manager.data["sources"])


async def test_migrate_keeps_cost_sensor(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
    manager: EnergyManager,
) -> None:
    """Test the heat cost sensor takes over the gas cost sensor."""
    meter = entity_registry.async_get_or_create(
        "sensor", "test", "district_heating", suggested_object_id="district_heating"
    )
    hass.states.async_set(
        meter.entity_id,
        "100",
        {
            "device_class": "energy",
            "unit_of_measurement": "kWh",
            "state_class": "total_increasing",
        },
    )
    await manager.async_update({"sources": [GAS_SOURCE]})
    await hass.async_block_till_done()
    cost_entity_id = "sensor.district_heating_cost"
    assert entity_registry.async_get(cost_entity_id).unique_id == (
        f"{meter.id}_gas_cost"
    )

    await _async_fix(hass, hass_client, "migrate")

    assert entity_registry.async_get(cost_entity_id).unique_id == (
        f"{meter.id}_heat_cost"
    )
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id({"type": "energy/info"})
    msg = await ws_client.receive_json()
    assert msg["result"]["cost_sensors"] == {meter.entity_id: cost_entity_id}
    assert hass.states.get(f"{cost_entity_id}_2") is None
    assert hass.states.get(cost_entity_id).state == "0.0"

    hass.states.async_set(
        meter.entity_id, "110", hass.states.get(meter.entity_id).attributes
    )
    await hass.async_block_till_done()

    assert hass.states.get(cost_entity_id).state == "1.0"
