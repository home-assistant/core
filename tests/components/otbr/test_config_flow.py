"""Test the OpenThread Border Router config flow."""

import asyncio
from collections.abc import Callable
import dataclasses
from http import HTTPStatus
import re
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockModule, mock_integration
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import python_otbr_api
from python_otbr_api import KeyFormat, tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components import otbr
from homeassistant.components.homeassistant_hardware import (
    DOMAIN as HOMEASSISTANT_HARDWARE_DOMAIN,
)
from homeassistant.components.homeassistant_hardware.helpers import (
    async_register_firmware_info_callback,
)
from homeassistant.components.homeassistant_hardware.util import (
    ApplicationType,
    FirmwareInfo,
    OwningAddon,
)
from homeassistant.components.thread import (
    PropagationWindows,
    async_add_dataset,
    async_get_dataset_lock,
    async_get_preferred_dataset,
    async_get_store,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import DATASET_CH15, DATASET_CH16, TEST_BORDER_AGENT_ID, TEST_BORDER_AGENT_ID_2

from tests.components.thread import (
    PROPAGATION_WINDOWS_STORAGE_KEY,
    PROPAGATION_WINDOWS_STORAGE_VERSION,
    UNCONFIRMED_CHANGES_STORAGE_KEY,
    UNCONFIRMED_CHANGES_STORAGE_VERSION,
)

HASSIO_DATA = HassioServiceInfo(
    config={"host": "core-silabs-multiprotocol", "port": 8081},
    name="Silicon Labs Multiprotocol",
    slug="otbr",
    uuid="12345",
)
HASSIO_DATA_2 = HassioServiceInfo(
    config={"host": "core-silabs-multiprotocol_2", "port": 8082},
    name="Silicon Labs Multiprotocol",
    slug="other_addon",
    uuid="23456",
)

HASSIO_DATA_OTBR = HassioServiceInfo(
    config={
        "host": "core-openthread-border-router",
        "port": 8081,
        "device": "/dev/ttyUSB1",
        "firmware": (
            "SL-OPENTHREAD/2.4.4.0_GitHub-7074a43e4; EFR32; Oct 21 2024 14:40:57\r"
        ),
        "addon": "OpenThread Border Router",
    },
    name="OpenThread Border Router",
    slug="core_openthread_border_router",
    uuid="c58ba80fc88548008776bf8da903ef21",
)


def _expected_dataset_body(pan_id: int, key_format: KeyFormat) -> dict[str, Any]:
    """Return the expected JSON body for a default-channel dataset PUT.

    python_otbr_api emits camelCase by default and rewrites to PascalCase only
    when the /api/actions probe returns 404.
    """
    if key_format is KeyFormat.PASCAL_CASE:
        return {
            "Channel": 15,
            "NetworkName": f"ha-thread-{pan_id:04x}",
            "PanId": pan_id,
        }
    return {
        "channel": 15,
        "networkName": f"ha-thread-{pan_id:04x}",
        "panId": pan_id,
    }


@pytest.fixture(name="otbr_addon_info")
def otbr_addon_info_fixture(addon_info: AsyncMock, addon_installed) -> AsyncMock:
    """Mock Supervisor otbr add-on info."""
    addon_info.return_value.available = True
    addon_info.return_value.hostname = ""
    addon_info.return_value.options = {}
    addon_info.return_value.state = "unknown"
    addon_info.return_value.update_available = False
    addon_info.return_value.version = None
    return addon_info


@pytest.mark.parametrize(
    "url",
    [
        "http://custom_url:1234",
        "http://custom_url:1234/",
        "http://custom_url:1234//",
    ],
)
@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_border_agent_id",
)
async def test_user_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, url: str
) -> None:
    """Test the user flow."""
    await _finish_user_flow(hass, url)


