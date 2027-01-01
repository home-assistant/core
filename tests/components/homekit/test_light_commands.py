"""Test the queue that sends the commands of a light one at a time."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.homekit.const import (
    CHAR_BRIGHTNESS,
    CHAR_COLOR_TEMPERATURE,
    CHAR_HUE,
)
from homeassistant.components.homekit.light_commands import (
    CURVE_HOLD_AFTER_OFF,
    CURVE_RETRY_DELAY,
    DATA_LIGHT_COMMANDS,
    LIGHT_CALL_ABANDON_TIMEOUT,
    LIGHT_COMMAND_WAIT_TIMEOUT,
    MAX_ABANDONED_CALLS,
    POWER_CONFIRM_TIMEOUT,
    UNLOADED_QUEUE_LIFETIME,
    LightCommand,
    LightCommandSlot,
    async_drop_light_commands,
    async_get_light_command_slot,
)
from homeassistant.components.light import LightService
from homeassistant.core import HomeAssistant


async def _settle() -> None:
    """Let a released call end and the next one start."""
    await asyncio.sleep(0)
    await asyncio.sleep(0)


class _SlowLight:
    """A light whose calls return only when the test releases them."""

    def __init__(self) -> None:
        """Create a light that has received nothing."""
        self.sent: list[LightCommand] = []
        self.gates: list[asyncio.Event] = []
        self.discard_curve = Mock()

    async def run(self, command: LightCommand) -> bool:
        """Receive a command and hold it."""
        gate = asyncio.Event()
        self.sent.append(command)
        self.gates.append(gate)
        await gate.wait()
        return True

    async def finish(self, index: int) -> None:
        """Let one call return."""
        self.gates[index].set()
        await _settle()

    async def finish_all(self) -> None:
        """Let every call return, the ones this starts included."""
        for gate in self.gates:
            gate.set()
            await _settle()


def _manual_write(**char_values: int) -> LightCommand:
    """Build a manual turn-on command."""
    return LightCommand(LightService.TURN_ON, "entry", dict(char_values))


def _brightness(value: int) -> LightCommand:
    return LightCommand(LightService.TURN_ON, "entry", {CHAR_BRIGHTNESS: value})


def _curve_point(mireds: int) -> LightCommand:
    return LightCommand(
        LightService.TURN_ON,
        "entry",
        {CHAR_COLOR_TEMPERATURE: mireds},
        curve=True,
        sets_colour=True,
    )


def _turn_off() -> LightCommand:
    return LightCommand(LightService.TURN_OFF, "entry")


@pytest.fixture
def light() -> _SlowLight:
    """Return a slow light."""
    return _SlowLight()


@pytest.fixture
def slot(hass: HomeAssistant, light: _SlowLight) -> LightCommandSlot:
    """Return the queue of the slow light."""
    slot = LightCommandSlot(hass)
    slot.attach("entry", light.run, light.discard_curve, lambda: None)
    return slot


async def _pass_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await _settle()


async def test_an_idle_queue_sends_at_once(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """Nothing waits when no call is in flight."""
    slot.submit(_brightness(10))

    assert light.sent == [_brightness(10)]
    assert slot.busy
    await light.finish_all()
    assert not slot.busy


async def test_a_busy_queue_keeps_one_command_with_the_newest_intent(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """A slow light builds up no backlog."""
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    slot.submit(_manual_write(**{CHAR_HUE: 120}))
    slot.submit(_brightness(30))
    await light.finish_all()

    assert [command.char_values for command in light.sent] == [
        {CHAR_BRIGHTNESS: 10},
        {CHAR_BRIGHTNESS: 30, CHAR_HUE: 120},
    ]


@pytest.mark.parametrize(
    "commands",
    [
        pytest.param((_turn_off(), _curve_point(300)), id="off-first"),
        pytest.param((_curve_point(300), _turn_off()), id="curve-first"),
    ],
)
async def test_turn_off_takes_priority_over_curve(
    light: _SlowLight,
    slot: LightCommandSlot,
    commands: tuple[LightCommand, LightCommand],
) -> None:
    """A queued turn-off wins regardless of write order."""
    slot.submit(_brightness(10))
    for command in commands:
        slot.submit(command)
    await light.finish_all()

    assert light.sent == [_brightness(10), _turn_off()]
    light.discard_curve.assert_called_once_with()


async def test_queued_manual_hue_takes_priority_over_curve(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """An adaptive temperature cannot overwrite a queued hue."""
    slot.submit(_brightness(10))
    slot.submit(_manual_write(**{CHAR_HUE: 120}))
    slot.submit(_curve_point(300))
    await light.finish_all()

    assert light.sent[1] == _manual_write(**{CHAR_HUE: 120})
    assert light.discard_curve.call_count == 1


async def test_manual_hue_preserves_batched_brightness(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """Discard only the adaptive temperature when a manual hue is queued."""
    slot.submit(_brightness(10))
    slot.submit(_manual_write(**{CHAR_HUE: 120}))
    slot.submit(
        replace(
            _curve_point(300),
            char_values={CHAR_COLOR_TEMPERATURE: 300, CHAR_BRIGHTNESS: 45},
        )
    )
    await light.finish_all()

    assert light.sent == [
        _brightness(10),
        _manual_write(**{CHAR_HUE: 120, CHAR_BRIGHTNESS: 45}),
    ]
    light.discard_curve.assert_called_once_with()


async def test_drop_curve_preserves_queued_brightness(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """Removing the schedule keeps the manual part of a queued write."""
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    slot.submit(_curve_point(300))
    light.discard_curve.assert_not_called()
    slot.drop_curve()
    await light.finish_all()

    assert light.sent == [_brightness(10), _brightness(20)]
    light.discard_curve.assert_called_once_with()


async def test_a_curve_point_that_waits_too_long_expires(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A stale point is not sent after a slow call."""
    slot.submit(_brightness(10))
    slot.submit(_curve_point(300))
    await _pass_time(hass, freezer, LIGHT_COMMAND_WAIT_TIMEOUT)
    await light.finish_all()

    assert light.sent == [_brightness(10)]
    assert light.discard_curve.call_count == 1


