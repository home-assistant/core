"""Test the Insteon diagnostics."""

from unittest.mock import patch

from pyinsteon.managers.device_health import get_health
from pyinsteon.managers.utils import create_x10_device
from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import insteon
from homeassistant.components.insteon.const import DOMAIN
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import MOCK_USER_INPUT_HUB_V2
from .mock_devices import MockDevices


async def mock_successful_connection(*args, **kwargs):
    """Return a successful connection."""
    return True


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the config entry and device diagnostics."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_HUB_V2)
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_successful_connection),
        patch.object(insteon, "async_close"),
        patch.object(insteon, "devices", new=MockDevices()),
        patch(
            "homeassistant.components.insteon.diagnostics.devices", new=insteon.devices
        ),
        # 2026-12-30T18:00:00+00:00
        patch.object(get_health("33.33.33"), "last_heard", 1798653600.0),
        patch.object(get_health("33.33.33"), "consecutive_failures", 2),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        insteon.devices.fill_aldb(
            "33.33.33",
            await async_load_json_object_fixture(hass, "aldb_data.json", DOMAIN),
        )
        insteon.devices.fill_properties(
            "33.33.33",
            await async_load_json_object_fixture(hass, "kpl_properties.json", DOMAIN),
        )
        # pyinsteon keeps no health for X10 devices
        x10_device = create_x10_device("a", 1, "dimmable")
        insteon.devices._devices[x10_device.address] = x10_device

        assert (
            await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
            == snapshot
        )

        device = device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, "33.33.33")},
        )
        assert (
            await get_diagnostics_for_device(hass, hass_client, config_entry, device)
            == snapshot
        )

        # A device Home Assistant knows of that pyinsteon no longer has
        gone = device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, "99.99.99")},
        )
        assert await get_diagnostics_for_device(
            hass, hass_client, config_entry, gone
        ) == {"address": "99.99.99", "found": False}

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