async def test_the_flow_waits_for_the_dataset_lock(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    get_border_agent_id: AsyncMock,
) -> None:
    """A router being set up is not read while another write holds the lock."""
    reached_router = asyncio.Event()

    async def border_agent_id() -> bytes:
        reached_router.set()
        return TEST_BORDER_AGENT_ID

    get_border_agent_id.side_effect = border_agent_id
    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )

    with patch("homeassistant.components.otbr.async_setup_entry", return_value=True):
        async with async_get_dataset_lock(hass):
            task = hass.async_create_task(
                hass.config_entries.flow.async_configure(
                    result["flow_id"], {"url": "http://custom_url:1234"}
                )
            )
            # The router is identified before the lock, and read only after it.
            await reached_router.wait()
            for _ in range(5):
                await asyncio.sleep(0)
            assert not task.done()
            get_active_dataset_tlvs.assert_not_awaited()

        result = await task

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    get_active_dataset_tlvs.assert_awaited_once()


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
)
async def test_user_flow_additional_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test more than a single entry is allowed."""
    url1 = "http://custom_url:1234"
    url2 = "http://custom_url_2:1234"
    aioclient_mock.get(f"{url1}/node/ba-id", json=TEST_BORDER_AGENT_ID.hex())
    aioclient_mock.get(f"{url2}/node/ba-id", json=TEST_BORDER_AGENT_ID_2.hex())

    mock_integration(hass, MockModule("hassio"))

    # Setup a config entry
    config_entry = MockConfigEntry(
        data={"url": url2},
        domain=otbr.DOMAIN,
        options={},
        title="OpenThread Border Router",
        unique_id=TEST_BORDER_AGENT_ID_2.hex(),
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)

    # Do a user flow
    await _finish_user_flow(hass)


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
)
async def test_user_flow_additional_entry_fail_get_address(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test more than a single entry is allowed.

    This tets the behavior when we can't read the extended address from the existing
    config entry.
    """
    url1 = "http://custom_url:1234"
    url2 = "http://custom_url_2:1234"
    aioclient_mock.get(f"{url2}/node/ba-id", json=TEST_BORDER_AGENT_ID_2.hex())

    mock_integration(hass, MockModule("hassio"))

    # Setup a config entry
    config_entry = MockConfigEntry(
        data={"url": url2},
        domain=otbr.DOMAIN,
        options={},
        title="OpenThread Border Router",
        unique_id=TEST_BORDER_AGENT_ID_2.hex(),
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)

    # Do a user flow
    aioclient_mock.clear_requests()
    aioclient_mock.get(re.compile(r".*/api/actions$"), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(f"{url1}/node/ba-id", json=TEST_BORDER_AGENT_ID.hex())
    aioclient_mock.get(f"{url2}/node/ba-id", status=HTTPStatus.NOT_FOUND)
    await _finish_user_flow(hass)
    assert f"Could not read border agent id from {url2}" in caplog.text


async def _finish_user_flow(
    hass: HomeAssistant, url: str = "http://custom_url:1234"
) -> None:
    """Finish a user flow."""
    stripped_url = "http://custom_url:1234"
    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )

    expected_data = {"url": stripped_url}

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.otbr.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": url,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OpenThread Border Router"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = result["result"]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "OpenThread Border Router"
    assert config_entry.unique_id == TEST_BORDER_AGENT_ID.hex()


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
)
async def test_user_flow_additional_entry_same_address(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    get_border_agent_id: AsyncMock,
) -> None:
    """Test more than a single entry is allowed."""
    mock_integration(hass, MockModule("hassio"))

    # Setup a config entry
    config_entry = MockConfigEntry(
        data={"url": "http://custom_url:1234"},
        domain=otbr.DOMAIN,
        options={},
        title="OpenThread Border Router",
        unique_id=TEST_BORDER_AGENT_ID.hex(),
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)

    # Start user flow
    url = "http://custom_url:1234"
    aioclient_mock.get(f"{url}/node/dataset/active", text="aa")
    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": url,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}

    get_border_agent_id.side_effect = [TEST_BORDER_AGENT_ID_2, TEST_BORDER_AGENT_ID]
    with patch(
        "homeassistant.components.otbr.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "http://custom_url_2:1234",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID_2.hex()


@pytest.mark.parametrize("key_format", [KeyFormat.PASCAL_CASE, KeyFormat.CAMEL_CASE])
@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_router_not_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    key_format: KeyFormat,
) -> None:
    """Test the user flow when the border router has no dataset.

    This tests the behavior when the thread integration has no preferred dataset.
    """
    url = "http://custom_url:1234"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=None,
        ),
        patch(
            "homeassistant.components.otbr.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": url,
            },
        )

    # Check we create a dataset and enable the router
    assert aioclient_mock.mock_calls[-2][0] == "PUT"
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    body = aioclient_mock.mock_calls[-2][2]
    pan_id = body["PanId" if key_format is KeyFormat.PASCAL_CASE else "panId"]
    assert body == _expected_dataset_body(pan_id, key_format)

    assert aioclient_mock.mock_calls[-1][0] == "PUT"
    assert aioclient_mock.mock_calls[-1][1].path == "/node/state"
    assert aioclient_mock.mock_calls[-1][2] == "enable"

    expected_data = {
        "url": "http://custom_url:1234",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OpenThread Border Router"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "OpenThread Border Router"
    assert config_entry.unique_id == TEST_BORDER_AGENT_ID.hex()


@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_gives_a_dataset_replaced_during_the_write_anew(
    hass: HomeAssistant,
) -> None:
    """The router is not switched on with a preferred dataset replaced as it is written."""
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
    newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=100
    )
    replacement = tlv_parser.encode_tlv(newer)
    imported = False

    async def write_and_import(dataset: bytes) -> None:
        nonlocal imported
        if not imported:
            imported = True
            await async_add_dataset(hass, "test", replacement)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=None),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=write_and_import,
        ) as set_active,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
        patch("homeassistant.components.otbr.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    assert [call.args[0].hex() for call in set_active.call_args_list] == [
        DATASET_CH15.hex(),
        replacement.lower(),
    ]
    set_enabled.assert_awaited_once_with(True)


