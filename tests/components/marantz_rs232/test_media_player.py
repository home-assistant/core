"""Tests for Marantz 2007-protocol media players."""

import asyncio
from collections.abc import Callable
import math
from pathlib import Path
from unittest.mock import MagicMock, patch

from marantz_rs232 import V2007ReceiverState, V2007Source
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.marantz_rs232.media_player import INPUT_SOURCE_TO_HA
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import load_json

MAIN = "media_player.marantz_receiver"
MULTI = "media_player.marantz_receiver_multi_room"


COMMANDS = [
    ("main", MAIN, MediaPlayerService.TURN_ON, {}, "power_on", ()),
    ("main", MAIN, MediaPlayerService.TURN_OFF, {}, "power_off", ()),
    ("main", MAIN, MediaPlayerService.VOLUME_UP, {}, "volume_up", ()),
    ("main", MAIN, MediaPlayerService.VOLUME_DOWN, {}, "volume_down", ()),
    (
        "main",
        MAIN,
        MediaPlayerService.VOLUME_SET,
        {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        "set_volume",
        (-31.0,),
    ),
    (
        "main",
        MAIN,
        MediaPlayerService.VOLUME_MUTE,
        {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
        "mute_on",
        (),
    ),
    (
        "main",
        MAIN,
        MediaPlayerService.VOLUME_MUTE,
        {MediaPlayerServiceArgument.IS_VOLUME_MUTED: False},
        "mute_off",
        (),
    ),
    (
        "main",
        MAIN,
        MediaPlayerService.SELECT_SOURCE,
        {MediaPlayerServiceArgument.SOURCE: "dvd"},
        "select_source",
        (V2007Source.DVD,),
    ),
    ("multi_room_a", MULTI, MediaPlayerService.TURN_ON, {}, "power_on", ()),
    ("multi_room_a", MULTI, MediaPlayerService.TURN_OFF, {}, "power_off", ()),
    ("multi_room_a", MULTI, MediaPlayerService.VOLUME_UP, {}, "line_volume_up", ()),
    ("multi_room_a", MULTI, MediaPlayerService.VOLUME_DOWN, {}, "line_volume_down", ()),
    (
        "multi_room_a",
        MULTI,
        MediaPlayerService.VOLUME_SET,
        {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        "set_line_volume",
        (-31.0,),
    ),
    (
        "multi_room_a",
        MULTI,
        MediaPlayerService.VOLUME_MUTE,
        {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
        "mute_on",
        (),
    ),
    (
        "multi_room_a",
        MULTI,
        MediaPlayerService.VOLUME_MUTE,
        {MediaPlayerServiceArgument.IS_VOLUME_MUTED: False},
        "mute_off",
        (),
    ),
    (
        "multi_room_a",
        MULTI,
        MediaPlayerService.SELECT_SOURCE,
        {MediaPlayerServiceArgument.SOURCE: "dvd"},
        "select_source",
        (V2007Source.DVD,),
    ),
]


@pytest.mark.usefixtures("init_integration")
async def test_entities_created(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Discover both players from initial queries."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_missing_multi_room(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An unanswered multi-room query must not create a ghost player."""
    mock_receiver.multi_room_a.power = None
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MAIN) is not None
    assert hass.states.get(MULTI) is None


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("power", "expected"), [(True, STATE_ON), (False, STATE_OFF), (None, STATE_UNKNOWN)]
)
async def test_push_state(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    receiver_update: Callable[[V2007ReceiverState | None], None],
    power: bool | None,
    expected: str,
) -> None:
    """Follow pushed state for both players."""
    mock_receiver.main.power = power
    mock_receiver.multi_room_a.power = power
    receiver_update(V2007ReceiverState())
    assert hass.states.get(MAIN).state == expected
    assert hass.states.get(MULTI).state == expected


@pytest.mark.usefixtures("init_integration")
async def test_disconnect_reloads(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    mock_config_entry: MockConfigEntry,
    receiver_update: Callable[[V2007ReceiverState | None], None],
) -> None:
    """Mark both entities unavailable, then reconnect through Home Assistant."""
    reconnect_started = asyncio.Event()
    reconnect_allowed = asyncio.Event()
    connect = mock_receiver.connect.side_effect

    async def reconnect(*, strict: bool = True) -> None:
        reconnect_started.set()
        await reconnect_allowed.wait()
        await connect(strict=strict)

    mock_receiver.connect.side_effect = reconnect
    receiver_update(None)
    await reconnect_started.wait()
    assert hass.states.get(MAIN).state == STATE_UNAVAILABLE
    assert hass.states.get(MULTI).state == STATE_UNAVAILABLE
    reconnect_allowed.set()
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_receiver.connect.await_count == 2
    assert mock_receiver.query_state.await_count == 2
    assert mock_receiver.query_multi_room_a.await_count == 2
    mock_receiver.disconnect.assert_awaited_once()
    assert hass.states.get(MAIN).state == STATE_ON
    assert hass.states.get(MULTI).state == STATE_ON


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("volume", "expected"), [(-40.0, 40 / 98), (None, None), (-math.inf, None)]
)
async def test_volume_state(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    receiver_update: Callable[[V2007ReceiverState | None], None],
    volume: float | None,
    expected: float | None,
) -> None:
    """Never expose the protocol's mute sentinel as infinite volume."""
    mock_receiver.main.volume = volume
    mock_receiver.multi_room_a.line_volume = volume
    receiver_update(V2007ReceiverState())
    assert (
        hass.states.get(MAIN).attributes.get(
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        )
        == expected
    )
    assert (
        hass.states.get(MULTI).attributes.get(
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        )
        == expected
    )


@pytest.mark.usefixtures("init_integration")
async def test_unknown_source(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    receiver_update: Callable[[V2007ReceiverState | None], None],
) -> None:
    """Unrecognized sources have no selected input."""
    mock_receiver.main.input_source = None
    receiver_update(V2007ReceiverState())
    assert (
        MediaPlayerEntityStateAttribute.INPUT_SOURCE
        not in hass.states.get(MAIN).attributes
    )


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("zone", "entity_id", "service", "data", "method", "args"), COMMANDS
)
async def test_commands(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    zone: str,
    entity_id: str,
    service: str,
    data: dict[str, str | bool | float],
    method: str,
    args: tuple[float | V2007Source, ...],
) -> None:
    """Call the player's public API with the converted service parameters."""
    await hass.services.async_call(
        MP_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id, **data}, blocking=True
    )
    getattr(getattr(mock_receiver, zone), method).assert_awaited_once_with(*args)


