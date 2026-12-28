"""Test Yale Access Bluetooth auto-lock controls."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yalexs_ble import (
    ConnectionInfo,
    DoorStatus,
    LockInfo,
    LockState,
    LockStatus,
    PushLock,
)
from yalexs_ble.const import AutoLockMode, AutoLockState

from homeassistant.components.yalexs_ble.const import (
    CONF_KEY,
    CONF_LOCAL_NAME,
    CONF_SLOT,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from . import YALE_ACCESS_LOCK_DISCOVERY_INFO

SWITCH = "switch.mock_title_auto_lock_enabled"
MODE = "select.mock_title_auto_lock_when"
TIMER = "select.mock_title_auto_lock_timing"
RELOCK = "select.mock_title_re_lock_timing"


@pytest.fixture
async def lock(hass: HomeAssistant) -> MagicMock:
    """Set up a lock before its first auto-lock notification."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_LOCAL_NAME: YALE_ACCESS_LOCK_DISCOVERY_INFO.name,
            CONF_ADDRESS: YALE_ACCESS_LOCK_DISCOVERY_INFO.address,
            CONF_KEY: "2fd51b8621c6a139eaffbedcb846b60f",
            CONF_SLOT: 66,
        },
        unique_id=YALE_ACCESS_LOCK_DISCOVERY_INFO.address,
    )
    entry.add_to_hass(hass)

    push_lock = MagicMock(spec=PushLock)
    push_lock.address = YALE_ACCESS_LOCK_DISCOVERY_INFO.address
    push_lock.start = AsyncMock(return_value=MagicMock())
    push_lock.wait_for_first_update = AsyncMock()
    push_lock.lock_state = LockState(
        lock=LockStatus.LOCKED,
        door=DoorStatus.CLOSED,
        battery=None,
        auth=None,
        auto_lock=None,
        auto_lock_prev=None,
    )
    push_lock.lock_info = LockInfo(
        manufacturer="Yale/August", model="ASL-03", serial="M1012LU", firmware="2.0"
    )
    push_lock.connection_info = ConnectionInfo(rssi=-60)
    push_lock.register_callback = MagicMock(return_value=lambda: None)

    push_lock.auto_lock_durations = [0, 10, 60, 90]
    push_lock.auto_lock_prev = None
    push_lock.register_activity_callback.return_value = lambda: None
    with (
        patch("homeassistant.components.yalexs_ble.close_stale_connections_by_address"),
        patch("homeassistant.components.yalexs_ble.PushLock", return_value=push_lock),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    return push_lock


def _notify(lock: MagicMock, mode: AutoLockMode, duration: int) -> None:
    """Publish a new auto-lock setting."""
    lock.lock_state.auto_lock = AutoLockState(mode, duration)
    for registration in lock.register_callback.call_args_list:
        registration.args[0](lock.lock_state, lock.lock_info, lock.connection_info)


async def test_auto_lock(hass: HomeAssistant, lock: MagicMock) -> None:
    """Only allow changes to the active timer."""
    for entity_id in (SWITCH, MODE, TIMER, RELOCK):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    _notify(lock, AutoLockMode.INSTANT, 60)
    assert hass.states.get(SWITCH).state == "on"
    assert hass.states.get(MODE).state == "instant"
    assert hass.states.get(RELOCK).state == "1_min"
    assert hass.states.get(TIMER).state == STATE_UNAVAILABLE
    assert hass.states.get(RELOCK).attributes["options"] == [
        "10_s",
        "1_min",
        "1_min_30_s",
    ]
    await hass.services.async_call(
        "select", "select_option", {"entity_id": TIMER, "option": "10_s"}, blocking=True
    )
    lock.set_auto_lock_duration.assert_not_awaited()
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": MODE, "option": "on_timer"},
        blocking=True,
    )
    lock.set_auto_lock_mode.assert_awaited_once_with(AutoLockMode.TIMER)

    _notify(lock, AutoLockMode.TIMER, 90)
    assert hass.states.get(MODE).state == "on_timer"
    assert hass.states.get(TIMER).state == "1_min_30_s"
    assert hass.states.get(RELOCK).state == STATE_UNAVAILABLE
    await hass.services.async_call(
        "select", "select_option", {"entity_id": TIMER, "option": "10_s"}, blocking=True
    )
    lock.set_auto_lock_duration.assert_awaited_once_with(10)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    lock.set_auto_lock_mode.assert_awaited_with(AutoLockMode.OFF)


@pytest.mark.parametrize(
    ("previous", "expected"),
    [
        (None, AutoLockMode.INSTANT),
        (AutoLockState(AutoLockMode.TIMER, 60), AutoLockMode.TIMER),
    ],
)
async def test_enable(
    hass: HomeAssistant,
    lock: MagicMock,
    previous: AutoLockState | None,
    expected: AutoLockMode,
) -> None:
    """Restore the previous mode when available."""
    _notify(lock, AutoLockMode.OFF, 0)
    lock.auto_lock_prev = previous
    assert hass.states.get(SWITCH).state == "off"
    for entity_id in (MODE, TIMER, RELOCK):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    lock.set_auto_lock_mode.assert_awaited_once_with(expected)