@pytest.mark.usefixtures("get_border_agent_id")
@pytest.mark.parametrize(
    "retry_url",
    ["http://custom_url:1234", "http://custom_url:5678"],
    ids=["same-url", "moved"],
)
async def test_user_flow_retried_after_every_write_was_replaced_finishes_the_router(
    hass: HomeAssistant, retry_url: str
) -> None:
    """The router the flow wrote but did not switch on is set up on the retry.

    Also when it is found at another address then.
    """
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    written: bytes | None = None
    importing = True
    seconds = 100

    async def write_and_import(dataset: bytes) -> None:
        nonlocal written, seconds
        written = dataset
        if importing:
            newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
            newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = (
                tlv_parser.Timestamp.from_values(
                    tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=seconds
                )
            )
            seconds += 1
            await async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))

    async def active() -> bytes | None:
        return written

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", side_effect=active),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs",
            side_effect=write_and_import,
        ),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
        patch("homeassistant.components.otbr.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "dataset_unconfirmed"}
        set_enabled.assert_not_awaited()

        importing = False
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": retry_url}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    assert written is not None
    assert written.hex() == (await async_get_preferred_dataset(hass) or "").lower()
    set_enabled.assert_awaited_once_with(True)


def _as_written(dataset: bytes) -> bytes:
    return dataset


def _with_wakeup_channel(dataset: bytes) -> bytes:
    tlvs = tlv_parser.parse_tlv(dataset.hex())
    tlvs[MeshcopTLVType.WAKEUP_CHANNEL] = tlv_parser.MeshcopTLVItem(
        MeshcopTLVType.WAKEUP_CHANNEL, bytes.fromhex("00000f")
    )
    return bytes.fromhex(tlv_parser.encode_tlv(tlvs))


def _with_the_beacons_bit_flipped(dataset: bytes) -> bytes:
    tlvs = tlv_parser.parse_tlv(dataset.hex())
    policy = tlvs[MeshcopTLVType.SECURITYPOLICY]
    flags = bytearray(policy.data)
    flags[2] ^= 0x08
    tlvs[MeshcopTLVType.SECURITYPOLICY] = tlv_parser.MeshcopTLVItem(
        policy.tag, bytes(flags)
    )
    return bytes.fromhex(tlv_parser.encode_tlv(tlvs))


@pytest.mark.usefixtures("get_border_agent_id")
@pytest.mark.parametrize("lands", [False, True], ids=["unsent", "landed"])
@pytest.mark.parametrize(
    "reported",
    [_as_written, _with_wakeup_channel, _with_the_beacons_bit_flipped],
    ids=["as-written", "wakeup-channel", "beacons-bit"],
)
async def test_user_flow_retried_after_a_replaced_and_a_failed_write_finishes_the_router(
    hass: HomeAssistant, lands: bool, reported: Callable[[bytes], bytes]
) -> None:
    """A router left on any dataset the flow sent it is set up on the retry.

    Also when it reports the dataset back as routers may, with a wake-up
    channel or without the legacy Beacons bit.
    """
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    active: bytes | None = None
    writes = 0

    async def write(dataset: bytes) -> None:
        nonlocal active, writes
        writes += 1
        if writes == 2:
            # The request fails, before or after the router took the dataset.
            if lands:
                active = reported(dataset)
            raise python_otbr_api.OTBRError("lost")
        active = reported(dataset)
        if writes == 1:
            newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
            newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = (
                tlv_parser.Timestamp.from_values(
                    tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=100
                )
            )
            await async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))

    async def read_active() -> bytes | None:
        return active

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", side_effect=read_active),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs", side_effect=write),
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
        patch("homeassistant.components.otbr.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )
        assert result["type"] is FlowResultType.FORM
        assert writes == 2

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    assert writes == 3
    assert active is not None
    assert active == reported(
        bytes.fromhex(await async_get_preferred_dataset(hass) or "")
    )
    set_enabled.assert_awaited_once_with(True)


@pytest.mark.usefixtures("get_border_agent_id")
@pytest.mark.parametrize(
    "all_replaced", [False, True], ids=["write-failed", "all-replaced"]
)
async def test_user_flow_retried_leaves_a_router_configured_anew_meanwhile(
    hass: HomeAssistant, all_replaced: bool
) -> None:
    """A retry does not overwrite a network the router got after the flow's writes."""
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    active: bytes | None = None
    seconds = 100

    async def write(dataset: bytes) -> None:
        nonlocal active, seconds
        if not all_replaced:
            raise python_otbr_api.OTBRError("lost")
        active = dataset
        newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
        newer[tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP] = (
            tlv_parser.Timestamp.from_values(
                tlv_parser.MeshcopTLVType.ACTIVETIMESTAMP, seconds=seconds
            )
        )
        seconds += 1
        await async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))

    async def read_active() -> bytes | None:
        return active

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", side_effect=read_active),
        patch(
            "python_otbr_api.OTBR.set_active_dataset_tlvs", side_effect=write
        ) as set_active,
        patch("python_otbr_api.OTBR.set_enabled") as set_enabled,
        patch("homeassistant.components.otbr.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )
        assert result["type"] is FlowResultType.FORM
        writes = set_active.call_count

        # Configured elsewhere before the retry.
        active = DATASET_CH16
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    assert set_active.call_count == writes
    set_enabled.assert_not_awaited()


@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_refused_before_writing_leaves_a_router_set_up_meanwhile(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A retry after a refusal does not overwrite a network the router got meanwhile."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID
        "data": {"f642646da209b1d0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    own: bytes | None = None

    async def active() -> bytes | None:
        return own

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with (
        patch("python_otbr_api.OTBR.get_active_dataset_tlvs", side_effect=active),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active,
        patch("python_otbr_api.OTBR.set_enabled"),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )
        assert result["errors"] == {"base": "dataset_propagating"}

        own = DATASET_CH16
        freezer.tick(300)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://custom_url:1234"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    set_active.assert_not_called()


@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_waits_until_the_preferred_network_propagated(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A new router gets the preferred dataset once its window has closed."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID
        "data": {"f642646da209b1d0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    url = "http://custom_url:1234"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with patch(
        "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
        return_value=DATASET_CH15.hex(),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": url}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "dataset_propagating"}
    assert result["description_placeholders"] == {"remaining": "300"}
    assert all(mock_call[0] != "PUT" for mock_call in aioclient_mock.mock_calls)

    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)
    freezer.tick(300)
    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH15.hex(),
        ),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": url}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    assert aioclient_mock.mock_calls[-2][2] == DATASET_CH15.hex()


@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_waits_until_the_preferred_networks_change_is_confirmed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    """A new router gets the preferred dataset once the store has followed its change."""
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        # DATASET_CH15's network, changed from its timestamp 1
        "data": {
            "f642646da209b1d0": {
                "until": [1, 1],
                "written": dt_util.utcnow().timestamp(),
                "generation": "a",
            }
        },
    }
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    url = "http://custom_url:1234"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )
    with patch(
        "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
        return_value=DATASET_CH15.hex(),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": url}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "dataset_unconfirmed"}
    assert all(mock_call[0] != "PUT" for mock_call in aioclient_mock.mock_calls)

    # The store follows the change.
    newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
    newer[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=2
    )
    await async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)
    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=tlv_parser.encode_tlv(newer),
        ),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": url}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_sends_a_dataset_imported_while_the_windows_load(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The preferred dataset is read once the windows are loaded, not before."""
    await async_add_dataset(hass, "test", DATASET_CH15.hex())
    store = await async_get_store(hass)
    store.preferred_dataset = next(iter(store.datasets))
    newer = tlv_parser.parse_tlv(DATASET_CH15.hex())
    newer[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, seconds=100
    )
    original = PropagationWindows.async_load

    async def import_while_loading(self: PropagationWindows) -> None:
        await async_add_dataset(hass, "test", tlv_parser.encode_tlv(newer))
        await original(self)

    url = "http://custom_url:1234"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)
    # Thread's setup would load the windows before the flow does.
    with patch("homeassistant.components.thread.async_read_back_open_windows"):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "user"}
        )
    with (
        patch.object(PropagationWindows, "async_load", import_while_loading),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": url}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == TEST_BORDER_AGENT_ID.hex()
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    assert (
        aioclient_mock.mock_calls[-2][2].lower() == tlv_parser.encode_tlv(newer).lower()
    )


@pytest.mark.usefixtures("get_border_agent_id")
async def test_user_flow_get_dataset_404(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the user flow."""
    url = "http://custom_url:1234"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NOT_FOUND)
    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": url,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    with (
        patch(
            "python_otbr_api.OTBR.get_active_dataset_tlvs", return_value=DATASET_CH16
        ),
        patch(
            "homeassistant.components.otbr.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": url,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError,
        python_otbr_api.OTBRError,
        aiohttp.ClientError,
    ],
)
@pytest.mark.usefixtures("get_active_dataset_tlvs", "get_border_agent_id")
async def test_user_flow_get_ba_id_connect_error(
    hass: HomeAssistant, error: type[Exception]
) -> None:
    """Test the user flow."""
    await _test_user_flow_connect_error(hass, "get_border_agent_id", error)


@pytest.mark.usefixtures("get_active_dataset_tlvs", "get_border_agent_id")
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError,
        python_otbr_api.OTBRError,
        aiohttp.ClientError,
    ],
)
async def test_user_flow_get_dataset_connect_error(
    hass: HomeAssistant, error: type[Exception]
) -> None:
    """Test the user flow."""
    await _test_user_flow_connect_error(hass, "get_active_dataset_tlvs", error)


async def _test_user_flow_connect_error(
    hass: HomeAssistant, func: str, error: type[Exception]
) -> None:
    """Test the user flow."""
    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "user"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    with patch(f"python_otbr_api.OTBR.{func}", side_effect=error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "http://custom_url:1234",
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    with patch(
        "homeassistant.components.otbr.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "url": "http://custom_url:1234",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, otbr_addon_info
) -> None:
    """Test the hassio discovery flow."""
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", text="aa")

    with patch(
        "homeassistant.components.otbr.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Silicon Labs Multiprotocol"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "Silicon Labs Multiprotocol"
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_yellow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, otbr_addon_info
) -> None:
    """Test the hassio discovery flow."""
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", text="aa")

    otbr_addon_info.return_value.available = True
    otbr_addon_info.return_value.options = {"device": "/dev/ttyAMA1"}

    with (
        patch(
            "homeassistant.components.otbr.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch("homeassistant.components.otbr.config_flow.yellow_hardware.async_info"),
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home Assistant Yellow (Silicon Labs Multiprotocol)"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "Home Assistant Yellow (Silicon Labs Multiprotocol)"
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.parametrize(
    ("device", "title"),
    [
        (
            "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0_9e2adbd75b8beb119fe564a0f320645d-if00-port0",
            "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)",
        ),
        (
            "/dev/serial/by-id/usb-Nabu_Casa_Home_Assistant_Connect_ZBT-1_9e2adbd75b8beb119fe564a0f320645d-if00-port0",
            "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)",
        ),
        (
            "/dev/serial/by-id/usb-Nabu_Casa_ZBT-2_10B41DE58A94-if00",
            "Home Assistant Connect ZBT-2 (Silicon Labs Multiprotocol)",
        ),
    ],
)
@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_sky_connect(
    device: str,
    title: str,
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    otbr_addon_info,
) -> None:
    """Test the hassio discovery flow."""
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", text="aa")

    otbr_addon_info.return_value.available = True
    otbr_addon_info.return_value.options = {"device": device}

    with patch(
        "homeassistant.components.otbr.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == title
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == title
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures("get_active_dataset_tlvs", "get_extended_address")
async def test_hassio_discovery_flow_2x_addons(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, otbr_addon_info
) -> None:
    """Test the hassio discovery flow when the user has 2 addons with otbr support."""
    url1 = "http://core-silabs-multiprotocol:8081"
    url2 = "http://core-silabs-multiprotocol_2:8081"
    aioclient_mock.get(f"{url1}/node/dataset/active", text="aa")
    aioclient_mock.get(f"{url2}/node/dataset/active", text="bb")
    aioclient_mock.get(f"{url1}/node/ba-id", json=TEST_BORDER_AGENT_ID.hex())
    aioclient_mock.get(f"{url2}/node/ba-id", json=TEST_BORDER_AGENT_ID_2.hex())

    async def _addon_info(slug: str) -> Mock:
        await asyncio.sleep(0)
        if slug == "otbr":
            device = (
                "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0_"
                "9e2adbd75b8beb119fe564a0f320645d-if00-port0"
            )
        else:
            device = (
                "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0_"
                "9e2adbd75b8beb119fe564a0f320645d-if00-port1"
            )
        return Mock(
            available=True,
            hostname=otbr_addon_info.return_value.hostname,
            options={"device": device},
            state=otbr_addon_info.return_value.state,
            update_available=otbr_addon_info.return_value.update_available,
            version=otbr_addon_info.return_value.version,
        )

    otbr_addon_info.side_effect = _addon_info

    result1 = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
    )
    result2 = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA_2
    )

    results = [result1, result2]

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }
    expected_data_2 = {
        "url": f"http://{HASSIO_DATA_2.config['host']}:{HASSIO_DATA_2.config['port']}",
    }

    assert results[0]["type"] is FlowResultType.CREATE_ENTRY
    assert (
        results[0]["title"]
        == "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)"
    )
    assert results[0]["data"] == expected_data
    assert results[0]["options"] == {}

    assert results[1]["type"] is FlowResultType.CREATE_ENTRY
    assert (
        results[1]["title"]
        == "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)"
    )
    assert results[1]["data"] == expected_data_2
    assert results[1]["options"] == {}

    assert len(hass.config_entries.async_entries(otbr.DOMAIN)) == 2

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert (
        config_entry.title
        == "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)"
    )
    assert config_entry.unique_id == HASSIO_DATA.uuid

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[1]
    assert config_entry.data == expected_data_2
    assert config_entry.options == {}
    assert (
        config_entry.title
        == "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)"
    )
    assert config_entry.unique_id == HASSIO_DATA_2.uuid


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
)
async def test_hassio_discovery_flow_2x_addons_same_ext_address(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, otbr_addon_info
) -> None:
    """Test the hassio discovery flow when the user has 2 addons with otbr support."""
    url1 = "http://core-silabs-multiprotocol:8081"
    url2 = "http://core-silabs-multiprotocol_2:8081"
    aioclient_mock.get(f"{url1}/node/dataset/active", text="aa")
    aioclient_mock.get(f"{url2}/node/dataset/active", text="bb")
    aioclient_mock.get(f"{url1}/node/ba-id", json=TEST_BORDER_AGENT_ID.hex())
    aioclient_mock.get(f"{url2}/node/ba-id", json=TEST_BORDER_AGENT_ID.hex())

    async def _addon_info(slug: str) -> Mock:
        await asyncio.sleep(0)
        if slug == "otbr":
            device = (
                "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0_"
                "9e2adbd75b8beb119fe564a0f320645d-if00-port0"
            )
        else:
            device = (
                "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0_"
                "9e2adbd75b8beb119fe564a0f320645d-if00-port1"
            )
        return Mock(
            available=True,
            hostname=otbr_addon_info.return_value.hostname,
            options={"device": device},
            state=otbr_addon_info.return_value.state,
            update_available=otbr_addon_info.return_value.update_available,
            version=otbr_addon_info.return_value.version,
        )

    otbr_addon_info.side_effect = _addon_info

    result1 = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
    )
    result2 = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA_2
    )

    results = [result1, result2]

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert results[0]["type"] is FlowResultType.CREATE_ENTRY
    assert (
        results[0]["title"]
        == "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)"
    )
    assert results[0]["data"] == expected_data
    assert results[0]["options"] == {}
    assert results[1]["type"] is FlowResultType.ABORT
    assert results[1]["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(otbr.DOMAIN)) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert (
        config_entry.title
        == "Home Assistant Connect ZBT-1 (Silicon Labs Multiprotocol)"
    )
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.parametrize("key_format", [KeyFormat.PASCAL_CASE, KeyFormat.CAMEL_CASE])
@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_router_not_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    multiprotocol_addon_manager_mock,
    otbr_addon_info,
    key_format: KeyFormat,
) -> None:
    """Test the hassio discovery flow when the border router has no dataset.

    This tests the behavior when the thread integration has no preferred dataset.
    """
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)

    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=None,
        ),
        patch(
            "homeassistant.components.otbr.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    # Check we create a dataset and enable the router
    assert aioclient_mock.mock_calls[-2][0] == "PUT"
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    body = aioclient_mock.mock_calls[-2][2]
    pan_id = body["PanId" if key_format is KeyFormat.PASCAL_CASE else "panId"]
    assert body == _expected_dataset_body(pan_id, key_format)

    assert aioclient_mock.mock_calls[-1][0] == "PUT"
    assert aioclient_mock.mock_calls[-1][1].path == "/node/state"
    assert aioclient_mock.mock_calls[-1][2] == "enable"

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Silicon Labs Multiprotocol"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "Silicon Labs Multiprotocol"
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_router_not_setup_has_preferred(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    multiprotocol_addon_manager_mock,
    otbr_addon_info,
) -> None:
    """Test the hassio discovery flow when the border router has no dataset.

    This tests the behavior when the thread integration has a preferred dataset.
    """
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)

    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH15.hex(),
        ),
        patch(
            "homeassistant.components.otbr.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    # Check we create a dataset and enable the router
    assert aioclient_mock.mock_calls[-2][0] == "PUT"
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    assert aioclient_mock.mock_calls[-2][2] == DATASET_CH15.hex()

    assert aioclient_mock.mock_calls[-1][0] == "PUT"
    assert aioclient_mock.mock_calls[-1][1].path == "/node/state"
    assert aioclient_mock.mock_calls[-1][2] == "enable"

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Silicon Labs Multiprotocol"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "Silicon Labs Multiprotocol"
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures(
    "get_border_agent_id", "multiprotocol_addon_manager_mock", "otbr_addon_info"
)
async def test_hassio_discovery_flow_waits_until_the_preferred_network_is_confirmed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    """Opened while a change of the preferred network awaits confirmation, the flow says so."""
    hass_storage[UNCONFIRMED_CHANGES_STORAGE_KEY] = {
        "version": UNCONFIRMED_CHANGES_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID
        "data": {
            "f642646da209b1d0": {
                "until": [9, 0],
                "written": dt_util.utcnow().timestamp(),
                "generation": "a",
            }
        },
    }
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)

    with patch(
        "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
        return_value=DATASET_CH15.hex(),
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )
    assert result["step_id"] == "hassio_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"base": "dataset_unconfirmed"}
    assert all(mock_call[0] != "PUT" for mock_call in aioclient_mock.mock_calls)

    # Confirmed once the store holds the change: the router is set up.
    confirmed = tlv_parser.parse_tlv(DATASET_CH15.hex())
    confirmed[MeshcopTLVType.ACTIVETIMESTAMP] = tlv_parser.Timestamp.from_values(
        MeshcopTLVType.ACTIVETIMESTAMP, 9
    )
    await async_add_dataset(hass, "test", tlv_parser.encode_tlv(confirmed))
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)
    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=tlv_parser.encode_tlv(confirmed),
        ),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures(
    "get_border_agent_id", "multiprotocol_addon_manager_mock", "otbr_addon_info"
)
async def test_hassio_discovery_flow_waits_until_the_preferred_network_propagated(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A discovered router is kept for confirmation until the preferred network's window closes."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID
        "data": {"f642646da209b1d0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)

    with patch(
        "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
        return_value=DATASET_CH15.hex(),
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"base": "dataset_propagating"}
    assert result["description_placeholders"] == {"remaining": "300"}
    assert all(mock_call[0] != "PUT" for mock_call in aioclient_mock.mock_calls)
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == HASSIO_DATA.uuid
    # Opened again while the change spreads, as the frontend does.
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["errors"] == {"base": "dataset_propagating"}
    assert result["description_placeholders"] == {"remaining": "300"}

    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)
    freezer.tick(300)
    # Opening the flow, as the frontend does, writes nothing.
    calls = len(aioclient_mock.mock_calls)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] is None
    assert result["description_placeholders"] == {"remaining": "0"}
    assert len(aioclient_mock.mock_calls) == calls

    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH15.hex(),
        ),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Silicon Labs Multiprotocol"
    assert result["result"].unique_id == HASSIO_DATA.uuid
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    assert aioclient_mock.mock_calls[-2][2] == DATASET_CH15.hex()


@pytest.mark.usefixtures(
    "get_border_agent_id", "multiprotocol_addon_manager_mock", "otbr_addon_info"
)
async def test_a_held_back_flow_counts_down_the_pending_dataset_only(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Devices moved onto the preferred network do not lengthen its countdown."""
    now = dt_util.utcnow().timestamp()
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID, a pending dataset and a device move
        "data": {
            "f642646da209b1d0": [now + 300, 300],
            "held:f642646da209b1d0:move": [now + 900, 900],
        },
    }
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    with patch(
        "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
        return_value=DATASET_CH15.hex(),
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )
    assert result["description_placeholders"] == {"remaining": "300"}

    freezer.tick(300)
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] is None
    assert result["description_placeholders"] == {"remaining": "0"}


