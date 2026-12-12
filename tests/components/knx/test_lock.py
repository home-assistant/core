"""Test KNX lock."""

from unittest.mock import patch

from homeassistant.components.knx.const import (
    CONF_RESPOND_TO_READ,
    CONF_STATE_ADDRESS,
    KNX_ADDRESS,
)
from homeassistant.components.knx.schema import LockSchema
from homeassistant.components.lock import LockState
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, State

from .conftest import KNXTestKit


async def test_lock_simple(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test simple KNX lock."""
    await knx.setup_integration(
        {
            LockSchema.PLATFORM: {
                CONF_NAME: "test",
                KNX_ADDRESS: "1/2/3",
            }
        }
    )
    assert len(hass.states.async_all(LockSchema.PLATFORM)) == 1

    # lock device
    await hass.services.async_call(
        "lock", "lock", {"entity_id": "lock.test"}, blocking=True
    )
    await knx.assert_write("1/2/3", True)

    # unlock device
    await hass.services.async_call(
        "lock", "unlock", {"entity_id": "lock.test"}, blocking=True
    )
    await knx.assert_write("1/2/3", False)

    # receive ON telegram
    await knx.receive_write("1/2/3", True)
    state = hass.states.get("lock.test")
    assert state.state is LockState.LOCKED

    # receive OFF telegram
    await knx.receive_write("1/2/3", False)
    state = hass.states.get("lock.test")
    assert state.state == LockState.UNLOCKED

    # lock does not respond to read by default
    await knx.receive_read("1/2/3")
    await knx.assert_telegram_count(0)


async def test_lock_state(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX lock with state_address."""
    _ADDRESS = "1/1/1"
    _STATE_ADDRESS = "2/2/2"

    await knx.setup_integration(
        {
            LockSchema.PLATFORM: {
                CONF_NAME: "test",
                KNX_ADDRESS: _ADDRESS,
                CONF_STATE_ADDRESS: _STATE_ADDRESS,
            },
        }
    )
    assert len(hass.states.async_all(LockSchema.PLATFORM)) == 1

    # StateUpdater initialize state
    await knx.assert_read(_STATE_ADDRESS)
    await knx.receive_response(_STATE_ADDRESS, True)
    state = hass.states.get("lock.test")
    assert state.state is LockState.LOCKED

    # receive OFF telegram at `address`
    await knx.receive_write(_ADDRESS, False)
    state = hass.states.get("lock.test")
    assert state.state is LockState.UNLOCKED

    # receive ON telegram at `address`
    await knx.receive_write(_ADDRESS, True)
    state = hass.states.get("lock.test")
    assert state.state is LockState.LOCKED

    # receive OFF telegram at `state_address`
    await knx.receive_write(_STATE_ADDRESS, False)
    state = hass.states.get("lock.test")
    assert state.state is LockState.UNLOCKED

    # receive ON telegram at `state_address`
    await knx.receive_write(_STATE_ADDRESS, True)
    state = hass.states.get("lock.test")
    assert state.state is LockState.LOCKED

    # unlock device
    await hass.services.async_call(
        "lock", "unlock", {"entity_id": "lock.test"}, blocking=True
    )
    await knx.assert_write(_ADDRESS, False)

    # lock device
    await hass.services.async_call(
        "lock", "lock", {"entity_id": "lock.test"}, blocking=True
    )
    await knx.assert_write(_ADDRESS, True)

    # lock does not respond to read by default
    await knx.receive_read(_ADDRESS)
    await knx.assert_telegram_count(0)


async def test_lock_restore_and_respond(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test restoring KNX lock state and respond to read."""
    _ADDRESS = "1/1/1"
    fake_state = State("lock.test", LockState.LOCKED)

    with patch(
        "homeassistant.helpers.restore_state.RestoreEntity.async_get_last_state",
        return_value=fake_state,
    ):
        await knx.setup_integration(
            {
                LockSchema.PLATFORM: {
                    CONF_NAME: "test",
                    KNX_ADDRESS: _ADDRESS,
                    CONF_RESPOND_TO_READ: True,
                },
            }
        )

    # restored state - doesn't send telegram
    state = hass.states.get("lock.test")
    assert state.state == LockState.LOCKED
    await knx.assert_telegram_count(0)

    # respond to restored state
    await knx.receive_read(_ADDRESS)
    await knx.assert_response(_ADDRESS, True)

    # unlock device
    await hass.services.async_call(
        "lock", "unlock", {"entity_id": "lock.test"}, blocking=True
    )
    await knx.assert_write(_ADDRESS, False)
    state = hass.states.get("lock.test")
    assert state.state == LockState.UNLOCKED

    # respond to new state
    await knx.receive_read(_ADDRESS)
    await knx.assert_response(_ADDRESS, False)
