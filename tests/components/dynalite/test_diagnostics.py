"""Test Dynalite diagnostics."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components import dynalite
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics include the config, connection state and entities."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        entry_id="network1",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 12345,
            "area": {
                "1": {
                    "name": "Kitchen",
                    "nodefault": True,
                    "channel": {"1": {"name": "Downlight", "type": "light"}},
                },
                "2": {"name": "Fan", "template": "room"},
            },
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == snapshot(
        exclude=props("last_changed", "last_reported", "last_updated")
    )


async def test_diagnostics_setup_failed(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test diagnostics are available when the bridge could not be set up."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=False,
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    assert await get_diagnostics_for_config_entry(hass, hass_client, entry) == {
        "config": {CONF_HOST: "**REDACTED**", CONF_PORT: 12345},
        "connected": False,
        "entities": [],
    }


async def test_diagnostics_unloaded(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test diagnostics are available after the entry is unloaded."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diagnostics["connected"] is False


@pytest.mark.parametrize("connected", [True, False])
async def test_diagnostics_connected(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, connected: bool
) -> None:
    """Test diagnostics report whether the gateway is connected."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    entry.runtime_data.dynalite_devices.connected = connected

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diagnostics["connected"] is connected


async def test_diagnostics_failed_unload(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test diagnostics report the connection that a failed unload leaves open."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    entry.runtime_data.dynalite_devices.connected = True
    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=HomeAssistantError,
    ):
        assert not await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.FAILED_UNLOAD

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diagnostics["connected"] is True
