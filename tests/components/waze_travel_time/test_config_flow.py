"""Test the Waze Travel Time config flow."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.waze_travel_time.config_flow import WazeConfigFlow
from homeassistant.components.waze_travel_time.const import (
    CONF_AVOID_FERRIES,
    CONF_AVOID_HIGHWAYS,
    CONF_AVOID_SUBSCRIPTION_ROADS,
    CONF_AVOID_TOLL_ROADS,
    CONF_BASE_COORDINATES,
    CONF_DESTINATION,
    CONF_EXCL_FILTER,
    CONF_INCL_FILTER,
    CONF_ORIGIN,
    CONF_REALTIME,
    CONF_TIME_DELTA,
    CONF_UNITS,
    CONF_VEHICLE_TYPE,
    DEFAULT_NAME,
    DEFAULT_OPTIONS,
    DOMAIN,
    IMPERIAL_UNITS,
)
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME, CONF_REGION
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import get_default_options
from .const import CONFIG_FLOW_USER_INPUT, MOCK_CONFIG


@pytest.mark.usefixtures("validate_config_entry")
async def test_minimum_fields(hass: HomeAssistant) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        CONFIG_FLOW_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == DEFAULT_NAME
    assert result2["data"] == {
        CONF_NAME: DEFAULT_NAME,
        CONF_ORIGIN: "location1",
        CONF_DESTINATION: "location2",
        CONF_REGION: "US",
    }


@pytest.mark.usefixtures("mock_update")
async def test_reconfigure(hass: HomeAssistant) -> None:
    """Test reconfigure flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        options=DEFAULT_OPTIONS,
        version=WazeConfigFlow.VERSION,
        minor_version=WazeConfigFlow.MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    reconfigure_result = await entry.start_reconfigure_flow(hass)
    assert reconfigure_result["type"] is FlowResultType.FORM
    assert reconfigure_result["step_id"] == "user"

    user_step_result = await hass.config_entries.flow.async_configure(
        reconfigure_result["flow_id"],
        {
            CONF_NAME: DEFAULT_NAME,
            CONF_ORIGIN: "location3",
            CONF_DESTINATION: "location4",
            CONF_REGION: "us",
        },
    )
    assert user_step_result["type"] is FlowResultType.ABORT
    assert user_step_result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.data == {
        CONF_NAME: DEFAULT_NAME,
        CONF_ORIGIN: "location3",
        CONF_DESTINATION: "location4",
        CONF_REGION: "US",
    }


@pytest.mark.usefixtures("mock_update")
async def test_options(hass: HomeAssistant) -> None:
    """Test options flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        options=get_default_options(hass),
        version=WazeConfigFlow.VERSION,
        minor_version=WazeConfigFlow.MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id, data=None)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_AVOID_FERRIES: True,
            CONF_AVOID_HIGHWAYS: True,
            CONF_AVOID_SUBSCRIPTION_ROADS: True,
            CONF_AVOID_TOLL_ROADS: True,
            CONF_BASE_COORDINATES: {
                CONF_LATITUDE: 1.123,
                CONF_LONGITUDE: -1.123,
            },
            CONF_EXCL_FILTER: ["ExcludeThis"],
            CONF_INCL_FILTER: ["IncludeThis"],
            CONF_REALTIME: False,
            CONF_TIME_DELTA: {"hours": 1, "minutes": 30},
            CONF_UNITS: IMPERIAL_UNITS,
            CONF_VEHICLE_TYPE: "taxi",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ""
    assert result["data"] == {
        CONF_AVOID_FERRIES: True,
        CONF_AVOID_HIGHWAYS: True,
        CONF_AVOID_SUBSCRIPTION_ROADS: True,
        CONF_AVOID_TOLL_ROADS: True,
        CONF_BASE_COORDINATES: {
            CONF_LATITUDE: 1.123,
            CONF_LONGITUDE: -1.123,
        },
        CONF_EXCL_FILTER: ["ExcludeThis"],
        CONF_INCL_FILTER: ["IncludeThis"],
        CONF_REALTIME: False,
        CONF_TIME_DELTA: {"hours": 1, "minutes": 30},
        CONF_UNITS: IMPERIAL_UNITS,
        CONF_VEHICLE_TYPE: "taxi",
    }

    assert entry.options == {
        CONF_AVOID_FERRIES: True,
        CONF_AVOID_HIGHWAYS: True,
        CONF_AVOID_SUBSCRIPTION_ROADS: True,
        CONF_AVOID_TOLL_ROADS: True,
        CONF_BASE_COORDINATES: {
            CONF_LATITUDE: 1.123,
            CONF_LONGITUDE: -1.123,
        },
        CONF_EXCL_FILTER: ["ExcludeThis"],
        CONF_INCL_FILTER: ["IncludeThis"],
        CONF_REALTIME: False,
        CONF_TIME_DELTA: {"hours": 1, "minutes": 30},
        CONF_UNITS: IMPERIAL_UNITS,
        CONF_VEHICLE_TYPE: "taxi",
    }


@pytest.mark.usefixtures("validate_config_entry")
async def test_dupe(hass: HomeAssistant) -> None:
    """Test setting up the same entry data twice is OK."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        CONFIG_FLOW_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        CONFIG_FLOW_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY


