"""Test the iRobot Roomba config flow."""

from functools import partial
from ipaddress import ip_address
from ssl import SSLContext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from roombapy import RoombaClient, RoombaConnectionError, RoombaInfo, RoombaPassword
from roombapy_cloud import RoombaCloudAuthError, RoombaCloudConnectionError

from homeassistant.components.roomba import config_flow
from homeassistant.components.roomba.const import CONF_BLID, DOMAIN
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigFlowResult,
)
from homeassistant.const import CONF_EMAIL, CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

MOCK_IP = "1.2.3.4"
VALID_CONFIG = {CONF_HOST: MOCK_IP, CONF_BLID: "BLID", CONF_PASSWORD: "password"}

DISCOVERY_DEVICES = [
    (
        SOURCE_DHCP,
        DhcpServiceInfo(
            ip=MOCK_IP,
            macaddress="501479ddeeff",
            hostname="irobot-blid",
        ),
    ),
    (
        SOURCE_DHCP,
        DhcpServiceInfo(
            ip=MOCK_IP,
            macaddress="80a589ddeeff",
            hostname="roomba-blid",
        ),
    ),
    (
        SOURCE_ZEROCONF,
        ZeroconfServiceInfo(
            ip_address=ip_address(MOCK_IP),
            ip_addresses=[ip_address(MOCK_IP)],
            hostname="irobot-blid.local.",
            name="irobot-blid._amzn-alexa._tcp.local.",
            type="_amzn-alexa._tcp.local.",
            port=443,
            properties={},
        ),
    ),
    (
        SOURCE_ZEROCONF,
        ZeroconfServiceInfo(
            ip_address=ip_address(MOCK_IP),
            ip_addresses=[ip_address(MOCK_IP)],
            hostname="roomba-blid.local.",
            name="roomba-blid._amzn-alexa._tcp.local.",
            type="_amzn-alexa._tcp.local.",
            port=443,
            properties={},
        ),
    ),
]


DHCP_DISCOVERY_DEVICES_WITHOUT_MATCHING_IP = [
    DhcpServiceInfo(
        ip="4.4.4.4",
        macaddress="501479ddeeff",
        hostname="irobot-blid",
    ),
    DhcpServiceInfo(
        ip="5.5.5.5",
        macaddress="80a589ddeeff",
        hostname="roomba-blid",
    ),
]


@pytest.fixture(autouse=True)
def roomba_no_wake_time():
    """Fixture that prevents sleep."""
    with patch.object(config_flow, "ROOMBA_WAKE_TIME", 0):
        yield


def _create_mocked_roomba(
    connected=None, master_state=None, connect=None, disconnect=None
):
    mocked_roomba = MagicMock(spec=RoombaClient)
    type(mocked_roomba).connected = PropertyMock(return_value=connected)
    type(mocked_roomba).master_state = PropertyMock(return_value=master_state)
    type(mocked_roomba).connect = AsyncMock(side_effect=connect)
    type(mocked_roomba).disconnect = AsyncMock(side_effect=disconnect)
    return mocked_roomba


def _mocked_discovery(*_, blid="BLID"):
    roomba_discovery = MagicMock()

    roomba = RoombaInfo(
        hostname=f"irobot-{blid}",
        robot_name="robot_name",
        ip=MOCK_IP,
        mac="mac",
        firmware="firmware",
        sku="sku",
        capabilities={"cap": 1},
    )

    roomba_discovery.get_all = AsyncMock(return_value=[roomba])
    roomba_discovery.get = AsyncMock(return_value=roomba)
    roomba_discovery.aclose = AsyncMock()

    return roomba_discovery


def _mocked_no_devices_found_discovery(*_):
    roomba_discovery = MagicMock()
    roomba_discovery.get_all = AsyncMock(return_value=[])
    roomba_discovery.get = AsyncMock(return_value=None)
    roomba_discovery.aclose = AsyncMock()
    return roomba_discovery


def _mocked_failed_discovery(*_):
    roomba_discovery = MagicMock()
    roomba_discovery.get_all = AsyncMock(side_effect=OSError)
    roomba_discovery.get = AsyncMock(side_effect=OSError)
    roomba_discovery.aclose = AsyncMock()
    return roomba_discovery


