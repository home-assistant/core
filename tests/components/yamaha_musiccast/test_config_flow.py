"""Test config flow."""

from collections.abc import Generator
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

from aiohttp import ClientError, ServerDisconnectedError
from aiomusiccast import MusicCastConnectionException
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.yamaha_musiccast.const import DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_MODEL_NAME,
    ATTR_UPNP_SERIAL,
    SsdpServiceInfo,
)


@contextmanager
def _patch_valid_device_info() -> Generator[None]:
    """Patch getting valid device info from musiccast API."""
    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        return_value={"system_id": "1234567890", "model_name": "MC20"},
    ):
        yield


@pytest.fixture(autouse=True)
def mock_setup_entry():
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.yamaha_musiccast.async_setup_entry", return_value=None
    ):
        yield


@pytest.fixture
def mock_get_device_info_valid():
    """Mock getting valid device info from musiccast API."""
    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        return_value={"system_id": "1234567890", "model_name": "MC20"},
    ):
        yield


@pytest.fixture
def mock_get_device_info_invalid():
    """Mock getting invalid device info from musiccast API."""
    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        return_value={"type": "no_yamaha"},
    ):
        yield


@pytest.fixture
def mock_get_device_info_exception():
    """Mock raising an unexpected Exception."""
    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        side_effect=Exception("mocked error"),
    ):
        yield


@pytest.fixture
def mock_get_device_info_mc_exception():
    """Mock raising an unexpected Exception."""
    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        side_effect=MusicCastConnectionException("mocked error"),
    ):
        yield


@pytest.fixture
def mock_ssdp_yamaha():
    """Mock that the SSDP detected device is a musiccast device."""
    with patch("aiomusiccast.MusicCastDevice.check_yamaha_ssdp", return_value=True):
        yield


@pytest.fixture
def mock_ssdp_no_yamaha():
    """Mock that the SSDP detected device is not a musiccast device."""
    with patch("aiomusiccast.MusicCastDevice.check_yamaha_ssdp", return_value=False):
        yield


@pytest.fixture
def mock_valid_discovery_information():
    """Mock that the ssdp scanner returns a useful upnp description."""
    with patch(
        "homeassistant.components.ssdp.async_get_discovery_info_by_st",
        return_value=[
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                ssdp_location="http://127.0.0.1:9000/MediaRenderer/desc.xml",
                ssdp_headers={
                    "_host": "127.0.0.1",
                },
                upnp={},
            )
        ],
    ):
        yield


@pytest.fixture
def mock_empty_discovery_information():
    """Mock that the ssdp scanner returns no upnp description."""
    with patch(
        "homeassistant.components.ssdp.async_get_discovery_info_by_st", return_value=[]
    ):
        yield


# User Flows


@pytest.mark.usefixtures(
    "mock_get_device_info_mc_exception", "mock_valid_discovery_information"
)
async def test_user_input_device_not_found(hass: HomeAssistant) -> None:
    """Test when user specifies a non-existing device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "none"},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    with _patch_valid_device_info():
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": "127.0.0.1"},
        )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures(
    "mock_get_device_info_invalid", "mock_valid_discovery_information"
)
async def test_user_input_non_yamaha_device_found(hass: HomeAssistant) -> None:
    """Test when device does not provide the musiccast API."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "no_musiccast_device"}

    with _patch_valid_device_info():
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": "127.0.0.1"},
        )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_user_input_device_already_existing(
    hass: HomeAssistant, mock_get_device_info_valid
) -> None:
    """Test when user specifies an existing device."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234567890",
        data={CONF_HOST: "192.168.188.18", "model": "MC20", "serial": "1234567890"},
    )
    mock_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "192.168.188.18"},
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


@pytest.mark.usefixtures(
    "mock_get_device_info_exception", "mock_valid_discovery_information"
)
async def test_user_input_unknown_error(hass: HomeAssistant) -> None:
    """Test when device info raises an unknown error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    with _patch_valid_device_info():
        result3 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"host": "127.0.0.1"},
        )
    assert result3["type"] is FlowResultType.CREATE_ENTRY


async def test_user_input_device_found(
    hass: HomeAssistant,
    mock_get_device_info_valid,
    mock_valid_discovery_information,
) -> None:
    """Test when user specifies an existing device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1"},
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert isinstance(result2["result"], ConfigEntry)
    assert result2["data"] == {
        "host": "127.0.0.1",
        "serial": "1234567890",
        "upnp_description": "http://127.0.0.1:9000/MediaRenderer/desc.xml",
    }
    assert result2["result"].unique_id == "1234567890"


async def test_user_input_device_found_no_ssdp(
    hass: HomeAssistant,
    mock_get_device_info_valid,
    mock_empty_discovery_information,
) -> None:
    """Test when no discovery data are present for the device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1"},
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert isinstance(result2["result"], ConfigEntry)
    assert result2["data"] == {
        "host": "127.0.0.1",
        "serial": "1234567890",
        "upnp_description": "http://127.0.0.1:49154/MediaRenderer/desc.xml",
    }
    assert result2["result"].unique_id == "1234567890"