async def test_invalid_config_entry(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    invalidate_config_entry: MagicMock,
) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        CONFIG_FLOW_USER_INPUT,
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "cannot_connect"}

    assert "Error trying to validate entry" in caplog.text

    invalidate_config_entry.side_effect = None

    result3 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        CONFIG_FLOW_USER_INPUT,
    )
    await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_update")
async def test_reset_filters(hass: HomeAssistant) -> None:
    """Test resetting inclusive and exclusive filters to an empty list."""
    options = {**DEFAULT_OPTIONS}
    options[CONF_INCL_FILTER] = ["test"]
    options[CONF_EXCL_FILTER] = ["test"]
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        options=options,
        entry_id="test",
        version=WazeConfigFlow.VERSION,
        minor_version=WazeConfigFlow.MINOR_VERSION,
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(
        config_entry.entry_id, data=None
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_AVOID_FERRIES: True,
            CONF_AVOID_HIGHWAYS: True,
            CONF_AVOID_SUBSCRIPTION_ROADS: True,
            CONF_AVOID_TOLL_ROADS: True,
            CONF_REALTIME: False,
            CONF_UNITS: IMPERIAL_UNITS,
            CONF_VEHICLE_TYPE: "taxi",
        },
    )

    assert config_entry.options == {
        CONF_AVOID_FERRIES: True,
        CONF_AVOID_HIGHWAYS: True,
        CONF_AVOID_SUBSCRIPTION_ROADS: True,
        CONF_AVOID_TOLL_ROADS: True,
        CONF_EXCL_FILTER: [],
        CONF_INCL_FILTER: [],
        CONF_REALTIME: False,
        CONF_TIME_DELTA: {"minutes": 0},
        CONF_UNITS: IMPERIAL_UNITS,
        CONF_VEHICLE_TYPE: "taxi",
    }


@pytest.mark.usefixtures("mock_update")
async def test_reset_base_coordinates(hass: HomeAssistant) -> None:
    """Test clearing base coordinates in the options flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        options=get_default_options(hass),
        version=WazeConfigFlow.VERSION,
        minor_version=WazeConfigFlow.MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id, data=None)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_AVOID_FERRIES: False,
            CONF_AVOID_HIGHWAYS: False,
            CONF_AVOID_SUBSCRIPTION_ROADS: False,
            CONF_AVOID_TOLL_ROADS: False,
            CONF_REALTIME: True,
            CONF_UNITS: IMPERIAL_UNITS,
            CONF_VEHICLE_TYPE: "taxi",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_BASE_COORDINATES not in entry.options
