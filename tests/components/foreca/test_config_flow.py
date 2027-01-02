"""Test the Foreca config flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from pyforeca import (
    ForecaAuthError,
    ForecaConnectionError,
    ForecaProductUnavailableError,
    Location,
    Observation,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.foreca.const import (
    CONF_STATION,
    CONF_TRACK_HOME,
    DOMAIN,
    HOME_UNIQUE_ID,
    STATION_CHOICES,
    SUBENTRY_TYPE_LOCATION,
)
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigSubentryData,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import init_integration

USER_INPUT = {CONF_API_KEY: "test-key"}
LOCATION_INPUT = {CONF_LOCATION: {CONF_LATITUDE: 60.17, CONF_LONGITUDE: 24.94}}
SECOND_LOCATION_INPUT = {CONF_LOCATION: {CONF_LATITUDE: 48.86, CONF_LONGITUDE: 2.35}}
SUBENTRY_ID = "01JZ4Q1F0RECALOCATION000001"
HELSINKI = {CONF_LATITUDE: 60.17, CONF_LONGITUDE: 24.94}
STATION = "sensor.helsinki_observation_station"


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_full_flow(hass: HomeAssistant) -> None:
    """Test the API key is all the entry needs."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["description_placeholders"] == {
        "signup_url": "https://business.foreca.com/weather-api/free-weather-api"
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Foreca Weather"
    assert result["data"] == {CONF_API_KEY: "test-key"}
    # A new entry starts with the Home Assistant home location, so setting the
    # integration up produces a weather entity without a second step.
    assert [subentry["data"] for subentry in result["subentries"]] == [
        {CONF_LATITUDE: hass.config.latitude, CONF_LONGITUDE: hass.config.longitude}
    ]


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ForecaAuthError, "invalid_auth"),
        (ForecaProductUnavailableError, "invalid_auth"),
        (ForecaConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_errors_then_recovers(
    hass: HomeAssistant,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test a bad key keeps the form open, then succeeds once it is fixed."""
    mock_foreca_client.location_info.side_effect = exception
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_foreca_client.location_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_foreca_client")
async def test_add_second_location(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a second location is added to the same entry as a subentry."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_LOCATION),
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], SECOND_LOCATION_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Helsinki"
    assert result["data"] == {CONF_LATITUDE: 48.86, CONF_LONGITUDE: 2.35}


@pytest.mark.usefixtures("mock_foreca_client")
async def test_duplicate_location_aborts(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test adding a location that is already configured aborts."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_LOCATION),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], LOCATION_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ForecaAuthError, "invalid_auth"),
        (ForecaProductUnavailableError, "invalid_auth"),
        (ForecaConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_subentry_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test a location the API cannot serve keeps the form open, then succeeds."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.location_info.side_effect = exception

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_LOCATION),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], SECOND_LOCATION_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_foreca_client.location_info.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], SECOND_LOCATION_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_entry_title_falls_back_without_location_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the subentry title falls back when the API returns no name."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.location_info = AsyncMock(
        return_value=type("L", (), {"name": None})()
    )

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_LOCATION),
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], SECOND_LOCATION_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Foreca Weather"


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_duplicate_api_key_aborts(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the same API key cannot be set up twice."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a new API key replaces the rejected one."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_API_KEY: "new-key"}
    mock_foreca_client.current.assert_awaited_once()
    mock_setup_entry.assert_awaited_once()


async def test_reauth_entry_with_setup_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test reauth sets up an entry that failed with the new API key."""
    mock_foreca_client.current.side_effect = ForecaAuthError
    await init_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_foreca_client.current.side_effect = None

    result = await mock_config_entry.start_reauth_flow(hass)
    with patch(
        "homeassistant.components.foreca.ForecaApiClient",
        return_value=mock_foreca_client,
    ) as client_cls:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert client_cls.call_args.args[0] == "new-key"


@pytest.mark.parametrize("api_key", ["new-key", "test-key"], ids=["new", "same"])
async def test_reauth_loaded_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    api_key: str,
) -> None:
    """Test reauth reloads an entry that is loaded with its update listener."""
    await init_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_foreca_client.current.reset_mock()

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: api_key}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_API_KEY: api_key}
    assert mock_config_entry.state is ConfigEntryState.LOADED
    # One call checks the key, the others come from the reloaded coordinators
    assert mock_foreca_client.current.await_count > 1


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ForecaAuthError, "invalid_auth"),
        (ForecaProductUnavailableError, "invalid_auth"),
        (ForecaConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_errors_then_recovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test a bad key keeps the reauth form open, then succeeds once it is fixed."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.location_info.side_effect = exception

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_foreca_client.location_info.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {CONF_API_KEY: "new-key"}


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_reauth_key_of_other_entry_aborts(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reauth cannot take the API key of another entry."""
    mock_config_entry.add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: "other-key"}).add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "other-key"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data == {CONF_API_KEY: "test-key"}


def _station_field(result: SubentryFlowResult) -> tuple[Any, list[dict[str, str]]]:
    """Return the suggested station and the station options of the form."""
    for key, field in result["data_schema"].schema.items():
        if key == CONF_STATION:
            return key.description["suggested_value"], field.config["options"]
    raise AssertionError("The form has no station field")


def _entry_with(*locations: ConfigSubentryData) -> MockConfigEntry:
    """Return a config entry with the given locations."""
    return MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: "test-key"}, subentries_data=locations
    )


def _home_location(title: str = "Home") -> ConfigSubentryData:
    """Return a location that follows the home location."""
    return ConfigSubentryData(
        data={CONF_TRACK_HOME: True},
        subentry_id="home",
        subentry_type=SUBENTRY_TYPE_LOCATION,
        title=title,
        unique_id=HOME_UNIQUE_ID,
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_lists_the_stations(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the form offers the stations reporting near the location."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _station_field(result) == (
        "nearest",
        [
            {"value": "nearest", "label": "Nearest station"},
            {"value": "Helsinki Kaisaniemi", "label": "Helsinki Kaisaniemi (1 km N)"},
            {"value": "Helsinki Kumpula", "label": "Helsinki Kumpula (4 km N)"},
            {"value": "Espoo Tapiola", "label": "Espoo Tapiola (8 km W)"},
        ],
    )
    mock_foreca_client.observations_latest.assert_awaited_once_with(
        "24.94,60.17", stations=STATION_CHOICES
    )


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_reconfigure_station(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test choosing a station, then going back to the nearest one."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "Helsinki Kumpula"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[SUBENTRY_ID]
    assert subentry.data == {**HELSINKI, CONF_STATION: "Helsinki Kumpula"}
    assert (subentry.title, subentry.unique_id) == ("Helsinki", "60.17-24.94")

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)
    assert _station_field(result)[0] == "Helsinki Kumpula"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "nearest"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[SUBENTRY_ID].data == HELSINKI


@pytest.mark.usefixtures("mock_foreca_client")
async def test_reconfigure_station_reloads_the_sensors(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the sensors read the chosen station once the flow has finished."""
    await init_integration(hass, mock_config_entry)
    assert hass.states.get(STATION).state == "Helsinki Kaisaniemi"

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "Espoo Tapiola"}
    )
    await hass.async_block_till_done()

    assert hass.states.get(STATION).state == "Espoo Tapiola"


