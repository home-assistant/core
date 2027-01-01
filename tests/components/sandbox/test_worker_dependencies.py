"""Dependencies that the worker sets up for an integration, with real workers."""

import asyncio
from pathlib import Path

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import WORKER_DOMAIN, StartWorker

CONFIG_FLOW = """
    from homeassistant.config_entries import ConfigFlow

    class Flow(ConfigFlow, domain="worker_test"):
        pass
"""


@pytest.mark.parametrize("dependency", ["network", "zeroconf", "ssdp"])
async def test_dependency_loads_without_server(
    hass: HomeAssistant, start_worker: StartWorker, dependency: str
) -> None:
    """Dependencies load with defaults, and no HTTP server starts for them."""
    await start_worker(
        {
            "__init__.py": f"""
                from homeassistant.exceptions import ConfigEntryError
                from homeassistant.setup import async_setup_component

                async def async_setup_entry(hass, entry):
                    if not await async_setup_component(hass, "{dependency}", {{}}):
                        raise ConfigEntryError("dependency failed")
                    http = getattr(hass, "http", None)
                    if hass.config.api or (http and (http.runner or http._server)):
                        raise ConfigEntryError("server started")
                    return True

                async def async_unload_entry(hass, entry):
                    return True
            """,
            "config_flow.py": CONFIG_FLOW,
        }
    )
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert (entry.state, entry.reason) == (ConfigEntryState.LOADED, None)
    storage = Path(hass.config.path(".storage"))
    assert not (storage / "core.network").exists()
    assert not (storage / "http").exists()


@pytest.mark.parametrize(
    ("platform", "entity"),
    [
        ("media_player", "MediaPlayerEntity"),
        ("calendar", "CalendarEntity"),
        ("device_tracker", "ScannerEntity"),
    ],
)
async def test_platform_with_dependencies(
    hass: HomeAssistant, start_worker: StartWorker, platform: str, entity: str
) -> None:
    """Platforms that need http or zone provide their entities."""
    await start_worker(
        {
            "__init__.py": f"""
                async def async_setup_entry(hass, entry):
                    await hass.config_entries.async_forward_entry_setups(
                        entry, ["{platform}"]
                    )
                    return True

                async def async_unload_entry(hass, entry):
                    return await hass.config_entries.async_unload_platforms(
                        entry, ["{platform}"]
                    )
            """,
            "config_flow.py": CONFIG_FLOW,
            f"{platform}.py": f"""
                from homeassistant.components.{platform} import {entity}

                class Test({entity}):
                    _attr_name = "Test"
                    _attr_unique_id = "test"
                    _attr_should_poll = False
                    event = None
                    is_connected = True

                async def async_setup_entry(hass, entry, async_add_entities):
                    async_add_entities([Test()])
            """,
        }
    )
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async with asyncio.timeout(15):
        while hass.states.get(f"{platform}.test") is None:
            await asyncio.sleep(0.02)
