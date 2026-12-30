"""Test the Harbor binary sensors."""

from typing import Any
from unittest.mock import AsyncMock, patch

from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import SERIAL, SETTINGS_TOPIC, emit_message

NIGHT_VISION_ENTITY_ID = f"binary_sensor.harbor_camera_{SERIAL}_night_vision"
SETTINGS_EVENT_TOPIC = f"cameras/{SERIAL}/events/settings"


def settings_payload(night_vision: bool) -> dict[str, Any]:
    """Return a settings payload reporting whether night vision is on."""
    return {
        "settings": {"preference_video_night_mode": "auto"},
        "state": {"video_night_mode": night_vision},
    }


async def test_binary_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Harbor binary sensors."""
    with patch("homeassistant.components.harbor.PLATFORMS", [Platform.BINARY_SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await emit_message(mock_mqtt_client, SETTINGS_TOPIC, settings_payload(True))
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_night_vision_follows_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
) -> None:
    """Test night vision follows the camera while night mode stays on auto.

    The camera reports the change on its own with a settings event.
    """
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(NIGHT_VISION_ENTITY_ID).state == STATE_UNKNOWN

    await emit_message(mock_mqtt_client, SETTINGS_TOPIC, settings_payload(True))
    await hass.async_block_till_done()
    assert hass.states.get(NIGHT_VISION_ENTITY_ID).state == STATE_ON

    await emit_message(mock_mqtt_client, SETTINGS_EVENT_TOPIC, settings_payload(False))
    await hass.async_block_till_done()
    assert hass.states.get(NIGHT_VISION_ENTITY_ID).state == STATE_OFF
