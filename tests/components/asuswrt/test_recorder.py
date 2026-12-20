"""Tests for the AsusWrt recorder platform."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.asuswrt.const import DOMAIN
from homeassistant.components.asuswrt.recorder import (
    LEGACY_UNIT_DEVICES,
    async_custom_equivalent_units,
)
from homeassistant.core import HomeAssistant

from .common import CONFIG_DATA_TELNET, ROUTER_MAC_ADDR


@pytest.mark.usefixtures("recorder_mock", "connect_legacy")
async def test_custom_equivalent_units(hass: HomeAssistant) -> None:
    """Test the legacy devices unit maps to the translated unit."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_TELNET, unique_id=ROUTER_MAC_ADDR
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert async_custom_equivalent_units(hass) == {
        "sensor.myrouter_asuswrt_com_devices_connected": {
            LEGACY_UNIT_DEVICES: "devices"
        }
    }
