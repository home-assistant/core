"""Common fixtures for Whirlpool Infrared tests."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.infrared import (
    EMITTER_ENTITY_ID as MOCK_INFRARED_EMITTER_ENTITY_ID,
    RECEIVER_ENTITY_ID as MOCK_INFRARED_RECEIVER_ENTITY_ID,
)
from pytest_homeassistant.components.infrared.common import (
    MockInfraredEmitterEntity,
    MockInfraredReceiverEntity,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.whirlpool_infrared import PLATFORMS
from homeassistant.components.whirlpool_infrared.const import (
    CONF_HVAC_MODES,
    CONF_INFRARED_EMITTER_ENTITY_ID,
    CONF_INFRARED_RECEIVER_ENTITY_ID,
    DOMAIN,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

ENTRY_ID = "01JTEST000000000000000WLP1"


@pytest.fixture
def hvac_modes() -> list[HVACMode]:
    """Return configured HVAC modes."""
    return [HVACMode.HEAT_COOL, HVACMode.COOL, HVACMode.DRY, HVACMode.FAN_ONLY]


@pytest.fixture
def has_receiver() -> bool:
    """Return whether an IR receiver is configured."""
    return True


@pytest.fixture
def mock_config_entry(
    hvac_modes: list[HVACMode],
    has_receiver: bool,
) -> MockConfigEntry:
    """Return a mock Whirlpool Infrared config entry."""
    data: dict[str, Any] = {
        CONF_INFRARED_EMITTER_ENTITY_ID: MOCK_INFRARED_EMITTER_ENTITY_ID,
        CONF_HVAC_MODES: hvac_modes,
    }
    if has_receiver:
        data[CONF_INFRARED_RECEIVER_ENTITY_ID] = MOCK_INFRARED_RECEIVER_ENTITY_ID
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        title="Whirlpool AC via Test IR emitter",
        data=data,
    )


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms under test."""
    return PLATFORMS


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    mock_infrared_receiver_entity: MockInfraredReceiverEntity,
    platforms: list[Platform],
) -> MockConfigEntry:
    """Set up Whirlpool Infrared with mocked emitter and receiver."""
    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.whirlpool_infrared.PLATFORMS", platforms):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    return mock_config_entry
