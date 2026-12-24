"""Test the OpenThread Border Routers as border routers thread manages."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
import python_otbr_api
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components import otbr
from homeassistant.components.otbr.border_router_manager import OTBRBorderRouterManager
from homeassistant.components.otbr.const import WRITE_WINDOW_S
from homeassistant.components.thread import (
    BorderRoutersUnread,
    async_add_dataset,
    async_change_channel,
    async_drop_unless_landed,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_store,
    async_get_unconfirmed_changes,
    async_list_managed_networks,
    async_merge_network,
    async_rotate_network_key,
    network_change,
)
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from . import (
    CONFIG_ENTRY_DATA_MULTIPAN,
    DATASET_CH15,
    DATASET_CH16,
    DATASET_INSECURE_NW_KEY,
    TEST_BORDER_AGENT_ID,
)

from tests.components.thread import KEY_DELAY, LATE_TAKE_S

XPAN_CH15 = "f642646da209b1d0"
XPAN_CH16 = "f642646da209b1c0"


pytestmark = pytest.mark.usefixtures("preferred_ch15")


@pytest.fixture
async def preferred_ch15(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
    otbr_config_entry_multipan: str,
) -> str:
    """Make the channel 15 network preferred; the router runs the channel 16 one."""
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    dataset_id = next(
        entry.id
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == XPAN_CH15
    )
    store.preferred_dataset = dataset_id
    return dataset_id


def _shared(hass: HomeAssistant) -> ConfigEntry:
    """Return the router whose radio is shared with Zigbee."""
    return next(
        entry
        for entry in hass.config_entries.async_entries(otbr.DOMAIN)
        if entry.data == CONFIG_ENTRY_DATA_MULTIPAN
    )


async def _setup_own_radio_router(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a second router, on a radio of its own, on the channel 16 network."""
    entry = MockConfigEntry(
        domain=otbr.DOMAIN,
        data={"url": "http://otbr-2:8081"},
        title="Second router",
        unique_id="second",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _setup_failing_router(
    hass: HomeAssistant, error: Exception, state: ConfigEntryState
) -> MockConfigEntry:
    """Add a second router whose setup fails with error."""
    entry = MockConfigEntry(
        domain=otbr.DOMAIN,
        data={"url": "http://otbr-2:8081"},
        title="Second router",
        unique_id="second",
    )
    entry.add_to_hass(hass)
    with patch("python_otbr_api.OTBR.get_border_agent_id", side_effect=error):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is state
    return entry


def _merge_patches() -> Any:
    return (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock),
    )


def _applied(pending: bytes) -> bytes:
    """Return the dataset a router runs once the pending dataset took effect."""
    tlvs = tlv_parser.parse_tlv(pending.hex())
    del tlvs[MeshcopTLVType.PENDINGTIMESTAMP]
    del tlvs[MeshcopTLVType.DELAYTIMER]
    return bytes.fromhex(tlv_parser.encode_tlv(tlvs))


