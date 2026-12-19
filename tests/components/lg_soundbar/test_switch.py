"""Test the lg_soundbar switch."""

import logging
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import find_update_callback, setup_integration

ENTITY_ID = "switch.127_0_0_1_night_time"


def send_night_time(callback: MagicMock, enabled: bool) -> None:
    """Report the given night time state via the callback."""
    callback({"msg": "SETTING_VIEW_INFO", "data": {"b_night_time": enabled}})


async def test_switch_absent_until_the_device_confirms(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that no switch exists before the device reports the setting."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is None


async def test_switch_created_when_the_device_confirms(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the switch is created once the device reports the setting."""
    await setup_integration(hass, mock_config_entry)

    send_night_time(find_update_callback(mock_temescal), False)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "off"


async def test_switch_created_from_a_device_thread(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the switch is created when the report arrives from a thread.

    temescal invokes the callback on its receiver thread, so the switch
    creation must be scheduled on the event loop instead of adding the
    entities from that thread.
    """
    await setup_integration(hass, mock_config_entry)
    callback = find_update_callback(mock_temescal)

    await hass.async_add_executor_job(send_night_time, callback, False)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "off"


async def test_switch_created_once_for_queued_reports(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that queued confirmation checks create the switch only once."""
    await setup_integration(hass, mock_config_entry)
    callback = find_update_callback(mock_temescal)

    # Queue both confirmation checks before either can remove the
    # listener, so both would create a switch without a one-shot guard.
    send_night_time(callback, False)
    send_night_time(callback, False)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "off"
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)
    mock_temescal.return_value.send_packet.assert_not_called()


async def test_switch_absent_for_a_device_without_the_setting(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a device reporting other settings gets no switch."""
    await setup_integration(hass, mock_config_entry)

    callback = find_update_callback(mock_temescal)
    for _ in range(2):
        callback({"msg": "SETTING_VIEW_INFO", "data": {"i_woofer_level": 9}})
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize(
    ("enabled", "expected_state"),
    [
        pytest.param(True, "on", id="on"),
        pytest.param(False, "off", id="off"),
    ],
)
async def test_state_follows_a_reported_night_time(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
    enabled: bool,
    expected_state: str,
) -> None:
    """Test that a reported night time state decides the state of the switch."""
    await setup_integration(hass, mock_config_entry)

    callback = find_update_callback(mock_temescal)
    send_night_time(callback, enabled)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == expected_state

    send_night_time(callback, not enabled)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != expected_state


async def test_turning_on(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that turning the switch on sends the night time packet."""
    await setup_integration(hass, mock_config_entry)
    send_night_time(find_update_callback(mock_temescal), False)
    await hass.async_block_till_done()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_temescal.return_value.send_packet.assert_called_with(
        {"cmd": "set", "data": {"b_night_time": True}, "msg": "SETTING_VIEW_INFO"}
    )


async def test_turning_off(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that turning the switch off sends the night time packet."""
    await setup_integration(hass, mock_config_entry)
    send_night_time(find_update_callback(mock_temescal), True)
    await hass.async_block_till_done()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_temescal.return_value.send_packet.assert_called_with(
        {"cmd": "set", "data": {"b_night_time": False}, "msg": "SETTING_VIEW_INFO"}
    )
