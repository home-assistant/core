"""Test the Google Air Quality config flow."""

from typing import Any
from unittest.mock import AsyncMock

from google_air_quality_api.exceptions import (
    GoogleAirQualityApiError,
    InvalidCustomLAQIConfigurationError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant.components.google_air_quality.const import (
    CONF_ENABLE_CUSTOM_LAQI,
    CONF_REFERRER,
    CUSTOM_LAQI,
    CUSTOM_LOCAL_AQI_OPTIONS,
    DOMAIN,
    SECTION_API_KEY_OPTIONS,
)
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigSubentryDataWithId,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_COUNTRY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow


def _assert_create_entry_result(
    result: dict, expected_referrer: str | None = None
) -> None:
    """Assert that the result is a create entry result."""
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Google Air Quality"
    assert result["data"] == {
        CONF_API_KEY: "test-api-key",
        CONF_REFERRER: expected_referrer,
    }
    assert len(result["subentries"]) == 1
    subentry = result["subentries"][0]
    assert subentry["subentry_type"] == "location"
    assert subentry["title"] == "10.10000, 20.10000"
    assert subentry["data"] == {
        CONF_LATITUDE: 10.1,
        CONF_LONGITUDE: 20.1,
    }


async def test_create_entry(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_api: AsyncMock,
) -> None:
    """Test creating a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1,
                CONF_LONGITUDE: 20.1,
            },
        },
    )

    mock_api.async_get_current_conditions.assert_called_once_with(lat=10.1, lon=20.1)

    _assert_create_entry_result(result)
    assert len(mock_setup_entry.mock_calls) == 1


async def test_create_entry_home_location(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_api: AsyncMock,
) -> None:
    """Test that the home location is titled with the home name."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: hass.config.latitude,
                CONF_LONGITUDE: hass.config.longitude,
            },
        },
    )

    mock_api.async_get_current_conditions.assert_called_once_with(
        lat=hass.config.latitude, lon=hass.config.longitude
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(result["subentries"]) == 1
    subentry = result["subentries"][0]
    assert subentry["title"] == hass.config.location_name
    assert subentry["data"] == {
        CONF_LATITUDE: hass.config.latitude,
        CONF_LONGITUDE: hass.config.longitude,
    }


async def test_form_with_referrer(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_api: AsyncMock,
) -> None:
    """Test we get the form and optional referrer is specified."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            SECTION_API_KEY_OPTIONS: {
                CONF_REFERRER: "test-referrer",
            },
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1,
                CONF_LONGITUDE: 20.1,
            },
        },
    )

    mock_api.async_get_current_conditions.assert_called_once_with(lat=10.1, lon=20.1)

    _assert_create_entry_result(result, expected_referrer="test-referrer")
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("api_exception", "expected_error"),
    [
        (InvalidCustomLAQIConfigurationError(), "mismatch_country_and_laqi"),
        (GoogleAirQualityApiError(), "cannot_connect"),
        (ValueError(), "unknown"),
    ],
)
async def test_form_exceptions(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_api: AsyncMock,
    api_exception: Exception,
    expected_error: str,
) -> None:
    """Test we handle exceptions."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    mock_api.async_get_current_conditions.side_effect = api_exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1,
                CONF_LONGITUDE: 20.1,
            },
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}
    # On error, the form should have the previous user input
    data_schema = result["data_schema"].schema
    assert get_schema_suggested_value(data_schema, CONF_API_KEY) == "test-api-key"
    assert get_schema_suggested_value(data_schema, CONF_LOCATION) == {
        CONF_LATITUDE: 10.1,
        CONF_LONGITUDE: 20.1,
    }

    # Make sure the config flow tests finish with either an
    # FlowResultType.CREATE_ENTRY or FlowResultType.ABORT so
    # we can show the config flow is able to recover from an error.

    mock_api.async_get_current_conditions.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1,
                CONF_LONGITUDE: 20.1,
            },
        },
    )

    _assert_create_entry_result(result)
    assert len(mock_setup_entry.mock_calls) == 1


async def test_form_api_key_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test user input for config_entry with API key that already exists."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.2,
                CONF_LONGITUDE: 20.2,
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_api.async_get_current_conditions.call_count == 0


async def test_form_location_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test user input for a location that already exists."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "another-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1001,
                CONF_LONGITUDE: 20.0999,
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_api.async_get_current_conditions.call_count == 0


