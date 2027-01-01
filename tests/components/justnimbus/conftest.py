"""Reusable fixtures for justnimbus tests."""

from collections.abc import Callable, Generator
from datetime import datetime
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

from justnimbus import JustNimbusLocalClient, JustNimbusLocalModel, JustNimbusModel
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.justnimbus.config_flow import DEFAULT_PORT
from homeassistant.components.justnimbus.const import CONF_ZIP_CODE, DOMAIN
from homeassistant.const import CONF_CLIENT_ID, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

FIXTURE_OLD_USER_INPUT = {CONF_CLIENT_ID: "test_id"}
FIXTURE_USER_INPUT = {CONF_CLIENT_ID: "test_id", CONF_ZIP_CODE: "test_zip"}
FIXTURE_UNIQUE_ID = "test_idtest_zip"
FIXTURE_LOCAL_USER_INPUT = {CONF_HOST: "192.168.178.100", CONF_PORT: DEFAULT_PORT}

CLOUD_MODEL_DATA = JustNimbusModel(
    api_version="1.0.0",
    system_last_update=datetime(2026, 12, 30, 12, 0, 0),
    system_flow="0",
    reservoir_capacity=5000.0,
    reservoir_content=3200.0,
    reservoir_temp=11.5,
    pump_type="Submersible",
    pump_pressure=3.1,
    water_saved=12500.0,
    water_used=15000.0,
)

LOCAL_MODEL_DATA = JustNimbusLocalModel(
    waterflow_out=4.5,
    waterflow_in=0.0,
    water_temp=11.8,
    water_pressure=3.2,
    water_height=1420,
    water_volume=2850,
    overflow=False,
    water_used_hour=12.5,
    water_used_24h=145.0,
    water_used_total=45210.5,
    water_added_hour=0.0,
    water_added_24h=20.0,
    water_added_total=3200.0,
    pump_starts_hour=2,
    pump_starts_24h=18,
    pump_starts_total=4321,
    pump_total_minutes=12345,
    system_status="OK",
    system_mode="Auto",
    system_error=0,
    pump_active=False,
    valve_in_active=False,
    valve_out_active=True,
)


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add and set up a JustNimbus config entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


class FakeLocalClient:
    """Test double for JustNimbusLocalClient that records listeners."""

    def __init__(
        self,
        *,
        host: str = "192.168.178.100",
        port: int = DEFAULT_PORT,
        max_payload_bytes: int = 255,
    ) -> None:
        """Initialize the fake local client."""
        self.host = host
        self.port = port
        self.max_payload_bytes = max_payload_bytes
        self.connected = False
        self.state = JustNimbusLocalModel()
        self.state_listeners: set[Callable[[JustNimbusLocalModel], None]] = set()
        self.connection_listeners: set[Callable[[bool], None]] = set()
        self.connect = AsyncMock(side_effect=self._default_connect)
        self.disconnect = AsyncMock(side_effect=self._default_disconnect)
        self.validate_connection = AsyncMock(return_value=LOCAL_MODEL_DATA)

    async def _default_connect(self) -> None:
        """Simulate a successful MQTT handshake."""
        self.push_connection(True)

    async def _default_disconnect(self) -> None:
        """Simulate a clean disconnect."""
        self.connected = False
        self.state = JustNimbusLocalModel()

    def add_listener(
        self, callback: Callable[[JustNimbusLocalModel], None]
    ) -> Callable[[], None]:
        """Register a state listener."""
        self.state_listeners.add(callback)
        return partial(self.state_listeners.discard, callback)

    def add_connection_listener(
        self, callback: Callable[[bool], None]
    ) -> Callable[[], None]:
        """Register a connection listener."""
        self.connection_listeners.add(callback)
        return partial(self.connection_listeners.discard, callback)

    def push_state(self, state: JustNimbusLocalModel) -> None:
        """Simulate a pushed state update from the MQTT broker."""
        self.state = state
        for callback in list(self.state_listeners):
            callback(state)

    def push_connection(self, connected: bool) -> None:
        """Simulate a broker connection state transition."""
        self.connected = connected
        for callback in list(self.connection_listeners):
            callback(connected)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.justnimbus.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_cloud_config_entry() -> MockConfigEntry:
    """Return a mock cloud config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus",
        data=FIXTURE_USER_INPUT,
        unique_id=FIXTURE_UNIQUE_ID,
        entry_id="01JJUSTNIMBUSCLOUD00000001",
    )


@pytest.fixture
def mock_local_config_entry() -> MockConfigEntry:
    """Return a mock local config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="JustNimbus (192.168.178.100)",
        data=FIXTURE_LOCAL_USER_INPUT,
        entry_id="01JJUSTNIMBUSLOCAL00000001",
    )


@pytest.fixture
def mock_cloud_client() -> Generator[MagicMock]:
    """Mock JustNimbusClient."""
    client = MagicMock()
    client.get_data.return_value = CLOUD_MODEL_DATA
    with patch("justnimbus.JustNimbusClient", return_value=client):
        yield client


@pytest.fixture
def mock_local_client() -> Generator[FakeLocalClient]:
    """Mock JustNimbusLocalClient while keeping real constructor validation."""
    real_init = JustNimbusLocalClient.__init__
    client = FakeLocalClient()

    def _build_client(
        host: str,
        port: int = DEFAULT_PORT,
        *,
        max_payload_bytes: int = 255,
    ) -> FakeLocalClient:
        # Exercise real upstream argument validation (host, port, max_payload_bytes).
        validated = object.__new__(JustNimbusLocalClient)
        real_init(
            validated,
            host=host,
            port=port,
            max_payload_bytes=max_payload_bytes,
        )
        client.host = validated.host
        client.port = validated.port
        client.max_payload_bytes = max_payload_bytes
        return client

    with patch("justnimbus.JustNimbusLocalClient", side_effect=_build_client):
        yield client
