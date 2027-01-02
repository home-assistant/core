"""Test the Thread border router interface."""

from collections.abc import Callable, Coroutine
from contextlib import AbstractContextManager, nullcontext
from typing import Any, override
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.thread import (
    BorderRouterFeature,
    ThreadBorderRouter,
    async_add_dataset,
    async_change_channel,
    async_follow_pending_dataset,
    async_get_dataset,
    async_merge_network,
    async_register_border_router,
    async_rotate_network_key,
)
from homeassistant.components.thread.border_router import (
    FOLLOW_DELAY,
    FOLLOW_RETRY_DELAYS,
)
from homeassistant.components.thread.dataset_store import async_get_store
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import DATASET_1, DATASET_1_LARGER_TIMESTAMP, DATASET_2, DATASET_3


async def test_change_channel(hass: HomeAssistant) -> None:
    """Test the pending dataset of a channel change."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(DATASET_1)

    await async_change_channel(hass, border_router, 20, 300000)

    border_router.async_set_pending_dataset_tlvs.assert_awaited_once()
    pending_tlvs = border_router.async_set_pending_dataset_tlvs.await_args.args[0]
    pending = {
        tag: str(item) for tag, item in tlv_parser.parse_tlv(pending_tlvs.hex()).items()
    }
    active = {tag: str(item) for tag, item in tlv_parser.parse_tlv(DATASET_1).items()}
    # Only the channel changes, with timestamps one second ahead of the active one
    assert pending == active | {
        MeshcopTLVType.ACTIVETIMESTAMP: "0000000000020000",
        MeshcopTLVType.CHANNEL: "000014",
        MeshcopTLVType.DELAYTIMER: "000493e0",
        MeshcopTLVType.PENDINGTIMESTAMP: "0000000000020000",
    }


@pytest.mark.parametrize(
    ("active_dataset", "translation_key"),
    [
        pytest.param(None, "border_router_has_no_dataset", id="no_dataset"),
        pytest.param(b"", "border_router_has_no_dataset", id="empty_dataset"),
        pytest.param(
            b"\x0e\x08", "border_router_dataset_invalid", id="invalid_dataset"
        ),
        pytest.param(
            bytes.fromhex(f"0e08{'ff' * 6}0000"),
            "border_router_dataset_invalid",
            id="last_timestamp",
        ),
    ],
)
async def test_change_channel_no_usable_dataset(
    hass: HomeAssistant, active_dataset: bytes | None, translation_key: str
) -> None:
    """Test nothing is written if the border router has no dataset to change."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_active_dataset_tlvs.return_value = active_dataset

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_change_channel(hass, border_router, 20, 300000)

    assert exc_info.value.translation_key == translation_key
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()


def _border_router(dataset: str) -> AsyncMock:
    """Return a border router which runs a dataset."""
    border_router = AsyncMock(spec=ThreadBorderRouter)
    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(dataset)
    border_router.async_get_pending_dataset_tlvs.return_value = None
    return border_router


def _pending_dataset(border_router: AsyncMock) -> dict[int, str]:
    """Return the pending dataset written to a border router."""
    border_router.async_set_pending_dataset_tlvs.assert_awaited_once()
    dataset = border_router.async_set_pending_dataset_tlvs.await_args.args[0]
    return {tag: str(item) for tag, item in tlv_parser.parse_tlv(dataset.hex()).items()}


async def _add_dataset(hass: HomeAssistant, dataset: str) -> str:
    """Store a dataset and return its ID."""
    await async_add_dataset(hass, "test", dataset)
    store = await async_get_store(hass)
    (dataset_id,) = (
        entry.id for entry in store.datasets.values() if entry.tlv == dataset
    )
    return dataset_id