def _mocked_cloud_client(
    robots: list[SimpleNamespace],
) -> MagicMock:
    cloud_client = MagicMock()
    cloud_client.__aenter__ = AsyncMock(return_value=cloud_client)
    cloud_client.__aexit__ = AsyncMock(return_value=None)
    cloud_client.robots = AsyncMock(return_value=robots)
    return cloud_client


async def _choose_link_method(
    hass: HomeAssistant, result: ConfigFlowResult, method: str
) -> ConfigFlowResult:
    """Choose one of the password retrieval methods."""
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "link_method"
    assert result["menu_options"] == ["link", "link_cloud", "link_manual"]
    assert result["description_placeholders"] == {"name": "robot_name"}
    refreshed = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert refreshed["type"] is FlowResultType.MENU
    assert refreshed["step_id"] == "link_method"
    return await hass.config_entries.flow.async_configure(
        refreshed["flow_id"], {"next_step_id": method}
    )


async def _start_cloud_setup(hass: HomeAssistant) -> ConfigFlowResult:
    """Start a user flow and select the cloud password option."""
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()

    result3 = await _choose_link_method(hass, result2, "link_cloud")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link_cloud"
    return result3


def _mocked_getpassword(roomba_ip: str, *, tls_context: SSLContext) -> MagicMock:
    roomba_password = MagicMock(spec=RoombaPassword)
    roomba_password.get_password = AsyncMock(return_value="password")
    return roomba_password


def _mocked_failed_getpassword(roomba_ip: str, *, tls_context: SSLContext) -> MagicMock:
    roomba_password = MagicMock(spec=RoombaPassword)
    roomba_password.get_password = AsyncMock(return_value=None)
    return roomba_password


async def test_form_user_discovery_and_password_fetch(hass: HomeAssistant) -> None:
    """Test we can discovery and fetch the password."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: MOCK_IP},
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"
    result3 = await _choose_link_method(hass, result2, "link")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.config_flow.RoombaPassword",
            _mocked_getpassword,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert result4["title"] == "robot_name"
    assert result4["result"].unique_id == "BLID"
    assert result4["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_user_discovery_skips_known(hass: HomeAssistant) -> None:
    """Test discovery proceeds to manual if all discovered are already known."""

    entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG, unique_id="BLID")
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"


async def test_form_user_no_devices_found_discovery_aborts_already_configured(
    hass: HomeAssistant,
) -> None:
    """Test if we manually configure an existing host we abort."""

    entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG, unique_id="BLID")
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: MOCK_IP},
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_form_user_discovery_manual_and_auto_password_fetch(
    hass: HomeAssistant,
) -> None:
    """Test discovery skipped and we can auto fetch the password."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: None},
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is None
    assert result2["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {CONF_HOST: MOCK_IP},
        )

    await hass.async_block_till_done()
    assert result3["type"] is FlowResultType.MENU
    assert result3["step_id"] == "link_method"
    result4 = await _choose_link_method(hass, result3, "link")
    assert result4["type"] is FlowResultType.FORM
    assert result4["step_id"] == "link"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.config_flow.RoombaPassword",
            _mocked_getpassword,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result5 = await hass.config_entries.flow.async_configure(
            result4["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result5["type"] is FlowResultType.CREATE_ENTRY
    assert result5["title"] == "robot_name"
    assert result5["result"].unique_id == "BLID"
    assert result5["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_user_discover_fails_aborts_already_configured(
    hass: HomeAssistant,
) -> None:
    """Test abort on failed discovery for already-configured host."""

    entry = MockConfigEntry(domain=DOMAIN, data=VALID_CONFIG, unique_id="BLID")
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_failed_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: MOCK_IP},
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "already_configured"


async def test_form_user_manual_host_cannot_be_resolved(hass: HomeAssistant) -> None:
    """Test a host that does not resolve aborts the flow instead of failing it."""
    discovery = MagicMock()
    discovery.get_all = AsyncMock(return_value=set())
    discovery.get = AsyncMock(side_effect=RoombaConnectionError)
    discovery.aclose = AsyncMock()

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        return_value=discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()
        assert result["step_id"] == "manual"

        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "roomba.invalid"},
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "cannot_connect"
    # Every attempt releases its socket, including the ones that raised.
    assert discovery.aclose.await_count == (
        discovery.get_all.await_count + discovery.get.await_count
    )


