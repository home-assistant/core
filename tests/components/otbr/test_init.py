"""Test the OpenThread Border Router integration."""

import asyncio
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import python_otbr_api
from python_otbr_api import tlv_parser
from zeroconf.asyncio import AsyncServiceInfo

from homeassistant.components import otbr, thread
from homeassistant.components.thread import async_get_dataset_lock, discovery
from homeassistant.config_entries import SOURCE_HASSIO, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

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
)

from tests.components.thread import (
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
    UNCONFIRMED_CHANGES_STORAGE_KEY,
    UNCONFIRMED_CHANGES_STORAGE_VERSION,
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
    "failing_read", ["get_extended_address", "get_active_dataset_tlvs"]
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
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    failing_read: str,
    error: type[Exception],
) -> None:
    """Test raising ConfigEntryNotReady, before the dataset lock and under it."""

    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    request.getfixturevalue(failing_read).side_effect = error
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
        issue_id=f"get_get_border_agent_id_unsupported_{config_entry.entry_id}",
    )
    assert issue
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not issue_registry.async_get_issue(
        domain=otbr.DOMAIN,
        issue_id=f"get_get_border_agent_id_unsupported_{config_entry.entry_id}",
    )


@pytest.mark.usefixtures("multiprotocol_addon_manager_mock")
async def test_setup_waits_for_the_dataset_lock(
    hass: HomeAssistant, get_active_dataset_tlvs: AsyncMock
) -> None:
    """Setup reads the router and stores its dataset under the dataset lock."""
    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)

    reached_router = asyncio.Event()

    async def extended_address() -> bytes:
        reached_router.set()
        return TEST_BORDER_AGENT_EXTENDED_ADDRESS

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address", side_effect=extended_address
        ),
        patch(
            "homeassistant.components.thread.dataset_store.DatasetStore.async_add"
        ) as mock_add,
    ):
        async with async_get_dataset_lock(hass):
            task = hass.async_create_task(
                hass.config_entries.async_setup(config_entry.entry_id)
            )
            # The router is read before the lock; past that, only the lock holds
            # setup back.
            await reached_router.wait()
            for _ in range(20):
                await asyncio.sleep(0)
            assert not task.done()
            get_active_dataset_tlvs.assert_not_awaited()
            mock_add.assert_not_called()

        assert await task

    assert config_entry.state is ConfigEntryState.LOADED
    mock_add.assert_called_once_with(
        otbr.DOMAIN,
        DATASET_CH16.hex(),
        TEST_BORDER_AGENT_ID.hex(),
        TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )


@pytest.mark.usefixtures(
    "multiprotocol_addon_manager_mock", "fast_border_agent_discovery"
)
async def test_setup_reads_back_a_change_still_spreading(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change written before a restart is stored once its window closes."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH16's extended PAN ID
        "data": {"f642646da209b1c0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)

    newer = tlv_parser.parse_tlv(DATASET_CH16.hex())
    newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    applied = bytes.fromhex(tlv_parser.encode_tlv(newer))
    get_active_dataset_tlvs.return_value = applied
    freezer.tick(300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await thread.dataset_store.async_get_store(hass)
    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [applied]


@pytest.mark.usefixtures(
    "multiprotocol_addon_manager_mock", "fast_border_agent_discovery"
)
async def test_setup_reads_back_an_unconfirmed_change(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change through but not yet followed by the store is read back at setup."""
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        # DATASET_CH16's network, changed from its timestamp 1
        "data": {
            "f642646da209b1c0": {
                "until": [1, 1],
                "written": dt_util.utcnow().timestamp(),
                "generation": "a",
            }
        },
    }
    await _setup_during_a_change(hass)

    applied = _with_timestamp(DATASET_CH16, 2)
    get_active_dataset_tlvs.return_value = applied
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await thread.dataset_store.async_get_store(hass)
    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [applied]


@pytest.mark.usefixtures(
    "multiprotocol_addon_manager_mock",
    "fast_border_agent_discovery",
    "get_active_dataset_tlvs",
)
async def test_setup_leaves_whether_a_change_landed_to_thread(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The router read on its old dataset after setup drops no change itself.

    Thread reads every managed router of the network to tell whether it landed,
    for the change recorded, after a reload of the router too.
    """
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        # DATASET_CH16's network, changed from its timestamp 1
        "data": {
            "f642646da209b1c0": {
                "until": [1, 1],
                "written": dt_util.utcnow().timestamp(),
                "generation": "a",
            }
        },
    }
    with (
        patch("homeassistant.components.thread.async_read_back_open_windows"),
        patch("homeassistant.components.otbr.util.async_drop_unless_landed") as drop,
    ):
        await _setup_during_a_change(hass)
        for _ in range(thread.pending_dataset.READ_BACK_TRIES):
            freezer.tick(thread.pending_dataset.READ_BACK_RETRY_S)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    drop.assert_awaited_once_with(hass, "f642646da209b1c0", "a")
    changes = await thread.async_get_unconfirmed_changes(hass)
    store = await thread.dataset_store.async_get_store(hass)
    assert changes.is_unconfirmed("f642646da209b1c0", store)


def _with_timestamp(dataset: bytes, seconds: int) -> bytes:
    tlvs = tlv_parser.parse_tlv(dataset.hex())
    tlvs[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=seconds
    )
    return bytes.fromhex(tlv_parser.encode_tlv(tlvs))


async def _setup_during_a_change(hass: HomeAssistant) -> MockConfigEntry:
    """Set up the router while a change of its network spreads."""
    config_entry = MockConfigEntry(
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        domain=otbr.DOMAIN,
        options={},
        title="My OTBR",
        unique_id=TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    return config_entry


@pytest.mark.usefixtures(
    "multiprotocol_addon_manager_mock", "fast_border_agent_discovery"
)
async def test_setup_reads_back_the_network_the_router_moved_onto(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A merge written before a restart is stored for the network it moved onto."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # Both networks of a merge, DATASET_CH16's onto DATASET_CH15's
        "data": {
            "f642646da209b1c0": [dt_util.utcnow().timestamp() + 300, 300],
            "f642646da209b1d0": [dt_util.utcnow().timestamp() + 300, 300],
        },
    }
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    await _setup_during_a_change(hass)

    merged = _with_timestamp(DATASET_CH15, 2)
    get_active_dataset_tlvs.return_value = merged
    freezer.tick(300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await thread.dataset_store.async_get_store(hass)
    assert merged in [bytes.fromhex(entry.tlv) for entry in store.datasets.values()]


@pytest.mark.usefixtures(
    "multiprotocol_addon_manager_mock", "fast_border_agent_discovery"
)
async def test_unload_calls_off_a_read_back_under_way(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unloading the router stops its read-back, a read under way included."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        "data": {"f642646da209b1c0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    config_entry = await _setup_during_a_change(hass)
    reading = asyncio.Event()

    async def read() -> bytes:
        reading.set()
        await asyncio.Event().wait()
        return _with_timestamp(DATASET_CH16, 2)

    get_active_dataset_tlvs.side_effect = read
    freezer.tick(300)
    async_fire_time_changed(hass)
    await reading.wait()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await thread.dataset_store.async_get_store(hass)
    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [
        DATASET_CH16
    ]
    assert not async_get_dataset_lock(hass).locked()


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
