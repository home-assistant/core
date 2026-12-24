"""Test OTBR Websocket API."""

import asyncio
from collections.abc import Generator
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
import python_otbr_api
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components import otbr, thread
from homeassistant.components.thread import (
    async_get_dataset_lock,
    async_get_propagation_windows,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, Event, HomeAssistant

from . import (
    BASE_URL,
    DATASET_CH15,
    DATASET_CH16,
    TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    TEST_BORDER_AGENT_ID,
    assert_new_network_dataset,
)

from tests.components.thread import async_open_window


@pytest.fixture
async def websocket_client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Create a websocket client."""
    return await hass_ws_client(hass)


@pytest.fixture(autouse=True)
def mock_supervisor_client(supervisor_client: AsyncMock) -> None:
    """Mock supervisor client."""


@pytest.fixture(autouse=True)
def mesh_not_mid_change() -> Generator[None]:
    """Have the router report no dataset change in flight."""
    with patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None):
        yield


@pytest.mark.parametrize(
    ("dataset_tlvs", "dataset_info"),
    [
        pytest.param(
            DATASET_CH16,
            {
                "active_dataset_tlvs": DATASET_CH16.hex(),
                "channel": 16,
                "extended_pan_id": "f642646da209b1c0",
            },
            id="dataset",
        ),
        pytest.param(
            bytes.fromhex("030474657374"),
            {
                "active_dataset_tlvs": "030474657374",
                "channel": None,
                "extended_pan_id": None,
            },
            id="dataset_without_channel_and_extended_pan_id",
        ),
        pytest.param(
            None,
            {"active_dataset_tlvs": None, "channel": None, "extended_pan_id": None},
            id="no_dataset",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_get_info(
    websocket_client: MockHAClientWebSocket,
    dataset_tlvs: bytes | None,
    dataset_info: dict[str, str | int | None],
) -> None:
    """Test async_get_info."""
    with (
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=dataset_tlvs
        ),
        patch(
            "python_otbr_api.OTBR.get_border_agent_id",
            return_value=TEST_BORDER_AGENT_ID,
        ),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id({"type": "otbr/info"})
        msg = await websocket_client.receive_json()

    assert msg["success"]
    extended_address = TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()
    assert msg["result"] == {
        extended_address: {
            "url": BASE_URL,
            "border_agent_id": TEST_BORDER_AGENT_ID.hex(),
            "extended_address": extended_address,
        }
        | dataset_info
    }


async def test_get_info_no_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    otbr_config_entry_multipan: str,
) -> None:
    """Test async_get_info."""
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
    websocket_client = await hass_ws_client(hass)
    await websocket_client.send_json_auto_id({"type": "otbr/info"})

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_loaded"


@pytest.mark.parametrize(
    ("dataset_read", "message"),
    [
        pytest.param(
            {"side_effect": python_otbr_api.OTBRError},
            "Failed to call OTBR API",
            id="api_error",
        ),
        pytest.param(
            {"return_value": b"\x0e\x08"},
            "The OTBR returned a dataset that could not be parsed",
            id="invalid_dataset",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_get_info_fetch_fails(
    websocket_client: MockHAClientWebSocket,
    dataset_read: dict[str, type[Exception] | bytes],
    message: str,
) -> None:
    """Test async_get_info."""
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", **dataset_read),
        patch(
            "python_otbr_api.OTBR.get_border_agent_id",
            return_value=TEST_BORDER_AGENT_ID,
        ),
    ):
        await websocket_client.send_json_auto_id({"type": "otbr/info"})
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == {"code": "otbr_info_failed", "message": message}


async def test_create_network(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""

    with (
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs"
        ) as set_active_dataset_tlvs_mock,
        patch("python_otbr_api.OTBR.factory_reset") as factory_reset_mock,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
        ) as get_active_dataset_tlvs_mock,
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "homeassistant.components.thread.dataset_store.DatasetStore.async_add"
        ) as mock_add,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )

        msg = await websocket_client.receive_json()
        assert msg["success"]
        assert msg["result"] is None

    set_active_dataset_tlvs_mock.assert_called_once()
    assert_new_network_dataset(
        set_active_dataset_tlvs_mock.mock_calls[0][1][0].hex(), 15
    )
    factory_reset_mock.assert_called_once_with()
    assert len(set_enabled_mock.mock_calls) == 2
    assert set_enabled_mock.mock_calls[0][1][0] is False
    assert set_enabled_mock.mock_calls[1][1][0] is True
    get_active_dataset_tlvs_mock.assert_called_once()
    mock_add.assert_called_once_with(otbr.DOMAIN, DATASET_CH16.hex(), None, None)


@pytest.mark.parametrize("command", ["create_network", "set_network"])
async def test_stopping_waits_for_a_network_write(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
    command: str,
) -> None:
    """Stopping Home Assistant waits for the router to be written and switched on."""
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]
    writing = asyncio.Event()
    release = asyncio.Event()

    async def held_write(*args: Any) -> None:
        writing.set()
        await release.wait()

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.factory_reset", side_effect=held_write),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs", side_effect=held_write),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
        patch("homeassistant.components.thread.dataset_store.DatasetStore.async_add"),
    ):
        request: dict[str, Any] = {
            "type": f"otbr/{command}",
            "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        }
        if command == "set_network":
            request["dataset_id"] = dataset_id
        await websocket_client.send_json_auto_id(request)
        await writing.wait()
        stop = asyncio.create_task(hass.async_stop(force=True))
        for _ in range(20):
            await asyncio.sleep(0)
        # Nothing is stopped before the write is through.
        assert hass.state is CoreState.running
        release.set()
        await stop

    assert set_enabled_mock.mock_calls[-1][1][0] is True


async def test_a_network_write_waiting_for_the_lock_is_refused_once_stopping(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A write that gets the dataset lock only while stopping leaves the router alone."""
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]
    lock = async_get_dataset_lock(hass)

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active_dataset,
    ):
        await lock.acquire()
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        for _ in range(20):
            await asyncio.sleep(0)
        stop = asyncio.create_task(hass.async_stop(force=True))
        for _ in range(20):
            if hass.state is not CoreState.running:
                break
            await asyncio.sleep(0)
        # The shutdown jobs are through while the lock is held.
        assert hass.state is CoreState.stopping
        lock.release()
        await stop

    set_enabled_mock.assert_not_called()
    set_active_dataset.assert_not_called()
    # Refused with the websocket command gone: nothing failed.
    assert "Thread dataset change failed" not in caplog.text


