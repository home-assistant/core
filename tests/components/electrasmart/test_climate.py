"""Tests for the Electra Smart climate entity."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from electrasmart.api import ElectraApiError
from electrasmart.device import OperationMode
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_PRESET_MODES,
    ATTR_SWING_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_HIGH,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.electrasmart.climate import ATTR_LAST_MODE
from homeassistant.components.electrasmart.const import (
    PRESET_NONE,
    PRESET_SHABAT,
    SCAN_INTERVAL_SEC,
)
from homeassistant.const import ATTR_TEMPERATURE, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import async_advance_to_next_poll

ENTITY_ID = "climate.living_room"


@pytest.mark.usefixtures("setup_integration")
async def test_turn_on_keeps_the_mode_the_ac_was_last_running_in(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Turning on must not force a mode on the device."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_on.assert_called_once_with()
    mock_device.set_mode.assert_not_called()
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_turn_on_falls_back_to_cool_when_no_mode_can_be_restored(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """A unit that reports no previous mode must still turn on."""
    mock_device.turn_on = Mock(return_value=False)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_on.assert_called_once_with()
    mock_device.set_mode.assert_called_once_with(OperationMode.MODE_COOL)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_turn_off_turns_the_device_off(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Turning off goes through set_hvac_mode, which calls turn_off()."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_off.assert_called_once_with()
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_set_hvac_mode_still_selects_the_requested_mode(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Explicitly picking a mode must keep working."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )

    mock_device.set_mode.assert_called_once_with(OperationMode.MODE_COOL)
    mock_device.turn_on.assert_called_once_with()
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_set_fan_mode(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Setting a fan mode sends the new speed to the API."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    mock_device.set_fan_speed.assert_called_once_with(OperationMode.FAN_SPEED_HIGH)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_set_temperature(
    hass: HomeAssistant, mock_api: Mock, mock_device: Mock
) -> None:
    """Setting a target temperature sends it to the API."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    mock_device.set_temperature.assert_called_once_with(25)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.parametrize(
    ("swing_mode", "horizontal", "vertical"),
    [
        (SWING_BOTH, True, True),
        (SWING_VERTICAL, False, True),
        (SWING_HORIZONTAL, True, False),
        (SWING_OFF, False, False),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_set_swing_mode(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    swing_mode: str,
    horizontal: bool,
    vertical: bool,
) -> None:
    """Each swing mode sets both swing axes on the device."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_SWING_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.SWING_MODE: swing_mode},
        blocking=True,
    )

    mock_device.set_horizontal_swing.assert_called_once_with(horizontal)
    mock_device.set_vertical_swing.assert_called_once_with(vertical)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.parametrize(
    ("preset_mode", "shabat"), [(PRESET_SHABAT, True), (PRESET_NONE, False)]
)
@pytest.mark.usefixtures("setup_integration")
async def test_set_preset_mode(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    preset_mode: str,
    shabat: bool,
) -> None:
    """Selecting a preset switches the Shabat mode on the device."""
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: preset_mode,
        },
        blocking=True,
    )

    mock_device.set_shabat_mode.assert_called_once_with(shabat)
    mock_api.set_state.assert_awaited_once_with(mock_device)


@pytest.mark.usefixtures("setup_integration")
async def test_command_failure_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A failing command surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("reported", "offered"), [(False, True), (True, True), (None, False)]
)
async def test_shabat_preset_is_only_offered_when_the_flag_is_reported(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    reported: bool | None,
    offered: bool,
) -> None:
    """A unit that never reports the flag is not offered the preset.

    Every unit reports ``False`` for as long as Shabat is off, so presence has
    to be told apart from the value: ``None`` is the unit that does not send the
    field at all, and it cannot act on a write to it either.
    """
    mock_device.get_shabat_mode = Mock(return_value=reported)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch(
            "homeassistant.components.electrasmart.PLATFORMS",
            [Platform.CLIMATE],
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    preset_modes = hass.states.get(ENTITY_ID).attributes[ATTR_PRESET_MODES]
    assert (PRESET_SHABAT in preset_modes) is offered


@pytest.mark.usefixtures("setup_integration")
async def test_shabat_preset_follows_the_reported_flag(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The offered preset follows the flag the unit reports on every poll.

    A unit reports the flag on every poll once it reports it at all, so a unit
    that starts reporting it after setup has to offer the preset without a
    reload, and one that stops reporting it has to lose it again. The default
    mocked unit reports ``False``, which is still a reported flag.
    """
    assert PRESET_SHABAT in hass.states.get(ENTITY_ID).attributes[ATTR_PRESET_MODES]

    mock_device.get_shabat_mode = Mock(return_value=None)
    await async_advance_to_next_poll(hass, freezer)

    assert PRESET_SHABAT not in hass.states.get(ENTITY_ID).attributes[ATTR_PRESET_MODES]

    mock_device.get_shabat_mode = Mock(return_value=True)
    await async_advance_to_next_poll(hass, freezer)

    assert PRESET_SHABAT in hass.states.get(ENTITY_ID).attributes[ATTR_PRESET_MODES]


@pytest.mark.usefixtures("setup_integration")
async def test_queued_temperature_commands_send_their_own_value(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """A command changes the device only when its turn to be sent has come.

    A command that changed the device while it waited for the lock of the AC
    would be sent by the command ahead of it, and the value the user asked for
    would never reach the cloud.
    """
    first_send_started = asyncio.Event()
    release_first_send = asyncio.Event()
    sent: list[int] = []

    # The library writes the target the setter was given onto the device, so
    # the mocked accessors have to move together for the send to carry it.
    target = {"value": 22}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda value: target.update(value=value)
    )

    async def _set_state(device: Mock) -> dict[str, Any]:
        sent.append(device.get_temperature())
        if len(sent) == 1:
            first_send_started.set()
            await release_first_send.wait()

        return {"status": 0, "data": {"res": 0}}

    mock_api.set_state = AsyncMock(side_effect=_set_state)

    def _set_temperature(temperature: int) -> Any:
        return hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: temperature,
            },
            blocking=True,
        )

    first = asyncio.ensure_future(_set_temperature(24))
    await asyncio.wait_for(first_send_started.wait(), 5)

    second = asyncio.ensure_future(_set_temperature(25))
    third = asyncio.ensure_future(_set_temperature(27))
    # let the queued commands reach the lock before the first one is released
    await asyncio.sleep(0)
    release_first_send.set()

    await first
    await second
    await third

    assert sorted(sent) == [24, 25, 27]
    assert mock_device.get_temperature() == 27


