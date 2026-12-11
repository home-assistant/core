"""Tests for the Electra Smart climate entity."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import timedelta
from time import monotonic
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
import weakref

from electrasmart.api import SETTLE_DELAY, ElectraApiError, WriteRegistry, WriteResult
from electrasmart.device import OperationMode
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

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
from homeassistant.components.electrasmart.climate import (
    ATTR_LAST_MODE,
    ATTR_LAST_MODE_AT,
)
from homeassistant.components.electrasmart.const import (
    PRESET_NONE,
    PRESET_SHABAT,
    SCAN_INTERVAL_SEC,
)
from homeassistant.components.electrasmart.coordinator import (
    ENTRY_STATES,
    async_entry_state,
)
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_TOKEN, STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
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
LOST_MAC = "a8032ab00000"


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
async def test_a_poll_is_skipped_while_the_api_has_not_caught_up(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll the library reports as not caught up skips the AC.

    The API keeps serving the state from before a write for a few seconds after
    it is answered, and the library is the one that says so: a poll while it
    does would read the state from before the write and publish that over a
    change that landed.
    """
    await _async_setup_climate(hass, config_entry, mock_api)
    mock_api.get_last_telemtry.reset_mock()

    # The command lands a few seconds before the poll that is already due.
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC - 2))
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    # The poll lands while the library reports the state as not caught up.
    mock_api.state_is_settled = Mock(return_value=False)
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The poll was skipped, so it did not read the AC, and the temperature the
    # command set was not published over.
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

    # The AC that refused is named, so a call that targets several units says
    # which one answered.
    with pytest.raises(HomeAssistantError, match="The air conditioner Living Room"):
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


@pytest.mark.usefixtures("freezer")
async def test_a_cancelled_command_is_reconciled_before_the_next_one(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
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
    blocked.set()
    await _async_assert_the_cloud_was_read_between_writes(hass, order)
    assert temperature["value"] == 27
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 27
    )


