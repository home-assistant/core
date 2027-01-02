"""Test the De Lijn config flow."""

from unittest.mock import MagicMock

from pydelijn import (
    DeLijnAuthError,
    DeLijnConnectionError,
    DeLijnError,
    DeLijnNotFoundError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.delijn.const import (
    CONF_NEXT_DEPARTURE,
    CONF_NUMBER_OF_DEPARTURES,
    CONF_STOP_ID,
    CONF_STOP_NUMBER,
    DOMAIN,
    SUBENTRY_TYPE_STOP,
)
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_USER,
    ConfigSubentryData,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_STOP,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from .conftest import API_KEY, OTHER_STOP, STOP, STOP_NUMBER

ERRORS = [
    (DeLijnAuthError, "invalid_auth"),
    (DeLijnConnectionError, "cannot_connect"),
    (DeLijnError, "unknown"),
]

IMPORT_DATA = {
    CONF_API_KEY: API_KEY,
    CONF_NEXT_DEPARTURE: [
        {CONF_STOP_ID: STOP.number, CONF_NUMBER_OF_DEPARTURES: 3},
        {CONF_STOP_ID: OTHER_STOP.number, CONF_NUMBER_OF_DEPARTURES: 5},
    ],
}


async def _init_subentry_flow(
    hass: HomeAssistant, entry: MockConfigEntry
) -> SubentryFlowResult:
    """Start the stop subentry flow of an entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_STOP), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


@pytest.mark.usefixtures("mock_client", "mock_setup_entry")
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test the user flow creates an entry from a valid API key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "De Lijn"
    assert result["data"] == {CONF_API_KEY: API_KEY}
    assert result["result"].subentries == {}


@pytest.mark.parametrize(("exception", "error"), ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    exception: type[DeLijnError],
    error: str,
) -> None:
    """Test the user flow reports key validation errors and recovers."""
    mock_client.get_stops_near.side_effect = exception("failure")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_client.get_stops_near.side_effect = None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_API_KEY: API_KEY}


@pytest.mark.usefixtures("mock_client", "mock_setup_entry")
async def test_user_flow_duplicate_key(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the user flow aborts when the API key is already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_by_stop_number(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test adding a stop by its number."""
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 5}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Brugsepoort (Begijnhoflaan), Gent"
    assert result["data"] == {
        CONF_STOP_NUMBER: STOP_NUMBER,
        CONF_NUMBER_OF_DEPARTURES: 5,
    }
    mock_client.get_stop.assert_awaited_once_with(STOP_NUMBER)
    subentry = next(iter(mock_config_entry.subentries.values()))
    assert subentry.unique_id == STOP_NUMBER


