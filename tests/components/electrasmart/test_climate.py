"""Tests for the Electra Smart climate entity."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from electrasmart.api import ElectraApiError, WriteResult
from electrasmart.device import OperationMode
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_HIGH,
    FAN_LOW,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.electrasmart.climate import ATTR_LAST_MODE
from homeassistant.components.electrasmart.const import (
    API_DELAY,
    PRESET_NONE,
    PRESET_SHABAT,
    SCAN_INTERVAL_SEC,
)
from homeassistant.components.electrasmart.coordinator import WRITE_STATES
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_registry import EntityRegistry

from . import (
    ACCEPTED_ANSWER,
    async_advance_to_next_poll,
    async_settle,
    async_wait_until,
)

ENTITY_ID = "climate.living_room"
OTHER_ENTITY_ID = "climate.bedroom"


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
        HomeAssistantError, match="Error communicating with the Electra API"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("setup_integration")
async def test_queued_temperature_commands_send_their_own_value(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock, temperature: dict[str, int]
) -> None:
    """A command changes the device only when its turn to be sent has come.

    A command that changed the device while it waited for the lock of the AC
    would be sent by the command ahead of it, and the value the user asked for
    would never reach the cloud.
    """
    first_send_started = asyncio.Event()
    release_first_send = asyncio.Event()
    sent: list[int] = []
    started = 0

    async def _set_state(device: Mock) -> WriteResult:
        nonlocal started
        started += 1
        if started == 1:
            first_send_started.set()
            await release_first_send.wait()

        # Read the device after this write has been let through, so a command
        # that changed it while this one was in flight carries that value here.
        sent.append(device.get_temperature())
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_set_state)

    def _set_temperature(value: int) -> Any:
        return hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: value,
            },
            blocking=True,
        )

    first = asyncio.ensure_future(_set_temperature(24))
    # The clock is frozen, so the wait is on the event with bounded yields: a
    # write that never starts fails the test instead of hanging on a deadline
    # that cannot expire.
    await async_wait_until(first_send_started.is_set)

    second = asyncio.ensure_future(_set_temperature(25))
    third = asyncio.ensure_future(_set_temperature(27))
    # The queued commands wait for their turn: only the first write has started,
    # and the device still carries the value of the command in flight.
    await asyncio.sleep(0)
    assert started == 1
    assert temperature["value"] == 24

    release_first_send.set()

    await first
    await second
    await third

    assert sorted(sent) == [24, 25, 27]
    assert mock_device.get_temperature() == 27


async def test_a_preset_the_unit_does_not_report_is_refused(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A request for a flag the unit does not report is refused.

    A flag that is not reported has nothing to switch: the preset is not offered
    (see the preset-list test) and the core refuses a request that names it.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    mock_device.set_shabat_mode = Mock()
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(
        ServiceValidationError,
        match="Preset mode Shabat is not valid",
    ):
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
    mock_api.set_state.assert_not_awaited()


async def test_a_unit_that_reports_no_mode_and_has_nothing_stored_keeps_none(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A unit with no mode to report and nothing stored keeps none.

    A legacy unit reports the mode it was running in only while it runs, so a
    unit that is off and idle has no mode in its telemetry, and an entity with
    no stored state has nothing to seed one from: it reports no last mode until
    the unit reports one.
    """
    mock_device.current_mode = None
    mock_device.get_last_mode = Mock(return_value=None)
    mock_device.get_shabat_mode = Mock(return_value=None)

    await _async_setup_climate(hass, config_entry, mock_api)

    assert mock_device.current_mode is None
    assert ATTR_LAST_MODE not in hass.states.get(ENTITY_ID).attributes


@pytest.mark.usefixtures("temperature")
async def test_a_fetch_inside_the_paused_window_does_not_poll(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll inside the window a command opened skips the AC.

    A command pauses the polls of the AC it went to, because the API keeps
    serving the state from before the write for a few seconds: a poll inside
    that window would read the state from before it and publish that over a
    change that landed.
    """
    await _async_setup_climate(hass, config_entry, mock_api)
    mock_api.get_last_telemtry.reset_mock()

    # The command lands a few seconds before the poll that is already due.
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC - API_DELAY + 1))
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    freezer.tick(timedelta(seconds=API_DELAY - 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The poll was inside the window, so it did not read the AC, and the
    # temperature the command set was not published over.
    mock_api.get_last_telemtry.assert_not_awaited()
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 25
    )


async def test_a_refused_fan_change_puts_the_speed_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refused fan change is put back."""
    previous_speed = OperationMode.FAN_SPEED_LOW
    requested_speed = OperationMode.FAN_SPEED_HIGH
    speed: dict[str, Any] = {"value": previous_speed}
    mock_device.get_fan_speed = Mock(side_effect=lambda: speed["value"])
    mock_device.set_fan_speed = Mock(
        side_effect=lambda value: speed.update(value=value)
    )
    sent: list[Any] = []

    async def _refused(device: Mock) -> WriteResult:
        """Refuse the write and keep the state the cloud last confirmed."""
        sent.append(device.get_fan_speed())
        speed["value"] = previous_speed
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.FAN_MODE: FAN_HIGH,
            },
            blocking=True,
        )

    assert sent == [requested_speed]
    assert speed["value"] == previous_speed
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.FAN_MODE]
        == FAN_LOW
    )