async def test_a_refused_hvac_mode_change_puts_the_unit_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refused power change is put back, on a unit that was off.

    The library reports the power and the mode apart, so switching a unit that
    was off has to put both of them back.
    """
    state = {"on": False, "mode": "IDLE"}
    mock_device.is_on = Mock(side_effect=lambda: state["on"])
    mock_device.get_mode = Mock(side_effect=lambda: state["mode"])
    mock_device.set_mode = Mock(side_effect=lambda mode: state.update(mode=mode))
    mock_device.turn_on = Mock(side_effect=lambda: state.update(on=True) or True)
    mock_device.turn_off = Mock(side_effect=lambda: state.update(on=False))

    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 1}})
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {TargetKey.ENTITY_ID: ENTITY_ID, "hvac_mode": HVACMode.COOL},
            blocking=True,
        )

    assert state == {"on": False, "mode": "IDLE"}
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF


async def test_a_queued_command_does_not_capture_a_refused_value(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A command captures the device when its turn comes.

    A command that captured the device before its turn would put back the value
    of the write ahead of it, which the cloud refused, and the next command
    from another platform would send it.
    """
    target = {"value": 22}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda value: target.update(value=value)
    )

    first_send_started = asyncio.Event()
    release_first_send = asyncio.Event()
    sends = 0

    async def _refused(device: Mock) -> dict[str, Any]:
        nonlocal sends
        sends += 1
        if sends == 1:
            first_send_started.set()
            await release_first_send.wait()

        return {"status": 0, "data": {"res": 1}}

    mock_api.set_state = AsyncMock(side_effect=_refused)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    def _set_temperature(temperature: int) -> Any:
        return hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: temperature,
            },
            blocking=True,
        )

    first = asyncio.ensure_future(_set_temperature(25))
    for _ in range(20):
        if first_send_started.is_set():
            break
        await asyncio.sleep(0)

    assert first_send_started.is_set()

    second = asyncio.ensure_future(_set_temperature(27))
    for _ in range(20):
        await asyncio.sleep(0)

    release_first_send.set()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await first

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await second

    assert mock_device.get_temperature() == 22


