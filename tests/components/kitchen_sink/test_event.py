"""The tests for the kitchen_sink event platform."""

from collections.abc import Generator
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from infrared_protocols.commands.nec import NECCommand
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID,
    RECEIVER_ENTITY_ID,
)
from pytest_homeassistant.components.infrared.common import MockInfraredReceiverEntity

from homeassistant import config_entries
from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.components.infrared import InfraredReceivedSignal
from homeassistant.components.kitchen_sink import DOMAIN
from homeassistant.components.kitchen_sink.const import (
    CONF_INFRARED_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    INFRARED_CMD_POWER_ON,
    INFRARED_FAN_ADDRESS,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

ENTITY_RECEIVED_IR_EVENT = "event.living_room_fan_received_ir_event"


@pytest.fixture
def event_only() -> Generator[None]:
    """Enable only the event platform."""
    with patch(
        "homeassistant.components.kitchen_sink.COMPONENTS_WITH_DEMO_PLATFORM",
        [Platform.EVENT],
    ):
        yield


@pytest.fixture
async def config_entry(
    hass: HomeAssistant,
    event_only: None,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
) -> MockConfigEntry:
    """Set up a kitchen_sink config entry with the event platform only."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        subentries_data=[
            config_entries.ConfigSubentryData(
                data={
                    CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID,
                    CONF_INFRARED_RECEIVER_ENTITY_ID: RECEIVER_ENTITY_ID,
                },
                subentry_id="living_room_fan",
                subentry_type="infrared_fan",
                title="Living Room Fan",
                unique_id=None,
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.usefixtures("config_entry")
async def test_event_receives_signal(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the event entity fires for IR signals from the receiver."""
    now = dt_util.parse_datetime("2021-01-09 12:00:00+00:00")
    assert now is not None
    freezer.move_to(now)

    command = NECCommand(
        address=INFRARED_FAN_ADDRESS, command=INFRARED_CMD_POWER_ON, modulation=38000
    )
    raw_timings = command.get_raw_timings()
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=raw_timings)
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_RECEIVED_IR_EVENT)) is not None
    assert state.state == now.isoformat(timespec="milliseconds")
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "power_on"
    assert state.attributes["raw_code"] == raw_timings
    assert (state := hass.states.get(RECEIVER_ENTITY_ID)) is not None
    assert state.state == now.isoformat(timespec="milliseconds")


@pytest.mark.parametrize(
    ("timings", "expected_receiver_state"),
    [
        pytest.param([500, -500, 300, -300], STATE_UNKNOWN, id="not_nec"),
        pytest.param(
            NECCommand(
                address=0x4321, command=INFRARED_CMD_POWER_ON, modulation=38000
            ).get_raw_timings(),
            STATE_UNKNOWN,
            id="other_address",
        ),
        pytest.param(
            NECCommand(
                address=INFRARED_FAN_ADDRESS, command=0x7F, modulation=38000
            ).get_raw_timings(),
            "2026-01-01T12:00:00.000+00:00",
            id="unknown_command",
        ),
    ],
)
@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.usefixtures("config_entry")
async def test_event_ignores_unrecognized_signal(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    timings: list[int],
    expected_receiver_state: str,
) -> None:
    """Test signals that are not a known fan command fire no event."""
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=timings)
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_RECEIVED_IR_EVENT)) is not None
    assert state.state == STATE_UNKNOWN
    assert (state := hass.states.get(RECEIVER_ENTITY_ID)) is not None
    assert state.state == expected_receiver_state


@pytest.mark.usefixtures("config_entry")
async def test_event_resubscribes_after_receiver_reload(
    hass: HomeAssistant,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the event entity resubscribes after the receiver is reloaded."""
    assert (state := hass.states.get(ENTITY_RECEIVED_IR_EVENT)) is not None
    assert state.state != STATE_UNAVAILABLE

    hass.states.async_set(RECEIVER_ENTITY_ID, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert (state := hass.states.get(ENTITY_RECEIVED_IR_EVENT)) is not None
    assert state.state == STATE_UNAVAILABLE

    hass.states.async_set(RECEIVER_ENTITY_ID, STATE_UNKNOWN)
    await hass.async_block_till_done()

    now = dt_util.parse_datetime("2021-01-09 12:00:00+00:00")
    assert now is not None
    freezer.move_to(now)

    command = NECCommand(
        address=INFRARED_FAN_ADDRESS, command=INFRARED_CMD_POWER_ON, modulation=38000
    )
    mock_infrared_receiver_entity._handle_received_signal(
        InfraredReceivedSignal(timings=command.get_raw_timings())
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_RECEIVED_IR_EVENT)) is not None
    assert state.state == now.isoformat(timespec="milliseconds")