@pytest.mark.usefixtures("setup_integration", "freezer")
async def test_a_write_in_flight_across_a_reload_is_reconciled_before_the_next_command(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    temperature: dict[str, int],
    device_factory: Callable[[str, str], Mock],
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


@pytest.mark.usefixtures("temperature")
async def test_a_reload_builds_its_client_on_the_registry_the_entry_keeps(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """A reload's client answers for the writes of the client it replaced.

    A write outlives the client that sent it, so the registry that reports what
    became of it outlives the reload too: the client a reload builds is handed
    the registry the entry keeps, and the entry keeps nothing else across it.
    """
    first = await _async_setup_climate(hass, config_entry, mock_api)
    registry = first.call_args.kwargs["writes"]

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    # The reload built a client of its own - and handed it the registry the one
    # it replaced was built with, which is what answers for its writes.
    api_cls.assert_called_once()
    assert api_cls.call_args.kwargs["writes"] is registry


@pytest.mark.usefixtures("temperature")
async def test_a_replaced_token_settles_the_account_before_it_reads_it(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """An entry whose token changed settles the account it kept.

    The registry is the account's rather than the credentials', so a token
    replaced on the same entry leaves the writes it holds where they are - and
    they are settled before the devices are read, so what the entry reads next
    is the state every write left behind.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    order: list[str] = []

    async def _settle() -> None:
        """Record the account being settled."""
        order.append("settle")

    async def _fetch() -> None:
        """Record the devices being read."""
        order.append("fetch")

    mock_api.settle_pending_writes = AsyncMock(side_effect=_settle)
    mock_api.fetch_devices = AsyncMock(side_effect=_fetch)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        hass.config_entries.async_update_entry(
            config_entry, data={**config_entry.data, CONF_TOKEN: "another-token"}
        )
        await hass.async_block_till_done()

    api_cls.assert_called_once()
    assert api_cls.call_args.kwargs["writes"] is registry
    assert order == ["settle", "fetch"]


async def _async_add_the_account_again(
    hass: HomeAssistant, mock_api: Mock, config_entry: MockConfigEntry
) -> tuple[MockConfigEntry, Mock]:
    """Add and set up the account the entry holds, as an entry of its own.

    An account is identified by its unique id rather than by the entry, so the
    entry Home Assistant removed can be added again while the one before it is
    still settling - which is what the state of the account has to survive.
    """
    again = MockConfigEntry(
        domain=config_entry.domain,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
    )
    again.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(again.entry_id)
        await async_settle()

    return again, api_cls


@pytest.mark.usefixtures("temperature")
async def test_a_disabled_entry_waits_for_its_command_and_keeps_nothing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """A disabled entry is settled before it is forgotten.

    A registry and a lock outlive a reload because a command of the coordinator
    the reload replaced may still be on its way, but an entry that is disabled
    is not loaded again on its own: the commands it still has queued or running
    are waited for and what they wrote is settled, and only then does it keep
    nothing.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    # One command, held while the entry is disabled, so the AC has the write
    # state a settle waits on and the wait for it is the command path's rather
    # than a lock this test takes.
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write until the entry is being disabled."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    disabling = asyncio.ensure_future(
        hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    await async_settle()

    # The command still holds the AC, so nothing of the entry has been forgotten
    # and the unload has not finished.
    assert not disabling.done()

    release_write.set()
    await command
    assert await disabling

    # Enabling it again builds a client on a registry of its own: what the entry
    # kept went with it, and the account is settled on the way back in.
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls_again,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, None
        )
        await hass.async_block_till_done()

    assert api_cls_again.call_args.kwargs["writes"] is not registry

    # Removing it afterwards finds nothing left to settle.
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("temperature")
async def test_a_command_that_arrives_while_the_entry_is_forgotten_is_refused(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """A command that arrives while the entry is being forgotten is refused.

    A service call can still hold the entity of an entry that is being unloaded,
    and the state it would queue on is the one that cleanup drops: its write
    would land after the ones that were settled, and the coordinator the entry
    is loaded again with has a lock of its own for the same AC.
    """
    await _async_setup_climate(hass, config_entry, mock_api)
    entity = hass.data[CLIMATE_DOMAIN].get_entity(ENTITY_ID)
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write of the command the entry is disabled with."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)
    mock_api.set_state.reset_mock()

    disabling = asyncio.ensure_future(
        hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    await async_settle()

    # The service call the entity still holds is refused rather than queued on
    # the state the cleanup drops, and nothing of it is written.
    with pytest.raises(HomeAssistantError, match="no longer loaded"):
        await entity.async_set_temperature(temperature=27)

    release_write.set()
    await command
    assert await disabling
    mock_api.set_state.assert_not_awaited()

    # The entity the disable left behind writes nothing now either: the state it
    # queued on is gone, and the coordinator it holds is not the loaded one.
    with pytest.raises(HomeAssistantError, match="no longer loaded"):
        await entity.async_set_temperature(temperature=28)


@pytest.mark.usefixtures("temperature")
async def test_a_cancelled_forget_leaves_the_entry_usable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """A cleanup cancelled before it drops the state leaves the entry usable.

    The entry is gone only once that state is dropped: a disable or a removal
    cancelled while it waits for the command still running leaves the state of an
    entry that can be loaded again, and the commands of that entry are not
    refused by an attempt that did not finish. The unload still finishes rather
    than raising, because an entry Home Assistant left at UNLOAD_IN_PROGRESS has
    no way back.
    """
    await _async_setup_climate(hass, config_entry, mock_api)
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write the cleanup has to wait for."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    disabling = asyncio.ensure_future(
        hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    await async_settle()
    # The cleanup is waiting for that command when it is cancelled.
    assert not disabling.done()
    disabling.cancel()
    await disabling

    # The unload completed, so the entry is not left in the one state it cannot
    # be loaded from.
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    release_write.set()
    await command

    # Enabling it again works, and its commands are not refused: the state they
    # queue on was never dropped, because the cleanup did not get to it.
    mock_api.set_state.reset_mock()
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, None
        )
        await hass.async_block_till_done()

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    assert mock_api.set_state.await_count == 1


async def test_a_disabled_entry_keeps_the_mode_a_queued_command_accepted(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
) -> None:
    """A disable stores the mode a queued command accepted, not the old one.

    The mode a unit resumes to is the account's, and a disable drops the registry
    that keeps it - so the commands are drained before the platforms go, and the
    entity writes what the account holds into Home Assistant's restore state.
    Without that an off and idle unit comes back with no mode at all and its
    next turn-on resumes whatever the fallback is.
    """
    mock_device.current_mode = None
    mock_device.get_last_mode = Mock(return_value=None)
    mock_device.get_shabat_mode = Mock(return_value=None)
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]

    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Accept the write the way the library does, mode and all."""
        write_started.set()
        await release_write.wait()
        registry.remember_confirmed_mode(device.id, OperationMode.MODE_HEAT)
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    # The entry is disabled while that write is still out, so the cleanup waits
    # for the command and the mode reaches the account while it does.
    disabling = asyncio.ensure_future(
        hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    await async_settle()
    release_write.set()
    await command
    await disabling

    # Enabling it again seeds the unit with the mode the account holds.
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, None
        )
        await hass.async_block_till_done()

    assert mock_device.current_mode is OperationMode.MODE_HEAT


@pytest.mark.usefixtures("temperature")
async def test_a_disabled_entry_waits_for_the_write_it_settles(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
) -> None:
    """A disabled entry waits for the writes it settles, not only for its commands.

    A command that has finished still leaves its write to be answered and to be
    given the lag the API serves the state from before it for, and the registry
    the entry holds is what does that: the unload neither finishes nor keeps
    nothing until that has returned.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )
    draining = asyncio.Event()
    release = asyncio.Event()

    async def _write() -> WriteResult:
        """Hold a write of the account, which is what the cleanup waits for."""
        draining.set()
        await release.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    sending = asyncio.ensure_future(
        registry.write(mock_device.mac, asyncio.ensure_future(_write()))
    )

    disabling = asyncio.ensure_future(
        hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    await async_wait_until(draining.is_set)
    await async_settle()

    # The command is over, so the write the account still holds is the only
    # thing left to wait for.
    assert not disabling.done()

    release.set()
    assert await disabling
    await sending


@pytest.mark.usefixtures("temperature")
async def test_a_reload_settles_the_write_the_registry_still_holds(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    mock_device: Mock,
) -> None:
    """A reload settles a write the registry carries, on that same registry.

    The registry belongs to the account, so the client a reload builds answers
    for a write the one it replaced sent: setup settles it before it reads the
    devices, and the entry keeps the same registry across the reload.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    answered = asyncio.Event()
    release = asyncio.Event()
    started = asyncio.Event()
    order: list[str] = []

    async def _write() -> WriteResult:
        """Hold a write of the account until the reload settles it."""
        order.append("write")
        started.set()
        await release.wait()
        answered.set()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    sending = asyncio.ensure_future(
        registry.write(mock_device.mac, asyncio.ensure_future(_write()))
    )

    async def _settle() -> None:
        """Let the write come back, then settle the account."""
        order.append("settle")
        release.set()
        await registry.settle_all()

    mock_api.settle_pending_writes = AsyncMock(side_effect=_settle)
    # The write is out before the reload is asked for, so what is settled is a
    # write already on its way rather than one that has not started.
    await async_wait_until(started.is_set)
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert order == ["write", "settle"]
    assert answered.is_set(), "the reload waited for the write of the account"
    await sending


@pytest.mark.usefixtures("temperature")
async def test_a_cancelled_command_does_not_hold_the_entry_open(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """A command cancelled before it takes its lock still lets the entry unload.

    The cleanup waits for every command of the entry to drop its count, and one
    cancelled while it queued for its lock is one of them: the entry still
    unloads, and keeps nothing, rather than being held open by a command that will
    never write.

    What this covers is the cancelled command being counted while the cleanup
    runs, not the cleanup's own turn between iterations: it passes with and
    without that yield, so it does not pin it.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write, so the command after it queues for the lock."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    first = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    second = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    await async_settle()
    # The second command is queued behind the first: only the write of the first
    # has gone out, and the second has not run to its own.
    assert mock_api.set_state.await_count == 1
    assert not second.done()

    # The second command is cancelled while it waits for the lock, and the entry
    # is disabled before that command has had a turn to drop its count.
    second.cancel()
    disabling = asyncio.ensure_future(
        hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
    )
    release_write.set()

    await first
    assert await disabling

    # The entry keeps nothing once it is disabled, so enabling it again builds a
    # client on a registry of its own rather than the one this entry was given.
    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ) as api_cls_again:
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, None
        )
        await hass.async_block_till_done()

    assert api_cls_again.call_args.kwargs["writes"] is not registry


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

    # The scheduled poll lands while the library reports the state it serves as
    # not caught up with the command.
    mock_api.state_is_settled = Mock(return_value=False)
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()