async def test_a_refused_write_republishes_the_restored_attributes(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refused write publishes what the device carries after it went back.

    Another AC can finish polling while this AC's write is in flight, and the
    refresh then caches the value of the write that the cloud is about to
    refuse.
    """
    target = {"value": 22}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda value: target.update(value=value)
    )
    second_fetch_started = asyncio.Event()
    release_second_fetch = asyncio.Event()
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _fetch(device: Mock) -> None:
        """Hold the other AC's fetch, so the refresh finishes mid-write."""
        if device is second_device:
            second_fetch_started.set()
            await release_second_fetch.wait()

    async def _refused(device: Mock) -> dict[str, Any]:
        write_started.set()
        await release_write.wait()
        return {"status": 0, "data": {"res": 1}}

    mock_api.set_state = AsyncMock(side_effect=_refused)
    mock_api.devices.append(second_device)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    for _ in range(20):
        if second_fetch_started.is_set():
            break
        await asyncio.sleep(0)

    assert second_fetch_started.is_set()

    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )
    )
    for _ in range(20):
        if write_started.is_set():
            break
        await asyncio.sleep(0)

    assert write_started.is_set()

    release_second_fetch.set()
    for _ in range(20):
        await asyncio.sleep(0)

    release_write.set()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await command

    assert mock_device.get_temperature() == 22
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_TEMPERATURE] == 22


async def test_clearing_the_preset_of_a_unit_without_the_flag_changes_nothing(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """Clearing a preset the unit does not report has nothing to write.

    ``PRESET_NONE`` is on offer for every unit, so the setter is reached on a
    unit that never reports the flag; writing the flag would make the entity
    advertise a support the unit never reported.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    mock_device.set_shabat_mode.assert_not_called()
    preset_modes = hass.states.get(ENTITY_ID).attributes[ATTR_PRESET_MODES]
    assert PRESET_SHABAT not in preset_modes


async def test_a_queued_preset_is_rejected_when_the_flag_is_gone(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A preset call is re-checked when its turn comes.

    The preset was on offer when the call was made, but the unit can stop
    reporting the flag while the call waits for the lock of the AC.
    """
    mock_device.get_shabat_mode = Mock(return_value=False)
    send_started = asyncio.Event()
    release_send = asyncio.Event()

    async def _slow_send(device: Mock) -> dict[str, Any]:
        send_started.set()
        await release_send.wait()
        return {"status": 0, "data": {"res": 0}}

    mock_api.set_state = AsyncMock(side_effect=_slow_send)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    first = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )
    )
    for _ in range(20):
        if send_started.is_set():
            break
        await asyncio.sleep(0)

    assert send_started.is_set()

    preset = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )
    )
    for _ in range(20):
        await asyncio.sleep(0)

    # The unit stops reporting the flag while the call waits for its turn.
    mock_device.get_shabat_mode = Mock(return_value=None)

    release_send.set()
    await first

    with pytest.raises(ServiceValidationError):
        await preset

    mock_device.set_shabat_mode.assert_not_called()