async def test_create_network_resets_a_router_stuck_mid_change(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A router holding a pending dataset that never completes can be reset.

    Also while a change on its network propagates: it leaves that mesh.
    """
    await async_open_window(hass, "abcd1234abcd1234", 300)
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.factory_reset") as factory_reset_mock,
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs"),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
        ),
    ):
        msg = await _dataset_write(hass, websocket_client, "create_network")

    assert msg["success"]
    factory_reset_mock.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("held", "refused"),
    [("f642646da209b1c0", True), ("1111111122222222", False)],
)
async def test_create_network_refused_while_devices_move(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    held: str,
    refused: bool,
) -> None:
    """The router is not reset while devices move onto or off its network."""
    windows = await async_get_propagation_windows(hass)
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        # DATASET_CH16's extended PAN ID is f642646da209b1c0.
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.factory_reset") as factory_reset_mock,
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs"),
    ):
        async with windows.async_hold((held,), 300):
            msg = await _dataset_write(hass, websocket_client, "create_network")

    assert msg["success"] is not refused
    if refused:
        assert msg["error"]["code"] == "devices_moving"
        factory_reset_mock.assert_not_awaited()
    else:
        factory_reset_mock.assert_awaited_once_with()


async def test_create_network_no_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    otbr_config_entry_multipan: str,
) -> None:
    """Test create network."""
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
    websocket_client = await hass_ws_client(hass)
    await websocket_client.send_json_auto_id(
        {"type": "otbr/create_network", "extended_address": "blah"}
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_loaded"


async def test_create_network_fails_1(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with (
        patch(
            "python_otbr_api.OTBR.set_enabled",
            side_effect=python_otbr_api.OTBRError,
        ),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "set_enabled_failed"


async def test_create_network_fails_2(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with (
        patch(
            "python_otbr_api.OTBR.set_enabled",
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=python_otbr_api.OTBRError,
        ),
        patch("python_otbr_api.OTBR.factory_reset"),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "create_active_dataset_failed"


async def test_create_network_fails_3(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with (
        patch(
            "python_otbr_api.OTBR.set_enabled",
            side_effect=[None, python_otbr_api.OTBRError],
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
        ),
        patch(
            "python_otbr_api.OTBR.factory_reset",
        ),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "set_enabled_failed"


async def test_create_network_fails_4(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with (
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs"),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            side_effect=python_otbr_api.OTBRError,
        ),
        patch(
            "python_otbr_api.OTBR.factory_reset",
        ),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "get_active_dataset_tlvs_failed"


async def test_create_network_fails_5(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with (
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs"),
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=None),
        patch("python_otbr_api.OTBR.factory_reset"),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "get_active_dataset_tlvs_empty"


async def test_create_network_fails_6(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with (
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs"),
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.factory_reset",
            side_effect=python_otbr_api.OTBRError,
        ),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "factory_reset_failed"


async def test_create_network_fails_7(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        side_effect=python_otbr_api.OTBRError,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "get_extended_address_failed"


async def test_create_network_fails_8(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test create network."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_network",
                "extended_address": "blah",
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unknown_router"


async def test_set_network(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""

    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs"
        ) as set_active_dataset_tlvs_mock,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )

        msg = await websocket_client.receive_json()
        assert msg["success"]
        assert msg["result"] is None

    set_active_dataset_tlvs_mock.assert_called_once_with(DATASET_CH15)
    assert len(set_enabled_mock.mock_calls) == 2
    assert set_enabled_mock.mock_calls[0][1][0] is False
    assert set_enabled_mock.mock_calls[1][1][0] is True


async def test_set_network_refused_while_its_network_propagates(
    hass: HomeAssistant,
    otbr_config_entry_multipan,
    websocket_client,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router is not moved onto a network whose stored dataset still propagates."""
    await async_open_window(hass, "f642646da209b1d0", 300)
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs"
        ) as set_active_dataset_tlvs_mock,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "dataset_propagating"
    assert msg["error"]["translation_placeholders"] == {"remaining": "300"}
    set_active_dataset_tlvs_mock.assert_not_called()
    set_enabled_mock.assert_not_called()


