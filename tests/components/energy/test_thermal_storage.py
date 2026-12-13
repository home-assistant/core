"""Test Energy when thermal storage cannot be loaded."""

import asyncio
from copy import deepcopy
import logging
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockUser, flush_store

from homeassistant.components import websocket_api
from homeassistant.components.energy import DOMAIN, data
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util.json import json_loads

OUTPUT = "sensor.delivered_heat"
INPUT = "sensor.heating_electricity"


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
            Store, "async_save", autospec=True, side_effect=Store.async_save
        ) as save,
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
            "code": "unavailable",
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

        updated = {**prefs, "energy_sources": []}
        assert (await command("save_prefs", energy_sources=[]))["result"] == updated
        assert (await command("get_prefs"))["result"] == updated
        manager = await data.async_get_manager(hass)
        await flush_store(manager._store)

    assert hass_storage[data.STORAGE_KEY]["data"] == updated
    assert hass_storage[data.THERMAL_STORAGE_KEY] == thermal_file
    assert not any(
        call.args[0].key == data.THERMAL_STORAGE_KEY for call in save.call_args_list
    )
