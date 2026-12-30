"""Test OTBR Websocket API."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator
import python_otbr_api
from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType
from yarl import URL

from homeassistant.components import otbr, thread
from homeassistant.core import HomeAssistant
from homeassistant.helpers.redact import REDACTED
from homeassistant.util import dt as dt_util

from . import (
    BASE_URL,
    DATASET_CH15,
    DATASET_CH16,
    TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    TEST_BORDER_AGENT_ID,
    assert_new_network_dataset,
)


@pytest.fixture
async def websocket_client(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> MockHAClientWebSocket:
    """Create a websocket client."""
    return await hass_ws_client(hass)


@pytest.fixture(autouse=True)
def mock_supervisor_client(supervisor_client: AsyncMock) -> None:
    """Mock supervisor client."""


@pytest.mark.parametrize(
    ("ephemeral_key_probe_status", "ephemeral_key_supported"),
    [
        pytest.param(HTTPStatus.OK, True, id="supported"),
        pytest.param(HTTPStatus.NOT_FOUND, False, id="not_supported"),
    ],
)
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
    ephemeral_key_supported: bool,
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
            "ephemeral_key_supported": ephemeral_key_supported,
        }
        | dataset_info
    }


@pytest.mark.parametrize(
    ("ephemeral_key_probe_status", "ephemeral_key_supported", "probes_sent"),
    [
        pytest.param(HTTPStatus.OK, True, 1, id="supported"),
        pytest.param(HTTPStatus.NOT_FOUND, False, 1, id="not_supported"),
        # A transient failure must not hide the feature until the entry reloads
        pytest.param(HTTPStatus.INTERNAL_SERVER_ERROR, False, 2, id="probe_error"),
    ],
)
async def test_get_info_probes_ephemeral_key_support(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
    ephemeral_key_supported: bool,
    probes_sent: int,
) -> None:
    """Test otbr/info probes for ephemeral key support while it is unknown."""
    entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    assert entry is not None
    entry.runtime_data.ephemeral_key_supported = None
    probes = len([call for call in aioclient_mock.mock_calls if call[0] == "GET"])

    with (
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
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
        await websocket_client.send_json_auto_id({"type": "otbr/info"})
        msg2 = await websocket_client.receive_json()

    result = msg["result"][TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex()]
    assert result["ephemeral_key_supported"] is ephemeral_key_supported
    assert msg2["result"] == msg["result"]
    # Probed until the router gave a definite answer, which is then remembered
    assert len([call for call in aioclient_mock.mock_calls if call[0] == "GET"]) == (
        probes + probes_sent
    )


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


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            python_otbr_api.OTBRError,
            "Failed to call OTBR API",
            id="api_error",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetConflictError,
            "Another change to the Thread network is still in progress. "
            "Wait for it to complete, then try again",
            id="pending_dataset_in_place",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetRejectedError("rejected by leader"),
            "The change was rejected. The OTBR is not attached to a Thread network, "
            "is still busy with an earlier change, or the Thread network's leader "
            "refused it",
            id="pending_dataset_rejected",
        ),
        pytest.param(
            python_otbr_api.PendingDatasetOutcomeUnknownError,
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
    assert msg["error"] == {"code": "set_channel_failed", "message": message}


@pytest.mark.parametrize(
    ("active_dataset", "message"),
    [
        pytest.param(
            None, "The border router is not part of a Thread network", id="no_dataset"
        ),
        pytest.param(
            b"\x0e\x08",
            "The border router returned a dataset that could not be used",
            id="invalid_dataset",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_thread")
async def test_set_channel_no_usable_dataset(
    websocket_client: MockHAClientWebSocket,
    get_active_dataset_tlvs: AsyncMock,
    active_dataset: bytes | None,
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
    assert msg["error"] == {"code": "set_channel_failed", "message": message}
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
    assert msg["error"] == {
        "code": "set_channel_failed",
        "message": (
            "The OTBR is too old to change the Thread network reliably. "
            "Update the OTBR, then restart Home Assistant and try again"
        ),
    }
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


EPHEMERAL_KEY_COMMANDS = [
    pytest.param("otbr/create_ephemeral_key", id="create"),
    pytest.param("otbr/delete_ephemeral_key", id="delete"),
]


@pytest.mark.usefixtures("otbr_config_entry_multipan", "freezer")
async def test_create_ephemeral_key(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test create ephemeral key activates the key on the border router."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.post(
        f"{BASE_URL}/node/ba-epskc/key", json={"tap": "700855744", "port": 49154}
    )

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert msg["result"] == {
        "ephemeral_key": "700855744",
        "lifetime": 300,
        "port": 49154,
    }
    # The feature is enabled first; the border agent API takes the lifetime in ms
    assert aioclient_mock.mock_calls[-2][2] == "enable"
    assert aioclient_mock.mock_calls[-1][2] == {"lifetime": 300000}


@pytest.mark.parametrize(
    ("state_status", "key_status"),
    [
        pytest.param(HTTPStatus.NOT_FOUND, HTTPStatus.OK, id="state_not_found"),
        pytest.param(HTTPStatus.OK, HTTPStatus.NOT_FOUND, id="key_not_found"),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_create_ephemeral_key_not_supported(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    state_status: HTTPStatus,
    key_status: HTTPStatus,
) -> None:
    """Test a router without ephemeral key support is reported as unsupported."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state", status=state_status)
    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", status=key_status, json={})

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "ephemeral_key_not_supported"


