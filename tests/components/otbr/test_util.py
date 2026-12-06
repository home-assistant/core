"""Test OTBR Utility functions."""

from collections.abc import Generator
import dataclasses
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import python_otbr_api
from python_otbr_api import (
    ActiveDataSet,
    OTBRError,
    PendingDatasetOutcomeUnknownError,
    PendingDatasetRejectedError,
    Timestamp,
    tlv_parser,
)

from homeassistant.components import otbr
from homeassistant.components.otbr.const import WRITE_WINDOW_S
from homeassistant.components.thread import (
    NetworkDatasetConflict,
    PropagationWindows,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_unconfirmed_changes,
    dataset_store,
    pending_dataset,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from . import BASE_URL, DATASET_CH15, DATASET_CH16

from tests.components.thread import LATE_TAKE_S, async_open_window

OTBR_MULTIPAN_URL = "http://core-silabs-multiprotocol:8081"
OTBR_NON_MULTIPAN_URL = "/dev/ttyAMA1"


@pytest.fixture(autouse=True)
def mock_supervisor_client(supervisor_client: AsyncMock) -> None:
    """Mock supervisor client."""


async def test_get_allowed_channel(
    hass: HomeAssistant, multiprotocol_addon_manager_mock
) -> None:
    """Test get_allowed_channel."""

    # OTBR multipan + No configured channel -> no restriction
    multiprotocol_addon_manager_mock.async_get_channel.return_value = None
    assert await otbr.util.get_allowed_channel(hass, OTBR_MULTIPAN_URL) is None

    # OTBR multipan + multipan using channel 15 -> 15
    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15
    assert await otbr.util.get_allowed_channel(hass, OTBR_MULTIPAN_URL) == 15

    # OTBR no multipan + multipan using channel 15 -> no restriction
    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15
    assert await otbr.util.get_allowed_channel(hass, OTBR_NON_MULTIPAN_URL) is None


async def test_factory_reset(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_border_agent_id: AsyncMock,
) -> None:
    """Test factory_reset."""
    new_ba_id = b"new_ba_id"
    get_border_agent_id.return_value = new_ba_id
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    assert config_entry.unique_id != new_ba_id.hex()
    with (
        patch("python_otbr_api.OTBR.factory_reset") as factory_reset_mock,
        patch(
            "python_otbr_api.OTBR.delete_active_dataset"
        ) as delete_active_dataset_mock,
    ):
        await config_entry.runtime_data.factory_reset(hass)

    delete_active_dataset_mock.assert_not_called()
    factory_reset_mock.assert_called_once_with()

    # Check the unique_id is updated
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    assert config_entry.unique_id == new_ba_id.hex()


async def test_factory_reset_not_supported(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Test factory_reset."""
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    with (
        patch(
            "python_otbr_api.OTBR.factory_reset",
            side_effect=python_otbr_api.FactoryResetNotSupportedError,
        ) as factory_reset_mock,
        patch(
            "python_otbr_api.OTBR.delete_active_dataset"
        ) as delete_active_dataset_mock,
    ):
        await config_entry.runtime_data.factory_reset(hass)

    delete_active_dataset_mock.assert_called_once_with()
    factory_reset_mock.assert_called_once_with()


async def test_factory_reset_error_1(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Test factory_reset."""
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    with (
        patch(
            "python_otbr_api.OTBR.factory_reset",
            side_effect=python_otbr_api.OTBRError,
        ) as factory_reset_mock,
        patch(
            "python_otbr_api.OTBR.delete_active_dataset"
        ) as delete_active_dataset_mock,
        pytest.raises(
            HomeAssistantError,
        ),
    ):
        await config_entry.runtime_data.factory_reset(hass)

    delete_active_dataset_mock.assert_not_called()
    factory_reset_mock.assert_called_once_with()


async def test_factory_reset_error_2(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Test factory_reset."""
    config_entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    with (
        patch(
            "python_otbr_api.OTBR.factory_reset",
            side_effect=python_otbr_api.FactoryResetNotSupportedError,
        ) as factory_reset_mock,
        patch(
            "python_otbr_api.OTBR.delete_active_dataset",
            side_effect=python_otbr_api.OTBRError,
        ) as delete_active_dataset_mock,
        pytest.raises(
            HomeAssistantError,
        ),
    ):
        await config_entry.runtime_data.factory_reset(hass)

    delete_active_dataset_mock.assert_called_once_with()
    factory_reset_mock.assert_called_once_with()


# The pending dataset a change of DATASET_CH16 to channel 15 has the router hold
DATASET_CH16_PENDING = (
    "0E080000000000020000"  # ACTIVETIMESTAMP
    "340400006699"  # DELAYTIMER
    "000300000F"  # CHANNEL
    "35060004001FFFE0"  # CHANNELMASK
    "0208F642646DA209B1C0"  # EXTPANID
    "0708FDF57B5A0FE2AAF6"  # MESHLOCALPREFIX
    "0510DE98B5BA1A528FEE049D4B4B01835375"  # NETWORKKEY
    "030D4F70656E546872656164204841"  # NETWORKNAME
    "010225A4"  # PANID
    "0410F5DD18371BFD29E1A601EF6FFAD94C03"  # PSKC
    "0C0402A0F7F8"  # SECURITYPOLICY
)


@pytest.fixture
def router_on_its_network() -> Generator[None]:
    """Have the router report the network of DATASET_CH16 as its active one."""
    with patch(
        "python_otbr_api.OTBR.get_active_dataset",
        return_value=ActiveDataSet(
            channel=16,
            extended_pan_id="F642646DA209B1C0",
            active_timestamp=Timestamp(seconds=1, ticks=0),
        ),
    ):
        yield


@pytest.fixture
def no_pending_dataset() -> Generator[None]:
    """Have the router hold no pending dataset, its change through or dropped."""
    with patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None):
        yield


async def _set_channel(hass: HomeAssistant, channel: int, delay: float = 300) -> None:
    """Change the router's channel as its websocket command does."""
    (entry,) = hass.config_entries.async_entries(otbr.DOMAIN)
    async with async_get_dataset_lock(hass):
        await entry.runtime_data.set_channel(hass, channel, delay=delay)


def _puts(aioclient_mock: AiohttpClientMocker) -> list[Any]:
    return [call for call in aioclient_mock.mock_calls if call[0].upper() == "PUT"]


def _dataset_without(tag: tlv_parser.MeshcopTLVType) -> bytes:
    """Return DATASET_CH16 without one of its TLVs."""
    dataset = tlv_parser.parse_tlv(DATASET_CH16.hex())
    dataset.pop(tag)
    return bytes.fromhex(tlv_parser.encode_tlv(dataset))


@pytest.mark.usefixtures("otbr_config_entry_multipan", "router_on_its_network")
async def test_a_pending_dataset_on_the_router_refuses_the_change(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """python-otbr-api asks the router for a pending dataset before writing one."""
    aioclient_mock.get(f"{BASE_URL}/node/dataset/pending", text=DATASET_CH16_PENDING)

    with pytest.raises(HomeAssistantError) as exc_info:
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    assert _puts(aioclient_mock) == []


@pytest.mark.usefixtures("otbr_config_entry_multipan", "router_on_its_network")
async def test_a_failed_pending_dataset_read_writes_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A router whose pending dataset cannot be read is not written to."""
    aioclient_mock.get(
        f"{BASE_URL}/node/dataset/pending",
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
    )

    with pytest.raises(HomeAssistantError):
        await _set_channel(hass, 15)

    assert _puts(aioclient_mock) == []
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


@pytest.mark.usefixtures("otbr_config_entry_multipan", "router_on_its_network")
async def test_the_router_refuses_a_second_pending_dataset(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A router that checks If-None-Match itself refuses a second pending dataset."""
    aioclient_mock.get(f"{BASE_URL}/node/dataset/pending", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(
        f"{BASE_URL}/node/dataset/pending",
        status=HTTPStatus.PRECONDITION_FAILED,
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "pending_dataset_in_place"
    ((_, _, _, headers),) = _puts(aioclient_mock)
    assert headers["If-None-Match"] == "*"


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_behind_the_store_is_refused(hass: HomeAssistant) -> None:
    """A router running an older dataset than the one stored is refused unsent."""
    newer = tlv_parser.parse_tlv(DATASET_CH16.hex())
    newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=10
    )
    await dataset_store.async_add_dataset(hass, "otbr", tlv_parser.encode_tlv(newer))

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as mock_set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    mock_set_pending.assert_not_awaited()
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_apart_from_the_store_is_refused(hass: HomeAssistant) -> None:
    """A router running another dataset at the stored timestamp is refused unsent."""
    store = await dataset_store.async_get_store(hass)
    (entry,) = store.datasets.values()
    renamed = tlv_parser.parse_tlv(DATASET_CH16.hex())
    renamed[tlv_parser.MeshcopTLVType.NETWORKNAME] = tlv_parser.NetworkName(
        tlv_parser.MeshcopTLVType.NETWORKNAME, b"Renamed"
    )
    store.datasets[entry.id] = dataclasses.replace(
        entry, tlv=tlv_parser.encode_tlv(renamed)
    )

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as mock_set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    mock_set_pending.assert_not_awaited()


@pytest.mark.parametrize(
    "active_tlvs",
    [
        bytes.fromhex("0E0800000000"),
        _dataset_without(tlv_parser.MeshcopTLVType.EXTPANID),
    ],
    ids=["truncated", "no_extended_pan_id"],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_dataset_naming_no_network_is_refused(
    hass: HomeAssistant, get_active_dataset_tlvs: AsyncMock, active_tlvs: bytes
) -> None:
    """A router whose active dataset names no network is refused unsent."""
    get_active_dataset_tlvs.return_value = active_tlvs
    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as mock_set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "router_dataset_invalid"
    mock_set_pending.assert_not_awaited()


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_without_an_active_timestamp_is_behind_the_store(
    hass: HomeAssistant, get_active_dataset_tlvs: AsyncMock
) -> None:
    """A router reporting no active timestamp is behind any stored one."""
    get_active_dataset_tlvs.return_value = _dataset_without(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP
    )
    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as mock_set_pending,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    mock_set_pending.assert_not_awaited()


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_an_unanswered_change_is_reported(hass: HomeAssistant) -> None:
    """A change whose outcome is unknown is reported as such."""
    with (
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=PendingDatasetOutcomeUnknownError("no answer"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15)

    assert exc_info.value.translation_key == "pending_dataset_unanswered"
    # The leader may take it late, so the window stays open a while longer.
    windows = await async_get_propagation_windows(hass)
    assert (
        windows.seconds_left("f642646da209b1c0") == 300 + WRITE_WINDOW_S + LATE_TAKE_S
    )


async def test_a_channel_change_records_the_window(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """The change is recorded as propagating on the mesh for its delay."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 5 * 300


async def test_a_channel_change_refuses_while_a_change_propagates(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
) -> None:
    """A change still propagating on the mesh refuses another."""
    await async_open_window(hass, "f642646da209b1c0", 300)

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as mock_set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "dataset_propagating"
    assert exc_info.value.translation_placeholders == {"remaining": "300"}
    mock_set_channel.assert_not_awaited()


@pytest.mark.parametrize(
    ("unreadable", "translation_key"),
    [(False, "router_dataset_changed"), (True, "router_unreadable")],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_changed_before_the_write_is_not_written(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    unreadable: bool,
    translation_key: str,
) -> None:
    """The router is read again right before the write: another controller may move it."""
    original = PropagationWindows._async_set
    changed = False

    async def change_then_save(
        self: PropagationWindows, until: dict[str, float | None]
    ) -> None:
        nonlocal changed
        if not changed:
            changed = True
            if unreadable:
                get_active_dataset_tlvs.side_effect = python_otbr_api.OTBRError
            else:
                get_active_dataset_tlvs.return_value = DATASET_CH15
        await original(self, until)

    with (
        patch.object(PropagationWindows, "_async_set", change_then_save),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == translation_key
    set_channel.assert_not_awaited()
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_dataset_stored_before_the_write_calls_it_off(
    hass: HomeAssistant,
) -> None:
    """A dataset of the network stored after the router was judged refuses the write."""
    newer = tlv_parser.parse_tlv(DATASET_CH16.hex())
    newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    original = PropagationWindows._async_set
    imported = False

    async def import_then_save(
        self: PropagationWindows, until: dict[str, float | None]
    ) -> None:
        nonlocal imported
        if not imported:
            imported = True
            await dataset_store.async_add_dataset(
                hass, "test", tlv_parser.encode_tlv(newer)
            )
        await original(self, until)

    with (
        patch.object(PropagationWindows, "_async_set", import_then_save),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    set_channel.assert_not_awaited()
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


@pytest.mark.parametrize(
    ("registers", "pending", "window"),
    [
        (True, None, 5 * 300 + WRITE_WINDOW_S + LATE_TAKE_S),
        (
            False,
            bytes.fromhex(DATASET_CH16_PENDING),
            5 * 300 + WRITE_WINDOW_S + LATE_TAKE_S,
        ),
        (False, None, 0),
        (OTBRError("down"), None, 5 * 300 + WRITE_WINDOW_S + LATE_TAKE_S),
    ],
    ids=["leader_registering", "holds_pending", "holds_none", "unreachable"],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_dropped_change_keeps_its_window_while_it_may_propagate(
    hass: HomeAssistant,
    registers: bool | Exception,
    pending: bytes | None,
    window: int,
) -> None:
    """A change whose connection dropped asks the router what it holds.

    The router lets the change through; its answer after the dropped write
    tells whether it may still propagate.
    """
    written = False

    async def set_pending(*_: Any) -> None:
        nonlocal written
        written = True
        raise aiohttp.ServerDisconnectedError

    async def registers_with_leader(*_: Any) -> bool:
        if not written:
            return True
        if isinstance(registers, Exception):
            raise registers
        return registers

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=set_pending),
        patch(
            "python_otbr_api.OTBR.registers_pending_dataset_with_leader",
            side_effect=registers_with_leader,
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=pending),
        pytest.raises(HomeAssistantError),
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == window
    store = await dataset_store.async_get_store(hass)
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_rejected_change_hands_its_window_back(hass: HomeAssistant) -> None:
    """A change the router or the leader rejected leaves no window behind."""
    with (
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=PendingDatasetRejectedError("rejected by leader"),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_change_timing_out_before_the_write_hands_its_window_back(
    hass: HomeAssistant,
) -> None:
    """A timeout before the write leaves no window behind."""
    with (
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=TimeoutError
        ),
        pytest.raises(HomeAssistantError),
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


def _moved_to(channel: int) -> bytes:
    """Return DATASET_CH16 as the router runs it once moved to a channel."""
    dataset = tlv_parser.parse_tlv(DATASET_CH16.hex())
    dataset[tlv_parser.MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(
        channel
    )
    dataset[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = (
        tlv_parser.Timestamp.from_values(
            tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
        )
    )
    return bytes.fromhex(tlv_parser.encode_tlv(dataset))


def _dataset_with_extended_pan_id(extended_pan_id: str) -> bytes:
    """Return DATASET_CH16 for another network, newer than the stored one."""
    dataset = tlv_parser.parse_tlv(DATASET_CH16.hex())
    dataset[tlv_parser.MeshcopTLVType.EXTPANID] = tlv_parser.MeshcopTLVItem(
        tlv_parser.MeshcopTLVType.EXTPANID, bytes.fromhex(extended_pan_id)
    )
    dataset[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = (
        tlv_parser.Timestamp.from_values(
            tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=9
        )
    )
    return bytes.fromhex(tlv_parser.encode_tlv(dataset))


async def test_a_channel_change_is_stored_once_the_router_runs_it(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The change is built from the router's dataset; stored once the router runs it."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_pending:
        await _set_channel(hass, 15, delay=5 * 300)
    set_pending.assert_awaited_once()
    pending = tlv_parser.parse_tlv(set_pending.await_args.args[0].hex())
    assert pending[
        tlv_parser.MeshcopTLVType.CHANNEL
    ] == tlv_parser.Channel.from_channel(15)
    assert pending[
        tlv_parser.MeshcopTLVType.DELAYTIMER
    ] == tlv_parser.DelayTimer.from_milliseconds(5 * 300 * 1000)

    # Not before the change is through: the mesh still runs the old dataset.
    store = await dataset_store.async_get_store(hass)
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]

    moved = _moved_to(15)
    get_active_dataset_tlvs.return_value = moved
    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [moved]


async def test_a_change_read_back_refreshes_the_repair_issues(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    multiprotocol_addon_manager_mock: Mock,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
) -> None:
    """The router's repair issues are judged against the channel it moved to."""
    multiprotocol_addon_manager_mock.async_get_channel = Mock(return_value=15)
    # Set up again with Zigbee on channel 15 and the router on 16.
    assert await hass.config_entries.async_reload(otbr_config_entry_multipan)
    issue_id = f"otbr_zha_channel_collision_{otbr_config_entry_multipan}"
    assert issue_registry.async_get_issue("otbr", issue_id)

    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    get_active_dataset_tlvs.return_value = _moved_to(15)
    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_registry.async_get_issue("otbr", issue_id) is None


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_an_unanswered_change_is_read_back(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change whose outcome is unknown is stored if the router runs it once through."""
    with (
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=PendingDatasetOutcomeUnknownError("no answer"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "pending_dataset_unanswered"
    store = await dataset_store.async_get_store(hass)
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]
    # The leader may take it late, so the window stays open a while longer.
    windows = await async_get_propagation_windows(hass)
    assert (
        windows.seconds_left("f642646da209b1c0")
        == 5 * 300 + WRITE_WINDOW_S + LATE_TAKE_S
    )

    moved = _moved_to(15)
    get_active_dataset_tlvs.return_value = moved
    freezer.tick(5 * 300 + WRITE_WINDOW_S + LATE_TAKE_S)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [moved]


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_rejected_change_is_not_read_back(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A write the router refused sent nothing, so there is nothing to read back."""
    with (
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=PendingDatasetRejectedError("not attached"),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await _set_channel(hass, 15, delay=5 * 300)
    reads = get_active_dataset_tlvs.await_count

    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_active_dataset_tlvs.await_count == reads


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_switching_late_is_read_back_again(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router still on the old dataset once the delay is through is read again."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)

    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    store = await dataset_store.async_get_store(hass)
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]

    moved = _moved_to(15)
    get_active_dataset_tlvs.return_value = moved
    freezer.tick(pending_dataset.READ_BACK_RETRY_S)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [moved]


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_router_that_cannot_be_read_back_is_tried_again(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A read-back that fails is tried again, a few times at most."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)

    get_active_dataset_tlvs.side_effect = HomeAssistantError("down")
    reads = get_active_dataset_tlvs.await_count
    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(pending_dataset.READ_BACK_TRIES):
        freezer.tick(pending_dataset.READ_BACK_RETRY_S)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        get_active_dataset_tlvs.await_count - reads == pending_dataset.READ_BACK_TRIES
    )


@pytest.mark.usefixtures("otbr_config_entry_multipan", "no_pending_dataset")
async def test_a_router_on_a_network_the_store_does_not_know_did_not_take_the_change(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router that left for a network the store does not know is not stored."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)

    get_active_dataset_tlvs.return_value = _dataset_with_extended_pan_id(
        "0102030405060708"
    )
    reads = get_active_dataset_tlvs.await_count
    for seconds in (5 * 300, *[pending_dataset.READ_BACK_RETRY_S] * 5):
        freezer.tick(seconds)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # Read on through the retries, then as thread lists the routers, for their
    # datasets, for pending ones and for the router written through.
    assert (
        get_active_dataset_tlvs.await_count - reads
        == pending_dataset.READ_BACK_TRIES + 3
    )
    store = await dataset_store.async_get_store(hass)
    assert [entry.tlv for entry in store.datasets.values()] == [DATASET_CH16.hex()]
    changes = await async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed("f642646da209b1c0", store)


async def test_unloading_the_router_calls_its_read_back_off(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router unloaded before the change is through is not read back."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
    reads = get_active_dataset_tlvs.await_count

    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_active_dataset_tlvs.await_count == reads


async def test_malformed_read_back_data_is_tried_again(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router that answers a read-back with malformed data is read again."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)

    get_active_dataset_tlvs.return_value = bytes.fromhex("0E0800000000")
    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    moved = _moved_to(15)
    get_active_dataset_tlvs.return_value = moved
    freezer.tick(pending_dataset.READ_BACK_RETRY_S)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await dataset_store.async_get_store(hass)
    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [moved]


async def test_a_router_unloaded_during_the_write_is_not_read_back(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router unloaded while its change is written schedules no read-back."""

    async def unload(*_args: Any, **_kwargs: Any) -> None:
        await hass.config_entries.async_unload(otbr_config_entry_multipan)

    (entry,) = hass.config_entries.async_entries(otbr.DOMAIN)
    data = entry.runtime_data
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=unload):
        async with async_get_dataset_lock(hass):
            await data.set_channel(hass, 15, delay=5 * 300)
    reads = get_active_dataset_tlvs.await_count

    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_active_dataset_tlvs.await_count == reads


async def test_a_changed_network_the_store_does_not_know_is_stored(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The network a change was written for is stored once it runs it, known or not."""
    store = await dataset_store.async_get_store(hass)
    store.datasets.clear()
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)

    moved = _moved_to(15)
    get_active_dataset_tlvs.return_value = moved
    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [moved]


@pytest.mark.parametrize(
    ("pending", "held"),
    [
        pytest.param(None, False, id="none pending"),
        pytest.param(DATASET_CH15, True, id="still pending"),
    ],
)
async def test_a_change_that_did_not_land_holds_the_network_no_longer(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
    pending: bytes | None,
    held: bool,
) -> None:
    """A router read back on its old dataset throughout, holding no pending one, did not take the change."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    assert changes.is_unconfirmed("f642646da209b1c0", store)

    with patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=pending):
        for seconds in (5 * 300, *[pending_dataset.READ_BACK_RETRY_S] * 4):
            freezer.tick(seconds)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert changes.is_unconfirmed("f642646da209b1c0", store) is held


async def test_a_change_stored_elsewhere_is_told_to_the_managers(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A change an import stored before the read-back still refreshes the managers."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    moved = _moved_to(15)
    await dataset_store.async_add_dataset(hass, "test", moved.hex())
    get_active_dataset_tlvs.return_value = moved

    with patch(
        "homeassistant.components.otbr.util.async_notify_network_stored"
    ) as notify:
        freezer.tick(5 * 300)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    notify.assert_awaited_once_with(hass, "f642646da209b1c0")


async def test_an_unreadable_router_is_read_on_while_its_change_awaits_confirmation(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router that cannot be read is read again, more slowly, until it can."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    get_active_dataset_tlvs.side_effect = OTBRError("unreachable")
    for seconds in (5 * 300, *[pending_dataset.READ_BACK_RETRY_S] * 4):
        freezer.tick(seconds)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    moved = _moved_to(15)
    get_active_dataset_tlvs.side_effect = None
    get_active_dataset_tlvs.return_value = moved
    freezer.tick(pending_dataset.READ_BACK_SLOW_RETRY_S)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await dataset_store.async_get_store(hass)
    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [moved]


async def test_a_change_is_recorded_before_it_is_sent(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """A change awaits confirmation from before it is sent."""
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    recorded: list[bool] = []

    async def write(*_args: Any, **_kwargs: Any) -> None:
        recorded.append(changes.is_unconfirmed("f642646da209b1c0", store))

    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=write):
        await _set_channel(hass, 15, delay=5 * 300)

    assert recorded == [True]
    change = changes.get("f642646da209b1c0")
    assert change is not None
    assert change.writer == (otbr.DOMAIN, otbr_config_entry_multipan)


async def test_a_change_refused_unsent_holds_the_network_no_longer(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """A change the router refused takes its record back."""
    with (
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=PendingDatasetRejectedError("not attached"),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    assert not changes.is_unconfirmed("f642646da209b1c0", store)


async def test_a_router_ahead_of_the_store_is_confirmed_only_past_its_dataset(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
) -> None:
    """Storing what the router ran before the change confirms nothing."""
    ahead = tlv_parser.parse_tlv(DATASET_CH16.hex())
    ahead[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=5
    )
    get_active_dataset_tlvs.return_value = bytes.fromhex(tlv_parser.encode_tlv(ahead))
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)

    await dataset_store.async_add_dataset(hass, "test", tlv_parser.encode_tlv(ahead))
    assert changes.is_unconfirmed("f642646da209b1c0", store)

    ahead[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=6
    )
    await dataset_store.async_add_dataset(hass, "test", tlv_parser.encode_tlv(ahead))
    assert not changes.is_unconfirmed("f642646da209b1c0", store)


@pytest.mark.usefixtures("no_pending_dataset")
async def test_a_router_ahead_of_the_store_read_on_its_old_dataset_did_not_take_the_change(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The store catches up with the router, and the change holds the network no longer."""
    ahead = tlv_parser.parse_tlv(DATASET_CH16.hex())
    ahead[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=5
    )
    ahead_tlvs = bytes.fromhex(tlv_parser.encode_tlv(ahead))
    get_active_dataset_tlvs.return_value = ahead_tlvs
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)

    freezer.tick(5 * 300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [bytes.fromhex(entry.tlv) for entry in store.datasets.values()] == [
        ahead_tlvs
    ]
    assert changes.is_unconfirmed("f642646da209b1c0", store)

    for _ in range(pending_dataset.READ_BACK_TRIES - 1):
        freezer.tick(pending_dataset.READ_BACK_RETRY_S)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert not changes.is_unconfirmed("f642646da209b1c0", store)


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_no_channel_change_while_an_earlier_one_awaits_confirmation(
    hass: HomeAssistant,
) -> None:
    """The router may have missed the earlier change, which a new one would clash with."""
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    await changes.async_record("f642646da209b1c0", (1000, 0), store)

    with (
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "dataset_unconfirmed"
    set_channel.assert_not_awaited()


async def test_a_router_unloaded_before_its_write_is_not_written_to(
    hass: HomeAssistant, otbr_config_entry_multipan: str
) -> None:
    """Unloaded while the change was recorded, nothing would read it back."""
    changes = await async_get_unconfirmed_changes(hass)
    store = await dataset_store.async_get_store(hass)
    record = changes.async_record

    async def unload_then_record(*args: Any, **kwargs: Any) -> str:
        assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
        return await record(*args, **kwargs)

    with (
        patch.object(changes, "async_record", side_effect=unload_then_record),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "router_reloaded"
    set_channel.assert_not_awaited()
    assert not changes.is_unconfirmed("f642646da209b1c0", store)


async def test_a_channel_change_read_back_tells_the_managers(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The managers are told of the dataset stored, as for thread's own read-backs."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"):
        await _set_channel(hass, 15, delay=5 * 300)
    moved = _moved_to(15)
    get_active_dataset_tlvs.return_value = moved
    with patch(
        "homeassistant.components.otbr.util.async_notify_network_changed"
    ) as notify:
        freezer.tick(5 * 300)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    notify.assert_awaited_once_with(hass, moved, {"f642646da209b1c0"})


async def test_whether_a_change_landed_is_left_to_thread(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router read on its old dataset leaves thread to read the other routers."""
    with (
        patch("homeassistant.components.otbr.util.async_drop_unless_landed") as drop,
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"),
    ):
        await _set_channel(hass, 15, delay=5 * 300)
        changes = await async_get_unconfirmed_changes(hass)
        change = changes.get("f642646da209b1c0")
        assert change is not None
        for seconds in (5 * 300, *[pending_dataset.READ_BACK_RETRY_S] * 4):
            freezer.tick(seconds)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    drop.assert_awaited_once_with(hass, "f642646da209b1c0", change.generation)


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_no_channel_change_through_a_router_behind_another(
    hass: HomeAssistant,
) -> None:
    """A router behind another managed router of its network missed a change."""
    with (
        patch(
            "homeassistant.components.otbr.util.async_newest_elsewhere",
            return_value=(5, 0),
        ) as newest,
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "router_dataset_outdated"
    set_channel.assert_not_awaited()
    (entry,) = hass.config_entries.async_entries(otbr.DOMAIN)
    newest.assert_awaited_once_with(
        hass, tlv_parser.parse_tlv(DATASET_CH16.hex()), (otbr.DOMAIN, entry.entry_id)
    )


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_no_channel_change_while_another_router_runs_another_dataset(
    hass: HomeAssistant,
) -> None:
    """Routers of a network on different datasets at one timestamp may be split."""
    with (
        patch(
            "homeassistant.components.otbr.util.async_newest_elsewhere",
            side_effect=NetworkDatasetConflict("other router"),
        ),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "router_dataset_conflict"
    assert exc_info.value.translation_placeholders == {"other": "other router"}
    set_channel.assert_not_awaited()


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_a_channel_change_refused_while_devices_move(
    hass: HomeAssistant,
) -> None:
    """Devices moved onto the network refuse a channel change, as such."""
    windows = await async_get_propagation_windows(hass)
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel:
        async with windows.async_hold(("f642646da209b1c0",), 900):
            with pytest.raises(HomeAssistantError) as exc_info:
                await _set_channel(hass, 15, delay=5 * 300)

    assert exc_info.value.translation_key == "network_devices_moving"
    set_channel.assert_not_awaited()