@pytest.mark.parametrize(
    ("initial", "service", "data", "carried", "published"),
    [
        pytest.param(
            {"on": False, "mode": OperationMode.MODE_COOL},
            ClimateService.TURN_ON,
            {},
            {"on": True, "mode": OperationMode.MODE_COOL},
            HVACMode.OFF,
            id="turn-on",
        ),
        pytest.param(
            {"on": False, "mode": "IDLE"},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
            {"on": True, "mode": OperationMode.MODE_COOL},
            HVACMode.OFF,
            id="hvac-mode-of-a-unit-that-was-off",
        ),
        pytest.param(
            {"on": True, "mode": OperationMode.MODE_COOL},
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            {"on": False, "mode": OperationMode.MODE_COOL},
            HVACMode.COOL,
            id="turn-off",
        ),
    ],
)
async def test_a_refused_power_or_mode_change_puts_the_unit_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    initial: dict[str, Any],
    service: ClimateService,
    data: dict[str, Any],
    carried: dict[str, Any],
    published: HVACMode,
) -> None:
    """A refused power or mode change is put back by the library.

    The library reports the power and the mode apart, so a change that switches
    the unit has to have both of them put back.
    """
    state: dict[str, Any] = dict(initial)
    mock_device.is_on = Mock(side_effect=lambda: state["on"])
    mock_device.get_mode = Mock(side_effect=lambda: state["mode"])
    mock_device.set_mode = Mock(side_effect=lambda value: state.update(mode=value))
    mock_device.turn_on = Mock(side_effect=lambda: state.update(on=True) or True)
    mock_device.turn_off = Mock(side_effect=lambda: state.update(on=False))
    sent: list[dict[str, Any]] = []

    async def _refused(device: Mock) -> WriteResult:
        """Refuse the write and keep the state the cloud last confirmed."""
        sent.append(dict(state))
        state.update(initial)
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **data},
            blocking=True,
        )

    # The write carried what the command set, and the refusal put the unit back.
    assert sent == [carried]
    assert state == initial
    assert hass.states.get(ENTITY_ID).state == published


async def test_a_cancelled_command_is_reconciled_before_the_next_one(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command whose answer was lost is asked about, not put back.

    The cloud can take a write whose answer never arrives, so putting the old
    value back could revert a change the user did make, and the next command
    would then send that old value. The state is left as the write left it and
    the cloud is asked what it holds before the next command is written.
    """

    write_started = asyncio.Event()
    blocked = asyncio.Event()
    order: list[str] = []

    async def _send(device: Mock) -> WriteResult:
        """Hold the first write, so it can be cancelled while it is out."""
        order.append(f"write {device.get_temperature()}")
        if len(order) == 1:
            write_started.set()
            await blocked.wait()

        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report the value the cloud holds, which is the one from before."""
        order.append(f"fetch {device.get_temperature()}")
        temperature["value"] = 22

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    await _async_setup_climate(hass, config_entry, mock_api)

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
    await async_wait_until(write_started.is_set)

    assert write_started.is_set()

    command.cancel()

    with pytest.raises(asyncio.CancelledError):
        await command

    # The write may have been taken, so it is left as the device carries it.
    assert temperature["value"] == 25

    # The cancelled write opened the window the API serves the state from before
    # it in, and the next command waits it out.
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    blocked.set()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    # The cloud was asked what it holds between the two writes, so the value of
    # the unknown write was never sent again.
    assert order == ["write 25", "fetch 25", "write 27"]
    assert temperature["value"] == 27
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 27
    )


@pytest.mark.usefixtures("setup_integration")
async def test_a_write_in_flight_across_a_reload_is_reconciled_before_the_next_command(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    temperature: dict[str, int],
    device_factory: Callable[[str, str], Mock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write that outlived its entry is asked about, not built on.

    The entry reloads while a command of the coordinator it replaced is still
    on its way, so the devices the reload fetches carry the state from before
    that write - the cloud still serves it. When the write then lands, the
    replacement has to ask the cloud what it holds before its next command is
    built on those devices, or it resends the value that write replaced.
    """
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    sent: list[int] = []
    fresh_temperature = {"value": 22}

    async def _send(device: Mock) -> WriteResult:
        """Read the device as the write goes out, so a stale one shows here."""
        sent.append(device.get_temperature())
        if len(sent) == 1:
            write_started.set()
            await release_write.wait()

        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report what the cloud holds, which is what that write left."""
        fresh_temperature["value"] = 25

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)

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
    await async_wait_until(write_started.is_set)

    assert write_started.is_set()

    # The unit comes back as a device object that knows nothing yet, fetched
    # while that write was still out - so it carries the temperature from
    # before the write, which the cloud is still serving.
    fresh_device = _fresh_device(device_factory)
    fresh_device.get_temperature = Mock(side_effect=lambda: fresh_temperature["value"])
    fresh_device.set_temperature = Mock(
        side_effect=lambda value: fresh_temperature.update(value=value)
    )
    mock_api.devices = [fresh_device]

    # The reload waits for the entry's setup, not for the command in flight, so
    # it is awaited rather than scheduled and polled.
    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    await async_settle()

    # The write the replaced coordinator sent lands after the reload.
    release_write.set()
    await command

    assert temperature["value"] == 25

    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.FAN_MODE: FAN_HIGH,
        },
        blocking=True,
    )

    # The replacement was built on a device from before the write, so it asked
    # the cloud what it holds first: the second write carries 25, not the 22
    # that device was fetched with.
    assert mock_api.get_last_telemtry.await_count >= 1
    assert sent == [25, 25]
    assert fresh_temperature["value"] == 25


async def test_a_refused_swing_change_puts_the_swings_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refused swing change is put back, both ways of the swing."""
    swing: dict[str, bool] = {"horizontal": False, "vertical": False}
    mock_device.is_horizontal_swing = Mock(side_effect=lambda: swing["horizontal"])
    mock_device.is_vertical_swing = Mock(side_effect=lambda: swing["vertical"])
    mock_device.set_horizontal_swing = Mock(
        side_effect=lambda value: swing.update(horizontal=value)
    )
    mock_device.set_vertical_swing = Mock(
        side_effect=lambda value: swing.update(vertical=value)
    )
    sent: list[tuple[bool, bool]] = []

    async def _refused(device: Mock) -> WriteResult:
        """Refuse the write and keep the state the cloud last confirmed."""
        sent.append((device.is_horizontal_swing(), device.is_vertical_swing()))
        device.set_horizontal_swing(False)
        device.set_vertical_swing(False)
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_SWING_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.SWING_MODE: SWING_BOTH,
            },
            blocking=True,
        )

    assert sent == [(True, True)]
    assert swing == {"horizontal": False, "vertical": False}
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.SWING_MODE]
        == SWING_OFF
    )


async def test_a_refused_preset_change_puts_the_flag_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refused Shabat write puts the flag back on the device."""
    shabat: dict[str, Any] = {"value": False}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])
    mock_device.set_shabat_mode = Mock(
        side_effect=lambda value: shabat.update(value=value)
    )
    sent: list[Any] = []

    async def _refused(device: Mock) -> WriteResult:
        """Refuse the write and keep the state the cloud last confirmed."""
        sent.append(device.get_shabat_mode())
        device.set_shabat_mode(False)
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    assert sent == [True]
    assert shabat["value"] is False
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == PRESET_NONE
    )


