"""Tests for the refoss sensor platform."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from refoss_ha.controller.electricity import ElectricityXMix

from homeassistant.components.refoss.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import FakeDiscovery, build_device_mock

ENERGY_ENTITY = "sensor.em06_a1_this_month_energy"
POWER_ENTITY = "sensor.em06_a1_power"


def build_em06_mock(status: dict[int, dict[str, Any]]) -> Mock:
    """Build a mocked EM06 that reads its values from status."""
    device_info = build_device_mock(name="em06")
    device_info.device_type = "em06"
    device_info.channels = list(status)
    device = Mock(
        spec=ElectricityXMix,
        device_info=device_info,
        uuid=device_info.uuid,
        dev_name="em06",
        device_type="em06",
        fmware_version="2.3.11",
        hdware_version="2.0.0",
        inner_ip=device_info.inner_ip,
        mac=device_info.mac,
        channels=list(status),
        async_handle_update=AsyncMock(),
    )
    device.get_value.side_effect = lambda channel, subkey: status[channel].get(subkey)
    return device


def channel_status(voltage: int, power: int, energy: int) -> dict[str, Any]:
    """Return one channel's status as the device reports it."""
    return {
        "voltage": voltage,
        "power": power,
        "current": 0 if voltage == 0 else 260,
        "factor": 0 if voltage == 0 else 0.93,
        "mConsume": energy,
    }


async def test_reboot_frame_is_unavailable(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the all-zero frame sent after a device reboot is not used."""
    status = {
        channel: channel_status(voltage=230000, power=60000, energy=10834)
        for channel in range(1, 7)
    }
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.refoss.util.Discovery",
            return_value=FakeDiscovery(),
        ),
        patch(
            "homeassistant.components.refoss.bridge.async_build_base_device",
            return_value=build_em06_mock(status),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(ENERGY_ENTITY).state == "10834"
    assert hass.states.get(POWER_ENTITY).state == "60.0"

    # The device rebooted: its first frame has every value at 0
    for channel in status:
        status[channel] = channel_status(voltage=0, power=0, energy=0)
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENERGY_ENTITY).state == STATE_UNAVAILABLE
    assert hass.states.get(POWER_ENTITY).state == STATE_UNAVAILABLE

    # The next frame has real readings again
    for channel in status:
        status[channel] = channel_status(voltage=230000, power=60000, energy=10835)
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENERGY_ENTITY).state == "10835"
    assert hass.states.get(POWER_ENTITY).state == "60.0"


async def test_one_dead_channel_stays_available(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a channel without voltage is still reported when others have it."""
    status = {
        channel: channel_status(voltage=230000, power=60000, energy=10834)
        for channel in range(1, 7)
    }
    status[1] = channel_status(voltage=0, power=0, energy=500)
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.refoss.util.Discovery",
            return_value=FakeDiscovery(),
        ),
        patch(
            "homeassistant.components.refoss.bridge.async_build_base_device",
            return_value=build_em06_mock(status),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(ENERGY_ENTITY).state == "500"
    assert hass.states.get(POWER_ENTITY).state == "0.0"
