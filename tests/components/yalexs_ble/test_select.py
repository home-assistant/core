"""Test Yale Access Bluetooth auto-lock controls."""

from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock

from yalexs_ble.const import AutoLockMode, AutoLockState

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

MODE = "select.mock_title_auto_lock_when"
TIMER = "select.mock_title_auto_lock_timing"
RELOCK = "select.mock_title_re_lock_timing"


def _notify(lock: MagicMock, mode: AutoLockMode, duration: int) -> None:
    """Publish a new auto-lock setting."""
    lock.lock_state.auto_lock = AutoLockState(mode, duration)
    for registration in lock.register_callback.call_args_list:
        registration.args[0](lock.lock_state, lock.lock_info, lock.connection_info)


async def test_auto_lock(
    hass: HomeAssistant, mock_lock: MagicMock, setup_lock: Callable[[], Awaitable[None]]
) -> None:
    """Only allow changes to the active timer."""
    mock_lock.auto_lock_durations = [0, 10, 60, 90]
    mock_lock.register_activity_callback.return_value = lambda: None
    await setup_lock()

    for entity_id in (MODE, TIMER, RELOCK):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    _notify(mock_lock, AutoLockMode.INSTANT, 60)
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
    mock_lock.set_auto_lock_duration.assert_not_awaited()
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": MODE, "option": "on_timer"},
        blocking=True,
    )
    mock_lock.set_auto_lock_mode.assert_awaited_once_with(AutoLockMode.TIMER)

    _notify(mock_lock, AutoLockMode.TIMER, 90)
    assert hass.states.get(MODE).state == "on_timer"
    assert hass.states.get(TIMER).state == "1_min_30_s"
    assert hass.states.get(RELOCK).state == STATE_UNAVAILABLE
    await hass.services.async_call(
        "select", "select_option", {"entity_id": TIMER, "option": "10_s"}, blocking=True
    )
    mock_lock.set_auto_lock_duration.assert_awaited_once_with(10)

    _notify(mock_lock, AutoLockMode.OFF, 0)
    for entity_id in (MODE, TIMER, RELOCK):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