@pytest.mark.usefixtures("temperature")
async def test_a_busy_ac_does_not_hold_up_the_poll_of_the_others(
    hass: HomeAssistant,
    mock_api: Mock,
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll publishes the other units while one AC is writing.

    The refresh awaits every fetch before it publishes anything, so a fetch that
    waited for the command lock of a busy AC would hold up the telemetry and the
    availability of the whole account.
    """
    other_target = {"value": 22}
    second_device.get_temperature = Mock(side_effect=lambda: other_target["value"])

    write_started = asyncio.Event()
    release_write = asyncio.Event()

    fetched: list[str] = []

    async def _fetch(device: Mock) -> None:
        """Record the ACs the poll asks the cloud about, and report a new one."""
        fetched.append(device.mac)
        if device is second_device:
            other_target["value"] = 30

    async def _refused(device: Mock) -> WriteResult:
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    assert (
        hass.states.get(OTHER_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 22
    )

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
    await async_wait_until(write_started.is_set)

    assert write_started.is_set()

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    await async_settle()

    # The other unit was polled and published while this write is in flight.
    assert (
        hass.states.get(OTHER_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 30
    )
    assert fetched == [second_device.mac]

    release_write.set()

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await command


@pytest.mark.usefixtures("temperature")
async def test_a_finished_command_keeps_the_other_one_from_holding_up_a_poll(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll is not held up while a second command of the same AC is queued.

    The first command of two leaves the AC while the second one is already on
    its way to the lock, and the second has not written anything yet: the AC
    has to keep counting as busy, or the poll of the whole account waits for it.
    """
    other_target = {"value": 22}
    second_device.get_temperature = Mock(side_effect=lambda: other_target["value"])

    write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    release_second_write = asyncio.Event()
    sends = 0

    fetched: list[str] = []

    async def _fetch(device: Mock) -> None:
        """Record the ACs the poll asks the cloud about, and report a new one."""
        fetched.append(device.mac)
        if device is second_device:
            other_target["value"] = 30

    async def _refused(device: Mock) -> WriteResult:
        nonlocal sends
        sends += 1
        write_started.set()
        await (release_first_write if sends == 1 else release_second_write).wait()
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    first = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    assert write_started.is_set()

    # The second command queues behind the first one, and is refused as well.
    second = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    await async_settle()

    # The first one finishes and the second one takes the lock and is writing.
    release_first_write.set()
    await async_wait_until(lambda: sends == 2)

    assert sends == 2

    # The pause the first command left behind has expired, so only the fact that
    # the AC is still busy keeps this poll off its lock.
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    await async_settle()

    assert (
        hass.states.get(OTHER_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 30
    )
    assert fetched == [second_device.mac]

    release_second_write.set()

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await first

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await second

    await async_advance_to_next_poll(hass, freezer)
    assert set(fetched) == {mock_device.mac, second_device.mac}


async def test_a_cancelled_command_does_not_release_the_other_one(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    temperature: dict[str, int],
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A queued command that is cancelled leaves the running one counted.

    The cancelled command never reached the device, so the AC has to keep
    counting as busy while the command that does hold the lock is still writing.
    """
    other_target = {"value": 22}
    second_device.get_temperature = Mock(side_effect=lambda: other_target["value"])

    write_started = asyncio.Event()
    release_write = asyncio.Event()

    fetched: list[str] = []

    async def _fetch(device: Mock) -> None:
        """Record the ACs the poll asks the cloud about, and report a new one."""
        fetched.append(device.mac)
        if device is second_device:
            other_target["value"] = 30

    async def _refused(device: Mock) -> WriteResult:
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    running = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    assert write_started.is_set()

    # A second command of the same AC is queued behind the running one and
    # cancelled before it ever reaches the device.
    queued = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    await async_settle()

    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued

    assert temperature["value"] == 25

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    await async_settle()

    assert (
        hass.states.get(OTHER_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 30
    )
    assert fetched == [second_device.mac]

    release_write.set()

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await running

    # With every command done, the AC is polled again.
    await async_advance_to_next_poll(hass, freezer)
    assert set(fetched) == {mock_device.mac, second_device.mac}


async def test_a_refused_change_keeps_the_mode_the_unit_will_resume_to(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refused change leaves the mode the unit will resume to alone.

    A legacy unit reports the mode it will resume to only while it runs, and its
    reported mode says nothing about it while it is off, so the device keeps the
    last mode it was running in: a change the cloud refuses must not write over
    it, or the next turn-on resumes the wrong mode. The command asks for a mode
    the unit is not remembering, and the mock resumes the remembered one the way
    the library does, so a rollback that wrote the refused request into it turns
    the unit on in the wrong mode here.
    """
    cool = OperationMode.MODE_COOL
    heat = OperationMode.MODE_HEAT
    state: dict[str, Any] = {"on": False, "mode": cool}

    def _turn_on() -> bool:
        """Turn on the way the library does, resuming the remembered mode."""
        if mock_device.current_mode is None:
            return False

        state["on"] = True
        state["mode"] = mock_device.current_mode
        return True

    def _set_mode(value: str) -> None:
        """Set the mode the way the library does, remembered mode included."""
        state["mode"] = value
        mock_device.current_mode = value

    mock_device.is_on = Mock(side_effect=lambda: state["on"])
    mock_device.get_mode = Mock(side_effect=lambda: state["mode"])
    mock_device.set_mode = Mock(side_effect=_set_mode)
    mock_device.turn_on = Mock(side_effect=_turn_on)
    mock_device.turn_off = Mock(side_effect=lambda: state.update(on=False))
    # The mode the unit was last running in lives on the device and is what a
    # turn-on resumes, so the test reads there whether a refusal left it alone.
    mock_device.get_last_mode = Mock(side_effect=lambda: mock_device.current_mode)
    mock_device.current_mode = cool
    sent: list[dict[str, Any]] = []

    async def _refused(device: Mock) -> WriteResult:
        """Refuse the write and keep the state the cloud last confirmed."""
        sent.append(dict(state))
        state.update({"on": False, "mode": cool})
        mock_device.current_mode = cool
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )

    # The write carried the mode the command asked for, not the remembered one.
    assert sent == [{"on": True, "mode": heat}]
    assert state == {"on": False, "mode": cool}
    assert mock_device.current_mode == cool

    # The next turn-on resumes the mode the unit was running in, not the one the
    # refused request asked for.
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response(ACCEPTED_ANSWER)
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert state["mode"] == cool
    assert hass.states.get(ENTITY_ID).state == HVACMode.COOL


async def test_a_queued_command_does_not_resend_a_refused_value(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
) -> None:
    """A command carries its own value, not the one a refusal left behind.

    The library puts a refused write back to the state the cloud last
    confirmed, and each command sets the value it was asked for inside its own
    turn with the command of the AC, so what goes out is never the value of the
    write ahead of it.
    """

    first_send_started = asyncio.Event()
    release_first_send = asyncio.Event()
    sends = 0
    written: list[int] = []

    async def _refused(device: Mock) -> WriteResult:
        nonlocal sends
        sends += 1
        written.append(device.get_temperature())
        if sends == 1:
            first_send_started.set()
            await release_first_send.wait()

        # The library puts the refused write back on the device.
        temperature["value"] = 22
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_climate(hass, config_entry, mock_api)

    def _set_temperature(value: int) -> Any:
        return hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: value,
            },
            blocking=True,
        )

    first = asyncio.ensure_future(_set_temperature(25))
    await async_wait_until(first_send_started.is_set)

    assert first_send_started.is_set()

    second = asyncio.ensure_future(_set_temperature(27))
    # The queued command waits for its turn: only the first write has started,
    # and the device still carries the value of the command in flight.
    await asyncio.sleep(0)
    assert sends == 1
    assert temperature["value"] == 25

    release_first_send.set()

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await first

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await second

    assert written == [25, 27]
    assert mock_device.get_temperature() == 22


