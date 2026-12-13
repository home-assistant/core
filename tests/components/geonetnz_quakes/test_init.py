"""Define tests for the GeoNet NZ Quakes general setup."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.geonetnz_quakes.const import (
    CONF_MINIMUM_MAGNITUDE,
    CONF_MMI,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState, async_setup_component
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)


async def test_component_unload_config_entry(hass: HomeAssistant, config_entry) -> None:
    """Test that loading and unloading of a config entry works."""
    config_entry.add_to_hass(hass)
    with patch(
        "aio_geojson_geonetnz_quakes.GeonetnzQuakesFeedManager.update"
    ) as mock_feed_manager_update:
        # Load config entry.
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert mock_feed_manager_update.call_count == 1

        # Unload config entry.
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()


async def test_import(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test yaml import."""
    with patch("aio_geojson_geonetnz_quakes.GeonetnzQuakesFeedManager.update"):
        await async_setup_component(
            hass,
            DOMAIN,
            {
                DOMAIN: {
                    CONF_LATITUDE: -41.2,
                    CONF_LONGITUDE: 174.7,
                    CONF_RADIUS: 25,
                    CONF_MMI: 2,
                    CONF_MINIMUM_MAGNITUDE: 2.5,
                },
            },
        )

    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(
        domain=HOMEASSISTANT_DOMAIN,
        issue_id=f"deprecated_yaml_{DOMAIN}",
    )


@pytest.mark.parametrize(
    ("units", "radius"),
    [
        pytest.param(US_CUSTOMARY_SYSTEM, 40233.6, id="unhinged"),
        pytest.param(METRIC_SYSTEM, 25000, id="normal"),
    ],
)
async def test_migrate_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    units: UnitSystem,
    radius: float,
) -> None:
    """Test migration of config entry."""
    hass.config.units = units
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_LATITUDE: -41.2,
            CONF_LONGITUDE: 174.7,
            CONF_RADIUS: 25,
            CONF_MMI: 4,
            CONF_MINIMUM_MAGNITUDE: 0.0,
        },
        title="-41.2, 174.7",
        unique_id="-41.2, 174.7",
    )
    config_entry.add_to_hass(hass)
    with patch("aio_geojson_geonetnz_quakes.GeonetnzQuakesFeedManager.update"):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.data == {
        CONF_MMI: 4,
        CONF_MINIMUM_MAGNITUDE: 0.0,
        CONF_LOCATION: {
            CONF_LATITUDE: -41.2,
            CONF_LONGITUDE: 174.7,
            CONF_RADIUS: radius,
        },
    }