async def _wait_for_the_switch(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    freezer.tick(300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_list(hass: HomeAssistant) -> None:
    """The router is listed for the network it runs."""
    (router,) = await async_list_managed_networks(hass)

    assert router.extended_pan_id == XPAN_CH16
    assert router.name == "OpenThread Border Router"
    assert router.integration == "otbr"
    assert router.border_agent_id == TEST_BORDER_AGENT_ID.hex()


async def test_list_without_network(hass: HomeAssistant) -> None:
    """A router without an active dataset is not listed."""
    with patch("python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=None):
        assert await async_list_managed_networks(hass) == []


@pytest.mark.parametrize(
    ("api_version", "takes"), [(None, False), ("0.5.0", False), ("0.6.0", True)]
)
async def test_list_whether_a_router_takes_pending_datasets(
    hass: HomeAssistant, takes: bool
) -> None:
    """A router older than REST API 0.6.0 is listed, as one that takes none."""
    (router,) = await OTBRBorderRouterManager(hass).async_get_routers()

    assert router.takes_pending_dataset is takes


async def test_list_a_router_whose_api_version_cannot_be_read(
    hass: HomeAssistant,
) -> None:
    """The router still counts for its network, as one that takes no pending dataset."""
    with patch(
        "python_otbr_api.OTBR.registers_pending_dataset_with_leader",
        side_effect=python_otbr_api.OTBRError,
    ):
        (router,) = await OTBRBorderRouterManager(hass).async_get_routers()

    assert router.extended_pan_id == XPAN_CH16
    assert not router.takes_pending_dataset


async def test_list_without_border_agent_id(hass: HomeAssistant) -> None:
    """A router that has no border agent ID is listed without one."""
    with patch(
        "python_otbr_api.OTBR.get_border_agent_id",
        side_effect=python_otbr_api.GetBorderAgentIdNotSupportedError,
    ):
        (router,) = await async_list_managed_networks(hass)

    assert router.border_agent_id is None


async def test_list_with_a_failed_border_agent_id_read(hass: HomeAssistant) -> None:
    """A router whose border agent ID cannot be read is still listed, without one."""
    with patch(
        "python_otbr_api.OTBR.get_border_agent_id",
        side_effect=python_otbr_api.OTBRError("timeout"),
    ):
        (router,) = await async_list_managed_networks(hass)

    assert router.extended_pan_id == XPAN_CH16
    assert router.border_agent_id is None


async def test_issues_are_judged_against_each_routers_own_dataset(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A router that missed a change keeps the issues of the dataset it runs."""
    shared = _shared(hass)
    get_active_dataset_tlvs.return_value = DATASET_INSECURE_NW_KEY
    assert await hass.config_entries.async_reload(shared.entry_id)
    issue_id = f"insecure_thread_network_{shared.entry_id}"
    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id)
    xpan = tlv_parser.parse_tlv(DATASET_INSECURE_NW_KEY.hex())[MeshcopTLVType.EXTPANID]

    await OTBRBorderRouterManager(hass).async_network_changed(
        DATASET_CH16, {str(xpan).lower()}
    )

    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id)


async def test_a_router_unloaded_during_its_read_is_skipped(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
) -> None:
    """Refreshing the issues passes over a router unloaded while it was read."""

    async def read_and_unload() -> bytes:
        assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
        return DATASET_CH16

    get_active_dataset_tlvs.side_effect = read_and_unload
    with patch(
        "homeassistant.components.otbr.border_router_manager.update_issues"
    ) as update_issues:
        await OTBRBorderRouterManager(hass).async_network_changed(
            DATASET_CH16, {XPAN_CH16}
        )

    update_issues.assert_not_called()


async def test_a_router_unloaded_before_its_read_starts_is_skipped(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """A router unloaded before its read starts is left out, not the listing."""
    second = await _setup_own_radio_router(hass)
    data = second.runtime_data
    reads = 0

    async def read_and_unload_the_other() -> bytes:
        nonlocal reads
        reads += 1
        if reads == 1:
            # What an unload does last, before the other read starts.
            del second.runtime_data
        return DATASET_CH16

    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs",
        side_effect=read_and_unload_the_other,
    ):
        routers = await OTBRBorderRouterManager(hass).async_get_routers()
    second.runtime_data = data

    assert [router.key for router in routers] == [otbr_config_entry_multipan]


async def test_a_router_unloaded_before_its_turn_is_skipped(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Refreshing the issues passes over a router unloaded before it is read."""
    second = await _setup_own_radio_router(hass)
    data = second.runtime_data
    reads = 0

    async def read_and_unload_the_other() -> bytes:
        nonlocal reads
        reads += 1
        if reads == 1:
            # What an unload does last, before the loop reaches the other.
            del second.runtime_data
        return DATASET_CH16

    with (
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            side_effect=read_and_unload_the_other,
        ),
        patch(
            "homeassistant.components.otbr.border_router_manager.update_issues"
        ) as update_issues,
    ):
        await OTBRBorderRouterManager(hass).async_network_changed(
            DATASET_CH16, {XPAN_CH16}
        )
    second.runtime_data = data

    assert reads == 1
    update_issues.assert_called_once()


async def test_an_unloaded_router_is_not_read(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """A router listed before its entry unloaded is no longer read."""
    manager = OTBRBorderRouterManager(hass)
    (router,) = await manager.async_get_routers()
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)

    with pytest.raises(HomeAssistantError) as exc_info:
        await manager.async_get_active_dataset(router)

    assert exc_info.value.translation_key == "router_not_loaded"
    assert exc_info.value.translation_placeholders == {"router": router.name}


async def test_a_router_that_cannot_be_read_keeps_a_change(
    hass: HomeAssistant, get_active_dataset_tlvs: AsyncMock
) -> None:
    """A router that cannot be read is left out of the panel, but may run a change."""
    get_active_dataset_tlvs.side_effect = python_otbr_api.OTBRError("down")
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_CH15, (9, 0), store)

    assert await async_list_managed_networks(hass) == []
    await async_drop_unless_landed(hass, XPAN_CH15, generation)

    assert changes.is_unconfirmed(XPAN_CH15, store)


@pytest.mark.parametrize("during_the_write", [False, True], ids=["after", "during"])
async def test_a_change_through_an_unloaded_router_is_read_back_through_another(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, during_the_write: bool
) -> None:
    """Unloading the router that wrote a change hands its network to Thread."""
    second = await _setup_own_radio_router(hass)

    async def write(*args: Any, **kwargs: Any) -> None:
        if during_the_write:
            assert await hass.config_entries.async_unload(second.entry_id)

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=write),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
    ):
        async with async_get_dataset_lock(hass):
            await second.runtime_data.set_channel(hass, 20, delay=300)
    if not during_the_write:
        assert await hass.config_entries.async_unload(second.entry_id)

    moved = tlv_parser.parse_tlv(DATASET_CH16.hex())
    moved[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(20)
    moved[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    moved_tlvs = tlv_parser.encode_tlv(moved)
    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs",
        return_value=bytes.fromhex(moved_tlvs),
    ):
        freezer.tick(300 + WRITE_WINDOW_S + LATE_TAKE_S)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    store = await async_get_store(hass)
    assert moved_tlvs in [entry.tlv for entry in store.datasets.values()]
    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed(XPAN_CH16, store)


async def test_a_strict_listing_keeps_the_routers_read(hass: HomeAssistant) -> None:
    """A router that cannot be read fails a strict listing, which holds the others."""
    second = await _setup_own_radio_router(hass)
    reads = 0

    async def first_unreadable() -> bytes:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise python_otbr_api.OTBRError("down")
        return DATASET_CH16

    with (
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            side_effect=first_unreadable,
        ),
        pytest.raises(BorderRoutersUnread) as err,
    ):
        await OTBRBorderRouterManager(hass).async_get_routers(unreadable_raises=True)

    assert [router.key for router in err.value.routers] == [second.entry_id]


