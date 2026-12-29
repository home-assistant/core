"""Test the lg_soundbar switch."""

import asyncio
from collections.abc import Callable, Iterable
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homeassistant import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.components.homeassistant.const import HomeAssistantService
from homeassistant.components.lg_soundbar.const import DOMAIN
from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from . import find_update_callback, setup_integration

ENTITY_ID = "switch.127_0_0_1_night_time"


def send_night_time(callback: Callable[[dict[str, Any]], None], enabled: bool) -> None:
    """Report the given night time state via the callback."""
    callback({"msg": "SETTING_VIEW_INFO", "data": {"b_night_time": enabled}})


@pytest.mark.usefixtures("mock_temescal")
async def test_switch_absent_until_the_device_confirms(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that no switch exists before the device reports the setting."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is None


async def test_switch_works_with_the_media_player_disabled(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the switch is discovered and works without the media player."""
    entity_registry.async_get_or_create(
        MEDIA_PLAYER_DOMAIN,
        DOMAIN,
        mock_config_entry.unique_id or mock_config_entry.entry_id,
        suggested_object_id="127_0_0_1",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("media_player.127_0_0_1") is None
    send_night_time(find_update_callback(mock_temescal), False)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "off"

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


async def test_switch_created_from_an_initial_report(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test discovery from a report received before platforms are loaded."""

    def report_night_time_once() -> None:
        """Report support only during the bridge's first settings request."""
        mock_temescal.return_value.get_settings.side_effect = None
        send_night_time(find_update_callback(mock_temescal), False)

    mock_temescal.return_value.get_settings.side_effect = report_night_time_once
    await setup_integration(hass, mock_config_entry)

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


async def test_switch_not_created_when_unloaded_before_the_check(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a queued confirmation check adds no switch after unload."""
    await setup_integration(hass, mock_config_entry)
    callback = find_update_callback(mock_temescal)

    send_night_time(callback, False)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None


async def test_switch_not_created_when_a_report_arrives_while_unloading(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a report received while unloading adds no switch."""
    await setup_integration(hass, mock_config_entry)
    callback = find_update_callback(mock_temescal)

    unload_held = asyncio.Event()
    release_unload = asyncio.Event()
    original_unload_platforms = hass.config_entries.async_unload_platforms

    async def hold_unload_platforms(
        entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> bool:
        """Hold the platform unload so the report arrives while unloading."""
        unload_held.set()
        await release_unload.wait()
        return await original_unload_platforms(entry, platforms)

    monkeypatch.setattr(
        hass.config_entries, "async_unload_platforms", hold_unload_platforms
    )

    unload_task = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    await unload_held.wait()
    assert mock_config_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS

    send_night_time(callback, False)
    await asyncio.sleep(0)

    assert hass.states.get(ENTITY_ID) is None
    release_unload.set()
    await unload_task
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None


async def test_switch_not_created_when_a_report_arrives_during_reload(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a report received while unloading adds no switch."""
    await setup_integration(hass, mock_config_entry)
    callback = find_update_callback(mock_temescal)

    def send_report_while_unloading() -> None:
        """Report the setting while the entry is unloading."""
        if mock_config_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
            send_night_time(callback, False)

    unsub = mock_config_entry.async_on_state_change(send_report_while_unloading)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    unsub()
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is None

    send_night_time(find_update_callback(mock_temescal), False)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "off"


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
    ("enabled", "expected_state", "toggled_state"),
    [
        pytest.param(True, "on", "off", id="on"),
        pytest.param(False, "off", "on", id="off"),
    ],
)
async def test_state_follows_a_reported_night_time(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
    enabled: bool,
    expected_state: str,
    toggled_state: str,
) -> None:
    """Test that a reported night time state decides the state of the switch."""
    await setup_integration(hass, mock_config_entry)

    callback = find_update_callback(mock_temescal)
    send_night_time(callback, enabled)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == expected_state

    send_night_time(callback, not enabled)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == toggled_state


@pytest.mark.parametrize(
    ("initial_state", "service", "expected_value"),
    [
        pytest.param(False, SwitchService.TURN_ON, True, id="turn-on"),
        pytest.param(True, SwitchService.TURN_OFF, False, id="turn-off"),
    ],
)
async def test_switching_sends_the_night_time_packet(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
    initial_state: bool,
    service: SwitchService,
    expected_value: bool,
) -> None:
    """Test that switching sends the night time packet."""
    await setup_integration(hass, mock_config_entry)
    send_night_time(find_update_callback(mock_temescal), initial_state)
    await hass.async_block_till_done()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_temescal.return_value.send_packet.assert_called_with(
        {
            "cmd": "set",
            "data": {"b_night_time": expected_value},
            "msg": "SETTING_VIEW_INFO",
        }
    )


async def test_forced_refresh_asks_the_device_for_its_settings(
    hass: HomeAssistant,
    mock_temescal: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a forced refresh asks the device to report its state."""
    await setup_integration(hass, mock_config_entry)
    send_night_time(find_update_callback(mock_temescal), False)
    await hass.async_block_till_done()
    mock_temescal.return_value.get_settings.reset_mock()

    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_temescal.return_value.get_settings.assert_called_once_with()
