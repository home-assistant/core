"""Test Energy when thermal storage cannot be loaded."""

import asyncio
from copy import deepcopy
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockUser, async_test_home_assistant, flush_store

from homeassistant.components import repairs, websocket_api
from homeassistant.components.energy import DOMAIN, data, websocket_api as energy_ws
from homeassistant.components.energy.llm import UpdatePreferencesTool
from homeassistant.components.repairs import issue_handler
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.llm import LLMContext, ToolInput
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util.file import WriteError
from homeassistant.util.json import json_loads

OUTPUT = "sensor.delivered_heat"
INPUT = "sensor.heating_electricity"
OBSOLETE_OUTPUT = "sensor.other_heat"


async def test_corrupt_thermal_storage(tmp_path: Path) -> None:
    """Preserve the corrupt backup and reject writes after a fresh start."""
    directory = tmp_path / ".storage"
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    corrupt_json = '{"data":'
    directory.mkdir()
    thermal_file.write_text(corrupt_json, encoding="utf-8")

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = data.EnergyManager(hass)
        await manager.async_initialize()
        await manager.async_update(
            {
                "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                    [{"type": "heat", "stat_energy_from": OUTPUT}]
                )
            }
        )
        await flush_store(manager._store)
        assert not thermal_file.exists()
        (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
        assert backup.read_text(encoding="utf-8") == corrupt_json
        with pytest.raises(data.ThermalSystemError) as err:
            await manager.async_mutate_thermal_system(OUTPUT, None, None)
        assert err.value.code == "storage_unavailable"
        await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = data.EnergyManager(hass)
        await manager.async_initialize()
        with pytest.raises(data.ThermalSystemError) as err:
            await manager.async_mutate_thermal_system(OUTPUT, None, None)
        assert err.value.code == "storage_unavailable"
        await hass.async_stop(force=True)

    assert not thermal_file.exists()
    assert list(directory.glob(f"{thermal_file.name}.corrupt.*")) == [backup]
    assert backup.read_text(encoding="utf-8") == corrupt_json


async def test_recover_quarantined_thermal_storage(tmp_path: Path) -> None:
    """Reset only thermal attachments after confirming the Repair."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_text('{"data":', encoding="utf-8")
    outputs = {OUTPUT, OBSOLETE_OUTPUT}

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        manager = await data.async_get_manager(hass)
        await manager.async_update(
            {
                "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                    [
                        {"type": "heat", "stat_energy_from": output}
                        for output in sorted(outputs)
                    ]
                )
            }
        )
        await flush_store(manager._store)
        native = (directory / data.STORAGE_KEY).read_bytes()
        await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        issue_handler.async_setup(hass)
        hass.config.components.add(DOMAIN)
        manager = await data.async_get_manager(hass)
        # pylint: disable-next=home-assistant-tests-registry-fixtures
        registry = ir.async_get(hass)
        issue_id = "thermal_storage_corrupt"
        issue = registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.is_fixable
        flows = repairs.repairs_flow_manager(hass)
        form = await flows.async_init(DOMAIN, context={"issue_id": issue_id})
        stale = await flows.async_init(DOMAIN, context={"issue_id": issue_id})
        assert form["type"] is FlowResultType.FORM
        assert not thermal_file.exists()

        with patch.object(
            manager._thermal_store, "async_save", side_effect=WriteError("Write failed")
        ):
            failed = await flows.async_configure(form["flow_id"], {})
        assert failed["errors"] == {"base": "write_failed"}
        assert not thermal_file.exists()
        with pytest.raises(data.ThermalSystemError, match="storage is unavailable"):
            await manager.async_get_thermal_systems()

        saving = asyncio.Event()
        release = asyncio.Event()
        real_save = manager._thermal_store.async_save

        async def pause_save(systems: dict[str, data.ThermalSystem]) -> None:
            saving.set()
            await release.wait()
            await real_save(systems)

        with patch.object(manager._thermal_store, "async_save", side_effect=pause_save):
            recovery = hass.async_create_task(
                flows.async_configure(form["flow_id"], {})
            )
            try:
                await asyncio.wait_for(saving.wait(), timeout=5)
                assert registry.async_get_issue(DOMAIN, issue_id) is not None
                assert not thermal_file.exists()
                with pytest.raises(
                    data.ThermalSystemError, match="storage is unavailable"
                ):
                    await manager.async_get_thermal_systems()
            finally:
                release.set()
                done = await recovery
        assert done["type"] is FlowResultType.CREATE_ENTRY
        assert registry.async_get_issue(DOMAIN, issue_id) is None
        systems = await manager.async_get_thermal_systems()
        assert systems.keys() == outputs
        assert len({system["revision"] for system in systems.values()}) == 2
        for output, system in systems.items():
            assert system == {"revision": system["revision"]}
            for revision in (None, "ab4a94c8391749d59f90862a93ce49c8"):
                with pytest.raises(data.ThermalSystemError) as err:
                    await manager.async_mutate_thermal_system(output, revision, None)
                assert err.value.code == "conflict"
        assert json_loads(thermal_file.read_bytes())["data"] == systems
        result = await flows.async_configure(stale["flow_id"], {})
        assert result["type"] is FlowResultType.ABORT
        assert await manager.async_get_thermal_systems() == systems
        await hass.async_stop(force=True)

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=issue_id,
        )
        manager = await data.async_get_manager(hass)
        assert await manager.async_get_thermal_systems() == systems
        # pylint: disable-next=home-assistant-tests-registry-fixtures
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
        await hass.async_stop(force=True)

    assert (directory / data.STORAGE_KEY).read_bytes() == native
    (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
    assert backup.read_text(encoding="utf-8") == '{"data":'


async def test_repair_after_thermal_store_restored(tmp_path: Path) -> None:
    """Keep the replacement store when an already opened repair is submitted."""
    directory = tmp_path / ".storage"
    directory.mkdir()
    thermal_file = directory / data.THERMAL_STORAGE_KEY
    thermal_file.write_text('{"data":', encoding="utf-8")
    restored = (
        '{"version":1,"minor_version":1,"key":"energy.thermal_systems","data":{}}'
    )

    async with async_test_home_assistant(config_dir=str(tmp_path)) as hass:
        issue_handler.async_setup(hass)
        hass.config.components.add(DOMAIN)
        await data.async_get_manager(hass)
        issue_id = "thermal_storage_corrupt"
        flows = repairs.repairs_flow_manager(hass)
        form = await flows.async_init(DOMAIN, context={"issue_id": issue_id})
        thermal_file.write_text(restored, encoding="utf-8")
        try:
            result = await flows.async_configure(form["flow_id"], {})
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == "no_longer_quarantined"
            # pylint: disable-next=home-assistant-tests-registry-fixtures
            assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
        finally:
            await hass.async_stop(force=True)

    assert thermal_file.read_text(encoding="utf-8") == restored
    (backup,) = directory.glob(f"{thermal_file.name}.corrupt.*")
    assert backup.read_text(encoding="utf-8") == '{"data":'


async def test_save_prefs_thermal_write_error(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Send a dispatcher error with the original native save request ID."""
    hass_storage[data.THERMAL_STORAGE_KEY] = {
        "version": data.THERMAL_STORAGE_VERSION,
        "minor_version": 1,
        "key": data.THERMAL_STORAGE_KEY,
        "data": {
            OUTPUT: {
                "revision": "stored",
                "heating": {
                    "input": {"type": "electricity", "stat_consumption": INPUT},
                    "effective_from": "2026-01-01T00:00:00+00:00",
                },
            }
        },
    }
    manager = await data.async_get_manager(hass)
    await manager.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                [{"type": "heat", "stat_energy_from": OUTPUT}]
            )
        }
    )
    energy_ws.async_setup(hass)
    responses: list[bytes | str | dict[str, Any]] = []
    connection = websocket_api.ActiveConnection(
        logging.getLogger(__name__),
        hass,
        responses.append,
        MockUser(is_owner=True),
        None,
        remote=None,
    )

    await flush_store(manager._store)
    native = deepcopy(hass_storage[data.STORAGE_KEY])
    systems = deepcopy(hass_storage[data.THERMAL_STORAGE_KEY])
    saving = asyncio.Event()
    release = asyncio.Event()

    async def fail_save(systems: dict[str, data.ThermalSystem]) -> None:
        saving.set()
        await release.wait()
        raise WriteError("Write failed")

    with patch.object(manager._thermal_store, "async_save", side_effect=fail_save):
        connection.async_handle(
            {"id": 42, "type": "energy/save_prefs", "energy_sources": []}
        )
        try:
            await asyncio.wait_for(saving.wait(), timeout=5)
            assert responses == []
            assert manager.data == native["data"]
            assert hass_storage[data.STORAGE_KEY] == native
            assert hass_storage[data.THERMAL_STORAGE_KEY] == systems
        finally:
            release.set()
            await hass.async_block_till_done()

    assert responses == [
        {
            "id": 42,
            "type": "result",
            "success": False,
            "error": {"code": "home_assistant_error", "message": "Write failed"},
        }
    ]
    assert manager.data == native["data"]
    await flush_store(manager._store)
    assert hass_storage[data.STORAGE_KEY] == native
    assert hass_storage[data.THERMAL_STORAGE_KEY] == systems
    retained = await manager.async_mutate_thermal_system(OUTPUT, "stored", None)
    assert retained["revision"] != "stored"


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "cause", [None, PermissionError("Permission denied")], ids=["load", "permission"]
)
async def test_unavailable_thermal_storage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    cause: PermissionError | None,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Keep native preferences writable while preserving unreadable thermal data."""
    prefs = {
        **data.EnergyManager.default_preferences(),
        "energy_sources": data.ENERGY_SOURCE_SCHEMA(
            [{"type": "heat", "stat_energy_from": OUTPUT}]
        ),
        "device_consumption": [{"stat_consumption": INPUT}],
    }
    hass_storage[data.STORAGE_KEY] = {
        "version": data.STORAGE_VERSION,
        "minor_version": data.STORAGE_MINOR_VERSION,
        "key": data.STORAGE_KEY,
        "data": prefs,
    }
    thermal_file = {
        "version": data.THERMAL_STORAGE_VERSION,
        "minor_version": 1,
        "key": data.THERMAL_STORAGE_KEY,
        "data": {
            OUTPUT: {
                "revision": "stored",
                "heating": {
                    "input": {"type": "electricity", "stat_consumption": INPUT},
                    "effective_from": "2026-01-01T00:00:00+00:00",
                },
            }
        },
    }
    thermal_file["data"][OBSOLETE_OUTPUT] = {
        **thermal_file["data"][OUTPUT],
        "revision": "obsolete",
    }
    hass_storage[data.THERMAL_STORAGE_KEY] = deepcopy(thermal_file)
    load = Store.async_load

    async def fail_thermal_load(store: Store[Any]) -> Any:
        if store.key == data.THERMAL_STORAGE_KEY:
            raise HomeAssistantError("Unable to load thermal storage") from cause
        return await load(store)

    with (
        patch.object(Store, "async_load", autospec=True, side_effect=fail_thermal_load),
        patch.object(
            Store,
            "_async_write_data",
            autospec=True,
            side_effect=Store._async_write_data,
        ) as write,
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        responses: asyncio.Queue[bytes | str | dict[str, Any]] = asyncio.Queue()
        connection = websocket_api.ActiveConnection(
            logging.getLogger(__name__),
            hass,
            responses.put_nowait,
            MockUser(is_owner=True),
            None,
            remote=None,
        )

        async def command(name: str, **fields: Any) -> dict[str, Any]:
            connection.async_handle(
                {"id": connection.last_id + 1, "type": f"energy/{name}", **fields}
            )
            response = await asyncio.wait_for(responses.get(), timeout=5)
            return response if isinstance(response, dict) else json_loads(response)

        response = await command("get_prefs")
        assert response["success"], response
        assert response["result"] == prefs

        unavailable = {
            "code": "storage_unavailable",
            "message": "Thermal system storage is unavailable",
        }
        assert (await command("get_thermal_systems"))["error"] == unavailable
        assert (
            await command(
                "mutate_thermal_system",
                action="set",
                output_statistic_id=OUTPUT,
                revision=None,
                input={"type": "electricity", "stat_consumption": INPUT},
            )
        )["error"] == unavailable
        assert (
            await command(
                "mutate_thermal_system",
                action="unlink",
                output_statistic_id=OUTPUT,
                revision=None,
            )
        )["error"] == unavailable

        manager = await data.async_get_manager(hass)
        assert issue_registry.async_get_issue(DOMAIN, "thermal_storage_corrupt") is None
        assert (
            await command(
                "save_prefs",
                energy_sources=[
                    *prefs["energy_sources"],
                    {"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT},
                ],
            )
        ) == {
            "id": connection.last_id,
            "type": "result",
            "success": False,
            "error": unavailable,
        }
        assert (await command("save_prefs", energy_sources=[]))["error"] == unavailable
        assert (
            await command(
                "save_prefs",
                energy_sources=[{"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT}],
            )
        )["error"] == unavailable
        tool = UpdatePreferencesTool()
        result = await tool.async_call(
            hass,
            ToolInput(tool.name, {"heat_sources": []}),
            LLMContext(
                platform=DOMAIN,
                context=None,
                language="*",
                assistant="conversation",
                device_id=None,
            ),
        )
        assert result.error
        assert result.data == {
            "code": unavailable["code"],
            "error": unavailable["message"],
        }
        assert (await command("get_prefs"))["result"] == prefs
        await flush_store(manager._store)
        assert hass_storage[data.STORAGE_KEY]["data"] == prefs
        assert not any(
            call.args[0].key in (data.STORAGE_KEY, data.THERMAL_STORAGE_KEY)
            for call in write.call_args_list
        )

        sources = data.ENERGY_SOURCE_SCHEMA(
            [
                *prefs["energy_sources"],
                {"type": "solar", "stat_energy_from": "sensor.solar"},
            ]
        )
        updated = {
            **prefs,
            "energy_sources": sources,
            "device_consumption_water": [{"stat_consumption": "sensor.water"}],
        }
        assert (
            await command(
                "save_prefs",
                energy_sources=sources,
                device_consumption_water=updated["device_consumption_water"],
            )
        )["result"] == updated
        assert (await command("get_prefs"))["result"] == updated
        await flush_store(manager._store)

    assert hass_storage[data.STORAGE_KEY]["data"] == updated
    assert hass_storage[data.THERMAL_STORAGE_KEY] == thermal_file
    assert not any(
        call.args[0].key == data.THERMAL_STORAGE_KEY for call in write.call_args_list
    )

    recovered = data.EnergyManager(hass)
    await recovered.async_initialize()
    systems = await recovered.async_get_thermal_systems()
    assert systems.keys() == {OUTPUT}
    assert systems[OUTPUT]["revision"] == "stored"
    retired = hass_storage[data.THERMAL_STORAGE_KEY]["data"][OBSOLETE_OUTPUT]
    assert retired == {"revision": retired["revision"], "retired": True}
    assert retired["revision"] != "obsolete"

    with (
        patch(
            "homeassistant.components.energy.websocket_api.async_get_manager",
            return_value=recovered,
        ),
        patch(
            "homeassistant.components.recorder.statistics.async_list_statistic_ids",
            return_value=[],
        ),
    ):
        assert (
            await command(
                "mutate_thermal_system",
                action="set",
                output_statistic_id=OUTPUT,
                revision="stored",
                input={"type": "electricity", "stat_consumption": INPUT},
            )
        )["error"] == {
            "code": "unavailable",
            "message": "Invalid heating input statistic",
        }

    await recovered.async_update({"energy_sources": sources[1:]})
    await flush_store(recovered._store)
    await recovered.async_update(
        {
            "energy_sources": data.ENERGY_SOURCE_SCHEMA(
                [*sources, {"type": "heat", "stat_energy_from": OBSOLETE_OUTPUT}]
            )
        }
    )
    await flush_store(recovered._store)
    restarted = data.EnergyManager(hass)
    await restarted.async_initialize()
    systems = await restarted.async_get_thermal_systems()
    assert systems[OBSOLETE_OUTPUT] == {"revision": retired["revision"]}
    with pytest.raises(data.ThermalSystemError) as err:
        await restarted.async_mutate_thermal_system(OBSOLETE_OUTPUT, "obsolete", None)
    assert err.value.code == "conflict"
    link = systems[OUTPUT]
    assert link.keys() == {"revision"}
    assert link["revision"] != "stored"
