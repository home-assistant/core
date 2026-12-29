"""Stored data of integrations that enter the sandbox, with real workers."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sandbox.store import STORE_MAX_VALUE_BYTES
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import WORKER_DOMAIN, StartWorker

# The slash puts the file in a subfolder, as KNX does.
KEY = "worker_test/data.json"

FILES = {
    "__init__.py": """
        from homeassistant.helpers.storage import Store

        class MigratingStore(Store):
            async def _async_migrate_func(self, major, minor, data):
                return {**data, "migrated": True}

        def data_store(hass, entry):
            return MigratingStore(hass, 2, "worker_test/data.json", owner=entry)

        async def async_setup_entry(hass, entry):
            data = await data_store(hass, entry).async_load() or {"count": 0}
            data["count"] += 1
            await data_store(hass, entry).async_save(data)
            return True

        async def async_unload_entry(hass, entry):
            return True

        async def async_remove_entry(hass, entry):
            await data_store(hass, entry).async_remove()
    """,
    "config_flow.py": """
        from homeassistant.config_entries import ConfigFlow
        from homeassistant.helpers.storage import Store

        class Flow(ConfigFlow, domain="worker_test"):
            async def async_step_user(self, user_input=None):
                store = Store(self.hass, 1, "worker_test/data.json", owner="worker_test")
                await store.async_save({"setup": True})
                return self.async_show_form(step_id="user")
    """,
}


@pytest.fixture
def original(hass: HomeAssistant) -> Path:
    """Return the path where the integration stored its data on the host."""
    path = Path(hass.config.path(".storage", KEY))
    path.parent.mkdir(parents=True)
    return path


def _envelope(data: dict[str, Any]) -> str:
    return json.dumps(
        {
            "version": 1,
            "minor_version": 1,
            "key": KEY,
            "owner": {"domain": WORKER_DOMAIN, "entry_id": "first"},
            "data": data,
        }
    )


def _read_data(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text("utf-8"))["data"]


async def test_first_flow_store_access(
    hass: HomeAssistant, start_worker: StartWorker, original: Path
) -> None:
    """A domain without entries only has access during its config flow."""
    data = await start_worker(FILES)
    result = await hass.config_entries.flow.async_init(
        WORKER_DOMAIN, context={"source": SOURCE_USER}
    )
    assert _read_data(original) == {"setup": True}
    hass.config_entries.flow.async_abort(result["flow_id"])
    with pytest.raises(HomeAssistantError, match="owner not assigned"):
        await data.bridges["built-in"].stores.async_remove(
            KEY, {"domain": WORKER_DOMAIN}
        )
    assert original.exists()


async def test_entry_keeps_stored_data(
    hass: HomeAssistant, start_worker: StartWorker, original: Path
) -> None:
    """Migrate, restart and remove using only the integration's normal file."""
    original.write_text(_envelope({"count": 5}), "utf-8")
    data = await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, entry_id="first")
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert _read_data(original) == {"count": 6, "migrated": True}
    assert json.loads(original.read_text())["owner"] == {
        "domain": WORKER_DOMAIN,
        "entry_id": "first",
    }

    worker = data.manager.get("built-in")
    assert worker is not None
    worker._process.kill()
    async with asyncio.timeout(15):
        while _read_data(original)["count"] != 7:
            await asyncio.sleep(0.02)
        while entry.state is not ConfigEntryState.LOADED:
            await asyncio.sleep(0.02)

    await hass.config_entries.async_remove(entry.entry_id)
    assert not original.exists()

    entry = MockConfigEntry(domain=WORKER_DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert _read_data(original) == {"count": 1}


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_envelope({"blob": "x" * STORE_MAX_VALUE_BYTES}), id="too-large"),
        pytest.param("{", id="corrupt"),
    ],
)
async def test_failed_load_fails_setup(
    hass: HomeAssistant,
    start_worker: StartWorker,
    original: Path,
    content: str,
) -> None:
    """An integration cannot start empty and overwrite unreadable host data."""
    original.write_text(content, "utf-8")
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, entry_id="first")
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert original.read_text("utf-8") == content
