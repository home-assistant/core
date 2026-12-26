"""Tests for Flume binary sensors."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import (
    BRIDGE_DEVICE,
    DEVICE_LIST_URL,
    NOTIFICATIONS_URL,
    SENSOR_DEVICE,
    USER_ID,
    calls_to,
    sequence,
)

LOW_BATTERY_UNIQUE_ID = "low_battery_1234"


def active_notification(event_rule_name: str) -> dict[str, Any]:
    """Build a read but uncleared notification for the sensor device."""
    return {
        "id": 222222,
        "device_id": SENSOR_DEVICE["id"],
        "user_id": USER_ID,
        "type": 16,
        "message": f"{event_rule_name} triggered at Home.",
        "read": True,
        "extra": {"event_rule_name": event_rule_name},
    }


@pytest.fixture(autouse=True)
def platforms_fixture() -> Generator[None]:
    """Set up only the binary sensor platform."""
    with patch("homeassistant.components.flume.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


@pytest.mark.usefixtures("access_token", "device_list")
async def test_binary_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    snapshot: SnapshotAssertion,
) -> None:
    """Test binary sensors with no notification outstanding."""
    aioclient_mock.get(NOTIFICATIONS_URL, json={"data": []})

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("access_token", "device_list")
@pytest.mark.parametrize(
    ("event_rule_name", "unique_id"),
    [
        pytest.param("Flume Smart Leak Alert", "leak_1234", id="leak"),
        pytest.param("High Flow Alert", "flow_1234", id="high_flow"),
    ],
)
async def test_notification_binary_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    event_rule_name: str,
    unique_id: str,
) -> None:
    """Test each sensor is on while its notification is in the list.

    A notification stays in the list until it is deleted in the Flume app.
    """
    aioclient_mock.get(
        NOTIFICATIONS_URL,
        json={"data": [active_notification(event_rule_name)]},
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, unique_id
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON


@pytest.mark.usefixtures("access_token", "device_list")
@pytest.mark.parametrize(
    ("battery_level", "notifications", "expected_state"),
    [
        pytest.param("low", [], STATE_ON, id="low"),
        pytest.param("medium", [], STATE_OFF, id="medium"),
        pytest.param("high", [], STATE_OFF, id="high"),
        # An unrecognized or absent level must not be reported as a healthy
        # battery.
        pytest.param("unexpected", [], STATE_UNKNOWN, id="unrecognized_level"),
        pytest.param(None, [], STATE_UNKNOWN, id="no_level"),
        # A low battery notification stays in the list until it is deleted in
        # the Flume app, so it cannot be used to determine the battery state.
        pytest.param(
            "high",
            [active_notification("Low Battery")],
            STATE_OFF,
            id="stale_notification",
        ),
    ],
)
async def test_low_battery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    notifications: list[dict[str, Any]],
    expected_state: str,
) -> None:
    """Test the battery state is derived from the reported battery level."""
    aioclient_mock.get(NOTIFICATIONS_URL, json={"data": notifications})

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, LOW_BATTERY_UNIQUE_ID
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_state


@pytest.mark.usefixtures("access_token", "notifications_list")
async def test_device_disappears(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Handle a missing sensor during a scheduled poll."""
    unassigned = {**SENSOR_DEVICE, "id": "9876", "location": None}
    aioclient_mock.get(
        DEVICE_LIST_URL,
        side_effect=sequence(
            {"json": {"data": [BRIDGE_DEVICE, SENSOR_DEVICE, unassigned]}},
            {"json": {"data": [BRIDGE_DEVICE, SENSOR_DEVICE]}},
            {"json": {"data": [BRIDGE_DEVICE]}},
        ),
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, "connected_1234"
    )
    assert entity_id is not None
    assert hass.states.is_state(entity_id, STATE_ON)
    assert len(calls_to(aioclient_mock, DEVICE_LIST_URL)) == 2
    assert (
        entity_registry.async_get_entity_id(
            Platform.BINARY_SENSOR, DOMAIN, "connected_9876"
        )
        is None
    )

    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls_to(aioclient_mock, DEVICE_LIST_URL)) == 3
    assert hass.states.is_state(entity_id, STATE_UNKNOWN)


@pytest.mark.usefixtures("access_token", "device_list")
async def test_notification_retry_after(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Respect the server delay instead of polling again after five minutes."""
    aioclient_mock.get(
        NOTIFICATIONS_URL,
        side_effect=sequence(
            {"status": 429, "headers": {"Retry-After": "600"}},
            {"json": {"data": []}},
        ),
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    for expected in (1, 2):
        freezer.tick(timedelta(minutes=5, seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(calls_to(aioclient_mock, NOTIFICATIONS_URL)) == expected
