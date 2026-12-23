"""Integrations that hang in a worker that still responds, with real workers."""

import asyncio
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        import asyncio
        from homeassistant.core import SupportsResponse

        async def async_setup(hass, config):
            release = asyncio.Event()
            waiting = 0

            async def wait(call):
                nonlocal waiting
                waiting += 1
                await release.wait()

            async def count(call):
                return {"waiting": waiting}

            async def stop_waiting(call):
                release.set()

            hass.services.async_register("worker_test", "wait", wait)
            hass.services.async_register("worker_test", "stop_waiting", stop_waiting)
            hass.services.async_register(
                "worker_test", "count", count, supports_response=SupportsResponse.ONLY
            )
            return True

        async def async_setup_entry(hass, entry):
            await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
            return True

        async def async_unload_entry(hass, entry):
            if entry.title == "Hangs in unload":
                await asyncio.Event().wait()
            return await hass.config_entries.async_unload_platforms(entry, ["sensor"])

        async def async_remove_entry(hass, entry):
            if entry.title == "Hangs in removal":
                await asyncio.Event().wait()
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "sensor.py": """
        from homeassistant.components.sensor import SensorEntity

        class Value(SensorEntity):
            _attr_should_poll = False
            _attr_native_value = 1
            _attr_name = "Value"

        async def async_setup_entry(hass, entry, async_add_entities):
            async_add_entities([Value()])
    """,
}


async def _setup_entry(hass: HomeAssistant, title: str) -> MockConfigEntry:
    entry = MockConfigEntry(domain=WORKER_DOMAIN, title=title)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async with asyncio.timeout(10):
        while not (
            hass.states.get("sensor.value")
            and hass.services.has_service(WORKER_DOMAIN, "count")
        ):
            await asyncio.sleep(0.02)
    return entry


async def test_hanging_actions_do_not_block_worker(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """Other actions and reloads still work while many actions hang."""
    await start_worker(FILES)
    entry = await _setup_entry(hass, "Works")
    hanging = [
        asyncio.create_task(
            hass.services.async_call(WORKER_DOMAIN, "wait", blocking=True)
        )
        for _ in range(40)
    ]
    try:
        async with asyncio.timeout(10):
            while await hass.services.async_call(
                WORKER_DOMAIN, "count", blocking=True, return_response=True
            ) != {"waiting": 40}:
                await asyncio.sleep(0.02)
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.services.async_call(WORKER_DOMAIN, "stop_waiting", blocking=True)
            await asyncio.gather(*hanging)
    finally:
        for task in hanging:
            task.cancel()


@pytest.mark.parametrize("title", ["Hangs in unload", "Hangs in removal"])
async def test_hanging_cleanup_does_not_block_deletion(
    hass: HomeAssistant, start_worker: StartWorker, title: str
) -> None:
    """An entry can be deleted, and the worker keeps serving other entries."""
    await start_worker(FILES)
    entry = await _setup_entry(hass, title)
    with patch("homeassistant.components.sandbox.router.CLEANUP_TIMEOUT", 0.5):
        async with asyncio.timeout(10):
            await hass.config_entries.async_remove(entry.entry_id)
    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    assert hass.states.get("sensor.value") is None

    other = await _setup_entry(hass, "Works")
    assert other.state is ConfigEntryState.LOADED