@pytest.mark.usefixtures("init_integration")
async def test_invalid_source(hass: HomeAssistant) -> None:
    """Reject unsupported input names."""
    with pytest.raises(
        ServiceValidationError, match="Input source nonexistent is not supported"
    ) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: MAIN,
                MediaPlayerServiceArgument.SOURCE: "nonexistent",
            },
            blocking=True,
        )

    assert err.value.translation_key == "invalid_source"


def test_source_translations() -> None:
    """Translate every 2007-protocol input."""
    strings = load_json(Path("homeassistant/components/marantz_rs232/strings.json"))
    declared = strings["entity"]["media_player"]["receiver"]["state_attributes"][
        "source"
    ]["state"]
    assert set(INPUT_SOURCE_TO_HA.values()) == set(declared)
    assert set(INPUT_SOURCE_TO_HA) == set(V2007Source)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("error", [ConnectionError, OSError, TimeoutError])
@pytest.mark.parametrize(
    ("zone", "entity_id", "service", "data", "method", "args"), COMMANDS
)
async def test_command_failure(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    zone: str,
    entity_id: str,
    error: type[Exception],
    service: str,
    data: dict[str, str | bool | float],
    method: str,
    args: tuple[float | V2007Source, ...],
) -> None:
    """Report serial failures as translated action errors for either output."""
    command = getattr(getattr(mock_receiver, zone), method)
    command.side_effect = error("Connection lost")
    with pytest.raises(
        HomeAssistantError, match="Unable to communicate with the receiver"
    ) as err:
        await hass.services.async_call(
            MP_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id, **data}, blocking=True
        )
    command.assert_awaited_once_with(*args)
    assert err.value.translation_key == "communication_error"
    assert isinstance(err.value.__cause__, error)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("zone", "entity_id"), [("main", MAIN), ("multi_room_a", MULTI)]
)
@pytest.mark.parametrize(
    ("source", "code"),
    [("bd", "M"), ("usb", "7"), ("cd", "B"), ("am2", "L")],
)
async def test_other_model_sources(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    receiver_update: Callable[[V2007ReceiverState | None], None],
    zone: str,
    entity_id: str,
    source: str,
    code: str,
) -> None:
    """Offer and select 2007-protocol inputs absent from the tested SR7002."""
    assert source in hass.states.get(entity_id).attributes["source_list"]
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: entity_id, MediaPlayerServiceArgument.SOURCE: source},
        blocking=True,
    )
    getattr(mock_receiver, zone).select_source.assert_awaited_once_with(
        V2007Source(code)
    )
    mock_receiver.main.input_source = V2007Source(code)
    mock_receiver.multi_room_a.input_source = V2007Source(code)
    receiver_update(V2007ReceiverState())
    assert (
        hass.states.get(entity_id).attributes[
            MediaPlayerEntityStateAttribute.INPUT_SOURCE
        ]
        == source
    )


