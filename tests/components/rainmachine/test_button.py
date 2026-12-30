"""Test RainMachine buttons."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from regenmaschine.errors import RainMachineError, UnknownAPICallError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


async def test_buttons(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    client: AsyncMock,
) -> None:
    """Test buttons."""
    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.BUTTON]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("patch_rainmachine")
@pytest.mark.parametrize(
    "queue_error",
    [
        pytest.param(UnknownAPICallError, id="unsupported"),
        pytest.param(TimeoutError, id="timeout"),
    ],
)
async def test_reboot_with_unavailable_queue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    queue_error: type[Exception],
) -> None:
    """A queue fallback must not restore availability during a reboot."""
    controller.watering.queue.side_effect = queue_error
    with patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    button = "button.12345_restart"
    await hass.services.async_call(
        BUTTON_DOMAIN, ButtonService.PRESS, {TargetKey.ENTITY_ID: button}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(button).state == STATE_UNAVAILABLE

    controller.machine.get_firmware_update_status.side_effect = RainMachineError
    controller.programs.all.side_effect = RainMachineError
    controller.zones.all.side_effect = RainMachineError
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    assert hass.states.get(button).state == STATE_UNAVAILABLE

    controller.zones.all.side_effect = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=32))
    await hass.async_block_till_done()
    assert hass.states.get(button).state != STATE_UNAVAILABLE