async def test_form_user_discovery_manual_and_auto_password_fetch_but_cannot_connect(
    hass: HomeAssistant,
) -> None:
    """Test auto password fetch then connect failure."""

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: None},
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is None
    assert result2["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "cannot_connect"


async def test_form_user_discovery_no_devices_found_and_auto_password_fetch(
    hass: HomeAssistant,
) -> None:
    """Test discovery finds no devices and we can auto fetch the password."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"
    result3 = await _choose_link_method(hass, result2, "link")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.config_flow.RoombaPassword",
            _mocked_getpassword,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert result4["title"] == "robot_name"
    assert result4["result"].unique_id == "BLID"
    assert result4["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_user_discovery_no_devices_found_and_password_fetch_fails(
    hass: HomeAssistant,
) -> None:
    """Test discovery finds no devices and password fetch fails."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"
    result3 = await _choose_link_method(hass, result2, "link")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaPassword",
        _mocked_failed_getpassword,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    result4 = await _choose_link_method(hass, result4, "link_manual")
    assert result4["step_id"] == "link_manual"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result5 = await hass.config_entries.flow.async_configure(
            result4["flow_id"],
            {CONF_PASSWORD: "password"},
        )
        await hass.async_block_till_done()

    assert result5["type"] is FlowResultType.CREATE_ENTRY
    assert result5["title"] == "myroomba"
    assert result5["result"].unique_id == "BLID"
    assert result5["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_user_no_devices_password_fetch_fails_cannot_connect(
    hass: HomeAssistant,
) -> None:
    """Test no devices found with password fetch failure."""

    mocked_roomba = _create_mocked_roomba(
        connect=RoombaConnectionError,
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"
    result3 = await _choose_link_method(hass, result2, "link")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaPassword",
        _mocked_failed_getpassword,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    result4 = await _choose_link_method(hass, result4, "link_manual")
    assert result4["step_id"] == "link_manual"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result5 = await hass.config_entries.flow.async_configure(
            result4["flow_id"],
            {CONF_PASSWORD: "password"},
        )
        await hass.async_block_till_done()

    assert result5["type"] is FlowResultType.FORM
    assert result5["errors"] == {"base": "cannot_connect"}
    assert len(mock_setup_entry.mock_calls) == 0

    mocked_roomba.connect.side_effect = None
    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ),
    ):
        result6 = await hass.config_entries.flow.async_configure(
            result5["flow_id"],
            {CONF_PASSWORD: "password"},
        )
        await hass.async_block_till_done()

    assert result6["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("discovery_data", DISCOVERY_DEVICES)
async def test_dhcp_discovery_and_roomba_discovery_finds(
    hass: HomeAssistant,
    discovery_data: tuple[str, DhcpServiceInfo | ZeroconfServiceInfo],
) -> None:
    """Test dhcp discovery when roomba discovery matches device."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )
    source, discovery = discovery_data

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": source},
            data=discovery,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "link_method"
    assert result["description_placeholders"] == {"name": "robot_name"}
    result2 = await _choose_link_method(hass, result, "link")
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "link"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.config_flow.RoombaPassword",
            _mocked_getpassword,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "robot_name"
    assert result3["result"].unique_id == "BLID"
    assert result3["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("discovery_data", DHCP_DISCOVERY_DEVICES_WITHOUT_MATCHING_IP)
async def test_dhcp_discovery_falls_back_to_manual(
    hass: HomeAssistant, discovery_data
) -> None:
    """Test dhcp discovery falls back to manual setup."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=discovery_data,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] is None
    assert result2["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()
    assert result3["type"] is FlowResultType.MENU
    assert result3["step_id"] == "link_method"
    result4 = await _choose_link_method(hass, result3, "link")
    assert result4["type"] is FlowResultType.FORM
    assert result4["step_id"] == "link"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.config_flow.RoombaPassword",
            _mocked_getpassword,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result5 = await hass.config_entries.flow.async_configure(
            result4["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result5["type"] is FlowResultType.CREATE_ENTRY
    assert result5["title"] == "robot_name"
    assert result5["result"].unique_id == "BLID"
    assert result5["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize("discovery_data", DHCP_DISCOVERY_DEVICES_WITHOUT_MATCHING_IP)
async def test_dhcp_discovery_no_devices_falls_back_to_manual(
    hass: HomeAssistant, discovery_data
) -> None:
    """Test dhcp discovery with no devices falls back to manual."""

    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=discovery_data,
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    assert result["step_id"] == "manual"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()
    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"
    result3 = await _choose_link_method(hass, result2, "link")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.config_flow.RoombaPassword",
            _mocked_getpassword,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert result4["title"] == "robot_name"
    assert result4["result"].unique_id == "BLID"
    assert result4["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_dhcp_discovery_with_ignored(hass: HomeAssistant) -> None:
    """Test ignored entries do not break checking for existing entries."""

    config_entry = MockConfigEntry(domain=DOMAIN, data={}, source=SOURCE_IGNORE)
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname="irobot-blid",
            ),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.MENU


async def test_dhcp_discovery_already_configured_host(hass: HomeAssistant) -> None:
    """Test we abort if the host is already configured."""

    config_entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: MOCK_IP})
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname="irobot-blid",
            ),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_dhcp_discovery_already_configured_blid(hass: HomeAssistant) -> None:
    """Test we abort if the blid is already configured."""

    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_BLID: "BLID"}, unique_id="BLID"
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname="irobot-blid",
            ),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_dhcp_discovery_not_irobot(hass: HomeAssistant) -> None:
    """Test we abort if the discovered device is not an irobot device."""

    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_BLID: "BLID"}, unique_id="BLID"
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname="Notirobot-blid",
            ),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_irobot_device"