async def test_a_refused_write_republishes_the_restored_attributes(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    temperature: dict[str, int],
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refused write publishes what the device carries after it went back.

    The library puts the refused state back, and another AC can finish polling
    while this AC's write is in flight, so the refresh then caches the value of
    a write the cloud is about to refuse: the entity has to publish what the
    device carries once the write is answered.
    """
    second_fetch_started = asyncio.Event()
    release_second_fetch = asyncio.Event()
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _fetch(device: Mock) -> None:
        """Hold the other AC's fetch, so the refresh finishes mid-write."""
        if device is second_device:
            second_fetch_started.set()
            await release_second_fetch.wait()

    async def _refused(device: Mock) -> WriteResult:
        write_started.set()
        await release_write.wait()
        # The library puts the refused write back on the device.
        temperature["value"] = 22
        return WriteResult.from_response({"status": 0, "data": {"res": 1}})

    mock_api.set_state = AsyncMock(side_effect=_refused)
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    await async_wait_until(second_fetch_started.is_set)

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
    await async_wait_until(write_started.is_set)

    assert write_started.is_set()

    release_second_fetch.set()
    await async_settle()

    # The refresh that just finished published nothing for this AC, because the
    # command had already changed it: the report this AC gets is the one the
    # refusal writes.
    reported_before = hass.states.get(ENTITY_ID).last_reported
    freezer.tick(timedelta(seconds=1))

    release_write.set()

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await command

    assert mock_device.get_temperature() == 22
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
    # The refusal wrote a new state report, rather than leaving the cached value
    # for the next poll to correct.
    assert state.last_reported > reported_before


@pytest.mark.usefixtures("setup_integration")
async def test_rejected_command_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A command the API refuses surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response({"status": 1, "data": {"res": 0}})
    )

    with pytest.raises(HomeAssistantError, match="refused the request"):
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
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
    assert state.attributes[ClimateEntityStateAttribute.CURRENT_TEMPERATURE] == 24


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


async def _async_setup_climate(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """Set up the integration with the climate platform only."""
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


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

    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.SWING_MODE]
        == expected
    )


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
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 22
    )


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
        HomeAssistantError, match="Error communicating with the Electra API"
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
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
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
        HomeAssistantError, match="Error communicating with the Electra API"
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
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 22
    )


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


async def test_a_preset_off_is_not_refused_for_a_unit_without_the_flag(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """Turning the preset off on a unit without the flag is a no-op.

    Such a unit never had Shabat on, and the library leaves a flag the unit does
    not report where it found it, so this request changes nothing instead of
    failing: only asking for Shabat on a unit that has no Shabat is refused.
    """
    mock_device.get_shabat_mode = Mock(return_value=None)
    mock_device.set_shabat_mode = Mock()
    await _async_setup_climate(hass, config_entry, mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: PRESET_NONE,
        },
        blocking=True,
    )

    mock_device.set_shabat_mode.assert_called_once_with(False)
    mock_api.set_state.assert_awaited_once_with(mock_device)
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == PRESET_NONE
    )