async def test_set_network_onto_a_network_devices_move_onto(
    hass: HomeAssistant,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Devices moved onto a network keep no router off it."""
    windows = await async_get_propagation_windows(hass)
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]

    # Held for DATASET_CH15's extended PAN ID
    async with windows.async_hold(("f642646da209b1d0",), 300):
        with (
            patch(
                "python_otbr_api.OTBR.get_extended_address",
                return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
            ),
            patch(
                "python_otbr_api.OTBR.set_active_dataset_tlvs"
            ) as set_active_dataset_tlvs_mock,
            patch("python_otbr_api.OTBR.set_enabled"),
        ):
            await websocket_client.send_json_auto_id(
                {
                    "type": "otbr/set_network",
                    "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                    "dataset_id": dataset_id,
                }
            )
            msg = await websocket_client.receive_json()

    assert msg["success"]
    set_active_dataset_tlvs_mock.assert_called_once_with(DATASET_CH15)


async def test_set_network_no_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    otbr_config_entry_multipan: str,
) -> None:
    """Test set network."""
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
    websocket_client = await hass_ws_client(hass)
    await websocket_client.send_json_auto_id(
        {
            "type": "otbr/set_network",
            "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            "dataset_id": "abc",
        }
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_loaded"


async def test_set_network_channel_conflict(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    multiprotocol_addon_manager_mock,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""

    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[0]

    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )

        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "channel_conflict"


async def test_set_network_without_a_channel_on_a_pinned_router(
    hass: HomeAssistant,
    multiprotocol_addon_manager_mock: Mock,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A dataset naming no channel is refused on a pinned router."""
    # A different network, so the store keeps it as a second entry.
    without_channel = tlv_parser.parse_tlv(DATASET_CH15.hex())
    del without_channel[MeshcopTLVType.CHANNEL]
    await thread.async_add_dataset(hass, "test", tlv_parser.encode_tlv(without_channel))
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]
    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active_dataset,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "channel_conflict"
    set_active_dataset.assert_not_called()


async def test_set_network_unknown_dataset(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": "abc",
            }
        )

        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unknown_dataset"


