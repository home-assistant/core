"""Test the OpenThread Border Router integration."""

import asyncio
from http import HTTPStatus
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator
import python_otbr_api
from python_otbr_api import tlv_parser
from zeroconf.asyncio import AsyncServiceInfo

from homeassistant.components import otbr, thread
from homeassistant.components.thread import async_get_dataset_changes, discovery
from homeassistant.config_entries import SOURCE_HASSIO, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import (
    BASE_URL,
    CONFIG_ENTRY_DATA_MULTIPAN,
    DATASET_CH15,
    DATASET_CH16,
    DATASET_INSECURE_NW_KEY,
    DATASET_INSECURE_PASSPHRASE,
    ROUTER_DISCOVERY_HASS,
    TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    TEST_BORDER_AGENT_ID,
    TEST_COPROCESSOR_VERSION,
    assert_new_network_dataset,
)

DATASET_NO_CHANNEL = bytes.fromhex(
    "0E08000000000001000035060004001FFFE00208F642646DA209B1C00708FDF57B5A"
    "0FE2AAF60510DE98B5BA1A528FEE049D4B4B01835375030D4F70656E5468726561642048410102"
    "25A40410F5DD18371BFD29E1A601EF6FFAD94C030C0402A0F7F8"
)


@pytest.fixture(name="enable_mocks", autouse=True)
def enable_mocks_fixture(
    get_active_dataset_tlvs: AsyncMock,
    get_border_agent_id: AsyncMock,
    get_extended_address: AsyncMock,
    get_coprocessor_version: AsyncMock,
) -> None:
    """Enable API mocks."""


@pytest.mark.usefixtures("supervisor_client")
async def test_import_dataset(
    hass: HomeAssistant,
    mock_async_zeroconf: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the active dataset is imported at setup."""
    add_service_listener_called = asyncio.Event()

    async def mock_add_service_listener(type_: str, listener: Any):
        add_service_listener_called.set()

    mock_async_zeroconf.async_add_service_listener = AsyncMock(
        side_effect=mock_add_service_listener
    )
    mock_async_zeroconf.async_remove_service_listener = AsyncMock()
    mock_async_zeroconf.async_get_service_info = AsyncMock()

    assert await thread.async_get_preferred_dataset(hass) is None

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.thread.dataset_store.BORDER_AGENT_DISCOVERY_TIMEOUT",
            0.1,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        # Wait for Thread router discovery to start
        await add_service_listener_called.wait()
        mock_async_zeroconf.async_add_service_listener.assert_called_once_with(
            "_meshcop._udp.local.", ANY
        )

        # Discover a service matching our router
        listener: discovery.ThreadRouterDiscovery.ThreadServiceListener = (
            mock_async_zeroconf.async_add_service_listener.mock_calls[0][1][1]
        )
        mock_async_zeroconf.async_get_service_info.return_value = AsyncServiceInfo(
            **ROUTER_DISCOVERY_HASS
        )
        listener.add_service(
            None, ROUTER_DISCOVERY_HASS["type_"], ROUTER_DISCOVERY_HASS["name"]
        )

        # Wait for discovery of other routers to time out
        await hass.async_block_till_done()

    dataset_store = await thread.dataset_store.async_get_store(hass)
    assert (
        list(dataset_store.datasets.values())[0].preferred_border_agent_id
        == TEST_BORDER_AGENT_ID.hex()
    )
    assert (
        list(dataset_store.datasets.values())[0].preferred_extended_address
        == TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    )
    assert await thread.async_get_preferred_dataset(hass) == DATASET_CH16.hex()
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN, issue_id=f"insecure_thread_network_{config_entry.entry_id}"
    )
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"otbr_zha_channel_collision_{config_entry.entry_id}",
    )


async def test_import_share_radio_channel_collision(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the active dataset is imported at setup.

    This imports a dataset with different channel than ZHA when ZHA and OTBR share
    the radio.
    """
    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.thread.dataset_store.DatasetStore.async_add"
        ) as mock_add,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    mock_add.assert_called_once_with(
        otbr.DOMAIN,
        DATASET_CH16.hex(),
        TEST_BORDER_AGENT_ID.hex(),
        TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    issue = issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"otbr_zha_channel_collision_{config_entry.entry_id}",
    )
    assert issue
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"otbr_zha_channel_collision_{config_entry.entry_id}",
    )