async def test_a_command_waits_for_the_fetch_of_its_own_ac(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command of an AC waits for the telemetry fetch already in flight.

    A fetch that started before the command read the state from before it, so
    letting the command through while it runs would have the refresh publish
    that state over the change, and the write would be built on it.
    """
    fetch_started = asyncio.Event()
    release_fetch = asyncio.Event()
    await _async_setup_climate(hass, config_entry, mock_api)

    async def _fetch(device: Mock) -> None:
        """Hold the fetch of the AC, so a command arrives while it runs."""
        fetch_started.set()
        await release_fetch.wait()

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)

    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)
    # The clock is frozen, so a wait_for deadline would never fire: the fetch is
    # waited for with bounded yields and asserted instead.
    await async_wait_until(fetch_started.is_set)

    assert fetch_started.is_set()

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
    await async_settle()

    # The command is queued behind the fetch, so nothing of it has run.
    mock_device.set_temperature.assert_not_called()
    mock_api.set_state.assert_not_awaited()

    release_fetch.set()
    await command

    mock_device.set_temperature.assert_called_once_with(25)
    mock_api.set_state.assert_awaited_once_with(mock_device)


async def test_a_transport_failure_is_reconciled_before_the_next_command(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write whose answer never arrived is asked about, not put back.

    The cloud can take a write whose answer was lost, and it keeps serving the
    state from before it until the API catches up, so the next command waits
    that window out and only then reads what the cloud holds. The library
    answers every transport failure - a timeout included - with its own error,
    and that error does not say whether the cloud took the write.
    """
    order: list[str] = []

    async def _failed(device: Mock) -> WriteResult:
        """Lose the answer, with the write never answered at all."""
        order.append(f"write {device.get_temperature()}")
        raise ElectraApiError("Failed to set state")

    mock_api.set_state = AsyncMock(side_effect=_failed)
    await _async_setup_climate(hass, config_entry, mock_api)

    async def _fetch(device: Mock) -> None:
        """Report the value the cloud holds, which is the one from before."""
        order.append(f"fetch {device.get_temperature()}")
        temperature["value"] = 22

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    order.clear()

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    # The write may have landed, so its value is left on the device.
    assert temperature["value"] == 25
    assert order == ["write 25"]

    async def _sent(device: Mock) -> WriteResult:
        """Take the write and record what it carried."""
        order.append(f"write {device.get_temperature()}")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_sent)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 27,
            },
            blocking=True,
        )
    )

    # The API still serves the state from before the unknown write, so nothing
    # is read back while that window is open.
    await async_settle()

    assert order == ["write 25"]

    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await command

    # The cloud was asked what it holds between the two writes, so the value of
    # the unknown write was never sent again.
    assert order == ["write 25", "fetch 25", "write 27"]
    assert temperature["value"] == 27


@pytest.mark.usefixtures("temperature")
async def test_a_command_is_not_sent_when_the_cloud_cannot_be_read_back(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write nobody can resolve is not built on: the command is refused.

    The device object still carries a value the cloud never confirmed, so a
    command that cannot read the cloud back is refused instead of sending that
    value, and the AC stays unresolved for the next attempt.
    """

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to get state")
    )
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response(ACCEPTED_ANSWER)
    )

    # The window the lost answer opened has passed by now, so the command can
    # read the cloud back straight away.
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    with pytest.raises(HomeAssistantError, match="could not be read back"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 27,
            },
            blocking=True,
        )

    # The refused command wrote nothing, and the AC is still waiting to be
    # resolved before anything is built on it.
    mock_api.set_state.assert_not_awaited()

    with pytest.raises(HomeAssistantError, match="could not be read back"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 27,
            },
            blocking=True,
        )


async def test_a_command_that_raises_keeps_the_telemetry_of_the_refresh(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command that raises before changing anything keeps the telemetry.

    The confirmation an AC carries is dropped when a command changes it, so a
    command that raises before it gets there has to leave it alone: the refresh
    that is still on its way publishes the temperature it fetched instead of
    dropping it.
    """
    target = {"value": 22}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_shabat_mode = Mock(side_effect=AttributeError("no flag"))
    second_fetch_started = asyncio.Event()
    release_second_fetch = asyncio.Event()

    async def _fetch(device: Mock) -> None:
        """Hold the other AC's fetch, so the refresh finishes mid-command."""
        if device is second_device:
            second_fetch_started.set()
            await release_second_fetch.wait()

    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)

    # The AC reports a new temperature, which the refresh fetches and the
    # command that follows must not throw away.
    target["value"] = 23
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)
    await async_wait_until(second_fetch_started.is_set)

    assert second_fetch_started.is_set()

    with pytest.raises(AttributeError, match="no flag"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    release_second_fetch.set()
    await async_settle()

    # The refresh published the temperature it fetched, and the command that
    # raised before changing anything wrote nothing.
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 23
    )
    mock_api.set_state.assert_not_awaited()


@pytest.mark.parametrize(
    "answer",
    [
        {"status": 0, "data": {}},
        {"status": 0, "data": {"res": {}}},
        {"status": False, "data": {"res": False}},
    ],
    ids=["missing-code", "wrong-shaped-code", "bool-code"],
)
async def test_an_unreadable_answer_leaves_the_write_uncertain(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    answer: dict[str, Any],
) -> None:
    """An answer that cannot be read leaves the write open, not refused.

    A response the integration cannot read a status code out of says nothing
    about whether the write landed, so it counts as an answer that never came:
    the next command reads what the cloud holds before it is built on it.
    """
    mock_api.set_state = AsyncMock(return_value=WriteResult.from_response(answer))
    await _async_setup_climate(hass, config_entry, mock_api)

    order: list[str] = []

    async def _fetch(device: Mock) -> None:
        """Report the value the cloud holds, which is the one from before."""
        order.append(f"fetch {device.get_temperature()}")
        temperature["value"] = 22

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)

    with pytest.raises(HomeAssistantError, match="did not answer with a state"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    async def _sent(device: Mock) -> WriteResult:
        """Take the write and record what it carried."""
        order.append(f"write {device.get_temperature()}")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    # The window the unreadable answer opened has passed by now, so the command
    # can read the cloud back straight away.
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    mock_api.set_state = AsyncMock(side_effect=_sent)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 27,
            },
            blocking=True,
        )
    )
    await command

    assert order == ["fetch 25", "write 27"]