@pytest.mark.usefixtures(
    "get_border_agent_id", "multiprotocol_addon_manager_mock", "otbr_addon_info"
)
async def test_hassio_discovery_flow_is_not_held_back_by_device_moves(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
) -> None:
    """Devices moved onto the preferred network keep no router out of it."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # Held for DATASET_CH15's extended PAN ID
        "data": {
            "held:f642646da209b1d0:move": [dt_util.utcnow().timestamp() + 300, 300]
        },
    }
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)

    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH15.hex(),
        ),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures(
    "get_border_agent_id", "multiprotocol_addon_manager_mock", "otbr_addon_info"
)
async def test_hassio_rediscovery_moves_a_held_back_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rediscovery of a held back router gives its flow the new address."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID
        "data": {"f642646da209b1d0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    url = "http://core-silabs-multiprotocol:8082"
    moved = dataclasses.replace(
        HASSIO_DATA, config={**HASSIO_DATA.config, "port": 8082}
    )
    aioclient_mock.get(
        "http://core-silabs-multiprotocol:8081/node/dataset/active",
        status=HTTPStatus.NO_CONTENT,
    )
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)

    with patch(
        "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
        return_value=DATASET_CH15.hex(),
    ):
        first = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=moved
        )

    assert first["step_id"] == "hassio_confirm"
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"
    assert [flow["flow_id"] for flow in hass.config_entries.flow.async_progress()] == [
        first["flow_id"]
    ]

    # Only the new address answers.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{url}/api/actions", status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)
    freezer.tick(300)
    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH15.hex(),
        ),
        patch("homeassistant.components.otbr.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(first["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"url": url}
    assert result["result"].unique_id == HASSIO_DATA.uuid


@pytest.mark.parametrize("key_format", [KeyFormat.PASCAL_CASE, KeyFormat.CAMEL_CASE])
@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_router_not_setup_has_preferred_2(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    multiprotocol_addon_manager_mock,
    otbr_addon_info,
    key_format: KeyFormat,
) -> None:
    """Test the hassio discovery flow when the border router has no dataset.

    This tests the behavior when the thread integration has a preferred dataset, but
    the preferred dataset is not using channel 15.
    """
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.put(f"{url}/node/dataset/active", status=HTTPStatus.CREATED)
    aioclient_mock.put(f"{url}/node/state", status=HTTPStatus.OK)

    multiprotocol_addon_manager_mock.async_get_channel.return_value = 15

    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH16.hex(),
        ),
        patch(
            "homeassistant.components.otbr.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    # Check we create a dataset and enable the router
    assert aioclient_mock.mock_calls[-2][0] == "PUT"
    assert aioclient_mock.mock_calls[-2][1].path == "/node/dataset/active"
    body = aioclient_mock.mock_calls[-2][2]
    pan_id = body["PanId" if key_format is KeyFormat.PASCAL_CASE else "panId"]
    assert body == _expected_dataset_body(pan_id, key_format)

    assert aioclient_mock.mock_calls[-1][0] == "PUT"
    assert aioclient_mock.mock_calls[-1][1].path == "/node/state"
    assert aioclient_mock.mock_calls[-1][2] == "enable"

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Silicon Labs Multiprotocol"
    assert result["data"] == expected_data
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1

    config_entry = hass.config_entries.async_entries(otbr.DOMAIN)[0]
    assert config_entry.data == expected_data
    assert config_entry.options == {}
    assert config_entry.title == "Silicon Labs Multiprotocol"
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_404(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the user and discovery flows."""
    url = "http://core-silabs-multiprotocol:8081"
    aioclient_mock.get(f"{url}/node/dataset/active", status=HTTPStatus.NOT_FOUND)
    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.parametrize(
    ("entry_url", "entry_unique_id", "entry_state"),
    [
        pytest.param(
            f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port'] + 1}",
            HASSIO_DATA.uuid,
            ConfigEntryState.NOT_LOADED,
            id="new_port",
        ),
        pytest.param(
            f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port'] + 1}",
            None,
            ConfigEntryState.NOT_LOADED,
            id="new_port_missing_unique_id",
        ),
        pytest.param(
            f"http://core-silabs-multiprotocol-old:{HASSIO_DATA.config['port']}",
            HASSIO_DATA.uuid,
            ConfigEntryState.NOT_LOADED,
            id="new_host",
        ),
        pytest.param(
            f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
            None,
            ConfigEntryState.NOT_LOADED,
            id="same_url_missing_unique_id",
        ),
        pytest.param(
            f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
            None,
            ConfigEntryState.LOADED,
            id="same_url_missing_unique_id_loaded",
        ),
    ],
)
@pytest.mark.usefixtures("get_border_agent_id")
async def test_hassio_discovery_flow_updates_entry(
    hass: HomeAssistant,
    entry_url: str,
    entry_unique_id: str | None,
    entry_state: ConfigEntryState,
) -> None:
    """Test the URL and the unique id of the existing entry are updated."""
    mock_integration(hass, MockModule("hassio"))

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={"url": entry_url},
        domain=otbr.DOMAIN,
        options={},
        source="hassio",
        title="OpenThread Border Router",
        unique_id=entry_unique_id,
    )
    config_entry.add_to_hass(hass)
    config_entry.mock_state(hass, entry_state)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    expected_data = {
        "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}",
    }
    assert hass.config_entries.async_entries(otbr.DOMAIN) == [config_entry]
    assert config_entry.data == expected_data
    assert config_entry.unique_id == HASSIO_DATA.uuid


