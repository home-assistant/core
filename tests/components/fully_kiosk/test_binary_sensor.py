"""Test the Fully Kiosk Browser binary sensors."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from fullykiosk import FullyKioskError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import MqttMockHAClient
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.fully_kiosk.binary_sensor import MOTION_OFF_DELAY
from homeassistant.components.fully_kiosk.const import DOMAIN, UPDATE_INTERVAL
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch(
        "homeassistant.components.fully_kiosk.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        yield


async def test_binary_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    mock_fully_kiosk: MagicMock,
    snapshot: SnapshotAssertion,
    init_integration: MockConfigEntry,
) -> None:
    """Test standard Fully Kiosk binary sensors."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)

    entry = entity_registry.async_get("binary_sensor.amazon_fire_device_admin")
    assert entry

    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.configuration_url == "http://192.168.1.234:2323"
    assert device_entry.entry_type is None
    assert device_entry.hw_version is None
    assert device_entry.identifiers == {(DOMAIN, "abcdef-123456")}
    assert device_entry.manufacturer == "amzn"
    assert device_entry.model == "KFDOWI"
    assert device_entry.name == "Amazon Fire"
    assert device_entry.sw_version == "1.42.5"

    # Test unknown/missing data
    mock_fully_kiosk.getDeviceInfo.return_value = {}
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("binary_sensor.amazon_fire_plugged_in")
    assert state
    assert state.state == STATE_UNKNOWN

    # Test failed update
    mock_fully_kiosk.getDeviceInfo.side_effect = FullyKioskError("error", "status")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("binary_sensor.amazon_fire_plugged_in")
    assert state
    assert state.state == STATE_UNAVAILABLE


MOTION_ENTITY_ID = "binary_sensor.amazon_fire_motion"
MOTION_TOPIC = "fully/event/onMotion/abcdef-123456"
MOTION_PAYLOAD = '{"deviceId": "abcdef-123456","event": "onMotion"}'


async def test_motion_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_fully_kiosk: MagicMock,
    mqtt_mock: MqttMockHAClient,
    init_integration: MockConfigEntry,
) -> None:
    """Test the motion binary sensor is updated by MQTT events."""
    assert any(
        call.args[0] == MOTION_TOPIC
        for call in mqtt_mock.async_subscribe.call_args_list
    )

    state = hass.states.get(MOTION_ENTITY_ID)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.MOTION
    )
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME) == "Amazon Fire Motion"
    )

    entry = entity_registry.async_get(MOTION_ENTITY_ID)
    assert entry
    assert entry.unique_id == "abcdef-123456-motion"
    assert entry.entity_category is None

    async_fire_mqtt_message(hass, MOTION_TOPIC, MOTION_PAYLOAD)
    state = hass.states.get(MOTION_ENTITY_ID)
    assert state
    assert state.state == STATE_ON

    # More motion before the off delay expired restarts the off delay
    freezer.tick(MOTION_OFF_DELAY - 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, MOTION_TOPIC, MOTION_PAYLOAD)

    freezer.tick(MOTION_OFF_DELAY - 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(MOTION_ENTITY_ID)
    assert state
    assert state.state == STATE_ON

    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(MOTION_ENTITY_ID)
    assert state
    assert state.state == STATE_OFF

    # Unloading while motion is detected cancels the off delay
    async_fire_mqtt_message(hass, MOTION_TOPIC, MOTION_PAYLOAD)
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(MOTION_ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE


async def test_motion_binary_sensor_mqtt_disabled(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test no motion binary sensor is added when MQTT is disabled in Fully."""
    mock_fully_kiosk.getSettings.return_value["mqttEnabled"] = False
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.amazon_fire_plugged_in")
    assert hass.states.get(MOTION_ENTITY_ID) is None


async def test_motion_binary_sensor_mqtt_not_set_up(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test the motion binary sensor is unavailable without MQTT in Home Assistant."""
    state = hass.states.get(MOTION_ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE

    state = hass.states.get("binary_sensor.amazon_fire_plugged_in")
    assert state
    assert state.state == STATE_ON