async def _async_setup_climate(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> Mock:
    """Set up the integration with the climate platform only.

    Returns the patched ``ElectraAPI``, so a test can read what the integration
    handed the client it built (the `writes` registry, say) instead of reaching
    into how the entry keeps its state.
    """
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    return api_cls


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

    # The poll lands while the library reports the state it serves for the
    # commanded AC as not caught up, so only the other AC is fetched.
    mock_api.state_is_settled = Mock(side_effect=lambda device: device is second_device)
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        call.args[0].mac for call in mock_api.get_last_telemtry.await_args_list
    ] == [second_device.mac]

    # Once the library reports the state as caught up, both ACs are polled.
    mock_api.state_is_settled = Mock(return_value=True)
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

    The library reports the state it serves as not caught up while a write of
    the AC is outstanding or its lag has not passed, and a second command can be
    refused inside that time: the device then carries the value of the refused
    command while the poll landing in it skips the AC.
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

    # The scheduled poll lands while the library reports the state as not caught
    # up, so the AC is skipped.
    mock_api.state_is_settled = Mock(return_value=False)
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


async def _async_assert_the_cloud_was_read_between_writes(
    hass: HomeAssistant, order: list[str], first: str = "write 25"
) -> None:
    """Run the next command and check the cloud was read between the two writes.

    What the cases that lose the answer to a first write have in common is the
    command that follows it: it waits out the window the API serves the state
    from before that write in, reads what the cloud holds, and only then writes -
    so the value of the unknown write is never sent again.
    """
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    assert order == [first, "fetch 25", "write 27"]


def _fresh_device(factory: Callable[[str, str], Mock], mode: str | None = None) -> Mock:
    """Return a device object that has not been restored into yet.

    A device the cloud reports a mode for carries the moment it was reported,
    the way the library stamps one, so a test can tell a mode the unit was seen
    in from one it was told.
    """
    device = factory("a8032ab12345", "Living Room")
    device.current_mode = mode
    device.current_mode_at = monotonic() if mode is not None else None
    _follow_current_mode(device)
    return device


async def _answer_write(registry: WriteRegistry, device_id: str) -> None:
    """Leave the registry where an answered write of that device leaves it.

    The library records when a write was sent and when its answer arrived, which
    is what it says the state a caller read at a moment of its own can be
    missing, so the tests put it there through the registry's own write path
    rather than handing a mock a moment of their own.
    """

    async def _answer() -> WriteResult:
        return WriteResult.from_response(ACCEPTED_ANSWER)

    await registry.write(device_id, asyncio.ensure_future(_answer()))
    # The answer's own time is noted by a done callback, so it takes a turn.
    await async_settle()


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