async def test_form_not_already_configured(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test user input for config_entry different than the existing one."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "new-test-api-key",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1002,
                CONF_LONGITUDE: 20.0998,
            },
        },
    )

    mock_api.async_get_current_conditions.assert_called_once_with(
        lat=10.1002, lon=20.0998
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Google Air Quality"
    assert result["data"] == {
        CONF_API_KEY: "new-test-api-key",
        CONF_REFERRER: None,
    }
    assert len(result["subentries"]) == 1
    subentry = result["subentries"][0]
    assert subentry["subentry_type"] == "location"
    assert subentry["title"] == "10.10020, 20.09980"
    assert subentry["data"] == {
        CONF_LATITUDE: 10.1002,
        CONF_LONGITUDE: 20.0998,
    }
    assert len(mock_setup_entry.mock_calls) == 2


async def test_subentry_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test creating a location subentry."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # After initial setup for 1 subentry, each API is called once
    assert mock_api.async_get_current_conditions.call_count == 1

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
            CUSTOM_LOCAL_AQI_OPTIONS: {
                CONF_COUNTRY: "DE",
                CUSTOM_LAQI: "deu_uba",
                CONF_ENABLE_CUSTOM_LAQI: False,
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Work"
    assert result["data"] == {
        CONF_LATITUDE: 30.1,
        CONF_LONGITUDE: 40.1,
    }

    # Initial setup: 1 of each API call
    # Subentry flow validation: 1 current conditions call
    # Reload with 2 subentries: 2 of each API call
    assert mock_api.async_get_current_conditions.call_count == 1 + 1 + 2

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 2


async def test_subentry_flow_location_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test user input for a location that already exists."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 10.1,
                CONF_LONGITUDE: 20.1,
            },
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "location_already_configured"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 1

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_flow_location_name_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test user input for a location name that already exists."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Home",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "location_name_already_configured"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 1

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_flow_entry_disabled(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the subentry flow aborts when the entry is disabled."""
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.disabled_by = ConfigEntryDisabler.USER

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_disabled"


async def test_subentry_flow_entry_disabled_before_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the subentry flow aborts if the entry is disabled before validation."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    # Disable after the form is shown; the manager only checks at init.
    mock_config_entry.disabled_by = ConfigEntryDisabler.USER

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_disabled"


@pytest.mark.parametrize(
    "state",
    [
        ConfigEntryState.MIGRATION_ERROR,
        ConfigEntryState.FAILED_UNLOAD,
        ConfigEntryState.SETUP_IN_PROGRESS,
        ConfigEntryState.UNLOAD_IN_PROGRESS,
    ],
)
async def test_subentry_flow_entry_not_recoverable(
    hass: HomeAssistant,
    mock_subentries: list[ConfigSubentryDataWithId],
    state: ConfigEntryState,
) -> None:
    """Test that the subentry flow aborts when the entry is not recoverable."""
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        title=DOMAIN,
        data={CONF_API_KEY: "test-api-key", CONF_REFERRER: None},
        entry_id="123456789",
        subentries_data=mock_subentries,
        state=state,
    )
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_ready"


async def test_subentry_flow_entry_not_loaded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test creating a location subentry when the parent entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Work"
    assert result["data"] == {
        CONF_LATITUDE: 30.1,
        CONF_LONGITUDE: 40.1,
    }

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert len(entry.subentries) == 2
    assert len(entry.runtime_data.subentries_runtime_data) == 2


@pytest.mark.parametrize(
    ("api_exception", "expected_error"),
    [
        (InvalidCustomLAQIConfigurationError(), "mismatch_country_and_laqi"),
        (GoogleAirQualityApiError(), "cannot_connect"),
        (ValueError(), "unknown"),
    ],
)
async def test_subentry_flow_entry_not_loaded_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
    api_exception: Exception,
    expected_error: str,
) -> None:
    """Test the subentry flow recovers from API errors when the entry is not loaded."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    mock_api.async_get_current_conditions.side_effect = api_exception
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected_error}

    # Clear the error and verify the flow can complete.
    mock_api.async_get_current_conditions.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_subentry_flow_location_in_other_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test that a location configured in another entry is rejected."""
    mock_config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={CONF_API_KEY: "other-api-key", CONF_REFERRER: None},
        entry_id="other-entry-id",
        subentries_data=[
            ConfigSubentryDataWithId(
                data={CONF_LATITUDE: 30.1, CONF_LONGITUDE: 40.1},
                subentry_type="location",
                title="Other",
                subentry_id="other-subentry-id",
                unique_id=None,
            )
        ],
    )
    other_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    # 30.1/40.1 exists in the other entry, so it is rejected.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Other Location",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "location_already_configured"

    # A different location can still be added.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Other Location",
            CONF_LOCATION: {
                CONF_LATITUDE: 50.1,
                CONF_LONGITUDE: 60.1,
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Other Location"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 2


async def test_subentry_flow_name_in_other_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test that a subentry name used in another entry is accepted."""
    mock_config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        data={CONF_API_KEY: "other-api-key", CONF_REFERRER: None},
        entry_id="other-entry-id",
        subentries_data=[
            ConfigSubentryDataWithId(
                data={CONF_LATITUDE: 30.1, CONF_LONGITUDE: 40.1},
                subentry_type="location",
                title="Work",
                subentry_id="other-subentry-id",
                unique_id=None,
            )
        ],
    )
    other_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    # The name is used by the other entry, but names are unique per entry.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 50.1,
                CONF_LONGITUDE: 60.1,
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Work"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 2


