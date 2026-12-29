"""Tests for the arcam_fmj component."""

from asyncio import CancelledError, Queue
from collections import defaultdict
from collections.abc import AsyncGenerator, Callable, Generator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from arcam.fmj.client import Client
from arcam.fmj.commands import CommandCodes
from arcam.fmj.packets import AmxDuetResponse
from arcam.fmj.state import State
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.arcam_fmj.const import DEFAULT_NAME, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.setup import async_setup_component

MOCK_HOST = "127.0.0.1"
MOCK_PORT = 50000
MOCK_TURN_ON = {
    "service": "switch.turn_on",
    "data": {"entity_id": "switch.test"},
}
MOCK_ENTITY_ID = "media_player.arcam_fmj_127_0_0_1"
MOCK_UUID = "456789abcdef"
MOCK_UDN = f"uuid:01234567-89ab-cdef-0123-{MOCK_UUID}"
MOCK_NAME = f"{DEFAULT_NAME} ({MOCK_HOST})"
MOCK_CONFIG_ENTRY = {CONF_HOST: MOCK_HOST, CONF_PORT: MOCK_PORT}


@pytest.fixture(name="client")
def client_fixture() -> Generator[Mock]:
    """Get a mocked client."""
    client = Mock(Client)
    client.host = MOCK_HOST
    client.port = MOCK_PORT
    client.amxduet = None

    queue = Queue[BaseException | None]()
    state_listeners: dict[int, set[Callable[[CommandCodes], None]]] = defaultdict(set)
    packet_listeners: set[Callable[[Any], None]] = set()

    async def _start():
        client.connected = True

    async def _process():
        result = await queue.get()
        client.connected = False
        if isinstance(result, BaseException):
            raise result

    def _state_listen(zn: int):
        @contextmanager
        def _listen(listener):
            state_listeners[zn].add(listener)
            yield
            state_listeners[zn].remove(listener)

        return _listen

    @contextmanager
    def _listen(listener):
        packet_listeners.add(listener)
        try:
            yield client
        finally:
            packet_listeners.remove(listener)

    @callback
    def _receive_packet(packet: Any) -> None:
        for listener in list(packet_listeners):
            listener(packet)

    @callback
    def _notify_data_updated(zn=1):
        for listener in list(state_listeners[zn]):
            listener(CommandCodes.POWER)

    @callback
    def _notify_connection(exception: Exception | None = None):
        queue.put_nowait(exception)

    client.start.side_effect = _start
    client.process.side_effect = _process
    client.listen.side_effect = _listen
    client.receive_packet = _receive_packet
    client.state_listen = _state_listen
    client.notify_data_updated = _notify_data_updated
    client.notify_connection = _notify_connection

    yield client

    queue.put_nowait(CancelledError())


@pytest.fixture(name="client_class")
def client_class_fixture(client: Mock) -> Generator[Mock]:
    """Patch the Client class to return the mocked client.

    Like the library, the client holds the AMX data it is given until the
    device answers.
    """

    def _create(
        host: str, port: int, *, amxduet: Mapping[str, str] | None = None
    ) -> Mock:
        client.amxduet = AmxDuetResponse(dict(amxduet)) if amxduet else None
        return client

    with patch(
        "homeassistant.components.arcam_fmj.Client", side_effect=_create
    ) as client_class:
        yield client_class


@pytest.fixture(name="state_1")
def state_1_fixture(client: Mock) -> State:
    """Get a mocked state."""
    state = Mock(State)
    state.client = client
    state.zn = 1
    state.listen.side_effect = client.state_listen(1)
    state.get_power.return_value = True
    state.get_volume.return_value = 0.0
    state.get_source.return_value = None
    state.get_source_list.return_value = []
    state.get_incoming_audio_format.return_value = (None, None)
    state.get_incoming_video_parameters.return_value = None
    state.get_incoming_audio_sample_rate.return_value = 0
    state.get_mute.return_value = None
    state.get_decode_modes.return_value = []
    state.get_decode_mode.return_value = None
    state.get_rds_information.return_value = None
    state.get_tuner_frequency_khz.return_value = None
    state.__aenter__ = AsyncMock()
    state.__aexit__ = AsyncMock()
    return state


@pytest.fixture(name="state_2")
def state_2_fixture(client: Mock) -> State:
    """Get a mocked state."""
    state = Mock(State)
    state.client = client
    state.zn = 2
    state.listen.side_effect = client.state_listen(2)
    state.get_power.return_value = True
    state.get_volume.return_value = 0.0
    state.get_source.return_value = None
    state.get_source_list.return_value = []
    state.get_incoming_audio_format.return_value = (None, None)
    state.get_incoming_video_parameters.return_value = None
    state.get_incoming_audio_sample_rate.return_value = 0
    state.get_mute.return_value = None
    state.get_decode_modes.return_value = []
    state.get_decode_mode.return_value = None
    state.get_rds_information.return_value = None
    state.get_tuner_frequency_khz.return_value = None
    state.__aenter__ = AsyncMock()
    state.__aexit__ = AsyncMock()
    return state


@pytest.fixture(name="config_entry_data")
def config_entry_data_fixture() -> dict[str, Any]:
    """Get the data of the mock config entry."""
    return MOCK_CONFIG_ENTRY


@pytest.fixture(name="mock_config_entry")
def mock_config_entry_fixture(
    hass: HomeAssistant, config_entry_data: dict[str, Any]
) -> MockConfigEntry:
    """Get a mock config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=config_entry_data,
        title=MOCK_NAME,
        unique_id=MOCK_UUID,
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture(name="player_setup")
async def player_setup_fixture(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    state_1: State,
    state_2: State,
    client_class: Mock,
) -> AsyncGenerator[None]:
    """Get standard player."""

    def state_mock(cli, zone):
        if zone == 1:
            return state_1
        if zone == 2:
            return state_2
        raise ValueError(f"Unknown player zone: {zone}")

    await async_setup_component(hass, "homeassistant", {})

    with patch(
        "homeassistant.components.arcam_fmj.coordinator.State",
        side_effect=state_mock,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield
