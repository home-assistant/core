"""Test Energy when thermal storage cannot be loaded."""

import asyncio
from copy import deepcopy
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockUser, async_test_home_assistant, flush_store

from homeassistant.components import websocket_api
from homeassistant.components.energy import DOMAIN, data, websocket_api as energy_ws
from homeassistant.components.energy.llm import UpdatePreferencesTool
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.llm import LLMContext, ToolInput
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util.file import WriteError
from homeassistant.util.json import json_loads

OUTPUT = "sensor.delivered_heat"
INPUT = "sensor.heating_electricity"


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

    with patch.object(
        manager._thermal_store, "async_save", side_effect=WriteError("Write failed")
    ):
        connection.async_handle(
            {"id": 42, "type": "energy/save_prefs", "energy_sources": []}
        )
        await hass.async_block_till_done()

    assert responses == [
        {
            "id": 42,
            "type": "result",
            "success": False,
            "error": {"code": "home_assistant_error", "message": "Write failed"},
        }
    ]


@pytest.mark.usefixtures("recorder_mock")
@pytest.mark.parametrize(
    "cause", [None, PermissionError("Permission denied")], ids=["load", "permission"]
)
async def test_unavailable_thermal_storage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    cause: PermissionError | None,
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
        assert (await command("save_prefs", energy_sources=[]))["error"] == unavailable
        assert (
            await command(
                "save_prefs",
                energy_sources=[
                    {"type": "heat", "stat_energy_from": "sensor.other_heat"}
                ],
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
    assert (await recovered.async_get_thermal_systems())[OUTPUT]["revision"] == "stored"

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
    await recovered.async_update({"energy_sources": sources})
    await flush_store(recovered._store)
    restarted = data.EnergyManager(hass)
    await restarted.async_initialize()
    link = (await restarted.async_get_thermal_systems())[OUTPUT]
    assert link.keys() == {"revision"}
    assert link["revision"] != "stored"