@pytest.mark.usefixtures(
    "otbr_addon_info",
    "get_active_dataset_tlvs",
    "get_border_agent_id",
    "get_extended_address",
)
async def test_hassio_discovery_flow_entry_without_unique_id_kept(
    hass: HomeAssistant,
) -> None:
    """Test an entry without a unique id is left alone when the uuid is taken.

    An entry created by the first version of the integration next to a newer entry
    for the same add-on is the state older versions could leave behind.
    """
    mock_integration(hass, MockModule("hassio"))

    url = f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}"
    legacy_entry = MockConfigEntry(
        data={"url": url},
        domain=otbr.DOMAIN,
        options={},
        source="hassio",
        title="OpenThread Border Router",
        unique_id=None,
    )
    legacy_entry.add_to_hass(hass)
    config_entry = MockConfigEntry(
        data={"url": url},
        domain=otbr.DOMAIN,
        options={},
        source="hassio",
        title="OpenThread Border Router",
        unique_id=HASSIO_DATA.uuid,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert legacy_entry.unique_id is None
    assert hass.config_entries.async_entries(otbr.DOMAIN) == [
        legacy_entry,
        config_entry,
    ]


@pytest.mark.usefixtures(
    "otbr_addon_info",
    "get_active_dataset_tlvs",
    "get_border_agent_id",
    "get_extended_address",
)
async def test_hassio_discovery_flow_new_port_other_addon(hass: HomeAssistant) -> None:
    """Test the port is not updated if we get data for another addon hosting OTBR."""
    mock_integration(hass, MockModule("hassio"))

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={
            "url": f"http://openthread_border_router:{HASSIO_DATA.config['port'] + 1}"
        },
        domain=otbr.DOMAIN,
        options={},
        source="hassio",
        title="OpenThread Border Router",
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
    )

    # Another entry will be created
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == HASSIO_DATA.uuid

    # Make sure the data of the existing entry was not updated
    expected_data = {
        "url": f"http://openthread_border_router:{HASSIO_DATA.config['port'] + 1}",
    }
    config_entry = hass.config_entries.async_get_entry(config_entry.entry_id)
    assert config_entry.data == expected_data


