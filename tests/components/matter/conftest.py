"""Provide common fixtures."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from matter_server.client.models.node import MatterEndpoint, MatterNode
from matter_server.common.const import SCHEMA_VERSION
from matter_server.common.models import ServerInfoMessage
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.components.matter import DOMAIN
from homeassistant.components.matter.discovery import async_discover_entities
from homeassistant.components.matter.models import MatterEntityInfo
from homeassistant.components.thread import async_add_dataset, dataset_store
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .common import (
    setup_integration_with_node_fixture,
    setup_integration_with_node_fixtures,
)

from tests.components.thread import DATASET_1, DATASET_2

MOCK_FABRIC_ID = 12341234
MOCK_COMPR_FABRIC_ID = 1234


@pytest.fixture(name="matter_client")
async def matter_client_fixture() -> AsyncGenerator[MagicMock]:
    """Fixture for a Matter client."""
    with patch(
        "homeassistant.components.matter.MatterClient", autospec=True
    ) as client_class:
        client = client_class.return_value

        async def connect() -> None:
            """Mock connect."""
            await asyncio.sleep(0)

        async def listen(init_ready: asyncio.Event | None) -> None:
            """Mock listen."""
            if init_ready is not None:
                init_ready.set()
            listen_block = asyncio.Event()
            await listen_block.wait()
            pytest.fail("Listen was not cancelled!")

        client.connect = AsyncMock(side_effect=connect)
        client.check_node_update = AsyncMock(return_value=None)
        client.start_listening = AsyncMock(side_effect=listen)
        client.server_info = ServerInfoMessage(
            fabric_id=MOCK_FABRIC_ID,
            compressed_fabric_id=MOCK_COMPR_FABRIC_ID,
            schema_version=1,
            sdk_version="2022.11.1",
            wifi_credentials_set=True,
            thread_credentials_set=True,
            min_supported_schema_version=SCHEMA_VERSION,
            bluetooth_enabled=False,
        )

        yield client


@pytest.fixture(name="integration")
async def integration_fixture(
    hass: HomeAssistant, matter_client: MagicMock
) -> MockConfigEntry:
    """Set up the Matter integration."""
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://localhost:5580/ws"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    return entry


@pytest.fixture
async def matter_devices(
    hass: HomeAssistant, matter_client: MagicMock, platform: Platform
) -> AsyncGenerator[None]:
    """Fixture for all Matter devices, with only the entities of one platform."""

    def discover_platform_entities(
        endpoint: MatterEndpoint, server_schema: int
    ) -> Generator[MatterEntityInfo]:
        # Discovery must see the schemas of all platforms, because a schema can
        # claim an attribute before the schemas of later platforms see it.
        return (
            entity_info
            for entity_info in async_discover_entities(endpoint, server_schema)
            if entity_info.platform == platform
        )

    with (
        patch("homeassistant.components.matter.SUPPORTED_PLATFORMS", (platform,)),
        patch(
            "homeassistant.components.matter.adapter.async_discover_entities",
            discover_platform_entities,
        ),
    ):
        await setup_integration_with_node_fixtures(hass, matter_client)
        yield


@pytest.fixture
def attributes() -> dict[str, Any]:
    """Return common attributes for all nodes."""
    return {}


@pytest.fixture
async def matter_node(
    hass: HomeAssistant,
    matter_client: MagicMock,
    node_fixture: str,
    attributes: dict[str, Any],
) -> MatterNode:
    """Fixture for a Matter node."""
    return await setup_integration_with_node_fixture(
        hass, node_fixture, matter_client, attributes
    )


@pytest.fixture
def answer_reads_from_the_cache(matter_client: MagicMock) -> None:
    """Have a device answer reads with what it reported last."""

    async def read(node_id: int, attribute_path: str | list[str]) -> dict[str, Any]:
        attributes = matter_client.get_node(node_id).node_data.attributes
        paths = [attribute_path] if isinstance(attribute_path, str) else attribute_path
        return {path: attributes.get(path) for path in paths}

    matter_client.read_attribute.side_effect = read


@pytest.fixture
def short_border_agent_discovery_timeout() -> Generator[None]:
    """Skip the Thread store's border agent discovery wait, which never elapses under a frozen clock."""
    with patch.object(dataset_store, "BORDER_AGENT_DISCOVERY_TIMEOUT", 0):
        yield


@pytest.fixture
def mock_thread_discovery(mock_async_zeroconf: MagicMock) -> MagicMock:
    """Adding a Thread dataset starts Thread discovery, which would open a real socket."""
    return mock_async_zeroconf


@pytest.fixture(name="stored_dataset")
async def stored_dataset_fixture(hass: HomeAssistant) -> str:
    """Store DATASET_2 in the Thread store and return its ID."""
    await async_add_dataset(hass, "test", DATASET_2)
    store = await dataset_store.async_get_store(hass)
    return next(
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id == "1111111122222233"
    )


@pytest.fixture(name="dataset_1_preferred")
async def dataset_1_preferred_fixture(hass: HomeAssistant) -> None:
    """Have DATASET_1 as the preferred network."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await dataset_store.async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))


@pytest.fixture
async def non_admin_user(hass: HomeAssistant) -> MockUser:
    """Return a user who controls entities but is not an administrator."""
    group = await hass.auth.async_get_group(GROUP_ID_USER)
    assert group is not None
    return MockUser(groups=[group]).add_to_hass(hass)
