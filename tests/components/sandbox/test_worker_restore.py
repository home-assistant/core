"""Restored entity state across worker restarts, with real workers."""

import asyncio
from collections.abc import Awaitable, Callable
import json
import os
from pathlib import Path
import signal

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sandbox import SandboxData
from homeassistant.core import HomeAssistant

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        async def async_setup_entry(hass, entry):
            await hass.config_entries.async_forward_entry_setups(entry, ["number"])
            return True

        async def async_unload_entry(hass, entry):
            return await hass.config_entries.async_unload_platforms(entry, ["number"])
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "number.py": """
        from homeassistant.components.number import RestoreNumber

        class Level(RestoreNumber):
            _attr_name = "Level"
            _attr_should_poll = False
            _attr_native_value = 0

            def __init__(self, unique_id):
                self._attr_unique_id = unique_id

            async def async_added_to_hass(self):
                await super().async_added_to_hass()
                if (last := await self.async_get_last_number_data()) is not None:
                    self._attr_native_value = last.native_value

            async def async_set_native_value(self, value):
                self._attr_native_value = value
                self.async_write_ha_state()

        async def async_setup_entry(hass, entry, async_add_entities):
            async_add_entities([Level(item) for item in entry.options["order"]])
    """,
}


async def _wait_for_levels(hass: HomeAssistant, expected: dict[str, str]) -> None:
    levels: dict[str, str] = {}
    try:
        async with asyncio.timeout(15):
            while levels != expected:
                await asyncio.sleep(0.05)
                levels = {
                    state.entity_id: state.state
                    for state in hass.states.async_all("number")
                }
    except TimeoutError:
        assert levels == expected


async def _wait_for_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    async with asyncio.timeout(15):
        while (state := hass.states.get(entity_id)) is None or state.state != expected:
            await asyncio.sleep(0.05)


async def _restart_gracefully(
    hass: HomeAssistant, entry: MockConfigEntry, data: SandboxData
) -> None:
    await data.manager.async_graceful_shutdown_all(timeout=10)
    await data.manager.async_stop_all()
    await hass.config_entries.async_reload(entry.entry_id)


async def _crash(
    hass: HomeAssistant, entry: MockConfigEntry, data: SandboxData
) -> None:
    path = Path(hass.config.path(".storage/sandbox/built-in/core.restore_state"))
    async with asyncio.timeout(10):
        while not path.exists() or {"11.0", "22.0"} - {
            item["state"]["state"]
            for item in json.loads(path.read_text("utf-8"))["data"]
        }:
            await asyncio.sleep(0.05)
    os.kill(data.manager.get("built-in").pid, signal.SIGKILL)


@pytest.mark.parametrize("restart", [_restart_gracefully, _crash])
async def test_state_survives_restart(
    hass: HomeAssistant,
    start_worker: StartWorker,
    restart: Callable[[HomeAssistant, MockConfigEntry, SandboxData], Awaitable[None]],
) -> None:
    """Each entity gets its own state back, although both have the same name."""
    data = await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, options={"order": ["a", "b"]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for_levels(hass, {"number.level": "0.0", "number.level_2": "0.0"})
    for entity_id, value in (("number.level", 11), ("number.level_2", 22)):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": value},
            blocking=True,
        )
    await _wait_for_levels(hass, {"number.level": "11.0", "number.level_2": "22.0"})

    # The new worker creates the entities in another order, so its entity IDs swap.
    hass.config_entries.async_update_entry(entry, options={"order": ["b", "a"]})
    await restart(hass, entry, data)
    await _wait_for_levels(hass, {"number.level": "11.0", "number.level_2": "22.0"})


COORDINATOR_FILES = {
    "__init__.py": """
        async def async_setup_entry(hass, entry):
            await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
            return True

        async def async_unload_entry(hass, entry):
            return await hass.config_entries.async_unload_platforms(entry, ["sensor"])
    """,
    "config_flow.py": FILES["config_flow.py"],
    "sensor.py": """
        import logging

        from homeassistant.components.sensor import SensorEntity
        from homeassistant.helpers.update_coordinator import (
            CoordinatorEntity,
            RestoreDataUpdateCoordinator,
        )

        class Starts(CoordinatorEntity, SensorEntity):
            _attr_name = "Starts"
            _attr_unique_id = "starts"

            @property
            def native_value(self):
                return self.coordinator.data["starts"]

        async def async_setup_entry(hass, entry, async_add_entities):
            coordinator = RestoreDataUpdateCoordinator(
                hass, logging.getLogger(__name__), config_entry=entry, name="starts"
            )
            starts = coordinator.data["starts"] if coordinator.data else 0
            coordinator.async_set_updated_data({"starts": starts + 1})
            async_add_entities([Starts(coordinator)])
    """,
}


async def test_coordinator_data_survives_restart(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A coordinator in a new worker starts with the data of the previous one."""
    data = await start_worker(COORDINATOR_FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for_state(hass, "sensor.starts", "1")

    await _restart_gracefully(hass, entry, data)
    await _wait_for_state(hass, "sensor.starts", "2")
