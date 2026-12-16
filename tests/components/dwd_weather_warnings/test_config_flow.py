"""Tests for Deutscher Wetterdienst (DWD) Weather Warnings config flow."""

import asyncio
from contextlib import suppress
from typing import Final
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.dwd_weather_warnings.const import (
    CONF_REGION_DEVICE_TRACKER,
    CONF_REGION_IDENTIFIER,
    DOMAIN,
)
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


async def test_create_entry_region(
    hass: HomeAssistant, mock_dwdwfsapi: MagicMock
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
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_REGION
    )

    # Test for successfully created entry.
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "807111000"
    assert result["data"] == {
        CONF_REGION_IDENTIFIER: "807111000",
    }
    assert result["result"].unique_id == "807111000"


async def test_create_entry_gps(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, mock_dwdwfsapi: MagicMock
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

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "test_gps"
    assert result["data"] == {
        CONF_REGION_DEVICE_TRACKER: registry_entry.id,
    }
    assert result["result"].unique_id == registry_entry.id


async def test_config_flow_already_configured(
    hass: HomeAssistant, mock_dwdwfsapi: MagicMock
) -> None:
    """Test aborting if the warncell ID / name is already configured."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=DEMO_CONFIG_ENTRY_REGION.copy(),
        unique_id=DEMO_CONFIG_ENTRY_REGION[CONF_REGION_IDENTIFIER],
    )
    entry.add_to_hass(hass)

    # Start configuration of duplicate entry.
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


async def test_config_flow_concurrent_duplicate_aliases(
    hass: HomeAssistant,
) -> None:
    """Test concurrent aliases for the same warncell create one entry."""
    first_identifier = "807111000"
    second_identifier = "Stadt Koblenz"
    existing_identifier = "Unrelated Region"
    initial_api_calls = 0
    initial_api_calls_started = asyncio.Event()
    existing_lookup_calls = 0
    existing_lookup_calls_started = asyncio.Event()

    existing_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REGION_IDENTIFIER: existing_identifier},
        unique_id=existing_identifier,
    )
    existing_entry.add_to_hass(hass)

    apis = {
        first_identifier: MagicMock(warncell_id=807111000),
        second_identifier: MagicMock(warncell_id=807111000),
        existing_identifier: MagicMock(warncell_id=999999),
    }

    async def add_executor_job(_target: object, identifier: str) -> MagicMock:
        nonlocal initial_api_calls, existing_lookup_calls
        if identifier in (first_identifier, second_identifier):
            initial_api_calls += 1
            if initial_api_calls <= 2:
                if initial_api_calls == 2:
                    initial_api_calls_started.set()
                await initial_api_calls_started.wait()
        elif identifier == existing_identifier:
            existing_lookup_calls += 1
            if existing_lookup_calls == 2:
                existing_lookup_calls_started.set()
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    existing_lookup_calls_started.wait(), timeout=0.1
                )
        return apis[identifier]

    first_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    second_result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch.object(
        hass,
        "async_add_executor_job",
        side_effect=add_executor_job,
    ):
        results = await asyncio.gather(
            hass.config_entries.flow.async_configure(
                first_result["flow_id"],
                user_input={CONF_REGION_IDENTIFIER: first_identifier},
            ),
            hass.config_entries.flow.async_configure(
                second_result["flow_id"],
                user_input={CONF_REGION_IDENTIFIER: second_identifier},
            ),
        )

    await hass.async_block_till_done()
    assert sorted((result["type"], result.get("reason")) for result in results) == [
        (FlowResultType.ABORT, "already_configured"),
        (FlowResultType.CREATE_ENTRY, None),
    ]
    alias_entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.unique_id in (first_identifier, second_identifier)
    ]
    assert len(alias_entries) == 1


async def test_config_flow_already_configured_by_alias(
    hass: HomeAssistant, mock_dwdwfsapi: MagicMock
) -> None:
    """Test aborting if an alias of a configured warncell is selected."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REGION_DEVICE_TRACKER: "device_tracker.test_gps"},
        unique_id="test_gps",
    )
    entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REGION_IDENTIFIER: "Stadt Koblenz"},
        unique_id="Stadt Koblenz",
    )
    entry.add_to_hass(hass)
    mock_dwdwfsapi.warncell_id = 807111000

    # Start configuration of duplicate entry.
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


@pytest.mark.usefixtures("mock_dwdwfsapi")
async def test_config_flow_with_errors(hass: HomeAssistant) -> None:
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

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=DEMO_CONFIG_ENTRY_REGION
    )

    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
