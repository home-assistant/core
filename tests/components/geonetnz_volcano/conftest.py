"""Configuration for GeoNet NZ Volcano tests."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.geonetnz_volcano import DOMAIN
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_UNIT_SYSTEM,
)


@pytest.fixture
def config_entry():
    """Create a mock GeoNet NZ Volcano config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_LOCATION: {
                CONF_LATITUDE: -41.2,
                CONF_LONGITUDE: 174.7,
                CONF_RADIUS: 25000,
            },
            CONF_UNIT_SYSTEM: "metric",
        },
        title="-41.2, 174.7",
        unique_id="-41.2, 174.7",
        version=2,
    )
