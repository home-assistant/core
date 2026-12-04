"""Common fixtures for the OpenEMS tests."""

from collections.abc import AsyncGenerator, Generator
from copy import deepcopy
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

from openems_client.client import EdgeInfo, LoginInfo
from openems_client.edge_config import EdgeConfigChange
from openems_client.helpers import edge_identifier
from openems_client.openems import OpenEMSBackend
from openems_client.testing import FakeConnection
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.openems.const import CONF_EDGE, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_TYPE, CONF_USERNAME
from homeassistant.core import HomeAssistant

HOSTNAME = "fems12345"
EDGE_ID = "0"
HOST = "192.0.2.1"

ENTRY_DATA = {
    CONF_HOST: HOST,
    CONF_USERNAME: "x",
    CONF_PASSWORD: "user",
    CONF_TYPE: "direct_edge",
    CONF_EDGE: EDGE_ID,
}


@pytest.fixture
def multi_edge() -> bool:
    """Return True for a backend managing several edges, eg the FENECON portal."""
    return False


@pytest.fixture
def mock_config_entry(multi_edge: bool) -> MockConfigEntry:
    """Return the config entry of the edge."""
    # like the config flow, the identifier of the edge is unique ID and title
    hostname = edge_identifier(HOSTNAME, EDGE_ID, multi_edge)
    return MockConfigEntry(
        domain=DOMAIN, title=hostname, unique_id=hostname, data=ENTRY_DATA
    )


@pytest.fixture
def edge_config(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Return the component configuration of the edge, a reduced real one by default."""
    config = load_json_object_fixture("edge_config.json", DOMAIN)
    return deepcopy(getattr(request, "param", config))


@pytest.fixture
def channel_data(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Return the channel values sent by the edge."""
    return getattr(
        request, "param", load_json_object_fixture("channel_data.json", DOMAIN)
    )


@pytest.fixture
async def mock_openems_client(
    edge_config: dict[str, Any], multi_edge: bool
) -> AsyncGenerator[MagicMock]:
    """Mock the OpenEMSClient, the backends it creates use a fake connection.

    The backends are real, so entities are created from the library classification.
    """
    backends: list[OpenEMSBackend] = []
    client = MagicMock()
    client.host = HOST
    client.connect = AsyncMock(return_value=LoginInfo(multi_edge=multi_edge))
    client.read_edges = AsyncMock(return_value=[EdgeInfo(id=EDGE_ID, online=True)])
    # like the library, the identifier of the edge configuration
    client.read_edge_hostname = AsyncMock(
        return_value=edge_identifier(
            edge_config["_host"]["Hostname"], EDGE_ID, multi_edge
        )
    )
    client.read_edge_config = AsyncMock(
        side_effect=lambda edge_id: deepcopy(edge_config)
    )
    client.check_edge_config = AsyncMock(
        side_effect=lambda edge_id, cached: (deepcopy(cached), EdgeConfigChange())
    )
    client.close = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)

    def _client_class(conn_props: dict[str, Any], session: Any) -> MagicMock:
        client.conn_props = conn_props
        client.session = session
        return client

    def _create_backend(edge_id: str, components: dict[str, Any]) -> OpenEMSBackend:
        connection = FakeConnection(
            edge_id=edge_id,
            host=HOST,
            username=ENTRY_DATA[CONF_USERNAME],
            password=ENTRY_DATA[CONF_PASSWORD],
            session=client.session,
        )
        backend = OpenEMSBackend(
            connection,
            edge_id,
            client.connect.return_value.multi_edge,
            components,
        )
        backends.append(backend)
        client.backend = backend
        return backend

    client.create_backend = MagicMock(side_effect=_create_backend)

    with (
        patch(
            "homeassistant.components.openems.OpenEMSClient", side_effect=_client_class
        ),
        patch(
            "homeassistant.components.openems.config_flow.OpenEMSClient",
            side_effect=_client_class,
        ),
    ):
        yield client
    # backends of entries which are still loaded at the end of the test
    for backend in backends:
        await backend.stop()


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openems_client: MagicMock,
    channel_data: dict[str, Any],
) -> MockConfigEntry:
    """Set up the integration and send the channel data of the edge."""
    await setup_integration(hass, mock_config_entry)
    fake_connection(mock_openems_client).push_current_data(channel_data)
    await hass.async_block_till_done()
    return mock_config_entry


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add and set up the config entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def store_edge_config(
    hass_storage: dict[str, Any], entry: MockConfigEntry, config: dict[str, Any]
) -> None:
    """Cache the edge configuration of the entry, as a previous setup did."""
    key = f"{DOMAIN}.{entry.entry_id}"
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": config}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.openems.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


def fake_connection(client: MagicMock) -> FakeConnection:
    """Return the fake connection of the backend the client created last."""
    return cast(FakeConnection, client.backend.connection)