async def test_a_call_that_does_not_return_stops_holding_the_queue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """The next command goes, and is repeated when the old call lands."""
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    assert light.sent == [_brightness(10), _brightness(20)]

    await light.finish(1)
    await light.finish(0)
    assert light.sent[2] == _brightness(20)
    await light.finish_all()


async def test_no_curve_point_is_sent_while_an_abandoned_call_is_out(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """Calls of the curve do not pile up on a light that does not answer."""
    slot.submit(_brightness(10))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    slot.submit(_curve_point(300))

    assert light.sent == [_brightness(10)]
    assert light.discard_curve.call_count == 1
    await light.finish_all()


async def test_a_command_recorded_outside_the_queue_is_repeated(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """What was sent around the queue also survives a late call."""
    slot.submit(_brightness(10))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    slot.record(_brightness(40))
    await light.finish(0)

    assert light.sent == [_brightness(10), _brightness(40)]
    await light.finish_all()


async def test_the_replacement_sends_what_waits(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """After attach the waiting command goes to the new accessory."""
    replacement = _SlowLight()
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    slot.attach("entry", replacement.run, replacement.discard_curve, lambda: None)
    await light.finish_all()

    assert light.sent == [_brightness(10)]
    assert replacement.sent == [_brightness(20)]
    await replacement.finish_all()


@pytest.mark.parametrize(
    "confirmable",
    [pytest.param(True, id="on"), pytest.param(False, id="already off")],
)
async def test_the_guards_of_a_turn_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    slot: LightCommandSlot,
    confirmable: bool,
) -> None:
    """The curve waits longer than a colour a person writes."""
    slot.request_turn_off(confirmable=confirmable)
    slot.turn_off_returned()

    assert slot.turn_off_blocks_colour is confirmable
    assert slot.turn_off_blocks_curve is confirmable
    await _pass_time(hass, freezer, POWER_CONFIRM_TIMEOUT)
    assert not slot.turn_off_blocks_colour
    assert slot.turn_off_blocks_curve is confirmable
    await _pass_time(hass, freezer, CURVE_HOLD_AFTER_OFF - POWER_CONFIRM_TIMEOUT)
    assert slot.turn_off_blocks_curve is confirmable


async def test_the_guards_count_from_the_end_of_the_call(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, slot: LightCommandSlot
) -> None:
    """A slow Off does not use up the time left to confirm it."""
    slot.request_turn_off(confirmable=True)
    await _pass_time(hass, freezer, POWER_CONFIRM_TIMEOUT - 1)
    slot.turn_off_returned()
    await _pass_time(hass, freezer, POWER_CONFIRM_TIMEOUT - 1)

    assert slot.turn_off_blocks_colour


async def test_a_forgotten_turn_off_blocks_nothing(slot: LightCommandSlot) -> None:
    """A newer request drops the guards."""
    slot.request_turn_off(confirmable=True)
    slot.forget_turn_off()

    assert not slot.turn_off_blocks_colour
    assert not slot.turn_off_blocks_curve
    assert not slot.in_use


@pytest.mark.parametrize(
    ("entity_on", "is_pending"),
    [pytest.param(False, True, id="off"), pytest.param(True, False, id="on")],
)
async def test_a_turn_on_waits_for_a_light_that_reads_off(
    slot: LightCommandSlot, entity_on: bool, is_pending: bool
) -> None:
    """A light already on sends nothing to confirm it."""
    slot.request_turn_on(entity_on=entity_on)

    assert slot.turn_on_unconfirmed is is_pending


async def test_a_turn_on_waits_while_an_off_may_still_land(
    slot: LightCommandSlot,
) -> None:
    """The on state is stale, and the newer request drops the Off."""
    slot.request_turn_off(confirmable=True)
    slot.request_turn_on(entity_on=True)

    assert slot.turn_on_unconfirmed
    assert not slot.turn_off_blocks_colour
    assert not slot.turn_off_blocks_curve


async def test_an_off_that_was_never_sent_leaves_nothing_to_confirm(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """The light never stopped being on."""
    slot.submit(_brightness(10))
    slot.request_turn_off(confirmable=True)
    slot.submit(_turn_off())
    slot.request_turn_on(entity_on=True)

    assert not slot.turn_on_unconfirmed
    await light.finish_all()


async def test_stale_turn_on_failure_preserves_newer_request(
    slot: LightCommandSlot,
) -> None:
    """Only the latest failure can release the pending turn-on."""
    first = slot.request_turn_on(entity_on=False)
    latest = slot.request_turn_on(entity_on=False)

    slot.power_call_finished(first, None, succeeded=False)
    assert slot.turn_on_unconfirmed
    slot.power_call_finished(latest, None, succeeded=False)
    assert not slot.turn_on_unconfirmed


async def test_stale_turn_off_failure_preserves_newer_request(
    slot: LightCommandSlot,
) -> None:
    """Only the latest failure can unblock colour and schedule writes."""
    first = slot.request_turn_off(confirmable=True)
    latest = slot.request_turn_off(confirmable=True)

    slot.power_call_finished(None, first, succeeded=False)
    assert slot.turn_off_blocks_curve
    assert slot.turn_off_blocks_colour
    slot.power_call_finished(None, latest, succeeded=False)
    assert not slot.turn_off_blocks_curve
    assert not slot.turn_off_blocks_colour


async def test_a_turn_off_is_unsent_only_while_it_waits(
    light: _SlowLight, slot: LightCommandSlot
) -> None:
    """The queue tells a waiting Off from one on its way."""
    slot.submit(_brightness(10))
    slot.submit(_turn_off())
    assert slot.holds_unsent_turn_off_only

    await light.finish(0)
    assert not slot.holds_unsent_turn_off_only
    await light.finish_all()


@pytest.mark.parametrize("adaptive", [True, False])
@pytest.mark.parametrize("second_entry", ["entry", "other entry"])
async def test_the_accessories_of_a_light_share_its_queue(
    hass: HomeAssistant, light: _SlowLight, adaptive: bool, second_entry: str
) -> None:
    """A replacement or another bridge sees what is still in flight."""
    first_slot, second_slot = [
        async_get_light_command_slot(
            hass,
            entry_id,
            "light.demo",
            light.run,
            light.discard_curve,
            lambda: None,
            adaptive=adaptive,
        )
        for entry_id in ("entry", second_entry)
    ]

    assert first_slot is second_slot


async def test_a_plain_replacement_drops_the_curve_left_behind(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """No curve runs on the new accessory."""
    replacement = _SlowLight()
    slot = async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )
    slot.submit(_brightness(10))
    slot.submit(_curve_point(300))
    async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        replacement.run,
        replacement.discard_curve,
        lambda: None,
        adaptive=False,
    )
    await light.finish_all()

    assert light.sent == [_brightness(10)]
    assert not replacement.sent


@pytest.mark.parametrize(
    ("keep_in_use", "is_kept"),
    [pytest.param(True, True, id="unload"), pytest.param(False, False, id="removal")],
)
async def test_dropping_the_queues_of_an_entry(
    hass: HomeAssistant, light: _SlowLight, keep_in_use: bool, is_kept: bool
) -> None:
    """An unload keeps a queue that is in use, a removal does not."""
    slot = async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )
    slot.submit(_brightness(10))
    async_drop_light_commands(hass, "entry", keep_in_use=keep_in_use)
    new_slot = async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )

    assert (new_slot is slot) is is_kept
    await light.finish_all()


