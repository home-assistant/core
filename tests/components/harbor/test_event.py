"""Test the Harbor event entities."""

import logging
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import SERIAL, emit_message, set_connected

MOTION_ENTITY_ID = f"event.harbor_camera_{SERIAL}_motion"
SOUND_ENTITY_ID = f"event.harbor_camera_{SERIAL}_sound"
CLASSIFIED_ENTITY_ID = f"event.harbor_camera_{SERIAL}_recognized_sound"
EVENT_ENTITY_IDS = (MOTION_ENTITY_ID, SOUND_ENTITY_ID, CLASSIFIED_ENTITY_ID)

MOTION_TOPIC = f"cameras/{SERIAL}/events/motion-detected"
SOUND_TOPIC = f"cameras/{SERIAL}/events/sound-anomaly-detected"
CLASSIFIED_TOPIC = f"cameras/{SERIAL}/events/audio-classification"

TRIGGERED_AT = "2026-12-06T12:00:00.000+00:00"
RETRIGGERED_AT = "2026-12-06T12:00:05.000+00:00"

MOTION_PAYLOAD: dict[str, Any] = {
    "active_config": "primary",
    "duration": "10s",
    "filename": "motion.mp4",
    "level": "high",
    "threshold": "high",
    "thumbnail": "motion.jpeg",
    "timestamp": "2026-12-06T12:00:00Z",
}
SOUND_PAYLOAD: dict[str, Any] = {
    "active_config": "primary",
    "baseline": "-48.000000dB",
    "duration": "10s",
    "filename": "sound-anomaly.mp4",
    "level": "-36.500000dB",
    "threshold": "-30.000000dB",
    "thumbnail": "sound-anomaly.jpeg",
    "timestamp": "2026-12-06T12:00:00Z",
}
CLASSIFIED_PAYLOAD: dict[str, Any] = {
    "active_config": "primary",
    "anomaly": {
        "baseline": "-70.000000dB",
        "duration": "1s",
        "level": "-23.000000dB",
        "threshold": "-50.000000dB",
        "trigger": "classifier_default",
    },
    "classification": "cry",
    "duration": "30.000000s",
    "filename": "audio-class-cry.mp4",
    "labels": ["cry"],
    "thumbnail": "audio-class-cry.jpeg",
    "timestamp": "2026-12-06T12:00:00Z",
}


@pytest.mark.freeze_time("2026-12-06 12:00:00+00:00")
async def test_events(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the event entities after each detection fires once."""
    with patch("homeassistant.components.harbor.PLATFORMS", [Platform.EVENT]):
        await setup_integration(hass, mock_config_entry)

    await emit_message(mock_mqtt_client, MOTION_TOPIC, MOTION_PAYLOAD)
    await emit_message(mock_mqtt_client, SOUND_TOPIC, SOUND_PAYLOAD)
    await emit_message(mock_mqtt_client, CLASSIFIED_TOPIC, CLASSIFIED_PAYLOAD)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.freeze_time("2026-12-06 12:00:00+00:00")
@pytest.mark.parametrize(
    ("topic", "payload", "entity_id", "other_entity_ids"),
    [
        pytest.param(
            MOTION_TOPIC,
            MOTION_PAYLOAD,
            MOTION_ENTITY_ID,
            (SOUND_ENTITY_ID, CLASSIFIED_ENTITY_ID),
            id="motion",
        ),
        pytest.param(
            SOUND_TOPIC,
            SOUND_PAYLOAD,
            SOUND_ENTITY_ID,
            (MOTION_ENTITY_ID, CLASSIFIED_ENTITY_ID),
            id="sound",
        ),
        pytest.param(
            CLASSIFIED_TOPIC,
            CLASSIFIED_PAYLOAD,
            CLASSIFIED_ENTITY_ID,
            (MOTION_ENTITY_ID, SOUND_ENTITY_ID),
            id="sound_classification",
        ),
    ],
)
async def test_detection_triggers_its_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    topic: str,
    payload: dict[str, Any],
    entity_id: str,
    other_entity_ids: tuple[str, ...],
) -> None:
    """Test a detection fires only its own entity, and every repeat fires it again."""
    await setup_integration(hass, mock_config_entry)
    for other in EVENT_ENTITY_IDS:
        assert hass.states.get(other).state == STATE_UNKNOWN

    await emit_message(mock_mqtt_client, topic, payload)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == TRIGGERED_AT
    for other in other_entity_ids:
        assert hass.states.get(other).state == STATE_UNKNOWN

    freezer.tick(5)
    await emit_message(mock_mqtt_client, topic, payload)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == RETRIGGERED_AT


@pytest.mark.freeze_time("2026-12-06 12:00:00+00:00")
@pytest.mark.parametrize("classification", ["cry", "cough", "laugh", "talk", "scream"])
async def test_sound_classification(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
    classification: str,
) -> None:
    """Test the recognized sound entity fires the classification as its event type.

    The payload's labels are the sounds the classifier listens for, so they do
    not decide the event type.
    """
    await setup_integration(hass, mock_config_entry)

    await emit_message(
        mock_mqtt_client,
        CLASSIFIED_TOPIC,
        {**CLASSIFIED_PAYLOAD, "classification": classification, "labels": ["cry"]},
    )
    await hass.async_block_till_done()

    state = hass.states.get(CLASSIFIED_ENTITY_ID)
    assert state.state == TRIGGERED_AT
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == classification


@pytest.mark.parametrize("classification", ["sneeze", None])
async def test_unsupported_sound_classification_ignored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    classification: str | None,
) -> None:
    """Test a missing or unknown classification is ignored without an error."""
    await setup_integration(hass, mock_config_entry)

    await emit_message(
        mock_mqtt_client,
        CLASSIFIED_TOPIC,
        {**CLASSIFIED_PAYLOAD, "classification": classification},
    )
    await hass.async_block_till_done()

    assert hass.states.get(CLASSIFIED_ENTITY_ID).state == STATE_UNKNOWN
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.freeze_time("2026-12-06 12:00:00+00:00")
async def test_availability_follows_connection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_mqtt_client: AsyncMock,
) -> None:
    """Test the entities go unavailable while disconnected and keep their last event."""
    await setup_integration(hass, mock_config_entry)
    await emit_message(mock_mqtt_client, MOTION_TOPIC, MOTION_PAYLOAD)
    await hass.async_block_till_done()

    await set_connected(mock_mqtt_client, False)
    await hass.async_block_till_done()
    for entity_id in EVENT_ENTITY_IDS:
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    await set_connected(mock_mqtt_client, True)
    await hass.async_block_till_done()
    assert hass.states.get(MOTION_ENTITY_ID).state == TRIGGERED_AT
    assert hass.states.get(SOUND_ENTITY_ID).state == STATE_UNKNOWN
    assert hass.states.get(CLASSIFIED_ENTITY_ID).state == STATE_UNKNOWN
