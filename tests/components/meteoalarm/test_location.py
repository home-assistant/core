"""Tests for MeteoAlarm warnings for a location."""

from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
from meteoalarmapi import ServerError, UnexpectedError, WrongCountry
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.meteoalarm.const import CONF_GEOCODES, DOMAIN
from homeassistant.components.meteoalarm.coordinator import SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_LANGUAGE,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from . import start_flow
from .conftest import ALERT, GEOCODES, LATITUDE, LONGITUDE

HOME_LATITUDE = 32.87336
HOME_LONGITUDE = -117.22743

# An alert that is still current, whatever the date
CURRENT_ALERT = {**ALERT, "expires": "2099-01-01T00:00:00+00:00"}

LOCATION_INPUT = {
    CONF_COUNTRY: "GB",
    CONF_LOCATION: {CONF_LATITUDE: LATITUDE, CONF_LONGITUDE: LONGITUDE},
    CONF_LANGUAGE: "en",
}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _suggested(result: dict, key: str) -> object:
    """Return a form field's suggested value."""
    for field in result["data_schema"].schema:
        if field == key:
            return (field.description or {}).get("suggested_value")
    raise KeyError(key)


@pytest.mark.usefixtures("mock_meteoalert", "mock_update_geocodes")
async def test_location_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test a location is added, and the form suggests the home location."""
    hass.config.country = "GB"
    result = await start_flow(hass, "location")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"
    assert _suggested(result, CONF_COUNTRY) == "GB"
    assert _suggested(result, CONF_LOCATION) == {
        CONF_LATITUDE: HOME_LATITUDE,
        CONF_LONGITUDE: HOME_LONGITUDE,
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], LOCATION_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "MeteoAlarm 57.8950, -5.1600"
    assert result["data"] == {
        CONF_COUNTRY: "united-kingdom",
        CONF_LANGUAGE: "en",
        CONF_LATITUDE: LATITUDE,
        CONF_LONGITUDE: LONGITUDE,
        CONF_GEOCODES: GEOCODES,
    }
    assert result["result"].unique_id == "united-kingdom_57.8950_-5.1600_en"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry", "mock_update_geocodes")
async def test_location_flow_home(hass: HomeAssistant) -> None:
    """Test the home location is titled with home's name."""
    result = await start_flow(hass, "location")
    # Home Assistant's country isn't set, so none is suggested
    assert _suggested(result, CONF_COUNTRY) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            **LOCATION_INPUT,
            CONF_COUNTRY: "ES",
            CONF_LOCATION: {
                CONF_LATITUDE: HOME_LATITUDE,
                CONF_LONGITUDE: HOME_LONGITUDE,
            },
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "MeteoAlarm test home"


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (WrongCountry("no feed"), "invalid_country"),
        (ServerError("500"), "cannot_connect"),
    ],
)
@pytest.mark.usefixtures("mock_update_geocodes")
async def test_location_flow_errors(
    hass: HomeAssistant,
    mock_meteoalert: MagicMock,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Test the location form shows each error, then recovers."""
    mock_meteoalert.return_value.async_get_alert.side_effect = side_effect
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], LOCATION_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert _suggested(result, CONF_LOCATION) == LOCATION_INPUT[CONF_LOCATION]
    # The client was asked for the point, without a region name
    assert mock_meteoalert.call_args.args == ("united-kingdom", None, "en")
    assert mock_meteoalert.call_args.kwargs["latitude"] == LATITUDE
    assert mock_meteoalert.call_args.kwargs["longitude"] == LONGITUDE

    mock_meteoalert.return_value.async_get_alert.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], LOCATION_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_location_flow_already_configured(
    hass: HomeAssistant, location_entry: MockConfigEntry
) -> None:
    """Test the same location can only be added once."""
    location_entry.add_to_hass(hass)
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            **LOCATION_INPUT,
            CONF_LOCATION: {CONF_LATITUDE: 57.89501, CONF_LONGITUDE: -5.16001},
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_meteoalert")
async def test_region_flow_suggests_home_country(hass: HomeAssistant) -> None:
    """Test the region form suggests Home Assistant's country."""
    hass.config.country = "NO"
    result = await start_flow(hass, "region")

    assert _suggested(result, CONF_COUNTRY) == "NO"


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry", "mock_update_geocodes")
async def test_several_entries(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test locations and regions in any countries can be added side by side."""
    mock_config_entry.add_to_hass(hass)
    for user_input in (
        LOCATION_INPUT,
        {
            **LOCATION_INPUT,
            CONF_LOCATION: {CONF_LATITUDE: 53.48, CONF_LONGITUDE: -2.24},
        },
        {
            **LOCATION_INPUT,
            CONF_COUNTRY: "NO",
            CONF_LOCATION: {CONF_LATITUDE: 58.97, CONF_LONGITUDE: 5.73},
        },
    ):
        result = await start_flow(hass, "location")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY

    assert sorted(
        entry.unique_id for entry in hass.config_entries.async_entries(DOMAIN)
    ) == [
        "netherlands_test province_en-gb",
        "norway_58.9700_5.7300_en",
        "united-kingdom_53.4800_-2.2400_en",
        "united-kingdom_57.8950_-5.1600_en",
    ]


async def test_setup_location(
    hass: HomeAssistant,
    location_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test a location gets its alerts with the stored areas, kept up to date."""
    newer = {**GEOCODES, "codes": ["UK012"], "known": ["UK012"]}
    mock_update_geocodes.return_value = newer
    mock_meteoalert.return_value.async_get_alert.return_value = CURRENT_ALERT
    await _setup(hass, location_entry)

    assert location_entry.state is ConfigEntryState.LOADED
    setup_call = mock_update_geocodes.call_args_list[0]
    assert setup_call.args[1:] == (LATITUDE, LONGITUDE, GEOCODES)
    assert setup_call.kwargs == {"outdated": False}
    assert location_entry.data[CONF_GEOCODES] == newer
    assert mock_meteoalert.call_args.args == ("united-kingdom", None, "en")
    assert mock_meteoalert.call_args.kwargs["geocodes"] == GEOCODES
    assert mock_meteoalert.return_value.geocodes == newer
    assert hass.states.get("binary_sensor.meteoalarm_ullapool").state == STATE_ON
    # A location has no region name to match partially
    assert mock_meteoalert.call_args.kwargs["partial"] is False


@pytest.mark.usefixtures("mock_update_geocodes")
async def test_setup_location_without_alert(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    location_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
) -> None:
    """Test a location without an alert raises no partial-name issue."""
    mock_meteoalert.return_value.async_get_alert.return_value = {}
    mock_meteoalert.return_value.province_matched = False
    await _setup(hass, location_entry)

    assert location_entry.state is ConfigEntryState.LOADED
    assert location_entry.data[CONF_GEOCODES] == GEOCODES
    assert not issue_registry.issues


@pytest.mark.parametrize("error", [ServerError("500"), UnexpectedError("timeout")])
@pytest.mark.usefixtures("mock_meteoalert")
async def test_setup_location_keeps_stored_areas(
    hass: HomeAssistant,
    location_entry: MockConfigEntry,
    mock_update_geocodes: AsyncMock,
    error: Exception,
) -> None:
    """Test the stored areas are used when they can't be updated."""
    mock_update_geocodes.side_effect = error
    await _setup(hass, location_entry)

    assert location_entry.state is ConfigEntryState.LOADED
    assert location_entry.data[CONF_GEOCODES] == GEOCODES
    # The failed update isn't repeated during setup
    assert mock_update_geocodes.call_count == 1


@pytest.mark.usefixtures("mock_meteoalert")
async def test_setup_location_retries_without_areas(
    hass: HomeAssistant,
    location_entry: MockConfigEntry,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test setup is retried when a location has no areas yet and can't get them."""
    location_entry = MockConfigEntry(
        domain=DOMAIN,
        title=location_entry.title,
        unique_id=location_entry.unique_id,
        data={
            key: value
            for key, value in location_entry.data.items()
            if key != CONF_GEOCODES
        },
    )
    mock_update_geocodes.side_effect = ServerError("500")
    await _setup(hass, location_entry)

    assert location_entry.state is ConfigEntryState.SETUP_RETRY

    mock_update_geocodes.side_effect = None
    mock_update_geocodes.reset_mock()
    await hass.config_entries.async_reload(location_entry.entry_id)
    await hass.async_block_till_done()

    assert location_entry.state is ConfigEntryState.LOADED
    # Set up without stored areas
    assert mock_update_geocodes.call_args_list[0].args[3] is None
    assert location_entry.data[CONF_GEOCODES] == GEOCODES


async def test_outdated_areas_are_updated(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    location_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test the areas are updated when the feed had a code they don't know."""
    mock_meteoalert.return_value.async_get_alert.return_value = CURRENT_ALERT
    await _setup(hass, location_entry)
    newer = {**GEOCODES, "known": ["UK099"]}
    mock_update_geocodes.return_value = newer
    mock_meteoalert.return_value.geocodes_outdated = True

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update_geocodes.call_args.kwargs == {"outdated": True}
    assert location_entry.data[CONF_GEOCODES] == newer
    assert mock_meteoalert.return_value.geocodes == newer

    # An error keeps the areas, and the alert is still shown
    mock_update_geocodes.side_effect = UnexpectedError("timeout")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert location_entry.data[CONF_GEOCODES] == newer
    assert hass.states.get("binary_sensor.meteoalarm_ullapool").state == STATE_ON


async def test_areas_checked_on_every_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    location_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test each update asks the library for the areas, which keeps them fresh."""
    await _setup(hass, location_entry)
    api = mock_meteoalert.return_value
    mock_update_geocodes.reset_mock()
    api.async_get_alert.reset_mock()

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update_geocodes.call_args.args[1:] == (LATITUDE, LONGITUDE, GEOCODES)
    assert mock_update_geocodes.call_args.kwargs == {"outdated": False}
    # The areas didn't change, so the feed isn't matched again
    assert api.async_get_alert.call_count == 1


async def test_alert_fetched_again_when_areas_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    location_entry: MockConfigEntry,
    mock_meteoalert: MagicMock,
    mock_update_geocodes: AsyncMock,
) -> None:
    """Test a warning for a newly known area is shown in the same update."""
    api = mock_meteoalert.return_value
    api.async_get_alert.return_value = {}
    await _setup(hass, location_entry)
    assert hass.states.get("binary_sensor.meteoalarm_ullapool").state == STATE_OFF

    api.geocodes_outdated = True
    mock_update_geocodes.return_value = {
        **GEOCODES,
        "codes": ["UK012"],
        "known": ["UK012"],
    }
    api.async_get_alert.reset_mock()
    api.async_get_alert.side_effect = [{}, CURRENT_ALERT]

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_update_geocodes.call_args.kwargs == {"outdated": True}
    assert api.async_get_alert.call_count == 2
    assert hass.states.get("binary_sensor.meteoalarm_ullapool").state == STATE_ON


# A point in Germany's areas only, in a file with areas for Germany and France
GERMAN_POINT = {
    **GEOCODES,
    "codes": ["DE413"],
    "countries": ["DE"],
    "covered_countries": ["DE", "FR"],
}


@pytest.mark.parametrize(
    ("country", "geocodes"),
    [
        # In the selected country's areas
        ("DE", GERMAN_POINT),
        # A country without areas in the file, so it can't tell
        ("CH", GERMAN_POINT),
        # In no area
        ("FR", {**GERMAN_POINT, "codes": [], "countries": []}),
        # Areas from meteoalarmapi before 0.12.0, without the countries
        ("FR", GEOCODES),
    ],
)
@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_location_flow_in_country(
    hass: HomeAssistant,
    mock_update_geocodes: AsyncMock,
    country: str,
    geocodes: dict,
) -> None:
    """Test a location is added without a warning unless it seems to be abroad."""
    mock_update_geocodes.return_value = geocodes
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**LOCATION_INPUT, CONF_COUNTRY: country}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_GEOCODES] == geocodes
    # The areas were fetched for the point, without stored ones
    assert mock_update_geocodes.call_args.args[1:] == (LATITUDE, LONGITUDE, None)


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_location_flow_outside_country_add_anyway(
    hass: HomeAssistant, mock_update_geocodes: AsyncMock
) -> None:
    """Test a location that seems to be abroad warns, and can be added anyway."""
    mock_update_geocodes.return_value = GERMAN_POINT
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**LOCATION_INPUT, CONF_COUNTRY: "FR"}
    )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "outside_country"
    assert result["menu_options"] == ["location", "add_anyway"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "add_anyway"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "MeteoAlarm 57.8950, -5.1600"
    assert result["data"] == {
        CONF_COUNTRY: "france",
        CONF_LANGUAGE: "en",
        CONF_LATITUDE: LATITUDE,
        CONF_LONGITUDE: LONGITUDE,
        CONF_GEOCODES: GERMAN_POINT,
    }
    assert result["result"].unique_id == "france_57.8950_-5.1600_en"


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_location_flow_outside_country_change(
    hass: HomeAssistant, mock_update_geocodes: AsyncMock
) -> None:
    """Test a location that seems to be abroad can be changed from the warning."""
    mock_update_geocodes.return_value = GERMAN_POINT
    user_input = {**LOCATION_INPUT, CONF_COUNTRY: "FR"}
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )

    # The form keeps what was entered
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"
    assert _suggested(result, CONF_COUNTRY) == "FR"
    assert _suggested(result, CONF_LOCATION) == user_input[CONF_LOCATION]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**user_input, CONF_COUNTRY: "DE"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_COUNTRY] == "germany"


@pytest.mark.parametrize(
    "side_effect", [ServerError("500"), UnexpectedError("timeout")]
)
@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_location_flow_areas_cannot_connect(
    hass: HomeAssistant, mock_update_geocodes: AsyncMock, side_effect: Exception
) -> None:
    """Test the location form shows an error when the areas can't be fetched."""
    mock_update_geocodes.side_effect = side_effect
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], LOCATION_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_update_geocodes.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], LOCATION_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_meteoalert", "mock_setup_entry")
async def test_location_flow_outside_country_change_country_only(
    hass: HomeAssistant, mock_update_geocodes: AsyncMock
) -> None:
    """Test changing only the country reuses the areas fetched for the point."""
    mock_update_geocodes.return_value = GERMAN_POINT
    user_input = {**LOCATION_INPUT, CONF_COUNTRY: "FR"}
    result = await start_flow(hass, "location")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "location"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**user_input, CONF_COUNTRY: "DE"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_GEOCODES] == GERMAN_POINT
    # The second check passed the areas from the first, so the library can
    # reuse them for the same point instead of downloading them again
    assert mock_update_geocodes.call_count == 2
    assert mock_update_geocodes.call_args_list[0].args[3] is None
    assert mock_update_geocodes.call_args_list[1].args[3] == GERMAN_POINT
