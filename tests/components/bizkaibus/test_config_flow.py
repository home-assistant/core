"""Tests for the Bizkaibus config flow."""

from operator import attrgetter
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from bizkaibus import (
    BizkaibusConnectionError,
    BizkaibusLanguages,
    BizkaibusParseError,
    BizkaibusStopNotFoundError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bizkaibus.const import (
    CONF_LINE_IDS,
    CONF_LINES,
    CONF_STOP_ID,
    DOMAIN,
    OLD_CONF_ROUTE_ID,
    OLD_CONF_STOP_ID,
)
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import LINES, STOP_ID

CREATE = "create"
TEST_CONNECTION = "create.return_value.test_connection"
GET_LINES = "create.return_value.get_lines_on_stop"
GET_TIMETABLE = "create.return_value.get_timetable"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow(
    hass: HomeAssistant, mock_bizkaibus_api_class: MagicMock
) -> None:
    """Test the full user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: STOP_ID}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "lines"
    assert CONF_LINE_IDS in result["data_schema"].schema

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LINE_IDS: ["A", "B"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "1234 Central Station"
    assert result["result"].unique_id == STOP_ID
    assert result["data"] == {CONF_STOP_ID: STOP_ID}
    assert result["options"] == {CONF_LINE_IDS: ["A", "B"], CONF_LINES: LINES}
    mock_bizkaibus_api_class.create.assert_awaited_once_with(
        BizkaibusLanguages.ES,
        STOP_ID,
        session=async_get_clientsession(hass),
    )


@pytest.mark.parametrize(
    ("timetable", "title"),
    [
        pytest.param(None, "Bizkaibus 1234", id="no-timetable"),
        pytest.param(
            SimpleNamespace(id="stop_1234", name=None),
            "1234 stop_1234",
            id="no-stop-name",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_title_fallback(
    hass: HomeAssistant,
    mock_bizkaibus_api: MagicMock,
    timetable: SimpleNamespace | None,
    title: str,
) -> None:
    """Test the entry title when the stop name is unavailable."""
    mock_bizkaibus_api.get_timetable.return_value = timetable

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: STOP_ID}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LINE_IDS: ["A"]}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == title
    assert result["result"].unique_id == STOP_ID


@pytest.mark.parametrize(
    ("target", "side_effect", "errors"),
    [
        pytest.param(
            CREATE,
            BizkaibusStopNotFoundError(STOP_ID),
            {CONF_STOP_ID: "stop_not_found"},
            id="stop-not-found",
        ),
        pytest.param(
            CREATE,
            BizkaibusConnectionError(),
            {"base": "cannot_connect"},
            id="create-connection-error",
        ),
        pytest.param(
            CREATE,
            BizkaibusParseError(),
            {"base": "api_parse_error"},
            id="create-parse-error",
        ),
        pytest.param(
            TEST_CONNECTION,
            [False],
            {"base": "cannot_connect"},
            id="lines-offline",
        ),
        pytest.param(
            TEST_CONNECTION,
            BizkaibusConnectionError(),
            {"base": "cannot_connect"},
            id="lines-test-connection-error",
        ),
        pytest.param(
            GET_LINES,
            BizkaibusConnectionError(),
            {"base": "cannot_connect"},
            id="lines-connection-error",
        ),
        pytest.param(
            GET_LINES,
            BizkaibusParseError(),
            {"base": "api_parse_error"},
            id="lines-parse-error",
        ),
        pytest.param(
            GET_LINES,
            [[]],
            {"base": "no_lines"},
            id="no-lines",
        ),
        pytest.param(
            TEST_CONNECTION,
            [True, False],
            {"base": "cannot_connect"},
            id="title-offline",
        ),
        pytest.param(
            TEST_CONNECTION,
            [True, BizkaibusConnectionError()],
            {"base": "cannot_connect"},
            id="title-test-connection-error",
        ),
        pytest.param(
            GET_TIMETABLE,
            BizkaibusConnectionError(),
            {"base": "cannot_connect"},
            id="title-connection-error",
        ),
        pytest.param(
            GET_TIMETABLE,
            BizkaibusParseError(),
            {"base": "api_parse_error"},
            id="title-parse-error",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_bizkaibus_api_class: MagicMock,
    target: str,
    side_effect: Exception | list[Any],
    errors: dict[str, str],
) -> None:
    """Test the user flow shows API errors and recovers from them."""
    mock_method = attrgetter(target)(mock_bizkaibus_api_class)
    mock_method.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: STOP_ID}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == errors

    mock_method.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: STOP_ID}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "lines"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LINE_IDS: ["A"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_bizkaibus_api", "mock_setup_entry")
async def test_user_flow_invalid_stop_id(hass: HomeAssistant) -> None:
    """Test the user flow rejects a stop ID that is not 4 digits."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: "123"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STOP_ID: "invalid_stop_id"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: STOP_ID}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LINE_IDS: ["A"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_user_flow_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a stop can only be configured once."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_STOP_ID: STOP_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("data", "line_ids"),
    [
        pytest.param(
            {OLD_CONF_STOP_ID: STOP_ID, OLD_CONF_ROUTE_ID: "A"}, ["A"], id="yaml"
        ),
        pytest.param({CONF_STOP_ID: STOP_ID, CONF_LINE_IDS: "A"}, ["A"], id="string"),
        pytest.param(
            {CONF_STOP_ID: STOP_ID, CONF_LINE_IDS: " A, B "},
            ["A", "B"],
            id="comma-separated",
        ),
        pytest.param(
            {CONF_STOP_ID: STOP_ID, CONF_LINE_IDS: ["A", "UNKNOWN"]},
            ["A"],
            id="unknown-line",
        ),
    ],
)
@pytest.mark.usefixtures("mock_bizkaibus_api", "mock_setup_entry")
async def test_import_flow(
    hass: HomeAssistant, data: dict[str, Any], line_ids: list[str]
) -> None:
    """Test importing a stop creates a config entry with the known lines."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=data
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "1234 Central Station"
    assert result["result"].unique_id == STOP_ID
    assert result["data"] == {CONF_STOP_ID: STOP_ID}
    assert result["options"] == {
        CONF_LINE_IDS: line_ids,
        CONF_LINES: {line_id: LINES[line_id] for line_id in line_ids},
    }


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        pytest.param({}, "invalid_stop_id", id="no-stop"),
        pytest.param({CONF_STOP_ID: STOP_ID}, "invalid_line_id", id="no-lines"),
        pytest.param(
            {OLD_CONF_STOP_ID: STOP_ID, OLD_CONF_ROUTE_ID: "UNKNOWN"},
            "invalid_line_id",
            id="unknown-line",
        ),
    ],
)
@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_import_flow_invalid_config(
    hass: HomeAssistant, data: dict[str, Any], reason: str
) -> None:
    """Test importing an invalid configuration aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=data
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("target", "side_effect", "reason"),
    [
        pytest.param(
            CREATE,
            BizkaibusStopNotFoundError(STOP_ID),
            "stop_not_found",
            id="stop-not-found",
        ),
        pytest.param(
            CREATE,
            BizkaibusConnectionError(),
            "cannot_connect",
            id="create-connection-error",
        ),
        pytest.param(
            CREATE, BizkaibusParseError(), "api_parse_error", id="create-parse-error"
        ),
        pytest.param(TEST_CONNECTION, [False], "cannot_connect", id="lines-offline"),
        pytest.param(
            GET_LINES, BizkaibusParseError(), "api_parse_error", id="lines-parse-error"
        ),
        pytest.param(GET_LINES, [[]], "no_lines", id="no-lines"),
        pytest.param(
            TEST_CONNECTION, [True, False], "cannot_connect", id="title-offline"
        ),
        pytest.param(
            GET_TIMETABLE,
            BizkaibusParseError(),
            "api_parse_error",
            id="title-parse-error",
        ),
    ],
)
async def test_import_flow_errors(
    hass: HomeAssistant,
    mock_bizkaibus_api_class: MagicMock,
    target: str,
    side_effect: Exception | list[Any],
    reason: str,
) -> None:
    """Test importing a stop aborts on API errors."""
    attrgetter(target)(mock_bizkaibus_api_class).side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={OLD_CONF_STOP_ID: STOP_ID, OLD_CONF_ROUTE_ID: "A"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_import_flow_adds_line_to_existing_stop(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test importing a new line adds it to the existing stop."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={CONF_LINE_IDS: ["A"], CONF_LINES: {"A": "Route A"}},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={OLD_CONF_STOP_ID: STOP_ID, OLD_CONF_ROUTE_ID: "B"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "import_updated"
    assert mock_config_entry.options == {
        CONF_LINE_IDS: ["A", "B"],
        CONF_LINES: LINES,
    }


async def test_import_flow_existing_line_offline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bizkaibus_api_class: MagicMock,
) -> None:
    """Test re-importing a configured line does not need Bizkaibus."""
    mock_config_entry.add_to_hass(hass)
    mock_bizkaibus_api_class.create.side_effect = BizkaibusConnectionError()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={OLD_CONF_STOP_ID: STOP_ID, OLD_CONF_ROUTE_ID: "A"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_bizkaibus_api_class.create.assert_not_awaited()


@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_import_flow_existing_and_unknown_lines(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test importing a configured line with a line the stop does not have."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_STOP_ID: STOP_ID, CONF_LINE_IDS: ["A", "UNKNOWN"]},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.options[CONF_LINE_IDS] == ["A", "B"]
