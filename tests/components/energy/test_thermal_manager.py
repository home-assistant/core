"""Test thermal attachments through the Energy manager."""

import asyncio
from collections.abc import Coroutine, Iterator
import threading
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import flush_store

from homeassistant.components.energy import data
from homeassistant.components.energy.helpers import generate_power_sensor_unique_id
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
    EntityStateAttribute,
)
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.file import WriteError
from homeassistant.util.json import json_loads

OUTPUT = "sensor.delivered_heat"
REMOVED_OUTPUT = "sensor.removed_heat"
INPUT = "external:heating_electricity"
OTHER_INPUT = "external:other_electricity"
ENTITY_INPUT = "sensor.heating_electricity"
ENTITY_THERMAL_INPUT: data.ThermalInput = {
    "type": "electricity",
    "stat_consumption": ENTITY_INPUT,
}
ENERGY_ATTRIBUTES = {EntityStateAttribute.UNIT_OF_MEASUREMENT: "kWh"}
THERMAL_INPUT: data.ThermalInput = {"type": "electricity", "stat_consumption": INPUT}
HEAT_SOURCE = {"type": "heat", "stat_energy_from": OUTPUT}


@pytest.fixture
def thermal_metadata() -> Iterator[None]:
    """Provide cumulative electrical energy metadata without starting Recorder."""
    with patch(
        "homeassistant.components.recorder.statistics.async_list_statistic_ids",
        return_value=[
            {
                "statistic_id": stat,
                "statistics_unit_of_measurement": "kWh",
                "has_sum": True,
            }
            for stat in (INPUT, ENTITY_INPUT)
        ],
    ):
        yield


@pytest.mark.usefixtures("thermal_metadata")
@pytest.mark.parametrize(
    "thermal_input", [THERMAL_INPUT, None], ids=["linked", "revision-only"]
)
async def test_native_storage_payload(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    thermal_input: data.ThermalInput | None,
) -> None:
    """Keep the saved preferences safe to round-trip through older Core."""
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    prefs = {
        **manager.default_preferences(),
        "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
        "device_consumption": [{"stat_consumption": INPUT}],
    }
    await manager.async_update(prefs)
    current = await manager.async_mutate_thermal_system(OUTPUT, None, THERMAL_INPUT)
    updated = await manager.async_mutate_thermal_system(
        OUTPUT, current["revision"], thermal_input
    )

    await flush_store(manager._store)
    assert hass_storage[data.STORAGE_KEY]["data"] == prefs

    reloaded = data.EnergyManager(hass)
    await reloaded.async_initialize()
    assert reloaded.data == prefs
    assert await reloaded.async_get_thermal_systems() == {OUTPUT: updated}


@pytest.mark.usefixtures("thermal_metadata")
@pytest.mark.parametrize(
    "attachment",
    [
        pytest.param({}, id="revision-only"),
        pytest.param(
            {
                "heating": {
                    "input": THERMAL_INPUT,
                    "effective_from": "2026-01-01T00:00:00+00:00",
                }
            },
            id="linked",
        ),
    ],
)
async def test_prune_orphan_on_load(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    attachment: dict[str, data.ThermalHeating],
) -> None:
    """Persist an orphan as a revision-only entry before the output returns."""
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "key": data.STORAGE_KEY,
        "data": {
            **data.EnergyManager.default_preferences(),
            "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
            "device_consumption": [{"stat_consumption": INPUT}],
        },
    }
    hass_storage[data.THERMAL_STORAGE_KEY] = {
        "version": data.THERMAL_STORAGE_VERSION,
        "minor_version": 1,
        "key": data.THERMAL_STORAGE_KEY,
        "data": {
            REMOVED_OUTPUT: {
                "revision": "stale",
                **attachment,
            },
            OUTPUT: {"revision": "retained"},
        },
    }
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    assert await manager.async_get_thermal_systems() == {
        OUTPUT: {"revision": "retained"}
    }
    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    revision = systems[REMOVED_OUTPUT]["revision"]
    assert revision != "stale"
    assert systems[REMOVED_OUTPUT] == {"revision": revision, "retired": True}

    reloaded = data.EnergyManager(hass)
    with patch.object(reloaded._thermal_store, "async_save") as save:
        await reloaded.async_initialize()
    save.assert_not_awaited()
    await reloaded.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                [HEAT_SOURCE, {**HEAT_SOURCE, "stat_energy_from": REMOVED_OUTPUT}]
            )
        }
    )
    assert await reloaded.async_get_thermal_systems() == {
        OUTPUT: {"revision": "retained"},
        REMOVED_OUTPUT: {"revision": revision},
    }
    with pytest.raises(data.ThermalSystemError) as err:
        await reloaded.async_mutate_thermal_system(REMOVED_OUTPUT, "stale", None)
    assert err.value.code == "conflict"
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"][REMOVED_OUTPUT] == {
        "revision": revision
    }
    linked = await reloaded.async_mutate_thermal_system(
        OUTPUT, "retained", THERMAL_INPUT
    )
    assert linked["heating"]["status"] == "available"


