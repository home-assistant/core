"""Tests for the KEBA charging station config flow."""

from collections.abc import Generator
import errno
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from keba_kecontact.keba_protocol import KebaProtocol
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.keba.const import DOMAIN, KebaService
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData, UnknownFlow

from .conftest import HOST, SERIAL, async_seconds_until_poll, async_settle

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


NEW_OPTIONS = {
    "rfid": "CAFE0001",
    "refresh_interval": 30,
    "failsafe": True,
    "failsafe_timeout": 120,
    "failsafe_fallback": 8,
    "failsafe_persist": True,
}


def _suggested_values(result: dict[str, Any]) -> dict[str, Any]:
    """Return the values an options form is filled with."""
    return {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
    }


async def test_options_flow(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test changed options are stored and applied by a reload."""
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    # An entry set up from the UI has no options yet: the form shows the defaults.
    assert _suggested_values(result) == {
        "rfid": "00845500",
        "refresh_interval": 5,
        "failsafe": False,
        "failsafe_timeout": 30,
        "failsafe_fallback": 6,
        "failsafe_persist": 0,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], NEW_OPTIONS
    )
    await async_settle(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Persist is stored as 0 or 1, as the YAML import stores it.
    assert mock_config_entry.options == {**NEW_OPTIONS, "failsafe_persist": 1}
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # Reloaded: the first connection is closed, and the new settings are in use.
    assert setup_keba.open_transports_at_setup == [0, 0]
    assert setup_keba.set_failsafe.await_args_list[-1].args == (120, 8, 1)
    assert [type(arg) for arg in setup_keba.set_failsafe.await_args_list[-1].args] == [
        int,
        int,
        int,
    ]
    assert await async_seconds_until_poll(hass, freezer, setup_keba) == 30
    await hass.services.async_call(DOMAIN, KebaService.AUTHORIZE, blocking=True)
    setup_keba.start.assert_awaited_once_with("CAFE0001")


@pytest.mark.parametrize("keba_options", [YAML_OPTIONS])
async def test_options_flow_shows_imported_options(
    hass: HomeAssistant, setup_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test the form shows what the YAML import stored, and saving it changes nothing."""
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert _suggested_values(result) == YAML_OPTIONS

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**YAML_OPTIONS, "failsafe_persist": True}
    )
    await async_settle(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == YAML_OPTIONS
    # Nothing changed, so the entry was not reloaded.
    assert len(setup_keba.transports) == 1
    setup_keba.set_failsafe.assert_awaited_once_with(60, 10, 1)


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"rfid": "NOT-HEX"}, {"rfid": "invalid_rfid"}),
        ({"rfid": ""}, {"rfid": "invalid_rfid"}),
        ({"rfid": "0123456789ABCDEF0"}, {"rfid": "invalid_rfid"}),
        ({"failsafe_fallback": 3}, {"failsafe_fallback": "invalid_fallback"}),
        (
            {"rfid": "xyz", "failsafe_fallback": 5},
            {"rfid": "invalid_rfid", "failsafe_fallback": "invalid_fallback"},
        ),
    ],
)
async def test_options_flow_invalid_value(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    change: dict[str, Any],
    errors: dict[str, str],
) -> None:
    """Test a value the library would refuse shows an error, and can be corrected."""
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**NEW_OPTIONS, **change}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    # The form keeps what was entered.
    assert _suggested_values(result) == {**NEW_OPTIONS, **change}
    assert mock_config_entry.options == {}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], NEW_OPTIONS
    )
    await async_settle(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {**NEW_OPTIONS, "failsafe_persist": 1}


@pytest.mark.parametrize(
    "change",
    [
        {"refresh_interval": 4},
        {"refresh_interval": 601},
        {"failsafe_timeout": 9},
        {"failsafe_timeout": 601},
        {"failsafe_fallback": 64},
        {"failsafe_fallback": -1},
    ],
)
async def test_options_flow_out_of_range(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    mock_config_entry: MockConfigEntry,
    change: dict[str, Any],
) -> None:
    """Test a number outside its range is refused by the form."""
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {**NEW_OPTIONS, **change}
        )

    assert mock_config_entry.options == {}


@pytest.mark.parametrize(
    "keba_options", [{"failsafe": True, "failsafe_timeout": 5, "failsafe_persist": 3}]
)
async def test_options_flow_imported_out_of_range(
    hass: HomeAssistant, setup_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test options the YAML import took over unchecked can be opened and corrected."""
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert _suggested_values(result)["failsafe_timeout"] == 5

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], NEW_OPTIONS
    )
    await async_settle(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {**NEW_OPTIONS, "failsafe_persist": 1}
    assert setup_keba.set_failsafe.await_args_list[-1].args == (120, 8, 1)