async def test_shabat_preset_is_rejected_on_a_unit_without_the_flag(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """Selecting a preset the unit does not report is refused."""
    mock_device.get_shabat_mode = Mock(return_value=None)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch(
            "homeassistant.components.electrasmart.PLATFORMS",
            [Platform.CLIMATE],
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    mock_device.set_shabat_mode.assert_not_called()


@pytest.mark.usefixtures("setup_integration")
async def test_rejected_command_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A command the API refuses surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(return_value={"status": 1, "data": {"res": 0}})

    with pytest.raises(
        HomeAssistantError, match="Failed to update climate.living_room"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("setup_integration")
async def test_state_comes_from_the_telemetry_fetched_during_setup(
    hass: HomeAssistant,
) -> None:
    """The entity reports a state right after setup, without waiting for a poll."""
    state = hass.states.get(ENTITY_ID)

    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_TEMPERATURE] == 22
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 24


@pytest.mark.usefixtures("setup_integration")
async def test_update_polls_the_cloud(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The coordinator asks the API for the latest telemetry on its schedule."""
    await async_advance_to_next_poll(hass, freezer)

    mock_api.get_last_telemtry.assert_awaited_once()


@pytest.mark.usefixtures("setup_integration")
async def test_update_is_skipped_right_after_a_command(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command is not followed by a poll, as the API lags behind it."""
    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    # The scheduled poll now lands inside the window where the API still
    # serves the state from before the command.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()


async def _async_setup_two_devices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    second_device: Mock,
) -> None:
    """Set up the integration with a second AC on the account."""
    mock_api.devices.append(second_device)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


async def test_every_ac_is_polled_once_per_cycle(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
) -> None:
    """Each AC of the account is fetched once per poll, not once per entity."""
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    await async_advance_to_next_poll(hass, freezer)

    assert mock_api.get_last_telemtry.await_count == 2
    assert {
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    } == {mock_device.mac, second_device.mac}


async def test_a_command_only_pauses_the_polls_of_that_ac(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
) -> None:
    """Commanding one AC does not stop the other one from being polled."""
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    # The poll lands inside the window where the API still serves the state
    # from before the command, so only the other AC is fetched.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    ] == [second_device.mac]

    # Once the window has passed, both ACs are polled again.
    await async_advance_to_next_poll(hass, freezer)

    assert mock_api.get_last_telemtry.await_count == 3
    assert {
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    } == {mock_device.mac, second_device.mac}


async def test_failures_are_counted_per_ac(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An AC that fails to answer is counted on its own."""
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    async def _get_telemetry(device: Mock) -> None:
        """Fail for one AC only."""
        if device is mock_device:
            raise ElectraApiError("Failed to retrieve telemetry")

    mock_api.get_last_telemtry = AsyncMock(side_effect=_get_telemetry)

    await async_advance_to_next_poll(hass, freezer)
    await async_advance_to_next_poll(hass, freezer)

    assert "Failed to get Living Room (a8032ab12345) state" in caplog.text
    assert "try #2 since last success" in caplog.text

    # The other AC answering in between does not reset the count.
    await async_advance_to_next_poll(hass, freezer)

    assert "try #3 since last success" in caplog.text
    assert "Failed to get Bedroom" not in caplog.text


@pytest.mark.parametrize(
    ("horizontal", "vertical", "expected"),
    [
        (True, True, SWING_BOTH),
        (True, False, SWING_HORIZONTAL),
        (False, True, SWING_VERTICAL),
        (False, False, SWING_OFF),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_swing_mode_reflects_the_device(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
    horizontal: bool,
    vertical: bool,
    expected: str,
) -> None:
    """The reported swing mode follows the swing state of the device."""
    mock_device.is_horizontal_swing = Mock(return_value=horizontal)
    mock_device.is_vertical_swing = Mock(return_value=vertical)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes[ATTR_SWING_MODE] == expected


@pytest.mark.usefixtures("setup_integration")
async def test_unavailable_device_warns_once_and_recovers(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An offline AC is unavailable, and the warning is logged once per outage."""
    warning = (
        "Electra AC climate.living_room (a8032ab12345) is not available,"
        " check its status in the Electra Smart mobile app"
    )
    mock_device.is_disconnected = Mock(return_value=True)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert caplog.text.count(warning) == 1

    await async_advance_to_next_poll(hass, freezer)

    assert caplog.text.count(warning) == 1

    mock_device.is_disconnected = Mock(return_value=False)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE
    assert "is now available" in caplog.text


@pytest.mark.usefixtures("setup_integration")
async def test_update_failure_keeps_the_old_state(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed poll keeps the last known state and logs the failure."""
    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to retrieve telemetry")
    )

    await async_advance_to_next_poll(hass, freezer)

    assert "Failed to get Living Room (a8032ab12345) state" in caplog.text
    assert "Failed to retrieve telemetry" in caplog.text
    assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] == 22


@pytest.mark.usefixtures("setup_integration")
async def test_a_failed_command_is_not_published_by_a_failed_poll(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command that was not confirmed must not reach the state.

    The library writes the requested value onto the device before the command
    is sent, so after a refused command the device reports a temperature the
    cloud never accepted. Only the poll that follows can confirm it, and when
    that poll fails as well the entity has to keep the last known state.
    """
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )

    # The device kept the value of the refused command.
    mock_device.get_temperature = Mock(return_value=25)
    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to retrieve telemetry")
    )

    await async_advance_to_next_poll(hass, freezer)

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_TEMPERATURE] == 22
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
async def test_a_skipped_poll_publishes_nothing(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll that skips an AC confirms nothing, so it publishes nothing.

    A command pauses the polls of the AC it was sent to, and a second command
    can be refused inside that window: the device then carries the value of
    the refused command while the poll landing in the window skips the AC.
    """
    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # A command that the cloud accepts pauses the polls of this AC.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    # A second command is refused, and the device keeps the value it asked for.
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )

    mock_device.get_temperature = Mock(return_value=25)

    # The scheduled poll lands inside the paused window, so the AC is skipped.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()
    assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] == 22


@pytest.mark.usefixtures("setup_integration")
async def test_a_failed_poll_still_reports_an_offline_ac_as_unavailable(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed poll only skips the state, it still updates availability."""
    mock_device.is_disconnected = Mock(return_value=True)
    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to retrieve telemetry")
    )

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_integration")
async def test_failed_updates_are_counted_until_the_next_success(
    hass: HomeAssistant,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Consecutive failures are counted, and a successful poll resets the count."""
    failure = AsyncMock(side_effect=ElectraApiError("Failed to retrieve telemetry"))
    mock_api.get_last_telemtry = failure

    await async_advance_to_next_poll(hass, freezer)
    await async_advance_to_next_poll(hass, freezer)

    assert "try #2 since last success" in caplog.text

    caplog.clear()
    mock_api.get_last_telemtry = AsyncMock()

    await async_advance_to_next_poll(hass, freezer)

    assert "Failed to get" not in caplog.text

    mock_api.get_last_telemtry = failure

    await async_advance_to_next_poll(hass, freezer)

    assert "try #1 since last success" in caplog.text


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_is_exposed_while_the_unit_is_off(hass: HomeAssistant) -> None:
    """The mode the unit will turn back on to is visible next to hvac_mode."""
    state = hass.states.get(ENTITY_ID)

    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_LAST_MODE] == HVACMode.COOL


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_is_omitted_when_no_mode_was_seen(
    hass: HomeAssistant, mock_device: Mock, freezer: FrozenDateTimeFactory
) -> None:
    """A unit that has never reported a mode shows no last_mode attribute."""
    mock_device.get_last_mode = Mock(return_value=None)

    await async_advance_to_next_poll(hass, freezer)

    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes


def _follow_current_mode(device: Mock) -> None:
    """Make the mocked getter follow the mode the library keeps on the device."""
    device.get_last_mode = Mock(side_effect=lambda: device.current_mode)


def _fresh_device(factory: Callable[[str, str], Mock], mode: str | None = None) -> Mock:
    """Return a device object that has not been restored into yet."""
    device = factory("a8032ab12345", "Living Room")
    device.current_mode = mode
    _follow_current_mode(device)
    return device


async def _async_reload(
    hass: HomeAssistant, entry: MockConfigEntry, mock_api: Mock
) -> None:
    """Reload the entry with the API patched, the way setup does it."""
    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_is_restored_across_a_reload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The mode the entity last saw is restored when it comes back up."""
    mock_device.current_mode = OperationMode.MODE_HEAT
    _follow_current_mode(mock_device)

    await async_advance_to_next_poll(hass, freezer)
    assert hass.states.get(ENTITY_ID).attributes[ATTR_LAST_MODE] == HVACMode.HEAT

    # The unit is re-added with a device object that knows nothing yet.
    fresh_device = _fresh_device(device_factory)
    mock_api.devices = [fresh_device]

    await _async_reload(hass, config_entry, mock_api)

    assert fresh_device.current_mode == OperationMode.MODE_HEAT
    assert hass.states.get(ENTITY_ID).attributes[ATTR_LAST_MODE] == HVACMode.HEAT


@pytest.mark.usefixtures("setup_integration")
async def test_a_reported_mode_is_not_overwritten_by_the_stored_one(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A mode the unit reports is fresher than the one that was stored."""
    mock_device.current_mode = OperationMode.MODE_HEAT
    _follow_current_mode(mock_device)

    await async_advance_to_next_poll(hass, freezer)

    # The unit comes back reporting COOL, which is fresher than the stored HEAT.
    fresh_device = _fresh_device(device_factory, OperationMode.MODE_COOL)
    mock_api.devices = [fresh_device]

    await _async_reload(hass, config_entry, mock_api)

    assert fresh_device.current_mode == OperationMode.MODE_COOL
    assert hass.states.get(ENTITY_ID).attributes[ATTR_LAST_MODE] == HVACMode.COOL


@pytest.mark.usefixtures("setup_integration")
async def test_last_mode_survives_a_restart_while_the_entity_is_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unavailable entity publishes no attributes, so the mode is stored aside."""
    mock_device.current_mode = OperationMode.MODE_HEAT
    _follow_current_mode(mock_device)

    await async_advance_to_next_poll(hass, freezer)

    # The unit stops reporting: HA drops its state attributes while unavailable.
    mock_device.is_disconnected = Mock(return_value=True)
    await async_advance_to_next_poll(hass, freezer)
    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes

    fresh_device = _fresh_device(device_factory)
    mock_api.devices = [fresh_device]

    await _async_reload(hass, config_entry, mock_api)

    assert fresh_device.current_mode == OperationMode.MODE_HEAT
