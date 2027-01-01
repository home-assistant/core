"""Entities and devices that are disabled, with real workers."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        from homeassistant.core import SupportsResponse
        from homeassistant.helpers import device_registry as dr

        async def async_setup(hass, config):
            async def report(call):
                devices = dr.async_get(hass).async_get_devices(
                    identifiers={("worker_test", "one")}
                )
                return {
                    "entity_ids": sorted(hass.states.async_entity_ids("sensor")),
                    "device_disabled": devices[0].disabled,
                }

            hass.services.async_register(
                "worker_test",
                "report",
                report,
                supports_response=SupportsResponse.ONLY,
            )
            return True

        async def async_setup_entry(hass, entry):
            await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
            return True

        async def async_unload_entry(hass, entry):
            return await hass.config_entries.async_unload_platforms(entry, ["sensor"])
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
    "sensor.py": """
        from homeassistant.components.sensor import SensorEntity

        class Value(SensorEntity):
            _attr_has_entity_name = True
            _attr_native_value = 1
            _attr_should_poll = False

            def __init__(self, name, device, enabled=True):
                self._attr_name = name
                self._attr_unique_id = name
                self._attr_entity_registry_enabled_default = enabled
                self._attr_device_info = {
                    "identifiers": {("worker_test", device)}, "name": device
                }

        async def async_setup_entry(hass, entry, async_add_entities):
            async_add_entities(
                [
                    Value("power", "one"),
                    Value("signal", "one", enabled=False),
                    Value("power 2", "two"),
                ]
            )
    """,
}

POWER = "sensor.one_power"
SIGNAL = "sensor.one_signal"
POWER_2 = "sensor.two_power_2"


async def _wait_for(hass: HomeAssistant, *expected: str, disabled: bool) -> None:
    """Wait until host and worker run exactly the expected entities."""
    report: dict[str, Any] | None = None
    async with asyncio.timeout(15):
        while report != {
            "entity_ids": sorted(expected),
            "device_disabled": disabled,
        } or {
            state.entity_id
            for state in hass.states.async_all("sensor")
            if state.state == "1"
        } != set(expected):
            await asyncio.sleep(0.02)
            if hass.services.has_service(WORKER_DOMAIN, "report"):
                report = await hass.services.async_call(
                    WORKER_DOMAIN, "report", blocking=True, return_response=True
                )


async def _reload_after_enabling(hass: HomeAssistant) -> None:
    await hass.async_block_till_done()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1)
    )
    await hass.async_block_till_done()


@pytest.fixture
async def entry(hass: HomeAssistant, start_worker: StartWorker) -> MockConfigEntry:
    """Set up an entry with three entities, of which one is disabled by default."""
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, title="Works")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _wait_for(hass, POWER, POWER_2, disabled=False)
    return entry


async def test_disabled_by_default(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> None:
    """The user sees an entity that the integration disables, and can enable it."""
    async with asyncio.timeout(10):
        while (signal := entity_registry.async_get(SIGNAL)) is None:
            await asyncio.sleep(0.02)
    assert signal.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert signal.config_entry_id == entry.entry_id
    assert signal.device_id == entity_registry.async_get(POWER).device_id
    assert signal.original_name == "signal"

    entity_registry.async_update_entity(SIGNAL, disabled_by=None)
    await _reload_after_enabling(hass)
    await _wait_for(hass, POWER, SIGNAL, POWER_2, disabled=False)


@pytest.mark.parametrize("restart", [False, True])
async def test_disable_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    restart: bool,
) -> None:
    """A disabled entity stops in the worker, also after the worker restarts."""
    entity_registry.async_update_entity(
        POWER, new_entity_id="sensor.renamed", disabled_by=er.RegistryEntryDisabler.USER
    )
    await _wait_for(hass, POWER_2, disabled=False)

    if restart:
        await _restart_worker(hass, entry)
        await _wait_for(hass, POWER_2, disabled=False)

    entity_registry.async_update_entity("sensor.renamed", disabled_by=None)
    await _reload_after_enabling(hass)
    async with asyncio.timeout(10):
        while (
            state := hass.states.get("sensor.renamed")
        ) is None or state.state != "1":
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("restart", [False, True])
async def test_disable_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    restart: bool,
) -> None:
    """A disabled device stops its entities in the worker until it is enabled."""
    device_id = entity_registry.async_get(POWER).device_id
    device_registry.async_update_device(
        device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await _wait_for(hass, POWER_2, disabled=True)

    if restart:
        await _restart_worker(hass, entry)
        await _wait_for(hass, POWER_2, disabled=True)

    device_registry.async_update_device(device_id, disabled_by=None)
    await _reload_after_enabling(hass)
    await _wait_for(hass, POWER, POWER_2, disabled=False)
    signal = entity_registry.async_get(SIGNAL)
    assert signal.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def _restart_worker(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    process = hass.config_entries.router._manager.get("built-in")
    pid = process.pid
    process._process.kill()
    async with asyncio.timeout(15):
        while process.pid in (None, pid) or process.state != "running":
            await asyncio.sleep(0.02)
        while hass.services.has_service(WORKER_DOMAIN, "report") is False or (
            entry.state is not ConfigEntryState.LOADED
        ):
            await asyncio.sleep(0.02)
