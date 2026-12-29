"""The sensor tests for the QNAP QSW platform."""

from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.qnap_qsw.const import DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .util import async_init_integration, init_config_entry


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_qnap_qsw_create_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test creation of sensors."""

    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2024-07-25 12:00:00+00:00")
    config_entry = init_config_entry(hass)
    with patch("homeassistant.components.qnap_qsw.PLATFORMS", [Platform.SENSOR]):
        await async_init_integration(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_cleanup_deprecated_uptime_seconds(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test cleanup of the Uptime seconds sensor entity."""
    original_id = "sensor.qsw_m408_4c_uptime_seconds"
    domain = Platform.SENSOR

    config_entry = init_config_entry(hass)

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=original_id,
        config_entry=config_entry,
        suggested_object_id=original_id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id)

    await async_init_integration(hass, config_entry=config_entry)
