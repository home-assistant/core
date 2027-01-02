"""Tests for Deutscher Wetterdienst (DWD) Weather Warnings config flow."""

from typing import Final
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.dwd_weather_warnings.const import (
    CONF_REGION_DEVICE_TRACKER,
    CONF_REGION_IDENTIFIER,
    DOMAIN,
)
from homeassistant.components.dwd_weather_warnings.exceptions import (
    CoordinatesNotFoundError,
    EntityNotFoundError,
)
from homeassistant.components.dwd_weather_warnings.util import get_position_data
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import STATE_HOME, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

DEMO_CONFIG_ENTRY_REGION: Final = {
    CONF_REGION_IDENTIFIER: "807111000",
}

DEMO_CONFIG_ENTRY_GPS: Final = {
    CONF_REGION_DEVICE_TRACKER: "device_tracker.test_gps",
}

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def test_registry_entry_not_found_error_is_translated(
    hass: HomeAssistant,
) -> None:
    """Test that a missing registry entry has a translated exception."""
    with pytest.raises(EntityNotFoundError) as err:
        get_position_data(hass, "missing")

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "registry_entry_not_found"
    assert err.value.translation_placeholders == {"registry_id": "missing"}


async def test_entity_not_found_error_is_translated(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that a missing device tracker state has a translated exception."""
    entry = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, "uuid", suggested_object_id="test_gps"
    )

    with pytest.raises(EntityNotFoundError) as err:
        get_position_data(hass, entry.id)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "entity_not_found"
    assert err.value.translation_placeholders == {"entity_id": entry.entity_id}


async def test_coordinates_not_found_error_is_translated(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that missing tracker coordinates have a translated exception."""
    entry = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, "uuid", suggested_object_id="test_gps"
    )
    hass.states.async_set(entry.entity_id, STATE_HOME)

    with pytest.raises(CoordinatesNotFoundError) as err:
        get_position_data(hass, entry.id)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "coordinates_not_found"
    assert err.value.translation_placeholders == {"entity_id": entry.entity_id}


async def test_create_entry_region(
    hass: HomeAssistant,
    mock_dwdwfsapi: MagicMock,
    mock_dwdwfsapi_class: MagicMock,
) -> None:
    """Test that the full config flow works for a region identifier."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM

    mock_dwdwfsapi.__bool__.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_REGION
    )

    # Test for invalid region identifier.
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_identifier"}

    mock_dwdwfsapi.__bool__.return_value = True
    mock_dwdwfsapi.warncell_id = 807111000
    mock_dwdwfsapi.warncell_name = "Test region"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_REGION
    )
    mock_dwdwfsapi_class.assert_called_with(identifier="807111000", timeout=30.0)

    # Test for successfully created entry.
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test region"
    assert result["data"] == {
        CONF_REGION_IDENTIFIER: "807111000",
    }
    assert result["result"].unique_id == "807111000"


async def test_create_entry_gps(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_dwdwfsapi: MagicMock,
    mock_dwdwfsapi_class: MagicMock,
) -> None:
    """Test that the full config flow works for a device tracker."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM

    # Test for missing registry entry error.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_GPS
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "entity_not_found"}

    # Test for missing device tracker error.
    registry_entry = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, "uuid", suggested_object_id="test_gps"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_GPS
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "entity_not_found"}

    # Test for missing attribute error.
    hass.states.async_set(
        DEMO_CONFIG_ENTRY_GPS[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {EntityStateAttribute.LONGITUDE: 7.610263},
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_GPS
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "attribute_not_found"}

    # Test for invalid provided identifier.
    hass.states.async_set(
        DEMO_CONFIG_ENTRY_GPS[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )

    mock_dwdwfsapi.__bool__.return_value = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_GPS
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_identifier"}

    # Test for successfully created entry.
    mock_dwdwfsapi.__bool__.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_GPS
    )
    mock_dwdwfsapi_class.assert_called_with(
        identifier=(50.180454, 7.610263), timeout=30.0
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test_gps"
    assert result["data"] == {
        CONF_REGION_DEVICE_TRACKER: registry_entry.id,
    }
    assert result["result"].unique_id == registry_entry.id


async def test_config_flow_already_configured_by_region_unique_id(
    hass: HomeAssistant, mock_dwdwfsapi: MagicMock
) -> None:
    """Test aborting if the canonical warncell ID is already configured."""
    mock_dwdwfsapi.warncell_id = 807111000
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REGION_IDENTIFIER: "different identifier"},
        unique_id=str(mock_dwdwfsapi.warncell_id),
        version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_REGION
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_config_flow_already_configured_by_tracker_unique_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_dwdwfsapi: MagicMock
) -> None:
    """Test aborting if a device tracker is already configured."""
    registry_entry = entity_registry.async_get_or_create(
        "device_tracker", DOMAIN, "uuid", suggested_object_id="test_gps"
    )
    hass.states.async_set(
        DEMO_CONFIG_ENTRY_GPS[CONF_REGION_DEVICE_TRACKER],
        STATE_HOME,
        {
            EntityStateAttribute.LATITUDE: 50.180454,
            EntityStateAttribute.LONGITUDE: 7.610263,
        },
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REGION_DEVICE_TRACKER: registry_entry.id},
        unique_id=registry_entry.id,
        version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_GPS
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_config_flow_already_configured_by_raw_identifier(
    hass: HomeAssistant, mock_dwdwfsapi: MagicMock
) -> None:
    """Test aborting unmigrated entries by their raw region identifier."""
    identifier = "Stadt Koblenz"
    mock_dwdwfsapi.warncell_id = 807111000
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REGION_IDENTIFIER: identifier},
        unique_id=identifier,
        version=1,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_REGION_IDENTIFIER: identifier},
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_config_flow_with_errors(
    hass: HomeAssistant, mock_dwdwfsapi: MagicMock
) -> None:
    """Test error scenarios during the configuration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM

    # Test error for empty input data.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_identifier"}

    # Test error for setting both options during configuration.
    demo_input = DEMO_CONFIG_ENTRY_REGION.copy()
    demo_input.update(DEMO_CONFIG_ENTRY_GPS.copy())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=demo_input,
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "ambiguous_identifier"}

    mock_dwdwfsapi.warncell_id = 807111000
    mock_dwdwfsapi.warncell_name = "Test region"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_REGION
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
