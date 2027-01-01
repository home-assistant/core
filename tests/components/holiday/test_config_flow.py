"""Test the Holiday config flow."""

from datetime import datetime
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from holidays import CATHOLIC, UNOFFICIAL, HolidayBase, country_holidays
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant import config_entries
from homeassistant.components.holiday.const import (
    CONF_CATEGORIES,
    CONF_INCLUDE_SUNDAYS,
    CONF_ISLAMIC_SHOW_ESTIMATED,
    CONF_LOCAL_ONLY,
    CONF_PROVINCE,
    DOMAIN,
)
from homeassistant.const import CONF_COUNTRY, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from homeassistant.util.async_ import run_callback_threadsafe


async def test_form(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "DE",
        },
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.FORM

    result3 = await hass.config_entries.flow.async_configure(
        result2["flow_id"],
        {
            CONF_PROVINCE: "BW",
        },
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] == "Germany, BW"
    assert result3["data"] == {
        "country": "DE",
        "province": "BW",
    }
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_subdivisions_without_aliases(hass: HomeAssistant) -> None:
    """Test the province options fall back to the plain subdivisions."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with patch("holidays.HolidayBase.get_subdivision_aliases", return_value={}):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_COUNTRY: "DE",
            },
        )

    assert result["type"] is FlowResultType.FORM
    province_selector = result["data_schema"].schema[CONF_PROVINCE]
    assert "BW" in province_selector.config["options"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "BW",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Germany, BW"
    assert result["data"] == {
        "country": "DE",
        "province": "BW",
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_no_subdivision(hass: HomeAssistant) -> None:
    """Test we get the forms correctly without subdivision."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "AG",
        },
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Antigua & Barbuda"
    assert result2["data"] == {
        "country": "AG",
        "province": None,
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_translated_title(hass: HomeAssistant) -> None:
    """Test the title gets translated."""
    hass.config.language = "de"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "AG",
        },
    )
    await hass.async_block_till_done()

    assert result2["title"] == "Antigua und Barbuda"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_single_combination_country_province(hass: HomeAssistant) -> None:
    """Test that configuring more than one instance is rejected."""
    data_de_step_1 = {
        CONF_COUNTRY: "DE",
    }
    data_de_step_2 = {
        CONF_PROVINCE: "BW",
    }
    data_al = {
        CONF_COUNTRY: "AG",
    }
    MockConfigEntry(
        domain=DOMAIN,
        data={**data_de_step_1, **data_de_step_2},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        data={**data_al, CONF_PROVINCE: None},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
    ).add_to_hass(hass)

    # Test for country without subdivisions
    result_al = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result_al = await hass.config_entries.flow.async_configure(
        result_al["flow_id"],
        data_al,
    )
    assert result_al["type"] is FlowResultType.ABORT
    assert result_al["reason"] == "already_configured"

    # Test for country with subdivisions
    result_de = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    result_de = await hass.config_entries.flow.async_configure(
        result_de["flow_id"],
        data_de_step_1,
    )
    assert result_de["type"] is FlowResultType.FORM

    result_de = await hass.config_entries.flow.async_configure(
        result_de["flow_id"],
        data_de_step_2,
    )
    assert result_de["type"] is FlowResultType.ABORT
    assert result_de["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_babel_unresolved_language(hass: HomeAssistant) -> None:
    """Test the config flow if using not babel supported language."""
    hass.config.language = "en-XX"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "AG",
        },
    )
    await hass.async_block_till_done()

    assert result["title"] == "Antigua & Barbuda"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "DE",
        },
    )
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "BW",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Germany, BW"
    assert result["data"] == {
        "country": "DE",
        "province": "BW",
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_babel_replace_dash_with_underscore(hass: HomeAssistant) -> None:
    """Test the config flow if using language with dash."""
    hass.config.language = "en-GB"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "AG",
        },
    )
    await hass.async_block_till_done()

    assert result["title"] == "Antigua & Barbuda"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "DE",
        },
    )
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "BW",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Germany, BW"
    assert result["data"] == {
        "country": "DE",
        "province": "BW",
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure(hass: HomeAssistant) -> None:
    """Test reconfigure flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={"country": "DE", "province": "BW"},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "NW",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert entry.title == "Germany, NW"
    assert entry.data == {"country": "DE", "province": "NW"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_with_categories(hass: HomeAssistant) -> None:
    """Test reconfigure flow with categories."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Unites States, TX",
        data={"country": "US", "province": "TX"},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "AL",
            CONF_CATEGORIES: [UNOFFICIAL],
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert entry.title == "United States, AL"
    assert entry.data == {CONF_COUNTRY: "US", CONF_PROVINCE: "AL"}
    assert entry.options == {
        CONF_CATEGORIES: ["unofficial"],
        CONF_LOCAL_ONLY: False,
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_incorrect_language(hass: HomeAssistant) -> None:
    """Test reconfigure flow default to English."""
    hass.config.language = "en-XX"

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={"country": "DE", "province": "BW"},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "NW",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert entry.title == "Germany, NW"
    assert entry.data == {"country": "DE", "province": "NW"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_entry_exists(hass: HomeAssistant) -> None:
    """Test reconfigure flow stops if other entry already exist."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={"country": "DE", "province": "BW"},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    entry2 = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, NW",
        data={"country": "DE", "province": "NW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry2.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "NW",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert entry.title == "Germany, BW"
    assert entry.data == {"country": "DE", "province": "BW"}


async def test_form_with_options(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the flow with configuring options."""
    await hass.config.async_set_time_zone("America/Chicago")
    zone = await dt_util.async_get_time_zone("America/Chicago")
    # Oct 31st is a Friday. Unofficial holiday as Halloween
    freezer.move_to(datetime(2024, 10, 31, 12, 0, 0, tzinfo=zone))

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_COUNTRY: "US",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROVINCE: "TX",
            CONF_CATEGORIES: [UNOFFICIAL],
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "United States, TX"
    assert result["data"] == {
        CONF_COUNTRY: "US",
        CONF_PROVINCE: "TX",
    }
    assert result["options"] == {
        CONF_CATEGORIES: ["unofficial"],
        CONF_LOCAL_ONLY: False,
    }

    state = hass.states.get("calendar.united_states_tx")
    assert state
    assert state.state == STATE_ON

    entries = hass.config_entries.async_entries(DOMAIN)
    entry = entries[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_CATEGORIES: []},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_CATEGORIES: [],
        CONF_LOCAL_ONLY: False,
    }

    state = hass.states.get("calendar.united_states_tx")
    assert state
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_abort_no_categories(hass: HomeAssistant) -> None:
    """Test the options flow abort if no categories to select."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "AG"},
        title="Antigua & Barbuda",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_categories"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_entry_exists(hass: HomeAssistant) -> None:
    """Test options flow stops if other entry already exist."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="United States, TX",
        data={CONF_COUNTRY: "US", CONF_PROVINCE: "TX"},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    entry2 = MockConfigEntry(
        domain=DOMAIN,
        title="United States, TX",
        data={CONF_COUNTRY: "US", CONF_PROVINCE: "TX"},
        options={CONF_CATEGORIES: [UNOFFICIAL], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry2.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_CATEGORIES: [UNOFFICIAL]},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.options == {}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_country_options(hass: HomeAssistant) -> None:
    """Test the country specific options are stored and used to find duplicates."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Sweden",
        data={CONF_COUNTRY: "SE", CONF_PROVINCE: None},
        options={
            CONF_CATEGORIES: [],
            CONF_LOCAL_ONLY: False,
            CONF_INCLUDE_SUNDAYS: False,
        },
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_COUNTRY: "SE"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "options"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_INCLUDE_SUNDAYS: True},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_COUNTRY: "SE", CONF_PROVINCE: None}
    assert result["options"] == {
        CONF_CATEGORIES: [],
        CONF_LOCAL_ONLY: False,
        CONF_INCLUDE_SUNDAYS: True,
    }

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_COUNTRY: "SE"},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_INCLUDE_SUNDAYS: False},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_country_options(hass: HomeAssistant) -> None:
    """Test the options flow for a country with options but no categories."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "AL"},
        options={CONF_ISLAMIC_SHOW_ESTIMATED: True},
        title="Albania",
        version=1,
        minor_version=3,
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_ISLAMIC_SHOW_ESTIMATED: False},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        CONF_CATEGORIES: [],
        CONF_LOCAL_ONLY: False,
        CONF_ISLAMIC_SHOW_ESTIMATED: False,
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_shows_saved_options(hass: HomeAssistant) -> None:
    """Test the reconfigure form shows the saved country options."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Sweden",
        data={CONF_COUNTRY: "SE"},
        options={CONF_INCLUDE_SUNDAYS: True},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_INCLUDE_SUNDAYS)
        is True
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_duplicate_of_entry_without_options(hass: HomeAssistant) -> None:
    """Test an entry from before the country options is found as a duplicate."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Sweden",
        data={CONF_COUNTRY: "SE"},
        version=1,
        minor_version=1,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_COUNTRY: "SE"},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_INCLUDE_SUNDAYS: False},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("user_input", "expected_province", "expected_options"),
    [
        pytest.param(
            {},
            None,
            {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
            id="country_only",
        ),
        pytest.param(
            {CONF_PROVINCE: "NW"},
            "NW",
            {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
            id="other_province",
        ),
        pytest.param(
            {CONF_PROVINCE: "BW", CONF_CATEGORIES: [CATHOLIC]},
            "BW",
            {CONF_CATEGORIES: [CATHOLIC], CONF_LOCAL_ONLY: False},
            id="other_categories",
        ),
        pytest.param(
            {CONF_PROVINCE: "BW", CONF_LOCAL_ONLY: True},
            "BW",
            {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True},
            id="local_only",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_different_calendar_of_same_country(
    hass: HomeAssistant,
    user_input: dict[str, Any],
    expected_province: str | None,
    expected_options: dict[str, Any],
) -> None:
    """Test calendars of one country can coexist, but not the same one twice."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: "DE"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_COUNTRY: "DE", CONF_PROVINCE: expected_province}
    assert result["options"] == expected_options

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: "DE"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("province", "local_only_shown"),
    [
        pytest.param("BW", True, id="province"),
        pytest.param(None, False, id="no_province"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_local_only_needs_province(
    hass: HomeAssistant, province: str | None, local_only_shown: bool
) -> None:
    """Test the options flow only offers local holidays for a province."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: province},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert (CONF_LOCAL_ONLY in result["data_schema"].schema) is local_only_shown


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_local_only(hass: HomeAssistant) -> None:
    """Test local holidays can be turned on in the options flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_LOCAL_ONLY: True}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_entry_saved_without_province(hass: HomeAssistant) -> None:
    """Test the options of an entry an older version saved without a province."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    ).add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany",
        data={CONF_COUNTRY: "DE"},
        options={CONF_CATEGORIES: [CATHOLIC]},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert CONF_LOCAL_ONLY not in result["data_schema"].schema

    # Without a province, it would be the same as the entry of the province
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CATEGORIES: []}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False}


async def test_options_province_removed_while_open(hass: HomeAssistant) -> None:
    """Test only local holidays is turned off if the province is removed meanwhile."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_LOCAL_ONLY in result["data_schema"].schema

    # Reconfigured in another window
    hass.config_entries.async_update_entry(
        entry, data={CONF_COUNTRY: "DE", CONF_PROVINCE: None}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False}


@pytest.mark.parametrize(
    ("province", "expected_result"),
    [
        pytest.param(None, (FlowResultType.CREATE_ENTRY, None), id="province_removed"),
        pytest.param(
            "BY",
            (FlowResultType.ABORT, "already_configured"),
            id="same_as_other_entry",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_reconfigured_during_lookup(
    hass: HomeAssistant,
    province: str | None,
    expected_result: tuple[FlowResultType, str | None],
) -> None:
    """Test the options are checked against the entry as it is after the lookup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BY",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BY"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True},
        version=1,
        minor_version=3,
    ).add_to_hass(hass)

    def reconfigure_during_lookup(country: str) -> HolidayBase:
        """Reconfigure the entry in another window while the defaults are looked up."""
        run_callback_threadsafe(
            hass.loop,
            partial(
                hass.config_entries.async_update_entry,
                entry,
                data={CONF_COUNTRY: "DE", CONF_PROVINCE: province},
            ),
        ).result()
        return country_holidays(country)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch(
        "homeassistant.components.holiday.config_flow.country_holidays",
        side_effect=reconfigure_during_lookup,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True}
        )

    assert (result["type"], result.get("reason")) == expected_result
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_local_only(hass: HomeAssistant) -> None:
    """Test local holidays can be turned on and categories removed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [CATHOLIC], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PROVINCE: "BW", CONF_LOCAL_ONLY: True}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True}


async def test_form_no_subdivision_sets_up_calendar(hass: HomeAssistant) -> None:
    """Test the calendar of a country without an options step is set up."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: "AG"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_COUNTRY: "AG", CONF_PROVINCE: None}
    assert result["options"] == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False}
    assert hass.states.get("calendar.antigua_barbuda")


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_local_only_needs_province(hass: HomeAssistant) -> None:
    """Test local holidays can only be turned on with a province."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: "DE"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCAL_ONLY: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_LOCAL_ONLY: "province_required"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_LOCAL_ONLY)
        is True
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PROVINCE: "BW", CONF_LOCAL_ONLY: True}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"}
    assert result["options"] == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_local_only_needs_province(hass: HomeAssistant) -> None:
    """Test local holidays must be turned off to remove the province."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCAL_ONLY: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_LOCAL_ONLY: "province_required"}
    assert (
        get_schema_suggested_value(result["data_schema"].schema, CONF_PROVINCE) is None
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCAL_ONLY: False}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.title == "Germany"
    assert entry.data == {CONF_COUNTRY: "DE", CONF_PROVINCE: None}
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False}


