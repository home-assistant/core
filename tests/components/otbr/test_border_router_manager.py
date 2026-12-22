"""Test the OpenThread Border Routers as border routers thread manages."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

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
    async_drop_unless_landed,
    async_get_dataset_lock,
    async_get_store,
    async_get_unconfirmed_changes,
    async_list_managed_networks,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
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

from tests.components.thread import LATE_TAKE_S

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


async def test_unload_lists_no_router(hass: HomeAssistant) -> None:
    """Unloading the entry takes its router off the list; the manager stays."""
    entry = _shared(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await async_list_managed_networks(hass) == []

    assert await hass.config_entries.async_setup(entry.entry_id)
    (listed,) = await async_list_managed_networks(hass)
    assert listed.extended_pan_id == XPAN_CH16