@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_by_name_and_pick(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test searching stops by name and picking one."""
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: "brugsepoort", CONF_NUMBER_OF_DEPARTURES: 4}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick"
    mock_client.search_stops.assert_awaited_once_with("brugsepoort", max_results=10)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Brugsepoort (Begijnhoflaan), Gent"
    assert result["data"] == {
        CONF_STOP_NUMBER: STOP_NUMBER,
        CONF_NUMBER_OF_DEPARTURES: 4,
    }
    mock_client.get_stop.assert_awaited_once_with(STOP_NUMBER)


@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_pick_error(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test an error looking up the picked stop is reported and recovers."""
    mock_client.get_stop.side_effect = [DeLijnConnectionError("failure"), STOP]
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: "brugsepoort", CONF_NUMBER_OF_DEPARTURES: 4}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 4}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_STOP_NUMBER: STOP_NUMBER,
        CONF_NUMBER_OF_DEPARTURES: 4,
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_by_location(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test searching stops near a picked location."""
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_LOCATION: {CONF_LATITUDE: 51.05, CONF_LONGITUDE: 3.72},
            CONF_NUMBER_OF_DEPARTURES: 5,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick"
    mock_client.get_stops_near.assert_awaited_with(51.05, 3.72, max_results=10)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_STOP_NUMBER] == STOP_NUMBER


@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_by_home_location(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test searching stops near the Home Assistant location."""
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NUMBER_OF_DEPARTURES: 5}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick"
    mock_client.get_stops_near.assert_awaited_with(
        hass.config.latitude, hass.config.longitude, max_results=10
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("exception", "error"),
    [(DeLijnNotFoundError, "invalid_stop"), *ERRORS],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    exception: type[DeLijnError],
    error: str,
) -> None:
    """Test lookup errors are reported and the flow recovers."""
    mock_client.get_stop.side_effect = [exception("failure"), STOP]
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 5}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 5}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_no_results(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test a search without results shows an error and recovers."""
    mock_client.search_stops.return_value = []
    result = await _init_subentry_flow(hass, mock_config_entry)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: "nowhere", CONF_NUMBER_OF_DEPARTURES: 5}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_results"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 5}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_client", "mock_setup_entry")
async def test_subentry_duplicate_by_number(
    hass: HomeAssistant, mock_config_entry_with_stop: MockConfigEntry
) -> None:
    """Test adding an already configured stop by number aborts."""
    result = await _init_subentry_flow(hass, mock_config_entry_with_stop)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 5}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_client", "mock_setup_entry")
async def test_subentry_duplicate_by_pick(
    hass: HomeAssistant, mock_config_entry_with_stop: MockConfigEntry
) -> None:
    """Test picking an already configured stop aborts."""
    result = await _init_subentry_flow(hass, mock_config_entry_with_stop)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: "brugsepoort", CONF_NUMBER_OF_DEPARTURES: 5}
    )
    assert result["step_id"] == "pick"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_STOP: STOP_NUMBER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_flow(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test importing a YAML configuration with several stops."""
    mock_client.get_stop.side_effect = [STOP, OTHER_STOP]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "De Lijn"
    assert result["data"] == {CONF_API_KEY: API_KEY}
    subentries = sorted(
        result["result"].subentries.values(), key=lambda entry: entry.unique_id
    )
    assert [
        (
            subentry.subentry_type,
            subentry.title,
            subentry.unique_id,
            dict(subentry.data),
        )
        for subentry in subentries
    ] == [
        (
            SUBENTRY_TYPE_STOP,
            "Brugsepoort (Begijnhoflaan), Gent",
            STOP.number,
            {CONF_STOP_NUMBER: STOP.number, CONF_NUMBER_OF_DEPARTURES: 3},
        ),
        (
            SUBENTRY_TYPE_STOP,
            "Rabot",
            OTHER_STOP.number,
            {CONF_STOP_NUMBER: OTHER_STOP.number, CONF_NUMBER_OF_DEPARTURES: 5},
        ),
    ]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_flow_unknown_stop(
    hass: HomeAssistant, mock_client: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """Test an unknown stop is skipped and reported in a repair issue."""
    mock_client.get_stop.side_effect = [DeLijnNotFoundError("not found"), STOP]

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_API_KEY: API_KEY,
            CONF_NEXT_DEPARTURE: [
                {CONF_STOP_ID: "000000", CONF_NUMBER_OF_DEPARTURES: 5},
                {CONF_STOP_ID: STOP.number, CONF_NUMBER_OF_DEPARTURES: 5},
            ],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [
        subentry.unique_id for subentry in result["result"].subentries.values()
    ] == [STOP.number]
    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_invalid_stop_000000"
    )


@pytest.mark.usefixtures("mock_client", "mock_setup_entry")
async def test_import_flow_duplicate_stop_in_yaml(hass: HomeAssistant) -> None:
    """Test a stop listed twice in the YAML is imported once."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_API_KEY: API_KEY,
            CONF_NEXT_DEPARTURE: [
                {CONF_STOP_ID: STOP.number, CONF_NUMBER_OF_DEPARTURES: 2},
                {CONF_STOP_ID: STOP.number, CONF_NUMBER_OF_DEPARTURES: 4},
            ],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentries = list(result["result"].subentries.values())
    assert len(subentries) == 1
    assert subentries[0].data[CONF_NUMBER_OF_DEPARTURES] == 2


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_flow_stop_on_other_entry(
    hass: HomeAssistant, mock_client: MagicMock, stop_subentry_data: ConfigSubentryData
) -> None:
    """Test a stop configured on another entry is skipped."""
    mock_client.get_stop.side_effect = [STOP, OTHER_STOP]
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "other-key"},
        subentries_data=[stop_subentry_data],
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [
        subentry.unique_id for subentry in result["result"].subentries.values()
    ] == [OTHER_STOP.number]


@pytest.mark.parametrize(("exception", "reason"), ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_flow_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    exception: type[DeLijnError],
    reason: str,
) -> None:
    """Test the import aborts on lookup errors."""
    mock_client.get_stop.side_effect = exception("failure")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("mock_setup_entry")
async def test_import_flow_key_already_configured(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry_with_stop: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the import aborts and reports the stops missing from the entry."""
    mock_config_entry_with_stop.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=IMPORT_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_client.get_stop.assert_not_called()
    assert [
        subentry.unique_id
        for subentry in mock_config_entry_with_stop.subentries.values()
    ] == [STOP.number]
    assert issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_stop_not_imported_{OTHER_STOP.number}"
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_yaml_import_issue_stop_not_imported_{STOP.number}"
        )
        is None
    )
