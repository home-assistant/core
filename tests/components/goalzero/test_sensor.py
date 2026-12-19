"""Sensor tests for the Goalzero integration."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import async_init_integration


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test we get sensor data."""
    with patch("homeassistant.components.goalzero.PLATFORMS", [Platform.SENSOR]):
        entry = await async_init_integration(hass, aioclient_mock)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