@pytest.mark.parametrize(
    ("entry_state", "expected_reloads"),
    [
        (ConfigEntryState.NOT_LOADED, 0),
        (ConfigEntryState.SETUP_RETRY, 1),
    ],
)
@pytest.mark.usefixtures(
    "otbr_addon_info",
    "get_active_dataset_tlvs",
    "get_border_agent_id",
    "get_extended_address",
)
async def test_hassio_discovery_flow_addon_restarted_entry_not_loaded(
    hass: HomeAssistant, entry_state: ConfigEntryState, expected_reloads: int
) -> None:
    """Test no duplicate entry is created when the add-on restarts while unloaded.

    The config entry is unloaded while the ZBT-1 or ZBT-2 firmware is updated, and
    the add-on is restarted before the entry is set up again. An entry which is
    retrying its setup is reloaded, the discovery means the add-on is back.
    """
    mock_integration(hass, MockModule("hassio"))

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={
            "url": f"http://{HASSIO_DATA.config['host']}:{HASSIO_DATA.config['port']}"
        },
        domain=otbr.DOMAIN,
        options={},
        source="hassio",
        title="OpenThread Border Router",
        unique_id=HASSIO_DATA.uuid,
    )
    config_entry.add_to_hass(hass)
    config_entry.mock_state(hass, entry_state)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_schedule_reload"
    ) as mock_schedule_reload:
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(otbr.DOMAIN) == [config_entry]
    assert (
        mock_schedule_reload.mock_calls
        == [call(config_entry.entry_id)] * expected_reloads
    )


