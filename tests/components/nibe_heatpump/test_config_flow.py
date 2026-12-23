"""Test the Nibe Heat Pump config flow."""

from http import HTTPStatus
import re
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from nibe.exceptions import (
    AddressInUseException,
    CoilNotFoundException,
    ReadException,
    ReadSendException,
    WriteException,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant import config_entries
from homeassistant.components.nibe_heatpump import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from . import async_add_entry

MOCK_FLOW_NIBEGW_USERDATA = {
    "model": "F1155",
    "ip_address": "127.0.0.1",
    "listening_port": 9999,
    "remote_read_port": 10000,
    "remote_write_port": 10001,
}


MOCK_FLOW_MODBUS_USERDATA = {
    "model": "S1155",
    "modbus_url": "tcp://127.0.0.1",
    "modbus_unit": 0,
}


MOCK_ENTRY_NIBEGW_DATA = {
    **MOCK_FLOW_NIBEGW_USERDATA,
    "word_swap": True,
    "connection_type": "nibegw",
}

MOCK_ENTRY_MODBUS_DATA = {
    **MOCK_FLOW_MODBUS_USERDATA,
    "model": "F1155",
    "connection_type": "modbus",
}

MOCK_ENTRY_MODBUS_S1155_DATA = {
    **MOCK_FLOW_MODBUS_USERDATA,
    "connection_type": "modbus",
}

NEW_MODBUS_CONNECTION = {"modbus_url": "tcp://127.0.0.2:502", "modbus_unit": 1}

MOCK_ENTRY_MODBUS_S1155_NEW_CONNECTION_DATA = {
    **MOCK_ENTRY_MODBUS_S1155_DATA,
    **NEW_MODBUS_CONNECTION,
}


async def _get_connection_form(
    hass: HomeAssistant, connection_type: str
) -> config_entries.ConfigFlowResult:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": connection_type}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None
    return result


async def test_nibegw_form(
    hass: HomeAssistant, coils: dict[int, Any], mock_setup_entry: Mock
) -> None:
    """Test we get the form."""
    result = await _get_connection_form(hass, "nibegw")

    coils[48852] = 1

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_FLOW_NIBEGW_USERDATA
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "F1155 at 127.0.0.1"
    assert result2["data"] == {
        "model": "F1155",
        "ip_address": "127.0.0.1",
        "listening_port": 9999,
        "remote_read_port": 10000,
        "remote_write_port": 10001,
        "word_swap": True,
        "connection_type": "nibegw",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_modbus_form(
    hass: HomeAssistant, coils: dict[int, Any], mock_setup_entry: Mock
) -> None:
    """Test we get the form."""
    result = await _get_connection_form(hass, "modbus")

    coils[40022] = 1

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_FLOW_MODBUS_USERDATA
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "S1155 at 127.0.0.1"
    assert result2["data"] == {
        "model": "S1155",
        "modbus_url": "tcp://127.0.0.1",
        "modbus_unit": 0,
        "connection_type": "modbus",
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_modbus_invalid_url(
    hass: HomeAssistant, mock_connection_construct: Mock
) -> None:
    """Test we handle invalid auth."""
    result = await _get_connection_form(hass, "modbus")

    mock_connection_construct.side_effect = ValueError()
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**MOCK_FLOW_MODBUS_USERDATA, "modbus_url": "invalid://url"}
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"modbus_url": "url"}

    mock_connection_construct.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_FLOW_MODBUS_USERDATA
    )

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_nibegw_address_inuse(hass: HomeAssistant, mock_connection: Mock) -> None:
    """Test we handle invalid auth."""
    result = await _get_connection_form(hass, "nibegw")

    mock_connection.start = AsyncMock()
    mock_connection.start.side_effect = AddressInUseException()

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_FLOW_NIBEGW_USERDATA
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"listening_port": "address_in_use"}

    mock_connection.start.side_effect = Exception()

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_FLOW_NIBEGW_USERDATA
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    mock_connection.start.side_effect = None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_FLOW_NIBEGW_USERDATA
    )

    assert result2["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("connection_type", "data"),
    [
        ("nibegw", MOCK_FLOW_NIBEGW_USERDATA),
        ("modbus", MOCK_FLOW_MODBUS_USERDATA),
    ],
)
async def test_read_timeout(
    hass: HomeAssistant, mock_connection: Mock, connection_type: str, data: dict
) -> None:
    """Test we handle cannot connect error."""
    result = await _get_connection_form(hass, connection_type)

    mock_connection.verify_connectivity.side_effect = ReadException()

    result2 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "read"}

    mock_connection.verify_connectivity.side_effect = None

    result3 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("connection_type", "data"),
    [
        ("nibegw", MOCK_FLOW_NIBEGW_USERDATA),
        ("modbus", MOCK_FLOW_MODBUS_USERDATA),
    ],
)
async def test_write_timeout(
    hass: HomeAssistant, mock_connection: Mock, connection_type: str, data: dict
) -> None:
    """Test we handle cannot connect error."""
    result = await _get_connection_form(hass, connection_type)

    mock_connection.verify_connectivity.side_effect = WriteException()

    result2 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "write"}

    mock_connection.verify_connectivity.side_effect = None

    result3 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("connection_type", "data"),
    [
        ("nibegw", MOCK_FLOW_NIBEGW_USERDATA),
        ("modbus", MOCK_FLOW_MODBUS_USERDATA),
    ],
)
async def test_unexpected_exception(
    hass: HomeAssistant, mock_connection: Mock, connection_type: str, data: dict
) -> None:
    """Test we handle cannot connect error."""
    result = await _get_connection_form(hass, connection_type)

    mock_connection.verify_connectivity.side_effect = Exception()

    result2 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "unknown"}

    mock_connection.verify_connectivity.side_effect = None

    result3 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("connection_type", "data"),
    [
        ("nibegw", MOCK_FLOW_NIBEGW_USERDATA),
        ("modbus", MOCK_FLOW_MODBUS_USERDATA),
    ],
)
async def test_nibegw_invalid_host(
    hass: HomeAssistant, mock_connection: Mock, connection_type: str, data: dict
) -> None:
    """Test we handle cannot connect error."""
    result = await _get_connection_form(hass, connection_type)

    mock_connection.verify_connectivity.side_effect = ReadSendException()

    result2 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result2["type"] is FlowResultType.FORM
    if connection_type == "nibegw":
        assert result2["errors"] == {"ip_address": "address"}
    else:
        assert result2["errors"] == {"modbus_url": "address"}

    mock_connection.verify_connectivity.side_effect = None

    result3 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("connection_type", "data"),
    [
        ("nibegw", MOCK_FLOW_NIBEGW_USERDATA),
        ("modbus", MOCK_FLOW_MODBUS_USERDATA),
    ],
)
async def test_model_missing_coil(
    hass: HomeAssistant, mock_connection: Mock, connection_type: str, data: dict
) -> None:
    """Test we handle cannot connect error."""
    result = await _get_connection_form(hass, connection_type)

    mock_connection.verify_connectivity.side_effect = CoilNotFoundException()

    result2 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "model"}

    mock_connection.verify_connectivity.side_effect = None

    result3 = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("data", "supported"),
    [
        pytest.param(MOCK_ENTRY_NIBEGW_DATA, True, id="nibegw"),
        pytest.param(MOCK_ENTRY_MODBUS_DATA, False, id="modbus"),
    ],
)
async def test_options_flow_supported(
    hass: HomeAssistant, data: dict[str, Any], supported: bool
) -> None:
    """Test the options flow is only offered for NibeGW connections."""
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    assert entry.supports_options is supported


