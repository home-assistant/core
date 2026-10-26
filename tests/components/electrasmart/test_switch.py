"""Tests for the Electra switches."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from electrasmart.api import ElectraApiError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
)
from homeassistant.components.electrasmart.const import SCAN_INTERVAL_SEC
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import async_advance_to_next_poll

SLEEP_ENTITY_ID = "switch.living_room_sleep"
OTHER_SLEEP_ENTITY_ID = "switch.bedroom_sleep"
CLIMATE_ENTITY_ID = "climate.living_room"


def _wire_sleep_flag(device: Mock) -> dict[str, bool]:
    """Make the mocked setter move the mocked getter, the way the device does.

    ``set_sleep_mode`` writes the flag into the operation state the getter
    reads, so a test that only counts the call would miss a switch that never
    reflects the change it just made.
    """
    state = {"on": False}
    device.get_sleep_mode = Mock(side_effect=lambda: state["on"])
    device.set_sleep_mode = Mock(side_effect=lambda enable: state.update(on=enable))
    return state


async def test_switches(
    hass: HomeAssistant,
    mock_api: Mock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
) -> None:
    """Test the switches of an AC."""
    config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch(
            "homeassistant.components.electrasmart.PLATFORMS",
            [Platform.SWITCH],
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("setup_integration")
async def test_sleep_switch_follows_the_device(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The switch state follows the flag the AC reports."""
    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"

    mock_device.get_sleep_mode = Mock(return_value=True)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(SLEEP_ENTITY_ID).state == "on"


@pytest.mark.parametrize(
    ("service", "expected"),
    [(SERVICE_TURN_ON, "on"), (SERVICE_TURN_OFF, "off")],
)
@pytest.mark.usefixtures("setup_integration")
async def test_set_sleep_mode(
    hass: HomeAssistant,
    mock_device: Mock,
    mock_api: Mock,
    service: str,
    expected: str,
) -> None:
    """Operating the switch sets the flag and sends the new state."""
    _wire_sleep_flag(mock_device)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: SLEEP_ENTITY_ID}, blocking=True
    )

    mock_device.set_sleep_mode.assert_called_once_with(expected == "on")
    mock_api.set_state.assert_awaited_once_with(mock_device)
    assert hass.states.get(SLEEP_ENTITY_ID).state == expected


@pytest.mark.usefixtures("setup_integration")
async def test_command_failure_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A failing command surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(side_effect=ElectraApiError("Failed to set state"))

    with pytest.raises(
        HomeAssistantError, match="Error communicating with Electra API"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("setup_integration")
async def test_refused_command_raises(hass: HomeAssistant, mock_api: Mock) -> None:
    """A command the API refuses surfaces as a Home Assistant error."""
    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 1}})

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("setup_integration")
async def test_refused_command_does_not_become_the_state(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """A refused command is not published as the state.

    ``set_sleep_mode`` writes the flag onto the device before the cloud accepts
    it, so the state has to come from the last accepted value rather than from
    the device, or a rejected command shows up as the state.
    """
    _wire_sleep_flag(mock_device)
    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 1}})

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )

    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"


@pytest.mark.usefixtures("setup_integration")
async def test_refused_command_is_rolled_back_on_the_device(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """A refused sleep write is not left on the device for the next command.

    ``set_sleep_mode`` writes the flag onto the device before the cloud
    accepts it and keeps it there when the write is refused. The device is
    shared with the climate entity, which sends the whole operation state
    again, so a later temperature command would turn sleep on while this
    switch reports it off.
    """
    _wire_sleep_flag(mock_device)
    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 1}})

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )

    assert mock_device.get_sleep_mode() is False

    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 0}})
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
            ClimateServiceArgument.TEMPERATURE: 25,
        },
        blocking=True,
    )

    assert mock_api.set_state.await_args.args[0].get_sleep_mode() is False


@pytest.mark.usefixtures("setup_integration")
async def test_a_refresh_while_a_command_is_in_flight_is_not_published(
    hass: HomeAssistant,
    mock_device: Mock,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refresh that lands mid-write does not publish the pending value.

    The setter writes the flag onto the device before the cloud answers, so a
    refresh that confirms this AC while the write is still in flight reads
    that value rather than the cloud's answer; only the outcome of the command
    itself may put it in the state. The AC is confirmed by a real poll first,
    because ``async_set_updated_data`` notifies the listeners but does not
    confirm the AC.
    """
    _wire_sleep_flag(mock_device)
    coordinator = config_entry.runtime_data

    await async_advance_to_next_poll(hass, freezer)
    assert coordinator.last_refresh_confirmed(mock_device.mac)

    async def _refuse_after_a_refresh(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Let the listeners run while the write is in flight, then refuse it."""
        coordinator.async_set_updated_data(None)
        # Asserted here, with the write still in flight: the rollback puts the
        # state back later, so asserting after the refusal would hide whether
        # this value was published at all.
        assert hass.states.get(SLEEP_ENTITY_ID).state == "off"
        return {"status": 0, "data": {"res": 1}}

    mock_api.set_state = AsyncMock(side_effect=_refuse_after_a_refresh)

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )

    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"