async def test_set_network_fails_1(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_enabled",
            side_effect=python_otbr_api.OTBRError,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "set_enabled_failed"


async def test_set_network_fails_2(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_enabled",
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=python_otbr_api.OTBRError,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "set_active_dataset_tlvs_failed"


async def test_set_network_fails_3(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_enabled",
            side_effect=[None, python_otbr_api.OTBRError],
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "set_enabled_failed"


async def test_set_network_fails_4(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        side_effect=python_otbr_api.OTBRError,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": "abc",
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "get_extended_address_failed"


async def test_set_network_fails_5(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set network."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": "blah",
                "dataset_id": "abc",
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unknown_router"


@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_set_channel(websocket_client: MockHAClientWebSocket) -> None:
    """Test set channel."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs"
        ) as set_pending_dataset_tlvs,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {"delay": 300.0}

    set_pending_dataset_tlvs.assert_awaited_once()
    active = tlv_parser.parse_tlv(DATASET_CH16.hex())
    pending = tlv_parser.parse_tlv(set_pending_dataset_tlvs.await_args.args[0].hex())
    # The pending dataset is the active one with only the channel changed,
    # stamped one second above it so the leader and the mesh accept it.
    assert pending == active | {
        MeshcopTLVType.CHANNEL: tlv_parser.Channel.from_channel(12),
        MeshcopTLVType.ACTIVETIMESTAMP: tlv_parser.Timestamp.from_values(
            MeshcopTLVType.ACTIVETIMESTAMP, 2, 0
        ),
        MeshcopTLVType.PENDINGTIMESTAMP: tlv_parser.Timestamp.from_values(
            MeshcopTLVType.PENDINGTIMESTAMP, 2, 0
        ),
        MeshcopTLVType.DELAYTIMER: tlv_parser.DelayTimer.from_milliseconds(300000),
    }


@pytest.mark.parametrize("channel", [10, 27])
@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_set_channel_invalid_channel(
    websocket_client: MockHAClientWebSocket, channel: int
) -> None:
    """Test set channel refuses a channel outside the 2.4 GHz band."""
    with patch(
        "python_otbr_api.OTBR.set_pending_dataset_tlvs"
    ) as set_pending_dataset_tlvs:
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": channel,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"
    set_pending_dataset_tlvs.assert_not_awaited()


async def test_set_channel_multiprotocol(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set channel."""

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs"
        ) as set_pending_dataset_tlvs,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "multiprotocol_enabled"
    set_pending_dataset_tlvs.assert_not_awaited()


async def test_set_channel_no_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    otbr_config_entry_multipan: str,
) -> None:
    """Test set channel."""
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
    websocket_client = await hass_ws_client(hass)
    await websocket_client.send_json_auto_id(
        {
            "type": "otbr/set_channel",
            "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            "channel": 12,
        }
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_loaded"


def _channel_change_error(key: str, message: str) -> dict[str, Any]:
    """Return a failed channel change as sent: under its code, translated."""
    return {
        "code": "set_channel_failed",
        "message": message,
        "translation_domain": otbr.DOMAIN,
        "translation_key": key,
        "translation_placeholders": None,
    }


@pytest.mark.parametrize(
    ("error", "key", "message"),
    [
        pytest.param(
            python_otbr_api.OTBRError,
            "api_error",
            "Failed to call OTBR API",
            id="api_error",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetConflictError,
            "pending_dataset_in_place",
            "Another change to the Thread network is still in progress. "
            "Wait for it to complete, then try again",
            id="pending_dataset_in_place",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetRejectedError("rejected by leader"),
            "pending_dataset_rejected",
            "The change was rejected. The OTBR is not attached to a Thread network, "
            "is still busy with an earlier change, or the Thread network's leader "
            "refused it",
            id="pending_dataset_rejected",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetOutcomeUnknownError,
            "pending_dataset_unanswered",
            "The OTBR or the Thread network's leader did not answer in time. "
            "The change may still take effect",
            id="pending_dataset_unanswered",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_set_channel_write_fails(
    websocket_client: MockHAClientWebSocket,
    error: Exception | type[Exception],
    key: str,
    message: str,
) -> None:
    """Test set channel when the pending dataset write fails."""
    with patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=error):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == _channel_change_error(key, message)


@pytest.mark.parametrize(
    ("active_dataset", "key", "message"),
    [
        pytest.param(
            None,
            "router_has_no_dataset",
            "The OTBR is not part of a Thread network",
            id="no_dataset",
        ),
        pytest.param(
            b"\x0e\x08",
            "router_dataset_invalid",
            "The OTBR returned a dataset that could not be parsed",
            id="invalid_dataset",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_set_channel_no_usable_dataset(
    websocket_client: MockHAClientWebSocket,
    get_active_dataset_tlvs: AsyncMock,
    active_dataset: bytes | None,
    key: str,
    message: str,
) -> None:
    """Test set channel when the router has no dataset to change."""
    get_active_dataset_tlvs.return_value = active_dataset
    with patch(
        "python_otbr_api.OTBR.set_pending_dataset_tlvs"
    ) as set_pending_dataset_tlvs:
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == _channel_change_error(key, message)
    set_pending_dataset_tlvs.assert_not_awaited()


@pytest.mark.parametrize(
    "api_version",
    [
        pytest.param("0.5.0", id="writes_locally"),
        pytest.param(None, id="no_api_version"),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_set_channel_router_too_old(
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test set channel on a router that does not ask the leader."""
    with patch(
        "python_otbr_api.OTBR.set_pending_dataset_tlvs"
    ) as set_pending_dataset_tlvs:
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == _channel_change_error(
        "pending_dataset_unsupported",
        "The OTBR is too old to change the Thread network reliably. "
        "Update the OTBR, then restart Home Assistant and try again",
    )
    set_pending_dataset_tlvs.assert_not_awaited()


async def test_set_channel_fails_2(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set channel."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        side_effect=python_otbr_api.OTBRError,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "get_extended_address_failed"


async def test_set_channel_fails_3(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan,
    websocket_client,
) -> None:
    """Test set channel."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": "blah",
                "channel": 12,
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unknown_router"


async def _dataset_write(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket, command: str
) -> dict[str, Any]:
    """Send one of the commands that write a dataset, and return the reply."""
    msg: dict[str, Any] = {
        "type": f"otbr/{command}",
        "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    }
    if command == "set_network":
        await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
        dataset_store = await thread.dataset_store.async_get_store(hass)
        msg["dataset_id"] = list(dataset_store.datasets)[1]
    if command == "set_channel":
        msg["channel"] = 12
    await websocket_client.send_json_auto_id(msg)
    return await websocket_client.receive_json()


async def test_dataset_write_with_an_active_dataset_naming_no_network(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """An active dataset without an extended PAN ID refuses every write."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            # A channel, but no extended PAN ID
            return_value=bytes.fromhex("000300000f"),
        ),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs") as set_channel_mock,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "router_dataset_invalid"
    set_channel_mock.assert_not_called()
    set_enabled_mock.assert_not_called()


async def test_dataset_write_while_a_pending_dataset_is_in_place(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A router holding a pending dataset is left alone."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "pending_dataset_in_place"
    assert "still in progress" in msg["error"]["message"]
    set_enabled_mock.assert_not_called()


async def test_a_pending_dataset_refusal_is_not_hidden_by_a_failed_read(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """The refusal is known once the pending dataset is; nothing after it can mask it."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch(
            "python_otbr_api.OTBR.get_active_dataset",
            side_effect=python_otbr_api.OTBRError,
        ),
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "pending_dataset_in_place"


async def test_dataset_write_while_a_change_propagates(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router on a mesh with a change still propagating is left alone."""
    await async_open_window(hass, "abcd1234abcd1234", 300)
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            # The extended PAN ID of the network whose window is open
            return_value=bytes.fromhex("0208abcd1234abcd1234"),
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "dataset_propagating"
    assert msg["error"]["translation_placeholders"] == {"remaining": "300"}
    assert "300 seconds" in msg["error"]["message"]
    set_enabled_mock.assert_not_called()


async def test_dataset_write_while_devices_move(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A router on a mesh devices are moved onto is left alone, and says why."""
    windows = await async_get_propagation_windows(hass)
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            # The extended PAN ID of the network devices are moved onto
            return_value=bytes.fromhex("0208abcd1234abcd1234"),
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        async with windows.async_hold(("abcd1234abcd1234",), 900):
            msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "network_devices_moving"
    set_enabled_mock.assert_not_called()


async def test_a_channel_change_records_its_propagation_window(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A channel change records the window it opens on its mesh."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"),
    ):
        msg = await _dataset_write(hass, websocket_client, "set_channel")

    assert msg["success"]
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 300


@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_a_network_is_held_until_its_change_is_confirmed(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """No router joins a changed network before the store has followed the change."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"),
    ):
        msg = await _dataset_write(hass, websocket_client, "set_channel")
    assert msg["success"]

    # Through, but the router cannot be read back.
    get_active_dataset_tlvs.side_effect = python_otbr_api.OTBRError("unreachable")
    freezer.tick(300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await thread.dataset_store.async_get_store(hass)
    (entry,) = store.datasets.values()
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": entry.id,
            }
        )
        msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "dataset_unconfirmed"

    moved = tlv_parser.parse_tlv(DATASET_CH16.hex())
    moved[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(12)
    moved[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    get_active_dataset_tlvs.side_effect = None
    get_active_dataset_tlvs.return_value = bytes.fromhex(tlv_parser.encode_tlv(moved))
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    changes = await thread.async_get_unconfirmed_changes(hass)
    assert not changes.is_unconfirmed("f642646da209b1c0", store)


@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_a_channel_change_is_stored_once_the_router_runs_it(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_storage: dict[str, Any],
    get_active_dataset_tlvs: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The store follows a channel change once it is through."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"),
    ):
        msg = await _dataset_write(hass, websocket_client, "set_channel")
    assert msg["success"]

    moved = tlv_parser.parse_tlv(DATASET_CH16.hex())
    moved[MeshcopTLVType.CHANNEL] = tlv_parser.Channel.from_channel(12)
    moved[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    get_active_dataset_tlvs.return_value = bytes.fromhex(tlv_parser.encode_tlv(moved))
    freezer.tick(300)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    store = await thread.dataset_store.async_get_store(hass)
    stored = next(
        tlv_parser.parse_tlv(entry.tlv)
        for entry in store.datasets.values()
        if entry.extended_pan_id.lower() == "f642646da209b1c0"
    )
    assert cast(tlv_parser.Channel, stored[MeshcopTLVType.CHANNEL]).channel == 12
    on_disk = [
        cast(
            tlv_parser.Channel,
            tlv_parser.parse_tlv(saved["tlv"])[MeshcopTLVType.CHANNEL],
        ).channel
        for saved in hass_storage[thread.dataset_store.STORAGE_KEY]["data"]["datasets"]
    ]
    assert on_disk == [12]


async def test_a_refused_channel_change_records_nothing(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A channel change the router refused leaves no window behind."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.set_pending_dataset_tlvs",
            side_effect=python_otbr_api.PendingDatasetRejectedError("not attached"),
        ),
    ):
        msg = await _dataset_write(hass, websocket_client, "set_channel")

    assert not msg["success"]
    assert msg["error"]["code"] == "set_channel_failed"
    assert msg["error"]["message"].startswith("The change was rejected")
    windows = await async_get_propagation_windows(hass)
    assert windows.seconds_left("f642646da209b1c0") == 0


@pytest.mark.parametrize(
    ("enable_error", "code"),
    [
        (None, "dataset_changed"),
        (python_otbr_api.OTBRError("down"), "set_enabled_failed"),
    ],
)
async def test_set_network_refused_when_its_dataset_changes_meanwhile(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    enable_error: Exception | None,
    code: str,
) -> None:
    """A dataset replaced while the router is prepared is not written.

    The router is enabled again; one that cannot be is reported as such.
    """
    newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
    newer[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=100
    )

    async def disable_and_import(enabled: bool) -> None:
        if not enabled:
            await thread.async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))
        elif enable_error is not None:
            raise enable_error

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_enabled", side_effect=disable_and_import
        ) as set_enabled,
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active_dataset,
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == code
    set_active_dataset.assert_not_called()
    assert [call.args for call in set_enabled.call_args_list] == [(False,), (True,)]


async def test_set_network_leaves_the_router_off_when_its_dataset_changes_during_the_write(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """A dataset replaced while it is written is not joined with."""
    newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
    newer[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=100
    )

    async def write_and_import(dataset: bytes) -> None:
        await thread.async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=write_and_import,
        ),
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "dataset_changed_during_write"
    assert [call.args for call in set_enabled.call_args_list] == [(False,)]


@pytest.mark.parametrize(
    "failing_read", ["get_pending_dataset_tlvs", "get_active_dataset_tlvs"]
)
async def test_a_failed_read_before_a_dataset_write_is_reported(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    failing_read: str,
) -> None:
    """A router that cannot say whether its mesh is mid-change is left alone."""
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            f"python_otbr_api.OTBR.{failing_read}",
            side_effect=python_otbr_api.OTBRError,
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled_mock,
    ):
        msg = await _dataset_write(hass, websocket_client, "set_network")

    assert not msg["success"]
    assert msg["error"]["code"] == "get_dataset_failed"
    set_enabled_mock.assert_not_called()


@pytest.mark.parametrize(
    ("command", "first_call"),
    [
        ("create_network", "set_enabled"),
        ("set_network", "get_pending_dataset_tlvs"),
        ("set_channel", "registers_pending_dataset_with_leader"),
    ],
)
async def test_a_router_unloaded_while_its_write_waits_is_not_written(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    command: str,
    first_call: str,
) -> None:
    """A router unloaded while its write waits for the lock is left alone."""
    reached_router = asyncio.Event()

    async def extended_address() -> bytes:
        reached_router.set()
        return TEST_BORDER_AGENT_EXTENDED_ADDRESS

    (entry,) = hass.config_entries.async_entries(otbr.DOMAIN)
    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address", side_effect=extended_address
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.registers_pending_dataset_with_leader"),
    ):
        first = getattr(python_otbr_api.OTBR, first_call)
        async with async_get_dataset_lock(hass):
            task = hass.async_create_task(
                _dataset_write(hass, websocket_client, command)
            )
            await reached_router.wait()
            assert await hass.config_entries.async_unload(entry.entry_id)

        msg = await task

    assert not msg["success"]
    assert msg["error"]["code"] == "not_loaded"
    first.assert_not_awaited()


@pytest.mark.parametrize(
    ("command", "last_read", "answer", "key", "first_write"),
    [
        (
            "create_network",
            "homeassistant.components.otbr.websocket_api.get_allowed_channel",
            None,
            None,
            "set_enabled",
        ),
        (
            "set_network",
            "python_otbr_api.OTBR.get_pending_dataset_tlvs",
            None,
            None,
            "set_enabled",
        ),
        (
            "set_channel",
            "python_otbr_api.OTBR.get_active_dataset_tlvs",
            DATASET_CH16,
            # The check for pending datasets elsewhere finds it unlisted.
            "router_unlisted",
            "set_pending_dataset_tlvs",
        ),
    ],
)
async def test_a_router_unloaded_during_its_checks_is_not_written(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    command: str,
    last_read: str,
    answer: bytes | None,
    key: str | None,
    first_write: str,
) -> None:
    """A router unloaded while its write reads what it checks is left alone."""
    (entry,) = hass.config_entries.async_entries(otbr.DOMAIN)

    async def unload(*args: Any) -> bytes | None:
        assert await hass.config_entries.async_unload(entry.entry_id)
        return answer

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(last_read, side_effect=unload),
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs"),
    ):
        written = getattr(python_otbr_api.OTBR, first_write)
        msg = await _dataset_write(hass, websocket_client, command)

    assert not msg["success"]
    assert msg["error"]["code"] == (f"{command}_failed" if key else "not_loaded")
    assert msg["error"].get("translation_key") == key
    written.assert_not_called()


async def _async_stop_with_the_command_cancelled(
    hass: HomeAssistant, release: asyncio.Event
) -> None:
    """Stop Home Assistant, the held write going on once its command is cancelled.

    The shutdown jobs give up on it at once; the integrations' stop stage,
    which cancels the command first, waits for it to let go of the lock.
    """

    async def finish(_event: Event) -> None:
        release.set()
        async with async_get_dataset_lock(hass):
            pass
        await asyncio.sleep(0)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, finish)
    with patch("homeassistant.core.STOPPING_STAGE_SHUTDOWN_TIMEOUT", 0):
        await hass.async_stop(force=True)


@pytest.mark.parametrize(
    ("held", "pending", "logged"),
    [
        pytest.param("set_active_dataset_tlvs", None, True, id="failed"),
        pytest.param("get_pending_dataset_tlvs", DATASET_CH16, False, id="refused"),
    ],
)
async def test_a_write_ending_after_its_connection_closed(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    held: str,
    pending: bytes | None,
    logged: bool,
) -> None:
    """With the client gone, a failure is logged, a refusal not."""
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]
    reached = asyncio.Event()
    release = asyncio.Event()

    def holding(name: str, answer: bytes | None = None) -> Any:
        async def call(*args: Any) -> bytes | None:
            if name == held:
                reached.set()
                await release.wait()
            return answer

        return call

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_pending_dataset_tlvs",
            side_effect=holding("get_pending_dataset_tlvs", pending),
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=holding("set_active_dataset_tlvs"),
        ),
        patch(
            "python_otbr_api.OTBR.set_enabled",
            side_effect=[None, python_otbr_api.OTBRError("down")],
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        await reached.wait()
        (command,) = [
            task
            for task in asyncio.all_tasks()
            if task.get_name() == "websocket_api.async:websocket_set_network"
        ]
        await websocket_client.close()
        try:
            # The closed connection cancels the command's wait, not the write.
            async with asyncio.timeout(10):
                await asyncio.wait([command])
        finally:
            release.set()
        assert command.cancelled()
        # The write has let go of the lock, and its outcome is in.
        async with async_get_dataset_lock(hass):
            pass
        for _ in range(3):
            await asyncio.sleep(0)

    assert ("Thread dataset change failed" in caplog.text) is logged


@pytest.mark.parametrize(
    ("held", "logged"),
    [
        pytest.param("registers_pending_dataset_with_leader", False, id="refused"),
        pytest.param("get_active_dataset_tlvs", False, id="unparseable"),
        pytest.param("set_pending_dataset_tlvs", True, id="failed"),
    ],
)
async def test_a_channel_change_ending_after_its_command_is_cancelled(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    held: str,
    logged: bool,
) -> None:
    """With nobody to report it to, a failed channel change is logged, a refused one not."""
    reached = asyncio.Event()
    release = asyncio.Event()

    async def registers() -> bool:
        if held == "registers_pending_dataset_with_leader":
            reached.set()
            await release.wait()
            return False
        return True

    async def active_dataset() -> bytes:
        if held == "get_active_dataset_tlvs":
            reached.set()
            await release.wait()
            return b"\x0e\x08"
        return DATASET_CH16

    async def write(*args: Any) -> None:
        reached.set()
        await release.wait()
        raise python_otbr_api.PendingDatasetRejectedError("rejected by leader")

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.registers_pending_dataset_with_leader",
            side_effect=registers,
        ),
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", side_effect=active_dataset
        ),
        patch("python_otbr_api.OTBR.set_pending_dataset_tlvs", side_effect=write),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_channel",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "channel": 12,
            }
        )
        await reached.wait()
        await _async_stop_with_the_command_cancelled(hass, release)

    assert ("Thread dataset change failed" in caplog.text) is logged


@pytest.mark.parametrize(
    ("held", "pending", "enabled", "logged"),
    [
        pytest.param(
            "set_active_dataset_tlvs", None, [(False,), (True,)], True, id="failed"
        ),
        pytest.param("get_pending_dataset_tlvs", DATASET_CH16, [], False, id="refused"),
        pytest.param("get_pending_dataset_tlvs", None, [], False, id="stopping"),
    ],
)
async def test_a_write_ending_after_its_command_is_cancelled(
    hass: HomeAssistant,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    held: str,
    pending: bytes | None,
    enabled: list[tuple[bool]],
    logged: bool,
) -> None:
    """With nobody to report it to, a failure is logged, a refusal not.

    A write whose checks end once stopping began does not start.
    """
    await thread.async_add_dataset(hass, "test", DATASET_CH15.hex())
    dataset_store = await thread.dataset_store.async_get_store(hass)
    dataset_id = list(dataset_store.datasets)[1]
    reached = asyncio.Event()
    release = asyncio.Event()

    def holding(name: str, answer: bytes | None = None) -> Any:
        async def call(*args: Any) -> bytes | None:
            if name == held:
                reached.set()
                await release.wait()
            return answer

        return call

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
        patch(
            "python_otbr_api.OTBR.get_pending_dataset_tlvs",
            side_effect=holding("get_pending_dataset_tlvs", pending),
        ),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=holding("set_active_dataset_tlvs"),
        ),
        patch(
            "python_otbr_api.OTBR.set_enabled",
            side_effect=[None, python_otbr_api.OTBRError("down")],
        ) as set_enabled,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/set_network",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "dataset_id": dataset_id,
            }
        )
        await reached.wait()
        await _async_stop_with_the_command_cancelled(hass, release)

    assert [call.args for call in set_enabled.call_args_list] == enabled
    assert ("Thread dataset change failed" in caplog.text) is logged


@pytest.mark.parametrize(
    ("command", "first_call"),
    [
        ("create_network", "set_enabled"),
        ("set_network", "get_pending_dataset_tlvs"),
        ("set_channel", "registers_pending_dataset_with_leader"),
    ],
)
async def test_a_dataset_write_waits_for_the_dataset_lock(
    hass: HomeAssistant,
    otbr_config_entry_thread: None,
    websocket_client: MockHAClientWebSocket,
    command: str,
    first_call: str,
) -> None:
    """A dataset write does not touch the router while another write holds the lock."""
    reached_router = asyncio.Event()

    async def extended_address() -> bytes:
        reached_router.set()
        return TEST_BORDER_AGENT_EXTENDED_ADDRESS

    with (
        patch(
            "python_otbr_api.OTBR.get_extended_address", side_effect=extended_address
        ),
        patch("python_otbr_api.OTBR.get_pending_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_enabled", side_effect=python_otbr_api.OTBRError
        ),
        patch(
            "python_otbr_api.OTBR.registers_pending_dataset_with_leader",
            side_effect=python_otbr_api.OTBRError,
        ),
    ):
        first = getattr(python_otbr_api.OTBR, first_call)
        async with async_get_dataset_lock(hass):
            task = hass.async_create_task(
                _dataset_write(hass, websocket_client, command)
            )
            # The router is identified before the lock, and used only after it.
            await reached_router.wait()
            for _ in range(5):
                await asyncio.sleep(0)
            assert not task.done()
            first.assert_not_awaited()

        msg = await task

    assert not msg["success"]
    first.assert_awaited_once()