@pytest.mark.usefixtures("freezer")
async def test_a_transport_failure_is_reconciled_before_the_next_command(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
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
    await _async_assert_the_cloud_was_read_between_writes(hass, order)
    assert temperature["value"] == 27


@pytest.mark.usefixtures("temperature", "freezer")
async def test_a_command_is_not_sent_when_the_cloud_cannot_be_read_back(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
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
@pytest.mark.usefixtures("freezer")
async def test_an_unreadable_answer_leaves_the_write_uncertain(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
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
async def test_a_write_the_library_holds_when_its_caller_gives_up_is_still_waited_out(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write the library is still holding is not read past.

    Giving up on a request does not stop it, and the library reports the write as
    pending until its answer arrives - which may be after the window the
    cancellation opened. The API keeps serving the state from before that write
    until the library has caught up with it, so the polls skip the AC rather
    than publish the state the write replaced.
    """

    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))
    await _async_setup_climate(hass, config_entry, mock_api)
    # The request is still on its way when the caller gives up on it, which is
    # what the library reports.
    mock_api.state_is_settled = Mock(return_value=False)
    mock_api.get_last_telemtry = AsyncMock()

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

    # The library holds it across the poll that lands while its answer is still
    # outstanding, so nothing is read - and once the library reports the state
    # as caught up, the poll reads what the write left behind.
    await async_advance_to_next_poll(hass, freezer)

    mock_api.get_last_telemtry.assert_not_awaited()

    mock_api.state_is_settled = Mock(return_value=True)
    await async_advance_to_next_poll(hass, freezer)

    mock_api.get_last_telemtry.assert_awaited()


@pytest.mark.usefixtures("freezer")
async def test_a_reconcile_cancelled_while_asking_leaves_the_write_waited_out(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A cancelled reconcile leaves the write as unresolved as it was.

    The command that reconciles waits for the library to say what became of the
    write, and one cancelled during that wait has learned nothing: the AC is
    still one whose write has to be settled, so the next command asks the
    library about it again before it is built on the device.
    """
    write_started = asyncio.Event()
    asking = asyncio.Event()

    async def _send(device: Mock) -> None:
        """Hold the write, so it can be cancelled while it is out."""
        write_started.set()
        await asyncio.Event().wait()

    async def _pending(device: Mock) -> None:
        """Hold the answer, so the reconcile can be cancelled while it waits."""
        asking.set()
        await asyncio.Event().wait()

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.settle = AsyncMock(side_effect=_pending)
    await _async_setup_climate(hass, config_entry, mock_api)
    # The write the cancellation leaves behind is one the library is still
    # holding, which is what it reports from here.
    mock_api.state_is_settled = Mock(return_value=False)

    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await command

    # The window the cancellation opened passes, and the next command asks the
    # library about the write it is still holding - and is cancelled while it
    # waits for that answer.
    second = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    await async_wait_until(asking.is_set)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    mock_api.get_last_telemtry = AsyncMock()
    mock_api.state_is_settled = Mock(return_value=True)
    # The cancelled reconcile learned nothing, so the AC is still marked and the
    # next command asks the library about the write before it is built.
    mock_api.settle = AsyncMock(return_value=None)
    mock_api.set_state = AsyncMock(
        return_value=WriteResult.from_response(ACCEPTED_ANSWER)
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    mock_api.settle.assert_awaited_once()
    mock_api.get_last_telemtry.assert_awaited()


async def test_a_poll_that_answers_after_the_window_resolves_the_write(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll that answers after the window is the answer to the write.

    The cloud serves the state from before a write only until its window ends,
    so a poll that reaches the AC afterwards read what that write left behind,
    and the next command is built on it without a read-back of its own. A write
    the library is no longer holding is one whose answer already came, so the
    window the cancellation opened is the last one there is to wait for.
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

    # The request came back (as a failure) before the poll, so the library is not
    # holding it any more: the poll that lands once the window has passed is the
    # answer to the write, and the command that follows only writes.
    await async_advance_to_next_poll(hass, freezer)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
        blocking=True,
    )

    assert order == ["fetch", "write"]


@pytest.mark.usefixtures("freezer")
async def test_an_accepted_write_survives_the_next_command_of_another_field(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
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
    """A poll landing while the library has not caught up is skipped.

    The API keeps serving the state from before an unresolved write until the
    library says it has caught up with it, so a poll before that would publish
    the state from before a change the write may have made.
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

    # The scheduled poll lands while the library reports the state as not caught
    # up with the write.
    mock_api.state_is_settled = Mock(return_value=False)
    freezer.tick(3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()


@pytest.mark.usefixtures("freezer")
async def test_a_successful_reconcile_publishes_the_state_it_read_back(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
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


@pytest.mark.usefixtures("freezer")
async def test_an_unexpected_error_leaves_the_write_uncertain_and_says_so(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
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


@pytest.mark.usefixtures("freezer")
async def test_a_preset_the_read_back_stops_reporting_is_refused(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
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

    with pytest.raises(
        ServiceValidationError,
        match="The air conditioner Living Room does not report the Shabat mode",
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


@pytest.mark.usefixtures("freezer")
async def test_a_unit_that_reported_the_flag_keeps_the_preset_across_a_reload(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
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


@pytest.mark.usefixtures("freezer")
async def test_a_toggle_after_a_write_with_no_answer_turns_the_unit_off(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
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


@pytest.mark.usefixtures("freezer")
async def test_a_command_queues_behind_a_write_a_reload_left_in_flight(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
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
    # The queued command asks the library what became of the first write, and
    # reads the cloud back, before it is built.
    await second
    assert order == ["write 25", "write 27"]


@pytest.mark.usefixtures("temperature")
async def test_a_write_that_outlives_the_reload_is_published(
    hass: HomeAssistant,
    mock_api: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
) -> None:
    """A write that outlives the reload is answered for by the live coordinator.

    A command that began before the entry was loaded with another coordinator
    can finish after it, and the entity that ran it is unloaded then: the AC it
    wrote is read back by the one that is live now, so the state the write left
    is published instead of the snapshot the reload fetched before the write was
    answered. Without that the AC would report the snapshot until the next poll.
    """
    sent: list[int] = []
    fresh_temperature = {"value": 22}
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Record the state a write carries, and hold the first one."""
        sent.append(device.get_temperature())
        if len(sent) == 1:
            write_started.set()
            await release_write.wait()

        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report the cloud holding what that write left."""
        device.set_temperature(25)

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

    # The reload builds its own devices while that write is still out, so the
    # snapshot it holds is the one from before the write was answered.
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

    release_write.set()
    await command

    # The live AC is read back and publishes the state the write left: the
    # entity that made it is gone, so its own publish said nothing.
    await hass.async_block_till_done()
    assert (
        hass.states.get(ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 25
    )

    # The next command of the live AC is built on a fresh read of the cloud, not
    # on the snapshot the reload fetched.
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_FAN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.FAN_MODE: FAN_HIGH},
        blocking=True,
    )

    assert sent == [25, 25]


async def test_a_command_of_a_coordinator_the_entry_replaced_is_refused(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A command that reaches the coordinator of a replaced entry is refused.

    The entity that runs it is unloaded, so the device it holds was fetched
    before the live one read its own, and a command built on it would write a
    state the live coordinator has moved past. The entity is gone from the
    platform with its entry, so nothing a service call can make arrives here;
    what does is refused rather than sent.
    """
    await _async_setup_climate(hass, config_entry, mock_api)
    replaced = hass.data[CLIMATE_DOMAIN].get_entity(ENTITY_ID)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    with pytest.raises(HomeAssistantError, match="no longer loaded"):
        await replaced.async_set_temperature(temperature=25)

    assert not mock_api.set_state.called


async def test_a_poll_after_a_reload_skips_the_ac_a_command_still_holds(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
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
    # command holds was left out of it rather than waited for. That AC is read
    # back once the command has finished - the fetch after the refresh - which
    # is what publishes the write the reload could not have seen.
    await hass.async_block_till_done()

    assert fetched == [second_device.mac, mock_device.mac]
    assert (
        hass.states.get(OTHER_ENTITY_ID).attributes[
            ClimateEntityStateAttribute.TARGET_TEMPERATURE
        ]
        == 24
    )


@pytest.mark.usefixtures("freezer")
async def test_a_command_after_a_reload_inside_the_window_reconciles_first(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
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

    # The entry is reloaded while the library reports the state it serves as not
    # caught up with that write, so what the reload reads may be missing it.
    mock_api.state_is_settled = Mock(return_value=False)
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    # Past the window the cloud serves the state the write left behind.
    await _async_assert_the_cloud_was_read_between_writes(hass, order)
    assert temperature["value"] == 27


@pytest.mark.usefixtures("temperature")
async def test_a_snapshot_read_before_a_write_was_answered_still_asks_the_cloud(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A snapshot a write was answered after is not the state the cloud serves.

    The setup fetch reads the devices while a write of the AC is being answered,
    and the moment they are read is taken before that fetch: asked about that
    moment, the library says the state it served then did not have the write, so
    the first command reads the cloud back instead of sending the snapshot's
    value. The fetch outlasts the lag the API serves that state for, so the
    moment the fetch ENDED would have answered the opposite.
    """
    sent: list[int] = []
    fresh_temperature = {"value": 22}
    registry = WriteRegistry()

    async def _send(device: Mock) -> WriteResult:
        """Record the state a write carries."""
        sent.append(device.get_temperature())
        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report what the cloud holds, which is what that write left."""
        fresh_temperature["value"] = 25

    async def _slow_fetch_devices() -> None:
        """Read the devices while a write of the AC is being answered."""
        await _answer_write(registry, mock_device.mac)
        freezer.tick(timedelta(seconds=SETTLE_DELAY))

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    # The library is the one that says whether the state it served at a moment
    # was current, so the mock answers with it rather than with a moment of the
    # test's own choosing.
    mock_api.state_is_settled = Mock(
        side_effect=lambda device, since=None: registry.is_settled(device.mac, since)
    )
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


async def test_a_read_back_is_not_started_for_an_ac_the_coordinator_lost(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
) -> None:
    """An AC this coordinator does not hold is not read back.

    A read-back runs as a command, so one for an AC the account no longer
    reports would leave command state for a MAC this coordinator does not own -
    and what the entry keeps is the state of the ACs it does.
    """
    await _async_setup_climate(hass, config_entry, mock_api)
    mock_api.get_last_telemtry.reset_mock()
    writes = hass.data[ENTRY_STATES][config_entry.unique_id].writes

    config_entry.runtime_data.async_reconcile_after_a_write(LOST_MAC)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_api.get_last_telemtry.assert_not_awaited()
    assert LOST_MAC not in writes


@pytest.mark.usefixtures("freezer")
async def test_a_read_back_of_one_coordinator_does_not_answer_for_the_next(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    temperature: dict[str, int],
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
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
    # device object it holds, once the window of the lost write has passed - and
    # the reloaded AC reads back for itself, because that write went out after
    # its own device was fetched.
    await async_settle()
    await async_settle()
    await queued

    assert fetched == ["replaced", "reloaded"]

    # The reloaded AC reads back for itself before its next command is built.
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


@pytest.mark.usefixtures("temperature")
async def test_a_poll_does_not_wait_for_the_read_back_after_a_write(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A read-back after a write is a command: a poll does not wait for it.

    The AC is counted busy while the read-back runs, so a refresh passes over it
    instead of queueing behind the lock the read-back holds. Waiting would hold
    up the telemetry and the availability of every AC in that refresh, since
    what a refresh fetched is published only once all of them are done.
    """
    readback_started = asyncio.Event()
    release_readback = asyncio.Event()
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    holding = {"value": False}

    async def _send(device: Mock) -> WriteResult:
        """Hold the write of the command that outlives the reload."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Hold the read-back of that write once it is asked for."""
        if holding["value"]:
            readback_started.set()
            await release_readback.wait()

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

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    holding["value"] = True
    release_write.set()
    await command
    await async_wait_until(readback_started.is_set)

    refreshed = asyncio.Event()
    config_entry.runtime_data.async_add_listener(refreshed.set)

    try:
        # The refresh of the reloaded entry passes over the AC, so it finishes
        # while the read-back of that AC is still out. It is waited for through
        # the notification the coordinator sends when a refresh is done, rather
        # than through `hass.async_block_till_done()`: the read-back is a task
        # of its own, so blocking on everything would wait for it too.
        freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
        async_fire_time_changed(hass)
        await async_wait_until(refreshed.is_set)
    finally:
        release_readback.set()
        await hass.async_block_till_done()


async def test_a_setup_that_fails_keeps_no_coordinator(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A setup that fails after the coordinator is built does not keep it.

    Home Assistant runs the entry's unload callbacks without unloading a setup
    that fails partway, so what the coordinator holds - the client, its
    credentials and the devices it fetched - is released there rather than in
    the unload, which is not called for it.
    """
    built: list[weakref.ReferenceType[Any]] = []

    async def _fail(entry: MockConfigEntry, platforms: list[Platform]) -> None:
        """Record the coordinator the entry was given, and fail the setup."""
        built.append(weakref.ref(entry.runtime_data))
        raise RuntimeError("the platform did not set up")

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", _fail),
    ):
        config_entry.add_to_hass(hass)

        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    assert built
    assert built[0]() is None


async def test_a_setup_that_will_be_retried_keeps_the_account_state(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A setup Home Assistant will retry keeps the account's state.

    The retry builds its client on the registry the failed attempt was given,
    so a write that attempt settled is still answered for - and the mode it
    confirmed is the account's when the entities restore, rather than the older
    one the entity that was removed had stored.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]

    mock_api.fetch_devices = AsyncMock(
        side_effect=ElectraApiError("Cannot reach the API")
    )
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls_again,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert not await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.SETUP_RETRY

        # The attempt Home Assistant runs next is built on the same registry.
        mock_api.fetch_devices = AsyncMock()
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert api_cls_again.call_args.kwargs["writes"] is registry


async def test_a_moment_of_an_earlier_run_is_no_moment_of_this_one(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: Mock,
    device_factory: Callable[[str, str], Mock],
) -> None:
    """A moment kept across a restart is not read as a newer one.

    ``time.monotonic()`` starts again with the process, so a moment kept from an
    earlier run can sit ahead of this one's clock. It says nothing about this
    run, so a mode carrying it is weighed as one the unit was told rather than
    as one that was read later than a write of the account's - and the account's
    write, the older of the two, is the mode the unit resumes to.
    """
    # What an earlier run stored: a mode, and a moment from a clock that sat
    # ahead of this one's.
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State(ENTITY_ID, HVACMode.OFF),
                {
                    ATTR_LAST_MODE: HVACMode.COOL,
                    ATTR_LAST_MODE_AT: monotonic() + 1000,
                },
            ),
        ),
    )

    # The unit stops reporting, so the account's mode - the one its write
    # confirmed - is what the library lends the device it is built with.
    told = _fresh_device(device_factory, None)
    told.current_mode = OperationMode.MODE_HEAT
    mock_api.devices = [told]
    # The account's write confirmed HEAT. The stored moment cannot have been read
    # from this run's clock, so it is no moment and does not make the stored mode
    # the newer of the two: the account's mode is the one kept.
    async_entry_state(hass, config_entry).registry.remember_confirmed_mode(
        told.id, OperationMode.MODE_HEAT
    )

    await _async_setup_climate(hass, config_entry, mock_api)

    assert told.current_mode is OperationMode.MODE_HEAT, (
        "a stored moment from an earlier run is not read as a newer one"
    )


async def test_a_setup_cancelled_while_a_write_is_unsettled_keeps_the_state(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A write the API has not caught up with keeps the state of a failed setup.

    A write that was answered is still unsettled until the API has caught up
    with it, and a setup waits for that before it reads the devices. Cancelled
    while it waits, it holds nothing - but the write it was waiting for is still
    out there, and a registry built in the place of this one would let the setup
    that follows write beside it: the account's state is kept for the cleanup
    that finds it settled.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    # A write of the account was answered, and the API is still serving the state
    # from before it.
    await _answer_write(registry, mock_device.id)

    reloading = asyncio.ensure_future(
        hass.config_entries.async_reload(config_entry.entry_id)
    )
    await async_settle()
    assert not reloading.done(), "the setup waits for the write to settle"
    reloading.cancel()
    with suppress(asyncio.CancelledError):
        await reloading

    # The account added again writes through the registry that write is on.
    _, api_cls_again = await _async_add_the_account_again(hass, mock_api, config_entry)

    assert api_cls_again.call_args.kwargs["writes"] is registry, (
        "the write that is still on its way keeps the account's state"
    )


async def test_removing_the_entry_drops_the_write_state_it_kept(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """The state a reload keeps does not outlive the entry itself."""
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]

    assert await hass.config_entries.async_remove(config_entry.entry_id)

    # The account added again builds a client on a registry of its own: what the
    # entry that is gone kept went with it.
    _, api_cls_again = await _async_add_the_account_again(hass, mock_api, config_entry)

    assert api_cls_again.call_args.kwargs["writes"] is not registry


async def test_an_account_added_again_while_the_old_entry_settles_queues_on_it(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """An account added again while the entry before it settles queues on it.

    Home Assistant removes an entry before it awaits its removal, so the same
    account can be loaded again while the writes of the entry before it are
    still being settled. A lock and a registry of its own would let the two
    write one AC at the same time and land in whatever order the cloud answers
    in: the entry that takes the account over waits for the write the old one
    left, and writes through the registry it is settled on.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write the removal has to wait for."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    removing = asyncio.ensure_future(
        hass.config_entries.async_remove(config_entry.entry_id)
    )
    await async_settle()

    # The account is loaded again while that write is still out, and it is the
    # same state: the lock and the registry that write is on.
    _, api_cls_again = await _async_add_the_account_again(hass, mock_api, config_entry)
    assert api_cls_again.call_args.kwargs["writes"] is registry

    # So its command waits for that write rather than writing the AC beside it.
    second = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    await async_settle()
    assert mock_api.set_state.await_count == 1

    release_write.set()
    await command
    await second
    assert await removing

    assert mock_api.set_state.await_count == 2


async def test_a_cancelled_removal_keeps_the_state_its_commands_are_still_on(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A cancelled removal keeps the state its commands are still running on.

    The entry is gone, but the commands it left are not: a lock or a registry
    dropped here is one an account loaded again would not share, so the state
    stays for the setup that follows to settle through and for the cleanup that
    completes to drop.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write the removal has to wait for."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    removing = asyncio.ensure_future(
        hass.config_entries.async_remove(config_entry.entry_id)
    )
    await async_settle()
    # The removal is waiting for that command when it is cancelled.
    assert not removing.done()
    removing.cancel()
    await removing

    release_write.set()
    await command

    # The account added again builds a client on the state the cancelled removal
    # kept: the writes that were still running are on the lock and the registry
    # it is settled through.
    _, api_cls_again = await _async_add_the_account_again(hass, mock_api, config_entry)
    assert api_cls_again.call_args.kwargs["writes"] is registry


async def test_a_setup_still_fetching_keeps_the_state_of_the_account_it_took(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """An account's state is kept for a setup that has not built its coordinator.

    A setup holds the account's state from the moment it asks for it, because it
    awaits the account before it builds the coordinator that becomes the live
    one: an entry removed while that fetch runs would otherwise find nothing
    live on the state and drop the registry the client this setup is building
    already holds, so the writes of that client could never be settled.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]

    fetch_started = asyncio.Event()
    release_fetch = asyncio.Event()

    async def _fetch() -> None:
        """Hold the fetch the setup is waiting on."""
        fetch_started.set()
        await release_fetch.wait()

    mock_api.fetch_devices = AsyncMock(side_effect=_fetch)

    again = MockConfigEntry(
        domain=config_entry.domain,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
    )
    again.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ) as api_cls_again,
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        setting_up = asyncio.ensure_future(
            hass.config_entries.async_setup(again.entry_id)
        )
        await async_wait_until(fetch_started.is_set)

        # The entry before it is removed while that setup is still fetching.
        assert await hass.config_entries.async_remove(config_entry.entry_id)

        release_fetch.set()
        assert await setting_up

        # Reloading it keeps the state its client was built on: the registry the
        # writes of that client are settled through is the one it was given.
        assert await hass.config_entries.async_reload(again.entry_id)
        await async_settle()

    assert api_cls_again.call_args.kwargs["writes"] is registry


async def test_a_load_that_does_not_finish_keeps_the_state_of_a_command_on_it(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A load that does not finish keeps the state a command is still on.

    A reload whose setup fails holds nothing, but the command of the load before
    it may still be running on the locks and the registry of that state - and a
    lock or a registry built in their place would let its write land beside a
    newer one.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write the reload is attempted around."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    # The reload cannot fetch, so it does not finish.
    mock_api.fetch_devices = AsyncMock(side_effect=ElectraApiError("no answer"))
    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert not await hass.config_entries.async_reload(config_entry.entry_id)
        await async_settle()

    release_write.set()
    await command

    # Reloading it again builds on the state that command was still on.
    mock_api.fetch_devices = AsyncMock()
    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ) as api_cls_again:
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await async_settle()

    assert api_cls_again.call_args.kwargs["writes"] is registry


async def test_the_state_of_an_account_goes_when_the_entry_that_took_it_goes(
    hass: HomeAssistant,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """The state of an account goes with the last entry that was on it.

    An entry removed while another is loaded on the account leaves the set of
    holders without leaving itself in it: the entry that took the account over
    is then the only holder, and its own removal drops what nothing holds.
    """
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _send(device: Mock) -> WriteResult:
        """Hold the write the removal has to wait for."""
        write_started.set()
        await release_write.wait()
        return WriteResult.from_response(ACCEPTED_ANSWER)

    mock_api.set_state = AsyncMock(side_effect=_send)
    command = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
            blocking=True,
        )
    )
    await async_wait_until(write_started.is_set)

    removing = asyncio.ensure_future(
        hass.config_entries.async_remove(config_entry.entry_id)
    )
    await async_settle()

    # The account is loaded again while that removal is still settling.
    again, _ = await _async_add_the_account_again(hass, mock_api, config_entry)

    release_write.set()
    await command
    assert await removing

    assert await hass.config_entries.async_remove(again.entry_id)

    # The account added again builds a client on a registry of its own: nothing
    # was left holding the state of the entries that are gone.
    _, api_cls_third = await _async_add_the_account_again(hass, mock_api, again)
    assert api_cls_third.call_args.kwargs["writes"] is not registry


async def test_a_mode_confirmed_after_the_snapshot_is_the_one_stored(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """The account's mode is stored over the snapshot's when it is the newer one.

    A write of ours accepted after the devices were read leaves a mode that read
    cannot carry, and the library is what says so: it answers the account's mode
    only when a write confirmed it after that moment, so the caller stores the
    newer of the two rather than weighing them itself.
    """
    mock_device.current_mode = None
    mock_device.get_last_mode = Mock(return_value=OperationMode.MODE_COOL)
    mock_device.get_shabat_mode = Mock(return_value=None)
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    # A write of ours was accepted after the devices were read, so the account
    # holds a mode the snapshot cannot carry.
    registry.remember_confirmed_mode(mock_device.id, OperationMode.MODE_HEAT)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, None
        )
        await hass.async_block_till_done()

    assert mock_device.current_mode is OperationMode.MODE_HEAT


async def test_a_write_confirmed_after_the_store_is_the_mode_the_unit_keeps(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
) -> None:
    """A write confirmed after this entity stored its mode is the newer one.

    The store is written when the entry is unloaded, and an entry cannot write
    after it has stopped - but another entry on the same account can, and a
    moment from a previous run of Home Assistant is smaller than anything this
    one has seen. The device then already carries the newer mode, and what was
    stored is not put back over it.
    """
    mock_device.current_mode = OperationMode.MODE_COOL
    mock_device.current_mode_at = monotonic()
    mock_device.get_shabat_mode = Mock(return_value=None)
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    # A write of the account's is confirmed, and the clock the entity stores
    # moments with is the one of a run that has since restarted.
    registry.remember_confirmed_mode(mock_device.id, OperationMode.MODE_HEAT)

    told = _fresh_device(device_factory, None)
    told.current_mode = OperationMode.MODE_HEAT
    mock_api.devices = [told]

    with patch(
        "homeassistant.components.electrasmart.climate.monotonic",
        return_value=1000.0,
    ):
        await _async_reload(hass, config_entry, mock_api)

    assert told.current_mode is OperationMode.MODE_HEAT, (
        "the mode confirmed after the store is kept over what was stored"
    )


async def test_a_mode_the_cloud_reported_after_a_write_survives_a_second_reload(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
) -> None:
    """The mode a unit resumes to survives reload after reload.

    A write of ours is the newer mode only until the cloud reports one, so what
    the entry stores is the newer of the two - and the next reload weighs that
    stored mode against the account's again, rather than taking it for a mode
    the unit was merely told and handing the older write back.
    """
    mock_device.current_mode = None
    mock_device.get_last_mode = Mock(return_value=OperationMode.MODE_COOL)
    mock_device.get_shabat_mode = Mock(return_value=None)
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    # A write of ours is accepted, and the cloud reports a mode after it.
    registry.remember_confirmed_mode(mock_device.id, OperationMode.MODE_HEAT)
    mock_device.current_mode = OperationMode.MODE_COOL
    mock_device.current_mode_at = monotonic()

    # The unit stops reporting, so the account's mode - the older one - is what
    # the library lends the device it builds on each reload.
    told = _fresh_device(device_factory, None)
    told.current_mode = OperationMode.MODE_HEAT
    mock_api.devices = [told]

    await _async_reload(hass, config_entry, mock_api)

    assert told.current_mode is OperationMode.MODE_COOL, (
        "the mode the cloud reported after the write is what was stored"
    )

    # The unit is re-added with a device object that has not been restored into
    # yet, carrying the account's older mode and no moment of its own: reusing
    # the one above would skip the restore, because it already carries the
    # moment the first reload put there, and the test could not see the stored
    # moment being lost.
    told = _fresh_device(device_factory, None)
    told.current_mode = OperationMode.MODE_HEAT
    mock_api.devices = [told]

    await _async_reload(hass, config_entry, mock_api)

    assert told.current_mode is OperationMode.MODE_COOL, (
        "and the reload after that keeps it rather than the older write"
    )


async def test_a_mode_the_cloud_reported_after_a_write_is_the_one_stored(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
) -> None:
    """A mode the cloud reports after a write of ours is newer than that write.

    The mode a write confirmed is the newer answer only while the cloud has not
    reported one since: a poll that reports a mode after the write was confirmed
    is the mode the unit is in, and storing the write's would have the unit
    resume a mode it has left. The comparison uses the moment the device carries
    - when the cloud reported the mode - and not the moment the entry was set up,
    which never moves and would go on saying the write is the newer one.

    The unit then stops reporting, so what it resumes is the mode the entry
    stored rather than one the cloud reports, which is where the two answers
    differ.
    """
    mock_device.current_mode = None
    mock_device.get_last_mode = Mock(return_value=OperationMode.MODE_COOL)
    mock_device.get_shabat_mode = Mock(return_value=None)
    api_cls = await _async_setup_climate(hass, config_entry, mock_api)
    registry = api_cls.call_args.kwargs["writes"]
    # A write of ours was accepted, and the cloud has reported a mode since.
    registry.remember_confirmed_mode(mock_device.id, OperationMode.MODE_HEAT)
    mock_device.current_mode = OperationMode.MODE_COOL
    mock_device.current_mode_at = monotonic()

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch("homeassistant.components.electrasmart.PLATFORMS", [Platform.CLIMATE]),
    ):
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, ConfigEntryDisabler.USER
        )
        # The unit stops reporting, so the account's mode - the one the write
        # confirmed - is what the library lends the device it is built with.
        told = _fresh_device(device_factory, None)
        told.current_mode = OperationMode.MODE_HEAT
        mock_api.devices = [told]
        assert await hass.config_entries.async_set_disabled_by(
            config_entry.entry_id, None
        )
        await hass.async_block_till_done()

    assert told.current_mode is OperationMode.MODE_COOL, (
        "the mode the cloud reported after the write is what the unit resumes"
    )


@pytest.mark.usefixtures("temperature", "freezer")
async def test_the_state_of_a_device_gone_from_the_account_is_pruned(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    device_factory: Callable[[str, str], Mock],
    config_entry: MockConfigEntry,
) -> None:
    """A device that left the account keeps no write state for the reload."""
    await _async_setup_climate(hass, config_entry, mock_api)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 25},
        blocking=True,
    )

    mock_api.set_state.assert_awaited_once()

    # The write is settled before the device leaves the account, so its state
    # holds nothing the next snapshot has to be checked against.

    mock_api.devices = [device_factory("a8032ab99999", "Kitchen")]

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)

    assert mock_device.mac not in hass.data[ENTRY_STATES][config_entry.unique_id].writes


async def test_removing_an_entry_that_never_set_up_is_harmless(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Removing an entry nothing ever set up has no state to drop."""
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_remove(config_entry.entry_id)

    assert ENTRY_STATES not in hass.data


@pytest.mark.usefixtures("freezer")
async def test_a_write_still_on_its_way_comes_back_before_the_cloud_is_read(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
) -> None:
    """The library reports the write it kept, and that comes before the read.

    A request whose answer never came can still be applied by the cloud when it
    arrives, so the cloud is not read - and the next command is not written -
    until the library has said what became of it. Otherwise that write could
    land on top of the command this one is about to send.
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

    async def _pending(device: Mock) -> WriteResult:
        """Report what the library made of the kept write."""
        order.append("pending")
        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        """Report the value the cloud holds now that the write has landed."""
        order.append(f"fetch {device.get_temperature()}")
        temperature["value"] = 26

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.settle = AsyncMock(side_effect=_pending)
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
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await command

    blocked.set()
    second = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.TEMPERATURE: 27},
            blocking=True,
        )
    )
    # The command waits for the library to report what became of the write, so
    # the clock is not moved for it.
    await second

    # What the library kept was taken before the cloud was read, and the write
    # that may have been on its way cannot arrive after the next one.
    assert order == ["write 25", "pending", "fetch 25", "write 27"]
    assert temperature["value"] == 27


@pytest.mark.usefixtures("freezer")
async def test_a_write_the_cloud_never_answered_is_left_to_the_read_back(
    hass: HomeAssistant,
    mock_api: Mock,
    temperature: dict[str, int],
    config_entry: MockConfigEntry,
) -> None:
    """A request that died without an answer leaves the window and the read.

    The library reports that failure rather than a result, so what the cloud
    holds is still the only thing that can say whether the write landed - which
    is what the window and the read-back are for.
    """

    write_started = asyncio.Event()
    blocked = asyncio.Event()
    order: list[str] = []

    async def _send(device: Mock) -> WriteResult:
        order.append(f"write {device.get_temperature()}")
        if len(order) == 1:
            write_started.set()
            await blocked.wait()

        return WriteResult.from_response(ACCEPTED_ANSWER)

    async def _fetch(device: Mock) -> None:
        order.append(f"fetch {device.get_temperature()}")
        temperature["value"] = 26

    mock_api.set_state = AsyncMock(side_effect=_send)
    mock_api.settle = AsyncMock(side_effect=ElectraApiError("gone"))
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
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await command

    blocked.set()
    # A request that died without an answer may still have reached the cloud, so
    # the cloud is read for the answer before the next write is built.
    await _async_assert_the_cloud_was_read_between_writes(hass, order)
    assert temperature["value"] == 27