@pytest.mark.usefixtures("thermal_metadata")
@pytest.mark.parametrize(
    "sources",
    [
        pytest.param([], id="delete"),
        pytest.param(
            [{**HEAT_SOURCE, "stat_energy_from": REMOVED_OUTPUT}], id="retarget"
        ),
    ],
)
async def test_commit_prune_before_native_output_update(
    hass: HomeAssistant, hass_storage: dict[str, Any], sources: list[dict[str, str]]
) -> None:
    """Restart safely even if only the thermal Store was written."""
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    native_sources = data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE])
    await manager.async_update(
        {
            "energy_sources": native_sources,
            "device_consumption": [{"stat_consumption": INPUT}],
        }
    )
    await flush_store(manager._store)
    linked = await manager.async_mutate_thermal_system(OUTPUT, None, THERMAL_INPUT)
    await manager.async_update({"energy_sources": data.ENERGY_SOURCE_SCHEMA(sources)})

    assert hass_storage[data.STORAGE_KEY]["data"]["energy_sources"] == native_sources
    revision_only = hass_storage[data.THERMAL_STORAGE_KEY]["data"][OUTPUT]
    assert revision_only == {"revision": revision_only["revision"], "retired": True}
    assert revision_only["revision"] != linked["revision"]

    reloaded = data.EnergyManager(hass)
    await reloaded.async_initialize()
    assert await reloaded.async_get_thermal_systems() == {
        OUTPUT: {"revision": revision_only["revision"]}
    }
    with pytest.raises(data.ThermalSystemError) as err:
        await reloaded.async_mutate_thermal_system(OUTPUT, linked["revision"], None)
    assert err.value.code == "conflict"


@pytest.mark.usefixtures("thermal_metadata")
async def test_concurrent_mutations_use_persisted_revision(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Let only one writer use the current revision."""
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    await manager.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
            "device_consumption": [{"stat_consumption": INPUT}],
        }
    )
    linked = await manager.async_mutate_thermal_system(OUTPUT, None, THERMAL_INPUT)

    succeeded, rejected = await asyncio.gather(
        manager.async_mutate_thermal_system(OUTPUT, linked["revision"], None),
        manager.async_mutate_thermal_system(OUTPUT, linked["revision"], None),
        return_exceptions=True,
    )
    assert isinstance(rejected, data.ThermalSystemError)
    assert rejected.code == "conflict"
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == {OUTPUT: succeeded}
    assert await manager.async_get_thermal_systems() == {OUTPUT: succeeded}


@pytest.mark.usefixtures("thermal_metadata")
@pytest.mark.parametrize(
    "source",
    [
        pytest.param({"type": "solar", "stat_energy_from": INPUT}, id="solar-from"),
        pytest.param({"type": "water", "stat_energy_from": INPUT}, id="water-from"),
        pytest.param(
            {
                "type": "battery",
                "stat_energy_from": INPUT,
                "stat_energy_to": OTHER_INPUT,
            },
            id="battery-from",
        ),
        pytest.param(
            {
                "type": "battery",
                "stat_energy_from": OTHER_INPUT,
                "stat_energy_to": INPUT,
            },
            id="battery-to",
        ),
        pytest.param(
            {
                "type": "battery",
                "stat_energy_from_solar": OTHER_INPUT,
                "stat_energy_to_home": INPUT,
            },
            id="battery-direction",
        ),
        pytest.param({"type": "home", "stat_energy_to": INPUT}, id="home-to"),
        pytest.param(
            {"type": "grid", "stat_energy_from": OTHER_INPUT, "stat_energy_to": INPUT},
            id="grid-to",
        ),
    ],
)
async def test_reject_reused_source_meter(
    hass: HomeAssistant, source: dict[str, str]
) -> None:
    """Reject a source meter also listed as an electrical device."""
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    await manager.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE, source]),
            "device_consumption": [{"stat_consumption": INPUT}],
        }
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(OUTPUT, None, THERMAL_INPUT)
    assert err.value.code == "ambiguous"


@pytest.mark.usefixtures("thermal_metadata")
async def test_import_only_grid_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Read and mutate a link alongside a migrated import-only grid."""
    grid = {"type": "grid", "stat_energy_from": "external:grid_import"}
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": 6,
        "key": data.STORAGE_KEY,
        "data": {
            **data.EnergyManager.default_preferences(),
            "energy_sources": [*data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]), grid],
            "device_consumption": [{"stat_consumption": INPUT}],
        },
    }
    heating: data.ThermalHeating = {
        "input": THERMAL_INPUT,
        "effective_from": "2026-01-01T00:00:00+00:00",
    }
    hass_storage[data.THERMAL_STORAGE_KEY] = {
        "version": data.THERMAL_STORAGE_VERSION,
        "minor_version": 1,
        "key": data.THERMAL_STORAGE_KEY,
        "data": {OUTPUT: {"revision": "stored", "heating": heating}},
    }
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    assert manager.data is not None
    assert manager.data["energy_sources"][1] == grid
    assert await manager.async_get_thermal_systems() == {
        OUTPUT: {"revision": "stored", "heating": {**heating, "status": "available"}}
    }

    updated = await manager.async_mutate_thermal_system(OUTPUT, "stored", THERMAL_INPUT)
    assert updated["revision"] != "stored"
    assert updated["heating"] == {**heating, "status": "available"}
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == {
        OUTPUT: {"revision": updated["revision"], "heating": heating}
    }