@pytest.mark.parametrize("dataset", [DATASET_CH15, DATASET_NO_CHANNEL])
async def test_import_share_radio_no_channel_collision(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock,
    dataset: bytes,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the active dataset is imported at setup.

    This imports a dataset when ZHA and OTBR share the radio.
    """
    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.thread.dataset_store.DatasetStore.async_add"
        ) as mock_add,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    mock_add.assert_called_once_with(
        otbr.DOMAIN,
        dataset.hex(),
        TEST_BORDER_AGENT_ID.hex(),
        TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"otbr_zha_channel_collision_{config_entry.entry_id}",
    )


@pytest.mark.usefixtures("supervisor_client")
@pytest.mark.parametrize("enable_compute_pskc", [True])
@pytest.mark.parametrize(
    "dataset", [DATASET_INSECURE_NW_KEY, DATASET_INSECURE_PASSPHRASE]
)
async def test_import_insecure_dataset(
    hass: HomeAssistant, dataset: bytes, issue_registry: ir.IssueRegistry
) -> None:
    """Test the active dataset is imported at setup.

    This imports a dataset with insecure settings.
    """
    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.thread.dataset_store.DatasetStore.async_add"
        ) as mock_add,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    mock_add.assert_called_once_with(
        otbr.DOMAIN,
        dataset.hex(),
        TEST_BORDER_AGENT_ID.hex(),
        TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    issue = issue_registry.async_get_issue(
        domain=otbr.DOMAIN, issue_id=f"insecure_thread_network_{config_entry.entry_id}"
    )
    assert issue
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN, issue_id=f"insecure_thread_network_{config_entry.entry_id}"
    )


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError,
        python_otbr_api.OTBRError,
        aiohttp.ClientError,
    ],
)
async def test_config_entry_not_ready(
    hass: HomeAssistant, get_active_dataset_tlvs: AsyncMock, error
) -> None:
    """Test raising ConfigEntryNotReady ."""

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    get_active_dataset_tlvs.side_effect = error
    assert not await hass.config_entries.async_setup(config_entry.entry_id)


async def test_border_agent_id_not_supported(
    hass: HomeAssistant,
    get_border_agent_id: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test border router does not support border agent ID."""

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    get_border_agent_id.side_effect = python_otbr_api.GetBorderAgentIdNotSupportedError
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.reason == "The OTBR does not support Border Agent ID"
    issue = issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"get_border_agent_id_unsupported_{config_entry.entry_id}",
    )
    assert issue
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"get_border_agent_id_unsupported_{config_entry.entry_id}",
    )


@pytest.mark.usefixtures("multiprotocol_addon_manager_mock")
async def test_setup_waits_for_dataset_change(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    get_border_agent_id: AsyncMock,
    get_extended_address: AsyncMock,
) -> None:
    """Test a border router is not read while one is being changed."""
    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    reads = (get_active_dataset_tlvs, get_border_agent_id, get_extended_address)
    setting_up = asyncio.Event()

    def get_clientsession(hass: HomeAssistant) -> aiohttp.ClientSession:
        setting_up.set()
        return async_get_clientsession(hass)

    with patch(
        "homeassistant.components.otbr.async_get_clientsession",
        side_effect=get_clientsession,
    ):
        async with async_get_dataset_changes(hass).lock:
            task = hass.async_create_task(
                hass.config_entries.async_setup(config_entry.entry_id)
            )
            await setting_up.wait()
            for _ in range(20):
                await asyncio.sleep(0)
            assert not task.done()
            for read in reads:
                read.assert_not_awaited()

        assert await task

    assert config_entry.state is ConfigEntryState.LOADED
    for read in reads:
        read.assert_awaited()


def _pending_dataset(delay: int) -> bytes:
    """Return DATASET_CH16 as a pending dataset."""
    dataset = tlv_parser.parse_tlv(DATASET_CH16.hex())
    return bytes.fromhex(
        tlv_parser.encode_tlv(tlv_parser.pending_dataset(dataset, delay))
    )


