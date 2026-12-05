"""Tests for the OpenEMS config flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from openems_client.client import EdgeInfo
from openems_client.exceptions import (
    OpenEMSAuthError,
    OpenEMSConnectionError,
    OpenEMSError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.openems.config_flow import CONF_EDGES, CONF_MORE_OPTIONS
from homeassistant.components.openems.const import CONF_EDGE, DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_BASE,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TYPE,
    CONF_URL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import EDGE_ID, ENTRY_DATA, HOST, HOSTNAME, setup_integration

USER_INPUT = {
    CONF_HOST: HOST,
    CONF_USERNAME: "x",
    CONF_PASSWORD: "user",
    CONF_MORE_OPTIONS: {CONF_TYPE: "direct_edge"},
}
WEB_FENECON_INPUT = {
    CONF_USERNAME: "user@example.com",
    CONF_PASSWORD: "password",
    CONF_MORE_OPTIONS: {CONF_TYPE: "web_fenecon"},
}


async def _start_user_flow(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


@pytest.mark.usefixtures("mock_openems_client")
async def test_user_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test creating an entry for a directly connected edge."""
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOSTNAME
    assert result["result"].unique_id == HOSTNAME
    assert result["data"] == ENTRY_DATA
    assert result["options"] == {}
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("method", "error", "errors"),
    [
        pytest.param(
            "connect",
            OpenEMSAuthError("rejected"),
            {CONF_BASE: "invalid_auth"},
            id="login_rejected",
        ),
        pytest.param(
            "connect",
            OpenEMSConnectionError("refused"),
            {CONF_BASE: "cannot_connect"},
            id="unreachable",
        ),
        pytest.param(
            "connect",
            OpenEMSError("internal"),
            {CONF_BASE: "cannot_connect"},
            id="login_error",
        ),
        pytest.param(
            "connect",
            RuntimeError("bug"),
            {CONF_BASE: "unknown"},
            id="login_unexpected",
        ),
        pytest.param(
            "read_edges",
            OpenEMSError("internal"),
            {CONF_BASE: "cannot_read_components"},
            id="edges_error",
        ),
        pytest.param(
            "read_edges",
            RuntimeError("bug"),
            {CONF_BASE: "unknown"},
            id="edges_unexpected",
        ),
        pytest.param(
            "read_edge_hostname",
            OpenEMSError("internal"),
            {CONF_BASE: "cannot_read_components"},
            id="hostname_error",
        ),
        pytest.param(
            "read_edge_hostname",
            RuntimeError("bug"),
            {CONF_BASE: "unknown"},
            id="hostname_unexpected",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_openems_client: MagicMock,
    method: str,
    error: Exception,
    errors: dict[str, str],
) -> None:
    """Errors are shown in the form, the flow recovers after fixing them."""
    result = await _start_user_flow(hass)
    getattr(mock_openems_client, method).side_effect = error

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    getattr(mock_openems_client, method).side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("user_input", "errors"),
    [
        pytest.param(
            {**USER_INPUT, CONF_HOST: " "},
            {CONF_HOST: "host_missing"},
            id="host_missing",
        ),
        pytest.param(
            {
                **USER_INPUT,
                CONF_MORE_OPTIONS: {CONF_TYPE: "custom_url", CONF_URL: "   "},
            },
            {CONF_MORE_OPTIONS: "custom_url_missing"},
            id="url_missing",
        ),
        pytest.param(
            {
                **USER_INPUT,
                CONF_MORE_OPTIONS: {
                    CONF_TYPE: "custom_url",
                    CONF_URL: "http://[invalid",
                },
            },
            {CONF_MORE_OPTIONS: "invalid_url"},
            id="invalid_url",
        ),
        pytest.param(
            {
                **USER_INPUT,
                CONF_MORE_OPTIONS: {CONF_TYPE: "custom_url", CONF_URL: "relative/path"},
            },
            {CONF_MORE_OPTIONS: "url_not_absolute"},
            id="relative_url",
        ),
    ],
)
@pytest.mark.usefixtures("mock_openems_client", "mock_setup_entry")
async def test_user_flow_invalid_input(
    hass: HomeAssistant, user_input: dict[str, Any], errors: dict[str, str]
) -> None:
    """Invalid connection data is rejected, the flow recovers with valid data."""
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("user_input", "collapsed"),
    [
        pytest.param(USER_INPUT, True, id="direct_edge"),
        pytest.param(WEB_FENECON_INPUT, False, id="web_fenecon"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_more_options_collapsed(
    hass: HomeAssistant,
    mock_openems_client: MagicMock,
    user_input: dict[str, Any],
    collapsed: bool,
) -> None:
    """More options start collapsed and stay open for other connection types."""
    result = await _start_user_flow(hass)
    assert result["data_schema"].schema[CONF_MORE_OPTIONS].options == {
        "collapsed": True
    }
    mock_openems_client.connect.side_effect = OpenEMSConnectionError("refused")

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["errors"] == {CONF_BASE: "cannot_connect"}
    assert result["data_schema"].schema[CONF_MORE_OPTIONS].options == {
        "collapsed": collapsed
    }

    mock_openems_client.connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_openems_client", "mock_setup_entry")
async def test_user_flow_strips_host(hass: HomeAssistant) -> None:
    """Spaces around the host are removed before it is stored."""
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: f" {HOST} "}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOSTNAME
    assert result["data"][CONF_HOST] == HOST
    assert result["result"].unique_id == HOSTNAME


@pytest.mark.parametrize(
    ("user_input", "errors"),
    [
        pytest.param(USER_INPUT, {CONF_HOST: "invalid_host"}, id="host"),
        pytest.param(
            {
                **USER_INPUT,
                CONF_MORE_OPTIONS: {
                    CONF_TYPE: "custom_url",
                    CONF_URL: "ws://myserver.example.com:8085/openems-backend-ui",
                },
            },
            {CONF_MORE_OPTIONS: "invalid_url"},
            id="custom_url",
        ),
    ],
)
@pytest.mark.usefixtures("mock_openems_client", "mock_setup_entry")
async def test_user_flow_invalid_host(
    hass: HomeAssistant, user_input: dict[str, Any], errors: dict[str, str]
) -> None:
    """An address the client rejects is shown at the field in use."""
    result = await _start_user_flow(hass)
    with patch(
        "homeassistant.components.openems.config_flow.OpenEMSClient",
        side_effect=ValueError("invalid address"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

    assert result["errors"] == errors

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_without_edges(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """An account without edges cannot be added."""
    result = await _start_user_flow(hass)
    mock_openems_client.read_edges.return_value = []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["errors"] == {CONF_BASE: "no_edges"}

    mock_openems_client.read_edges.return_value = [EdgeInfo(id=EDGE_ID, online=True)]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_openems_client", "mock_setup_entry")
async def test_user_flow_custom_url(hass: HomeAssistant) -> None:
    """A custom URL is stored without the host."""
    url = "ws://myserver.example.com:8085/openems-backend-ui"
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_MORE_OPTIONS: {CONF_TYPE: "custom_url", CONF_URL: url}},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOSTNAME
    assert result["result"].unique_id == HOSTNAME
    assert result["data"] == {
        CONF_USERNAME: "x",
        CONF_PASSWORD: "user",
        CONF_TYPE: "custom_url",
        CONF_URL: url,
        CONF_EDGE: EDGE_ID,
    }


@pytest.mark.parametrize(
    ("hostname", "existing_host", "reason", "placeholders"),
    [
        pytest.param(
            HOSTNAME, "192.0.2.9", "already_configured", None, id="fems_number"
        ),
        pytest.param("openems", HOST, "already_configured", None, id="same_address"),
        pytest.param(
            "openems",
            "192.0.2.9",
            "hostname_in_use",
            {"hostname": "openems", "title": "192.0.2.9"},
            id="other_address",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_openems_client: MagicMock,
    hostname: str,
    existing_host: str,
    reason: str,
    placeholders: dict[str, str] | None,
) -> None:
    """A system cannot be added twice, a hostname at another address gets a hint."""
    MockConfigEntry(
        domain=DOMAIN,
        title=existing_host,
        unique_id=hostname,
        data={**ENTRY_DATA, CONF_HOST: existing_host},
    ).add_to_hass(hass)
    mock_openems_client.read_edge_hostname.return_value = hostname
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert result["description_placeholders"] == placeholders


@pytest.mark.parametrize(
    ("hostname", "existing_type", "reason", "expected_host"),
    [
        pytest.param(HOSTNAME, "direct_edge", "already_configured", HOST, id="fems"),
        pytest.param(
            HOSTNAME,
            "local_fems",
            "already_configured",
            "192.0.2.9",
            id="other_connection_type",
        ),
        pytest.param(
            "openems", "direct_edge", "hostname_in_use", "192.0.2.9", id="plain_openems"
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_known_system_at_new_address(
    hass: HomeAssistant,
    mock_openems_client: MagicMock,
    hostname: str,
    existing_type: str,
    reason: str,
    expected_host: str,
) -> None:
    """A known FEMS takes the new address over, other systems keep theirs."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="192.0.2.9",
        unique_id=hostname,
        data={**ENTRY_DATA, CONF_HOST: "192.0.2.9", CONF_TYPE: existing_type},
    )
    entry.add_to_hass(hass)
    mock_openems_client.read_edge_hostname.return_value = hostname
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data[CONF_HOST] == expected_host


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_multi_edge_flow(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """Accounts with several edges select one of their online edges."""
    mock_openems_client.read_edges.return_value = [
        EdgeInfo(id="0", online=True),
        EdgeInfo(id="1", online=False),
        EdgeInfo(id="2", online=True),
    ]
    mock_openems_client.read_edge_hostname.return_value = HOSTNAME
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "edges"
    edges = next(
        value
        for key, value in result["data_schema"].schema.items()
        if key == CONF_EDGES
    )
    assert edges.config["options"] == ["0", "2"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: "2"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == HOSTNAME
    assert result["result"].unique_id == HOSTNAME
    assert result["data"] == {
        CONF_USERNAME: "user@example.com",
        CONF_PASSWORD: "password",
        CONF_TYPE: "web_fenecon",
        CONF_EDGE: "2",
    }


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_multi_edge_flow_already_configured(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """An edge of the account which is already set up cannot be added again."""
    entry_data = {**WEB_FENECON_INPUT[CONF_MORE_OPTIONS], CONF_EDGE: EDGE_ID}
    entry_data.update(
        {
            key: value
            for key, value in WEB_FENECON_INPUT.items()
            if key != CONF_MORE_OPTIONS
        }
    )
    entry = MockConfigEntry(domain=DOMAIN, unique_id=HOSTNAME, data=entry_data)
    entry.add_to_hass(hass)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: EDGE_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == entry_data


async def test_fems_at_new_address_sets_up_failed_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_openems_client: MagicMock,
) -> None:
    """A FEMS which failed to set up at its old address is set up at the new one."""
    # another FEMS answers at the old address, the known one at the new address
    mock_openems_client.read_edge_hostname.side_effect = [
        "fems99999",
        HOSTNAME,
        HOSTNAME,
    ]
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_HOST: "192.0.2.9"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.0.2.9"
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_fems_at_new_custom_url_takes_edge_over(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """A known FEMS on another backend takes the URL and its edge ID there over."""
    entry_data = {
        CONF_USERNAME: "x",
        CONF_PASSWORD: "user",
        CONF_TYPE: "custom_url",
        CONF_URL: "ws://old.example.com:8085/websocket",
        CONF_EDGE: "0",
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id=HOSTNAME, data=entry_data)
    entry.add_to_hass(hass)
    mock_openems_client.read_edges.return_value = [EdgeInfo(id="5", online=True)]
    mock_openems_client.read_edge_hostname.return_value = HOSTNAME
    new_url = "ws://new.example.com:8085/websocket"
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_USERNAME: "x",
            CONF_PASSWORD: "user",
            CONF_MORE_OPTIONS: {CONF_TYPE: "custom_url", CONF_URL: new_url},
        },
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: "5"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {**entry_data, CONF_URL: new_url, CONF_EDGE: "5"}


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_fems_added_locally_then_through_portal(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """A FEMS has the same unique ID locally and on a portal account with several edges."""
    MockConfigEntry(domain=DOMAIN, unique_id=HOSTNAME, data=ENTRY_DATA).add_to_hass(
        hass
    )
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: EDGE_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_fems_added_through_portal_then_locally(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """A FEMS added through the portal cannot be added locally as well."""
    portal_data = {
        **{
            key: value
            for key, value in WEB_FENECON_INPUT.items()
            if key != CONF_MORE_OPTIONS
        },
        **WEB_FENECON_INPUT[CONF_MORE_OPTIONS],
        CONF_EDGE: EDGE_ID,
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id=HOSTNAME, data=portal_data)
    entry.add_to_hass(hass)
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == portal_data


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_multi_edge_flow_rejected_login(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """A rejected login in the edges step returns to the form with the credentials."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )
    mock_openems_client.connect.side_effect = OpenEMSAuthError("rejected")

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: EDGE_ID}
    )

    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_BASE: "invalid_auth"}

    mock_openems_client.connect.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )
    assert result["step_id"] == "edges"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: EDGE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == HOSTNAME


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.parametrize(
    ("method", "error", "errors"),
    [
        pytest.param(
            "connect",
            OpenEMSConnectionError("unreachable"),
            {CONF_BASE: "cannot_connect"},
            id="unreachable",
        ),
        pytest.param(
            "connect",
            RuntimeError("bug"),
            {CONF_BASE: "unknown"},
            id="login_unexpected",
        ),
        pytest.param(
            "read_edge_hostname",
            OpenEMSError("internal"),
            {CONF_EDGES: "error_processing_edge"},
            id="edge_error",
        ),
        pytest.param(
            "read_edge_hostname",
            RuntimeError("bug"),
            {CONF_BASE: "unknown"},
            id="edge_unexpected",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_multi_edge_flow_errors(
    hass: HomeAssistant,
    mock_openems_client: MagicMock,
    method: str,
    error: Exception,
    errors: dict[str, str],
) -> None:
    """Errors connecting or reading the selected edge are shown, the flow recovers."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )
    getattr(mock_openems_client, method).side_effect = error

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: EDGE_ID}
    )

    assert result["step_id"] == "edges"
    assert result["errors"] == errors

    getattr(mock_openems_client, method).side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: EDGE_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("multi_edge", [True])
@pytest.mark.usefixtures("mock_setup_entry")
async def test_multi_edge_flow_without_online_edges(
    hass: HomeAssistant, mock_openems_client: MagicMock
) -> None:
    """An account without online edges cannot be added."""
    mock_openems_client.read_edges.return_value = [EdgeInfo(id="0", online=False)]
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )

    assert result["errors"] == {CONF_BASE: "no_edges"}

    mock_openems_client.read_edges.return_value = [EdgeInfo(id="0", online=True)]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], WEB_FENECON_INPUT
    )
    assert result["step_id"] == "edges"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EDGES: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == HOSTNAME