@pytest.mark.parametrize(
    ("source", "data", "expected_result"),
    [
        ("hassio", HASSIO_DATA, FlowResultType.CREATE_ENTRY),
        ("user", None, FlowResultType.FORM),
    ],
)
@pytest.mark.usefixtures(
    "otbr_addon_info",
    "get_active_dataset_tlvs",
    "get_border_agent_id",
    "get_extended_address",
)
async def test_config_flow_additional_entry(
    hass: HomeAssistant, source: str, data: Any, expected_result: FlowResultType
) -> None:
    """Test more than a single entry is allowed."""
    mock_integration(hass, MockModule("hassio"))

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=otbr.DOMAIN,
        options={},
        title="OpenThread Border Router",
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.otbr.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": source}, data=data
        )

    assert result["type"] is expected_result


@pytest.mark.usefixtures(
    "get_border_agent_id", "get_extended_address", "get_coprocessor_version"
)
async def test_hassio_discovery_reload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, otbr_addon_info
) -> None:
    """Test the hassio discovery flow."""
    await async_setup_component(hass, HOMEASSISTANT_HARDWARE_DOMAIN, {})

    aioclient_mock.get(
        "http://core-openthread-border-router:8081/node/dataset/active", text=""
    )

    callback = Mock()
    async_register_firmware_info_callback(hass, "/dev/ttyUSB1", callback)

    with (
        patch(
            "homeassistant.components.otbr.homeassistant_hardware.is_hassio",
            return_value=True,
        ),
        patch(
            "homeassistant.components.otbr.homeassistant_hardware.get_otbr_addon_firmware_info",
            return_value=FirmwareInfo(
                device="/dev/ttyUSB1",
                firmware_type=ApplicationType.SPINEL,
                firmware_version=None,
                source="otbr",
                owners=[
                    OwningAddon(slug="core_openthread_border_router"),
                ],
            ),
        ),
    ):
        await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA_OTBR
        )

        # OTBR is set up and calls the firmware info notification callback
        assert len(callback.mock_calls) == 1
        assert len(hass.config_entries.async_entries(otbr.DOMAIN)) == 1

        # If we change discovery info and emit again, the integration will be reloaded
        # and firmware information will be broadcast again
        await hass.config_entries.flow.async_init(
            otbr.DOMAIN, context={"source": "hassio"}, data=HASSIO_DATA_OTBR
        )

        assert len(callback.mock_calls) == 2
        assert len(hass.config_entries.async_entries(otbr.DOMAIN)) == 1


