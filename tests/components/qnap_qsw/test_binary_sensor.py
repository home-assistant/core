"""The binary sensor tests for the QNAP QSW platform."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .util import async_init_integration, init_config_entry


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_qnap_qsw_create_binary_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test creation of binary sensors."""

    config_entry = init_config_entry(hass)
    with patch("homeassistant.components.qnap_qsw.PLATFORMS", [Platform.BINARY_SENSOR]):
        await async_init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)
