"""Tests for Islamic Prayer Times config flow."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.islamic_prayer_times.const import (
    CONF_CALC_METHOD,
    CONF_DHUHR_OFFSET,
    CONF_FAJR_ANGLE,
    CONF_FAJR_OFFSET,
    CONF_ISHA_ANGLE,
    CONF_ISHA_CALENDAR_END,
    CONF_LAT_ADJ_METHOD,
    CONF_MAGHRIB_ANGLE,
    CONF_MAGHRIB_OFFSET,
    CONF_MIDNIGHT_MODE,
    CONF_OFFSETS,
    CONF_SCHOOL,
    CONF_SUNRISE_OFFSET,
    DOMAIN,
    NAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import MOCK_CONFIG, MOCK_USER_INPUT

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def test_flow_works(hass: HomeAssistant) -> None:
    """Test user config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=MOCK_USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == NAME
    assert result["result"].unique_id == "12.34-23.45"


@pytest.mark.parametrize("isha_end", ["first_third", "half_night", "next_fajr"])
async def test_options(hass: HomeAssistant, isha_end: str) -> None:
    """Test updating options."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Islamic Prayer Times",
        data=MOCK_CONFIG,
        options={CONF_CALC_METHOD: "isna"},
        version=1,
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_CALC_METHOD: "makkah",
            CONF_ISHA_CALENDAR_END: isha_end,
            CONF_LAT_ADJ_METHOD: "one_seventh",
            CONF_SCHOOL: "hanafi",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CALC_METHOD] == "makkah"
    assert result["data"][CONF_LAT_ADJ_METHOD] == "one_seventh"
    assert result["data"][CONF_MIDNIGHT_MODE] == "standard"
    assert result["data"][CONF_SCHOOL] == "hanafi"
    assert entry.options[CONF_ISHA_CALENDAR_END] == isha_end

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["data_schema"]({})[CONF_ISHA_CALENDAR_END] == isha_end


async def test_integration_already_configured(hass: HomeAssistant) -> None:
    """Test integration is already configured."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, options={}, unique_id="12.34-23.45"
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=MOCK_USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_custom_angles_and_offsets(hass: HomeAssistant) -> None:
    """Test custom calculation method angles step and minute offsets."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Islamic Prayer Times",
        data=MOCK_CONFIG,
        options={CONF_CALC_METHOD: "turkey"},
        version=1,
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_CALC_METHOD: "custom",
            CONF_OFFSETS: {
                CONF_SUNRISE_OFFSET: -7,
                CONF_DHUHR_OFFSET: 5,
                CONF_MAGHRIB_OFFSET: 7,
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_FAJR_ANGLE: 18.0,
            CONF_ISHA_ANGLE: 16.0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CALC_METHOD] == "custom"
    assert result["data"][CONF_FAJR_ANGLE] == 18.0
    assert result["data"][CONF_ISHA_ANGLE] == 16.0
    assert result["data"][CONF_OFFSETS][CONF_SUNRISE_OFFSET] == -7
    assert result["data"][CONF_OFFSETS][CONF_DHUHR_OFFSET] == 5
    assert result["data"][CONF_OFFSETS][CONF_MAGHRIB_OFFSET] == 7


async def test_options_invalid_offsets_rejected(hass: HomeAssistant) -> None:
    """Test offsets that invert prayer windows are rejected on init and custom steps."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Islamic Prayer Times",
        data=MOCK_CONFIG,
        options={CONF_CALC_METHOD: "isna"},
        version=1,
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_CALC_METHOD: "isna",
            CONF_OFFSETS: {
                CONF_FAJR_OFFSET: 60,
                CONF_SUNRISE_OFFSET: -60,
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": "invalid_prayer_times"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_CALC_METHOD: "custom",
            CONF_OFFSETS: {
                CONF_FAJR_OFFSET: 60,
                CONF_SUNRISE_OFFSET: -60,
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_FAJR_ANGLE: 18.0,
            CONF_ISHA_ANGLE: 16.0,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom"
    assert result["errors"] == {"base": "invalid_prayer_times"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_FAJR_ANGLE: 18.0,
            CONF_ISHA_ANGLE: 16.0,
            CONF_OFFSETS: {
                CONF_FAJR_OFFSET: 50,
                CONF_SUNRISE_OFFSET: -50,
            },
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom"
    assert result["errors"] == {"base": "invalid_prayer_times"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_FAJR_ANGLE: 18.0,
            CONF_ISHA_ANGLE: 16.0,
            CONF_OFFSETS: {
                CONF_FAJR_OFFSET: 0,
                CONF_SUNRISE_OFFSET: 0,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CALC_METHOD] == "custom"
    assert result["data"][CONF_FAJR_ANGLE] == 18.0
    assert result["data"][CONF_OFFSETS][CONF_FAJR_OFFSET] == 0
    assert result["data"][CONF_OFFSETS][CONF_SUNRISE_OFFSET] == 0


async def test_options_invalid_custom_angles_rejected(hass: HomeAssistant) -> None:
    """Test custom angles that invert prayer windows are rejected until corrected."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Islamic Prayer Times",
        data=MOCK_CONFIG,
        options={CONF_CALC_METHOD: "custom"},
        version=1,
        minor_version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_CALC_METHOD: "custom"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_FAJR_ANGLE: 18.0,
            CONF_MAGHRIB_ANGLE: 20.0,
            CONF_ISHA_ANGLE: 16.0,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "custom"
    assert result["errors"] == {"base": "invalid_prayer_times"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_FAJR_ANGLE: 18.0,
            CONF_ISHA_ANGLE: 16.0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CALC_METHOD] == "custom"
    assert result["data"][CONF_FAJR_ANGLE] == 18.0
    assert CONF_MAGHRIB_ANGLE not in result["data"]
