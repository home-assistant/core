"""Tests for the KEBA charging station config flow."""

from collections.abc import Generator
import errno
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from keba_kecontact.keba_protocol import KebaProtocol
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.keba.const import DOMAIN
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow

from .conftest import HOST, SERIAL, async_settle

YAML_OPTIONS = {
    "rfid": "1234ABCD",
    "failsafe": True,
    "failsafe_timeout": 60,
    "failsafe_fallback": 10,
    "failsafe_persist": 1,
    "refresh_interval": 30,
}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.keba.async_setup_entry", return_value=None
    ) as setup_entry:
        yield setup_entry


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow(hass: HomeAssistant, mock_keba: MagicMock) -> None:
    """Test the user flow creates an entry named after the station."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KEBA P30"
    assert result["data"] == {CONF_HOST: HOST}
    assert result["options"] == {}
    assert result["result"].unique_id == SERIAL


async def test_user_flow_releases_the_udp_port(
    hass: HomeAssistant, mock_keba: MagicMock
) -> None:
    """Test the flow closes its connection before the entry binds the port again."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    await async_settle(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["result"].state is ConfigEntryState.LOADED
    # The flow's connection and the entry's: neither found the port in use.
    assert mock_keba.open_transports_at_setup == [0, 0]
    flow_transport, entry_transport = mock_keba.transports
    flow_transport.close.assert_called_once_with()
    entry_transport.close.assert_not_called()


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ConnectionError("no reply"), "cannot_connect"),
        (OSError(errno.EADDRINUSE, "Address in use"), "cannot_connect"),
        (socket.gaierror(socket.EAI_NONAME, "Name does not resolve"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_user_flow_error_and_recovery(
    hass: HomeAssistant, mock_keba: MagicMock, error: Exception, reason: str
) -> None:
    """Test a station that does not answer shows an error, and a retry can succeed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    mock_keba.setup_error = error

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}
    # The library binds the UDP port before it fails; the port must be free again.
    mock_keba.transports[0].close.assert_called_once_with()

    mock_keba.setup_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_keba.open_transports_at_setup == [0, 0]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_without_serial(
    hass: HomeAssistant, mock_keba: MagicMock, keba_data: dict[str, Any]
) -> None:
    """Test a station that reports no serial number cannot be set up."""
    del keba_data["Serial"]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    mock_keba.transports[0].close.assert_called_once_with()

    keba_data["Serial"] = SERIAL
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_ignores_reports_of_an_earlier_connection(
    hass: HomeAssistant, mock_keba: MagicMock
) -> None:
    """Test the library's shared report store is empty when a host is checked.

    keba-kecontact 1.3.0 keeps the reports in a class attribute, and takes a
    product name found there for a reply from the host it is connecting to.
    """
    KebaProtocol.data.update({"Product": "KEBA P30", "Serial": "87654321"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )

    assert mock_keba.stale_data_at_setup == [{}]
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_second_user_flow_ends_with_the_first(
    hass: HomeAssistant, mock_keba: MagicMock
) -> None:
    """Test a flow that was open while another one set up the station is gone."""
    first = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    second = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        first["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL

    with pytest.raises(UnknownFlow):
        await hass.config_entries.flow.async_configure(
            second["flow_id"], {CONF_HOST: "192.0.2.11"}
        )

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    # Only the first flow connected, and it closed its connection.
    assert len(mock_keba.transports) == 1
    mock_keba.transports[0].close.assert_called_once_with()


@pytest.mark.usefixtures("mock_setup_entry", "mock_keba")
@pytest.mark.parametrize("source", [SOURCE_USER, SOURCE_IMPORT])
async def test_single_station_only(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, source: str
) -> None:
    """Test no second station can be added: 1.3.0 binds the UDP port per station."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data={CONF_HOST: "192.0.2.11"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize("host", [HOST, "p30.home.arpa"])
async def test_import_flow(
    hass: HomeAssistant, mock_keba: MagicMock, host: str
) -> None:
    """Test the import keeps the host as configured, and the other keys as options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_HOST: host, **YAML_OPTIONS},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "KEBA P30"
    assert result["data"] == {CONF_HOST: host}
    assert result["options"] == YAML_OPTIONS
    assert result["result"].unique_id == SERIAL
    mock_keba.transports[0].close.assert_called_once_with()


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ConnectionError("no reply"), "cannot_connect"),
        (socket.gaierror(socket.EAI_NONAME, "Name does not resolve"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_import_flow_error(
    hass: HomeAssistant, mock_keba: MagicMock, error: Exception, reason: str
) -> None:
    """Test the import aborts when the station does not answer."""
    mock_keba.setup_error = error

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data={CONF_HOST: HOST}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)
    mock_keba.transports[0].close.assert_called_once_with()
