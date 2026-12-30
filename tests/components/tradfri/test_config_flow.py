"""Test the Tradfri config flow."""

from collections.abc import Generator
from ipaddress import ip_address
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.tradfri import DOMAIN, config_flow
from homeassistant.components.tradfri.const import (
    CONF_GATEWAY_ID,
    CONF_IDENTITY,
    CONF_KEY,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import (
    ATTR_PROPERTIES_ID,
    ZeroconfServiceInfo,
)

from . import GATEWAY_ID, TRADFRI_PATH


@pytest.fixture(name="mock_auth")
def mock_auth_fixture():
    """Mock authenticate."""
    with patch(f"{TRADFRI_PATH}.config_flow.authenticate") as auth:
        yield auth


@pytest.mark.usefixtures("mock_entry_setup")
async def test_already_paired(hass: HomeAssistant) -> None:
    """Test Gateway already paired."""
    with patch(
        f"{TRADFRI_PATH}.config_flow.APIFactory",
        autospec=True,
    ) as mock_lib:
        mock_it = AsyncMock()
        mock_it.generate_psk.return_value = None
        mock_lib.init.return_value = mock_it
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "123.123.123.123", "security_code": "abcd"}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_authenticate"}

    with patch(
        f"{TRADFRI_PATH}.config_flow.APIFactory",
        autospec=True,
    ) as mock_lib:
        mock_it = AsyncMock()
        mock_it.generate_psk.return_value = "abcd-key"
        mock_it.request.return_value.id = "bla"
        mock_lib.init.return_value = mock_it
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "123.123.123.123", "security_code": "abcd"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_connection_successful(
    hass: HomeAssistant, mock_auth, mock_entry_setup
) -> None:
    """Test a successful connection."""
    mock_auth.side_effect = lambda hass, host, code: {"host": host, "gateway_id": "bla"}

    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "123.123.123.123", "security_code": "abcd"}
    )

    assert len(mock_entry_setup.mock_calls) == 1

    # pylint: disable-next=home-assistant-tests-config-flow-unique-id
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {
        "host": "123.123.123.123",
        "gateway_id": "bla",
    }


async def test_user_connection_timeout(
    hass: HomeAssistant, mock_auth: MagicMock, mock_entry_setup: AsyncMock
) -> None:
    """Test a connection timeout."""
    mock_auth.side_effect = config_flow.AuthError("timeout")

    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "127.0.0.1", "security_code": "abcd"}
    )

    assert len(mock_entry_setup.mock_calls) == 0

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "timeout"}

    mock_auth.side_effect = None
    mock_auth.return_value = {"host": "127.0.0.1", "gateway_id": "bla"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "127.0.0.1", "security_code": "abcd"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_connection_bad_key(
    hass: HomeAssistant, mock_auth: MagicMock, mock_entry_setup: AsyncMock
) -> None:
    """Test a connection with bad key."""
    mock_auth.side_effect = config_flow.AuthError("invalid_security_code")

    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "127.0.0.1", "security_code": "abcd"}
    )

    assert len(mock_entry_setup.mock_calls) == 0

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_security_code"}

    mock_auth.side_effect = None
    mock_auth.return_value = {"host": "127.0.0.1", "gateway_id": "bla"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "127.0.0.1", "security_code": "abcd"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_discovery_connection(
    hass: HomeAssistant, mock_auth, mock_entry_setup
) -> None:
    """Test a connection via discovery."""
    mock_auth.side_effect = lambda hass, host, code: {"host": host, "gateway_id": "bla"}

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HOMEKIT},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("123.123.123.123"),
            ip_addresses=[ip_address("123.123.123.123")],
            hostname="mock_hostname",
            name="mock_name",
            port=None,
            properties={ATTR_PROPERTIES_ID: "homekit-id"},
            type="mock_type",
        ),
    )

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"security_code": "abcd"}
    )

    assert len(mock_entry_setup.mock_calls) == 1

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "homekit-id"
    assert result["result"].data == {
        "host": "123.123.123.123",
        "gateway_id": "bla",
    }


