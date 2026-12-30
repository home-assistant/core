"""Test the Insteon diagnostics."""

from unittest.mock import patch

from pyinsteon.address import Address
from pyinsteon.device_types.ipdb import IPDB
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
from homeassistant.const import CONF_DEVICE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import MOCK_USER_INPUT_HUB_V2, MOCK_USER_INPUT_PLM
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

        # An I/O Linc whose settings haven't been read yet
        io_linc = IPDB()[0x07, 0x00].deviceclass(Address("44.44.44"), 0x07, 0x00, 0)
        insteon.devices._devices[io_linc.address] = io_linc
        io_linc_device = device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, "44.44.44")},
        )
        io_linc_diagnostics = await get_diagnostics_for_device(
            hass, hass_client, config_entry, io_linc_device
        )
        assert io_linc_diagnostics["configuration"] == {
            "program_lock_on": None,
            "blink_on_tx_on": None,
            "x10_off": None,
            "sense_sends_off": None,
            "momentary_delay": None,
            "relay_mode": None,
        }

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


async def test_diagnostics_redacts_plm_device(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test a PLM's network address is redacted."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_USER_INPUT_PLM, CONF_DEVICE: "socket://192.0.2.10:1234"},
    )
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_successful_connection),
        patch.object(insteon, "async_close"),
        patch.object(insteon, "devices", new=MockDevices()),
        patch(
            "homeassistant.components.insteon.diagnostics.devices", new=insteon.devices
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        diagnostics = await get_diagnostics_for_config_entry(
            hass, hass_client, config_entry
        )

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    assert diagnostics["entry_data"] == {CONF_DEVICE: "**REDACTED**"}
