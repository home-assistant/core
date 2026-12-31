"""Fixtures for the LibreSync tests."""

from collections.abc import Callable, Generator
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

from aiolibresync import (
    DeviceState,
    DiscoveredDevice,
    LibreSyncClient,
    LssdpInfo,
    NowPlaying,
    PlayState,
    Source,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.libresync.const import DOMAIN
from homeassistant.const import CONF_HOST

HOST = "192.168.1.50"
UDN = "uuid:1a2b3c4d-5e6f-11f0-9193-0123456789ab"
SERIAL = "FAKE0SERIAL000000000"

STATE = DeviceState(
    available=True,
    power=True,
    volume=28,
    muted=False,
    source=Source(index=0, name="Streaming"),
    # The hub's own order, which is not sorted by index.
    sources=(
        Source(index=1, name="USB"),
        Source(index=6, name="HDMI"),
        Source(index=0, name="Streaming"),
    ),
    play_state=PlayState.PAUSED,
    audio_state=PlayState.PAUSED,
    eq_preset=2,
    model="Stereo Hub",
    serial=SERIAL,
    now_playing=NowPlaying(
        title="Track",
        artist="Artist",
        album="Album",
        duration_ms=315000,
        app="TIDAL",
    ),
)

FOUND = DiscoveredDevice(
    host=HOST,
    udn=UDN,
    name="Stereo",
    model="LibreWireless",
    manufacturer="LibreWireless",
    description_url=f"http://{HOST}:38400/description.xml",
)


LS9 = LssdpInfo(
    module="LS9", model="Stereo Hub", firmware="p15262.515.0", media_port=7777
)


@pytest.fixture(autouse=True)
def mock_lssdp() -> Generator[AsyncMock]:
    """Mock the LSSDP query, answered by the original Stereo Hub."""
    lssdp = AsyncMock(return_value=LS9)
    with (
        patch("homeassistant.components.libresync.async_query_lssdp", lssdp),
        patch(
            "homeassistant.components.libresync.config_flow.async_query_lssdp", lssdp
        ),
    ):
        yield lssdp


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.libresync.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry for the hub."""
    return MockConfigEntry(
        domain=DOMAIN, title="Stereo", unique_id=UDN, data={CONF_HOST: HOST}
    )


@pytest.fixture
def mock_probe() -> Generator[AsyncMock]:
    """Mock the control port probe."""
    with patch(
        "homeassistant.components.libresync.config_flow.async_probe",
        return_value=FOUND,
    ) as probe:
        yield probe


@pytest.fixture
def mock_probe_control() -> Generator[AsyncMock]:
    """Mock the control port check of a discovered hub."""
    with patch(
        "homeassistant.components.libresync.config_flow.async_probe_control",
        return_value=True,
    ) as probe:
        yield probe


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock a client that never opens a socket.

    `subscribe` keeps the callbacks, so `push` can publish a state the way the
    hub would.
    """
    client = create_autospec(LibreSyncClient, instance=True)
    client.state = STATE
    client.subscribers = []

    def subscribe(callback: Callable[[DeviceState], None]) -> Callable[[], None]:
        client.subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in client.subscribers:
                client.subscribers.remove(callback)

        return unsubscribe

    client.subscribe = subscribe
    with patch(
        "homeassistant.components.libresync.LibreSyncClient", return_value=client
    ):
        yield client


def push(client: MagicMock, state: DeviceState) -> None:
    """Publish a new state to every subscriber."""
    client.state = state
    for callback in list(client.subscribers):
        callback(state)