@pytest.mark.usefixtures("temperature")
async def test_a_poll_that_answers_after_the_window_resolves_the_write(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll that answers after the window is the answer to the write.

    The cloud serves the state from before a write only until its window ends,
    so a poll that reaches the AC afterwards read what that write left behind,
    and the next command is built on it without a read-back of its own.
    """

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    order: list[str] = []

    async def _fetch(device: Mock) -> None:
        """Report the state the cloud holds, which took the write."""
        order.append("fetch")

    async def _sent(device: Mock) -> WriteResult:
        """Take the write and record that it went out."""
        order.append("write")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    mock_api.set_state = AsyncMock(side_effect=_sent)

    # The poll lands once the window has passed, so it is the answer to the
    # write and the command that follows only writes.
    await async_advance_to_next_poll(hass, freezer)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    assert order == ["fetch", "write"]


async def test_an_accepted_write_survives_the_next_command_of_another_field(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The state read back after a lost answer is what the next command sends.

    Every command carries the whole operation state, so a fan command after an
    unanswered temperature write has to send the temperature the cloud holds -
    the one that write left behind, or the one the cloud applied instead.
    """
    target = {"value": 22}
    speed: dict[str, Any] = {"value": OperationMode.FAN_SPEED_AUTO}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda value: target.update(value=value)
    )
    mock_device.get_fan_speed = Mock(side_effect=lambda: speed["value"])
    mock_device.set_fan_speed = Mock(
        side_effect=lambda value: speed.update(value=value)
    )

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    async def _fetch(device: Mock) -> None:
        """Report the temperature the cloud holds, which is not the one sent."""
        target["value"] = 24

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    sent: list[tuple[int, Any]] = []

    async def _sent(device: Mock) -> WriteResult:
        """Take the write and record the whole state it carried."""
        sent.append((device.get_temperature(), device.get_fan_speed()))
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_sent)
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.FAN_MODE: FAN_HIGH,
        },
        blocking=True,
    )

    # The fan command carried the temperature the cloud was read back for, not
    # the one the unanswered write had left on the device.
    assert sent == [(24, OperationMode.FAN_SPEED_HIGH)]


async def test_a_poll_that_succeeds_does_not_resolve_an_unanswerable_write(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An earlier poll does not answer a write that went out after it.

    The AC stays in the confirmed set of the refresh it was fetched in until the
    next refresh, so a poll that answered before the write was even queued must
    not stand in for the answer to it.
    """

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    await async_advance_to_next_poll(hass, freezer)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    mock_api.get_last_telemtry = AsyncMock(
        side_effect=ElectraApiError("Failed to get state")
    )
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response(ACCEPTED_ANSWER)
    )
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    with pytest.raises(HomeAssistantError, match="could not be read back"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 27,
            },
            blocking=True,
        )

    mock_api.set_state.assert_not_awaited()


async def test_a_poll_inside_the_uncertainty_window_is_skipped(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll landing in the window of an unresolved write is skipped.

    The cloud keeps serving the state from before that write until the window
    ends, so a poll inside it would publish that state over a change the write
    may have made.
    """

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)
    mock_api.get_last_telemtry = AsyncMock()

    freezer.tick(SCAN_INTERVAL_SEC - 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    # The scheduled poll now lands inside the window where the API still serves
    # the state from before the write.
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()


async def test_a_successful_reconcile_publishes_the_state_it_read_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The state a read-back brings in is published before the command runs.

    The read-back replaces what the device carries, and the command that asked
    for it may then never reach the write - it raises on the way - so without
    publishing it the entity keeps its old state until the next poll.
    """
    target = {"value": 20}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda value: target.update(value=value)
    )
    mock_device.set_shabat_mode = Mock(side_effect=AttributeError("no flag"))

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    async def _fetch(device: Mock) -> None:
        """Report the value the cloud holds, which the write did not change."""
        target["value"] = 21

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    freezer.tick(timedelta(seconds=API_DELAY + 1))

    with pytest.raises(AttributeError, match="no flag"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    assert target["value"] == 21
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 21
    )


async def test_an_unexpected_error_leaves_the_write_uncertain_and_says_so(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unexpected failure is not reported as one of the API's own.

    The write may still have landed, so the AC is reconciled before the next
    command, and the cause is logged where it is not mistaken for a failure the
    API answers with.
    """
    mock_api.set_state = AsyncMock(side_effect=AttributeError("no attribute"))
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(
        HomeAssistantError, match="unexpected error occurred while sending"
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert "Unexpected error writing the state of climate.living_room" in caplog.text

    order: list[str] = []

    async def _fetch(device: Mock) -> None:
        """Report the state the cloud holds."""
        order.append("fetch")

    async def _sent(device: Mock) -> WriteResult:
        """Take the write and record that it went out."""
        order.append("write")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    mock_api.set_state = AsyncMock(side_effect=_sent)
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert order == ["fetch", "write"]


async def test_the_shabat_preset_is_offered_once_the_unit_reports_it(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_registry: EntityRegistry,
) -> None:
    """A unit is offered the preset once it reports the flag.

    A unit that does not report the Shabat flag has nothing to switch, so the
    preset is not offered - and a later poll that reports it adds it.
    """
    shabat: dict[str, Any] = {"value": None}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [PRESET_NONE]

    shabat["value"] = False
    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]
    # The registry holds the preset too, so registering the entity with it does
    # not need a second update to add it.
    assert entity_registry.async_get(ENTITY_ID).capabilities[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]


async def test_a_preset_the_read_back_stops_reporting_is_refused(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The Shabat flag is checked again once the command holds the AC.

    The core validates the presets this entity offers before the command takes
    its lock, and the read-back that runs inside it can bring in telemetry that
    no longer reports the flag. Such a unit has no Shabat to switch, so the
    request is refused instead of being written into a state that does not
    carry it.
    """
    shabat: dict[str, Any] = {"value": False}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    async def _fetch(device: Mock) -> None:
        """Report telemetry that no longer carries the Shabat flag."""
        shabat["value"] = None

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response(ACCEPTED_ANSWER)
    )
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    with pytest.raises(
        ServiceValidationError,
        match="does not report the Shabat mode",
    ):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: PRESET_SHABAT,
            },
            blocking=True,
        )

    mock_api.set_state.assert_not_awaited()


async def test_a_top_level_refusal_is_not_an_unreadable_answer(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refusal the API reports at the top level is a refusal.

    The per-request code is what says a single request was turned down, but the
    API also refuses a call at the top level, and such an answer is an explicit
    rejection rather than one nobody can read: the next command goes out without
    reconciling it.
    """
    order: list[str] = []
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response({"status": 1})
    )
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="refused the request"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    async def _fetch(device: Mock) -> None:
        """Report the state the cloud holds."""
        order.append("fetch")

    async def _sent(device: Mock) -> WriteResult:
        """Take the write and record that it went out."""
        order.append("write")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    mock_api.set_state = AsyncMock(side_effect=_sent)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    # The rejection was explicit, so the command that follows is not read back.
    assert order == ["write"]


async def test_a_poll_that_stops_reporting_the_flag_keeps_the_preset_offered(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The offered preset is not retracted by telemetry that omits the flag.

    A capability that appears and disappears with the telemetry would churn the
    entity registry, and a unit does not lose the flag it reported, so it stays
    offered - a request made while the telemetry carries no flag is refused by
    the check the command runs.
    """
    shabat: dict[str, Any] = {"value": False}
    mock_device.get_shabat_mode = Mock(side_effect=lambda: shabat["value"])
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]

    shabat["value"] = None
    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]


async def test_a_unit_that_reported_the_flag_keeps_the_preset_across_a_reload(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The Shabat flag the unit reported is stored and restored.

    A unit does not lose the flag it reported, and a reload whose telemetry
    omits it must not take the preset away: the flag comes back from what the
    entity stored rather than being learned again from one poll.
    """
    await _async_setup_climate(hass, config_entry, mock_api)

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]

    # The telemetry stops carrying the flag the unit had reported.
    mock_device.get_shabat_mode = Mock(return_value=None)
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).attributes[
        ClimateEntityCapabilityAttribute.PRESET_MODES
    ] == [
        PRESET_NONE,
        PRESET_SHABAT,
    ]


