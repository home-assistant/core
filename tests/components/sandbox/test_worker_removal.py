"""Removing entities, devices and entries on the host, with real workers."""

import asyncio
import json
from pathlib import Path

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import WORKER_DOMAIN, StartWorker

STORE_PATH = ".storage/worker_test.shared"

FILES = {
    "__init__.py": """
        from homeassistant.core import SupportsResponse
        from homeassistant.exceptions import ConfigEntryError
        from homeassistant.helpers.storage import Store

        def shared_store(hass):
            return Store(hass, 1, "worker_test.shared", owner="worker_test")

        async def async_setup(hass, config):
            async def report(call):
                return {"entity_ids": sorted(hass.states.async_entity_ids("switch"))}

            hass.services.async_register(
                "worker_test",
                "report",
                report,
                supports_response=SupportsResponse.ONLY,
            )
            return True

        async def async_setup_entry(hass, entry):
            await shared_store(hass).async_save({"saved": True})
            if entry.title == "Broken":
                raise ConfigEntryError("Broken")
            await hass.config_entries.async_forward_entry_setups(entry, ["switch"])
            return True

        async def async_unload_entry(hass, entry):
            return await hass.config_entries.async_unload_platforms(entry, ["switch"])

        async def async_remove_entry(hass, entry):
            if not hass.config_entries.async_entries("worker_test"):
                await shared_store(hass).async_remove()

        async def async_remove_config_entry_device(hass, entry, device):
            return ("worker_test", "hub") not in device.identifiers
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "switch.py": """
        from homeassistant.components.switch import SwitchEntity

        class Plug(SwitchEntity):
            _attr_is_on = True

            def __init__(self, name):
                self._attr_name = name
                self._attr_unique_id = name
                self._attr_device_info = {
                    "identifiers": {("worker_test", name)}, "name": name
                }

        async def async_setup_entry(hass, entry, async_add_entities):
            async_add_entities([Plug("hub"), Plug("lamp")])
    """,
}


async def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=WORKER_DOMAIN, title="Works")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async with asyncio.timeout(10):
        while not (
            hass.states.get("switch.hub")
            and hass.states.get("switch.lamp")
            and hass.services.has_service(WORKER_DOMAIN, "report")
        ):
            await asyncio.sleep(0.02)
    return entry


async def _wait_for_worker_entities(hass: HomeAssistant, expected: list[str]) -> None:
    async with asyncio.timeout(10):
        while (
            await hass.services.async_call(
                WORKER_DOMAIN, "report", blocking=True, return_response=True
            )
        ) != {"entity_ids": expected}:
            await asyncio.sleep(0.02)


async def test_removed_entity_leaves_worker(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, start_worker: StartWorker
) -> None:
    """Deleting a renamed entity on the host also stops it in the worker."""
    await start_worker(FILES)
    await _setup_entry(hass)
    await _wait_for_worker_entities(hass, ["switch.hub", "switch.lamp"])
    entity_registry.async_update_entity("switch.lamp", new_entity_id="switch.desk")
    await hass.async_block_till_done()

    entity_registry.async_remove("switch.desk")
    await _wait_for_worker_entities(hass, ["switch.hub"])
    assert hass.states.async_entity_ids("switch") == ["switch.hub"]


@pytest.mark.parametrize(
    ("name", "success", "worker_entities"),
    [
        pytest.param("lamp", True, ["switch.hub"], id="accepted"),
        pytest.param("hub", False, ["switch.hub", "switch.lamp"], id="refused"),
        pytest.param("stale", True, ["switch.hub", "switch.lamp"], id="not-in-worker"),
    ],
)
async def test_integration_decides_device_removal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    start_worker: StartWorker,
    name: str,
    success: bool,
    worker_entities: list[str],
) -> None:
    """The integration in the worker accepts or refuses the removal of a device."""
    assert await async_setup_component(hass, "config", {})
    await start_worker(FILES)
    entry = await _setup_entry(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(WORKER_DOMAIN, "stale")}
    )
    (device,) = device_registry.async_get_devices(identifiers={(WORKER_DOMAIN, name)})

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "config/device_registry/remove", "device_id": device.id}
    )
    response = await client.receive_json()

    assert response["success"] is success
    assert (device_registry.async_get(device.id) is None) is success
    await _wait_for_worker_entities(hass, worker_entities)


async def test_entry_removal_cleans_up_in_worker(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """Shared data goes with the last entry, not while a broken one still needs it."""
    await start_worker(FILES)
    entry = await _setup_entry(hass)
    broken = MockConfigEntry(domain=WORKER_DOMAIN, title="Broken")
    broken.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(broken.entry_id)
    assert broken.state is ConfigEntryState.SETUP_ERROR
    path = Path(hass.config.path(STORE_PATH))
    assert json.loads(path.read_text("utf-8"))["data"] == {"saved": True}

    await hass.config_entries.async_remove(entry.entry_id)
    assert path.exists()
    await hass.config_entries.async_remove(broken.entry_id)
    assert not path.exists()


async def test_entry_removal_starts_worker(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """Deleting an entry that is not loaded still cleans up after it."""
    data = await start_worker(FILES)
    path = Path(hass.config.path(STORE_PATH))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "key": "worker_test.shared",
                "owner": {"domain": WORKER_DOMAIN},
                "data": {},
            }
        ),
        "utf-8",
    )
    entry = MockConfigEntry(domain=WORKER_DOMAIN, sandbox="built-in")
    entry.add_to_hass(hass)
    assert data.manager.get("built-in") is None

    await hass.config_entries.async_remove(entry.entry_id)
    assert not path.exists()