async def _setup_user_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a config entry created by the user flow."""
    mock_integration(hass, MockModule("hassio"))
    config_entry = MockConfigEntry(
        data={"url": "http://custom_url:1234"},
        domain=otbr.DOMAIN,
        options={},
        source="user",
        title="OpenThread Border Router",
        unique_id=TEST_BORDER_AGENT_ID.hex(),
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    return config_entry


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_border_agent_id",
    "get_extended_address",
    "get_coprocessor_version",
    "fast_border_agent_discovery",
)
async def test_reconfigure_flow(hass: HomeAssistant) -> None:
    """Test the reconfigure flow."""
    config_entry = await _setup_user_entry(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234/"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"url": "http://new_url:1234"}
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
    "fast_border_agent_discovery",
)
async def test_reconfigure_flow_setup_retry(
    hass: HomeAssistant, get_border_agent_id: AsyncMock
) -> None:
    """Test the reconfigure flow reloads an entry that failed to set up."""
    mock_integration(hass, MockModule("hassio"))
    config_entry = MockConfigEntry(
        data={"url": "http://custom_url:1234"},
        domain=otbr.DOMAIN,
        options={},
        source="user",
        title="OpenThread Border Router",
        unique_id=TEST_BORDER_AGENT_ID.hex(),
    )
    config_entry.add_to_hass(hass)
    get_border_agent_id.side_effect = TimeoutError
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    get_border_agent_id.side_effect = None
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"url": "http://new_url:1234"}
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(python_otbr_api.OTBRError, id="otbr_error"),
        pytest.param(aiohttp.ClientError, id="client_error"),
    ],
)
@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
    "fast_border_agent_discovery",
)
async def test_reconfigure_flow_cannot_connect(
    hass: HomeAssistant, get_border_agent_id: AsyncMock, error: type[Exception]
) -> None:
    """Test the reconfigure flow recovers from a connection error."""
    config_entry = await _setup_user_entry(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    get_border_agent_id.side_effect = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}

    get_border_agent_id.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"url": "http://new_url:1234"}


@pytest.mark.usefixtures(
    "get_border_agent_id",
    "get_extended_address",
    "get_coprocessor_version",
    "fast_border_agent_discovery",
)
async def test_reconfigure_flow_waits_until_the_preferred_network_propagated(
    hass: HomeAssistant,
    get_active_dataset_tlvs: AsyncMock,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A router without a dataset gets the preferred one once its window has closed."""
    hass_storage[PROPAGATION_WINDOWS_STORAGE_KEY] = {
        "version": PROPAGATION_WINDOWS_STORAGE_VERSION,
        # DATASET_CH15's extended PAN ID
        "data": {"f642646da209b1d0": [dt_util.utcnow().timestamp() + 300, 300]},
    }
    config_entry = await _setup_user_entry(hass)
    get_active_dataset_tlvs.return_value = None

    result = await config_entry.start_reconfigure_flow(hass)
    with (
        patch(
            "homeassistant.components.otbr.config_flow.async_get_preferred_dataset",
            return_value=DATASET_CH15.hex(),
        ),
        patch("python_otbr_api.OTBR.set_active_dataset_tlvs") as set_active_mock,
        patch("python_otbr_api.OTBR.set_enabled"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://new_url:1234"}
        )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "dataset_propagating"}
        assert result["description_placeholders"] == {"remaining": "300"}
        set_active_mock.assert_not_called()

        freezer.tick(300)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"url": "http://new_url:1234"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    set_active_mock.assert_called_once_with(DATASET_CH15)


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
    "fast_border_agent_discovery",
)
async def test_reconfigure_flow_already_configured(
    hass: HomeAssistant, get_border_agent_id: AsyncMock
) -> None:
    """Test the reconfigure flow when another entry uses the same router."""
    config_entry = await _setup_user_entry(hass)
    get_border_agent_id.return_value = TEST_BORDER_AGENT_ID_2
    other_entry = MockConfigEntry(
        data={"url": "http://other_url:1234"},
        domain=otbr.DOMAIN,
        options={},
        source="user",
        title="OpenThread Border Router",
        unique_id=TEST_BORDER_AGENT_ID_2.hex(),
    )
    other_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other_entry.entry_id)

    # Both URLs now reach config_entry's router
    get_border_agent_id.return_value = TEST_BORDER_AGENT_ID
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "already_configured"}

    assert await hass.config_entries.async_remove(other_entry.entry_id)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"url": "http://new_url:1234"}


@pytest.mark.usefixtures(
    "get_active_dataset_tlvs",
    "get_extended_address",
    "get_coprocessor_version",
    "fast_border_agent_discovery",
)
async def test_reconfigure_flow_unique_id_mismatch(
    hass: HomeAssistant, get_border_agent_id: AsyncMock
) -> None:
    """Test the reconfigure flow aborts when pointed at another router."""
    config_entry = await _setup_user_entry(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    get_border_agent_id.return_value = TEST_BORDER_AGENT_ID_2
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": "http://new_url:1234"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert config_entry.data == {"url": "http://custom_url:1234"}


async def test_reconfigure_flow_addon_managed(hass: HomeAssistant) -> None:
    """Test the reconfigure flow aborts for entries managed by an app."""
    config_entry = MockConfigEntry(
        data={"url": "http://core-silabs-multiprotocol:8081"},
        domain=otbr.DOMAIN,
        options={},
        source="hassio",
        title="Silicon Labs Multiprotocol",
        unique_id=HASSIO_DATA.uuid,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_managed"
