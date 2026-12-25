"""Define tests for the GeoNet NZ Quakes config flow."""

from unittest.mock import patch

from pytest_homeassistant.common import get_schema_suggested_value

from homeassistant import config_entries
from homeassistant.components.geonetnz_quakes import (
    CONF_MINIMUM_MAGNITUDE,
    CONF_MMI,
    DEFAULT_RADIUS,
    DOMAIN,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_UNIT_SYSTEM,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


async def test_duplicate_error(hass: HomeAssistant, config_entry) -> None:
    """Test that errors are shown when duplicates are added."""

    conf = {
        CONF_LOCATION: {CONF_LATITUDE: -41.2, CONF_LONGITUDE: 174.7, CONF_RADIUS: 25}
    }
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], conf)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_show_form(hass: HomeAssistant) -> None:
    """Test that the form is served with no input."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_step_import(hass: HomeAssistant) -> None:
    """Test that the import step works."""
    conf = {
        CONF_LOCATION: {
            CONF_LATITUDE: -41.2,
            CONF_LONGITUDE: 174.7,
            CONF_RADIUS: 25000,
        },
        CONF_UNIT_SYSTEM: "metric",
        CONF_MMI: 2,
        CONF_MINIMUM_MAGNITUDE: 2.5,
    }

    with (
        patch(
            "homeassistant.components.geonetnz_quakes.async_setup_entry",
            return_value=None,
        ),
        patch(
            "homeassistant.components.geonetnz_quakes.async_setup", return_value=True
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data=conf
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "-41.2, 174.7"
    assert result["data"] == {
        CONF_LOCATION: {
            CONF_LATITUDE: -41.2,
            CONF_LONGITUDE: 174.7,
            CONF_RADIUS: 25000,
        },
        CONF_MMI: 2,
        CONF_UNIT_SYSTEM: "metric",
        CONF_MINIMUM_MAGNITUDE: 2.5,
    }
    assert result["result"].unique_id == "-41.2, 174.7"


async def test_step_user(hass: HomeAssistant) -> None:
    """Test that the user step works."""

    conf = {
        CONF_LOCATION: {
            CONF_LATITUDE: -41.2,
            CONF_LONGITUDE: 174.7,
            CONF_RADIUS: 25000,
        },
        CONF_MMI: 4,
    }

    with (
        patch(
            "homeassistant.components.geonetnz_quakes.async_setup_entry",
            return_value=None,
        ),
        patch(
            "homeassistant.components.geonetnz_quakes.async_setup", return_value=True
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert get_schema_suggested_value(
            result["data_schema"].schema,
            CONF_LOCATION,
        ) == {
            CONF_LATITUDE: hass.config.latitude,
            CONF_LONGITUDE: hass.config.longitude,
            CONF_RADIUS: DEFAULT_RADIUS,
        }

        result = await hass.config_entries.flow.async_configure(result["flow_id"], conf)
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == "-41.2, 174.7"
        assert result["data"] == {
            CONF_LOCATION: {
                CONF_LATITUDE: -41.2,
                CONF_LONGITUDE: 174.7,
                CONF_RADIUS: 25000,
            },
            CONF_MMI: 4,
            CONF_MINIMUM_MAGNITUDE: 0.0,
        }
        assert result["result"].unique_id == "-41.2, 174.7"