async def test_discovery_duplicate_aborted(hass: HomeAssistant) -> None:
    """Test a duplicate discovery host aborts and updates existing entry."""
    entry = MockConfigEntry(
        domain="tradfri", data={"host": "some-host"}, unique_id="homekit-id", version=2
    )
    entry.add_to_hass(hass)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HOMEKIT},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("123.123.123.124"),
            ip_addresses=[ip_address("123.123.123.124")],
            hostname="mock_hostname",
            name="mock_name",
            port=None,
            properties={ATTR_PROPERTIES_ID: "homekit-id"},
            type="mock_type",
        ),
    )

    assert flow["type"] is FlowResultType.ABORT
    assert flow["reason"] == "already_configured"

    assert entry.data["host"] == "123.123.123.124"


async def test_duplicate_discovery(
    hass: HomeAssistant, mock_auth, mock_entry_setup
) -> None:
    """Test a duplicate discovery in progress is ignored."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HOMEKIT},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("123.123.123.123"),
            ip_addresses=[ip_address("123.123.123.123")],
            hostname="mock_hostname",
            name="mock_name",
            port=None,
            properties={ATTR_PROPERTIES_ID: "homekit-id"},
            type="mock_type",
        ),
    )

    assert result["type"] is FlowResultType.FORM

    result2 = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HOMEKIT},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("123.123.123.123"),
            ip_addresses=[ip_address("123.123.123.123")],
            hostname="mock_hostname",
            name="mock_name",
            port=None,
            properties={ATTR_PROPERTIES_ID: "homekit-id"},
            type="mock_type",
        ),
    )

    assert result2["type"] is FlowResultType.ABORT


async def test_discovery_updates_unique_id(hass: HomeAssistant) -> None:
    """Test a duplicate discovery host aborts and updates existing entry."""
    entry = MockConfigEntry(
        domain="tradfri",
        data={"host": "123.123.123.123"},
    )
    entry.add_to_hass(hass)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_HOMEKIT},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("123.123.123.123"),
            ip_addresses=[ip_address("123.123.123.123")],
            hostname="mock_hostname",
            name="mock_name",
            port=None,
            properties={ATTR_PROPERTIES_ID: "homekit-id"},
            type="mock_type",
        ),
    )

    assert flow["type"] is FlowResultType.ABORT
    assert flow["reason"] == "already_configured"

    assert entry.unique_id == "homekit-id"


@pytest.fixture(name="mock_gateway_info")
def mock_gateway_info_fixture() -> Generator[AsyncMock]:
    """Mock get_gateway_info."""
    with patch(
        f"{TRADFRI_PATH}.config_flow.get_gateway_info",
        return_value={CONF_GATEWAY_ID: GATEWAY_ID},
    ) as gateway_info:
        yield gateway_info


@pytest.fixture(name="mock_config_entry")
def mock_config_entry_fixture() -> MockConfigEntry:
    """Return a Tradfri config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={
            CONF_HOST: "123.123.123.123",
            CONF_IDENTITY: "mock-identity",
            CONF_KEY: "mock-key",
            CONF_GATEWAY_ID: GATEWAY_ID,
        },
    )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_reconfigure(
    hass: HomeAssistant,
    mock_gateway_info: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test changing the host of the gateway."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "123.123.123.124"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        CONF_HOST: "123.123.123.124",
        CONF_IDENTITY: "mock-identity",
        CONF_KEY: "mock-key",
        CONF_GATEWAY_ID: GATEWAY_ID,
    }
    mock_gateway_info.assert_awaited_once_with(
        hass, "123.123.123.124", "mock-identity", "mock-key"
    )


@pytest.mark.usefixtures("mock_entry_setup")
async def test_reconfigure_cannot_connect(
    hass: HomeAssistant,
    mock_gateway_info: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure shows an error and can recover."""
    mock_config_entry.add_to_hass(hass)
    mock_gateway_info.side_effect = config_flow.AuthError("cannot_connect")

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "123.123.123.124"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}

    mock_gateway_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "123.123.123.124"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "123.123.123.124"


@pytest.mark.usefixtures("mock_entry_setup")
async def test_reconfigure_wrong_gateway(
    hass: HomeAssistant,
    mock_gateway_info: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfiguring to a different gateway aborts."""
    mock_config_entry.add_to_hass(hass)
    mock_gateway_info.return_value = {CONF_GATEWAY_ID: "other-gateway"}

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "123.123.123.124"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_gateway"
    assert mock_config_entry.data[CONF_HOST] == "123.123.123.123"