@pytest.mark.parametrize(
    "location_data", [{**HELSINKI, CONF_STATION: "Helsinki Malmi"}]
)
@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_reconfigure_keeps_a_station_that_stopped_reporting(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test opening the form does not drop a chosen station the API left out."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)

    suggested, options = _station_field(result)
    assert suggested == "Helsinki Malmi"
    assert options[-1] == {"value": "Helsinki Malmi", "label": "Helsinki Malmi"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_station_without_a_distance(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test a station is listed by name alone when the API gives no distance."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.observations_latest.return_value = [
        Observation(station="Helsinki Kumpula"),
        Observation(distance="9 km S"),
    ]

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)

    assert _station_field(result)[1] == [
        {"value": "nearest", "label": "Nearest station"},
        {"value": "Helsinki Kumpula", "label": "Helsinki Kumpula"},
    ]


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_aborts_with_a_rejected_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the flow ends when the API rejects the key."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.observations_latest.side_effect = ForecaAuthError

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_auth"
    assert mock_config_entry.subentries[SUBENTRY_ID].data == HELSINKI


@pytest.mark.parametrize(
    "location_data", [{**HELSINKI, CONF_STATION: "Helsinki Malmi"}]
)
@pytest.mark.parametrize(
    "exception", [ForecaConnectionError, ForecaProductUnavailableError]
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_follow_home_without_the_stations(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
) -> None:
    """Test a location can follow home when the stations cannot be fetched."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.observations_latest.side_effect = exception

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STATION: "stations_unavailable"}
    assert _station_field(result) == (
        "Helsinki Malmi",
        [
            {"value": "nearest", "label": "Nearest station"},
            {"value": "Helsinki Malmi", "label": "Helsinki Malmi"},
        ],
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "Helsinki Malmi"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STATION: "station_with_track_home"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[SUBENTRY_ID].data == {CONF_TRACK_HOME: True}


@pytest.mark.parametrize(
    "location_data", [{**HELSINKI, CONF_STATION: "Helsinki Malmi"}]
)
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ForecaAuthError, "invalid_auth"),
        (ForecaProductUnavailableError, "invalid_auth"),
        (ForecaConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_without_the_stations_checks_the_location(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test a location is saved only once the API has answered for it."""
    mock_config_entry.add_to_hass(hass)
    mock_foreca_client.observations_latest.side_effect = ForecaConnectionError
    mock_foreca_client.current.side_effect = exception
    unchanged = {CONF_TRACK_HOME: False, CONF_STATION: "Helsinki Malmi"}

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], unchanged
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STATION: "stations_unavailable", "base": error}

    mock_foreca_client.current.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], unchanged
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[SUBENTRY_ID]
    assert subentry.data == {**HELSINKI, CONF_STATION: "Helsinki Malmi"}
    assert (subentry.title, subentry.unique_id) == ("Helsinki", "60.17-24.94")


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ForecaAuthError, "invalid_auth"),
        (ForecaProductUnavailableError, "invalid_auth"),
        (ForecaConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_follow_home_checks_the_home_location(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test a location follows home only once the API answers for the home."""
    mock_config_entry.add_to_hass(hass)
    await hass.config.async_update(latitude=61.4978, longitude=23.761)
    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)

    mock_foreca_client.current.side_effect = exception
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert mock_config_entry.subentries[SUBENTRY_ID].data == HELSINKI

    mock_foreca_client.current.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.subentries[SUBENTRY_ID].data == {CONF_TRACK_HOME: True}
    mock_foreca_client.current.assert_awaited_with("23.761,61.4978")


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_keeps_the_station_list_error(
    hass: HomeAssistant, mock_foreca_client: MagicMock
) -> None:
    """Test a form shown again still tells why the stations are missing."""
    entry = _entry_with(
        ConfigSubentryData(
            data=HELSINKI,
            subentry_id=SUBENTRY_ID,
            subentry_type=SUBENTRY_TYPE_LOCATION,
            title="Helsinki",
            unique_id="60.17-24.94",
        ),
        _home_location(),
    )
    entry.add_to_hass(hass)
    mock_foreca_client.observations_latest.side_effect = ForecaConnectionError

    result = await entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_STATION: "stations_unavailable",
        CONF_TRACK_HOME: "already_tracking_home",
    }

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[SUBENTRY_ID].data == HELSINKI


@pytest.mark.parametrize(
    ("home_name", "title"), [("Mökki", "Mökki"), ("", "Foreca Weather")]
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_follow_home(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    home_name: str,
    title: str,
) -> None:
    """Test a location set to follow home takes the home's place and name.

    A station cannot be kept, because it would not move with the home.
    """
    await hass.config.async_update(location_name=home_name)
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_subentry_reconfigure_flow(hass, SUBENTRY_ID)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "Helsinki Kumpula"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STATION: "station_with_track_home"}
    assert _station_field(result)[0] == "Helsinki Kumpula"
    assert mock_config_entry.subentries[SUBENTRY_ID].data == HELSINKI

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = mock_config_entry.subentries[SUBENTRY_ID]
    assert subentry.data == {CONF_TRACK_HOME: True}
    assert (subentry.title, subentry.unique_id) == (title, HOME_UNIQUE_ID)
    # The stations are fetched once per flow, not on every submit
    mock_foreca_client.observations_latest.assert_awaited_once()


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_reconfigure_only_one_location_follows_home(
    hass: HomeAssistant,
) -> None:
    """Test a second location cannot follow home as well."""
    entry = _entry_with(
        _home_location(),
        ConfigSubentryData(
            data=HELSINKI,
            subentry_id="helsinki",
            subentry_type=SUBENTRY_TYPE_LOCATION,
            title="Helsinki",
            unique_id="60.17-24.94",
        ),
    )
    entry.add_to_hass(hass)

    result = await entry.start_subentry_reconfigure_flow(hass, "helsinki")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TRACK_HOME: "already_tracking_home"}
    assert entry.subentries["helsinki"].data == HELSINKI

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries["helsinki"].data == HELSINKI


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_location_that_follows_home(
    hass: HomeAssistant, mock_foreca_client: MagicMock
) -> None:
    """Test a location following home lists the stations around the home.

    Saving it unchanged keeps it following, with the name the user gave it.
    """
    entry = _entry_with(_home_location(title="Sailing boat"))
    entry.add_to_hass(hass)

    result = await entry.start_subentry_reconfigure_flow(hass, "home")
    mock_foreca_client.observations_latest.assert_awaited_once_with(
        f"{hass.config.longitude},{hass.config.latitude}", stations=STATION_CHOICES
    )

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: True, CONF_STATION: "nearest"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["home"]
    assert subentry.data == {CONF_TRACK_HOME: True}
    assert (subentry.title, subentry.unique_id) == ("Sailing boat", HOME_UNIQUE_ID)


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_fixed_location_beside_the_one_that_follows_home(
    hass: HomeAssistant,
) -> None:
    """Test a fixed location can be where the home is now.

    The two part when the home moves, so neither duplicates the other.
    """
    entry = _entry_with(_home_location())
    entry.add_to_hass(hass)
    home = {
        CONF_LATITUDE: hass.config.latitude,
        CONF_LONGITUDE: hass.config.longitude,
    }

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_LOCATION), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_LOCATION: home}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert {
        subentry.unique_id: dict(subentry.data)
        for subentry in entry.subentries.values()
    } == {
        HOME_UNIQUE_ID: {CONF_TRACK_HOME: True},
        f"{home[CONF_LATITUDE]}-{home[CONF_LONGITUDE]}": home,
    }


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ForecaAuthError, "invalid_auth"),
        (ForecaProductUnavailableError, "invalid_auth"),
        (ForecaConnectionError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_stop_following_home(
    hass: HomeAssistant,
    mock_foreca_client: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test a location that stops following home stays at the home's place.

    It is named after the place, which takes a request that can fail.
    """
    entry = _entry_with(_home_location())
    entry.add_to_hass(hass)
    mock_foreca_client.location_info.side_effect = exception

    result = await entry.start_subentry_reconfigure_flow(hass, "home")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "Helsinki Kumpula"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_foreca_client.location_info.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "Helsinki Kumpula"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["home"]
    assert subentry.data == {
        CONF_LATITUDE: hass.config.latitude,
        CONF_LONGITUDE: hass.config.longitude,
        CONF_STATION: "Helsinki Kumpula",
    }
    assert subentry.title == "Helsinki"
    assert subentry.unique_id == f"{hass.config.latitude}-{hass.config.longitude}"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_stop_following_home_without_the_stations(
    hass: HomeAssistant, mock_foreca_client: MagicMock
) -> None:
    """Test a location can stop following when the stations cannot be fetched.

    A place the API has no name for gets a default one.
    """
    entry = _entry_with(_home_location())
    entry.add_to_hass(hass)
    mock_foreca_client.observations_latest.side_effect = ForecaConnectionError
    mock_foreca_client.location_info.return_value = Location(id=1)

    result = await entry.start_subentry_reconfigure_flow(hass, "home")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["home"]
    assert subentry.data == {
        CONF_LATITUDE: hass.config.latitude,
        CONF_LONGITUDE: hass.config.longitude,
    }
    assert subentry.title == "Foreca Weather"
    assert subentry.unique_id == f"{hass.config.latitude}-{hass.config.longitude}"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_stop_following_a_home_that_moved(
    hass: HomeAssistant, mock_foreca_client: MagicMock
) -> None:
    """Test a location stays where its stations were listed when home moves meanwhile."""
    entry = _entry_with(_home_location())
    entry.add_to_hass(hass)
    latitude, longitude = hass.config.latitude, hass.config.longitude

    result = await entry.start_subentry_reconfigure_flow(hass, "home")
    await hass.config.async_update(latitude=61.5, longitude=23.76)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "Helsinki Kumpula"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries["home"]
    assert subentry.data == {
        CONF_LATITUDE: latitude,
        CONF_LONGITUDE: longitude,
        CONF_STATION: "Helsinki Kumpula",
    }
    assert subentry.unique_id == f"{latitude}-{longitude}"
    mock_foreca_client.location_info.assert_awaited_once_with(f"{longitude},{latitude}")


@pytest.mark.usefixtures("mock_setup_entry", "mock_foreca_client")
async def test_reconfigure_stop_following_home_at_a_configured_location(
    hass: HomeAssistant,
) -> None:
    """Test a location cannot stop following home where another one already is."""
    entry = _entry_with(
        _home_location(),
        ConfigSubentryData(
            data={
                CONF_LATITUDE: hass.config.latitude,
                CONF_LONGITUDE: hass.config.longitude,
            },
            subentry_id="fixed",
            subentry_type=SUBENTRY_TYPE_LOCATION,
            title="San Diego",
            unique_id=f"{hass.config.latitude}-{hass.config.longitude}",
        ),
    )
    entry.add_to_hass(hass)

    result = await entry.start_subentry_reconfigure_flow(hass, "home")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_HOME: False, CONF_STATION: "nearest"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.subentries["home"].data[CONF_TRACK_HOME] is True