@pytest.mark.parametrize(
    "pending_dataset",
    [
        pytest.param(b"\x0e\x08", id="invalid_dataset"),
        # A pending dataset always has a delay timer
        pytest.param(DATASET_CH16, id="incomplete_dataset"),
        pytest.param(HTTPStatus.INTERNAL_SERVER_ERROR, id="api_error"),
    ],
)
@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_thread")
async def test_setup_ignores_unusable_pending_dataset(hass: HomeAssistant) -> None:
    """Test the border router is set up if there is no telling when it switches."""
    (config_entry,) = hass.config_entries.async_entries(otbr.DOMAIN)
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("pending_dataset", [_pending_dataset(120000)])
@pytest.mark.usefixtures("freezer", "supervisor_client", "otbr_config_entry_thread")
async def test_setup_follows_pending_dataset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    get_active_dataset_tlvs: AsyncMock,
    pending_dataset: bytes,
) -> None:
    """Test a change found under way at setup is stored when it takes effect."""
    get_active_dataset_tlvs.return_value = pending_dataset
    store = await thread.dataset_store.async_get_store(hass)
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]

    freezer.tick(119)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]

    freezer.tick(1 + thread.border_router.FOLLOW_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [entry.tlv for entry in store.datasets.values()] == [pending_dataset.hex()]


async def test_config_entry_update(hass: HomeAssistant) -> None:
    """Test update config entry settings."""
    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    mock_api = MagicMock()
    mock_api.get_active_dataset_tlvs = AsyncMock(return_value=None)
    mock_api.get_pending_dataset_tlvs = AsyncMock(return_value=None)
    mock_api.get_border_agent_id = AsyncMock(return_value=TEST_BORDER_AGENT_ID)
    mock_api.get_extended_address = AsyncMock(
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS
    )
    mock_api.get_coprocessor_version = AsyncMock(return_value=TEST_COPROCESSOR_VERSION)
    with patch("python_otbr_api.OTBR", return_value=mock_api) as mock_otrb_api:
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    mock_otrb_api.assert_called_once_with(CONFIG_ENTRY_DATA_MULTIPAN["url"], ANY, ANY)

    new_config_entry_data = {"url": "http://core-silabs-multiprotocol:8082"}
    assert CONFIG_ENTRY_DATA_MULTIPAN["url"] != new_config_entry_data["url"]
    with patch("python_otbr_api.OTBR", return_value=mock_api) as mock_otrb_api:
        hass.config_entries.async_update_entry(config_entry, data=new_config_entry_data)
        await hass.async_block_till_done()

    mock_otrb_api.assert_called_once_with(new_config_entry_data["url"], ANY, ANY)


@pytest.mark.usefixtures("supervisor_client")
async def test_remove_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, otbr_config_entry_multipan
) -> None:
    """Test async_get_active_dataset_tlvs after removing the config entry."""

    aioclient_mock.get(f"{BASE_URL}/node/dataset/active", text="0E")

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    await hass.config_entries.async_remove(config_entry.entry_id)


@pytest.mark.parametrize(
    ("source", "unique_id", "updated_unique_id"),
    [
        (SOURCE_HASSIO, None, None),
        (SOURCE_HASSIO, "abcd", "abcd"),
        (SOURCE_USER, None, TEST_BORDER_AGENT_ID.hex()),
        (SOURCE_USER, "abcd", TEST_BORDER_AGENT_ID.hex()),
    ],
)
async def test_update_unique_id(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    source: str,
    unique_id: str | None,
    updated_unique_id: str | None,
) -> None:
    """Test we update the unique id if extended address has changed."""

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        source=source,
        title="OpenThread Border Router",
        unique_id=unique_id,
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    config_entry = hass.config_entries.async_get_entry(config_entry.entry_id)
    assert config_entry.unique_id == updated_unique_id


@pytest.mark.usefixtures("supervisor_client")
async def test_border_router_registered(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    otbr_config_entry_multipan: str,
) -> None:
    """Test the router is registered as a border router while the entry is loaded."""
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "thread/list_border_routers"})
    msg = await client.receive_json()
    assert msg["result"] == {
        "border_routers": [
            {
                "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
                "can_reset": True,
                # The radio is shared with ZHA
                "can_set_pending_dataset": False,
                # The router is part of a network
                "can_set_active_dataset": False,
                "channel": 16,
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "extended_pan_id": "f642646da209b1c0",
                "source": otbr.DOMAIN,
            }
        ]
    }

    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)

    await client.send_json_auto_id({"type": "thread/list_border_routers"})
    msg = await client.receive_json()
    assert msg["result"] == {"border_routers": []}