@pytest.mark.parametrize(
    ("key_state", "error_code", "keys_requested"),
    [
        pytest.param("started", "ephemeral_key_in_use", 1, id="not_used"),
        pytest.param("accepted", "ephemeral_key_in_use", 1, id="being_used"),
        pytest.param("stopped", None, 2, id="used_or_expired"),
        pytest.param("disabled", None, 2, id="router_restarted"),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_create_ephemeral_key_twice(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    key_state: str,
    error_code: str | None,
    keys_requested: int,
) -> None:
    """Test a key handed out by this instance is not replaced while it is active."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.get(
        f"{BASE_URL}/node/ba-epskc/key", json={"state": key_state, "port": 49154}
    )
    aioclient_mock.post(
        f"{BASE_URL}/node/ba-epskc/key", json={"tap": "700855744", "port": 49154}
    )

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        assert (await websocket_client.receive_json())["success"]
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert msg.get("error", {}).get("code") == error_code
    posts = [call for call in aioclient_mock.mock_calls if call[0] == "POST"]
    assert len(posts) == keys_requested


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_create_ephemeral_key_concurrently(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test only one of two concurrent requests gets a key."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.get(
        f"{BASE_URL}/node/ba-epskc/key", json={"state": "started", "port": 49154}
    )
    release = asyncio.Event()
    requests: asyncio.Queue[None] = asyncio.Queue()

    async def activate(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        await release.wait()
        return AiohttpClientMockResponse(
            "POST",
            URL(f"{BASE_URL}/node/ba-epskc/key"),
            json={"tap": "700855744", "port": 49154},
        )

    async def get_extended_address() -> bytes:
        # Called by each request right before the ephemeral key lock
        await requests.put(None)
        return TEST_BORDER_AGENT_EXTENDED_ADDRESS

    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", side_effect=activate)
    create_msg = {
        "type": "otbr/create_ephemeral_key",
        "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    }

    with patch(
        "python_otbr_api.OTBR.get_extended_address", side_effect=get_extended_address
    ):
        await websocket_client.send_json_auto_id(create_msg)
        await requests.get()
        await websocket_client.send_json_auto_id(create_msg)
        await requests.get()
        # Both requests are in flight: the first waits on the router, the
        # second must be waiting for the first to finish
        release.set()
        msgs = [
            await websocket_client.receive_json(),
            await websocket_client.receive_json(),
        ]

    assert sorted(msg.get("error", {}).get("code", "success") for msg in msgs) == [
        "ephemeral_key_in_use",
        "success",
    ]
    # The router was only asked for one key
    assert len([call for call in aioclient_mock.mock_calls if call[0] == "POST"]) == 1


async def test_unload_revokes_ephemeral_key_being_created(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test unloading waits for a key being created and then revokes it."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")
    activating = asyncio.Event()
    release = asyncio.Event()

    async def activate(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        activating.set()
        await release.wait()
        return AiohttpClientMockResponse(
            "POST",
            URL(f"{BASE_URL}/node/ba-epskc/key"),
            json={"tap": "700855744", "port": 49154},
        )

    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", side_effect=activate)
    entry = hass.config_entries.async_get_entry(otbr_config_entry_multipan)
    assert entry is not None
    otbrdata = entry.runtime_data

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        await activating.wait()
        unload = hass.async_create_task(
            hass.config_entries.async_unload(otbr_config_entry_multipan)
        )
        await asyncio.sleep(0)
        # Unloading started while the router was still activating the key, so
        # it has to wait for the key to know what to revoke
        assert otbrdata.unloading
        assert not unload.done()
        release.set()
        msg = await websocket_client.receive_json()
        assert await unload

    assert msg["success"]
    assert [call[0] for call in aioclient_mock.mock_calls[-2:]] == ["POST", "DELETE"]
    assert otbrdata.active_ephemeral_key is None


@pytest.mark.parametrize(
    ("command", "error_code"),
    [
        # A key created now could no longer be revoked by anything
        pytest.param(
            "otbr/create_ephemeral_key", "create_ephemeral_key_failed", id="create"
        ),
        # The active key may have been created through the reloaded entry
        pytest.param(
            "otbr/delete_ephemeral_key", "delete_ephemeral_key_failed", id="delete"
        ),
    ],
)
async def test_ephemeral_key_command_rejected_once_unloading(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_config_entry_multipan: str,
    websocket_client: MockHAClientWebSocket,
    command: str,
    error_code: str,
) -> None:
    """Test a request from before unloading started does not reach the router."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.post(
        f"{BASE_URL}/node/ba-epskc/key", json={"tap": "700855744", "port": 49154}
    )
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")
    looking_up = asyncio.Event()
    release = asyncio.Event()

    async def get_extended_address() -> bytes:
        # The request found the loaded entry before it gets here
        looking_up.set()
        await release.wait()
        return TEST_BORDER_AGENT_EXTENDED_ADDRESS

    calls_before = len(aioclient_mock.mock_calls)

    with patch(
        "python_otbr_api.OTBR.get_extended_address", side_effect=get_extended_address
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": command,
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        await looking_up.wait()
        assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
        release.set()
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"] == {
        "code": error_code,
        "message": (
            "The request was not sent because the integration is unloading. "
            "Try again in a moment"
        ),
    }
    assert aioclient_mock.mock_calls[calls_before:] == []


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_create_ephemeral_key_in_use(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test a key that is already active on the router is not replaced."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", status=HTTPStatus.CONFLICT)
    calls_before = len(aioclient_mock.mock_calls)

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "ephemeral_key_in_use"
    # Another controller may be showing the active key, so it is left alone
    assert [call[0] for call in aioclient_mock.mock_calls[calls_before:]] == [
        "PUT",
        "POST",
    ]


@pytest.mark.parametrize(
    ("state_status", "key_responses", "delete_status", "revoked"),
    [
        pytest.param(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            [],
            HTTPStatus.OK,
            False,
            id="enable_fails",
        ),
        pytest.param(
            HTTPStatus.OK,
            [(HTTPStatus.INTERNAL_SERVER_ERROR, None)],
            HTTPStatus.OK,
            True,
            id="activate_fails",
        ),
        pytest.param(
            HTTPStatus.OK,
            [(HTTPStatus.OK, {"tap": "700855744"})],
            HTTPStatus.OK,
            True,
            id="missing_port",
        ),
        pytest.param(
            HTTPStatus.OK,
            [(HTTPStatus.OK, {"tap": "700855744"})],
            HTTPStatus.INTERNAL_SERVER_ERROR,
            True,
            id="revoke_fails",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_create_ephemeral_key_fails(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    state_status: HTTPStatus,
    key_responses: list[tuple[HTTPStatus, Any]],
    delete_status: HTTPStatus,
    revoked: bool,
) -> None:
    """Test create ephemeral key when the border router returns an error."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state", status=state_status)
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key", status=delete_status)
    responses = [
        AiohttpClientMockResponse(
            "POST", URL(f"{BASE_URL}/node/ba-epskc/key"), status=status, json=json
        )
        for status, json in key_responses
    ]

    async def activate(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return responses.pop(0)

    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", side_effect=activate)

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "create_ephemeral_key_failed"
    # Every scripted activation response was consumed and no extra one requested
    assert not responses
    # A key the router may have activated is revoked, as its passcode was lost
    assert any(call[0] == "DELETE" for call in aioclient_mock.mock_calls) is revoked


@pytest.mark.parametrize(
    ("state_error", "key_error", "requests_sent"),
    [
        pytest.param(aiohttp.ClientError, None, ["PUT"], id="enable_client_error"),
        pytest.param(TimeoutError, None, ["PUT"], id="enable_timeout"),
        # The router may have activated a key before the connection was lost
        pytest.param(
            None,
            aiohttp.ClientError,
            ["PUT", "POST", "DELETE"],
            id="activate_client_error",
        ),
        pytest.param(
            None, TimeoutError, ["PUT", "POST", "DELETE"], id="activate_timeout"
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_create_ephemeral_key_connection_error(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    state_error: type[Exception] | None,
    key_error: type[Exception] | None,
    requests_sent: list[str],
) -> None:
    """Test create ephemeral key when the border router cannot be reached."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state", exc=state_error)
    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", exc=key_error)
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key", exc=key_error)
    calls_before = len(aioclient_mock.mock_calls)

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "create_ephemeral_key_failed"
    assert [call[0] for call in aioclient_mock.mock_calls[calls_before:]] == (
        requests_sent
    )


@pytest.mark.parametrize("command", EPHEMERAL_KEY_COMMANDS)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_ephemeral_key_not_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    command: str,
) -> None:
    """Test ephemeral key commands require an admin user."""
    hass_admin_user.groups = []
    websocket_client = await hass_ws_client(hass)
    await websocket_client.send_json_auto_id(
        {
            "type": command,
            "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        }
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("command", EPHEMERAL_KEY_COMMANDS)
async def test_ephemeral_key_no_entry(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    otbr_config_entry_multipan: str,
    command: str,
) -> None:
    """Test ephemeral key commands without a loaded config entry."""
    assert await hass.config_entries.async_unload(otbr_config_entry_multipan)
    websocket_client = await hass_ws_client(hass)
    await websocket_client.send_json_auto_id(
        {
            "type": command,
            "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        }
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "not_loaded"


@pytest.mark.parametrize("command", EPHEMERAL_KEY_COMMANDS)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_ephemeral_key_unknown_router(
    websocket_client: MockHAClientWebSocket,
    command: str,
) -> None:
    """Test ephemeral key commands for an unknown router."""
    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": command,
                "extended_address": "blah",
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "unknown_router"


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_ephemeral_key(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test delete ephemeral key deactivates the key on the border router."""
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert msg["result"] is None
    assert aioclient_mock.mock_calls[-1][0] == "DELETE"


@pytest.mark.parametrize(
    ("ephemeral_key", "elapsed", "deleted"),
    [
        pytest.param("700855744", timedelta(minutes=1), True, id="active_key"),
        pytest.param("123456789", timedelta(minutes=1), False, id="replaced_key"),
        pytest.param("700855744", timedelta(minutes=6), False, id="expired_key"),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_ephemeral_key_by_key(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    ephemeral_key: str,
    elapsed: timedelta,
    deleted: bool,
) -> None:
    """Test deleting a specific key only deactivates it if it is still active."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.post(
        f"{BASE_URL}/node/ba-epskc/key", json={"tap": "700855744", "port": 49154}
    )
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        assert (await websocket_client.receive_json())["success"]
        freezer.tick(elapsed)
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "ephemeral_key": ephemeral_key,
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert any(call[0] == "DELETE" for call in aioclient_mock.mock_calls) is deleted
    assert (f"Ephemeral key for {BASE_URL} deleted by" in caplog.text) is deleted


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_used_ephemeral_key_after_conflict(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test deleting a used key leaves a key of another controller alone."""
    responses = [
        AiohttpClientMockResponse(
            "POST",
            URL(f"{BASE_URL}/node/ba-epskc/key"),
            json={"tap": "700855744", "port": 49154},
        ),
        # Another controller activated a key first
        AiohttpClientMockResponse(
            "POST", URL(f"{BASE_URL}/node/ba-epskc/key"), status=HTTPStatus.CONFLICT
        ),
    ]

    async def activate(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return responses.pop(0)

    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.get(
        f"{BASE_URL}/node/ba-epskc/key", json={"state": "stopped", "port": 0}
    )
    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", side_effect=activate)
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")
    create_msg = {
        "type": "otbr/create_ephemeral_key",
        "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
    }

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(create_msg)
        assert (await websocket_client.receive_json())["success"]
        await websocket_client.send_json_auto_id(create_msg)
        msg = await websocket_client.receive_json()
        assert msg["error"]["code"] == "ephemeral_key_in_use"
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "ephemeral_key": "700855744",
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert not any(call[0] == "DELETE" for call in aioclient_mock.mock_calls)


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_ephemeral_key_lifetime_counts_from_request(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a key is considered expired once the router has dropped it."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")

    async def activate(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        # The router starts the lifetime before its response arrives
        freezer.tick(timedelta(seconds=10))
        return AiohttpClientMockResponse(
            "POST",
            URL(f"{BASE_URL}/node/ba-epskc/key"),
            json={"tap": "700855744", "port": 49154},
        )

    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", side_effect=activate)

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        created = await websocket_client.receive_json()
        # Past the lifetime counted from the request, not from the response
        freezer.tick(timedelta(minutes=5) - timedelta(seconds=5))
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "ephemeral_key": "700855744",
            }
        )
        msg = await websocket_client.receive_json()

    # The dialog counts down from what is left of the key's lifetime
    assert created["result"]["lifetime"] == 290
    assert msg["success"]
    # Another controller may own the router's active key by now
    assert not any(call[0] == "DELETE" for call in aioclient_mock.mock_calls)


@pytest.mark.usefixtures("otbr_config_entry_multipan", "freezer")
async def test_ephemeral_key_lifetime_ignores_wall_clock(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test a wall clock correction does not make an active key look expired."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key")

    async def activate(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        utcnow.return_value += timedelta(hours=1)
        return AiohttpClientMockResponse(
            "POST",
            URL(f"{BASE_URL}/node/ba-epskc/key"),
            json={"tap": "700855744", "port": 49154},
        )

    aioclient_mock.post(f"{BASE_URL}/node/ba-epskc/key", side_effect=activate)

    with (
        # The freezer would move the monotonic clock along with the wall clock
        patch("homeassistant.util.dt.utcnow", return_value=dt_util.utcnow()) as utcnow,
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        created = await websocket_client.receive_json()
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "ephemeral_key": "700855744",
            }
        )
        msg = await websocket_client.receive_json()

    assert created["result"]["lifetime"] == 300
    assert msg["success"]
    assert aioclient_mock.mock_calls[-1][0] == "DELETE"


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_ephemeral_key_retry_after_failure(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test a key is still known after a failed delete, so a retry deletes it."""
    aioclient_mock.put(f"{BASE_URL}/node/ba-epskc/state")
    aioclient_mock.post(
        f"{BASE_URL}/node/ba-epskc/key", json={"tap": "700855744", "port": 49154}
    )
    responses = [
        AiohttpClientMockResponse(
            "DELETE",
            URL(f"{BASE_URL}/node/ba-epskc/key"),
            status=HTTPStatus.INTERNAL_SERVER_ERROR,
        ),
        AiohttpClientMockResponse("DELETE", URL(f"{BASE_URL}/node/ba-epskc/key")),
    ]

    async def delete(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return responses.pop(0)

    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key", side_effect=delete)
    delete_msg = {
        "type": "otbr/delete_ephemeral_key",
        "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
        "ephemeral_key": "700855744",
    }

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/create_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        assert (await websocket_client.receive_json())["success"]
        await websocket_client.send_json_auto_id(delete_msg)
        failed = await websocket_client.receive_json()
        await websocket_client.send_json_auto_id(delete_msg)
        retried = await websocket_client.receive_json()

    assert not failed["success"]
    assert failed["error"]["code"] == "delete_ephemeral_key_failed"
    assert retried["success"]
    # Both attempts reached the router
    assert not responses


@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_ephemeral_key_redacted_in_debug_log(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the passcode in a delete request does not reach the debug log."""
    with (
        caplog.at_level(logging.DEBUG, "homeassistant.components.websocket_api"),
        patch(
            "python_otbr_api.OTBR.get_extended_address",
            return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
        ),
    ):
        # A connection only logs messages if debug logging was on when it opened
        websocket_client = await hass_ws_client(hass)
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
                "ephemeral_key": "700855744",
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert f"'ephemeral_key': '{REDACTED}'" in caplog.text
    assert "700855744" not in caplog.text


@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError])
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_ephemeral_key_connection_error(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    error: type[Exception],
) -> None:
    """Test delete ephemeral key when the border router cannot be reached."""
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key", exc=error)

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == "delete_ephemeral_key_failed"


@pytest.mark.parametrize(
    ("delete_status", "error_code"),
    [
        pytest.param(
            HTTPStatus.NOT_FOUND, "ephemeral_key_not_supported", id="not_found"
        ),
        pytest.param(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            "delete_ephemeral_key_failed",
            id="error",
        ),
    ],
)
@pytest.mark.usefixtures("otbr_config_entry_multipan")
async def test_delete_ephemeral_key_fails(
    aioclient_mock: AiohttpClientMocker,
    websocket_client: MockHAClientWebSocket,
    delete_status: HTTPStatus,
    error_code: str,
) -> None:
    """Test delete ephemeral key when the border router returns an error."""
    aioclient_mock.delete(f"{BASE_URL}/node/ba-epskc/key", status=delete_status)

    with patch(
        "python_otbr_api.OTBR.get_extended_address",
        return_value=TEST_BORDER_AGENT_EXTENDED_ADDRESS,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "otbr/delete_ephemeral_key",
                "extended_address": TEST_BORDER_AGENT_EXTENDED_ADDRESS.hex(),
            }
        )
        msg = await websocket_client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == error_code