@pytest.mark.parametrize(
    ("minor_version", "data", "options", "user_input", "expected_result"),
    [
        pytest.param(
            2,
            {CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
            {},
            {CONF_PROVINCE: "BW"},
            (FlowResultType.ABORT, "already_configured"),
            id="same_province",
        ),
        pytest.param(
            2,
            {CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
            {CONF_CATEGORIES: [CATHOLIC]},
            {CONF_PROVINCE: "BW", CONF_CATEGORIES: [CATHOLIC]},
            (FlowResultType.ABORT, "already_configured"),
            id="same_categories",
        ),
        pytest.param(
            1,
            {CONF_COUNTRY: "NO", CONF_PROVINCE: "03"},
            {},
            {CONF_PROVINCE: "03"},
            (FlowResultType.ABORT, "already_configured"),
            id="default_country_option",
        ),
        pytest.param(
            2,
            {CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
            {},
            {},
            (FlowResultType.CREATE_ENTRY, None),
            id="country_only",
        ),
        pytest.param(
            2,
            {CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
            {},
            {CONF_PROVINCE: "BW", CONF_LOCAL_ONLY: True},
            (FlowResultType.CREATE_ENTRY, None),
            id="local_only",
        ),
        pytest.param(
            1,
            {CONF_COUNTRY: "NO", CONF_PROVINCE: "03"},
            {},
            {CONF_PROVINCE: "03", CONF_INCLUDE_SUNDAYS: True},
            (FlowResultType.CREATE_ENTRY, None),
            id="other_country_option",
        ),
        pytest.param(
            3,
            {CONF_COUNTRY: "DE"},
            {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True},
            {},
            (FlowResultType.ABORT, "already_configured"),
            id="local_only_saved_without_province",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_entry_not_migrated(
    hass: HomeAssistant,
    minor_version: int,
    data: dict[str, str],
    options: dict[str, Any],
    user_input: dict[str, Any],
    expected_result: tuple[FlowResultType, str | None],
) -> None:
    """Test a disabled entry that misses some settings is compared with its defaults."""
    MockConfigEntry(
        domain=DOMAIN,
        data=data,
        options=options,
        version=1,
        minor_version=minor_version,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: data[CONF_COUNTRY]}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert (result["type"], result.get("reason")) == expected_result


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_duplicate_of_entry_not_migrated(
    hass: HomeAssistant,
) -> None:
    """Test reconfigure stops if a disabled entry that isn't migrated is the same."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Germany, NW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "NW"},
        version=1,
        minor_version=2,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PROVINCE: "NW"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_options_duplicate_of_entry_not_migrated(hass: HomeAssistant) -> None:
    """Test the options flow stops if a disabled entry that isn't migrated is the same."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False},
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="Germany, BW",
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_CATEGORIES: [CATHOLIC]},
        version=1,
        minor_version=2,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CATEGORIES: [CATHOLIC]}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.options == {CONF_CATEGORIES: [], CONF_LOCAL_ONLY: False}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_no_subdivision_duplicate_of_entry_not_migrated(
    hass: HomeAssistant,
) -> None:
    """Test a disabled entry of a country without options step is a duplicate."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "AG"},
        version=1,
        minor_version=1,
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COUNTRY: "AG"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
