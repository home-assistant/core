"""Config entry lifecycle with real workers."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .conftest import WORKER_DOMAIN, StartWorker

FILES = {
    "__init__.py": """
        from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

        async def async_setup_entry(hass, entry):
            attempts = hass.data["attempts"] = hass.data.get("attempts", 0) + 1
            if entry.data["fail"] == "error":
                raise ConfigEntryError(
                    "Bad host",
                    translation_domain="worker_test",
                    translation_key="bad_host",
                    translation_placeholders={"host": "example"},
                )
            if entry.data["fail"] == "offline" and attempts == 1:
                raise ConfigEntryNotReady("Device offline", retry_after=300)

        async def async_unload_entry(hass, entry):
            pass

        async def async_remove_config_entry_device(hass, entry, device):
            return True
    """,
    "config_flow.py": """
        from homeassistant.config_entries import (
            ConfigFlow, ConfigSubentryFlow, OptionsFlow
        )

        class DeviceFlow(ConfigSubentryFlow):
            async def async_step_reconfigure(self, user_input=None):
                pass

        class Options(OptionsFlow):
            pass

        class Flow(ConfigFlow, domain="worker_test"):
            async def async_step_reconfigure(self, user_input=None):
                pass

            @staticmethod
            def async_get_options_flow(entry):
                return Options()

            @classmethod
            def async_get_supported_subentry_types(cls, entry):
                return {"device": DeviceFlow}
    """,
}


async def test_not_ready_retries_with_requested_delay(
    hass: HomeAssistant, start_worker: StartWorker, freezer: FrozenDateTimeFactory
) -> None:
    """An offline device retries on the host, and its flows are already offered."""
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, data={"fail": "offline"})
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason == "Device offline"
    assert entry.supports_options
    assert entry.supports_reconfigure
    assert entry.supports_unload
    assert entry.supports_remove_device
    assert entry.supported_subentry_types == {"device": {"supports_reconfigure": True}}

    freezer.tick(timedelta(seconds=290))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED


async def test_unload_stops_retry(
    hass: HomeAssistant, start_worker: StartWorker, freezer: FrozenDateTimeFactory
) -> None:
    """An entry that is unloaded while it waits for a retry stays unloaded."""
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, data={"fail": "offline"})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(seconds=305))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_error_keeps_translation(
    hass: HomeAssistant, start_worker: StartWorker
) -> None:
    """A permanent error reaches the host with its translated reason."""
    await start_worker(FILES)
    entry = MockConfigEntry(domain=WORKER_DOMAIN, data={"fail": "error"})
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == "Bad host"
    assert entry.error_reason_translation_domain == WORKER_DOMAIN
    assert entry.error_reason_translation_key == "bad_host"
    assert entry.error_reason_translation_placeholders == {"host": "example"}