@pytest.mark.usefixtures("setup_integration")
async def test_overlapping_commands_are_serialized(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """Two commands to one AC run one after the other.

    Both write through the same device object, and the refused one puts its
    value back, so without the command lock of the AC the rollback of the
    first command would undo the second one, which the cloud accepted.
    """
    _wire_sleep_flag(mock_device)
    first_send_started = asyncio.Event()
    release_first_send = asyncio.Event()
    sends = 0

    async def _set_state(device: Mock) -> dict[str, Any]:
        nonlocal sends
        sends += 1
        if sends == 1:
            first_send_started.set()
            await release_first_send.wait()
            return {"status": 0, "data": {"res": 1}}

        return {"status": 0, "data": {"res": 0}}

    mock_api.set_state = AsyncMock(side_effect=_set_state)

    def _turn_on() -> Any:
        return hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )

    first = asyncio.ensure_future(_turn_on())
    await asyncio.wait_for(first_send_started.wait(), 5)

    second = asyncio.ensure_future(_turn_on())
    # let the second command reach the lock before the first one is released
    await asyncio.sleep(0)
    release_first_send.set()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await first
    await second

    assert sends == 2
    assert mock_device.get_sleep_mode() is True
    assert hass.states.get(SLEEP_ENTITY_ID).state == "on"


@pytest.mark.usefixtures("setup_integration")
async def test_a_climate_write_waits_for_a_pending_sleep_write(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """A climate command does not send the flag a sleep write is waiting on.

    The sleep write sets the flag before the cloud answers, so a climate
    command that could send the device in between would turn sleep on in the
    cloud even though the sleep command is then refused.
    """
    _wire_sleep_flag(mock_device)
    sleep_send_started = asyncio.Event()
    release_sleep_send = asyncio.Event()
    sends: list[bool] = []

    async def _set_state(device: Mock) -> dict[str, Any]:
        sends.append(device.get_sleep_mode())
        if len(sends) == 1:
            sleep_send_started.set()
            await release_sleep_send.wait()
            return {"status": 0, "data": {"res": 1}}

        return {"status": 0, "data": {"res": 0}}

    mock_api.set_state = AsyncMock(side_effect=_set_state)

    sleep_call = asyncio.ensure_future(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )
    )
    await asyncio.wait_for(sleep_send_started.wait(), 5)

    climate_call = asyncio.ensure_future(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )
    )
    # let the climate command reach the lock before the sleep write is released
    await asyncio.sleep(0)
    release_sleep_send.set()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await sleep_call
    await climate_call

    assert sends == [True, False]


@pytest.mark.usefixtures("setup_integration")
async def test_a_poll_in_flight_does_not_undo_a_command(
    hass: HomeAssistant,
    mock_device: Mock,
    mock_api: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Telemetry the cloud served before a command does not undo it.

    The poll holds the command lock of the AC while it fetches, so a command
    waits for it: the state the cloud served before the command cannot land on
    the device afterwards and be published as the state of an accepted one.
    """
    flag = _wire_sleep_flag(mock_device)
    fetch_started = asyncio.Event()
    release_fetch = asyncio.Event()
    command_sent = asyncio.Event()

    async def _slow_fetch(device: Mock) -> None:
        """Serve the state of the unit as the cloud had it before the command."""
        fetch_started.set()
        await release_fetch.wait()
        flag["on"] = False

    async def _accepted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        command_sent.set()
        return {"status": 0, "data": {"res": 0}}

    mock_api.get_last_telemtry = AsyncMock(side_effect=_slow_fetch)
    mock_api.set_state = AsyncMock(side_effect=_accepted)

    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)
    await asyncio.wait_for(fetch_started.wait(), 5)

    command = asyncio.ensure_future(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )
    )
    # A command that is not serialized with the fetch sends while it is still
    # running, which is what the lock has to prevent. The clock is frozen, so
    # the loop yields instead of waiting on it.
    for _ in range(20):
        if command_sent.is_set():
            break
        await asyncio.sleep(0)

    release_fetch.set()
    await command
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_device.get_sleep_mode() is True
    assert hass.states.get(SLEEP_ENTITY_ID).state == "on"


async def test_a_refused_command_puts_back_the_telemetry_value(
    hass: HomeAssistant,
    mock_device: Mock,
    second_device: Mock,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The value a refused write puts back comes from the device.

    A refresh confirms the ACs one by one and notifies the entities only once
    all of them are in, so the switch can still report the state from before a
    refresh whose telemetry already arrived. Putting that published value back
    would restore a value the cloud had already moved on from.
    """
    flag = _wire_sleep_flag(mock_device)
    second_fetch_started = asyncio.Event()
    release_second_fetch = asyncio.Event()

    async def _fetch(device: Mock) -> None:
        """Report sleep on for this AC, and hold the other one's fetch."""
        if device is second_device:
            second_fetch_started.set()
            await release_second_fetch.wait()
            return

        flag["on"] = True

    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 1}})
    mock_api.devices.append(second_device)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    for _ in range(20):
        if second_fetch_started.is_set():
            break
        await asyncio.sleep(0)

    assert second_fetch_started.is_set()
    # The refresh has not notified the entities yet, so the switch still
    # reports the state from before it while the device carries the answer.
    assert flag["on"] is True
    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )

    release_second_fetch.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert flag["on"] is True
    assert hass.states.get(SLEEP_ENTITY_ID).state == "on"


