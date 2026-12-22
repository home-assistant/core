"""Test thermal attachments through the Energy manager."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import shutil
import threading
from typing import Any, cast
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_test_home_assistant,
    flush_store,
)

from homeassistant.components.energy import data
from homeassistant.components.energy.helpers import generate_power_sensor_unique_id
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
    EntityStateAttribute,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError, write_utf8_file_atomic
from homeassistant.util.json import SerializationError, json_loads, load_json

OUTPUT = "sensor.delivered_heat"
REMOVED_OUTPUT = "sensor.removed_heat"
INPUT = "external:heating_electricity"
OTHER_INPUT = "external:other_electricity"
ENTITY_INPUT = "sensor.heating_electricity"
ENTITY_THERMAL_INPUT: data.ThermalInput = {
    "type": "electricity",
    "stat_consumption": ENTITY_INPUT,
}
ENERGY_ATTRIBUTES = {
    EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.ENERGY,
    EntityStateAttribute.UNIT_OF_MEASUREMENT: "kWh",
}
THERMAL_INPUT: data.ThermalInput = {"type": "electricity", "stat_consumption": INPUT}
HEAT_SOURCE = {"type": "heat", "stat_energy_from": OUTPUT}


@pytest.fixture
def thermal_metadata() -> Iterator[None]:
    """Provide cumulative electrical energy metadata without starting Recorder."""
    with (
        patch(
            "homeassistant.components.recorder.statistics.async_list_statistic_ids",
            return_value=[
                {
                    "statistic_id": stat,
                    "statistics_unit_of_measurement": "kWh",
                    "has_sum": True,
                }
                for stat in (INPUT, ENTITY_INPUT)
            ],
        ),
        patch(
            "homeassistant.components.recorder.is_entity_recorded", return_value=True
        ),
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
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    current = await manager.async_mutate_thermal_system(
        OUTPUT, initial["revision"], THERMAL_INPUT
    )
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
    with patch.object(
        Store, "_async_write_data", autospec=True, side_effect=Store._async_write_data
    ) as write:
        await reloaded.async_initialize()
    assert not any(
        call.args[0].key == data.THERMAL_STORAGE_KEY for call in write.call_args_list
    )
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


def _fail_at_replace(target: Path, *, after: bool) -> AbstractContextManager[Any]:
    """Inject a write failure on either side of the atomic replacement."""

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path != str(target) or after:
            write_utf8_file_atomic(path, *args, **kwargs)
        if path == str(target):
            raise WriteError("Injected write failure")

    return patch("homeassistant.helpers.storage.write_utf8_file_atomic", new=write)


@asynccontextmanager
async def _reload_heat_storage(tmp_path: Path) -> AsyncIterator[data.EnergyManager]:
    """Cold-start from the active files without flushing the original instance."""
    snapshot = tmp_path / "restart"
    shutil.copytree(tmp_path / ".storage", snapshot / ".storage")
    async with async_test_home_assistant(config_dir=str(snapshot)) as hass:
        try:
            manager = data.EnergyManager(hass)
            await manager.async_initialize()
            yield manager
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize("thermal_input", [THERMAL_INPUT, None], ids=["link", "unlink"])
async def test_failed_heat_removal_followed_by_thermal_edit(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
    thermal_input: data.ThermalInput | None,
) -> None:
    """An acknowledged link must survive reload when removal did not reach disk."""
    _, manager = disk_linked_manager
    native = tmp_path / ".storage" / data.STORAGE_KEY
    old = (await manager.async_get_thermal_systems())[OUTPUT]
    with _fail_at_replace(native, after=False), pytest.raises(WriteError):
        await manager.async_update(
            cast(data.EnergyPreferencesUpdate, {"energy_sources": []})
        )

    linked = await manager.async_mutate_thermal_system(
        OUTPUT, old["revision"], thermal_input
    )
    assert linked["revision"] != old["revision"]
    async with _reload_heat_storage(tmp_path) as restarted:
        assert await restarted.async_get_thermal_systems() == {OUTPUT: linked}


async def test_native_removal_after_replace_reports_partial_save(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """Publish the native removal if the file changed despite a write error."""
    hass, manager = disk_linked_manager
    native = tmp_path / ".storage" / data.STORAGE_KEY
    old = (await manager.async_get_thermal_systems())[OUTPUT]
    assert manager.data is not None
    sources = manager.data["energy_sources"]
    original = native.read_bytes()
    await manager.async_update(
        cast(
            data.EnergyPreferencesUpdate,
            {"device_consumption_water": [{"stat_consumption": OUTPUT}]},
        )
    )
    assert native.read_bytes() == original
    with (
        _fail_at_replace(native, after=True),
        pytest.raises(data.ThermalSystemError) as err,
    ):
        await manager.async_update(
            cast(data.EnergyPreferencesUpdate, {"energy_sources": []})
        )
    assert err.value.code == "partial_save"
    assert manager.data == load_json(str(native))["data"]
    assert await manager.async_get_thermal_systems() == {}
    # The previously queued snapshot must not restore the removed output.
    committed = native.read_bytes()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert native.read_bytes() == committed
    async with _reload_heat_storage(tmp_path) as restarted:
        assert await restarted.async_get_thermal_systems() == {}
    await manager.async_update(
        cast(data.EnergyPreferencesUpdate, {"energy_sources": sources})
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(OUTPUT, old["revision"], None)
    assert err.value.code == "conflict"


async def test_unlink_does_not_flush_unrelated_pending_preferences(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """An already durable Heat output can be unlinked without a native write."""
    _, manager = disk_linked_manager
    native = tmp_path / ".storage" / data.STORAGE_KEY
    original = native.read_bytes()
    old = (await manager.async_get_thermal_systems())[OUTPUT]
    await manager.async_update(
        cast(
            data.EnergyPreferencesUpdate,
            {"device_consumption_water": [{"stat_consumption": OUTPUT}]},
        )
    )
    with _fail_at_replace(native, after=False):
        updated = await manager.async_mutate_thermal_system(
            OUTPUT, old["revision"], None
        )

    assert native.read_bytes() == original
    async with _reload_heat_storage(tmp_path) as restarted:
        assert await restarted.async_get_thermal_systems() == {OUTPUT: updated}


async def test_native_first_thermal_failure_after_replace_retires_old_revision(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """A durable removal stays removed and retires the revision before re-add."""
    _, manager = disk_linked_manager
    thermal = tmp_path / ".storage" / data.THERMAL_STORAGE_KEY
    assert manager.data is not None
    sources = manager.data["energy_sources"]
    old = (await manager.async_get_thermal_systems())[OUTPUT]
    with (
        _fail_at_replace(thermal, after=True),
        pytest.raises(data.ThermalSystemError) as err,
    ):
        await manager.async_update(
            cast(data.EnergyPreferencesUpdate, {"energy_sources": []})
        )
    assert err.value.code == "partial_save"
    assert await manager.async_get_thermal_systems() == {}
    async with _reload_heat_storage(tmp_path) as restarted:
        assert await restarted.async_get_thermal_systems() == {}

    await manager.async_update(
        cast(data.EnergyPreferencesUpdate, {"energy_sources": sources})
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, old["revision"], THERMAL_INPUT
        )
    assert err.value.code == "conflict"


async def test_failed_thermal_write_before_replace_allows_retry(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """An unchanged file allows a retry with the old revision."""
    _, manager = disk_linked_manager
    thermal = tmp_path / ".storage" / data.THERMAL_STORAGE_KEY
    old = (await manager.async_get_thermal_systems())[OUTPUT]
    with _fail_at_replace(thermal, after=False), pytest.raises(WriteError):
        await manager.async_mutate_thermal_system(OUTPUT, old["revision"], None)

    assert await manager.async_get_thermal_systems() == {OUTPUT: old}
    updated = await manager.async_mutate_thermal_system(OUTPUT, old["revision"], None)
    async with _reload_heat_storage(tmp_path) as restarted:
        assert await restarted.async_get_thermal_systems() == {OUTPUT: updated}


async def test_failed_thermal_write_after_replace_blocks_stale_mutations(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """A possibly committed write is not treated as an unchanged attachment."""
    _, manager = disk_linked_manager
    thermal = tmp_path / ".storage" / data.THERMAL_STORAGE_KEY
    old = (await manager.async_get_thermal_systems())[OUTPUT]
    with (
        _fail_at_replace(thermal, after=True),
        pytest.raises(data.ThermalSystemError, match="Restart Home Assistant") as err,
    ):
        await manager.async_mutate_thermal_system(OUTPUT, old["revision"], None)
    assert err.value.code == "storage_unavailable"

    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, old["revision"], THERMAL_INPUT
        )
    assert err.value.code == "storage_unavailable"
    water = [{"stat_consumption": OUTPUT}]
    await manager.async_update(
        cast(data.EnergyPreferencesUpdate, {"device_consumption_water": water})
    )
    assert manager.data is not None
    assert manager.data["device_consumption_water"] == water

    async with _reload_heat_storage(tmp_path) as restarted:
        updated = (await restarted.async_get_thermal_systems())[OUTPUT]
        assert updated.keys() == {"revision"}
        assert updated["revision"] != old["revision"]
        with pytest.raises(data.ThermalSystemError) as err:
            await restarted.async_mutate_thermal_system(OUTPUT, old["revision"], None)
        assert err.value.code == "conflict"


@pytest.mark.parametrize("error", [WriteError, SerializationError, RuntimeError])
@pytest.mark.parametrize(
    "sources",
    [
        pytest.param([], id="delete"),
        pytest.param(
            [{**HEAT_SOURCE, "stat_energy_from": REMOVED_OUTPUT}], id="retarget"
        ),
    ],
)
async def test_native_output_update_reconciles_after_interruption(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
    sources: list[dict[str, str]],
    error: type[Exception],
) -> None:
    """Reload the disk snapshot between native and thermal writes."""
    hass, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    native_file = directory / data.STORAGE_KEY
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    linked = (await manager.async_get_thermal_systems())[OUTPUT]
    updated_sources = data.ENERGY_SOURCE_SCHEMA(sources)
    original_thermal = thermal_file.read_bytes()

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path == str(thermal_file):
            raise error("Interrupted")
        write_utf8_file_atomic(path, *args, **kwargs)

    with (
        patch(
            "homeassistant.helpers.storage.write_utf8_file_atomic", side_effect=write
        ),
        pytest.raises(data.ThermalSystemError) as err,
    ):
        await manager.async_update({"energy_sources": updated_sources})

    assert err.value.code == "partial_save"
    assert (
        json_loads(native_file.read_bytes())["data"]["energy_sources"]
        == updated_sources
    )
    assert thermal_file.read_bytes() == original_thermal
    reloaded = data.EnergyManager(hass)
    await reloaded.async_initialize()
    assert reloaded.data["energy_sources"] == updated_sources
    systems = await reloaded.async_get_thermal_systems()
    assert systems.keys() == {source["stat_energy_from"] for source in sources}
    for system in systems.values():
        assert system.keys() == {"revision"}
    retired = json_loads(thermal_file.read_bytes())["data"][OUTPUT]
    assert retired == {"revision": retired["revision"], "retired": True}
    assert retired["revision"] != linked["revision"]

    await reloaded.async_update(
        {"energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE])}
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await reloaded.async_mutate_thermal_system(OUTPUT, linked["revision"], None)
    assert err.value.code == "conflict"


async def test_partial_save_retries_retirement_before_readd(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """Expose the committed removal and keep its revision retired on retry."""
    _, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    original = thermal.read_bytes()
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    sources = manager.data["energy_sources"]

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path == str(thermal):
            raise WriteError("Retirement write failed")
        write_utf8_file_atomic(path, *args, **kwargs)

    with patch("homeassistant.helpers.storage.write_utf8_file_atomic", new=write):
        with pytest.raises(data.ThermalSystemError) as err:
            await manager.async_update({"energy_sources": []})
        assert err.value.code == "partial_save"
        assert manager.data["energy_sources"] == []
        assert load_json(str(native))["data"] == manager.data
        assert thermal.read_bytes() == original
        assert await manager.async_get_thermal_systems() == {}

        await manager.async_update(
            {"device_consumption_water": [{"stat_consumption": OUTPUT}]}
        )
        await flush_store(manager._store)
        assert load_json(str(native))["data"] == manager.data
        with pytest.raises(WriteError, match="Retirement write failed"):
            await manager.async_update({"energy_sources": sources})
        assert manager.data["energy_sources"] == []

    await manager.async_update({"energy_sources": []})
    assert load_json(str(thermal))["data"][OUTPUT]["retired"]
    await manager.async_update({"energy_sources": sources})
    current = (await manager.async_get_thermal_systems())[OUTPUT]
    assert current.keys() == {"revision"}
    assert current["revision"] != revision
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(OUTPUT, revision, None)
    assert err.value.code == "conflict"


@pytest.mark.parametrize("cancel_retry", [False, True], ids=["reply", "disconnect"])
async def test_partial_save_listeners_finish_before_retry_listeners(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
    cancel_retry: bool,
) -> None:
    """A retry can commit while partial-save listeners run, but notifies after them."""
    hass, manager = disk_linked_manager
    thermal = tmp_path / ".storage" / data.THERMAL_STORAGE_KEY
    thermal_fails = threading.Event()
    thermal_fails.set()
    retired = asyncio.Event()
    running = 0
    overlaps: list[int] = []
    gates: list[asyncio.Event] = []
    entered: asyncio.Queue[asyncio.Event] = asyncio.Queue()

    async def listener() -> None:
        nonlocal running
        overlaps.append(running)
        running += 1
        gate = asyncio.Event()
        gates.append(gate)
        entered.put_nowait(gate)
        try:
            await gate.wait()
        finally:
            running -= 1

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        if path == str(thermal) and thermal_fails.is_set():
            raise WriteError("Retirement write failed")
        write_utf8_file_atomic(path, *args, **kwargs)
        if path == str(thermal):
            hass.loop.call_soon_threadsafe(retired.set)

    manager.async_listen_updates(listener)
    retry: asyncio.Task[None] | None = None
    next_entry: asyncio.Task[asyncio.Event] | None = None
    with patch("homeassistant.helpers.storage.write_utf8_file_atomic", new=write):
        try:
            with pytest.raises(data.ThermalSystemError) as err:
                await manager.async_update({"energy_sources": []})
            assert err.value.code == "partial_save"
            first = await asyncio.wait_for(entered.get(), 5)

            thermal_fails.clear()
            retry = asyncio.create_task(manager.async_update({"energy_sources": []}))
            # The retry must not wait for listeners before writing its retirement.
            await asyncio.wait_for(retired.wait(), 5)
            next_entry = asyncio.create_task(entered.get())
            await asyncio.wait(
                (retry, next_entry), timeout=0.1, return_when=asyncio.FIRST_COMPLETED
            )
            assert overlaps == [0], "Retry listeners overlapped partial-save listeners"

            if cancel_retry:
                retry.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await retry
            first.set()
            second = await asyncio.wait_for(next_entry, 5)
            second.set()
            if not cancel_retry:
                await asyncio.wait_for(retry, 5)
        finally:
            for gate in gates:
                gate.set()
            pending = [task for task in (retry, next_entry) if task is not None]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    assert overlaps == [0, 0]
    stored = load_json(str(thermal))["data"][OUTPUT]
    assert stored == {"revision": stored["revision"], "retired": True}
    assert await manager.async_get_thermal_systems() == {}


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
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    linked = await manager.async_mutate_thermal_system(
        OUTPUT, initial["revision"], THERMAL_INPUT
    )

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
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, initial["revision"], THERMAL_INPUT
        )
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
    ["error", "nan", "+inf", "-inf", "-1"],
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
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    hass.states.async_set(ENTITY_INPUT, state, attributes)
    with pytest.raises(data.ThermalSystemError) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, initial["revision"], ENTITY_THERMAL_INPUT
        )
    assert err.value.code == "invalid"
    assert await manager.async_get_thermal_systems() == {OUTPUT: initial}

    hass.states.async_set(ENTITY_INPUT, "0", attributes)
    linked = await manager.async_mutate_thermal_system(
        OUTPUT, initial["revision"], ENTITY_THERMAL_INPUT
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
        pytest.param(
            {
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
                SensorEntityStateAttribute.LAST_RESET: "2026-01-01T00:00:00+00:00",
            },
            id="measurement-with-last-reset",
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
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    linked = await manager.async_mutate_thermal_system(
        OUTPUT, initial["revision"], ENTITY_THERMAL_INPUT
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
    ],
)
async def test_valid_live_state_class(
    hass: HomeAssistant,
    entity_input_manager: data.EnergyManager,
    attributes: dict[str, str],
) -> None:
    """Accept state classes that currently produce Recorder sums."""
    hass.states.async_set(ENTITY_INPUT, "12", {**ENERGY_ATTRIBUTES, **attributes})
    initial = (await entity_input_manager.async_get_thermal_systems())[OUTPUT]
    linked = await entity_input_manager.async_mutate_thermal_system(
        OUTPUT, initial["revision"], ENTITY_THERMAL_INPUT
    )
    assert linked["heating"]["status"] == "available"
    assert await entity_input_manager.async_get_thermal_systems() == {OUTPUT: linked}


@pytest.fixture
async def linked_manager(
    hass: HomeAssistant, thermal_metadata: None
) -> data.EnergyManager:
    """Set up a linked output alongside an unrelated grid power transform."""
    return await _async_linked_manager(hass)


async def _async_linked_manager(hass: HomeAssistant) -> data.EnergyManager:
    """Set up native preferences and attach the input."""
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
    initial = (await manager.async_get_thermal_systems())[OUTPUT]
    await flush_store(manager._store)
    await manager.async_mutate_thermal_system(
        OUTPUT, initial["revision"], THERMAL_INPUT
    )
    return manager


@pytest.fixture
async def disk_linked_manager(
    tmp_path: Path, thermal_metadata: None
) -> AsyncIterator[tuple[HomeAssistant, data.EnergyManager]]:
    """Use actual disk storage for executor cancellation tests."""
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            yield hass, await _async_linked_manager(hass)
        finally:
            await hass.async_stop(force=True)


@pytest.mark.parametrize(
    ("error", "target"),
    [
        pytest.param(
            SerializationError,
            "homeassistant.helpers.storage.json_helper.prepare_save_json",
            id="serialization",
        ),
        pytest.param(
            RuntimeError,
            "asyncio.base_events.BaseEventLoop.run_in_executor",
            id="executor",
        ),
    ],
)
async def test_failed_native_flush_retries_consumed_snapshot_at_shutdown(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
    error: type[Exception],
    target: str,
) -> None:
    """Retry accepted native preferences after both writes fail."""
    hass, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    native_file = directory / data.STORAGE_KEY
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    linked = (await manager.async_get_thermal_systems())[OUTPUT]
    unlinked = await manager.async_mutate_thermal_system(
        OUTPUT, linked["revision"], None
    )
    original_native = native_file.read_bytes()
    original_thermal = thermal_file.read_bytes()

    await manager.async_update(
        {
            "device_consumption": [
                {"stat_consumption": INPUT},
                {"stat_consumption": OTHER_INPUT},
            ]
        }
    )
    accepted = manager.data
    with patch(
        "homeassistant.helpers.storage.write_utf8_file_atomic",
        side_effect=WriteError("Timer write failed"),
    ) as write:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()
    assert write.call_count == 1
    assert write.call_args.args[0] == str(native_file)
    assert native_file.read_bytes() == original_native

    failure = error("Immediate flush failed")
    with patch(target, side_effect=failure), pytest.raises(error) as err:
        await manager.async_mutate_thermal_system(
            OUTPUT, unlinked["revision"], THERMAL_INPUT
        )
    assert err.value is failure
    assert thermal_file.read_bytes() == original_thermal
    assert manager.data is accepted
    assert await manager.async_get_thermal_systems() == {OUTPUT: unlinked}
    assert native_file.read_bytes() == original_native

    await hass.async_stop(force=True)

    assert thermal_file.read_bytes() == original_thermal
    assert load_json(str(native_file))["data"] == accepted


@pytest.mark.parametrize(
    ("outputs", "failed_store"),
    [
        pytest.param([], data.STORAGE_KEY, id="remove"),
        pytest.param([REMOVED_OUTPUT], data.STORAGE_KEY, id="retarget"),
        pytest.param([OUTPUT, REMOVED_OUTPUT], data.THERMAL_STORAGE_KEY, id="add"),
    ],
)
async def test_failed_heat_edit_retries_accepted_snapshot_at_shutdown(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
    outputs: list[str],
    failed_store: str,
) -> None:
    """Preserve the accepted device edit and link across a rejected Heat edit."""
    hass, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    native_file = directory / data.STORAGE_KEY
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    linked = await manager.async_get_thermal_systems()
    original_native = native_file.read_bytes()
    original_thermal = thermal_file.read_bytes()
    await manager.async_update(
        {
            "device_consumption": [
                {"stat_consumption": INPUT},
                {"stat_consumption": OTHER_INPUT},
            ]
        }
    )
    accepted = deepcopy(manager.data)

    with patch(
        "homeassistant.helpers.storage.write_utf8_file_atomic",
        side_effect=WriteError("Native write failed"),
    ) as write:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()
        assert write.call_count == 1
        with pytest.raises(WriteError, match="Native write failed"):
            await manager.async_update(
                {
                    "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                        [
                            {"type": "heat", "stat_energy_from": output}
                            for output in outputs
                        ]
                    )
                }
            )
        assert [call.args[0] for call in write.call_args_list] == [
            str(native_file),
            str(directory / failed_store),
        ]

    assert manager.data == accepted
    assert await manager.async_get_thermal_systems() == linked
    assert native_file.read_bytes() == original_native
    await hass.async_stop(force=True)
    assert thermal_file.read_bytes() == original_thermal
    assert load_json(native_file)["data"] == accepted


async def _cancel_blocked_thermal_write(
    hass: HomeAssistant,
    manager: data.EnergyManager,
    thermal_file: Path,
    operation: Coroutine[Any, Any, data.ThermalSystemStatus | None],
    *,
    write_error: WriteError | None = None,
    blocked_file: Path | None = None,
) -> tuple[asyncio.Task[data.ThermalSystemStatus], asyncio.CancelledError]:
    """Cancel twice while the thermal write is still in progress."""
    original = await manager.async_get_thermal_systems()
    original_bytes = thermal_file.read_bytes()
    revision = original[OUTPUT]["revision"]
    writing = asyncio.Event()
    release = threading.Event()
    blocked_write = False

    def write(path: str, *args: Any, **kwargs: Any) -> None:
        nonlocal blocked_write
        if path == str(blocked_file or thermal_file) and not blocked_write:
            blocked_write = True
            hass.loop.call_soon_threadsafe(writing.set)
            assert release.wait(5)
            if write_error is not None:
                raise write_error
        write_utf8_file_atomic(path, *args, **kwargs)

    with patch(
        "homeassistant.helpers.storage.write_utf8_file_atomic", side_effect=write
    ):
        update = asyncio.create_task(operation)
        try:
            await asyncio.wait_for(writing.wait(), 5)
            waiting = asyncio.create_task(
                manager.async_mutate_thermal_system(OUTPUT, revision, None)
            )
            update.cancel("cancel thermal update")
            await asyncio.sleep(0)
            assert update.cancel("cancel thermal update again")
            await asyncio.sleep(0)
            assert not waiting.done()
            assert await manager.async_get_thermal_systems() == original
            assert thermal_file.read_bytes() == original_bytes
        finally:
            release.set()
            with pytest.raises(
                asyncio.CancelledError, match="^cancel thermal update$"
            ) as cancelled:
                await update

    return waiting, cancelled.value


async def test_cancel_during_thermal_mutation(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """Publish the completed unlink before checking the waiting mutation."""
    hass, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    native_file = directory / data.STORAGE_KEY
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    preferences = manager.data
    waiting, _ = await _cancel_blocked_thermal_write(
        hass,
        manager,
        thermal_file,
        manager.async_mutate_thermal_system(OUTPUT, revision, None),
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await waiting
    assert err.value.code == "conflict"

    current = (await manager.async_get_thermal_systems())[OUTPUT]
    assert current.keys() == {"revision"}
    assert current["revision"] != revision
    assert load_json(str(thermal_file))["data"] == {OUTPUT: current}
    await flush_store(manager._store)
    assert manager.data == load_json(str(native_file))["data"] == preferences


async def test_cancel_during_native_removal(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """Commit the native removal after the executor retires the output."""
    hass, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    native_file = directory / data.STORAGE_KEY
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    waiting, _ = await _cancel_blocked_thermal_write(
        hass, manager, thermal_file, manager.async_update({"energy_sources": []})
    )
    with pytest.raises(data.ThermalSystemError) as err:
        await waiting
    assert err.value.code == "not_found"

    systems = load_json(str(thermal_file))["data"]
    retired_revision = systems[OUTPUT]["revision"]
    assert retired_revision != revision
    assert systems == {OUTPUT: {"revision": retired_revision, "retired": True}}
    assert await manager.async_get_thermal_systems() == {}
    await flush_store(manager._store)
    assert manager.data is not None
    assert manager.data["energy_sources"] == []
    assert load_json(str(native_file))["data"] == manager.data


async def test_cancel_during_failed_native_removal(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
) -> None:
    """Keep the original output and let the waiting mutation use its revision."""
    hass, manager = disk_linked_manager
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    native_file = directory / data.STORAGE_KEY
    revision = (await manager.async_get_thermal_systems())[OUTPUT]["revision"]
    preferences = manager.data
    failure = WriteError("Write failed")
    waiting, cancelled = await _cancel_blocked_thermal_write(
        hass,
        manager,
        thermal_file,
        manager.async_update({"energy_sources": []}),
        write_error=failure,
        blocked_file=native_file,
    )
    assert cancelled.__context__ is failure
    current = await waiting
    assert current.keys() == {"revision"}
    assert current["revision"] != revision
    assert await manager.async_get_thermal_systems() == {OUTPUT: current}
    assert load_json(str(thermal_file))["data"] == {OUTPUT: current}
    await flush_store(manager._store)
    assert manager.data == load_json(str(native_file))["data"] == preferences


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

    real_write = Store._async_write_data
    pruning = asyncio.Event()
    release = asyncio.Event()

    async def pause_write(store: Store, payload: dict[str, Any]) -> None:
        if store.key == data.THERMAL_STORAGE_KEY:
            pruning.set()
            await release.wait()
        await real_write(store, payload)

    renamed = "sensor.renamed_grid_power"
    with patch.object(
        Store, "_async_write_data", autospec=True, side_effect=pause_write
    ):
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


@pytest.mark.parametrize(
    "heat_first", [False, True], ids=["device-first", "heat-first"]
)
async def test_startup_without_native_preferences(
    tmp_path: Path,
    disk_linked_manager: tuple[HomeAssistant, data.EnergyManager],
    heat_first: bool,
) -> None:
    """Keep the original bytes until setup and revoke old links in either order."""
    hass, _ = disk_linked_manager
    native = tmp_path / ".storage" / data.STORAGE_KEY
    thermal = tmp_path / ".storage" / data.THERMAL_STORAGE_KEY
    original = thermal.read_bytes()
    systems = load_json(str(thermal))["data"]
    native.unlink()
    reloaded = data.EnergyManager(hass)
    await reloaded.async_initialize()

    assert reloaded.data is None
    assert await reloaded.async_get_thermal_systems() == {}
    assert thermal.read_bytes() == original

    heat: data.EnergyPreferencesUpdate = {
        "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE])
    }
    device: data.EnergyPreferencesUpdate = {
        "device_consumption": [{"stat_consumption": INPUT}]
    }
    first, second = (heat, device) if heat_first else (device, heat)
    await reloaded.async_update(first)
    assert load_json(str(native))["data"] == reloaded.data
    (preserved,) = thermal.parent.glob(f"{thermal.name}.preserved.*")
    assert preserved.read_bytes() == original
    persisted = load_json(str(thermal))["data"][OUTPUT]
    assert "heating" not in persisted
    await reloaded.async_update(second)
    await flush_store(reloaded._store)
    assert await reloaded.async_get_thermal_systems() == {
        OUTPUT: {"revision": persisted["revision"]}
    }
    with pytest.raises(data.ThermalSystemError) as err:
        await reloaded.async_mutate_thermal_system(
            OUTPUT, systems[OUTPUT]["revision"], THERMAL_INPUT
        )
    assert err.value.code == "conflict"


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
    systems = await manager.async_get_thermal_systems()
    unlinked = await manager.async_mutate_thermal_system(
        OUTPUT, systems[OUTPUT]["revision"], None
    )
    stale_revision = {
        OUTPUT: unlinked["revision"],
        REMOVED_OUTPUT: systems[REMOVED_OUTPUT]["revision"],
    }[output]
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


@pytest.mark.parametrize(
    "error", [OSError, WriteError, SerializationError, RuntimeError]
)
@pytest.mark.usefixtures("linked_manager")
async def test_startup_prune_write_failure(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    error: type[Exception],
) -> None:
    """Keep native Energy usable and invalidate the orphan in memory."""
    native = hass_storage[data.STORAGE_KEY]["data"]
    heat, grid = native["energy_sources"]
    native["energy_sources"] = [grid]
    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    reloaded = data.EnergyManager(hass)
    real_write = Store._async_write_data

    async def fail_thermal_write(store: Store, payload: dict[str, Any]) -> None:
        if store.key == data.THERMAL_STORAGE_KEY:
            raise error("Thermal write failed")
        await real_write(store, payload)

    with patch.object(
        Store, "_async_write_data", autospec=True, side_effect=fail_thermal_write
    ):
        await reloaded.async_initialize()

    assert reloaded.data == native
    assert await reloaded.async_get_thermal_systems() == {}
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


@pytest.mark.parametrize(
    ("shutdown_event", "state"),
    [
        (EVENT_HOMEASSISTANT_STOP, CoreState.stopping),
        (EVENT_HOMEASSISTANT_FINAL_WRITE, CoreState.final_write),
    ],
)
async def test_reject_thermal_save_during_shutdown(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    linked_manager: data.EnergyManager,
    shutdown_event: str,
    state: CoreState,
) -> None:
    """Reject a thermal commit first requested during shutdown."""
    native = linked_manager.data
    systems = hass_storage[data.THERMAL_STORAGE_KEY]["data"]
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold_shutdown(event: Event) -> None:
        started.set()
        await release.wait()

    hass.bus.async_listen_once(shutdown_event, hold_shutdown)
    stop = asyncio.create_task(hass.async_stop(force=True))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        assert hass.state is state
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


@pytest.mark.usefixtures("thermal_metadata")
async def test_link_survives_restart_before_delayed_native_save(tmp_path: Path) -> None:
    """Load both snapshots from a copy taken at the moment the link is acknowledged."""
    config = tmp_path / "original"
    config.mkdir()
    crashed = tmp_path / "crashed"
    async with async_test_home_assistant(config_dir=str(config)) as hass:
        manager = await data.async_get_manager(hass)
        try:
            await manager.async_update(
                {"device_consumption": [{"stat_consumption": INPUT}]}
            )
            await manager.async_update(
                {"energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE])}
            )
            await manager.async_update(
                {"device_consumption": [{"stat_consumption": INPUT, "name": "Latest"}]}
            )
            assert not (config / ".storage" / data.STORAGE_KEY).exists()
            initial = (await manager.async_get_thermal_systems())[OUTPUT]
            linked = await manager.async_mutate_thermal_system(
                OUTPUT, initial["revision"], THERMAL_INPUT
            )
            expected = manager.data
            shutil.copytree(config / ".storage", crashed / ".storage")
        finally:
            await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(crashed)) as hass:
        try:
            restarted = await data.async_get_manager(hass)
            assert restarted.data == expected
            assert await restarted.async_get_thermal_systems() == {OUTPUT: linked}
        finally:
            await hass.async_stop(force=True)


@pytest.mark.usefixtures("thermal_metadata")
@pytest.mark.parametrize(
    ("control", "outcome"),
    [
        pytest.param(lambda link: None, nullcontext(), id="stop-between-writes"),
        pytest.param(
            asyncio.Task.cancel,
            pytest.raises(asyncio.CancelledError),
            id="cancel-and-stop-between-writes",
        ),
    ],
)
async def test_link_waits_for_native_disk(
    tmp_path: Path,
    control: Callable[[asyncio.Task[data.ThermalSystemStatus]], object],
    outcome: AbstractContextManager[Any],
) -> None:
    """Publish only after both writes, including when STOP starts during native I/O."""
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = await data.async_get_manager(hass)
        await manager.async_update(
            {
                "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
                "device_consumption": [{"stat_consumption": INPUT}],
            }
        )
        original_thermal = thermal.read_bytes()
        writing = asyncio.Event()
        stopped = asyncio.Event()
        final_write = asyncio.Event()
        release = threading.Event()

        def write(path: str, *args: Any, **kwargs: Any) -> None:
            if path == str(native) and not release.is_set():
                hass.loop.call_soon_threadsafe(writing.set)
                assert release.wait(5)
            elif path == str(thermal):
                assert load_json(str(native))["data"] == manager.data
                assert not final_write.is_set()
            write_utf8_file_atomic(path, *args, **kwargs)

        @callback
        def on_stop(event: Event) -> None:
            stopped.set()

        @callback
        def on_final_write(event: Event) -> None:
            final_write.set()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_FINAL_WRITE, on_final_write)
        stop = None
        with patch(
            "homeassistant.helpers.storage.write_utf8_file_atomic", side_effect=write
        ):
            initial = (await manager.async_get_thermal_systems())[OUTPUT]
            link = asyncio.create_task(
                manager.async_mutate_thermal_system(
                    OUTPUT, initial["revision"], THERMAL_INPUT
                )
            )
            started = asyncio.create_task(writing.wait())
            try:
                await asyncio.wait(
                    (link, started), timeout=5, return_when=asyncio.FIRST_COMPLETED
                )
                assert writing.is_set(), "Link attempted thermal I/O before native I/O"
                assert not link.done()
                assert await manager.async_get_thermal_systems() == {OUTPUT: initial}
                assert thermal.read_bytes() == original_thermal
                control(link)
                await asyncio.sleep(0)
                assert not link.done()
                stop = asyncio.create_task(hass.async_stop(force=True))
                await asyncio.wait_for(stopped.wait(), 5)
                assert not final_write.is_set()
            finally:
                release.set()
                started.cancel()
                await asyncio.gather(started, link, return_exceptions=True)
                if stop is None:
                    await hass.async_stop(force=True)
                else:
                    await stop

        persisted = load_json(str(thermal))["data"][OUTPUT]
        current = (await manager.async_get_thermal_systems())[OUTPUT]
        assert persisted["revision"] == current["revision"]
        assert persisted["heating"]["input"] == THERMAL_INPUT
        with outcome:
            assert await link == current


@pytest.mark.usefixtures("thermal_metadata")
async def test_link_native_write_failure(tmp_path: Path) -> None:
    """Keep the link unpublished and retry the old native snapshot after a failure."""
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = await data.async_get_manager(hass)
        await manager.async_update(
            {
                "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
                "device_consumption": [{"stat_consumption": INPUT}],
            }
        )
        original_thermal = thermal.read_bytes()
        writing = asyncio.Event()
        release = threading.Event()

        def write(path: str, *args: Any, **kwargs: Any) -> None:
            if path == str(native) and not release.is_set():
                hass.loop.call_soon_threadsafe(writing.set)
                assert release.wait(5)
                raise WriteError("Native write failed")
            write_utf8_file_atomic(path, *args, **kwargs)

        with patch(
            "homeassistant.helpers.storage.write_utf8_file_atomic", side_effect=write
        ):
            initial = (await manager.async_get_thermal_systems())[OUTPUT]
            link = asyncio.create_task(
                manager.async_mutate_thermal_system(
                    OUTPUT, initial["revision"], THERMAL_INPUT
                )
            )
            started = asyncio.create_task(writing.wait())
            try:
                await asyncio.wait(
                    (link, started), timeout=5, return_when=asyncio.FIRST_COMPLETED
                )
                assert writing.is_set(), "Link attempted thermal I/O before native I/O"
                assert not link.done()
                assert await manager.async_get_thermal_systems() == {OUTPUT: initial}
                assert thermal.read_bytes() == original_thermal
            finally:
                release.set()
                started.cancel()
                await asyncio.gather(started, link, return_exceptions=True)
                await hass.async_stop(force=True)
            with pytest.raises(WriteError, match="Native write failed"):
                await link

        assert thermal.read_bytes() == original_thermal
        assert await manager.async_get_thermal_systems() == {OUTPUT: initial}
        assert load_json(str(native))["data"] == manager.data


@pytest.mark.usefixtures("thermal_metadata")
async def test_link_with_export_only_grid(tmp_path: Path) -> None:
    """Handle a native snapshot whose export-only grid has no import key."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    write_utf8_file_atomic(
        str(directory / data.STORAGE_KEY),
        json.dumps(
            {
                "version": data.STORAGE_VERSION,
                "minor_version": data.STORAGE_MINOR_VERSION,
                "data": {
                    "energy_sources": [
                        {"type": "grid", "stat_energy_to": "sensor.export"},
                        *data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
                    ],
                    "device_consumption": [{"stat_consumption": INPUT}],
                },
            }
        ),
    )
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            linked = await manager.async_mutate_thermal_system(
                OUTPUT, None, THERMAL_INPUT
            )
            assert await manager.async_get_thermal_systems() == {OUTPUT: linked}
        finally:
            await hass.async_stop(force=True)