async def test_merge_network(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a network is given the newest dataset of the one it is merged into."""
    dataset_id = await _add_dataset(hass, DATASET_1)
    border_router = _border_router(DATASET_2)
    target_router = _border_router(DATASET_1_LARGER_TIMESTAMP)
    unreachable = _border_router(DATASET_1)
    unreachable.async_get_active_dataset_tlvs.side_effect = HomeAssistantError
    unreachable.async_get_pending_dataset_tlvs.side_effect = HomeAssistantError
    async_register_border_router(hass, "test", border_router)
    async_register_border_router(hass, "test", target_router)
    async_register_border_router(hass, "test", unreachable)

    await async_merge_network(hass, border_router, dataset_id, 28800000)

    dataset = tlv_parser.parse_tlv(DATASET_1)
    assert _pending_dataset(border_router) == {
        tag: str(item) for tag, item in dataset.items()
    } | {
        # Ahead of both networks
        MeshcopTLVType.ACTIVETIMESTAMP: "0000000000030000",
        MeshcopTLVType.DELAYTIMER: "01b77400",
        MeshcopTLVType.PENDINGTIMESTAMP: "0000000000030000",
    }
    target_router.async_set_pending_dataset_tlvs.assert_not_awaited()

    # The merged network runs the dataset, and the store follows
    pending = border_router.async_set_pending_dataset_tlvs.await_args.args[0]
    border_router.async_get_active_dataset_tlvs.return_value = pending
    freezer.tick(28800 + FOLLOW_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert await async_get_dataset(hass, dataset_id) == pending.hex()


async def test_merge_network_with_a_newer_dataset(hass: HomeAssistant) -> None:
    """Test a network which is ahead of the one it is merged into takes the dataset."""
    dataset_id = await _add_dataset(hass, DATASET_1)
    border_router = _border_router(
        DATASET_2.replace("0E080000000000010000", "0E080000000000050000")
    )

    await async_merge_network(hass, border_router, dataset_id, 28800000)

    pending = _pending_dataset(border_router)
    assert pending[MeshcopTLVType.ACTIVETIMESTAMP] == "0000000000060000"


async def test_merge_network_dataset_deleted(hass: HomeAssistant) -> None:
    """Test the dataset a merge was asked for can be deleted while it is prepared."""
    dataset_id = await _add_dataset(hass, DATASET_1)
    border_router = _border_router(DATASET_2)
    target_router = _border_router(DATASET_1)

    async def get_pending_dataset() -> None:
        (await async_get_store(hass)).datasets.pop(dataset_id, None)

    target_router.async_get_pending_dataset_tlvs.side_effect = get_pending_dataset
    async_register_border_router(hass, "test", target_router)

    await async_merge_network(hass, border_router, dataset_id, 28800000)

    assert _pending_dataset(border_router)[MeshcopTLVType.EXTPANID] == (
        "1111111122222222"
    )
    assert not (await async_get_store(hass)).datasets


@pytest.mark.parametrize(
    ("active_dataset", "stored_dataset", "pending_dataset", "translation_key"),
    [
        pytest.param(DATASET_1, DATASET_1, None, "same_network", id="same_network"),
        pytest.param(
            DATASET_2, DATASET_1, b"pending", "network_changing", id="changing"
        ),
        pytest.param(
            DATASET_2,
            # Without the PSKc
            "0E080000000000010000000300000F35060004001FFFE0020811111111222222220708FD"
            "AD70BFE5AA15DD051000112233445566778899AABBCCDDEEFF030E4F70656E5468726561"
            "6444656D6F010212340C0402A0F7F8",
            None,
            "incomplete_dataset",
            id="incomplete",
        ),
    ],
)
async def test_merge_network_refused(
    hass: HomeAssistant,
    active_dataset: str,
    stored_dataset: str,
    pending_dataset: bytes | None,
    translation_key: str,
) -> None:
    """Test a network is not moved onto a dataset it can't or shouldn't get."""
    dataset_id = await _add_dataset(hass, stored_dataset)
    border_router = _border_router(active_dataset)
    target_router = _border_router(stored_dataset)
    target_router.async_get_pending_dataset_tlvs.return_value = pending_dataset
    async_register_border_router(hass, "test", border_router)
    async_register_border_router(hass, "test", target_router)

    with pytest.raises(HomeAssistantError) as exc_info:
        await async_merge_network(hass, border_router, dataset_id, 28800000)

    assert exc_info.value.translation_key == translation_key
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()


@pytest.mark.parametrize(
    ("active", "pending"),
    [
        pytest.param(DATASET_2, DATASET_1_LARGER_TIMESTAMP, id="merged_into_it"),
        # Not known to the other border routers of the network yet
        pytest.param(DATASET_1, DATASET_2, id="same_network"),
    ],
)
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda hass, router, _: async_change_channel(hass, router, 20, 300000),
            id="change_channel",
        ),
        pytest.param(
            lambda hass, router, dataset_id: async_merge_network(
                hass, router, dataset_id, 28800000
            ),
            id="merge_network",
        ),
        pytest.param(
            lambda hass, router, _: async_rotate_network_key(hass, router, 28800000),
            id="rotate_network_key",
        ),
    ],
)
async def test_network_which_is_changing(
    hass: HomeAssistant,
    active: str,
    pending: str,
    change: Callable[
        [HomeAssistant, ThreadBorderRouter, str], Coroutine[Any, Any, None]
    ],
) -> None:
    """Test a network is not changed while another border router has a change of it."""
    dataset_id = await _add_dataset(hass, DATASET_3)
    border_router = _border_router(DATASET_1)
    other_router = _border_router(active)
    other_router.async_get_pending_dataset_tlvs.return_value = bytes.fromhex(pending)
    unreachable = _border_router(DATASET_2)
    unreachable.async_get_pending_dataset_tlvs.side_effect = HomeAssistantError
    malformed = _border_router(DATASET_2)
    malformed.async_get_pending_dataset_tlvs.return_value = b"\x0e\x08"
    for each in (border_router, unreachable, malformed, other_router):
        async_register_border_router(hass, "test", each)

    with pytest.raises(HomeAssistantError) as exc_info:
        await change(hass, border_router, dataset_id)
    assert exc_info.value.translation_key == "network_changing"
    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()

    # The change has taken effect
    other_router.async_get_pending_dataset_tlvs.return_value = None
    await change(hass, border_router, dataset_id)
    border_router.async_set_pending_dataset_tlvs.assert_awaited_once()


async def test_rotate_network_key(hass: HomeAssistant) -> None:
    """Test a network is given its own dataset with a new network key."""
    border_router = _border_router(DATASET_1)

    await async_rotate_network_key(hass, border_router, 28800000)

    pending = _pending_dataset(border_router)
    active = {tag: str(item) for tag, item in tlv_parser.parse_tlv(DATASET_1).items()}
    network_key = pending[MeshcopTLVType.NETWORKKEY]
    assert len(bytes.fromhex(network_key)) == 16
    assert network_key != active[MeshcopTLVType.NETWORKKEY]
    assert pending == active | {
        MeshcopTLVType.ACTIVETIMESTAMP: "0000000000020000",
        MeshcopTLVType.DELAYTIMER: "01b77400",
        MeshcopTLVType.NETWORKKEY: network_key,
        MeshcopTLVType.PENDINGTIMESTAMP: "0000000000020000",
    }

    # Every rotation makes a new one
    border_router.async_set_pending_dataset_tlvs.reset_mock()
    await async_rotate_network_key(hass, border_router, 28800000)
    assert _pending_dataset(border_router)[MeshcopTLVType.NETWORKKEY] != network_key


@pytest.mark.parametrize(
    "read",
    [
        pytest.param({"return_value": bytes.fromhex(DATASET_1)}, id="same_network"),
        # It may be a border router of the network
        pytest.param({"side_effect": HomeAssistantError}, id="unreachable"),
    ],
)
async def test_change_channel_checks_the_network(
    hass: HomeAssistant, read: dict[str, Any]
) -> None:
    """Test a dataset another border router of the network can't run is refused."""
    border_router = _border_router(DATASET_1)
    shared_radio = _border_router(DATASET_1)
    shared_radio.async_get_active_dataset_tlvs.configure_mock(**read)
    shared_radio.async_validate_active_dataset_tlvs.side_effect = HomeAssistantError(
        "radio is shared"
    )
    other_network = _border_router(DATASET_2)
    for each in (border_router, other_network, shared_radio):
        async_register_border_router(hass, "test", each)

    with pytest.raises(HomeAssistantError, match="radio is shared"):
        await async_change_channel(hass, border_router, 20, 300000)

    border_router.async_set_pending_dataset_tlvs.assert_not_awaited()
    # It refuses a dataset itself when it is written
    border_router.async_validate_active_dataset_tlvs.assert_not_awaited()
    other_network.async_validate_active_dataset_tlvs.assert_not_awaited()


async def _stored_dataset(hass: HomeAssistant) -> str | None:
    """Return the only stored dataset."""
    dataset_ids = list((await async_get_store(hass)).datasets)
    assert len(dataset_ids) == 1
    dataset = await async_get_dataset(hass, dataset_ids[0])
    return dataset and dataset.upper()


@pytest.mark.parametrize(
    ("write_error", "expectation"),
    [
        pytest.param(None, nullcontext(), id="written"),
        pytest.param(
            HomeAssistantError("no answer"),
            pytest.raises(HomeAssistantError, match="no answer"),
            id="no_answer",
        ),
    ],
)
async def test_store_follows_a_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    write_error: HomeAssistantError | None,
    expectation: AbstractContextManager[Any],
) -> None:
    """Test the stored dataset is updated once the network has switched."""
    await async_add_dataset(hass, "test", DATASET_1)
    unreachable = _border_router(DATASET_1)
    border_router = _border_router(DATASET_1)
    border_router.async_set_pending_dataset_tlvs.side_effect = write_error
    async_register_border_router(hass, "test", _border_router(DATASET_2))
    async_register_border_router(hass, "test", unreachable)
    async_register_border_router(hass, "test", border_router)

    with expectation:
        await async_change_channel(hass, border_router, 20, 300000)
    unreachable.async_get_active_dataset_tlvs.side_effect = HomeAssistantError
    border_router.async_get_active_dataset_tlvs.reset_mock()

    async def advance(seconds: float) -> None:
        freezer.tick(seconds)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    await advance(300)
    border_router.async_get_active_dataset_tlvs.assert_not_awaited()

    # The router has not switched yet
    await advance(FOLLOW_DELAY)
    border_router.async_get_active_dataset_tlvs.assert_awaited_once()
    assert await _stored_dataset(hass) == DATASET_1

    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(
        DATASET_1_LARGER_TIMESTAMP
    )
    await advance(FOLLOW_RETRY_DELAYS[0])
    assert await _stored_dataset(hass) == DATASET_1_LARGER_TIMESTAMP

    # Nothing is left to follow
    border_router.async_get_active_dataset_tlvs.reset_mock()
    await advance(FOLLOW_RETRY_DELAYS[1])
    border_router.async_get_active_dataset_tlvs.assert_not_awaited()