async def test_create_entry_with_custom_laqi(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_api: AsyncMock,
) -> None:
    """Test creating a config entry with custom laqi."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {CONF_LATITUDE: 10.1, CONF_LONGITUDE: 20.1},
            CUSTOM_LOCAL_AQI_OPTIONS: {
                CONF_COUNTRY: "DE",
                CONF_ENABLE_CUSTOM_LAQI: True,
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"][CUSTOM_LOCAL_AQI_OPTIONS] == "missing_custom_laqi_options"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_API_KEY: "test-api-key",
            CONF_LOCATION: {CONF_LATITUDE: 10.1, CONF_LONGITUDE: 20.1},
            CUSTOM_LOCAL_AQI_OPTIONS: {
                CONF_COUNTRY: "DE",
                CUSTOM_LAQI: "deu_lubw",
                CONF_ENABLE_CUSTOM_LAQI: True,
            },
        },
    )
    mock_api.async_get_current_conditions.assert_called_once_with(
        lat=10.1, lon=20.1, region_code="DE", custom_local_aqi="deu_lubw"
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Google Air Quality"
    assert result["data"] == {
        CONF_API_KEY: "test-api-key",
        CONF_REFERRER: None,
    }
    assert len(result["subentries"]) == 1
    subentry = result["subentries"][0]
    assert subentry["subentry_type"] == "location"
    assert subentry["title"] == "10.10000, 20.10000"
    assert subentry["data"] == {
        CONF_LATITUDE: 10.1,
        CONF_LONGITUDE: 20.1,
        CUSTOM_LOCAL_AQI_OPTIONS: {
            CONF_COUNTRY: "DE",
            CUSTOM_LAQI: "deu_lubw",
            CONF_ENABLE_CUSTOM_LAQI: True,
        },
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_subentry_flow_with_custom_laqi(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test creating a location subentry with a custom local AQI."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_api.async_get_current_conditions.call_count == 1

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": "user"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
            CUSTOM_LOCAL_AQI_OPTIONS: {
                CONF_COUNTRY: "DE",
                CUSTOM_LAQI: "deu_lubw",
                CONF_ENABLE_CUSTOM_LAQI: True,
            },
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Work"
    assert result["data"] == {
        CONF_LATITUDE: 30.1,
        CONF_LONGITUDE: 40.1,
        CUSTOM_LOCAL_AQI_OPTIONS: {
            CONF_COUNTRY: "DE",
            CUSTOM_LAQI: "deu_lubw",
            CONF_ENABLE_CUSTOM_LAQI: True,
        },
    }

    # Initial setup: 1 of each API call
    # Subentry flow validation: 1 current conditions call
    # Reload with 2 subentries: 2 of each API call
    assert mock_api.async_get_current_conditions.call_count == 1 + 1 + 2

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert len(entry.subentries) == 2


async def test_subentry_flow_entry_becomes_not_recoverable_during_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test that the subentry flow aborts if the entry becomes non-recoverable during validation."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    original_return_value = mock_api.async_get_current_conditions.return_value

    def _make_entry_not_recoverable(**kwargs: Any) -> Any:
        object.__setattr__(entry, "state", ConfigEntryState.SETUP_IN_PROGRESS)
        return original_return_value

    mock_api.async_get_current_conditions.side_effect = _make_entry_not_recoverable

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_ready"


async def test_subentry_flow_entry_becomes_disabled_during_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test that the subentry flow aborts if the entry becomes disabled during validation."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    original_return_value = mock_api.async_get_current_conditions.return_value

    def _disable_entry(**kwargs: Any) -> Any:
        entry.disabled_by = ConfigEntryDisabler.USER
        return original_return_value

    mock_api.async_get_current_conditions.side_effect = _disable_entry

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_disabled"


async def test_subentry_flow_entry_removed_during_validation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test that the subentry flow aborts if the entry is removed during validation."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    original_return_value = mock_api.async_get_current_conditions.return_value

    async def _remove_entry(**kwargs: Any) -> Any:
        await hass.config_entries.async_remove(mock_config_entry.entry_id)
        return original_return_value

    mock_api.async_get_current_conditions.side_effect = _remove_entry

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Work",
            CONF_LOCATION: {
                CONF_LATITUDE: 30.1,
                CONF_LONGITUDE: 40.1,
            },
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_ready"


async def test_subentry_flow_reload_not_scheduled_if_flow_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
) -> None:
    """Test that the reload is not scheduled if the flow is removed before the subentry is committed."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, "location"),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "location"

    flow_id = result["flow_id"]
    original_return_value = mock_api.async_get_current_conditions.return_value

    def _remove_flow(**kwargs: Any) -> Any:
        hass.config_entries.subentries.async_abort(flow_id)
        return original_return_value

    mock_api.async_get_current_conditions.side_effect = _remove_flow

    with pytest.raises(UnknownFlow):
        await hass.config_entries.subentries.async_configure(
            flow_id,
            {
                CONF_NAME: "Work",
                CONF_LOCATION: {
                    CONF_LATITUDE: 30.1,
                    CONF_LONGITUDE: 40.1,
                },
            },
        )
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    assert len(entry.subentries) == 1
    assert entry.state is ConfigEntryState.NOT_LOADED
