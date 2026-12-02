"""Fixtures for the Cambridge Audio RS-232 integration tests."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from cambridgeaudio_rs232 import AzurReceiver, AzurState
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.cambridgeaudio_rs232.const import DOMAIN
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant

from . import MOCK_DEVICE


class MockReceiver(AzurReceiver):
    """An `AzurReceiver` whose wire transport is entirely mocked.

    The real state-parsing logic in each public method (`power_on`,
    `volume_up`, `select_source`, ...) still runs against scripted replies
    instead of a real serial connection.
    """

    def __init__(self, initial_state: AzurState) -> None:
        """Initialize the mock receiver with a scripted initial state."""
        super().__init__(MOCK_DEVICE)
        self._state = initial_state
        self.sent: list[str] = []
        self.replies: dict[str, str] = {}
        self.connect = AsyncMock(side_effect=self._mock_connect)
        self.disconnect = AsyncMock(side_effect=self._mock_disconnect)
        self.async_send_command = AsyncMock(side_effect=self._mock_send_command)

    async def _mock_connect(self) -> None:
        self._connected = True

    async def _mock_disconnect(self) -> None:
        was_connected = self._connected
        self._connected = False
        if was_connected:
            self._notify(None)

    async def _mock_send_command(
        self, command: str, *, idempotent: bool = True, timeout: float = 3.0
    ) -> str:
        self.sent.append(command)
        reply = self.replies.get(command)
        if reply is None:
            raise AssertionError(f"unscripted command sent to mock receiver: {command}")
        return f"#{reply}"

    def mock_state(self, state: AzurState | None) -> None:
        """Simulate a state push (or a disconnect, with ``state=None``)."""
        if state is not None:
            self._state = state
        self._notify(state)


def _default_state() -> AzurState:
    return AzurState(power=True, volume_db=-30, muted=False)


@pytest.fixture
def initial_receiver_state() -> AzurState:
    """The receiver state at integration setup time."""
    return _default_state()


@pytest.fixture
def mock_receiver(initial_receiver_state: AzurState) -> MockReceiver:
    """A fully mocked receiver."""
    return MockReceiver(initial_receiver_state)


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """A config entry for the mock receiver."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEVICE: MOCK_DEVICE},
        title="Cambridge Audio Azur 640R",
        entry_id="01KPBBPM6WCQ8148EFR0TCG1WW",
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Patch out the real setup so config-flow tests don't touch hardware."""
    with patch(
        "homeassistant.components.cambridgeaudio_rs232.async_setup_entry",
        return_value=True,
    ) as mock_setup:
        yield mock_setup


@pytest.fixture(autouse=True)
def mock_usb_component(hass: HomeAssistant) -> None:
    """Satisfy the manifest's ``dependencies: ["usb"]``.

    This avoids loading the real usb integration.
    """
    hass.config.components.add("usb")


@pytest.fixture
async def init_components(
    hass: HomeAssistant,
    mock_receiver: MockReceiver,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Set up the integration with a fully mocked receiver."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.cambridgeaudio_rs232.AzurReceiver",
        return_value=mock_receiver,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