@pytest.mark.parametrize(
    "dataset",
    [
        pytest.param("340400000000", id="no_network"),
        pytest.param("02081111111122222222340400000000", id="no_timestamp"),
    ],
)
async def test_incomplete_pending_dataset_is_not_followed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, dataset: str
) -> None:
    """Test a border router isn't asked for a change which can't be recognized."""
    await async_add_dataset(hass, "test", DATASET_1)
    border_router = _border_router(DATASET_1_LARGER_TIMESTAMP)
    async_register_border_router(hass, "test", border_router)

    async_follow_pending_dataset(hass, bytes.fromhex(dataset))
    freezer.tick(FOLLOW_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    border_router.async_get_active_dataset_tlvs.assert_not_awaited()


async def test_store_gives_up_on_a_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a change which never takes effect is not followed forever."""
    await async_add_dataset(hass, "test", DATASET_1)
    border_router = _border_router(DATASET_1)
    async_register_border_router(hass, "test", border_router)
    await async_change_channel(hass, border_router, 20, 300000)
    border_router.async_get_active_dataset_tlvs.reset_mock()

    for delay in (300 + FOLLOW_DELAY, *FOLLOW_RETRY_DELAYS, 86400, 86400):
        freezer.tick(delay)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    reads = border_router.async_get_active_dataset_tlvs.await_count
    assert reads == 1 + len(FOLLOW_RETRY_DELAYS)
    assert await _stored_dataset(hass) == DATASET_1


async def test_store_does_not_add_a_network(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a change of a network which isn't stored doesn't store it."""
    border_router = _border_router(DATASET_1)
    async_register_border_router(hass, "test", border_router)
    await async_change_channel(hass, border_router, 20, 300000)
    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(
        DATASET_1_LARGER_TIMESTAMP
    )

    freezer.tick(300 + FOLLOW_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not (await async_get_store(hass)).datasets


async def test_store_passes_over_an_unusable_dataset(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a dataset the store rejects doesn't end the wait for a usable one."""
    await async_add_dataset(hass, "test", DATASET_1)
    no_timestamp = _border_router("02081111111122222222")
    border_router = _border_router(DATASET_1)
    async_register_border_router(hass, "test", no_timestamp)
    async_register_border_router(hass, "test", border_router)
    await async_change_channel(hass, border_router, 20, 300000)

    border_router.async_get_active_dataset_tlvs.return_value = bytes.fromhex(
        DATASET_1_LARGER_TIMESTAMP
    )
    freezer.tick(300 + FOLLOW_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert await _stored_dataset(hass) == DATASET_1_LARGER_TIMESTAMP


async def test_store_does_not_add_a_deleted_network(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a network deleted while its border router is read stays deleted."""
    await async_add_dataset(hass, "test", DATASET_1)
    store = await async_get_store(hass)
    border_router = _border_router(DATASET_1)
    async_register_border_router(hass, "test", border_router)
    await async_change_channel(hass, border_router, 20, 300000)

    async def get_active_dataset() -> bytes:
        store.async_delete(next(iter(store.datasets)))
        return bytes.fromhex(DATASET_1_LARGER_TIMESTAMP)

    border_router.async_get_active_dataset_tlvs.side_effect = get_active_dataset
    freezer.tick(300 + FOLLOW_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert not store.datasets


class ReadOnlyBorderRouter(ThreadBorderRouter):
    """A border router which implements no more than it has to."""

    @override
    async def async_get_supported_features(self) -> BorderRouterFeature:
        return BorderRouterFeature(0)

    @override
    async def async_get_border_agent_id(self) -> bytes:
        raise NotImplementedError

    @override
    async def async_get_extended_address(self) -> bytes | None:
        raise NotImplementedError

    @override
    async def async_get_active_dataset_tlvs(self) -> bytes | None:
        raise NotImplementedError

    @override
    async def async_get_pending_dataset_tlvs(self) -> bytes | None:
        raise NotImplementedError

    @override
    async def async_set_pending_dataset_tlvs(self, dataset: bytes) -> None:
        raise NotImplementedError

    @override
    async def async_validate_active_dataset_tlvs(self, dataset: bytes) -> None:
        raise NotImplementedError

    @override
    async def async_set_active_dataset_tlvs(self, dataset: bytes) -> None:
        raise NotImplementedError


async def test_reset_unsupported() -> None:
    """Test a border router can't be reset unless its backend implements it."""
    with pytest.raises(HomeAssistantError) as exc_info:
        await ReadOnlyBorderRouter().async_reset()

    assert exc_info.value.translation_key == "border_router_reset_unsupported"