@pytest.fixture
async def entity_input_manager(
    hass: HomeAssistant,
    thermal_metadata: None,
    mock_is_entity_recorded: dict[str, bool],
) -> data.EnergyManager:
    """Configure a real entity with cumulative statistics as a candidate input."""
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    await manager.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
            "device_consumption": [{"stat_consumption": ENTITY_INPUT}],
        }
    )
    return manager


@pytest.mark.parametrize(
    "state",
    ["error", "nan", "+inf", "-inf"],
)
async def test_invalid_live_state_value(
    hass: HomeAssistant,
    entity_input_manager: data.EnergyManager,
    state: str,
) -> None:
    """Reject invalid readings and retain an existing association."""
    manager = entity_input_manager
    attributes = {
        **ENERGY_ATTRIBUTES,
        SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
    }
    hass.states.async_set(ENTITY_INPUT, "0", attributes)
    linked = await manager.async_mutate_thermal_system(
        OUTPUT, None, ENTITY_THERMAL_INPUT
    )
    assert linked["heating"]["status"] == "available"

    hass.states.async_set(ENTITY_INPUT, state, attributes)
    expected = {**linked, "heating": {**linked["heating"], "status": "invalid"}}
    assert await manager.async_get_thermal_systems() == {OUTPUT: expected}

    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, linked["revision"], ENTITY_THERMAL_INPUT
        )
    assert err.value.code == "invalid"
    assert await manager.async_get_thermal_systems() == {OUTPUT: expected}


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param({}, id="missing"),
        pytest.param(
            {SensorEntityCapabilityAttribute.STATE_CLASS: "invalid"}, id="invalid"
        ),
        pytest.param(
            {SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT},
            id="measurement-without-last-reset",
        ),
    ],
)
async def test_invalid_live_state_class(
    hass: HomeAssistant,
    entity_input_manager: data.EnergyManager,
    attributes: dict[str, str],
) -> None:
    """Keep the saved link and revision when live sensor validation fails."""
    manager = entity_input_manager
    hass.states.async_set(
        ENTITY_INPUT,
        "12",
        {
            **ENERGY_ATTRIBUTES,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
        },
    )
    linked = await manager.async_mutate_thermal_system(
        OUTPUT, None, ENTITY_THERMAL_INPUT
    )
    hass.states.async_set(ENTITY_INPUT, "12", {**ENERGY_ATTRIBUTES, **attributes})
    expected = {**linked, "heating": {**linked["heating"], "status": "invalid"}}
    assert await manager.async_get_thermal_systems() == {OUTPUT: expected}

    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, linked["revision"], ENTITY_THERMAL_INPUT
        )
    assert err.value.code == "invalid"
    assert await manager.async_get_thermal_systems() == {OUTPUT: expected}


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(
            {SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL},
            id="total",
        ),
        pytest.param(
            {
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING
            },
            id="total-increasing",
        ),
        pytest.param(
            {
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
                SensorEntityStateAttribute.LAST_RESET: "2026-01-01T00:00:00+00:00",
            },
            id="legacy-measurement",
        ),
    ],
)
async def test_valid_live_state_class(
    hass: HomeAssistant,
    entity_input_manager: data.EnergyManager,
    attributes: dict[str, str],
) -> None:
    """Accept the same cumulative state classes as native Energy validation."""
    hass.states.async_set(ENTITY_INPUT, "12", {**ENERGY_ATTRIBUTES, **attributes})
    linked = await entity_input_manager.async_mutate_thermal_system(
        OUTPUT, None, ENTITY_THERMAL_INPUT
    )
    assert linked["heating"]["status"] == "available"
    assert await entity_input_manager.async_get_thermal_systems() == {OUTPUT: linked}