async def test_options_flow_log_set(hass: HomeAssistant) -> None:
    """Test the options flow links to the LOG.SET of a loaded entry."""
    entry = await async_add_entry(hass, MOCK_ENTRY_NIBEGW_DATA)

    with patch(
        "homeassistant.components.http.auth.async_sign_path", return_value="/signed"
    ) as mock_sign_path:
        result = await hass.config_entries.options.async_init(entry.entry_id)

    assert mock_sign_path.call_args.args[1] == (
        f"/api/nibe_heatpump/{entry.entry_id}/log_set"
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "log_set"
    assert result["description_placeholders"] == {
        "link": '<a href="/signed" target="_blank">LOG.SET</a>',
    }

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_flow_log_set_link(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Test the link from an options flow opened by an admin downloads the LOG.SET."""
    entry = await async_add_entry(hass, MOCK_ENTRY_NIBEGW_DATA)
    assert await async_setup_component(hass, "config", {})

    resp = await (await hass_client()).post(
        "/api/config/config_entries/options/flow", json={"handler": entry.entry_id}
    )
    assert resp.status == HTTPStatus.OK
    link = (await resp.json())["description_placeholders"]["link"]
    url = re.fullmatch(r'<a href="([^"]+)" target="_blank">LOG.SET</a>', link)
    assert url

    resp = await (await hass_client_no_auth()).get(url[1])
    assert resp.status == HTTPStatus.OK


async def test_options_flow_log_set_unavailable(hass: HomeAssistant) -> None:
    """Test the options flow shows the LOG.SET as unavailable when not loaded."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_ENTRY_NIBEGW_DATA)
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "log_set_unavailable"

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("connection_type", "data", "existing_data"),
    [
        (
            "nibegw",
            MOCK_FLOW_NIBEGW_USERDATA,
            {**MOCK_FLOW_NIBEGW_USERDATA, "connection_type": "nibegw"},
        ),
        (
            "modbus",
            MOCK_FLOW_MODBUS_USERDATA,
            {**MOCK_FLOW_MODBUS_USERDATA, "connection_type": "modbus"},
        ),
    ],
)
async def test_already_configured(
    hass: HomeAssistant,
    connection_type: str,
    data: dict[str, Any],
    existing_data: dict[str, Any],
) -> None:
    """Test that the same heat pump can't be set up twice."""
    MockConfigEntry(domain=DOMAIN, data=existing_data).add_to_hass(hass)

    result = await _get_connection_form(hass, connection_type)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("connection_type", "data", "existing_data", "coil"),
    [
        (
            "nibegw",
            MOCK_FLOW_NIBEGW_USERDATA,
            {**MOCK_FLOW_NIBEGW_USERDATA, "connection_type": "nibegw"},
            48852,
        ),
        (
            "modbus",
            MOCK_FLOW_MODBUS_USERDATA,
            {**MOCK_FLOW_MODBUS_USERDATA, "connection_type": "modbus"},
            40022,
        ),
    ],
)
async def test_already_configured_while_connecting(
    hass: HomeAssistant,
    mock_connection: Mock,
    coils: dict[int, Any],
    connection_type: str,
    data: dict[str, Any],
    existing_data: dict[str, Any],
    coil: int,
) -> None:
    """Test that a pump added by another flow during validation isn't added twice."""
    coils[coil] = 1
    result = await _get_connection_form(hass, connection_type)

    async def _added_by_another_flow() -> None:
        MockConfigEntry(domain=DOMAIN, data=existing_data).add_to_hass(hass)

    mock_connection.verify_connectivity = AsyncMock(side_effect=_added_by_another_flow)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure(hass: HomeAssistant, coils: dict[int, Any]) -> None:
    """Test changing the Modbus connection updates the entry and keeps the model."""
    coils[40022] = 1
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_ENTRY_MODBUS_S1155_DATA,
        title="S1155 at 127.0.0.1",
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_modbus"
    assert "model" not in result["data_schema"].schema

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], NEW_MODBUS_CONNECTION
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == MOCK_ENTRY_MODBUS_S1155_NEW_CONNECTION_DATA
    assert entry.title == "S1155 at 127.0.0.1"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(ReadException(), "read", id="read"),
        pytest.param(Exception(), "unknown", id="unknown"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant, mock_connection: Mock, exception: Exception, error: str
) -> None:
    """Test a failed connection shows an error and leaves the entry unchanged."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_ENTRY_MODBUS_S1155_DATA)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    mock_connection.verify_connectivity.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], NEW_MODBUS_CONNECTION
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert entry.data == MOCK_ENTRY_MODBUS_S1155_DATA

    mock_connection.verify_connectivity.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], NEW_MODBUS_CONNECTION
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_already_configured(hass: HomeAssistant) -> None:
    """Test the connection of another entry can't be taken over."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_ENTRY_MODBUS_S1155_DATA)
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_ENTRY_MODBUS_S1155_NEW_CONNECTION_DATA,
    ).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], NEW_MODBUS_CONNECTION
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == MOCK_ENTRY_MODBUS_S1155_DATA


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_already_configured_while_connecting(
    hass: HomeAssistant, mock_connection: Mock
) -> None:
    """Test another entry added with the same connection during validation."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_ENTRY_MODBUS_S1155_DATA)
    entry.add_to_hass(hass)

    async def _added_by_another_flow() -> None:
        MockConfigEntry(
            domain=DOMAIN,
            data=MOCK_ENTRY_MODBUS_S1155_NEW_CONNECTION_DATA,
        ).add_to_hass(hass)

    mock_connection.verify_connectivity = AsyncMock(side_effect=_added_by_another_flow)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], NEW_MODBUS_CONNECTION
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == MOCK_ENTRY_MODBUS_S1155_DATA


async def test_reconfigure_nibegw_unsupported(hass: HomeAssistant) -> None:
    """Test a NibeGW connection can't be reconfigured."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_ENTRY_NIBEGW_DATA)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_nibegw_unsupported"