@pytest.mark.usefixtures("setup_integration")
async def test_a_command_is_refused_when_the_flag_stops_being_reported(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """A unit that stopped reporting the flag cannot be switched.

    The entity stays in the registry when the flag goes away, so the command
    has to be refused instead of writing a value the unit no longer sends and
    publishing it as the state.
    """
    mock_device.get_sleep_mode = Mock(return_value=None)

    with pytest.raises(ServiceValidationError, match="does not report the sleep flag"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )

    mock_device.set_sleep_mode.assert_not_called()
    mock_api.set_state.assert_not_awaited()


@pytest.mark.usefixtures("setup_integration")
async def test_a_cancelled_command_puts_the_flag_back(
    hass: HomeAssistant, mock_device: Mock, mock_api: Mock
) -> None:
    """A command that is cancelled does not leave its flag on the device.

    A cancelled write is as unconfirmed as a refused one, and the flag it set
    would be resent by the next climate command.
    """
    _wire_sleep_flag(mock_device)
    send_started = asyncio.Event()
    blocked = asyncio.Event()

    async def _blocked_send(device: Mock) -> dict[str, Any]:
        send_started.set()
        await blocked.wait()
        return {"status": 0, "data": {"res": 0}}

    mock_api.set_state = AsyncMock(side_effect=_blocked_send)

    command = asyncio.ensure_future(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )
    )
    for _ in range(20):
        if send_started.is_set():
            break
        await asyncio.sleep(0)

    assert send_started.is_set()

    command.cancel()

    with pytest.raises(asyncio.CancelledError):
        await command

    assert mock_device.get_sleep_mode() is False


async def test_a_busy_ac_does_not_hold_up_the_poll_of_the_others(
    hass: HomeAssistant,
    mock_device: Mock,
    second_device: Mock,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A poll publishes the other units while one AC is writing.

    The refresh awaits every fetch before it publishes anything, so a fetch
    that waited for the command lock of a busy AC would hold up the telemetry
    and the availability of the whole account.
    """
    _wire_sleep_flag(mock_device)
    other_flag = _wire_sleep_flag(second_device)
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def _fetch(device: Mock) -> None:
        """Report sleep on for the other AC."""
        if device is second_device:
            other_flag["on"] = True

    async def _refused(device: Mock) -> dict[str, Any]:
        write_started.set()
        await release_write.wait()
        return {"status": 0, "data": {"res": 1}}

    mock_api.set_state = AsyncMock(side_effect=_refused)
    mock_api.devices.append(second_device)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(OTHER_SLEEP_ENTITY_ID).state == "off"

    command = asyncio.ensure_future(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )
    )
    for _ in range(20):
        if write_started.is_set():
            break
        await asyncio.sleep(0)

    assert write_started.is_set()

    mock_api.get_last_telemtry = AsyncMock(side_effect=_fetch)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)

    for _ in range(20):
        await asyncio.sleep(0)

    # The other unit was polled and published while this write is in flight.
    assert hass.states.get(OTHER_SLEEP_ENTITY_ID).state == "on"

    release_write.set()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await command


async def test_a_refused_climate_write_is_not_resent_by_a_sleep_write(
    hass: HomeAssistant,
    mock_device: Mock,
    mock_api: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A refused climate change is put back, so a sleep write cannot apply it.

    The device is sent as a whole, so a change the cloud refused would be
    applied by the next command from another platform.
    """
    _wire_sleep_flag(mock_device)
    target = {"value": 22}
    mock_device.get_temperature = Mock(side_effect=lambda: target["value"])
    mock_device.set_temperature = Mock(
        side_effect=lambda value: target.update(value=value)
    )

    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 1}})
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch(
            "homeassistant.components.electrasmart.PLATFORMS",
            [Platform.SWITCH, Platform.CLIMATE],
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: CLIMATE_ENTITY_ID,
                ClimateServiceArgument.TEMPERATURE: 25,
            },
            blocking=True,
        )

    assert mock_device.get_temperature() == 22

    mock_api.set_state = AsyncMock(return_value={"status": 0, "data": {"res": 0}})
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
        blocking=True,
    )

    assert mock_api.set_state.await_args.args[0].get_temperature() == 22