async def test_a_router_set_up_again_during_a_strict_listing_is_unreadable(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """What was read of a router set up again need not be the router now."""
    second = await _setup_own_radio_router(hass)
    data = second.runtime_data
    reads = 0

    async def read_and_set_up_the_other_again() -> bytes:
        nonlocal reads
        reads += 1
        if reads == 1:
            second.runtime_data = Mock()
        return DATASET_CH16

    with (
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            side_effect=read_and_set_up_the_other_again,
        ),
        pytest.raises(BorderRoutersUnread) as err,
    ):
        await OTBRBorderRouterManager(hass).async_get_routers(unreadable_raises=True)
    second.runtime_data = data

    assert [router.key for router in err.value.routers] == [otbr_config_entry_multipan]


@pytest.mark.parametrize(
    ("error", "state"),
    [
        pytest.param(
            python_otbr_api.OTBRError("down"), ConfigEntryState.SETUP_RETRY, id="retry"
        ),
        pytest.param(
            python_otbr_api.GetBorderAgentIdNotSupportedError,
            ConfigEntryState.SETUP_ERROR,
            id="error",
        ),
    ],
)
async def test_a_router_not_loaded_keeps_a_change(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """A configured router that is not loaded may run a change."""
    await _setup_failing_router(hass, error, state)
    changes = await async_get_unconfirmed_changes(hass)
    store = await async_get_store(hass)
    generation = await changes.async_record(XPAN_CH16, (9, 0), store)

    await async_drop_unless_landed(hass, XPAN_CH16, generation)

    assert changes.is_unconfirmed(XPAN_CH16, store)
    assert [router.key for router in await async_list_managed_networks(hass)] == [
        otbr_config_entry_multipan
    ]


@pytest.mark.parametrize("set_up_again", [False, True], ids=["unloaded", "reloaded"])
async def test_a_router_unloaded_during_the_check_is_not_written(
    hass: HomeAssistant, otbr_config_entry_multipan: str, set_up_again: bool
) -> None:
    """The write goes through the router as loaded after the check, or not at all."""
    manager = OTBRBorderRouterManager(hass)
    (router,) = await manager.async_get_routers()

    async def unload_meanwhile() -> None:
        if set_up_again:
            assert await hass.config_entries.async_reload(otbr_config_entry_multipan)
        else:
            assert await hass.config_entries.async_unload(otbr_config_entry_multipan)

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await manager.async_set_pending_dataset(router, DATASET_CH15, unload_meanwhile)

    assert exc_info.value.translation_key == "router_not_loaded"
    set_pending.assert_not_called()


@pytest.mark.parametrize("under_way", [False, True])
async def test_unloading_hands_over_only_a_read_back_under_way(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, under_way: bool
) -> None:
    """A read-back that is done hands nothing over; one under way does, once."""
    second = await _setup_own_radio_router(hass)
    moved = tlv_parser.parse_tlv(DATASET_CH16.hex())
    moved[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(20)
    moved[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    runs_moved = patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs",
        return_value=bytes.fromhex(tlv_parser.encode_tlv(moved)),
    )
    writes = (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
    )
    with writes[0], writes[1]:
        async with async_get_dataset_lock(hass):
            await second.runtime_data.set_channel(hass, 20, delay=300)
    with runs_moved:
        freezer.tick(300 + WRITE_WINDOW_S + LATE_TAKE_S)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    if under_way:
        with writes[0], writes[1], runs_moved:
            async with async_get_dataset_lock(hass):
                await second.runtime_data.set_channel(hass, 21, delay=300)

    with patch(
        "homeassistant.components.otbr.util.async_read_back_network"
    ) as hand_over:
        assert await hass.config_entries.async_unload(second.entry_id)

    assert hand_over.call_count == under_way


async def test_list_reads_routers_side_by_side(hass: HomeAssistant) -> None:
    """Routers are read at once, so slow ones do not add up."""
    await _setup_own_radio_router(hass)
    started = 0
    both = asyncio.Event()

    async def slow_dataset() -> bytes:
        nonlocal started
        started += 1
        if started == 2:
            both.set()
        await both.wait()
        return DATASET_CH16

    with patch(
        "python_otbr_api.OTBR.get_active_dataset_tlvs", side_effect=slow_dataset
    ):
        async with asyncio.timeout(1):
            (listed,) = await async_list_managed_networks(hass)

    assert listed.extended_pan_id == XPAN_CH16


async def test_merge(hass: HomeAssistant) -> None:
    """The preferred dataset goes to the router as pending dataset."""
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
    ):
        assert await async_merge_network(hass, XPAN_CH16) == 300

    (tlvs,) = set_pending.call_args.args
    pending = tlv_parser.parse_tlv(tlvs.hex())
    assert str(pending[MeshcopTLVType.EXTPANID]).lower() == XPAN_CH15
    stamp = pending[MeshcopTLVType.ACTIVETIMESTAMP]
    assert isinstance(stamp, tlv_parser.Timestamp)
    assert stamp.seconds == 2


async def test_a_router_unloaded_before_the_write_hands_the_windows_back(
    hass: HomeAssistant,
) -> None:
    """A router unloaded before its write was sent leaves no window behind."""
    shared = _shared(hass)
    stamp = network_change._async_stamp

    async def unload_then_stamp(*args: Any) -> Any:
        # Right before the write: the merge's last step before it.
        await hass.config_entries.async_unload(shared.entry_id)
        return await stamp(*args)

    get_pending, set_pending_patch = _merge_patches()
    with (
        get_pending,
        set_pending_patch as set_pending,
        patch.object(network_change, "_async_stamp", unload_then_stamp),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == "router_not_loaded"
    set_pending.assert_not_awaited()
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_CH15) == 0
    assert windows.seconds_left(XPAN_CH16) == 0


@pytest.mark.parametrize("api_version", [None, "0.5.0"])
async def test_a_router_keeping_pending_datasets_to_itself_carries_no_change(
    hass: HomeAssistant,
) -> None:
    """A router older than REST API 0.6.0 is no router to change the network through."""
    get_pending, set_pending_patch = _merge_patches()
    with (
        get_pending,
        set_pending_patch as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == "border_routers_unsupported"
    set_pending.assert_not_awaited()
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_CH15) == 0
    assert windows.seconds_left(XPAN_CH16) == 0


@pytest.mark.parametrize("api_version", [None, "0.5.0"])
async def test_a_router_keeping_pending_datasets_to_itself_is_not_written(
    hass: HomeAssistant,
) -> None:
    """Written to all the same, the router refuses before anything is sent."""
    manager = OTBRBorderRouterManager(hass)
    (router,) = await manager.async_get_routers()
    check = AsyncMock()

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await manager.async_set_pending_dataset(router, DATASET_CH15, check)

    assert exc_info.value.translation_key == "pending_dataset_unsupported"
    check.assert_not_awaited()
    set_pending.assert_not_called()


async def test_merge_through_a_router_that_takes_pending_datasets(
    hass: HomeAssistant,
) -> None:
    """A router of REST API 0.6.0 carries the merge, though an older one comes first."""
    second = await _setup_own_radio_router(hass)
    legacy = _shared(hass).runtime_data.api

    with (
        patch.object(
            python_otbr_api.OTBR,
            "registers_pending_dataset_with_leader",
            autospec=True,
            side_effect=lambda api: api is not legacy,
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch.object(
            python_otbr_api.OTBR, "set_pending_dataset_tlvs", autospec=True
        ) as set_pending,
    ):
        assert await async_merge_network(hass, XPAN_CH16) == 300

    (api, _) = set_pending.call_args.args
    assert api is second.runtime_data.api


async def test_a_refusal_for_keeping_pending_datasets_sent_nothing(
    hass: HomeAssistant,
) -> None:
    """The router is not asked whether a refused write may still propagate."""
    manager = OTBRBorderRouterManager(hass)
    (router,) = await manager.async_get_routers()

    assert not await manager.async_write_in_flight(
        router,
        HomeAssistantError(
            translation_domain=otbr.DOMAIN,
            translation_key="pending_dataset_unsupported",
        ),
    )


@pytest.mark.parametrize(
    ("error", "key", "remaining"),
    [
        pytest.param(
            aiohttp.ServerDisconnectedError(),
            "change_outcome_unknown",
            300 + WRITE_WINDOW_S + LATE_TAKE_S,
            id="disconnected",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetRejectedError("rejected by leader"),
            "pending_dataset_rejected",
            0,
            id="rejected",
        ),
    ],
)
async def test_a_router_unloaded_after_a_failed_write_keeps_the_windows(
    hass: HomeAssistant, error: Exception, key: str, remaining: int
) -> None:
    """A write that failed as its router went away may still propagate, unless rejected."""
    shared = _shared(hass)

    async def unload_and_fail(*_args: Any) -> None:
        await hass.config_entries.async_unload(shared.entry_id)
        raise error

    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=unload_and_fail,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == key
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left(XPAN_CH16) == remaining


async def test_a_channel_change_waits_for_another_routers_pending_dataset(
    hass: HomeAssistant,
) -> None:
    """A pending dataset on any router of the network refuses the channel change."""
    await _setup_own_radio_router(hass)
    shared_api = _shared(hass).runtime_data.api

    async def pending_dataset(api: python_otbr_api.OTBR) -> bytes | None:
        # Scheduled elsewhere; it has not reached the shared router yet.
        return None if api is shared_api else DATASET_CH15

    with (
        patch.object(python_otbr_api.OTBR, "get_pending_dataset_tlvs", pending_dataset),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        async with async_get_dataset_lock(hass):
            await _shared(hass).runtime_data.set_channel(hass, 20, delay=300)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert exc_info.value.translation_placeholders == {"router": "Second router"}
    set_channel.assert_not_awaited()


async def test_rotate_network_key(hass: HomeAssistant) -> None:
    """The router gets its own dataset with a new network key."""
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
    ):
        assert await async_rotate_network_key(hass, XPAN_CH16) == KEY_DELAY

    (tlvs,) = set_pending.call_args.args
    pending = tlv_parser.parse_tlv(tlvs.hex())
    active = tlv_parser.parse_tlv(DATASET_CH16.hex())
    assert str(pending[MeshcopTLVType.EXTPANID]).lower() == XPAN_CH16
    assert (
        pending[MeshcopTLVType.NETWORKKEY].data
        != active[MeshcopTLVType.NETWORKKEY].data
    )


async def test_change_channel(hass: HomeAssistant) -> None:
    """The router gets its own dataset on the new channel."""
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
    ):
        assert await async_change_channel(hass, XPAN_CH16, 20) == 300

    (tlvs,) = set_pending.call_args.args
    pending = tlv_parser.parse_tlv(tlvs.hex())
    channel = pending[MeshcopTLVType.CHANNEL]
    assert isinstance(channel, tlv_parser.Channel)
    assert channel.channel == 20
    assert str(pending[MeshcopTLVType.EXTPANID]).lower() == XPAN_CH16


async def test_change_channel_off_a_pinned_channel(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
) -> None:
    """A radio shared with Zigbee keeps the network on its channel."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=16)
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_change_channel(hass, XPAN_CH16, 20)

    assert exc_info.value.translation_key == "channel_pinned"
    assert exc_info.value.translation_placeholders == {"pinned": "16"}
    set_pending.assert_not_awaited()


async def test_merge_refused_with_pending_dataset(hass: HomeAssistant) -> None:
    """A router holding a pending dataset is not written to."""
    with (
        patch(
            "python_otbr_api.OTBR.get_pending_dataset_tlvs",
            return_value=DATASET_CH15,
        ),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    set_pending.assert_not_awaited()


async def test_merge_off_a_pinned_channel_is_refused(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
) -> None:
    """A radio shared with Zigbee keeps the merge on its channel."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=20)
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == "channel_conflict"
    set_pending.assert_not_awaited()


async def test_merge_onto_the_pinned_channel(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
) -> None:
    """A merge onto the channel a shared radio keeps goes ahead."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=15)
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", new_callable=AsyncMock
        ) as set_pending,
    ):
        await async_merge_network(hass, XPAN_CH16)

    set_pending.assert_awaited_once()


async def test_an_ignored_router_keeps_no_channel(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
) -> None:
    """An ignored discovery of a shared radio keeps no network on its channel."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=20)
    assert await hass.config_entries.async_remove(_shared(hass).entry_id)
    await _setup_own_radio_router(hass)
    MockConfigEntry(
        domain=otbr.DOMAIN,
        source=SOURCE_IGNORE,
        data=CONFIG_ENTRY_DATA_MULTIPAN,
        unique_id="ignored",
    ).add_to_hass(hass)

    get_pending, set_pending_patch = _merge_patches()
    with get_pending, set_pending_patch as set_pending:
        assert await async_merge_network(hass, XPAN_CH16) == 300

    set_pending.assert_awaited_once()


async def test_pinned_router_unreachable(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
) -> None:
    """A pinned router that cannot be asked which network it runs refuses."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=20)
    await _setup_own_radio_router(hass)
    shared_api = _shared(hass).runtime_data.api

    async def active_dataset(api: python_otbr_api.OTBR) -> bytes:
        if api is shared_api:
            raise python_otbr_api.OTBRError
        return DATASET_CH16

    get_pending, set_pending_patch = _merge_patches()
    with (
        patch.object(python_otbr_api.OTBR, "get_active_dataset_tlvs", active_dataset),
        get_pending,
        set_pending_patch as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == "pinned_router_unreachable"
    set_pending.assert_not_awaited()


async def test_pinned_router_not_loaded(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
) -> None:
    """A pinned router that is not loaded refuses a change off its channel."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=20)
    await _setup_own_radio_router(hass)
    assert await hass.config_entries.async_unload(_shared(hass).entry_id)

    get_pending, set_pending_patch = _merge_patches()
    with (
        get_pending,
        set_pending_patch as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)
    assert exc_info.value.translation_key == "pinned_router_not_loaded"
    set_pending.assert_not_awaited()

    # A change onto the channel it keeps passes the pins, but a router that
    # is not loaded may hold a pending dataset.
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=15)
    get_pending, set_pending_patch = _merge_patches()
    with (
        get_pending,
        set_pending_patch as set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)
    assert exc_info.value.translation_key == "router_unlisted"
    set_pending.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (python_otbr_api.PendingDatasetOutcomeUnknownError, "change_outcome_unknown"),
        (
            python_otbr_api.PendingDatasetRejectedError("rejected by leader"),
            "pending_dataset_rejected",
        ),
    ],
)
async def test_merge_write_fails(
    hass: HomeAssistant,
    error: Any,
    key: str,
) -> None:
    """A write that may have landed is unknown; a rejection is the router's error."""
    with (
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=error),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await async_merge_network(hass, XPAN_CH16)

    assert exc_info.value.translation_key == key