@pytest.fixture
async def linked_manager(
    hass: HomeAssistant, thermal_metadata: None
) -> data.EnergyManager:
    """Set up a linked output alongside an unrelated grid power transform."""
    manager = data.EnergyManager(hass)
    await manager.async_initialize()
    await manager.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                [
                    HEAT_SOURCE,
                    {
                        "type": "grid",
                        "stat_energy_from": "sensor.grid",
                        "power_config": {"stat_rate_inverted": "sensor.grid_power"},
                    },
                ]
            ),
            "device_consumption": [{"stat_consumption": INPUT}],
        }
    )
    await flush_store(manager._store)
    await manager.async_mutate_thermal_system(OUTPUT, None, THERMAL_INPUT)
    return manager


async def _cancel_blocked_thermal_write(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    manager: data.EnergyManager,
    operation: Coroutine[Any, Any, data.ThermalSystemStatus | None],
    *,
    write_error: WriteError | None = None,
) -> tuple[asyncio.Task[data.ThermalSystemStatus], asyncio.CancelledError]:
    """Cancel twice while the tracked executor write holds the update lock."""
    original = await manager.async_get_thermal_systems()
    revision = original[OUTPUT]["revision"]
    writing = asyncio.Event()
    release = threading.Event()
    finished = asyncio.Event()
    real_write = manager._thermal_store._io.async_write
    write_future: asyncio.Future[None] | None = None

    def write(json_data: str | bytes) -> None:
        hass.loop.call_soon_threadsafe(writing.set)
        release.wait()
        try:
            if write_error is not None:
                raise write_error
            hass_storage[data.THERMAL_STORAGE_KEY] = json_loads(json_data)
        finally:
            hass.loop.call_soon_threadsafe(finished.set)

    async def write_in_executor(mode: str, json_data: str | bytes) -> None:
        nonlocal write_future
        if writing.is_set():
            await real_write(mode, json_data)
        else:
            write_future = hass.async_add_executor_job(write, json_data)
            await write_future

    with patch.object(
        manager._thermal_store._io, "async_write", side_effect=write_in_executor
    ):
        update = hass.async_create_task(operation)
        try:
            await writing.wait()
            write_tracked = write_future in hass._tasks
            assert manager.data is not None
            assert manager.data["energy_sources"]
            assert await manager.async_get_thermal_systems() == original
            waiting = hass.async_create_task(
                manager.async_mutate_thermal_system(OUTPUT, revision, None)
            )
            assert not waiting.done()
            update.cancel("cancel thermal update")
            await asyncio.sleep(0)
            cancelled_again = update.cancel("cancel thermal update again")
            await asyncio.sleep(0)
            blocked = not waiting.done()
        finally:
            release.set()
            await finished.wait()
            with pytest.raises(
                asyncio.CancelledError, match="^cancel thermal update$"
            ) as cancelled:
                await update

    assert write_tracked, "Thermal storage executor job must be foreground tracked"
    assert cancelled_again
    assert blocked
    return waiting, cancelled.value