async def test_dhcp_discovery_partial_hostname(hass: HomeAssistant) -> None:
    """Test we abort flows when we have a partial hostname."""

    blid = "blid"
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        partial(_mocked_discovery, blid=blid),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname=f"irobot-{blid}",
            ),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "link_method"

    blid = "blidthatislonger"
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        partial(_mocked_discovery, blid=blid),
    ):
        result2 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname=f"irobot-{blid}",
            ),
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"

    current_flows = hass.config_entries.flow.async_progress()
    assert len(current_flows) == 1
    assert current_flows[0]["flow_id"] == result2["flow_id"]

    blid = "bl"
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        partial(_mocked_discovery, blid=blid),
    ):
        result3 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname=f"irobot-{blid}",
            ),
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "short_blid"

    current_flows = hass.config_entries.flow.async_progress()
    assert len(current_flows) == 1
    assert current_flows[0]["flow_id"] == result2["flow_id"]


async def test_dhcp_discovery_when_user_flow_in_progress(hass: HomeAssistant) -> None:
    """Test discovery flow when user flow is in progress."""

    # Start a DHCP flow
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    # Start a user flow - unique ID not set
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_DHCP},
            data=DhcpServiceInfo(
                ip=MOCK_IP,
                macaddress="aabbccddeeff",
                hostname="irobot-blidthatislonger",
            ),
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"

    current_flows = hass.config_entries.flow.async_progress()
    assert len(current_flows) == 2