async def test_merged_refreshes_issues(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
    issue_registry: ir.IssueRegistry,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The router's repair issues are judged against the network it moved onto."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=15)
    shared = _shared(hass)
    # Set up again with Zigbee on channel 15 and the router on 16.
    assert await hass.config_entries.async_reload(shared.entry_id)
    issue_id = f"otbr_zha_channel_collision_{shared.entry_id}"
    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id)

    get_pending, set_pending_patch = _merge_patches()
    with get_pending, set_pending_patch as set_pending:
        await async_merge_network(hass, XPAN_CH16)
    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id)

    get_active_dataset_tlvs.return_value = _applied(set_pending.await_args.args[0])
    await _wait_for_the_switch(hass, freezer)

    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id) is None


async def test_other_networks_keep_their_issues(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router on a network that did not change keeps its repair issues."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=15)
    shared = _shared(hass)
    assert await hass.config_entries.async_reload(shared.entry_id)
    issue_id = f"otbr_zha_channel_collision_{shared.entry_id}"
    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id)
    await _setup_own_radio_router(hass)
    shared_api = shared.runtime_data.api
    elsewhere = tlv_parser.parse_tlv(DATASET_CH16.hex())
    elsewhere[MeshcopTLVType.EXTPANID] = tlv_parser.MeshcopTLVItem(
        MeshcopTLVType.EXTPANID, bytes.fromhex("1122334455667788")
    )

    merged: bytes | None = None

    async def active_dataset(api: python_otbr_api.OTBR) -> bytes:
        # The shared router runs a network the merge does not touch.
        if api is shared_api:
            return bytes.fromhex(tlv_parser.encode_tlv(elsewhere))
        return merged or DATASET_CH16

    get_pending, set_pending_patch = _merge_patches()
    with (
        patch.object(python_otbr_api.OTBR, "get_active_dataset_tlvs", active_dataset),
        get_pending,
        set_pending_patch as set_pending,
    ):
        await async_merge_network(hass, XPAN_CH16)
        set_pending.assert_awaited_once()
        merged = _applied(set_pending.await_args.args[0])
        await _wait_for_the_switch(hass, freezer)

    store = await async_get_store(hass)
    assert merged.hex() in (entry.tlv.lower() for entry in store.datasets.values())
    assert issue_registry.async_get_issue(otbr.DOMAIN, issue_id)


async def test_unload_lists_no_router(hass: HomeAssistant) -> None:
    """Unloading the entry takes its router off the list; the manager stays."""
    entry = _shared(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await async_list_managed_networks(hass) == []

    assert await hass.config_entries.async_setup(entry.entry_id)
    (listed,) = await async_list_managed_networks(hass)
    assert listed.extended_pan_id == XPAN_CH16