# SSDP Flows


async def test_ssdp_discovery_failed(hass: HomeAssistant, mock_ssdp_no_yamaha) -> None:
    """Test when an SSDP discovered device is not a musiccast device."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://127.0.0.1/desc.xml",
            upnp={
                ATTR_UPNP_MODEL_NAME: "MC20",
                ATTR_UPNP_SERIAL: "123456789",
            },
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "yxc_control_url_missing"


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(ServerDisconnectedError(), id="server_disconnected"),
        pytest.param(ClientError(), id="client_error"),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_ssdp_discovery_cannot_connect(
    hass: HomeAssistant, exception: Exception
) -> None:
    """Test SSDP discovery aborts when the device description cannot be fetched."""
    with patch("aiomusiccast.MusicCastDevice.check_yamaha_ssdp", side_effect=exception):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_SSDP},
            data=SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                ssdp_location="http://127.0.0.1/desc.xml",
                upnp={
                    ATTR_UPNP_MODEL_NAME: "MC20",
                    ATTR_UPNP_SERIAL: "123456789",
                },
            ),
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_ssdp_discovery_successful_add_device(
    hass: HomeAssistant, mock_ssdp_yamaha
) -> None:
    """Test SSDP discovered musiccast device is confirmed by user."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://127.0.0.1/desc.xml",
            upnp={
                ATTR_UPNP_MODEL_NAME: "MC20",
                ATTR_UPNP_SERIAL: "1234567890",
            },
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "confirm"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert isinstance(result2["result"], ConfigEntry)
    assert result2["data"] == {
        "host": "127.0.0.1",
        "serial": "1234567890",
        "upnp_description": "http://127.0.0.1/desc.xml",
    }
    assert result2["result"].unique_id == "1234567890"


async def test_ssdp_discovery_existing_device_update(
    hass: HomeAssistant, mock_ssdp_yamaha
) -> None:
    """Test SSDP discovered device already exists with another IP."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234567890",
        data={CONF_HOST: "192.168.188.18", "model": "MC20", "serial": "1234567890"},
    )
    mock_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://127.0.0.1/desc.xml",
            upnp={
                ATTR_UPNP_MODEL_NAME: "MC20",
                ATTR_UPNP_SERIAL: "1234567890",
            },
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_entry.data[CONF_HOST] == "127.0.0.1"
    assert mock_entry.data["upnp_description"] == "http://127.0.0.1/desc.xml"


@pytest.fixture
def mock_reconfigure_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry to reconfigure."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1234567890",
        data={
            CONF_HOST: "192.168.188.18",
            "serial": "1234567890",
            "upnp_description": "http://192.168.188.18:49154/MediaRenderer/desc.xml",
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.usefixtures(
    "mock_get_device_info_valid", "mock_valid_discovery_information"
)
async def test_reconfigure(
    hass: HomeAssistant, mock_reconfigure_entry: MockConfigEntry
) -> None:
    """Test reconfiguring the device host."""
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "127.0.0.1"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_reconfigure_entry.data == {
        CONF_HOST: "127.0.0.1",
        "serial": "1234567890",
        "upnp_description": "http://127.0.0.1:9000/MediaRenderer/desc.xml",
    }


@pytest.mark.usefixtures(
    "mock_get_device_info_valid", "mock_valid_discovery_information"
)
async def test_reconfigure_with_update_listener(
    hass: HomeAssistant, mock_reconfigure_entry: MockConfigEntry
) -> None:
    """Test reconfiguring a loaded entry leaves the reload to its update listener."""
    update_listener = AsyncMock()
    mock_reconfigure_entry.add_update_listener(update_listener)
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "127.0.0.1"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_reconfigure_entry.data[CONF_HOST] == "127.0.0.1"
    update_listener.assert_called_once()
    mock_reload.assert_not_called()


@pytest.mark.usefixtures("mock_valid_discovery_information")
@pytest.mark.parametrize(
    ("side_effect", "return_value", "error"),
    [
        pytest.param(
            MusicCastConnectionException("mocked error"),
            None,
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(Exception("mocked error"), None, "unknown", id="unknown"),
        pytest.param(
            None, {"type": "no_yamaha"}, "no_musiccast_device", id="no_musiccast"
        ),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_reconfigure_entry: MockConfigEntry,
    side_effect: Exception | None,
    return_value: dict[str, str] | None,
    error: str,
) -> None:
    """Test errors during reconfigure and recovery."""
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        side_effect=side_effect,
        return_value=return_value,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "127.0.0.1"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    with _patch_valid_device_info():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "127.0.0.1"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_reconfigure_entry.data[CONF_HOST] == "127.0.0.1"


@pytest.mark.usefixtures("mock_valid_discovery_information")
async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant, mock_reconfigure_entry: MockConfigEntry
) -> None:
    """Test reconfigure aborts when the host points to another device."""
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    with patch(
        "aiomusiccast.MusicCastDevice.get_device_info",
        return_value={"system_id": "0987654321", "model_name": "MC20"},
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "127.0.0.1"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_reconfigure_entry.data[CONF_HOST] == "192.168.188.18"