@pytest.mark.usefixtures("thermal_metadata")
@pytest.mark.parametrize("device_class", [None, SensorDeviceClass.POWER])
async def test_link_rejects_live_non_energy_device_class(
    tmp_path: Path, device_class: SensorDeviceClass | None
) -> None:
    """Check live device class while preserving the link when the entity goes offline."""
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        try:
            manager = await data.async_get_manager(hass)
            await manager.async_update(
                {
                    "energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE]),
                    "device_consumption": [{"stat_consumption": ENTITY_INPUT}],
                }
            )
            initial = (await manager.async_get_thermal_systems())[OUTPUT]
            linked = await manager.async_mutate_thermal_system(
                OUTPUT, initial["revision"], ENTITY_THERMAL_INPUT
            )
            assert linked["heating"]["status"] == "unavailable"
            hass.states.async_set(
                ENTITY_INPUT,
                "12",
                {
                    EntityStateAttribute.UNIT_OF_MEASUREMENT: "kWh",
                    EntityStateAttribute.DEVICE_CLASS: device_class,
                    SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
                },
            )
            expected = {**linked, "heating": {**linked["heating"], "status": "invalid"}}
            assert await manager.async_get_thermal_systems() == {OUTPUT: expected}
            with pytest.raises(data.ThermalSystemError) as err:
                await manager.async_mutate_thermal_system(
                    OUTPUT, linked["revision"], ENTITY_THERMAL_INPUT
                )
            assert err.value.code == "invalid"
            hass.states.async_remove(ENTITY_INPUT)
            assert await manager.async_get_thermal_systems() == {OUTPUT: linked}
        finally:
            await hass.async_stop(force=True)