async def test_cancel_during_thermal_mutation(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Publish the completed unlink before checking the waiting mutation."""
    manager = linked_manager
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    preferences = manager.data
    waiting, _ = await _cancel_blocked_thermal_write(
        hass,
        hass_storage,
        manager,
        manager.async_mutate_thermal_system(OUTPUT, revision, None),
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await waiting
    assert err.value.code == "conflict"

    current = (await manager.async_get_thermal_systems())[OUTPUT]
    assert current.keys() == {"revision"}
    assert current["revision"] != revision
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == {OUTPUT: current}
    await flush_store(manager._store)
    assert manager.data == hass_storage[data.STORAGE_KEY]["data"] == preferences


async def test_cancel_during_native_removal(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Commit the native removal after the executor retires the output."""
    manager = linked_manager
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    waiting, _ = await _cancel_blocked_thermal_write(
        hass, hass_storage, manager, manager.async_update({"energy_sources": []})
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await waiting
    assert err.value.code == "not_found"

    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    retired_revision = systems[OUTPUT]["revision"]
    assert retired_revision != revision
    assert systems == {OUTPUT: {"revision": retired_revision, "retired": True}}
    assert manager._thermal_systems == systems
    assert await manager.async_get_thermal_systems() == {}
    await flush_store(manager._store)
    assert manager.data is not None
    assert manager.data["energy_sources"] == []
    assert hass_storage[data.STORAGE_KEY]["data"] == manager.data


async def test_cancel_during_failed_native_removal(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Keep the original output and let the waiting mutation use its revision."""
    manager = linked_manager
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    preferences = manager.data
    failure = WriteError("Write failed")
    waiting, cancelled = await _cancel_blocked_thermal_write(
        hass,
        hass_storage,
        manager,
        manager.async_update({"energy_sources": []}),
        write_error=failure,
    )
    assert cancelled.__context__ is failure
    current = await waiting
    assert current.keys() == {"revision"}
    assert current["revision"] != revision
    assert await manager.async_get_thermal_systems() == {OUTPUT: current}
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == {OUTPUT: current}
    await flush_store(manager._store)
    assert manager.data == hass_storage[data.STORAGE_KEY]["data"] == preferences


async def test_registry_rename_during_prune(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Keep the renamed rate when a native update removes a Heat output."""
    manager = linked_manager
    assert manager.data is not None
    _, grid = manager.data["energy_sources"]
    assert grid["type"] == "grid"
    unique_id = generate_power_sensor_unique_id("grid", grid["power_config"])
    entry = entity_registry.async_get_or_create("sensor", "energy", unique_id)
    await hass.async_block_till_done()
    registered_grid = manager.data["energy_sources"][1]
    assert registered_grid["type"] == "grid"
    assert registered_grid["stat_rate"] == entry.entity_id

    real_save = manager._thermal_store.async_save
    pruning = asyncio.Event()
    release = asyncio.Event()

    async def pause_save(systems: dict[str, data.ThermalSystem]) -> None:
        pruning.set()
        await release.wait()
        await real_save(systems)

    renamed = "sensor.renamed_grid_power"
    with patch.object(manager._thermal_store, "async_save", side_effect=pause_save):
        update = hass.async_create_background_task(
            manager.async_update({"energy_sources": [grid]}), "remove heat output"
        )
        try:
            await pruning.wait()
            entity_registry.async_update_entity(entry.entity_id, new_entity_id=renamed)
            await asyncio.sleep(0)
        finally:
            release.set()
            await update
    await hass.async_block_till_done()

    assert manager.data["energy_sources"] == [{**grid, "stat_rate": renamed}]
    await flush_store(manager._store)
    assert hass_storage[data.STORAGE_KEY]["data"] == manager.data


async def test_startup_without_native_preferences(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Preserve attachments when native preferences fail to load."""
    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    del hass_storage[data.STORAGE_KEY]
    reloaded = data.EnergyManager(hass)
    await reloaded.async_initialize()

    assert reloaded.data is None
    assert await reloaded.async_get_thermal_systems() == {}
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == systems

    await reloaded.async_update({"device_consumption": [{"stat_consumption": INPUT}]})
    persisted = hass_storage[data.THERMAL_STORAGE_KEY]["data"][OUTPUT]
    await flush_store(reloaded._store)
    await reloaded.async_update(
        {"energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE])}
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await reloaded.async_mutate_thermal_system(
            OUTPUT, systems[OUTPUT]["revision"], THERMAL_INPUT
        )
    assert err.value.code == "conflict"
    assert persisted == {"revision": persisted["revision"], "retired": True}


@pytest.mark.parametrize(
    "output", [OUTPUT, REMOVED_OUTPUT], ids=["unlinked", "never-linked"]
)
async def test_unattached_output_removal_invalidates_revision(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
    output: str,
) -> None:
    """Reject stale edits after removal, restart, and re-addition."""
    manager = linked_manager
    sources = data.ENERGY_SOURCE_SCHEMA(
        [HEAT_SOURCE, {**HEAT_SOURCE, "stat_energy_from": REMOVED_OUTPUT}]
    )
    await manager.async_update({"energy_sources": sources})
    linked = (await manager.async_get_thermal_systems())[OUTPUT]
    unlinked = await manager.async_mutate_thermal_system(
        OUTPUT, linked["revision"], None
    )
    stale_revision = {OUTPUT: unlinked["revision"], REMOVED_OUTPUT: None}[output]
    await manager.async_update({"energy_sources": []})
    persisted = hass_storage[data.THERMAL_STORAGE_KEY]["data"].get(output)
    await flush_store(manager._store)

    restarted = data.EnergyManager(hass)
    await restarted.async_initialize()
    await restarted.async_update({"energy_sources": sources})
    with pytest.raises(data.ThermalSystemError) as err:
        await restarted.async_mutate_thermal_system(
            output, stale_revision, THERMAL_INPUT
        )
    assert err.value.code == "conflict"
    assert persisted is not None
    assert persisted == {"revision": persisted["revision"], "retired": True}
    assert persisted["revision"] != stale_revision
    current = {"revision": persisted["revision"]}
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"][output] == current
    assert (await restarted.async_get_thermal_systems())[output] == current


@pytest.mark.parametrize("error", [OSError, WriteError])
async def test_startup_prune_write_failure(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
    error: type[Exception],
) -> None:
    """Keep native Energy usable and invalidate the orphan in memory."""
    native = hass_storage[data.STORAGE_KEY]["data"]
    heat, grid = native["energy_sources"]
    native["energy_sources"] = [grid]
    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    reloaded = data.EnergyManager(hass)
    with patch.object(reloaded._thermal_store, "async_save", side_effect=error):
        await reloaded.async_initialize()

    assert reloaded.data == native
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == systems
    await reloaded.async_update({"energy_sources": [heat, grid]})
    persisted = hass_storage[data.THERMAL_STORAGE_KEY]["data"][OUTPUT]
    assert persisted == {"revision": persisted["revision"]}
    assert persisted["revision"] != systems[OUTPUT]["revision"]
    with pytest.raises(data.ThermalSystemError) as err:
        await reloaded.async_mutate_thermal_system(
            OUTPUT, systems[OUTPUT]["revision"], None
        )
    assert err.value.code == "conflict"


async def test_lazy_thermal_save_during_shutdown(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Reject a native removal if Core stops before the thermal save starts."""
    manager = linked_manager
    native = manager.data
    original = await manager.async_get_thermal_systems()
    persisted = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    release = asyncio.Event()

    async def hold_shutdown(event: Event) -> None:
        assert hass.state is CoreState.stopping
        await release.wait()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, hold_shutdown)
    stop = asyncio.create_task(hass.async_stop(force=True))
    try:
        assert hass.state is not CoreState.stopping
        with pytest.raises(data.ThermalSystemError) as err:
            await manager.async_update({"energy_sources": []})
        assert err.value.code == "storage_unavailable"
        assert manager.data == native
        assert await manager.async_get_thermal_systems() == original
    finally:
        release.set()
        await stop

    assert hass_storage[data.STORAGE_KEY]["data"] == native
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == persisted


async def test_thermal_save_during_final_write(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
) -> None:
    """Do not start a thermal commit after native final writes have been scheduled."""
    native = linked_manager.data
    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold_final_write(event: Event) -> None:
        started.set()
        await release.wait()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_FINAL_WRITE, hold_final_write)
    stop = asyncio.create_task(hass.async_stop(force=True))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        assert hass.state is CoreState.final_write
        with pytest.raises(data.ThermalSystemError) as err:
            await linked_manager.async_update({"energy_sources": []})
        assert err.value.code == "storage_unavailable"
        assert linked_manager.data == native
    finally:
        release.set()
        await stop
    assert hass_storage[data.STORAGE_KEY]["data"] == native
    assert hass_storage[data.THERMAL_STORAGE_KEY]["data"] == systems


async def test_reject_aggregate_electricity_meter(
    linked_manager: data.EnergyManager,
) -> None:
    """Require a dedicated input even if it is listed as an electrical device."""
    manager = linked_manager
    linked = (await manager.async_get_thermal_systems())[OUTPUT]
    await manager.async_update(
        {
            "device_consumption": [
                {"stat_consumption": INPUT},
                {"stat_consumption": OTHER_INPUT, "included_in_stat": INPUT},
            ]
        }
    )

    assert (await manager.async_get_thermal_systems())[OUTPUT]["heating"]["status"] == (
        "ambiguous"
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, linked["revision"], THERMAL_INPUT
        )
    assert err.value.code == "ambiguous"
