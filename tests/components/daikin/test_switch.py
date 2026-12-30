"""Tests for Daikin switches."""

from unittest.mock import Mock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import CONF_HOST, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import ZoneDevice, configure_zone_device


async def test_switches(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    zone_device: ZoneDevice,
) -> None:
    """Test the zone, streamer and power switches."""
    zone_device.support_advanced_modes = True
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=zone_device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: zone_device.mac},
    )
    config_entry.add_to_hass(hass)

    with patch("homeassistant.components.daikin.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("unique_id_suffix", "service", "method", "args"),
    [
        pytest.param(
            "zone0",
            SwitchService.TURN_ON,
            "set_zone",
            (0, "zone_onoff", "1"),
            id="zone-turn-on",
        ),
        pytest.param(
            "zone0",
            SwitchService.TURN_OFF,
            "set_zone",
            (0, "zone_onoff", "0"),
            id="zone-turn-off",
        ),
        pytest.param(
            "zone1",
            SwitchService.TURN_ON,
            "set_zone",
            (1, "zone_onoff", "1"),
            id="second-zone-turn-on",
        ),
        pytest.param(
            "zone1",
            SwitchService.TURN_OFF,
            "set_zone",
            (1, "zone_onoff", "0"),
            id="second-zone-turn-off",
        ),
        pytest.param(
            "streamer",
            SwitchService.TURN_ON,
            "set_streamer",
            ("on",),
            id="streamer-turn-on",
        ),
        pytest.param(
            "streamer",
            SwitchService.TURN_OFF,
            "set_streamer",
            ("off",),
            id="streamer-turn-off",
        ),
        pytest.param(
            "toggle",
            SwitchService.TURN_ON,
            "set",
            ({},),
            id="power-turn-on",
        ),
        pytest.param(
            "toggle",
            SwitchService.TURN_OFF,
            "set",
            ({"mode": "off"},),
            id="power-turn-off",
        ),
    ],
)
async def test_switch_commands(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    unique_id_suffix: str,
    service: str,
    method: str,
    args: tuple[int | str | dict[str, str], ...],
) -> None:
    """Test switch commands are sent to the device, which is then polled."""
    configure_zone_device(zone_device, zones=[["Living", "1", 22], ["Office", "0", 21]])
    zone_device.support_advanced_modes = True
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=zone_device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: zone_device.mac},
    )
    config_entry.add_to_hass(hass)

    with patch("homeassistant.components.daikin.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, f"{zone_device.mac}-{unique_id_suffix}"
    )
    assert entity_id is not None
    zone_device.update_status.reset_mock()
    device_calls = Mock()
    device_calls.attach_mock(getattr(zone_device, method), "command")
    device_calls.attach_mock(zone_device.update_status, "update_status")

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert device_calls.mock_calls == [call.command(*args), call.update_status()]
    # A call that is not awaited would be recorded as well
    getattr(zone_device, method).assert_awaited_once_with(*args)
    zone_device.update_status.assert_awaited_once()
