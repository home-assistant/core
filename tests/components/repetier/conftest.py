"""Shared fixtures for Repetier-Server tests."""

import asyncio
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiorepetier import PrinterData, RepetierClient, ServerInfo, WebcamConfig
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.repetier.config_flow import (
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
)
from homeassistant.components.repetier.const import DEFAULT_PORT, DOMAIN
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant

MOCK_HOST = "192.168.1.50"
MOCK_API_KEY = "test-api-key-12345"
MOCK_SERVER_UUID = "11111111-2222-3333-4444-555555555555"


def build_mock_server(data: dict[str, Any] | None = None) -> ServerInfo:
    """Build an aiorepetier ServerInfo from fixture data."""
    server_data = data or load_json_object_fixture("server_info.json", DOMAIN)
    return ServerInfo.from_api(server_data)


def make_printer_payload(
    slug: str,
    name: str,
    **overrides: Any,
) -> dict[str, Any]:
    """Build a minimal Repetier-Server camelCase printer payload with overrides."""
    payload: dict[str, Any] = {
        "slug": slug,
        "name": name,
        "active": True,
        "online": 1,
        "paused": False,
        "pauseState": 0,
        "job": "none",
        "jobid": None,
        "done": None,
        "start": None,
        "printTime": None,
        "printedTimeComp": None,
        "layer": 0,
        "ofLayer": None,
        "linesSend": None,
        "totalLines": None,
        "activeExtruder": 0,
        "firmware": "Marlin",
        "firmwareURL": "https://marlinfw.org/",
        "speedMultiply": 100,
        "flowMultiply": 100,
        "hasXHome": False,
        "hasYHome": False,
        "hasZHome": False,
        "x": 0.0,
        "y": 0.0,
        "z": 0.0,
        "extruder": [],
        "heatedBeds": [],
        "heatedChambers": [],
        "webcams": [],
    }
    payload.update(overrides)
    return payload


def build_printer_data(printer_data: dict[str, Any]) -> PrinterData:
    """Build an aiorepetier PrinterData using the library's native parser."""
    webcams = tuple(
        WebcamConfig.from_api(cam) for cam in printer_data.get("webcams", [])
    )
    return PrinterData.from_list_entry(printer_data, printer_data, webcams=webcams)


class MockRepetierClient:
    """Test double for aiorepetier.RepetierClient with push update helper."""

    def __init__(
        self,
        printers_data: list[dict[str, Any]],
        server_info: ServerInfo | None = None,
    ) -> None:
        """Initialize the mock client."""
        self.host = MOCK_HOST
        self.port = DEFAULT_PORT
        self.http_base_url = f"http://{MOCK_HOST}:{DEFAULT_PORT}"
        self.connected = False
        self.server_info: ServerInfo | None = server_info or build_mock_server()
        self._printers_data = printers_data
        self._listeners: set[Callable[[], None]] = set()
        self._listen_future: asyncio.Future[None] | None = None

        self.async_connect = AsyncMock(side_effect=self._default_connect)
        self.async_refresh = AsyncMock(side_effect=self._default_refresh)
        self.async_close = AsyncMock(side_effect=self._default_close)
        self.start_listening = MagicMock(side_effect=self._default_start_listening)

    @property
    def printers(self) -> dict[str, PrinterData]:
        """Build normalized PrinterData dict from mutable fixture payloads."""
        return {item["slug"]: build_printer_data(item) for item in self._printers_data}

    def add_update_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register an update callback."""
        self._listeners.add(callback)

        def _remove() -> None:
            self._listeners.discard(callback)

        return _remove

    def push_update(self) -> None:
        """Simulate a WebSocket push event from Repetier-Server."""
        for listener in tuple(self._listeners):
            listener()

    def fail_listener(self, error: Exception) -> None:
        """Fail the active background listener future."""
        if self._listen_future is not None and not self._listen_future.done():
            self._listen_future.set_exception(error)

    async def _default_connect(self) -> None:
        self.connected = True

    async def _default_refresh(self) -> dict[str, PrinterData]:
        return self.printers

    async def _default_close(self) -> None:
        self.connected = False
        if self._listen_future is not None and not self._listen_future.done():
            self._listen_future.cancel()

    def _default_start_listening(self) -> asyncio.Future[None]:
        loop = asyncio.get_running_loop()
        self._listen_future = loop.create_future()
        return self._listen_future


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create a mock Repetier-Server config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Workshop Repetier",
        unique_id=MOCK_SERVER_UUID,
        entry_id="01JTESTREPETIERENTRYID0000",
        data={
            CONF_HOST: MOCK_HOST,
            CONF_PORT: DEFAULT_PORT,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_SSL: DEFAULT_SSL,
            CONF_VERIFY_SSL: DEFAULT_VERIFY_SSL,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock async_setup_entry for config flow tests."""
    with patch(
        "homeassistant.components.repetier.async_setup_entry",
        return_value=None,
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_printers_data() -> list[dict[str, Any]]:
    """Return mutable printer fixture payloads."""
    raw = load_json_object_fixture("printers.json", DOMAIN)
    return list(raw["printers"])


@pytest.fixture
def mock_repetier_client(
    mock_printers_data: list[dict[str, Any]],
) -> Generator[MockRepetierClient]:
    """Mock aiorepetier.RepetierClient in config_flow and coordinator."""
    client = MockRepetierClient(mock_printers_data)

    def _factory(host: str, **kwargs: Any) -> MockRepetierClient:
        # Validate and normalize host/URL via the real client without I/O.
        real_client = RepetierClient(
            host,
            port=kwargs.get("port", DEFAULT_PORT),
            api_key=kwargs.get("api_key", MOCK_API_KEY),
            use_ssl=kwargs.get("use_ssl", DEFAULT_SSL),
            verify_ssl=kwargs.get("verify_ssl", DEFAULT_VERIFY_SSL),
        )
        client.host = real_client.host
        return client

    with (
        patch(
            "homeassistant.components.repetier.config_flow.RepetierClient",
            side_effect=_factory,
        ),
        patch(
            "homeassistant.components.repetier.coordinator.RepetierClient",
            side_effect=_factory,
        ),
    ):
        yield client