async def test_a_toggle_after_a_write_with_no_answer_turns_the_unit_off(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A toggle takes its direction from the state the reconcile found.

    The direction the core picks comes from the published state, and a write
    that went out without an answer leaves that state where it was: the command
    the toggle takes reconciles first, and the unit it finds on is the one the
    toggle turns off rather than on again.
    """
    on = {"value": False}
    mock_device.is_on = Mock(side_effect=lambda: on["value"])
    mock_device.turn_off = Mock(side_effect=lambda: on.update(value=False))
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)

    with pytest.raises(HomeAssistantError, match="Error communicating"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    async def _fetch(device: Mock) -> None:
        """Report the unit on, as the cloud took the write."""
        on["value"] = True

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response(ACCEPTED_ANSWER)
    )

    # The window the lost answer opened has passed.
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    # The state the entity publishes is still the one from before the write.
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.TOGGLE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_device.turn_off.assert_called_once_with()
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF


async def test_a_command_queues_behind_a_write_a_reload_left_in_flight(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A reloaded AC waits for a write the previous coordinator is still sending.

    A reload builds a new coordinator and a new entity, so the lock one takes
    has to be the lock the other holds: otherwise the two write the whole
    operation state of the same AC at once, and the AC ends up with whichever
    write the cloud took last.
    """
    order: list[str] = []
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _blocked(device: Mock) -> WriteResult:
        """Hold the write until the test lets it go."""
        order.append(f"write {device.get_temperature()}")
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_blocked)
    await _async_setup_climate(hass, config_entry, mock_api)

    first = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    # The entry is reloaded while that write is still on its way.
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    # The first write is still held, so the loop is settled by turns rather than
    # by ``async_block_till_done``, which would wait for it.
    await async_settle()

    second = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    try:
        await async_settle()

        # The reloaded AC has written nothing while the first write is still out.
        assert order == ["write 25"]
        assert temperature["value"] == 25
    finally:
        # The first write is held until here, so a regression that let the
        # second one through fails above instead of hanging on the wait.
        release_write.set()

    await first
    # The queued command reconciles once the window the first write opened has
    # passed, so the clock is advanced rather than the window slept out.
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await second
    assert order == ["write 25", "write 27"]