@pytest.mark.usefixtures("thermal_metadata")
async def test_link_serializes_with_native_timer_and_edit(tmp_path: Path) -> None:
    """An older timer write cannot replace the snapshot needed by the link."""
    directory = tmp_path / ".storage"
    native = directory / data.STORAGE_KEY
    thermal = directory / data.THERMAL_STORAGE_KEY
    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = await data.async_get_manager(hass)
        timer_started = asyncio.Event()
        thermal_started = asyncio.Event()
        release_timer = threading.Event()
        release_thermal = threading.Event()
        native_writes: list[data.EnergyPreferences] = []
        delay_save = Store.async_delay_save

        def write(path: str, payload: str | bytes, *args: Any, **kwargs: Any) -> None:
            if path == str(native):
                native_writes.append(json_loads(payload)["data"])
                if len(native_writes) == 1:
                    hass.loop.call_soon_threadsafe(timer_started.set)
                    assert release_timer.wait(5)
            if (
                path == str(thermal)
                and "heating" in json_loads(payload)["data"][OUTPUT]
            ):
                hass.loop.call_soon_threadsafe(thermal_started.set)
                assert release_thermal.wait(5)
            write_utf8_file_atomic(path, payload, *args, **kwargs)

        with (
            patch(
                "homeassistant.helpers.storage.write_utf8_file_atomic",
                side_effect=write,
            ),
            patch("homeassistant.helpers.storage.write_utf8_file", side_effect=write),
        ):
            tasks = []
            try:
                with patch.object(
                    Store,
                    "async_delay_save",
                    autospec=True,
                    side_effect=lambda store, data_func, delay: delay_save(
                        store, data_func
                    ),
                ):
                    await manager.async_update(
                        {"device_consumption": [{"stat_consumption": INPUT}]}
                    )
                await asyncio.wait_for(timer_started.wait(), 5)
                await manager.async_update(
                    {"energy_sources": data.ENERGY_SOURCE_SCHEMA([HEAT_SOURCE])}
                )
                latest = manager.data
                initial = (await manager.async_get_thermal_systems())[OUTPUT]
                link = asyncio.create_task(
                    manager.async_mutate_thermal_system(
                        OUTPUT, initial["revision"], THERMAL_INPUT
                    )
                )
                tasks.append(link)
                await asyncio.sleep(0)
                assert not link.done()
                assert json_loads(thermal.read_bytes())["data"] == {OUTPUT: initial}
                release_timer.set()
                await asyncio.wait_for(thermal_started.wait(), 5)
                assert load_json(str(native))["data"] == latest
                assert await manager.async_get_thermal_systems() == {OUTPUT: initial}
                edit = asyncio.create_task(
                    manager.async_update(
                        {
                            "device_consumption": [
                                {"stat_consumption": INPUT, "name": "Later"}
                            ]
                        }
                    )
                )
                tasks.append(edit)
                await asyncio.sleep(0)
                assert not edit.done()
                release_thermal.set()
                linked = await link
                await edit
                assert manager.data != latest
                assert load_json(str(native))["data"] == latest
                assert await manager.async_get_thermal_systems() == {OUTPUT: linked}
                assert len(native_writes) == 2
            finally:
                release_timer.set()
                release_thermal.set()
                await asyncio.gather(*tasks, return_exceptions=True)
                await hass.async_stop(force=True)