@pytest.mark.parametrize(
    ("api_version", "can_set_pending_dataset"),
    [
        pytest.param("0.6.0", True, id="registers_with_leader"),
        pytest.param("0.5.0", False, id="writes_locally"),
    ],
)
@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_thread")
async def test_border_router_can_set_pending_dataset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    can_set_pending_dataset: bool,
) -> None:
    """Test a pending dataset is only offered if the router asks the leader."""
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "thread/list_border_routers"})
    msg = await client.receive_json()
    border_router = msg["result"]["border_routers"][0]
    assert border_router["can_set_pending_dataset"] is can_set_pending_dataset


@pytest.mark.parametrize(
    ("active_dataset", "can_set_active_dataset"),
    [
        pytest.param(DATASET_CH16, False, id="has_network"),
        pytest.param(None, True, id="no_network"),
    ],
)
@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_thread")
async def test_border_router_can_set_active_dataset(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    get_active_dataset_tlvs: AsyncMock,
    active_dataset: bytes | None,
    can_set_active_dataset: bool,
) -> None:
    """Test an active dataset is only offered to a router without a network."""
    get_active_dataset_tlvs.return_value = active_dataset
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "thread/list_border_routers"})
    msg = await client.receive_json()
    border_router = msg["result"]["border_routers"][0]
    assert border_router["can_set_active_dataset"] is can_set_active_dataset


@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_thread")
async def test_thread_create_network(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    get_active_dataset_tlvs: AsyncMock,
) -> None:
    """Test a router without a network forms one through the thread integration."""
    get_active_dataset_tlvs.side_effect = [None, DATASET_CH16]
    client = await hass_ws_client(hass)

    with (
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active_dataset,
        patch("python_otbr_api.OTBR.factory_reset") as factory_reset,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
    ):
        await client.send_json_auto_id(
            {
                "type": "thread/create_network",
                "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
                "channel": 20,
            }
        )
        msg = await client.receive_json()

    assert msg["success"]
    factory_reset.assert_not_called()
    assert [call.args[0] for call in set_enabled.mock_calls] == [False, True]
    set_active_dataset.assert_called_once()
    assert_new_network_dataset(set_active_dataset.mock_calls[0].args[0].hex(), 20)


@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_thread")
async def test_thread_create_network_has_network(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a router which is part of a network is not given a new one."""
    client = await hass_ws_client(hass)

    with (
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active_dataset,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
    ):
        await client.send_json_auto_id(
            {
                "type": "thread/create_network",
                "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            }
        )
        msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["translation_key"] == "border_router_has_dataset"
    set_enabled.assert_not_called()
    set_active_dataset.assert_not_called()


@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_multipan")
async def test_thread_set_channel_multiprotocol(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test a channel change is refused if the radio is shared with ZHA."""
    client = await hass_ws_client(hass)

    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_pending_dataset:
        await client.send_json_auto_id(
            {
                "type": "thread/set_channel",
                "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
                "channel": 20,
            }
        )
        msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["translation_key"] == "multiprotocol_enabled"
    set_pending_dataset.assert_not_awaited()


@pytest.mark.parametrize("pending_dataset", [_pending_dataset(120000)])
@pytest.mark.usefixtures("supervisor_client", "otbr_config_entry_thread")
async def test_thread_merge_network_changing(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test no network is merged into one which is going to change."""
    border_router = AsyncMock(spec=thread.ThreadBorderRouter)
    border_router.async_get_border_agent_id.return_value = b"other"
    border_router.async_get_active_dataset_tlvs.return_value = DATASET_CH15
    thread.async_register_border_router(hass, "test", border_router)
    store = await thread.dataset_store.async_get_store(hass)
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "thread/merge_network",
            "border_agent_id": b"other".hex(),
            "dataset_id": next(iter(store.datasets)),
        }
    )
    msg = await client.receive_json()

    assert msg["error"]["translation_key"] == "network_changing"
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()
