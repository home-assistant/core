"""Tests for JVC Projector select platform."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from jvcprojector import JvcProjectorTimeoutError, command as cmd
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.jvc_projector.coordinator import (
    INTERVAL_FAST,
    INTERVAL_SLOW,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNKNOWN, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

INPUT_ENTITY_ID = "select.jvc_projector_input"
HDR_PROCESSING_ENTITY_ID = "select.jvc_projector_hdr_processing"
HDR_SENSOR_ENTITY_ID = "sensor.jvc_projector_hdr"
MOTION_ENHANCE_ENTITY_ID = "select.jvc_projector_motion_enhance"


async def test_input_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_device: MagicMock,
    mock_integration: MockConfigEntry,
) -> None:
    """Test input select."""
    entity = hass.states.get(INPUT_ENTITY_ID)
    assert entity
    assert (
        entity.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "JVC Projector Input"
    )
    assert entity.attributes.get(SelectEntityCapabilityAttribute.OPTIONS) == [
        cmd.Input.HDMI1,
        cmd.Input.HDMI2,
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: INPUT_ENTITY_ID,
            SelectServiceArgument.OPTION: cmd.Input.HDMI2,
        },
        blocking=True,
    )
    mock_device.set.assert_called_once_with(cmd.Input, cmd.Input.HDMI2)


@pytest.mark.parametrize(
    "mock_device",
    [{"fixture_override": {cmd.MotionEnhance: JvcProjectorTimeoutError}}],
    indirect=True,
)
async def test_motion_enhance_timeout_is_unknown(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_device: MagicMock,
    mock_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a motion enhance timeout does not make the select unavailable."""
    entity_registry.async_update_entity(MOTION_ENHANCE_ENTITY_ID, disabled_by=None)

    await hass.config_entries.async_reload(mock_integration.entry_id)
    await hass.async_block_till_done()
    freezer.tick(INTERVAL_SLOW)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(MOTION_ENHANCE_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_enable_hdr_processing_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_device: MagicMock,
    mock_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test enabling the HDR processing select (disabled by default)."""
    entry = entity_registry.async_get(HDR_PROCESSING_ENTITY_ID)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    hdr_sensor_entry = entity_registry.async_get(HDR_SENSOR_ENTITY_ID)
    assert hdr_sensor_entry is not None
    assert hdr_sensor_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    entity_registry.async_update_entity(HDR_SENSOR_ENTITY_ID, disabled_by=None)
    entity_registry.async_update_entity(HDR_PROCESSING_ENTITY_ID, disabled_by=None)
    await hass.config_entries.async_reload(mock_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(HDR_PROCESSING_ENTITY_ID)
    assert state is not None
    assert state.state == "unknown"

    freezer.tick(timedelta(seconds=INTERVAL_FAST.seconds + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(HDR_PROCESSING_ENTITY_ID)
    assert state is not None
    assert state.state == "static"

    freezer.tick(timedelta(seconds=INTERVAL_FAST.seconds + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(HDR_PROCESSING_ENTITY_ID)
    assert state is not None
    assert state.state == "static"
