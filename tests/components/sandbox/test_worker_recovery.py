"""Recovery of frozen and failed workers, with real processes."""

import asyncio
import os
import signal

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sandbox.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .conftest import WORKER_DOMAIN, StartWorker

ENTITY_ID = "sensor.counter"
ISSUE_ID = "worker_failed_built-in"

FILES = {
    "__init__.py": """
        async def async_setup_entry(hass, entry):
            await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])

        async def async_unload_entry(hass, entry):
            await hass.config_entries.async_unload_platforms_or_raise(entry, ["sensor"])
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "sensor.py": """
        from homeassistant.components.sensor import SensorEntity

        class Counter(SensorEntity):
            _attr_should_poll = False
            _attr_native_value = 1

            def __init__(self, entry):
                self._attr_name = entry.title
                self._attr_unique_id = entry.title

        async def async_setup_entry(hass, entry, async_add_entities):
            async_add_entities([Counter(entry)])
    """,
}


async def _wait_for_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    async with asyncio.timeout(15):
        while (state := hass.states.get(entity_id)) is None or state.state != expected:
            await asyncio.sleep(0.02)


async def test_frozen_worker_is_replaced(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A worker that stops answering pings is killed and its entry reloads."""
    data = await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, title="Counter")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for_state(hass, ENTITY_ID, "1")
    process = data.manager.get("built-in")
    frozen_pid = process.pid

    os.kill(frozen_pid, signal.SIGSTOP)

    await _wait_for_state(hass, ENTITY_ID, STATE_UNAVAILABLE)
    await _wait_for_state(hass, ENTITY_ID, "1")
    # The entity can appear before the reload has finished.
    async with entry.setup_lock:
        pass
    assert process.pid != frozen_pid
    assert entry.state is ConfigEntryState.LOADED


async def test_entities_return_after_reload(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A running worker registers its entities again after each reload."""
    data = await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, title="Counter")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for_state(hass, ENTITY_ID, "1")
    pid = data.manager.get("built-in").pid

    for _ in range(3):
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _wait_for_state(hass, ENTITY_ID, "1")
    assert data.manager.get("built-in").pid == pid


async def test_failed_worker_recovers_on_reload(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, start_worker: StartWorker
) -> None:
    """A failed worker raises an issue; one reload brings back every entry."""
    data = await start_worker(FILES)
    entries = [
        MockConfigEntry(domain=WORKER_DOMAIN, title=title)
        for title in ("Counter", "Other")
    ]
    for entry in entries:
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for_state(hass, "sensor.other", "1")

    process = data.manager.get("built-in")
    async with asyncio.timeout(20):
        while process.state != "failed":
            if process.pid is not None:
                os.kill(process.pid, signal.SIGKILL)
            await asyncio.sleep(0.02)
    await hass.async_block_till_done()
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_placeholders == {"integrations": WORKER_DOMAIN}
    assert hass.states.get("sensor.other").state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_reload(entries[0].entry_id)

    await _wait_for_state(hass, ENTITY_ID, "1")
    await _wait_for_state(hass, "sensor.other", "1")
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None