async def test_a_refused_command_publishes_the_value_it_put_back(
    hass: HomeAssistant,
    mock_device: Mock,
    second_device: Mock,
    mock_api: Mock,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refused write publishes the value it put back, not a stale one.

    This AC fetches sleep on, and the refresh is notified while its turn-off is
    still in flight, so the switch never saw the new value: the value the write
    put back is the one the switch has to report.
    """
    flag = _wire_sleep_flag(mock_device)
    second_fetch_started = asyncio.Event()
    release_second_fetch = asyncio.Event()
    turn_off_started = asyncio.Event()
    release_turn_off = asyncio.Event()

    async def _fetch(device: Mock) -> None:
        """Report sleep on for this AC, and hold the other one's fetch."""
        if device is second_device:
            second_fetch_started.set()
            await release_second_fetch.wait()
            return

        flag["on"] = True

    async def _refused(device: Mock) -> dict[str, Any]:
        turn_off_started.set()
        await release_turn_off.wait()
        return {"status": 0, "data": {"res": 1}}

    mock_api.set_state = AsyncMock(side_effect=_refused)
    mock_api.devices.append(second_device)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"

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
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: SLEEP_ENTITY_ID},
            blocking=True,
        )
    )
    for _ in range(20):
        if turn_off_started.is_set():
            break
        await asyncio.sleep(0)

    assert turn_off_started.is_set()

    # The refresh finishes while the write is in flight, so the value it
    # confirmed is not published.
    release_second_fetch.set()
    # The clock is frozen, so the loop yields until the refresh has notified
    # instead of waiting for the pending command to finish.
    for _ in range(20):
        await asyncio.sleep(0)

    release_turn_off.set()

    with pytest.raises(HomeAssistantError, match="Failed to update"):
        await command

    assert flag["on"] is True
    assert hass.states.get(SLEEP_ENTITY_ID).state == "on"


async def test_unit_without_the_flag_gets_no_switch(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    config_entry: MockConfigEntry,
) -> None:
    """A unit that does not report SLEEP gets no sleep switch."""
    mock_device.get_sleep_mode = Mock(return_value=None)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch(
            "homeassistant.components.electrasmart.PLATFORMS",
            [Platform.SWITCH],
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert SLEEP_ENTITY_ID not in hass.states.async_entity_ids(SWITCH_DOMAIN)


async def test_flag_reported_after_setup_gets_its_switch(
    hass: HomeAssistant,
    mock_api: Mock,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
) -> None:
    """A unit that only reports the flag later gets the switch then."""
    mock_device.get_sleep_mode = Mock(return_value=None)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.electrasmart.ElectraAPI", return_value=mock_api
        ),
        patch(
            "homeassistant.components.electrasmart.PLATFORMS",
            [Platform.SWITCH],
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert SLEEP_ENTITY_ID not in hass.states.async_entity_ids(SWITCH_DOMAIN)

    mock_device.get_sleep_mode = Mock(return_value=False)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"


@pytest.mark.usefixtures("setup_integration")
async def test_flag_that_stops_being_reported_is_unknown(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A flag the unit stops reporting is unknown, not a turned off flag."""
    mock_device.get_sleep_mode = Mock(return_value=True)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(SLEEP_ENTITY_ID).state == "on"

    mock_device.get_sleep_mode = Mock(return_value=None)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(SLEEP_ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.usefixtures("setup_integration")
async def test_disconnected_ac_makes_the_switch_unavailable(
    hass: HomeAssistant,
    mock_device: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An AC that stopped reporting does not expose its cached flags."""
    mock_device.is_disconnected = Mock(return_value=True)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(SLEEP_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_device.is_disconnected = Mock(return_value=False)

    await async_advance_to_next_poll(hass, freezer)

    assert hass.states.get(SLEEP_ENTITY_ID).state == "off"