async def test_a_poll_after_a_reload_skips_the_ac_a_command_still_holds(
    hass: HomeAssistant,
    mock_api: Mock,
    second_device: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The AC a command holds is skipped by a refresh, not queued behind it.

    The busy count is shared with the coordinator a reload brings in, so the
    refresh of the reloaded entry passes over the AC an old command still holds
    instead of waiting for the lock that command took. Waiting would hold up the
    telemetry and the availability of every other AC in the same refresh.
    """
    second_temperature = {"value": 22}
    second_device.get_temperature = Mock(
        side_effect=lambda: second_temperature["value"]
    )
    second_device.set_temperature = Mock(
        side_effect=lambda value: second_temperature.update(value=value)
    )

    fetched: list[str] = []
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _blocked(device: Mock) -> WriteResult:
        """Hold the write of the first AC until the test lets it go."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report the state the cloud serves, which the other AC has not seen."""
        fetched.append(device.mac)
        if device.mac == second_device.mac:
            second_temperature["value"] = 24

    mock_api.set_state = AsyncMock(side_effect=_blocked)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    await _async_setup_two_devices(hass, config_entry, mock_api, second_device)

    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    # The entry is reloaded while that command is still on its way.
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    try:
        # The poll of the reloaded entry lands while that command is still out.
        freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
        async_fire_time_changed(hass)
        await async_settle()
    finally:
        release_write.set()
        await command

    # The other AC was fetched and published by that refresh, and the one the
    # command holds was left out of it rather than waited for.
    assert fetched == [second_device.mac]
    assert (
        hass.states.get(OTHER_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 24
    )


async def test_a_command_after_a_reload_inside_the_window_reconciles_first(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command after a reload inside a write's window asks what the cloud holds.

    The devices a reload builds were fetched while the API may still have been
    serving the state from before a write, so what they carry can be that state.
    Building the next command on it would resend a value the AC no longer has,
    so the cloud is asked first, whether the write's answer arrived or not.
    """
    order: list[str] = []

    async def _send(device: Mock) -> WriteResult:
        """Record the state a write carries, and let it land."""
        order.append(f"write {device.get_temperature()}")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Record that the cloud was asked what it holds."""
        order.append(f"fetch {device.get_temperature()}")

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    await _async_setup_climate(hass, config_entry, mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    # The entry is reloaded inside the window where the API still serves the
    # state from before that write.
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    # Past the window the cloud serves the state the write left behind.
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    # The cloud was asked what it holds between the two writes, so the state the
    # reload brought in was not written back.
    assert order == ["write 25", "fetch 25", "write 27"]
    assert temperature["value"] == 27


@pytest.mark.usefixtures("temperature")
async def test_a_snapshot_read_inside_a_write_window_still_asks_the_cloud(
    hass: HomeAssistant,
    mock_api: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device snapshot read inside a write's window is not what the cloud holds.

    The setup fetch can start before a write lands, and the API serves the state
    from before that write until its window ends - so what the fetch reads is not
    the cloud's state, however much of the window has passed by the time the
    replacement is built. The first command asks the cloud instead of sending
    the snapshot's value back.
    """
    sent: list[int] = []
    fresh_temperature = {"value": 22}

    async def _send(device: Mock) -> WriteResult:
        """Record the state a write carries."""
        sent.append(device.get_temperature())
        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report what the cloud holds, which is what that write left."""
        fresh_temperature["value"] = 25

    async def _slow_fetch_devices() -> None:
        """Read the devices while the window of the write is still open.

        Setup takes longer than the window here, so nothing about the clock at
        construction says the snapshot carries the cloud's state.
        """
        freezer.tick(timedelta(seconds=API_DELAY + 1))

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    await _async_setup_climate(hass, config_entry, mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    fresh_device = _fresh_device(device_factory)
    fresh_device.get_temperature = Mock(side_effect=lambda: fresh_temperature["value"])
    fresh_device.set_temperature = Mock(
        side_effect=lambda value: fresh_temperature.update(value=value)
    )
    mock_api.devices = [fresh_device]
    mock_api.fetch_devices = AsyncMock(side_effect=_slow_fetch_devices)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    # The write of the reloaded AC carries the temperature the cloud holds, not
    # the 22 the snapshot was read with.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    assert sent == [25, 25]
    assert mock_api.get_last_telemtry.await_count >= 1


async def test_a_read_back_of_one_coordinator_does_not_answer_for_the_next(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    temperature: dict[str, int],
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """One coordinator's read-back is not another's answer.

    A read-back makes the device object it fetched current and no other, so the
    coordinator a reload brings in still owes one for its own devices - even once
    the command the coordinator it replaced had queued reconciles and clears the
    AC's marker. Without that, the reloaded AC writes the state its device was
    fetched with and undoes a change the cloud had accepted.
    """
    sent: list[int] = []
    fetched: list[str] = []
    write_started = asyncio.Event()
    blocked = asyncio.Event()
    fresh_temperature = {"value": 22}

    async def _send(device: Mock) -> WriteResult:
        """Record the state a write carries."""
        sent.append(device.get_temperature())
        if len(sent) == 1:
            write_started.set()
            await blocked.wait()

        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report what the cloud holds for the device object that was fetched.

        The two device objects carry the same MAC, so they are told apart by
        identity, and what the cloud holds is what the lost write set.
        """
        fetched.append("replaced" if device is mock_device else "reloaded")
        if device is mock_device:
            temperature["value"] = 25
        else:
            fresh_temperature["value"] = 25

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    await _async_setup_climate(hass, config_entry, mock_api)

    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    # A second command of the same AC queues behind that write.
    queued = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_FAN_MODE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
            blocking=True,
        )
    )
    await async_settle()

    # The entry is reloaded while that write is still out, so the device the
    # reload fetches carries the state from before it.
    fresh_device = _fresh_device(device_factory)
    fresh_device.get_temperature = Mock(side_effect=lambda: fresh_temperature["value"])
    fresh_device.set_temperature = Mock(
        side_effect=lambda value: fresh_temperature.update(value=value)
    )
    mock_api.devices = [fresh_device]
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    await async_settle()

    # The write is cancelled, so the cloud may have taken it and the AC is left
    # for its next command to ask about.
    command.cancel()

    with pytest.raises(asyncio.CancelledError):
        await command

    assert temperature["value"] == 25

    # The queued command of the replaced coordinator reconciles first, for the
    # device object it holds, once the window of the lost write has passed.
    await async_settle()
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await async_settle()
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await queued

    assert fetched == ["replaced"]

    # The reloaded AC still owes a read-back of its own: its device was fetched
    # while that write was out, and the fetch above was another coordinator's.
    freezer.tick(timedelta(seconds=API_DELAY + 1))
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_LOW},
        blocking=True,
    )

    assert fetched == ["replaced", "reloaded"]
    # Every write carries the temperature the cloud holds - the last one is not
    # the stale 22 the reloaded device was fetched with.
    assert sent == [25, 25, 25]
    assert fresh_temperature["value"] == 25


async def test_removing_the_entry_drops_the_write_state_it_kept(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """The state a reload keeps does not outlive the entry itself."""
    await _async_setup_climate(hass, config_entry, mock_api)

    assert config_entry.entry_id in hass.data[WRITE_STATES]

    assert await hass.config_entries.async_remove(config_entry.entry_id)

    assert WRITE_STATES not in hass.data


@pytest.mark.usefixtures("temperature")
async def test_the_state_of_a_device_gone_from_the_account_is_pruned(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device that left the account keeps no write state for the reload."""
    await _async_setup_climate(hass, config_entry, mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    assert mock_device.mac in hass.data[WRITE_STATES][config_entry.entry_id]

    # The window of that write is spent before the device leaves the account,
    # and its state holds nothing the next snapshot has to be checked against.
    freezer.tick(timedelta(seconds=API_DELAY + 1))

    mock_api.devices = [device_factory("a8032ab99999", "Kitchen")]

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    assert mock_device.mac not in hass.data[WRITE_STATES][config_entry.entry_id]


async def test_removing_an_entry_that_never_set_up_is_harmless(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Removing an entry nothing ever set up has no state to drop."""
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_remove(config_entry.entry_id)

    assert WRITE_STATES not in hass.data