@pytest.mark.parametrize(("power", "expected"), [(True, STATE_ON), (False, STATE_OFF)])
async def test_startup_with_unknown_power(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    mock_config_entry: MockConfigEntry,
    receiver_update: Callable[[V2007ReceiverState | None], None],
    receiver_callbacks: list[Callable[[V2007ReceiverState | None], None]],
    power: bool,
    expected: str,
) -> None:
    """Allow power-on before the receiver reports its initial power state."""
    mock_receiver.main.power = None
    mock_receiver.multi_room_a.power = None
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MAIN).state == STATE_UNKNOWN
    mock_receiver.connect.assert_awaited_once_with(strict=False)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: MAIN},
        blocking=True,
    )
    mock_receiver.main.power_on.assert_awaited_once()

    mock_receiver.main.power = power
    state = V2007ReceiverState()
    state.main.power = power
    receiver_update(state)
    await hass.async_block_till_done()
    assert hass.states.get(MAIN).state == expected
    assert hass.states.get(MULTI) is None

    mock_receiver.multi_room_a.power = power
    state.multi_room_a.power = power
    receiver_update(state)
    receiver_update(state)
    await hass.async_block_till_done()
    assert hass.states.get(MULTI).state == expected
    assert len(hass.states.async_all(MP_DOMAIN)) == 2

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: MULTI},
        blocking=True,
    )
    mock_receiver.multi_room_a.power_on.assert_awaited_once()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    receiver_update(state)
    await hass.async_block_till_done()
    assert hass.states.get(MULTI).state == STATE_UNAVAILABLE
    assert not receiver_callbacks


async def test_multi_room_feedback_during_unload(
    hass: HomeAssistant,
    mock_receiver: MagicMock,
    mock_config_entry: MockConfigEntry,
    receiver_update: Callable[[V2007ReceiverState | None], None],
    entity_registry: er.EntityRegistry,
) -> None:
    """Ignore discovery after platform teardown and discover on the next setup."""
    mock_receiver.multi_room_a.power = None
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def unload_with_feedback(
        entry: MockConfigEntry, platforms: list[Platform]
    ) -> None:
        await unload_platforms(entry, platforms)
        assert entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        mock_receiver.multi_room_a.power = True
        state = V2007ReceiverState()
        state.multi_room_a.power = True
        receiver_update(state)

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=unload_with_feedback,
    ):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(MULTI) is None
    assert hass.states.get(MULTI) is None

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MULTI).state == STATE_ON
    assert len(hass.states.async_all(MP_DOMAIN)) == 2
