"""Stored data of integrations that enter the sandbox, with real workers."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sandbox.store import STORE_MAX_VALUE_BYTES
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import WORKER_DOMAIN, StartWorker

# The slash puts the file in a subfolder, as KNX does.
KEY = "worker_test/data.json"

FILES = {
    "__init__.py": """
        from homeassistant.core import SupportsResponse
        from homeassistant.helpers.storage import Store

        class MigratingStore(Store):
            async def _async_migrate_func(self, major, minor, data):
                return {**data, "migrated": True}

        def data_store(hass):
            return MigratingStore(hass, 2, "worker_test/data.json")

        async def async_setup_entry(hass, entry):
            data = await data_store(hass).async_load() or {"count": 0}
            data["count"] += 1
            await data_store(hass).async_save(data)
            return True

        async def async_unload_entry(hass, entry):
            return True

        async def async_remove_entry(hass, entry):
            await data_store(hass).async_remove()
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow

        class Flow(ConfigFlow, domain="worker_test"):
            pass
    """,
}


@pytest.fixture
def original(hass: HomeAssistant) -> Path:
    """Return the path where the integration stored its data on the host."""
    path = Path(hass.config.path(".storage", KEY))
    path.parent.mkdir(parents=True)
    return path


@pytest.fixture
def stored(hass: HomeAssistant) -> Path:
    """Return the path where the host keeps the data of the worker."""
    return Path(hass.config.path(".storage/sandbox/built-in", KEY))


def _envelope(data: dict[str, Any]) -> str:
    return json.dumps({"version": 1, "minor_version": 1, "key": KEY, "data": data})


def _read_data(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text("utf-8"))["data"]


async def test_entry_keeps_stored_data(
    hass: HomeAssistant, start_worker: StartWorker, original: Path, stored: Path
) -> None:
    """Data comes in once, and does not return after the entry is deleted."""
    original.write_text(_envelope({"count": 5}), "utf-8")
    data = await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert _read_data(stored) == {"count": 6, "migrated": True}
    assert _read_data(original) == {"count": 5}

    # A new worker continues with the copy instead of the original.
    worker = data.manager.get("built-in")
    assert worker is not None
    worker._process.kill()
    async with asyncio.timeout(15):
        while _read_data(stored)["count"] != 7:
            await asyncio.sleep(0.02)
        while entry.state is not ConfigEntryState.LOADED:
            await asyncio.sleep(0.02)

    await hass.config_entries.async_remove(entry.entry_id)
    assert json.loads(stored.read_text("utf-8")) == {}
    assert _read_data(original) == {"count": 5}

    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert _read_data(stored) == {"count": 1}


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_envelope({"blob": "x" * STORE_MAX_VALUE_BYTES}), id="too-large"),
        pytest.param("{", id="corrupt"),
    ],
)
async def test_failed_copy_fails_setup(
    hass: HomeAssistant,
    start_worker: StartWorker,
    original: Path,
    stored: Path,
    content: str,
) -> None:
    """An integration does not start empty when its data cannot come in."""
    original.write_text(content, "utf-8")
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not stored.exists()
    assert original.read_text("utf-8") == content