async def test_form_user_missing_name_falls_back_to_default_name(
    hass: HomeAssistant,
) -> None:
    """Test pairing succeeds with default name when telemetry omits name."""
    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"netinfo": {"dhcp": True}}}},
    )

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery",
        _mocked_no_devices_found_discovery,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        await hass.async_block_till_done()

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaDiscovery", _mocked_discovery
    ):
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: MOCK_IP},
        )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.MENU
    assert result2["step_id"] == "link_method"
    result3 = await _choose_link_method(hass, result2, "link")
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "link"

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaPassword",
        _mocked_failed_getpassword,
    ):
        result4 = await hass.config_entries.flow.async_configure(
            result3["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    result4 = await _choose_link_method(hass, result4, "link_manual")
    assert result4["step_id"] == "link_manual"

    with (
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result5 = await hass.config_entries.flow.async_configure(
            result4["flow_id"],
            {CONF_PASSWORD: "password"},
        )
        await hass.async_block_till_done()

    assert result5["type"] is FlowResultType.CREATE_ENTRY
    assert result5["title"] == "Roomba"
    assert result5["result"].unique_id == "BLID"
    assert result5["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "password",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_user_cloud_password(hass: HomeAssistant) -> None:
    """Test retrieving the local password from the iRobot cloud account."""
    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )
    cloud_client = _mocked_cloud_client(
        [SimpleNamespace(robot_id="BLID", local_password="cloud-password")]
    )
    result = await _start_cloud_setup(hass)
    assert result["description_placeholders"] == {"name": "robot_name"}

    with (
        patch(
            "homeassistant.components.roomba.config_flow.RoombaCloudClient",
            return_value=cloud_client,
        ) as mock_cloud_client,
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "myroomba"
    assert result["result"].unique_id == "BLID"
    assert result["data"] == {
        CONF_BLID: "BLID",
        CONF_HOST: MOCK_IP,
        CONF_PASSWORD: "cloud-password",
    }
    assert len(mock_setup_entry.mock_calls) == 1
    mock_cloud_client.assert_called_once_with(
        "user@example.com",
        "account-password",
        country_code="US",
    )


@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(
            RoombaCloudAuthError("Invalid credentials"),
            "invalid_auth",
            id="invalid_auth",
        ),
        pytest.param(
            RoombaCloudConnectionError("Connection failed"),
            "cannot_connect",
            id="cannot_connect",
        ),
    ],
)
async def test_form_user_cloud_password_errors(
    hass: HomeAssistant,
    error: Exception,
    expected_error: str,
) -> None:
    """Test cloud password retrieval errors and recovery."""
    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )
    cloud_client = _mocked_cloud_client([])
    cloud_client.robots.side_effect = error
    result = await _start_cloud_setup(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaCloudClient",
        return_value=cloud_client,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link_cloud"
    assert result["errors"] == {"base": expected_error}

    cloud_client.robots.side_effect = None
    cloud_client.robots.return_value = [
        SimpleNamespace(robot_id="BLID", local_password="cloud-password")
    ]
    with (
        patch(
            "homeassistant.components.roomba.config_flow.RoombaCloudClient",
            return_value=cloud_client,
        ),
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PASSWORD] == "cloud-password"


async def test_form_user_cloud_password_device_not_found(
    hass: HomeAssistant,
) -> None:
    """Test cloud account without the discovered robot."""
    mocked_roomba = _create_mocked_roomba(
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )
    cloud_client = _mocked_cloud_client(
        [SimpleNamespace(robot_id="OTHER", local_password="cloud-password")]
    )
    result = await _start_cloud_setup(hass)

    with patch(
        "homeassistant.components.roomba.config_flow.RoombaCloudClient",
        return_value=cloud_client,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link_cloud"
    assert result["errors"] == {"base": "device_not_found"}

    cloud_client.robots.return_value = [
        SimpleNamespace(robot_id="BLID", local_password="cloud-password")
    ]
    with (
        patch(
            "homeassistant.components.roomba.config_flow.RoombaCloudClient",
            return_value=cloud_client,
        ),
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PASSWORD] == "cloud-password"


async def test_form_user_cloud_password_local_connect_fails(
    hass: HomeAssistant,
) -> None:
    """Test cloud password followed by a local connection failure."""
    mocked_roomba = _create_mocked_roomba(
        connect=RoombaConnectionError,
        connected=True,
        master_state={"state": {"reported": {"name": "myroomba"}}},
    )
    cloud_client = _mocked_cloud_client(
        [SimpleNamespace(robot_id="BLID", local_password="cloud-password")]
    )
    result = await _start_cloud_setup(hass)

    with (
        patch(
            "homeassistant.components.roomba.config_flow.RoombaCloudClient",
            return_value=cloud_client,
        ),
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link_cloud"
    assert result["errors"] == {"base": "cannot_connect"}

    mocked_roomba.connect.side_effect = None
    with (
        patch(
            "homeassistant.components.roomba.config_flow.RoombaCloudClient",
            return_value=cloud_client,
        ),
        patch(
            "homeassistant.components.roomba.RoombaClient",
            return_value=mocked_roomba,
        ),
        patch(
            "homeassistant.components.roomba.async_setup_entry",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "account-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PASSWORD] == "cloud-password"


@pytest.mark.usefixtures("mock_setup_entry", "mock_roomba")
async def test_reconfigure_flow(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring the host."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.168.0.31"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_HOST: "192.168.0.31",
        CONF_BLID: "blid123",
        CONF_PASSWORD: "pass123",
    }


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(RoombaConnectionError, "cannot_connect", id="cannot_connect"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_roomba: AsyncMock,
    side_effect: type[Exception],
    error: str,
) -> None:
    """Test reconfigure flow errors and recovery."""
    mock_config_entry.add_to_hass(hass)
    mock_roomba.connect.side_effect = side_effect

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.168.0.31"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    mock_roomba.connect.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.168.0.31"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "192.168.0.31"
