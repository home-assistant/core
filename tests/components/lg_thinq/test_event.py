"""Tests for the LG Thinq event platform."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.components.lg_thinq.const import DEVICE_PUSH_MESSAGE
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("device_fixture", ["air_conditioner"])
async def test_event_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.EVENT]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.freeze_time("2026-01-01T12:00:00+00:00")
@pytest.mark.parametrize(
    ("device_fixture", "push_code", "entity_id"),
    [
        pytest.param(
            "washtower",
            "DRYING_IS_COMPLETE",
            "event.test_washtower_dryer_notification",
            id="washtower-dryer",
        ),
        pytest.param(
            "washtower",
            "WASHING_IS_COMPLETE",
            "event.test_washtower_washer_notification",
            id="washtower-washer",
        ),
        pytest.param(
            "washtower_dryer",
            "DRYING_IS_COMPLETE",
            "event.test_washtower_dryer_notification",
            id="washtower_dryer",
        ),
    ],
)
async def test_push_notification(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_config_entry: MockConfigEntry,
    push_code: str,
    entity_id: str,
) -> None:
    """Test a push message only triggers the event of the matching device."""
    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.EVENT]):
        await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    device = devices.async_get_device_list.return_value[0]
    payload = json.dumps(
        {
            "pushType": DEVICE_PUSH_MESSAGE,
            "deviceId": device["deviceId"],
            "deviceType": device["deviceInfo"]["deviceType"],
            "pushCode": push_code,
        }
    ).encode()

    # The MQTT client invokes the callback from its own thread.
    await hass.async_add_executor_job(
        mock_config_entry.runtime_data.mqtt_client.on_message_received,
        "topic",
        payload,
        False,
        0,
        False,
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == "2026-01-01T12:00:00.000+00:00"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == push_code.lower()
    assert all(
        other.state == STATE_UNKNOWN
        for other in hass.states.async_all()
        if other.entity_id != entity_id
    )