async def test_removing_an_entry_discards_what_waits(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """A removed bridge sends nothing more when the call in flight returns."""
    slot = async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=False)
    await light.finish_all()

    assert light.sent == [_brightness(10)]


async def test_removing_an_entry_discards_what_would_be_repeated(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """A late call of a removed bridge does not bring a repeat with it."""
    slot = async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    async_drop_light_commands(hass, "entry", keep_in_use=False)
    await light.finish(1)
    await light.finish_all()

    assert light.sent == [_brightness(10), _brightness(20)]


async def test_removing_an_entry_leaves_what_waits_to_the_other_bridge(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """The light still has a bridge, which sends the request but no curve."""
    other = _SlowLight()
    slot = async_get_light_command_slot(
        hass,
        "entry",
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )
    async_get_light_command_slot(
        hass,
        "other",
        "light.demo",
        other.run,
        other.discard_curve,
        lambda: None,
        adaptive=True,
    )
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    slot.submit(_curve_point(300))
    async_drop_light_commands(hass, "entry", keep_in_use=False)
    await light.finish_all()

    assert light.sent == [_brightness(10)]
    assert other.sent == [_brightness(20)]
    await other.finish_all()


def _expose(hass: HomeAssistant, entry_id: str, light: _SlowLight) -> LightCommandSlot:
    """Expose the light through a bridge."""
    return async_get_light_command_slot(
        hass,
        entry_id,
        "light.demo",
        light.run,
        light.discard_curve,
        lambda: None,
        adaptive=True,
    )


async def test_an_unloaded_bridge_sends_nothing_more(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """Disabling a bridge unloads it, and nothing may take its place."""
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await light.finish_all()

    assert light.sent == [_brightness(10)]


async def test_an_unloaded_bridge_repeats_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """A late call is only corrected by a bridge that is loaded."""
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await light.finish(1)
    await light.finish_all()

    assert light.sent == [_brightness(10), _brightness(20)]


async def test_a_reloaded_bridge_sends_what_waited_while_it_was_unloaded(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """The call it waited for may return before the replacement is there."""
    replacement = _SlowLight()
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await light.finish_all()

    _expose(hass, "entry", replacement)
    # The accessory asks for its queue before it is ready to send.
    assert not replacement.sent
    await _settle()

    assert light.sent == [_brightness(10)]
    assert replacement.sent == [_brightness(20)]
    await replacement.finish_all()


async def test_a_request_made_right_after_a_reload_replaces_what_waited(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """The older request does not go out next to the new one."""
    replacement = _SlowLight()
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await light.finish_all()

    _expose(hass, "entry", replacement).submit(_turn_off())
    await _settle()

    assert replacement.sent == [_turn_off()]
    await replacement.finish_all()


async def test_a_bridge_unloaded_without_the_light_is_not_used_again(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """Its stopped accessory does not send for the bridge removed after it."""
    other = _SlowLight()
    _expose(hass, "entry", light)
    slot = _expose(hass, "other", other)
    slot.submit(replace(_brightness(10), entry_id="other"))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    slot.submit(replace(_brightness(20), entry_id="other"))
    async_drop_light_commands(hass, "other", keep_in_use=False)
    await other.finish_all()

    assert other.sent == [replace(_brightness(10), entry_id="other")]
    assert not light.sent


async def test_a_queue_nobody_takes_over_is_forgotten(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """A bridge enabled again much later does not send an old request."""
    replacement = _SlowLight()
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await light.finish_all()
    await _pass_time(hass, freezer, UNLOADED_QUEUE_LIFETIME)

    assert not hass.data[DATA_LIGHT_COMMANDS]
    assert _expose(hass, "entry", replacement) is not slot
    await _settle()
    assert not replacement.sent


async def test_a_call_still_in_flight_is_not_forgotten_with_the_requests(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """The bridge enabled again corrects the call when it lands."""
    replacement = _SlowLight()
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await _pass_time(hass, freezer, UNLOADED_QUEUE_LIFETIME)

    enabled_again = _expose(hass, "entry", replacement)
    enabled_again.submit(_turn_off())
    await replacement.finish_all()
    assert replacement.sent == [_turn_off()]
    await light.finish_all()

    assert light.sent == [_brightness(10)]
    assert replacement.sent == [_turn_off(), _turn_off()]
    await replacement.finish_all()


async def test_a_queue_is_forgotten_once_its_last_call_returned(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """Nothing stays in memory for a bridge that never comes back."""
    _expose(hass, "entry", light).submit(_brightness(10))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await _pass_time(hass, freezer, UNLOADED_QUEUE_LIFETIME)
    assert hass.data[DATA_LIGHT_COMMANDS]

    await light.finish_all()
    await _pass_time(hass, freezer, UNLOADED_QUEUE_LIFETIME)

    assert not hass.data[DATA_LIGHT_COMMANDS]


async def test_unloading_twice_without_the_light_forgets_its_queue_once(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """The second unload does not leave a timer behind for a later queue."""
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await light.finish_all()
    await _pass_time(hass, freezer, 10)
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await _pass_time(hass, freezer, UNLOADED_QUEUE_LIFETIME - 10)
    assert not hass.data[DATA_LIGHT_COMMANDS]

    newer = _expose(hass, "entry", light)
    await _pass_time(hass, freezer, 10)

    assert hass.data[DATA_LIGHT_COMMANDS] == {"light.demo": newer}


async def test_a_queue_taken_over_is_not_forgotten(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, light: _SlowLight
) -> None:
    """A second reload counts the time again."""
    slot = _expose(hass, "entry", light)
    slot.submit(_brightness(10))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await _pass_time(hass, freezer, UNLOADED_QUEUE_LIFETIME - 1)
    assert _expose(hass, "entry", light) is slot
    slot.submit(_brightness(20))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    await _pass_time(hass, freezer, 2)

    assert _expose(hass, "entry", light) is slot
    await light.finish_all()


async def test_removing_an_unloaded_entry_forgets_its_queue(
    hass: HomeAssistant, light: _SlowLight
) -> None:
    """An entry is unloaded before it is removed."""
    _expose(hass, "entry", light).submit(_brightness(10))
    async_drop_light_commands(hass, "entry", keep_in_use=True)
    async_drop_light_commands(hass, "other", keep_in_use=False)
    assert hass.data[DATA_LIGHT_COMMANDS]

    async_drop_light_commands(hass, "entry", keep_in_use=False)

    assert not hass.data[DATA_LIGHT_COMMANDS]
    await light.finish_all()


async def test_a_late_call_sent_around_the_queue_does_not_have_the_last_word(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """An Off is sent again when the older call it stopped waiting for lands."""
    slot.record(_brightness(10))
    slot.track(
        hass.async_create_task(light.run(_brightness(10)), eager_start=True),
        LightService.TURN_ON,
    )
    slot.submit(_turn_off())
    assert light.sent == [_brightness(10)]
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(1)
    await light.finish(0)
    await _settle()

    assert light.sent == [_brightness(10), _turn_off(), _turn_off()]
    await light.finish_all()


async def test_a_repeat_waits_for_the_calls_sent_around_the_queue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A repeat does not overtake a call that is still on its way."""
    slot.submit(_brightness(10))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    slot.record(_brightness(20))
    slot.track(
        hass.async_create_task(light.run(_brightness(20)), eager_start=True),
        LightService.TURN_ON,
    )
    await light.finish(0)
    assert light.sent == [_brightness(10), _brightness(20)]
    await light.finish(1)
    await _settle()

    assert light.sent == [_brightness(10), _brightness(20), _brightness(20)]
    await light.finish_all()


async def test_each_late_call_sent_around_the_queue_is_corrected_on_its_own(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A call that never returns does not hold back the repeat for another."""
    for brightness in (10, 20):
        slot.track(
            hass.async_create_task(
                light.run(_brightness(brightness)), eager_start=True
            ),
            LightService.TURN_ON,
        )
    slot.submit(_turn_off())
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(2)
    sent_before = [_brightness(10), _brightness(20), _turn_off()]
    assert light.sent == sent_before

    await light.finish(0)
    assert light.sent == [*sent_before, _turn_off()]
    await light.finish(3)
    assert not slot.busy

    await light.finish(1)
    assert light.sent == [*sent_before, _turn_off(), _turn_off()]
    await light.finish_all()


def _send_around(
    hass: HomeAssistant, light: _SlowLight, slot: LightCommandSlot, brightness: int
) -> None:
    """Send a brightness as a plain accessory does, without waiting."""
    command = _brightness(brightness)
    slot.record(command)
    slot.track(
        hass.async_create_task(light.run(command), eager_start=True), command.service
    )


async def test_a_call_that_returned_in_time_is_not_corrected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """Only the call that still hangs is given up on."""
    _send_around(hass, light, slot, 10)
    _send_around(hass, light, slot, 20)
    slot.submit(_turn_off())
    await light.finish(0)
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(2)

    assert light.sent == [_brightness(10), _brightness(20), _turn_off()]
    await light.finish_all()


async def test_the_older_of_two_calls_given_up_on_together_is_corrected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """Each call remembers which requests came after it."""
    slot.submit(_brightness(10))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    _send_around(hass, light, slot, 20)
    _send_around(hass, light, slot, 30)
    slot.submit(_curve_point(300))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(2)
    sent_before = [_brightness(10), _brightness(20), _brightness(30)]
    assert light.sent == sent_before

    await light.finish(1)

    assert light.sent == [*sent_before, _brightness(30)]
    await light.finish_all()


async def test_a_slow_light_is_not_sent_the_same_command_forever(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A repeat that is slow itself asks for no further repeat."""
    slot.submit(_brightness(10))
    slot.submit(_brightness(20))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(0)
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(1)
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(2)

    assert light.sent == [_brightness(10), _brightness(20), _brightness(20)]
    assert not slot.busy
    assert not slot.in_use


@pytest.mark.parametrize(
    "newest",
    [
        pytest.param(_turn_off(), id="off"),
        pytest.param(_brightness(20), id="brightness"),
    ],
)
async def test_the_newest_command_is_repeated_after_an_older_one_lands(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
    newest: LightCommand,
) -> None:
    """Only a call older than the newest request can leave the light behind."""
    slot.submit(_brightness(10))
    slot.submit(newest)
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)

    await light.finish(1)
    assert len(light.sent) == 2
    await light.finish(0)

    assert [(command.service, command.char_values) for command in light.sent] == [
        (command.service, command.char_values)
        for command in (_brightness(10), newest, newest)
    ]
    await light.finish_all()


@pytest.mark.parametrize("first", [_brightness(20), _curve_point(310)])
async def test_curve_expiry_counts_from_latest_point(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
    first: LightCommand,
) -> None:
    """A fresh point survives the previous deadline."""
    slot.submit(_brightness(10))
    slot.submit(first)
    await _pass_time(hass, freezer, LIGHT_COMMAND_WAIT_TIMEOUT - 1)
    slot.submit(_curve_point(320))
    await _pass_time(hass, freezer, 2)
    await light.finish_all()
    assert light.sent[-1].char_values[CHAR_COLOR_TEMPERATURE] == 320


async def test_curve_retries_after_backoff(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A single stuck call cannot disable the schedule indefinitely."""
    slot.submit(_curve_point(300))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await _pass_time(hass, freezer, CURVE_RETRY_DELAY)
    slot.submit(_curve_point(320))
    assert light.sent == [_curve_point(300), _curve_point(320)]
    await light.finish_all()


async def test_stuck_calls_are_bounded(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """At capacity only the latest request waits for a free slot."""
    for number in range(MAX_ABANDONED_CALLS + 2):
        slot.submit(_brightness(10 + number))
        await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    slot.submit(_turn_off())
    assert len(light.sent) == MAX_ABANDONED_CALLS
    await light.finish(0)
    assert light.sent[-1] == _turn_off()
    await light.finish_all()


async def test_removing_group_releases_waiting_member(
    hass: HomeAssistant, light: _SlowLight, slot: LightCommandSlot
) -> None:
    """Removing a bridge cancels its queued group write and releases the member."""
    group = _SlowLight()
    owner = _expose(hass, "entry", group)
    slot.submit(_brightness(10))
    owner.submit_group(_brightness(40), {slot: True})
    slot.submit(_brightness(50))

    async_drop_light_commands(hass, "entry", keep_in_use=False)
    await light.finish_all()

    assert not group.sent
    assert light.sent == [_brightness(10), _brightness(50)]


async def test_group_overrides_only_overlapping_member_fields(
    hass: HomeAssistant, light: _SlowLight, slot: LightCommandSlot
) -> None:
    """A queued hue survives a group dim without restoring stale brightness."""
    slot.submit(_brightness(10))
    slot.submit(_manual_write(**{CHAR_BRIGHTNESS: 40, CHAR_HUE: 120}))
    group = _SlowLight()
    command = _brightness(60)
    owner = _expose(hass, "entry", group)
    owner.submit_group(command, {slot: True})
    await light.finish(0)
    await group.finish_all()
    await light.finish_all()
    assert light.sent[-1].char_values == {CHAR_BRIGHTNESS: 60, CHAR_HUE: 120}


async def test_group_waits_for_capacity_and_coalesces(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A group cannot start a fifth call on a stalled member."""
    group = _SlowLight()
    owner = _expose(hass, "entry", group)
    for level in range(MAX_ABANDONED_CALLS):
        slot.submit(_brightness(10 + level))
        await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    owner.submit_group(_brightness(50), {slot: True})
    owner.submit_group(_brightness(80), {slot: True})
    assert not group.sent
    await light.finish(0)
    assert group.sent == [_brightness(80)]
    await group.finish_all()
    await light.finish_all()


async def test_group_precedes_plain_member_write(
    hass: HomeAssistant, light: _SlowLight, slot: LightCommandSlot
) -> None:
    """A group Off waiting for one bulb precedes another bulb's new On."""
    other = _SlowLight()
    second = LightCommandSlot(hass)
    second.attach("entry", other.run, other.discard_curve, lambda: None)
    group = _SlowLight()
    owner = _expose(hass, "entry", group)
    slot.submit(_brightness(10), parallel=True)
    owner.submit_group(_turn_off(), {slot: True, second: True})
    second.submit(_brightness(40), parallel=True)
    assert not group.sent
    assert not other.sent
    await light.finish_all()
    assert group.sent == [_turn_off()]
    assert not other.sent
    await group.finish_all()
    assert other.sent == [_brightness(40)]
    await other.finish_all()


async def test_member_timeout_preserves_group_correction(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A curve joining a group wait cannot hide the original call."""
    group = _SlowLight()
    owner = _expose(hass, "entry", group)
    slot.submit(_brightness(10), parallel=True)
    owner.submit_group(_brightness(60), {slot: True})
    slot.submit(_curve_point(310))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    assert group.sent == [_brightness(60)]
    await group.finish_all()
    await light.finish(0)
    assert light.sent[-1].char_values == {CHAR_BRIGHTNESS: 60}
    assert light.sent[-1].repeat
    await light.finish_all()


async def test_group_dim_preserves_member_colour_correction(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A late colour is corrected with the new hue and the group brightness."""
    group = _SlowLight()
    owner = _expose(hass, "entry", group)
    slot.submit(_manual_write(**{CHAR_HUE: 10}))
    slot.submit(_manual_write(**{CHAR_HUE: 120}))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(1)
    owner.submit_group(_brightness(60), {slot: True})
    await group.finish_all()
    await light.finish(0)
    assert light.sent[-1].char_values == {CHAR_HUE: 120, CHAR_BRIGHTNESS: 60}
    await light.finish_all()


async def test_replayed_on_gets_fresh_confirmation(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A confirmed On needs a new guard when a late Off forces a replay."""
    slot.submit(_turn_off())
    token = slot.request_turn_on(entity_on=False)
    slot.submit(replace(_brightness(40), turn_on_token=token))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(1)
    slot.forget_turn_on()
    await light.finish(0)
    assert light.sent[-1].turn_on_token != token
    assert slot.turn_on_unconfirmed
    await light.finish_all()


async def test_late_replay_cannot_undo_waiting_group(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    light: _SlowLight,
    slot: LightCommandSlot,
) -> None:
    """A reservation supersedes a correction generated while another member is busy."""
    group = _SlowLight()
    owner = _expose(hass, "entry", group)
    slow = _SlowLight()
    second = LightCommandSlot(hass)
    second.attach("entry", slow.run, slow.discard_curve, lambda: None)
    slot.submit(_brightness(10))
    slot.submit(_brightness(40))
    await _pass_time(hass, freezer, LIGHT_CALL_ABANDON_TIMEOUT)
    await light.finish(1)
    second.submit(_brightness(20))
    owner.submit_group(_brightness(60), {slot: True, second: True})
    await light.finish(0)
    await slow.finish_all()
    await group.finish_all()
    await light.finish_all()
    assert group.sent == [_brightness(60)]
    assert light.sent == [_brightness(10), _brightness(40)]
