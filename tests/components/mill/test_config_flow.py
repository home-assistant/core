"""Tests for Mill config flow."""

from ipaddress import ip_address
from unittest.mock import MagicMock

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.mill.const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL
from homeassistant.config_entries import (
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryDisabler,
)
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from . import LOCAL_IP_ADDRESS, LOCAL_MAC_ADDRESS, PASSWORD, USERNAME

pytestmark = pytest.mark.usefixtures("mock_setup_entry")

ZEROCONF_DISCOVERY = ZeroconfServiceInfo(
    ip_address=ip_address(LOCAL_IP_ADDRESS),
    ip_addresses=[ip_address(LOCAL_IP_ADDRESS)],
    hostname="mill_device_AABBCCDDEEFF.local.",
    name="mill_device_AABBCCDDEEFF._mill._tcp.local.",
    port=80,
    type="_mill._tcp.local.",
    properties={"name": "Mill Device", "id": "mill_device_AABBCCDDEEFF"},
)


async def test_cloud_create_entry(
    hass: HomeAssistant, mock_mill_client: MagicMock
) -> None:
    """Test creating a cloud entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USERNAME
    assert result["data"] == {
        CONF_USERNAME: USERNAME,
        CONF_PASSWORD: PASSWORD,
        CONNECTION_TYPE: CLOUD,
    }
    assert result["result"].unique_id == USERNAME


async def test_local_create_entry(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test creating a local entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "local"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == LOCAL_IP_ADDRESS
    assert result["data"] == {
        CONF_IP_ADDRESS: LOCAL_IP_ADDRESS,
        CONNECTION_TYPE: LOCAL,
    }
    assert result["result"].unique_id == LOCAL_MAC_ADDRESS


@pytest.mark.parametrize("connection_result", [False, None])
async def test_cloud_cannot_connect(
    hass: HomeAssistant,
    mock_mill_client: MagicMock,
    connection_result: bool | None,
) -> None:
    """Test the cloud flow recovers from a connection error."""
    mock_mill_client.connect.return_value = connection_result
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_mill_client.connect.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_local_cannot_connect(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test the local flow recovers from a connection error."""
    connection_result = mock_mill_local_client.connect.return_value
    mock_mill_local_client.connect.return_value = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_mill_local_client.connect.return_value = connection_result
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_mill_client")
@pytest.mark.parametrize("connection_type", [CLOUD])
async def test_cloud_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a cloud account can only be added once."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    (
        "user_ip_address",
        "entry_ip_address",
        "entry_unique_id",
        "entry_minor_version",
        "connect_calls",
    ),
    [
        pytest.param(
            LOCAL_IP_ADDRESS, "192.0.2.10", LOCAL_MAC_ADDRESS, 2, 1, id="same_mac"
        ),
        pytest.param(
            LOCAL_IP_ADDRESS,
            LOCAL_IP_ADDRESS,
            LOCAL_IP_ADDRESS,
            1,
            0,
            id="unmigrated_same_ip",
        ),
        pytest.param(
            f"http://{LOCAL_IP_ADDRESS}/",
            LOCAL_IP_ADDRESS,
            LOCAL_IP_ADDRESS,
            1,
            0,
            id="unmigrated_same_ip_as_url",
        ),
    ],
)
async def test_local_already_configured(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    user_ip_address: str,
    entry_ip_address: str,
    entry_unique_id: str,
    entry_minor_version: int,
    connect_calls: int,
) -> None:
    """Test a local heater can only be added once."""
    # A disabled entry does not migrate, so it can keep the IP address as unique ID.
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=entry_unique_id,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: entry_ip_address},
        minor_version=entry_minor_version,
        disabled_by=ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: user_ip_address}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_mill_local_client.connect.call_count == connect_calls


@pytest.mark.usefixtures("mock_mill_local_client")
async def test_local_stale_ip_address(hass: HomeAssistant) -> None:
    """Test a heater can be added at the old IP address of another heater."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="11:22:33:44:55:66",
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=2,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: LOCAL}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_IP_ADDRESS: LOCAL_IP_ADDRESS}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == LOCAL_MAC_ADDRESS


async def test_zeroconf_flow(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test zeroconf discovery creates a local entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_DISCOVERY
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == LOCAL_IP_ADDRESS
    assert result["data"] == {
        CONF_IP_ADDRESS: LOCAL_IP_ADDRESS,
        CONNECTION_TYPE: LOCAL,
    }
    assert result["result"].unique_id == LOCAL_MAC_ADDRESS


@pytest.mark.usefixtures("mock_mill_local_client")
async def test_zeroconf_updates_ip_address(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test zeroconf discovery updates the IP address of a known heater."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_IP_ADDRESS: "192.0.2.10"},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_IP_ADDRESS] == LOCAL_IP_ADDRESS


async def test_zeroconf_unmigrated_entry(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test discovery aborts for a disabled entry with the IP address as unique ID."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=LOCAL_IP_ADDRESS,
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=1,
        disabled_by=ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_mill_local_client.connect.assert_not_called()


@pytest.mark.parametrize("side_effect", [TimeoutError, ClientError])
async def test_zeroconf_cannot_connect(
    hass: HomeAssistant,
    mock_mill_local_client: MagicMock,
    side_effect: type[Exception],
) -> None:
    """Test zeroconf discovery aborts when the heater is unreachable."""
    mock_mill_local_client.connect.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_DISCOVERY
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_zeroconf_stale_ip_address(
    hass: HomeAssistant, mock_mill_local_client: MagicMock
) -> None:
    """Test discovery at the old IP address of another heater offers the heater."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="11:22:33:44:55:66",
        data={CONNECTION_TYPE: LOCAL, CONF_IP_ADDRESS: LOCAL_IP_ADDRESS},
        minor_version=2,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=ZEROCONF_DISCOVERY
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
